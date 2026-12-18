"""Isolated browser fixture. Runs the real HTTP API and worker with a scripted model."""
import asyncio
from types import SimpleNamespace as NS

import httpx
from openai import PermissionDeniedError

from agents.runtime import MultiAgentRuntime
from database.models import AdmissionRecord, SessionLocal, University
from main import app
from routers import multi_agent
from services import agent_service
from test_multi_agent import ScriptClient, SETTINGS


TABLE_REPLY = r'''对比结果如下。

| 院校 | 档位 | 学费 | 来源 | 备注 | 原始内容 |
| :--- | :---: | ---: | --- | --- | --- |
| **示例大学甲** | 冲 | 5500 | [官网](https://example.com/admissions) | A \| B | <img src=x> |
| 示例大学乙 | 稳 | 6800 | [站点](javascript:alert(1)) | `待核实` |

术语 | 说明
--- | ---
稳 | 历史参考

```markdown
| 示例表头 | 原样展示 |
| --- | --- |
| 甲 | 乙 |
```

以上是示例数据。'''


class BrowserRuntime(MultiAgentRuntime):
    def __init__(self, state, **kwargs):
        kwargs.setdefault('settings', SETTINGS)
        super().__init__(state, **kwargs)

    async def run(self, text, confirmed_ids=()):
        def artifact_id(role):
            return next(key for key, value in self.state['artifacts'].items() if value['role'] == role)

        def report():
            return 'submit_report', {'findings': '浏览器验收资料', 'missing': ['目标年度资格'],
                'source_ids': [c['source_id'] for c in self.state['candidates'].values()]}

        def plan():
            candidate = next(iter(self.state['candidates'].values()))
            return 'submit_plan', {'strategy': '参考历史，核实当年资格', 'rows': [{
                'candidate_id': candidate['candidate_id'], 'source_ids': [candidate['source_id']],
                'reason': '匹配测试兴趣', 'tradeoffs': '资格待核实',
            }]}

        # Exercise the same persistent generation and edit tools as the application.
        # Only the model's tool calls are scripted here.
        def portfolio():
            pool = self.execution['portfolio_brief']['candidates']
            selected = sorted((c for c in pool if c[1].startswith('示例理工大学')), key=lambda c: c[8])
            return 'submit_plan', {
                'strategy': '优先考虑计算机相关专业，按历史位次分层，保留不同城市的选择。',
                'rows': [{'candidate_id': c[0], 'reason': f'{c[2]}符合专业方向。可结合{c[3]}的就读成本取舍。'}
                         for c in selected],
            }

        pending = self.state['pending'].get(confirmed_ids[0], {}) if confirmed_ids else {}
        if ('selection_scope' in pending and not pending.get('needs_research')) or 'edit' in pending:
            self.client = ScriptClient([portfolio] if 'edit' not in pending else [])
            return await super().run(text, confirmed_ids)

        research = [
            ('delegate_task', {'agent': 'admissions', 'goal': '查历史资料'}),
            ('query_candidates', {'major': '计算机', 'limit': 1}),
            report,
        ]
        if confirmed_ids:
            script = [*research,
                lambda: ('delegate_task', {'agent': 'planner', 'goal': '生成方案',
                                            'artifact_ids': [artifact_id('admissions')]}),
                lambda: ('read_artifact', {'artifact_id': artifact_id('admissions')}),
                plan,
                '已保存浏览器验收方案。',
            ]
        elif text == '记录数学兴趣':
            script = [
                ('propose_memory', {'kind': 'soft', 'field': 'interest', 'quote': text, 'value': '数学'}),
                '已记录数学兴趣。',
            ]
        elif text == '测试聊天表格':
            script = [TABLE_REPLY]
        elif text == '生成计算机类志愿表':
            script = [('request_confirmation', {'text': '生成计算机类志愿表？',
                'candidate_ids': [1], 'needs_research': True})]
        elif text == '只学计算机相关专业，生成志愿表':
            script = [('request_confirmation', {'text': '计算机类志愿方案', 'majors': ['计算机类']})]
        elif text.startswith('请把志愿表的第 2 项（') and text.endswith('移到第 3 项。'):
            script = [('move_plan_choice', {'position': 2, 'new_position': 3})]
        elif text.startswith('请从志愿表中删除第 50 项（'):
            script = [('remove_plan_choices', {'positions': [50]})]
        elif text == '请给志愿表增加示例理工大学50的软件工程专业。':
            script = [('add_plan_choice', {'school': '示例理工大学50', 'major': '软件工程'})]
        elif text == '为什么我的志愿表里没有临床医学专业？':
            script = [('explain_plan_major', {'major': '临床医学'})]
        elif text == '测试长确认':
            description = '\n'.join(f'{i}．生成草案前需核对本科招生年份、考生省份、科类和选科。'
                                    for i in range(1, 15))
            script = [('request_confirmation', {'text': description + '\n确认范围结束。', 'needs_research': True})]
        else:
            script = [*research, '已完成院校调查。']
        prior_quota_failure = any('模型服务额度不足' in item['content'] for item in self.state['conversation'])
        if confirmed_ids and not prior_quota_failure:
            self.client = QuotaClient([])
        elif text in {'记录数学兴趣', '测试聊天表格'}:
            self.client = StreamingClient(script)
            self.stream_replies = True
        else:
            self.client = SlowClient(script) if text == '测试停止研究' else ScriptClient(script)
        return await super().run(text, confirmed_ids)


class StreamingClient(ScriptClient):
    async def create(self, **kwargs):
        assert kwargs['stream']
        response = await super().create(**kwargs)
        return FixtureStream(response.choices[0].message)


class FixtureStream:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def __aiter__(self):
        def chunk(content=None, tool_calls=None, finish_reason=None):
            return NS(usage=None, choices=[NS(delta=NS(content=content, tool_calls=tool_calls,
                reasoning_content='隐藏推理'), finish_reason=finish_reason)])

        if self.message.tool_calls:
            call = self.message.tool_calls[0]
            yield chunk(tool_calls=[NS(index=0, id=call.id, function=NS(name=call.function.name,
                arguments=call.function.arguments[:10]))])
            yield chunk(tool_calls=[NS(index=0, id=None, function=NS(name=None,
                arguments=call.function.arguments[10:]))], finish_reason='tool_calls')
        else:
            content = self.message.content
            split_at = content.index('| 示例大学乙') if content == TABLE_REPLY else 3
            yield chunk(content=content[:split_at])
            await asyncio.sleep(.85)
            yield chunk(content=content[split_at:], finish_reason='stop')


class SlowClient(ScriptClient):
    async def create(self, **kwargs):
        await asyncio.sleep(20)
        return await super().create(**kwargs)


class QuotaClient(ScriptClient):
    async def create(self, **kwargs):
        response = httpx.Response(403, request=httpx.Request('POST', 'https://example.invalid'))
        raise PermissionDeniedError('fixture quota exhausted', response=response, body={'code': 'insufficient_quota'})


multi_agent.MultiAgentRuntime = BrowserRuntime
# Keep the legacy fallback path offline as well, even when the host has a live gateway.
agent_service._async_client = lambda: QuotaClient([])


@app.on_event('startup')
async def seed():
    with SessionLocal.begin() as db:
        for index in range(1, 13):
            school = f'浏览器验收大学{index:02d}'
            db.add(University(university_id=str(index), name=school, province='广东', city='广州', university_type='普通'))
            for year in (2024, 2025):
                db.add(AdmissionRecord(university_id=str(index), university_name=school, major_name='计算机',
                    enrollment_type='普通类', province='广东', subject_type='物理类', year=year,
                    min_score=600, min_rank=20000 + index))
        for subject in ('物理类', '历史类'):
            db.add(AdmissionRecord(university_id='1', university_name='浏览器验收大学01', major_name='法学',
                enrollment_type='普通类', province='辽宁', subject_type=subject, year=2025,
                min_score=610, min_rank=1800))
        # Keep this group outside the legacy 20,000-rank sample and its keyword lookup.
        for i in range(50):
            school = f'示例理工大学{i + 1:02d}'
            uid = f'demo-{i + 1}'
            city = ('广州市', '上海市', '北京市')[i % 3]
            major = ('人工智能', '软件工程', '数据科学与大数据技术')[i % 3]
            db.add(University(university_id=uid, name=school, province=('广东', '上海', '北京')[i % 3],
                city=city, university_type='普通'))
            reference = 9000 + 75 * i + (1000 if i > 40 else 0)
            for year in (2024, 2025):
                db.add(AdmissionRecord(university_id=uid, university_name=school, major_name=major,
                    enrollment_type='普通类', province='广东', subject_type='物理类', year=year,
                    min_score=635 - i // 3, min_rank=reference + (10 if year == 2024 else -10),
                    enrollment_count=8))
