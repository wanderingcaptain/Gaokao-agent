/* Persistent planning task UI. Server owns conversation and plan versions. */
(() => {
  let taskId = sessionStorage.getItem('gaokao_agent_task');
  let snapshot = null;
  let busy = false;
  let unconfirmed = null;
  let pollTimer = null;
  let refreshNumber = 0;
  let initialResultId = sessionStorage.getItem('gaokao_result_id');
  const el = id => document.getElementById(id);
  const split = value => value.split(/[,，、]/).map(s => s.trim()).filter(Boolean);
  async function api(path, options = {}) {
    const controller = new AbortController();
    // Limit connection time only. A submitted task may stream for much longer.
    const timeout = setTimeout(() => controller.abort(), 15000);
    let response;
    try {
      response = await fetch('/api/v1/agent' + path, {
        ...options, headers: authHeaders(), cache: 'no-store', signal: controller.signal,
      });
    } catch {
      throw new Error('连接中断，请检查网络。');
    } finally {
      clearTimeout(timeout);
    }
    if (response.status === 401) {
      exitFillingTab();
      throw new Error('请重新登录');
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败，请检查填报条件');
    }
    return response;
  }
  function status(message, phase = 'failed') {
    setBannerMsg(message, phase);
    if (phase === 'waiting') el('result-chat').open = true;
    if (!candidates.length) renderList();
  }
  function displayPlan(plan) {
    window.gaokaoAgentContext = {task_id: taskId, profile_version: plan.profile_version};
    showProfile((snapshot.state.profiles[plan.profile_version - 1] || snapshot.state.profiles.at(-1)).basic_info);
    candidates = plan.candidates || [];
    isFallbackResult = !!plan.fallback;
    const previous = plan.version !== snapshot.state.plans.at(-1).version;
    el('version-note').hidden = !previous;
    if (previous && plan.result_id) sessionStorage.setItem('gaokao_result_id', String(plan.result_id));
    else sessionStorage.removeItem('gaokao_result_id');
    if (!busy) {
      const phase = !candidates.length ? 'insufficient_data' : isFallbackResult ? 'fallback' : 'completed';
      const message = isFallbackResult ? '个性化分析未完成。以下按历史位次筛选，请核实是否符合你的偏好。' :
        plan.message === 'Agent 推荐完成' ? '推荐已更新，可以查看录取趋势或继续提问。' : plan.message;
      setBannerMsg(message || '方案已更新。', phase);
    }
    updateCounts();
    filterByTier('all');
  }
  function fillEditor(profile) {
    const c = profile.constraints || {}, a = profile.academic_preferences || {};
    el('agent-cities').value = (c.preferred_cities || []).join('，');
    el('agent-excluded').value = (c.excluded_cities || []).join('，');
    el('agent-majors').value = (a.liked_subjects || []).join('，');
    el('agent-disliked').value = (a.disliked_subjects || []).join('，');
    el('agent-budget').value = c.annual_budget_max ?? 150000;
    el('agent-cooperation').checked = !!c.accept_sino_foreign;
  }
  function editedProfile() {
    const p = snapshot.state.profiles.at(-1);
    return {...p.basic_info, ...p.academic_preferences, ...p.constraints,
      personality_traits: p.personality?.traits || [],
      career_vision: p.personality?.career_vision || '',
      priority_factors: p.priority_factors || [], preference_tree: p.preference_tree || [],
      extra_notes: p.extra_notes || '',
      preferred_cities: split(el('agent-cities').value),
      excluded_cities: split(el('agent-excluded').value),
      liked_subjects: split(el('agent-majors').value),
      disliked_subjects: split(el('agent-disliked').value),
      annual_budget_max: Number(el('agent-budget').value),
      accept_sino_foreign: el('agent-cooperation').checked};
  }
  function acknowledgeSubmission() {
    if (!unconfirmed) return;
    sessionStorage.removeItem('gaokao_result_id');
    el('agent-edit').checked = false;
    el('agent-submit-error').hidden = true;
    if (el('agent-input').value.trim() === unconfirmed.content) el('agent-input').value = '';
    unconfirmed = null;
  }
  async function refresh() {
    clearTimeout(pollTimer);
    const index = ++refreshNumber;
    const next = await (await api('/tasks/' + taskId)).json();
    if (index !== refreshNumber) return;
    if (unconfirmed && next.turns.some(t => t.request_id === unconfirmed.request_id)) acknowledgeSubmission();
    const newlySaved = snapshot && next.state.plans.length > snapshot.state.plans.length;
    snapshot = next;
    busy = snapshot.status === 'running';
    el('agent-send').disabled = busy;
    el('agent-cancel').disabled = !busy;
    el('result-preferences').inert = busy;
    const box = el('agent-conversation');
    box.replaceChildren();
    for (const message of snapshot.state.conversation) {
      const row = document.createElement('p');
      row.textContent = (message.role === 'user' ? '你：' : '助手：') + message.content;
      box.appendChild(row);
    }
    box.scrollTop = box.scrollHeight;
    const select = el('agent-versions');
    const selected = select.value;
    select.replaceChildren();
    el('version-label').hidden = !snapshot.state.plans.length;
    for (const plan of snapshot.state.plans) {
      const option = document.createElement('option');
      option.value = plan.version;
      option.textContent = '版本 ' + plan.version + (plan.fallback ? '（规则备选）' : '');
      select.appendChild(option);
    }
    if (snapshot.state.plans.length) {
      const previous = snapshot.state.plans.find(p => String(p.version) === selected);
      const requested = snapshot.state.plans.find(p => initialResultId && String(p.result_id) === initialResultId);
      const plan = (!newlySaved && (requested || previous)) || snapshot.state.plans.at(-1);
      initialResultId = null;
      select.value = plan.version;
      if (newlySaved || !previous) displayPlan(plan);
    } else {
      showProfile(snapshot.state.profiles.at(-1).basic_info);
      renderList();
    }
    if (!el('agent-edit').checked) fillEditor(snapshot.state.profiles.at(-1));
    if (busy) {
      status('本轮正在处理，刷新页面后仍可查看进度。', 'running');
      pollTimer = setTimeout(() => refresh().catch(e => status(e.message)), 1500);
    } else if (snapshot.status === 'completed' && snapshot.turns?.at(-1)?.events?.at(-1)?.event === 'answer'
        && el('version-note').hidden) {
      status('比较完成，请查看对话记录。', 'completed');
    } else if (snapshot.status === 'waiting') {
      status('请在下方补充信息，再继续分析。', 'waiting');
    } else if (['cancelled', 'failed'].includes(snapshot.status)) {
      status(snapshot.status === 'cancelled' ? '本轮已取消，可以发送新的要求。' : '本轮中断，可以发送消息继续。', snapshot.status);
    }
  }
  async function send(content, initial = false) {
    if (busy || !taskId) return;
    busy = true;
    status('正在提交你的要求…', 'running');
    el('agent-send').disabled = true;
    el('result-preferences').inert = true;
    el('agent-submit-error').hidden = true;
    const profile = el('agent-edit').checked ? editedProfile() : undefined;
    // An interrupted POST may already have reached the server. Replaying the
    // same request ID returns that turn instead of starting a second one.
    if (!unconfirmed || unconfirmed.content !== content || JSON.stringify(unconfirmed.profile) !== JSON.stringify(profile)) {
      unconfirmed = {request_id: requestId(), content, profile};
    }
    try {
      const response = await api('/tasks/' + taskId + '/messages', {
        method: 'POST', body: JSON.stringify(unconfirmed)});
      acknowledgeSubmission();
      el('agent-cancel').disabled = false;
      const reader = response.body.getReader(), decoder = new TextDecoder();
      let buffer = '';
      while (true) {
        const {done, value} = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, {stream: true});
        let boundary;
        while ((boundary = buffer.indexOf('\n\n')) !== -1) {
          const frame = buffer.slice(0, boundary); buffer = buffer.slice(boundary + 2);
          const lines = frame.split('\n');
          const kind = lines.find(s => s.startsWith('event: '))?.slice(7);
          const raw = lines.find(s => s.startsWith('data: '))?.slice(6);
          if (!raw) continue;
          const data = JSON.parse(raw);
          if (kind === 'progress') status(data.message, 'running');
          if (kind === 'waiting') status(data.question, 'waiting');
          if (kind === 'answer') status('比较完成，请查看对话记录。', 'completed');
          if (kind === 'error') status(data.message);
        }
      }
    } catch (error) {
      if (!initial && unconfirmed) {
        el('agent-submit-error').textContent = error.message + ' 输入已保留，可核对后重新发送。';
        el('agent-submit-error').hidden = false;
      } else {
        status(initial && unconfirmed ? error.message + ' 请重新读取任务进度。' : '连接中断，正在核对最新进度。');
      }
    } finally {
      await refresh().catch(e => status(e.message));
    }
  }
  window.cancelAgentTurn = async () => {
    if (!taskId) return;
    try { await api('/tasks/' + taskId + '/cancel', {method: 'POST'}); await refresh(); }
    catch (error) { status(error.message); }
  };
  el('agent-cancel').addEventListener('click', window.cancelAgentTurn);
  el('result-retry').addEventListener('click', async () => {
    status('正在重新读取任务进度…', 'running');
    await boot().catch(error => status(error.message));
  });
  el('agent-form').addEventListener('submit', e => {
    e.preventDefault();
    if (el('agent-edit').checked && !el('agent-budget').validity.valid) {
      el('result-preferences').open = true;
      el('agent-budget').reportValidity();
      return;
    }
    const value = el('agent-input').value.trim();
    if (value) send(value);
  });
  el('agent-versions').addEventListener('change', () => {
    const plan = snapshot?.state.plans.find(p => String(p.version) === el('agent-versions').value);
    if (plan) displayPlan(plan);
  });
  async function boot() {
    if (!resultAccount) return;
    if (!taskId && initialResultId) return loadArchivedResult(initialResultId);
    if (!uuid) {
      el('result-chat').hidden = true;
      status('请先填写表单，或从历史记录中选择一份推荐。', 'ready');
      return;
    }
    if (taskId) {
      await refresh();
      if (snapshot.status !== 'ready') return;
    } else {
      const result = await (await api('/tasks', {method: 'POST', body: JSON.stringify({
        profile_uuid: uuid, goal: sessionStorage.getItem('gaokao_agent_goal') || '根据我的画像生成志愿方案'
      })})).json();
      taskId = result.id;
      sessionStorage.setItem('gaokao_agent_task', taskId);
      await refresh();
    }
    await send(snapshot.state.goal, true);
  }
  boot().catch(e => status(e.message));
})();
