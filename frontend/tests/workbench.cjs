'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const {once} = require('node:events');
const {chromium} = require('playwright');
const {verifyPlanUI} = require('./plan-ui.cjs');

const root = path.resolve(__dirname, '../..');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const live = process.argv.includes('--live');
const publicFact = process.argv.includes('--public-fact');
const devInspector = process.argv.includes('--dev-inspector');
const chatTable = process.argv.includes('--chat-table');
const historyLookup = process.argv.includes('--history-lookup');
const scopedPlan = process.argv.includes('--scoped-plan');
const excludedPlan = process.argv.includes('--excluded-plan');
const portfolio = process.argv.includes('--portfolio');
const withdrawCandidate = process.argv.includes('--withdraw-candidate');
const liveProvider = process.env.LLM_PROVIDER || 'qwen';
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
  await page.getByRole('button', {name: '显示密码', exact: true}).click();
  assert.equal(await page.locator('#password').getAttribute('type'), 'text');
  await page.getByRole('button', {name: '隐藏密码', exact: true}).click();
  assert.equal(await page.locator('#password').getAttribute('type'), 'password');
  await page.locator('#username').fill(name);
  await page.locator('#password').fill('Workbench2026');
  await page.locator('#password-confirm').fill('different');
  await page.locator('#auth-submit').click();
  await page.locator('#auth-error').getByText('两次输入的密码不一致。').waitFor();
  await page.locator('#password-confirm').fill('Workbench2026');
  await page.locator('#auth-submit').click();
  await page.locator('#workspace').waitFor();
}

async function verifyEntryActions(page) {
  await page.keyboard.press('Control+k');
  assert.ok(await page.locator('#session-search').evaluate(node => node === document.activeElement));
  await page.locator('#session-search').fill('不存在的记录');
  await page.getByRole('button', {name: '清空搜索'}).click();
  await page.locator('#show-archive').click();
  await page.getByText('暂无归档', {exact: true}).waitFor();
  await page.locator('#archive-hint').getByText(/记录和方案都保留/).waitFor();
  await page.locator('#show-archive').click();

  const prompt = page.locator('.suggestion').filter({hasText: '生成志愿表'});
  await prompt.click();
  await page.locator('#profile-help').getByText(/已放入草稿/).waitFor();
  await page.keyboard.press('Escape');
  const draft = await page.locator('#message').inputValue();
  assert.match(draft, /生成一份志愿表/);
  await prompt.click();
  await page.keyboard.press('Escape');
  assert.equal(await page.locator('#message').inputValue(), draft);
  assert.equal(await page.locator('.message.user').count(), 0);
  const message = page.locator('#message');
  assert.ok(await message.evaluate(el => el.dispatchEvent(new KeyboardEvent('keydown',
    {key: 'Enter', isComposing: true, cancelable: true, bubbles: true}))));
  await message.press('End');
  await message.press('Shift+Enter');
  assert.equal(await message.inputValue(), draft + '\n');
  assert.equal(await page.locator('.message.user').count(), 0);
  await page.locator('#message').clear();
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

async function verifyHistoryProvince(page) {
  const form = page.locator('#history-form');
  const province = form.getByRole('combobox', {name: '招生省份'});
  const rank = form.locator('[name=near_rank]');
  assert.equal(await province.inputValue(), '广东');
  const initialRank = await rank.inputValue();
  assert.ok(initialRank);
  await province.selectOption('辽宁');
  assert.equal(await rank.inputValue(), '');
  await form.locator('[name=major]').fill('法学');
  for (const subject of ['物理类', '历史类']) {
    await form.locator('[name=subject_type]').selectOption(subject);
    const response = page.waitForResponse(res => res.url().includes('/api/v2/agent/history?'));
    await form.locator('[type=submit]').click();
    const result = await (await response).json();
    assert.ok(result.candidates.length && result.candidates.every(c => c.province === '辽宁' && c.subject_type === subject));
    await page.locator('#history-status').getByText('辽宁 · ' + subject).waitFor();
    await page.locator('#history-results').getByRole('heading', {name: /法学/}).first().waitFor();
  }
  await page.locator('#history-reset').click();
  assert.equal(await province.inputValue(), '广东');
  assert.equal(await rank.inputValue(), initialRank);
  assert.equal(await page.locator('#history-results').innerText(), '');
}

async function searchHistory(page) {
  await page.locator('#history-open').click();
  await verifyHistoryProvince(page);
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
  await page.locator('#go-comparison').click();
  assert.ok(await page.locator('#comparison-count').evaluate(node => node.getBoundingClientRect().top > 0));
  await page.getByRole('button', {name: /从对照移除.*大学01/}).click();
  assert.doesNotMatch(await page.locator('#comparison-table').innerText(), /大学01/);
  assert.match(await page.locator('#comparison-table').innerText(), /大学11/);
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
  const library = await page.context().newPage();
  await library.goto(new URL('/plans', first).href);
  await library.locator('.plan-entry[aria-current]').getByText('院校研究已更新').waitFor();
  await library.getByText(/对话已归档。返回原对话/).waitFor();
  assert.equal(await library.getByRole('button', {name: '调整志愿'}).count(), 0);
  await library.close();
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
        if (portfolio && run.confirmed) assert.ok(steps.some(step => step.name === 'submit_plan' && step.ok));
        else assert.ok(steps.some(step => step.kind === 'model' && step.ok), '未记录成功的模型调用');
      }
      const tools = steps.filter(step => step.kind === 'tool').map(step => step.name + (step.ok ? '' : '（失败）'));
      console.log((live ? '真实模型' : '脚本模型') + '运行状态 ' + run.status + ' · 工具 ' + (tools.join('、') || '无'));
      return {...run.result, run_id: id, model_provider: run.model_provider, model_name: run.model_name, steps};
    }
    await sleep(750);
  }
  throw new Error(`真实研究在 ${timeoutSeconds} 秒内未结束`);
}

async function verifyPortfolio(page, base, restart) {
  const account = 'live_portfolio';
  const score = withdrawCandidate ? null : 630;
  const output = process.env.GAOKAO_PORTFOLIO_OUTPUT;
  if (output) await fs.mkdir(output, {recursive: true});
  const capture = async name => {
    if (output) await page.screenshot({path: path.join(output, name + '.png'), animations: 'disabled'});
  };
  const signInAgain = async () => {
    await page.locator('#logout').click();
    await page.locator('#auth-form').waitFor();
    assert.equal(await page.locator('#messages .message').count(), 0);
    await page.locator('#username').fill(account);
    await page.locator('#password').fill('Workbench2026');
    await page.locator('#auth-submit').click();
    await page.locator('#workspace').waitFor();
    assert.equal(await page.locator('#account-name').textContent(), account);
  };
  const expectVersion = async version => {
    const title = page.locator('#artifact-title');
    await title.locator('.version-label').filter({hasText: '第 ' + version + ' 版'}).waitFor();
    assert.equal((await title.textContent()).trim(), account + '的志愿表 第 ' + version + ' 版');
  };
  await register(page, account);
  await signInAgain();
  assert.equal(await page.locator('#model-select').inputValue(), liveProvider);
  console.log('已完成注册、退出和重新登录。当前模型', liveProvider, await page.locator('#model-select option:checked').innerText());
  await page.locator('.suggestion').filter({hasText: '生成志愿表'}).click();
  const form = page.locator('#profile-form');
  await form.locator('[name=province]').fill('广东');
  await form.locator('[name=subject_type]').selectOption('物理类');
  await form.locator('[name=target_year]').fill('2027');
  await form.locator('[name=province_rank]').fill('10000');
  if (score != null) await form.locator('[name=gaokao_score]').fill(String(score));
  for (const subject of ['物理', '化学', '地理']) await form.getByLabel(subject, {exact: true}).check();
  await form.locator('[name=preferred_cities]').fill('广州');
  await capture('profile');
  await form.getByRole('button', {name: '保存条件'}).click();
  await page.locator('#profile-dialog').waitFor({state: 'hidden'});
  await page.locator('#profile-summary').getByText(/省位次 10,000/).waitFor();
  if (score != null) await page.locator('#profile-summary').getByText(/630 分/).waitFor();
  assert.match(await page.locator('#message').inputValue(), /志愿表/);
  const read = () => page.evaluate(async () => sid ? (await api(sessionPath(sid))).state : {plans: []});
  const versions = [];
  const change = async (text, tool) => {
    const before = await read();
    const version = before.plans.length + 1;
    const draft = text || await page.locator('#message').inputValue();
    assert.ok(draft.trim());
    console.log('第', version, '版请求', draft);
    const first = await liveRun(page, base, () => text ? send(page, text) : page.locator('#send').click(), 180);
    assert.equal(first.status, 'waiting', first.text);
    assert.equal(first.model_provider, liveProvider);
    assert.ok(first.steps.some(s => s.ok && s.name === tool), first.text);
    const pending = await read();
    assert.deepEqual(pending.plans, before.plans);
    const preview = pending.pending[first.confirmation_id];
    assert.ok(preview);
    const card = page.locator('#confirmations .confirmation');
    await card.getByText(tool === 'request_confirmation' ? /至少 30 所/ : /修改后/).waitFor();
    if (preview.edit) {
      assert.equal(await card.locator('p').textContent(), preview.text);
      if (preview.text.split('\n').length <= 10 && preview.text.split('\n').every(line => line.length <= 50)) {
        assert.ok(await card.locator('p').evaluate(p => p.clientHeight >= p.scrollHeight), '桌面短预览应完整可见');
      }
    }
    await capture('preview-' + version);
    if (tool === 'replace_plan_choices') {
      await page.setViewportSize({width: 375, height: 667});
      await card.getByRole('button', {name: '展开全文'}).click();
      const modal = page.locator('#confirmation-dialog');
      await modal.getByRole('heading', {name: '修改预览'}).waitFor();
      assert.equal(await modal.locator('#confirmation-text').textContent(), preview.text);
      assert.ok(await modal.evaluate(d => d.scrollWidth <= d.clientWidth));
      await capture('preview-mobile');
      await modal.getByRole('button', {name: '关闭'}).click();
      assert.deepEqual((await read()).plans, before.plans);
      await page.setViewportSize({width: 1440, height: 900});
    }
    const saved = await liveRun(page, base, () => card.getByRole('button', {name: '确认并继续'}).click());
    assert.equal(saved.status, 'completed', saved.text);
    assert.equal(saved.model_provider, liveProvider);
    assert.ok(saved.steps.some(s => s.ok && s.name === 'submit_plan'));
    await page.locator('.plan-result').nth(before.plans.length).waitFor();
    const state = await read();
    assert.equal(state.plans.length, before.plans.length + 1);
    const plan = state.artifacts[state.plans.at(-1)];
    assert.equal(plan.plan_version, version);
    assert.equal(plan.gaokao_score ?? null, score);
    versions.push(plan);
    assert.equal(plan.artifact_id, saved.artifact_id);
    assert.equal(plan.supersedes_plan_id, before.plans.at(-1) || null);
    assert.ok(plan.rows.length <= 50 && plan.coverage.schools >= 30);
    assert.equal(plan.rows.length, new Set(plan.rows.map(r => r.candidate_id)).size);
    assert.ok(plan.rows.every(r => state.sources[r.source_id].candidate_id === r.candidate_id));
    const detail = await page.evaluate(aid => api('/plans/' + sid + '/' + aid), plan.artifact_id);
    assert.deepEqual(detail.plan.rows, plan.rows);
    assert.equal(detail.review.blocking, false);
    if (tool === 'request_confirmation') {
      const models = saved.steps.filter(s => s.role === 'planner' && s.kind === 'model' && s.ok);
      assert.ok(models.length && models.every(s => s.usage.completion_tokens > 0), '整表必须由真实规划模型提交');
      assert.equal(plan.planning.provider, liveProvider);
      assert.equal(plan.planning.model, saved.model_name);
      assert.ok(plan.planning.pool_size >= 100 && plan.planning.pool_size <= 200);
      assert.equal(plan.planning.review_ids.at(-1), plan.review_id);
      for (const rid of plan.planning.review_ids.slice(0, -1)) assert.equal(state.artifacts[rid].blocking, true);
      const trace = await page.evaluate(id => api('/runs/' + id + '/debug'), saved.run_id);
      const submissions = trace.steps.filter(s => s.role === 'planner' && s.name === 'submit_plan');
      assert.equal(submissions.filter(s => s.status === 'completed').length, 1);
      // Independently replay the model's complete drafts and position replacements.
      // Invalid tool calls without a review never became the base for a later patch.
      let picks;
      for (const step of submissions) {
        if (step.status !== 'completed' && !step.output?.review_id) continue;
        const args = step.input.arguments;
        if (args.rows) picks = [...args.rows];
        else for (const {position, candidate_id, reason} of args.changes) {
          picks[position - 1] = {candidate_id, reason};
        }
      }
      const accepted = {strategy: submissions.at(-1).input.arguments.strategy, rows: picks};
      if (withdrawCandidate) {
        assert.ok(models.length >= 2 && submissions.length >= 2, '模拟候选撤回后必须由模型重新提交');
        const blocked = plan.planning.review_ids.slice(0, -1).map(rid => state.artifacts[rid]);
        const issue = blocked.flatMap(review => review.issues).find(item => /历史来源或资格已变化/.test(item.description));
        assert.ok(issue?.candidate_id, '未检测到测试中撤回的历史候选');
        assert.ok(blocked.some(review => review.attempt.rows.some(r => r.candidate_id === issue.candidate_id)));
        assert.ok(accepted.rows.every(r => r.candidate_id !== issue.candidate_id));
        console.log('模拟撤回后，规划模型已根据审核反馈更换候选，未保存被退回的草案。');
      }
      assert.equal(plan.strategy, accepted.strategy);
      assert.deepEqual(detail.plan.rows.map(({candidate_id, reason}) => ({candidate_id, reason})), accepted.rows);
      assert.deepEqual(plan.planning.ordered_candidate_ids, accepted.rows.map(r => r.candidate_id));
      assert.ok(accepted.rows.every(r => state.artifacts[plan.pool_report_id].candidate_sources[r.candidate_id]));
      console.log('规划模型', saved.model_name, '候选池', plan.planning.pool_size, '模型调用', models.length,
        '审核', plan.planning.review_ids.length, '定点修订', submissions.filter(s => s.input.arguments?.changes).length,
        '已逐项核对模型原始提交与数据库内容');
    } else {
      assert.ok(!saved.steps.some(s => s.kind === 'model'), '确认过的细改应按预览保存');
      assert.equal(preview.edit.operation, tool);
      assert.deepEqual(plan.rows.map(row => row.candidate_id), preview.edit.rows.map(row => row.candidate_id));
      if (tool === 'replace_plan_choices') {
        const prior = versions.at(-2).rows;
        for (const major of new Set(prior.map(row => row.major_name))) {
          const oldCount = prior.filter(row => row.major_name === major).length;
          const newCount = plan.rows.filter(row => row.major_name === major).length;
          if (newCount < oldCount) assert.ok(preview.text.includes(major + '（' + oldCount + ' → ' + newCount + ' 项）'));
        }
      }
      if (tool !== 'move_plan_choice') {
        const previous = versions.at(-2).coverage;
        assert.ok(preview.text.includes('历史可覆盖 ' + previous.reachable + ' → ' + plan.coverage.reachable + ' 项'));
        assert.ok(preview.text.includes('扩大保底 ' + previous.extended + ' → ' + plan.coverage.extended + ' 项'));
      }
    }
    console.log('已保存第', version, '版', JSON.stringify(plan.coverage));
    await capture('result-' + version);
    return plan;
  };
  const original = await change('我只想学计算机相关的专业，给我生成适合我的志愿表', 'request_confirmation');
  assert.equal(original.rows.length, 50);
  assert.ok(original.rows.every(row => /计算机|网络工程|软件|信息安全|物联网|数字媒体技术|智能科学|数据科学|网络空间|人工智能|密码科学|区块链|虚拟现实/.test(row.major_name)));
  assert.ok(Object.values(original.coverage.tiers).every(n => n > 0) && original.coverage.reachable >= 25);
  assert.ok(original.coverage.reachable_steady >= 8 && original.coverage.extended <= 15);
  assert.ok(original.rows.some(row => row.city === '广州市'), '应保留匹配考生城市偏好的候选');
  const bands = original.rows.map(r => r.historical_risk.reference_rank > 13000 ? 3 : '冲稳保'.indexOf(r.historical_tier));
  assert.deepEqual(bands, [...bands].sort());
  await page.getByRole('link', {name: '查看本轮志愿方案'}).click();
  await expectVersion(1);
  const table = page.getByRole('table', {name: '有序候选'});
  await capture('original');
  assert.equal(await table.locator('tbody tr').count(), 50);
  assert.equal(await table.locator('.rank-note').filter({hasText: '历史可覆盖'}).count(), original.coverage.reachable);
  assert.equal(await table.locator('.rank-note').filter({hasText: '扩大'}).count(), original.coverage.extended);
  assert.deepEqual(await table.locator('tbody tr td:nth-child(2)').allTextContents(), original.rows.map(r => r.university_name));
  const adjust = async (kind, fields) => {
    if (!await page.locator('#plan-page').isVisible()) {
      await page.getByRole('link', {name: '查看本轮志愿方案'}).last().click();
    }
    await expectVersion(versions.length);
    await page.getByRole('button', {name: '调整志愿', exact: true}).click();
    await page.locator('#adjust-kind').selectOption(kind);
    for (const [name, value] of Object.entries(fields)) {
      const input = page.locator('#adjust-fields [name=' + name + ']');
      if (await input.evaluate(el => el.tagName === 'SELECT')) await input.selectOption(String(value));
      else await input.fill(String(value));
    }
    await capture('adjust-' + kind);
    await page.locator('#adjust-form [type=submit]').click();
    await page.locator('#workspace').waitFor();
    assert.deepEqual((await read()).plans, versions.map(plan => plan.artifact_id));
  };
  const index = original.coverage.schools > 30 ? 1 : original.rows.findIndex(r =>
    original.rows.some(other => other !== r && r.university_id === other.university_id));
  assert.ok(index >= 0);
  await adjust('remove', {from: index + 1});
  const removed = await change(null, 'remove_plan_choices');
  assert.equal(removed.rows.length, 49);
  assert.deepEqual(removed.rows, original.rows.filter((_, i) => i !== index));
  const removedRow = original.rows[index];
  await adjust('add', {school: removedRow.university_name, major: removedRow.major_name});
  const added = await change(null, 'add_plan_choice');
  assert.equal(added.rows.length, 50);
  assert.ok(added.rows.some(r => r.candidate_id === removedRow.candidate_id));
  const software = plan => plan.rows.filter(r => r.major_name === '软件工程').length;
  await adjust('increase', {major: '软件工程', amount: 2});
  const more = await change(null, 'increase_plan_major');
  assert.equal(software(more), software(added) + 2);
  const addedSoftware = more.rows.filter(r => !added.rows.some(old => old.candidate_id === r.candidate_id));
  assert.ok(addedSoftware.some(row => row.historical_risk.reachable), '新增专业应保留有录取依据的选项');
  console.log('软件工程', software(added), '→', software(more), '项。新增的两项中有',
    addedSoftware.filter(r => r.historical_risk.reachable).length, '项历史可覆盖。');
  assert.ok(more.rows.some(r => r.city === '广州市'));
  await adjust('city', {city: '广州市', target: '北京'});
  const replaced = await change(null, 'replace_plan_choices');
  assert.ok(replaced.rows.every(r => r.city !== '广州市'));
  const addedInBeijing = replaced.rows.filter(r => !more.rows.some(old => old.candidate_id === r.candidate_id));
  assert.equal(addedInBeijing.length, more.rows.filter(r => r.city === '广州市').length);
  assert.ok(addedInBeijing.every(r => r.city === '北京市'));
  assert.deepEqual(replaced.rows.filter(row => !addedInBeijing.includes(row)),
    more.rows.filter(row => row.city !== '广州市'));
  console.log('已核对从广州换到北京的', addedInBeijing.length, '项和其余志愿的相对顺序。');
  assert.equal(replaced.rows.length, 50);
  await adjust('move', {from: 2, to: 3});
  const moved = await change(null, 'move_plan_choice');
  const order = [...replaced.rows];
  order.splice(2, 0, order.splice(1, 1)[0]);
  assert.deepEqual(moved.rows, order);
  await adjust('why', {major: '口腔医学'});
  const question = await liveRun(page, base, () => page.locator('#send').click(), 120);
  assert.equal(question.model_provider, liveProvider);
  assert.equal(question.status, 'completed', question.text);
  assert.ok(question.steps.some(s => s.ok && s.name === 'explain_plan_major'), question.text);
  assert.match(question.text, /专业范围/);
  await page.locator('#messages .message.assistant .message-text:not([aria-live="off"])')
    .filter({hasText: question.text}).last().waitFor();
  await capture('explanation');
  assert.deepEqual((await read()).plans, versions.map(plan => plan.artifact_id));
  await restart();
  await page.reload();
  await page.locator('#workspace').waitFor();
  await signInAgain();
  const final = await read();
  assert.equal(final.plans.length, 6);
  assert.deepEqual(final.plans.map(id => final.artifacts[id]), versions);
  await page.locator('#plans-home').click();
  await expectVersion(6);
  assert.equal((await page.locator('.plan-overview').innerText()).includes('总分 630 分'), score != null);
  assert.equal(await table.locator('tbody tr').count(), 50);
  assert.deepEqual(await table.locator('tbody tr td:nth-child(2)').allTextContents(), moved.rows.map(r => r.university_name));
  assert.deepEqual(await table.locator('tbody tr td:nth-child(3)').allTextContents(), moved.rows.map(r => r.major_name));
  const reviewBody = await page.locator('.plan-review').textContent();
  assert.equal(reviewBody.split('专业组与正式填报规则').length, 2);
  assert.match(reviewBody, /全部 50 项/);
  await capture('final');
  await page.getByRole('button', {name: '对比第 5 版'}).click();
  await page.locator('#comparison-dialog').getByText('序号变化 2 项', {exact: true}).waitFor();
  await capture('comparison');
  await page.keyboard.press('Escape');
  await page.setViewportSize({width: 390, height: 844});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
  await capture('mobile');
  await table.locator('.choice-school').first().click();
  await page.locator('#choice-dialog').getByRole('heading', {name: '第 1 项志愿'}).waitFor();
  await capture('detail');
  await page.keyboard.press('Escape');
  await page.setViewportSize({width: 1440, height: 900});
  if (output) await page.pdf({preferCSSPageSize: true, printBackground: true, path: path.join(output, 'plan.pdf')});
  const download = page.waitForEvent('download');
  await page.locator('#export-artifact').click();
  const file = await fs.readFile(await (await download).path(), 'utf8');
  assert.match(file, /live_portfolio的志愿表 · 第 6 版/);
  assert.equal(file.includes('总分 630 分'), score != null);
  assert.match(file, /50 \/ 50/);
  assert.ok(moved.rows.every((r, i) => file.includes('\n' + (i + 1) + '\t' + r.university_name + '\t' + r.major_name + '\t')));
  const review = file.split('\n方案审核\n').at(-1);
  assert.equal(review.split('专业组与正式填报规则').length, 2);
  assert.match(review, /全部 50 项/);
  if (output) await fs.writeFile(path.join(output, 'plan.txt'), file);
  console.log('整表与细改验收通过，重启、重新登录后已核对六版方案、调序对比和最新下载内容。');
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
  assert.equal(result.model_provider, liveProvider);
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
  assert.equal(result.model_provider, liveProvider);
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
  assert.equal(result.model_provider, liveProvider);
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
  assert.equal(first.model_provider, liveProvider);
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
  assert.equal(finished.model_provider, liveProvider);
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
  const next = step => page.locator('#step-' + step + ' [data-next]').click();
  await next(1);
  const search = page.getByRole('searchbox', {name: '搜索喜欢的专业'});
  await search.fill('不匹配');
  await page.locator('#step-2 [role=status]').getByText(/无匹配/).waitFor();
  await search.fill('软件工程');
  assert.equal(await page.locator('#liked-subjects button:visible').count(), 1);
  await page.locator('#liked-subjects [data-value="计算机类"]').click();
  await next(2);
  assert.ok(await page.locator('#disliked-subjects [data-value="计算机类"]').isDisabled());
  await next(3);
  await page.locator('[data-preference=city]').click();
  await page.locator('[data-preference=city_transport]').click();
  await page.reload();
  await page.locator('#start-btn').click();
  await page.getByRole('button', {name: '保留草稿'}).click();
  await page.locator('#resume-form').click();
  await page.locator('#steps [aria-current="step"][data-step="4"]').waitFor();
  assert.equal(await page.locator('[data-preference=city_transport]').getAttribute('aria-pressed'), 'true');
  await next(4);
  const prefer = page.locator('#preferred-cities [data-value="广州"]');
  const exclude = page.locator('#excluded-cities [data-value="广州"]');
  await prefer.click();
  await exclude.click();
  assert.equal(await prefer.getAttribute('aria-pressed'), 'false');
  await prefer.click();
  assert.equal(await exclude.getAttribute('aria-pressed'), 'false');
  const customCity = async (kind, cities) => {
    await page.locator('[data-city=' + kind + ']').click();
    await page.locator('#city-entry').fill(cities);
    await page.locator('#city-form [type=submit]').click();
  };
  await customCity('preferred', '珠海市、东莞');
  await customCity('excluded', '东莞市');
  assert.equal(await page.locator('#preferred-cities [data-value="东莞"].active').count(), 0);
  assert.equal(await page.locator('#excluded-cities [data-value="东莞"].active').count(), 1);
  await page.locator('#budget-amount').fill('22190');
  await page.reload();
  await page.locator('#resume-form').click();
  assert.equal(await page.locator('#budget-amount').inputValue(), '22190');
  const summary = await page.locator('#form-review').innerText();
  for (const field of ['20,000', '计算机类', '交通方便', '广州、珠海', '东莞', '22,190']) assert.ok(summary.includes(field), field);
  await page.route('**/api/v1/profile', route => route.abort(), {times: 1});
  await page.locator('#submit-btn').click();
  await page.locator('#submit-error').getByText(/填写内容已保留/).waitFor();
  assert.equal(await page.locator('#form-review').innerText(), summary);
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
  assert.equal(await page.evaluate(() => sessionStorage.getItem('gaokao_form_draft')), null);
  await page.locator('#ai-banner[data-phase=fallback]').waitFor();
  await page.setViewportSize({width: 320, height: 568});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  await page.locator('[data-tier="冲"]').click();
  await page.getByText('这个分层暂无推荐').waitFor();
  await page.locator('[data-tier="稳"]').click();
  const choice = page.locator('#candidates-list .uni-card').nth(7);
  await choice.scrollIntoViewIfNeeded();
  const listTop = await page.evaluate(() => window.scrollY);
  await choice.click();
  await page.locator('#detail-content h2').getByText('浏览器验收大学08').waitFor();
  await page.locator('#detail-content').getByText('靠前 8 名', {exact: true}).waitFor();
  await page.locator('#back-to-list').click();
  assert.ok(Math.abs(await page.evaluate(() => window.scrollY) - listTop) < 2);
  assert.ok(await choice.evaluate(el => el === document.activeElement));
  await page.locator('#result-chat > summary').click();
  await page.locator('#agent-input').fill('再对比一次');
  let firstRequestId;
  await page.route('**/api/v1/agent/tasks/*/messages', route => {
    firstRequestId = route.request().postDataJSON().request_id;
    return route.abort();
  }, {times: 1});
  await page.locator('#agent-send').click();
  await page.locator('#agent-submit-error').getByText(/输入已保留/).waitFor();
  assert.equal(await page.locator('#agent-input').inputValue(), '再对比一次');
  const retryPost = page.waitForRequest('**/api/v1/agent/tasks/*/messages');
  // On retry the server completes the turn, but the browser loses the response.
  // Its next task snapshot should settle this submission without posting again.
  await page.route('**/api/v1/agent/tasks/*/messages', async route => {
    await route.fetch();
    await route.abort();
  }, {times: 1});
  await page.locator('#agent-send').click();
  assert.ok(firstRequestId);
  assert.equal((await retryPost).postDataJSON().request_id, firstRequestId);
  await page.locator('#agent-versions option[value="2"]').waitFor({state: 'attached'});
  assert.equal(await page.locator('#agent-input').inputValue(), '');
  await page.locator('#agent-submit-error').waitFor({state: 'hidden'});
  assert.equal(await page.locator('#agent-versions').inputValue(), '2');
  await page.locator('#agent-versions').selectOption('1');
  await page.locator('#version-note').waitFor();
  await page.reload();
  await page.locator('#version-note').waitFor();
  assert.equal(await page.locator('#agent-versions').inputValue(), '1');
  await page.route('**/api/v1/recommend/history', route => route.abort(), {times: 1});
  await page.locator('#result-history').click();
  await page.locator('#history-panel').getByRole('button', {name: '重新读取'}).click();
  await page.locator('#history-list .uni-card').filter({hasText: /第 2 版/}).click();
  await page.locator('#history-panel').waitFor({state: 'hidden'});
  await page.locator('#version-note').waitFor({state: 'hidden'});
  assert.equal(await page.locator('#agent-versions').inputValue(), '2');
  await page.reload();
  await page.locator('#agent-versions option[value="2"]').waitFor({state: 'attached'});
  assert.equal(await page.locator('#agent-versions').inputValue(), '2');
  await page.locator('#version-note').waitFor({state: 'hidden'});
  assert.deepEqual(external, []);
}

async function main() {
  const variants = [publicFact, devInspector, chatTable, historyLookup, scopedPlan, excludedPlan, delivery, portfolio].filter(Boolean);
  assert.ok(!variants.length || (live && variants.length === 1), '真实验收选项需要配合 --live 单独运行');
  assert.ok(!withdrawCandidate || portfolio, '模拟撤回候选需要 --live --portfolio');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'gaokao-workbench-'));
  const port = await freePort();
  const base = 'http://127.0.0.1:' + port;
  const python = process.env.GAOKAO_TEST_PYTHON || (process.platform === 'win32'
    ? path.join(root, '.venv', 'Scripts', 'python.exe') : path.join(root, '.venv', 'bin', 'python'));
  const backend = path.join(root, 'backend');
  const serverArgs = live && !publicFact && !chatTable
    ? ['-c', 'import sys, uvicorn; from database.import_data import run_import; run_import(); uvicorn.run(sys.argv[2], host="127.0.0.1", port=int(sys.argv[1]), proxy_headers=False)', String(port), withdrawCandidate ? 'portfolio_repair_fixture:app' : 'main:app']
    : ['-m', 'uvicorn', live ? 'main:app' : 'browser_fixture:app', '--host', '127.0.0.1', '--port', String(port), '--no-proxy-headers'];
  let output = '';
  const startServer = () => {
    const processServer = spawn(python, serverArgs, {
      cwd: backend,
      env: {...process.env, PYTHONPATH: path.join(backend, 'tests'), PYTHONDONTWRITEBYTECODE: '1',
        DATABASE_URL: 'sqlite:///' + path.join(folder, 'browser.db'), PROFILES_DIR: path.join(folder, 'profiles'),
        ...(!live ? {LLM_PROVIDER: 'qwen', LLM_API_KEY: '', LLM_MODEL: 'fixture-legacy-model', QWEN_API_KEY: 'fixture-key',
          QWEN_MODEL: 'fixture-qwen', DEEPSEEK_API_KEY: 'fixture-key', DEEPSEEK_MODEL: 'fixture-deepseek'} : {}),
        JWT_SECRET_KEY: 'isolated-browser-test', AGENT_EMBEDDED_WORKER: 'true', AGENT_DEV_MODE: String(devInspector || portfolio)},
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
      if (portfolio) await verifyPortfolio(page, base, restart);
      else if (publicFact) await verifyLivePublicFact(page, base);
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
    await verifyEntryActions(page);
    await profile(page);
    const notice = page.locator('#notice');
    await notice.getByText(/考生条件已保存/).waitFor();
    assert.ok(await notice.evaluate(node => {
      const {x, y, width, height} = node.getBoundingClientRect();
      return !node.contains(document.elementFromPoint(x + width / 2, y + height / 2));
    }), '状态提示不应挡住底下的操作');
    await notice.getByRole('button', {name: '关闭提示'}).click();
    await notice.waitFor({state: 'hidden'});
    await searchHistory(page);
    await manageResearch(page);
    await verifyChatTables(page);
    await send(page, '测试长确认');
    await page.locator('#confirmations').getByText(/确认范围结束。/).waitFor();
    await verifyConfirmationLayout(page, true);
    await page.locator('#confirmations').getByRole('button', {name: '展开全文'}).click();
    await page.locator('#confirmation-dialog').getByText(/确认范围结束。/).waitFor();
    await page.keyboard.press('Escape');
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
    await mobile.locator('#message').fill('考虑软件工程');
    await mobile.locator('#message').press('Enter');
    assert.equal(await mobile.locator('#message').inputValue(), '考虑软件工程\n');
    await mobile.locator('#message').clear();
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
    await mobile.keyboard.press('Escape');
    await mobile.locator('#logout').click();
    await mobile.locator('#auth-form').waitFor();
    await mobile.goto(base + '/form');
    await mobile.locator('#start-btn').click();
    await mobile.getByRole('heading', {name: '登录后开始填表'}).waitFor();
    await mobile.locator('#username').fill('browser_two');
    await mobile.locator('#password').fill('Workbench2026');
    await mobile.locator('#auth-submit').click();
    await mobile.locator('#step-1').waitFor();
    await mobile.locator('#province_rank').fill('45678');
    await mobile.locator('#form-home').click();
    await mobile.getByRole('button', {name: '重新填写'}).click();
    await mobile.getByRole('button', {name: '清除并重新填写'}).click();
    await mobile.locator('#step-1').waitFor();
    assert.equal(await mobile.locator('#province_rank').inputValue(), '');
    assert.ok(await mobile.evaluate(() => !sessionStorage.getItem('gaokao_form_draft')?.includes('45678')));

    const formTab = await context.newPage();
    await formTab.goto(base + '/form');
    await formTab.locator('#start-btn').click();
    await formTab.locator('#province_rank').fill('32345');
    assert.ok(await formTab.evaluate(() => sessionStorage.getItem('gaokao_form_draft')?.includes('32345')));
    const sameAccount = await context.newPage();
    await sameAccount.goto(privateUrl);
    await sameAccount.locator('#workspace').waitFor();
    await page.locator('#logout').click();
    await sameAccount.locator('#auth-form').waitFor();
    await formTab.locator('#auth-form').waitFor();
    assert.equal(await formTab.evaluate(() => sessionStorage.getItem('gaokao_form_draft')), null);
    await formTab.close();
    assert.equal(await sameAccount.locator('#messages').textContent(), '');
    assert.equal(await sameAccount.locator('#username').inputValue(), '');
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
    await verifyPlanUI(browser, base, register);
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
