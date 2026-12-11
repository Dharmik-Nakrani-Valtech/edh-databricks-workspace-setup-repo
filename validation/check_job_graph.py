#!/usr/bin/env python3
"""Job graph checks (J1, J2) on the output of `databricks bundle validate -t <target> -o json`.

Usage: check_job_graph.py BUNDLE.json|- [--rules validation/rules.json]
                          [--jobs-dir resources/jobs] [--j2-scope per_job|global]
J2 scope precedence: --j2-scope > env J2_SCOPE > rules.json > per_job.
Stdlib only. Exit 1 if any error-severity finding exists.
"""
import argparse
import json
import os
import sys
from graphlib import CycleError, TopologicalSorter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import annotate, load_rules  # noqa: E402


def job_file(job_key, jobs_dir, default):
    """Best effort: the file under jobs_dir that mentions the job key, else `default`."""
    if jobs_dir and os.path.isdir(jobs_dir):
        for root, _, files in os.walk(jobs_dir):
            for f in sorted(files):
                p = os.path.join(root, f)
                try:
                    if f.endswith((".yml", ".yaml")) and f"{job_key}:" in open(p, encoding="utf-8").read():
                        return p
                except OSError:
                    pass
    return default


def check_j1(job_key, tasks):
    msgs = []
    keys = {t.get("task_key") for t in tasks}
    graph = {}
    for t in tasks:
        k = t.get("task_key")
        deps = [d.get("task_key") for d in t.get("depends_on", [])]
        ok = []
        for d in deps:
            if d == k:
                msgs.append(f"[J1] job '{job_key}': task '{k}' depends on itself")
            elif d not in keys:
                msgs.append(f"[J1] job '{job_key}': task '{k}' depends on unknown task_key '{d}'")
            else:
                ok.append(d)
        graph.setdefault(k, set()).update(ok)
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as e:
        msgs.append(f"[J1] job '{job_key}': dependency cycle: {' -> '.join(map(str, e.args[1]))}")
    return msgs


def check_j2(jobs, scope):
    """Yield (job_key, message). per_job: duplicates inside a job; global: across all jobs."""
    out = []
    if scope == "global":
        seen = {}
        for jk, job in jobs.items():
            for t in job.get("tasks", []):
                seen.setdefault(t.get("task_key"), []).append(jk)
        for k, owners in seen.items():
            if len(owners) > 1:
                out.append((owners[0], f"[J2] task_key '{k}' is duplicated across jobs/tasks: {', '.join(owners)}"))
    else:
        for jk, job in jobs.items():
            seen = set()
            for t in job.get("tasks", []):
                k = t.get("task_key")
                if k in seen:
                    out.append((jk, f"[J2] job '{jk}': duplicate task_key '{k}'"))
                seen.add(k)
    return out


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle_json")
    ap.add_argument("--rules", default=os.path.join(here, "rules.json"))
    ap.add_argument("--jobs-dir", default="resources/jobs")
    ap.add_argument("--default-file", default="databricks.yml")
    ap.add_argument("--j2-scope", choices=["per_job", "global"])
    a = ap.parse_args(argv)
    rules = load_rules(a.rules)
    data = json.load(sys.stdin if a.bundle_json == "-" else open(a.bundle_json, encoding="utf-8"))
    jobs = (data.get("resources") or {}).get("jobs") or {}
    scope = a.j2_scope or os.environ.get("J2_SCOPE") or rules.get("J2", {}).get("scope", "per_job")
    if scope not in ("per_job", "global"):
        print(f"::error::Invalid J2 scope '{scope}' (use per_job or global)")
        return 2
    errors = 0

    def emit(rule_id, jk, msg):
        nonlocal errors
        sev = rules[rule_id]["severity"]
        annotate(sev, job_file(jk, a.jobs_dir, a.default_file), msg)
        errors += sev == "error"

    if rules.get("J1", {}).get("enabled", True):
        for jk, job in jobs.items():
            for m in check_j1(jk, job.get("tasks") or []):
                emit("J1", jk, m)
    if rules.get("J2", {}).get("enabled", True):
        for jk, m in check_j2({k: {"tasks": v.get("tasks") or []} for k, v in jobs.items()}, scope):
            emit("J2", jk, m)
    print(f"Job graph check: {len(jobs)} job(s), J2 scope={scope}, {errors} error(s).")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
