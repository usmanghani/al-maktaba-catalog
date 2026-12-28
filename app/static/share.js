/* Actions on a shared collection page. */
(function () {
  'use strict';

  const { api, copyText, shareBar } = window.MaktabaUI;
  const slug = document.body.dataset.slug;
  const status = document.getElementById('shareStatus');
  const save = document.getElementById('saveCopy');
  const link = window.location.origin + window.location.pathname.replace(/\/$/, '');

  document.getElementById('shareLink').addEventListener('click', async function () {
    if (navigator.share) {
      try {
        await navigator.share({ title: document.title, url: link });
        return;
      } catch (err) {
        if (err.name === 'AbortError') return;
      }
    }
    status.textContent = await copyText(link) ? 'Link copied' : link;
  });

  async function saveCopy() {
    save.disabled = true;
    status.textContent = 'Saving…';
    try {
      const data = await api('/api/shared/' + slug + '/copy', { method: 'POST' });
      window.location.href = '/?c=' + encodeURIComponent(data.session.id);
    } catch (err) {
      if (err.status === 401) {
        window.location.href = '/?next=' + encodeURIComponent('/share/' + slug + '?save=1');
        return;
      }
      save.disabled = false;
      status.textContent = err.message;
    }
  }

  save.addEventListener('click', saveCopy);
  const shareHost = document.getElementById('socialShare');
  if (shareHost && shareBar) {
    const heading = document.querySelector('.share-head h1');
    const summary = document.querySelector('.share-summary');
    shareHost.appendChild(shareBar({
      url: link,
      title: heading ? heading.textContent : document.title,
      text: summary ? summary.textContent.slice(0, 180) : '',
      onStatus: function (message) {
        status.textContent = message;
        clearTimeout(status.timer);
        status.timer = setTimeout(function () {
          if (status.textContent === message) status.textContent = '';
        }, 4500);
      }
    }));
  }
  // Returning from sign-in: say so rather than saving without a click.
  if (new URLSearchParams(window.location.search).get('save')) {
    status.textContent = 'You’re signed in. Choose “Save a copy” to add this to your collections.';
    save.focus();
  }
})();
