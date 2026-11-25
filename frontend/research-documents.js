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

async function openPlanLibrary() {
  document.title = '志愿方案 · 高考 Agent';
  const query = new URLSearchParams(location.search);
  const {plans} = await api('/plans');
  const requested = query.get('plan');
  const sourceSession = query.get('session') || query.get('from');
  const selected = requested
    ? plans.find(p => p.artifact_id === requested && p.session_id === sourceSession)
    : plans.find(p => p.session_id === sourceSession) || plans[0];
  const library = $('plan-library');
  library.replaceChildren(element('h2', '已保存的志愿方案'));
  for (const plan of plans) {
    const link = element('a', null, 'plan-entry');
    link.href = planUrl(plan.session_id, plan.artifact_id);
    if (plan === selected) link.setAttribute('aria-current', 'page');
    link.append(element('strong', plan.title || '研究对话'), element('span',
      [plan.year && plan.year + ' 年', '第 ' + (plan.version || 1) + ' 版', plan.count + ' 条候选', plan.archived && '已归档'].filter(Boolean).join(' · ')));
    library.append(link);
  }
  const session = selected?.session_id || query.get('from');
  $('back-to-chat').href = session ? '/?session=' + encodeURIComponent(session) : '/';
  if (!selected) {
    $('export-artifact').hidden = true;
    $('artifact-title').textContent = requested ? '无法打开这份志愿方案' : '还没有志愿方案';
    $('artifact-content').textContent = requested ? '可从已保存的志愿方案中选择其他版本。' : '在对话中保存志愿方案后，即可在这里查看。';
    return;
  }
  const detail = await api('/plans/' + encodeURIComponent(selected.session_id) + '/' + encodeURIComponent(selected.artifact_id));
  showPlan(detail.plan, detail);
  if (!selected.archived) {
    $('artifact-content').append(button('围绕这份志愿方案继续', () => {
      const draftKey = key('draft', selected.session_id);
      const prompt = '请基于这份志愿方案（' + selected.artifact_id + '）继续分析待核实事项。';
      const draft = [localStorage.getItem(draftKey)?.trimEnd(), prompt].filter(Boolean).join('\n');
      if (draft.length > $('message').maxLength) return notify('对话草稿过长，请先返回对话整理输入内容。');
      localStorage.setItem(draftKey, draft);
      location.assign($('back-to-chat').href);
    }, 'secondary'));
  }
  $('artifact-title').textContent = (selected.title || '研究对话') + ' · 第 ' + (selected.version || 1) + ' 版';
}

function reportBody(report) {
  const sections = [report.findings || artifactSummary(report)];
  if (report.issues?.length) {
    sections.push('## 审核事项', report.issues.map(i =>
      '- ' + (i.severity === 'blocking' ? '需修正' : '待核实') + '：' + i.description + '。' + i.requested_action).join('\n'));
  }
  if (report.missing?.length) sections.push('## 待核实事项', report.missing.map(item => '- ' + item).join('\n'));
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
  const body = reportBody(report);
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

function planTables(artifact, showHeadings = true) {
  const content = document.createDocumentFragment();
  for (const [label, rows, excluded] of [['有序候选', artifact.rows, false], ['条件不符', artifact.excluded || [], true]]) {
    if (!rows.length) continue;
    if (showHeadings || excluded) content.append(element('h3', `${label}（${rows.length}）`));
    content.append(makeTable(['顺序', '学校', '专业', '位次参考', '招生类型', '城市',
      excluded ? '排除原因' : '推荐理由', '进一步判断'],
      rows.map((row, index) => [
        index + 1, row.university_name, row.major_name, formatReferenceRank(row.historical_risk?.reference_rank),
        row.enrollment_type, row.city,
        excluded ? row.reason : shortRecommendation(row.reason),
        furtherJudgement(row, excluded),
      ]), label));
  }
  return content;
}

function planMessage(plan) {
  const row = element('article', null, 'message assistant plan-result');
  row.append(planLink(plan), planTables(plan, false));
  return row;
}

function usesUnverifiedSources(artifact, state) {
  return (artifact.source_ids || []).some(id => state.sources[id]?.verification === 'unverified');
}

function showPlan(artifact, state) {
  const title = artifactTitle(artifact);
  currentArtifact = {artifact, title};
  $('artifact-title').textContent = title;
  const content = $('artifact-content');
  content.replaceChildren();
  const first = artifact.rows[0] || artifact.excluded?.[0];
  content.append(element('p', [
    first?.province, first?.subject_type,
    first?.historical_risk?.user_rank && '省位次 ' + first.historical_risk.user_rank.toLocaleString(),
    artifact.target_year && `${artifact.target_year} 年`,
    `考生条件第 ${artifact.profile_version} 版`,
    artifact.profile_version !== state.profile_version && '历史版本',
  ].filter(Boolean).join(' · '), 'subtle'));
  if (usesUnverifiedSources(artifact, state)) {
    content.append(element('p', '本成果引用待核实的网页摘要。适用年度、专业组、计划、选科和费用以正式原文为准。', 'subtle'));
  }
  if (artifact.strategy) {
    const strategy = element('details');
    strategy.append(element('summary', '编排依据'), answerFragment(artifact.strategy));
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
  for (const source of sources) {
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
    references.append(card);
  }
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
    details.append(element('summary', '查看方案审核'), answerFragment(reportBody(review)));
    content.append(details);
  }
  $('export-artifact').hidden = false;
}

function exportArtifact() {
  if (!currentArtifact) return;
  const {title} = currentArtifact;
  const content = $('artifact-content').cloneNode(true);
  for (const control of content.querySelectorAll('button, .draft-error')) control.remove();
  for (const table of content.querySelectorAll('table')) {
    const rows = [...table.rows].map(row => [...row.cells].map(cell => cell.textContent.replace(/[\r\n]+/g, ' / ')).join('\t'));
    table.replaceWith(element('p', rows.join('\n'), 'pre-line'));
  }
  const text = [title, ...[...content.children].map(item => item.innerText || item.textContent)].join('\n\n');
  downloadDocument(text, title, 'txt', 'text/plain');
}

function downloadDocument(text, title, extension, type) {
  const link = element('a');
  const url = URL.createObjectURL(new Blob([text], {type: type + ';charset=utf-8'}));
  link.href = url;
  link.download = title.replace(/[^\p{L}\p{N}]+/gu, '-') + '.' + extension;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
