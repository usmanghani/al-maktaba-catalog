/* Book reader: continuous scroll over original page scans with typeset text.
   /read?lang=&id=&page=          signed-in reading
   /share/<slug>/read/<item>      reading a shared item without an account   */
(function () {
  'use strict';

  const { make, setLang, api, copyText, renderBlocks, dirFor } = window.MaktabaUI;
  const $ = (id) => document.getElementById(id);
  const params = new URLSearchParams(window.location.search);
  const shared = window.location.pathname.match(/(?:^|\/)share\/([\w-]+)\/read\/(\d+)/);
  const embedded = window.parent !== window && params.get('embed') === '1';
  const lang = params.get('lang') || 'ur';
  const bookId = params.get('id') || '';
  const ZOOM = [0.5, 0.65, 0.8, 1, 1.25, 1.5, 2, 2.5];
  const FONT = [0.85, 1, 1.15, 1.3, 1.5, 1.75, 2];
  const pages = $('pages');

  let info = null;
  let first = 1;
  let last = 1;
  let current = 1;
  let mode = 'scan';
  let zoom = stored('zoom', 3, ZOOM.length);
  let font = stored('font', 1, FONT.length);
  let sessionId = params.get('session') || '';
  const textCache = new Map();

  function stored(name, fallback, size) {
    const value = parseInt(localStorage.getItem('maktaba:reader:' + name), 10);
    return value >= 0 && value < size ? value : fallback;
  }

  function endpoint(action, extra) {
    const query = new URLSearchParams(extra || {});
    if (shared) return '/api/public/sessions/' + shared[1] + '/items/' + shared[2] + '/' + action + '?' + query;
    query.set('lang', lang);
    query.set('id', bookId);
    return { info: '/api/reader/info', page: '/api/reader', image: '/api/page-image', search: '/api/reader/search' }[action] + '?' + query;
  }

  function toast(text) {
    $('toast').textContent = text;
    $('toast').classList.add('show');
    clearTimeout(toast.timer);
    toast.timer = setTimeout(function () { $('toast').classList.remove('show'); }, 2600);
  }

  /* ---------- Opening ---------- */

  async function open() {
    try {
      info = await api(endpoint('info'));
    } catch (err) {
      return openFailed(err);
    }
    const book = info.book;
    first = info.first_page;
    last = info.last_page;
    document.title = (book.title || 'Book') + ' · Al-Maktaba';
    for (const [node, text] of [[$('bookTitle'), book.title || 'Untitled'], [$('bookAuthor'), book.author || '']]) {
      node.textContent = text;
      setLang(node, text, book.lang);
      node.dir = 'auto';
    }
    const wide = window.matchMedia('(min-width: 900px)').matches;
    const saved = localStorage.getItem('maktaba:reader:mode');
    mode = !info.image_available ? 'text' : (saved === 'both' && !wide ? 'scan' : saved || 'scan');
    $('modes').hidden = !info.image_available;
    $('footer').hidden = last === first;
    $('scrubber').min = $('pageInput').min = first;
    $('scrubber').max = $('pageInput').max = last;
    $('pageTotal').textContent = '/ ' + last.toLocaleString();
    if (!shared) {
      $('addButton').hidden = false;
      buildMenu(book);
    }
    buildPages();
    applyMode();
    const wanted = parseInt(params.get('page'), 10) || (shared ? first : parseInt(localStorage.getItem(progressKey()), 10)) || first;
    goTo(wanted);
    update();
    pages.focus({ preventScroll: true });
  }

  function openFailed(err) {
    $('bookTitle').textContent = 'Reader';
    const box = pages.appendChild(make('div', 'rd-message'));
    if (err.status === 401) {
      box.appendChild(make('h2', '', 'Sign in to read this book'));
      const link = box.appendChild(make('a', 'btn primary', 'Sign in'));
      link.href = '/?next=' + encodeURIComponent(window.location.pathname + window.location.search);
      link.target = '_top';
      return;
    }
    box.appendChild(make('h2', '', err.status === 404 ? 'This book isn’t available to read here' : 'The book could not be opened'));
    box.appendChild(make('p', '', err.status === 404 ? 'It may have been removed, or it is no longer shared.' : err.message));
    const retry = box.appendChild(make('button', 'btn ghost', 'Try again'));
    retry.addEventListener('click', function () { window.location.reload(); });
  }

  function progressKey() {
    return 'maktaba:page:' + lang + ':' + bookId;
  }

  /* ---------- Pages ---------- */

  const observer = new IntersectionObserver(function (entries) {
    for (const entry of entries) {
      const page = entry.target;
      page.near = entry.isIntersecting;
      if (page.near) {
        // Wait briefly so scrubbing across a long book does not request every page passed.
        setTimeout(function () { if (page.near) fill(page); }, 120);
      } else {
        const img = page.scan.querySelector('img');
        if (img) img.remove();
      }
    }
  }, { root: pages, rootMargin: '1400px 0px' });

  function buildPages() {
    const fragment = document.createDocumentFragment();
    for (let n = first; n <= last; n += 1) {
      const page = make('section', 'pg');
      page.number = n;
      page.setAttribute('aria-label', 'Page ' + n);
      page.scan = page.appendChild(make('div', 'pg-scan'));
      page.scan.style.aspectRatio = '1 / ' + (info.aspects[n - 1] || 1.414);
      page.text = page.appendChild(make('div', 'pg-text'));
      page.appendChild(make('div', 'pg-num', String(n)));
      fragment.appendChild(page);
    }
    pages.replaceChildren(fragment);
    for (const page of pages.children) {
      observer.observe(page);
      heights.observe(page);
    }
  }

  /* Pages change height as text, scans and fonts arrive. Keep the page being
     read in place when something above it grows or shrinks. */
  let relayout = false;
  const heights = new ResizeObserver(function (entries) {
    let shift = 0;
    for (const entry of entries) {
      const page = entry.target;
      const height = page.offsetHeight;
      if (page.height && page.number < current) shift += height - page.height;
      page.height = height;
    }
    if (relayout) {
      relayout = false;
      goTo(current);
    } else if (shift) {
      pages.scrollTop += shift;
    }
  });

  function pageAt(n) {
    return pages.children[n - first];
  }

  function fill(page) {
    if (mode !== 'text' || page.classList.contains('no-text')) showScan(page);
    if (mode !== 'scan' || page.classList.contains('no-scan')) showText(page);
  }

  function showScan(page) {
    if (!info.image_available || page.scan.querySelector('img') || page.classList.contains('no-scan')) return;
    const img = make('img');
    img.alt = 'Original page ' + page.number;
    img.decoding = 'async';
    img.addEventListener('load', function () {
      page.scan.style.aspectRatio = img.naturalWidth + ' / ' + img.naturalHeight;
      img.classList.add('ready');
    });
    img.addEventListener('error', function () {
      if (!page.near) return;
      img.remove();
      page.classList.add('no-scan');
      showText(page);
    });
    img.src = endpoint('image', { page: page.number });
    page.scan.replaceChildren(img);
  }

  function loadText(n) {
    if (!textCache.has(n)) {
      const request = api(endpoint('page', { page: n }));
      request.catch(function () { textCache.delete(n); });
      textCache.set(n, request);
    }
    return textCache.get(n);
  }

  async function showText(page) {
    if (page.text.dataset.state) return;
    page.text.dataset.state = 'loading';
    page.text.replaceChildren(make('p', 'pg-note loading', 'Preparing the text of page ' + page.number + '…'));
    try {
      renderText(page, await loadText(page.number));
      page.text.dataset.state = 'ready';
    } catch (err) {
      const note = make('p', 'pg-note', 'The text could not be loaded. ' + err.message + ' ');
      const retry = note.appendChild(make('button', 'link-btn', 'Try again'));
      retry.addEventListener('click', function () { delete page.text.dataset.state; showText(page); });
      page.text.replaceChildren(note);
    }
  }

  function renderText(page, data) {
    const out = [];
    page.classList.toggle('no-text', !data.text_ok);
    if (data.text_ok) {
      if (data.text_source === 'archive.org OCR') {
        out.push(make('p', 'pg-note', 'Machine-read text from archive.org. It can contain mistakes; check the original page.'));
      }
    } else {
      const blank = data.text_quality === 'blank_page';
      out.push(make('p', 'pg-note', blank ? 'This page is blank.'
        : info.image_available ? 'There is no reliable text for this page. Read the original instead.' : 'There is no readable text for this page.'));
      if (page.near) showScan(page);
    }
    if (data.can_transcribe && !shared) {
      const button = make('button', 'btn ghost small', data.text_ok ? 'Make a cleaner transcription' : 'Transcribe this page');
      button.type = 'button';
      button.addEventListener('click', function () { transcribe(page, button); });
      out.push(button);
    }
    // Warnings come first: a reader should know the text is unreliable before reading it.
    if (data.text_ok) out.push(renderBlocks(data.blocks, data.book.lang));
    if (data.text_source === 'Page OCR') {
      out.push(make('p', 'pg-note', 'Read from the page image by a model. Check names and quotations against the original.'));
    }
    page.text.replaceChildren(...out);
  }

  async function transcribe(page, button) {
    button.disabled = true;
    button.textContent = 'Transcribing… this can take a minute';
    try {
      const data = await api('/api/reader/transcribe', { method: 'POST', body: { lang: lang, id: bookId, page: page.number } });
      textCache.set(page.number, Promise.resolve(data));
      renderText(page, data);
    } catch (err) {
      button.disabled = false;
      button.textContent = 'Transcribe this page';
      toast(err.message);
    }
  }

  /* ---------- View mode and size ---------- */

  function applyMode() {
    relayout = true;
    pages.dataset.mode = mode;
    pages.style.setProperty('--zoom', ZOOM[zoom]);
    pages.style.setProperty('--font', FONT[font]);
    for (const button of $('modes').children) button.setAttribute('aria-pressed', String(button.dataset.mode === mode));
    for (const page of pages.children) if (page.near) fill(page);
  }

  function setMode(next) {
    if (next === mode) return;
    const keep = current;
    mode = next;
    localStorage.setItem('maktaba:reader:mode', mode);
    applyMode();
    goTo(keep);
  }

  function resize(step) {
    const keep = current;
    if (mode !== 'text') zoom = Math.min(ZOOM.length - 1, Math.max(0, zoom + step));
    if (mode !== 'scan') font = Math.min(FONT.length - 1, Math.max(0, font + step));
    localStorage.setItem('maktaba:reader:zoom', zoom);
    localStorage.setItem('maktaba:reader:font', font);
    applyMode();
    goTo(keep);
  }

  /* ---------- Position ---------- */

  function goTo(n) {
    const target = Math.min(last, Math.max(first, n));
    const page = pageAt(target);
    if (page) pages.scrollTop = page.offsetTop - pages.offsetTop - 8;
    current = target;
  }

  function locate() {
    const line = pages.scrollTop + pages.offsetTop + pages.clientHeight * 0.35;
    let low = 0;
    let high = pages.children.length - 1;
    while (low < high) {
      const mid = (low + high + 1) >> 1;
      if (pages.children[mid].offsetTop <= line) low = mid; else high = mid - 1;
    }
    return low + first;
  }

  function update() {
    current = locate();
    if (document.activeElement !== $('pageInput')) $('pageInput').value = current;
    $('scrubber').value = current;
    $('prevPage').disabled = current <= first;
    $('nextPage').disabled = current >= last;
    clearTimeout(update.timer);
    update.timer = setTimeout(function () {
      const url = new URL(window.location.href);
      url.searchParams.set('page', current);
      window.history.replaceState(window.history.state, '', url);
      if (!shared) localStorage.setItem(progressKey(), current);
    }, 300);
  }

  let frame = 0;
  pages.addEventListener('scroll', function () {
    if (!frame) frame = requestAnimationFrame(function () { frame = 0; if (info) update(); });
  }, { passive: true });

  /* ---------- Search ---------- */

  function toggleSearch(show) {
    const visible = show === undefined ? $('searchPanel').hidden : show;
    $('searchPanel').hidden = !visible;
    $('searchToggle').setAttribute('aria-expanded', String(visible));
    if (visible) $('searchInput').focus(); else pages.focus({ preventScroll: true });
  }

  $('searchForm').addEventListener('submit', async function (ev) {
    ev.preventDefault();
    const query = $('searchInput').value.trim();
    if (!query || !info) return;
    $('searchResults').replaceChildren();
    $('searchStatus').textContent = 'Searching… the first search in a book can take a little longer.';
    try {
      const found = await api(endpoint('search', { q: query }));
      $('searchStatus').textContent = found.total
        ? 'Found on ' + found.total + (found.total === 1 ? ' page' : ' pages') + (found.total > found.matches.length ? ', showing the first ' + found.matches.length : '')
        : 'No pages contain “' + query + '”. Scanned pages that haven’t been transcribed can’t be searched.';
      for (const match of found.matches) {
        const button = $('searchResults').appendChild(make('li')).appendChild(make('button'));
        button.type = 'button';
        button.appendChild(make('span', 'page-label', 'Page ' + match.page));
        const snippet = button.appendChild(make('span', 'snippet'));
        snippet.lang = info.book.lang;
        snippet.dir = dirFor(info.book.lang);
        match.snippet.split(/⟦(.*?)⟧/).forEach(function (part, i) {
          snippet.append(i % 2 ? make('mark', '', part) : part);
        });
        button.addEventListener('click', function () {
          goTo(match.page);
          if (window.matchMedia('(max-width: 899px)').matches) toggleSearch(false);
        });
      }
    } catch (err) {
      $('searchStatus').textContent = err.message;
    }
  });

  /* ---------- Collections and menu ---------- */

  function selectionInText() {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed) return null;
    const start = selection.getRangeAt(0).startContainer;
    const page = (start.nodeType === 1 ? start : start.parentElement).closest('.pg');
    const text = selection.toString().trim();
    return page && text ? { page: page.number, text: text } : null;
  }

  document.addEventListener('selectionchange', function () {
    $('addButton').textContent = selectionInText() ? 'Add selection' : 'Add page';
  });
  // Keep the selection when the button is pressed.
  $('addButton').addEventListener('mousedown', function (ev) { ev.preventDefault(); });

  $('addButton').addEventListener('click', async function () {
    if (!info) return;
    const selected = selectionInText();
    const page = selected ? selected.page : current;
    $('addButton').disabled = true;
    try {
      if (!sessionId) sessionId = await pickCollection();
      if (!sessionId) return;
      const data = selected ? null : await loadText(page);
      await api('/api/sessions/' + encodeURIComponent(sessionId) + '/items', {
        method: 'POST',
        body: {
          kind: 'excerpt', lang: info.book.lang, book_id: bookId, title: info.book.title, author: info.book.author || '',
          page_start: page, page_end: page, text: selected ? selected.text.slice(0, 12000) : data.text.slice(0, 12000)
        }
      });
      toast((selected ? 'Selection from page ' : 'Page ') + page + ' added to your collection');
      if (embedded) window.parent.postMessage({ type: 'collection-changed', session: sessionId }, window.location.origin);
    } catch (err) {
      toast('Could not add it: ' + err.message);
    } finally {
      $('addButton').disabled = false;
    }
  });

  async function pickCollection() {
    const list = (await api('/api/sessions')).sessions;
    const dialog = $('collectionPicker');
    return new Promise(function (resolve) {
      const choose = function (id) { dialog.close(); resolve(id); };
      const create = make('button', 'picker-row', '+ New collection');
      create.addEventListener('click', async function () {
        const made = await api('/api/sessions', { method: 'POST', body: { title: info.book.title, language: info.book.lang } });
        choose(made.session.id);
      });
      $('pickerList').replaceChildren(create, ...list.map(function (session) {
        const row = make('button', 'picker-row', session.title);
        row.dir = 'auto';
        row.addEventListener('click', function () { choose(session.id); });
        return row;
      }));
      dialog.addEventListener('close', function () { resolve(''); }, { once: true });
      dialog.showModal();
    });
  }

  function buildMenu(book) {
    const link = function (label, href, download) {
      const a = make('a', '', label);
      a.href = href;
      if (download) a.setAttribute('download', ''); else { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
      return a;
    };
    const base = '/api/download?' + new URLSearchParams({ lang: lang, id: bookId });
    const copy = make('button', '', 'Copy link to this page');
    copy.type = 'button';
    copy.addEventListener('click', async function () {
      const url = window.location.origin + '/read?' + new URLSearchParams({ lang: lang, id: bookId, page: current });
      toast(await copyText(url) ? 'Link copied. Readers need to sign in to open it.' : 'Could not copy the link');
    });
    const items = [copy];
    if (embedded) items.push(link('Open in a new tab', '/read?' + new URLSearchParams({ lang: lang, id: bookId })));
    if (info.image_available) items.push(link(info.searchable_pdf ? 'Download original PDF' : 'Download PDF', base + '&format=pdf'));
    if (info.searchable_pdf) items.push(link('Download searchable PDF (clean copy)', base + '&format=searchable_pdf'));
    items.push(link('Download EPUB', base + '&format=epub', true));
    if (/^https?:/.test(book.source_page || '')) items.push(link('View original source', book.source_page));
    $('menuList').replaceChildren(...items);
    $('moreMenu').hidden = false;
  }

  document.addEventListener('click', function (ev) {
    const menu = $('moreMenu');
    if (menu.open && (!menu.contains(ev.target) || ev.target.closest('.menu-list'))) menu.open = false;
  });

  /* ---------- Controls ---------- */

  function close() {
    if (embedded) window.parent.postMessage({ type: 'reader-close' }, window.location.origin);
    else window.location.href = $('backLink').href;
  }

  if (shared) $('backLink').href = '/share/' + shared[1];
  $('backLink').addEventListener('click', function (ev) { ev.preventDefault(); close(); });
  $('modes').addEventListener('click', function (ev) { if (ev.target.dataset.mode) setMode(ev.target.dataset.mode); });
  $('smaller').addEventListener('click', function () { resize(-1); });
  $('larger').addEventListener('click', function () { resize(1); });
  $('searchToggle').addEventListener('click', function () { toggleSearch(); });
  $('prevPage').addEventListener('click', function () { goTo(current - 1); });
  $('nextPage').addEventListener('click', function () { goTo(current + 1); });
  $('scrubber').addEventListener('input', function () { $('pageInput').value = this.value; });
  $('scrubber').addEventListener('change', function () { goTo(Number(this.value)); });
  $('pageInput').addEventListener('change', function () { goTo(parseInt(this.value, 10) || current); });

  document.addEventListener('keydown', function (ev) {
    if (ev.target.closest('input, dialog') || ev.ctrlKey || ev.metaKey || ev.altKey || !info) {
      if (ev.key === 'Escape' && ev.target.closest('#searchPanel')) toggleSearch(false);
      return;
    }
    const forward = info.rtl ? 'ArrowLeft' : 'ArrowRight';
    const back = info.rtl ? 'ArrowRight' : 'ArrowLeft';
    if (ev.key === forward) goTo(current + 1);
    else if (ev.key === back) goTo(current - 1);
    else if (ev.key === '+' || ev.key === '=') resize(1);
    else if (ev.key === '-') resize(-1);
    else if (ev.key === '/') toggleSearch(true);
    else if (ev.key === 'Escape') { if (!$('searchPanel').hidden) toggleSearch(false); else close(); }
    else return;
    ev.preventDefault();
  });

  open();
})();
