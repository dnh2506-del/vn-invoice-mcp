"""Unit + E2E tests for `gen_excel.py` and M4-M6 reconciliation on `generate_recon_pair`."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.einvoice.loader import LoadOptions, load_invoices
from vn_invoice_mcp.models.recon import MatchTier, ReconConfig
from vn_invoice_mcp.recon.engine import reconcile_sources
from vn_invoice_mcp.recon.explain_diff import explain_diff
from vn_invoice_mcp.recon.profiles import inspect_source
from vn_invoice_mcp.recon.sources import extract_rows_from_workbook, read_spreadsheet
from vn_invoice_mcp.shadow.gen_excel import (
    SYNTHETIC_XLSX_KEYWORDS,
    generate_excel_from_profile,
    generate_recon_pair,
)
from vn_invoice_mcp.shadow.manifest import sha256_file
from vn_invoice_mcp.shadow.models import (
    ColumnProfile,
    ShadowProfile,
    TableProfile,
)
from vn_invoice_mcp.shadow.privacy import compute_amount_stats


@pytest.mark.e2e
def test_generate_recon_pair_end_to_end_m4_to_m6(tmp_path: Path) -> None:
    cfg = ReconConfig(
        tol_green_vnd=Decimal("0"),
        tol_yellow_vnd=Decimal("8000"),
        date_tol_green_days=0,
        date_tol_days=4,
    )
    # Profile intentionally sets alias_columns=True; generate_recon_pair MUST force False!
    prof = ShadowProfile(alias_columns=True)
    pair = generate_recon_pair(
        tmp_path / "pair1",
        rows=12,
        seed=55,
        profile=prof,
        recon_config=cfg,
    )
    prof_json_1 = json.loads((pair.out_dir / "profile.json").read_text(encoding="utf-8"))
    assert prof_json_1["alias_columns"] is False
    manifest_1 = json.loads((pair.out_dir / "shadow.manifest.json").read_text(encoding="utf-8"))
    assert manifest_1["profile_sha256"] == sha256_file(pair.out_dir / "profile.json")

    # profile=None branch MUST also emit minimal structural profile.json with alias_columns=False
    pair_none = generate_recon_pair(
        tmp_path / "pair_none",
        rows=6,
        seed=56,
        profile=None,
        recon_config=cfg,
    )
    prof_none = json.loads((pair_none.out_dir / "profile.json").read_text(encoding="utf-8"))
    assert prof_none["alias_columns"] is False
    assert len(prof_none["tables"]) == 1
    assert prof_none["tables"][0]["name"] == "BangKe"
    manifest_none = json.loads(
        (pair_none.out_dir / "shadow.manifest.json").read_text(encoding="utf-8")
    )
    assert manifest_none["profile_sha256"] == sha256_file(pair_none.out_dir / "profile.json")

    # Verify synthetic keywords marker on generated XLSX.
    wb = openpyxl.load_workbook(pair.excel_path)
    try:
        assert wb.properties.keywords == SYNTHETIC_XLSX_KEYWORDS
    finally:
        wb.close()

    # Load XMLs (M2) + inspect/extract Excel (M4) + reconcile (M5) + explain_diff (M6).
    loaded_xml = load_invoices([pair.xml_dir], LoadOptions(recursive=False))
    inspected = inspect_source(pair.excel_path)
    assert inspected.suggested_profile is not None
    wb_data = read_spreadsheet(pair.excel_path)
    excel_src = extract_rows_from_workbook(wb_data, inspected.suggested_profile)

    result = reconcile_sources(
        loaded_xml.invoices,
        excel_src,
        config=cfg,
        party_side="seller",
    )
    diff = explain_diff(result)
    assert diff.total_diff == result.summary.total_diff

    gt = json.loads(pair.ground_truth_path.read_text(encoding="utf-8"))
    green = sum(1 for m in result.row_matches if m.tier == MatchTier.GREEN)
    yellow = sum(1 for m in result.row_matches if m.tier == MatchTier.YELLOW)
    red = sum(1 for m in result.row_matches if m.tier == MatchTier.RED)
    assert green == gt["expected_green"]
    assert yellow == gt["expected_yellow"]
    assert red == gt["expected_red"]

    # Seed determinism: byte-identical XLSX across runs.
    pair2 = generate_recon_pair(
        tmp_path / "pair2", rows=12, seed=55, profile=prof, recon_config=cfg
    )
    assert sha256_file(pair.excel_path) == sha256_file(pair2.excel_path)


@pytest.mark.unit
def test_generate_excel_from_profile_and_errors(tmp_path: Path) -> None:
    amt_stats = compute_amount_stats([Decimal("100000"), Decimal("500000")])
    prof = ShadowProfile(
        tables=(
            TableProfile(
                name="data",
                source_kind="csv",
                row_count=10,
                columns=(
                    ColumnProfile(
                        name="amount",
                        column_kind="amount",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                        amount_stats=amt_stats,
                    ),
                    ColumnProfile(
                        name="status",
                        column_kind="categorical",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                        categories={"PAID": 8, "__OTHER__": 2},
                    ),
                    ColumnProfile(
                        name="issue_date",
                        column_kind="date",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                    ),
                    ColumnProfile(
                        name="qty",
                        column_kind="numeric",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                    ),
                    ColumnProfile(
                        name="flag",
                        column_kind="boolean",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                    ),
                    ColumnProfile(
                        name="cccd",
                        column_kind="numeric_id",
                        is_sensitive=True,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                    ),
                    ColumnProfile(
                        name="code",
                        column_kind="string",
                        is_sensitive=True,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                        code_patterns={"AA-9999": Decimal("1")},
                    ),
                    ColumnProfile(
                        name="name",
                        column_kind="string",
                        is_sensitive=True,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                    ),
                ),
            ),
        )
    )
    paths = generate_excel_from_profile(prof, tmp_path / "xls_out", rows=10, seed=12)
    assert len(paths) == 1
    assert paths[0].is_file()

    with pytest.raises(ValueError):
        generate_excel_from_profile(prof, tmp_path / "bad", rows=0, seed=1)
    with pytest.raises(ValueError):
        generate_recon_pair(tmp_path / "bad2", rows=3, seed=1)
