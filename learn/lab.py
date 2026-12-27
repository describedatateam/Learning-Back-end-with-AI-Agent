"""The Lab: a free-play playground where a learner builds their own idea.

A Lab project is a few files of one kind. Web kinds run in the learner's browser
(learn/static/learn/js/web-runner.js) with a live preview. The console kinds run
on the learner's own device too: Python with Pyodide (py-runner.js, falling back to
the server's guarded runner), TypeScript, PHP and C++ with device-runner.js. Each
console kind names its `runner`, its one `main` file and what reads Program input.
The tutor coaches the project as a whole.
"""
import re

from django.utils.translation import gettext_lazy as _

MAX_PROJECTS = 50          # per learner
MAX_FILE_CHARS = 50000
MAX_TITLE_CHARS = 80
TOPIC_PREFIX = 'lab-'

WEB_PAGE = """<!doctype html>
<html>
<head>
  <link rel="stylesheet" href="style.css">
</head>
<body>
  <h1>Hello!</h1>
  <p>Change this page, then open Preview.</p>
  <button id="hello">Click me</button>
  <script src="script.js"></script>
</body>
</html>
"""

KINDS = {
    'web': {
        'name': 'HTML, CSS and JavaScript', 'label': _('HTML, CSS and JavaScript'),
        'blurb': _('A web page with live preview.'), 'icon': 'globe', 'libs': [], 'browser': True,
        'files': {
            'index.html': WEB_PAGE,
            'style.css': 'body {\n  font-family: system-ui, sans-serif;\n  margin: 24px;\n}\n\nh1 {\n  color: #4f46e5;\n}\n',
            'script.js': "document.querySelector('#hello').addEventListener('click', () => {\n  console.log('Hello from script.js');\n});\n",
        },
    },
    'react': {
        'name': 'React', 'label': 'React',
        'blurb': _('Components and state, written in JSX.'), 'icon': 'atom', 'libs': ['react'], 'browser': True,
        'files': {
            'index.html': '<div id="root"></div>\n',
            'style.css': 'body {\n  font-family: system-ui, sans-serif;\n  margin: 24px;\n}\n',
            'script.js': (
                'function App() {\n'
                '  const [count, setCount] = React.useState(0);\n'
                '  return (\n'
                '    <div>\n'
                '      <h1>My React app</h1>\n'
                '      <button onClick={() => setCount(count + 1)}>Clicked {count} times</button>\n'
                '    </div>\n'
                '  );\n'
                '}\n\n'
                "ReactDOM.createRoot(document.getElementById('root')).render(<App />);\n"
            ),
        },
    },
    'tailwind': {
        'name': 'Tailwind CSS', 'label': 'Tailwind CSS',
        'blurb': _('Style a page with utility classes.'), 'icon': 'palette', 'libs': ['tailwind'], 'browser': True,
        'files': {
            'index.html': (
                '<main class="p-6 font-sans">\n'
                '  <h1 class="text-3xl font-bold text-indigo-600">Hello Tailwind</h1>\n'
                '  <p class="mt-2 text-gray-600">Style with utility classes.</p>\n'
                '</main>\n'
            ),
            'script.js': '',
        },
    },
    'python': {
        'name': 'Python', 'label': 'Python',
        'blurb': _('A script that prints its output.'), 'icon': 'terminal', 'libs': [], 'browser': False,
        'runner': 'python', 'main': 'main.py', 'reads': 'input()',
        'files': {
            'main.py': 'def greet(name):\n    return f"Hello, {name}!"\n\n\nprint(greet("Describe Learn"))\n',
        },
    },
    'typescript': {
        'name': 'TypeScript', 'label': 'TypeScript',
        'blurb': _('JavaScript with types, checked before it runs.'), 'icon': 'braces', 'libs': [], 'browser': False,
        'runner': 'typescript', 'main': 'main.ts', 'reads': 'prompt()',
        'files': {
            'main.ts': (
                'type Recipe = {\n  name: string;\n  minutes: number;\n};\n\n'
                'const recipes: Recipe[] = [\n  { name: "Lentil soup", minutes: 40 },\n  { name: "Omelette", minutes: 10 },\n];\n\n'
                'function quick(list: Recipe[], limit: number): string[] {\n'
                '  return list.filter((r) => r.minutes <= limit).map((r) => r.name);\n}\n\n'
                'console.log("Quick recipes:", quick(recipes, 15));\n'
            ),
        },
    },
    'php': {
        'name': 'PHP', 'label': 'PHP',
        'blurb': _('A PHP script that prints its output.'), 'icon': 'file-code', 'libs': [], 'browser': False,
        'runner': 'php', 'main': 'index.php', 'reads': 'fgets(STDIN)',
        'files': {
            'index.php': (
                '<?php\n\nfunction greet(string $name): string {\n    return "Hello, $name!";\n}\n\n'
                '$languages = ["PHP", "SQL", "JavaScript"];\n\n'
                'echo greet("Describe Learn"), "\\n";\n'
                'foreach ($languages as $i => $language) {\n    echo ($i + 1) . ". $language\\n";\n}\n'
            ),
        },
    },
    'cpp': {
        'name': 'C++', 'label': 'C++',
        'blurb': _('A C++ program, compiled on your device.'), 'icon': 'cpu', 'libs': [], 'browser': False,
        'runner': 'cpp', 'main': 'main.cpp', 'reads': 'std::cin',
        'files': {
            'main.cpp': (
                '#include <iostream>\n#include <string>\n#include <vector>\n\n'
                'int main() {\n'
                '    std::vector<std::string> steps = {"Write", "Compile", "Run"};\n'
                '    for (std::size_t i = 0; i < steps.size(); ++i) {\n'
                '        std::cout << i + 1 << ". " << steps[i] << "\\n";\n'
                '    }\n'
                '    return 0;\n'
                '}\n'
            ),
        },
    },
}

# The extension of each file, as the editor names its mode.
MODES = {'.html': 'htmlmixed', '.css': 'css', '.js': 'javascript', '.py': 'python-plus',
         '.ts': 'text/typescript', '.php': 'application/x-httpd-php', '.cpp': 'text/x-c++src'}
# The CodeMirror 5 mode files each kind loads (the page always has Python).
CM_MODES = {
    'web': ['xml', 'javascript', 'css', 'htmlmixed'], 'react': ['xml', 'javascript', 'css', 'htmlmixed'],
    'tailwind': ['xml', 'javascript', 'css', 'htmlmixed'], 'python': [], 'typescript': ['javascript'],
    'php': ['xml', 'javascript', 'css', 'htmlmixed', 'clike', 'php'], 'cpp': ['clike'],
}


def starter_files(kind):
    return dict(KINDS[kind]['files'])


def clean_files(kind, files):
    """Keep only this kind's files, as text, cut to the size limit. Missing files come back empty."""
    files = files if isinstance(files, dict) else {}
    return {name: str(files.get(name) or '')[:MAX_FILE_CHARS] for name in KINDS[kind]['files']}


def clean_title(title):
    return re.sub(r'\s+', ' ', str(title or '')).strip()[:MAX_TITLE_CHARS]


def topic(lab):
    return f'{TOPIC_PREFIX}{lab.id}'


def lab_id(topic_name):
    rest = topic_name[len(TOPIC_PREFIX):] if topic_name.startswith(TOPIC_PREFIX) else ''
    return int(rest) if rest.isdigit() else None


def tutor_context(lab):
    """What the tutor knows about the Lab project: its kind and its idea. The code comes with each question."""
    kind = KINDS[lab.kind]
    where = {
        'python': 'on the learner\'s device with Python 3 (Pyodide; input() reads lines the learner types in a '
                  'Program input box; no network)',
        'typescript': 'on the learner\'s device: TypeScript 5.9 with strict type checking (type errors stop the '
                      'run), then the JavaScript runs as a console program (console.log; prompt() reads one line of '
                      'Program input; no DOM, no imports or npm packages)',
        'php': 'on the learner\'s device with PHP 8.4 as a console script (echo prints; fgets(STDIN) reads one '
               'line of Program input, readline() does not work; no web server, database, Composer or Laravel)',
        'cpp': 'on the learner\'s device: clang++ -std=c++20 -fno-exceptions -Wall compiles main.cpp to '
               'WebAssembly, then it runs as a console program (std::cout; std::cin reads Program input). '
               'Exceptions are switched off, so try/throw do not compile; no threads, files or network',
    }.get(kind.get('runner'), 'in the learner\'s browser')
    extra = {
        'react': ' React 18 and ReactDOM are globals (no imports or exports); script.js holds JSX.',
        'tailwind': ' The page loads Tailwind CSS v4, so index.html uses utility classes.',
    }.get(lab.kind, '')
    return (
        f'<lab title="{lab.title}" kind="{kind["name"]}">\n'
        'Right now the learner is in the Lab, a free-play playground where they build their own idea, not a '
        f'graded exercise. Their files run {where}.{extra} There are no tests to pass.\n'
        'Be a project coach: help them shape the idea into small steps, suggest the next step that fits what '
        'they have, explain errors in plain words, and review their code when they ask. Show short examples '
        'with different names rather than writing the whole project for them; write a full file only if they '
        'ask for it outright. Many learners use a phone, so keep code examples short. '
        'Reply in the language the learner writes in; code and technical names stay in English.\n'
        + (f'<idea>{lab.idea}</idea>\n' if lab.idea else '')
        + '</lab>'
    )


def build_turn(question, files=None, output=None, max_chars=20000):
    """The learner's question with a snapshot of their files and the latest output."""
    if not isinstance(files, dict) or not files:
        return question
    code = '\n\n'.join(f'--- {name} ---\n{str(text)}' for name, text in files.items())[:max_chars]
    state = f'<lab_files>\n{code}\n</lab_files>\n'
    if output:
        state += f'<last_output>\n{str(output)[:4000]}\n</last_output>\n'
    return f'{state}\n{question}'
