"""AGCO Lakeflow Health CheckUP - Dash app (reads Databricks system tables).

Same look as the Attribution app: teal header with logo, filter sidebar on the
left, KPI cards and charts on the right.

This file deliberately avoids the characters less-than, greater-than and
ampersand, and literal URL schemes, so it survives copy and paste through
tools that HTML-escape or auto-link text.
"""
import operator
import os
import re
import time
from datetime import date, timedelta

import plotly.graph_objects as go
from dash import Input, Output, callback, dcc, html
from dash.exceptions import PreventUpdate
from flask import request

from pages.home import nav_buttons

try:
    from databricks import sql
    from databricks.sdk.core import Config
except Exception:
    sql = None
    Config = None

# ===============================================================
# >>> EDIT HERE: the only thing you need to change <<<
# Fully qualified table names (catalog.schema.table).
# Environment variables with the same names (app.yaml) override these.
#   JOBS_TABLE : one row per job version (workspace_id, job_id, name, tags, change_time)
#   RUNS_TABLE : job run timeline (workspace_id, job_id, run_type, result_state,
#                termination_code, period_start_time)
# ===============================================================
JOBS_TABLE = os.environ.get("JOBS_TABLE", "system.lakeflow.jobs")
RUNS_TABLE = os.environ.get("RUNS_TABLE", "system.lakeflow.job_run_timeline")

# ---- Settings ---------------------------------------------------------------
WAREHOUSE_ID = os.environ.get("DATABRICKS_WAREHOUSE_ID", "").strip()
ENVIRONMENTS = ["All", "TEST", "STAGING", "PROD", "UNKNOWN"]

# Project filter is built but switched off until a Project tag exists on jobs.
# Set SHOW_PROJECT_FILTER=1 in app.yaml to turn it on.
SHOW_PROJECT_FILTER = os.environ.get("SHOW_PROJECT_FILTER", "0") == "1"

CACHE_SECONDS = 300
CACHE_MAX_ENTRIES = 300
DASH = "-"
PROJECT_RE = re.compile(r"[\w .:/@+\-]{1,100}")
TABLE_RE = re.compile(r"[A-Za-z0-9_.`\-]+")

for _name, _value in (("JOBS_TABLE", JOBS_TABLE), ("RUNS_TABLE", RUNS_TABLE)):
    if not TABLE_RE.fullmatch(_value):
        raise RuntimeError(_name + " contains characters that are not allowed in a table name.")

# ---- Design tokens (same as the Attribution app) ----------------------------
TEAL = "#0B4F66"
TEAL_DARK = "#08394B"
ORANGE = "#F7941D"
GREEN = "#3B7A57"
RED = "#B3392F"
BLUE = "#4F9AC4"
GREY = "#8C8C8C"
MUTED = "#2F4452"
FONT = "Barlow, Arial, sans-serif"

LT, GT, AMP = chr(60), chr(62), chr(38)


def tag(text):
    return LT + text + GT


def find_logo():
    """Use agco_logo.png if present, otherwise the first .png in assets."""
    folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
    try:
        files = sorted(f for f in os.listdir(folder) if f.lower().endswith(".png"))
    except Exception:
        files = []
    return "agco_logo.png" if "agco_logo.png" in files or not files else files[0]


LOGO_FILE = find_logo()

# ---- SQL --------------------------------------------------------------------
# One row per job (latest version), so joins never repeat run rows.
JOBS_CTE = (
    "jobs_latest AS (\n"
    "    SELECT workspace_id, job_id, name, tags\n"
    "    FROM " + JOBS_TABLE + "\n"
    "    QUALIFY row_number() OVER (\n"
    "        PARTITION BY workspace_id, job_id ORDER BY change_time DESC\n"
    "    ) = 1\n"
    ")\n"
)

# Environment: tag first, then job-name suffix, matching the FinOps dashboard.
ENV_EXPR = """CASE
            WHEN lower(j.tags['Environment']) IN ('test','edh-test') THEN 'TEST'
            WHEN lower(j.tags['Environment']) IN ('staging','stage') THEN 'STAGING'
            WHEN lower(j.tags['Environment']) = 'prod' THEN 'PROD'
            WHEN lower(j.name) RLIKE '(_|-)prod$|^prod_' THEN 'PROD'
            WHEN lower(j.name) RLIKE '(_|-)(staging|stg)$' THEN 'STAGING'
            WHEN lower(j.name) RLIKE '(_|-)(test|tst)$' THEN 'TEST'
            ELSE 'UNKNOWN'
        END"""

ENV_FILTER = """
  AND (:Environment = 'All' OR """ + ENV_EXPR + """ = :Environment)
"""

PROJECT_FILTER = """
  AND (:Project = 'All' OR COALESCE(j.tags['Project'], 'UNKNOWN') = :Project)
"""

FILTERS = ENV_FILTER + PROJECT_FILTER

DATE_FILTER = "DATE(r.period_start_time) BETWEEN CAST(:StartDate AS DATE) AND CAST(:EndDate AS DATE)"

JOIN_JOBS = """
LEFT JOIN jobs_latest j
    ON r.workspace_id = j.workspace_id
   AND r.job_id = j.job_id
"""

SQL_PROJECTS = (
    "SELECT DISTINCT COALESCE(tags['Project'], 'UNKNOWN') AS project\n"
    "FROM " + JOBS_TABLE + "\n"
    "ORDER BY project\n"
    "LIMIT 200"
)

# KPI cards count each job once, by its latest run in the selected period.
SQL_KPI = """
WITH """ + JOBS_CTE + """,
latest_runs AS (
    SELECT
        r.job_id,
        r.result_state,
        ROW_NUMBER() OVER (
            PARTITION BY r.workspace_id, r.job_id
            ORDER BY r.period_start_time DESC
        ) AS rn
    FROM """ + RUNS_TABLE + """ r
""" + JOIN_JOBS + """
    WHERE r.result_state IS NOT NULL
      AND """ + DATE_FILTER + """
""" + FILTERS + """
)
SELECT
    COUNT(*) AS total_jobs,
    ROUND(100.0 * SUM(CASE WHEN result_state = 'SUCCEEDED' THEN 1 ELSE 0 END)
          / NULLIF(COUNT(*), 0), 2) AS success_rate,
    SUM(CASE WHEN result_state IN ('FAILED', 'ERROR') THEN 1 ELSE 0 END) AS failed_runs,
    SUM(CASE WHEN result_state = 'CANCELLED' THEN 1 ELSE 0 END) AS cancelled_runs
FROM latest_runs
WHERE rn = 1
"""

SQL_TREND = """
WITH """ + JOBS_CTE + """
SELECT
    DATE(r.period_start_time) AS run_date,
    SUM(CASE WHEN r.result_state = 'SUCCEEDED' THEN 1 ELSE 0 END) AS successful_runs,
    SUM(CASE WHEN r.result_state IN ('FAILED','ERROR') THEN 1 ELSE 0 END) AS failed_runs,
    SUM(CASE WHEN r.result_state = 'CANCELLED' THEN 1 ELSE 0 END) AS cancelled_runs
FROM """ + RUNS_TABLE + """ r
""" + JOIN_JOBS + """
WHERE r.result_state IN ('SUCCEEDED','FAILED','ERROR','CANCELLED')
  AND """ + DATE_FILTER + """
""" + FILTERS + """
GROUP BY DATE(r.period_start_time)
ORDER BY run_date
"""

SQL_REASONS = """
WITH """ + JOBS_CTE + """
SELECT
    r.termination_code,
    COUNT(*) AS run_count
FROM """ + RUNS_TABLE + """ r
""" + JOIN_JOBS + """
WHERE r.termination_code IS NOT NULL
  AND r.termination_code != 'SUCCESS'
  AND """ + DATE_FILTER + """
""" + FILTERS + """
GROUP BY r.termination_code
ORDER BY run_count DESC
LIMIT 10
"""

SQL_JOBS = """
WITH """ + JOBS_CTE + """
SELECT
    COALESCE(j.name, 'Unknown Job') AS job_name,
    COUNT(*) AS execution_errors
FROM """ + RUNS_TABLE + """ r
""" + JOIN_JOBS + """
WHERE r.termination_code = 'RUN_EXECUTION_ERROR'
  AND """ + DATE_FILTER + """
""" + FILTERS + """
GROUP BY 1
ORDER BY execution_errors DESC
LIMIT 10
"""

SQL_RUNTYPE = """
WITH """ + JOBS_CTE + """
SELECT
    r.run_type,
    COUNT(*) AS run_count
FROM """ + RUNS_TABLE + """ r
""" + JOIN_JOBS + """
WHERE """ + DATE_FILTER + """
""" + FILTERS + """
GROUP BY r.run_type
ORDER BY run_count DESC
"""

# ---- Data helpers -----------------------------------------------------------
_cache = {}


def build_params(start, end, env, project):
    """Filter values are passed as query parameters. Every value is checked first."""
    start = date.fromisoformat(str(start)[:10]).isoformat()
    end = date.fromisoformat(str(end)[:10]).isoformat()
    if env not in ENVIRONMENTS:
        env = "All"
    project = str(project or "All") if SHOW_PROJECT_FILTER else "All"
    if project != "All" and not PROJECT_RE.fullmatch(project):
        project = "All"
    return {"StartDate": start, "EndDate": end, "Environment": env, "Project": project}


def current_user():
    """Return (email, access_token) of the signed-in viewer, if Databricks passes them."""
    try:
        email = request.headers.get("x-forwarded-email", "")
        token = request.headers.get("x-forwarded-access-token", "")
        return email, token
    except Exception:
        return "", ""


def _connect(http_path, token):
    """Open a SQL connection with the viewer's token, or with the app's own identity."""
    cfg = Config()
    host = re.sub(r"^[A-Za-z]+:/+", "", cfg.host).rstrip("/")
    if token:
        return sql.connect(server_hostname=host, http_path=http_path, access_token=token)
    return sql.connect(server_hostname=host, http_path=http_path,
                       credentials_provider=lambda: cfg.authenticate)


def _remember(key, rows):
    if operator.ge(len(_cache), CACHE_MAX_ENTRIES):
        oldest = min(_cache, key=lambda k: _cache[k][0])
        _cache.pop(oldest, None)
    _cache[key] = (time.time(), rows)


def run_queries(items):
    """Run several (query, params) pairs over ONE connection, as the signed-in viewer.

    Results come back in the same order: a list of tuples, or None if that query failed.
    The cache is per user, so people never see each other's results.
    If the viewer has a token, only that token is used. The app's own identity is
    used only when no viewer token is present (for example local testing).
    """
    email, token = current_user()
    results = [None] * len(items)
    pending = []
    now = time.time()
    for i, (query, params) in enumerate(items):
        key = (email, query, tuple(sorted((params or {}).items())))
        hit = _cache.get(key)
        if hit and operator.lt(now - hit[0], CACHE_SECONDS):
            results[i] = hit[1]
        else:
            pending.append((i, key, query, params))
    if not pending:
        return results
    if not WAREHOUSE_ID or WAREHOUSE_ID.startswith("PASTE") or sql is None:
        return results

    http_path = "/sql/1.0/warehouses/" + WAREHOUSE_ID
    mode = "user token" if token else "app identity"
    try:
        with _connect(http_path, token) as conn:
            for i, key, query, params in pending:
                try:
                    with conn.cursor() as cur:
                        if params:
                            cur.execute(query, params)
                        else:
                            cur.execute(query)
                        rows = [tuple(r) for r in cur.fetchall()]
                    _remember(key, rows)
                    results[i] = rows
                except Exception as exc:  # appears in the app Logs (tokens are never logged)
                    print("Query failed [" + mode + "]:", repr(exc))
    except Exception as exc:
        print("Connection failed [" + mode + "]:", repr(exc))
    return results


# ---- Chart helpers ----------------------------------------------------------
MSG_ERROR = "Could not load data (check access or app logs)"
MSG_EMPTY = "No data for selected filters"
GRID = "#E6ECF0"


def base_layout(fig, height=280):
    fig.update_layout(
        height=height,
        margin=dict(l=10, r=10, t=10, b=10),
        paper_bgcolor="white",
        plot_bgcolor="white",
        font=dict(family=FONT, size=12, color=TEAL_DARK),
    )
    return fig


def empty_fig(message, height=280):
    fig = go.Figure()
    fig.add_annotation(text=message, showarrow=False, font=dict(size=14, color=MUTED))
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return base_layout(fig, height)


def no_data(rows, height):
    """Return an explanatory figure when rows is None (failed) or empty, else None."""
    if rows is None:
        return empty_fig(MSG_ERROR, height)
    if not rows:
        return empty_fig(MSG_EMPTY, height)
    return None


def short(text, limit=32):
    """Shorten long labels so they never squeeze the plot. Full text stays in the hover."""
    text = str(text)
    if operator.le(len(text), limit):
        return text
    return text[:limit - 3] + "..."


def trend_fig(rows):
    msg = no_data(rows, 280)
    if msg is not None:
        return msg
    x = [r[0] for r in rows]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=[r[1] for r in rows], name="Successful",
                             mode="lines+markers", line=dict(color=GREEN, width=2.5), marker=dict(size=5)))
    fig.add_trace(go.Scatter(x=x, y=[r[2] for r in rows], name="Failed",
                             mode="lines+markers", line=dict(color=RED, width=2.5), marker=dict(size=5)))
    fig.add_trace(go.Scatter(x=x, y=[r[3] for r in rows], name="Cancelled",
                             mode="lines+markers", line=dict(color=ORANGE, width=2.5), marker=dict(size=5)))
    fig.update_xaxes(gridcolor="#F0F3F5")
    fig.update_yaxes(title_text="Runs", gridcolor=GRID, rangemode="tozero")
    fig.update_layout(hovermode="x unified", legend=dict(orientation="h", y=1.15, x=0))
    return base_layout(fig, 280)


def donut_fig(rows):
    msg = no_data(rows, 280)
    if msg is not None:
        return msg
    fig = go.Figure(go.Pie(
        labels=[str(r[0]) for r in rows], values=[r[1] for r in rows], hole=0.55,
        marker=dict(colors=[TEAL, ORANGE, GREEN, BLUE, RED]),
        textinfo="percent", sort=False))
    fig.update_layout(legend=dict(orientation="h", y=-0.05))
    return base_layout(fig, 280)


def bar_fig(rows, color, x_title):
    msg = no_data(rows, 300)
    if msg is not None:
        return msg
    hover = "%{customdata}: %{x}" + tag("extra") + tag("/extra")
    fig = go.Figure(go.Bar(
        x=[r[1] for r in rows],
        y=[short(r[0]) for r in rows],
        customdata=[str(r[0]) for r in rows],
        orientation="h", marker=dict(color=color),
        text=[r[1] for r in rows], textposition="outside", cliponaxis=False,
        hovertemplate=hover))
    fig.update_yaxes(autorange="reversed", automargin=True,
                     tickfont=dict(size=11, color=TEAL_DARK))
    fig.update_xaxes(title_text=x_title, gridcolor=GRID)
    return base_layout(fig, 300)


def success_colour(rate):
    """Traffic light for success rate: green at 95 and above, amber at 80 and above, else red."""
    if rate is None:
        return GREY
    if operator.ge(rate, 95):
        return GREEN
    if operator.ge(rate, 80):
        return ORANGE
    return RED


def kpi(value_id, title, note, color):
    return html.Div(
        [html.Div(title, className="hc-card-title"),
         html.Div(DASH, id=value_id, className="hc-card-value"),
         html.Div(note, className="hc-card-note")],
        id=value_id + "-card", className="hc-card", style={"backgroundColor": color},
    )


def panel(title, graph_id, sub=None):
    kids = [html.Div(title, className="hc-panel-title")]
    if sub:
        kids.append(html.Div(sub, className="hc-panel-sub"))
    kids.append(dcc.Graph(id=graph_id, config={"displayModeBar": False, "displaylogo": False}))
    return html.Div(kids, className="hc-panel")


def project_options():
    if not SHOW_PROJECT_FILTER:
        return ["All"]
    rows = run_queries([(SQL_PROJECTS, None)])[0]
    names = []
    for r in rows or []:
        name = str(r[0])
        if PROJECT_RE.fullmatch(name):
            names.append(name)
    return ["All"] + names


def build_layout():
    today = date.today()
    side = []
    filters = [
        html.Div([
            html.Div("Date", className="hc-flabel"),
            dcc.DatePickerRange(
                id="dates",
                start_date=today - timedelta(days=30), end_date=today,
                display_format="DD MMM YYYY", clearable=False),
        ]),
        html.Div([
            html.Div("Environment", className="hc-flabel"),
            dcc.Dropdown(id="env", options=ENVIRONMENTS, value="All", clearable=False),
        ]),
        html.Div([
            html.Div("Project", className="hc-flabel"),
            dcc.Dropdown(id="project", options=project_options(), value="All", clearable=False),
        ], style={} if SHOW_PROJECT_FILTER else {"display": "none"}),
    ]
    side.append(html.Div(filters, className="hc-filters"))

    return html.Div([
        html.Div([
            html.Div([
                html.H1("Lakeflow Health CheckUP"),
                html.P("Job run health, failures and trends across Databricks workflows"),
            ]),
            html.Img(src="/assets/" + LOGO_FILE, alt="AGCO logo", className="hc-logo"),
        ], className="hc-header"),
        html.Div([
            html.Div(side, className="hc-side"),
            html.Div([nav_buttons("health"), dcc.Loading(type="circle", color=TEAL, children=html.Div([
                html.Div([
                    kpi("k-total", "Total jobs", "Jobs with a run in the period", TEAL),
                    kpi("k-success", "Success rate (%)", "Jobs whose latest run succeeded", GREY),
                    kpi("k-failed", "Failed jobs", "Latest run failed or errored", RED),
                    kpi("k-cancelled", "Cancelled jobs", "Latest run was cancelled", ORANGE),
                    kpi("k-failcost", "Cost of failed runs", "Needs job cost data", BLUE),   # TODO: sum cost of failed runs
                ], className="hc-cards"),
                html.Div([
                    panel("Job health trend", "g-trend",
                          "Daily runs by outcome. Watch for spikes in failures or cancellations."),
                    panel("Run type distribution", "g-runtype", "Runs by type for the selected filters"),
                ], className="hc-row hc-row-2-1"),
                html.Div([
                    panel("Top failure reasons", "g-reasons", "Runs by termination code"),
                    panel("Top failing jobs", "g-jobs", "Run execution errors, top 10 jobs"),
                ], className="hc-row hc-row-1-1"),
            ], className="hc-main"))], className="hc-main-wrap"),
        ], className="hc-body"),
    ], className="hc-page portal-sub")


layout = build_layout()


@callback(
    Output("k-total", "children"),
    Output("k-success", "children"),
    Output("k-failed", "children"),
    Output("k-cancelled", "children"),
    Output("k-success-card", "style"),
    Output("g-trend", "figure"),
    Output("g-runtype", "figure"),
    Output("g-reasons", "figure"),
    Output("g-jobs", "figure"),
    Input("dates", "start_date"),
    Input("dates", "end_date"),
    Input("env", "value"),
    Input("project", "value"),
)
def refresh(start, end, env, project):
    if not start or not end:
        raise PreventUpdate
    try:
        params = build_params(start, end, env, project)
    except Exception as exc:
        print("Bad filter values:", repr(exc))
        raise PreventUpdate

    kpi_rows, trend, reasons, jobs, runtype = run_queries([
        (SQL_KPI, params),
        (SQL_TREND, params),
        (SQL_REASONS, params),
        (SQL_JOBS, params),
        (SQL_RUNTYPE, params),
    ])

    rate_value = None
    if kpi_rows:
        r = kpi_rows[0]
        total = "{:,}".format(int(r[0] or 0))
        if r[1] is not None:
            rate_value = float(r[1])
        rate = "{:.2f}".format(rate_value) if rate_value is not None else DASH
        failed = "{:,}".format(int(r[2] or 0))
        cancelled = "{:,}".format(int(r[3] or 0))
    else:
        total = rate = failed = cancelled = DASH

    return (
        total, rate, failed, cancelled,
        {"backgroundColor": success_colour(rate_value)},
        trend_fig(trend),
        donut_fig(runtype),
        bar_fig(reasons, RED, "Number of runs"),
        bar_fig(jobs, TEAL, "Execution errors"),
    )
