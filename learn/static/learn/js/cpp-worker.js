/* Compiles and runs C++ on the learner's own device with Clang (YoWASP's build of LLVM for WebAssembly).
 *
 * A module worker, started by device-runner.js. Clang is large (about 20 MB to download),
 * so it comes from a CDN the first time and the service worker keeps it for offline use.
 * The folder it comes from is the worker's ?base= parameter (settings.CPP_TOOLCHAIN_URL,
 * passed on by the page), so a server can host its own copy.
 *
 * For each program: clang++ main.cpp -> main.wasm (C++20, the standard library included),
 * then main.wasm runs here on a small WASI layer: cout/cerr go to the output, cin reads
 * the Program input box. Answers { id, status, output, error } like the Python runner.
 */
const BASE = new URL(self.location.href).searchParams.get('base');
const FILENAME = 'main.cpp';
let runClang = null;

try {
  ({ runClang } = await import(`${BASE}bundle.js`));
  postMessage({ type: 'ready' });
} catch (err) {
  postMessage({ type: 'load-error', error: String(err && err.message || err) });
}

const decoder = new TextDecoder();
const encoder = new TextEncoder();

async function compile(code, onProgress) {
  let messages = '';
  const keep = (bytes) => { if (bytes) messages += decoder.decode(bytes, { stream: true }); };
  try {
    const files = await runClang(
      ['clang++', '-std=c++20', '-O1', '-fno-exceptions', '-Wall', '-fno-color-diagnostics', '-ferror-limit=8',
        FILENAME, '-o', 'main.wasm'],
      { [FILENAME]: code },
      { stdout: keep, stderr: keep, fetchProgress: onProgress });
    return { wasm: files['main.wasm'], messages };
  } catch (err) {
    if (err && typeof err.code === 'number') return { wasm: null, messages };  // clang exited: the messages say why
    throw err;
  }
}

// Clang's messages, without the paths it was given and the summary line.
function tidy(messages) {
  return messages.replace(/^\/?(?:[\w.-]+\/)*main\.cpp:/gm, `${FILENAME}:`)
    .replace(/^clang\+\+: error: linker command failed.*$/m, '')
    .replace(/^\d+ errors? generated\.\s*$/m, '').trim();
}

class ProgramExit extends Error {
  constructor(code) { super(`exit ${code}`); this.code = code; }
}

// Just enough WASI (preview 1) for a console program: standard streams, clocks, random numbers, exit.
function wasi(stdin, write) {
  let memory = null;
  const view = () => new DataView(memory.buffer);
  const bytes = () => new Uint8Array(memory.buffer);
  let input = encoder.encode(String(stdin || ''));
  const SUCCESS = 0, EBADF = 8, ENOSYS = 52;
  const imports = {
    args_sizes_get(argc, size) { view().setUint32(argc, 1, true); view().setUint32(size, 5, true); return SUCCESS; },
    args_get(argv, buffer) { view().setUint32(argv, buffer, true); bytes().set(encoder.encode('main\0'), buffer); return SUCCESS; },
    environ_sizes_get(count, size) { view().setUint32(count, 0, true); view().setUint32(size, 0, true); return SUCCESS; },
    environ_get() { return SUCCESS; },
    fd_write(fd, iovs, count, written) {
      if (fd !== 1 && fd !== 2) return EBADF;
      let total = 0;
      for (let i = 0; i < count; i += 1) {
        const ptr = view().getUint32(iovs + i * 8, true), len = view().getUint32(iovs + i * 8 + 4, true);
        write(fd, bytes().slice(ptr, ptr + len));
        total += len;
      }
      view().setUint32(written, total, true);
      return SUCCESS;
    },
    fd_read(fd, iovs, count, read) {
      if (fd !== 0) return EBADF;
      let total = 0;
      for (let i = 0; i < count && input.length; i += 1) {
        const ptr = view().getUint32(iovs + i * 8, true), len = view().getUint32(iovs + i * 8 + 4, true);
        const chunk = input.subarray(0, len);
        bytes().set(chunk, ptr);
        input = input.subarray(chunk.length);
        total += chunk.length;
      }
      view().setUint32(read, total, true);
      return SUCCESS;
    },
    fd_fdstat_get(fd, stat) {
      if (fd > 2) return EBADF;
      bytes().fill(0, stat, stat + 24);
      view().setUint8(stat, 2);  // a character device, like a terminal
      return SUCCESS;
    },
    fd_prestat_get() { return EBADF; },  // no folders: the program has no files to open
    fd_prestat_dir_name() { return EBADF; },
    fd_close() { return SUCCESS; },
    fd_seek() { return 70; /* ESPIPE */ },
    clock_time_get(id, precision, out) {
      const now = id === 0 ? BigInt(Date.now()) * 1000000n : BigInt(Math.round(performance.now() * 1e6));
      view().setBigUint64(out, now, true);
      return SUCCESS;
    },
    clock_res_get(id, out) { view().setBigUint64(out, 1000n, true); return SUCCESS; },
    random_get(ptr, len) { crypto.getRandomValues(bytes().subarray(ptr, ptr + len)); return SUCCESS; },
    sched_yield() { return SUCCESS; },
    proc_exit(code) { throw new ProgramExit(code); },
  };
  const layer = new Proxy(imports, { get: (target, name) => target[name] || (() => ENOSYS) });
  return { layer, setMemory: (m) => { memory = m; } };
}

async function execute(wasm, stdin) {
  let output = '';
  let errors = '';
  const write = (fd, chunk) => {
    const text = decoder.decode(chunk);
    if (fd === 1) output += text; else errors += text;
  };
  const { layer, setMemory } = wasi(stdin, write);
  const { instance } = await WebAssembly.instantiate(wasm, { wasi_snapshot_preview1: layer });
  setMemory(instance.exports.memory);
  let exitCode = 0;
  try {
    instance.exports._start();
  } catch (err) {
    if (err instanceof ProgramExit) exitCode = err.code;
    else return { output, error: (errors ? `${errors}\n` : '') + crashMessage(err), failed: true };
  }
  const error = errors.trim() || (exitCode ? `Your program ended with exit code ${exitCode}.` : null);
  return { output, error: error || null, failed: Boolean(exitCode) };
}

function crashMessage(err) {
  const text = String(err && err.message || err);
  if (/unreachable/.test(text)) return 'Your program crashed (for example a failed assert, std::abort or an exception that nothing caught).';
  if (/out of bounds/.test(text)) return 'Your program read or wrote memory it does not own (an index past the end of an array, or a bad pointer).';
  if (/call stack/i.test(text)) return 'Your program called functions too deeply (endless recursion?).';
  return `Your program crashed: ${text}`;
}

self.onmessage = async (event) => {
  const { id, code, stdin } = event.data;
  if (!runClang) { postMessage({ id, status: 'load_error', output: '', error: 'C++ could not start on this device.' }); return; }
  try {
    const progress = ({ totalLength, doneLength }) => postMessage({ id, type: 'progress', done: doneLength, total: totalLength });
    postMessage({ id, type: 'compiling' });
    const { wasm, messages } = await compile(String(code), progress);
    if (!wasm) { postMessage({ id, status: 'error', output: '', error: tidy(messages), compileError: true }); return; }
    postMessage({ id, type: 'start' });
    const result = await execute(wasm, stdin);
    const warnings = tidy(messages);
    postMessage({ id, status: result.failed ? 'error' : 'ok', output: result.output,
      error: result.error, warnings: warnings || null });
  } catch (err) {
    postMessage({ id, status: 'load_error', output: '', error: String(err && err.message || err) });
  }
};
