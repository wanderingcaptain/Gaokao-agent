"""Four-role runtime with serial handoffs and checkpointed parallel subtasks."""
import asyncio
import json
import time
from copy import copy, deepcopy
from types import SimpleNamespace
from openai import (APIConnectionError, AuthenticationError, InternalServerError,
                    NotFoundError, PermissionDeniedError, RateLimitError)
from pathlib import Path
from typing import TypedDict
from pydantic import ValidationError
from langgraph.graph import StateGraph, START, END
from providers.client import ModelConfigurationError, ModelSettings, create_client, request_options, assistant_message
from agents.schemas import tool_definitions
from tools.research_session import ResearchTools
from tools.planning import effective_profile
from services.qualification import lookup_policies
from agents.research import search_web, query_history


class GraphState(TypedDict, total=False):
    next_role: str


RUN_TIMEOUT_SECONDS = 15 * 60


class BudgetExceeded(Exception):
    pass


class TransientFailure(Exception):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def provider_failure(exc):
    if getattr(exc, 'code', None) == 'insufficient_quota':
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


class MultiAgentRuntime(ResearchTools):
    def __init__(self, state, *, client=None, settings=None, search=search_web, query=query_history,
                 max_calls=24, max_searches=8, checkpoint=None, execution=None, persist=None,
                 policies=lookup_policies):
        self.state = state
        # Legacy sessions need a fresh query before old unversioned evidence can be reused.
        self.state.setdefault('source_versions', {})
        self.settings = settings or ModelSettings.from_env()
        self.client = client
        self.stream_replies = False
        self.reply_event = None
        self.debug_trace = None
        self.search, self.query = search, query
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
            await child.build_graph().ainvoke({}, {'recursion_limit': 100})
        except BudgetExceeded as exc:
            child.finish_specialist({'status': 'failed', 'error': str(exc)})
            child.save_execution()
        except (APIConnectionError, RateLimitError, InternalServerError,
                AuthenticationError, PermissionDeniedError, NotFoundError) as exc:
            _, message = provider_failure(exc)
            child.finish_specialist({'status': 'failed', 'error': message})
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

    async def step(self, role, messages):
        owner = self.parent or self
        if owner.calls >= self.max_calls:
            raise BudgetExceeded('模型调用预算用尽')
        owner.calls += 1
        call_number = owner.calls
        self.execution['model_call_number'] = call_number
        started = time.monotonic()
        if self.durable_mode:
            self.save_execution()
        tools = tool_definitions(role)
        if role == 'coordinator' and self.authorized:
            unavailable = {'request_confirmation', 'update_profile'}
            if any(self.user_text == '确认：' + item.get('text', '')
                   for item in self.execution.get('plan_confirmations', {}).values()):
                unavailable.add('propose_memory')
            tools = [tool for tool in tools if tool['function']['name'] not in unavailable]
        model_step_id = f'model_{call_number}'
        trace = self.debug_trace
        try:
            options = request_options(self.settings, temperature=.15, max_tokens=3000)
            streaming = bool(role == 'coordinator' and self.reply_event and self.stream_replies)
            if trace:
                debug_messages = []
                for message in messages:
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
            if streaming:
                response = await self.stream_reply(messages, tools, options)
            else:
                response = await self.client.chat.completions.create(messages=messages,
                    tools=tools, tool_choice='auto', **options)
        except asyncio.CancelledError:
            if trace:
                trace.end(model_step_id, 'cancelled')
            raise
        except Exception as exc:
            if trace:
                code, error = provider_failure(exc)
                trace.end(model_step_id, 'failed', {'error': error}, {'error_code': code})
            if self.durable_mode:
                owner.execution.setdefault('metrics', []).append({'step_id': model_step_id,
                    'role': role, 'kind': 'model', 'name': self.settings.model, 'ok': False,
                    'duration_ms': (time.monotonic() - started) * 1000,
                    'usage': {}, 'error_code': type(exc).__name__})
                self.save_execution()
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
        messages.append(assistant_message(message))
        return message

    async def stream_reply(self, messages, tools, options):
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
                            if not calls:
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
        if finish_reason not in {'stop', 'tool_calls'} and calls:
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
                else:
                    result = await self.invoke_tool(role, name, json.loads(call.function.arguments), step_id, call.id)
                    if result.get('ok') is False:
                        pass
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
                    elif name in {'submit_report', 'submit_plan'}:
                        terminal = result
                    elif name == 'request_confirmation':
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

    def context(self, role, task=None):
        prompt = (Path(__file__).parent / 'prompts' / f'{role}.md').read_text()
        data = {'memories': self.state['memories'], 'profile': effective_profile(self.state),
                'profile_version': self.state['profile_version'],
                'plan_authorized': self.authorized, 'task': task}
        if role == 'coordinator':
            if self.authorized:
                prompt = ('本轮志愿表操作已获得用户确认。按已确认的制表范围推进。'
                          '用户点击确认不代表新增偏好。\n\n' + prompt)
                data['approved_plan'] = [
                    {'scope': item['text'], 'user_request': item.get('user_request')}
                    for item in self.execution.get('plan_confirmations', {}).values() if item.get('text')
                ]
            data['artifacts'] = [{k: a.get(k) for k in ('artifact_id', 'role', 'profile_version', 'missing')}
                                 for a in self.state['artifacts'].values()][-30:]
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
                messages.extend(self.state['conversation'][-20:])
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
            self.start_background_jobs()
        if ex['phase'] == 'history_plan_prepare':
            return await self.prepare_history_plan()
        role = ex['role']
        self.activate(role)
        messages = self.role_messages[role]
        if ex['phase'] == 'model':
            if role == 'coordinator':
                self.append_subtask_status(messages)
            if role != 'coordinator' and ex.get('specialist_calls', 0) >= 8:
                self.finish_specialist({'status': 'failed', 'error': '子任务未在预算内交付产物'})
                self.save_execution()
                return {'next_role': 'end' if ex['phase'] == 'done' else 'continue'}
            if role != 'coordinator':
                ex['specialist_calls'] = ex.get('specialist_calls', 0) + 1
            message = await self.step(role, messages)
            calls = assistant_message(message).get('tool_calls', [])
            ex.update(phase='tools' if calls else 'model', pending=calls, index=0, terminal=None)
            if (not calls and role == 'coordinator'
                    and self.model_finish_reason == 'stop' and (message.content or '').strip()):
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
        if ex.get('terminal') is not None:
            result = {'ok': False, 'error': '本轮已经结束或交接，后续工具未执行'}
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
            elif role == 'coordinator' and terminal:
                ex['specialist_calls'] = 0
                self.activate(terminal, fresh=True)
                ex.setdefault('observations', {})[terminal] = []
            elif role != 'coordinator' and isinstance(terminal, dict):
                self.finish_specialist(terminal)
        self.save_execution()
        return {'next_role': 'end' if ex['phase'] == 'done' else 'continue'}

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
        if self.execution.get('history_plan') and self.delegation.get('call_id') == 'selected_history_plan':
            artifact = self.state['artifacts'].get(result.get('artifact_id'), {})
            if 'rows' in artifact:
                self.reply = {'status': 'completed', 'text': '已保存所选候选的志愿研究草案。请在研究成果中查看历史来源与待核实的报考条件。'}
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
            'agent': 'planner', 'goal': '为所选候选拟一份带历史来源的志愿研究草案。保留资格、计划和费用未知项。',
            'artifact_ids': [aid],
        }, 'history_plan_delegate')
        self.delegation['call_id'] = 'selected_history_plan'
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
                raise ValueError('不同历史候选的志愿草案请分别确认')
            resulting_version = self.state['profile_version'] + sum(p['kind'] == 'hard' for _, p in confirmations)
            if any(p['kind'] == 'plan' and p['profile_version'] != resulting_version for _, p in confirmations):
                raise ValueError('画像已变化，请重新确认志愿表范围')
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
                self.execution['plan_confirmations'] = {
                    cid: pending for cid, pending in confirmations if pending['kind'] == 'plan'
                }
            self.messages = self.context('coordinator') + self.state['conversation'][-20:]
            self.messages.append({'role': 'user', 'content': text})
            self.role_messages['coordinator'] = self.messages
            self.save_execution()
        own_client = self.client is None
        try:
            if own_client:
                self.client = create_client(self.settings)
                self.stream_replies = True
            remaining = RUN_TIMEOUT_SECONDS - self.base_elapsed
            if remaining <= 0:
                raise BudgetExceeded('总执行时间已耗尽')
            async with asyncio.timeout(remaining):
                if self.execution.get('phase') != 'done':
                    await self.build_graph().ainvoke({}, {'recursion_limit': 200})
        except (BudgetExceeded, TimeoutError):
            self.reply = {'status': 'degraded', 'text': '本轮预算已耗尽；已完成产物保留，未完成部分不能视为核实。'}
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
                {'role': 'assistant', 'content': self.reply['text']}])
            self.execution['conversation_saved'] = True
        self.execution['phase'] = 'done'
        self.save_execution()
        return self.reply
