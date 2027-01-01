import secrets

from django.conf import settings
from django.db import models
from django.utils import timezone


def _owner():
    return models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='+')


class ExerciseProgress(models.Model):
    """One learner's work on one exercise."""

    user = _owner()
    slug = models.SlugField()
    code = models.TextField(blank=True)
    passed = models.BooleanField(default=False)
    tests_passed = models.PositiveIntegerField(default=0)
    tests_total = models.PositiveIntegerField(default=0)
    attempts = models.PositiveIntegerField(default=0)
    quiz_correct = models.PositiveIntegerField(null=True, blank=True)
    quiz_total = models.PositiveIntegerField(null=True, blank=True)
    solution_viewed = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'slug'], name='unique_progress_per_user')]

    def __str__(self):
        return f'{self.slug} ({"passed" if self.passed else "in progress"})'


class XPEvent(models.Model):
    """A ledger of XP rewards. `key` is unique per learner, so every reward is paid once."""

    user = _owner()
    key = models.CharField(max_length=120)  # e.g. "pass:models", "daily:2026-09-25"
    slug = models.SlugField(blank=True)
    label = models.CharField(max_length=120)
    amount = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [models.UniqueConstraint(fields=['user', 'key'], name='unique_xp_key_per_user')]

    def __str__(self):
        return f'+{self.amount} {self.label}'


class TutorMessage(models.Model):
    """One turn of a tutor conversation. `topic` is an exercise slug or "general"."""

    ROLE_CHOICES = [('user', 'Learner'), ('assistant', 'Tutor')]

    user = _owner()
    topic = models.SlugField()
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()   # exactly what was sent to / returned by the model
    display = models.TextField()   # what the chat shows (the question without the code context)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']

    def __str__(self):
        return f'{self.topic} {self.role}: {self.display[:40]}'


class NotebookEntry(models.Model):
    """An AI-written study-journal page for one passed exercise."""

    user = _owner()
    slug = models.SlugField()
    data = models.JSONField()  # summary, tools, use_case, difficulties, takeaways, next_step
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'slug'], name='unique_notebook_per_user')]

    def __str__(self):
        return f'Notebook: {self.slug}'


def new_invite_code():
    return secrets.token_hex(4).upper()  # e.g. "3F9A0C1B"


class InviteCode(models.Model):
    """Sign-up needs one of these, so only people you invite can make an account."""

    code = models.CharField(max_length=40, unique=True, default=new_invite_code)
    note = models.CharField(max_length=120, blank=True, help_text='Who it is for, e.g. "Cohort 1".')
    max_uses = models.PositiveIntegerField(default=1)
    uses = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def is_usable(self):
        expired = self.expires_at is not None and self.expires_at <= timezone.now()
        return self.active and not expired and self.uses < self.max_uses

    def __str__(self):
        return f'{self.code} ({self.uses}/{self.max_uses} used)'


class LearningEvent(models.Model):
    """One row per learner action, for the home page numbers and for reviewing the course map."""

    RUN = 'run'                   # full grader run (data: passed, total, all_passed)
    TEST_RUN = 'test_run'         # one grader test
    SELECTION_RUN = 'selection_run'
    PASSED = 'passed'             # first time an exercise passes
    QUIZ = 'quiz'
    HINT = 'hint'                 # asked the tutor about an exercise
    SOLUTION_VIEWED = 'solution_viewed'
    LESSON_FINISHED = 'lesson_finished'
    CHAPTER_SKIPPED = 'chapter_skipped'
    PATH_SKIPPED = 'path_skipped'  # ticked "I already know this" on a prerequisite (data: skipped)
    PATH_CHOSEN = 'path_chosen'
    PLACEMENT = 'placement'           # took a placement test (data: correct, total, tasks_passed, tasks_total, passed)
    PATH_GENERATED = 'path_generated'  # generated a skill path with AI (data: skill, level, hours_per_week)
    CARDS_ADDED = 'cards_added'        # added a chapter's flashcards to the review queue (data: cards, written)
    CARD_REVIEWED = 'card_reviewed'    # answered one flashcard (data: rating, box)
    PROJECT_SRS = 'project_srs'        # wrote or read an SRS for their own project (data: source, gaps)
    STEP_DONE = 'step_done'            # finished an interactive lesson step (data: step, step_type, tries)
    HINT_OPENED = 'hint_opened'        # opened a step's hint, which costs XP (data: step)
    KIND_CHOICES = [
        (RUN, 'Ran the tests'),
        (TEST_RUN, 'Ran one test'),
        (SELECTION_RUN, 'Ran selected code'),
        (PASSED, 'Passed an exercise'),
        (QUIZ, 'Took a quiz'),
        (HINT, 'Asked the tutor'),
        (SOLUTION_VIEWED, 'Opened the solution'),
        (LESSON_FINISHED, 'Finished a lesson'),
        (CHAPTER_SKIPPED, 'Skipped a chapter'),
        (PATH_SKIPPED, 'Skipped a prerequisite'),
        (PATH_CHOSEN, 'Chose a job path'),
        (PLACEMENT, 'Took a placement test'),
        (PATH_GENERATED, 'Generated a skill path'),
        (CARDS_ADDED, 'Added flashcards'),
        (CARD_REVIEWED, 'Reviewed a flashcard'),
        (PROJECT_SRS, 'Set up their own project'),
        (STEP_DONE, 'Finished a lesson step'),
        (HINT_OPENED, 'Opened a step hint'),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='learning_events')
    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    slug = models.SlugField(blank=True)  # the exercise, lesson or chapter
    seconds_spent = models.PositiveIntegerField(null=True, blank=True)  # time on the page before this action
    data = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['user', 'created_at'])]

    def __str__(self):
        return f'{self.user} {self.kind} {self.slug}'


# The catalog: job paths are made of skill paths, skill paths of courses, courses of chapters.
# It is loaded from learn/catalog.json with `python manage.py load_catalog`.

class Path(models.Model):
    JOB = 'job'
    SKILL = 'skill'
    KIND_CHOICES = [(JOB, 'Job path'), (SKILL, 'Skill path')]

    slug = models.SlugField(unique=True)
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    title = models.CharField(max_length=200)
    summary = models.TextField(blank=True)
    level = models.CharField(max_length=20, blank=True)
    hours = models.PositiveSmallIntegerField(default=0)
    order = models.PositiveSmallIntegerField(default=0)
    project = models.JSONField(default=dict, blank=True)         # skill path project: title, brief, skills_used
    capstone = models.JSONField(default=dict, blank=True)        # job path capstone: title, brief, milestones, exercises
    placement_test = models.JSONField(default=dict, blank=True)  # prerequisites only
    # Skill paths a learner generated with AI belong to them; catalog paths have no owner.
    ai_generated = models.BooleanField(default=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True,
                              related_name='generated_paths')
    request = models.JSONField(default=dict, blank=True)  # what the learner asked for: skill, level, hours_per_week
    created_at = models.DateTimeField(null=True, blank=True, auto_now_add=True)

    class Meta:
        ordering = ['kind', 'order', 'id']

    def __str__(self):
        return self.title


class PathStep(models.Model):
    """One skill path inside a job path, in order. Prerequisites can be skipped."""

    job = models.ForeignKey(Path, on_delete=models.CASCADE, related_name='steps')
    skill = models.ForeignKey(Path, on_delete=models.CASCADE, related_name='in_jobs')
    order = models.PositiveSmallIntegerField()
    prerequisite = models.BooleanField(default=False)

    class Meta:
        ordering = ['order']

    def __str__(self):
        return f'{self.job} > {self.skill}'


class Course(models.Model):
    path = models.ForeignKey(Path, on_delete=models.CASCADE, related_name='courses')
    order = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=200)
    hours = models.PositiveSmallIntegerField(default=0)
    language = models.CharField(max_length=20, blank=True)

    class Meta:
        ordering = ['order']

    def __str__(self):
        return self.title


class Chapter(models.Model):
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='chapters')
    order = models.PositiveSmallIntegerField()
    slug = models.SlugField(unique=True)
    title = models.CharField(max_length=200)
    learning_goal = models.TextField(blank=True)
    exercise_idea = models.TextField(blank=True)
    exercises = models.JSONField(default=list, blank=True)  # slugs of exercises in learn/content/
    # Generated chapters carry their own lesson (Markdown), quiz and slides instead of exercises.
    content = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['order']

    def __str__(self):
        return self.title


class PathChoice(models.Model):
    """The job path a learner picked. The latest one is their current path."""

    user = _owner()
    path = models.ForeignKey(Path, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


class SkippedPath(models.Model):
    """A prerequisite the learner said they already know."""

    user = _owner()
    path = models.ForeignKey(Path, on_delete=models.CASCADE, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'path'], name='unique_skip_per_user')]


class ChapterProgress(models.Model):
    """A learner's quiz result on a generated chapter. Passing the quiz finishes the chapter."""

    user = _owner()
    chapter = models.ForeignKey(Chapter, on_delete=models.CASCADE, related_name='+')
    quiz_correct = models.PositiveIntegerField(default=0)
    quiz_total = models.PositiveIntegerField(default=0)
    done = models.BooleanField(default=False)
    notes = models.JSONField(default=dict, blank=True)  # what the learner wrote: {'explain': ..., 'spec': ...}
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'chapter'], name='unique_chapter_progress_per_user')]


class PlacementAttempt(models.Model):
    """One go at a prerequisite's placement test. The latest attempt decides which chapters are skipped."""

    user = _owner()
    path = models.ForeignKey(Path, on_delete=models.CASCADE, related_name='+')
    correct = models.PositiveIntegerField()        # multiple-choice questions answered right
    total = models.PositiveIntegerField()
    tasks_passed = models.PositiveIntegerField(default=0)  # coding tasks whose tests all pass
    tasks_total = models.PositiveIntegerField(default=0)
    passed = models.BooleanField(default=False)
    skipped_chapters = models.JSONField(default=list, blank=True)  # chapter slugs proven known
    answers = models.JSONField(default=dict, blank=True)           # {"mcq": {...}, "code": {...}}
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'{self.user} {self.path} {self.correct}/{self.total}'


class Flashcard(models.Model):
    """One card of a chapter's deck. Written once per chapter and shared by every learner who adds it."""

    AI = 'ai'      # written by the AI from the chapter
    QUIZ = 'quiz'  # made from the chapter's quiz when no AI was reachable
    SOURCE_CHOICES = [(AI, 'Written by AI'), (QUIZ, 'From the quiz')]

    OUTPUT = 'output'      # "what does this print?"
    COMPLETE = 'complete'  # fill the ____ so the code works
    CONCEPT = 'concept'    # a key idea, no code to run
    KIND_CHOICES = [(OUTPUT, 'Predict the output'), (COMPLETE, 'Complete the code'), (CONCEPT, 'Key concept')]

    chapter = models.ForeignKey(Chapter, on_delete=models.CASCADE, related_name='flashcards')
    order = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=CONCEPT)
    language = models.CharField(max_length=20, blank=True)  # python, javascript, html, css, sql...
    front = models.TextField()              # the question
    code = models.TextField(blank=True)     # the code the card is about; COMPLETE cards have a ____ blank
    solution = models.TextField(blank=True)  # COMPLETE cards: the code with the blank filled in
    expected = models.TextField(blank=True)  # what the code (or solution) prints; checked by running it for Python
    back = models.TextField()               # the explanation
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default=AI)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['chapter', 'order']

    def __str__(self):
        return self.front[:60]


class CardReview(models.Model):
    """Where one card is in one learner's schedule. Right answers move it to a later box, wrong ones back to the start."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='card_reviews')
    card = models.ForeignKey(Flashcard, on_delete=models.CASCADE, related_name='reviews')
    box = models.PositiveSmallIntegerField(default=0)  # index into flashcards.BOX_DAYS
    due_at = models.DateTimeField()
    reviews = models.PositiveIntegerField(default=0)
    lapses = models.PositiveIntegerField(default=0)    # times answered "Again" after being learned
    last_reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['due_at', 'id']
        constraints = [models.UniqueConstraint(fields=['user', 'card'], name='one_review_per_card')]
        indexes = [models.Index(fields=['user', 'due_at'])]

    def __str__(self):
        return f'{self.user} · {self.card}'


class Project(models.Model):
    """A learner's own project: its SRS (requirements) and the milestone walkthrough made from it."""

    DESCRIBED = 'described'  # the learner described it and the AI wrote the SRS
    UPLOADED = 'uploaded'    # the learner uploaded an SRS and the AI mapped it into the same shape
    SOURCE_CHOICES = [(DESCRIBED, 'Described'), (UPLOADED, 'Uploaded SRS')]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='learner_projects')
    title = models.CharField(max_length=120)
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES)
    brief = models.JSONField(default=dict, blank=True)  # what the learner wrote, or the uploaded file's name
    srs = models.JSONField(default=dict)                # see learn/projects.py for the shape
    done = models.JSONField(default=list, blank=True)   # ids of ticked milestone tasks, like "m2-t1"
    claims = models.JSONField(default=dict, blank=True)  # task id -> id of the teammate doing it
    join_code = models.CharField(max_length=8, blank=True, db_index=True)  # teammates join with it
    repo_url = models.URLField(blank=True)  # where the team keeps the code, shown on portfolios
    language = models.CharField(max_length=5, default='en')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']

    def __str__(self):
        return f'{self.user} · {self.title}'


class ProjectMember(models.Model):
    """A teammate on someone's project: they see the same SRS and ticks and can take tasks."""

    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='members')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='team_projects')
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['joined_at', 'id']
        constraints = [models.UniqueConstraint(fields=['project', 'user'], name='one_membership_per_project')]

    def __str__(self):
        return f'{self.user} on {self.project}'


class LabProject(models.Model):
    """A learner's own playground project in the Lab: a few files of one kind (see learn/lab.py)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lab_projects')
    title = models.CharField(max_length=80)
    kind = models.CharField(max_length=10)       # a key of lab.KINDS: web, react, tailwind or python
    idea = models.TextField(blank=True)          # what the learner wants to build, for the tutor
    files = models.JSONField(default=dict)       # file name -> text
    github_repo = models.URLField(blank=True)    # the repo it was last pushed to (learn/github.py)
    pushed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']

    def __str__(self):
        return f'{self.user} · {self.title}'


class Portfolio(models.Model):
    """A learner's public page (learn/portfolio.py): what they finished and built. Private until they publish it."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='portfolio')
    handle = models.SlugField(max_length=40, unique=True)  # the page lives at /p/<handle>/
    public = models.BooleanField(default=False)
    name = models.CharField(max_length=80, blank=True)
    headline = models.CharField(max_length=120, blank=True)
    about = models.TextField(blank=True)
    github = models.CharField(max_length=39, blank=True)  # a GitHub username
    website = models.URLField(blank=True)
    show_stats = models.BooleanField(default=True)
    project_ids = models.JSONField(default=list, blank=True)  # learn.Project ids to show (owned or joined)
    lab_ids = models.JSONField(default=list, blank=True)      # LabProject ids to show
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.handle} ({"public" if self.public else "private"})'


class GitHubAccount(models.Model):
    """A learner's GitHub sign-in, used to push Lab projects to their own repos (learn/github.py)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='github_account')
    login = models.CharField(max_length=39)
    token = models.CharField(max_length=255)  # OAuth token with the public_repo scope; never shown anywhere
    connected_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'{self.user} as {self.login}'


class ChapterMedia(models.Model):
    """NotebookLM video and audio overviews for a chapter, added in admin.

    Keyed by the chapter's slug, not a foreign key: `load_catalog` rebuilds chapters,
    and the links must survive that.
    """

    chapter_slug = models.SlugField(unique=True)
    video_url = models.URLField(blank=True, help_text='YouTube (unlisted is fine) or a Google Drive share link.')
    audio_url = models.URLField(blank=True, help_text='Google Drive share link, or a direct .mp3/.m4a/.wav link.')
    note = models.CharField(max_length=200, blank=True, help_text='Optional line shown with the media.')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name_plural = 'chapter media'

    def __str__(self):
        return self.chapter_slug


class SnowflakeRun(models.Model):
    """One script sent to the real Snowflake account (learn/snowflake.py), for the daily limit."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='snowflake_runs')
    chars = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    def __str__(self):
        return f'{self.user} at {self.created_at:%Y-%m-%d %H:%M}'
