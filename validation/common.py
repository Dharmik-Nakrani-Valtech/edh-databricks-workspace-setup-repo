"""Shared helpers: rule config loading and GitHub annotation output (stdlib only)."""
import json
import sys


def load_rules(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["rules"]


def _esc(s):
    return str(s).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def annotate(severity, file, message):
    level = "error" if severity == "error" else "warning"
    print(f"::{level} file={_esc(file)}::{_esc(message)}")
    sys.stdout.flush()
