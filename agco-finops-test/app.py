import os
import time
import requests
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestRegressor
from databricks import sql
import dash
from dash import dcc, html, Input, Output, State, ALL, no_update

from pages.home import home_layout, nav_buttons
from pages.home import register_cross_cloud_callbacks
# Importing these registers their own callbacks (via dash.callback).
from pages import attribution as attribution_page
from pages import healthcheck as health_page



import plotly.graph_objects as go
import dash_bootstrap_components as dbc
from databricks.sdk.core import Config
from databricks.sdk import WorkspaceClient


# ── TABLES ────────────────────────────────────────────────────────────────────
#TABLE   = "bronze_layer_prod.aws_misc.unified_cloud_costs_with_databricks2"
#TABLE = "gold_layer_prod.finops.unified_cloud_costs_with_databricks"
TABLE = "gold_layer_prod.finops.unified_cloud_costs_with_databricks_aws"
MAPPING     = "silver_layer_prod.reference_hub.gcp_projects_dbricks_mapping"
AWS_MAPPING = "silver_layer_prod.reference_hub.aws_accounts_dbricks_mapping"

# ── 🎨 AGCO BRAND COLOR SYSTEM ────────────────────────────────────────────────
C_RED        = "#A6192E"
C_AMBER      = "#F7941D"
C_WHITE      = "#FFFFFF"
C_BLACK      = "#000000"
C_DEEP_WATER = "#024051"
C_GREEN      = "#316B4F"
C_PLUM       = "#583962"
C_EARTH      = "#503D2E"
C_DW_T1      = "#095E75"
C_DW_T2      = "#63A1C6"
C_GF_T1      = "#437F62"
C_GF_T2      = "#8EC692"
C_PL_T1      = "#775682"
C_PL_T2      = "#C3B4C3"
C_EA_T1      = "#625246"
C_EA_T2      = "#BCA99A"
C_WHEAT_1    = "#DDD6C0"
C_WHEAT_2    = "#EFEBDF"
C_WHEAT_3    = "#F7F6F2"
C_GRAY_DARK  = "#373533"
C_GRAY_MID   = "#575654"
C_GRAY_MED   = "#7E7C79"
C_GRAY_LIGHT = "#B2B0AC"
C_GRAY_BG    = "#F8F7F7"

C_HEADER_BG  = C_DEEP_WATER
C_SIDEBAR_BG = C_DEEP_WATER
C_LIGHT      = C_WHEAT_3
C_KPI1_BG    = C_DEEP_WATER
C_KPI2_BG    = C_GREEN
C_KPI3_BG    = C_AMBER
C_KPI3_FONT  = C_GRAY_DARK
C_RUBY       = C_RED
C_BLUE       = C_DW_T1
C_TEAL       = C_GREEN
C_PURPLE     = C_PLUM

CHART_COLORS = [
    "#775682","#095E75","#437F62","#625246","#63A1C6",
    "#8EC692","#C3B4C3","#BCA99A","#583962","#316B4F",
    "#373533","#575654","#7E7C79","#A6A4A1","#B2B0AC",
    "#E3E3E3","#F8F7F7","#F7F6F2","#EFEBDF","#F7941D",
]

FONT_HEADLINE = "Noto Serif, Georgia, serif"
FONT_BODY     = "Barlow, Arial, sans-serif"
FONT_LABEL    = "Barlow, Arial, sans-serif"
FONT_SUBHEAD  = "Barlow, Arial, sans-serif"

GENIE_SPACE_ID = os.getenv("GENIE_SPACE_ID", "")
print(f">>> GENIE_SPACE_ID = '{GENIE_SPACE_ID}'")

os.environ.setdefault("DATABRICKS_WAREHOUSE_ID", "test")  # real value comes from app.yml when deployed
assert os.getenv('DATABRICKS_WAREHOUSE_ID'), "DATABRICKS_WAREHOUSE_ID must be set in app.yaml."


# ══════════════════════════════════════════════════════════════════════════════
# 🤖 GENIE API HELPERS — exact endpoints from official docs
# ══════════════════════════════════════════════════════════════════════════════

def genie_request(method: str, path: str, payload: dict = None) -> dict:
    """Uses SDK api_client — handles all Databricks auth automatically."""
    w = WorkspaceClient()
    if method == "POST":
        return w.api_client.do("POST", path, body=payload)
    else:
        return w.api_client.do("GET", path)


def genie_ask(conversation_id, question: str) -> tuple:
    """
    Start new conversation or send follow-up.
    Returns (conversation_id, message_id).

    Docs:
      Start:     POST /api/2.0/genie/spaces/{space_id}/start-conversation
      Follow-up: POST /api/2.0/genie/spaces/{space_id}/conversations/{conv_id}/messages
    """
    if not conversation_id:
        resp = genie_request(
            "POST",
            f"/api/2.0/genie/spaces/{GENIE_SPACE_ID}/start-conversation",
            {"content": question}
        )
        # docs: response has conversation.id + message.id
        conv_id    = resp["conversation"]["id"]
        message_id = resp["message"]["id"]
    else:
        resp = genie_request(
            "POST",
            f"/api/2.0/genie/spaces/{GENIE_SPACE_ID}/conversations/{conversation_id}/messages",
            {"content": question}
        )
        # docs: follow-up response has id at top level
        conv_id    = conversation_id
        message_id = resp["id"]
    return conv_id, message_id


def genie_get_message(conversation_id: str, message_id: str) -> dict:
    """
    Poll message status.
    GET /api/2.0/genie/spaces/{space_id}/conversations/{conv_id}/messages/{message_id}
    """
    return genie_request(
        "GET",
        f"/api/2.0/genie/spaces/{GENIE_SPACE_ID}"
        f"/conversations/{conversation_id}/messages/{message_id}"
    )


def _render_query_result(result: dict) -> html.Div:
    try:
        sr       = result.get("statement_response", {})
        manifest = sr.get("manifest", {})
        cols     = manifest.get("schema", {}).get("columns", [])
        columns  = [c["name"] for c in cols]
        rows_raw = sr.get("result", {}).get("data_array", [])

        if not columns or not rows_raw:
            return html.Div("✓ Query ran but returned no rows.",
                            style={"fontFamily": FONT_BODY, "fontSize": "12px",
                                   "color": C_GRAY_MED, "fontStyle": "italic"})

        # ── Build dataframe ───────────────────────────────────────────────
        df = pd.DataFrame(rows_raw[:200], columns=columns)

        # ── Detect column types ───────────────────────────────────────────
        numeric_cols = []
        text_cols    = []
        for c in columns:
            try:
                df[c] = pd.to_numeric(df[c])
                numeric_cols.append(c)
            except (ValueError, TypeError):
                text_cols.append(c)

        # ── Auto chart — always simple bar, one trace, AGCO colours ──────
        chart_div = html.Span()
        if numeric_cols:
            x_col  = text_cols[0] if text_cols else columns[0]
            y_col  = numeric_cols[0]

            # ✅ aggregate duplicate x values — eliminates stacking
            plot_df = (df.groupby(x_col, as_index=False)[y_col]
                         .sum()
                         .sort_values(y_col, ascending=False))
            n_bars  = len(plot_df)

            fig = go.Figure(go.Bar(
                x=plot_df[x_col],
                y=plot_df[y_col],
                marker_color=[CHART_COLORS[i % len(CHART_COLORS)]
                              for i in range(n_bars)],
                hovertemplate='<b>%{x}</b>: %{y:,.2f}<extra></extra>',
            ))

            fig.update_layout(
                plot_bgcolor=C_WHITE,
                paper_bgcolor=C_WHITE,
                font=dict(family=FONT_BODY, size=11, color=C_GRAY_DARK),
                height=max(320, min(480, n_bars * 32 + 100)),
                margin=dict(t=24, l=10, r=10, b=80),
                showlegend=False,
                xaxis=dict(
                    showgrid=False, zeroline=False,
                    tickangle=-30 if n_bars > 5 else 0,
                    automargin=True,
                    type="category",        # ✅ force categorical axis — no implicit stacking
                ),
                yaxis=dict(
                    showgrid=True, gridcolor=C_WHEAT_2,
                    zeroline=False, tickformat=",",
                ),
                bargap=0.3,
            )

            extra = (f"  ·  {len(numeric_cols)-1} more metric(s) in table"
                     if len(numeric_cols) > 1 else "")
            chart_div = html.Div([
                html.Div(f"📊 {y_col}{extra}", style={
                    "fontFamily": FONT_LABEL, "fontWeight": "700",
                    "fontSize": "10px", "textTransform": "uppercase",
                    "letterSpacing": "0.5px", "color": C_DW_T1,
                    "marginBottom": "4px",
                }),
                dcc.Graph(figure=fig, config={"displayModeBar": False},
                          style={"width": "100%"})
            ], style={"marginBottom": "12px"})

        # ── Data table — numeric cells rounded to 2 dp ────────────────────
        th_style = {
            "backgroundColor": C_DEEP_WATER, "color": C_WHITE,
            "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
            "textTransform": "uppercase", "letterSpacing": "0.5px",
            "padding": "8px 12px", "textAlign": "left",
        }
        header = html.Thead(html.Tr([
            html.Th(col, style=th_style) for col in columns
        ]))

        rows = []
        for i, row in enumerate(rows_raw[:100]):
            bg       = C_WHEAT_3 if i % 2 == 0 else C_WHITE
            td_style = {
                "padding": "6px 12px", "backgroundColor": bg,
                "fontFamily": FONT_BODY, "fontSize": "12px",
                "borderBottom": f"1px solid {C_WHEAT_2}",
            }
            cells = []
            for col_name, cell in zip(columns, row):
                # ✅ round numeric values to 2 decimal places
                if cell is None:
                    display = "—"
                else:
                    try:
                        num = float(cell)
                        display = f"{num:,.2f}"
                    except (ValueError, TypeError):
                        display = str(cell)
                cells.append(html.Td(display, style=td_style))
            rows.append(html.Tr(cells))

        note = html.Div(
            f"Showing 100 of {len(rows_raw)} rows",
            style={"fontFamily": FONT_BODY, "fontSize": "10px",
                   "color": C_GRAY_MED, "marginTop": "4px", "fontStyle": "italic"}
        ) if len(rows_raw) > 100 else html.Span()

        table_div = html.Div([
            html.Div("📋 Query results", style={
                "fontFamily": FONT_LABEL, "fontWeight": "700",
                "fontSize": "10px", "textTransform": "uppercase",
                "letterSpacing": "0.5px", "color": C_DW_T1,
                "marginBottom": "4px",
            }),
            dbc.Table(
                [header, html.Tbody(rows)],
                bordered=False, hover=True, responsive=True,
                style={"fontSize": "12px", "marginBottom": "4px",
                       "borderRadius": "6px", "overflow": "hidden"}
            ),
            note
        ], style={"marginBottom": "12px", "overflowX": "auto"})

        return html.Div([chart_div, table_div])

    except Exception as e:
        return html.Div(f"⚠ Could not render results: {e}",
                        style={"fontFamily": FONT_BODY, "fontSize": "12px",
                               "color": C_GRAY_MED})


def extract_genie_answer(resp: dict, conv_id: str, message_id: str) -> list:
    """
    Extract ALL content from attachments per docs:
      text.content        → natural language answer
      query.description   → italic summary
      query.query         → collapsible SQL block
      attachment_id       → chart + table from query-result endpoint
    """
    attachments = resp.get("attachments") or []
    elements    = []

    for att in attachments:

        # ── Natural language answer ───────────────────────────────────────
        if att.get("text"):
            content = att["text"].get("content", "").strip()
            if content:
                elements.append(
                    html.Div(content, style={
                        "fontFamily": FONT_BODY, "fontSize": "13px",
                        "lineHeight": "1.7", "whiteSpace": "pre-wrap",
                        "marginBottom": "10px",
                    })
                )

        # ── Query: description + SQL + chart + table ──────────────────────
        if att.get("query"):
            q           = att["query"]
            description = q.get("description", "").strip()
            sql_text    = q.get("query", "").strip()
            att_id      = att.get("attachment_id", "")

            if description:
                elements.append(
                    html.Div(description, style={
                        "fontFamily": FONT_BODY, "fontSize": "13px",
                        "lineHeight": "1.6", "color": C_GRAY_MID,
                        "marginBottom": "8px", "fontStyle": "italic",
                    })
                )

            if sql_text:
                elements.append(
                    html.Details([
                        html.Summary("🔍 View generated SQL", style={
                            "fontFamily": FONT_LABEL, "fontWeight": "700",
                            "fontSize": "10px", "textTransform": "uppercase",
                            "letterSpacing": "0.5px", "color": C_DW_T1,
                            "cursor": "pointer", "marginBottom": "6px",
                        }),
                        html.Pre(sql_text, style={
                            "backgroundColor": C_DEEP_WATER, "color": "#8EC692",
                            "fontFamily": "monospace", "fontSize": "11px",
                            "padding": "10px 14px", "borderRadius": "6px",
                            "overflowX": "auto", "whiteSpace": "pre-wrap",
                            "marginBottom": "10px",
                        })
                    ], style={"marginBottom": "10px"})
                )

            # ✅ fetch results → auto chart + table
            if att_id:
                try:
                    result = genie_request(
                        "GET",
                        f"/api/2.0/genie/spaces/{GENIE_SPACE_ID}"
                        f"/conversations/{conv_id}/messages/{message_id}"
                        f"/query-result/{att_id}"
                    )
                    elements.append(_render_query_result(result))
                except Exception as e:
                    elements.append(html.Div(
                        f"⚠ Could not fetch results: {e}",
                        style={"fontSize": "11px", "color": C_GRAY_MED,
                               "fontFamily": FONT_BODY}
                    ))

    return elements if elements else [
        html.Div("✓ Query completed. No response content returned.",
                 style={"fontFamily": FONT_BODY, "fontSize": "12px",
                        "color": C_GRAY_MED, "fontStyle": "italic"})
    ]


def _ai_bubble(text, is_error=False):
    return html.Div(
        html.Div([
            html.Span("🤖 ", style={"fontSize": "13px"}),
            html.Span(text, style={
                "fontFamily": FONT_BODY, "fontSize": "13px",
                "lineHeight": "1.6", "whiteSpace": "pre-wrap",
            }),
        ], style={
            "backgroundColor": C_RED if is_error else C_WHITE,
            "color":           C_WHITE if is_error else C_GRAY_DARK,
            "border":          f"1px solid {C_WHEAT_1}",
            "padding": "10px 14px", "borderRadius": "2px 12px 12px 12px",
            "display": "inline-block", "maxWidth": "88%",
            "boxShadow": "0 1px 4px rgba(0,0,0,0.08)",
        }),
        style={"textAlign": "left", "marginBottom": "10px", "padding": "0 8px"}
    )


def _ai_rich_bubble(elements: list):
    """Wraps multi-element Genie response in a chat bubble."""
    return html.Div(
        html.Div([
            html.Div([
                html.Span("🤖 ", style={"fontSize": "13px",
                                         "verticalAlign": "top",
                                         "marginRight": "4px",
                                         "flexShrink": "0"}),
                html.Div(elements, style={"flex": "1", "minWidth": "0"}),
            ], style={"display": "flex", "alignItems": "flex-start"}),
        ], style={
            "backgroundColor": C_WHITE,
            "border": f"1px solid {C_WHEAT_1}",
            "padding": "10px 14px",
            "borderRadius": "2px 12px 12px 12px",
            "maxWidth": "96%",
            "boxShadow": "0 1px 4px rgba(0,0,0,0.08)",
        }),
        style={"textAlign": "left", "marginBottom": "10px", "padding": "0 8px"}
    )


# ── SQL helper ────────────────────────────────────────────────────────────────
def sqlQuery(query: str) -> pd.DataFrame:
    cfg = Config()
    with sql.connect(
        server_hostname=cfg.host,
        http_path=f"/sql/1.0/warehouses/{os.getenv('DATABRICKS_WAREHOUSE_ID')}",
        credentials_provider=lambda: cfg.authenticate
    ) as connection:
        with connection.cursor() as cursor:
            cursor.execute(query)
            return cursor.fetchall_arrow().to_pandas()


# ── Load GCP mapping ──────────────────────────────────────────────────────────
try:
    gcp_db_mapping = sqlQuery(f"""
        SELECT databricks_workspace_id, databricks_workspace_name,
               gcp_project_id, gcp_project_name
        FROM {MAPPING}
    """)
    gcp_db_mapping['databricks_workspace_id'] = gcp_db_mapping['databricks_workspace_id'].astype(str)
    gcp_db_mapping['gcp_project_id']          = gcp_db_mapping['gcp_project_id'].astype(str)
    GCP_WORKSPACE_IDS = set(gcp_db_mapping['databricks_workspace_id'].dropna())
    GCP_PROJECT_IDS   = set(gcp_db_mapping['gcp_project_id'].dropna())
    WS_TO_GCP_PROJECT = dict(zip(gcp_db_mapping['databricks_workspace_id'],
                                  gcp_db_mapping['gcp_project_id']))
    WS_TO_WS_NAME     = dict(zip(gcp_db_mapping['databricks_workspace_id'],
                                  gcp_db_mapping['databricks_workspace_name']))
    print(f"GCP workspace mapping loaded: {len(GCP_WORKSPACE_IDS)} workspaces")
except Exception as e:
    print(f"Warning: Could not load GCP mapping: {e}")
    gcp_db_mapping    = pd.DataFrame()
    GCP_WORKSPACE_IDS = set()
    GCP_PROJECT_IDS   = set()
    WS_TO_GCP_PROJECT = {}
    WS_TO_WS_NAME     = {}


# ── Load AWS mapping ──────────────────────────────────────────────────────────
try:
    aws_db_mapping = sqlQuery(f"""
        SELECT databricks_workspace_id, databricks_workspace_name,
               aws_account_id, aws_account_name
        FROM {AWS_MAPPING}
    """)
    aws_db_mapping['databricks_workspace_id'] = aws_db_mapping['databricks_workspace_id'].astype(str)
    aws_db_mapping['aws_account_id']          = aws_db_mapping['aws_account_id'].astype(str)
    AWS_WORKSPACE_IDS = set(aws_db_mapping['databricks_workspace_id'].dropna())
    AWS_ACCOUNT_IDS   = set(aws_db_mapping['aws_account_id'].dropna())
    WS_TO_AWS_ACCOUNT = dict(zip(aws_db_mapping['databricks_workspace_id'],
                                  aws_db_mapping['aws_account_id']))
    WS_TO_AWS_WS_NAME = dict(zip(aws_db_mapping['databricks_workspace_id'],
                                  aws_db_mapping['databricks_workspace_name']))
    print(f"AWS workspace mapping loaded: {len(AWS_WORKSPACE_IDS)} workspaces")
except Exception as e:
    print(f"Warning: Could not load AWS mapping: {e}")
    aws_db_mapping    = pd.DataFrame()
    AWS_WORKSPACE_IDS = set()
    AWS_ACCOUNT_IDS   = set()
    WS_TO_AWS_ACCOUNT = {}
    WS_TO_AWS_WS_NAME = {}


# ── Load cost data ────────────────────────────────────────────────────────────
try:
    data = sqlQuery(f"""
        SELECT
            CAST(usage_start_date AS DATE)          AS day,
            DATE_TRUNC('month', usage_start_date)   AS month,
            usage_account_id, usage_account_name, platform_name,
            environment_name, billing_entity, service_code, legal_entity,
            SUM(CASE WHEN net_unblended_cost IS NOT NULL THEN net_unblended_cost
                     ELSE blended_cost END)                          AS total_cost,
            SUM(CASE WHEN billing_entity = 'AWS Marketplace'
                          AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                     WHEN billing_entity = 'AWS Marketplace' THEN blended_cost
                     ELSE 0 END)                                     AS marketplace_cost,
            SUM(CASE WHEN billing_entity = 'AWS'
                          AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                     WHEN billing_entity = 'AWS' THEN blended_cost
                     ELSE 0 END)                                     AS aws_cost,
            SUM(CASE WHEN billing_entity = 'GCP'
                          AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                     WHEN billing_entity = 'GCP' THEN blended_cost
                     ELSE 0 END)                                     AS gcp_cost,
            SUM(CASE WHEN billing_entity = 'Databricks'
                          AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                     WHEN billing_entity = 'Databricks' THEN blended_cost
                     ELSE 0 END)                                     AS databricks_cost
        FROM {TABLE}
        WHERE usage_start_date IS NOT NULL
        GROUP BY 1,2,3,4,5,6,7,8,9
        ORDER BY 1,3
    """)
    data['day']              = pd.to_datetime(data['day']).dt.tz_localize(None)
    data['month']            = pd.to_datetime(data['month']).dt.tz_localize(None)
    data['usage_account_id'] = data['usage_account_id'].astype(str)
    data['db_host_cloud'] = data.apply(
        lambda r: ('GCP' if r['billing_entity'] == 'Databricks'
                         and r['usage_account_id'] in GCP_WORKSPACE_IDS
                   else 'AWS' if r['billing_entity'] == 'Databricks'
                         and (r['usage_account_id'] in AWS_WORKSPACE_IDS
                              or not AWS_WORKSPACE_IDS)
                   else None if r['billing_entity'] == 'Databricks'
                   else None), axis=1)
    data['service_display'] = data.apply(
        lambda r: (r['legal_entity']
                   if r['billing_entity'] == 'AWS Marketplace'
                   and pd.notna(r['legal_entity'])
                   and str(r['legal_entity']).strip() != ''
                   else r['service_code']), axis=1)
    print(f"Data shape: {data.shape}")
except Exception as e:
    print(f"An error occurred: {str(e)}")
    data = pd.DataFrame(columns=[
        'day','month','usage_account_id','usage_account_name','platform_name',
        'environment_name','billing_entity','service_code','legal_entity',
        'service_display','db_host_cloud',
        'total_cost','marketplace_cost','aws_cost','gcp_cost','databricks_cost'
    ])

BILLING_COST_MAP = {
    "All (Default)":   "Cost ($)",
    "AWS":             "AWS Cost ($)",
    "AWS Marketplace": "Marketplace Cost ($)",
    "GCP":             "GCP Cost ($)",
    "Databricks":      "Databricks Cost ($)",
}





def make_options(series):
    return [{"label": v, "value": v} for v in sorted(series.dropna().unique())]


min_date      = data['day'].min().date() if not data.empty else pd.Timestamp("2024-01-01").date()
max_date      = data['day'].max().date() if not data.empty else pd.Timestamp("2024-12-31").date()
default_start = max((pd.Timestamp(max_date) - pd.DateOffset(months=18)).date(), min_date)


def get_service_col(billing_entity):
    if billing_entity == 'AWS Marketplace': return 'legal_entity'
    if billing_entity == 'All (Default)':   return 'service_display'
    return 'service_code'


def get_service_label(billing_entity):
    if billing_entity == 'AWS Marketplace': return 'Vendor / Legal Entity'
    if billing_entity == 'Databricks':      return 'Product / SKU'
    return 'Service'


def _normalize_be(store):
    """Normalize billing_entity from store to a plain list."""
    be = store.get('billing_entity', [])
    if isinstance(be, str):
        return [be] if be and be != 'All (Default)' else []
    return be if be else []


def _effective_be(store):
    """Return effective single billing entity string for display logic.
    When exactly one entity is selected returns that name;
    otherwise returns 'All (Default)' for generic display."""
    be = _normalize_be(store)
    return be[0] if len(be) == 1 else 'All (Default)'


def _be_display_label(store):
    """Human-readable billing entity label for UI."""
    be = _normalize_be(store)
    return ', '.join(be) if be else 'All providers'


def filter_data(store):
    dff = data.copy()
    if store.get('start_date'):
        dff = dff[dff['day'] >= pd.to_datetime(store['start_date']).tz_localize(None)]
    if store.get('end_date'):
        dff = dff[dff['day'] <= pd.to_datetime(store['end_date']).tz_localize(None)]
    be = _normalize_be(store)
    if be:
        dff = dff[dff['billing_entity'].isin(be)]
    if store.get('platforms'):
        dff = dff[dff['platform_name'].isin(store['platforms'])]
    if store.get('envs'):
        dff = dff[dff['environment_name'].isin(store['envs'])]
    if store.get('accounts'):
        dff = dff[dff['usage_account_name'].isin(store['accounts'])]
    return dff


def build_provider_agg(dff):
    cost_col   = 'total_cost'
    aws_native = dff[dff['billing_entity'] == 'AWS'][cost_col].sum()
    gcp_native = dff[dff['billing_entity'] == 'GCP'][cost_col].sum()
    mp_total   = dff[dff['billing_entity'] == 'AWS Marketplace'][cost_col].sum()
    db_on_gcp  = dff[(dff['billing_entity'] == 'Databricks') & (dff['db_host_cloud'] == 'GCP')][cost_col].sum()
    db_on_aws  = dff[(dff['billing_entity'] == 'Databricks') & (dff['db_host_cloud'] == 'AWS')][cost_col].sum()
    db_other   = dff[(dff['billing_entity'] == 'Databricks') & (dff['db_host_cloud'].isna())][cost_col].sum()
    aws_total  = aws_native + db_on_aws
    gcp_total  = gcp_native + db_on_gcp
    labels, values = [], []
    if aws_total > 0: labels.append('AWS (incl. Databricks on AWS)' if db_on_aws > 0 else 'AWS'); values.append(aws_total)
    if gcp_total > 0: labels.append('GCP (incl. Databricks on GCP)' if db_on_gcp > 0 else 'GCP'); values.append(gcp_total)
    if mp_total > 0:  labels.append('AWS Marketplace'); values.append(mp_total)
    if db_other > 0:  labels.append('Databricks (unmapped)'); values.append(db_other)
    return labels, values


def forecast_next_n(monthly_series, n=3):
    if len(monthly_series) < 4:
        return pd.DataFrame(columns=['month','forecast_mean','forecast_lower','forecast_upper'])
    last5  = monthly_series.iloc[-5:] if len(monthly_series) >= 5 else monthly_series
    w      = np.arange(1, len(last5)+1, dtype=float); w = w/w.sum()
    anchor = float(np.dot(w, last5.values.astype(float)))
    clamp_lo, clamp_hi = anchor*0.90, anchor*1.10
    band_lo,  band_hi  = anchor*0.70, anchor*1.30
    train_series = monthly_series.iloc[-7:] if len(monthly_series) >= 7 else monthly_series
    vals, n_train = train_series.values.astype(float), len(train_series)
    X = np.column_stack([np.arange(n_train),
                         np.sin(2*np.pi*train_series.index.month/12),
                         np.cos(2*np.pi*train_series.index.month/12)])
    sample_w = np.exp(np.linspace(0,2,n_train)); sample_w /= sample_w.sum()
    rf = RandomForestRegressor(n_estimators=200, max_depth=3, min_samples_leaf=2, random_state=42)
    rf.fit(X, vals, sample_weight=sample_w)
    results = []
    for i in range(n):
        nm   = monthly_series.index[-1] + pd.DateOffset(months=i+1)
        xp   = np.array([[n_train+i, np.sin(2*np.pi*nm.month/12), np.cos(2*np.pi*nm.month/12)]])
        tp   = np.array([t.predict(xp)[0] for t in rf.estimators_])
        mean = float(np.clip(tp.mean(), clamp_lo, clamp_hi))
        ci   = anchor*0.20*(1.0+i*0.15)
        results.append({'month': nm, 'forecast_mean': mean,
                         'forecast_lower': max(0, float(np.clip(mean-ci, band_lo, mean))),
                         'forecast_upper': float(np.clip(mean+ci, mean, band_hi))})
    return pd.DataFrame(results)


def compute_yoy(monthly_kpi, cost_col, latest_year):
    curr_months = monthly_kpi[monthly_kpi['year'] == latest_year]
    prev_months = monthly_kpi[monthly_kpi['year'] == latest_year-1]
    if prev_months.empty: return "New ✦", None, C_AMBER
    curr_yr               = curr_months[cost_col].sum()
    curr_month_nums       = set(curr_months['month_key'].dt.month)
    prev_comparable       = prev_months[prev_months['month_key'].dt.month.isin(curr_month_nums)]
    prev_comparable_total = prev_comparable[cost_col].sum()
    if prev_comparable_total == 0: return "N/A", None, None
    yoy_pct    = (curr_yr - prev_comparable_total) / prev_comparable_total * 100
    yoy_val    = f"{abs(yoy_pct):.1f}%"
    yoy_arrow  = "▲" if yoy_pct > 0 else "▼"
    yoy_acolor = "#C0392B" if yoy_pct > 0 else "#27AE60"
    return yoy_val, yoy_arrow, yoy_acolor


# ── App ───────────────────────────────────────────────────────────────────────
app = dash.Dash(
    __name__,
    external_stylesheets=[
        dbc.themes.BOOTSTRAP,
        "https://fonts.googleapis.com/css2?family=Barlow:wght@400;500;600;700&family=Noto+Serif:wght@400;700&display=swap",
    ],
    title="AGCO FinOps Dashboard",
    suppress_callback_exceptions=True
)

register_cross_cloud_callbacks(app)

LBL = {
    "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
    "textTransform": "uppercase", "letterSpacing": "0.8px",
    "lineHeight": "1.25", "color": "#B0C8E8",
    "marginTop": "14px", "marginBottom": "4px",
}
SUBHEAD_STYLE = {
    "fontFamily": FONT_SUBHEAD, "fontWeight": "600",
    "fontSize": "13px", "lineHeight": "1.4", "color": "#2C3E50",
}
BODY_STYLE = {"fontFamily": FONT_BODY, "fontWeight": "400", "fontSize": "13px", "lineHeight": "1.4"}
DD         = {"fontFamily": FONT_BODY, "fontSize": "12px", "marginBottom": "4px"}


def base_layout(margin=None):
    return dict(
        plot_bgcolor=C_WHITE, paper_bgcolor=C_WHITE,
        font=dict(family=FONT_BODY, size=12, color=C_GRAY_DARK),
        margin=margin or dict(t=30, l=10, r=10, b=30),
        xaxis=dict(showgrid=True, gridcolor=C_WHEAT_2, zeroline=False),
    )


def empty_fig(title="No data for selected filters"):
    fig = go.Figure()
    fig.update_layout(**base_layout(), title=title,
                      yaxis=dict(showgrid=True, gridcolor=C_WHEAT_2, zeroline=False))
    return fig


def apply_line_layout(fig, granularity="month"):
    layout = base_layout()
    layout['yaxis'] = dict(showgrid=True, gridcolor=C_WHEAT_2, zeroline=False, autorange=True)
    layout['yaxis_tickprefix'] = '$'; layout['yaxis_tickformat'] = ','
    layout['xaxis'] = dict(showgrid=True, gridcolor=C_WHEAT_2, zeroline=False,
                           tickformat="%b %d\n%Y" if granularity == "day" else "%b %Y",
                           tickangle=-30)
    fig.update_layout(**layout)
    return fig


def build_service_bar(svc_df, cost_label):
    n = len(svc_df); bar_h = max(320, n*32+60)
    fig = go.Figure(go.Bar(
        x=svc_df[cost_label], y=svc_df['Service'], orientation='h',
        marker_color=[CHART_COLORS[i % len(CHART_COLORS)] for i in range(n)],
        hovertemplate='%{y}: $%{x:,.0f}<extra></extra>'
    ))
    layout = base_layout(margin=dict(t=20, l=10, r=20, b=20))
    layout['yaxis']            = dict(showgrid=False, automargin=True, zeroline=False)
    layout['xaxis_tickprefix'] = '$'; layout['xaxis_tickformat'] = ','
    layout['yaxis_title'] = ''; layout['height'] = bar_h
    fig.update_layout(**layout)
    return fig


def build_pie(labels, values):
    fig = go.Figure(go.Pie(
        labels=labels, values=values, hole=0.5,
        marker=dict(colors=CHART_COLORS[:len(labels)], line=dict(color=C_WHITE, width=2)),
        textinfo='percent',
        hovertemplate='%{label}: $%{value:,.0f} (%{percent})<extra></extra>',
        textfont=dict(size=11, family=FONT_BODY),
        domain=dict(x=[0.05, 0.75], y=[0.05, 0.95]),
    ))
    fig.update_layout(
        plot_bgcolor=C_WHITE, paper_bgcolor=C_WHITE,
        font=dict(family=FONT_BODY, size=11, color=C_GRAY_DARK),
        margin=dict(t=10, l=10, r=10, b=10), showlegend=True,
        legend=dict(orientation="v", x=0.78, y=0.5,
                    xanchor="left", yanchor="middle",
                    font=dict(size=10, family=FONT_BODY)),
    )
    return fig


def kpi_box(title, value, arrow=None, arrow_color=None, bg=C_KPI1_BG, font_color=C_WHITE):
    return dbc.Col(
        html.Div([
            html.Div(title, style={
                "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
                "textTransform": "uppercase", "letterSpacing": "1.2px",
                "lineHeight": "1.25", "marginBottom": "8px",
                "textAlign": "center", "color": font_color, "opacity": "0.85"
            }),
            html.Div([
                html.Span(value, style={"fontFamily": FONT_HEADLINE, "fontSize": "26px",
                                        "fontWeight": "700", "color": font_color}),
                html.Span(f" {arrow}", style={"fontFamily": FONT_BODY, "fontSize": "20px",
                                               "fontWeight": "bold", "color": arrow_color,
                                               "marginLeft": "6px"}) if arrow else html.Span()
            ], style={"display": "flex", "alignItems": "center", "justifyContent": "center"})
        ], style={"backgroundColor": bg, "border": "none", "borderRadius": "12px",
                  "padding": "16px 20px", "boxShadow": "0 4px 15px rgba(0,0,0,0.12)",
                  "textAlign": "center"}),
        width=4
    )


def zoom_btn(btn_id):
    return html.Button("⛶ Expand", id=btn_id, n_clicks=0, style={
        "position": "absolute", "top": "6px", "right": "6px", "zIndex": "10",
        "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
        "textTransform": "uppercase", "letterSpacing": "0.5px",
        "padding": "3px 8px", "backgroundColor": C_AMBER, "color": C_GRAY_DARK,
        "border": "none", "borderRadius": "4px", "cursor": "pointer", "opacity": "0.9"
    })


def make_modal(modal_id, title, filter_id, filter_options, filter_placeholder,
               graph_id_bar, graph_id_line):
    return dbc.Modal([
        dbc.ModalHeader(
            dbc.ModalTitle(title, style={"fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                                          "fontSize": "16px", "color": C_WHITE}),
            style={"backgroundColor": C_HEADER_BG, "borderBottom": f"3px solid {C_AMBER}"}
        ),
        dbc.ModalBody([
            dbc.Row([dbc.Col([
                html.Label("Filter", style={**SUBHEAD_STYLE, "marginBottom": "4px"}),
                dcc.Dropdown(id=filter_id, options=filter_options, value=[], multi=True,
                             placeholder=filter_placeholder,
                             style={"fontFamily": FONT_BODY, "fontSize": "13px"})
            ], width=12)], className="mb-3"),
            dbc.Row([
                dbc.Col([html.Div("Total spend", style={**SUBHEAD_STYLE, "marginBottom": "4px", "color": C_PLUM}),
                         dcc.Graph(id=graph_id_bar, style={"height": "45vh"})], width=5),
                dbc.Col([html.Div("Trend", style={**SUBHEAD_STYLE, "marginBottom": "4px", "color": C_PLUM}),
                         dcc.Graph(id=graph_id_line, style={"height": "45vh"})], width=7),
            ])
        ], style={"backgroundColor": C_LIGHT}),
        dbc.ModalFooter(
            dbc.Button("Close", id=f"{modal_id}-close", n_clicks=0, style={
                "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
                "textTransform": "uppercase", "letterSpacing": "0.5px",
                "backgroundColor": C_AMBER, "color": C_GRAY_DARK, "border": "none"
            }),
            style={"backgroundColor": C_HEADER_BG}
        )
    ], id=modal_id, is_open=False, size="xl", scrollable=True, backdrop="static", keyboard=False)


def toggle_style(active):
    base = {
        "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
        "textTransform": "uppercase", "letterSpacing": "0.6px",
        "padding": "4px 14px", "border": "none", "borderRadius": "4px",
        "cursor": "pointer", "transition": "all 0.2s"
    }
    base.update({"backgroundColor": C_DEEP_WATER, "color": C_WHITE} if active
                else {"backgroundColor": C_WHEAT_2, "color": C_GRAY_MID})
    return base


# ── Layout ────────────────────────────────────────────────────────────────────
# ── FinOps page header (each page carries its own header) ─────────────────────
finops_header = dbc.Row([dbc.Col(
        html.Div([
            html.H2("FinOps Dashboard", style={
                "fontFamily": FONT_HEADLINE, "fontWeight": "400", "fontSize": "24px",
                "letterSpacing": "0.3px", "color": C_WHITE, "margin": "0",
                "padding": "0 0 0 32px", "alignSelf": "center",
            }),
            html.Img(src="/assets/agco_logo.png", style={
                "height": "150px", "width": "auto", "display": "block",
                "objectFit": "contain", "flexShrink": "0", "padding": "6px 20px 6px 0",
            }),
        ], style={
            "backgroundColor": C_HEADER_BG, "borderBottom": f"3px solid {C_AMBER}",
            "boxShadow": "0 2px 12px rgba(0,0,0,0.25)",
            "display": "flex", "flexDirection": "row",
            "alignItems": "center", "justifyContent": "space-between",
            "height": "74px", "padding": "0", "overflow": "visible",
        })
    , width=12)])


app.layout = dbc.Container([

    # Which page is showing (navigation = the buttons on each page)
    dcc.Store(id="current-page", data="home"),

    # ── Service modal ─────────────────────────────────────────────────────────
    dbc.Modal([
        dbc.ModalHeader(
            dbc.ModalTitle("Cost by service — detailed view",
                           style={"fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                                  "fontSize": "16px", "color": C_WHITE}),
            style={"backgroundColor": C_HEADER_BG, "borderBottom": f"3px solid {C_AMBER}"}
        ),
        dbc.ModalBody([
            dbc.Row([dbc.Col([
                html.Label("Filter services", style={**SUBHEAD_STYLE, "marginBottom": "4px"}),
                dcc.Dropdown(id="modal-service-filter", options=[], value=[], multi=True,
                             placeholder="Filter services...",
                             style={"fontFamily": FONT_BODY, "fontSize": "13px"})
            ], width=12)], className="mb-3"),
            dbc.Row([
                dbc.Col([html.Div("Cost share by service",
                                   style={**SUBHEAD_STYLE, "marginBottom": "4px", "color": C_GREEN}),
                         dcc.Graph(id="modal-service-pie", style={"height": "50vh"})], width=5),
                dbc.Col([html.Div("Trend",
                                   style={**SUBHEAD_STYLE, "marginBottom": "4px", "color": C_PLUM}),
                         dcc.Graph(id="modal-service-line", style={"height": "50vh"})], width=7),
            ])
        ], style={"backgroundColor": C_LIGHT}),
        dbc.ModalFooter(
            dbc.Button("Close", id="modal-service-close", n_clicks=0, style={
                "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
                "textTransform": "uppercase", "letterSpacing": "0.5px",
                "backgroundColor": C_AMBER, "color": C_GRAY_DARK, "border": "none"
            }),
            style={"backgroundColor": C_HEADER_BG}
        )
    ], id="modal-service", is_open=False, size="xl", scrollable=True,
       backdrop="static", keyboard=False),

    make_modal("modal-platform", "Spend by platform — detailed view",
               "modal-platform-filter", make_options(data['platform_name']),
               "Filter platforms...", "modal-platform-bar", "modal-platform-line"),

    # ── Provider modal ────────────────────────────────────────────────────────
    dbc.Modal([
        dbc.ModalHeader(
            dbc.ModalTitle("Spend by cloud provider — detailed view",
                           style={"fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                                  "fontSize": "16px", "color": C_WHITE}),
            style={"backgroundColor": C_HEADER_BG, "borderBottom": f"3px solid {C_AMBER}"}
        ),
        dbc.ModalBody([
            dbc.Row([dbc.Col([
                html.Label("Filter", style={**SUBHEAD_STYLE, "marginBottom": "4px"}),
                dcc.Dropdown(id="modal-provider-filter",
                             options=make_options(data[data['billing_entity'] != 'Databricks']['billing_entity']),
                             value=[], multi=True, placeholder="Filter providers...",
                             style={"fontFamily": FONT_BODY, "fontSize": "13px"})
            ], width=12)], className="mb-3"),
            dbc.Row([
                dbc.Col([html.Div("Total spend",
                                   style={**SUBHEAD_STYLE, "marginBottom": "4px", "color": C_PLUM}),
                         dcc.Graph(id="modal-provider-bar", style={"height": "40vh"})], width=5),
                dbc.Col([html.Div(id="modal-provider-trend-title",
                                   style={**SUBHEAD_STYLE, "marginBottom": "4px", "color": C_PLUM}),
                         dcc.Graph(id="modal-provider-line", style={"height": "40vh"})], width=7),
            ]),
            html.Div(id="modal-provider-db-table", style={"marginTop": "16px"})
        ], style={"backgroundColor": C_LIGHT}),
        dbc.ModalFooter(
            dbc.Button("Close", id="modal-provider-close", n_clicks=0, style={
                "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
                "textTransform": "uppercase", "letterSpacing": "0.5px",
                "backgroundColor": C_AMBER, "color": C_GRAY_DARK, "border": "none"
            }),
            style={"backgroundColor": C_HEADER_BG}
        )
    ], id="modal-provider", is_open=False, size="xl", scrollable=True,
       backdrop="static", keyboard=False),

    # ── Drill-through modal ───────────────────────────────────────────────────
    dbc.Modal([
        dbc.ModalHeader(
            dbc.ModalTitle(id="drill-modal-title",
                           style={"fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                                  "fontSize": "16px", "color": C_WHITE}),
            style={"backgroundColor": C_HEADER_BG, "borderBottom": f"3px solid {C_AMBER}"}
        ),
        dbc.ModalBody([
            dcc.Loading(id="drill-loading", type="circle", color=C_AMBER,
                        children=html.Div(id="drill-modal-table", style={"minHeight": "120px"}))
        ], style={"backgroundColor": C_LIGHT, "padding": "16px"}),
        dbc.ModalFooter(
            dbc.Button("Close", id="drill-modal-close", n_clicks=0, style={
                "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
                "textTransform": "uppercase", "letterSpacing": "0.5px",
                "backgroundColor": C_AMBER, "color": C_GRAY_DARK, "border": "none"
            }),
            style={"backgroundColor": C_HEADER_BG}
        )
    ], id="drill-modal", is_open=False, size="lg", scrollable=True,
       backdrop="static", keyboard=False),

    # ── 🤖 AI Chat Modal ──────────────────────────────────────────────────────
    dbc.Modal([
        dbc.ModalHeader(
            html.Div([
                html.Div([
                    html.Span("🤖", style={"fontSize": "22px", "marginRight": "10px"}),
                    html.Div([
                        html.Div("AGCO FinOps AI", style={
                            "fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                            "fontSize": "16px", "color": C_WHITE, "lineHeight": "1.2"
                        }),
                        html.Div("Powered by Databricks Genie", style={
                            "fontFamily": FONT_BODY, "fontSize": "10px",
                            "color": C_AMBER, "letterSpacing": "0.3px"
                        }),
                    ])
                ], style={"display": "flex", "alignItems": "center"}),
                html.Button("🗑 Clear", id="ai-clear-btn", n_clicks=0, style={
                    "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
                    "textTransform": "uppercase", "letterSpacing": "0.5px",
                    "backgroundColor": "rgba(247,148,29,0.15)",
                    "color": C_AMBER, "border": f"1px solid {C_AMBER}",
                    "borderRadius": "6px", "padding": "4px 10px", "cursor": "pointer",
                    "marginRight": "8px",
                }),
            ], style={"display": "flex", "alignItems": "center",
                      "justifyContent": "space-between", "width": "100%"}),
            style={"backgroundColor": C_DEEP_WATER, "borderBottom": f"3px solid {C_AMBER}"},
            close_button=True,
        ),
        dbc.ModalBody([
            html.Div([
                html.Div("Try asking:", style={
                    "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
                    "textTransform": "uppercase", "letterSpacing": "0.8px",
                    "color": C_GRAY_MED, "marginBottom": "6px"
                }),
                html.Div([
                    html.Button(prompt, id={"type": "ai-suggestion", "index": i},
                                n_clicks=0, style={
                        "fontFamily": FONT_BODY, "fontSize": "11px",
                        "backgroundColor": C_WHITE, "color": C_DW_T1,
                        "border": f"1px solid {C_DW_T1}", "borderRadius": "20px",
                        "padding": "4px 12px", "marginRight": "6px",
                        "marginBottom": "6px", "cursor": "pointer", "transition": "all 0.2s",
                    }) for i, prompt in enumerate([
                        "What are my top 5 services by cost?",
                        "Show me month-over-month trend",
                        "Which accounts are growing fastest?",
                        "Summarise last 3 months spend",
                    ])
                ], style={"display": "flex", "flexWrap": "wrap"}),
                html.Hr(style={"borderColor": C_WHEAT_1, "margin": "10px 0 6px 0"}),
            ], id="ai-suggestions-area"),
            html.Div(
                id="ai-chat-messages",
                children=[
                    html.Div([
                        html.Span("🤖 ", style={"fontSize": "15px"}),
                        html.Span(
                            "Hi! I'm your FinOps AI assistant. "
                            "Ask me anything about your cloud costs — "
                            "trends, anomalies, top spenders, or forecasts.",
                            style={"fontFamily": FONT_BODY, "fontSize": "13px", "lineHeight": "1.6"}
                        ),
                    ], style={
                        "backgroundColor": C_WHEAT_2, "padding": "12px 16px",
                        "borderRadius": "2px 12px 12px 12px", "display": "inline-block",
                        "maxWidth": "88%", "marginBottom": "10px",
                    })
                ],
                style={"overflowY": "auto", "height": "500px", "padding": "8px 4px",
                       "display": "flex", "flexDirection": "column"}
            ),
            html.Div(id="ai-typing-indicator", children="", style={
                "fontFamily": FONT_BODY, "fontSize": "12px", "color": C_GRAY_MED,
                "padding": "4px 8px", "minHeight": "22px", "fontStyle": "italic",
            }),
        ], style={"backgroundColor": C_WHEAT_3, "padding": "16px 20px"}),
        dbc.ModalFooter(
            html.Div([
                dcc.Input(
                    id="ai-chat-input", type="text",
                    placeholder="Ask about your cloud costs...",
                    debounce=False, n_submit=0,
                    style={
                        "fontFamily": FONT_BODY, "fontSize": "13px", "flex": "1",
                        "border": f"1px solid {C_WHEAT_1}", "borderRadius": "8px",
                        "padding": "10px 14px", "outline": "none",
                        "backgroundColor": C_WHITE, "color": C_GRAY_DARK,
                        "boxShadow": "inset 0 1px 3px rgba(0,0,0,0.06)",
                    }
                ),
                html.Button("Send ➤", id="ai-send-btn", n_clicks=0, style={
                    "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
                    "textTransform": "uppercase", "letterSpacing": "0.5px",
                    "marginLeft": "10px", "flexShrink": "0",
                    "backgroundColor": C_AMBER, "color": C_GRAY_DARK,
                    "border": "none", "borderRadius": "8px", "padding": "10px 20px",
                    "cursor": "pointer", "boxShadow": "0 2px 8px rgba(247,148,29,0.3)",
                }),
            ], style={"display": "flex", "alignItems": "center", "width": "100%"}),
            style={"backgroundColor": C_WHITE, "borderTop": f"2px solid {C_WHEAT_1}",
                   "padding": "12px 20px"}
        ),
    ], id="ai-chat-modal", is_open=False, size="lg", scrollable=False,
       backdrop=False, keyboard=True,
       style={"pointerEvents": "none"},
       contentClassName="ai-modal-content",
    ),

    dcc.Store(id='filter-store',             data={}),
    dcc.Store(id='granularity-store',         data='month'),
    dcc.Store(id='ai-conversation-store',     data={"conversation_id": None, "history": []}),
    dcc.Store(id='ai-pending-message-store',  data={"conversation_id": None, "message_id": None}),
    dcc.Store(id='data-version', data=0),
    dcc.Interval(id='ai-poll-interval', interval=2500, n_intervals=0, disabled=True),

    html.Div(id="panel-finops", style={"display": "none"}, children=[
    finops_header,
    dbc.Row([

        # ── Sidebar ───────────────────────────────────────────────────────────
        dbc.Col([
            html.Div([
                html.Div("⚙ Filters", style={
                    "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "11px",
                    "textTransform": "uppercase", "letterSpacing": "2px",
                    "lineHeight": "1.25", "color": C_AMBER,
                }),
                html.Button("↺", id="refresh-btn", n_clicks=0,
                    title="Refresh dashboard data",
                    style={
                        "backgroundColor": C_DW_T1,
                        "border": f"1px solid {C_DW_T2}",
                        "color": C_WHITE,
                        "fontSize": "13px",
                        "fontWeight": "700",
                        "cursor": "pointer",
                        "padding": "2px 7px",
                        "lineHeight": "1.4",
                        "borderRadius": "6px",
                        "boxShadow": "0 1px 4px rgba(0,0,0,0.25)",
                        "transition": "all 0.2s",
                        "letterSpacing": "0",
                    }
                ),
            ], style={
                "display": "flex", "alignItems": "center",
                "justifyContent": "space-between",
                "marginBottom": "14px",
            }),
            html.Div("Date range", style=LBL),
            html.Div(dcc.DatePickerRange(
                id='date-range-filter',
                min_date_allowed=min_date, max_date_allowed=max_date,
                start_date=default_start, end_date=max_date,
                initial_visible_month=default_start,     # ✅ opens at end date by default
                display_format='MMM YYYY',
                first_day_of_week=1,
                number_of_months_shown=1,
                updatemode='bothdates',
                style={"width": "100%", "fontSize": "11px"},
            ), style={"position": "relative", "zIndex": "1000", "marginBottom": "12px"}),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.12)", "margin": "8px 0"}),
            html.Div("Billing entity", style=LBL),
            dcc.Dropdown(id='billing-entity-filter',
                         options=make_options(data['billing_entity']),
                         value=[], multi=True, placeholder="All billing entities", style=DD),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.12)", "margin": "8px 0"}),
            html.Div("Platform", style=LBL),
            dcc.Dropdown(id='platform-filter', options=make_options(data['platform_name']),
                         value=[], multi=True, placeholder="All platforms", style=DD),
            html.Div("Environment", style=LBL),
            dcc.Dropdown(id='env-filter', options=make_options(data['environment_name']),
                         value=[], multi=True, placeholder="All environments", style=DD),
            html.Hr(style={"borderColor": "rgba(255,255,255,0.12)", "margin": "8px 0"}),
            html.Div("Account name", style=LBL),
            dcc.Dropdown(id='account-name-filter',
                         options=make_options(data['usage_account_name']),
                         value=[], multi=True, placeholder="All account names", style=DD),

            # ✅ Ask Genie button — below Account name filter
            html.Button(
                [
                    html.Span("✦", style={"fontSize": "13px", "marginRight": "6px"}),
                    html.Span("Ask Genie", style={
                        "fontFamily": FONT_LABEL, "fontWeight": "700",
                        "fontSize": "11px", "letterSpacing": "0.8px",
                        "textTransform": "uppercase",
                    })
                ],
                id="ai-chat-open-btn",
                n_clicks=0,
                title="Open FinOps AI Assistant — powered by Databricks Genie",
                style={
                    "width": "100%",
                    "backgroundColor": C_AMBER,
                    "color": C_GRAY_DARK,
                    "border": "none",
                    "borderRadius": "8px",
                    "padding": "9px 12px",
                    "cursor": "pointer",
                    "display": "flex",
                    "alignItems": "center",
                    "justifyContent": "center",
                    "boxShadow": "0 2px 8px rgba(247,148,29,0.35)",
                    "transition": "all 0.2s",
                    "marginTop": "14px",
                }
            ),

            html.Div([
                html.Hr(style={"borderColor": "rgba(255,255,255,0.12)",
                               "margin": "20px 0 10px 0"}),
                html.Div("AGCO FinOps · Cloud cost intelligence", style={
                    "fontFamily": FONT_BODY, "fontWeight": "400", "fontSize": "9px",
                    "color": "rgba(255,255,255,0.35)", "textAlign": "center",
                })
            ], style={"position": "absolute", "bottom": "16px", "left": "12px", "right": "12px"})
        ], width=2, style={
            "backgroundColor": C_SIDEBAR_BG, "padding": "16px 12px",
            "minHeight": "calc(100vh - 74px)", "borderRight": f"3px solid {C_DW_T1}",
            "overflow": "visible", "position": "relative", "zIndex": "100"
        }),

        # ── Main content ──────────────────────────────────────────────────────
        dbc.Col([


            nav_buttons("finops"),
            dbc.Row(id='kpi-cards', style={"margin": "14px 4px 12px 4px"}),

        
            html.Div([
                html.Div([
                    html.Div([
                        html.Span(id='trend-chart-title', style={
                            "fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                            "fontSize": "14px", "color": C_PLUM,
                        }),
                        html.Span(
                            "  ·  Dashed = 3-month ML forecast  ·  "
                            "Shaded = confidence interval  ·  "
                            "Click any point for service breakdown",
                            style={"fontFamily": FONT_BODY, "fontWeight": "400",
                                   "fontSize": "11px", "color": C_GRAY_LIGHT, "marginLeft": "8px"}),
                    ], style={"display": "flex", "alignItems": "center", "flex": "1"}),
                    html.Div([
                        html.Button("Monthly", id='btn-monthly', n_clicks=0, style=toggle_style(True)),
                        html.Button("Daily", id='btn-daily', n_clicks=0,
                                    style={**toggle_style(False), "marginLeft": "4px"}),
                    ], style={"display": "flex", "alignItems": "center",
                              "marginRight": "10px", "flexShrink": "0"}),
                ], style={"padding": "8px 12px 4px 12px", "display": "flex",
                          "alignItems": "center", "justifyContent": "space-between",
                          "borderBottom": f"1px solid {C_WHEAT_2}"}),
                dcc.Graph(id='cost-trend', config={"displayModeBar": True},
                          style={'height': '52vh', 'width': '100%'})
            ], style={"backgroundColor": C_WHITE, "borderRadius": "12px",
                      "boxShadow": "0 2px 12px rgba(0,0,0,0.07)",
                      "marginBottom": "12px", "border": f"1px solid {C_WHEAT_2}"}),

            dbc.Row([
                dbc.Col([html.Div([
                    html.Div([html.Span("🔧 Cost by service", style={
                        "fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                        "fontSize": "13px", "color": C_DW_T1,
                    })], style={"padding": "8px 12px 4px 12px", "borderBottom": f"1px solid {C_WHEAT_2}"}),
                    zoom_btn("zoom-service"),
                    html.Div(dcc.Graph(id='cost-by-service', config={"displayModeBar": False},
                                       style={'width': '100%'}),
                             style={"overflowY": "auto", "maxHeight": "38vh"})
                ], style={"position": "relative", "backgroundColor": C_WHITE,
                          "borderRadius": "12px", "boxShadow": "0 2px 12px rgba(0,0,0,0.07)",
                          "border": f"1px solid {C_WHEAT_2}"})], width=4),

                dbc.Col([html.Div([
                    html.Div([html.Span("☁ Spend by platform", style={
                        "fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                        "fontSize": "13px", "color": C_GREEN,
                    })], style={"padding": "8px 12px 4px 12px", "borderBottom": f"1px solid {C_WHEAT_2}"}),
                    zoom_btn("zoom-platform"),
                    dcc.Graph(id='spend-by-platform', config={"displayModeBar": False},
                              style={'height': '38vh', 'width': '100%'})
                ], style={"position": "relative", "backgroundColor": C_WHITE,
                          "borderRadius": "12px", "boxShadow": "0 2px 12px rgba(0,0,0,0.07)",
                          "border": f"1px solid {C_WHEAT_2}"})], width=4),

                dbc.Col([html.Div([
                    html.Div([html.Span("🏷 Spend by cloud provider", style={
                        "fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                        "fontSize": "13px", "color": C_PLUM,
                    })], style={"padding": "8px 12px 4px 12px", "borderBottom": f"1px solid {C_WHEAT_2}"}),
                    zoom_btn("zoom-provider"),
                    dcc.Graph(id='spend-by-provider', config={"displayModeBar": False},
                              style={'height': '38vh', 'width': '100%'})
                ], style={"position": "relative", "backgroundColor": C_WHITE,
                          "borderRadius": "12px", "boxShadow": "0 2px 12px rgba(0,0,0,0.07)",
                          "border": f"1px solid {C_WHEAT_2}"})], width=4),
            ], className='g-2'),

        ], width=10, style={"padding": "0px 14px", "backgroundColor": C_LIGHT})

    ], className='g-0', style={"flexWrap": "nowrap", "overflow": "visible"})
    ]),

    # ── Other pages (each is always in the DOM; the tab bar shows one at a time) ──
    html.Div(home_layout, id="panel-home", style={"display": "block"}),
    html.Div(attribution_page.layout, id="panel-attribution", style={"display": "none"}),
    html.Div(health_page.layout, id="panel-health", style={"display": "none"}),

], fluid=True, style={
    "padding": "0", "overflow": "visible",
    "backgroundColor": C_LIGHT, "fontFamily": FONT_BODY,
})


# ── Granularity ───────────────────────────────────────────────────────────────
@app.callback(
    Output('granularity-store', 'data'),
    Output('btn-monthly', 'style'),
    Output('btn-daily',   'style'),
    Input('btn-monthly',  'n_clicks'),
    Input('btn-daily',    'n_clicks'),
    State('granularity-store', 'data'),
    prevent_initial_call=True
)
def update_granularity(n_monthly, n_daily, current):
    from dash import ctx
    triggered = ctx.triggered_id
    if triggered == 'btn-monthly': return 'month', toggle_style(True),  toggle_style(False)
    if triggered == 'btn-daily':   return 'day',   toggle_style(False), toggle_style(True)
    return no_update, no_update, no_update


# ── Sync Calendar ──────────────────────────────────────────────────────────────
@app.callback(
    Output('date-range-filter', 'initial_visible_month'),
    Input('date-range-filter',  'start_date'),
    Input('date-range-filter',  'end_date'),
    prevent_initial_call=True
)
def sync_calendar_month(start_date, end_date):
    from dash import ctx
    prop = ctx.triggered[0]['prop_id']   # 'date-range-filter.start_date' or '.end_date'
    if 'end_date'   in prop and end_date:   return end_date
    if 'start_date' in prop and start_date: return start_date
    return no_update

# ── Filter Store ──────────────────────────────────────────────────────────────
@app.callback(
    Output('filter-store', 'data'),
    Input('date-range-filter',     'start_date'),
    Input('date-range-filter',     'end_date'),
    Input('billing-entity-filter', 'value'),
    Input('platform-filter',       'value'),
    Input('env-filter',            'value'),
    Input('account-name-filter',   'value'),
)
def save_filter_params(start_date, end_date, billing_entity, platforms, envs, accounts):
    return {
        'start_date':     str(start_date) if start_date else None,
        'end_date':       str(end_date)   if end_date   else None,
        'billing_entity': billing_entity or [],
        'platforms':      platforms or [],
        'envs':           envs     or [],
        'accounts':       accounts or [],
    }


# ── Cascading Filter Options ──────────────────────────────────────────────────
@app.callback(
    Output('platform-filter',     'options'),
    Output('env-filter',          'options'),
    Output('account-name-filter', 'options'),
    Input('filter-store', 'data'),
)
def update_filter_options(store):
    if not store:
        return (make_options(data['platform_name']),
                make_options(data['environment_name']),
                make_options(data['usage_account_name']))
    dff = data.copy()
    if store.get('start_date'):
        dff = dff[dff['day'] >= pd.to_datetime(store['start_date']).tz_localize(None)]
    if store.get('end_date'):
        dff = dff[dff['day'] <= pd.to_datetime(store['end_date']).tz_localize(None)]
    be = _normalize_be(store)
    if be:
        dff = dff[dff['billing_entity'].isin(be)]
    df_p = dff.copy()
    if store.get('envs'):     df_p = df_p[df_p['environment_name'].isin(store['envs'])]
    if store.get('accounts'): df_p = df_p[df_p['usage_account_name'].isin(store['accounts'])]
    df_e = dff.copy()
    if store.get('platforms'): df_e = df_e[df_e['platform_name'].isin(store['platforms'])]
    if store.get('accounts'):  df_e = df_e[df_e['usage_account_name'].isin(store['accounts'])]
    df_a = dff.copy()
    if store.get('platforms'): df_a = df_a[df_a['platform_name'].isin(store['platforms'])]
    if store.get('envs'):      df_a = df_a[df_a['environment_name'].isin(store['envs'])]
    return (make_options(df_p['platform_name']),
            make_options(df_e['environment_name']),
            make_options(df_a['usage_account_name']))


# ── Service modal filter options ──────────────────────────────────────────────
@app.callback(
    Output('modal-service-filter', 'options'),
    Output('modal-service-filter', 'placeholder'),
    Output('modal-service-filter', 'value'),
    Input('filter-store', 'data'),
)
def update_service_filter_options(store):
    if not store:
        return make_options(data['service_display']), "Filter services...", []
    be      = _effective_be(store)
    dff     = filter_data(store)
    svc_col = get_service_col(be)
    ph = ("Filter by vendor / legal entity..." if be == 'AWS Marketplace'
          else "Filter by product / SKU..."    if be == 'Databricks'
          else "Filter services...")
    return make_options(dff[svc_col].dropna()), ph, []


# ── Main Dashboard Callback ───────────────────────────────────────────────────
@app.callback(
    Output('kpi-cards',         'children'),
    Output('cost-trend',        'figure'),
    Output('cost-by-service',   'figure'),
    Output('spend-by-platform', 'figure'),
    Output('spend-by-provider', 'figure'),
    Output('trend-chart-title', 'children'),
    Input('filter-store',      'data'),
    Input('granularity-store', 'data'),
    Input('data-version',      'data'),   
)
def update_dashboard(store, granularity, _data_version):
    if not store:
        ef = empty_fig()
        return ([kpi_box("Total spend YTD", "—", bg=C_KPI1_BG),
                 kpi_box("Year on year (YoY%)", "—", bg=C_KPI2_BG),
                 kpi_box("Month on month (MoM%)", "—", bg=C_KPI3_BG, font_color=C_KPI3_FONT)],
                ef, ef, ef, ef, "Cost trend")

    dff            = filter_data(store)
    billing_entity = _effective_be(store)
    cost_label     = BILLING_COST_MAP.get(billing_entity, "Cost ($)")
    cost_col       = 'total_cost'
    svc_col        = get_service_col(billing_entity)
    accounts       = store.get('accounts', [])
    group_col      = 'usage_account_name' if accounts else 'platform_name'
    gran_label     = "Daily" if granularity == "day" else "Monthly"
    group_label    = "account" if accounts else "platform"
    chart_title    = f"📈 {gran_label} cost trend by {group_label}"

    if dff.empty:
        ef = empty_fig()
        return ([kpi_box("Total spend YTD", "—", bg=C_KPI1_BG),
                 kpi_box("Year on year (YoY%)", "—", bg=C_KPI2_BG),
                 kpi_box("Month on month (MoM%)", "—", bg=C_KPI3_BG, font_color=C_KPI3_FONT)],
                ef, ef, ef, ef, chart_title)

    daily       = dff.groupby('day')[cost_col].sum().reset_index().sort_values('day')
    latest_year = daily['day'].dt.year.max()
    ytd_total   = daily[daily['day'].dt.year == latest_year][cost_col].sum()
    daily['month_key'] = daily['day'].dt.to_period('M')
    monthly_kpi = daily.groupby('month_key')[cost_col].sum().reset_index().sort_values('month_key')

    if len(monthly_kpi) >= 2:
        m0, m1     = monthly_kpi.iloc[-2][cost_col], monthly_kpi.iloc[-1][cost_col]
        mom_pct    = ((m1-m0)/m0*100) if m0 != 0 else 0
        mom_val    = f"{abs(mom_pct):.1f}%"
        mom_arrow  = "▲" if mom_pct > 0 else "▼"
        mom_acolor = "#C0392B" if mom_pct > 0 else "#27AE60"
    else:
        mom_val, mom_arrow, mom_acolor = "N/A", None, None

    monthly_kpi['year'] = monthly_kpi['month_key'].dt.year
    yoy_val, yoy_arrow, yoy_acolor = compute_yoy(monthly_kpi, cost_col, latest_year)

    kpi_cards = [
        kpi_box("Total spend YTD",       f"${ytd_total:,.0f}", bg=C_KPI1_BG, font_color=C_WHITE),
        kpi_box("Year on year (YoY%)",   yoy_val, yoy_arrow, yoy_acolor, bg=C_KPI2_BG, font_color=C_WHITE),
        kpi_box("Month on month (MoM%)", mom_val, mom_arrow, mom_acolor, bg=C_KPI3_BG, font_color=C_KPI3_FONT),
    ]

    time_col  = 'day' if granularity == 'day' else 'month'
    dff_agg   = dff.groupby([time_col, group_col])[cost_col].sum().reset_index()
    groups    = dff_agg[group_col].unique()
    color_map = {g: CHART_COLORS[i % len(CHART_COLORS)] for i, g in enumerate(groups)}

    fig_trend = go.Figure()
    for g in groups:
        df_g = dff_agg[dff_agg[group_col] == g].sort_values(time_col)
        mode = 'lines' if granularity == 'day' else 'lines+markers'
        fig_trend.add_trace(go.Scatter(
            x=df_g[time_col], y=df_g[cost_col], mode=mode, name=g,
            line=dict(color=color_map[g], width=2 if granularity == 'day' else 2.5),
            marker=dict(size=6, color=color_map[g]) if granularity == 'month' else {},
            showlegend=False,
            hovertemplate=f'<b>{g}</b>: $%{{y:,.0f}}<extra></extra>',
        ))

    monthly_total = dff.groupby('month')[cost_col].sum().sort_index()
    monthly_total.index = pd.DatetimeIndex(monthly_total.index)

    # ✅ only forecast if the filtered window includes the global max date
    global_max_month = pd.Timestamp(data['month'].max()).to_period('M')
    filtered_max_month = pd.Timestamp(dff['month'].max()).to_period('M') if not dff.empty else None
    show_forecast = (filtered_max_month is not None and filtered_max_month >= global_max_month)
    fc_df = forecast_next_n(monthly_total, n=3) if show_forecast else pd.DataFrame()

    if not fc_df.empty:
        if granularity == 'day':
            fd  = dff.groupby('day')[cost_col].sum().sort_index()
            lax, lay = fd.index[-1], float(fd.iloc[-1])
            fc_plot = pd.DataFrame([{
                'x':     r['month'],
                'mean':  r['forecast_mean']  / pd.Period(r['month'], 'M').days_in_month,
                'lower': r['forecast_lower'] / pd.Period(r['month'], 'M').days_in_month,
                'upper': r['forecast_upper'] / pd.Period(r['month'], 'M').days_in_month,
            } for _, r in fc_df.iterrows()])
        else:
            lax, lay = monthly_total.index[-1], float(monthly_total.iloc[-1])
            fc_plot = pd.DataFrame({'x': fc_df['month'], 'mean': fc_df['forecast_mean'],
                                    'lower': fc_df['forecast_lower'], 'upper': fc_df['forecast_upper']})
        xs = fc_plot['x'].tolist()
        bx = [lax] + xs + xs[::-1] + [lax]
        by = [lay] + fc_plot['upper'].tolist() + fc_plot['lower'].tolist()[::-1] + [lay]
        fig_trend.add_trace(go.Scatter(x=bx, y=by, fill='toself',
            fillcolor='rgba(247,148,29,0.15)', line=dict(color='rgba(247,148,29,0.3)', width=0.5),
            hoverinfo='skip', showlegend=False, name='Confidence band'))
        fig_trend.add_trace(go.Scatter(
            x=[lax]+xs, y=[lay]+fc_plot['mean'].tolist(),
            mode='lines+markers', showlegend=False, name='ML forecast (total)',
            line=dict(color=C_RED, width=2.5, dash='dash'),
            marker=dict(size=8, symbol='diamond', color=C_RED),
            hovertemplate='<b>Forecast</b>: $%{y:,.0f}<extra></extra>'))
        fig_trend.add_vline(x=lax.timestamp()*1000,
            line_width=1.5, line_dash="dot", line_color=C_GRAY_LIGHT,
            annotation_text=" Forecast →", annotation_position="top right",
            annotation_font=dict(size=10, color=C_GRAY_MED, family=FONT_BODY))

    x_fmt = "%b %d\n%Y" if granularity == 'day' else "%b %Y"
    tl = base_layout(margin=dict(t=20, l=10, r=10, b=40))
    tl['yaxis']            = dict(showgrid=True, gridcolor=C_WHEAT_2, zeroline=False, autorange=True)
    tl['xaxis']            = dict(showgrid=True, gridcolor=C_WHEAT_2, zeroline=False,
                                  tickformat=x_fmt, tickangle=-30)
    tl['showlegend']       = False
    tl['yaxis_tickprefix'] = '$'
    tl['yaxis_tickformat'] = ','
    tl['yaxis_title']      = cost_label
    fig_trend.update_layout(**tl)

    svc_df = (dff.groupby(svc_col)[cost_col].sum().reset_index()
              .rename(columns={svc_col: 'Service', cost_col: cost_label})
              .sort_values(cost_label, ascending=True))
    fig_service  = build_service_bar(svc_df, cost_label)
    plat_agg     = dff.groupby('platform_name')[cost_col].sum().reset_index()
    fig_platform = build_pie(plat_agg['platform_name'].tolist(), plat_agg[cost_col].tolist())
    prov_labels, prov_values = build_provider_agg(dff)
    fig_provider = build_pie(prov_labels, prov_values)

    return kpi_cards, fig_trend, fig_service, fig_platform, fig_provider, chart_title



# ──── Refresh Dahsboard ────────────────────────────────────────────────────────
@app.callback(
    Output('data-version',           'data'),
    Output('refresh-btn',            'style'),
    Output('filter-store',           'data',            allow_duplicate=True),
    Output('date-range-filter',      'min_date_allowed'),   # ✅ new
    Output('date-range-filter',      'max_date_allowed'),   # ✅ new
    Output('date-range-filter',      'start_date'),         # ✅ new
    Output('date-range-filter',      'end_date'),           # ✅ new
    Input('refresh-btn',             'n_clicks'),
    State('filter-store',            'data'),
    prevent_initial_call=True
)
def refresh_dashboard(n_clicks, current_store):
    global data, min_date, max_date, default_start

    spin_style = {
        "backgroundColor": C_AMBER,
        "border": f"1px solid {C_AMBER}",
        "color": C_GRAY_DARK,
        "fontSize": "13px",
        "fontWeight": "700",
        "cursor": "pointer",
        "padding": "2px 7px",
        "lineHeight": "1.4",
        "borderRadius": "6px",
        "boxShadow": "0 1px 4px rgba(247,148,29,0.35)",
        "transition": "all 0.2s",
        "letterSpacing": "0",
    }

    try:
        data = sqlQuery(f"""
            SELECT
                CAST(usage_start_date AS DATE)          AS day,
                DATE_TRUNC('month', usage_start_date)   AS month,
                usage_account_id, usage_account_name, platform_name,
                environment_name, billing_entity, service_code, legal_entity,
                SUM(CASE WHEN net_unblended_cost IS NOT NULL THEN net_unblended_cost
                         ELSE blended_cost END)                          AS total_cost,
                SUM(CASE WHEN billing_entity = 'AWS Marketplace'
                              AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                         WHEN billing_entity = 'AWS Marketplace' THEN blended_cost
                         ELSE 0 END)                                     AS marketplace_cost,
                SUM(CASE WHEN billing_entity = 'AWS'
                              AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                         WHEN billing_entity = 'AWS' THEN blended_cost
                         ELSE 0 END)                                     AS aws_cost,
                SUM(CASE WHEN billing_entity = 'GCP'
                              AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                         WHEN billing_entity = 'GCP' THEN blended_cost
                         ELSE 0 END)                                     AS gcp_cost,
                SUM(CASE WHEN billing_entity = 'Databricks'
                              AND net_unblended_cost IS NOT NULL THEN net_unblended_cost
                         WHEN billing_entity = 'Databricks' THEN blended_cost
                         ELSE 0 END)                                     AS databricks_cost
            FROM {TABLE}
            WHERE usage_start_date IS NOT NULL
            GROUP BY 1,2,3,4,5,6,7,8,9
            ORDER BY 1,3
        """)
        data['day']              = pd.to_datetime(data['day']).dt.tz_localize(None)
        data['month']            = pd.to_datetime(data['month']).dt.tz_localize(None)
        data['usage_account_id'] = data['usage_account_id'].astype(str)
        data['db_host_cloud']    = data.apply(
            lambda r: ('GCP' if r['billing_entity'] == 'Databricks'
                             and r['usage_account_id'] in GCP_WORKSPACE_IDS
                       else 'AWS' if r['billing_entity'] == 'Databricks'
                             and (r['usage_account_id'] in AWS_WORKSPACE_IDS
                                  or not AWS_WORKSPACE_IDS)
                       else None if r['billing_entity'] == 'Databricks'
                       else None), axis=1)
        data['service_display']  = data.apply(
            lambda r: (r['legal_entity']
                       if r['billing_entity'] == 'AWS Marketplace'
                       and pd.notna(r['legal_entity'])
                       and str(r['legal_entity']).strip() != ''
                       else r['service_code']), axis=1)

        # ── Update global date bounds ─────────────────────────────────────
        min_date      = data['day'].min().date()
        max_date      = data['day'].max().date()
        default_start = max((pd.Timestamp(max_date) - pd.DateOffset(months=18)).date(), min_date)

        new_store = {
            **(current_store or {}),
            'start_date': str(default_start),
            'end_date':   str(max_date),
        }

        print(f"✅ Data refreshed: {data.shape}, max_date={max_date}")
        return (
            n_clicks,
            spin_style,
            new_store,
            min_date,       # ✅ date picker min boundary updated
            max_date,       # ✅ date picker max boundary updated
            default_start,  # ✅ date picker start selection updated
            max_date,       # ✅ date picker end selection updated
        )

    except Exception as e:
        print(f"⚠ Refresh failed: {e}")
        return n_clicks, spin_style, no_update, no_update, no_update, no_update, no_update

# ── Modal Open / Close ────────────────────────────────────────────────────────
for modal_id, btn_id in [("modal-service",  "zoom-service"),
                          ("modal-platform", "zoom-platform"),
                          ("modal-provider", "zoom-provider")]:
    @app.callback(
        Output(modal_id, "is_open"),
        Input(btn_id, "n_clicks"),
        Input(f"{modal_id}-close", "n_clicks"),
        State(modal_id, "is_open"),
        prevent_initial_call=True
    )
    def toggle_modal(n_open, n_close, is_open):
        return not is_open


# ── Drill-through ─────────────────────────────────────────────────────────────
@app.callback(
    Output('drill-modal', 'is_open'),
    Input('cost-trend',        'clickData'),
    Input('drill-modal-close', 'n_clicks'),
    State('drill-modal',       'is_open'),
    prevent_initial_call=True
)
def toggle_drill_modal(click_data, n_close, is_open):
    from dash import ctx
    triggered = ctx.triggered_id
    if triggered == 'drill-modal-close':         return False
    if triggered == 'cost-trend' and click_data: return True
    return is_open


@app.callback(
    Output('drill-modal-title', 'children'),
    Output('drill-modal-table', 'children'),
    Input('drill-modal',        'is_open'),
    State('cost-trend',         'clickData'),
    State('filter-store',       'data'),
    State('granularity-store',  'data'),
    prevent_initial_call=True
)
def load_drill_data(is_open, click_data, store, granularity):
    if not is_open or not click_data or not store: return "", []
    try:
        clicked_dt = pd.to_datetime(click_data['points'][0].get('x', ''))
    except Exception:
        return "Error", [html.P("Could not parse date.")]

    dff            = filter_data(store)
    billing_entity = _effective_be(store)
    cost_col       = 'total_cost'
    svc_col        = get_service_col(billing_entity)
    svc_label      = get_service_label(billing_entity)

    if granularity == 'day':
        mask   = (dff['day'].dt.date == clicked_dt.date())
        period = clicked_dt.strftime("%b %d, %Y")
    else:
        mask   = ((dff['month'].dt.year == clicked_dt.year) &
                  (dff['month'].dt.month == clicked_dt.month))
        period = clicked_dt.strftime("%b %Y")

    dff_point = dff[mask]
    if dff_point.empty:
        return f"No data for {period}", [html.P("No data found.",
            style={"color": C_GRAY_MED, "padding": "12px", "fontFamily": FONT_BODY})]

    svc = (dff_point.groupby(svc_col)[cost_col].sum().reset_index()
           .rename(columns={svc_col: svc_label, cost_col: 'Cost'})
           .sort_values('Cost', ascending=False).reset_index(drop=True))

    grand_total   = dff_point[cost_col].sum()
    billing_label = _be_display_label(store)
    svc['Share']  = (svc['Cost'] / grand_total * 100).round(1).astype(str) + '%'
    svc['Cost$']  = svc['Cost'].apply(lambda v: f"${v:,.2f}")

    summary = dbc.Alert([
        html.Span("Period: ",      style={"fontWeight": "700", "fontFamily": FONT_BODY}),
        f"{period}   ",
        html.Span("Billing: ",     style={"fontWeight": "700", "marginLeft": "12px", "fontFamily": FONT_BODY}),
        f"{billing_label}   ",
        html.Span("Grand total: ", style={"fontWeight": "700", "marginLeft": "12px", "fontFamily": FONT_BODY}),
        html.Span(f"${grand_total:,.2f}", style={"fontWeight": "800", "color": C_RED, "fontFamily": FONT_HEADLINE}),
        html.Span(f"   ({len(svc)} entries)",
                  style={"fontSize": "11px", "color": C_GRAY_MED, "marginLeft": "8px", "fontFamily": FONT_BODY}),
    ], color="light", style={"fontSize": "12px", "padding": "8px 14px", "marginBottom": "10px",
                              "border": f"1px solid {C_AMBER}", "borderRadius": "6px", "fontFamily": FONT_BODY})

    th = {"color": C_WHITE, "backgroundColor": C_HEADER_BG, "fontFamily": FONT_LABEL,
          "fontWeight": "700", "fontSize": "11px", "textTransform": "uppercase", "letterSpacing": "0.5px"}
    header = html.Thead(html.Tr([
        html.Th("#",       style={**th, "width": "44px", "padding": "9px 14px"}),
        html.Th(svc_label, style={**th, "padding": "9px 14px"}),
        html.Th("Cost",    style={**th, "padding": "9px 14px", "textAlign": "right"}),
        html.Th("Share %", style={**th, "padding": "9px 14px", "textAlign": "right"}),
    ]))
    rows = []
    for i, row in svc.iterrows():
        rank = i+1; bg = C_WHEAT_3 if rank % 2 == 0 else C_WHITE
        td   = {"padding": "7px 14px", "backgroundColor": bg, "fontFamily": FONT_BODY, "fontSize": "13px"}
        rows.append(html.Tr([
            html.Td(rank,           style={**td, "fontWeight": "700", "color": C_PLUM}),
            html.Td(row[svc_label], style=td),
            html.Td(row['Cost$'],   style={**td, "textAlign": "right", "fontWeight": "600", "color": C_DEEP_WATER}),
            html.Td(row['Share'],   style={**td, "textAlign": "right", "color": C_GRAY_MID}),
        ]))
    rows.append(html.Tr([
        html.Td("", style={"padding": "9px 14px", "backgroundColor": C_HEADER_BG}),
        html.Td("Grand total", style={"padding": "9px 14px", "fontWeight": "700",
                                       "backgroundColor": C_HEADER_BG, "color": C_WHITE, "fontFamily": FONT_BODY}),
        html.Td(f"${grand_total:,.2f}", style={"padding": "9px 14px", "textAlign": "right", "fontWeight": "800",
                                                 "backgroundColor": C_HEADER_BG, "color": C_AMBER, "fontFamily": FONT_HEADLINE}),
        html.Td("100%", style={"padding": "9px 14px", "textAlign": "right",
                                 "backgroundColor": C_HEADER_BG, "color": C_AMBER, "fontFamily": FONT_BODY}),
    ]))
    table = dbc.Table([header, html.Tbody(rows)], bordered=False, hover=True, responsive=True,
                      style={"fontSize": "13px", "marginBottom": "0"})
    return f"🔧 {svc_label} breakdown  ·  {period}", [summary, table]


# ── Modal: Service ────────────────────────────────────────────────────────────
@app.callback(
    Output('modal-service-pie',  'figure'),
    Output('modal-service-line', 'figure'),
    Input('modal-service',        'is_open'),
    Input('modal-service-filter', 'value'),
    State('filter-store',      'data'),
    State('granularity-store', 'data'),
)
def update_service_modal(is_open, selected_services, store, granularity):
    if not is_open or not store: return empty_fig(), empty_fig()
    dff            = filter_data(store)
    billing_entity = _effective_be(store)
    cost_label     = BILLING_COST_MAP.get(billing_entity, "Cost ($)")
    cost_col       = 'total_cost'
    svc_col        = get_service_col(billing_entity)
    time_col       = 'day' if granularity == 'day' else 'month'
    if selected_services:
        dff = dff[dff[svc_col].isin(selected_services)]
    svc_df = (dff.groupby(svc_col)[cost_col].sum().reset_index()
              .rename(columns={svc_col: 'Service', cost_col: cost_label})
              .sort_values(cost_label, ascending=False))
    pie_df = svc_df.copy()
    if len(pie_df) > 10:
        pie_df = pd.concat([pie_df.head(10),
                            pd.DataFrame([{'Service': 'Other',
                                           cost_label: pie_df.iloc[10:][cost_label].sum()}])],
                           ignore_index=True)
    fig_pie  = build_pie(pie_df['Service'].tolist(), pie_df[cost_label].tolist())
    trend_df = dff.groupby([time_col, svc_col])[cost_col].sum().reset_index()
    fig_line = go.Figure()
    mode = 'lines' if granularity == 'day' else 'lines+markers'
    for i, s in enumerate(trend_df[svc_col].unique()):
        d = trend_df[trend_df[svc_col] == s].sort_values(time_col)
        fig_line.add_trace(go.Scatter(x=d[time_col], y=d[cost_col], mode=mode, name=str(s),
            line=dict(color=CHART_COLORS[i % len(CHART_COLORS)], width=1.8),
            hovertemplate=f'<b>{s}</b>: $%{{y:,.0f}}<extra></extra>'))
    apply_line_layout(fig_line, granularity)
    return fig_pie, fig_line


# ── Modal: Platform ───────────────────────────────────────────────────────────
@app.callback(
    Output('modal-platform-bar',  'figure'),
    Output('modal-platform-line', 'figure'),
    Input('modal-platform',        'is_open'),
    Input('modal-platform-filter', 'value'),
    State('filter-store',      'data'),
    State('granularity-store', 'data'),
)
def update_platform_modal(is_open, selected_platforms, store, granularity):
    if not is_open or not store: return empty_fig(), empty_fig()
    dff      = filter_data(store)
    cost_col = 'total_cost'
    time_col = 'day' if granularity == 'day' else 'month'
    if selected_platforms:
        dff = dff[dff['platform_name'].isin(selected_platforms)]
    plat_agg = dff.groupby('platform_name')[cost_col].sum().reset_index()
    fig_bar  = build_pie(plat_agg['platform_name'].tolist(), plat_agg[cost_col].tolist())
    trend_df = dff.groupby([time_col, 'platform_name'])[cost_col].sum().reset_index()
    fig_line = go.Figure()
    mode = 'lines' if granularity == 'day' else 'lines+markers'
    for i, p in enumerate(trend_df['platform_name'].unique()):
        d = trend_df[trend_df['platform_name'] == p].sort_values(time_col)
        fig_line.add_trace(go.Scatter(x=d[time_col], y=d[cost_col], mode=mode, name=p,
            line=dict(color=CHART_COLORS[i % len(CHART_COLORS)], width=1.8),
            hovertemplate=f'<b>{p}</b>: $%{{y:,.0f}}<extra></extra>'))
    apply_line_layout(fig_line, granularity)
    return fig_bar, fig_line


# ── Modal: Provider ───────────────────────────────────────────────────────────
@app.callback(
    Output('modal-provider-bar',         'figure'),
    Output('modal-provider-line',        'figure'),
    Output('modal-provider-trend-title', 'children'),
    Output('modal-provider-db-table',    'children'),
    Input('modal-provider',              'is_open'),
    Input('modal-provider-filter',       'value'),
    State('filter-store',      'data'),
    State('granularity-store', 'data'),
)
def update_provider_modal(is_open, selected_providers, store, granularity):
    if not is_open or not store:
        return empty_fig(), empty_fig(), "Trend", []

    dff            = filter_data(store)
    billing_entity = _effective_be(store)
    cost_col       = 'total_cost'
    time_col       = 'day' if granularity == 'day' else 'month'
    is_databricks  = (billing_entity == 'Databricks')

    if selected_providers and not is_databricks:
        dff_cloud = dff[dff['billing_entity'].isin(selected_providers)]
        dff_db    = dff[dff['billing_entity'] == 'Databricks']
        dff       = pd.concat([dff_cloud, dff_db], ignore_index=True)

    prov_labels, prov_values = build_provider_agg(dff)
    fig_bar  = build_pie(prov_labels, prov_values)
    fig_line = go.Figure()
    mode     = 'lines' if granularity == 'day' else 'lines+markers'

    if is_databricks:
        db_ws_ids      = set(dff[dff['billing_entity'] == 'Databricks']['usage_account_id'].astype(str))
        linked_gcp_ids = {WS_TO_GCP_PROJECT[ws] for ws in db_ws_ids if ws in WS_TO_GCP_PROJECT}
        linked_aws_ids = {WS_TO_AWS_ACCOUNT[ws] for ws in db_ws_ids if ws in WS_TO_AWS_ACCOUNT}
        has_gcp = bool(linked_gcp_ids)
        has_aws = bool(linked_aws_ids)
        if has_gcp and has_aws:
            trend_title = "📈 Corresponding GCP & AWS infrastructure cost trend"
        elif has_gcp:
            trend_title = "📈 Corresponding GCP infrastructure cost trend"
        elif has_aws:
            trend_title = "📈 Corresponding AWS infrastructure cost trend"
        else:
            trend_title = "📈 Databricks cost trend (no cloud mapping found)"

        db_trend = dff.groupby(time_col)[cost_col].sum().reset_index().sort_values(time_col)
        fig_line.add_trace(go.Scatter(
            x=db_trend[time_col], y=db_trend[cost_col], mode=mode, name='Databricks DBU cost',
            line=dict(color=C_RED, width=2, dash='solid'),
            hovertemplate='<b>Databricks DBU</b>: $%{y:,.0f}<extra></extra>'))

        # ── date-filtered base for cloud lookups ─────────────────────────
        base = data.copy()
        if store.get('start_date'):
            base = base[base['day'] >= pd.to_datetime(store['start_date']).tz_localize(None)]
        if store.get('end_date'):
            base = base[base['day'] <= pd.to_datetime(store['end_date']).tz_localize(None)]
        trace_idx = 1   # colour offset (0 = Databricks red)

        # ── GCP linked projects ──────────────────────────────────────────
        if linked_gcp_ids:
            gcp_linked = base[(base['billing_entity'] == 'GCP') &
                              (base['usage_account_id'].isin(linked_gcp_ids))]
            if not gcp_linked.empty:
                gcp_trend = gcp_linked.groupby([time_col, 'usage_account_name'])[cost_col].sum().reset_index()
                for proj in gcp_trend['usage_account_name'].unique():
                    d = gcp_trend[gcp_trend['usage_account_name'] == proj].sort_values(time_col)
                    fig_line.add_trace(go.Scatter(
                        x=d[time_col], y=d[cost_col], mode=mode, name=f'GCP: {proj}',
                        line=dict(color=CHART_COLORS[trace_idx % len(CHART_COLORS)], width=2, dash='dot'),
                        hovertemplate=f'<b>GCP {proj}</b>: $%{{y:,.0f}}<extra></extra>'))
                    trace_idx += 1

        # ── AWS linked accounts ──────────────────────────────────────────
        if linked_aws_ids:
            aws_linked = base[(base['billing_entity'] == 'AWS') &
                              (base['usage_account_id'].isin(linked_aws_ids))]
            if not aws_linked.empty:
                aws_trend = aws_linked.groupby([time_col, 'usage_account_name'])[cost_col].sum().reset_index()
                for acct in aws_trend['usage_account_name'].unique():
                    d = aws_trend[aws_trend['usage_account_name'] == acct].sort_values(time_col)
                    fig_line.add_trace(go.Scatter(
                        x=d[time_col], y=d[cost_col], mode=mode, name=f'AWS: {acct}',
                        line=dict(color=CHART_COLORS[trace_idx % len(CHART_COLORS)], width=2, dash='dashdot'),
                        hovertemplate=f'<b>AWS {acct}</b>: $%{{y:,.0f}}<extra></extra>'))
                    trace_idx += 1
    else:
        trend_title = "📈 Cloud provider cost trend"
        dff_trend = dff[dff['billing_entity'] != 'Databricks']
        trend_df  = dff_trend.groupby([time_col, 'billing_entity'])[cost_col].sum().reset_index()
        for i, p in enumerate(trend_df['billing_entity'].unique()):
            d = trend_df[trend_df['billing_entity'] == p].sort_values(time_col)
            fig_line.add_trace(go.Scatter(
                x=d[time_col], y=d[cost_col], mode=mode, name=p,
                line=dict(color=CHART_COLORS[i % len(CHART_COLORS)], width=1.8),
                hovertemplate=f'<b>{p}</b>: $%{{y:,.0f}}<extra></extra>'))

    apply_line_layout(fig_line, granularity)

    db_table_content = []
    if is_databricks:
        db_ws_ids = set(dff[dff['billing_entity'] == 'Databricks']['usage_account_id'].astype(str))
        ws_cost   = (dff[dff['billing_entity'] == 'Databricks']
                     .groupby('usage_account_id')[cost_col].sum().reset_index()
                     .rename(columns={'usage_account_id': 'databricks_workspace_id',
                                      cost_col: 'databricks_cost'}))
        ws_cost['databricks_workspace_id'] = ws_cost['databricks_workspace_id'].astype(str)

        # ── date-filtered base for cloud cost lookups ────────────────────
        base = data.copy()
        if store.get('start_date'):
            base = base[base['day'] >= pd.to_datetime(store['start_date']).tz_localize(None)]
        if store.get('end_date'):
            base = base[base['day'] <= pd.to_datetime(store['end_date']).tz_localize(None)]

        th = {"color": C_WHITE, "backgroundColor": C_HEADER_BG, "padding": "8px 12px",
              "fontFamily": FONT_LABEL, "fontWeight": "700", "fontSize": "10px",
              "textTransform": "uppercase", "letterSpacing": "0.5px"}

        # ── GCP workspace × project breakdown table ─────────────────────
        if not gcp_db_mapping.empty:
            gcp_ws_table = gcp_db_mapping[gcp_db_mapping['databricks_workspace_id'].isin(db_ws_ids)
                        ].merge(ws_cost, on='databricks_workspace_id', how='left')
            gcp_ws_table['databricks_cost'] = gcp_ws_table['databricks_cost'].fillna(0)
            gcp_proj_cost = (base[base['billing_entity'] == 'GCP']
                             .groupby('usage_account_id')[cost_col].sum().reset_index()
                             .rename(columns={'usage_account_id': 'gcp_project_id',
                                              cost_col: 'gcp_infra_cost'}))
            gcp_proj_cost['gcp_project_id'] = gcp_proj_cost['gcp_project_id'].astype(str)
            gcp_ws_table = gcp_ws_table.merge(gcp_proj_cost, on='gcp_project_id', how='left')
            gcp_ws_table['gcp_infra_cost'] = gcp_ws_table['gcp_infra_cost'].fillna(0)
            gcp_ws_table['total']          = gcp_ws_table['databricks_cost'] + gcp_ws_table['gcp_infra_cost']
            gcp_ws_table                   = gcp_ws_table.sort_values('total', ascending=False)

            gcp_header = html.Thead(html.Tr([
                html.Th("#",                    style={**th, "width": "40px"}),
                html.Th("Databricks workspace", style=th),
                html.Th("GCP project",          style=th),
                html.Th("Databricks DBU cost",  style={**th, "textAlign": "right"}),
                html.Th("GCP infra cost",       style={**th, "textAlign": "right"}),
                html.Th("Combined total",       style={**th, "textAlign": "right"}),
            ]))
            gcp_rows = []
            for i, row in gcp_ws_table.reset_index(drop=True).iterrows():
                rank = i+1; bg = C_WHEAT_3 if rank % 2 == 0 else C_WHITE
                td   = {"padding": "7px 12px", "backgroundColor": bg,
                        "fontFamily": FONT_BODY, "fontSize": "12px"}
                gcp_rows.append(html.Tr([
                    html.Td(rank, style={**td, "fontWeight": "700", "color": C_PLUM}),
                    html.Td(row.get('databricks_workspace_name', row['databricks_workspace_id']), style=td),
                    html.Td(row.get('gcp_project_name', row['gcp_project_id']), style=td),
                    html.Td(f"${row['databricks_cost']:,.2f}",
                            style={**td, "textAlign": "right", "color": C_RED, "fontWeight": "600"}),
                    html.Td(f"${row['gcp_infra_cost']:,.2f}",
                            style={**td, "textAlign": "right", "color": C_DW_T1, "fontWeight": "600"}),
                    html.Td(f"${row['total']:,.2f}",
                            style={**td, "textAlign": "right", "color": C_DEEP_WATER, "fontWeight": "700"}),
                ]))
            grand_db  = gcp_ws_table['databricks_cost'].sum()
            grand_gcp = gcp_ws_table['gcp_infra_cost'].sum()
            grand_tot = gcp_ws_table['total'].sum()
            gcp_rows.append(html.Tr([
                html.Td("", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px"}),
                html.Td("Grand total", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                               "fontWeight": "700", "color": C_WHITE,
                                               "fontFamily": FONT_BODY, "fontSize": "12px"}),
                html.Td("", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px"}),
                html.Td(f"${grand_db:,.2f}",  style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                                       "textAlign": "right", "fontWeight": "800", "color": C_AMBER,
                                                       "fontFamily": FONT_HEADLINE, "fontSize": "13px"}),
                html.Td(f"${grand_gcp:,.2f}", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                                       "textAlign": "right", "fontWeight": "800", "color": C_AMBER,
                                                       "fontFamily": FONT_HEADLINE, "fontSize": "13px"}),
                html.Td(f"${grand_tot:,.2f}", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                                       "textAlign": "right", "fontWeight": "800", "color": C_AMBER,
                                                       "fontFamily": FONT_HEADLINE, "fontSize": "13px"}),
            ]))
            db_table_content += [
                html.Hr(style={"borderColor": C_WHEAT_1, "margin": "16px 0 12px 0"}),
                html.Div([
                    html.Span("🔗 Databricks workspace × GCP project cost breakdown",
                              style={"fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                                     "fontSize": "13px", "color": C_DEEP_WATER}),
                    html.Span(f"  ·  {len(gcp_ws_table)} workspace(s) mapped",
                              style={"fontFamily": FONT_BODY, "fontSize": "11px",
                                     "color": C_GRAY_MED, "marginLeft": "8px"}),
                ], style={"marginBottom": "8px"}),
                dbc.Table([gcp_header, html.Tbody(gcp_rows)], bordered=False, hover=True,
                          responsive=True, style={"fontSize": "12px", "marginBottom": "0"})
            ]

        # ── AWS workspace × account breakdown table ─────────────────────
        if not aws_db_mapping.empty:
            aws_ws_table = aws_db_mapping[aws_db_mapping['databricks_workspace_id'].isin(db_ws_ids)
                        ].merge(ws_cost, on='databricks_workspace_id', how='left')
            aws_ws_table['databricks_cost'] = aws_ws_table['databricks_cost'].fillna(0)
            aws_acct_cost = (base[base['billing_entity'] == 'AWS']
                             .groupby('usage_account_id')[cost_col].sum().reset_index()
                             .rename(columns={'usage_account_id': 'aws_account_id',
                                              cost_col: 'aws_infra_cost'}))
            aws_acct_cost['aws_account_id'] = aws_acct_cost['aws_account_id'].astype(str)
            aws_ws_table = aws_ws_table.merge(aws_acct_cost, on='aws_account_id', how='left')
            aws_ws_table['aws_infra_cost'] = aws_ws_table['aws_infra_cost'].fillna(0)
            aws_ws_table['total']          = aws_ws_table['databricks_cost'] + aws_ws_table['aws_infra_cost']
            aws_ws_table                   = aws_ws_table.sort_values('total', ascending=False)

            aws_header = html.Thead(html.Tr([
                html.Th("#",                    style={**th, "width": "40px"}),
                html.Th("Databricks workspace", style=th),
                html.Th("AWS account",          style=th),
                html.Th("Databricks DBU cost",  style={**th, "textAlign": "right"}),
                html.Th("AWS infra cost",       style={**th, "textAlign": "right"}),
                html.Th("Combined total",       style={**th, "textAlign": "right"}),
            ]))
            aws_rows = []
            for i, row in aws_ws_table.reset_index(drop=True).iterrows():
                rank = i+1; bg = C_WHEAT_3 if rank % 2 == 0 else C_WHITE
                td   = {"padding": "7px 12px", "backgroundColor": bg,
                        "fontFamily": FONT_BODY, "fontSize": "12px"}
                aws_rows.append(html.Tr([
                    html.Td(rank, style={**td, "fontWeight": "700", "color": C_PLUM}),
                    html.Td(row.get('databricks_workspace_name', row['databricks_workspace_id']), style=td),
                    html.Td(row.get('aws_account_name', row['aws_account_id']), style=td),
                    html.Td(f"${row['databricks_cost']:,.2f}",
                            style={**td, "textAlign": "right", "color": C_RED, "fontWeight": "600"}),
                    html.Td(f"${row['aws_infra_cost']:,.2f}",
                            style={**td, "textAlign": "right", "color": C_DW_T1, "fontWeight": "600"}),
                    html.Td(f"${row['total']:,.2f}",
                            style={**td, "textAlign": "right", "color": C_DEEP_WATER, "fontWeight": "700"}),
                ]))
            grand_db_aws  = aws_ws_table['databricks_cost'].sum()
            grand_aws     = aws_ws_table['aws_infra_cost'].sum()
            grand_tot_aws = aws_ws_table['total'].sum()
            aws_rows.append(html.Tr([
                html.Td("", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px"}),
                html.Td("Grand total", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                               "fontWeight": "700", "color": C_WHITE,
                                               "fontFamily": FONT_BODY, "fontSize": "12px"}),
                html.Td("", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px"}),
                html.Td(f"${grand_db_aws:,.2f}",  style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                                          "textAlign": "right", "fontWeight": "800", "color": C_AMBER,
                                                          "fontFamily": FONT_HEADLINE, "fontSize": "13px"}),
                html.Td(f"${grand_aws:,.2f}",     style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                                          "textAlign": "right", "fontWeight": "800", "color": C_AMBER,
                                                          "fontFamily": FONT_HEADLINE, "fontSize": "13px"}),
                html.Td(f"${grand_tot_aws:,.2f}", style={"backgroundColor": C_HEADER_BG, "padding": "8px 12px",
                                                          "textAlign": "right", "fontWeight": "800", "color": C_AMBER,
                                                          "fontFamily": FONT_HEADLINE, "fontSize": "13px"}),
            ]))
            db_table_content += [
                html.Hr(style={"borderColor": C_WHEAT_1, "margin": "16px 0 12px 0"}),
                html.Div([
                    html.Span("🔗 Databricks workspace × AWS account cost breakdown",
                              style={"fontFamily": FONT_SUBHEAD, "fontWeight": "600",
                                     "fontSize": "13px", "color": C_DEEP_WATER}),
                    html.Span(f"  ·  {len(aws_ws_table)} workspace(s) mapped",
                              style={"fontFamily": FONT_BODY, "fontSize": "11px",
                                     "color": C_GRAY_MED, "marginLeft": "8px"}),
                ], style={"marginBottom": "8px"}),
                dbc.Table([aws_header, html.Tbody(aws_rows)], bordered=False, hover=True,
                          responsive=True, style={"fontSize": "12px", "marginBottom": "0"})
            ]

    return fig_bar, fig_line, trend_title, db_table_content


# ══════════════════════════════════════════════════════════════════════════════
# 🤖 AI CHAT CALLBACKS
# ══════════════════════════════════════════════════════════════════════════════

@app.callback(
    Output("ai-chat-modal", "is_open"),
    Input("ai-chat-open-btn", "n_clicks"),
    State("ai-chat-modal",    "is_open"),
    prevent_initial_call=True
)
def toggle_ai_modal(n, is_open):
    return not is_open


@app.callback(
    Output("ai-chat-input", "value"),
    Input({"type": "ai-suggestion", "index": dash.ALL}, "n_clicks"),
    State({"type": "ai-suggestion", "index": dash.ALL}, "children"),
    prevent_initial_call=True
)
def fill_suggestion(n_clicks_list, labels):
    from dash import ctx
    if not any(n_clicks_list): return no_update
    triggered = ctx.triggered_id
    if triggered and isinstance(triggered, dict):
        return labels[triggered["index"]]
    return no_update


# ── Send message → genie_ask → store pending → start polling ─────────────────
@app.callback(
    Output("ai-chat-messages",        "children"),
    Output("ai-conversation-store",   "data"),
    Output("ai-pending-message-store","data"),
    Output("ai-poll-interval",        "disabled"),
    Output("ai-chat-input",           "value",    allow_duplicate=True),
    Output("ai-typing-indicator",     "children"),
    Output("ai-suggestions-area",     "style"),
    Input("ai-send-btn",   "n_clicks"),
    Input("ai-chat-input", "n_submit"),
    Input("ai-clear-btn",  "n_clicks"),
    State("ai-chat-input",            "value"),
    State("ai-chat-messages",         "children"),
    State("ai-conversation-store",    "data"),
    prevent_initial_call=True
)
def send_ai_message(send_clicks, n_submit, clear_clicks,
                    question, current_messages, conv_store):
    from dash import ctx
    triggered = ctx.triggered_id

    # ── Clear ─────────────────────────────────────────────────────────────────
    if triggered == "ai-clear-btn":
        welcome = html.Div([
            html.Span("🤖 ", style={"fontSize": "15px"}),
            html.Span("Conversation cleared. Ask me anything about your cloud costs.",
                      style={"fontFamily": FONT_BODY, "fontSize": "13px", "lineHeight": "1.6"}),
        ], style={"backgroundColor": C_WHEAT_2, "padding": "12px 16px",
                  "borderRadius": "2px 12px 12px 12px", "display": "inline-block",
                  "maxWidth": "88%", "marginBottom": "10px"})
        return ([welcome],
                {"conversation_id": None, "history": []},
                {"conversation_id": None, "message_id": None},
                True, "", "", {"display": "block"})

    if not question or not question.strip():
        return (no_update,) * 7

    question = question.strip()

    user_bubble = html.Div(
        html.Div(question, style={
            "fontFamily": FONT_BODY, "fontSize": "13px", "lineHeight": "1.6",
            "backgroundColor": C_DEEP_WATER, "color": C_WHITE,
            "padding": "10px 14px", "borderRadius": "12px 12px 2px 12px",
            "display": "inline-block", "maxWidth": "88%",
        }),
        style={"textAlign": "right", "marginBottom": "10px", "padding": "0 4px"}
    )
    messages = list(current_messages) if current_messages else []
    messages.append(user_bubble)

    try:
        conv_id, message_id = genie_ask(conv_store.get("conversation_id"), question)
        conv_store["conversation_id"] = conv_id
        conv_store["history"].append({"role": "user", "content": question})
    except Exception as e:
        messages.append(_ai_bubble(f"⚠ Genie error: {e}", is_error=True))
        return (messages, conv_store,
                {"conversation_id": None, "message_id": None},
                True, "", "", no_update)

    return (messages, conv_store,
            {"conversation_id": conv_id, "message_id": message_id},
            False,                        # ✅ start polling
            "",
            "⏳ Genie is thinking...",
            {"display": "none"})


# ── Poll: GET per tick, extract full response ─────────────────────────────────
@app.callback(
    Output("ai-chat-messages",        "children",  allow_duplicate=True),
    Output("ai-poll-interval",        "disabled",  allow_duplicate=True),
    Output("ai-pending-message-store","data",       allow_duplicate=True),
    Output("ai-typing-indicator",     "children",  allow_duplicate=True),
    Output("ai-conversation-store",   "data",       allow_duplicate=True),
    Input("ai-poll-interval",         "n_intervals"),
    State("ai-pending-message-store", "data"),
    State("ai-conversation-store",    "data"),
    State("ai-chat-messages",         "children"),
    prevent_initial_call=True
)
def poll_genie(n_intervals, pending, conv_store, current_messages):
    conv_id    = pending.get("conversation_id")
    message_id = pending.get("message_id")

    if not conv_id or not message_id:
        return no_update, True, no_update, "", no_update

    try:
        resp   = genie_get_message(conv_id, message_id)
        status = resp.get("status", "")
        print(f"Genie poll status: {status}")

        # ✅ keep polling for all non-terminal statuses
        if status in ("IN_PROGRESS", "PENDING_WAREHOUSE", "EXECUTING_QUERY"):
            indicator = {
                "IN_PROGRESS":      "⏳ Genie is thinking...",
                "PENDING_WAREHOUSE": "⏳ Waiting for warehouse...",
                "EXECUTING_QUERY":  "⚙ Executing query...",
            }.get(status, "⏳ Genie is thinking...")
            return no_update, False, no_update, indicator, no_update

        # ✅ only render when FULLY COMPLETED — query results are ready
        if status == "COMPLETED":
            elements = extract_genie_answer(resp, conv_id, message_id)
            messages = list(current_messages) if current_messages else []
            messages.append(_ai_rich_bubble(elements))
            conv_store["history"].append({"role": "assistant", "content": "response rendered"})
            return (messages, True,
                    {"conversation_id": None, "message_id": None},
                    "", conv_store)

        if status in ("FAILED", "CANCELLED"):
            err      = resp.get("error") or {}
            messages = list(current_messages) if current_messages else []
            messages.append(_ai_bubble(
                f"⚠ Genie status: {status}. {err.get('message', '')}", is_error=True))
            return (messages, True,
                    {"conversation_id": None, "message_id": None},
                    "", conv_store)

        # unknown status — keep polling
        return no_update, False, no_update, "⏳ Genie is thinking...", no_update

    except Exception as e:
        messages = list(current_messages) if current_messages else []
        messages.append(_ai_bubble(f"⚠ Polling error: {e}", is_error=True))
        return (messages, True,
                {"conversation_id": None, "message_id": None},
                "", conv_store)

# ── Page navigation ───────────────────────────────────────────────────────────
PAGES = ["home", "finops", "attribution", "health"]


@app.callback(
    [Output(f"panel-{p}", "style") for p in PAGES],
    Input("current-page", "data"),
)
def show_page(page):
    return [{"display": "block"} if p == page else {"display": "none"} for p in PAGES]


# Every navigation button (Home hero buttons and the row on each dashboard) lands here.
@app.callback(
    Output("current-page", "data"),
    Input({"type": "nav", "page": ALL, "target": ALL}, "n_clicks"),
    prevent_initial_call=True,
)
def navigate(_clicks):
    from dash import ctx
    trig = ctx.triggered_id
    if not isinstance(trig, dict) or not ctx.triggered[0]["value"]:
        return no_update
    return trig["target"]

# Used by Databricks Apps / gunicorn.
server = app.server

if __name__ == "__main__":
    # Debug mode only when you ask for it locally: set APP_DEBUG=1. Never in Databricks.
    app.run(debug=os.environ.get("APP_DEBUG") == "1", port=int(os.environ.get("DATABRICKS_APP_PORT", 8050)))