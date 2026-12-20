"""Unit tests for deterministic XLSX repack, canonical SQLite hashing, and manifest."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import zipfile
from pathlib import Path

import openpyxl
import pytest

from vn_invoice_mcp.shadow.manifest import (
    LEAK_REPORT_FILENAME,
    MANIFEST_FILENAME,
    canonical_sqlite_hash,
    read_shadow_manifest,
    save_workbook_deterministic,
    sha256_bytes,
    sha256_file,
    write_shadow_manifest,
)


@pytest.mark.unit
def test_xlsx_deterministic_repack_zip_stored(tmp_path: Path) -> None:
    p1 = tmp_path / "a.xlsx"
    p2 = tmp_path / "b.xlsx"
    for target in (p1, p2):
        wb = openpyxl.Workbook()
        ws = wb.active
        assert ws is not None
        ws.title = "Data"
        ws.append(["MST", "Số tiền"])
        ws.append(["9910010006", 1500000])
        save_workbook_deterministic(wb, target)

    assert sha256_file(p1) == sha256_file(p2)
    assert sha256_bytes(p1.read_bytes()) == sha256_file(p1)

    with zipfile.ZipFile(p1, "r") as zf:
        infos = zf.infolist()
        names = [i.filename for i in infos]
        assert "[Content_Types].xml" in names
        assert "_rels/.rels" in names
        assert names == sorted(names)
        for info in infos:
            assert info.compress_type == zipfile.ZIP_STORED
            assert info.date_time == (2020, 1, 1, 0, 0, 0)
            assert info.create_system == 3
        core_xml = zf.read("docProps/core.xml").decode("utf-8")
        assert ">2020-01-01T00:00:00Z</dcterms:modified>" in core_xml

    reopened = openpyxl.load_workbook(p1)
    try:
        assert reopened["Data"]["B2"].value == 1500000
    finally:
        reopened.close()


@pytest.mark.unit
def test_canonical_sqlite_hash_standard_and_without_rowid(tmp_path: Path) -> None:
    def _build_db(path: Path, reverse_wr: bool, amount: int) -> None:
        with contextlib.closing(sqlite3.connect(str(path))) as conn:
            conn.execute(
                "CREATE TABLE std_t (id INTEGER PRIMARY KEY, note TEXT, raw BLOB, amt INTEGER)"
            )
            conn.execute("INSERT INTO std_t VALUES (1, 'Đà Nẵng', X'0102', ?)", (amount,))
            conn.execute("INSERT INTO std_t VALUES (2, NULL, NULL, 200)")
            conn.execute("CREATE TABLE wr_t (code TEXT PRIMARY KEY, val REAL) WITHOUT ROWID")
            rows = [("B", 2.5), ("A", 1.5)]
            if reverse_wr:
                rows.reverse()
            conn.executemany("INSERT INTO wr_t VALUES (?, ?)", rows)
            conn.commit()

    db1 = tmp_path / "db1.db"
    db2 = tmp_path / "db2.db"
    db3 = tmp_path / "db3.db"
    _build_db(db1, reverse_wr=False, amount=100)
    _build_db(db2, reverse_wr=True, amount=100)
    _build_db(db3, reverse_wr=False, amount=101)

    with contextlib.closing(sqlite3.connect(str(db2))) as conn:
        conn.execute("VACUUM")

    assert canonical_sqlite_hash(db1) == canonical_sqlite_hash(db2)
    assert canonical_sqlite_hash(db1) != canonical_sqlite_hash(db3)


@pytest.mark.unit
def test_write_and_read_shadow_manifest_exclusions(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "shadow"
    shadow_dir.mkdir()
    (shadow_dir / "profile.json").write_text("{}", encoding="utf-8", newline="\n")
    (shadow_dir / "ground_truth.json").write_text("{}", encoding="utf-8", newline="\n")
    (shadow_dir / "data.csv").write_text("a,b\n1,2\n", encoding="utf-8", newline="\n")
    (shadow_dir / LEAK_REPORT_FILENAME).write_text("{}", encoding="utf-8", newline="\n")

    manifest, m_sha = write_shadow_manifest(
        shadow_dir,
        seed=42,
        profile_sha256=sha256_file(shadow_dir / "profile.json"),
        row_counts={"data.csv": 1},
    )
    assert manifest.is_synthetic is True
    assert manifest.seed == 42
    assert sorted(manifest.files) == ["data.csv", "ground_truth.json", "profile.json"]
    assert MANIFEST_FILENAME not in manifest.files
    assert LEAK_REPORT_FILENAME not in manifest.files

    loaded, loaded_sha = read_shadow_manifest(shadow_dir)
    assert loaded == manifest
    assert loaded_sha == m_sha
    raw_manifest = json.loads((shadow_dir / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert raw_manifest["is_synthetic"] is True
