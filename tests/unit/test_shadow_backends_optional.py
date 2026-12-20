"""Unit tests for optional DuckDB/Parquet shadow adapters."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from vn_invoice_mcp.shadow.backends_optional import read_duckdb_tables, read_parquet_table


@pytest.mark.unit
def test_missing_duckdb_raises_runtime_error_with_install_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "duckdb", None)
    with pytest.raises(RuntimeError, match=r'pip install "vn-invoice-mcp\[sql\]"'):
        read_duckdb_tables(tmp_path / "sample.duckdb")


@pytest.mark.unit
def test_missing_pyarrow_raises_runtime_error_with_install_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "pyarrow", None)
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", None)
    with pytest.raises(RuntimeError, match=r'pip install "vn-invoice-mcp\[parquet\]"'):
        read_parquet_table(tmp_path / "sample.parquet")


@pytest.mark.unit
def test_duckdb_read_when_installed(tmp_path: Path) -> None:
    duckdb = pytest.importorskip("duckdb")
    db_path = tmp_path / "test.duckdb"
    conn = duckdb.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE t (id INTEGER, amt DOUBLE)")
        conn.execute("INSERT INTO t VALUES (1, 12.5)")
    finally:
        conn.close()
    tables = read_duckdb_tables(db_path)
    assert len(tables) == 1
    assert tables[0].name == "t"


@pytest.mark.unit
def test_parquet_read_when_installed(tmp_path: Path) -> None:
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    pq_path = tmp_path / "test.parquet"
    pq.write_table(pa.table({"id": [1, 2], "amt": [10.5, 20.0]}), str(pq_path))
    table = read_parquet_table(pq_path)
    assert table.columns == ("id", "amt")
    assert len(table.rows) == 2
