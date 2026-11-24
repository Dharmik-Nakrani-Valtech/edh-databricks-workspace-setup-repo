# AGCO Portal

One Databricks App with four pages: **Home**, **FinOps**, **Attribution**, **Health CheckUP**.
Navigation is the colored buttons on each page.

## Run locally

```powershell
pip install -r requirements.txt
python app.py            # http://127.0.0.1:8050
```

Real data needs `databricks auth login` and `DATABRICKS_WAREHOUSE_ID` set to a warehouse ID.
Without it the pages load but charts are empty. Set `APP_DEBUG=1` for Dash debug mode (local only).

## Project layout

| Path | Purpose |
|---|---|
| `app.py` | Entry point: FinOps page, Genie chat, navigation |
| `pages/home.py` | Home page, shared navigation buttons, cross-cloud cards |
| `pages/attribution.py` | Attribution page (incl. Cost by Use Case) |
| `pages/healthcheck.py` | Lakeflow Health CheckUP page |
| `assets/` | Logo and CSS |
| `app.yml` | Databricks App runtime config |
| `databricks.yml` | Databricks Asset Bundle (dev / prod) |
| `.github/workflows/deploy.yml` | CI: validate only |

## Bundle and CI

`databricks.yml` defines the app as a Databricks Asset Bundle (`dev` and `prod` targets).
Nothing is deployed automatically.

Check the bundle config (changes nothing in Databricks):

```powershell
databricks auth login --host <workspace-url>
databricks bundle validate -t dev
```

The GitHub workflow (`.github/workflows/deploy.yml`) only compiles the Python files and runs
`bundle validate` on pull requests and pushes to `main`. It has no deploy or run steps.
It needs the `dev` environment variable `DATABRICKS_HOST` and secrets
`DATABRICKS_CLIENT_ID` / `DATABRICKS_CLIENT_SECRET`; if those are not set, remove the
validate step or the job will fail at the bundle step.
## Configuration

| Setting | Where | Purpose |
|---|---|---|
| `DATABRICKS_WAREHOUSE_ID` | granted by the bundle (`app.yml` `valueFrom`) | SQL warehouse |
| `USE_CASE_TABLE` | env var | Table with `usage_date`, `use_case`, `cost_usd`; sample data is shown until set |
| `GENIE_SPACE_ID` | env var | Genie space for the FinOps AI chat |
| `DBX_ATTRIBUTION_TABLE`, `GCP_ATTRIBUTION_TABLE`, `AWS_ATTRIBUTION_TABLE` | env var | Attribution source tables |
| `JOBS_TABLE`, `RUNS_TABLE` | env var | Health CheckUP source tables |

## Known to-dos

- Confirm warehouse IDs per target in `databricks.yml`; set `run_as` for prod.
- Home KPI values (except cross-cloud) are placeholders.
- Cross-cloud cards use sample data until wired to the AWS/GCP tables.
