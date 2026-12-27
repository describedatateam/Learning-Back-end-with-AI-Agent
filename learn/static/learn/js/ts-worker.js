/* Runs TypeScript on the learner's own device: checks the types, then runs the JavaScript.
 *
 * A classic worker, started by device-runner.js. It loads the TypeScript compiler once
 * (vendor/typescript-5.9.3) with the ES2022 type definitions, then for each program:
 *   1. type-checks main.ts, like `tsc --strict`; type errors stop the run, as a teacher would want;
 *   2. turns it into JavaScript and runs it here, with console.log going to the output and
 *      prompt() reading the Program input box one line at a time.
 * It answers { id, status, output, error }, the same shape as the Python runner.
 */
const VENDOR = self.location.href.replace(/js\/ts-worker\.js.*$/, 'vendor/typescript-5.9.3/');
const FILENAME = 'main.ts';
// What a console program can use here besides the language itself: no web page, so no DOM types.
const GLOBALS = `
interface Console { log(...data: any[]): void; info(...data: any[]): void; warn(...data: any[]): void;
  error(...data: any[]): void; table(data: any): void; }
declare var console: Console;
/** Reads the next line of Program input, or null when there is none left. */
declare function prompt(message?: string): string | null;
declare function setTimeout(handler: (...args: any[]) => void, timeout?: number, ...args: any[]): number;
declare function clearTimeout(id: number | undefined): void;
declare function setInterval(handler: (...args: any[]) => void, timeout?: number, ...args: any[]): number;
declare function clearInterval(id: number | undefined): void;
declare function structuredClone<T>(value: T): T;
`;
const OPTIONS = {
  target: 99 /* ESNext */, module: 0 /* None */, strict: true, noEmitOnError: false,
  lib: ['lib.es2022.d.ts', 'globals.d.ts'], noLib: false, skipLibCheck: true, types: [],
};

let libs = null;
try {
  importScripts(`${VENDOR}typescript.js`);
  const request = new XMLHttpRequest();  // sync is fine inside a worker
  request.open('GET', `${VENDOR}libs.json`, false);
  request.send();
  if (request.status !== 200) throw new Error(`libs.json: ${request.status}`);
  libs = JSON.parse(request.responseText);
  libs['globals.d.ts'] = GLOBALS;
  postMessage({ type: 'ready' });
} catch (err) {
  postMessage({ type: 'load-error', error: String(err && err.message || err) });
}

const sourceCache = {};  // the lib files parse once, not on every run
function host(code) {
  const files = { ...libs, [FILENAME]: code };
  return {
    getSourceFile(name, languageVersion) {
      if (!(name in files)) return undefined;
      if (name === FILENAME) return ts.createSourceFile(name, code, languageVersion, true);
      return sourceCache[name] || (sourceCache[name] = ts.createSourceFile(name, files[name], languageVersion, true));
    },
    getDefaultLibFileName: () => 'lib.es2022.d.ts',
    writeFile: () => {},
    getCurrentDirectory: () => '',
    getDirectories: () => [],
    fileExists: (name) => name in files,
    readFile: (name) => files[name],
    getCanonicalFileName: (name) => name,
    useCaseSensitiveFileNames: () => true,
    getNewLine: () => '\n',
  };
}

function typeErrors(code) {
  const program = ts.createProgram([FILENAME], OPTIONS, host(code));
  const source = program.getSourceFile(FILENAME);
  const found = [...program.getSyntacticDiagnostics(source), ...program.getSemanticDiagnostics(source)];
  return found.slice(0, 8).map((d) => {
    const text = ts.flattenDiagnosticMessageText(d.messageText, '\n');
    if (!d.file) return text;
    const { line, character } = d.file.getLineAndCharacterOfPosition(d.start);
    return `${FILENAME}, line ${line + 1}, column ${character + 1}: ${text}`;
  });
}

// Runs the JavaScript and waits for its promises and timers (up to the caller's time limit).
async function execute(js, stdin, write) {
  const lines = String(stdin || '').split('\n');
  if (lines[lines.length - 1] === '') lines.pop();
  const show = (value) => (typeof value === 'string' ? value : (() => {
    try { return JSON.stringify(value, null, 0) ?? String(value); } catch (e) { return String(value); }
  })());
  const log = (...args) => write(args.map(show).join(' '));
  const fakeConsole = { log, info: log, warn: log, error: log, debug: log, table: (data) => log(data) };
  let timers = 0;
  let settle = () => {};
  const idle = () => { if (timers === 0) settle(); };
  const fakeSetTimeout = (fn, ms, ...args) => {
    timers += 1;
    return setTimeout(() => { timers -= 1; try { fn(...args); } finally { idle(); } }, ms);
  };
  const fakeClearTimeout = (id) => { clearTimeout(id); timers = Math.max(0, timers - 1); idle(); };
  const intervals = new Set();
  const fakeSetInterval = (fn, ms, ...args) => { timers += 1; const id = setInterval(fn, ms, ...args); intervals.add(id); return id; };
  const fakeClearInterval = (id) => { if (intervals.delete(id)) { clearInterval(id); timers -= 1; idle(); } };
  const prompt = (message) => {
    if (message) write(String(message));
    return lines.length ? lines.shift() : null;
  };
  const program = new Function('console', 'prompt', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval',
    `"use strict"; return (async () => {\n${js}\n})();`);
  await program(fakeConsole, prompt, fakeSetTimeout, fakeClearTimeout, fakeSetInterval, fakeClearInterval);
  if (timers > 0) await new Promise((resolve) => { settle = resolve; });
}

function runtimeError(err) {
  if (!(err instanceof Error)) return `Uncaught ${String(err)}`;
  return `${err.name}: ${err.message}`;
}

self.onmessage = async (event) => {
  const { id, code, stdin } = event.data;
  if (!libs) { postMessage({ id, status: 'load_error', output: '', error: 'TypeScript could not start on this device.' }); return; }
  const errors = typeErrors(code);
  if (errors.length) {
    postMessage({ id, status: 'error', output: '', error: errors.join('\n'), compileError: true });
    return;
  }
  const js = ts.transpileModule(code, { compilerOptions: { target: OPTIONS.target, module: 0 } }).outputText;
  postMessage({ id, type: 'start' });
  let output = '';
  const write = (text) => { output += `${text}\n`; };
  try {
    await execute(js, stdin, write);
    postMessage({ id, status: 'ok', output, error: null });
  } catch (err) {
    postMessage({ id, status: 'error', output, error: runtimeError(err) });
  }
};
