(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);

  const DEFAULT_PROMPTS = [
    'Build me a collection on purification of the heart',
    'Find readable books on tawheed',
    'Make an audio summary of my collection'
  ];
  const LANG_LABELS = { ur: 'Urdu', ar: 'Arabic', en: 'English', hi: 'Hindi' };
  const RTL_LANGS = ['ar', 'ur', 'fa', 'he'];
  const KIND_LABELS = { book: 'Book', excerpt: 'Excerpt', note: 'Note' };
  const ITEM_KINDS = ['book', 'excerpt', 'note'];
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
    collectionTitle: $('collectionTitle'),
    collectionSummary: $('collectionSummary'),
    shareBtn: $('shareBtn'),
    copyShareBtn: $('copyShareBtn'),
    shareLinkRow: $('shareLinkRow'),
    shareUrl: $('shareUrl'),
    itemCount: $('itemCount'),
    artifactCount: $('artifactCount'),
    collectionItems: $('collectionItems'),
    collectionArtifacts: $('collectionArtifacts'),
    readerBackdrop: $('readerBackdrop'),
    readerTitle: $('readerTitle'),
    readerAuthor: $('readerAuthor'),
    readerClose: $('readerClose'),
    readerPrev: $('readerPrev'),
    readerNext: $('readerNext'),
    readerPageInput: $('readerPageInput'),
    readerPageTotal: $('readerPageTotal'),
    readerAddStatus: $('readerAddStatus'),
    addExcerptBtn: $('addExcerptBtn'),
    readerContent: $('readerContent'),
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
    tokenList: $('tokenList')
  };

  const state = {
    configured: { google_configured: false, dev_login: false },
    authenticated: false,
    user: null,
    sessions: [],
    currentId: null,
    session: null,
    sending: false,
    quickReplies: [],
    tokens: [],
    rawToken: null,
    reader: null,
    loadSeq: 0
  };

  /* ---------- Small DOM / formatting helpers ---------- */

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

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

  function safePath(value) {
    if (typeof value !== 'string') return null;
    const raw = value.trim();
    if (!raw || raw[0] !== '/' || raw[1] === '/' || raw[1] === '\\') return null;
    return raw;
  }

  function absoluteFromPath(path) {
    const safe = safePath(path);
    if (!safe) return '';
    try {
      return new URL(safe, window.location.origin).href;
    } catch (_) {
      return '';
    }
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

  function directionFor(lang) {
    return RTL_LANGS.indexOf(String(lang || '').toLowerCase()) !== -1 ? 'rtl' : 'ltr';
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

  function toolEventLabel(ev) {
    if (ev === null || ev === undefined) return '';
    if (typeof ev === 'string') return ev.trim().slice(0, 160);
    if (typeof ev !== 'object') return String(ev).slice(0, 160);
    const name = firstText(ev.label, ev.name, ev.tool, ev.type, ev.action);
    const detail = firstText(ev.detail, ev.message, ev.summary, ev.description, ev.status, ev.result, ev.error);
    let out = name;
    if (detail && detail !== name) out = name ? name + ' · ' + detail : detail;
    return out.replace(/\s+/g, ' ').trim().slice(0, 200);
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

  function isPending(message) {
    return Boolean(message && typeof message.id === 'string' && message.id.indexOf('pending-') === 0);
  }

  function pickError(data) {
    if (!data) return '';
    if (typeof data === 'string') return data;
    return firstText(data.error, data.message, data.detail);
  }

  function copyText(text) {
    if (!text) return Promise.resolve(false);
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; }).catch(function () {
        return legacyCopy(text);
      });
    }
    return Promise.resolve(legacyCopy(text));
  }

  function legacyCopy(text) {
    try {
      const area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.top = '-1000px';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return Boolean(ok);
    } catch (_) {
      return false;
    }
  }

  /* ---------- API ---------- */

  function api(path, options) {
    const opts = Object.assign({ credentials: 'same-origin', headers: {} }, options || {});
    opts.headers = Object.assign({}, opts.headers);
    if (opts.body !== undefined && opts.body !== null && typeof opts.body !== 'string') {
      opts.body = JSON.stringify(opts.body);
      opts.headers['Content-Type'] = 'application/json';
    }
    if (!opts.headers.Accept) opts.headers.Accept = 'application/json';
    return fetch(path, opts).catch(function () {
      throw new Error('Network error. Check your connection and try again.');
    }).then(async function (res) {
      let data = null;
      const text = await res.text();
      if (text) {
        try { data = JSON.parse(text); } catch (_) { data = null; }
      }
      if (res.status === 401) {
        showAuthGate(state.configured);
        const error = new Error(pickError(data) || 'Please sign in to continue.');
        error.status = 401;
        throw error;
      }
      if (!res.ok) {
        const error = new Error(pickError(data) || ('Request failed (' + res.status + ')'));
        error.status = res.status;
        error.data = data;
        throw error;
      }
      return data || {};
    });
  }

  async function bootstrap() {
    els.bootScreen.hidden = false;
    els.authGate.hidden = true;
    els.assistantApp.hidden = true;
    let me = null;
    try {
      const res = await fetch('/api/auth/me', {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' }
      });
      const text = await res.text();
      if (text) {
        try { me = JSON.parse(text); } catch (_) { me = null; }
      }
      if (!res.ok) throw new Error(pickError(me) || 'Could not verify your session.');
    } catch (err) {
      showAuthGate(state.configured, err.message || 'Could not reach the server. Try again.');
      return false;
    }
    me = me || {};
    state.configured = {
      google_configured: Boolean(me.google_configured),
      dev_login: Boolean(me.dev_login),
      admin_login: Boolean(me.admin_login)
    };
    if (!me.authenticated) {
      state.user = null;
      showAuthGate(state.configured);
      return false;
    }
    state.user = me.user || null;
    if (me.api_token_once) state.rawToken = String(me.api_token_once);
    enterApp();
    return true;
  }

  function showAuthGate(config, message) {
    state.authenticated = false;
    state.user = null;
    state.session = null;
    state.currentId = null;
    state.sessions = [];
    state.quickReplies = [];
    state.sending = false;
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
      const retry = make('button', 'btn ghost small', 'Try again');
      retry.type = 'button';
      retry.addEventListener('click', function () { bootstrap(); });
      body.appendChild(retry);
    }
    const cfg = state.configured || {};
    if (cfg.google_configured) {
      const link = document.createElement('a');
      link.className = 'btn google-btn';
      link.href = '/auth/google/login?next=/';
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

  function enterApp() {
    state.authenticated = true;
    els.bootScreen.hidden = true;
    els.authGate.hidden = true;
    els.assistantApp.hidden = false;
    renderUser();
    startNewSession();
    loadSessions();
  }

  function renderUser() {
    const user = state.user || {};
    const name = user.name || user.email || 'Signed in';
    els.userName.textContent = name;
    els.userEmail.textContent = user.email || (user.language ? languageLabel(user.language) + ' preferred' : '');
    clearNode(els.userAvatar);
    const picture = safePath(user.picture || '');
    if (picture) {
      const img = document.createElement('img');
      img.src = picture;
      img.alt = '';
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
    open.appendChild(make('span', 'session-title', session.title || 'Untitled collection'));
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

  function startNewSession() {
    if (state.sending) return;
    state.loadSeq += 1;
    state.currentId = null;
    state.session = null;
    state.quickReplies = [];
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
    if (!id || state.sending) return;
    const seq = ++state.loadSeq;
    state.currentId = id;
    state.quickReplies = [];
    renderSessionList();
    renderQuickReplies();
    setChatStatus('Loading collection…');
    setMobileView('chat');
    try {
      const data = await api('/api/sessions/' + encodeURIComponent(id));
      if (seq !== state.loadSeq) return;
      if (!data.session) throw new Error('Collection was not found.');
      applySession(normalizeSession(data.session));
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
    state.quickReplies = [];
    renderSessionList();
    renderMessages();
    renderQuickReplies();
    renderCollection();
    updateSendState();
  }

  async function deleteSession(session) {
    if (!session || !session.id || state.sending) return;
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
    if (state.user && (state.user.gender === 'male' || state.user.gender === 'female')) payload.gender = state.user.gender;
    const created = await api('/api/sessions', { method: 'POST', body: payload });
    const createdSession = created.session && typeof created.session === 'object' ? created.session : null;
    if (!createdSession || !createdSession.id) throw new Error('The server did not return a new collection.');
    let full = createdSession;
    try {
      const detail = await api('/api/sessions/' + encodeURIComponent(createdSession.id));
      if (detail.session) full = detail.session;
    } catch (err) {
      if (err.status === 401) throw err;
    }
    applySession(normalizeSession(full));
    return state.session;
  }

  /* ---------- Chat timeline ---------- */

  function setChatStatus(text, isError) {
    els.chatStatus.textContent = text || '';
    els.chatStatus.classList.toggle('error', Boolean(isError));
  }

  function scrollChatToBottom() {
    window.requestAnimationFrame(function () {
      els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    });
  }

  function updateSendState() {
    const busy = state.sending;
    els.chatSend.disabled = busy || !els.chatInput.value.trim();
    els.chatSend.textContent = busy ? 'Thinking…' : 'Send';
    els.chatForm.setAttribute('aria-busy', busy ? 'true' : 'false');
    els.chatMessages.setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  function renderMessages() {
    const container = els.chatMessages;
    clearNode(container);
    const messages = state.session && Array.isArray(state.session.messages) ? state.session.messages : [];
    if (!messages.length && !state.sending) {
      container.appendChild(renderWelcome());
      scrollChatToBottom();
      return;
    }
    for (const message of messages) {
      if (!message) continue;
      const role = message.role === 'user' ? 'user' : (message.role === 'tool' ? 'tool' : 'assistant');
      if (role === 'tool') {
        container.appendChild(renderToolRow(message));
        continue;
      }
      const row = make('div', 'message ' + role);
      row.appendChild(make('div', 'message-meta', role === 'user' ? 'You' : 'Assistant'));
      const bubble = make('div', 'bubble');
      const content = typeof message.content === 'string' ? message.content : (message.content === null || message.content === undefined ? '' : String(message.content));
      if (content) bubble.appendChild(make('div', 'bubble-text', content));
      const chips = Array.isArray(message.tool_events) && message.tool_events.length ? renderToolChips(message.tool_events) : null;
      if (chips) bubble.appendChild(chips);
      if (!content && !chips) bubble.appendChild(make('div', 'bubble-text', '(No message text)'));
      const time = formatTimestamp(message.created_at);
      if (time) bubble.appendChild(make('div', 'message-time', time));
      row.appendChild(bubble);
      container.appendChild(row);
    }
    if (state.sending) container.appendChild(renderTyping());
    scrollChatToBottom();
  }

  function renderWelcome() {
    const box = make('div', 'chat-welcome');
    const mark = make('div', 'welcome-mark', 'M');
    mark.setAttribute('aria-hidden', 'true');
    box.appendChild(mark);
    const user = state.user || {};
    const firstName = user.name ? String(user.name).trim().split(/\s+/)[0] : '';
    box.appendChild(make('h2', '', firstName ? 'Assalamu alaikum, ' + firstName : 'Assalamu alaikum'));
    box.appendChild(make('p', '', 'I can search the library, explain books, collect excerpts, and turn your collection into audio, video, PDF, or EPUB study artifacts. Pick a suggestion below or describe what you need.'));
    box.appendChild(make('p', 'welcome-hint', 'Your first message creates a collection. Rename it inline from the collection panel at any time.'));
    return box;
  }

  function renderToolChips(events) {
    const wrap = make('div', 'tool-chips');
    let added = 0;
    for (const ev of events) {
      if (!ev) continue;
      const label = toolEventLabel(ev);
      if (!label) continue;
      const isReader = ev && typeof ev === 'object' && firstText(ev.kind, ev.type) === 'reader' && ev.book_id && ev.lang;
      if (isReader) {
        const btn = make('button', 'tool-chip tool-chip-action', label);
        btn.type = 'button';
        btn.addEventListener('click', function () {
          openReader(String(ev.lang), String(ev.book_id), Math.max(1, parseInt(ev.page, 10) || 1));
        });
        wrap.appendChild(btn);
      } else {
        wrap.appendChild(make('span', 'tool-chip', label));
      }
      added += 1;
    }
    return added ? wrap : null;
  }

  function renderToolRow(message) {
    const row = make('div', 'message tool');
    const content = typeof message.content === 'string' && message.content.trim() ? message.content.trim() : toolEventLabel(message);
    if (content) row.appendChild(make('span', 'tool-chip', content));
    return row;
  }

  function renderTyping() {
    const row = make('div', 'message assistant typing');
    row.appendChild(make('div', 'message-meta', 'Assistant'));
    const bubble = make('div', 'bubble typing-bubble');
    const dots = make('span', 'typing-dots');
    dots.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < 3; i += 1) dots.appendChild(make('span', 'dot'));
    bubble.appendChild(dots);
    bubble.appendChild(make('span', 'sr-only', 'Thinking…'));
    row.appendChild(bubble);
    return row;
  }

  function normalizeQuickReplies(raw) {
    if (!Array.isArray(raw)) return [];
    const out = [];
    for (const item of raw) {
      if (typeof item === 'string') {
        const text = item.trim();
        if (text) out.push({ label: text, send: text });
        continue;
      }
      if (!item || typeof item !== 'object') continue;
      const label = firstText(item.label, item.text, item.title, item.prompt, item.message);
      if (!label) continue;
      const kind = firstText(item.kind, item.type, item.action);
      if (kind === 'reader' && item.book_id && item.lang) {
        out.push({
          label: label,
          reader: { lang: String(item.lang), bookId: String(item.book_id), page: Math.max(1, parseInt(item.page, 10) || 1) }
        });
      } else {
        out.push({ label: label, send: firstText(item.prompt, item.message, item.text) || label });
      }
    }
    return out;
  }

  function renderQuickReplies() {
    const wrap = els.quickReplies;
    clearNode(wrap);
    const messages = state.session && Array.isArray(state.session.messages) ? state.session.messages : [];
    let chips = [];
    if (state.quickReplies.length) {
      chips = state.quickReplies;
    } else if (!messages.length && !state.sending) {
      chips = DEFAULT_PROMPTS.map(function (text) { return { label: text, send: text }; });
    }
    if (!chips.length) {
      wrap.hidden = true;
      return;
    }
    wrap.hidden = false;
    for (const chip of chips) {
      const btn = make('button', 'chip', chip.label);
      btn.type = 'button';
      btn.addEventListener('click', function () {
        if (state.sending) return;
        if (chip.reader) {
          openReader(chip.reader.lang, chip.reader.bookId, chip.reader.page);
          return;
        }
        const text = chip.send || chip.label;
        els.chatInput.value = text;
        updateSendState();
        sendMessage(text);
      });
      wrap.appendChild(btn);
    }
  }

  async function sendMessage(rawText) {
    const message = String(rawText || '').trim();
    if (!message || state.sending || !state.authenticated) return;
    els.chatInput.value = '';
    state.sending = true;
    state.quickReplies = [];
    setChatStatus('Thinking through your request…');
    renderQuickReplies();
    updateSendState();
    renderMessages();
    try {
      const session = await ensureSession(message);
      const optimistic = {
        id: 'pending-' + Date.now(),
        role: 'user',
        content: message,
        created_at: Date.now() / 1000
      };
      session.messages = (session.messages || []).concat([optimistic]);
      renderMessages();
      const payload = { message: message };
      const lang = session.language || (state.user && state.user.language);
      if (lang) payload.language = lang;
      const data = await api('/api/sessions/' + encodeURIComponent(session.id) + '/messages', {
        method: 'POST',
        body: payload
      });
      const serverSession = data.session && typeof data.session === 'object' ? data.session : null;
      if (!serverSession) throw new Error('The server did not return the updated collection.');
      const merged = mergeSessionFields(state.session, serverSession);
      if (!Array.isArray(serverSession.messages) || !serverSession.messages.length) {
        const base = (state.session && Array.isArray(state.session.messages) ? state.session.messages : []).filter(function (m) { return !isPending(m); });
        base.push({
          id: 'reply-' + Date.now(),
          role: 'assistant',
          content: typeof data.reply === 'string' ? data.reply : '',
          tool_events: Array.isArray(data.tool_events) ? data.tool_events : [],
          created_at: Date.now() / 1000
        });
        merged.messages = base;
      }
      state.sending = false;
      state.session = merged;
      state.currentId = merged.id;
      rememberSession(merged);
      state.quickReplies = normalizeQuickReplies(data.quick_replies);
      renderSessionList();
      renderCollection();
      renderMessages();
      renderQuickReplies();
      setChatStatus('');
      setMobileView('chat');
    } catch (err) {
      if (state.session && Array.isArray(state.session.messages)) {
        state.session.messages = state.session.messages.filter(function (m) { return !isPending(m); });
      }
      state.sending = false;
      renderMessages();
      renderQuickReplies();
      if (err.status !== 401) {
        setChatStatus('Could not send message: ' + (err.message || 'Please try again.'), true);
        if (!els.chatInput.value.trim()) els.chatInput.value = message;
      }
    } finally {
      state.sending = false;
      updateSendState();
      if (state.authenticated) els.chatInput.focus();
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
    els.collectionSummary.textContent = hasSession
      ? (session.summary && session.summary.trim() ? session.summary : 'No summary yet. Ask the assistant to describe or organize this collection.')
      : 'Start chatting to shape a collection. Books, excerpts, notes, and generated audio or documents will appear here.';
    renderShare(session);
    renderItems(session);
    renderArtifacts(session);
    els.itemCount.textContent = String(session && Array.isArray(session.items) ? session.items.length : 0);
    els.artifactCount.textContent = String(session && Array.isArray(session.artifacts) ? session.artifacts.length : 0);
    updateSendState();
  }

  function renderShare(session) {
    const shareOn = Boolean(session && session.is_public);
    els.shareBtn.textContent = shareOn ? 'Sharing on' : 'Share';
    els.shareBtn.setAttribute('aria-pressed', shareOn ? 'true' : 'false');
    els.shareBtn.setAttribute('aria-label', shareOn ? 'Disable public sharing' : 'Enable public sharing');
    els.shareBtn.disabled = !session;
    const path = shareOn && session ? safePath(session.public_url || '') : null;
    if (path) {
      const absolute = absoluteFromPath(path);
      els.shareUrl.href = path;
      els.shareUrl.textContent = absolute || path;
      els.shareUrl.hidden = false;
      els.shareLinkRow.hidden = false;
      els.copyShareBtn.hidden = false;
    } else {
      els.shareUrl.removeAttribute('href');
      els.shareUrl.textContent = '';
      els.shareUrl.hidden = true;
      els.shareLinkRow.hidden = true;
      els.copyShareBtn.hidden = true;
    }
  }

  async function toggleShare() {
    const session = state.session;
    if (!session || !session.id || els.shareBtn.disabled) return;
    const target = !session.is_public;
    els.shareBtn.disabled = true;
    try {
      const data = await api('/api/sessions/' + encodeURIComponent(session.id), {
        method: 'PATCH',
        body: { is_public: target }
      });
      const incoming = data.session && typeof data.session === 'object' ? data.session : {};
      const next = mergeSessionFields(state.session, incoming);
      next.is_public = typeof incoming.is_public === 'boolean' ? incoming.is_public : target;
      if (!next.is_public) next.public_url = '';
      else if (incoming.public_url) next.public_url = incoming.public_url;
      state.session = next;
      rememberSession(next);
      renderSessionList();
      renderShare(next);
      if (next.is_public && !safePath(next.public_url || '')) {
        setChatStatus('Sharing is on, but the server did not return a share link. Reload the collection to refresh it.', true);
      }
    } catch (err) {
      if (err.status !== 401) setChatStatus('Could not update sharing: ' + err.message, true);
    } finally {
      if (state.session) els.shareBtn.disabled = false;
    }
  }

  async function copyShare() {
    const session = state.session;
    if (!session || !session.is_public) return;
    const path = safePath(session.public_url || '');
    const text = path ? (absoluteFromPath(path) || path) : '';
    if (!text) return;
    const ok = await copyText(text);
    els.copyShareBtn.textContent = ok ? 'Copied' : 'Copy failed';
    window.setTimeout(function () {
      els.copyShareBtn.textContent = 'Copy share URL';
    }, 1600);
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
      wrap.appendChild(make('div', 'empty-state', session
        ? 'No items yet. Ask the assistant to add books, excerpts, or notes.'
        : 'Books, excerpts, and notes added during your chat will appear here.'));
      return;
    }
    for (const item of items) {
      if (item) wrap.appendChild(renderItem(item));
    }
  }

  function renderItem(item) {
    const kind = ITEM_KINDS.indexOf(item.kind) !== -1 ? item.kind : 'book';
    const card = make('article', 'collection-item kind-' + kind);
    const head = make('div', 'item-head');
    head.appendChild(make('span', 'badge kind-badge', KIND_LABELS[kind] || 'Book'));
    if (item.id !== undefined && item.id !== null) {
      const remove = make('button', 'link-btn item-remove', 'Remove');
      remove.type = 'button';
      remove.setAttribute('aria-label', 'Remove ' + (item.title || KIND_LABELS[kind] || 'item') + ' from collection');
      remove.addEventListener('click', function () { removeItem(item.id); });
      head.appendChild(remove);
    }
    card.appendChild(head);

    const titleText = item.title || item.book_id || (kind === 'note' ? 'Note' : 'Untitled');
    const title = make('h4', 'item-title', titleText);
    if (item.lang) {
      title.lang = item.lang;
      title.dir = directionFor(item.lang);
    }
    card.appendChild(title);

    const metaParts = [];
    if (item.author) metaParts.push(item.author);
    if (item.lang) metaParts.push(languageLabel(item.lang));
    if (item.page_start) {
      const start = Number(item.page_start);
      const end = item.page_end ? Number(item.page_end) : start;
      metaParts.push(end > start ? 'Pages ' + start + '–' + end : 'Page ' + start);
    }
    if (metaParts.length) card.appendChild(make('p', 'item-meta', metaParts.join(' · ')));

    const bodyText = kind === 'note' ? (item.note || '') : (item.text || item.note || '');
    if (bodyText) {
      const body = make('p', 'item-excerpt', bodyText);
      if (item.lang && kind !== 'note') {
        body.lang = item.lang;
        body.dir = directionFor(item.lang);
      }
      card.appendChild(body);
    }

    const lang = item.lang || (state.session && state.session.language) || 'ur';
    if (kind !== 'note' && item.book_id) {
      const actions = make('div', 'item-actions');
      const read = make('button', 'btn ghost small item-read', 'Read');
      read.type = 'button';
      read.setAttribute('aria-label', 'Read ' + titleText);
      read.addEventListener('click', function () {
        openReader(lang, item.book_id, Math.max(1, parseInt(item.page_start, 10) || 1));
      });
      actions.appendChild(read);
      card.appendChild(actions);
    }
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
      wrap.appendChild(make('div', 'empty-state', session
        ? 'No artifacts yet. Ask for an audio summary, PDF, or EPUB of this collection.'
        : 'Generated audio, video, PDF, and EPUB files will appear here.'));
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

  /* ---------- Reader ---------- */

  function openReader(lang, bookId, page) {
    const id = String(bookId || '').trim();
    if (!id) return;
    const safeLang = typeof lang === 'string' && lang.trim() ? lang.trim() : ((state.session && state.session.language) || 'ur');
    state.reader = {
      lang: safeLang,
      bookId: id,
      page: Math.max(1, parseInt(page, 10) || 1),
      pageCount: 1,
      data: null,
      requestSeq: 0
    };
    els.readerBackdrop.hidden = false;
    els.readerTitle.textContent = 'Loading…';
    els.readerTitle.removeAttribute('lang');
    els.readerTitle.removeAttribute('dir');
    els.readerAuthor.textContent = '';
    els.readerAuthor.removeAttribute('lang');
    els.readerAuthor.removeAttribute('dir');
    els.readerPageTotal.textContent = '';
    els.readerPageInput.value = String(state.reader.page);
    els.readerPageInput.removeAttribute('max');
    els.readerPrev.disabled = true;
    els.readerNext.disabled = true;
    els.addExcerptBtn.disabled = true;
    els.readerAddStatus.textContent = '';
    els.readerAddStatus.classList.remove('error');
    els.readerContent.replaceChildren(make('p', 'reader-loading', 'Loading page…'));
    loadReaderPage(state.reader.page);
  }

  function closeReader() {
    if (!state.reader && els.readerBackdrop.hidden) return;
    state.reader = null;
    els.readerBackdrop.hidden = true;
    clearNode(els.readerContent);
    els.readerTitle.textContent = '';
    els.readerAuthor.textContent = '';
    els.readerPageTotal.textContent = '';
    els.readerAddStatus.textContent = '';
    els.readerAddStatus.classList.remove('error');
    els.readerPrev.disabled = true;
    els.readerNext.disabled = true;
    els.addExcerptBtn.disabled = true;
  }

  async function loadReaderPage(page) {
    const reader = state.reader;
    if (!reader) return;
    const seq = reader.requestSeq + 1;
    reader.requestSeq = seq;
    const target = Math.max(1, parseInt(page, 10) || 1);
    els.readerContent.replaceChildren(make('p', 'reader-loading', 'Loading page…'));
    els.readerPrev.disabled = true;
    els.readerNext.disabled = true;
    els.addExcerptBtn.disabled = true;
    els.readerAddStatus.textContent = '';
    els.readerAddStatus.classList.remove('error');
    try {
      const data = await api('/api/reader?lang=' + encodeURIComponent(reader.lang) + '&id=' + encodeURIComponent(reader.bookId) + '&page=' + encodeURIComponent(target));
      if (state.reader !== reader || reader.requestSeq !== seq) return;
      reader.data = data;
      reader.page = Number(data.page) || target;
      reader.pageCount = Math.max(1, Number(data.page_count) || reader.page);
      const book = data.book && typeof data.book === 'object' ? data.book : {};
      const title = book.title || reader.bookId;
      els.readerTitle.textContent = title;
      els.readerTitle.lang = reader.lang;
      els.readerTitle.dir = directionFor(reader.lang);
      els.readerAuthor.textContent = book.author || '';
      els.readerAuthor.lang = reader.lang;
      els.readerAuthor.dir = directionFor(reader.lang);
      els.readerPageInput.value = String(reader.page);
      els.readerPageInput.min = '1';
      els.readerPageInput.max = String(reader.pageCount);
      els.readerPageTotal.textContent = 'of ' + reader.pageCount.toLocaleString();
      const hasPrev = data.has_prev !== undefined ? Boolean(data.has_prev) : reader.page > 1;
      const hasNext = data.has_next !== undefined ? Boolean(data.has_next) : reader.page < reader.pageCount;
      els.readerPrev.disabled = !hasPrev;
      els.readerNext.disabled = !hasNext;
      renderReaderPage(reader, data, book);
      els.addExcerptBtn.disabled = false;
    } catch (err) {
      if (state.reader !== reader || reader.requestSeq !== seq) return;
      if (err.status === 401) {
        closeReader();
        return;
      }
      els.readerContent.replaceChildren(make('p', 'reader-error', 'Could not load this page: ' + (err.message || 'Unknown error')));
    }
  }

  function renderReaderPage(reader, data, book) {
    const fragment = document.createDocumentFragment();
    if (data.image_available) {
      const img = document.createElement('img');
      img.className = 'reader-page-image';
      img.loading = 'lazy';
      img.decoding = 'async';
      img.alt = 'Scanned page ' + reader.page + (book.title ? ' of ' + book.title : '');
      img.src = '/api/page-image?lang=' + encodeURIComponent(reader.lang) + '&id=' + encodeURIComponent(reader.bookId) + '&page=' + encodeURIComponent(reader.page);
      fragment.appendChild(img);
    }
    const text = typeof data.text === 'string' ? data.text : '';
    const hasText = Boolean(text.trim());
    if (hasText) {
      const body = make('div', 'reader-page-text', text);
      body.lang = reader.lang;
      body.dir = directionFor(reader.lang);
      fragment.appendChild(body);
    }
    if (!hasText && !data.image_available) {
      const warning = make('div', 'reader-quality-warning');
      warning.appendChild(make('strong', '', 'This page has no readable text'));
      warning.appendChild(make('span', '', 'The extracted text is unavailable or unclear for this page. Try the next or previous page.'));
      fragment.appendChild(warning);
    } else if (!hasText && data.image_available) {
      fragment.appendChild(make('p', 'reader-note', 'No cleaned text is available for this page — use the scanned page image above.'));
    }
    els.readerContent.replaceChildren(fragment);
    els.readerContent.scrollTop = 0;
    els.readerBackdrop.scrollTop = 0;
  }

  function goToReaderPage() {
    const reader = state.reader;
    if (!reader) return;
    let page = parseInt(els.readerPageInput.value, 10);
    if (!Number.isFinite(page)) page = reader.page;
    page = Math.min(Math.max(page, 1), reader.pageCount || page);
    els.readerPageInput.value = String(page);
    if (page !== reader.page) loadReaderPage(page);
  }

  async function addExcerptFromReader() {
    const reader = state.reader;
    if (!reader || !reader.data || els.addExcerptBtn.disabled) return;
    els.addExcerptBtn.disabled = true;
    els.readerAddStatus.classList.remove('error');
    els.readerAddStatus.textContent = 'Adding…';
    try {
      const session = await ensureSession('');
      const book = reader.data.book && typeof reader.data.book === 'object' ? reader.data.book : {};
      const text = typeof reader.data.text === 'string' ? reader.data.text.slice(0, 2000) : '';
      const payload = {
        kind: 'excerpt',
        lang: reader.lang,
        book_id: reader.bookId,
        title: book.title || reader.bookId,
        author: book.author || '',
        page_start: reader.page,
        page_end: reader.page,
        text: text
      };
      const data = await api('/api/sessions/' + encodeURIComponent(session.id) + '/items', {
        method: 'POST',
        body: payload
      });
      const incoming = data.session && typeof data.session === 'object' ? data.session : {};
      const next = mergeSessionFields(state.session, incoming);
      if (!Array.isArray(incoming.items)) {
        const local = Object.assign({ id: 'local-' + Date.now(), created_at: Date.now() / 1000 }, payload);
        next.items = (next.items || []).concat([local]);
      }
      state.session = next;
      rememberSession(next);
      renderSessionList();
      renderCollection();
      setMobileView('collection');
      if (state.reader === reader) {
        els.readerAddStatus.textContent = 'Added to collection';
        els.addExcerptBtn.disabled = false;
      }
    } catch (err) {
      if (err.status !== 401 && state.reader === reader) {
        els.readerAddStatus.textContent = 'Could not add excerpt: ' + (err.message || 'Please try again.');
        els.readerAddStatus.classList.add('error');
        els.addExcerptBtn.disabled = false;
      }
    }
  }

  /* ---------- Settings / tokens ---------- */

  function openSettings() {
    if (!state.authenticated) return;
    populateProfile();
    els.profileStatus.textContent = '';
    els.profileStatus.classList.remove('error');
    els.tokenStatus.textContent = '';
    els.tokenStatus.classList.remove('error');
    if (state.rawToken) {
      showRawToken(state.rawToken);
      state.rawToken = null;
    } else {
      hideRawToken();
    }
    els.settingsModal.hidden = false;
    loadTokens();
  }

  function closeSettings() {
    els.settingsModal.hidden = true;
    els.profileStatus.textContent = '';
    els.profileStatus.classList.remove('error');
    els.tokenStatus.textContent = '';
    els.tokenStatus.classList.remove('error');
    hideRawToken();
    state.rawToken = null;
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
    els.readerBackdrop.hidden = true;
    state.reader = null;
    hideRawToken();
    state.rawToken = null;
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
    els.shareBtn.addEventListener('click', toggleShare);
    els.copyShareBtn.addEventListener('click', copyShare);

    els.readerClose.addEventListener('click', closeReader);
    els.readerBackdrop.addEventListener('click', function (ev) {
      if (ev.target === els.readerBackdrop) closeReader();
    });
    els.readerPrev.addEventListener('click', function () {
      const reader = state.reader;
      if (reader && reader.page > 1) loadReaderPage(reader.page - 1);
    });
    els.readerNext.addEventListener('click', function () {
      const reader = state.reader;
      if (reader && reader.pageCount && reader.page < reader.pageCount) loadReaderPage(reader.page + 1);
    });
    els.readerPageInput.addEventListener('change', goToReaderPage);
    els.readerPageInput.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        goToReaderPage();
      }
    });
    els.addExcerptBtn.addEventListener('click', addExcerptFromReader);

    els.menuBtn.addEventListener('click', function () { setMobileSidebar(true); });
    els.sidebarBackdrop.addEventListener('click', function () { setMobileSidebar(false); });
    els.mobileChatTab.addEventListener('click', function () { setMobileView('chat'); });
    els.mobileCollectionTab.addEventListener('click', function () { setMobileView('collection'); });

    document.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Escape') return;
      if (!els.settingsModal.hidden) {
        closeSettings();
      } else if (!els.readerBackdrop.hidden) {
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
