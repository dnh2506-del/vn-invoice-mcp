"""Privacy-preserving shadow profiler for XML, Excel/CSV, SQLite, and hardened `.sql` dumps.

Reuses M2 (`einvoice/`), M3 (`audit/`), and M4 (`recon/sources.py`, `recon/profiles.py`).
All date statistics are strictly relative day offsets + `anchor_weekday` (no absolute dates).
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from vn_invoice_mcp.audit.engine import audit_invoices
from vn_invoice_mcp.audit.rules import AuditConfig
from vn_invoice_mcp.core.dates import parse_date
from vn_invoice_mcp.einvoice.loader import LoadOptions, load_invoices
from vn_invoice_mcp.einvoice.xml_safe import local_name, parse_xml_safe
from vn_invoice_mcp.models.finding import Finding, Severity
from vn_invoice_mcp.recon.profiles import DEFAULT_FIELD_CATALOG, detect_header_row
from vn_invoice_mcp.recon.sources import read_spreadsheet
from vn_invoice_mcp.shadow.backends_optional import read_duckdb_tables, read_parquet_table
from vn_invoice_mcp.shadow.models import (
    AmountStats,
    CharClassProfile,
    ColumnKind,
    ColumnProfile,
    ForeignKeyProfile,
    RelativeDateStats,
    ShadowProfile,
    TableProfile,
    XmlStructureProfile,
    build_shadow_finding,
)
from vn_invoice_mcp.shadow.privacy import (
    RealReference,
    alias_name,
    amount_bucket_label,
    apply_k_anonymity,
    classify_column,
    compute_amount_stats,
    decimal_div,
    normalize,
    scan_profile_for_leaks,
    to_decimal_safe,
    write_profile_json,
)
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.vocab import tokenize_text

DEFAULT_REFERENCE_DATE = date(2026, 12, 31)
SQLITE_MAGIC_HEADER = b"SQLite format 3\x00"
MAX_SQL_DUMP_BYTES = 20 * 1024 * 1024
MAX_SQL_STATEMENTS = 50_000
_SQL_PROGRESS_LIMIT = 2_000_000

_ZERO = Decimal("0")
_ONE = Decimal("1")

_OFFSET_BIN_EDGES: tuple[int, ...] = (
    0,
    7,
    14,
    30,
    60,
    90,
    180,
    365,
    730,
    1095,
    1825,
    3650,
)

_ZERO_WIDTH_CHARS = frozenset({"\u200b", "\u200c", "\u200d", "\ufeff", "\u2060", "\u00ad"})
_VI_DIACRITICS_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ"
    r"ÀÁẠẢÃÂẦẤẬẨẪĂẰẮẶẲẴÈÉẸẺẼÊỀẾỆỂỄÌÍỊỈĨÒÓỌỎÕÔỒỐỘỔỖƠỜỚỢỞỠÙÚỤỦŨƯỪỨỰỬỮỲÝỴỶỸĐ]"
)
_MOJIBAKE_RE = re.compile(r"(?:Ã.|Â.|áº.|á».)")
_MYSQL_PG_DIALECT_RE = re.compile(
    r"(?:\bAUTO_INCREMENT\b|\bENGINE\s*=\s*InnoDB\b|\bLOCK TABLES\b|\bCOPY\s+\w+.*FROM\s+stdin\b"
    r"|\bSET\s+client_encoding\b|\bSERIAL\s+PRIMARY\s+KEY\b)",
    re.IGNORECASE,
)
_CODE_PATTERN_CANDIDATE_RE = re.compile(r"^[A-Za-z]{2,8}[-_/]?\d{3,12}$")

_SQL_MASTER_TABLES = frozenset({"sqlite_master", "sqlite_temp_master"})
_SQL_SEQUENCE_TABLE = "sqlite_sequence"
_SQL_BENIGN_PRAGMAS = frozenset({"foreign_keys", "journal_mode", "synchronous"})
_SQL_FORBIDDEN_FUNCTIONS = frozenset(
    {
        "load_extension",
        "fts3_tokenizer",
        "sqlite_compileoption_used",
        "sqlite_compileoption_get",
        "sqlite_source_id",
        "sqlite_version",
        "random",
        "randomblob",
        "edit",
        "readfile",
        "writefile",
        "sqlar_compress",
        "sqlar_uncompress",
    }
)
_SQL_DENIED_ACTIONS = frozenset(
    {
        sqlite3.SQLITE_ATTACH,
        sqlite3.SQLITE_DETACH,
        sqlite3.SQLITE_CREATE_TRIGGER,
        sqlite3.SQLITE_CREATE_TEMP_TRIGGER,
        sqlite3.SQLITE_CREATE_VIEW,
        sqlite3.SQLITE_CREATE_TEMP_VIEW,
        sqlite3.SQLITE_CREATE_VTABLE,
        sqlite3.SQLITE_ALTER_TABLE,
    }
)


@dataclass(slots=True)
class _RealAccumulator:
    sensitive_values: set[str] = field(default_factory=set)
    sensitive_tokens: set[str] = field(default_factory=set)
    phrase_counts: Counter[str] = field(default_factory=Counter)
    high_entropy_ids: set[str] = field(default_factory=set)
    code_values: set[str] = field(default_factory=set)
    triple_counts: Counter[tuple[str, str, str]] = field(default_factory=Counter)
    real_names_raw: set[str] = field(default_factory=set)

    def add_sensitive(
        self, raw: object, *, is_name: bool = False, is_high_entropy: bool = False
    ) -> None:
        if raw is None:
            return
        raw_str = str(raw).strip()
        if not raw_str:
            return
        norm = normalize(raw_str)
        if not norm:
            return
        self.sensitive_values.add(norm)
        self.phrase_counts[norm] += 1
        if is_name:
            self.real_names_raw.add(raw_str)
        if is_high_entropy:
            self.high_entropy_ids.add(norm)
        for tok in tokenize_text(raw_str):
            self.sensitive_tokens.add(tok)

    def add_code(self, raw: object) -> None:
        if raw is None:
            return
        norm = normalize(raw)
        if norm:
            self.code_values.add(norm)
            self.high_entropy_ids.add(norm)

    def freeze(self, k: int) -> RealReference:
        rare_phrases = frozenset(p for p, c in self.phrase_counts.items() if c < k)
        rare_triples = frozenset(t for t, c in self.triple_counts.items() if c < k)
        return RealReference(
            sensitive_values=frozenset(self.sensitive_values),
            sensitive_tokens=frozenset(self.sensitive_tokens),
            rare_phrases=rare_phrases,
            real_high_entropy_ids=frozenset(self.high_entropy_ids),
            real_code_values=frozenset(self.code_values),
            rare_triples=rare_triples,
            real_names_raw=tuple(sorted(self.real_names_raw)),
            k=k,
        )


@dataclass(frozen=True, slots=True)
class _RawTable:
    name: str
    source_kind: str
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]
    primary_keys: tuple[str, ...] = ()
    foreign_keys: tuple[tuple[str, str, str], ...] = ()  # (from_col, to_table, to_col)


def _ratio(part: int, total: int) -> Decimal:
    if total <= 0:
        return _ZERO
    return decimal_div(Decimal(part), Decimal(total))


def _code_shape(text: str) -> str:
    chars: list[str] = []
    for ch in text.strip():
        if ch.isdigit():
            chars.append("9")
        elif ch.isalpha():
            chars.append("A")
        else:
            chars.append(ch)
    return "".join(chars)


def _length_bucket(length: int) -> str:
    if length == 0:
        return "0"
    if length <= 5:
        return "1-5"
    if length <= 10:
        return "6-10"
    if length <= 20:
        return "11-20"
    if length <= 50:
        return "21-50"
    return "51+"


def _compute_char_classes(texts: Sequence[str]) -> CharClassProfile:
    if not texts:
        return CharClassProfile(
            upper_rate=_ZERO,
            lower_rate=_ZERO,
            digit_rate=_ZERO,
            vi_diacritic_rate=_ZERO,
            other_rate=_ZERO,
            nfd_rate=_ZERO,
            zero_width_rate=_ZERO,
            mojibake_rate=_ZERO,
        )
    upper = lower = digit = vi_dia = other = total_chars = 0
    nfd_count = zw_count = moji_count = 0
    for text in texts:
        if text != unicodedata.normalize("NFC", text):
            nfd_count += 1
        if any(ch in _ZERO_WIDTH_CHARS for ch in text):
            zw_count += 1
        if _MOJIBAKE_RE.search(text):
            moji_count += 1
        for ch in text:
            total_chars += 1
            if ch.isdigit():
                digit += 1
            elif ch.isupper():
                upper += 1
            elif ch.islower():
                lower += 1
            else:
                other += 1
            if _VI_DIACRITICS_RE.match(ch):
                vi_dia += 1
    n_rows = len(texts)
    return CharClassProfile(
        upper_rate=_ratio(upper, total_chars),
        lower_rate=_ratio(lower, total_chars),
        digit_rate=_ratio(digit, total_chars),
        vi_diacritic_rate=_ratio(vi_dia, total_chars),
        other_rate=_ratio(other, total_chars),
        nfd_rate=_ratio(nfd_count, n_rows),
        zero_width_rate=_ratio(zw_count, n_rows),
        mojibake_rate=_ratio(moji_count, n_rows),
    )


def _compute_relative_date_stats(
    dates: Sequence[date],
    tz_offsets: Sequence[str],
) -> RelativeDateStats:
    if not dates:
        return RelativeDateStats(
            anchor_weekday=0,
            min_offset_days=0,
            max_offset_days=0,
            offset_bin_edges=_OFFSET_BIN_EDGES,
            offset_bin_counts=tuple(0 for _ in range(len(_OFFSET_BIN_EDGES) - 1)),
            tz_shift_rate=_ZERO,
            tz_offset_distribution={},
        )
    # Anchor stays strictly in RAM and is discarded on return.
    anchor = min(dates)
    offsets = [(d - anchor).days for d in dates]
    counts = [0] * (len(_OFFSET_BIN_EDGES) - 1)
    for off in offsets:
        placed = False
        for idx in range(len(_OFFSET_BIN_EDGES) - 1):
            if off < _OFFSET_BIN_EDGES[idx + 1]:
                counts[idx] += 1
                placed = True
                break
        if not placed:
            counts[-1] += 1

    tz_dist: dict[str, Decimal] = {}
    tz_shifted = 0
    if tz_offsets:
        tz_counter = Counter(tz_offsets)
        total_tz = len(tz_offsets)
        for key in sorted(tz_counter):
            tz_dist[key] = _ratio(tz_counter[key], total_tz)
            if key not in ("+00:00", "Z", "+07:00"):
                tz_shifted += tz_counter[key]
        tz_shift_rate = _ratio(tz_shifted, total_tz)
    else:
        tz_shift_rate = _ZERO

    return RelativeDateStats(
        anchor_weekday=anchor.weekday(),
        min_offset_days=min(offsets),
        max_offset_days=max(offsets),
        offset_bin_edges=_OFFSET_BIN_EDGES,
        offset_bin_counts=tuple(counts),
        tz_shift_rate=tz_shift_rate,
        tz_offset_distribution=tz_dist,
    )


def _format_tz_offset(dt: datetime | None) -> str | None:
    if dt is None or dt.tzinfo is None:
        return None
    offset = dt.utcoffset()
    if offset is None:
        return None
    total_minutes = int(offset.total_seconds()) // 60
    sign = "+" if total_minutes >= 0 else "-"
    abs_min = abs(total_minutes)
    hours = abs_min // 60
    mins = abs_min % 60
    return f"{sign}{hours:02d}:{mins:02d}"


def _extract_date_from_cell(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        parsed = parse_date(value, warn_ambiguous=False)
        return parsed.value
    return None


def _profile_column(
    col_alias: str,
    raw_name: str,
    values: Sequence[object],
    col_kind: ColumnKind,
    is_sensitive: bool,
    *,
    k: int,
    dp_epsilon_col: Decimal | None,
    rng: Rng,
    acc: _RealAccumulator,
) -> ColumnProfile:
    total = len(values)
    non_null = [v for v in values if v is not None and str(v).strip() != ""]
    null_count = total - len(non_null)
    norm_seen = [normalize(v) for v in non_null]
    dup_count = max(0, len(norm_seen) - len(set(norm_seen)))

    length_counter: Counter[str] = Counter()
    str_vals: list[str] = []
    for v in non_null:
        s = str(v)
        str_vals.append(s)
        length_counter[_length_bucket(len(s))] += 1

    char_classes = (
        _compute_char_classes(str_vals)
        if col_kind in ("string", "categorical") and str_vals
        else None
    )

    code_patterns: dict[str, Decimal] = {}
    if col_kind == "string" and str_vals:
        pattern_counter: Counter[str] = Counter()
        code_hits = 0
        for s in str_vals:
            if _CODE_PATTERN_CANDIDATE_RE.fullmatch(s.strip()):
                pattern_counter[_code_shape(s)] += 1
                code_hits += 1
                acc.add_code(s)
        if code_hits > 0:
            for pat in sorted(pattern_counter):
                code_patterns[pat] = _ratio(pattern_counter[pat], len(str_vals))

    categories: dict[str, int] = {}
    if col_kind == "categorical" and not is_sensitive:
        raw_counts = Counter(normalize(v) for v in non_null)
        categories = apply_k_anonymity(raw_counts, k=k)
        for cat, cnt in raw_counts.items():
            if cnt < k:
                acc.phrase_counts[cat] += cnt
    elif is_sensitive:
        is_high = col_kind == "numeric_id" or any(
            tok in raw_name.casefold()
            for tok in ("mst", "tax", "cccd", "stk", "email", "phone", "sdt")
        )
        for v in non_null:
            acc.add_sensitive(v, is_name=True, is_high_entropy=is_high)

    amount_stats: AmountStats | None = None
    if col_kind in ("amount", "numeric") and not is_sensitive:
        dec_vals = [d for v in non_null if (d := to_decimal_safe(v)) is not None]
        if dec_vals:
            amount_stats = compute_amount_stats(
                dec_vals,
                dp_epsilon_col=dp_epsilon_col if col_kind == "amount" else None,
                rng=rng.fork(f"amt:{col_alias}") if dp_epsilon_col is not None else None,
            )

    date_stats: RelativeDateStats | None = None
    if col_kind == "date" and not is_sensitive:
        dates = [dv for v in non_null if (dv := _extract_date_from_cell(v)) is not None]
        tzs = [tz for v in non_null if isinstance(v, datetime) and (tz := _format_tz_offset(v))]
        if dates:
            date_stats = _compute_relative_date_stats(dates, tzs)

    return ColumnProfile(
        name=col_alias,
        column_kind=col_kind,
        is_sensitive=is_sensitive,
        null_rate=_ratio(null_count, total),
        duplicate_rate=_ratio(dup_count, len(non_null)),
        length_hist=dict(sorted(length_counter.items())),
        char_classes=char_classes,
        code_patterns=code_patterns,
        categories=categories,
        amount_stats=amount_stats,
        date_stats=date_stats,
    )


def _fk_count_bucket(count: int) -> str:
    if count == 0:
        return "0"
    if count == 1:
        return "1"
    if count <= 5:
        return "2-5"
    if count <= 10:
        return "6-10"
    return "11+"


def _build_fk_profiles(
    tables: Sequence[_RawTable],
    table_alias_map: dict[str, str],
    col_alias_map: dict[tuple[str, str], str],
) -> dict[str, list[ForeignKeyProfile]]:
    parent_keys_by_table: dict[tuple[str, str], set[str]] = {}
    for tbl in tables:
        for col_idx, col_name in enumerate(tbl.columns):
            vals = {
                normalize(row[col_idx])
                for row in tbl.rows
                if col_idx < len(row) and row[col_idx] is not None
            }
            parent_keys_by_table[(tbl.name, col_name)] = vals

    result: dict[str, list[ForeignKeyProfile]] = {}
    for tbl in tables:
        fk_list: list[ForeignKeyProfile] = []
        col_pos = {name: idx for idx, name in enumerate(tbl.columns)}
        for from_col, to_table, to_col in tbl.foreign_keys:
            if from_col not in col_pos:
                continue
            parent_keys = parent_keys_by_table.get((to_table, to_col))
            if parent_keys is None:
                continue
            idx = col_pos[from_col]
            child_counter: Counter[str] = Counter()
            non_null_fk = 0
            orphans = 0
            for row in tbl.rows:
                val = row[idx] if idx < len(row) else None
                if val is None:
                    continue
                non_null_fk += 1
                key = normalize(val)
                if key in parent_keys:
                    child_counter[key] += 1
                else:
                    orphans += 1
            hist: Counter[str] = Counter()
            for pk in parent_keys:
                hist[_fk_count_bucket(child_counter.get(pk, 0))] += 1
            fk_list.append(
                ForeignKeyProfile(
                    from_table=table_alias_map[tbl.name],
                    from_column=col_alias_map.get((tbl.name, from_col), from_col),
                    to_table=table_alias_map.get(to_table, to_table),
                    to_column=col_alias_map.get((to_table, to_col), to_col),
                    children_per_parent_hist=dict(sorted(hist.items())),
                    orphan_rate=_ratio(orphans, non_null_fk),
                )
            )
        result[tbl.name] = fk_list
    return result


def _decode_sql_bytes(raw: bytes, source_ref: str) -> tuple[str, Finding | None]:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), build_shadow_finding(
            "SH003_SQL_ENCODING_GUESSED",
            evidence={"encoding": "utf-16"},
            source_ref=source_ref,
        )
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), None
    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        return unicodedata.normalize("NFC", raw.decode("cp1258", errors="replace")), (
            build_shadow_finding(
                "SH003_SQL_ENCODING_GUESSED",
                evidence={"encoding": "cp1258"},
                source_ref=source_ref,
            )
        )


def _split_sql_statements(sql_text: str) -> list[str]:
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql_text.splitlines():
        buffer.append(line)
        candidate = "\n".join(buffer)
        if sqlite3.complete_statement(candidate):
            stripped = candidate.strip()
            # Skip comment-only / whitespace-only chunks.
            non_comment = [
                ln.strip()
                for ln in stripped.splitlines()
                if ln.strip() and not ln.strip().startswith("--")
            ]
            if non_comment:
                statements.append(stripped)
            buffer = []
    # Check remaining tail: skip if only whitespace/comments.
    tail_non_comment = [
        ln.strip() for ln in buffer if ln.strip() and not ln.strip().startswith("--")
    ]
    if tail_non_comment:
        statements.append("\n".join(buffer).strip())
    return statements


def _read_sqlite_tables_from_conn(
    conn: sqlite3.Connection,
    source_kind: str,
) -> list[_RawTable]:
    table_rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name"
    ).fetchall()
    tables: list[_RawTable] = []
    for (table_name,) in table_rows:
        t_name = str(table_name)
        quoted = '"' + t_name.replace('"', '""') + '"'
        info_rows = conn.execute(f"PRAGMA table_info({quoted})").fetchall()
        cols = tuple(str(r[1]) for r in info_rows)
        pk_pairs = sorted((int(r[5]), str(r[1])) for r in info_rows if int(r[5]) > 0)
        pks = tuple(name for _, name in pk_pairs)
        fk_rows = conn.execute(f"PRAGMA foreign_key_list({quoted})").fetchall()
        fks = tuple((str(r[3]), str(r[2]), str(r[4])) for r in fk_rows)
        raw_rows = conn.execute(f"SELECT * FROM {quoted}").fetchall()
        tables.append(
            _RawTable(
                name=t_name,
                source_kind=source_kind,
                columns=cols,
                rows=tuple(tuple(r) for r in raw_rows),
                primary_keys=pks,
                foreign_keys=fks,
            )
        )
    return tables


def _load_sqlite_file(path: Path) -> tuple[list[_RawTable], list[Finding]]:
    findings: list[Finding] = []
    try:
        with path.open("rb") as fh:
            header = fh.read(len(SQLITE_MAGIC_HEADER))
    except OSError as exc:
        return [], [
            build_shadow_finding(
                "SH002_SQLITE_OPEN_ERROR",
                evidence={"error": str(exc)},
                source_ref=str(path),
            )
        ]

    if header != SQLITE_MAGIC_HEADER:
        return [], [
            build_shadow_finding(
                "SH001_INVALID_SQLITE",
                evidence={"path": str(path)},
                source_ref=str(path),
            )
        ]

    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
            return _read_sqlite_tables_from_conn(conn, "sqlite"), findings
    except sqlite3.Error as exc:
        return [], [
            build_shadow_finding(
                "SH002_SQLITE_OPEN_ERROR",
                evidence={"error": str(exc)},
                source_ref=str(path),
            )
        ]


def _make_sql_authorizer(
    source_ref: str,
    findings: list[Finding],
    is_ddl_fn: Callable[[], bool],
) -> Callable[[int, str | None, str | None, str | None, str | None], int]:
    """Create a hardened SQLite authorizer blocking `sqlite_master` writes outside DDL."""

    def _authorizer(
        action: int,
        arg1: str | None,
        arg2: str | None,
        _db_name: str | None,
        _trigger: str | None,
    ) -> int:
        if action in _SQL_DENIED_ACTIONS:
            findings.append(
                build_shadow_finding(
                    "SH006_SQL_AUTHORIZER_BLOCKED",
                    evidence={"action": str(action)},
                    source_ref=source_ref,
                )
            )
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA:
            pragma_name = (arg1 or "").casefold()
            if pragma_name in _SQL_BENIGN_PRAGMAS:
                findings.append(
                    build_shadow_finding(
                        "SH007_SQL_PRAGMA_IGNORED",
                        severity=Severity.INFO,
                        evidence={"pragma": pragma_name},
                        source_ref=source_ref,
                    )
                )
            else:
                findings.append(
                    build_shadow_finding(
                        "SH006_SQL_AUTHORIZER_BLOCKED",
                        evidence={"pragma": pragma_name},
                        source_ref=source_ref,
                    )
                )
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            fn_name = (arg2 or arg1 or "").casefold()
            if fn_name in _SQL_FORBIDDEN_FUNCTIONS:
                findings.append(
                    build_shadow_finding(
                        "SH006_SQL_AUTHORIZER_BLOCKED",
                        evidence={"function": fn_name},
                        source_ref=source_ref,
                    )
                )
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_DELETE:
            tbl = (arg1 or "").casefold()
            if tbl == _SQL_SEQUENCE_TABLE:
                return sqlite3.SQLITE_OK
            findings.append(
                build_shadow_finding(
                    "SH006_SQL_AUTHORIZER_BLOCKED",
                    evidence={"action": "DELETE", "table": tbl},
                    source_ref=source_ref,
                )
            )
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_UPDATE:
            tbl = (arg1 or "").casefold()
            if tbl == _SQL_SEQUENCE_TABLE or (tbl in _SQL_MASTER_TABLES and is_ddl_fn()):
                return sqlite3.SQLITE_OK
            findings.append(
                build_shadow_finding(
                    "SH006_SQL_AUTHORIZER_BLOCKED",
                    evidence={"action": "UPDATE", "table": tbl},
                    source_ref=source_ref,
                )
            )
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return _authorizer


def _load_sql_dump(path: Path) -> tuple[list[_RawTable], list[Finding]]:
    findings: list[Finding] = []
    size = path.stat().st_size
    if size > MAX_SQL_DUMP_BYTES:
        return [], [
            build_shadow_finding(
                "SH005_SQL_LIMIT_EXCEEDED",
                evidence={"size": str(size), "max_bytes": str(MAX_SQL_DUMP_BYTES)},
                source_ref=str(path),
            )
        ]

    raw = path.read_bytes()
    sql_text, enc_finding = _decode_sql_bytes(raw, str(path))
    if enc_finding is not None:
        findings.append(enc_finding)

    if _MYSQL_PG_DIALECT_RE.search(sql_text):
        findings.append(
            build_shadow_finding(
                "SH004_SQL_NON_SQLITE_DIALECT",
                evidence={"path": str(path)},
                source_ref=str(path),
            )
        )

    statements = _split_sql_statements(sql_text)
    if len(statements) > MAX_SQL_STATEMENTS:
        return [], [
            *findings,
            build_shadow_finding(
                "SH005_SQL_LIMIT_EXCEEDED",
                evidence={"statements": str(len(statements)), "max": str(MAX_SQL_STATEMENTS)},
                source_ref=str(path),
            ),
        ]

    with contextlib.closing(sqlite3.connect(":memory:", isolation_level=None)) as conn:
        # Configure resource limits and progress handler BEFORE attaching authorizer.
        conn.execute("PRAGMA max_page_count = 65536")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA cache_size = -16384")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 10_000_000)
        conn.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 1_000_000)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 200)
        conn.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 64)
        conn.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 32)
        conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 999)

        step_count = 0

        def _progress() -> int:
            nonlocal step_count
            step_count += 1
            return 1 if step_count > _SQL_PROGRESS_LIMIT else 0

        conn.set_progress_handler(_progress, 10_000)

        current_is_ddl = False
        conn.set_authorizer(_make_sql_authorizer(str(path), findings, lambda: current_is_ddl))
        for idx, stmt in enumerate(statements):
            step_count = 0
            current_is_ddl = (
                stmt.lstrip()
                .upper()
                .startswith(("CREATE TABLE", "CREATE INDEX", "CREATE UNIQUE INDEX"))
            )
            try:
                conn.execute(stmt)
            except sqlite3.Error as exc:
                # Benign denied PRAGMA already logged SH007 INFO; avoid noisy duplicate WARN.
                if "not authorized" in str(exc).casefold() and stmt.lstrip().upper().startswith(
                    "PRAGMA"
                ):
                    continue
                findings.append(
                    build_shadow_finding(
                        "SH008_SQL_STATEMENT_ERROR",
                        evidence={"statement_index": str(idx), "error": str(exc)},
                        source_ref=str(path),
                    )
                )

        conn.set_authorizer(None)
        conn.set_progress_handler(None, 0)
        tables = _read_sqlite_tables_from_conn(conn, "sql")
        return tables, findings


def _load_spreadsheet_tables(path: Path) -> tuple[list[_RawTable], list[Finding]]:
    wb = read_spreadsheet(path)
    findings = list(wb.findings)
    tables: list[_RawTable] = []
    for grid in wb.sheets:
        if not grid.rows:
            continue
        det = detect_header_row(grid, DEFAULT_FIELD_CATALOG, scan_rows=10, min_match=2)
        if det.header_row is not None:
            header_idx = det.header_row - 1
            header_vals = grid.rows[header_idx]
            data_rows = grid.rows[header_idx + 1 :]
        else:
            header_vals = grid.rows[0]
            data_rows = grid.rows[1:]
        cols = tuple(
            str(val).strip() if val is not None and str(val).strip() else f"col_{i + 1:02d}"
            for i, val in enumerate(header_vals)
        )
        tables.append(
            _RawTable(
                name=grid.name,
                source_kind=wb.file_format,
                columns=cols,
                rows=data_rows,
            )
        )
    return tables, findings


def _profile_xml_files(
    xml_paths: Sequence[Path],
    *,
    k: int,
    reference_date: date,
    dp_epsilon_col: Decimal | None,
    rng: Rng,
    acc: _RealAccumulator,
) -> tuple[XmlStructureProfile | None, list[Finding]]:
    if not xml_paths:
        return None, []

    load_report = load_invoices(xml_paths, LoadOptions(recursive=True))
    findings = list(load_report.findings)
    invoices = load_report.invoices
    if not invoices:
        return None, findings

    audit_result = audit_invoices(invoices, config=AuditConfig(reference_date=reference_date))

    tag_doc_counts: Counter[str] = Counter()
    tag_order_seen: list[str] = []
    tag_order_set: set[str] = set()
    namespaces: set[str] = set()
    ttkhac_counts: Counter[str] = Counter()
    xml_doc_count = 0

    for p in sorted(xml_paths):
        raw_bytes = p.read_bytes()
        safe = parse_xml_safe(raw_bytes, source_ref=str(p))
        if not safe.ok or safe.root is None:
            continue
        xml_doc_count += 1
        seen_in_doc: set[str] = set()
        for elem in safe.root.iter():
            tag_raw = elem.tag
            if not isinstance(tag_raw, str):
                continue
            if tag_raw.startswith("{") and "}" in tag_raw:
                namespaces.add(tag_raw[1 : tag_raw.index("}")])
            lname = local_name(elem)
            if lname not in seen_in_doc:
                seen_in_doc.add(lname)
                tag_doc_counts[lname] += 1
            if lname not in tag_order_set:
                tag_order_set.add(lname)
                tag_order_seen.append(lname)

    inv_n = len(invoices)
    pban_counts: Counter[str] = Counter()
    vendor_counts: Counter[str] = Counter()
    line_hist: Counter[str] = Counter()
    tax_counts: Counter[str] = Counter()
    sig_present = 0
    sig_fmt_counts: Counter[str] = Counter()
    rel_kind_counts: Counter[str] = Counter()
    amounts: list[Decimal] = []
    dates: list[date] = []
    tz_offsets: list[str] = []

    for inv in invoices:
        pban_counts[inv.schema_version or "UNKNOWN"] += 1
        vendor_counts[inv.vendor_flavor or "UNKNOWN"] += 1
        line_hist[str(len(inv.lines))] += 1
        if inv.signature.present_seller or inv.signature.present_authority:
            sig_present += 1
        sig_fmt_counts[inv.signature.signature_format.value] += 1
        tz = _format_tz_offset(inv.signature.signing_time)
        if tz is not None:
            tz_offsets.append(tz)
        if inv.related_invoice is not None:
            rel_kind_counts[inv.related_invoice.kind.value] += 1
        if inv.total_payable is not None:
            amounts.append(inv.total_payable)
        if inv.issue_date is not None:
            dates.append(inv.issue_date)
        for key in inv.extra:
            ttkhac_counts[key] += 1

        # Record real sensitive references strictly in RAM.
        for party in (inv.seller, inv.buyer):
            acc.add_sensitive(party.name, is_name=True)
            acc.add_sensitive(party.tax_code, is_high_entropy=True)
            acc.add_sensitive(party.address)
            acc.add_sensitive(party.phone, is_high_entropy=True)
            acc.add_sensitive(party.email, is_high_entropy=True)
            acc.add_sensitive(party.bank_account, is_high_entropy=True)
        for line in inv.lines:
            acc.add_sensitive(line.description)
            if line.tax_rate_raw:
                tax_counts[line.tax_rate_raw] += 1
        if inv.total_payable is not None and inv.issue_date is not None:
            period = f"{inv.issue_date.year}-{inv.issue_date.month:02d}"
            triple = (
                normalize(inv.vendor_flavor or "unknown"),
                period,
                amount_bucket_label(inv.total_payable),
            )
            acc.triple_counts[triple] += 1

    # Audit code rates (A001..A020)
    code_rates: dict[str, Decimal] = {}
    for code, count in sorted(audit_result.summary.by_code.items()):
        code_rates[code] = _ratio(count, inv_n)

    def _dist(counter: Counter[str]) -> dict[str, Decimal]:
        total = sum(counter.values())
        return {key: _ratio(counter[key], total) for key in sorted(counter)}

    xml_amount_stats = (
        compute_amount_stats(
            amounts,
            dp_epsilon_col=dp_epsilon_col,
            rng=rng.fork("xml:amount") if dp_epsilon_col is not None else None,
        )
        if amounts
        else None
    )
    xml_date_stats = _compute_relative_date_stats(dates, tz_offsets) if dates else None

    tag_presence = {
        tag: _ratio(tag_doc_counts[tag], xml_doc_count) for tag in sorted(tag_doc_counts)
    }

    xml_profile = XmlStructureProfile(
        invoice_count=inv_n,
        tag_presence_rates=tag_presence,
        tag_order=tuple(tag_order_seen),
        namespaces=tuple(sorted(namespaces)),
        ttkhac_keys=apply_k_anonymity(ttkhac_counts, k=k),
        pban_distribution=_dist(pban_counts),
        vendor_distribution=_dist(vendor_counts),
        line_count_hist=dict(sorted(line_hist.items(), key=lambda kv: int(kv[0]))),
        tax_rate_distribution=_dist(tax_counts),
        audit_code_rates=code_rates,
        signature_present_rate=_ratio(sig_present, inv_n),
        signature_format_distribution=_dist(sig_fmt_counts),
        related_kind_distribution=_dist(rel_kind_counts),
        amount_stats=xml_amount_stats,
        date_stats=xml_date_stats,
    )
    return xml_profile, findings


def _collect_paths(paths: Sequence[str | Path]) -> tuple[list[Path], list[Path]]:
    xml_paths: list[Path] = []
    other_paths: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if not child.is_file():
                    continue
                if child.suffix.lower() == ".xml":
                    xml_paths.append(child)
                else:
                    other_paths.append(child)
        elif p.is_file():
            if p.suffix.lower() == ".xml":
                xml_paths.append(p)
            else:
                other_paths.append(p)
    return sorted(xml_paths), sorted(other_paths)


def profile_sources(
    paths: Sequence[str | Path],
    *,
    k: int = 5,
    dp_epsilon: Decimal | None = None,
    alias_columns: bool = False,
    declared_sensitive: Collection[str] = (),
    dp_seed: int = 0,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    out_profile_path: Path | None = None,
) -> tuple[ShadowProfile, RealReference]:
    """Profile XML/Excel/CSV/SQLite/SQL/DuckDB/Parquet into `(ShadowProfile, RealReference)`."""
    if dp_epsilon is not None and dp_epsilon <= _ZERO:
        raise ValueError("dp_epsilon must be > 0 when provided")

    rng = Rng(dp_seed)
    acc = _RealAccumulator()
    xml_paths, other_paths = _collect_paths(paths)
    findings: list[Finding] = []
    raw_tables: list[_RawTable] = []

    for path in other_paths:
        ext = path.suffix.lower()
        if ext in (".xlsx", ".xlsm", ".csv", ".xls"):
            tbls, fnds = _load_spreadsheet_tables(path)
            raw_tables.extend(tbls)
            findings.extend(fnds)
        elif ext in (".db", ".sqlite", ".sqlite3"):
            tbls, fnds = _load_sqlite_file(path)
            raw_tables.extend(tbls)
            findings.extend(fnds)
        elif ext == ".sql":
            tbls, fnds = _load_sql_dump(path)
            raw_tables.extend(tbls)
            findings.extend(fnds)
        elif ext == ".duckdb":
            try:
                opt_tbls = read_duckdb_tables(path)
                raw_tables.extend(_RawTable(t.name, "duckdb", t.columns, t.rows) for t in opt_tbls)
            except RuntimeError as exc:
                findings.append(
                    build_shadow_finding(
                        "SH009_OPTIONAL_BACKEND_MISSING",
                        evidence={"backend": "duckdb", "error": str(exc)},
                        source_ref=str(path),
                    )
                )
        elif ext == ".parquet":
            try:
                opt_tbl = read_parquet_table(path)
                raw_tables.append(_RawTable(opt_tbl.name, "parquet", opt_tbl.columns, opt_tbl.rows))
            except RuntimeError as exc:
                findings.append(
                    build_shadow_finding(
                        "SH009_OPTIONAL_BACKEND_MISSING",
                        evidence={"backend": "parquet", "error": str(exc)},
                        source_ref=str(path),
                    )
                )
        else:
            findings.append(
                build_shadow_finding(
                    "SH010_UNSUPPORTED_SOURCE",
                    evidence={"extension": ext},
                    source_ref=str(path),
                )
            )

    # First pass: classify columns so DP budget divides evenly across all amount histograms.
    classified: dict[tuple[int, int], tuple[ColumnKind, bool]] = {}
    amount_hist_count = 0
    for t_idx, tbl in enumerate(raw_tables):
        for c_idx, col_name in enumerate(tbl.columns):
            col_vals = [row[c_idx] if c_idx < len(row) else None for row in tbl.rows]
            kind, is_sens = classify_column(
                col_name,
                col_vals,
                declared_sensitive=declared_sensitive,
                k=k,
            )
            classified[(t_idx, c_idx)] = (kind, is_sens)
            if kind == "amount" and not is_sens:
                amount_hist_count += 1
    if xml_paths:
        amount_hist_count += 1

    dp_epsilon_col: Decimal | None = None
    if dp_epsilon is not None:
        denom = Decimal(max(1, amount_hist_count))
        dp_epsilon_col = decimal_div(dp_epsilon, denom)

    table_alias_map: dict[str, str] = {}
    col_alias_map: dict[tuple[str, str], str] = {}
    for t_idx, tbl in enumerate(raw_tables, start=1):
        kind_tag: Literal["sheet", "table"] = (
            "sheet" if tbl.source_kind in ("xlsx", "xlsm", "xls") else "table"
        )
        table_alias_map[tbl.name] = alias_name(
            tbl.name, t_idx, kind_tag, alias_columns=alias_columns
        )
        for c_idx, col_name in enumerate(tbl.columns, start=1):
            col_alias_map[(tbl.name, col_name)] = alias_name(
                col_name, c_idx, "column", alias_columns=alias_columns
            )

    fk_profiles = _build_fk_profiles(raw_tables, table_alias_map, col_alias_map)

    table_profiles: list[TableProfile] = []
    for t_idx, tbl in enumerate(raw_tables):
        col_profiles: list[ColumnProfile] = []
        cat_idx: int | None = None
        date_idx: int | None = None
        amt_idx: int | None = None
        for c_idx, col_name in enumerate(tbl.columns):
            col_vals = [row[c_idx] if c_idx < len(row) else None for row in tbl.rows]
            col_kind, is_sens = classified[(t_idx, c_idx)]
            if cat_idx is None and col_kind == "categorical" and not is_sens:
                cat_idx = c_idx
            if date_idx is None and col_kind == "date" and not is_sens:
                date_idx = c_idx
            if amt_idx is None and col_kind == "amount" and not is_sens:
                amt_idx = c_idx
            col_profiles.append(
                _profile_column(
                    col_alias_map[(tbl.name, col_name)],
                    col_name,
                    col_vals,
                    col_kind,
                    is_sens,
                    k=k,
                    dp_epsilon_col=dp_epsilon_col,
                    rng=rng.fork(f"tbl:{t_idx}:col:{c_idx}"),
                    acc=acc,
                )
            )
        if cat_idx is not None and date_idx is not None and amt_idx is not None:
            for row in tbl.rows:
                cv = row[cat_idx] if cat_idx < len(row) else None
                dv = _extract_date_from_cell(row[date_idx] if date_idx < len(row) else None)
                av = to_decimal_safe(row[amt_idx] if amt_idx < len(row) else None)
                if cv is not None and dv is not None and av is not None:
                    triple = (
                        normalize(cv),
                        f"{dv.year}-{dv.month:02d}",
                        amount_bucket_label(av),
                    )
                    acc.triple_counts[triple] += 1

        table_profiles.append(
            TableProfile(
                name=table_alias_map[tbl.name],
                source_kind=tbl.source_kind,
                row_count=len(tbl.rows),
                columns=tuple(col_profiles),
                primary_keys=tuple(
                    col_alias_map.get((tbl.name, pk), pk) for pk in tbl.primary_keys
                ),
                foreign_keys=tuple(fk_profiles.get(tbl.name, ())),
            )
        )

    xml_profile, xml_findings = _profile_xml_files(
        xml_paths,
        k=k,
        reference_date=reference_date,
        dp_epsilon_col=dp_epsilon_col,
        rng=rng.fork("xml"),
        acc=acc,
    )
    findings.extend(xml_findings)

    profile = ShadowProfile(
        k_anonymity=k,
        dp_epsilon=dp_epsilon,
        alias_columns=alias_columns,
        tables=tuple(table_profiles),
        xml_structure=xml_profile,
        findings=tuple(findings),
    )
    real_ref = acc.freeze(k=k)
    scan_profile_for_leaks(profile, real=real_ref)
    if out_profile_path is not None:
        write_profile_json(profile, out_profile_path, real=real_ref)
    return profile, real_ref
