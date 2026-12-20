"""Unit & security tests for `verify_leak` (Commit 1) with hand-built >=200-row fixtures."""

from __future__ import annotations

import contextlib
import csv
import importlib.util
import json
import sqlite3
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from vn_invoice_mcp.core.ids import make_synthetic_mst
from vn_invoice_mcp.shadow.manifest import (
    LEAK_REPORT_FILENAME,
    save_workbook_deterministic,
    sha256_bytes,
    sha256_file,
    write_shadow_manifest,
)
from vn_invoice_mcp.shadow.privacy import (
    SHADOW_MST_WEIGHTS,
    SYNTHETIC_MST_PREFIX,
    RealReference,
    amount_bucket_label,
    is_real_mst,
)
from vn_invoice_mcp.shadow.verify import verify_leak
from vn_invoice_mcp.shadow.vocab import (
    LEGAL_AND_COMMON_WORDS,
    PLACE_NAMES,
    VIETNAMESE_GIVEN_NAMES,
    VIETNAMESE_MIDDLE_NAMES,
    VIETNAMESE_SURNAMES,
)

_SENSITIVE_GUARD_SCRIPT = (
    Path(__file__).resolve().parents[2] / "scripts" / "check_sensitive_data.py"
)


def _write_csv(path: Path, header: list[str], rows: list[list[object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _build_base_shadow_dir(shadow_dir: Path, rows: list[list[object]]) -> None:
    shadow_dir.mkdir(parents=True, exist_ok=True)
    header = ["name", "status", "issue_date", "amount", "code", "mst"]
    _write_csv(shadow_dir / "invoices.csv", header, rows)
    (shadow_dir / "profile.json").write_text(
        json.dumps({"schema_version": "1.0", "tables": []}, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    (shadow_dir / "ground_truth.json").write_text(
        json.dumps({"note": "VINHOMES_IGNORED_IN_GROUND_TRUTH"}, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    write_shadow_manifest(
        shadow_dir,
        seed=1,
        profile_sha256=sha256_file(shadow_dir / "profile.json"),
        row_counts={"invoices.csv": len(rows)},
    )


def _build_clean_rows(count: int = 210) -> list[list[object]]:
    rows: list[list[object]] = []
    common_names = [
        "Công ty TNHH Đà Nẵng",
        "Nguyễn Thị Lan",
        "Công ty Cổ phần Hội An",
        "Lê Hoàng Anh",
        "Bùi Thanh Tùng",
    ]
    for i in range(count):
        if i < len(common_names):
            name = common_names[i]
        else:
            s = VIETNAMESE_SURNAMES[i % len(VIETNAMESE_SURNAMES)]
            m = VIETNAMESE_MIDDLE_NAMES[i % len(VIETNAMESE_MIDDLE_NAMES)]
            g = VIETNAMESE_GIVEN_NAMES[i % len(VIETNAMESE_GIVEN_NAMES)]
            p = PLACE_NAMES[i % len(PLACE_NAMES)]
            w = LEGAL_AND_COMMON_WORDS[i % len(LEGAL_AND_COMMON_WORDS)]
            name = f"{s} {m} {g} {w} {p}" if i % 2 == 0 else f"Công ty TNHH {s} {g}"
        rows.append(
            [
                name,
                "PAID" if i % 2 == 0 else "OPEN",
                f"2026-0{(i % 6) + 1}-15",
                100_000 + (i % 5) * 50_000,
                f"AB-{10000 + i}",
                "9910010006",
            ]
        )
    return rows


@pytest.mark.security
def test_verify_leak_negative_control_vocab_passes(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "clean_shadow"
    rows = _build_clean_rows(210)
    _build_base_shadow_dir(shadow_dir, rows)

    # Real data shares common Vietnamese VOCAB names (must NOT fail!)
    real = RealReference(
        sensitive_values=frozenset(),
        sensitive_tokens=frozenset(
            {"nguyễn", "thị", "công", "ty", "tnhh", "đà", "nẵng", "hội", "an"}
        ),
        rare_phrases=frozenset({"công ty tnhh hội an hiếm"}),
        real_high_entropy_ids=frozenset({"9900000001"}),
        real_code_values=frozenset({"zz-99999"}),
        rare_triples=frozenset({("closed", "2025-01", "bin_15")}),
        k=5,
    )

    report = verify_leak(shadow_dir, real, k=5)
    assert report.passed is True
    assert report.failures == ()

    # Verify canonical report_sha256 and manifest_sha256
    raw_report = json.loads((shadow_dir / LEAK_REPORT_FILENAME).read_text(encoding="utf-8"))
    saved_sha = raw_report.pop("report_sha256")
    canonical = json.dumps(raw_report, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert saved_sha == sha256_bytes(canonical.encode("utf-8"))
    assert report.manifest_sha256 == sha256_file(shadow_dir / "shadow.manifest.json")


@pytest.mark.security
def test_verify_leak_catches_all_canaries_and_never_leaks_them_to_report(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "leaky_shadow"
    rows = _build_clean_rows(205)

    real_mst_canary = make_synthetic_mst("1234567", prefix="01")
    real_cccd_canary = "001099012345"
    secret_token_canary = "SECRETCODE99887"
    brand_canary = "VINHOMES"
    rare_vocab_phrase = "công ty cổ phần hội an"
    code_collision = "AB-10000"

    # Inject canaries across CSV, XLSX, XML, SQLite, SQL, and profile.json
    rows[0][0] = f"Công ty {brand_canary}"  # OOV brand >= k times in real data
    rows[1][0] = secret_token_canary  # Single-token secret
    rows[2][0] = "Công ty Cổ phần Hội An"  # Rare in-vocab phrase -> WARN + regen
    rows[3][5] = real_mst_canary  # Real MST -> FAIL
    rows[4][5] = real_cccd_canary  # Real CCCD -> FAIL
    _build_base_shadow_dir(shadow_dir, rows)

    # Also corrupt profile.json with a sensitive value -> LK007
    (shadow_dir / "profile.json").write_text(
        json.dumps({"note": secret_token_canary}) + "\n", encoding="utf-8", newline="\n"
    )

    # XLSX containing a rare triple
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["status", "issue_date", "amount", "name"])
    ws.append(["RARE_CAT", "2026-07-10", 5_500_000, "Nguyễn Thị Lan"])
    save_workbook_deterministic(wb, shadow_dir / "extra.xlsx")

    # SQLite DB containing a clean table + __shadow_manifest__
    with contextlib.closing(sqlite3.connect(str(shadow_dir / "shadow.db"))) as conn:
        conn.execute("CREATE TABLE __shadow_manifest__ (is_synthetic INT)")
        conn.execute("CREATE TABLE items (id INT, note TEXT)")
        conn.execute("INSERT INTO items VALUES (1, ?)", (f"Note {brand_canary}",))
        conn.commit()

    # XML containing canary
    (shadow_dir / "inv.xml").write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f"<HDon><DLHDon><NDHDon><NBan><Ten>{brand_canary}</Ten><MST>{real_mst_canary}</MST>"
        f"</NBan></NDHDon></DLHDon></HDon>",
        encoding="utf-8",
        newline="\n",
    )

    # SQL dump containing canary + real MST
    (shadow_dir / "dump.sql").write_text(
        f"INSERT INTO t VALUES ('{brand_canary}', '{real_mst_canary}');\n",
        encoding="utf-8",
        newline="\n",
    )

    real = RealReference(
        sensitive_values=frozenset({secret_token_canary, "vinhomes corp"}),
        sensitive_tokens=frozenset({brand_canary.casefold(), secret_token_canary.casefold()}),
        rare_phrases=frozenset({rare_vocab_phrase}),
        real_high_entropy_ids=frozenset({real_mst_canary}),
        real_code_values=frozenset({code_collision.casefold()}),
        rare_triples=frozenset({("rare_cat", "2026-07", amount_bucket_label(Decimal("5500000")))}),
        k=5,
    )

    report = verify_leak(shadow_dir, real, k=5)
    assert report.passed is False

    fail_codes = {f.code for f in report.failures}
    warn_codes = {w.code for w in report.warnings}
    assert "LK001_RAW_SENSITIVE_VALUE" in fail_codes
    assert "LK002_HIGH_ENTROPY_ID_MATCH" in fail_codes
    assert "LK003_OOV_TOKEN_LEAK" in fail_codes
    assert "LK006_REAL_TAX_OR_CCCD_ID" in fail_codes
    assert "LK007_PROFILE_LEAK" in fail_codes

    assert "LK004_RARE_VOCAB_PHRASE" in warn_codes
    assert "LK005_CODE_PATTERN_COLLISION" in warn_codes
    assert "LK008_RARE_TRIPLE_MATCH" in warn_codes
    assert report.regen_candidates

    # MANDATORY: leak_report.json must NEVER contain any canary raw value!
    report_raw_text = (shadow_dir / LEAK_REPORT_FILENAME).read_text(encoding="utf-8")
    for canary in (brand_canary, secret_token_canary, real_mst_canary, real_cccd_canary):
        assert canary.casefold() not in report_raw_text.casefold()


@pytest.mark.security
def test_shadow_mst_constants_match_check_sensitive_data_script() -> None:
    spec = importlib.util.spec_from_file_location("check_sensitive_data", _SENSITIVE_GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert tuple(mod.MST_WEIGHTS) == SHADOW_MST_WEIGHTS
    real_mst = make_synthetic_mst("2345678", prefix="03")
    synth_mst = make_synthetic_mst("2345678", prefix=SYNTHETIC_MST_PREFIX)
    assert mod.is_valid_real_enterprise_mst(real_mst) == is_real_mst(real_mst) is True
    assert mod.is_valid_real_enterprise_mst(synth_mst) == is_real_mst(synth_mst) is False


@pytest.mark.unit
def test_verify_leak_edge_cases_empty_and_corrupt_files(tmp_path: Path) -> None:
    shadow_dir = tmp_path / "edge_shadow"
    shadow_dir.mkdir()
    # Empty CSV, empty XLSX, bad XML, non-data file, malformed profile.json
    (shadow_dir / "empty.csv").write_text("", encoding="utf-8", newline="\n")
    (shadow_dir / "readme.txt").write_text("ignored", encoding="utf-8", newline="\n")
    (shadow_dir / "corrupt.xml").write_text("<unclosed", encoding="utf-8", newline="\n")
    (shadow_dir / "short.csv").write_text(
        "name,status,amount\nAn\n", encoding="utf-8", newline="\n"
    )

    # XML with rare in-vocab phrase -> LK004 warning on XML
    (shadow_dir / "rare.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<HDon><DLHDon><NDHDon><NBan><Ten>Công ty TNHH Hội An</Ten></NBan>"
        "</NDHDon></DLHDon></HDon>",
        encoding="utf-8",
        newline="\n",
    )

    # SQL dump with short exact sensitive value + clean SQL dump + SQL dump with OOV token
    (shadow_dir / "short.sql").write_text("XYZ", encoding="utf-8", newline="\n")
    (shadow_dir / "clean.sql").write_text("SELECT 1;\n", encoding="utf-8", newline="\n")

    # XLSX with one empty sheet and one populated sheet (with None header)
    wb = openpyxl.Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Empty"
    ws2 = wb.create_sheet("Filled")
    ws2.append([None, "name", "status"])
    ws2.append(["x", "", "OPEN"])
    save_workbook_deterministic(wb, shadow_dir / "mixed.xlsx")

    # Corrupt profile.json -> LK007
    (shadow_dir / "profile.json").write_text("{bad-json", encoding="utf-8", newline="\n")

    real = RealReference(
        sensitive_values=frozenset({"xyz"}),
        sensitive_tokens=frozenset(),
        rare_phrases=frozenset({"công ty tnhh hội an"}),
        k=5,
    )
    report = verify_leak(shadow_dir, real, k=5)
    assert report.passed is False
    fail_codes = {f.code for f in report.failures}
    warn_codes = {w.code for w in report.warnings}
    assert "LK001_RAW_SENSITIVE_VALUE" in fail_codes
    assert "LK007_PROFILE_LEAK" in fail_codes
    assert "LK004_RARE_VOCAB_PHRASE" in warn_codes
