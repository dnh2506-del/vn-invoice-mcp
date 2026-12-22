"""Read-only leak verifier (`verify_leak`) for privacy shadow outputs (Commit 1 scope)."""

from __future__ import annotations

import contextlib
import csv
import io
import json
import re
import shutil
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
from pydantic import BaseModel, ConfigDict

from vn_invoice_mcp.audit.engine import audit_invoices
from vn_invoice_mcp.audit.rules import AuditConfig
from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.core.errors import SecurityBoundaryError
from vn_invoice_mcp.einvoice.loader import LoadOptions, load_invoices
from vn_invoice_mcp.einvoice.xml_safe import local_name, parse_xml_safe
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.models.invoice import StrictDecimal
from vn_invoice_mcp.shadow.gen_numeric import DEFAULT_REFERENCE_DATE
from vn_invoice_mcp.shadow.manifest import (
    LEAK_REPORT_FILENAME,
    MANIFEST_FILENAME,
    read_shadow_manifest,
    sha256_bytes,
    sha256_file,
)
from vn_invoice_mcp.shadow.models import (
    AmountStats,
    LeakIssue,
    LeakReport,
    RegenCandidate,
    ShadowProfile,
)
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
    {".xml", ".xlsx", ".xlsm", ".xls", ".csv", ".db", ".sqlite", ".sqlite3", ".sql"}
)
_SKIP_FILENAMES = frozenset({MANIFEST_FILENAME, "ground_truth.json", LEAK_REPORT_FILENAME})

_CODE_COL_SHAPE_RE = re.compile(r"^[A-Za-z]{2,8}[-_/]?\d{3,12}$")
_DIGITS_10_RE = re.compile(r"(?<!\d)(\d{10}(?:-\d{3})?)(?!\d)")
_DIGITS_12_RE = re.compile(r"(?<!\d)(\d{12})(?!\d)")
_BANK_ACCT_DIGITS_RE = re.compile(r"(?<!\d)(\d{8,19})(?!\d)")
_BHXH_DIGITS_RE = re.compile(r"(?<!\d)(\d(?:[ \t.\-]{0,2}\d){9})(?!\d)")
_ID_SEP_RE = re.compile(r"[ \t.\-]+")
_BHXH_CONTEXT_RE = re.compile(
    r"(?i)\b(?:ma[\s_]*so[\s_]*bhxh|ma[\s_]*bhxh|so[\s_]*so[\s_]*bhxh|"
    r"so[\s_]*bhxh|bhxh[\s_]*(?:id|no|number|code)|"
    r"social[\s_]+insurance[\s_]+(?:no|id|number))\b"
    r"[ \t\"'`:=\\\-><\/#|,;]{1,8}"
    r"(\d(?:[ \t.\-]{0,2}\d){9})(?!\d)"
)
_BANK_CONTEXT_RE = re.compile(
    r"(?i)\b(?:stknhang|stk|so[\s_]+tai[\s_]+khoan|"
    r"account[\s_]+no|account[\s_]+number|bank[\s_]+account|iban)\b"
    r"[ \t\"'`:=\\\-><\/#|,;]{1,8}"
    r"(?:[A-Za-z]{2}\d{2}[ \t.\-]?)?"
    r"(\d(?:[ \t.\-]?\d){7,18})(?!\d)"
)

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
    "noi dung",
    "memo",
    "narration",
    "counterparty",
    "thu huong",
    "doi tac",
    "chu tk",
    "beneficiary",
    "remitter",
    "ho ten",
    "ho va ten",
    "nhan vien",
    "employee",
    "full name",
)
_BANK_ID_HINTS = (
    "stk",
    "account",
    "tai khoan",
    "iban",
    "so tk",
    "tk doi ung",
    "stk nhan luong",
    "tai khoan nhan luong",
)
_BHXH_ID_HINTS = ("bhxh", "social insurance", "so so")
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
    from vn_invoice_mcp.core.text import normalize_text

    norm = normalize_text(col_name)
    return any(h in norm for h in hints)


def _is_code_value(text: str) -> bool:
    return _CODE_COL_SHAPE_RE.fullmatch(text.strip()) is not None


def _split_banner_header(
    table_rows: list[tuple[object, ...]],
) -> tuple[tuple[str, ...], tuple[tuple[object, ...], ...]]:
    header_idx = 0
    first_non_empty = sum(1 for c in table_rows[0] if c is not None and str(c).strip())
    if first_non_empty <= 1 and len(table_rows) >= 2:
        for cand_idx in range(1, min(len(table_rows), 10)):
            cand_non_empty = sum(
                1 for c in table_rows[cand_idx] if c is not None and str(c).strip()
            )
            if cand_non_empty >= 3:
                header_idx = cand_idx
                break
    cols = tuple(
        str(c) if c is not None else f"col_{i + 1:02d}"
        for i, c in enumerate(table_rows[header_idx])
    )
    data_rows = tuple(table_rows[:header_idx]) + tuple(table_rows[header_idx + 1 :])
    return cols, data_rows


def _read_csv_view(path: Path, rel_label: str) -> _TabularView | None:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    parsed: list[tuple[object, ...]] = [tuple(r) for r in csv.reader(io.StringIO(raw))]
    if not parsed:
        return None
    cols, rows = _split_banner_header(parsed)
    return _TabularView(label=rel_label, columns=cols, rows=rows)


def _read_html_xls_view(path: Path, rel_label: str) -> _TabularView | None:
    import lxml.etree as etree

    raw_bytes = path.read_bytes()
    if raw_bytes.startswith(b"\xd0\xcf\x11\xe0"):
        return None
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    low = text.lstrip()[:512].lower()
    if not any(tok in low for tok in ("<html", "<table", "<!doctype")):
        return None
    wrapped = text if "<html" in text.lower() else f"<div>{text}</div>"
    parser = etree.HTMLParser(recover=True, encoding="utf-8")
    root = etree.fromstring(wrapped.encode("utf-8"), parser=parser)
    etree.strip_elements(root, "script", "style", "iframe", "link", "object", with_tail=False)
    table_rows: list[tuple[object, ...]] = []
    for tr in root.xpath("//tr"):
        if tr.xpath(".//table"):
            continue
        cells = tr.xpath("./th | ./td")
        if not cells:
            continue
        table_rows.append(tuple("".join(str(part) for part in c.itertext()).strip() for c in cells))
    if not table_rows:
        return None
    cols, rows = _split_banner_header(table_rows)
    return _TabularView(label=rel_label, columns=cols, rows=rows)


def _read_xlsx_views(path: Path, rel_label: str) -> list[_TabularView]:
    views: list[_TabularView] = []
    wb: Any = None
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True, keep_links=False)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            all_rows: list[tuple[object, ...]] = [tuple(r) for r in ws.iter_rows(values_only=True)]
            if not all_rows:
                continue
            cols, data_rows = _split_banner_header(all_rows)
            views.append(
                _TabularView(
                    label=f"{rel_label}#{sheet_name}",
                    columns=cols,
                    rows=data_rows,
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


def _is_non_synthetic_bank_acct(raw_text: str) -> bool:
    for match in _BANK_ACCT_DIGITS_RE.finditer(raw_text):
        digits = match.group(1)
        if not (digits.startswith("99") or digits.startswith("0000")):
            return True
    return False


def _fold_ascii(text: str) -> str:
    nfc = unicodedata.normalize("NFC", text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", nfc)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def _is_non_synthetic_bhxh_id(raw_text: str) -> bool:
    for match in _BHXH_DIGITS_RE.finditer(raw_text):
        digits = _ID_SEP_RE.sub("", match.group(1))
        if (
            len(digits) == 10
            and digits.isdigit()
            and not (digits.startswith("99") or digits.startswith("0000"))
        ):
            return True
    return False


def _has_contextual_real_bhxh(raw_text: str) -> bool:
    folded = _fold_ascii(raw_text)
    for match in _BHXH_CONTEXT_RE.finditer(folded):
        digits = _ID_SEP_RE.sub("", match.group(1))
        if (
            len(digits) == 10
            and digits.isdigit()
            and not (digits.startswith("99") or digits.startswith("0000"))
        ):
            return True
    return False


def _has_contextual_real_bank_acct(raw_text: str) -> bool:
    folded = _fold_ascii(raw_text)
    for match in _BANK_CONTEXT_RE.finditer(folded):
        digits = _ID_SEP_RE.sub("", match.group(1))
        if (
            8 <= len(digits) <= 19
            and digits.isdigit()
            and not (digits.startswith("99") or digits.startswith("0000"))
        ):
            return True
    return False


def _scan_cell(
    *,
    table_label: str,
    col_alias: str,
    row_index: int,
    raw_value: object,
    is_free_text: bool,
    is_bank_id: bool = False,
    is_bhxh_id: bool = False,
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

    # Check 3b: real non-synthetic bank account / STK in bank ID columns or labeled text
    if (is_bank_id and _is_non_synthetic_bank_acct(raw_text)) or _has_contextual_real_bank_acct(
        raw_text
    ):
        failures.append(
            LeakIssue(
                code="LK010_REAL_BANK_ACCOUNT_OR_REF",
                severity="ERROR",
                table_or_file=table_label,
                column=col_alias,
                row_index=row_index,
                detail="Non-synthetic bank account number detected",
            )
        )

    # Check 3c: real non-synthetic 10-digit BHXH ID in BHXH columns or labeled text
    if (is_bhxh_id and _is_non_synthetic_bhxh_id(raw_text)) or _has_contextual_real_bhxh(raw_text):
        failures.append(
            LeakIssue(
                code="LK011_REAL_BHXH_ID",
                severity="ERROR",
                table_or_file=table_label,
                column=col_alias,
                row_index=row_index,
                detail="Non-synthetic 10-digit BHXH social insurance ID detected",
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
    bank_id_flags = [_has_hint(col, _BANK_ID_HINTS) for col in view.columns]
    bhxh_id_flags = [_has_hint(col, _BHXH_ID_HINTS) for col in view.columns]

    # Also scan column headers/banner labels themselves for real PII/IDs.
    for c_idx, col_text in enumerate(view.columns):
        _scan_cell(
            table_label=view.label,
            col_alias=col_aliases[c_idx],
            row_index=-1,
            raw_value=col_text,
            is_free_text=True,
            is_bank_id=False,
            is_bhxh_id=False,
            short_sensitive=short_sensitive,
            long_sensitive=long_sensitive,
            real=real,
            failures=failures,
            regen_candidates=regen_candidates,
            rare_phrase_hits=[0],
            code_hits=[0],
        )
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
                is_bank_id=bank_id_flags[c_idx],
                is_bhxh_id=bhxh_id_flags[c_idx],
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
        elif ext == ".xls":
            xls_view = _read_html_xls_view(child, rel_posix)
            if xls_view is not None:
                _scan_tabular_view(
                    xls_view, real, short_sens, long_sens, failures, warnings, regen_candidates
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


# ---------------------------------------------------------------------------
# Commit 2: Fidelity verification & safe example publishing
# ---------------------------------------------------------------------------

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


class FidelityThresholds(BaseModel):
    """Frozen statistical fidelity thresholds (relaxed automatically when DP is enabled)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ks_max: StrictDecimal = Decimal("0.05")
    rate_diff_max: StrictDecimal = Decimal("0.02")
    audit_code_diff_max: StrictDecimal = Decimal("0.05")
    dp_ks_relax: StrictDecimal = Decimal("0.20")
    dp_rate_relax: StrictDecimal = Decimal("0.10")


class FidelityCheck(BaseModel):
    """Single named fidelity check outcome with exact metric and threshold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    passed: bool
    actual: StrictDecimal
    threshold: StrictDecimal
    detail: str = ""


class FidelityReport(BaseModel):
    """Complete result returned by `verify_fidelity`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    passed: bool
    dp_relaxed: bool = False
    checks: tuple[FidelityCheck, ...] = ()
    findings: tuple[Finding, ...] = ()


def _ks_at_bin_edges(
    ref_stats: AmountStats,
    shadow_amounts: Sequence[Decimal],
    threshold: Decimal,
) -> tuple[bool, Decimal, int, int]:
    """Compare shadow ECDF vs profile CDF ONLY at `bin_edges` via integer cross-multiplication.

    No interpolation between bin edges. Ties are included via `<= edge` (right-continuous ECDF).
    Returns `(passed, display_stat, max_num, denom)`.
    """
    edges = ref_stats.bin_edges
    ref_counts = ref_stats.bin_counts
    n_ref = sum(ref_counts)
    n_shadow = len(shadow_amounts)
    if n_ref <= 0 or n_shadow <= 0 or len(edges) < 2 or len(ref_counts) != len(edges) - 1:
        return False, Decimal("1"), 1, 1

    sorted_shadow = sorted(shadow_amounts)
    c_ref = 0
    s_idx = 0
    max_num = 0
    denom = n_ref * n_shadow
    for bin_idx in range(len(ref_counts)):
        c_ref += ref_counts[bin_idx]
        if bin_idx == len(ref_counts) - 1:
            s_idx = n_shadow
        else:
            edge_upper = Decimal(edges[bin_idx + 1])
            # Match privacy._bin_index half-open bins [edges[i], edges[i+1]); handles ties cleanly.
            while s_idx < n_shadow and sorted_shadow[s_idx] < edge_upper:
                s_idx += 1
        diff_num = abs(c_ref * n_shadow - s_idx * n_ref)
        if diff_num > max_num:
            max_num = diff_num

    # Threshold check strictly without division: max_num <= threshold * (n_ref * n_shadow).
    passed = Decimal(max_num) <= threshold * Decimal(denom)
    stat_display = decimal_div(Decimal(max_num), Decimal(denom))
    return passed, stat_display, max_num, denom


def _collect_shadow_tabular_views(shadow_dir: Path) -> list[_TabularView]:
    views: list[_TabularView] = []
    for child in sorted(shadow_dir.rglob("*")):
        if not child.is_file():
            continue
        rel = child.relative_to(shadow_dir).as_posix()
        ext = child.suffix.lower()
        if ext == ".csv":
            view = _read_csv_view(child, rel)
            if view is not None:
                views.append(view)
        elif ext in (".xlsx", ".xlsm"):
            views.extend(_read_xlsx_views(child, rel))
        elif ext in (".db", ".sqlite", ".sqlite3"):
            views.extend(_read_sqlite_views(child, rel))
    return views


def _empty_sample_finding(source_ref: str, detail: str) -> Finding:
    return Finding(
        code="SH011_FIDELITY_EMPTY_SAMPLE",
        severity=Severity.ERROR,
        message_vi=f"Mẫu dữ liệu shadow rỗng khi kiểm tra độ trung thực: {detail}.",
        message_en=f"Empty shadow sample during fidelity check: {detail}.",
        source_ref=source_ref,
    )


def verify_fidelity(
    profile: ShadowProfile,
    shadow_dir: Path | str,
    thresholds: FidelityThresholds | None = None,
    *,
    reference_date: date = DEFAULT_REFERENCE_DATE,
) -> FidelityReport:
    """Compare shadow statistical properties strictly against `profile` (no real data needed)."""
    root = Path(shadow_dir)
    thr = thresholds if thresholds is not None else FidelityThresholds()
    dp_on = profile.dp_epsilon is not None
    ks_lim = max(thr.ks_max, thr.dp_ks_relax) if dp_on else thr.ks_max
    rate_lim = max(thr.rate_diff_max, thr.dp_rate_relax) if dp_on else thr.rate_diff_max
    audit_lim = (
        max(thr.audit_code_diff_max, thr.dp_rate_relax) if dp_on else thr.audit_code_diff_max
    )

    checks: list[FidelityCheck] = []
    findings: list[Finding] = []

    views = _collect_shadow_tabular_views(root)
    if profile.tables:
        for tbl_prof in profile.tables:
            matched_view = next(
                (
                    v
                    for v in views
                    if v.label.endswith(f"#{tbl_prof.name}") or tbl_prof.name in v.label
                ),
                views[0] if views else None,
            )
            if matched_view is None or not matched_view.rows:
                findings.append(_empty_sample_finding(tbl_prof.name, "no matching rows found"))
                continue
            col_pos = {name: idx for idx, name in enumerate(matched_view.columns)}
            n_rows = len(matched_view.rows)
            for col_prof in tbl_prof.columns:
                c_idx = col_pos.get(col_prof.name)
                if c_idx is None:
                    continue
                vals = [row[c_idx] if c_idx < len(row) else None for row in matched_view.rows]
                non_null = [v for v in vals if v is not None and str(v).strip() != ""]
                null_rate = decimal_div(Decimal(n_rows - len(non_null)), Decimal(n_rows))
                null_diff = abs(null_rate - col_prof.null_rate)
                checks.append(
                    FidelityCheck(
                        name=f"{tbl_prof.name}.{col_prof.name}.null_rate",
                        passed=null_diff <= rate_lim,
                        actual=null_diff,
                        threshold=rate_lim,
                    )
                )
                norm_seen = [normalize(v) for v in non_null]
                dup_rate = (
                    decimal_div(
                        Decimal(max(0, len(norm_seen) - len(set(norm_seen)))),
                        Decimal(len(non_null)),
                    )
                    if non_null
                    else Decimal("0")
                )
                dup_diff = abs(dup_rate - col_prof.duplicate_rate)
                checks.append(
                    FidelityCheck(
                        name=f"{tbl_prof.name}.{col_prof.name}.duplicate_rate",
                        passed=dup_diff <= rate_lim,
                        actual=dup_diff,
                        threshold=rate_lim,
                    )
                )
                if col_prof.amount_stats is not None:
                    dec_vals = [d for v in non_null if (d := to_decimal_safe(v)) is not None]
                    if not dec_vals:
                        findings.append(
                            _empty_sample_finding(
                                f"{tbl_prof.name}.{col_prof.name}", "no numeric values"
                            )
                        )
                        continue
                    ks_ok, ks_stat, _, _ = _ks_at_bin_edges(col_prof.amount_stats, dec_vals, ks_lim)
                    checks.append(
                        FidelityCheck(
                            name=f"{tbl_prof.name}.{col_prof.name}.amount_ks",
                            passed=ks_ok,
                            actual=ks_stat,
                            threshold=ks_lim,
                            detail="KS evaluated strictly at bin_edges (no interpolation)",
                        )
                    )
                    neg_rate = decimal_div(
                        Decimal(sum(1 for d in dec_vals if d < Decimal("0"))),
                        Decimal(len(dec_vals)),
                    )
                    neg_diff = abs(neg_rate - col_prof.amount_stats.negative_rate)
                    checks.append(
                        FidelityCheck(
                            name=f"{tbl_prof.name}.{col_prof.name}.negative_rate",
                            passed=neg_diff <= rate_lim,
                            actual=neg_diff,
                            threshold=rate_lim,
                        )
                    )

    if profile.xml_structure is not None:
        xml_files = sorted(root.rglob("*.xml"))
        if not xml_files:
            findings.append(_empty_sample_finding("xml", "no XML files found"))
        else:
            loaded = load_invoices(xml_files, LoadOptions(recursive=False))
            if not loaded.invoices:
                findings.append(_empty_sample_finding("xml", "no valid parsed invoices"))
            else:
                if profile.xml_structure.amount_stats is not None:
                    xml_amts = [
                        inv.total_payable
                        for inv in loaded.invoices
                        if inv.total_payable is not None
                    ]
                    if not xml_amts:
                        findings.append(
                            _empty_sample_finding("xml.amount_stats", "no payable totals")
                        )
                    else:
                        ks_ok, ks_stat, _, _ = _ks_at_bin_edges(
                            profile.xml_structure.amount_stats, xml_amts, ks_lim
                        )
                        checks.append(
                            FidelityCheck(
                                name="xml.amount_ks",
                                passed=ks_ok,
                                actual=ks_stat,
                                threshold=ks_lim,
                                detail="KS evaluated strictly at bin_edges (no interpolation)",
                            )
                        )
                audit_res = audit_invoices(
                    loaded.invoices,
                    config=AuditConfig(reference_date=reference_date),
                )
                inv_n = Decimal(len(loaded.invoices))
                actual_counts: Counter[str] = Counter(audit_res.summary.by_code)
                all_codes = sorted(set(profile.xml_structure.audit_code_rates) | set(actual_counts))
                for code in all_codes:
                    ref_rate = profile.xml_structure.audit_code_rates.get(code, Decimal("0"))
                    act_rate = decimal_div(Decimal(actual_counts.get(code, 0)), inv_n)
                    diff = abs(act_rate - ref_rate)
                    checks.append(
                        FidelityCheck(
                            name=f"xml.audit_code.{code}",
                            passed=diff <= audit_lim,
                            actual=diff,
                            threshold=audit_lim,
                        )
                    )

    overall_ok = (not findings) and all(c.passed for c in checks)
    return FidelityReport(
        passed=overall_ok,
        dp_relaxed=dp_on,
        checks=tuple(checks),
        findings=tuple(findings),
    )


def _is_unsafe_manifest_key(key: str) -> bool:
    if not key or "\x00" in key or "\\" in key:
        return True
    if key.startswith("/") or _DRIVE_PREFIX_RE.match(key):
        return True
    return any(part in ("", ".", "..") for part in key.split("/"))


def publish_examples(
    shadow_dir: Path | str,
    examples_dir: Path | str,
    leak_report_path: Path | str | None = None,
) -> Path:
    """Safely publish a verified shadow directory to `examples_dir`, refusing any anomaly."""
    src_root = Path(shadow_dir)
    dst_root = Path(examples_dir)
    report_file = (
        Path(leak_report_path) if leak_report_path is not None else src_root / LEAK_REPORT_FILENAME
    )

    # 1) Destination must not exist OR must be an empty directory.
    if dst_root.exists():
        if not dst_root.is_dir():
            raise SecurityBoundaryError(f"examples_dir is not a directory: {dst_root}")
        if any(dst_root.iterdir()):
            raise SecurityBoundaryError(f"examples_dir is not empty: {dst_root}")

    if not src_root.is_dir():
        raise SecurityBoundaryError(f"shadow_dir does not exist or is not a directory: {src_root}")

    # 2) Validate leak_report.json (no symlink, passed=True, valid canonical report_sha256).
    if not report_file.exists() or report_file.is_symlink() or not report_file.is_file():
        raise SecurityBoundaryError("Missing or invalid leak_report.json")
    try:
        report_payload = json.loads(report_file.read_text(encoding="utf-8"))
        report = LeakReport.model_validate(report_payload)
    except Exception as exc:
        raise SecurityBoundaryError(f"Malformed leak_report.json: {exc}") from exc

    if report.passed is not True:
        raise SecurityBoundaryError("Refusing to publish: leak_report.passed is not True")

    unsigned = dict(report_payload)
    saved_report_sha = str(unsigned.pop("report_sha256", ""))
    expected_report_sha = sha256_bytes(_canonical_report_json(unsigned).encode("utf-8"))
    if not saved_report_sha or saved_report_sha != expected_report_sha:
        raise SecurityBoundaryError("Refusing to publish: leak_report.report_sha256 mismatch")

    # 3) Validate shadow.manifest.json and manifest_sha256 binding.
    manifest_file = src_root / MANIFEST_FILENAME
    if not manifest_file.exists() or manifest_file.is_symlink() or not manifest_file.is_file():
        raise SecurityBoundaryError("Missing or invalid shadow.manifest.json")
    try:
        manifest, manifest_sha = read_shadow_manifest(src_root)
    except Exception as exc:
        raise SecurityBoundaryError(f"Malformed shadow.manifest.json: {exc}") from exc

    if manifest.is_synthetic is not True:
        raise SecurityBoundaryError("Refusing to publish: manifest.is_synthetic is not True")
    if report.manifest_sha256 != manifest_sha:
        raise SecurityBoundaryError("Refusing to publish: leak_report.manifest_sha256 mismatch")

    # 4) Validate manifest keys, reject symlinks, verify exact disk file set and SHA-256 digests.
    for key in manifest.files:
        if _is_unsafe_manifest_key(key):
            raise SecurityBoundaryError(f"Refusing to publish: unsafe manifest key '{key}'")

    disk_files: set[str] = set()
    for entry in src_root.rglob("*"):
        if entry.is_symlink():
            raise SecurityBoundaryError(f"Refusing to publish: symlink detected in {src_root}")
        if entry.is_file():
            disk_files.add(entry.relative_to(src_root).as_posix())

    expected_disk = set(manifest.files.keys()) | {MANIFEST_FILENAME, LEAK_REPORT_FILENAME}
    if disk_files != expected_disk:
        raise SecurityBoundaryError(
            "Refusing to publish: disk file set does not match manifest.files + metadata"
        )

    for rel_key, expected_sha in sorted(manifest.files.items()):
        target = src_root / rel_key
        if sha256_file(target) != expected_sha:
            raise SecurityBoundaryError(f"Refusing to publish: SHA-256 mismatch for '{rel_key}'")

    # Ensure report_file copied matches the validated leak report.
    dst_root.mkdir(parents=True, exist_ok=True)
    for rel_key in sorted(manifest.files):
        src_file = src_root / rel_key
        dst_file = dst_root / rel_key
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
    shutil.copy2(manifest_file, dst_root / MANIFEST_FILENAME)
    shutil.copy2(report_file, dst_root / LEAK_REPORT_FILENAME)
    return dst_root
