Pyodide 314.0.8 (https://github.com/pyodide/pyodide, MPL-2.0, see LICENSE.txt), the core files only
from the npm package "pyodide". Used by learn/js/py-worker.js to run Python on the learner's device.

One change: pyodide.mjs and pyodide.asm.mjs are renamed to *.module.js (and the one reference to
pyodide.asm.mjs inside pyodide.module.js updated), because some static file servers send .mjs with a
type browsers refuse for module scripts. To upgrade: copy the same files from the new package into a
new pyodide-<version> folder, repeat the rename, and update the import in py-worker.js.
