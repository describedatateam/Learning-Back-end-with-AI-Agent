/* SQL practice worker: SQLite (sql.js) with everyday Snowflake spellings.
 *
 * Message in:  {id, mode: 'fresh'|'session'|'reset', setup, script, check, twice}
 * Message out: {id, sets: [{columns, values}], check: {columns, values}|null, error, notes}
 *
 * 'fresh' builds a new database from `setup` for this run (exercises).
 * 'session' keeps one database between runs (the free query box); 'reset' drops it.
 */
importScripts('../vendor/sql-wasm-1.17.0.js');

const ready = initSqlJs({ locateFile: (file) => '../vendor/sql-wasm-1.17.0.wasm' });
let session = null;
let sessionSetup = null;

// ---------- Snowflake functions SQLite does not have ----------

const pad = (n, w = 2) => String(n).padStart(w, '0');

function parseTs(v) {
  if (v === null || v === undefined) return null;
  const m = String(v).trim().match(/^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?/);
  if (!m) return null;
  const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0), +(m[6] || 0)));
  d.hasTime = m[4] !== undefined;
  return d;
}

function fmt(d, withTime) {
  const day = `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`;
  return withTime ? `${day} ${pad(d.getUTCHours())}:${pad(d.getUTCMinutes())}:${pad(d.getUTCSeconds())}` : day;
}

const PARTS = {
  year: 'year', years: 'year', y: 'year', yy: 'year', yyyy: 'year',
  quarter: 'quarter', q: 'quarter', qtr: 'quarter',
  month: 'month', months: 'month', mm: 'month', mon: 'month',
  week: 'week', weeks: 'week', w: 'week', wk: 'week',
  day: 'day', days: 'day', d: 'day', dd: 'day',
  hour: 'hour', hours: 'hour', h: 'hour', hh: 'hour',
  minute: 'minute', minutes: 'minute', mi: 'minute', min: 'minute',
  second: 'second', seconds: 'second', s: 'second', sec: 'second',
};
function part(p) {
  const key = PARTS[String(p).toLowerCase()];
  if (!key) throw new Error(`Unknown date part: ${p}`);
  return key;
}
const TIME_PARTS = ['hour', 'minute', 'second'];

function dateAdd(p, n, v) {
  const d = parseTs(v);
  if (!d || n === null) return null;
  const k = part(p);
  n = Number(n);
  const out = new Date(d.getTime());
  if (k === 'year') out.setUTCFullYear(out.getUTCFullYear() + n);
  else if (k === 'quarter') out.setUTCMonth(out.getUTCMonth() + 3 * n);
  else if (k === 'month') out.setUTCMonth(out.getUTCMonth() + n);
  else if (k === 'week') out.setUTCDate(out.getUTCDate() + 7 * n);
  else if (k === 'day') out.setUTCDate(out.getUTCDate() + n);
  else out.setTime(out.getTime() + n * { hour: 3600e3, minute: 60e3, second: 1e3 }[k]);
  return fmt(out, d.hasTime || TIME_PARTS.includes(k));
}

function truncTo(d, k) {
  const t = new Date(d.getTime());
  if (k === 'year') return new Date(Date.UTC(t.getUTCFullYear(), 0, 1));
  if (k === 'quarter') return new Date(Date.UTC(t.getUTCFullYear(), Math.floor(t.getUTCMonth() / 3) * 3, 1));
  if (k === 'month') return new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), 1));
  if (k === 'week') { // weeks start on Monday, as in Snowflake's default
    const day = new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate()));
    day.setUTCDate(day.getUTCDate() - ((day.getUTCDay() + 6) % 7));
    return day;
  }
  if (k === 'day') return new Date(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), t.getUTCDate()));
  const ms = { hour: 3600e3, minute: 60e3, second: 1e3 }[k];
  return new Date(Math.floor(t.getTime() / ms) * ms);
}

function dateTrunc(p, v) {
  const d = parseTs(v);
  if (!d) return null;
  const k = part(p);
  return fmt(truncTo(d, k), d.hasTime);
}

function dateDiff(p, a, b) {
  const x = parseTs(a), y = parseTs(b);
  if (!x || !y) return null;
  const k = part(p);
  // Snowflake counts the boundaries crossed, so compare the truncated values.
  if (k === 'year') return y.getUTCFullYear() - x.getUTCFullYear();
  if (k === 'quarter') return (y.getUTCFullYear() - x.getUTCFullYear()) * 4 + Math.floor(y.getUTCMonth() / 3) - Math.floor(x.getUTCMonth() / 3);
  if (k === 'month') return (y.getUTCFullYear() - x.getUTCFullYear()) * 12 + y.getUTCMonth() - x.getUTCMonth();
  const ms = { week: 7 * 86400e3, day: 86400e3, hour: 3600e3, minute: 60e3, second: 1e3 }[k];
  return Math.round((truncTo(y, k) - truncTo(x, k)) / ms);
}

function tryNumber(v, precision, scale) {
  if (v === null || v === undefined) return null;
  if (typeof v === 'number') return v;
  const s = String(v).trim();
  if (!/^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(s)) return null;
  const n = Number(s);
  return scale === undefined || scale === null ? n : Number(n.toFixed(scale));
}

function toNumber(v, precision, scale) {
  const n = tryNumber(v, precision, scale);
  if (n === null && v !== null && v !== undefined) throw new Error(`Numeric value '${v}' is not recognized`);
  return n;
}

function tryDate(v) { const d = parseTs(v); return d ? fmt(d, false) : null; }
function toDate(v) {
  if (v === null || v === undefined) return null;
  const d = tryDate(v);
  if (d === null) throw new Error(`Date '${v}' is not recognized`);
  return d;
}
function toTimestamp(v) {
  if (v === null || v === undefined) return null;
  const d = parseTs(v);
  if (!d) throw new Error(`Timestamp '${v}' is not recognized`);
  return fmt(d, true);
}

const FUNCTIONS = {
  IFF: (c, a, b) => (c ? a : b),
  NVL: (a, b) => (a === null ? b : a),
  NVL2: (a, b, c) => (a === null ? c : b),
  ZEROIFNULL: (a) => (a === null ? 0 : a),
  NULLIFZERO: (a) => (a === 0 ? null : a),
  DIV0: (a, b) => (b === 0 || b === null ? (b === 0 ? 0 : null) : a / b),
  DIV0NULL: (a, b) => (!b ? 0 : a / b),
  TRY_TO_NUMBER: tryNumber, TRY_TO_DECIMAL: tryNumber, TRY_TO_NUMERIC: tryNumber, TRY_TO_DOUBLE: (v) => tryNumber(v),
  TO_NUMBER: toNumber, TO_DECIMAL: toNumber, TO_NUMERIC: toNumber, TO_DOUBLE: (v) => toNumber(v),
  TRY_TO_DATE: tryDate, TO_DATE: toDate,
  TO_TIMESTAMP: toTimestamp, TO_TIMESTAMP_NTZ: toTimestamp, TO_TIMESTAMP_LTZ: toTimestamp, TO_TIMESTAMP_TZ: toTimestamp,
  TRY_TO_TIMESTAMP: (v) => { const d = parseTs(v); return d ? fmt(d, true) : null; },
  TO_VARCHAR: (v) => (v === null ? null : String(v)), TO_CHAR: (v) => (v === null ? null : String(v)),
  DATEADD: dateAdd, TIMEADD: dateAdd, TIMESTAMPADD: dateAdd,
  DATEDIFF: dateDiff, TIMEDIFF: dateDiff, TIMESTAMPDIFF: dateDiff,
  DATE_TRUNC: dateTrunc,
  DATE_PART: (p, v) => {
    const d = parseTs(v); if (!d) return null;
    const k = part(p);
    return { year: d.getUTCFullYear(), quarter: Math.floor(d.getUTCMonth() / 3) + 1, month: d.getUTCMonth() + 1,
      day: d.getUTCDate(), hour: d.getUTCHours(), minute: d.getUTCMinutes(), second: d.getUTCSeconds(),
      week: Math.ceil((((d - Date.UTC(d.getUTCFullYear(), 0, 1)) / 86400e3) + 1) / 7) }[k];
  },
  YEAR: (v) => { const d = parseTs(v); return d ? d.getUTCFullYear() : null; },
  MONTH: (v) => { const d = parseTs(v); return d ? d.getUTCMonth() + 1 : null; },
  DAY: (v) => { const d = parseTs(v); return d ? d.getUTCDate() : null; },
  HOUR: (v) => { const d = parseTs(v); return d ? d.getUTCHours() : null; },
  DAYNAME: (v) => { const d = parseTs(v); return d ? ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][d.getUTCDay()] : null; },
  LAST_DAY: (v) => { const d = parseTs(v); return d ? fmt(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)), false) : null; },
  SPLIT_PART: (s, sep, n) => {
    if (s === null) return null;
    const bits = String(s).split(sep);
    const i = n < 0 ? bits.length + n : n - 1;
    return bits[Math.max(i, n === 0 ? 0 : i)] ?? '';
  },
  STARTSWITH: (s, p) => (s === null || p === null ? null : String(s).startsWith(p) ? 1 : 0),
  ENDSWITH: (s, p) => (s === null || p === null ? null : String(s).endsWith(p) ? 1 : 0),
  CONTAINS: (s, p) => (s === null || p === null ? null : String(s).includes(p) ? 1 : 0),
  LEN: (s) => (s === null ? null : String(s).length),
  LEFT: (s, n) => (s === null ? null : String(s).slice(0, n)),
  RIGHT: (s, n) => (s === null ? null : n <= 0 ? '' : String(s).slice(-n)),
  INITCAP: (s) => (s === null ? null : String(s).toLowerCase().replace(/(^|[^a-z0-9])([a-z])/g, (m, a, b) => a + b.toUpperCase())),
  SQUARE: (n) => (n === null ? null : n * n),
  CURRENT_TIMESTAMP_NTZ: () => fmt(new Date(), true),
  SYSDATE: () => fmt(new Date(), true),
  CURRENT_ROLE: () => 'PRACTICE', CURRENT_WAREHOUSE: () => 'PRACTICE_WH', CURRENT_DATABASE: () => 'PRACTICE_DB',
  CURRENT_SCHEMA: () => 'PUBLIC', CURRENT_USER: () => 'LEARNER', CURRENT_VERSION: () => 'practice (SQLite)',
};

const AGGREGATES = {
  COUNT_IF: { init: () => 0, step: (n, c) => n + (c ? 1 : 0), finalize: (n) => n },
  MEDIAN: {
    init: () => [], step: (a, v) => { if (v !== null) a.push(Number(v)); return a; },
    finalize: (a) => {
      if (!a.length) return null;
      a.sort((x, y) => x - y);
      const m = Math.floor(a.length / 2);
      return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
    },
  },
  ANY_VALUE: { init: () => null, step: (a, v) => (a === null ? v : a), finalize: (a) => a },
  LISTAGG: {
    init: () => ({ items: [], sep: '' }),
    step: (s, v, sep) => { if (v !== null) s.items.push(String(v)); if (sep !== undefined && sep !== null) s.sep = sep; return s; },
    finalize: (s) => s.items.join(s.sep),
  },
  BOOLOR_AGG: { init: () => 0, step: (a, v) => (a || v ? 1 : 0), finalize: (a) => a },
  BOOLAND_AGG: { init: () => 1, step: (a, v) => (a && v ? 1 : 0), finalize: (a) => a },
};

function addFunctions(db) {
  for (const [name, fn] of Object.entries(FUNCTIONS)) db.create_function(name, fn);
  for (const [name, agg] of Object.entries(AGGREGATES)) db.create_aggregate(name, agg);
}

// ---------- Rewriting Snowflake spellings into SQLite ----------

const SNOWFLAKE_ONLY = [
  [/^\s*(CREATE|ALTER|DROP)\s+(OR\s+REPLACE\s+)?WAREHOUSE\b/i, 'Warehouses'],
  [/^\s*(CREATE|ALTER|DROP)\s+(OR\s+REPLACE\s+)?(STAGE|PIPE|STREAM|TASK|ALERT|FILE\s+FORMAT|INTEGRATION|NOTIFICATION\s+INTEGRATION|STORAGE\s+INTEGRATION|SHARE|DYNAMIC\s+TABLE|RESOURCE\s+MONITOR|GIT\s+REPOSITORY|PROCEDURE|FUNCTION|ROLE|USER)\b/i, 'This kind of object'],
  [/^\s*EXECUTE\s+TASK\b/i, 'Tasks'],
  [/^\s*COPY\s+INTO\b/i, 'COPY INTO'],
  [/^\s*(PUT|GET|LIST|LS|REMOVE)\b/i, 'Stages and files'],
  [/^\s*UNDROP\b/i, 'UNDROP'],
  [/^\s*SHOW\b/i, 'SHOW'],
  [/^\s*(DESCRIBE|DESC)\b/i, 'DESCRIBE'],
  [/^\s*MERGE\b/i, 'MERGE'],
  [/^\s*(GRANT|REVOKE)\b/i, 'Roles and grants'],
  [/^\s*CALL\b/i, 'Stored procedures'],
  [/\bQUALIFY\b/i, 'QUALIFY'],
  [/\b(AT|BEFORE)\s*\(\s*(OFFSET|TIMESTAMP|STATEMENT)\s*=>/i, 'Time Travel'],
  [/\bFLATTEN\s*\(/i, 'FLATTEN'],
  [/\bSYSTEM\$\w+/i, 'SYSTEM$ functions'],
];

const IGNORED = /^\s*(USE\s+(ROLE|WAREHOUSE|DATABASE|SCHEMA|SECONDARY\s+ROLES)\b|ALTER\s+SESSION\b)/i;

const CASTS = {
  NUMBER: 'NUMERIC', NUMERIC: 'NUMERIC', DECIMAL: 'NUMERIC',
  INT: 'INTEGER', INTEGER: 'INTEGER', BIGINT: 'INTEGER', SMALLINT: 'INTEGER', TINYINT: 'INTEGER', BYTEINT: 'INTEGER',
  FLOAT: 'REAL', FLOAT4: 'REAL', FLOAT8: 'REAL', DOUBLE: 'REAL', REAL: 'REAL',
  VARCHAR: 'TEXT', STRING: 'TEXT', TEXT: 'TEXT', CHAR: 'TEXT', CHARACTER: 'TEXT',
  BOOLEAN: 'INTEGER',
};
const DATE_CASTS = { DATE: 'DATE', TIMESTAMP: 'DATETIME', TIMESTAMP_NTZ: 'DATETIME', TIMESTAMP_LTZ: 'DATETIME', TIMESTAMP_TZ: 'DATETIME', DATETIME: 'DATETIME' };

class SnowflakeOnly extends Error {}

// Hide string literals and comments behind \u0001N\u0001 so rewrites never touch them.
function mask(sql) {
  const saved = [];
  const out = sql.replace(/'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\//g, (m) => {
    if (m.startsWith('--') || m.startsWith('/*')) return ' ';
    saved.push(m);
    return `\u0001${saved.length - 1}\u0001`;
  });
  return { text: out, saved };
}
const unmask = (text, saved) => text.replace(/\u0001(\d+)\u0001/g, (m, i) => saved[+i]);

// x::type -> CAST(x AS type). x is a literal, a name, a number, or a (...) group with its function name.
function rewriteCasts(s) {
  let i;
  while ((i = s.indexOf('::')) !== -1) {
    const typeMatch = s.slice(i + 2).match(/^\s*([A-Za-z_][A-Za-z0-9_]*)(\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\))?/);
    if (!typeMatch) throw new Error('Expected a type name after ::');
    let j = i;
    while (j > 0 && /\s/.test(s[j - 1])) j--;
    let start;
    if (s[j - 1] === ')') {
      let depth = 0, k = j - 1;
      for (; k >= 0; k--) {
        if (s[k] === ')') depth++;
        else if (s[k] === '(' && --depth === 0) break;
      }
      start = k;
      while (start > 0 && /[\w$.]/.test(s[start - 1])) start--;
    } else if (s[j - 1] === '\u0001') {
      start = s.lastIndexOf('\u0001', j - 2);
    } else {
      start = j;
      while (start > 0 && /[\w$.]/.test(s[start - 1])) start--;
    }
    const operand = s.slice(start, j);
    const type = typeMatch[1].toUpperCase();
    let replaced;
    if (DATE_CASTS[type]) replaced = `${DATE_CASTS[type]}(${operand})`;
    else if (type === 'VARIANT' || type === 'OBJECT' || type === 'ARRAY') replaced = operand;
    else replaced = `CAST(${operand} AS ${CASTS[type] || type})`;
    s = s.slice(0, start) + replaced + s.slice(i + 2 + typeMatch[0].length);
  }
  return s;
}

function rewriteStatement(st) {
  for (const [re, what] of SNOWFLAKE_ONLY) {
    if (re.test(st)) throw new SnowflakeOnly(what);
  }
  let s = st;
  // CLONE -> copy
  s = s.replace(/\bCREATE\s+(OR\s+REPLACE\s+)?(TRANSIENT\s+|TEMPORARY\s+|TEMP\s+)?TABLE\s+(IF\s+NOT\s+EXISTS\s+)?([\w.$]+)\s+CLONE\s+([\w.$]+)/i,
    (m, orr, kind, ine, a, b) => `CREATE ${orr || ''}${kind || ''}TABLE ${ine || ''}${a} AS SELECT * FROM ${b}`);
  // CREATE OR REPLACE -> DROP IF EXISTS + CREATE
  s = s.replace(/^\s*CREATE\s+OR\s+REPLACE\s+(TRANSIENT\s+|TEMPORARY\s+|TEMP\s+|SECURE\s+|MATERIALIZED\s+)?(TABLE|VIEW)\s+([\w.$]+)/i,
    (m, kind, what, name) => {
      const temp = /^TEMP/i.test(kind || '') ? 'TEMP ' : '';
      return `DROP ${what.toUpperCase()} IF EXISTS ${name};\nCREATE ${temp}${what.toUpperCase()} ${name}`;
    });
  s = s.replace(/\bCREATE\s+(TRANSIENT|SECURE|MATERIALIZED)\s+(TABLE|VIEW)\b/i, 'CREATE $2');
  s = s.replace(/\bCREATE\s+OR\s+ALTER\s+TABLE\b/i, 'CREATE TABLE IF NOT EXISTS');
  // DATEADD(day, ...) -> DATEADD('day', ...)
  s = s.replace(/\b(DATEADD|DATEDIFF|DATE_TRUNC|TIMEADD|TIMEDIFF|TIMESTAMPADD|TIMESTAMPDIFF|DATE_PART)\s*\(\s*([A-Za-z_]+)\s*,/gi, "$1('$2',");
  s = s.replace(/\bILIKE\b/gi, 'LIKE');
  s = s.replace(/\bCURRENT_TIMESTAMP\s*\(\s*\)/gi, 'CURRENT_TIMESTAMP');
  s = s.replace(/\bCURRENT_DATE\s*\(\s*\)/gi, 'CURRENT_DATE');
  s = rewriteCasts(s);
  // Snowflake divides as decimals; SQLite divides integers as integers.
  s = s.replace(/\//g, '* 1.0 /');
  return s;
}

function translate(sql) {
  const { text, saved } = mask(sql);
  const notes = [];
  const out = [];
  for (const st of text.split(';')) {
    if (!st.trim()) continue;
    if (IGNORED.test(st)) { notes.push(`Skipped: ${unmask(st, saved).trim()} (there is only one database here)`); continue; }
    out.push(rewriteStatement(st));
  }
  return { sql: unmask(out.join(';\n'), saved), notes };
}

// ---------- Running ----------

function setupDb(SQL, setup) {
  const db = new SQL.Database();
  addFunctions(db);
  if (setup) db.exec(setup);
  return db;
}

function friendly(err) {
  if (err instanceof SnowflakeOnly) {
    return { snowflake: err.message, message: `${err.message} only runs on Snowflake itself.` };
  }
  let msg = String(err && err.message || err);
  msg = msg.replace(/\* 1\.0 \//g, '/');
  return { message: msg };
}

self.onmessage = async (event) => {
  const { id, mode, setup, script, check, twice } = event.data;
  try {
    const SQL = await ready;
    if (mode === 'reset') { if (session) session.close(); session = null; self.postMessage({ id, sets: [], check: null }); return; }
    let db;
    if (mode === 'session') {
      if (!session || sessionSetup !== setup) {
        if (session) session.close();
        session = setupDb(SQL, setup);
        sessionSetup = setup;
      }
      db = session;
    } else {
      db = setupDb(SQL, setup);
    }
    const { sql, notes } = translate(script || '');
    let sets = sql.trim() ? db.exec(sql) : [];
    if (twice && sql.trim()) sets = db.exec(sql);
    const checked = check ? (db.exec(check)[0] || { columns: [], values: [] }) : null;
    if (mode !== 'session') db.close();
    self.postMessage({ id, sets, check: checked, notes });
  } catch (err) {
    self.postMessage({ id, error: friendly(err) });
  }
};
