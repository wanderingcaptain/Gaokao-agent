"""Exercise concurrent tool handoffs through the real orchestration graph."""
import asyncio
import json
import unittest
from types import SimpleNamespace as NS

import httpx
from openai import PermissionDeniedError

from agents.runtime import MultiAgentRuntime, new_state
from test_multi_agent import SETTINGS, candidate, plan_profile


def response(*calls, text=''):
    return NS(choices=[NS(finish_reason='tool_calls' if calls else 'stop',
        message=NS(content=text, tool_calls=[
            NS(id=call_id, function=NS(name=name, arguments=json.dumps(args)))
            for call_id, name, args in calls
        ]))])


class ParallelAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_background_quota_interrupts_an_inflight_coordinator(self):
        resumed = asyncio.Event()
        coordinator_cancelled = asyncio.Event()
        calls = []

        async def create(**kwargs):
            names = {tool['function']['name'] for tool in kwargs['tools']}
            if 'delegate_task' in names:
                calls.append('coordinator')
                if len(calls) == 1:
                    return response(('background', 'delegate_task', {
                        'agent': 'major_research', 'goal': '查询课程', 'background': True}))
                resumed.set()
                try:
                    await asyncio.Future()
                finally:
                    coordinator_cancelled.set()
            calls.append('major_research')
            await resumed.wait()
            raise PermissionDeniedError('out of credits', response=httpx.Response(403,
                request=httpx.Request('POST', 'https://example.org')), body={'code': 'insufficient_quota'})

        rt = MultiAgentRuntime(new_state(), client=NS(chat=NS(completions=NS(create=create))), settings=SETTINGS)
        reply = await asyncio.wait_for(rt.run('查询课程'), timeout=3)
        self.assertEqual(reply['provider_error'], 'quota')
        self.assertEqual(reply['status'], 'failed')
        self.assertTrue(coordinator_cancelled.is_set())
        self.assertEqual(sorted(calls), ['coordinator', 'coordinator', 'major_research'])
        self.assertTrue(rt.execution['quota_exhausted'])
        self.assertFalse(rt.has_pending_subtasks())

        # Resume the checkpoint as if the worker exited just after receiving the error.
        execution = {**rt.execution, 'phase': 'model', 'reply': None, 'conversation_saved': False}
        restored = MultiAgentRuntime(rt.state, execution=execution, settings=SETTINGS, client=rt.client)
        before = list(calls)
        result = await restored.run('查询课程')
        self.assertEqual(result['provider_error'], 'quota')
        self.assertEqual(calls, before)

    async def test_authorized_background_report_handoff(self):
        for outcome in ('saved', 'oversized', 'no_candidates', 'rejected'):
            with self.subTest(outcome=outcome):
                await self.check_background_handoff(outcome)

    async def check_background_handoff(self, outcome):
        state = new_state()
        state['profile'] = plan_profile()
        state['pending']['approval'] = {'kind': 'plan', 'profile_version': 1, 'user_request': '只查计算机并制表'}
        steps = ['coordinator']
        optional_started = asyncio.Event()
        main_returned = asyncio.Event()
        candidates = [] if outcome == 'no_candidates' else [candidate()]
        if outcome == 'oversized':
            candidates = [
                {**candidate(), 'candidate_id': index + 1, 'source_id': f'db{index + 1}',
                 'major_name': f'计算机专业{index // 20}',
                 'admission_history': [{'year': 2025, 'min_rank': (20000, 17500, 24000)[index % 3]}]}
                for index in range(100)
            ]

        async def create(**kwargs):
            names = {tool['function']['name'] for tool in kwargs['tools']}
            if 'delegate_task' in names:
                if steps == ['coordinator']:
                    steps.append('started')
                    # The unrelated branch exercises the early-text fallback path.
                    return response(
                        ('major', 'delegate_task', {'agent': 'major_research', 'goal': '课程可后补', 'background': True}),
                        ('admissions', 'delegate_task', {'agent': 'admissions', 'goal': '查录取', 'background': True}),
                    )
                await optional_started.wait()
                main_returned.set()
                return response(text='调查已开始。')
            if 'query_candidates' in names:
                await main_returned.wait()
                if 'admissions_query' not in steps:
                    steps.append('admissions_query')
                    if outcome == 'oversized':
                        return response(*[(f'query{i}', 'query_candidates', {
                            'major': f'计算机专业{i}', 'limit': 20}) for i in range(5)])
                    return response(('query', 'query_candidates', {'major': '计算机'}))
                args = {'findings': '本轮招生报告'}
                if outcome == 'no_candidates':
                    args['missing'] = ['没有候选']
                else:
                    args['candidate_ids'] = [c['candidate_id'] for c in candidates]
                    if outcome == 'oversized':
                        args['candidate_ids'].append(1)
                steps.append('admissions_report')
                return response(('report', 'submit_report', args))
            if 'submit_plan' in names:
                self.assertIn('admissions_report', steps)
                if 'planner' in steps:
                    return response(('request_repair', 'submit_report', {'findings': '审核后需补查', 'missing': ['证据']}))
                self.assertIn('admissions_report', kwargs['messages'][-1]['content'])
                if outcome == 'oversized':
                    report = json.loads(kwargs['messages'][-1]['content'])['admissions_report']
                    self.assertEqual(len(report['candidates']), 50)
                    self.assertEqual(len(report['source_ids']), 50)
                    self.assertEqual({(c['major_name'], c['reference_rank']) for c in report['candidates']},
                                     {(f'计算机专业{i}', rank) for i in range(5) for rank in (17500, 20000, 24000)})
                steps.append('planner')
                sources = ['fabricated'] if outcome == 'rejected' else ['db1']
                return response(('save', 'submit_plan', {'strategy': '按历史位次', 'rows': [{
                    'candidate_id': 1, 'reason': '参考历史', 'tradeoffs': '资格待核实', 'source_ids': sources}]}))
            optional_started.set()
            await asyncio.Future()

        def query(**kwargs):
            matches = [c for c in candidates if kwargs['major'] in c['major_name']]
            return {'ok': True, 'candidates': matches, 'total': len(matches), 'province': kwargs['province']}

        runtime = MultiAgentRuntime(state, client=NS(chat=NS(completions=NS(create=create))),
                                    settings=SETTINGS, query=query)
        reply = await asyncio.wait_for(runtime.run('确认按计算机范围制表', ['approval']), timeout=4)
        tasks = list(state['subtasks'].values())
        self.assertEqual(next(task for task in tasks if task['agent'] == 'admissions')['status'], 'completed')
        self.assertEqual(next(task for task in tasks if task['agent'] == 'major_research')['status'], 'cancelled')
        self.assertEqual(sum(task['agent'] == 'planner' for task in tasks), int(outcome != 'no_candidates'))
        if outcome in {'saved', 'oversized'}:
            self.assertEqual(reply['status'], 'completed')
            self.assertEqual(state['plans'], [reply['artifact_id']])
        else:
            self.assertEqual(reply['status'], 'insufficient_data')
            self.assertEqual(state['plans'], [])
            if outcome == 'rejected':
                self.assertIn('引用了不存在的来源', reply['text'])
                self.assertTrue(state['artifacts'][reply['review_id']]['blocking'])
            else:
                self.assertIn('没有返回匹配候选', reply['text'])
                self.assertIn('广东、物理类、计算机', reply['text'])

    async def test_fast_report_can_start_planning_before_optional_report(self):
        for need_major in (False, True):
            with self.subTest(need_major=need_major):
                await self.run_parallel_example(need_major)

    async def run_parallel_example(self, need_major):
        major_started = asyncio.Event()
        release_major = asyncio.Event()
        major_stopped = asyncio.Event()
        counters = {}
        planner_started_before_major = False
        state = new_state()
        state['profile'] = plan_profile()
        state['pending']['approval'] = {'kind': 'plan', 'profile_version': 1}

        async def create(**kwargs):
            nonlocal planner_started_before_major
            names = {tool['function']['name'] for tool in kwargs['tools']}
            if 'delegate_task' in names:
                role = 'coordinator'
            elif 'submit_plan' in names:
                role = 'planner'
            elif 'query_candidates' in names:
                role = 'admissions'
            else:
                role = 'major_research'
            counters[role] = counters.get(role, 0) + 1
            step = counters[role]
            if role == 'major_research':
                major_started.set()
                try:
                    await release_major.wait()
                finally:
                    major_stopped.set()
                return response(('major-report', 'submit_report', {'findings': '课程资料不足', 'missing': ['课程']}))
            if role == 'admissions':
                if step == 1:
                    await major_started.wait()
                    return response(('query', 'query_candidates', {}))
                return response(('admissions-report', 'submit_report', {'findings': '录取历史',
                    'source_ids': ['db1'], 'missing': ['资格']}))
            if role == 'planner':
                if step == 1:
                    planner_started_before_major = not major_stopped.is_set()
                    aid = next(aid for aid, a in state['artifacts'].items() if a['role'] == 'admissions')
                    return response(('read-admissions', 'read_artifact', {'artifact_id': aid}))
                return response(('save-plan', 'submit_plan', {'strategy': '历史参考', 'rows': [{
                    'candidate_id': 1, 'reason': '专业方向', 'tradeoffs': '资格待核实', 'source_ids': ['db1'],
                }]}))
            if step == 1:
                return response(
                    ('major', 'delegate_task', {'agent': 'major_research', 'goal': '查专业'}),
                    ('admissions', 'delegate_task', {'agent': 'admissions', 'goal': '查录取'}),
                )
            ids = {task['agent']: sid for sid, task in state['subtasks'].items()}
            if step == 2:
                return response(('wait-first', 'wait_tasks', {'subtask_ids': list(ids.values()), 'mode': 'any'}))
            if step == 3:
                self.assertFalse(major_stopped.is_set())
                result = next(json.loads(m['content']) for m in kwargs['messages']
                              if m.get('tool_call_id') == 'wait-first')
                tasks = {item['agent']: item for item in result['tasks']}
                self.assertEqual(tasks['major_research']['status'], 'running')
                return response(('planner', 'delegate_task', {'agent': 'planner', 'goal': '拟方案',
                    'artifact_ids': [tasks['admissions']['artifact_id']]}))
            if need_major and step == 4:
                asyncio.get_running_loop().call_soon(release_major.set)
                return response(('wait-major', 'wait_tasks', {'subtask_ids': [ids['major_research']]}))
            if need_major:
                self.assertTrue(major_stopped.is_set())
                result = next(json.loads(m['content']) for m in kwargs['messages']
                              if m.get('tool_call_id') == 'wait-major')
                self.assertEqual(result['tasks'][0]['status'], 'completed')
            return response(text='草案已生成。')

        runtime = MultiAgentRuntime(state, client=NS(chat=NS(completions=NS(create=create))),
                                    settings=SETTINGS, query=lambda **_: {'ok': True, 'candidates': [candidate()]})
        reply = await asyncio.wait_for(runtime.run('开始调查', ['approval']), timeout=4)
        self.assertEqual(reply['status'], 'completed')
        self.assertTrue(planner_started_before_major)
        self.assertTrue(major_stopped.is_set())
        major = next(task for task in state['subtasks'].values() if task['agent'] == 'major_research')
        self.assertEqual(major['status'], 'completed' if need_major else 'cancelled')
        self.assertEqual(len(state['plans']), 1)
        metrics = runtime.execution['metrics']
        self.assertEqual(len({item['step_id'] for item in metrics}), len(metrics))
        self.assertEqual(runtime.calls, sum(counters.values()))
