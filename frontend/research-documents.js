'use strict';

let currentArtifact = null;

function artifactTitle(artifact) {
  if (artifact.rows) return `志愿方案 · 第 ${artifact.plan_version || 1} 版`;
  if (artifact.role === 'reviewer') return '方案审核';
  return (ROLES[artifact.role] || '研究') + '报告';
}

function artifactSummary(artifact) {
  if (artifact.role === 'reviewer') {
    return {pass: '审核通过，查看仍待核实的事项', revise: '需要修正', insufficient_data: '资料不足'}[artifact.verdict] || '查看审核结果';
  }
  return artifact.findings || artifact.strategy || '';
}

function planUrl(session, artifact) {
  return '/plans?' + new URLSearchParams({session, plan: artifact});
}

function planLink(plan) {
  const link = element('a', '查看本轮志愿方案', 'document-link');
  link.href = planUrl(sid, plan.artifact_id);
  return link;
}

function latestVersion(plans, session) {
  return plans.filter(p => p.session_id === session)
    .reduce((latest, p) => !latest || p.version > latest.version ? p : latest, null);
}

async function openPlanLibrary() {
  document.title = '志愿方案 · 高考 Agent';
  const query = new URLSearchParams(location.search);
  const {plans} = await api('/plans');
  const requested = query.get('plan');
  const sourceSession = query.get('session') || query.get('from');
  const selected = requested
    ? plans.find(p => p.artifact_id === requested && p.session_id === sourceSession)
    : latestVersion(plans, sourceSession) || plans[0];
  const library = $('plan-library');
  library.replaceChildren(element('h2', '已保存的志愿方案'));
  const versions = element('select', null, 'plan-versions');
  versions.setAttribute('aria-label', '切换已保存的志愿方案');
  if (!selected) versions.add(new Option('选择其他方案', ''));
  versions.addEventListener('change', () => {
    if (versions.value) location.assign(versions.value);
  });
  for (const plan of plans) {
    const link = element('a', null, 'plan-entry');
    link.href = planUrl(plan.session_id, plan.artifact_id);
    if (plan === selected) link.setAttribute('aria-current', 'page');
    const label = plan.conversation_title || plan.major_scope || (plan.first_school && '首项 · ' + plan.first_school) || plan.title || '我的志愿表';
    const shortDate = plan.created_at ? new Date(plan.created_at * 1000).toLocaleDateString('zh-CN') + ' · ' : '';
    versions.add(new Option('第 ' + (plan.version || 1) + ' 版 · ' + shortDate + label, link.href, false, plan === selected));
    link.title = label;
    link.append(element('strong', label), element('span',
      [plan.year && plan.year + ' 年', '第 ' + (plan.version || 1) + ' 版', plan.count + ' 项', plan.archived && '已归档'].filter(Boolean).join(' · ')));
    if (plan.change_summary) link.append(element('span', plan.change_summary));
    if (plan.created_at) link.append(element('time', new Date(plan.created_at * 1000).toLocaleString('zh-CN',
      {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'})));
    library.append(link);
  }
  if (plans.length && (plans.length > 1 || !selected)) library.append(versions);
  const session = selected?.session_id || query.get('from');
  $('back-to-chat').href = session ? '/?session=' + encodeURIComponent(session) : '/';
  if (!selected) {
    $('export-artifact').hidden = true;
    $('artifact-title').textContent = requested ? '无法打开这份志愿方案' : '还没有志愿方案';
    const empty = element('div', null, 'plan-empty');
    empty.append(icon('file'), element('p', requested ? '可以选择其他已保存的版本。' : '在对话中生成志愿表后，所有版本都会保存在这里。'));
    const start = element('a', '进入志愿研究室', 'action-link');
    start.href = $('back-to-chat').href;
    empty.append(start);
    $('artifact-content').replaceChildren(empty);
    return;
  }
  const detail = await api('/plans/' + encodeURIComponent(session) + '/' + encodeURIComponent(selected.artifact_id));
  const latest = latestVersion(plans, session);
  const editable = !selected.archived && latest === selected && detail.plan.profile_version === detail.profile_version;
  showPlan(detail.plan, detail);
  const name = selected.title || '我的志愿表';
  const version = '第 ' + (selected.version || 1) + ' 版';
  Object.assign(currentArtifact, {session, editable, title: name + ' · ' + version});
  $('artifact-title').replaceChildren(name, ' ', element('span', version, 'version-label'));
  document.title = currentArtifact.title + ' · 高考 Agent';
  const tools = element('div', null, 'plan-edit');
  if (editable) {
    const edit = iconLabel(button('', () => openAdjustment(), 'primary'), 'edit', '调整志愿');
    const talk = element('a', '对话修改');
    talk.title = '回到原对话，直接说出想调整的内容';
    talk.href = $('back-to-chat').href;
    tools.append(edit, talk);
  } else if (selected.archived) {
    tools.append(element('span', '对话已归档。返回原对话并恢复后可以继续修改。', 'subtle'));
  } else if (latest !== selected) {
    const link = element('a', '查看最新版（第 ' + latest.version + ' 版）');
    link.href = planUrl(latest.session_id, latest.artifact_id);
    tools.append(link, element('span', '当前是历史版本，修改以最新版为准。', 'subtle'));
  } else {
    tools.append(element('span', '考生条件已更新。请回到对话按新条件重新生成志愿表。', 'subtle'));
  }
  const print = iconLabel(button('', () => window.print()), 'printer', '打印整表');
  print.title = '打印或另存为 PDF，包含当前版本的所有志愿';
  tools.append(print);
  $('artifact-content').querySelector('.plan-overview').append(tools);
  const previous = latestVersion(plans.filter(p => p.version < selected.version), session);
  if (previous) {
    let changes = $('artifact-content').querySelector('.change-summary');
    if (!changes) {
      changes = element('p', '第 ' + selected.version + ' 版', 'change-summary');
      $('artifact-content').querySelector('.plan-overview').after(changes);
    }
    const compare = iconLabel(button('', () => comparePlans(previous)), 'compare', '对比第 ' + previous.version + ' 版');
    compare.setAttribute('aria-haspopup', 'dialog');
    changes.append(compare);
  }
  if (!selected.archived) $('artifact-content').append(button('围绕这份志愿方案继续', () => {
    try {
      addPlanDraft('请基于这份志愿方案（' + selected.artifact_id + '）继续分析待核实事项。');
    } catch (error) { handleError(error); }
  }, 'secondary'));
}

function addPlanDraft(prompt) {
  const draftKey = key('draft', currentArtifact.session);
  const previous = localStorage.getItem(draftKey) || '';
  const draft = previous.trimEnd().endsWith(prompt) ? previous : [previous.trimEnd(), prompt].filter(Boolean).join('\n');
  if (draft.length > $('message').maxLength) throw new Error('对话草稿过长，请先返回对话整理输入内容。');
  localStorage.setItem(draftKey, draft);
  const url = new URL($('back-to-chat').href);
  url.searchParams.set('draft', '1');
  location.assign(url);
}

// Keep the review's per-candidate evidence in storage. Show identical actions once
// and refer to the original choice numbers even when the table is filtered.
function reviewLines(issues, rows) {
  const positions = new Map(rows.map((row, index) => [row.candidate_id, index + 1]));
  const groups = new Map();
  for (const issue of issues) {
    const key = JSON.stringify([issue.severity, issue.description, issue.requested_action]);
    if (!groups.has(key)) groups.set(key, {issue, ids: new Set()});
    if (issue.candidate_id != null) groups.get(key).ids.add(issue.candidate_id);
  }
  return [...groups.values()].map(({issue, ids}) => {
    const indices = [...ids].map(id => positions.get(id)).filter(Boolean).sort((a, b) => a - b);
    let scope = '';
    if (indices.length && indices.length === ids.size) {
      scope = indices.length === rows.length ? '全部 ' + rows.length + ' 项' : '第 ' + indices.join('、') + ' 项';
    } else if (ids.size) scope = '涉及 ' + ids.size + ' 项';
    const label = issue.severity === 'blocking' ? '需修正' : '待核实';
    return '- ' + label + (scope ? '（' + scope + '）' : '') + '：' + issue.description + '。' + issue.requested_action;
  });
}

function reportBody(report, rows = []) {
  const sections = [report.findings || artifactSummary(report)];
  const issues = report.issues || [];
  if (issues.length) sections.push('## 审核事项', reviewLines(issues, rows).join('\n'));
  const shown = new Set(issues.map(issue => issue.description));
  const missing = [...new Set(report.missing || [])].filter(item => !shown.has(item));
  if (missing.length) sections.push('## 待核实事项', missing.map(item => '- ' + item).join('\n'));
  return sections.filter(Boolean).join('\n\n');
}

function reportSources(report, state) {
  const sections = [];
  const sources = (report.source_ids || []).map(id => state.sources?.[id]).filter(Boolean);
  if (sources.length) {
    for (const source of sources) {
      const title = source.title || [source.university_name, source.major_name, '历史录取'].filter(Boolean).join(' · ');
      sections.push('### ' + title, source.source_id);
      const url = safeLink(source.url);
      if (url) sections.push('[来源链接](' + url + ')');
      if (source.verification === 'unverified') sections.push('网页摘要，适用年度与原文待核实。');
      if (source.text) sections.push(source.text);
      const analysis = report.rank_analyses?.find(item => item.source_id === source.source_id);
      const history = (source.admission_history || []).filter(row => !analysis || analysis.years.includes(row.year));
      if (history.length) {
        sections.push(['| 年份 | 最低位次 | 最低分 | 录取人数 |', '| --- | --- | --- | --- |',
          ...history.map(r => '| ' + [r.year, r.min_rank, r.min_score, r.enrollment_count]
            .map(v => v ?? '暂无').join(' | ') + ' |')].join('\n'));
      }
    }
  }
  return sections.filter(Boolean).join('\n\n');
}

function reportNode(report, state) {
  const title = artifactTitle(report);
  const block = element('section', null, 'inline-report');
  const body = reportBody(report, state.artifacts?.[report.plan_id]?.rows);
  const head = element('div', null, 'report-head');
  head.append(element('h3', title), button('保存 .md', () => downloadDocument(
    ['# ' + title, body, report.source_ids?.length && '## 资料来源', reportSources(report, state)].filter(Boolean).join('\n\n') + '\n',
    title + '-' + report.artifact_id.slice(-8),
    'md', 'text/markdown')));
  block.append(head);
  if (report.profile_version !== state.profile_version) {
    block.append(element('p', '基于历史考生条件 · 第 ' + report.profile_version + ' 版', 'subtle'));
  }
  block.append(answerFragment(body));
  if (report.source_ids?.length) {
    const sources = element('details');
    sources.append(element('summary', '资料来源（' + report.source_ids.length + '）'));
    sources.addEventListener('toggle', () => {
      if (sources.open && sources.childElementCount === 1) {
        sources.append(answerFragment(reportSources(report, state)));
      }
    });
    block.append(sources);
  }
  if (!selectedSession()?.archived) block.append(button('继续研究这份报告', () => {
    if (appendDraft('请基于「' + title + '」（' + report.artifact_id + '）继续分析待核实事项。')) $('message').focus();
  }));
  return block;
}

function formatReferenceRank(value) {
  if (value == null || value === '') return '暂无';
  const rank = Number(value);
  return Number.isFinite(rank) && rank > 0 ? Math.round(rank).toLocaleString('zh-CN') : '暂无';
}

function shortRecommendation(value = '') {
  const reason = (value || '').replace(/^[冲稳保](?:[/／][冲稳保])?(?:档|层|过渡)?(?:[(（][^()（）|｜]{1,8}[)）])?\s*[｜|]\s*/, '');
  const first = reason.split(/[。；;\n]/, 1)[0].trim();
  return first.length > 40 ? first.slice(0, 40).trimEnd() + '…' : first || '—';
}

function furtherJudgement(row, excluded) {
  const judgement = [
    !excluded && row.tradeoffs,
    ...(row.differences || []).filter(reason => !row.reason?.includes(reason)),
  ].filter(Boolean).map(text => text.trim()).filter(text => text && text !== '待核实');
  return judgement.map(text => text.replace(/(^|[。；;，,、])([^。；;，,、]{1,18})待核实(?=[。；;，,、]|$)/g, '$1核对$2'))
    .join('。') || '—';
}

function planStats(stats) {
  const panel = element('div', null, 'plan-stats');
  const summary = element('div', null, 'plan-numbers');
  for (const [label, value] of [['志愿数量', stats.count + ' / ' + stats.capacity], ['覆盖院校', stats.schools + ' 所'],
    ['历史可覆盖', stats.reachable + ' 项']]) {
    const item = element('div');
    item.append(element('span', label), element('strong', value));
    summary.append(item);
  }
  const risk = element('div', null, 'tier-distribution');
  const labels = element('div', null, 'tier-labels');
  const bar = element('div', null, 'tier-bar');
  bar.setAttribute('aria-hidden', 'true');
  for (const tier of ['冲', '稳', '保']) {
    const count = stats.tiers[tier] || 0;
    labels.append(element('span', tier + ' ' + count, 'tier tier-' + tier));
    if (count) {
      const segment = element('span', null, 'tier-' + tier);
      segment.style.flex = String(count);
      bar.append(segment);
    }
  }
  risk.append(labels, bar);
  panel.append(summary, risk);
  return panel;
}

function statsNotes(artifact) {
  const stats = artifact.coverage;
  if (!stats) return [];
  const lines = [];
  if (artifact.planning) {
    const {pool_size, review_ids} = artifact.planning;
    const revisions = Math.max(0, (review_ids?.length || 1) - 1);
    lines.push('从 ' + pool_size + ' 个候选中选取并排列了 ' + stats.count + ' 项志愿。' +
      (revisions ? '根据审核意见修订了 ' + revisions + ' 次。' : ''));
  }
  lines.push('参考位次取目标年前最近三个有记录年份的有效最低位次中位数。与考生位次相比，低于 95% 为冲，95% 至 110% 为稳，高于 110% 为保。',
    '历史可覆盖表示考生位次达到或优于历史最低位次的中位数和最近一次有效记录。历史分层不保证录取。');
  if (stats.extended) lines.push(stats.extended + ' 项的参考位次数值超过考生位次的 130%，属于扩大保底范围。');
  if (artifact.gaokao_score != null) lines.push('按省位次对照历史录取记录，跨年分数仅供辅助参考。');
  return lines;
}

function reachLabel(risk) {
  if (typeof risk?.reachable !== 'boolean') return '';
  if (risk.reachable) return '历史可覆盖';
  if (risk.rank_margin < 0) return '还差约 ' + formatReferenceRank(-risk.rank_margin) + ' 名';
  return '未达最近位次';
}

function choiceCells(artifact, rows, excluded, fullText = false) {
  const graded = !excluded && rows.some(row => row.historical_tier);
  const headers = ['顺序', '学校', '专业', '位次参考', ...(graded ? ['分层', '最近最低分'] : []), '招生类型', '城市',
    excluded ? '排除原因' : '推荐理由', '进一步判断'];
  const data = rows.map((row, index) => {
    const risk = row.historical_risk;
    const label = reachLabel(risk);
    const reference = formatReferenceRank(risk?.reference_rank) + (fullText && graded && label ? ' ' + label : '');
    const tier = (row.historical_tier || '') + (fullText && risk?.extended ? ' 扩大' : '');
    return [index + 1, row.university_name, row.major_name, reference,
      ...(graded ? [tier, latestScore(row, artifact.target_year)] : []), row.enrollment_type, row.city,
      fullText || excluded ? row.reason : shortRecommendation(row.reason), furtherJudgement(row, excluded)];
  });
  return {headers, data, graded};
}

function planTables(artifact, expanded = true) {
  const content = document.createDocumentFragment();
  for (const [label, rows, excluded] of [['有序候选', artifact.rows, false], ['条件不符', artifact.excluded || [], true]]) {
    if (!rows.length || (!expanded && excluded)) continue;
    if (expanded) {
      const caption = element('div', null, 'choice-caption');
      caption.append(element('h3', (excluded ? label : '志愿列表') + '（' + rows.length + '）'));
      if (!excluded) caption.append(element('span', '点击学校查看详情和历年录取', 'subtle'));
      content.append(caption);
    }
    const visible = expanded ? rows : rows.slice(0, 3);
    const {headers, data, graded} = choiceCells(artifact, visible, excluded);
    const table = makeTable(headers, data, label);
    table.classList.add('choices');
    if (graded) table.classList.add('graded-choices');
    if (excluded) table.classList.add('excluded-choices');
    for (const [index, line] of table.querySelectorAll('tbody tr').entries()) {
      for (const cell of line.cells) cell.dataset.label = headers[cell.cellIndex];
      if (!graded) continue;
      const cell = line.cells[4];
      const tier = cell.textContent;
      if (['冲', '稳', '保'].includes(tier)) cell.replaceChildren(element('span', tier, 'tier tier-' + tier));
      const risk = rows[index].historical_risk;
      if (typeof risk?.reachable === 'boolean') {
        line.cells[3].append(element('span', ' ' + reachLabel(risk), 'rank-note'));
        if (risk.extended) cell.append(element('span', ' 扩大', 'rank-note'));
      }
    }
    content.append(expanded && !excluded ? choiceFilters(artifact, table) : table);
  }
  return content;
}

function latestScore(row, targetYear) {
  const record = (row.admission_history || []).filter(r => r.min_score > 0 && (!targetYear || r.year < targetYear))
    .sort((a, b) => b.year - a.year)[0];
  return record ? record.min_score + '（' + record.year + '）' : '暂无';
}

function planMessage(plan) {
  const row = element('article', null, 'message assistant plan-result');
  const header = element('div', null, 'report-head');
  header.append(iconLabel(element('h3'), 'file', artifactTitle(plan)));
  const link = planLink(plan);
  link.append(icon('arrow'));
  header.append(link);
  row.append(header);
  if (plan.coverage) row.append(planStats(plan.coverage));
  if (plan.change_summary) row.append(element('p', plan.change_summary, 'subtle'));
  row.append(planTables(plan, false));
  if (plan.rows.length > 3) row.append(element('p', '以上为前 3 项，完整方案共 ' + plan.rows.length + ' 项。', 'subtle'));
  if (plan.excluded?.length) row.append(element('p', '另有 ' + plan.excluded.length + ' 项条件不符，具体原因见完整方案。', 'subtle'));
  return row;
}

function usesUnverifiedSources(artifact, state) {
  return (artifact.source_ids || []).some(id => state.sources[id]?.verification === 'unverified');
}

function showPlan(artifact, state) {
  const title = artifactTitle(artifact);
  currentArtifact = {artifact, title, state};
  $('artifact-title').textContent = title;
  const content = $('artifact-content');
  content.replaceChildren();
  const first = artifact.rows[0] || artifact.excluded?.[0];
  const overview = element('div', null, 'plan-overview');
  const metadata = [
    first?.province, first?.subject_type,
    artifact.gaokao_score != null && '总分 ' + artifact.gaokao_score + ' 分',
    first?.historical_risk?.user_rank && '省位次 ' + first.historical_risk.user_rank.toLocaleString(),
    artifact.target_year && `${artifact.target_year} 年`,
    `考生条件第 ${artifact.profile_version} 版`,
    artifact.profile_version !== state.profile_version && '历史版本',
  ].filter(Boolean).join(' · ');
  currentArtifact.metadata = metadata;
  overview.append(element('p', metadata, 'subtle'));
  content.append(overview);
  const stats = artifact.coverage;
  if (stats) content.append(planStats(stats));
  if (artifact.change_summary) content.append(element('p', '本次修改 · ' + artifact.change_summary, 'change-summary'));
  if (stats && stats.capacity > stats.count) content.append(element('p',
    '剩余 ' + (stats.capacity - stats.count) + ' 个空位。' +
    (artifact.planning ? '符合条件的候选已全部选入。' : '可以在调整志愿中补齐空位。'), 'subtle'));
  if (usesUnverifiedSources(artifact, state)) {
    content.append(element('p', '本成果引用待核实的网页摘要。适用年度、专业组、计划、选科和费用以正式原文为准。', 'subtle'));
  }
  if (artifact.strategy || stats) {
    const strategy = element('details', null, 'plan-strategy');
    strategy.append(element('summary', stats ? '编排依据与分层说明' : '编排依据'));
    if (artifact.strategy) strategy.append(answerFragment(artifact.strategy));
    for (const line of statsNotes(artifact)) strategy.append(element('p', line, 'subtle'));
    content.append(strategy);
  }
  const policySources = new Map();
  content.append(planTables(artifact));
  for (const row of [...artifact.rows, ...(artifact.excluded || [])]) {
    for (const policy of row.qualification?.sources || []) policySources.set(policy.policy_id, policy);
  }
  for (const issue of artifact.issues || []) {
    content.append(element('p', `${issue.severity === 'blocking' ? '需修正' : '待核实'}：${issue.description}\n建议：${issue.requested_action}`, 'pre-line'));
  }
  if (artifact.missing?.length) content.append(element('p', '尚需核实：' + artifact.missing.join('；')));
  const sources = (artifact.source_ids || []).map(id => state.sources[id]).filter(Boolean);
  const references = element('section', null, 'plan-references');
  if (sources.length) {
    references.append(element('h3', `资料来源（${sources.length}）`));
    content.append(references);
  }
  const more = element('details', null, 'more-sources');
  if (sources.length > 3) more.append(element('summary', '查看其余 ' + (sources.length - 1) + ' 条来源'));
  for (const [index, source] of sources.entries()) {
    const card = element('section', null, 'source-card');
    card.append(element('h4', source.title || [source.university_name, source.major_name, '历史录取'].filter(Boolean).join(' · ')));
    if (source.source_id) card.append(element('p', source.source_id, 'subtle source-id'));
    const href = source.url && safeLink(source.url);
    if (href) {
      const anchor = element('a', href);
      anchor.href = href;
      anchor.target = '_blank';
      anchor.rel = 'noopener noreferrer';
      card.append(anchor, element('p', source.authority === 'official_domain' ? '官方域名搜索摘要，原文待核实' : '补充来源摘要，待核实', 'subtle'));
    }
    if (source.text) card.append(element('p', source.text, 'pre-line'));
    if (source.admission_history?.length) card.append(historyTable(source.admission_history));
    (index && sources.length > 3 ? more : references).append(card);
  }
  if (sources.length > 3) references.append(more);
  if (policySources.size) {
    content.append(element('h3', '目标年度招生规则'));
    for (const policy of policySources.values()) {
      const href = safeLink(policy.url);
      const line = element('p');
      const title = policy.title || policy.policy_id;
      if (href) {
        const link = element('a', title);
        link.href = href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        line.append(link, document.createTextNode(' · ' + href));
      } else line.textContent = title;
      content.append(line);
    }
  }
  const review = state.review;
  if (review) {
    const details = element('details', null, 'plan-review');
    details.append(element('summary', '查看方案审核'), answerFragment(reportBody(review, artifact.rows)));
    content.append(details);
  }
  $('export-artifact').hidden = false;
}

function coverageSummary(stats) {
  return [stats.schools + ' 所学校', stats.count + ' / ' + stats.capacity + ' 项',
    ...['冲', '稳', '保'].map(tier => tier + ' ' + stats.tiers[tier]), '历史可覆盖 ' + stats.reachable + ' 项'].join(' · ');
}

function exportArtifact() {
  if (!currentArtifact) return;
  // Use the complete DB snapshot even if a search is active or the phone layout hides columns.
  const {artifact, title, state, metadata} = currentArtifact;
  const sections = [title, metadata];
  if (artifact.coverage) sections.push(coverageSummary(artifact.coverage));
  if (artifact.change_summary) sections.push('本次修改 · ' + artifact.change_summary);
  if (artifact.strategy) sections.push('编排依据\n' + artifact.strategy);
  sections.push(...statsNotes(artifact));
  const policies = new Map();
  for (const [name, rows, excluded] of [['有序候选', artifact.rows, false], ['条件不符', artifact.excluded || [], true]]) {
    if (!rows.length) continue;
    const {headers, data} = choiceCells(artifact, rows, excluded, true);
    const text = [headers, ...data].map(line => line.map(v => String(v ?? '未提供').replace(/[\r\n\t]+/g, ' / ')).join('\t'));
    sections.push(name + '（' + rows.length + '）\n' + text.join('\n'));
    for (const row of rows) for (const source of row.qualification?.sources || []) policies.set(source.policy_id, source);
  }
  for (const issue of artifact.issues || []) sections.push((issue.severity === 'blocking' ? '需修正' : '待核实') + ' · ' +
    issue.description + '\n' + issue.requested_action);
  if (artifact.missing?.length) sections.push('尚需核实\n' + artifact.missing.join('\n'));
  if (usesUnverifiedSources(artifact, state)) sections.push('引用了待核实的网页摘要，报考资格与费用以正式原文为准。');
  if (artifact.source_ids?.length) sections.push('资料来源', reportSources(artifact, state));
  if (policies.size) sections.push('目标年度招生规则', ...[...policies.values()].map(source =>
    [source.title || source.policy_id, safeLink(source.url)].filter(Boolean).join(' ')));
  if (state.review) sections.push('方案审核', reportBody(state.review, artifact.rows));
  downloadDocument(sections.filter(Boolean).join('\n\n'), title, 'txt', 'text/plain');
}

function downloadDocument(text, title, extension, type) {
  const link = element('a');
  const url = URL.createObjectURL(new Blob([text], {type: type + ';charset=utf-8'}));
  link.href = url;
  link.download = title.replace(/[^\p{L}\p{N}]+/gu, '-') + '.' + extension;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Print from the saved snapshot. Leave filters, scroll position, and collapsed sections intact.
window.addEventListener('beforeprint', () => {
  if (!currentArtifact || $('plan-page').hidden) return;
  $('print-plan-page')?.remove();
  const {artifact, metadata, title} = currentArtifact;
  const page = element('article');
  page.id = 'print-plan-page';
  page.append(element('h1', title), element('p', metadata));
  if (artifact.coverage) page.append(element('p', coverageSummary(artifact.coverage)));
  if (artifact.change_summary) page.append(element('p', '本次修改 · ' + artifact.change_summary));
  page.append(element('p', '历史录取仅供参考。正式填报前请核对当年招生计划、专业组、选科要求与费用。'));
  for (const [name, rows, excluded] of [['有序候选', artifact.rows, false], ['条件不符', artifact.excluded || [], true]]) {
    if (!rows.length) continue;
    const {headers, data, graded} = choiceCells(artifact, rows, excluded, true);
    if (graded) for (const row of data) row[3] = row[3].replace(' ', '\n');
    const table = makeTable(headers, data, name).querySelector('table');
    table.classList.toggle('graded', graded);
    page.append(element('h2', name + '（' + rows.length + '）'), table);
  }
  for (const issue of artifact.issues || []) page.append(element('p', [issue.description, issue.requested_action].filter(Boolean).join('。')));
  if (artifact.missing?.length) page.append(element('p', '尚需核实 · ' + artifact.missing.join('、')));
  for (const line of statsNotes(artifact)) page.append(element('p', line));
  document.body.append(page);
});
window.addEventListener('afterprint', () => $('print-plan-page')?.remove());
