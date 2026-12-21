"""Security tests for manifest_guard, Layer 2 ID checks, TOCTOU, and mcp_server AST gates."""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from vn_invoice_mcp.core.ids import compute_mst_check_digit
from vn_invoice_mcp.mcp_server.config import McpServerConfig
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.manifest_guard import (
    check_labeled_text_synthetic_ids,
    check_tabular_synthetic_ids,
    check_xml_bytes_synthetic_ids,
    is_non_synthetic_tax_or_cccd,
    read_verified_bytes,
    run_with_two_pass_hash,
    verify_shadow_manifest,
    verify_sources_policy,
)
from vn_invoice_mcp.shadow.manifest import MANIFEST_FILENAME, sha256_file, write_shadow_manifest

MCP_SRC_DIR = Path(__file__).resolve().parents[2] / "src" / "vn_invoice_mcp" / "mcp_server"


def _make_runtime_real_mst(prefix9: str = "030123456") -> str:
    """Build a valid non-synthetic MST dynamically so zero literal real MSTs live in repo."""
    check = compute_mst_check_digit(prefix9)
    assert check is not None
    return f"{prefix9}{check}"


def _make_shadow_dir(base: Path, name: str = "shadow_ds") -> tuple[Path, Path]:
    ds = base / name
    ds.mkdir(parents=True, exist_ok=True)
    xml_file = ds / "inv_01.xml"
    xml_file.write_text(
        "<HDon><DLHDon><NDHDon>"
        "<NBan><MST>9901234569</MST></NBan>"
        "<TToan><TgTTTBSo>1000000000</TgTTTBSo></TToan>"
        "</NDHDon></DLHDon></HDon>",
        encoding="utf-8",
    )
    write_shadow_manifest(ds, seed=42, profile_sha256="a" * 64, row_counts={"invoices": 1})
    return ds, xml_file


# ---------------------------------------------------------------------------
# Layer 1: manifest_guard integrity, raw listing, symlink/reparse checks
# ---------------------------------------------------------------------------


@pytest.mark.security
def test_manifest_guard_accepts_valid_shadow_and_rejects_tmp_or_tamper(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    ds, xml_file = _make_shadow_dir(root)
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", shadow_only=True)

    # Valid shadow directory and single file both pass.
    verified = verify_sources_policy([ds], cfg)
    assert verified.manifest_verified is True
    assert verified.allow_unredacted is True
    assert xml_file.resolve() in verified.file_hashes

    verified_single = verify_sources_policy([xml_file], cfg)
    assert xml_file.resolve() in verified_single.file_hashes

    # Leftover .vninv_tmp_* directory inside dataset MUST be rejected by manifest_guard!
    stray_tmp = ds / ".vninv_tmp_leftover"
    stray_tmp.mkdir()
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(ds.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "unlisted_file"
    stray_tmp.rmdir()

    # Unlisted extra file inside dataset MUST be rejected.
    extra = ds / "real_leak.xml"
    extra.write_text("<HDon/>", encoding="utf-8")
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(ds.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "unlisted_file"
    extra.unlink()

    # Tampered file content breaks SHA-256 comparison.
    xml_file.write_text("<HDon>tampered</HDon>", encoding="utf-8")
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(ds.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "hash_mismatch"


@pytest.mark.security
def test_manifest_guard_rejects_symlink_manifest_and_missing_or_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    no_manifest = root / "plain"
    no_manifest.mkdir()
    (no_manifest / "a.xml").write_text("<HDon/>", encoding="utf-8")
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", shadow_only=True)

    # Missing manifest.
    with pytest.raises(McpToolError) as exc_info:
        verify_sources_policy([no_manifest], cfg)
    assert exc_info.value.code == McpErrorCode.E_SHADOW_ONLY
    assert exc_info.value.reason_code == "manifest_missing"

    # Invalid manifest (is_synthetic=false).
    bad_dir = root / "bad_manifest"
    bad_dir.mkdir()
    (bad_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "is_synthetic": False,
                "seed": 1,
                "profile_sha256": "0" * 64,
                "files": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(bad_dir.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "manifest_invalid"

    # Manifest with empty files map rejected.
    (bad_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "is_synthetic": True,
                "seed": 1,
                "profile_sha256": "0" * 64,
                "files": {},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(bad_dir.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "manifest_invalid"

    # Symlink on manifest_path rejected via monkeypatch (cross-platform without admin).
    ds, _ = _make_shadow_dir(root, "sym_ds")
    manifest_file = ds.resolve() / MANIFEST_FILENAME
    orig_islink = os.path.islink

    def _fake_islink(path: object) -> bool:
        if Path(str(path)).resolve() == manifest_file:
            return True
        return orig_islink(path)  # type: ignore[arg-type]

    monkeypatch.setattr(os.path, "islink", _fake_islink)
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(ds.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "symlink_in_manifest_path"


@pytest.mark.security
def test_manifest_guard_all_or_nothing_and_generate_shadow_disabled(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    ds, _ = _make_shadow_dir(root)
    plain = root / "plain.xml"
    plain.write_text("<HDon/>", encoding="utf-8")

    # shadow_only disables generate_shadow_data.
    shadow_cfg = McpServerConfig.from_options(
        roots=(root,), home=tmp_path / "nohome", shadow_only=True
    )
    with pytest.raises(McpToolError) as exc_info:
        verify_sources_policy([ds], shadow_cfg, is_generate_shadow=True)
    assert exc_info.value.code == McpErrorCode.E_SHADOW_ONLY
    assert exc_info.value.reason_code == "shadow_generate_disabled"

    # Mixing 1 valid shadow + 1 plain file fails closed under BOTH shadow_only and redact="off".
    with pytest.raises(McpToolError) as exc_info:
        verify_sources_policy([ds, plain], shadow_cfg)
    assert exc_info.value.code == McpErrorCode.E_SHADOW_ONLY

    off_cfg = McpServerConfig.from_options(
        roots=(root,), home=tmp_path / "nohome", redact_mode="off", allow_data_leaves_machine=False
    )
    with pytest.raises(McpToolError) as exc_info:
        verify_sources_policy([ds, plain], off_cfg)
    assert exc_info.value.code == McpErrorCode.E_REDACT_DENIED

    # Explicit allow_data_leaves_machine=True allows redact="off" without manifest.
    opt_in_cfg = McpServerConfig.from_options(
        roots=(root,), home=tmp_path / "nohome", redact_mode="off", allow_data_leaves_machine=True
    )
    ok = verify_sources_policy([plain], opt_in_cfg)
    assert ok.allow_unredacted is True
    assert ok.manifest_verified is False

    # Normal strict mode skips manifest checks.
    strict_cfg = McpServerConfig.from_options(
        roots=(root,), home=tmp_path / "nohome", redact_mode="strict"
    )
    normal = verify_sources_policy([plain], strict_cfg)
    assert normal.manifest_verified is False
    assert normal.allow_unredacted is False


@pytest.mark.security
def test_manifest_guard_edge_cases(tmp_path: Path) -> None:
    root = tmp_path / "workspace"
    root.mkdir()
    ds, xml_file = _make_shadow_dir(root, "edge_ds")
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", shadow_only=True)

    # Single file not listed in manifest rejected.
    unlisted = ds / "extra.xml"
    unlisted.write_text("<HDon/>", encoding="utf-8")
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(
            unlisted.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes
        )
    assert exc_info.value.reason_code == "unlisted_file"
    unlisted.unlink()

    # Single file tampered hash rejected.
    orig_bytes = xml_file.read_bytes()
    xml_file.write_bytes(b"<HDon>changed</HDon>")
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(
            xml_file.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes
        )
    assert exc_info.value.reason_code == "hash_mismatch"
    xml_file.write_bytes(orig_bytes)

    # Missing listed file when verifying manifest root dir.
    xml_file.unlink()
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(ds.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes)
    assert exc_info.value.reason_code == "manifest_invalid"
    xml_file.write_bytes(orig_bytes)

    # Bad JSON / bad sha format / oversized manifest rejected.
    bad_dir = root / "bad_json"
    bad_dir.mkdir()
    (bad_dir / MANIFEST_FILENAME).write_text("{not-json", encoding="utf-8")
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(bad_dir.resolve(), root.resolve(), max_file_bytes=1024)
    assert exc_info.value.reason_code == "manifest_invalid"

    (bad_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "is_synthetic": True,
                "seed": 1,
                "profile_sha256": "0" * 64,
                "files": {"a.xml": "not-a-sha"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(bad_dir.resolve(), root.resolve(), max_file_bytes=4096)
    assert exc_info.value.reason_code == "manifest_invalid"

    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(bad_dir.resolve(), root.resolve(), max_file_bytes=10)
    assert exc_info.value.reason_code == "manifest_invalid"

    # Layer 2 edge cases: malformed XML, empty/None tabular cells, non-ID headers.
    check_xml_bytes_synthetic_ids(b"<broken")
    check_xml_bytes_synthetic_ids(b"<HDon><NBan><MST>not-an-id</MST></NBan></HDon>")
    check_tabular_synthetic_ids(["Amount", "Note"], [[1000000000, "hello"]])
    check_tabular_synthetic_ids(["MST"], [[None], ["9901234569"], []])
    assert is_non_synthetic_tax_or_cccd("12345") is False

    # read_verified_bytes size limit & missing file.
    with pytest.raises(McpToolError) as exc_info:
        read_verified_bytes(xml_file, "0" * 64, max_file_bytes=4)
    assert exc_info.value.reason_code == "file_too_large"
    with pytest.raises(McpToolError) as exc_info:
        read_verified_bytes(root / "missing.xml", "0" * 64, max_file_bytes=1024)
    assert exc_info.value.reason_code == "path_not_found"

    # Duplicate normalized keys in manifest rejected.
    dup_dir = root / "dup_manifest"
    dup_dir.mkdir()
    dup_files = {"sub/a.xml": "a" * 64, "sub\\a.xml": "a" * 64}
    (dup_dir / MANIFEST_FILENAME).write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "is_synthetic": True,
                "seed": 1,
                "profile_sha256": "0" * 64,
                "files": dup_files,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(McpToolError) as exc_info:
        verify_shadow_manifest(dup_dir.resolve(), root.resolve(), max_file_bytes=4096)
    assert exc_info.value.reason_code == "manifest_invalid"

    # Nested valid shadow subdirectory passes raw listing prefix check.
    deep_ds = root / "deep_ds"
    (deep_ds / "nested").mkdir(parents=True)
    deep_xml = deep_ds / "nested" / "inv.xml"
    deep_xml.write_text("<HDon/>", encoding="utf-8")
    write_shadow_manifest(deep_ds, seed=7, profile_sha256="b" * 64, row_counts={"invoices": 1})
    assert deep_xml.resolve() in verify_shadow_manifest(
        deep_ds.resolve(), root.resolve(), max_file_bytes=cfg.max_file_bytes
    )

    # _verify_no_symlink_chain catches symlinked parent dir below matched_root.
    orig_islink = os.path.islink
    orig_resolve = Path.resolve

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            os.path,
            "islink",
            lambda p: True if Path(str(p)) == (deep_ds / "nested").resolve() else orig_islink(p),
        )
        with pytest.raises(McpToolError) as exc_info:
            verify_shadow_manifest(deep_xml.resolve(), root.resolve(), max_file_bytes=4096)
        assert exc_info.value.reason_code == "symlink_in_manifest_path"

    # _find_manifest_dir rejects manifest resolving outside matched_root.
    outside_dir = tmp_path / "outside_manifest"
    outside_dir.mkdir()
    outside_mf = outside_dir / MANIFEST_FILENAME
    outside_mf.write_text("{}", encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        mf_path = (deep_ds / MANIFEST_FILENAME).resolve()
        mp.setattr(
            Path,
            "resolve",
            lambda self, strict=False: (
                outside_mf if self == mf_path else orig_resolve(self, strict=strict)
            ),
        )
        with pytest.raises(McpToolError) as exc_info:
            verify_shadow_manifest(deep_ds.resolve(), root.resolve(), max_file_bytes=4096)
        assert exc_info.value.reason_code == "symlink_in_manifest_path"


# ---------------------------------------------------------------------------
# Layer 2: Structured MST/CCCD checks (no false-positive on 10-digit amounts)
# ---------------------------------------------------------------------------


@pytest.mark.security
def test_layer2_catches_real_mst_and_cccd_without_flagging_10_digit_amount() -> None:
    real_mst = _make_runtime_real_mst()
    assert is_non_synthetic_tax_or_cccd("9901234569") is False
    assert is_non_synthetic_tax_or_cccd(real_mst) is True
    assert is_non_synthetic_tax_or_cccd("001090001234") is True

    # XML with synthetic MST and 10-digit monetary amount 1000000000 PASSES.
    clean_xml = (
        b"<HDon><DLHDon><NDHDon>"
        b"<NBan><MST>9901234569</MST></NBan>"
        b"<TToan><TgTTTBSo>1000000000</TgTTTBSo></TToan>"
        b"</NDHDon></DLHDon></HDon>"
    )
    check_xml_bytes_synthetic_ids(clean_xml)

    # XML with real MST in <MST> tag is REJECTED.
    dirty_xml = (
        f"<HDon><DLHDon><NDHDon><NBan><MST>{real_mst}</MST></NBan></NDHDon></DLHDon></HDon>"
    ).encode()
    with pytest.raises(McpToolError) as exc_info:
        check_xml_bytes_synthetic_ids(dirty_xml)
    assert exc_info.value.reason_code == "real_id_detected"

    # Tabular: 10-digit amount column passes; real MST in MST column rejected.
    check_tabular_synthetic_ids(
        ["MST", "Thành tiền", "Điện thoại"],
        [["9901234569", 1000000000, "0901234567"]],
    )
    with pytest.raises(McpToolError) as exc_info:
        check_tabular_synthetic_ids(
            ["MST", "Thành tiền"],
            [[real_mst, 1000000000]],
        )
    assert exc_info.value.reason_code == "real_id_detected"

    # Mapped ID column index catches non-standard header name.
    with pytest.raises(McpToolError):
        check_tabular_synthetic_ids(["ColA"], [[real_mst]], mapped_id_cols={0})

    # Labeled text catches MST/CCCD with label, ignores bare 10-digit number.
    check_labeled_text_synthetic_ids("Tổng thanh toán: 1000000000 VND")
    with pytest.raises(McpToolError):
        check_labeled_text_synthetic_ids(f"MST: {real_mst}")


# ---------------------------------------------------------------------------
# TOCTOU: single-read verified bytes & 2-pass hash swap detection
# ---------------------------------------------------------------------------


@pytest.mark.security
def test_toctou_single_read_and_two_pass_hash_detect_file_swap(tmp_path: Path) -> None:
    sample = tmp_path / "inv.xml"
    sample.write_bytes(b"<HDon>original</HDon>")
    good_sha = sha256_file(sample)

    # Single-read verified bytes succeeds on match, rejects on mismatch.
    assert read_verified_bytes(sample, good_sha, max_file_bytes=1024) == b"<HDon>original</HDon>"
    with pytest.raises(McpToolError) as exc_info:
        read_verified_bytes(sample, "0" * 64, max_file_bytes=1024)
    assert exc_info.value.reason_code == "toctou_hash_mismatch"

    # Two-pass hash succeeds when unchanged.
    out = run_with_two_pass_hash(
        sample,
        good_sha,
        lambda p: p.read_bytes(),
        max_file_bytes=1024,
    )
    assert out == b"<HDon>original</HDon>"

    # Simulate attacker swapping file BETWEEN hash-1 and hash-2 inside reader(path).
    def _swap_during_read(p: Path) -> bytes:
        data = p.read_bytes()
        p.write_bytes(b"<HDon>SWAPPED_ATTACK</HDon>")
        return data

    with pytest.raises(McpToolError) as exc_info:
        run_with_two_pass_hash(sample, good_sha, _swap_during_read, max_file_bytes=1024)
    assert exc_info.value.reason_code == "toctou_hash_mismatch"


# ---------------------------------------------------------------------------
# AST security gates on src/vn_invoice_mcp/mcp_server/
# ---------------------------------------------------------------------------


@pytest.mark.security
def test_mcp_server_ast_security_gates() -> None:
    py_files = sorted(MCP_SRC_DIR.rglob("*.py"))
    assert py_files, "Expected Python modules in src/vn_invoice_mcp/mcp_server/"

    forbidden_imports = {
        "subprocess",
        "multiprocessing",
        "socket",
        "http.client",
        "http.server",
        "urllib.request",
        "urllib.error",
        "urllib.robotparser",
        "requests",
        "ctypes",
    }
    forbidden_attrs = {"is_junction", "isjunction", "is_reserved", "perf_counter", "replace"}

    violations: list[str] = []
    for path in py_files:
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_imports:
                        violations.append(
                            f"{path.name}:{node.lineno}: forbidden import {alias.name}"
                        )
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in forbidden_imports:
                    violations.append(
                        f"{path.name}:{node.lineno}: forbidden from-import {node.module}"
                    )
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id == "print":
                    violations.append(f"{path.name}:{node.lineno}: forbidden print()")
                if (
                    isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "os"
                    and node.func.attr in {"system", "popen", "replace"}
                ):
                    violations.append(f"{path.name}:{node.lineno}: forbidden os.{node.func.attr}()")
            elif isinstance(node, ast.Attribute):
                if (
                    isinstance(node.value, ast.Name)
                    and node.value.id == "sys"
                    and node.attr == "stdout"
                ):
                    violations.append(f"{path.name}:{node.lineno}: forbidden sys.stdout reference")
                if node.attr in {"is_junction", "isjunction", "is_reserved", "perf_counter"}:
                    violations.append(f"{path.name}:{node.lineno}: forbidden .{node.attr}")
            elif isinstance(node, ast.Name) and node.id in forbidden_attrs - {"replace"}:
                violations.append(f"{path.name}:{node.lineno}: forbidden name {node.id}")

    assert not violations, "MCP AST security gate violations:\n" + "\n".join(violations)
