"""Read-only leak verifier (`verify_leak`) for privacy shadow outputs (Commit 1 scope)."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl

from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.einvoice.xml_safe import local_name, parse_xml_safe
from vn_invoice_mcp.shadow.manifest import (
    LEAK_REPORT_FILENAME,
    MANIFEST_FILENAME,
    sha256_bytes,
    sha256_file,
)
from vn_invoice_mcp.shadow.models import LeakIssue, LeakReport, RegenCandidate
from vn_invoice_mcp.shadow.privacy import (
    ProfileLeakError,
    RealReference,
    amount_bucket_label,
    decimal_div,
    is_real_cccd,
    is_real_mst,
    normalize,
    scan_profile_for_leaks,
    to_decimal_safe,
)
from vn_invoice_mcp.shadow.vocab import is_vocab_token, tokenize_text

_DATA_EXTENSIONS = frozenset(
    {".xml", ".xlsx", ".xlsm", ".csv", ".db", ".sqlite", ".sqlite3", ".sql"}
)
_SKIP_FILENAMES = frozenset({MANIFEST_FILENAME, "ground_truth.json", LEAK_REPORT_FILENAME})

_CODE_COL_SHAPE_RE = re.compile(r"^[A-Za-z]{2,8}[-_/]?\d{3,12}$")
_DIGITS_10_RE = re.compile(r"(?<!\d)(\d{10}(?:-\d{3})?)(?!\d)")
_DIGITS_12_RE = re.compile(r"(?<!\d)(\d{12})(?!\d)")

_FREE_TEXT_HINTS = (
    "ten",
    "name",
    "company",
    "customer",
    "buyer",
    "seller",
    "address",
    "dia chi",
    "dchi",
    "desc",
    "mo ta",
    "thhdvu",
    "note",
    "ghi chu",
    "remark",
    "dien giai",
)
_CATEGORY_HINTS = ("status", "category", "vendor", "loai", "kind", "hang", "airline", "pban")
_DATE_HINTS = ("date", "ngay", "nlap")
_AMOUNT_HINTS = ("amount", "total", "tien", "price", "gia", "tgtttbso", "thtien")
_XML_FREE_TEXT_TAGS = frozenset({"Ten", "DChi", "THHDVu", "GhiChu", "HVTNMHang"})
_XML_ID_TAGS = frozenset({"MST", "SDThoai", "DCTDTu", "STKNHang", "CCCD", "CMND"})


@dataclass(frozen=True, slots=True)
class _TabularView:
    label: str
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]


def _has_hint(col_name: str, hints: tuple[str, ...]) -> bool:
    norm = normalize(col_name)
    return any(h in norm for h in hints)


def _is_code_value(text: str) -> bool:
    return _CODE_COL_SHAPE_RE.fullmatch(text.strip()) is not None


def _read_csv_view(path: Path, rel_label: str) -> _TabularView | None:
    raw = path.read_text(encoding="utf-8", errors="replace")
    parsed = list(csv.reader(io.StringIO(raw)))
    if not parsed:
        return None
    cols = tuple(str(c) for c in parsed[0])
    rows = tuple(tuple(cell for cell in r) for r in parsed[1:])
    return _TabularView(label=rel_label, columns=cols, rows=rows)


def _read_xlsx_views(path: Path, rel_label: str) -> list[_TabularView]:
    views: list[_TabularView] = []
    wb: Any = None
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True, keep_links=False)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            all_rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
            if not all_rows:
                continue
            cols = tuple(
                str(c) if c is not None else f"col_{i + 1:02d}" for i, c in enumerate(all_rows[0])
            )
            views.append(
                _TabularView(
                    label=f"{rel_label}#{sheet_name}",
                    columns=cols,
                    rows=tuple(all_rows[1:]),
                )
            )
    finally:
        if wb is not None:
            wb.close()
    return views


def _read_sqlite_views(path: Path, rel_label: str) -> list[_TabularView]:
    views: list[_TabularView] = []
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        t_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
        for (t_name_raw,) in t_rows:
            t_name = str(t_name_raw)
            if t_name == "__shadow_manifest__":
                continue
            quoted = '"' + t_name.replace('"', '""') + '"'
            cur = conn.execute(f"SELECT * FROM {quoted}")
            cols = tuple(str(d[0]) for d in (cur.description or ()))
            rows = tuple(tuple(r) for r in cur.fetchall())
            views.append(_TabularView(label=f"{rel_label}#{t_name}", columns=cols, rows=rows))
    return views


def _check_real_ids_in_text(text: str) -> bool:
    for match in _DIGITS_10_RE.finditer(text):
        if is_real_mst(match.group(1)):
            return True
    return any(is_real_cccd(match.group(1)) for match in _DIGITS_12_RE.finditer(text))


def _scan_cell(
    *,
    table_label: str,
    col_alias: str,
    row_index: int,
    raw_value: object,
    is_free_text: bool,
    short_sensitive: frozenset[str],
    long_sensitive: tuple[str, ...],
    real: RealReference,
    failures: list[LeakIssue],
    regen_candidates: list[RegenCandidate],
    rare_phrase_hits: list[int],
    code_hits: list[int],
) -> None:
    if raw_value is None:
        return
    raw_text = str(raw_value).strip()
    if not raw_text:
        return
    norm = normalize(raw_text)
    if not norm:
        return

    # Check 3: real MST / real CCCD
    if _check_real_ids_in_text(raw_text):
        failures.append(
            LeakIssue(
                code="LK006_REAL_TAX_OR_CCCD_ID",
                severity="ERROR",
                table_or_file=table_label,
                column=col_alias,
                row_index=row_index,
                detail="Real MST or CCCD identifier detected",
            )
        )

    # Check 2 (high-entropy ID exact match)
    if norm in real.real_high_entropy_ids:
        failures.append(
            LeakIssue(
                code="LK002_HIGH_ENTROPY_ID_MATCH",
                severity="ERROR",
                table_or_file=table_label,
                column=col_alias,
                row_index=row_index,
                detail="High-entropy identifier matches real data",
            )
        )

    # Check 1: raw sensitive value match (<8 exact leaf, >=8 substring)
    if norm in short_sensitive or any(sub in norm for sub in long_sensitive):
        failures.append(
            LeakIssue(
                code="LK001_RAW_SENSITIVE_VALUE",
                severity="ERROR",
                table_or_file=table_label,
                column=col_alias,
                row_index=row_index,
                detail="Normalized value matches a real sensitive value",
            )
        )

    # Code-shape column/value rule: exact collision -> regen_candidates (do NOT apply 2a).
    if _is_code_value(raw_text):
        if norm in real.real_code_values:
            code_hits[0] += 1
            regen_candidates.append(
                RegenCandidate(
                    table_or_file=table_label,
                    row_index=row_index,
                    column=col_alias,
                    reason_code="LK005_CODE_PATTERN_COLLISION",
                )
            )
        return

    # Check 2 (2-layer rule on free-text columns)
    if is_free_text:
        tokens = tokenize_text(raw_text)
        oov_tokens = [tok for tok in tokens if not is_vocab_token(tok)]
        if any(tok in real.sensitive_tokens for tok in oov_tokens):
            failures.append(
                LeakIssue(
                    code="LK003_OOV_TOKEN_LEAK",
                    severity="ERROR",
                    table_or_file=table_label,
                    column=col_alias,
                    row_index=row_index,
                    detail="Out-of-vocabulary token matches real sensitive data",
                )
            )
        elif tokens and norm in real.rare_phrases:
            rare_phrase_hits[0] += 1
            regen_candidates.append(
                RegenCandidate(
                    table_or_file=table_label,
                    row_index=row_index,
                    column=col_alias,
                    reason_code="LK004_RARE_VOCAB_PHRASE",
                )
            )


def _scan_tabular_view(
    view: _TabularView,
    real: RealReference,
    short_sensitive: frozenset[str],
    long_sensitive: tuple[str, ...],
    failures: list[LeakIssue],
    warnings: list[LeakIssue],
    regen_candidates: list[RegenCandidate],
) -> None:
    col_aliases = [f"col_{idx + 1:02d}" for idx in range(len(view.columns))]
    free_text_flags = [_has_hint(col, _FREE_TEXT_HINTS) for col in view.columns]
    cat_idx = next((i for i, c in enumerate(view.columns) if _has_hint(c, _CATEGORY_HINTS)), None)
    date_idx = next((i for i, c in enumerate(view.columns) if _has_hint(c, _DATE_HINTS)), None)
    amt_idx = next((i for i, c in enumerate(view.columns) if _has_hint(c, _AMOUNT_HINTS)), None)

    rare_phrase_hits = [0]
    code_hits = [0]
    triple_hits = 0
    total_rows = len(view.rows)

    for r_idx, row in enumerate(view.rows):
        for c_idx, cell in enumerate(row):
            if c_idx >= len(col_aliases):
                continue
            _scan_cell(
                table_label=view.label,
                col_alias=col_aliases[c_idx],
                row_index=r_idx,
                raw_value=cell,
                is_free_text=free_text_flags[c_idx],
                short_sensitive=short_sensitive,
                long_sensitive=long_sensitive,
                real=real,
                failures=failures,
                regen_candidates=regen_candidates,
                rare_phrase_hits=rare_phrase_hits,
                code_hits=code_hits,
            )

        # Check 5: rare triple (category, period, amount_bin)
        if cat_idx is not None and date_idx is not None and amt_idx is not None:
            cv = row[cat_idx] if cat_idx < len(row) else None
            dv_raw = row[date_idx] if date_idx < len(row) else None
            av_raw = row[amt_idx] if amt_idx < len(row) else None
            if cv is not None and dv_raw is not None and av_raw is not None:
                parsed_d = parse_date(str(dv_raw), warn_ambiguous=False).value
                dec_a = to_decimal_safe(av_raw)
                if parsed_d is not None and dec_a is not None:
                    triple = (
                        normalize(cv),
                        f"{parsed_d.year}-{parsed_d.month:02d}",
                        amount_bucket_label(dec_a),
                    )
                    if triple in real.rare_triples:
                        triple_hits += 1
                        regen_candidates.append(
                            RegenCandidate(
                                table_or_file=view.label,
                                row_index=r_idx,
                                column=None,
                                reason_code="LK008_RARE_TRIPLE_MATCH",
                            )
                        )

    if total_rows > 0:
        denom = Decimal(total_rows)
        if rare_phrase_hits[0] > 0:
            warnings.append(
                LeakIssue(
                    code="LK004_RARE_VOCAB_PHRASE",
                    severity="WARN",
                    table_or_file=view.label,
                    rate=decimal_div(Decimal(rare_phrase_hits[0]), denom),
                    detail="In-vocabulary phrase matches rare real phrase (count < k)",
                )
            )
        if code_hits[0] > 0:
            warnings.append(
                LeakIssue(
                    code="LK005_CODE_PATTERN_COLLISION",
                    severity="WARN",
                    table_or_file=view.label,
                    rate=decimal_div(Decimal(code_hits[0]), denom),
                    detail="Code-shaped value collided with real code value",
                )
            )
        if triple_hits > 0:
            warnings.append(
                LeakIssue(
                    code="LK008_RARE_TRIPLE_MATCH",
                    severity="WARN",
                    table_or_file=view.label,
                    rate=decimal_div(Decimal(triple_hits), denom),
                    detail="Triple (category, period, amount_bin) matches rare real group",
                )
            )


def _scan_xml_file(
    path: Path,
    rel_label: str,
    real: RealReference,
    short_sensitive: frozenset[str],
    long_sensitive: tuple[str, ...],
    failures: list[LeakIssue],
    warnings: list[LeakIssue],
    regen_candidates: list[RegenCandidate],
) -> None:
    safe = parse_xml_safe(path.read_bytes(), source_ref=rel_label)
    if not safe.ok or safe.root is None:
        return
    rare_phrase_hits = [0]
    code_hits = [0]
    idx = 0
    for elem in safe.root.iter():
        text = (elem.text or "").strip()
        if not text:
            continue
        lname = local_name(elem)
        if lname in _XML_FREE_TEXT_TAGS or lname in _XML_ID_TAGS:
            _scan_cell(
                table_label=rel_label,
                col_alias=f"tag_{lname}",
                row_index=idx,
                raw_value=text,
                is_free_text=lname in _XML_FREE_TEXT_TAGS,
                short_sensitive=short_sensitive,
                long_sensitive=long_sensitive,
                real=real,
                failures=failures,
                regen_candidates=regen_candidates,
                rare_phrase_hits=rare_phrase_hits,
                code_hits=code_hits,
            )
            idx += 1
    if rare_phrase_hits[0] > 0:
        warnings.append(
            LeakIssue(
                code="LK004_RARE_VOCAB_PHRASE",
                severity="WARN",
                table_or_file=rel_label,
                rate=Decimal("1"),
                detail="XML contains in-vocabulary phrase matching rare real phrase",
            )
        )


def _scan_sql_text(
    path: Path,
    rel_label: str,
    real: RealReference,
    short_sensitive: frozenset[str],
    long_sensitive: tuple[str, ...],
    failures: list[LeakIssue],
) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    norm = normalize(text)
    if _check_real_ids_in_text(text):
        failures.append(
            LeakIssue(
                code="LK006_REAL_TAX_OR_CCCD_ID",
                severity="ERROR",
                table_or_file=rel_label,
                detail="Real MST or CCCD identifier detected in SQL file",
            )
        )
    if any(sub in norm for sub in long_sensitive):
        failures.append(
            LeakIssue(
                code="LK001_RAW_SENSITIVE_VALUE",
                severity="ERROR",
                table_or_file=rel_label,
                detail="SQL file contains normalized real sensitive substring",
            )
        )
    # Token-level OOV check for SQL dumps.
    for tok in tokenize_text(text):
        if not is_vocab_token(tok) and tok in real.sensitive_tokens:
            failures.append(
                LeakIssue(
                    code="LK003_OOV_TOKEN_LEAK",
                    severity="ERROR",
                    table_or_file=rel_label,
                    detail="SQL file contains out-of-vocabulary token matching real data",
                )
            )
            break
    if norm in short_sensitive:
        failures.append(
            LeakIssue(
                code="LK001_RAW_SENSITIVE_VALUE",
                severity="ERROR",
                table_or_file=rel_label,
                detail="SQL file matches real sensitive value",
            )
        )


def _canonical_report_json(payload: dict[str, Any]) -> str:
    return unicodedata.normalize(
        "NFC",
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
    )


def _dedupe_issues(items: Sequence[LeakIssue]) -> tuple[LeakIssue, ...]:
    seen: set[tuple[str, str, str, str | None, int | None]] = set()
    result: list[LeakIssue] = []
    for item in sorted(
        items,
        key=lambda x: (x.code, x.table_or_file, x.column or "", x.row_index or -1),
    ):
        key = (item.code, item.severity, item.table_or_file, item.column, item.row_index)
        if key not in seen:
            seen.add(key)
            result.append(item)
    return tuple(result)


def verify_leak(
    shadow_dir: Path | str,
    real: RealReference,
    k: int = 5,
) -> LeakReport:
    """Read-only 5-condition leak check writing canonical `leak_report.json` with SHA-256."""
    del k  # Rare thresholds are frozen inside `real` produced by `profile_sources(k=...)`.
    root = Path(shadow_dir)
    manifest_path = root / MANIFEST_FILENAME
    manifest_sha = sha256_file(manifest_path) if manifest_path.is_file() else ""

    short_sens = frozenset(
        norm for val in real.sensitive_values if (norm := normalize(val)) and len(norm) < 8
    )
    long_sens = tuple(
        sorted(norm for val in real.sensitive_values if (norm := normalize(val)) and len(norm) >= 8)
    )

    failures: list[LeakIssue] = []
    warnings: list[LeakIssue] = []
    regen_candidates: list[RegenCandidate] = []

    for child in sorted(root.rglob("*")):
        if not child.is_file():
            continue
        rel_posix = child.relative_to(root).as_posix()
        if rel_posix in _SKIP_FILENAMES:
            continue

        # Check 4: profile.json via pre-write profile scanner
        if child.name == "profile.json":
            try:
                payload = json.loads(child.read_text(encoding="utf-8"))
                scan_profile_for_leaks(payload, real=real)
            except (OSError, json.JSONDecodeError, ProfileLeakError):
                failures.append(
                    LeakIssue(
                        code="LK007_PROFILE_LEAK",
                        severity="ERROR",
                        table_or_file=rel_posix,
                        detail="profile.json failed leak scanner validation",
                    )
                )
            continue

        ext = child.suffix.lower()
        if ext not in _DATA_EXTENSIONS:
            continue

        if ext == ".csv":
            view = _read_csv_view(child, rel_posix)
            if view is not None:
                _scan_tabular_view(
                    view, real, short_sens, long_sens, failures, warnings, regen_candidates
                )
        elif ext in (".xlsx", ".xlsm"):
            for view in _read_xlsx_views(child, rel_posix):
                _scan_tabular_view(
                    view, real, short_sens, long_sens, failures, warnings, regen_candidates
                )
        elif ext in (".db", ".sqlite", ".sqlite3"):
            for view in _read_sqlite_views(child, rel_posix):
                _scan_tabular_view(
                    view, real, short_sens, long_sens, failures, warnings, regen_candidates
                )
        elif ext == ".xml":
            _scan_xml_file(
                child, rel_posix, real, short_sens, long_sens, failures, warnings, regen_candidates
            )
        elif ext == ".sql":
            _scan_sql_text(child, rel_posix, real, short_sens, long_sens, failures)

    dedup_failures = _dedupe_issues(failures)
    dedup_warnings = _dedupe_issues(warnings)
    dedup_regen = tuple(
        sorted(
            set(
                (c.table_or_file, c.row_index, c.column or "", c.reason_code)
                for c in regen_candidates
            )
        )
    )
    regen_models = tuple(
        RegenCandidate(
            table_or_file=t,
            row_index=r,
            column=col or None,
            reason_code=code,
        )
        for t, r, col, code in dedup_regen
    )

    base_report = LeakReport(
        passed=len(dedup_failures) == 0,
        manifest_sha256=manifest_sha,
        warnings=dedup_warnings,
        failures=dedup_failures,
        regen_candidates=regen_models,
    )
    unsigned_dict = base_report.model_dump(mode="json")
    unsigned_dict.pop("report_sha256", None)
    unsigned_canonical = _canonical_report_json(unsigned_dict)
    report_sha = sha256_bytes(unsigned_canonical.encode("utf-8"))

    signed_report = base_report.model_copy(update={"report_sha256": report_sha})
    report_path = root / LEAK_REPORT_FILENAME
    report_path.write_text(
        _canonical_report_json(signed_report.model_dump(mode="json")),
        encoding="utf-8",
        newline="\n",
    )
    return signed_report
