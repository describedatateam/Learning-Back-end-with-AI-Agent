"""Run SQL on a real Snowflake account, for the owner of this site only.

The free SQL box (sql_practice.py) runs everyday Snowflake SQL in the browser. Some
commands only exist on Snowflake itself: warehouses, stages, COPY INTO, tasks, Time
Travel. This module lets the people named in SNOWFLAKE_USERS (and superusers) send a
script to the site owner's own Snowflake account instead.

Snowflake's terms make a trial "for its own benefit on an evaluation basis" and bar
making the service available to others, so it is off for learners. Learners keep the
free browser box.

How a run travels, so that no Snowflake key ever sits on this server:

  1. The page asks this site for a ticket (views.snowflake_ticket). We check the
     person may use it and is under the daily limit, count the run, and sign a
     ticket that names the exact script and expires in a minute.
  2. The page sends the script and the ticket to a small Cloudflare Worker
     (snowflake-relay/worker.js). It checks the signature with the shared secret,
     adds the Snowflake token it keeps as its own secret, calls Snowflake's SQL API
     and sends back the rows.

The browser talks to the Worker directly, so this works even on hosts (like free
PythonAnywhere) that can only reach an approved list of websites.

Settings (.env), all needed for the button to show:
  SNOWFLAKE_RELAY_URL     the Worker's https address
  SNOWFLAKE_RELAY_SECRET  a long random string, the same one stored in the Worker
Optional:
  SNOWFLAKE_USERS         comma-separated usernames allowed besides superusers
  SNOWFLAKE_DAILY_RUNS    runs per person per day (default 30)

Cost safety lives in Snowflake too (SNOWFLAKE_SETUP.md): an extra-small warehouse that
suspends after 60 seconds idle, a 60-second statement limit, and a monthly credit cap.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from django.utils import timezone

MAX_CHARS = 20000
TICKET_SECONDS = 60
DEFAULT_DAILY_RUNS = 30


def _setting(name, default=''):
    return os.environ.get(name, default).strip()


def relay_url():
    return _setting('SNOWFLAKE_RELAY_URL').rstrip('/')


def _secret():
    return _setting('SNOWFLAKE_RELAY_SECRET')


def configured():
    return bool(relay_url().startswith('https://') and len(_secret()) >= 32)


def daily_runs():
    try:
        return max(0, int(_setting('SNOWFLAKE_DAILY_RUNS', str(DEFAULT_DAILY_RUNS))))
    except ValueError:
        return DEFAULT_DAILY_RUNS


def allowed(user):
    """Only the site owner and the people they list: never every learner."""
    if not configured() or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser:
        return True
    names = {n.strip().lower() for n in _setting('SNOWFLAKE_USERS').split(',') if n.strip()}
    return user.get_username().lower() in names


def _today_start():
    return timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)


def runs_left(user):
    from .models import SnowflakeRun
    used = SnowflakeRun.objects.filter(user=user, created_at__gte=_today_start()).count()
    return max(0, daily_runs() - used)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def sign(payload, secret=None):
    """payload -> 'body.signature', both base64url; the Worker checks it the same way."""
    body = _b64(json.dumps(payload, separators=(',', ':')).encode())
    mac = hmac.new((secret or _secret()).encode(), body.encode(), hashlib.sha256).digest()
    return f'{body}.{_b64(mac)}'


def sql_hash(sql):
    return hashlib.sha256(sql.encode()).hexdigest()


class Refused(Exception):
    """A run we will not send, with a message for the page."""


def ticket(user, sql):
    """Count one run and return what the page needs to send it to the Worker."""
    from .models import SnowflakeRun
    if not allowed(user):
        raise Refused('Running on Snowflake is not turned on for your account.')
    if not sql.strip():
        raise Refused('Write some SQL first.')
    if len(sql) > MAX_CHARS:
        raise Refused(f'That script is too long for one run (over {MAX_CHARS} characters).')
    left = runs_left(user)
    if left <= 0:
        raise Refused(f"You've used today's {daily_runs()} Snowflake runs. They come back tomorrow.")
    SnowflakeRun.objects.create(user=user, chars=len(sql))
    payload = {'u': user.pk, 'h': sql_hash(sql), 'exp': int(time.time()) + TICKET_SECONDS, 'n': secrets.token_hex(8)}
    return {'url': f'{relay_url()}/run', 'ticket': sign(payload), 'left': left - 1}


# Practice data: the same tables as the browser box, made on Snowflake on request.
_CREATE = re.compile(r'\bCREATE\s+TABLE\s+', re.I)


def setup_script(setup_sql):
    """The browser box's SQLite setup works on Snowflake once tables are created or replaced."""
    return _CREATE.sub('CREATE OR REPLACE TABLE ', setup_sql)

