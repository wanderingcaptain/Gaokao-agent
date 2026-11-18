import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openai import APIConnectionError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from agents.runtime import MultiAgentRuntime
from database.models import AgentRun, Base, DebugRun, DebugStep
from providers.client import ModelSettings
from routers import multi_agent
from services.auth_service import get_current_user
from services import debug_trace
from services.run_worker import RunWorker
from test_parallel_agents import response


PREFIX = '/api/v2/agent'
SETTINGS = ModelSettings('qwen', 'test-model', 'https://example.invalid', 'synthetic-api-key')


class DevInspectorTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        engine = create_engine('sqlite:///' + str(Path(folder) / 'debug.sqlite'))
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.sessions = sessionmaker(bind=engine)
        self.enterContext(patch.object(multi_agent, 'SessionLocal', self.sessions))
        self.enterContext(patch.dict(os.environ, {'AGENT_DEV_MODE': 'true', 'AGENT_EMBEDDED_WORKER': 'false'}))
        self.app = FastAPI()
        self.app.include_router(multi_agent.router)
        self.user = NS(id=1)
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.client = self.enterContext(TestClient(self.app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000)))

    def submit(self, text, client=None, headers=None):
        client = client or self.client
        sid = client.post(PREFIX + '/sessions', json={}).json()['id']
        result = client.post(f'{PREFIX}/sessions/{sid}/messages',
                             json={'text': text, 'request_id': 'message'}, headers=headers)
        self.assertEqual(result.status_code, 202, result.text)
        return result.json()['id']

    def debug_url(self, rid):
        return f'{PREFIX}/runs/{rid}/debug'

    def worker(self, create, **adapters):
        def factory(state, **kwargs):
            return MultiAgentRuntime(state, settings=SETTINGS, client=NS(chat=NS(completions=NS(create=create))),
                                     **kwargs, **adapters)
        return RunWorker(self.sessions, factory)

    def test_access_requires_flag_loopback_and_run_ownership(self):
        capabilities = PREFIX + '/debug/capabilities'
        with patch.dict(os.environ, {'AGENT_DEV_MODE': ''}):
            self.assertEqual(self.client.get(capabilities).json(), {'enabled': False})
            ordinary_run = self.submit('普通请求')
            self.assertEqual(self.client.get(self.debug_url(ordinary_run)).status_code, 404)
        self.assertFalse(self.client.get(self.debug_url(ordinary_run)).json()['available'])
        self.user = NS(id=2)
        traced_run = self.submit('本机请求')
        self.assertEqual(self.client.get(capabilities).json(), {'enabled': True})
        local = self.client.get(self.debug_url(traced_run))
        self.assertTrue(local.json()['available'])
        self.assertEqual(local.headers['cache-control'], 'no-store')
        self.user = NS(id=1)
        self.assertEqual(self.client.get(self.debug_url(traced_run)).status_code, 404)
        self.user = NS(id=2)
        for headers in ({'X-Forwarded-For': '127.0.0.1'}, {'Origin': 'https://example.invalid'}, {'Host': 'example.invalid'}):
            self.assertEqual(self.client.get(self.debug_url(traced_run), headers=headers).status_code, 404)
        with TestClient(self.app, base_url='http://127.0.0.1', client=('192.0.2.1', 50000)) as remote:
            self.assertEqual(remote.get(capabilities).json(), {'enabled': False})
            self.assertEqual(remote.get(self.debug_url(traced_run)).status_code, 404)
            self.user = NS(id=3)
            remote_run = self.submit('远端请求', remote)
        self.assertFalse(self.client.get(self.debug_url(remote_run)).json()['available'])
        self.app.dependency_overrides.clear()
        self.assertEqual(self.client.get(self.debug_url(traced_run)).status_code, 401)

    def test_model_context_tool_details_and_parallel_live_steps(self):
        rid = self.submit('查看招生资料，姓名：虚构人，手机号：13800138000，synthetic-api-key')
        counters = {}
        response_models = []

        async def create(**request):
            tools = {tool['function']['name'] for tool in request['tools']}
            role = 'coordinator' if 'delegate_task' in tools else 'admissions' if 'query_candidates' in tools else 'major_research'
            counters[role] = counters.get(role, 0) + 1
            turn = counters[role]
            if role == 'coordinator' and turn == 1:
                result = response(('a', 'delegate_task', {'agent': 'admissions', 'goal': '招生'}),
                                  ('m', 'delegate_task', {'agent': 'major_research', 'goal': '专业'}))
            elif role == 'coordinator' and turn == 2:
                ids = list(worker_runtime.state['subtasks'])
                result = response(('wait', 'wait_tasks', {'subtask_ids': ids}))
            elif role == 'coordinator':
                result = response(text='调查完成')
            elif turn == 1:
                result = response(('search', 'search_sources', {'query': f'{role} 公开资料'}))
            else:
                result = response(('report', 'submit_report', {'findings': '当前资料', 'missing': ['招生计划']}))
            result.choices[0].message.reasoning_content = 'private-chain-of-thought'
            result.model = 'test-reported-model'
            result.usage = NS(model_dump=lambda: {'prompt_tokens': 20, 'completion_tokens': 5, 'total_tokens': 25})
            response_models.append(result.model)
            return result

        async def exercise():
            both_started, release = asyncio.Event(), asyncio.Event()
            queries = []

            async def search(query):
                queries.append(query)
                if len(queries) == 2:
                    both_started.set()
                await release.wait()
                return {'ok': True, 'sources': [{'source_id': 'web_one',
                    'url': 'https://site.example/reference?secret=private-query-token',
                    'text': '联系 sample@example.invalid', 'name': '隐私姓名',
                    'headers': {'Authorization': 'raw-auth-value'}}]}

            nonlocal worker_runtime
            worker = self.worker(create, search=search)
            factory = worker.runtime_factory

            def tracked_factory(state, **kwargs):
                nonlocal worker_runtime
                worker_runtime = factory(state, **kwargs)
                return worker_runtime

            worker.runtime_factory = tracked_factory
            task = asyncio.create_task(worker.run_once())
            try:
                await asyncio.wait_for(both_started.wait(), timeout=4)
                active = self.client.get(self.debug_url(rid)).json()
                searches = [step for step in active['steps'] if step['name'] == 'search_sources']
                self.assertEqual([step['status'] for step in searches], ['running', 'running'])
                self.assertEqual(len({step['subtask_id'] for step in searches}), 2)
            finally:
                release.set()
                await asyncio.wait_for(task, timeout=4)

        worker_runtime = None
        asyncio.run(exercise())
        trace = self.client.get(self.debug_url(rid)).json()
        self.assertEqual(trace['status'], 'completed')
        self.assertEqual(trace['provider'], 'qwen')
        self.assertEqual(trace['reported_models'], ['test-reported-model'])
        self.assertEqual(trace['tokens']['completion_tokens'], 5 * len(response_models))
        model = trace['steps'][0]
        self.assertEqual(model['input']['messages'][0]['role'], 'system')
        self.assertIn('主对话', model['input']['messages'][0]['content'])
        self.assertIn('delegate_task', model['input']['available_tools'])
        search = next(step for step in trace['steps'] if step['name'] == 'search_sources')
        self.assertIn('公开资料', search['input']['arguments']['query'])
        self.assertEqual(search['output']['sources'][0]['url'], 'https://site.example/reference')
        self.assertEqual(search['output']['sources'][0]['source_id'], 'web_one')
        with self.sessions() as db:
            stored = json.dumps([[row.input_json, row.output_json, row.summary_json]
                                 for row in db.scalars(select(DebugStep))], ensure_ascii=False)
        for private in ('13800138000', '虚构人', 'synthetic-api-key', 'sample@example.invalid',
                        '隐私姓名', 'raw-auth-value', 'private-query-token', 'private-chain-of-thought'):
            self.assertNotIn(private, stored)
        for suffix in ('/metrics', '/events'):
            ordinary = self.client.get(f'{PREFIX}/runs/{rid}{suffix}').text
            self.assertNotIn('available_tools', ordinary)
            self.assertNotIn('test-reported-model', ordinary)

    def test_retry_keeps_attempts_separate_and_expiry_removes_details(self):
        rid = self.submit('任务重试')

        async def failure(**kwargs):
            raise APIConnectionError(request=httpx.Request('POST', 'https://example.invalid/secret'))

        async def successful(**kwargs):
            return response(text='完成')

        asyncio.run(self.worker(failure).run_once())
        asyncio.run(self.worker(successful).run_once())
        trace = self.client.get(self.debug_url(rid)).json()
        self.assertEqual([(step['attempt'], step['status']) for step in trace['steps']], [(1, 'failed'), (2, 'completed')])
        self.assertEqual(trace['steps'][0]['summary']['error_code'], 'connection')
        self.assertNotIn('example.invalid', json.dumps(trace))
        self.assertIsNone(trace['tokens']['prompt_tokens'])
        with self.sessions.begin() as db:
            db.get(DebugRun, rid).expires_at = time.time() - 1
        self.assertFalse(self.client.get(self.debug_url(rid)).json()['available'])
        debug_trace.purge_expired(self.sessions)
        with self.sessions() as db:
            self.assertIsNone(db.get(DebugRun, rid))
            self.assertIsNone(db.scalar(select(DebugStep)))

    def test_detail_bounds_fencing_and_optional_recording(self):
        rid = self.submit('限制详情')
        worker = self.worker(None)
        self.assertEqual(worker.claim(), rid)
        recorder = debug_trace.TraceRecorder(self.sessions, rid, 1, worker.owner, SETTINGS.api_key)
        huge = '字' * 50000
        with patch.object(debug_trace, 'RUN_BYTES', debug_trace.DETAIL_BYTES * 2 + 8):
            recorder.start('large', 'coordinator', 'tool', 'lookup', None, {'text': huge})
            recorder.end('large', 'completed', {'text': huge})
            recorder.start('second', 'coordinator', 'tool', 'lookup', None, {'text': huge})
            recorder.end('second', 'completed', {'text': huge})
        with self.sessions.begin() as db:
            large = db.get(DebugStep, (rid, 1, 'large'))
            self.assertTrue(large.truncated)
            self.assertLessEqual(large.detail_bytes, debug_trace.DETAIL_BYTES * 2)
            second = db.get(DebugStep, (rid, 1, 'second'))
            self.assertTrue(second.truncated)
            self.assertLessEqual(second.detail_bytes, 8)
            run = db.get(AgentRun, rid)
            run.owner = 'replacement'
            run.lease_until = time.time() + 3600
        recorder.start('stale', 'coordinator', 'tool', 'lookup', None, {})
        with self.sessions() as db:
            self.assertIsNone(db.get(DebugStep, (rid, 1, 'stale')))

        self.user = NS(id=2)
        rid = self.submit('调试写入异常时继续执行')

        async def successful(**kwargs):
            return response(text='完成')

        with patch.object(debug_trace, '_fit', side_effect=ValueError('internal secret')), self.assertLogs(debug_trace.logger):
            asyncio.run(self.worker(successful).run_once())
        self.assertEqual(self.client.get(f'{PREFIX}/runs/{rid}').json()['status'], 'completed')
