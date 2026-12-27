"""What learners can practise in each language or framework, and the picture on each path card.

LANGUAGES is the one list behind the hands-on/reading badge on every path card,
the live hint under the Generate page's skill box, the "What you can practise"
panel and the Supported languages page. Change a language here and all four follow.

`mode` says where its code will run: SERVER (the Python runner), BROWSER (the
browser runner, learn/static/learn/js/web-runner.js), LAB (runs on the learner's device in the
Lab, learn/static/learn/js/device-runner.js, with no graded exercises yet) or READING (no
runner: lessons, slides and quizzes only). `device` says whether it can be practised on a phone (PHONE), is BEST on a computer
(an outside service such as a trial account) or needs a COMPUTER (software to install);
`setup` says what to get; `offline` is True when its practice works with no internet once the
path is saved for offline (browser runners) or the tools are installed. learn/devices.py turns these into the phone/computer flags.
`ready` is True once learners get auto-graded exercises in it today,
in featured paths or in the exercises written into generated paths.
Frameworks without a runner (Laravel, Flutter, C#, Java and so on) can still be
generated; they just stay reading and quizzes until a sandbox is wanted.
"""
import re

from django.utils.translation import gettext_lazy as _

SERVER, BROWSER, LAB, READING = 'server', 'browser', 'lab', 'reading'
PHONE, BEST, COMPUTER = 'phone', 'best', 'computer'  # where it can be learned; see learn/devices.py
SNOWFLAKE_ACCOUNT = _('A free Snowflake trial account (no download; its website is easier on a computer)')
HANDS_ON, SOON = 'hands-on', 'soon'  # a path's badge: HANDS_ON, SOON or READING

LANGUAGES = [
    # key, name, mode, ready, art, aliases (lower case; Arabic names too, since learners type in Arabic)
    {'key': 'python', 'name': 'Python', 'mode': SERVER, 'ready': True, 'art': 'terminal',
     'device': PHONE, 'offline': False, 'setup': '',
     'aliases': ['python', 'py', 'pandas', 'numpy', 'بايثون']},
    {'key': 'django', 'name': 'Django', 'mode': SERVER, 'ready': True, 'art': 'tasks',
     'device': PHONE, 'offline': False, 'setup': '',
     'aliases': ['django', 'جانغو', 'دجانغو']},
    {'key': 'drf', 'name': 'Django REST Framework', 'mode': SERVER, 'ready': True, 'art': 'api',
     'device': PHONE, 'offline': False, 'setup': '',
     'aliases': ['django rest framework', 'rest framework', 'drf', 'rest api']},
    {'key': 'sql', 'name': 'SQL', 'mode': BROWSER, 'ready': False, 'art': 'table',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['sql', 'sqlite', 'postgres', 'postgresql', 'mysql', 'database', 'databases', 'قواعد البيانات']},
    {'key': 'html', 'name': 'HTML', 'mode': BROWSER, 'ready': True, 'art': 'page',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['html', 'html5', 'web page', 'semantic html']},
    {'key': 'css', 'name': 'CSS', 'mode': BROWSER, 'ready': True, 'art': 'style',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['css', 'css3', 'tailwind', 'tailwind css', 'bootstrap', 'sass', 'scss', 'flexbox', 'grid layout']},
    {'key': 'javascript', 'name': 'JavaScript', 'mode': BROWSER, 'ready': True, 'art': 'quiz',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['javascript', 'js', 'dom', 'es6', 'جافاسكربت', 'جافا سكربت']},
    {'key': 'react', 'name': 'React', 'mode': BROWSER, 'ready': True, 'art': 'components',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['react', 'reactjs', 'react.js', 'jsx', 'رياكت']},
    {'key': 'git', 'name': 'Git and GitHub', 'mode': READING, 'ready': False, 'art': 'git',
     'device': COMPUTER, 'offline': True, 'setup': _('Git installed on a computer (Termux can run it on Android)'),
     'aliases': ['git', 'github', 'version control']},
    {'key': 'typescript', 'name': 'TypeScript', 'mode': LAB, 'ready': False, 'art': 'code',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['typescript', 'ts', 'تايب سكربت']},
    {'key': 'node', 'name': 'Node.js and Express', 'mode': READING, 'ready': False, 'art': 'api',
     'device': COMPUTER, 'offline': True, 'setup': _('Node.js installed on a computer'),
     'aliases': ['node', 'nodejs', 'node.js', 'express', 'expressjs']},
    {'key': 'vue', 'name': 'Vue and Angular', 'mode': READING, 'ready': False, 'art': 'components',
     'device': COMPUTER, 'offline': False, 'setup': _('Node.js and npm installed on a computer'),
     'aliases': ['vue', 'vuejs', 'angular', 'svelte', 'next.js', 'nextjs']},
    {'key': 'php', 'name': 'PHP', 'mode': LAB, 'ready': False, 'art': 'app',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['php', 'بي اتش بي']},
    {'key': 'laravel', 'name': 'Laravel', 'mode': READING, 'ready': False, 'art': 'app',
     'device': COMPUTER, 'offline': True, 'setup': _('PHP and Composer installed on a computer'),
     'aliases': ['laravel', 'لارافيل']},
    {'key': 'mobile', 'name': 'Flutter, React Native, Kotlin, Swift', 'mode': READING, 'ready': False, 'art': 'mobile',
     'device': COMPUTER, 'offline': True, 'setup': _('Flutter or Android Studio on a computer (Swift needs a Mac with Xcode)'),
     'aliases': ['flutter', 'dart', 'react native', 'kotlin', 'swift', 'android', 'ios', 'mobile', 'فلاتر']},
    {'key': 'cpp', 'name': 'C and C++', 'mode': LAB, 'ready': False, 'art': 'code',
     'device': PHONE, 'offline': True, 'setup': '',
     'aliases': ['c', 'c++', 'cpp', 'سي بلس بلس']},
    {'key': 'compiled', 'name': 'C#, Java, Go, Rust', 'mode': READING, 'ready': False, 'art': 'code',
     'device': COMPUTER, 'offline': True, 'setup': _('A compiler or SDK on a computer (.NET, a JDK, Go or Rust)'),
     'aliases': ['c#', 'csharp', '.net', 'dotnet', 'java', 'spring', 'golang', 'go language', 'rust']},
    {'key': 'snowflake', 'name': 'Snowflake', 'mode': READING, 'ready': False, 'art': 'table',
     'device': BEST, 'offline': False, 'setup': SNOWFLAKE_ACCOUNT,
     'aliases': ['snowflake', 'snowpark', 'snowpro', 'snowsight', 'سنوفليك']},
    {'key': 'data', 'name': 'Data analysis', 'mode': READING, 'ready': False, 'art': 'dashboard',
     'device': COMPUTER, 'offline': True, 'setup': _('Excel, Power BI Desktop (Windows only) or Tableau Public on a computer'),
     'aliases': ['data analysis', 'data analytics', 'excel', 'power bi', 'tableau', 'statistics']},
]
BY_KEY = {lang['key']: lang for lang in LANGUAGES}

MODE_LABELS = {
    SERVER: _('Hands-on, checked on the server'),
    BROWSER: _('Hands-on in your browser'),
    LAB: _('Runs on your device in the Lab'),
    READING: _('Lessons, slides and quizzes'),
}

# The capstone picture on each catalog path card. Generated paths use their language's picture.
ART_BY_SLUG = {
    'backend-developer': 'api', 'frontend-developer': 'page', 'fullstack-developer': 'app',
    'python-basics': 'terminal', 'javascript-fundamentals': 'quiz', 'git-github': 'git', 'sql-basics': 'table',
    'django-foundations': 'tasks', 'django-rest-framework': 'api', 'advanced-django': 'shield',
    'html-css-foundations': 'page', 'dynamic-javascript': 'dashboard', 'fullstack-integration': 'app',
    'snowflake-data-engineering': 'table',
}
ARTS = {'api', 'page', 'app', 'terminal', 'git', 'table', 'quiz', 'dashboard', 'tasks', 'style', 'components',
        'mobile', 'code', 'shield'}


def _pattern(alias):
    # Whole words only, so "c" doesn't match "css" and "go" doesn't match "django".
    return re.compile(r'(?<![\w+#.])' + re.escape(alias) + r'(?![\w+#])')


_ALIASES = sorted(((alias, lang) for lang in LANGUAGES for alias in lang['aliases']), key=lambda a: -len(a[0]))
_PATTERNS = [(_pattern(alias), lang) for alias, lang in _ALIASES]


def find_languages(text):
    """The languages named in some text, in the order they appear. Longer names win ("react native" over "react")."""
    text = (text or '').lower()
    found = {}
    for pattern, lang in _PATTERNS:
        match = pattern.search(text)
        if match:
            if lang['key'] not in found or match.start() < found[lang['key']][0]:
                found[lang['key']] = (match.start(), lang)
            text = text[:match.start()] + ' ' * len(match.group()) + text[match.end():]  # don't count it twice
    return [lang for _, lang in sorted(found.values(), key=lambda f: f[0])]


def path_languages(path):
    """Languages a path teaches, from its courses (and for a generated path, what the learner asked for)."""
    texts = [course.language for course in path.courses.all()]
    if path.ai_generated:  # what the learner asked for comes first: it picks the picture
        texts.insert(0, (path.request or {}).get('skill', ''))
    langs = []
    for lang in find_languages(' , '.join(texts)) or find_languages(path.title):
        if lang not in langs:
            langs.append(lang)
    return langs


def practice(path, exercise_count=0):
    """The badge for a path card: HANDS_ON today, hands-on SOON, or READING (lessons, slides and quizzes)."""
    if exercise_count:
        return HANDS_ON
    if path.kind == path.JOB:
        return SOON
    if path.ai_generated:  # its exercises were written and checked when it was made: none passed the check
        return READING
    langs = path_languages(path)
    return SOON if any(lang['mode'] != READING for lang in langs) else READING


def art_for(path):
    if path.slug in ART_BY_SLUG:
        return ART_BY_SLUG[path.slug]
    langs = path_languages(path)
    return langs[0]['art'] if langs else 'code'


def hint_data():
    """What the Generate page's live hint needs: every alias with its language's name and mode."""
    return {'languages': [{'name': lang['name'], 'mode': lang['mode'], 'ready': lang['ready'],
                           'aliases': lang['aliases']} for lang in LANGUAGES]}


def grouped():
    """LANGUAGES grouped by mode, for the panel and the page."""
    return [(mode, MODE_LABELS[mode], [lang for lang in LANGUAGES if lang['mode'] == mode])
            for mode in (SERVER, BROWSER, LAB, READING)]


def by_device():
    """LANGUAGES, phone-friendly first, each with `device_info` for the flag (learn/_device.html)."""
    rank = {PHONE: 0, BEST: 1, COMPUTER: 2}
    return [dict(lang, device_info={'level': lang['device']})
            for lang in sorted(LANGUAGES, key=lambda lang: rank[lang['device']])]


# --- Catalog filters -------------------------------------------------------

def length_band(hours):
    return 'short' if hours < 10 else 'medium' if hours <= 30 else 'long'


def filter_data(skill, jobs=()):
    """What the catalog filters match a skill path card on (see catalog.html)."""
    path = skill.path
    return {
        'langs': ' '.join(lang['key'] for lang in path_languages(path)),
        'level': path.level or '',
        'length': length_band(path.hours),
        'practice': practice(path, skill.exercise_count),
        'progress': {'done': 'done', 'skipped': 'done', 'progress': 'progress'}.get(skill.status, 'new'),
        'jobs': ' '.join(jobs),
        **device_levels(path),
    }


def device_levels(path):
    from .devices import path_device  # devices imports this module
    device = path_device(path)
    return {'device': device['level'], 'offline': device['offline']}
