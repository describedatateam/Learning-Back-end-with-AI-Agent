/* The SQL practice page: free query box and checked exercises.
 * The SQL itself runs in sql-worker.js; this file draws results and checks answers.
 */
(() => {
  const page = JSON.parse(document.getElementById('sql-page').textContent);
  const T = window.SQL_TEXT;
  const $ = (id) => document.getElementById(id);
  const code = $('sql-code'), out = $('sql-out');
  const fill = (s, vars) => s.replace(/\{(\w+)\}/g, (m, k) => (k in vars ? vars[k] : m));
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const WORKER_URL = document.querySelector('script[src*="sql-practice.js"]').src.replace(/sql-practice\.js.*$/, 'sql-worker.js');
  const TIMEOUT_MS = 8000;
  const SHOW_ROWS = 200;
  const draftKey = `sql-draft:${page.slug || 'box'}`;

  // ---------- worker with a time limit ----------
  let worker = null, nextId = 1;
  const pending = new Map();
  function startWorker() {
    worker = new Worker(WORKER_URL);
    worker.onmessage = (e) => {
      const p = pending.get(e.data.id);
      if (!p) return;
      clearTimeout(p.timer);
      pending.delete(e.data.id);
      p.resolve(e.data);
    };
  }
  function run(msg) {
    if (!worker) startWorker();
    return new Promise((resolve) => {
      const id = nextId++;
      const timer = setTimeout(() => {   // a runaway query: stop the worker and start a new one
        pending.delete(id);
        worker.terminate();
        worker = null;
        resolve({ id, error: { message: T.slow } });
      }, TIMEOUT_MS);
      pending.set(id, { resolve, timer });
      worker.postMessage({ id, ...msg });
    });
  }

  // ---------- drawing ----------
  function cell(v) {
    if (v === null || v === undefined) return '<td class="null">NULL</td>';
    if (typeof v === 'number') return `<td class="num">${esc(Number.isInteger(v) ? v : +v.toFixed(6))}</td>`;
    if (v instanceof Uint8Array) return '<td class="null">[binary]</td>';
    return `<td>${esc(v)}</td>`;
  }
  function table(set) {
    const n = set.total ?? set.values.length;
    const rows = set.values.slice(0, SHOW_ROWS).map((r) => `<tr>${r.map(cell).join('')}</tr>`).join('');
    const note = n > SHOW_ROWS ? fill(T.firstRows, { shown: SHOW_ROWS, n }) : fill(T.rows, { n });
    return `<div class="sql-table-wrap"><table class="sql-table"><thead><tr>${set.columns.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div><p class="meta">${esc(note)}</p>`;
  }
  function errorBox(error) {
    const text = error.snowflake ? fill(T.snowflake, { what: error.snowflake }) : error.message;
    const cls = error.snowflake ? 'warning' : 'error';
    const instead = error.snowflake && page.snowflake ? ` <button class="btn" type="button" data-sf-instead>${esc(T.sfInstead)}</button>` : '';
    return `<div class="notice ${cls}" role="alert"><span><strong>${esc(error.snowflake ? 'Snowflake' : T.error)}:</strong> ${esc(text)}</span>${instead}</div>`;
  }
  function show(result) {
    let html = '';
    for (const n of result.notes || []) html += `<p class="meta">${esc(n)}</p>`;
    if (result.error) html += errorBox(result.error);
    else if (!result.sets.length) html += `<p class="muted">${esc(T.noRows)}</p>`;
    else html += result.sets.map(table).join('');
    out.innerHTML = html;
  }

  // ---------- schema panel ----------
  const SCHEMA_SQL = "SELECT m.name, m.type, p.name FROM sqlite_master m JOIN pragma_table_info(m.name) p WHERE m.type IN ('table', 'view') AND m.name NOT LIKE 'sqlite_%' ORDER BY m.type, m.name, p.cid";
  async function drawSchema() {
    const r = await run({ mode: page.mode === 'session' ? 'session' : 'fresh', setup: currentSetup(), script: '', check: SCHEMA_SQL });
    const box = $('sql-schema');
    if (r.error || !r.check || !r.check.values.length) { box.innerHTML = `<p class="meta">${esc(T.empty)}</p>`; return; }
    const tables = new Map();
    for (const [name, type, col] of r.check.values) {
      if (!tables.has(name)) tables.set(name, { type, cols: [] });
      tables.get(name).cols.push(col);
    }
    box.innerHTML = [...tables].map(([name, t]) => `<div class="sql-schema-table"><button type="button" class="sql-name tbl" data-insert="${esc(name)}">${esc(name)}</button>${t.type === 'view' ? ' <span class="meta">view</span>' : ''}<div class="sql-cols">${t.cols.map((c) => `<button type="button" class="sql-name" data-insert="${esc(c)}">${esc(c)}</button>`).join('')}</div></div>`).join('');
  }
  $('sql-schema').addEventListener('pointerdown', (e) => { if (e.target.closest('.sql-name')) e.preventDefault(); });
  $('sql-schema').addEventListener('click', (e) => {
    const b = e.target.closest('.sql-name');
    if (!b) return;
    code.setRangeText(b.dataset.insert, code.selectionStart, code.selectionEnd, 'end');
    code.focus();
    saveDraft();
  });

  // ---------- data sets (free box) ----------
  const select = $('sql-dataset');
  function currentSetup() {
    return page.mode === 'session' ? page.datasets[select.value] : page.setup;
  }
  if (select) {
    select.addEventListener('change', () => {
      document.querySelectorAll('[data-blurb]').forEach((p) => { p.hidden = p.dataset.blurb !== select.value; });
      const url = new URL(location.href);
      url.searchParams.set('data', select.value);
      history.replaceState(null, '', url);
      out.innerHTML = '';
      drawSchema();
    });
  }
  const resetData = $('sql-reset');
  if (resetData) resetData.addEventListener('click', async () => { await run({ mode: 'reset' }); out.innerHTML = ''; drawSchema(); });

  // ---------- running ----------
  function scriptToRun() {
    const { selectionStart: a, selectionEnd: b } = code;
    return b > a && code.value.slice(a, b).trim() ? code.value.slice(a, b) : code.value;
  }
  async function runNow() {
    out.innerHTML = `<p class="muted">${esc(T.running)}</p>`;
    const result = await run({ mode: page.mode, setup: currentSetup(), script: scriptToRun(), twice: page.mode === 'fresh' && page.twice });
    show(result);
    if (page.mode === 'session' && !result.error) drawSchema();
  }
  $('sql-run').addEventListener('click', runNow);
  code.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runNow(); }
  });

  // ---------- the site owner's real Snowflake account (learn/snowflake.py) ----------
  // The site signs a one-minute ticket for this exact script; the relay Worker checks it,
  // runs the script on Snowflake and returns the rows. Only shown to the owner.
  const sf = page.snowflake;
  async function onSnowflake(script, done) {
    if (!navigator.onLine) { show({ sets: [], error: { message: T.sfOffline } }); return; }
    out.innerHTML = `<p class="muted">${esc(T.sfRunning)}</p>`;
    let result;
    try {
      const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
      const res = await fetch(sf.ticket_url, { method: 'POST', headers: { 'X-CSRFToken': csrf, 'Content-Type': 'application/json' }, body: JSON.stringify({ sql: script }) });
      const ticket = await res.json();
      if (!res.ok) throw new Error(ticket.error || res.statusText);
      $('sql-sf-left').textContent = ticket.left;
      const ran = await fetch(ticket.url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sql: script, ticket: ticket.ticket }) });
      result = await ran.json();
    } catch (e) {
      result = { error: navigator.onLine ? e.message : T.sfOffline };
    }
    const notes = [...(result.notes || [])];
    if (!result.error && result.ms != null) notes.unshift(fill(T.sfDone, { s: (result.ms / 1000).toFixed(1) }));
    show({ sets: result.sets || [], notes, error: result.error ? { message: result.error } : null });
    if (done && !result.error) done();
  }
  if (sf) {
    $('sql-sf-run').addEventListener('click', () => onSnowflake(scriptToRun()));
    out.addEventListener('click', (e) => { if (e.target.closest('[data-sf-instead]')) onSnowflake(scriptToRun()); });
    $('sql-sf-load').addEventListener('click', () => onSnowflake(sf.setups[select.value],
      () => { out.insertAdjacentHTML('afterbegin', `<div class="notice success" role="status"><span>${esc(T.sfLoaded)}</span></div>`); }));
  }

  // ---------- drafts ----------
  function saveDraft() { try { localStorage.setItem(draftKey, code.value); } catch (e) { /* private mode */ } }
  try { const d = localStorage.getItem(draftKey); if (d) code.value = d; } catch (e) { /* private mode */ }
  code.addEventListener('input', saveDraft);
  EditorTools.keyBar(document.querySelector('.key-bar'), () => code);

  // ---------- checking (exercises) ----------
  function norm(v) {
    if (v === null || v === undefined) return 'null';
    if (typeof v === 'number') return `n:${Math.round(v * 1e4) / 1e4}`;
    const s = String(v);
    if (/^[+-]?\d+(\.\d+)?$/.test(s.trim())) return `n:${Math.round(Number(s) * 1e4) / 1e4}`;
    return `s:${s}`;
  }
  const rowKey = (r) => r.map(norm).join('\u0002');
  const lastSet = (r) => (r.check ? r.check : r.sets && r.sets.length ? r.sets[r.sets.length - 1] : null);

  function compare(got, want) {
    if (got.columns.length !== want.columns.length) return fill(T.colCount, { got: got.columns.length, want: want.columns.length });
    if (got.values.length !== want.values.length) return fill(T.rowCount, { got: got.values.length, want: want.values.length });
    const g = got.values.map(rowKey), w = want.values.map(rowKey);
    if (page.ordered) {
      const i = g.findIndex((k, n) => k !== w[n]);
      if (i === -1) return null;
      if ([...g].sort().join('\u0003') === [...w].sort().join('\u0003')) return T.order;
      return fill(T.values, { row: i + 1 });
    }
    const gs = [...g].sort(), ws = [...w].sort();
    const i = gs.findIndex((k, n) => k !== ws[n]);
    return i === -1 ? null : fill(T.values, { row: i + 1 });
  }

  function verdict(kind, html) {
    const v = $('sql-verdict');
    v.className = `notice ${kind}`;
    v.innerHTML = html;
    v.hidden = false;
  }

  const checkBtn = $('sql-check');
  if (checkBtn) {
    const csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
    checkBtn.addEventListener('click', async () => {
      checkBtn.disabled = true;
      $('sql-verdict').hidden = true;
      out.innerHTML = `<p class="muted">${esc(T.running)}</p>`;
      const base = { mode: 'fresh', setup: page.setup, check: page.check || '', twice: page.twice };
      const [mine, answer] = [await run({ ...base, script: code.value }), await run({ ...base, script: page.solution })];
      show(!mine.error && !mine.sets.length && mine.check ? { ...mine, sets: [mine.check] } : mine);
      checkBtn.disabled = false;
      if (mine.error) { verdict('error', `<span>${esc(mine.error.snowflake ? fill(T.snowflake, { what: mine.error.snowflake }) : mine.error.message)}</span>`); return; }
      const got = lastSet(mine), want = lastSet(answer);
      if (!want) { verdict('error', `<span>${esc(answer.error ? answer.error.message : 'The answer returned no rows.')}</span>`); return; }
      if (!got || !got.columns.length) { verdict('warning', `<span>${esc(T.noResult)}</span>`); return; }
      const problem = compare(got, want);
      if (problem) { verdict('warning', `<span>${esc(problem)}</span>`); return; }
      const next = $('sql-next');
      verdict('success', `<span>${esc(T.pass)}</span>`);
      if (next) next.classList.replace('quiet', 'primary');
      try {
        const res = await fetch(page.done_url, { method: 'POST', headers: { 'X-CSRFToken': csrf } });
        const data = await res.json();
        if (data.xp && data.xp.gained.length && window.celebrate) window.celebrate(data.xp);
      } catch (e) { /* offline: the answer is still right */ }
    });
    $('sql-hint-btn').addEventListener('click', () => { $('sql-hint').hidden = !$('sql-hint').hidden; });
    $('sql-solution-btn').addEventListener('click', () => { $('sql-solution').hidden = !$('sql-solution').hidden; });
    $('sql-reset-code').addEventListener('click', () => { code.value = page.starter; saveDraft(); code.focus(); });
  }

  out.innerHTML = `<p class="muted">${esc(T.loading)}</p>`;
  drawSchema().then(() => { if (out.textContent === T.loading) out.innerHTML = ''; });
})();
