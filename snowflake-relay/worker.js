/* Describe's Snowflake relay: a Cloudflare Worker between the SQL page and Snowflake.
 *
 * The site (learn/snowflake.py) signs a one-minute ticket for one exact script. This
 * Worker checks that ticket, adds the Snowflake token it keeps as a secret, runs the
 * script through Snowflake's SQL API and returns the rows. The Snowflake token never
 * reaches the site or the browser.
 *
 * Settings (Worker > Settings > Variables and Secrets):
 *   RELAY_SECRET        secret, the same long random string as SNOWFLAKE_RELAY_SECRET in .env
 *   SNOWFLAKE_TOKEN     secret, the programmatic access token for the DESCRIBE_APP user
 *   SNOWFLAKE_ACCOUNT   text, your account identifier, e.g. myorg-myaccount
 *   ALLOWED_ORIGIN      text, your site, e.g. https://example.pythonanywhere.com
 * Optional text settings: SNOWFLAKE_WAREHOUSE, SNOWFLAKE_ROLE, SNOWFLAKE_DATABASE, SNOWFLAKE_SCHEMA.
 * Full steps: SNOWFLAKE_SETUP.md in the repository.
 */

const STATEMENT_TIMEOUT_S = 60;   // Snowflake stops a statement after this
const MAX_STATEMENTS = 20;        // each statement's rows cost one more request to Snowflake
const MAX_ROWS = 200;             // rows sent back per result
const MAX_CHARS = 20000;
const POLLS = 5;                  // for a statement still running after Snowflake's first answer

export default {
  async fetch(request, env) {
    const cors = corsHeaders(request, env);
    if (request.method === 'OPTIONS') return new Response(null, { status: 204, headers: cors });
    const url = new URL(request.url);
    if (url.pathname === '/' && request.method === 'GET') return reply({ ok: true, service: 'describe-snowflake-relay' }, 200, cors);
    if (url.pathname !== '/run' || request.method !== 'POST') return reply({ error: 'Not found' }, 404, cors);
    if (!env.RELAY_SECRET || !env.SNOWFLAKE_TOKEN || !env.SNOWFLAKE_ACCOUNT) {
      return reply({ error: 'The relay is missing a setting (RELAY_SECRET, SNOWFLAKE_TOKEN or SNOWFLAKE_ACCOUNT).' }, 500, cors);
    }
    let body;
    try { body = await request.json(); } catch (e) { return reply({ error: 'Send JSON.' }, 400, cors); }
    const sql = typeof body.sql === 'string' ? body.sql : '';
    if (!sql.trim() || sql.length > MAX_CHARS) return reply({ error: 'No script, or the script is too long.' }, 400, cors);
    const problem = await checkTicket(body.ticket, sql, env.RELAY_SECRET);
    if (problem) return reply({ error: problem }, 403, cors);
    try {
      return reply(await runScript(sql, env), 200, cors);
    } catch (e) {
      return reply({ error: `Could not reach Snowflake: ${e.message}` }, 502, cors);
    }
  },
};

function corsHeaders(request, env) {
  const origin = request.headers.get('Origin') || '';
  const allowed = (env.ALLOWED_ORIGIN || '').split(',').map((s) => s.trim().replace(/\/$/, '')).filter(Boolean);
  const ok = allowed.length ? allowed.includes(origin) : false;
  return {
    'Access-Control-Allow-Origin': ok ? origin : 'null',
    'Access-Control-Allow-Methods': 'POST, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type',
    'Access-Control-Max-Age': '86400',
    Vary: 'Origin',
  };
}

function reply(data, status, headers) {
  return new Response(JSON.stringify(data), { status, headers: { ...headers, 'Content-Type': 'application/json', 'Cache-Control': 'no-store' } });
}

// ---------- the ticket the site signed ----------
const enc = new TextEncoder();
function fromB64url(s) {
  const b = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
}
async function sha256Hex(text) {
  const d = new Uint8Array(await crypto.subtle.digest('SHA-256', enc.encode(text)));
  return [...d].map((b) => b.toString(16).padStart(2, '0')).join('');
}
export async function checkTicket(ticket, sql, secret) {
  if (typeof ticket !== 'string' || !ticket.includes('.')) return 'Missing ticket.';
  const [body, sig] = ticket.split('.');
  let payload;
  try {
    const key = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['verify']);
    if (!(await crypto.subtle.verify('HMAC', key, fromB64url(sig), enc.encode(body)))) return 'Bad ticket.';
    payload = JSON.parse(new TextDecoder().decode(fromB64url(body)));
  } catch (e) {
    return 'Bad ticket.';
  }
  if (!payload.exp || payload.exp < Date.now() / 1000) return 'The ticket expired. Press Run again.';
  if (payload.h !== (await sha256Hex(sql))) return 'The ticket is for a different script.';
  return null;
}

// ---------- Snowflake's SQL API ----------
function api(env) {
  const account = env.SNOWFLAKE_ACCOUNT.trim().toLowerCase().replace(/_/g, '-').replace(/\.snowflakecomputing\.com.*$/, '').replace(/^https?:\/\//, '');
  const base = `https://${account}.snowflakecomputing.com/api/v2/statements`;
  const headers = {
    Authorization: `Bearer ${env.SNOWFLAKE_TOKEN}`,
    'X-Snowflake-Authorization-Token-Type': 'PROGRAMMATIC_ACCESS_TOKEN',
    'Content-Type': 'application/json',
    Accept: 'application/json',
    'User-Agent': 'describe-snowflake-relay/1.0',
  };
  const call = async (path, init = {}) => {
    const res = await fetch(base + path, { ...init, headers });
    let data = {};
    try { data = await res.json(); } catch (e) { /* empty body */ }
    return { status: res.status, data };
  };
  return { call };
}

async function finish(sf, first) {
  let r = first;
  for (let i = 0; r.status === 202 && i < POLLS; i++) {
    await new Promise((ok) => setTimeout(ok, 3000));
    r = await sf.call(`/${r.data.statementHandle}`);
  }
  return r;
}

function failure(r) {
  if (r.status === 401 || r.status === 403) {
    return 'Snowflake refused the token. It may have expired: make a new one (SNOWFLAKE_SETUP.md, step 3).';
  }
  if (r.status === 202) return `Still running after ${STATEMENT_TIMEOUT_S} seconds, so the page stopped waiting.`;
  return r.data.message || `Snowflake answered ${r.status}.`;
}

function toSet(data) {
  const columns = ((data.resultSetMetaData || {}).rowType || []).map((c) => c.name);
  const all = data.data || [];
  const total = (data.resultSetMetaData || {}).numRows ?? all.length;
  return { columns, values: all.slice(0, MAX_ROWS), total };
}

async function runScript(sql, env) {
  const sf = api(env);
  const started = Date.now();
  const r = await finish(sf, await sf.call(`?requestId=${crypto.randomUUID()}`, {
    method: 'POST',
    body: JSON.stringify({
      statement: sql,
      timeout: STATEMENT_TIMEOUT_S,
      warehouse: env.SNOWFLAKE_WAREHOUSE || 'DESCRIBE_WH',
      role: env.SNOWFLAKE_ROLE || 'DESCRIBE_RUNNER',
      database: env.SNOWFLAKE_DATABASE || 'DESCRIBE_PRACTICE',
      schema: env.SNOWFLAKE_SCHEMA || 'PUBLIC',
      parameters: { MULTI_STATEMENT_COUNT: '0', QUERY_TAG: 'describe-app' },
    }),
  }));
  if (r.status !== 200) return { error: failure(r), ms: Date.now() - started };
  const handles = r.data.statementHandles;
  if (!handles) return { sets: [toSet(r.data)], ms: Date.now() - started };
  const notes = [];
  let shown = handles;
  if (handles.length > MAX_STATEMENTS) {
    shown = handles.slice(-MAX_STATEMENTS);
    notes.push(`Ran ${handles.length} statements; showing the last ${MAX_STATEMENTS}.`);
  }
  const sets = [];
  for (const h of shown) {
    const one = await finish(sf, await sf.call(`/${h}`));
    if (one.status !== 200) return { sets, notes, error: failure(one), ms: Date.now() - started };
    sets.push(toSet(one.data));
  }
  return { sets, notes, ms: Date.now() - started };
}
