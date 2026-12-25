(() => {
  "use strict";

  const FANN_LABELS = {
    fatawa: "Fatawa", tafsir: "Tafsir", quran: "Quranic sciences", sharh_hadith: "Hadith commentaries",
    usul_hadith: "Hadith sciences", hadith: "Hadith", usul_fiqh: "Usul al-Fiqh", fiqh: "Fiqh",
    aqaid: "Aqeedah", tasawwuf: "Tasawwuf", azkar: "Duas & adhkar", seerah: "Seerah", naat: "Naat & poetry",
    tareekh: "History", tarajim: "Biographies", lugha: "Language & literature", nahw: "Grammar",
    mantiq: "Logic & philosophy", other: "Other"
  };
  const MASLAK_LABELS = {
    ahlesunnat: "Ahl-e-Sunnat", deobandi: "Deobandi", ahlehadith: "Ahl-e-Hadith / Salafi", shia: "Shia",
    qadiani: "Qadiani", ghair_muslim: "Non-Muslim", other: "Other", none: "Not identified"
  };
  const SECTION_LABELS = { darsiyat: "Darsiyat (syllabus)", makhtutat: "Manuscripts", taaruf: "About books" };
  const SOURCE_LABELS = {
    archive: "archive.org", telegram: "Telegram", kitabosunnat: "Kitabosunnat", idara: "Idara Ahl-e-Sunnat",
    dawateislami: "Dawat-e-Islami", alahazratnetwork: "Alahazrat Network", alahazratnet: "Alahazrat.net",
    alarifeen: "Al-Arifeen", aswaja: "Aswaja Books", islamtheworld: "Islam the World Religion", gdrive: "Google Drive"
  };
  const LANG_LABELS = { ur: "Urdu", ar: "Arabic", en: "English", hi: "Hindi" };
  const GENDER_LABELS = { male: "Male", female: "Female" };
  const VALID_LANGS = ["ur", "ar", "en", "hi"];
  const VALID_GENDERS = ["male", "female"];
  const LIBRARY_PAGE_SIZE = 200;

  const state = {
    stats: null, lang: "ur", q: "", filters: {}, sort: "relevance",
    limit: 30, offset: 0, total: 0, loading: false, requestId: 0,
    searchMode: "catalog", readableOnly: false, reader: null,
    library: {
      offset: 0, loaded: 0, total: null, perLanguageTotal: null, targetTotal: null,
      hasMore: false, loading: false, ids: new Set(), token: 0
    },
    readerFont: parseFloat(localStorage.getItem("maktaba:font") || "1.15"),
    profile: { gender: "male", language: "ur" },
    profileSaved: false, profileSaving: false, profileError: "",
    voice: null, daily: null, dailyRequestId: 0,
    dailyAudio: { objectUrl: null, key: null, controller: null, src: null },
    podcast: { lang: "ur", gender: "male", episodes: [], current: null, playingKey: null, feed: "" },
    podcastAudio: { key: null, src: null }, podcastRequestId: 0,
    readerAudio: { objectUrl: null, pageKey: null, controller: null, src: null },
    installPrompt: null
  };

  const $ = (sel) => document.querySelector(sel);
  const els = {
    tabs: $("#languageTabs"), search: $("#searchInput"), sort: $("#sortSelect"),
    searchMode: $("#searchMode"), readableOnly: $("#readableOnly"),
    fann: $("#fannFilter"), maslak: $("#maslakFilter"), century: $("#centuryFilter"),
    source: $("#sourceFilter"), section: $("#sectionFilter"), clear: $("#clearFilters"),
    summary: $("#summary"), results: $("#results"), pagination: $("#pagination"),
    modalBackdrop: $("#modalBackdrop"), modalBody: $("#modalBody"), modalClose: $("#modalClose"),
    attribution: $("#attribution"), updated: $("#updated"),
    readerBackdrop: $("#readerBackdrop"), readerBack: $("#readerBack"), readerClose: $("#readerClose"),
    readerTitle: $("#readerTitle"), readerAuthor: $("#readerAuthor"),
    readerPrev: $("#readerPrev"), readerNext: $("#readerNext"),
    readerPageInfo: $("#readerPageInfo"), readerPageBottom: $("#readerPageBottom"),
    readerPageInput: $("#readerPageInput"), readerPageTotal: $("#readerPageTotal"),
    readerFontDown: $("#readerFontDown"), readerFontUp: $("#readerFontUp"),
    readerSearchForm: $("#readerSearchForm"), readerSearchInput: $("#readerSearchInput"),
    readerSearchResults: $("#readerSearchResults"), readerContent: $("#readerContent"),
    readerSource: $("#readerSource"),
    installBtn: $("#installBtn"), profileBadge: $("#profileBadge"), profileStatus: $("#profileStatus"),
    profileVoice: $("#profileVoice"), genderMale: $("#genderMale"), genderFemale: $("#genderFemale"),
    dailyContent: $("#dailyContent"), dailyDate: $("#dailyDate"), dailyFeed: $("#dailyFeedLink"),
    dailyListen: $("#dailyListenBtn"), dailyAudio: $("#dailyAudio"), dailyAudioStatus: $("#dailyAudioStatus"),
    podcastFeed: $("#podcastFeedLink"), podcastPlayer: $("#podcastPlayer"), podcastNow: $("#podcastNow"),
    podcastEpisodes: $("#podcastEpisodes"),
    readerListen: $("#readerListen"), readerAudioWrap: $("#readerAudioWrap"),
    readerAudio: $("#readerAudio"), readerAudioStatus: $("#readerAudioStatus"),
    readerCopyNote: $("#readerCopyNote"),
    chatOpenBtn: $("#chatOpenBtn"), chatBackdrop: $("#chatBackdrop"), chatPanel: $("#chatPanel"),
    chatClose: $("#chatClose"), chatMessages: $("#chatMessages"), chatQuick: $("#chatQuick"),
    chatForm: $("#chatForm"), chatInput: $("#chatInput"), chatSend: $("#chatSend")
  };

  const chatState = { started: false, busy: false, history: [] };

  function appendChatMessage(role, text, actions) {
    if (!els.chatMessages) return null;
    const bubble = el("div", { class: "chat-msg " + role, text: text || "" });
    if (actions && actions.length) {
      const wrap = el("div", { class: "chat-actions" });
      for (const action of actions) {
        wrap.appendChild(el("button", {
          type: "button", class: "chat-action", text: action.label || "Open",
          onclick: () => handleChatAction(action)
        }));
      }
      bubble.appendChild(wrap);
    }
    els.chatMessages.appendChild(bubble);
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    return bubble;
  }

  function renderChatQuick(items) {
    if (!els.chatQuick) return;
    els.chatQuick.replaceChildren();
    for (const item of (items || [])) {
      els.chatQuick.appendChild(el("button", {
        type: "button", text: item,
        onclick: () => sendChatMessage(item)
      }));
    }
  }

  function openChat() {
    if (!els.chatBackdrop) return;
    els.chatBackdrop.hidden = false;
    if (!chatState.started) {
      chatState.started = true;
      appendChatMessage("assistant",
        "Assalamu alaikum! I’m your library guide. I can run guided tours, find books, read pages, show sections, download text, and open today’s audiobook. What are you looking for?");
      renderChatQuick([
        "Guide me through Fiqh",
        "Guide me through Hadith",
        "Find a book about prayer",
        "Today's audiobook"
      ]);
    }
    setTimeout(() => { try { els.chatInput.focus(); } catch (e) {} }, 40);
  }

  function closeChat() {
    if (els.chatBackdrop) els.chatBackdrop.hidden = true;
  }

  async function handleChatAction(action) {
    if (!action) return;
    const kind = action.kind;
    if (kind === "reader") {
      closeChat();
      openReader(action.lang || state.lang, action.book_id, null, action.page || 1);
    } else if (kind === "book") {
      closeChat();
      try {
        const data = await api("/api/book", { lang: action.lang || state.lang, id: action.book_id });
        openBook(data);
      } catch (err) {
        els.summary.textContent = "Could not open book: " + err.message;
      }
    } else if (kind === "search") {
      closeChat();
      state.q = action.query || "";
      state.searchMode = "catalog";
      state.readableOnly = false;
      state.offset = 0;
      if (els.search) els.search.value = state.q;
      if (els.searchMode) els.searchMode.value = "catalog";
      if (els.readableOnly) els.readableOnly.checked = false;
      resetLibraryState();
      await loadBooks();
      const target = document.querySelector(".browse-head");
      if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    } else if (kind === "download") {
      window.open(action.url, "_blank", "noopener");
    } else if (kind === "daily") {
      closeChat();
      const target = document.getElementById("dailySection");
      if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    } else if (kind === "browse") {
      closeChat();
      const target = document.querySelector(".browse-head");
      if (target) target.scrollIntoView({ behavior: "smooth", block: "start" });
    } else if (kind === "chat" && action.message) {
      await sendChatMessage(action.message);
    }
  }

  async function sendChatMessage(rawText) {
    const text = String(rawText || "").trim();
    if (!text || chatState.busy) return;
    chatState.busy = true;
    if (els.chatSend) els.chatSend.disabled = true;
    appendChatMessage("user", text);
    renderChatQuick([]);
    const loading = appendChatMessage("assistant loading", "Thinking…");
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, lang: state.lang, history: chatState.history })
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
      if (loading) loading.remove();
      appendChatMessage("assistant", data.reply || "(no reply)", data.actions || []);
      renderChatQuick(data.quick_replies || []);
      chatState.history.push({ role: "user", content: text });
      chatState.history.push({ role: "assistant", content: data.reply || "" });
      chatState.history = chatState.history.slice(-8);
    } catch (err) {
      if (loading) loading.remove();
      appendChatMessage("assistant", "Sorry, I couldn’t answer that: " + (err.message || err));
    } finally {
      chatState.busy = false;
      if (els.chatSend) els.chatSend.disabled = false;
      els.chatInput.value = "";
      try { els.chatInput.focus(); } catch (e) {}
    }
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined || v === false) continue;
        if (k === "text") node.textContent = v;
        else if (k === "class") node.className = v;
        else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, v);
      }
    }
    for (const child of (children || [])) {
      if (child === null || child === undefined) continue;
      node.appendChild(typeof child === "string" ? document.createTextNode(child) : child);
    }
    return node;
  }

  async function api(path, params) {
    const url = new URL(path, window.location.origin);
    for (const [k, v] of Object.entries(params || {})) {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
    }
    const res = await fetch(url);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    return data;
  }

  async function postJson(path, body) {
    const res = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {})
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    return data;
  }

  function errorMessage(err) {
    return (err && err.message) ? err.message : String(err || "unknown error");
  }

  function cookieValue(name) {
    const prefix = encodeURIComponent(name) + "=";
    for (const part of document.cookie.split(";")) {
      const trimmed = part.trim();
      if (trimmed.startsWith(prefix)) {
        const raw = trimmed.slice(prefix.length);
        try { return decodeURIComponent(raw); } catch (_) { return raw; }
      }
    }
    return "";
  }

  let profileSaveChain = Promise.resolve();

  function queueProfileSave(payload) {
    const run = async () => {
      try {
        const profile = await postJson("/api/profile", payload);
        return { ok: true, profile };
      } catch (err) {
        return { ok: false, error: err };
      }
    };
    const task = profileSaveChain.then(run, run);
    profileSaveChain = task.then(() => undefined, () => undefined);
    return task;
  }

  async function fetchTtsBlob(params, signal) {
    const url = new URL("/api/tts", window.location.origin);
    for (const [k, v] of Object.entries(params || {})) {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
    }
    const res = await fetch(url, { credentials: "same-origin", signal });
    const ctype = res.headers.get("content-type") || "";
    if (!res.ok || ctype.includes("application/json")) {
      let message = "HTTP " + res.status;
      try {
        const data = await res.json();
        if (data && data.error) message = data.error;
      } catch (_) {}
      throw new Error(message);
    }
    const blob = await res.blob();
    if (!blob.size) throw new Error("The server returned empty audio");
    return URL.createObjectURL(blob);
  }

  function langLabel(lang) {
    const info = state.stats && state.stats.languages && state.stats.languages[lang];
    return (info && info.label) || LANG_LABELS[lang] || lang || "";
  }

  function applyProfile(data) {
    if (!data || typeof data !== "object") return;
    if (VALID_GENDERS.includes(data.gender)) state.profile.gender = data.gender;
    if (VALID_LANGS.includes(data.language)) state.profile.language = data.language;
  }

  async function loadProfile() {
    const cookieGender = cookieValue("maktaba_gender");
    const cookieLang = cookieValue("maktaba_lang");
    state.profileSaved = Boolean(cookieGender);
    if (VALID_GENDERS.includes(cookieGender)) state.profile.gender = cookieGender;
    if (VALID_LANGS.includes(cookieLang)) state.profile.language = cookieLang;
    try {
      applyProfile(await api("/api/profile"));
    } catch (_) {
      // Profile endpoint unavailable: keep cookie/default values.
    }
  }

  function voiceInfoFrom(data) {
    const src = (data && typeof data === "object") ? data : {};
    const v = src.voice;
    if (v && typeof v === "object") {
      return {
        voice: v.voice || v.name || v.id || "",
        gender: VALID_GENDERS.includes(v.gender) ? v.gender : "",
        lang: v.lang || ""
      };
    }
    return {
      voice: typeof v === "string" ? v : (src.voice_name || src.voice_id || ""),
      gender: VALID_GENDERS.includes(src.gender) ? src.gender : "",
      lang: src.lang || ""
    };
  }

  function effectiveGenderFor(data, fallback) {
    const info = voiceInfoFrom(data);
    if (info.gender) return info.gender;
    if (data && VALID_GENDERS.includes(data.gender)) return data.gender;
    return VALID_GENDERS.includes(fallback) ? fallback : "male";
  }

  function setActiveVoice(data, effective, fallbackLang) {
    const info = voiceInfoFrom(data);
    state.voice = {
      voice: info.voice || "",
      gender: VALID_GENDERS.includes(info.gender) ? info.gender : effective,
      lang: info.lang || fallbackLang || state.lang
    };
    renderProfileVoice();
  }

  function adoptServerGender(gender) {
    if (!VALID_GENDERS.includes(gender) || state.profile.gender === gender) return;
    state.profile.gender = gender;
    renderProfile();
  }

  function renderProfileVoice() {
    if (!els.profileVoice) return;
    const v = state.voice || {};
    const parts = [];
    if (v.voice) parts.push(v.voice);
    if (VALID_GENDERS.includes(v.gender)) parts.push(GENDER_LABELS[v.gender] + " voice");
    if (v.lang) parts.push(langLabel(v.lang));
    els.profileVoice.textContent = parts.length
      ? "Server-selected voice: " + parts.join(" · ")
      : "The server selects the voice automatically from your profile.";
  }

  function renderProfile() {
    if (!els.profileBadge) return;
    const gender = VALID_GENDERS.includes(state.profile.gender) ? state.profile.gender : "male";
    const lang = state.lang || state.profile.language || "ur";
    for (const btn of [els.genderMale, els.genderFemale]) {
      if (!btn) continue;
      const active = btn.dataset.gender === gender;
      btn.setAttribute("aria-pressed", active ? "true" : "false");
      btn.disabled = Boolean(state.profileSaving);
    }
    els.profileBadge.textContent = GENDER_LABELS[gender] + " · " + langLabel(lang);
    let status;
    if (state.profileSaving) status = "Saving profile…";
    else if (state.profileError) status = state.profileError;
    else if (!state.profileSaved) status = "Choose your voice — it is saved to this browser and applied by the server.";
    else status = "Saved · " + GENDER_LABELS[gender] + " voice · " + langLabel(lang);
    if (els.profileStatus) {
      els.profileStatus.textContent = status;
      els.profileStatus.classList.toggle("error", Boolean(state.profileError) && !state.profileSaving);
    }
    renderProfileVoice();
  }

  async function chooseGender(gender) {
    if (!VALID_GENDERS.includes(gender) || state.profileSaving) return;
    if (state.profile.gender === gender && state.profileSaved) return;
    const previous = { ...state.profile };
    state.profile.gender = gender;
    state.profile.language = state.lang;
    state.profileSaving = true;
    state.profileError = "";
    state.voice = null;
    renderProfile();
    const payload = { gender, language: state.lang };
    const result = await queueProfileSave(payload);
    if (result.ok) {
      state.profileSaved = true;
      if (result.profile && VALID_GENDERS.includes(result.profile.gender)) {
        state.profile.gender = result.profile.gender;
      }
    } else if (state.profile.gender === gender) {
      state.profile.gender = previous.gender;
      state.profileError = "Could not save profile: " + errorMessage(result.error);
    }
    state.profileSaving = false;
    renderProfile();
    if (result.ok) {
      await Promise.all([loadDaily(), loadPodcast()]);
    }
  }

  async function persistProfileLanguage(lang) {
    if (!VALID_LANGS.includes(lang)) return;
    const payload = { gender: state.profile.gender, language: lang };
    const result = await queueProfileSave(payload);
    if (result.ok) {
      state.profileSaved = true;
      if (result.profile && VALID_GENDERS.includes(result.profile.gender) && state.profile.language === lang) {
        state.profile.gender = result.profile.gender;
      }
      if (state.profile.language === lang) state.profileError = "";
    } else if (state.profile.language === lang) {
      state.profileError = "Could not save language: " + errorMessage(result.error);
    }
    renderProfile();
  }

  function buildFeedUrl(lang, gender) {
    return "/feed/" + encodeURIComponent(lang || "ur") + "/" + encodeURIComponent(gender || "male") + ".xml";
  }

  function formatDisplayDate(dateStr) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(dateStr || ""));
    if (!m) return String(dateStr || "");
    const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
    if (Number.isNaN(d.getTime())) return String(dateStr);
    try {
      return d.toLocaleDateString("en-GB", { timeZone: "UTC", year: "numeric", month: "short", day: "numeric" });
    } catch (_) {
      return String(dateStr);
    }
  }

  function resetDailyAudio() {
    const prev = state.dailyAudio || {};
    state.dailyAudio = { objectUrl: null, key: null, controller: null, src: null };
    if (prev.controller) { try { prev.controller.abort(); } catch (_) {} }
    if (prev.objectUrl) { try { URL.revokeObjectURL(prev.objectUrl); } catch (_) {} }
    if (els.dailyAudio) {
      els.dailyAudio.pause();
      els.dailyAudio.removeAttribute("src");
      els.dailyAudio.hidden = true;
      try { els.dailyAudio.load(); } catch (_) {}
    }
    if (els.dailyListen) els.dailyListen.textContent = "▶ Play audiobook";
    if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "";
  }

  function dailyAudioKey(data) {
    if (!data || !data.book) return "";
    return [
      data.lang || state.lang,
      effectiveGenderFor(data, state.profile.gender),
      data.date || "",
      data.book.book_id || "",
      data.page || 1
    ].join("|");
  }

  async function loadDaily() {
    const rid = ++state.dailyRequestId;
    const requestedLang = state.lang;
    resetDailyAudio();
    state.voice = null;
    renderProfileVoice();
    if (els.dailyContent) els.dailyContent.replaceChildren(el("p", { class: "loading", text: "Loading today's reading…" }));
    if (els.dailyListen) els.dailyListen.disabled = true;
    try {
      const data = await api("/api/daily", { lang: requestedLang, gender: state.profile.gender });
      if (rid !== state.dailyRequestId) return;
      state.daily = data || {};
      renderDaily(state.daily, requestedLang);
    } catch (err) {
      if (rid !== state.dailyRequestId) return;
      state.daily = null;
      if (els.dailyDate) els.dailyDate.textContent = "";
      if (els.dailyContent) els.dailyContent.replaceChildren(el("p", { class: "error", text: "Could not load today's reading: " + errorMessage(err) }));
      if (els.dailyFeed) els.dailyFeed.href = buildFeedUrl(requestedLang, state.profile.gender);
      if (els.dailyListen) els.dailyListen.disabled = true;
    }
  }

  function renderDaily(data, requestedLang) {
    const lang = VALID_LANGS.includes(data.lang) ? data.lang : requestedLang;
    const effective = effectiveGenderFor(data, state.profile.gender);
    adoptServerGender(effective);
    setActiveVoice(data, effective, lang);
    const book = data.book || null;
    const page = Number(data.page || 0);
    const pageEnd = Number(data.page_end || page);
    const pagesRead = Number(data.pages_read || (pageEnd && page ? pageEnd - page + 1 : 0));
    const date = data.date || "";
    const feedHref = data.feed_url || buildFeedUrl(lang, effective);
    if (els.dailyFeed) {
      els.dailyFeed.href = feedHref;
      els.dailyFeed.textContent = "RSS · " + GENDER_LABELS[effective];
      els.dailyFeed.title = "RSS feed for " + GENDER_LABELS[effective] + " " + langLabel(lang) + " daily readings";
    }
    if (els.dailyDate) els.dailyDate.textContent = formatDisplayDate(date);
    const content = els.dailyContent;
    if (!content) return;
    content.replaceChildren();
    if (!book) {
      content.appendChild(el("p", { class: "empty-inline", text: "No daily reading is available for " + langLabel(lang) + " yet." }));
      if (els.dailyListen) els.dailyListen.disabled = true;
      return;
    }
    const title = book.title || book.book_id || "Daily reading";
    const bookLang = book.lang || lang;
    const metaItems = [];
    if (book.author) metaItems.push(book.author);
    if (book.fann) metaItems.push(labelFor(FANN_LABELS, book.fann));
    if (book.source) metaItems.push(labelFor(SOURCE_LABELS, book.source));
    if (pagesRead > 0) metaItems.push(pagesRead > 1 ? "Continuous excerpt · " + pagesRead + " pages" : "Excerpt");
    content.appendChild(el("div", { class: "daily-book" }, [
      el("span", { class: "daily-badge", text: "Audiobook excerpt" }),
      el("h3", { class: "daily-book-title", dir: contentDirection(bookLang), lang: bookLang, text: title }),
      metaItems.length ? el("p", { class: "daily-meta", text: metaItems.join(" · ") }) : null
    ]));
    const text = typeof data.text === "string" ? data.text : "";
    if (text.trim()) {
      const paragraphs = text.split(/\n{2,}/).map((p) => p.trim()).filter(Boolean);
      content.appendChild(el("blockquote", {
        class: "daily-text", dir: contentDirection(bookLang), lang: bookLang
      }, paragraphs.map((p) => el("p", { text: p }))));
    } else {
      content.appendChild(el("p", { class: "daily-empty-text", text: "No readable excerpt is available for this book yet. You can still open the reader to browse pages." }));
    }
    if (data.attribution) {
      content.appendChild(el("p", { class: "daily-attribution", text: data.attribution }));
    }
    if (book.book_id && text.trim()) {
      content.appendChild(el("div", { class: "daily-actions" }, [
        el("button", {
          type: "button", class: "secondary-btn", text: "Open in reader",
          onclick: () => openReader(bookLang, book.book_id, null, page || 1)
        })
      ]));
    }
    const canListen = Boolean(data.audio_url) || Boolean(book.book_id && text.trim());
    if (els.dailyListen) {
      els.dailyListen.disabled = !canListen;
      els.dailyListen.textContent = "▶ Play audiobook";
    }
  }

  async function toggleDailyAudio() {
    const data = state.daily;
    if (!data || !data.book || !els.dailyAudio) return;
    const audio = els.dailyAudio;
    const key = dailyAudioKey(data);
    if (state.dailyAudio.key === key && state.dailyAudio.src) {
      if (audio.paused) {
        try { await audio.play(); } catch (err) { if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Could not play audio: " + errorMessage(err); }
      } else {
        audio.pause();
      }
      return;
    }
    resetDailyAudio();
    const controller = new AbortController();
    state.dailyAudio.controller = controller;
    state.dailyAudio.key = key;
    if (els.dailyListen) { els.dailyListen.disabled = true; els.dailyListen.textContent = "Loading…"; }
    if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Preparing audio…";
    let objectUrl = null;
    let applied = false;
    try {
      const lang = data.lang || state.lang;
      const effective = effectiveGenderFor(data, state.profile.gender);
      let src = data.audio_url || "";
      if (!src) {
        objectUrl = await fetchTtsBlob({
          lang, gender: effective, book_id: data.book.book_id, page: data.page || 1,
          pages: Math.min(5, Math.max(2, Number(data.pages_read || 2)))
        }, controller.signal);
        src = objectUrl;
      }
      if (state.dailyAudio.controller !== controller) {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        return;
      }
      const resolved = new URL(src, window.location.origin).href;
      state.dailyAudio.objectUrl = objectUrl;
      state.dailyAudio.src = resolved;
      state.dailyAudio.controller = null;
      applied = true;
      audio.src = resolved;
      audio.hidden = false;
      if (els.dailyListen) { els.dailyListen.disabled = false; els.dailyListen.textContent = "▶ Play audiobook"; }
      if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Loading audiobook…";
      await audio.play();
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (!applied && state.dailyAudio.controller !== controller) {
        if (objectUrl) { try { URL.revokeObjectURL(objectUrl); } catch (_) {} }
        return;
      }
      if (objectUrl) { try { URL.revokeObjectURL(objectUrl); } catch (_) {} }
      if (state.dailyAudio.key !== key) return;
      state.dailyAudio = { objectUrl: null, key: null, controller: null, src: null };
      if (audio.getAttribute("src")) {
        audio.pause();
        audio.removeAttribute("src");
        audio.hidden = true;
        try { audio.load(); } catch (_) {}
      }
      if (els.dailyListen) { els.dailyListen.disabled = false; els.dailyListen.textContent = "▶ Play audiobook"; }
      if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Could not play audiobook: " + errorMessage(err);
    }
  }

  function episodeKey(ep, lang, gender) {
    return [ep.lang || lang || state.lang, ep.gender || gender, ep.date || ""].join("|");
  }

  function episodeAudioSrc(ep, lang, gender) {
    if (ep.audio_url) {
      try { return new URL(ep.audio_url, window.location.origin).href; } catch (_) { return ep.audio_url; }
    }
    const epLang = ep.lang || lang || state.lang;
    const epGender = VALID_GENDERS.includes(ep.gender) ? ep.gender : (gender || state.podcast.gender);
    if (!ep.date) return "";
    return "/audio/daily/" + encodeURIComponent(epLang) + "/" + encodeURIComponent(epGender) + "/" + encodeURIComponent(ep.date) + ".mp3";
  }

  function episodeTitle(ep) {
    if (!ep) return "Daily episode";
    return ep.title || (ep.date ? "Daily Reading — " + formatDisplayDate(ep.date) : "Daily Reading");
  }

  function formatDuration(value) {
    if (value === null || value === undefined || value === "") return "";
    const num = Number(value);
    if (!Number.isFinite(num) || num <= 0) return String(value);
    const total = Math.round(num);
    return Math.floor(total / 60) + ":" + String(total % 60).padStart(2, "0");
  }

  function setPodcastMessage(text) {
    if (els.podcastNow) els.podcastNow.textContent = text;
  }

  function syncPodcastButtons() {
    if (!els.podcastEpisodes) return;
    const audio = els.podcastPlayer;
    const playing = Boolean(audio && !audio.paused && !audio.ended && state.podcast.playingKey);
    const ended = Boolean(audio && audio.ended);
    for (const btn of els.podcastEpisodes.querySelectorAll(".episode-play")) {
      const active = btn.dataset.episodeKey === state.podcast.playingKey;
      let label = "▶ Play";
      if (active && playing) label = "⏸ Pause";
      else if (active && !ended) label = "▶ Resume";
      btn.textContent = label;
      btn.setAttribute("aria-pressed", active && playing ? "true" : "false");
    }
  }

  function resetPodcastPlayer() {
    state.podcast.current = null;
    state.podcast.playingKey = null;
    state.podcastAudio = { key: null, src: null };
    if (els.podcastPlayer) {
      els.podcastPlayer.pause();
      els.podcastPlayer.removeAttribute("src");
      els.podcastPlayer.hidden = true;
      try { els.podcastPlayer.load(); } catch (_) {}
    }
    setPodcastMessage("Select an episode to play.");
    syncPodcastButtons();
  }

  async function loadPodcast() {
    const rid = ++state.podcastRequestId;
    const requestedLang = state.lang;
    const requestedGender = state.profile.gender;
    resetPodcastPlayer();
    if (els.podcastEpisodes) els.podcastEpisodes.replaceChildren(el("p", { class: "loading", text: "Loading podcast episodes…" }));
    if (els.podcastFeed) els.podcastFeed.href = buildFeedUrl(requestedLang, requestedGender);
    try {
      const data = await api("/api/podcast/episodes", { lang: requestedLang, gender: requestedGender });
      if (rid !== state.podcastRequestId) return;
      const isList = Array.isArray(data);
      let rawEpisodes = [];
      if (isList) rawEpisodes = data;
      else if (data && Array.isArray(data.episodes)) rawEpisodes = data.episodes;
      else if (data && Array.isArray(data.items)) rawEpisodes = data.items;
      else if (data && Array.isArray(data.results)) rawEpisodes = data.results;
      const topGender = (!isList && data && VALID_GENDERS.includes(data.gender)) ? data.gender : "";
      const firstEp = rawEpisodes.find((ep) => ep && VALID_GENDERS.includes(ep.gender));
      const effective = topGender || (firstEp ? firstEp.gender : "") || requestedGender;
      adoptServerGender(effective);
      const feedHref = (!isList && data && data.feed_url) ? data.feed_url : buildFeedUrl(requestedLang, effective);
      if (els.podcastFeed) {
        els.podcastFeed.href = feedHref;
        els.podcastFeed.textContent = "RSS · " + GENDER_LABELS[effective] + " · " + langLabel(requestedLang);
        els.podcastFeed.title = "Daily audiobook RSS feed (" + GENDER_LABELS[effective] + " voice)";
      }
      const episodes = rawEpisodes
        .filter((ep) => ep && typeof ep === "object")
        .sort((a, b) => String(b.date || "").localeCompare(String(a.date || "")));
      state.podcast = {
        lang: requestedLang, gender: effective, episodes, current: null, playingKey: null, feed: feedHref
      };
      renderEpisodes();
    } catch (err) {
      if (rid !== state.podcastRequestId) return;
      if (els.podcastEpisodes) els.podcastEpisodes.replaceChildren(el("p", { class: "error", text: "Could not load podcast episodes: " + errorMessage(err) }));
    }
  }

  function renderEpisodes() {
    const container = els.podcastEpisodes;
    if (!container) return;
    container.replaceChildren();
    const episodes = state.podcast.episodes || [];
    if (!episodes.length) {
      container.appendChild(el("p", {
        class: "empty-inline",
        text: "No audiobook episodes yet. Daily episodes are generated automatically — press Play audiobook above in the meantime."
      }));
      return;
    }
    const list = el("ul", { class: "episodes" });
    for (const ep of episodes) {
      const lang = ep.lang || state.podcast.lang;
      const gender = VALID_GENDERS.includes(ep.gender) ? ep.gender : state.podcast.gender;
      const key = episodeKey(ep, lang, gender);
      const date = ep.date || "";
      const title = episodeTitle(ep);
      const metaItems = [];
      if (date) metaItems.push(formatDisplayDate(date));
      const dur = formatDuration(ep.duration);
      if (dur) metaItems.push(dur);
      if (ep.pages_read) metaItems.push("Continuous audiobook excerpt");
      else metaItems.push("Audiobook excerpt");
      const src = episodeAudioSrc(ep, lang, gender);
      const playBtn = el("button", {
        type: "button", class: "episode-play", "data-episode-key": key,
        "aria-pressed": "false", "aria-label": "Play episode " + title, text: "▶ Play"
      });
      playBtn.addEventListener("click", () => togglePodcastEpisode(ep, key, src));
      list.appendChild(el("li", { class: "episode" }, [
        el("div", { class: "episode-main" }, [
          el("strong", { class: "episode-title", dir: contentDirection(lang), lang: lang, text: title }),
          metaItems.length ? el("span", { class: "episode-meta", text: metaItems.join(" · ") }) : null
        ]),
        src ? el("a", {
          class: "episode-link", href: src, target: "_blank", rel: "noopener",
          "aria-label": "Open audio file for " + title, text: "MP3"
        }) : null,
        playBtn
      ]));
    }
    container.appendChild(list);
    syncPodcastButtons();
  }

  async function togglePodcastEpisode(ep, key, src) {
    const audio = els.podcastPlayer;
    if (!audio || !src) return;
    if (state.podcast.playingKey === key && state.podcastAudio.src === src && audio.getAttribute("src")) {
      if (audio.paused) {
        try { await audio.play(); } catch (err) { setPodcastMessage("Could not play episode: " + errorMessage(err)); }
      } else {
        audio.pause();
      }
      return;
    }
    state.podcast.current = ep;
    state.podcast.playingKey = key;
    state.podcastAudio = { key, src };
    audio.src = src;
    audio.hidden = false;
    setPodcastMessage("Loading: " + episodeTitle(ep) + "…");
    syncPodcastButtons();
    try {
      await audio.play();
    } catch (err) {
      if (err && err.name === "AbortError") return;
      state.podcast.playingKey = null;
      state.podcastAudio = { key: null, src: null };
      setPodcastMessage("Could not play episode: " + errorMessage(err));
      syncPodcastButtons();
    }
  }

  function resetReaderAudio() {
    const prev = state.readerAudio || {};
    state.readerAudio = { objectUrl: null, pageKey: null, controller: null, src: null };
    if (prev.controller) { try { prev.controller.abort(); } catch (_) {} }
    if (prev.objectUrl) { try { URL.revokeObjectURL(prev.objectUrl); } catch (_) {} }
    if (els.readerAudio) {
      els.readerAudio.pause();
      els.readerAudio.removeAttribute("src");
      try { els.readerAudio.load(); } catch (_) {}
    }
    if (els.readerAudioWrap) els.readerAudioWrap.hidden = true;
    if (els.readerAudioStatus) els.readerAudioStatus.textContent = "";
    if (els.readerListen) els.readerListen.textContent = "▶ Listen";
  }

  async function toggleReaderAudio() {
    const r = state.reader;
    if (!r || !els.readerAudio || !els.readerListen) return;
    const audio = els.readerAudio;
    const key = [r.lang, r.bookId, r.page].join("|");
    if (state.readerAudio.pageKey === key && state.readerAudio.src) {
      if (audio.paused) {
        try { await audio.play(); } catch (err) { if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Could not play audio: " + errorMessage(err); }
      } else {
        audio.pause();
      }
      return;
    }
    resetReaderAudio();
    const controller = new AbortController();
    state.readerAudio.controller = controller;
    state.readerAudio.pageKey = key;
    els.readerListen.disabled = true;
    els.readerListen.textContent = "Loading…";
    if (els.readerAudioWrap) els.readerAudioWrap.hidden = false;
    if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Generating audiobook excerpt from page " + r.page + "…";
    let objectUrl = null;
    let applied = false;
    try {
      objectUrl = await fetchTtsBlob({
        lang: r.lang, gender: state.profile.gender, book_id: r.bookId, page: r.page, pages: 3
      }, controller.signal);
      const current = state.reader;
      if (state.readerAudio.controller !== controller || !current ||
          current.lang !== r.lang || current.bookId !== r.bookId || current.page !== r.page) {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        return;
      }
      state.readerAudio.objectUrl = objectUrl;
      state.readerAudio.src = objectUrl;
      state.readerAudio.controller = null;
      applied = true;
      audio.src = objectUrl;
      els.readerListen.disabled = false;
      els.readerListen.textContent = "▶ Listen";
      if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Loading audiobook excerpt…";
      await audio.play();
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (!applied && state.readerAudio.controller !== controller) {
        if (objectUrl) { try { URL.revokeObjectURL(objectUrl); } catch (_) {} }
        return;
      }
      if (objectUrl) { try { URL.revokeObjectURL(objectUrl); } catch (_) {} }
      if (state.readerAudio.pageKey !== key) return;
      state.readerAudio = { objectUrl: null, pageKey: null, controller: null, src: null };
      if (audio.getAttribute("src")) {
        audio.pause();
        audio.removeAttribute("src");
        try { audio.load(); } catch (_) {}
      }
      els.readerListen.disabled = false;
      els.readerListen.textContent = "▶ Listen";
      if (els.readerAudioWrap) els.readerAudioWrap.hidden = false;
      if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Could not generate audio: " + errorMessage(err);
    }
  }

  function registerServiceWorker() {
    if (!("serviceWorker" in navigator)) return;
    const start = () => {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    };
    if (document.readyState === "complete") start();
    else window.addEventListener("load", start);
  }

  function setupInstallPrompt() {
    window.addEventListener("beforeinstallprompt", (ev) => {
      ev.preventDefault();
      state.installPrompt = ev;
      if (els.installBtn) els.installBtn.hidden = false;
    });
    window.addEventListener("appinstalled", () => {
      state.installPrompt = null;
      if (els.installBtn) els.installBtn.hidden = true;
    });
    if (els.installBtn) {
      els.installBtn.addEventListener("click", async () => {
        const promptEvent = state.installPrompt;
        if (!promptEvent) {
          els.installBtn.hidden = true;
          return;
        }
        state.installPrompt = null;
        els.installBtn.hidden = true;
        promptEvent.prompt();
        try { await promptEvent.userChoice; } catch (_) {}
      });
    }
  }

  const labelFor = (map, key) => map[key] || key || "—";

  function isRtlLang(lang) {
    return lang === "ur" || lang === "ar";
  }

  function contentDirection(lang) {
    return isRtlLang(lang) ? "rtl" : "ltr";
  }

  function setDirection(lang) {
    // Keep the application chrome LTR; only book/reading content is RTL.
    document.documentElement.dir = "ltr";
    document.documentElement.dataset.catalogLang = lang || "ur";
    document.body.dataset.lang = lang || "ur";
  }

  function renderTabs() {
    els.tabs.replaceChildren();
    const stats = state.stats;
    if (!stats) return;
    for (const code of stats.language_order) {
      const info = stats.languages[code];
      if (!info) continue;
      const btn = el("button", {
        type: "button", role: "tab", "aria-selected": code === state.lang ? "true" : "false",
        "aria-label": (info.label || code) + ", " + Number(info.count || 0).toLocaleString() + " books",
        onclick: () => switchLanguage(code)
      }, [
        el("span", { class: "lang-label", lang: code, dir: contentDirection(code), text: info.label || code }),
        el("span", { class: "count", text: Number(info.count || 0).toLocaleString() })
      ]);
      els.tabs.appendChild(btn);
    }
    if (stats.attribution) els.attribution.textContent = stats.attribution + ". Online reading and listening use our own archived copies.";
    if (stats.updated) els.updated.textContent = "Catalog updated: " + stats.updated;
  }

  function fillSelect(select, items, labelMap, noneLabel) {
    select.replaceChildren(el("option", { value: "", text: noneLabel }));
    for (const item of items) {
      const key = item.key;
      const label = (typeof labelMap === "function" ? labelMap(key) : (labelMap[key] || key || "Other")) +
        " (" + Number(item.count || 0).toLocaleString() + ")";
      select.appendChild(el("option", { value: key, text: label }));
    }
  }

  async function loadFilters() {
    const data = await api("/api/filters", { lang: state.lang });
    fillSelect(els.fann, data.fann, FANN_LABELS, "All subjects");
    fillSelect(els.maslak, data.maslak, MASLAK_LABELS, "All schools");
    fillSelect(els.century, data.century, (k) => "Century " + k + " AH", "All centuries");
    if (data.century_unknown) {
      els.century.appendChild(el("option", { value: "none", text: "Unknown century (" + data.century_unknown.toLocaleString() + ")" }));
    }
    fillSelect(els.source, data.source, SOURCE_LABELS, "All sources");
    fillSelect(els.section, data.sections, SECTION_LABELS, "All sections");
  }

  async function loadBooks() {
    const rid = ++state.requestId;
    if (state.searchMode === "text") {
      return loadTextSearch(rid);
    }
    if (state.readableOnly) {
      return loadLibraryBooks(rid);
    }
    state.loading = true;
    els.summary.textContent = "Loading…";
    try {
      const data = await api("/api/books", {
        lang: state.lang, q: state.q, sort: state.sort,
        fann: state.filters.fann, maslak: state.filters.maslak, century: state.filters.century,
        source: state.filters.source, section: state.filters.section,
        limit: state.limit, offset: state.offset
      });
      if (rid !== state.requestId) return;
      state.total = data.total;
      renderResults(data.books);
      renderSummary();
      renderPagination();
    } catch (err) {
      if (rid !== state.requestId) return;
      els.summary.textContent = "";
      els.results.replaceChildren(el("p", { class: "empty error", text: "Could not load catalog: " + err.message }));
      els.pagination.replaceChildren();
    } finally {
      if (rid === state.requestId) state.loading = false;
    }
  }

  function snippetNode(text) {
    const frag = document.createDocumentFragment();
    const parts = String(text || "").split(/(⟦|⟧)/);
    let marked = false;
    for (const part of parts) {
      if (part === "⟦") { marked = true; continue; }
      if (part === "⟧") { marked = false; continue; }
      if (!part) continue;
      if (marked) {
        const m = el("mark");
        m.textContent = part;
        frag.appendChild(m);
      } else {
        frag.appendChild(document.createTextNode(part));
      }
    }
    return frag;
  }

  function libraryCard(item) {
    const badges = [
      el("span", { class: "badge read", text: "Read online" }),
      item.fann ? el("span", { class: "badge", text: labelFor(FANN_LABELS, item.fann) }) : null,
      item.maslak ? el("span", { class: "badge neutral", text: labelFor(MASLAK_LABELS, item.maslak) }) : null,
      item.source ? el("span", { class: "badge neutral", text: labelFor(SOURCE_LABELS, item.source) }) : null
    ];
    return el("article", {
      class: "card", tabindex: "0", role: "button",
      onclick: () => openReader(item.lang, item.book_id),
      onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openReader(item.lang, item.book_id); } }
    }, [
      el("h2", { text: item.title || item.book_id, dir: contentDirection(item.lang || state.lang), lang: item.lang || state.lang }),
      item.author ? el("div", { class: "author", text: item.author, dir: contentDirection(item.lang || state.lang), lang: item.lang || state.lang }) : null,
      el("div", { class: "meta" }, badges),
      el("div", { class: "stats" }, [
        el("span", { text: Number(item.page_count || 0).toLocaleString() + " pages · " + Number(item.text_chars || 0).toLocaleString() + " chars" }),
        item.century ? el("span", { text: item.century + " AH" }) : null
      ])
    ]);
  }

  function toFiniteNumber(value) {
    if (value === null || value === undefined || value === "") return null;
    const num = Number(value);
    return Number.isFinite(num) ? num : null;
  }

  function firstFiniteNumber(values) {
    for (const value of values) {
      const num = toFiniteNumber(value);
      if (num !== null) return num;
    }
    return null;
  }

  function resetLibraryState() {
    const prevToken = state.library && state.library.token ? state.library.token : 0;
    state.library = {
      offset: 0, loaded: 0, total: null, perLanguageTotal: null, targetTotal: null,
      hasMore: false, loading: false, ids: new Set(), token: prevToken + 1
    };
    return state.library;
  }

  function renderLibrarySummary() {
    const lib = state.library;
    const loaded = Number(lib.loaded || 0);
    const target = lib.targetTotal;
    let mainText;
    if (target !== null && target !== undefined) {
      const suffix = lib.perLanguageTotal !== null ? " readable book(s) in this language" : " total";
      mainText = loaded.toLocaleString() + " / " + Number(target).toLocaleString() + suffix;
    } else {
      mainText = loaded.toLocaleString() + " readable book(s) loaded";
    }
    if (lib.perLanguageTotal !== null && lib.total !== null && lib.total !== lib.perLanguageTotal) {
      mainText += " · " + Number(lib.total).toLocaleString() + " ingested across all languages";
    }
    els.summary.replaceChildren(el("span", { text: mainText }));
  }

  function renderLibraryPagination(loadingMore, errorText) {
    els.pagination.replaceChildren();
    const lib = state.library;
    if (!lib) return;
    if (errorText) {
      const retry = el("button", { type: "button", text: "Retry", onclick: () => loadMoreLibraryBooks() });
      els.pagination.append(el("span", { class: "error", text: errorText }), retry);
      return;
    }
    if (!lib.loaded && !lib.hasMore) return;
    if (lib.hasMore) {
      const btn = el("button", {
        type: "button", class: "load-more", disabled: loadingMore || null,
        text: loadingMore ? "Loading…" : "Load more"
      });
      btn.addEventListener("click", () => loadMoreLibraryBooks());
      els.pagination.append(
        el("span", { class: "page-info", text: lib.loaded.toLocaleString() + " loaded" }),
        btn
      );
    } else if (lib.loaded > 0) {
      els.pagination.append(el("span", { class: "page-info", text: "All " + lib.loaded.toLocaleString() + " readable book(s) loaded" }));
    }
  }

  async function fetchLibraryPage(rid, append, token) {
    const offset = append ? state.library.offset : 0;
    try {
      const data = await api("/api/library", { lang: state.lang, limit: LIBRARY_PAGE_SIZE, offset });
      if (rid !== state.requestId || token !== state.library.token) return;
      const lib = state.library;
      const incoming = Array.isArray(data.books) ? data.books : [];
      const perLang = firstFiniteNumber([
        data.total_in_language, data.total_for_language, data.language_total, data.lang_total
      ]);
      const overall = toFiniteNumber(data.total);
      const target = perLang !== null ? perLang : overall;
      const newBooks = [];
      for (const book of incoming) {
        if (!book || typeof book !== "object") continue;
        const key = String(book.lang || state.lang) + "|" + String(book.book_id || book.id || "") + "|" + String(book.title || "");
        if (lib.ids.has(key)) continue;
        lib.ids.add(key);
        newBooks.push(book);
      }
      if (!append) {
        els.results.replaceChildren();
        if (!incoming.length) {
          els.results.appendChild(el("p", { class: "empty", text: "No readable books ingested for this language yet." }));
        }
      }
      if (newBooks.length) {
        const frag = document.createDocumentFragment();
        for (const book of newBooks) frag.appendChild(libraryCard(book));
        els.results.appendChild(frag);
      }
      lib.loaded = lib.ids.size;
      lib.offset = offset + incoming.length;
      lib.total = overall;
      lib.perLanguageTotal = perLang;
      lib.targetTotal = target;
      let hasMore = incoming.length >= LIBRARY_PAGE_SIZE && newBooks.length > 0;
      if (hasMore && perLang !== null) hasMore = lib.offset < perLang;
      lib.hasMore = hasMore;
      lib.loading = false;
      renderLibrarySummary();
      renderLibraryPagination(false);
    } catch (err) {
      if (rid !== state.requestId || token !== state.library.token) return;
      state.library.loading = false;
      if (append) {
        renderLibraryPagination(false, "Could not load more books: " + errorMessage(err));
      } else {
        els.summary.textContent = "";
        els.pagination.replaceChildren();
        els.results.replaceChildren(el("p", { class: "empty error", text: "Could not load readable library: " + errorMessage(err) }));
      }
    }
  }

  async function loadLibraryBooks(rid) {
    resetLibraryState();
    const token = state.library.token;
    state.library.loading = true;
    els.summary.textContent = "Loading readable library…";
    els.pagination.replaceChildren();
    els.results.replaceChildren(el("p", { class: "empty", text: "Loading readable books…" }));
    await fetchLibraryPage(rid, false, token);
  }

  async function loadMoreLibraryBooks() {
    if (!state.readableOnly) return;
    const lib = state.library;
    if (!lib || lib.loading || !lib.hasMore) return;
    lib.token += 1;
    const token = lib.token;
    lib.loading = true;
    renderLibraryPagination(true);
    await fetchLibraryPage(state.requestId, true, token);
  }

  async function loadTextSearch(rid) {
    els.pagination.replaceChildren();
    if (!state.q) {
      els.summary.replaceChildren(el("span", { text: "Type a word or phrase to search inside all ingested books." }));
      els.results.replaceChildren(el("p", { class: "empty", text: "Full-text search looks inside extracted book contents." }));
      return;
    }
    els.summary.textContent = "Searching inside books…";
    try {
      const data = await api("/api/library/search", { q: state.q, lang: state.lang, limit: 40 });
      if (rid !== state.requestId) return;
      const results = data.results || [];
      els.summary.replaceChildren(el("span", { text: results.length.toLocaleString() + " book(s) match “" + state.q + "” in " + ((state.stats && state.stats.languages[state.lang] && state.stats.languages[state.lang].label) || state.lang) }));
      els.results.replaceChildren();
      if (!results.length) {
        els.results.appendChild(el("p", { class: "empty", text: "No books in the readable library match this search." }));
        return;
      }
      const frag = document.createDocumentFragment();
      for (const r of results) {
        const card = el("article", {
          class: "card", tabindex: "0", role: "button",
          onclick: () => openReader(r.lang, r.book_id, state.q),
          onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openReader(r.lang, r.book_id, state.q); } }
        }, [
          el("h2", { text: r.title || r.book_id, dir: contentDirection(r.lang || state.lang), lang: r.lang || state.lang }),
          r.author ? el("div", { class: "author", text: r.author, dir: contentDirection(r.lang || state.lang), lang: r.lang || state.lang }) : null,
          el("div", { class: "meta" }, [
            el("span", { class: "badge read", text: "Read online" }),
            r.fann ? el("span", { class: "badge", text: labelFor(FANN_LABELS, r.fann) }) : null
          ]),
          el("p", { class: "snippet", dir: contentDirection(r.lang || state.lang), lang: r.lang || state.lang }, [snippetNode(r.snippet)])
        ]);
        frag.appendChild(card);
      }
      els.results.replaceChildren(frag);
    } catch (err) {
      if (rid !== state.requestId) return;
      els.results.replaceChildren(el("p", { class: "empty error", text: "Search failed: " + err.message }));
    }
  }

  function renderSummary() {
    const a = state.total ? state.offset + 1 : 0;
    const b = Math.min(state.offset + state.limit, state.total);
    const info = state.stats && state.stats.languages[state.lang];
    els.summary.replaceChildren(
      el("span", { text: state.total.toLocaleString() + " matching records" + (state.total ? " (" + a.toLocaleString() + "–" + b.toLocaleString() + ")" : "") }),
      el("span", { text: info ? ((info.label || state.lang) + " · " + Number(info.count || 0).toLocaleString() + " records") : "" })
    );
  }

  function bookCard(book) {
    const badges = [];
    if (book.fann) badges.push(el("span", { class: "badge", text: labelFor(FANN_LABELS, book.fann) }));
    if (book.maslak) badges.push(el("span", { class: "badge neutral", text: labelFor(MASLAK_LABELS, book.maslak) }));
    if (book.century) badges.push(el("span", { class: "badge neutral", text: book.century + " AH" }));
    if (book.source) badges.push(el("span", { class: "badge neutral", text: labelFor(SOURCE_LABELS, book.source) }));
    if (book.readable) badges.push(el("span", { class: "badge read", text: "Read online" }));
    return el("article", {
      class: "card", tabindex: "0", role: "button",
      onclick: () => openBook(book),
      onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openBook(book); } }
    }, [
      el("h2", { text: book.title || book.alt_title || book.book_id, dir: contentDirection(book.lang || state.lang), lang: book.lang || state.lang }),
      book.author ? el("div", { class: "author", text: book.author, dir: contentDirection(book.lang || state.lang), lang: book.lang || state.lang }) : null,
      el("div", { class: "meta" }, badges),
      el("div", { class: "stats" }, [
        el("span", { text: Number(book.downloads || 0).toLocaleString() + " views/downloads" }),
        book.year ? el("span", { text: book.year }) : null
      ])
    ]);
  }

  function renderResults(books) {
    els.results.replaceChildren();
    if (!books || !books.length) {
      els.results.appendChild(el("p", { class: "empty", text: "No books match these filters." }));
      return;
    }
    const frag = document.createDocumentFragment();
    for (const book of books) frag.appendChild(bookCard(book));
    els.results.appendChild(frag);
  }

  function renderPagination() {
    els.pagination.replaceChildren();
    const pages = Math.max(1, Math.ceil(state.total / state.limit));
    const page = Math.floor(state.offset / state.limit) + 1;
    const prev = el("button", { type: "button", disabled: page <= 1 || state.loading, text: "← Previous" });
    prev.addEventListener("click", () => { state.offset = Math.max(0, state.offset - state.limit); loadBooks(); window.scrollTo({ top: 0, behavior: "smooth" }); });
    const next = el("button", { type: "button", disabled: page >= pages || state.loading, text: "Next →" });
    next.addEventListener("click", () => { state.offset += state.limit; loadBooks(); window.scrollTo({ top: 0, behavior: "smooth" }); });
    els.pagination.append(
      prev,
      el("span", { class: "page-info", text: "Page " + page.toLocaleString() + " of " + pages.toLocaleString() }),
      next
    );
  }

  async function openBook(book) {
    els.modalBackdrop.hidden = false;
    els.modalBody.replaceChildren(el("p", { text: "Loading…" }));
    try {
      const detail = await api("/api/book", { lang: book.lang, id: book.book_id });
      renderModal(detail, { lang: book.lang });
    } catch (err) {
      els.modalBody.replaceChildren(el("p", { class: "error", text: "Could not open book: " + err.message }));
    }
  }

  async function openAuthor(name) {
    els.modalBackdrop.hidden = false;
    els.modalBody.replaceChildren(el("p", { text: "Loading…" }));
    try {
      const data = await api("/api/author", { lang: state.lang, name, limit: 50 });
      renderAuthorModal(data);
    } catch (err) {
      els.modalBody.replaceChildren(el("p", { class: "error", text: "Could not open author: " + err.message }));
    }
  }

  function renderAuthorModal(author) {
    const rows = [
      ["Author", author.author],
      ["School of thought", author.maslak ? labelFor(MASLAK_LABELS, author.maslak) : "Not identified"],
      ["Died (AH)", author.death_hijri ? String(author.death_hijri) : ""],
      ["Records in this language", Number(author.total || 0).toLocaleString()]
    ].filter(([, v]) => v !== undefined && v !== null && v !== "");
    const nodes = [
      el("h2", { id: "modalTitle", text: author.author, dir: contentDirection(state.lang), lang: state.lang }),
      el("dl", null, rows.flatMap(([dt, dd]) => [el("dt", { text: dt }), el("dd", { text: String(dd), dir: "auto" })])),
    ];
    if (author.works && author.works.length) {
      nodes.push(el("div", { class: "copies" }, [
        el("strong", { text: "Known works" }),
        el("ul", null, author.works.map((w) => el("li", { text: w, dir: "auto" })))
      ]));
    }
    if (author.books && author.books.length) {
      nodes.push(el("div", { class: "copies" }, [
        el("strong", { text: author.books.length + " book(s) in this language" }),
        el("ul", null, author.books.map((book) => el("li", null, [
          el("a", {
            href: "#", text: book.title || book.book_id, dir: "auto",
            onclick: (ev) => { ev.preventDefault(); openBook(book); }
          }),
          book.year ? " — " + book.year : ""
        ])))
      ]));
    }
    els.modalBody.replaceChildren(...nodes.filter(Boolean));
  }

  function renderModal(book, options) {
    const opts = options || {};
    const lang = book.lang || opts.lang || state.lang;
    const canRead = Boolean(book.readable || book.library_only);
    const rows = [
      ["Record ID", book.book_id],
      ["Author", book.author],
      ["Subject", book.fann ? labelFor(FANN_LABELS, book.fann) : ""],
      ["School of thought", book.maslak ? labelFor(MASLAK_LABELS, book.maslak) : (book.library_only ? "" : "Not identified")],
      ["Century (AH)", book.century ? String(book.century) : ""],
      ["Year", book.year],
      ["Downloads / views", (book.downloads !== undefined && book.downloads !== null) ? Number(book.downloads || 0).toLocaleString() : ""],
      ["Source", book.source ? labelFor(SOURCE_LABELS, book.source) : ""],
      ["Source label", book.source_label],
      ["Original/uploaded title", book.alt_title]
    ].filter(([, v]) => v !== undefined && v !== null && v !== "");

    const badges = [];
    if (canRead) badges.push(el("span", { class: "badge read", text: "Archived copy" }));
    if (book.fann) badges.push(el("span", { class: "badge", text: labelFor(FANN_LABELS, book.fann) }));
    if (book.maslak) badges.push(el("span", { class: "badge neutral", text: labelFor(MASLAK_LABELS, book.maslak) }));

    const nodes = [
      el("h2", { id: "modalTitle", text: book.title || book.alt_title || book.book_id, dir: contentDirection(lang), lang: lang }),
      book.author ? el("p", { class: "sub", dir: contentDirection(lang), lang: lang }, [
        book.library_only
          ? el("span", { class: "author-plain", text: book.author })
          : el("button", { type: "button", class: "author-link", text: book.author, onclick: () => openAuthor(book.author) })
      ]) : null,
      badges.length ? el("div", { class: "modal-badges" }, badges) : null,
      book.cover ? el("img", { class: "cover", src: book.cover, alt: "Cover of " + (book.title || book.book_id), loading: "lazy" }) : null,
      el("dl", null, rows.flatMap(([dt, dd]) => [el("dt", { text: dt }), el("dd", { text: String(dd), dir: "auto" })])),
    ];
    if (canRead) {
      const encLang = encodeURIComponent(lang);
      const encId = encodeURIComponent(book.book_id);
      nodes.push(el("div", { class: "actions" }, [
        el("a", {
          class: "primary", href: "#", text: "Read online — our archived copy",
          onclick: (ev) => { ev.preventDefault(); openReader(lang, book.book_id); }
        }),
        el("a", { class: "secondary-btn", href: "/api/download?lang=" + encLang + "&id=" + encId + "&format=pdf", text: "Download PDF" }),
        el("a", { class: "secondary-btn", href: "/api/download?lang=" + encLang + "&id=" + encId + "&format=epub", text: "Download EPUB" })
      ]));
    } else {
      nodes.push(el("p", { class: "archive-note", text: "Not in our archive yet" }));
    }
    const originalLinks = [];
    if (book.url) originalLinks.push(el("a", { href: book.url, target: "_blank", rel: "noopener noreferrer", text: "Open original source" }));
    if (book.pdf) originalLinks.push(el("a", { href: book.pdf, target: "_blank", rel: "noopener noreferrer", text: "Original PDF" }));
    if (book.reader) originalLinks.push(el("a", { href: book.reader, target: "_blank", rel: "noopener noreferrer", text: "Original reader" }));
    if (originalLinks.length) {
      nodes.push(el("div", { class: "source-links" }, [
        el("h3", { text: "Original source links" }),
        el("div", { class: "source-link-list" }, originalLinks)
      ]));
    }
    if (book.copies && book.copies.length) {
      nodes.push(el("div", { class: "copies" }, [
        el("strong", { text: book.copies.length + " other copy/copies of this work" }),
        el("ul", null, book.copies.map((copy) => el("li", null, [
          el("a", { href: "#", text: copy.title || copy.book_id, dir: "auto", onclick: (ev) => { ev.preventDefault(); openBook(copy); } }),
          " — " + labelFor(SOURCE_LABELS, copy.source) + (copy.downloads ? " · " + Number(copy.downloads).toLocaleString() + " views" : "")
        ])))
      ]));
    }
    els.modalBody.replaceChildren(...nodes.filter(Boolean));
  }

  function closeModal() {
    els.modalBackdrop.hidden = true;
    els.modalBody.replaceChildren();
  }

  function applyReaderFont() {
    const size = Math.max(0.85, Math.min(2.0, state.readerFont));
    state.readerFont = Math.round(size * 100) / 100;
    els.readerContent.style.setProperty("--reader-font-size", state.readerFont + "rem");
    els.readerContent.style.fontSize = state.readerFont + "rem";
    localStorage.setItem("maktaba:font", String(state.readerFont));
  }

  function openReader(lang, bookId, initialQ, initialPage) {
    closeModal();
    state.reader = { lang, bookId, page: 1, pageCount: 1, q: initialQ || "", hasText: false, loadingNext: false, loadedPages: new Set() };
    resetReaderAudio();
    if (els.readerListen) { els.readerListen.disabled = true; els.readerListen.title = ""; }
    els.readerBackdrop.hidden = false;
    els.readerSearchResults.hidden = true;
    els.readerSearchResults.replaceChildren();
    els.readerSearchInput.value = initialQ || "";
    els.readerContent.textContent = "Loading…";
    if (els.readerCopyNote) els.readerCopyNote.textContent = "Reading archived copy";
    setDirection(lang);
    applyReaderFont();
    loadReaderPage(initialPage || 1).then(() => {
      if (initialQ) readerSearch(initialQ);
    }).catch((err) => {
      els.readerContent.textContent = "Could not open book: " + err.message;
    });
  }

  async function loadReaderPage(page, options = {}) {
    if (!state.reader) return;
    const r = state.reader;
    const append = Boolean(options.append);
    if (!append) {
      resetReaderAudio();
      if (els.readerListen) { els.readerListen.disabled = true; els.readerListen.title = ""; }
    }
    const data = await api("/api/reader", { lang: r.lang, id: r.bookId, page });
    r.page = data.page;
    r.pageCount = data.page_count;
    r.meta = data.book;
    if (!r.loadedPages) r.loadedPages = new Set();
    r.loadedPages.add(data.page);
    els.readerTitle.textContent = data.book.title || data.book.book_id;
    els.readerTitle.dir = contentDirection(r.lang);
    els.readerTitle.lang = r.lang;
    els.readerAuthor.textContent = data.book.author || "";
    els.readerAuthor.dir = contentDirection(r.lang);
    els.readerAuthor.lang = r.lang;
    els.readerContent.dir = contentDirection(r.lang);
    els.readerContent.lang = r.lang;
    if (!append) els.readerContent.replaceChildren();
    else els.readerContent.appendChild(el("div", { class: "reader-page-break", text: "Page " + data.page.toLocaleString() }));
    if (data.image_available) {
      const img = el("img", {
        class: "reader-page-image",
        src: "/api/page-image?lang=" + encodeURIComponent(r.lang)
          + "&id=" + encodeURIComponent(r.bookId) + "&page=" + encodeURIComponent(data.page),
        alt: "Scanned page " + data.page,
        loading: "lazy"
      });
      els.readerContent.appendChild(img);
    }
    const pageText = typeof data.text === "string" ? data.text : "";
    const pageTextOk = data.text_ok !== undefined ? Boolean(data.text_ok) : Boolean(pageText.trim());
    if (pageTextOk) {
      els.readerContent.appendChild(el("div", { class: "reader-page-text", text: pageText }));
    } else if (!data.image_available) {
      els.readerContent.appendChild(el("div", { class: "reader-quality-warning" }, [
        el("strong", { text: "This page's text layer is hard to read" }),
        el("span", {
          text: data.text_quality && data.text_quality !== "ok"
            ? "The extracted text looks garbled (typically a legacy font or scan). Try the next page — or open the original PDF if needed."
            : "No readable text was extracted for this page. Try the next page or open the original PDF if needed."
        })
      ]));
    }
    if (els.readerPageInput) {
      els.readerPageInput.value = String(data.page);
      els.readerPageInput.max = String(data.page_count);
    }
    if (els.readerPageTotal) els.readerPageTotal.textContent = "/ " + data.page_count.toLocaleString();
    els.readerPageBottom.textContent = "Page " + data.page.toLocaleString() + " / " + data.page_count.toLocaleString();
    els.readerPrev.disabled = !data.has_prev;
    els.readerNext.disabled = !data.has_next;
    if (pageTextOk) r.hasText = true;
    if (els.readerCopyNote) els.readerCopyNote.textContent = "Reading archived copy";
    els.readerSource.textContent = data.book.source
      ? "Reading archived copy · Original source: " + labelFor(SOURCE_LABELS, data.book.source)
      : "Reading archived copy";
    if (els.readerListen) {
      els.readerListen.disabled = !r.hasText;
      els.readerListen.title = r.hasText ? "Listen to a continuous audiobook excerpt starting at this page" : "No readable text on this page";
    }
    localStorage.setItem(`maktaba:progress:${r.lang}:${r.bookId}`, String(data.page));
    if (!append) {
      els.readerContent.scrollTop = 0;
      els.readerBackdrop.scrollTop = 0;
    }
    // Continuous scroll: fill the viewport when a page is shorter than the
    // reader, and let the scroll handler append further pages lazily.
    if (data.has_next && els.readerContent.scrollHeight <= els.readerContent.clientHeight + 80) {
      setTimeout(() => { loadMoreReader(); }, 80);
    }
  }

  function goToReaderPage() {
    const r = state.reader;
    if (!r || !els.readerPageInput) return;
    let page = parseInt(els.readerPageInput.value, 10);
    if (!Number.isFinite(page)) {
      els.readerPageInput.value = String(r.page);
      return;
    }
    page = Math.max(1, Math.min(r.pageCount, page));
    if (page !== r.page) {
      r.page = page;
      els.readerPageInput.value = String(page);
      loadReaderPage(page);
    }
  }

  async function loadMoreReader() {
    const r = state.reader;
    if (!r || r.loadingNext || r.page >= r.pageCount) return;
    r.loadingNext = true;
    try {
      await loadReaderPage(r.page + 1, { append: true });
    } catch (err) {
      // Keep the current page usable; show the failure subtly.
      els.readerPageBottom.textContent = "Could not load next page: " + err.message;
    } finally {
      r.loadingNext = false;
    }
  }

  async function readerSearch(q) {
    if (!state.reader) return;
    const query = (q || "").trim();
    if (!query) {
      els.readerSearchResults.hidden = true;
      els.readerSearchResults.replaceChildren();
      return;
    }
    els.readerSearchResults.hidden = false;
    els.readerSearchResults.replaceChildren(el("p", { class: "reader-page-info", text: "Searching…" }));
    try {
      const data = await api("/api/reader/search", { lang: state.reader.lang, id: state.reader.bookId, q: query, limit: 60 });
      els.readerSearchResults.replaceChildren();
      if (!data.matches || !data.matches.length) {
        els.readerSearchResults.appendChild(el("p", { class: "reader-page-info", text: "No matches for “" + query + "”" }));
        return;
      }
      els.readerSearchResults.appendChild(el("h3", { text: data.matches.length + " match(es) — click to jump to that page" }));
      for (const match of data.matches) {
        const btn = el("button", { type: "button", dir: "auto" }, [
          el("strong", { text: "Page " + match.page + "  " }),
          document.createTextNode(match.snippet || "")
        ]);
        btn.addEventListener("click", () => loadReaderPage(match.page));
        els.readerSearchResults.appendChild(btn);
      }
    } catch (err) {
      els.readerSearchResults.replaceChildren(el("p", { class: "error", text: "Search failed: " + err.message }));
    }
  }

  function closeReader() {
    resetReaderAudio();
    els.readerBackdrop.hidden = true;
    els.readerSearchResults.hidden = true;
    els.readerSearchResults.replaceChildren();
    state.reader = null;
    setDirection(state.lang);
  }

  async function switchLanguage(lang) {
    if (lang === state.lang) return;
    state.lang = lang;
    state.profile.language = lang;
    state.voice = null;
    state.filters = {};
    state.q = "";
    state.offset = 0;
    resetLibraryState();
    state.sort = "relevance";
    els.search.value = "";
    els.sort.value = "relevance";
    setDirection(lang);
    renderTabs();
    renderProfile();
    persistProfileLanguage(lang);
    loadDaily();
    loadPodcast();
    await loadFilters();
    await loadBooks();
  }

  function resetPagingAndLoad() {
    state.offset = 0;
    resetLibraryState();
    loadBooks();
  }

  function debounce(fn, ms) {
    let timer = null;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
  }

  function wireEvents() {
    setupInstallPrompt();
    if (els.chatOpenBtn) els.chatOpenBtn.addEventListener("click", openChat);
    if (els.chatClose) els.chatClose.addEventListener("click", closeChat);
    if (els.chatBackdrop) els.chatBackdrop.addEventListener("click", (ev) => {
      if (ev.target === els.chatBackdrop) closeChat();
    });
    if (els.chatForm) els.chatForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      sendChatMessage(els.chatInput.value);
    });
    els.search.addEventListener("input", debounce(() => {
      state.q = els.search.value.trim();
      resetPagingAndLoad();
    }, 250));
    els.searchMode.addEventListener("change", () => {
      state.searchMode = els.searchMode.value;
      els.search.placeholder = state.searchMode === "text" ? "Search inside book contents…" : "Search title, author, or key…";
      els.sort.disabled = state.searchMode === "text";
      state.offset = 0;
      resetLibraryState();
      loadBooks();
    });
    els.readableOnly.addEventListener("change", () => {
      state.readableOnly = els.readableOnly.checked;
      state.offset = 0;
      resetLibraryState();
      loadBooks();
    });
    els.readerPrev.addEventListener("click", () => { if (state.reader && state.reader.page > 1) loadReaderPage(state.reader.page - 1); });
    els.readerNext.addEventListener("click", () => { if (state.reader && state.reader.page < state.reader.pageCount) loadReaderPage(state.reader.page + 1); });
    if (els.readerPageInput) {
      els.readerPageInput.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          goToReaderPage();
          els.readerPageInput.blur();
        }
      });
      els.readerPageInput.addEventListener("change", () => {
        if (state.reader && String(els.readerPageInput.value) !== String(state.reader.page)) goToReaderPage();
      });
    }
    els.readerContent.addEventListener("scroll", () => {
      const r = state.reader;
      if (!r || r.loadingNext || r.page >= r.pageCount) return;
      if (els.readerContent.scrollTop + els.readerContent.clientHeight >= els.readerContent.scrollHeight - 420) {
        loadMoreReader();
      }
    });
    els.readerClose.addEventListener("click", closeReader);
    els.readerBack.addEventListener("click", closeReader);
    els.readerFontDown.addEventListener("click", () => { state.readerFont -= 0.1; applyReaderFont(); });
    els.readerFontUp.addEventListener("click", () => { state.readerFont += 0.1; applyReaderFont(); });
    els.readerSearchForm.addEventListener("submit", (ev) => {
      ev.preventDefault();
      readerSearch(els.readerSearchInput.value);
    });
    els.sort.addEventListener("change", () => { state.sort = els.sort.value; resetPagingAndLoad(); });
    for (const [select, key] of [[els.fann, "fann"], [els.maslak, "maslak"], [els.century, "century"], [els.source, "source"], [els.section, "section"]]) {
      select.addEventListener("change", () => { state.filters[key] = select.value; resetPagingAndLoad(); });
    }
    els.clear.addEventListener("click", () => {
      state.filters = {};
      state.q = "";
      state.readableOnly = false;
      els.readableOnly.checked = false;
      els.search.value = "";
      for (const select of [els.fann, els.maslak, els.century, els.source, els.section]) select.value = "";
      resetPagingAndLoad();
    });
    els.modalClose.addEventListener("click", closeModal);
    els.modalBackdrop.addEventListener("click", (ev) => { if (ev.target === els.modalBackdrop) closeModal(); });
    if (els.genderMale) els.genderMale.addEventListener("click", () => chooseGender("male"));
    if (els.genderFemale) els.genderFemale.addEventListener("click", () => chooseGender("female"));
    if (els.dailyListen) els.dailyListen.addEventListener("click", toggleDailyAudio);
    if (els.dailyAudio) {
      els.dailyAudio.addEventListener("play", () => {
        if (!state.dailyAudio.src) return;
        if (els.dailyListen) els.dailyListen.textContent = "⏸ Pause";
        if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Playing daily reading.";
      });
      els.dailyAudio.addEventListener("pause", () => {
        if (!state.dailyAudio.src || els.dailyAudio.ended) return;
        if (els.dailyListen) els.dailyListen.textContent = "▶ Resume";
        if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Paused.";
      });
      els.dailyAudio.addEventListener("ended", () => {
        if (!state.dailyAudio.src) return;
        if (els.dailyListen) els.dailyListen.textContent = "▶ Listen";
        if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Finished.";
      });
      els.dailyAudio.addEventListener("error", () => {
        if (!state.dailyAudio.src || !els.dailyAudio.getAttribute("src")) return;
        if (els.dailyListen) els.dailyListen.textContent = "▶ Listen";
        if (els.dailyAudioStatus) els.dailyAudioStatus.textContent = "Audio playback error.";
      });
    }
    if (els.podcastPlayer) {
      els.podcastPlayer.addEventListener("play", () => {
        syncPodcastButtons();
        if (state.podcast.current) setPodcastMessage("Now playing: " + episodeTitle(state.podcast.current));
      });
      els.podcastPlayer.addEventListener("pause", () => {
        if (!state.podcastAudio.src) return;
        syncPodcastButtons();
        if (!state.podcast.current) return;
        setPodcastMessage((els.podcastPlayer.ended ? "Finished: " : "Paused: ") + episodeTitle(state.podcast.current));
      });
      els.podcastPlayer.addEventListener("ended", () => {
        syncPodcastButtons();
        if (state.podcast.current) setPodcastMessage("Finished: " + episodeTitle(state.podcast.current));
      });
      els.podcastPlayer.addEventListener("error", () => {
        if (!state.podcastAudio.src) return;
        setPodcastMessage("Audio playback error. The episode file may not be available yet.");
        syncPodcastButtons();
      });
    }
    if (els.readerListen) els.readerListen.addEventListener("click", toggleReaderAudio);
    if (els.readerAudio) {
      els.readerAudio.addEventListener("play", () => {
        if (!state.readerAudio.src) return;
        if (els.readerListen) els.readerListen.textContent = "⏸ Pause";
        if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Playing audiobook excerpt.";
      });
      els.readerAudio.addEventListener("pause", () => {
        if (!state.readerAudio.src || els.readerAudio.ended) return;
        if (els.readerListen) els.readerListen.textContent = "▶ Resume";
        if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Paused.";
      });
      els.readerAudio.addEventListener("ended", () => {
        if (!state.readerAudio.src) return;
        if (els.readerListen) els.readerListen.textContent = "▶ Listen";
        if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Finished.";
      });
      els.readerAudio.addEventListener("error", () => {
        if (!state.readerAudio.src || !els.readerAudio.getAttribute("src")) return;
        if (els.readerListen) els.readerListen.textContent = "▶ Listen";
        if (els.readerAudioStatus) els.readerAudioStatus.textContent = "Audio playback error.";
      });
    }
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (!els.chatBackdrop.hidden) closeChat();
        else if (!els.readerBackdrop.hidden) closeReader();
        else if (!els.modalBackdrop.hidden) closeModal();
      }
    });
  }

  async function init() {
    wireEvents();
    registerServiceWorker();
    await loadProfile();
    if (VALID_LANGS.includes(state.profile.language)) state.lang = state.profile.language;
    try {
      state.stats = await api("/api/stats");
      const order = state.stats.language_order || [];
      const preferred = state.profile.language;
      state.lang = order.includes(preferred) ? preferred : (order.includes("ur") ? "ur" : (order[0] || "ur"));
      state.profile.language = state.lang;
      setDirection(state.lang);
      renderTabs();
      renderProfile();
      loadDaily();
      loadPodcast();
      await loadFilters();
      await loadBooks();
    } catch (err) {
      setDirection(state.lang);
      renderTabs();
      renderProfile();
      loadDaily();
      loadPodcast();
      els.results.replaceChildren(el("p", { class: "empty error", text: "Could not load catalog: " + err.message }));
    }
  }

  init();
})();
