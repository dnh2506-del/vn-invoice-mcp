"""Unit tests for headless `UiController`, path classification, IPC runner, and CLI `--job-file`."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_INTERNAL_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.recon_state import RECON_STATE_FILENAME
from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.ui.controller import (
    UiController,
    UiProgressEvent,
    UiResultEvent,
    classify_dropped_paths,
    load_builtin_profile,
)
from vn_invoice_mcp.ui.job_protocol import (
    JOB_SCHEMA_VERSION,
    JobAction,
    JobProtocolError,
    JobRequest,
    read_job_request,
)


def _fixed_clock() -> datetime:
    return datetime(2026, 12, 22, 8, 30, 0)


@pytest.mark.unit
def test_classify_dropped_paths_and_builtin_profiles(tmp_path: Path) -> None:
    """Classify XML dirs/files, spreadsheets, review reports, duplicates, and ignored paths."""
    xml_dir = tmp_path / "xml_batch"
    xml_dir.mkdir()
    inv_xml = tmp_path / "inv.xml"
    inv_xml.write_text("<HDon/>", encoding="utf-8")
    inv_zip = tmp_path / "batch.zip"
    inv_zip.write_bytes(b"PK")
    plain_xlsx = tmp_path / "bang_ke.xlsx"
    plain_xlsx.write_bytes(b"xlsx")
    plain_csv = tmp_path / "data.csv"
    plain_csv.write_text("a,b\n1,2\n", encoding="utf-8")
    review_dir = tmp_path / "review_run"
    review_dir.mkdir()
    review_xlsx = review_dir / "custom.xlsx"
    review_xlsx.write_bytes(b"xlsx")
    (review_dir / RECON_STATE_FILENAME).write_text("{}", encoding="utf-8")
    named_review = tmp_path / "recon_report.xlsx"
    named_review.write_bytes(b"xlsx")
    ignored = tmp_path / "readme.txt"
    ignored.write_text("hi", encoding="utf-8")
    missing = tmp_path / "does_not_exist.xml"

    classified = classify_dropped_paths(
        [
            f'"{xml_dir}"',
            str(xml_dir),
            "   ",
            inv_xml,
            inv_zip,
            plain_xlsx,
            plain_csv,
            review_xlsx,
            named_review,
            ignored,
            missing,
        ]
    )
    assert classified.xml_paths == (str(xml_dir), str(inv_xml), str(inv_zip))
    assert classified.excel_paths == (str(plain_xlsx), str(plain_csv))
    assert classified.review_report_paths == (str(review_xlsx), str(named_review))
    assert classified.ignored_paths == (str(ignored), str(missing))

    assert load_builtin_profile("auto") is None
    for name in ("monthly_sheet", "standard_table", "airline_statement", "invoice_request"):
        profile = load_builtin_profile(name)
        assert profile is not None
    with pytest.raises(JobProtocolError) as exc_bad:
        load_builtin_profile("nonexistent")
    assert exc_bad.value.exit_code == EXIT_USAGE


@pytest.mark.unit
def test_controller_end_to_end_shadow_audit_recon_apply_review(tmp_path: Path) -> None:
    """Exercise all 4 headless controller workflows against synthetic shadow data."""
    ctrl = UiController(clock_fn=_fixed_clock)
    pair_dir = tmp_path / "shadow_pair"

    shadow_res = ctrl.execute(
        JobRequest(
            action=JobAction.SHADOW,
            out_dir=str(pair_dir),
            shadow_rows=6,
            shadow_seed=42,
            overwrite=True,
        )
    )
    assert shadow_res.ok is True
    assert shadow_res.exit_code == EXIT_OK
    xml_dir = pair_dir / "xml"
    excel_path = pair_dir / "accounting.xlsx"
    assert xml_dir.is_dir()
    assert excel_path.is_file()

    audit_out = tmp_path / "audit_out"
    audit_res = ctrl.execute(
        JobRequest(
            action=JobAction.AUDIT,
            xml_paths=(str(xml_dir),),
            out_dir=str(audit_out),
            formats=("xlsx", "json"),
            fail_on="never",
            overwrite=True,
        )
    )
    assert audit_res.ok is True
    assert audit_res.exit_code == EXIT_OK
    assert int(audit_res.summary["total_invoices"]) >= 1
    assert audit_res.output_paths[0].endswith("audit_report.xlsx")

    recon_out = tmp_path / "recon_out"
    recon_res = ctrl.execute(
        JobRequest(
            action=JobAction.RECON,
            xml_paths=(str(xml_dir),),
            excel_path=str(excel_path),
            profile_name="auto",
            out_dir=str(recon_out),
            formats=("xlsx", "json"),
            review_sheet=True,
            deterministic=True,
            overwrite=True,
        )
    )
    assert recon_res.ok is True
    assert recon_res.exit_code == EXIT_OK
    assert recon_res.output_paths[0].endswith("recon_report.xlsx")
    assert any(p.endswith(RECON_STATE_FILENAME) for p in recon_res.output_paths)

    review_out = tmp_path / "review_out"
    review_res = ctrl.execute(
        JobRequest(
            action=JobAction.APPLY_REVIEW,
            report_xlsx=str(recon_out / "recon_report.xlsx"),
            out_dir=str(review_out),
            formats=("xlsx", "json"),
            deterministic=True,
            overwrite=True,
        )
    )
    assert review_res.ok is True
    assert review_res.exit_code == EXIT_OK
    assert (review_out / "recon_report.xlsx").is_file()


@pytest.mark.unit
def test_controller_validation_and_error_translation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Validate missing input handling and clean Vietnamese error messages (no tracebacks)."""
    ctrl = UiController(clock_fn=_fixed_clock)

    assert ctrl.execute(JobRequest(action=JobAction.AUDIT)).exit_code == EXIT_USAGE
    assert (
        ctrl.execute(
            JobRequest(action=JobAction.AUDIT, xml_paths=(str(tmp_path / "missing"),))
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert ctrl.execute(JobRequest(action=JobAction.RECON)).exit_code == EXIT_USAGE
    assert (
        ctrl.execute(JobRequest(action=JobAction.RECON, xml_paths=(str(tmp_path),))).exit_code
        == EXIT_USAGE
    )
    assert (
        ctrl.execute(
            JobRequest(
                action=JobAction.RECON,
                xml_paths=(str(tmp_path / "no_xml"),),
                excel_path=str(tmp_path / "x.xlsx"),
            )
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert (
        ctrl.execute(
            JobRequest(
                action=JobAction.RECON,
                xml_paths=(str(tmp_path),),
                excel_path=str(tmp_path / "no.xlsx"),
            )
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert ctrl.execute(JobRequest(action=JobAction.APPLY_REVIEW)).exit_code == EXIT_USAGE
    assert (
        ctrl.execute(
            JobRequest(action=JobAction.APPLY_REVIEW, report_xlsx=str(tmp_path / "r.xlsx"))
        ).exit_code
        == EXIT_USAGE
    )
    assert (
        ctrl.execute(
            JobRequest(
                action=JobAction.APPLY_REVIEW,
                report_xlsx=str(tmp_path / "missing.xlsx"),
                out_dir=str(tmp_path / "out"),
            )
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert ctrl.execute(JobRequest(action=JobAction.SHADOW)).exit_code == EXIT_USAGE

    # Mismatched state token fails cleanly.
    bad_report = tmp_path / "bad_report.xlsx"
    bad_report.write_bytes(b"not-an-xlsx")
    bad_state = tmp_path / RECON_STATE_FILENAME
    bad_state.write_text("{}", encoding="utf-8")
    res_bad_state = ctrl.execute(
        JobRequest(
            action=JobAction.APPLY_REVIEW,
            report_xlsx=str(bad_report),
            out_dir=str(tmp_path / "out2"),
        )
    )
    assert res_bad_state.ok is False
    assert res_bad_state.exit_code == EXIT_INPUT_ERROR
    assert "Traceback" not in res_bad_state.message_vi

    # PermissionError, ConfigurationError, and unexpected Exception map cleanly.
    def _raise_perm(_req: JobRequest) -> Any:
        raise PermissionError("locked")

    monkeypatch.setattr(ctrl, "_run_shadow", _raise_perm)
    res_perm = ctrl.execute(JobRequest(action=JobAction.SHADOW, out_dir=str(tmp_path)))
    assert res_perm.exit_code == EXIT_INPUT_ERROR
    assert "Excel" in res_perm.message_vi

    def _raise_cfg(_req: JobRequest) -> Any:
        raise ConfigurationError("bad config")

    monkeypatch.setattr(ctrl, "_run_shadow", _raise_cfg)
    res_cfg = ctrl.execute(JobRequest(action=JobAction.SHADOW, out_dir=str(tmp_path)))
    assert res_cfg.exit_code == EXIT_INPUT_ERROR
    assert "Traceback" not in res_cfg.message_vi

    def _raise_boom(_req: JobRequest) -> Any:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(ctrl, "_run_shadow", _raise_boom)
    res_boom = ctrl.execute(JobRequest(action=JobAction.SHADOW, out_dir=str(tmp_path)))
    assert res_boom.exit_code == EXIT_INTERNAL_ERROR
    assert "secret internal detail" not in res_boom.message_vi
    assert "Traceback" not in res_boom.message_vi


@pytest.mark.unit
def test_controller_submit_async_and_busy_guard(tmp_path: Path) -> None:
    """`submit()` runs on worker thread, emits progress+result events, and blocks overlap."""
    ctrl = UiController(clock_fn=_fixed_clock)
    req = JobRequest(action=JobAction.SHADOW, out_dir=str(tmp_path / "async_pair"), shadow_rows=6)
    assert ctrl.submit(req) is True
    assert ctrl.is_busy is True
    assert ctrl.submit(req) is False

    events: list[Any] = []
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        events.extend(ctrl.poll_events())
        if any(isinstance(ev, UiResultEvent) for ev in events):
            break
        time.sleep(0)

    assert any(isinstance(ev, UiProgressEvent) for ev in events)
    result_events = [ev for ev in events if isinstance(ev, UiResultEvent)]
    assert len(result_events) == 1
    assert result_events[0].result.ok is True
    assert ctrl.is_busy is False


@pytest.mark.unit
def test_run_job_file_and_cli_gui_job_file(tmp_path: Path) -> None:
    """`vninv gui --job-file` executes headless and preserves `job_result.json` on disk."""
    job_dir = tmp_path / "ipc"
    job_dir.mkdir()
    out_dir = tmp_path / "ipc_out"
    job_file = job_dir / "job_request.json"
    job_file.write_text(
        json.dumps(
            {
                "schema_version": JOB_SCHEMA_VERSION,
                "action": "shadow",
                "out_dir": str(out_dir),
                "shadow_rows": 6,
                "shadow_seed": 99,
            }
        ),
        encoding="utf-8-sig",
    )

    runner = CliRunner()
    res = runner.invoke(app, ["gui", "--job-file", str(job_file)])
    assert res.exit_code == EXIT_OK
    default_result = job_dir / "job_result.json"
    assert default_result.is_file()
    payload = json.loads(default_result.read_text(encoding="utf-8"))
    assert payload["ok"] is True
    assert payload["exit_code"] == EXIT_OK
    assert payload["action"] == "shadow"
    assert len(payload["output_paths"]) == 3

    # Custom --result-file with invalid job writes error result JSON and exits non-zero.
    bad_job = job_dir / "bad_job.json"
    bad_job.write_text('{"action": "nope"}', encoding="utf-8")
    custom_result = tmp_path / "custom_result.json"
    res_bad = runner.invoke(
        app, ["gui", "--job-file", str(bad_job), "--result-file", str(custom_result)]
    )
    assert res_bad.exit_code == EXIT_USAGE
    assert custom_result.is_file()
    bad_payload = json.loads(custom_result.read_text(encoding="utf-8"))
    assert bad_payload["ok"] is False
    assert bad_payload["exit_code"] == EXIT_USAGE

    # Commit 1 fallback when --job-file is omitted returns EXIT_USAGE cleanly.
    res_no_job = runner.invoke(app, ["gui"])
    assert res_no_job.exit_code == EXIT_USAGE

    # Confirm read_job_request succeeds on valid file without deleting it.
    assert read_job_request(job_file).shadow_seed == 99
