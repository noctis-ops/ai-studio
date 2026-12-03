"""Mandatory test-ID guard (Phase 6 H6.0 / T-TID-01). Stdlib only.

Scans ``tests/**/test_*.py`` using Python's ``ast`` module and checks that
every mandatory ID listed in ``tests/mandatory_test_ids.json`` appears in at
least one ``test_*`` function name or docstring (literal ``T-XXX-NN`` form).

Usage:
    python scripts/check_test_ids.py
    python scripts/check_test_ids.py --ids tests/mandatory_test_ids.json --tests tests --phase phase5
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

_TEST_ID_RE = re.compile(r"T-[A-Z0-9]+(?:-[A-Z0-9]+)*-\d+")


def load_mandatory_ids(path: Path, *, phase: str | None = None) -> list[str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"cannot read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path}: invalid JSON: {exc}") from exc

    if isinstance(raw, list):
        return [str(item) for item in raw]
    if not isinstance(raw, dict):
        raise SystemExit(f"{path}: expected JSON object or array")

    if phase is not None:
        if phase not in raw:
            raise SystemExit(f"{path}: unknown phase key {phase!r}")
        return [str(item) for item in raw[phase]]

    seen: set[str] = set()
    ordered: list[str] = []
    for key in sorted(raw):
        items = raw[key]
        if not isinstance(items, list):
            raise SystemExit(f"{path}: key {key!r} must map to a list")
        for item in items:
            tid = str(item)
            if tid not in seen:
                seen.add(tid)
                ordered.append(tid)
    return ordered


def collect_test_ids(tests_root: Path) -> dict[str, list[str]]:
    """Return ``{test_id: [file::func, ...]}`` from test names & docstrings."""
    found: dict[str, list[str]] = {}
    for path in sorted(tests_root.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "test_"
            ):
                doc = ast.get_docstring(node) or ""
                haystack = f"{node.name}\n{doc}"
                for tid in set(_TEST_ID_RE.findall(haystack)):
                    found.setdefault(tid, []).append(f"{path.as_posix()}::{node.name}")
    return found


def check(
    ids_path: Path,
    tests_root: Path,
    *,
    phase: str | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    required = load_mandatory_ids(ids_path, phase=phase)
    found = collect_test_ids(tests_root)
    missing = [tid for tid in required if tid not in found]
    return missing, found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify mandatory test IDs.")
    parser.add_argument(
        "--ids",
        type=Path,
        default=Path("tests/mandatory_test_ids.json"),
        help="Path to mandatory_test_ids.json",
    )
    parser.add_argument(
        "--tests",
        type=Path,
        default=Path("tests"),
        help="Root directory of tests",
    )
    parser.add_argument(
        "--phase",
        default=None,
        help="Optional phase key to check (e.g. phase5, phase6). Default: all keys.",
    )
    args = parser.parse_args(argv)
    missing, _found = check(args.ids, args.tests, phase=args.phase)
    if missing:
        print(f"test IDs: FAIL ({len(missing)} missing)")
        for tid in missing:
            print(f"  - {tid}")
        return 1
    required = load_mandatory_ids(args.ids, phase=args.phase)
    print(f"test IDs: PASS ({len(required)} checked)")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry point
    raise SystemExit(main(sys.argv[1:]))
