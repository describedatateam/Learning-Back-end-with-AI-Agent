/* Describe's service worker: study offline, send answers later.
 *
 * Served from /sw.js by learn/pwa.py, which fills in the __NAMES__ below.
 * - Pages: from the network when it answers within a few seconds, else the copy
 *   saved on this phone, else the offline page.
 * - Static files (CSS, fonts, icons, libraries): from the phone, refreshed in the background.
 * - Code runtimes (Python, TypeScript and PHP, each in a folder named with its version, Python's
 *   ready-made packages from Pyodide's CDN, and the C++ compiler from jsDelivr): kept once,
 *   never refreshed, and not dropped when the site updates, so each download happens only once.
 * - "Save for offline" (offline.js) sends a list of pages and files to store.
 * - Answers given offline (chapter quizzes and notes, flashcard ratings, browser
 *   exercise results, Lab saves, SQL practice) wait in IndexedDB and are sent,
 *   in order, as soon as the phone is online again.
 * - Signing in or out empties the saved pages and the waiting answers, so a
 *   shared phone never shows or sends one learner's work as another's.
 */
const VERSION = '__VERSION__';
const PRECACHE = __PRECACHE__;
const OFFLINE_URL = '__OFFLINE_URL__';
const STATIC_PREFIX = '__STATIC_URL__';
const DECK_URL = '__DECK_URL__';
const STATIC_CACHE = `describe-static-${VERSION}`;
const PAGE_CACHE = 'describe-pages';
const RUNTIME_CACHE = 'describe-runtimes';
// Versioned folders (ours, Pyodide's packages and the C++ compiler on jsDelivr): a new version is a new path.
const RUNTIME_PATH = /\/vendor\/(pyodide|typescript|php-wasm)-[\d.]+\/|\/vendor\/(sql-wasm|react|react-dom|babel-standalone|tailwindcss-browser)-[\d.]+(\.min)?\.(js|wasm)$|^\/pyodide\/v[\d.]+\/|^\/npm\/@yowasp\/clang@[^/]+\/gen\//;
const NETWORK_WAIT_MS = 6000;  // slow connection: show the saved copy instead of waiting longer

// Pages that must never be kept: sign-in, admin, AI generation, GitHub.
const NO_STORE = [/^\/accounts\//, /^\/admin\//, /^\/api\//, /^\/i18n\//, /^\/learn\/github\//, /^\/learn\/paths\/generate\//];

// POSTs that are kept offline and sent later, with the answer the page gets meanwhile.
const QUEUED = [
  { test: /^\/learn\/paths\/[^/]+\/chapters\/[^/]+\/$/, reply: 'page' },  // chapter quiz and notes
  { test: /^\/learn\/flashcards\/review\/$/, reply: 'deck' },
  { test: /^\/learn\/lab\/\d+\/save\/$/, reply: () => json({ saved: true, offline: true }), latest: true },
  { test: /^\/learn\/sql\/[^/]+\/done\/$/, reply: () => json({ xp: null, offline: true }) },
  { test: /^\/learn\/[^/]+\/quiz\/$/, reply: () => json({ offline: true, queued: true }) },
  { test: /^\/learn\/[^/]+\/steps\/\d+\/(done|hint)\/$/, reply: () => json({ offline: true, queued: true, xp: null }) },
  { test: /^\/learn\/[^/]+\/run\/$/, reply: webResult, only: (body) => /"results"\s*:/.test(body) },
];

const json = (data, status = 200) => new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } });

// A browser exercise already ran its tests here; answer the way the server would, without XP.
function webResult(body) {
  let results = [];
  try { results = JSON.parse(body).results || []; } catch (e) {}
  const tests = results.map((t) => ({ id: t.id, name: t.id, description: '', outcome: t.outcome, message: t.message || '' }));
  const passed = tests.filter((t) => t.outcome === 'passed').length;
  return json({ status: 'ok', tests, passed, total: tests.length, all_passed: tests.length > 0 && passed === tests.length, xp: null, offline: true });
}

// The page's words for "this needs internet", in the learner's language (sent by offline.js).
const WORDS_KEY = '/__offline-words__';
async function words(name) {
  const saved = await (await caches.open(PAGE_CACHE)).match(WORDS_KEY);
  const all = saved ? await saved.json() : {};
  return all[name] || 'You are offline. This needs internet.';
}

// ---- IndexedDB: the answers waiting to be sent ----
function db() {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open('describe-offline', 1);
    open.onupgradeneeded = () => open.result.createObjectStore('outbox', { keyPath: 'id', autoIncrement: true });
    open.onsuccess = () => resolve(open.result);
    open.onerror = () => reject(open.error);
  });
}
async function store(mode, fn) {
  const conn = await db();
  return new Promise((resolve, reject) => {
    const tx = conn.transaction('outbox', mode);
    const result = fn(tx.objectStore('outbox'));
    tx.oncomplete = () => resolve(result && 'result' in result ? result.result : undefined);
    tx.onerror = () => reject(tx.error);
  });
}
const allWaiting = () => store('readonly', (s) => s.getAll());
const removeWaiting = (id) => store('readwrite', (s) => s.delete(id));
const clearWaiting = () => store('readwrite', (s) => s.clear());
async function addWaiting(item, latest) {
  if (latest) for (const old of await allWaiting()) if (old.url === item.url) await removeWaiting(old.id);
  await store('readwrite', (s) => s.add(item));
}

async function tell(message) {
  for (const client of await self.clients.matchAll({ includeUncontrolled: true })) client.postMessage(message);
}

// ---- Install and clean up ----
self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(STATIC_CACHE).then((cache) => cache.addAll(PRECACHE.map((u) => new Request(u, { cache: 'reload' })))).then(() => self.skipWaiting()));
});
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) if (key.startsWith('describe-static-') && key !== STATIC_CACHE) await caches.delete(key);
    await self.clients.claim();
  })());
});

// ---- Requests ----
self.addEventListener('fetch', (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin === 'https://cdn.jsdelivr.net' && RUNTIME_PATH.test(url.pathname) && request.method === 'GET') { event.respondWith(runtimeFile(request)); return; }  // Python packages, the C++ compiler
  if (url.origin === 'https://cdnjs.cloudflare.com' && request.method === 'GET') { event.respondWith(staticFile(event, request)); return; }  // the code editor
  if (url.origin !== self.location.origin) return;
  if (request.method === 'POST') { event.respondWith(post(request, url)); return; }
  if (request.method !== 'GET') return;
  if (url.pathname.startsWith(STATIC_PREFIX) && RUNTIME_PATH.test(url.pathname)) { event.respondWith(runtimeFile(request)); return; }
  if (url.pathname.startsWith(STATIC_PREFIX)) { event.respondWith(staticFile(event, request)); return; }
  if (request.mode === 'navigate') event.respondWith(page(event, request, url));
});

async function staticFile(event, request) {
  const cache = await caches.open(STATIC_CACHE);
  const saved = await cache.match(request, { ignoreSearch: true }) || await (await caches.open(PAGE_CACHE)).match(request, { ignoreSearch: true });
  const fresh = fetch(request).then((response) => {
    if (response.ok || response.type === 'opaque') cache.put(request, response.clone());
    return response;
  });
  if (saved) { event.waitUntil(fresh.catch(() => {})); return saved; }
  return fresh;
}

async function runtimeFile(request) {
  const cache = await caches.open(RUNTIME_CACHE);
  const saved = await cache.match(request, { ignoreSearch: true });
  if (saved) return saved;
  const response = await fetch(request);
  if (response.ok) await cache.put(request, response.clone());
  return response;
}

function keepable(url) {
  return !NO_STORE.some((re) => re.test(url.pathname));
}

async function page(event, request, url) {
  const cache = await caches.open(PAGE_CACHE);
  const network = fetch(request).then(async (response) => {
    const type = response.headers.get('Content-Type') || '';
    if (response.ok && !response.redirected && type.includes('text/html') && keepable(url)) {
      await cache.put(stripSearch(url), response.clone());
    }
    if (response.ok) event.waitUntil(flush());  // online again: send what was waiting
    return response;
  });
  const timeout = new Promise((resolve) => setTimeout(resolve, NETWORK_WAIT_MS));
  try {
    const first = await Promise.race([network, timeout]);
    if (first) return first;
  } catch (e) { /* offline: use the saved copy */ }
  const saved = await cache.match(stripSearch(url));
  if (saved) { event.waitUntil(network.catch(() => {})); return saved; }
  try { return await network; } catch (e) {
    return (await caches.match(OFFLINE_URL)) || new Response('Offline', { status: 503 });
  }
}

// Pages are kept without their ?query (?saved=note etc.), except a few where it picks the content.
function stripSearch(url) {
  const keep = new URLSearchParams();
  for (const name of ['tab', 'path']) if (url.searchParams.has(name)) keep.set(name, url.searchParams.get(name));
  const query = keep.toString();
  return url.origin + url.pathname + (query ? `?${query}` : '');
}

async function post(request, url) {
  const body = await request.clone().text();
  if (/^\/accounts\/(login|logout)\//.test(url.pathname)) {  // another learner may use this phone next
    await caches.delete(PAGE_CACHE);
    await clearWaiting();
    return fetch(request);
  }
  try {
    const response = await fetch(request);
    flush();
    return response;
  } catch (networkError) {
    const rule = QUEUED.find((r) => r.test.test(url.pathname) && (!r.only || r.only(body)));
    const navigate = request.mode === 'navigate';
    if (!rule) {
      if (navigate) return Response.redirect(`${OFFLINE_URL}?need=1&back=${encodeURIComponent(request.referrer || '/')}`, 303);
      return json({ offline: true, error: await words('needInternet') }, 503);
    }
    await addWaiting({
      url: url.pathname + url.search, body, at: Date.now(),
      headers: { 'Content-Type': request.headers.get('Content-Type') || '', 'X-CSRFToken': request.headers.get('X-CSRFToken') || '' },
    }, rule.latest);
    if (self.registration.sync) self.registration.sync.register('describe-sync').catch(() => {});
    tell({ type: 'waiting', count: (await allWaiting()).length });
    if (rule.reply === 'page') return Response.redirect(`${OFFLINE_URL}?saved=1&back=${encodeURIComponent(url.pathname)}`, 303);
    if (rule.reply === 'deck') return Response.redirect(DECK_URL, 303);
    return rule.reply(body);
  }
}

// ---- Sending what waited ----
let flushing = null;
function flush() {
  if (!flushing) flushing = sendWaiting().finally(() => { flushing = null; });
  return flushing;
}
async function sendWaiting() {
  const items = await allWaiting();
  if (!items.length) return;
  let sent = 0, failed = 0, login = false;
  for (const item of items) {
    const headers = {};
    for (const [k, v] of Object.entries(item.headers || {})) if (v) headers[k] = v;
    let response;
    try {
      response = await fetch(item.url, { method: 'POST', headers, body: item.body, credentials: 'same-origin' });
    } catch (e) { break; }  // still offline: try again later
    if (response.redirected && new URL(response.url).pathname.startsWith('/accounts/login/')) { login = true; break; }
    if (response.ok) sent += 1; else failed += 1;  // a refused answer would fail every time: drop it
    await removeWaiting(item.id);
  }
  const left = (await allWaiting()).length;
  await tell({ type: 'synced', sent, failed, left, login });
}

self.addEventListener('sync', (event) => {
  if (event.tag === 'describe-sync') event.waitUntil(flush());
});

// ---- Messages from pages (offline.js) ----
self.addEventListener('message', (event) => {
  const data = event.data || {};
  if (data.type === 'flush') event.waitUntil(flush());
  if (data.type === 'count') event.waitUntil(allWaiting().then((items) => event.source.postMessage({ type: 'waiting', count: items.length })));
  if (data.type === 'save') event.waitUntil(saveForOffline(event.source, data));
  if (data.type === 'words') event.waitUntil(caches.open(PAGE_CACHE).then((cache) => cache.put(WORDS_KEY, json(data.words))));
});

// Store a whole path: its pages, the static files they use, and the libraries it needs.
async function saveForOffline(client, { id, pages = [], assets = [] }) {
  const pageCache = await caches.open(PAGE_CACHE);
  const staticCache = await caches.open(STATIC_CACHE);
  const files = new Set(assets);
  const total = pages.length;
  let done = 0, failed = 0;
  const report = (type) => client.postMessage({ type, id, done, total, failed });
  for (const path of pages) {
    try {
      const response = await fetch(path, { credentials: 'same-origin' });
      const url = new URL(response.url);
      if (!response.ok || url.pathname.startsWith('/accounts/login/')) throw new Error(response.status);
      const html = await response.clone().text();
      await pageCache.put(stripSearch(url), response);
      for (const m of html.matchAll(/(?:src|href)="([^"]+)"/g)) {
        const ref = new URL(m[1].replace(/&amp;/g, '&'), url);
        if (ref.origin === self.location.origin && ref.pathname.startsWith(STATIC_PREFIX)) files.add(ref.pathname);
        if (ref.origin === 'https://cdnjs.cloudflare.com') files.add(ref.href);  // the code editor
      }
    } catch (e) { failed += 1; }
    done += 1;
    report('save-progress');
  }
  for (const file of files) {
    if (await staticCache.match(file, { ignoreSearch: true })) continue;
    try {
      const response = await fetch(file, file.startsWith('http') ? { mode: 'no-cors' } : {});
      if (response.ok || response.type === 'opaque') await staticCache.put(file, response);
    } catch (e) { /* a missing library only matters on the page that needs it */ }
  }
  report('save-done');
}
