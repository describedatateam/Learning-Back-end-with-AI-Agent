/* DeviceRunner: run TypeScript, PHP or C++ on this device, each in its own worker, with a time limit.
 *
 *   DeviceRunner.supported()                    -> can this browser try at all?
 *   DeviceRunner.ready(language)                -> true once that language has loaded here
 *   DeviceRunner.size(language)                 -> about how many MB the first run downloads
 *   await DeviceRunner.run(language, code, { timeout, stdin, onStatus })
 *        onStatus({ stage: 'compiling' }) or ({ stage: 'downloading', done, total }) while it gets ready;
 *        the time limit starts only once the program itself starts.
 *        -> { status: 'ok' | 'error', output, error, timedOut, compileError, warnings }
 *
 * Python has its own runner (py-runner.js). The first run of each language downloads it;
 * the service worker keeps it (cache 'describe-runtimes'), so later runs work offline.
 * run() throws if the language cannot load here.
 */
window.DeviceRunner = (() => {
  const script = document.currentScript;
  const JS = script.src.replace(/device-runner\.js.*$/, '');
  const CPP_BASE = script.dataset.cppToolchain || 'https://cdn.jsdelivr.net/npm/@yowasp/clang@22.0.0-git20695-13/gen/';
  const LANGUAGES = {
    typescript: { url: `${JS}ts-worker.js`, module: false, mb: 2 },
    php: { url: `${JS}php-worker.js`, module: true, mb: 4 },
    cpp: { url: `${JS}cpp-worker.js?base=${encodeURIComponent(CPP_BASE)}`, module: true, mb: 20 },
  };
  const state = {};  // language -> { worker, loading, loaded, pending }
  let seq = 0;

  function supported() {
    return typeof WebAssembly === 'object' && typeof Worker === 'function';
  }

  function slot(language) {
    if (!LANGUAGES[language]) throw new Error(`No device runner for ${language}`);
    return state[language] || (state[language] = { worker: null, loading: null, loaded: false, pending: new Map() });
  }

  function stop(language) {
    const s = slot(language);
    if (s.worker) s.worker.terminate();
    s.worker = null;
    s.loading = null;
    s.loaded = false;
  }

  function start(language) {
    const s = slot(language);
    if (s.loading) return s.loading;
    const { url, module } = LANGUAGES[language];
    s.loading = new Promise((resolve, reject) => {
      try {
        s.worker = new Worker(url, module ? { type: 'module' } : {});
      } catch (err) { reject(err); return; }
      s.worker.onmessage = (event) => {
        const data = event.data;
        if (data.type === 'ready') { s.loaded = true; resolve(); return; }
        if (data.type === 'load-error') { reject(new Error(data.error)); return; }
        const done = s.pending.get(data.id);
        if (done) done(data);
      };
      s.worker.onerror = (event) => {
        event.preventDefault();
        reject(new Error(event.message || `${language} worker failed`));
      };
    });
    s.loading.catch(() => stop(language));
    return s.loading;
  }

  async function run(language, code, { timeout = 10000, stdin = '', onStatus = null } = {}) {
    if (!supported()) throw new Error('No WebAssembly here');
    await start(language);
    const s = slot(language);
    return new Promise((resolve, reject) => {
      const id = ++seq;
      let timer = null;
      const finish = (result) => { s.pending.delete(id); clearTimeout(timer); resolve(result); };
      s.pending.set(id, (data) => {
        if (data.type === 'compiling') { if (onStatus) onStatus({ stage: 'compiling' }); return; }
        if (data.type === 'progress') { if (onStatus) onStatus({ stage: 'downloading', done: data.done, total: data.total }); return; }
        if (data.type === 'start') {
          timer = setTimeout(() => {
            stop(language);  // the only way to stop a loop that never ends; the next run starts it again
            finish({ status: 'error', output: '', error: null, timedOut: true });
          }, timeout);
          return;
        }
        if (data.status === 'load_error') { s.pending.delete(id); stop(language); reject(new Error(data.error)); return; }
        finish({ ...data, timedOut: false });
      });
      s.worker.postMessage({ id, code: String(code), stdin: String(stdin) });
    });
  }

  return {
    supported, run,
    ready: (language) => slot(language).loaded,
    size: (language) => LANGUAGES[language].mb,
    warm: (language) => (supported() ? start(language).catch(() => {}) : null),
  };
})();
