/* Helpers shared by the assistant, the reader and shared pages.
   All content is built with DOM APIs; nothing from the server is parsed as HTML. */
window.MaktabaUI = (function () {
  'use strict';

  const RTL = ['ar', 'ur'];

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function dirFor(lang) {
    return RTL.indexOf(lang) !== -1 ? 'rtl' : 'ltr';
  }

  function scriptLang(text) {
    return /[ٹڈڑںےہھگچپژ]/.test(text) ? 'ur' : 'ar';
  }

  /* Tag Arabic-script text so it gets Nastaleeq (Urdu) or Naskh (Arabic).
     `hint` is the language of the surrounding text, for names that fit both. */
  function setLang(node, text, hint) {
    const script = (text.match(/[\u0600-\u06ff]/g) || []).length;
    if (script * 2 > (text.match(/\p{L}/gu) || []).length) node.lang = hint === 'ur' || hint === 'ar' ? hint : scriptLang(text);
    return node;
  }

  /* dir="auto" ignores children that set their own direction, so containers need it spelled out. */
  function textDir(text) {
    const strong = text.match(/\p{L}/u);
    return strong && /[\u0590-\u08ff]/.test(strong[0]) ? 'rtl' : 'ltr';
  }

  async function api(path, options) {
    const opts = Object.assign({ credentials: 'same-origin' }, options || {});
    opts.headers = Object.assign({ Accept: 'application/json' }, opts.headers);
    if (opts.body && typeof opts.body !== 'string') {
      opts.body = JSON.stringify(opts.body);
      opts.headers['Content-Type'] = 'application/json';
    }
    let res;
    try {
      res = await fetch(path, opts);
    } catch (err) {
      if (err.name === 'AbortError') throw err;
      throw new Error('Network error. Check your connection and try again.');
    }
    const data = await res.json().catch(function () { return {}; });
    if (!res.ok) {
      const error = new Error(data.error || data.message || 'Request failed (' + res.status + ')');
      error.status = res.status;
      throw error;
    }
    return data;
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      const area = make('textarea');
      area.value = text;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand('copy');
      area.remove();
      return ok;
    }
  }

  /* ---------- Markdown (assistant replies) ---------- */

  function safeLink(href) {
    try {
      const url = new URL(href, window.location.origin);
      if (url.origin === window.location.origin) return { href: url.pathname + url.search + url.hash, external: false };
      if (url.protocol === 'https:' || url.protocol === 'http:') return { href: url.href, external: true };
    } catch (_) { /* not a URL */ }
    return null;
  }

  const INLINE = /\*\*(.+?)\*\*|`([^`]+)`|\[([^\]]+)\]\(([^()\s]+)\)|\*([^*\s][^*]*)\*|(https?:\/\/[^\s<>()\]]+)/g;

  function inline(parent, text) {
    let last = 0;
    for (const m of text.matchAll(INLINE)) {
      if (m.index > last) parent.append(text.slice(last, m.index));
      last = m.index + m[0].length;
      if (m[1]) inline(parent.appendChild(make('strong')), m[1]);
      else if (m[2]) parent.appendChild(make('code', '', m[2]));
      else if (m[5]) inline(parent.appendChild(make('em')), m[5]);
      else {
        const link = safeLink(m[4] || m[6]);
        if (!link) { parent.append(m[3] || m[0]); continue; }
        const a = make('a');
        a.href = link.href;
        if (link.external) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
        if (m[3]) inline(a, m[3]); else a.textContent = m[6];
        parent.appendChild(a);
      }
    }
    if (last < text.length) parent.append(text.slice(last));
  }

  function renderMarkdown(source) {
    const out = document.createDocumentFragment();
    const lines = String(source || '').replace(/\r/g, '').split('\n');
    const lang = scriptLang(String(source || ''));
    const block = function (tag, text, className) {
      const node = setLang(make(tag, className), text, lang);
      node.dir = 'auto';
      inline(node, text);
      return node;
    };
    const cells = function (line) {
      return line.trim().replace(/^\||\|$/g, '').split('|').map(function (c) { return c.trim(); });
    };
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim()) { i += 1; continue; }
      if (/^\s*```/.test(line)) {
        const code = [];
        i += 1;
        while (i < lines.length && !/^\s*```/.test(lines[i])) { code.push(lines[i]); i += 1; }
        i += 1;
        out.appendChild(make('pre')).appendChild(make('code', '', code.join('\n')));
        continue;
      }
      const heading = line.match(/^(#{1,6})\s+(.*)$/);
      if (heading) { out.appendChild(block(heading[1].length < 3 ? 'h3' : 'h4', heading[2])); i += 1; continue; }
      if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { out.appendChild(make('hr')); i += 1; continue; }
      if (line.indexOf('|') !== -1 && /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1] || '')) {
        const wrap = out.appendChild(make('div', 'md-table'));
        const table = wrap.appendChild(make('table'));
        table.dir = textDir(line);
        const head = table.appendChild(make('thead')).appendChild(make('tr'));
        cells(line).forEach(function (c) { head.appendChild(block('th', c)); });
        const body = table.appendChild(make('tbody'));
        i += 2;
        while (i < lines.length && lines[i].indexOf('|') !== -1) {
          const row = body.appendChild(make('tr'));
          cells(lines[i]).forEach(function (c) { row.appendChild(block('td', c)); });
          i += 1;
        }
        continue;
      }
      const item = /^(\s*)([-*•]|\d+[.)])\s+(.*)$/;
      if (item.test(line)) {
        const stack = [];
        while (i < lines.length) {
          const m = lines[i].match(item);
          if (!m) {
            if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && stack.length) {
              const li = stack[stack.length - 1].list.lastElementChild;
              li.append(' ');
              inline(li, lines[i].trim());
              i += 1;
              continue;
            }
            if (!lines[i].trim() && item.test(lines[i + 1] || '')) { i += 1; continue; }
            break;
          }
          const depth = m[1].length;
          while (stack.length > 1 && depth < stack[stack.length - 1].depth) stack.pop();
          if (!stack.length || depth > stack[stack.length - 1].depth + 1) {
            const list = make(/\d/.test(m[2]) ? 'ol' : 'ul');
            list.dir = textDir(m[3]);
            if (/\d/.test(m[2])) list.start = parseInt(m[2], 10);
            (stack.length ? stack[stack.length - 1].list.lastElementChild : out).appendChild(list);
            stack.push({ depth: depth, list: list });
          }
          stack[stack.length - 1].list.appendChild(block('li', m[3]));
          i += 1;
        }
        continue;
      }
      if (/^\s*>/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) { quote.push(lines[i].replace(/^\s*>\s?/, '')); i += 1; }
        out.appendChild(make('blockquote')).appendChild(renderMarkdown(quote.join('\n')));
        continue;
      }
      const para = setLang(make('p'), line, lang);
      para.dir = 'auto';
      let first = true;
      while (i < lines.length && lines[i].trim() && !/^\s*(```|#{1,6}\s|>|[-*•]\s|\d+[.)]\s)/.test(lines[i])) {
        if (!first) para.appendChild(make('br'));
        inline(para, lines[i].trim());
        first = false;
        i += 1;
      }
      if (first) { inline(para, line); i += 1; }
      out.appendChild(para);
    }
    return out;
  }

  /* ---------- Typeset page text ---------- */

  function renderBlocks(blocks, lang) {
    const page = make('div', 'typeset');
    page.lang = lang;
    page.dir = dirFor(lang);
    let notes = null;
    for (const b of blocks) {
      if (b.r === 'verse') {
        const verse = page.appendChild(make('div', 'ts-verse'));
        for (const parts of b.v) {
          const line = verse.appendChild(make('p', parts.length > 1 ? 'couplet' : ''));
          for (const part of parts) line.appendChild(make('span', '', part));
        }
      } else if (b.r === 'footnote') {
        if (!notes) notes = page.appendChild(make('div', 'ts-notes'));
        notes.appendChild(make('p', '', b.t)).dir = 'auto';
      } else if (b.r === 'rule') {
        page.appendChild(make('hr'));
      } else {
        const tag = b.r === 'heading' ? (b.s === 1 ? 'h2' : 'h3') : 'p';
        page.appendChild(make(tag, 'ts-' + b.r, b.t)).dir = 'auto';
      }
    }
    return page;
  }

  return { make: make, setLang: setLang, dirFor: dirFor, api: api, copyText: copyText, renderMarkdown: renderMarkdown, renderBlocks: renderBlocks };
})();
