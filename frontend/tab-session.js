'use strict';

function requestId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  return [...crypto.getRandomValues(new Uint8Array(16))].map(byte => byte.toString(16).padStart(2, '0')).join('');
}

// The traditional form and its result share this tab's scratch data.
function clearFillingTab() {
  for (const name of ['form_draft', 'uuid', 'agent_task', 'agent_goal', 'candidates', 'profile_summary',
    'ai_done', 'ai_fallback', 'result_id', 'tab_owner']) sessionStorage.removeItem('gaokao_' + name);
}

function bindFillingTab() {
  const token = localStorage.getItem('gaokao_auth_token');
  let user;
  try { user = JSON.parse(localStorage.getItem('gaokao_auth_user')); } catch { /* Sign in again. */ }
  const owner = user?.id && token ? String(user.id) : '';
  const previous = sessionStorage.getItem('gaokao_tab_owner');
  if (!owner || (previous && previous !== owner)) clearFillingTab();
  if (owner) sessionStorage.setItem('gaokao_tab_owner', owner);
  function accountChanged() {
    if (localStorage.getItem('gaokao_auth_token') !== token) {
      clearFillingTab();
      document.body.hidden = true;
      location.replace('/');
    }
  }
  window.addEventListener('storage', accountChanged);
  window.addEventListener('pageshow', accountChanged);
  return !!owner;
}

function exitFillingTab() {
  clearFillingTab();
  localStorage.removeItem('gaokao_auth_token');
  localStorage.removeItem('gaokao_auth_user');
  location.replace('/');
}
