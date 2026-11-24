import os
import random
from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go

from flask import request
from databricks import sql
from databricks.sdk.core import Config


from dash import Input, Output, dcc, html

def get_user_token():
    token = request.headers.get("x-forwarded-access-token")
    if not token:
        raise RuntimeError("No user access token found in request.")
    return token

def sqlQuery(query, params=None):
    warehouse_id = os.getenv("DATABRICKS_WAREHOUSE_ID")

    if not warehouse_id:
        raise RuntimeError("DATABRICKS_WAREHOUSE_ID is not set.")

    cfg = Config()

    print("TOKEN FOUND =", bool(get_user_token()))

    print("WAREHOUSE_ID =", warehouse_id)
    print("HOST =", cfg.host)

    with sql.connect(
        server_hostname=cfg.host,
        http_path=f"/sql/1.0/warehouses/{warehouse_id}",
        access_token=get_user_token(),
        _socket_timeout=120,
        _retry_stop_after_attempts_count=5,
        _retry_stop_after_attempts_duration=120,
    ) as connection:

        with connection.cursor() as cursor:
            cursor.execute(query, params)
            return cursor.fetchall_arrow().to_pandas()
        

# URLs from app.yaml
FINOPS_APP_URL = os.environ.get("FINOPS_APP_URL", "#")
HEALTH_APP_URL = os.environ.get("HEALTH_APP_URL", "#")
ATTRIBUTION_APP_URL = os.environ.get("ATTRIBUTION_APP_URL", "#")


TEAL = "#0B4F66"
ORANGE = "#F7941D"
BG = "#D8E1EB"
LIGHT_GREEN = "#90EE90"
FIERY_YELLOW = "#FFC20E"
BLUE = "#2F6FB5"
BOX_BORDER = f"2px solid {TEAL}"
DARK_BORDER = "2px solid #3C8DA8"

FONT_HEADLINE = "'Noto Serif', Georgia, serif"
FONT = "Barlow, Arial, sans-serif"


def kpi_card(label, value, accent, tint, compact=False):
    return html.Div(
        [
            html.P(
                label,
                style={"margin": "0 0 8px 0" if compact else "0 0 12px 0",
                       "fontSize": "12px" if compact else "14px",
                       "fontWeight": "600", "color": "#4A5B68"},
            ),
            html.H2(
                value,
                style={"fontFamily": FONT_HEADLINE, "margin": "0",
                       "fontSize": "26px" if compact else "34px",
                       "fontWeight": "700", "lineHeight": "1.1", "color": accent},
            ),
        ],
        style={
            "backgroundColor": tint,
            "padding": "14px 12px" if compact else "20px 16px",
            "borderRadius": "12px",
            "border": f"2px solid {accent}",
            "borderTop": f"8px solid {accent}",
            "boxShadow": "0 2px 8px rgba(0,0,0,0.1)",
            "textAlign": "center",
        },
    )

# ======================================================================
# CROSS-CLOUD DATA SHARING COST (AWS <-> GCP)
# ======================================================================
# ======================================================================
# ENTER YOUR TABLE DETAILS HERE
# ======================================================================
WAREHOUSE_HTTP_PATH = os.environ.get("DATABRICKS_WAREHOUSE_HTTP_PATH", "")  # SQL warehouse HTTP path

# ---- AWS section (left card) ----------------------------------------
AWS_TABLE = "bronze_layer_prod.aws_misc.cost_and_usage_all_aws"   # <-- paste AWS table here (catalog.schema.table)
AWS_DATE_COLUMN = "line_item_usage_start_date"                     # <-- AWS date column
AWS_COST_COLUMN = "line_item_unblended_cost"                      # <-- AWS cost column

# ---- GCP section (right card) ---------------------------------------
GCP_TABLE = "bigquery_zero_etl_test.billing_data.gcp_billing_export_resource_v1_01afce_03673f_4a3880"  # <-- paste GCP table here (catalog.schema.table)
GCP_DATE_COLUMN = "usage_start_time"                # <-- GCP date column
GCP_COST_COLUMN = "cost"                      # <-- GCP cost column
# ======================================================================

TABLES = {
    "aws": {"table": AWS_TABLE, "date": AWS_DATE_COLUMN, "cost": AWS_COST_COLUMN, "placeholder": "catalog.schema.aws_table_name"},
    "gcp": {"table": GCP_TABLE, "date": GCP_DATE_COLUMN, "cost": GCP_COST_COLUMN, "placeholder": "catalog.schema.gcp_table_name"},
}


def _sample_costs(cloud: str, start: date, end: date):
    rows, d = [], start
    while d <= end:
        rng = random.Random(d.toordinal() * (1 if cloud == "aws" else 2))
        rows.append({"date": d, "cost": 800 + rng.random() * 800})
        d += timedelta(days=1)
    return rows

def get_cross_cloud_total():
    aws_rows = _sample_costs("aws", date.today() - timedelta(days=6), date.today())
    gcp_rows = _sample_costs("gcp", date.today() - timedelta(days=6), date.today())

    total = (
        sum(r["cost"] for r in aws_rows)
        + sum(r["cost"] for r in gcp_rows)
    )

    return f"${total:,.0f}"

def home_kpi_row(compact=False):
    """The 5 Home KPI cards. Used on Home and (compact) on the other dashboards."""
    return html.Div(
        [
            kpi_card("Month-to-Date Spend", "$1.84M", "#0B4F66", "#EAF3F7", compact),
            kpi_card("Forecast vs Budget", "+$80K", "#D9822B", "#FDF3E7", compact),
            kpi_card("Savings Identified", "$126K", "#2E9E5B", "#EAF6EF", compact),
            kpi_card("Tagged Resources", "91.6%", "#2F6FB5", "#EBF2FA", compact),
            kpi_card("Cross-Cloud Data Sharing Cost", get_cross_cloud_total(), "#8E44AD", "#F4ECF7", compact),
        ],
        style={
            "display": "grid",
            "gridTemplateColumns": "repeat(5, 1fr)",
            "gap": "10px" if compact else "15px",
            "marginBottom": "14px" if compact else "20px",
        },
    )

NAV_ITEMS = [
    ("home", "Home", TEAL, "white"),
    ("finops", "FinOps Dashboard", ORANGE, "white"),
    ("health", "Health CheckUP", LIGHT_GREEN, "#08394B"),
    ("attribution", "Attribution", FIERY_YELLOW, "#08394B"),
]


def nav_buttons(current):
    """Navigation buttons (same look as the Home buttons) for the other dashboards."""
    return html.Div(
        [
            html.Button(
                label,
                id={"type": "nav", "page": current, "target": target},
                n_clicks=0,
                style={
                    "backgroundColor": bg, "color": fg, "border": f"2px solid {bg}",
                    "padding": "10px 28px", "fontSize": "15px", "fontWeight": "bold",
                    "borderRadius": "10px", "cursor": "pointer",
                },
            )
            for target, label, bg, fg in NAV_ITEMS if target != current
        ],
        style={"display": "flex", "flexWrap": "wrap", "gap": "12px", "margin": "16px 0 14px 0"},
    )

def get_cloud_costs(cloud: str, start: date, end: date):
    return _sample_costs(cloud, start, end)

def _resolve_range(mode, start_date, end_date):
    today = date.today()
    if mode == "7d":
        return today - timedelta(days=6), today, None
    if mode == "month":
        return today.replace(day=1), today, None
    # custom
    if not start_date or not end_date:
        return None, None, "Select a start and end date."
    s, e = date.fromisoformat(start_date[:10]), date.fromisoformat(end_date[:10])
    if s > e:
        return None, None, "Start date must be on or before the end date."
    if (e - s).days > 365:
        return None, None, "Choose a range of 12 months or less."
    return s, e, None


def _empty_figure(message):
    fig = go.Figure()
    fig.add_annotation(text=message, showarrow=False, font=dict(size=16, color="#4A5B68", family=FONT))
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    fig.update_layout(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", margin=dict(l=0, r=0, t=0, b=0))
    return fig


SECTIONS = [
    {"id": "aws", "title": "AWS Data Sharing Cost", "subtitle": "AWS → GCP", "key": "aws_to_gcp", "color": ORANGE},
    {"id": "gcp", "title": "GCP Data Sharing Cost", "subtitle": "GCP → AWS", "key": "gcp_to_aws", "color": BLUE},
]

def cloud_card(sec):
    i, today = sec["id"], date.today()

    small = {"fontSize": "12px", "color": "#4A5B68", "margin": "0"}
    return html.Div(
        [
            html.Div(
                [
                    html.Div(
                        [
                            html.H3(sec["title"], style={"fontSize": "16px", "margin": "0", "color": TEAL}),
                            html.P(sec["subtitle"], style=small),
                        ]
                    ),
                    html.H2(id=f"cc-{i}-total", style={"fontFamily": FONT_HEADLINE, "fontSize": "24px", "margin": "0", "color": sec["color"]}),
                ],
                style={"display": "flex", "justifyContent": "space-between", "alignItems": "center"},
            ),
            html.P(id=f"cc-{i}-range-label", style={**small, "margin": "6px 0"}),

            dcc.RadioItems(
                id=f"cc-{i}-mode",
                options=[
                    {"label": "Last 7 days", "value": "7d"},
                    {"label": "This month", "value": "month"},
                    {"label": "Custom", "value": "custom"},
                ],
                value="7d",
                inline=True,
                style={"fontSize": "12px"},
                labelStyle={"marginRight": "14px"},
            ),

            html.Div(
                dcc.DatePickerRange(
                    id=f"cc-{i}-dates",
                    start_date=today - timedelta(days=6),
                    end_date=today,
                ),
                id=f"cc-{i}-date-wrap",
            ),

            dcc.Graph(id=f"cc-{i}-graph", config={"displayModeBar": False}, style={"height": "170px"}),
        ],
        style={
            "backgroundColor": "white",
            "padding": "14px 16px",
            "borderRadius": "12px",
            "boxShadow": "0 2px 8px rgba(0,0,0,0.1)",
            "border": BOX_BORDER,
        },
    )

def cross_cloud_sections():
    return html.Div(
        [cloud_card(s) for s in SECTIONS],
        style={
            "display": "grid",
            "gridTemplateColumns": "repeat(2, 1fr)",
            "gap": "20px",
            "marginBottom": "20px",
        },
    )

def register_cross_cloud_callbacks(app):

    for sec in SECTIONS:

        i = sec["id"]
        color = sec["color"]

        @app.callback(
            Output(f"cc-{i}-graph", "figure"),
            Output(f"cc-{i}-total", "children"),
            Output(f"cc-{i}-range-label", "children"),
            Output(f"cc-{i}-date-wrap", "style"),
            Input(f"cc-{i}-mode", "value"),
            Input(f"cc-{i}-dates", "start_date"),
            Input(f"cc-{i}-dates", "end_date"),
        )
        def update(mode, start_date, end_date, chart_id=i, chart_color=color):

            wrap_style = {
                "display": "block" if mode == "custom" else "none"
            }

            start, end, error = _resolve_range(
                mode,
                start_date,
                end_date
            )

            if error:
                return _empty_figure(error), "", "", wrap_style

            rows = get_cloud_costs(chart_id, start, end)

            vals = [r["cost"] for r in rows]

            fig = go.Figure(
                go.Bar(
                    x=[r["date"] for r in rows],
                    y=vals,
                    marker_color=chart_color
                )
            )

            fig.update_layout(height=170, margin=dict(l=40, r=10, t=5, b=25), font=dict(size=10), paper_bgcolor="white", plot_bgcolor="white")

            total = sum(vals)

            return (
                fig,
                f"${total:,.0f}",
                f"{start} - {end}",
                wrap_style,
            )
        

home_layout = html.Div(
    [

        # ==========================================================
        # HEADER (title left, logo right, one line)
        # ==========================================================
        html.Div(
            [
                html.Div(
                    [
                        html.H1(
                            "AGCO Dashboard",
                            style={
                                "color": "white",
                                "fontFamily": FONT_HEADLINE,
                                "fontSize": "34px",
                                "fontWeight": "bold",
                                "margin": "0",
                                "paddingBottom": "1px",
                            },
                        ),
                        html.P(
                            "Cloud Cost Management & Optimization",
                            style={
                                "color": "#DCE6EB",
                                "fontSize": "16px",
                                "marginTop": "5px",
                                "marginBottom": "0px",
                            },
                        ),
                    ]
                ),

                html.Img(
                    src="/assets/agco_logo.png",
                    style={
                        "height": "300px",
                        "width": "auto",
                        "margin": "-90px 0",
                        "marginLeft": "auto",
                        "flexShrink": "0",
                    },
                ),
            ],
            style={
                "backgroundColor": TEAL,
                "border": DARK_BORDER,
                "padding": "25px 40px",
                "borderRadius": "12px",
                "display": "flex",
                "flexWrap": "nowrap",
                "justifyContent": "space-between",
                "alignItems": "center",
                "marginBottom": "10px",
            },
        ),

        # ==========================================================
        # HERO SECTION
        # ==========================================================
        html.Div(
            [
                html.Div(
                    [
                        html.H2(
                            "Welcome to AGCO Dashboard Portal",
                            style={
                                "color": "white",
                                "fontFamily": FONT_HEADLINE,
                                "fontSize": "24px",
                                "fontWeight": "bold",
                                "marginTop": "0px",
                                "marginBottom": "8px",
                            },
                        ),
                        html.P(
                            "Monitor cloud spend, optimize costs, review attribution data, and run Health CheckUP assessments from a single location.",
                            style={
                                "color": "#DCE6EB",
                                "fontSize": "15px",
                                "marginBottom": "24px",
                                "lineHeight": "1.4",
                            },
                        ),

                        html.Div(
                            [
                                html.A(
                                    "Open FinOps Dashboard",
                                    id={"type": "nav", "page": "home", "target": "finops"}, n_clicks=0,
                                    target="_self",
                                    style={
                                        "display": "inline-block",
                                        "backgroundColor": ORANGE,
                                        "color": "white",
                                        "padding": "14px 36px",
                                        "fontSize": "16px",
                                        "borderRadius": "14px",
                                        "textDecoration": "none",
                                        "fontWeight": "bold",
                                        "border": f"2px solid {ORANGE}",
                                    },
                                ),

                                html.A(
                                    "Open Health CheckUP",
                                    id={"type": "nav", "page": "home", "target": "health"}, n_clicks=0,
                                    target="_self",
                                    style={
                                        "display": "inline-block",
                                        "backgroundColor": LIGHT_GREEN,
                                        "color": "#08394B",
                                        "padding": "14px 36px",
                                        "fontSize": "16px",
                                        "borderRadius": "14px",
                                        "textDecoration": "none",
                                        "fontWeight": "bold",
                                        "border": f"2px solid {LIGHT_GREEN}",
                                    },
                                ),

                                html.A(
                                    "Open Attribution",
                                    id={"type": "nav", "page": "home", "target": "attribution"}, n_clicks=0,
                                    target="_self",
                                    style={
                                        "display": "inline-block",
                                        "backgroundColor": FIERY_YELLOW,
                                        "color": "#08394B",
                                        "padding": "14px 36px",
                                        "fontSize": "16px",
                                        "borderRadius": "14px",
                                        "textDecoration": "none",
                                        "fontWeight": "bold",
                                        "border": f"2px solid {FIERY_YELLOW}",
                                    },
                                ),
                            ],
                            style={
                                "marginTop": "10px",
                                "display": "flex",
                                "flexWrap": "wrap",
                                "gap": "24px",
                            },
                        ),
                    ]
                )
            ],
            style={
                "backgroundColor": "#08394B",
                "border": DARK_BORDER,
                "padding": "30px 40px",
                "borderRadius": "12px",
                "marginBottom": "15px",
                "display": "flex",
                "alignItems": "center",
            },
        ),

        # ==========================================================
        # KPI SECTION
        # ==========================================================
        home_kpi_row(),

        # ==========================================================
        # CROSS-CLOUD DATA SHARING COST (AWS <-> GCP)
        # ==========================================================
        cross_cloud_sections(),

        # ==========================================================
        # NEEDS ATTENTION + HEALTH CHECKUP
        # ==========================================================
        html.Div(
            [

                # LEFT PANEL
                html.Div(
                    [
                        html.H3(
                            "Needs Attention",
                            style={"color": TEAL},
                        ),

                        html.Hr(),

                        html.P("⚠ Compute cost spike detected"),
                        html.P("⚠ Idle virtual machines identified"),
                        html.P("⚠ Storage growth trend increasing"),
                        html.P("✅ Reserved instance renewal available"),
                    ],
                    style={
                        "backgroundColor": "white",
                        "padding": "25px",
                        "borderRadius": "12px",
                        "boxShadow": "0 2px 8px rgba(0,0,0,0.1)",
                        "border": BOX_BORDER,
                    },
                ),

                # RIGHT PANEL
                html.Div(
                    [
                        html.H3(
                            "Health CheckUP",
                            style={"color": TEAL},
                        ),

                        html.Hr(),

                        html.H2(
                            "14",
                            style={
                                "fontFamily": FONT_HEADLINE,
                                "color": ORANGE,
                                "fontSize": "34px",
                            },
                        ),

                        html.P("Open Findings"),

                        html.A(
                            "Run Health CheckUP",
                            id={"type": "nav", "page": "home-card", "target": "health"}, n_clicks=0,
                            target="_self",
                            style={
                                "display": "inline-block",
                                "backgroundColor": TEAL,
                                "color": "white",
                                "padding": "8px 30px",
                                "borderRadius": "8px",
                                "textDecoration": "none",
                                "fontWeight": "bold",
                            },
                        ),
                    ],
                    style={
                        "backgroundColor": "white",
                        "padding": "25px",
                        "borderRadius": "12px",
                        "boxShadow": "0 2px 8px rgba(0,0,0,0.1)",
                        "border": BOX_BORDER,
                    },
                ),
            ],
            style={
                "display": "grid",
                "gridTemplateColumns": "repeat(2, 1fr)",
                "gap": "20px",
            },
        ),
    ],
    style={
        "backgroundColor": "#F3F5F7",
        "minHeight": "100vh",
        "padding": "20px",
        "fontFamily": FONT,
        "margin": "-8px",
    },
)

