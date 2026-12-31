(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const { make, setLang, copyText, renderMarkdown, shareBar } = window.MaktabaUI;

  const DEFAULT_PROMPTS = [
    'Build me a collection on purification of the heart',
    'Find readable books on tawheed',
    'Which books explain how to pray?'
  ];
  const FOLLOW_UPS = ['Suggest related books', 'Summarize this collection', 'Make an EPUB of this collection'];
  const AUTH_ERRORS = {
    denied: 'Google sign-in was cancelled.',
    expired: 'That sign-in attempt expired. Please try again.',
    failed: 'Google sign-in didn’t complete. Please try again.',
    not_configured: 'Google sign-in isn’t set up on this server.'
  };
  const LANG_LABELS = { ur: 'Urdu', ar: 'Arabic', en: 'English', hi: 'Hindi' };
  const KIND_LABELS = { book: 'Book', excerpt: 'Excerpt', note: 'Note' };
  const ARTIFACT_LABELS = {
    audio: 'Audio', video: 'Video', pdf: 'PDF', epub: 'EPUB',
    summary: 'Summary', translation: 'Translation', transliteration: 'Transliteration', other: 'File'
  };
  const ARTIFACT_KINDS = ['audio', 'video', 'pdf', 'epub', 'summary', 'translation', 'transliteration', 'other'];

  const els = {
    bootScreen: $('bootScreen'),
    authGate: $('authGate'),
    authGateBody: $('authGateBody'),
    assistantApp: $('assistantApp'),
    sidebarBackdrop: $('sidebarBackdrop'),
    sessionList: $('sessionList'),
    newSessionBtn: $('newSessionBtn'),
    userAvatar: $('userAvatar'),
    userName: $('userName'),
    userEmail: $('userEmail'),
    feedbackBtn: $('feedbackBtn'),
    settingsBtn: $('settingsBtn'),
    logoutBtn: $('logoutBtn'),
    menuBtn: $('menuBtn'),
    mobileChatTab: $('mobileChatTab'),
    mobileCollectionTab: $('mobileCollectionTab'),
    chatMessages: $('chatMessages'),
    quickReplies: $('quickReplies'),
    chatStatus: $('chatStatus'),
    chatForm: $('chatForm'),
    chatInput: $('chatInput'),
    chatSend: $('chatSend'),
    chatStop: $('chatStop'),
    collectionTitle: $('collectionTitle'),
    collectionSummary: $('collectionSummary'),
    shareBtn: $('shareBtn'),
    shareBox: $('shareBox'),
    itemCount: $('itemCount'),
    artifactCount: $('artifactCount'),
    collectionItems: $('collectionItems'),
    collectionArtifacts: $('collectionArtifacts'),
    readerOverlay: $('readerOverlay'),
    settingsModal: $('settingsModal'),
    settingsClose: $('settingsClose'),
    profileForm: $('profileForm'),
    profileName: $('profileName'),
    profileLanguage: $('profileLanguage'),
    profileGender: $('profileGender'),
    profileSaveBtn: $('profileSaveBtn'),
    profileStatus: $('profileStatus'),
    tokenGenerateBtn: $('tokenGenerateBtn'),
    tokenStatus: $('tokenStatus'),
    newTokenBox: $('newTokenBox'),
    newTokenValue: $('newTokenValue'),
    copyTokenBtn: $('copyTokenBtn'),
    tokenList: $('tokenList'),
    feedbackModal: $('feedbackModal'),
    feedbackClose: $('feedbackClose'),
    feedbackImportForm: $('feedbackImportForm'),
    feedbackChatUrl: $('feedbackChatUrl'),
    feedbackQuestion: $('feedbackQuestion'),
    feedbackGoodAnswer: $('feedbackGoodAnswer'),
    feedbackImportComment: $('feedbackImportComment'),
    feedbackImportBtn: $('feedbackImportBtn'),
    feedbackImportStatus: $('feedbackImportStatus'),
    feedbackUseCurrentBtn: $('feedbackUseCurrentBtn'),
    feedbackFilter: $('feedbackFilter'),
    feedbackAllWrap: $('feedbackAllWrap'),
    feedbackAllToggle: $('feedbackAllToggle'),
    feedbackExportJsonl: $('feedbackExportJsonl'),
    feedbackExportJson: $('feedbackExportJson'),
    feedbackList: $('feedbackList')
  };

  const state = {
    configured: { google_configured: false, dev_login: false },
    authenticated: false,
    user: null,
    sessions: [],
    currentId: null,
    session: null,
    starting: false,
    runs: {},
    tokens: [],
    loadSeq: 0,
    feedbackIsAdmin: false,
    feedbackItems: []
  };

  /* ---------- Small DOM / formatting helpers ---------- */

  function clearNode(node) {
    if (node) node.replaceChildren();
  }

  function firstText() {
    for (let i = 0; i < arguments.length; i += 1) {
      const value = arguments[i];
      if (typeof value === 'string' && value.trim()) return value.trim();
      if (typeof value === 'number' && Number.isFinite(value)) return String(value);
    }
    return '';
  }

  /* Same-origin address, or null. Parsing first matters: browsers ignore tabs inside URLs. */
  function safePath(value) {
    if (typeof value !== 'string' || !value.trim()) return null;
    try {
      const url = new URL(value, window.location.origin);
      return url.origin === window.location.origin ? url.href : null;
    } catch (_) {
      return null;
    }
  }

  function absoluteFromPath(path) {
    return safePath(path) || '';
  }

  function toDate(value) {
    if (value === null || value === undefined || value === '') return null;
    if (typeof value === 'number' || (typeof value === 'string' && /^\d+(\.\d+)?$/.test(value))) {
      const num = Number(value);
      if (!Number.isFinite(num) || num <= 0) return null;
      const date = new Date(num < 1e12 ? num * 1000 : num);
      return Number.isNaN(date.getTime()) ? null : date;
    }
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function dateValue(value) {
    const date = toDate(value);
    return date ? date.getTime() : 0;
  }

  function formatTimestamp(value) {
    const date = toDate(value);
    if (!date) return '';
    try {
      return date.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
    } catch (_) {
      return date.toLocaleString();
    }
  }

  function formatShortDate(value) {
    const date = toDate(value);
    if (!date) return '';
    const now = new Date();
    try {
      if (date.toDateString() === now.toDateString()) {
        return date.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
      }
      const options = { month: 'short', day: 'numeric' };
      if (date.getFullYear() !== now.getFullYear()) options.year = 'numeric';
      return date.toLocaleDateString(undefined, options);
    } catch (_) {
      return date.toLocaleDateString();
    }
  }

  function formatBytes(size) {
    const n = Number(size);
    if (!Number.isFinite(n) || n <= 0) return '';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
    return (n / (1024 * 1024)).toFixed(1) + ' MB';
  }

  function languageLabel(lang) {
    return LANG_LABELS[lang] || (lang ? String(lang).toUpperCase() : '');
  }

  function initials(name) {
    const parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return '?';
    const first = parts[0][0] || '';
    const last = parts.length > 1 ? parts[parts.length - 1][0] : '';
    return (first + last).toUpperCase().slice(0, 2);
  }

  function normalizeSession(raw) {
    const session = Object.assign({}, raw || {});
    session.messages = Array.isArray(session.messages) ? session.messages : [];
    session.items = Array.isArray(session.items) ? session.items : [];
    session.artifacts = Array.isArray(session.artifacts) ? session.artifacts : [];
    return session;
  }

  function mergeSessionFields(base, incoming) {
    const current = normalizeSession(base);
    const patch = incoming && typeof incoming === 'object' ? incoming : {};
    const next = Object.assign({}, current, patch);
    if (!Array.isArray(patch.messages)) next.messages = current.messages;
    if (!Array.isArray(patch.items)) next.items = current.items;
    if (!Array.isArray(patch.artifacts)) next.artifacts = current.artifacts;
    return next;
  }

  /* ---------- API ---------- */

  async function api(path, options) {
    try {
      return await window.MaktabaUI.api(path, options);
    } catch (err) {
      if (err.status === 401) showAuthGate(state.configured);
      throw err;
    }
  }

  async function bootstrap() {
    els.bootScreen.hidden = false;
    els.authGate.hidden = true;
    els.assistantApp.hidden = true;
    let me;
    try {
      me = await window.MaktabaUI.api('/api/auth/me');
    } catch (err) {
      showAuthGate(state.configured, err.message);
      return false;
    }
    const params = new URLSearchParams(window.location.search);
    state.configured = {
      google_configured: Boolean(me.google_configured),
      dev_login: Boolean(me.dev_login),
      admin_login: Boolean(me.admin_login)
    };
    if (!me.authenticated) {
      state.user = null;
      showAuthGate(state.configured, AUTH_ERRORS[params.get('auth_error')] || '');
      return false;
    }
    const next = safePath(params.get('next'));
    if (next && next !== window.location.origin + '/') {
      window.location.replace(next);
      return true;
    }
    state.user = me.user || null;
    enterApp(params.get('c'));
    return true;
  }

  function showAuthGate(config, message) {
    state.authenticated = false;
    state.user = null;
    state.session = null;
    state.currentId = null;
    state.sessions = [];
    state.runs = {};
    state.tokens = [];
    if (config) {
      state.configured = {
        google_configured: Boolean(config.google_configured || (config.google_configured === undefined ? state.configured.google_configured : false)),
        dev_login: Boolean(config.dev_login || (config.dev_login === undefined ? state.configured.dev_login : false)),
        admin_login: Boolean(config.admin_login || (config.admin_login === undefined ? state.configured.admin_login : false))
      };
    }
    closeAllModals();
    els.logoutBtn.disabled = false;
    els.assistantApp.hidden = true;
    els.bootScreen.hidden = true;
    els.authGate.hidden = false;
    renderAuthGate(message || '');
  }

  function renderAuthGate(message) {
    const body = els.authGateBody;
    clearNode(body);
    if (message) {
      const err = make('p', 'auth-error', message);
      err.setAttribute('role', 'alert');
      body.appendChild(err);
    }
    const cfg = state.configured || {};
    if (cfg.google_configured) {
      const link = document.createElement('a');
      link.className = 'btn google-btn';
      const next = safePath(new URLSearchParams(window.location.search).get('next')) || '/';
      link.href = '/auth/google/login?next=' + encodeURIComponent(next.replace(window.location.origin, ''));
      link.textContent = 'Sign in with Google';
      body.appendChild(link);
      if (cfg.dev_login) body.appendChild(make('p', 'auth-divider', 'or use a developer account'));
    }
    if (cfg.dev_login) {
      const form = document.createElement('form');
      form.className = 'auth-form';
      form.id = 'devLoginForm';

      const emailField = make('label', 'field');
      emailField.appendChild(make('span', '', 'Email (optional)'));
      const email = document.createElement('input');
      email.id = 'devEmail';
      email.name = 'email';
      email.type = 'email';
      email.autocomplete = 'email';
      email.placeholder = 'you@example.com';
      emailField.appendChild(email);
      form.appendChild(emailField);

      const nameField = make('label', 'field');
      nameField.appendChild(make('span', '', 'Display name (optional)'));
      const name = document.createElement('input');
      name.id = 'devName';
      name.name = 'name';
      name.type = 'text';
      name.autocomplete = 'name';
      name.maxLength = 120;
      name.placeholder = 'Your name';
      nameField.appendChild(name);
      form.appendChild(nameField);

      const submit = make('button', 'btn primary auth-submit', 'Continue in dev mode');
      submit.type = 'submit';
      form.appendChild(submit);

      const status = make('p', 'auth-error');
      status.id = 'devLoginStatus';
      status.setAttribute('role', 'status');
      form.appendChild(status);

      form.addEventListener('submit', async function (ev) {
        ev.preventDefault();
        if (submit.disabled) return;
        submit.disabled = true;
        status.textContent = '';
        const payload = {};
        if (email.value.trim()) payload.email = email.value.trim();
        if (name.value.trim()) payload.name = name.value.trim();
        try {
          await api('/api/auth/dev-login', { method: 'POST', body: payload });
          const ready = await bootstrap();
          if (!ready && document.body.contains(status)) {
            status.textContent = 'Signed in, but loading your account failed. Try again.';
          }
        } catch (err) {
          if (err.status !== 401) {
            status.textContent = err.message || 'Dev login failed.';
            submit.disabled = false;
          }
        }
      });
      body.appendChild(form);
    }
    if (cfg.admin_login) {
      if (cfg.google_configured) body.appendChild(make('p', 'auth-divider', 'or sign in as local admin'));
      const form = document.createElement('form');
      form.className = 'auth-form';
      form.id = 'adminLoginForm';
      const userField = make('label', 'field');
      userField.appendChild(make('span', '', 'Admin username'));
      const username = document.createElement('input');
      username.id = 'adminUser';
      username.name = 'username';
      username.type = 'text';
      username.autocomplete = 'username';
      userField.appendChild(username);
      form.appendChild(userField);
      const passField = make('label', 'field');
      passField.appendChild(make('span', '', 'Admin password'));
      const password = document.createElement('input');
      password.id = 'adminPass';
      password.name = 'password';
      password.type = 'password';
      password.autocomplete = 'current-password';
      passField.appendChild(password);
      form.appendChild(passField);
      const submit = make('button', 'btn primary auth-submit', 'Sign in as admin');
      submit.type = 'submit';
      form.appendChild(submit);
      const status = make('p', 'auth-error');
      status.id = 'adminLoginStatus';
      status.setAttribute('role', 'status');
      form.appendChild(status);
      form.addEventListener('submit', async function (ev) {
        ev.preventDefault();
        if (submit.disabled) return;
        submit.disabled = true;
        status.textContent = '';
        try {
          await api('/api/auth/basic-login', { method: 'POST', body: { username: username.value, password: password.value } });
          const ready = await bootstrap();
          if (!ready && document.body.contains(status)) {
            status.textContent = 'Signed in, but loading your account failed. Try again.';
          }
        } catch (err) {
          status.textContent = err.message || 'Admin login failed.';
          submit.disabled = false;
        }
      });
      body.appendChild(form);
    }
    if (!cfg.google_configured && !cfg.dev_login && !cfg.admin_login) {
      body.appendChild(make('p', 'auth-note', 'Sign-in is not configured on this server yet. Enable Google OAuth or admin login to continue.'));
    }
    body.appendChild(make('p', 'auth-foot', 'Your collections, notes, and generated artifacts stay private to your account.'));
  }

  function enterApp(sessionId) {
    state.authenticated = true;
    els.bootScreen.hidden = true;
    els.authGate.hidden = true;
    els.assistantApp.hidden = false;
    renderUser();
    startNewSession();
    loadSessions();
    if (sessionId) openLinkedSession(sessionId);
  }

  async function openLinkedSession(sessionId) {
    await selectSession(sessionId);
    // A freshly copied collection has no chat yet, so phones show its items first.
    if (state.session && !state.session.messages.length && state.session.items.length) setMobileView('collection');
  }

  function renderUser() {
    const user = state.user || {};
    const name = user.name || user.email || 'Signed in';
    els.userName.textContent = name;
    els.userEmail.textContent = user.email || (user.language ? languageLabel(user.language) + ' preferred' : '');
    clearNode(els.userAvatar);
    const picture = /^https:\/\/[\w-]+\.googleusercontent\.com\//.test(user.picture || '') ? user.picture : '';
    if (picture) {
      const img = document.createElement('img');
      img.src = picture;
      img.alt = '';
      img.referrerPolicy = 'no-referrer';
      els.userAvatar.appendChild(img);
    } else {
      els.userAvatar.textContent = initials(name);
    }
  }

  /* ---------- Sidebar / sessions ---------- */

  async function loadSessions() {
    try {
      const data = await api('/api/sessions');
      state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
      renderSessionList();
    } catch (err) {
      if (err.status !== 401) setChatStatus('Could not load collections: ' + err.message, true);
    }
  }

  function sessionStamp(session) {
    return dateValue(session.updated_at || session.last_message_at || session.created_at);
  }

  function rememberSession(session) {
    if (!session || !session.id) return null;
    const index = state.sessions.findIndex(function (item) { return item.id === session.id; });
    const merged = Object.assign({}, index >= 0 ? state.sessions[index] : {}, session);
    if (Array.isArray(session.items)) merged.item_count = session.items.length;
    if (Array.isArray(session.artifacts)) merged.artifact_count = session.artifacts.length;
    if (index >= 0) state.sessions[index] = merged;
    else state.sessions.unshift(merged);
    state.sessions.sort(function (a, b) { return sessionStamp(b) - sessionStamp(a); });
    return merged;
  }

  function renderSessionList() {
    const list = els.sessionList;
    clearNode(list);
    if (!state.sessions.length) {
      list.appendChild(make('div', 'empty-state small', 'No collections yet. Start a chat and your first collection appears here.'));
      return;
    }
    const ordered = state.sessions.slice().sort(function (a, b) { return sessionStamp(b) - sessionStamp(a); });
    for (const session of ordered) list.appendChild(renderSessionRow(session));
  }

  function renderSessionRow(session) {
    const active = session.id === state.currentId;
    const row = make('div', 'session-row' + (active ? ' active' : ''));
    row.setAttribute('role', 'listitem');

    const open = document.createElement('button');
    open.type = 'button';
    open.className = 'session-open';
    if (active) open.setAttribute('aria-current', 'true');
    open.appendChild(make('span', 'session-title', session.title || 'Untitled collection')).dir = 'auto';
    const count = Number(session.item_count || 0);
    const metaParts = [count + (count === 1 ? ' item' : ' items')];
    const when = formatShortDate(session.updated_at || session.last_message_at || session.created_at);
    if (when) metaParts.push(when);
    open.appendChild(make('span', 'session-meta', metaParts.join(' · ')));
    open.addEventListener('click', function () { selectSession(session.id); });
    row.appendChild(open);

    const remove = make('button', 'session-delete', '×');
    remove.type = 'button';
    remove.title = 'Delete collection';
    remove.setAttribute('aria-label', 'Delete ' + (session.title || 'untitled collection'));
    remove.addEventListener('click', function (ev) {
      ev.stopPropagation();
      deleteSession(session);
    });
    row.appendChild(remove);
    return row;
  }

  function rememberInUrl(id) {
    window.history.replaceState(window.history.state, '', id ? '/?c=' + encodeURIComponent(id) : '/');
  }

  function startNewSession() {
    if (state.starting) return;
    state.loadSeq += 1;
    state.currentId = null;
    state.session = null;
    rememberInUrl(null);
    setChatStatus('');
    renderSessionList();
    renderMessages();
    renderQuickReplies();
    renderCollection();
    updateSendState();
    setMobileView('chat');
    setMobileSidebar(false);
    if (state.authenticated) els.chatInput.focus();
  }

  async function selectSession(id) {
    if (!id || state.starting) return;
    const seq = ++state.loadSeq;
    state.currentId = id;
    renderSessionList();
    setChatStatus('Loading collection…');
    setMobileView('chat');
    try {
      const data = await api('/api/sessions/' + encodeURIComponent(id));
      if (seq !== state.loadSeq) return;
      if (!data.session) throw new Error('Collection was not found.');
      applySession(data.session);
      setChatStatus('');
      setMobileSidebar(false);
    } catch (err) {
      if (seq !== state.loadSeq || err.status === 401) return;
      state.currentId = state.session ? state.session.id : null;
      renderSessionList();
      setChatStatus('Could not open collection: ' + err.message, true);
    }
  }

  function applySession(session) {
    const normalized = normalizeSession(session);
    rememberSession(normalized);
    state.session = normalized;
    state.currentId = normalized.id;
    rememberInUrl(normalized.id);
    if (normalized.running && !state.runs[normalized.id]) followRun(normalized.id);
    renderSessionList();
    renderMessages();
    renderQuickReplies();
    renderCollection();
    updateSendState();
  }

  async function deleteSession(session) {
    if (!session || !session.id) return;
    if (!window.confirm('Delete “' + (session.title || 'Untitled collection') + '” with its chat and items? This can’t be undone.')) return;
    try {
      await api('/api/sessions/' + encodeURIComponent(session.id), { method: 'DELETE' });
      state.sessions = state.sessions.filter(function (item) { return item.id !== session.id; });
      if (state.currentId === session.id) startNewSession();
      else renderSessionList();
    } catch (err) {
      if (err.status !== 401) setChatStatus('Could not delete collection: ' + err.message, true);
    }
  }

  async function ensureSession(firstMessage) {
    if (state.session && state.session.id) return state.session;
    const payload = {};
    const title = String(firstMessage || '').replace(/\s+/g, ' ').trim().slice(0, 60);
    if (title) payload.title = title;
    if (state.user && state.user.language && LANG_LABELS[state.user.language]) payload.language = state.user.language;
    const created = await api('/api/sessions', { method: 'POST', body: payload });
    applySession(created.session);
    return state.session;
  }

  /* ---------- Chat timeline ---------- */

  function setChatStatus(text, isError) {
    els.chatStatus.textContent = text || '';
    els.chatStatus.classList.toggle('error', Boolean(isError));
  }

  function nearBottom() {
    const box = els.chatMessages;
    return box.scrollHeight - box.scrollTop - box.clientHeight < 140;
  }

  function scrollChatToBottom() {
    window.requestAnimationFrame(function () {
      els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    });
  }

  function currentRun() {
    return state.currentId ? state.runs[state.currentId] : null;
  }

  function updateSendState() {
    const run = currentRun();
    els.chatSend.hidden = Boolean(run);
    els.chatSend.disabled = state.starting || !els.chatInput.value.trim();
    els.chatStop.hidden = !run;
    els.chatStop.disabled = Boolean(run && run.stopping);
    els.chatStop.textContent = run && run.stopping ? 'Stopping…' : 'Stop';
    els.chatInput.style.height = 'auto';
    els.chatInput.style.height = Math.min(els.chatInput.scrollHeight, 180) + 'px';
  }

  function renderMessages() {
    const container = els.chatMessages;
    clearNode(container);
    const messages = state.session ? state.session.messages : [];
    const run = currentRun();
    if (!messages.length && !run) {
      container.appendChild(renderWelcome());
      return;
    }
    let lastUserMsg = null;
    for (const message of messages) {
      if (message.role === 'user') lastUserMsg = message;
      container.appendChild(renderMessage(message, lastUserMsg));
    }
    if (run) {
      run.view = null;
      container.appendChild(renderRun(run));
    }
    scrollChatToBottom();
  }

  function messageShell(role) {
    const row = make('div', 'message ' + role);
    row.appendChild(make('span', 'sr-only', role === 'user' ? 'You said' : 'Assistant'));
    return row;
  }

  function renderMessage(message, prevUser) {
    const role = message.role === 'user' ? 'user' : 'assistant';
    const row = messageShell(role);
    if (role === 'user') {
      const bubble = setLang(row.appendChild(make('div', 'bubble', message.content)), message.content);
      bubble.dir = 'auto';
      return row;
    }
    // Entries without a label come from older chats and have nothing readable to show.
    const steps = (message.tool_events || []).filter(function (e) { return e.type && (e.label || e.text); });
    if (steps.length) {
      const work = row.appendChild(make('details', 'activity'));
      const failed = steps.some(function (s) { return s.type === 'tool' && !s.ok; });
      const actions = steps.filter(function (s) { return s.type === 'tool'; }).length;
      work.appendChild(make('summary', '', (actions ? 'Took ' + actions + (actions === 1 ? ' step' : ' steps') : 'Thought it through') + (failed ? ', some failed' : '')));
      const list = work.appendChild(make('ol', 'steps'));
      for (const step of steps) list.appendChild(renderStep(step));
    }
    row.appendChild(make('div', 'reply')).appendChild(renderMarkdown(message.content));
    const wantsShare = steps.some(function (s) { return s.action === 'share'; });
    if (wantsShare && state.session && !state.session.is_public) {
      const share = row.appendChild(make('button', 'btn primary small share-confirm', 'Create share link'));
      share.type = 'button';
      share.addEventListener('click', async function () {
        await setSharing(true, share);
        if (state.session && state.session.is_public) {
          share.remove();
          if (els.shareBox.hidden) toggleShareBox();
          setMobileView('collection');
        }
      });
    }
    row.appendChild(renderTurnFeedback(message, prevUser));
    const time = formatTimestamp(message.created_at);
    if (time) row.appendChild(make('div', 'message-time', time));
    return row;
  }

  function renderTurnFeedback(message, prevUser) {
    const wrap = make('div', 'turn-feedback');
    const bar = make('div', 'feedback-bar');
    const fb = message.feedback || null;
    const status = make('span', 'feedback-status', fb && (fb.rating || fb.comment || fb.suggested_answer) ? 'Feedback saved' : '');
    const mkBtn = function (label, rating) {
      const b = make('button', 'fb-btn', label);
      b.type = 'button';
      if (rating) b.setAttribute('data-rating', rating);
      if (fb && rating && fb.rating === rating) b.classList.add('active');
      return b;
    };
    const upBtn = mkBtn('👍 Good', 'up');
    const downBtn = mkBtn('👎 Bad', 'down');
    const suggestBtn = mkBtn(fb && fb.has_suggestion ? 'Edit good answer' : 'Suggest answer', '');
    bar.append(upBtn, downBtn, suggestBtn, status);
    wrap.appendChild(bar);

    const editor = make('div', 'feedback-editor');
    editor.hidden = true;
    const commentTa = document.createElement('textarea');
    commentTa.rows = 2;
    commentTa.maxLength = 8000;
    commentTa.dir = 'auto';
    commentTa.placeholder = 'Comment: what worked or what was wrong? (optional)';
    commentTa.value = (fb && fb.comment) || '';
    const answerTa = document.createElement('textarea');
    answerTa.rows = 6;
    answerTa.maxLength = 20000;
    answerTa.dir = 'auto';
    answerTa.placeholder = 'Suggested good answer — write the reply you would prefer…';
    answerTa.value = (fb && fb.suggested_answer) || '';
    const ea = make('div', 'feedback-editor-actions');
    const saveBtn = make('button', 'btn primary small', 'Save feedback');
    saveBtn.type = 'button';
    const copyOrigBtn = make('button', 'btn ghost small', 'Start from original answer');
    copyOrigBtn.type = 'button';
    const cancelBtn = make('button', 'btn ghost small', 'Close');
    cancelBtn.type = 'button';
    const edStatus = make('span', 'feedback-status');
    ea.append(saveBtn, copyOrigBtn, cancelBtn, edStatus);
    editor.append(commentTa, answerTa, ea);
    wrap.appendChild(editor);

    const payloadBase = function () {
      return {
        session_id: state.session ? state.session.id : '',
        assistant_message_id: message.id,
        user_message_id: prevUser ? prevUser.id : null,
        question: prevUser ? prevUser.content : '',
        answer: message.content
      };
    };
    const sendRating = async function (r) {
      const existing = message.feedback || {};
      upBtn.disabled = downBtn.disabled = true;
      status.textContent = 'Saving…';
      try {
        let out;
        if (existing.id && existing.rating === r) {
          out = await api('/api/feedback/' + encodeURIComponent(existing.id) + '/update', { method: 'POST', body: { rating: '' } });
        } else {
          const body = Object.assign(payloadBase(), { rating: r });
          out = await api('/api/feedback', { method: 'POST', body: body });
        }
        message.feedback = out.feedback;
        upBtn.classList.toggle('active', message.feedback.rating === 'up');
        downBtn.classList.toggle('active', message.feedback.rating === 'down');
        suggestBtn.textContent = message.feedback.has_suggestion ? 'Edit good answer' : 'Suggest answer';
        status.textContent = message.feedback.rating || message.feedback.has_suggestion ? 'Feedback saved' : '';
      } catch (err) {
        status.textContent = err.message || 'Could not save feedback';
      } finally {
        upBtn.disabled = downBtn.disabled = false;
      }
    };
    upBtn.addEventListener('click', function () { sendRating('up'); });
    downBtn.addEventListener('click', function () { sendRating('down'); });
    suggestBtn.addEventListener('click', function () { editor.hidden = !editor.hidden; });
    cancelBtn.addEventListener('click', function () { editor.hidden = true; });
    copyOrigBtn.addEventListener('click', function () {
      if (!answerTa.value.trim()) answerTa.value = message.content || '';
      answerTa.focus();
    });
    saveBtn.addEventListener('click', async function () {
      saveBtn.disabled = true;
      edStatus.textContent = 'Saving…';
      try {
        const body = Object.assign(payloadBase(), {
          comment: commentTa.value,
          good_answer: answerTa.value,
          rating: (message.feedback && message.feedback.rating) || ''
        });
        if (message.feedback && message.feedback.id) body.id = message.feedback.id;
        const out = await api('/api/feedback', { method: 'POST', body: body });
        message.feedback = out.feedback;
        suggestBtn.textContent = message.feedback.has_suggestion ? 'Edit good answer' : 'Suggest answer';
        edStatus.textContent = 'Saved — used for future related questions';
        status.textContent = 'Feedback saved';
      } catch (err) {
        edStatus.textContent = err.message || 'Could not save feedback';
      } finally {
        saveBtn.disabled = false;
      }
    });
    return wrap;
  }

  /* ---------- Feedback manager modal ---------- */

  function openFeedbackModal() {
    if (!state.authenticated) return;
    els.feedbackImportStatus.textContent = '';
    els.feedbackModal.hidden = false;
    loadFeedbackList();
  }

  function closeFeedbackModal() {
    els.feedbackModal.hidden = true;
  }

  function updateFeedbackExportLinks() {
    const extra = els.feedbackAllToggle.checked && state.feedbackIsAdmin ? '&all=1' : '';
    els.feedbackExportJsonl.href = '/api/feedback/export?format=jsonl' + extra;
    els.feedbackExportJson.href = '/api/feedback/export?format=json' + extra;
  }

  async function loadFeedbackList() {
    clearNode(els.feedbackList);
    els.feedbackList.appendChild(make('p', 'token-empty', 'Loading feedback…'));
    try {
      const data = await api('/api/feedback');
      state.feedbackIsAdmin = Boolean(data.is_admin);
      els.feedbackAllWrap.hidden = !state.feedbackIsAdmin;
      state.feedbackItems = Array.isArray(data.feedback) ? data.feedback : [];
      updateFeedbackExportLinks();
      renderFeedbackList();
    } catch (err) {
      clearNode(els.feedbackList);
      els.feedbackList.appendChild(make('p', 'token-empty error', err.message || 'Could not load feedback'));
    }
  }

  function renderFeedbackList() {
    clearNode(els.feedbackList);
    const fval = els.feedbackFilter.value || '';
    let items = state.feedbackItems.slice();
    if (fval.indexOf('rating:') === 0) {
      const r = fval.slice(7);
      items = items.filter(function (x) { return x.rating === r; });
    } else if (fval.indexOf('status:') === 0) {
      const st = fval.slice(7);
      items = items.filter(function (x) { return x.status === st; });
    }
    if (!items.length) {
      els.feedbackList.appendChild(make('p', 'token-empty', 'No feedback yet. Rate any assistant turn above or import feedback from a chat link.'));
      return;
    }
    for (const item of items) {
      const card = make('div', 'feedback-item');
      card.setAttribute('role', 'listitem');
      const head = make('div', 'feedback-item-head');
      if (item.rating) head.appendChild(make('span', 'fb-badge' + (item.rating === 'down' ? ' down' : ''), item.rating === 'up' ? 'Good' : 'Bad'));
      head.appendChild(make('span', '', 'Status: ' + (item.status || 'new')));
      if (item.has_suggestion) head.appendChild(make('span', '', 'Has good answer'));
      head.appendChild(make('span', '', formatShortDate(item.updated_at) || ''));
      card.appendChild(head);
      card.appendChild(make('div', 'feedback-q', item.question || '')).dir = 'auto';
      if (item.suggested_answer) card.appendChild(make('div', 'feedback-suggestion', 'Preferred: ' + item.suggested_answer)).dir = 'auto';
      else if (item.answer) card.appendChild(make('div', 'feedback-a', item.answer.slice(0, 600))).dir = 'auto';
      if (item.comment) card.appendChild(make('div', 'feedback-comment', 'Note: ' + item.comment)).dir = 'auto';

      const actions = make('div', 'feedback-item-actions');
      if (state.feedbackIsAdmin) {
        const sel = document.createElement('select');
        for (const st of ['new', 'approved', 'archived']) {
          const o = document.createElement('option'); o.value = st; o.textContent = 'Status: ' + st; sel.appendChild(o);
        }
        sel.value = item.status || 'new';
        sel.addEventListener('change', async function () {
          try {
            await api('/api/feedback/' + encodeURIComponent(item.id) + '/update', { method: 'POST', body: { status: sel.value } });
            item.status = sel.value;
          } catch (err) { setChatStatus(err.message || 'Could not update feedback status', true); }
        });
        actions.appendChild(sel);
      }
      const del = make('button', 'btn ghost small', 'Delete');
      del.type = 'button';
      del.addEventListener('click', async function () {
        if (!window.confirm('Delete this feedback entry?')) return;
        try {
          await api('/api/feedback/' + encodeURIComponent(item.id) + '/delete', { method: 'POST', body: {} });
          await loadFeedbackList();
        } catch (err) { setChatStatus(err.message || 'Could not delete feedback', true); }
      });
      actions.appendChild(del);
      card.appendChild(actions);
      els.feedbackList.appendChild(card);
    }
  }

  async function submitImportedFeedback(ev) {
    ev.preventDefault();
    if (els.feedbackImportBtn.disabled) return;
    els.feedbackImportBtn.disabled = true;
    els.feedbackImportStatus.classList.remove('error');
    els.feedbackImportStatus.textContent = 'Saving…';
    const url = els.feedbackChatUrl.value.trim() || (state.session ? window.location.origin + '/?c=' + encodeURIComponent(state.session.id) : '');
    try {
      await api('/api/feedback', {
        method: 'POST',
        body: {
          chat_url: url,
          question: els.feedbackQuestion.value.trim(),
          good_answer: els.feedbackGoodAnswer.value.trim(),
          comment: els.feedbackImportComment.value.trim()
        }
      });
      els.feedbackQuestion.value = '';
      els.feedbackGoodAnswer.value = '';
      els.feedbackImportComment.value = '';
      els.feedbackImportStatus.textContent = 'Saved. Add another question from the same link or view it below.';
      await loadFeedbackList();
    } catch (err) {
      if (err.status !== 401) {
        els.feedbackImportStatus.textContent = err.message || 'Could not save feedback.';
        els.feedbackImportStatus.classList.add('error');
      }
    } finally {
      els.feedbackImportBtn.disabled = false;
    }
  }

  function renderWelcome() {
    const box = make('div', 'chat-welcome');
    const name = state.user && state.user.name ? String(state.user.name).trim().split(/\s+/)[0] : '';
    box.appendChild(make('h2', '', name ? 'Assalamu alaikum, ' + name : 'Assalamu alaikum'));
    box.appendChild(make('p', '', 'Tell me what you’d like to study. I’ll search the library, open the books, and build a collection you can read, listen to, and share.'));
    return box;
  }

  function renderQuickReplies() {
    const wrap = els.quickReplies;
    clearNode(wrap);
    const session = state.session;
    let prompts = [];
    if (!currentRun() && !state.starting) {
      if (!session || !session.messages.length) prompts = DEFAULT_PROMPTS;
      else if (session.items.length) prompts = FOLLOW_UPS;
    }
    wrap.hidden = !prompts.length;
    for (const text of prompts) {
      const btn = wrap.appendChild(make('button', 'chip', text));
      btn.type = 'button';
      btn.addEventListener('click', function () { sendMessage(text); });
    }
  }

  /* ---------- Live agent run ---------- */

  function newRun(sessionId, label) {
    const run = { sessionId: sessionId, label: label, steps: [], text: '', startedAt: Date.now(), view: null, stopping: false };
    state.runs[sessionId] = run;
    run.timer = window.setInterval(function () { paintHead(run); }, 1000);
    return run;
  }

  function endRun(run) {
    window.clearInterval(run.timer);
    if (state.runs[run.sessionId] === run) delete state.runs[run.sessionId];
  }

  function renderRun(run) {
    const row = messageShell('assistant');
    row.classList.add('live');
    const work = row.appendChild(make('div', 'activity live'));
    const head = work.appendChild(make('div', 'activity-head'));
    head.appendChild(make('span', 'spinner')).setAttribute('aria-hidden', 'true');
    const label = head.appendChild(make('span', 'activity-label'));
    const time = head.appendChild(make('span', 'activity-time'));
    const list = work.appendChild(make('ol', 'steps'));
    const reply = row.appendChild(make('div', 'reply'));
    run.view = { row: row, label: label, time: time, list: list, reply: reply, painted: '' };
    for (const step of run.steps) step.dirty = true;
    paintRun(run);
    return row;
  }

  function paintHead(run) {
    if (!run.view) return;
    if (run.view.label.textContent !== run.label) run.view.label.textContent = run.label;
    const seconds = Math.round((Date.now() - run.startedAt) / 1000);
    run.view.time.textContent = seconds >= 3 ? seconds + 's' : '';
  }

  function paintRun(run) {
    const view = run.view;
    if (!view) return;
    paintHead(run);
    run.steps.forEach(function (step, i) {
      if (!step.dirty) return;
      step.dirty = false;
      const node = renderStep(step);
      if (view.list.children[i]) view.list.children[i].replaceWith(node); else view.list.appendChild(node);
      const thought = node.querySelector('.thought');
      if (thought) thought.scrollTop = thought.scrollHeight;
    });
    if (view.painted !== run.text) {
      view.painted = run.text;
      view.reply.replaceChildren(renderMarkdown(run.text));
    }
  }

  function schedulePaint(run) {
    if (run.frame) return;
    run.frame = window.requestAnimationFrame(function () {
      run.frame = 0;
      if (state.runs[run.sessionId] !== run || state.currentId !== run.sessionId) return;
      const follow = nearBottom();
      paintRun(run);
      if (follow) els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    });
  }

  function renderStep(step) {
    if (step.type === 'reasoning') {
      const item = make('li', 'step reasoning');
      item.appendChild(make('div', 'thought', step.text)).dir = 'auto';
      return item;
    }
    if (step.type === 'error') return make('li', 'step failed', step.text);
    const item = make('li', 'step tool' + (step.running ? ' running' : step.ok ? ' done' : ' failed'));
    item.appendChild(make('span', 'step-label', step.label)).dir = 'auto';
    const detail = step.running ? step.progress : step.detail;
    if (detail) item.appendChild(make('span', 'step-detail', detail)).dir = 'auto';
    if (step.links && step.links.length) {
      const links = item.appendChild(make('div', 'step-links'));
      for (const link of step.links) {
        const a = links.appendChild(make('a', '', link.title));
        a.href = link.url;
        a.dir = 'auto';
      }
    }
    return item;
  }

  function onRunEvent(run, ev) {
    const last = run.steps[run.steps.length - 1];
    const step = ev.id ? run.steps.find(function (s) { return s.id === ev.id; }) : null;
    switch (ev.type) {
      case 'thinking':
        run.label = 'Thinking';
        break;
      case 'reasoning':
        if (last && last.type === 'reasoning') { last.text += ev.delta; last.dirty = true; }
        else run.steps.push({ type: 'reasoning', text: ev.delta, dirty: true });
        break;
      case 'text':
        run.label = 'Writing';
        run.text += ev.delta;
        break;
      case 'text_break':
        run.text += '\n\n';
        break;
      case 'tool_start':
        run.label = ev.label;
        run.steps.push({ type: 'tool', id: ev.id, label: ev.label, running: true, dirty: true });
        break;
      case 'tool_progress':
        if (step) Object.assign(step, { progress: ev.text, dirty: true });
        break;
      case 'tool_end':
        if (step) Object.assign(step, ev, { type: 'tool', running: false, dirty: true });
        run.label = 'Thinking';
        break;
      case 'collection':
        if (state.currentId === run.sessionId) {
          state.session = Object.assign({}, state.session, ev.session, { messages: state.session.messages });
          renderCollection();
        }
        rememberSession(ev.session);
        renderSessionList();
        break;
      case 'done':
        run.finished = true;
        endRun(run);
        if (state.currentId === run.sessionId) applySession(ev.session);
        else { rememberSession(ev.session); renderSessionList(); }
        return;
      case 'error':
        run.finished = true;
        run.error = ev.message;
        return;
      default:
        return;
    }
    schedulePaint(run);
  }

  async function readEvents(body, onEvent) {
    const reader = body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = '';
    for (;;) {
      const chunk = await reader.read();
      if (chunk.done) return;
      buffer += chunk.value;
      let end;
      while ((end = buffer.indexOf('\n\n')) !== -1) {
        const line = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        if (line.indexOf('data: ') === 0) onEvent(JSON.parse(line.slice(6)));
      }
    }
  }

  async function sendMessage(rawText) {
    const message = String(rawText || '').trim();
    if (!message || !state.authenticated || state.starting || currentRun()) return;
    els.chatInput.value = '';
    setChatStatus('');
    state.starting = true;
    updateSendState();
    let run = null;
    let accepted = false;
    try {
      const session = await ensureSession(message);
      session.messages.push({ role: 'user', content: message, created_at: Date.now() / 1000 });
      run = newRun(session.id, 'Thinking');
      state.starting = false;
      renderMessages();
      renderQuickReplies();
      updateSendState();
      const res = await fetch('/api/sessions/' + encodeURIComponent(session.id) + '/messages', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { Accept: 'text/event-stream', 'Content-Type': 'application/json' },
        body: JSON.stringify({ message: message })
      });
      if (!res.ok) {
        const data = await res.json().catch(function () { return {}; });
        throw Object.assign(new Error(data.error || 'The message could not be sent.'), { status: res.status });
      }
      accepted = true;
      await readEvents(res.body, function (ev) { onRunEvent(run, ev); });
      if (run.error) setChatStatus(run.error, true);
      if (!run.finished || run.error) await catchUp(run);
    } catch (err) {
      if (run && accepted) {
        // The connection dropped, but the server finishes the turn on its own.
        await catchUp(run);
        return;
      }
      if (run) endRun(run);
      if (err.status === 401) { showAuthGate(state.configured); return; }
      if (state.session && run && state.session.id === run.sessionId) state.session.messages.pop();
      if (!els.chatInput.value.trim()) els.chatInput.value = message;
      setChatStatus(err.message, true);
      renderMessages();
      renderQuickReplies();
    } finally {
      state.starting = false;
      updateSendState();
    }
  }

  /* Wait for a turn whose live stream this page no longer has. */
  async function catchUp(run) {
    run.label = 'Still working';
    paintHead(run);
    for (;;) {
      try {
        const data = await api('/api/sessions/' + encodeURIComponent(run.sessionId));
        if (!data.session.running) {
          endRun(run);
          if (state.currentId === run.sessionId) applySession(data.session);
          return;
        }
      } catch (err) {
        if (err.status) { endRun(run); return; }
      }
      await new Promise(function (resolve) { window.setTimeout(resolve, 2500); });
    }
  }

  function followRun(sessionId) {
    catchUp(newRun(sessionId, 'Still working'));
  }

  async function stopRun() {
    const run = currentRun();
    if (!run || run.stopping) return;
    run.stopping = true;
    updateSendState();
    try {
      await api('/api/sessions/' + encodeURIComponent(run.sessionId) + '/cancel', { method: 'POST' });
    } catch (err) {
      run.stopping = false;
      updateSendState();
      setChatStatus('Could not stop: ' + err.message, true);
    }
  }

  /* ---------- Collection panel ---------- */

  function renderCollection() {
    const session = state.session;
    const hasSession = Boolean(session);
    els.collectionTitle.setAttribute('contenteditable', hasSession ? 'true' : 'false');
    els.collectionTitle.setAttribute('spellcheck', 'false');
    els.collectionTitle.setAttribute('data-placeholder', hasSession ? 'Untitled collection' : 'New collection');
    els.collectionTitle.textContent = hasSession ? (session.title || '') : '';
    els.collectionTitle.removeAttribute('lang');
    setLang(els.collectionTitle, els.collectionTitle.textContent);
    els.collectionSummary.textContent = hasSession
      ? (session.summary || '')
      : 'Books, passages and files you gather in the chat appear here.';
    els.collectionSummary.removeAttribute('lang');
    setLang(els.collectionSummary, els.collectionSummary.textContent);
    renderShare(session);
    els.collectionItems.closest('.collection-scroll').hidden = !session;
    renderItems(session);
    renderArtifacts(session);
    els.itemCount.textContent = String(session && Array.isArray(session.items) ? session.items.length : 0);
    els.artifactCount.textContent = String(session && Array.isArray(session.artifacts) ? session.artifacts.length : 0);
    updateSendState();
  }

  function renderShare(session) {
    const on = Boolean(session && session.is_public);
    els.shareBtn.disabled = !session;
    els.shareBtn.textContent = on ? 'Shared' : 'Share';
    els.shareBtn.classList.toggle('active', on);
    if (!session) els.shareBox.hidden = true;
    els.shareBtn.setAttribute('aria-expanded', String(!els.shareBox.hidden));
    const box = els.shareBox;
    clearNode(box);
    if (!session) return;
    const button = function (label, className, action) {
      const node = make('button', 'btn small ' + className, label);
      node.type = 'button';
      node.addEventListener('click', function () { action(node); });
      return node;
    };
    if (!on) {
      box.appendChild(make('p', '', 'Create a link anyone can open without signing in. They’ll see your name, the title and description, every item with its notes, and the files. Your chat stays private.'));
      box.appendChild(button('Create share link', 'primary', function (node) { setSharing(true, node); }));
      return;
    }
    const url = window.location.origin + session.public_url;
    const field = box.appendChild(make('input', 'share-field'));
    field.readOnly = true;
    field.value = url;
    field.setAttribute('aria-label', 'Share link');
    field.addEventListener('focus', function () { field.select(); });
    const actions = box.appendChild(make('div', 'share-buttons'));
    actions.appendChild(button('Copy link', 'primary', async function (node) {
      node.textContent = await copyText(url) ? 'Copied' : 'Select the link to copy';
      window.setTimeout(function () { node.textContent = 'Copy link'; }, 1800);
    }));
    const open = actions.appendChild(make('a', 'btn ghost small', 'View page'));
    open.href = session.public_url;
    open.target = '_blank';
    open.rel = 'noopener';
    if (navigator.share) {
      actions.appendChild(button('Send…', 'ghost', function () {
        navigator.share({ title: session.title, url: url }).catch(function () {});
      }));
    }
    actions.appendChild(button('Stop sharing', 'ghost danger', function (node) { setSharing(false, node); }));
    const shareStatus = box.appendChild(make('span', 'inline-status share-box-status'));
    shareStatus.setAttribute('role', 'status');
    const social = box.appendChild(make('div', 'share-social-block'));
    social.appendChild(make('p', 'share-social-label', 'Share on'));
    social.appendChild(shareBar({
      url: url,
      title: session.title || 'Al-Maktaba collection',
      text: session.summary || '',
      onStatus: function (message) {
        shareStatus.textContent = message;
        clearTimeout(shareStatus.timer);
        shareStatus.timer = setTimeout(function () {
          if (shareStatus.textContent === message) shareStatus.textContent = '';
        }, 4500);
      }
    }));
    box.appendChild(make('p', 'share-hint', 'New items show up on the shared page right away. Stopping retires this link for good.'));
  }

  async function setSharing(on, node) {
    const session = state.session;
    node.disabled = true;
    try {
      const data = await api('/api/sessions/' + encodeURIComponent(session.id), { method: 'PATCH', body: { is_public: on } });
      if (state.currentId !== session.id) return;
      state.session = mergeSessionFields(state.session, data.session);
      rememberSession(state.session);
      renderShare(state.session);
    } catch (err) {
      node.disabled = false;
      setChatStatus('Could not update sharing: ' + err.message, true);
    }
  }

  function toggleShareBox() {
    els.shareBox.hidden = !els.shareBox.hidden;
    els.shareBtn.setAttribute('aria-expanded', String(!els.shareBox.hidden));
  }

  function titleKeydown(ev) {
    if (!state.session) return;
    if (ev.key === 'Enter') {
      ev.preventDefault();
      els.collectionTitle.blur();
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      els.collectionTitle.textContent = state.session.title || '';
      els.collectionTitle.blur();
    }
  }

  function titlePaste(ev) {
    if (!state.session) {
      ev.preventDefault();
      return;
    }
    ev.preventDefault();
    const clipboard = ev.clipboardData || window.clipboardData;
    const text = clipboard ? String(clipboard.getData('text/plain') || '').replace(/\s+/g, ' ') : '';
    const selection = window.getSelection();
    if (!selection || !selection.rangeCount) return;
    const range = selection.getRangeAt(0);
    range.deleteContents();
    const node = document.createTextNode(text);
    range.insertNode(node);
    range.setStartAfter(node);
    range.collapse(true);
    selection.removeAllRanges();
    selection.addRange(range);
  }

  async function saveTitle() {
    const session = state.session;
    if (!session || !session.id) return;
    const raw = (els.collectionTitle.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 160);
    const previous = session.title || '';
    if (!raw || raw === previous) {
      els.collectionTitle.textContent = previous;
      return;
    }
    els.collectionTitle.textContent = raw;
    try {
      const data = await api('/api/sessions/' + encodeURIComponent(session.id), {
        method: 'PATCH',
        body: { title: raw }
      });
      const incoming = data.session && typeof data.session === 'object' ? data.session : { title: raw };
      const newTitle = typeof incoming.title === 'string' && incoming.title ? incoming.title : raw;
      const stillCurrent = Boolean(state.session && state.session.id === session.id);
      if (stillCurrent) {
        const next = mergeSessionFields(state.session, incoming);
        if (!incoming.title) next.title = newTitle;
        state.session = next;
        rememberSession(next);
        renderSessionList();
        if (document.activeElement !== els.collectionTitle) els.collectionTitle.textContent = next.title || newTitle;
      } else {
        const index = state.sessions.findIndex(function (item) { return item.id === session.id; });
        if (index >= 0) {
          state.sessions[index] = Object.assign({}, state.sessions[index], { title: newTitle });
          renderSessionList();
        }
      }
    } catch (err) {
      if (err.status === 401) return;
      const stillCurrent = Boolean(state.session && state.session.id === session.id);
      if (stillCurrent) els.collectionTitle.textContent = previous;
      setChatStatus('Could not rename collection: ' + err.message, true);
    }
  }

  function renderItems(session) {
    const wrap = els.collectionItems;
    clearNode(wrap);
    const items = session && Array.isArray(session.items) ? session.items : [];
    if (!items.length) {
      wrap.appendChild(make('div', 'empty-state', 'No items yet. Ask the assistant to add books, excerpts, or notes.'));
      return;
    }
    for (const item of items) {
      if (item) wrap.appendChild(renderItem(item));
    }
  }

  function renderItem(item) {
    const card = make('article', 'collection-item kind-' + item.kind);
    if (item.cover_url) {
      const cover = card.appendChild(make('a', 'item-cover'));
      cover.href = item.read_url;
      cover.tabIndex = -1;
      cover.setAttribute('aria-hidden', 'true');
      const img = cover.appendChild(make('img'));
      img.alt = '';
      img.loading = 'lazy';
      img.src = item.cover_url;
      img.addEventListener('error', function () { cover.remove(); });
    }
    const body = card.appendChild(make('div', 'item-main'));
    const name = item.title || KIND_LABELS[item.kind] || 'Untitled';
    const title = setLang(body.appendChild(make('h4', 'item-title')), name, item.lang);
    title.dir = 'auto';
    if (item.read_url) title.appendChild(make('a', '', name)).href = item.read_url;
    else title.textContent = name;

    const meta = [];
    if (item.author) meta.push(item.author);
    meta.push(languageLabel(item.lang));
    if (item.page_start) {
      const end = item.page_end || item.page_start;
      meta.push(end > item.page_start ? 'Pages ' + item.page_start + '–' + end : 'Page ' + item.page_start);
    }
    if (item.book_id && !item.readable) meta.push('Catalog entry only');
    const details = body.appendChild(make('p', 'item-meta'));
    meta.forEach(function (part, i) {
      if (i) details.append(' · ');
      // Isolate each part so an Arabic name does not reorder the rest of the line.
      details.appendChild(make('bdi', '', part));
    });
    if (item.note) setLang(body.appendChild(make('p', 'item-note', item.note)), item.note).dir = 'auto';
    if (item.text) {
      const excerpt = body.appendChild(make('p', 'item-excerpt', item.text.replace(/^\[p\. \d+\]\n/gm, '')));
      excerpt.lang = item.lang;
      excerpt.dir = 'auto';
    }

    const actions = body.appendChild(make('div', 'item-actions'));
    if (item.read_url) actions.appendChild(make('a', 'link-action', 'Read')).href = item.read_url;
    if (item.source_url) {
      const source = actions.appendChild(make('a', 'link-action', 'Source'));
      source.href = item.source_url;
      source.target = '_blank';
      source.rel = 'noopener noreferrer';
    }
    const remove = actions.appendChild(make('button', 'link-btn', 'Remove'));
    remove.type = 'button';
    remove.setAttribute('aria-label', 'Remove ' + name + ' from collection');
    remove.addEventListener('click', function () { remove.disabled = true; removeItem(item.id); });
    return card;
  }

  async function removeItem(itemId) {
    const session = state.session;
    if (!session || !session.id || itemId === undefined || itemId === null) return;
    try {
      const data = await api('/api/sessions/' + encodeURIComponent(session.id) + '/items/' + encodeURIComponent(itemId), {
        method: 'DELETE'
      });
      const incoming = data.session && typeof data.session === 'object' ? data.session : {};
      const next = mergeSessionFields(state.session, incoming);
      if (!Array.isArray(incoming.items)) {
        next.items = (next.items || []).filter(function (item) { return item && item.id !== itemId && item.item_id !== itemId; });
      }
      state.session = next;
      rememberSession(next);
      renderSessionList();
      renderCollection();
    } catch (err) {
      if (err.status !== 401) setChatStatus('Could not remove item: ' + err.message, true);
    }
  }

  function artifactLabel(kind) {
    return ARTIFACT_LABELS[kind] || (kind ? String(kind) : 'File');
  }

  function artifactUrl(artifact) {
    const direct = safePath(artifact && artifact.url);
    if (direct) return direct;
    if (artifact && artifact.id !== undefined && artifact.id !== null) {
      return '/api/artifacts/' + encodeURIComponent(artifact.id) + '/content';
    }
    return null;
  }

  function renderArtifacts(session) {
    const wrap = els.collectionArtifacts;
    clearNode(wrap);
    const artifacts = session && Array.isArray(session.artifacts) ? session.artifacts : [];
    if (!artifacts.length) {
      wrap.appendChild(make('div', 'empty-state', 'No artifacts yet. Ask for an audio summary, PDF, or EPUB of this collection.'));
      return;
    }
    for (const artifact of artifacts) {
      if (artifact) wrap.appendChild(renderArtifact(artifact));
    }
  }

  function renderArtifact(artifact) {
    const kind = ARTIFACT_KINDS.indexOf(artifact.kind) !== -1 ? artifact.kind : 'other';
    const card = make('article', 'artifact-card kind-' + kind);
    const head = make('div', 'artifact-head');
    head.appendChild(make('span', 'badge artifact-badge', artifactLabel(kind)));
    head.appendChild(make('h4', 'artifact-title', artifact.title || artifact.filename || artifactLabel(kind)));
    card.appendChild(head);

    const metaParts = [];
    if (artifact.filename) metaParts.push(artifact.filename);
    const size = formatBytes(artifact.size);
    if (size) metaParts.push(size);
    const when = formatTimestamp(artifact.created_at);
    if (when) metaParts.push(when);
    if (metaParts.length) card.appendChild(make('p', 'artifact-meta', metaParts.join(' · ')));

    const url = artifactUrl(artifact);
    if (!url) {
      card.appendChild(make('p', 'artifact-error', 'This artifact is not available.'));
      return card;
    }
    if (kind === 'audio') {
      const audio = document.createElement('audio');
      audio.controls = true;
      audio.preload = 'metadata';
      audio.src = url;
      card.appendChild(audio);
    } else if (kind === 'video') {
      const video = document.createElement('video');
      video.controls = true;
      video.preload = 'metadata';
      video.playsInline = true;
      video.src = url;
      card.appendChild(video);
    } else {
      const actions = make('div', 'artifact-actions');
      const download = document.createElement('a');
      download.className = 'btn ghost small';
      download.href = url;
      if (artifact.filename) download.download = artifact.filename;
      download.textContent = 'Download ' + artifactLabel(kind);
      actions.appendChild(download);
      if (kind === 'pdf' || kind === 'epub') {
        const open = document.createElement('a');
        open.className = 'btn ghost small';
        open.href = url;
        open.target = '_blank';
        open.rel = 'noopener';
        open.textContent = 'Open in new tab';
        actions.appendChild(open);
      }
      card.appendChild(actions);
    }
    return card;
  }

  /* ---------- Reader overlay ---------- */

  function openReader(href) {
    const url = new URL(href, window.location.origin);
    url.searchParams.set('embed', '1');
    if (state.currentId) url.searchParams.set('session', state.currentId);
    // A fresh frame each time keeps the reader out of the back-button history.
    const frame = make('iframe');
    frame.title = 'Book reader';
    frame.src = url.pathname + url.search;
    els.readerOverlay.replaceChildren(frame);
    els.readerOverlay.hidden = false;
    window.history.pushState({ reader: true }, '');
    frame.focus();
  }

  function hideReader() {
    els.readerOverlay.hidden = true;
    els.readerOverlay.replaceChildren();
  }

  function closeReader() {
    if (window.history.state && window.history.state.reader) window.history.back();
    else hideReader();
  }

  async function refreshCollection(sessionId) {
    if (sessionId !== state.currentId || state.runs[sessionId]) return;
    const data = await api('/api/sessions/' + encodeURIComponent(sessionId));
    if (sessionId !== state.currentId) return;
    state.session = normalizeSession(data.session);
    rememberSession(state.session);
    renderSessionList();
    renderCollection();
  }

  /* ---------- Settings / tokens ---------- */

  function openSettings() {
    if (!state.authenticated) return;
    populateProfile();
    els.profileStatus.textContent = '';
    els.profileStatus.classList.remove('error');
    els.tokenStatus.textContent = '';
    els.tokenStatus.classList.remove('error');
    hideRawToken();
    els.settingsModal.hidden = false;
    loadTokens().then(function () {
      // Everyone gets a token the first time they look, ready to paste into an agent.
      if (state.authenticated && !els.settingsModal.hidden && state.tokens && !state.tokens.length) generateToken();
    });
  }

  function closeSettings() {
    els.settingsModal.hidden = true;
    els.profileStatus.textContent = '';
    els.profileStatus.classList.remove('error');
    els.tokenStatus.textContent = '';
    els.tokenStatus.classList.remove('error');
    hideRawToken();
  }

  function populateProfile() {
    const user = state.user || {};
    els.profileName.value = user.name || '';
    els.profileLanguage.value = LANG_LABELS[user.language] ? user.language : 'ur';
    els.profileGender.value = user.gender === 'female' ? 'female' : 'male';
  }

  async function saveProfile(ev) {
    ev.preventDefault();
    if (els.profileSaveBtn.disabled) return;
    els.profileSaveBtn.disabled = true;
    els.profileStatus.classList.remove('error');
    els.profileStatus.textContent = 'Saving…';
    const payload = {
      name: els.profileName.value.trim(),
      language: els.profileLanguage.value,
      gender: els.profileGender.value
    };
    try {
      const data = await api('/api/me', { method: 'PATCH', body: payload });
      state.user = data.user && typeof data.user === 'object' ? data.user : Object.assign({}, state.user || {}, payload);
      renderUser();
      populateProfile();
      els.profileStatus.textContent = 'Saved';
    } catch (err) {
      if (err.status !== 401) {
        els.profileStatus.textContent = err.message || 'Could not save profile.';
        els.profileStatus.classList.add('error');
      }
    } finally {
      els.profileSaveBtn.disabled = false;
    }
  }

  function showRawToken(token) {
    els.newTokenValue.textContent = token;
    els.newTokenBox.hidden = false;
    els.copyTokenBtn.textContent = 'Copy';
  }

  function hideRawToken() {
    els.newTokenBox.hidden = true;
    els.newTokenValue.textContent = '';
    els.copyTokenBtn.textContent = 'Copy';
  }

  async function copyRawToken() {
    const token = els.newTokenValue.textContent || '';
    if (!token) return;
    const ok = await copyText(token);
    els.copyTokenBtn.textContent = ok ? 'Copied' : 'Select and copy';
  }

  async function loadTokens() {
    clearNode(els.tokenList);
    els.tokenList.appendChild(make('p', 'token-empty', 'Loading tokens…'));
    try {
      const data = await api('/api/tokens');
      state.tokens = Array.isArray(data.tokens) ? data.tokens : [];
      renderTokens();
    } catch (err) {
      state.tokens = null;
      if (err.status === 401) return;
      clearNode(els.tokenList);
      els.tokenList.appendChild(make('p', 'token-empty error', 'Could not load tokens: ' + err.message));
    }
  }

  function renderTokens() {
    clearNode(els.tokenList);
    if (!state.tokens.length) {
      els.tokenList.appendChild(make('p', 'token-empty', 'No API tokens yet. Generate one to connect an agent.'));
      return;
    }
    for (const token of state.tokens) els.tokenList.appendChild(renderTokenRow(token));
  }

  function renderTokenRow(token) {
    const row = make('div', 'token-row' + (token.revoked_at ? ' revoked' : ''));
    row.setAttribute('role', 'listitem');
    const main = make('div', 'token-main');
    main.appendChild(make('code', 'token-prefix', (token.prefix || 'token') + '…'));
    const parts = [];
    if (token.label) parts.push(token.label);
    const created = formatShortDate(token.created_at);
    if (created) parts.push('Created ' + created);
    parts.push(token.last_used_at ? 'Last used ' + formatShortDate(token.last_used_at) : 'Never used');
    parts.push(token.revoked_at ? 'Revoked ' + formatShortDate(token.revoked_at) : 'Active');
    main.appendChild(make('span', 'token-meta', parts.join(' · ')));
    row.appendChild(main);
    if (!token.revoked_at && token.id !== undefined && token.id !== null) {
      const revoke = make('button', 'link-btn token-revoke', 'Revoke');
      revoke.type = 'button';
      revoke.setAttribute('aria-label', 'Revoke token ' + (token.prefix || ''));
      revoke.addEventListener('click', function () { revokeToken(token); });
      row.appendChild(revoke);
    }
    return row;
  }

  async function revokeToken(token) {
    if (!token || token.id === undefined || token.id === null) return;
    try {
      await api('/api/tokens/' + encodeURIComponent(token.id), { method: 'DELETE' });
      await loadTokens();
    } catch (err) {
      if (err.status === 401) return;
      els.tokenStatus.classList.add('error');
      els.tokenStatus.textContent = 'Could not revoke token: ' + err.message;
    }
  }

  async function generateToken() {
    if (els.tokenGenerateBtn.disabled) return;
    els.tokenGenerateBtn.disabled = true;
    els.tokenStatus.classList.remove('error');
    els.tokenStatus.textContent = 'Generating…';
    try {
      const data = await api('/api/tokens', { method: 'POST', body: { label: 'web' } });
      if (typeof data.token !== 'string' || !data.token) throw new Error('The server did not return a token.');
      showRawToken(data.token);
      els.tokenStatus.textContent = 'New token generated. Copy it now — it will not be shown again.';
      await loadTokens();
    } catch (err) {
      if (err.status !== 401) {
        els.tokenStatus.textContent = err.message || 'Could not generate a token.';
        els.tokenStatus.classList.add('error');
      }
    } finally {
      els.tokenGenerateBtn.disabled = false;
    }
  }

  /* ---------- Mobile navigation, logout, modals ---------- */

  function setMobileView(view) {
    const next = view === 'collection' ? 'collection' : 'chat';
    els.assistantApp.setAttribute('data-view', next);
    els.mobileChatTab.setAttribute('aria-selected', next === 'chat' ? 'true' : 'false');
    els.mobileCollectionTab.setAttribute('aria-selected', next === 'collection' ? 'true' : 'false');
  }

  function setMobileSidebar(open) {
    const isOpen = Boolean(open);
    els.assistantApp.classList.toggle('sidebar-open', isOpen);
    els.sidebarBackdrop.hidden = !isOpen;
  }

  function closeAllModals() {
    els.settingsModal.hidden = true;
    els.feedbackModal.hidden = true;
    hideReader();
    hideRawToken();
    setMobileSidebar(false);
    els.profileStatus.textContent = '';
    els.tokenStatus.textContent = '';
  }

  async function logout() {
    if (els.logoutBtn.disabled) return;
    els.logoutBtn.disabled = true;
    try {
      await api('/auth/logout', { method: 'POST' });
    } catch (err) {
      if (err.status !== 401) {
        els.logoutBtn.disabled = false;
        setChatStatus('Could not log out: ' + err.message, true);
        return;
      }
    }
    els.logoutBtn.disabled = false;
    await bootstrap();
  }

  /* ---------- Events ---------- */

  function bindEvents() {
    els.newSessionBtn.addEventListener('click', function () { startNewSession(); });
    els.settingsBtn.addEventListener('click', openSettings);
    els.feedbackBtn.addEventListener('click', openFeedbackModal);
    els.feedbackClose.addEventListener('click', closeFeedbackModal);
    els.feedbackModal.addEventListener('click', function (ev) {
      if (ev.target === els.feedbackModal) closeFeedbackModal();
    });
    els.feedbackImportForm.addEventListener('submit', submitImportedFeedback);
    els.feedbackUseCurrentBtn.addEventListener('click', function () {
      if (state.session) els.feedbackChatUrl.value = window.location.origin + '/?c=' + encodeURIComponent(state.session.id);
    });
    els.feedbackFilter.addEventListener('change', renderFeedbackList);
    els.feedbackAllToggle.addEventListener('change', async function () {
      updateFeedbackExportLinks();
      try {
        const allParam = els.feedbackAllToggle.checked && state.feedbackIsAdmin ? '?all=1' : '';
        const data = await api('/api/feedback' + allParam);
        state.feedbackItems = Array.isArray(data.feedback) ? data.feedback : [];
        renderFeedbackList();
      } catch (err) { setChatStatus(err.message || 'Could not load feedback', true); }
    });
    els.logoutBtn.addEventListener('click', logout);
    els.settingsClose.addEventListener('click', closeSettings);
    els.settingsModal.addEventListener('click', function (ev) {
      if (ev.target === els.settingsModal) closeSettings();
    });
    els.profileForm.addEventListener('submit', saveProfile);
    els.tokenGenerateBtn.addEventListener('click', generateToken);
    els.copyTokenBtn.addEventListener('click', copyRawToken);

    els.chatForm.addEventListener('submit', function (ev) {
      ev.preventDefault();
      sendMessage(els.chatInput.value);
    });
    els.chatInput.addEventListener('input', updateSendState);
    els.chatInput.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        if (!els.chatSend.disabled) sendMessage(els.chatInput.value);
      }
    });

    els.collectionTitle.addEventListener('keydown', titleKeydown);
    els.collectionTitle.addEventListener('blur', saveTitle);
    els.collectionTitle.addEventListener('paste', titlePaste);
    els.shareBtn.addEventListener('click', toggleShareBox);
    els.chatStop.addEventListener('click', stopRun);

    document.addEventListener('click', function (ev) {
      const link = ev.target.closest('a[href]');
      if (!link || ev.button || ev.metaKey || ev.ctrlKey || ev.shiftKey || link.target === '_blank') return;
      if (link.origin !== window.location.origin || link.pathname !== '/read') return;
      ev.preventDefault();
      openReader(link.href);
    });
    window.addEventListener('popstate', hideReader);
    window.addEventListener('message', function (ev) {
      if (ev.origin !== window.location.origin || !ev.data) return;
      if (ev.data.type === 'reader-close') closeReader();
      if (ev.data.type === 'collection-changed') refreshCollection(ev.data.session).catch(function () {});
    });

    els.menuBtn.addEventListener('click', function () { setMobileSidebar(true); });
    els.sidebarBackdrop.addEventListener('click', function () { setMobileSidebar(false); });
    els.mobileChatTab.addEventListener('click', function () { setMobileView('chat'); });
    els.mobileCollectionTab.addEventListener('click', function () { setMobileView('collection'); });

    document.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Escape') return;
      if (!els.feedbackModal.hidden) {
        closeFeedbackModal();
      } else if (!els.settingsModal.hidden) {
        closeSettings();
      } else if (!els.readerOverlay.hidden) {
        closeReader();
      } else if (els.assistantApp.classList.contains('sidebar-open')) {
        setMobileSidebar(false);
      }
    });
  }

  function init() {
    bindEvents();
    bootstrap();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
