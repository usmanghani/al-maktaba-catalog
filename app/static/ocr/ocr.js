/* OCR coverage viewer + eval-set manager. Shared by Maktaba (/ocr) and
   Alahazratnetwork (https://ocr.alahazratnetwork.org). */
(() => {
  const body = document.body;
  const SITE = body.dataset.site || 'alahazratnetwork';
  const EVAL_BASE = body.dataset.evalBase || (SITE === 'maktaba' ? '/api/eval' : 'eval_api.php');
  const OCR_DATA_URL = body.dataset.ocrData || (SITE === 'maktaba' ? '/api/ocr-viewer/data' : 'ocr-data.json');

  const WORK_ERAS = [
    ['early_h1_6', 'Early (Hijri 1–6)'],
    ['classical_h7_10', 'Classical (Hijri 7–10)'],
    ['later_h11_15', 'Later (Hijri 11–15)'],
    ['modern_digital', 'Modern digital PDF'],
    ['unclassified', 'Unclassified era'],
  ];
  const LAYOUTS = [
    ['dense_prose', 'Dense prose'],
    ['two_column', 'Two column'],
    ['table_index', 'Table / index'],
    ['footnotes', 'Footnotes'],
    ['front_matter', 'Front matter'],
    ['mixed', 'Mixed layout'],
    ['other', 'Other'],
  ];
  const CATEGORIES = ['raster_only', 'text_image', 'dense_prose', 'two_column', 'table_index', 'footnotes', 'front_matter', 'general'];

  const state = {
    data: null, filtered: [], page: 1, perPage: 50, expanded: new Map(), selected: new Map(),
    mainView: 'books',
    sets: [], currentSetId: '', currentSet: null,
    evalFilters: { q: '', category: '', lang: '' },
    editingItem: null, quickAddBook: null, quickAddPage: 1,
    panelBook: null, panelTotal: 0, currentPanelPage: 1, highlightedSlot: null,
    panelTextPage: null, panelTextCache: new Map(), panelObservers: [], visiblePages: new Map(), panelRaf: 0,
  };
  const $ = (s) => document.querySelector(s);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const clear = (n) => { if (n) n.replaceChildren(); };
  const fmt = (n) => Number(n || 0).toLocaleString();
  const langLabel = { ur: 'Urdu', ar: 'Arabic', en: 'English', hi: 'Hindi', fa: 'Persian' };
  const srcLabel = (s) => ({ vlm_ocr: 'OCR', pdftotext: 'PDF text', archive_djvu: 'Archive text', '': 'No text' }[s] || s || 'No text');
  const eraText = (v) => { const f = WORK_ERAS.find((x) => x[0] === v); return f ? f[1] : (v || 'Unclassified'); };

  /* ---------- Eval API ---------- */

  function evalUrl(sub) {
    if (EVAL_BASE.endsWith('.php')) {
      const s = sub.replace(/^\//, '');
      const qi = s.indexOf('?');
      const route = qi >= 0 ? s.slice(0, qi) : s;
      const qs = qi >= 0 ? s.slice(qi + 1) : '';
      return EVAL_BASE + '?route=' + encodeURIComponent(route) + (qs ? '&' + qs : '') + '&nocache=' + Date.now();
    }
    return EVAL_BASE.replace(/\/$/, '') + sub;
  }

  async function fetchEval(method, sub, payload, retry = true) {
    const headers = { Accept: 'application/json' };
    const isPhp = EVAL_BASE.endsWith('.php');
    let wireMethod = method;
    let wirePayload = payload;
    let wireSub = sub;
    if (isPhp && (method === 'PATCH' || method === 'DELETE')) {
      wireMethod = 'POST';
      wireSub = sub.replace(/\/$/, '') + (method === 'PATCH' ? '/update' : '/delete');
    }
    if (wirePayload !== undefined) headers['Content-Type'] = 'application/json';
    if (method !== 'GET' && SITE !== 'maktaba') {
      const key = sessionStorage.getItem('evalAdminKey') || '';
      if (key) headers['X-Eval-Admin-Key'] = key;
    }
    const res = await fetch(evalUrl(wireSub), {
      method: wireMethod,
      headers,
      credentials: 'same-origin',
      cache: 'no-store',
      body: wirePayload !== undefined ? JSON.stringify(wirePayload) : undefined,
    });
    if (res.status === 401 && method !== 'GET' && SITE !== 'maktaba' && retry) {
      const entered = window.prompt('Enter the eval admin key (EVAL_ADMIN_KEY from ~/.config/alahazrat-chat/env). Saved for this tab only.', sessionStorage.getItem('evalAdminKey') || '');
      if (entered !== null) {
        if (entered.trim()) sessionStorage.setItem('evalAdminKey', entered.trim());
        return fetchEval(method, sub, payload, false);
      }
    }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = new Error(data.error || ('Request failed (HTTP ' + res.status + ')'));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function setEvalStatus(msg, isError) {
    const s = $('#evalStatus');
    if (!s) return;
    s.textContent = msg || '';
    s.classList.toggle('error', Boolean(isError));
  }

  async function askAdminKey() {
    const current = sessionStorage.getItem('evalAdminKey') || '';
    const val = window.prompt('Eval admin key (stored in sessionStorage for this tab only; leave blank to clear).', current);
    if (val === null) return;
    if (val.trim()) sessionStorage.setItem('evalAdminKey', val.trim());
    else sessionStorage.removeItem('evalAdminKey');
    setEvalStatus(val.trim() ? 'Admin key saved for this tab.' : 'Admin key cleared.', false);
  }

  /* ---------- Books coverage view ---------- */

  function renderStats() {
    const t = state.data.totals || {};
    const items = [
      ['Books', fmt(t.books)], ['Books in OCR library', fmt(t.books_in_library)],
      ['Pages with text', fmt(t.text_pages) + ' / ' + fmt(t.total_pages)],
      ['Complete books', fmt(t.complete_books)], ['Partial books', fmt(t.partial_books)], ['Not OCR’d', fmt(t.none_books)],
    ];
    if (SITE === 'maktaba') items[2] = ['Pages in library', fmt(t.total_pages)], items[3] = ['Books with text', fmt(t.complete_books)], items[4] = ['Books without text', fmt(t.none_books)], items[5] = ['Viewer', 'Maktaba'];
    const box = $('#stats'); clear(box);
    for (const [label, value] of items) {
      const c = el('div', 'stat'); c.append(el('div', 'n', value), el('div', 'l', label)); box.append(c);
    }
    $('#updated').textContent = state.data.generated_at ? 'Updated ' + state.data.generated_at.replace('T', ' ').replace('Z', ' UTC') : '';
  }

  function populateLanguages() {
    const sel = $('#lang'); const langs = {};
    for (const b of state.data.books) if (b.lang) langs[b.lang] = (langs[b.lang] || 0) + 1;
    sel.replaceChildren(new Option('All', ''));
    const ordered = Object.keys(langs).sort((a, b) => (langs[b] - langs[a]) || a.localeCompare(b));
    for (const l of ordered) sel.add(new Option((langLabel[l] || l) + ' (' + langs[l] + ')', l));
  }

  const statusOf = (b) => b.present_pages <= 0 ? 'none' : (b.page_count > 0 && b.present_pages >= b.page_count ? 'complete' : 'partial');

  function applyFilters() {
    const q = $('#q').value.trim().toLowerCase();
    const lang = $('#lang').value, status = $('#status').value, source = $('#source').value, sort = $('#sort').value;
    let rows = state.data.books.filter((b) => {
      if (lang && b.lang !== lang) return false;
      if (status && statusOf(b) !== status) return false;
      if (source === 'none' && b.content_source) return false;
      if (source && source !== 'none' && b.content_source !== source) return false;
      if (q && !((b.title || '') + ' ' + (b.author || '') + ' ' + b.id).toLowerCase().includes(q)) return false;
      return true;
    });
    rows.sort((a, b) => {
      if (sort === 'title') return (a.title || '').localeCompare(b.title || '', undefined, { numeric: true });
      if (sort === 'pages') return (b.page_count || 0) - (a.page_count || 0);
      if (sort === 'missing') return ((b.page_count - b.present_pages) - (a.page_count - a.present_pages));
      const ca = a.page_count ? a.present_pages / a.page_count : 0, cb = b.page_count ? b.present_pages / b.page_count : 0;
      return (cb - ca) || ((b.present_pages || 0) - (a.present_pages || 0));
    });
    state.filtered = rows; state.page = 1; renderList();
  }

  function pageGrid(b) {
    const grid = el('div', 'page-grid');
    const arr = b.page_chars || [];
    const max = Math.max(b.page_count || 0, arr.length);
    for (let i = 0; i < max; i++) {
      const chars = i < arr.length ? arr[i] : null;
      const cls = chars === null || chars === undefined ? 'missing' : (chars > 0 ? 'text' : 'blank');
      const btn = el('button', 'pg ' + cls, String(i + 1));
      btn.type = 'button';
      btn.title = 'Page ' + (i + 1) + ': ' + (chars === null || chars === undefined ? 'no text row' : fmt(chars) + ' chars');
      btn.addEventListener('click', () => {
        state.selected.set(b.id, i + 1);
        grid.querySelectorAll('.pg.selected').forEach((x) => x.classList.remove('selected'));
        btn.classList.add('selected');
        openPagePanel(b, i + 1, chars);
      });
      grid.append(btn);
    }
    return grid;
  }

  function pageStatusText(chars) {
    return chars === null || chars === undefined ? 'no text row' : (chars > 0 ? fmt(chars) + ' characters of OCR/text' : 'processed — page is blank');
  }

  function evalBaseQuery(qs) {
    const base = EVAL_BASE || 'eval_api.php';
    return base + (base.includes('?') ? '&' : '?') + qs;
  }

  function pageImgUrl(b, page) {
    const lang = encodeURIComponent(b.lang || ''), id = encodeURIComponent(b.id);
    if (SITE === 'maktaba') return '/api/page-image?lang=' + lang + '&id=' + id + '&page=' + page;
    return evalBaseQuery('route=page-image&lang=' + lang + '&book_id=' + id + '&page=' + page);
  }

  function pageTextUrl(b, page) {
    const lang = encodeURIComponent(b.lang || '');
    if (SITE === 'maktaba') return '/api/ocr-viewer/page-text?lang=' + lang + '&id=' + encodeURIComponent(b.id) + '&page=' + page;
    return evalBaseQuery('route=page-text&lang=' + lang + '&book_id=' + encodeURIComponent(b.id) + '&page=' + page);
  }

  function bookTextUrl(b) {
    if (SITE === 'maktaba') return '/api/ocr-viewer/book-text?lang=' + encodeURIComponent(b.lang || '') + '&id=' + encodeURIComponent(b.id);
    return evalBaseQuery('route=book-text&book_id=' + encodeURIComponent(b.id));
  }

  function shortPageStatus(chars) {
    return chars === null || chars === undefined ? 'no text row' : (chars > 0 ? fmt(chars) + ' chars' : 'processed · blank');
  }

  function syncPanelPageUi(p) {
    state.currentPanelPage = p;
    const input = $('#pageJumpInput');
    if (input && document.activeElement !== input) input.value = String(p);
    const b = state.panelBook;
    const titleEl = $('#pageTitle');
    if (b && titleEl) {
      if (titleEl.dataset.p !== String(p)) {
        titleEl.dataset.p = String(p);
        titleEl.dir = 'ltr';
        clear(titleEl);
        const ts = el('span', '', b.title || b.id); ts.dir = 'auto';
        titleEl.appendChild(ts);
        titleEl.appendChild(document.createTextNode(' — page ' + p));
      }
      state.selected.set(b.id, p);
    }
    if (state.highlightedSlot && state.highlightedSlot.isConnected) state.highlightedSlot.classList.remove('is-current');
    const box = $('#pageScroll');
    const slot = box && box.querySelector('.ocr-pg-slot[data-page="' + p + '"]');
    if (slot) { slot.classList.add('is-current'); state.highlightedSlot = slot; }
  }

  // Resolve the page currently scrolled into the reader viewport synchronously from
  // live geometry around the scroll offset — independent of IntersectionObserver timing.
  function currentPanelPage() {
    const box = $('#pageScroll');
    if (!box || !state.panelBook || !box.children.length) return state.currentPanelPage || 1;
    const kids = box.children;
    const stride = state.panelStride || ((kids[0].offsetHeight || 0) + 15) || 900;
    const approx = Math.floor(box.scrollTop / stride);
    const span = Math.ceil(box.clientHeight / stride) + 4;
    const lo = Math.max(0, approx - 3), hi = Math.min(kids.length - 1, approx + span);
    const br = box.getBoundingClientRect();
    let best = null, bestArea = -1;
    for (let i = lo; i <= hi; i++) {
      const slot = kids[i];
      const r = slot.getBoundingClientRect();
      const vis = Math.min(r.bottom, br.bottom) - Math.max(r.top, br.top);
      if (vis > bestArea) { bestArea = vis; best = parseInt(slot.dataset.page, 10); }
    }
    if (best != null && bestArea > 0) syncPanelPageUi(best);
    return state.currentPanelPage || 1;
  }

  function scrollToPage(page, smooth) {
    const box = $('#pageScroll');
    if (!box || !state.panelTotal) return;
    const p = Math.max(1, Math.min(state.panelTotal, Math.round(page)));
    syncPanelPageUi(p);
    const slot = box.querySelector('.ocr-pg-slot[data-page="' + p + '"]');
    if (!slot) return;
    const br = box.getBoundingClientRect(), r = slot.getBoundingClientRect();
    box.scrollTo({ top: Math.max(0, box.scrollTop + (r.top - br.top) - 8), behavior: smooth ? 'smooth' : 'auto' });
  }

  function onPanelScroll() {
    if (state.panelRaf) return;
    state.panelRaf = requestAnimationFrame(() => { state.panelRaf = 0; currentPanelPage(); });
  }

  function buildPageScroll(b, initialPage) {
    const box = $('#pageScroll');
    for (const o of state.panelObservers) o.disconnect();
    state.panelObservers = []; state.visiblePages = new Map(); state.highlightedSlot = null;
    state.panelTextCache = new Map();
    const total = Math.max(initialPage, b.page_count || (b.page_chars ? b.page_chars.length : 0) || initialPage);
    state.panelTotal = total;
    $('#pageJumpInput').max = String(total);
    $('#pageTotalLabel').textContent = '/ ' + fmt(total);
    clear(box);

    const frag = document.createDocumentFragment();
    const charsArr = b.page_chars || [];
    for (let n = 1; n <= total; n++) {
      const chars = n - 1 < charsArr.length ? charsArr[n - 1] : null;
      const slot = el('div', 'ocr-pg-slot');
      slot.dataset.page = String(n);
      const bar = el('div', 'ocr-pg-bar');
      bar.appendChild(el('strong', '', 'Page ' + n));
      bar.appendChild(el('span', 'ocr-pg-status', shortPageStatus(chars)));
      const tb = el('button', 'ocr-pg-view-text', 'Text / copy');
      tb.type = 'button';
      tb.title = 'Show extracted text for page ' + n;
      tb.addEventListener('click', () => { scrollToPage(n, true); showPageText(n); });
      bar.appendChild(tb);
      slot.appendChild(bar);

      const frame = el('div', 'ocr-pg-frame');
      const img = el('img', 'ocr-pg-img');
      img.alt = (b.title || b.id) + ' — page ' + n;
      img.decoding = 'async';
      img.setAttribute('data-src', pageImgUrl(b, n));
      img.addEventListener('error', () => {
        if (img.dataset.failed) return;
        img.dataset.failed = '1';
        clear(frame);
        const msg = el('div', 'ocr-pg-missing', 'Page image is not available on this server. ');
        if (b.pdf_url) {
          const a = el('a', '', 'Open PDF link');
          a.href = b.pdf_url; a.target = '_blank'; a.rel = 'noreferrer';
          msg.appendChild(a);
        }
        frame.appendChild(msg);
      }, { once: true });
      frame.appendChild(img);
      slot.appendChild(frame);
      frag.appendChild(slot);
    }
    box.appendChild(frag);

    const lazyIo = new IntersectionObserver((entries) => {
      for (const en of entries) {
        if (!en.isIntersecting) continue;
        const im = en.target.querySelector('img[data-src]');
        if (im) { im.src = im.getAttribute('data-src'); im.removeAttribute('data-src'); }
      }
    }, { root: box, rootMargin: '1500px 0px', threshold: 0 });
    for (const slot of box.children) lazyIo.observe(slot);
    state.panelObservers = [lazyIo];

    box.scrollTop = 0;
    state.panelStride = (box.children[0].offsetHeight || 0) + (parseFloat(getComputedStyle(box).rowGap) || 14);
    scrollToPage(initialPage, false);
    requestAnimationFrame(() => {
      if (state.panelBook === b && $('#pagePanel') && !$('#pagePanel').hidden) scrollToPage(currentPanelPage() === initialPage ? initialPage : currentPanelPage(), false);
    });
  }

  function closePageTextModal() {
    const m = $('#pageTextModal');
    if (m) m.hidden = true;
    state.panelTextPage = null;
  }

  function closePagePanel() {
    const panel = $('#pagePanel'), backdrop = $('#pageBackdrop');
    if (!panel || !backdrop) return;
    closePageTextModal();
    panel.hidden = true; backdrop.hidden = true;
    for (const o of state.panelObservers) o.disconnect();
    state.panelObservers = []; state.visiblePages = new Map();
    clear($('#pageScroll'));
    state.panelBook = null; state.highlightedSlot = null;
    document.body.classList.remove('panel-open');
  }

  function openPagePanel(b, page, chars) {
    const panel = $('#pagePanel'), backdrop = $('#pageBackdrop');
    if (!panel || !backdrop) return;
    closePageTextModal();
    state.panelBook = b; state.currentPanelPage = page;
    const c = chars !== undefined ? chars : (b.page_chars && page - 1 < b.page_chars.length ? b.page_chars[page - 1] : null);
    $('#pageTitle').textContent = (b.title || b.id) + ' — page ' + page;
    $('#pageTitle').dir = 'auto';
    $('#pageMeta').textContent = (b.lang ? (langLabel[b.lang] || b.lang) + ' · ' : '') + b.id + ' · ' + pageStatusText(c)
      + ' · text & Add-to-eval-set follow the page currently in view';
    const links = $('#pageLinks'); clear(links);
    const dt = el('a', '', 'Download full text (page numbers .txt)');
    dt.href = bookTextUrl(b); dt.setAttribute('download', '');
    links.appendChild(dt);
    if (b.reader_url) {
      const a = el('a', '', 'Read in Maktaba');
      a.href = b.reader_url + (b.reader_url.includes('?') ? '&' : '?') + 'page=' + page;
      a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
    }
    if (b.searchable_pdf_url) {
      const a = el('a', '', 'Download searchable PDF'); a.href = b.searchable_pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
    }
    if (b.pdf_url) {
      const a = el('a', '', 'Original PDF'); a.href = b.pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
    }

    const textBtn = $('#pageTextBtn');
    if (textBtn) textBtn.onclick = () => { const p = currentPanelPage(); scrollToPage(p, false); showPageText(p); };
    const addBtn = $('#pageAddEvalBtn');
    if (addBtn) addBtn.onclick = () => {
      const p = currentPanelPage();
      scrollToPage(p, false);
      openQuickAdd(state.panelBook || b, p);
    };
    panel.hidden = false; backdrop.hidden = false;
    document.body.classList.add('panel-open');
    buildPageScroll(b, page);
    $('#pageClose').focus();
  }

  function fetchPageText(b, page) {
    const key = (b.lang || '') + '|' + b.id + '|' + page;
    if (state.panelTextCache.has(key)) return state.panelTextCache.get(key);
    const p = fetch(pageTextUrl(b, page), { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } })
      .then((res) => res.json().catch(() => ({})).then((data) => {
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        return data;
      }))
      .catch((err) => { state.panelTextCache.delete(key); throw err; });
    state.panelTextCache.set(key, p);
    return p;
  }

  function showPageText(page) {
    const b = state.panelBook;
    if (!b) return;
    const p = Math.max(1, Math.min(state.panelTotal || 99999, Math.round(page)));
    state.currentPanelPage = p;
    state.panelTextPage = p;
    $('#pageTextModal').hidden = false;
    $('#ptTitle').textContent = 'Extracted text — page ' + p;
    $('#ptTitle').dir = 'auto';
    $('#ptMeta').textContent = 'Loading stored page text…';
    $('#ptStatus').textContent = '';
    $('#ptText').value = '';
    $('#ptText').placeholder = 'Loading extracted text for page ' + p + '…';
    $('#ptPrevBtn').disabled = p <= 1;
    $('#ptNextBtn').disabled = Boolean(state.panelTotal && p >= state.panelTotal);
    fetchPageText(b, p).then((d) => {
      if (state.panelTextPage !== p || $('#pageTextModal').hidden) return;
      const t = String(d.text || '');
      $('#ptText').value = t;
      $('#ptText').placeholder = t ? '' : 'No extracted text is stored for this page yet.';
      const src = srcLabel(d.content_source || b.content_source);
      $('#ptMeta').textContent = (b.title || b.id) + ' · page ' + (d.page || p) + (d.page_count ? ' of ' + d.page_count : '')
        + ' · ' + (t ? fmt(t.length) + ' characters · ' + src : 'no stored text · ' + src)
        + ' · copy with the Copy text button below';
    }).catch((err) => {
      if (state.panelTextPage !== p) return;
      $('#ptMeta').textContent = 'Could not load extracted text: ' + err.message;
      $('#ptText').placeholder = 'Failed to load extracted text.';
    });
  }

  async function copyPanelText() {
    const ta = $('#ptText'), st = $('#ptStatus');
    const txt = ta ? (ta.value || '') : '';
    if (!txt.trim()) { st.textContent = 'Nothing to copy on this page yet.'; return; }
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(txt); ok = true; }
    } catch (_) { ok = false; }
    if (!ok) {
      ta.focus(); ta.select();
      try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
    }
    st.textContent = ok ? ('Copied ' + fmt(txt.length) + ' characters to clipboard ✓') : 'Select the text in the box and press Ctrl/Cmd+C to copy.';
    if (ok) {
      const btn = $('#ptCopyBtn');
      btn.textContent = 'Copied!';
      setTimeout(() => { btn.textContent = 'Copy text'; }, 1800);
    }
  }

  async function loadBookDetail(b) {
    if (b.details_loaded || b._loadingDetails || SITE !== 'maktaba') return;
    b._loadingDetails = true;
    try {
      const res = await fetch('/api/ocr-viewer/book?lang=' + encodeURIComponent(b.lang || '') + '&id=' + encodeURIComponent(b.id), { credentials: 'same-origin' });
      if (res.ok) {
        const detail = await res.json();
        Object.assign(b, detail);
      }
    } catch (_) {
    } finally {
      b._loadingDetails = false;
      if (state.expanded.has(b.id)) renderList();
    }
  }

  function bookNode(b) {
    const card = el('article', 'book');
    const top = el('div', 'book-top');
    const left = el('div', '');
    const h2 = el('h2', '', b.title || b.id); h2.dir = 'auto'; left.append(h2);
    const bits = [];
    if (b.lang) bits.push(langLabel[b.lang] || b.lang);
    if (b.fann) bits.push(b.fann);
    if (b.author) bits.push(b.author);
    bits.push(b.id);
    left.append(el('div', 'meta', bits.join(' · ')));
    const badges = el('div', 'badges');
    const st = statusOf(b);
    const stB = el('span', 'badge ' + st, st === 'complete' ? 'Complete' : (st === 'partial' ? 'Partial' : 'Not OCR’d'));
    const srcB = el('span', 'badge ' + (b.content_source === 'vlm_ocr' ? 'src-ocr' : (b.content_source === 'pdftotext' ? 'src-pdf' : '')), srcLabel(b.content_source));
    badges.append(stB, srcB);
    if (b.has_pdf) badges.append(el('span', 'badge', 'PDF on site'));
    if (!b.in_library) badges.append(el('span', 'badge', 'Not in OCR library'));
    left.append(badges);

    const right = el('div', 'right');
    const pct = b.page_count ? Math.min(100, Math.round((b.text_pages || 0) / b.page_count * 100)) : 0;
    const prog = el('div', 'progress'); const fill = el('i'); fill.style.width = pct + '%'; prog.append(fill);
    const label = !b.details_loaded
      ? ((b.page_count || 0) + ' pages · ' + (b.text_chars ? 'has stored text (expand for per-page status)' : 'no stored text rows'))
      : (b.page_count ? (fmt(b.text_pages) + ' text pages / ' + fmt(b.page_count) + ' (' + (b.present_pages > 0 ? Math.round(b.present_pages / b.page_count * 100) : 0) + '% processed, ' + pct + '% text)') : 'Page count unknown');
    right.append(prog, el('div', 'progress-label', label));
    const actions = el('div', 'actions');
    const pgBtn = el('button', 'link', state.expanded.has(b.id) ? 'Hide pages' : 'View pages');
    pgBtn.type = 'button';
    pgBtn.addEventListener('click', () => {
      if (state.expanded.has(b.id)) { state.expanded.delete(b.id); renderList(); }
      else { state.expanded.set(b.id, true); loadBookDetail(b); renderList(); }
    });
    actions.append(pgBtn);
    if (b.searchable_pdf_url) {
      const a = el('a', '', 'Searchable PDF'); a.href = b.searchable_pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; actions.append(a);
    }
    if (b.pdf_url) {
      const a = el('a', '', 'Original PDF'); a.href = b.pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; actions.append(a);
    }
    if (b.present_pages > 0 || b.in_library) {
      const dl = el('a', '', 'Extracted text (.txt, page-numbered)');
      dl.href = bookTextUrl(b); dl.setAttribute('download', '');
      actions.append(dl);
    }
    if (b.reader_url) {
      const root = el('a', '', 'Read in Maktaba'); root.href = b.reader_url; root.target = '_blank'; root.rel = 'noreferrer'; actions.append(root);
    }
    right.append(actions);

    top.append(left, right); card.append(top);
    if (state.expanded.has(b.id)) {
      const pages = el('div', 'pages');
      const detail = el('div', 'page-detail', b.details_loaded ? 'Click a page number to open the page panel (and add it to an eval set).' : 'Loading page-by-page status…');
      b._detail = detail;
      pages.append(pageGrid(b), detail);
      card.append(pages);
      const sel = state.selected.get(b.id);
      if (sel) {
        const marked = card.querySelectorAll('.pg')[sel - 1];
        if (marked) marked.classList.add('selected');
      }
    }
    return card;
  }

  function renderList() {
    const list = $('#list'); clear(list);
    const total = state.filtered.length;
    const pages = Math.max(1, Math.ceil(total / state.perPage));
    if (state.page > pages) state.page = pages;
    const start = (state.page - 1) * state.perPage;
    const slice = state.filtered.slice(start, start + state.perPage);
    if (!slice.length) list.append(el('div', 'empty', 'No books match these filters.'));
    for (const b of slice) list.append(bookNode(b));
    const pager = $('#pager'); clear(pager);
    if (pages > 1) {
      const prev = el('button', '', '← Prev'); prev.disabled = state.page <= 1;
      prev.addEventListener('click', () => { state.page--; renderList(); window.scrollTo({ top: 0 }); });
      const next = el('button', '', 'Next →'); next.disabled = state.page >= pages;
      next.addEventListener('click', () => { state.page++; renderList(); window.scrollTo({ top: 0 }); });
      pager.append(prev, el('span', '', 'Page ' + state.page + ' of ' + pages + ' · ' + fmt(total) + ' books'), next);
    }
  }

  /* ---------- Main view tabs ---------- */

  function setMainView(view) {
    state.mainView = view === 'eval' ? 'eval' : 'books';
    $('#booksView').hidden = state.mainView !== 'books';
    $('#evalView').hidden = state.mainView !== 'eval';
    $('#viewBooksBtn').classList.toggle('active', state.mainView === 'books');
    $('#viewEvalBtn').classList.toggle('active', state.mainView === 'eval');
    $('#viewBooksBtn').setAttribute('aria-selected', state.mainView === 'books' ? 'true' : 'false');
    $('#viewEvalBtn').setAttribute('aria-selected', state.mainView === 'eval' ? 'true' : 'false');
    if (state.mainView === 'eval') return loadEvalSets();
    return Promise.resolve();
  }

  /* ---------- Eval-set manager ---------- */

  function fillSelect(sel, options, keepValue) {
    const old = keepValue ? sel.value : '';
    clear(sel);
    for (const [v, label] of options) sel.add(new Option(label, v));
    if (old && options.some((o) => o[0] === old)) sel.value = old;
  }

  async function loadEvalSets() {
    setEvalStatus('Loading eval sets…', false);
    try {
      const data = await fetchEval('GET', '/sets');
      state.sets = Array.isArray(data.sets) ? data.sets : [];
      if (!state.currentSetId || !state.sets.some((s) => s.id === state.currentSetId)) {
        state.currentSetId = state.sets.length ? state.sets[0].id : '';
      }
      const sel = $('#evalSetSelect');
      clear(sel);
      if (!state.sets.length) sel.add(new Option('No eval sets yet', ''));
      for (const s of state.sets) sel.add(new Option(s.name + ' (' + s.item_count + ')', s.id));
      if (state.currentSetId) sel.value = state.currentSetId;
      if (state.currentSetId) await loadCurrentSet();
      else { state.currentSet = null; renderCurrentSet(); }
      setEvalStatus('', false);
    } catch (err) {
      setEvalStatus(err.message, true);
    }
  }

  async function loadCurrentSet() {
    if (!state.currentSetId) { state.currentSet = null; renderCurrentSet(); return; }
    try {
      const data = await fetchEval('GET', '/sets/' + encodeURIComponent(state.currentSetId));
      state.currentSet = data.set || null;
      renderCurrentSet();
    } catch (err) {
      setEvalStatus(err.message, true);
    }
  }

  function renderCurrentSet() {
    const s = state.currentSet;
    const has = Boolean(s);
    $('#evalSetMeta').hidden = !has;
    $('#evalToolbar').hidden = !has;
    $('#evalFilterRow').hidden = !has;
    $('#evalEmptySets').hidden = has;
    if (!has) { clear($('#evalItems')); return; }
    $('#evalSetName').textContent = s.name || s.id;
    $('#evalSetDesc').textContent = s.description || '';
    $('#evalSetCounts').textContent = (s.item_count || 0) + ' items · ' + (s.reference_count || 0) + ' with reference text · strategy: ' + (s.strategy || 'manual');
    $('#exportJsonBtn').href = evalUrl('/sets/' + encodeURIComponent(s.id) + '/export');
    $('#exportZipBtn').href = evalUrl('/sets/' + encodeURIComponent(s.id) + '/export?format=zip');

    const cats = new Set(), langs = new Set();
    for (const it of (s.items || [])) { if (it.category) cats.add(it.category); if (it.lang) langs.add(it.lang); }
    fillSelect($('#evalCatFilter'), [['', 'All categories']].concat([...cats].sort().map((c) => [c, c])), true);
    fillSelect($('#evalLangFilter'), [['', 'All languages']].concat([...langs].sort().map((l) => [l, langLabel[l] || l])), true);
    renderEvalItems();
  }

  function renderEvalItems() {
    const box = $('#evalItems'); clear(box);
    if (!state.currentSet) return;
    const { q, category, lang } = state.evalFilters;
    const ql = q.trim().toLowerCase();
    const items = (state.currentSet.items || []).filter((it) => {
      if (category && it.category !== category) return false;
      if (lang && it.lang !== lang) return false;
      if (ql && !((it.title || '') + ' ' + (it.book_id || '') + ' ' + (it.notes || '') + ' ' + (it.reference_text || '')).toLowerCase().includes(ql)) return false;
      return true;
    });
    $('#evalShownCount').textContent = items.length + ' of ' + (state.currentSet.items || []).length + ' shown';
    if (!items.length) { box.append(el('p', 'empty', 'No items match. Click a page in the Books tab and choose “Add to eval set”, or import a manifest JSON.')); return; }
    const per = 60;
    const pagesN = Math.max(1, Math.ceil(items.length / per));
    state.evalItemPage = Math.max(1, Math.min(state.evalItemPage || 1, pagesN));
    const startI = (state.evalItemPage - 1) * per;
    for (const item of items.slice(startI, startI + per)) box.append(renderEvalCard(item));
    if (pagesN > 1) {
      const bar = el('div', 'pager');
      const prev = el('button', '', '← Prev 60'); prev.type = 'button'; prev.disabled = state.evalItemPage <= 1;
      prev.addEventListener('click', () => { state.evalItemPage--; renderEvalItems(); $('#evalItems').scrollIntoView({ block: 'start' }); });
      const next = el('button', '', 'Next 60 →'); next.type = 'button'; next.disabled = state.evalItemPage >= pagesN;
      next.addEventListener('click', () => { state.evalItemPage++; renderEvalItems(); $('#evalItems').scrollIntoView({ block: 'start' }); });
      bar.append(prev, el('span', 'meta', `Page ${state.evalItemPage} of ${pagesN} (showing ${startI + 1}–${Math.min(items.length, startI + per)})`), next);
      box.append(bar);
    }
  }

  function renderEvalCard(item) {
    const card = el('article', 'eval-card');
    const thumbWrap = el('button', 'eval-thumb');
    thumbWrap.type = 'button';
    if (item.image_url) {
      const img = el('img');
      img.loading = 'lazy';
      img.src = item.image_url;
      img.alt = 'Page ' + item.page_no;
      thumbWrap.append(img);
      thumbWrap.addEventListener('click', () => window.open(item.image_url, '_blank', 'noopener'));
    } else {
      thumbWrap.textContent = 'No image';
    }

    const bodyEl = el('div', 'eval-card-body');
    const h3 = el('h3', '', item.title || item.book_id); h3.dir = 'auto';
    bodyEl.appendChild(h3);
    bodyEl.appendChild(el('div', 'eval-meta', 'Page ' + item.page_no + ' · ' + (item.book_id || '') + ' · p.' + item.pdf_page));
    const tags = el('div', 'eval-tags');
    if (item.lang) tags.appendChild(el('span', 'tag', langLabel[item.lang] || item.lang));
    if (item.category) tags.appendChild(el('span', 'tag cat', item.category));
    if (item.work_era) tags.appendChild(el('span', 'tag', eraText(item.work_era)));
    if (item.layout) tags.appendChild(el('span', 'tag', item.layout));
    if (!item.include) tags.appendChild(el('span', 'tag warn', 'excluded'));
    tags.appendChild(el('span', 'tag ' + (item.has_reference ? 'ok' : 'warn'), item.has_reference ? ('Ref: ' + item.reference_chars + ' chars') : 'Missing reference'));
    bodyEl.appendChild(tags);
    const excerpt = (item.reference_text || '').replace(/\s+/g, ' ').trim();
    if (excerpt) { const p = el('p', 'eval-ref-excerpt', excerpt.slice(0, 320)); p.dir = 'auto'; bodyEl.appendChild(p); }
    if (item.metrics && Object.keys(item.metrics).length) {
      const m = item.metrics;
      const bits = [];
      if (m.baseline_cer != null) bits.push('Baseline CER ' + Number(m.baseline_cer).toFixed(3));
      if (m.strips_cer != null) bits.push('4-strip CER ' + Number(m.strips_cer).toFixed(3));
      if (!bits.length) bits.push('metrics: ' + Object.keys(m).join(', '));
      bodyEl.appendChild(el('p', 'eval-note', bits.join(' · ')));
    }
    if (item.notes) bodyEl.appendChild(el('p', 'eval-note', 'Note: ' + item.notes));
    const actions = el('div', 'actions');
    const editB = el('button', 'btn-primary-small', 'Edit / reference');
    editB.type = 'button'; editB.addEventListener('click', () => openItemEditor(item));
    const delB = el('button', 'link danger', 'Delete');
    delB.type = 'button';
    delB.addEventListener('click', async () => {
      if (!window.confirm('Remove page ' + item.page_no + ' from this eval set?')) return;
      try {
        await fetchEval('DELETE', '/sets/' + encodeURIComponent(state.currentSetId) + '/items/' + encodeURIComponent(item.item_id));
        state.currentSet.items = state.currentSet.items.filter((x) => x.item_id !== item.item_id);
        renderCurrentSet();
        setEvalStatus('Removed item from eval set.', false);
      } catch (err) { setEvalStatus(err.message, true); }
    });
    actions.append(editB, delB);
    bodyEl.appendChild(actions);

    card.append(thumbWrap, bodyEl);
    return card;
  }

  /* ---------- Item editor modal ---------- */

  function openItemEditor(item) {
    state.editingItem = item;
    $('#evalItemModal').hidden = false;
    $('#eiModalTitle').textContent = (item.title || item.book_id) + ' — page ' + item.page_no;
    const img = $('#eiImage'), noImg = $('#eiNoImage');
    if (item.image_url) { img.src = item.image_url; img.hidden = false; noImg.hidden = true; $('#eiFullImage').href = item.image_url; $('#eiFullImage').hidden = false; }
    else { img.removeAttribute('src'); img.hidden = true; noImg.hidden = false; $('#eiFullImage').hidden = true; }
    $('#eiRefText').value = item.reference_text || '';
    $('#eiRefText').dir = item.lang === 'en' || item.lang === 'hi' ? 'ltr' : 'rtl';
    $('#eiLang').value = item.lang || '';
    $('#eiCategory').value = item.category || 'general';
    fillSelect($('#eiWorkEra'), WORK_ERAS.map((x) => [x[0], x[1]]), false);
    $('#eiWorkEra').value = item.work_era || 'unclassified';
    fillSelect($('#eiLayout'), LAYOUTS.map((x) => [x[0], x[1]]), false);
    $('#eiLayout').value = item.layout || 'dense_prose';
    $('#eiCentury').value = item.century == null ? '' : item.century;
    $('#eiNotes').value = item.notes || '';
    $('#eiInclude').checked = item.include !== false;
    $('#eiRefSource').value = item.reference_source || '';
    $('#eiStatus').textContent = '';
  }

  function closeItemEditor() { $('#evalItemModal').hidden = true; state.editingItem = null; }

  async function saveItemEditor() {
    const item = state.editingItem;
    if (!item) return;
    $('#eiSaveBtn').disabled = true;
    $('#eiStatus').textContent = 'Saving…';
    try {
      const body = {
        title: item.title,
        lang: $('#eiLang').value.trim(),
        category: $('#eiCategory').value.trim() || 'general',
        work_era: $('#eiWorkEra').value,
        layout: $('#eiLayout').value,
        century: $('#eiCentury').value === '' ? null : Number($('#eiCentury').value),
        reference_text: $('#eiRefText').value,
        reference_source: $('#eiRefSource').value || 'manual',
        notes: $('#eiNotes').value,
        include: $('#eiInclude').checked,
      };
      const r = await fetchEval('PATCH', '/sets/' + encodeURIComponent(state.currentSetId) + '/items/' + encodeURIComponent(item.item_id), body);
      const idx = state.currentSet.items.findIndex((x) => x.item_id === item.item_id);
      if (idx >= 0) state.currentSet.items[idx] = r.item;
      state.editingItem = r.item;
      $('#eiRefSource').value = r.item.reference_source || '';
      renderCurrentSet();
      $('#eiStatus').textContent = 'Saved.';
    } catch (err) { $('#eiStatus').textContent = err.message; }
    finally { $('#eiSaveBtn').disabled = false; }
  }

  /* ---------- Quick-add modal from page panel ---------- */

  async function openQuickAdd(book, page) {
    closePageTextModal();
    state.quickAddBook = book; state.quickAddPage = page;
    try {
      const data = await fetchEval('GET', '/sets');
      state.sets = Array.isArray(data.sets) ? data.sets : [];
    } catch (err) {
      if (SITE === 'alahazratnetwork') { setEvalStatus(err.message, true); }
    }
    $('#qaMeta').textContent = (book.title || book.id) + ' · ' + book.id + ' · page ' + page;
    $('#qaMeta').dir = 'auto';
    const sel = $('#qaSet'); clear(sel);
    for (const s of state.sets) sel.add(new Option(s.name + ' (' + s.item_count + ')', s.id));
    sel.add(new Option('+ Create new eval set…', '__new__'));
    sel.value = state.currentSetId && state.sets.some((s) => s.id === state.currentSetId) ? state.currentSetId : (state.sets.length ? state.sets[0].id : '__new__');
    const toggleNew = () => { $('#qaNewSetWrap').hidden = sel.value !== '__new__'; };
    sel.onchange = toggleNew; toggleNew();
    $('#qaNewSetName').value = (langLabel[book.lang] || book.lang || 'OCR') + ' eval set';
    $('#qaCategory').value = book.content_source === 'vlm_ocr' ? 'raster_only' : 'text_image';
    $('#qaWorkEra').value = 'unclassified';
    $('#qaLayout').value = 'dense_prose';
    $('#qaNotes').value = '';
    $('#qaStatus').textContent = '';
    $('#quickAddModal').hidden = false;
  }

  async function submitQuickAdd() {
    const book = state.quickAddBook;
    if (!book) return;
    $('#qaSubmitBtn').disabled = true;
    $('#qaStatus').textContent = 'Adding page (extracting draft text and rendering image)…';
    try {
      let sid = $('#qaSet').value;
      if (sid === '__new__') {
        const created = await fetchEval('POST', '/sets', { name: $('#qaNewSetName').value.trim() || 'Eval set', description: 'Created from OCR viewer', strategy: 'manual' });
        sid = created.set.id;
      }
      const body = {
        lang: book.lang || '', book_id: book.id, page_no: state.quickAddPage, title: book.title || book.id,
        category: $('#qaCategory').value, work_era: $('#qaWorkEra').value, layout: $('#qaLayout').value, notes: $('#qaNotes').value,
      };
      const r = await fetchEval('POST', '/sets/' + encodeURIComponent(sid) + '/items', body);
      $('#quickAddModal').hidden = true;
      closePagePanel();
      state.currentSetId = sid;
      state.mainView = 'books';
      await setMainView('eval');
      if (r.item) openItemEditor(r.item);
    } catch (err) {
      $('#qaStatus').textContent = err.message;
    } finally { $('#qaSubmitBtn').disabled = false; }
  }

  /* ---------- Init / events ---------- */

  async function start() {
    if (SITE !== 'maktaba') $('#evalKeyBtn').hidden = false;
    if (SITE === 'maktaba') { $('#canonicalEvalNote').hidden = true; }

    $('#viewBooksBtn').addEventListener('click', () => setMainView('books'));
    $('#viewEvalBtn').addEventListener('click', () => setMainView('eval'));
    $('#evalKeyBtn').addEventListener('click', askAdminKey);

    try {
      const res = await fetch(OCR_DATA_URL, { cache: 'no-store', credentials: 'same-origin' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      state.data = await res.json();
      for (const b of state.data.books) {
        if (!('details_loaded' in b)) b.details_loaded = Array.isArray(b.page_chars) ? (b.page_chars.length > 0 || !b.page_count) : true;
      }
      renderStats(); populateLanguages();
      for (const id of ['q', 'lang', 'status', 'source', 'sort']) {
        const node = document.getElementById(id); node.addEventListener('input', applyFilters); node.addEventListener('change', applyFilters);
      }
      $('#pageClose').addEventListener('click', closePagePanel);
      $('#pageBackdrop').addEventListener('click', closePagePanel);
      const pScroll = $('#pageScroll');
      if (pScroll) pScroll.addEventListener('scroll', onPanelScroll, { passive: true });
      const jumpInput = $('#pageJumpInput');
      if (jumpInput) {
        const doJump = (node) => {
          const v = parseInt(node.value, 10);
          if (Number.isFinite(v)) scrollToPage(v, true);
        };
        jumpInput.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') { ev.preventDefault(); doJump(jumpInput); jumpInput.blur(); }
        });
        jumpInput.addEventListener('change', () => doJump(jumpInput));
      }
      $('#ptCloseBtn').addEventListener('click', closePageTextModal);
      $('#pageTextModal').addEventListener('click', (ev) => { if (ev.target === $('#pageTextModal')) closePageTextModal(); });
      $('#ptCopyBtn').addEventListener('click', copyPanelText);
      $('#ptPrevBtn').addEventListener('click', () => {
        const p = (state.panelTextPage || 2) - 1;
        if (p >= 1) { scrollToPage(p, true); showPageText(p); }
      });
      $('#ptNextBtn').addEventListener('click', () => {
        const p = (state.panelTextPage || 0) + 1;
        if (!state.panelTotal || p <= state.panelTotal) { scrollToPage(p, true); showPageText(p); }
      });
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape') return;
        if (!$('#pageTextModal').hidden) closePageTextModal();
        else if (!$('#quickAddModal').hidden) $('#quickAddModal').hidden = true;
        else if (!$('#evalItemModal').hidden) closeItemEditor();
        else closePagePanel();
      });
      applyFilters();
    } catch (e) {
      clear($('#list')); $('#list').append(el('div', 'empty', 'Could not load OCR data: ' + e.message));
    }

    $('#evalSetSelect').addEventListener('change', (ev) => { state.currentSetId = ev.target.value; loadCurrentSet(); });
    $('#newSetToggleBtn').addEventListener('click', () => { $('#newSetRow').hidden = !$('#newSetRow').hidden; $('#newSetName').focus(); });
    $('#createSetBtn').addEventListener('click', async () => {
      const name = $('#newSetName').value.trim();
      if (!name) { setEvalStatus('Enter a name for the new eval set.', true); return; }
      try {
        const r = await fetchEval('POST', '/sets', { name, description: $('#newSetDesc').value.trim(), strategy: 'manual' });
        state.currentSetId = r.set.id;
        $('#newSetName').value = ''; $('#newSetDesc').value = ''; $('#newSetRow').hidden = true;
        await loadEvalSets();
        setEvalStatus('Created eval set “' + r.set.name + '”.', false);
      } catch (err) { setEvalStatus(err.message, true); }
    });
    $('#deleteSetBtn').addEventListener('click', async () => {
      if (!state.currentSet) return;
      if (!window.confirm('Delete eval set “' + state.currentSet.name + '” and all its item entries?')) return;
      try {
        await fetchEval('DELETE', '/sets/' + encodeURIComponent(state.currentSetId));
        state.currentSetId = ''; state.currentSet = null;
        await loadEvalSets();
      } catch (err) { setEvalStatus(err.message, true); }
    });
    $('#evalQ').addEventListener('input', (ev) => { state.evalFilters.q = ev.target.value; renderEvalItems(); });
    $('#evalCatFilter').addEventListener('change', (ev) => { state.evalFilters.category = ev.target.value; renderEvalItems(); });
    $('#evalLangFilter').addEventListener('change', (ev) => { state.evalFilters.lang = ev.target.value; renderEvalItems(); });

    $('#importEvalBtn').addEventListener('click', () => $('#importEvalFile').click());
    $('#importEvalFile').addEventListener('change', async (ev) => {
      const file = ev.target.files && ev.target.files[0];
      ev.target.value = '';
      if (!file || !state.currentSetId) return;
      try {
        const parsed = JSON.parse(await file.text());
        const items = Array.isArray(parsed) ? parsed : (parsed.pages || parsed.items);
        if (!Array.isArray(items)) throw new Error('JSON must contain a pages or items array (with reference_text inline).');
        setEvalStatus('Importing ' + items.length + ' items…', false);
        const r = await fetchEval('POST', '/sets/' + encodeURIComponent(state.currentSetId) + '/import', { items, replace: true });
        state.currentSet = r.set;
        await loadCurrentSet();
        setEvalStatus('Import finished: ' + r.created + ' created, ' + r.updated + ' updated, ' + r.skipped + ' skipped.', false);
      } catch (err) { setEvalStatus('Import failed: ' + err.message, true); }
    });

    $('#eiSaveBtn').addEventListener('click', saveItemEditor);
    $('#eiCancelBtn').addEventListener('click', closeItemEditor);
    $('#eiCloseBtn').addEventListener('click', closeItemEditor);
    $('#evalItemModal').addEventListener('click', (ev) => { if (ev.target === $('#evalItemModal')) closeItemEditor(); });
    $('#quickAddModal').addEventListener('click', (ev) => { if (ev.target === $('#quickAddModal')) $('#quickAddModal').hidden = true; });
    $('#qaCancelBtn').addEventListener('click', () => { $('#quickAddModal').hidden = true; });
    $('#qaSubmitBtn').addEventListener('click', submitQuickAdd);
    $('#eiReimportBtn').addEventListener('click', async () => {
      const item = state.editingItem; if (!item) return;
      $('#eiReimportBtn').disabled = true;
      try {
        const r = await fetchEval('POST', '/sets/' + encodeURIComponent(state.currentSetId) + '/items/' + encodeURIComponent(item.item_id) + '/reimport', {});
        $('#eiRefText').value = r.item.reference_text || '';
        $('#eiRefSource').value = r.item.reference_source || '';
        item.reference_text = r.item.reference_text; item.reference_source = r.item.reference_source;
        const idx = state.currentSet.items.findIndex((x) => x.item_id === item.item_id);
        if (idx >= 0) state.currentSet.items[idx] = Object.assign({}, item, r.item);
        renderCurrentSet();
        $('#eiStatus').textContent = 'Loaded stored text into reference.';
      } catch (err) { $('#eiStatus').textContent = err.message; }
      finally { $('#eiReimportBtn').disabled = false; }
    });
    $('#eiRefreshImgBtn').addEventListener('click', async () => {
      const item = state.editingItem; if (!item) return;
      $('#eiStatus').textContent = 'Rendering page image…';
      try {
        const r = await fetchEval('PATCH', '/sets/' + encodeURIComponent(state.currentSetId) + '/items/' + encodeURIComponent(item.item_id), { refresh_image: true });
        state.editingItem = r.item;
        const idx = state.currentSet.items.findIndex((x) => x.item_id === item.item_id);
        if (idx >= 0) state.currentSet.items[idx] = r.item;
        renderCurrentSet();
        openItemEditor(r.item);
        $('#eiStatus').textContent = r.item.image_url ? 'Image updated.' : 'Could not render image (no local PDF?).';
      } catch (err) { $('#eiStatus').textContent = err.message; }
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
