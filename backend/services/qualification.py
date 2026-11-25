"""Annual qualification checks. Missing evidence and conflicting policies stay explicit."""
import json
from sqlalchemy import select
from database.models import AdmissionPolicy, SessionLocal
from contracts.admissions import AdmissionPolicyInput
from contracts.storage import digest

SCOPE_KEYS = ('university_id', 'major_name', 'enrollment_type', 'province', 'subject_type', 'target_year')
POLICY_FIELDS = {'required_subjects': '选科要求', 'enrollment_count': '招生计划', 'annual_tuition': '学费',
                 'annual_total_cost': '年度总费用', 'campus': '校区', 'other_requirements': '其他报考要求'}


# Reference entries from the 2027 Guangdong catalogue and published university notices.
# They support an early warning. Candidate eligibility still uses reviewed, scoped policies.
STU_SUBJECTS_URL = 'https://info.stu.edu.cn/info/1239/3294.htm'
GD_SUBJECTS_URL = 'https://www.eeagd.edu.cn/xkcx2027/'
SDUST_SUBJECTS_URL = 'https://zs.sdust.edu.cn/__local/C/98/3A/57A9F4C6804F4F541F10F90BDEC_FE899D83_26628.pdf'
SUBJECT_EXAMPLES = {
    **{major: ('汕头大学', ('物理', '化学'), STU_SUBJECTS_URL) for major in (
        '计算机科学与技术', '数据科学与大数据技术', '电子信息工程', '通信工程', '光电信息科学与工程',
        '机械设计制造及其自动化', '智能制造工程', '土木工程', '材料科学与工程', '环境工程',
        '临床医学', '口腔医学', '预防医学', '药学', '护理学', '数学与应用数学', '应用化学',
    )},
    '建筑学': ('汕头大学', ('物理',), STU_SUBJECTS_URL),
    **{major: ('山东科技大学', ('物理', '化学'), SDUST_SUBJECTS_URL)
       for major in ('化学工程与工艺', '测绘工程')},
    '思想政治教育': ('华中师范大学', ('政治',), 'https://zs.ccnu.edu.cn/info/1007/8763.htm'),
}
SUBJECT_DIRECTION_EXAMPLES = {
    '计算机': '计算机科学与技术', '计算机类': '计算机科学与技术', '计算机相关': '计算机科学与技术',
    '电子信息': '电子信息工程', '电子信息类': '电子信息工程',
    '机械': '机械设计制造及其自动化', '机械类': '机械设计制造及其自动化',
    '土木': '土木工程', '土木类': '土木工程', '材料': '材料科学与工程', '材料类': '材料科学与工程',
    '化工': '化学工程与工艺', '化工类': '化学工程与工艺',
    '化工与制药类': '化学工程与工艺', '测绘': '测绘工程', '测绘类': '测绘工程',
    '临床': '临床医学', '临床医学类': '临床医学', '口腔': '口腔医学', '口腔医学类': '口腔医学',
    '医学相关': '医学', '中医学类': '中医学',
    '环境': '环境工程', '环境类': '环境工程', '护理': '护理学', '护理类': '护理学',
}
# These directions need a school-specific check before pausing the plan.
SUBJECT_DIRECTION_NOTES = {
    '医学': '请明确是临床、口腔、护理、中医学还是其他专业，各自需要查对应院校的选科。',
    '医学类': '请明确是临床、口腔、护理、中医学还是其他专业，各自需要查对应院校的选科。',
    '中医': '中医学须按目标院校、招生专业和年份核对选科。',
    '中医学': '中医学须按目标院校、招生专业和年份核对选科。',
    '护理学': '护理学的首选科目和再选要求可能随学校变化，需要核对目标院校。',
}


def supports_subject_precheck(basic):
    return (basic.get('province') == '广东' and basic.get('target_year') == 2027
            and basic.get('subject_type') in ('历史类', '物理类'))


def subject_requirements_preview(basic, majors):
    track = basic['subject_type']
    first = {'历史类': '历史', '物理类': '物理'}[track]
    subjects = {s.replace('思想政治', '政治').replace('生物学', '生物')
                for s in (basic.get('selected_subjects') or [])}
    secondary = subjects & {'化学', '生物', '政治', '地理'}
    selected = {first, *secondary}
    checked = []
    for name in majors:
        example = SUBJECT_DIRECTION_EXAMPLES.get(name, name)
        note = SUBJECT_DIRECTION_NOTES.get(example)
        if example not in SUBJECT_EXAMPLES:
            checked.append({'major': name, 'status': 'needs_catalogue', 'note': note})
            continue
        school, required, url = SUBJECT_EXAMPLES[example]
        missing = [s for s in required if s not in selected and (s in ('物理', '历史') or len(secondary) == 2)]
        unknown = [s for s in required if s not in selected and s not in missing]
        status = 'example_conflict' if missing else 'incomplete_subjects' if unknown else 'example_subjects_match'
        checked.append({'major': name, 'example_major': example, 'school': school, 'required': list(required),
                        'source_url': url, 'missing': missing, 'unknown': unknown, 'status': status, 'note': note})

    pause_planning = all(item['status'] == 'example_conflict' and not item['note'] for item in checked)
    lines = [f'按你的广东 2027 年{track}画像，先核对普通本科的选科条件。']
    for item in checked:
        if 'school' not in item:
            lines.append(f"- **{item['major']}**。{item['note'] or '需要核对目标院校的选科目录。'}")
            continue
        summary = f"{item['school']}的{item['example_major']}在已公布的选科资料中要求{'、'.join(item['required'])}。"
        if item['missing']:
            summary += f"按当前画像缺少{'、'.join(item['missing'])}。"
        if item['unknown']:
            summary += f"还需确认是否选了{'、'.join(item['unknown'])}。"
        if item['status'] == 'example_subjects_match':
            summary += '当前选科与这个样例的科目要求相符。'
        if item['note']:
            summary += item['note']
        lines.append(f"- **{item['major']}**。{summary}[院校选科来源]({item['source_url']})")
    lines.append('这些样例用于提示选科门槛。具体院校专业和招生计划以当年正式目录为准。'
                 f'[广东省教育考试院选科查询]({GD_SUBJECTS_URL})')
    if pause_planning:
        lines.append('如果你希望继续，可以指定学校核查是否有符合当前选科的招生专业，或说明是否接受其他方向。')
    return {'ok': True, 'checks': checked, 'pause_planning': pause_planning, 'text': '\n\n'.join(lines)}


def import_policies(db, payloads):
    policies = [AdmissionPolicyInput.model_validate(p) for p in payloads]
    by_id = {p.policy_id: p for p in policies}
    if len(by_id) != len(policies):
        raise ValueError('规则编号重复')
    for policy in policies:
        body = policy.model_dump()
        existing = db.get(AdmissionPolicy, policy.policy_id)
        if existing and json.loads(existing.body_json) != body:
            raise ValueError('规则编号已存在且内容不同，请使用新编号和 supersedes')
        for old_id in policy.supersedes:
            old = by_id.get(old_id)
            if old is None:
                row = db.get(AdmissionPolicy, old_id)
                old = AdmissionPolicyInput.model_validate_json(row.body_json) if row else None
            if old is None or old_id == policy.policy_id or any(getattr(old, k) != getattr(policy, k) for k in SCOPE_KEYS):
                raise ValueError('替代规则不存在、引用自身或适用范围不同')
    # Reject cycles across both newly imported and existing policy versions.
    def visit(pid, stack):
        if pid in stack:
            raise ValueError('替代规则存在循环')
        policy = by_id.get(pid)
        if policy is None:
            row = db.get(AdmissionPolicy, pid)
            policy = AdmissionPolicyInput.model_validate_json(row.body_json) if row else None
        for parent in policy.supersedes if policy else []:
            visit(parent, stack | {pid})
    for pid in by_id:
        visit(pid, set())
    for policy in policies:
        if db.get(AdmissionPolicy, policy.policy_id) is None:
            body = policy.model_dump()
            db.add(AdmissionPolicy(id=policy.policy_id, **{k: body[k] for k in SCOPE_KEYS},
                body_json=json.dumps(body, ensure_ascii=False)))
    return len(policies)


def lookup_policies(candidate, target_year):
    if not target_year:
        return []
    with SessionLocal() as db:
        return [json.loads(row.body_json) for row in db.scalars(select(AdmissionPolicy).where(
            AdmissionPolicy.university_id == candidate['university_id'],
            AdmissionPolicy.major_name == candidate['major_name'],
            AdmissionPolicy.enrollment_type == candidate['enrollment_type'],
            AdmissionPolicy.province == candidate.get('province', '广东'),
            AdmissionPolicy.subject_type == candidate['subject_type'],
            AdmissionPolicy.target_year == target_year))]


def assess(candidate, profile, target_year, policies):
    basic, constraints = profile.get('basic_info', {}), profile.get('constraints', {})
    target_year = target_year or basic.get('target_year')
    expected = {**candidate, 'province': candidate.get('province', '广东'), 'target_year': target_year}
    matched = [p for p in policies if p.get('reviewed') and all(p.get(k) == expected.get(k) for k in SCOPE_KEYS)]
    superseded = {pid for p in matched for pid in p.get('supersedes', [])}
    active = [p for p in matched if p['policy_id'] not in superseded]
    result = {'status': 'unknown', 'target_year': target_year, 'policy_ids': [p['policy_id'] for p in active],
        'sources': [{'policy_id': p['policy_id'], 'url': p['source_url'], 'title': p['source_title'],
                     'reviewed_by': p['reviewed_by']} for p in active],
        'data_version': digest(active), 'checks': [], 'missing': [], 'differences': [],
        'rule_snapshots': active,
        'scope': '仅检查已建模条件，不能代替官方报考资格审核'}
    if not target_year or not active:
        result['missing'] = ['目标年度未明确' if not target_year else '缺少适用年度且经过核实的招生规则']
        return result
    # Multiple groups need an explicit enrollment-unit mapping; don't choose one by name.
    group_codes = {p.get('group_code') for p in active}
    if len(group_codes) > 1:
        result['missing'] = ['同专业有多个专业组，需明确目标招生单位']
        return result
    if len({digest({field: p.get(field) for field in POLICY_FIELDS}) for p in active}) > 1:
        conflicts = [{'field': field, 'label': label, 'claims': [
            {'value': p.get(field), 'policy_id': p['policy_id'], 'source_url': p['source_url']} for p in active]}
            for field, label in POLICY_FIELDS.items() if len({digest(p.get(field)) for p in active}) > 1]
        result.update(status='conflicting', missing=['同一招生单位的已核实规则存在冲突'],
                      group_code=active[0].get('group_code'), conflicts=conflicts)
        return result
    rule = active[0]
    for key in ('province', 'subject_type'):
        if not basic.get(key):
            result['missing'].append('缺少考生' + key)
        elif basic[key] != rule[key]:
            result['differences'].append('考生省份或科类与招生规则不符')
    required = rule.get('required_subjects')
    selected = basic.get('selected_subjects')
    selected_subjects = {s.replace('思想政治', '政治') for s in (selected or [])}
    if required is None:
        result['missing'].append('具体选科要求尚未核实')
    elif required and not selected:
        result['missing'].append('缺少考生实际选科')
    elif missing_subjects := [s for s in required if s.replace('思想政治', '政治') not in selected_subjects]:
        result['differences'].append('考生缺少必选科目' + '、'.join(missing_subjects))
    else:
        result['checks'].append('已核对必选科目')
    if not rule.get('group_code'):
        result['missing'].append('缺少专业组代码')
    if rule.get('enrollment_count') is None:
        result['missing'].append('目标年度招生计划未核实')
    elif rule['enrollment_count'] == 0:
        result['differences'].append('该招生单位当年计划为零')
    else:
        result['checks'].append('目标年度存在招生计划')
    budget = constraints.get('annual_budget_max')
    total, tuition = rule.get('annual_total_cost'), rule.get('annual_tuition')
    if budget is not None and (total is not None and total > budget or tuition is not None and tuition > budget):
        label, amount = ('年度总费用', total) if total is not None and total > budget else ('年度学费', tuition)
        result['differences'].append(f'已核实{label} {amount:,} 元，超过年度预算 {budget:,} 元')
    elif budget is not None and total is None:
        result['missing'].append('学费之外费用未核实，无法确认年度总预算')
    elif budget is None:
        result['missing'].append('未明确年度预算')
    else:
        result['checks'].append('已核实年度总费用不超过预算')
    if rule.get('other_requirements'):
        result['missing'].extend('需人工核实：' + r for r in rule['other_requirements'])
    result.update(group_code=rule.get('group_code'), annual_tuition=tuition, annual_total_cost=total,
        enrollment_count=rule.get('enrollment_count'), campus=rule.get('campus'))
    result['status'] = 'ineligible' if result['differences'] else 'unknown' if result['missing'] else 'eligible'
    return result
