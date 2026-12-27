/* Runs PHP on the learner's own device with php-wasm (PHP 8.4 compiled to WebAssembly).
 *
 * A module worker, started by device-runner.js. Every program gets a fresh PHP, so one
 * run's variables and functions never leak into the next. Each answer has the same
 * shape as the Python runner's: { id, status, output, error }. fgets(STDIN) and
 * readline() read the Program input box, one line at a time.
 */
// This build of PHP is made for web pages and looks for a page when it loads. A worker has
// none, so give it an empty stand-in (PHP's console programs never use it).
self.window = self;
self.document = { addEventListener() {}, removeEventListener() {}, getElementById: () => null,
  querySelector: () => null, body: null, documentElement: { style: {} } };
const { Php } = await import('../vendor/php-wasm-0.2.0/php-wasm.module.js');

const FILENAME = 'index.php';

async function freshPhp(stdin) {
  const php = new Php();
  let output = '';
  let error = '';
  php.addEventListener('output', (event) => { output += event.detail.join(''); });
  php.addEventListener('error', (event) => { error += event.detail.join(''); });
  await php.binary;
  if (stdin) php.inputString(String(stdin).endsWith('\n') ? String(stdin) : `${stdin}\n`);
  return { php, read: () => ({ output, error }) };
}

let ready = false;
try {
  await freshPhp('');  // download and compile PHP once; the browser keeps the compiled code
  ready = true;
  postMessage({ type: 'ready' });
} catch (err) {
  postMessage({ type: 'load-error', error: String(err && err.message || err) });
}

// PHP calls the learner's file "php-wasm run script": say index.php, as the learner sees it.
function tidy(text) {
  return String(text)
    .replace(/ in (?:php-wasm run script|\/[^\s:]*):(\d+)/g, ` in ${FILENAME} on line $1`)
    .replace(/ in (?:php-wasm run script|\/[^\s]*) on line (\d+)/g, ` in ${FILENAME} on line $1`)
    .replace(/^PHP (Warning|Notice|Deprecated|Fatal error|Parse error):/gm, '$1:');
}

// The embedded PHP has no STDIN constant (only the command line has one): add it on the
// first line, so line numbers in messages still match the learner's file.
const PRELUDE = "if (!defined('STDIN')) define('STDIN', fopen('php://stdin', 'r'));";
function withPrelude(code) {
  const match = /^\s*<\?php(?=[ \t\r\n]|$)/i.exec(code);
  return match ? `${match[0]} ${PRELUDE}${code.slice(match[0].length)}` : `<?php ${PRELUDE} ?>${code}`;
}

// A fatal error is printed with the program's output: split it off, so it shows as the error.
function splitFatal(output) {
  const at = output.search(/^(Fatal error|Parse error): /m);
  return at < 0 ? [output, ''] : [output.slice(0, at), output.slice(at).trim()];
}

self.onmessage = async (event) => {
  const { id, code, stdin } = event.data;
  if (!ready) { postMessage({ id, status: 'load_error', output: '', error: 'PHP could not start on this device.' }); return; }
  try {
    const { php, read } = await freshPhp(stdin);
    postMessage({ id, type: 'start' });
    let exitCode = 0;
    try { exitCode = await php.run(withPrelude(String(code))); } catch (err) { exitCode = 255; }
    const { output, error } = read();
    const [printed, fatal] = splitFatal(tidy(output));
    const shown = printed.replace(/^\n+/, '');
    const problem = [fatal, tidy(error).trim()].filter(Boolean).join('\n')
      || (exitCode ? `PHP stopped with exit code ${exitCode}.` : '');
    postMessage({ id, status: exitCode ? 'error' : 'ok', output: shown, error: problem || null,
      compileError: fatal.startsWith('Parse error') });
  } catch (err) {
    postMessage({ id, status: 'error', output: '', error: String(err && err.message || err) });
  }
};
