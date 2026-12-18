'use strict';

const byId = id => document.getElementById(id);
const getToken = () => localStorage.getItem('gaokao_auth_token');
const authHeaders = () => ({'Content-Type': 'application/json', Authorization: 'Bearer ' + getToken()});
const resultAccount = bindFillingTab();
if (!resultAccount) location.replace('/');
const uuid = sessionStorage.getItem('gaokao_uuid') || '';
let candidates = [];
let profileSum = {};
let currentFilter = 'all';
let selectedCardIndex = null;
let selectedCardEl = null;
let chartInstance = null;
let reportChart = null;
let isFallbackResult = false;
let listScroll = 0;
let historyRequest = 0;
const narrowLayout = matchMedia('(max-width: 820px)');
const resultLabels = {running: '分析中', waiting: '待补充', completed: '已完成', fallback: '规则备选',
  cancelled: '已取消', failed: '未完成', insufficient_data: '资料不足', ready: '提示'};

function node(tag, text, name) {
  const element = document.createElement(tag);
  if (text != null) element.textContent = text;
  if (name) element.className = name;
  return element;
}

function setBannerMsg(message, phase) {
  byId('ai-banner').dataset.phase = phase;
  byId('ai-state').textContent = resultLabels[phase] || '提示';
  byId('ai-banner-msg').textContent = message;
  byId('result-retry').hidden = phase !== 'failed';
}

function showProfile(profile) {
  profileSum = profile || {};
  const {province, subject_type, gaokao_score, province_rank} = profileSum;
  byId('profile-badge').textContent = [province, subject_type, gaokao_score != null && gaokao_score + ' 分',
    province_rank && '省位次 ' + province_rank.toLocaleString('zh-CN')].filter(Boolean).join(' · ');
  byId('research-chat').href = uuid ? '/chat?profile=' + encodeURIComponent(uuid) : '/chat';
}

function updateCounts() {
  for (const tier of ['冲', '稳', '保']) byId('count-' + tier).textContent = candidates.filter(c => c.tier === tier).length;
  byId('count-all').textContent = candidates.length;
}

function renderCard(candidate, index) {
  const card = node('button', null, 'uni-card');
  card.type = 'button';
  card.id = 'card-' + index;
  card.setAttribute('aria-pressed', 'false');
  const title = node('span', null, 'uni-title');
  title.append(node('strong', candidate.university_name), node('span', candidate.tier || '待评估', 'risk risk-' + candidate.tier));
  card.append(title, node('span', candidate.major_name, 'major-title'));
  const latest = [...(candidate.admission_history || [])].sort((a, b) => b.year - a.year)[0];
  const rank = latest?.min_rank?.toLocaleString('zh-CN') || '—';
  const score = latest?.min_score ?? '—';
  card.append(node('span', latest ? latest.year + ' 年 · 最低分 ' + score + ' · 位次 ' + rank : '暂无历史记录', 'uni-stats'));
  if (candidate.reason || candidate.tier_reason) card.append(node('span', candidate.reason || candidate.tier_reason, 'uni-reason'));
  card.addEventListener('click', () => selectCard(index, card));
  return card;
}

function releaseCharts() {
  chartInstance?.dispose();
  reportChart?.dispose();
  chartInstance = reportChart = null;
}

function renderList() {
  const list = byId('candidates-list');
  releaseCharts();
  selectedCardEl = selectedCardIndex = null;
  document.body.classList.remove('viewing-result');
  byId('detail-panel').classList.add('hidden');
  byId('detail-empty').classList.remove('hidden');
  byId('detail-content').replaceChildren();
  list.replaceChildren();
  for (const [index, candidate] of candidates.entries()) {
    if (currentFilter === 'all' || candidate.tier === currentFilter) list.append(renderCard(candidate, index));
  }
  list.scrollTop = 0;
  if (!list.childElementCount) {
    const empty = node('div', null, 'result-empty');
    const pending = byId('ai-banner').dataset.phase === 'running';
    empty.append(node('p', pending ? '正在筛选院校与专业…' : candidates.length ? '这个分层暂无推荐' : '暂时没有可显示的推荐'));
    if (pending && window.cancelAgentTurn) {
      const cancel = node('button', '停止筛选', 'secondary');
      cancel.addEventListener('click', window.cancelAgentTurn);
      empty.append(cancel);
    }
    list.append(empty);
  } else if (!narrowLayout.matches) {
    const first = list.firstElementChild;
    selectCard(Number(first.id.slice(5)), first);
  }
}

function filterByTier(tier) {
  currentFilter = tier;
  for (const button of document.querySelectorAll('[data-tier]')) button.setAttribute('aria-pressed', String(button.dataset.tier === tier));
  renderList();
}

function tableDate(item) {
  const date = new Date(item.created_at);
  return Number.isFinite(date.getTime()) ? date.toLocaleString('zh-CN') : item.created_at;
}

async function openHistory() {
  const dialog = byId('history-panel');
  const list = byId('history-list');
  const request = ++historyRequest;
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
  list.textContent = '正在读取历史记录…';
  try {
    const res = await fetch('/api/v1/recommend/history', {headers: authHeaders(), signal: AbortSignal.timeout(15000)});
    if (res.status === 401) return exitFillingTab();
    if (!res.ok) throw new Error();
    const {data} = await res.json();
    if (!dialog.open || request !== historyRequest) return;
    list.replaceChildren();
    for (const item of data.items) {
      const summary = item.summary || {};
      const label = [item.fallback && '规则备选', summary.version && '第 ' + summary.version + ' 版', summary.province, summary.subject_type,
        summary.province_rank && '第 ' + summary.province_rank.toLocaleString() + ' 名',
        (summary.candidate_count || 0) + ' 项推荐'].filter(Boolean).join(' · ');
      const card = node('button', null, 'uni-card');
      card.append(node('strong', label), node('span', tableDate(item), 'subtle'));
      card.addEventListener('click', () => {
        const select = byId('agent-versions');
        const known = summary.task_id && summary.task_id === window.gaokaoAgentContext?.task_id &&
          [...select.options].some(option => option.value === String(summary.version));
        if (known) {
          dialog.close();
          select.value = summary.version;
          select.dispatchEvent(new Event('change'));
          select.focus();
        } else loadHistoryResult(item.id);
      });
      list.append(card);
    }
    if (!data.items.length) list.textContent = '暂无历史推荐。';
  } catch {
    if (request === historyRequest) historyError('暂时无法读取推荐记录。', openHistory);
  }
}

function historyError(message, retry) {
  const button = node('button', '重新读取', 'secondary');
  button.type = 'button';
  button.addEventListener('click', retry);
  byId('history-list').replaceChildren(node('p', message, 'form-error'), button);
}

async function loadHistoryResult(resultId) {
  const list = byId('history-list');
  const request = ++historyRequest;
  list.textContent = '正在打开所选记录…';
  try {
    const res = await fetch('/api/v1/recommend/history/' + encodeURIComponent(resultId),
      {headers: authHeaders(), signal: AbortSignal.timeout(15000)});
    if (res.status === 401) return exitFillingTab();
    if (!res.ok) throw new Error();
    const {data} = await res.json();
    if (!byId('history-panel').open || request !== historyRequest) return;
    sessionStorage.setItem('gaokao_uuid', data.profile_uuid);
    sessionStorage.setItem('gaokao_result_id', String(data.id));
    if (data.summary?.task_id) {
      sessionStorage.setItem('gaokao_agent_task', data.summary.task_id);
    } else {
      sessionStorage.removeItem('gaokao_agent_task');
    }
    location.reload();
  } catch {
    if (request === historyRequest) historyError('暂时无法打开这份记录。', () => loadHistoryResult(resultId));
  }
}

async function loadArchivedResult(id) {
  const response = await fetch('/api/v1/recommend/history/' + encodeURIComponent(id),
    {headers: authHeaders(), signal: AbortSignal.timeout(15000)}).catch(() => {
    throw new Error('连接中断，请检查网络后重新读取。');
  });
  if (response.status === 401) return exitFillingTab();
  if (!response.ok) throw new Error('无法打开这份推荐记录。');
  const {data} = await response.json();
  candidates = data.result.candidates || [];
  isFallbackResult = !!data.fallback;
  showProfile(data.summary);
  updateCounts();
  byId('result-chat').hidden = true;
  setBannerMsg(isFallbackResult ? '正在查看历史规则备选，个性化筛选未完成。' : '正在查看已保存的推荐。可以将填报条件带入新对话继续提问。',
    isFallbackResult ? 'fallback' : 'completed');
  renderList();
}

function selectCard(index, card) {
  if (index === selectedCardIndex && !narrowLayout.matches) return;
  if (narrowLayout.matches) listScroll = window.scrollY;
  selectedCardEl?.setAttribute('aria-pressed', 'false');
  selectedCardEl = card;
  selectedCardIndex = index;
  card.setAttribute('aria-pressed', 'true');
  byId('detail-empty').classList.add('hidden');
  byId('detail-panel').classList.remove('hidden');
  document.body.classList.toggle('viewing-result', narrowLayout.matches);
  const candidate = candidates[index];
  try {
    const history = [...(candidate.admission_history || [])].sort((a, b) => a.year - b.year);
    renderDetailPanel(candidate, history);
  } catch {
    byId('detail-content').textContent = '暂时无法显示这所学校的录取记录，请重新选择。';
    selectedCardIndex = null;
  }
  byId('detail-section').scrollTop = 0;
  if (narrowLayout.matches) {
    window.scrollTo(0, 0);
    byId('back-to-list').focus({preventScroll: true});
  }
}

function returnToList() {
  document.body.classList.remove('viewing-result');
  selectedCardEl?.focus({preventScroll: true});
  window.scrollTo(0, listScroll);
}

for (const tab of document.querySelectorAll('[data-tier]')) tab.addEventListener('click', () => filterByTier(tab.dataset.tier));
byId('back-to-list').addEventListener('click', returnToList);
byId('result-history').addEventListener('click', openHistory);
byId('result-logout').addEventListener('click', exitFillingTab);
byId('close-history').addEventListener('click', () => byId('history-panel').close());
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && narrowLayout.matches && !byId('history-panel').open &&
      document.body.classList.contains('viewing-result')) returnToList();
});
narrowLayout.addEventListener('change', () => {
  if (narrowLayout.matches) {
    listScroll = 0;
    document.body.classList.remove('viewing-result');
  } else if (!selectedCardEl) renderList();
});
window.addEventListener('resize', () => {
  if (narrowLayout.matches && !document.body.classList.contains('viewing-result')) return;
  chartInstance?.resize();
  reportChart?.resize();
});

function escapeText(value) {
  return node('span', value ?? '').innerHTML;
}

function renderDetailPanel(c, history) {
  const content = byId('detail-content');
  const userRank = profileSum.province_rank || 0;
  const tierLabel = ['冲', '稳', '保'].includes(c.tier) ? c.tier : '待评估';
  const tierClass = 'risk risk-' + tierLabel;
  const years = history.map(h => Number(h.year));
  const minRanks = history.map(h => Number(h.min_rank) || null);
  const latest = history.filter(h => h.min_rank > 0).at(-1);
  const latestRank = latest?.min_rank;
  const rankGap = userRank && latestRank ? userRank - latestRank : null;
  const warnings = Array.isArray(c.warnings) ? c.warnings : [];
  const fitScore = escapeText(c.fit_score ?? '—');
  const riskRatio = c.risk_ratio ? Number(c.risk_ratio).toFixed(3) : '—';
  content.innerHTML = `
    <!-- 院校标题 -->
    <div class="result-card p-5 mb-4">
      <div class="flex items-start justify-between mb-3">
        <div>
          <h2 class="text-xl font-bold result-ink">${escapeText(c.university_name)}</h2>
          <div class="text-sm result-muted mt-1">${[c.city, c.university_type, c.enrollment_type].filter(Boolean).map(escapeText).join(' · ')}</div>
        </div>
        <span class="${tierClass} text-sm px-3 py-1 rounded-full font-bold">${tierLabel}</span>
      </div>
      <div class="result-accent font-medium">${escapeText(c.major_name)}</div>
      ${c.reason && c.reason !== c.tier_reason ? `<div class="mt-3 text-sm result-muted leading-relaxed border-t result-line pt-3">${escapeText(c.reason)}</div>` : ''}
      ${c.strategy_note && !isFallbackResult ? `<div class="mt-2 text-xs result-accent">${escapeText(c.strategy_note)}</div>` : ''}
    </div>

    <!-- 关键数据 -->
    <div class="grid grid-cols-3 gap-3 mb-4">
      <div class="stat-item text-center">
        <div class="result-muted text-xs mb-1">最新最低位次</div>
        <div class="result-ink font-bold text-lg">${escapeText(latestRank?.toLocaleString() || '—')}</div>
        <div class="result-muted text-xs">${latest?.year ? escapeText(latest.year) + ' 年' : '暂无数据'}</div>
      </div>
      <div class="stat-item text-center">
        <div class="result-muted text-xs mb-1">你的位次</div>
        <div class="font-bold text-lg ${rankGap !== null ? (rankGap > 0 ? 'result-negative' : 'result-positive') : 'result-muted'}">
          ${userRank ? escapeText(userRank.toLocaleString('zh-CN')) : '—'}
        </div>
        <div class="result-muted text-xs">${rankGap == null ? '暂无对照' : rankGap === 0 ? '位次相同' :
          (rankGap > 0 ? '靠后 ' : '靠前 ') + Math.abs(rankGap).toLocaleString('zh-CN') + ' 名'}</div>
      </div>
      <div class="stat-item text-center">
        <div class="result-muted text-xs mb-1">匹配分</div>
        <div class="result-ink font-bold text-lg">${fitScore}</div>
        <div class="result-muted text-xs">${isFallbackResult ? '规则参考' : '综合参考'}</div>
      </div>
    </div>

    <div class="grid grid-cols-1 md:grid-cols-2 gap-3 mb-4">
      <div class="stat-item">
        <div class="result-muted text-xs mb-1">录取风险说明</div>
        <div class="text-sm result-copy leading-relaxed">${escapeText(c.tier_reason || '基于历史录取位次和考生位次计算')}</div>
        <div class="text-xs result-muted mt-1">位次比值 ${riskRatio}</div>
      </div>
      <div class="stat-item">
        <div class="result-muted text-xs mb-1">注意事项</div>
        <div class="space-y-1">
          ${(warnings.length ? warnings : ['建议结合招生章程、专业组和调剂规则复核']).map(w => `<div class="text-sm result-copy leading-relaxed">• ${escapeText(w)}</div>`).join('')}
        </div>
      </div>
    </div>

    <!-- 折线图 -->
    <div class="result-card p-4 mb-4">
      <div class="flex items-center justify-between mb-3">
        <h3 class="text-sm font-semibold result-ink">历年录取最低位次变化</h3>
      </div>
      <div id="rank-chart" style="height:220px;width:100%;"></div>
    </div>

    <!-- 历年数据表格 -->
    <div class="result-card p-4 mb-5">
      <h3 class="text-sm font-semibold result-ink mb-3">历年录取明细</h3>
      <div class="overflow-x-auto">
        <table class="w-full text-xs text-left">
          <thead>
            <tr class="result-muted border-b result-line">
              <th class="pb-2 pr-4">年份</th>
              <th class="pb-2 pr-4">最低位次</th>
              <th class="pb-2 pr-4">最低分</th>
              <th class="pb-2">招生人数</th>
            </tr>
          </thead>
          <tbody>
            ${history.map(h => `
            <tr class="border-b result-line">
              <td class="py-2 pr-4 result-copy font-medium">
                ${escapeText(h.year)}
                ${h.major_category ? `<div class="text-xs result-muted mt-0.5">${escapeText(h.major_category)}</div>` : ''}
              </td>
              <td class="py-2 pr-4 ${userRank && h.min_rank && Math.abs(h.min_rank - userRank) <= 1000 ? 'result-accent font-semibold' : 'result-copy'}">${escapeText(h.min_rank?.toLocaleString() || '—')}</td>
              <td class="py-2 pr-4 result-copy">${escapeText(h.min_score || '—')}</td>
              <td class="py-2 result-copy">${escapeText(h.enrollment_count || '—')}</td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>
      <div class="text-xs result-muted mt-2">蓝色位次表示与考生位次相差不超过 1,000 名。</div>
    </div>

    <!-- AI 报告按钮 -->
    <div class="result-card p-4">
      <div class="flex items-center justify-between">
        <div>
          <div class="text-sm font-semibold result-ink">AI 深度分析报告</div>
          <div class="text-xs result-muted mt-1">结合考生条件和历史录取，整理匹配点与待核实的事项</div>
        </div>
        <button id="ai-report-btn" class="ai-report-btn rounded-xl px-4 py-2 text-sm font-medium flex-shrink-0 ml-4">
          生成报告
        </button>
      </div>
      <div id="ai-report-content" class="mt-4 hidden" aria-live="polite"></div>
    </div>
  `;

  byId('ai-report-btn').addEventListener('click', generateAIReport);
  releaseCharts();
  if (!minRanks.some(Boolean) || !window.echarts) {
    byId('rank-chart').textContent = window.echarts ? '暂无可绘制的历年位次记录。' : '暂时无法绘图，请查看下方明细。';
    return;
  }
  const target = byId('rank-chart');
  target.setAttribute('role', 'img');
  target.setAttribute('aria-label', '历史最低位次趋势，具体数值见下方表格');
  chartInstance = echarts.init(target);
  const values = [...minRanks.filter(Boolean), ...(userRank ? [userRank] : [])];
  const padding = Math.max(200, Math.round((Math.max(...values) - Math.min(...values)) * .18));
  const series = [{
    name: '最低录取位次', type: 'line', data: minRanks, symbolSize: 7,
    lineStyle: {color: '#2861ed', width: 2.5}, itemStyle: {color: '#2861ed'},
    areaStyle: {color: {type: 'linear', x: 0, y: 0, x2: 0, y2: 1,
      colorStops: [{offset: 0, color: '#d6e6ff'}, {offset: 1, color: '#ffffff'}]}},
  }];
  if (userRank) series.push({
    name: '考生位次', type: 'line', data: years.map(() => userRank), symbol: 'none',
    lineStyle: {color: '#da8122', type: 'dashed', width: 2}, itemStyle: {color: '#da8122'},
  });
  chartInstance.setOption({
    animation: !matchMedia('(prefers-reduced-motion: reduce)').matches,
    tooltip: {trigger: 'axis', confine: true, valueFormatter: n => n?.toLocaleString('zh-CN') || '暂无数据'},
    legend: {textStyle: {color: '#586a84'}, bottom: 0},
    grid: {left: 9, right: 16, top: 16, bottom: 38, containLabel: true},
    xAxis: {type: 'category', data: years, axisTick: {show: false}, axisLine: {lineStyle: {color: '#d6deec'}},
      axisLabel: {color: '#586a84'}},
    yAxis: {type: 'value', inverse: true, min: Math.max(1, Math.min(...values) - padding), max: Math.max(...values) + padding,
      splitNumber: 4, axisLabel: {color: '#586a84', formatter: v => v.toLocaleString('zh-CN')},
      splitLine: {lineStyle: {color: '#edf2f8'}}},
    series,
  });
}

function renderModelReport(box, html) {
  const template = document.createElement('template');
  template.innerHTML = typeof html === 'string' ? html : '';
  const body = document.createElement('div');
  body.className = 'border-t result-line pt-4';
  const allowed = new Set([
    'article', 'section', 'div', 'p', 'span', 'h2', 'h3', 'h4', 'h5',
    'strong', 'b', 'em', 'small', 'br', 'hr', 'ul', 'ol', 'li',
    'table', 'thead', 'tbody', 'tr', 'th', 'td',
  ]);
  let chartContainer = null;

  function copyContent(source, target) {
    for (const child of source.childNodes) {
      if (child.nodeType === Node.TEXT_NODE) {
        target.append(document.createTextNode(child.textContent));
      } else if (allowed.has(child.localName) && child.namespaceURI === 'http://www.w3.org/1999/xhtml') {
        const copy = document.createElement(child.localName);
        if (child.getAttribute('id') === 'dynamic-chart-container') {
          if (chartContainer) continue;
          copy.style.width = '100%';
          copy.style.height = '350px';
          copy.id = 'dynamic-chart-container';
          chartContainer = copy;
        } else {
          copyContent(child, copy);
        }
        target.append(copy);
      }
    }
  }

  copyContent(template.content, body);
  if (!body.textContent.trim()) throw new Error('模型没有生成可显示的报告');
  box.replaceChildren(body);
  if (chartContainer && chartInstance) {
    reportChart?.dispose();
    reportChart = echarts.init(chartContainer);
    reportChart.setOption(chartInstance.getOption());
  }
}

async function generateAIReport() {
  const c = candidates[selectedCardIndex];
  if (!c) return;
  const btn = byId('ai-report-btn');
  const box = byId('ai-report-content');
  btn.disabled = true;
  btn.textContent = '正在生成…';
  box.classList.remove('hidden');
  box.innerHTML = `
    <div class="flex items-center gap-3 py-4">
      <div class="spinner"></div>
      <span class="result-accent text-sm">AI 正在根据考生条件和历史记录整理报告…</span>
    </div>`;

  try {
    const res = await fetch('/api/v1/detail/ai-report', {
      method: 'POST',
      headers: authHeaders(),
      body: JSON.stringify({ uuid, university_id: c.university_id, major_name: c.major_name, university_data: c,
        ...(window.gaokaoAgentContext || {}) }),
    });

    if (res.status === 401) return exitFillingTab();
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : '请稍后重试。');
    }

    const json = await res.json();
    if (json.code !== 200) throw new Error(json.detail || '报告生成失败');

    if (box.isConnected) renderModelReport(box, json.data.html);
  } catch(e) {
    const error = document.createElement('div');
    error.className = 'result-negative text-sm py-3';
    error.textContent = '未能生成报告，' + e.message;
    if (!box.isConnected) return;
    box.replaceChildren(error);
    btn.disabled = false;
    btn.textContent = '重新生成';
    return;
  }
  btn.textContent = '已生成';
}
