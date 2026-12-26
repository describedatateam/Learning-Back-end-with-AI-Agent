/* Runs Python on the learner's own device with Pyodide (CPython compiled to WebAssembly).
 *
 * A module worker, started by py-runner.js. It loads Python once, then runs each
 * program it is sent in a fresh namespace and answers { id, status, output, error },
 * the same shape the server's runner returns. py-runner.js stops this worker
 * when a program runs too long.
 */
import { loadPyodide } from '../vendor/pyodide-314.0.8/pyodide.module.js';

const FILENAME = 'main.py';
let pyodide;

try {
  pyodide = await loadPyodide();
  postMessage({ type: 'ready' });
} catch (err) {
  postMessage({ type: 'load-error', error: String(err && err.message || err) });
}

// Keep only the traceback lines that point at the learner's own file, like the server does.
function shortError(message) {
  const lines = String(message).trimEnd().split('\n');
  const last = lines[lines.length - 1];
  const frames = [];
  for (let i = 0; i < lines.length - 1; i++) {
    if (lines[i].includes(`File "${FILENAME}"`)) {
      frames.push(lines[i].replace(`File "${FILENAME}", `, `${FILENAME}, `));
      const next = lines[i + 1] || '';
      if (next.startsWith('    ') && !next.trim().startsWith('File ')) frames.push(next);
    }
  }
  const trace = frames.slice(-6).join('\n');
  return last + (trace ? `\n\n${trace}` : '');
}

self.onmessage = (event) => {
  const { id, code, stdin } = event.data;
  if (!pyodide) { postMessage({ id, status: 'load_error', output: '', error: 'Python could not start on this device.' }); return; }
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
    result = { status: 'error', output, error: shortError(err && err.message || err) };
  } finally {
    namespace.destroy();
  }
  postMessage({ id, ...result });
};
