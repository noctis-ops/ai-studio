"""T-TID-01: Mandatory test-ID guard script & CI wiring (Phase 6 H6.0)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "check_test_ids.py"
IDS_JSON = REPO_ROOT / "tests" / "mandatory_test_ids.json"
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"


def _load_module():
    spec = importlib.util.spec_from_file_location("check_test_ids", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tid_01_check_test_ids_script_and_ci_wiring(tmp_path):
    """T-TID-01: check_test_ids.py enforces test name/docstring IDs and is wired into CI."""
    mod = _load_module()

    ids_file = tmp_path / "ids.json"
    ids_file.write_text(json.dumps({"phase5": ["T-FOO-01", "T-BAR-02"]}), encoding="utf-8")
    tests_dir = tmp_path / "tests"
    tests_dir.mkdir()

    # An ID appearing only in a comment does not satisfy the guard.
    (tests_dir / "test_sample.py").write_text(
        "# T-FOO-01\ndef test_one():\n    assert True\n",
        encoding="utf-8",
    )
    missing, _ = mod.check(ids_file, tests_dir)
    assert missing == ["T-FOO-01", "T-BAR-02"]
    assert mod.main(["--ids", str(ids_file), "--tests", str(tests_dir)]) == 1

    # Putting one in a docstring and one in a function name satisfies the guard.
    (tests_dir / "test_sample.py").write_text(
        'def test_one():\n    """T-FOO-01: documented."""\n    assert True\n\n'
        "def test_T_BAR_02():\n    pass\n",
        encoding="utf-8",
    )
    # Hyphenated literal must appear in fn name or docstring (`T-BAR-02` vs `T_BAR_02`).
    missing2, _ = mod.check(ids_file, tests_dir)
    assert missing2 == ["T-BAR-02"]

    (tests_dir / "test_sample.py").write_text(
        'def test_one():\n    """T-FOO-01: documented."""\n    assert True\n\n'
        'def test_two():\n    """T-BAR-02: documented."""\n    assert True\n',
        encoding="utf-8",
    )
    assert mod.main(["--ids", str(ids_file), "--tests", str(tests_dir)]) == 0

    # Real repo check: Phase 5 mandatory IDs must all pass.
    assert mod.main(["--ids", str(IDS_JSON), "--tests", str(REPO_ROOT / "tests"), "--phase", "phase5"]) == 0

    # CI workflow wires scripts/check_test_ids.py.
    workflow = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    runs = [
        str(step.get("run", ""))
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
    ]
    assert any("check_test_ids.py" in r for r in runs)
