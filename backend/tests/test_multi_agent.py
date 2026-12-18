import asyncio
import copy
import json
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents.runtime import MultiAgentRuntime, new_state
from agents.research import search_web, query_history
from agents.schemas import tool_definitions
from providers.client import ModelSettings
from database.models import Base, AdmissionRecord, University, MultiAgentSession
from routers import multi_agent
from services.auth_service import get_current_user

SETTINGS = ModelSettings('qwen', 'test', 'https://example.invalid', 'test')

class ScriptClient:
    def __init__(self, script):
        self.script = iter(script)
        self.requests = []
        self.chat = NS(completions=NS(create=self.create))
    async def create(self, **kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        entry = next(self.script)
        if isinstance(entry, str):
            return NS(choices=[NS(message=NS(content=entry, tool_calls=None), finish_reason='stop')])
        name, args = entry() if callable(entry) else entry
        call = NS(id=f'call{len(self.requests)}', function=NS(name=name, arguments=json.dumps(args)))
        return NS(choices=[NS(message=NS(content='', tool_calls=[call]))])

def candidate():
    return {'candidate_id': 1, 'university_id': 'u1', 'university_name': '测试大学',
            'major_name': '计算机', 'enrollment_type': '普通类', 'city': '广州',
            'subject_type': '物理类', 'source_id': 'db1', 'min_rank': 20000}

def plan_profile():
    return {'basic_info': {'province': '广东', 'subject_type': '物理类',
                           'province_rank': 20000, 'target_year': 2027}}

class RuntimeTests(unittest.TestCase):
    def runtime(self, state, script=(), **kwargs):
        return MultiAgentRuntime(state, client=ScriptClient(script), settings=SETTINGS, **kwargs)

    def test_coordinator_plain_text_after_profile_lookup_finishes_in_two_calls(self):
        state = new_state()
        reply = '结构化画像还缺少省份和位次。'
        runtime = self.runtime(state, [('get_profile', {}), reply])
        self.assertEqual(asyncio.run(runtime.run('核对考生条件')), {'status': 'completed', 'text': reply})
        self.assertEqual(len(runtime.client.requests), 2)
        self.assertEqual(runtime.execution['metrics'][-1]['output_kind'], 'text')
        self.assertEqual(state['conversation'][-1]['content'], reply)

    def test_direct_history_finishes_without_delegation_or_a_second_model_call(self):
        state = new_state()
        state['profile'] = plan_profile()
        calls = []

        def query(**filters):
            calls.append(filters)
            return {'ok': True, 'total': 21, 'next_offset': 9, 'covered_years': [2024, 2025],
                    'candidates': [{**candidate(), 'province': '广东', 'admission_history': [
                        {'year': 2024, 'min_rank': 19000}, {'year': 2025, 'min_rank': 22000}]}]}

        runtime = self.runtime(state, [('lookup_admission_history', {
            'province': '广东省', 'major_names': ['计算机', '软件工程'], 'years': [2024], 'offset': 8})], query=query,
            major_catalog=lambda: (('广东', '物理类', '计算机'), ('广东', '物理类', '软件工程')))
        result = asyncio.run(runtime.run('看广东计算机相关专业 2024 年录取数据的下一页'))

        self.assertEqual((result['status'], runtime.calls, runtime.tool_calls), ('completed', 1, 1))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['province'], '广东')
        self.assertEqual(calls[0]['subject_type'], '物理类')
        self.assertEqual(calls[0]['major_names'], ['计算机', '软件工程'])
        self.assertNotIn('near_rank', calls[0])
        self.assertIn('本次查询专业：计算机、软件工程。', result['text'])
        self.assertEqual(result['major_names'], ['计算机', '软件工程'])
        self.assertIn('显示第 9 至 9 条', result['text'])
        self.assertEqual(state['last_history_query']['next_offset'], 9)
        self.assertFalse(state.get('subtasks'))
        self.assertEqual(state['plans'], [])
        report = state['artifacts'][result['artifact_id']]
        self.assertEqual(report['source_ids'], ['db1'])
        self.assertIn('2024 年 19,000 位', report['findings'])
        self.assertNotIn('2025 年 22,000 位', report['findings'])

    def test_empty_direct_history_finishes_and_reports_coverage(self):
        state = new_state()
        runtime = self.runtime(state, [('lookup_admission_history', {
            'province': '广东', 'major_names': ['临床医学'], 'school': '未命中院校'})],
            major_catalog=lambda: (('广东', '物理类', '临床医学'),),
            query=lambda **_: {'ok': True, 'candidates': [], 'total': 0, 'covered_years': [2021, 2025]})
        reply = asyncio.run(runtime.run('查广东未命中院校临床医学的历年录取'))
        self.assertEqual((reply['status'], runtime.calls, runtime.tool_calls), ('completed', 1, 1))
        self.assertIn('没有匹配记录', reply['text'])
        self.assertIn('2021、2025', reply['text'])
        self.assertIsNone(state['last_history_query']['next_offset'])
        self.assertFalse(state.get('subtasks'))
        self.assertEqual(state['artifacts'], {})

    def test_direct_history_analysis_matches_school_and_major_and_uses_requested_year(self):
        state = new_state()
        state['profile'] = plan_profile()
        state['profile']['basic_info']['target_year'] = 2028
        history = [{'year': year, 'min_rank': rank} for year, rank in [(2024, 19000), (2025, 21000),
                                                                     (2026, 20000), (2027, 10000)]]
        calls = []

        def query(**filters):
            calls.append(filters)
            return {'ok': True, 'candidates': [{**candidate(), 'province': '广东', 'admission_history': history}]}

        runtime = self.runtime(state, [('analyze_admission_history', {
            'school': '测试大学', 'major': '计算机', 'target_year': 2027})], query=query)
        reply = asyncio.run(runtime.run('分析测试大学计算机在 2027 年前最近三条记录的位次中位数'))

        self.assertEqual((reply['status'], runtime.calls, runtime.tool_calls), ('completed', 1, 1))
        self.assertEqual(calls, [{'province': '广东', 'subject_type': '物理类', 'enrollment_type': '',
                                  'candidate_pairs': [('测试大学', '计算机')], 'limit': 8}])
        self.assertIn('中位数为 20,000 位', reply['text'])
        report = state['artifacts'][reply['artifact_id']]
        self.assertEqual(report['rank_analyses'], [{'candidate_id': 1, 'source_id': 'db1', 'target_year': 2027,
            'years': [2024, 2025, 2026], 'valid_rank_years': [2024, 2025, 2026], 'reference_rank': 20000,
            'minimum_ranks': history[:3]}])
        self.assertNotIn('10,000 位', report['findings'])
        self.assertEqual(state['sources']['db1']['admission_history'], history)
        self.assertEqual(state['profile']['basic_info']['target_year'], 2028)
        self.assertEqual(state['plans'], [])

    def test_direct_history_analysis_reports_incomplete_rank_coverage(self):
        state = new_state()
        state['profile'] = plan_profile()
        row = {**candidate(), 'province': '广东', 'admission_history': [
            {'year': 2022, 'min_rank': 10000}, {'year': 2024, 'min_rank': None},
            {'year': 2025, 'min_rank': 19000}, {'year': 2026, 'min_rank': 20001}]}
        runtime = self.runtime(state, [('analyze_admission_history', {
            'school': '测试大学', 'major': '计算机', 'target_year': 2027})],
            query=lambda **_: {'ok': True, 'candidates': [row]})
        reply = asyncio.run(runtime.run('测试大学计算机最低位次中位数'))

        self.assertIn('19,500.5 位（按 2 个有效位次计算）', reply['text'])
        report = state['artifacts'][reply['artifact_id']]
        self.assertIn('2024 年 位次暂无', report['findings'])
        self.assertNotIn('2022 年', report['findings'])

    def test_direct_history_reports_unavailable_names_without_widening_lookup(self):
        state = new_state()
        state['profile'] = plan_profile()
        runtime = self.runtime(state, [('lookup_admission_history', {'major_names': ['护理学']})],
            major_catalog=lambda: (('广东', '历史类', '护理学'), ('广东', '物理类', '临床医学'),
                                   ('广东', '物理类', '土木、水利与海洋工程')),
            query=lambda **_: self.fail('省份和科类没有匹配专业时不能放宽查询'))
        result = asyncio.run(runtime.run('只查护理学的历年录取'))
        self.assertEqual(result['status'], 'completed')
        self.assertIn('当前范围内未收录：护理学', result['text'])
        messages = runtime.client.requests[0]['messages']
        catalog = next(json.loads(message['content']) for message in messages if 'history_major_catalog' in message['content']
                       and message['role'] == 'user')
        self.assertEqual(catalog['history_major_catalog'], ['临床医学', '土木、水利与海洋工程'])

    def test_empty_model_response_still_requests_delivery(self):
        runtime = self.runtime(new_state(), [' ', '请补充省位次。'])
        self.assertEqual(asyncio.run(runtime.run('核对考生条件'))['text'], '请补充省位次。')
        self.assertEqual(runtime.execution['metrics'][0]['output_kind'], 'empty')
        self.assertIn('请直接给出完整答复', runtime.client.requests[1]['messages'][-1]['content'])

    def test_search_limit_does_not_discard_sources_or_abort_reply(self):
        searches = []
        async def search(query):
            searches.append(query)
            return {'ok': True, 'sources': [{'source_id': 'web1', 'text': '2026年学费5500元'}]}
        runtime = self.runtime(new_state(), [
            ('search_sources', {'query': '本科招生章程学费'}),
            ('search_sources', {'query': '学校收费公示'}),
            '按已找到的2026年资料，学费为5500元。',
        ], search=search, max_searches=1)
        reply = asyncio.run(runtime.run('查本科每年的学费'))
        self.assertEqual(reply['status'], 'completed')
        self.assertEqual(searches, ['本科招生章程学费'])
        self.assertIn('web1', runtime.state['sources'])
        messages = runtime.client.requests[-1]['messages']
        self.assertEqual(json.loads(messages[-1]['content'])['error'], 'search_budget_exhausted')

    def test_four_agents_and_artifact_return_loop(self):
        state = new_state()
        state['profile'] = plan_profile()
        state['pending']['approval'] = {'kind': 'plan', 'profile_version': 1}
        def latest(role):
            return next(aid for aid, a in state['artifacts'].items() if a['role'] == role)
        async def search(query):
            return {'ok': True, 'sources': [{'source_id': 'web1', 'text': '模拟课程资料'}]}
        def query(**kwargs):
            return {'ok': True, 'candidates': [candidate()], 'covered_years': [2025]}
        script = [
            ('delegate_task', {'agent': 'major_research', 'goal': '研究计算机课程'}),
            ('search_sources', {'query': '测试大学计算机课程'}),
            ('submit_report', {'findings': '课程研究', 'source_ids': ['web1'], 'missing': []}),
            lambda: ('read_artifact', {'artifact_id': latest('major_research')}),
            ('delegate_task', {'agent': 'admissions', 'goal': '查询广东历史录取'}),
            ('query_candidates', {'major': '计算机'}),
            ('submit_report', {'findings': '有历史数据，资格未知', 'source_ids': ['db1'], 'missing': ['资格']}),
            lambda: ('delegate_task', {'agent': 'planner', 'goal': '生成测试表',
                'artifact_ids': [latest('major_research'), latest('admissions')]}),
            lambda: ('read_artifact', {'artifact_id': latest('major_research')}),
            lambda: ('read_artifact', {'artifact_id': latest('admissions')}),
            ('read_sources', {'source_ids': ['web1']}),
            ('submit_plan', {'strategy': '优先兴趣，再参考历史位次', 'rows': [{
                'candidate_id': 1, 'reason': '匹配兴趣', 'tradeoffs': '资格待核实', 'source_ids': ['db1', 'web1']}]}),
            '已生成测试草案，资格仍待核实。']
        runtime = self.runtime(state, script, search=search, query=query)
        reply = asyncio.run(runtime.run('开始调查', ['approval']))
        self.assertEqual(reply['status'], 'completed')
        self.assertEqual({a['role'] for a in state['artifacts'].values()}, {'major_research', 'admissions', 'planner', 'reviewer'})
        plan = state['artifacts'][state['plans'][0]]
        self.assertTrue(plan['test_only'])
        self.assertEqual(plan['rows'][0]['eligibility'], 'unknown')
        self.assertEqual(reply['artifact_id'], state['plans'][0])
        self.assertEqual(state['conversation'][-1]['artifact_id'], reply['artifact_id'])
        self.assertIn('1 条候选', reply['text'])
        self.assertEqual(state['trace'][-1]['tool'], 'submit_plan')
        self.assertEqual(runtime.calls, len(script) - 1)

    def test_authorized_plan_does_not_end_with_only_admissions_report(self):
        state = new_state()
        state['profile'] = plan_profile()
        state['pending']['ok'] = {'kind': 'plan', 'profile_version': 1}
        script = [
            ('delegate_task', {'agent': 'admissions', 'goal': '查历史'}),
            ('query_candidates', {}),
            ('submit_report', {'findings': '有历史依据', 'candidate_ids': [1]}),
            '调查已结束。',
            ('submit_plan', {'strategy': '按历史位次', 'rows': [
                {'candidate_id': 1, 'reason': '有历史资料', 'tradeoffs': '费用待核实'}]})]
        runtime = self.runtime(state, script, query=lambda **_: {'ok': True, 'candidates': [candidate()]})
        result = asyncio.run(runtime.run('确认制表', ['ok']))
        self.assertEqual(result['artifact_id'], state['plans'][0])
        self.assertEqual(runtime.delegation['call_id'], 'automatic_plan')
        self.assertEqual(len([item for item in state['subtasks'].values() if item['agent'] == 'planner']), 1)

    def test_draft_request_only_shows_confirmation_before_research(self):
        state = new_state()
        state['profile'] = plan_profile()
        runtime = self.runtime(state, [
            ('delegate_task', {'agent': 'admissions', 'goal': '先查候选并拟表'}),
            '| 院校 | 推荐候选 |\n| --- | --- |\n| 测试大学 | 计算机 |',
            ('request_confirmation', {'text': '按原范围重新生成计算机方向志愿草案？'}),
        ])
        events = []
        runtime.reply_event = lambda kind, payload: events.append((kind, payload))
        runtime.stream_replies = True
        result = asyncio.run(runtime.run('重新生成志愿草案'))
        self.assertEqual(result['status'], 'waiting')
        self.assertEqual(state['artifacts'], {})
        self.assertEqual(state.get('subtasks', {}), {})
        self.assertEqual(state['plans'], [])
        self.assertFalse(state['trace'][0]['ok'])
        self.assertNotIn('推荐候选', state['conversation'][-1]['content'])
        self.assertEqual(events, [])
        for request in runtime.client.requests:
            self.assertNotIn('delegate_task', {tool['function']['name'] for tool in request['tools']})
            self.assertFalse(request.get('stream'))

        for text in ('查一下专业历史，不生成志愿表', '怎么生成志愿表？'):
            runtime.user_text = text
            self.assertFalse(runtime.preparing_plan_confirmation())

    def test_confirmation_not_model_grant(self):
        state = new_state()
        state['profile'] = plan_profile()
        runtime = self.runtime(state, [
            ('delegate_task', {'agent': 'planner', 'goal': '未经确认生成志愿表'}),
            ('request_confirmation', {'text': '是否生成计算机类志愿表？', 'needs_research': True})])
        reply = asyncio.run(runtime.run('请生成计算机类志愿表'))
        self.assertEqual(reply['status'], 'waiting')
        self.assertFalse(state['trace'][0]['ok'])
        self.assertEqual(len(state['artifacts']), 0)
        followup = self.runtime(state, [('request_confirmation', {'text': '重复确认'}), '收到确认。'])
        asyncio.run(followup.run('确认：' + reply['text'], [reply['confirmation_id']]))
        self.assertTrue(followup.authorized)
        self.assertNotIn(reply['confirmation_id'], state['pending'])
        context = followup.client.requests[0]['messages']
        self.assertIn('本轮志愿方案操作已获得用户确认', context[0]['content'])
        self.assertEqual(json.loads(context[1]['content'])['approved_plan'],
                         [{'scope': reply['text'], 'user_request': '请生成计算机类志愿表'}])
        exposed = {tool['function']['name'] for tool in followup.client.requests[0]['tools']}
        self.assertFalse({'request_confirmation', 'propose_memory'} & exposed)
        self.assertFalse(state['trace'][-1]['ok'])
        self.assertEqual(state['pending'], {})

    def test_plan_card_waits_for_missing_profile_fields(self):
        state = new_state()
        state['profile'] = {'basic_info': {'province': '广东', 'province_rank': 10000,
            'gaokao_score': 600}}
        confirmation = ('request_confirmation', {'text': '按已核对的条件生成志愿表？'})
        runtime = self.runtime(state, [('get_profile', {}), confirmation, '请补充科类和目标填报年份。'])
        reply = asyncio.run(runtime.run('我想生成一份志愿表，还需要什么信息？'))
        self.assertEqual(reply['status'], 'completed')
        self.assertEqual(state['pending'], {})
        self.assertFalse(state['trace'][-1]['ok'])
        messages = runtime.client.requests[-1]['messages']
        self.assertIn('科类、目标填报年份', messages[-1]['content'])

        text = '物理类，目标填报年份是 2027 年。'
        followup = self.runtime(state, [('update_profile', {'quote': text, 'subject_type': '物理类',
            'target_year': 2027}), ('get_profile', {}), confirmation])
        reply = asyncio.run(followup.run(text))
        self.assertEqual(reply['status'], 'waiting')
        self.assertEqual(state['pending'][reply['confirmation_id']]['kind'], 'plan')

    def test_permissions_and_fabricated_sources(self):
        runtime = self.runtime(new_state())
        async def check():
            with self.assertRaises(ValueError):
                await runtime.execute('major_research', 'submit_plan', {})
            with self.assertRaises(ValueError):
                await runtime.execute('admissions', 'submit_report', {'findings': '假来源', 'source_ids': ['fake']})
            with self.assertRaises(ValueError):
                await runtime.execute('coordinator', 'read_artifact', {'artifact_id': 'another-session'})
        asyncio.run(check())

    def test_planner_delegation_requires_admissions_evidence(self):
        runtime = self.runtime(new_state())
        runtime.authorized = True
        with self.assertRaisesRegex(ValueError, '先委派 admissions'):
            asyncio.run(runtime.execute('coordinator', 'delegate_task', {'agent': 'planner', 'goal': '生成志愿草案'}))
        self.assertEqual(runtime.state.get('subtasks', {}), {})

    def test_history_research_uses_exact_candidate_without_confirmation(self):
        state = new_state()
        queries = []

        def query(**kwargs):
            queries.append(kwargs)
            return {'ok': True, 'candidates': [candidate()]}

        runtime = self.runtime(state, [
            ('delegate_task', {'agent': 'admissions', 'goal': '查选定候选'}),
            ('query_candidates', {'school': '误填的筛选条件'}),
            '已保存招生报告',
        ], query=query)
        runtime.history_candidate_id = 1
        self.assertEqual(asyncio.run(runtime.run('请研究此历史候选'))['status'], 'completed')
        self.assertFalse(runtime.authorized)
        self.assertEqual(state['pending'], {})
        self.assertEqual(queries, [{'history_candidate_id': 1, 'province': None, 'subject_type': '', 'limit': 1}])
        self.assertEqual(next(iter(state['artifacts'].values()))['source_ids'], ['db1'])

    def test_explicit_history_plan_runs_planner_with_confirmed_database_evidence(self):
        state = new_state()
        state['profile'] = plan_profile()
        first = self.runtime(state, [('request_confirmation', {'text': '拟定所选候选草案？'})])
        first.history_candidate_id = 1
        first.history_plan = True
        reply = asyncio.run(first.run('为所选候选拟草案'))
        approval = reply['confirmation_id']
        self.assertTrue(state['pending'][approval]['history_plan'])
        self.assertEqual(state['plans'], [])

        followup = self.runtime(state, [('submit_plan', {'strategy': '以历史为参考', 'rows': [{
            'candidate_id': 1, 'reason': '符合专业兴趣', 'tradeoffs': '当年资格待核实', 'source_ids': ['db1'],
        }]})], query=lambda **kwargs: {'ok': True, 'candidates': [candidate()]})
        result = asyncio.run(followup.run('确认：拟定所选候选草案？', [approval]))
        self.assertEqual(result['status'], 'completed')
        plan = state['artifacts'][state['plans'][0]]
        self.assertEqual(plan['rows'][0]['eligibility'], 'unknown')
        self.assertEqual(plan['source_ids'], ['db1'])

    def test_named_candidate_plan_locks_scope_and_reuses_evidence(self):
        selected = [{**candidate(), 'province': '广东'},
                    {**candidate(), 'candidate_id': 4, 'university_id': 'u4', 'university_name': '第四大学',
                     'province': '广东', 'source_id': 'db4'}]
        decoy = {**candidate(), 'candidate_id': 2, 'university_id': 'u2', 'university_name': '第三大学',
                 'province': '广东', 'source_id': 'db2'}
        names = [{'school': c['university_name'], 'major': c['major_name']} for c in selected]

        def submission(ids):
            return ('submit_plan', {'strategy': '以历史为参考', 'rows': [
                {'candidate_id': cid, 'reason': '参考历史录取', 'tradeoffs': '当年资格待核实'} for cid in ids]})

        for include_decoy in (False, True):
            with self.subTest(include_decoy=include_decoy):
                state = new_state()
                state['profile'] = plan_profile()
                queries = []

                def query(**filters):
                    queries.append(filters)
                    return {'ok': True, 'candidates': [*selected, decoy]}

                first = self.runtime(state, [('request_confirmation', {'text': '拟研究草案？',
                    'candidate_names': names})], query=query)
                first.store_candidates([decoy])
                reply = asyncio.run(first.run('只纳入测试大学和第四大学的计算机专业，拟研究草案。'))
                self.assertEqual(reply['status'], 'waiting')
                self.assertIn('第四大学', reply['text'])
                self.assertNotIn('第三大学', reply['text'])
                self.assertEqual(state['pending'][reply['confirmation_id']]['candidate_sources'], {'1': 'db1', '4': 'db4'})
                self.assertEqual(state['plans'], [])
                self.assertEqual(queries[0]['candidate_pairs'], [('测试大学', '计算机'), ('第四大学', '计算机')])

                script = [submission([1, 2, 4])] if include_decoy else []
                planner = self.runtime(state, [*script, submission([1, 4])], query=query, policies=lambda *_: [])
                result = asyncio.run(planner.run('确认：' + reply['text'], [reply['confirmation_id']]))
                self.assertEqual(result['status'], 'completed')
                self.assertEqual(planner.calls, 2 if include_decoy else 1)
                self.assertEqual(len(queries), 1)
                plan = state['artifacts'][result['artifact_id']]
                self.assertEqual([row['candidate_id'] for row in plan['rows']], [1, 4])
                self.assertEqual(plan['source_ids'], ['db1', 'db4'])
                self.assertEqual({step['role'] for step in planner.execution['metrics'] if step['kind'] == 'model'}, {'planner'})
                tool, = planner.client.requests[0]['tools']
                schema = tool['function']['parameters']
                self.assertIn('rows', schema['required'])
                self.assertEqual(schema['properties']['rows']['minItems'], 2)
                self.assertEqual(schema['$defs']['Row']['properties']['candidate_id']['enum'], [1, 4])
                self.assertEqual(len(state['reviews']), 2 if include_decoy else 1)
                if include_decoy:
                    self.assertEqual(state['artifacts'][state['reviews'][0]]['verdict'], 'revise')

    def test_scoped_plan_requires_reconfirmation_when_refreshed_evidence_changes(self):
        state = new_state()
        state['profile'] = plan_profile()
        original = {**candidate(), 'province': '广东'}
        runtime = self.runtime(state, [('request_confirmation', {'text': '生成草案？', 'candidate_ids': [1]})])
        runtime.store_candidates([original])
        confirmation = asyncio.run(runtime.run('只用所选的测试大学生成草案。'))
        del state['candidates']['1']
        refreshed = self.runtime(state, query=lambda **_: {'ok': True, 'candidates': [{**original, 'source_id': 'updated'}]})
        result = asyncio.run(refreshed.run('确认：' + confirmation['text'], [confirmation['confirmation_id']]))
        self.assertEqual(result['status'], 'insufficient_data')
        self.assertIn('重新选择并确认', result['text'])
        self.assertEqual(state['plans'], [])
        self.assertEqual(refreshed.calls, 0)

    def test_memory_quote_hard_constraint_and_staleness(self):
        state = new_state()
        runtime = self.runtime(state)
        runtime.user_text = '不想去广州'
        async def check():
            with self.assertRaises(ValueError):
                await runtime.execute('coordinator', 'propose_memory', {'kind': 'soft',
                    'field': 'excluded_city', 'value': '广州', 'quote': '不想去广州'})
            item = await runtime.execute('coordinator', 'propose_memory', {'kind': 'hard',
                'field': 'excluded_city', 'value': '广州', 'quote': '不想去广州'})
            self.assertEqual(state['memories'], [])
            return item['memory']['id']
        mid = asyncio.run(check())
        old = runtime.artifact('major_research', {'findings': '旧报告'})['artifact_id']
        followup = self.runtime(state, ['已确认排除广州。'])
        asyncio.run(followup.run('确认', [mid]))
        self.assertEqual(state['profile_version'], 2)
        with self.assertRaises(ValueError):
            asyncio.run(followup.execute('coordinator', 'read_artifact', {'artifact_id': old}))

    def test_budget_and_search_not_configured(self):
        runtime = self.runtime(new_state(), max_calls=0)
        self.assertEqual(asyncio.run(runtime.run('你好'))['status'], 'degraded')
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(asyncio.run(search_web('学校课程'))['error'], 'search_not_configured')

    def test_excluded_candidate_is_not_in_ordered_rows(self):
        state = new_state()
        state['candidates']['1'] = candidate()
        state['sources']['db1'] = {'kind': 'database', **candidate()}
        state['source_versions']['db1'] = [1]
        state['memories'] = [{'confirmed': True, 'field': 'excluded_city', 'value': '广州'}]
        runtime = self.runtime(state)
        runtime.authorized = True
        report = runtime.artifact('admissions', {'findings': '城市不符合',
            'source_ids': ['db1'], 'candidate_sources': {'1': 'db1'}})['artifact_id']
        asyncio.run(runtime.execute('planner', 'read_artifact', {'artifact_id': report}))
        result = asyncio.run(runtime.execute('planner', 'submit_plan', {
            'strategy': '测试', 'rows': [{'candidate_id': 1, 'reason': '匹配', 'tradeoffs': '城市不符', 'source_ids': ['db1']}]}))
        plan = state['artifacts'][result['artifact_id']]
        self.assertEqual(plan['rows'], [])
        self.assertEqual(len(plan['excluded']), 1)
        self.assertEqual(plan['excluded'][0]['reason'], '候选位于广州，画像已明确排除此城市')
        self.assertEqual(plan['excluded'][0]['source_ids'], ['db1'])

class ApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.patch = patch('routers.multi_agent.SessionLocal', self.sessions)
        self.patch.start()
        self.app = FastAPI()
        self.app.include_router(multi_agent.router)
        self.user = NS(id=1)
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = TestClient(self.app)
    def tearDown(self):
        self.client.close()
        self.patch.stop()
        self.engine.dispose()
    def test_session_ownership_idempotency_and_persistence(self):
        sid = self.client.post('/api/v2/agent/sessions', json={}).json()['id']
        original = MultiAgentRuntime
        def runtime(state, **kwargs):
            return original(state, settings=SETTINGS,
                client=ScriptClient(['你好，我们先探索兴趣。']), **kwargs)
        url = f'/api/v2/agent/sessions/{sid}'
        payload = {'request_id': 'r1', 'text': '你好'}
        with patch('routers.multi_agent.MultiAgentRuntime', side_effect=runtime):
            response = self.client.post(url + '/messages?wait=true', json=payload)
        self.assertEqual(response.json()['status'], 'completed')
        self.assertEqual(self.client.post(url + '/messages?wait=true', json=payload).json(), response.json())
        self.assertEqual(self.client.post(url + '/messages?wait=true', json={**payload, 'text': '其他'}).status_code, 409)
        self.assertEqual(len(self.client.get(url).json()['state']['conversation']), 2)
        self.user = NS(id=2)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_active_request_and_restart_recovery(self):
        sid = self.client.post('/api/v2/agent/sessions', json={}).json()['id']
        with self.sessions() as db:
            row = db.get(MultiAgentSession, sid)
            state = json.loads(row.state_json)
            state['requests']['r1'] = {'input': {}}
            row.state_json = json.dumps(state)
            row.active_request_id = 'r1'
            db.commit()
        url = f'/api/v2/agent/sessions/{sid}'
        self.assertEqual(self.client.post(url + '/messages?wait=true', json={'request_id': 'r2', 'text': '你好'}).status_code, 409)
        from services.run_store import migrate
        with self.sessions() as db:
            migrate(db)
        self.assertFalse(self.client.get(url).json()['running'])

    def test_legacy_investigation_confirmation_cannot_authorize_plan(self):
        self.assertEqual(self.client.put('/api/v2/agent/knowledge/profile',
            json={**plan_profile(), 'constraints': {}}).status_code, 200)
        sid = self.client.post('/api/v2/agent/sessions', json={}).json()['id']
        url = f'/api/v2/agent/sessions/{sid}'
        with self.sessions.begin() as db:
            row = db.get(MultiAgentSession, sid)
            state = json.loads(row.state_json)
            state['pending'] = {
                'old_research': {'kind': 'research', 'text': '调查院校？', 'profile_version': 1},
                'old_plan': {'kind': 'research', 'text': '拟志愿草案？', 'profile_version': 1,
                             'history_plan': True, 'history_candidate_id': 1},
            }
            row.state_json = json.dumps(state)
        pending = self.client.get(url).json()['state']['pending']
        self.assertNotIn('old_research', pending)
        self.assertEqual(pending['old_plan']['kind'], 'plan')
        self.assertEqual(self.client.post(url + '/messages', json={
            'request_id': 'old', 'text': '确认', 'confirmed_ids': ['old_research']}).status_code, 422)

    def test_research_then_plan_confirmation_and_repair_through_api(self):
        with self.sessions() as db:
            db.add(University(university_id='u1', name='测试大学', province='广东', city='广州', university_type='普通'))
            for year in (2024, 2025, 2026):
                db.add(AdmissionRecord(university_id='u1', university_name='测试大学', major_name='计算机',
                    enrollment_type='普通类', province='广东', subject_type='物理类', year=year, min_rank=20000))
            db.commit()
        self.assertEqual(self.client.put('/api/v2/agent/knowledge/profile',
            json={**plan_profile(), 'constraints': {}}).status_code, 200)
        sid = self.client.post('/api/v2/agent/sessions', json={}).json()['id']
        url = f'/api/v2/agent/sessions/{sid}'
        original = MultiAgentRuntime
        scripts = iter(['research', 'confirmation', 'plan'])
        def runtime(state, **kwargs):
            stage = next(scripts)
            def report_id():
                return next(aid for aid, a in state['artifacts'].items() if a['role'] == 'admissions')
            def plan_args(valid=True):
                c = next(iter(state['candidates'].values()))
                return {'strategy': '参考历史，资格未知', 'rows': [{'candidate_id': c['candidate_id'],
                    'reason': '兴趣匹配', 'tradeoffs': '未核实当年资格',
                    'source_ids': [c['source_id'] if valid else 'fabricated']}]}
            research = [
                ('delegate_task', {'agent': 'admissions', 'goal': '调查计算机'}),
                ('query_candidates', {'major': '计算机', 'limit': 1}),
                ('search_sources', {'query': '测试大学计算机招生章程'}),
                lambda: ('submit_report', {'findings': '发现一所学校，资格待核实',
                    'source_ids': [c['source_id'] for c in state['candidates'].values()], 'missing': ['当年资格']}),
                '已完成院校调查。',
            ]
            confirmation = [('request_confirmation', {'text': '生成计算机类志愿表？',
                'candidate_ids': [1], 'needs_research': True})]
            plan = [
                lambda: ('delegate_task', {'agent': 'planner', 'goal': '生成测试方案', 'artifact_ids': [report_id()]}),
                lambda: ('read_artifact', {'artifact_id': report_id()}),
                lambda: ('validate_plan', plan_args(False)),
                lambda: ('submit_plan', plan_args(False)),
                lambda: ('submit_plan', plan_args()),
                '草案已保存，资格需要继续核实。']
            async def search(query):
                return {'ok': True, 'sources': [{'source_id': 'web_test', 'text': '模拟招生章程摘要'}]}
            script = {'research': research, 'confirmation': confirmation, 'plan': plan}[stage]
            return original(state, settings=SETTINGS, client=ScriptClient(script), search=search, **kwargs)
        with patch('routers.multi_agent.MultiAgentRuntime', side_effect=runtime), \
             patch('agents.research.SessionLocal', self.sessions):
            researched = self.client.post(url + '/messages?wait=true', json={
                'request_id': 'research', 'text': '调查计算机类院校和招生章程'}).json()
            self.assertEqual(researched['status'], 'completed')
            research_state = self.client.get(url).json()['state']
            self.assertEqual(research_state['pending'], {})
            self.assertEqual(research_state['plans'], [])
            self.assertIn('web_test', research_state['sources'])
            waiting = self.client.post(url + '/messages?wait=true', json={
                'request_id': 'one', 'text': '根据调查结果生成志愿表'}).json()
            self.assertEqual(waiting['status'], 'waiting')
            body = {'request_id': 'two', 'text': '确认', 'confirmed_ids': [waiting['confirmation_id']]}
            completed = self.client.post(url + '/messages?wait=true', json=body)
        self.assertEqual(completed.json()['status'], 'completed')
        restored = self.client.get(url).json()
        state = restored['state']
        self.assertFalse(restored['running'])
        self.assertEqual(len(state['plans']), 1)
        plan = state['artifacts'][state['plans'][0]]
        self.assertEqual(plan['rows'][0]['university_name'], '测试大学')
        self.assertTrue(plan['test_only'])
        self.assertFalse(plan['ready_for_submission'])
        self.assertTrue(any(t['tool'] == 'submit_plan' and not t['ok'] for t in state['trace']))
        self.assertEqual(self.client.post(url + '/messages?wait=true', json=body).json(), completed.json())

    def test_history_uses_actual_database_years(self):
        with self.sessions() as db:
            db.add(University(university_id='u', name='测试', province='广东', city='广州', university_type='普通'))
            for year in (2022, 2026):
                db.add(AdmissionRecord(university_id='u', university_name='测试', major_name='计算机',
                    enrollment_type='普通', province='广东', subject_type='物理类', year=year, min_rank=20000))
            db.commit()
        with patch('agents.research.SessionLocal', self.sessions):
            result = query_history('计算机')
        self.assertEqual(result['covered_years'], [2022, 2026])
        self.assertEqual(len(result['candidates']), 1)
        self.assertEqual(len(result['candidates'][0]['admission_history']), 2)
