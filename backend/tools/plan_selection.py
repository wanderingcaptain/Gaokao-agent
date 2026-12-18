"""Historical signals for the planner's shortlist and confirmed local edits."""
from collections import Counter
from dataclasses import dataclass
from statistics import median

from contracts.plan_limits import (GUANGDONG_MIN_SCHOOLS, MAX_CHOICES, MAXIMUM_CHONG,
                                   MINIMUM_REACHABLE_STEADY, MINIMUM_TIERS)
from tools.planning import constraint_differences
from tools.risk import (MAJOR_DIRECTION_KEYWORDS, RATIO_MIN, RATIO_CHONG_MAX, RATIO_WEN_MAX,
                        RATIO_BAO_PREFERRED_MAX, city_name)

COMPUTING = {
    '计算机', '计算机类', '计算机科学与技术', '软件工程', '网络工程', '信息安全', '物联网工程',
    '数字媒体技术', '智能科学与技术', '空间信息与数字技术', '电子与计算机工程', '数据科学与大数据技术',
    '网络空间安全', '新媒体技术', '保密技术', '虚拟现实技术', '区块链工程', '密码科学与技术',
    '人工智能', '数据科学', '工业软件', '工程软件', '计算机应用工程', '软件工程技术', '网络工程技术',
}
SCOPE_LABELS = {'majors': '专业范围', 'cities': '限定城市', 'excluded_majors': '排除专业',
                'excluded_cities': '排除城市', 'preferred_majors': '优先专业', 'preferred_cities': '优先城市'}


def major_matches(name, term):
    term = term.strip().removesuffix('专业').removesuffix('方向').removesuffix('相关')
    if name == term:
        return True
    if term in ('计算机类', '计算机'):
        return name in COMPUTING
    if term in MAJOR_DIRECTION_KEYWORDS:
        return any(keyword in name for keyword in MAJOR_DIRECTION_KEYWORDS[term])
    return False


def scope_text(scope):
    return '，'.join(label + '为' + '、'.join(scope[key]) for key, label in SCOPE_LABELS.items() if scope.get(key))


def scope_conflict(candidate, scope):
    name, city = candidate['major_name'], city_name(candidate.get('city'))
    if scope.get('majors') and not any(major_matches(name, m) for m in scope['majors']):
        return '不在已确认的专业范围'
    if any(major_matches(name, m) for m in scope.get('excluded_majors', [])):
        return '已排除此专业'
    if scope.get('cities') and city not in {city_name(c) for c in scope['cities']}:
        return '不在已确认的城市范围'
    if city in {city_name(c) for c in scope.get('excluded_cities', [])}:
        return '已排除此城市'
    return ''


def tier_rules(rank):
    # Margins can be half-integers. Use the same 95% / 110% boundaries as the risk tool.
    steady = round(rank * RATIO_CHONG_MAX, 2)
    safe = (int(round(rank * RATIO_WEN_MAX * 2, 2)) + 1) / 2
    return {'steady_from': steady - rank, 'safe_from': safe - rank}


@dataclass
class Choice:
    candidate: dict
    reference: float
    ratio: float
    tier: str
    cost: float
    reason: str
    caution: str
    reachable: bool

    @property
    def school(self):
        return self.candidate['university_id']

    @property
    def key(self):
        return self.cost, self.candidate['candidate_id']

    def proposal(self):
        return {'candidate_id': self.candidate['candidate_id'], 'reason': self.reason,
                'tradeoffs': self.caution, 'source_ids': [self.candidate['source_id']]}


def rank_pool(pool, profile, scope, memories, *, explicit=False):
    """Use the last three recorded pre-target years, including gaps in that window."""
    basic = profile['basic_info']
    rank, year = basic['province_rank'], basic['target_year']
    score = basic.get('gaokao_score')
    cities = {city_name(c) for c in [*scope.get('preferred_cities', []),
              *profile.get('constraints', {}).get('preferred_cities', [])]}
    interests = [*scope.get('preferred_majors', []),
                 *(m['value'] for m in memories if m.get('confirmed') and m['field'] == 'interest'),
                 *(x['label'] for x in profile.get('preference_tree', []) if x.get('label'))]
    rules = tier_rules(rank)
    result, rejected = [], Counter()
    for candidate in pool:
        differences = constraint_differences(candidate, profile)
        conflict = scope_conflict(candidate, scope)
        if differences or conflict:
            rejected[differences[0] if differences else conflict] += 1
            continue
        history = sorted((r for r in candidate['admission_history'] if r['year'] < year), key=lambda r: r['year'])
        valid = [r for r in history[-3:] if (r.get('min_rank') or 0) > 0]
        if not valid:
            rejected['目标年前缺少有效位次'] += 1
            continue
        reference = median(r['min_rank'] for r in valid)
        margin, ratio = reference - rank, reference / rank
        if not explicit and ratio < RATIO_MIN:
            rejected['历史门槛明显高于当前位次'] += 1
            continue
        tier = '冲' if margin < rules['steady_from'] else '稳' if margin < rules['safe_from'] else '保'
        latest = valid[-1]
        reachable = margin >= 0 and latest['min_rank'] >= rank
        # Prefer matches on the attainable side, with recent evidence. Raw scores
        # only break close ties, as exams in different years are not comparable.
        cost = abs(ratio - 1) + (0.04 if not reachable else 0)
        cost += 0.025 * (3 - len(valid)) + 0.04 * max(0, year - 2 - latest['year'])
        major = candidate['major_name']
        preferred_major = any(major_matches(major, m) or (len(m) >= 2 and m in major) for m in interests)
        preferred_city = city_name(candidate.get('city')) in cities
        cost -= 0.045 * preferred_major + 0.035 * preferred_city
        if score and latest.get('min_score'):
            gap = score - latest['min_score']
            cost += min(abs(gap), 20) * 0.001 + (0.008 if gap < 0 else 0)
        if reachable:
            reason = f"位次比历史中位靠前 {margin:,g} 名" if margin else '与历史中位位次持平'
        elif margin >= 0:
            reason = f"中位位次可覆盖，{latest['year']} 年门槛偏高"
        else:
            reason = f'距历史中位位次还差 {-margin:,g} 名'
        if ratio > RATIO_BAO_PREFERRED_MAX:
            reason += '，扩大保底范围'
        if score and latest.get('min_score'):
            reason += f"，{latest['year']} 年最低 {latest['min_score']:g} 分"
        if preferred_major or preferred_city:
            reason += '，符合' + ('专业及城市' if preferred_major and preferred_city else '专业' if preferred_major else '城市') + '偏好'
        caution = (f"最近记录为{latest['year']}年，核对是否仍招生" if year - latest['year'] > 2 else
                   '仅有一年有效位次，核对招生变化' if len(valid) == 1 else
                   '历年门槛有波动，核对专业组变化' if min(r['min_rank'] for r in valid) < rank else
                   '核对目标年计划、选科与专业组')
        result.append(Choice(candidate, reference, ratio, tier, cost, reason, caution, reachable))
    return sorted(result, key=lambda item: item.key), rejected


def select_choices(ranked, allowed, *, existing=(), limit=MAX_CHOICES):
    """Preview additions for an explicit fill_plan_vacancies edit on an existing plan."""
    selected, ids = [], {r['candidate_id'] for r in existing}
    schools = Counter(r['university_id'] for r in existing)
    tiers = Counter(r.get('historical_tier') for r in existing)
    checked = {}

    def take(items, target, *, distinct=False, cap=2, reach_limit=MAXIMUM_CHONG):
        for item in items:
            if len(selected) >= limit or target <= 0:
                break
            cid = item.candidate['candidate_id']
            if cid in ids or (distinct and schools[item.school]) or schools[item.school] >= cap:
                continue
            if item.tier == '冲' and tiers['冲'] >= reach_limit:
                continue
            if cid not in checked:
                checked[cid] = allowed(item.candidate)
            if not checked[cid]:
                continue
            selected.append(item)
            ids.add(cid)
            schools[item.school] += 1
            tiers[item.tier] += 1
            target -= 1

    take((x for x in ranked if x.reachable and x.tier == '稳'), 15 - tiers['稳'], distinct=True)
    take((x for x in ranked if x.reachable and x.tier == '保' and x.ratio <= RATIO_BAO_PREFERRED_MAX),
         10 - tiers['保'], distinct=True)
    # When even the nearest reachable school is outside the usual safety range,
    # keep it ahead of less demanding choices from the same direction.
    if not any(x.reachable for x in selected) and not existing:
        take((x for x in ranked if x.reachable), 1)
    take((x for x in ranked if x.tier == '冲'), 8 - tiers['冲'], distinct=True)
    # Reserve seats for distinct schools even if the closest majors cluster at a few institutions.
    need = GUANGDONG_MIN_SCHOOLS - len(schools)
    take(ranked, need, distinct=True)
    if len(schools) < GUANGDONG_MIN_SCHOOLS:
        take(ranked, GUANGDONG_MIN_SCHOOLS - len(schools), distinct=True, reach_limit=MAX_CHOICES)
    take((x for x in ranked if x.ratio <= RATIO_BAO_PREFERRED_MAX), limit, cap=3)
    take(ranked, limit)
    take(ranked, limit, cap=MAX_CHOICES, reach_limit=MAX_CHOICES)
    return sorted(selected, key=lambda x: (x.reference, x.key))


def edit_choices(ranked, allowed, keep, count, minimum_schools):
    """Preserve school and coverage floors, then follow rank_pool's cost."""
    schools = {r['university_id'] for r in keep}
    selected, checked = {}, {}

    def take(target, *, distinct=False, attainable=False):
        for item in ranked:
            if len(selected) == count or target <= 0:
                break
            cid = item.candidate['candidate_id']
            if cid in selected or (distinct and item.school in schools) or (attainable and not item.reachable):
                continue
            if cid not in checked:
                checked[cid] = allowed(item.candidate)
            if checked[cid]:
                selected[cid] = item
                schools.add(item.school)
                target -= 1

    # Some seats must count towards both goals. Otherwise the last distinct
    # school could use up the last seat before we consider any attainable option.
    needed = max(0, minimum_schools - len(schools))
    attainable = (count + 1) // 2
    take(needed + attainable - count, distinct=True, attainable=True)
    take(minimum_schools - len(schools), distinct=True)
    take(attainable - sum(x.reachable for x in selected.values()), attainable=True)
    take(count)
    return list(selected.values())


def displace_choices(keep, additions, minimum_schools, protected_major=''):
    """Make room for a requested increase without trading a close fit for school variety."""
    removed = []
    schools = Counter(r['university_id'] for r in keep)
    schools.update(x.school for x in additions)
    tiers = Counter(r.get('historical_tier') for r in keep)
    tiers.update(x.tier for x in additions)
    covered = sum(reachable(r) for r in keep) + sum(x.reachable for x in additions)
    steady = sum(reachable(r) and r.get('historical_tier') == '稳' for r in keep)
    steady += sum(x.reachable and x.tier == '稳' for x in additions)
    vacancies = MAX_CHOICES - len(keep)
    for choice in additions[vacancies:]:
        candidates = [r for r in keep
                      if (len(schools) > minimum_schools or schools[r['university_id']] > 1)
                      and not (protected_major and major_matches(r['major_name'], protected_major))]
        if not candidates:
            raise ValueError('没有可调出的其他志愿，请减少新增数量或先调整学校范围。')

        def priority(row):
            tier = row.get('historical_tier')
            # Prefer to keep the whole-plan quality floors when the requested edit permits it.
            protects_coverage = reachable(row) and (
                covered <= (MAX_CHOICES + 1) // 2 or (tier == '稳' and steady <= MINIMUM_REACHABLE_STEADY))
            protects_tier = tiers[tier] <= MINIMUM_TIERS.get(tier, 0)
            return (not protects_coverage, not protects_tier, tier == '冲' and tiers[tier] > MAXIMUM_CHONG,
                    extended(row), tier == choice.tier,
                    abs(row['historical_risk']['rank_margin'] or 0), schools[row['university_id']] > 1)

        drop = max(candidates, key=priority)
        keep.remove(drop)
        removed.append(drop)
        school = drop['university_id']
        schools[school] -= 1
        if not schools[school]:
            del schools[school]
        tiers[drop.get('historical_tier')] -= 1
        covered -= reachable(drop)
        steady -= reachable(drop) and drop.get('historical_tier') == '稳'
    return removed


def reachable(row):
    risk = row['historical_risk']
    return (risk['rank_margin'] is not None and risk['rank_margin'] >= 0
            and risk['annual_comparisons'][-1]['rank_margin'] >= 0)


def extended(row):
    risk = row['historical_risk']
    return bool(risk['user_rank'] and (risk['reference_rank'] or 0) / risk['user_rank'] > RATIO_BAO_PREFERRED_MAX)


def coverage(rows):
    tiers = Counter(r.get('historical_tier') for r in rows)
    return {'schools': len({r['university_id'] for r in rows}), 'count': len(rows),
            'capacity': MAX_CHOICES, 'minimum_schools': GUANGDONG_MIN_SCHOOLS,
            'tiers': {k: tiers[k] for k in ('冲', '稳', '保')},
            'reachable': sum(reachable(r) for r in rows),
            'reachable_steady': sum(r.get('historical_tier') == '稳' and reachable(r) for r in rows),
            'extended': sum(extended(r) for r in rows)}
