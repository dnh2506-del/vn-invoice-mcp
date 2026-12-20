"""Synthetic Excel generator and synchronized XML + Excel reconciliation pair generator."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import openpyxl

from vn_invoice_mcp.models.recon import ReconConfig
from vn_invoice_mcp.recon.profiles import DEFAULT_FIELD_CATALOG
from vn_invoice_mcp.shadow.gen_invoice import (
    _make_clean_spec,
    _render_invoice_xml,
)
from vn_invoice_mcp.shadow.gen_numeric import (
    DEFAULT_REFERENCE_DATE,
    choose_synthetic_anchor,
    sample_amount,
    sample_relative_date,
)
from vn_invoice_mcp.shadow.gen_text import (
    NameBlocklist,
    generate_address,
    generate_code_from_pattern,
    generate_company_name,
    generate_non_colliding_name,
    generate_person_name,
    generate_synthetic_cccd,
    generate_synthetic_email,
    generate_synthetic_mst,
    generate_synthetic_phone,
)
from vn_invoice_mcp.shadow.manifest import (
    save_workbook_deterministic,
    sha256_file,
    write_shadow_manifest,
)
from vn_invoice_mcp.shadow.models import (
    ColumnProfile,
    RelativeDateStats,
    ShadowProfile,
    TableProfile,
)
from vn_invoice_mcp.shadow.privacy import RealReference, write_profile_json
from vn_invoice_mcp.shadow.rng import Rng

SYNTHETIC_XLSX_KEYWORDS = "vn-invoice-mcp;is_synthetic=true"


@dataclass(frozen=True, slots=True)
class ReconPairResult:
    """Output summary returned by `generate_recon_pair`."""

    out_dir: Path
    xml_dir: Path
    excel_path: Path
    ground_truth_path: Path
    manifest_sha256: str
    expected_green: int
    expected_yellow: int
    expected_red: int


def _pick_canonical_header(field_name: str) -> str:
    """Always use canonical header synonym from `recon/profiles.py` `DEFAULT_FIELD_CATALOG`."""
    spec = DEFAULT_FIELD_CATALOG[field_name]
    return spec.synonyms[0]


def _build_minimal_recon_pair_profile(
    excel_headers: Sequence[str],
    row_count: int,
) -> ShadowProfile:
    """Build a minimal structural-only profile (`alias_columns=False`) for `recon-pair`."""
    columns = tuple(
        ColumnProfile(
            name=header,
            column_kind="string",
            is_sensitive=False,
            null_rate=Decimal("0"),
            duplicate_rate=Decimal("0"),
        )
        for header in excel_headers
    )
    return ShadowProfile(
        alias_columns=False,
        tables=(
            TableProfile(
                name="BangKe",
                source_kind="xlsx",
                row_count=row_count,
                columns=columns,
            ),
        ),
    )


def _cell_value_for_column(
    col: ColumnProfile,
    row_idx: int,
    *,
    rng: Rng,
    blocklist: NameBlocklist,
    anchor: date,
) -> object:
    if col.null_rate > Decimal("0") and rng.uniform_open_decimal() <= col.null_rate:
        return None
    if col.column_kind == "amount" and col.amount_stats is not None:
        return int(sample_amount(col.amount_stats, rng))
    if col.column_kind == "numeric":
        return rng.randint(1, 50)
    if col.column_kind == "numeric_id":
        return generate_synthetic_cccd(rng)
    if col.column_kind == "boolean":
        return rng.randint(0, 1) == 1
    if col.column_kind == "date":
        if col.date_stats is not None:
            sampled, _ = sample_relative_date(col.date_stats, anchor, rng)
            return sampled.isoformat()
        return (anchor + timedelta(days=rng.randint(0, 90))).isoformat()
    if col.column_kind == "categorical" and col.categories:
        items = list(sorted(col.categories))
        weights = [max(1, col.categories[k]) for k in items]
        chosen = rng.weighted_choice(items, weights)
        return "KHAC" if chosen == "__OTHER__" else chosen
    if col.code_patterns:
        pats = list(sorted(col.code_patterns))
        return generate_code_from_pattern(rng.choice(pats), rng)
    if row_idx % 5 == 0:
        return generate_non_colliding_name(lambda r: generate_person_name(r), rng, blocklist)
    return generate_non_colliding_name(lambda r: generate_company_name(r), rng, blocklist)


def generate_excel_from_profile(
    profile: ShadowProfile,
    out_dir: Path,
    *,
    rows: int,
    seed: int,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    real: RealReference | None = None,
    alias_columns: bool | None = None,
) -> list[Path]:
    """Generate synthetic `.xlsx` workbooks matching `profile.tables` with synthetic keywords."""
    if rows < 1:
        raise ValueError("rows must be >= 1")
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = Rng(seed)
    blocklist = NameBlocklist(real.real_names_raw if real is not None else ())
    use_alias = profile.alias_columns if alias_columns is None else alias_columns

    created_paths: list[Path] = []
    for t_idx, tbl in enumerate(profile.tables, start=1):
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        sheet_title = f"sheet_{t_idx:02d}" if use_alias else tbl.name[:31]
        ws.title = sheet_title
        headers = [
            f"col_{c_idx:02d}" if use_alias else col.name
            for c_idx, col in enumerate(tbl.columns, start=1)
        ]
        ws.append(headers)

        anchors: list[date] = []
        for col in tbl.columns:
            if col.date_stats is not None:
                anchors.append(
                    choose_synthetic_anchor(col.date_stats, reference_date=reference_date, rng=rng)
                )
            else:
                anchors.append(date(reference_date.year, 1, 15))

        for r_idx in range(rows):
            row_vals = [
                _cell_value_for_column(
                    col,
                    r_idx,
                    rng=rng,
                    blocklist=blocklist,
                    anchor=anchors[c_idx],
                )
                for c_idx, col in enumerate(tbl.columns)
            ]
            ws.append(row_vals)

        wb.properties.keywords = SYNTHETIC_XLSX_KEYWORDS
        out_path = out_dir / f"table_{t_idx:02d}.xlsx"
        save_workbook_deterministic(wb, out_path)
        created_paths.append(out_path)

    return created_paths


def generate_recon_pair(
    out_dir: Path,
    *,
    rows: int,
    seed: int,
    profile: ShadowProfile | None = None,
    recon_config: ReconConfig | None = None,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    real: RealReference | None = None,
) -> ReconPairResult:
    """Generate synchronized XML + Excel pair with controlled GREEN/YELLOW/RED recon cases.

    Always uses canonical headers from `recon/profiles.py` (`DEFAULT_FIELD_CATALOG`), ignoring
    `profile.alias_columns`, so M4-M6 reconciliation recognizes every column automatically.
    """
    if rows < 6:
        raise ValueError("rows must be >= 6 to include GREEN, YELLOW, and RED cases")

    cfg = recon_config if recon_config is not None else ReconConfig()
    out_dir.mkdir(parents=True, exist_ok=True)
    xml_dir = out_dir / "xml"
    xml_dir.mkdir(parents=True, exist_ok=True)

    rng = Rng(seed)
    blocklist = NameBlocklist(real.real_names_raw if real is not None else ())
    xml_prof = profile.xml_structure if profile is not None else None
    amount_stats = xml_prof.amount_stats if xml_prof is not None else None
    date_stats: RelativeDateStats | None = xml_prof.date_stats if xml_prof is not None else None
    anchor = (
        choose_synthetic_anchor(date_stats, reference_date=reference_date, rng=rng)
        if date_stats is not None
        else date(reference_date.year, 2, 1)
    )

    # Canonical headers directly from recon/profiles.py (never aliased).
    excel_headers = [
        _pick_canonical_header("invoice_no"),
        _pick_canonical_header("series"),
        _pick_canonical_header("tax_code"),
        _pick_canonical_header("company"),
        _pick_canonical_header("invoice_date"),
        _pick_canonical_header("amount"),
        _pick_canonical_header("note"),
    ]

    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "BangKe"
    ws.append(excel_headers)

    seller_mst = generate_synthetic_mst(rng)
    seller_name = generate_non_colliding_name(lambda r: generate_company_name(r), rng, blocklist)
    seller_addr = generate_address(rng)
    seller_phone = generate_synthetic_phone(rng)
    seller_email = generate_synthetic_email(rng, 0)
    series = f"C{anchor.year % 100:02d}TAA"

    # Compute tolerance-derived deltas strictly from ReconConfig (never hard-coded).
    yellow_amt_delta = (
        cfg.tol_green_vnd + min(Decimal("1000"), cfg.tol_yellow_vnd - cfg.tol_green_vnd)
        if cfg.tol_yellow_vnd > cfg.tol_green_vnd
        else Decimal("0")
    )
    yellow_day_shift = (
        cfg.date_tol_green_days + 1
        if cfg.date_tol_days > cfg.date_tol_green_days
        else cfg.date_tol_green_days
    )
    red_amt_delta = cfg.tol_yellow_vnd + Decimal("50000")

    expected_green = 0
    expected_yellow = 0
    expected_red = 0
    cases_gt: list[dict[str, object]] = []
    xml_count = 0
    excel_row_count = 0

    for i in range(rows):
        mode = i % 6
        # Assign distinct amounts spaced widely apart so cross-matching can never happen.
        base_unit = Decimal((i + 1) * 200_000)
        issue_d = date(anchor.year, min(11, 1 + (i % 10)), 1 + (i % 20))
        sign_iso = f"{issue_d.isoformat()}T09:30:00+07:00"
        inv_no = str(i + 1)

        if mode == 4:
            # RED: missing in A (Excel row only, no XML).
            extra_amt = base_unit + Decimal("100000")
            ws.append(
                [
                    inv_no,
                    series,
                    seller_mst,
                    seller_name,
                    issue_d.isoformat(),
                    int(extra_amt),
                    "SYNTH_RED_MISSING_IN_A",
                ]
            )
            excel_row_count += 1
            expected_red += 1
            cases_gt.append({"invoice_no": inv_no, "expected_tier": "RED", "kind": "missing_in_a"})
            continue

        spec = _make_clean_spec(
            i + 1,
            rng=rng,
            blocklist=blocklist,
            seller_mst=seller_mst,
            seller_name=seller_name,
            seller_addr=seller_addr,
            seller_phone=seller_phone,
            seller_email=seller_email,
            series=series,
            number=inv_no,
            issue_date=issue_d,
            signing_time_iso=sign_iso,
            pban="2.1.0",
            vendor="Viettel SInvoice",
            amount_stats=amount_stats,
        )
        # Override amount so every invoice has a unique, cleanly separated payable total.
        qty = Decimal("1")
        tax_amt = base_unit // Decimal("10") * Decimal("1")
        spec.lines[0].qty = qty
        spec.lines[0].unit_price = base_unit
        spec.lines[0].amount = base_unit
        spec.tax_breakdown = [("10%", base_unit, tax_amt)]
        spec.total_before_tax = base_unit
        spec.total_tax = tax_amt
        spec.total_payable = base_unit + tax_amt
        from vn_invoice_mcp.core.numwords_vi import to_words

        spec.total_payable_words = to_words(int(spec.total_payable))

        xml_path = xml_dir / spec.filename
        xml_path.write_bytes(_render_invoice_xml(spec))
        xml_count += 1

        if mode == 0:
            # GREEN: exact match
            ws.append(
                [
                    inv_no,
                    series,
                    seller_mst,
                    seller_name,
                    issue_d.isoformat(),
                    int(spec.total_payable),
                    "SYNTH_GREEN",
                ]
            )
            excel_row_count += 1
            expected_green += 1
            cases_gt.append({"invoice_no": inv_no, "expected_tier": "GREEN", "kind": "exact"})
        elif mode == 1:
            # YELLOW: small amount diff within (tol_green_vnd, tol_yellow_vnd]
            ws.append(
                [
                    inv_no,
                    series,
                    seller_mst,
                    seller_name,
                    issue_d.isoformat(),
                    int(spec.total_payable + yellow_amt_delta),
                    "SYNTH_YELLOW_AMT",
                ]
            )
            excel_row_count += 1
            if yellow_amt_delta > cfg.tol_green_vnd:
                expected_yellow += 1
                cases_gt.append(
                    {"invoice_no": inv_no, "expected_tier": "YELLOW", "kind": "amount_small"}
                )
            else:
                expected_green += 1
                cases_gt.append({"invoice_no": inv_no, "expected_tier": "GREEN", "kind": "exact"})
        elif mode == 2:
            # YELLOW: date shift within (date_tol_green_days, date_tol_days]
            shifted_d = issue_d + timedelta(days=yellow_day_shift)
            ws.append(
                [
                    inv_no,
                    series,
                    seller_mst,
                    seller_name,
                    shifted_d.isoformat(),
                    int(spec.total_payable),
                    "SYNTH_YELLOW_DATE",
                ]
            )
            excel_row_count += 1
            if yellow_day_shift > cfg.date_tol_green_days:
                expected_yellow += 1
                cases_gt.append(
                    {"invoice_no": inv_no, "expected_tier": "YELLOW", "kind": "date_shift"}
                )
            else:
                expected_green += 1
                cases_gt.append({"invoice_no": inv_no, "expected_tier": "GREEN", "kind": "exact"})
        elif mode == 3:
            # RED: missing in B (XML only, omitted from Excel)
            expected_red += 1
            cases_gt.append({"invoice_no": inv_no, "expected_tier": "RED", "kind": "missing_in_b"})
        else:
            # mode == 5 -> RED: amount mismatch beyond tol_yellow_vnd
            ws.append(
                [
                    inv_no,
                    series,
                    seller_mst,
                    seller_name,
                    issue_d.isoformat(),
                    int(spec.total_payable + red_amt_delta),
                    "SYNTH_RED_AMT",
                ]
            )
            excel_row_count += 1
            expected_red += 1
            cases_gt.append(
                {"invoice_no": inv_no, "expected_tier": "RED", "kind": "amount_mismatch"}
            )

    wb.properties.keywords = SYNTHETIC_XLSX_KEYWORDS
    excel_path = out_dir / "accounting.xlsx"
    save_workbook_deterministic(wb, excel_path)

    gt_payload = {
        "schema_version": "1.0",
        "is_synthetic": True,
        "seed": seed,
        "expected_green": expected_green,
        "expected_yellow": expected_yellow,
        "expected_red": expected_red,
        "cases": cases_gt,
    }
    gt_path = out_dir / "ground_truth.json"
    gt_path.write_text(
        unicodedata.normalize(
            "NFC",
            json.dumps(gt_payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
        ),
        encoding="utf-8",
        newline="\n",
    )

    out_profile = (
        _build_minimal_recon_pair_profile(excel_headers, excel_row_count)
        if profile is None
        else profile.model_copy(update={"alias_columns": False})
    )
    write_profile_json(out_profile, out_dir / "profile.json", real=real)
    profile_sha = sha256_file(out_dir / "profile.json")

    _, manifest_sha = write_shadow_manifest(
        out_dir,
        seed=seed,
        profile_sha256=profile_sha,
        row_counts={"xml": xml_count, "accounting.xlsx": excel_row_count},
    )
    return ReconPairResult(
        out_dir=out_dir,
        xml_dir=xml_dir,
        excel_path=excel_path,
        ground_truth_path=gt_path,
        manifest_sha256=manifest_sha,
        expected_green=expected_green,
        expected_yellow=expected_yellow,
        expected_red=expected_red,
    )
