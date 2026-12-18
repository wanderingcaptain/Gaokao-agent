"""Session-scoped v2 tools shared by the bounded multi-role runtime."""
import asyncio
import json
import re
import time
from collections import defaultdict, deque
from copy import deepcopy
from uuid import uuid4

from agents.schemas import MAX_PLAN_REPORT_CANDIDATES, PERMISSIONS, PLAN_TOOLS, SCHEMAS, PlanAdmissionsReport
from contracts.plan_limits import GUANGDONG_MIN_SCHOOLS, MAX_CHOICES
from tools.plan_operations import PlanOperations, full_plan_text, plan_scope
from tools.plan_selection import coverage, extended, reachable
from tools.portfolio_planner import check_portfolio, repair_feedback
from agents.research import history_major_names, public_query
from tools.planning import (effective_profile, candidate_detail, constraint_differences, historical_risk,
                            missing_plan_fields, normalize_gaokao_profile, require_plan_profile)
from tools.risk import RATIO_CHONG_MAX, RATIO_WEN_MAX
from contracts.storage import envelope, digest
from services.plan_review import review_plan
from services.qualification import assess, subject_requirements_preview, supports_subject_precheck
from contracts.artifacts import Subtask


HISTORY_PAGE_SIZE = 8
PLAN_MAJOR_FIRST_PAGE_SIZE = 8


def history_table(candidates, years):
    lines = ['| 院校 | 专业 | 科类 | 招生类型 | 历年最低位次与分数 |', '| --- | --- | --- | --- | --- |']
    for candidate in candidates:
        facts = []
        for row in candidate.get('admission_history', []):
            year = row['year']
            if years and year not in years:
                continue
            rank, score = row.get('min_rank'), row.get('min_score')
            rank_text = f'{rank:,} 位' if rank and rank > 0 else '位次暂无'
            score_text = f'（{score:g} 分）' if score and score > 0 else ''
            facts.append(f'{year} 年 {rank_text}{score_text}')
        cells = [candidate.get(key) or '—' for key in
                 ('university_name', 'major_name', 'subject_type', 'enrollment_type')]
        cells.append('、'.join(facts) or '暂无对应年份记录')
        lines.append('| ' + ' | '.join(' '.join(cell.split()).replace('|', '｜') for cell in cells) + ' |')
    return '\n'.join(lines)


class ResearchTools(PlanOperations):
    def artifact(self, role, body, artifact_id=None):
        aid = artifact_id or 'artifact_' + uuid4().hex
        self.state['artifacts'][aid] = {'artifact_id': aid, 'role': role,
            'profile_version': self.state['profile_version'], 'created_at': time.time(), **deepcopy(body),
            'contract': envelope(self.state, aid, role, body)}
        result = {'artifact_id': aid, 'status': 'completed', 'role': role,
            'summary': body.get('findings', body.get('strategy', '志愿方案'))[:1200],
            'missing': body.get('missing', [])}
        if role == 'admissions':
            result['candidate_count'] = len(body.get('candidate_sources', {}))
            if result['candidate_count']:
                result['next_action'] = '若用户请求志愿方案，将此 artifact_id 传给 planner。'
        return result

    def record_plan_review(self, validation, *, target_year, source_ids, attempt=None):
        plan_id, review_id = 'artifact_' + uuid4().hex, 'artifact_' + uuid4().hex
        review = review_plan(self.state, validation, plan_id, review_id, target_year=target_year,
                             source_ids=source_ids, attempt=attempt)
        self.artifact('reviewer', review, review_id)
        self.state.setdefault('reviews', []).append(review_id)
        return review_id, review

    def current_artifact(self, aid):
        item = self.state['artifacts'].get(aid)
        if not item or item['profile_version'] != self.state['profile_version']:
            raise ValueError('产物不存在或画像版本已过期')
        self.check_sources(item.get('source_ids', []))
        # A report/plan must not silently change when the same candidate gets new data.
        for cid, sid in item.get('candidate_sources', {}).items():
            candidate = self.state['candidates'].get(cid)
            if not candidate or candidate['source_id'] != sid:
                raise ValueError('产物引用的候选数据已变化，请重新调查')
        for cid, version in item.get('policy_versions', {}).items():
            detail = self.qualified_detail(self.state['candidates'][cid], effective_profile(self.state), item.get('target_year'))
            if detail['qualification'].get('data_version') != version:
                raise ValueError('目标年度资格规则已变化，请重新审核方案')
        return item

    def check_sources(self, ids, *, read=False):
        for sid in ids:
            if sid not in self.state['sources']:
                raise ValueError('引用了不存在的来源')
            if self.state['profile_version'] not in self.state['source_versions'].get(sid, []):
                raise ValueError('来源属于旧画像版本，请重新查询')
            source = self.state['sources'][sid]
            if source.get('kind') == 'database':
                candidate = self.state['candidates'].get(str(source['candidate_id']))
                if not candidate or candidate['source_id'] != sid:
                    raise ValueError('候选数据已变化，旧来源不能用于新产物')
        if read and not set(ids).issubset(self.read_source_ids):
            raise ValueError('先读取所引用的来源或研究产物')

    def store_sources(self, sources):
        staged = {}
        for source in sources:
            sid = source.get('source_id')
            if not isinstance(sid, str) or not sid:
                raise ValueError('来源缺少编号')
            existing = staged.get(sid, self.state['sources'].get(sid))
            if existing is not None and existing != source:
                raise ValueError('来源编号冲突，不能覆盖已保存证据')
            staged[sid] = deepcopy(source)
        for sid, source in staged.items():
            self.state['sources'][sid] = source
            versions = self.state['source_versions'].setdefault(sid, [])
            if self.state['profile_version'] not in versions:
                versions.append(self.state['profile_version'])
        self.read_source_ids.update(staged)

    def store_candidates(self, candidates):
        if len({candidate['candidate_id'] for candidate in candidates}) != len(candidates):
            raise ValueError('查询返回重复候选')
        self.store_sources([{'kind': 'database', **candidate} for candidate in candidates])
        for candidate in candidates:
            self.state['candidates'][str(candidate['candidate_id'])] = deepcopy(candidate)

    def can_precheck_major_subjects(self):
        if self.history_candidate_id or self.confirmed_candidate_sources() or self.has_pending_subtasks():
            return False
        return supports_subject_precheck(effective_profile(self.state).get('basic_info', {}))

    def confirmed_candidate_sources(self):
        if self.execution.get('planner_candidate_sources'):
            return self.execution['planner_candidate_sources']
        return next((item['candidate_sources'] for item in self.execution.get('plan_confirmations', {}).values()
                     if item.get('candidate_sources')), {})

    async def resolve_plan_candidates(self, ids, names):
        basic = effective_profile(self.state)['basic_info']
        if ids:
            candidates = self.known_candidates(ids)
            if any(c.get('province') != basic['province'] or c.get('subject_type') != basic['subject_type']
                   for c in candidates):
                raise ValueError('所选候选的招生省份或科类与当前考生条件不一致')
            return candidates

        pairs = [(item['school'].strip(), item['major'].strip()) for item in names]
        result = await asyncio.to_thread(self.query, province=basic['province'], subject_type=basic['subject_type'],
                                         candidate_pairs=list(dict.fromkeys(pairs)), limit=50)
        if not result.get('ok'):
            raise ValueError('暂时无法查询指定候选，请稍后重试')
        if result.get('next_offset') is not None:
            raise ValueError('指定院校专业匹配了多条历史记录，请先从历年录取中选择具体候选')
        candidates = []
        for (school, major), item in zip(pairs, names):
            enrollment = item['enrollment_type'].strip()
            matches = [c for c in result['candidates'] if c['university_name'] == school and c['major_name'] == major
                       and (not enrollment or c['enrollment_type'] == enrollment)]
            if not matches:
                raise ValueError(f'没有找到 {school} · {major} 的历史录取候选，请核对完整名称和招生类型')
            if len(matches) != 1:
                raise ValueError(f'{school} · {major} 对应多条记录，请指定招生类型或从历史录取中选择候选')
            candidates.append(matches[0])
        self.store_candidates(candidates)
        return candidates

    def history_scope(self, args):
        if self.authorized or self.history_candidate_id or self.has_pending_subtasks():
            raise ValueError('当前任务已进入研究或制表流程，请继续完成当前任务')
        basic = normalize_gaokao_profile(self.state.get('profile', {})).get('basic_info', {})
        province = args['province'].strip() or basic.get('province')
        if not province:
            raise ValueError('请先询问要查哪个招生省份')
        if province == '广东省':
            province = '广东'
        subject_type = args['subject_type'].strip()
        if not subject_type and basic.get('province') == province:
            subject_type = basic.get('subject_type') or ''
        return province, subject_type

    async def lookup_admission_history(self, args):
        province, subject_type = self.history_scope(args)
        filters = {**args, 'province': province, 'subject_type': subject_type,
                   'major_names': list(dict.fromkeys(name.strip() for name in args['major_names'])),
                   'school': args['school'].strip(),
                   'city': args['city'].strip(), 'enrollment_type': args['enrollment_type'].strip()}
        scope = ' · '.join(value for value in (province, subject_type, filters['school'], filters['city'],
                                               filters['enrollment_type']) if value)
        years = args['years']
        if years:
            scope += ' · ' + '、'.join(str(year) for year in sorted(years)) + ' 年'
        prefix = f'**{scope}**。'
        major_names = filters['major_names']
        if major_names:
            names_in_scope = set(history_major_names(await asyncio.to_thread(self.major_catalog), province, subject_type))
            unavailable = [name for name in major_names if name not in names_in_scope]
            major_names = [name for name in major_names if name in names_in_scope]
            if unavailable:
                prefix += '当前范围内未收录：' + '、'.join(unavailable) + '。'
            if not major_names:
                self.state['last_history_query'] = {**filters, 'next_offset': None,
                                                    'profile_version': self.state['profile_version']}
                return {'ok': True, 'text': prefix, 'major_names': []}
            prefix += '本次查询专业：' + '、'.join(major_names) + '。'

        query = {**filters, 'major_names': major_names, 'limit': HISTORY_PAGE_SIZE}
        result = await asyncio.to_thread(self.query, **query)
        if not result.get('ok'):
            return result

        candidates = result['candidates']
        self.store_candidates(candidates)
        next_offset = result.get('next_offset')
        self.state['last_history_query'] = {**filters, 'next_offset': next_offset,
                                            'profile_version': self.state['profile_version']}
        covered_years = result.get('covered_years', [])
        coverage = ('当前省份和科类的数据覆盖年份为 ' + '、'.join(map(str, covered_years)) + '。'
                    if covered_years else '当前省份和科类暂无可查的历史记录。')
        if not candidates:
            reason = '该页已无记录。' if result.get('total') else '当前筛选条件没有匹配记录。'
            return {'ok': True, 'text': prefix + reason + coverage, 'major_names': major_names}

        total = result.get('total', len(candidates))
        start, end = args['offset'] + 1, args['offset'] + len(candidates)
        summary = f'{prefix}共匹配 {total} 条院校专业候选，显示第 {start} 至 {end} 条。{coverage}'
        if next_offset is not None:
            summary += '可回复「查下一页」查看更多。'
        report = self.artifact('admissions', {
            'findings': history_table(candidates, set(years)) + '\n\n历史录取数据仅供参考，目标年度报考资格需另行核实。',
            'source_ids': [candidate['source_id'] for candidate in candidates],
            'candidate_sources': {str(candidate['candidate_id']): candidate['source_id'] for candidate in candidates},
        })
        return {'ok': True, 'text': summary, 'artifact_id': report['artifact_id'], 'major_names': major_names}

    async def analyze_admission_history(self, args):
        province, subject_type = self.history_scope(args)
        school, major = args['school'].strip(), args['major'].strip()
        target_year = args['target_year']
        result = await asyncio.to_thread(self.query, province=province, subject_type=subject_type,
            enrollment_type=args['enrollment_type'].strip(), candidate_pairs=[(school, major)], limit=HISTORY_PAGE_SIZE)
        if not result.get('ok'):
            return result

        context = ' · '.join(filter(None, (province, subject_type, school, major)))
        candidates = result['candidates']
        if not candidates:
            return {'ok': True, 'text': f'{context}。未找到精确匹配的历史录取记录。'}
        if result.get('next_offset') is not None:
            return {'ok': True, 'text': f'{context}。存在多种科类或招生类型，请指定要分析的范围。'}

        self.store_candidates(candidates)
        profile = effective_profile(self.state)
        analyses = []
        lines = [f'{context}。目标填报年为 {target_year} 年。', '',
            '| 科类 | 招生类型 | 目标年前最近三个记录年份的最低位次 | 中位数 |', '| --- | --- | --- | --- |']
        for candidate in candidates:
            risk = self.candidate_risk(candidate, profile, target_year)
            ranks = {row['year']: row['historical_min_rank'] for row in risk['annual_comparisons']}
            analyses.append({**{key: risk[key] for key in ('candidate_id', 'source_id', 'target_year', 'years',
                'valid_rank_years', 'reference_rank')},
                'minimum_ranks': [{'year': year, 'min_rank': rank} for year, rank in ranks.items()]})
            facts = '、'.join(f'{year} 年 ' + (f'{ranks[year]:,} 位' if year in ranks else '位次暂无')
                             for year in risk['years']) or '目标年前暂无记录'
            median = risk['reference_rank']
            median_text = f'{median:,.1f}'.removesuffix('.0') + ' 位' if median is not None else '暂无有效位次'
            if 0 < len(ranks) < 3:
                median_text += f'（按 {len(ranks)} 个有效位次计算）'
            cells = (candidate['subject_type'], candidate['enrollment_type'], facts, median_text)
            lines.append('| ' + ' | '.join(' '.join(cell.split()).replace('|', '｜') for cell in cells) + ' |')

        report = self.artifact('admissions', {
            'findings': '\n'.join([*lines, '', '历史录取位次仅供参考。']),
            'source_ids': [candidate['source_id'] for candidate in candidates],
            'candidate_sources': {str(candidate['candidate_id']): candidate['source_id'] for candidate in candidates},
            'rank_analyses': analyses,
        })
        if len(candidates) == 1:
            summary = (f'最低录取位次中位数为 {median_text}。' if analyses[0]['valid_rank_years']
                       else '没有有效的最低录取位次可用于计算中位数。')
        else:
            summary = '中位数按科类和招生类型分别计算，详见下表。'
        return {'ok': True, 'text': f'**{context}**。以 {target_year} 年为目标填报年，{summary}',
                'artifact_id': report['artifact_id']}

    def known_candidates(self, ids):
        result = []
        for cid in ids:
            candidate = self.state['candidates'].get(str(cid))
            if not candidate:
                raise ValueError('候选未在本会话查询，请委派招生研究后读取')
            self.check_sources([candidate['source_id']])
            result.append(candidate)
        return result

    def qualified_detail(self, candidate, profile, target_year=None):
        detail = candidate_detail(candidate, profile, target_year)
        year = target_year or profile.get('basic_info', {}).get('target_year')
        try:
            policies = self.policies(candidate, year) if year else []
            qualification = assess(candidate, profile, year, policies)
        except Exception:
            qualification = {'status': 'unknown', 'missing': ['资格规则服务暂不可用'],
                             'differences': [], 'sources': [], 'policy_ids': []}
        detail['qualification'] = qualification
        detail['eligibility'] = qualification['status']
        detail['differences'].extend(qualification.get('differences', []))
        detail['unverified'] = list(dict.fromkeys(qualification['missing'] + ['专业组与正式填报规则']))
        if qualification['status'] == 'unknown':
            detail['unverified'] = list(dict.fromkeys(detail['unverified'] + ['学费与预算']))
        return detail

    def candidate_summary(self, candidate, target_year=None):
        profile = effective_profile(self.state)
        risk = self.candidate_risk(candidate, profile, target_year)
        fields = ('candidate_id', 'source_id', 'university_name', 'major_name', 'city',
                  'subject_type', 'enrollment_type', 'province', 'is_sino_foreign')
        return {**{key: candidate.get(key) for key in fields},
                'reference_rank': risk['reference_rank'], 'rank_margin': risk['rank_margin'],
                'admission_history': [{k: row.get(k) for k in ('year', 'min_rank', 'min_score')}
                                      for row in candidate.get('admission_history', [])]}

    def candidate_risk(self, candidate, profile, target_year):
        year = target_year or profile.get('basic_info', {}).get('target_year')
        key = (candidate['source_id'], self.state['profile_version'], year)
        if key not in self.risk_cache:
            self.risk_cache[key] = historical_risk(candidate, profile, year)
        return self.risk_cache[key]

    def shortlist_report_candidates(self, candidate_sources):
        profile = effective_profile(self.state)
        confirmed = (self.parent or self).confirmed_candidate_sources()
        selected = {cid for cid, sid in candidate_sources.items() if confirmed.get(cid) == sid}
        ranked = []
        for cid in candidate_sources.keys() - selected:
            candidate = self.state['candidates'][cid]
            risk = self.candidate_risk(candidate, profile, None)
            ratio = risk['reference_to_user_ratio']
            if ratio is None:
                tier, distance = 'unknown', float('inf')
            elif ratio < RATIO_CHONG_MAX:
                tier, distance = 'reach', abs(risk['rank_margin'])
            elif ratio <= RATIO_WEN_MAX:
                tier, distance = 'match', abs(risk['rank_margin'])
            else:
                tier, distance = 'safety', abs(risk['rank_margin'])
            blocked = bool(constraint_differences(candidate, profile))
            ranked.append((blocked, distance, int(cid), candidate['major_name'], tier))

        # Rotate through the majors and available rank tiers before taking the next closest
        # candidate from any one group.
        groups = defaultdict(deque)
        for blocked, _, cid, major, tier in sorted(ranked):
            groups[blocked, major, tier].append(str(cid))
        for blocked in (False, True):
            pending = deque(group for (excluded, _, _), group in groups.items() if blocked == excluded)
            while pending and len(selected) < MAX_PLAN_REPORT_CANDIDATES:
                group = pending.popleft()
                selected.add(group.popleft())
                if group:
                    pending.append(group)
        return {cid: sid for cid, sid in candidate_sources.items() if cid in selected}

    def validate_plan(self, args):
        errors, rows, excluded, seen = [], [], [], set()
        scope = self.confirmed_candidate_sources()
        handoff_scope = self.execution.get('plan_handoff_candidate_sources', {})
        try:
            if not self.authorized:
                raise ValueError('生成/更新表格未授权')
            if self.full_plan_requested() and not self.execution.get('portfolio_metadata'):
                raise ValueError('整表需要从已确认的完整范围生成')
            reports = [self.current_artifact(aid) for aid in self.read_ids]
            if not any(a['role'] == 'admissions' for a in reports):
                raise ValueError('先读取当前版本的招生研究产物')
            if not args['rows']:
                raise ValueError('没有可提交的候选行')
            if scope and {str(row['candidate_id']) for row in args['rows']} != set(scope):
                raise ValueError('候选范围必须与本次确认一致，请完整提交已确认的候选')
            if not self.execution.get('portfolio_brief') and re.search(
                    r'[冲稳保](?:档|层)|冲稳保|冲[/／]稳|[=＝][冲稳保]', args['strategy']):
                raise ValueError('分层规则请用 tier_rules 填写，strategy 只写排序依据')
            base_id = args.get('base_plan_id')
            if base_id:
                base = self.current_artifact(base_id)
                if base_id not in self.state['plans'] or base_id not in self.read_ids or 'rows' not in base:
                    raise ValueError('修订前必须读取本会话已有方案')
                if base_id != self.state['plans'][-1]:
                    raise ValueError('只能基于最新方案修订，避免覆盖后续版本')
            elif self.state['plans']:
                try:
                    self.current_artifact(self.state['plans'][-1])
                except ValueError:
                    pass  # Invalidated data/profile requires a fresh plan, not stale evidence.
                else:
                    raise ValueError('已有方案，请通过 base_plan_id 明确引用最新版本')
        except ValueError as exc:
            errors.append({'field': 'plan', 'message': str(exc)})
        profile = effective_profile(self.state)
        for index, item in enumerate(args['rows']):
            try:
                if handoff_scope and str(item['candidate_id']) not in handoff_scope:
                    raise ValueError('候选不在本轮交接的招生报告中')
                candidate = self.known_candidates([item['candidate_id']])[0]
                if scope and scope.get(str(item['candidate_id'])) != candidate['source_id']:
                    raise ValueError('候选或来源已变化，请按当前证据重新确认')
                if handoff_scope and handoff_scope.get(str(item['candidate_id'])) != candidate['source_id']:
                    raise ValueError('候选不在本轮交接的招生报告中')
                if not any(self.state['sources'].get(sid, {}).get('kind') == 'database'
                           for sid in item['source_ids']):
                    item['source_ids'] = list(dict.fromkeys([candidate['source_id'], *item['source_ids']]))
                self.check_sources(item['source_ids'], read=True)
                if re.match(r'^\s*[【\[(（]?[冲稳保](?:[档层刺妥底]|\s*[|｜/／:：(（】\]])', item['reason']):
                    raise ValueError('理由只写具体依据，冲稳保标签由 tier_rules 计算')
                if candidate['source_id'] not in item['source_ids']:
                    raise ValueError('候选必须引用当前查询的历史记录')
                for sid in item['source_ids']:
                    source = self.state['sources'][sid]
                    if source.get('kind') == 'database' and source['candidate_id'] != candidate['candidate_id']:
                        raise ValueError('不能把其他候选的历史记录作为本行证据')
                key = tuple(candidate.get(k) for k in ('university_id', 'major_name', 'enrollment_type', 'subject_type'))
                if key in seen:
                    raise ValueError('不能重复选择同一院校专业科类的不同年份记录')
                seen.add(key)
                row = {**self.qualified_detail(candidate, profile, args.get('target_year')), **item}
                rules = args.get('tier_rules')
                if rules:
                    margin = row['historical_risk']['rank_margin']
                    row['historical_tier'] = ('历史依据不足' if margin is None else
                        '冲' if margin < rules['steady_from'] else '稳' if margin < rules['safe_from'] else '保')
                if row['differences']:
                    row['reason'] = '；'.join(row['differences'])
                    excluded.append(row)
                else:
                    rows.append(row)
            except ValueError as exc:
                errors.append({'field': f'rows[{index}]', 'candidate_id': item['candidate_id'], 'message': str(exc)})
        return {'ok': True, 'valid': not errors, 'errors': errors, 'rows': rows, 'excluded': excluded,
            'test_only': True, 'ready_for_submission': False,
            'missing': ['全部候选仍需核实目标年度资格，不可直接正式填报'] +
                (['所有提交候选均与硬约束不符，当前没有可排序候选'] if not rows else [])}

    async def execute(self, role, name, raw):
        # Finish a tool call saved by the previous version of the coordinator.
        if role == 'coordinator' and name == 'explain_computing_subjects' and raw == {}:
            name, raw = 'precheck_major_subjects', {'majors': ['计算机']}
        if name not in PERMISSIONS.get(role, set()):
            raise ValueError('该角色无权调用此工具')
        portfolio = self.execution.get('portfolio_brief') if role == 'planner' else None
        if portfolio:
            if name != 'submit_plan' or not self.authorized or self.execution.get('saved_plan_id'):
                raise ValueError('本轮整表只能提交已授权的有序方案，审核通过后不能再次提交。')
            raw = self.planner_submission(raw)
        if name == 'update_profile' and isinstance(raw, dict) and isinstance(raw.get('selected_subjects'), str):
            try:
                subjects = json.loads(raw['selected_subjects'])
            except ValueError:
                raise ValueError('selected_subjects 请提供科目数组，例如 ["物理", "化学", "生物"]') from None
            raw = {**raw, 'selected_subjects': subjects}
        plan_admissions_report = role == 'admissions' and name == 'submit_report' and self.authorized
        schema = PlanAdmissionsReport if plan_admissions_report else SCHEMAS[name]
        args = schema.model_validate(raw).model_dump()
        if name in PLAN_TOOLS:
            return await self.plan_operation(name, args)
        if name == 'precheck_major_subjects':
            if not self.can_precheck_major_subjects():
                raise ValueError('当前画像或制表范围不适用该选科预检')
            basic = effective_profile(self.state)['basic_info']
            self.execution['prechecked_majors'] = [major.strip() for major in args['majors']]
            return subject_requirements_preview(basic, self.execution['prechecked_majors'])
        if name == 'research_program':
            return await self.schedule_program_research(args)
        if name == 'lookup_admission_history':
            return await self.lookup_admission_history(args)
        if name == 'analyze_admission_history':
            return await self.analyze_admission_history(args)
        if name == 'wait_tasks':
            return await self.wait_tasks(args['subtask_ids'], args['mode'])
        if name in {'update_profile', 'propose_memory'} and self.has_pending_subtasks():
            raise ValueError('并行研究正在使用当前考生条件。请在研究结束后更新画像或记忆')
        if name == 'update_profile':
            if not self.state.get('uses_account_profile', True):
                raise ValueError('本对话使用导入画像，请在账号画像对话中更新')
            if self.authorized:
                raise ValueError('本轮志愿方案操作已经获得授权，请另发一条消息修改条件')
            quote = args.pop('quote').strip()
            if not quote or quote not in self.user_text:
                raise ValueError('画像更新必须引用本轮用户原话')
            changes = {key: value for key, value in args.items() if value is not None}
            original = self.state.get('profile', {})
            basic = original.get('basic_info', {})
            profile = normalize_gaokao_profile({**original, 'basic_info': {**basic, **changes}},
                                               explicit_subject_type='subject_type' in changes)
            updated = profile['basic_info']
            subject = {'物理类': '物理', '历史类': '历史'}.get(updated.get('subject_type'))
            subjects = updated.get('selected_subjects') or []
            if subject and subjects and (subject not in subjects or {'物理', '历史'}.issubset(subjects)):
                raise ValueError('科类与已保存的选科冲突，请核实后同时更新')
            if updated != basic:
                self.state['profile'] = profile
                self.state['profile_version'] += 1
                self.execution['account_profile_updated'] = True
            return {'ok': True, 'changed': updated != basic, 'basic_info': updated,
                    'profile_version': self.state['profile_version']}
        if name == 'get_profile':
            profile = effective_profile(self.state)
            return {'ok': True, 'profile': profile, 'memories': deepcopy(self.state['memories']),
                'profile_version': self.state['profile_version'], 'plan_authorized': self.authorized,
                'missing': missing_plan_fields(self.state), 'unverified': ['具体选科资格', '当年计划与章程', '学费预算']}
        if name == 'list_artifacts':
            items = []
            for item in reversed(list(self.state['artifacts'].values())):
                if args['role'] and item['role'] != args['role']:
                    continue
                try:
                    self.current_artifact(item['artifact_id'])
                except ValueError:
                    continue
                items.append({k: item.get(k) for k in ('artifact_id', 'role', 'profile_version', 'missing')})
            page = items[args['offset']:args['offset'] + args['limit']]
            next_offset = args['offset'] + len(page)
            return {'ok': True, 'artifacts': page, 'total': len(items),
                'next_offset': next_offset if next_offset < len(items) else None}
        if name == 'read_artifact':
            item = self.current_artifact(args['artifact_id'])
            self.read_ids.add(args['artifact_id'])
            # Full candidate facts are returned, so the planner never has to guess IDs from prose.
            candidates = [self.candidate_summary(self.state['candidates'][cid]) for cid in item.get('candidate_sources', {})]
            self.read_source_ids.update(c['source_id'] for c in candidates)
            return {**{k: deepcopy(v) for k, v in item.items() if k != 'contract'}, 'candidates': candidates,
                'source_index': [{k: self.state['sources'][sid].get(k)
                    for k in ('source_id', 'kind', 'title', 'url', 'verification', 'coverage')}
                    for sid in item.get('source_ids', [])]}
        if name == 'read_sources':
            self.check_sources(args['source_ids'])
            self.read_source_ids.update(args['source_ids'])
            return {'ok': True, 'sources': [deepcopy(self.state['sources'][sid]) for sid in args['source_ids']]}
        if name in {'get_candidate_details', 'analyze_historical_risk', 'compare_candidates'}:
            candidates = self.known_candidates(args['candidate_ids'])
            self.read_source_ids.update(c['source_id'] for c in candidates)
            profile = effective_profile(self.state)
            if name == 'analyze_historical_risk':
                return {'ok': True, 'analyses': [deepcopy(self.candidate_risk(c, profile, args['target_year'])) for c in candidates]}
            return {'ok': True, 'candidates': [self.qualified_detail(c, profile, args.get('target_year')) for c in candidates],
                'ordering': 'input_order', 'warning': '比较不代表推荐顺序或当年报考资格'}
        if name == 'request_confirmation':
            if self.authorized:
                raise ValueError('本轮已有志愿方案授权。请按已确认范围执行，新增范围需另起一轮。')
            require_plan_profile(self.state)
            text = re.sub(r'志愿(?:研究|测试)?草案|(?:研究|测试)草案|志愿表', '志愿方案', args['text'])
            confirmation = {'kind': 'plan', 'user_request': self.user_text,
                            'profile_version': self.state['profile_version']}
            if not self.history_candidate_id and (args['candidate_ids'] or args['candidate_names']):
                candidates = await self.resolve_plan_candidates(args['candidate_ids'], args['candidate_names'])
                confirmation['candidate_sources'] = {str(c['candidate_id']): c['source_id'] for c in candidates}
                confirmation['needs_research'] = args['needs_research']
                labels = '\n'.join(f"- {c['university_name']} · {c['major_name']} · {c['enrollment_type']}"
                                   for c in candidates)
                text = f'是否仅用以下 {len(candidates)} 个候选生成志愿方案？\n\n{labels}'
                if args['needs_research']:
                    text += '\n\n确认后先完成你要求的补充调查。'
            elif not self.history_candidate_id and effective_profile(self.state)['basic_info']['province'] == '广东':
                scope = plan_scope(args, self.execution.get('prechecked_majors'))
                confirmation['selection_scope'] = scope
                confirmation['base_plan_id'] = self.state['plans'][-1] if self.state['plans'] else None
                confirmation['needs_research'] = args['needs_research']
                description = text + '\n确认后先补充调查。\n' if args['needs_research'] else ''
                text = description + full_plan_text(scope)
            cid = 'confirm_' + uuid4().hex
            self.state['pending'][cid] = {**confirmation, 'text': text}
            if self.history_candidate_id:
                self.state['pending'][cid]['history_candidate_id'] = self.history_candidate_id
                if self.history_plan:
                    self.state['pending'][cid]['history_plan'] = True
            self.reply = {'status': 'waiting', 'text': text, 'confirmation_id': cid}
            return self.reply
        if name == 'propose_memory':
            if args['quote'] not in self.user_text:
                raise ValueError('记忆必须引用本轮用户原话')
            hard = args['field'] in {'excluded_city', 'annual_budget_max'}
            if hard != (args['kind'] == 'hard'):
                raise ValueError('硬约束字段不能通过软偏好写入')
            if args['field'] == 'annual_budget_max' and (
                    not args['value'].isascii() or not args['value'].isdigit()):
                raise ValueError('预算需要非负整数金额')
            for entry in [*self.state['memories'], *self.state['pending'].values()]:
                if not entry.get('confirmed') and entry.get('profile_version') != self.state['profile_version']:
                    continue
                if all(entry.get(key) == args[key] for key in ('kind', 'field', 'value')):
                    return {'recorded': bool(entry.get('confirmed')), 'pending_confirmation': not entry.get('confirmed'),
                            'memory': deepcopy(entry), 'unchanged': True}
            mid = 'memory_' + uuid4().hex
            entry = {'id': mid, **args, 'confirmed': not hard, 'profile_version': self.state['profile_version']}
            if hard:
                self.state['pending'][mid] = entry
            else:
                self.state['memories'].append(entry)
                self.state['profile_version'] += 1
                self.authorized = False
            return {'recorded': not hard, 'pending_confirmation': hard, 'memory': deepcopy(entry),
                    'profile_version': self.state['profile_version'], 'plan_authorized': self.authorized}
        if name == 'delegate_task':
            if any(item['delegation']['agent'] == args['agent'] and 'result' not in item
                   for item in self.execution.get('parallel_tasks', {}).values()):
                raise ValueError('该角色已有并行任务，请先等待其结果')
            if args['agent'] == 'planner' and self.full_plan_requested() and (
                    not self.execution.get('portfolio_brief') or args['background']
                    or args['artifact_ids'] != [self.execution['portfolio_metadata']['pool_report_id']]):
                raise ValueError('整表会在候选池就绪后自动交给规划 Agent，请先完成招生调查。')
            if args['agent'] == 'planner' and not self.authorized:
                raise ValueError('生成/更新志愿方案尚未经用户确认')
            artifacts = [self.current_artifact(aid) for aid in args['artifact_ids']]
            if args['agent'] == 'planner' and not any(
                    item['role'] == 'admissions' and item.get('candidate_sources') for item in artifacts):
                raise ValueError('先委派 admissions 查询历史录取，再把包含候选的招生报告编号放入 artifact_ids')
            if args.get('review_id'):
                review = self.current_artifact(args['review_id'])
                if review['role'] != 'reviewer':
                    raise ValueError('修正委派必须引用审核报告')
                repairs = [r for r in review.get('repair_tasks', []) if r['agent'] == args['agent']]
                if not repairs:
                    raise ValueError('审核未要求该角色修正')
                key = digest([review['review_contract']['data_version'], self.state['profile_version'], repairs])
                attempts = self.state.setdefault('repair_attempts', {})
                if attempts.get(key, 0) >= 2:
                    raise ValueError('该问题已补查两轮，请说明未解决项并等待新的资料')
                attempts[key] = attempts.get(key, 0) + 1
                args['repair_tasks'] = repairs
            subtask_id = 'subtask_' + uuid4().hex
            subtask = Subtask(task_id=self.state.get('session_id', 'standalone'),
                profile_version=self.state['profile_version'], data_version=digest(args['artifact_ids']),
                subtask_id=subtask_id, agent=args['agent'], goal=args['goal'],
                input_artifact_ids=args['artifact_ids'], status='running')
            self.state.setdefault('subtasks', {})[subtask_id] = subtask.model_dump()
            args['subtask_id'] = subtask_id
            return args
        repairs = (self.delegation or {}).get('repair_tasks', []) if role == 'admissions' else []
        policy_only = bool(repairs) and all(r.get('kind') == 'target_year_policy' for r in repairs)
        if name == 'query_candidates' and policy_only:
            raise ValueError('本次补查针对目标年资格，候选已给出，请查对应年度的官方资料')
        if name == 'search_sources':
            if policy_only and (year := repairs[0].get('target_year')):
                supplied = set(re.findall(r'(?<![0-9])20[0-9]{2}(?![0-9])', args['query']))
                if supplied - {str(year)}:
                    raise ValueError(f'本次核实目标年度为{year}，请使用对应年度的官方资料')
                if not supplied:
                    args['query'] = f"{year}年 " + args['query']
            query = public_query(args['query'])
            if not self.consume_search():
                return {'ok': False, 'error': 'search_budget_exhausted', 'sources': [],
                        'next_step': '使用已取得的资料完成答复或提交报告，列明尚未核实的内容。'}
            result = await self.search(query)
            if result.get('ok'):
                self.store_sources(result.get('sources', []))
            return result
        if name == 'query_candidates':
            basic = effective_profile(self.state).get('basic_info', {})
            if basic.get('province'):
                args = {**args, 'province': basic['province']}
            if basic.get('subject_type'):
                args = {**args, 'subject_type': basic['subject_type']}
            program = (self.delegation or {}).get('program')
            if program:
                args.update(candidate_pairs=[(program['school'], program['major'])],
                            province=program['province'], subject_type=program['subject_type'])
            anchor = self.history_candidate_id and not self.execution.get('history_candidate_queried')
            if (self.authorized and args['major'] and not args['school'] and args['offset'] == 0
                    and not program and not self.history_candidate_id
                    and not (self.parent or self).confirmed_candidate_sources()):
                args['limit'] = min(args['limit'], PLAN_MAJOR_FIRST_PAGE_SIZE)
            if args.pop('near_profile_rank') and basic.get('province_rank') and not anchor:
                args.update(near_rank=basic['province_rank'], target_year=basic.get('target_year'))
            cache_key = digest([self.state['profile_version'], args])
            cached = self.query_cache.get(cache_key) if self.durable_mode and not anchor else None
            if cached and all(self.state['candidates'].get(str(c['candidate_id']), {}).get('source_id') == c['source_id']
                              for c in cached['candidates']):
                self.read_source_ids.update(c['source_id'] for c in cached['candidates'])
                return {**deepcopy(cached), 'reused': True}
            if anchor:
                result = await asyncio.to_thread(self.query, history_candidate_id=self.history_candidate_id,
                    province=basic.get('province'), subject_type=basic.get('subject_type', ''), limit=1)
            else:
                result = await asyncio.to_thread(self.query, **args)
            if result.get('ok'):
                if not anchor:
                    result['filters'] = {key: args[key] for key in
                        ('school', 'major', 'city', 'subject_type', 'enrollment_type', 'years') if args[key]}
                candidates = result['candidates']
                self.store_candidates(candidates)
                if anchor and candidates:
                    selected = candidates[0]
                    self.execution['history_candidate_queried'] = True
                    result['selected_candidate'] = selected['candidate_id']
                    result['history_report'] = self.artifact(role, {
                        'findings': f"已查到所选候选 {selected['university_name']} · {selected['major_name']} 的历史录取记录。",
                        'source_ids': [selected['source_id']],
                        'candidate_sources': {str(selected['candidate_id']): selected['source_id']},
                        'missing': ['目标年度的招生计划、专业组、选科和费用待核实'],
                    })
                if result.get('total') == 0 and result.get('covered_years'):
                    result['next_step'] = ('所选筛选项没有匹配记录。保留学校和考生科类，试用专业简称；'
                                           '如果目标年份尚无历史数据，移除 years 后查询实际覆盖年份。')
                result['candidates'] = [self.candidate_summary(c) for c in candidates]
                if self.durable_mode and not anchor:
                    self.query_cache[cache_key] = deepcopy(result)
            return result
        if name == 'submit_report':
            ids = args.pop('candidate_ids')
            if ids and role != 'admissions':
                raise ValueError('仅招生报告支持候选编号')
            args['source_ids'] = list(dict.fromkeys([*args['source_ids'],
                *(c['source_id'] for c in self.known_candidates(ids))]))
            self.check_sources(args['source_ids'], read=True)
            if not args['source_ids'] and not args['missing']:
                raise ValueError('无来源的报告必须说明资料缺失')
            candidate_sources = {str(self.state['sources'][sid]['candidate_id']): sid
                for sid in args['source_ids'] if self.state['sources'][sid].get('kind') == 'database'}
            original_count = len(candidate_sources)
            if plan_admissions_report and original_count > MAX_PLAN_REPORT_CANDIDATES:
                candidate_sources = self.shortlist_report_candidates(candidate_sources)
                retained_sources = set(candidate_sources.values())
                args['source_ids'] = [sid for sid in args['source_ids'] if
                    sid in retained_sources or self.state['sources'][sid].get('kind') != 'database']
            if any(self.state['sources'][sid].get('verification') == 'unverified' for sid in args['source_ids']):
                args['missing'] = list(dict.fromkeys([*args['missing'], '网页摘要的适用年度与正式原文待核实']))
            report = self.artifact(role, {**args, 'candidate_sources': candidate_sources})
            if len(candidate_sources) < original_count:
                report['candidate_count_before_screening'] = original_count
            return report
        if name == 'stage_plan_rows':
            if not self.authorized:
                raise ValueError('生成/更新表格未授权')
            staged = {r['candidate_id']: r for r in self.execution.get('staged_rows', [])}
            scope = self.confirmed_candidate_sources()
            for row in args['rows']:
                candidate = self.known_candidates([row['candidate_id']])[0]
                if scope and scope.get(str(row['candidate_id'])) != candidate['source_id']:
                    raise ValueError('该候选不在本次确认范围内')
                self.check_sources([candidate['source_id'], *row['source_ids']], read=True)
                staged[row['candidate_id']] = row
            if len(staged) > MAX_CHOICES:
                raise ValueError(f'最多暂存{MAX_CHOICES}行')
            self.execution['staged_rows'] = list(staged.values())
            return {'ok': True, 'staged_count': len(staged)}
        if name in {'submit_plan', 'validate_plan'}:
            if not args['rows'] and not portfolio:
                args['rows'] = deepcopy(self.execution.get('staged_rows', []))
            basic = effective_profile(self.state).get('basic_info', {})
            if basic.get('target_year') and args.get('target_year') not in (None, basic['target_year']):
                raise ValueError('方案年度必须与已确认画像一致')
            args['target_year'] = args.get('target_year') or basic.get('target_year')
            validation = self.validate_plan(args)
            metadata = self.execution.get('portfolio_metadata', {})
            if metadata:
                for row in validation['rows']:
                    row['historical_risk'].update(reachable=reachable(row), extended=extended(row))
                stats = coverage(validation['rows'])
                if portfolio:
                    validation['errors'].extend(check_portfolio(validation['rows'], stats, portfolio['requirements'],
                                                               args['strategy']))
                    validation['errors'].extend(await self.check_portfolio_sources(validation['rows']))
                elif metadata.get('full_plan') and (stats['schools'] < GUANGDONG_MIN_SCHOOLS or not stats['reachable']):
                    validation['errors'].append({'field': 'rows', 'message': '学校覆盖不足或缺少相对可达志愿'})
                if validation['excluded']:
                    validation['errors'].append({'field': 'rows', 'message': '志愿条件有变化，请重新核对'})
                validation['valid'] = not validation['errors']
            if name == 'validate_plan':
                return validation
            if not self.authorized:
                return {'ok': False, 'error': '生成/更新志愿方案尚未经用户确认', 'validation': validation}
            source_ids = list(dict.fromkeys(sid for row in args['rows'] for sid in row['source_ids']))
            review_id, review = self.record_plan_review(validation, target_year=args['target_year'],
                                                        source_ids=source_ids, attempt=args)
            if portfolio:
                review_ids = self.execution.setdefault('portfolio_reviews', [])
                review_ids.append(review_id)
                self.execution.pop('portfolio_revision_id', None)
                if review['blocking']:
                    if stats['count'] == portfolio['requirements']['target']:
                        self.execution['portfolio_revision_id'] = review_id
                    return repair_feedback(review_id, review, validation['rows'], stats, portfolio)
                metadata['planning'] = {'provider': self.settings.provider, 'model': self.settings.model,
                    'pool_size': len(portfolio['candidates']), 'requirements': portfolio['requirements'],
                    'review_ids': list(review_ids), 'model_calls': self.execution.get('specialist_calls', 0),
                    'ordered_candidate_ids': [r['candidate_id'] for r in args['rows']]}
            if review['blocking']:
                if self.authorized and len({r['candidate_id'] for r in args['rows']}) == len(args['rows']):
                    self.execution['staged_rows'] = deepcopy(args['rows'])
                return {'ok': False, 'error': '方案审核未通过，请按修正任务处理后重试',
                    'validation': {'valid': False, 'errors': validation['errors']}, 'review_id': review_id, 'repair_tasks': review['repair_tasks']}
            plan_id = review['plan_id']
            payload = {**args, **{k: v for k, v in validation.items() if k not in ('ok', 'valid', 'errors')},
                'source_ids': source_ids,
                'candidate_sources': {str(row['candidate_id']): self.state['candidates'][str(row['candidate_id'])]['source_id']
                                      for row in args['rows']},
                'supersedes_plan_id': self.state['plans'][-1] if self.state['plans'] else None,
                'plan_version': len(self.state['plans']) + 1}
            if metadata:
                payload.update(metadata, coverage=stats)
            # Keep the score bound to this version, even after profile changes.
            if basic.get('gaokao_score') is not None:
                payload['gaokao_score'] = basic['gaokao_score']
            payload['review_id'] = review_id
            payload['policy_versions'] = {str(r['candidate_id']): r.get('qualification', {}).get('data_version')
                for r in validation['rows'] + validation['excluded']}
            result = self.artifact(role, payload, plan_id)
            result.update(review_id=review_id, review_verdict=review['verdict'], repair_tasks=review['repair_tasks'])
            self.state['plans'].append(result['artifact_id'])
            (self.parent or self).execution['saved_plan_id'] = plan_id
            self.execution.pop('staged_rows', None)
            return result
        raise ValueError('未知工具')
