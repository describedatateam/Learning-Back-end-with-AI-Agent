import json
import math
import re
from itertools import groupby
from pathlib import Path as FilePath

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import get_language, gettext, gettext_lazy
from django.views.decorators.http import require_POST

import markdown

from . import catalog, flashcards, runtimes, gamification, generated_exercises, generator, github, lab, languages, media, notebook, placement, portfolio, projects, snowflake, sql_practice, tutor, web_exercises
from . import case_study as case_study_content
from . import steps as lesson_steps
from .exercises import get_exercise, list_tests, load_exercises, run_selection, run_snippet, run_tests
from .models import (
    CardReview, Chapter, ChapterProgress, ExerciseProgress, GitHubAccount, LabProject, LearningEvent, NotebookEntry, Path,
    PathChoice, Portfolio, Project, SkippedPath, TutorMessage, XPEvent,
)

MAX_SECONDS_SPENT = 6 * 60 * 60  # ignore page timers left open overnight
WEEK_TITLES = {
    1: 'Python, HTTP & Django basics',
    2: 'Building REST APIs',
    3: 'Databases, safety & settings',
    4: 'Capstone: a real API',
}


def _exercise_or_404(slug, request=None):
    exercise = get_exercise(slug)
    owner = generated_exercises.owner_id(exercise)
    if exercise is None or (owner is not None and (request is None or request.user.id != owner)):
        raise Http404('No such exercise')  # a generated exercise is only for its path's owner
    return exercise


def _can_run(request):
    # The runner executes submitted Python (and the tutor spends AI credit), so
    # only signed-in learners can use it. Accounts need an invite code.
    return request.user.is_authenticated


def _seconds_spent(data):
    """Seconds the learner had the page open before this action, as the browser reports it."""
    try:
        seconds = int(data.get('seconds'))
    except (TypeError, ValueError):
        return None
    return seconds if 0 <= seconds <= MAX_SECONDS_SPENT else None


def log_event(request, kind, slug='', seconds_spent=None, **data):
    LearningEvent.objects.create(user=request.user, kind=kind, slug=slug, seconds_spent=seconds_spent, data=data)


@login_required
def dashboard(request):
    exercises = load_exercises()
    progress = {p.slug: p for p in ExerciseProgress.objects.filter(user=request.user)}
    earned = gamification.xp_by_exercise(request.user)
    for exercise in exercises:
        exercise.progress = progress.get(exercise.slug)
        exercise.xp_earned = earned.get(exercise.slug, 0)
        exercise.xp_max = sum(gamification.exercise_rewards(exercise).values())
    weeks = [
        {'number': week, 'title': WEEK_TITLES.get(week, ''), 'exercises': list(items)}
        for week, items in groupby(exercises, key=lambda e: e.week)
    ]
    done = sum(1 for p in progress.values() if p.passed)
    earned_badges = gamification.earned_badge_ids(request.user)
    return render(request, 'learn/dashboard.html', {
        'weeks': weeks,
        'done': done,
        'total': len(exercises),
        'percent': round(100 * done / len(exercises)) if exercises else 0,
        'player': gamification.player_state(request.user),
        'badges': [{'badge': b, 'earned': b.id in earned_badges} for b in gamification.BADGES],
        'badges_earned': len(earned_badges),
        'recent_xp': XPEvent.objects.filter(user=request.user, amount__gt=0)[:8],
    })


ACTIVITY_KINDS = [LearningEvent.PASSED, LearningEvent.RUN, LearningEvent.QUIZ, LearningEvent.HINT,
                  LearningEvent.SOLUTION_VIEWED, LearningEvent.PATH_SKIPPED, LearningEvent.PATH_CHOSEN,
                  LearningEvent.PLACEMENT, LearningEvent.PATH_GENERATED]


def _recent_activity(user, limit=5):
    events = list(LearningEvent.objects.filter(user=user, kind__in=ACTIVITY_KINDS)[:limit])
    passed_xp = {x.slug: x.amount for x in XPEvent.objects.filter(
        user=user, key__in=[f'pass:{e.slug}' for e in events if e.kind == LearningEvent.PASSED])}
    slugs = [e.slug for e in events]
    paths = {p.slug: p.title for p in Path.objects.filter(slug__in=slugs)}
    paths.update({c.slug: c.title for c in Chapter.objects.filter(slug__in=slugs)})
    for event in events:
        exercise = get_exercise(event.slug)
        sql_exercise = sql_practice.get(event.slug)
        event.topic = exercise.title if exercise else sql_exercise['title'] if sql_exercise else paths.get(event.slug, event.slug)
        event.xp = passed_xp.get(event.slug) if event.kind == LearningEvent.PASSED else None
    return events


def home(request):
    """The learning cockpit: where you are in your path and the one next step."""
    path = catalog.current_job_path(request.user)
    job = catalog.job_view(path, request.user) if path else None
    player = gamification.player_state(request.user)
    context = {'job': job, 'player': player, 'cards_due': flashcards.due_count(request.user),
               'generated_count': Path.objects.filter(owner=request.user).count() if request.user.is_authenticated else 0}
    if job and request.user.is_authenticated:
        passed, total = job.exercises_passed
        chapters_done = job.done + sum(s.done for s in job.prerequisites)
        chapters_total = job.total + sum(s.total for s in job.prerequisites)
        context.update({
            'exercises_passed': passed, 'exercises_total': total,
            'exercises_percent': round(100 * passed / total) if total else 0,
            'chapters_done': chapters_done, 'chapters_total': chapters_total,
            'chapters_percent': round(100 * chapters_done / chapters_total) if chapters_total else 0,
            'activity': _recent_activity(request.user),
        })
    return render(request, 'learn/home.html', context)


def _visible_paths(user):
    """Catalog paths, plus the learner's own generated ones."""
    if user.is_authenticated:
        return Path.objects.filter(Q(owner__isnull=True) | Q(owner=user))
    return Path.objects.filter(owner__isnull=True)


def path_catalog(request):
    current = catalog.current_job_path(request.user)  # also loads the catalog into an empty database
    states = catalog.exercise_states(request.user)
    chosen = request.user.is_authenticated and PathChoice.objects.filter(user=request.user).exists()
    jobs = [catalog.job_view(p, request.user, states) for p in Path.objects.filter(kind=Path.JOB)]
    skipped = catalog.skipped_ids(request.user)
    marks = catalog.chapter_marks(request.user)
    prerequisite_ids = set(Path.objects.filter(in_jobs__prerequisite=True).values_list('id', flat=True))
    skills = [catalog.skill_view(p, states, skipped, p.id in prerequisite_ids, marks)
              for p in Path.objects.filter(kind=Path.SKILL, owner__isnull=True).prefetch_related('courses__chapters')]
    generated = []
    if request.user.is_authenticated:
        generated = [catalog.skill_view(p, states, skipped, False, marks) for p in
                     Path.objects.filter(owner=request.user).order_by('-created_at').prefetch_related('courses__chapters')]
    tab = 'mine' if request.GET.get('tab') == 'mine' and request.user.is_authenticated else 'featured'
    in_jobs = {}
    for job in jobs:
        for view in job.prerequisites + job.skills:
            in_jobs.setdefault(view.path.id, []).append(job.path.slug)
    shown = generated if tab == 'mine' else skills
    for skill in shown:
        skill.filters = languages.filter_data(skill, in_jobs.get(skill.path.id, ()))
    used = {key for skill in shown for key in skill.filters['langs'].split()}
    return render(request, 'learn/catalog.html', {
        'jobs': jobs, 'skills': skills, 'generated': generated, 'current': current if chosen else None, 'tab': tab,
        'player': gamification.player_state(request.user),
        'filter_langs': [lang for lang in languages.LANGUAGES if lang['key'] in used],
        'filter_levels': [level for level in generator.LEVELS if any(s.filters['level'] == level for s in shown)],
    })


def _check_context(request, path):
    """For a generated path's owner: the browser exercises still waiting to be checked (see _check_exercises.html)."""
    if not path.owner_id or path.owner_id != request.user.id:
        return {}
    return {'check_url': reverse('learn:check_exercises', args=[path.slug]),
            'check_pending': len(generated_exercises.pending(path))}


def path_detail(request, slug):
    path = get_object_or_404(_visible_paths(request.user), slug=slug)
    context = {'path': path, 'player': gamification.player_state(request.user), **_check_context(request, path)}
    if path.kind == Path.JOB:
        context['job'] = catalog.job_view(path, request.user)
        context['is_current'] = (request.user.is_authenticated
                                 and PathChoice.objects.filter(user=request.user).values_list('path_id', flat=True).first() == path.id)
    else:
        prerequisite = path.in_jobs.filter(prerequisite=True).exists()
        context['skill'] = catalog.skill_view(path, catalog.exercise_states(request.user),
                                              catalog.skipped_ids(request.user), prerequisite,
                                              catalog.chapter_marks(request.user))
        context['current_chapter'] = catalog.mark_current(context['skill'])
        context['jobs'] = Path.objects.filter(steps__skill=path).distinct()
        context['attempt'] = placement.latest_attempt(request.user, path)
    return render(request, 'learn/path.html', context)


@login_required
@require_POST
def choose_path(request, slug):
    path = get_object_or_404(Path, slug=slug, kind=Path.JOB)
    PathChoice.objects.create(user=request.user, path=path)
    log_event(request, LearningEvent.PATH_CHOSEN, path.slug)
    return redirect('home')


@login_required
@require_POST
def skip_path(request, slug):
    """Tick or untick "I already know this" on a prerequisite."""
    path = get_object_or_404(Path.objects.filter(in_jobs__prerequisite=True).distinct(), slug=slug)
    skip = request.POST.get('skip') == '1'
    if skip:
        SkippedPath.objects.get_or_create(user=request.user, path=path)
    else:
        SkippedPath.objects.filter(user=request.user, path=path).delete()
    log_event(request, LearningEvent.PATH_SKIPPED, path.slug, skipped=skip)
    next_url = request.POST.get('next', '')
    if url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()}):
        return redirect(next_url)
    return redirect('learn:path', path.slug)


@login_required
def placement_test(request, slug):
    """A prerequisite's placement test: questions plus coding tasks. Passing marks the path as known."""
    path = get_object_or_404(Path, slug=slug, owner__isnull=True)
    if not placement.has_test(path):
        raise Http404('This path has no placement test')
    questions, tasks = placement.questions(path), placement.tasks(path)
    context = {'path': path, 'questions': questions, 'pass_mark': placement.pass_mark(path),
               'tasks': [{'task': t, 'code': t.starter, 'result': None} for t in tasks],
               'player': gamification.player_state(request.user)}
    if request.method == 'POST':
        answers = {str(q['id']): request.POST.get(f'q{q["id"]}') for q in questions}
        code = {str(t.id): request.POST.get(f'task{t.id}', '') for t in tasks}
        browser = {str(t.id): request.POST.get(f'task{t.id}_result', '') for t in tasks if t.language == 'javascript'}
        before = placement.latest_attempt(request.user, path)
        outcome = placement.grade(path, answers, code, browser)
        placement.save_attempt(request.user, path, outcome, answers, code)
        log_event(request, LearningEvent.PLACEMENT, path.slug, correct=outcome['correct'], total=outcome['total'],
                  tasks_passed=outcome['tasks_passed'], tasks_total=outcome['tasks_total'], passed=outcome['passed'])
        for chapter in set(outcome['skipped_chapters']) - set(before.skipped_chapters if before else []):
            log_event(request, LearningEvent.CHAPTER_SKIPPED, chapter, reason='placement')
        by_id = {r['id']: r for r in outcome['questions']}
        for q in questions:
            q['result'] = by_id.get(q['id'])
        by_task = {r['task'].id: r for r in outcome['tasks']}
        context['tasks'] = [{'task': t, 'code': code[str(t.id)], 'result': by_task.get(t.id)} for t in tasks]
        context.update(outcome=outcome,
                       skipped_titles=list(Chapter.objects.filter(slug__in=outcome['skipped_chapters'])
                                           .order_by('course__order', 'order').values_list('title', flat=True)))
    return render(request, 'learn/placement.html', context)


@login_required
def generate_path(request):
    """Generate a skill path with AI for a topic outside the course map."""
    form = {'skill': ' '.join(request.GET.get('skill', '').split())[:generator.MAX_SKILL_CHARS],  # from My project
            'level': 'beginner', 'hours': 5}
    context = {'levels': generator.LEVELS, 'ai_available': generator.ai_available(),
               'left_today': max(0, generator.DAILY_LIMIT - generator.generated_today(request.user)),
               'mine': Path.objects.filter(owner=request.user).order_by('-created_at'),
               'lang_groups': languages.grouped(), 'lang_hint': languages.hint_data(),
               'player': gamification.player_state(request.user)}
    if request.method == 'POST':
        form['skill'] = ' '.join(request.POST.get('skill', '').split())[:generator.MAX_SKILL_CHARS]
        form['level'] = request.POST.get('level', '')
        try:
            form['hours'] = max(1, min(40, int(request.POST.get('hours', 5))))
        except (TypeError, ValueError):
            form['hours'] = 5
        match = None if request.POST.get('anyway') else generator.catalog_match(form['skill'])
        if not form['skill']:
            context['error'] = gettext('Write the skill you want to learn.')
        elif form['level'] not in generator.LEVELS:
            context['error'] = gettext('Pick a level.')
        elif not context['ai_available']:
            context['error'] = gettext('AI generation is not set up on this server yet. Add GEMINI_API_KEY to the .env file.')
        elif not context['left_today']:
            context['error'] = gettext('You have generated the most paths allowed today. Try again tomorrow.')
        elif match:
            context['match'] = match
        else:
            request_data = {'skill': form['skill'], 'level': form['level'], 'hours_per_week': form['hours'],
                            'language': 'ar' if get_language() == 'ar' else 'en'}
            try:
                data = generator.generate(form['skill'], form['level'], form['hours'], request_data['language'])
            except Exception as exc:  # unreachable AI, a blocked network or an unusable reply: say so, save nothing
                context['error'] = generator.friendly_error(exc)
            else:
                path = generator.save_path(request.user, data, request_data)
                generated_exercises.check_new_path(path)  # Python now; HTML, CSS and JS in the browser on the path page
                log_event(request, LearningEvent.PATH_GENERATED, path.slug, skill=form['skill'],
                          level=form['level'], hours_per_week=form['hours'])
                return redirect('learn:path', path.slug)
    context['form'] = form
    return render(request, 'learn/generate.html', context)


@login_required
def check_exercises(request, slug):
    """The owner's browser checks a generated path's pending web exercises: GET what to run, POST what happened."""
    path = get_object_or_404(Path, slug=slug, owner=request.user)
    if request.method == 'POST':
        data = json.loads(request.body or '{}')
        # 'chapter' names the exercise slug (a bare chapter slug still means its hands-on exercise)
        wanted = data.get('chapter')
        found = next(((ch, key) for ch, key in generated_exercises.pending(path)
                      if wanted in (generated_exercises.slug_for(ch, key), ch.slug if key == 'exercise' else None)), None)
        if found is None:
            return JsonResponse({'error': 'Nothing to check.'}, status=400)
        chapter, key = found
        status = generated_exercises.record_browser_check(chapter, data.get('solution'), data.get('starter'), key)
        return JsonResponse({'status': status})
    return JsonResponse({'exercises': [generated_exercises.browser_check_data(ch, key)
                                       for ch, key in generated_exercises.pending(path)]})


@login_required
@require_POST
def delete_path(request, slug):
    get_object_or_404(Path, slug=slug, owner=request.user).delete()
    return redirect('learn:generate')


def lesson_html(text):
    """Markdown from the AI as HTML, with raw HTML shown as text and only web links kept."""
    md = markdown.Markdown(extensions=['fenced_code', 'tables', 'sane_lists'])
    md.preprocessors.deregister('html_block')
    for pattern in ('html', 'image_link', 'image_reference'):
        md.inlinePatterns.deregister(pattern)
    html = md.convert(text)
    return re.sub(r'href="(?!https?://)[^"]*"', 'href="#"', html)


QUIZ_PASS_SHARE = 2 / 3  # a generated chapter is finished with two thirds of its quiz right
FLAW_LABELS = {'bug': gettext_lazy('Bug'), 'edge_case': gettext_lazy('Missed edge case'),
               'security': gettext_lazy('Security flaw'), 'design': gettext_lazy('Design problem')}
NOTE_KINDS = ('explain', 'spec')  # what a learner can write on a chapter page: why their fix works, a feature spec
MAX_NOTE_CHARS = 3000


def chapter_detail(request, slug, chapter):
    """A generated chapter: lesson, slides and quiz. Passing the quiz finishes the chapter."""
    path = get_object_or_404(_visible_paths(request.user), slug=slug)
    chapter = get_object_or_404(Chapter, course__path=path, slug=chapter)
    if not chapter.content:
        raise Http404('This chapter has no lesson yet')
    quiz = chapter.content.get('quiz', [])
    chapters = list(Chapter.objects.filter(course__path=path).order_by('course__order', 'order'))
    index = chapters.index(chapter)
    progress = None
    if request.user.is_authenticated:
        progress = ChapterProgress.objects.filter(user=request.user, chapter=chapter).first()
    states = catalog.exercise_states(request.user)
    context = {
        'path': path, 'chapter': chapter, 'lesson': lesson_html(chapter.content.get('lesson', '')),
        'slides': chapter.content.get('slides', []), 'quiz': quiz, 'progress': progress,
        'mind_map': chapter.content.get('mind_map', ''), 'media': media.for_chapter(chapter.slug),
        'exercise': chapter.content.get('exercise'), 'exercise_slug': generated_exercises.slug_for(chapter),
        'exercise_state': states.get(generated_exercises.slug_for(chapter)),
        'check_ai': chapter.content.get('check_ai'), 'check_slug': generated_exercises.slug_for(chapter, 'check_ai'),
        'check_state': states.get(generated_exercises.slug_for(chapter, 'check_ai')),
        'flaw_label': FLAW_LABELS.get((chapter.content.get('check_ai') or {}).get('flaw_kind'), ''),
        'spec_task': chapter.content.get('spec_task'), 'notes': progress.notes if progress else {},
        'sql_exercises': sql_practice.for_chapter(chapter.slug) if path.slug == 'snowflake-data-engineering' else [],
        'sql_done': sql_practice.done_slugs(request.user),
        **_check_context(request, path),
        'previous': chapters[index - 1] if index > 0 else None,
        'next': chapters[index + 1] if index + 1 < len(chapters) else None,
        'number': index + 1, 'count': len(chapters), 'pass_needed': math.ceil(QUIZ_PASS_SHARE * len(quiz)),
        'player': gamification.player_state(request.user),
        'tutor_topic': tutor.chapter_topic(chapter), 'tutor_backend': tutor.backend_label(),
        'tutor_history': _chat_history(request.user, tutor.chapter_topic(chapter)) if request.user.is_authenticated else [],
        'can_run': _can_run(request),
        'deck_added': request.user.is_authenticated and CardReview.objects.filter(
            user=request.user, card__chapter=chapter).exists(),
    }
    if request.method == 'POST' and request.POST.get('note') in NOTE_KINDS:
        if not request.user.is_authenticated:
            return redirect(f'{reverse("login")}?next={request.path}')
        kind = request.POST['note']
        progress, _created = ChapterProgress.objects.get_or_create(user=request.user, chapter=chapter)
        progress.notes = {**progress.notes, kind: request.POST.get('text', '').strip()[:MAX_NOTE_CHARS]}
        progress.save(update_fields=['notes', 'updated_at'])
        return redirect(f'{request.path}?saved={kind}#{kind}')
    if request.method == 'POST':
        if not request.user.is_authenticated:
            return redirect(f'{reverse("login")}?next={request.path}')
        results = []
        for i, question in enumerate(quiz):
            try:
                chosen = int(request.POST.get(f'q{i}', ''))
            except ValueError:
                chosen = None
            results.append({'chosen': chosen, 'right': chosen == question['answer']})
        correct = sum(r['right'] for r in results)
        progress, _created = ChapterProgress.objects.get_or_create(user=request.user, chapter=chapter)
        finished_before = progress.done
        progress.quiz_correct = max(progress.quiz_correct, correct)
        progress.quiz_total = len(quiz)
        progress.done = progress.done or correct >= context['pass_needed']
        progress.save()
        log_event(request, LearningEvent.QUIZ, chapter.slug, _seconds_spent(request.POST), correct=correct, total=len(quiz))
        if progress.done and not finished_before:
            log_event(request, LearningEvent.LESSON_FINISHED, chapter.slug)
        context.update(progress=progress, correct=correct,
                       quiz=[dict(q, result=r) for q, r in zip(quiz, results)], checked=True,
                       just_finished=progress.done and not finished_before)
    context['saved'] = request.GET.get('saved')
    context['skill'] = catalog.skill_view(path, states, catalog.skipped_ids(request.user),
                                          marks=catalog.chapter_marks(request.user))
    return render(request, 'learn/chapter.html', context)


def supported_languages(request):
    """What learners can practise in each language, from learn/languages.py."""
    return render(request, 'learn/languages.html', {
        'lang_groups': languages.grouped(), 'player': gamification.player_state(request.user),
        'device_langs': languages.by_device(),
    })


def _deck_chapter(request, chapter):
    chapter = get_object_or_404(Chapter.objects.select_related('course__path'), slug=chapter)
    if chapter.course.path.owner_id not in (None, request.user.id):
        raise Http404('No such chapter')
    return chapter


def _back_to(request, fallback):
    target = request.POST.get('next', '')
    if url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        return target
    return fallback


@login_required
def flashcards_page(request):
    """Today's queue, the learner's decks, and chapters they can add."""
    due = flashcards.due_count(request.user)
    return render(request, 'learn/flashcards.html', {
        'due': due, 'next_due': None if due else flashcards.next_due(request.user),
        'reviewed_today': flashcards.reviewed_today(request.user),
        'decks': flashcards.decks(request.user), 'choices': flashcards.deck_choices(request.user),
        'added': request.GET.get('added'), 'error': request.session.pop('deck_error', ''),
        'player': gamification.player_state(request.user),
    })


@login_required
@require_POST
def flashcards_add(request, chapter):
    chapter = _deck_chapter(request, chapter)
    try:
        count, written = flashcards.add_deck(request.user, chapter)
    except flashcards.DeckError as exc:
        request.session['deck_error'] = str(exc)
        return redirect(f'{reverse("learn:flashcards")}#add')
    log_event(request, LearningEvent.CARDS_ADDED, chapter.slug, cards=count, written=written)
    return redirect(_back_to(request, f'{reverse("learn:flashcards")}?added={chapter.slug}'))


@login_required
@require_POST
def flashcards_remove(request, chapter):
    flashcards.remove_deck(request.user, _deck_chapter(request, chapter))
    return redirect(f'{reverse("learn:flashcards")}#decks')


@login_required
@require_POST
def flashcards_run(request):
    """Run the code in a Python flashcard's code box and say whether it prints what the card expects."""
    data = json.loads(request.body or '{}')
    review = get_object_or_404(CardReview.objects.select_related('card'), user=request.user, id=data.get('review') or 0)
    card = review.card
    if card.language != 'python':
        return JsonResponse({'error': 'Only Python cards run on the server.'}, status=400)
    code = str(data.get('code', ''))[:5000]
    if flashcards.BLANK in code:
        return JsonResponse({'status': 'error', 'output': '',
                             'error': gettext('Fill in the ____ first, then run the code.')})
    result = run_snippet(code)
    output = result.get('output', '')
    return JsonResponse({
        'status': result.get('status'), 'output': output, 'error': result.get('error'),
        'correct': bool(card.expected) and result.get('status') == 'ok' and output.rstrip() == card.expected.rstrip(),
    })


@login_required
def flashcards_review(request):
    """One due card at a time: think of the answer, show it, then say how it went."""
    if request.method == 'POST':
        review = get_object_or_404(CardReview, user=request.user, id=request.POST.get('review') or 0)
        rating = request.POST.get('rating')
        if rating in flashcards.RATINGS and review.due_at <= timezone.now():
            flashcards.schedule(review, rating)
            log_event(request, LearningEvent.CARD_REVIEWED, review.card.chapter.slug,
                      _seconds_spent(request.POST), rating=rating, box=review.box)
            rewards = gamification.Rewards(request.user)
            rewards.daily()
            if not flashcards.due_reviews(request.user).exists():
                rewards.award(f'cards:{timezone.localdate().isoformat()}', flashcards.REVIEW_XP, 'Flashcard review')
        return redirect('learn:flashcards_review')
    queue = flashcards.due_reviews(request.user)
    review = queue.first()
    context = {'review': review, 'left': queue.count(), 'player': gamification.player_state(request.user),
               'reviewed_today': flashcards.reviewed_today(request.user)}
    if review:
        card = review.card
        context.update(card=card, front=flashcards.card_html(card.front), back=flashcards.card_html(card.back),
                       card_dir='rtl' if flashcards.chapter_language(card.chapter) == 'ar' else 'ltr',
                       run_mode=flashcards.RUNNABLE.get(card.language, ''),
                       code_rows=min(max(card.code.count('\n') + 2, 3), 14),
                       tutor_topic=tutor.FLASHCARD_TOPIC, tutor_backend=tutor.backend_label(),
                       tutor_history=_chat_history(request.user, tutor.FLASHCARD_TOPIC), can_run=_can_run(request),
                       good_days=flashcards.days_after(review, flashcards.GOOD),
                       easy_days=flashcards.days_after(review, flashcards.EASY))
    else:
        context['next_due'] = flashcards.next_due(request.user)
        context['xp'] = flashcards.REVIEW_XP if XPEvent.objects.filter(
            user=request.user, key=f'cards:{timezone.localdate().isoformat()}').exists() else 0
    return render(request, 'learn/review.html', context)


# --- Portfolio (Day 9) ---------------------------------------------------------

@login_required
def portfolio_settings(request):
    """The learner's own view: what the public page shows, its link, and GitHub."""
    mine = portfolio.for_user(request.user)
    errors = []
    if request.method == 'POST':
        errors = portfolio.save_settings(mine, request.POST, request.user)
        if not errors:
            return redirect(f'{reverse("learn:portfolio")}?saved=1')
    account = GitHubAccount.objects.filter(user=request.user).first()
    return render(request, 'learn/portfolio.html', {
        'portfolio': mine, 'errors': errors, 'saved': request.GET.get('saved') == '1',
        'public_url': request.build_absolute_uri(reverse('portfolio_public', args=[mine.handle])),
        'my_projects': projects.visible_projects(request.user).order_by('-updated_at'),
        'my_labs': LabProject.objects.filter(user=request.user),
        'kinds': lab.KINDS, 'github_account': account, 'github_available': github.available(),
        'github_error': request.session.pop('github_error', ''),
        'player': gamification.player_state(request.user),
    })


def portfolio_public(request, handle):
    """The public page. Opens without signing in once the learner made it public; the owner can always see it."""
    page = get_object_or_404(Portfolio.objects.select_related('user'), handle=handle)
    is_owner = request.user.is_authenticated and request.user.id == page.user_id
    if not (page.public or is_owner):
        raise Http404('This portfolio is private')
    return render(request, 'learn/portfolio_public.html', {
        **portfolio.page(page), 'is_owner': is_owner,
        'page_url': request.build_absolute_uri(request.path),
    })


def case_study(request):
    """How Describe was built (Day 10). Open without signing in, like public portfolios."""
    return render(request, 'learn/case_study.html', {
        'facts': case_study_content.FACTS, 'timeline': case_study_content.TIMELINE,
        'decisions': case_study_content.DECISIONS, 'problems': case_study_content.PROBLEMS,
        'next_steps': case_study_content.NEXT, 'shots': case_study_content.SHOTS,
        'numbers': case_study_content.numbers(), 'demo_handle': case_study_content.demo_handle(),
        'page_url': request.build_absolute_uri(request.path),
    })


def _safe_next(request, fallback):
    target = request.GET.get('next') or request.POST.get('next') or ''
    if url_has_allowed_host_and_scheme(target, {request.get_host()}, require_https=request.is_secure()):
        return target
    return reverse(fallback)


@login_required
def github_connect(request):
    """Send the learner to GitHub to allow Describe to make and write public repos."""
    next_url = _safe_next(request, 'learn:portfolio')
    if not github.available():
        request.session['github_error'] = gettext('GitHub sign-in is not set up on this server yet.')
        return redirect(next_url)
    state = github.new_state()
    request.session['github_oauth'] = {'state': state, 'next': next_url}
    return redirect(github.authorize_url(request.build_absolute_uri(reverse('learn:github_callback')), state))


@login_required
def github_callback(request):
    pending = request.session.pop('github_oauth', None) or {}
    next_url = pending.get('next') or reverse('learn:portfolio')
    if not pending.get('state') or request.GET.get('state') != pending['state']:
        request.session['github_error'] = gettext('That GitHub sign-in link expired. Try connecting again.')
        return redirect(next_url)
    if request.GET.get('error') or not request.GET.get('code'):
        request.session['github_error'] = gettext('GitHub was not connected.')
        return redirect(next_url)
    try:
        token = github.exchange_code(request.GET['code'], request.build_absolute_uri(reverse('learn:github_callback')))
        account = github.connect(request.user, token)
    except github.GitHubError as error:
        request.session['github_error'] = str(error)
        return redirect(next_url)
    mine = portfolio.for_user(request.user)
    if not mine.github:
        mine.github = account.login
        mine.save(update_fields=['github', 'updated_at'])
    return redirect(next_url)


@login_required
@require_POST
def github_disconnect(request):
    account = GitHubAccount.objects.filter(user=request.user).first()
    if account:
        github.revoke(account)
        account.delete()
    return redirect(_safe_next(request, 'learn:portfolio'))


@login_required
@require_POST
def lab_github(request, lab_id):
    """Push a Lab project's saved files to a public repo of the learner's own."""
    project = _lab_or_404(request, lab_id)
    account = GitHubAccount.objects.filter(user=request.user).first()
    if not account:
        return JsonResponse({'error': gettext('Connect GitHub first.'), 'reconnect': True}, status=400)
    data = json.loads(request.body or '{}')
    repo = github.clean_repo(data.get('repo'))
    if not repo:
        return JsonResponse({'error': gettext('Use letters, numbers, dots, dashes or underscores for the repo name.')}, status=400)
    try:
        result = github.push(account, project, repo, allow_existing=bool(data.get('add_to_existing')))
    except github.GitHubError as error:
        if error.status == 'exists':
            return JsonResponse({'exists': True, 'repo': repo}, status=409)
        if error.reconnect:
            account.delete()
        return JsonResponse({'error': str(error), 'reconnect': error.reconnect}, status=502)
    return JsonResponse({'url': result['url'], 'created': result['created']})


MILESTONE_XP = 20  # first time each milestone of the learner's own project is ticked off


def _project_or_404(request, project_id):
    if not request.user.is_authenticated:
        raise Http404('Log in to see your projects')
    return get_object_or_404(projects.visible_projects(request.user), id=project_id)


@login_required
def project_home(request):
    """The learner's projects, and the two ways to start one: describe it, or upload an SRS."""
    mine = list(projects.visible_projects(request.user).select_related('user'))
    form = {'title': '', 'what': '', 'who': '', 'tech': ''}
    context = {'ai_available': generator.ai_available(),
               'left_today': max(0, projects.DAILY_LIMIT - projects.written_today(request.user)),
               'mode': 'upload' if request.GET.get('mode') == 'upload' else 'describe',
               'player': gamification.player_state(request.user)}
    if request.method == 'POST':
        mode = 'upload' if request.POST.get('mode') == 'upload' else 'describe'
        context['mode'] = mode
        for key in form:
            form[key] = request.POST.get(key, '').strip()[:projects.MAX_FIELD_CHARS]
        language = 'ar' if get_language() == 'ar' else 'en'
        prompt, brief, error = None, {}, ''
        if not context['ai_available']:
            error = gettext('AI is not set up on this server yet. Add GEMINI_API_KEY to the .env file.')
        elif not context['left_today']:
            error = gettext('You have written the most SRS documents allowed today. Try again tomorrow.')
        elif mode == 'describe':
            if len(form['what']) < 20:
                error = gettext('Describe what your project does in a sentence or two.')
            else:
                brief = dict(form)
                prompt = projects.describe_prompt(brief)
        else:
            upload = request.FILES.get('srs')
            if not upload:
                error = gettext('Choose your SRS file first.')
            else:
                try:
                    text = projects.read_upload(upload)
                except projects.UploadError as exc:
                    error = str(exc)
                else:
                    brief = {'file': upload.name[:120]}
                    prompt = projects.upload_prompt(text, upload.name)
        if prompt:
            source = Project.UPLOADED if mode == 'upload' else Project.DESCRIBED
            try:
                srs = projects.write_srs(request.user, source, prompt, language)
            except Exception as exc:  # unreachable AI, a blocked network or an unusable reply: say so, save nothing
                error = generator.friendly_error(exc)
            else:
                project = Project.objects.create(user=request.user, title=form['title'][:120] or srs['title'],
                                                 source=source, brief=brief, srs=srs, language=language)
                log_event(request, LearningEvent.PROJECT_SRS, '', source=source, gaps=len(srs['gaps']))
                return redirect('learn:project_detail', project.id)
        context['error'] = error
    context.update(form=form, mine=[(p, projects.progress(p)) for p in mine],
                   join_error=request.session.pop('join_error', ''))
    return render(request, 'learn/projects.html', context)


@login_required
def project_detail(request, project_id):
    """The SRS and its milestone walkthrough, with the tutor that knows the project."""
    project = _project_or_404(request, project_id)
    topic = tutor.project_topic(project)
    members = projects.team(project)
    is_owner = project.user_id == request.user.id
    return render(request, 'learn/project.html', {
        'project': project, 'srs': project.srs,
        'milestones': projects.milestones(project, {u.id: u for u in members}),
        'members': members, 'is_owner': is_owner, 'join_code': projects.ensure_join_code(project) if is_owner else '',
        'joined': request.GET.get('joined'),
        'progress': projects.progress(project), 'srs_dir': 'rtl' if project.language == 'ar' else 'ltr',
        'updated': request.GET.get('updated'), 'error': request.session.pop('project_error', ''),
        'ai_available': generator.ai_available(),
        'player': gamification.player_state(request.user),
        'tutor_topic': topic, 'tutor_backend': tutor.backend_label(),
        'tutor_history': _chat_history(request.user, topic), 'can_run': _can_run(request),
    })


@login_required
@require_POST
def project_check(request, project_id):
    """Tick or untick one task of the walkthrough."""
    project = _project_or_404(request, project_id)
    data = json.loads(request.body or '{}')
    before = {m['id'] for m in projects.milestones(project) if m['finished']}
    if not projects.toggle(project, str(data.get('task', '')), bool(data.get('done'))):
        return JsonResponse({'error': 'Unknown task.'}, status=400)
    finished = [m['id'] for m in projects.milestones(project) if m['finished']]
    rewards = gamification.Rewards(request.user)
    for milestone_id in set(finished) - before:  # the teammate who finishes a milestone gets its XP
        rewards.award(f'project:{project.id}:{milestone_id}', MILESTONE_XP, 'Project milestone')
    return JsonResponse({'progress': projects.progress(project), 'finished': finished})


@login_required
@require_POST
def project_claim(request, project_id):
    """Take a task ("I'll do this") or give it back."""
    project = _project_or_404(request, project_id)
    data = json.loads(request.body or '{}')
    if not projects.claim(project, str(data.get('task', '')), request.user, bool(data.get('take'))):
        return JsonResponse({'error': 'Unknown task.'}, status=400)
    owner = project.claims.get(str(data.get('task', '')))
    return JsonResponse({'owner': request.user.get_username() if owner == request.user.id else '', 'mine': owner == request.user.id})


@login_required
@require_POST
def project_join(request):
    """Join a teammate's project with the code they shared."""
    project = projects.join(request.user, request.POST.get('code', ''))
    if not project:
        request.session['join_error'] = gettext('No project has this code. Check it with your teammate.')
        return redirect(f'{reverse("learn:project")}#join')
    return redirect(f'{reverse("learn:project_detail", args=[project.id])}?joined=1')


@login_required
@require_POST
def project_update(request, project_id):
    """Work the learner's answers to the gaps (or any new details) into the SRS."""
    project = _project_or_404(request, project_id)
    answers = request.POST.get('answers', '').strip()[:projects.MAX_FIELD_CHARS * 2]
    url = reverse('learn:project_detail', args=[project.id])
    if not answers:
        request.session['project_error'] = gettext('Write your answers or new details first.')
        return redirect(f'{url}#gaps')
    if projects.written_today(request.user) >= projects.DAILY_LIMIT:
        request.session['project_error'] = gettext('You have written the most SRS documents allowed today. Try again tomorrow.')
        return redirect(f'{url}#gaps')
    try:
        srs = projects.write_srs(request.user, project.source, projects.update_prompt(project, answers), project.language)
    except Exception as exc:
        request.session['project_error'] = generator.friendly_error(exc)
        return redirect(f'{url}#gaps')
    project.done = projects.carry_ticks(project.srs, project.done, srs)
    project.claims = projects.carry_claims(project.srs, project.claims, srs)
    project.srs = srs
    project.save()
    log_event(request, LearningEvent.PROJECT_SRS, '', source='update', gaps=len(srs['gaps']))
    return redirect(f'{url}?updated=1')


@login_required
@require_POST
def project_repo(request, project_id):
    """Where the team keeps the project's code. Any teammate can set it; only https links are kept."""
    project = _project_or_404(request, project_id)
    url = request.POST.get('repo_url', '').strip()[:200]
    project.repo_url = url if re.match(r'^https://[^\s]+$', url) else ''
    project.save(update_fields=['repo_url', 'updated_at'])
    return redirect('learn:project_detail', project.id)


@login_required
@require_POST
def project_delete(request, project_id):
    """The owner deletes the project; a teammate leaves it."""
    project = _project_or_404(request, project_id)
    TutorMessage.objects.filter(user=request.user, topic=tutor.project_topic(project)).delete()
    if project.user_id == request.user.id:
        project.delete()
    else:
        project.members.filter(user=request.user).delete()
        project.claims = {t: u for t, u in project.claims.items() if u != request.user.id}
        project.save(update_fields=['claims'])
    return redirect('learn:project')


# --- The Lab: free-play projects (Day 8c) ---------------------------------------

def _lab_or_404(request, lab_id):
    return get_object_or_404(LabProject, id=lab_id, user=request.user)


@login_required
def lab_home(request):
    """The learner's Lab projects, and a form to start a new one."""
    labs = LabProject.objects.filter(user=request.user)
    error = ''
    if request.method == 'POST':
        kind = request.POST.get('kind', '')
        if kind not in lab.KINDS:
            error = gettext('Choose what kind of project to start.')
        elif labs.count() >= lab.MAX_PROJECTS:
            error = gettext('You have reached the limit of %(n)d Lab projects. Delete one to start another.') % {'n': lab.MAX_PROJECTS}
        else:
            project = LabProject.objects.create(
                user=request.user, kind=kind,
                title=lab.clean_title(request.POST.get('title')) or gettext('My first project'),
                idea=str(request.POST.get('idea', '')).strip()[:2000], files=lab.starter_files(kind),
            )
            return redirect('learn:lab_project', project.id)
    return render(request, 'learn/lab.html', {
        'labs': labs, 'kinds': [dict(kind, key=key) for key, kind in lab.KINDS.items()],
        'error': error, 'chosen': request.POST.get('kind') or 'web',
        'player': gamification.player_state(request.user),
    })


def _sql_context(request, exercise=None):
    done = sql_practice.done_slugs(request.user)
    groups = sql_practice.groups()
    for group in groups:
        group['done'] = sum(1 for e in group['exercises'] if e['slug'] in done)
    snowflake = Path.objects.filter(slug='snowflake-data-engineering').first()
    return {
        'groups': groups, 'done': done, 'total': len(sql_practice.EXERCISES),
        'datasets': [dict(d, key=k) for k, d in sql_practice.DATASETS.items()],
        'exercise': exercise, 'snowflake_path': snowflake,
        'player': gamification.player_state(request.user),
    }


@login_required
def downloads(request):
    """Language packs: which code runtimes are on this device, with download and remove buttons."""
    return render(request, 'learn/downloads.html', {
        'packs': runtimes.packs(), 'page': runtimes.page_data(), 'cpp_toolchain': settings.CPP_TOOLCHAIN_URL,
        'player': gamification.player_state(request.user),
    })


@login_required
def sql_home(request):
    """The SQL box: run queries on practice data in the browser, and pick an exercise."""
    dataset = request.GET.get('data', 'shop')
    if dataset not in sql_practice.DATASETS:
        dataset = 'shop'
    context = _sql_context(request)
    context['dataset'] = dataset
    context['page'] = {'mode': 'session', 'datasets': {k: d['setup'] for k, d in sql_practice.DATASETS.items()}}
    if snowflake.allowed(request.user):
        context['snowflake_left'] = snowflake.runs_left(request.user)
        context['page']['snowflake'] = {
            'ticket_url': reverse('learn:snowflake_ticket'),
            'setups': {k: snowflake.setup_script(d['setup']) for k, d in sql_practice.DATASETS.items()},
        }
    return render(request, 'learn/sql.html', context)


@login_required
@require_POST
def snowflake_ticket(request):
    """Count one run on the owner's Snowflake account and sign it for the relay (learn/snowflake.py)."""
    try:
        sql = json.loads(request.body or b'{}').get('sql', '')
    except ValueError:
        sql = ''
    try:
        return JsonResponse(snowflake.ticket(request.user, sql if isinstance(sql, str) else ''))
    except snowflake.Refused as refused:
        return JsonResponse({'error': str(refused)}, status=403)


@login_required
def sql_exercise(request, slug):
    exercise = sql_practice.get(slug)
    if not exercise:
        raise Http404('No such SQL exercise')
    context = _sql_context(request, exercise)
    chapter = Chapter.objects.filter(slug=exercise['chapter_slug'], course__path__slug='snowflake-data-engineering').first()
    context.update({
        'dataset': exercise['dataset'], 'chapter': chapter, 'next_exercise': sql_practice.next_after(slug),
        'prompt_html': markdown.markdown(exercise['prompt']),
        'page': {
            'mode': 'fresh', 'slug': slug, 'setup': sql_practice.DATASETS[exercise['dataset']]['setup'],
            'starter': exercise['starter'], 'solution': exercise['solution'], 'check': exercise.get('check', ''),
            'ordered': bool(exercise.get('ordered')), 'twice': bool(exercise.get('twice')),
            'done_url': reverse('learn:sql_done', args=[slug]),
        },
    })
    return render(request, 'learn/sql.html', context)


@login_required
@require_POST
def sql_done(request, slug):
    """The browser checked the answer; record it once and give the XP."""
    exercise = sql_practice.get(slug)
    if not exercise:
        raise Http404('No such SQL exercise')
    rewards = gamification.Rewards(request.user)
    rewards.daily()
    if rewards.award(sql_practice.xp_key(exercise), sql_practice.DONE_XP, f'SQL: {exercise["title"]}', slug):
        log_event(request, LearningEvent.PASSED, slug, source='sql')
    return JsonResponse({'xp': rewards.summary()})


@login_required
def lab_project(request, lab_id):
    """The Lab editor: file tabs, live preview or program output, and the project coach."""
    project = _lab_or_404(request, lab_id)
    kind = lab.KINDS[project.kind]
    topic = lab.topic(project)
    files = lab.clean_files(project.kind, project.files)
    return render(request, 'learn/lab_project.html', {
        'lab': project, 'kind': kind, 'files': files, 'cm_modes': lab.CM_MODES.get(project.kind, []),
        'cpp_toolchain': settings.CPP_TOOLCHAIN_URL,
        'file_list': [{'name': name, 'text': text, 'mode': lab.MODES.get(FilePath(name).suffix, 'text')}
                      for name, text in files.items()],
        'player': gamification.player_state(request.user),
        'tutor_topic': topic, 'tutor_lab': True, 'tutor_backend': tutor.backend_label(),
        'tutor_history': _chat_history(request.user, topic), 'can_run': _can_run(request),
        'github_account': GitHubAccount.objects.filter(user=request.user).first(),
        'github_available': github.available(), 'github_repo_name': github.suggested_repo(project),
        'github_error': request.session.pop('github_error', ''),
    })


@login_required
@require_POST
def lab_save(request, lab_id):
    """Save the files (and the title, when it changed) as the learner types."""
    project = _lab_or_404(request, lab_id)
    data = json.loads(request.body or '{}')
    if 'files' in data:
        project.files = lab.clean_files(project.kind, data['files'])
    if lab.clean_title(data.get('title')):
        project.title = lab.clean_title(data['title'])
    project.save()
    return JsonResponse({'saved': True, 'title': project.title})


@login_required
@require_POST
def lab_run(request, lab_id):
    """Run a Python Lab project's main.py in the guarded runner (when the device can't run Python itself)."""
    project = _lab_or_404(request, lab_id)
    if lab.KINDS[project.kind].get('runner') != 'python':
        return JsonResponse({'error': 'This project runs on your device.'}, status=400)
    data = json.loads(request.body or '{}')
    code = str(data.get('code', ''))[:lab.MAX_FILE_CHARS]
    result = run_snippet(code)
    return JsonResponse({'status': result.get('status'), 'output': result.get('output', ''), 'error': result.get('error')})


@login_required
@require_POST
def lab_delete(request, lab_id):
    project = _lab_or_404(request, lab_id)
    TutorMessage.objects.filter(user=request.user, topic=lab.topic(project)).delete()
    project.delete()
    return redirect('learn:lab')


def chapters_media(chapter):
    """The NotebookLM video and audio links of an exercise's chapter, for the buttons above the exercise."""
    return media.chapters_with_media().get(chapter.slug) if chapter else None


def _exercise_chapter(slug):
    """The featured chapter that lists this exercise, for the breadcrumb."""
    chapters = Chapter.objects.select_related('course__path').filter(course__path__owner__isnull=True)
    return next((ch for ch in chapters if slug in ch.exercises), None)


def _web_exercise_detail(request, exercise):
    """An HTML, CSS or JavaScript exercise: file tabs, live preview, console and tests, all in the browser."""
    progress = ExerciseProgress.objects.filter(user=request.user, slug=exercise.slug).first()
    starter = exercise.starter_files
    try:
        saved = json.loads(progress.code) if progress and progress.code else {}
    except ValueError:
        saved = {}
    files = {name: saved.get(name, text) if isinstance(saved, dict) else text for name, text in starter.items()}
    local = exercise.localized(get_language())
    chapter = getattr(exercise, 'chapter', None) or _exercise_chapter(exercise.slug)
    return render(request, 'learn/web_exercise.html', {
        'exercise': local,
        'chapter': chapter,
        'media': chapters_media(chapter),
        'progress': progress,
        'files': files,
        'starter_files': starter,
        'quiz': [{'question': q['question'], 'options': q['options']} for q in local.quiz],
        'tests': web_exercises.list_tests(local),
        'player': gamification.player_state(request.user),
        'tutor_history': _chat_history(request.user, exercise.slug),
        'tutor_backend': tutor.backend_label(),
        'can_run': True,
    })


def _steps_detail(request, exercise, progress, exercises, index):
    """The step player: a short video, then one small step at a time, then the quiz."""
    data = lesson_steps.localized(exercise.steps, get_language())
    tests = list_tests(exercise)
    for step in data['steps']:
        step['xp'] = lesson_steps.step_xp(step)
        if step['type'] == 'code':
            ids = lesson_steps.test_ids(step, tests)
            step['test_list'] = [t for t in tests if t['id'] in ids]
    chapter = getattr(exercise, 'chapter', None) or _exercise_chapter(exercise.slug)
    return render(request, 'learn/exercise_steps.html', {
        'exercise': exercise,
        'intro': data.get('intro') or {},
        'steps': data['steps'],
        'state': gamification.step_state(request.user, exercise.slug),
        'progress': progress,
        'code': progress.code if progress and progress.code else exercise.starter,
        'starter': exercise.starter,
        'quiz': [{'question': q['question'], 'options': q['options']} for q in exercise.quiz],
        'quiz_taken': XPEvent.objects.filter(user=request.user, key=f'quiz:{exercise.slug}').exists(),
        'next': exercises[index + 1] if index is not None and index + 1 < len(exercises) else None,
        'chapter': chapter,
        'video': media.for_chapter(chapter.slug) if chapter else None,
        'hint_cost': lesson_steps.HINT_COST,
        'can_run': _can_run(request),
        'player': gamification.player_state(request.user),
        'tutor_history': _chat_history(request.user, exercise.slug),
        'tutor_backend': tutor.backend_label(),
    })


@login_required
def exercise_detail(request, slug):
    exercise = _exercise_or_404(slug, request)
    if exercise.kind == 'web':
        return _web_exercise_detail(request, exercise)
    exercises = load_exercises()
    index = exercises.index(exercise) if exercise in exercises else None  # generated exercises stand alone
    progress = ExerciseProgress.objects.filter(user=request.user, slug=slug).first()
    if exercise.steps and request.GET.get('view') != 'full':
        return _steps_detail(request, exercise, progress, exercises, index)
    public_quiz = [{'question': q['question'], 'options': q['options']} for q in exercise.quiz]
    return render(request, 'learn/exercise.html', {
        'exercise': exercise,
        'progress': progress,
        'code': progress.code if progress and progress.code else exercise.starter,
        'starter': exercise.starter,
        'quiz': public_quiz,
        'previous': exercises[index - 1] if index else None,
        'next': exercises[index + 1] if index is not None and index + 1 < len(exercises) else None,
        'chapter': getattr(exercise, 'chapter', None),
        'media': chapters_media(getattr(exercise, 'chapter', None) or _exercise_chapter(slug)),
        'can_run': _can_run(request),
        'player': gamification.player_state(request.user),
        'rewards': gamification.exercise_rewards(exercise),
        'quiz_taken': XPEvent.objects.filter(user=request.user, key=f'quiz:{slug}').exists(),
        'tutor_history': _chat_history(request.user, slug),
        'tutor_backend': tutor.backend_label(),
        'tests': list_tests(exercise),
        'has_slides': bool(exercise.path) and _slides_path(exercise).exists(),
    })


@require_POST
def run(request, slug):
    exercise = _exercise_or_404(slug, request)
    if not _can_run(request):
        return JsonResponse({'error': 'Log in to run code.'}, status=403)
    data = json.loads(request.body or '{}')
    test_id = data.get('test')
    if exercise.kind == 'web':
        # The tests already ran in the learner's browser; this records what they reported.
        test_id = None
        code = json.dumps(web_exercises.clean_files(exercise, data.get('files')))
        result = web_exercises.score(exercise.localized(get_language()), data.get('results'))
    else:
        code = data.get('code', '')
        if test_id and test_id not in {t['id'] for t in list_tests(exercise)}:
            return JsonResponse({'error': 'Unknown test.'}, status=400)
        result = run_tests(exercise, code, test_id)
    seconds = _seconds_spent(data)
    if test_id:
        # Running one test is for checking your work: it saves the code but
        # doesn't complete the exercise or pay XP. A full run does that.
        progress, _ = ExerciseProgress.objects.get_or_create(user=request.user, slug=slug)
        progress.code = code
        progress.attempts += 1  # single-test runs count too, so the first-try bonus stays honest
        progress.save()
        log_event(request, LearningEvent.TEST_RUN, slug, seconds, test=test_id, passed=result['all_passed'])
        result['single'] = True
        return JsonResponse(result)
    result['xp'] = _record_full_run(request, exercise, code, result, seconds)
    return JsonResponse(result)


def _record_full_run(request, exercise, code, result, seconds):
    """Saves a full test run (code, best result, passed) and pays its XP. Returns the XP summary."""
    slug = exercise.slug
    progress, _ = ExerciseProgress.objects.get_or_create(user=request.user, slug=slug)
    progress.code = code
    progress.attempts += 1
    passed_before = progress.passed
    progress.tests_passed = result['passed']
    progress.tests_total = result['total']
    progress.passed = progress.passed or result['all_passed']
    progress.save()
    log_event(request, LearningEvent.RUN, slug, seconds, status=result['status'],
              passed=result['passed'], total=result['total'], all_passed=result['all_passed'], attempt=progress.attempts)
    if progress.passed and not passed_before:
        log_event(request, LearningEvent.PASSED, slug, seconds, attempts=progress.attempts,
                  solution_viewed=progress.solution_viewed)
    return gamification.reward_run(request.user, exercise, progress, result)


def _step_or_404(request, slug, n):
    exercise = _exercise_or_404(slug, request)
    steps = (exercise.steps or {}).get('steps', [])
    if not 0 <= n < len(steps):
        raise Http404('No such step')
    return exercise, steps[n]


@login_required
@require_POST
def step_done(request, slug, n):
    """Records a finished interactive step (checked in the browser) and pays its XP once."""
    exercise, step = _step_or_404(request, slug, n)
    if step['type'] == 'code':
        return JsonResponse({'error': 'Code steps are checked with Check.'}, status=400)
    data = json.loads(request.body or '{}')
    log_event(request, LearningEvent.STEP_DONE, slug, _seconds_spent(data), step=n, step_type=step['type'],
              tries=data.get('tries'))
    return JsonResponse({'xp': gamification.reward_step(request.user, exercise, n, step)})


@login_required
@require_POST
def step_hint(request, slug, n):
    """Notes that the learner opened step n's hint, which costs HINT_COST of that step's XP."""
    exercise, step = _step_or_404(request, slug, n)
    XPEvent.objects.get_or_create(user=request.user, key=f'hint:{slug}:{n}',
                                  defaults={'amount': 0, 'label': 'Hint opened', 'slug': slug})
    log_event(request, LearningEvent.HINT_OPENED, slug, step=n)
    return JsonResponse({'ok': True, 'cost': lesson_steps.HINT_COST})


@require_POST
def step_check(request, slug, n):
    """Runs the tests for a code step. All tests run (and are saved like a full run); the reply covers this step's."""
    exercise, step = _step_or_404(request, slug, n)
    if not _can_run(request):
        return JsonResponse({'error': 'Log in to run code.'}, status=403)
    if step['type'] != 'code':
        return JsonResponse({'error': 'Not a code step.'}, status=400)
    data = json.loads(request.body or '{}')
    code = str(data.get('code', ''))
    result = run_tests(exercise, code)
    wanted = lesson_steps.test_ids(step, list_tests(exercise))
    mine = [t for t in result.get('tests', []) if t['id'] in wanted]
    step_passed = bool(mine) and len(mine) == len(wanted) and all(t['outcome'] == 'passed' for t in mine)
    local = lesson_steps.localized(exercise.steps, get_language())['steps'][n]
    xp = _record_full_run(request, exercise, code, result, _seconds_spent(data))
    if step_passed:
        step_xp = gamification.reward_step(request.user, exercise, n, step)
        xp = {**step_xp, 'gained': xp['gained'] + step_xp['gained'], 'badges': xp['badges'] + step_xp['badges'],
              'level_up': xp['level_up'] or step_xp['level_up']}
    return JsonResponse({
        'status': result['status'], 'error': result.get('error', ''), 'stdout': result.get('stdout', ''),
        'tests': mine, 'step_passed': step_passed, 'all_passed': result['all_passed'],
        'help': lesson_steps.help_for(local, result, wanted), 'xp': xp,
    })


@require_POST
def run_code_selection(request, slug):
    exercise = _exercise_or_404(slug, request)
    if not _can_run(request):
        return JsonResponse({'error': 'Log in to run code.'}, status=403)
    data = json.loads(request.body or '{}')
    text = str(data.get('selection', ''))
    if not text.strip():
        return JsonResponse({'error': 'Select some code to run first.'}, status=400)
    try:
        start_line, end_line = int(data.get('start_line', 1)), int(data.get('end_line', 1))
    except (TypeError, ValueError):
        return JsonResponse({'error': 'Invalid line numbers.'}, status=400)
    result = run_selection(exercise, str(data.get('code', '')), text, start_line, end_line)
    log_event(request, LearningEvent.SELECTION_RUN, slug, _seconds_spent(data), status=result['status'])
    return JsonResponse(result)


def _slides_path(exercise):
    return FilePath(settings.BASE_DIR) / 'materials' / 'out' / 'pdf' / f'{exercise.path.name}.pdf'


@login_required
def slides(request, slug):
    """The exercise's slide deck as a PDF (built by materials/export_pdfs.py)."""
    path = _slides_path(_exercise_or_404(slug, request))
    if not path.exists():
        raise Http404('No slides for this exercise yet')
    return FileResponse(path.open('rb'), content_type='application/pdf', filename=path.name)


@login_required
@require_POST
def quiz(request, slug):
    exercise = _exercise_or_404(slug, request)
    data = json.loads(request.body or '{}')
    answers = data.get('answers', [])
    results = []
    for i, question in enumerate(exercise.quiz):
        chosen = answers[i] if i < len(answers) else None
        results.append({
            'correct': chosen == question['answer'],
            'answer': question['answer'],
            'explanation': question.get('explanation', ''),
        })
    correct = sum(r['correct'] for r in results)
    progress, _ = ExerciseProgress.objects.get_or_create(user=request.user, slug=slug)
    progress.quiz_correct = max(correct, progress.quiz_correct or 0)
    progress.quiz_total = len(results)
    progress.save()
    log_event(request, LearningEvent.QUIZ, slug, _seconds_spent(data), correct=correct, total=len(results))
    xp = gamification.reward_quiz(request.user, exercise, correct, len(results))
    return JsonResponse({'results': results, 'correct': correct, 'total': len(results), 'xp': xp})


@login_required
@require_POST
def solution(request, slug):
    exercise = _exercise_or_404(slug, request)
    progress, _ = ExerciseProgress.objects.get_or_create(user=request.user, slug=slug)
    if not progress.passed and not progress.solution_viewed:
        # Peeking before passing forfeits this exercise's no-peek bonus.
        progress.solution_viewed = True
        progress.save(update_fields=['solution_viewed', 'updated_at'])
    try:
        data = json.loads(request.body or '{}')
    except ValueError:
        data = {}
    log_event(request, LearningEvent.SOLUTION_VIEWED, slug, _seconds_spent(data), passed=progress.passed)
    if exercise.kind == 'web':
        return JsonResponse({'files': exercise.solution_files})
    return JsonResponse({'solution': exercise.solution})


def _chat_history(user, topic):
    return [{'role': m.role, 'text': m.display} for m in TutorMessage.objects.filter(user=user, topic=topic)]


def _topic_target(request, topic):
    """What a tutor topic refers to: (exercise, chapter), both None for the general tutor."""
    if topic in (tutor.GENERAL_TOPIC, tutor.FLASHCARD_TOPIC):
        return None, None
    if tutor.project_id(topic) is not None:
        _project_or_404(request, tutor.project_id(topic))
        return None, None
    if lab.lab_id(topic) is not None:
        _lab_or_404(request, lab.lab_id(topic))
        return None, None
    chapter_id = tutor.chapter_id(topic)
    if chapter_id is not None:
        chapter = get_object_or_404(Chapter.objects.select_related('course__path'), id=chapter_id,
                                    course__path__in=_visible_paths(request.user))
        if not chapter.content:
            raise Http404('This chapter has no lesson yet')
        return None, chapter
    return _exercise_or_404(topic, request), None


@login_required
def tutor_page(request):
    return render(request, 'learn/tutor.html', {
        'player': gamification.player_state(request.user),
        'tutor_history': _chat_history(request.user, tutor.GENERAL_TOPIC),
        'tutor_backend': tutor.backend_label(),
        'can_run': _can_run(request),
    })


@require_POST
def tutor_ask(request, topic):
    if not _can_run(request):
        return JsonResponse({'error': 'Log in to use the tutor.'}, status=403)
    exercise, chapter = _topic_target(request, topic)
    data = json.loads(request.body or '{}')
    question = str(data.get('question', '')).strip()[:tutor.MAX_QUESTION_CHARS]
    if not question:
        return JsonResponse({'error': 'Ask a question first.'}, status=400)

    progress = ExerciseProgress.objects.filter(user=request.user, slug=topic).first() if exercise else None
    if topic == tutor.FLASHCARD_TOPIC:
        review = CardReview.objects.filter(user=request.user, id=data.get('review') or 0).select_related(
            'card__chapter').first()
        turn = tutor.build_card_turn(question, review.card, data.get('code'), data.get('output'),
                                     bool(data.get('revealed'))) if review else question
    elif lab.lab_id(topic) is not None:
        turn = lab.build_turn(question, data.get('files'), data.get('output'), tutor.MAX_CODE_CHARS)
    else:
        turn = tutor.build_learner_turn(
            question, exercise=exercise, code=data.get('code'), result=data.get('result'), progress=progress,
        )
    history = list(TutorMessage.objects.filter(user=request.user, topic=topic).order_by('-created_at', '-id')[:tutor.MAX_HISTORY])[::-1]
    while history and history[0].role != 'user':  # the conversation must start with the learner
        history.pop(0)
    messages = [{'role': m.role, 'content': m.content, 'display': m.display} for m in history]
    messages.append({'role': 'user', 'content': turn})
    project = _project_or_404(request, tutor.project_id(topic)) if tutor.project_id(topic) is not None else None
    lab_project = _lab_or_404(request, lab.lab_id(topic)) if lab.lab_id(topic) is not None else None
    system = tutor.build_system(exercise, chapter, flashcards=topic == tutor.FLASHCARD_TOPIC, project=project,
                                learner=request.user, lab_project=lab_project)
    user = request.user
    if exercise:
        log_event(request, LearningEvent.HINT, topic, _seconds_spent(data))
    elif chapter:
        log_event(request, LearningEvent.HINT, chapter.slug, _seconds_spent(data), chapter=True)

    def events():
        # One JSON object per line: {"type": "text" | "done" | "error", ...}
        chunks, final = [], None
        try:
            for kind, value in tutor.stream_reply(system, messages):
                if kind == 'text':
                    chunks.append(value)
                    yield json.dumps({'type': 'text', 'text': value}) + '\n'
                elif kind == 'notice':  # e.g. "Gemini answered instead"
                    yield json.dumps({'type': 'notice', 'text': value}) + '\n'
                else:
                    final = value
        except Exception as exc:  # any SDK or network failure becomes a chat message
            yield json.dumps({'type': 'error', 'error': tutor.friendly_error(exc)}) + '\n'
            return

        if final is None:
            yield json.dumps({'type': 'error', 'error': 'The answer stopped unexpectedly. Please try again.'}) + '\n'
            return
        if final.stop_reason == 'refusal':
            yield json.dumps({'type': 'error', 'discard': True,
                              'error': "The tutor can't help with that request. Try rephrasing your question."}) + '\n'
            return
        answer = ''.join(chunks)
        if final.stop_reason == 'max_tokens':
            answer += '\n\n*(The answer was cut off because it got too long. Ask me to continue.)*'
        TutorMessage.objects.create(user=user, topic=topic, role='user', content=turn, display=question)
        TutorMessage.objects.create(user=user, topic=topic, role='assistant', content=answer, display=answer)
        yield json.dumps({'type': 'done', 'text': answer}) + '\n'

    response = StreamingHttpResponse(events(), content_type='application/x-ndjson')
    response['Cache-Control'] = 'no-cache'
    return response


@login_required
@require_POST
def tutor_clear(request, topic):
    _topic_target(request, topic)
    TutorMessage.objects.filter(user=request.user, topic=topic).delete()
    return JsonResponse({'cleared': True})


@login_required
def notebook_page(request):
    progress = {p.slug: p for p in ExerciseProgress.objects.filter(user=request.user)}
    entries = {e.slug: e for e in NotebookEntry.objects.filter(user=request.user)}
    pages, data = [], []
    for exercise in load_exercises():
        p = progress.get(exercise.slug)
        entry = entries.get(exercise.slug)
        passed = bool(p and p.passed)
        pages.append({'exercise': exercise, 'passed': passed})
        data.append({
            'slug': exercise.slug,
            'number': exercise.number,
            'title': exercise.title,
            'url': reverse('learn:exercise', args=[exercise.slug]),
            'generate_url': reverse('learn:notebook_generate', args=[exercise.slug]),
            'passed': passed,
            'code': p.code if passed else '',
            'tools': notebook.lesson_tools(exercise),
            'data': entry.data if entry else None,
            'updated': date_format(timezone.localtime(entry.updated_at), 'M j, H:i') if entry else '',
        })
    return render(request, 'learn/notebook.html', {
        'pages': pages,
        'notebook_data': data,
        'passed_count': sum(1 for page in pages if page['passed']),
        'player': gamification.player_state(request.user),
        'can_run': _can_run(request),
    })


@require_POST
def notebook_generate(request, slug):
    exercise = _exercise_or_404(slug, request)
    if not _can_run(request):
        return JsonResponse({'error': 'Log in to use the notebook.'}, status=403)
    if not ExerciseProgress.objects.filter(user=request.user, slug=slug, passed=True).exists():
        return JsonResponse({'error': 'Pass this exercise first, then it can go in your notebook.'}, status=400)
    try:
        page = notebook.generate_page(request.user, exercise)
    except Exception as exc:  # SDK, CLI or JSON problems all become a readable message
        return JsonResponse({'error': tutor.friendly_error(exc)}, status=502)
    entry, _ = NotebookEntry.objects.update_or_create(user=request.user, slug=slug, defaults={'data': page})
    return JsonResponse({'page': entry.data})
