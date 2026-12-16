#!/usr/bin/env python3
"""YAML checks Y1 (syntax) and Y2 (duplicate mapping keys) over every YAML file under a root.

PyYAML silently keeps the last of two duplicate keys, so a strict loader is used.
Valid constructs are accepted: anchors/aliases, merge keys ('<<'), multi-document files,
Databricks references (${var.x}, ${bundle.target}) and GitHub expressions (${{ ... }}),
which are plain strings to YAML.

Usage: check_yaml.py [--root .] [--rules validation/rules.json] [--exclude GLOB ...]
Requires PyYAML. Exit 1 on any error-severity finding.
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import sys
from typing import Any, List

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import Report, load_rules  # noqa: E402

YAML_EXTS = (".yml", ".yaml")
SKIP_DIRS = {".git", ".databricks", "node_modules", "__pycache__", ".venv", "venv", ".pytest_cache"}
DEFAULT_EXCLUDES = ["validation/tests/fixtures/*"]  # intentionally invalid test inputs


class DuplicateKeyError(yaml.MarkedYAMLError):
    pass


class StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys written explicitly in one mapping.

    Keys that arrive through a '<<' merge may be overridden, as YAML allows."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> Any:
        seen = {}
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=True)
            try:
                hash(key)
            except TypeError:
                continue  # unhashable keys are rejected by SafeLoader itself
            if key in seen:
                raise DuplicateKeyError(
                    "while constructing a mapping", node.start_mark,
                    f"duplicate key '{key}' (first defined on line {seen[key] + 1})", key_node.start_mark)
            seen[key] = key_node.start_mark.line
        return super().construct_mapping(node, deep=deep)


def load_yaml_strict(path: str) -> List[Any]:
    """Return all documents in the file. Raises yaml.YAMLError (incl. DuplicateKeyError)."""
    with open(path, encoding="utf-8") as f:
        return list(yaml.load_all(f, Loader=StrictLoader))  # noqa: S506 - StrictLoader is a SafeLoader


def yaml_error_line(err: yaml.YAMLError) -> int | None:
    mark = getattr(err, "problem_mark", None)
    return mark.line + 1 if mark is not None else None


def discover_yaml(root: str, excludes: List[str]) -> List[str]:
    out = []
    for dirpath, dirnames, files in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(files):
            if not name.endswith(YAML_EXTS):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            if not any(fnmatch.fnmatch(rel, pat) for pat in excludes):
                out.append(path)
    return out


def check_file(path: str, report: Report) -> None:
    try:
        load_yaml_strict(path)
    except DuplicateKeyError as e:
        report.add("Y2", "YAML_DUPLICATE_KEY", path, f"{e.problem}. Remove or rename one of the keys.",
                   line=yaml_error_line(e))
    except yaml.YAMLError as e:
        problem = getattr(e, "problem", None) or str(e).splitlines()[0]
        report.add("Y1", "YAML_SYNTAX", path, f"Invalid YAML: {problem}", line=yaml_error_line(e))
    except (OSError, UnicodeDecodeError) as e:
        report.add("Y1", "YAML_SYNTAX", path, f"Cannot read file: {e}")


def main(argv: List[str] | None = None) -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default=".")
    ap.add_argument("--rules", default=os.path.join(here, "rules.json"))
    ap.add_argument("--exclude", action="append", default=None,
                    help="Glob relative to --root; repeatable. Default: " + ", ".join(DEFAULT_EXCLUDES))
    a = ap.parse_args(argv)
    report = Report("YAML VALIDATION", load_rules(a.rules))
    files = discover_yaml(a.root, DEFAULT_EXCLUDES if a.exclude is None else a.exclude)
    for path in files:
        check_file(path, report)
    return report.finish(files)


if __name__ == "__main__":
    sys.exit(main())
