"""Unit tests for Excel Add-in assets (ASCII/CRLF), OOXML Ribbon patching, MotW & installer."""

from __future__ import annotations

import hashlib
import importlib.resources
import importlib.util
import os
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from lxml import etree
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.init_cmd import check_staged_paths
from vn_invoice_mcp.ui.excel_addin import (
    ADDIN_BAS_FILENAME,
    ADDIN_CUSTOM_UI_FILENAME,
    ADDIN_INSTALL_FILENAME,
    _resolve_addin_dest_dir,
    compute_file_sha256,
    export_addin_sources,
    get_addin_resource_bytes,
    get_addin_resource_text,
    inject_ribbon_custom_ui,
    install_excel_addin,
    remove_motw_ads,
)
from vn_invoice_mcp.ui.job_protocol import JobProtocolError

REPO_ROOT = Path(__file__).resolve().parents[2]
VBA_BYTES = b"VBA_PROJECT_BINARY_SAMPLE_HEADER_0123456789"


def _build_mock_xlam(
    path: Path,
    *,
    include_vba: bool = True,
    include_rels: bool = True,
    include_ct: bool = True,
    xml_default_ct: bool = False,
) -> Path:
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    default_xml_entry = (
        '<Default Extension="xml" ContentType="application/xml"/>' if xml_default_ct else ""
    )
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f"{default_xml_entry}"
        "</Types>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        if include_rels:
            zf.writestr("_rels/.rels", rels_xml)
        if include_ct:
            zf.writestr("[Content_Types].xml", ct_xml)
        if include_vba:
            zf.writestr("xl/vbaProject.bin", VBA_BYTES)
        zf.writestr("xl/workbook.xml", "<workbook/>")
    return path


def _load_module(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.unit
def test_bas_is_pure_ascii_and_strict_crlf_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`VnInvRibbon.bas` stays 100% ASCII (<128) with strict CRLF both in repo and after export."""
    repo_bas = REPO_ROOT / "addin" / ADDIN_BAS_FILENAME
    raw_repo = repo_bas.read_bytes()
    assert raw_repo
    assert all(b < 128 for b in raw_repo), "VnInvRibbon.bas must contain pure ASCII bytes only"
    assert b"\r\n" in raw_repo
    assert raw_repo.count(b"\n") == raw_repo.count(b"\r\n"), "Bare LF detected in VnInvRibbon.bas"
    assert "Option Explicit" in raw_repo.decode("ascii")
    assert "ChrW(" in raw_repo.decode("ascii")
    assert "UnescapeJsonString" in raw_repo.decode("ascii")
    assert "MessageBoxW" in raw_repo.decode("ascii")

    # Export preserves raw CRLF bytes verbatim.
    out_dir = tmp_path / "exported"
    exported = export_addin_sources(out_dir)
    assert len(exported) == 2
    exported_bas = (out_dir / ADDIN_BAS_FILENAME).read_bytes()
    assert exported_bas == raw_repo
    assert all(b < 128 for b in exported_bas)
    assert exported_bas.count(b"\n") == exported_bas.count(b"\r\n")

    # customUI14.xml resource text loads cleanly.
    ui_text = get_addin_resource_text(ADDIN_CUSTOM_UI_FILENAME)
    assert "http://schemas.microsoft.com/office/2009/07/customui" in ui_text
    assert "VnInv_OnRecon" in ui_text

    # Packaged resource branch (simulating wheel install).
    fake_pkg = tmp_path / "fake_pkg"
    fake_addin = fake_pkg / "addin"
    fake_addin.mkdir(parents=True)
    (fake_addin / ADDIN_BAS_FILENAME).write_bytes(b"Option Explicit\r\n")
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: fake_pkg)
    assert get_addin_resource_bytes(ADDIN_BAS_FILENAME) == b"Option Explicit\r\n"

    # Disallowed filename rejected.
    with pytest.raises(JobProtocolError) as exc_bad:
        get_addin_resource_bytes("evil.txt")
    assert exc_bad.value.exit_code == EXIT_USAGE

    # Missing resource raises EXIT_INPUT_ERROR.
    missing_pkg = tmp_path / "empty_pkg"
    missing_pkg.mkdir()
    monkeypatch.setattr(importlib.resources, "files", lambda _pkg: missing_pkg)
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda self: self.name != ADDIN_CUSTOM_UI_FILENAME,
    )
    with pytest.raises(JobProtocolError) as exc_missing:
        get_addin_resource_bytes(ADDIN_CUSTOM_UI_FILENAME)
    assert exc_missing.value.exit_code == EXIT_INPUT_ERROR


@pytest.mark.unit
def test_inject_ribbon_custom_ui_idempotent_and_preserves_vba(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ribbon injection preserves `vbaProject.bin`, uses OOXML namespaces, and is idempotent."""
    src_xlam = _build_mock_xlam(tmp_path / "src.xlam", xml_default_ct=False)
    out1 = tmp_path / "patched1.xlam"
    out2 = tmp_path / "patched2.xlam"

    inject_ribbon_custom_ui(src_xlam, out1)
    inject_ribbon_custom_ui(out1, out2)

    for patched in (out1, out2):
        with zipfile.ZipFile(patched, "r") as zf:
            names = zf.namelist()
            assert names.count("customUI/customUI14.xml") == 1
            assert zf.read("xl/vbaProject.bin") == VBA_BYTES

            rels_root = etree.fromstring(zf.read("_rels/.rels"))
            rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
            ui_rels = [
                el
                for el in rels_root.findall(f"{{{rel_ns}}}Relationship")
                if el.get("Target") == "customUI/customUI14.xml"
            ]
            assert len(ui_rels) == 1

            ct_root = etree.fromstring(zf.read("[Content_Types].xml"))
            ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
            overrides = [
                el
                for el in ct_root.findall(f"{{{ct_ns}}}Override")
                if el.get("PartName") == "/customUI/customUI14.xml"
            ]
            assert len(overrides) == 1

    # When Default Extension="xml" already exists, no Override is added.
    src_default = _build_mock_xlam(tmp_path / "src_default.xlam", xml_default_ct=True)
    out_default = tmp_path / "out_default.xlam"
    inject_ribbon_custom_ui(src_default, out_default)
    with zipfile.ZipFile(out_default, "r") as zf:
        ct_root = etree.fromstring(zf.read("[Content_Types].xml"))
        ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
        assert ct_root.findall(f"{{{ct_ns}}}Override") == []

    # Invalid inputs rejected cleanly.
    with pytest.raises(JobProtocolError):
        inject_ribbon_custom_ui(tmp_path / "missing.xlam", tmp_path / "x.xlam")
    with pytest.raises(JobProtocolError):
        inject_ribbon_custom_ui(src_xlam, tmp_path / "x.xlam", custom_ui_xml="<unclosed")
    not_zip = tmp_path / "bad.xlam"
    not_zip.write_bytes(b"not-a-zip")
    with pytest.raises(JobProtocolError):
        inject_ribbon_custom_ui(not_zip, tmp_path / "x.xlam")
    no_rels = _build_mock_xlam(tmp_path / "norels.xlam", include_rels=False)
    with pytest.raises(JobProtocolError):
        inject_ribbon_custom_ui(no_rels, tmp_path / "x.xlam")

    # Broken internal XML triggers cleanup of .tmp file.
    bad_rels_xlam = tmp_path / "badrels.xlam"
    with zipfile.ZipFile(bad_rels_xlam, "w") as zf:
        zf.writestr("_rels/.rels", b"<broken")
        zf.writestr("[Content_Types].xml", b"<Types/>")
    with pytest.raises(JobProtocolError):
        inject_ribbon_custom_ui(bad_rels_xlam, tmp_path / "bad_out.xlam")
    assert list(tmp_path.glob("*.tmp")) == []

    # Failure in os.replace cleans up .tmp file.
    def _boom_replace(_src: Any, _dst: Any) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(OSError, match="replace failed"):
        inject_ribbon_custom_ui(src_xlam, tmp_path / "fail_out.xlam")
    assert list(tmp_path.glob("*.tmp")) == []


@pytest.mark.unit
def test_remove_motw_ads_and_install_excel_addin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover all 3 MotW branches and SHA-256 / ZIP / vbaProject.bin install validation."""
    target = tmp_path / "addon.xlam"
    removed_calls: list[str] = []
    assert remove_motw_ads(target, unlink_fn=removed_calls.append) is True
    assert removed_calls == [f"{target}:Zone.Identifier"]
    assert (
        remove_motw_ads(
            target,
            unlink_fn=lambda _p: (_ for _ in ()).throw(FileNotFoundError()),
        )
        is False
    )
    assert (
        remove_motw_ads(
            target,
            unlink_fn=lambda _p: (_ for _ in ()).throw(PermissionError("denied")),
        )
        is False
    )

    valid_xlam = _build_mock_xlam(tmp_path / "valid.xlam")
    expected_sha = compute_file_sha256(valid_xlam)
    assert expected_sha == hashlib.sha256(valid_xlam.read_bytes()).hexdigest()

    dest = tmp_path / "AddIns"
    installed = install_excel_addin(
        valid_xlam,
        expected_sha256=expected_sha.upper(),
        dest_dir=dest,
        unlink_fn=lambda _p: None,
    )
    assert installed.installed_path == dest / ADDIN_INSTALL_FILENAME
    assert installed.sha256 == expected_sha
    assert installed.motw_removed is True

    # Invalid cases.
    with pytest.raises(JobProtocolError):
        install_excel_addin(tmp_path / "missing.xlam", dest_dir=dest)
    wrong_ext = tmp_path / "wrong.xlsx"
    wrong_ext.write_bytes(b"x")
    with pytest.raises(JobProtocolError) as exc_ext:
        install_excel_addin(wrong_ext, dest_dir=dest)
    assert exc_ext.value.exit_code == EXIT_USAGE
    bad_zip = tmp_path / "bad.xlam"
    bad_zip.write_bytes(b"nope")
    with pytest.raises(JobProtocolError):
        install_excel_addin(bad_zip, dest_dir=dest)
    no_vba = _build_mock_xlam(tmp_path / "novba.xlam", include_vba=False)
    with pytest.raises(JobProtocolError):
        install_excel_addin(no_vba, dest_dir=dest)
    with pytest.raises(JobProtocolError) as exc_hex:
        install_excel_addin(valid_xlam, expected_sha256="short", dest_dir=dest)
    assert exc_hex.value.exit_code == EXIT_USAGE
    with pytest.raises(JobProtocolError) as exc_mismatch:
        install_excel_addin(valid_xlam, expected_sha256="0" * 64, dest_dir=dest)
    assert exc_mismatch.value.exit_code == EXIT_INPUT_ERROR

    monkeypatch.delenv("APPDATA", raising=False)
    with pytest.raises(JobProtocolError):
        _resolve_addin_dest_dir(None)
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    assert _resolve_addin_dest_dir(None) == (
        tmp_path / "AppData" / "Microsoft" / "Excel" / "AddIns"
    )

    # Atomic copy failure cleans up .tmp file.
    def _boom_replace(_src: Any, _dst: Any) -> None:
        raise OSError("copy failed")

    monkeypatch.setattr(os, "replace", _boom_replace)
    with pytest.raises(OSError, match="copy failed"):
        install_excel_addin(valid_xlam, dest_dir=dest, unlink_fn=lambda _p: None)
    assert list(dest.glob("*.tmp")) == []


@pytest.mark.unit
def test_cli_excel_addin_patch_script_and_sensitive_allowlist(tmp_path: Path) -> None:
    """Cover CLI `excel-addin` subcommands, `patch_ribbon_xml.py`, and `.xml` allowlist."""
    runner = CliRunner()
    assert runner.invoke(app, ["excel-addin"]).exit_code == EXIT_OK
    assert runner.invoke(app, ["excel-addin", "--help"]).exit_code == EXIT_OK

    export_dir = tmp_path / "exp"
    res_exp = runner.invoke(app, ["excel-addin", "export-source", "--out-dir", str(export_dir)])
    assert res_exp.exit_code == EXIT_OK
    exp_bas = (export_dir / ADDIN_BAS_FILENAME).read_bytes()
    assert all(b < 128 for b in exp_bas)
    assert exp_bas.count(b"\n") == exp_bas.count(b"\r\n")

    src_xlam = _build_mock_xlam(tmp_path / "in.xlam")
    out_xlam = tmp_path / "out.xlam"
    res_patch = runner.invoke(
        app,
        ["excel-addin", "patch-ribbon", "--input", str(src_xlam), "--output", str(out_xlam)],
    )
    assert res_patch.exit_code == EXIT_OK
    assert out_xlam.is_file()

    # Error branches for CLI commands.
    assert (
        runner.invoke(
            app,
            [
                "excel-addin",
                "patch-ribbon",
                "--input",
                str(tmp_path / "none.xlam"),
                "--output",
                str(tmp_path / "none_out.xlam"),
            ],
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert (
        runner.invoke(
            app,
            ["excel-addin", "install", "--from-file", str(tmp_path / "none.xlam")],
        ).exit_code
        == EXIT_INPUT_ERROR
    )

    dest = tmp_path / "installed_dir"
    sha = compute_file_sha256(out_xlam)
    res_inst = runner.invoke(
        app,
        [
            "excel-addin",
            "install",
            "--from-file",
            str(out_xlam),
            "--sha256",
            sha,
            "--dest-dir",
            str(dest),
        ],
    )
    assert res_inst.exit_code == EXIT_OK
    assert (dest / ADDIN_INSTALL_FILENAME).is_file()

    # Test thin script wrapper `addin/patch_ribbon_xml.py`.
    patch_mod = _load_module(REPO_ROOT / "addin" / "patch_ribbon_xml.py", "patch_ribbon_xml")
    script_out = tmp_path / "script_out.xlam"
    assert patch_mod.main(["--input", str(src_xlam), "--output", str(script_out)]) == 0
    assert script_out.is_file()

    # Confirm exact single-file allowlist for addin/customUI14.xml in sensitive guards.
    guard_mod = _load_module(REPO_ROOT / "scripts" / "check_sensitive_data.py", "check_sens_m11")
    assert guard_mod.check_file("addin/customUI14.xml") == []
    assert guard_mod.check_file("addin/other_real_invoice.xml") != []
    assert check_staged_paths(["addin/customUI14.xml"]) == []
    assert check_staged_paths(["addin/other_real_invoice.xml"]) != []
