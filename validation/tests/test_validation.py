"""Tests for the CI validation rules. Numbered TEST n refer to the review checklist."""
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


# ------------------------------------------------------------------ contracts
VALID_CDC = "pipeline:\n  name: orders\n  process_type: CDC_LOAD\nprimary_key: [order_id]\nsource:\n  server: srv1\n"


@needs_cjs
def test_08_cdc_with_primary_key_passes(tmp_path, capsys):
    contract(tmp_path, "orders.yml", VALID_CDC)
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0, out


@needs_cjs
@pytest.mark.parametrize("pk", ["", "primary_key:\n", "primary_key: []\n", "primary_key: ['  ']\n",
                                "primary_key: order_id\n", "primary_key: [{col: id}]\n"])
def test_07_cdc_without_valid_primary_key_fails(tmp_path, capsys, pk):
    contract(tmp_path, "orders.yml", f"pipeline:\n  name: orders\n  process_type: CDC_LOAD\n{pk}source:\n  server: s\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "CDC_PRIMARY_KEY_REQUIRED" in out and "orders.yml" in out


@needs_cjs
def test_17_non_cdc_without_primary_key_passes(tmp_path, capsys):
    contract(tmp_path, "c.yml", "pipeline:\n  name: c\n  process_type: FULL_LOAD\nsource:\n  server: s\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0, out


@needs_cjs
@pytest.mark.parametrize("name", ["", "name:\n", "name: ''\n", "name: 42\n"])
def test_09_missing_pipeline_name_fails(tmp_path, capsys, name):
    contract(tmp_path, "c.yml", f"pipeline:\n  {name}  process_type: FULL_LOAD\nsource:\n  server: s\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "PIPELINE_NAME_REQUIRED" in out


@needs_cjs
@pytest.mark.parametrize("src", ["", "source: {}\n", "source:\n  server:\n", "source:\n  server: ''\n", "source: srv1\n"])
def test_10_missing_source_server_fails(tmp_path, capsys, src):
    contract(tmp_path, "c.yml", f"pipeline:\n  name: c\n  process_type: FULL_LOAD\n{src}")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "SOURCE_SERVER_REQUIRED" in out


@needs_cjs
def test_18_whitespace_only_mandatory_field_fails(tmp_path, capsys):
    contract(tmp_path, "c.yml", "pipeline:\n  name: '   '\n  process_type: FULL_LOAD\nsource:\n  server: \"\\t\"\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1 and "PIPELINE_NAME_REQUIRED" in out and "SOURCE_SERVER_REQUIRED" in out


@needs_cjs
def test_16_optional_fields_omitted_pass(tmp_path, capsys):
    # Only the fields the rules require; no description, owner, tags, primary_key (non-CDC).
    contract(tmp_path, "min.yml", "pipeline: {name: m}\nsource: {server: s}\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0, out


@needs_cjs
def test_13_14_multiple_files_nested(tmp_path, capsys):
    contract(tmp_path, "a/orders.yml", VALID_CDC)
    contract(tmp_path, "b/deep/c.json", json.dumps({"pipeline": {"name": "c"}, "source": {"server": "s"}}))
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 0 and "Files checked: 2" in out, out
    contract(tmp_path, "b/bad.yml", "pipeline:\n  process_type: CDC_LOAD\nsource: {server: s}\n")
    rc, out = contracts(tmp_path / "contracts", capsys)
    assert rc == 1
    assert "Files checked: 3" in out and "Passed: 2" in out and "Failed: 1" in out
    assert "PIPELINE_NAME_REQUIRED" in out and "CDC_PRIMARY_KEY_REQUIRED" in out and "Errors found: 2" in out


@needs_cjs
def test_contract_rule_as_warning(tmp_path, capsys):
    rules = json.load(open(RULES))
    rules["rules"]["C2"]["severity"] = "warning"
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(rules))
    shutil.copytree(os.path.join(VDIR, "schemas"), tmp_path / "schemas")
    rc, out = contracts(os.path.join(FIX, "contracts", "C2"), capsys, str(p))
    assert rc == 0 and "::warning file=" in out and "PIPELINE_NAME_REQUIRED" in out


@needs_cjs
@pytest.mark.parametrize("d,rule", [("C1", "CDC_PRIMARY_KEY_REQUIRED"), ("C2", "PIPELINE_NAME_REQUIRED"),
                                    ("C3", "SOURCE_SERVER_REQUIRED")])
def test_contract_fixture_dirs(capsys, d, rule):
    assert contracts(os.path.join(FIX, "contracts", "pass"), capsys)[0] == 0
    rc, out = contracts(os.path.join(FIX, "contracts", d), capsys)
    assert rc == 1 and rule in out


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
