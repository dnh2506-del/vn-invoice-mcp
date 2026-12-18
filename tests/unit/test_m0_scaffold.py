"""M0 scaffold verification tests: packaging, CLI, socket block, zero stubs, and privacy guard."""

from __future__ import annotations

import ast
import importlib.util
import re
import socket
import sys
from pathlib import Path
from types import ModuleType

import pytest
import pytest_socket
from typer.testing import CliRunner

import vn_invoice_mcp
from vn_invoice_mcp.cli.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src" / "vn_invoice_mcp"
SENSITIVE_HOOK_PATH = REPO_ROOT / "scripts" / "check_sensitive_data.py"


def _load_sensitive_hook() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_sensitive_data", SENSITIVE_HOOK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_sensitive_data"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_version_exported() -> None:
    """Package exports a valid SemVer __version__ string."""
    assert isinstance(vn_invoice_mcp.__version__, str)
    assert re.fullmatch(r"\d+\.\d+\.\d+", vn_invoice_mcp.__version__)


@pytest.mark.unit
def test_cli_version_flag() -> None:
    """`vninv --version` prints package name and version and exits cleanly."""
    runner = CliRunner()
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert f"vn-invoice-mcp {vn_invoice_mcp.__version__}" in result.stdout


@pytest.mark.security
def test_network_blocked_by_pytest_socket() -> None:
    """Network socket creation is blocked during test execution."""
    with pytest.raises(pytest_socket.SocketBlockedError):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.connect(("1.1.1.1", 80))


@pytest.mark.unit
def test_no_stubs_or_todos_in_src() -> None:
    """Source tree contains no TODO/FIXME comments, NotImplementedError, or bare pass stubs."""
    py_files = sorted(SRC_DIR.rglob("*.py"))
    assert py_files, "Expected Python modules under src/vn_invoice_mcp"

    for file_path in py_files:
        text = file_path.read_text(encoding="utf-8")
        assert "TODO" not in text, f"Found TODO in {file_path}"
        assert "FIXME" not in text, f"Found FIXME in {file_path}"

        tree = ast.parse(text, filename=str(file_path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Call)
                and isinstance(node.exc.func, ast.Name)
                and node.exc.func.id == "NotImplementedError"
            ):
                raise AssertionError(f"Found NotImplementedError in {file_path}")
            if (
                isinstance(node, ast.Raise)
                and isinstance(node.exc, ast.Name)
                and node.exc.id == "NotImplementedError"
            ):
                raise AssertionError(f"Found NotImplementedError in {file_path}")
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                body = [
                    stmt
                    for stmt in node.body
                    if not (
                        isinstance(stmt, ast.Expr)
                        and isinstance(stmt.value, ast.Constant)
                        and isinstance(stmt.value.value, str)
                    )
                ]
                if len(body) == 1 and isinstance(body[0], ast.Pass):
                    raise AssertionError(f"Found stub pass body in {file_path}:{node.name}")


@pytest.mark.security
def test_sensitive_data_hook_blocks_raw_and_real_mst(tmp_path: Path) -> None:
    """Pre-commit guard blocks raw files outside allow-list and real enterprise MSTs."""
    hook = _load_sensitive_hook()

    assert hook.main(["real_data/invoices.xlsx"]) == 1
    assert hook.main(["invoices/raw.xml"]) == 1
    assert hook.main([".env"]) == 1
    assert hook.main(["profile.json"]) == 1

    # Valid real enterprise MST checksum: 0301234567 -> compute exact valid check digit
    # 0*31 + 3*29 + 0*23 + 1*19 + 2*17 + 3*13 + 4*7 + 5*5 + 6*3 = 0+87+0+19+34+39+28+25+18 = 250
    # 250 % 11 = 8 => d10 = 10 - 8 = 2 => 0301234562 is a valid real MST
    assert hook.is_valid_real_enterprise_mst("0301234562") is True
    assert hook.is_valid_real_enterprise_mst("9901234569") is False

    bad_fixture = tmp_path / "tests" / "fixtures" / "synthetic" / "leak.xml"
    bad_fixture.parent.mkdir(parents=True)
    bad_fixture.write_text("<MST>0301234562</MST>", encoding="utf-8")

    # Pass relative-style path check via check_file on synthetic path with real MST
    # Since check_file checks normalized path prefix, test with real relative prefix via cwd
    orig_cwd = Path.cwd()
    try:
        import os

        os.chdir(tmp_path)
        assert hook.main(["tests/fixtures/synthetic/leak.xml"]) == 1

        # Synthetic 99-prefixed MST is allowed in synthetic fixtures
        good_fixture = tmp_path / "tests" / "fixtures" / "synthetic" / "ok.xml"
        good_fixture.write_text("<MST>9901234569</MST>", encoding="utf-8")
        assert hook.main(["tests/fixtures/synthetic/ok.xml"]) == 0
    finally:
        os.chdir(orig_cwd)
