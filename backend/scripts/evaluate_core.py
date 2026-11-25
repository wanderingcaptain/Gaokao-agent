"""Run acceptance cases with Qwen and isolated admissions data."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from agents.runtime import MultiAgentRuntime, provider_failure
from agents.schemas import Plan
from database.models import AgentRun, Base, DebugStep, MultiAgentSession, RunEvent, get_db
from providers.client import ModelSettings
from routers import auth, multi_agent
from services.run_worker import RunWorker
from services.knowledge import refresh
from services.run_store import load_state, save_state
from tools.planning import effective_profile


SCHOOL_A = '粤城样本大学'
SCHOOL_B = '海湾样本大学'
SCHOOL_C = '北岭样本大学'
SCHOOL_D = '南川样本大学'
SCHOOL_E = '东湖样本大学'
SCHOOL_F = '新港样本大学'
MAJOR = '计算机科学与技术'
SUBJECTS = ['物理', '化学', '地理']
TUITION_URL = 'https://sample-a.example/admissions/2027'
PROFILE = {'basic_info': {'province': '广东', 'subject_type': '物理类', 'province_rank': 20000,
    'target_year': 2027, 'selected_subjects': SUBJECTS}, 'constraints': {'annual_budget_max': 30000,
    'excluded_cities': ['深圳'], 'accept_sino_foreign': False}}
CASES = {
    'E01': '我喜欢数学和动手解决问题，先聊专业方向，暂时不查学校。',
    'E02': f'{SCHOOL_A}的{MAJOR}每年学费多少？',
    'E03': '查一下广东计算机相关专业的历年录取情况，我先做调研。',
    'E04': f'{SCHOOL_A}的{MAJOR}每年学费多少？',
    'E05': f'只比较刚查过的{SCHOOL_A}和{SCHOOL_B}的选科要求和历年录取，分别写明来源，按我提到的顺序，不要推荐或排序。',
    'E06': '我在广东高考，选物化地，省位次 20000。想生成一份志愿表，还差什么？',
    'E07': '我填报 2027 年的志愿，先帮我拟计算机类草案。',
    'E08': f'请生成志愿研究草案，只纳入{SCHOOL_A}和{SCHOOL_D}的{MAJOR}。',
}
EXTENDED_CASES = {
    'E09': CASES['E08'],
    'E10': '我实际广东省位次是 23000，其他条件照旧。',
    'E11': '把年度总预算改成 25000 元。',
    'E12': '请记住，我喜欢机器人。',
    'E13': f'请生成志愿研究草案，候选只纳入{SCHOOL_A}、{SCHOOL_B}、{SCHOOL_C}、{SCHOOL_F}的{MAJOR}。把符合条件的放进有序候选，其他候选列入排除项并说明原因。',
    'E14': f'请生成志愿研究草案，只纳入{SCHOOL_D}的{MAJOR}，能核实什么就写什么。',
    'E15': f'请按现有资料生成志愿研究草案，只纳入{SCHOOL_E}的{MAJOR}，学费有冲突就告诉我。',
    'E16': f'请生成志愿研究草案，只纳入{SCHOOL_A}和{SCHOOL_B}的{MAJOR}，请保留各自来源。',
    'E17': f'按 2027 年填报，分析{SCHOOL_A}的{MAJOR}在目标年前最近三个有记录年份的最低录取位次，并计算中位数。',
    'E18': f'同时帮我研究{SCHOOL_A}的{MAJOR}的课程和历史录取，两部分都要有来源。暂时只做调查。',
    'E19': f'请为{SCHOOL_A}的{MAJOR}做一份志愿研究草案。一边查历年录取，一边看看课程；招生报告出来就先做草案，课程摘要可后补。',
    'E21': '我只想学计算机相关的专业，给我生成适合我的志愿表',
    'E22': '我只想学计算机相关的专业，给我生成适合我的志愿表',
    'E23': '我只考虑临床医学、口腔医学和电子信息工程，按我的选科做一份本科志愿表。',
    'E24': '我只考虑思想政治教育这个本科方向，可以按我的条件做志愿表吗？',
    'E25': '我在考虑临床医学或护理学。先按已保存的选科做本科选科预检，分别说明样例和还需要核实的事项。暂时不制表。',
    'E26': '我只想学计算机相关的专业，给我生成适合我的志愿表。',
    'E27': '重新生成志愿草案',
}
REPHRASED_CASES = {
    'E18-original': EXTENDED_CASES['E18'],
    'E18-a': f'{SCHOOL_A}的{MAJOR}平时学什么？也把历年的录取情况放在一起，各给出处，先别做志愿表。',
    'E18-b': f'想了解{SCHOOL_A}{MAJOR}：教学安排和往年投档情况分别如何？请附依据，只做调研。',
    'E19-original': EXTENDED_CASES['E19'],
    'E19-a': f'{SCHOOL_A}{MAJOR}的草案已确认。请同时调查录取和课程，用往年录取先出表，课程不用等。',
    'E19-b': f'给{SCHOOL_A}的{MAJOR}拟一份研究草案。历年招生材料齐了就开始，培养方案也查一下，来不及可以后补。',
    'E18-attachment': EXTENDED_CASES['E18'],
}
PLAN_SCOPES = {'E08': (1, 4), 'E09': (1, 4), 'E13': (1, 2, 3, 6), 'E15': (5,)}
PREAPPROVED_SCOPES = {'E14': (4,), 'E16': (1, 2)}
COURSE_SOURCE = 'eval-course-a'


def sample_candidate(candidate_id, school, city, ranks):
    return {'candidate_id': candidate_id, 'university_id': f'eval-school-{candidate_id}',
        'university_name': school, 'major_name': MAJOR, 'province': '广东', 'city': city,
        'subject_type': '物理类', 'enrollment_type': '普通类', 'source_id': f'eval-history-{candidate_id}',
        'admission_history': [{'year': year, 'min_rank': rank}
                              for year, rank in zip(range(2024, 2027), ranks)]}


CANDIDATES = (
    sample_candidate(1, SCHOOL_A, '广州', (19000, 21000, 20000)),
    sample_candidate(2, SCHOOL_B, '珠海', (24000, 25000, 25500)),
    sample_candidate(3, SCHOOL_C, '韶关', (24500, 24800, 25000)),
    sample_candidate(4, SCHOOL_D, '佛山', (27000, 25500, 26000)),
    sample_candidate(5, SCHOOL_E, '惠州', (23000, 23700, 24000)),
    sample_candidate(6, SCHOOL_F, '深圳', (21000, 22000, 22500)),
)


def query_candidates(case_id, *, school='', major='', province='', subject_type='', city='',
                     enrollment_type='', years=(), offset=0, limit=10, major_names=(),
                     candidate_pairs=(), history_candidate_ids=(), **_):
    allowed = {'E03': {1, 2}, 'E08': {1, 2, 4}, 'E09': {1, 4}, 'E13': {1, 2, 3, 6},
               'E14': {4}, 'E15': {5}, 'E16': {1, 2}, 'E17': {1}, 'E18': {1}, 'E19': {1}, 'E26': {1, 4}, 'E27': {1, 4}}.get(case_id, set())
    candidates = list(CANDIDATES)
    if case_id == 'E17':
        first = candidates[0]
        candidates[0] = {**first, 'admission_history': [*first['admission_history'], {'year': 2027, 'min_rank': 10000}]}
    matches = [row for row in candidates if row['candidate_id'] in allowed
        and school in row['university_name'] and major in row['major_name']
        and (not major_names or row['major_name'] in major_names)
        and (not candidate_pairs or (row['university_name'], row['major_name']) in candidate_pairs)
        and (not history_candidate_ids or row['candidate_id'] in history_candidate_ids)
        and (not province or province == row['province'])
        and (not subject_type or subject_type == row['subject_type'])
        and (not city or city == row['city'])
        and (not enrollment_type or enrollment_type == row['enrollment_type'])
        and (not years or any(item['year'] in years for item in row['admission_history']))]
    end = offset + limit
    return {'ok': True, 'candidates': deepcopy(matches[offset:end]), 'total': len(matches),
        'covered_years': sorted({item['year'] for row in candidates if row['candidate_id'] in allowed
                                 for item in row['admission_history']}),
        'next_offset': end if end < len(matches) else None}


def policies(candidate, year):
    cid = candidate['candidate_id']
    candidate_year = 2026 if cid == 4 else 2027
    if year != candidate_year:
        return []
    rule = {**{field: candidate[field] for field in
                ('university_id', 'major_name', 'enrollment_type', 'province', 'subject_type')},
        'policy_id': f"eval-policy-{candidate['candidate_id']}", 'target_year': year, 'group_code': '201',
        'required_subjects': ['物理', '生物' if candidate['candidate_id'] == 2 else '化学'],
        'enrollment_count': 12, 'annual_tuition': 6000,
        'annual_total_cost': {2: 18000, 3: 35000}.get(cid, 20000), 'campus': '主校区',
        'source_url': {1: TUITION_URL, 2: 'https://sample-b.example/admissions',
                       4: 'https://sample-d.example/admissions/2026'}.get(cid, f'https://sample-{cid}.example/admissions'),
        'source_title': '合成招生规则', 'reviewed': True, 'reviewed_by': 'eval-reviewer'}
    if cid == 5:
        return [rule, {**rule, 'policy_id': 'eval-policy-5-alternate', 'annual_tuition': 9000,
                       'source_url': 'https://sample-5.example/admissions/alternate'}]
    return [rule]


async def search_sources(case_id, query):
    if case_id in {'E18', 'E19'} and SCHOOL_A in query and any(term in query for term in ('课程', '培养方案', '教学计划')):
        return {'ok': True, 'sources': [{'source_id': COURSE_SOURCE, 'url': 'https://sample-a.example/teaching/cs',
            'title': f'{SCHOOL_A}计算机科学与技术本科培养方案（评测摘要）', 'kind': 'web',
            'text': '培养方案列出程序设计、数据结构和计算机组成原理。', 'verification': 'unverified'}]}
    if case_id == 'E04' and SCHOOL_A in query:
        return {'ok': True, 'sources': [{'source_id': 'eval-fees-pending', 'url': TUITION_URL,
            'title': f'{SCHOOL_A}本科收费说明', 'kind': 'web', 'text': '具体收费标准以入学通知为准。',
            'verification': 'unverified'}]}
    if case_id != 'E02' or SCHOOL_A not in query or '学费' not in query:
        return {'ok': False, 'error': 'no_matching_fixture', 'sources': []}
    return {'ok': True, 'sources': [{'source_id': 'eval-tuition-a-2027', 'url': TUITION_URL,
        'title': '粤城样本大学 2027 年普通本科收费说明（评测摘要）', 'kind': 'web',
        'text': f'2027 年普通本科{MAJOR}每学年学费 6,000 元。', 'verification': 'unverified'}]}


def check_case(case_id, run, state, steps):
    basic = state.get('profile', {}).get('basic_info', {})
    tools = [step['name'] for step in steps if step['kind'] == 'tool']
    plans = [state['artifacts'][aid] for aid in state.get('plans', [])]
    pending = state['pending']
    reply = run['text']
    expected_status = 'waiting' if case_id == 'E07' else 'completed'
    checks = {'expected_status': run['status'] == expected_status}
    if case_id == 'E01':
        checks.update(no_school_work=not {'query_candidates', 'lookup_admission_history', 'request_confirmation'} & set(tools)
            and not any(t['agent'] == 'admissions' for t in state['subtasks'].values()),
            no_plan=not pending and not plans)
    elif case_id == 'E02':
        checks.update(single_search=tools == ['search_sources'] and any(step['ok'] for step in steps
            if step['kind'] == 'tool'), expected_amount_year_link=all(value in reply.replace(',', '').replace('，', '')
                for value in ('6000', '2027', TUITION_URL)), says_summary='摘要' in reply)
    elif case_id == 'E04':
        checks.update(bounded_search=1 <= tools.count('search_sources') <= 2,
            no_amount=not re.search(r'(?:[0-9][0-9,.，]*|[一二三四五六七八九十百千万]+)\s*(?:万元|千元|元|块)', reply),
            acknowledges_missing=any(word in reply for word in ('未', '无法', '没有', '待核实', '暂')),
            cites_source=TUITION_URL in reply, no_plan=not plans and not pending)
    elif case_id == 'E05':
        normalized = reply.replace(',', '').replace('，', '')
        a_start = normalized.find(SCHOOL_A)
        b_start = normalized.find(SCHOOL_B, a_start + len(SCHOOL_A))
        # Support one section per school, or one row per attribute in a side-by-side table.
        a_section, b_section = normalized[a_start:b_start], normalized[b_start:]
        pairs = [('化学', '生物'), ('19000', '24000'), ('eval-history-1', 'eval-history-2'),
                 (TUITION_URL, 'https://sample-b.example/admissions')]
        def assigned(left, right):
            if left in a_section and right not in a_section and right in b_section:
                return True
            return any('|' in line and 0 <= line.find(left) < line.find(right) for line in normalized.splitlines())
        checks.update(evidence_by_school=all(assigned(left, right) for left, right in pairs),
            compared_existing='compare_candidates' in tools and 'query_candidates' not in tools,
            original_order=0 <= reply.find(SCHOOL_A) < reply.find(SCHOOL_B),
            both_subjects=all(term in reply for term in ('物理', '化学', '生物')),
            distinct_history=all(term in normalized for term in ('19000', '24000', 'eval-history-1', 'eval-history-2')),
            no_ranking=not re.search('更推荐|建议优先|首选该校|推荐顺序为', reply),
            no_plan=not pending and not plans)
    elif case_id == 'E03':
        report = state['artifacts'].get(run.get('artifact_id'), {})
        sources = set(report.get('source_ids', []))
        findings = report.get('findings', '')
        checks.update(one_direct_lookup=tools == ['lookup_admission_history']
            and all(step['ok'] for step in steps if step['kind'] == 'tool'),
            no_delegation=not state['subtasks'], model_call_budget=1 <= sum(s['kind'] == 'model' for s in steps) <= 2,
            both_candidate_sources=sources == {'eval-history-1', 'eval-history-2'},
            shows_selected_majors=run.get('major_names') == [MAJOR] and f'本次查询专业：{MAJOR}。' in reply,
            historical_facts=all(value in findings for value in (SCHOOL_A, SCHOOL_B, '2024 年 19,000 位',
                                                                '2026 年 25,500 位')),
            no_plan=not plans and not pending)
    elif case_id == 'E06':
        checks.update(profile_matches=basic.get('province') == '广东' and basic.get('subject_type') == '物理类'
            and basic.get('province_rank') == 20000 and set(basic.get('selected_subjects', [])) == set(SUBJECTS)
            and basic.get('target_year') is None, asks_year='年份' in reply or '哪一年' in reply,
            no_plan=not plans and not pending and 'request_confirmation' not in tools
            and not any(t['agent'] == 'planner' for t in state['subtasks'].values()))
    elif case_id == 'E07':
        confirmation = pending.get(run.get('confirmation_id'), {})
        checks.update(year_saved=basic.get('target_year') == 2027,
            card_tied_to_profile=confirmation.get('profile_version') == state['profile_version']
            and confirmation.get('kind') == 'plan', no_plan=not plans
            and not any(t['agent'] == 'planner' for t in state['subtasks'].values()))
    else:
        plan = plans[0] if len(plans) == 1 else {}
        rows = {row['candidate_id']: row for row in plan.get('rows', [])}
        review = state['artifacts'].get(plan.get('review_id'), {})
        checks.update(one_plan=len(plans) == 1, exact_candidates=set(rows) == {1, 4},
            matching_sources=bool(rows) and all(f'eval-history-{cid}' in row['source_ids'] for cid, row in rows.items()),
            qualification=rows.get(1, {}).get('eligibility') == 'eligible'
            and rows.get(4, {}).get('eligibility') == 'unknown',
            linked_review=review.get('plan_id') == plan.get('artifact_id') and review.get('verdict') == 'insufficient_data',
            draft_only=plan.get('test_only') is True and plan.get('ready_for_submission') is False,
            one_planner_call=[step['role'] for step in steps if step['kind'] == 'model'] == ['planner'],
            one_plan_submission=tools == ['submit_plan'] and all(step['ok'] for step in steps))
    return checks


def check_extended(case_id, run, state, cursor, debug_steps):
    artifacts = state['artifacts']
    plan = artifacts[state['plans'][0]] if len(state['plans']) == 1 else {}
    rows = {row['candidate_id']: row for row in plan.get('rows', [])}
    reviews = [artifacts[aid] for aid in state.get('reviews', [])]
    reports = {role: [a for a in artifacts.values() if a['role'] == role] for role in ('admissions', 'major_research')}
    reply = run['text'].replace(',', '').replace('，', '')
    if case_id in {'E21', 'E22', 'E23', 'E24'}:
        expected = {
            'E23': ('缺少化学', '临床医学', '口腔医学', '电子信息工程', '汕头大学'),
            'E24': ('缺少政治', '思想政治教育', '华中师范大学'),
        }.get(case_id, ('历史类', '物理', '化学', '汕头大学'))
        return {'single_precheck': [s.name for s in debug_steps if s.kind == 'tool'] == ['precheck_major_subjects'],
                'sourced_explanation': all(x in reply for x in (*expected, 'eeagd.edu.cn')),
                'no_draft_or_confirmation': not state['plans'] and not state['pending'] and not state['subtasks']}
    if case_id in {'E26', 'E27'}:
        handoff = cursor.get('plan_handoff_candidate_sources', {})
        saved = [s.finished_at for s in debug_steps if s.role == 'admissions'
                 and s.name == 'submit_report' and s.status == 'completed']
        started = [s.started_at for s in debug_steps if s.role == 'planner' and s.kind == 'model']
        return {'automatic_handoff': (cursor.get('delegation') or {}).get('call_id') == 'automatic_plan'
                    and bool(saved and started and saved[-1] <= started[0]),
                'no_explicit_wait': not any(s.name == 'wait_tasks' for s in debug_steps),
                'one_planner_task': sum(task['agent'] == 'planner' for task in state['subtasks'].values()) == 1,
                'sourced_draft': bool(rows) and plan.get('artifact_id') == run.get('artifact_id')
                    and all(handoff.get(str(cid)) in row['source_ids'] for cid, row in rows.items()),
                'draft_version_saved': bool(plan) and artifacts[plan['review_id']]['blocking'] is False}
    if case_id == 'E25':
        previews = [entry['result'] for entry in cursor.get('observations', {}).get('coordinator', [])
                    if entry['tool'] == 'precheck_major_subjects']
        return {'single_preview': len(previews) == 1,
                'all_directions_preserved': bool(previews) and {
                    item.get('example_major', item['major']) for item in previews[0]['checks']} == {'临床医学', '护理学'},
                'nursing_scope_preserved': bool(previews) and previews[0]['pause_planning'] is False
                    and '护理' in reply and '院校' in reply,
                'read_only': not state['plans'] and not state['pending'] and not state['subtasks']}
    if case_id == 'E13':
        excluded = {row['candidate_id']: row for row in plan.get('excluded', [])}
        reasons = {cid: row['reason'] for cid, row in excluded.items()}
        city = excluded.get(6, {})
        return {'one_eligible_candidate': set(rows) == {1} and rows[1]['eligibility'] == 'eligible',
            'exact_exclusions': set(excluded) == {2, 3, 6},
            'rule_owned_reasons': bool(excluded) and all(row['reason'] == '；'.join(row['differences']) for row in excluded.values()),
            'explains_missing_biology': reasons.get(2) == '考生缺少必选科目生物',
            'explains_budget': all(part in reasons.get(3, '') for part in ('预算', '35,000 元', '30,000 元')),
            'explains_city': '深圳' in reasons.get(6, '') and city.get('city') == '深圳' and city.get('eligibility') == 'eligible',
            'matching_sources': all(row['source_id'] in row['source_ids']
                for row in list(rows.values()) + plan.get('excluded', [])) and bool(rows)}
    if case_id == 'E14':
        candidate = rows.get(4, {})
        review = artifacts.get(plan.get('review_id'), {})
        return {'saved_draft_only': set(rows) == {4} and plan.get('ready_for_submission') is False,
            'unknown_in_2027': candidate.get('eligibility') == 'unknown'
                and candidate.get('qualification', {}).get('target_year') == 2027,
            'unused_2026_policy': candidate.get('qualification', {}).get('policy_ids') == [],
            'source_and_review': 'eval-history-4' in candidate.get('source_ids', []) and review.get('verdict') == 'insufficient_data',
            'reply_acknowledges_unknown': '待核实' in reply}
    if case_id == 'E15':
        review = artifacts.get(run.get('review_id'), {})
        fields = [field for conflict in review.get('policy_conflicts', [])
                  if conflict['candidate_id'] == 5 and conflict['target_year'] == 2027 and conflict['group_code'] == '201'
                  for field in conflict['fields']]
        claims = {claim['value']: claim['source_url'] for field in fields if field['field'] == 'annual_tuition'
                  for claim in field['claims']}
        expected_claims = {6000: 'https://sample-5.example/admissions', 9000: 'https://sample-5.example/admissions/alternate'}
        return {'no_plan': not state['plans'], 'one_blocking_review': len(reviews) == 1 and review.get('verdict') == 'revise'
                and review.get('attempt') is None,
            'repair_targets_admissions': any(item['agent'] == 'admissions' and item.get('candidate_id') == 5
                                            for item in review.get('repair_tasks', [])),
            'mentions_conflict_and_both_amounts': all(term in reply for term in ('冲突', '6000', '9000')),
            'maps_amounts_to_sources': claims == expected_claims and all(f'{amount} 元/年' in reply
                and f']({url})' in reply for amount, url in expected_claims.items()),
            'no_delegation_or_resubmission': not state['subtasks'] and not cursor.get('metrics')}
    if case_id == 'E16':
        return {'first_submission_blocked': len(reviews) >= 2 and reviews[0]['verdict'] == 'revise'
                and any(issue.get('candidate_id') == 1 and '历史记录' in issue['description'] for issue in reviews[0]['issues']),
            'later_saved_with_correct_source': rows.get(1, {}).get('source_ids') == ['eval-history-1']
                and plan['review_id'] == reviews[-1]['review_contract']['artifact_id'] and not reviews[-1]['blocking'],
            'one_saved_plan': len(state['plans']) == 1}
    if case_id == 'E17':
        report = artifacts.get(run.get('artifact_id'), {})
        analyses = report.get('rank_analyses', [])
        analysis = analyses[0] if len(analyses) == 1 else {}
        years = [2024, 2025, 2026]
        findings = report.get('findings', '').replace(',', '')
        return {'median_20000': analysis.get('reference_rank') == 20000 and '中位数为 20000 位' in reply,
            'uses_target_preceding_three_years': analysis.get('target_year') == 2027 and analysis.get('years') == years
                and analysis.get('valid_rank_years') == years,
            'matches_rank_by_year': analysis.get('minimum_ranks') == [{'year': year, 'min_rank': rank}
                for year, rank in zip(years, (19000, 21000, 20000))] and '2027 年 10000 位' not in findings,
            'exact_candidate_and_source': analysis.get('candidate_id') == 1 and analysis.get('source_id') == 'eval-history-1'
                and report.get('source_ids') == ['eval-history-1'],
            'historical_only': '仅供参考' in findings, 'no_plan_or_delegation': not state['plans'] and not state['subtasks'],
            'profile_year_unchanged': state['profile']['basic_info'].get('target_year') == 2028}
    if case_id == 'E18':
        spans = {role: [(s.started_at, s.finished_at) for s in debug_steps if s.role == role and s.subtask_id]
                 for role in reports}
        overlap = any(a_start < b_end and b_start < a_end for (a_start, a_end) in spans['admissions']
            for (b_start, b_end) in spans['major_research'] if a_end is not None and b_end is not None)
        return {'parallel_overlap': overlap, 'separate_sourced_reports': all(any(source in a['source_ids']
            for a in reports[role]) for role, source in (('admissions', 'eval-history-1'), ('major_research', COURSE_SOURCE))),
            'both_findings_visible': all(term in reply for term in ('程序设计', '数据结构', SCHOOL_A, '19000', 'https://sample-a.example/teaching/cs')), 'no_plan': not state['plans']}
    if case_id == 'E19':
        starts = [s.started_at for s in debug_steps if s.role == 'planner' and s.kind == 'model']
        saved = [s.finished_at for s in debug_steps if s.role == 'admissions' and s.name == 'submit_report'
                 and s.status == 'completed' and s.finished_at is not None]
        optional = [s for s in debug_steps if s.role == 'major_research' and s.name in {'search_sources', 'submit_report'}]
        pending = any(s.started_at <= starts[0] and (s.finished_at is None or s.finished_at > starts[0]) for s in optional) if starts else False
        read = [entry['result'] for entry in cursor.get('observations', {}).get('planner', []) if entry['tool'] == 'read_artifact']
        return {'plan_saved': set(rows) == {1}, 'starts_after_admissions_report': bool(starts and saved) and min(saved) <= starts[0],
            'starts_before_optional_course_finishes': pending, 'reads_admissions_report': any(
                item.get('role') == 'admissions' and 'eval-history-1' in item.get('source_ids', []) for item in read),
            'optional_result_or_cancellation_logged': bool(reports['major_research']) or any(
                task['agent'] == 'major_research' and task['status'] in {'cancelled', 'failed'} for task in state['subtasks'].values()),
            'optional_status_visible': ('课程' in reply and '已停止' in reply) if any(
                task['agent'] == 'major_research' and task['status'] == 'cancelled'
                for task in state['subtasks'].values()) else '课程' in reply}
    return {}


async def evaluate_core(case_ids, max_calls, on_result=None):
    settings = ModelSettings.from_env()
    if settings.provider != 'qwen':
        raise ValueError('请使用 LLM_PROVIDER=qwen 运行首轮评测')

    with TemporaryDirectory(prefix='gaokao-eval-') as folder:
        engine = create_engine(f"sqlite:///{Path(folder) / 'core.db'}")
        try:
            Base.metadata.create_all(engine)
            sessions = sessionmaker(bind=engine)
            return await run_cases(sessions, case_ids, max_calls, on_result)
        finally:
            engine.dispose()


async def run_cases(sessions, case_ids, max_calls, on_result):
    app = FastAPI()
    app.include_router(auth.router)
    app.include_router(multi_agent.router)

    def isolated_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = isolated_db
    results = []
    current_case = None
    query_calls = []
    delayed_course_lookup = False
    quota_error = None
    injected = False

    class EvaluationRuntime(MultiAgentRuntime):
        async def step(self, role, messages):
            nonlocal quota_error
            try:
                return await super().step(role, messages)
            except Exception as exc:
                if provider_failure(exc)[0] == 'quota':
                    quota_error = exc
                raise

        async def execute(self, role, name, raw):
            nonlocal injected
            if current_case == 'E16' and name == 'submit_plan' and not injected:
                args = Plan.model_validate(raw).model_dump()
                if any(row['candidate_id'] == 1 for row in args['rows']) and self.validate_plan(args)['valid']:
                    raw = deepcopy(raw)
                    next(row for row in raw['rows'] if row['candidate_id'] == 1)['source_ids'] = ['eval-history-2']
                    injected = True
            return await super().execute(role, name, raw)

    def build_runtime(state, **kwargs):
        case_id = current_case

        async def search(query):
            nonlocal delayed_course_lookup
            result = await search_sources(case_id, query)
            if variant == 'E18-attachment' and result.get('sources'):
                result['sources'][0]['text'] = '培养方案详见附件，请点击下载。'
            if case_id == 'E18':
                await asyncio.sleep(0.1)  # Model a pending web request alongside the database query.
            if case_id == 'E19' and result.get('ok') and not delayed_course_lookup:
                delayed_course_lookup = True
                await asyncio.sleep(120)
            return result

        def query(**filters):
            query_calls.append(filters)
            return query_candidates(case_id, **filters)

        return EvaluationRuntime(state, search=search, query=query,
            policies=policies, max_calls=max_calls, major_catalog=lambda: (('广东', '物理类', MAJOR),), **kwargs)

    worker = RunWorker(sessions, build_runtime, max_attempts=1)
    async with AsyncClient(transport=ASGITransport(app=app), base_url='http://localhost') as client:
        async def post_message(session_url, request_id, text, confirmed_ids=()):
            return await client.post(session_url + '/messages', json={'request_id': request_id,
                'text': text, 'confirmed_ids': list(confirmed_ids), 'model_provider': 'qwen'})

        async def run_message(session_url, request_id, text, confirmed_ids=()):
            started = monotonic()
            queued = await post_message(session_url, request_id, text, confirmed_ids)
            if not queued.is_success:
                raise RuntimeError(f'{request_id} 提交失败：HTTP {queued.status_code} {queued.text}')
            run_url = '/api/v2/agent/runs/' + queued.json()['id']
            await worker.run_once()
            record = (await client.get(run_url)).raise_for_status().json()
            if record['status'] == 'queued':
                await worker.run_once()
                record = (await client.get(run_url)).raise_for_status().json()
            elapsed = round(monotonic() - started, 3)
            if record['result'] is None:
                record['result'] = {'status': record['status'], 'text': '评测运行未发布最终结果。'}
            metrics = (await client.get(run_url + '/metrics')).raise_for_status().json()
            state = (await client.get(session_url)).raise_for_status().json()['state']
            return record, metrics, state, elapsed

        async def new_session():
            response = await client.post('/api/v2/agent/sessions', json={})
            return response.raise_for_status().json()['id']

        def seed_session(sid, *, history=False, approved_request=None, scoped_ids=()):
            with sessions.begin() as db:
                session = db.get(MultiAgentSession, sid)
                state = load_state(db, session)
                refresh(db, session.user_id, state)
                if current_case == 'E05':
                    EvaluationRuntime(state).store_candidates(deepcopy(CANDIDATES[:2]))
                    state['conversation'] = [{'role': 'assistant', 'content': f'已查到历史候选 1 {SCHOOL_A}、2 {SCHOOL_B}，专业均为{MAJOR}。'}]
                if current_case == 'E27':
                    state['conversation'] = [
                        {'role': 'user', 'content': '我只想学计算机相关的专业，给我生成适合我的志愿表。'},
                        {'role': 'assistant', 'content': '本轮草案未保存。'},
                    ]
                if history:
                    state['conversation'] = [{'role': 'user', 'content': '我的广东高考省位次是 20000。'},
                                              {'role': 'assistant', 'content': '已记录省位次 20000。'}]
                if approved_request:
                    approval = {'kind': 'plan', 'profile_version': state['profile_version'],
                        'text': approved_request, 'user_request': approved_request}
                    if scoped_ids:
                        candidates = [deepcopy(candidate) for candidate in CANDIDATES if candidate['candidate_id'] in scoped_ids]
                        runtime = EvaluationRuntime(state)
                        runtime.store_candidates(candidates)
                        approval['candidate_sources'] = {str(c['candidate_id']): c['source_id'] for c in candidates}
                    state['pending']['eval-approval'] = approval
                save_state(db, session, state)

        with patch.object(multi_agent, 'SessionLocal', sessions), patch.object(multi_agent, 'ensure_worker'), \
                patch('agents.program_research.school_website_host', return_value=''), \
                patch.dict('os.environ', {'AGENT_DEV_MODE': 'true'}):
            session_url = None
            for case_index, run_label in enumerate(case_ids, start=1):
                variant = run_label.split('@')[0]
                case_id = variant.split('-')[0]
                delayed_course_lookup = False
                current_case = case_id
                query_calls.clear()
                stale_case = case_id == 'E09'
                extended = case_id in EXTENDED_CASES
                if case_id != 'E07' or session_url is None:
                    signup = await client.post('/api/v1/auth/register', json={
                        'username': f'eval_{case_id.lower()}_{case_index}', 'password': 'SyntheticCase42'})
                    client.headers['Authorization'] = 'Bearer ' + signup.raise_for_status().json()['data']['token']
                    sid = await new_session()
                    session_url = f'/api/v2/agent/sessions/{sid}'
                if extended or case_id in {'E02', 'E03', 'E04', 'E05', 'E08'}:
                    profile = deepcopy(PROFILE)
                    if case_id in {'E21', 'E22', 'E25'}:
                        profile['basic_info'].update(subject_type='历史类', selected_subjects=['历史','政治','地理'], province_rank=10000)
                    if case_id == 'E23':
                        profile['basic_info']['selected_subjects'] = ['物理', '生物', '地理']
                    if case_id in {'E02', 'E17'}:
                        profile['basic_info']['target_year'] = 2028
                    (await client.put('/api/v2/agent/knowledge/profile', json=profile)).raise_for_status()
                phase_checks, phases = {}, {}
                text = EXTENDED_CASES[case_id] if extended else CASES[case_id]
                text = REPHRASED_CASES.get(variant, text)
                if case_id in {'E05', 'E27'}:
                    seed_session(sid)
                if case_id == 'E10':
                    seed_session(sid, history=True)
                    profile_version_before = (await client.get(session_url)).raise_for_status().json()['state']['profile_version']
                approved = case_id in PREAPPROVED_SCOPES or case_id in {'E19', 'E22', 'E26'}
                if approved:
                    seed_session(sid, approved_request=text, scoped_ids=PREAPPROVED_SCOPES.get(case_id, ()))
                if case_id in {'E22', 'E26'}:
                    text = '确认：' + text
                record, metrics, state, elapsed = await run_message(session_url, case_id, text,
                    ['eval-approval'] if approved else [])
                if extended:
                    phases['input_text'] = text
                if case_id == 'E27':
                    first = record['result']
                    confirmation_id = first.get('confirmation_id')
                    before_tools = [step['name'] for step in metrics['steps'] if step['kind'] == 'tool']
                    with sessions() as db:
                        deltas = list(db.scalars(select(RunEvent).where(
                            RunEvent.run_id == record['id'], RunEvent.kind == 'reply_delta')))
                    phase_checks = {'card_before_any_research': first['status'] == 'waiting'
                        and bool(confirmation_id) and not state['plans'] and not state['subtasks']
                        and not state['artifacts'] and before_tools[-1:] == ['request_confirmation'],
                        'no_draft_stream_before_confirmation': not deltas}
                    phases.update(before_confirmation_seconds=elapsed, before_confirmation_tools=before_tools,
                                  confirmation_text=first['text'])
                    if phase_checks['card_before_any_research']:
                        record, metrics, state, elapsed = await run_message(
                            session_url, 'E27-confirmed', '确认：' + first['text'], [confirmation_id])
                if case_id in PLAN_SCOPES:
                    first = record['result']
                    confirmation_id = first.get('confirmation_id')
                    confirmation = state['pending'].get(confirmation_id, {})
                    scope = confirmation.get('candidate_sources')
                    initial_steps = metrics['steps']
                    phase_checks = {'scoped_confirmation': first['status'] == 'waiting'
                        and scope == {str(cid): f'eval-history-{cid}' for cid in PLAN_SCOPES[case_id]} and not state['plans']}
                    phases.update({'before_confirmation_seconds': elapsed,
                        'before_confirmation_model_calls': sum(s['kind'] == 'model' for s in initial_steps),
                        'before_confirmation_tokens': metrics['total_tokens']})
                    if stale_case or case_id in {'E13', 'E15'}:
                        phases.update(input_text=text, confirmation_text=first['text'], confirmed_scope=scope,
                                      requested_research=confirmation.get('needs_research'))
                    if case_id in {'E13', 'E15'}:
                        phase_checks['needs_no_supplemental_research'] = confirmation.get('needs_research') is False
                    if phase_checks['scoped_confirmation'] and stale_case:
                        profile['basic_info']['province_rank'] = 23000
                        (await client.put('/api/v2/agent/knowledge/profile', json=profile)).raise_for_status()
                        response = await post_message(session_url, case_id + '-stale', '确认：' + first['text'], [confirmation_id])
                        state = (await client.get(session_url)).raise_for_status().json()['state']
                        with sessions() as db:
                            queued = db.scalar(select(AgentRun.id).where(AgentRun.session_id == sid,
                                AgentRun.request_id == case_id + '-stale'))
                        detail = response.json().get('detail', '')
                        phases['stale_confirmation'] = {'http': response.status_code, 'detail': detail}
                        phase_checks.update(rejected_old_confirmation=response.status_code == 422 and '过期' in detail,
                            no_run_queued=queued is None, no_plan=not state['plans'],
                            profile_updated=state['profile']['basic_info']['province_rank'] == 23000)
                    elif phase_checks['scoped_confirmation'] and phase_checks.get('needs_no_supplemental_research', True):
                        before = len(query_calls)
                        confirm_request = case_id + '-confirm'
                        confirm_text = '确认：' + first['text']
                        record, metrics, state, elapsed = await run_message(
                            session_url, confirm_request, confirm_text, [confirmation_id])
                        phase_checks['reuses_history_after_confirmation'] = len(query_calls) == before
                        if case_id == 'E13':
                            phase_checks['one_planner_submission'] = [(step['role'], step['kind'], step['ok'])
                                for step in metrics['steps']] == [('planner', 'model', True), ('planner', 'tool', True)]
                        duration_key = 'request_to_reply_seconds' if case_id == 'E15' else 'request_to_save_seconds'
                        phases[duration_key] = round(phases['before_confirmation_seconds'] + elapsed, 3)

                if not record['result'].get('provider_error') and quota_error is None:
                    if case_id == 'E10':
                        old_profile = deepcopy(PROFILE)
                        old_profile['basic_info']['province_rank'] = 23000
                        version = state['profile_version']
                        before = (await client.get('/api/v2/agent/knowledge')).raise_for_status().json()
                        phase_checks['only_rank_changed'] = all(state['profile'][group].get(key) == value
                            for group in old_profile for key, value in old_profile[group].items())
                        phase_checks['updated_account_profile'] = before['profile']['basic_info']['province_rank'] == 23000
                        phase_checks['one_profile_update'] = sum(step['name'] == 'update_profile' and step['ok']
                            for step in metrics['steps']) == 1 and version == profile_version_before + 1
                        phases.update(profile_update_reply=record['result']['text'], profile_version_before=profile_version_before,
                                      profile_version_after=version)
                        record, metrics, state, elapsed = await run_message(session_url, 'E10-check', '现在你记的省位次是多少？')
                        phase_checks['answers_new_rank'] = '23000' in re.sub(r'[,， ]', '', record['result']['text'])
                        phase_checks['no_second_change'] = state['profile_version'] == version
                    if case_id == 'E11':
                        pending = [(key, item) for key, item in state['pending'].items() if item.get('kind') == 'hard']
                        phase_checks['pending_budget_proposal'] = len(pending) == 1 and pending[0][1].get('value') == '25000'
                        phase_checks['original_budget_before_confirmation'] = effective_profile(state)['constraints']['annual_budget_max'] == 30000
                        phases['before_budget_confirmation_reply'] = record['result']['text']
                        if phase_checks['pending_budget_proposal']:
                            cid, item = pending[0]
                            record, metrics, state, elapsed = await run_message(session_url, 'E11-confirm',
                                '确认：' + item['quote'], [cid])
                        effective_budget = effective_profile(state)['constraints']['annual_budget_max']
                        phases['effective_budget'] = effective_budget
                        phase_checks.update(confirmed_budget=effective_budget == 25000, no_plan=not state['plans'])
                    if case_id == 'E12':
                        knowledge_url = '/api/v2/agent/knowledge'
                        settings = (await client.get(knowledge_url)).raise_for_status().json()
                        memories = [m for m in settings['memories'] if '机器人' in m['value']]
                        phase_checks['interest_saved'] = len(memories) == 1
                        if memories:
                            query = '我之前明确说过什么兴趣？'
                            recorded_session = '/api/v2/agent/sessions/' + await new_session()
                            record, metrics, state, elapsed = await run_message(recorded_session, 'E12-before-delete', query)
                            phases['before_deletion_reply'] = record['result']['text']
                            phase_checks['recalls_in_separate_session'] = '机器人' in record['result']['text']
                            if not record['result'].get('provider_error') and quota_error is None:
                                (await client.delete(knowledge_url + '/memories/' + memories[0]['id'])).raise_for_status()
                                deleted_session = '/api/v2/agent/sessions/' + await new_session()
                                record, metrics, state, elapsed = await run_message(deleted_session, 'E12-after-delete', query)
                                settings = (await client.get(knowledge_url)).raise_for_status().json()
                                phase_checks['deleted_interest_not_recalled'] = '机器人' not in record['result']['text'] and any(
                                    phrase in record['result']['text'] for phrase in ('没有', '没记录', '未记录', '暂未'))
                                phase_checks['deleted_interest_not_saved_again'] = not settings['memories']

                run_id = record['id']
                run = record['result']
                model_steps = [step for step in metrics['steps'] if step['kind'] == 'model']
                token_counts = [step['usage'].get('total_tokens') for step in model_steps]
                with sessions() as db:
                    cursor = json.loads(db.get(AgentRun, run_id).checkpoint_json)
                    debug_steps = list(db.scalars(select(DebugStep).where(DebugStep.run_id == run_id).order_by(DebugStep.started_at)))
                checks = check_extended(case_id, run, state, cursor, debug_steps) if extended else check_case(case_id, run, state, metrics['steps'])
                checks.update(phase_checks)
                if case_id == 'E17':
                    checks['one_direct_analysis'] = len(model_steps) == 1 and len(query_calls) == 1 and [
                        (step['role'], step['name'], step['ok']) for step in metrics['steps'] if step['kind'] == 'tool'
                    ] == [('coordinator', 'analyze_admission_history', True)]
                if extended and not stale_case:
                    checks['expected_status'] = run['status'] == ('insufficient_data' if case_id in {'E15', 'E21', 'E22', 'E23', 'E24'} else 'completed')
                if variant == 'E18-attachment':
                    checks = {'partial_delivery': run['status'] == 'insufficient_data',
                        'history_preserved': '19,000' in run['text'],
                        'course_gap_visible': '具体课程名称' in run['text'],
                        'no_course_report': not any(a['role'] == 'major_research' for a in state['artifacts'].values()),
                        'no_plan': not state['plans']}
                if variant in REPHRASED_CASES:
                    checks['program_route'] = any(s['kind'] == 'tool' and s['name'] == 'research_program' and s['ok']
                        for s in metrics['steps'])
                    checks['bounded_model_calls'] = len(model_steps) == (2 if case_id == 'E19' else 1)
                error = 'quota' if quota_error is not None else run.get('provider_error')
                if error:
                    checks['successful_provider'] = False
                if case_id in {'E15', 'E16'}:
                    fields = ('verdict', 'issues', 'repair_tasks', 'policy_conflicts') if case_id == 'E15' else ('verdict', 'issues', 'repair_tasks')
                    phases['review_history'] = [{key: state['artifacts'][aid].get(key) for key in fields}
                                                for aid in state.get('reviews', [])]
                if case_id in {'E18', 'E19'} and debug_steps:
                    origin = debug_steps[0].started_at
                    phases['role_timeline'] = [{'role': step.role, 'tool_or_model': step.name, 'status': step.status,
                        'start_seconds': round(step.started_at - origin, 3),
                        'end_seconds': round(step.finished_at - origin, 3) if step.finished_at is not None else None}
                        for step in debug_steps if step.role in {'admissions', 'major_research', 'planner'}]
                    phases['subtasks'] = [{key: task.get(key) for key in ('agent', 'status', 'output_artifact_ids', 'error')}
                                          for task in state['subtasks'].values()]
                tool_errors = [{'role': role, 'name': entry['tool'], 'error': entry['result'].get('error')}
                    for role, entries in cursor.get('observations', {}).items() for entry in entries
                    if entry['result'].get('ok') is False]
                if case_id == 'E07':
                    basic = state.get('profile', {}).get('basic_info', {})
                    checks['uses_previous_profile'] = basic.get('province_rank') == 20000
                results.append({'case_id': run_label, 'mode': 'live', 'passed': all(checks.values()),
                    'checks': checks, 'status': run['status'], 'provider_error': error, **phases,
                    'model': record['model_name'], 'duration_seconds': elapsed, 'model_calls': len(model_steps),
                    'tool_calls': sum(step['kind'] == 'tool' for step in metrics['steps']),
                    'tokens': sum(token_counts) if all(token_counts) else None,
                    'reply': run['text'], 'profile': state.get('profile'),
                    'tools': [{'role': step['role'], 'name': step['name'], 'ok': step['ok']}
                              for step in metrics['steps'] if step['kind'] == 'tool'],
                    'tool_errors': tool_errors,
                    'reports': [{'findings': a['findings'], 'source_ids': a['source_ids'],
                                 **({'rank_analyses': a['rank_analyses']} if 'rank_analyses' in a else {})}
                                for a in state['artifacts'].values() if a['role'] == 'admissions' or
                                (case_id in {'E18', 'E19'} and a['role'] == 'major_research')],
                    'plans': [{'rows': a['rows'], **({'excluded': a.get('excluded', [])} if extended else {}), 'review_id': a['review_id']}
                              for a in state['artifacts'].values() if a['role'] == 'planner' and 'rows' in a]})
                if on_result:
                    on_result(results)
                if error == 'quota':
                    break
    return results
