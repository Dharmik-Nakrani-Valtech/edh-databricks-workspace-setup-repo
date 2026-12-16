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
| `databricks.yml` | Databricks Asset Bundle (test) |
| `.github/workflows/deploy.yml` | CI: validate only |

## Bundle and CI

`databricks.yml` defines the app as a Databricks Asset Bundle (one target: `test`).
Nothing is deployed automatically.

Check the bundle config (changes nothing in Databricks):

```powershell
databricks auth login --host <workspace-url>
databricks bundle validate -t test
```

The GitHub workflow (`.github/workflows/deploy.yml`) only compiles the Python files and runs
`bundle validate` on pull requests and pushes to `test`. It has no deploy or run steps.
It needs the `test` environment variable `DATABRICKS_HOST` and secrets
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

- Only the `test` environment is used. Connect the real tables (see the TODO comments in `pages/`).
- Home KPI values (except cross-cloud) are placeholders.
- Cross-cloud cards use sample data until wired to the AWS/GCP tables.

## CI validation rules

CI fails on invalid config before anything is deployed. Order (fail fast):

1. YAML syntax and duplicate keys (all YAML in the repo, except `yaml_exclude` globs)
2. Data contract rules
3. Job rules on the job YAML (offline: `databricks.yml` plus its `include:` globs, exact file names)
4. `databricks bundle validate` (read-only, needs workspace auth)
5. Job rules again on the merged bundle JSON (covers `targets.*` overrides)

Deploy (`databricks-cd.yml`) `needs:` this gate. Enable/disable, severity and options for every rule live in
[validation/rules.json](validation/rules.json). A `warning` is reported but does not fail the run.

| ID | Name(s) | Checks | Evidence in the EDH pipeline code (enterprise-data-hub-dbx-de) |
|---|---|---|---|
| Y1 | YAML_SYNTAX | Every YAML file parses | |
| Y2 | YAML_DUPLICATE_KEY | No key written twice in one mapping. Anchors, aliases and `<<` merges are allowed | YAML loaders silently keep the last key |
| C1 | CDC_PRIMARY_KEY_REQUIRED | `cdc_load`, `api_cdc_load`, `file_based_cdc_load`: `cdcApplyChanges.primary_key` is a non-empty list of non-blank names | loaders read `cdcApplyChanges['primary_key']` |
| C2 | PIPELINE_NAME_REQUIRED | `pipeline_name` present and not blank | metadata loader `required_columns` |
| C3 | SOURCE_SERVER_REQUIRED | `source_server` is a non-empty list; each entry has a non-blank `server` | `required_columns`, source resolution |
| C4 | REQUIRED_FIELDS | `domain`, `pipeline_process_type`, `layer_details` not blank; `target_server` non-empty list | `required_columns` |
| C5 | PROCESS_TYPE_ALLOWED | `pipeline_process_type` is `full_load`, `cdc_load`, `api_ingestion`, `api_cdc_load` or `file_based_cdc_load` | dispatch in `dh_main_dlt.py` |
| C6 | DUPLICATE_PIPELINE | `(domain, pipeline_name)` unique across contracts | metadata table primary key |
| C7 | CDC_TYPE_VALID | `cdc_load`: `cdcApplyChanges.cdc_type` is 1 or 2 | `process_cdc_load` handles 1 and 2 |
| J1 | TASK_SELF_DEPENDENCY, TASK_UNKNOWN_DEPENDENCY, TASK_DEPENDENCY_CYCLE | Task dependency graph of each job is valid | |
| J2 | DUPLICATE_TASK_KEY | No duplicate `task_key`. Scope `per_job` (default) or `global` | |
| J3 | TASK_CONFIG | Job and task are mappings, `task_key` not blank, `depends_on` is a list of `{task_key}`, at most one task type. No known task type is a warning | |
| J4 | JOB_CONTRACT_REFERENCE | Notebook task `domain`/`layer`/`process_table` match a contract `(domain, layer_details, pipeline_name)`. **Warning** for now | `get_meta_config` selects contracts this way |

Contracts are read from `src/data_contracts/` (all `.yml`, `.yaml`, `.json`, nested). `*.odcs.yaml` files use a
different format and are skipped (`--exclude` to change). Allowed values for `layer_details` are not checked: the
code has no fixed list.

**Baseline on the reference repo (read-only):** `main`: 359 contracts, 40 jobs, 0 errors, 22 J4 warnings.
`stage`: fails J2 (2 duplicate task keys in `dh_finance_hub_daily_run_main_silver.yml`).

### EDH validation sandbox

[sandbox/edh-etl-bundle-validation/](sandbox/edh-etl-bundle-validation/) holds a copy of the EDH `databricks.yml` with
only the bundle name changed (`edh-etl-bundle-validation`), plus synthetic sample jobs and contracts in the real format.
CI job `validate-edh-sandbox` runs all offline rules on it. Tests inject faults into a copy of it. **Never deploy it.**

**J2 scope:** precedence is `--j2-scope` flag > `J2_SCOPE` env var > `rules.json` (`J2.scope`) > `per_job`.
In the workflow set the `j2_scope` input.

### Run locally

```bash
pip install -r validation/requirements.txt pytest
python -m pytest -q validation                                   # unit tests
python validation/check_yaml.py --root .
python validation/check_contracts.py --contracts-path src/data_contracts
python validation/check_job_graph.py --bundle-dir . --contracts-path src/data_contracts   # offline job checks
# against the EDH repo (read-only), or the sandbox:
EDH_REFERENCE_REPO=../enterprise-data-hub-dbx-de python -m pytest -q validation -k reference
python validation/check_job_graph.py --bundle-dir sandbox/edh-etl-bundle-validation --contracts-path sandbox/edh-etl-bundle-validation/src/data_contracts
databricks bundle validate -t test -o json > bundle.json          # read-only; needs auth
python validation/check_job_graph.py bundle.json                  # job checks after merge
```

### Add a rule

1. Contract rule: add `validation/schemas/Cn-....schema.json` and an entry `"Cn"` in `rules.json` with `schema`.
2. Job rule: add a check function in `validation/check_job_graph.py`, call it from `run_checks`, report through `Report.add`, and add an entry in `rules.json`.
3. Add a passing and a failing fixture under `validation/tests/fixtures/` and a test.

### Use from another repo

Pin a version tag of this repo (scripts and rules are resolved from the same tag):

```yaml
permissions:
  contents: read
jobs:
  validate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: AGCO-OneDigital/enterprise-data-hub-utilities-all/.github/actions/bundle-validation@v1.0.0
        with:
          target: test
          contracts_path: src/data_contracts  # also: run_bundle_validate, bundle_path, jobs_path, rules_file, j2_scope, yaml_exclude
          databricks_host: ${{ secrets.DATABRICKS_HOST }}
          databricks_client_id: ${{ secrets.DATABRICKS_CLIENT_ID }}
          databricks_client_secret: ${{ secrets.DATABRICKS_CLIENT_SECRET }}
```

Pass `rules_file` to use the consuming repo's own rules. The tag must be created and pushed by the team.

### Manual settings (not changed by this repo)

- Branch protection on `test`, `stage`, `main`: make the `validate`, `validate-edh-sandbox` and `unit-tests` jobs of "Databricks Bundle Validation" required status checks.
- Check reviewers/secrets on the `edh-test`, `edh-stage`, `edh-prod` environments. Secrets are not available to fork PRs, so validate fails there.
- If this repo is private, allow its actions to be used by other repos (Settings > Actions > General > Access).

### Suggested extra rules (for team review, not implemented)

| Suggestion | Proposal |
|---|---|
| Every task defines compute (cluster or serverless) | mandatory |
| No hardcoded workspace hosts/IDs in resources | mandatory |
| Each job has an owner/tags | optional |
| Each job schedule/trigger is explicit (set or paused) | optional |
| Contract target table follows naming convention | optional |
