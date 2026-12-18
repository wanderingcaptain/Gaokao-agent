"""V2 tool behavior: real SQL/HTTP adapter paths with isolated data and scripted models."""
import asyncio
import copy
import json
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import httpx
from jsonschema import Draft202012Validator
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agents.research import query_history, search_web, public_query
from agents.program_research import course_excerpt
from agents.runtime import MultiAgentRuntime, new_state
from agents.schemas import SCHEMAS, PERMISSIONS, tool_definitions
from database.models import Base, University, AdmissionRecord
from tools.planning import historical_risk
from tools.recommendation import _fallback_candidates
from test_multi_agent import ScriptClient, SETTINGS, candidate


def fact(cid=1, **changes):
    return {**candidate(), 'candidate_id': cid, 'source_id': f'db{cid}',
        'major_name': f'专业{cid}', 'province': '广东',
        'admission_history': [{'year': 2023, 'min_rank': 18000},
                              {'year': 2024, 'min_rank': 20000},
                              {'year': 2025, 'min_rank': 22000}], **changes}


def plan(*ids, **kwargs):
    return {'strategy': '按兴趣比较，资格待核实', 'rows': [
        {'candidate_id': cid, 'reason': '课程匹配', 'tradeoffs': '资格待核实',
         'source_ids': [f'db{cid}']} for cid in (ids or (1,))], **kwargs}


class ResearchToolTests(unittest.IsolatedAsyncioTestCase):
    def runtime(self, script=(), **kwargs):
        state = new_state()
        state['profile'] = {'basic_info': {'province': '广东', 'subject_type': '物理类',
            'province_rank': 20000, 'target_year': 2027}, 'constraints': {'accept_sino_foreign': False}}
        return MultiAgentRuntime(state, client=ScriptClient(script), settings=SETTINGS, **kwargs)

    async def researched(self, rt, candidates=None):
        candidates = candidates or [fact(), fact(2, city='深圳')]
        rt.query = lambda **kwargs: {'ok': True, 'candidates': candidates}
        rt.authorized = True
        await rt.execute('admissions', 'query_candidates', {})
        report = await rt.execute('admissions', 'submit_report', {'findings': '历史数据',
            'source_ids': [c['source_id'] for c in candidates], 'missing': ['当年资格']})
        rt.read_ids, rt.read_source_ids = set(), set()
        return report['artifact_id']

    async def test_plan_major_lookup_caps_first_page_but_allows_focused_followups(self):
        limits = []

        def query(**kwargs):
            limits.append(kwargs['limit'])
            return {'ok': True, 'candidates': []}

        rt = self.runtime(query=query)
        args = {'major': '计算机', 'limit': 50, 'near_profile_rank': True}
        await rt.execute('admissions', 'query_candidates', args)
        rt.authorized = True
        await rt.execute('admissions', 'query_candidates', args)
        await rt.execute('admissions', 'query_candidates', {**args, 'limit': 4})
        await rt.execute('admissions', 'query_candidates', {**args, 'offset': 8})
        await rt.execute('admissions', 'query_candidates', {**args, 'school': '测试大学'})
        self.assertEqual(limits, [50, 8, 4, 50, 50])

    async def test_all_declared_tools_have_success_paths(self):
        rt = self.runtime()
        exercised = set()
        async def call(role, name, args):
            result = await rt.execute(role, name, args)
            self.assertNotEqual(result.get('ok'), False, (name, result))
            exercised.add(name)
            return result
        await call('coordinator', 'get_profile', {})
        rt.user_text = '喜欢数学，选科物理化学生物'
        await call('coordinator', 'update_profile', {'quote': '选科物理化学生物',
            'selected_subjects': ['物理', '化学', '生物']})
        await call('coordinator', 'propose_memory', {'kind': 'soft', 'field': 'interest',
            'value': '数学', 'quote': '喜欢数学'})
        delegation = await call('coordinator', 'delegate_task', {'agent': 'admissions', 'goal': '调查专业'})
        async def search(query):
            return {'ok': True, 'sources': [{'source_id': 'web1', 'text': '培养课程'}]}
        rt.search = search
        await call('major_research', 'search_sources', {'query': '学校课程'})
        rt.query = lambda **kwargs: {'ok': True, 'candidates': [fact()] if kwargs.get('candidate_pairs') else [fact(), fact(2)],
                                     'covered_years': [2023, 2024, 2025]}
        await call('coordinator', 'lookup_admission_history', {'school': '测试大学'})
        await call('coordinator', 'analyze_admission_history', {'school': '测试大学', 'major': '专业1', 'target_year': 2027})
        await call('admissions', 'query_candidates', {})
        report = await call('admissions', 'submit_report', {'findings': '历史参考',
            'source_ids': ['db1', 'db2'], 'missing': ['资格']})
        sid = delegation['subtask_id']
        rt.execution['parallel_tasks'] = {sid: {'delegation': delegation, 'result': report}}
        waited = await call('coordinator', 'wait_tasks', {'subtask_ids': [sid]})
        self.assertEqual(waited['tasks'][0]['artifact_id'], report['artifact_id'])
        await call('planner', 'list_artifacts', {'role': 'admissions'})
        content = await call('planner', 'read_artifact', {'artifact_id': report['artifact_id']})
        self.assertEqual(len(content['candidates']), 2)
        await call('planner', 'read_sources', {'source_ids': ['web1']})
        await call('coordinator', 'get_candidate_details', {'candidate_ids': [1]})
        await call('planner', 'analyze_historical_risk', {'candidate_ids': [1]})
        await call('planner', 'compare_candidates', {'candidate_ids': [2, 1]})
        approval = await call('coordinator', 'request_confirmation', {'text': '生成志愿表？'})
        self.assertEqual(rt.state['pending'][approval['confirmation_id']]['kind'], 'plan')
        rt.authorized = True
        validated = await call('planner', 'validate_plan', plan(1, 2))
        self.assertTrue(validated['valid'])
        self.assertEqual(rt.state['plans'], [])
        await call('planner', 'stage_plan_rows', {'rows': plan(1, 2)['rows']})
        await call('planner', 'submit_plan', {'strategy': '按兴趣比较'})
        rt.authorized = False
        await call('coordinator', 'list_plan_choices', {})
        await call('planner', 'explain_plan_major', {'major': '专业1'})
        await call('coordinator', 'move_plan_choice', {'position': 1, 'new_position': 2})
        await call('planner', 'remove_plan_choices', {'positions': [1]})
        rt.major_catalog = lambda: [('广东', '物理类', '专业3'), ('广东', '物理类', '专业1')]
        with patch('tools.plan_operations.plan_pool', return_value=[fact(3, university_id='u3')]):
            await call('coordinator', 'add_plan_choice', {'school': '测试大学', 'major': '专业3'})
            await call('planner', 'replace_plan_choices', {'positions': [1], 'new_major': '专业3'})
            await call('planner', 'increase_plan_major', {'major': '专业3'})
        with patch('tools.plan_operations.plan_pool', return_value=[fact(4, university_id='u4', major_name='专业1')]):
            await call('planner', 'fill_plan_vacancies', {})
        original = rt.state['profile']
        rt.state['profile'] = {'basic_info': {'province': '广东', 'target_year': 2027, 'subject_type': '历史类'}}
        await call('coordinator', 'precheck_major_subjects', {'majors': ['计算机相关']})
        rt.state['profile'] = original
        await call('coordinator', 'research_program', {'school': '测试大学', 'major': '专业1'})
        self.assertEqual(exercised, set(SCHEMAS))

    async def test_subject_precheck_checks_each_major_and_preserves_other_options(self):
        rt = self.runtime()
        basic = rt.state['profile']['basic_info']
        basic.update(province='广东', target_year=2027, subject_type='物理类', selected_subjects=['物理','生物','地理'])
        async def check(*majors):
            return await rt.execute('coordinator', 'precheck_major_subjects', {'majors': list(majors)})

        result = await check('临床医学', '电子信息工程', '测绘工程', '思想政治教育')
        self.assertTrue(result['pause_planning'])
        self.assertEqual([item['missing'] for item in result['checks']], [['化学'], ['化学'], ['化学'], ['政治']])
        result = await check('建筑学', '临床医学', '中医学', '护理学', '法学')
        self.assertFalse(result['pause_planning'])
        self.assertEqual([item['status'] for item in result['checks']], [
            'example_subjects_match', 'example_conflict', 'needs_catalogue', 'example_conflict', 'needs_catalogue'])
        self.assertFalse((await check('护理学'))['pause_planning'])

        basic.update(subject_type='历史类', selected_subjects=[])
        result = await check('临床医学')
        self.assertEqual(result['checks'][0]['missing'], ['物理'])
        self.assertEqual(result['checks'][0]['unknown'], ['化学'])
        self.assertFalse((await check('思想政治教育'))['pause_planning'])
        for field, value in [('province', '湖南'), ('target_year', 2026)]:
            with patch.dict(basic, {field: value}):
                self.assertFalse(rt.can_precheck_major_subjects())
        rt.history_candidate_id = 1
        self.assertFalse(rt.can_precheck_major_subjects())

    async def test_nursing_preview_allows_coordinator_to_continue(self):
        majors = ['临床医学', '护理学']
        rt = self.runtime([('precheck_major_subjects', {'majors': majors}),
                           '护理学还要按院校核对，可以继续了解。'])
        rt.state['profile']['basic_info'].update(
            subject_type='历史类', selected_subjects=['历史', '政治', '地理'])
        reply = await rt.run('预检本科临床医学或护理学的选科。')
        self.assertEqual(reply['status'], 'completed')
        self.assertEqual(len(rt.client.requests), 2)
        result = next(json.loads(m['content']) for m in rt.client.requests[1]['messages'] if m['role'] == 'tool')
        self.assertEqual([item['major'] for item in result['checks']], majors)
        self.assertFalse(result['pause_planning'])
        self.assertEqual(rt.state['pending'], {})

    def test_course_claim_requires_specific_content(self):
        for text in ('课程为学生提供丰富的实践机会。', '课程包括：以实际通知为准。', '开设本专业。', '课程详情见附件。'):
            self.assertEqual(course_excerpt(text), '')
        for title in ('医学统计学', '《法律职业伦理》', '高等代数'):
            self.assertIn(title, course_excerpt(f'该专业主要课程包括{title}。'))

    async def test_program_delivers_history_when_course_evidence_unavailable(self):
        for failure in ('unrelated', 'attachment', 'timeout'):
            async def search(query):
                if failure == 'timeout':
                    raise TimeoutError()
                return {'ok': True, 'sources': [{'source_id': 'other', 'url': 'https://example.org',
                    'title': '测试大学专业1课程' if failure == 'attachment' else '其他院校专业1课程',
                    'text': '课程包括：详见附件' if failure == 'attachment' else '教学计划'}]}

            rt = self.runtime([('research_program', {'school': '测试大学', 'major': '专业1'})],
                search=search, query=lambda **_: {'ok': True, 'candidates': [fact()]})
            reply = await rt.run('调查测试大学专业1的课程和历史')
            self.assertEqual(reply['status'], 'insufficient_data')
            self.assertIn('2025 年', reply['text'])
            self.assertIn('课程：', reply['text'])
            self.assertNotIn('example.org', reply['text'])
            self.assertEqual(rt.calls, 1)
            self.assertEqual(rt.state['plans'], [])

    async def test_program_preserves_course_source_when_history_is_empty(self):
        source = {'source_id': 'course', 'url': 'https://example.org/course',
            'title': '测试大学专业1培养方案', 'text': '课程包括数据结构。', 'verification': 'unverified'}
        async def search(query):
            return {'ok': True, 'sources': [source, dict(source, source_id='duplicate')]}

        rt = self.runtime([('research_program', {'school': '测试大学', 'major': '专业1'})],
            search=search, major_catalog=lambda: (), query=lambda **_: {'ok': True, 'candidates': []})
        reply = await rt.run('同时查课程与历年录取')
        self.assertEqual(reply['status'], 'insufficient_data')
        self.assertIn('历史录取：', reply['text'])
        self.assertEqual(reply['text'].count(source['url']), 1)
        self.assertIn('数据结构', reply['text'])
        self.assertEqual(next(iter(rt.state['artifacts'].values()))['source_ids'], ['course'])

    async def test_program_resolves_abbreviated_school_only_on_its_domain(self):
        async def search(query):
            return {'ok': True, 'sources': [
                {'source_id': host, 'url': f'https://{host}/course', 'title': '测大专业1培养方案',
                 'text': '专业课程包括数据结构、操作系统。'} for host in ('cs.example.edu.cn.evil.org', 'cs.example.edu.cn')]}

        rt = self.runtime([('research_program', {'school': '测试大学', 'major': '专业1'})],
            search=search, major_catalog=lambda: (), query=lambda **_: {'ok': True, 'candidates': [fact()]})
        with patch('agents.program_research.school_website_host', return_value='example.edu.cn'):
            reply = await rt.run('调查课程和录取')
        self.assertEqual(reply['status'], 'completed')
        self.assertIn('https://cs.example.edu.cn/course', reply['text'])
        self.assertNotIn('evil.org', reply['text'])

    async def test_staged_rows_repair_and_tier_boundaries(self):
        rt = self.runtime()
        ranks = [19999, 20000, 27000, None]
        aid = await self.researched(rt, [fact(i, admission_history=[{'year': 2025, 'min_rank': rank}])
                                        for i, rank in enumerate(ranks, 1)])
        await rt.execute('planner', 'read_artifact', {'artifact_id': aid})
        rows = plan(1, 2, 3, 4)['rows']
        for row in rows:
            row.pop('source_ids')
        await rt.execute('planner', 'stage_plan_rows', {'rows': rows[:2]})
        await rt.execute('planner', 'stage_plan_rows', {'rows': rows[2:]})
        args = {'strategy': '历史位次排序', 'tier_rules': {'steady_from': 0, 'safe_from': 7000}}
        rows[0]['reason'] = '稳｜错误分档'
        await rt.execute('planner', 'stage_plan_rows', {'rows': rows[:1]})
        rejected = await rt.execute('planner', 'submit_plan', args)
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['validation']['errors'][0]['candidate_id'], 1)
        rows[0]['reason'] = '参考历史位次'
        await rt.execute('planner', 'stage_plan_rows', {'rows': rows[:1]})
        saved = await rt.execute('planner', 'submit_plan', args)
        plan_rows = rt.state['artifacts'][saved['artifact_id']]['rows']
        self.assertEqual([r['historical_tier'] for r in plan_rows], ['冲', '稳', '保', '历史依据不足'])
        self.assertEqual([r['source_ids'] for r in plan_rows], [['db1'], ['db2'], ['db3'], ['db4']])

    async def test_repeated_query_reuses_snapshot_and_grants_evidence_to_new_reader(self):
        rt = self.runtime()
        calls = []
        def query(**filters):
            calls.append(filters)
            return {'ok': True, 'candidates': [fact()]}
        rt.durable_mode, rt.query = True, query
        await rt.execute('admissions', 'query_candidates', {})
        rt.read_source_ids.clear()
        cached = await rt.execute('admissions', 'query_candidates', {'subject_type': '物理类'})
        self.assertTrue(cached['reused'])
        self.assertEqual(len(calls), 1)
        report = await rt.execute('admissions', 'submit_report', {'findings': '历史记录', 'candidate_ids': [1]})
        self.assertEqual(report['candidate_count'], 1)
        rt.state['profile_version'] += 1
        await rt.execute('admissions', 'query_candidates', {})
        self.assertEqual(len(calls), 2)

    async def test_target_year_policy_repair_uses_target_year(self):
        rt = self.runtime()
        rt.delegation = {'repair_tasks': [{'kind': 'target_year_policy', 'target_year': 2026}]}
        queries = []
        async def search(query):
            queries.append(query)
            return {'ok': True, 'sources': []}
        rt.search = search
        with self.assertRaisesRegex(ValueError, '目标年'):
            await rt.execute('admissions', 'query_candidates', {})
        with self.assertRaisesRegex(ValueError, '2026'):
            await rt.execute('admissions', 'search_sources', {'query': '某大学2025年在粤学费'})
        await rt.execute('admissions', 'search_sources', {'query': '某大学在粤学费'})
        self.assertEqual(queries, ['2026年 某大学在粤学费'])

    async def test_every_schema_and_role_permission_is_enforced(self):
        rt = self.runtime()
        for role, permissions in PERMISSIONS.items():
            definitions = tool_definitions(role)
            self.assertEqual({d['function']['name'] for d in definitions}, permissions)
            for definition in definitions:
                Draft202012Validator.check_schema(definition['function']['parameters'])
            for name in SCHEMAS:
                with self.subTest(role=role, name=name):
                    with self.assertRaises(ValueError):
                        await rt.execute(role, name, {'unexpected': 'reject'})
        with self.assertRaises(ValueError):
            await rt.execute('not-a-role', 'request_confirmation', {'text': 'no'})
        for name, args in [('request_confirmation', {'text': '  '}),
                           ('query_candidates', {'offset': True}),
                           ('query_candidates', {'years': [2025, 2025]}),
                           ('query_candidates', {'years': [1900]}),
                           ('get_candidate_details', {'candidate_ids': [0]}),
                           ('get_candidate_details', {'candidate_ids': [1, 1]}),
                           ('compare_candidates', {'candidate_ids': [1]})]:
            role = next(role for role, perms in PERMISSIONS.items() if name in perms)
            with self.assertRaises(ValueError):
                await rt.execute(role, name, args)

    async def test_direct_history_requires_an_admissions_target_in_tool_schema(self):
        model = SCHEMAS['lookup_admission_history']
        schema = Draft202012Validator(model.model_json_schema())
        for args in ({'province': '广东'}, {'province': '广东', 'school': '', 'major_names': []}):
            self.assertFalse(schema.is_valid(args))
            with self.assertRaisesRegex(ValueError, '请提供要查的专业或院校'):
                model.model_validate(args)
        self.assertTrue(schema.is_valid({'province': '广东', 'major_names': ['临床医学', '口腔医学']}))
        self.assertTrue(schema.is_valid({'province': '广东', 'school': '测试院校'}))

    async def test_handoff_contains_real_facts_and_requires_current_admissions_report(self):
        rt = self.runtime()
        report = await self.researched(rt)
        before = await rt.execute('planner', 'validate_plan', plan())
        self.assertFalse(before['valid'])
        item = await rt.execute('planner', 'read_artifact', {'artifact_id': report})
        self.assertEqual(item['candidates'][0]['admission_history'][0]['min_rank'], 18000)
        self.assertTrue((await rt.execute('planner', 'validate_plan', plan()))['valid'])
        item['candidates'][0]['major_name'] = 'tampered'
        self.assertEqual(rt.state['candidates']['1']['major_name'], '专业1')

    async def test_plan_invalid_then_repair_and_revision_preserves_prior_order(self):
        rt = self.runtime()
        report = await self.researched(rt)
        await rt.execute('planner', 'read_artifact', {'artifact_id': report})
        bad = plan()
        bad['rows'][0]['source_ids'] = ['db2']
        self.assertFalse((await rt.execute('planner', 'submit_plan', bad))['ok'])
        self.assertEqual(rt.state['plans'], [])
        self.assertFalse((await rt.execute('planner', 'validate_plan', plan(1, 1)))['valid'])
        first = await rt.execute('planner', 'submit_plan', plan(1, 2))
        snapshot = copy.deepcopy(rt.state['artifacts'][first['artifact_id']])
        self.assertFalse((await rt.execute('planner', 'submit_plan', plan(2, 1)))['ok'])
        await rt.execute('planner', 'read_artifact', {'artifact_id': first['artifact_id']})
        rt.authorized = False
        self.assertFalse((await rt.execute('planner', 'submit_plan', plan(2, 1, base_plan_id=first['artifact_id'])))['ok'])
        self.assertEqual(rt.state['plans'], [first['artifact_id']])
        rt.authorized = True
        second = await rt.execute('planner', 'submit_plan', plan(2, 1, base_plan_id=first['artifact_id']))
        self.assertEqual(rt.state['artifacts'][first['artifact_id']], snapshot)
        self.assertEqual(rt.state['artifacts'][second['artifact_id']]['plan_version'], 2)
        self.assertEqual(rt.state['artifacts'][second['artifact_id']]['rows'][0]['candidate_id'], 2)
        self.assertFalse((await rt.execute('planner', 'submit_plan', plan(base_plan_id=first['artifact_id'])))['ok'])

    async def test_excludes_province_subject_city_and_sino_foreign_but_budget_stays_unknown(self):
        rt = self.runtime()
        rt.state['profile']['constraints'].update(excluded_cities=['深圳'], annual_budget_max=0)
        report = await self.researched(rt, [fact(), fact(2, city='深圳'),
            fact(3, subject_type='历史类'), fact(4, is_sino_foreign=True), fact(5, province='浙江')])
        await rt.execute('planner', 'read_artifact', {'artifact_id': report})
        result = await rt.execute('planner', 'validate_plan', plan(1, 2, 3, 4, 5))
        self.assertTrue(result['valid'])
        self.assertEqual([r['candidate_id'] for r in result['rows']], [1])
        self.assertEqual(len(result['excluded']), 4)
        self.assertIn('学费与预算', result['rows'][0]['unverified'])
        self.assertFalse(result['ready_for_submission'])

    async def test_new_snapshot_does_not_overwrite_old_evidence_or_reuse_old_report(self):
        rt = self.runtime()
        report = await self.researched(rt)
        old_source = copy.deepcopy(rt.state['sources']['db1'])
        rt.query = lambda **kwargs: {'ok': True, 'candidates': [fact(source_id='db1_new', min_rank=10000)]}
        await rt.execute('admissions', 'query_candidates', {})
        self.assertEqual(rt.state['sources']['db1'], old_source)
        with self.assertRaises(ValueError):
            await rt.execute('planner', 'read_artifact', {'artifact_id': report})
        with self.assertRaises(ValueError):
            await rt.execute('planner', 'read_sources', {'source_ids': ['db1']})
        self.assertEqual((await rt.execute('planner', 'list_artifacts', {}))['total'], 0)

    async def test_source_collision_and_failed_search_are_atomic(self):
        rt = self.runtime()
        rt.store_sources([{'source_id': 'web1', 'text': 'original'}])
        with self.assertRaises(ValueError):
            rt.store_sources([{'source_id': 'web2', 'text': 'new'}, {'source_id': 'web1', 'text': 'overwrite'}])
        self.assertNotIn('web2', rt.state['sources'])
        async def failed(query):
            return {'ok': False, 'sources': [{'source_id': 'forged', 'text': 'no'}]}
        rt.search = failed
        await rt.execute('major_research', 'search_sources', {'query': '学校资料'})
        self.assertNotIn('forged', rt.state['sources'])

    async def test_changed_data_allows_new_plan_without_reusing_stale_base(self):
        rt = self.runtime()
        report = await self.researched(rt)
        await rt.execute('planner', 'read_artifact', {'artifact_id': report})
        first = await rt.execute('planner', 'submit_plan', plan())
        report = await self.researched(rt, [fact(source_id='db1_new', min_rank=10000)])
        await rt.execute('planner', 'read_artifact', {'artifact_id': report})
        fresh = plan()
        fresh['rows'][0]['source_ids'] = ['db1_new']
        second = await rt.execute('planner', 'submit_plan', fresh)
        self.assertEqual(second['status'], 'completed')
        self.assertEqual(rt.state['artifacts'][second['artifact_id']]['supersedes_plan_id'], first['artifact_id'])
        self.assertEqual(len(rt.state['plans']), 2)

    async def test_stale_hard_memory_can_be_proposed_again(self):
        rt = self.runtime()
        rt.user_text = '不去广州，喜欢数学'
        args = {'kind': 'hard', 'field': 'excluded_city', 'value': '广州', 'quote': '不去广州'}
        old = await rt.execute('coordinator', 'propose_memory', args)
        await rt.execute('coordinator', 'propose_memory', {'kind': 'soft', 'field': 'interest',
            'value': '数学', 'quote': '喜欢数学'})
        with self.assertRaises(ValueError):
            await rt.run('确认旧提案', [old['memory']['id']])
        rt.user_text = '不去广州'
        new = await rt.execute('coordinator', 'propose_memory', args)
        self.assertNotEqual(new['memory']['id'], old['memory']['id'])
        self.assertEqual(new['memory']['profile_version'], 2)

    async def test_memory_dedup_effective_constraints_and_stale_evidence(self):
        rt = self.runtime(['已确认'])
        await self.researched(rt)
        rt.user_text = '喜欢数学，不去广州，预算30000'
        soft = {'kind': 'soft', 'field': 'interest', 'value': '数学', 'quote': '喜欢数学'}
        await rt.execute('coordinator', 'propose_memory', soft)
        await rt.execute('coordinator', 'propose_memory', soft)
        self.assertEqual(rt.state['profile_version'], 2)
        self.assertFalse(rt.authorized)
        with self.assertRaises(ValueError):
            await rt.execute('planner', 'get_candidate_details', {'candidate_ids': [1]})
        hard = await rt.execute('coordinator', 'propose_memory', {'kind': 'hard', 'field': 'annual_budget_max',
            'value': '30000', 'quote': '预算30000'})
        await rt.run('确认', [hard['memory']['id']])
        profile = await rt.execute('coordinator', 'get_profile', {})
        self.assertEqual(profile['profile']['constraints']['annual_budget_max'], 30000)
        self.assertEqual(rt.state['profile_version'], 3)

    async def test_confirmation_validation_is_atomic_and_authorization_does_not_leak(self):
        rt = self.runtime(['已确认', '继续'])
        rt.state['pending']['go'] = {'kind': 'plan', 'profile_version': 1}
        before = copy.deepcopy(rt.state)
        with self.assertRaises(ValueError):
            await rt.run('重复', ['go', 'go'])
        self.assertEqual(rt.state, before)
        with self.assertRaises(ValueError):
            await rt.run('无效', ['go', 'missing'])
        self.assertEqual(rt.state, before)
        await rt.run('确认', ['go'])
        self.assertTrue(rt.authorized)
        await rt.run('下轮')
        self.assertFalse(rt.authorized)

    async def test_search_budget_privacy_and_unknown_reports(self):
        rt = self.runtime(max_searches=0)
        for query in ('姓名：张三 课程', '电话13800138000', 'a@example.com 学校'):
            with self.assertRaises(ValueError):
                await rt.execute('major_research', 'search_sources', {'query': query})
        self.assertEqual(rt.searches, 0)
        exhausted = await rt.execute('major_research', 'search_sources', {'query': '学校课程'})
        self.assertEqual(exhausted['error'], 'search_budget_exhausted')
        self.assertEqual(rt.searches, 0)
        with self.assertRaises(ValueError):
            await rt.execute('major_research', 'submit_report', {'findings': '没有来源还说完成'})
        result = await rt.execute('major_research', 'submit_report', {'findings': '资料未核实', 'missing': ['搜索未配置']})
        self.assertIn(result['artifact_id'], rt.state['artifacts'])

    async def test_terminal_batch_skips_later_mutations_and_keeps_message_pairing(self):
        rt = self.runtime()
        calls = [NS(id=str(i), function=NS(name=name, arguments=json.dumps(args)))
                 for i, (name, args) in enumerate([('request_confirmation', {'text': '生成志愿表？'}),
                                                   ('request_confirmation', {'text': '不该执行'})])]
        messages = []
        self.assertEqual(await rt.tools('coordinator', NS(tool_calls=calls), messages), 'end')
        self.assertEqual(len(rt.state['pending']), 1)
        self.assertIn('至少 30 所学校', next(iter(rt.state['pending'].values()))['text'])
        self.assertEqual([m['tool_call_id'] for m in messages], ['0', '1'])
        self.assertFalse(json.loads(messages[1]['content'])['ok'])


class HistoricalRiskTests(unittest.TestCase):
    profile = {'basic_info': {'province': '广东', 'subject_type': '物理类', 'province_rank': 20000}}

    def test_actual_year_window_and_target_year_cutoff(self):
        c = fact(admission_history=[{'year': y, 'min_rank': rank}
            for y, rank in [(2022, 10000), (2024, 18000), (2025, 22000), (2026, 24000)]])
        result = historical_risk(c, self.profile)
        self.assertEqual(result['years'], [2024, 2025, 2026])
        self.assertEqual(result['reference_rank'], 22000)
        self.assertEqual(result['rank_margin'], 2000)
        prior = historical_risk(c, self.profile, 2026)
        self.assertEqual(prior['reference_rank'], 18000)
        self.assertNotIn(2026, prior['years'])
        self.assertIn('历史年份不连续', prior['warnings'])
        self.assertNotIn('probability', result)

    def test_missing_invalid_rank_and_subject_mismatch_stay_unknown(self):
        for rank in (0, -1, None, True):
            result = historical_risk(fact(admission_history=[{'year': 2026, 'min_rank': rank}]), self.profile)
            self.assertEqual(result['status'], 'insufficient_data')
            self.assertIsNone(result['reference_rank'])
        result = historical_risk(fact(subject_type='历史类'), self.profile)
        self.assertEqual(result['status'], 'insufficient_data')
        self.assertIsNone(result['rank_margin'])
        self.assertIsNone(historical_risk(fact(), {})['reference_to_user_ratio'])

    def test_fallback_does_not_mutate_candidate_pool_or_replace_zero_score(self):
        candidates = [{'candidate_id': 0, 'tier': '稳', 'fit_score': 0, 'risk_score': 70, 'warnings': []}]
        before = copy.deepcopy(candidates)
        result = _fallback_candidates(candidates)
        self.assertEqual(candidates, before)
        self.assertEqual(result[0]['fit_score'], 0)
        self.assertEqual(_fallback_candidates(candidates, 0), [])


class HistoryConnectorTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.sessions = sessionmaker(bind=self.engine)
        self.patch = patch('agents.research.SessionLocal', self.sessions)
        self.patch.start()
        with self.sessions() as db:
            db.add(University(university_id='u1', name='测试大学', province='广东', city='广州', university_type='普通'))
            for i in range(23):
                for year in (2022, 2026):
                    db.add(AdmissionRecord(university_id='u1', university_name='测试大学',
                        major_name=f'专业{i:02}', enrollment_type='普通类', province='广东',
                        subject_type='物理类', year=year, min_rank=20000 + i, avg_score=600))
            db.add(AdmissionRecord(university_id='missing', university_name='无院校资料',
                major_name='孤立数据', enrollment_type='普通类', province='广东', subject_type='物理类', year=2026))
            db.commit()

    def tearDown(self):
        self.patch.stop()
        self.engine.dispose()

    def test_complete_pagination_filters_and_no_orphan_page_gaps(self):
        first = query_history()
        self.assertEqual((first['total'], first['returned'], first['next_offset']), (23, 20, 20))
        second = query_history(offset=first['next_offset'])
        self.assertEqual((second['returned'], second['next_offset'], second['remaining']), (3, None, 0))
        self.assertFalse(set(c['candidate_id'] for c in first['candidates']) & set(c['candidate_id'] for c in second['candidates']))
        filtered = query_history(major='专业01', school='测试', city='广州', subject_type='物理类', enrollment_type='普通类')
        self.assertEqual(filtered['total'], 1)
        self.assertEqual(query_history(subject_type='历史类')['total'], 0)
        self.assertEqual(query_history(major='%')['total'], 0)
        self.assertEqual(query_history(offset=1000)['next_offset'], None)

    def test_year_filter_keeps_identity_and_full_history_and_hash_tracks_changes(self):
        one = query_history('专业00')['candidates'][0]
        two = query_history('专业00', years=[2026])['candidates'][0]
        self.assertEqual(one, two)
        self.assertEqual([r['year'] for r in two['admission_history']], [2022, 2026])
        with self.sessions() as db:
            row = db.query(AdmissionRecord).filter_by(major_name='专业00', year=2026).one()
            row.min_rank = 19000
            db.commit()
        updated = query_history('专业00')['candidates'][0]
        self.assertEqual(one['candidate_id'], updated['candidate_id'])
        self.assertNotEqual(one['source_id'], updated['source_id'])
        self.assertEqual(query_history(years=[2025])['total'], 0)

    def test_exact_major_names_respect_literal_filters_and_stable_pages(self):
        filters = {'major_names': ('专业01', '专业02', '专业0', '%'), 'school': '测试', 'subject_type': '物理类'}
        first = query_history(**filters, limit=1)
        second = query_history(**filters, limit=1, offset=first['next_offset'])
        self.assertEqual(first['total'], 2)
        self.assertEqual([page['candidates'][0]['major_name'] for page in (first, second)], ['专业01', '专业02'])
        self.assertIsNone(second['next_offset'])

    def test_plan_candidate_lookup_uses_exact_school_major_pairs_and_candidate_ids(self):
        result = query_history(candidate_pairs=[('测试大学', '专业01'), ('测试大学', '专业02'),
                                               ('测试', '专业03')], subject_type='物理类')
        rows = result['candidates']
        self.assertEqual([row['major_name'] for row in rows], ['专业01', '专业02'])
        restored = query_history(history_candidate_ids=[row['candidate_id'] for row in rows], subject_type='物理类')
        self.assertEqual(restored['candidates'], rows)

    def test_empty_database_and_invalid_pagination(self):
        with self.assertRaises(ValueError):
            query_history(offset=-1)
        with self.assertRaises(ValueError):
            query_history(limit=1000)
        with self.sessions() as db:
            db.query(AdmissionRecord).delete()
            db.commit()
        self.assertEqual(query_history()['covered_years'], [])
        self.assertEqual(query_history()['candidates'], [])

    def test_rank_order_uses_only_latest_eligible_year_and_matching_scope(self):
        result = query_history(subject_type='物理类', near_rank=20019, target_year=2026, limit=3)
        self.assertEqual(result['rank_year'], 2022)
        self.assertEqual([item['major_name'] for item in result['candidates']], ['专业19', '专业18', '专业20'])
        self.assertEqual(query_history(subject_type='历史类', near_rank=20019)['total'], 0)
        self.assertEqual(query_history(near_rank=20019, target_year=2022)['total'], 0)
        self.assertEqual(query_history(province='浙江', near_rank=20019)['covered_years'], [])


class SearchConnectorTests(unittest.IsolatedAsyncioTestCase):
    async def call(self, handler):
        real_client = httpx.AsyncClient
        with patch.dict(os.environ, {'TAVILY_API_KEY': 'synthetic-key', 'RESEARCH_OFFICIAL_DOMAINS': 'eea.gd.gov.cn'}), \
             patch('agents.research.httpx.AsyncClient', side_effect=lambda **kwargs:
                   real_client(transport=httpx.MockTransport(handler), **kwargs)):
            return await search_web('学校招生课程')

    async def test_request_domain_allowlist_and_unverified_excerpt(self):
        seen = []
        def handler(request):
            seen.append(json.loads(request.content))
            return httpx.Response(200, json={'results': [
                {'url': 'https://eea.gd.gov.cn/notice', 'title': '官方', 'content': '资格摘要'},
                {'url': 'https://eea.gd.gov.cn.evil.example/page', 'content': '非官方'},
                {'url': 'http://eea.gd.gov.cn/old', 'content': '无 https'},
                {'url': 'https://user:secret@eea.gd.gov.cn/page', 'content': '凭据'},
                {'url': 'https://example.com', 'content': None}]})
        result = await self.call(handler)
        self.assertEqual(len(result['sources']), 2)
        self.assertEqual(result['sources'][0]['authority'], 'official_domain')
        self.assertEqual(result['sources'][1]['authority'], 'supplementary_unverified')
        self.assertTrue(all(s['verification'] == 'unverified' for s in result['sources']))
        self.assertFalse(seen[0]['include_answer'])
        self.assertEqual(seen[0]['query'], '学校招生课程')

    async def test_provider_failure_malformed_results_and_no_error_secret_leaks(self):
        for status, body in [(429, {'secret': 'do-not-expose'}), (401, {}), (500, {}), (200, {'results': 'bad'})]:
            with self.subTest(status=status):
                result = await self.call(lambda request: httpx.Response(status, json=body))
                self.assertFalse(result['ok'])
                self.assertNotIn('do-not-expose', json.dumps(result))
        def timeout(request):
            raise httpx.ReadTimeout('secret detail', request=request)
        self.assertEqual((await self.call(timeout))['error'], 'search_unavailable')
        self.assertTrue((await self.call(lambda request: httpx.Response(200, json={'results': []})))['ok'])

    async def test_stable_content_hash_dedup_and_content_revision(self):
        async def source(content):
            return await self.call(lambda request: httpx.Response(200, json={'results': [
                {'url': 'https://example.com', 'content': content}] * 2}))
        first, repeat, changed = await source('课程1'), await source('课程1'), await source('课程2')
        self.assertEqual(len(first['sources']), 1)
        self.assertEqual(first, repeat)
        self.assertNotEqual(first['sources'][0]['source_id'], changed['sources'][0]['source_id'])
