"""Unit tests for scripts/check_per_file_coverage.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

_SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "check_per_file_coverage.py"


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location("check_per_file_coverage", _SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _write_cov(path: Path, files: dict[str, dict[str, object]]) -> Path:
    path.write_text(json.dumps({"files": files}), encoding="utf-8", newline="\n")
    return path


def _entry(stmts: int, cov_lines: int, branches: int, cov_branches: int) -> dict[str, object]:
    return {
        "summary": {
            "num_statements": stmts,
            "covered_lines": cov_lines,
            "num_branches": branches,
            "covered_branches": cov_branches,
        }
    }


@pytest.mark.unit
def test_prefix_and_exclude_segment_boundary(tmp_path: Path) -> None:
    mod = _load_module()
    cov = _write_cov(
        tmp_path / "cov.json",
        {
            "src/vn_invoice_mcp/shadow/__init__.py": _entry(0, 0, 0, 0),
            "src/vn_invoice_mcp/shadow/rng.py": _entry(90, 90, 10, 0),
            "src/vn_invoice_mcp/shadow/backends_optional.py": _entry(10, 0, 4, 0),
            "src/vn_invoice_mcp/shadow/my_backends_optional.py": _entry(10, 0, 0, 0),
            "src/vn_invoice_mcp/recon/engine.py": _entry(10, 0, 0, 0),
        },
    )

    # Partial suffix must NOT exclude my_backends_optional.py -> FAIL
    rc_fail = mod.main(
        [
            str(cov),
            "--prefix",
            "src/vn_invoice_mcp/shadow/",
            "--exclude",
            "backends_optional.py",
        ]
    )
    assert rc_fail == 1

    # Excluding both exact suffix and my_backends_optional.py leaves __init__ (0 stmts) + rng (90%)
    rc_pass = mod.main(
        [
            str(cov),
            "--prefix",
            "src/vn_invoice_mcp/shadow/",
            "--exclude",
            "shadow/backends_optional.py",
            "--exclude",
            "my_backends_optional.py",
        ]
    )
    assert rc_pass == 0


@pytest.mark.unit
def test_exclude_does_not_match_other_directory(tmp_path: Path) -> None:
    mod = _load_module()
    cov = _write_cov(
        tmp_path / "cov.json",
        {
            "src/vn_invoice_mcp/shadow/backends_optional.py": _entry(10, 10, 0, 0),
            "src/vn_invoice_mcp/other/backends_optional.py": _entry(10, 0, 0, 0),
        },
    )
    rc = mod.main(
        [
            str(cov),
            "--prefix",
            "src/vn_invoice_mcp/",
            "--exclude",
            "shadow/backends_optional.py",
        ]
    )
    assert rc == 1


@pytest.mark.unit
def test_windows_backslash_paths_and_zero_statements(tmp_path: Path) -> None:
    mod = _load_module()
    cov = _write_cov(
        tmp_path / "cov.json",
        {
            r"D:\repo\src\vn_invoice_mcp\shadow\__init__.py": _entry(0, 0, 0, 0),
            r"D:\repo\src\vn_invoice_mcp\shadow\rng.py": _entry(100, 90, 0, 0),
            r"D:\repo\src\vn_invoice_mcp\shadow\backends_optional.py": _entry(50, 0, 10, 0),
            r"D:\repo\src\vn_invoice_mcp\shadow\notes.txt": _entry(1, 0, 0, 0),
        },
    )
    rc = mod.main(
        [
            str(cov),
            "--prefix",
            "src\\vn_invoice_mcp\\shadow\\",
            "--exclude",
            r"shadow\backends_optional.py",
        ]
    )
    assert rc == 0


@pytest.mark.unit
def test_threshold_boundary_90_exact_vs_below(tmp_path: Path) -> None:
    mod = _load_module()
    cov_exact = _write_cov(
        tmp_path / "exact.json",
        {"src/vn_invoice_mcp/shadow/a.py": _entry(90, 81, 10, 9)},
    )
    assert mod.main([str(cov_exact), "--prefix", "src/vn_invoice_mcp/shadow/"]) == 0

    cov_below = _write_cov(
        tmp_path / "below.json",
        {"src/vn_invoice_mcp/shadow/a.py": _entry(10000, 8999, 0, 0)},
    )
    assert mod.main([str(cov_below), "--prefix", "src/vn_invoice_mcp/shadow/"]) == 1


@pytest.mark.unit
def test_zero_matched_files_after_filtering_exits_1(tmp_path: Path) -> None:
    mod = _load_module()
    cov = _write_cov(
        tmp_path / "cov.json",
        {"src/vn_invoice_mcp/shadow/backends_optional.py": _entry(10, 10, 0, 0)},
    )
    rc = mod.main(
        [
            str(cov),
            "--prefix",
            "src/vn_invoice_mcp/shadow/",
            "--exclude",
            "backends_optional.py",
        ]
    )
    assert rc == 1


@pytest.mark.unit
def test_missing_and_invalid_json_exit_1(tmp_path: Path) -> None:
    mod = _load_module()
    assert mod.main([str(tmp_path / "missing.json")]) == 1

    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8", newline="\n")
    assert mod.main([str(bad)]) == 1

    wrong_shape = tmp_path / "wrong.json"
    wrong_shape.write_text(json.dumps({"files": []}), encoding="utf-8", newline="\n")
    assert mod.main([str(wrong_shape)]) == 1
