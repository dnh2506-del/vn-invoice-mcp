"""Optional lazy-loaded adapters for `.duckdb` and `.parquet` shadow profiling sources."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from vn_invoice_mcp.shadow.privacy import to_decimal_safe


@dataclass(frozen=True, slots=True)
class OptionalTableData:
    """In-memory normalized table extracted from an optional DuckDB or Parquet backend."""

    name: str
    columns: tuple[str, ...]
    rows: tuple[tuple[object, ...], ...]


def _normalize_optional_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, Decimal, str)):
        return value
    dec = to_decimal_safe(value)
    if dec is not None:
        return dec
    return value


def read_duckdb_tables(path: Path) -> list[OptionalTableData]:
    """Read all user tables from a `.duckdb` file in hardened read-only mode."""
    try:
        import duckdb
    except ImportError as exc:
        raise RuntimeError(
            "Reading .duckdb files requires optional extra 'sql'. "
            'Install with: pip install "vn-invoice-mcp[sql]"'
        ) from exc

    conn = duckdb.connect(
        database=str(path),
        read_only=True,
        config={
            "enable_external_access": False,
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
        },
    )
    try:
        table_rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' AND table_type = 'BASE TABLE' "
            "ORDER BY table_name"
        ).fetchall()
        tables: list[OptionalTableData] = []
        for row in table_rows:
            table_name = str(row[0])
            quoted = '"' + table_name.replace('"', '""') + '"'
            cursor = conn.execute(f"SELECT * FROM {quoted}")
            desc = cursor.description or ()
            cols = tuple(str(col[0]) for col in desc)
            raw_rows = cursor.fetchall()
            norm_rows = tuple(tuple(_normalize_optional_value(val) for val in r) for r in raw_rows)
            tables.append(OptionalTableData(name=table_name, columns=cols, rows=norm_rows))
        return tables
    finally:
        conn.close()


def read_parquet_table(path: Path) -> OptionalTableData:
    """Read a `.parquet` file into an `OptionalTableData` with Decimal numeric normalization."""
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise RuntimeError(
            "Reading .parquet files requires optional extra 'parquet'. "
            'Install with: pip install "vn-invoice-mcp[parquet]"'
        ) from exc

    table = pq.read_table(str(path))
    cols = tuple(str(name) for name in table.column_names)
    col_values = [
        [_normalize_optional_value(item) for item in table.column(name).to_pylist()]
        for name in cols
    ]
    row_count = table.num_rows
    rows = tuple(
        tuple(col_values[c_idx][r_idx] for c_idx in range(len(cols))) for r_idx in range(row_count)
    )
    return OptionalTableData(name=path.stem, columns=cols, rows=rows)
