"""Tests for the CI validation rules. Numbered TEST n refer to the review checklist.

Contract tests use the real EDH contract format (enterprise-data-hub-dbx-de)."""
import json
import os
import shutil
import subprocess
import sys
import textwrap

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
VDIR = os.path.dirname(HERE)
sys.path.insert(0, VDIR)
import check_contracts  # noqa: E402
import check_job_graph  # noqa: E402
import check_yaml  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
RULES = os.path.join(VDIR, "rules.json")
needs_cjs = pytest.mark.skipif(shutil.which("check-jsonschema") is None, reason="check-jsonschema not installed")

NB = "notebook_task: {notebook_path: ./nb}"


# ------------------------------------------------------------------ helpers
def write(base, rel, text):
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(text))
    return p


def bundle(tmp_path, *job_files):
    """Create a bundle dir with databricks.yml including resources/**/*.yml and the given job files."""
    write(tmp_path, "databricks.yml", """\
        bundle:
          name: demo
        include:
          - resources/**/*.yml
        variables:
          nb_root: {default: ./src}
        targets:
          test: {default: true}
        """)
    for i, body in enumerate(job_files):
        write(tmp_path, f"resources/jobs/sub/job_{i}.yml", body)
    return tmp_path


def jobs_yaml(tmp_path, capsys, *job_files, extra=()):
    rc = check_job_graph.main(["--bundle-dir", str(bundle(tmp_path, *job_files)), "--rules", RULES, *extra])
    return rc, capsys.readouterr().out


def job(name, tasks_yaml):
    return f"resources:\n  jobs:\n    {name}:\n      name: {name}\n      tasks:\n" + textwrap.indent(
        textwrap.dedent(tasks_yaml), "        ")


def contracts(path, capsys, rules=RULES):
    rc = check_contracts.main(["--contracts-path", str(path), "--rules", rules])
    return rc, capsys.readouterr().out


def contract(tmp_path, name, text):
    return write(tmp_path, f"contracts/{name}", text)


def graph_json(name, capsys, *extra):
    rc = check_job_graph.main([os.path.join(FIX, "jobs", name), "--rules", RULES, "--jobs-dir", "none", *extra])
    return rc, capsys.readouterr().out


# ------------------------------------------------------------------ jobs (YAML mode)
def test_01_valid_job_passes(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("etl", f"""\
        - task_key: extract
          {NB}
        - task_key: load
          spark_python_task: {{python_file: ./load.py}}
          depends_on: [{{task_key: extract}}]
        - task_key: refresh
          pipeline_task: {{pipeline_id: "${{resources.pipelines.p.id}}"}}
          depends_on: [{{task_key: load, outcome: "true"}}]
        """))
    assert rc == 0, out
    assert "RESULT: PASSED" in out and "Errors found: 0" in out


def test_02_self_dependency_fails(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("example_job", f"""\
        - task_key: task_A
          {NB}
          depends_on: [{{task_key: task_A}}]
        """))
    assert rc == 1
    assert "TASK_SELF_DEPENDENCY" in out and "Task 'task_A' cannot depend on itself" in out
    assert "Job: example_job" in out and "job_0.yml" in out


def test_03_duplicate_task_key_in_one_job_fails(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("cust", f"""\
        - task_key: customer_load
          {NB}
        - task_key: customer_load
          {NB}
        """))
    assert rc == 1 and "DUPLICATE_TASK_KEY" in out and "customer_load" in out


def test_04_same_task_key_in_separate_jobs_passes(tmp_path, capsys):
    a = job("job_a", f"- task_key: load\n  {NB}\n")
    b = job("job_b", f"- task_key: load\n  {NB}\n")
    rc, out = jobs_yaml(tmp_path, capsys, a, b)
    assert rc == 0, out
    rc, out = jobs_yaml(tmp_path, capsys, a, b, extra=("--j2-scope", "global"))
    assert rc == 1 and "used in several jobs" in out


def test_04b_two_jobs_in_one_file_same_key_passes(tmp_path, capsys):
    body = ("resources:\n  jobs:\n"
            f"    a:\n      tasks:\n        - task_key: load\n          {NB}\n"
            f"    b:\n      tasks:\n        - task_key: load\n          {NB}\n")
    rc, out = jobs_yaml(tmp_path, capsys, body)
    assert rc == 0, out


def test_05_unknown_dependency_fails(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("j", f"""\
        - task_key: task_A
          {NB}
          depends_on: [{{task_key: nonexistent_task}}]
        """))
    assert rc == 1 and "TASK_UNKNOWN_DEPENDENCY" in out and "'nonexistent_task'" in out


def test_06_cycle_fails(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("j", f"""\
        - task_key: A
          {NB}
          depends_on: [{{task_key: B}}]
        - task_key: B
          {NB}
          depends_on: [{{task_key: C}}]
        - task_key: C
          {NB}
          depends_on: [{{task_key: A}}]
        """))
    assert rc == 1 and "TASK_DEPENDENCY_CYCLE" in out and "Circular dependency" in out


def test_19_malformed_depends_on_fails(tmp_path, capsys):
    for bad in ("depends_on: task_B", "depends_on: [task_B]", "depends_on: [{task_key: ''}]"):
        rc, out = jobs_yaml(tmp_path, capsys, job("j", f"- task_key: A\n  {NB}\n  {bad}\n"))
        assert rc == 1 and "TASK_CONFIG" in out, bad


@pytest.mark.parametrize("task", ["- task_key: ''\n  " + NB, "- task_key: '   '\n  " + NB, "- " + NB,
                                  "- not_a_mapping"])
def test_task_key_required(tmp_path, capsys, task):
    rc, out = jobs_yaml(tmp_path, capsys, job("j", task + "\n"))
    assert rc == 1 and "TASK_CONFIG" in out


def test_multiple_task_types_fail_and_other_types_pass(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("j", f"- task_key: A\n  {NB}\n  sql_task: {{query: {{query_id: q}}}}\n"))
    assert rc == 1 and "more than one task type" in out
    ok = "".join(f"- task_key: t{i}\n  {t}: {{}}\n" for i, t in enumerate(
        ["python_wheel_task", "sql_task", "pipeline_task", "run_job_task", "spark_python_task"]))
    rc, out = jobs_yaml(tmp_path, capsys, job("j", ok))
    assert rc == 0, out


def test_unknown_task_type_is_warning_only(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("j", "- task_key: A\n  brand_new_task: {}\n"))
    assert rc == 0 and "[WARN]" in out and "Warnings: 1" in out


def test_15_databricks_variable_references_pass(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, job("j", """\
        - task_key: "${var.prefix}_extract"
          notebook_task: {notebook_path: "${var.nb_root}/extract", base_parameters: {env: "${bundle.target}"}}
          existing_cluster_id: "${var.cluster_id}"
        """))
    assert rc == 0, out


def test_yaml_mode_reports_unparsable_job_file(tmp_path, capsys):
    rc, out = jobs_yaml(tmp_path, capsys, "resources:\n  jobs:\n    j: [unclosed\n")
    assert rc == 1 and "YAML_SYNTAX" in out


# ------------------------------------------------------------------ jobs (bundle JSON mode, existing fixtures)
def test_json_mode_pass(capsys):
    rc, out = graph_json("pass.json", capsys)
    assert rc == 0, out


@pytest.mark.parametrize("fname,name", [
    ("J1_self.json", "TASK_SELF_DEPENDENCY"), ("J1_unknown.json", "TASK_UNKNOWN_DEPENDENCY"),
    ("J1_cycle.json", "TASK_DEPENDENCY_CYCLE"), ("J2_dup_in_job.json", "DUPLICATE_TASK_KEY")])
def test_json_mode_fails(fname, name, capsys):
    rc, out = graph_json(fname, capsys)
    assert rc == 1 and "::error file=" in out and name in out and "job_a" in out


def test_j2_scope_precedence(capsys, monkeypatch):
    assert graph_json("J2_dup_across_jobs.json", capsys)[0] == 0
    assert graph_json("J2_dup_across_jobs.json", capsys, "--j2-scope", "global")[0] == 1
    monkeypatch.setenv("J2_SCOPE", "global")
    assert graph_json("J2_dup_across_jobs.json", capsys)[0] == 1
    assert graph_json("J2_dup_across_jobs.json", capsys, "--j2-scope", "per_job")[0] == 0
    monkeypatch.setenv("J2_SCOPE", "bogus")
    rc, out = graph_json("pass.json", capsys)
    assert rc == 2 and "Invalid J2 scope" in out


def test_disabled_rule_is_skipped(tmp_path, capsys):
    rules = json.load(open(RULES))
    rules["rules"]["J1"]["enabled"] = False
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(rules))
    rc = check_job_graph.main([os.path.join(FIX, "jobs", "J1_self.json"), "--rules", str(p), "--jobs-dir", "none"])
    assert rc == 0


# ------------------------------------------------------------------ contracts (real EDH format)
import copy  # noqa: E402

import yaml  # noqa: E402

BASE = {
    "id": None, "spark_function": "{}", "domain": "finance", "version": "1.0.0", "status": "active",
    "pipeline_process_type": "cdc_load", "physicalType": "table", "pipeline_name": "finance_gl_accounts_silver",
    "created_by": "EDH", "updated_by": "EDH", "layer_details": "bronze_to_silver", "task_name": "NA",
    "dq_check": {}, "process_transform_column": {}, "processed_data_governance": {},
    "cdcApplyChanges": {"primary_key": ["account_id", "company_code"], "cdc_type": 1},
    "target_server": [{"server": "databricks-silver", "catalog": "silver_layer_$env", "schema": "finance_hub",
                       "targetPhysicalName": "gl_accounts"}],
    "source_server": [{"server": "databricks-bronze", "type": "table", "catalog": "bronze_layer_$env",
                       "schema": "src", "tablename": "GL_ACCOUNTS", "temp_table_name": "GL"}],
    "sql_transformation": [{"result_table": "gl_accounts", "sql": "SELECT * FROM GL"}],
}
DELETE = object()


def make_contract(tmp_path, name="c.yaml", **changes):
    """Write BASE with changes. Dotted keys reach into cdcApplyChanges; DELETE removes a key."""
    d = copy.deepcopy(BASE)
    for key, val in changes.items():
        target, k = (d["cdcApplyChanges"], key.split("__", 1)[1]) if key.startswith("cdc__") else (d, key)
        if val is DELETE:
            target.pop(k, None)
        else:
            target[k] = val
    p = tmp_path / "contracts" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(d, sort_keys=False))
    return p


@needs_cjs
def test_08_valid_cdc_contract_passes(tmp_path, capsys):
    make_contract(tmp_path)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0, out


@needs_cjs
@pytest.mark.parametrize("ptype", ["cdc_load", "api_cdc_load", "file_based_cdc_load"])
@pytest.mark.parametrize("change", [
    {"cdcApplyChanges": DELETE}, {"cdcApplyChanges": None}, {"cdcApplyChanges": "{}"}, {"cdcApplyChanges": {}},
    {"cdc__primary_key": DELETE}, {"cdc__primary_key": None}, {"cdc__primary_key": []}, {"cdc__primary_key": ["  "]},
    {"cdc__primary_key": "account_id"}, {"cdc__primary_key": [{"col": "id"}]}])
def test_07_cdc_without_valid_primary_key_fails(tmp_path, capsys, ptype, change):
    make_contract(tmp_path, pipeline_process_type=ptype, **change)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "C1 CDC_PRIMARY_KEY_REQUIRED" in out, out


@needs_cjs
@pytest.mark.parametrize("cdc", ["{}", {}, {"primary_key": None, "cdc_type": None}])
def test_17_full_load_without_primary_key_passes(tmp_path, capsys, cdc):
    make_contract(tmp_path, pipeline_process_type="full_load", cdcApplyChanges=cdc)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0, out


@needs_cjs
@pytest.mark.parametrize("val", [DELETE, None, "", "   ", 42])
def test_09_18_pipeline_name_required(tmp_path, capsys, val):
    make_contract(tmp_path, pipeline_name=val)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "C2 PIPELINE_NAME_REQUIRED" in out


@needs_cjs
@pytest.mark.parametrize("val", [DELETE, None, [], "databricks-bronze", [{"type": "table"}], [{"server": " "}], ["x"]])
def test_10_source_server_required(tmp_path, capsys, val):
    make_contract(tmp_path, source_server=val)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "C3 SOURCE_SERVER_REQUIRED" in out


@needs_cjs
@pytest.mark.parametrize("field,val", [("domain", DELETE), ("domain", " "), ("layer_details", DELETE),
                                       ("layer_details", ""), ("target_server", DELETE), ("target_server", []),
                                       ("pipeline_process_type", DELETE)])
def test_c4_required_fields(tmp_path, capsys, field, val):
    make_contract(tmp_path, **{field: val})
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "C4 REQUIRED_FIELDS" in out


@needs_cjs
@pytest.mark.parametrize("val", ["CDC_LOAD", "cdc", "incremental", "full load"])
def test_c5_unknown_process_type_fails(tmp_path, capsys, val):
    make_contract(tmp_path, pipeline_process_type=val)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "C5 PROCESS_TYPE_ALLOWED" in out


@needs_cjs
@pytest.mark.parametrize("val,ok", [(1, True), (2, True), (DELETE, False), (None, False), (3, False), ("1", False)])
def test_c7_cdc_type(tmp_path, capsys, val, ok):
    make_contract(tmp_path, cdc__cdc_type=val)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert (rc == 0) == ok and (("C7 CDC_TYPE_VALID" in out) != ok), out


@needs_cjs
def test_c7_not_required_for_api_cdc(tmp_path, capsys):
    make_contract(tmp_path, pipeline_process_type="api_cdc_load", cdc__cdc_type=DELETE)
    assert contracts(tmp_path / "contracts", capsys)[0] == 0


@needs_cjs
def test_c6_duplicate_pipeline(tmp_path, capsys):
    make_contract(tmp_path, "a/one.yaml")
    make_contract(tmp_path, "b/two.yaml")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and out.count("C6 DUPLICATE_PIPELINE") >= 2 and "one.yaml" in out and "two.yaml" in out
    make_contract(tmp_path, "b/two.yaml", domain="sales")  # same name, other domain: allowed
    assert contracts(tmp_path / "contracts", capsys)[0] == 0


@needs_cjs
def test_16_optional_fields_omitted_pass(tmp_path, capsys):
    make_contract(tmp_path, id=DELETE, spark_function=DELETE, dq_check=DELETE, task_name=DELETE,
                  process_transform_column=DELETE, processed_data_governance=DELETE, sql_transformation=DELETE,
                  physicalType=DELETE, created_by=DELETE, updated_by=DELETE, version=DELETE)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0, out


@needs_cjs
def test_odcs_files_excluded_by_default(tmp_path, capsys):
    make_contract(tmp_path)
    p = tmp_path / "contracts" / "x.odcs.yaml"
    p.write_text("apiVersion: v3\nkind: DataContract\ndataProduct: x\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0 and "Files checked: 1" in out


@needs_cjs
def test_13_14_multiple_files_nested(tmp_path, capsys):
    make_contract(tmp_path, "a/one.yaml")
    make_contract(tmp_path, "b/deep/two.yaml", pipeline_name="p2", pipeline_process_type="full_load", cdcApplyChanges="{}")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0 and "Files checked: 2" in out, out
    make_contract(tmp_path, "b/bad.yaml", pipeline_name="p3", source_server=[])
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "Files checked: 3" in out and "Passed: 2" in out and "Failed: 1" in out


@needs_cjs
def test_contract_rule_as_warning(tmp_path, capsys):
    rules = json.load(open(RULES))
    rules["rules"]["C2"]["severity"] = "warning"
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(rules))
    shutil.copytree(os.path.join(VDIR, "schemas"), tmp_path / "schemas")
    make_contract(tmp_path, pipeline_name="")
    rc, out = contracts(tmp_path / "contracts", capsys, str(p))
    assert rc == 0 and "::warning file=" in out and "PIPELINE_NAME_REQUIRED" in out


# ------------------------------------------------------------------ sandbox bundle (real structure) + J4
SANDBOX = os.path.join(os.path.dirname(VDIR), "sandbox", "edh-etl-bundle-validation")


@pytest.fixture
def sandbox(tmp_path):
    dest = tmp_path / "sb"
    shutil.copytree(SANDBOX, dest)
    return dest


def run_sandbox(sb, capsys):
    rc = check_job_graph.main(["--bundle-dir", str(sb), "--rules", RULES,
                               "--contracts-path", str(sb / "src" / "data_contracts")])
    return rc, capsys.readouterr().out


def test_sandbox_bundle_name_is_not_the_real_one():
    text = open(os.path.join(SANDBOX, "databricks.yml")).read()
    assert "name: edh-etl-bundle-validation" in text and "name: edh-etl-bundle\n" not in text


@needs_cjs
def test_sandbox_passes_all_checks(sandbox, capsys):
    rc, out = run_sandbox(sandbox, capsys)
    assert rc == 0 and "Warnings: 0" in out, out
    rc, out = contracts(sandbox / "src" / "data_contracts", capsys)
    assert rc == 0, out
    rc = check_yaml.main(["--root", str(sandbox), "--rules", RULES])
    assert rc == 0


def test_sandbox_fault_self_dependency(sandbox, capsys):
    f = sandbox / "resources/jobs/sample_finance_hub_daily_run_main_silver.yml"
    f.write_text(f.read_text().replace('task_key: "sample_finance_gl_accounts_silver"\n          notebook_task',
                                       'task_key: "sample_finance_cost_centers_silver"\n          notebook_task', 0)
                 .replace('            - task_key: "sample_finance_gl_accounts_silver"',
                          '            - task_key: "sample_finance_cost_centers_silver"'))
    rc, out = run_sandbox(sandbox, capsys)
    assert rc == 1 and "TASK_SELF_DEPENDENCY" in out and "sample_finance_hub_daily_run_main_silver.yml" in out


def test_sandbox_fault_duplicate_task_key(sandbox, capsys):
    f = sandbox / "resources/jobs/sample_finance_hub_daily_run_main_silver.yml"
    t = f.read_text()
    f.write_text(t.replace('- task_key: "sample_finance_cost_centers_silver"', '- task_key: "sample_finance_gl_accounts_silver"'))
    rc, out = run_sandbox(sandbox, capsys)
    assert rc == 1 and "DUPLICATE_TASK_KEY" in out


def test_j4_missing_contract_is_warning(sandbox, capsys):
    (sandbox / "src/data_contracts/finance/gold_layer_contracts/sample_gl_summary.yaml").unlink()
    rc, out = run_sandbox(sandbox, capsys)
    assert rc == 0 and "J4 JOB_CONTRACT_REFERENCE" in out and "sample_finance_gl_summary_gold" in out
    assert "Warnings: 1" in out


def test_j4_hint_for_wrong_layer(sandbox, capsys):
    f = sandbox / "resources/jobs/sample_finance_hub_daily_run_main_gold.yml"
    f.write_text(f.read_text().replace('layer: "silver_to_gold"', 'layer: "bronze_to_silver"'))
    rc, out = run_sandbox(sandbox, capsys)
    assert "J4 JOB_CONTRACT_REFERENCE" in out and "exists for domain 'finance' / layer 'silver_to_gold'" in out


def test_j4_comma_separated_process_table(sandbox, capsys):
    f = sandbox / "resources/jobs/sample_finance_hub_daily_run_main_silver.yml"
    f.write_text(f.read_text().replace('process_table: "sample_finance_gl_accounts_silver"',
                                       'process_table: "sample_finance_gl_accounts_silver, sample_finance_cost_centers_silver"'))
    assert run_sandbox(sandbox, capsys)[0] == 0
    f.write_text(f.read_text().replace(", sample_finance_cost_centers_silver", ", nope_silver"))
    rc, out = run_sandbox(sandbox, capsys)
    assert "process_table 'nope_silver'" in out


def test_j4_error_when_configured(sandbox, capsys, tmp_path):
    rules = json.load(open(RULES))
    rules["rules"]["J4"]["severity"] = "error"
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(rules))
    (sandbox / "src/data_contracts/finance/gold_layer_contracts/sample_gl_summary.yaml").unlink()
    rc = check_job_graph.main(["--bundle-dir", str(sandbox), "--rules", str(p),
                               "--contracts-path", str(sandbox / "src/data_contracts")])
    assert rc == 1


# ------------------------------------------------------------------ regression on the real reference repo (read-only)
REF = os.environ.get("EDH_REFERENCE_REPO", os.path.join(os.path.dirname(os.path.dirname(VDIR)), "enterprise-data-hub-dbx-de"))
needs_ref = pytest.mark.skipif(not os.path.isfile(os.path.join(REF, "databricks.yml")),
                               reason="reference repo not available (set EDH_REFERENCE_REPO)")


@needs_ref
@needs_cjs
def test_reference_repo_has_no_false_positives(capsys):
    assert contracts(os.path.join(REF, "src", "data_contracts"), capsys)[0] == 0
    rc = check_job_graph.main(["--bundle-dir", REF, "--rules", RULES,
                               "--contracts-path", os.path.join(REF, "src", "data_contracts")])
    out = capsys.readouterr().out
    assert rc == 0 and "Errors found: 0" in out, out
    assert check_yaml.main(["--root", REF, "--rules", RULES]) == 0


# ------------------------------------------------------------------ YAML syntax / duplicates
def yaml_check(root, capsys):
    rc = check_yaml.main(["--root", str(root), "--rules", RULES, "--exclude", "none"])
    return rc, capsys.readouterr().out


def test_11_invalid_yaml_syntax_fails(tmp_path, capsys):
    write(tmp_path, "ok.yml", "a: 1\n")
    write(tmp_path, "bad.yml", "a: [1, 2\nb: 3\n")
    rc, out = yaml_check(tmp_path, capsys)
    assert rc == 1 and "YAML_SYNTAX" in out and "bad.yml" in out and "Passed: 1" in out


def test_12_duplicate_mapping_key_fails(tmp_path, capsys):
    write(tmp_path, "dup.yml", "tasks:\n  - task_key: a\n    notebook_task: {}\n    task_key: b\n")
    rc, out = yaml_check(tmp_path, capsys)
    assert rc == 1 and "YAML_DUPLICATE_KEY" in out and "duplicate key 'task_key'" in out and "dup.yml:4" in out


def test_yaml_valid_constructs_pass(tmp_path, capsys):
    write(tmp_path, "anchors.yml", """\
        defaults: &d {cluster: small, retries: 1}
        job_a:
          <<: *d
          retries: 3
        job_b: *d
        """)
    write(tmp_path, ".github/wf.yml", "on: [push]\njobs:\n  x:\n    if: ${{ github.ref_name == 'test' }}\n"
                                      "    steps: [{run: 'echo ${{ secrets.X }}'}]\n")
    write(tmp_path, "bundle.yml", "x: ${var.a}\ny: '${bundle.target}'\n---\nsecond: doc\n")
    rc, out = yaml_check(tmp_path, capsys)
    assert rc == 0, out


def test_yaml_default_excludes_fixtures(capsys):
    rc = check_yaml.main(["--root", os.path.dirname(VDIR), "--rules", RULES])
    out = capsys.readouterr().out
    assert rc == 0, out


# ------------------------------------------------------------------ exit codes (CLI)
def test_20_cli_exits_non_zero_on_errors(tmp_path):
    write(tmp_path, "bad.yml", "a: [\n")
    py = sys.executable
    r = subprocess.run([py, os.path.join(VDIR, "check_yaml.py"), "--root", str(tmp_path), "--exclude", "none"],
                       capture_output=True, text=True)
    assert r.returncode == 1 and "RESULT: FAILED" in r.stdout
    r = subprocess.run([py, os.path.join(VDIR, "check_job_graph.py"), os.path.join(FIX, "jobs", "J1_cycle.json")],
                       capture_output=True, text=True)
    assert r.returncode == 1
    r = subprocess.run([py, os.path.join(VDIR, "check_job_graph.py"), os.path.join(FIX, "jobs", "pass.json")],
                       capture_output=True, text=True)
    assert r.returncode == 0
