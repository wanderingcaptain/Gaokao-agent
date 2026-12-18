'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');

// Use the real HTTP, worker, versioning and persistence paths with a scripted
// model over the browser test server's private admissions records.
async function confirmDraft(page, expectedVersion) {
  await page.locator('#send').click();
  const preview = page.locator('#confirmations .confirmation');
  await preview.getByRole('button', {name: '确认并继续'}).waitFor();
  assert.equal(await page.locator('.plan-result').count(), expectedVersion - 1);
  if (expectedVersion > 1) await preview.getByText('修改预览').waitFor();
  if (expectedVersion === 3) {
    const size = page.viewportSize();
    const text = await preview.locator('p').textContent();
    for (const viewport of [{width: 1440, height: 900}, {width: 320, height: 568}]) {
      await page.setViewportSize(viewport);
      const lines = await preview.locator('p').evaluate(p => {
        const css = getComputedStyle(p);
        return parseFloat(css.maxHeight) / parseFloat(css.lineHeight);
      });
      assert.ok(Math.abs(lines - Math.round(lines)) < 0.01, '预览按完整行显示');
      // Computed line boxes can be fractional CSS pixels.
      if (viewport.width === 1440) assert.ok(Math.round(lines) >= 10, '10 行预览应能在桌面完整显示');
    }
    await preview.getByRole('button', {name: '展开全文'}).click();
    const modal = page.locator('#confirmation-dialog');
    assert.equal(await modal.locator('#confirmation-text').textContent(), text);
    assert.ok(await modal.evaluate(d => d.scrollWidth <= d.clientWidth));
    await modal.getByRole('button', {name: '关闭'}).click();
    assert.equal(await page.locator('.plan-result').count(), expectedVersion - 1);
    await page.setViewportSize(size);
  }
  await preview.getByRole('button', {name: '确认并继续'}).click();
  const saved = page.locator('.plan-result').nth(expectedVersion - 1);
  await saved.getByRole('link', {name: '查看本轮志愿方案'}).click();
  await page.locator('#artifact-title').filter({hasText: '第 ' + expectedVersion + ' 版'}).waitFor();
}

async function openSavedPortfolio(page) {
  await page.locator('#message').fill('只学计算机相关专业，生成志愿表');
  await confirmDraft(page, 1);
  const table = page.getByRole('table', {name: '有序候选'});
  assert.equal(await table.locator('tbody tr').count(), 50);
  assert.equal(await table.locator('tbody tr').nth(1).locator('td').nth(1).textContent(), '示例理工大学02');
  const firstId = new URL(page.url()).searchParams.get('plan');
  await page.getByRole('button', {name: '调整志愿', exact: true}).click();
  await page.locator('#adjust-kind').selectOption('move');
  await page.locator('#adjust-fields [name=from]').selectOption('2');
  await page.locator('#adjust-fields [name=to]').selectOption('3');
  await page.locator('#adjust-form [type=submit]').click();
  await page.locator('#workspace').waitFor();
  assert.match(await page.locator('#message').inputValue(), /第 2 项（示例理工大学02.*移到第 3 项/);
  await confirmDraft(page, 2);
  await page.reload();
  await table.waitFor();
  assert.equal(await table.locator('tbody tr').nth(2).locator('td').nth(1).textContent(), '示例理工大学02');
  return firstId;
}

async function verifyPlanUI(browser, base, register) {
  const context = await browser.newContext({viewport: {width: 1440, height: 900}, acceptDownloads: true});
  const page = await context.newPage();
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  try {
    await page.goto(base);
    await register(page, 'planner_ui');
    await page.locator('.suggestion').filter({hasText: '生成志愿表'}).click();
    const profile = page.locator('#profile-form');
    await profile.locator('[name=province]').fill('广东');
    await profile.locator('[name=target_year]').fill('2027');
    await profile.locator('[name=subject_type]').selectOption('物理类');
    await profile.locator('[name=province_rank]').fill('10000');
    await profile.locator('[name=gaokao_score]').fill('630');
    await profile.locator('[name=preferred_cities]').fill('广州');
    for (const subject of ['物理', '化学', '地理']) await profile.getByLabel(subject, {exact: true}).check();
    await profile.getByRole('button', {name: '保存条件'}).click();
    await page.locator('#profile-summary').getByText(/省位次 10,000/).waitFor();
    const firstId = await openSavedPortfolio(page);
    const table = page.getByRole('table', {name: '有序候选'});
    await table.waitFor();
    const visible = table.locator('tbody tr:visible');
    const search = page.getByRole('searchbox', {name: '搜索学校、专业、城市'});
    const tabs = page.locator('.choice-tabs');
    assert.equal(await visible.count(), 50);
    assert.match(await page.locator('.plan-entry[aria-current]').textContent(), /50 项/);
    const compare = page.getByRole('button', {name: '对比第 1 版'});
    await page.route('**/plans/*/' + firstId, route => route.abort(), {times: 1});
    await compare.click();
    const dialog = page.locator('#comparison-dialog');
    await dialog.getByRole('button', {name: '重新读取'}).click();
    await dialog.locator('.diff-totals').waitFor();
    const totals = await dialog.locator('.diff-totals span').allTextContents();
    assert.deepEqual(totals, ['新增 0 项', '调出 0 项', '序号变化 2 项']);
    await dialog.getByText('示例理工大学02', {exact: true}).waitFor();
    await dialog.getByText('2 → 3', {exact: true}).waitFor();
    assert.equal(await dialog.locator('.version-item:visible').count(), 2);
    await dialog.getByRole('link', {name: '打开第 1 版'}).click();
    await page.getByRole('link', {name: '查看最新版（第 2 版）'}).waitFor();
    assert.match(await page.locator('.plan-overview').innerText(), /总分 630 分/);
    assert.equal(await page.getByRole('button', {name: '调整志愿', exact: true}).count(), 0);
    await page.setViewportSize({width: 375, height: 812});
    const versions = page.getByLabel('切换已保存的志愿方案');
    const latest = await versions.locator('option').first().getAttribute('value');
    await versions.selectOption(latest);
    await compare.waitFor();
    await page.setViewportSize({width: 1440, height: 900});
    await tabs.getByRole('button', {name: '历史可覆盖'}).click();
    assert.equal(await visible.count(), 36);
    await tabs.getByRole('button', {name: '稳', exact: true}).click();
    await search.fill('软件 北京');
    await page.getByText('没有符合条件的志愿').waitFor();
    await page.getByRole('button', {name: '清除筛选'}).click();
    assert.equal(await visible.count(), 50);
    await tabs.getByRole('button', {name: '稳', exact: true}).click();
    await search.fill('软件 上海');
    assert.equal(await visible.count(), 7);
    assert.equal(await visible.first().locator('td').first().textContent(), '8');
    await page.evaluate(() => {
      window.addEventListener('beforeprint', () => {
        const sheet = document.querySelector('#print-plan-page');
        window.printCheck = {
          count: sheet.querySelectorAll('table tbody tr').length,
          metadata: sheet.querySelector('p').textContent,
          rank: sheet.querySelector('table.graded tbody tr td:nth-child(4)').textContent,
          last: sheet.querySelector('table tbody tr:last-child').textContent,
        };
      }, {once: true});
    });
    const pdf = await page.pdf({preferCSSPageSize: true});
    assert.ok(pdf.toString('ascii', 0, 5) === '%PDF-');
    const printed = await page.evaluate(() => window.printCheck);
    assert.equal(printed.count, 50);
    assert.match(printed.metadata, /总分 630 分/);
    assert.match(printed.rank, /^\d[\d,]*\n/);
    assert.match(printed.last, /软件工程符合专业方向。可结合上海市的就读成本取舍。/);
    await page.locator('#print-plan-page').waitFor({state: 'detached'});
    assert.equal(await visible.count(), 7);
    for (const width of [1440, 1024, 821, 768, 375, 320]) {
      await page.setViewportSize({width, height: 780});
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      if (width <= 375) assert.ok(await table.evaluate(t => t.scrollWidth <= t.clientWidth));
    }
    await visible.first().getByRole('button').click();
    const choice = page.locator('#choice-dialog');
    await choice.getByRole('heading', {name: '第 8 项志愿'}).waitFor();
    await choice.getByRole('button', {name: '下一项'}).click();
    await choice.getByRole('heading', {name: '第 11 项志愿'}).waitFor();
    await choice.getByRole('button', {name: '调整此项'}).click();
    assert.equal(await page.locator('#adjust-fields [name=from]').inputValue(), '11');
    await page.locator('#adjust-kind').selectOption('city');
    assert.equal(await page.locator('#adjust-fields [name=city]').inputValue(), '上海市');
    await page.locator('#adjust-kind').selectOption('increase');
    assert.equal(await page.locator('#adjust-fields [name=major]').inputValue(), '软件工程');
    await page.keyboard.press('Escape');
    const download = page.waitForEvent('download');
    await page.locator('#export-artifact').click();
    const file = await fs.readFile(await (await download).path(), 'utf8');
    assert.match(file, /总分 630 分/);
    assert.equal(file.split('\n').filter(line => /^\d+\t示例理工大学/.test(line)).length, 50);
    const audit = file.split('\n方案审核\n').at(-1);
    assert.equal(audit.split('专业组与正式填报规则').length, 2);
    assert.match(audit, /全部 50 项/);
    const partialAudit = await page.evaluate(() => {
      const rule = {severity: 'warning', description: '核对校区', requested_action: '查阅当年章程'};
      return reportBody({issues: [3, 1, 1].map(candidate_id => ({candidate_id, ...rule})),
        missing: ['核对校区', '另查学费']}, [1, 2, 3].map(candidate_id => ({candidate_id})));
    });
    assert.match(partialAudit, /第 1、3 项/);
    assert.equal(partialAudit.split('核对校区').length, 2);
    assert.match(partialAudit, /另查学费/);
    assert.match(file, /软件工程符合专业方向。可结合上海市的就读成本取舍。/);
    assert.doesNotMatch(file, /清除筛选|放入对话/);
    const before = await page.evaluate(() => {
      const id = currentArtifact.session;
      localStorage.setItem(key('draft', id), '保留原有草稿');
      return {id, marker: key('draft', id)};
    });
    await page.getByRole('button', {name: '调整志愿', exact: true}).click();
    await page.locator('#adjust-kind').selectOption('city');
    await page.locator('#adjust-fields [name=target]').fill('广州');
    await page.locator('#adjust-form [type=submit]').click();
    await page.getByText('请选择不同的目标城市。').waitFor();
    await page.locator('#adjust-fields [name=target]').fill('杭州');
    await page.locator('#adjust-form [type=submit]').click();
    await page.locator('#workspace').waitFor();
    assert.equal(new URL(page.url()).searchParams.get('session'), before.id);
    assert.equal(await page.locator('#message').inputValue(), '保留原有草稿\n把所有在广州市的志愿都换成杭州的志愿。');
    assert.equal(await page.evaluate(() => current.state.plans.length), 2);
    await page.locator('#message').clear();
    await page.setViewportSize({width: 1024, height: 768});
    await page.locator('#plans-home').click();
    const adjust = page.getByRole('button', {name: '调整志愿', exact: true});
    await adjust.click();
    await page.locator('#adjust-kind').selectOption('remove');
    await page.locator('#adjust-fields [name=from]').selectOption('50');
    await page.locator('#adjust-form [type=submit]').click();
    await confirmDraft(page, 3);
    assert.equal(await visible.count(), 49);
    await page.getByRole('button', {name: '对比第 2 版'}).click();
    await dialog.getByText('调出 1 项', {exact: true}).waitFor();
    await dialog.getByText('示例理工大学50', {exact: true}).waitFor();
    await page.keyboard.press('Escape');
    await adjust.click();
    await page.locator('#adjust-fields [name=school]').fill('示例理工大学50');
    await page.locator('#adjust-fields [name=major]').fill('软件工程');
    await page.locator('#adjust-form [type=submit]').click();
    await confirmDraft(page, 4);
    assert.equal(await visible.count(), 50);
    await page.getByRole('button', {name: '对比第 3 版'}).click();
    await dialog.getByText('新增 1 项', {exact: true}).waitFor();
    await dialog.getByText('示例理工大学50', {exact: true}).waitFor();
    await page.keyboard.press('Escape');
    await adjust.click();
    await page.locator('#adjust-kind').selectOption('why');
    await page.locator('#adjust-fields [name=major]').fill('临床医学');
    await page.locator('#adjust-form [type=submit]').click();
    await page.locator('#send').click();
    await page.locator('.message.assistant .message-text').filter({hasText: /第 4 版未列入临床医学。.*历史库未查到/}).last().waitFor();
    await page.reload();
    await page.locator('#workspace').waitFor();
    assert.equal(await page.evaluate(() => current.state.plans.length), 4);
    assert.equal(await page.locator('.plan-result').count(), 4);
    console.log('已从隔离数据库核对完整志愿方案、排序、删除与恢复、版本对比、专业解释、打印和下载。');
    assert.deepEqual(errors, []);
  } finally {
    await context.close();
  }
}

module.exports = {openSavedPortfolio, verifyPlanUI};
