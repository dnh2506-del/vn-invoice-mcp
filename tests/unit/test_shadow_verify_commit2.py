"""Commit 2 tests: verify_fidelity, publish_examples, 2,000-row negative control, & caplog."""

from __future__ import annotations

import csv
import json
import logging
from decimal import Decimal
from pathlib import Path

import pytest

from vn_invoice_mcp.core.errors import SecurityBoundaryError
from vn_invoice_mcp.shadow.gen_excel import generate_excel_from_profile
from vn_invoice_mcp.shadow.gen_invoice import generate_invoices
from vn_invoice_mcp.shadow.gen_numeric import DEFAULT_REFERENCE_DATE
from vn_invoice_mcp.shadow.gen_text import run_regen_loop
from vn_invoice_mcp.shadow.manifest import (
    LEAK_REPORT_FILENAME,
    MANIFEST_FILENAME,
    sha256_file,
    write_shadow_manifest,
)
from vn_invoice_mcp.shadow.models import ColumnProfile, ShadowProfile, TableProfile
from vn_invoice_mcp.shadow.privacy import (
    FIXED_AMOUNT_BIN_EDGES,
    RealReference,
    compute_amount_stats,
    write_profile_json,
)
from vn_invoice_mcp.shadow.profiler import profile_sources
from vn_invoice_mcp.shadow.rng import Rng
from vn_invoice_mcp.shadow.verify import (
    FidelityThresholds,
    _is_unsafe_manifest_key,
    _ks_at_bin_edges,
    publish_examples,
    verify_fidelity,
    verify_leak,
)


def _write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _build_clean_publishable_dir(shadow_dir: Path) -> Path:
    shadow_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(
        shadow_dir / "data.csv",
        ["name", "status", "amount"],
        [["Công ty TNHH Đà Nẵng", "PAID", 150000]] * 10,
    )
    prof = ShadowProfile(tables=())
    write_profile_json(prof, shadow_dir / "profile.json")
    write_shadow_manifest(
        shadow_dir,
        seed=1,
        profile_sha256=sha256_file(shadow_dir / "profile.json"),
        row_counts={"data.csv": 10},
    )
    report = verify_leak(shadow_dir, RealReference(), k=5)
    assert report.passed is True
    return shadow_dir


@pytest.mark.unit
def test_verify_fidelity_bin_edges_ks_ties_empty_and_dp(tmp_path: Path) -> None:
    # Exact tie handling at bin_edges (no interpolation).
    ref_stats = compute_amount_stats([Decimal("100000")] * 5 + [Decimal("500000")] * 5)
    ok, stat, num, denom = _ks_at_bin_edges(
        ref_stats, [Decimal("100000")] * 5 + [Decimal("500000")] * 5, Decimal("0.05")
    )
    assert ok is True
    assert stat == Decimal("0")
    assert num == 0 and denom > 0

    bad_ok, bad_stat, _, _ = _ks_at_bin_edges(
        ref_stats, [Decimal("999999999")] * 10, Decimal("0.05")
    )
    assert bad_ok is False
    assert bad_stat > Decimal("0.05")

    empty_ok, _, _, _ = _ks_at_bin_edges(ref_stats, [], Decimal("0.05"))
    assert empty_ok is False

    # Build a matching shadow CSV + XML dir and test verify_fidelity PASS + DP relaxation
    shadow_dir = tmp_path / "fid_ok"
    shadow_dir.mkdir()
    _write_csv(
        shadow_dir / "data.csv",
        ["amount"],
        [[100000]] * 10 + [[500000]] * 10,
    )
    prof = ShadowProfile(
        tables=(
            TableProfile(
                name="data",
                source_kind="csv",
                row_count=20,
                columns=(
                    ColumnProfile(
                        name="amount",
                        column_kind="amount",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0.9"),
                        amount_stats=compute_amount_stats(
                            [Decimal("100000")] * 10 + [Decimal("500000")] * 10
                        ),
                    ),
                ),
            ),
        )
    )
    rep_ok = verify_fidelity(prof, shadow_dir, FidelityThresholds())
    assert rep_ok.passed is True
    assert rep_ok.dp_relaxed is False

    # DP-relaxed mode
    prof_dp = prof.model_copy(update={"dp_epsilon": Decimal("1.0")})
    rep_dp = verify_fidelity(prof_dp, shadow_dir, FidelityThresholds())
    assert rep_dp.dp_relaxed is True

    # Empty sample emits Finding SH011 without ZeroDivisionError
    empty_dir = tmp_path / "fid_empty"
    empty_dir.mkdir()
    rep_empty = verify_fidelity(prof, empty_dir)
    assert rep_empty.passed is False
    assert any(f.code == "SH011_FIDELITY_EMPTY_SAMPLE" for f in rep_empty.findings)

    # XML fidelity check
    xml_dir = tmp_path / "fid_xml"
    generate_invoices(xml_dir, count=6, seed=11, include_chains=False)
    xml_prof, _ = profile_sources([xml_dir / "xml"], reference_date=DEFAULT_REFERENCE_DATE)
    rep_xml = verify_fidelity(xml_prof, xml_dir, reference_date=DEFAULT_REFERENCE_DATE)
    assert rep_xml.passed is True

    # Missing XML sample emits SH011
    rep_no_xml = verify_fidelity(xml_prof, empty_dir)
    assert any(f.code == "SH011_FIDELITY_EMPTY_SAMPLE" for f in rep_no_xml.findings)

    # Fixed bin edges sanity
    assert 1_000_000_000 in FIXED_AMOUNT_BIN_EDGES


@pytest.mark.security
def test_publish_examples_pass_nonexistent_and_empty_and_reject_tampering(tmp_path: Path) -> None:
    # 1) PASS when examples_dir does not exist yet
    src1 = _build_clean_publishable_dir(tmp_path / "src1")
    dst_new = tmp_path / "examples_new"
    assert not dst_new.exists()
    out1 = publish_examples(src1, dst_new, src1 / LEAK_REPORT_FILENAME)
    assert out1 == dst_new
    assert (dst_new / "data.csv").is_file()
    assert (dst_new / MANIFEST_FILENAME).is_file()
    assert (dst_new / LEAK_REPORT_FILENAME).is_file()

    # 2) PASS when examples_dir already exists and is empty
    dst_empty = tmp_path / "examples_empty"
    dst_empty.mkdir()
    out2 = publish_examples(src1, dst_empty, src1 / LEAK_REPORT_FILENAME)
    assert out2 == dst_empty
    assert (dst_empty / "data.csv").is_file()

    # 3) REJECT when examples_dir is non-empty or is a file
    with pytest.raises(SecurityBoundaryError, match="not empty"):
        publish_examples(src1, dst_empty, src1 / LEAK_REPORT_FILENAME)
    not_a_dir = tmp_path / "file_dst"
    not_a_dir.write_text("x", encoding="utf-8")
    with pytest.raises(SecurityBoundaryError, match="not a directory"):
        publish_examples(src1, not_a_dir, src1 / LEAK_REPORT_FILENAME)

    # 4) REJECT missing shadow_dir / missing leak_report
    with pytest.raises(SecurityBoundaryError):
        publish_examples(tmp_path / "missing_src", tmp_path / "d_miss")
    with pytest.raises(SecurityBoundaryError):
        publish_examples(src1, tmp_path / "d_norep", tmp_path / "nope.json")

    # 5) REJECT failed leak_report (passed=False)
    src_fail = _build_clean_publishable_dir(tmp_path / "src_fail")
    rep_fail = verify_leak(
        src_fail, RealReference(sensitive_values=frozenset({"công ty tnhh đà nẵng"}))
    )
    assert rep_fail.passed is False
    dst_fail = tmp_path / "d_fail"
    with pytest.raises(SecurityBoundaryError, match="passed is not True"):
        publish_examples(src_fail, dst_fail)
    assert not dst_fail.exists()

    # 6) REJECT modified data file
    src_mod = _build_clean_publishable_dir(tmp_path / "src_mod")
    (src_mod / "data.csv").write_text("tampered\n", encoding="utf-8")
    with pytest.raises(SecurityBoundaryError, match="SHA-256 mismatch"):
        publish_examples(src_mod, tmp_path / "d_mod")

    # 7) REJECT modified manifest
    src_man = _build_clean_publishable_dir(tmp_path / "src_man")
    man_path = src_man / MANIFEST_FILENAME
    man_path.write_text(man_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(SecurityBoundaryError, match="manifest_sha256 mismatch"):
        publish_examples(src_man, tmp_path / "d_man")

    # 8) REJECT modified leak_report
    src_rep = _build_clean_publishable_dir(tmp_path / "src_rep")
    rep_path = src_rep / LEAK_REPORT_FILENAME
    rep_obj = json.loads(rep_path.read_text(encoding="utf-8"))
    rep_obj["schema_version"] = "9.9"
    rep_path.write_text(json.dumps(rep_obj), encoding="utf-8")
    with pytest.raises(SecurityBoundaryError, match="report_sha256 mismatch"):
        publish_examples(src_rep, tmp_path / "d_rep")

    # 9) REJECT extra untracked file on disk
    src_extra = _build_clean_publishable_dir(tmp_path / "src_extra")
    (src_extra / "sneaky.txt").write_text("extra", encoding="utf-8")
    with pytest.raises(SecurityBoundaryError, match="disk file set"):
        publish_examples(src_extra, tmp_path / "d_extra")

    # 10) Unsafe manifest key check + rejection in publish_examples
    assert _is_unsafe_manifest_key("../escape.csv")
    assert _is_unsafe_manifest_key("/abs/file.csv")
    assert _is_unsafe_manifest_key("C:/win/file.csv")
    assert _is_unsafe_manifest_key("a\\b.csv")
    assert not _is_unsafe_manifest_key("xml/inv_0001.xml")

    # 11) Malformed manifest JSON -> rejected
    src_badman = _build_clean_publishable_dir(tmp_path / "src_badman")
    (src_badman / MANIFEST_FILENAME).write_text("{bad-json", encoding="utf-8")
    with pytest.raises(SecurityBoundaryError, match=r"Malformed shadow\.manifest\.json"):
        publish_examples(src_badman, tmp_path / "d_badman")

    # 12) Unsafe manifest key inside manifest.files -> rejected
    src_unsafe = _build_clean_publishable_dir(tmp_path / "src_unsafe")
    man_obj = json.loads((src_unsafe / MANIFEST_FILENAME).read_text(encoding="utf-8"))
    man_obj["files"]["../escape.csv"] = "0" * 64
    (src_unsafe / MANIFEST_FILENAME).write_text(
        json.dumps(man_obj, sort_keys=True) + "\n", encoding="utf-8"
    )
    new_man_sha = sha256_file(src_unsafe / MANIFEST_FILENAME)
    rep_obj = json.loads((src_unsafe / LEAK_REPORT_FILENAME).read_text(encoding="utf-8"))
    rep_obj["manifest_sha256"] = new_man_sha
    rep_obj.pop("report_sha256", None)
    from vn_invoice_mcp.shadow.manifest import sha256_bytes

    canon = json.dumps(rep_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    rep_obj["report_sha256"] = sha256_bytes(canon.encode("utf-8"))
    (src_unsafe / LEAK_REPORT_FILENAME).write_text(
        json.dumps(rep_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    with pytest.raises(SecurityBoundaryError, match="unsafe manifest key"):
        publish_examples(src_unsafe, tmp_path / "d_unsafe")


@pytest.mark.security
def test_publish_examples_rejects_symlink_inside_shadow_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _build_clean_publishable_dir(tmp_path / "src_sym")
    target_csv = src / "data.csv"
    orig_is_symlink = Path.is_symlink

    def _fake_is_symlink(self: Path) -> bool:
        if self == target_csv:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _fake_is_symlink)
    with pytest.raises(SecurityBoundaryError, match="symlink detected"):
        publish_examples(src, tmp_path / "d_sym")


@pytest.mark.security
def test_large_negative_control_2000_rows_and_caplog_redaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Negative control >= 2,000 Vietnamese names (wider pool) passes verify_leak cleanly."""
    real_dir = tmp_path / "real_2000"
    real_dir.mkdir()
    real_rng = Rng(1001)
    canary_secret = "CANARYXYZ991122"
    must_include = ["Lê Hoàng Anh", "Bùi Thanh Tùng", "Đà Nẵng", "Hội An"]
    wider_surnames = (
        "Nguyễn",
        "Trần",
        "Lê",
        "Phạm",
        "Hoàng",
        "Vũ",
        "Đặng",
        "Bùi",
        "Đỗ",
        "Hồ",
        "Ngô",
        "Dương",
        "Lý",
        "Đinh",
        "Đoàn",
        "Trịnh",
        "Mai",
        "Đào",
        "Cao",
        "Hà",
    )
    wider_middles = ("Văn", "Thị", "Hoàng", "Thanh", "Minh", "Quốc", "Ngọc", "Hữu", "Đức", "Gia")
    wider_givens = (
        "An",
        "Anh",
        "Bình",
        "Chi",
        "Dũng",
        "Đạt",
        "Hà",
        "Hải",
        "Hiền",
        "Hoa",
        "Hùng",
        "Huy",
        "Khang",
        "Lan",
        "Linh",
        "Long",
        "Mai",
        "Nam",
        "Ngọc",
        "Phong",
        "Quân",
        "Sơn",
        "Tâm",
        "Thảo",
        "Trang",
        "Tùng",
        "Vân",
        "Vinh",
        "Yến",
        "Khôi",
    )
    real_rows: list[list[object]] = []
    for i in range(2000):
        if i < len(must_include):
            name = must_include[i]
        else:
            s = real_rng.choice(wider_surnames)
            m = real_rng.choice(wider_middles)
            g = real_rng.choice(wider_givens)
            name = f"{s} {m} {g}"
        real_rows.append([name, "PAID" if i % 2 == 0 else "OPEN", 100_000 + (i % 20) * 50_000])
    real_rows[0][0] = f"Công ty {canary_secret}"
    _write_csv(real_dir / "real.csv", ["name", "status", "amount"], real_rows)

    with caplog.at_level(logging.DEBUG):
        prof, real_ref = profile_sources([real_dir / "real.csv"], k=5, dp_seed=123)
        shadow_dir = tmp_path / "shadow_2000"
        shadow_dir.mkdir()
        generate_excel_from_profile(
            prof, shadow_dir, rows=2000, seed=2002, real=real_ref, alias_columns=False
        )
        write_profile_json(prof, shadow_dir / "profile.json", real=real_ref)
        p_sha = sha256_file(shadow_dir / "profile.json")

        def _regen_cb(_cands: object, _rng: Rng) -> None:
            generate_excel_from_profile(
                prof,
                shadow_dir,
                rows=2000,
                seed=_rng.next_u64(),
                real=real_ref,
                alias_columns=False,
            )

        report = run_regen_loop(
            shadow_dir,
            real=real_ref,
            seed=2002,
            profile_sha256=p_sha,
            row_counts={"table_01.xlsx": 2000},
            regen_callback=_regen_cb,
            k=5,
            max_rounds=20,
        )
        verify_fidelity(
            prof,
            shadow_dir,
            FidelityThresholds(ks_max=Decimal("0.30"), rate_diff_max=Decimal("0.20")),
        )

    assert report.passed is True
    assert canary_secret not in caplog.text
    assert canary_secret not in repr(real_ref)
