"""Deterministic XLSX repacking, canonical SQLite hashing, and `shadow.manifest.json` I/O.

Determinism note: XLSX byte-for-byte reproducibility is guaranteed within the same `openpyxl`
version; canonical SQLite hashing avoids `iterdump()` and orders rows by PK (`WITHOUT ROWID`)
or `rowid` (standard tables).
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
import zipfile
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from vn_invoice_mcp.shadow.models import ShadowManifest

MANIFEST_FILENAME = "shadow.manifest.json"
LEAK_REPORT_FILENAME = "leak_report.json"
EXCLUDED_MANIFEST_FILES: frozenset[str] = frozenset({MANIFEST_FILENAME, LEAK_REPORT_FILENAME})

FIXED_TIMESTAMP_DT = datetime(2020, 1, 1, 0, 0, 0)
FIXED_ZIP_DATE_TIME: tuple[int, int, int, int, int, int] = (2020, 1, 1, 0, 0, 0)
FIXED_ZIP_CREATE_SYSTEM = 3
FIXED_ZIP_EXTERNAL_ATTR = 0o600 << 16
_MODIFIED_TAG_RE = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")
_FIXED_ISO_Z = b"2020-01-01T00:00:00Z"


def sha256_bytes(data: bytes) -> str:
    """Return lowercase SHA-256 hex digest of raw bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return lowercase SHA-256 hex digest of a file, closing the handle before returning."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(65_536):
            digest.update(chunk)
    return digest.hexdigest()


def repack_xlsx_deterministic(path: Path) -> None:
    """Rewrite an `.xlsx` archive deterministically using `ZIP_STORED` and fixed metadata."""
    raw_entries: dict[str, bytes] = {}
    with zipfile.ZipFile(path, mode="r") as reader:
        for info in reader.infolist():
            norm_name = info.filename.replace("\\", "/")
            data = reader.read(info.filename)
            if norm_name == "docProps/core.xml":
                # openpyxl overwrites dcterms:modified with current UTC time during save().
                data = _MODIFIED_TAG_RE.sub(rb"\g<1>" + _FIXED_ISO_Z + rb"\g<2>", data)
            raw_entries[norm_name] = data

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_STORED) as writer:
        for name in sorted(raw_entries):
            zip_info = zipfile.ZipInfo(filename=name, date_time=FIXED_ZIP_DATE_TIME)
            zip_info.compress_type = zipfile.ZIP_STORED
            zip_info.create_system = FIXED_ZIP_CREATE_SYSTEM
            zip_info.external_attr = FIXED_ZIP_EXTERNAL_ATTR
            writer.writestr(zip_info, raw_entries[name])

    path.write_bytes(buffer.getvalue())


def save_workbook_deterministic(wb: Any, path: Path) -> None:
    """Fix workbook core properties, save, close in `finally`, and repack deterministically."""
    wb.properties.created = FIXED_TIMESTAMP_DT
    wb.properties.modified = FIXED_TIMESTAMP_DT
    wb.properties.creator = "vn-invoice-mcp"
    wb.properties.lastModifiedBy = "vn-invoice-mcp"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        wb.save(path)
    finally:
        wb.close()
    repack_xlsx_deterministic(path)


def _normalize_sqlite_cell(value: object) -> tuple[str, str]:
    if value is None:
        return ("NULL", "")
    if isinstance(value, bool):
        return ("INT", "1" if value else "0")
    if isinstance(value, int):
        return ("INT", str(value))
    if isinstance(value, bytes):
        return ("BLOB", value.hex())
    if isinstance(value, str):
        return ("TEXT", unicodedata.normalize("NFC", value))
    return ("NUM", str(Decimal(str(value))))


def _is_without_rowid(create_sql: str) -> bool:
    return "WITHOUT ROWID" in create_sql.upper()


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def canonical_sqlite_hash(db_path: Path) -> str:
    """Compute a canonical content SHA-256 over a SQLite DB without using `iterdump()`."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    digest = hashlib.sha256()
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as conn:
        table_rows = conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
        for table_name_raw, create_sql_raw in table_rows:
            table_name = str(table_name_raw)
            create_sql = str(create_sql_raw or "")
            quoted_tbl = _quote_ident(table_name)
            info_rows = conn.execute(f"PRAGMA table_info({quoted_tbl})").fetchall()
            cols = [str(r[1]) for r in info_rows]
            col_types = [str(r[2]) for r in info_rows]
            header_obj = {"table": table_name, "cols": list(zip(cols, col_types, strict=True))}
            digest.update(
                json.dumps(
                    header_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            )
            digest.update(b"\n")

            if _is_without_rowid(create_sql):
                pk_cols = [
                    name
                    for _, name in sorted(
                        (int(r[5]), str(r[1])) for r in info_rows if int(r[5]) > 0
                    )
                ]
                order_expr = ", ".join(_quote_ident(c) for c in pk_cols)
            else:
                order_expr = "rowid"

            select_expr = ", ".join(_quote_ident(c) for c in cols)
            cursor = conn.execute(f"SELECT {select_expr} FROM {quoted_tbl} ORDER BY {order_expr}")
            for row in cursor:
                norm_row = [_normalize_sqlite_cell(cell) for cell in row]
                digest.update(
                    json.dumps(norm_row, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                )
                digest.update(b"\n")
    return digest.hexdigest()


def collect_manifest_files(shadow_dir: Path) -> dict[str, str]:
    """Hash all regular files in `shadow_dir` excluding manifest and leak report."""
    entries: list[tuple[str, str]] = []
    for child in shadow_dir.rglob("*"):
        if not child.is_file():
            continue
        rel_posix = child.relative_to(shadow_dir).as_posix()
        if rel_posix in EXCLUDED_MANIFEST_FILES:
            continue
        entries.append((rel_posix, sha256_file(child)))
    entries.sort(key=lambda item: item[0])
    return dict(entries)


def write_shadow_manifest(
    shadow_dir: Path,
    *,
    seed: int,
    profile_sha256: str,
    row_counts: Mapping[str, int] | None = None,
) -> tuple[ShadowManifest, str]:
    """Write `shadow.manifest.json` after all data files and return `(manifest, manifest_sha)`."""
    files_map = collect_manifest_files(shadow_dir)
    sorted_counts = dict(sorted((row_counts or {}).items()))
    manifest = ShadowManifest(
        seed=seed,
        profile_sha256=profile_sha256,
        row_counts=sorted_counts,
        files=files_map,
    )
    payload = manifest.model_dump(mode="json")
    text = unicodedata.normalize(
        "NFC",
        json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
    )
    manifest_path = shadow_dir / MANIFEST_FILENAME
    manifest_path.write_text(text, encoding="utf-8", newline="\n")
    return manifest, sha256_file(manifest_path)


def read_shadow_manifest(shadow_dir: Path) -> tuple[ShadowManifest, str]:
    """Read and validate `shadow.manifest.json`, returning `(manifest, file_sha256)`."""
    manifest_path = shadow_dir / MANIFEST_FILENAME
    raw_bytes = manifest_path.read_bytes()
    payload = json.loads(raw_bytes.decode("utf-8"))
    return ShadowManifest.model_validate(payload), sha256_bytes(raw_bytes)
