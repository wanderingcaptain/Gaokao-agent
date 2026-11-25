'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const {once} = require('node:events');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '../..');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const live = process.argv.includes('--live');
const publicFact = process.argv.includes('--public-fact');
const devInspector = process.argv.includes('--dev-inspector');
const chatTable = process.argv.includes('--chat-table');
const historyLookup = process.argv.includes('--history-lookup');
const scopedPlan = process.argv.includes('--scoped-plan');
const excludedPlan = process.argv.includes('--excluded-plan');
const delivery = process.argv.includes('--delivery');

async function freePort() {
  const server = net.createServer();
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const {port} = server.address();
  await new Promise(resolve => server.close(resolve));
  return port;
}

async function until(check, description, timeout = 10000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    if (await check()) return;
    await sleep(80);
  }
  throw new Error('等待超时：' + description);
}

async function register(page, name) {
  await page.locator('#auth-switch').click();
  await page.locator('#username').fill(name);
  await page.locator('#password').fill('Workbench2026');
  await page.locator('#password-confirm').fill('different');
  await page.locator('#auth-submit').click();
  await page.locator('#auth-error').getByText('两次输入的密码不一致。').waitFor();
  await page.locator('#password-confirm').fill('Workbench2026');
  await page.locator('#auth-submit').click();
  await page.locator('#workspace').waitFor();
}

async function profile(page) {
  await page.locator('#edit-profile').click();
  const form = page.locator('#profile-form');
  await form.locator('[name=province]').fill('广东');
  await form.locator('[name=subject_type]').selectOption('物理类');
  await form.locator('[name=target_year]').fill('2027');
  await form.locator('[name=province_rank]').fill('20000');
  await form.getByLabel('化学', {exact: true}).check();
  await form.locator('[name=preferred_cities]').fill('广州');
  await form.locator('[name=excluded_cities]').fill('广州');
  await form.getByRole('button', {name: '保存条件'}).click();
  await page.locator('#profile-error').getByText('偏好城市与排除城市不能重叠').waitFor();
  await form.locator('[name=excluded_cities]').fill('深圳');
  await form.getByRole('button', {name: '保存条件'}).click();
  await page.locator('#profile-dialog').waitFor({state: 'hidden'});
  await page.locator('#profile-summary').getByText(/省位次 20,000/).waitFor();
}

async function searchHistory(page) {
  await page.locator('#history-open').click();
  await page.locator('#history-form [name=major]').fill('计算机');
  await page.getByRole('button', {name: '查询', exact: true}).click();
  await page.locator('#history-status').getByText(/共 12 条候选/).waitFor();
  assert.match(await page.locator('#history-status').innerText(), /按 2025 年记录/);
  await page.getByRole('button', {name: '加入对照'}).first().click();
  await page.locator('#history-next').click();
  await page.locator('#history-status').getByText(/11–12/).waitFor();
  await page.getByRole('button', {name: '加入对照'}).first().click();
  await page.getByRole('table', {name: '历史录取候选对照'}).waitFor();
  const comparison = await page.locator('#comparison-table').innerText();
  assert.match(comparison, /大学01/);
  assert.match(comparison, /大学11/);
  await page.getByRole('button', {name: '放入对话'}).first().click();
  const draft = await page.locator('#message').inputValue();
  await page.reload();
  await page.locator('#workspace').waitFor();
  assert.equal(await page.locator('#message').inputValue(), draft);
}

async function send(page, text) {
  const input = page.locator('#message');
  await input.fill(text);
  await page.locator('#send').click();
  await page.locator('.message.user').getByText(text, {exact: true}).last().waitFor();
}

async function manageResearch(page) {
  await send(page, '调查计算机类院校');
  await page.getByText('已完成院校调查。', {exact: true}).waitFor();
  const report = page.locator('.message.assistant').filter({hasText: '已完成院校调查。'}).locator('.inline-report');
  await report.getByRole('heading', {name: '招生研究报告'}).waitFor();
  await report.locator('summary').click();
  await report.getByText('历史录取', {exact: false}).first().waitFor();
  const mdDownload = page.waitForEvent('download');
  await report.getByRole('button', {name: '保存 .md'}).click();
  const markdown = await mdDownload;
  assert.match(markdown.suggestedFilename(), /\.md$/);
  assert.match(await fs.readFile(await markdown.path(), 'utf8'), /## 资料来源/);
  await page.locator('#confirmations').waitFor({state: 'hidden'});
  const loseResponse = async route => {
    await route.fetch();
    await route.abort();
  };
  await page.route('**/sessions/*/messages', loseResponse, {times: 1});
  await page.locator('#message').fill('生成计算机类志愿表');
  await page.locator('#send').click();
  await page.locator('#notice').getByText(/无法连接服务/).waitFor();
  assert.equal(await page.locator('#message').inputValue(), '生成计算机类志愿表');
  await page.locator('#send').click();
  await page.getByRole('button', {name: '确认并继续'}).waitFor();
  assert.equal(await page.locator('.message.user').getByText('生成计算机类志愿表', {exact: true}).count(), 1);
  await page.getByRole('button', {name: '略过'}).click();
  await page.getByRole('button', {name: '确认并继续'}).waitFor({state: 'hidden'});
  await send(page, '生成计算机类志愿表');
  await page.getByRole('button', {name: '确认并继续'}).click();
  await page.getByText(/模型服务额度不足/).waitFor();
  await page.reload();
  await page.getByRole('button', {name: '按原范围重试', exact: true}).click();
  await page.locator('.plan-result').getByRole('table', {name: '有序候选'}).waitFor();
  await page.getByRole('link', {name: '查看本轮志愿方案', exact: true}).click();
  await page.getByRole('table', {name: '有序候选'}).waitFor();
  await verifyHeaderControls(page, 4);
  await page.getByRole('heading', {name: /资料来源/}).waitFor();
  const download = page.waitForEvent('download');
  await page.locator('#export-artifact').click();
  const file = await fs.readFile(await (await download).path(), 'utf8');
  assert.match(file, /浏览器验收大学01/);
  assert.match(file, /历史录取/);
  assert.equal(new URL(page.url()).pathname, '/plans');
  await page.reload();
  await page.getByRole('table', {name: '有序候选'}).waitFor();
  await page.getByRole('link', {name: '返回对话'}).click();
  await page.locator('#workspace').waitFor();
  await page.locator('#plans-home').click();
  await page.locator('.plan-entry[aria-current="page"]').click();
  await page.getByRole('table', {name: '有序候选'}).waitFor();
  await page.getByRole('link', {name: '返回对话'}).click();
  const replyProgress = page.waitForFunction(() => {
    const text = document.querySelector('#stream-reply .message-text')?.textContent;
    const finalText = '已记录数学兴趣。';
    return !!text && text.length < finalText.length && finalText.startsWith(text);
  });
  await send(page, '记录数学兴趣');
  await replyProgress;
  await page.getByText('已记录数学兴趣。', {exact: true}).waitFor();
  await page.locator('#stream-reply').waitFor({state: 'detached'});
  assert.equal(await page.getByText('已记录数学兴趣。', {exact: true}).count(), 1);
  assert.equal(await page.getByText('隐藏推理').count(), 0);
  await page.locator('#open-memory').click();
  await page.getByLabel('兴趣', {exact: true}).fill('应用数学');
  await page.getByRole('button', {name: '保存更正'}).click();
  await until(async () => await page.getByLabel('兴趣', {exact: true}).inputValue() === '应用数学', '偏好更正');
  await page.getByRole('button', {name: '删除', exact: true}).click();
  await page.locator('#memories').getByText('暂无已记录的偏好。').waitFor();
  await page.locator('#memory-dialog [data-close]').click();
}

async function verifyChatTables(page) {
  const streamingTable = page.locator('#stream-reply table');
  const streamed = streamingTable.getByRole('cell', {name: '示例大学甲'}).waitFor();
  await send(page, '测试聊天表格');
  await streamed;
  assert.equal(await page.locator('#run-activity').count(), 0);
  assert.ok(await page.locator('#cancel').isVisible());
  await page.locator('#stream-reply').waitFor({state: 'detached'});
  await page.locator('#cancel').waitFor({state: 'hidden'});
  assert.equal(await page.getByText('执行记录', {exact: true}).count(), 0);

  const reply = page.locator('.message.assistant').last();
  await reply.getByText('以上是示例数据。', {exact: true}).waitFor();
  const tables = reply.getByRole('table');
  const table = tables.first();
  assert.equal(await tables.count(), 2);
  assert.equal(await table.getByRole('columnheader').count(), 6);
  assert.equal(await table.getByRole('cell', {name: '5500'}).evaluate(cell => getComputedStyle(cell).textAlign), 'right');
  assert.equal(await table.locator('td strong').textContent(), '示例大学甲');
  assert.equal(await table.locator('td code').textContent(), '待核实');
  assert.equal(await table.getByRole('cell', {name: 'A | B'}).count(), 1);
  assert.equal(await table.getByRole('link', {name: '官网', exact: true}).getAttribute('href'), 'https://example.com/admissions');
  assert.equal(await table.getByRole('link').count(), 1);
  assert.equal(await table.locator('img').count(), 0);
  assert.equal(await table.getByRole('cell', {name: '<img src=x>'}).count(), 1);
  assert.equal(await reply.getByText('| 示例表头 | 原样展示 |', {exact: true}).count(), 1);

  await page.reload();
  await table.getByRole('cell', {name: '示例大学甲'}).waitFor();
  const viewport = page.viewportSize();
  await page.setViewportSize({width: 375, height: 812});
  try {
    const wrapper = reply.getByRole('region', {name: '回复表格，可横向滚动'}).first();
    assert.ok(await wrapper.evaluate(node => node.scrollWidth > node.clientWidth));
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 375);
  } finally {
    await page.setViewportSize(viewport);
  }
}

async function verifyHeaderControls(page, expectedCount) {
  await page.mouse.move(0, 0);
  const controls = await page.locator(
    ':is(.app-header, .mobile-tools, .plan-head, .sheet-head) :is(button, a:not(.brand)):visible'
  ).evaluateAll(nodes => nodes.map(node => {
    const {width, height, left, right} = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    return {width, height, left, right, textFits: node.scrollWidth <= node.clientWidth,
      font: style.font, padding: style.padding,
      border: style.border, radius: style.borderRadius, background: style.backgroundColor, color: style.color};
  }));
  assert.equal(controls.length, expectedCount);
  const dimensions = controls.map(({left, right, ...appearance}) => appearance);
  assert.deepEqual(dimensions, Array(expectedCount).fill(dimensions[0]));
  const viewportWidth = page.viewportSize().width;
  assert.ok(controls.every(({left, right, textFits}) => textFits && left >= 0 && right <= viewportWidth));
}

async function verifyConfirmationLayout(page, long = false) {
  const card = page.locator('#confirmations .confirmation').first();
  const viewport = page.viewportSize();
  try {
    for (const size of [{width: 1440, height: 725}, {width: 821, height: 725}, {width: 375, height: 640}]) {
      await page.setViewportSize(size);
      const layout = await card.evaluate(node => {
        const box = selector => document.querySelector(selector).getBoundingClientRect();
        const body = node.querySelector('p');
        const scrolls = body.scrollHeight > body.clientHeight;
        const previousScroll = body.scrollTop;
        if (scrolls) body.scrollTop = body.scrollHeight;
        const atEnd = body.scrollHeight - body.clientHeight - body.scrollTop <= 1;
        body.scrollTop = previousScroll;
        return {
          header: box('.app-header').height,
          titleWidth: box('#conversation-title').width, badgeRight: box('#task-status').right,
          historyLeft: box('#history-open').left,
          titleCenter: box('#conversation-title').top + box('#conversation-title').height / 2,
          brandCenter: box('.brand').top + box('.brand').height / 2,
          chatBottom: box('#messages').bottom, cardTop: node.getBoundingClientRect().top,
          actionsBottom: node.querySelector('.actions').getBoundingClientRect().bottom,
          sectionBottom: box('#confirmations').bottom, composerTop: box('#message-form').top,
          composerBottom: box('#message-form').bottom, viewHeight: window.innerHeight,
          scrolls, atEnd,
        };
      });
      assert.ok(layout.header <= 50 && Math.abs(layout.titleCenter - layout.brandCenter) < 2, '标题和品牌应同在一行');
      if (size.width === 821) {
        await verifyHeaderControls(page, 4);
        assert.ok(layout.titleWidth >= 48 && layout.badgeRight <= layout.historyLeft, '标题、状态与按钮应有各自的空间');
      }
      assert.ok(layout.chatBottom <= layout.cardTop && layout.actionsBottom <= layout.sectionBottom);
      assert.ok(layout.sectionBottom <= layout.composerTop && layout.composerBottom <= layout.viewHeight);
      if (long) assert.ok(layout.scrolls && layout.atEnd, '长说明应可滚到末尾');
    }
  } finally {
    await page.setViewportSize(viewport);
  }
}

async function verifyModelPicker(page, base) {
  const picker = page.getByRole('combobox', {name: '模型', exact: true});
  assert.deepEqual(await picker.locator('option').allTextContents(), ['fixture-qwen', 'fixture-deepseek']);
  assert.equal(await picker.inputValue(), 'qwen');
  await picker.selectOption('deepseek');
  await page.reload();
  await page.locator('#workspace').waitFor();
  assert.equal(await picker.inputValue(), 'deepseek');
  const request = await liveRun(page, base, () => send(page, '调查计算机类院校'));
  assert.equal(request.status, 'completed');
  assert.equal(request.model_provider, 'deepseek');
  assert.equal(request.model_name, 'fixture-deepseek');
  assert.ok(request.steps.filter(step => step.kind === 'model').every(step => step.name === request.model_name));
  await picker.selectOption('qwen');
  const composer = page.locator('#message-form');
  const input = page.locator('#message');
  const height = await composer.evaluate(node => node.getBoundingClientRect().height);
  assert.ok(height <= 90);
  await input.fill('多行草稿\n第二行\n第三行');
  assert.ok(await composer.evaluate(node => node.getBoundingClientRect().height) > height);
  await input.clear();
}

async function verifyConversations(page) {
  const first = page.url();
  await page.getByRole('button', {name: '对话设置：调查计算机类院校', exact: true}).click();
  await page.locator('#session-title').fill('院校研究');
  await page.getByRole('button', {name: '保存标题'}).click();
  await page.getByRole('heading', {name: '院校研究', exact: true}).waitFor();
  await page.locator('#new-session').click();
  await page.route('**/runs/*/events?after=*', route => route.abort(), {times: 1});
  await send(page, '测试停止研究');
  await page.locator('#messages #run-activity').filter({hasText: /^思考中…$/}).waitFor();
  const second = page.url();
  await page.locator('#sessions').getByRole('button', {name: '院校研究', exact: true}).click();
  await page.locator('#other-run').waitFor();
  await page.locator('#message').fill('另一个会话的草稿');
  assert.equal(await page.locator('#send').isDisabled(), true);
  await page.locator('#go-to-run').click();
  assert.equal(page.url(), second);
  await page.reload();
  await page.locator('#cancel').click();
  await page.getByText('已停止', {exact: true}).first().waitFor({timeout: 18000});
  const viewport = page.viewportSize();
  await page.setViewportSize({width: 375, height: 680});
  await page.locator('#toggle-sessions').click();
  await page.getByRole('button', {name: '对话设置：院校研究', exact: true}).click();
  assert.equal(await page.locator('#session-title').inputValue(), '院校研究');
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.getByRole('button', {name: '复制链接', exact: true}).click();
  assert.equal(await page.evaluate(() => navigator.clipboard.readText()), first);
  await page.locator('#session-title').fill('院校研究已更新');
  await page.getByRole('button', {name: '保存标题'}).click();
  await page.getByRole('button', {name: '对话设置：院校研究已更新', exact: true}).waitFor();
  await page.locator('#toggle-sessions').click();
  await page.setViewportSize(viewport);
  assert.equal(page.url(), second);
  await page.getByRole('heading', {name: '测试停止研究', exact: true}).waitFor();
  let release;
  const hold = new Promise(resolve => { release = resolve; });
  const firstId = new URL(first).searchParams.get('session');
  let routeEntered;
  const entered = new Promise(resolve => { routeEntered = resolve; });
  await page.route('**/api/v2/agent/sessions/' + firstId, async route => {
    routeEntered();
    await hold;
    await route.continue();
  }, {times: 1});
  await page.locator('#sessions').getByRole('button', {name: '院校研究已更新', exact: true}).click();
  await entered;
  await page.locator('#sessions').getByRole('button', {name: '测试停止研究', exact: true}).click();
  const late = page.waitForResponse(response => response.url().endsWith('/sessions/' + firstId));
  release();
  await late;
  await page.getByRole('heading', {name: '测试停止研究', exact: true}).waitFor();
  assert.equal(await page.getByRole('link', {name: '查看本轮志愿方案'}).count(), 0);
  await page.goto(first);
  await page.locator('#workspace').waitFor();
  assert.equal(await page.locator('#message').inputValue(), '另一个会话的草稿');
  await page.getByRole('link', {name: '查看本轮志愿方案'}).waitFor();
  await page.getByRole('button', {name: '对话设置：院校研究已更新', exact: true}).click();
  await page.locator('#archive-session').click();
  await page.getByText('此对话已归档。').waitFor();
  await page.reload();
  await page.getByText('此对话已归档。').waitFor();
  await page.locator('#restore-session').click();
  await page.locator('#message').waitFor();
  return first;
}

async function liveRun(page, base, submit, timeoutSeconds = 15 * 60 + 10) {
  const [response] = await Promise.all([
    page.waitForResponse(res => /\/sessions\/[^/]+\/messages$/.test(res.url()) && res.request().method() === 'POST'),
    submit(),
  ]);
  assert.ok(response.ok(), '真实研究请求未被接受，HTTP ' + response.status());
  const {id} = await response.json();
  const token = await page.evaluate(() => localStorage.getItem('gaokao_auth_token'));
  const headers = {Authorization: 'Bearer ' + token};
  const runUrl = base + '/api/v2/agent/runs/' + id;
  const deadline = Date.now() + timeoutSeconds * 1000;
  while (Date.now() < deadline) {
    const status = await fetch(runUrl, {headers, signal: AbortSignal.timeout(6000)}).catch(() => null);
    if (!status) {
      await sleep(750);
      continue;
    }
    assert.ok(status.ok, '无法读取真实研究状态，HTTP ' + status.status);
    const run = await status.json();
    if (run.result) {
      const metrics = await fetch(runUrl + '/metrics', {headers, signal: AbortSignal.timeout(6000)});
      assert.ok(metrics.ok, '无法核对真实研究的工具记录');
      const {steps} = await metrics.json();
      if (run.status === 'waiting' || run.status === 'completed') {
        assert.ok(steps.some(step => step.kind === 'model' && step.ok), '未记录成功的模型调用');
      }
      const tools = steps.filter(step => step.kind === 'tool').map(step => step.name + (step.ok ? '' : '（失败）'));
      console.log((live ? '真实模型' : '脚本模型') + '运行状态 ' + run.status + ' · 工具 ' + (tools.join('、') || '无'));
      return {...run.result, model_provider: run.model_provider, model_name: run.model_name, steps};
    }
    await sleep(750);
  }
  throw new Error(`真实研究在 ${timeoutSeconds} 秒内未结束`);
}

async function verifyLivePublicFact(page, base) {
  await register(page, 'browser_live_public_fact');
  const result = await liveRun(page, base, () => send(page, '帮我查一下北京邮电大学 计算机专业每年的学费'));
  assert.equal(result.status, 'completed', result.provider_error || result.text);
  const tools = result.steps.filter(step => step.kind === 'tool');
  const models = result.steps.filter(step => step.kind === 'model' && step.ok);
  assert.ok(tools.length >= 1 && tools.length <= 2, '应直接搜索，最多一次定向补查');
  assert.ok(tools.every(step => step.role === 'coordinator' && step.name === 'search_sources' && step.ok));
  assert.ok(models.length >= 2 && models.length <= tools.length + 1);
  const reply = page.locator('.message.assistant .message-text').last();
  await reply.getByText(/5[,，]?500/).first().waitFor();
  await reply.locator('a[href*=".bupt.edu.cn/"]').first().waitFor();
  await page.locator('#confirmations').waitFor({state: 'hidden'});
  console.log(`真实学费查询浏览器验收通过，已核对 ${tools.length} 次公开搜索、${models.length} 次模型调用及可点击来源。`);
}

async function verifyLiveChatTable(page, base) {
  await register(page, 'browser_live_chat_table');
  const modelName = await page.locator('#model-select option:checked').textContent();
  const result = await liveRun(page, base, () => send(page,
    '请直接把下面的虚构数据写成一个 Markdown 表格。表头是“方向”和“样本数”，两行是“计算机：3”和“电子信息：5”。'));
  assert.equal(result.status, 'completed', result.provider_error || result.status);
  assert.equal(result.model_provider, 'qwen');
  assert.equal(result.model_name, modelName);
  assert.ok(result.steps.some(step => step.kind === 'model' && step.ok && step.name === modelName));
  const table = page.locator('.message.assistant').last().getByRole('table');
  await table.waitFor();
  assert.deepEqual(await table.getByRole('columnheader').allTextContents(), ['方向', '样本数']);
  assert.deepEqual(await table.getByRole('cell').allTextContents(), ['计算机', '3', '电子信息', '5']);
  const borders = await table.locator('tr > :nth-child(2)').evaluateAll(cells =>
    cells.map(cell => getComputedStyle(cell).borderInlineStartWidth));
  assert.deepEqual(borders, ['1px', '1px', '1px']);
  console.log(`千问 ${modelName} 的菜单名称、执行记录和 Markdown 回复均已核对。`);
}

async function verifyLiveHistoryLookup(page, base) {
  await register(page, 'live_history_lookup');
  await profile(page);
  await verifyLiveHistoryQuestion(page, base, 'E03 计算机相关',
    '查一下广东计算机相关专业的历年录取情况，我先做调研。', names => {
      assert.ok(names.length > 1 && names.includes('计算机科学与技术'));
    });
  await verifyLiveHistoryQuestion(page, base, '临床医学精确查询',
    '只查广东临床医学的历年录取情况。', names => {
      assert.deepEqual(names, ['临床医学']);
    });
  await verifyLiveHistoryQuestion(page, base, '医学相关',
    '查一下广东医学相关专业的历年录取情况。', names => {
      assert.ok(names.length > 1 && names.includes('临床医学'));
      assert.ok(names.every(name => !/动物医学|兽医/.test(name)));
    });
}

async function verifyLiveHistoryQuestion(page, base, label, lookup, verifyNames) {
  const started = Date.now();
  const result = await liveRun(page, base, () => send(page, lookup), 60);
  const elapsed = (Date.now() - started) / 1000;
  assert.equal(result.status, 'completed', result.provider_error || result.text);
  assert.equal(result.model_provider, 'qwen');
  assert.ok(result.artifact_id, '直查应交付含历史来源的报告');
  const modelSteps = result.steps.filter(step => step.kind === 'model');
  const tools = result.steps.filter(step => step.kind === 'tool');
  assert.ok(modelSteps.length >= 1 && modelSteps.length <= 2 && modelSteps.every(step => step.ok));
  assert.deepEqual(tools.map(({role, name, ok}) => ({role, name, ok})), [
    {role: 'coordinator', name: 'lookup_admission_history', ok: true},
  ]);

  const names = result.major_names;
  assert.ok(Array.isArray(names) && result.text.includes(`本次查询专业：${names.join('、')}。`),
    '回复应公开本次查询的专业范围');
  verifyNames(names);

  const reply = page.locator('.message.assistant').last();
  await reply.getByText(/共匹配 [0-9]+ 条院校专业候选/).waitFor();
  const report = reply.locator('.inline-report');
  const table = report.getByRole('table').first();
  await table.waitFor();
  await table.getByRole('columnheader', {name: '历年最低位次与分数'}).waitFor();
  assert.equal(await table.locator('tbody tr').count(), 8);
  const tableNames = await table.locator('tbody td:nth-child(2)').allTextContents();
  assert.ok(tableNames.every(name => names.includes(name)));
  assert.match(await table.innerText(), /20\d{2} 年 [0-9,]+ 位/);
  await report.getByText('资料来源（8）', {exact: true}).click();
  await report.getByText('db_', {exact: false}).first().waitFor();
  assert.equal(await reply.getByRole('link', {name: '查看本轮志愿方案'}).count(), 0);
  await page.locator('#confirmations').waitFor({state: 'hidden'});

  const counts = modelSteps.map(step => step.usage.total_tokens);
  const tokens = counts.every(Number.isFinite) ? counts.reduce((a, b) => a + b, 0) : '未知';
  console.log(`${label} 真实历史库首屏通过 · ${result.model_name} · ${elapsed.toFixed(2)} 秒 · ${modelSteps.length} 次模型调用 · ${tokens} token · ${names.join('、')}`);
}

async function openLiveHistory(page) {
  await page.locator('#history-open').click();
  await page.locator('#history-form [name=school]').fill('北京邮电大学');
  await page.locator('#history-form [name=major]').fill('计算机');
  await page.getByRole('button', {name: '查询', exact: true}).click();
  await page.locator('#history-results').getByRole('heading', {name: /北京邮电大学/}).first().waitFor();
}

async function verifyLiveScopedPlan(page, base, withExclusion = false) {
  await register(page, 'live_scoped_plan');
  await profile(page);
  const firstSchool = withExclusion ? '深圳大学' : '华南理工大学';
  const input = `请生成志愿研究草案，只纳入${firstSchool}和广东工业大学的计算机科学与技术专业。`
    + (withExclusion ? '不满足画像硬约束的候选列入排除项并说明原因。' : '');
  const timeout = withExclusion ? 150 : 90;
  const started = Date.now();
  const first = await liveRun(page, base, () => send(page, input), timeout);
  assert.equal(first.status, 'waiting', first.provider_error || first.text);
  const card = page.locator('#confirmations .confirmation');
  await card.getByText(firstSchool, {exact: false}).waitFor();
  await card.getByText(/广东工业大学/).waitFor();
  assert.equal(await page.getByRole('link', {name: '查看本轮志愿方案'}).count(), 0);

  const confirmed = Date.now();
  const result = await liveRun(page, base, () => card.getByRole('button', {name: '确认并继续'}).click(), timeout);
  const finished = Date.now();
  assert.equal(result.status, 'completed', result.provider_error || result.text);
  assert.equal(result.model_provider, 'qwen');
  const models = result.steps.filter(step => step.kind === 'model');
  assert.deepEqual(models.map(step => [step.role, step.ok]), [['planner', true]]);
  assert.deepEqual(result.steps.filter(step => step.kind === 'tool').map(step => [step.name, step.ok]),
    [['submit_plan', true]]);
  await page.getByRole('link', {name: '查看本轮志愿方案', exact: true}).click();
  const table = page.getByRole('table', {name: '有序候选'});
  await table.waitFor();
  assert.equal(await table.locator('tbody tr').count(), withExclusion ? 1 : 2);
  await table.getByText('广东工业大学', {exact: false}).first().waitFor();
  if (withExclusion) {
    const excluded = page.getByRole('table', {name: '条件不符'});
    await excluded.getByRole('columnheader', {name: '排除原因'}).waitFor();
    assert.equal(await excluded.locator('tbody tr').count(), 1);
    await excluded.getByText('深圳大学', {exact: false}).first().waitFor();
    await excluded.getByText('候选位于深圳，画像已明确排除此城市', {exact: true}).waitFor();
    const download = page.waitForEvent('download');
    await page.locator('#export-artifact').click();
    const file = await fs.readFile(await (await download).path(), 'utf8');
    assert.match(file, /候选位于深圳，画像已明确排除此城市/);
  } else {
    await table.getByText(firstSchool, {exact: false}).first().waitFor();
  }
  assert.deepEqual(await table.getByRole('columnheader').allTextContents(),
    ['顺序', '学校', '专业', '位次参考', '招生类型', '城市', '推荐理由', '进一步判断']);
  await page.getByRole('heading', {name: /资料来源/}).waitFor();
  console.log(`${withExclusion ? 'E13' : 'E08'} Chrome 验收通过 · 合计 ${((finished - started) / 1000).toFixed(2)} 秒 · 确认后 ${((finished - confirmed) / 1000).toFixed(2)} 秒 · 1 次规划模型调用 · ${models[0].usage.total_tokens ?? '未知'} token`);
}

async function verifyDevResearch(page, base, restart) {
  const hello = await liveRun(page, base, () => send(page, '你好，请用一句话打个招呼。'));
  assert.equal(hello.status, 'completed', hello.provider_error || hello.status);
  const panel = page.locator('#dev-panel');
  await panel.locator(':scope > summary').click();
  await page.locator('#dev-summary').getByText('qwen', {exact: true}).waitFor();
  await openLiveHistory(page);
  await page.getByRole('button', {name: '放入对话', exact: true}).first().click();
  const draft = await page.locator('#message').inputValue();
  const input = `${draft}\n（测试联系邮箱：local-trace-fixture@example.invalid）`;
  const timeline = page.locator('#dev-timeline');
  const [research] = await Promise.all([
    liveRun(page, base, () => send(page, input)),
    timeline.locator('summary').filter({hasText: '进行中'}).first().waitFor(),
  ]);
  assert.equal(research.status, 'completed', research.provider_error || research.status);
  await page.locator('#confirmations').waitFor({state: 'hidden'});
  const query = timeline.locator('summary').filter({hasText: /招生研究 · query_candidates · 已完成/}).first();
  await query.click();
  const toolDetail = query.locator('..').locator('pre');
  await toolDetail.filter({hasText: /北京邮电大学/}).waitFor();
  assert.match(await toolDetail.textContent(), /北京邮电大学/);
  assert.match(await toolDetail.textContent(), /source_id|preview/);
  const model = timeline.locator('li[data-kind=model] summary').first();
  await model.click();
  const modelContext = model.locator('..').locator('pre');
  await modelContext.filter({hasText: '主对话与需求探索 Agent'}).waitFor();
  const modelDetail = await modelContext.textContent();
  assert.match(modelDetail, /主对话与需求探索 Agent/);
  assert.match(modelDetail, /\[已脱敏\]/);
  assert.doesNotMatch(modelDetail, /local-trace-fixture@example\.invalid|reasoning_content/);
  const runId = await page.locator('#dev-run').inputValue();

  for (const restartBackend of [false, true]) {
    if (restartBackend) await restart();
    await page.reload();
    await panel.locator(':scope > summary').click();
    await query.waitFor();
    assert.equal(await page.locator('#dev-run').inputValue(), runId);
  }
  const options = page.locator('#dev-run option');
  assert.ok(await options.count() >= 2);
  await page.locator('#dev-run').selectOption({index: 1});
  await timeline.locator('summary').first().waitFor();
  assert.notEqual(await page.locator('#dev-run').inputValue(), runId);
  await panel.locator(':scope > summary').click();
  console.log('开发者面板 Chrome 实测通过，已核对实时步骤、脱敏上下文、工具结果及重启后回看。');
}

async function verifyLive(page, base, restart) {
  await register(page, 'browser_live');
  const incomplete = await liveRun(page, base, () => send(page,
    '我在广东省参加高考，选科是物化地，省位次20000。我想生成一份志愿表，还需要补充什么？'));
  assert.equal(incomplete.status, 'completed', incomplete.provider_error || incomplete.text);
  assert.match(incomplete.text, /年份|哪一年/);
  assert.doesNotMatch(incomplete.text, /请(?:你)?(?:再)?(?:确认|补充)[^。\n]{0,8}科类|物理类还是历史类/);
  assert.ok(incomplete.steps.some(step => step.name === 'update_profile' && step.ok));
  assert.ok(incomplete.steps.some(step => step.name === 'get_profile' && step.ok));
  assert.ok(!incomplete.steps.some(step => step.name === 'request_confirmation' && step.ok));
  await page.locator('#confirmations').waitFor({state: 'hidden'});
  await page.locator('#profile-summary').getByText(/广东 · 物理类 · 省位次 20,000/).waitFor();
  console.log('广东物化地已自动写入物理类，千问只追问填报年份。');
  await profile(page);
  if (devInspector) await verifyDevResearch(page, base, restart);
  await verifyLiveDelivery(page, base);
}

async function verifyLiveDelivery(page, base) {
  await openLiveHistory(page);
  await page.getByRole('button', {name: '生成志愿方案', exact: true}).first().click();
  const draft = await page.locator('#message').inputValue();
  assert.match(draft, /北京邮电大学/);
  console.log('真实历史库查询通过');

  const first = await liveRun(page, base, () => send(page, draft));
  assert.equal(first.status, 'waiting', '真实模型尚未到达制表确认环节。' + (first.provider_error || first.text));
  assert.ok(first.confirmation_id, '真实模型未提供制表确认编号');
  assert.equal(first.model_provider, 'qwen');
  assert.ok(first.steps.some(step => step.kind === 'model' && step.name === first.model_name));
  const card = page.locator('#confirmations .confirmation');
  await card.waitFor();
  assert.equal(await card.locator('p').textContent(), first.text);
  assert.equal(await card.locator('strong').textContent(), '制表请求');
  assert.equal(await page.locator('#messages .plan-result, #messages .inline-report, #messages #run-activity').count(), 0);
  assert.equal(await page.locator('#messages .message.assistant').filter({hasText: first.text}).count(), 0);
  await verifyConfirmationLayout(page);
  await page.locator('#sessions .session-more').first().click();
  await page.getByRole('dialog', {name: '对话设置'}).getByRole('button', {name: '关闭'}).click();
  const finished = await liveRun(page, base, () => card.getByRole('button', {name: '确认并继续'}).click());
  assert.equal(finished.status, 'completed', '真实模型尚未完成方案。' + (finished.provider_error || finished.status));
  assert.equal(finished.model_provider, 'qwen');
  assert.ok(finished.steps.some(step => step.role === 'planner' && step.kind === 'model' && step.ok),
    '未记录成功的方案模型调用');
  const submissions = finished.steps.filter(step => step.name === 'submit_plan');
  assert.deepEqual(submissions.map(step => step.ok), [true], '所选候选应首次提交即通过审核');
  assert.ok(finished.artifact_id, '缺少本轮方案编号');
  const inlinePlan = page.locator('#messages .plan-result');
  await inlinePlan.getByRole('table', {name: '有序候选'}).waitFor();
  assert.equal(await inlinePlan.count(), 1);
  assert.equal(await page.locator('#messages .inline-report').count(), 0);
  assert.doesNotMatch(await inlinePlan.innerText(), /已保存第|历史分层/);
  const planLink = page.getByRole('link', {name: '查看本轮志愿方案', exact: true});
  assert.equal(new URL(await planLink.getAttribute('href'), base).searchParams.get('plan'), finished.artifact_id);
  await planLink.click();
  await page.getByRole('table', {name: '有序候选'}).waitFor();
  const table = page.getByRole('table', {name: '有序候选'});
  assert.deepEqual(await table.getByRole('columnheader').allTextContents(),
    ['顺序', '学校', '专业', '位次参考', '招生类型', '城市', '推荐理由', '进一步判断']);
  for (const rank of await table.locator('tbody tr td:nth-child(4)').allTextContents()) assert.match(rank, /^\d[\d,]*$|^暂无$/);
  assert.doesNotMatch((await table.locator('tbody td:nth-child(6)').allTextContents()).join(' '), /待核实|专业组|招生条件/);
  assert.equal(await page.evaluate(() => formatReferenceRank(12345.5)), '12,346');
  assert.equal(await page.evaluate(() => shortRecommendation('稳｜历史位次接近。这里是后续的长描述。')), '历史位次接近');
  await page.getByRole('heading', {name: /资料来源/}).waitFor();
  await page.getByRole('table', {name: '历史录取记录'}).first().waitFor();
  assert.match(await page.locator('#artifact-content').innerText(), /北京邮电大学/);
  const download = page.waitForEvent('download');
  await page.locator('#export-artifact').click();
  const file = await fs.readFile(await (await download).path(), 'utf8');
  assert.match(file, /北京邮电大学/);
  assert.match(file, /待核实/);
  assert.match(file, /资料来源|历史录取/);
  console.log('真实模型浏览器验收通过，已核对方案、历史来源和下载文件。');
}

async function verifyLegacy(page, base) {
  const external = [];
  await page.route(url => url.origin !== base, route => {
    external.push(new URL(route.request().url()).hostname);
    return route.abort();
  });
  await page.goto(base + '/form');
  assert.equal(await page.locator('a[href="/chat"]').count(), 1);
  await page.locator('#start-btn').click();
  await page.locator('#province').selectOption('广东');
  await page.locator('#subject_type').selectOption('物理类');
  await page.locator('#gaokao_score').fill('600');
  await page.locator('#province_rank').fill('20000');
  for (let step = 1; step <= 4; step++) {
    await page.locator('#step-' + step).getByRole('button', {name: /下一步/}).click();
  }
  await Promise.all([page.waitForURL(base + '/result'), page.locator('#submit-btn').click()]);
  assert.equal(await page.evaluate(() => window.echarts?.version), '5.5.0');
  await page.locator('#candidates-list .uni-card').first().click();
  await page.locator('#rank-chart canvas').first().waitFor();
  await page.route('**/api/v1/detail/ai-report', route => route.fulfill({json: {code: 200, data: {
    html: '<h3>历史参考报告</h3><p onclick="window.badReport = true">数据以数据库为准</p>' +
      '<img src="https://example.invalid/report.png"><div id="dynamic-chart-container"></div>',
    chartConfig: {series: [{name: '伪造位次', data: [1]}]},
  }}}));
  await page.getByRole('button', {name: '生成报告', exact: true}).click();
  await page.getByRole('heading', {name: '历史参考报告'}).waitFor();
  await page.locator('#dynamic-chart-container canvas').first().waitFor();
  assert.equal(await page.locator('#ai-report-content [onclick], #ai-report-content img').count(), 0);
  const reportSeries = await page.evaluate(() =>
    window.echarts.getInstanceByDom(document.getElementById('dynamic-chart-container')).getOption().series.map(item => item.name));
  assert.deepEqual(reportSeries, ['最低录取位次', '考生位次']);
  assert.deepEqual(external, []);
}

async function main() {
  const variants = [publicFact, devInspector, chatTable, historyLookup, scopedPlan, excludedPlan, delivery].filter(Boolean);
  assert.ok(!variants.length || (live && variants.length === 1), '真实验收选项需要配合 --live 单独运行');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'gaokao-workbench-'));
  const port = await freePort();
  const base = 'http://127.0.0.1:' + port;
  const python = process.env.GAOKAO_TEST_PYTHON || path.join(root, '.venv', 'bin', 'python');
  const backend = path.join(root, 'backend');
  const serverArgs = live && !publicFact && !chatTable
    ? ['-c', 'import sys, uvicorn; from database.import_data import run_import; run_import(); uvicorn.run("main:app", host="127.0.0.1", port=int(sys.argv[1]), proxy_headers=False)', String(port)]
    : ['-m', 'uvicorn', live ? 'main:app' : 'browser_fixture:app', '--host', '127.0.0.1', '--port', String(port), '--no-proxy-headers'];
  let output = '';
  const startServer = () => {
    const processServer = spawn(python, serverArgs, {
      cwd: backend,
      env: {...process.env, PYTHONPATH: path.join(backend, 'tests'), PYTHONDONTWRITEBYTECODE: '1',
        DATABASE_URL: 'sqlite:///' + path.join(folder, 'browser.db'), PROFILES_DIR: path.join(folder, 'profiles'),
        ...(!live ? {LLM_PROVIDER: 'qwen', LLM_API_KEY: '', LLM_MODEL: 'fixture-legacy-model', QWEN_API_KEY: 'fixture-key',
          QWEN_MODEL: 'fixture-qwen', DEEPSEEK_API_KEY: 'fixture-key', DEEPSEEK_MODEL: 'fixture-deepseek'} : {}),
        JWT_SECRET_KEY: 'isolated-browser-test', AGENT_EMBEDDED_WORKER: 'true', AGENT_DEV_MODE: String(devInspector)},
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    processServer.on('error', error => { output += error.message; });
    processServer.stdout.on('data', data => { output += data; });
    processServer.stderr.on('data', data => { output += data; });
    return processServer;
  };
  let server = startServer();
  const ready = () => until(async () => (await fetch(base + '/api/health', {signal: AbortSignal.timeout(1500)}).catch(() => null))?.ok,
    '测试服务启动', live ? 60000 : 30000);
  const stopServer = async () => {
    if (server.exitCode !== null || server.signalCode !== null || !server.pid) return;
    const exited = once(server, 'exit');
    server.kill();
    await exited;
  };
  const restart = async () => {
    await stopServer();
    server = startServer();
    await ready();
  };
  let browser;
  try {
    await ready();
    browser = await chromium.launch({channel: process.env.GAOKAO_TEST_BROWSER || undefined, headless: true});
    const context = await browser.newContext({viewport: {width: 1440, height: 900}, acceptDownloads: true});
    const page = await context.newPage();
    page.setDefaultTimeout(live ? 30000 : 12000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(base);
    if (live) {
      if (publicFact) await verifyLivePublicFact(page, base);
      else if (chatTable) await verifyLiveChatTable(page, base);
      else if (historyLookup) await verifyLiveHistoryLookup(page, base);
      else if (scopedPlan || excludedPlan) await verifyLiveScopedPlan(page, base, excludedPlan);
      else if (delivery) {
        await register(page, 'browser_delivery');
        await profile(page);
        await verifyLiveDelivery(page, base);
      } else await verifyLive(page, base, restart);
      assert.deepEqual(errors, []);
      return;
    }
    const invalid = await page.request.post(base + '/api/v1/auth/register', {
      data: {username: 'browser_invalid', password: 'sensitive-password'},
    });
    assert.equal(invalid.status(), 422);
    assert.doesNotMatch(await invalid.text(), /sensitive-password/);
    await register(page, 'browser_one');
    await page.locator('#dev-panel').waitFor({state: 'hidden'});
    await verifyHeaderControls(page, 4);
    await profile(page);
    await searchHistory(page);
    await manageResearch(page);
    await verifyChatTables(page);
    await send(page, '测试长确认');
    await page.locator('#confirmations').getByText(/确认范围结束。/).waitFor();
    await verifyConfirmationLayout(page, true);
    await page.locator('#confirmations').getByRole('button', {name: '略过'}).click();
    await page.locator('#confirmations').waitFor({state: 'hidden'});
    await verifyModelPicker(page, base);
    const privateUrl = await verifyConversations(page);

    const other = await browser.newContext({viewport: {width: 375, height: 812}, isMobile: true, hasTouch: true});
    const mobile = await other.newPage();
    await mobile.goto(privateUrl);
    await register(mobile, 'browser_two');
    await mobile.locator('#notice').getByText('当前账号无法打开该对话。').waitFor();
    await verifyHeaderControls(mobile, 6);
    await mobile.setViewportSize({width: 320, height: 812});
    await verifyHeaderControls(mobile, 6);
    await mobile.setViewportSize({width: 375, height: 812});
    assert.equal(await mobile.locator('.message').count(), 0);
    await mobile.locator('#toggle-details').click();
    await mobile.locator('#inspector').getByRole('heading', {name: '我的考生条件'}).waitFor();
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth), 375);
    const library = await other.newPage();
    await library.goto(base + '/plans');
    await library.getByRole('heading', {name: '还没有志愿方案'}).waitFor();
    assert.equal(await library.locator('.plan-entry').count(), 0);
    await library.close();
    await mobile.locator('#mobile-history').click();
    await mobile.getByRole('heading', {name: '历年录取查询'}).waitFor();

    const sameAccount = await context.newPage();
    await sameAccount.goto(privateUrl);
    await sameAccount.locator('#workspace').waitFor();
    await page.locator('#logout').click();
    await sameAccount.locator('#auth-form').waitFor();
    assert.equal(await sameAccount.locator('#messages').textContent(), '');
    await page.locator('#username').fill('browser_one');
    await page.locator('#password').fill('Workbench2026');
    await page.locator('#auth-submit').click();
    await page.getByRole('heading', {name: '院校研究已更新', exact: true}).waitFor();
    const imported = await page.evaluate(async () => {
      const token = localStorage.getItem('gaokao_auth_token');
      const response = await fetch('/api/v1/profile', {
        method: 'POST', headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
        body: JSON.stringify({province: '浙江', subject_type: '物理类', province_rank: 12000, gaokao_score: 603}),
      });
      return (await response.json()).data.uuid;
    });
    await page.goto(base + '/chat?profile=' + imported);
    await page.locator('#session-context').getByText(/浙江.*12,000/).waitFor();
    assert.equal(new URL(page.url()).searchParams.has('profile'), false);
    await verifyLegacy(page, base);
    assert.deepEqual(errors, []);
    console.log('通过浏览器验收：注册登录、画像、录取对照、草稿恢复、确认、方案与下载、记忆、停止、归档、账号隔离、移动端。');
  } catch (error) {
    console.error(output.split('\n').slice(-45).join('\n'));
    throw error;
  } finally {
    await browser?.close();
    await stopServer();
    await fs.rm(folder, {recursive: true, force: true});
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
