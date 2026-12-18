"""Authenticated v2 conversations, durable submissions and replayable event streams."""
from collections import defaultdict, deque
import asyncio
import json
import os
import time
from uuid import NAMESPACE_URL, uuid4, uuid5
from fastapi import APIRouter, Depends, HTTPException, Query, Header, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from typing import Literal
from sqlalchemy import select, update, func
from database.models import (AdmissionRecord, ConversationSettings, MultiAgentSession,
    SessionLocal, User, UserProfile, AgentRun, ArtifactRecord, SourceRecord, RunEvent, RunStep, UserKnowledge)
from services.auth_service import get_current_user
from services.personal_model import PERSISTENT, personal_settings, save_personal
from services.run_store import encode, load_state, save_state, public_run, event, record_outcome, TERMINAL
from services.run_worker import RunWorker
from services import debug_trace, knowledge
from agents.runtime import MultiAgentRuntime, RUN_TIMEOUT_SECONDS, is_plan_request, new_state
from agents.schemas import normalize_subjects
from agents.research import query_history
from providers.client import CHAT_PROVIDERS, ChatProvider, ModelSettings
from tools.risk import city_name
from tools.planning import missing_plan_fields, normalize_gaokao_profile, require_plan_profile

router = APIRouter(prefix='/api/v2/agent', tags=['multi-agent'])
_workers = {}


class Input(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)


class Create(Input):
    profile_uuid: str | None = None
    request_id: str | None = Field(default=None, min_length=1, max_length=100)


class ConversationEdit(Input):
    title: str | None = Field(default=None, min_length=1, max_length=80)
    archived: bool | None = None


class Message(Input):
    request_id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=4000)
    confirmed_ids: list[str] = Field(default_factory=list, max_length=10)
    history_candidate_id: int | None = Field(default=None, gt=0)
    history_plan: Literal[True] | None = None
    model_provider: ChatProvider | None = None


class MemoryEdit(Input):
    value: str = Field(min_length=1, max_length=300)


class Basic(Input):
    province: str = Field(min_length=1, max_length=20)
    subject_type: Literal['物理类', '历史类', '理科', '文科'] | None = None
    province_rank: int | None = Field(default=None, ge=1, le=10000000)
    gaokao_score: int | None = Field(default=None, ge=0, le=900)
    target_year: int = Field(ge=2000, le=2100)
    selected_subjects: list[str] = Field(default_factory=list, max_length=6)

    @field_validator('selected_subjects')
    @classmethod
    def subjects(cls, value):
        return normalize_subjects(value)


class Constraints(Input):
    excluded_cities: list[str] = Field(default_factory=list, max_length=50)
    annual_budget_max: int | None = Field(default=None, ge=0, le=10000000)
    accept_sino_foreign: bool = False
    preferred_cities: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode='after')
    def consistent_cities(self):
        if {city_name(city) for city in self.preferred_cities} & {city_name(city) for city in self.excluded_cities}:
            raise ValueError('偏好城市与排除城市不能重叠')
        return self


class ProfileEdit(Input):
    basic_info: Basic
    constraints: Constraints


def owned(db, sid, uid):
    row = db.get(MultiAgentSession, sid)
    if not row or row.user_id != uid:
        raise HTTPException(404, '会话不存在')
    return row


def owned_run(db, rid, uid):
    row = db.get(AgentRun, rid)
    if not row or row.user_id != uid:
        raise HTTPException(404, '任务不存在')
    return row


def user_write_lock(db, uid):
    knowledge.knowledge(db, uid)
    db.execute(update(UserKnowledge).where(UserKnowledge.user_id == uid).values(revision=UserKnowledge.revision))


def require_idle(db, uid):
    if db.scalar(select(AgentRun.id).where(AgentRun.user_id == uid, AgentRun.status.in_(['queued', 'running'])).limit(1)):
        raise HTTPException(409, '当前有任务执行中，请完成或取消后再修改条件或发起新任务')


def ensure_worker():
    if os.getenv('AGENT_EMBEDDED_WORKER', 'true').lower() != 'true':
        return
    loop = asyncio.get_running_loop()
    current = _workers.get(loop)
    if current is None or current[1].done():
        worker = RunWorker(SessionLocal, runtime_factory=lambda state, **kwargs: MultiAgentRuntime(state, **kwargs))
        _workers[loop] = (worker, asyncio.create_task(worker.serve()))


async def shutdown_worker():
    current = _workers.pop(asyncio.get_running_loop(), None)
    if current:
        worker, task = current
        worker.stopping = True
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@router.post('/sessions')
def create(body: Create, user: User = Depends(get_current_user)):
    sid = (uuid5(NAMESPACE_URL, f'gaokao-agent/conversations/{user.id}/{body.request_id}').hex
           if body.request_id else uuid4().hex)
    state = new_state()
    state['session_id'] = sid
    state['uses_account_profile'] = not bool(body.profile_uuid)
    state['imported_profile_uuid'] = body.profile_uuid
    result = {'id': sid, 'opening': '我们先聊聊：有哪些课、活动或事情让你愿意主动花时间？暂时没有方向也没关系。'}
    with SessionLocal() as db:
        if body.request_id:
            user_write_lock(db, user.id)
            existing = db.get(MultiAgentSession, sid)
            if existing:
                if json.loads(existing.state_json).get('imported_profile_uuid') != body.profile_uuid:
                    raise HTTPException(409, '同一对话创建请求不能使用不同画像')
                return result
        knowledge.refresh(db, user.id, state)
        if body.profile_uuid:
            profile = db.query(UserProfile).filter_by(user_id=user.id, profile_uuid=body.profile_uuid).first()
            if not profile:
                raise HTTPException(404, '画像不存在')
            state['profile'] = normalize_gaokao_profile(json.loads(profile.profile_json))
        db.add(MultiAgentSession(id=sid, user_id=user.id, state_json=encode(state)))
        db.add(ConversationSettings(session_id=sid, created_at=time.time()))
        db.commit()
    return result


@router.get('/sessions')
def sessions(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        latest = (select(AgentRun.session_id, func.max(AgentRun.created_at).label('last_run'))
                  .where(AgentRun.user_id == user.id).group_by(AgentRun.session_id).subquery())
        rows = db.execute(select(MultiAgentSession, ConversationSettings, latest.c.last_run)
            .outerjoin(ConversationSettings, ConversationSettings.session_id == MultiAgentSession.id)
            .outerjoin(latest, latest.c.session_id == MultiAgentSession.id)
            .where(MultiAgentSession.user_id == user.id)
            .order_by(func.coalesce(latest.c.last_run, ConversationSettings.created_at, 0).desc(),
                      MultiAgentSession.id))
        result = []
        for row, settings, last_run in rows:
            first = next((m['content'] for m in json.loads(row.state_json).get('conversation', [])
                          if m['role'] == 'user'), '')
            result.append({'id': row.id, 'running': bool(row.active_request_id),
                'title': (settings.title if settings else None) or ' '.join(first.split())[:40],
                'archived': bool(settings and settings.archived),
                'updated_at': last_run or (settings.created_at if settings else 0)})
        active = db.scalar(select(AgentRun).where(AgentRun.user_id == user.id,
            AgentRun.status.in_(['queued', 'running'])).order_by(AgentRun.created_at.desc()).limit(1))
        return {'sessions': result, 'active_run': public_run(active) if active else None}


@router.patch('/sessions/{sid}')
def edit_session(sid: str, body: ConversationEdit, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        row = owned(db, sid, user.id)
        if body.archived and row.active_request_id:
            raise HTTPException(409, '请在当前研究结束后归档')
        settings = db.get(ConversationSettings, sid)
        if settings is None:
            settings = ConversationSettings(session_id=sid)
            db.add(settings)
        if 'title' in body.model_fields_set:
            settings.title = body.title
        if body.archived is not None:
            settings.archived = int(body.archived)
        db.commit()
        return {'ok': True}


@router.get('/plans')
def plan_library(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        body = ArtifactRecord.body_json
        rows = db.execute(select(ArtifactRecord.session_id, ArtifactRecord.artifact_id,
            ConversationSettings.archived.label('archived'),
            ConversationSettings.title.label('conversation_title'),
            func.json_extract(body, '$.change_summary').label('change_summary'),
            func.json_extract(body, '$.selection_scope.majors[0]').label('major_scope'),
            func.json_extract(body, '$.rows[0].university_name').label('first_school'),
            func.json_extract(body, '$.plan_version').label('version'),
            func.json_extract(body, '$.target_year').label('year'),
            func.json_array_length(body, '$.rows').label('count'),
            func.json_extract(body, '$.created_at').label('created_at'))
            .join(MultiAgentSession, MultiAgentSession.id == ArtifactRecord.session_id)
            .outerjoin(ConversationSettings, ConversationSettings.session_id == MultiAgentSession.id)
            .where(MultiAgentSession.user_id == user.id, func.json_type(body, '$.rows') == 'array')
            .order_by(func.json_extract(body, '$.created_at').desc(), ArtifactRecord.artifact_id))
        return {'plans': [{**row, 'title': f'{user.username}的志愿表'} for row in rows.mappings()]}


@router.get('/plans/{sid}/{aid}')
def read_plan(sid: str, aid: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        session = owned(db, sid, user.id)
        record = db.get(ArtifactRecord, (sid, aid))
        plan = json.loads(record.body_json) if record else {}
        if not isinstance(plan.get('rows'), list):
            raise HTTPException(404, '志愿表不存在')
        plan.pop('contract', None)
        review_id = plan.get('review_id')
        review_record = db.get(ArtifactRecord, (sid, review_id)) if review_id else None
        review = json.loads(review_record.body_json) if review_record else None
        if review:
            review.pop('contract', None)
        sources = db.scalars(select(SourceRecord).where(SourceRecord.session_id == sid,
            SourceRecord.source_id.in_(plan.get('source_ids', []))))
        return {'plan': plan, 'review': review,
                'profile_version': json.loads(session.state_json).get('profile_version'),
                'sources': {source.source_id: json.loads(source.body_json) for source in sources}}


def link_historical_replies(db, sid, conversation):
    # Old messages predate run IDs. Match both halves in run order, including repeated turns.
    if not any(m['role'] == 'assistant' and not m.get('run_id') for m in conversation):
        return
    matches = defaultdict(deque)
    for rid, prompt, reply in db.execute(select(AgentRun.id,
            func.json_extract(AgentRun.input_json, '$.text'), func.json_extract(AgentRun.result_json, '$.text'))
            .where(AgentRun.session_id == sid, AgentRun.result_json.is_not(None))
            .order_by(AgentRun.created_at, AgentRun.id)):
        matches[prompt, reply].append(rid)
    for previous, message in zip(conversation, conversation[1:]):
        if previous['role'] == 'user' and message['role'] == 'assistant':
            ids = matches.get((previous['content'], message['content']))
            if ids:
                message.setdefault('run_id', ids.popleft())


@router.get('/sessions/{sid}')
def read(sid: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        row = owned(db, sid, user.id)
        state = load_state(db, row)
        if not row.active_request_id:
            knowledge.refresh(db, user.id, state)
            db.commit()  # Do not write a session projection from a read request.
        state.pop('requests', None)
        link_historical_replies(db, sid, state.get('conversation', []))
        if missing_plan_fields(state):
            state['pending'] = {key: item for key, item in state['pending'].items() if item['kind'] != 'plan'}
        runs = list(db.scalars(select(AgentRun).where(AgentRun.session_id == sid).order_by(AgentRun.created_at.desc()).limit(30)))
        state['trace'] = [{'role': step.role, 'tool': step.name, 'ok': bool(step.ok)}
            for step in db.scalars(select(RunStep).join(AgentRun, AgentRun.id == RunStep.run_id)
                .where(AgentRun.session_id == sid, RunStep.kind == 'tool').limit(300))]
        active = next((run for run in runs if run.request_id == row.active_request_id), None)
        input_saved = bool(active and json.loads(active.checkpoint_json).get('conversation_saved'))
        return {'id': sid, 'running': row.active_request_id is not None, 'input_saved': input_saved, 'state': state,
                'runs': [public_run(run) for run in runs]}


class DeepSeekConfig(Input):
    model: Literal['deepseek-v4-pro', 'deepseek-flash']
    api_key: str = Field(min_length=12, max_length=256, pattern=r'^sk-[A-Za-z0-9_-]+$', repr=False)


@router.get('/settings/deepseek')
def deepseek_status(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        item = personal_settings(db, user.id)
        return {'model': item.model if item else None, 'persistent': PERSISTENT}


@router.put('/settings/deepseek')
def configure_deepseek(body: DeepSeekConfig, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        require_idle(db, user.id)
        try:
            save_personal(db, user.id, body.model, body.api_key)
        except OSError:
            raise HTTPException(500, 'Windows 无法保护密钥，请检查当前系统账号。') from None
    return {'ok': True}


@router.delete('/settings/deepseek')
def forget_deepseek(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        require_idle(db, user.id)
        save_personal(db, user.id)
    return {'ok': True}


@router.get('/models')
def chat_models(_user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        personal = personal_settings(db, _user.id)
    settings = [personal if personal and provider == 'deepseek' else ModelSettings.from_env(provider)
                for provider in CHAT_PROVIDERS]
    default = (personal or ModelSettings.from_env()).provider
    return {'default_provider': default if default in CHAT_PROVIDERS else 'qwen',
            'models': [{'provider': item.provider, 'name': item.model, 'configured': item.has_api_key}
                       for item in settings]}


@router.post('/sessions/{sid}/messages')
async def message(sid: str, body: Message, request: Request, response: Response, wait: bool = False,
                  user: User = Depends(get_current_user)):
    payload = body.model_dump(exclude_none=True)
    if len(set(body.confirmed_ids)) != len(body.confirmed_ids):
        raise HTTPException(422, '确认编号重复')
    if body.history_plan and not body.history_candidate_id:
        raise HTTPException(422, '请先选择一个历史录取候选')
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        row = owned(db, sid, user.id)
        previous = db.scalar(select(AgentRun).where(AgentRun.session_id == sid, AgentRun.request_id == body.request_id))
        if previous:
            previous_payload = json.loads(previous.input_json)
            previous_payload.pop('model_name', None)
            previous_payload.pop('plan_stage', None)
            if previous_payload != payload:
                raise HTTPException(409, '同一请求编号内容不同')
            rid = previous.id
        else:
            require_idle(db, user.id)
            if body.model_provider:
                personal = personal_settings(db, user.id) if body.model_provider == 'deepseek' else None
                selected = personal or ModelSettings.from_env(body.model_provider)
                if not selected.has_api_key:
                    raise HTTPException(422, f'{selected.model} 尚未配置 API 密钥，请选择其他模型')
                payload['model_name'] = selected.model
            settings = db.get(ConversationSettings, sid)
            if settings and settings.archived:
                raise HTTPException(409, '恢复归档对话后可继续研究')
            state = load_state(db, row)
            knowledge.refresh(db, user.id, state)
            if body.history_candidate_id is not None:
                if body.confirmed_ids:
                    raise HTTPException(422, '确认时将沿用原候选，请勿同时选择其他候选')
                reference = db.get(AdmissionRecord, body.history_candidate_id)
                basic = state.get('profile', {}).get('basic_info', {})
                if not reference or (basic.get('province') and basic['province'] != reference.province) or (
                        basic.get('subject_type') and basic['subject_type'] != reference.subject_type):
                    raise HTTPException(422, '所选历史候选与本对话的省份或科类不匹配')
            if any(state['pending'].get(cid, {}).get('profile_version') != state['profile_version']
                   for cid in body.confirmed_ids):
                raise HTTPException(422, '确认项已使用或过期，请查看当前确认项')
            plan_confirmations = [state['pending'][cid] for cid in body.confirmed_ids
                                  if state['pending'][cid]['kind'] == 'plan']
            if len(plan_confirmations) > 1:
                raise HTTPException(422, '已有明确候选范围的志愿方案请分别确认')
            if plan_confirmations:
                confirmation = plan_confirmations[0]
                if 'base_plan_id' in confirmation and confirmation['base_plan_id'] != (state['plans'] or [None])[-1]:
                    raise HTTPException(409, '方案已更新，请基于最新版重新提出请求')
                payload['plan_stage'] = 'generation'
                try:
                    require_plan_profile(state)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from exc
            elif not body.confirmed_ids and (body.history_plan or is_plan_request(body.text)):
                payload['plan_stage'] = 'confirmation'
            confirmed_candidates = {state['pending'][cid].get('history_candidate_id') for cid in body.confirmed_ids}
            if len(confirmed_candidates - {None}) > 1:
                raise HTTPException(422, '不同历史候选的志愿方案请分别确认')
            if row.active_request_id:
                raise HTTPException(409, '会话已有活动请求')
            rid = uuid4().hex
            row.active_request_id = body.request_id
            save_state(db, row, state)
            created_at = time.time()
            db.add(AgentRun(id=rid, session_id=sid, user_id=user.id, request_id=body.request_id,
                input_json=encode(payload), status='queued', created_at=created_at, updated_at=created_at))
            event(db, rid, 'queued', {'status': 'queued'})
            if debug_trace.allowed(request):
                debug_trace.arm(db, rid, created_at)
        db.commit()
    ensure_worker()
    if wait:  # Explicit compatibility/testing option; the UI always uses asynchronous submission.
        deadline = time.monotonic() + RUN_TIMEOUT_SECONDS + 10
        while time.monotonic() < deadline:
            with SessionLocal() as db:
                run = owned_run(db, rid, user.id)
                if run.status in TERMINAL:
                    return json.loads(run.result_json)
            await asyncio.sleep(.05)
    with SessionLocal() as db:
        result = public_run(owned_run(db, rid, user.id))
    response.status_code = 202 if result['status'] not in TERMINAL else 200
    return result


@router.delete('/sessions/{sid}/confirmations/{confirmation_id}')
def dismiss_confirmation(sid: str, confirmation_id: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        row = owned(db, sid, user.id)
        require_idle(db, user.id)
        state = load_state(db, row)
        state['pending'].pop(confirmation_id, None)
        save_state(db, row, state)
        db.commit()
        return {'ok': True}


@router.get('/runs/{rid}')
def run_status(rid: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        return public_run(owned_run(db, rid, user.id))


@router.post('/runs/{rid}/cancel')
def cancel(rid: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        run = owned_run(db, rid, user.id)
        if run.status not in TERMINAL and not run.cancel_requested:
            run.cancel_requested = 1
            run.updated_at = time.time()
            if run.status == 'queued':
                run.status = 'cancelled'
                run.result_json = encode({'status': 'cancelled', 'text': '任务已取消。'})
                session = owned(db, run.session_id, user.id)
                session.active_request_id = None
                record_outcome(db, run, session, json.loads(run.result_json))
                event(db, rid, 'result', json.loads(run.result_json))
            else:
                event(db, rid, 'cancelling', {'status': 'cancelling'})
            db.commit()
        return public_run(run)


@router.get('/runs/{rid}/events')
async def events(rid: str, request: Request, after: int = Query(default=0, ge=0),
                 last_event_id: str | None = Header(default=None), user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        owned_run(db, rid, user.id)
    try:
        cursor = max(after, int(last_event_id or 0))
    except ValueError:
        raise HTTPException(422, '无效事件游标')
    async def stream():
        nonlocal cursor
        while not await request.is_disconnected():
            with SessionLocal() as db:
                run = owned_run(db, rid, user.id)
                done = run.status in TERMINAL
                rows = list(db.scalars(select(RunEvent).where(RunEvent.run_id == rid, RunEvent.id > cursor)
                    .order_by(RunEvent.id).limit(100)))
                chunks = [(e.id, e.kind, e.data_json) for e in rows]
            for eid, kind, data in chunks:
                cursor = eid
                yield f'id: {eid}\nevent: {kind}\ndata: {data}\n\n'
            if done and len(chunks) < 100:
                break
            if not chunks:
                yield ': heartbeat\n\n'
            await asyncio.sleep(.3)
    return StreamingResponse(stream(), media_type='text/event-stream',
        headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


@router.get('/knowledge')
def get_knowledge(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        account = knowledge.knowledge(db, user.id)
        result = {'revision': account.revision, 'profile': json.loads(account.profile_json),
                  'memories': knowledge.memories(db, user.id)}
        db.commit()
        return result


@router.get('/coverage')
def get_coverage(user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        rows = db.execute(select(AdmissionRecord.province, AdmissionRecord.subject_type, AdmissionRecord.year)
                          .distinct().order_by(AdmissionRecord.province, AdmissionRecord.subject_type,
                                               AdmissionRecord.year))
        coverage = {}
        for province, subject_type, year in rows:
            coverage.setdefault((province, subject_type), []).append(year)
        return {'admissions': [{'province': p, 'subject_type': s, 'years': years}
                               for (p, s), years in coverage.items()]}


@router.get('/history')
def history(province: str = Query(min_length=1, max_length=20),
            subject_type: Literal['物理类', '历史类', '理科', '文科'] = '物理类',
            school: str = Query(default='', max_length=80),
            major: str = Query(default='', max_length=80),
            offset: int = Query(default=0, ge=0, le=100000),
            near_rank: int | None = Query(default=None, ge=1, le=10000000),
            target_year: int | None = Query(default=None, ge=2000, le=2100),
            user: User = Depends(get_current_user)):
    return query_history(province=province.strip(), subject_type=subject_type,
                         school=school.strip(), major=major.strip(), offset=offset, limit=10,
                         near_rank=near_rank, target_year=target_year)


@router.put('/knowledge/profile')
def set_profile(body: ProfileEdit, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        user_write_lock(db, user.id)
        require_idle(db, user.id)
        account = knowledge.knowledge(db, user.id)
        profile = json.loads(account.profile_json)
        changes = body.model_dump()
        if 'gaokao_score' not in body.basic_info.model_fields_set:
            changes['basic_info'].pop('gaokao_score')
        if 'subject_type' not in body.basic_info.model_fields_set:
            changes['basic_info'].pop('subject_type')
        if 'preferred_cities' not in body.constraints.model_fields_set:
            changes['constraints'].pop('preferred_cities')
        for group, values in changes.items():
            profile.setdefault(group, {}).update(values)
        profile = normalize_gaokao_profile(profile, explicit_subject_type='subject_type' in changes['basic_info'])
        if not profile['basic_info'].get('subject_type'):
            raise HTTPException(422, '请填写科类，或填写广东新高考的三门选科供系统识别。')
        if json.loads(account.profile_json) != profile:
            account.profile_json = encode(profile)
            account.revision += 1
        db.commit()
        return {'ok': True, 'revision': account.revision}


@router.patch('/knowledge/memories/{mid}')
def edit_memory(mid: str, body: MemoryEdit, user: User = Depends(get_current_user)):
    return change_memory(mid, user.id, value=body.value)


@router.delete('/knowledge/memories/{mid}')
def delete_memory(mid: str, user: User = Depends(get_current_user)):
    return change_memory(mid, user.id, delete=True)


def change_memory(mid, uid, **kwargs):
    with SessionLocal() as db:
        user_write_lock(db, uid)
        require_idle(db, uid)
        try:
            revision = knowledge.edit_memory(db, uid, mid, **kwargs)
        except KeyError:
            raise HTTPException(404, '记忆不存在')
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        db.commit()
        return {'ok': True, 'revision': revision}


@router.get('/runs/{rid}/metrics')
def metrics(rid: str, user: User = Depends(get_current_user)):
    with SessionLocal() as db:
        run = owned_run(db, rid, user.id)
        steps = [{'step_id': s.step_id, 'role': s.role, 'kind': s.kind, 'name': s.name, 'ok': bool(s.ok),
                  'duration_ms': s.duration_ms, 'usage': json.loads(s.usage_json), 'error_code': s.error_code}
                 for s in db.scalars(select(RunStep).where(RunStep.run_id == rid))]
        return {'run': public_run(run), 'steps': steps,
            'total_tokens': sum(s['usage'].get('total_tokens', 0) for s in steps),
            'duration_ms': sum(s['duration_ms'] for s in steps),
            'failed_steps': sum(not s['ok'] for s in steps)}


@router.get('/debug/capabilities')
def debug_capabilities(request: Request, response: Response, user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'no-store'
    return {'enabled': debug_trace.allowed(request)}


@router.get('/runs/{rid}/debug')
def run_debug(rid: str, request: Request, response: Response, user: User = Depends(get_current_user)):
    response.headers['Cache-Control'] = 'no-store'
    if not debug_trace.allowed(request):
        raise HTTPException(404, '开发者模式不可用', headers={'Cache-Control': 'no-store'})
    with SessionLocal() as db:
        return debug_trace.snapshot(db, owned_run(db, rid, user.id))


def recover_interrupted():
    # An expired job is queued for a new lease; live workers retain ownership.
    with SessionLocal() as db:
        db.execute(update(AgentRun).where(AgentRun.status == 'running', AgentRun.lease_until < time.time())
            .values(status='queued', owner=None, lease_until=0))
        db.commit()
