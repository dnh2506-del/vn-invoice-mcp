"""YAML profile loader/serializer, automatic header detection, and `profile inspect`."""

from __future__ import annotations

import importlib.resources
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, ConfigDict, ValidationError
from rapidfuzz import fuzz

from vn_invoice_mcp.core.errors import ConfigurationError, build_finding
from vn_invoice_mcp.core.money import money_context
from vn_invoice_mcp.core.text import normalize_text
from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.models.invoice import StrictDecimal
from vn_invoice_mcp.models.profile import (
    ColumnSpec,
    ColumnType,
    HeaderDetectConfig,
    RowRulesConfig,
    SourceProfile,
)
from vn_invoice_mcp.models.recon import SourceRole
from vn_invoice_mcp.recon.sources import (
    SheetGrid,
    build_header_expanded_rows,
    extract_rows_from_workbook,
    read_spreadsheet,
)

DEFAULT_FUZZY_HEADER_THRESHOLD = Decimal("90")

BUILTIN_PROFILE_FILENAMES: tuple[str, ...] = (
    "example_airline_statement.yaml",
    "example_invoice_request.yaml",
    "example_monthly_sheet.yaml",
    "example_standard_table.yaml",
)


def iter_builtin_profile_yaml_texts() -> tuple[tuple[str, str], ...]:
    """Load built-in profile YAML texts independently of `cwd` (wheel or editable checkout)."""
    pkg_profiles = importlib.resources.files("vn_invoice_mcp").joinpath("profiles")
    if pkg_profiles.is_dir():
        packaged: list[tuple[str, str]] = []
        for entry in sorted(pkg_profiles.iterdir(), key=lambda item: item.name):
            if entry.is_file() and entry.name.endswith(".yaml"):
                packaged.append((entry.name, entry.read_text(encoding="utf-8")))
        if packaged:
            return tuple(packaged)

    repo_profiles = Path(__file__).resolve().parents[3] / "profiles"
    if repo_profiles.is_dir():
        return tuple(
            (yaml_path.name, yaml_path.read_text(encoding="utf-8"))
            for yaml_path in sorted(repo_profiles.glob("*.yaml"))
        )
    return ()


DEFAULT_FIELD_CATALOG: dict[str, ColumnSpec] = {
    "booking_code": ColumnSpec(
        synonyms=(
            "mã đặt chỗ",
            "ma dat cho",
            "pnr",
            "booking code",
            "record locator",
            "code đặt chỗ",
        ),
        required=False,
        type=ColumnType.STR,
    ),
    "ticket_no": ColumnSpec(
        synonyms=("mã vé", "ma ve", "số vé", "so ve", "ticket", "ticket no", "ticket number"),
        required=False,
        type=ColumnType.STR,
    ),
    "request_no": ColumnSpec(
        synonyms=(
            "mã phiếu",
            "ma phieu",
            "số phiếu",
            "so phieu",
            "phiếu yêu cầu",
            "phieu yeu cau",
            "request no",
        ),
        required=False,
        type=ColumnType.STR,
    ),
    "invoice_no": ColumnSpec(
        synonyms=(
            "số hóa đơn",
            "so hoa don",
            "số hđ",
            "so hd",
            "shdon",
            "invoice no",
            "invoice number",
        ),
        required=False,
        type=ColumnType.STR,
    ),
    "series": ColumnSpec(
        synonyms=("ký hiệu", "ky hieu", "ký hiệu hđ", "ky hieu hd", "khhdon", "series"),
        required=False,
        type=ColumnType.STR,
    ),
    "template_code": ColumnSpec(
        synonyms=("mẫu số", "mau so", "mẫu hđ", "mau hd", "khmshdon", "template code"),
        required=False,
        type=ColumnType.STR,
    ),
    "tax_code": ColumnSpec(
        synonyms=(
            "mã số thuế",
            "ma so thue",
            "mst",
            "tax code",
            "tax id",
            "mst người mua",
            "mst khach hang",
        ),
        required=False,
        type=ColumnType.STR,
    ),
    "cccd": ColumnSpec(
        synonyms=("cccd", "cmnd", "số định danh", "so dinh danh", "personal id"),
        required=False,
        type=ColumnType.STR,
    ),
    "company": ColumnSpec(
        synonyms=(
            "tên công ty",
            "ten cong ty",
            "công ty",
            "cong ty",
            "đơn vị",
            "don vi",
            "tên đơn vị",
            "ten don vi",
            "company",
            "buyer name",
        ),
        required=False,
        type=ColumnType.STR,
    ),
    "customer": ColumnSpec(
        synonyms=(
            "tên khách",
            "ten khach",
            "hành khách",
            "hanh khach",
            "khách hàng",
            "khach hang",
            "passenger",
            "customer",
        ),
        required=False,
        type=ColumnType.STR,
    ),
    "airline": ColumnSpec(
        synonyms=("hãng", "hang", "hãng bay", "hang bay", "airline", "carrier"),
        required=False,
        type=ColumnType.STR,
    ),
    "flight_date": ColumnSpec(
        synonyms=("ngày bay", "ngay bay", "flight date", "departure date"),
        required=False,
        type=ColumnType.DATE,
    ),
    "invoice_date": ColumnSpec(
        synonyms=(
            "ngày hóa đơn",
            "ngay hoa don",
            "ngày lập",
            "ngay lap",
            "ngày xuất",
            "ngay xuat",
            "invoice date",
            "ngày",
            "ngay",
        ),
        required=False,
        type=ColumnType.DATE,
    ),
    "itinerary": ColumnSpec(
        synonyms=("hành trình", "hanh trinh", "chặng bay", "chang bay", "itinerary", "route"),
        required=False,
        type=ColumnType.STR,
    ),
    "quantity": ColumnSpec(
        synonyms=("số lượng", "so luong", "sl", "qty", "quantity"),
        required=False,
        type=ColumnType.INT,
    ),
    "unit_price": ColumnSpec(
        synonyms=("đơn giá", "don gia", "unit price"),
        required=False,
        type=ColumnType.MONEY,
    ),
    "tax_amount": ColumnSpec(
        synonyms=("tiền thuế", "tien thue", "thuế gtgt", "thue gtgt", "vat", "tax amount"),
        required=False,
        type=ColumnType.MONEY,
    ),
    "amount": ColumnSpec(
        synonyms=(
            "giá vé",
            "gia ve",
            "thành tiền",
            "thanh tien",
            "giá bán",
            "gia ban",
            "tổng tiền",
            "tong tien",
            "tổng thanh toán",
            "tong thanh toan",
            "số tiền",
            "so tien",
            "amount",
            "total",
        ),
        required=False,
        type=ColumnType.MONEY,
    ),
    "note": ColumnSpec(
        synonyms=("ghi chú", "ghi chu", "diễn giải", "dien giai", "note", "remarks"),
        required=False,
        type=ColumnType.STR,
    ),
}


class ColumnMappingCandidate(BaseModel):
    """Single detected column header mapped to a logical profile field with confidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    logical_field: str
    col_index: int
    col_letter: str
    header_raw: str
    header_normalized: str
    confidence: StrictDecimal
    match_kind: Literal["exact", "fuzzy"]
    inferred_type: ColumnType
    required: bool = False


class HeaderDetectionResult(BaseModel):
    """Result of scanning a worksheet to locate the header row and map columns."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    header_row: int | None = None
    mappings: tuple[ColumnMappingCandidate, ...] = ()
    unmapped_headers: tuple[str, ...] = ()
    missing_required: tuple[str, ...] = ()
    matched_count: int = 0
    required_matched_count: int = 0
    total_confidence: StrictDecimal = Decimal("0")


class SheetInspectReport(BaseModel):
    """Inspection report for a single worksheet or CSV grid."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sheet_name: str
    sheet_index: int
    row_count: int
    col_count: int
    trimmed_blank_rows: int = 0
    trimmed_blank_cols: int = 0
    merged_range_count: int = 0
    uncalculated_formula_count: int = 0
    error_cell_count: int = 0
    header_detection: HeaderDetectionResult


class SourceInspectResult(BaseModel):
    """Full output of `inspect_source()` used by `vninv profile inspect`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file_path: str
    file_format: Literal["xlsx", "xlsm", "csv", "xls", "unknown"]
    encoding_used: str | None = None
    csv_delimiter: str | None = None
    inferred_role: SourceRole
    selected_sheet: str | None = None
    sheets: tuple[SheetInspectReport, ...] = ()
    findings: tuple[Finding, ...] = ()
    suggested_profile: SourceProfile | None = None
    suggested_yaml: str = ""


def load_profile_from_yaml(yaml_text: str, *, source_name: str = "<yaml>") -> SourceProfile:
    """Parse YAML text via `yaml.safe_load` and validate into a frozen `SourceProfile`."""
    try:
        raw_obj: Any = yaml.safe_load(yaml_text)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"Invalid YAML syntax in '{source_name}': {exc}") from exc

    if not isinstance(raw_obj, dict):
        raise ConfigurationError(
            f"Profile '{source_name}' must deserialize to a YAML mapping/object."
        )

    try:
        return SourceProfile.model_validate(raw_obj)
    except ValidationError as exc:
        raise ConfigurationError(
            f"Profile schema validation failed in '{source_name}': {exc}"
        ) from exc


def load_profile(path: str | Path) -> SourceProfile:
    """Load and strictly validate a YAML column profile from disk using `yaml.safe_load`."""
    resolved = Path(path)
    try:
        content = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigurationError(f"Cannot read profile file '{resolved}': {exc}") from exc
    return load_profile_from_yaml(content, source_name=str(resolved))


def dump_profile_yaml(profile: SourceProfile) -> str:
    """Serialize a `SourceProfile` to deterministic YAML guaranteed valid under `load_profile`."""
    data = profile.model_dump(mode="json")
    return str(
        yaml.safe_dump(
            data,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
            width=100,
        )
    )


def detect_header_row(
    grid: SheetGrid,
    columns: dict[str, ColumnSpec],
    *,
    scan_rows: int = 30,
    min_match: int = 3,
    fuzzy_threshold: Decimal = DEFAULT_FUZZY_HEADER_THRESHOLD,
    pinned_row: int | None = None,
) -> HeaderDetectionResult:
    """Scan up to `scan_rows` rows, normalize Vietnamese text, and match header synonyms."""
    limit = pinned_row if pinned_row is not None else scan_rows
    expanded = build_header_expanded_rows(grid, limit)
    if pinned_row is not None:
        expanded = [pair for pair in expanded if pair[0] == pinned_row]

    norm_synonyms: dict[str, tuple[str, ...]] = {
        field: tuple(norm for syn in spec.synonyms if (norm := normalize_text(syn)))
        for field, spec in columns.items()
    }

    best_score: tuple[int, int, Decimal, int] | None = None
    best_row_idx: int | None = None
    best_row_vals: list[Any] = []
    best_candidates: list[ColumnMappingCandidate] = []

    for r_idx, row_vals in expanded:
        headers: list[tuple[int, str, str]] = []
        for c_idx, val in enumerate(row_vals, start=1):
            if val is None:
                continue
            raw_text = str(val).strip()
            if not raw_text:
                continue
            norm = normalize_text(raw_text)
            if norm:
                headers.append((c_idx, raw_text, norm))
        if not headers:
            continue

        scored_pairs: list[
            tuple[int, Decimal, int, str, int, str, str, Literal["exact", "fuzzy"]]
        ] = []
        for field_name, syns in norm_synonyms.items():
            for c_idx, raw_text, h_norm in headers:
                if h_norm in syns:
                    scored_pairs.append(
                        (1, Decimal("100"), -c_idx, field_name, c_idx, raw_text, h_norm, "exact")
                    )
                    continue
                best_ratio = Decimal("0")
                for syn in syns:
                    with money_context():
                        score = Decimal(str(fuzz.ratio(h_norm, syn)))
                    if score > best_ratio:
                        best_ratio = score
                if best_ratio >= fuzzy_threshold:
                    scored_pairs.append(
                        (0, best_ratio, -c_idx, field_name, c_idx, raw_text, h_norm, "fuzzy")
                    )

        scored_pairs.sort(key=lambda item: (-item[0], -item[1], -item[2], item[3]))
        used_fields: set[str] = set()
        used_cols: set[int] = set()
        chosen: list[ColumnMappingCandidate] = []
        total_conf = Decimal("0")

        for _, conf, _, field_name, c_idx, raw_text, h_norm, match_kind in scored_pairs:
            if field_name in used_fields or c_idx in used_cols:
                continue
            used_fields.add(field_name)
            used_cols.add(c_idx)
            spec = columns[field_name]
            chosen.append(
                ColumnMappingCandidate(
                    logical_field=field_name,
                    col_index=c_idx,
                    col_letter=get_column_letter(c_idx),
                    header_raw=raw_text,
                    header_normalized=h_norm,
                    confidence=conf,
                    match_kind=match_kind,
                    inferred_type=spec.type,
                    required=spec.required,
                )
            )
            total_conf += conf

        req_matched = sum(1 for item in chosen if item.required)
        rank = (req_matched, len(chosen), total_conf, -r_idx)
        if best_score is None or rank > best_score:
            best_score = rank
            best_row_idx = r_idx
            best_row_vals = row_vals
            best_candidates = sorted(chosen, key=lambda c: c.col_index)

    effective_min = 1 if pinned_row is not None else min_match
    if best_row_idx is None or len(best_candidates) < effective_min:
        return HeaderDetectionResult(
            header_row=None,
            mappings=(),
            unmapped_headers=(),
            missing_required=tuple(f for f, s in columns.items() if s.required),
            matched_count=0,
            required_matched_count=0,
            total_confidence=Decimal("0"),
        )

    mapped_cols = {item.col_index for item in best_candidates}
    mapped_fields = {item.logical_field for item in best_candidates}
    unmapped = tuple(
        str(val).strip()
        for c_idx, val in enumerate(best_row_vals, start=1)
        if c_idx not in mapped_cols and val is not None and str(val).strip()
    )
    missing_req = tuple(
        f for f, spec in columns.items() if spec.required and f not in mapped_fields
    )
    total_conf = sum((item.confidence for item in best_candidates), start=Decimal("0"))

    return HeaderDetectionResult(
        header_row=best_row_idx,
        mappings=tuple(best_candidates),
        unmapped_headers=unmapped,
        missing_required=missing_req,
        matched_count=len(best_candidates),
        required_matched_count=sum(1 for item in best_candidates if item.required),
        total_confidence=total_conf,
    )


def _infer_source_role(
    mappings: tuple[ColumnMappingCandidate, ...],
    grid: SheetGrid | None,
) -> SourceRole:
    fields = {m.logical_field for m in mappings}
    if "request_no" in fields:
        return SourceRole.INVOICE_REQUEST
    if "tax_code" in fields or "invoice_no" in fields or "series" in fields:
        return SourceRole.STANDARD_TABLE
    if "airline" in fields and "company" not in fields:
        return SourceRole.AIRLINE_STATEMENT
    if grid is not None:
        has_total_marker = any(
            isinstance(cell, str) and normalize_text(cell).startswith("tong cong")
            for row in grid.rows
            for cell in row
        )
        if has_total_marker and ("booking_code" in fields or "ticket_no" in fields):
            return SourceRole.MONTHLY_SHEET
    if "booking_code" in fields and "customer" not in fields:
        return SourceRole.AIRLINE_STATEMENT
    if "booking_code" in fields or "ticket_no" in fields:
        return SourceRole.MONTHLY_SHEET
    return SourceRole.GENERIC


def _build_suggested_profile(
    file_path: Path,
    role: SourceRole,
    selected_report: SheetInspectReport,
    catalog: dict[str, ColumnSpec],
) -> SourceProfile:
    header_det = selected_report.header_detection
    cols: dict[str, ColumnSpec] = {}
    for cand in header_det.mappings:
        base_spec = catalog.get(cand.logical_field)
        existing_syns = list(base_spec.synonyms) if base_spec is not None else []
        raw_lower = cand.header_raw.strip().lower()
        syns = [raw_lower] if raw_lower and raw_lower not in existing_syns else []
        syns.extend(existing_syns)
        if not syns:
            syns = [cand.header_normalized or cand.logical_field]
        is_req = cand.logical_field in {"amount", "booking_code", "invoice_no", "request_no"}
        cols[cand.logical_field] = ColumnSpec(
            synonyms=tuple(syns[:8]),
            required=is_req,
            type=cand.inferred_type,
        )

    if not cols:
        cols["amount"] = catalog["amount"]

    group_by: Literal["invoice_block", "none", "column"] = "invoice_block"
    group_column: str | None = None
    if role == SourceRole.INVOICE_REQUEST and "request_no" in cols:
        group_by = "column"
        group_column = "request_no"
    elif role in (SourceRole.STANDARD_TABLE, SourceRole.AIRLINE_STATEMENT):
        group_by = "none"

    row_rules = RowRulesConfig(
        group_by=group_by,
        group_column=group_column,
        header_row=header_det.header_row,
    )
    sheet_ref: str | int = selected_report.sheet_name if selected_report.sheet_index > 0 else "auto"
    return SourceProfile(
        name=f"inspected_{file_path.stem}",
        role=role,
        sheet=sheet_ref,
        header_detect=HeaderDetectConfig(scan_rows=30, min_match=min(3, len(cols))),
        columns=cols,
        row_rules=row_rules,
    )


def inspect_source(
    path: str | Path,
    *,
    role: SourceRole | None = None,
    profile: SourceProfile | None = None,
    scan_rows: int = 30,
    sheet: str | int | None = None,
) -> SourceInspectResult:
    """Inspect Excel/CSV, detect headers/mappings, surface S001/P010 warnings, and emit YAML."""
    resolved = Path(path)
    workbook = read_spreadsheet(resolved)
    findings: list[Finding] = list(workbook.findings)
    catalog = dict(profile.columns) if profile is not None else dict(DEFAULT_FIELD_CATALOG)
    min_match = profile.header_detect.min_match if profile is not None else 2

    if not workbook.sheets:
        inferred = role or (profile.role if profile is not None else SourceRole.GENERIC)
        return SourceInspectResult(
            file_path=str(resolved),
            file_format=workbook.file_format,
            encoding_used=workbook.encoding_used,
            csv_delimiter=workbook.csv_delimiter,
            inferred_role=inferred,
            findings=tuple(findings),
        )

    reports: list[SheetInspectReport] = []
    grid_by_name: dict[str, SheetGrid] = {}
    for grid in workbook.sheets:
        grid_by_name[grid.name] = grid
        det = detect_header_row(
            grid,
            catalog,
            scan_rows=scan_rows,
            min_match=min_match,
            pinned_row=profile.row_rules.header_row if profile is not None else None,
        )
        max_cols = max((len(r) for r in grid.rows), default=0)
        reports.append(
            SheetInspectReport(
                sheet_name=grid.name,
                sheet_index=grid.index,
                row_count=len(grid.rows),
                col_count=max_cols,
                trimmed_blank_rows=grid.trimmed_blank_rows,
                trimmed_blank_cols=grid.trimmed_blank_cols,
                merged_range_count=len(grid.merged_ranges),
                uncalculated_formula_count=len(grid.uncalculated_formula_cells),
                error_cell_count=len(grid.error_cells),
                header_detection=det,
            )
        )

    selected_report: SheetInspectReport
    if isinstance(sheet, int) and 0 <= sheet < len(reports):
        selected_report = reports[sheet]
    elif isinstance(sheet, str):
        matched_reports = [r for r in reports if r.sheet_name == sheet]
        selected_report = matched_reports[0] if matched_reports else reports[0]
    else:
        selected_report = max(
            reports,
            key=lambda r: (
                1 if r.header_detection.header_row is not None else 0,
                r.header_detection.matched_count,
                r.header_detection.total_confidence,
                r.row_count,
                -r.sheet_index,
            ),
        )

    selected_grid = grid_by_name[selected_report.sheet_name]
    inferred_role = role or (
        profile.role
        if profile is not None
        else _infer_source_role(selected_report.header_detection.mappings, selected_grid)
    )

    suggested_profile: SourceProfile
    if profile is not None:
        suggested_profile = profile
    else:
        suggested_profile = _build_suggested_profile(
            resolved, inferred_role, selected_report, catalog
        )

    if selected_report.header_detection.header_row is None:
        findings.append(
            build_finding(
                "S002_HEADER_NOT_FOUND",
                evidence={"sheet": selected_report.sheet_name, "scan_rows": str(scan_rows)},
                source_ref=f"{resolved.name}#{selected_report.sheet_name}",
            )
        )
    else:
        dry_profile = suggested_profile.model_copy(update={"sheet": selected_report.sheet_name})
        dry_run = extract_rows_from_workbook(workbook, dry_profile)
        seen = {(f.code, f.source_ref, f.message_en) for f in findings}
        for item in dry_run.findings:
            sig = (item.code, item.source_ref, item.message_en)
            if sig not in seen:
                seen.add(sig)
                findings.append(item)

    suggested_yaml = dump_profile_yaml(suggested_profile)
    return SourceInspectResult(
        file_path=str(resolved),
        file_format=workbook.file_format,
        encoding_used=workbook.encoding_used,
        csv_delimiter=workbook.csv_delimiter,
        inferred_role=inferred_role,
        selected_sheet=selected_report.sheet_name,
        sheets=tuple(reports),
        findings=tuple(findings),
        suggested_profile=suggested_profile,
        suggested_yaml=suggested_yaml,
    )
