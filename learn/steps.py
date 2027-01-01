"""Lessons split into short steps (the step player).

An exercise folder may hold steps.json next to meta.json:

    {"intro": {"title", "points": [...], "ar": {...}},
     "steps": [{"type": ..., "title": ..., ..., "ar": {...}}, ...]}

Step types:
    code       write code in the editor; passes when its `tests` (grader test numbers) pass
    classify   drag items into buckets          items[{text, bucket}], buckets[]
    mcq        one right option                 prompt, options[], answer
    truefalse  several statements               statements[{text, answer, why}]
    fill       complete the code                code with [[word]] gaps, choices[]
    bug        tap the faulty line              code[] (lines), answer (line index)
    order      put lines in order (Parsons)     lines[] in the right order

Non-code answers are checked in the browser (instant, and it works offline). The
server only records that a step is done. Code steps are graded on the server.
Progress and hint use are XPEvents (keys step:<slug>:<n> and hint:<slug>:<n>), so
no extra table is needed.
"""
import copy
import json
import re

from django.utils.translation import gettext as _

STEP_XP = 10        # a quick interactive step
CODE_STEP_XP = 20   # a code step
HINT_COST = 5       # taken off the step's XP when its hint is opened
TYPES = {'code', 'classify', 'mcq', 'truefalse', 'fill', 'bug', 'order'}


def load(folder):
    """The folder's steps.json as a dict, or None."""
    path = folder / 'steps.json'
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8'))
    for step in data.get('steps', []):
        if step.get('type') not in TYPES:
            raise ValueError(f'{path}: unknown step type {step.get("type")!r}')
    return data


def _merge(item, ar):
    """Lays an "ar" block over a step: strings replace strings; a list of strings fills `text` of a list of dicts."""
    for key, value in ar.items():
        if key == 'whys':
            for statement, why in zip(item.get('statements', []), value):
                statement['why'] = why
        elif isinstance(value, list) and item.get(key) and isinstance(item[key][0], dict):
            for entry, text in zip(item[key], value):
                entry['text'] = text
        elif isinstance(value, dict) and isinstance(item.get(key), dict):
            item[key] = {**item[key], **value}
        else:
            item[key] = value
    return item


def localized(data, language):
    """A copy of the steps in the page language (Arabic text where the file has it)."""
    data = copy.deepcopy(data)
    arabic = (language or '').startswith('ar')
    for item in [data.get('intro') or {}, *data.get('steps', [])]:
        ar = item.pop('ar', None)
        if arabic and ar:
            _merge(item, ar)
    return data


def step_xp(step):
    return CODE_STEP_XP if step['type'] == 'code' else STEP_XP


def test_ids(step, tests):
    """The grader test ids a code step checks, from its test numbers (test_04_... is 4)."""
    wanted = {int(n) for n in step.get('tests', [])}
    found = []
    for t in tests:
        match = re.search(r'test_(\d+)', t['id'])
        if match and int(match.group(1)) in wanted:
            found.append(t['id'])
    return found


def test_number(test_id):
    match = re.search(r'test_(\d+)', test_id)
    return int(match.group(1)) if match else None


# ---- Short help for a failed check --------------------------------------------
# One or two plain sentences about why the code failed and where to look. The
# step's own `help` (per test number) wins; these rules cover everything else.

def explain_load_error(error):
    """A short reason for code that didn't load (SyntaxError, NameError...)."""
    text = error or ''
    line = re.search(r'line (\d+)', text)
    where = line.group(1) if line else '?'
    if 'IndentationError' in text or 'TabError' in text:
        return _('Line %(line)s is indented wrongly. Code inside a def, if, try or except moves 4 spaces in, and lines in the same block line up.') % {'line': where}
    if 'SyntaxError' in text:
        return _('Python could not read line %(line)s. Look for a missing colon, bracket or quote on that line or the line above.') % {'line': where}
    name = re.search(r"NameError: name '(\w+)' is not defined", text)
    if name:
        return _('%(name)s is used before it exists. Check the spelling, or create it on an earlier line.') % {'name': name.group(1)}
    if 'ImportError' in text or 'ModuleNotFoundError' in text:
        return _('An import failed. Keep the import lines from the starter code as they are.')
    return _('Your file stopped before the tests could run. Read the last line of the error: it names the problem and the line.')


def explain_failure(record):
    """A short reason for one failed test, from its message."""
    message = record.get('message') or ''
    codes = re.match(r'\s*(\d{3}) != (\d{3})', message)
    if codes:
        got, wanted = codes.groups()
        if wanted == '405':
            return _('The view accepted a method it should refuse. Put the decorator on the line directly above def.')
        if got == '200' and wanted.startswith('4'):
            return _('Your view answered 200 (OK), but this case is an error. Add status=%(code)s to the JsonResponse.') % {'code': wanted}
        return _('The status code was %(got)s, but the test expected %(wanted)s.') % {'got': got, 'wanted': wanted}
    if ' != ' in message:
        got, wanted = message.split('\n', 1)[0].split(' != ', 1)
        return _('Your code returned %(got)s, but the test expected %(wanted)s.') % {'got': got.strip(), 'wanted': wanted.strip()}
    error = re.search(r'(\w+Error): (.+)', message + '\n' + (record.get('trace') or ''))
    if error:
        return _('Your code raised %(error)s: %(detail)s') % {'error': error.group(1), 'detail': error.group(2)[:140]}
    return _('This test did not pass yet. Compare what it sends with what your code returns.')


def help_for(step, result, step_test_ids):
    """[{'test': n, 'text': ...}] for the failing tests of a step, step-specific help first."""
    if result.get('status') == 'load_error' or (result.get('error') and not result.get('tests')):
        return [{'test': None, 'text': explain_load_error(result.get('error')), 'html': False}]
    custom = step.get('help') or {}
    out = []
    for record in result.get('tests', []):
        if record['id'] not in step_test_ids or record['outcome'] == 'passed':
            continue
        n = test_number(record['id'])
        if str(n) in custom:
            out.append({'test': n, 'text': custom[str(n)], 'html': True})
        else:
            out.append({'test': n, 'text': explain_failure(record), 'html': False})
    return out
