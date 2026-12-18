"""Confirmed whole-table planning and edits against the session's immutable DB artifacts."""
import asyncio
from collections import Counter
from copy import deepcopy
from uuid import uuid4

from agents.research import history_major_names, plan_pool
from agents.schemas import PlanScope, PortfolioRevision, PortfolioSubmission
from contracts.plan_limits import GUANGDONG_MIN_SCHOOLS, MAX_CHOICES
from tools.planning import effective_profile, require_plan_profile
from tools.plan_selection import (displace_choices, edit_choices, extended, major_matches, rank_pool,
                                  reachable, scope_text, select_choices, tier_rules)
from tools.portfolio_planner import planner_brief, shortlist
from tools.risk import RATIO_BAO_PREFERRED_MAX, city_name


def matches(row, pos, filters):
    return (not filters.get('positions') or pos in filters['positions']) and (
        not filters.get('city') or city_name(row.get('city')) == city_name(filters['city'])) and (
        not filters.get('school') or row['university_name'] == filters['school'].strip()) and (
        not filters.get('major') or major_matches(row['major_name'], filters['major']))


def label(row):
    return f"{row['university_name']} · {row['major_name']}"


def proposal(row):
    return {key: deepcopy(row[key]) for key in ('candidate_id', 'reason', 'tradeoffs', 'source_ids')}


def major_reductions(rows, keep, additions):
    """Report net losses, so a city change cannot obscure an earlier major preference."""
    before = Counter(row['major_name'] for row in rows)
    after = Counter(row['major_name'] for row in keep)
    after.update(item.candidate['major_name'] for item in additions)
    return '、'.join(f'{major}（{before[major]} → {after[major]} 项）'
                    for major, _ in (before - after).most_common())


def plan_scope(args, prechecked):
    scope = {key: [v.strip() for v in args[key]] for key in PlanScope.model_fields if args[key]}
    if not scope.get('majors') and not scope.get('preferred_majors') and prechecked:
        scope['majors'] = prechecked
    return scope


def full_plan_text(scope):
    criteria = scope_text(scope) or '不限专业和城市，沿用画像条件'
    return (f'按广东模拟规则生成志愿方案，{criteria}。\n'
            f'从普通类历史记录中选取至少 {GUANGDONG_MIN_SCHOOLS} 所学校，尽量填满 {MAX_CHOICES} 个志愿。'
            '优先选择位次相近、有往年录取依据的院校专业，再结合你的偏好排序。'
            '通过名额、历史位次和冲稳保校验后才会保存。')


class PlanOperations:
    def full_plan_requested(self):
        return any('selection_scope' in item for item in
                   (self.parent or self).execution.get('plan_confirmations', {}).values())

    def latest_plan(self):
        require_plan_profile(self.state)
        if not self.state['plans']:
            raise ValueError('本对话还没有志愿方案，请先生成或回到原方案所在的对话。')
        try:
            return self.current_artifact(self.state['plans'][-1])
        except ValueError as exc:
            raise ValueError(f'{exc}。请重新生成方案后再修改。') from exc

    async def ranked_options(self, scope, *, major='', city='', school='', enrollment='普通类', explicit=False):
        profile = effective_profile(self.state)
        basic = profile['basic_info']
        terms = [major] if major else scope.get('majors', [])
        names = []
        if terms:
            catalog = await asyncio.to_thread(self.major_catalog)
            names = [name for name in history_major_names(catalog, basic['province'], basic['subject_type'])
                     if any(major_matches(name, term) for term in terms)]
            if not names:
                return [], {}
        pool = await asyncio.to_thread(plan_pool, basic['province'], basic['subject_type'],
                                       major_names=names, enrollment_type=enrollment)
        if city or school:
            pool = [c for c in pool if matches(c, 0, {'city': city, 'school': school})]
        return await asyncio.to_thread(rank_pool, pool, profile, scope, self.state['memories'], explicit=explicit)

    def allowed_choice(self, candidate):
        detail = self.qualified_detail(candidate, effective_profile(self.state))
        return not detail['differences'] and detail['eligibility'] != 'conflicting'

    async def explain_major(self, plan, major):
        rows = plan['rows']
        found = [str(i) for i, r in enumerate(rows, 1) if major_matches(r['major_name'], major)]
        title = f"第 {plan['plan_version']} 版"
        if found:
            text = f"{title}已有{major}方向的志愿，位于第 {'、'.join(found)} 项。"
        else:
            scope = plan.get('selection_scope', {})
            rejected = [r['reason'] for r in plan.get('excluded', []) if major_matches(r['major_name'], major)]
            ranked, reasons = await self.ranked_options(scope, major=major)
            choice = next((x for x in ranked if self.allowed_choice(x.candidate)), None)
            deleted = [self.state['candidates'].get(str(cid), {}) for cid in plan.get('removed_choices', [])]
            if any(major_matches(c.get('major_name', ''), major) for c in deleted):
                reason = '历史版本中该专业的志愿已被调出，可按院校和专业重新增加'
            elif rejected:
                reason = '方案中记录的排除原因是' + '、'.join(dict.fromkeys(rejected))
            elif choice:
                c = choice.candidate
                report = self.state['artifacts'].get(plan.get('pool_report_id'))
                if report:
                    # Use the immutable pool the planner actually saw. Later history imports
                    # can change the live query but cannot explain the old decision.
                    pool = [self.state['sources'][sid] for sid in report['candidate_sources'].values()]
                    matches_in_pool = sum(major_matches(item['major_name'], major) for item in pool)
                    if matches_in_pool:
                        cause = (f'当时的 {len(pool)} 个候选中有 {matches_in_pool} 项符合该专业，规划 Agent 未选入。'
                                 f'当时的编排依据是「{plan["strategy"]}」')
                    else:
                        cause = f'该专业没有进入当时供规划 Agent 比较的 {len(pool)} 个候选'
                else:
                    cause = '原表限定了具体候选' if 'selection_scope' not in plan else '当前版本没有选入该专业'
                reason = (f"{cause}。可比较{label(c)}，历史参考位次 {choice.reference:,.0f}，"
                          f"考生位次 {effective_profile(self.state)['basic_info']['province_rank']:,}，当年资格待核实")
            elif ranked:
                reason = '匹配记录均与已核实条件不符或存在规则冲突'
            elif reasons:
                reason = '匹配记录未入选，' + '、'.join(f'{k}（{v} 条）' for k, v in reasons.items())
            else:
                reason = '当前招生省份和科类的普通类历史库未查到对应名称，不能据此断定当年没有招生'
            text = f'{title}未列入{major}。{reason}。'
        return {'ok': True, 'text': text, 'positions': [int(p) for p in found]}

    async def plan_operation(self, name, args):
        plan = self.latest_plan()
        rows = plan['rows']
        if name == 'list_plan_choices':
            return {'ok': True, 'plan_version': plan['plan_version'], 'total': len(rows), 'rows': [
                {'position': pos, 'school': row['university_name'], 'major': row['major_name'],
                 'city': row['city'], 'tier': row.get('historical_tier'),
                 'reference_rank': row['historical_risk']['reference_rank']}
                for pos, row in enumerate(rows, 1) if matches(row, pos, args)]}
        if name == 'explain_plan_major':
            return await self.explain_major(plan, args['major'])
        if self.authorized or self.has_pending_subtasks():
            raise ValueError('本轮已进入研究或制表流程，请在下一轮单独提出修改。')
        if any(p > len(rows) for p in args.get('positions', [])):
            raise ValueError('志愿序号超出当前方案范围')
        scope = deepcopy(plan.get('selection_scope', {}))
        if 'selection_scope' not in plan and rows:
            # Older snapshots contain no interpreted preferences. Don't silently
            # fill a specialized table with unrelated subjects.
            scope['majors'] = list(dict.fromkeys(row['major_name'] for row in rows))
        keep = list(rows)
        removed, additions = [], []
        if name in ('remove_plan_choices', 'replace_plan_choices'):
            removed = [r for pos, r in enumerate(rows, 1) if matches(r, pos, args)]
            if not removed:
                raise ValueError('没有符合筛选条件的志愿，未修改。')
            keep = [r for r in rows if r not in removed]
        if name == 'move_plan_choice':
            old, new = args['position'], args['new_position']
            if max(old, new) > len(rows) or old == new:
                raise ValueError('请提供当前方案中两个不同的有效序号。')
            keep.insert(new - 1, keep.pop(old - 1))
            summary = f'将第 {old} 项 {label(rows[old-1])} 移至第 {new} 项'
        else:
            if name != 'remove_plan_choices':
                additions = await self.edit_additions(name, args, scope, rows, keep, removed, plan)
                if len(keep) + len(additions) > MAX_CHOICES:
                    removed.extend(displace_choices(keep, additions,
                        GUANGDONG_MIN_SCHOOLS if plan.get('full_plan') else 0,
                        args['major'] if name == 'increase_plan_major' else ''))
            if name == 'remove_plan_choices' and plan.get('full_plan'):
                # A deletion at the minimum school count needs explicit replacement consent.
                schools = {r['university_id'] for r in keep}
                if len(schools) < GUANGDONG_MIN_SCHOOLS:
                    ranked, _ = await self.ranked_options(scope)
                    used = set(plan.get('removed_choices', [])) | {r['candidate_id'] for r in rows}
                    eligible = [item for item in ranked if item.candidate['candidate_id'] not in used
                                and not matches(item.candidate, 0, args)]
                    additions = edit_choices(eligible, self.allowed_choice, keep,
                                             GUANGDONG_MIN_SCHOOLS - len(schools), GUANGDONG_MIN_SCHOOLS)
            summary = f'调出 {len(removed)} 项，新增 {len(additions)} 项'
            if name == 'increase_plan_major':
                summary = f'增加 {len(additions)} 项{args["major"]}志愿'
                if removed:
                    summary += f'，调出 {len(removed)} 项其他志愿'
            elif name == 'replace_plan_choices' and args.get('city') and args.get('new_city'):
                summary = (f'将{city_name(args["city"])}的 {len(removed)} 项志愿'
                           f'换到{city_name(args["new_city"])}')
        result_rows = [proposal(r) for r in keep]
        references = [r['historical_risk'].get('reference_rank') or float('inf') for r in keep]
        for choice in additions:
            index = next((i for i, rank in enumerate(references) if rank > choice.reference), len(references))
            references.insert(index, choice.reference)
            result_rows.insert(index, choice.proposal())
        schools = len({r['university_id'] for r in keep} | {x.school for x in additions})
        if not result_rows:
            raise ValueError('修改后将没有志愿，请保留至少一项或指定替换条件。')
        if plan.get('full_plan') and schools < GUANGDONG_MIN_SCHOOLS:
            raise ValueError(f'修改后仅有 {schools} 所学校。请改用替换或先增加其他学校，至少保留 {GUANGDONG_MIN_SCHOOLS} 所。')
        details = [f'第 {plan["plan_version"]} 版拟{summary}，修改后共 {schools} 所学校、{len(result_rows)} 项。']
        if (previous := plan.get('coverage')) and (removed or additions):
            covered = sum(reachable(r) for r in keep) + sum(x.reachable for x in additions)
            distant = sum(extended(r) for r in keep) + sum(x.ratio > RATIO_BAO_PREFERRED_MAX for x in additions)
            details.append(f'历史可覆盖 {previous["reachable"]} → {covered} 项，扩大保底 {previous["extended"]} → {distant} 项。')
            if distant > previous['extended']:
                details.append(f'扩大保底的参考位次超过你的省位次的 {RATIO_BAO_PREFERRED_MAX:.0%}，请核对后再确认。')
        if name == 'remove_plan_choices' and additions:
            details.append(f'为保留至少 {GUANGDONG_MIN_SCHOOLS} 所学校，拟同时补入以下志愿。')
        if name == 'replace_plan_choices' and args.get('new_city'):
            if reductions := major_reductions(rows, keep, additions):
                details.append(f'换城市后将减少{reductions}。')
        details.extend(f'调出第 {rows.index(r)+1} 项 {label(r)}' for r in removed)
        details.extend(f'新增 {label(x.candidate)}（{x.candidate["city"]}，{x.tier}，参考位次 {x.reference:,.0f}）' for x in additions)
        text = '\n'.join(details)
        pending = {'kind': 'plan', 'profile_version': self.state['profile_version'], 'text': text,
                   'user_request': self.user_text, 'base_plan_id': plan['artifact_id'],
                   'edit': {'operation': name, 'summary': summary, 'rows': result_rows,
                            'fill_scope': scope if name == 'fill_plan_vacancies' else None,
                            'removed': [r['candidate_id'] for r in removed],
                            'sources': {str(x.candidate['candidate_id']): x.candidate['source_id'] for x in additions},
                            'policies': {str(x.candidate['candidate_id']): self.qualified_detail(
                                x.candidate, effective_profile(self.state))['qualification'].get('data_version') for x in additions}}}
        cid = 'confirm_' + uuid4().hex
        self.state['pending'][cid] = pending
        self.reply = {'status': 'waiting', 'text': text, 'confirmation_id': cid}
        return self.reply

    async def edit_additions(self, name, args, scope, rows, keep, removed, plan):
        explicit = name == 'add_plan_choice'
        replacing = name == 'replace_plan_choices'
        filling = name == 'fill_plan_vacancies'
        count = MAX_CHOICES - len(rows) if filling else len(removed) if replacing else args.get('count', 1)
        if count <= 0:
            raise ValueError('志愿表已满，没有空位。')
        major = args.get('new_major' if replacing else 'major', '')
        city = args.get('new_city' if replacing else 'city', '')
        school = args.get('new_school' if replacing else 'school', '')
        # Explicit new targets are one-off exceptions to the original inclusion list.
        # Exclusions and confirmed profile constraints remain effective.
        if major:
            scope.pop('majors', None)
        if city or school:
            scope.pop('cities', None)
        ranked, reasons = await self.ranked_options(scope, major=major, city=city, school=school,
            enrollment=args.get('enrollment_type') or '普通类', explicit=explicit or bool(school))
        used = {r['candidate_id'] for r in rows}
        if filling:
            used.update(plan.get('removed_choices', []))
        ranked = [x for x in ranked if x.candidate['candidate_id'] not in used]
        if explicit:
            ranked = [x for x in ranked if x.candidate['major_name'] == major.strip()]
        if replacing and not (city or major or school):
            ranked = [x for x in ranked if not matches(x.candidate, 0, args)]
        if filling:
            selected = select_choices(ranked, self.allowed_choice, existing=keep, limit=count)
        else:
            selected = edit_choices(ranked, self.allowed_choice, keep, count,
                                    GUANGDONG_MIN_SCHOOLS if plan.get('full_plan') else 0)
        if not selected or (not filling and len(selected) < count):
            why = '、'.join(reasons) or '请核对完整名称、已有志愿、历史位次或资格条件'
            raise ValueError(f'需要 {count} 项，仅找到 {len(selected)} 项可新增志愿。{why}。未修改原表。')
        return selected

    async def prepare_portfolio(self, approval):
        """Bind a planner's pool or the exact previewed edit to current database evidence."""
        profile = effective_profile(self.state)
        basic = profile['basic_info']
        base_id = approval.get('base_plan_id')
        if base_id != (self.state['plans'][-1] if self.state['plans'] else None):
            raise ValueError('已有更新的方案，请基于最新版重新提出请求。')
        if 'edit' in approval:
            base = self.latest_plan()
            edit = approval['edit']
            rows = deepcopy(edit['rows'])
            ids = [r['candidate_id'] for r in rows]
            fresh = await asyncio.to_thread(self.query, province=basic['province'], subject_type=basic['subject_type'],
                                            history_candidate_ids=ids, limit=MAX_CHOICES)
            expected = {**base['candidate_sources'], **edit['sources']}
            candidates = fresh.get('candidates', [])
            if (not fresh.get('ok') or {c['candidate_id'] for c in candidates} != set(ids)
                    or any(expected.get(str(c['candidate_id'])) != c['source_id'] for c in candidates)):
                raise ValueError('志愿对应的历史来源已变化，请重新核对。')
            for c in candidates:
                cid = str(c['candidate_id'])
                if cid in edit['policies'] and self.qualified_detail(c, profile)['qualification'].get('data_version') != edit['policies'][cid]:
                    raise ValueError('新增志愿的资格规则已变化，请重新核对。')
            removed = (set(base.get('removed_choices', [])) | set(edit['removed'])) - set(ids)
            metadata = {'full_plan': base.get('full_plan', False), 'removed_choices': sorted(removed),
                        'change_summary': edit['summary'], 'operation': edit['operation']}
            if 'selection_scope' in base:
                metadata['selection_scope'] = base['selection_scope']
            elif edit.get('fill_scope') is not None and basic['province'] == '广东' and (
                    len({c['university_id'] for c in candidates}) >= GUANGDONG_MIN_SCHOOLS):
                metadata.update(full_plan=True, selection_scope=edit['fill_scope'])
            strategy = f"基于第 {base['plan_version']} 版，{edit['summary']}。保留其他志愿的相对顺序。"
            self.read_ids.add(base_id)
            self.read_source_ids.update(base['source_ids'])
        else:
            scope = approval['selection_scope']
            ranked, reasons = await self.ranked_options(scope)
            qualifications = {}

            def qualify(candidate):
                detail = self.qualified_detail(candidate, profile)
                if detail['differences'] or detail['eligibility'] == 'conflicting':
                    return False
                qualifications[str(candidate['candidate_id'])] = detail['qualification']
                return True

            pool = await asyncio.to_thread(shortlist, ranked, qualify)
            schools = len({x.school for x in pool})
            if schools < GUANGDONG_MIN_SCHOOLS or not any(x.reachable for x in pool):
                why = '、'.join(reasons) or '普通类历史数据或可选学校不足'
                raise ValueError(f'在当前条件下只找到 {schools} 所可选学校，'
                                 f'其中 {len({x.school for x in pool if x.reachable})} 所的历史中位和最近位次均可覆盖。'
                                 f'完整方案需至少 {GUANGDONG_MIN_SCHOOLS} 所且有相对可达的志愿。{why}。'
                                 '请调整专业或城市范围，或指定具体院校专业生成小范围方案。')
            candidates = [x.candidate for x in pool]
            brief = planner_brief(pool, approval, basic['target_year'], qualifications)
            metadata = {'full_plan': True, 'selection_scope': scope}
            if report_id := self.execution.get('research_report_id'):
                metadata['research_report_id'] = report_id
                brief['admissions_findings'] = self.current_artifact(report_id)['findings'][:2000]
            if self.execution.get('program_tasks'):
                found, course = self.program_section('major_research')
                if found:
                    brief['course_findings'] = course[:2000]
        self.store_candidates(candidates)
        if base_id and 'edit' not in approval:
            # A fresh generation may supersede a plan whose profile or sources became stale.
            try:
                self.current_artifact(base_id)
            except ValueError:
                base_id = None
            else:
                self.read_ids.add(base_id)
        sources = {str(c['candidate_id']): c['source_id'] for c in candidates}
        report = self.artifact('admissions', {'findings': f'已核对 {len(sources)} 个院校专业的历史来源。',
            'source_ids': list(sources.values()), 'candidate_sources': sources,
            'missing': ['目标年计划、专业组和资格仍需核实']})
        self.read_ids.add(report['artifact_id'])
        self.execution.update(plan_handoff_candidate_sources=sources, portfolio_metadata=metadata)
        if 'edit' not in approval:
            metadata['pool_report_id'] = report['artifact_id']
            self.execution.update(portfolio_brief=brief, portfolio_base_plan_id=base_id,
                portfolio_cautions={str(x.candidate['candidate_id']): x.caution for x in pool},
                portfolio_policy_versions={cid: q.get('data_version') for cid, q in qualifications.items()})
            return None
        return {'rows': rows, 'strategy': strategy, 'tier_rules': tier_rules(basic['province_rank']),
                'base_plan_id': base_id}

    def planner_submission(self, raw):
        """Materialize only the model's explicit picks and attach their server-owned facts."""
        ex = self.execution
        if isinstance(raw, dict) and 'changes' in raw:
            revision = PortfolioRevision.model_validate(raw)
            rid = ex.get('portfolio_revision_id')
            if not rid or rid != ex['portfolio_reviews'][-1]:
                raise ValueError('没有可局部修订的完整草案，请提交完整 rows。')
            previous = self.current_artifact(rid)['attempt']['rows']
            picks = [{'candidate_id': r['candidate_id'], 'reason': r['reason']} for r in previous]
            positions = set()
            for change in revision.changes:
                if change.position in positions or change.position > len(picks):
                    raise ValueError('修订位置重复或超出上轮草案，请每个位置只改一次。')
                positions.add(change.position)
                picks[change.position - 1] = change.model_dump(exclude={'position'})
            raw = {'strategy': revision.strategy, 'rows': picks}
        proposal = PortfolioSubmission.model_validate(raw).model_dump()
        rank = effective_profile(self.state)['basic_info']['province_rank']
        rows = []
        for pick in proposal['rows']:
            cid = str(pick['candidate_id'])
            source = ex['plan_handoff_candidate_sources'].get(cid)
            rows.append({**pick, 'source_ids': [source] if source else [],
                         'tradeoffs': ex['portfolio_cautions'].get(cid, '候选不在本轮范围')})
        return {'rows': rows, 'strategy': proposal['strategy'], 'tier_rules': tier_rules(rank),
                'base_plan_id': ex['portfolio_base_plan_id']}

    async def check_portfolio_sources(self, rows):
        if not rows:
            return []
        basic = effective_profile(self.state)['basic_info']
        result = await asyncio.to_thread(self.query, province=basic['province'], subject_type=basic['subject_type'],
            history_candidate_ids=[r['candidate_id'] for r in rows], limit=MAX_CHOICES)
        fresh = {c['candidate_id']: c['source_id'] for c in result.get('candidates', [])}
        versions = self.execution['portfolio_policy_versions']
        return [{'field': 'evidence', 'candidate_id': r['candidate_id'],
                 'message': f"候选 {r['candidate_id']} 的历史来源或资格已变化，请更换候选。"}
                for r in rows if not result.get('ok') or fresh.get(r['candidate_id']) != r['source_id']
                or versions.get(str(r['candidate_id'])) != r['qualification'].get('data_version')]
