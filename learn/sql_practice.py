"""SQL practice: a query box that runs in the learner's browser, plus checked exercises.

The SQL runs on SQLite compiled to WebAssembly (learn/static/learn/vendor/sql-wasm-*),
inside a web worker (learn/static/learn/js/sql-worker.js) that also understands the
everyday Snowflake spellings: IFF, NVL, DATEADD(day, ...), x::number, TRY_TO_NUMBER,
CREATE OR REPLACE, CLONE and more. Snowflake-only features (warehouses, stages, tasks,
Time Travel) get a plain message pointing to a Snowflake trial instead of an error.

Nothing runs on the server, so it is free, works on a phone and keeps working on hosts
that block outside services. The server only records a finished exercise for the XP.

An exercise is checked by running the learner's script and the solution on fresh copies
of the same data and comparing the rows: those of `check` when given, otherwise those
of the last statement that returned rows. Column names are not compared, so any alias
passes. `ordered` exercises also compare row order. `twice` runs the script two times,
for scripts that must be safe to re-run.
"""
from django.utils.text import slugify

SLUG_PREFIX = 'sql-'
XP_KEY = 'sql:'
DONE_XP = 20
NOW = '2026-12-01 12:00:00'   # "now" in the practice data, so answers do not drift

SHOP = """
CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, name TEXT, country TEXT, signup_date DATE);
INSERT INTO customers VALUES
 (1, 'Lina Haddad', 'Jordan', '2026-01-14'),
 (2, 'Omar Saleh', 'Egypt', '2026-02-03'),
 (3, 'Sara Nasser', 'Jordan', '2026-02-20'),
 (4, 'Yusuf Kaya', 'Turkey', '2026-03-09'),
 (5, 'Maya Khoury', 'Lebanon', '2026-04-11'),
 (6, 'Adam Rahman', 'Jordan', '2026-05-30'),
 (7, 'Nour Aziz', 'Egypt', '2026-06-18'),
 (8, 'Hana Mansour', 'Lebanon', '2026-09-02');

CREATE TABLE products (product_id INTEGER PRIMARY KEY, name TEXT, category TEXT, price NUMERIC);
INSERT INTO products VALUES
 (1, 'Notebook', 'Stationery', 3.50),
 (2, 'Fountain pen', 'Stationery', 24.00),
 (3, 'Backpack', 'Bags', 45.00),
 (4, 'Water bottle', 'Kitchen', 12.00),
 (5, 'Coffee mug', 'Kitchen', 8.50),
 (6, 'Laptop sleeve', 'Bags', 30.00);

CREATE TABLE orders (order_id INTEGER PRIMARY KEY, customer_id INTEGER, product_id INTEGER,
                     quantity INTEGER, order_date DATE, status TEXT);
INSERT INTO orders VALUES
 (101, 1, 1, 5, '2026-07-02', 'shipped'),
 (102, 1, 3, 1, '2026-07-15', 'shipped'),
 (103, 2, 4, 2, '2026-07-20', 'cancelled'),
 (104, 3, 2, 1, '2026-08-01', 'shipped'),
 (105, 3, 5, 4, '2026-08-05', 'shipped'),
 (106, 4, 6, 2, '2026-08-19', 'shipped'),
 (107, 5, 1, 10, '2026-09-03', 'shipped'),
 (108, 5, 3, 1, '2026-09-10', 'cancelled'),
 (109, 6, 4, 3, '2026-09-21', 'shipped'),
 (110, 7, 2, 2, '2026-10-04', 'shipped'),
 (111, 1, 5, 2, '2026-10-12', 'shipped'),
 (112, 2, 6, 1, '2026-10-30', 'shipped'),
 (113, 8, 3, 2, '2026-11-08', 'shipped'),
 (114, 6, 1, 3, '2026-11-15', 'pending');

CREATE TABLE raw_orders (order_id TEXT, customer_id TEXT, amount TEXT, order_date TEXT);
INSERT INTO raw_orders VALUES
 ('201', '1', '17.50', '2026-11-20'),
 ('202', '3', 'twelve', '2026-11-21'),
 ('203', '4', '45', '2026-11-21'),
 ('204', '2', '', '2026-11-22'),
 ('205', '6', '8.5', '2026-11-23'),
 ('206', '7', 'N/A', '2026-11-24'),
 ('207', '5', '30.00', '2026-11-25');
"""

ACCOUNT_USAGE = """
CREATE TABLE warehouse_metering_history (start_time TIMESTAMP, warehouse_name TEXT, credits_used REAL);
INSERT INTO warehouse_metering_history VALUES
 ('2026-11-30 08:00:00', 'LOAD_WH', 1.20),
 ('2026-11-30 09:00:00', 'LOAD_WH', 0.85),
 ('2026-11-30 09:00:00', 'BI_WH', 2.40),
 ('2026-11-30 10:00:00', 'BI_WH', 3.10),
 ('2026-11-30 10:00:00', 'DEV_WH', 0.15),
 ('2026-12-01 08:00:00', 'LOAD_WH', 1.05),
 ('2026-12-01 09:00:00', 'BI_WH', 2.75),
 ('2026-12-01 10:00:00', 'DEV_WH', 0.40),
 ('2026-12-01 11:00:00', 'BI_WH', 1.90);

CREATE TABLE task_history (name TEXT, state TEXT, scheduled_time TIMESTAMP, error_message TEXT);
INSERT INTO task_history VALUES
 ('LOAD_RAW', 'SUCCEEDED', '2026-12-01 09:00:00', NULL),
 ('LOAD_RAW', 'SUCCEEDED', '2026-12-01 10:00:00', NULL),
 ('LOAD_RAW', 'FAILED', '2026-12-01 11:00:00', 'File not found in stage'),
 ('BUILD_DAILY', 'SUCCEEDED', '2026-12-01 09:05:00', NULL),
 ('BUILD_DAILY', 'FAILED', '2026-12-01 10:05:00', 'Division by zero'),
 ('BUILD_DAILY', 'FAILED', '2026-12-01 11:05:00', 'Division by zero'),
 ('EXPORT_BI', 'SUCCEEDED', '2026-12-01 09:10:00', NULL),
 ('EXPORT_BI', 'SUCCEEDED', '2026-12-01 10:10:00', NULL),
 ('EXPORT_BI', 'SUCCEEDED', '2026-12-01 11:10:00', NULL);

CREATE TABLE event_log (timestamp TIMESTAMP, record_type TEXT, severity TEXT, procedure TEXT, message TEXT);
INSERT INTO event_log VALUES
 ('2026-12-01 10:20:00', 'LOG', 'INFO', 'LOAD_ORDERS', 'Started'),
 ('2026-12-01 10:21:00', 'LOG', 'ERROR', 'LOAD_ORDERS', 'Bad date in row 7'),
 ('2026-12-01 11:05:00', 'LOG', 'INFO', 'BUILD_DAILY', 'Started'),
 ('2026-12-01 11:06:00', 'LOG', 'ERROR', 'BUILD_DAILY', 'Division by zero'),
 ('2026-12-01 11:20:00', 'LOG', 'WARN', 'LOAD_ORDERS', 'Slow stage read'),
 ('2026-12-01 11:30:00', 'LOG', 'ERROR', 'LOAD_ORDERS', 'File not found'),
 ('2026-12-01 11:45:00', 'LOG', 'ERROR', 'BUILD_DAILY', 'Division by zero'),
 ('2026-12-01 11:47:00', 'LOG', 'INFO', 'EXPORT_BI', 'Done');
"""

DATASETS = {
    'shop': {
        'title': 'Shop', 'setup': SHOP,
        'blurb': 'Customers, products and orders of a small online shop, plus raw_orders: text loaded from a CSV, bad rows included.',
    },
    'account_usage': {
        'title': 'Account usage', 'setup': ACCOUNT_USAGE,
        'blurb': f'Copies of Snowflake monitoring views: warehouse credits, task runs and an event table. "Now" is {NOW}.',
    },
}

# chapter: the title of the Snowflake path chapter it practises (its slug is slugify(title)).
EXERCISES = [
    {
        'id': 'first-select', 'chapter': 'Objects, tables and views', 'dataset': 'shop', 'ordered': True,
        'title': 'Your first SELECT',
        'prompt': "List the **name** and **signup_date** of every customer from Jordan, newest sign-up first.",
        'starter': "SELECT *\nFROM customers;\n",
        'solution': "SELECT name, signup_date\nFROM customers\nWHERE country = 'Jordan'\nORDER BY signup_date DESC;\n",
        'hint': "Pick the two columns after SELECT, filter with WHERE country = 'Jordan', then ORDER BY signup_date DESC.",
    },
    {
        'id': 'create-view', 'chapter': 'Objects, tables and views', 'dataset': 'shop',
        'check': 'SELECT * FROM big_orders ORDER BY order_id',
        'title': 'Save a query as a view',
        'prompt': "Create a view called **big_orders** with the order_id, customer_id and quantity of every order with a quantity of 3 or more. Use CREATE OR REPLACE VIEW, as you would in Snowflake.",
        'starter': "CREATE OR REPLACE VIEW big_orders AS\nSELECT order_id\nFROM orders;\n\nSELECT * FROM big_orders;\n",
        'solution': "CREATE OR REPLACE VIEW big_orders AS\nSELECT order_id, customer_id, quantity\nFROM orders\nWHERE quantity >= 3;\n\nSELECT * FROM big_orders;\n",
        'hint': 'Add customer_id and quantity to the SELECT list, and WHERE quantity >= 3.',
    },
    {
        'id': 'clone-restore', 'chapter': 'Time Travel, Fail-safe and cloning', 'dataset': 'shop',
        'check': 'SELECT order_id, status FROM orders ORDER BY order_id',
        'title': 'Undo a mistake from a clone',
        'prompt': "The script clones **orders**, then deletes the cancelled orders by mistake. Add one statement that copies the deleted rows back from **orders_backup**. (On Snowflake you could also use Time Travel: `SELECT * FROM orders AT(OFFSET => -60)`.)",
        'starter': "-- 1. Make a zero-copy clone before a risky change\nCREATE TABLE orders_backup CLONE orders;\n\n-- 2. The mistake\nDELETE FROM orders WHERE status = 'cancelled';\n\n-- 3. Your fix goes here\n",
        'solution': "CREATE TABLE orders_backup CLONE orders;\nDELETE FROM orders WHERE status = 'cancelled';\nINSERT INTO orders\nSELECT * FROM orders_backup WHERE status = 'cancelled';\n",
        'hint': 'INSERT INTO orders SELECT * FROM orders_backup WHERE ...',
    },
    {
        'id': 'load-good-rows', 'chapter': 'Batch ingestion with stages and COPY INTO', 'dataset': 'shop',
        'check': 'SELECT * FROM clean_orders ORDER BY order_id',
        'title': 'Load only the good rows',
        'prompt': "**raw_orders** came from a CSV, so every column is text and some amounts are not numbers. Fill **clean_orders** with the order_id and amount of the rows whose amount is a real number, and skip the rest, like COPY INTO with ON_ERROR = CONTINUE.",
        'starter': "CREATE OR REPLACE TABLE clean_orders (order_id INTEGER, amount NUMBER(10, 2));\n\nINSERT INTO clean_orders\nSELECT order_id::int, amount\nFROM raw_orders;\n\nSELECT * FROM clean_orders;\n",
        'solution': "CREATE OR REPLACE TABLE clean_orders (order_id INTEGER, amount NUMBER(10, 2));\n\nINSERT INTO clean_orders\nSELECT order_id::int, TRY_TO_NUMBER(amount, 10, 2)\nFROM raw_orders\nWHERE TRY_TO_NUMBER(amount, 10, 2) IS NOT NULL;\n\nSELECT * FROM clean_orders;\n",
        'hint': 'TRY_TO_NUMBER(amount) gives NULL instead of an error when the text is not a number. Use it in the SELECT and in a WHERE.',
    },
    {
        'id': 'group-by-category', 'chapter': 'Transforming data with SQL, Snowpark, streams and dynamic tables', 'dataset': 'shop', 'ordered': True,
        'title': 'Totals with JOIN and GROUP BY',
        'prompt': "Show each product **category** with the total **quantity** sold, leaving out cancelled orders. Biggest total first.",
        'starter': "SELECT p.category, o.quantity\nFROM orders o\nJOIN products p ON p.product_id = o.product_id;\n",
        'solution': "SELECT p.category, SUM(o.quantity) AS total_quantity\nFROM orders o\nJOIN products p ON p.product_id = o.product_id\nWHERE o.status <> 'cancelled'\nGROUP BY p.category\nORDER BY total_quantity DESC;\n",
        'hint': "SUM(o.quantity), WHERE o.status <> 'cancelled', GROUP BY p.category, ORDER BY the sum DESC.",
    },
    {
        'id': 'revenue-having', 'chapter': 'Transforming data with SQL, Snowpark, streams and dynamic tables', 'dataset': 'shop',
        'title': 'Filter groups with HAVING',
        'prompt': "Show the **name** of each customer and their **revenue** (quantity × price) from shipped orders, only for customers whose revenue is over 50.",
        'starter': "SELECT c.name, o.quantity, p.price\nFROM orders o\nJOIN customers c ON c.customer_id = o.customer_id\nJOIN products p ON p.product_id = o.product_id\nWHERE o.status = 'shipped';\n",
        'solution': "SELECT c.name, SUM(o.quantity * p.price) AS revenue\nFROM orders o\nJOIN customers c ON c.customer_id = o.customer_id\nJOIN products p ON p.product_id = o.product_id\nWHERE o.status = 'shipped'\nGROUP BY c.name\nHAVING SUM(o.quantity * p.price) > 50;\n",
        'hint': 'WHERE filters rows before grouping; HAVING filters the groups after. Put SUM(o.quantity * p.price) > 50 in HAVING.',
    },
    {
        'id': 'latest-order', 'chapter': 'Transforming data with SQL, Snowpark, streams and dynamic tables', 'dataset': 'shop',
        'title': 'Latest row per group with a window',
        'prompt': "For every customer, show their **customer_id**, the **order_id** and the **order_date** of their most recent order. Use ROW_NUMBER() in a subquery. (On Snowflake you can shorten this with QUALIFY, which this practice box does not have.)",
        'starter': "SELECT customer_id, order_id, order_date,\n       ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date DESC) AS rn\nFROM orders;\n",
        'solution': "SELECT customer_id, order_id, order_date\nFROM (\n  SELECT customer_id, order_id, order_date,\n         ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date DESC) AS rn\n  FROM orders\n)\nWHERE rn = 1;\n",
        'hint': 'Wrap the starter query in SELECT ... FROM ( ... ) WHERE rn = 1.',
    },
    {
        'id': 'monthly-revenue-view', 'chapter': 'Delivering data products', 'dataset': 'shop',
        'check': 'SELECT * FROM monthly_revenue ORDER BY 1',
        'title': 'A view to share: monthly revenue',
        'prompt': "Build the view you would share with another account: **monthly_revenue** with one row per month (DATE_TRUNC('month', order_date)) and the revenue of shipped orders that month.",
        'starter': "CREATE OR REPLACE VIEW monthly_revenue AS\nSELECT DATE_TRUNC('month', o.order_date) AS month\nFROM orders o;\n\nSELECT * FROM monthly_revenue;\n",
        'solution': "CREATE OR REPLACE VIEW monthly_revenue AS\nSELECT DATE_TRUNC('month', o.order_date) AS month,\n       SUM(o.quantity * p.price) AS revenue\nFROM orders o\nJOIN products p ON p.product_id = o.product_id\nWHERE o.status = 'shipped'\nGROUP BY 1;\n\nSELECT * FROM monthly_revenue ORDER BY month;\n",
        'hint': 'JOIN products for the price, keep shipped orders, and GROUP BY 1 (the month).',
    },
    {
        'id': 'warehouse-credits', 'chapter': 'Virtual warehouses and credits', 'dataset': 'account_usage', 'ordered': True,
        'title': 'Which warehouse costs the most?',
        'prompt': "Using **warehouse_metering_history**, show each **warehouse_name** with its total **credits_used**, rounded to 2 decimals, most expensive first.",
        'starter': "SELECT *\nFROM warehouse_metering_history;\n",
        'solution': "SELECT warehouse_name, ROUND(SUM(credits_used), 2) AS credits\nFROM warehouse_metering_history\nGROUP BY warehouse_name\nORDER BY credits DESC;\n",
        'hint': 'GROUP BY warehouse_name, ROUND(SUM(credits_used), 2), ORDER BY ... DESC.',
    },
    {
        'id': 'task-failures', 'chapter': 'Orchestrating pipelines with tasks', 'dataset': 'account_usage', 'ordered': True,
        'title': 'Failure rate per task',
        'prompt': "From **task_history**, show each task **name**, how many times it **ran**, how many runs **failed**, and the **failure_rate** (failed ÷ runs, rounded to 2 decimals). Highest rate first. Try IFF or COUNT_IF.",
        'starter': "SELECT name, COUNT(*) AS runs\nFROM task_history\nGROUP BY name;\n",
        'solution': "SELECT name,\n       COUNT(*) AS runs,\n       COUNT_IF(state = 'FAILED') AS failed,\n       ROUND(SUM(IFF(state = 'FAILED', 1, 0)) / COUNT(*), 2) AS failure_rate\nFROM task_history\nGROUP BY name\nORDER BY failure_rate DESC;\n",
        'hint': "COUNT_IF(state = 'FAILED') counts the failures. Divide it by COUNT(*) and ROUND to 2.",
    },
    {
        'id': 'recent-errors', 'chapter': 'Observability with Snowflake Trail and event tables', 'dataset': 'account_usage', 'ordered': True,
        'title': 'Errors in the last hour',
        'prompt': f"From **event_log**, count the **ERROR** records of the last hour per **procedure**, most first. \"Now\" is '{NOW}', so start from DATEADD(hour, -1, '{NOW}'::timestamp).",
        'starter': "SELECT procedure, severity, timestamp\nFROM event_log;\n",
        'solution': f"SELECT procedure, COUNT(*) AS errors\nFROM event_log\nWHERE severity = 'ERROR'\n  AND timestamp >= DATEADD(hour, -1, '{NOW}'::timestamp)\nGROUP BY procedure\nORDER BY errors DESC;\n",
        'hint': "WHERE severity = 'ERROR' AND timestamp >= DATEADD(...), then GROUP BY procedure.",
    },
    {
        'id': 'alert-condition', 'chapter': 'Alerts and notifications', 'dataset': 'account_usage',
        'title': 'The condition behind an alert',
        'prompt': f"An alert runs a query and fires when it returns rows. Write that query: return the procedure, timestamp and message of every **ERROR** in the last **20 minutes** (now is '{NOW}'). On Snowflake it would sit inside CREATE ALERT ... IF (EXISTS (your query)).",
        'starter': "SELECT procedure, timestamp, message\nFROM event_log\nWHERE severity = 'ERROR';\n",
        'solution': f"SELECT procedure, timestamp, message\nFROM event_log\nWHERE severity = 'ERROR'\n  AND timestamp > DATEADD(minute, -20, '{NOW}'::timestamp);\n",
        'hint': "Add AND timestamp > DATEADD(minute, -20, '...'::timestamp).",
    },
    {
        'id': 'rerunnable-script', 'chapter': 'Pipelines as code with Git and CREATE OR ALTER', 'dataset': 'shop', 'twice': True,
        'check': 'SELECT * FROM dim_country ORDER BY country',
        'title': 'A script that is safe to run twice',
        'prompt': "Deploy scripts run again and again. Make this script build **dim_country** (one row per country, with the number of customers as **customers**) so it works on the second run too. The check runs it twice.",
        'starter': "CREATE TABLE dim_country AS\nSELECT DISTINCT country\nFROM customers;\n",
        'solution': "CREATE OR REPLACE TABLE dim_country AS\nSELECT country, COUNT(*) AS customers\nFROM customers\nGROUP BY country;\n",
        'hint': 'CREATE OR REPLACE TABLE does not fail when the table exists. Use COUNT(*) with GROUP BY country.',
    },
]

for _exercise in EXERCISES:
    _exercise['slug'] = SLUG_PREFIX + _exercise['id']
    _exercise['chapter_slug'] = slugify(_exercise['chapter'])
BY_SLUG = {e['slug']: e for e in EXERCISES}


def get(slug):
    return BY_SLUG.get(slug)


def for_chapter(chapter_slug):
    return [e for e in EXERCISES if e['chapter_slug'] == chapter_slug]


def groups():
    """Exercises grouped by chapter, in the order they appear in the list."""
    out = []
    for exercise in EXERCISES:
        if not out or out[-1]['chapter'] != exercise['chapter']:
            out.append({'chapter': exercise['chapter'], 'chapter_slug': exercise['chapter_slug'], 'exercises': []})
        out[-1]['exercises'].append(exercise)
    return out


def next_after(slug):
    slugs = [e['slug'] for e in EXERCISES]
    i = slugs.index(slug)
    return EXERCISES[i + 1] if i + 1 < len(slugs) else None


def done_slugs(user):
    from .models import XPEvent
    if not user.is_authenticated:
        return set()
    keys = XPEvent.objects.filter(user=user, key__startswith=XP_KEY).values_list('key', flat=True)
    return {SLUG_PREFIX + k[len(XP_KEY):] for k in keys}


def xp_key(exercise):
    return XP_KEY + exercise['id']
