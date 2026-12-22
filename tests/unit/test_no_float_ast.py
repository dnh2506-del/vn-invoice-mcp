"""AST security/invariant test verifying ZERO `float` across money/shadow modules."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "vn_invoice_mcp"
MONEY_SENSITIVE_DIRS = (
    SRC_ROOT / "core",
    SRC_ROOT / "models",
    SRC_ROOT / "einvoice",
    SRC_ROOT / "audit",
    SRC_ROOT / "recon",
    SRC_ROOT / "shadow",
    SRC_ROOT / "cli",
    SRC_ROOT / "mcp_server",
    SRC_ROOT / "ui",
    SRC_ROOT / "bank",
    SRC_ROOT / "cnb",
    SRC_ROOT / "exporters",
)


@pytest.mark.security
def test_no_float_in_money_sensitive_modules_ast() -> None:
    """Ensure all money-sensitive packages (incl. bank/, cnb/, exporters/, ui/) avoid float."""
    py_files = [
        path for directory in MONEY_SENSITIVE_DIRS for path in sorted(directory.rglob("*.py"))
    ]
    assert py_files, (
        "Expected Python modules in core/, models/, einvoice/, audit/, recon/, shadow/, "
        "cli/, mcp_server/, ui/, bank/, cnb/, and exporters/"
    )

    violations: list[str] = []
    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                violations.append(f"{path.name}:{node.lineno}: float literal {node.value!r}")
            elif isinstance(node, ast.Name) and node.id == "float":
                violations.append(f"{path.name}:{node.lineno}: reference to float")
            elif isinstance(node, ast.Attribute) and node.attr == "float":
                violations.append(f"{path.name}:{node.lineno}: attribute float")

    assert not violations, "Forbidden float usage detected:\n" + "\n".join(violations)
