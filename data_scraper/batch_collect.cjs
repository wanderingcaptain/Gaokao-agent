// 用页面自身加载的响应保存完整明细，保留各类记录特有的原始字段。
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { parseArgs } = require('node:util');
const { setTimeout: delay } = require('node:timers/promises');
const { chromium } = require('playwright');

const databaseDir = path.resolve(__dirname, '../backend/database');
const tables = {
  group: { position: 'luqufenshuxian', field: 'pastyears_scorelines',
    card: '.quark-page-index-container-bottom-pc-fenshuxian .fenshuxian-card:not(.card-padding-zhuanye)' },
  major: { position: 'zhuanyefenshuxian', field: 'major_scorelines',
    card: '.quark-page-index-container-bottom-pc-fenshuxian .card-padding-zhuanye' },
  plan: { position: 'zhaoshengjihua', field: 'enrollment',
    card: '.quark-page-wrapper-ZhaoShengJiHua .zhaoshengjihua-card' },
};
const filters = { province: 'chengshi', year: 'nianfen', batch: 'pici', genre: 'kemu' };
const list = text => [...new Set((text || '').split(/[,，]/).map(s => s.trim()).filter(Boolean))];
const normalizeSubject = value => ({ '首选物理': '物理', '首选历史': '历史', '物理类': '物理', '历史类': '历史' }[value] || value);
const jsonValue = value => typeof value === 'string' ? JSON.parse(value) : value;

async function schoolsFor(options) {
  if (Boolean(options.schools) === Boolean(options['school-source'])) {
    throw Error('指定 --schools 或 --school-source 其中一项');
  }
  if (options.schools) return list(options.schools);
  if (options['school-source'] === 'codes') {
    const rows = JSON.parse(await fs.readFile(path.join(databaseDir, 'school_codes.json'), 'utf8'));
    return [...new Set(rows.map(row => row.univ_name.trim()).filter(Boolean))].sort();
  }
  if (options['school-source'] !== 'db') throw Error('--school-source 可选 db 或 codes');
  const { DatabaseSync } = require('node:sqlite');
  const db = new DatabaseSync(path.join(databaseDir, 'gaokao.db'), { readOnly: true });
  try {
    return db.prepare("SELECT DISTINCT trim(name) AS name FROM universities WHERE trim(name) != '' ORDER BY name")
      .all().map(row => row.name);
  } finally { db.close(); }
}

function pageUrl(task) {
  const { school, province, year, batch, genre, kind } = task;
  const params = JSON.stringify({ province, year, batch, genre });
  const query = new URLSearchParams({ app: kind === 'plan' ? 'ZhaoShengJiHua' : 'fen_shu_xian',
    university_name: school, q: school, type: 'luqu', device: 'pc', params });
  return 'https://vt.quark.cn/blm/gaokao-college-794/tab?' + query;
}

function requestMatches(response, task) {
  const address = new URL(response.url());
  if (address.hostname !== 'gateway.quark.cn' ||
      address.searchParams.get('position') !== tables[task.kind].position) return false;
  const params = jsonValue(response.request().postDataJSON()?.params);
  return params?.university_name === task.school && params.province === task.province &&
    String(params.year) === task.year && params.batch === task.batch &&
    normalizeSubject(params.genre) === normalizeSubject(task.genre);
}

function extract(body, task) {
  if (String(body?.status) !== '0') throw Error('夸克返回异常状态 ' + body?.status);
  const data = body.data;
  if (!data) throw Error('响应缺少 data');
  for (const [key, value] of Object.entries({ cur_province: task.province,
    cur_year: task.year, cur_genre: task.genre, cur_batch: task.batch })) {
    if (data[key] != null && normalizeSubject(String(data[key])) !== normalizeSubject(value)) {
      throw Error('响应筛选条件不符 ' + key + '=' + data[key]);
    }
  }
  const table = jsonValue(data[tables[task.kind].field])?.data;
  const rows = table?.dataSource;
  validateRows(rows, task);
  return { columns: table.column, records: rows };
}

function validateRows(rows, task) {
  if (!Array.isArray(rows) || rows.length === 0) throw Error('所选条件无明细');
  for (const row of rows) {
    if (String(row.year) !== task.year || (row.province && row.province !== task.province) ||
        (row.batch && row.batch !== task.batch)) throw Error('明细与任务筛选不一致');
    const name = task.kind === 'group' ? row.type || row.specialized : row.major;
    const metric = task.kind === 'plan' ? row.enroll_num : row.low_score;
    if (!name || !/^\d+$/.test(String(metric))) throw Error('明细缺少名称或有效数值');
    if (row.first_subject && normalizeSubject(row.first_subject) !== normalizeSubject(task.genre)) {
      throw Error('明细科类不符 ' + row.first_subject);
    }
  }
}

async function selectFilters(page, task) {
  const card = page.locator(tables[task.kind].card).last();
  await card.waitFor({ state: 'attached', timeout: 9000 });
  for (const [key, selector] of Object.entries(filters)) {
    const button = card.locator('.select-tabs-tab-' + selector).first();
    const current = (await button.innerText({ timeout: 3000 })).trim();
    if ((key === 'genre' ? normalizeSubject(current) : current) ===
        (key === 'genre' ? normalizeSubject(task[key]) : task[key])) continue;
    await button.click({ timeout: 4000 });
    // 选项文字本身位于 .qk-paragraph-text，避免误点其他栏目同名的按钮。
    let label = page.getByText(task[key], { exact: true }).and(page.locator('.qk-paragraph-text:visible'));
    if (key === 'genre' && await label.count() === 0) {
      label = page.getByText(normalizeSubject(task[key]), { exact: true })
        .and(page.locator('.qk-paragraph-text:visible'));
    }
    try { await label.last().click({ timeout: 3500 }); }
    catch (e) { throw Error('无法选择' + key + '=' + task[key] + '，' + e.message.split('\n')[0]); }
    await page.waitForTimeout(1200);
  }
}

async function collect(context, task) {
  const page = await context.newPage();
  let resolveMatch;
  let lastError;
  const match = new Promise(resolve => { resolveMatch = resolve; });
  const url = pageUrl(task);
  page.on('response', async response => {
    try {
      if (!requestMatches(response, task)) return;
      if (!response.ok()) throw Error('数据请求 HTTP ' + response.status());
      const data = extract(await response.json(), task);
      resolveMatch({ data });
    } catch (e) { lastError = e.message; }
  });
  try {
    const response = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 30000 });
    if (!response?.ok()) throw Error('院校页 HTTP ' + response?.status());
    const school = await page.locator('.header-card-title .qk-title-text').first().innerText({ timeout: 10000 });
    if (school.trim() !== task.school) throw Error('页面院校不符 ' + school);
    let result = await Promise.race([match, delay(2200, null, { ref: false })]);
    if (!result) {
      try { await selectFilters(page, task); }
      catch (e) { throw Error(lastError || e.message); }
      result = await Promise.race([match, delay(10000, null, { ref: false })]);
    }
    if (!result) throw Error(lastError || '未收到与全部筛选条件匹配的明细响应');
    return { schema: 1, source: '夸克高考', page_url: url, collected_at: new Date().toISOString(),
      task, ...result.data };
  } finally { await page.close(); }
}

async function availableYears(context, task) {
  const page = await context.newPage();
  try {
    const response = await page.goto(pageUrl(task), { waitUntil: 'domcontentloaded', timeout: 30000 });
    if (!response?.ok()) return null;
    const school = await page.locator('.header-card-title .qk-title-text').first().innerText({ timeout: 10000 });
    if (school.trim() !== task.school) return null;
    const initial = await page.evaluate(() => window.__INITIAL_PROPS__?.initialData);
    if (!initial || initial.cur_province !== task.province) return null;
    const result = {};
    for (const [kind, config] of Object.entries(tables)) {
      const data = jsonValue(initial[config.field]);
      if (data?.prov !== task.province || !data.prov_map_year || !Array.isArray(data.prov_map_year[task.province])) continue;
      result[kind] = { years: data.prov_map_year[task.province].map(String),
        batches: data.prov_year_map_batch };
    }
    return result;
  } finally { await page.close(); }
}

async function alreadySaved(filename, task) {
  try {
    const old = JSON.parse(await fs.readFile(filename, 'utf8'));
    if (old?.schema !== 1 || old.source !== '夸克高考' || old.page_url !== pageUrl(task) ||
        !Object.entries(task).every(([key, value]) => old.task?.[key] === value)) return false;
    validateRows(old.records, task);
    return true;
  } catch (e) {
    if (e.code && e.code !== 'ENOENT') throw e;
    return false;
  }
}

async function run() {
  const { values: o } = parseArgs({ options: {
    schools: { type: 'string' }, 'school-source': { type: 'string' }, limit: { type: 'string' },
    provinces: { type: 'string' }, years: { type: 'string' }, batch: { type: 'string', default: '本科批' },
    subjects: { type: 'string', default: '首选物理' }, kinds: { type: 'string', default: 'group,major' },
    output: { type: 'string', default: path.join(__dirname, 'output/quark') },
    refresh: { type: 'boolean' }, help: { type: 'boolean' },
  } });
  if (o.help) {
    console.log('node data_scraper/batch_collect.cjs (--schools 北京大学,北京邮电大学 | --school-source db|codes) --provinces 江苏 --years 2025,2026 [--batch 本科批] [--subjects 首选物理,首选历史] [--kinds group,major,plan] [--limit 学校数] [--output 目录] [--refresh]');
    return;
  }
  let schools = await schoolsFor(o);
  if (o.limit !== undefined) {
    if (!/^[1-9]\d*$/.test(o.limit)) throw Error('--limit 需为正整数');
    schools = schools.slice(0, Number(o.limit));
  }
  const provinces = list(o.provinces), years = list(o.years), genres = list(o.subjects), kinds = list(o.kinds);
  if ([schools, provinces, years, genres, kinds].some(a => !a.length) || !o.batch.trim()) {
    throw Error('学校、省份、年份、批次、科类、栏目均须非空，见 --help');
  }
  if (years.some(y => !/^\d{4}$/.test(y)) || kinds.some(k => !Object.hasOwn(tables, k))) {
    throw Error('年份需为四位数字，栏目可选 group,major,plan');
  }
  let browser, context;
  const counts = { saved: 0, skipped: 0, unavailable: 0, failed: 0 };
  const availability = new Map();
  try {
    for (const school of schools) for (const province of provinces) for (const year of years)
      for (const genre of genres) for (const kind of kinds) {
        const task = { school, province, year, batch: o.batch, genre, kind };
        const parts = [province, year, school, o.batch, genre, kind];
        if (parts.some(s => s === '.' || s === '..' || /[/\\\x00-\x1f]/.test(s))) throw Error('路径字段含非法字符');
        const filename = path.join(o.output, ...parts) + '.json';
        const label = parts.join(' / ');
        if (!o.refresh && await alreadySaved(filename, task)) {
          counts.skipped++; console.log('已保存', label); continue;
        }
        if (!context) {
          browser = await chromium.launch({ channel: 'chrome' });
          context = await browser.newContext({ locale: 'zh-CN', viewport: { width: 1440, height: 900 } });
        }
        try {
          const cacheKey = JSON.stringify([school, province]);
          if (!availability.has(cacheKey)) {
            try { availability.set(cacheKey, await availableYears(context, task)); }
            catch { availability.set(cacheKey, null); }
          }
          const available = availability.get(cacheKey)?.[kind];
          if (available && !available.years.includes(year)) {
            counts.unavailable++; console.log('年份未列出', label); continue;
          }
          const availableBatches = available?.batches?.[province + '_' + year];
          if (Array.isArray(availableBatches) && !availableBatches.includes(o.batch)) {
            counts.unavailable++; console.log('批次未列出', label); continue;
          }
          const result = await collect(context, task);
          await fs.mkdir(path.dirname(filename), { recursive: true });
          const tmp = filename + '.' + randomUUID() + '.tmp';
          try {
            await fs.writeFile(tmp, JSON.stringify(result, null, 2) + '\n', { flag: 'wx' });
            await fs.rename(tmp, filename);
          } finally { await fs.rm(tmp, { force: true }); }
          counts.saved++; console.log('保存', result.records.length, '条', label);
        } catch (e) {
          counts.failed++; console.error('失败', label, e.message.split('\n')[0]);
        }
        await delay(700);
      }
  } finally { await browser?.close(); }
  console.log(JSON.stringify(counts));
  if (counts.failed) process.exitCode = 1;
}
run().catch(e => { console.error(e.message); process.exitCode = 1; });
