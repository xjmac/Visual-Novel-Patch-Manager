#!/usr/bin/env python3
"""Fail when the patch modules are under 90% line coverage.

The package floor stays 80%. This script checks four modules only.
"""
import json
import sys
from pathlib import Path

REQUIRED = (
    "vnpatchmanager/patch_execution.py",
    "vnpatchmanager/backup_manager.py",
    "vnpatchmanager/patch_repository.py",
    "vnpatchmanager/ipc_service.py",
)
FLOOR = 90.0


def coverage_percents(report: dict) -> dict:
    """Map each required file that appears in ``report`` to its line percent."""
    found = {}
    for key, payload in report.get("files", {}).items():
        normalized = str(key).replace("\\", "/")
        for name in REQUIRED:
            if normalized.endswith(name):
                summary = payload.get("summary", {})
                found[name] = float(summary.get("percent_covered", 0.0))
    return found


def main(argv: list) -> int:
    if len(argv) != 2:
        print("usage: check_coverage.py coverage.json", file=sys.stderr)
        return 2
    report = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    found = coverage_percents(report)
    failed = False
    for name in REQUIRED:
        if name not in found:
            print(f"{name}: missing from coverage report")
            failed = True
            continue
        percent = found[name]
        print(f"{name}: {percent:.1f}%")
        if percent < FLOOR:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
