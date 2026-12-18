"""Golden snapshot tests for deterministic `audit.json` and `audit.md` outputs."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from syrupy.assertion import SnapshotAssertion

from vn_invoice_mcp.audit import (
    AuditConfig,
    audit_paths,
    render_audit_json,
    render_audit_markdown,
)

FIXED_REF_DATE = date(2026, 12, 18)


@pytest.mark.golden
def test_audit_reports_golden_snapshots(
    valid_dir: Path,
    snapshot: SnapshotAssertion,
) -> None:
    """Verify byte-deterministic JSON and Markdown audit reports over fixed synthetic fixtures."""
    selected = [
        valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml",
        valid_dir / "02_vnpt_2_1_0_tdiep_wrapped_ns.xml",
        valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml",
        valid_dir / "04_viettel_2_1_1_adjustment.xml",
        valid_dir / "05_vnpt_2_1_0_replacement.xml",
        valid_dir / "06_misa_2_1_1_personal_cccd_buyer_branch_seller.xml",
        valid_dir / "08_usd_promo_discount_note_unknown_tags.xml",
    ]
    result = audit_paths(selected, config=AuditConfig(reference_date=FIXED_REF_DATE))

    json_text = render_audit_json(
        result,
        base_dir=valid_dir,
        generated_at="2026-12-18T00:00:00Z",
    )
    md_text = render_audit_markdown(
        result,
        lang="vi",
        base_dir=valid_dir,
        generated_at="2026-12-18T00:00:00Z",
    )

    assert json_text == snapshot(name="audit_json")
    assert md_text == snapshot(name="audit_md")
