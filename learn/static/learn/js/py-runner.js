/* PyRunner: run Python on this device, in a worker (py-worker.js), with a time limit.
 *
 *   PyRunner.supported()                  -> can this browser try at all?
 *   PyRunner.ready()                      -> true once Python has loaded here
 *   await PyRunner.run(code, { timeout, stdin, onPackages })
 *        onPackages(names) is called while ready-made packages (numpy, pandas...) download;
 *        the time limit starts only once the program itself starts.
 *        -> { status: 'ok' | 'error', output, error, timedOut }
 *
 * The first run downloads Python (about 13 MB, compressed by the server); the service
 * worker keeps it, so later runs start fast and work offline. run() throws if
 * Python cannot load here, so callers can fall back to the server's runner.
 */
window.PyRunner = (() => {
  const script = document.currentScript;
  const WORKER_URL = script.src.replace(/py-runner\.js.*$/, 'py-worker.js');
  let worker = null;
  let loading = null;
  let loaded = false;
  let seq = 0;
  const pending = new Map();

  function supported() {
    return typeof WebAssembly === 'object' && typeof Worker === 'function';
  }

  function stop() {
    if (worker) worker.terminate();
    worker = null;
    loading = null;
  }

  function start() {
    if (loading) return loading;
    loading = new Promise((resolve, reject) => {
      try {
        worker = new Worker(WORKER_URL, { type: 'module' });
      } catch (err) { reject(err); return; }
      worker.onmessage = (event) => {
        const data = event.data;
        if (data.type === 'ready') { loaded = true; resolve(); return; }
        if (data.type === 'load-error') { reject(new Error(data.error)); return; }
        const done = pending.get(data.id);
        if (done) done(data);
      };
      worker.onerror = (event) => {
        event.preventDefault();
        reject(new Error(event.message || 'Python worker failed'));
      };
    });
    loading.catch(() => stop());
    return loading;
  }

  async function run(code, { timeout = 10000, stdin = '', onPackages = null } = {}) {
    if (!supported()) throw new Error('No WebAssembly here');
    await start();
    return new Promise((resolve) => {
      const id = ++seq;
      let timer = null;
      const startClock = () => {
        timer = setTimeout(() => {
          pending.delete(id);
          stop();  // the only way to stop a loop that never ends; the next run starts Python again
          loaded = false;
          resolve({ status: 'error', output: '', error: null, timedOut: true });
        }, timeout);
      };
      pending.set(id, (data) => {
        if (data.type === 'packages') { if (onPackages) onPackages(data.names); return; }
        if (data.type === 'start') { startClock(); return; }
        pending.delete(id);
        clearTimeout(timer);
        resolve({ ...data, timedOut: false });
      });
      worker.postMessage({ id, code: String(code), stdin: String(stdin) });
    });
  }

  return { supported, run, ready: () => loaded, warm: () => (supported() ? start().catch(() => {}) : null) };
})();
