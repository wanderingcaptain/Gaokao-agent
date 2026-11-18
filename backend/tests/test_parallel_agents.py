"""Exercise concurrent tool handoffs through the real orchestration graph."""
import asyncio
import json
import unittest
from types import SimpleNamespace as NS

from agents.runtime import MultiAgentRuntime, new_state
from test_multi_agent import SETTINGS, candidate


def response(*calls, text=''):
    return NS(choices=[NS(finish_reason='tool_calls' if calls else 'stop',
        message=NS(content=text, tool_calls=[
            NS(id=call_id, function=NS(name=name, arguments=json.dumps(args)))
            for call_id, name, args in calls
        ]))])


class ParallelAgentTests(unittest.IsolatedAsyncioTestCase):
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
