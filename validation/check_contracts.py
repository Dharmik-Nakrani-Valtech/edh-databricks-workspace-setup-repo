#!/usr/bin/env python3
"""Run the enabled contract rules (C*) with check-jsonschema over contract files.

Usage: check_contracts.py --contracts-path DIR [--rules validation/rules.json]
Exit 1 if any error-severity finding exists. Requires `check-jsonschema` on PATH.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import annotate, load_rules  # noqa: E402

EXTS = (".yml", ".yaml", ".json")


def find_contracts(path):
    out = []
    for root, _, files in os.walk(path):
        out += [os.path.join(root, f) for f in sorted(files) if f.endswith(EXTS)]
    return sorted(out)


def run_rule(rule_id, rule, base, files):
    """Return list of (file, message) findings for one rule."""
    schema = os.path.join(base, rule["schema"])
    proc = subprocess.run(
        ["check-jsonschema", "--schemafile", schema, "--output-format", "json", *files],
        capture_output=True, text=True)
    if proc.returncode == 0:
        return []
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        return [(files[0], f"[{rule_id}] check-jsonschema failed: {proc.stderr.strip() or proc.stdout.strip()}")]
    found = [(e["filename"], f"[{rule_id}] {rule['description']}: {e['message']} (at {e.get('path', '$')})")
             for e in report.get("errors", [])]
    found += [(p["filename"], f"[{rule_id}] cannot parse contract: {p['message']}")
              for p in report.get("parse_errors", [])]
    return found


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--contracts-path", required=True)
    ap.add_argument("--rules", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules.json"))
    a = ap.parse_args(argv)
    rules = load_rules(a.rules)
    base = os.path.dirname(os.path.abspath(a.rules))
    files = find_contracts(a.contracts_path)
    if not files:
        print(f"No contract files found under {a.contracts_path}; nothing to check.")
        return 0
    errors = 0
    for rule_id, rule in rules.items():
        if not rule_id.startswith("C") or not rule.get("enabled", True):
            continue
        for file, msg in run_rule(rule_id, rule, base, files):
            annotate(rule["severity"], file, msg)
            errors += rule["severity"] == "error"
    print(f"Contract check: {len(files)} file(s), {errors} error(s).")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
