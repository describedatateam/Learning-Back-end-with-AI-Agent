"""Language packs: the code runtimes a learner can keep on their device for offline use.

Each pack is a set of files that the browser downloads the first time a language runs
(Python, TypeScript, PHP, C++, SQL, the React/Tailwind libraries). The service worker keeps
them in its 'describe-runtimes' cache (learn/static/learn/js/sw.js), and the Downloads page
(/learn/downloads/) lists them: their size, whether they are on this device, a button to
download one ahead of time (before going offline) and one to remove it to free space.

A pack is found in the cache by URL prefixes. "download" says how to fetch it ahead of time:
  ('run', runner, language) - run a tiny program, so the runtime fetches everything it needs;
  ('files', None, None)     - fetch the pack's files.
Python's ready-made libraries (numpy, pandas...) are their own pack: they download when code
imports them, so that pack only lists and removes them.
"""
from pathlib import Path

from django.conf import settings
from django.templatetags.static import static
from django.utils.translation import gettext_lazy as _

VENDOR = Path(__file__).resolve().parent / 'static' / 'learn' / 'vendor'
PYODIDE = 'pyodide-314.0.8'
PYODIDE_PACKAGES = 'https://cdn.jsdelivr.net/pyodide/v314.0.8/full/'
WEB_LIBS = [
    'react-18.3.1.min.js', 'react-dom-18.3.1.min.js', 'babel-standalone-7.26.4.min.js', 'tailwindcss-browser-4.0.17.js',
]
HELLO = {
    'python': 'print("ok")\n',
    'typescript': 'console.log("ok");\n',
    'php': '<?php echo "ok";\n',
    'cpp': '#include <iostream>\nint main() { std::cout << "ok"; }\n',
}


def _mb(*names):
    """Size on disk of vendor files or folders, in MB (one decimal)."""
    total = 0
    for name in names:
        path = VENDOR / name
        if path.is_dir():
            total += sum(f.stat().st_size for f in path.iterdir() if f.is_file())
        elif path.exists():
            total += path.stat().st_size
    return round(total / 1024 ** 2, 1)


def _vendor(name):
    return static(f'learn/vendor/{name}')


def packs():
    """The packs, in the order the Downloads page shows them."""
    return [
        {
            'key': 'python', 'name': 'Python', 'icon': 'terminal', 'mb': _mb(PYODIDE),
            'used_by': _('Lab Python projects and Python flashcards.'),
            'prefixes': [_vendor(f'{PYODIDE}/')], 'download': ('run', 'py', 'python'),
        },
        {
            'key': 'python-libs', 'name': _('Python libraries'), 'icon': 'layers', 'mb': None,
            'used_by': _('numpy, pandas and other libraries download the first time your code imports them.'),
            'prefixes': [PYODIDE_PACKAGES], 'download': None, 'list_files': True,
        },
        {
            'key': 'typescript', 'name': 'TypeScript', 'icon': 'code', 'mb': _mb('typescript-5.9.3'),
            'used_by': _('Lab TypeScript projects.'),
            'prefixes': [_vendor('typescript-5.9.3/')], 'download': ('run', 'device', 'typescript'),
        },
        {
            'key': 'php', 'name': 'PHP', 'icon': 'code', 'mb': _mb('php-wasm-0.2.0'),
            'used_by': _('Lab PHP projects.'),
            'prefixes': [_vendor('php-wasm-0.2.0/')], 'download': ('run', 'device', 'php'),
        },
        {
            'key': 'cpp', 'name': 'C++', 'icon': 'square-terminal', 'mb': 20,
            'used_by': _('Lab C++ projects (the Clang compiler).'),
            'prefixes': [settings.CPP_TOOLCHAIN_URL], 'download': ('run', 'device', 'cpp'),
        },
        {
            'key': 'sql', 'name': 'SQL', 'icon': 'database', 'mb': _mb('sql-wasm-1.17.0.js', 'sql-wasm-1.17.0.wasm'),
            'used_by': _('The SQL practice box and its exercises.'),
            'prefixes': [_vendor('sql-wasm-1.17.0.js'), _vendor('sql-wasm-1.17.0.wasm')],
            'download': ('files', None, None),
        },
        {
            'key': 'web', 'name': 'React + Tailwind', 'icon': 'atom', 'mb': _mb(*WEB_LIBS),
            'used_by': _('React and Tailwind exercises and Lab projects. HTML, CSS and JavaScript need no download.'),
            'prefixes': [_vendor(name) for name in WEB_LIBS], 'download': ('files', None, None),
        },
    ]


def page_data():
    """What the Downloads page's script needs, as plain JSON-able data."""
    return [
        {
            'key': p['key'], 'prefixes': p['prefixes'], 'list_files': p.get('list_files', False),
            'download': p['download'][0] if p['download'] else None,
            'runner': p['download'][1] if p['download'] else None,
            'language': p['download'][2] if p['download'] else None,
            'hello': HELLO.get(p['download'][2], '') if p['download'] else '',
            'files': p['prefixes'] if p['download'] and p['download'][0] == 'files' else [],
        }
        for p in packs()
    ]
