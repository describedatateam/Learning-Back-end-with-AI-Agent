"""Install Describe on a phone and keep studying offline (a Progressive Web App).

- /manifest.webmanifest lets Chrome, Safari and the Android app install the site.
- /sw.js is the service worker (learn/static/learn/js/sw.js with this file's
  values filled in). It keeps the pages a learner opens, saves whole paths on
  request ("Save for offline"), and holds answers given offline until the phone
  is back online.
- /offline/ is the page shown for a page that was never saved.
- /.well-known/assetlinks.json proves to Android that the Describe app (the
  android/ folder) belongs to this site, so the app opens it full screen.
"""
import hashlib
import json
from functools import lru_cache

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache

from . import flashcards, generated_exercises, sql_practice
from .exercises import get_exercise
from .models import CardReview, Chapter, Path

ANDROID_PACKAGE = 'app.describe.learn'

# Files every page needs; the service worker stores them when it installs.
CORE_STATIC = [
    'learn/css/tokens.css', 'learn/css/app.css', 'learn/icons.svg', 'learn/favicon.svg',
    'learn/js/offline.js', 'learn/js/web-runner.js', 'learn/js/editor-tools.js',
    'learn/fonts/inter-latin-wght-normal.woff2', 'learn/fonts/readex-pro-latin-wght-normal.woff2',
    'learn/fonts/ibm-plex-sans-arabic-arabic-400-normal.woff2',
    'learn/fonts/ibm-plex-sans-arabic-arabic-600-normal.woff2',
    'learn/fonts/ibm-plex-sans-arabic-arabic-700-normal.woff2',
    'learn/pwa/icon-192.png',
]
# Libraries a saved path may need, by what uses them.
VENDOR = {
    'mermaid': ['learn/vendor/mermaid-11.4.1.min.js'],
    'react': ['learn/vendor/react-18.3.1.min.js', 'learn/vendor/react-dom-18.3.1.min.js',
              'learn/vendor/babel-standalone-7.26.4.min.js'],
    'tailwind': ['learn/vendor/tailwindcss-browser-4.0.17.js'],
    'sql': ['learn/js/sql-practice.js', 'learn/js/sql-worker.js',
            'learn/vendor/sql-wasm-1.17.0.js', 'learn/vendor/sql-wasm-1.17.0.wasm'],
}


@lru_cache(maxsize=1)
def _version():
    """Changes whenever the worker or a core file changes, so phones fetch the new copies."""
    digest = hashlib.sha256()
    for name in ['learn/js/sw.js', *CORE_STATIC]:
        found = finders.find(name)
        if found:
            with open(found, 'rb') as handle:
                digest.update(handle.read())
    return digest.hexdigest()[:12]


@never_cache
def service_worker(request):
    with open(finders.find('learn/js/sw.js'), encoding='utf-8') as handle:
        code = handle.read()
    values = {
        '__VERSION__': _version(),
        '__PRECACHE__': json.dumps([static(name) for name in CORE_STATIC] + [reverse('offline')]),
        '__OFFLINE_URL__': reverse('offline'),
        '__STATIC_URL__': settings.STATIC_URL if settings.STATIC_URL.startswith('/') else '/' + settings.STATIC_URL,
        '__DECK_URL__': reverse('learn:flashcards_offline'),
    }
    for key, value in values.items():
        code = code.replace(key, value)
    response = HttpResponse(code, content_type='text/javascript; charset=utf-8')
    response['Service-Worker-Allowed'] = '/'
    return response


def manifest(request):
    data = {
        'id': '/',
        'name': 'Describe Learn',
        'short_name': 'Describe',
        'description': _('Learn to code with job and skill paths, practice and an AI tutor.'),
        'start_url': '/?source=app',
        'scope': '/',
        'display': 'standalone',
        'orientation': 'any',
        'background_color': '#092052',
        'theme_color': '#092052',
        'lang': request.LANGUAGE_CODE,
        'dir': 'rtl' if request.LANGUAGE_CODE == 'ar' else 'ltr',
        'categories': ['education'],
        'icons': [
            {'src': static('learn/pwa/icon-192.png'), 'sizes': '192x192', 'type': 'image/png', 'purpose': 'any'},
            {'src': static('learn/pwa/icon-512.png'), 'sizes': '512x512', 'type': 'image/png', 'purpose': 'any'},
            {'src': static('learn/pwa/maskable-512.png'), 'sizes': '512x512', 'type': 'image/png',
             'purpose': 'maskable'},
        ],
    }
    return HttpResponse(json.dumps(data, ensure_ascii=False), content_type='application/manifest+json')


def offline(request):
    """Shown for a page that isn't saved on this phone, and after answers were kept to send later."""
    return render(request, 'learn/offline.html')


def assetlinks(request):
    """Digital Asset Links: lets the Android app open this site without a browser bar.

    ANDROID_CERT_SHA256 is the SHA-256 fingerprint of the key that signs the app
    (comma-separated if there is more than one, such as a Google Play key).
    """
    fingerprints = [f.strip().upper() for f in settings.ANDROID_CERT_SHA256.split(',') if f.strip()]
    data = [{
        'relation': ['delegate_permission/common.handle_all_urls'],
        'target': {'namespace': 'android_app', 'package_name': ANDROID_PACKAGE,
                   'sha256_cert_fingerprints': fingerprints},
    }] if fingerprints else []
    return JsonResponse(data, safe=False)


def _skill_pages(path, exercises, assets):
    pages = [reverse('learn:path', args=[path.slug])]
    for chapter in Chapter.objects.filter(course__path=path).order_by('course__order', 'order'):
        if chapter.content:
            pages.append(reverse('learn:chapter', args=[path.slug, chapter.slug]))
            assets.add('mermaid')
            if chapter.content.get('exercise'):
                exercises.append(generated_exercises.slug_for(chapter))
            if chapter.content.get('check_ai'):
                exercises.append(generated_exercises.slug_for(chapter, 'check_ai'))
            for sql in sql_practice.for_chapter(chapter.slug) if path.slug == 'snowflake-data-engineering' else []:
                pages.append(reverse('learn:sql_exercise', args=[sql['slug']]))
                assets.add('sql')
        exercises.extend(chapter.exercises or [])
    if path.courses.filter(language='sql').exists():  # SQL paths practise in the SQL box, which runs offline
        pages.append(reverse('learn:sql'))
        assets.add('sql')
    return pages


@login_required
def offline_bundle(request, slug):
    """The pages and files to save so a whole path can be studied without internet."""
    from .views import _visible_paths

    path = get_object_or_404(_visible_paths(request.user), slug=slug)
    exercises, assets = [], set()
    pages = [reverse('home'), reverse('learn:catalog'), reverse('learn:flashcards_offline')]
    skills = [step.skill for step in path.steps.select_related('skill')] if path.kind == Path.JOB else []
    if skills:
        pages.append(reverse('learn:path', args=[path.slug]))
    for skill in skills or [path]:
        pages += _skill_pages(skill, exercises, assets)
    for slug_ in dict.fromkeys(exercises):
        exercise = get_exercise(slug_)
        if not exercise:
            continue
        pages.append(reverse('learn:exercise', args=[slug_]))
        if getattr(exercise, 'kind', '') == 'web':
            for lib in getattr(exercise, 'libs', ()) or ():
                assets.add(lib)
    files = [static(name) for key in sorted(assets) for name in VENDOR.get(key, [])]
    return JsonResponse({'pages': list(dict.fromkeys(pages)), 'assets': files, 'title': path.title})


@login_required
def flashcards_offline(request):
    """Every card in the learner's decks on one page, so they can be reviewed without internet.

    Ratings go to the normal review address; offline, the service worker keeps
    them and sends them later. The server applies a rating only to a card that is
    due by then, so practising ahead never pushes a card too far.
    """
    reviews = CardReview.objects.filter(user=request.user).select_related('card__chapter').order_by('due_at')
    cards = [{
        'review': review.id,
        'deck': review.card.chapter.title,
        'front': flashcards.card_html(review.card.front),
        'back': flashcards.card_html(review.card.back),
        'code': review.card.code,
        'solution': review.card.solution,
        'expected': review.card.expected,
        'language': review.card.language,
        'due': review.due_at.isoformat(),
        'dir': 'rtl' if flashcards.chapter_language(review.card.chapter) == 'ar' else 'ltr',
    } for review in reviews]
    return render(request, 'learn/flashcards_offline.html', {'cards': cards, 'generated': timezone.now().isoformat()})
