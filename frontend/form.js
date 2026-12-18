'use strict';

const el = id => document.getElementById(id);
const loggedIn = bindFillingTab();
const draftName = 'gaokao_form_draft';
const formInputs = ['province', 'subject_type', 'gaokao_score', 'province_rank', 'math_level', 'english_level',
  'physics_level', 'extra_notes', 'budget-amount'];
const selections = ['likedSubjects', 'dislikedSubjects', 'preferredCities', 'excludedCities',
  'selectedPreferenceIds', 'expandedPreferenceIds'];
let reached = 1;
let admissions;

const MAJOR_DIRECTIONS = [
  {category:'计算机类', majors:'计算机科学与技术、软件工程、网络工程、物联网、大数据、人工智能'},
  {category:'电子信息类', majors:'电子信息工程、通信工程、微电子、集成电路、光电信息'},
  {category:'电气类', majors:'电气工程及其自动化、智能电网、电气工程'},
  {category:'自动化类', majors:'自动化、机器人工程、智能制造、测控技术'},
  {category:'机械类', majors:'机械工程、机械电子、车辆工程、工业设计'},
  {category:'土木建筑类', majors:'土木工程、建筑学、城乡规划、风景园林'},
  {category:'能源与材料类', majors:'新能源、能源动力、储能、材料科学、材料成型'},
  {category:'化工环境类', majors:'化学工程、制药工程、环境工程、安全工程'},
  {category:'数学物理类', majors:'数学、统计学、物理学、应用数学'},
  {category:'生物医学类', majors:'生物科学、生物工程、生物医学工程、药学'},
  {category:'医学类', majors:'临床医学、口腔医学、中医学、护理、医学影像、麻醉'},
  {category:'农林食品类', majors:'农学、动物医学、园艺、林学、食品科学、水产'},
  {category:'金融经济类', majors:'金融学、经济学、财政学、国际经济与贸易、数字经济'},
  {category:'会计管理类', majors:'会计学、财务管理、工商管理、人力资源、物流管理'},
  {category:'法学公安类', majors:'法学、知识产权、公安学、侦查学、监狱学'},
  {category:'教育师范类', majors:'教育学、学前教育、小学教育、特殊教育、体育教育'},
  {category:'语言文学类', majors:'汉语言文学、英语、日语、翻译、商务英语、小语种'},
  {category:'新闻传媒类', majors:'新闻学、传播学、广告学、网络与新媒体、编辑出版'},
  {category:'艺术设计类', majors:'美术、视觉传达、数字媒体艺术、动画、产品设计、环境设计'},
  {category:'公共服务类', majors:'公共管理、行政管理、社会工作、旅游管理、酒店管理、图书情报'},
];
const CITIES_POPULAR = ['北京','上海','广州','深圳','杭州','南京','武汉','成都','西安','重庆','天津','苏州','长沙','合肥','厦门'];
const CITIES_ALL = [...CITIES_POPULAR, '济南','郑州','昆明','贵阳','南宁','哈尔滨','长春','沈阳','大连','乌鲁木齐','拉萨','兰州','西宁','太原','呼和浩特'];
const BUDGET_MAX = 150000;
const PRIORITY_FACTORS = ['专业质量', '就业前景', '城市地域', '学校排名', '科研氛围', '校园环境'];
const PREFERENCE_BUBBLES = [
  {
    id: 'city', label: '城市地域', signal_type: 'explicit_preference',
    children: [
      {id:'city_tier1', label:'一线城市'},
      {id:'city_new_tier1', label:'新一线/省会'},
      {id:'city_near_home', label:'离家近'},
      {id:'city_climate', label:'气候舒适'},
      {id:'city_transport', label:'交通方便'},
      {id:'city_opportunities', label:'城市机会多'},
    ],
  },
  {
    id: 'major_quality', label: '专业质量', signal_type: 'explicit_preference',
    children: [
      {id:'major_discipline', label:'学科实力'},
      {id:'major_practical', label:'课程实用'},
      {id:'major_lab', label:'实验资源'},
      {id:'major_competition', label:'竞赛氛围'},
      {id:'major_industry', label:'行业认可'},
      {
        id:'major_computer', label:'计算机方向',
        children: [
          {id:'cs_ai', label:'人工智能'},
          {id:'cs_software', label:'软件开发'},
          {id:'cs_security', label:'网络安全'},
          {id:'cs_data', label:'数据科学'},
          {id:'cs_embedded', label:'嵌入式/硬件'},
          {id:'cs_graphics', label:'游戏/图形'},
          {id:'cs_product', label:'产品与交互'},
          {id:'cs_research', label:'科研算法'},
        ],
      },
    ],
  },
  {
    id: 'employment', label: '就业前景', signal_type: 'explicit_preference',
    children: [
      {id:'job_salary', label:'薪资潜力'},
      {id:'job_stable', label:'稳定就业'},
      {id:'job_big_company', label:'大厂机会'},
      {id:'job_public', label:'考公考编'},
      {id:'job_internship', label:'实习资源'},
      {id:'job_campus_recruit', label:'校招质量'},
    ],
  },
  {
    id: 'postgrad', label: '升学发展', signal_type: 'explicit_preference',
    children: [
      {id:'pg_recommend', label:'保研率'},
      {id:'pg_exam', label:'考研氛围'},
      {id:'pg_abroad', label:'出国交流'},
      {id:'pg_mentor', label:'导师资源'},
      {id:'pg_path', label:'本硕博路径'},
      {id:'pg_school_level', label:'升学学校层次'},
    ],
  },
  {
    id: 'school_level', label: '学校层次', signal_type: 'explicit_preference',
    children: [
      {
        id:'school_985', label:'985',
        children: [
          {id:'school_985_top', label:'顶尖综合'},
          {id:'school_985_engineering', label:'强工科'},
          {id:'school_985_social', label:'强文社科'},
          {id:'school_985_medical', label:'医学强校'},
        ],
      },
      {
        id:'school_211', label:'211',
        children: [
          {id:'school_211_industry', label:'行业特色'},
          {id:'school_211_region', label:'区域认可'},
          {id:'school_211_stable', label:'就业稳定'},
        ],
      },
      {
        id:'school_double_first', label:'双一流',
        children: [
          {id:'school_dfu', label:'一流大学'},
          {id:'school_dfs', label:'一流学科'},
          {id:'school_major_gt_name', label:'专业强于学校名气'},
        ],
      },
      {id:'school_industry', label:'行业强校'},
      {id:'school_province', label:'省内认可'},
      {id:'school_rank', label:'综合排名'},
    ],
  },
  {
    id: 'life', label: '生活环境', signal_type: 'explicit_preference',
    children: [
      {id:'life_dorm', label:'宿舍环境'},
      {id:'life_canteen', label:'食堂质量'},
      {id:'life_area', label:'校区面积'},
      {id:'life_safety', label:'校园安全'},
      {id:'life_sports', label:'运动设施'},
      {id:'life_convenience', label:'周边便利'},
    ],
  },
  {
    id: 'learning_style', label: '学习方式', signal_type: 'fit_signal',
    children: [
      {id:'learn_hands_on', label:'喜欢动手实践'},
      {id:'learn_research', label:'喜欢深入研究'},
      {id:'learn_team', label:'喜欢团队项目'},
      {id:'learn_explore', label:'喜欢自由探索'},
      {id:'learn_guided', label:'希望有人带着学'},
    ],
  },
  {
    id: 'growth_pace', label: '成长节奏', signal_type: 'fit_signal',
    children: [
      {id:'growth_challenge', label:'希望挑战更高'},
      {id:'growth_safe', label:'希望稳妥一点'},
      {id:'growth_interest', label:'重视兴趣感'},
      {id:'growth_certainty', label:'重视确定性'},
      {id:'growth_transfer', label:'想保留转专业空间'},
    ],
  },
  {
    id: 'cost', label: '费用与培养方式', signal_type: 'explicit_preference',
    children: [
      {id:'cost_normal', label:'普通学费优先'},
      {id:'cost_sino_ok', label:'可接受中外合作'},
      {id:'cost_scholarship', label:'希望奖助学金多'},
      {id:'cost_sensitive', label:'费用敏感'},
    ],
  },
];

// 状态
const state = {
  currentStep: 1,
  postgrad: true,
  sino: false,
  likedSubjects: new Set(),
  dislikedSubjects: new Set(),
  selectedPreferenceIds: new Set(),
  expandedPreferenceIds: new Set(),
  preferredCities: new Set(),
  excludedCities: new Set(),
};

function syncTagGroup(containerId, stateSet, options = {}) {
  document.querySelectorAll(`#${containerId} .tag-btn`).forEach(btn => {
    const value = btn.dataset.value;
    const isLockedLiked = options.lockedLikedSet?.has(value);
    btn.classList.toggle('locked-liked', !!isLockedLiked);
    btn.classList.toggle('active', !isLockedLiked && stateSet.has(value));
    btn.disabled = !!isLockedLiked;
    btn.setAttribute('aria-pressed', String(!isLockedLiked && stateSet.has(value)));
  });
}

function createTagGroup(containerId, items, stateSet, options = {}) {
  const container = document.getElementById(containerId);
  container.innerHTML = '';
  items.forEach(item => {
    const value = typeof item === 'string' ? item : item.category;
    const btn = document.createElement('button');
    btn.className = options.card ? 'tag-btn major-card ' + options.tone : 'tag-btn';
    btn.dataset.value = value;
    if (options.card && typeof item !== 'string') {
      btn.innerHTML = `<span class="major-card-title">${item.category}</span><span class="major-card-desc">${item.majors}</span>`;
    } else {
      btn.textContent = value;
    }
    btn.addEventListener('click', () => {
      if (stateSet.has(value)) {
        stateSet.delete(value);
      } else {
        stateSet.add(value);
        if (options.conflictSet) {
          options.conflictSet.delete(value);
          syncTagGroup(options.conflictContainerId, options.conflictSet, options.conflictSyncOptions || {});
        }
      }
      syncTagGroup(containerId, stateSet, options);
      if (options.card) filterMajors(container.closest('.step-panel'));
      saveDraft();
    });
    container.appendChild(btn);
  });
  syncTagGroup(containerId, stateSet, options);
}

function walkPreferenceNodes(nodes, callback, path = [], root = null) {
  nodes.forEach(node => {
    const currentRoot = root || node;
    const nextPath = [...path, node.label];
    callback(node, nextPath, currentRoot);
    if (node.children?.length) {
      walkPreferenceNodes(node.children, callback, nextPath, currentRoot);
    }
  });
}

function renderPreferenceBubbles() {
  const container = document.getElementById('preference-bubbles');
  if (!container) return;
  container.innerHTML = '';
  PREFERENCE_BUBBLES.forEach(root => {
    const group = document.createElement('div');
    group.className = 'bubble-group';
    group.appendChild(createBubbleButton(root, [root.label], root, 1));
    if (state.expandedPreferenceIds.has(root.id)) {
      group.appendChild(createBubbleRow(root.children || [], [root.label], root, 2));
    }
    container.appendChild(group);
  });
  renderSelectedPreferenceTags();
}

function createBubbleRow(nodes, parentPath, root, depth) {
  const row = document.createElement('div');
  row.className = `bubble-row child depth-${depth}`;
  nodes.forEach(node => {
    row.appendChild(createBubbleButton(node, [...parentPath, node.label], root, depth));
    if (node.children?.length && state.expandedPreferenceIds.has(node.id)) {
      row.appendChild(createBubbleRow(node.children, [...parentPath, node.label], root, depth + 1));
    }
  });
  return row;
}

function createBubbleButton(node, path, root, depth) {
  const btn = document.createElement('button');
  const hasChildren = !!node.children?.length;
  btn.type = 'button';
  btn.className = `bubble-btn ${depth === 1 ? 'root' : ''}`;
  btn.classList.toggle('expanded', hasChildren && state.expandedPreferenceIds.has(node.id));
  btn.classList.toggle('selected', !hasChildren && state.selectedPreferenceIds.has(node.id));
  btn.dataset.preference = node.id;
  btn.textContent = node.label;
  btn.setAttribute(hasChildren ? 'aria-expanded' : 'aria-pressed', String(
    hasChildren ? state.expandedPreferenceIds.has(node.id) : state.selectedPreferenceIds.has(node.id)));
  if (hasChildren) {
    const hint = document.createElement('span');
    hint.className = 'bubble-hint';
    hint.textContent = state.expandedPreferenceIds.has(node.id) ? '收起' : '展开';
    btn.append(hint);
  }
  btn.addEventListener('click', () => {
    if (hasChildren) {
      state.expandedPreferenceIds.has(node.id)
        ? state.expandedPreferenceIds.delete(node.id)
        : state.expandedPreferenceIds.add(node.id);
    } else if (state.selectedPreferenceIds.has(node.id)) {
      state.selectedPreferenceIds.delete(node.id);
    } else {
      state.selectedPreferenceIds.add(node.id);
      reconcilePreferenceConflicts(node.id);
    }
    renderPreferenceBubbles();
    document.querySelector('[data-preference="' + node.id + '"]')?.focus({preventScroll: true});
    saveDraft();
  });
  return btn;
}

function reconcilePreferenceConflicts(selectedId) {
  if (selectedId === 'cost_sino_ok') {
    state.selectedPreferenceIds.delete('cost_normal');
    state.selectedPreferenceIds.delete('cost_sensitive');
  }
  if (selectedId === 'cost_normal' || selectedId === 'cost_sensitive') {
    state.selectedPreferenceIds.delete('cost_sino_ok');
  }
}

function getSelectedPreferenceItems() {
  const items = [];
  walkPreferenceNodes(PREFERENCE_BUBBLES, (node, path, root) => {
    if (!state.selectedPreferenceIds.has(node.id)) return;
    items.push({
      id: node.id,
      label: node.label,
      path,
      depth: path.length,
      category: root.label,
      signal_type: node.signal_type || root.signal_type || 'explicit_preference',
    });
  });
  return items;
}

function renderSelectedPreferenceTags() {
  const container = document.getElementById('selected-preference-tags');
  if (!container) return;
  const items = getSelectedPreferenceItems();
  if (!items.length) {
    container.innerHTML = '<span class="subtle">还没有选择，可展开上方选项。</span>';
    return;
  }
  container.innerHTML = '';
  items.forEach(item => {
    const tag = document.createElement('span');
    tag.className = 'selected-bubble-tag';
    tag.innerHTML = `<span>${item.path.join(' / ')}</span>`;
    const close = document.createElement('button');
    close.type = 'button';
    close.textContent = '×';
    close.setAttribute('aria-label', '移除' + item.label);
    close.addEventListener('click', () => {
      state.selectedPreferenceIds.delete(item.id);
      renderPreferenceBubbles();
      saveDraft();
    });
    tag.appendChild(close);
    container.appendChild(tag);
  });
}

function derivePriorityFactors(preferenceItems) {
  if (!preferenceItems.length) {
    return PRIORITY_FACTORS.map((factor, i) => ({factor, rank: i + 1}));
  }
  const summary = new Map();
  preferenceItems.forEach((item, index) => {
    const current = summary.get(item.category) || {factor: item.category, count: 0, firstIndex: index};
    current.count += 1;
    current.firstIndex = Math.min(current.firstIndex, index);
    summary.set(item.category, current);
  });
  return [...summary.values()]
    .sort((a, b) => b.count - a.count || a.firstIndex - b.firstIndex)
    .map((item, i) => ({factor: item.factor, rank: i + 1}));
}

function derivePersonalityTraits(preferenceItems) {
  const traits = preferenceItems
    .filter(item => item.signal_type === 'fit_signal')
    .map(item => item.label);
  return [...new Set(traits)];
}

function deriveCareerVision(preferenceItems) {
  const careerLabels = preferenceItems
    .filter(item => ['专业质量', '就业前景'].includes(item.category))
    .map(item => item.label);
  const unique = [...new Set(careerLabels)].slice(0, 6);
  return unique.length ? `关注${unique.join('、')}` : '';
}

function deriveAcceptSinoForeign(preferenceItems) {
  const ids = new Set(preferenceItems.map(item => item.id));
  if (ids.has('cost_sino_ok')) return true;
  if (ids.has('cost_normal') || ids.has('cost_sensitive')) return false;
  return state.sino;
}

function initTagGroups() {
  createTagGroup('liked-subjects', MAJOR_DIRECTIONS, state.likedSubjects, {
    card: true,
    tone: 'liked',
    conflictSet: state.dislikedSubjects,
    conflictContainerId: 'disliked-subjects',
    conflictSyncOptions: {
      lockedLikedSet: state.likedSubjects,
    },
  });
  createTagGroup('disliked-subjects', MAJOR_DIRECTIONS, state.dislikedSubjects, {
    card: true,
    tone: 'disliked',
    lockedLikedSet: state.likedSubjects,
  });
  renderCities();
}

function renderCities() {
  createTagGroup('preferred-cities', [...new Set([...CITIES_POPULAR, ...state.preferredCities])], state.preferredCities, {
    conflictSet: state.excludedCities,
    conflictContainerId: 'excluded-cities',
  });
  createTagGroup('excluded-cities', [...new Set([...CITIES_ALL, ...state.excludedCities])], state.excludedCities, {
    conflictSet: state.preferredCities,
    conflictContainerId: 'preferred-cities',
  });
}

function syncAllTagGroups() {
  syncTagGroup('liked-subjects', state.likedSubjects);
  syncTagGroup('disliked-subjects', state.dislikedSubjects, {
    lockedLikedSet: state.likedSubjects,
  });
  syncTagGroup('preferred-cities', state.preferredCities);
  syncTagGroup('excluded-cities', state.excludedCities);
  renderPreferenceBubbles();
}

function budgetLabel() {
  return el('budget-amount').validity.valid ?
    el('budget-amount').valueAsNumber.toLocaleString('zh-CN') + ' 元 / 年' : '请填写 0 至 150,000 元的整数金额';
}

function reviewForm() {
  const review = el('form-review').querySelector('dl');
  review.replaceChildren();
  const entries = [
    ['考试信息', [el('province').value, el('subject_type').value, el('gaokao_score').value + ' 分',
      '第 ' + Number(el('province_rank').value).toLocaleString('zh-CN') + ' 名'].join(' · ')],
    ['学科基础', ['数学' + el('math_level').value, '英语' + el('english_level').value, '物理' + el('physics_level').value].join(' · ')],
    ['喜欢的专业', [...state.likedSubjects].join('、')],
    ['想避开的专业', [...state.dislikedSubjects].join('、')],
    ['报考偏好', getSelectedPreferenceItems().map(item => item.label).join('、')],
    ['优先城市', [...state.preferredCities].join('、')],
    ['排除城市', [...state.excludedCities].join('、')],
    ['费用上限', budgetLabel()],
    ['中外合作', deriveAcceptSinoForeign(getSelectedPreferenceItems()) ? '接受' : '不接受'],
    ['其他要求', el('extra_notes').value.trim()],
  ];
  for (const [term, value] of entries) {
    if (!value) continue;
    const label = document.createElement('dt'), text = document.createElement('dd');
    label.textContent = term;
    text.textContent = value;
    review.append(label, text);
  }
}

function updateBudget() {
  const amount = el('budget-amount');
  if (!amount.validity.valid) return;
  el('budget-slider').value = Math.round(Math.cbrt(amount.valueAsNumber / BUDGET_MAX) * 100);
  el('budget-slider').setAttribute('aria-valuetext', budgetLabel());
}

function saveDraft() {
  if (!loggedIn || el('form-section').hidden) return;
  if (state.currentStep === 5) reviewForm();
  try {
    sessionStorage.setItem(draftName, JSON.stringify({
      step: state.currentStep, reached,
      fields: Object.fromEntries(formInputs.map(id => [id, el(id).value])),
      selected: Object.fromEntries(selections.map(name => [name, [...state[name]]])),
    }));
  } catch {
    el('form-draft-status').textContent = '浏览器无法暂存草稿。请在当前页面完成填写。';
  }
}

function filterMajors(panel) {
  const query = panel.querySelector('input[type=search]').value.trim().toLowerCase();
  let visible = 0;
  for (const item of panel.querySelectorAll('.major-card')) {
    item.hidden = !item.textContent.toLowerCase().includes(query);
    if (!item.hidden) visible++;
  }
  const selected = panel.querySelectorAll('.major-card.active').length;
  panel.querySelector('[role=status]').textContent = (visible ? '' : '无匹配 · ') + '已选 ' + selected + ' 项';
}

function displayStep(step, focus = true) {
  if (step > 1) {
    const invalid = [...el('step-1').querySelectorAll('input, select')].find(field => !field.validity.valid);
    if (invalid) {
      if (state.currentStep !== 1) displayStep(1);
      invalid.reportValidity();
      return;
    }
  }
  reached = Math.max(reached, step);
  state.currentStep = step;
  for (const [i, panel] of document.querySelectorAll('.step-panel').entries()) panel.hidden = i + 1 !== step;
  for (const button of el('steps').children) {
    const n = Number(button.dataset.step);
    button.disabled = n > reached;
    button.classList.toggle('visited', n < step);
    if (n === step) button.setAttribute('aria-current', 'step');
    else button.removeAttribute('aria-current');
  }
  syncAllTagGroups();
  updateBudget();
  if (step === 2 || step === 3) filterMajors(el('step-' + step));
  if (focus) el('step-' + step).querySelector('h2').focus({preventScroll: true});
  window.scrollTo({top: 0, behavior: 'instant'});
  saveDraft();
}

function enterForm(restore) {
  if (!loggedIn) return location.assign('/?next=form');
  let draft;
  try { draft = restore && JSON.parse(sessionStorage.getItem(draftName)); } catch { /* Ignore invalid drafts. */ }
  for (const id of formInputs) {
    const field = el(id);
    const initial = field.tagName === 'SELECT' ? [...field.options].find(o => o.defaultSelected)?.value || field.options[0].value : field.defaultValue;
    field.value = draft?.fields?.[id] ?? initial;
  }
  for (const name of selections) state[name] = new Set(draft?.selected?.[name] || []);
  reached = Math.min(5, Math.max(1, draft?.reached || 1));
  el('hero-section').hidden = true;
  el('form-section').hidden = false;
  for (const search of document.querySelectorAll('.major-query input')) search.value = '';
  el('submit-error').hidden = true;
  initTagGroups();
  updateProvinceNote();
  displayStep(Math.min(reached, Math.max(1, draft?.step || 1)), false);
}

function updateProvinceNote() {
  if (!admissions) return;
  const found = admissions.find(item => item.province === el('province').value && item.subject_type === el('subject_type').value);
  el('province-note').textContent = found?.years.length ? '历年录取库覆盖 ' + found.years.join('、') + ' 年。' :
    '当前录取库暂无该省份与科类的数据，可能无法生成院校推荐。';
}

async function submitProfile() {
  const btn = el('submit-btn');
  if (btn.disabled || !el('budget-amount').reportValidity()) return;
  el('submit-error').hidden = true;
  btn.disabled = true;
  el('form-section').inert = true;
  btn.textContent = '保存中…';
  const token = localStorage.getItem('gaokao_auth_token');
  const budgetMax = el('budget-amount').valueAsNumber;
  const preferenceTree = getSelectedPreferenceItems();
  const acceptPostgrad = preferenceTree.some(item => item.category === '升学发展') || state.postgrad;

  const payload = {
    province:          document.getElementById('province').value,
    subject_type:      document.getElementById('subject_type').value,
    gaokao_score:      parseInt(document.getElementById('gaokao_score').value),
    province_rank:     parseInt(document.getElementById('province_rank').value),
    liked_subjects:    [...state.likedSubjects],
    disliked_subjects: [...state.dislikedSubjects],
    math_level:        document.getElementById('math_level').value,
    english_level:     document.getElementById('english_level').value,
    physics_level:     document.getElementById('physics_level').value,
    personality_traits: derivePersonalityTraits(preferenceTree),
    career_vision:     deriveCareerVision(preferenceTree),
    annual_budget_min: 0,
    annual_budget_max: budgetMax,
    preferred_cities:  [...state.preferredCities],
    excluded_cities:   [...state.excludedCities],
    accept_postgrad:   acceptPostgrad,
    accept_sino_foreign: deriveAcceptSinoForeign(preferenceTree),
    priority_factors:  derivePriorityFactors(preferenceTree),
    preference_tree:   preferenceTree,
    extra_notes:       document.getElementById('extra_notes').value,
  };

  try {
    const response = await fetch('/api/v1/profile', {
      method: 'POST', body: JSON.stringify(payload), signal: AbortSignal.timeout(15000),
      headers: {'Content-Type': 'application/json', Authorization: 'Bearer ' + token},
    });
    if (token !== localStorage.getItem('gaokao_auth_token')) return;
    if (response.status === 401) return exitFillingTab();
    const result = await response.json();
    if (!response.ok || !result.data?.uuid) {
      throw new Error(typeof result.detail === 'string' ? result.detail : '未能保存，请核对填报信息后重试。');
    }
    sessionStorage.setItem('gaokao_uuid', result.data.uuid);
    sessionStorage.removeItem('gaokao_agent_task');
    sessionStorage.removeItem('gaokao_result_id');
    const goal = payload.extra_notes.trim();
    sessionStorage.setItem('gaokao_agent_goal', goal && goal.length <= 2000 ? goal : '根据我的画像和其他要求生成志愿方案');
    sessionStorage.removeItem(draftName);
    location.assign('/result');
  } catch (error) {
    el('submit-error').textContent = error instanceof TypeError || error.name === 'TimeoutError' ?
      '暂时无法连接服务。填写内容已保留，请稍后重试。' : error.message;
    el('submit-error').hidden = false;
    el('form-section').inert = false;
    btn.disabled = false;
    btn.textContent = '保存并开始分析';
  }
}

el('form-login').hidden = loggedIn;
el('form-logout').hidden = !loggedIn;
el('form-logout').addEventListener('click', exitFillingTab);
function showStartOptions() {
  const hasDraft = !!sessionStorage.getItem(draftName);
  el('resume-actions').hidden = !hasDraft;
  el('start-btn').textContent = hasDraft ? '重新填写' : '开始填写';
  el('start-btn').classList.toggle('secondary', hasDraft);
}
showStartOptions();
el('start-btn').addEventListener('click', () => {
  if (!sessionStorage.getItem(draftName)) return enterForm(false);
  const dialog = el('reset-draft');
  dialog.returnValue = '';
  dialog.showModal();
});
el('reset-draft').addEventListener('close', event => {
  if (event.target.returnValue === 'reset') enterForm(false);
});
el('resume-form').addEventListener('click', () => enterForm(true));
el('form-home').addEventListener('click', () => {
  el('form-section').hidden = true;
  el('hero-section').hidden = false;
  showStartOptions();
  (el('resume-actions').hidden ? el('start-btn') : el('resume-form')).focus();
});
for (const step of el('steps').children) step.addEventListener('click', () => displayStep(Number(step.dataset.step)));
for (const btn of document.querySelectorAll('[data-next]')) btn.addEventListener('click', () => displayStep(state.currentStep + 1));
for (const btn of document.querySelectorAll('[data-prev]')) btn.addEventListener('click', () => displayStep(state.currentStep - 1));
for (const id of formInputs) el(id).addEventListener('input', () => {
  if (id === 'province' || id === 'subject_type') updateProvinceNote();
  if (id === 'budget-amount') updateBudget();
  saveDraft();
});
el('budget-slider').addEventListener('input', event => {
  const curved = BUDGET_MAX * Math.pow(event.currentTarget.valueAsNumber / 100, 3);
  el('budget-amount').value = Math.round(curved / 1000) * 1000;
  event.currentTarget.setAttribute('aria-valuetext', budgetLabel());
  saveDraft();
});

for (const button of document.querySelectorAll('[data-city]')) {
  button.addEventListener('click', () => {
    el('city-entry').value = '';
    el('city-entry').setCustomValidity('');
    el('city-dialog').dataset.target = button.dataset.city;
    el('city-title').textContent = button.dataset.city === 'preferred' ? '添加优先城市' : '添加排除城市';
    el('city-dialog').showModal();
  });
}
el('city-cancel').addEventListener('click', () => el('city-dialog').close());
el('city-entry').addEventListener('input', event => event.currentTarget.setCustomValidity(''));
el('city-form').addEventListener('submit', event => {
  event.preventDefault();
  const input = el('city-entry');
  const cities = input.value.split(/[,，、；;\s]+/).map(value => value.replace(/特别行政区$|市$/, '')).filter(Boolean);
  if (!cities.length) {
    input.setCustomValidity('请填写城市名称。');
    input.reportValidity();
    return;
  }
  const preferred = el('city-dialog').dataset.target === 'preferred';
  for (const city of cities) {
    (preferred ? state.preferredCities : state.excludedCities).add(city);
    (preferred ? state.excludedCities : state.preferredCities).delete(city);
  }
  renderCities();
  saveDraft();
  el('city-dialog').close();
});
for (const query of document.querySelectorAll('.major-query input')) {
  query.addEventListener('input', () => filterMajors(query.closest('.step-panel')));
}
el('submit-btn').addEventListener('click', submitProfile);
window.addEventListener('pageshow', event => {
  if (event.persisted && el('submit-btn').disabled) location.reload();
});
if (loggedIn) {
  fetch('/api/v2/agent/coverage', {headers: {Authorization: 'Bearer ' + localStorage.getItem('gaokao_auth_token')}})
    .then(response => response.ok ? response.json() : null)
    .then(info => { admissions = info?.admissions; updateProvinceNote(); })
    .catch(() => { el('province-note').textContent = '暂时无法读取历史数据覆盖范围。'; });
  if (new URLSearchParams(location.search).get('start') === '1') {
    history.replaceState(null, '', '/form');
    enterForm(true);
  }
}
