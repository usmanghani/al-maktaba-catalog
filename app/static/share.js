/* Actions on a shared collection page. */
(function () {
  'use strict';

  const { api, copyText } = window.MaktabaUI;
  const slug = document.body.dataset.slug;
  const status = document.getElementById('shareStatus');
  const save = document.getElementById('saveCopy');
  const link = window.location.origin + '/share/' + slug;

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
  // Returning from sign-in: say so rather than saving without a click.
  if (new URLSearchParams(window.location.search).get('save')) {
    status.textContent = 'You’re signed in. Choose “Save a copy” to add this to your collections.';
    save.focus();
  }
})();
