"""Unit tests for `vn_invoice_mcp.ui.job_protocol` (encoding, allowlist, symlink, opener)."""

from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.ui.job_protocol import (
    JOB_SCHEMA_VERSION,
    MAX_JOB_REQUEST_BYTES,
    JobAction,
    JobProtocolError,
    JobResult,
    SafeFileOpener,
    _default_open_file,
    _is_reparse_or_symlink,
    read_job_request,
    write_job_result,
)


def _write_json_encoded(path: Path, payload: object, encoding: str) -> None:
    path.write_bytes(json.dumps(payload, ensure_ascii=False).encode(encoding))


@pytest.mark.unit
@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8", "utf-16", "utf-16-le", "utf-16-be"])
def test_read_job_request_encodings(tmp_path: Path, encoding: str) -> None:
    """UTF-8 (with/without BOM) and UTF-16 (with BOM) decode cleanly."""
    payload = {
        "schema_version": JOB_SCHEMA_VERSION,
        "action": "recon",
        "xml_paths": ["hoa_don_thang_12"],
        "excel_path": "bang_ke.xlsx",
        "profile_name": "monthly_sheet",
        "formats": ["xlsx", "xlsx", "csv"],
        "review_sheet": False,
        "deterministic": True,
        "overwrite": True,
        "strict": True,
        "fail_on": "warn",
        "shadow_rows": 18,
        "shadow_seed": 7,
    }
    job_file = tmp_path / "job_request.json"
    if encoding == "utf-16-le":
        job_file.write_bytes(b"\xff\xfe" + json.dumps(payload, ensure_ascii=False).encode(encoding))
    elif encoding == "utf-16-be":
        job_file.write_bytes(b"\xfe\xff" + json.dumps(payload, ensure_ascii=False).encode(encoding))
    else:
        _write_json_encoded(job_file, payload, encoding)

    req = read_job_request(job_file)
    assert req.action == JobAction.RECON
    assert req.xml_paths == ("hoa_don_thang_12",)
    assert req.excel_path == "bang_ke.xlsx"
    assert req.profile_name == "monthly_sheet"
    assert req.formats == ("xlsx", "csv")
    assert req.review_sheet is False
    assert req.deterministic is True
    assert req.overwrite is True
    assert req.strict is True
    assert req.fail_on == "warn"
    assert req.shadow_rows == 18
    assert req.shadow_seed == 7


@pytest.mark.unit
def test_read_job_request_defaults_and_optional_nulls(tmp_path: Path) -> None:
    """Minimal request populates safe defaults and trims empty optional strings."""
    job_file = tmp_path / "job_request.json"
    _write_json_encoded(
        job_file,
        {"action": "audit", "excel_path": "   ", "xml_paths": None, "formats": None},
        "utf-8",
    )
    req = read_job_request(job_file)
    assert req.action == JobAction.AUDIT
    assert req.excel_path is None
    assert req.xml_paths == ()
    assert req.formats == ("xlsx", "json", "md", "csv")
    assert req.profile_name == "auto"
    assert req.fail_on == "error"
    assert req.shadow_rows == 12
    assert req.shadow_seed == 42


@pytest.mark.unit
def test_read_job_request_size_missing_and_decode_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Oversize, missing, directory, invalid UTF-8, and invalid JSON are rejected."""
    with pytest.raises(JobProtocolError) as exc_missing:
        read_job_request(tmp_path / "missing.json")
    assert exc_missing.value.exit_code == EXIT_INPUT_ERROR

    with pytest.raises(JobProtocolError):
        read_job_request(tmp_path)

    oversized = tmp_path / "big.json"
    oversized.write_bytes(b" " * (MAX_JOB_REQUEST_BYTES + 1))
    with pytest.raises(JobProtocolError) as exc_big:
        read_job_request(oversized)
    assert exc_big.value.exit_code == EXIT_INPUT_ERROR

    # Second size check after read_bytes (e.g. file grew between lstat and read).
    small_file = tmp_path / "grow.json"
    small_file.write_bytes(b"{}")
    orig_lstat = os.lstat

    def _fake_lstat_small(p: Any) -> Any:
        if Path(p) == small_file:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_size=10, st_file_attributes=0)
        return orig_lstat(p)

    monkeypatch.setattr(os, "lstat", _fake_lstat_small)
    orig_read_bytes = Path.read_bytes

    def _fake_read_big(self: Path) -> bytes:
        if self == small_file:
            return b"x" * (MAX_JOB_REQUEST_BYTES + 1)
        return orig_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _fake_read_big)
    with pytest.raises(JobProtocolError):
        read_job_request(small_file)

    monkeypatch.setattr(os, "lstat", orig_lstat)
    monkeypatch.setattr(Path, "read_bytes", orig_read_bytes)

    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\x80\x81\x82")
    with pytest.raises(JobProtocolError):
        read_job_request(bad_utf8)

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(JobProtocolError):
        read_job_request(bad_json)


@pytest.mark.unit
def test_read_job_request_lstat_and_read_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OSError during lstat or read_bytes maps cleanly to JobProtocolError."""
    job_file = tmp_path / "job.json"
    job_file.write_text('{"action": "audit"}', encoding="utf-8")
    orig_lstat = os.lstat

    def _boom_lstat(p: Any) -> Any:
        if Path(p) == job_file:
            raise OSError("lstat boom")
        return orig_lstat(p)

    monkeypatch.setattr(os, "lstat", _boom_lstat)
    assert _is_reparse_or_symlink(job_file) is False
    with pytest.raises(JobProtocolError) as exc_lstat:
        read_job_request(job_file)
    assert exc_lstat.value.exit_code == EXIT_INPUT_ERROR

    monkeypatch.setattr(os, "lstat", orig_lstat)

    def _boom_read(self: Path) -> bytes:
        raise OSError("read boom")

    monkeypatch.setattr(Path, "read_bytes", _boom_read)
    with pytest.raises(JobProtocolError) as exc_read:
        read_job_request(job_file)
    assert exc_read.value.exit_code == EXIT_INPUT_ERROR


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_payload",
    [
        ["not", "a", "dict"],
        {"action": "audit", "--raw-flag": True},
        {"action": "audit", "schema_version": "unknown-v9"},
        {"action": 123},
        {"action": "delete_everything"},
        {"action": "audit", "xml_paths": "single-str"},
        {"action": "audit", "excel_path": 99},
        {"action": "audit", "formats": "xlsx"},
        {"action": "audit", "formats": ["exe"]},
        {"action": "audit", "formats": []},
        {"action": "audit", "profile_name": 42},
        {"action": "audit", "profile_name": "custom_hacker"},
        {"action": "audit", "fail_on": 9},
        {"action": "audit", "fail_on": "always"},
        {"action": "audit", "strict": "yes"},
        {"action": "audit", "shadow_rows": True},
        {"action": "audit", "shadow_rows": 3},
        {"action": "audit", "shadow_seed": False},
    ],
)
def test_read_job_request_schema_allowlist_rejections(tmp_path: Path, bad_payload: object) -> None:
    """Reject unknown keys, raw CLI flags, wrong actions, and invalid field types."""
    job_file = tmp_path / "job_request.json"
    _write_json_encoded(job_file, bad_payload, "utf-8")
    with pytest.raises(JobProtocolError) as exc_info:
        read_job_request(job_file)
    assert exc_info.value.exit_code == EXIT_USAGE


@pytest.mark.unit
def test_reparse_and_symlink_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Block symlinks and mocked Windows reparse points on files and parent dirs."""
    job_file = tmp_path / "job_request.json"
    _write_json_encoded(job_file, {"action": "audit"}, "utf-8")

    # Mock symlink detection via is_symlink()
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == job_file)
    assert _is_reparse_or_symlink(job_file) is True
    with pytest.raises(JobProtocolError) as exc_sym:
        read_job_request(job_file)
    assert exc_sym.value.exit_code == EXIT_INPUT_ERROR

    # Mock symlink detection via st_mode S_IFLNK
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)
    orig_lstat = os.lstat

    def _lstat_mode_lnk(p: Any) -> Any:
        if Path(p) == job_file:
            return SimpleNamespace(st_mode=stat.S_IFLNK, st_size=10, st_file_attributes=0)
        return orig_lstat(p)

    monkeypatch.setattr(os, "lstat", _lstat_mode_lnk)
    assert _is_reparse_or_symlink(job_file) is True

    # Mock Windows FILE_ATTRIBUTE_REPARSE_POINT on parent dir
    fake_flag = 0x0400
    monkeypatch.setattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", fake_flag, raising=False)

    def _lstat_parent_reparse(p: Any) -> Any:
        if Path(p) == tmp_path:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_size=0, st_file_attributes=fake_flag)
        return orig_lstat(p)

    monkeypatch.setattr(os, "lstat", _lstat_parent_reparse)
    with pytest.raises(JobProtocolError) as exc_parent:
        read_job_request(job_file)
    assert exc_parent.value.exit_code == EXIT_INPUT_ERROR

    with pytest.raises(JobProtocolError):
        write_job_result(JobResult(ok=True, exit_code=EXIT_OK, action="audit"), job_file)


@pytest.mark.unit
def test_write_job_result_atomic_keeps_file_and_cleans_tmp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Atomic write leaves `job_result.json` intact and removes `.tmp` when replace fails."""
    result_path = tmp_path / "out" / "job_result.json"
    result = JobResult(
        ok=True,
        exit_code=EXIT_OK,
        action="recon",
        summary={"green_count": 3, "yellow_count": 1, "red_count": 0},
        output_paths=("recon_report.xlsx",),
        message_vi="Hoàn tất đối soát.",
    )
    written = write_job_result(result, result_path)
    assert written == result_path
    assert result_path.is_file()
    loaded = json.loads(result_path.read_text(encoding="utf-8"))
    assert loaded["schema_version"] == JOB_SCHEMA_VERSION
    assert loaded["ok"] is True
    assert loaded["output_paths"] == ["recon_report.xlsx"]
    assert list(result_path.parent.glob("*.tmp")) == []

    # Force os.replace to fail and confirm temporary file is cleaned up.
    def _fail_replace(_src: Any, _dst: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", _fail_replace)
    with pytest.raises(OSError, match="disk full"):
        write_job_result(result, result_path)
    assert list(result_path.parent.glob("*.tmp")) == []
    assert result_path.is_file()


@pytest.mark.unit
def test_safe_file_opener_allowlist_and_default_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Allow safe report suffixes only and cover `_default_open_file` on win32/non-win32."""
    opened: list[str] = []
    opener = SafeFileOpener(opener=opened.append)

    for ext in (".xlsx", ".csv", ".json", ".md"):
        target = tmp_path / f"report{ext}"
        target.write_text("ok", encoding="utf-8")
        assert opener.open_file(target) == target
    assert len(opened) == 4

    for bad_ext in (".exe", ".bat", ".ps1", ".cmd"):
        bad = tmp_path / f"danger{bad_ext}"
        bad.write_text("no", encoding="utf-8")
        with pytest.raises(JobProtocolError) as exc_bad:
            opener.open_file(bad)
        assert exc_bad.value.exit_code == EXIT_INPUT_ERROR

    with pytest.raises(JobProtocolError):
        opener.open_file(tmp_path / "missing.xlsx")

    # Symlink report blocked.
    sym_report = tmp_path / "sym.xlsx"
    sym_report.write_text("ok", encoding="utf-8")
    monkeypatch.setattr(Path, "is_symlink", lambda self: self == sym_report)
    with pytest.raises(JobProtocolError):
        opener.open_file(sym_report)
    monkeypatch.setattr(Path, "is_symlink", lambda _self: False)

    # Non-win32 branch raises OSError.
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OSError):
        _default_open_file(str(tmp_path / "report.xlsx"))

    # Mocked win32 without callable startfile raises OSError.
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "startfile", None, raising=False)
    with pytest.raises(OSError):
        _default_open_file(str(tmp_path / "report.xlsx"))

    # Mocked win32 with callable startfile invokes it.
    started: list[str] = []
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    _default_open_file("sample.xlsx")
    assert started == ["sample.xlsx"]
