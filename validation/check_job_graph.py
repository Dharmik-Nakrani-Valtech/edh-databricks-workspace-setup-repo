#!/usr/bin/env python3
"""Databricks job checks J1-J4.

Two input modes, same rules:
  * YAML mode (offline, before `bundle validate`, exact file names):
      check_job_graph.py --bundle-dir .
    Reads databricks.yml and every file matched by its `include:` globs, and checks
    each top-level `resources.jobs` entry. Target overrides (targets.*.resources) are
    partial by design and are checked in JSON mode after they are merged.
  * JSON mode (after merge, authoritative):
      databricks bundle validate -t <target> -o json > bundle.json
      check_job_graph.py bundle.json [--jobs-dir resources/jobs]

Rules:
  J1 TASK_SELF_DEPENDENCY / TASK_UNKNOWN_DEPENDENCY / TASK_DEPENDENCY_CYCLE (graphlib)
  J2 DUPLICATE_TASK_KEY, scope per_job (default) or global:
     --j2-scope > env J2_SCOPE > rules.json J2.scope > per_job
  J3 TASK_CONFIG: well-formed job/task/depends_on, non-blank task_key, at most one task type
  J4 JOB_CONTRACT_REFERENCE (with --contracts-path): notebook task domain/layer/process_table
     must match a contract (domain, layer_details, pipeline_name)

JSON mode is stdlib only; YAML mode imports PyYAML via check_yaml. Exit 1 on errors, 2 on bad usage.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from dataclasses import dataclass, field
from graphlib import CycleError, TopologicalSorter
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Report, load_rules  # noqa: E402


@dataclass
class JobDef:
    file: str
    key: str
    body: Any
    tasks: List[Tuple[str, List[str]]] = field(default_factory=list)  # (task_key, valid dep keys)


def _blank(v: Any) -> bool:
    return not isinstance(v, str) or not v.strip()


# ---------------------------------------------------------------- J3: structure
def parse_job(job: JobDef, report: Report, rules: Dict[str, dict]) -> None:
    """Validate structure (J3) and fill job.tasks with well-formed (task_key, deps)."""
    j3 = rules.get("J3", {})
    types = j3.get("task_types", [])
    add = lambda msg, task=None, sev=None: report.add(  # noqa: E731
        "J3", "TASK_CONFIG", job.file, msg, severity=sev, job=job.key, task=task)
    if not isinstance(job.body, dict):
        add(f"Job '{job.key}' must be a mapping, got {type(job.body).__name__}.")
        return
    tasks = job.body.get("tasks")
    if tasks is None:
        return  # jobs without tasks are allowed (e.g. defined elsewhere / overridden)
    if not isinstance(tasks, list):
        add(f"'tasks' of job '{job.key}' must be a list, got {type(tasks).__name__}.")
        return
    for i, t in enumerate(tasks):
        where = f"tasks[{i}]"
        if not isinstance(t, dict):
            add(f"{where} must be a mapping, got {type(t).__name__}.", task=where)
            continue
        key = t.get("task_key")
        if _blank(key):
            add(f"{where} has a missing or blank 'task_key'. Every task needs a unique, non-empty task_key.",
                task=where)
            continue
        deps: List[str] = []
        raw = t.get("depends_on")
        if raw is not None:
            if not isinstance(raw, list):
                add(f"'depends_on' of task '{key}' must be a list of {{task_key: ...}}, got "
                    f"{type(raw).__name__}.", task=key)
            else:
                for j, d in enumerate(raw):
                    if not isinstance(d, dict) or _blank(d.get("task_key")):
                        add(f"depends_on[{j}] of task '{key}' is malformed: expected a mapping with a "
                            f"non-empty 'task_key', got {d!r}.", task=key)
                    else:
                        deps.append(d["task_key"])
        present = [name for name in types if name in t]
        if len(present) > 1:
            add(f"Task '{key}' defines more than one task type ({', '.join(present)}); use exactly one.",
                task=key)
        elif not present and types:
            add(f"Task '{key}' has none of the known task types ({', '.join(types)}). "
                f"Check the task definition, or add the type to J3.task_types in rules.json.",
                task=key, sev=j3.get("no_task_type_severity", "warning"))
        job.tasks.append((key, deps))


# ---------------------------------------------------------------- J1: graph
def check_graph(job: JobDef, report: Report) -> None:
    keys = {k for k, _ in job.tasks}
    graph: Dict[str, set] = {}
    add = lambda name, msg, task: report.add("J1", name, job.file, msg, job=job.key, task=task)  # noqa: E731
    for k, deps in job.tasks:
        ok = set()
        for d in deps:
            if d == k:
                add("TASK_SELF_DEPENDENCY", f"Task '{k}' cannot depend on itself. Remove '{d}' from its depends_on.", k)
            elif d not in keys:
                add("TASK_UNKNOWN_DEPENDENCY",
                    f"Task '{k}' depends on '{d}', which is not a task of job '{job.key}'.", k)
            else:
                ok.add(d)
        graph.setdefault(k, set()).update(ok)
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as e:
        cycle = [str(x) for x in e.args[1]]
        add("TASK_DEPENDENCY_CYCLE", f"Circular dependency between tasks: {' -> '.join(cycle)}.", cycle[0])


# ---------------------------------------------------------------- J2: duplicates
def check_duplicates(jobs: List[JobDef], scope: str, report: Report) -> None:
    if scope == "global":
        owners: Dict[str, List[JobDef]] = {}
        for job in jobs:
            for k in {k for k, _ in job.tasks}:
                owners.setdefault(k, []).append(job)
        for k, js in owners.items():
            if len(js) > 1:
                names = ", ".join(f"{j.key} ({j.file})" for j in js)
                report.add("J2", "DUPLICATE_TASK_KEY", js[0].file,
                           f"task_key '{k}' is used in several jobs: {names} (J2 scope=global).", job=js[0].key, task=k)
    for job in jobs:
        seen = set()
        for k, _ in job.tasks:
            if k in seen:
                report.add("J2", "DUPLICATE_TASK_KEY", job.file,
                           f"task_key '{k}' is defined more than once in job '{job.key}'. Task keys must be "
                           f"unique within a job.", job=job.key, task=k)
            seen.add(k)


def run_checks(jobs: List[JobDef], scope: str, report: Report, rules: Dict[str, dict]) -> None:
    for job in jobs:
        parse_job(job, report, rules)
        check_graph(job, report)
    check_duplicates(jobs, scope, report)


# ---------------------------------------------------------------- J4: job -> contract reference
def check_contract_refs(jobs: List[JobDef], contracts: List[dict], report: Report) -> None:
    """Notebook tasks pass domain/layer/process_table to the common notebooks, which select
    contracts by (domain, layer_details, pipeline_name). A name with no contract loads nothing."""
    s = lambda v: v.strip() if isinstance(v, str) else None  # noqa: E731
    full = {(s(c.get("domain")), s(c.get("layer_details")), s(c.get("pipeline_name"))) for c in contracts}
    pairs = {(d, l) for d, l, _ in full}
    by_name: Dict[str, List[Tuple[str, str]]] = {}
    for d, l, n in full:
        by_name.setdefault(n, []).append((d, l))
    for job in jobs:
        tasks = job.body.get("tasks") if isinstance(job.body, dict) else None
        for t in tasks if isinstance(tasks, list) else []:
            nb = t.get("notebook_task") if isinstance(t, dict) else None
            bp = nb.get("base_parameters") if isinstance(nb, dict) else None
            if not isinstance(bp, dict) or not {"domain", "layer", "process_table"} <= set(bp):
                continue
            domain, layer, pt = (str(bp[k]).strip() for k in ("domain", "layer", "process_table"))
            if "${" in domain + layer + pt:
                continue  # resolved at deploy time; cannot be checked offline
            names = [n.strip() for n in pt.split(",") if n.strip()]
            add = lambda msg: report.add("J4", "JOB_CONTRACT_REFERENCE", job.file, msg,  # noqa: E731
                                         job=job.key, task=t.get("task_key"))
            if not names:
                if (domain, layer) not in pairs:
                    add(f"No contract has domain '{domain}' and layer_details '{layer}', so this task loads nothing.")
                continue
            for n in names:
                if (domain, layer, n) in full:
                    continue
                hint = by_name.get(n)
                where = (" A contract with this pipeline_name exists for " +
                         ", ".join(f"domain '{d}' / layer '{l}'" for d, l in sorted(hint)) + ".") if hint else ""
                add(f"process_table '{n}' has no contract with domain '{domain}', layer_details '{layer}' "
                    f"and pipeline_name '{n}'.{where}")


# ---------------------------------------------------------------- inputs
def jobs_from_yaml(bundle_dir: str, report: Report) -> Tuple[List[JobDef], List[str]]:
    import yaml
    from check_yaml import load_yaml_strict, yaml_error_line

    root_file = next((os.path.join(bundle_dir, n) for n in ("databricks.yml", "databricks.yaml")
                      if os.path.isfile(os.path.join(bundle_dir, n))), None)
    if root_file is None:
        raise FileNotFoundError(f"No databricks.yml in {bundle_dir}")
    files, jobs = [root_file], []

    def docs(path: str) -> List[Any]:
        try:
            return load_yaml_strict(path)
        except yaml.YAMLError as e:  # also reported by check_yaml (Y1/Y2); repeated so this step stands alone
            report.add("Y1", "YAML_SYNTAX", path, f"Cannot parse YAML: {getattr(e, 'problem', e)}",
                       line=yaml_error_line(e))
            return []

    root_docs = docs(root_file)
    includes = []
    for d in root_docs:
        if isinstance(d, dict) and isinstance(d.get("include"), list):
            includes += [p for p in d["include"] if isinstance(p, str)]
    for pat in includes:
        matched = sorted(glob.glob(os.path.join(bundle_dir, pat), recursive=True))
        files += [m for m in matched if os.path.isfile(m) and m not in files]
    for path in files:
        for d in (root_docs if path == root_file else docs(path)):
            res = d.get("resources") if isinstance(d, dict) else None
            jobs_map = res.get("jobs") if isinstance(res, dict) else None
            if isinstance(jobs_map, dict):
                jobs += [JobDef(path, k, v) for k, v in jobs_map.items()]
    return jobs, files


def job_file(job_key: str, jobs_dir: Optional[str], default: str) -> str:
    """JSON mode: best-effort file for a job (first YAML under jobs_dir mentioning '<key>:')."""
    if jobs_dir and os.path.isdir(jobs_dir):
        for root, _, names in os.walk(jobs_dir):
            for n in sorted(names):
                p = os.path.join(root, n)
                try:
                    if n.endswith((".yml", ".yaml")) and f"{job_key}:" in open(p, encoding="utf-8").read():
                        return p
                except (OSError, UnicodeDecodeError):
                    pass
    return default


def jobs_from_json(path: str, jobs_dir: str, default_file: str) -> List[JobDef]:
    data = json.load(sys.stdin if path == "-" else open(path, encoding="utf-8"))
    jobs = ((data.get("resources") or {}).get("jobs") or {}) if isinstance(data, dict) else {}
    return [JobDef(job_file(k, jobs_dir, default_file), k, v) for k, v in jobs.items()]


def main(argv: Optional[List[str]] = None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Databricks job checks J1-J4")
    ap.add_argument("bundle_json", nargs="?", help="Output of `bundle validate -o json`, or - for stdin")
    ap.add_argument("--bundle-dir", help="YAML mode: directory containing databricks.yml")
    ap.add_argument("--rules", default=os.path.join(here, "rules.json"))
    ap.add_argument("--jobs-dir", default="resources/jobs")
    ap.add_argument("--default-file", default="databricks.yml")
    ap.add_argument("--j2-scope", choices=["per_job", "global"])
    ap.add_argument("--contracts-path", help="Enables J4: directory with data contracts")
    ap.add_argument("--contract-exclude", action="append", default=None,
                    help="Glob of contracts to skip for J4 (default: *.odcs.yaml)")
    a = ap.parse_args(argv)
    if bool(a.bundle_json) == bool(a.bundle_dir):
        ap.print_usage()
        print("error: give exactly one of BUNDLE_JSON or --bundle-dir")
        return 2
    rules = load_rules(a.rules)
    scope = a.j2_scope or os.environ.get("J2_SCOPE") or rules.get("J2", {}).get("scope", "per_job")
    if scope not in ("per_job", "global"):
        print(f"::error::Invalid J2 scope '{scope}' (use per_job or global)")
        return 2

    mode = "YAML" if a.bundle_dir else "bundle JSON"
    report = Report(f"DATABRICKS JOB VALIDATION ({mode}, J2 scope={scope})", rules)
    if a.bundle_dir:
        try:
            jobs, files = jobs_from_yaml(a.bundle_dir, report)
        except FileNotFoundError as e:
            print(f"::error::{e}")
            return 2
    else:
        jobs = jobs_from_json(a.bundle_json, a.jobs_dir, a.default_file)
        files = [j.file for j in jobs]
    run_checks(jobs, scope, report, rules)
    if a.contracts_path and rules.get("J4", {}).get("enabled", True):
        from check_contracts import find_contracts, load_contract_records
        contracts = load_contract_records(find_contracts(a.contracts_path, a.contract_exclude))
        check_contract_refs(jobs, contracts, report)
        print(f"Contracts indexed for J4: {len(contracts)}")
    print(f"Jobs checked: {len(jobs)}")
    return report.finish(files)


if __name__ == "__main__":
    sys.exit(main())
