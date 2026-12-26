"""Phone or computer: whether each course, project and path can be learned on a phone.

Some learners have only a phone, so every course says up front whether it is fully
learnable there. A course is:

  PHONE     everything (lessons, slides, quizzes, tutor and practice) runs inside Describe
  BEST      lessons work on a phone, but the practice happens in another service
            (a free account, say) that is hard to use on a small screen
  COMPUTER  the practice needs software installed on a computer

The level comes from the course's language in learn/languages.py (`device` and
`setup` on each language), unless COURSES below overrides it for one course whose
practice needs more than its language suggests (deploying, or calling a real API).
Projects follow PROJECTS, or the path's languages. A path sums up its parts:
PHONE when all are, COMPUTER when all need one, otherwise SOME.

`sandbox` says whether the code in a course runs in Describe at all: 'yes' (the
server or browser runner), 'partly' (only plain SQL, in the SQL practice box) or
'no' (no runner for that language here).
"""
from django.utils.translation import gettext_lazy as _

from . import languages, sql_practice
from .languages import BEST, COMPUTER, PHONE, READING, SNOWFLAKE_ACCOUNT

SOME = 'some'  # a path whose parts differ
OFFLINE, ONLINE = 'offline', 'online'  # a path's practice: all OFFLINE once saved, all ONLINE, or SOME
_RANK = {PHONE: 0, BEST: 1, COMPUTER: 2}

LABELS = {
    PHONE: _('Works on a phone'),
    BEST: _('Best on a computer'),
    COMPUTER: _('Needs a computer'),
    SOME: _('Some parts need a computer'),
}

_DJANGO_PROJECT = _('Python and Django installed on a computer, or a free PythonAnywhere account opened on a computer')

# Courses whose practice needs more than their language does. Keyed by course title (unique in catalog.json).
COURSES = {
    'Connecting front end to Django REST API': {
        'level': BEST, 'offline': False, 'sandbox': 'partly',
        'note': _('The lessons and quizzes work on a phone. The practice calls your own Django API, which runs on a computer or a hosting account.'),
        'needs': [_DJANGO_PROJECT]},
    'Full-stack authentication and authorization': {
        'level': BEST, 'offline': False, 'sandbox': 'partly',
        'note': _('The lessons and quizzes work on a phone. Logging in for real needs your own Django API running on a computer or a hosting account.'),
        'needs': [_DJANGO_PROJECT]},
    'Full-stack application deployment': {
        'level': COMPUTER, 'offline': False, 'sandbox': 'no',
        'note': _('Deploying means typing commands in a terminal and editing settings on a hosting site, which is hard on a phone.'),
        'needs': [_('A computer with a terminal'), _('A free hosting account (PythonAnywhere or Render)')]},
    'Advanced data engineering: DevOps and observability': {
        'level': COMPUTER, 'offline': False, 'sandbox': 'no',
        'note': _('This course deploys Snowflake code from Git with GitHub Actions and the Snowflake CLI, which you install on a computer.'),
        'needs': [SNOWFLAKE_ACCOUNT, _('Git and the Snowflake CLI installed on a computer'), _('A free GitHub account')]},
}

# Projects that need more than their path's courses. Keyed by path slug.
PROJECTS = {
    'django-foundations': {'level': COMPUTER, 'needs': [_DJANGO_PROJECT]},
    'django-rest-framework': {'level': COMPUTER, 'needs': [_DJANGO_PROJECT]},
    'advanced-django': {'level': COMPUTER, 'needs': [_DJANGO_PROJECT]},
    'fullstack-integration': {'level': COMPUTER, 'needs': [_DJANGO_PROJECT]},
    'snowflake-data-engineering': {'level': COMPUTER, 'needs': [
        SNOWFLAKE_ACCOUNT, _('Git installed on a computer'), _('A free GitHub account')]},
    # job path capstones
    'backend-developer': {'level': COMPUTER, 'needs': [_DJANGO_PROJECT]},
    'fullstack-developer': {'level': COMPUTER, 'needs': [_DJANGO_PROJECT]},
    'frontend-developer': {'level': PHONE, 'needs': []},  # built in the Lab, published with its GitHub button
}

PROJECT_NOTE = {
    PHONE: _('You can build it in the Lab on a phone.'),
    BEST: _('You can start it on a phone, but a computer makes it much easier.'),
    COMPUTER: _('You build this project on a computer.'),
}


def _worst(levels):
    return max(levels, key=_RANK.get) if levels else PHONE


def _dedupe(items):
    out = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


def _from_languages(langs):
    """Level, sandbox and setup for some languages: the hardest one wins."""
    if not langs:
        return {'level': PHONE, 'sandbox': 'yes', 'needs': [], 'langs': [], 'offline': True}
    level = _worst([lang['device'] for lang in langs])
    no_runner = [lang for lang in langs if lang['mode'] == READING]
    sandbox = 'no' if len(no_runner) == len(langs) else 'partly' if no_runner else 'yes'
    return {'level': level, 'sandbox': sandbox, 'needs': _dedupe(lang['setup'] for lang in langs),
            'langs': [lang['name'] for lang in no_runner], 'offline': all(lang['offline'] for lang in langs)}


def course_device(course):
    """{'level', 'sandbox', 'needs', 'note', 'langs', 'offline'} for one course.

    `langs`: its languages with no runner here. `offline`: its practice works without internet
    once the path is saved for offline (lessons and quizzes always do; the tutor never does).
    """
    langs = languages.find_languages(course.language) or languages.find_languages(course.title) \
        or languages.path_languages(course.path)
    info = _from_languages(langs)
    info['note'] = ''
    if info['sandbox'] == 'no' and _has_sql_practice(course):
        info['sandbox'] = 'partly'  # the SQL practice box runs its plain SQL
    override = COURSES.get(course.title)
    if override and not course.path.ai_generated:
        info.update({k: v for k, v in override.items()})
    return info


def _has_sql_practice(course):
    return any(sql_practice.for_chapter(chapter.slug) for chapter in course.chapters.all())


def project_device(path):
    """{'level', 'needs', 'note'} for a skill path's project or a job path's capstone."""
    if path.slug in PROJECTS and not path.ai_generated:
        info = dict(PROJECTS[path.slug])
    else:
        info = _from_languages(languages.path_languages(path))
        info = {'level': info['level'], 'needs': info['needs']}
    info['note'] = PROJECT_NOTE[info['level']]
    return info


def _sum_up(levels, needs):
    if all(level == PHONE for level in levels):
        level = PHONE
    elif all(level == COMPUTER for level in levels):
        level = COMPUTER
    else:
        level = SOME
    return {'level': level, 'label': LABELS[level], 'needs': _dedupe(needs)}


def path_device(path):
    """The summary for a path card and page: {'level', 'label', 'needs', 'computer_parts'}.

    `computer_parts` names the courses (and project) that don't work fully on a phone.
    A job path sums up its skill paths and its capstone.
    """
    if path.kind == path.JOB:
        parts = [(step.skill.title, path_device(step.skill)) for step in path.steps.select_related('skill')]
        levels = [d['level'] if d['level'] != SOME else BEST for _, d in parts]
        needs = [n for _, d in parts for n in d['needs']]
        computer_parts = [title for title, d in parts if d['level'] != PHONE]
        online_parts = [title for title, d in parts if d['offline'] != OFFLINE]
    else:
        parts = [(course.title, course_device(course)) for course in path.courses.all()]
        levels = [d['level'] for _, d in parts]
        needs = [n for _, d in parts for n in d['needs']]
        computer_parts = [title for title, d in parts if d['level'] != PHONE]
        online_parts = [title for title, d in parts if not d['offline']]
    if (path.project or path.capstone).get('title'):
        project = project_device(path)
        levels.append(project['level'])
        needs += project['needs']
        if project['level'] != PHONE:
            computer_parts.append(_('Project: {title}').format(title=(path.project or path.capstone)['title']))
    summary = _sum_up(levels or [PHONE], needs)
    summary['computer_parts'] = computer_parts
    summary['online_parts'] = online_parts
    count = len(parts)
    summary['offline'] = OFFLINE if not online_parts else ONLINE if len(online_parts) == count else SOME
    return summary
