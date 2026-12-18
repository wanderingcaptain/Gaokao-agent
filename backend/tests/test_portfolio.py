"""End-to-end selection and revision checks using a private admissions database."""
import json
from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from agents.research import query_history
from agents.runtime import MultiAgentRuntime, new_state
from agents.schemas import Plan
from database.models import AdmissionRecord, ArtifactRecord, Base, MultiAgentSession, University
from services.qualification import import_policies
from test_qualification_review import policy
from services.run_store import load_state, save_state
from tools.plan_selection import coverage, edit_choices, rank_pool, select_choices
from tools.portfolio_planner import MAX_PLANNER_CALLS, POOL_SIZE, check_portfolio, requirements, shortlist
from test_multi_agent import SETTINGS, ScriptClient, plan_profile


class PortfolioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.addCleanup(engine.dispose)
        self.sessions = sessionmaker(bind=engine)
        self.enterContext(patch('agents.research.SessionLocal', self.sessions))
        self.enterContext(patch('services.qualification.SessionLocal', self.sessions))
        state = new_state()
        state['profile'] = {**plan_profile(), 'constraints': {'excluded_cities': ['深圳'], 'accept_sino_foreign': False,
                                                            'preferred_cities': ['广州']}}
        state['profile']['basic_info']['gaokao_score'] = 610
        with self.sessions.begin() as db:
            db.add(MultiAgentSession(id='private', user_id=1, state_json=json.dumps(state)))
            for i in range(80):
                school = f'大学{i:02d}'
                city = '深圳市' if i == 0 else '广州市' if i % 8 == 0 else '北京市' if i % 2 else '南京市'
                db.add(University(university_id=str(i), name=school, province='广东', city=city,
                                  university_type='普通', is_sino_foreign=int(i == 1)))
                for m, major in enumerate(('计算机科学与技术', '软件工程', '人工智能', '大数据与会计', '临床医学')):
                    for year in (2023, 2024, 2025, 2027):
                        rank = 17300 + i * 132 + m * 54 + (year - 2024) * 10
                        db.add(AdmissionRecord(university_id=str(i), university_name=school, major_name=major,
                            enrollment_type='普通类', province='广东', subject_type='物理类', year=year,
                            min_score=610 - (rank - 20000) // 150, min_rank=rank if year < 2027 else 1))

    def state(self):
        with self.sessions() as db:
            return load_state(db, db.get(MultiAgentSession, 'private'))

    def planner_pick(self, rt):
        # A scripted model chooses one program per school, then a second option
        # at selected schools. Its order within each tier deliberately favors Guangzhou.
        pool = rt.execution['portfolio_brief']['candidates']
        groups = {}
        for fact in pool:
            groups.setdefault(fact[1], []).append(fact)
        start = 4 if len(groups) > 50 else 0
        choices = [group[0] for _, group in sorted(groups.items())[start:start + 40]]
        for school, group in sorted(groups.items(), reverse=True):
            if len(choices) == 50:
                break
            if len(group) > 1 and group[0] in choices:
                choices.append(group[1])
        choices.sort(key=lambda c: ('冲稳保'.index(c[5]), c[3] != '广州市', -c[8]))
        return 'submit_plan', {'strategy': '结合专业兴趣，同段优先广州。' + ('候选不足，保留空位。' if len(choices) < 50 else ''),
            'rows': [{'candidate_id': c[0], 'reason': f'选择{c[1]}的{c[2]}方向'} for c in choices]}

    async def turn(self, text, command=None, confirm=None):
        state = self.state()
        script = [command] if command else [lambda: self.planner_pick(rt)] if confirm and (
            'selection_scope' in state['pending'][confirm]) else []
        rt = MultiAgentRuntime(state, client=ScriptClient(script), settings=SETTINGS)
        reply = await rt.run(text, [confirm] if confirm else [])
        with self.sessions.begin() as db:
            save_state(db, db.get(MultiAgentSession, 'private'), state)
        return reply

    async def preview(self, tool, args, text='请修改志愿表'):
        before = self.state()['plans']
        reply = await self.turn(text, (tool, args))
        self.assertEqual(reply['status'], 'waiting', reply)
        self.assertEqual(before, self.state()['plans'])
        return reply['confirmation_id']

    async def confirm(self, cid):
        reply = await self.turn('确认', confirm=cid)
        self.assertEqual(reply['status'], 'completed', reply)
        state = self.state()
        self.assertNotIn(cid, state['pending'])
        self.assertEqual(state['plans'][-1], reply['artifact_id'])
        return state['artifacts'][reply['artifact_id']]

    async def create(self):
        return await self.confirm(await self.preview('request_confirmation',
            {'text': '计算机方向', 'majors': ['计算机类']}, '只学计算机相关专业，生成志愿表'))

    async def test_coverage_tiers_rank_evidence_and_storage(self):
        plan = await self.create()
        self.assertEqual(plan['gaokao_score'], 610)
        rows = plan['rows']
        self.assertEqual(len(rows), 50)
        self.assertGreaterEqual(len({r['university_id'] for r in rows}), 30)
        self.assertEqual(len({r['candidate_id'] for r in rows}), 50)
        self.assertGreaterEqual(plan['coverage']['reachable'], 25)
        self.assertEqual(sum(r['historical_risk']['reachable'] for r in rows), plan['coverage']['reachable'])
        self.assertEqual(sum(r['historical_risk']['extended'] for r in rows), plan['coverage']['extended'])
        self.assertEqual(set(plan['coverage']['tiers']), {'冲', '稳', '保'})
        self.assertTrue(all(plan['coverage']['tiers'].values()))
        ranks = [r['historical_risk']['reference_rank'] for r in rows]
        self.assertNotEqual(ranks, sorted(ranks))
        self.assertEqual(plan['planning']['pool_size'], POOL_SIZE)
        self.assertEqual(plan['planning']['ordered_candidate_ids'], [r['candidate_id'] for r in rows])
        self.assertEqual(plan['planning']['review_ids'], [plan['review_id']])
        self.assertEqual(plan['planning']['model_calls'], 1)
        self.assertTrue(any(20000 <= rank <= 20100 for rank in ranks))
        for r in rows:
            self.assertNotIn(r['university_id'], {'0', '1'})
            self.assertIn(r['major_name'], {'计算机科学与技术', '软件工程', '人工智能'})
            self.assertEqual(r['historical_risk']['years'], [2023, 2024, 2025])
            self.assertEqual(r['source_ids'], [r['source_id']])
        with self.sessions() as db:
            body = db.scalar(select(ArtifactRecord.body_json).where(ArtifactRecord.kind == 'plan'))
            self.assertEqual(json.loads(body)['rows'], rows)
            self.assertEqual(json.loads(body)['gaokao_score'], 610)
        with self.assertRaises(ValueError):
            Plan.model_validate({'strategy': '越界', 'rows': [
                {'candidate_id': n, 'reason': '依据', 'tradeoffs': '核实'} for n in range(1, 52)]})

    async def test_planner_revises_short_duplicate_and_reversed_attempts_before_save(self):
        text = '只学计算机相关专业，生成志愿表，优先广州'
        cid = await self.preview('request_confirmation', {'text': '计算机', 'majors': ['计算机类']}, text)
        state = self.state()
        attempts = []

        def submit():
            name, draft = self.planner_pick(rt)
            rows = draft['rows']
            if len(attempts) == 0:
                del rows[11:]
            elif len(attempts) == 1:
                rows[0] = rows[1]
                rows[2] = {'candidate_id': 999999, 'reason': '虚构的编号'}
            elif len(attempts) == 2:
                rows.reverse()
            else:
                rows[0], rows[1] = rows[1], rows[0]
                draft['strategy'] = '优先广州，再比较专业兴趣和证据完整度。'
            attempts.append(draft)
            return name, draft

        client = ScriptClient([submit] * 4)
        rt = MultiAgentRuntime(state, settings=SETTINGS, client=client)
        reply = await rt.run('确认', [cid])
        self.assertEqual(reply['status'], 'completed', reply)
        self.assertEqual(len(client.requests), 4)
        first = client.requests[0]
        self.assertEqual([t['function']['name'] for t in first['tools']], ['submit_plan'])
        self.assertNotIn('tier_rules', first['tools'][0]['function']['parameters']['properties'])
        data = json.loads(first['messages'][1]['content'])
        self.assertEqual(data['portfolio']['user_request'], text)
        self.assertEqual(data['profile']['constraints']['preferred_cities'], ['广州'])
        self.assertEqual(len(data['portfolio']['candidates']), POOL_SIZE)
        self.assertEqual(data['portfolio']['requirements']['target'], 50)
        for request, expected in zip(client.requests[1:], ['11 项', '不能重复', '分段']):
            feedback = json.loads(request['messages'][-1]['content'])
            self.assertFalse(feedback['ok'])
            self.assertIn(expected, str(feedback['issues']))
        self.assertIn('999999', str(json.loads(client.requests[2]['messages'][-1]['content'])['issues']))
        with self.sessions.begin() as db:
            save_state(db, db.get(MultiAgentSession, 'private'), state)
        restored = self.state()
        self.assertEqual(restored['plans'], [reply['artifact_id']])
        plan = restored['artifacts'][reply['artifact_id']]
        self.assertEqual(plan['strategy'], attempts[-1]['strategy'])
        self.assertEqual([{k: r[k] for k in ('candidate_id', 'reason')} for r in plan['rows']], attempts[-1]['rows'])
        self.assertEqual(plan['planning']['review_ids'], restored['reviews'])
        self.assertEqual([restored['artifacts'][rid]['blocking'] for rid in restored['reviews']], [True] * 3 + [False])
        self.assertNotIn('999999', restored['candidates'])

    async def test_exhausted_repairs_leave_last_saved_version_unchanged(self):
        first = await self.create()
        cid = await self.preview('request_confirmation', {'text': '再生成一版', 'majors': ['计算机类']},
                                 '重新生成一张计算机类志愿表')
        state = self.state()

        def rejected():
            name, draft = self.planner_pick(rt)
            draft['rows'] = draft['rows'][:11]
            return name, draft

        rt = MultiAgentRuntime(state, client=ScriptClient([rejected] * MAX_PLANNER_CALLS), settings=SETTINGS)
        reply = await rt.run('确认', [cid])
        self.assertEqual(reply['status'], 'insufficient_data', reply)
        self.assertIn('11 项', reply['text'])
        self.assertEqual(len(rt.client.requests), MAX_PLANNER_CALLS)
        self.assertNotIn('saved_plan_id', rt.execution)
        self.assertEqual(state['plans'], [first['artifact_id']])
        self.assertEqual(state['artifacts'][first['artifact_id']], first)
        self.assertEqual(len(rt.execution['portfolio_reviews']), MAX_PLANNER_CALLS)

    async def test_planner_repairs_two_positions_and_cannot_patch_another_review(self):
        cid = await self.preview('request_confirmation', {'text': '计算机', 'majors': ['计算机类']})
        state = self.state()
        original = []

        def reversed_ends():
            _, draft = self.planner_pick(rt)
            original.extend(draft['rows'])
            draft['rows'][0], draft['rows'][-1] = draft['rows'][-1], draft['rows'][0]
            return 'submit_plan', draft

        def change(*positions):
            return 'submit_plan', {'strategy': '纠正顺序，保留同段内的偏好次序。', 'changes': [
                {'position': i, **original[i - 1]} for i in positions]}

        premature = 'submit_plan', {'strategy': '不能改未提交的草案', 'changes': [
            {'position': 1, 'candidate_id': 1, 'reason': '任意候选'}]}
        client = ScriptClient([premature, reversed_ends, lambda: change(1, 1), lambda: change(1, 50)])
        rt = MultiAgentRuntime(state, client=client, settings=SETTINGS)
        result = await rt.run('确认', [cid])
        self.assertEqual(result['status'], 'completed', result)
        observations = [o['result'] for o in rt.execution['observations']['planner']]
        self.assertIn('没有可局部修订', observations[0]['error'])
        self.assertEqual(len(observations[1]['draft']), 50)
        self.assertIn('位置重复', observations[2]['error'])
        offers = [request['tools'][0]['function']['parameters']['properties'] for request in client.requests]
        self.assertEqual(['changes' in offer for offer in offers], [False, False, True, True])
        plan = state['artifacts'][result['artifact_id']]
        self.assertEqual(plan['planning']['review_ids'], state['reviews'])
        self.assertEqual(len(state['reviews']), 2)
        blocked = state['artifacts'][state['reviews'][0]]
        self.assertEqual(blocked['attempt']['rows'][0]['candidate_id'], original[-1]['candidate_id'])
        self.assertEqual([{k: r[k] for k in ('candidate_id', 'reason')} for r in plan['rows']], original)
        self.assertEqual(len(state['plans']), 1)
        with self.assertRaisesRegex(ValueError, '审核通过后'):
            await rt.execute('planner', 'submit_plan', change(1)[1])

    async def test_claims_are_checked_against_the_model_order_and_historical_ranks(self):
        plan = await self.create()
        rows = plan['rows']
        rules = plan['planning']['requirements']
        chong = [r for r in rows if r['historical_tier'] == '冲']
        far = max(chong, key=lambda r: abs(r['historical_risk']['rank_margin']))
        far['reason'] = '参考位次在冲段中最接近'
        strategy = '冲段首位仍是' + chong[-1]['university_name']
        errors = check_portfolio(rows, coverage(rows), rules, strategy)
        self.assertEqual([e['field'] for e in errors], ['strategy', 'reason'])
        self.assertEqual(errors[1]['candidate_id'], far['candidate_id'])
        far['reason'] = '与考生位次有差距，计算机方向符合意向'
        strategy = '冲段首位是' + chong[0]['university_name']
        self.assertFalse(check_portfolio(rows, coverage(rows), rules, strategy))

    async def test_rebuilding_same_scope_keeps_the_new_planner_choice_and_old_snapshot(self):
        original = await self.create()
        cid = await self.preview('request_confirmation', {'text': '重新生成', 'majors': ['计算机类']},
                                 '重新生成计算机方向的志愿表，增加其他学校的选择')
        state = self.state()
        first_ids = {r['candidate_id'] for r in original['rows']}
        first_schools = {r['university_name'] for r in original['rows']}

        def choose_another_school():
            name, draft = self.planner_pick(rt)
            new = next(c for c in rt.execution['portfolio_brief']['candidates']
                       if c[1] not in first_schools and c[5] == '保' and c[6] == '常规')
            draft['rows'][-1] = {'candidate_id': new[0], 'reason': '按新要求增加不同院校的专业选择'}
            return name, draft

        rt = MultiAgentRuntime(state, client=ScriptClient([choose_another_school]), settings=SETTINGS)
        result = await rt.run('确认', [cid])
        self.assertEqual(result['status'], 'completed', result)
        with self.sessions.begin() as db:
            save_state(db, db.get(MultiAgentSession, 'private'), state)
        reloaded = self.state()
        second = reloaded['artifacts'][result['artifact_id']]
        self.assertEqual(second['base_plan_id'], original['artifact_id'])
        self.assertEqual(second['supersedes_plan_id'], original['artifact_id'])
        self.assertNotIn(second['rows'][-1]['candidate_id'], first_ids)
        self.assertNotIn(second['rows'][-1]['university_name'], first_schools)
        self.assertEqual(reloaded['artifacts'][original['artifact_id']], original)

    async def test_worker_resume_after_rejection_restores_the_pool_and_feedback(self):
        cid = await self.preview('request_confirmation', {'text': '计算机', 'majors': ['计算机类']})
        state = self.state()
        checkpoints = []

        def checkpoint(snapshot, cursor):
            if cursor.get('portfolio_reviews') and cursor['phase'] == 'model' and not checkpoints:
                checkpoints.append((deepcopy(snapshot), json.loads(json.dumps(cursor))))

        def partial():
            name, draft = self.planner_pick(rt)
            draft['rows'] = draft['rows'][:11]
            return name, draft

        rt = MultiAgentRuntime(state, client=ScriptClient([partial]), settings=SETTINGS, max_calls=1, persist=checkpoint)
        await rt.run('确认', [cid])
        snapshot, cursor = checkpoints[0]
        self.assertFalse(snapshot['plans'])
        with self.sessions.begin() as db:
            save_state(db, db.get(MultiAgentSession, 'private'), snapshot)
        resumed = MultiAgentRuntime(self.state(), client=ScriptClient([lambda: self.planner_pick(resumed)]),
                                    settings=SETTINGS, execution=cursor)
        with patch('tools.plan_operations.plan_pool', side_effect=AssertionError('不应重新筛选候选池')):
            reply = await resumed.run('确认', [cid])
        self.assertEqual(reply['status'], 'completed', reply)
        messages = resumed.client.requests[0]['messages']
        self.assertEqual(json.loads(messages[1]['content'])['portfolio'], cursor['portfolio_brief'])
        self.assertEqual(json.loads(messages[-1]['content'])['completed_tools'][0]['result']['coverage']['count'], 11)
        self.assertEqual(len(resumed.state['plans']), 1)
        self.assertEqual(len(resumed.state['reviews']), 2)
        self.assertEqual(resumed.state['artifacts'][reply['artifact_id']]['planning']['model_calls'], 2)

    async def test_truncation_never_executes_partial_tool_and_retries_with_same_model(self):
        cid = await self.preview('request_confirmation', {'text': '计算机', 'majors': ['计算机类']})

        class TruncatedClient(ScriptClient):
            async def create(self, **kwargs):
                reply = await super().create(**kwargs)
                if len(self.requests) == 1:
                    reply.choices[0].finish_reason = 'length'
                    reply.choices[0].message.tool_calls[0].function.arguments = '{"rows":['
                return reply

        client = TruncatedClient([('submit_plan', {}), lambda: self.planner_pick(rt)])
        rt = MultiAgentRuntime(self.state(), settings=replace(SETTINGS, provider='deepseek', thinking=True), client=client)
        result = await rt.run('确认', [cid])
        self.assertEqual(result['status'], 'completed', result)
        before, after = client.requests
        self.assertEqual(before['model'], after['model'])
        self.assertEqual(before['tools'], after['tools'])
        self.assertEqual(before['extra_body']['thinking']['type'], 'enabled')
        self.assertEqual(after['extra_body']['thinking']['type'], 'disabled')
        self.assertEqual(len(rt.execution['observations']['planner']), 1)
        self.assertEqual(len(rt.state['plans']), 1)

    async def test_review_checks_coverage_and_keeps_extended_safety_last(self):
        plan = await self.create()
        rows, rules = plan['rows'], plan['planning']['requirements']
        self.assertFalse(check_portfolio(rows, coverage(rows), rules))
        first_safety = next(r for r in rows if r['historical_tier'] == '保')
        first_safety['historical_risk']['reference_rank'] = 26001
        failures = check_portfolio(rows, coverage(rows), rules)
        self.assertEqual([e['field'] for e in failures], ['order'])
        for i, row in enumerate(rows):
            row['university_id'] = str(i % 20)
            row['historical_risk']['annual_comparisons'][-1]['rank_margin'] = -1
            row['historical_risk']['reference_rank'] = 31000
            row['historical_tier'] = '保'
        errors = {e['field'] for e in check_portfolio(rows, coverage(rows), rules)}
        self.assertTrue({'schools', 'reachable', 'reachable_steady', 'tiers', 'extended'} <= errors)

    async def test_recheck_sources_after_planner_runs_and_reject_tier_override(self):
        cid = await self.preview('request_confirmation', {'text': '计算机', 'majors': ['计算机类']})
        state = self.state()

        def change_data():
            name, draft = self.planner_pick(rt)
            with self.sessions.begin() as db:
                db.get(AdmissionRecord, draft['rows'][0]['candidate_id']).min_score = 720
            return name, draft

        def override():
            name, draft = self.planner_pick(rt)
            draft['tier_rules'] = {'steady_from': -5000, 'safe_from': -1}
            return name, draft

        rt = MultiAgentRuntime(state, client=ScriptClient([override, change_data]), settings=SETTINGS, max_calls=2)
        reply = await rt.run('确认', [cid])
        events = rt.execution['observations']['planner']
        self.assertIn('tier_rules', events[0]['result']['error'])
        self.assertIn('历史来源或资格已变化', reply['text'])
        self.assertFalse(state['plans'])

    async def test_fill_legacy_eleven_rows_preserves_sources_and_major(self):
        state = self.state()
        rt = MultiAgentRuntime(state, client=ScriptClient([]), settings=SETTINGS)
        rt.authorized = True
        candidates = query_history(major='软件工程', province='广东', subject_type='物理类', offset=10, limit=11)['candidates']
        rt.store_candidates(candidates)
        report = await rt.execute('admissions', 'submit_report', {'findings': '历史记录',
            'candidate_ids': [c['candidate_id'] for c in candidates]})
        await rt.execute('planner', 'read_artifact', {'artifact_id': report['artifact_id']})
        saved = await rt.execute('planner', 'submit_plan', {'strategy': '旧版历史方案', 'rows': [
            {'candidate_id': c['candidate_id'], 'reason': '原版理由', 'tradeoffs': '待核对'} for c in candidates]})
        with self.sessions.begin() as db:
            save_state(db, db.get(MultiAgentSession, 'private'), state)
        old = state['artifacts'][saved['artifact_id']]
        self.assertEqual(len(old['rows']), 11)
        updated = await self.confirm(await self.preview('fill_plan_vacancies', {}, '请补齐志愿表空位'))
        self.assertTrue(updated['full_plan'])
        self.assertEqual(len(updated['rows']), 50)
        self.assertGreaterEqual(updated['coverage']['schools'], 30)
        self.assertTrue(all(r['major_name'] == '软件工程' for r in updated['rows']))
        self.assertEqual([r['source_id'] for r in updated['rows'] if r['reason'] == '原版理由'],
                         [r['source_id'] for r in old['rows']])
        self.assertEqual(self.state()['artifacts'][old['artifact_id']], old)

    async def test_edits_and_explanation_round_trip(self):
        first = await self.create()
        read = await self.turn('志愿表里为什么没有临床医学？', ('explain_plan_major', {'major': '临床医学'}))
        self.assertIn('专业范围', read['text'])
        read = await self.turn('为什么没有软件工程？', ('explain_plan_major', {'major': '软件工程'}))
        self.assertIn('规划 Agent 未选入', read['text'])
        self.assertIn(first['strategy'], read['text'])
        self.assertEqual(len(self.state()['plans']), 1)
        second = await self.confirm(await self.preview('remove_plan_choices', {'positions': [1]}))
        self.assertEqual(first['rows'][1:], second['rows'])
        third = await self.confirm(await self.preview('fill_plan_vacancies', {}))
        self.assertEqual(len(third['rows']), 50)
        self.assertNotIn(first['rows'][0]['candidate_id'], {r['candidate_id'] for r in third['rows']})
        added = await self.confirm(await self.preview('add_plan_choice',
            {'school': '大学70', 'major': '计算机科学与技术'}))
        self.assertEqual(len(added['rows']), 50)
        self.assertTrue(any(r['university_name'] == '大学70' for r in added['rows']))
        more = await self.confirm(await self.preview('increase_plan_major', {'major': '软件工程', 'count': 2}))
        def software(p):
            return sum(r['major_name'] == '软件工程' for r in p['rows'])
        self.assertEqual(software(more), software(added) + 2)
        self.assertIn('增加 2 项软件工程志愿', more['change_summary'])
        self.assertTrue(any(r['city'] == '广州市' for r in more['rows']))
        changed = await self.confirm(await self.preview('replace_plan_choices', {'city': '广州', 'new_city': '北京'}))
        self.assertIn('广州', changed['change_summary'])
        self.assertIn('换到北京', changed['change_summary'])
        self.assertTrue(all(r['city'] != '广州市' for r in changed['rows']))
        self.assertTrue(all(r in changed['rows'] for r in more['rows'] if r['city'] != '广州市'))
        moved = await self.confirm(await self.preview('move_plan_choice', {'position': 1, 'new_position': 4}))
        self.assertEqual(moved['rows'][3], changed['rows'][0])
        state = self.state()
        self.assertEqual(state['artifacts'][first['artifact_id']], first)
        self.assertEqual(moved['plan_version'], 7)
        self.assertEqual(moved['supersedes_plan_id'], changed['artifact_id'])

    async def test_city_preview_warns_when_an_explicit_major_increase_would_be_lost(self):
        await self.create()
        more = await self.confirm(await self.preview('increase_plan_major',
            {'major': '软件工程', 'count': 2, 'city': '广州'}))
        self.assertEqual(sum(r['major_name'] == '软件工程' for r in more['rows']), 2)
        change = await self.preview('replace_plan_choices',
            {'city': '广州市', 'new_city': '北京', 'new_major': '人工智能'})
        state = self.state()
        self.assertIn('软件工程（2 → 0 项）', state['pending'][change]['text'])
        self.assertNotIn('人工智能（', state['pending'][change]['text'].split('调出第')[0])
        self.assertEqual(state['plans'][-1], more['artifact_id'])
        saved = await self.confirm(change)
        self.assertFalse(any(r['major_name'] == '软件工程' for r in saved['rows']))
        self.assertEqual(saved['change_summary'], state['pending'][change]['edit']['summary'])

    async def test_stale_preview_mismatched_sources_and_empty_filters_do_not_write(self):
        original = await self.create()
        stale = await self.preview('remove_plan_choices', {'positions': [3]})
        await self.confirm(await self.preview('remove_plan_choices', {'positions': [4]}))
        reply = await self.turn('确认', confirm=stale)
        self.assertEqual(reply['status'], 'insufficient_data')
        change = await self.preview('move_plan_choice', {'position': 1, 'new_position': 2})
        with self.sessions.begin() as db:
            db.get(AdmissionRecord, original['rows'][0]['candidate_id']).min_score = 700
        reply = await self.turn('确认', confirm=change)
        self.assertIn('历史来源已变化', reply['text'])
        rt = MultiAgentRuntime(self.state(), settings=SETTINGS)
        for name, args in [('remove_plan_choices', {}), ('replace_plan_choices', {'city': '没有这个城市'}),
                           ('remove_plan_choices', {'positions': [50]}),
                           ('add_plan_choice', {'school': '大学00', 'major': '软件工程'})]:
            with self.assertRaises(ValueError):
                await rt.execute('coordinator', name, args)
        self.assertEqual(len(self.state()['plans']), 2)

    async def test_major_increase_prefers_nearby_choices_once_school_minimum_is_met(self):
        original = await self.create()
        schools = {r['university_id'] for r in original['rows']}
        self.assertGreater(len(schools), 30)
        self.assertFalse(any(r['major_name'] == '软件工程' for r in original['rows']))
        cid = await self.preview('increase_plan_major', {'major': '软件工程', 'count': 2})
        preview = self.state()['pending'][cid]
        saved = await self.confirm(cid)
        added = [r for r in saved['rows'] if r['major_name'] == '软件工程']
        self.assertEqual(len(added), 2)
        self.assertTrue(all(r['university_id'] in schools for r in added))
        self.assertTrue(all(r['historical_risk']['reachable'] and r['historical_tier'] == '稳' for r in added))
        self.assertGreaterEqual(saved['coverage']['schools'], 30)
        self.assertEqual([r['candidate_id'] for r in saved['rows']],
                         [r['candidate_id'] for r in preview['edit']['rows']])

    async def test_full_table_exchanges_distant_safety_before_a_nearby_repeated_school(self):
        await self.create()
        distant = await self.confirm(await self.preview('add_plan_choice',
            {'school': '大学77', 'major': '人工智能'}))
        self.assertEqual(distant['coverage']['extended'], 1)
        change = await self.preview('increase_plan_major', {'major': '软件工程', 'count': 1})
        preview = self.state()['pending'][change]
        saved = await self.confirm(change)
        self.assertEqual(saved['coverage']['extended'], 0)
        self.assertIn('扩大保底 1 → 0 项', preview['text'])
        self.assertGreaterEqual(saved['coverage']['schools'], 30)

    async def test_minimum_school_count_and_policy_recheck(self):
        first = await self.create()
        # Drop enough schools to require a replacement preview.
        positions = [n for n, row in enumerate(first['rows'], 1) if row['city'] == '北京市']
        cid = await self.preview('remove_plan_choices', {'city': '北京'})
        pending = self.state()['pending'][cid]
        self.assertIn('拟同时补入', pending['text'])
        self.assertEqual(len(pending['edit']['removed']), len(positions))
        second = await self.confirm(cid)
        self.assertEqual(second['coverage']['schools'], 30)
        self.assertFalse(any(r['city'] == '北京市' for r in second['rows']))
        cid = await self.preview('add_plan_choice', {'school': '大学77', 'major': '软件工程'})
        with self.sessions.begin() as db:
            import_policies(db, [policy(university_id='77', major_name='软件工程', enrollment_count=0)])
        result = await self.turn('确认修改', confirm=cid)
        self.assertIn('规则已变化', result['text'])
        self.assertEqual(self.state()['plans'][-1], second['artifact_id'])

    async def test_supplementary_report_cannot_shrink_whole_plan_to_first_page(self):
        cid = await self.preview('request_confirmation', {'text': '先核实再制表',
            'needs_research': True, 'majors': ['计算机类']}, '查完后生成计算机类志愿表')
        script = [('delegate_task', {'agent': 'admissions', 'goal': '核对招生记录', 'background': True}),
                  ('query_candidates', {'major': '计算机', 'limit': 1}),
                  ('submit_report', {'findings': '已核对', 'candidate_ids': [1]}), lambda: self.planner_pick(rt)]
        state = self.state()
        rt = MultiAgentRuntime(state, client=ScriptClient(script), settings=SETTINGS)
        result = await rt.run('确认', [cid])
        self.assertEqual(result['status'], 'completed', result)
        self.assertEqual(rt.execution['portfolio_brief']['admissions_findings'], '已核对')
        self.assertEqual(len(state['artifacts'][result['artifact_id']]['rows']), 50)

    async def test_between_thirty_and_fifty_only_genuine_choices_are_used(self):
        with self.sessions.begin() as db:
            db.query(AdmissionRecord).filter(AdmissionRecord.major_name != '软件工程').delete()
            db.query(AdmissionRecord).filter(AdmissionRecord.university_id.cast(AdmissionRecord.id.type) >= 39).delete()
        plan = await self.create()
        self.assertEqual(plan['coverage']['count'], 37)
        self.assertEqual(plan['coverage']['schools'], 37)
        self.assertIn('保留空位', plan['strategy'])

    async def test_insufficient_schools_and_no_attainable_choices(self):
        for args in ({'cities': ['广州']}, {'majors': ['不存在的专业']}):
            cid = await self.preview('request_confirmation', {'text': '限定范围', **args}, '生成志愿表')
            reply = await self.turn('确认', confirm=cid)
            self.assertEqual(reply['status'], 'insufficient_data')
            self.assertIn('至少 30 所', reply['text'])
        self.assertEqual(self.state()['plans'], [])
        with self.sessions.begin() as db:
            db.query(AdmissionRecord).update({AdmissionRecord.min_rank: 19800})
        cid = await self.preview('request_confirmation', {'text': '生成志愿表'})
        reply = await self.turn('确认', confirm=cid)
        self.assertIn('0 所的历史中位', reply['text'])
        self.assertEqual(self.state()['plans'], [])


class RankTests(unittest.TestCase):
    def test_replacement_reserves_attainable_new_schools_before_using_the_last_seat(self):
        # Two seats and two new schools are needed. Near misses at both schools
        # cost less than their attainable programs, but must not consume both seats.
        data = [('A', 19990), ('B', 19970), ('A', 22000), ('C', 23000), ('D', 28000)]
        records = [{'candidate_id': i, 'university_id': school, 'province': '广东',
                    'subject_type': '物理类', 'major_name': f'专业{i}',
                    'admission_history': [{'year': 2025, 'min_rank': rank}]}
                   for i, (school, rank) in enumerate(data)]
        ranked, _ = rank_pool(records, plan_profile(), {}, [])
        keep = [{'university_id': str(i)} for i in range(28)]
        selected = edit_choices(ranked, lambda c: True, keep, 2, 30)
        self.assertEqual({x.candidate['candidate_id'] for x in selected}, {1, 2})
        self.assertEqual(len({x.school for x in selected}), 2)
        self.assertEqual(sum(x.reachable for x in selected), 1)
        # Qualification exclusions still take precedence. A scarce pool may
        # require two near misses to preserve the minimum number of schools.
        selected = edit_choices(ranked, lambda c: c['candidate_id'] < 2, keep, 2, 30)
        self.assertEqual({x.school for x in selected}, {'A', 'B'})
        self.assertFalse(any(x.reachable for x in selected))

    def test_guardrails_allow_nearby_schools_instead_of_unnecessary_distant_safeties(self):
        profile = plan_profile()
        records = []
        # A selective field where the 27 attainable regular choices cluster at 13 schools.
        # A further 7 schools are close to the user's rank but less certain.
        for n, rank in enumerate([20100] * 11 + [22500] * 16 + [19300] * 7 + [18000] * 7 + [30000] * 150):
            uid = n % 13 if n < 27 else 13 + (n - 27) % 7 if n < 41 else n
            records.append({'candidate_id': n + 1, 'university_id': str(uid), 'university_name': f'大学{uid}',
                'major_name': f'专业{n}', 'province': '广东', 'subject_type': '物理类',
                'admission_history': [{'year': 2025, 'min_rank': rank}]})
        for i in range(6):
            records.append({**records[0], 'candidate_id': 1000 + i, 'major_name': f'同校专业{i}'})
        ranked, _ = rank_pool(records, profile, {}, [])
        pool = shortlist(ranked, lambda c: True)
        self.assertEqual(len(pool), POOL_SIZE)
        self.assertEqual(len([item for item in pool if item.ratio <= 1.30]), 47)
        limits = requirements(pool)
        self.assertEqual(limits['minimum_reachable'], 25)
        self.assertEqual(limits['minimum_reachable_steady'], 8)
        self.assertEqual(limits['maximum_extended'], 15)
        self.assertEqual(limits['minimum_tiers'], {'冲': 3, '稳': 10, '保': 8})

    def test_preference_and_score_break_ties_and_hard_conditions_stay_excluded(self):
        profile = plan_profile()
        profile['basic_info']['gaokao_score'] = 600
        profile['constraints'] = {'excluded_cities': ['深圳'], 'preferred_cities': ['广州']}
        pool = [{'candidate_id': i, 'university_id': str(i), 'province': '广东', 'subject_type': '物理类',
                 'city': city, 'major_name': '软件工程', 'admission_history': [
                     {'year': 2025, 'min_rank': 20001, 'min_score': score}]}
                for i, (city, score) in enumerate([('深圳市', 600), ('广州', 612), ('广州', 600), ('北京', 600)], 1)]
        ranked, rejected = rank_pool(pool, profile, {}, [])
        self.assertEqual(sum(rejected.values()), 1)
        self.assertEqual(ranked[0].candidate['candidate_id'], 3)
        selected = select_choices(ranked, lambda c: c['candidate_id'] != 3)
        self.assertEqual([x.candidate['candidate_id'] for x in selected], [2, 4])
