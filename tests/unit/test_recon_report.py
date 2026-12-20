"""Unit tests for recon/report_xlsx.py: live formulas, XML DataValidation, 4 formats, review."""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from openpyxl.utils import column_index_from_string

from vn_invoice_mcp.core.errors import ConfigurationError
from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.models import (
    Finding,
    Invoice,
    MatchTier,
    Party,
    ReasonCode,
    ReconConfig,
    RelatedInvoice,
    RelatedInvoiceKind,
    Row,
    Severity,
)
from vn_invoice_mcp.recon.engine import reconcile_invoices_and_rows, reconcile_rows
from vn_invoice_mcp.recon.explain_diff import explain_diff
from vn_invoice_mcp.recon.report_xlsx import (
    apply_review,
    build_recon_workbook,
    load_recon_json,
    q,
    read_recon_json,
    render_recon_csv,
    render_recon_json,
    render_recon_markdown,
    write_recon_reports,
    write_recon_xlsx,
)
from vn_invoice_mcp.recon.row_ids import build_row_id_map, resolve_match_ids

_CELL_REF_RE = re.compile(r"^(?:'([^']+)'!)?\$?([A-Z]+)\$?(\d+)$")
_RANGE_RE = re.compile(r"^(?:'([^']+)'!)?\$?([A-Z]+)\$?(\d+):\$?([A-Z]+)\$?(\d+)$")


def _dec_val(raw: Any) -> Decimal:
    if raw is None or raw == "":
        return Decimal("0")
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, (int,)):
        return Decimal(raw)
    return Decimal(str(raw))


def _iter_range_values(wb: openpyxl.Workbook, ref: str, current_sheet: str) -> list[Any]:
    m = _RANGE_RE.fullmatch(ref.strip())
    assert m is not None, f"Unsupported range ref: {ref}"
    sheet_name = m.group(1) or current_sheet
    c1 = column_index_from_string(m.group(2))
    r1 = int(m.group(3))
    c2 = column_index_from_string(m.group(4))
    r2 = int(m.group(5))
    assert r2 >= r1 and c2 >= c1, f"Reversed Excel range detected: {ref}"
    ws = wb[sheet_name]
    vals: list[Any] = []
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            vals.append(ws.cell(row=r, column=c).value)
    return vals


def _eval_formula(wb: openpyxl.Workbook, sheet_name: str, expr: str) -> Decimal:
    """Minimal deterministic evaluator for SUM / COUNTIFS / SUMIFS / IF / cell refs."""
    s = expr.strip()
    if s.startswith("="):
        s = s[1:].strip()

    if s.startswith("COUNTIFS(") and s.endswith(")"):
        args = [a.strip() for a in s[9:-1].split(",")]
        crit_vals = _iter_range_values(wb, args[0], sheet_name)
        crit = args[1].strip('"')
        return Decimal(sum(1 for v in crit_vals if str(v or "") == crit))

    if s.startswith("SUMIFS(") and s.endswith(")"):
        args = [a.strip() for a in s[7:-1].split(",")]
        sum_vals = _iter_range_values(wb, args[0], sheet_name)
        crit_vals = _iter_range_values(wb, args[1], sheet_name)
        crit = args[2].strip('"')
        total = Decimal("0")
        for sv, cv in zip(sum_vals, crit_vals, strict=True):
            if str(cv or "") == crit:
                total += _dec_val(sv)
        return total

    if s.startswith("SUM(") and s.endswith(")"):
        inner = s[4:-1].strip()
        vals = _iter_range_values(wb, inner, sheet_name)
        total = Decimal("0")
        for v in vals:
            if isinstance(v, str) and v.startswith("="):
                total += _eval_formula(wb, sheet_name, v)
            else:
                total += _dec_val(v)
        return total

    if s.startswith("IF(") and s.endswith(")"):
        args = [a.strip() for a in s[3:-1].split(",")]
        cond, t_expr, f_expr = args
        lhs_s, rhs_s = cond.split("=")
        lhs_v = _eval_formula(wb, sheet_name, lhs_s.strip())
        rhs_v = _dec_val(rhs_s.strip())
        return _eval_formula(wb, sheet_name, t_expr if lhs_v == rhs_v else f_expr)

    if "/" in s:
        num_s, den_s = s.split("/", 1)
        den = _eval_formula(wb, sheet_name, den_s.strip())
        assert den != 0, f"Division by zero in formula: {expr}"
        return _eval_formula(wb, sheet_name, num_s.strip()) / den

    cm = _CELL_REF_RE.fullmatch(s)
    if cm is not None:
        ws = wb[cm.group(1) or sheet_name]
        val = ws.cell(row=int(cm.group(3)), column=column_index_from_string(cm.group(2))).value
        if isinstance(val, str) and val.startswith("="):
            return _eval_formula(wb, cm.group(1) or sheet_name, val)
        return _dec_val(val)

    return _dec_val(s)


@pytest.mark.unit
def test_q_helper_quotes_sheet_names() -> None:
    assert q("Xanh") == "'Xanh'"
    assert q("Nhật ký") == "'Nhật ký'"
    assert q("O'Brien") == "'O''Brien'"


@pytest.mark.unit
def test_live_excel_formulas_rich_and_zero_row_sheets(tmp_path: Path) -> None:
    """Live COUNTIFS/SUMIFS/IF formulas match explain_diff exactly on rich & 0-row workbooks."""
    d = date(2026, 7, 15)
    mst1 = make_synthetic_mst("3001")
    mst2 = make_synthetic_mst("3002")
    mst3 = make_synthetic_mst("3003")

    rows_a = [
        Row(
            source_id="a",
            ref="a#green",
            name="Công ty TNHH Xanh",
            keys={"tax_code": mst1, "invoice_no": "1", "series": "C26TAA"},
            row_date=d,
            amount=Decimal("1000000"),
        ),
        Row(
            source_id="a",
            ref="a#yellow",
            name="Công ty TNHH Vàng",
            keys={"tax_code": mst2, "invoice_no": "2", "series": "C26TAA"},
            row_date=d,
            amount=Decimal("2001500"),
        ),
        Row(
            source_id="a",
            ref="a#g1",
            name="Công ty TNHH Nhóm",
            keys={"tax_code": mst3},
            row_date=d,
            amount=Decimal("500000"),
            group_id="g1",
        ),
        Row(
            source_id="a",
            ref="a#g2",
            name="Công ty TNHH Nhóm",
            keys={"tax_code": mst3},
            row_date=d,
            amount=Decimal("700000"),
            group_id="g1",
        ),
        Row(
            source_id="a",
            ref="a#fx",
            name="Unconverted FX Co",
            keys={"tax_code": make_synthetic_mst("3004")},
            row_date=d,
            amount=Decimal("50"),
            currency="USD",
        ),
    ]
    rows_b = [
        rows_a[0].model_copy(update={"source_id": "b", "ref": "b#green"}),
        rows_a[1].model_copy(
            update={"source_id": "b", "ref": "b#yellow", "amount": Decimal("2000000")}
        ),
        Row(
            source_id="b",
            ref="b#g1",
            name="Công ty TNHH Nhóm",
            keys={"tax_code": mst3},
            row_date=d,
            amount=Decimal("1200000"),
            group_id="gb1",
        ),
        Row(
            source_id="b",
            ref="b#only",
            name='=HYPERLINK("http://evil.example")',
            keys={"tax_code": make_synthetic_mst("3005")},
            row_date=date(2025, 1, 1),
            amount=Decimal("-50000"),
        ),
    ]
    res = reconcile_rows(rows_a, rows_b)
    diff = explain_diff(res)
    xlsx_path = write_recon_xlsx(
        res,
        tmp_path / "rich.xlsx",
        diff=diff,
        review_sheet=True,
        audit_findings=(
            Finding(
                code="A019",
                severity=Severity.WARN,
                message_vi="Cảnh báo chuỗi",
                message_en="Chain warning",
                source_ref="inv.xml",
            ),
        ),
        generated_at="2026-12-20T00:00:00Z",
    )

    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        assert wb.calculation.fullCalcOnLoad is True
        assert wb.sheetnames == ["Tổng hợp", "Xanh", "Vàng", "Đỏ", "Audit hóa đơn", "Nhật ký"]

        ws_sum = wb["Tổng hợp"]
        eval_total_a = _eval_formula(wb, "Tổng hợp", str(ws_sum["C11"].value))
        eval_total_b = _eval_formula(wb, "Tổng hợp", str(ws_sum["D11"].value))
        eval_total_d = _eval_formula(wb, "Tổng hợp", str(ws_sum["E11"].value))
        assert eval_total_a == diff.total_a
        assert eval_total_b == diff.total_b
        assert eval_total_d == diff.total_diff

        # Match rate formula evaluates cleanly without division by zero
        eval_rate = _eval_formula(wb, "Tổng hợp", str(ws_sum["B12"].value))
        eval_green_cnt = _eval_formula(wb, "Tổng hợp", str(ws_sum["B8"].value))
        eval_all_cnt = _eval_formula(wb, "Tổng hợp", str(ws_sum["B11"].value))
        assert eval_rate == eval_green_cnt / eval_all_cnt

        # Check formula injection sanitized on Đỏ sheet and no hyperlink created
        ws_red = wb["Đỏ"]
        found_sanitized = False
        for row_idx in range(2, ws_red.max_row + 1):
            cell_b = ws_red.cell(row=row_idx, column=8)
            if isinstance(cell_b.value, str) and "HYPERLINK" in cell_b.value:
                assert cell_b.value.startswith("'=")
                assert cell_b.hyperlink is None
                found_sanitized = True
        assert found_sanitized is True

        # Nhật ký column Z hidden & auto_filter bounded to A..E
        ws_log = wb["Nhật ký"]
        assert ws_log.column_dimensions["Z"].hidden is True
        assert ws_log.auto_filter.ref is not None
        assert ws_log.auto_filter.ref.startswith("A1:E")
    finally:
        wb.close()

    # Inspect raw XML inside .xlsx for DataValidation formula1 (no leading '=')
    with zipfile.ZipFile(xlsx_path, "r") as zf:
        yellow_xml = zf.read("xl/worksheets/sheet3.xml").decode("utf-8")
    root = ET.fromstring(yellow_xml)
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    dvs = root.findall(".//m:dataValidation", ns)
    assert len(dvs) == 1
    formula1_el = dvs[0].find("m:formula1", ns)
    assert formula1_el is not None
    assert formula1_el.text == "'Nhật ký'!$Z$2:$Z$4"
    assert not (formula1_el.text or "").startswith("=")
    sqref = dvs[0].attrib.get("sqref", "")
    assert sqref == "AA2" or sqref.startswith("AA2:")

    # Zero-row color sheets produce literal 0 (no reversed ranges, no #DIV/0!, no DataValidation)
    empty_res = reconcile_rows([], [])
    empty_xlsx = write_recon_xlsx(empty_res, tmp_path / "empty.xlsx", review_sheet=True)
    wb_e = openpyxl.load_workbook(empty_xlsx, data_only=False)
    try:
        ws_se = wb_e["Tổng hợp"]
        for r_idx in (8, 9, 10):
            for col_i in (2, 3, 4, 5):
                assert ws_se.cell(row=r_idx, column=col_i).value == 0
        assert _eval_formula(wb_e, "Tổng hợp", str(ws_se["B12"].value)) == Decimal("0")
        assert len(wb_e["Vàng"].data_validations.dataValidation) == 0
    finally:
        wb_e.close()


@pytest.mark.unit
def test_recon_json_roundtrip_markdown_escape_and_csv_bom(tmp_path: Path) -> None:
    """JSON is unsanitized & round-trips ReconResult; MD escapes |; CSV has BOM & keeps -50000."""
    d = date(2026, 7, 15)
    ra = Row(
        source_id="a",
        ref="a#1",
        name="=SUM(1,2)|Dòng\nHai",
        keys={"tax_code": make_synthetic_mst("4001")},
        row_date=d,
        amount=Decimal("-50000"),
    )
    res = reconcile_rows([ra], [])

    raw_json = render_recon_json(res, generated_at="2026-12-20T00:00:00Z")
    assert "=SUM(1,2)|Dòng\\nHai" in raw_json  # NOT prefixed with apostrophe
    restored = load_recon_json(raw_json)
    assert restored == res

    md = render_recon_markdown(res, generated_at="2026-12-20T00:00:00Z")
    assert "\\|" in md
    assert "Dòng Hai" in md

    csv_text = render_recon_csv(res)
    parsed_rows = list(csv.reader(io.StringIO(csv_text)))
    assert parsed_rows[1][9] == "-50000"  # pure signed negative preserved (D013)
    assert parsed_rows[1][7].startswith("'=")  # formula injection neutralized

    written = write_recon_reports(res, tmp_path / "out")
    assert set(written.keys()) == {"xlsx", "json", "md", "csv"}
    assert written["csv"].read_bytes().startswith(b"\xef\xbb\xbf")  # UTF-8 BOM
    assert read_recon_json(written["json"]) == res

    with pytest.raises(ConfigurationError):
        write_recon_reports(res, tmp_path / "bad", formats=("pdf",))
    with pytest.raises(ConfigurationError):
        load_recon_json("{bad json")
    with pytest.raises(ConfigurationError):
        load_recon_json("[]")
    with pytest.raises(ConfigurationError):
        load_recon_json('{"recon_result": {"unknown": 1}}')


def _edit_yellow_decisions(
    xlsx_path: Path,
    edits_by_match_id: dict[str, tuple[str, str, str]],
    *,
    extra_rows: list[tuple[str, str, str, str]] = (),
    tamper_hash: bool = False,
) -> None:
    wb = openpyxl.load_workbook(xlsx_path, data_only=False)
    try:
        if tamper_hash:
            wb["Tổng hợp"]["B3"] = "0" * 64
        ws_y = wb["Vàng"]
        for r_idx in range(2, ws_y.max_row + 1):
            mid = str(ws_y.cell(row=r_idx, column=1).value or "").strip()
            if mid in edits_by_match_id:
                dec, ref_fix, note = edits_by_match_id[mid]
                ws_y.cell(row=r_idx, column=27, value=dec)
                ws_y.cell(row=r_idx, column=28, value=ref_fix)
                ws_y.cell(row=r_idx, column=29, value=note)
        for mid, dec, ref_fix, note in extra_rows:
            r_new = ws_y.max_row + 1
            ws_y.cell(row=r_new, column=1, value=mid)
            ws_y.cell(row=r_new, column=27, value=dec)
            ws_y.cell(row=r_new, column=28, value=ref_fix)
            ws_y.cell(row=r_new, column=29, value=note)
        wb.save(xlsx_path)
    finally:
        wb.close()


@pytest.mark.unit
def test_apply_review_hash_accept_reject_blank_and_errors(tmp_path: Path) -> None:
    """Test SHA-256 rejection, Chấp nhận, Từ chối (1-1 & G-), blank idempotence, bad codes."""
    d = date(2026, 7, 15)
    mst1 = make_synthetic_mst("5001")
    mst2 = make_synthetic_mst("5002")
    ra1 = Row(
        source_id="a",
        ref="a#1",
        name="Alpha Co",
        keys={"tax_code": mst1, "invoice_no": "1"},
        row_date=d,
        amount=Decimal("1000000"),
    )
    rb1 = ra1.model_copy(update={"source_id": "b", "ref": "b#1", "amount": Decimal("1002000")})
    ra2 = Row(
        source_id="a",
        ref="a#2",
        name="Beta Co",
        keys={"tax_code": mst2, "invoice_no": "2"},
        row_date=d,
        amount=Decimal("2000000"),
    )
    rb2 = ra2.model_copy(update={"source_id": "b", "ref": "b#2", "amount": Decimal("2001000")})
    res = reconcile_rows([ra1, ra2], [rb1, rb2])
    assert res.summary.yellow_count == 2
    row_mids, _ = resolve_match_ids(res)
    mid1, mid2 = row_mids[0], row_mids[1]

    # 1. Corrupt / missing file -> RV05
    bad_file = tmp_path / "missing.xlsx"
    r_miss = apply_review(res, bad_file)
    assert any(f.code == "RV05_REVIEW_FILE_INVALID" for f in r_miss.findings)

    # 2. Tampered hash -> RV01 (refuses entire file)
    p_hash = write_recon_xlsx(res, tmp_path / "hash.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_hash, {mid1: ("Chấp nhận", "", "ok")}, tamper_hash=True)
    r_hash = apply_review(res, p_hash)
    assert any(f.code == "RV01_REVIEW_HASH_MISMATCH" for f in r_hash.findings)
    assert r_hash.summary.yellow_count == 2

    # 3. Accept ("chap nhan ") and Reject ("tu choi") cleanly
    p_mix = write_recon_xlsx(res, tmp_path / "mix.xlsx", review_sheet=True)
    _edit_yellow_decisions(
        p_mix,
        {mid1: ("chap nhan ", "", "approved"), mid2: ("tu choi", "", "nope")},
    )
    r_mix = apply_review(res, p_mix)
    assert r_mix.summary.green_count == 1
    assert any(m.tier == MatchTier.GREEN and m.manual_override for m in r_mix.row_matches)
    assert r_mix.summary.red_count == 2  # rejected pair split into missing A & B
    assert r_mix.summary.total_amount_a == res.summary.total_amount_a
    assert r_mix.summary.total_amount_b == res.summary.total_amount_b

    # 3b. Duplicate, unknown, and empty Match IDs are flagged with RV03 and ignored
    p_dups = write_recon_xlsx(res, tmp_path / "dups.xlsx", review_sheet=True)
    _edit_yellow_decisions(
        p_dups,
        {mid1: ("Chấp nhận", "", "first")},
        extra_rows=[
            ("M-999999", "Chấp nhận", "", ""),
            (mid1, "Chấp nhận", "", "dup"),
            ("", "ok?", "", ""),
        ],
    )
    r_dups = apply_review(res, p_dups)
    assert r_dups.summary.green_count == 0
    assert r_dups.summary.yellow_count == 2
    assert sum(1 for f in r_dups.findings if f.code == "RV03_REVIEW_INVALID_MATCH_ID") >= 3

    # 4. Blank decision is idempotent & invalid decision "ok?" keeps YELLOW + RV02
    p_blank = write_recon_xlsx(res, tmp_path / "blank.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_blank, {mid1: ("", "", ""), mid2: ("ok?", "", "")})
    r_blank = apply_review(res, p_blank)
    assert r_blank.summary.yellow_count == 2
    assert any(f.code == "RV02_REVIEW_INVALID_DECISION" for f in r_blank.findings)


@pytest.mark.unit
def test_apply_review_fixed_point_chains_swaps_and_rejections(tmp_path: Path) -> None:
    """Fixed-point resolves chains, cycle swaps, escape stripping, and rejects invalid targets."""
    d = date(2026, 7, 15)
    m1 = make_synthetic_mst("6001")
    m2 = make_synthetic_mst("6002")
    m3 = make_synthetic_mst("6003")

    # Cycle swap: (a1, b1) YELLOW -> 'b-2, (a2, b2) YELLOW -> b-1
    a1 = Row(
        source_id="a",
        ref="a#1",
        name="Swap One",
        keys={"tax_code": m1, "invoice_no": "1"},
        row_date=d,
        amount=Decimal("1000000"),
    )
    a2 = Row(
        source_id="a",
        ref="a#2",
        name="Swap Two",
        keys={"tax_code": m2, "invoice_no": "2"},
        row_date=d,
        amount=Decimal("2000000"),
    )
    b1 = a1.model_copy(update={"source_id": "b", "ref": "b#1", "amount": Decimal("1001000")})
    b2 = a2.model_copy(update={"source_id": "b", "ref": "b#2", "amount": Decimal("2001000")})
    b3_free = Row(
        source_id="b",
        ref="b#3",
        name="Free Row",
        keys={"tax_code": m3, "invoice_no": "3"},
        row_date=date(2025, 1, 1),
        amount=Decimal("9900000"),
    )

    res = reconcile_rows([a1, a2], [b1, b2, b3_free])
    id_map = build_row_id_map(res)
    row_mids, _ = resolve_match_ids(res)
    m_for_a1 = next(m.match_id for m in res.row_matches if m.a_ref == "a#1")
    m_for_a2 = next(m.match_id for m in res.row_matches if m.a_ref == "a#2")
    assert m_for_a1 and m_for_a2

    # Test cycle swap with leading escape apostrophe
    p_swap = write_recon_xlsx(res, tmp_path / "swap.xlsx", review_sheet=True)
    _edit_yellow_decisions(
        p_swap,
        {
            m_for_a1: ("Sửa tay", f"'{id_map.b_ref_to_id['b#2']}", "swap1"),
            m_for_a2: ("sua tay", id_map.b_ref_to_id["b#1"], "swap2"),
        },
    )
    r_swap = apply_review(res, p_swap)
    assert r_swap.summary.green_count == 2
    assert r_swap.summary.yellow_count == 0
    assert r_swap.summary.red_count == 1  # only b3_free remains unmatched
    assert explain_diff(r_swap).unexplained_residual == Decimal("0")

    # Test chain shift: a1->b2, a2->b3_free (b1 becomes abandoned RED missing in A)
    p_chain = write_recon_xlsx(res, tmp_path / "chain.xlsx", review_sheet=True)
    _edit_yellow_decisions(
        p_chain,
        {
            m_for_a1: ("Sửa tay", id_map.b_ref_to_id["b#2"], "c1"),
            m_for_a2: ("Sửa tay", id_map.b_ref_to_id["b#3"], "c2"),
        },
    )
    r_chain = apply_review(res, p_chain)
    assert r_chain.summary.green_count == 2
    assert r_chain.summary.red_count == 1
    assert any(
        m.b_ref == "b#1" and m.reason_code == ReasonCode.R_RED_MISSING_IN_A
        for m in r_chain.row_matches
    )
    assert explain_diff(r_chain).unexplained_residual == Decimal("0")

    # Test competing target contention & cascading broken-chain rollback
    p_conflict = write_recon_xlsx(res, tmp_path / "conflict.xlsx", review_sheet=True)
    _edit_yellow_decisions(
        p_conflict,
        {
            m_for_a1: ("Sửa tay", id_map.b_ref_to_id["b#3"], "dup1"),
            m_for_a2: ("Sửa tay", id_map.b_ref_to_id["b#3"], "dup2"),
        },
    )
    r_conflict = apply_review(res, p_conflict)
    assert r_conflict.summary.yellow_count == 2
    assert sum(1 for f in r_conflict.findings if f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED") == 2

    # Test cascading rollback: a1->b2, a2->BAD (a2 fails -> b2 locked -> a1 fails in round 2!)
    p_roll = write_recon_xlsx(res, tmp_path / "rollback.xlsx", review_sheet=True)
    _edit_yellow_decisions(
        p_roll,
        {
            m_for_a1: ("Sửa tay", id_map.b_ref_to_id["b#2"], "r1"),
            m_for_a2: ("Sửa tay", "B-999999", "bad"),
        },
    )
    r_roll = apply_review(res, p_roll)
    assert r_roll.summary.yellow_count == 2
    assert sum(1 for f in r_roll.findings if f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED") == 2

    # Test Sửa tay on G- group rejected, REPLACED target rejected, DUPLICATE target rejected
    orig = Invoice(
        file="orig.xml",
        template_code="1",
        series="C26TAA",
        number="1",
        issue_date=d,
        seller=Party(name="Co", tax_code=m1),
        total_payable=Decimal("5000000"),
    )
    repl = orig.model_copy(
        update={
            "file": "repl.xml",
            "number": "2",
            "total_payable": Decimal("5000000"),
            "related_invoice": RelatedInvoice(
                kind=RelatedInvoiceKind.REPLACE,
                template_code="1",
                series="C26TAA",
                number="1",
            ),
        }
    )
    rb_repl = Row(
        source_id="b",
        ref="b#repl",
        name="Co",
        keys={"tax_code": m1, "series": "C26TAA", "invoice_no": "2"},
        row_date=d,
        amount=Decimal("5001000"),
    )
    rb_dup = rb_repl.model_copy(update={"ref": "b#dup"})
    res_special = reconcile_invoices_and_rows([orig, repl], [rb_repl, rb_dup])
    id_sp = build_row_id_map(res_special)
    y_mid = next(m.match_id for m in res_special.row_matches if m.tier == MatchTier.YELLOW)
    assert y_mid

    p_rep = write_recon_xlsx(res_special, tmp_path / "rep_target.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_rep, {y_mid: ("Sửa tay", id_sp.a_ref_to_id["orig.xml"], "")})
    r_rep = apply_review(res_special, p_rep)
    assert any(
        f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED" and "replaced" in f.evidence.get("reason", "")
        for f in r_rep.findings
    )

    p_dup = write_recon_xlsx(res_special, tmp_path / "dup_target.xlsx", review_sheet=True)
    dup_ref = next(
        m.b_ref
        for m in res_special.row_matches
        if m.reason_code == ReasonCode.R_RED_DUPLICATE and m.b_ref
    )
    _edit_yellow_decisions(p_dup, {y_mid: ("Sửa tay", id_sp.b_ref_to_id[dup_ref], "")})
    r_dup = apply_review(res_special, p_dup)
    assert any(
        f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED" and "duplicate" in f.evidence.get("reason", "")
        for f in r_dup.findings
    )

    # Test G- group manual fix rejected & G- group reject splits to RED
    ga1 = Row(
        source_id="a",
        ref="ga1",
        name="Grp",
        keys={"tax_code": m1},
        row_date=d,
        amount=Decimal("1000000"),
        group_id="gA",
    )
    ga2 = Row(
        source_id="a",
        ref="ga2",
        name="Grp",
        keys={"tax_code": m1},
        row_date=d,
        amount=Decimal("1000000"),
        group_id="gA",
    )
    gb1 = Row(
        source_id="b",
        ref="gb1",
        name="Grp",
        keys={"tax_code": m1},
        row_date=d,
        amount=Decimal("2001000"),
        group_id="gB",
    )
    res_grp = reconcile_rows([ga1, ga2], [gb1], config=ReconConfig())
    g_y_mid = next(g.match_id for g in res_grp.group_matches if g.tier == MatchTier.YELLOW)
    assert g_y_mid

    p_gfix = write_recon_xlsx(res_grp, tmp_path / "gfix.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_gfix, {g_y_mid: ("Sửa tay", "B-000001", "")})
    r_gfix = apply_review(res_grp, p_gfix)
    assert any(
        f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED" and "group" in f.evidence.get("reason", "")
        for f in r_gfix.findings
    )

    p_grej = write_recon_xlsx(res_grp, tmp_path / "grej.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_grej, {g_y_mid: ("Từ chối", "", "bad grp")})
    r_grej = apply_review(res_grp, p_grej)
    assert r_grej.summary.red_count >= 3
    assert explain_diff(r_grej).unexplained_residual == Decimal("0")
    assert row_mids

    # Check workbook helper directly
    wb_direct = build_recon_workbook(res)
    wb_direct.close()


@pytest.mark.unit
def test_report_xlsx_branch_coverage_edge_cases(tmp_path: Path) -> None:
    """Cover zip-slip/bad-zip, missing sheets/cols, log rows, cross-wired/FX display, G-accept."""
    from vn_invoice_mcp.models import MatchResult
    from vn_invoice_mcp.recon.report_xlsx import _cell_to_text

    # _cell_to_text variants (zero float literal; use Decimal & int/bool/None/str)
    assert _cell_to_text(None) == ""
    assert _cell_to_text(True) == "True"
    assert _cell_to_text(42) == "42"
    assert _cell_to_text(Decimal("12.50")) == "12.5"
    assert _cell_to_text(Decimal("0")) == "0"

    # Bad zip & zip-slip archives rejected with RV05
    bad_zip = tmp_path / "not_a_zip.xlsx"
    bad_zip.write_bytes(b"not a zip")
    base = reconcile_rows([], [])
    assert any(f.code == "RV05_REVIEW_FILE_INVALID" for f in apply_review(base, bad_zip).findings)

    slip_zip = tmp_path / "slip.xlsx"
    with zipfile.ZipFile(slip_zip, "w") as zf:
        zf.writestr("../evil.xml", "<x/>")
    assert any(f.code == "RV05_REVIEW_FILE_INVALID" for f in apply_review(base, slip_zip).findings)

    # Workbook missing Tổng hợp sheet -> RV01
    no_sum = tmp_path / "no_sum.xlsx"
    wb_ns = openpyxl.Workbook()
    try:
        wb_ns.active.title = "Other"
        wb_ns.save(no_sum)
    finally:
        wb_ns.close()
    assert any(f.code == "RV01_REVIEW_HASH_MISMATCH" for f in apply_review(base, no_sum).findings)

    # Workbook with matching hash but missing Quyết định column -> RV05
    no_col = write_recon_xlsx(base, tmp_path / "no_col.xlsx", review_sheet=False)
    assert any(f.code == "RV05_REVIEW_FILE_INVALID" for f in apply_review(base, no_col).findings)

    # Cross-wired group + FX display rows + log sheet metadata/skipped/findings
    ra_tkt = Row(
        source_id="a",
        ref="a#tkt",
        name="Tkt Co",
        keys={"ticket_no": "7389900000001"},
        amount=Decimal("100"),
        currency="USD",
    )
    rb_pnr = Row(
        source_id="b",
        ref="b#pnr",
        name="Pnr Co",
        keys={"booking_code": "ABC123"},
        amount=Decimal("200"),
        currency="VND",
    )
    rich_meta = reconcile_rows([ra_tkt], [rb_pnr]).model_copy(
        update={
            "source_metadata": {"source_a": "a.xlsx"},
            "skipped_rows_log": (
                {"kind": "SKIPPED", "code": "S001", "ref": "R9", "reason": "blank"},
            ),
            "findings": (
                Finding(
                    code="A019",
                    severity=Severity.WARN,
                    message_vi="Chuỗi lỗi",
                    message_en="Chain warn",
                    source_ref="x.xml",
                ),
            ),
            "group_matches": (
                MatchResult(
                    tier=MatchTier.YELLOW,
                    reason_code=ReasonCode.R_YELLOW_AMOUNT_SMALL,
                    level="group",
                    a_ref="gA",
                    b_ref="gB",
                    a_group_id="gA",
                    b_group_id="gB",
                    a_amount=Decimal("100"),
                    b_amount=Decimal("200"),
                    a_currency="USD",
                    b_currency="VND",
                    a_member_refs=("a#tkt", "a#missing_row"),
                    b_member_refs=("b#missing_row",),
                    match_id="G-000001",
                ),
            ),
            "row_matches": (
                MatchResult(
                    tier=MatchTier.YELLOW,
                    reason_code=ReasonCode.R_YELLOW_NAME_FUZZY,
                    a_ref="a#tkt",
                    b_ref="b#pnr",
                    a_amount=Decimal("100"),
                    b_amount=Decimal("200"),
                    a_currency="USD",
                    b_currency="VND",
                    match_id="M-000001",
                ),
                MatchResult(
                    tier=MatchTier.RED,
                    reason_code=ReasonCode.R_RED_MISSING_IN_B,
                    a_ref="a#tkt",
                    a_amount=Decimal("100"),
                    a_currency="USD",
                    match_id="M-000002",
                ),
                MatchResult(
                    tier=MatchTier.RED,
                    reason_code=ReasonCode.R_RED_MISSING_IN_A,
                    b_ref="b#pnr",
                    b_amount=Decimal("200"),
                    b_currency="VND",
                    match_id="M-000003",
                ),
                MatchResult(
                    tier=MatchTier.RED,
                    reason_code=ReasonCode.R_RED_REPLACED_OR_CANCELLED,
                    a_ref="a#rep",
                    a_amount=Decimal("999"),
                    match_id="M-000004",
                ),
            ),
        }
    )
    rich_meta = rich_meta.model_copy(
        update={
            "summary": rich_meta.summary.model_copy(
                update={"skipped_summary_a": 1, "skipped_summary_b": 2}
            )
        }
    )
    p_meta = write_recon_xlsx(rich_meta, tmp_path / "meta.xlsx", review_sheet=True)
    # Accept G-000001 and test bad manual fix forms (empty, malformed, same partner)
    _edit_yellow_decisions(
        p_meta,
        {
            "G-000001": ("Chấp nhận", "", "ok grp"),
            "M-000001": ("Sửa tay", "INVALID", ""),
        },
    )
    r_meta = apply_review(rich_meta, p_meta)
    assert any(g.tier == MatchTier.GREEN and g.manual_override for g in r_meta.group_matches)
    assert any(f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED" for f in r_meta.findings)

    # Empty ref & same-as-current-partner Sửa tay + target on side A
    d = date(2026, 7, 15)
    m1 = make_synthetic_mst("8001")
    a_ok = Row(
        source_id="a",
        ref="a#ok",
        name="Co",
        keys={"tax_code": m1, "invoice_no": "1"},
        row_date=d,
        amount=Decimal("100000"),
    )
    b_ok = a_ok.model_copy(update={"source_id": "b", "ref": "b#ok", "amount": Decimal("100500")})
    a_free = Row(
        source_id="a",
        ref="a#free",
        name="Free A",
        keys={"tax_code": make_synthetic_mst("8002"), "invoice_no": "9"},
        row_date=date(2025, 1, 1),
        amount=Decimal("100500"),
    )
    res_sa = reconcile_rows([a_ok, a_free], [b_ok])
    id_sa = build_row_id_map(res_sa)
    y_sa = next(m.match_id for m in res_sa.row_matches if m.tier == MatchTier.YELLOW)
    assert y_sa

    p_empty_fix = write_recon_xlsx(res_sa, tmp_path / "efix.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_empty_fix, {y_sa: ("Sửa tay", "", "")})
    assert any(
        f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED"
        for f in apply_review(res_sa, p_empty_fix).findings
    )

    p_same = write_recon_xlsx(res_sa, tmp_path / "same.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_same, {y_sa: ("Sửa tay", id_sa.b_ref_to_id["b#ok"], "")})
    assert any(
        f.code == "RV04_REVIEW_MANUAL_FIX_REJECTED" for f in apply_review(res_sa, p_same).findings
    )

    # Valid Sửa tay targeting free row on side A (a#free <-> b#ok; a#ok becomes abandoned RED)
    p_aside = write_recon_xlsx(res_sa, tmp_path / "aside.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_aside, {y_sa: ("Sửa tay", id_sa.a_ref_to_id["a#free"], "fix A")})
    r_aside = apply_review(res_sa, p_aside)
    assert r_aside.summary.green_count == 1
    assert any(
        m.a_ref == "a#ok" and m.reason_code == ReasonCode.R_RED_MISSING_IN_B
        for m in r_aside.row_matches
    )
    assert explain_diff(r_aside).unexplained_residual == Decimal("0")

    # Apply review with non-YELLOW Match ID in Vàng sheet -> RV03
    g_mid = next(m.match_id for m in r_aside.row_matches if m.tier == MatchTier.GREEN)
    assert g_mid
    p_nony = write_recon_xlsx(r_aside, tmp_path / "nony.xlsx", review_sheet=True)
    _edit_yellow_decisions(p_nony, {}, extra_rows=[(g_mid, "Từ chối", "", "")])
    r_nony = apply_review(r_aside, p_nony)
    assert any(f.code == "RV03_REVIEW_INVALID_MATCH_ID" for f in r_nony.findings)
