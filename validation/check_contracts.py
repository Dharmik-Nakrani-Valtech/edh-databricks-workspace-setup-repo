#!/usr/bin/env python3
"""Data contract rules C1-C7 over all contract files.

* Per-file rules (C1-C5, C7) are JSON Schemas (see rules.json), run with check-jsonschema.
* C6 DUPLICATE_PIPELINE is cross-file: (domain, pipeline_name) must be unique.

Contracts are discovered recursively (.yml, .yaml, .json) under --contracts-path.
Files matching --exclude globs are skipped; the default skips '*.odcs.yaml', the separate
ODCS / API config format, which these rules do not describe.
Every file is checked against every enabled rule; all findings are reported, then the exit code is set.

Usage: check_contracts.py --contracts-path src/data_contracts [--exclude GLOB ...] [--rules rules.json]
Exit 1 if any error-severity finding exists. Requires check-jsonschema (and PyYAML for C6).
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Report, load_rules, norm, rule_enabled  # noqa: E402

EXTS = (".yml", ".yaml", ".json")
DEFAULT_EXCLUDES = ["*.odcs.yaml"]


def find_contracts(path: str, excludes: Optional[List[str]] = None) -> List[str]:
    excludes = DEFAULT_EXCLUDES if excludes is None else excludes
    out = []
    for root, dirs, files in os.walk(path):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(root, f)
            rel = os.path.relpath(p, path).replace(os.sep, "/")
            if f.endswith(EXTS) and not any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(f, g) for g in excludes if g):
                out.append(p)
    return sorted(out)


def load_contract_index(files: List[str]) -> Tuple[Dict[Tuple[str, str], List[str]], List[Tuple[str, str]]]:
    """Map (domain, pipeline_name) -> files, and also return (file, error) for unparsable files.
    Also used by J4 in check_job_graph.py."""
    import yaml
    from check_yaml import load_yaml_strict

    index: Dict[Tuple[str, str], List[str]] = {}
    bad: List[Tuple[str, str]] = []
    for f in files:
        try:
            docs = load_yaml_strict(f) if not f.endswith(".json") else [json.load(open(f, encoding="utf-8"))]
        except (yaml.YAMLError, ValueError, OSError) as e:
            bad.append((f, str(getattr(e, "problem", None) or e).splitlines()[0]))
            continue
        for d in docs:
            if isinstance(d, dict) and isinstance(d.get("domain"), str) and isinstance(d.get("pipeline_name"), str):
                index.setdefault((d["domain"].strip(), d["pipeline_name"].strip()), []).append(f)
    return index, bad


def load_contract_records(files: List[str]) -> List[dict]:
    """Return contract mappings with their file under '__file__' (for J4)."""
    import yaml
    from check_yaml import load_yaml_strict

    out = []
    for f in files:
        try:
            docs = load_yaml_strict(f) if not f.endswith(".json") else [json.load(open(f, encoding="utf-8"))]
        except (yaml.YAMLError, ValueError, OSError):
            continue
        out += [dict(d, __file__=f) for d in docs if isinstance(d, dict)]
    return out


def run_schema_rule(rule_id: str, rule: dict, base: str, files: List[str], report: Report, parse_failed: set) -> None:
    schema = os.path.join(base, rule["schema"])
    name = rule.get("name", rule_id)
    proc = subprocess.run(
        ["check-jsonschema", "--schemafile", schema, "--output-format", "json", *files],
        capture_output=True, text=True)
    if proc.returncode == 0:
        return
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        detail = proc.stderr.strip() or proc.stdout.strip()
        report.add(rule_id, name, schema, f"check-jsonschema could not run: {detail}")
        return
    for e in result.get("errors", []):
        report.add(rule_id, name, e["filename"],
                   f"{rule['description']}.\nDetail: {e['message']} (at {e.get('path', '$')})")
    for p in result.get("parse_errors", []):
        if norm(p["filename"]) not in parse_failed:  # report an unparsable file once, not once per rule
            parse_failed.add(norm(p["filename"]))
            report.add("Y1", "YAML_SYNTAX", p["filename"], f"Cannot parse contract: {p['message']}")


def check_duplicates(files: List[str], rules: Dict[str, dict], report: Report, parse_failed: set) -> None:
    index, bad = load_contract_index(files)
    for f, err in bad:
        if norm(f) not in parse_failed:
            parse_failed.add(norm(f))
            report.add("Y1", "YAML_SYNTAX", f, f"Cannot parse contract: {err}")
    name = rules["C6"].get("name", "DUPLICATE_PIPELINE")
    for (domain, pipeline), fs in sorted(index.items()):
        if len(fs) > 1:
            for f in fs:
                others = ", ".join(norm(o) for o in fs if o != f)
                report.add("C6", name, f, f"pipeline_name '{pipeline}' in domain '{domain}' is also defined in: "
                                          f"{others}. The metadata table keys on (domain, pipeline_name), so one "
                                          f"contract would overwrite the other.")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--contracts-path", required=True)
    ap.add_argument("--exclude", action="append", default=None,
                    help="Glob (file name or path relative to --contracts-path); repeatable. "
                         "Default: " + ", ".join(DEFAULT_EXCLUDES))
    ap.add_argument("--rules", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.json"))
    a = ap.parse_args(argv)
    rules = load_rules(a.rules)
    base = os.path.dirname(os.path.abspath(a.rules))
    report = Report("DATA CONTRACT VALIDATION", rules)
    files = find_contracts(a.contracts_path, a.exclude) if os.path.isdir(a.contracts_path) else []
    if not files:
        print(f"No contract files found under '{a.contracts_path}'; nothing to check.")
        return report.finish([])
    parse_failed: set = set()
    for rule_id, rule in rules.items():
        if rule_id.startswith("C") and "schema" in rule and rule_enabled(rules, rule_id):
            run_schema_rule(rule_id, rule, base, files, report, parse_failed)
    if rule_enabled(rules, "C6") and "C6" in rules:
        check_duplicates(files, rules, report, parse_failed)
    return report.finish(files)


if __name__ == "__main__":
    sys.exit(main())
