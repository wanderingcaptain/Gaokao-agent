"""Local developer traces, separate from replayable task data and progress events."""
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import delete, func, select, update

from database.models import AgentRun, DebugRun, DebugStep, SubtaskRecord
from services.run_store import TERMINAL, encode


RETENTION = 7 * 24 * 60 * 60
DETAIL_BYTES = 16 * 1024  # Independent input and output limits keep room for both.
RUN_BYTES = 1024 * 1024
LOOPBACK = {'127.0.0.1', '::1', 'localhost'}
logger = logging.getLogger(__name__)

_OMIT = {'authorization', 'headers', 'requestheaders', 'responseheaders', 'cookie', 'cookies', 'setcookie', 'reasoning',
         'reasoningcontent', 'reasoningdetails', 'chainofthought', 'hiddenreasoning',
         'stack', 'stacktrace', 'traceback', 'rawexception', 'rawresponse', 'thinking', 'privatekey'}
_IDENTITY = {'name', 'username', 'fullname', 'realname', 'legalname', 'studentname',
             'password', 'idcard', 'idnumber', 'idcardnumber', 'nationalid', 'phone',
             'phonenumber', 'mobile', 'mobilenumber', 'telephone', 'tel', 'email',
             'address', 'homeaddress', 'studentid', 'candidateexamid', 'examid',
             '姓名', '考生姓名', '身份证', '身份证号', '证件号', '手机号', '电话', '邮箱', '住址', '准考证号'}
_SECRET_SUFFIXES = ('apikey', 'authtoken', 'accesstoken', 'refreshtoken', 'secretkey', 'password')
_IDENTITY_LABEL = re.compile(r'(?:姓名|身份证(?:号)?|证件号|手机号|手机号为|联系电话|准考证号|住址|邮箱|'
                             r'full\s*name|phone|email|address)\s*[：:=]\s*[^\s，,。;；]+', re.I)
_EMAIL = re.compile(r'(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}')
_PHONE = re.compile(r'(?<!\d)(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}(?!\d)')
_ID_CARD = re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)')
_CREDENTIAL = re.compile(r'\b(?:Bearer|Basic)\s+[^\s,;]+|\b(?:sk-|tvly-|gh[pousr]_|github_pat_)[\w-]{8,}|'
                         r'\beyJ[\w-]+\.[\w-]+\.[\w-]+', re.I)
_SECRET_LABEL = re.compile(r'\b(?:api[ _-]*key|password|secret|access[ _-]*token|authorization)'
                           r'\s*[：:=]\s*[^\s,，;；]+', re.I)
_URL = re.compile(r'https?://[^\s<>()"\'\]]+', re.I)
_TRACEBACK = re.compile(r'(?im)^[ \t]*Traceback \(most recent call last\):.*\Z', re.S)
_MASK = '[已脱敏]'


def enabled():
    return os.getenv('AGENT_DEV_MODE', '').lower() == 'true'


def allowed(request):
    if not enabled() or not request.client or request.client.host not in LOOPBACK:
        return False
    if request.url.hostname not in LOOPBACK or any(
            name == 'forwarded' or name.startswith('x-forwarded-') for name in request.headers):
        return False
    origin = request.headers.get('origin')
    return origin is None or origin == f'{request.url.scheme}://{request.url.netloc}'


def _clean_url(match):
    try:
        parts = urlsplit(match[0])
        return urlunsplit((parts.scheme, parts.netloc.rsplit('@', 1)[-1], parts.path, '', ''))
    except ValueError:
        return '[链接已脱敏]'


def _redact_text(value, secrets):
    for secret in secrets:
        value = value.replace(secret, _MASK)
    value = _URL.sub(_clean_url, value)
    for pattern in (_TRACEBACK, _CREDENTIAL, _SECRET_LABEL, _IDENTITY_LABEL, _EMAIL, _ID_CARD, _PHONE):
        value = pattern.sub(_MASK, value)
    return value


def _redact(value, secrets, depth=0):
    if depth >= 32:
        return '[层级过深，已省略]'
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            normalized = ''.join(char for char in str(key).lower() if char.isalnum())
            if normalized in _OMIT:
                continue
            title = _redact_text(str(key), secrets)
            result[title] = (_MASK if normalized in _IDENTITY or normalized in {'secret', 'token', 'credential'}
                             or normalized.endswith(_SECRET_SUFFIXES) else _redact(item, secrets, depth + 1))
        return result
    if isinstance(value, (tuple, list)):
        return [_redact(item, secrets, depth + 1) for item in value]
    if isinstance(value, str):
        if value.lstrip().startswith(('{', '[')):
            try:
                parsed = json.loads(value)
            except (ValueError, RecursionError):
                pass
            else:
                return _redact(parsed, secrets, depth + 1)
        return _redact_text(value, secrets)
    return value


def _fit(value, limit):
    serialized = encode(value)
    size = len(serialized.encode('utf-8'))
    if size <= limit:
        return serialized, size, False
    if limit < 64:
        return None, 0, True
    # Retain the start and end so a long context still shows the prompt and recent inputs.
    def preview(count):
        tail = count // 3
        text = serialized[:count - tail] + '\n… 部分内容已省略 …\n' + (serialized[-tail:] if tail else '')
        return encode({'preview': text})

    left, right = 0, min(len(serialized), limit)
    while left < right:
        middle = (left + right + 1) // 2
        excerpt = preview(middle)
        if len(excerpt.encode('utf-8')) <= limit:
            left = middle
        else:
            right = middle - 1
    excerpt = preview(left)
    return excerpt, len(excerpt.encode('utf-8')), True


def arm(db, run_id, created_at):
    try:
        with db.begin_nested():
            db.add(DebugRun(run_id=run_id, expires_at=created_at + RETENTION))
    except Exception as exc:
        logger.warning('Developer trace setup failed (%s)', type(exc).__name__)


def purge_expired(sessions):
    try:
        with sessions.begin() as db:
            expired = select(DebugRun.run_id).where(DebugRun.expires_at <= time.time())
            db.execute(delete(DebugStep).where(DebugStep.run_id.in_(expired)))
            db.execute(delete(DebugRun).where(DebugRun.run_id.in_(expired)))
    except Exception as exc:
        logger.warning('Developer trace cleanup failed (%s)', type(exc).__name__)


def recorder(sessions, run_id, attempt, owner, api_key):
    if not enabled():
        return None
    try:
        with sessions() as db:
            run = db.get(DebugRun, run_id)
            if run and run.expires_at > time.time():
                return TraceRecorder(sessions, run_id, attempt, owner, api_key)
    except Exception as exc:
        logger.warning('Developer trace could not be opened (%s)', type(exc).__name__)
    return None


class TraceRecorder:
    def __init__(self, sessions, run_id, attempt, owner, api_key):
        self.sessions, self.run_id, self.attempt, self.owner = sessions, run_id, attempt, owner
        configured = (os.getenv(key) for key in ('LLM_API_KEY', 'QWEN_API_KEY', 'DEEPSEEK_API_KEY',
                       'OLLAMA_API_KEY', 'TAVILY_API_KEY', 'JWT_SECRET_KEY'))
        self.secrets = sorted({value.strip() for value in (api_key, *configured) if value and value.strip()},
                              key=len, reverse=True)

    def _write(self, step_id, detail, *, start=None, status=None, summary=None):
        try:
            now = time.time()
            with self.sessions.begin() as db:
                # Fence against leases changing between the eligibility read and the step write.
                active = select(AgentRun.id).where(AgentRun.id == self.run_id, AgentRun.owner == self.owner,
                    AgentRun.attempts == self.attempt, AgentRun.status == 'running', AgentRun.lease_until >= now)
                if start:
                    active = active.where(AgentRun.cancel_requested == 0)
                locked = db.execute(update(DebugRun).where(DebugRun.run_id == self.run_id,
                    DebugRun.expires_at > now, active.exists()).values(expires_at=DebugRun.expires_at))
                if not locked.rowcount:
                    return
                key = (self.run_id, self.attempt, step_id)
                row = db.get(DebugStep, key)
                if (start and row is not None) or (not start and (row is None or row.finished_at is not None)):
                    return
                used = db.scalar(select(func.coalesce(func.sum(DebugStep.detail_bytes), 0))
                                 .where(DebugStep.run_id == self.run_id))
                safe_summary = encode(_redact(summary or {}, self.secrets))
                data, size, truncated = (None, 0, False) if detail is None else _fit(
                    _redact(detail, self.secrets), min(DETAIL_BYTES, RUN_BYTES - used))
                if start:
                    role, kind, name, subtask_id = start
                    db.add(DebugStep(run_id=self.run_id, attempt=self.attempt, step_id=step_id,
                        role=role, kind=kind, name=_redact(name, self.secrets), subtask_id=subtask_id,
                        started_at=now, status='running', summary_json=safe_summary,
                        input_json=data, detail_bytes=size, truncated=truncated))
                else:
                    row.status, row.finished_at = status, now
                    row.summary_json = encode({**json.loads(row.summary_json), **json.loads(safe_summary)})
                    row.output_json = data
                    row.detail_bytes += size
                    row.truncated |= truncated
        except Exception as exc:
            logger.warning('Developer trace step write failed (%s)', type(exc).__name__)

    def start(self, step_id, role, kind, name, subtask_id, detail, summary=None):
        self._write(step_id, detail, start=(role, kind, name, subtask_id), summary=summary)

    def end(self, step_id, status, detail=None, summary=None):
        self._write(step_id, detail, status=status, summary=summary)


def snapshot(db, run):
    capture = db.get(DebugRun, run.id)
    if not capture or capture.expires_at <= time.time():
        return {'available': False, 'status': run.status, 'steps': []}

    def describe(row):
        status = row.status
        if status == 'running' and (run.attempts != row.attempt or run.status != 'running'):
            status = 'cancelled' if run.status == 'cancelled' else 'interrupted'
        return {'id': row.step_id, 'attempt': row.attempt, 'role': row.role, 'kind': row.kind,
                'name': row.name, 'subtask_id': row.subtask_id, 'status': status,
                'started_at': row.started_at, 'duration_ms': max(0, row.finished_at - row.started_at) * 1000
                if row.finished_at is not None else None, 'summary': json.loads(row.summary_json),
                'input': json.loads(row.input_json) if row.input_json else None,
                'output': json.loads(row.output_json) if row.output_json else None,
                'truncated': row.truncated}

    rows = db.scalars(select(DebugStep).where(DebugStep.run_id == run.id)
                      .order_by(DebugStep.attempt, DebugStep.started_at, DebugStep.step_id))
    steps = [describe(row) for row in rows]
    subtasks = []
    for row in db.scalars(select(SubtaskRecord).where(SubtaskRecord.run_id == run.id).order_by(SubtaskRecord.subtask_id)):
        item = json.loads(row.body_json)
        subtasks.append({'id': item['subtask_id'], 'role': item['agent'], 'status': row.status})
    models = [step['summary'] for step in steps if step['kind'] == 'model']
    tokens = {}
    for key in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
        values = [model[key] for model in models if isinstance(model.get(key), int)]
        tokens[key] = sum(values) if values else None
    return {'available': True, 'status': run.status, 'expires_at': capture.expires_at,
            'duration_ms': max(0, (run.updated_at if run.status in TERMINAL else time.time()) - run.created_at) * 1000,
            'model_calls': len(models), 'tool_calls': sum(step['kind'] == 'tool' for step in steps),
            'provider': (models[-1].get('provider') if models else None),
            'requested_model': (models[-1].get('requested_model') if models else None),
            'reported_models': list(dict.fromkeys(model['reported_model'] for model in models if model.get('reported_model'))),
            'tokens': tokens, 'subtasks': subtasks, 'steps': steps}
