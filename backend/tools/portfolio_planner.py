"""Evidence and independent quality checks for model-authored Guangdong plans."""
import re
from collections import Counter

from contracts.plan_limits import (GUANGDONG_MIN_SCHOOLS, MAX_CHOICES, MAXIMUM_CHONG,
                                   MINIMUM_REACHABLE_STEADY, MINIMUM_TIERS)
from tools.plan_selection import extended, reachable
from tools.risk import RATIO_BAO_PREFERRED_MAX

POOL_SIZE = 150
MAX_PLANNER_CALLS = 5
TIERS = ('冲', '稳', '保')


def shortlist(ranked, qualify):
    """Screen a broad pool. Leave the choice of rows and their order to the planner."""
    pool, checked, schools, tiers = {}, {}, Counter(), Counter()

    def collect(items, *, per_school=POOL_SIZE, tier_caps=None, until=POOL_SIZE):
        for item in items:
            if len(pool) >= until:
                break
            cid = item.candidate['candidate_id']
            if cid in pool or schools[item.school] >= per_school:
                continue
            if tier_caps and tiers[item.tier] >= tier_caps[item.tier]:
                continue
            if cid not in checked:
                checked[cid] = qualify(item.candidate)
            if not checked[cid]:
                continue
            pool[cid] = item
            schools[item.school] += 1
            tiers[item.tier] += 1

    # Keep historically attainable alternatives even in very uneven rank distributions.
    collect((x for x in ranked if x.reachable), per_school=2, until=30)
    collect(ranked, per_school=1, until=60)
    collect(ranked, per_school=4, tier_caps={'冲': 25, '稳': 60, '保': 65})
    # A university may have more than four close programs. Keep those choices
    # before filling spare room with increasingly distant safety options.
    collect(x for x in ranked if x.ratio <= RATIO_BAO_PREFERRED_MAX)
    collect(ranked, per_school=4)
    collect(ranked)
    # Directory order within each band avoids supplying a pre-ranked draft.
    return sorted(pool.values(), key=lambda x: (TIERS.index(x.tier), x.ratio > RATIO_BAO_PREFERRED_MAX,
        x.candidate.get('city') or '', x.candidate['university_name'], x.candidate['major_name'], x.candidate['candidate_id']))


def requirements(pool):
    """Bound quality floors by jointly feasible counts, including the distinct-school constraint.

    Reserve capacity for one choice per school first. Allocate only counts by
    risk category for the remaining slots. No candidate IDs or ordering leave this calculation.
    """
    target = min(MAX_CHOICES, len(pool))
    reachable_target = (target + 1) // 2
    groups, schools = Counter(), {}
    by_cost = sorted(pool, key=lambda x: x.key)
    for item in by_cost:
        group = (item.tier, item.reachable, item.ratio > RATIO_BAO_PREFERRED_MAX)
        groups[group] += 1
        if item.reachable and len(schools) < reachable_target:
            schools.setdefault(item.school, group)
    # Once the attainable quota is covered, allow nearby schools from any band
    # to supply the remaining distinct schools before expanding the safety range.
    for item in by_cost:
        if len(schools) >= GUANGDONG_MIN_SCHOOLS:
            break
        schools.setdefault(item.school, (item.tier, item.reachable, item.ratio > RATIO_BAO_PREFERRED_MAX))
    counts = Counter(schools.values())
    spare = groups - counts

    def reserve(predicate, desired):
        need = min(target - sum(counts.values()), desired - sum(n for g, n in counts.items() if predicate(*g)))
        for group in sorted(spare, key=lambda g: (g[2], not g[1], g[0] == '冲')):
            if need <= 0:
                break
            if predicate(*group):
                used = min(need, spare[group])
                counts[group] += used
                spare[group] -= used
                need -= used

    reserve(lambda t, r, e: t == '稳' and r, MINIMUM_REACHABLE_STEADY)
    reserve(lambda t, r, e: r, reachable_target)
    for tier, minimum in MINIMUM_TIERS.items():
        reserve(lambda t, r, e, tier=tier: t == tier, minimum)
    reserve(lambda t, r, e: not e and t != '冲', target)
    reserve(lambda t, r, e: t != '冲', target)
    reserve(lambda t, r, e: True, target)
    tiers = {tier: sum(n for (t, _, _), n in counts.items() if tier == t) for tier in TIERS}
    return {
        'target': target, 'minimum_schools': GUANGDONG_MIN_SCHOOLS,
        'minimum_reachable': min(reachable_target, sum(n for (_, r, _), n in counts.items() if r)),
        'minimum_reachable_steady': min(MINIMUM_REACHABLE_STEADY, counts['稳', True, False]),
        'minimum_tiers': {t: min(tiers[t], n) for t, n in MINIMUM_TIERS.items()},
        'maximum_chong': max(MAXIMUM_CHONG, tiers['冲']),
        'maximum_extended': max(target - 35, sum(n for (_, _, e), n in counts.items() if e)),
    }


def planner_brief(pool, approval, target_year, qualifications):
    """Send compact observations, never generated recommendations or unverified forecasts."""
    facts = []
    for item in pool:
        c = item.candidate
        history = sorted((r for r in c['admission_history'] if r['year'] < target_year), key=lambda r: r['year'])
        valid = [r for r in history[-3:] if (r.get('min_rank') or 0) > 0]
        latest = valid[-1]
        q = qualifications[str(c['candidate_id'])]
        facts.append([c['candidate_id'], c['university_name'], c['major_name'], c.get('city'),
                      c.get('university_type'), item.tier, '扩大' if item.ratio > RATIO_BAO_PREFERRED_MAX else '常规',
                      '可覆盖' if item.reachable else '有差距', item.reference, latest['year'], latest['min_rank'],
                      latest.get('min_score'), len(valid), '已核对' if q['status'] == 'eligible' else '待核实',
                      q.get('annual_tuition')])
    limits = requirements(pool)
    regular_schools = len({x.school for x in pool if x.ratio <= RATIO_BAO_PREFERRED_MAX})
    supply = {'学校数': len({x.school for x in pool}), '各段项数': dict(Counter(x.tier for x in pool)),
              '稳且可覆盖': sum(x.tier == '稳' and x.reachable for x in pool),
              '常规项数': sum(x.ratio <= RATIO_BAO_PREFERRED_MAX for x in pool),
              '常规学校数': regular_schools, '至少选取常规项数': limits['target'] - limits['maximum_extended'],
              '扩大保底至少新增学校数': max(0, GUANGDONG_MIN_SCHOOLS - regular_schools)}
    return {'user_request': approval.get('user_request'), 'scope': approval['selection_scope'], 'supply': supply,
            'requirements': limits, 'columns': ['candidate_id', '学校', '专业', '城市', '院校类型',
                '分层', '范围', '位次比较', '参考位次', '最近有效年份', '当年最低位次', '当年最低分', '有效年数',
                '目标年资格', '已核实年学费'], 'candidates': facts}


def check_explanations(rows, strategy):
    """Check concrete claims against the submitted order and the same historical window."""
    errors = []
    bands = {tier: [row for row in rows if row['historical_tier'] == tier] for tier in TIERS}
    for match in re.finditer(r'([冲稳保])(?:段|档|层)的?(?:首位|第一[项位条])(?:仍|依然)?(?:为|是|安排|放|给)([^，。；\n]+)', strategy):
        tier, claim = match.groups()
        name = max((r['university_name'] for r in rows if claim.strip().startswith(r['university_name'])),
                   key=len, default=None)
        if name and bands[tier] and name != bands[tier][0]['university_name']:
            errors.append({'field': 'strategy', 'message': f'编排依据所述{tier}段首位与实际志愿顺序不符，请只说明取舍原则。'})
    for pos, row in enumerate(rows, 1):
        reason, risk = row['reason'], row['historical_risk']
        band = bands[row['historical_tier']]
        problem = None
        if re.search(r'位次(?:在[冲稳保同]段[内中]?|与考生|与本人)?最(?:接近|贴近)', reason) and any(
                abs(other['historical_risk']['rank_margin']) < abs(risk['rank_margin']) for other in band):
            problem = '该项并非本段中最接近考生位次的选择'
        elif len(risk['valid_rank_years']) < 3 and re.search(r'(?:三|3)年(?:录取|位次|记录|数据)*完整', reason):
            problem = '近三个记录年份中有效位次不足三年'
        elif not reachable(row) and re.search(r'(?:中位和最近|最近和中位)(?:位次)?均可覆盖', reason):
            problem = '历史中位与最近位次未能同时覆盖'
        if problem:
            errors.append({'field': 'reason', 'candidate_id': row['candidate_id'],
                           'message': f'第 {pos} 项的理由与记录不符，{problem}。可保留编号，改写理由。'})
    return errors


def check_portfolio(rows, stats, limits, strategy=''):
    """Return concrete failures. This function never fills, removes or reorders rows."""
    errors = []
    def fail(field, message):
        errors.append({'field': field, 'message': message})

    if stats['count'] != limits['target']:
        fail('count', f"有效志愿只有 {stats['count']} 项，需恰好 {limits['target']} 项不同的候选。")
    if stats['schools'] < limits['minimum_schools']:
        fail('schools', f"只有 {stats['schools']} 所学校，需至少 {limits['minimum_schools']} 所，请用其他学校替换重复学校的专业。")
    if stats['reachable'] < limits['minimum_reachable']:
        fail('reachable', f"历史可覆盖项只有 {stats['reachable']} 个，需至少 {limits['minimum_reachable']} 个。")
    if stats['reachable_steady'] < limits['minimum_reachable_steady']:
        fail('reachable_steady', f"稳中历史可覆盖的只有 {stats['reachable_steady']} 项，需至少 {limits['minimum_reachable_steady']} 项。")
    for tier, minimum in limits['minimum_tiers'].items():
        if stats['tiers'][tier] < minimum:
            fail('tiers', f"{tier}只有 {stats['tiers'][tier]} 项，需至少 {minimum} 项。")
    if stats['tiers']['冲'] > limits['maximum_chong']:
        fail('tiers', f"冲有 {stats['tiers']['冲']} 项，最多 {limits['maximum_chong']} 项。")
    if stats['extended'] > limits['maximum_extended']:
        fail('extended', f"扩大保底有 {stats['extended']} 项，最多 {limits['maximum_extended']} 项，请多保留位次相近的选择。")
    order = [len(TIERS) if extended(row) else TIERS.index(row['historical_tier']) for row in rows]
    for i in range(1, len(order)):
        if order[i] < order[i - 1]:
            fail('order', f"第 {i} 项与第 {i+1} 项顺序冲突，请按冲、稳、常规保底、扩大保底分段提交，段内自行排序。")
            break
    return errors + check_explanations(rows, strategy)


def repair_feedback(review_id, review, rows, stats, portfolio):
    """Give the planner concrete alternatives and positions, never an automatic substitution."""
    chosen = {row['candidate_id'] for row in rows}
    schools = Counter(row['university_name'] for row in rows)
    limits = portfolio['requirements']
    complete = stats['count'] == limits['target']
    action = ('请用 changes 逐项替换下列草案中有问题的位置，保留合适的选择。每个位置只改一次。'
              if complete else '请重新提交完整有序的 rows。')
    feedback = {'ok': False, 'review_id': review_id, 'error': '方案未通过。' + action,
            'issues': [{'candidate_id': issue['candidate_id'], 'message': issue['description']}
                       for issue in review['issues'] if issue['severity'] == 'blocking'],
            'coverage': stats, 'previous_order': [row['candidate_id'] for row in rows]}
    if complete:
        feedback['draft_columns'] = ['position', 'candidate_id', '学校', '专业', '分段', '该校志愿数']
        feedback['draft'] = [[i, r['candidate_id'], r['university_name'], r['major_name'],
                              '扩大' if extended(r) else r['historical_tier'], schools[r['university_name']]]
                             for i, r in enumerate(rows, 1)]
    unused = []
    for cid, school, major, city, _, tier, band, status, rank, *_ in portfolio['candidates']:
        if cid not in chosen:
            unused.append([cid, school, major, city, '扩大' if band == '扩大' else tier, status, rank])
    # Include options in all bands. Favor new schools rather than showing the same
    # city's programs from the full pool over and over in a school-count repair.
    alternatives = {}
    for option in sorted(unused, key=lambda c: (c[1] in schools, c[5] != '可覆盖', c[6])):
        alternatives.setdefault((option[4], option[1]), option)
    feedback['option_columns'] = ['candidate_id', '学校', '专业', '城市', '分段', '位次比较', '参考位次']
    feedback['new_schools'] = [c for c in alternatives.values() if c[1] not in schools][:30]
    feedback['other_regular_choices'] = [c for c in alternatives.values() if c[1] in schools and c[4] != '扩大'][:16]
    if stats['schools'] < limits['minimum_schools']:
        gap = limits['minimum_schools'] - stats['schools']
        feedback['school_gap'] = f'还需新增 {gap} 所不同院校。优先换掉一校多项中的非首选专业，保留该校至少一项。'
    if stats['extended'] > limits['maximum_extended']:
        excess = stats['extended'] - limits['maximum_extended']
        feedback['extended_gap'] = f'把最靠前的 {excess} 项扩大保底换成常规候选，注意分段顺序。'
    return feedback
