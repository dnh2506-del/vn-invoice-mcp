"""Unit tests for shadow profiler (XML, Excel/CSV, SQLite, hardened .sql dump)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.models.finding import Finding
from vn_invoice_mcp.shadow.profiler import _make_sql_authorizer, profile_sources

SYNTHETIC_XML_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic" / "xml"
SYNTHETIC_EXCEL_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic" / "excel"


@pytest.mark.unit
def test_profile_xml_and_excel_fixtures_no_absolute_dates(tmp_path: Path) -> None:
    out_profile = tmp_path / "profile.json"
    profile, real_ref = profile_sources(
        [SYNTHETIC_XML_DIR, SYNTHETIC_EXCEL_DIR],
        k=2,
        dp_epsilon=Decimal("2.0"),
        alias_columns=True,
        dp_seed=42,
        out_profile_path=out_profile,
    )
    assert profile.xml_structure is not None
    assert profile.xml_structure.invoice_count > 0
    assert profile.xml_structure.pban_distribution
    assert profile.xml_structure.vendor_distribution
    assert profile.xml_structure.date_stats is not None
    assert profile.tables
    assert all(t.name.startswith(("sheet_", "table_")) for t in profile.tables)
    assert repr(real_ref) == "RealReference(<redacted>)"

    raw_json = out_profile.read_text(encoding="utf-8")
    parsed = json.loads(raw_json)
    assert parsed["schema_version"] == "1.0"
    assert "2026-" not in raw_json


@pytest.mark.unit
def test_profile_sqlite_valid_invalid_and_missing(tmp_path: Path) -> None:
    # 1) Valid SQLite with PK/FK/orphan
    db_path = tmp_path / "sample.db"
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("CREATE TABLE parents (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute(
            "CREATE TABLE children ("
            "id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parents(id), amount INTEGER)"
        )
        conn.executemany(
            "INSERT INTO parents VALUES (?, ?)",
            [(i, "active" if i < 6 else "rare") for i in range(1, 8)],
        )
        conn.executemany(
            "INSERT INTO children VALUES (?, ?, ?)",
            [(1, 1, 100000), (2, 1, 200000), (3, 999, 50000)],
        )
        conn.commit()

    profile, _ = profile_sources([db_path], k=2, alias_columns=False)
    assert len(profile.tables) == 2
    child_tbl = next(t for t in profile.tables if t.name == "table_01")
    assert child_tbl.foreign_keys
    assert child_tbl.foreign_keys[0].orphan_rate > Decimal("0")

    # 2) Empty / invalid magic header -> SH001
    bad_db = tmp_path / "corrupt.db"
    bad_db.write_bytes(b"not sqlite")
    p_bad, _ = profile_sources([bad_db])
    assert any(f.code == "SH001_INVALID_SQLITE" for f in p_bad.findings)

    # 3) Unsupported extension -> SH010
    weird = tmp_path / "data.xyz"
    weird.write_text("hello", encoding="utf-8")
    p_weird, _ = profile_sources([weird])
    assert any(f.code == "SH010_UNSUPPORTED_SOURCE" for f in p_weird.findings)


@pytest.mark.unit
def test_profile_sql_dump_standard_autoincrement_and_hostile(tmp_path: Path) -> None:
    # Standard sqlite3 .dump style with PRAGMA foreign_keys=OFF, BEGIN, AUTOINCREMENT, COMMIT
    dump_path = tmp_path / "dump.sql"
    dump_text = (
        "PRAGMA foreign_keys=OFF;\n"
        "BEGIN TRANSACTION;\n"
        "CREATE TABLE invoices (\n"
        "  id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
        "  status TEXT,\n"
        "  issue_date TEXT,\n"
        "  amount INTEGER\n"
        ");\n"
        "INSERT INTO invoices VALUES (1, 'PAID', '2026-07-01', 150000);\n"
        "INSERT INTO invoices VALUES (2, 'PAID', '2026-07-02', 250000);\n"
        "INSERT INTO invoices VALUES (3, 'PAID', '2026-07-03', 350000);\n"
        "INSERT INTO invoices VALUES (4, 'PAID', '2026-07-04', 450000);\n"
        "INSERT INTO invoices VALUES (5, 'PAID', '2026-07-05', 550000);\n"
        "INSERT INTO invoices VALUES (6, 'OPEN', '2026-07-06', 650000);\n"
        "DELETE FROM sqlite_sequence;\n"
        "INSERT INTO sqlite_sequence VALUES ('invoices', 6);\n"
        "CREATE INDEX idx_inv_status ON invoices(status);\n"
        "COMMIT;\n"
        "-- trailing comment only\n"
    )
    dump_path.write_text(dump_text, encoding="utf-8", newline="\n")
    profile, _ = profile_sources([dump_path], k=5)
    assert len(profile.tables) == 1
    assert profile.tables[0].row_count == 6
    assert any(f.code == "SH007_SQL_PRAGMA_IGNORED" for f in profile.findings)
    assert not any(f.code == "SH008_SQL_STATEMENT_ERROR" for f in profile.findings)

    # Hostile SQL dump: ATTACH, TRIGGER, VIEW, VTABLE, ALTER, load_extension, dialect, syntax err
    hostile_path = tmp_path / "hostile.sql"
    hostile_text = (
        "ENGINE=InnoDB;\n"
        "PRAGMA writable_schema=ON;\n"
        "ATTACH DATABASE ':memory:' AS extra;\n"
        "CREATE TABLE t (id INTEGER PRIMARY KEY, val TEXT);\n"
        "ALTER TABLE t ADD COLUMN x TEXT;\n"
        "CREATE TRIGGER tr AFTER INSERT ON t BEGIN SELECT 1; END;\n"
        "CREATE VIEW v AS SELECT * FROM t;\n"
        "CREATE VIRTUAL TABLE vt USING fts5(a);\n"
        "SELECT load_extension('evil');\n"
        "INVALID SQL SYNTAX;\n"
        "INSERT INTO t VALUES (1, 'ok');\n"
    )
    hostile_path.write_text(hostile_text, encoding="utf-8", newline="\n")
    p_hostile, _ = profile_sources([hostile_path])
    codes = {f.code for f in p_hostile.findings}
    assert "SH004_SQL_NON_SQLITE_DIALECT" in codes
    assert "SH006_SQL_AUTHORIZER_BLOCKED" in codes
    assert "SH008_SQL_STATEMENT_ERROR" in codes
    assert p_hostile.tables[0].row_count == 1

    # UTF-16 encoding detection
    utf16_path = tmp_path / "utf16.sql"
    utf16_path.write_bytes("CREATE TABLE u (id INT);".encode("utf-16"))
    p_u16, _ = profile_sources([utf16_path])
    assert any(f.code == "SH003_SQL_ENCODING_GUESSED" for f in p_u16.findings)

    # dp_epsilon validation error
    with pytest.raises(ValueError):
        profile_sources([], dp_epsilon=Decimal("0"))


@pytest.mark.unit
def test_profile_optional_backends_report_missing_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    monkeypatch.setitem(sys.modules, "duckdb", None)
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)
    d_file = tmp_path / "a.duckdb"
    d_file.write_bytes(b"")
    p_file = tmp_path / "b.parquet"
    p_file.write_bytes(b"")
    profile, _ = profile_sources([d_file, p_file])
    assert sum(1 for f in profile.findings if f.code == "SH009_OPTIONAL_BACKEND_MISSING") == 2


@pytest.mark.unit
def test_profile_edge_cases_cp1258_sql_tail_and_datetime_tz(tmp_path: Path) -> None:
    # SQL dump with cp1258 bytes, statement without trailing semicolon, and max-statements
    cp_sql = tmp_path / "cp1258.sql"
    cp_sql.write_bytes(b"CREATE TABLE t (id INT, note TEXT);\nINSERT INTO t VALUES (1, '\xfe')")
    p_cp, _ = profile_sources([cp_sql])
    assert any(f.code == "SH003_SQL_ENCODING_GUESSED" for f in p_cp.findings)

    # SQLite with non-existent FK target, multiple children counts, and date column
    db_path = tmp_path / "fk_edges.db"
    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("CREATE TABLE p (id INTEGER PRIMARY KEY)")
        conn.execute(
            "CREATE TABLE c (id INTEGER PRIMARY KEY, pid INTEGER REFERENCES p(id), "
            "note TEXT, issue_date TEXT, code TEXT)"
        )
        conn.executemany("INSERT INTO p VALUES (?)", [(i,) for i in range(1, 20)])
        rows_c: list[tuple[int, int | None, str, str, str]] = [
            (1, None, "AB-123456", "2026-01-01", "AB-123456"),
        ]
        for i in range(2, 14):
            rows_c.append((i, 2, "a b c d e", "2026-08-01", "CD-987654"))
        for i in range(14, 17):
            rows_c.append((i, 3, "mô tả ngắn", "2026-02-01", "EF-111222"))
        conn.executemany("INSERT INTO c VALUES (?, ?, ?, ?, ?)", rows_c)
        conn.commit()
    p_fk, _ = profile_sources([db_path], k=2)
    assert len(p_fk.tables) == 2

    # Directory containing empty XML + invalid XML
    xml_dir = tmp_path / "xmls"
    xml_dir.mkdir()
    (xml_dir / "bad.xml").write_text("<broken", encoding="utf-8", newline="\n")
    p_xml, _ = profile_sources([xml_dir])
    assert p_xml.xml_structure is None

    # CSV with BOM/empty rows and code pattern column
    csv_path = tmp_path / "codes.csv"
    csv_path.write_text(
        "col_code,note,issue_date,amount\n"
        "AB-123456,line one,2026-01-01,100000\n"
        "CD-654321,,2026-01-05,200000\n",
        encoding="utf-8-sig",
        newline="\n",
    )
    p_csv, _ = profile_sources([csv_path], k=2)
    assert p_csv.tables
    assert p_csv.tables[0].row_count == 2


@pytest.mark.security
def test_sql_authorizer_blocks_sqlite_master_allows_sqlite_sequence(tmp_path: Path) -> None:
    findings: list[Finding] = []
    auth = _make_sql_authorizer("dump.sql", findings, lambda: False)

    # Non-DDL UPDATE/DELETE on sqlite_master MUST be denied with SH006.
    assert auth(sqlite3.SQLITE_UPDATE, "sqlite_master", "sql", "main", None) == sqlite3.SQLITE_DENY
    assert auth(sqlite3.SQLITE_DELETE, "sqlite_master", None, "main", None) == sqlite3.SQLITE_DENY
    assert len(findings) == 2
    assert all(f.code == "SH006_SQL_AUTHORIZER_BLOCKED" for f in findings)

    # UPDATE/DELETE on sqlite_sequence MUST be allowed for AUTOINCREMENT dumps.
    assert auth(sqlite3.SQLITE_UPDATE, "sqlite_sequence", "seq", "main", None) == sqlite3.SQLITE_OK
    assert auth(sqlite3.SQLITE_DELETE, "sqlite_sequence", None, "main", None) == sqlite3.SQLITE_OK
    assert len(findings) == 2

    # End-to-end dump: sqlite_master modification fails while sqlite_sequence succeeds.
    dump_path = tmp_path / "master_attack.sql"
    dump_path.write_text(
        "CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT);\n"
        "INSERT INTO t (name) VALUES ('ok');\n"
        "UPDATE sqlite_master SET sql = NULL;\n"
        "DELETE FROM sqlite_master;\n"
        "DELETE FROM sqlite_sequence;\n"
        "INSERT INTO sqlite_sequence VALUES ('t', 10);\n",
        encoding="utf-8",
        newline="\n",
    )
    profile, _ = profile_sources([dump_path])
    assert len(profile.tables) == 1
    assert profile.tables[0].row_count == 1
    assert any(f.code == "SH008_SQL_STATEMENT_ERROR" for f in profile.findings)
