"""Unit tests for shadow text/identity generators, NameBlocklist, and regeneration loop."""

from __future__ import annotations

import importlib.util
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from vn_invoice_mcp.core.ids import validate_tax_id
from vn_invoice_mcp.shadow.gen_text import (
    NameBlocklist,
    apply_unicode_edge_cases,
    generate_address,
    generate_code_from_pattern,
    generate_company_name,
    generate_description,
    generate_non_colliding_name,
    generate_person_name,
    generate_synthetic_bank_account,
    generate_synthetic_cccd,
    generate_synthetic_email,
    generate_synthetic_mst,
    generate_synthetic_phone,
    run_regen_loop,
)
from vn_invoice_mcp.shadow.manifest import LEAK_REPORT_FILENAME, MANIFEST_FILENAME, sha256_file
from vn_invoice_mcp.shadow.models import CharClassProfile
from vn_invoice_mcp.shadow.privacy import RealReference, is_real_cccd, is_real_mst
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.vocab import is_vocab_token, tokenize_text

_GUARD_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_sensitive_data.py"


@pytest.mark.unit
def test_synthetic_ids_valid_and_pass_sensitive_guard(tmp_path: Path) -> None:
    rng = Rng(101)
    msts = [generate_synthetic_mst(rng, branch=(i % 3 == 0)) for i in range(30)]
    for mst in msts:
        res = validate_tax_id(mst)
        assert res.valid is True
        assert res.is_synthetic is True
        assert is_real_mst(mst) is False

    cccds = [generate_synthetic_cccd(rng) for _ in range(30)]
    for cccd in cccds:
        assert len(cccd) == 12
        assert is_real_cccd(cccd) is False

    phones = [generate_synthetic_phone(rng) for _ in range(50)]
    for phone in phones:
        assert len(phone) == 10
        assert phone.startswith("0990")
        assert is_real_mst(phone) is False

    accounts = [generate_synthetic_bank_account(rng) for _ in range(20)]
    for acct in accounts:
        assert len(acct) == 14
        assert acct.startswith("9900")

    emails = [generate_synthetic_email(rng, i) for i in range(10)]
    assert all(e.endswith("@example.invalid") for e in emails)

    assert generate_code_from_pattern("AA-9999", rng)[2] == "-"

    # Pass synthetic payload through scripts/check_sensitive_data.py
    spec = importlib.util.spec_from_file_location("check_sensitive_data", _GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sample_xml = tmp_path / "sample.xml"
    sample_xml.write_text(
        json.dumps({"msts": msts, "cccds": cccds, "phones": phones, "accts": accounts}),
        encoding="utf-8",
        newline="\n",
    )
    for mst in msts:
        assert not mod.is_valid_real_enterprise_mst(mst[:10])
    for phone in phones:
        assert not mod.is_valid_real_enterprise_mst(phone)


@pytest.mark.unit
def test_text_generators_vocab_and_unicode_edges() -> None:
    rng = Rng(202)
    for _ in range(50):
        p_name = generate_person_name(rng, unaccented_rate=Decimal("0"), upper_rate=Decimal("0"))
        assert all(is_vocab_token(tok) for tok in tokenize_text(p_name))
        c_name = generate_company_name(
            rng, abbr_cty_rate=Decimal("1"), unaccented_rate=Decimal("1"), upper_rate=Decimal("1")
        )
        assert c_name == c_name.upper()
        addr = generate_address(rng)
        desc = generate_description(rng)
        assert addr and desc

    cc = CharClassProfile(
        upper_rate=Decimal("0"),
        lower_rate=Decimal("1"),
        digit_rate=Decimal("0"),
        vi_diacritic_rate=Decimal("0"),
        other_rate=Decimal("0"),
        nfd_rate=Decimal("1"),
        zero_width_rate=Decimal("1"),
        mojibake_rate=Decimal("1"),
    )
    import unicodedata

    mutated = apply_unicode_edge_cases("Đà Nẵng", rng, cc)
    assert "\u200b" in mutated
    assert mutated != unicodedata.normalize("NFC", mutated)
    assert "Ã©" in unicodedata.normalize("NFC", mutated)
    assert apply_unicode_edge_cases("plain", rng, None) == "plain"


@pytest.mark.unit
def test_name_blocklist_rapidfuzz_and_retry() -> None:
    blocklist = NameBlocklist(["Công ty TNHH Thương mại Ánh Dương"])
    assert "NameBlocklist(count=1)" in repr(blocklist)
    assert blocklist.is_blocked("Công ty TNHH Thương mại Ánh Dương")
    assert blocklist.is_blocked("   ") is False
    assert NameBlocklist().is_blocked("Anything") is False

    rng = Rng(7)
    chosen = generate_non_colliding_name(
        lambda r: generate_company_name(r), rng, blocklist, threshold=85
    )
    assert not blocklist.is_blocked(chosen)

    with pytest.raises(RuntimeError, match="Unable to generate non-colliding"):
        generate_non_colliding_name(
            lambda _r: "Công ty TNHH Thương mại Ánh Dương",
            rng,
            blocklist,
            max_attempts=2,
        )


@pytest.mark.unit
def test_run_regen_loop_converges_and_enforces_max_rounds(tmp_path: Path) -> None:
    # 1) Converges on round 1 -> manifest_sha256 matches final manifest on disk
    dir_ok = tmp_path / "regen_ok"
    dir_ok.mkdir()
    csv_path = dir_ok / "rows.csv"
    csv_path.write_text("name,status\nCông ty TNHH Hội An,OPEN\n", encoding="utf-8", newline="\n")
    (dir_ok / "profile.json").write_text('{"schema_version":"1.0"}\n', encoding="utf-8")
    p_sha = sha256_file(dir_ok / "profile.json")
    real = RealReference(rare_phrases=frozenset({"công ty tnhh hội an"}), k=5)

    calls = 0

    def _fix(_cands: Any, _rng: Rng) -> None:
        nonlocal calls
        calls += 1
        csv_path.write_text("name,status\nCông ty TNHH Đà Nẵng,OPEN\n", encoding="utf-8")

    report_ok = run_regen_loop(
        dir_ok,
        real=real,
        seed=99,
        profile_sha256=p_sha,
        row_counts={"rows.csv": 1},
        regen_callback=_fix,
        max_rounds=5,
    )
    assert calls == 1
    assert report_ok.passed is True
    assert report_ok.regen_candidates == ()
    assert report_ok.manifest_sha256 == sha256_file(dir_ok / MANIFEST_FILENAME)

    # 2) Never fixes -> fails cleanly after max_rounds with LK009 and matching manifest_sha256
    dir_fail = tmp_path / "regen_fail"
    dir_fail.mkdir()
    (dir_fail / "rows.csv").write_text(
        "name,status\nCông ty TNHH Hội An,OPEN\n", encoding="utf-8", newline="\n"
    )
    (dir_fail / "profile.json").write_text('{"schema_version":"1.0"}\n', encoding="utf-8")
    report_fail = run_regen_loop(
        dir_fail,
        real=real,
        seed=99,
        profile_sha256=sha256_file(dir_fail / "profile.json"),
        row_counts={"rows.csv": 1},
        regen_callback=lambda _c, _r: None,
        max_rounds=3,
    )
    assert report_fail.passed is False
    assert any(f.code == "LK009_REGEN_LIMIT_EXCEEDED" for f in report_fail.failures)
    assert report_fail.manifest_sha256 == sha256_file(dir_fail / MANIFEST_FILENAME)
    assert (dir_fail / LEAK_REPORT_FILENAME).is_file()

    with pytest.raises(ValueError):
        run_regen_loop(
            dir_fail,
            real=real,
            seed=1,
            profile_sha256=p_sha,
            row_counts={},
            regen_callback=lambda _c, _r: None,
            max_rounds=0,
        )
