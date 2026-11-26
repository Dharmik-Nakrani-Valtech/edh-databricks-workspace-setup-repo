import logging
import os
from datetime import date, timedelta
from functools import lru_cache

import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, callback, dash_table, dcc, html

from pages.home import nav_buttons
from dash.exceptions import PreventUpdate
from databricks import sql
from databricks.sdk.core import Config
from flask import request

# ===============================================================
# >>> EDIT HERE: the only thing you need to change <<<
# Fully qualified table names (catalog.schema.table).
# Environment variables with the same names (app.yml) override these.
# Warehouse ID comes from the DATABRICKS_WAREHOUSE_ID env var (app.yml).
# ===============================================================
DBX_TABLE = os.environ.get("DBX_ATTRIBUTION_TABLE", "bronze_layer_test.valtech_sandbox.databricks_usage_attribution")
GCP_TABLE = os.environ.get("GCP_ATTRIBUTION_TABLE", "bronze_layer_test.valtech_sandbox.gcp_usage_attribution")
AWS_TABLE = os.environ.get("AWS_ATTRIBUTION_TABLE", "bronze_layer_test.valtech_sandbox.aws_usage_attribution")

PAGE_SIZE = 20

# ---------------------------------------------------------------
# Design tokens
# ---------------------------------------------------------------
TEAL = "#0B4F66"
TEAL_DARK = "#08394B"
ORANGE = "#F7941D"
GREEN = "#3B7A57"
PAGE_BG = "#F3F5F7"
FILTER_BG = "#CFE3EC"
DROPDOWN_BG = "#FCE8C8"
SECTION_BG = "#EEF3F7"
TOTAL_BG = "#D3E3EC"
ROW_ODD = "#E4EEF4"
ROW_EVEN = "#D3E3EC"
ROW_LINE = "#9DB8C6"
MUTED = "#2F4452"
BLACK_BORDER = "2px solid #000"
FONT_HEADLINE = "'Noto Serif', Georgia, serif"
FONT = "Barlow, Arial, sans-serif"

CHART_COLORS = [TEAL, GREEN, ORANGE, "#7A5C8A", "#6B5B4B", "#4F9AC4", "#C0504D", "#8C8C8C"]

CARD_STYLE = {
    "backgroundColor": "white",
    "border": BLACK_BORDER,
    "borderRadius": "12px",
    "padding": "10px 14px",
    "minWidth": "0",
}
CARD_TITLE = {"fontFamily": FONT_HEADLINE, "fontSize": "15px", "fontWeight": "700", "color": TEAL}
CARD_HINT = {"fontSize": "11px", "color": MUTED}

log = logging.getLogger(__name__)


# ---------------------------------------------------------------
# DATA LAYER
# dims    : display name -> column (grouped, shown in the table)
# sums    : display name -> column (SUM)
# filters : filter-bar field -> column (only fields the table supports)
# Filter bar mapping: Platform = GCP project, Account = AWS account
# ---------------------------------------------------------------
DOMAINS = {
    "Databricks": {
        "table": DBX_TABLE,
        "date": "usage_date",
        "service": "service_name",
        "dims": {"Resource": "resource_name", "User": "run_as"},
        "sums": {"DBUs": "usage_quantity", "Cost": "cost_usd"},
        "filters": {"Environment": "environment"},
        "display": ["Resource", "DBUs", "User", "Cost"],
    },
    "GCP": {
        "table": GCP_TABLE,
        "date": "usage_date",
        "service": "service_name",
        "dims": {"Project": "project_name", "Service": "service_name", "Resource": "resource_name"},
        "sums": {"Cost": "cost_usd"},
        "filters": {"Platform": "project_name", "Environment": "environment"},
        "display": ["Project", "Service", "Resource", "Cost"],
    },
    "AWS": {
        "table": AWS_TABLE,
        "date": "usage_date",
        "service": "service_name",
        "dims": {"Account": "account_name", "Service": "service_name", "Resource": "resource_name"},
        "sums": {"Cost": "cost_usd"},
        "filters": {"Environment": "environment", "Account": "account_name"},
        "display": ["Account", "Service", "Resource", "Cost"],
    },
}
FILTER_FIELDS = ["Platform", "Environment", "Account"]
FILTER_DEFAULT_PLACEHOLDER = {
    "Platform": "All platforms",
    "Environment": "All environments",
    "Account": "All accounts",
}

# Startup check (no table names or secrets in the log)
log.warning(
    "Config check: warehouse_set=%s tables_set=%s",
    bool(os.getenv("DATABRICKS_WAREHOUSE_ID")),
    {d: bool(c["table"]) for d, c in DOMAINS.items()},
)


def get_user_token():
    token = request.headers.get("x-forwarded-access-token")
    if not token:
        raise RuntimeError("No user access token found in request.")
    return token


def sqlQuery(query, params=None) -> pd.DataFrame:
    warehouse_id = os.getenv("DATABRICKS_WAREHOUSE_ID")
    if not warehouse_id:
        raise RuntimeError("DATABRICKS_WAREHOUSE_ID is not set (check app.yml).")
    cfg = Config()
    token = get_user_token()
    # Deployed: act as the signed-in viewer. Local: fall back to your own Databricks login.
    auth = {"access_token": token} if token else {"credentials_provider": lambda: cfg.authenticate}
    with sql.connect(
        server_hostname=cfg.host,
        http_path=f"/sql/1.0/warehouses/{warehouse_id}",
        **auth,
        # fail fast instead of retrying for 5 minutes
        _socket_timeout=120,
        _retry_stop_after_attempts_count=5,
        _retry_stop_after_attempts_duration=120,
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall_arrow().to_pandas()


def _table(domain):
    table = DOMAINS[domain]["table"]  # KeyError for unknown domains: allow-list only
    if not table:
        raise RuntimeError(f"{domain} table is not configured.")
    return table


def _where(cfg, start, end, platform, environment, account, service):
    """Shared WHERE builder. Values are always passed as query parameters."""
    where = [f"`{cfg['date']}` BETWEEN :start AND :end"]
    params = {"start": str(start), "end": str(end)}
    for field, value, pname in (
        ("Platform", platform, "platform"),
        ("Environment", environment, "env"),
        ("Account", account, "account"),
    ):
        if value and field in cfg["filters"]:  # unsupported filters are ignored
            where.append(f"`{cfg['filters'][field]}` = :{pname}")
            params[pname] = value
    if service and service != "All services":
        where.append(f"`{cfg['service']}` = :service")
        params["service"] = service
    return where, params


@lru_cache(maxsize=1)
def get_identity_mapping():
    query = """
    SELECT
        identity_metadata.run_as AS run_as,
        MAX(identity_metadata.run_as_display_name) AS display_name
    FROM system.access.audit
    WHERE identity_metadata.run_as_display_name IS NOT NULL
    GROUP BY identity_metadata.run_as
    """
    return sqlQuery(query)


def get_attribution_data(domain, start, end, platform, environment, account, service=None) -> pd.DataFrame:
    cfg, table = DOMAINS[domain], _table(domain)
    select = [f"`{src}` AS `{alias}`" for alias, src in cfg["dims"].items()]
    select += [f"SUM(`{src}`) AS `{alias}`" for alias, src in cfg["sums"].items()]
    where, params = _where(cfg, start, end, platform, environment, account, service)
    group_by = ", ".join(f"`{src}`" for src in cfg["dims"].values())
    query = f"SELECT {', '.join(select)} FROM {table} WHERE {' AND '.join(where)} GROUP BY {group_by}"

    df = sqlQuery(query, params)
    for col in cfg["sums"]:
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
    if domain == "Databricks" and "User" in df.columns:
        df["User"] = df["User"].fillna("Unknown")
        df = df.merge(get_identity_mapping(), left_on="User", right_on="run_as", how="left")
        df["User"] = df["display_name"].fillna(df["User"])
        df = df.drop(columns=["run_as", "display_name"], errors="ignore")
    return df


def get_trend_data(domain, start, end, platform, environment, account, service=None, user=None) -> pd.DataFrame:
    """Cost per day per service, same filters as the table."""
    cfg, table = DOMAINS[domain], _table(domain)
    where, params = _where(cfg, start, end, platform, environment, account, service)

    # user dropdown holds a display name -> map back to run_as for SQL
    if user and "User" in cfg["dims"]:
        ident = get_identity_mapping()
        ids = ident.loc[(ident["display_name"] == user) | (ident["run_as"] == user), "run_as"].tolist() or [user]
        names = []
        for i, v in enumerate(ids):
            params[f"u{i}"] = v
            names.append(f":u{i}")
        where.append(f"`{cfg['dims']['User']}` IN ({', '.join(names)})")

    cost_col = cfg["sums"]["Cost"]
    query = (
        f"SELECT `{cfg['date']}` AS d, `{cfg['service']}` AS service, SUM(`{cost_col}`) AS cost "
        f"FROM {table} WHERE {' AND '.join(where)} GROUP BY 1, 2"
    )
    df = sqlQuery(query, params)
    df["d"] = pd.to_datetime(df["d"])
    df["cost"] = pd.to_numeric(df["cost"], errors="coerce").fillna(0.0)
    return df


@lru_cache(maxsize=64)
def get_distinct(domain, field):
    """Dropdown values come from the real table (cached until app restart)."""
    cfg = DOMAINS[domain]
    col = cfg["service"] if field == "Service" else cfg["filters"].get(field)
    if not col:
        return ()
    df = sqlQuery(f"SELECT DISTINCT `{col}` AS v FROM {_table(domain)} WHERE `{col}` IS NOT NULL ORDER BY 1")
    return tuple(df["v"].astype(str))


def get_services_with_cost(domain):
    query = f"""
    SELECT service_name
    FROM {_table(domain)}
    WHERE cost_usd IS NOT NULL
    GROUP BY service_name
    HAVING SUM(cost_usd) > 0
    ORDER BY service_name
    """
    df = sqlQuery(query)
    return tuple(df["service_name"].astype(str))


def _empty_fig(msg="No data for the selected filters"):
    fig = go.Figure()
    fig.add_annotation(text=msg, showarrow=False, font=dict(size=13, color=MUTED))
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    fig.update_layout(paper_bgcolor="white", plot_bgcolor="white", margin=dict(l=10, r=10, t=10, b=10))
    return fig


# ---------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------
LABEL = {"fontSize": "12px", "fontWeight": "600", "color": TEAL_DARK, "marginBottom": "6px"}
DD_STYLE = {"fontSize": "13px", "backgroundColor": DROPDOWN_BG, "color": TEAL_DARK}
SECTION_DD_STYLE = {**DD_STYLE, "fontSize": "12px"}


def filter_box(label, component):
    return html.Div([html.Div(label, style=LABEL), component])


def dropdown(id_, options, placeholder, value=None, clearable=True):
    return dcc.Dropdown(
        id=id_,
        options=[{"label": o, "value": o} for o in options],
        value=value,
        placeholder=placeholder,
        clearable=clearable,
        style=DD_STYLE,
    )


def kpi_card(card_id, label, bg):
    return html.Div(
        [
            html.Div(
                label,
                style={"fontSize": "11px", "fontWeight": "700", "letterSpacing": "0.5px",
                       "textTransform": "uppercase", "color": "rgba(255,255,255,0.85)"},
            ),
            html.Div(
                id=card_id,
                style={"fontFamily": FONT_HEADLINE, "fontSize": "26px", "fontWeight": "700",
                       "color": "white", "marginTop": "4px"},
            ),
        ],
        style={"backgroundColor": bg, "borderRadius": "12px", "padding": "14px 18px", "textAlign": "center"},
    )


KPI_ROW = html.Div(
    [
        kpi_card("kpi-total", "Total spend", TEAL),
        kpi_card("kpi-change", "Vs previous period", GREEN),
        kpi_card("kpi-avg", "Daily average", ORANGE),
    ],
    style={"display": "grid", "gridTemplateColumns": "repeat(3, 1fr)", "gap": "14px",
           "gridColumn": "2", "gridRow": "3"},
)

GRAPH_ROW = html.Div(
    [
        html.Div(
            [
                html.Div(
                    [
                        html.Div(
                            [
                                html.Div("Consumption trend", style=CARD_TITLE),
                                html.Div("Cost over time. Hover for values, drag to zoom.", style=CARD_HINT),
                            ]
                        ),
                        dcc.RadioItems(
                            id="trend-grain",
                            options=[{"label": " Daily", "value": "D"}, {"label": " Monthly", "value": "M"}],
                            value="D",
                            labelStyle={"display": "inline-block", "marginLeft": "10px"},
                            style={"fontSize": "12px", "color": TEAL_DARK, "fontWeight": "600"},
                        ),
                    ],
                    style={"display": "flex", "justifyContent": "space-between", "alignItems": "flex-start", "marginBottom": "6px"},
                ),
                dcc.Graph(id="trend-graph", config={"displaylogo": False}, style={"height": "240px"}),
            ],
            style=CARD_STYLE,
        ),
        html.Div(
            [
                html.Div("Top services by cost", style=CARD_TITLE),
                html.Div("Top 8 services in the selected period.", style={**CARD_HINT, "marginBottom": "6px"}),
                dcc.Graph(id="service-graph", config={"displaylogo": False}, style={"height": "240px"}),
            ],
            style=CARD_STYLE,
        ),
    ],
    style={"display": "grid", "gridTemplateColumns": "1fr 1fr", "gap": "14px",
           "gridColumn": "2", "gridRow": "4"},
)

# ---------------------------------------------------------------
# USE CASE COST
# Set USE_CASE_TABLE (catalog.schema.table) with columns: usage_date, use_case, cost_usd
# to read real data. While it is empty, SAMPLE data is shown (clearly labelled).
# ---------------------------------------------------------------
USE_CASE_TABLE = os.environ.get("USE_CASE_TABLE", "")
SAMPLE_USE_CASES = ["Customer 360", "Demand Forecasting", "Supply Chain Analytics",
                    "Predictive Maintenance", "Finance Reporting", "Marketing Mix", "Quality Inspection"]


def get_use_case_costs(start, end):
    """Returns (DataFrame[use_case, cost], is_sample)."""
    if USE_CASE_TABLE:
        df = sqlQuery(
            f"SELECT use_case, SUM(cost_usd) AS cost FROM {USE_CASE_TABLE} "
            "WHERE usage_date BETWEEN :start AND :end AND use_case IS NOT NULL GROUP BY use_case",
            {"start": str(start), "end": str(end)},
        )
        df["cost"] = pd.to_numeric(df["cost"], errors="coerce").fillna(0.0)
        return df, False
    days = (end - start).days + 1
    rows = [{"use_case": n, "cost": round((1800 - i * 210) * days * (0.9 + (i % 3) * 0.07), 2)}
            for i, n in enumerate(SAMPLE_USE_CASES)]
    return pd.DataFrame(rows), True

# ---------------------------------------------------------------
# Layout
# Grid: row 1 header | left column = filters | right column = KPI, graphs, table
# ---------------------------------------------------------------
layout = html.Div(
    [
        # HEADER
        html.Div(
            [
                html.Div(
                    [
                        html.H1("Attribution", style={"fontFamily": FONT_HEADLINE, "color": "white", "fontSize": "30px", "fontWeight": "700", "margin": "0"}),
                        html.P(
                            "Cost attribution by domain, resource and user",
                            style={"color": "#DCE6EB", "fontSize": "14px", "margin": "4px 0 0 0"},
                        ),
                    ]
                ),
                html.Img(
                    src="/assets/agco_logo.png",
                    style={"height": "180px", "width": "auto", "margin": "-55px 0"},
                ),
            ],
            style={
                "backgroundColor": TEAL,
                "border": BLACK_BORDER,
                "padding": "20px 32px",
                "borderRadius": "12px",
                "display": "flex",
                "justifyContent": "space-between",
                "alignItems": "center",
                "gap": "20px",
                "marginBottom": "0",
                "gridColumn": "1 / -1",
            },
        ),

        # FILTER SIDEBAR
        html.Div(
            [
                filter_box(
                    "Date",
                    dcc.DatePickerRange(
                        id="f-date",
                        start_date=date.today() - timedelta(days=30),
                        end_date=date.today(),
                        display_format="DD MMM YYYY",
                    ),
                ),
                filter_box("Billing Entity (Domain)", dropdown("f-domain", list(DOMAINS), "Select domain", "Databricks", False)),
                filter_box("Platform (Project)", dropdown("f-platform", [], "All platforms")),
                filter_box("Environment", dropdown("f-env", [], "All environments")),
                filter_box("Account Name", dropdown("f-account", [], "All accounts")),
            ],
            style={
                "backgroundColor": FILTER_BG,
                "border": f"2px solid {TEAL}",
                "borderRadius": "12px",
                "padding": "16px",
                "display": "flex",
                "flexDirection": "column",
                "gap": "16px",
                "gridColumn": "1",
                "gridRow": "2 / span 5",
                "position": "sticky",
                "top": "20px",
                "zIndex": "20",
            },
        ),

        # HOME KPIs (right side, top)
        html.Div(nav_buttons("attribution"), style={"gridColumn": "2", "gridRow": "2"}),

        KPI_ROW,

        GRAPH_ROW,

        # USE CASE COST
        html.Div(
            [
                html.Div("Cost by Use Case", style=CARD_TITLE),
                html.Div(id="usecase-note", style={**CARD_HINT, "marginBottom": "6px"}),
                html.Div(
                    [
                        html.Div(dcc.Graph(id="usecase-graph", config={"displayModeBar": False}, style={"height": "260px"})),
                        html.Div(id="usecase-table", style={"alignSelf": "start"}),
                    ],
                    style={"display": "grid", "gridTemplateColumns": "2fr 1fr", "gap": "14px"},
                ),
            ],
            style={**CARD_STYLE, "gridColumn": "2", "gridRow": "5"},
        ),
        # ATTRIBUTION SECTION
        html.Div(
            [
                html.Div(
                    [
                        html.Div(),
                        html.H2(id="section-title", style={"fontFamily": FONT, "textAlign": "center", "color": TEAL, "fontSize": "17px", "margin": "0"}),
                        html.Div(),
                    ],
                    style={
                        "display": "grid",
                        "gridTemplateColumns": "1fr auto 1fr",
                        "alignItems": "center",
                        "marginBottom": "10px",
                    },
                ),

                # service + user + sort
                html.Div(
                    [
                        html.Div(
                            dcc.Dropdown(id="sel-service", clearable=False, className="section-dd", style=SECTION_DD_STYLE),
                            style={"width": "220px"},
                        ),
                        html.Div(
                            dcc.Dropdown(
                                id="sel-user",
                                placeholder="All users",
                                clearable=True,
                                className="section-dd",
                                style=SECTION_DD_STYLE,
                            ),
                            style={"width": "400px"},
                        ),
                        html.Div(
                            dcc.Dropdown(
                                id="sel-sort",
                                options=[{"label": o, "value": o} for o in ["High to low", "Low to high"]],
                                value="High to low",
                                clearable=False,
                                className="section-dd",
                                style=SECTION_DD_STYLE,
                            ),
                            style={"width": "150px"},
                        ),
                    ],
                    style={"display": "flex", "justifyContent": "center", "gap": "16px", "marginBottom": "14px", "flexWrap": "wrap"},
                ),

                # total cost
                html.Div(
                    [
                        html.Div("Total Cost", style={"fontSize": "12px", "fontWeight": "600", "color": MUTED}),
                        html.Div(id="total-cost", style={"fontFamily": FONT_HEADLINE, "fontSize": "24px", "fontWeight": "700", "color": TEAL, "lineHeight": "1.2"}),
                    ],
                    style={
                        "backgroundColor": TOTAL_BG,
                        "border": BLACK_BORDER,
                        "borderTop": f"6px solid {TEAL}",
                        "borderRadius": "12px",
                        "padding": "8px 26px",
                        "textAlign": "center",
                        "width": "fit-content",
                        "margin": "0 auto 14px auto",
                    },
                ),

                # table
                html.Div(id="attribution-table"),
            ],
            style={
                "backgroundColor": SECTION_BG,
                "border": BLACK_BORDER,
                "borderRadius": "12px",
                "padding": "14px 20px",
                "gridColumn": "2",
                "gridRow": "6",
            },
        ),
    ],
    className="portal-sub",
    style={
        "backgroundColor": PAGE_BG,
        "minHeight": "100vh",
        "padding": "20px",
        "fontFamily": FONT,
        "maxWidth": "1600px",
        "margin": "0 auto",
        "display": "grid",
        "gridTemplateColumns": "280px minmax(0, 1fr)",
        "gridTemplateRows": "auto auto auto auto auto 1fr",
        "gap": "14px",
        "alignItems": "start",
    },
)


# ---------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------
@callback(
    Output("f-platform", "options"), Output("f-platform", "disabled"), Output("f-platform", "value"), Output("f-platform", "placeholder"),
    Output("f-env", "options"), Output("f-env", "disabled"), Output("f-env", "value"), Output("f-env", "placeholder"),
    Output("f-account", "options"), Output("f-account", "disabled"), Output("f-account", "value"), Output("f-account", "placeholder"),
    Output("sel-service", "options"), Output("sel-service", "value"),
    Input("f-domain", "value"),
)
def update_filter_options(domain):
    out = []
    for field in FILTER_FIELDS:  # Platform, Environment, Account (matches Output order)
        supported = field in DOMAINS[domain]["filters"]
        vals = ()
        if supported:
            try:
                vals = get_distinct(domain, field)
            except Exception:
                log.exception("Failed to load %s values for %s", field, domain)
        if not supported:
            placeholder = f"{field} (Not applicable)"
        elif not vals:
            placeholder = f"{field} (No values found)"
        else:
            placeholder = FILTER_DEFAULT_PLACEHOLDER[field]
        out += [[{"label": v, "value": v} for v in vals], not vals, None, placeholder]
    try:
        services = get_services_with_cost(domain)
    except Exception:
        log.exception("Failed to load services for %s", domain)
        services = ()
    out += [[{"label": s, "value": s} for s in ("All services",) + services], "All services"]
    return out


@callback(
    Output("sel-user", "options"),
    Input("f-domain", "value"),
)
def load_user_options(domain):
    # Show user dropdown only for Databricks
    if domain != "Databricks":
        return []
    try:
        identity_df = (
            get_identity_mapping()
            .dropna(subset=["run_as"])
            .drop_duplicates(subset=["run_as"])
        )
        return [
            {
                "label": f"{row['display_name']} ({row['run_as']})" if pd.notna(row["display_name"]) else row["run_as"],
                "value": row["display_name"] if pd.notna(row["display_name"]) else row["run_as"],
            }
            for _, row in identity_df.iterrows()
        ]
    except Exception:
        log.exception("Failed to load user options")
        return []


@callback(
    Output("section-title", "children"),
    Output("total-cost", "children"),
    Output("attribution-table", "children"),
    Input("f-domain", "value"),
    Input("f-date", "start_date"),
    Input("f-date", "end_date"),
    Input("f-platform", "value"),
    Input("f-env", "value"),
    Input("f-account", "value"),
    Input("sel-service", "value"),
    Input("sel-user", "value"),
    Input("sel-sort", "value"),
)
def render_section(domain, start, end, platform, env, account, service, user, sort_order):
    if not start or not end:
        raise PreventUpdate
    start = pd.to_datetime(start).date()
    end = pd.to_datetime(end).date()

    try:
        df = get_attribution_data(domain, start, end, platform, env, account, service)
        if user and "User" in df.columns:
            df = df[df["User"] == user]
    except Exception:
        log.exception("Failed to load %s attribution data", domain)
        return (
            f"{domain} Attribution Data",
            "$0.00",
            html.Div(
                f"Could not load {domain} data. Please contact the data team.",
                style={"color": "#B00020", "fontSize": "13px"},
            ),
        )

    df = df.sort_values("Cost", ascending=(sort_order == "Low to high"))

    title = "DATABRICKS CONSUMPTION ATTRIBUTION" if domain == "Databricks" else f"{domain} Attribution Data"
    columns = DOMAINS[domain]["display"]

    table_df = df[columns].copy()
    if "DBUs" in table_df.columns:
        table_df["DBUs"] = table_df["DBUs"].round(2)
    table_df["Cost"] = table_df["Cost"].map(lambda v: f"${v:,.2f}")

    width = f"{100 / len(columns):.0f}%"
    column_rules = [
        {"if": {"column_id": c}, "width": width, "minWidth": width, "maxWidth": width}
        for c in columns
    ]

    table = dash_table.DataTable(
        data=table_df.to_dict("records"),
        columns=[{"name": c, "id": c} for c in columns],
        page_size=PAGE_SIZE,
        style_table={"overflowX": "auto", "border": BLACK_BORDER, "borderRadius": "10px", "width": "100%"},
        style_header={
            "backgroundColor": TEAL,
            "color": "white",
            "fontWeight": "700",
            "fontSize": "12px",
            "border": "none",
            "borderBottom": BLACK_BORDER,
            "padding": "9px 28px",
        },
        style_cell={
            "fontFamily": FONT,
            "fontSize": "12px",
            "padding": "7px 28px",
            "textAlign": "left",
            "border": "none",
            "borderBottom": f"1px solid {ROW_LINE}",
            "minWidth": "100px",
        },
        style_cell_conditional=column_rules,
        style_data={"color": "#1F2D3A"},
        style_data_conditional=[
            {"if": {"row_index": "odd"}, "backgroundColor": ROW_ODD},
            {"if": {"row_index": "even"}, "backgroundColor": ROW_EVEN},
        ],
    )

    return title, f"${df['Cost'].sum():,.2f}", table


@callback(
    Output("trend-graph", "figure"),
    Output("service-graph", "figure"),
    Output("kpi-total", "children"),
    Output("kpi-change", "children"),
    Output("kpi-avg", "children"),
    Input("f-domain", "value"),
    Input("f-date", "start_date"),
    Input("f-date", "end_date"),
    Input("f-platform", "value"),
    Input("f-env", "value"),
    Input("f-account", "value"),
    Input("sel-service", "value"),
    Input("sel-user", "value"),
    Input("trend-grain", "value"),
)
def render_dashboard(domain, start, end, platform, env, account, service, user, grain):
    """One query feeds both charts and all three KPI cards."""
    if not start or not end:
        raise PreventUpdate
    start = pd.to_datetime(start).date()
    end = pd.to_datetime(end).date()
    if end < start:
        raise PreventUpdate

    days = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)

    try:
        df_all = get_trend_data(domain, prev_start, end, platform, env, account, service, user)
    except Exception:
        log.exception("Failed to load %s dashboard data", domain)
        msg = "Could not load chart data"
        return _empty_fig(msg), _empty_fig(msg), "-", "-", "-"

    in_period = df_all["d"].dt.date >= start
    df = df_all[in_period]
    cur = df["cost"].sum()
    prev = df_all.loc[~in_period, "cost"].sum()

    if prev > 0:
        pct = (cur - prev) / prev * 100
        change = f"{'▲' if pct >= 0 else '▼'} {abs(pct):.1f}%"
    else:
        change = "n/a"
    kpis = (f"${cur:,.2f}", change, f"${cur / days:,.2f}")

    if df.empty:
        return (_empty_fig(), _empty_fig()) + kpis

    # --- Trend line (daily or monthly) ---
    ts = df.groupby("d", as_index=False)["cost"].sum()
    if grain == "M":
        ts = ts.groupby(pd.Grouper(key="d", freq="MS"), as_index=False)["cost"].sum()
    trend = go.Figure(
        go.Scatter(
            x=ts["d"], y=ts["cost"], mode="lines+markers",
            line=dict(color=TEAL, width=2.5), marker=dict(size=5),
            fill="tozeroy", fillcolor="rgba(11,79,102,0.10)",
            hovertemplate="%{x|%d %b %Y}<br>$%{y:,.2f}<extra></extra>",
        )
    )
    trend.update_layout(
        paper_bgcolor="white", plot_bgcolor="white",
        margin=dict(l=50, r=10, t=5, b=30),
        yaxis=dict(title="Cost ($)", tickprefix="$", gridcolor="#E6ECF0", rangemode="tozero"),
        xaxis=dict(gridcolor="#F0F3F5"),
        font=dict(family=FONT, color=TEAL_DARK, size=12),
        showlegend=False,
    )

    # --- Top services bar ---
    top = df.groupby("service", as_index=False)["cost"].sum().nlargest(8, "cost").sort_values("cost")
    bars = go.Figure(
        go.Bar(
            x=top["cost"], y=top["service"], orientation="h",
            marker_color=[CHART_COLORS[i % len(CHART_COLORS)] for i in range(len(top))],
            hovertemplate="%{y}<br>$%{x:,.2f}<extra></extra>",
        )
    )
    bars.update_layout(
        paper_bgcolor="white", plot_bgcolor="white",
        margin=dict(l=10, r=10, t=5, b=30),
        xaxis=dict(tickprefix="$", gridcolor="#E6ECF0"),
        yaxis=dict(automargin=True),
        font=dict(family=FONT, color=TEAL_DARK, size=12),
        showlegend=False,
    )
    return (trend, bars) + kpis

@callback(
    Output("usecase-graph", "figure"),
    Output("usecase-table", "children"),
    Output("usecase-note", "children"),
    Input("f-date", "start_date"),
    Input("f-date", "end_date"),
)
def render_use_cases(start, end):
    if not start or not end:
        raise PreventUpdate
    start, end = pd.to_datetime(start).date(), pd.to_datetime(end).date()
    try:
        df, is_sample = get_use_case_costs(start, end)
    except Exception:
        log.exception("Failed to load use case costs")
        return _empty_fig("Could not load use case cost"), "", "Could not load data."
    if df.empty:
        return _empty_fig(), "", ""
    df = df.sort_values("cost", ascending=True)
    fig = go.Figure(go.Bar(
        x=df["cost"], y=df["use_case"], orientation="h",
        marker_color=[CHART_COLORS[i % len(CHART_COLORS)] for i in range(len(df))],
        hovertemplate="%{y}<br>$%{x:,.2f}<extra></extra>",
    ))
    fig.update_layout(
        paper_bgcolor="white", plot_bgcolor="white", margin=dict(l=10, r=10, t=5, b=30),
        xaxis=dict(tickprefix="$", gridcolor="#E6ECF0"), yaxis=dict(automargin=True),
        font=dict(family=FONT, color=TEAL_DARK, size=12), showlegend=False,
    )
    top = df.sort_values("cost", ascending=False)
    table = dash_table.DataTable(
        data=[{"Use Case": r.use_case, "Cost": f"${r.cost:,.2f}"} for r in top.itertuples()],
        columns=[{"name": "Use Case", "id": "Use Case"}, {"name": "Cost", "id": "Cost"}],
        page_size=8,
        style_header={"backgroundColor": TEAL, "color": "white", "fontWeight": "700", "fontSize": "12px", "border": "none"},
        style_cell={"fontFamily": FONT, "fontSize": "12px", "padding": "6px 10px", "textAlign": "left",
                    "border": "none", "borderBottom": f"1px solid {ROW_LINE}"},
        style_cell_conditional=[{"if": {"column_id": "Cost"}, "textAlign": "right"}],
    )
    note = ("SAMPLE DATA - set USE_CASE_TABLE to show real use case cost."
            if is_sample else f"Total {df['cost'].sum():,.2f} USD for the selected dates.")
    return fig, table, note
