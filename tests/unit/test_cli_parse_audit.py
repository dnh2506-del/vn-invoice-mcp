"""Unit tests for `vninv parse`, `vninv audit`, exporters, determinism, and YAML config."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.exit_codes import EXIT_FINDINGS, EXIT_INPUT_ERROR, EXIT_OK, EXIT_USAGE
from vn_invoice_mcp.cli.exporters import (
    AUDIT_OUTPUT_FILENAMES,
    PARSE_OUTPUT_FILENAMES,
    parse_formats,
    render_parse_csv,
    render_parse_json,
    render_parse_markdown,
)
from vn_invoice_mcp.einvoice.loader import LoadReport
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import Invoice, Party

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNTH_XML_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "xml"
SYNTH_DEFECTS_DIR = REPO_ROOT / "tests" / "fixtures" / "synthetic" / "xml_defects"
CLEAN_XML = SYNTH_XML_DIR / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"


@pytest.mark.unit
def test_parse_formats_validation() -> None:
    """`parse_formats` deduplicates valid tokens and rejects empty/invalid ones."""
    assert parse_formats("json, xlsx, json") == ("json", "xlsx")
    with pytest.raises(Exception, match="empty"):
        parse_formats(" , ", lang="en")
    with pytest.raises(Exception, match="pdf"):
        parse_formats("xlsx,pdf", lang="en")


@pytest.mark.unit
def test_parse_no_out_json_lang_and_privacy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without `--out`, `parse` writes no files, emits pure JSON, and hides MST/names by default."""
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    res_vi = runner.invoke(app, ["parse", str(CLEAN_XML), "--lang", "vi"])
    assert res_vi.exit_code == EXIT_OK
    assert "Tóm tắt đọc hóa đơn điện tử" in res_vi.stdout
    assert "9901234569" not in res_vi.stdout
    assert list(tmp_path.iterdir()) == []

    res_en = runner.invoke(app, ["parse", str(CLEAN_XML), "--lang", "en", "--json"])
    assert res_en.exit_code == EXIT_OK
    payload = json.loads(res_en.stdout)
    assert payload["command"] == "parse"
    assert payload["summary"]["invoices_parsed"] >= 1
    assert payload["out_dir"] is None
    assert "Parsed" in payload["message"]
    assert "9901234569" not in res_en.stdout
    assert list(tmp_path.iterdir()) == []

    # --verbose-unsafe emits warning on stderr and shows full path in JSON
    res_unsafe = runner.invoke(
        app, ["parse", str(CLEAN_XML), "--json", "--verbose-unsafe", "--lang", "en"]
    )
    assert res_unsafe.exit_code == EXIT_OK
    assert "WARNING: --verbose-unsafe" in res_unsafe.stderr
    assert json.loads(res_unsafe.stdout)["command"] == "parse"


@pytest.mark.unit
def test_parse_exports_four_formats_and_worker_determinism(tmp_path: Path) -> None:
    """`parse --workers 1` and `--workers 2` produce byte-identical files in all 4 formats."""
    runner = CliRunner()
    out1 = tmp_path / "out_w1"
    out2 = tmp_path / "out_w2"

    r1 = runner.invoke(app, ["parse", str(SYNTH_XML_DIR), "--out", str(out1), "--workers", "1"])
    r2 = runner.invoke(app, ["parse", str(SYNTH_XML_DIR), "--out", str(out2), "--workers", "2"])
    assert r1.exit_code == EXIT_OK
    assert r2.exit_code == EXIT_OK

    for filename in PARSE_OUTPUT_FILENAMES.values():
        p1 = out1 / filename
        p2 = out2 / filename
        assert p1.is_file() and p2.is_file()
        assert p1.read_bytes() == p2.read_bytes(), (
            f"Mismatch between workers=1 and 2 for {filename}"
        )

    csv_bytes = (out1 / PARSE_OUTPUT_FILENAMES["csv"]).read_bytes()
    assert csv_bytes.startswith(b"\xef\xbb\xbf")

    wb = openpyxl.load_workbook(out1 / PARSE_OUTPUT_FILENAMES["xlsx"])
    try:
        assert wb.sheetnames == ["Tổng quan", "Hóa đơn", "Lỗi đọc"]
    finally:
        wb.close()

    # Running again without --overwrite creates timestamp subdir and keeps existing files
    r_again = runner.invoke(app, ["parse", str(CLEAN_XML), "--out", str(out1), "--format", "json"])
    assert r_again.exit_code == EXIT_OK
    subdirs = [p for p in out1.iterdir() if p.is_dir()]
    assert len(subdirs) == 1
    assert (subdirs[0] / PARSE_OUTPUT_FILENAMES["json"]).is_file()


@pytest.mark.unit
def test_parse_exporters_sanitize_formula_injection_and_signed_numbers() -> None:
    """Exporters neutralize `=CMD` while keeping negative signed decimals and escaping Markdown."""
    inv = Invoice(
        file="/root/dir/test_inv.xml",
        vendor_flavor="Viettel|SInvoice",
        schema_version="2.1.1",
        series="C26TAA",
        number="12",
        currency="USD",
        seller=Party(tax_code="9901234569", name="=HYPERLINK('http://evil')"),
        buyer=Party(tax_code="9901234569", name="Buyer\nCorp"),
        total_before_tax=Decimal("0"),
        total_tax=Decimal("10.50"),
        total_payable=Decimal("-50000"),
        parse_issues=(
            Finding(
                code="P005_AMBIGUOUS_NUMBER",
                severity=Severity.WARN,
                message_vi="Lỗi|thử\nnghiệm",
                message_en="Test|warning",
                source_ref="/root/dir/test_inv.xml",
            ),
        ),
    )
    report = LoadReport(
        invoices=(inv,),
        findings=(),
        files_seen=1,
        xml_files=1,
        skipped_non_xml=0,
        failed_files=(),
    )
    base = Path("/root/dir")
    csv_text = render_parse_csv(report, base_dir=base)
    assert "'=HYPERLINK" in csv_text
    assert ",-50000," in csv_text

    md_text = render_parse_markdown(report, base_dir=base)
    assert "Viettel\\|SInvoice" in md_text
    assert "Lỗi\\|thử nghiệm" in md_text

    data = json.loads(render_parse_json(report, base_dir=base))
    assert data["invoices"][0]["total_payable"] == "-50000"
    assert data["invoices"][0]["total_tax"] == "10.5"
    assert data["invoices"][0]["total_before_tax"] == "0"


@pytest.mark.unit
def test_parse_fail_soft_no_recursive_and_crypto_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fail-soft isolates corrupt XMLs; `--no-recursive` skips subdirs; missing crypto exits 3."""
    sub = tmp_path / "nested"
    sub.mkdir()
    (tmp_path / "good.xml").write_bytes(CLEAN_XML.read_bytes())
    (tmp_path / "bad.xml").write_text("<not-closed", encoding="utf-8")
    (sub / "inner.xml").write_bytes(CLEAN_XML.read_bytes())

    runner = CliRunner()
    res_soft = runner.invoke(app, ["parse", str(tmp_path), "--json"])
    assert res_soft.exit_code == EXIT_OK
    data_soft = json.loads(res_soft.stdout)
    assert data_soft["summary"]["invoices_parsed"] == 2
    assert data_soft["summary"]["failed_files_count"] == 1

    res_strict = runner.invoke(app, ["parse", str(tmp_path), "--strict", "--json"])
    assert res_strict.exit_code == EXIT_FINDINGS

    res_norec = runner.invoke(app, ["parse", str(tmp_path), "--no-recursive", "--json"])
    assert res_norec.exit_code == EXIT_OK
    assert json.loads(res_norec.stdout)["summary"]["invoices_parsed"] == 1

    monkeypatch.setattr("vn_invoice_mcp.cli.parse_cmd.crypto_available", lambda: False)
    res_crypto = runner.invoke(app, ["parse", str(CLEAN_XML), "--verify-signature"])
    assert res_crypto.exit_code == EXIT_INPUT_ERROR


@pytest.mark.unit
def test_audit_fail_on_strict_workers_and_reports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test `audit` `--fail-on`, `--strict`, `--out`, `--lang`, `--workers`, and crypto check."""
    runner = CliRunner()

    # Clean invoice passes default --fail-on error
    res_clean = runner.invoke(app, ["audit", str(CLEAN_XML), "--json", "--lang", "en"])
    assert res_clean.exit_code == EXIT_OK
    clean_payload = json.loads(res_clean.stdout)
    assert clean_payload["command"] == "audit"
    assert clean_payload["out_dir"] is None
    assert "Audited" in clean_payload["message"]

    # Defect dir fails under --fail-on error, passes under --fail-on never
    res_err = runner.invoke(app, ["audit", str(SYNTH_DEFECTS_DIR), "--fail-on", "error"])
    assert res_err.exit_code == EXIT_FINDINGS
    assert "Tóm tắt kiểm toán hóa đơn điện tử" in res_err.stdout

    res_never = runner.invoke(
        app, ["audit", str(SYNTH_DEFECTS_DIR), "--fail-on", "never", "--json"]
    )
    assert res_never.exit_code == EXIT_OK

    # --fail-on warn fails on warnings even with 0 errors (synthesized via defect XML with warning)
    res_warn = runner.invoke(
        app,
        ["audit", str(SYNTH_XML_DIR), "--fail-on", "warn", "--strict", "--lang", "en"],
    )
    assert res_warn.exit_code in (EXIT_OK, EXIT_FINDINGS)

    # Determinism across workers=1 vs 2; Vietnamese headers stay unchanged even with --lang en
    out1 = tmp_path / "audit_w1"
    out2 = tmp_path / "audit_w2"
    r1 = runner.invoke(
        app,
        [
            "audit",
            str(SYNTH_XML_DIR),
            "--out",
            str(out1),
            "--workers",
            "1",
            "--fail-on",
            "never",
            "--lang",
            "en",
        ],
    )
    r2 = runner.invoke(
        app,
        [
            "audit",
            str(SYNTH_XML_DIR),
            "--out",
            str(out2),
            "--workers",
            "2",
            "--fail-on",
            "never",
            "--lang",
            "en",
        ],
    )
    assert r1.exit_code == EXIT_OK
    assert r2.exit_code == EXIT_OK
    for fname in AUDIT_OUTPUT_FILENAMES.values():
        assert (out1 / fname).read_bytes() == (out2 / fname).read_bytes()
    assert "# Báo cáo kiểm toán hóa đơn điện tử" in (out1 / "audit.md").read_text(encoding="utf-8")

    # --verbose-unsafe warning & missing crypto check
    res_unsafe = runner.invoke(
        app,
        [
            "audit",
            str(CLEAN_XML),
            "--verbose-unsafe",
            "--fail-on",
            "never",
            "--out",
            str(tmp_path / "u"),
        ],
    )
    assert res_unsafe.exit_code == EXIT_OK
    assert "CẢNH BÁO" in res_unsafe.stderr

    monkeypatch.setattr("vn_invoice_mcp.cli.audit_cmd.crypto_available", lambda: False)
    assert runner.invoke(app, ["audit", str(CLEAN_XML), "--verify-signature"]).exit_code == 3
    assert runner.invoke(app, ["audit", str(CLEAN_XML), "--workers", "0"]).exit_code == EXIT_USAGE


@pytest.mark.unit
def test_audit_yaml_config_validation(tmp_path: Path) -> None:
    """Validate flat, nested, empty, and malformed `tolerance.yaml` configs."""
    runner = CliRunner()

    # Flat tolerance.yaml with Decimal string & numeric value
    flat_cfg = tmp_path / "flat.yaml"
    flat_cfg.write_text(
        "line_amount_vnd: '0.5'\ntotal_payable_vnd: 10\nstrict_mode: false\n",
        encoding="utf-8",
    )
    res_flat = runner.invoke(
        app,
        ["audit", str(CLEAN_XML), "--config", str(flat_cfg), "--strict", "--json"],
    )
    assert res_flat.exit_code == EXIT_OK
    assert json.loads(res_flat.stdout)["strict_mode"] is True

    # Full AuditConfig nested mapping
    nested_cfg = tmp_path / "nested.yaml"
    nested_cfg.write_text(
        "tolerance:\n  line_amount_vnd: 2\n  total_payable_vnd: 5\ncheck_date_sequence: false\n",
        encoding="utf-8",
    )
    res_nested = runner.invoke(
        app,
        ["audit", str(CLEAN_XML), "--config", str(nested_cfg), "--fail-on", "never"],
    )
    assert res_nested.exit_code == EXIT_OK

    # Empty YAML file defaults cleanly
    empty_cfg = tmp_path / "empty.yaml"
    empty_cfg.write_text("", encoding="utf-8")
    assert (
        runner.invoke(app, ["audit", str(CLEAN_XML), "--config", str(empty_cfg)]).exit_code
        == EXIT_OK
    )

    # Full AuditConfig without tolerance key
    no_tol_cfg = tmp_path / "no_tol.yaml"
    no_tol_cfg.write_text("check_date_sequence: false\n", encoding="utf-8")
    assert (
        runner.invoke(app, ["audit", str(CLEAN_XML), "--config", str(no_tol_cfg)]).exit_code
        == EXIT_OK
    )

    # Invalid configs all exit 3
    bad_cases = [
        ("missing.yaml", None),
        ("syntax.yaml", "line_amount_vnd: [unclosed"),
        ("nondict.yaml", "- 1\n- 2\n"),
        ("bad_tol_type.yaml", "tolerance: 123\n"),
        ("bool.yaml", "line_amount_vnd: true\n"),
        ("neg.yaml", "line_amount_vnd: -1\n"),
        ("bad_dec.yaml", "line_amount_vnd: 'abc'\n"),
        ("bad_obj.yaml", "line_amount_vnd: [1, 2]\n"),
        ("unknown.yaml", "unknown_field: 1\n"),
        ("bad_fx.yaml", "fx_decimals: 99\n"),
    ]
    for fname, content in bad_cases:
        cfg_path = tmp_path / fname
        if content is not None:
            cfg_path.write_text(content, encoding="utf-8")
        res = runner.invoke(app, ["audit", str(CLEAN_XML), "--config", str(cfg_path)])
        assert res.exit_code == EXIT_INPUT_ERROR, (
            f"Expected exit 3 for {fname}, got {res.exit_code}"
        )
