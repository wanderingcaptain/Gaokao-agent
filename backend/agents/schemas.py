"""V2 model-facing contracts. IDs, authorization and versions are server-owned."""
from typing import Annotated, Literal
from contracts.plan_limits import MAX_CHOICES
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Role = Literal['coordinator', 'major_research', 'admissions', 'planner']
MAX_PLAN_REPORT_CANDIDATES = MAX_CHOICES

class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)

    @field_validator('*', mode='after')
    @classmethod
    def meaningful_values(cls, value):
        if isinstance(value, str) and value and not value.strip():
            raise ValueError('文本不能只包含空白')
        if isinstance(value, list):
            if any(isinstance(item, str) and not item.strip() for item in value):
                raise ValueError('列表不能包含空白项')
            if all(isinstance(item, (str, int)) for item in value) and len(value) != len(set(value)):
                raise ValueError('列表不能包含重复项')
        return value

class Search(Input):
    query: str = Field(min_length=2, max_length=300)

class HistoryFilters(Input):
    school: str = Field(default='', max_length=100)
    city: str = Field(default='', max_length=50)
    subject_type: str = Field(default='', max_length=20)
    enrollment_type: str = Field(default='', max_length=50)
    years: list[int] = Field(default_factory=list, max_length=20)
    offset: int = Field(default=0, ge=0, le=100000)

    @field_validator('years')
    @classmethod
    def valid_years(cls, value):
        if any(year < 2000 or year > 2100 for year in value):
            raise ValueError('年份必须在 2000 至 2100 之间')
        return value

class Query(HistoryFilters):
    major: str = Field(default='', max_length=80)
    near_profile_rank: bool = False
    limit: int = Field(default=20, ge=1, le=50)

class HistoryLookup(HistoryFilters):
    model_config = ConfigDict(json_schema_extra={'anyOf': [
        {'required': ['major_names'], 'properties': {'major_names': {'minItems': 1}}},
        {'required': ['school'], 'properties': {'school': {'minLength': 1}}},
    ]})
    major_names: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(
        default_factory=list, max_length=25, description='从录取库名录选择的完整专业名。单个指定专业只填一个，查询相关方向可填多个。')
    school: str = Field(default='', max_length=100, description='原问题明确提到的院校。')
    province: str = Field(default='', max_length=20)

    @model_validator(mode='before')
    @classmethod
    def accept_queued_lookup(cls, value):
        if isinstance(value, dict) and 'major' in value and 'major_names' not in value:
            fields = dict(value)
            major = fields.pop('major')
            return {**fields, 'major_names': [major] if major != '' else []}
        return value

    @model_validator(mode='after')
    def focused_query(self):
        if not self.major_names and not self.school:
            raise ValueError('请提供要查的专业或院校')
        return self

class ProgramResearch(Input):
    school: str = Field(min_length=1, max_length=100)
    major: str = Field(min_length=1, max_length=80)
    province: str = Field(default='', max_length=20)
    subject_type: str = Field(default='', max_length=20)
    course_optional: bool = Field(default=False, description='已授权制表且用户明确允许课程资料后补时为 true。')


class HistoryRankAnalysis(Input):
    school: str = Field(min_length=1, max_length=100, description='院校完整名称')
    major: str = Field(min_length=1, max_length=80, description='专业完整名称')
    target_year: int = Field(ge=2000, le=2100, description='目标填报年份。只使用早于该年的录取记录。')
    province: str = Field(default='', max_length=20)
    subject_type: str = Field(default='', max_length=20)
    enrollment_type: str = Field(default='', max_length=50)

class ListArtifacts(Input):
    role: Literal['coordinator', 'major_research', 'admissions', 'planner', 'reviewer'] | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=50)

class Sources(Input):
    source_ids: list[str] = Field(min_length=1, max_length=20)

class Candidates(Input):
    candidate_ids: list[int] = Field(min_length=1, max_length=10)

    @field_validator('candidate_ids')
    @classmethod
    def positive_ids(cls, value):
        if any(cid < 1 for cid in value):
            raise ValueError('候选编号必须为正整数')
        return value

class Analysis(Candidates):
    target_year: int | None = Field(default=None, ge=2000, le=2100)

class Comparison(Analysis):
    candidate_ids: list[int] = Field(min_length=2, max_length=10)

class Read(Input):
    artifact_id: str = Field(min_length=1)

class Delegate(Input):
    agent: Literal['major_research', 'admissions', 'planner']
    goal: str = Field(min_length=1, max_length=2000)
    artifact_ids: list[str] = Field(default_factory=list, max_length=10)
    review_id: str | None = Field(default=None, min_length=1, max_length=100)
    background: bool = False


class WaitTasks(Input):
    subtask_ids: list[str] = Field(min_length=1, max_length=3)
    mode: Literal['any', 'all'] = 'all'

class Report(Input):
    candidate_ids: list[int] = Field(default_factory=list, max_length=MAX_PLAN_REPORT_CANDIDATES)
    findings: str = Field(min_length=1, max_length=12000)
    source_ids: list[str] = Field(default_factory=list, max_length=60)
    missing: list[str] = Field(default_factory=list, max_length=30)

class PlanAdmissionsReport(Report):
    # An overlong proposal is accepted here so the server can shortlist it.
    candidate_ids: list[int] = Field(default_factory=list)

    @field_validator('candidate_ids', mode='before')
    @classmethod
    def deduplicate_candidate_ids(cls, value):
        if isinstance(value, list) and all(type(cid) is int for cid in value):
            return list(dict.fromkeys(value))
        return value

class Row(Input):
    candidate_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)
    tradeoffs: str = Field(min_length=1, max_length=2000)
    source_ids: list[str] = Field(default_factory=list, max_length=20)

class PlanBatch(Input):
    rows: list[Row] = Field(min_length=1, max_length=10)

class TierRules(Input):
    steady_from: float = Field(allow_inf_nan=False)
    safe_from: float = Field(allow_inf_nan=False)

    @model_validator(mode='after')
    def ordered(self):
        if self.safe_from <= self.steady_from:
            raise ValueError('保档起点必须大于稳档起点')
        return self

class Plan(Input):
    tier_rules: TierRules | None = None
    rows: list[Row] = Field(default_factory=list, max_length=MAX_CHOICES)
    strategy: str = Field(min_length=1, max_length=4000)
    target_year: int | None = Field(default=None, ge=2000, le=2100)
    base_plan_id: str | None = Field(default=None, min_length=1, max_length=100)


class PortfolioPick(Input):
    candidate_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=160, description='简述选择这个院校专业的具体理由')


class PortfolioSubmission(Input):
    strategy: str = Field(min_length=1, max_length=1000, description='具体说明院校、专业取舍和排序依据')
    rows: list[PortfolioPick] = Field(max_length=MAX_CHOICES)


class PortfolioChange(PortfolioPick):
    position: int = Field(ge=1, le=MAX_CHOICES, description='上轮草案中的志愿序号，从 1 开始')


class PortfolioRevision(Input):
    strategy: str = Field(min_length=1, max_length=1000)
    changes: list[PortfolioChange] = Field(max_length=MAX_CHOICES, description='只需修正编排依据时传空数组')


def portfolio_tool(candidate_ids, target, *, revising=False):
    parameters = PortfolioSubmission.model_json_schema()
    parameters['properties']['rows'].update(minItems=target, maxItems=target,
        description=f'你的最终志愿顺序。恰好 {target} 项，编号不能重复。')
    parameters['$defs']['PortfolioPick']['properties']['candidate_id']['enum'] = [int(cid) for cid in candidate_ids]
    description = '提交完整有序方案。只保存审核通过的版本。'
    if revising:
        revision = PortfolioRevision.model_json_schema()
        parameters['$defs'].update(revision['$defs'])
        parameters['$defs']['PortfolioChange']['properties']['position']['maximum'] = target
        parameters['properties']['changes'] = revision['properties']['changes']
        parameters['required'].remove('rows')
        description = ('优先提交 changes，只替换上轮草案中指定位置的志愿，其余原样保留。'
                       '需要整表重排时改传完整 rows。两者只能传一个，均需更新 strategy。')
    return {'type': 'function', 'function': {'name': 'submit_plan', 'parameters': parameters,
        'description': description}}


class PlanCandidateName(Input):
    school: str = Field(min_length=1, max_length=100)
    major: str = Field(min_length=1, max_length=80)
    enrollment_type: str = Field(default='', max_length=50)


class SubjectPrecheck(Input):
    majors: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(min_length=1, max_length=12,
        description='用户本轮要求报考的全部本科专业名或方向。逐项填写，保留同时提到的其他方向。')


MajorNames = list[Annotated[str, Field(min_length=1, max_length=80)]]
CityNames = list[Annotated[str, Field(min_length=1, max_length=50)]]


class PlanScope(Input):
    majors: MajorNames = Field(default_factory=list, max_length=25,
        description='整表限定的专业名称或方向。计算机相关填计算机类，仅计算机科学与技术填完整专业名。')
    cities: CityNames = Field(default_factory=list, max_length=20, description='明确只接受的院校城市')
    excluded_majors: MajorNames = Field(default_factory=list, max_length=25)
    excluded_cities: CityNames = Field(default_factory=list, max_length=20)
    preferred_majors: MajorNames = Field(default_factory=list, max_length=25, description='仅优先考虑，不限于此')
    preferred_cities: CityNames = Field(default_factory=list, max_length=20)


class PlanFilter(Input):
    positions: list[Annotated[int, Field(ge=1, le=MAX_CHOICES)]] = Field(default_factory=list, max_length=MAX_CHOICES)
    city: str = Field(default='', max_length=50)
    school: str = Field(default='', max_length=100)
    major: str = Field(default='', max_length=80)


class RemoveChoices(PlanFilter):
    @model_validator(mode='after')
    def require_filter(self):
        if not (self.positions or self.city or self.school or self.major):
            raise ValueError('请选择志愿序号、城市、院校或专业')
        return self


class ReplaceChoices(RemoveChoices):
    new_city: str = Field(default='', max_length=50)
    new_major: str = Field(default='', max_length=80)
    new_school: str = Field(default='', max_length=100)


class IncreaseMajor(Input):
    major: str = Field(min_length=1, max_length=80)
    count: int = Field(default=1, ge=1, le=MAX_CHOICES)
    city: str = Field(default='', max_length=50)


class MajorQuestion(Input):
    major: str = Field(min_length=1, max_length=80)


class MoveChoice(Input):
    position: int = Field(ge=1, le=MAX_CHOICES)
    new_position: int = Field(ge=1, le=MAX_CHOICES)


class Confirmation(PlanScope):
    text: str = Field(min_length=1, max_length=12000)
    candidate_ids: list[Annotated[int, Field(ge=1)]] = Field(default_factory=list, max_length=10,
        description='用户明确指定且已查到的候选编号。')
    candidate_names: list[PlanCandidateName] = Field(default_factory=list, max_length=10,
        description='用户明确指定但尚无候选编号的院校及完整专业名。')
    needs_research: bool = Field(default=False, description='用户明确要求制表前补充调查时为 true。')

    @model_validator(mode='after')
    def one_candidate_format(self):
        if self.candidate_ids and self.candidate_names:
            raise ValueError('候选编号与名称请选一种方式提交')
        return self

class Memory(Input):
    kind: Literal['soft', 'hard']
    field: Literal['interest', 'career_goal', 'learning_preference', 'excluded_city', 'annual_budget_max']
    value: str = Field(min_length=1, max_length=300)
    quote: str = Field(min_length=1, max_length=500)


def normalize_subjects(value):
    allowed = {'物理', '历史', '化学', '生物', '地理', '政治', '思想政治'}
    normalized = [subject.replace('思想政治', '政治') for subject in value]
    if len(set(normalized)) != len(normalized) or any(subject not in allowed for subject in value):
        raise ValueError('选科必须是无重复的有效科目')
    return normalized


class ProfileUpdate(Input):
    quote: str = Field(min_length=1, max_length=500)
    province: str | None = Field(default=None, min_length=1, max_length=20)
    subject_type: Literal['物理类', '历史类', '理科', '文科'] | None = None
    province_rank: int | None = Field(default=None, ge=1, le=10000000)
    gaokao_score: int | None = Field(default=None, ge=0, le=900)
    target_year: int | None = Field(default=None, ge=2000, le=2100)
    selected_subjects: list[str] | None = Field(default=None, min_length=1, max_length=6)

    @field_validator('selected_subjects')
    @classmethod
    def subjects(cls, value):
        return normalize_subjects(value) if value is not None else None

    @model_validator(mode='after')
    def has_changes(self):
        if not self.model_dump(exclude_none=True, exclude={'quote'}):
            raise ValueError('请提供至少一项明确的考生条件')
        return self


EDIT_TOOLS = {
    'add_plan_choice': PlanCandidateName, 'remove_plan_choices': RemoveChoices,
    'replace_plan_choices': ReplaceChoices, 'increase_plan_major': IncreaseMajor,
    'move_plan_choice': MoveChoice, 'fill_plan_vacancies': Input,
}
PLAN_TOOLS = {**EDIT_TOOLS, 'list_plan_choices': PlanFilter, 'explain_plan_major': MajorQuestion}

SCHEMAS = {**PLAN_TOOLS, 'get_profile': Input, 'update_profile': ProfileUpdate, 'list_artifacts': ListArtifacts,
    'read_sources': Sources, 'get_candidate_details': Candidates,
    'analyze_historical_risk': Analysis, 'compare_candidates': Comparison, 'validate_plan': Plan,
    'search_sources': Search, 'query_candidates': Query, 'lookup_admission_history': HistoryLookup,
    'analyze_admission_history': HistoryRankAnalysis, 'research_program': ProgramResearch,
    'read_artifact': Read, 'delegate_task': Delegate, 'wait_tasks': WaitTasks, 'precheck_major_subjects': SubjectPrecheck, 'submit_report': Report,
    'stage_plan_rows': PlanBatch, 'submit_plan': Plan, 'request_confirmation': Confirmation,
    'propose_memory': Memory}
PERMISSIONS = {
    'coordinator': {'precheck_major_subjects', 'delegate_task', 'wait_tasks', 'read_artifact', 'request_confirmation', 'propose_memory',
                    'update_profile', 'search_sources', 'research_program', 'lookup_admission_history', 'analyze_admission_history'},
    'major_research': {'search_sources', 'read_artifact', 'submit_report'},
    'admissions': {'search_sources', 'query_candidates', 'read_artifact', 'submit_report'},
    'planner': {'read_artifact', 'submit_report', 'submit_plan'},
}
for _role, _permissions in PERMISSIONS.items():
    _permissions.update({'get_profile', 'list_artifacts', 'read_sources'})
    if _role != 'major_research':
        _permissions.update({'get_candidate_details', 'analyze_historical_risk', 'compare_candidates'})
PERMISSIONS['planner'].update({'validate_plan', 'stage_plan_rows'})
for _role in ('coordinator', 'planner'):
    PERMISSIONS[_role].update(PLAN_TOOLS)

DESCRIPTIONS = {
    'list_plan_choices': '只读本对话最新版志愿表。可按从1开始的序号、城市、学校或专业筛选，多个条件取交集。',
    'explain_plan_major': '回答志愿表为什么没有某专业。核对当前表、范围、历史库和考生条件。只读，直接交付。',
    'add_plan_choice': '向最新版志愿表增加一个明确指定的院校及专业。使用完整名称。满表时预览调出项，确认后保存。',
    'remove_plan_choices': '删除最新版中符合条件的全部志愿。按序号用 positions 数组，城市用 city，多个条件取交集。只预览，确认后保存。',
    'replace_plan_choices': '批量替换选中行。原条件用 city、school、major、positions，新要求用 new_city、new_school、new_major。不传新要求时自动找原筛选范围外的替代项。确认后保存。',
    'increase_plan_major': '增加指定专业的志愿数量，count 为新增条数，可限制城市。满表时预览调出项，确认后保存。',
    'move_plan_choice': '将指定序号的志愿移到新位置，序号从1开始。确认后保存。',
    'fill_plan_vacancies': '按原专业与地域范围补齐空位，保留现有志愿，确认后保存。',
    'get_profile': '读取当前画像、已确认记忆、版本、志愿表授权状态与缺失信息。',
    'update_profile': '保存考生本轮明确提供或更正的省份、科类、位次、总分、年份或选科。quote 必须逐字引用本轮用户原话，只提交其中明确给出的字段。',
    'list_artifacts': '分页列出当前画像版本的研究产物及测试表；支持按角色过滤。',
    'read_sources': '读取已查询且适用于当前画像版本的来源原始摘要或本地历史记录。',
    'get_candidate_details': '读取本会话已经查询的候选事实、历史数据和硬约束差异；不发起新调查。',
    'analyze_historical_risk': '按当前画像位次分析最近三个有数据年份的历史位次、中位数、波动及差额。不是概率；可指定目标年排除该年及之后数据。',
    'compare_candidates': '对比已查询候选的学校专业、城市、约束差异和历史位次；保持输入顺序，不替用户选定。',
    'stage_plan_rows': '暂存本任务的有序候选行，每批最多10条。相同编号更新原行。最终用 submit_plan 省略 rows 提交。',
    'validate_plan': '预检草案的候选、已读来源、版本、重复项、硬约束和修订引用，返回可修正错误，不保存方案。',
    'search_sources': '检索公开资料，直接返回来源链接、摘要与可信度。单个学校或专业的学费、学制、校区等公开事实由主 Agent 使用。优先查官网；不得发送个人身份信息。',
    'query_candidates': '按考生省份查询数据库覆盖年份的专业历史录取。目标年度报考资格仍需核实。',
    'lookup_admission_history': '只列历年录取记录时使用。至少传 major_names 或 school，只有省份不可查询。major_names 填库内完整名称数组，例如 {"province":"广东","major_names":["计算机科学与技术","软件工程"]}，后端逐项精确匹配。未指定年份时留空。工具成功即交付一页并结束本轮。',
    'analyze_admission_history': '查指定院校专业并计算目标年前最近三个有录取记录年份的最低位次中位数。必填 school、major、target_year，目标年及之后的记录不参与计算。直接交付年份、位次、中位数及历史来源。',
    'read_artifact': '按编号读取本会话当前画像版本的完整研究报告或测试表。',
    'research_program': '同时调查同一院校专业的课程和历史录取。一次启动两个有来源的独立报告，已授权时按依赖制表。',
    'delegate_task': '按具体目标委派专业子 Agent。background=true 立即返回任务编号，结果通过 wait_tasks 取得。artifact_ids 只填已有产物。只有委派 planner 生成或更新志愿表需要用户确认。',
    'wait_tasks': '等待指定子任务。any 等任一已有结果，all 等全部。返回完成结果和仍在运行的任务；只等待下一步依赖的任务。',
    'submit_report': '结束本次专业研究，保存结构化结论、实际来源引用和未知项；不能编造来源编号。',
    'submit_plan': '按输入顺序保存测试志愿草稿；校验候选及引用，隔离明确不符合条件者，不代表正式填报资格。',
    'precheck_major_subjects': '按当前画像预检多个本科专业方向，返回官方案例的科目、缺项和来源。仅适用于广东2027年。',
    'request_confirmation': '用户明确要求制表且画像四项齐全时发出授权卡。明确限定院校专业时，必须传齐 candidate_ids 或 candidate_names；多所院校共用一个专业时逐校传 school 和 major。text 只能简述制表范围。按已有硬约束筛选无需补查，用户明确要求先调查才传 needs_research=true。缺画像先追问。',
    'propose_memory': '引用本轮原话记录明确软偏好并提示；硬约束只创建待用户确认的提案。',
}

def tool_definitions(role: Role):
    return [{'type': 'function', 'function': {'name': name,
        'description': DESCRIPTIONS[name], 'parameters': SCHEMAS[name].model_json_schema()}}
        for name in sorted(PERMISSIONS[role])]


def scoped_plan_tool(candidate_ids):
    parameters = Plan.model_json_schema()
    rows = parameters['properties']['rows']
    rows.update(minItems=len(candidate_ids), maxItems=len(candidate_ids),
                description='按草案顺序提交全部已确认的候选，每个编号仅出现一次。')
    parameters['required'].append('rows')
    for field in ('target_year', 'base_plan_id'):
        parameters['properties'].pop(field)
    row = parameters['$defs']['Row']['properties']
    row.pop('source_ids')
    row['candidate_id']['enum'] = [int(cid) for cid in candidate_ids]
    return {'type': 'function', 'function': {'name': 'submit_plan', 'parameters': parameters,
        'description': '提交首次志愿方案。必须传 rows，每个已确认候选各填一行。历史来源和年份由后端补齐。'}}
