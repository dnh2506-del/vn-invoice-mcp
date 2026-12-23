"""M10 hardening tests: Python 3.11 AST guard, comment debt, packaging, CWD-free profiles."""

from __future__ import annotations

import ast
import importlib.resources
import importlib.util
import os
import re
import runpy
import sys
import tarfile
import tokenize
import tomllib
import zipfile
from io import BytesIO
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

import vn_invoice_mcp
from vn_invoice_mcp.bank.profiles import BUILTIN_BANK_PROFILE_FILENAMES
from vn_invoice_mcp.cnb.profiles import BUILTIN_CNB_PROFILE_FILENAMES
from vn_invoice_mcp.mcp_server.field_policy import load_standard_column_labels
from vn_invoice_mcp.recon.profiles import (
    BUILTIN_PROFILE_FILENAMES,
    iter_builtin_profile_yaml_texts,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src" / "vn_invoice_mcp"
VERIFY_WHEEL_SCRIPT = REPO_ROOT / "scripts" / "verify_wheel.py"


def _load_verify_wheel() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_wheel", VERIFY_WHEEL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_wheel"] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_python_311_ast_compat_and_banned_apis() -> None:
    """Secondary Python 3.11 AST guard alongside CI 3.11 matrix (PEP 701 caught by CI 3.11)."""
    # Note (Bổ sung J): ast.parse(..., feature_version=(3, 11)) is a secondary safety net;
    # the real Python 3.11 syntax gate (incl. PEP 701 f-strings) is the CI Python 3.11 matrix.
    type_alias_cls = getattr(ast, "TypeAlias", None)
    banned_attrs = frozenset({"is_junction", "isjunction", "is_reserved"})
    violations: list[str] = []

    py_files: list[Path] = []
    for base in ("src", "tests", "scripts"):
        py_files.extend(sorted((REPO_ROOT / base).rglob("*.py")))
    assert py_files

    for path in py_files:
        src = path.read_text(encoding="utf-8")
        try:
            tree = ast.parse(src, filename=str(path), feature_version=(3, 11))
        except SyntaxError as exc:
            violations.append(f"{path}:{exc.lineno}: Python 3.11 SyntaxError: {exc.msg}")
            continue
        for node in ast.walk(tree):
            if type_alias_cls is not None and isinstance(node, type_alias_cls):
                violations.append(f"{path}:{node.lineno}: PEP 695 TypeAlias syntax forbidden")
            if isinstance(node, ast.Attribute) and node.attr in banned_attrs:
                violations.append(f"{path}:{node.lineno}: banned Python 3.12+ attr '.{node.attr}'")

    assert not violations, "Python 3.11 compatibility violations:\n" + "\n".join(violations)


@pytest.mark.unit
def test_zero_tech_debt_comments_in_src() -> None:
    """Scan ONLY tokenize.COMMENT in src/vn_invoice_mcp/ for TODO/FIXME/HACK/type:ignore/noqa."""
    debt_re = re.compile(r"\b(?:TODO|FIXME|HACK)\b", re.IGNORECASE)
    ignore_re = re.compile(r"#\s*type:\s*ignore\b")
    noqa_re = re.compile(r"#\s*noqa\b")
    violations: list[str] = []

    py_files = sorted(SRC_DIR.rglob("*.py"))
    assert py_files
    for path in py_files:
        with path.open("r", encoding="utf-8") as handle:
            for tok in tokenize.generate_tokens(handle.readline):
                if tok.type != tokenize.COMMENT:
                    continue
                if (
                    debt_re.search(tok.string)
                    or ignore_re.search(tok.string)
                    or noqa_re.search(tok.string)
                ):
                    violations.append(f"{path}:{tok.start[0]}: {tok.string}")

    assert not violations, "Forbidden technical debt comments:\n" + "\n".join(violations)


@pytest.mark.unit
def test_pyproject_version_and_packaging_metadata() -> None:
    """Verify version sync, mcp pin, Python classifiers, urls, force-include, and fail_under."""
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["version"] == vn_invoice_mcp.__version__ == "0.3.1"
    assert project["requires-python"] == ">=3.11"
    assert project["readme"] == "README.md"
    assert project["license"] == {"text": "MIT"}
    assert "mcp>=2.3.0,<3.0.0" in project["dependencies"]
    assert project["scripts"]["vninv"] == "vn_invoice_mcp.cli.app:main"

    urls = project["urls"]
    for key in ("Homepage", "Repository", "Issues", "Changelog"):
        assert key in urls and str(urls[key]).startswith("https://")

    py_classifiers = [
        c
        for c in project["classifiers"]
        if str(c).startswith("Programming Language :: Python :: 3.")
    ]
    assert py_classifiers == [
        "Programming Language :: Python :: 3.11",
        "Programming Language :: Python :: 3.12",
        "Programming Language :: Python :: 3.13",
    ]

    wheel_cfg = data["tool"]["hatch"]["build"]["targets"]["wheel"]
    force_include: dict[str, str] = wheel_cfg["force-include"]
    for fname in BUILTIN_PROFILE_FILENAMES:
        assert f"profiles/{fname}" in force_include
        assert force_include[f"profiles/{fname}"] == f"vn_invoice_mcp/profiles/{fname}"
    for bname in BUILTIN_BANK_PROFILE_FILENAMES:
        assert f"profiles/bank/{bname}" in force_include
        assert force_include[f"profiles/bank/{bname}"] == f"vn_invoice_mcp/profiles/bank/{bname}"
    for cname in BUILTIN_CNB_PROFILE_FILENAMES:
        assert f"profiles/cnb/{cname}" in force_include
        assert force_include[f"profiles/cnb/{cname}"] == f"vn_invoice_mcp/profiles/cnb/{cname}"
    assert force_include["addin/VnInvRibbon.bas"] == "vn_invoice_mcp/addin/VnInvRibbon.bas"
    assert force_include["addin/customUI14.xml"] == "vn_invoice_mcp/addin/customUI14.xml"

    assert data["tool"]["ruff"]["target-version"] == "py311"
    assert data["tool"]["coverage"]["report"]["fail_under"] == 94


@pytest.mark.unit
def test_builtin_profiles_cwd_independent_and_packaged_branch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Built-in YAML profiles load independently of CWD via packaged resources or fallback."""
    orig_cwd = Path.cwd()
    os.chdir(tmp_path)
    try:
        items = iter_builtin_profile_yaml_texts()
        names = {name for name, _ in items}
        assert names == set(BUILTIN_PROFILE_FILENAMES)
        labels = load_standard_column_labels()
        assert "ngay yeu cau" in labels
        assert "date" in labels
    finally:
        os.chdir(orig_cwd)

    # Simulate wheel install where vn_invoice_mcp/profiles/*.yaml exists in package resources.
    fake_pkg = tmp_path / "fake_pkg"
    fake_profiles = fake_pkg / "profiles"
    fake_profiles.mkdir(parents=True)
    (fake_profiles / "custom.yaml").write_text(
        "columns:\n  my_col:\n    synonyms: ['cột đóng gói']\n",
        encoding="utf-8",
    )
    (fake_profiles / "ignore.txt").write_text("not yaml", encoding="utf-8")
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: fake_pkg)
    packaged_items = iter_builtin_profile_yaml_texts()
    assert [name for name, _ in packaged_items] == ["custom.yaml"]
    packaged_labels = load_standard_column_labels()
    assert "cot dong goi" in packaged_labels

    # Explicit profiles_dir branch covering missing dir and invalid YAML.
    assert len(load_standard_column_labels(tmp_path / "missing_dir")) > 0
    bad_dir = tmp_path / "bad_yaml_dir"
    bad_dir.mkdir()
    (bad_dir / "broken.yaml").write_text("columns: [unclosed", encoding="utf-8")
    (bad_dir / "list.yaml").write_text("- not-a-mapping\n", encoding="utf-8")
    assert len(load_standard_column_labels(bad_dir)) > 0

    # Empty packaged profiles dir falls back to repo profiles cleanly.
    empty_pkg = tmp_path / "empty_pkg"
    (empty_pkg / "profiles").mkdir(parents=True)
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: empty_pkg)
    assert {name for name, _ in iter_builtin_profile_yaml_texts()} == set(BUILTIN_PROFILE_FILENAMES)


@pytest.mark.unit
def test_package_main_module_entrypoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Running `python -m vn_invoice_mcp` delegates to `cli.app.main` and exits cleanly."""
    import importlib

    cli_app_mod = importlib.import_module("vn_invoice_mcp.cli.app")
    importlib.import_module("vn_invoice_mcp.__main__")

    called: list[bool] = []

    def _fake_main() -> int:
        called.append(True)
        return 0

    monkeypatch.setattr(cli_app_mod, "main", _fake_main)
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("vn_invoice_mcp", run_name="__main__")
    assert exc_info.value.code == 0
    assert called == [True]


@pytest.mark.unit
def test_verify_wheel_archive_inspection_rules(tmp_path: Path) -> None:
    """`scripts/verify_wheel.py` validates wheel/sdist profiles and rejects forbidden entries."""
    vw = _load_verify_wheel()

    good_whl = tmp_path / "vn_invoice_mcp-0.3.1-py3-none-any.whl"
    with zipfile.ZipFile(good_whl, "w") as zf:
        zf.writestr("vn_invoice_mcp/__init__.py", "")
        zf.writestr("vn_invoice_mcp/py.typed", "")
        zf.writestr("vn_invoice_mcp/descriptions.py", "")
        for fname in BUILTIN_PROFILE_FILENAMES:
            zf.writestr(f"vn_invoice_mcp/profiles/{fname}", "name: ok\n")
        for bname in BUILTIN_BANK_PROFILE_FILENAMES:
            zf.writestr(f"vn_invoice_mcp/profiles/bank/{bname}", "bank_code: ok\n")
        for cname in BUILTIN_CNB_PROFILE_FILENAMES:
            zf.writestr(f"vn_invoice_mcp/profiles/cnb/{cname}", "role: ok\n")
        zf.writestr("vn_invoice_mcp/addin/VnInvRibbon.bas", "Option Explicit\r\n")
        zf.writestr("vn_invoice_mcp/addin/customUI14.xml", "<customUI/>")
    assert vw.inspect_wheel(good_whl) == []

    bad_whl = tmp_path / "bad.whl"
    with zipfile.ZipFile(bad_whl, "w") as zf:
        zf.writestr("vn_invoice_mcp/__init__.py", "")
        zf.writestr("scripts/helper.py", "")
        zf.writestr("vn_invoice_mcp/.coverage", "")
        zf.writestr(".env", "")
    whl_errs = vw.inspect_wheel(bad_whl)
    assert any("monthly_sheet.yaml" in e for e in whl_errs)
    assert any("profiles/bank/vcb.yaml" in e for e in whl_errs)
    assert any("profiles/cnb/payroll_sheet.yaml" in e for e in whl_errs)
    assert any("VnInvRibbon.bas" in e for e in whl_errs)
    assert any("customUI14.xml" in e for e in whl_errs)
    assert any("py.typed" in e for e in whl_errs)
    assert any("scripts/helper.py" in e for e in whl_errs)
    assert any(".coverage" in e for e in whl_errs)
    assert any(".env" in e for e in whl_errs)

    good_sdist = tmp_path / "vn_invoice_mcp-0.3.1.tar.gz"
    with tarfile.open(good_sdist, "w:gz") as tf:
        for rel in (
            "pyproject.toml",
            *(f"profiles/{f}" for f in BUILTIN_PROFILE_FILENAMES),
            *(f"profiles/bank/{b}" for b in BUILTIN_BANK_PROFILE_FILENAMES),
            *(f"profiles/cnb/{c}" for c in BUILTIN_CNB_PROFILE_FILENAMES),
            "addin/VnInvRibbon.bas",
            "addin/customUI14.xml",
        ):
            payload = b"ok\n"
            info = tarfile.TarInfo(name=f"arbitrary_root_dir/{rel}")
            info.size = len(payload)
            tf.addfile(info, BytesIO(payload))
    assert vw.inspect_sdist(good_sdist) == []

    bad_sdist = tmp_path / "bad.tar.gz"
    with tarfile.open(bad_sdist, "w:gz") as tf:
        for rel in ("dist/pkg.whl", "build/temp.o", ".coverage.1", ".env.local"):
            payload = b"bad\n"
            info = tarfile.TarInfo(name=f"other_prefix/{rel}")
            info.size = len(payload)
            tf.addfile(info, BytesIO(payload))
    sdist_errs: list[str] = vw.inspect_sdist(bad_sdist)
    assert any("airline_statement.yaml" in e for e in sdist_errs)
    assert any("profiles/bank/vcb.yaml" in e for e in sdist_errs)
    assert any("profiles/cnb/payroll_sheet.yaml" in e for e in sdist_errs)
    assert any("VnInvRibbon.bas" in e for e in sdist_errs)
    assert any("customUI14.xml" in e for e in sdist_errs)
    assert any("dist/pkg.whl" in e for e in sdist_errs)
    assert any("build/temp.o" in e for e in sdist_errs)
    assert any(".coverage.1" in e for e in sdist_errs)
    assert any(".env.local" in e for e in sdist_errs)

    # Confirm timeout bounds validation on CLI entrypoint.
    bad_args: Any = ["--dist-dir", str(tmp_path), "--timeout", "99"]
    assert vw.main(bad_args) == 2
