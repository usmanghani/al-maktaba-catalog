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

  function closePagePanel() {
    const panel = $('#pagePanel'), backdrop = $('#pageBackdrop'), frame = $('#pageFrame'), img = $('#pageImage');
    if (!panel || !backdrop) return;
    panel.hidden = true; backdrop.hidden = true;
    if (frame) { frame.src = 'about:blank'; frame.hidden = true; }
    if (img) { img.removeAttribute('src'); img.hidden = true; }
    document.body.classList.remove('panel-open');
  }

  function openPagePanel(b, page, chars) {
    const panel = $('#pagePanel'), backdrop = $('#pageBackdrop'), frame = $('#pageFrame'), img = $('#pageImage'), noPdf = $('#pageNoPdf');
    if (!panel || !backdrop) return;
    const viewUrl = b.searchable_pdf_url || b.pdf_url || '';
    $('#pageTitle').textContent = (b.title || b.id) + ' — page ' + page;
    $('#pageTitle').dir = 'auto';
    $('#pageMeta').textContent = (b.lang ? (langLabel[b.lang] || b.lang) + ' · ' : '') + b.id + ' · ' + pageStatusText(chars)
      + (b.searchable_pdf_url ? ' · searchable copy' : '');
    const links = $('#pageLinks'); clear(links);
    if (b.reader_url) {
      const a = el('a', '', 'Read in Maktaba (page ' + page + ')');
      a.href = b.reader_url + (b.reader_url.includes('?') ? '&' : '?') + 'page=' + page;
      a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
    }
    if (b.searchable_pdf_url) {
      const a = el('a', '', 'Open searchable PDF'); a.href = b.searchable_pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
    }
    if (b.pdf_url) {
      const a = el('a', '', 'Open original PDF (untouched)'); a.href = b.pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
    }

    if (SITE === 'maktaba') {
      frame.hidden = true; frame.src = 'about:blank'; noPdf.hidden = true;
      img.hidden = false;
      img.alt = (b.title || b.id) + ' page ' + page;
      img.src = '/api/page-image?lang=' + encodeURIComponent(b.lang || '') + '&id=' + encodeURIComponent(b.id) + '&page=' + page;
      img.onerror = () => {
        img.hidden = true;
        if (viewUrl) { frame.hidden = false; frame.src = viewUrl + '#page=' + page + '&view=FitH'; }
        else { noPdf.hidden = false; noPdf.textContent = 'Page image is still rendering or no PDF is cached. Try opening the reader link above.'; }
      };
    } else if (viewUrl) {
      if (img) img.hidden = true;
      frame.hidden = false; noPdf.hidden = true;
      frame.src = viewUrl + '#page=' + page + '&view=FitH';
      frame.title = (b.title || b.id) + ' — page ' + page;
    } else {
      frame.hidden = true; frame.src = 'about:blank';
      if (img) img.hidden = true;
      noPdf.hidden = false;
      noPdf.textContent = 'No local PDF is available for this book, so the page cannot be displayed here.';
    }
    const addBtn = $('#pageAddEvalBtn');
    if (addBtn) addBtn.onclick = () => openQuickAdd(b, page);
    panel.hidden = false; backdrop.hidden = false;
    document.body.classList.add('panel-open');
    $('#pageClose').focus();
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
    for (const item of items) box.append(renderEvalCard(item));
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
      document.addEventListener('keydown', (ev) => {
        if (ev.key !== 'Escape') return;
        if (!$('#quickAddModal').hidden) $('#quickAddModal').hidden = true;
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
