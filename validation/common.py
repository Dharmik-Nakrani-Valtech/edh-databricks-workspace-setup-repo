"""Shared helpers: rule config, findings and reporting (stdlib only).

Every check builds a Report, adds Findings and calls finish(). finish() prints a
developer-friendly block per failing file, GitHub annotations, a summary computed
from the actual findings, appends the summary to $GITHUB_STEP_SUMMARY when set,
and returns the process exit code (1 if any error-severity finding, else 0).
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

LINE = "=" * 40
SEP = "-" * 40


def load_rules(path: str) -> Dict[str, dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)["rules"]


def rule_enabled(rules: Dict[str, dict], rule_id: str) -> bool:
    return bool(rules.get(rule_id, {}).get("enabled", True))


def norm(path: str) -> str:
    """Normalise a path for display and GitHub annotations (no './', forward slashes)."""
    return os.path.normpath(path).replace(os.sep, "/")


def _esc(s: object) -> str:
    return str(s).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotate(severity: str, file: str, message: str, title: str = "") -> None:
    level = "error" if severity == "error" else "warning"
    props = f"file={_esc(file)}" + (f",title={_esc(title)}" if title else "")
    print(f"::{level} {props}::{_esc(message)}")


@dataclass
class Finding:
    rule_id: str          # config ID, e.g. J1
    rule_name: str        # readable name, e.g. TASK_SELF_DEPENDENCY
    severity: str         # error | warning
    file: str
    message: str
    job: Optional[str] = None
    task: Optional[str] = None
    line: Optional[int] = None

    @property
    def label(self) -> str:
        return f"{self.rule_id} {self.rule_name}"


class Report:
    def __init__(self, title: str, rules: Dict[str, dict]):
        self.title = title
        self.rules = rules
        self.findings: List[Finding] = []

    def add(self, rule_id: str, rule_name: str, file: str, message: str,
            severity: Optional[str] = None, **ctx) -> None:
        """Record a finding unless the rule is disabled. Severity comes from the rules config
        unless a sub-check passes its own (e.g. J3 no_task_type_severity)."""
        if not rule_enabled(self.rules, rule_id):
            return
        sev = severity or self.rules.get(rule_id, {}).get("severity", "error")
        self.findings.append(Finding(rule_id, rule_name, sev, norm(file), message, **ctx))

    @property
    def errors(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    def finish(self, files_checked: Iterable[str]) -> int:
        files = sorted({norm(f) for f in files_checked})
        failed = sorted({f.file for f in self.errors})
        warned = sorted({f.file for f in self.findings} - set(failed))
        print(LINE)
        print(self.title)
        print(LINE)
        for f in sorted(self.findings, key=lambda x: (x.file, x.rule_id, x.message)):
            print(f"\n[{'FAIL' if f.severity == 'error' else 'WARN'}] {f.file}" + (f":{f.line}" if f.line else ""))
            print(f"\nRule: {f.label}")
            if f.job:
                print(f"Job: {f.job}")
            if f.task:
                print(f"Task: {f.task}")
            print(f"\n{'Error' if f.severity == 'error' else 'Warning'}:\n{f.message}\n")
            print(SEP)
            annotate(f.severity, f.file, f"[{f.label}] {f.message}", title=f.label)
        result = "FAILED" if self.errors else "PASSED"
        summary = (f"Files checked: {len(files)}\nPassed: {len(files) - len(failed)}\nFailed: {len(failed)}\n"
                   f"Errors found: {len(self.errors)}\nWarnings: {len(self.findings) - len(self.errors)}")
        print(f"\nValidation Summary:\n\n{summary}\n\nRESULT: {result}\n\n{LINE}")
        if warned:
            print("Files with warnings only: " + ", ".join(warned))
        self._step_summary(len(files), len(failed), result)
        sys.stdout.flush()
        return 1 if self.errors else 0

    def _step_summary(self, n_files: int, n_failed: int, result: str) -> None:
        path = os.environ.get("GITHUB_STEP_SUMMARY")
        if not path:
            return
        rows = "".join(f"| {f.severity} | `{f.file}` | {f.label} | {f.job or ''} | {f.task or ''} | "
                       f"{f.message.replace('|', '/')} |\n" for f in self.findings)
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"### {self.title}: {result}\n\nFiles checked: {n_files}, failed: {n_failed}, "
                      f"errors: {len(self.errors)}\n\n")
            if rows:
                out.write("| Severity | File | Rule | Job | Task | Message |\n|---|---|---|---|---|---|\n" + rows)
            out.write("\n")
