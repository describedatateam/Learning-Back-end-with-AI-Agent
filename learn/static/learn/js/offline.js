/* The page side of offline study (the service worker is sw.js).
 *
 * - Registers the service worker.
 * - Shows a bar while the phone is offline, and how many answers wait to be sent.
 * - Wires up "Save for offline" buttons: <button data-offline-save="/learn/paths/x/offline/" data-offline-key="x">.
 * - Shows "Saved on this phone" on pages read from the phone's copy.
 * Strings come from <script id="offline-strings" type="application/json"> in base.html.
 */
(() => {
  const T = JSON.parse(document.getElementById('offline-strings')?.textContent || '{}');
  const fill = (s, values) => String(s || '').replace(/\{(\w+)\}/g, (m, key) => values[key] ?? m);
  const bar = document.getElementById('net-bar');
  const SAVED_KEY = 'describe-saved-paths';
  let waiting = 0;
  let note = '';

  function draw() {
    if (!bar) return;
    const offline = !navigator.onLine;
    const parts = [];
    if (offline) parts.push(T.offline);
    if (waiting) parts.push(fill(waiting === 1 ? T.waitingOne : T.waiting, { n: waiting }));
    if (!offline && note) parts.push(note);
    bar.hidden = !parts.length;
    bar.classList.toggle('is-offline', offline);
    bar.querySelector('[data-text]').textContent = parts.join(' · ');
  }

  window.addEventListener('online', () => { note = ''; draw(); send({ type: 'flush' }); });
  window.addEventListener('offline', draw);

  function send(message) {
    navigator.serviceWorker?.controller?.postMessage(message);
  }

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
    navigator.serviceWorker.addEventListener('message', (event) => {
      const data = event.data || {};
      if (data.type === 'waiting') { waiting = data.count; draw(); }
      if (data.type === 'synced') {
        waiting = data.left;
        if (data.login) note = T.signIn;
        else if (data.sent) {
          note = fill(data.sent === 1 ? T.syncedOne : T.synced, { n: data.sent });
          setTimeout(() => { note = ''; draw(); }, 5000);
        }
        draw();
      }
      if (data.type === 'save-progress' || data.type === 'save-done') saveProgress(data);
    });
    navigator.serviceWorker.ready.then(() => {
      send({ type: 'count' });
      send({ type: 'words', words: { needInternet: T.needInternet } });
      if (navigator.onLine) send({ type: 'flush' });
    });
  }
  draw();

  // ---- Save a path for offline ----
  const savedPaths = () => { try { return JSON.parse(localStorage.getItem(SAVED_KEY) || '{}'); } catch (e) { return {}; } };
  const buttons = () => [...document.querySelectorAll('[data-offline-save]')];
  function label(button, text) { button.querySelector('[data-label]').textContent = text; }

  function showSaved(button) {
    const when = savedPaths()[button.dataset.offlineKey];
    const status = button.parentElement.querySelector('[data-offline-status]');
    if (when) {
      label(button, T.update);
      if (status) { status.hidden = false; status.textContent = fill(T.savedOn, { date: new Date(when).toLocaleDateString(document.documentElement.lang) }); }
    }
  }

  function saveProgress(data) {
    const button = buttons().find((b) => b.dataset.offlineKey === data.id);
    if (!button) return;
    if (data.type === 'save-progress') { label(button, fill(T.saving, { done: data.done, total: data.total })); return; }
    button.disabled = false;
    if (data.failed === data.total) { label(button, T.saveFailed); return; }
    const saved = savedPaths();
    saved[data.id] = Date.now();
    try { localStorage.setItem(SAVED_KEY, JSON.stringify(saved)); } catch (e) {}
    showSaved(button);
  }

  buttons().forEach((button) => {
    if (!('serviceWorker' in navigator)) { button.hidden = true; return; }
    showSaved(button);
    button.addEventListener('click', async () => {
      if (!navigator.onLine) { label(button, T.needOnline); return; }
      button.disabled = true;
      label(button, T.preparing);
      try {
        const list = await (await fetch(button.dataset.offlineSave, { credentials: 'same-origin' })).json();
        const worker = (await navigator.serviceWorker.ready).active;
        worker.postMessage({ type: 'save', id: button.dataset.offlineKey, pages: list.pages, assets: list.assets });
      } catch (e) {
        button.disabled = false;
        label(button, T.saveFailed);
      }
    });
  });
})();
