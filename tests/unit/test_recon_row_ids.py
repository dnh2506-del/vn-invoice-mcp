"""Unit tests for recon/row_ids.py canonical IDs, effective VND, and input hashing."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from vn_invoice_mcp.models import MatchResult, MatchTier, ReasonCode, ReconConfig, ReconResult, Row
from vn_invoice_mcp.recon.row_ids import (
    build_row_id_map,
    compute_recon_input_hash,
    compute_result_input_hash,
    format_group_row_ids,
    format_row_id,
    get_group_member_refs,
    is_active_two_sided_group,
    normalize_row_id,
    resolve_match_ids,
    strip_spreadsheet_escape,
    to_effective_vnd,
)


@pytest.mark.unit
def test_row_id_formatting_and_normalization() -> None:
    """Canonical Row IDs pad to 6 digits, strip escape apostrophes, and reject invalid inputs."""
    assert format_row_id("A", 1) == "A-000001"
    assert format_row_id("B", 42) == "B-000042"
    with pytest.raises(ValueError, match=">= 1"):
        format_row_id("A", 0)

    assert strip_spreadsheet_escape(" 'B-3 ") == "B-3"
    assert strip_spreadsheet_escape("A-1") == "A-1"

    assert normalize_row_id("a-1") == "A-000001"
    assert normalize_row_id("'b-00012") == "B-000012"
    assert normalize_row_id("  B-99  ") == "B-000099"
    assert normalize_row_id("") is None
    assert normalize_row_id("C-1") is None
    assert normalize_row_id("A-0") is None
    assert normalize_row_id("A-abc") is None


@pytest.mark.unit
def test_to_effective_vnd_and_currency_safety() -> None:
    """Effective VND converts positive FX rates with ROUND_HALF_UP and returns None if missing."""
    assert to_effective_vnd(None, "VND", None) is None
    assert to_effective_vnd(Decimal("1000"), None, None) == Decimal("1000")
    assert to_effective_vnd(Decimal("1000"), "vnd", None) == Decimal("1000")
    assert to_effective_vnd(Decimal("100.5"), "USD", Decimal("25000")) == Decimal("2512500")
    assert to_effective_vnd(Decimal("100"), "USD", None) is None
    assert to_effective_vnd(Decimal("100"), "USD", Decimal("0")) is None


@pytest.mark.unit
def test_build_row_id_map_and_group_helpers() -> None:
    """Row IDs depend strictly on sorted ref order, never on input row sequence."""
    ra1 = Row(source_id="a", ref="a#z", amount=Decimal("100"))
    ra2 = Row(source_id="a", ref="a#a", amount=Decimal("200"))
    rb1 = Row(source_id="b", ref="b#2", amount=Decimal("300"))
    grp = MatchResult(
        tier=MatchTier.GREEN,
        reason_code=ReasonCode.R_GREEN_KEY,
        level="group",
        a_ref="grpA",
        b_ref="grpB",
        a_group_id="grpA",
        b_group_id="grpB",
        evidence={"member_refs_a": "a#z, a#a", "member_refs_b": "b#2"},
    )
    pair = MatchResult(
        tier=MatchTier.GREEN,
        reason_code=ReasonCode.R_GREEN_KEY,
        a_ref="a#a",
        b_ref="b#2",
    )
    result = ReconResult(
        rows_a=(ra1, ra2),
        rows_b=(rb1,),
        row_matches=(pair,),
        group_matches=(grp,),
    )
    id_map = build_row_id_map(result)
    assert id_map.a_ref_to_id["a#a"] == "A-000001"
    assert id_map.a_ref_to_id["a#z"] == "A-000002"
    assert id_map.b_ref_to_id["b#2"] == "B-000001"
    assert format_group_row_ids(["a#z", "a#a"], id_map.a_ref_to_id) == "A-000001;A-000002"

    assert get_group_member_refs(grp, "a") == ("a#a", "a#z")
    assert get_group_member_refs(pair, "a") == ("a#a",)
    assert is_active_two_sided_group(grp, (pair,)) is True
    assert is_active_two_sided_group(pair, (pair,)) is False

    # Singleton __row__ group is NOT active two-sided group
    single_grp = MatchResult(
        tier=MatchTier.GREEN,
        reason_code=ReasonCode.R_GREEN_KEY,
        level="group",
        a_ref="a#a",
        b_ref="b#2",
        a_group_id="__row__:a#a",
        b_group_id="__row__:b#2",
    )
    assert is_active_two_sided_group(single_grp, (pair,)) is False

    # 1-1 named group already covered by exact row_match is NOT active two-sided group
    dup_named_grp = MatchResult(
        tier=MatchTier.GREEN,
        reason_code=ReasonCode.R_GREEN_KEY,
        level="group",
        a_ref="g1",
        b_ref="g2",
        a_group_id="g1",
        b_group_id="g2",
        a_member_refs=("a#a",),
        b_member_refs=("b#2",),
    )
    assert is_active_two_sided_group(dup_named_grp, (pair,)) is False
    # Different single group member not in row_matches IS active
    other_named_grp = dup_named_grp.model_copy(update={"a_member_refs": ("a#z",)})
    assert is_active_two_sided_group(other_named_grp, (pair,)) is True

    row_mids, grp_mids = resolve_match_ids(result)
    assert row_mids == ("M-000001",)
    assert grp_mids == ("G-000001",)

    cfg = ReconConfig()
    h1 = compute_recon_input_hash([ra1, ra2], [rb1], cfg)
    h2 = compute_recon_input_hash([ra2, ra1], [rb1], cfg)
    assert h1 == h2
    assert len(h1) == 64

    # Fallback hash on result with empty rows_a/rows_b
    empty_rows_res = ReconResult(row_matches=(pair,), config=cfg)
    assert len(compute_result_input_hash(empty_rows_res)) == 64
    with_hash = empty_rows_res.model_copy(update={"input_hash": "abc123"})
    assert compute_result_input_hash(with_hash) == "abc123"
    assert compute_result_input_hash(result) == h1
    assert Row(source_id="a", ref="r", row_date=date(2026, 1, 1)).ref == "r"
