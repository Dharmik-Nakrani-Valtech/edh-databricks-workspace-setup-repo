import json
import os
import shutil
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import check_contracts  # noqa: E402
import check_job_graph  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
RULES = os.path.join(os.path.dirname(HERE), "rules.json")
needs_cjs = pytest.mark.skipif(shutil.which("check-jsonschema") is None, reason="check-jsonschema not installed")


def contracts(dirname, capsys, rules=RULES):
    rc = check_contracts.main(["--contracts-path", os.path.join(FIX, "contracts", dirname), "--rules", rules])
    return rc, capsys.readouterr().out


def graph(name, capsys, *extra):
    rc = check_job_graph.main([os.path.join(FIX, "jobs", name), "--rules", RULES, "--jobs-dir", "none", *extra])
    return rc, capsys.readouterr().out


@needs_cjs
def test_contracts_pass(capsys):
    rc, out = contracts("pass", capsys)
    assert rc == 0 and "::error" not in out


@needs_cjs
@pytest.mark.parametrize("rule,dirname,fname", [
    ("C1", "C1", "fail_cdc_no_pk.yml"),
    ("C1", "C1", "fail_cdc_empty_pk.yml"),
    ("C2", "C2", "fail_no_name.yml"),
    ("C3", "C3", "fail_no_server.yml"),
])
def test_contract_rule_fails(rule, dirname, fname, capsys):
    rc, out = contracts(dirname, capsys)
    assert rc == 1
    assert f"::error file=" in out and fname in out and f"[{rule}]" in out


@needs_cjs
def test_contract_rule_can_be_disabled_or_warning(tmp_path, capsys):
    rules = json.load(open(RULES))
    rules["rules"]["C2"]["severity"] = "warning"
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(rules))
    shutil.copytree(os.path.dirname(RULES) + "/schemas", tmp_path / "schemas")
    rc, out = contracts("C2", capsys, str(p))
    assert rc == 0 and "::warning file=" in out and "[C2]" in out


def test_graph_pass(capsys):
    rc, out = graph("pass.json", capsys)
    assert rc == 0 and "::error" not in out


@pytest.mark.parametrize("fname,rule,text", [
    ("J1_self.json", "J1", "depends on itself"),
    ("J1_unknown.json", "J1", "unknown task_key 'zzz'"),
    ("J1_cycle.json", "J1", "dependency cycle"),
    ("J2_dup_in_job.json", "J2", "duplicate task_key 'a'"),
])
def test_graph_fails(fname, rule, text, capsys):
    rc, out = graph(fname, capsys)
    assert rc == 1 and "::error file=" in out and f"[{rule}]" in out and text in out and "job_a" in out


def test_j2_scope_configurable(capsys, monkeypatch):
    rc, out = graph("J2_dup_across_jobs.json", capsys)  # default per_job: allowed
    assert rc == 0
    rc, out = graph("J2_dup_across_jobs.json", capsys, "--j2-scope", "global")
    assert rc == 1 and "[J2]" in out
    monkeypatch.setenv("J2_SCOPE", "global")
    rc, _ = graph("J2_dup_across_jobs.json", capsys)
    assert rc == 1
    rc, _ = graph("J2_dup_across_jobs.json", capsys, "--j2-scope", "per_job")  # flag beats env
    assert rc == 0


def test_invalid_scope_from_env(capsys, monkeypatch):
    monkeypatch.setenv("J2_SCOPE", "bogus")
    rc, out = graph("pass.json", capsys)
    assert rc == 2 and "Invalid J2 scope" in out
