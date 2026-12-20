"""Unit tests for `recon_state.py`, `vninv recon`, `apply-review`, and `vninv profile inspect`."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import (
    EXIT_INPUT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    CliInputError,
)
from vn_invoice_mcp.cli.recon_cmd import load_recon_config_yaml, run_apply_review, run_recon
from vn_invoice_mcp.cli.recon_state import (
    RECON_STATE_FILENAME,
    RECON_STATE_SCHEMA_VERSION,
    deserialize_recon_state,
    read_recon_state,
    serialize_recon_state,
    write_recon_state,
)
from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models.recon import ReconConfig, Row
from vn_invoice_mcp.recon.engine import reconcile_rows
from vn_invoice_mcp.recon.profiles import load_profile
from vn_invoice_mcp.shadow.gen_excel import generate_recon_pair
from vn_invoice_mcp.shadow.manifest import sha256_file

REPO_ROOT = Path(__file__).resolve().parents[2]
EXCEL_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel"
MONTHLY_XLSX = EXCEL_FIXTURES / "01_monthly_sheet_clean.xlsx"
AIRLINE_CSV = EXCEL_FIXTURES / "03_airline_statement_utf8sig.csv"


@pytest.mark.unit
def test_recon_state_roundtrip_determinism_and_fail_closed(tmp_path: Path) -> None:
    """Round-trip preserves `ReconResult` exactly, has zero timestamp, and fails closed."""
    d = date(2026, 9, 1)
    ra = Row(
        source_id="a",
        ref="a#1",
        name="Alpha Co",
        keys={"tax_code": make_synthetic_mst("8101"), "invoice_no": "1"},
        row_date=d,
        amount=Decimal("1000000.50"),
    )
    rb = ra.model_copy(update={"source_id": "b", "ref": "b#1", "amount": Decimal("1001000.50")})
    res = reconcile_rows([ra], [rb])

    s1 = serialize_recon_state(res)
    s2 = serialize_recon_state(res)
    assert s1 == s2
    assert "created_at" not in s1
    assert "generated_at" not in s1

    restored = deserialize_recon_state(s1)
    assert restored.state_token == res.input_hash
    assert restored.recon_result == res

    state_path = tmp_path / RECON_STATE_FILENAME
    write_recon_state(res, state_path)
    assert read_recon_state(state_path).recon_result == res

    with pytest.raises(CliInputError):
        read_recon_state(tmp_path / "missing_state.json")

    bad_payloads = [
        "{bad json",
        "[]",
        json.dumps({"schema_version": "unknown-v99", "state_token": "abc", "recon_result": {}}),
        json.dumps({"schema_version": RECON_STATE_SCHEMA_VERSION, "state_token": ""}),
        json.dumps(
            {
                "schema_version": RECON_STATE_SCHEMA_VERSION,
                "state_token": "abc",
                "recon_result": [],
            }
        ),
        json.dumps(
            {
                "schema_version": RECON_STATE_SCHEMA_VERSION,
                "state_token": "abc",
                "recon_result": {"unknown_field": 1},
            }
        ),
        json.dumps(
            {
                "schema_version": RECON_STATE_SCHEMA_VERSION,
                "state_token": "0" * 64,
                "recon_result": res.model_dump(mode="json"),
            }
        ),
    ]
    for raw in bad_payloads:
        with pytest.raises(CliInputError):
            deserialize_recon_state(raw, lang="en")


@pytest.mark.unit
def test_recon_config_yaml_validation(tmp_path: Path) -> None:
    """Validate flat & nested `ReconConfig` YAML loading with zero `float`."""
    valid_cfg = tmp_path / "recon.yaml"
    valid_cfg.write_text(
        "tol_green_vnd: 0\n"
        "tol_yellow_vnd: '5000'\n"
        "date_tol_days: 3\n"
        "weights_with_key:\n"
        "  key: '0.50'\n"
        "  amount: '0.30'\n"
        "  date: '0.10'\n"
        "  name: '0.10'\n",
        encoding="utf-8",
    )
    loaded = load_recon_config_yaml(valid_cfg, lang="en")
    assert loaded.tol_yellow_vnd == Decimal("5000")
    assert loaded.weights_with_key.key == Decimal("0.50")

    empty_cfg = tmp_path / "empty.yaml"
    empty_cfg.write_text("", encoding="utf-8")
    assert load_recon_config_yaml(empty_cfg, lang="vi") == ReconConfig()

    bad_cases = [
        ("missing.yaml", None),
        ("syntax.yaml", "tol_yellow_vnd: [bad"),
        ("nondict.yaml", "- 1\n"),
        ("bad_weight_type.yaml", "weights_with_key: 123\n"),
        ("bool.yaml", "tol_green_vnd: true\n"),
        ("bad_dec.yaml", "tol_green_vnd: 'xyz'\n"),
        ("bad_type.yaml", "tol_green_vnd: [1, 2]\n"),
        ("unknown.yaml", "unknown_param: 1\n"),
    ]
    for name, content in bad_cases:
        p = tmp_path / name
        if content is not None:
            p.write_text(content, encoding="utf-8")
        with pytest.raises(CliInputError):
            load_recon_config_yaml(p, lang="en")


@pytest.mark.unit
def test_cli_recon_review_roundtrip_shared_clock_and_errors(tmp_path: Path) -> None:
    """E2E CLI test: recon -> edit dropdown & Save (new SHA) -> apply-review + error branches."""
    pair = generate_recon_pair(tmp_path / "pair", rows=12, seed=77)
    runner = CliRunner()

    # Help outputs contain Vietnamese diacritics
    for h_args in (["recon", "--help"], ["recon", "apply-review", "--help"]):
        r_help = runner.invoke(app, h_args)
        assert r_help.exit_code == EXIT_OK
        assert any(ch in r_help.stdout for ch in ("Đ", "đ", "ệ", "ă", "ơ", "ư"))

    # Missing --a/--b or --review-sheet without --out -> exit 2
    assert runner.invoke(app, ["recon"]).exit_code == EXIT_USAGE
    assert runner.invoke(app, ["recon", "--a", str(pair.xml_dir)]).exit_code == EXIT_USAGE
    assert (
        runner.invoke(
            app,
            ["recon", "--a", str(pair.xml_dir), "--b", str(pair.excel_path), "--review-sheet"],
        ).exit_code
        == EXIT_USAGE
    )

    # No --out: pure JSON output without creating files
    r_noout = runner.invoke(
        app,
        [
            "recon",
            "--a",
            str(pair.xml_dir),
            "--b",
            str(pair.excel_path),
            "--json",
            "--lang",
            "en",
        ],
    )
    assert r_noout.exit_code == EXIT_OK
    payload = json.loads(r_noout.stdout)
    assert payload["command"] == "recon"
    assert payload["summary"]["green_count"] == pair.expected_green
    assert payload["summary"]["yellow_count"] == pair.expected_yellow
    assert payload["summary"]["red_count"] == pair.expected_red
    assert payload["out_dir"] is None

    # --format xlsx --review-sheet (NO json in --format) writes recon_state.json next to xlsx!
    out_base = tmp_path / "out_recon"
    r_rev = runner.invoke(
        app,
        [
            "recon",
            "--a",
            str(pair.xml_dir),
            "--b",
            str(pair.excel_path),
            "--out",
            str(out_base),
            "--format",
            "xlsx",
            "--review-sheet",
            "--deterministic",
            "--verbose-unsafe",
            "--lang",
            "vi",
        ],
    )
    assert r_rev.exit_code == EXIT_OK
    assert "CẢNH BÁO" in r_rev.stderr
    xlsx_path = out_base / "recon_report.xlsx"
    state_path = out_base / RECON_STATE_FILENAME
    assert xlsx_path.is_file()
    assert state_path.is_file()

    # Check Nhật ký has basename-only source logs (no absolute path to pair.xml_dir)
    wb_check = openpyxl.load_workbook(xlsx_path)
    try:
        assert wb_check["Tổng hợp"]["B4"].value == "N/A (deterministic)"
        log_dump = "\n".join(
            str(wb_check["Nhật ký"].cell(row=r, column=c).value or "")
            for r in range(1, wb_check["Nhật ký"].max_row + 1)
            for c in range(1, 6)
        )
        assert str(tmp_path) not in log_dump
        assert "accounting.xlsx" in log_dump
    finally:
        wb_check.close()

    # Re-run WITHOUT --overwrite using shared fixed clock_fn -> subdir timestamp AND B4 match!
    fixed_dt = datetime(2026, 12, 21, 14, 22, 33)
    _, resolved_sub, written_sub, state_sub = run_recon(
        source_a=str(pair.xml_dir),
        source_b=str(pair.excel_path),
        profile_a=None,
        profile_b=None,
        out=out_base,
        formats=("xlsx",),
        config_path=None,
        review_sheet=True,
        deterministic=False,
        overwrite=False,
        lang="vi",
        json_output=True,
        verbose_unsafe=False,
        clock_fn=lambda: fixed_dt,
    )
    assert resolved_sub == out_base / "20261221_142233"
    assert state_sub == resolved_sub / RECON_STATE_FILENAME
    assert state_sub.is_file()
    wb_sub = openpyxl.load_workbook(written_sub["xlsx"])
    try:
        assert wb_sub["Tổng hợp"]["B4"].value == "2026-12-21 14:22:33"
    finally:
        wb_sub.close()

    # Modify dropdown on Vàng sheet & Save (changing .xlsx SHA-256) -> apply-review SUCCEEDS!
    sha_before = sha256_file(xlsx_path)
    wb_edit = openpyxl.load_workbook(xlsx_path)
    try:
        ws_y = wb_edit["Vàng"]
        assert ws_y.max_row >= 2
        ws_y.cell(row=2, column=27, value="Chấp nhận")
        ws_y.cell(row=2, column=29, value="CLI approved")
        wb_edit.save(xlsx_path)
    finally:
        wb_edit.close()
    sha_after = sha256_file(xlsx_path)
    assert sha_before != sha_after

    applied_out = tmp_path / "applied"
    r_apply = runner.invoke(
        app,
        [
            "recon",
            "apply-review",
            str(xlsx_path),
            "--out",
            str(applied_out),
            "--deterministic",
            "--json",
            "--lang",
            "en",
        ],
    )
    assert r_apply.exit_code == EXIT_OK
    applied_data = json.loads(r_apply.stdout)
    assert applied_data["summary"]["green_count"] == pair.expected_green + 1
    assert applied_data["summary"]["yellow_count"] == pair.expected_yellow - 1

    # Also exercise run_apply_review with non-deterministic shared clock & missing report
    _, resolved_ap, written_ap = run_apply_review(
        report_xlsx=xlsx_path,
        out=applied_out,
        state_file=state_path,
        formats=("xlsx",),
        deterministic=False,
        overwrite=False,
        lang="vi",
        json_output=False,
        verbose_unsafe=False,
        clock_fn=lambda: fixed_dt,
    )
    assert resolved_ap == applied_out / "20261221_142233"
    wb_ap = openpyxl.load_workbook(written_ap["xlsx"])
    try:
        assert wb_ap["Tổng hợp"]["B4"].value == "2026-12-21 14:22:33"
    finally:
        wb_ap.close()

    # Mismatched state_token (different recon session) -> exit 3
    pair_other = generate_recon_pair(tmp_path / "pair_other", rows=6, seed=99)
    other_out = tmp_path / "other_out"
    assert (
        runner.invoke(
            app,
            [
                "recon",
                "--a",
                str(pair_other.xml_dir),
                "--b",
                str(pair_other.excel_path),
                "--out",
                str(other_out),
                "--format",
                "xlsx",
                "--review-sheet",
            ],
        ).exit_code
        == EXIT_OK
    )
    r_mismatch = runner.invoke(
        app,
        [
            "recon",
            "apply-review",
            str(xlsx_path),
            "--state",
            str(other_out / RECON_STATE_FILENAME),
            "--out",
            str(tmp_path / "bad_apply"),
        ],
    )
    assert r_mismatch.exit_code == EXIT_INPUT_ERROR

    # Missing report.xlsx -> exit 3
    assert (
        runner.invoke(
            app,
            [
                "recon",
                "apply-review",
                str(tmp_path / "nope.xlsx"),
                "--out",
                str(tmp_path / "bad_apply2"),
            ],
        ).exit_code
        == EXIT_INPUT_ERROR
    )


@pytest.mark.unit
def test_cli_profile_inspect_excel_csv_and_write(tmp_path: Path) -> None:
    """Test `vninv profile`, `profile inspect` on Excel/CSV, `--write-profile`, and overwrite."""
    runner = CliRunner()

    r_bare = runner.invoke(app, ["profile"])
    assert r_bare.exit_code == EXIT_OK
    r_help = runner.invoke(app, ["profile", "inspect", "--help"])
    assert r_help.exit_code == EXIT_OK
    assert any(ch in r_help.stdout for ch in ("Đ", "đ", "ệ", "ă", "ơ", "ư"))

    r_xls = runner.invoke(app, ["profile", "inspect", str(MONTHLY_XLSX), "--lang", "vi"])
    assert r_xls.exit_code == EXIT_OK
    assert "Tóm tắt kiểm tra bố cục bảng tính" in r_xls.stdout

    yaml_out = tmp_path / "suggested.yaml"
    r_csv = runner.invoke(
        app,
        [
            "profile",
            "inspect",
            str(AIRLINE_CSV),
            "--write-profile",
            str(yaml_out),
            "--json",
            "--lang",
            "en",
            "--verbose-unsafe",
        ],
    )
    assert r_csv.exit_code == EXIT_OK
    assert "WARNING: --verbose-unsafe" in r_csv.stderr
    info = json.loads(r_csv.stdout)
    assert info["command"] == "profile inspect"
    assert len(info["mapped_columns"]) > 0
    assert yaml_out.is_file()
    loaded_prof = load_profile(yaml_out)
    assert loaded_prof.columns

    # Without --overwrite -> exit 3; with --overwrite -> exit 0
    assert (
        runner.invoke(
            app,
            ["profile", "inspect", str(AIRLINE_CSV), "--write-profile", str(yaml_out)],
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert (
        runner.invoke(
            app,
            [
                "profile",
                "inspect",
                str(AIRLINE_CSV),
                "--write-profile",
                str(yaml_out),
                "--overwrite",
            ],
        ).exit_code
        == EXIT_OK
    )

    # Missing file -> exit 3
    assert (
        runner.invoke(app, ["profile", "inspect", str(tmp_path / "missing.xlsx")]).exit_code
        == EXIT_INPUT_ERROR
    )
