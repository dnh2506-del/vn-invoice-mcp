"""Unit tests for synthetic SQLite shadow DB and `schema.sql` generation."""

from __future__ import annotations

import contextlib
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.shadow.gen_sql import generate_sql_shadow
from vn_invoice_mcp.shadow.models import (
    ColumnProfile,
    ForeignKeyProfile,
    ShadowProfile,
    TableProfile,
)
from vn_invoice_mcp.shadow.privacy import compute_amount_stats


def _make_sql_profile(orphan_rate: Decimal) -> ShadowProfile:
    amt = compute_amount_stats([Decimal("100000"), Decimal("500000")])
    parents = TableProfile(
        name="parents",
        source_kind="sqlite",
        row_count=10,
        primary_keys=("id",),
        columns=(
            ColumnProfile(
                name="id",
                column_kind="numeric",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="name",
                column_kind="string",
                is_sensitive=True,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
        ),
    )
    children = TableProfile(
        name="children",
        source_kind="sqlite",
        row_count=10,
        primary_keys=("id",),
        foreign_keys=(
            ForeignKeyProfile(
                from_table="children",
                from_column="parent_id",
                to_table="parents",
                to_column="id",
                orphan_rate=orphan_rate,
            ),
        ),
        columns=(
            ColumnProfile(
                name="id",
                column_kind="numeric",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="parent_id",
                column_kind="numeric",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="amount",
                column_kind="amount",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
                amount_stats=amt,
            ),
            ColumnProfile(
                name="status",
                column_kind="categorical",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
                categories={"OPEN": 6, "PAID": 4},
            ),
            ColumnProfile(
                name="issue_date",
                column_kind="date",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="flag",
                column_kind="boolean",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
        ),
    )
    # Deliberately place children before parents to verify topological sort.
    return ShadowProfile(tables=(children, parents))


@pytest.mark.unit
def test_generate_sql_shadow_fk_integrity_no_real_and_determinism(tmp_path: Path) -> None:
    prof = _make_sql_profile(orphan_rate=Decimal("0"))
    r1 = generate_sql_shadow(prof, tmp_path / "sql1", rows=15, seed=33)
    r2 = generate_sql_shadow(prof, tmp_path / "sql2", rows=15, seed=33)

    assert r1.canonical_hash == r2.canonical_hash
    assert r1.orphan_count == 0
    assert r1.schema_path.is_file()

    with contextlib.closing(sqlite3.connect(str(r1.db_path))) as conn:
        assert conn.execute("PRAGMA foreign_key_check;").fetchall() == []

        # __shadow_manifest__ MUST contain ONLY (schema_version, is_synthetic, seed)
        manifest_cols = [r[1] for r in conn.execute("PRAGMA table_info(__shadow_manifest__)")]
        assert manifest_cols == ["schema_version", "is_synthetic", "seed"]
        manifest_row = conn.execute("SELECT * FROM __shadow_manifest__").fetchone()
        assert manifest_row == ("1.0", 1, 33)

        # ZERO REAL columns anywhere in shadow.db
        for (tbl_name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ):
            for info in conn.execute(f'PRAGMA table_info("{tbl_name}")'):
                assert str(info[2]).upper() != "REAL"

    # Intentional orphans case
    prof_orphan = _make_sql_profile(orphan_rate=Decimal("1"))
    r_orphan = generate_sql_shadow(prof_orphan, tmp_path / "sql_orphan", rows=10, seed=44)
    assert r_orphan.orphan_count == 10

    with pytest.raises(ValueError):
        generate_sql_shadow(prof, tmp_path / "bad", rows=0, seed=1)


@pytest.mark.unit
def test_generate_sql_shadow_composite_pk_string_fk_and_cycles(tmp_path: Path) -> None:
    from vn_invoice_mcp.shadow.models import RelativeDateStats

    date_stats = RelativeDateStats(
        anchor_weekday=1,
        min_offset_days=0,
        max_offset_days=30,
        offset_bin_edges=(0, 15, 31),
        offset_bin_counts=(5, 5),
        tz_shift_rate=Decimal("0"),
    )
    tbl_a = TableProfile(
        name="alpha",
        source_kind="sqlite",
        row_count=5,
        primary_keys=("code",),
        foreign_keys=(
            ForeignKeyProfile(
                from_table="alpha",
                from_column="beta_ref",
                to_table="beta",
                to_column="code",
                orphan_rate=Decimal("0.5"),
            ),
        ),
        columns=(
            ColumnProfile(
                name="code",
                column_kind="string",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="sub_id",
                column_kind="numeric",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="beta_ref",
                column_kind="string",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="cccd",
                column_kind="numeric_id",
                is_sensitive=True,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="tag",
                column_kind="string",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
                code_patterns={"AA-999": Decimal("1")},
            ),
            ColumnProfile(
                name="opt_note",
                column_kind="string",
                is_sensitive=True,
                null_rate=Decimal("1"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="issue_date",
                column_kind="date",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
                date_stats=date_stats,
            ),
        ),
    )
    tbl_b = TableProfile(
        name="beta",
        source_kind="sqlite",
        row_count=5,
        primary_keys=("code",),
        foreign_keys=(
            ForeignKeyProfile(
                from_table="beta",
                from_column="alpha_ref",
                to_table="alpha",
                to_column="code",
                orphan_rate=Decimal("0"),
            ),
        ),
        columns=(
            ColumnProfile(
                name="code",
                column_kind="string",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="alpha_ref",
                column_kind="string",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
        ),
    )
    tbl_comp = TableProfile(
        name="composite_items",
        source_kind="sqlite",
        row_count=3,
        primary_keys=("k1", "k2"),
        columns=(
            ColumnProfile(
                name="k1",
                column_kind="string",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
            ColumnProfile(
                name="k2",
                column_kind="numeric",
                is_sensitive=False,
                null_rate=Decimal("0"),
                duplicate_rate=Decimal("0"),
            ),
        ),
    )
    res = generate_sql_shadow(
        ShadowProfile(tables=(tbl_a, tbl_b, tbl_comp)), tmp_path / "cyclic", rows=8, seed=9
    )
    assert res.db_path.is_file()
    assert res.row_counts == {"alpha": 8, "beta": 8, "composite_items": 8}
