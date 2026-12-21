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
    limit: 30, offset: 0, total: 0, loading: false, requestId: 0,
    searchMode: "catalog", readableOnly: false, reader: null,
    readerFont: parseFloat(localStorage.getItem("maktaba:font") || "1.15")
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
    readerFontDown: $("#readerFontDown"), readerFontUp: $("#readerFontUp"),
    readerSearchForm: $("#readerSearchForm"), readerSearchInput: $("#readerSearchInput"),
    readerSearchResults: $("#readerSearchResults"), readerContent: $("#readerContent"),
    readerSource: $("#readerSource")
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
      el("h2", { text: item.title || item.book_id, dir: "auto" }),
      item.author ? el("div", { class: "author", text: item.author, dir: "auto" }) : null,
      el("div", { class: "meta" }, badges),
      el("div", { class: "stats" }, [
        el("span", { text: Number(item.page_count || 0).toLocaleString() + " pages · " + Number(item.text_chars || 0).toLocaleString() + " chars" }),
        item.century ? el("span", { text: item.century + " AH" }) : null
      ])
    ]);
  }

  async function loadLibraryBooks(rid) {
    els.summary.textContent = "Loading readable library…";
    els.pagination.replaceChildren();
    try {
      const data = await api("/api/library", { lang: state.lang, limit: 200 });
      if (rid !== state.requestId) return;
      const books = data.books || [];
      els.summary.replaceChildren(
        el("span", { text: books.length.toLocaleString() + " readable book(s) in this language · " + (data.total || 0).toLocaleString() + " total ingested" })
      );
      renderResults([]);
      if (!books.length) {
        els.results.appendChild(el("p", { class: "empty", text: "No readable books ingested for this language yet." }));
        return;
      }
      const frag = document.createDocumentFragment();
      for (const book of books) frag.appendChild(libraryCard(book));
      els.results.replaceChildren(frag);
    } catch (err) {
      if (rid !== state.requestId) return;
      els.results.replaceChildren(el("p", { class: "empty error", text: "Could not load readable library: " + err.message }));
    }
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
          el("h2", { text: r.title || r.book_id, dir: "auto" }),
          r.author ? el("div", { class: "author", text: r.author, dir: "auto" }) : null,
          el("div", { class: "meta" }, [
            el("span", { class: "badge read", text: "Read online" }),
            r.fann ? el("span", { class: "badge", text: labelFor(FANN_LABELS, r.fann) }) : null
          ]),
          el("p", { class: "snippet", dir: "auto" }, [snippetNode(r.snippet)])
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
        book.readable ? el("a", { class: "primary", href: "#", text: "Read online", onclick: (ev) => { ev.preventDefault(); openReader(book.lang, book.book_id); } }) : null,
        book.url ? el("a", { class: book.readable ? "" : "primary", href: book.url, target: "_blank", rel: "noopener noreferrer", text: "Open source page" }) : null,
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

  function applyReaderFont() {
    const size = Math.max(0.85, Math.min(2.0, state.readerFont));
    state.readerFont = Math.round(size * 100) / 100;
    els.readerContent.style.setProperty("--reader-font-size", state.readerFont + "rem");
    els.readerContent.style.fontSize = state.readerFont + "rem";
    localStorage.setItem("maktaba:font", String(state.readerFont));
  }

  function openReader(lang, bookId, initialQ) {
    closeModal();
    state.reader = { lang, bookId, page: 1, pageCount: 1, q: initialQ || "" };
    els.readerBackdrop.hidden = false;
    els.readerSearchResults.hidden = true;
    els.readerSearchResults.replaceChildren();
    els.readerSearchInput.value = initialQ || "";
    els.readerContent.textContent = "Loading…";
    setDirection(lang);
    applyReaderFont();
    loadReaderPage(1).then(() => {
      if (initialQ) readerSearch(initialQ);
    }).catch((err) => {
      els.readerContent.textContent = "Could not open book: " + err.message;
    });
  }

  async function loadReaderPage(page) {
    if (!state.reader) return;
    const r = state.reader;
    const data = await api("/api/reader", { lang: r.lang, id: r.bookId, page });
    r.page = data.page;
    r.pageCount = data.page_count;
    r.meta = data.book;
    els.readerTitle.textContent = data.book.title || data.book.book_id;
    els.readerTitle.dir = "auto";
    els.readerAuthor.textContent = data.book.author || "";
    els.readerAuthor.dir = "auto";
    els.readerContent.dir = (r.lang === "ur" || r.lang === "ar") ? "rtl" : "ltr";
    els.readerContent.replaceChildren();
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
    els.readerContent.appendChild(el("div", { class: "reader-page-text", text: data.text || "" }));
    els.readerPageInfo.textContent = "Page " + data.page.toLocaleString() + " of " + data.page_count.toLocaleString();
    els.readerPageBottom.textContent = "Page " + data.page.toLocaleString() + " / " + data.page_count.toLocaleString();
    els.readerPrev.disabled = !data.has_prev;
    els.readerNext.disabled = !data.has_next;
    els.readerSource.textContent = data.book.source ? "Source: " + labelFor(SOURCE_LABELS, data.book.source) : "";
    localStorage.setItem(`maktaba:progress:${r.lang}:${r.bookId}`, String(data.page));
    els.readerContent.scrollTop = 0;
    els.readerBackdrop.scrollTop = 0;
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
    els.readerBackdrop.hidden = true;
    els.readerSearchResults.hidden = true;
    els.readerSearchResults.replaceChildren();
    state.reader = null;
    setDirection(state.lang);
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
      resetPagingAndLoad();
    }, 250));
    els.searchMode.addEventListener("change", () => {
      state.searchMode = els.searchMode.value;
      els.search.placeholder = state.searchMode === "text" ? "Search inside book contents…" : "Search title, author, or key…";
      els.sort.disabled = state.searchMode === "text";
      state.offset = 0;
      loadBooks();
    });
    els.readableOnly.addEventListener("change", () => {
      state.readableOnly = els.readableOnly.checked;
      state.offset = 0;
      loadBooks();
    });
    els.readerPrev.addEventListener("click", () => { if (state.reader && state.reader.page > 1) loadReaderPage(state.reader.page - 1); });
    els.readerNext.addEventListener("click", () => { if (state.reader && state.reader.page < state.reader.pageCount) loadReaderPage(state.reader.page + 1); });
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
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (!els.readerBackdrop.hidden) closeReader();
        else if (!els.modalBackdrop.hidden) closeModal();
      }
    });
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
