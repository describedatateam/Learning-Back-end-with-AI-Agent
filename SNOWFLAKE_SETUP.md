# Run SQL on your own Snowflake account

The SQL practice page (`/learn/sql/`) runs everyday Snowflake SQL in the browser for
free. This guide adds an **On Snowflake** button that runs your script on your real
Snowflake account, so warehouses, stages, `COPY INTO`, tasks and Time Travel work too.

**Only you see the button** (site superusers, plus any usernames you list). Snowflake's
trial is for your own evaluation and its terms bar giving other people access, so
learners keep the free browser box.

How it works: the site signs a one-minute ticket for your exact script, the page sends
the script and the ticket to a small Cloudflare Worker, and the Worker runs it on
Snowflake with a token that only it knows. Your Snowflake token never sits on
PythonAnywhere, and the free PythonAnywhere plan works, because your browser talks to
the Worker directly.

It takes about 20 minutes, in three places: Snowflake, Cloudflare, PythonAnywhere.

## What it costs

Snowflake bills the warehouse for the time it is awake, at least one minute each time
it wakes. The warehouse below is the smallest size (1 credit an hour) and goes back to
sleep after 60 seconds.

- One run on its own wakes it for about a minute: about 1/60 of a credit, roughly 3 to
  5 cents. More runs in the same minute cost nothing extra.
- Each statement stops after 60 seconds.
- You get 30 runs a day (change it with `SNOWFLAKE_DAILY_RUNS`).
- A monthly cap of 5 credits suspends the warehouse when reached. Snowflake can go
  slightly over before it stops.

## 1. Snowflake: make a safe login for the app

1. Sign in to Snowflake (Snowsight).
2. Open **Projects > Workspaces** (or **Worksheets**) and make a new **SQL** file.
3. Paste everything below, then press **Run all** (Ctrl+Shift+Enter, or the arrow
   next to Run).

```sql
USE ROLE ACCOUNTADMIN;

-- The smallest warehouse, asleep unless used, stopping long statements.
CREATE WAREHOUSE IF NOT EXISTS DESCRIBE_WH
  WAREHOUSE_SIZE = XSMALL AUTO_SUSPEND = 60 AUTO_RESUME = TRUE
  INITIALLY_SUSPENDED = TRUE STATEMENT_TIMEOUT_IN_SECONDS = 60;

-- A monthly spending cap for that warehouse.
CREATE RESOURCE MONITOR IF NOT EXISTS DESCRIBE_MONITOR
  WITH CREDIT_QUOTA = 5 FREQUENCY = MONTHLY START_TIMESTAMP = IMMEDIATELY
  TRIGGERS ON 80 PERCENT DO NOTIFY
           ON 100 PERCENT DO SUSPEND_IMMEDIATE;
ALTER WAREHOUSE DESCRIBE_WH SET RESOURCE_MONITOR = DESCRIBE_MONITOR;

-- A practice database the app may do anything in, and nothing outside it.
CREATE DATABASE IF NOT EXISTS DESCRIBE_PRACTICE;
CREATE ROLE IF NOT EXISTS DESCRIBE_RUNNER;
GRANT USAGE ON WAREHOUSE DESCRIBE_WH TO ROLE DESCRIBE_RUNNER;
GRANT OWNERSHIP ON DATABASE DESCRIBE_PRACTICE TO ROLE DESCRIBE_RUNNER COPY CURRENT GRANTS;
GRANT OWNERSHIP ON SCHEMA DESCRIBE_PRACTICE.PUBLIC TO ROLE DESCRIBE_RUNNER COPY CURRENT GRANTS;
GRANT ROLE DESCRIBE_RUNNER TO ROLE SYSADMIN;

-- The login for the app: a service user that can only use a token.
CREATE DATABASE IF NOT EXISTS DESCRIBE_ADMIN;
CREATE SCHEMA IF NOT EXISTS DESCRIBE_ADMIN.POLICIES;
CREATE AUTHENTICATION POLICY IF NOT EXISTS DESCRIBE_ADMIN.POLICIES.DESCRIBE_APP_AUTH
  AUTHENTICATION_METHODS = ('PROGRAMMATIC_ACCESS_TOKEN')
  PAT_POLICY = (NETWORK_POLICY_EVALUATION = ENFORCED_NOT_REQUIRED);
CREATE USER IF NOT EXISTS DESCRIBE_APP
  TYPE = SERVICE DEFAULT_ROLE = DESCRIBE_RUNNER DEFAULT_WAREHOUSE = DESCRIBE_WH
  DEFAULT_NAMESPACE = DESCRIBE_PRACTICE.PUBLIC
  COMMENT = 'Used by the Describe SQL page through the Cloudflare relay';
GRANT ROLE DESCRIBE_RUNNER TO USER DESCRIBE_APP;
ALTER USER DESCRIBE_APP SET AUTHENTICATION POLICY DESCRIBE_ADMIN.POLICIES.DESCRIBE_APP_AUTH;

-- The name of your account, for Cloudflare (copy it from the result).
SELECT CURRENT_ORGANIZATION_NAME() || '-' || CURRENT_ACCOUNT_NAME() AS snowflake_account;

-- The token, good for 30 days and only for the DESCRIBE_RUNNER role.
ALTER USER DESCRIBE_APP ADD PROGRAMMATIC ACCESS TOKEN DESCRIBE_TOKEN
  ROLE_RESTRICTION = 'DESCRIBE_RUNNER' DAYS_TO_EXPIRY = 30;
```

   If Snowflake shows an error, note the line number it names and the message. A
   comment containing an apostrophe (like `app's`) can confuse Snowsight's
   statement splitter, so the comments in this script have none.

4. Two results matter:
   - **snowflake_account** (from the `SELECT`), something like `ABCDEFG-XY12345`.
   - **token_secret** (from the last line). Snowflake shows it **only once**. Copy it
     straight into Cloudflare in step 2. Don't paste it into a chat, an email or a
     file in the repository.

What the app can and can't do: it can make and drop tables, views, stages and tasks
inside `DESCRIBE_PRACTICE`. It can't touch your other databases, make or resize
warehouses, or start tasks on a schedule (it has no `EXECUTE TASK` right), so nothing
runs, or costs, when you aren't pressing the button.

**Moving to another Snowflake account** (for example when a trial ends): run this same
script in the new account, then in Cloudflare change `SNOWFLAKE_ACCOUNT` and
`SNOWFLAKE_TOKEN` to the new account's values. Nothing changes on PythonAnywhere.

## 2. Cloudflare: the relay Worker

1. Sign in at <https://dash.cloudflare.com> and open **Workers & Pages**.
2. **Create** > **Create Worker** (start from "Hello World"). Name it
   `describe-snowflake` and press **Deploy**.
3. Press **Edit code**. Delete everything in `worker.js`, paste the whole of
   [`snowflake-relay/worker.js`](snowflake-relay/worker.js) from the repository, and
   press **Deploy**.
4. Copy the Worker's address shown at the top, like
   `https://describe-snowflake.yourname.workers.dev`.
5. Go to the Worker's **Settings > Variables and Secrets** and add these four
   (press **Add** for each, then **Deploy**):

| Type | Name | Value |
|---|---|---|
| Secret | `SNOWFLAKE_TOKEN` | the token_secret from step 1 |
| Text | `SNOWFLAKE_ACCOUNT` | the snowflake_account from step 1 |
| Text | `ALLOWED_ORIGIN` | your site, `https://wafaalhayek.pythonanywhere.com` |
| Secret | `RELAY_SECRET` | the long string from step 3 below |

Leave the `RELAY_SECRET` row for after step 3, which makes that string.

## 3. PythonAnywhere: update the site

Open a **Bash console** and paste this. Put your Worker's address in the first line
first:

```bash
RELAY_URL="https://describe-snowflake.yourname.workers.dev"
cd ~/Learning-Back-end-with-AI-Agent && source .venv/bin/activate
git pull
python manage.py migrate
python manage.py collectstatic --noinput
SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(48))")
echo "SNOWFLAKE_RELAY_URL=$RELAY_URL" >> .env
echo "SNOWFLAKE_RELAY_SECRET=$SECRET" >> .env
touch /var/www/*_wsgi.py
echo; echo "Copy this into Cloudflare as RELAY_SECRET:"; echo "$SECRET"
```

Copy the string it prints into Cloudflare as the `RELAY_SECRET` secret (step 2,
table), and press **Deploy** there.

## 4. Try it

1. Sign in to the site with your superuser account and open **SQL practice**.
2. A **Your Snowflake** card and an **On Snowflake** button appear. Learners don't
   see them.
3. Type `SHOW WAREHOUSES;` and press **On Snowflake**. You should see `DESCRIBE_WH`.
4. Press **Copy this practice data to Snowflake** to make the same shop tables there,
   then try a query from a lesson, or something only Snowflake has, like
   `SELECT * FROM orders AT(OFFSET => -60);`.

If something goes wrong, the message tells you where:

| Message | Fix |
|---|---|
| "Bad ticket." | `RELAY_SECRET` in Cloudflare differs from `SNOWFLAKE_RELAY_SECRET` in `.env`. Paste it again. |
| "Snowflake refused the token" | The token expired or was mistyped. Make a new one (below). |
| "Failed to fetch" | `ALLOWED_ORIGIN` doesn't match your site's address exactly (https, no slash at the end). |
| "Object does not exist" | Press **Copy this practice data to Snowflake** first. |

## Every 30 days: a new token

In a Snowsight SQL file, run this and put the new token_secret into Cloudflare as
`SNOWFLAKE_TOKEN`:

```sql
USE ROLE ACCOUNTADMIN;
ALTER USER DESCRIBE_APP REMOVE PROGRAMMATIC ACCESS TOKEN DESCRIBE_TOKEN;
ALTER USER DESCRIBE_APP ADD PROGRAMMATIC ACCESS TOKEN DESCRIBE_TOKEN
  ROLE_RESTRICTION = 'DESCRIBE_RUNNER' DAYS_TO_EXPIRY = 30;
```

## Turn it off

When the trial ends, or any time, run this in Snowflake. Nothing can run or cost after
it:

```sql
USE ROLE ACCOUNTADMIN;
ALTER USER DESCRIBE_APP SET DISABLED = TRUE;
ALTER WAREHOUSE DESCRIBE_WH SUSPEND;
```

To turn it back on: `ALTER USER DESCRIBE_APP SET DISABLED = FALSE;`.

To hide the button on the site too, run this in a PythonAnywhere Bash console:

```bash
cd ~/Learning-Back-end-with-AI-Agent && sed -i '/^SNOWFLAKE_RELAY_/d' .env && touch /var/www/*_wsgi.py
```

## See what it cost

```sql
USE ROLE ACCOUNTADMIN;
SELECT DATE_TRUNC('day', start_time) AS day, SUM(credits_used) AS credits
FROM SNOWFLAKE.ACCOUNT_USAGE.WAREHOUSE_METERING_HISTORY
WHERE warehouse_name = 'DESCRIBE_WH'
GROUP BY 1 ORDER BY 1 DESC;
```

(This view can lag by up to 3 hours.) On the site, **Admin > Snowflake runs** lists
every run: who, when and how long the script was.

## Settings

| `.env` setting | Meaning |
|---|---|
| `SNOWFLAKE_RELAY_URL` | The Worker's https address. The button only shows when this and the secret are set. |
| `SNOWFLAKE_RELAY_SECRET` | At least 32 characters, the same as `RELAY_SECRET` in Cloudflare. |
| `SNOWFLAKE_USERS` | Optional: usernames allowed besides superusers, comma-separated. |
| `SNOWFLAKE_DAILY_RUNS` | Optional: runs per person per day, default 30. |
