"""Four-role runtime with serial handoffs and checkpointed parallel subtasks."""
import asyncio
import json
import re
import time
from copy import copy, deepcopy
from dataclasses import replace
from types import SimpleNamespace
from openai import (APIConnectionError, AuthenticationError, InternalServerError,
                    NotFoundError, PermissionDeniedError, RateLimitError)
from pathlib import Path
from typing import TypedDict
from pydantic import ValidationError
from langgraph.graph import StateGraph, START, END
from providers.client import ModelConfigurationError, ModelSettings, create_client, request_options, assistant_message
from agents.program_research import ProgramResearchFlow
from agents.schemas import EDIT_TOOLS, PLAN_TOOLS, portfolio_tool, scoped_plan_tool, tool_definitions
from tools.portfolio_planner import MAX_PLANNER_CALLS
from tools.research_session import ResearchTools
from tools.planning import PLAN_PROFILE_FIELDS, effective_profile, missing_plan_fields, require_plan_profile
from services.plan_review import describe_policy_conflict
from services.qualification import lookup_policies
from agents.research import history_major_catalog, history_major_names, search_web, query_history


CONFIRMATION_TOOLS = {'get_profile', 'update_profile', 'precheck_major_subjects',
                      'explain_computing_subjects', 'request_confirmation', 'propose_memory', *PLAN_TOOLS}
PLAN_ACTION = re.compile(
    r'(?:生成|制作|做|拟定?|更新|重做|重排|修改|调整)'
    r'[^，,。！？；;\n]{0,24}(?:志愿(?:表|(?:测试|研究)?草案|方案)|(?:研究|测试)草案)'
    r'|志愿(?:表|草案|方案)[^，,。！？；;\n]{0,12}(?:改成|重新生成|重做|更新一下)')
PLAN_ACTION_NEGATION = re.compile(r'(?:不想|不要|不必|不用|无需|不急着|先不|暂不|暂时不|暂时别|先别|不|别|如何|怎么|怎样)(?:直接|马上|再|帮我)?\s*$')


def is_plan_request(text):
    return any(not PLAN_ACTION_NEGATION.search(text[:match.start()]) for match in PLAN_ACTION.finditer(text))


class GraphState(TypedDict, total=False):
    next_role: str


RUN_TIMEOUT_SECONDS = 15 * 60


class BudgetExceeded(Exception):
    pass


class QuotaExhausted(Exception):
    pass


class TransientFailure(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def provider_failure(exc):
    if isinstance(exc, QuotaExhausted) or getattr(exc, 'code', None) == 'insufficient_quota':
        return 'quota', '模型服务额度不足。额度恢复后可以继续研究。'
    if isinstance(exc, ModelConfigurationError):
        return 'configuration', '模型服务尚未配置。配置完成后可以继续研究。'
    if isinstance(exc, NotFoundError):
        return 'model_not_found', '模型服务找不到配置的模型。请检查模型名称和安装状态后再试。'
    if isinstance(exc, (AuthenticationError, PermissionDeniedError)):
        return 'access', '模型服务拒绝了本轮请求。访问恢复后可以继续研究。'
    if isinstance(exc, RateLimitError):
        return 'rate_limit', '模型服务请求过于频繁，重试次数已用尽。请稍后继续研究。'
    if isinstance(exc, APIConnectionError):
        return 'connection', '连接模型服务失败，重试次数已用尽。网络恢复后可以继续研究。'
    return 'service', '模型服务暂不可用，重试次数已用尽。请稍后继续研究。'


def new_state():
    return {'schema_version': 2, 'profile_version': 1, 'memories': [], 'pending': {},
        'profile': {}, 'artifacts': {}, 'sources': {}, 'candidates': {}, 'plans': [],
        'source_versions': {}, 'conversation': [], 'trace': [], 'requests': {}}


class MultiAgentRuntime(ProgramResearchFlow, ResearchTools):
    def __init__(self, state, *, client=None, settings=None, search=search_web, query=query_history,
                 max_calls=24, max_searches=8, checkpoint=None, execution=None, persist=None,
                 policies=lookup_policies, major_catalog=history_major_catalog):
        self.state = state
        # Legacy sessions need a fresh query before old unversioned evidence can be reused.
        self.state.setdefault('source_versions', {})
        self.settings = settings or ModelSettings.from_env()
        self.client = client
        self.stream_replies = False
        self.reply_event = None
        self.debug_trace = None
        self.search, self.query = search, query
        self.major_catalog = major_catalog
        self.policies = policies
        self.max_calls, self.max_searches = max_calls, max_searches
        self.calls = self.searches = self.tool_calls = 0
        self.authorized = False
        self.history_candidate_id = None
        self.history_plan = False
        self.messages = []
        self.delegation = None
        self.reply = None
        self.user_text = ''
        self.read_ids = set()
        self.read_source_ids = set()
        self.checkpoint = checkpoint
        self.execution = deepcopy(execution or {})
        self.persist = persist
        self.durable_mode = False
        self.role_messages = {}
        self.started_at = None
        self.base_elapsed = self.execution.get('elapsed_seconds', 0)
        self.recovered = bool(self.execution.get('initialized'))
        self.parent = None
        self.background_jobs = {}
        self.query_cache = {}
        self.risk_cache = {}
        self.last_subtask_status = (None, None)

    def has_pending_subtasks(self):
        return any('result' not in item for item in self.execution.get('parallel_tasks', {}).values())

    def subtask_status(self, sid, item):
        delegation = item['delegation']
        return {'subtask_id': sid, 'agent': delegation['agent'], 'goal': delegation['goal'],
                **item.get('result', {'status': 'running'})}

    def append_subtask_status(self, messages):
        tasks = self.execution.get('parallel_tasks', {})
        if not tasks:
            return
        snapshot = json.dumps({'parallel_subtasks': [
            self.subtask_status(sid, item) for sid, item in tasks.items()
        ]}, ensure_ascii=False)
        prior_messages, prior_snapshot = self.last_subtask_status
        if prior_messages is not messages or prior_snapshot != snapshot:
            messages.append({'role': 'user', 'content': snapshot})
            self.last_subtask_status = (messages, snapshot)

    def start_background_jobs(self):
        for sid, item in self.execution.get('parallel_tasks', {}).items():
            if sid in self.background_jobs:
                job = self.background_jobs[sid]
                if job.done():
                    job.result()
            elif 'result' not in item:
                self.background_jobs[sid] = asyncio.create_task(self.run_background_job(item))

    async def run_background_job(self, item):
        # Share artifacts, counters and the worker lease. Each branch owns its
        # message history, tool cursor and evidence read permissions.
        child = copy(self)
        child.parent = self
        child.execution = item['cursor']
        child.delegation = item['delegation']
        child.role_messages = {}
        child.recovered = self.recovered
        try:
            if program := child.delegation.get('program'):
                child.read_ids, child.read_source_ids = set(), set()
                try:
                    result = await child.collect_program_report(program)
                except (ValueError, KeyError, OSError, TimeoutError):
                    result = {'status': 'failed', 'error': '资料查询失败，尚未取得可引用报告'}
                child.finish_specialist(result)
                child.save_execution()
                return
            await child.build_graph().ainvoke({}, {'recursion_limit': 100})
        except QuotaExhausted as exc:
            reason, message = provider_failure(exc)
            child.finish_specialist({'status': 'failed', 'provider_error': reason, 'error': message})
            child.save_execution()
        except BudgetExceeded as exc:
            child.finish_specialist({'status': 'failed', 'error': str(exc)})
            child.save_execution()
        except (APIConnectionError, RateLimitError, InternalServerError,
                AuthenticationError, PermissionDeniedError, NotFoundError) as exc:
            reason, message = provider_failure(exc)
            child.finish_specialist({'status': 'failed', 'error': message, 'provider_error': reason})
            child.save_execution()

    async def wait_tasks(self, ids, mode):
        tasks = self.execution.get('parallel_tasks', {})
        if any(sid not in tasks for sid in ids):
            raise ValueError('只能等待本轮通过并行委派创建的子任务')
        self.start_background_jobs()
        pending = [self.background_jobs[sid] for sid in ids if 'result' not in tasks[sid]]
        if pending and (mode == 'all' or len(pending) == len(ids)):
            done, _ = await asyncio.wait(pending, return_when=(
                asyncio.ALL_COMPLETED if mode == 'all' else asyncio.FIRST_COMPLETED))
            for job in done:
                job.result()
        return {'ok': True, 'tasks': [self.subtask_status(sid, tasks[sid]) for sid in ids]}

    async def stop_background_jobs(self):
        for job in self.background_jobs.values():
            if not job.done():
                job.cancel()
        if self.background_jobs:
            await asyncio.gather(*self.background_jobs.values(), return_exceptions=True)
            self.background_jobs.clear()

    def consume_search(self):
        owner = self.parent or self
        if owner.searches >= self.max_searches:
            return False
        owner.searches += 1
        return True

    def debug_subtask(self, role):
        return self.delegation.get('subtask_id') if self.delegation and self.delegation.get('agent') == role else None

    async def invoke_tool(self, role, name, args, step_id, call_id=None):
        trace = self.debug_trace
        if not trace or step_id is None:
            return await self.execute(role, name, args)
        trace.start(step_id, role, 'tool', name, self.debug_subtask(role),
                    {'arguments': args, 'tool_call_id': call_id})
        try:
            result = await self.execute(role, name, args)
        except asyncio.CancelledError:
            trace.end(step_id, 'cancelled')
            raise
        except Exception as exc:
            detail = {'error_code': type(exc).__name__}
            if isinstance(exc, ValidationError):
                detail['validation'] = exc.errors(include_input=False, include_context=False, include_url=False)
            elif isinstance(exc, (ValueError, BudgetExceeded)):
                detail['error'] = str(exc)[:300]
            trace.end(step_id, 'failed', detail)
            raise
        trace.end(step_id, 'failed' if result.get('ok') is False else 'completed', result)
        return result

    def preparing_plan_confirmation(self):
        if self.authorized:
            return False
        if self.history_plan and self.history_candidate_id:
            return True
        if self.state['plans'] and not re.search(r'生成|重做|制作|拟定', self.user_text):
            return False
        return is_plan_request(self.user_text)

    async def step(self, role, messages):
        owner = self.parent or self
        if owner.execution.get('quota_exhausted'):
            raise QuotaExhausted
        if owner.calls >= self.max_calls:
            raise BudgetExceeded('模型调用预算用尽')
        owner.calls += 1
        call_number = owner.calls
        self.execution['model_call_number'] = call_number
        started = time.monotonic()
        if self.durable_mode:
            self.save_execution()
        portfolio = self.execution.get('portfolio_brief') if role == 'planner' else None
        if portfolio:
            tools = [portfolio_tool(self.execution['plan_handoff_candidate_sources'], portfolio['requirements']['target'],
                                    revising=bool(self.execution.get('portfolio_revision_id')))]
        elif role == 'planner' and self.compact_planner():
            tools = [scoped_plan_tool(self.confirmed_candidate_sources())]
        else:
            tools = tool_definitions(role)
        if not self.state['plans'] or self.authorized:
            unavailable = EDIT_TOOLS if self.state['plans'] and role == 'planner' else PLAN_TOOLS
            tools = [tool for tool in tools if tool['function']['name'] not in unavailable]
        if role == 'planner' and self.execution.get('plan_handoff_candidate_sources'):
            for tool in tools:
                if tool['function']['name'] in {'submit_plan', 'validate_plan'}:
                    tool['function']['parameters']['properties'].pop('target_year', None)
        if role == 'coordinator' and not self.can_precheck_major_subjects():
            tools = [tool for tool in tools if tool['function']['name'] != 'precheck_major_subjects']
        if role == 'coordinator' and self.history_plan and self.history_candidate_id and not self.authorized:
            tools = [tool for tool in tools if tool['function']['name'] in {'get_profile', 'request_confirmation'}]
        preparing_plan = role == 'coordinator' and self.preparing_plan_confirmation()
        if preparing_plan:
            tools = [tool for tool in tools if tool['function']['name'] in CONFIRMATION_TOOLS]
        if role == 'coordinator' and self.authorized:
            unavailable = {'request_confirmation', 'update_profile', 'lookup_admission_history', 'analyze_admission_history'}
            if any(self.user_text == '确认：' + item.get('text', '')
                   for item in self.execution.get('plan_confirmations', {}).values()):
                unavailable.add('propose_memory')
            tools = [tool for tool in tools if tool['function']['name'] not in unavailable]
        model_step_id = f'model_{call_number}'
        trace = self.debug_trace
        try:
            request_messages = messages
            if role == 'coordinator' and not self.authorized and not self.history_candidate_id and not preparing_plan:
                catalog = await self.history_catalog_message()
                if catalog:
                    request_messages = [*messages[:2], catalog, *messages[2:]]
            settings = self.settings
            if portfolio and self.execution.get('portfolio_truncated'):
                # Keep the same model, evidence and checks. Reserve its next output window for the tool.
                settings = replace(settings, thinking=False)
            options = request_options(settings, temperature=.15, max_tokens=24576 if portfolio else 3000)
            # Receive long planning calls incrementally without publishing unreviewed text or partial tools.
            streaming = self.stream_replies and bool(portfolio or (
                role == 'coordinator' and self.reply_event and not preparing_plan and not self.authorized))
            if trace:
                debug_messages = []
                for message in request_messages:
                    entry = {key: message[key] for key in ('role', 'content', 'tool_call_id') if key in message}
                    if message.get('tool_calls'):
                        entry['tool_calls'] = []
                        for call in message['tool_calls']:
                            function = call.get('function') or {}
                            entry['tool_calls'].append({'id': call.get('id'), 'tool': function.get('name'),
                                                        'arguments': function.get('arguments')})
                    debug_messages.append(entry)
                trace.start(model_step_id, role, 'model', self.settings.model, self.debug_subtask(role),
                    {'parameters': {**options, 'tool_choice': 'auto', 'stream': streaming,
                                    **({'stream_options': {'include_usage': True}} if streaming else {})},
                     'available_tools': [tool['function']['name'] for tool in tools], 'messages': debug_messages},
                    {'provider': self.settings.provider, 'requested_model': self.settings.model})
            if owner.execution.get('quota_exhausted'):
                raise QuotaExhausted
            if streaming:
                response = await self.stream_reply(request_messages, tools, options, publish=not portfolio)
            else:
                response = await self.client.chat.completions.create(messages=request_messages,
                    tools=tools, tool_choice='auto', **options)
        except asyncio.CancelledError:
            if trace:
                trace.end(model_step_id, 'cancelled')
            raise
        except Exception as exc:
            code, error = provider_failure(exc)
            if code == 'quota':
                owner.execution['quota_exhausted'] = True
                if self.parent:
                    owner.graph_task.cancel()
            if trace:
                trace.end(model_step_id, 'failed', {'error': error}, {'error_code': code})
            if self.durable_mode:
                owner.execution.setdefault('metrics', []).append({'step_id': model_step_id,
                    'role': role, 'kind': 'model', 'name': self.settings.model, 'ok': False,
                    'duration_ms': (time.monotonic() - started) * 1000,
                    'usage': {}, 'error_code': type(exc).__name__})
                self.save_execution()
            if code == 'quota':
                raise QuotaExhausted from exc
            raise
        usage = getattr(response, 'usage', None)
        usage = usage.model_dump() if hasattr(usage, 'model_dump') else {}
        if self.durable_mode:
            owner.execution.setdefault('metrics', []).append({'step_id': model_step_id,
                'role': role, 'kind': 'model', 'name': self.settings.model, 'ok': True,
                'duration_ms': (time.monotonic() - started) * 1000,
                'usage': {k: usage.get(k, 0) for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')}})
        message = response.choices[0].message
        self.model_finish_reason = getattr(response.choices[0], 'finish_reason', None)
        output_kind = ('tool_calls' if message.tool_calls else 'text' if (message.content or '').strip() else 'empty')
        if trace:
            reported = getattr(response, 'model', None)
            trace.end(model_step_id, 'completed',
                {'tools': [call.function.name for call in message.tool_calls or []]},
                {'finish_reason': self.model_finish_reason, 'output_kind': output_kind,
                 'reported_model': reported[:200] if isinstance(reported, str) else None,
                 **{key: usage.get(key) for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')}})
        if self.durable_mode:
            metric = owner.execution['metrics'][-1]
            metric['finish_reason'] = self.model_finish_reason
            metric['output_kind'] = output_kind
        if self.model_finish_reason == 'length' and role in {'planner', 'admissions'}:
            if portfolio:
                self.execution['portfolio_truncated'] = True
            advice = ('压缩理由到每项约12个字，直接调用 submit_plan 一次提交整表。' if portfolio else
                      '用 stage_plan_rows 每批最多5行，最后用 submit_plan 提交。'
                      if role == 'planner' else '缩短报告，数据库引用用 candidate_ids。')
            messages.append({'role': 'user', 'content': '上次输出被截断，未执行其中的工具。' + advice})
            return SimpleNamespace(content='', tool_calls=[])
        messages.append(assistant_message(message))
        return message

    async def stream_reply(self, messages, tools, options, *, publish=True):
        stream = await self.client.chat.completions.create(messages=messages, tools=tools,
            tool_choice='auto', stream=True, stream_options={'include_usage': True}, **options)
        content, reasoning, pending = [], [], []
        calls = {}
        finish_reason = usage = model = None
        visible = False
        last_emit = time.monotonic()
        try:
            async with stream:
                async for chunk in stream:
                    model = getattr(chunk, 'model', None) or model
                    if chunk.usage is not None:
                        usage = chunk.usage
                    for choice in chunk.choices:
                        delta = choice.delta
                        finish_reason = choice.finish_reason or finish_reason
                        if getattr(delta, 'reasoning_content', None):
                            reasoning.append(delta.reasoning_content)
                        if delta.tool_calls:
                            if visible:
                                self.reply_event('reply_reset', {})
                                visible = False
                            pending.clear()
                            for part in delta.tool_calls:
                                call = calls.setdefault(part.index, {'id': '', 'name': '', 'arguments': ''})
                                call['id'] += part.id or ''
                                if part.function:
                                    call['name'] += part.function.name or ''
                                    call['arguments'] += part.function.arguments or ''
                        if delta.content:
                            content.append(delta.content)
                            if publish and not calls:
                                pending.append(delta.content)
                                now = time.monotonic()
                                if not visible or now - last_emit >= .12:
                                    self.reply_event('reply_delta', {'text': ''.join(pending)})
                                    pending.clear()
                                    visible = True
                                    last_emit = now
            if pending and finish_reason == 'stop':
                self.reply_event('reply_delta', {'text': ''.join(pending)})
                visible = True
            if visible and finish_reason != 'stop':
                self.reply_event('reply_reset', {})
        except Exception:
            if visible:
                self.reply_event('reply_reset', {})
            raise
        if finish_reason not in {'stop', 'tool_calls'} and calls and (publish or finish_reason != 'length'):
            raise ValueError('模型工具调用流未完整结束')
        message = SimpleNamespace(content=''.join(content), reasoning_content=''.join(reasoning) or None,
            tool_calls=[SimpleNamespace(id=call['id'], function=SimpleNamespace(
                name=call['name'], arguments=call['arguments'])) for _, call in sorted(calls.items())])
        return SimpleNamespace(usage=usage, model=model,
                               choices=[SimpleNamespace(message=message, finish_reason=finish_reason)])

    async def tools(self, role, message, messages, step_id=None):
        owner = self.parent or self
        terminal = None
        for call in message.tool_calls or []:
            if owner.tool_calls >= 48:
                raise BudgetExceeded('工具调用预算用尽')
            owner.tool_calls += 1
            name = call.function.name
            try:
                if terminal is not None:
                    result = {'ok': False, 'error': '本轮已经结束或交接，请在下一轮调用'}
                elif role == 'coordinator' and self.preparing_plan_confirmation() and name not in CONFIRMATION_TOOLS:
                    result = {'ok': False, 'error': '请先核对画像并调用 request_confirmation 发出志愿方案确认卡。'}
                else:
                    result = await self.invoke_tool(role, name, json.loads(call.function.arguments), step_id, call.id)
                    if result.get('ok') is False:
                        pass
                    elif name in {'precheck_major_subjects', 'explain_computing_subjects'} and result['pause_planning']:
                        self.reply = {'status': 'insufficient_data', 'text': result['text']}
                        terminal = 'end'
                    elif name == 'research_program':
                        terminal = 'program_research'
                    elif name == 'delegate_task':
                        delegation = {**result, 'call_id': call.id}
                        parallel_batch = sum(item['function']['name'] == 'delegate_task'
                                             for item in self.execution.get('pending', [])) > 1
                        if result['background'] or parallel_batch:
                            sid = result['subtask_id']
                            self.execution.setdefault('parallel_tasks', {})[sid] = {
                                'delegation': delegation,
                                'cursor': {'role': result['agent'], 'phase': 'model', 'observations': {}},
                            }
                            result = {'status': 'scheduled', 'subtask_id': sid, 'agent': result['agent']}
                        else:
                            self.delegation = delegation
                            terminal = result['agent']
                            result = {'status': 'running'}
                    elif name == 'query_candidates' and result.get('history_report'):
                        terminal = result['history_report']
                    elif name in {'lookup_admission_history', 'analyze_admission_history'}:
                        self.reply = {'status': 'completed', 'text': result['text']}
                        if name == 'lookup_admission_history':
                            self.reply['major_names'] = result['major_names']
                        if result.get('artifact_id'):
                            self.reply['artifact_id'] = result['artifact_id']
                        terminal = 'end'
                    elif name in {'submit_report', 'submit_plan'}:
                        terminal = result
                    elif name == 'explain_plan_major':
                        self.reply = {'status': 'completed', 'text': result['text']}
                        terminal = 'end'
                    elif name == 'request_confirmation' or name in EDIT_TOOLS:
                        terminal = 'end'
            except (ValueError, ValidationError, KeyError, TypeError) as exc:
                result = {'ok': False, 'error': str(exc)[:300]}
            except BudgetExceeded:
                raise
            except Exception:
                result = {'ok': False, 'error': '工具服务不可用，请保留未知或说明失败'}
            self.state['trace'].append({'role': role, 'tool': name, 'ok': result.get('ok', True)})
            if self.checkpoint and not self.durable_mode:
                self.checkpoint(self.state)
            messages.append({'role': 'tool', 'tool_call_id': call.id,
                             'content': json.dumps(result, ensure_ascii=False)})
        if not message.tool_calls:
            messages.append({'role': 'user', 'content': '请使用角色工具交付结果、回答或请求确认。'})
        return terminal

    def recent_messages(self):
        return [{'role': m['role'], 'content': m['content']} for m in self.state['conversation'][-20:]]

    async def history_catalog_message(self):
        text = self.user_text
        history_terms = ('录取', '投档', '分数线', '历年', '往年', '历史位次', '下一页', '上一页')
        broad_terms = ('相关', '方向', '类专业', '哪些')
        follows_history = self.state.get('last_history_query') and any(term in text for term in broad_terms)
        if not follows_history and not any(term in text for term in history_terms):
            return None
        basic = self.state.get('profile', {}).get('basic_info', {})
        catalog = await asyncio.to_thread(self.major_catalog)
        regions = sorted({region for region, _, _ in catalog}, key=lambda region: (-len(region), region))
        province = next((region for region in regions if region in text), basic.get('province') or '')
        subject_types = ('物理类', '历史类', '理科', '文科')
        default_subject = basic.get('subject_type') if basic.get('province') == province else ''
        subject = next((label for label in subject_types if label in text), default_subject or '')
        names = history_major_names(catalog, province, subject)
        if not any(term in text for term in broad_terms):
            mentioned = [name for name in names if name in text]
            if mentioned:
                names = [name for name in mentioned if not any(name != other and name in other for other in mentioned)]
        return {'role': 'user', 'content': json.dumps({'history_major_catalog': names,
                'province': province, 'subject_type': subject}, ensure_ascii=False)}

    def compact_planner(self):
        return self.execution.get('scoped_plan') or (self.execution.get('planner_candidate_sources') and not self.state['plans'])

    def context(self, role, task=None):
        prompt_name = 'scoped_planner' if role == 'planner' and self.compact_planner() else role
        portfolio = self.execution.get('portfolio_brief') if role == 'planner' else None
        if portfolio:
            prompt_name = 'portfolio_planner'
        prompt = (Path(__file__).parent / 'prompts' / f'{prompt_name}.md').read_text(encoding='utf-8')
        data = {'memories': self.state['memories'], 'profile': effective_profile(self.state),
                'profile_version': self.state['profile_version'],
                'plan_authorized': self.authorized, 'task': task}
        if portfolio:
            data['portfolio'] = portfolio
        if role == 'coordinator':
            if self.preparing_plan_confirmation():
                prompt = ('本轮请先核对制表范围和画像。画像齐全时调用 request_confirmation 发出确认卡，'
                          '画像缺项时询问需要补充的字段。用户明确提供的新资料先保存。\n\n' + prompt)
            if self.authorized:
                prompt = ('本轮志愿方案操作已获得用户确认。招生历史查询交给 admissions。单独调查招生时直接调用 '
                          'delegate_task，设置 agent="admissions"、background=true，后端将等待报告并启动规划。'
                          '如果用户要求同一院校专业的历史和课程，使用 research_program。'
                          '用户点击确认不代表新增偏好。\n\n' + prompt)
                data['approved_plan'] = [
                    {'scope': item['text'], 'user_request': item.get('user_request')}
                    for item in self.execution.get('plan_confirmations', {}).values() if item.get('text')
                ]
            if self.state['plans']:
                latest = self.state['artifacts'][self.state['plans'][-1]]
                data['latest_plan'] = {'version': latest['plan_version'], 'count': len(latest['rows']),
                                       'scope': latest.get('selection_scope')}
                prompt = ('本对话已有志愿方案。局部修改直接调用对应的志愿编辑工具预览，'
                          '不要使用 request_confirmation 重做整表。询问为什么没有某个专业用 explain_plan_major。\n' + prompt)
            data['artifacts'] = [{k: a.get(k) for k in ('artifact_id', 'role', 'profile_version', 'missing')}
                                 for a in self.state['artifacts'].values()][-30:]
            latest_history = self.state.get('last_history_query', {})
            if latest_history.get('profile_version') == self.state['profile_version']:
                data['last_history_query'] = latest_history
        return [{'role': 'system', 'content': prompt}, {'role': 'user', 'content': json.dumps(data, ensure_ascii=False)}]

    def save_execution(self):
        ex = self.execution
        role = ex.get('role', 'coordinator')
        ex.setdefault('reads', {})[role] = {'artifacts': sorted(self.read_ids), 'sources': sorted(self.read_source_ids)}
        if self.parent:
            self.parent.save_execution()
            return
        ex.update(calls=self.calls, searches=self.searches, tool_calls=self.tool_calls,
                  authorized=self.authorized, delegation=self.delegation, reply=self.reply,
                  elapsed_seconds=self.base_elapsed + (time.monotonic() - self.started_at if self.started_at else 0))
        if self.persist:
            self.persist(self.state, deepcopy(ex))
        elif self.checkpoint:
            self.checkpoint(self.state)

    def activate(self, role, fresh=False):
        self.execution['role'] = role
        reads = self.execution.setdefault('reads', {}).get(role, {}) if not fresh else {}
        self.read_ids = set(reads.get('artifacts', []))
        self.read_source_ids = set(reads.get('sources', []))
        if fresh or role not in self.role_messages:
            messages = self.context(role, self.delegation if role != 'coordinator' else None)
            # On recovery, reconstruct from tool facts, never persist hidden model reasoning.
            if role == 'coordinator':
                messages.extend(self.recent_messages())
            facts = self.execution.get('observations', {}).get(role, [])[-20:] if not fresh else []
            messages.append({'role': 'user', 'content': json.dumps({'user_message': self.user_text,
                'completed_tools': facts, 'resumed': bool(facts)}, ensure_ascii=False)})
            if role == 'planner' and self.execution.get('history_plan_brief'):
                messages.append({'role': 'user', 'content': json.dumps(self.execution['history_plan_brief'], ensure_ascii=False)})
            self.role_messages[role] = messages
        if role == 'coordinator':
            self.messages = self.role_messages[role]

    async def advance(self, graph_state):
        ex = self.execution
        if not self.parent:
            if ex.get('saved_plan_id') and not self.has_pending_subtasks() and ex['phase'] == 'model':
                self.reply = self.saved_plan_reply()
                ex['phase'] = 'done'
                self.save_execution()
                return {'next_role': 'end'}
            self.start_background_jobs()
        if ex['phase'] == 'program_research':
            return await self.deliver_program_research()
        if ex['phase'] == 'plan_handoff':
            return await self.resolve_authorized_handoff()
        if ex['phase'] == 'portfolio':
            return await self.deliver_portfolio()
        if ex['phase'] == 'history_plan_prepare':
            return await self.prepare_history_plan()
        if ex['phase'] == 'scoped_plan_prepare':
            return await self.prepare_scoped_plan()
        role = ex['role']
        self.activate(role)
        messages = self.role_messages[role]
        if ex['phase'] == 'model':
            if role == 'coordinator':
                tasks = ex.get('parallel_tasks', {})
                if self.authorized and not ex.get('saved_plan_id') and tasks and all(
                        item['delegation']['agent'] == 'admissions' for item in tasks.values()):
                    return await self.resolve_authorized_handoff()
                self.append_subtask_status(messages)
            specialist_limit = MAX_PLANNER_CALLS if ex.get('portfolio_brief') else 2 if ex.get('scoped_plan') else 8
            if role != 'coordinator' and ex.get('specialist_calls', 0) >= specialist_limit:
                error = (f'规划 Agent 已尝试 {specialist_limit} 次，仍未交付合格的完整志愿表。'
                         if ex.get('portfolio_brief') else '子任务未在预算内交付产物')
                self.finish_specialist({'status': 'failed', 'error': error})
                self.save_execution()
                return {'next_role': 'end' if ex['phase'] == 'done' else 'continue'}
            if role != 'coordinator':
                ex['specialist_calls'] = ex.get('specialist_calls', 0) + 1
            message = await self.step(role, messages)
            calls = assistant_message(message).get('tool_calls', [])
            ex.update(phase='tools' if calls else 'model', pending=calls, index=0, terminal=None)
            if (not calls and role == 'coordinator'
                    and self.model_finish_reason == 'stop' and (message.content or '').strip()):
                if self.authorized:
                    if self.reply_event:
                        self.reply_event('reply_reset', {})
                    return await self.resolve_authorized_handoff()
                if self.preparing_plan_confirmation():
                    missing = missing_plan_fields(self.state)
                    if missing:
                        fields = '、'.join(PLAN_PROFILE_FIELDS[field] for field in missing)
                        self.reply = {'status': 'completed', 'text': f'生成志愿方案前，请先补充{fields}。'}
                    elif not ex.get('confirmation_card_reminded'):
                        ex['confirmation_card_reminded'] = True
                        messages.append({'role': 'user', 'content':
                            '请现在调用 request_confirmation 发出可点击的制表确认卡，并按用户要求传入候选范围。'})
                        self.save_execution()
                        return {'next_role': 'continue'}
                    else:
                        self.reply = {'status': 'insufficient_data', 'text': '本轮未能发出志愿方案确认卡。请重试制表请求。'}
                else:
                    self.reply = {'status': 'completed', 'text': message.content.strip()}
                ex['phase'] = 'done'
                self.save_execution()
                return {'next_role': 'end'}
            if not calls:
                retry = ('请直接给出完整答复。如果还有操作要执行，请调用对应工具。'
                         if role == 'coordinator' else '请调用角色工具交付研究成果。')
                messages.append({'role': 'user', 'content': retry})
            self.save_execution()
            return {'next_role': 'continue'}
        call = ex['pending'][ex['index']]
        started = time.monotonic()
        owner = self.parent or self
        call_number = ex.get('model_call_number', owner.calls)
        step_id = f"tool_{call_number}_{ex['index']}"
        if ex.get('terminal') is not None or (ex.get('portfolio_brief') and ex['index']):
            result = {'ok': False, 'error': '本轮已经提交或交接，请根据上一份工具结果继续。'}
            messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(result, ensure_ascii=False)})
        else:
            before = len(messages)
            message = SimpleNamespace(tool_calls=[SimpleNamespace(id=call['id'],
                function=SimpleNamespace(**call['function']))])
            terminal = await self.tools(role, message, messages, step_id)
            result = json.loads(messages[before]['content'])
            if terminal is not None:
                ex['terminal'] = terminal
        ex.setdefault('observations', {}).setdefault(role, []).append(
            {'tool': call['function']['name'], 'call_id': call['id'], 'result': result})
        owner.execution.setdefault('metrics', []).append({'step_id': step_id,
            'role': role, 'kind': 'tool', 'name': call['function']['name'], 'ok': result.get('ok', True),
            'duration_ms': (time.monotonic() - started) * 1000, 'usage': {},
            'error_code': None if result.get('ok', True) else 'tool_rejected'})
        ex['index'] += 1
        if ex['index'] == len(ex['pending']):
            terminal = ex['terminal']
            ex.update(phase='model', pending=[], index=0, terminal=None)
            ex.setdefault('reads', {})[role] = {'artifacts': sorted(self.read_ids), 'sources': sorted(self.read_source_ids)}
            if self.recovered:
                # Recovered tools are durable commands, not continuations of an in-memory
                # provider reasoning message. The next decision uses a fresh factual context.
                self.role_messages.pop(role, None)
            if role == 'coordinator' and terminal == 'end':
                ex['phase'] = 'done'
            elif role == 'coordinator' and terminal == 'program_research':
                ex['phase'] = terminal
            elif role == 'coordinator' and terminal:
                ex.pop('staged_rows', None)
                ex['specialist_calls'] = 0
                self.activate(terminal, fresh=True)
                ex.setdefault('observations', {})[terminal] = []
            elif role != 'coordinator' and isinstance(terminal, dict):
                self.finish_specialist(terminal)
        self.save_execution()
        return {'next_role': 'end' if ex['phase'] == 'done' else 'continue'}

    async def resolve_authorized_handoff(self):
        """Complete the required research and start planning without another routing decision."""
        ex = self.execution
        if ex['phase'] != 'plan_handoff':
            ex['phase'] = 'plan_handoff'
            self.save_execution()
        tasks = ex.get('parallel_tasks', {})
        # A planner that has already been delegated owns this run's submission.
        planners = [sid for sid, task in tasks.items() if task['delegation']['agent'] == 'planner']
        if planners and not ex.get('saved_plan_id'):
            await self.wait_tasks(planners, 'all')
        if ex.get('saved_plan_id'):
            self.reply = self.saved_plan_reply()
        elif planners or ex.get('observations', {}).get('planner'):
            outcome = tasks[planners[-1]].get('result', {}) if planners else {}
            self.reply = self.unsaved_plan_reply(outcome)
        else:
            admissions = [sid for sid, task in tasks.items() if task['delegation']['agent'] == 'admissions']
            if admissions:
                await self.wait_tasks(admissions, 'all')
            observations = ex.get('observations', {})
            results = [entry['result'] for entry in observations.get('coordinator', [])
                       if entry['tool'] == 'delegate_task' and entry['result'].get('role') == 'admissions']
            results.extend(tasks[sid]['result'] for sid in admissions)
            scope = self.confirmed_candidate_sources()
            stale_report = False
            for result in reversed(results):
                if not result.get('candidate_count'):
                    continue
                aid = result['artifact_id']
                try:
                    report = self.current_artifact(aid)
                except ValueError:
                    stale_report = True
                    continue
                sources = report['candidate_sources']
                if scope and any(sources.get(cid) != source for cid, source in scope.items()):
                    stale_report = True
                    continue
                if self.full_plan_requested():
                    self.execution['research_report_id'] = aid
                    return await self.deliver_portfolio()
                return await self.begin_report_plan(aid, sources, observations, tasks)

            error = next((result['error'] for result in reversed(results) if result.get('error')), None)
            if stale_report:
                text = '招生报告未覆盖已确认的候选或引用的历史来源已变化，方案未保存。'
            elif error:
                text = f'招生调查未完成。{error.rstrip("。")}。方案未保存。'
            else:
                lookups = [entry['result'] for entries in [
                    observations.get('admissions', []),
                    *(tasks[sid]['cursor'].get('observations', {}).get('admissions', []) for sid in admissions),
                ] for entry in entries if entry['tool'] == 'query_candidates' and entry['result'].get('ok')]
                if lookups and all(result.get('total') == 0 for result in lookups):
                    filters = list(dict.fromkeys('、'.join(filter(None, [
                        result.get('province', ''), result['filters'].get('subject_type', ''),
                        result['filters'].get('school', ''), result['filters'].get('major', ''),
                        result['filters'].get('city', ''), result['filters'].get('enrollment_type', ''),
                        '、'.join(map(str, result['filters'].get('years', []))),
                        f"{result['rank_year']} 年有位次" if result.get('rank_year') else '',
                    ])) for result in lookups if result.get('filters')))
                    text = '已完成的招生查询没有返回匹配候选。'
                    if filters:
                        text += '查过的条件包括' + '、'.join(f'「{item}」' for item in filters[-4:]) + '。'
                    text += '方案未保存。'
                else:
                    text = '本轮未取得带历史来源的候选报告，方案未保存。'
            self.reply = {'status': 'insufficient_data', 'text': text}
        ex['phase'] = 'done'
        self.save_execution()
        return {'next_role': 'end'}

    async def begin_report_plan(self, aid, sources, observations, tasks):
        course_results = [entry['result'] for entry in observations.get('coordinator', [])
                          if entry['tool'] == 'delegate_task' and entry['result'].get('role') == 'major_research']
        course_results.extend(task.get('result', {}) for task in tasks.values()
                              if task['delegation']['agent'] == 'major_research')
        other_reports = []
        for result in course_results:
            if result.get('artifact_id'):
                try:
                    other_reports.append(self.current_artifact(result['artifact_id']))
                except ValueError:
                    continue
        goal = '根据本轮招生报告和已确认的范围生成志愿方案，保留未核实事项。'
        self.delegation = await self.invoke_tool('coordinator', 'delegate_task', {
            'agent': 'planner', 'goal': goal,
            'artifact_ids': [aid, *dict.fromkeys(item['artifact_id'] for item in other_reports)][:10],
        }, 'automatic_plan_delegate')
        self.delegation['call_id'] = 'automatic_plan'
        self.execution['plan_handoff_candidate_sources'] = sources
        self.execution['phase'] = 'model'
        self.execution['specialist_calls'] = 0
        for name in ('staged_rows', 'history_plan_brief'):
            self.execution.pop(name, None)
        observations['planner'] = []
        self.activate('planner', fresh=True)
        evidence = await self.invoke_tool('planner', 'read_artifact', {'artifact_id': aid}, 'automatic_plan_read')
        approved = list(self.execution['plan_confirmations'].values())
        brief = {'approved_requests': [{key: item.get(key) for key in ('user_request', 'text')} for item in approved],
                 'admissions_report': evidence,
                 'instruction': '后端已读取招生报告。直接用其中的候选和历史来源提交方案，年份由已确认的画像自动填入。'}
        self.execution['history_plan_brief'] = brief
        self.role_messages['planner'].append({'role': 'user', 'content': json.dumps(brief, ensure_ascii=False)})
        self.execution['metrics'].extend({'step_id': step_id, 'role': role, 'kind': 'tool',
            'name': name, 'ok': True, 'duration_ms': 0}
            for step_id, role, name in [('automatic_plan_delegate', 'coordinator', 'delegate_task'),
                                        ('automatic_plan_read', 'planner', 'read_artifact')])
        self.save_execution()
        return {'next_role': 'continue'}

    def unsaved_plan_reply(self, result):
        ex = self.execution
        entries = list(ex.get('observations', {}).get('planner', []))
        for task in ex.get('parallel_tasks', {}).values():
            entries.extend(task['cursor'].get('observations', {}).get('planner', []))
        for entry in reversed(entries):
            review_id = entry['result'].get('review_id')
            review = self.state['artifacts'].get(review_id, {})
            if entry['tool'] == 'submit_plan' and review.get('blocking'):
                reasons = list(dict.fromkeys(issue['description'] for issue in review['issues']
                                             if issue['severity'] == 'blocking'))
                return {'status': 'insufficient_data', 'review_id': review_id,
                        'text': '方案审核未通过，暂未保存。' + '\n\n' + '\n'.join(f'- {reason}' for reason in reasons)}
        detail = result.get('error') or result.get('summary')
        if not detail:
            tool_error = next((entry['result'].get('error') for entry in reversed(entries)
                               if entry['tool'] == 'submit_plan' and entry['result'].get('error')), None)
            detail = tool_error or '规划 Agent 未提交可保存的方案。'
        return {'status': 'insufficient_data', 'text': '方案未保存。' + detail}

    async def deliver_portfolio(self):
        # Confirmed edits are exact commands. New plans must come from a planner model call.
        ex = self.execution
        approval = next(iter(ex['plan_confirmations'].values()))
        started = time.monotonic()
        edit = 'edit' in approval
        step = ('portfolio_submit', 'planner', 'submit_plan') if edit else (
            'portfolio_screen', 'admissions', 'prepare_portfolio')

        def record_step(ok):
            step_id, role, name = step
            ex['metrics'].append({'step_id': step_id, 'role': role, 'kind': 'tool', 'name': name, 'ok': ok,
                                  'duration_ms': (time.monotonic() - started) * 1000})

        try:
            self.read_ids, self.read_source_ids = set(), set()
            args = await self.prepare_portfolio(approval)
            if not edit:
                record_step(True)
                step = ('portfolio_delegate', 'coordinator', 'delegate_task')
                started = time.monotonic()
                self.delegation = await self.invoke_tool('coordinator', 'delegate_task', {
                    'agent': 'planner', 'goal': '按已确认的意愿，从候选池中选校、取舍专业、排序并修正审核问题。',
                    'artifact_ids': [ex['portfolio_metadata']['pool_report_id']],
                }, step[0])
                self.delegation['call_id'] = 'automatic_plan'
                self.state['subtasks'][self.delegation['subtask_id']]['max_model_calls'] = MAX_PLANNER_CALLS
                record_step(True)
                ex.update(role='planner', phase='model', specialist_calls=0, pending=[], index=0, terminal=None)
                ex['observations']['planner'] = []
                self.role_messages.pop('planner', None)
                self.save_execution()
                return {'next_role': 'continue'}
            result = await self.invoke_tool('planner', 'submit_plan', args, step[0])
            if result.get('ok', True):
                self.reply = self.saved_plan_reply()
            else:
                ex['observations'].setdefault('planner', []).append({'tool': 'submit_plan', 'result': result})
                self.reply = self.unsaved_plan_reply(result)
        except ValueError as exc:
            self.reply = {'status': 'insufficient_data', 'text': f'{exc}未保存新方案。'}
        record_step(bool(ex.get('saved_plan_id')))
        ex['phase'] = 'done'
        self.save_execution()
        return {'next_role': 'end'}

    def saved_plan_reply(self):
        plan = self.state['artifacts'][self.execution['saved_plan_id']]
        review = self.state['artifacts'][plan['review_id']]
        text = f"已保存第 {plan['plan_version']} 版志愿方案，共 {len(plan['rows'])} 条候选。"
        if stats := plan.get('coverage'):
            text += f"覆盖 {stats['schools']} 所学校，历史中位和最近位次均覆盖的有 {stats['reachable']} 项。"
            if stats['count'] < stats['capacity']:
                text += f"还有 {stats['capacity'] - stats['count']} 个空位。"
        if plan['excluded']:
            text += f"另有 {len(plan['excluded'])} 条因条件不符已排除。"
        if review['missing']:
            text += '待核实事项包括' + '、'.join(review['missing']) + '。'
        return {'status': 'completed', 'text': text + '可在志愿方案中查看方案及来源。',
                'artifact_id': plan['artifact_id']}

    def finish_specialist(self, result):
        subtask = self.state.get('subtasks', {}).get(self.delegation.get('subtask_id'))
        if subtask:
            subtask['status'] = 'completed' if result.get('artifact_id') else 'failed'
            subtask['output_artifact_ids'] = [result['artifact_id']] if result.get('artifact_id') else []
            subtask['error'] = result.get('error')
        if self.parent:
            self.parent.execution['parallel_tasks'][self.delegation['subtask_id']]['result'] = result
            self.execution['phase'] = 'done'
            return
        if self.delegation.get('call_id') == 'automatic_plan':
            self.reply = self.saved_plan_reply() if self.execution.get('saved_plan_id') else self.unsaved_plan_reply(result)
            self.execution['phase'] = 'done'
            return
        if self.delegation.get('call_id') == 'program_plan':
            if self.execution.get('saved_plan_id'):
                self.reply = self.saved_plan_reply()
            else:
                self.reply = {'status': 'insufficient_data', 'text': '招生报告已保存，方案未能保存。'}
            self.reply['text'] += '\n\n' + self.program_section('major_research')[1]
            self.execution['phase'] = 'done'
            return
        if self.execution.get('scoped_plan') or (
                self.execution.get('history_plan') and self.delegation.get('call_id') == 'selected_history_plan'):
            artifact = self.state['artifacts'].get(result.get('artifact_id'), {})
            if 'rows' in artifact:
                self.reply = self.saved_plan_reply()
            else:
                self.reply = {'status': 'insufficient_data', 'text': '所选候选的历史记录已保存，当前资料或执行结果尚不足以形成方案。'}
            self.execution['phase'] = 'done'
            return
        call_id = self.delegation['call_id']
        for message in self.role_messages.get('coordinator', []):
            if message.get('role') == 'tool' and message.get('tool_call_id') == call_id:
                message['content'] = json.dumps(result, ensure_ascii=False)
        for observation in self.execution.get('observations', {}).get('coordinator', []):
            if observation['call_id'] == call_id:
                observation['result'] = result
        self.activate('coordinator')
        self.execution.update(phase='model', pending=[], index=0, terminal=None)

    async def prepare_history_plan(self):
        # The authenticated UI selected a single database candidate and the user
        # confirmed its scope. Prepare the evidence, then let the planner draft.
        result = await self.invoke_tool('admissions', 'query_candidates', {}, 'history_plan_query')
        report = result.get('history_report')
        self.execution['metrics'].append({'step_id': 'history_plan_query', 'role': 'admissions',
            'kind': 'tool', 'name': 'query_candidates', 'ok': bool(report), 'duration_ms': 0})
        if not report:
            self.reply = {'status': 'insufficient_data', 'text': '所选候选在当前省份和科类下已无可用历史记录，请重新选择。'}
            self.execution['phase'] = 'done'
            self.save_execution()
            return {'next_role': 'end'}

        aid = report['artifact_id']
        self.delegation = await self.invoke_tool('coordinator', 'delegate_task', {
            'agent': 'planner', 'goal': '为所选候选拟一份带历史来源的志愿方案。保留资格、计划和费用未知项。',
            'artifact_ids': [aid],
        }, 'history_plan_delegate')
        self.delegation['call_id'] = 'selected_history_plan'
        self.execution['planner_candidate_sources'] = self.current_artifact(aid)['candidate_sources']
        self.activate('planner', fresh=True)
        evidence = await self.invoke_tool('planner', 'read_artifact', {'artifact_id': aid}, 'history_plan_read')
        candidate = evidence['candidates'][0]
        brief = {
            '历史来源已读取，可以直接调用': 'submit_plan',
            'candidate_id': candidate['candidate_id'], 'source_ids': [candidate['source_id']],
            '院校': candidate['university_name'], '专业': candidate['major_name'],
            '历年位次': [(row['year'], row['min_rank']) for row in candidate.get('admission_history', [])],
            '待核实': report['missing'],
        }
        self.role_messages['planner'].append({'role': 'user', 'content': json.dumps(brief, ensure_ascii=False)})
        self.execution['metrics'].append({'step_id': 'history_plan_read', 'role': 'planner',
            'kind': 'tool', 'name': 'read_artifact', 'ok': True, 'duration_ms': 0})
        self.execution.update(phase='model', pending=[], index=0, terminal=None, history_plan_brief=brief)
        self.save_execution()
        return {'next_role': 'continue'}

    async def prepare_scoped_plan(self):
        scope = self.confirmed_candidate_sources()
        profile = effective_profile(self.state)
        basic = profile['basic_info']
        missing = [int(cid) for cid, sid in scope.items()
                   if self.state['candidates'].get(cid, {}).get('source_id') != sid
                   or self.state['profile_version'] not in self.state['source_versions'].get(sid, [])
                   or sid not in self.state['sources']]
        if missing:
            started = time.monotonic()
            result = await asyncio.to_thread(self.query, history_candidate_ids=missing, limit=len(missing),
                province=basic['province'], subject_type=basic['subject_type'])
            refreshed = result.get('candidates', []) if result.get('ok') else []
            matches = {str(c['candidate_id']): c['source_id'] for c in refreshed}
            valid = matches == {str(cid): scope[str(cid)] for cid in missing}
            self.execution['metrics'].append({'step_id': 'scoped_plan_refresh', 'role': 'admissions',
                'kind': 'tool', 'name': 'query_candidates', 'ok': valid,
                'duration_ms': (time.monotonic() - started) * 1000})
            if not valid:
                self.reply = {'status': 'insufficient_data', 'text': '已确认候选的历史证据发生变化，请重新选择并确认后生成方案。'}
                self.execution['phase'] = 'done'
                self.save_execution()
                return {'next_role': 'end'}
            self.store_candidates(refreshed)

        candidates = self.known_candidates([int(cid) for cid in scope])
        details = [self.qualified_detail(candidate, profile, basic['target_year']) for candidate in candidates]
        rows = [row for row in details if not row['differences']]
        if any(row['eligibility'] == 'conflicting' for row in rows):
            validation = {'rows': rows, 'excluded': [row for row in details if row['differences']], 'errors': []}
            review_id, review = self.record_plan_review(validation, target_year=basic['target_year'],
                                                        source_ids=list(scope.values()))
            explanations = [describe_policy_conflict(item, with_links=True) for item in review['policy_conflicts']]
            text = '\n\n'.join([*explanations, '相关来源仍需核对，方案暂未保存。'])
            self.reply = {'status': 'insufficient_data', 'text': text, 'review_id': review_id}
            self.execution['phase'] = 'done'
            self.save_execution()
            return {'next_role': 'end'}
        report = self.artifact('admissions', {'findings': '已准备确认范围内的历史录取证据。',
            'candidate_sources': scope, 'source_ids': list(scope.values()), 'missing': []})
        aid = report['artifact_id']
        approval = next(iter(self.execution['plan_confirmations'].values()))
        self.delegation = await self.invoke_tool('coordinator', 'delegate_task', {
            'agent': 'planner', 'goal': '仅为本轮确认的候选生成志愿方案，按用户要求排序并解释取舍。',
            'artifact_ids': [aid],
        }, 'scoped_plan_delegate')
        self.delegation['call_id'] = 'scoped_plan'
        brief = {'原始制表需求': approval.get('user_request', ''), '已确认候选': [
            {**{k: c[k] for k in ('candidate_id', 'university_name', 'major_name', 'eligibility', 'differences', 'unverified')},
            **{k: c['historical_risk'][k] for k in ('reference_rank', 'rank_margin')}} for c in details]}
        self.execution.update(phase='model', pending=[], index=0, terminal=None, history_plan_brief=brief)
        self.activate('planner', fresh=True)
        await self.invoke_tool('planner', 'read_artifact', {'artifact_id': aid}, 'scoped_plan_read')
        self.save_execution()
        return {'next_role': 'continue'}

    def build_graph(self):
        graph = StateGraph(GraphState)
        graph.add_node('advance', self.advance)
        graph.add_edge(START, 'advance')
        graph.add_conditional_edges('advance', lambda s: s['next_role'], {'continue': 'advance', 'end': END})
        return graph.compile()

    async def run(self, text, confirmed_ids=()):
        if getattr(self, '_has_run', False) and self.execution.get('phase') == 'done':
            self.execution, self.role_messages, self.base_elapsed = {}, {}, 0
            self.recovered = False
            self.history_candidate_id = None
            self.history_plan = False
        self._has_run = True
        self.user_text = text
        self.durable_mode = True
        self.started_at = time.monotonic()
        if self.execution.get('initialized'):
            self.calls = self.execution.get('calls', 0)
            self.searches = self.execution.get('searches', 0)
            self.tool_calls = self.execution.get('tool_calls', 0)
            legacy_confirmations = self.execution.pop('research_confirmations', {})
            self.execution.setdefault('plan_confirmations', {
                cid: {**item, 'kind': 'plan'} for cid, item in legacy_confirmations.items() if item.get('history_plan')
            })
            self.authorized = self.execution.get('authorized', False) and bool(self.execution['plan_confirmations'])
            self.history_candidate_id = self.execution.get('history_candidate_id')
            self.history_plan = bool(self.execution.get('history_plan'))
            self.delegation = self.execution.get('delegation')
            self.reply = self.execution.get('reply')
            self.activate(self.execution['role'])
        else:
            self.query_cache.clear()
            self.risk_cache.clear()
            self.authorized = False
            self.reply = None
            self.calls = self.searches = self.tool_calls = 0
            self.read_ids, self.read_source_ids = set(), set()
            if len(confirmed_ids) != len(set(confirmed_ids)):
                raise ValueError('确认编号重复')
            # Confirmation IDs originate from authenticated UI input, never from model tools.
            confirmations = []
            for cid in confirmed_ids:
                pending = self.state['pending'].get(cid)
                if not pending or pending['kind'] not in {'hard', 'plan'}:
                    raise ValueError('确认项不存在或已使用')
                if pending['kind'] == 'hard' and pending.get('profile_version', self.state['profile_version']) != self.state['profile_version']:
                    raise ValueError('硬约束提案已过期，请重新提出')
                confirmations.append((cid, pending))
            budget_values = {p['value'] for _, p in confirmations if p.get('field') == 'annual_budget_max'}
            if len(budget_values) > 1:
                raise ValueError('不能同时确认互相冲突的预算提案')
            history_references = {p.get('history_candidate_id') for _, p in confirmations} - {None}
            if len(history_references) > 1:
                raise ValueError('不同历史候选的志愿方案请分别确认')
            plans = {cid: pending for cid, pending in confirmations if pending['kind'] == 'plan'}
            if len(plans) > 1:
                raise ValueError('已有明确候选范围的志愿方案请分别确认')
            resulting_version = self.state['profile_version'] + sum(p['kind'] == 'hard' for _, p in confirmations)
            if any(p['kind'] == 'plan' and p['profile_version'] != resulting_version for _, p in confirmations):
                raise ValueError('画像已变化，请重新确认志愿方案范围')
            if any(p['kind'] == 'plan' for _, p in confirmations):
                require_plan_profile(self.state)
            for cid, pending in confirmations:
                if pending['kind'] == 'hard':
                    self.state['memories'].append({**pending, 'confirmed': True})
                    self.state['profile_version'] += 1
            for cid, pending in confirmations:
                if pending['kind'] == 'plan':
                    self.authorized = True
                    self.history_candidate_id = pending.get('history_candidate_id') or self.history_candidate_id
                    self.history_plan = bool(pending.get('history_plan')) or self.history_plan
                del self.state['pending'][cid]
            self.execution.update(initialized=True, role='coordinator', phase='model', observations={}, metrics=[])
            if self.history_candidate_id:
                self.execution['history_candidate_id'] = self.history_candidate_id
                if self.history_plan:
                    self.execution['history_plan'] = True
                    if self.authorized:
                        self.execution['phase'] = 'history_plan_prepare'
            if self.authorized:
                self.execution['plan_confirmations'] = plans
                approval = next(iter(plans.values()))
                if ('selection_scope' in approval and not approval.get('needs_research')) or 'edit' in approval:
                    self.execution.update(phase='portfolio', role='planner')
                elif approval.get('candidate_sources') and not self.state['plans'] and not approval.get('needs_research'):
                    self.execution.update(phase='scoped_plan_prepare', scoped_plan=True)
            self.messages = self.context('coordinator') + self.recent_messages()
            self.messages.append({'role': 'user', 'content': text})
            self.role_messages['coordinator'] = self.messages
            self.save_execution()
        own_client = self.client is None
        try:
            edit_only = self.execution.get('phase') == 'portfolio' and any(
                'edit' in item for item in self.execution.get('plan_confirmations', {}).values())
            if own_client and not edit_only:
                self.client = create_client(self.settings)
                self.stream_replies = True
            remaining = RUN_TIMEOUT_SECONDS - self.base_elapsed
            if remaining <= 0:
                raise BudgetExceeded('总执行时间已耗尽')
            async with asyncio.timeout(remaining):
                if self.execution.get('phase') != 'done':
                    if self.execution.get('quota_exhausted'):
                        raise QuotaExhausted
                    self.graph_task = asyncio.create_task(self.build_graph().ainvoke({}, {'recursion_limit': 200}))
                    try:
                        await self.graph_task
                    except asyncio.CancelledError:
                        if self.execution.get('quota_exhausted') and not asyncio.current_task().cancelling():
                            raise QuotaExhausted from None
                        raise
                    if self.execution.get('quota_exhausted'):
                        raise QuotaExhausted
        except QuotaExhausted as exc:
            reason, message = provider_failure(exc)
            self.reply = {'status': 'failed', 'text': message, 'provider_error': reason}
            if self.execution.get('saved_plan_id'):
                self.reply.update(self.saved_plan_reply())
                self.reply['text'] += message
        except (BudgetExceeded, TimeoutError) as exc:
            reason = str(exc) or '总执行时间已耗尽'
            if self.execution.get('saved_plan_id'):
                self.reply = self.saved_plan_reply()
                self.reply['text'] += f'其余调查因{reason}停止。'
            elif self.delegation and self.delegation.get('call_id') == 'automatic_plan':
                self.reply = self.unsaved_plan_reply({'error': f'规划阶段因{reason}停止。'})
                self.reply['status'] = 'degraded'
            else:
                self.reply = {'status': 'degraded', 'text': f'{reason}，本轮调查未完成。已保存的研究成果仍可查看。'}
        except (APIConnectionError, RateLimitError, InternalServerError,
                AuthenticationError, PermissionDeniedError, NotFoundError, ModelConfigurationError) as exc:
            reason, message = provider_failure(exc)
            if reason in {'rate_limit', 'connection', 'service'}:
                self.save_execution()
                raise TransientFailure(reason, message) from None
            self.reply = {'status': 'failed', 'text': message, 'provider_error': reason}
        except asyncio.CancelledError:
            raise
        except Exception:
            self.reply = {'status': 'failed', 'text': '本轮模型或执行服务不可用，未完成调查。'}
        finally:
            await self.stop_background_jobs()
            if own_client and self.client is not None:
                try:
                    await self.client.close()
                except Exception:
                    pass
                self.client = None
        if self.reply is None:
            self.reply = {'status': 'failed', 'text': '执行未交付最终回答。'}
        for sid, item in self.execution.get('parallel_tasks', {}).items():
            if 'result' not in item:
                item['result'] = {'status': 'cancelled', 'error': '主任务已结束，子任务未完成'}
                self.state['subtasks'][sid].update(**item['result'])
        if not self.execution.get('conversation_saved'):
            self.state['conversation'].extend([{'role': 'user', 'content': text},
                {'role': 'assistant', 'content': self.reply['text'],
                 **({'run_id': self.state['run_id']} if self.state.get('run_id') else {}),
                 **({'artifact_id': self.execution['saved_plan_id']} if self.execution.get('saved_plan_id') else {})}])
            self.execution['conversation_saved'] = True
        self.execution['phase'] = 'done'
        self.save_execution()
        return self.reply
