"""V2 model-facing contracts. IDs, authorization and versions are server-owned."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Role = Literal['coordinator', 'major_research', 'admissions', 'planner']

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

class Query(Input):
    major: str = Field(default='', max_length=80)
    school: str = Field(default='', max_length=100)
    city: str = Field(default='', max_length=50)
    subject_type: str = Field(default='', max_length=20)
    enrollment_type: str = Field(default='', max_length=50)
    years: list[int] = Field(default_factory=list, max_length=20)
    offset: int = Field(default=0, ge=0, le=100000)
    limit: int = Field(default=20, ge=1, le=50)

    @field_validator('years')
    @classmethod
    def valid_years(cls, value):
        if any(year < 2000 or year > 2100 for year in value):
            raise ValueError('年份必须在 2000 至 2100 之间')
        return value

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
    findings: str = Field(min_length=1, max_length=12000)
    source_ids: list[str] = Field(default_factory=list, max_length=60)
    missing: list[str] = Field(default_factory=list, max_length=30)

class Row(Input):
    candidate_id: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=2000)
    tradeoffs: str = Field(min_length=1, max_length=2000)
    source_ids: list[str] = Field(min_length=1, max_length=20)

class Plan(Input):
    rows: list[Row] = Field(min_length=1, max_length=45)
    strategy: str = Field(min_length=1, max_length=4000)
    target_year: int | None = Field(default=None, ge=2000, le=2100)
    base_plan_id: str | None = Field(default=None, min_length=1, max_length=100)

class Confirmation(Input):
    text: str = Field(min_length=1, max_length=12000)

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


SCHEMAS = {'get_profile': Input, 'update_profile': ProfileUpdate, 'list_artifacts': ListArtifacts,
    'read_sources': Sources, 'get_candidate_details': Candidates,
    'analyze_historical_risk': Analysis, 'compare_candidates': Comparison, 'validate_plan': Plan,
    'search_sources': Search, 'query_candidates': Query,
    'read_artifact': Read, 'delegate_task': Delegate, 'wait_tasks': WaitTasks, 'submit_report': Report,
    'submit_plan': Plan, 'request_confirmation': Confirmation,
    'propose_memory': Memory}
PERMISSIONS = {
    'coordinator': {'delegate_task', 'wait_tasks', 'read_artifact', 'request_confirmation', 'propose_memory', 'update_profile', 'search_sources'},
    'major_research': {'search_sources', 'read_artifact', 'submit_report'},
    'admissions': {'search_sources', 'query_candidates', 'read_artifact', 'submit_report'},
    'planner': {'read_artifact', 'submit_report', 'submit_plan'},
}
for _role, _permissions in PERMISSIONS.items():
    _permissions.update({'get_profile', 'list_artifacts', 'read_sources'})
    if _role != 'major_research':
        _permissions.update({'get_candidate_details', 'analyze_historical_risk', 'compare_candidates'})
PERMISSIONS['planner'].add('validate_plan')

DESCRIPTIONS = {
    'get_profile': '读取当前画像、已确认记忆、版本、志愿表授权状态与缺失信息。',
    'update_profile': '保存考生本轮明确提供或更正的省份、科类、位次、总分、年份或选科。quote 必须逐字引用本轮用户原话，只提交其中明确给出的字段。',
    'list_artifacts': '分页列出当前画像版本的研究产物及测试表；支持按角色过滤。',
    'read_sources': '读取已查询且适用于当前画像版本的来源原始摘要或本地历史记录。',
    'get_candidate_details': '读取本会话已经查询的候选事实、历史数据和硬约束差异；不发起新调查。',
    'analyze_historical_risk': '按当前画像位次分析最近三个有数据年份的历史位次、中位数、波动及差额。不是概率；可指定目标年排除该年及之后数据。',
    'compare_candidates': '对比已查询候选的学校专业、城市、约束差异和历史位次；保持输入顺序，不替用户选定。',
    'validate_plan': '预检草案的候选、已读来源、版本、重复项、硬约束和修订引用，返回可修正错误，不保存方案。',
    'search_sources': '检索公开资料，直接返回来源链接、摘要与可信度。单个学校或专业的学费、学制、校区等公开事实由主 Agent 使用。优先查官网；不得发送个人身份信息。',
    'query_candidates': '按考生省份查询数据库覆盖年份的专业历史录取。目标年度报考资格仍需核实。',
    'read_artifact': '按编号读取本会话当前画像版本的完整研究报告或测试表。',
    'delegate_task': '按具体目标委派专业子 Agent。background=true 立即返回任务编号，结果通过 wait_tasks 取得。artifact_ids 只填已有产物。只有委派 planner 生成或更新志愿表需要用户确认。',
    'wait_tasks': '等待指定子任务。any 等任一已有结果，all 等全部。返回完成结果和仍在运行的任务；只等待下一步依赖的任务。',
    'submit_report': '结束本次专业研究，保存结构化结论、实际来源引用和未知项；不能编造来源编号。',
    'submit_plan': '按输入顺序保存测试志愿草稿；校验候选及引用，隔离明确不符合条件者，不代表正式填报资格。',
    'request_confirmation': '仅在用户明确要求生成或更新志愿表时调用。text 写明要生成或更新的表格范围；院校调查、历史录取和公开资料查询可直接执行。',
    'propose_memory': '引用本轮原话记录明确软偏好并提示；硬约束只创建待用户确认的提案。',
}

def tool_definitions(role: Role):
    return [{'type': 'function', 'function': {'name': name,
        'description': DESCRIPTIONS[name], 'parameters': SCHEMAS[name].model_json_schema()}}
        for name in sorted(PERMISSIONS[role])]
