/* Runs Python on the learner's own device with Pyodide (CPython compiled to WebAssembly).
 *
 * A module worker, started by py-runner.js. It loads Python once, then runs each
 * program it is sent in a fresh namespace and answers { id, status, output, error },
 * the same shape the server's runner returns. py-runner.js stops this worker
 * when a program runs too long.
 *
 * Imports of Pyodide's ready-made packages (numpy, pandas, matplotlib...) are fetched
 * from Pyodide's CDN the first time; the service worker keeps them for offline use.
 */
import { loadPyodide } from '../vendor/pyodide-314.0.8/pyodide.module.js';

const FILENAME = 'main.py';
const VERSION = '314.0.8';  // must match the folder above
const PACKAGES_URL = `https://cdn.jsdelivr.net/pyodide/v${VERSION}/full/`;
let pyodide;

try {
  pyodide = await loadPyodide({ packageBaseUrl: PACKAGES_URL });
  postMessage({ type: 'ready' });
} catch (err) {
  postMessage({ type: 'load-error', error: String(err && err.message || err) });
}

// Keep only the traceback lines that point at the learner's own file, like the server does.
function shortError(message) {
  const lines = String(message).trimEnd().split('\n');
  const frames = [];
  let end = 0;  // where the last frame ends: the error itself is everything after it
  lines.forEach((line, i) => {
    if (!line.startsWith('  File ')) return;
    end = i + 1;
    if ((lines[i + 1] || '').startsWith('    ')) end = i + 2;
    if (!line.includes(`File "${FILENAME}"`)) return;
    frames.push(line.replace(`File "${FILENAME}", `, `${FILENAME}, `));
    if (end === i + 2) frames.push(lines[i + 1]);
  });
  const error = lines.slice(end).join('\n').trim() || lines[lines.length - 1];
  const trace = frames.slice(-6).join('\n');
  return error + (trace ? `\n\n${trace}` : '');
}

self.onmessage = async (event) => {
  const { id, code, stdin } = event.data;
  if (!pyodide) { postMessage({ id, status: 'load_error', output: '', error: 'Python could not start on this device.' }); return; }
  try {
    await pyodide.loadPackagesFromImports(code, {
      messageCallback: (message) => {
        const loading = /^Loading (.+)/.exec(message);
        if (loading) postMessage({ id, type: 'packages', names: loading[1] });
      },
      errorCallback: () => {},
    });
  } catch (err) {
    // Offline, or the package isn't one Pyodide has: the import below says which module is missing.
  }
  postMessage({ id, type: 'start' });
  let output = '';
  const write = (text) => { output += `${text}\n`; };
  const lines = String(stdin || '').split('\n');
  if (lines[lines.length - 1] === '') lines.pop();
  pyodide.setStdout({ batched: write });
  pyodide.setStderr({ batched: write });
  pyodide.setStdin({ stdin: () => (lines.length ? lines.shift() : undefined), autoEOF: true });
  const namespace = pyodide.globals.get('dict')();
  namespace.set('__name__', '__main__');
  let result;
  try {
    pyodide.runPython(code, { globals: namespace, filename: FILENAME });
    result = { status: 'ok', output, error: null };
  } catch (err) {
    let message = String(err && err.message || err);
    // A ready-made package that didn't download (offline): keep the plain error and let the page explain.
    const notFetched = /is included in the Pyodide distribution/.test(message);
    if (notFetched) message = message.replace(/\n(The module|You can install|  await |See https:\/\/pyodide)[^\n]*/g, '');
    result = { status: 'error', output, error: shortError(message), packageMissing: notFetched };
  } finally {
    namespace.destroy();
  }
  postMessage({ id, ...result });
};
