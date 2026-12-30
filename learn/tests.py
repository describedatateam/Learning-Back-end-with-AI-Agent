import io
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.conf import settings
from django.contrib.auth.models import User
from datetime import timedelta

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from django.urls import reverse
from django.utils.html import escape

from . import case_study, demo, gamification, notebook, sql_practice, tutor
from .exercises import get_exercise, list_tests, load_exercises, run_selection, run_tests
from .models import ExerciseProgress, InviteCode, LabProject, LearningEvent, NotebookEntry, SnowflakeRun, TutorMessage, XPEvent


class SignedInTestCase(TestCase):
    """Progress belongs to an account, so most tests run signed in."""

    def setUp(self):
        self.user = User.objects.create_user('learner', password='pw')
        self.client.force_login(self.user)


class ExerciseContentTests(TestCase):
    """Every reference solution passes its grader and every starter does not."""

    def test_solutions_pass(self):
        for exercise in load_exercises():
            with self.subTest(exercise=exercise.slug):
                result = run_tests(exercise, exercise.solution)
                failures = [t for t in result['tests'] if t['outcome'] != 'passed']
                self.assertTrue(result['all_passed'], result.get('error') or failures)
                self.assertEqual({t['id'] for t in result['tests']}, {t['id'] for t in list_tests(exercise)})

    def test_starters_fail(self):
        for exercise in load_exercises():
            with self.subTest(exercise=exercise.slug):
                result = run_tests(exercise, exercise.starter)
                self.assertFalse(result['all_passed'])

    def test_syntax_error_is_reported(self):
        exercise = load_exercises()[0]
        result = run_tests(exercise, 'def broken(:\n    pass\n')
        self.assertEqual(result['status'], 'load_error')
        self.assertIn('SyntaxError', result['error'])

    def test_every_exercise_has_quiz_and_hints(self):
        for exercise in load_exercises():
            with self.subTest(exercise=exercise.slug):
                self.assertTrue(exercise.hints)
                self.assertTrue(exercise.quiz)
                for question in exercise.quiz:
                    self.assertLess(question['answer'], len(question['options']))


class LearnViewTests(SignedInTestCase):
    def test_dashboard_lists_exercises(self):
        response = self.client.get('/learn/')
        self.assertEqual(response.status_code, 200)
        for exercise in load_exercises():
            self.assertContains(response, escape(exercise.title))

    def test_exercise_page(self):
        exercise = load_exercises()[0]
        response = self.client.get(f'/learn/{exercise.slug}/')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, exercise.file)

    def test_unknown_exercise_404(self):
        self.assertEqual(self.client.get('/learn/does-not-exist/').status_code, 404)

    def test_run_saves_progress(self):
        exercise = load_exercises()[0]
        response = self.client.post(
            f'/learn/{exercise.slug}/run/', {'code': exercise.solution}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['all_passed'])
        progress = ExerciseProgress.objects.get(user=self.user, slug=exercise.slug)
        self.assertTrue(progress.passed)
        self.assertEqual(progress.attempts, 1)

    def test_run_blocked_when_signed_out(self):
        exercise = load_exercises()[0]
        self.client.logout()
        response = self.client.post(
            f'/learn/{exercise.slug}/run/', {'code': ''}, content_type='application/json', REMOTE_ADDR='203.0.113.5',
        )
        self.assertEqual(response.status_code, 403)

    def test_quiz_scores_answers(self):
        exercise = load_exercises()[0]
        answers = [q['answer'] for q in exercise.quiz]
        response = self.client.post(f'/learn/{exercise.slug}/quiz/', {'answers': answers}, content_type='application/json')
        self.assertEqual(response.json()['correct'], len(answers))
        self.assertEqual(ExerciseProgress.objects.get(user=self.user, slug=exercise.slug).quiz_correct, len(answers))


class GamificationTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.exercise = load_exercises()[0]  # week 1
        self.url = f'/learn/{self.exercise.slug}'

    def run_code(self, code):
        return self.client.post(f'{self.url}/run/', {'code': code}, content_type='application/json').json()

    def test_passing_awards_xp_once(self):
        xp = self.run_code(self.exercise.solution)['xp']
        labels = [g['label'] for g in xp['gained']]
        self.assertIn('Daily practice', labels)
        self.assertIn('First-try bonus', labels)
        self.assertIn('No-peek bonus', labels)
        self.assertTrue(any(label.startswith('Completed') for label in labels))
        self.assertIn('Badge: Hello, World', labels)
        self.assertEqual(xp['badges'][0]['name'], 'Hello, World')
        # Running the same passing code again pays nothing new.
        self.assertEqual(self.run_code(self.exercise.solution)['xp']['total_gained'], 0)

    def test_partial_progress_earns_test_xp(self):
        xp = self.run_code(self.exercise.starter)['xp']
        self.assertEqual(xp['total_gained'], gamification.DAILY_XP)  # starter passes 0 tests
        partial = self.exercise.solution.replace('return method.upper() in SAFE_METHODS', 'return False')
        xp = self.run_code(partial)['xp']
        self.assertTrue(any('new tests passing' in g['label'] for g in xp['gained']))
        self.assertEqual(ExerciseProgress.objects.get(slug=self.exercise.slug).passed, False)

    def test_peeking_forfeits_no_peek_bonus(self):
        self.client.post(f'{self.url}/solution/')
        labels = [g['label'] for g in self.run_code(self.exercise.solution)['xp']['gained']]
        self.assertNotIn('No-peek bonus', labels)
        self.assertTrue(any(label.startswith('Completed') for label in labels))

    def test_first_try_only_on_first_run(self):
        self.run_code(self.exercise.starter)
        labels = [g['label'] for g in self.run_code(self.exercise.solution)['xp']['gained']]
        self.assertNotIn('First-try bonus', labels)

    def test_quiz_xp_only_first_attempt(self):
        answers = [q['answer'] for q in self.exercise.quiz]
        first = self.client.post(f'{self.url}/quiz/', {'answers': answers}, content_type='application/json').json()
        expected = len(answers) * gamification.QUIZ_ANSWER_XP + gamification.PERFECT_QUIZ_XP + gamification.DAILY_XP
        self.assertEqual(first['xp']['total_gained'], expected)
        again = self.client.post(f'{self.url}/quiz/', {'answers': answers}, content_type='application/json').json()
        self.assertEqual(again['xp']['total_gained'], 0)
        self.assertFalse(again['xp']['first_attempt'])

    def test_levels(self):
        self.assertEqual(gamification.level_for(0)['number'], 1)
        self.assertEqual(gamification.level_for(149)['to_next'], 1)
        self.assertEqual(gamification.level_for(150)['title'], 'Junior Developer')
        top = gamification.level_for(99_999)
        self.assertEqual((top['number'], top['next'], top['percent']), (len(gamification.LEVELS), None, 100))

    def test_streaks(self):
        from datetime import date
        days = [date(2026, 9, 1), date(2026, 9, 2), date(2026, 9, 3), date(2026, 9, 10), date(2026, 9, 11)]
        self.assertEqual(gamification.streaks(days, today=date(2026, 9, 11)), (2, 3))
        self.assertEqual(gamification.streaks(days, today=date(2026, 9, 12)), (2, 3))  # still alive until the day ends
        self.assertEqual(gamification.streaks(days, today=date(2026, 9, 13)), (0, 3))
        self.assertEqual(gamification.streaks([], today=date(2026, 9, 13)), (0, 0))

    def test_dashboard_shows_player(self):
        self.run_code(self.exercise.solution)
        response = self.client.get('/learn/')
        self.assertContains(response, 'Hello, World')
        self.assertContains(response, 'id="hud-xp"')


class FakeStream:
    def __init__(self, chunks, stop_reason):
        self.chunks, self.stop_reason = chunks, stop_reason

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        return iter(self.chunks)

    def get_final_message(self):
        return SimpleNamespace(stop_reason=self.stop_reason)


class FakeClient:
    """Stands in for anthropic.Anthropic() and records each request."""

    def __init__(self, chunks=('Great ', 'question!'), stop_reason='end_turn', error=None):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))
        self.chunks, self.stop_reason, self.error = chunks, stop_reason, error

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return FakeStream(self.chunks, self.stop_reason)


class TutorTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.exercise = load_exercises()[0]
        self.client_fake = FakeClient()
        for patcher in [
            mock.patch('learn.tutor.get_client', return_value=self.client_fake),
            mock.patch.dict('os.environ', {'LEARN_TUTOR_BACKEND': 'api', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''}),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self, question='What is a query string?', topic=None, remote_addr='127.0.0.1', **extra):
        topic = topic or self.exercise.slug
        response = self.client.post(
            f'/learn/tutor/{topic}/ask/', {'question': question, **extra},
            content_type='application/json', REMOTE_ADDR=remote_addr,
        )
        if response.streaming:
            events = [json.loads(line) for line in b''.join(response.streaming_content).decode().splitlines() if line]
            return response, events
        return response, None

    def test_streams_and_saves_answer(self):
        _, events = self.ask(code='def parse_request(raw): ...')
        self.assertEqual([e['type'] for e in events], ['text', 'text', 'done'])
        self.assertEqual(events[-1]['text'], 'Great question!')
        user, assistant = TutorMessage.objects.filter(topic=self.exercise.slug)
        self.assertEqual(user.display, 'What is a query string?')
        self.assertIn('def parse_request(raw)', user.content)
        self.assertEqual(assistant.content, 'Great question!')

    def test_request_shape(self):
        result = {'passed': 1, 'total': 2, 'tests': [
            {'outcome': 'passed', 'description': 'Reads the method'},
            {'outcome': 'failed', 'description': 'Parses the query', 'message': "{} != {'a': '1'}"},
        ]}
        self.ask(code='print("hi")', result=result)
        call = self.client_fake.calls[0]
        self.assertEqual(call['model'], tutor.TUTOR_MODEL)
        self.assertEqual(call['fallbacks'], 'default')
        self.assertIn('server-side-fallback-2026-07-01', call['betas'])
        system_text = ''.join(block['text'] for block in call['system'])
        self.assertIn(self.exercise.title, system_text)
        self.assertIn('<reference_solution>', system_text)
        turn = call['messages'][-1]['content']
        self.assertIn('<learner_state>', turn)
        self.assertIn('print("hi")', turn)
        self.assertIn('[failed] Parses the query', turn)
        self.assertIn('not passed yet', turn)

    def test_history_is_sent_in_order(self):
        self.ask('First question')
        self.ask('Second question')
        messages = self.client_fake.calls[1]['messages']
        self.assertEqual([m['role'] for m in messages], ['user', 'assistant', 'user'])
        self.assertTrue(messages[0]['content'].endswith('First question'))
        self.assertTrue(messages[2]['content'].endswith('Second question'))

    def test_refusal_is_not_saved(self):
        self.client_fake.stop_reason = 'refusal'
        _, events = self.ask()
        self.assertEqual(events[-1]['type'], 'error')
        self.assertTrue(events[-1]['discard'])
        self.assertFalse(TutorMessage.objects.exists())

    def test_missing_api_key_message(self):
        self.client_fake.error = TypeError('Could not resolve authentication method. Expected one of api_key')
        _, events = self.ask()
        self.assertEqual(events, [{'type': 'error', 'error': tutor.friendly_error(self.client_fake.error)}])
        self.assertIn('ANTHROPIC_API_KEY', events[0]['error'])

    def test_general_tutor(self):
        _, events = self.ask('What is REST?', topic='general')
        self.assertEqual(events[-1]['type'], 'done')
        call = self.client_fake.calls[0]
        self.assertIn('<course>', call['system'][1]['text'])
        self.assertEqual(call['messages'][-1]['content'], 'What is REST?')
        self.assertContains(self.client.get('/learn/tutor/'), 'What is REST?')

    def test_validation_and_access(self):
        response, _ = self.ask('   ')
        self.assertEqual(response.status_code, 400)
        response, _ = self.ask(topic='no-such-exercise')
        self.assertEqual(response.status_code, 404)
        self.client.logout()
        response, _ = self.ask()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client_fake.calls, [])

    def test_clear_and_exercise_tab(self):
        self.ask()
        self.client.post(f'/learn/tutor/{self.exercise.slug}/clear/')
        self.assertFalse(TutorMessage.objects.exists())
        self.assertContains(self.client.get(f'/learn/{self.exercise.slug}/?view=full'), 'data-tab="tutor">Tutor<')


class FakeProcess:
    """Stands in for the claude.exe subprocess."""

    def __init__(self, events):
        self.stdin = io.BytesIO()
        self.stdin.close = lambda: None  # keep what was written readable
        self.stdout = [json.dumps(e).encode() + b'\n' for e in events]
        self.returncode = 0

    def wait(self):
        return 0

    def poll(self):
        return 0

    def kill(self):
        pass


def text_event(text):
    return {'type': 'stream_event', 'event': {'type': 'content_block_delta', 'delta': {'type': 'text_delta', 'text': text}}}


class ClaudeCodeBackendTests(TestCase):
    def setUp(self):
        patcher = mock.patch.dict('os.environ', {'LEARN_TUTOR_BACKEND': 'claude_code', 'LEARN_CLAUDE_CLI': 'claude.exe', 'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': ''})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.system = tutor.build_system(load_exercises()[0])

    def run_cli(self, events, messages=None):
        process = FakeProcess(events)
        with mock.patch('learn.tutor.subprocess.Popen', return_value=process) as popen:
            output = list(tutor.stream_reply(self.system, messages or [{'role': 'user', 'content': 'What is HTTP?'}]))
        return output, popen.call_args, process

    def test_streams_text_and_final(self):
        events = [
            {'type': 'system', 'subtype': 'init'}, text_event('Hel'), text_event('lo'),
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'stop_reason': 'end_turn', 'result': 'Hello'},
        ]
        output, _, process = self.run_cli(events)
        self.assertEqual([o for o in output if o[0] == 'text'], [('text', 'Hel'), ('text', 'lo')])
        self.assertEqual(output[-1][1].stop_reason, 'end_turn')
        self.assertEqual(process.stdin.getvalue().decode(), 'What is HTTP?')

    def test_command_is_locked_down(self):
        _, call, _ = self.run_cli([{'type': 'result', 'is_error': False, 'stop_reason': 'end_turn'}])
        command = call.args[0]
        self.assertEqual(command[:2], ['claude.exe', '-p'])
        self.assertIn('--safe-mode', command)
        self.assertEqual(command[command.index('--tools') + 1], '')
        self.assertIn('--no-session-persistence', command)
        self.assertIn('<reference_solution>', command[command.index('--system-prompt') + 1])

    def test_history_becomes_transcript(self):
        messages = [
            {'role': 'user', 'content': '<learner_state>old code</learner_state>\n\nFirst?', 'display': 'First?'},
            {'role': 'assistant', 'content': 'Answer one', 'display': 'Answer one'},
            {'role': 'user', 'content': '<learner_state>new code</learner_state>\n\nSecond?'},
        ]
        _, _, process = self.run_cli([{'type': 'result', 'is_error': False}], messages)
        prompt = process.stdin.getvalue().decode()
        self.assertIn('<learner>\nFirst?\n</learner>', prompt)
        self.assertIn('<tutor>\nAnswer one\n</tutor>', prompt)
        self.assertNotIn('old code', prompt)
        self.assertTrue(prompt.endswith('<learner_state>new code</learner_state>\n\nSecond?'))

    def test_errors_are_friendly(self):
        with self.assertRaisesRegex(tutor.TutorError, 'not signed in'):
            self.run_cli([{'type': 'result', 'is_error': True, 'result': 'Not logged in · Please run /login'}])
        with self.assertRaisesRegex(tutor.TutorError, 'usage limit'):
            self.run_cli([{'type': 'result', 'is_error': True, 'result': 'Claude usage limit reached'}])
        with self.assertRaisesRegex(tutor.TutorError, 'stopped unexpectedly'):
            self.run_cli([text_event('partial')])

    def test_backend_choice(self):
        with mock.patch.dict('os.environ', {'LEARN_TUTOR_BACKEND': 'auto', 'ANTHROPIC_API_KEY': 'sk-test'}):
            self.assertEqual(tutor.backend(), 'api')
        with mock.patch.dict('os.environ', {'LEARN_TUTOR_BACKEND': 'auto', 'ANTHROPIC_API_KEY': ''}), \
                mock.patch('learn.tutor.find_claude_cli', return_value='claude.exe'):
            self.assertEqual(tutor.backend(), 'claude_code')

    def test_finds_newest_bundled_cli(self):
        with tempfile.TemporaryDirectory() as home:
            for version in ['2.1.9', '2.1.282', '2.1.40']:
                folder = Path(home, '.vscode', 'extensions', f'anthropic.claude-code-{version}-win32-x64',
                              'resources', 'native-binary')
                folder.mkdir(parents=True)
                (folder / 'claude.exe').write_text('')
            with mock.patch.dict('os.environ', {'LEARN_CLAUDE_CLI': ''}), \
                    mock.patch('learn.tutor.shutil.which', return_value=None), \
                    mock.patch('learn.tutor.Path.home', return_value=Path(home)):
                self.assertIn('claude-code-2.1.282', tutor.find_claude_cli())


class DeploymentTests(TestCase):
    """A public deployment (LEARN_REQUIRE_LOGIN=True) is locked to signed-in accounts."""

    def setUp(self):
        self.exercise = get_exercise('http-requests')
        self.learner = User.objects.create_user('learner', password='pw')

    @override_settings(LEARN_REQUIRE_LOGIN=True)
    def test_pages_need_login(self):
        response = self.client.get('/learn/')
        self.assertRedirects(response, '/accounts/login/?next=%2Flearn%2F', fetch_redirect_response=False)
        self.assertEqual(self.client.get('/accounts/login/').status_code, 200)
        self.assertEqual(self.client.get('/accounts/signup/').status_code, 200)

    @override_settings(LEARN_REQUIRE_LOGIN=True)
    def test_running_code_needs_login_even_from_localhost(self):
        url = f'/learn/{self.exercise.slug}/run-selection/'
        body = {'code': '', 'selection': '1 + 1', 'start_line': 1, 'end_line': 1}
        response = self.client.post(url, body, content_type='application/json')
        self.assertEqual(response.status_code, 302)

    @override_settings(LEARN_REQUIRE_LOGIN=True)
    def test_signed_in_learners_can_use_everything(self):
        self.client.force_login(self.learner)
        self.assertEqual(self.client.get('/learn/').status_code, 200)
        url = f'/learn/{self.exercise.slug}/run-selection/'
        body = {'code': '', 'selection': '1 + 1', 'start_line': 1, 'end_line': 1}
        response = self.client.post(url, body, content_type='application/json', REMOTE_ADDR='203.0.113.5')
        self.assertEqual(response.json()['output'], '2\n')

    def test_python_executable_under_a_web_server(self):
        from learn.exercises import python_executable
        with tempfile.TemporaryDirectory() as prefix:
            python = Path(prefix, 'bin', 'python3')
            python.parent.mkdir()
            python.write_text('')
            with mock.patch('learn.exercises.sys.executable', '/usr/local/bin/uwsgi'), \
                    mock.patch('learn.exercises.sys.prefix', prefix), \
                    mock.patch.dict('os.environ', {'LEARN_PYTHON': ''}):
                self.assertEqual(python_executable(), str(python))


class SiteNavigationTests(SignedInTestCase):
    def test_home_shows_next_step(self):
        response = self.client.get('/')
        self.assertContains(response, '<html lang="en" dir="ltr">')
        self.assertContains(response, 'Backend Developer (Python, Django)')  # the catalog loads itself if empty
        self.assertContains(response, f'/learn/{load_exercises()[0].slug}/')

    def test_arabic_is_right_to_left(self):
        self.client.cookies['django_language'] = 'ar'
        response = self.client.get('/')
        self.assertContains(response, '<html lang="ar" dir="rtl">')
        self.assertContains(response, 'الرئيسية')

    def test_language_switch(self):
        response = self.client.post('/i18n/setlang/', {'language': 'ar', 'next': '/learn/'})
        self.assertRedirects(response, '/learn/', fetch_redirect_response=False)
        self.assertEqual(response.cookies['django_language'].value, 'ar')

    def test_slides_pdf(self):
        exercise = get_exercise('http-requests')
        pdf = Path(settings.BASE_DIR) / 'materials' / 'out' / 'pdf' / '01-http-requests.pdf'
        response = self.client.get(f'/learn/{exercise.slug}/slides/')
        if pdf.exists():
            self.assertEqual(response['Content-Type'], 'application/pdf')
            self.assertContains(self.client.get(f'/learn/{exercise.slug}/?view=full'), 'Slides</a>')
        else:
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.client.get('/learn/no-such-exercise/slides/').status_code, 404)


class NotebookTests(SignedInTestCase):
    PAGE = {
        'summary': 'You parsed a raw HTTP request.',
        'tools': [{'name': 'str.partition', 'what_it_does': 'Splits once.', 'example': 'print("a:b".partition(":"))',
                   'output': "('a', ':', 'b')"}],
        'use_case': 'Reading requests in a server.',
        'difficulties': [{'what': 'Where raw comes from', 'why_it_was_hard': 'Parameters were new.',
                          'how_you_solved_it': 'The tutor explained the tests pass it in.'}],
        'takeaways': ['partition splits once'],
        'next_step': 'Try exercise 2.',
    }

    def setUp(self):
        super().setUp()
        self.exercise = get_exercise('http-requests')
        self.url = f'/learn/notebook/{self.exercise.slug}/generate/'

    def fake_reply(self, text):
        return mock.patch('learn.tutor.stream_reply', return_value=iter([
            ('text', text), ('final', SimpleNamespace(stop_reason='end_turn')),
        ]))

    def test_lesson_tools_are_read_from_the_lesson(self):
        tools = notebook.lesson_tools(self.exercise)
        self.assertIn('urlsplit(address)', tools)
        self.assertIn('text.partition(separator)', tools)

    def test_evidence_includes_chat_timeline_and_code(self):
        ExerciseProgress.objects.create(user=self.user, slug=self.exercise.slug, passed=True, attempts=7, code='def parse_request(raw): ...')
        TutorMessage.objects.create(user=self.user, topic=self.exercise.slug, role='user', content='x', display='where is raw?')
        XPEvent.objects.create(user=self.user, key=f'tests:{self.exercise.slug}:1', slug=self.exercise.slug, label='Tests passing', amount=5)
        evidence = notebook.build_evidence(self.user, self.exercise)
        self.assertIn('Test runs before passing: 7', evidence)
        self.assertIn('where is raw?', evidence)
        self.assertIn('Tests passing', evidence)
        self.assertIn('def parse_request(raw)', evidence)

    def test_generate_requires_passing(self):
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, 400)

    def test_generate_saves_page(self):
        ExerciseProgress.objects.create(user=self.user, slug=self.exercise.slug, passed=True)
        with self.fake_reply('Here you go:\n```json\n' + json.dumps(self.PAGE) + '\n```'):
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(NotebookEntry.objects.get(slug=self.exercise.slug).data['summary'], self.PAGE['summary'])
        page = self.client.get('/learn/notebook/')
        self.assertContains(page, 'You parsed a raw HTTP request.')

    def test_bad_reply_is_reported(self):
        ExerciseProgress.objects.create(user=self.user, slug=self.exercise.slug, passed=True)
        with self.fake_reply('Sorry, no JSON here'):
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 502)
        self.assertFalse(NotebookEntry.objects.exists())

    def test_page_lists_locked_exercises(self):
        response = self.client.get('/learn/notebook/')
        self.assertContains(response, 'My notebook')
        self.assertContains(response, 'Kill the N+1 query')


class RunSelectionTests(SignedInTestCase):
    """Running highlighted code: the rest of the file loads, then the selection runs."""

    def setUp(self):
        super().setUp()
        self.exercise = get_exercise('http-requests')
        self.code = self.exercise.solution + '\nprint("context line")\nRAW = "GET /a/?x=1 HTTP/1.1\\r\\nHost: h\\r\\n\\r\\n"\n'
        self.lines = self.code.splitlines()

    def run_sel(self, text, start, end, code=None, exercise=None):
        return run_selection(exercise or self.exercise, code or self.code, text, start, end)

    def line_of(self, text):
        return self.lines.index(text) + 1

    def test_uses_file_definitions_and_echoes_value(self):
        extra = self.code + 'parse_request(RAW)["query"]\n'
        n = len(extra.splitlines())
        result = self.run_sel('parse_request(RAW)["query"]', n, n, code=extra)
        self.assertEqual(result['status'], 'ok', result)
        self.assertEqual(result['output'], "context line\n{'x': '1'}\n")

    def test_selected_statement_runs_once(self):
        line = self.line_of('print("context line")')
        result = self.run_sel('print("context line")', line, line)
        self.assertEqual(result['output'], 'context line\n')

    def test_indented_selection_is_dedented(self):
        result = self.run_sel('        x = 2 + 3\n        x * 10', 7, 8)
        self.assertEqual(result['status'], 'ok', result)
        self.assertTrue(result['output'].endswith('50\n'))

    def test_syntax_error_in_selection(self):
        result = self.run_sel('def broken(:', 1, 1)
        self.assertEqual(result['status'], 'error')
        self.assertIn('SyntaxError in your selection', result['error'])
        self.assertTrue(result['notes'])

    def test_error_points_at_selection_and_file(self):
        line = self.line_of('print("context line")')
        result = self.run_sel('parse_request("nonsense")', line, line)
        self.assertEqual(result['status'], 'error')
        self.assertIn('ValueError', result['error'])
        self.assertIn('<selection>, line 1', result['error'])
        self.assertIn('http_parser.py, line', result['error'])

    def test_parameter_name_error_is_explained(self):
        result = self.run_sel('head, _, body = raw.partition("x")', 7, 7)
        self.assertIn("NameError: name 'raw' is not defined", result['error'])
        self.assertIn('`raw` is a parameter of parse_request()', ' '.join(result['notes']))

    def test_file_with_syntax_error_still_runs_selection(self):
        result = self.run_sel('1 + 1', 1, 1, code='def broken(:\n')
        self.assertEqual(result['output'], '2\n')
        self.assertIn('syntax error', result['notes'][0])

    def test_model_exercise_can_use_database(self):
        models = get_exercise('models')
        result = self.run_sel('Book.objects.create(title="Dune", author="H")\nBook.objects.count()', 1, 1,
                              code=models.solution, exercise=models)
        self.assertEqual(result['output'], '1\n', result)

    def test_view(self):
        url = f'/learn/{self.exercise.slug}/run-selection/'
        body = {'code': self.code, 'selection': '2 ** 10', 'start_line': 1, 'end_line': 1}
        response = self.client.post(url, body, content_type='application/json')
        self.assertTrue(response.json()['output'].endswith('1024\n'))
        self.assertEqual(self.client.post(url, {**body, 'selection': '  '}, content_type='application/json').status_code, 400)
        self.client.logout()
        self.assertEqual(self.client.post(url, body, content_type='application/json').status_code, 403)


class SingleTestRunTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.exercise = get_exercise('http-requests')
        self.url = f'/learn/{self.exercise.slug}/run/'

    def test_list_tests_in_order(self):
        tests = list_tests(self.exercise)
        self.assertEqual(tests[0]['id'], 'ParseRequestTests.test_01_method_and_version')
        self.assertEqual(tests[-1]['id'], 'SafeMethodTests.test_09_unsafe_methods')
        self.assertEqual(tests[0]['description'], 'Reads the method and HTTP version from the request line')

    def test_runs_only_one_test_without_xp(self):
        body = {'code': self.exercise.solution, 'test': 'SafeMethodTests.test_08_safe_methods'}
        data = self.client.post(self.url, body, content_type='application/json').json()
        self.assertEqual([t['id'] for t in data['tests']], ['SafeMethodTests.test_08_safe_methods'])
        self.assertTrue(data['single'])
        self.assertNotIn('xp', data)
        progress = ExerciseProgress.objects.get(slug=self.exercise.slug)
        self.assertFalse(progress.passed)
        self.assertEqual(progress.attempts, 1)
        self.assertFalse(XPEvent.objects.exists())

    def test_unknown_test_rejected(self):
        body = {'code': self.exercise.solution, 'test': 'Nope.test_x'}
        self.assertEqual(self.client.post(self.url, body, content_type='application/json').status_code, 400)

    def test_page_shows_tests_and_run_selection(self):
        response = self.client.get(f'/learn/{self.exercise.slug}/?view=full')
        self.assertContains(response, 'Run selection')
        self.assertContains(response, 'SafeMethodTests.test_08_safe_methods')


class FakeGemini:
    """Stands in for google.genai.Client and records each request."""

    def __init__(self, chunks=('Gemini ', 'says hi'), finish='STOP', error=None):
        self.calls = []
        self.chunks, self.finish, self.error = chunks, finish, error
        self.models = SimpleNamespace(generate_content_stream=self._stream)

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        for i, text in enumerate(self.chunks):
            last = i == len(self.chunks) - 1
            reason = SimpleNamespace(name=self.finish) if last else None
            yield SimpleNamespace(text=text, candidates=[SimpleNamespace(finish_reason=reason)])


class GeminiTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.fake = FakeGemini()
        for patcher in [
            mock.patch('google.genai.Client', return_value=self.fake),
            mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key', 'GOOGLE_API_KEY': '',
                                           'ANTHROPIC_API_KEY': '', 'LEARN_TUTOR_BACKEND': 'auto'}),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.system = tutor.build_system(load_exercises()[0])

    def test_gemini_is_used_when_it_is_the_only_option(self):
        with mock.patch('learn.tutor.find_claude_cli', return_value=None):
            self.assertEqual(tutor.backend(), 'gemini')
            self.assertEqual(tutor.backend_label(), 'Google Gemini')
            output = list(tutor.stream_reply(self.system, [
                {'role': 'user', 'content': 'Hi'},
                {'role': 'assistant', 'content': 'Hello!'},
                {'role': 'user', 'content': 'What is HTTP?'},
            ]))
        self.assertEqual([v for k, v in output if k == 'text'], ['Gemini ', 'says hi'])
        self.assertEqual(output[-1][1].stop_reason, 'end_turn')
        call = self.fake.calls[0]
        self.assertEqual([c['role'] for c in call['contents']], ['user', 'model', 'user'])
        self.assertIn('<reference_solution>', call['config'].system_instruction)

    def test_falls_back_when_claude_fails_before_answering(self):
        def broken_claude(*args):
            raise tutor.TutorError('Claude Code is not signed in.')
            yield  # pragma: no cover  (makes this a generator)

        with mock.patch('learn.tutor.find_claude_cli', return_value='claude.exe'), \
                mock.patch('learn.tutor._stream_via_claude_code', side_effect=broken_claude):
            self.assertIn('Gemini as a backup', tutor.backend_label())
            output = list(tutor.stream_reply(self.system, [{'role': 'user', 'content': 'Hi'}]))
        self.assertEqual(output[0][0], 'notice')
        self.assertIn('not signed in', output[0][1])
        self.assertEqual([v for k, v in output if k == 'text'], ['Gemini ', 'says hi'])

    def test_no_fallback_once_claude_has_started_answering(self):
        def half_answer(*args):
            yield 'text', 'Partial'
            raise tutor.TutorError('connection dropped')

        with mock.patch('learn.tutor.find_claude_cli', return_value='claude.exe'), \
                mock.patch('learn.tutor._stream_via_claude_code', side_effect=half_answer):
            with self.assertRaises(tutor.TutorError):
                list(tutor.stream_reply(self.system, [{'role': 'user', 'content': 'Hi'}]))
        self.assertEqual(self.fake.calls, [])

    def test_safety_block_counts_as_refusal(self):
        self.fake.finish = 'SAFETY'
        with mock.patch('learn.tutor.find_claude_cli', return_value=None):
            output = list(tutor.stream_reply(self.system, [{'role': 'user', 'content': 'Hi'}]))
        self.assertEqual(output[-1][1].stop_reason, 'refusal')

    def test_daily_limit_message(self):
        from google.genai import errors
        error = errors.ClientError(429, {'error': {'code': 429, 'message': 'quota', 'status': 'RESOURCE_EXHAUSTED'}})
        self.assertIn('free daily limit', tutor.friendly_error(error))

    def test_view_streams_notice_and_saves_answer(self):
        def broken_claude(*args):
            raise tutor.TutorError('Claude Code is not signed in.')
            yield  # pragma: no cover

        exercise = load_exercises()[0]
        with mock.patch('learn.tutor.find_claude_cli', return_value='claude.exe'), \
                mock.patch('learn.tutor._stream_via_claude_code', side_effect=broken_claude):
            response = self.client.post(f'/learn/tutor/{exercise.slug}/ask/', {'question': 'Hi'},
                                        content_type='application/json')
            events = [json.loads(line) for line in b''.join(response.streaming_content).decode().splitlines() if line]
        self.assertEqual([e['type'] for e in events], ['notice', 'text', 'text', 'done'])
        self.assertEqual(TutorMessage.objects.get(role='assistant').content, 'Gemini says hi')


class SignUpTests(TestCase):
    def setUp(self):
        self.invite = InviteCode.objects.create(code='COHORT1', max_uses=2)

    def sign_up(self, username='sara', code='COHORT1'):
        return self.client.post('/accounts/signup/', {
            'username': username, 'password1': 'a-long-passphrase-1', 'password2': 'a-long-passphrase-1',
            'invite_code': code,
        })

    def test_invite_code_creates_account_and_signs_in(self):
        response = self.sign_up(code='cohort1')  # not case sensitive
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.assertTrue(User.objects.filter(username='sara').exists())
        self.assertEqual(InviteCode.objects.get().uses, 1)
        self.assertContains(self.client.get('/'), 'Sign out')

    def test_wrong_code_is_refused(self):
        response = self.sign_up(code='NOPE')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'This invite code is not valid')
        self.assertFalse(User.objects.filter(username='sara').exists())

    def test_used_up_inactive_and_expired_codes_are_refused(self):
        for name in ('one', 'two'):
            self.sign_up(name)
            self.client.logout()
        self.assertContains(self.sign_up('three'), 'This invite code is not valid')
        InviteCode.objects.create(code='OFF', active=False)
        self.assertContains(self.sign_up('four', 'OFF'), 'This invite code is not valid')
        InviteCode.objects.create(code='OLD', expires_at=timezone.now() - timedelta(days=1))
        self.assertContains(self.sign_up('five', 'OLD'), 'This invite code is not valid')
        self.assertEqual(User.objects.count(), 2)

    def test_sign_in_and_out(self):
        User.objects.create_user('sara', password='pw')
        response = self.client.post('/accounts/login/', {'username': 'sara', 'password': 'pw'})
        self.assertRedirects(response, '/', fetch_redirect_response=False)
        self.client.post('/accounts/logout/')
        self.assertRedirects(self.client.get('/learn/'), '/accounts/login/?next=/learn/', fetch_redirect_response=False)

    def test_new_invite_codes_get_a_random_code(self):
        self.assertRegex(InviteCode.objects.create().code, r'^[0-9A-F]{8}$')


class SeparateProgressTests(TestCase):
    """Two accounts on one site keep their own progress, XP and tutor chats."""

    def test_two_learners_see_separate_progress(self):
        exercise = load_exercises()[0]
        sara, omar = User.objects.create_user('sara'), User.objects.create_user('omar')
        self.client.force_login(sara)
        self.client.post(f'/learn/{exercise.slug}/run/', {'code': exercise.solution}, content_type='application/json')
        self.assertContains(self.client.get('/learn/'), 'id="hud-xp">0 XP', count=0)

        self.client.force_login(omar)
        self.assertContains(self.client.get('/learn/'), 'id="hud-xp">0 XP')
        page = self.client.get(f'/learn/{exercise.slug}/')
        self.assertEqual(page.context['progress'], None)
        self.assertEqual(page.context['code'], exercise.starter)
        self.client.post(f'/learn/{exercise.slug}/run/', {'code': exercise.starter}, content_type='application/json')

        self.assertTrue(ExerciseProgress.objects.get(user=sara, slug=exercise.slug).passed)
        self.assertFalse(ExerciseProgress.objects.get(user=omar, slug=exercise.slug).passed)
        self.assertGreater(gamification.total_xp(sara), gamification.total_xp(omar))


class ActivityLogTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        self.exercise = get_exercise('http-requests')
        self.url = f'/learn/{self.exercise.slug}'

    def post(self, path, body):
        return self.client.post(f'{self.url}/{path}/', body, content_type='application/json')

    def test_running_an_exercise_adds_rows(self):
        self.post('run', {'code': self.exercise.starter, 'seconds': 42})
        self.post('run', {'code': self.exercise.solution, 'seconds': 90})
        self.post('run', {'code': self.exercise.solution, 'seconds': 95})
        kinds = list(LearningEvent.objects.filter(user=self.user).order_by('id').values_list('kind', flat=True))
        self.assertEqual(kinds, ['run', 'run', 'passed', 'run'])  # "passed" only the first time
        first = LearningEvent.objects.filter(user=self.user).order_by('id').first()
        self.assertEqual((first.slug, first.seconds_spent, first.data['all_passed']), (self.exercise.slug, 42, False))

    def test_hints_quiz_solution_and_single_tests_are_logged(self):
        self.post('run', {'code': self.exercise.solution, 'test': list_tests(self.exercise)[0]['id']})
        self.post('quiz', {'answers': [q['answer'] for q in self.exercise.quiz]})
        self.post('solution', {})
        with mock.patch('learn.tutor.stream_reply', return_value=iter([])):
            b''.join(self.client.post(f'/learn/tutor/{self.exercise.slug}/ask/', {'question': 'Why?'},
                                      content_type='application/json').streaming_content)
        kinds = set(LearningEvent.objects.values_list('kind', flat=True))
        self.assertEqual(kinds, {'test_run', 'quiz', 'solution_viewed', 'hint'})

    def test_silly_timers_are_ignored(self):
        self.post('run', {'code': '', 'seconds': 10 ** 9})
        self.post('run', {'code': '', 'seconds': 'soon'})
        self.assertEqual(set(LearningEvent.objects.values_list('seconds_spent', flat=True)), {None})


class RunnerSafetyTests(TestCase):
    """Learner code can't see the site's secrets or files, or start programs."""

    def setUp(self):
        self.exercise = get_exercise('http-requests')

    def run_sel(self, text):
        return run_selection(self.exercise, self.exercise.solution, text, 1, 1)

    def test_secrets_are_not_passed_to_learner_code(self):
        with mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'secret-key', 'DJANGO_SECRET_KEY': 'secret'}):
            result = self.run_sel('import os\nsorted(k for k in os.environ if "KEY" in k)')
        self.assertEqual(result['output'], '[]\n', result)

    def test_project_files_cannot_be_read(self):
        for path in [settings.BASE_DIR / 'manage.py', self.exercise.path / 'solution.py']:
            result = self.run_sel(f'open({str(path)!r}).read()')
            self.assertEqual(result['status'], 'error')
            self.assertIn('PermissionError', result['error'])

    def test_programs_cannot_be_started(self):
        result = self.run_sel('import subprocess\nsubprocess.run(["ls"])')
        self.assertIn('PermissionError', result['error'])
        result = self.run_sel('import os\nos.system("ls")')
        self.assertIn('PermissionError', result['error'])

    def test_memory_is_capped(self):
        result = self.run_sel('x = bytearray(2 * 1024 ** 3)')
        self.assertIn('MemoryError', result['error'])

    def test_own_folder_still_works(self):
        result = self.run_sel('open("notes.txt", "w").write("hi")\nopen("notes.txt").read()')
        self.assertEqual(result['output'], "'hi'\n", result)


class CatalogTests(SignedInTestCase):
    """The path catalog loads from catalog.json and tracks progress from passed exercises."""

    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()

    def test_catalog_has_the_three_job_paths_and_valid_exercises(self):
        from .models import Chapter, Path
        self.assertEqual(set(Path.objects.filter(kind=Path.JOB).values_list('slug', flat=True)),
                         {'backend-developer', 'frontend-developer', 'fullstack-developer'})
        from .web_exercises import load_web_exercises
        known = {e.slug for e in load_exercises()} | {e.slug for e in load_web_exercises()}
        known |= {ch.slug + '-ex' for ch in Chapter.objects.all() if ch.content.get('exercise')}  # written into chapters
        linked = [slug for ch in Chapter.objects.all() for slug in ch.exercises]
        linked += [slug for p in Path.objects.filter(kind=Path.JOB) for slug in p.capstone.get('exercises', [])]
        self.assertEqual(set(linked), known)  # every exercise appears, and only real ones

    def test_loading_twice_is_safe(self):
        from .catalog import load_catalog
        from .models import Chapter
        count = Chapter.objects.count()
        load_catalog()
        self.assertEqual(Chapter.objects.count(), count)

    def test_reloading_keeps_learner_progress(self):
        """Loading the catalog again after an edit must not wipe quiz results on featured chapters."""
        from .catalog import load_catalog
        from .models import Chapter, ChapterProgress
        chapter = Chapter.objects.get(slug='the-three-layers-of-snowflake')
        ChapterProgress.objects.create(user=self.user, chapter=chapter, done=True, quiz_correct=4, quiz_total=4)
        load_catalog()
        self.assertTrue(ChapterProgress.objects.filter(user=self.user, chapter__slug=chapter.slug, done=True).exists())

    def test_snowflake_path_is_written_lessons_and_quizzes(self):
        from . import generator
        from .models import Chapter, Path
        path = Path.objects.get(slug='snowflake-data-engineering')
        chapters = Chapter.objects.filter(course__path=path)
        self.assertEqual(chapters.count(), 14)
        for chapter in chapters:
            with self.subTest(chapter=chapter.slug):
                problems = []
                generator._quiz(chapter.content['quiz'], chapter.slug, problems)
                generator._slides(chapter.content['slides'], chapter.slug, problems)
                self.assertEqual(problems, [])
                self.assertGreater(len(chapter.content['lesson']), 200)
        response = self.client.get('/learn/paths/snowflake-data-engineering/')
        self.assertContains(response, 'Orchestrating pipelines with tasks')
        response = self.client.get('/learn/paths/snowflake-data-engineering/chapters/the-three-layers-of-snowflake/')
        self.assertContains(response, 'micro-partitions')
        # passing the quiz finishes the chapter, as on a generated path
        quiz = chapters.get(slug='the-three-layers-of-snowflake').content['quiz']
        self.client.post('/learn/paths/snowflake-data-engineering/chapters/the-three-layers-of-snowflake/',
                         {f'q{i}': question['answer'] for i, question in enumerate(quiz)})
        from .models import ChapterProgress
        self.assertTrue(ChapterProgress.objects.get(user=self.user, chapter__slug='the-three-layers-of-snowflake').done)

    def test_chapter_titles_are_unique_across_the_catalog(self):
        """Chapters are matched by a slug of their title, so two paths must never share one."""
        import json
        from django.utils.text import slugify
        from .catalog import CATALOG_FILE
        data = json.loads(CATALOG_FILE.read_text(encoding='utf-8'))
        slugs = [slugify(ch['title']) for p in data['skill_paths'] for c in p['courses'] for ch in c['chapters']]
        self.assertEqual(len(slugs), len(set(slugs)))

    def test_written_exercises_in_featured_chapters_work(self):
        """Every exercise written into a catalog chapter passes with its solution and fails with its starter."""
        from . import generated_exercises
        from .models import Chapter
        chapters = [ch for ch in Chapter.objects.all() if ch.content.get('exercise')]
        self.assertGreaterEqual(len(chapters), 31)
        for chapter in chapters:
            with self.subTest(chapter=chapter.slug):
                exercise = generated_exercises.build(chapter)
                listed = list_tests(exercise)
                solved = run_tests(exercise, exercise.solution)
                self.assertTrue(solved['all_passed'], solved)
                self.assertEqual(solved['total'], len(listed))
                self.assertFalse(run_tests(exercise, exercise.starter)['all_passed'])

    def test_mit_python_path(self):
        from . import generator
        from .models import Chapter, ChapterProgress, Path
        path = Path.objects.get(slug='mit-intro-python')
        chapters = Chapter.objects.filter(course__path=path)
        self.assertEqual(chapters.count(), 16)
        for chapter in chapters:
            with self.subTest(chapter=chapter.slug):
                problems = []
                generator._quiz(chapter.content['quiz'], chapter.slug, problems)
                generator._slides(chapter.content['slides'], chapter.slug, problems)
                self.assertEqual(problems, [])
                self.assertEqual(chapter.exercises, [chapter.slug + '-ex'])
                self.assertTrue(chapter.content['source']['lectures'])
        url = '/learn/paths/mit-intro-python/chapters/tuples-and-lists/'
        response = self.client.get(url)
        self.assertContains(response, 'CC BY-NC-SA 4.0')
        self.assertContains(response, 'Watch lecture 9')
        self.assertContains(response, '/learn/tuples-and-lists-ex/')
        # the exercise is open to every learner (featured, not someone's generated path) and runs on the server
        self.assertEqual(self.client.get('/learn/tuples-and-lists-ex/').status_code, 200)
        exercise = generated_exercises_build('tuples-and-lists')
        result = self.client.post('/learn/tuples-and-lists-ex/run/', {'code': exercise.solution},
                                  content_type='application/json')
        self.assertTrue(result.json()['all_passed'])
        # quiz plus exercise finish the chapter
        quiz = chapters.get(slug='tuples-and-lists').content['quiz']
        self.client.post(url, {f'q{i}': question['answer'] for i, question in enumerate(quiz)})
        self.assertTrue(ChapterProgress.objects.get(user=self.user, chapter__slug='tuples-and-lists').done)

    def test_mit_statistics_path(self):
        from . import generator
        from .models import Chapter, Path
        path = Path.objects.get(slug='mit-probability-statistics')
        chapters = Chapter.objects.filter(course__path=path)
        self.assertEqual(chapters.count(), 15)
        for chapter in chapters:
            with self.subTest(chapter=chapter.slug):
                problems = []
                generator._quiz(chapter.content['quiz'], chapter.slug, problems)
                generator._slides(chapter.content['slides'], chapter.slug, problems)
                self.assertEqual(problems, [])
                self.assertEqual(chapter.exercises, [chapter.slug + '-ex'])
                self.assertEqual(chapter.content['source']['kind'], 'reading')
        response = self.client.get('/learn/paths/mit-probability-statistics/chapters/bayesian-updating/')
        self.assertContains(response, 'Notes for class 12a')
        self.assertContains(response, 'mit18_05_s22_class12-prep-a_pdf')
        self.assertContains(response, 'Jennifer French Kamrin')

    def test_catalog_and_path_pages(self):
        response = self.client.get('/learn/paths/')
        self.assertContains(response, 'Frontend Developer (HTML, CSS, JavaScript)')
        self.assertContains(response, 'Full Stack Developer')
        response = self.client.get('/learn/paths/backend-developer/')
        self.assertContains(response, 'Admin, ownership and first APIs')
        self.assertContains(response, '/learn/http-requests/')
        self.assertEqual(self.client.get('/learn/paths/python-basics/').status_code, 200)
        self.assertEqual(self.client.get('/learn/paths/nope/').status_code, 404)

    def test_progress_and_you_are_here(self):
        from .catalog import job_view
        from .models import Path
        for slug in ('http-requests', 'json-views'):
            ExerciseProgress.objects.create(user=self.user, slug=slug, passed=True)
        job = job_view(Path.objects.get(slug='backend-developer'), self.user)
        self.assertEqual(job.done, 2)
        self.assertEqual(job.current_chapter.chapter.title, 'Models and migrations')
        self.assertEqual(job.next_exercise.slug, 'models')
        self.assertEqual(job.exercises_passed, (2, 17))

    def test_home_cockpit(self):
        ExerciseProgress.objects.create(user=self.user, slug='http-requests', passed=True)
        LearningEvent.objects.create(user=self.user, kind=LearningEvent.PASSED, slug='http-requests')
        response = self.client.get('/')
        self.assertContains(response, 'Backend Developer (Python, Django)')
        self.assertContains(response, 'Continue learning')
        self.assertContains(response, 'Recent activity')
        self.assertContains(response, '/learn/json-views/')

    def test_choose_path_changes_home(self):
        response = self.client.post('/learn/paths/frontend-developer/choose/')
        self.assertRedirects(response, '/')
        self.assertContains(self.client.get('/'), 'Frontend Developer (HTML, CSS, JavaScript)')
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.PATH_CHOSEN).exists())

    def test_skip_prerequisite(self):
        from .catalog import job_view
        from .models import Path
        response = self.client.post('/learn/paths/python-basics/skip/', {'skip': '1', 'next': '/learn/paths/backend-developer/'})
        self.assertRedirects(response, '/learn/paths/backend-developer/')
        job = job_view(Path.objects.get(slug='backend-developer'), self.user)
        self.assertTrue(job.prerequisites[0].skipped)
        self.assertEqual(job.prerequisites[0].percent, 100)
        self.client.post('/learn/paths/python-basics/skip/', {'skip': '0'})
        self.assertFalse(job_view(Path.objects.get(slug='backend-developer'), self.user).prerequisites[0].skipped)
        # Only prerequisites can be skipped.
        self.assertEqual(self.client.post('/learn/paths/sql-basics/skip/', {'skip': '1'}).status_code, 404)

    def test_coming_soon_sections_and_arabic_shell(self):
        for url in ('/learn/flashcards/', '/learn/flashcards/review/', '/learn/project/', '/learn/portfolio/'):
            self.assertEqual(self.client.get(url).status_code, 200)
        self.client.cookies['django_language'] = 'ar'
        response = self.client.get('/learn/paths/')
        self.assertContains(response, 'dir="rtl"')


PYTHON_TASK_SOLUTIONS = {
    '1': 'def filter_products(products, max_price):\n    return [p["name"] for p in products if p["price"] <= max_price]\n',
    '2': ('class BankAccount:\n    def __init__(self, owner, balance=0.0):\n        self.owner = owner\n'
          '        self.balance = balance\n\n    def deposit(self, amount):\n        self.balance += amount\n\n'
          '    def withdraw(self, amount):\n        if amount > self.balance:\n'
          '            raise ValueError("Insufficient funds")\n        self.balance -= amount\n'),
}


class PlacementTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        from .models import Path
        load_catalog()
        self.path = Path.objects.get(slug='python-basics')
        self.questions = self.path.placement_test['multiple_choice_questions']

    def answers(self, wrong=()):
        """Form data with every question right except the ids in `wrong`."""
        data = {}
        for q in self.questions:
            options = [o for o in q['options'] if o != q['correct_option']]
            data[f'q{q["id"]}'] = options[0] if q['id'] in wrong else q['correct_option']
        return data

    def test_page_hides_answers(self):
        response = self.client.get('/learn/paths/python-basics/placement/')
        self.assertContains(response, self.questions[0]['question'])
        self.assertContains(response, 'filter_products')
        self.assertNotContains(response, self.questions[0]['explanation'])
        self.assertContains(self.client.get('/learn/paths/backend-developer/'), '/learn/paths/python-basics/placement/')

    def test_task_tests_pass_with_solutions_and_fail_with_starters(self):
        from .placement import tasks
        for task in tasks(self.path):
            with self.subTest(task=task.id):
                self.assertTrue(run_tests(task, PYTHON_TASK_SOLUTIONS[str(task.id)])['all_passed'])
                self.assertFalse(run_tests(task, task.starter)['all_passed'])

    def test_passing_marks_the_path_done(self):
        from .catalog import job_view
        from .models import Path, PlacementAttempt
        data = self.answers(wrong={1, 2})  # 8 of 10 is the pass mark
        data.update({f'task{k}': v for k, v in PYTHON_TASK_SOLUTIONS.items()})
        response = self.client.post('/learn/paths/python-basics/placement/', data)
        self.assertContains(response, 'You passed')
        attempt = PlacementAttempt.objects.get(user=self.user)
        self.assertEqual((attempt.correct, attempt.tasks_passed, attempt.passed), (8, 2, True))
        job = job_view(Path.objects.get(slug='backend-developer'), self.user)
        self.assertTrue(job.prerequisites[0].skipped)
        self.assertEqual(job.prerequisites[0].percent, 100)
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.PLACEMENT,
                                                     data__passed=True).exists())

    def test_failing_skips_only_the_chapters_answered_right(self):
        from .catalog import SKIPPED, TODO, SOON, job_view
        from .models import Path
        # Question 1 (variables) wrong, coding tasks left as the starter code.
        response = self.client.post('/learn/paths/python-basics/placement/', self.answers(wrong={1}))
        self.assertContains(response, 'Not this time')
        job = job_view(Path.objects.get(slug='backend-developer'), self.user)
        python = job.prerequisites[0]
        self.assertFalse(python.skipped)
        statuses = {ch.chapter.slug: ch.status for ch in python.chapters}
        self.assertNotEqual(statuses['variables-and-primitive-types'], SKIPPED)
        self.assertEqual(statuses['strings-and-string-formatting'], SKIPPED)
        self.assertEqual(statuses['lists-and-dictionaries'], SKIPPED)  # both of its questions right
        self.assertIn(statuses['functions-and-parameters'], (TODO, SOON))  # its coding task failed
        self.assertIn(statuses['first-look-at-classes'], (TODO, SOON))
        skipped_events = LearningEvent.objects.filter(user=self.user, kind=LearningEvent.CHAPTER_SKIPPED)
        self.assertEqual(skipped_events.count(), 6)
        # Shown on the path page too.
        self.assertContains(self.client.get('/learn/paths/python-basics/'), 'chapters you already know are skipped')

    def test_javascript_tasks_are_graded_from_the_browser(self):
        from .models import Path
        response = self.client.get('/learn/paths/javascript-fundamentals/placement/')
        self.assertContains(response, 'typeof null')
        self.assertContains(response, 'cheapTitles')
        self.assertContains(response, 'web-runner.js')
        self.assertContains(response, 'task-tests-1')  # the tests the browser runs
        js = Path.objects.get(slug='javascript-fundamentals')
        for q in js.placement_test['multiple_choice_questions']:
            self.assertIn(q['correct_option'], q['options'])
        answers = {f'q{q["id"]}': q['correct_option'] for q in js.placement_test['multiple_choice_questions']}
        passing = lambda ids: json.dumps({'tests': [{'id': i, 'outcome': 'passed'} for i in ids]})
        response = self.client.post('/learn/paths/javascript-fundamentals/placement/', {
            **answers, 'task1': 'function cheapTitles() {}', 'task1_result': passing(['filters', 'empty']),
            'task2': '', 'task2_result': passing(['string', 'bumped', 'kept'])})
        self.assertContains(response, 'Not this time')  # one of task 1's tests did not pass
        self.assertContains(response, '1 of 2 coding tasks passing')
        response = self.client.post('/learn/paths/javascript-fundamentals/placement/', {
            **answers, 'task1_result': passing(['filters', 'empty', 'unchanged']),
            'task2_result': passing(['string', 'bumped', 'kept'])})
        self.assertContains(response, 'You passed')

    def test_paths_without_a_test(self):
        self.assertEqual(self.client.get('/learn/paths/sql-basics/placement/').status_code, 404)


def sample_generated_path(title='Tailwind basics'):
    chapter = lambda n: {
        'title': f'Chapter {n}', 'learning_goal': 'you can style a card with utility classes',
        'exercise_idea': 'Style a profile card.',
        'lesson': 'Tailwind gives you small classes. ' * 10 + '\n\n```html\n<div class="p-4">Hi</div>\n```\n<script>x()</script>',
        'slides': [{'title': 'Utilities', 'points': ['One class, one job']}, {'title': 'Spacing', 'points': ['p-4']}],
        'quiz': [{'question': f'Q{i}?', 'options': ['a', 'b', 'c', 'd'], 'answer': 1, 'explanation': 'Because b.'}
                 for i in range(3)],
    }
    return {
        'title': title, 'summary': 'Style pages with utility classes.', 'level': 'beginner', 'hours': 9,
        'project': {'title': 'A landing page', 'brief': 'Build one.', 'skills_used': ['Tailwind']},
        'courses': [{'title': 'Getting started', 'hours': 4, 'language': 'css', 'chapters': [chapter(1), chapter(2)]},
                    {'title': 'Layout', 'hours': 5, 'language': 'css', 'chapters': [chapter(3)]}],
    }


class GeneratorTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()
        patcher = mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def generate(self, replies, **data):
        replies = list(replies)
        with mock.patch('learn.generator._ask_gemini', side_effect=lambda system, messages: replies.pop(0)) as ask:
            response = self.client.post('/learn/paths/generate/', {'skill': 'Tailwind basics', 'level': 'beginner',
                                                                   'hours': 3, **data})
        return response, ask

    def test_clean_path_accepts_good_json_and_lists_problems(self):
        from .generator import clean_path
        cleaned, errors = clean_path(sample_generated_path())
        self.assertEqual(errors, [])
        bad = sample_generated_path()
        bad['level'] = 'expert'
        bad['courses'][0]['chapters'][0]['quiz'][0]['answer'] = 7
        del bad['courses'][1]['chapters'][0]['slides']
        _, errors = clean_path(bad)
        self.assertEqual(len(errors), 3, errors)
        self.assertEqual(clean_path([])[1], ['The reply must be one JSON object.'])

    def test_generates_a_clickable_ai_path(self):
        from .models import Path
        response, ask = self.generate([json.dumps(sample_generated_path())])
        path = Path.objects.get(owner=self.user)
        self.assertRedirects(response, f'/learn/paths/{path.slug}/')
        self.assertTrue(path.ai_generated)
        self.assertEqual(path.request['hours_per_week'], 3)
        self.assertIn('Hours per week: 3', ask.call_args[0][1][0]['content'])
        page = self.client.get(f'/learn/paths/{path.slug}/')
        self.assertContains(page, 'AI-generated')
        chapter = path.courses.first().chapters.first()
        self.assertContains(page, f'/learn/paths/{path.slug}/chapters/{chapter.slug}/')
        self.assertContains(self.client.get('/learn/paths/?tab=mine'), 'Tailwind basics')
        lesson = self.client.get(f'/learn/paths/{path.slug}/chapters/{chapter.slug}/')
        self.assertContains(lesson, 'Tailwind gives you small classes')
        self.assertContains(lesson, '&lt;script&gt;')  # raw HTML from the AI shows as text
        self.assertNotContains(lesson, '<script>x()')
        self.assertNotContains(lesson, 'Because b.')  # explanations wait until the quiz is answered
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.PATH_GENERATED).exists())

    def test_quiz_finishes_a_generated_chapter(self):
        from .catalog import DONE, skill_view, chapter_marks
        from .models import ChapterProgress, Path
        self.generate([json.dumps(sample_generated_path())])
        path = Path.objects.get(owner=self.user)
        chapter = path.courses.first().chapters.first()
        url = f'/learn/paths/{path.slug}/chapters/{chapter.slug}/'
        response = self.client.post(url, {'q0': '1', 'q1': '0', 'q2': '0'})
        self.assertContains(response, '1 of 3 right')
        self.assertFalse(ChapterProgress.objects.get(user=self.user, chapter=chapter).done)
        response = self.client.post(url, {'q0': '1', 'q1': '1', 'q2': '0'})
        self.assertContains(response, 'Chapter completed')
        view = skill_view(path, {}, set(), marks=chapter_marks(self.user))
        self.assertEqual(view.chapters[0].status, DONE)
        self.assertEqual(view.done, 1)
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.LESSON_FINISHED).exists())

    def test_bad_reply_is_retried_once_then_refused(self):
        from .models import Path
        good = json.dumps(sample_generated_path())
        response, ask = self.generate(['not json', good])
        self.assertEqual(ask.call_count, 2)
        self.assertIn('problems', ask.call_args[0][1][-1]['content'])
        self.assertEqual(Path.objects.filter(owner=self.user).count(), 1)
        response, ask = self.generate(['{"title": 1}', '{"title": 2}'])
        self.assertContains(response, 'nothing was saved')
        self.assertEqual(Path.objects.filter(owner=self.user).count(), 1)

    def test_blocked_network_fails_gracefully(self):
        class ConnectError(Exception):
            pass
        from .models import Path
        with mock.patch('learn.generator._ask_gemini', side_effect=ConnectError('proxy said no')):
            response = self.client.post('/learn/paths/generate/', {'skill': 'Tailwind basics', 'level': 'beginner', 'hours': 3})
        self.assertContains(response, 'Could not reach the AI service')
        self.assertFalse(Path.objects.filter(owner=self.user).exists())

    def test_no_ai_configured(self):
        with mock.patch.dict('os.environ', {'GEMINI_API_KEY': '', 'GOOGLE_API_KEY': '', 'ANTHROPIC_API_KEY': '',
                                            'LEARN_TUTOR_BACKEND': 'api'}):
            response = self.client.get('/learn/paths/generate/')
        self.assertContains(response, 'not set up on this server')

    def test_catalog_topics_point_to_the_catalog(self):
        response, ask = self.generate([], skill='SQL')
        self.assertContains(response, 'The catalog already has')
        self.assertEqual(ask.call_count, 0)
        response, ask = self.generate([json.dumps(sample_generated_path('SQL tricks'))], skill='SQL', anyway='1')
        self.assertEqual(ask.call_count, 1)

    def test_generated_paths_are_private_and_deletable(self):
        from .models import Path
        self.generate([json.dumps(sample_generated_path())])
        path = Path.objects.get(owner=self.user)
        other = User.objects.create_user('other', password='pw')
        self.client.force_login(other)
        self.assertEqual(self.client.get(f'/learn/paths/{path.slug}/').status_code, 404)
        self.assertNotContains(self.client.get('/learn/paths/?tab=mine'), 'Tailwind basics')
        self.assertEqual(self.client.post(f'/learn/paths/{path.slug}/delete/').status_code, 404)
        self.client.force_login(self.user)
        self.assertRedirects(self.client.post(f'/learn/paths/{path.slug}/delete/'), '/learn/paths/generate/')
        self.assertFalse(Path.objects.filter(pk=path.pk).exists())

    def test_daily_limit(self):
        from . import generator
        with mock.patch.object(generator, 'DAILY_LIMIT', 1):
            self.generate([json.dumps(sample_generated_path())])
            response, ask = self.generate([json.dumps(sample_generated_path())])
        self.assertContains(response, 'most paths allowed today')
        self.assertEqual(ask.call_count, 0)


class Day5Tests(SignedInTestCase):
    """Capstone pictures, practice badges, the supported languages list and the tutor on generated chapters."""

    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()
        patcher = mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def generated_path(self):
        from .models import Path
        with mock.patch('learn.generator._ask_gemini', return_value=json.dumps(sample_generated_path())):
            self.client.post('/learn/paths/generate/', {'skill': 'Tailwind basics', 'level': 'beginner', 'hours': 3})
        return Path.objects.get(owner=self.user)

    def test_finds_languages_by_whole_word(self):
        from .languages import find_languages
        keys = lambda text: [lang['key'] for lang in find_languages(text)]
        self.assertEqual(keys('Tailwind basics'), ['css'])
        self.assertEqual(keys('React Native apps'), ['mobile'])  # the longer name wins
        self.assertEqual(keys('HTML then JavaScript'), ['html', 'javascript'])
        self.assertEqual(keys('Django forms'), ['django'])  # "go" is not found inside "django"
        self.assertEqual(keys('C# for games'), ['compiled'])
        self.assertEqual(keys('C++ for beginners'), ['cpp'])
        self.assertEqual(keys('PHP and Laravel'), ['php', 'laravel'])
        self.assertEqual(keys('TypeScript generics'), ['typescript'])
        self.assertEqual(keys('بايثون للمبتدئين'), ['python'])
        self.assertEqual(keys('Cooking'), [])

    def test_badges_and_pictures(self):
        from .languages import HANDS_ON, READING, SOON, art_for, practice
        from .models import Path
        backend, frontend = Path.objects.get(slug='backend-developer'), Path.objects.get(slug='frontend-developer')
        self.assertEqual(art_for(backend), 'api')
        self.assertEqual(practice(backend, 10), HANDS_ON)
        self.assertEqual(practice(frontend, 0), SOON)
        self.assertEqual(practice(Path.objects.get(slug='git-github'), 0), READING)
        generated = self.generated_path()
        self.assertEqual(art_for(generated), 'style')  # Tailwind is CSS
        self.assertEqual(practice(generated), READING)  # no exercise passed its check
        page = self.client.get('/learn/paths/')
        self.assertContains(page, 'art-api')
        self.assertContains(self.client.get('/learn/paths/?tab=mine'), 'art-style')
        self.assertContains(self.client.get('/learn/paths/?tab=mine'), 'Reading and quizzes')
        self.assertContains(page, 'Reading and quizzes')
        path_page = self.client.get(f'/learn/paths/{generated.slug}/')
        self.assertContains(path_page, 'class="journey"')
        first = generated.courses.first().chapters.first()
        self.assertContains(path_page, f'class="btn primary" href="/learn/paths/{generated.slug}/chapters/{first.slug}/"')

    def test_languages_page_and_generate_hint(self):
        page = self.client.get('/learn/languages/')
        self.assertContains(page, 'What you can practise')
        self.assertContains(page, 'Flutter')
        generate = self.client.get('/learn/paths/generate/')
        self.assertContains(generate, 'id="lang-data"')
        self.assertContains(generate, 'tailwind')
        self.assertContains(self.client.get('/'), '/learn/languages/')

    def test_tutor_on_a_generated_chapter(self):
        generated = self.generated_path()
        chapter = generated.courses.first().chapters.first()
        page = self.client.get(f'/learn/paths/{generated.slug}/chapters/{chapter.slug}/')
        topic = tutor.chapter_topic(chapter)
        self.assertContains(page, f'/learn/tutor/{topic}/ask/')
        reply = mock.patch('learn.tutor.stream_reply', return_value=iter([
            ('text', 'Utility classes are small.'), ('final', SimpleNamespace(stop_reason='end_turn'))]))
        with reply as stream:
            response = self.client.post(f'/learn/tutor/{topic}/ask/', {'question': 'What is a utility class?'},
                                        content_type='application/json')
            body = b''.join(response.streaming_content).decode()
        self.assertIn('Utility classes are small.', body)
        system = stream.call_args[0][0][1]['text']
        self.assertIn('Tailwind gives you small classes', system)  # the lesson
        self.assertIn('right answer', system)  # the quiz, for the tutor only
        self.assertEqual(TutorMessage.objects.filter(user=self.user, topic=topic).count(), 2)
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.HINT, slug=chapter.slug).exists())
        # Someone else's generated chapter stays private.
        other = User.objects.create_user('other', password='pw')
        self.client.force_login(other)
        self.assertEqual(self.client.post(f'/learn/tutor/{topic}/ask/', {'question': 'Hi'},
                                          content_type='application/json').status_code, 404)
        self.assertEqual(self.client.post(f'/learn/tutor/{topic}/clear/').status_code, 404)

    def test_finishing_a_chapter_celebrates_once(self):
        generated = self.generated_path()
        chapter = generated.courses.first().chapters.first()
        url = f'/learn/paths/{generated.slug}/chapters/{chapter.slug}/'
        self.assertContains(self.client.post(url, {'q0': '1', 'q1': '1', 'q2': '0'}), 'celebrate')
        self.assertNotContains(self.client.post(url, {'q0': '1', 'q1': '1', 'q2': '0'}), 'success celebrate')


class MakeInvitesTests(TestCase):
    def test_prints_working_codes(self):
        from django.core.management import call_command
        out = io.StringIO()
        call_command('make_invites', '2', '--note', 'Testers', stdout=out)
        codes = InviteCode.objects.filter(note='Testers')
        self.assertEqual(codes.count(), 2)
        self.assertIn('/accounts/signup/', out.getvalue())
        self.assertIn(codes.first().code, out.getvalue())


class DiagramTests(SignedInTestCase):
    """Mind maps and diagrams the AI writes are checked before saving, and drawn on the page."""

    def test_clean_diagram_keeps_safe_kinds_only(self):
        from .diagrams import clean_diagram, clean_lesson
        self.assertEqual(clean_diagram('```mermaid\nflowchart LR\n  A --> B\n```'), 'flowchart LR\n  A --> B')
        self.assertTrue(clean_diagram('mindmap\n  root((Tailwind))\n    Utilities'))
        self.assertEqual(clean_diagram('pie title Pets\n "Dogs" : 3'), '')  # not a kind we draw
        self.assertEqual(clean_diagram('%%{init: {"theme": "dark"}}%%\nflowchart LR\n A --> B'), '')
        self.assertEqual(clean_diagram('flowchart LR\n A --> B\n click A "https://x.test"'), '')
        self.assertEqual(clean_diagram('flowchart LR\n A["<img src=x onerror=y>"] --> B'), '')
        self.assertEqual(clean_diagram('flowchart LR\n' + ' A --> B\n' * 50), '')
        self.assertEqual(clean_diagram(42), '')
        lesson = 'Intro\n```mermaid\nflowchart LR\n A --> B\n```\nMore\n```mermaid\nnot a diagram\n```\nEnd'
        self.assertEqual(clean_lesson(lesson), 'Intro\n```mermaid\nflowchart LR\n A --> B\n```\nMore\n\nEnd')

    def test_generated_chapter_shows_mind_map_and_slide_diagram(self):
        from .generator import clean_path, save_path
        data = sample_generated_path()
        chapter = data['courses'][0]['chapters'][0]
        chapter['mind_map'] = 'mindmap\n  root((Tailwind))\n    Utilities\n    Layout'
        chapter['slides'][0] = {'title': 'Flow', 'diagram': 'flowchart LR\n  A[Class] --> B[Style]'}
        chapter['slides'][1]['diagram'] = 'pie\n "x" : 1'  # dropped, the slide keeps its points
        cleaned, errors = clean_path(data)
        self.assertEqual(errors, [])
        saved = cleaned['courses'][0]['chapters'][0]
        self.assertEqual(saved['slides'][0]['points'], [])
        self.assertEqual(saved['slides'][1]['diagram'], '')
        path = save_path(self.user, cleaned, {'skill': 'Tailwind basics', 'language': 'en'})
        first = path.courses.first().chapters.first()
        page = self.client.get(f'/learn/paths/{path.slug}/chapters/{first.slug}/')
        self.assertContains(page, 'The big picture')
        self.assertContains(page, 'root((Tailwind))')
        self.assertContains(page, 'A[Class] --&gt; B[Style]')
        self.assertContains(page, 'mermaid-11.4.1.min.js')

    def test_backend_lessons_have_diagrams(self):
        page = self.client.get('/learn/http-requests/?view=full')
        self.assertContains(page, 'class="language-mermaid"')
        self.assertContains(page, 'mermaid-11.4.1.min.js')

    def test_prompt_asks_for_diagrams(self):
        from .generator import build_request
        system, _ = build_request('Tailwind', 'beginner', 3, 'ar')
        self.assertIn('mind_map', system)
        self.assertIn('Labels are 1 to 4 words in Arabic', system)


class HowThisWorksTests(SignedInTestCase):
    def test_each_step_links_to_where_it_happens(self):
        page = self.client.get('/')
        for url in ('/learn/paths/', '/learn/flashcards/', '/learn/project/', '/learn/portfolio/'):
            self.assertContains(page, f'class="how-step" href="{url}"')
        self.assertContains(page, 'Five steps, in any order')


def sample_cards(n=8, concepts=1):
    cards = []
    for i in range(n):
        if i < concepts:
            cards.append({'kind': 'concept', 'language': 'python', 'front': f'Why does idea {i} matter?',
                          'code': '', 'solution': '', 'expected': '', 'back': 'Because it does.'})
        elif i % 2:
            cards.append({'kind': 'output', 'language': 'python', 'front': f'What does `step{i}` print?',
                          'code': f'x = {i}\nprint(x * 2)', 'solution': '', 'expected': 'wrong on purpose',
                          'back': f'It prints {i * 2}.'})
        else:
            cards.append({'kind': 'complete', 'language': 'python', 'front': f'Make it print {i}.',
                          'code': f'print(____)', 'solution': f'print({i})', 'expected': str(i), 'back': 'Pass the number.'})
    return {'cards': cards}


class FlashcardTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()
        patcher = mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'test-key'})
        patcher.start()
        self.addCleanup(patcher.stop)
        from .models import Chapter
        self.chapter = Chapter.objects.get(slug=Chapter.objects.filter(course__path__slug='python-basics')
                                           .order_by('course__order', 'order').first().slug)

    def add(self, chapter=None, replies=None, **data):
        replies = list(replies if replies is not None else [json.dumps(sample_cards())])
        with mock.patch('learn.generator._ask_gemini', side_effect=lambda system, messages: replies.pop(0)) as ask:
            response = self.client.post(f'/learn/flashcards/add/{(chapter or self.chapter).slug}/', data)
        return response, ask

    def test_clean_cards_lists_problems(self):
        from .flashcards import clean_cards
        cards, errors = clean_cards(sample_cards())
        self.assertEqual((len(cards), errors), (8, []))
        bad = sample_cards(6, concepts=3)
        bad['cards'].append({'kind': 'complete', 'front': 'No blank', 'code': 'print(1)', 'solution': 'print(1)', 'back': 'x'})
        bad['cards'].append({'kind': 'concept', 'front': '', 'back': 'x'})
        _, errors = clean_cards(bad)
        self.assertEqual(len(errors), 3, errors)  # the two broken cards, and too many concept cards
        self.assertEqual(clean_cards([])[1], ['The reply must be a JSON object with a "cards" list.'])

    def test_adding_a_deck_writes_it_once_and_queues_it(self):
        from .models import CardReview, Flashcard, LearningEvent
        response, ask = self.add()
        self.assertRedirects(response, f'/learn/flashcards/?added={self.chapter.slug}', fetch_redirect_response=False)
        system, messages = ask.call_args.args
        self.assertIn('"complete": front says', system)
        self.assertIn(self.chapter.title, messages[0]['content'])
        self.assertEqual(Flashcard.objects.filter(chapter=self.chapter, source=Flashcard.AI).count(), 8)
        self.assertEqual(CardReview.objects.filter(user=self.user).count(), 8)
        # Python cards were run: expected output is what Python really printed.
        self.assertEqual(Flashcard.objects.get(chapter=self.chapter, order=1).expected, '2')
        self.assertEqual(Flashcard.objects.get(chapter=self.chapter, order=2).expected, '2')
        self.assertTrue(LearningEvent.objects.filter(kind=LearningEvent.CARDS_ADDED, data__written=True).exists())
        # A second learner gets the same deck without asking the AI again.
        other = User.objects.create_user('other', password='pw')
        self.client.force_login(other)
        _, ask = self.add()
        ask.assert_not_called()
        self.assertEqual(CardReview.objects.filter(user=other).count(), 8)
        page = self.client.get('/learn/flashcards/')
        self.assertContains(page, '8 cards due')
        self.assertContains(page, self.chapter.title)

    def test_bad_reply_is_retried_then_refused(self):
        from .models import Flashcard
        response, ask = self.add(replies=['not json', json.dumps(sample_cards(3))])
        self.assertEqual(ask.call_count, 2)
        self.assertFalse(Flashcard.objects.exists())
        page = self.client.get(response.url)
        self.assertContains(page, "didn&#x27;t pass the checks")

    def test_quiz_cards_when_no_ai(self):
        from .flashcards import ensure_deck
        from .generator import save_path, clean_path
        from .models import Flashcard
        path = save_path(self.user, clean_path(sample_generated_path())[0], {'skill': 'Tailwind'})
        chapter = path.courses.first().chapters.first()
        with mock.patch('learn.generator.ai_available', return_value=False):
            cards, written = ensure_deck(chapter, self.user)
        self.assertTrue(written)
        self.assertEqual({c.source for c in cards}, {Flashcard.QUIZ})
        self.assertEqual(len(cards), len(chapter.content['quiz']))
        # The chapter page offers the deck, then links to the review.
        page = self.client.get(f'/learn/paths/{path.slug}/chapters/{chapter.slug}/')
        self.assertContains(page, 'Add to my flashcards')
        self.add(chapter=chapter, next=f'/learn/paths/{path.slug}/chapters/{chapter.slug}/#flashcards')
        page = self.client.get(f'/learn/paths/{path.slug}/chapters/{chapter.slug}/')
        self.assertContains(page, 'Review now')

    def test_other_learners_generated_chapters_are_hidden(self):
        from .generator import save_path, clean_path
        other = User.objects.create_user('other', password='pw')
        path = save_path(other, clean_path(sample_generated_path())[0], {'skill': 'Tailwind'})
        response, _ = self.add(chapter=path.courses.first().chapters.first())
        self.assertEqual(response.status_code, 404)

    def test_schedule_moves_wrong_cards_back_and_right_ones_later(self):
        from datetime import timedelta
        from django.utils import timezone
        from .flashcards import AGAIN, EASY, GOOD, schedule
        from .models import CardReview
        self.add()
        review = CardReview.objects.filter(user=self.user).first()
        now = timezone.now()
        today = timezone.localdate(now)
        schedule(review, GOOD, now)
        self.assertEqual((review.box, timezone.localdate(review.due_at)), (1, today + timedelta(days=1)))
        schedule(review, EASY, now)
        self.assertEqual((review.box, timezone.localdate(review.due_at)), (3, today + timedelta(days=7)))
        schedule(review, AGAIN, now)
        self.assertEqual((review.box, review.due_at, review.lapses, review.reviews), (0, now, 1, 3))

    def test_review_queue_across_days(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import CardReview, LearningEvent, XPEvent
        self.add()
        page = self.client.get('/learn/flashcards/review/')
        self.assertContains(page, '8 cards left')
        self.assertContains(page, 'Show answer')
        first = page.context['review']
        self.client.post('/learn/flashcards/review/', {'review': first.id, 'rating': 'again', 'seconds': '4'})
        # A wrong card goes to the back of today's queue.
        page = self.client.get('/learn/flashcards/review/')
        self.assertNotEqual(page.context['review'].id, first.id)
        self.assertEqual(page.context['left'], 8)
        for _ in range(8):
            review = self.client.get('/learn/flashcards/review/').context['review']
            self.client.post('/learn/flashcards/review/', {'review': review.id, 'rating': 'good'})
        page = self.client.get('/learn/flashcards/review/')
        self.assertContains(page, 'Done for today')
        self.assertTrue(XPEvent.objects.filter(user=self.user, key__startswith='cards:').exists())
        self.assertEqual(LearningEvent.objects.filter(kind=LearningEvent.CARD_REVIEWED).count(), 9)
        # Answering a card that isn't due changes nothing.
        before = CardReview.objects.get(id=first.id).due_at
        self.client.post('/learn/flashcards/review/', {'review': first.id, 'rating': 'easy'})
        self.assertEqual(CardReview.objects.get(id=first.id).due_at, before)
        # Tomorrow every card is due again.
        with mock.patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(days=1, hours=1)):
            self.assertEqual(self.client.get('/learn/flashcards/review/').context['left'], 8)
        self.assertContains(self.client.get('/'), 'Nothing due. Add a deck.')

    def test_remove_deck_and_arabic_page(self):
        from .models import CardReview
        self.add()
        self.client.post(f'/learn/flashcards/remove/{self.chapter.slug}/')
        self.assertFalse(CardReview.objects.exists())
        self.client.cookies['django_language'] = 'ar'
        page = self.client.get('/learn/flashcards/')
        self.assertContains(page, 'dir="rtl"')

    def test_card_text_keeps_code_and_escapes_html(self):
        from .flashcards import card_html
        self.assertEqual(card_html('Use `<b>` not <i>'), 'Use <code dir="ltr">&lt;b&gt;</code> not &lt;i&gt;')

    def test_broken_python_cards_are_sent_back_then_dropped(self):
        from .models import Flashcard
        broken = sample_cards(10)
        broken['cards'][2]['solution'] = 'print(1/0)'
        response, ask = self.add(replies=[json.dumps(broken), json.dumps(broken)])
        self.assertEqual(ask.call_count, 2)
        self.assertIn('does not run', ask.call_args.args[1][-1]['content'])
        self.assertEqual(Flashcard.objects.filter(chapter=self.chapter).count(), 9)

    def test_code_box_runs_python_and_checks_the_output(self):
        from .models import CardReview
        self.add()
        complete = CardReview.objects.get(user=self.user, card__order=2)
        def run(code, review=complete):
            return self.client.post('/learn/flashcards/run/', {'review': review.id, 'code': code},
                                    content_type='application/json').json()
        self.assertTrue(run('print(2)')['correct'])
        self.assertFalse(run('print(3)')['correct'])
        self.assertIn('ZeroDivisionError', run('print(1/0)')['error'])
        self.assertIn('____', run('print(____)')['error'])
        concept = self.client.get('/learn/flashcards/review/').context['review']
        self.client.post('/learn/flashcards/review/', {'review': concept.id, 'rating': 'good'})
        page = self.client.get('/learn/flashcards/review/')
        self.assertContains(page, 'id="code-box"')
        self.assertContains(page, 'Ask the tutor about this card')
        # Other learners' cards can't be run.
        other = User.objects.create_user('other', password='pw')
        self.client.force_login(other)
        self.assertEqual(self.client.post('/learn/flashcards/run/', {'review': complete.id, 'code': 'print(2)'},
                                          content_type='application/json').status_code, 404)

    def test_tutor_sees_the_card_and_the_code_box(self):
        from .models import CardReview
        from .tutor import FLASHCARD_TOPIC, build_card_turn, build_system
        self.add()
        review = CardReview.objects.get(user=self.user, card__order=2)
        turn = build_card_turn('Hint please', review.card, 'print(5)', '5\n')
        self.assertIn('Make it print 2.', turn)
        self.assertIn('print(5)', turn)
        self.assertIn('not seen it yet', turn)
        self.assertIn('flashcards', build_system(None, flashcards=True)[1]['text'])
        with mock.patch('learn.tutor.stream_reply', return_value=iter([('text', 'Try 2'), ('final', mock.Mock(stop_reason='end_turn'))])):
            response = self.client.post(f'/learn/tutor/{FLASHCARD_TOPIC}/ask/', {'question': 'Hint please', 'review': review.id,
                                        'code': 'print(5)'}, content_type='application/json')
            body = b''.join(response.streaming_content)
        self.assertIn(b'Try 2', body)


class GeneratedTabTests(SignedInTestCase):
    def test_generated_paths_have_their_own_tab_and_home_links_to_generate(self):
        from .catalog import load_catalog
        from .generator import clean_path, save_path
        load_catalog()
        path = save_path(self.user, clean_path(sample_generated_path())[0], {'skill': 'Tailwind'})
        featured = self.client.get('/learn/paths/')
        self.assertContains(featured, 'Featured paths')
        self.assertNotContains(featured, path.title)
        self.assertContains(featured, 'Python basics')
        mine = self.client.get('/learn/paths/?tab=mine')
        self.assertContains(mine, path.title)
        self.assertNotContains(mine, 'class="card job path-card"')
        home = self.client.get('/')
        self.assertContains(home, 'href="/learn/paths/generate/"')
        self.assertContains(home, 'My generated path (1)')


SAMPLE_SRS = {
    'title': 'Tool library', 'summary': 'Neighbours lend each other tools. Built for one building.',
    'goals': ['List tools', 'Book a tool for a day', 'See who has what'],
    'users': [{'name': 'Neighbour', 'needs': 'borrow a drill without buying one'}],
    'stories': [{'role': 'a neighbour', 'want': 'to book a drill', 'benefit': 'I can fix my shelf', 'priority': 'must'},
                {'role': 'an owner', 'want': 'to list my tools', 'benefit': '', 'priority': 'should'}],
    'data_models': [{'name': 'Tool', 'fields': ['name: CharField', 'owner: ForeignKey(User)'], 'relations': ''}],
    'endpoints': [{'method': 'GET', 'path': '/api/tools/', 'purpose': 'List tools'}],
    'done_checks': ['A booked tool shows as taken'],
    'gaps': [],
    'milestones': [
        {'title': 'Set up', 'goal': 'The site runs', 'tasks': ['Start a Django project', 'Add an app'], 'chapters': ['nope']},
        {'title': 'Models', 'goal': 'Tools are stored', 'tasks': ['Write the Tool model'], 'chapters': [], 'skill': 'Django models'},
    ],
}


class ProjectSrsTests(SignedInTestCase):
    """Day 7: a described or uploaded project becomes an SRS and a checklist."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict('os.environ', {'GEMINI_API_KEY': 'test'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_clean_srs_numbers_tasks_and_drops_unknown_chapters(self):
        from .projects import clean_srs
        srs, errors = clean_srs(SAMPLE_SRS, valid_chapters={'real'})
        self.assertEqual(errors, [])
        self.assertEqual([t['id'] for t in srs['milestones'][0]['tasks']], ['m1-t1', 'm1-t2'])
        self.assertEqual(srs['milestones'][0]['chapters'], [])

    def test_clean_srs_reports_problems(self):
        from .projects import clean_srs
        _, errors = clean_srs({**SAMPLE_SRS, 'stories': [{'role': 'x', 'want': 'y', 'priority': 'maybe'}], 'milestones': []})
        self.assertTrue(any('priority' in e for e in errors))
        self.assertTrue(any('milestones' in e for e in errors))

    def test_describe_writes_srs_and_walkthrough(self):
        with mock.patch('learn.generator.ask', return_value=json.dumps(SAMPLE_SRS)) as ask:
            response = self.client.post('/learn/project/', {'mode': 'describe', 'what': 'A site where neighbours lend tools to each other.'})
        from .models import Project
        project = Project.objects.get(user=self.user)
        self.assertRedirects(response, f'/learn/project/{project.id}/')
        self.assertIn('neighbours lend tools', ask.call_args[0][1][0]['content'])
        page = self.client.get(f'/learn/project/{project.id}/')
        self.assertContains(page, 'Write the Tool model')
        self.assertContains(page, '/api/tools/')
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.PROJECT_SRS).exists())

    def test_upload_markdown_lists_missing_sections_as_gaps(self):
        srs = {**SAMPLE_SRS, 'data_models': [], 'done_checks': []}
        upload = io.BytesIO(b'# Tool library\n\nNeighbours can list tools and book them for a day. ' * 3)
        upload.name = 'srs.md'
        with mock.patch('learn.generator.ask', return_value=json.dumps(srs)) as ask:
            self.client.post('/learn/project/', {'mode': 'upload', 'srs': upload})
        from .models import Project
        project = Project.objects.get(user=self.user)
        self.assertEqual(project.source, Project.UPLOADED)
        self.assertIn('<srs>', ask.call_args[0][1][0]['content'])
        self.assertEqual({g['section'] for g in project.srs['gaps']}, {'data_models', 'done_checks'})
        self.assertContains(self.client.get(f'/learn/project/{project.id}/'), 'Gaps to fill')

    def test_upload_docx_and_pdf_text(self):
        import zipfile
        from .projects import read_upload
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             '<w:body><w:p><w:r><w:t>Users can book tools for a day and return them the next morning.</w:t></w:r></w:p>'
                             '<w:p><w:r><w:t>Owners list their tools with a photo and a short description.</w:t></w:r></w:p></w:body></w:document>')
        docx = io.BytesIO(buffer.getvalue())
        docx.name, docx.size = 'srs.docx', len(buffer.getvalue())
        self.assertIn('Owners list their tools', read_upload(docx))
        from pypdf import PdfWriter
        pdf_buffer = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(200, 200)
        writer.write(pdf_buffer)
        pdf = io.BytesIO(pdf_buffer.getvalue())
        pdf.name, pdf.size = 'scan.pdf', len(pdf_buffer.getvalue())
        from .projects import UploadError
        with self.assertRaisesMessage(UploadError, 'scanned PDF'):
            read_upload(pdf)

    def test_upload_rejects_other_types(self):
        upload = io.BytesIO(b'x' * 200)
        upload.name = 'srs.exe'
        response = self.client.post('/learn/project/', {'mode': 'upload', 'srs': upload})
        self.assertContains(response, 'Upload a PDF, Word')

    def _project(self, user=None):
        from .models import Project
        from .projects import clean_srs
        srs, _ = clean_srs(SAMPLE_SRS)
        return Project.objects.create(user=user or self.user, title='Tool library', source=Project.DESCRIBED, srs=srs)

    def test_ticking_tasks_tracks_progress_and_awards_milestone_xp(self):
        project = self._project()
        url = f'/learn/project/{project.id}/check/'
        data = self.client.post(url, {'task': 'm2-t1', 'done': True}, content_type='application/json').json()
        self.assertEqual(data['progress'], {'done': 1, 'total': 3, 'percent': 33})
        self.assertEqual(data['finished'], ['m2'])
        self.assertTrue(XPEvent.objects.filter(user=self.user, key=f'project:{project.id}:m2').exists())
        self.assertEqual(self.client.post(url, {'task': 'm9-t9', 'done': True}, content_type='application/json').status_code, 400)

    def test_other_learners_cannot_open_a_project(self):
        other = User.objects.create_user('other', password='pw')
        project = self._project(other)
        self.assertEqual(self.client.get(f'/learn/project/{project.id}/').status_code, 404)
        self.assertEqual(self.client.post(f'/learn/tutor/project-{project.id}/ask/', {'question': 'hi'},
                                          content_type='application/json').status_code, 404)

    def test_tutor_knows_the_project(self):
        project = self._project()
        project.done = ['m1-t1']
        from .projects import tutor_context
        context = tutor_context(project)
        self.assertIn('[x] Start a Django project', context)
        self.assertIn('[ ] Add an app', context)
        self.assertIn('Tool: name: CharField', context)

    def test_update_answers_keeps_ticks_on_tasks_that_remain(self):
        project = self._project()
        project.done = ['m1-t1', 'm2-t1']
        project.save()
        new = {**SAMPLE_SRS, 'milestones': [{'title': 'Plan', 'tasks': ['Sketch the pages']}, SAMPLE_SRS['milestones'][0],
                                            {'title': 'Pages', 'tasks': ['Tool list page']}]}
        with mock.patch('learn.generator.ask', return_value=json.dumps(new)):
            response = self.client.post(f'/learn/project/{project.id}/update/', {'answers': 'Only my building.'})
        self.assertRedirects(response, f'/learn/project/{project.id}/?updated=1')
        project.refresh_from_db()
        self.assertEqual(project.done, ['m2-t1'])  # "Start a Django project" moved to m2; the Tool model task is gone
        self.assertEqual(project.srs['milestones'][2]['title'], 'Pages')

    def test_steps_without_a_course_offer_to_generate_one(self):
        project = self._project()
        page = self.client.get(f'/learn/project/{project.id}/')
        self.assertContains(page, '/learn/paths/generate/?skill=Django%20models')
        self.assertContains(page, '/learn/paths/generate/?skill=Set%20up')  # no skill given: the title
        self.assertContains(self.client.get('/learn/paths/generate/?skill=Django%20models'), 'value="Django models"')

    # --- Team projects (Day 7b) ---

    def _join(self, project, name='teammate'):
        mate = User.objects.create_user(name, password='pw')
        from .projects import ensure_join_code
        code = ensure_join_code(project)
        self.client.force_login(mate)
        response = self.client.post('/learn/project/join/', {'code': code.lower()})
        self.assertRedirects(response, f'/learn/project/{project.id}/?joined=1')
        return mate

    def test_teammate_joins_with_code_and_shares_ticks(self):
        project = self._project()
        page = self.client.get(f'/learn/project/{project.id}/')
        self.assertContains(page, project.join_code)
        self._join(project)
        self.client.post(f'/learn/project/{project.id}/check/', {'task': 'm1-t1', 'done': True}, content_type='application/json')
        project.refresh_from_db()
        self.assertEqual(project.done, ['m1-t1'])
        page = self.client.get('/learn/project/')
        self.assertContains(page, 'Team project of')
        self.assertNotContains(self.client.get(f'/learn/project/{project.id}/'), project.join_code)  # only the owner shares it

    def test_wrong_code_does_not_join(self):
        project = self._project()
        self.client.post('/learn/project/join/', {'code': 'ZZZZZZ'})
        self.assertFalse(project.members.exists())

    def test_claims_show_who_does_each_task(self):
        project = self._project()
        mate = self._join(project)
        data = self.client.post(f'/learn/project/{project.id}/claim/', {'task': 'm1-t2', 'take': True},
                                content_type='application/json').json()
        self.assertTrue(data['mine'])
        project.refresh_from_db()
        self.assertEqual(project.claims, {'m1-t2': mate.id})
        self.client.force_login(self.user)
        page = self.client.get(f'/learn/project/{project.id}/')
        self.assertContains(page, '<bdi>teammate</bdi>', count=2)  # team list and the task
        from .projects import tutor_context
        self.assertIn('Add an app (taken by teammate)', tutor_context(project, self.user))

    def test_teammate_leaves_but_cannot_delete(self):
        project = self._project()
        mate = self._join(project)
        self.client.post(f'/learn/project/{project.id}/claim/', {'task': 'm1-t1', 'take': True}, content_type='application/json')
        self.client.post(f'/learn/project/{project.id}/delete/')
        project.refresh_from_db()
        self.assertFalse(project.members.filter(user=mate).exists())
        self.assertEqual(project.claims, {})
        self.assertEqual(self.client.get(f'/learn/project/{project.id}/').status_code, 404)

    def test_milestone_xp_goes_to_whoever_finishes_it(self):
        project = self._project()
        mate = self._join(project)
        self.client.post(f'/learn/project/{project.id}/check/', {'task': 'm2-t1', 'done': True}, content_type='application/json')
        self.assertTrue(XPEvent.objects.filter(user=mate, key=f'project:{project.id}:m2').exists())
        self.client.force_login(self.user)
        self.client.post(f'/learn/project/{project.id}/check/', {'task': 'm1-t1', 'done': True}, content_type='application/json')
        self.assertFalse(XPEvent.objects.filter(user=self.user, key=f'project:{project.id}:m2').exists())


class WebExerciseTests(SignedInTestCase):
    """HTML, CSS and JavaScript exercises: the browser runs the tests, the server records them."""

    def test_content_is_complete(self):
        from .web_exercises import load_web_exercises
        exercises = load_web_exercises()
        self.assertGreaterEqual(len(exercises), 2)
        for exercise in exercises:
            with self.subTest(exercise=exercise.slug):
                self.assertEqual(set(exercise.starter_files), set(exercise.files))
                self.assertEqual(set(exercise.solution_files), set(exercise.files))
                for t in exercise.tests_meta:
                    self.assertIn(f"test('{t['id']}'", exercise.tests_source)
                    self.assertTrue(t.get('description_ar'))
                self.assertTrue((exercise.path / 'instructions.ar.md').exists())
                self.assertEqual([q['answer'] for q in exercise.quiz], [q['answer'] for q in exercise.ar['quiz']])
                self.assertIsNotNone(get_exercise(exercise.slug))

    def test_front_end_chapters_link_them(self):
        from .catalog import load_catalog
        from .models import Chapter
        load_catalog()
        self.assertEqual(Chapter.objects.get(slug='flexbox-layouts').exercises, ['flexbox-navbar'])
        self.assertEqual(Chapter.objects.get(slug='fetching-data-with-fetch-api').exercises, ['fetch-user-cards'])
        self.assertContains(self.client.get('/learn/paths/html-css-foundations/'), '/learn/flexbox-navbar/')

    def test_page(self):
        response = self.client.get('/learn/flexbox-navbar/')
        self.assertContains(response, 'web-runner.js')
        self.assertContains(response, 'style.css')
        self.assertContains(response, 'The bar is a flex container')
        self.assertNotContains(response, 'list-style: none;\n  display: flex;')  # the solution stays hidden
        self.client.cookies['django_language'] = 'ar'
        response = self.client.get('/learn/fetch-user-cards/')
        self.assertContains(response, 'اجلب المستخدمين')

    def test_run_records_browser_results(self):
        from .web_exercises import get_web_exercise
        exercise = get_web_exercise('flexbox-navbar')
        ids = [t['id'] for t in exercise.tests_meta]
        files = {'index.html': '<p>hi</p>', 'style.css': 'nav{}', 'evil.py': 'x'}
        post = lambda results: self.client.post('/learn/flexbox-navbar/run/', json.dumps(
            {'files': files, 'results': results}), content_type='application/json').json()
        data = post([{'id': ids[0], 'outcome': 'passed'}, {'id': 'made-up', 'outcome': 'passed'}])
        self.assertEqual((data['passed'], data['total'], data['all_passed']), (1, len(ids), False))
        progress = ExerciseProgress.objects.get(user=self.user, slug='flexbox-navbar')
        self.assertEqual(json.loads(progress.code), {'index.html': '<p>hi</p>', 'style.css': 'nav{}'})
        data = post([{'id': i, 'outcome': 'passed'} for i in ids])
        self.assertTrue(data['all_passed'])
        self.assertTrue(data['xp']['gained'])
        self.assertTrue(ExerciseProgress.objects.get(user=self.user, slug='flexbox-navbar').passed)
        # Saved files come back in the editor.
        self.assertContains(self.client.get('/learn/flexbox-navbar/'), 'nav{}')
        solution = self.client.post('/learn/flexbox-navbar/solution/').json()
        self.assertIn('display: flex', solution['files']['style.css'])


PYTHON_EXERCISE = {
    'language': 'python', 'title': 'Add two numbers', 'instructions': 'Write `add(a, b)` that returns the sum.',
    'hints': ['Use `+`.'],
    'starter': 'def add(a, b):\n    # TODO: return the sum\n    return None\n',
    'solution': 'def add(a, b):\n    return a + b\n',
    'tests': ('import unittest\nfrom exercise import add\n\n\nclass AddTests(unittest.TestCase):\n'
              '    def test_01_small(self):\n        """Adds small numbers"""\n        self.assertEqual(add(2, 3), 5)\n\n'
              '    def test_02_negative(self):\n        """Adds negative numbers"""\n        self.assertEqual(add(-2, -3), -5)\n'),
}
WEB_EXERCISE = {
    'language': 'tailwind', 'title': 'Make the heading bold', 'instructions': 'Add `font-bold` to the heading.',
    'hints': ['Tailwind has a class for font weight.'], 'files': ['index.html'],
    'starter': {'index.html': '<h1 class="text-2xl">Hello</h1>'},
    'solution': {'index.html': '<h1 class="text-2xl font-bold">Hello</h1>'},
    'tests': [{'id': 'bold', 'description': 'The heading is bold'}],
    'tests_js': "test('bold', () => { expect(css($('h1'), 'font-weight')).toBe('700'); });",
}


class GeneratedExerciseTests(SignedInTestCase):
    """Exercises Gemini writes into generated chapters are shown only once they are proven to work."""

    def make_path(self, *exercises, owner=None):
        from .generator import clean_path, save_path
        data = sample_generated_path()
        chapters = data['courses'][0]['chapters'] + data['courses'][1]['chapters']
        for chapter, exercise in zip(chapters, exercises):
            chapter['exercise'] = exercise
        cleaned, errors = clean_path(data)
        self.assertEqual(errors, [])
        return save_path(owner or self.user, cleaned, {'skill': 'Tailwind basics', 'language': 'en'})

    def chapters(self, path):
        from .models import Chapter
        return list(Chapter.objects.filter(course__path=path).order_by('course__order', 'order'))

    def test_clean_exercise_keeps_runnable_languages_only(self):
        from .generated_exercises import clean_exercise
        errors = []
        self.assertEqual(clean_exercise(PYTHON_EXERCISE, 'c1', errors)['status'], 'pending')
        self.assertIsNone(clean_exercise({**PYTHON_EXERCISE, 'language': 'php'}, 'c1', errors))
        self.assertIsNone(clean_exercise(None, 'c1', errors))
        self.assertEqual(errors, [])
        clean_exercise({**WEB_EXERCISE, 'tests_js': "test('other', () => {});"}, 'c1', errors)
        self.assertIn('c1 exercise tests_js must call test() once for every test id.', errors)

    def test_python_exercises_are_checked_when_the_path_is_saved(self):
        from .generated_exercises import check_new_path
        broken = {**PYTHON_EXERCISE, 'starter': PYTHON_EXERCISE['solution']}  # the starter already passes
        path = self.make_path(PYTHON_EXERCISE, broken, WEB_EXERCISE)
        check_new_path(path)
        first, second, third = self.chapters(path)
        self.assertEqual(first.content['exercise']['status'], 'ok')
        self.assertEqual(first.exercises, [first.slug + '-ex'])
        self.assertEqual(second.content['exercise']['status'], 'broken')
        self.assertEqual(second.exercises, [])
        self.assertEqual(third.content['exercise']['status'], 'pending')  # waits for the browser

        page = self.client.get(f'/learn/paths/{path.slug}/chapters/{first.slug}/')
        self.assertContains(page, 'Start the exercise')
        self.assertNotContains(self.client.get(f'/learn/paths/{path.slug}/chapters/{second.slug}/'), 'Start the exercise')
        exercise_page = self.client.get(f'/learn/{first.slug}-ex/')
        self.assertContains(exercise_page, 'Add two numbers')
        result = self.client.post(f'/learn/{first.slug}-ex/run/', {'code': PYTHON_EXERCISE['solution']},
                                  content_type='application/json').json()
        self.assertTrue(result['all_passed'])
        # The chapter is finished by its quiz and its exercise together.
        from .catalog import skill_view, exercise_states, chapter_marks
        from .models import ChapterProgress
        ChapterProgress.objects.create(user=self.user, chapter=first, done=True)
        view = skill_view(path, exercise_states(self.user), set(), marks=chapter_marks(self.user))
        self.assertEqual(view.chapters[0].status, 'done')
        self.assertEqual(view.exercise_count, 1)

    def test_browser_exercises_are_checked_by_the_owners_browser(self):
        path = self.make_path(WEB_EXERCISE, {**WEB_EXERCISE, 'title': 'Already solved'})
        url = f'/learn/paths/{path.slug}/check-exercises/'
        self.assertContains(self.client.get(f'/learn/paths/{path.slug}/'), 'data-check-exercises')
        pending = self.client.get(url).json()['exercises']
        self.assertEqual([e['libs'] for e in pending], [['tailwind'], ['tailwind']])
        passed, failed = [{'id': 'bold', 'outcome': 'passed'}], [{'id': 'bold', 'outcome': 'failed'}]
        first, second = self.chapters(path)[:2]
        self.assertEqual(self.client.post(url, {'chapter': first.slug, 'solution': passed, 'starter': failed},
                                          content_type='application/json').json()['status'], 'ok')
        self.assertEqual(self.client.post(url, {'chapter': second.slug, 'solution': passed, 'starter': passed},
                                          content_type='application/json').json()['status'], 'broken')
        self.assertEqual(self.client.get(url).json()['exercises'], [])
        self.assertEqual(self.client.post(url, {'chapter': first.slug}, content_type='application/json').status_code, 400)
        self.assertNotContains(self.client.get(f'/learn/paths/{path.slug}/'), 'data-check-exercises')
        page = self.client.get(f'/learn/{first.slug}-ex/')
        self.assertContains(page, 'web-libs')
        self.assertContains(page, '["tailwind"]')

    def test_only_the_owner_sees_a_generated_exercise(self):
        from .generated_exercises import check_new_path
        path = self.make_path(PYTHON_EXERCISE)
        check_new_path(path)
        slug = self.chapters(path)[0].slug + '-ex'
        self.client.force_login(User.objects.create_user('other', password='pw'))
        self.assertEqual(self.client.get(f'/learn/{slug}/').status_code, 404)
        self.assertEqual(self.client.post(f'/learn/{slug}/run/', {}, content_type='application/json').status_code, 404)
        self.assertEqual(self.client.get(f'/learn/paths/{path.slug}/check-exercises/').status_code, 404)


CHECK_AI = {
    **PYTHON_EXERCISE, 'title': 'Check the AI: averages',
    'instructions': 'An assistant was asked for `average(numbers)`. One thing is wrong.',
    'flaw_kind': 'edge_case', 'explanation': 'An empty list divides by zero; AI often forgets empty input.',
    'starter': 'def average(numbers):\n    return sum(numbers) / len(numbers)\n',
    'solution': 'def average(numbers):\n    return sum(numbers) / len(numbers) if numbers else 0\n',
    'tests': ('import unittest\nfrom exercise import average\n\n\nclass AverageTests(unittest.TestCase):\n'
              '    def test_01_numbers(self):\n        """Averages numbers"""\n        self.assertEqual(average([2, 4]), 3)\n\n'
              '    def test_02_empty(self):\n        """An empty list gives 0"""\n        self.assertEqual(average([]), 0)\n'),
}


class LearningWithAITests(SignedInTestCase):
    """Check the AI tasks, explain-your-fix and spec-first notes, and the tutor's stages."""

    def make_path(self, check=CHECK_AI, spec=True):
        from .generator import clean_path, save_path
        data = sample_generated_path()
        first = data['courses'][0]['chapters'][0]
        first['exercise'], first['check_ai'] = PYTHON_EXERCISE, check
        if spec:
            data['courses'][0]['chapters'][1]['spec_task'] = {
                'feature': 'A card that shows a user profile.', 'questions': ['What goes in?', 'What could go wrong?']}
        cleaned, errors = clean_path(data)
        self.assertEqual(errors, [])
        return save_path(self.user, cleaned, {'skill': 'Tailwind basics', 'language': 'en'})

    def chapters(self, path):
        from .models import Chapter
        return list(Chapter.objects.filter(course__path=path).order_by('course__order', 'order'))

    def test_check_ai_needs_a_known_flaw_kind_and_explanation(self):
        from .generated_exercises import clean_exercise
        errors = []
        clean_exercise({**CHECK_AI, 'flaw_kind': 'typo', 'explanation': ''}, 'c1', errors, 'check_ai')
        self.assertIn('c1 check_ai flaw_kind must be one of bug, edge_case, security, design.', errors)
        self.assertIn('c1 check_ai needs an explanation.', errors)

    def test_check_ai_is_proven_then_shown_with_its_explanation_after_the_fix(self):
        from .generated_exercises import check_new_path
        path = self.make_path()
        check_new_path(path)
        first = self.chapters(path)[0]
        self.assertEqual(first.content['check_ai']['status'], 'ok')
        self.assertEqual(first.exercises, [first.slug + '-ex', first.slug + '-check'])
        url = f'/learn/paths/{path.slug}/chapters/{first.slug}/'
        page = self.client.get(url)
        self.assertContains(page, 'Check the code')
        self.assertNotContains(page, 'divides by zero')  # not before they fix it
        self.assertContains(self.client.get(f'/learn/{first.slug}-check/'), 'this code came from an AI assistant')
        result = self.client.post(f'/learn/{first.slug}-check/run/', {'code': CHECK_AI['solution']},
                                  content_type='application/json').json()
        self.assertTrue(result['all_passed'])
        page = self.client.get(url)
        self.assertContains(page, 'divides by zero')
        self.assertContains(page, 'Missed edge case')
        self.client.post(url, {'note': 'explain', 'text': 'Empty lists have no length to divide by.'})
        from .models import ChapterProgress
        self.assertEqual(ChapterProgress.objects.get(chapter=first).notes['explain'],
                         'Empty lists have no length to divide by.')
        self.assertContains(self.client.get(url), 'Empty lists have no length')

    def test_a_check_whose_flaw_the_tests_miss_is_hidden(self):
        from .generated_exercises import check_new_path
        path = self.make_path(check={**CHECK_AI, 'starter': CHECK_AI['solution']})
        check_new_path(path)
        first = self.chapters(path)[0]
        self.assertEqual(first.content['check_ai']['status'], 'broken')
        self.assertNotContains(self.client.get(f'/learn/paths/{path.slug}/chapters/{first.slug}/'), 'Check the code')
        self.assertEqual(self.client.get(f'/learn/{first.slug}-check/').status_code, 404)

    def test_spec_first_is_saved_and_given_to_the_tutor(self):
        from . import tutor
        path = self.make_path()
        second = self.chapters(path)[1]
        url = f'/learn/paths/{path.slug}/chapters/{second.slug}/'
        self.assertContains(self.client.get(url), 'What could go wrong?')
        self.client.post(url, {'note': 'spec', 'text': 'Name and photo in, a card out.'})
        system = tutor.build_system(None, second, learner=self.user)[1]['text']
        self.assertIn('Name and photo in, a card out.', system)
        self.assertIn('<stage name="build">', system)

    def test_tutor_stages_follow_the_path(self):
        from . import tutor
        from .exercises import get_exercise, load_exercises
        from .generated_exercises import check_new_path
        path = self.make_path()
        check_new_path(path)
        first, _, third = self.chapters(path)
        self.assertEqual(tutor.stage_for(chapter=first), tutor.EXPLAIN)    # first course of a beginner path
        self.assertEqual(tutor.stage_for(chapter=third), tutor.DRAFT)
        self.assertEqual(tutor.stage_for(get_exercise(first.slug + '-check')), tutor.REVIEW)
        self.assertEqual(tutor.stage_for(get_exercise(first.slug + '-ex')), tutor.EXPLAIN)
        week1, later = load_exercises()[0], next(e for e in load_exercises() if e.week == 3)
        self.assertEqual(tutor.stage_for(week1), tutor.EXPLAIN)
        self.assertEqual(tutor.stage_for(later), tutor.DRAFT)
        self.assertEqual(tutor.stage_for(flashcards=True), tutor.EXPLAIN)
        self.assertIn('<stage name="review">', tutor.build_system(get_exercise(first.slug + '-check'))[1]['text'])

    def test_generator_prompt_asks_for_the_routine(self):
        from .generator import GENERATE_PROMPT
        for phrase in ('"check_ai"', 'Spec first', 'an AI assistant gave', 'Each chapter has 2 slides'):
            self.assertIn(phrase, GENERATE_PROMPT)


class CatalogFilterTests(SignedInTestCase):
    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()

    def test_cards_carry_what_the_filters_match(self):
        page = self.client.get('/learn/paths/')
        self.assertContains(page, 'class="card filters"')
        self.assertContains(page, '<option value="frontend-developer">')
        self.assertContains(page, 'data-langs="html css"')
        self.assertContains(page, 'data-jobs="')
        self.assertContains(page, 'data-progress="new"')
        mine = self.client.get('/learn/paths/?tab=mine')
        self.assertNotContains(mine, 'class="card filters"')  # nothing generated yet


class LabTests(SignedInTestCase):
    """Day 8c: the Lab keeps a learner's own projects, runs Python ones and coaches with the tutor."""

    def start(self, kind='web', **extra):
        response = self.client.post(reverse('learn:lab'), {'kind': kind, 'title': 'Recipe cards', **extra})
        return LabProject.objects.get(id=int(response['Location'].rstrip('/').split('/')[-1]))

    def test_start_project_with_starter_files(self):
        lab_project = self.start('react', idea='Cards for my recipes')
        self.assertEqual(lab_project.user, self.user)
        self.assertEqual(set(lab_project.files), {'index.html', 'style.css', 'script.js'})
        self.assertIn('ReactDOM.createRoot', lab_project.files['script.js'])
        page = self.client.get(reverse('learn:lab_project', args=[lab_project.id]))
        self.assertContains(page, 'Recipe cards')
        self.assertContains(page, 'data-mode="javascript"')
        self.assertContains(page, 'class="key-bar"')
        self.assertContains(self.client.get(reverse('learn:lab')), 'Recipe cards')

    def test_unknown_kind_is_refused(self):
        response = self.client.post(reverse('learn:lab'), {'kind': 'cobol'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(LabProject.objects.exists())

    def test_save_keeps_only_the_kinds_files(self):
        lab_project = self.start()
        response = self.client.post(reverse('learn:lab_save', args=[lab_project.id]), {
            'files': {'index.html': '<h1>Hi</h1>', 'evil.py': 'x'}, 'title': '  New   name ',
        }, content_type='application/json')
        self.assertEqual(response.json()['title'], 'New name')
        lab_project.refresh_from_db()
        self.assertEqual(lab_project.files, {'index.html': '<h1>Hi</h1>', 'style.css': '', 'script.js': ''})

    def test_other_learners_cannot_open_or_save(self):
        lab_project = self.start()
        other = User.objects.create_user('other', password='pw')
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse('learn:lab_project', args=[lab_project.id])).status_code, 404)
        response = self.client.post(reverse('learn:lab_save', args=[lab_project.id]), {'files': {}},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 404)
        response = self.client.post(reverse('learn:tutor_ask', args=[f'lab-{lab_project.id}']), {'question': 'hi'},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 404)

    def test_python_project_runs_on_the_server(self):
        lab_project = self.start('python')
        data = self.client.post(reverse('learn:lab_run', args=[lab_project.id]), {'code': 'print(6 * 7)'},
                                content_type='application/json').json()
        self.assertEqual(data['output'].strip(), '42')
        web = self.start('web')
        response = self.client.post(reverse('learn:lab_run', args=[web.id]), {'code': 'print(1)'},
                                    content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_typescript_php_and_cpp_run_on_the_device(self):
        from learn import lab
        for kind, main, mode, mode_file in [('typescript', 'main.ts', 'text/typescript', 'javascript'),
                                            ('php', 'index.php', 'application/x-httpd-php', 'php'),
                                            ('cpp', 'main.cpp', 'text/x-c++src', 'clike')]:
            lab_project = self.start(kind)
            self.assertEqual(list(lab_project.files), [main])
            page = self.client.get(reverse('learn:lab_project', args=[lab_project.id]))
            self.assertContains(page, f'data-mode="{mode}"')
            self.assertContains(page, f'/mode/{mode_file}/{mode_file}.min.js')
            self.assertContains(page, 'learn/js/device-runner.js')
            self.assertContains(page, 'id="stdin-box"')
            self.assertContains(page, lab.KINDS[kind]['reads'])
            self.assertIn("on the learner's device", lab.tutor_context(lab_project))
            # there is no server copy of these languages
            response = self.client.post(reverse('learn:lab_run', args=[lab_project.id]), {'code': 'x'},
                                        content_type='application/json')
            self.assertEqual(response.status_code, 400)
        page = self.client.get(reverse('learn:lab_project', args=[lab_project.id]))
        self.assertContains(page, 'data-cpp-toolchain="https://cdn.jsdelivr.net/npm/@yowasp/clang@')
        self.assertContains(self.client.get(reverse('learn:lab')), 'value="cpp"')

    def test_delete_removes_project_and_chat(self):
        lab_project = self.start()
        TutorMessage.objects.create(user=self.user, topic=f'lab-{lab_project.id}', role='user', content='q', display='q')
        self.client.post(reverse('learn:lab_delete', args=[lab_project.id]))
        self.assertFalse(LabProject.objects.exists())
        self.assertFalse(TutorMessage.objects.filter(topic=f'lab-{lab_project.id}').exists())

    def test_tutor_coaches_the_project(self):
        from learn import lab
        lab_project = self.start('python', idea='A quiz game')
        system = tutor.build_system(None, lab_project=lab_project)
        self.assertIn('project coach', system[1]['text'])
        self.assertIn('A quiz game', system[1]['text'])
        turn = lab.build_turn('Why?', {'main.py': 'print(1)'}, 'NameError')
        self.assertIn('--- main.py ---', turn)
        self.assertIn('NameError', turn)
        self.assertTrue(turn.endswith('Why?'))

    def test_exercise_editors_offer_download(self):
        page = self.client.get(reverse('learn:exercise', args=['flexbox-navbar']))
        self.assertContains(page, 'id="download"')
        self.assertContains(page, 'editor-tools.js')


class ChapterMediaTests(SignedInTestCase):
    """Day 9: NotebookLM video and audio links, added in admin, show on chapters and exercises."""

    def test_links_become_players(self):
        from . import media
        self.assertEqual(media.player('https://youtu.be/dQw4w9WgXcQ')['src'], 'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ')
        self.assertEqual(media.player('https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=3')['kind'], 'frame')
        self.assertEqual(media.player('https://drive.google.com/file/d/abc_123/view?usp=sharing')['src'],
                         'https://drive.google.com/file/d/abc_123/preview')
        self.assertEqual(media.player('https://example.com/a.mp3', audio=True)['kind'], 'audio')
        self.assertEqual(media.player('https://notebooklm.google.com/notebook/x')['kind'], 'link')
        self.assertEqual(media.player('https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ')['kind'], 'link')
        self.assertIsNone(media.player(''))

    def test_media_shows_on_the_path_and_the_exercise(self):
        from .catalog import current_job_path
        from .models import Chapter, ChapterMedia
        current_job_path(self.user)  # loads the catalog
        chapter = Chapter.objects.exclude(exercises=[]).select_related('course__path').first()
        ChapterMedia.objects.create(chapter_slug=chapter.slug, video_url='https://youtu.be/dQw4w9WgXcQ')
        self.assertContains(self.client.get(reverse('learn:path', args=[chapter.course.path.slug])), 'class="media-chip"')
        exercise_url = reverse('learn:exercise', args=[chapter.exercises[0]])
        self.assertContains(self.client.get(exercise_url), 'dQw4w9WgXcQ')  # the step player embeds it
        self.assertContains(self.client.get(exercise_url + '?view=full'), 'https://youtu.be/dQw4w9WgXcQ')

    def test_media_survives_reloading_the_catalog(self):
        from .catalog import current_job_path, load_catalog
        from .models import Chapter, ChapterMedia
        current_job_path(self.user)
        slug = Chapter.objects.first().slug
        ChapterMedia.objects.create(chapter_slug=slug, audio_url='https://example.com/a.mp3')
        load_catalog()
        self.assertTrue(ChapterMedia.objects.filter(chapter_slug=slug).exists())

    def test_generated_chapter_embeds_the_video(self):
        from .models import Chapter, ChapterMedia, Course, Path as CatalogPath
        path = CatalogPath.objects.create(slug='my-path', kind=CatalogPath.SKILL, title='Mine', owner=self.user, ai_generated=True)
        course = Course.objects.create(path=path, order=0, title='C')
        Chapter.objects.create(course=course, order=0, slug='my-chapter', title='Ch', content={'lesson': 'Hi', 'quiz': []})
        ChapterMedia.objects.create(chapter_slug='my-chapter', video_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ',
                                    note='Five minutes')
        page = self.client.get(reverse('learn:chapter', args=['my-path', 'my-chapter']))
        self.assertContains(page, 'youtube-nocookie.com/embed/dQw4w9WgXcQ')
        self.assertContains(page, 'Five minutes')


class PortfolioTests(SignedInTestCase):
    """Day 9: a public portfolio page that only shows what the learner chose."""

    def setUp(self):
        super().setUp()
        self.lab = LabProject.objects.create(user=self.user, title='Recipe cards', kind='web',
                                             files={'index.html': '<h1>Recipes</h1>', 'style.css': '', 'script.js': ''})
        self.hidden_lab = LabProject.objects.create(user=self.user, title='Secret draft', kind='python',
                                                    files={'main.py': 'print(1)'})

    def save(self, **extra):
        data = {'handle': 'learner', 'name': 'Lina', 'headline': 'Junior back-end developer', 'about': '',
                'github': '@lina-dev', 'website': '', 'show_stats': 'on', 'labs': [self.lab.id], **extra}
        return self.client.post(reverse('learn:portfolio'), data)

    def test_settings_page_makes_a_private_portfolio(self):
        page = self.client.get(reverse('learn:portfolio'))
        self.assertContains(page, '/p/learner/')
        self.assertContains(page, 'Private')
        self.assertFalse(self.user.portfolio.public)

    def test_private_page_is_hidden_from_others(self):
        self.save()
        self.client.logout()
        with override_settings(LEARN_REQUIRE_LOGIN=True):
            self.assertEqual(self.client.get('/p/learner/').status_code, 404)

    def test_public_page_opens_without_logging_in(self):
        self.save(public='on')
        self.assertEqual(self.user.portfolio.github, 'lina-dev')
        self.client.logout()
        with override_settings(LEARN_REQUIRE_LOGIN=True):
            page = self.client.get('/p/learner/')
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Lina')
        self.assertContains(page, 'Junior back-end developer')
        self.assertContains(page, 'Recipe cards')
        self.assertNotContains(page, 'Secret draft')
        self.assertContains(page, 'github.com/lina-dev')

    def test_owner_sees_private_page_with_a_note(self):
        self.save()
        page = self.client.get('/p/learner/')
        self.assertContains(page, 'Only you can see this page')

    def test_cannot_show_someone_elses_projects(self):
        other = User.objects.create_user('other', password='pw')
        theirs = LabProject.objects.create(user=other, title='Not mine', kind='web', files={})
        self.save(public='on', labs=[self.lab.id, theirs.id])
        self.assertEqual(self.user.portfolio.lab_ids, [self.lab.id])

    def test_handle_must_be_free_and_valid(self):
        other = User.objects.create_user('other', password='pw')
        from .models import Portfolio
        Portfolio.objects.create(user=other, handle='taken-name')
        self.assertContains(self.save(handle='taken-name'), 'Someone already has that page address')
        self.assertContains(self.save(handle='!'), 'needs 3 to 40 letters')
        self.assertRedirects(self.save(handle='Lina Dev'), f'{reverse("learn:portfolio")}?saved=1')
        self.assertEqual(Portfolio.objects.get(user=self.user).handle, 'lina-dev')

    def test_finished_path_and_project_show(self):
        from .models import Chapter, ChapterProgress, Course, Path as CatalogPath, Project
        path = CatalogPath.objects.create(slug='css-basics', kind=CatalogPath.SKILL, title='CSS basics', owner=self.user)
        course = Course.objects.create(path=path, order=0, title='C')
        chapter = Chapter.objects.create(course=course, order=0, slug='css-1', title='Ch', content={'lesson': 'x', 'quiz': []})
        ChapterProgress.objects.create(user=self.user, chapter=chapter, done=True)
        project = Project.objects.create(user=self.user, title='Book club API', source='describe', srs={
            'summary': 'An API for book clubs.', 'milestones': [
                {'title': 'Set up', 'goal': '', 'tasks': [{'id': 'm1-t1', 'text': 'Start'}], 'chapters': []},
                {'title': 'Models', 'goal': '', 'tasks': [{'id': 'm2-t1', 'text': 'Book'}], 'chapters': []}]},
            done=['m1-t1'], repo_url='https://github.com/lina/book-club')
        self.save(public='on', projects=[project.id])
        page = self.client.get('/p/learner/')
        self.assertContains(page, 'CSS basics')
        self.assertContains(page, 'Book club API')
        self.assertContains(page, '50% built')
        self.assertContains(page, 'https://github.com/lina/book-club')

    def test_project_repo_link(self):
        from .models import Project
        project = Project.objects.create(user=self.user, title='P', source='describe', srs={})
        self.client.post(reverse('learn:project_repo', args=[project.id]), {'repo_url': 'javascript:alert(1)'})
        project.refresh_from_db()
        self.assertEqual(project.repo_url, '')
        self.client.post(reverse('learn:project_repo', args=[project.id]), {'repo_url': 'https://github.com/a/b'})
        project.refresh_from_db()
        self.assertEqual(project.repo_url, 'https://github.com/a/b')


GITHUB_ENV = {'GITHUB_CLIENT_ID': 'cid', 'GITHUB_CLIENT_SECRET': 'secret'}


class FakeGitHub:
    """Stands in for github.api: answers by method and path, and records every call."""

    def __init__(self, existing=False, empty=False):
        self.calls = []
        self.existing, self.empty = existing, empty

    def __call__(self, token, method, path, data=None):
        from .github import GitHubError
        self.calls.append((method, path, data))
        repo = {'html_url': 'https://github.com/lina/recipe-cards', 'default_branch': 'main'}
        if method == 'GET' and path == '/repos/lina/recipe-cards':
            if not self.existing:
                raise GitHubError('Not Found', status=404)
            return repo
        if method == 'POST' and path == '/user/repos':
            return repo
        if method == 'GET' and '/git/ref/heads/' in path:
            if self.empty:
                self.empty = False
                raise GitHubError('Git Repository is empty.', status=409)
            return {'object': {'sha': 'c1'}}
        if method == 'GET' and '/git/commits/' in path:
            return {'sha': 'c1', 'tree': {'sha': 't1'}}
        if path.endswith('/git/trees'):
            return {'sha': 't2'}
        if path.endswith('/git/commits'):
            return {'sha': 'c2'}
        return {}


class GitHubTests(SignedInTestCase):
    """Day 9: connect GitHub once, then push a Lab project to a repo of the learner's own."""

    def setUp(self):
        super().setUp()
        self.lab = LabProject.objects.create(user=self.user, title='Recipe cards', kind='web', idea='Cards for recipes',
                                             files={'index.html': '<h1>Hi</h1>', 'style.css': 'h1{}', 'script.js': ''})

    def connect(self):
        from .models import GitHubAccount
        return GitHubAccount.objects.create(user=self.user, login='lina', token='tok')

    def push(self, **data):
        return self.client.post(reverse('learn:lab_github', args=[self.lab.id]),
                                json.dumps({'repo': 'recipe-cards', **data}), content_type='application/json')

    def test_connect_without_setup_explains(self):
        with mock.patch.dict('os.environ', {'GITHUB_CLIENT_ID': '', 'GITHUB_CLIENT_SECRET': ''}):
            response = self.client.get(reverse('learn:github_connect'))
        self.assertRedirects(response, reverse('learn:portfolio'))
        self.assertContains(self.client.get(reverse('learn:portfolio')), 'not set up on this server yet')

    def test_connect_sends_to_github_with_a_state(self):
        with mock.patch.dict('os.environ', GITHUB_ENV):
            response = self.client.get(reverse('learn:github_connect') + '?next=/learn/lab/1/')
        self.assertTrue(response['Location'].startswith('https://github.com/login/oauth/authorize?'))
        self.assertIn('scope=public_repo', response['Location'])
        self.assertEqual(self.client.session['github_oauth']['next'], '/learn/lab/1/')

    def test_connect_refuses_outside_next(self):
        with mock.patch.dict('os.environ', GITHUB_ENV):
            self.client.get(reverse('learn:github_connect') + '?next=https://evil.example/')
        self.assertEqual(self.client.session['github_oauth']['next'], reverse('learn:portfolio'))

    def test_callback_checks_the_state(self):
        from .models import GitHubAccount
        with mock.patch.dict('os.environ', GITHUB_ENV):
            self.client.get(reverse('learn:github_connect'))
            response = self.client.get(reverse('learn:github_callback') + '?code=x&state=wrong')
        self.assertRedirects(response, reverse('learn:portfolio'))
        self.assertFalse(GitHubAccount.objects.exists())

    def test_callback_connects_and_fills_the_portfolio(self):
        with mock.patch.dict('os.environ', GITHUB_ENV):
            self.client.get(reverse('learn:github_connect'))
            state = self.client.session['github_oauth']['state']
            with mock.patch('learn.github.exchange_code', return_value='tok'), \
                    mock.patch('learn.github.api', return_value={'login': 'lina'}):
                self.client.get(reverse('learn:github_callback') + f'?code=x&state={state}')
        self.assertEqual(self.user.github_account.login, 'lina')
        self.assertEqual(self.user.portfolio.github, 'lina')
        self.assertContains(self.client.get(reverse('learn:portfolio')), 'Connected as')

    def test_push_needs_a_connection(self):
        response = self.push()
        self.assertEqual(response.status_code, 400)
        self.assertTrue(response.json()['reconnect'])

    def test_push_creates_the_repo_with_one_commit(self):
        self.connect()
        fake = FakeGitHub()
        with mock.patch('learn.github.api', fake):
            response = self.push()
        self.assertEqual(response.json(), {'url': 'https://github.com/lina/recipe-cards', 'created': True})
        create = next(c for c in fake.calls if c[1] == '/user/repos')
        self.assertFalse(create[2]['private'])
        tree = next(c for c in fake.calls if c[1].endswith('/git/trees'))[2]
        self.assertEqual(tree['base_tree'], 't1')
        self.assertEqual({e['path'] for e in tree['tree']}, {'README.md', 'index.html', 'style.css', 'script.js'})
        self.assertIn('Cards for recipes', next(e for e in tree['tree'] if e['path'] == 'README.md')['content'])
        self.assertIn(('PATCH', '/repos/lina/recipe-cards/git/refs/heads/main', {'sha': 'c2'}), fake.calls)
        self.lab.refresh_from_db()
        self.assertEqual(self.lab.github_repo, 'https://github.com/lina/recipe-cards')

    def test_existing_repo_asks_first_then_keeps_other_files(self):
        self.connect()
        fake = FakeGitHub(existing=True)
        with mock.patch('learn.github.api', fake):
            response = self.push()
            self.assertEqual(response.status_code, 409)
            self.assertTrue(response.json()['exists'])
            self.assertFalse(any(c[1].endswith('/git/trees') for c in fake.calls))
            response = self.push(add_to_existing=True)
        self.assertEqual(response.json()['created'], False)
        tree = next(c for c in fake.calls if c[1].endswith('/git/trees'))[2]
        self.assertNotIn('README.md', {e['path'] for e in tree['tree']})  # their README stays

    def test_second_push_to_the_same_repo_needs_no_question(self):
        self.connect()
        self.lab.github_repo = 'https://github.com/lina/recipe-cards'
        self.lab.save()
        with mock.patch('learn.github.api', FakeGitHub(existing=True)):
            self.assertEqual(self.push().status_code, 200)

    def test_empty_repo_gets_a_readme_first(self):
        self.connect()
        fake = FakeGitHub(existing=True, empty=True)
        with mock.patch('learn.github.api', fake):
            self.push(add_to_existing=True)
        self.assertTrue(any(c[0] == 'PUT' and c[1].endswith('/contents/README.md') for c in fake.calls))

    def test_bad_repo_name(self):
        self.connect()
        self.assertEqual(self.push(repo='my repo/../x').status_code, 400)

    def test_expired_sign_in_disconnects(self):
        from .github import GitHubError
        from .models import GitHubAccount
        self.connect()
        with mock.patch('learn.github.api', side_effect=GitHubError('expired', reconnect=True, status=401)):
            response = self.push()
        self.assertTrue(response.json()['reconnect'])
        self.assertFalse(GitHubAccount.objects.exists())

    def test_server_without_internet_says_so(self):
        from urllib.error import URLError
        from . import github
        self.connect()
        with mock.patch('learn.github.urlopen', side_effect=URLError('blocked')):
            response = self.push()
        self.assertIn("can't reach GitHub", response.json()['error'])

    def test_suggested_repo_name(self):
        from . import github
        self.assertEqual(github.suggested_repo(self.lab), 'recipe-cards')
        self.lab.title = 'بطاقات الوصفات'
        self.assertEqual(github.suggested_repo(self.lab), f'describe-lab-{self.lab.id}')

    def test_lab_page_has_the_github_button(self):
        page = self.client.get(reverse('learn:lab_project', args=[self.lab.id]))
        self.assertContains(page, 'id="github-dialog"')


class CaseStudyTests(TestCase):
    """Day 10: the case study page, the demo learner and friendly error pages."""

    def setUp(self):
        call_command('load_catalog', stdout=io.StringIO())

    @override_settings(LEARN_REQUIRE_LOGIN=True)
    def test_case_study_opens_without_signing_in(self):
        page = self.client.get(reverse('case_study'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Describe Learn: a practice platform built in ten days')
        self.assertContains(page, reverse('login'))
        self.assertNotContains(page, '/p/demo/')  # no sample link until make_demo has run

    def test_case_study_in_arabic(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = 'ar'
        page = self.client.get(reverse('case_study'))
        self.assertContains(page, 'dir="rtl"')
        self.assertContains(page, 'Describe Learn: منصة تدريب بُنيت في عشرة أيام')

    def test_numbers_count_real_learners_only(self):
        learner = User.objects.create_user('lina', password='pw')
        User.objects.create_user('boss', password='pw', is_staff=True)
        demo.build('demo-pass')
        ExerciseProgress.objects.create(user=learner, slug='http-requests', passed=True)
        LearningEvent.objects.create(user=learner, kind=LearningEvent.PASSED, slug='http-requests')
        numbers = case_study.numbers()
        self.assertEqual(numbers['learners'], 1)
        self.assertEqual(numbers['active'], 1)
        self.assertEqual(numbers['passed'], 1)
        self.assertEqual(numbers['job_paths'], 3)
        self.assertEqual(numbers['labs'], 0)

    def test_make_demo_builds_a_public_learner_and_can_run_again(self):
        out = io.StringIO()
        call_command('make_demo', '--password', 'demo-pass', stdout=out)
        call_command('make_demo', '--password', 'demo-pass', stdout=out)
        self.assertIn('Username: demo', out.getvalue())
        user = User.objects.get(username=demo.USERNAME)
        self.assertEqual(ExerciseProgress.objects.filter(user=user, passed=True).count(), demo.PASSED)
        self.assertGreaterEqual(gamification.player_state(user)['best_streak'], demo.PASSED)
        self.assertEqual(LabProject.objects.filter(user=user).count(), 1)
        self.assertTrue(self.client.login(username='demo', password='demo-pass'))
        self.client.logout()
        folio = self.client.get(reverse('portfolio_public', args=['demo']))
        self.assertContains(folio, 'Study group tracker')
        self.assertContains(folio, 'Study timer')
        self.assertContains(self.client.get(reverse('case_study')), '/p/demo/')

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
    def test_missing_pages_get_the_friendly_404(self):
        page = self.client.get('/p/nobody-here/')
        self.assertEqual(page.status_code, 404)
        self.assertContains(page, 'Browse paths', status_code=404)


def generated_exercises_build(chapter_slug):
    from . import generated_exercises
    from .models import Chapter
    return generated_exercises.build(Chapter.objects.get(slug=chapter_slug))


class SqlPracticeTests(SignedInTestCase):
    """The SQL practice box: pages, chapter links and the XP for a checked answer."""

    def test_every_exercise_links_to_a_snowflake_chapter(self):
        from django.utils.text import slugify
        data = json.loads((Path(settings.BASE_DIR) / 'learn' / 'catalog.json').read_text())
        path = next(p for p in data['skill_paths'] if p['slug'] == 'snowflake-data-engineering')
        chapters = {slugify(ch['title']) for course in path['courses'] for ch in course['chapters']}
        for exercise in sql_practice.EXERCISES:
            self.assertIn(exercise['chapter_slug'], chapters, exercise['slug'])
            self.assertIn(exercise['dataset'], sql_practice.DATASETS)

    def test_solutions_run_on_sqlite(self):
        """The plain-SQLite parts run here; the Snowflake spellings are checked in the browser."""
        import sqlite3
        for key, dataset in sql_practice.DATASETS.items():
            db = sqlite3.connect(':memory:')
            db.executescript(dataset['setup'])
            self.assertTrue(db.execute('SELECT COUNT(*) FROM sqlite_master').fetchone()[0], key)

    def test_pages(self):
        response = self.client.get(reverse('learn:sql'))
        self.assertContains(response, 'sql-practice.js')
        self.assertContains(response, 'SELECT * FROM customers')
        response = self.client.get(reverse('learn:sql_exercise', args=['sql-first-select']))
        self.assertContains(response, 'Your first SELECT')
        self.assertEqual(self.client.get(reverse('learn:sql_exercise', args=['sql-nope'])).status_code, 404)

    def test_done_gives_xp_once(self):
        url = reverse('learn:sql_done', args=['sql-first-select'])
        first = self.client.post(url).json()
        self.assertIn('SQL: Your first SELECT', [g['label'] for g in first['xp']['gained']])
        second = self.client.post(url).json()
        self.assertNotIn('SQL: Your first SELECT', [g['label'] for g in second['xp']['gained']])
        self.assertEqual(sql_practice.done_slugs(self.user), {'sql-first-select'})
        self.assertEqual(LearningEvent.objects.filter(slug='sql-first-select').count(), 1)

    def test_snowflake_chapter_links_its_exercises(self):
        from .models import Chapter
        call_command('load_catalog', verbosity=0)
        chapter = Chapter.objects.get(slug='objects-tables-and-views', course__path__slug='snowflake-data-engineering')
        response = self.client.get(reverse('learn:chapter', args=['snowflake-data-engineering', chapter.slug]))
        self.assertContains(response, reverse('learn:sql_exercise', args=['sql-create-view']))


class SnowflakeRunTests(SignedInTestCase):
    """Running on the owner's real Snowflake account: owner only, counted, signed for the relay."""

    ENV = {'SNOWFLAKE_RELAY_URL': 'https://relay.example.workers.dev', 'SNOWFLAKE_RELAY_SECRET': 's' * 40,
           'SNOWFLAKE_USERS': '', 'SNOWFLAKE_DAILY_RUNS': '2'}

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict('os.environ', self.ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ticket(self, sql='SHOW WAREHOUSES;'):
        return self.client.post(reverse('learn:snowflake_ticket'), json.dumps({'sql': sql}), content_type='application/json')

    def test_learners_never_see_it(self):
        self.assertNotContains(self.client.get(reverse('learn:sql')), 'sql-sf-run')
        self.assertEqual(self.ticket().status_code, 403)
        self.assertFalse(SnowflakeRun.objects.exists())

    def test_off_without_settings(self):
        self.user.is_superuser = True
        self.user.save()
        with mock.patch.dict('os.environ', {'SNOWFLAKE_RELAY_SECRET': 'short'}):
            self.assertNotContains(self.client.get(reverse('learn:sql')), 'sql-sf-run')
            self.assertEqual(self.ticket().status_code, 403)

    def test_owner_gets_signed_tickets_up_to_the_daily_limit(self):
        import base64
        import hashlib
        import hmac
        self.user.is_superuser = True
        self.user.save()
        page = self.client.get(reverse('learn:sql'))
        self.assertContains(page, 'sql-sf-run')
        self.assertContains(page, 'CREATE OR REPLACE TABLE customers')
        sql = 'SHOW WAREHOUSES;'
        data = self.ticket(sql).json()
        self.assertEqual(data['url'], 'https://relay.example.workers.dev/run')
        self.assertEqual(data['left'], 1)
        body, sig = data['ticket'].split('.')
        mac = hmac.new(b's' * 40, body.encode(), hashlib.sha256).digest()
        self.assertEqual(base64.urlsafe_b64encode(mac).rstrip(b'=').decode(), sig)
        payload = json.loads(base64.urlsafe_b64decode(body + '=='))
        self.assertEqual(payload['h'], hashlib.sha256(sql.encode()).hexdigest())
        self.assertEqual(self.ticket().status_code, 200)
        refused = self.ticket()
        self.assertEqual(refused.status_code, 403)
        self.assertIn("today's 2", refused.json()['error'])
        self.assertEqual(SnowflakeRun.objects.filter(user=self.user).count(), 2)

    def test_listed_user_and_empty_script(self):
        with mock.patch.dict('os.environ', {'SNOWFLAKE_USERS': 'someone, Learner'}):
            self.assertEqual(self.ticket().status_code, 200)
            self.assertEqual(self.ticket('  ').status_code, 403)


class OfflineAppTests(SignedInTestCase):
    """Installing the site as an app and studying offline (learn/pwa.py, sw.js, offline.js)."""

    @override_settings(LEARN_REQUIRE_LOGIN=True)
    def test_app_files_are_open_without_signing_in(self):
        self.client.logout()
        for url in ['/sw.js', '/manifest.webmanifest', '/offline/', '/.well-known/assetlinks.json']:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_service_worker_has_its_values_filled_in(self):
        response = self.client.get('/sw.js')
        code = response.content.decode()
        self.assertEqual(response['Service-Worker-Allowed'], '/')
        self.assertIn('no-cache', response['Cache-Control'])
        self.assertNotIn('__PRECACHE__', code)
        self.assertNotIn('__VERSION__', code)
        self.assertIn('/static/learn/css/app.css', code)
        self.assertIn(f"const DECK_URL = '{reverse('learn:flashcards_offline')}'", code)

    def test_manifest_lists_installable_icons(self):
        data = json.loads(self.client.get('/manifest.webmanifest').content)
        self.assertEqual(data['display'], 'standalone')
        self.assertEqual({i['sizes'] for i in data['icons']}, {'192x192', '512x512'})
        self.assertIn('maskable', [i['purpose'] for i in data['icons']])
        from django.contrib.staticfiles import finders
        for icon in data['icons']:
            self.assertTrue(finders.find(icon['src'].removeprefix(settings.STATIC_URL).lstrip('/')), icon['src'])

    def test_pages_link_the_manifest_and_offline_script(self):
        page = self.client.get(reverse('home'))
        self.assertContains(page, 'rel="manifest"')
        self.assertContains(page, 'learn/js/offline.js')
        self.assertContains(page, 'id="offline-strings"')

    def test_assetlinks_names_the_android_app(self):
        with override_settings(ANDROID_CERT_SHA256=''):
            self.assertEqual(json.loads(self.client.get('/.well-known/assetlinks.json').content), [])
        with override_settings(ANDROID_CERT_SHA256='aa:bb, CC:DD'):
            data = json.loads(self.client.get('/.well-known/assetlinks.json').content)
        self.assertEqual(data[0]['target']['package_name'], 'app.describe.learn')
        self.assertEqual(data[0]['target']['sha256_cert_fingerprints'], ['AA:BB', 'CC:DD'])

    def test_offline_bundle_lists_a_paths_pages(self):
        from .models import Chapter, Course, Path as CatalogPath
        path = CatalogPath.objects.create(slug='my-path', kind=CatalogPath.SKILL, title='Mine', owner=self.user, ai_generated=True)
        course = Course.objects.create(path=path, order=0, title='C')
        Chapter.objects.create(course=course, order=0, slug='my-chapter', title='Ch', content={'lesson': 'Hi', 'quiz': []})
        data = self.client.get(reverse('learn:offline_bundle', args=['my-path'])).json()
        self.assertIn(reverse('learn:path', args=['my-path']), data['pages'])
        self.assertIn(reverse('learn:chapter', args=['my-path', 'my-chapter']), data['pages'])
        self.assertIn(reverse('learn:flashcards_offline'), data['pages'])
        self.assertTrue(any('mermaid' in a for a in data['assets']))
        page = self.client.get(reverse('learn:path', args=['my-path']))
        self.assertContains(page, 'data-offline-save="/learn/paths/my-path/offline/"')

    def test_offline_bundle_of_a_job_path_includes_its_skills(self):
        from .catalog import load_catalog
        from .models import Path as CatalogPath
        load_catalog()
        job = CatalogPath.objects.filter(kind=CatalogPath.JOB).first()
        data = self.client.get(reverse('learn:offline_bundle', args=[job.slug])).json()
        for step in job.steps.all():
            self.assertIn(reverse('learn:path', args=[step.skill.slug]), data['pages'])
        self.assertTrue(any(p.startswith('/learn/') and p.count('/') == 3 for p in data['pages']))  # exercise pages

    def test_other_learners_paths_are_not_bundled(self):
        from .models import Path as CatalogPath
        other = User.objects.create_user('other', password='pw')
        CatalogPath.objects.create(slug='theirs', kind=CatalogPath.SKILL, title='Theirs', owner=other, ai_generated=True)
        self.assertEqual(self.client.get(reverse('learn:offline_bundle', args=['theirs'])).status_code, 404)

    def test_offline_deck_lists_every_card_and_takes_ratings(self):
        from .models import CardReview, Chapter, Course, Flashcard, Path as CatalogPath
        path = CatalogPath.objects.create(slug='deck-path', kind=CatalogPath.SKILL, title='Deck', owner=self.user, ai_generated=True)
        course = Course.objects.create(path=path, order=0, title='C')
        chapter = Chapter.objects.create(course=course, order=0, slug='deck-chapter', title='Deck chapter',
                                         content={'lesson': 'Hi', 'quiz': []})
        card = Flashcard.objects.create(chapter=chapter, order=0, front='What is <b>?', back='Bold', code='print(1)')
        later = CardReview.objects.create(user=self.user, card=card, due_at=timezone.now() + timedelta(days=3))
        page = self.client.get(reverse('learn:flashcards_offline'))
        cards = page.context['cards']
        self.assertEqual([c['review'] for c in cards], [later.id])
        self.assertEqual(cards[0]['front'], 'What is &lt;b&gt;?')  # escaped by card_html, so the page can show it as HTML
        # A rating for a card that isn't due yet changes nothing (practising ahead).
        self.client.post(reverse('learn:flashcards_review'), {'review': later.id, 'rating': 'easy'})
        later.refresh_from_db()
        self.assertEqual(later.due_at.date(), (timezone.now() + timedelta(days=3)).date())


class DeviceTests(SignedInTestCase):
    """Phone or computer flags (learn/devices.py)."""

    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()

    def test_every_override_names_a_real_course_or_path(self):
        from . import devices
        from .models import Course, Path as LearnPath
        titles = set(Course.objects.values_list('title', flat=True))
        self.assertTrue(set(devices.COURSES) <= titles, set(devices.COURSES) - titles)
        slugs = set(LearnPath.objects.values_list('slug', flat=True))
        self.assertTrue(set(devices.PROJECTS) <= slugs, set(devices.PROJECTS) - slugs)

    def test_every_language_says_where_it_runs(self):
        from . import languages
        for lang in languages.LANGUAGES:
            self.assertIn(lang['device'], (languages.PHONE, languages.BEST, languages.COMPUTER), lang['key'])
            if lang['device'] != languages.PHONE:
                self.assertTrue(lang['setup'], lang['key'])  # say what to get

    def test_levels(self):
        from .devices import COMPUTER, PHONE, SOME, course_device, path_device
        from .models import Course, Path as LearnPath
        self.assertEqual(path_device(LearnPath.objects.get(slug='python-basics'))['level'], PHONE)
        self.assertEqual(path_device(LearnPath.objects.get(slug='mit-probability-statistics'))['level'], PHONE)
        self.assertEqual(path_device(LearnPath.objects.get(slug='git-github'))['level'], COMPUTER)
        self.assertEqual(path_device(LearnPath.objects.get(slug='backend-developer'))['level'], SOME)
        git = course_device(Course.objects.get(title='Version control with Git'))
        self.assertEqual((git['level'], git['sandbox']), (COMPUTER, 'no'))
        snow = course_device(Course.objects.get(title='Snowflake foundations'))
        self.assertEqual(snow['sandbox'], 'partly')  # its plain SQL runs in the SQL practice box
        deploy = course_device(Course.objects.get(title='Full-stack application deployment'))
        self.assertEqual(deploy['level'], COMPUTER)

    def test_typescript_php_and_cpp_work_on_a_phone(self):
        from . import devices, languages
        for text in ('TypeScript', 'PHP', 'C++'):
            info = devices._from_languages(languages.find_languages(text))
            self.assertEqual((info['level'], info['sandbox'], info['offline']), (languages.PHONE, 'yes', True), text)
        laravel = devices._from_languages(languages.find_languages('PHP and Laravel'))
        self.assertEqual((laravel['level'], laravel['sandbox']), (languages.COMPUTER, 'partly'))
        page = self.client.get(reverse('learn:languages')).content.decode()
        self.assertIn('Runs on your device in the Lab', page)

    def test_pages_show_the_flags(self):
        page = self.client.get(reverse('learn:path', args=['fullstack-integration'])).content.decode()
        self.assertIn('Some parts of this path need a computer.', page)
        self.assertIn('tag device computer', page)
        page = self.client.get(reverse('learn:path', args=['python-basics'])).content.decode()
        self.assertIn('You can do this whole path on a phone', page)
        catalog = self.client.get(reverse('learn:catalog')).content.decode()
        self.assertIn('data-device="phone"', catalog)
        self.assertIn('name="device"', catalog)
        self.assertIn('Needs a computer', self.client.get(reverse('learn:languages')).content.decode())


class OfflineFlagTests(SignedInTestCase):
    """Online or offline flags (learn/devices.py) and the SQL box in saved SQL paths."""

    def setUp(self):
        super().setUp()
        from .catalog import load_catalog
        load_catalog()

    def test_levels(self):
        from .devices import OFFLINE, SOME, course_device, path_device
        from .models import Course, Path as LearnPath
        self.assertEqual(path_device(LearnPath.objects.get(slug='html-css-foundations'))['offline'], OFFLINE)
        self.assertEqual(path_device(LearnPath.objects.get(slug='sql-basics'))['offline'], OFFLINE)
        self.assertEqual(path_device(LearnPath.objects.get(slug='frontend-developer'))['offline'], OFFLINE)
        self.assertEqual(path_device(LearnPath.objects.get(slug='backend-developer'))['offline'], SOME)
        self.assertFalse(course_device(Course.objects.get(title='Python data types and control flow'))['offline'])
        self.assertFalse(course_device(Course.objects.get(title='Full-stack application deployment'))['offline'])

    def test_saved_sql_path_includes_the_sql_box(self):
        data = self.client.get(reverse('learn:offline_bundle', args=['sql-basics'])).json()
        self.assertIn(reverse('learn:sql'), data['pages'])
        self.assertTrue(any('sql-wasm' in f for f in data['assets']))

    def test_pages_show_online_or_offline(self):
        page = self.client.get(reverse('learn:path', args=['python-basics'])).content.decode()
        self.assertIn('Practice needs internet', page)
        page = self.client.get(reverse('learn:path', args=['html-css-foundations'])).content.decode()
        self.assertIn('Works offline', page)
        self.assertIn('data-offline="offline"', self.client.get(reverse('learn:catalog')).content.decode())


class DownloadsPageTests(SignedInTestCase):
    """The Downloads page lists every language pack with its size, and the service worker keeps them."""

    def test_page_lists_packs_with_sizes(self):
        from . import runtimes
        page = self.client.get(reverse('learn:downloads'))
        self.assertEqual(page.status_code, 200)
        for pack in runtimes.packs():
            self.assertContains(page, f'data-pack="{pack["key"]}"')
        python = next(p for p in runtimes.packs() if p['key'] == 'python')
        self.assertGreater(python['mb'], 5)  # the self-hosted Pyodide files are there
        self.assertContains(page, 'learn/js/py-runner.js')
        self.assertContains(page, 'data-cpp-toolchain=')

    def test_every_pack_is_kept_by_the_service_worker(self):
        """Each pack's files match RUNTIME_PATH in sw.js, so the Downloads page finds them in 'describe-runtimes'."""
        import re as regex
        from urllib.parse import urlparse
        from . import runtimes
        sw = (Path(__file__).resolve().parent / 'static' / 'learn' / 'js' / 'sw.js').read_text()
        pattern = regex.search(r'const RUNTIME_PATH = /(.+)/;', sw).group(1).replace('\\/', '/')
        for pack in runtimes.packs():
            for prefix in pack['prefixes']:
                path = urlparse(prefix).path + ('x.whl' if prefix.endswith('/') else '')
                self.assertRegex(path, pattern, pack['key'])

    def test_links_to_the_page(self):
        self.assertContains(self.client.get(reverse('learn:lab')), reverse('learn:downloads'))


class LessonStepsTests(SignedInTestCase):
    """The step player (learn/steps.py): short steps, hints that cost XP, then the quiz."""

    def setUp(self):
        super().setUp()
        self.exercise = get_exercise('json-views')

    def test_every_steps_file_is_consistent(self):
        from . import steps as lesson_steps
        for exercise in load_exercises():
            if not exercise.steps:
                continue
            numbers = {lesson_steps.test_number(t['id']) for t in list_tests(exercise)}
            for step in exercise.steps['steps']:
                with self.subTest(exercise=exercise.slug, step=step['title']):
                    kind = step['type']
                    if kind == 'code':
                        self.assertTrue(step['tests'])
                        self.assertLessEqual(set(step['tests']), numbers)
                    elif kind == 'classify':
                        self.assertTrue(all(0 <= i['bucket'] < len(step['buckets']) for i in step['items']))
                    elif kind in ('mcq', 'bug'):
                        options = step['options'] if kind == 'mcq' else step['code']
                        self.assertLess(step['answer'], len(options))
                    elif kind == 'fill':
                        import re
                        gaps = re.findall(r'\[\[(.+?)\]\]', step['code'])
                        self.assertTrue(gaps)
                        self.assertLessEqual(set(gaps), set(step['choices']))
                    elif kind == 'order':
                        self.assertGreater(len(step['lines']), 2)
                    ar = step.get('ar', {})
                    for key in ('items', 'statements', 'whys', 'steps'):
                        if key in ar:
                            source = step['statements'] if key == 'whys' else step[key]
                            self.assertEqual(len(ar[key]), len(source))

    def test_code_steps_fail_on_the_starter_and_pass_on_the_solution(self):
        from . import steps as lesson_steps
        for exercise in load_exercises():
            if not exercise.steps:
                continue
            tests = list_tests(exercise)
            solved = {t['id']: t['outcome'] for t in run_tests(exercise, exercise.solution)['tests']}
            start = {t['id']: t['outcome'] for t in run_tests(exercise, exercise.starter).get('tests', [])}
            for step in exercise.steps['steps']:
                if step['type'] != 'code':
                    continue
                with self.subTest(exercise=exercise.slug, step=step['title']):
                    ids = lesson_steps.test_ids(step, tests)
                    self.assertEqual(len(ids), len(step['tests']))
                    self.assertTrue(all(solved[i] == 'passed' for i in ids))
                    self.assertFalse(all(start.get(i) == 'passed' for i in ids), 'the starter already passes this step')

    def test_page_shows_the_step_player_and_the_full_lesson_on_request(self):
        response = self.client.get(reverse('learn:exercise', args=['json-views']))
        self.assertTemplateUsed(response, 'learn/exercise_steps.html')
        self.assertContains(response, 'Pick the status code')
        full = self.client.get(reverse('learn:exercise', args=['json-views']) + '?view=full')
        self.assertTemplateUsed(full, 'learn/exercise.html')

    def test_arabic_text_comes_from_the_steps_file(self):
        from . import steps as lesson_steps
        data = lesson_steps.localized(self.exercise.steps, 'ar')
        self.assertEqual(data['steps'][0]['title'], 'اختر رمز الحالة')
        self.assertEqual(data['steps'][0]['items'][0]['bucket'], 0)  # answers stay
        self.assertIn('POST', data['steps'][4]['statements'][0]['why'])
        self.assertNotIn('ar', data['steps'][0])
        self.assertEqual(lesson_steps.localized(self.exercise.steps, 'en')['steps'][0]['title'], 'Pick the status code')

    def test_finishing_a_step_pays_once_and_a_hint_costs_xp(self):
        from . import steps as lesson_steps
        done = reverse('learn:step_done', args=['json-views', 0])
        self.client.post(done, '{}', content_type='application/json')
        self.client.post(done, '{}', content_type='application/json')
        self.assertEqual(XPEvent.objects.get(user=self.user, key='step:json-views:0').amount, lesson_steps.STEP_XP)
        self.client.post(reverse('learn:step_hint', args=['json-views', 2]))
        self.client.post(reverse('learn:step_done', args=['json-views', 2]), '{}', content_type='application/json')
        self.assertEqual(XPEvent.objects.get(user=self.user, key='step:json-views:2').amount,
                         lesson_steps.STEP_XP - lesson_steps.HINT_COST)
        self.assertEqual(gamification.step_state(self.user, 'json-views'), {'done': [0, 2], 'hints': [2]})
        self.assertTrue(LearningEvent.objects.filter(user=self.user, kind=LearningEvent.HINT_OPENED).exists())

    def test_code_steps_are_graded_on_the_server(self):
        self.assertEqual(self.client.post(reverse('learn:step_done', args=['json-views', 1]), '{}',
                                          content_type='application/json').status_code, 400)
        self.assertEqual(self.client.post(reverse('learn:step_done', args=['json-views', 99])).status_code, 404)

    def test_check_runs_only_the_steps_tests_and_explains_failures(self):
        check = reverse('learn:step_check', args=['json-views', 1])
        data = self.client.post(check, json.dumps({'code': self.exercise.starter}), content_type='application/json').json()
        self.assertFalse(data['step_passed'])
        self.assertEqual([t['id'] for t in data['tests']], ['GreetTests.test_04_greet_rejects_post'])
        self.assertIn('def greet', data['help'][0]['text'])  # the step's own help for test 4
        broken = self.client.post(check, json.dumps({'code': 'def greet(:\n'}), content_type='application/json').json()
        self.assertIn('line 1', broken['help'][0]['text'])
        code = self.exercise.starter.replace('def greet(request):', '@require_GET\ndef greet(request):')
        data = self.client.post(check, json.dumps({'code': code}), content_type='application/json').json()
        self.assertTrue(data['step_passed'])
        self.assertFalse(data['all_passed'])
        self.assertTrue(XPEvent.objects.filter(user=self.user, key='step:json-views:1').exists())
        self.assertEqual(ExerciseProgress.objects.get(user=self.user, slug='json-views').code, code)

    def test_generic_explanations(self):
        from . import steps as lesson_steps
        self.assertIn('status=400', lesson_steps.explain_failure({'message': '200 != 400'}))
        self.assertIn('decorator', lesson_steps.explain_failure({'message': '200 != 405'}))
        self.assertIn("{'result': 0}", lesson_steps.explain_failure({'message': "{'result': 0} != {'result': 5.5}\n- ..."}))
        self.assertIn('nam', lesson_steps.explain_load_error("NameError: name 'nam' is not defined"))
