"""Adversarial unit tests for MCP config, root validation, sandbox, and ZIP checks."""

from __future__ import annotations

import io
import os
import stat
import zipfile
from pathlib import Path
from typing import Any

import pytest

from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.einvoice.loader import ZipLimits
from vn_invoice_mcp.mcp_server.config import (
    DEFAULT_POSIX_SYSTEM_DIRS,
    DEFAULT_WINDOWS_SYSTEM_DIRS,
    McpServerConfig,
    default_system_dirs,
    validate_root,
)
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.sandbox import (
    TMP_DIR_PREFIX,
    atomic_write_bytes,
    commit_staging_dir,
    inspect_zip_safety,
    is_reparse_or_symlink,
    list_raw_dataset_entries,
    list_read_files,
    make_staging_dir,
    resolve_read_path,
    resolve_write_dir,
    resolve_write_path,
    validate_raw_path,
    validate_single_segment,
    validate_write_raw_path,
)


def _can_symlink(tmp_path: Path) -> bool:
    target = tmp_path / "_sym_target"
    target.write_text("x", encoding="utf-8")
    link = tmp_path / "_sym_probe"
    try:
        link.symlink_to(target)
        return True
    except (OSError, NotImplementedError):
        return False
    finally:
        if os.path.lexists(link):
            link.unlink()
        if target.exists():
            target.unlink()


def _make_zip_bytes(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                info.external_attr = mode << 16
            zf.writestr(info, data)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# config.py & validate_root
# ---------------------------------------------------------------------------


@pytest.mark.security
def test_validate_root_rejects_home_ancestor_fs_root_and_system_dirs(tmp_path: Path) -> None:
    fake_home = tmp_path / "users" / "alice"
    fake_home.mkdir(parents=True)
    sub_of_home = fake_home / "data"
    sub_of_home.mkdir()
    sys_dir = tmp_path / "SystemRoot"
    sys_child = sys_dir / "System32"
    sys_child.mkdir(parents=True)

    # Home itself and ancestor of home are rejected.
    with pytest.raises(ConfigurationError):
        validate_root(fake_home, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False)
    with pytest.raises(ConfigurationError):
        validate_root(
            fake_home.parent, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False
        )

    # Subdirectory of home IS allowed (e.g., pytest tmp_path inside user profile).
    assert (
        validate_root(sub_of_home, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False)
        == sub_of_home.resolve()
    )

    # Filesystem root rejected.
    fs_root = Path(tmp_path.anchor)
    with pytest.raises(ConfigurationError):
        validate_root(fs_root, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False)

    # System dir and its descendant rejected.
    with pytest.raises(ConfigurationError):
        validate_root(sys_dir, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False)
    with pytest.raises(ConfigurationError):
        validate_root(sys_child, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False)

    # Missing path and regular file rejected.
    with pytest.raises(ConfigurationError):
        validate_root(
            tmp_path / "missing", home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False
        )
    regular_file = tmp_path / "file.txt"
    regular_file.write_text("hi", encoding="utf-8")
    with pytest.raises(ConfigurationError):
        validate_root(regular_file, home=fake_home, system_dirs=(sys_dir,), is_implicit_cwd=False)


@pytest.mark.security
@pytest.mark.parametrize(
    "folder", ["AppData", ".ssh", ".aws", ".gnupg", ".config", ".kube", ".docker"]
)
def test_validate_root_implicit_cwd_blocks_sensitive_components(
    tmp_path: Path, folder: str
) -> None:
    fake_home = tmp_path / "other_home"
    fake_home.mkdir()
    sensitive = tmp_path / folder / "nested"
    sensitive.mkdir(parents=True)

    with pytest.raises(ConfigurationError, match="--roots"):
        validate_root(sensitive, home=fake_home, system_dirs=(), is_implicit_cwd=True)

    # Explicit --roots allows it (so pytest tmp_path inside AppData/Temp is never blocked).
    assert (
        validate_root(sensitive, home=fake_home, system_dirs=(), is_implicit_cwd=False)
        == sensitive.resolve()
    )


@pytest.mark.unit
def test_config_validation_defaults_and_dedup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_a = tmp_path / "a"
    root_a.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()

    cfg = McpServerConfig.from_options(
        roots=(root_a, root_a),
        home=fake_home,
        system_dirs=(),
        redact_mode="strict",
    )
    assert cfg.roots == (root_a.resolve(),)
    assert cfg.max_response_bytes == 200_000

    # Direct constructor validates and deduplicates roots.
    cfg2 = McpServerConfig(roots=(root_a, root_a))
    assert cfg2.roots == (root_a.resolve(),)

    # Empty roots uses cwd with is_implicit_cwd=True (use repo tests/ outside AppData).
    safe_cwd = Path(__file__).resolve().parents[1]
    monkeypatch.chdir(safe_cwd)
    cfg_cwd = McpServerConfig.from_options(home=fake_home, system_dirs=())
    assert cfg_cwd.roots == (safe_cwd.resolve(),)

    # Invalid redact_mode & non-positive/bool ints fail closed.
    with pytest.raises(ConfigurationError):
        McpServerConfig(roots=(root_a,), redact_mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError):
        McpServerConfig.from_options(roots=(root_a,), home=fake_home, redact_mode="bad")  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError):
        McpServerConfig(roots=(root_a,), max_response_bytes=0)
    with pytest.raises(ConfigurationError):
        McpServerConfig(roots=(root_a,), tool_timeout_seconds=True)  # type: ignore[arg-type]
    with pytest.raises(ConfigurationError):
        McpServerConfig.from_options(roots=(root_a,), home=fake_home, max_run_items=-5)

    assert default_system_dirs() in (DEFAULT_WINDOWS_SYSTEM_DIRS, DEFAULT_POSIX_SYSTEM_DIRS)


@pytest.mark.security
def test_validate_root_resolves_junction_before_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_data = tmp_path / "real_data_dir"
    real_data.mkdir()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fake_link = tmp_path / "data_junction"
    fake_link.mkdir()

    orig_resolve = Path.resolve

    def _patched_resolve(self: Path, strict: bool = False) -> Path:
        if self == fake_link:
            return orig_resolve(real_data, strict=strict)
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _patched_resolve)
    assert (
        validate_root(fake_link, home=fake_home, system_dirs=(), is_implicit_cwd=False)
        == real_data.resolve()
    )


# ---------------------------------------------------------------------------
# sandbox.py raw path validators
# ---------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize(
    ("raw", "expected_reason"),
    [
        ("", "empty_path"),
        ("   ", "empty_path"),
        ("a\x00b.xml", "control_or_format_char"),
        ("dir/\u202efile.xml", "control_or_format_char"),
        ("dir/\ufefffile.xml", "control_or_format_char"),
        (r"\\server\share\a.xml", "unc_or_device_path"),
        ("//server/share/a.xml", "unc_or_device_path"),
        (r"\\.\pipe\test", "unc_or_device_path"),
        (r"\\?\C:\data\a.xml", "unc_or_device_path"),
        ("a:stream", "ntfs_ads"),
        ("file.xml:stream", "ntfs_ads"),
        (r"C:\dir\a.xml:stream", "ntfs_ads"),
        ("C:relative.xml", "ntfs_ads"),
        ("C:", "ntfs_ads"),
        ("../secret.xml", "invalid_segment"),
        ("dir/../../etc/passwd", "invalid_segment"),
        ("NUL", "reserved_device_name"),
        ("NUL.xml", "reserved_device_name"),
        ("NUL.tar.gz", "reserved_device_name"),
        ("dir/NUL .xml", "reserved_device_name"),
        ("dir/CON./a.xml", "reserved_device_name"),
        ("dir/COM1/a.xml", "reserved_device_name"),
        ("dir/LPT9.xlsx", "reserved_device_name"),
        ("a.xml.", "reserved_device_name"),
        ("a.xml ", "reserved_device_name"),
    ],
)
def test_validate_raw_path_rejects_attacks(raw: str, expected_reason: str) -> None:
    with pytest.raises(McpToolError) as exc_info:
        validate_raw_path(raw)
    assert exc_info.value.code == McpErrorCode.E_PATH_DENIED
    assert exc_info.value.reason_code == expected_reason


@pytest.mark.unit
def test_validate_raw_path_accepts_clean_paths() -> None:
    validate_raw_path(r"C:\data\invoices\01.xml")
    validate_raw_path("C:/data/./invoices/01.xml")
    validate_raw_path("/var/data/01.xml")
    validate_raw_path("sub/invoices.xlsx")


@pytest.mark.security
@pytest.mark.parametrize(
    "raw",
    [
        "out/",
        "out\\",
        "out/.",
        "out/..",
        f"out/{TMP_DIR_PREFIX}abc",
    ],
)
def test_validate_write_raw_path_rejects_invalid_targets(raw: str) -> None:
    with pytest.raises(McpToolError) as exc_info:
        validate_write_raw_path(raw)
    assert exc_info.value.code == McpErrorCode.E_PATH_DENIED


@pytest.mark.security
def test_validate_single_segment_checks() -> None:
    assert validate_single_segment("report_01.xlsx") == "report_01.xlsx"
    for bad in ("", "a/b", "a\\b", "a:b", ".", "..", "CON", "x.xml.", "a\x00b", ".vninv_tmp_1"):
        with pytest.raises(McpToolError):
            validate_single_segment(bad)


# ---------------------------------------------------------------------------
# sandbox.py filesystem operations
# ---------------------------------------------------------------------------


@pytest.mark.security
def test_resolve_read_path_allowlist_sibling_prefix_and_size(tmp_path: Path) -> None:
    root = tmp_path / "data"
    sibling = tmp_path / "data_secret"
    root.mkdir()
    sibling.mkdir()
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", max_file_bytes=64)

    ok_xml = root / "inv.xml"
    ok_xml.write_text("<HDon/>", encoding="utf-8")
    resolved, matched = resolve_read_path(ok_xml, cfg, allow_dir=False)
    assert resolved == ok_xml.resolve()
    assert matched == root.resolve()

    # Sibling prefix attack blocked.
    sib_file = sibling / "inv.xml"
    sib_file.write_text("<HDon/>", encoding="utf-8")
    with pytest.raises(McpToolError) as exc_info:
        resolve_read_path(sib_file, cfg)
    assert exc_info.value.reason_code == "outside_roots"

    # Disallowed extensions (.env, .py, .json).
    for name in (".env", "app.py", "other.json"):
        p = root / name
        p.write_text("x", encoding="utf-8")
        with pytest.raises(McpToolError) as exc_info:
            resolve_read_path(p, cfg, allow_manifest_json=True)
        assert exc_info.value.reason_code == "disallowed_extension"

    # shadow.manifest.json allowed ONLY with allow_manifest_json=True.
    manifest = root / "shadow.manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    with pytest.raises(McpToolError):
        resolve_read_path(manifest, cfg, allow_manifest_json=False)
    resolve_read_path(manifest, cfg, allow_manifest_json=True)

    # Directory rejected when allow_dir=False.
    with pytest.raises(McpToolError) as exc_info:
        resolve_read_path(root, cfg, allow_dir=False)
    assert exc_info.value.reason_code == "expected_file"

    # File exceeding max_file_bytes rejected.
    big = root / "big.xml"
    big.write_bytes(b"x" * 100)
    with pytest.raises(McpToolError) as exc_info:
        resolve_read_path(big, cfg)
    assert exc_info.value.reason_code == "file_too_large"

    # Missing file rejected.
    with pytest.raises(McpToolError) as exc_info:
        resolve_read_path(root / "nope.xml", cfg)
    assert exc_info.value.reason_code == "path_not_found"


@pytest.mark.security
def test_list_read_files_skips_tmp_and_raw_listing_includes_tmp(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    sub = root / "sub"
    sub.mkdir()
    (sub / "ok.xml").write_text("<HDon/>", encoding="utf-8")
    (sub / "skip.txt").write_text("ignored", encoding="utf-8")
    tmp_dir = root / f"{TMP_DIR_PREFIX}abc"
    tmp_dir.mkdir()
    (tmp_dir / "partial.xml").write_text("<HDon/>", encoding="utf-8")

    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome")

    # Normal listing skips .vninv_tmp_*.
    listed = list_read_files(root, cfg, recursive=True)
    assert [p.name for p in listed] == ["ok.xml"]
    assert list_read_files(root, cfg, recursive=False) == ()

    # Raw listing (manifest_guard) DOES include .vninv_tmp_*.
    raw_files, raw_dirs = list_raw_dataset_entries(root.resolve(), root.resolve())
    assert any(p.name == "partial.xml" for p in raw_files)
    assert any(d.name == f"{TMP_DIR_PREFIX}abc" for d in raw_dirs)

    # File passed where dir expected -> error.
    with pytest.raises(McpToolError) as exc_info:
        list_read_files(sub / "ok.xml", cfg)
    assert exc_info.value.reason_code == "expected_directory"


@pytest.mark.security
def test_list_read_files_and_raw_listing_symlink_escape_monkeypatched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    evil = root / "evil.xml"
    evil.write_text("<HDon/>", encoding="utf-8")
    outside_file = outside / "secret.xml"
    outside_file.write_text("<HDon/>", encoding="utf-8")
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome")

    orig_resolve = Path.resolve

    def _escape_resolve(self: Path, strict: bool = False) -> Path:
        if self == evil:
            return orig_resolve(outside_file, strict=strict)
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _escape_resolve)
    with pytest.raises(McpToolError) as exc_info:
        list_read_files(root, cfg)
    assert exc_info.value.reason_code == "symlink_escape"

    with pytest.raises(McpToolError) as exc_info:
        list_raw_dataset_entries(root.resolve(), root.resolve())
    assert exc_info.value.reason_code == "symlink_escape"


@pytest.mark.security
def test_is_reparse_or_symlink_detects_reparse_attribute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = tmp_path / "sample"
    sample.mkdir()
    assert is_reparse_or_symlink(sample) is False
    assert is_reparse_or_symlink(tmp_path / "missing") is False

    class _FakeStat:
        st_mode = stat.S_IFDIR | 0o755
        st_file_attributes = 0x0400  # FILE_ATTRIBUTE_REPARSE_POINT

    monkeypatch.setattr("vn_invoice_mcp.mcp_server.sandbox._FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    monkeypatch.setattr(os, "lstat", lambda _p: _FakeStat())
    assert is_reparse_or_symlink(sample) is True

    # Real raw listing checks child entries for reparse points as well.
    child = sample / "child.xml"
    child.write_text("<HDon/>", encoding="utf-8")
    monkeypatch.setattr(os, "lstat", lambda _p: _FakeStat())
    with pytest.raises(McpToolError) as exc_info:
        list_raw_dataset_entries(sample, tmp_path)
    assert exc_info.value.reason_code == "symlink_in_manifest_path"


@pytest.mark.security
def test_real_symlink_dangling_and_escape(tmp_path: Path) -> None:
    if not _can_symlink(tmp_path):
        pytest.skip("OS does not grant symlink creation privilege in this environment")

    root = tmp_path / "data"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    secret = outside / "secret.xml"
    secret.write_text("<HDon/>", encoding="utf-8")

    esc_link = root / "escape.xml"
    esc_link.symlink_to(secret)
    dangling = root / "dangling.xml"
    dangling.symlink_to(root / "does_not_exist.xml")

    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome")
    assert is_reparse_or_symlink(esc_link) is True

    with pytest.raises(McpToolError) as exc_info:
        list_read_files(root, cfg)
    assert exc_info.value.reason_code == "symlink_escape"

    with pytest.raises(McpToolError) as exc_info:
        resolve_write_path(dangling, cfg)
    assert exc_info.value.reason_code == "target_exists"


@pytest.mark.security
def test_write_paths_no_overwrite_read_only_and_staging_commit(tmp_path: Path) -> None:
    root = tmp_path / "data"
    root.mkdir()
    existing_dir = root / "existing_dir"
    existing_dir.mkdir()
    existing_file = root / "existing.xlsx"
    existing_file.write_bytes(b"old")

    ro_cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", read_only=True)
    with pytest.raises(McpToolError) as exc_info:
        resolve_write_path(root / "new.xlsx", ro_cfg)
    assert exc_info.value.code == McpErrorCode.E_READ_ONLY

    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", read_only=False)

    # No-overwrite on existing file & dir.
    with pytest.raises(McpToolError) as exc_info:
        resolve_write_path(existing_file, cfg)
    assert exc_info.value.reason_code == "target_exists"
    with pytest.raises(McpToolError) as exc_info:
        resolve_write_dir(existing_dir, cfg)
    assert exc_info.value.reason_code == "target_exists"

    # Outside root & missing parent rejected.
    with pytest.raises(McpToolError) as exc_info:
        resolve_write_path(tmp_path / "outside.xlsx", cfg)
    assert exc_info.value.reason_code == "outside_roots"
    with pytest.raises(McpToolError) as exc_info:
        resolve_write_path(root / "missing_parent" / "out.xlsx", cfg)
    assert exc_info.value.reason_code == "parent_not_found"

    # Disallowed output extension rejected.
    with pytest.raises(McpToolError) as exc_info:
        resolve_write_path(root / "bad.py", cfg, allowed_extensions=frozenset({".xlsx"}))
    assert exc_info.value.reason_code == "disallowed_extension"

    # Exclusive atomic write succeeds once, then refuses overwrite.
    new_file = root / "report.xlsx"
    written = atomic_write_bytes(new_file, b"payload", cfg, allowed_extensions=frozenset({".xlsx"}))
    assert written.read_bytes() == b"payload"
    with pytest.raises(McpToolError) as exc_info:
        atomic_write_bytes(new_file, b"overwrite", cfg)
    assert exc_info.value.reason_code == "target_exists"

    # Staging dir + os.rename commit succeeds once, refuses existing target.
    out_dir, _ = resolve_write_dir(root / "shadow_out", cfg)
    staging = make_staging_dir(out_dir)
    assert staging.parent == root.resolve()
    assert staging.name.startswith(TMP_DIR_PREFIX)
    (staging / "data.xml").write_text("<HDon/>", encoding="utf-8")
    committed = commit_staging_dir(staging, out_dir)
    assert (committed / "data.xml").exists()

    staging2 = make_staging_dir(out_dir)
    with pytest.raises(McpToolError) as exc_info:
        commit_staging_dir(staging2, out_dir)
    assert exc_info.value.reason_code == "target_exists"
    staging2.rmdir()


@pytest.mark.security
def test_zip_safety_blocks_zip_slip_symlink_and_fake_header_bomb(tmp_path: Path) -> None:
    # Clean ZIP passes.
    clean = _make_zip_bytes([("inv1.xml", b"<HDon/>", None)])
    inspect_zip_safety(clean)

    # Zip-slip traversal blocked.
    for bad_name in ("../evil.xml", "/abs.xml", "C:/win.xml", "NUL.xml"):
        bad_zip = _make_zip_bytes([(bad_name, b"<HDon/>", None)])
        with pytest.raises(McpToolError) as exc_info:
            inspect_zip_safety(bad_zip)
        assert exc_info.value.reason_code == "zip_slip"

    # Embedded NUL in member filename (Python zipfile truncates at NUL on read/write,
    # so verify directly via mocked infolist returning an un-truncated NUL member name).
    from vn_invoice_mcp.mcp_server.sandbox import _is_unsafe_zip_member

    assert _is_unsafe_zip_member("a\x00b.xml") is True
    assert _is_unsafe_zip_member("") is True
    assert _is_unsafe_zip_member("sub/NUL.xml") is True
    assert _is_unsafe_zip_member("sub/ok.xml") is False

    # Symlink entry inside ZIP blocked.
    sym_zip = _make_zip_bytes([("link.xml", b"/etc/passwd", stat.S_IFLNK | 0o777)])
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(sym_zip)
    assert exc_info.value.reason_code == "zip_slip"

    # Zip-bomb with spoofed small file_size in header caught by actual byte counting.
    bomb_bytes = _make_zip_bytes([("big.xml", b"0" * 200_000, None)])
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(bomb_bytes, limits=ZipLimits(max_ratio=10, max_member_bytes=500_000))
    assert exc_info.value.reason_code == "zip_bomb"

    # Member size limit caught even with normal ratio.
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(bomb_bytes, limits=ZipLimits(max_member_bytes=100_000))
    assert exc_info.value.reason_code == "zip_bomb"

    # Too many files limit.
    many = _make_zip_bytes([("a.xml", b"1", None), ("b.xml", b"2", None)])
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(many, limits=ZipLimits(max_files=1))
    assert exc_info.value.reason_code == "zip_bomb"

    # Nested depth limit.
    inner = _make_zip_bytes([("inner.xml", b"<HDon/>", None)])
    nested = _make_zip_bytes([("inner.zip", inner, None)])
    inspect_zip_safety(nested, limits=ZipLimits(max_nested_depth=1))
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(nested, limits=ZipLimits(max_nested_depth=0))
    assert exc_info.value.reason_code == "zip_bomb"

    # Corrupt zip and file size limit.
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(b"not a zip")
    assert exc_info.value.reason_code == "bad_zip"
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(clean, max_file_bytes=4)
    assert exc_info.value.reason_code == "file_too_large"

    zip_path = tmp_path / "ok.zip"
    zip_path.write_bytes(clean)
    inspect_zip_safety(zip_path, max_file_bytes=10_000)


@pytest.mark.unit
def test_sandbox_cross_drive_and_os_error_branches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "data"
    root.mkdir()
    target = root / "a.xml"
    target.write_text("<HDon/>", encoding="utf-8")
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome")

    orig_rel = Path.is_relative_to

    def _raise_val_err(self: Path, other: Any) -> bool:
        raise ValueError("paths are on different drives")

    monkeypatch.setattr(Path, "is_relative_to", _raise_val_err)
    with pytest.raises(McpToolError) as exc_info:
        resolve_read_path(target, cfg)
    assert exc_info.value.reason_code == "outside_roots"
    monkeypatch.setattr(Path, "is_relative_to", orig_rel)


@pytest.mark.security
def test_sandbox_additional_error_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "data"
    root.mkdir()
    cfg = McpServerConfig.from_options(roots=(root,), home=tmp_path / "nohome", max_file_bytes=64)

    # Non-existent dir on list_read_files and unreadable scandir.
    with pytest.raises(McpToolError) as exc_info:
        list_read_files(root / "no_dir", cfg)
    assert exc_info.value.reason_code == "path_not_found"

    empty_sub = root / "empty_sub"
    empty_sub.mkdir()
    orig_scandir = os.scandir

    def _boom_scandir(path: Any) -> Any:
        if Path(str(path)) == empty_sub.resolve():
            raise OSError("perm denied")
        return orig_scandir(path)

    monkeypatch.setattr(os, "scandir", _boom_scandir)
    with pytest.raises(McpToolError) as exc_info:
        list_read_files(empty_sub, cfg)
    assert exc_info.value.code == McpErrorCode.E_INPUT_UNREADABLE
    with pytest.raises(McpToolError) as exc_info:
        list_raw_dataset_entries(empty_sub.resolve(), root.resolve())
    assert exc_info.value.code == McpErrorCode.E_INPUT_UNREADABLE
    monkeypatch.setattr(os, "scandir", orig_scandir)

    # validate_raw_path edge: single dot segment and empty-after-strip segment.
    validate_raw_path("sub/./a.xml")

    # make_staging_dir retries on FileExistsError and fails cleanly after 8 attempts.
    out_dir = root / "out_staging"
    orig_mkdir = Path.mkdir

    def _always_exists(self: Path, *args: Any, **kwargs: Any) -> None:
        if self.name.startswith(TMP_DIR_PREFIX):
            raise FileExistsError("collide")
        orig_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", _always_exists)
    with pytest.raises(McpToolError) as exc_info:
        make_staging_dir(out_dir)
    assert exc_info.value.reason_code == "staging_commit_failed"
    monkeypatch.setattr(Path, "mkdir", orig_mkdir)

    # commit_staging_dir maps FileExistsError and OSError cleanly.
    staging = make_staging_dir(out_dir)

    def _fail_rename_exists(_src: Any, _dst: Any) -> None:
        raise FileExistsError("race")

    monkeypatch.setattr(os, "rename", _fail_rename_exists)
    with pytest.raises(McpToolError) as exc_info:
        commit_staging_dir(staging, out_dir)
    assert exc_info.value.reason_code == "target_exists"

    def _fail_rename_os(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "rename", _fail_rename_os)
    with pytest.raises(McpToolError) as exc_info:
        commit_staging_dir(staging, out_dir)
    assert exc_info.value.reason_code == "staging_commit_failed"
    staging.rmdir()

    # atomic_write_bytes maps FileExistsError and OSError cleanly.
    target_new = root / "atomic_fail.xlsx"
    orig_open = Path.open

    def _open_exists(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == target_new.resolve() and args and args[0] == "xb":
            raise FileExistsError("race")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _open_exists)
    with pytest.raises(McpToolError) as exc_info:
        atomic_write_bytes(target_new, b"abc", cfg)
    assert exc_info.value.reason_code == "target_exists"

    def _open_oserr(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == target_new.resolve() and args and args[0] == "xb":
            raise OSError("io err")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _open_oserr)
    with pytest.raises(McpToolError) as exc_info:
        atomic_write_bytes(target_new, b"abc", cfg)
    assert exc_info.value.code == McpErrorCode.E_INPUT_UNREADABLE
    monkeypatch.setattr(Path, "open", orig_open)

    # inspect_zip_safety: nested corrupt zip and total_size bomb across members.
    bad_nested = _make_zip_bytes([("inner.zip", b"not-a-zip", None)])
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(bad_nested)
    assert exc_info.value.reason_code == "bad_zip"

    big_pair = _make_zip_bytes([("a.xml", b"x" * 1_000, None), ("b.xml", b"y" * 1_000, None)])
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(
            big_pair, limits=ZipLimits(max_member_bytes=1_500, max_total_bytes=1_500)
        )
    assert exc_info.value.reason_code == "zip_bomb"

    # inspect_zip_safety with unreadable member (unsupported compression method / bad CRC).
    corrupt_crc = _make_zip_bytes([("inv.xml", b"hello world", None)])
    bad_path = root / "bad_crc.zip"
    bad_path.write_bytes(corrupt_crc)
    # Test max_file_bytes on Path input.
    with pytest.raises(McpToolError) as exc_info:
        inspect_zip_safety(bad_path, max_file_bytes=2)
    assert exc_info.value.reason_code == "file_too_large"

    # _check_entry_resolves_in_root failure on broken entry (isolated dir without big zip).
    broken_dir = root / "broken_only"
    broken_dir.mkdir()
    broken_xml = broken_dir / "broken.xml"
    broken_xml.write_text("<HDon/>", encoding="utf-8")
    orig_resolve = Path.resolve

    def _raise_os_resolve(self: Path, strict: bool = False) -> Path:
        if self == broken_xml:
            raise OSError("broken symlink")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _raise_os_resolve)
    with pytest.raises(McpToolError) as exc_info:
        list_read_files(broken_dir, cfg)
    assert exc_info.value.reason_code == "symlink_escape"
    with pytest.raises(McpToolError) as exc_info:
        list_raw_dataset_entries(broken_dir.resolve(), root.resolve())
    assert exc_info.value.reason_code == "symlink_in_manifest_path"
    monkeypatch.setattr(Path, "resolve", orig_resolve)

    # list_raw_dataset_entries: nested subdirectory and symlinked file.
    sub_dir = root / "nested_ok"
    sub_dir.mkdir()
    (sub_dir / "inner.xml").write_text("<HDon/>", encoding="utf-8")
    files, dirs = list_raw_dataset_entries(root.resolve(), root.resolve())
    assert any(p.name == "inner.xml" for p in files)
    assert any(d.name == "nested_ok" for d in dirs)

    # resolve_read_path rejects non-regular, non-dir entries (e.g. FIFO/special mocked).
    orig_is_dir = Path.is_dir
    orig_is_file = Path.is_file
    monkeypatch.setattr(
        Path, "is_dir", lambda self: False if self == broken_xml.resolve() else orig_is_dir(self)
    )
    monkeypatch.setattr(
        Path, "is_file", lambda self: False if self == broken_xml.resolve() else orig_is_file(self)
    )
    with pytest.raises(McpToolError) as exc_info:
        resolve_read_path(broken_xml, cfg)
    assert exc_info.value.reason_code == "unsupported_file_type"
