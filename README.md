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

| ID | Name(s) | Checks |
|---|---|---|
| Y1 | YAML_SYNTAX | Every YAML file parses |
| Y2 | YAML_DUPLICATE_KEY | No key written twice in one mapping. Anchors, aliases and `<<` merges are allowed |
| C1 | CDC_PRIMARY_KEY_REQUIRED | If the process type is CDC load, the primary key is a non-empty list of non-blank strings |
| C2 | PIPELINE_NAME_REQUIRED | Pipeline name is present, a string, and not blank |
| C3 | SOURCE_SERVER_REQUIRED | Source server is present, a string, and not blank |
| J1 | TASK_SELF_DEPENDENCY, TASK_UNKNOWN_DEPENDENCY, TASK_DEPENDENCY_CYCLE | Task dependency graph of each job is valid |
| J2 | DUPLICATE_TASK_KEY | No duplicate `task_key`. Scope `per_job` (default) or `global` |
| J3 | TASK_CONFIG | Job and task are mappings, `task_key` is not blank, `depends_on` is a list of `{task_key}`, at most one task type. No known task type is a warning (`no_task_type_severity`) |

**Placeholders (to confirm):** the repo has no data contracts yet, so the contract field names are placeholders
(`pipeline.name`, `pipeline.process_type: CDC_LOAD`, `primary_key`, `source.server`), and contracts are expected as
YAML/JSON under `data_contracts/`. Edit only the files in [validation/schemas/](validation/schemas/) to match
the real format. Other mandatory fields and allowed values (for example process types) are not checked until
they are confirmed.

**J2 scope:** precedence is `--j2-scope` flag > `J2_SCOPE` env var > `rules.json` (`J2.scope`) > `per_job`.
In the workflow set the `j2_scope` input.

### Run locally

```bash
pip install -r validation/requirements.txt pytest
python -m pytest -q validation                                   # unit tests
python validation/check_yaml.py --root .
python validation/check_contracts.py --contracts-path data_contracts
python validation/check_job_graph.py --bundle-dir .              # offline job checks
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
          contracts_path: data_contracts      # also: bundle_path, jobs_path, rules_file, j2_scope, yaml_exclude
          databricks_host: ${{ secrets.DATABRICKS_HOST }}
          databricks_client_id: ${{ secrets.DATABRICKS_CLIENT_ID }}
          databricks_client_secret: ${{ secrets.DATABRICKS_CLIENT_SECRET }}
```

Pass `rules_file` to use the consuming repo's own rules. The tag must be created and pushed by the team.

### Manual settings (not changed by this repo)

- Branch protection on `test`, `stage`, `main`: make the `validate` job of "Databricks Bundle Validation" (and `unit-tests`) a required status check.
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
