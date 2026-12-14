#!/usr/bin/env python3
"""Run the enabled contract rules (C*) with check-jsonschema over all contract files.

Each C rule is one JSON Schema file (see rules.json). Contract files are discovered
recursively (.yml, .yaml, .json). Every file is checked against every enabled rule;
all findings are reported, then the exit code is set.

Usage: check_contracts.py --contracts-path DIR [--rules validation/rules.json]
Exit 1 if any error-severity finding exists. Requires `check-jsonschema` on PATH.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import List, Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Report, load_rules, rule_enabled  # noqa: E402

EXTS = (".yml", ".yaml", ".json")


def find_contracts(path: str) -> List[str]:
    out = []
    for root, dirs, files in os.walk(path):
        dirs.sort()
        out += [os.path.join(root, f) for f in sorted(files) if f.endswith(EXTS)]
    return sorted(out)


def run_rule(rule_id: str, rule: dict, base: str, files: List[str], report: Report, parse_failed: set) -> None:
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
        if p["filename"] not in parse_failed:  # report an unparsable file once, not once per rule
            parse_failed.add(p["filename"])
            report.add("Y1", "YAML_SYNTAX", p["filename"], f"Cannot parse contract: {p['message']}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--contracts-path", required=True)
    ap.add_argument("--rules", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.json"))
    a = ap.parse_args(argv)
    rules = load_rules(a.rules)
    base = os.path.dirname(os.path.abspath(a.rules))
    report = Report("DATA CONTRACT VALIDATION", rules)
    files = find_contracts(a.contracts_path) if os.path.isdir(a.contracts_path) else []
    if not files:
        print(f"No contract files found under '{a.contracts_path}'; nothing to check.")
        return report.finish([])
    parse_failed: set = set()
    for rule_id, rule in rules.items():
        if rule_id.startswith("C") and rule_enabled(rules, rule_id):
            run_rule(rule_id, rule, base, files, report, parse_failed)
    return report.finish(files)


if __name__ == "__main__":
    sys.exit(main())
