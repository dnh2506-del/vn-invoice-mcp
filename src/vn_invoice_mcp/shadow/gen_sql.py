"""Synthetic SQLite DB + `schema.sql` generator preserving FK cardinality and orphan rates."""

from __future__ import annotations

import contextlib
import sqlite3
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from vn_invoice_mcp.shadow.gen_numeric import (
    DEFAULT_REFERENCE_DATE,
    choose_synthetic_anchor,
    sample_amount,
    sample_relative_date,
)
from vn_invoice_mcp.shadow.gen_text import (
    NameBlocklist,
    generate_code_from_pattern,
    generate_company_name,
    generate_non_colliding_name,
    generate_synthetic_cccd,
)
from vn_invoice_mcp.shadow.manifest import canonical_sqlite_hash, sha256_file, write_shadow_manifest
from vn_invoice_mcp.shadow.models import (
    ColumnProfile,
    ForeignKeyProfile,
    ShadowProfile,
    TableProfile,
)
from vn_invoice_mcp.shadow.privacy import RealReference, write_profile_json
from vn_invoice_mcp.shadow.rng import Rng


@dataclass(frozen=True, slots=True)
class SqlShadowResult:
    """Output summary returned by `generate_sql_shadow`."""

    out_dir: Path
    db_path: Path
    schema_path: Path
    canonical_hash: str
    manifest_sha256: str
    row_counts: dict[str, int]
    orphan_count: int


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sqlite_col_type(col: ColumnProfile) -> str:
    # NEVER emit REAL columns: money stored as INTEGER (or TEXT Decimal if fractional).
    if col.column_kind in ("amount", "numeric", "boolean"):
        return "INTEGER"
    return "TEXT"


def _topological_sort_tables(tables: tuple[TableProfile, ...]) -> list[TableProfile]:
    by_name = {t.name: t for t in tables}
    deps: dict[str, set[str]] = {t.name: set() for t in tables}
    for t in tables:
        for fk in t.foreign_keys:
            if fk.to_table in by_name and fk.to_table != t.name:
                deps[t.name].add(fk.to_table)

    ordered: list[TableProfile] = []
    remaining = sorted(by_name)
    placed: set[str] = set()
    while remaining:
        ready = [name for name in remaining if deps[name] <= placed]
        if not ready:
            # Break cycle deterministically by sorted table name.
            ready = [remaining[0]]
        for name in ready:
            ordered.append(by_name[name])
            placed.add(name)
            remaining.remove(name)
    return ordered


def _build_create_table_sql(tbl: TableProfile) -> str:
    col_defs: list[str] = []
    pk_set = set(tbl.primary_keys)
    single_pk = tbl.primary_keys[0] if len(tbl.primary_keys) == 1 else None
    for col in tbl.columns:
        ctype = _sqlite_col_type(col)
        if col.name == single_pk:
            col_defs.append(f"{_quote_ident(col.name)} {ctype} PRIMARY KEY")
        else:
            col_defs.append(f"{_quote_ident(col.name)} {ctype}")
    if len(pk_set) > 1:
        pk_expr = ", ".join(_quote_ident(c) for c in tbl.primary_keys)
        col_defs.append(f"PRIMARY KEY ({pk_expr})")
    for fk in tbl.foreign_keys:
        col_defs.append(
            f"FOREIGN KEY ({_quote_ident(fk.from_column)}) "
            f"REFERENCES {_quote_ident(fk.to_table)} ({_quote_ident(fk.to_column)})"
        )
    return f"CREATE TABLE {_quote_ident(tbl.name)} (\n  " + ",\n  ".join(col_defs) + "\n);"


def _sample_value(
    col: ColumnProfile,
    row_idx: int,
    *,
    is_pk: bool,
    rng: Rng,
    blocklist: NameBlocklist,
    anchor: date,
) -> object:
    if is_pk:
        return row_idx + 1 if _sqlite_col_type(col) == "INTEGER" else f"ID_{row_idx + 1:06d}"
    if col.null_rate > Decimal("0") and rng.uniform_open_decimal() <= col.null_rate:
        return None
    if col.column_kind == "amount" and col.amount_stats is not None:
        return int(sample_amount(col.amount_stats, rng))
    if col.column_kind == "numeric":
        return rng.randint(1, 100)
    if col.column_kind == "numeric_id":
        return generate_synthetic_cccd(rng)
    if col.column_kind == "boolean":
        return rng.randint(0, 1)
    if col.column_kind == "date":
        if col.date_stats is not None:
            sampled, _ = sample_relative_date(col.date_stats, anchor, rng)
            return sampled.isoformat()
        return (anchor + timedelta(days=rng.randint(0, 60))).isoformat()
    if col.column_kind == "categorical" and col.categories:
        items = sorted(col.categories)
        weights = [max(1, col.categories[k]) for k in items]
        chosen = rng.weighted_choice(items, weights)
        return "KHAC" if chosen == "__OTHER__" else chosen
    if col.code_patterns:
        return generate_code_from_pattern(rng.choice(sorted(col.code_patterns)), rng)
    return generate_non_colliding_name(lambda r: generate_company_name(r), rng, blocklist)


def _sample_fk_parent(
    fk: ForeignKeyProfile,
    parent_values: list[object],
    rng: Rng,
) -> tuple[object, bool]:
    if not parent_values:
        return None, False
    if fk.orphan_rate > Decimal("0") and rng.uniform_open_decimal() <= fk.orphan_rate:
        sample = parent_values[0]
        if isinstance(sample, int):
            return 9_999_999 + rng.randint(1, 999), True
        return f"ORPHAN_{rng.randint(1000, 9999)}", True
    return rng.choice(parent_values), False


def generate_sql_shadow(
    profile: ShadowProfile,
    out_dir: Path,
    *,
    rows: int,
    seed: int,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    real: RealReference | None = None,
) -> SqlShadowResult:
    """Generate `shadow.db` (zero REAL columns) + `schema.sql` + `__shadow_manifest__`."""
    if rows < 1:
        raise ValueError("rows must be >= 1")
    out_dir.mkdir(parents=True, exist_ok=True)
    db_path = out_dir / "shadow.db"
    if db_path.exists():
        db_path.unlink()
    schema_path = out_dir / "schema.sql"

    rng = Rng(seed)
    blocklist = NameBlocklist(real.real_names_raw if real is not None else ())
    ordered_tables = _topological_sort_tables(profile.tables)

    has_intentional_orphans = any(
        fk.orphan_rate > Decimal("0") for tbl in ordered_tables for fk in tbl.foreign_keys
    )

    manifest_ddl = (
        "CREATE TABLE __shadow_manifest__ (\n"
        "  schema_version TEXT NOT NULL,\n"
        "  is_synthetic INTEGER NOT NULL,\n"
        "  seed INTEGER NOT NULL\n"
        ");"
    )
    ddl_statements = [manifest_ddl, *(_build_create_table_sql(tbl) for tbl in ordered_tables)]
    schema_sql = unicodedata.normalize("NFC", "\n\n".join(ddl_statements) + "\n")
    schema_path.write_text(schema_sql, encoding="utf-8", newline="\n")

    pk_pool: dict[tuple[str, str], list[object]] = defaultdict(list)
    row_counts: dict[str, int] = {}
    orphan_count = 0

    with contextlib.closing(sqlite3.connect(str(db_path))) as conn:
        # Set foreign_keys BEFORE any transaction (never toggle inside a BEGIN..COMMIT block).
        if has_intentional_orphans:
            conn.execute("PRAGMA foreign_keys = OFF;")
        else:
            conn.execute("PRAGMA foreign_keys = ON;")

        conn.execute(manifest_ddl)
        conn.execute(
            "INSERT INTO __shadow_manifest__ (schema_version, is_synthetic, seed) VALUES (?, ?, ?)",
            ("1.0", 1, seed),
        )
        for tbl in ordered_tables:
            conn.execute(_build_create_table_sql(tbl))
        conn.commit()

        # Populate tables in topological parent-before-child order inside a single transaction.
        with conn:
            for tbl in ordered_tables:
                fk_by_col = {fk.from_column: fk for fk in tbl.foreign_keys}
                pk_set = set(tbl.primary_keys)
                col_anchors = [
                    choose_synthetic_anchor(col.date_stats, reference_date=reference_date, rng=rng)
                    if col.date_stats is not None
                    else date(reference_date.year, 1, 15)
                    for col in tbl.columns
                ]
                quoted_tbl = _quote_ident(tbl.name)
                col_list = ", ".join(_quote_ident(c.name) for c in tbl.columns)
                placeholders = ", ".join("?" for _ in tbl.columns)
                insert_sql = f"INSERT INTO {quoted_tbl} ({col_list}) VALUES ({placeholders})"

                for r_idx in range(rows):
                    vals: list[object] = []
                    for c_idx, col in enumerate(tbl.columns):
                        if col.name in fk_by_col:
                            fk = fk_by_col[col.name]
                            parent_vals = pk_pool.get((fk.to_table, fk.to_column), [])
                            val, is_orphan = _sample_fk_parent(fk, parent_vals, rng)
                            if is_orphan:
                                orphan_count += 1
                            vals.append(val)
                        else:
                            val = _sample_value(
                                col,
                                r_idx,
                                is_pk=(col.name in pk_set),
                                rng=rng,
                                blocklist=blocklist,
                                anchor=col_anchors[c_idx],
                            )
                            vals.append(val)
                            if col.name in pk_set and val is not None:
                                pk_pool[(tbl.name, col.name)].append(val)
                    conn.execute(insert_sql, vals)
                row_counts[tbl.name] = rows

        # Re-enable FK enforcement after load and verify zero unexpected violations.
        conn.execute("PRAGMA foreign_keys = ON;")
        fk_check_rows = conn.execute("PRAGMA foreign_key_check;").fetchall()
        if not has_intentional_orphans and fk_check_rows:
            raise RuntimeError(f"Unexpected FK violation in generated shadow.db: {fk_check_rows}")

    c_hash = canonical_sqlite_hash(db_path)
    profile_sha = ""
    write_profile_json(profile, out_dir / "profile.json", real=real)
    profile_sha = sha256_file(out_dir / "profile.json")
    _, manifest_sha = write_shadow_manifest(
        out_dir,
        seed=seed,
        profile_sha256=profile_sha,
        row_counts=row_counts,
    )
    return SqlShadowResult(
        out_dir=out_dir,
        db_path=db_path,
        schema_path=schema_path,
        canonical_hash=c_hash,
        manifest_sha256=manifest_sha,
        row_counts=row_counts,
        orphan_count=orphan_count,
    )
