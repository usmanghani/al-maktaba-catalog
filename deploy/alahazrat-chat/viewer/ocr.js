(() => {
  const state = { data: null, filtered: [], page: 1, perPage: 50, expanded: new Map(), selected: new Map() };
  const $ = (s) => document.querySelector(s);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const fmt = (n) => Number(n || 0).toLocaleString();
  const langLabel = { ur: 'Urdu', ar: 'Arabic', en: 'English', hi: 'Hindi' };
  const srcLabel = (s) => ({ vlm_ocr: 'OCR', pdftotext: 'PDF text', '': 'No text' }[s] || s);
  const statusOf = (b) => b.present_pages <= 0 ? 'none' : (b.page_count > 0 && b.present_pages >= b.page_count ? 'complete' : 'partial');

  function renderStats() {
    const t = state.data.totals || {};
    const items = [
      ['Books', fmt(t.books)], ['Books in OCR library', fmt(t.books_in_library)],
      ['Pages with text', fmt(t.text_pages) + ' / ' + fmt(t.total_pages)],
      ['Complete books', fmt(t.complete_books)], ['Partial books', fmt(t.partial_books)], ['Not OCR’d', fmt(t.none_books)],
    ];
    const box = $('#stats'); box.innerHTML = '';
    for (const [label, value] of items) {
      const c = el('div', 'stat'); c.append(el('div', 'n', value), el('div', 'l', label)); box.append(c);
    }
    $('#updated').textContent = state.data.generated_at ? 'Updated ' + state.data.generated_at.replace('T', ' ').replace('Z', ' UTC') : '';
  }

  function populateLanguages() {
    const sel = $('#lang'); const langs = {};
    for (const b of state.data.books) if (b.lang) langs[b.lang] = (langs[b.lang] || 0) + 1;
    const ordered = Object.keys(langs).sort((a, b) => (langs[b] - langs[a]) || a.localeCompare(b));
    for (const l of ordered) {
      const o = document.createElement('option'); o.value = l; o.textContent = (langLabel[l] || l) + ' (' + langs[l] + ')'; sel.append(o);
    }
  }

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
    return chars === null || chars === undefined ? 'not processed / no text row' : (chars > 0 ? fmt(chars) + ' characters of OCR text' : 'processed — page is blank');
  }

  function closePagePanel() {
    const panel = $('#pagePanel'), backdrop = $('#pageBackdrop'), frame = $('#pageFrame');
    if (!panel || !backdrop) return;
    panel.hidden = true; backdrop.hidden = true;
    if (frame) { frame.src = 'about:blank'; frame.hidden = true; }
    document.body.classList.remove('panel-open');
  }

  function openPagePanel(b, page, chars) {
    const panel = $('#pagePanel'), backdrop = $('#pageBackdrop'), frame = $('#pageFrame'), noPdf = $('#pageNoPdf');
    if (!panel || !backdrop) return;
    const viewUrl = b.searchable_pdf_url || b.pdf_url || '';
    $('#pageTitle').textContent = (b.title || b.id) + ' — page ' + page;
    $('#pageMeta').textContent = (b.lang ? (langLabel[b.lang] || b.lang) + ' · ' : '') + b.id + ' · ' + pageStatusText(chars)
      + (b.searchable_pdf_url ? ' · searchable copy' : '');
    const links = $('#pageLinks'); if (links) links.innerHTML = '';
    if (links) {
      if (b.searchable_pdf_url) {
        const a = el('a', '', 'Open searchable PDF'); a.href = b.searchable_pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
      }
      if (b.pdf_url) {
        const a = el('a', '', 'Open original PDF (untouched)'); a.href = b.pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; links.append(a);
      }
    }
    if (viewUrl) {
      frame.hidden = false; noPdf.hidden = true;
      frame.src = viewUrl + '#page=' + page + '&view=FitH';
      frame.title = (b.title || b.id) + ' — page ' + page;
    } else {
      frame.hidden = true; frame.src = 'about:blank'; noPdf.hidden = false;
      noPdf.textContent = 'No local PDF is available for this book, so the page cannot be displayed here.';
    }
    panel.hidden = false; backdrop.hidden = false;
    document.body.classList.add('panel-open');
    $('#pageClose').focus();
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
    const label = b.page_count ? (fmt(b.text_pages) + ' text pages / ' + fmt(b.page_count) + ' (' + (b.present_pages > 0 ? Math.round(b.present_pages / b.page_count * 100) : 0) + '% processed, ' + pct + '% text)') : 'Page count unknown';
    right.append(prog, el('div', 'progress-label', label));
    const actions = el('div', 'actions');
    const pgBtn = el('button', 'link', state.expanded.has(b.id) ? 'Hide pages' : 'View pages');
    pgBtn.type = 'button';
    pgBtn.addEventListener('click', () => {
      if (state.expanded.has(b.id)) { state.expanded.delete(b.id); renderList(); }
      else { state.expanded.set(b.id, true); renderList(); }
    });
    actions.append(pgBtn);
    if (b.searchable_pdf_url) {
      const a = el('a', '', 'Searchable PDF'); a.href = b.searchable_pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; actions.append(a);
    }
    if (b.pdf_url) {
      const a = el('a', '', 'Original PDF'); a.href = b.pdf_url; a.target = '_blank'; a.rel = 'noreferrer'; actions.append(a);
    }
    const root = el('a', '', 'Root page'); root.href = 'https://www.alahazratnetwork.org/?p=' + encodeURIComponent(b.wp_id); root.target = '_blank'; root.rel = 'noreferrer'; actions.append(root);
    right.append(actions);

    top.append(left, right); card.append(top);
    if (state.expanded.has(b.id)) {
      const pages = el('div', 'pages');
      const detail = el('div', 'page-detail', 'Click a page number to see its text status.');
      b._detail = detail;
      detail.textContent = 'Click a page number to open it in the page viewer.';
      pages.append(pageGrid(b), detail);
      card.append(pages);
      const sel = state.selected.get(b.id);
      if (sel) {
        const idx = sel - 1;
        const marked = card.querySelectorAll('.pg')[idx]; if (marked) marked.classList.add('selected');
      }
    }
    return card;
  }

  function renderList() {
    const list = $('#list'); list.innerHTML = '';
    const total = state.filtered.length;
    const pages = Math.max(1, Math.ceil(total / state.perPage));
    if (state.page > pages) state.page = pages;
    const start = (state.page - 1) * state.perPage;
    const slice = state.filtered.slice(start, start + state.perPage);
    if (!slice.length) { list.append(el('div', 'empty', 'No books match these filters.')); }
    for (const b of slice) list.append(bookNode(b));
    const pager = $('#pager'); pager.innerHTML = '';
    if (pages > 1) {
      const prev = el('button', '', '← Prev'); prev.disabled = state.page <= 1; prev.addEventListener('click', () => { state.page--; renderList(); window.scrollTo({top: 0}); });
      const next = el('button', '', 'Next →'); next.disabled = state.page >= pages; next.addEventListener('click', () => { state.page++; renderList(); window.scrollTo({top: 0}); });
      pager.append(prev, el('span', '', 'Page ' + state.page + ' of ' + pages + ' · ' + fmt(total) + ' books'), next);
    }
  }

  async function start() {
    try {
      const res = await fetch('ocr-data.json', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      state.data = await res.json();
      renderStats(); populateLanguages();
      for (const id of ['q', 'lang', 'status', 'source', 'sort']) {
        const node = document.getElementById(id); node.addEventListener('input', applyFilters); node.addEventListener('change', applyFilters);
      }
      $('#pageClose').addEventListener('click', closePagePanel);
      $('#pageBackdrop').addEventListener('click', closePagePanel);
      document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closePagePanel(); });
      applyFilters();
    } catch (e) {
      document.querySelector('#list').append(el('div', 'empty', 'Could not load OCR data: ' + e.message));
    }
  }
  start();
})();
