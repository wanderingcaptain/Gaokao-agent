"""Deterministic v2 profile, comparison and plan analysis. No model or network calls."""
from copy import deepcopy
from statistics import median, pstdev
from tools.risk import _rank_trend, city_name

UNVERIFIED = ['目标年度报考资格与具体选科', '学费与预算', '专业组与正式填报规则']
PLAN_PROFILE_FIELDS = {'province': '招生省份', 'subject_type': '科类',
                       'province_rank': '省位次', 'target_year': '目标填报年份'}


def infer_guangdong_subject_type(basic):
    year = basic.get('target_year')
    if basic.get('province') != '广东' or (year is not None and (type(year) is not int or year < 2021)):
        return None
    subjects = basic.get('selected_subjects')
    if not isinstance(subjects, list) or len(subjects) != 3:
        return None
    first_subjects = [subject for subject in subjects if subject in ('物理', '历史')]
    others = {'政治' if subject == '思想政治' else subject for subject in subjects
              if subject in ('政治', '思想政治', '地理', '化学', '生物')}
    if len(first_subjects) == 1 and len(others) == 2:
        return first_subjects[0] + '类'
    return None


def normalize_gaokao_profile(profile, *, explicit_subject_type=False):
    basic = profile.get('basic_info')
    if not basic:
        return profile
    updated = dict(basic)
    if updated.get('province') == '广东省':
        updated['province'] = '广东'
    if explicit_subject_type:
        updated.pop('subject_type_inferred', None)
    if not updated.get('subject_type') or updated.get('subject_type_inferred'):
        inferred = infer_guangdong_subject_type(updated)
        if inferred:
            updated.update(subject_type=inferred, subject_type_inferred=True)
        elif updated.pop('subject_type_inferred', False):
            updated.pop('subject_type', None)
    return profile if updated == basic else {**profile, 'basic_info': updated}


def missing_plan_fields(state):
    basic = state.get('profile', {}).get('basic_info', {})
    return [field for field in PLAN_PROFILE_FIELDS if not basic.get(field)]


def require_plan_profile(state):
    missing = missing_plan_fields(state)
    if missing:
        labels = '、'.join(PLAN_PROFILE_FIELDS[field] for field in missing)
        raise ValueError(f'请先补充考生画像中的{labels}，再确认生成志愿表。')


def effective_profile(state):
    profile = deepcopy(state.get('profile', {}))
    constraints = profile.setdefault('constraints', {})
    for memory in state['memories']:
        if not memory.get('confirmed'):
            continue
        if memory['field'] == 'excluded_city':
            cities = constraints.setdefault('excluded_cities', [])
            if city_name(memory['value']) not in {city_name(city) for city in cities}:
                cities.append(memory['value'])
        elif memory['field'] == 'annual_budget_max':
            constraints['annual_budget_max'] = int(memory['value'])
    return profile


def constraint_differences(candidate, profile):
    differences = []
    constraints = profile.get('constraints', {})
    basic = profile.get('basic_info', {})
    city = city_name(candidate.get('city'))
    if city and city in {city_name(excluded) for excluded in constraints.get('excluded_cities', [])}:
        differences.append(f'候选位于{city}，画像已明确排除此城市')
    if basic.get('province') and basic['province'] != candidate.get('province', '广东'):
        differences.append('历史招生省份与考生不一致')
    if basic.get('subject_type') and basic['subject_type'] != candidate.get('subject_type'):
        differences.append('历史科类与考生不一致')
    if constraints.get('accept_sino_foreign') is False and (
            candidate.get('is_sino_foreign') or '中外合作' in candidate.get('enrollment_type', '')):
        differences.append('画像不接受中外合作')
    return differences


def historical_risk(candidate, profile, target_year=None):
    """Describe recent observed ranks, without pretending to predict admission."""
    basic = profile.get('basic_info', {})
    target_year = target_year or basic.get('target_year')
    history = sorted(candidate.get('admission_history', []), key=lambda row: row['year'])
    if target_year:
        history = [row for row in history if row['year'] < target_year]
    window = history[-3:]
    valid = [(row['year'], row['min_rank']) for row in window
             if type(row.get('min_rank')) is int and row['min_rank'] > 0]
    ranks = [rank for _, rank in valid]
    user_rank = basic.get('province_rank')
    comparable = (type(user_rank) is int and user_rank > 0
        and basic.get('province') == candidate.get('province', '广东')
        and basic.get('subject_type') == candidate.get('subject_type'))
    warnings = ['历史位次跨年仅作启发式比较，不是录取概率，不证明当年资格']
    if not comparable:
        warnings.append('缺少有效考生位次/省份/科类，或与候选不一致，不能计算位次差额')
    if len(valid) < 3:
        warnings.append('最近三个记录年份的有效位次不足三年')
    if len(window) > 1 and any(b['year'] - a['year'] != 1 for a, b in zip(window, window[1:])):
        warnings.append('历史年份不连续')
    if target_year and (not window or window[-1]['year'] < target_year - 1):
        warnings.append('缺少目标年度前一年的记录')
    reference = median(ranks) if ranks else None
    return {'candidate_id': candidate['candidate_id'], 'source_id': candidate['source_id'],
        'status': 'ok' if ranks and comparable else 'insufficient_data',
        'method': 'median_of_last_three_recorded_years', 'target_year': target_year,
        'years': [row['year'] for row in window], 'valid_rank_years': [year for year, _ in valid],
        'reference_rank': reference, 'min_rank': min(ranks) if ranks else None,
        'max_rank': max(ranks) if ranks else None,
        'rank_volatility': round(pstdev(ranks), 2) if len(ranks) > 1 else None,
        'rank_trend': _rank_trend(valid),
        'user_rank': user_rank if comparable else None,
        'rank_margin': reference - user_rank if reference is not None and comparable else None,
        'reference_to_user_ratio': round(reference / user_rank, 4) if reference is not None and comparable else None,
        'annual_comparisons': [{'year': year, 'historical_min_rank': rank,
            'rank_margin': rank - user_rank if comparable else None} for year, rank in valid],
        'warnings': warnings}


def candidate_detail(candidate, profile, target_year=None):
    return {**deepcopy(candidate), 'differences': constraint_differences(candidate, profile),
        'unverified': list(UNVERIFIED), 'historical_risk': historical_risk(candidate, profile, target_year)}
