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

  const state = {
    stats: null, lang: "ur", q: "", filters: {}, sort: "relevance",
    limit: 30, offset: 0, total: 0, loading: false, requestId: 0
  };

  const $ = (sel) => document.querySelector(sel);
  const els = {
    tabs: $("#languageTabs"), search: $("#searchInput"), sort: $("#sortSelect"),
    fann: $("#fannFilter"), maslak: $("#maslakFilter"), century: $("#centuryFilter"),
    source: $("#sourceFilter"), section: $("#sectionFilter"), clear: $("#clearFilters"),
    summary: $("#summary"), results: $("#results"), pagination: $("#pagination"),
    modalBackdrop: $("#modalBackdrop"), modalBody: $("#modalBody"), modalClose: $("#modalClose"),
    attribution: $("#attribution"), updated: $("#updated")
  };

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

  const labelFor = (map, key) => map[key] || key || "—";

  function setDirection(lang) {
    const rtl = lang === "ur" || lang === "ar";
    document.documentElement.lang = lang;
    document.documentElement.dir = rtl ? "rtl" : "ltr";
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
        onclick: () => switchLanguage(code)
      }, [
        info.label || code,
        el("span", { class: "count", text: Number(info.count || 0).toLocaleString() })
      ]);
      els.tabs.appendChild(btn);
    }
    if (stats.attribution) els.attribution.textContent = stats.attribution + ". Books are linked from their original sources; no book files are stored here.";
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
    state.loading = true;
    const rid = ++state.requestId;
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
    return el("article", {
      class: "card", tabindex: "0", role: "button",
      onclick: () => openBook(book),
      onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); openBook(book); } }
    }, [
      el("h2", { text: book.title || book.alt_title || book.book_id, dir: "auto" }),
      book.author ? el("div", { class: "author", text: book.author, dir: "auto" }) : null,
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
      renderModal(detail);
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
      el("h2", { id: "modalTitle", text: author.author, dir: "auto" }),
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

  function renderModal(book) {
    const rows = [
      ["Record ID", book.book_id],
      ["Author", book.author],
      ["Subject", labelFor(FANN_LABELS, book.fann)],
      ["School of thought", book.maslak ? labelFor(MASLAK_LABELS, book.maslak) : "Not identified"],
      ["Century (AH)", book.century ? String(book.century) : ""],
      ["Year", book.year],
      ["Downloads / views", Number(book.downloads || 0).toLocaleString()],
      ["Source", labelFor(SOURCE_LABELS, book.source)],
      ["Source label", book.source_label],
      ["Original/uploaded title", book.alt_title]
    ].filter(([, v]) => v !== undefined && v !== null && v !== "");

    const nodes = [
      el("h2", { id: "modalTitle", text: book.title || book.alt_title || book.book_id, dir: "auto" }),
      book.author ? el("p", { class: "sub", dir: "auto" }, [
        el("button", { type: "button", class: "author-link", text: book.author, onclick: () => openAuthor(book.author) })
      ]) : null,
      book.cover ? el("img", { class: "cover", src: book.cover, alt: "Cover of " + book.title, loading: "lazy" }) : null,
      el("dl", null, rows.flatMap(([dt, dd]) => [el("dt", { text: dt }), el("dd", { text: String(dd), dir: "auto" })])),
      el("div", { class: "actions" }, [
        book.url ? el("a", { class: "primary", href: book.url, target: "_blank", rel: "noopener noreferrer", text: "Open source page" }) : null,
        book.pdf ? el("a", { href: book.pdf, target: "_blank", rel: "noopener noreferrer", text: "PDF" }) : null,
        book.reader ? el("a", { href: book.reader, target: "_blank", rel: "noopener noreferrer", text: "Reader" }) : null
      ])
    ];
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

  async function switchLanguage(lang) {
    if (lang === state.lang) return;
    state.lang = lang;
    state.filters = {};
    state.q = "";
    state.offset = 0;
    state.sort = "relevance";
    els.search.value = "";
    els.sort.value = "relevance";
    setDirection(lang);
    renderTabs();
    await loadFilters();
    await loadBooks();
  }

  function resetPagingAndLoad() {
    state.offset = 0;
    loadBooks();
  }

  function debounce(fn, ms) {
    let timer = null;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
  }

  function wireEvents() {
    els.search.addEventListener("input", debounce(() => {
      state.q = els.search.value.trim();
      if (state.q && state.sort !== "relevance") { /* keep user sort */ }
      resetPagingAndLoad();
    }, 250));
    els.sort.addEventListener("change", () => { state.sort = els.sort.value; resetPagingAndLoad(); });
    for (const [select, key] of [[els.fann, "fann"], [els.maslak, "maslak"], [els.century, "century"], [els.source, "source"], [els.section, "section"]]) {
      select.addEventListener("change", () => { state.filters[key] = select.value; resetPagingAndLoad(); });
    }
    els.clear.addEventListener("click", () => {
      state.filters = {};
      state.q = "";
      els.search.value = "";
      for (const select of [els.fann, els.maslak, els.century, els.source, els.section]) select.value = "";
      resetPagingAndLoad();
    });
    els.modalClose.addEventListener("click", closeModal);
    els.modalBackdrop.addEventListener("click", (ev) => { if (ev.target === els.modalBackdrop) closeModal(); });
    document.addEventListener("keydown", (ev) => { if (ev.key === "Escape" && !els.modalBackdrop.hidden) closeModal(); });
  }

  async function init() {
    wireEvents();
    try {
      state.stats = await api("/api/stats");
      const order = state.stats.language_order || [];
      state.lang = order.includes("ur") ? "ur" : (order[0] || "ur");
      setDirection(state.lang);
      renderTabs();
      await loadFilters();
      await loadBooks();
    } catch (err) {
      els.results.replaceChildren(el("p", { class: "empty error", text: "Could not load catalog: " + err.message }));
    }
  }

  init();
})();
