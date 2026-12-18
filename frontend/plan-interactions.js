'use strict';

// Filtering and inspection are local views over one immutable saved version.
function choiceFilters(artifact, table) {
  const block = element('div', null, 'choice-browser');
  const toolbar = element('div', null, 'choice-toolbar');
  const label = element('label', null, 'input-box');
  const search = element('input');
  search.type = 'search';
  search.placeholder = '搜索学校、专业、城市';
  search.setAttribute('aria-label', '搜索学校、专业、城市');
  label.append(icon('search'), search);
  const tabs = element('div', null, 'choice-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', '按分层筛选');
  const reset = button('清除筛选', () => {
    search.value = '';
    filter('');
    search.focus();
  });
  const empty = element('div', null, 'empty filter-empty');
  empty.append(element('span', '没有符合条件的志愿'), reset);
  const rows = artifact.rows;
  const lines = [...table.querySelectorAll('tbody tr')];
  const names = rows.map(row => [row.university_name, row.major_name, row.city].join(' ').toLocaleLowerCase());
  const count = element('span', null, 'subtle choice-count');
  count.setAttribute('role', 'status');
  const options = new Map();
  let tier = '';
  function filter(selected) {
    const wasScrolled = block.isConnected && block.getBoundingClientRect().top < 0;
    tier = selected;
    for (const [name, tab] of options) tab.setAttribute('aria-pressed', String(name === selected));
    const words = search.value.trim().toLocaleLowerCase().split(/\s+/);
    let visible = 0;
    for (const [index, line] of lines.entries()) {
      const candidate = rows[index];
      const match = selected === '历史可覆盖' ? candidate.historical_risk?.reachable :
        !selected || candidate.historical_tier === selected;
      line.hidden = !match || !words.every(word => names[index].includes(word));
      if (!line.hidden) visible++;
    }
    count.textContent = visible === rows.length ? '共 ' + visible + ' 项' : '显示 ' + visible + ' / ' + rows.length + ' 项';
    empty.hidden = !!visible;
    table.hidden = !visible;
    table.scrollTop = table.scrollLeft = 0;
    if (wasScrolled) block.scrollIntoView({block: 'start'});
  }
  if (rows.some(row => row.historical_tier)) {
    for (const name of ['', '冲', '稳', '保', '历史可覆盖']) {
      const tab = button(name || '全部', () => filter(name), 'quiet');
      if (name === '历史可覆盖' && !rows.some(r => typeof r.historical_risk?.reachable === 'boolean')) continue;
      options.set(name, tab);
      tabs.append(tab);
    }
    toolbar.append(tabs);
  }
  search.addEventListener('input', () => filter(tier));
  toolbar.append(label, count);
  for (const [index, line] of lines.entries()) {
    function inspect() {
      const visible = rows.map((_, i) => i).filter(i => !lines[i].hidden);
      openChoice(artifact, visible, visible.indexOf(index));
    }
    const school = button(rows[index].university_name, inspect, 'quiet choice-school');
    school.setAttribute('aria-haspopup', 'dialog');
    school.setAttribute('aria-label', '查看第 ' + (index + 1) + ' 项 ' + rows[index].university_name + '的' + rows[index].major_name);
    school.title = '查看志愿详情和历年录取';
    line.cells[1].replaceChildren(school);
    line.addEventListener('click', event => {
      if (!event.target.closest('button, a') && !window.getSelection()?.toString()) inspect();
    });
  }
  filter('');
  block.append(toolbar, table, empty);
  return block;
}

function openChoice(artifact, indices, cursor) {
  const dialog = $('choice-dialog');
  const index = indices[cursor];
  const row = artifact.rows[index];
  const body = $('choice-body');
  const risk = row.historical_risk;
  $('choice-title').textContent = '第 ' + (index + 1) + ' 项志愿';
  const heading = element('div', null, 'choice-name');
  if (row.historical_tier) heading.append(element('span', row.historical_tier, 'tier tier-' + row.historical_tier));
  heading.append(element('h3', row.university_name));
  body.replaceChildren(heading, element('p', [row.major_name, row.city, row.enrollment_type].filter(Boolean).join(' · '), 'choice-subtitle'));
  if (risk?.reference_rank) {
    const indicators = element('div', null, 'choice-rank');
    const lines = [['参考位次', formatReferenceRank(risk.reference_rank)], ['考生位次', formatReferenceRank(risk.user_rank)],
      ['最近最低分', latestScore(row, artifact.target_year)]];
    for (const [name, value] of lines) {
      const stat = element('div');
      stat.append(element('span', name, 'subtle'), element('strong', value));
      indicators.append(stat);
    }
    body.append(indicators);
    if (Number.isFinite(risk.rank_margin)) {
      const gap = Math.abs(risk.rank_margin);
      const direction = gap ? (risk.rank_margin > 0 ? '靠前' : '靠后') + '约 ' + formatReferenceRank(gap) + ' 名' : '持平';
      const recent = risk.annual_comparisons?.at(-1);
      const note = recent ? '最近一次有效记录为 ' + recent.year + ' 年，最低位次 ' +
        formatReferenceRank(recent.historical_min_rank) + '。' : '';
      body.append(element('p', '你的位次与历史参考值相比' + direction + '。' + note, 'subtle rank-explanation'));
    }
  }
  if (row.reason) body.append(element('h4', '推荐理由'), element('p', row.reason, 'pre-line'));
  const judgement = furtherJudgement(row, false);
  if (judgement !== '—') body.append(element('h4', '进一步判断'), element('p', judgement, 'pre-line'));
  if (row.admission_history?.length) {
    body.append(element('h4', '历年录取'), historyTable(row.admission_history));
  }
  body.append(element('p', '历史记录仅供比较。请核对当年的专业组、招生计划、选科要求和费用。', 'subtle'));
  const footer = element('div', null, 'dialog-foot choice-actions');
  for (const [step, name] of [[-1, '上一项'], [1, '下一项']]) {
    const control = button(name, () => {
      openChoice(artifact, indices, cursor + step);
      const next = body.querySelector('[data-step="' + step + '"]');
      (next.disabled ? body.querySelector('[data-step]:enabled') : next)?.focus({preventScroll: true});
    }, 'secondary');
    control.dataset.step = step;
    control.disabled = cursor + step < 0 || cursor + step >= indices.length;
    footer.append(control);
  }
  if (currentArtifact.editable && artifact.rows.length > 1) footer.append(button('调整此项', () => {
    dialog.close();
    openAdjustment(index + 1);
  }, 'primary'));
  body.append(footer);
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

// These actions build editable messages. The agent still previews the change and requires confirmation.
const adjustments = {
  add: '新增院校专业', remove: '删除一项', move: '移动志愿顺序', city: '批量替换城市',
  increase: '增加某个专业', fill: '补齐空位', why: '询问缺少某个专业的原因',
};

function openAdjustment(position = null) {
  const {artifact, editable} = currentArtifact;
  if (!editable) return;
  const kind = $('adjust-kind');
  kind.replaceChildren();
  for (const [value, label] of Object.entries(adjustments)) {
    if (['move', 'remove'].includes(value) && artifact.rows.length < 2) continue;
    if (value === 'fill' && artifact.rows.length >= (artifact.coverage?.capacity || 50)) continue;
    if (value === 'city' && !artifact.rows.some(row => row.city)) continue;
    kind.add(new Option(label, value));
  }
  kind.value = position ? 'move' : 'add';
  kind.onchange = () => adjustmentFields(position);
  adjustmentFields(position);
  $('adjust-dialog').showModal();
}

function adjustmentFields(position) {
  const {rows, coverage} = currentArtifact.artifact;
  const kind = $('adjust-kind').value;
  const wrap = $('adjust-fields');
  wrap.replaceChildren();
  feedback('adjust-error');
  const field = (label, name, options, hint, max = 80) => {
    const block = element('label', label);
    const control = element(options ? 'select' : 'input');
    control.name = name;
    control.required = true;
    if (options) {
      for (const [value, text] of options) control.add(new Option(text, value));
    } else {
      control.placeholder = hint || '';
      control.maxLength = max;
      control.pattern = '.*\\S.*';
    }
    block.append(control);
    wrap.append(block);
    return control;
  };
  const capacity = coverage?.capacity || 50;
  const selected = position ? rows[position - 1] : null;
  if (kind === 'move' || kind === 'remove') {
    const choices = rows.map((r, i) => [i + 1, '第 ' + (i + 1) + ' 项 · ' + r.university_name + ' · ' + r.major_name]);
    const from = field('选择志愿', 'from', choices);
    from.value = position || 1;
    if (kind === 'move') {
      const to = field('移动到', 'to', choices.map(([n]) => [n, '第 ' + n + ' 项']));
      to.value = from.value === '1' ? 2 : 1;
    }
  }
  if (kind === 'city') {
    const cities = [...new Set(rows.map(row => row.city).filter(Boolean))];
    const source = field('将这个城市的全部志愿', 'city', cities.map(city => [city, city]));
    if (selected?.city) source.value = selected.city;
    field('替换到', 'target', null, '输入目标城市', 50);
  }
  if (kind === 'add') field('学校', 'school', null, '例如中山大学', 100);
  if (['add', 'increase', 'why'].includes(kind)) {
    const major = field('专业', 'major', null, '例如软件工程');
    if (kind === 'increase' && selected?.major_name) major.value = selected.major_name;
  }
  if (kind === 'increase') {
    const amount = field('净增加的志愿数', 'amount');
    amount.type = 'number';
    amount.min = 1;
    amount.max = capacity;
    amount.value = 1;
  }
  if (kind === 'fill') wrap.append(element('p', '当前有 ' + (capacity - rows.length) + ' 个空位。将按原范围寻找合适的候选。'));
  if (['add', 'increase'].includes(kind) && rows.length >= capacity) {
    wrap.append(element('p', '当前志愿已满，修改预览会同时列出需要调出的志愿。', 'subtle'));
  }
  $('adjust-form').querySelector('.subtle').textContent = kind === 'why' ? '发送后会查询专业的选择依据，保留原表。' :
    '将要求放入原对话，发送后核对修改预览。确认后才会保存新版本。';
}

async function draftAdjustment(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const control = form.querySelector('[type=submit]');
  const target = currentArtifact;
  if (!target?.editable || control.disabled) return;
  const kind = $('adjust-kind').value;
  const data = Object.fromEntries([...new FormData(form)].map(([name, value]) => [name, value.trim()]));
  if (kind === 'move' && data.from === data.to) return feedback('adjust-error', '请选择不同的目标序号。');
  if (kind === 'city' && data.city.replace(/市$/, '') === data.target.replace(/市$/, '')) {
    return feedback('adjust-error', '请选择不同的目标城市。');
  }
  const row = target.artifact.rows[Number(data.from) - 1];
  const item = row && '第 ' + data.from + ' 项（' + row.university_name + '的' + row.major_name + '）';
  const prompts = {
    add: '请给志愿表增加' + data.school + '的' + data.major + '专业。',
    remove: '请从志愿表中删除' + item + '。',
    move: '请把志愿表的' + item + '移到第 ' + data.to + ' 项。',
    city: '把所有在' + data.city + '的志愿都换成' + data.target + '的志愿。',
    increase: '请再增加 ' + data.amount + ' 个' + data.major + '的志愿。',
    fill: '请按原来的条件补齐志愿表空位。',
    why: '为什么我的志愿表里没有' + data.major + '专业？',
  };
  control.disabled = true;
  try {
    const {plans} = await api('/plans');
    if (!form.closest('dialog').open || target !== currentArtifact) return;
    const latest = latestVersion(plans, target.session);
    if (latest?.artifact_id !== target.artifact.artifact_id || latest.archived) {
      throw new Error('方案已更新或对话已归档。请刷新页面后查看最新版本。');
    }
    addPlanDraft(prompts[kind]);
  } catch (error) {
    if (error.name !== 'AbortError') feedback('adjust-error', error.message);
  } finally {
    control.disabled = false;
  }
}

// Candidate IDs can change when the underlying admissions data is refreshed.
// Match the actual application (including subject and enrollment type).
function compareChoices(previous, current) {
  const keyFor = row => JSON.stringify([row.province, row.subject_type, row.university_id || row.university_name,
    row.major_name, row.enrollment_type]);
  const unmatched = new Set(previous.map((_, index) => index));
  const added = [], moved = [];
  for (const [index, row] of current.entries()) {
    const key = keyFor(row);
    const before = previous.findIndex((old, i) => unmatched.has(i) && keyFor(old) === key);
    if (before === -1) added.push({row, to: index + 1});
    else {
      unmatched.delete(before);
      if (index !== before) moved.push({row, from: before + 1, to: index + 1});
    }
  }
  const removed = [...unmatched].map(index => ({row: previous[index], from: index + 1}));
  return {added, removed, moved};
}

async function comparePlans(previous) {
  const dialog = $('comparison-dialog');
  const box = $('version-comparison');
  const target = currentArtifact;
  const {artifact, session} = target;
  const pending = element('p', '正在读取上一版志愿方案…', 'subtle');
  pending.setAttribute('role', 'status');
  box.replaceChildren(pending);
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  try {
    const data = await api('/plans/' + encodeURIComponent(session) + '/' + encodeURIComponent(previous.artifact_id));
    if (!dialog.open || !pending.isConnected || target !== currentArtifact) return;
    const before = data.plan;
    const {added, removed, moved} = compareChoices(before.rows, artifact.rows);
    const top = element('div', null, 'version-summary');
    const link = element('a', '打开第 ' + previous.version + ' 版');
    link.href = planUrl(session, previous.artifact_id);
    top.append(element('strong', '第 ' + previous.version + ' 版 → 第 ' + artifact.plan_version + ' 版'), link);
    box.replaceChildren(top);
    if (before.profile_version !== artifact.profile_version || before.target_year !== artifact.target_year) {
      box.append(element('p', '两个版本的考生条件或填报年份不同，请结合各自的编排依据查看。', 'subtle'));
    }
    const totals = element('div', null, 'diff-totals');
    totals.append(element('span', '新增 ' + added.length + ' 项'), element('span', '调出 ' + removed.length + ' 项'),
      element('span', '序号变化 ' + moved.length + ' 项'));
    box.append(totals);
    if (!added.length && !removed.length && !moved.length) {
      box.append(element('p', '两版的志愿及顺序一致。推荐理由和录取数据请查看原表。'));
    }
    for (const [label, changes] of [['新增', added], ['调出', removed], ['序号变化', moved]]) {
      if (!changes.length) continue;
      const section = element('details', null, 'version-group');
      section.open = changes !== moved || (!added.length && !removed.length);
      section.append(element('summary', label + '（' + changes.length + '）'));
      if (changes === moved) section.append(element('p', '前面的志愿增减也会影响后续序号。', 'subtle'));
      for (const {row, from, to} of changes) {
        const item = element('div', null, 'version-item');
        const position = from && to ? from + ' → ' + to : '第 ' + (from || to) + ' 项';
        const details = element('div');
        details.append(element('strong', row.university_name), element('p',
          [row.major_name, row.city, row.enrollment_type].filter(Boolean).join(' · '), 'subtle'));
        item.append(element('span', position), details);
        section.append(item);
      }
      box.append(section);
    }
  } catch (error) {
    if (error.name === 'AbortError' || !pending.isConnected || target !== currentArtifact) return;
    pending.textContent = '暂时无法读取上一版。';
    box.append(button('重新读取', () => comparePlans(previous), 'secondary'));
  }
}
