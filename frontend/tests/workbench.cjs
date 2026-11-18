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
  await page.getByText('已保存浏览器验收方案。', {exact: true}).waitFor();
  await page.getByRole('button', {name: /志愿方案 · 第 1 版/}).click();
  await page.getByRole('table', {name: '有序候选'}).waitFor();
  await page.getByRole('heading', {name: /资料来源/}).waitFor();
  const download = page.waitForEvent('download');
  await page.locator('#export-artifact').click();
  const file = await fs.readFile(await (await download).path(), 'utf8');
  assert.match(file, /浏览器验收大学01/);
  assert.match(file, /历史录取/);
  await page.locator('#artifact-dialog [data-close]').click();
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

async function verifyConversations(page) {
  const first = page.url();
  await page.locator('#session-settings').click();
  await page.locator('#session-title').fill('院校研究');
  await page.getByRole('button', {name: '保存标题'}).click();
  await page.getByRole('heading', {name: '院校研究', exact: true}).waitFor();
  await page.locator('#new-session').click();
  await page.route('**/runs/*/events?after=*', route => route.abort(), {times: 1});
  await send(page, '测试停止研究');
  await page.getByText('研究中', {exact: true}).waitFor();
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
  await page.locator('#sessions').getByRole('button', {name: '院校研究', exact: true}).click();
  await entered;
  await page.locator('#sessions').getByRole('button', {name: '测试停止研究', exact: true}).click();
  const late = page.waitForResponse(response => response.url().endsWith('/sessions/' + firstId));
  release();
  await late;
  await page.getByRole('heading', {name: '测试停止研究', exact: true}).waitFor();
  assert.equal(await page.getByRole('button', {name: /志愿方案 · 第 1 版/}).count(), 0);
  await page.goto(first);
  await page.locator('#workspace').waitFor();
  assert.equal(await page.locator('#message').inputValue(), '另一个会话的草稿');
  await page.getByRole('button', {name: /志愿方案 · 第 1 版/}).waitFor();
  await page.locator('#session-settings').click();
  await page.locator('#archive-session').click();
  await page.getByText('此对话已归档。').waitFor();
  await page.reload();
  await page.getByText('此对话已归档。').waitFor();
  await page.locator('#restore-session').click();
  await page.locator('#message').waitFor();
  return first;
}

async function liveRun(page, base, submit) {
  const [response] = await Promise.all([
    page.waitForResponse(res => /\/sessions\/[^/]+\/messages$/.test(res.url()) && res.request().method() === 'POST'),
    submit(),
  ]);
  assert.ok(response.ok(), '真实研究请求未被接受，HTTP ' + response.status());
  const {id} = await response.json();
  const token = await page.evaluate(() => localStorage.getItem('gaokao_auth_token'));
  const headers = {Authorization: 'Bearer ' + token};
  const runUrl = base + '/api/v2/agent/runs/' + id;
  const timeoutSeconds = 15 * 60 + 10;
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
      console.log('真实研究状态 ' + run.status + ' · 工具 ' + (tools.join('、') || '无'));
      return {...run.result, steps};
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

async function openLiveHistory(page) {
  await page.locator('#history-open').click();
  await page.locator('#history-form [name=school]').fill('北京邮电大学');
  await page.locator('#history-form [name=major]').fill('计算机');
  await page.getByRole('button', {name: '查询', exact: true}).click();
  await page.locator('#history-results').getByRole('heading', {name: /北京邮电大学/}).first().waitFor();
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
  await profile(page);
  if (devInspector) await verifyDevResearch(page, base, restart);
  await openLiveHistory(page);
  await page.getByRole('button', {name: '拟研究草案', exact: true}).first().click();
  const draft = await page.locator('#message').inputValue();
  assert.match(draft, /北京邮电大学/);
  console.log('真实历史库查询通过');

  const first = await liveRun(page, base, () => send(page, draft));
  assert.equal(first.status, 'waiting', '真实模型尚未到达制表确认环节。' + (first.provider_error || first.status));
  assert.ok(first.confirmation_id, '真实模型未提供制表确认编号');
  const card = page.locator('#confirmations .confirmation');
  await card.waitFor();
  assert.equal(await card.locator('p').textContent(), first.text);
  const finished = await liveRun(page, base, () => card.getByRole('button', {name: '确认并继续'}).click());
  assert.equal(finished.status, 'completed', '真实模型尚未完成方案。' + (finished.provider_error || finished.status));
  assert.ok(finished.steps.some(step => step.role === 'planner' && step.kind === 'model' && step.ok),
    '未记录成功的方案模型调用');
  await page.getByRole('button', {name: /志愿方案 · 第 \d+ 版/}).first().click();
  await page.getByRole('table', {name: '有序候选'}).waitFor();
  assert.match(await page.getByRole('table', {name: '有序候选'}).innerText(), /待核实/);
  await page.getByRole('heading', {name: /资料来源/}).waitFor();
  await page.getByRole('table', {name: '历史录取记录'}).first().waitFor();
  assert.match(await page.locator('#artifact-content').innerText(), /北京邮电大学/);
  const download = page.waitForEvent('download');
  await page.locator('#export-artifact').click();
  const file = await fs.readFile(await (await download).path(), 'utf8');
  assert.match(file, /北京邮电大学/);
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
  assert.ok(!publicFact || live, '--public-fact 需要配合 --live');
  assert.ok(!devInspector || (live && !publicFact), '--dev-inspector 需要配合 --live');
  const folder = await fs.mkdtemp(path.join(os.tmpdir(), 'gaokao-workbench-'));
  const port = await freePort();
  const base = 'http://127.0.0.1:' + port;
  const python = process.env.GAOKAO_TEST_PYTHON || path.join(root, '.venv', 'bin', 'python');
  const backend = path.join(root, 'backend');
  const serverArgs = live && !publicFact
    ? ['-c', 'import sys, uvicorn; from database.import_data import run_import; run_import(); uvicorn.run("main:app", host="127.0.0.1", port=int(sys.argv[1]), proxy_headers=False)', String(port)]
    : ['-m', 'uvicorn', live ? 'main:app' : 'browser_fixture:app', '--host', '127.0.0.1', '--port', String(port), '--no-proxy-headers'];
  let output = '';
  const startServer = () => {
    const processServer = spawn(python, serverArgs, {
      cwd: backend,
      env: {...process.env, PYTHONPATH: path.join(backend, 'tests'), PYTHONDONTWRITEBYTECODE: '1',
        DATABASE_URL: 'sqlite:///' + path.join(folder, 'browser.db'), PROFILES_DIR: path.join(folder, 'profiles'),
        ...(!live ? {LLM_PROVIDER: 'qwen', LLM_API_KEY: '', QWEN_API_KEY: ''} : {}),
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
      else await verifyLive(page, base, restart);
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
    await profile(page);
    await searchHistory(page);
    await manageResearch(page);
    const privateUrl = await verifyConversations(page);

    const other = await browser.newContext({viewport: {width: 375, height: 812}, isMobile: true, hasTouch: true});
    const mobile = await other.newPage();
    await mobile.goto(privateUrl);
    await register(mobile, 'browser_two');
    await mobile.locator('#notice').getByText('当前账号无法打开该对话。').waitFor();
    assert.equal(await mobile.locator('.message').count(), 0);
    await mobile.locator('#toggle-details').click();
    await mobile.locator('#inspector').getByRole('heading', {name: '研究成果'}).waitFor();
    assert.equal(await mobile.evaluate(() => document.documentElement.scrollWidth), 375);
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
    await page.getByRole('heading', {name: '院校研究', exact: true}).waitFor();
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
