"""Unit tests for `vninv shadow`, `vninv doctor`, `vninv init`, and hidden `vninv _guard`."""

from __future__ import annotations

import importlib.metadata
import json
import shutil
import sqlite3
import subprocess
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from typer.testing import CliRunner

from vn_invoice_mcp.cli.app import app
from vn_invoice_mcp.cli.doctor_cmd import collect_doctor_report
from vn_invoice_mcp.cli.exit_codes import (
    EXIT_FINDINGS,
    EXIT_INPUT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
)
from vn_invoice_mcp.cli.init_cmd import check_staged_paths, update_gitignore_idempotent
from vn_invoice_mcp.cli.shadow_cmd import run_shadow_generate
from vn_invoice_mcp.core.ids import compute_mst_check_digit, make_synthetic_mst
from vn_invoice_mcp.shadow.gen_numeric import DEFAULT_REFERENCE_DATE
from vn_invoice_mcp.shadow.models import ColumnProfile, ShadowProfile, TableProfile
from vn_invoice_mcp.shadow.privacy import ProfileLeakError, compute_amount_stats

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNTH_XML = (
    REPO_ROOT
    / "tests"
    / "fixtures"
    / "synthetic"
    / "xml"
    / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"
)
SYNTH_EXCEL = (
    REPO_ROOT / "tests" / "fixtures" / "synthetic" / "excel" / "02_standard_table_clean.xlsx"
)


def _make_runtime_real_mst(prefix9: str) -> str:
    """Build a valid non-`99` 10-digit MST dynamically at runtime (no literal real MST)."""
    assert len(prefix9) == 9 and not prefix9.startswith("99")
    check = compute_mst_check_digit(prefix9)
    assert check is not None
    return f"{prefix9}{check}"


def _make_runtime_canary() -> str:
    """Build a unique canary token dynamically at runtime."""
    return "_".join(("CANARY", "Z8Q5M2", "VX79K4"))


def _make_sqlite_source(db_path: Path) -> Path:
    """Create a tiny SQLite fixture table with synthetic data."""
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, amount INTEGER, status TEXT)")
        for i in range(1, 21):
            conn.execute(
                "INSERT INTO orders (id, amount, status) VALUES (?, ?, ?)",
                (i, i * 100_000, "PAID" if i % 2 == 0 else "OPEN"),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path


def _make_populated_profile(path: Path) -> Path:
    """Write a small synthetic `ShadowProfile` JSON suitable for all 4 generate kinds."""
    amt_stats = compute_amount_stats([Decimal("100000"), Decimal("200000"), Decimal("500000")])
    prof = ShadowProfile(
        k_anonymity=5,
        alias_columns=False,
        tables=(
            TableProfile(
                name="orders",
                source_kind="sqlite",
                row_count=20,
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
                        name="amount",
                        column_kind="amount",
                        is_sensitive=False,
                        null_rate=Decimal("0"),
                        duplicate_rate=Decimal("0"),
                        amount_stats=amt_stats,
                    ),
                ),
            ),
        ),
    )
    path.write_text(prof.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


@pytest.mark.unit
def test_shadow_help_and_profile_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test `shadow` help, `shadow profile` file-path semantics, DP/k validation, and leak abort."""
    runner = CliRunner()

    for h_args in (
        ["shadow"],
        ["shadow", "verify"],
        ["shadow", "--help"],
        ["shadow", "profile", "--help"],
        ["shadow", "generate", "--help"],
        ["shadow", "verify", "fidelity", "--help"],
        ["shadow", "verify", "leak", "--help"],
    ):
        r = runner.invoke(app, h_args)
        assert r.exit_code == EXIT_OK
        assert any(ch in r.stdout for ch in ("Đ", "đ", "ệ", "ă", "ơ", "ư"))

    prof_out = tmp_path / "prof.json"
    # Validation errors -> exit 2
    assert (
        runner.invoke(
            app, ["shadow", "profile", str(SYNTH_XML), "--out", str(prof_out), "--k", "1"]
        ).exit_code
        == EXIT_USAGE
    )
    for bad_eps in ("0", "-1", "abc", "NaN"):
        assert (
            runner.invoke(
                app,
                [
                    "shadow",
                    "profile",
                    str(SYNTH_XML),
                    "--out",
                    str(prof_out),
                    "--dp-epsilon",
                    bad_eps,
                ],
            ).exit_code
            == EXIT_USAGE
        )

    # --out pointing to directory -> exit 3
    assert (
        runner.invoke(app, ["shadow", "profile", str(SYNTH_XML), "--out", str(tmp_path)]).exit_code
        == EXIT_INPUT_ERROR
    )
    # Missing source -> exit 3
    assert (
        runner.invoke(
            app, ["shadow", "profile", str(tmp_path / "missing.xml"), "--out", str(prof_out)]
        ).exit_code
        == EXIT_INPUT_ERROR
    )

    # Profile generation success (both text & JSON + DP epsilon)
    r_ok = runner.invoke(
        app,
        [
            "shadow",
            "profile",
            str(SYNTH_XML),
            str(SYNTH_EXCEL),
            "--out",
            str(prof_out),
            "--dp-epsilon",
            "1.5",
            "--alias-columns",
            "--lang",
            "vi",
        ],
    )
    assert r_ok.exit_code == EXIT_OK
    assert prof_out.is_file()
    assert str(SYNTH_XML.parent) not in r_ok.stdout

    # Existing file without --overwrite -> exit 3 (NO timestamp subdir created!)
    r_exists = runner.invoke(
        app,
        ["shadow", "profile", str(SYNTH_XML), "--out", str(prof_out), "--lang", "en"],
    )
    assert r_exists.exit_code == EXIT_INPUT_ERROR
    assert [p for p in tmp_path.iterdir() if p.is_dir()] == []

    # With --overwrite + --json + --verbose-unsafe
    r_over = runner.invoke(
        app,
        [
            "shadow",
            "profile",
            str(SYNTH_XML),
            "--out",
            str(prof_out),
            "--overwrite",
            "--json",
            "--verbose-unsafe",
            "--lang",
            "en",
        ],
    )
    assert r_over.exit_code == EXIT_OK
    assert "WARNING: --verbose-unsafe" in r_over.stderr
    assert json.loads(r_over.stdout)["command"] == "shadow profile"

    # Real (ZERO-mock) ProfileLeakError test using real RealReference & scanner:
    # status column is non-sensitive categorical with count >= k containing the canary!
    canary = _make_runtime_canary()
    leak_src = tmp_path / "real_leak_src.xlsx"
    wb_leak = openpyxl.Workbook()
    try:
        ws_leak = wb_leak.active
        assert ws_leak is not None
        ws_leak.append(["status", "company", "amount"])
        for i in range(6):
            ws_leak.append([f"PAID_{canary}", canary, 100_000 * (i + 1)])
        wb_leak.save(leak_src)
    finally:
        wb_leak.close()

    # 1) Fresh file path: exit 1, zero file or temp file left behind
    fresh_dir = tmp_path / "fresh_leak_dir"
    fresh_dir.mkdir()
    fresh_out = fresh_dir / "profile.json"
    r_leak_fresh = runner.invoke(
        app,
        ["shadow", "profile", str(leak_src), "--out", str(fresh_out), "--lang", "en"],
    )
    assert r_leak_fresh.exit_code == EXIT_FINDINGS
    assert list(fresh_dir.iterdir()) == []
    assert canary not in r_leak_fresh.stdout
    assert canary not in r_leak_fresh.stderr

    # 2) Existing file with --overwrite: exit 1, old bytes preserved, zero temp files left!
    overwrite_dir = tmp_path / "overwrite_leak_dir"
    overwrite_dir.mkdir()
    existing_prof = overwrite_dir / "profile.json"
    prior_bytes = b'{"schema_version": "1.0", "preserved": true}\n'
    existing_prof.write_bytes(prior_bytes)
    r_leak_over = runner.invoke(
        app,
        [
            "shadow",
            "profile",
            str(leak_src),
            "--out",
            str(existing_prof),
            "--overwrite",
            "--lang",
            "en",
        ],
    )
    assert r_leak_over.exit_code == EXIT_FINDINGS
    assert existing_prof.is_file()
    assert existing_prof.read_bytes() == prior_bytes
    assert sorted(p.name for p in overwrite_dir.iterdir()) == ["profile.json"]
    assert canary not in r_leak_over.stdout
    assert canary not in r_leak_over.stderr


@pytest.mark.unit
def test_shadow_generate_all_kinds_and_leak_checked_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Test all 4 `shadow generate` kinds, required `--profile`, and `leak_checked: false`."""
    runner = CliRunner()
    prof_path = _make_populated_profile(tmp_path / "profile.json")

    # Missing --profile on invoices/excel/sql -> exit 2
    for kind in ("invoices", "excel", "sql"):
        r = runner.invoke(
            app,
            [
                "shadow",
                "generate",
                kind,
                "--rows",
                "5",
                "--seed",
                "1",
                "--out",
                str(tmp_path / f"no_{kind}"),
            ],
        )
        assert r.exit_code == EXIT_USAGE

    # Invalid kind / rows / reference-date -> exit 2
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "parquet",
                "--rows",
                "5",
                "--seed",
                "1",
                "--out",
                str(tmp_path / "b1"),
            ],
        ).exit_code
        == EXIT_USAGE
    )
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "recon-pair",
                "--rows",
                "3",
                "--seed",
                "1",
                "--out",
                str(tmp_path / "b2"),
            ],
        ).exit_code
        == EXIT_USAGE
    )
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "recon-pair",
                "--rows",
                "6",
                "--seed",
                "1",
                "--reference-date",
                "not-a-date",
                "--out",
                str(tmp_path / "b3"),
            ],
        ).exit_code
        == EXIT_USAGE
    )

    # Corrupt/missing profile JSON -> exit 3
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "excel",
                "--profile",
                str(tmp_path / "missing_prof.json"),
                "--rows",
                "5",
                "--seed",
                "1",
                "--out",
                str(tmp_path / "b4"),
            ],
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    bad_prof = tmp_path / "bad_prof.json"
    bad_prof.write_text("{not-json", encoding="utf-8")
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "excel",
                "--profile",
                str(bad_prof),
                "--rows",
                "5",
                "--seed",
                "1",
                "--out",
                str(tmp_path / "b5"),
            ],
        ).exit_code
        == EXIT_INPUT_ERROR
    )

    # invoices / excel / sql without --against-real -> leak_checked: false
    for kind in ("invoices", "excel", "sql"):
        r = runner.invoke(
            app,
            [
                "shadow",
                "generate",
                kind,
                "--profile",
                str(prof_path),
                "--rows",
                "4",
                "--seed",
                "11",
                "--out",
                str(tmp_path / f"gen_{kind}"),
                "--json",
                "--lang",
                "en",
            ],
        )
        assert r.exit_code == EXIT_OK
        data = json.loads(r.stdout)
        assert data["leak_checked"] is False
        assert data["leak_passed"] is None

    # recon-pair WITHOUT --profile -> exit 0, console explicitly states leak_checked=false
    r_rp = runner.invoke(
        app,
        [
            "shadow",
            "generate",
            "recon-pair",
            "--rows",
            "6",
            "--seed",
            "21",
            "--out",
            str(tmp_path / "gen_rp"),
            "--reference-date",
            "2026-12-31",
            "--verbose-unsafe",
        ],
    )
    assert r_rp.exit_code == EXIT_OK
    assert "false" in r_rp.stdout.lower()
    assert "CẢNH BÁO" in r_rp.stderr

    # With --against-real and injectable clock_fn
    fixed_dt = datetime(2026, 12, 21, 8, 15, 0)
    db_src = _make_sqlite_source(tmp_path / "real_orders.db")
    out_real = tmp_path / "gen_against"
    resolved, leak_checked, leak_passed, _ = run_shadow_generate(
        kind="recon-pair",
        profile_path=None,
        rows=6,
        seed=22,
        out=out_real,
        reference_date=DEFAULT_REFERENCE_DATE,
        against_real=[str(db_src)],
        overwrite=False,
        lang="vi",
        json_output=True,
        verbose_unsafe=False,
        clock_fn=lambda: fixed_dt,
    )
    assert resolved == out_real
    assert leak_checked is True
    assert leak_passed is True
    assert (resolved / "leak_report.json").is_file()

    # ProfileLeakError during generate scan -> exit 1
    def _boom_scan(profile: Any, real: Any = None) -> None:
        raise ProfileLeakError("blocked")

    monkeypatch.setattr("vn_invoice_mcp.cli.shadow_cmd.scan_profile_for_leaks", _boom_scan)
    r_pleak = runner.invoke(
        app,
        [
            "shadow",
            "generate",
            "excel",
            "--profile",
            str(prof_path),
            "--rows",
            "4",
            "--seed",
            "12",
            "--out",
            str(tmp_path / "gen_blocked"),
        ],
    )
    assert r_pleak.exit_code == EXIT_FINDINGS


@pytest.mark.unit
def test_shadow_verify_leak_and_fidelity_canary_safety(tmp_path: Path) -> None:
    """Test `verify leak` & `verify fidelity` PASS/FAIL and zero canary / path leakage."""
    runner = CliRunner()
    canary = _make_runtime_canary()
    real_dir = tmp_path / "SUPER_SECRET_REAL_DIR"
    real_dir.mkdir()
    real_xlsx = real_dir / "real_data.xlsx"
    wb_r = openpyxl.Workbook()
    try:
        ws_r = wb_r.active
        assert ws_r is not None
        ws_r.append(["Tên công ty", "Số tiền"])
        for i in range(6):
            ws_r.append([f"CÔNG TY {canary} {i}", 100_000 * (i + 1)])
        wb_r.save(real_xlsx)
    finally:
        wb_r.close()

    # Generate shadow recon-pair
    sh_dir = tmp_path / "shadow_rp"
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "recon-pair",
                "--rows",
                "6",
                "--seed",
                "33",
                "--out",
                str(sh_dir),
            ],
        ).exit_code
        == EXIT_OK
    )

    # Clean verify leak -> exit 0, no absolute path of --real in output
    r_clean = runner.invoke(
        app,
        [
            "shadow",
            "verify",
            "leak",
            str(sh_dir),
            "--real",
            str(real_xlsx),
            "--profile",
            str(sh_dir / "profile.json"),
            "--json",
            "--lang",
            "en",
        ],
    )
    assert r_clean.exit_code == EXIT_OK
    assert "SUPER_SECRET_REAL_DIR" not in r_clean.stdout
    assert "SUPER_SECRET_REAL_DIR" not in r_clean.stderr
    assert canary not in r_clean.stdout
    assert canary not in r_clean.stderr

    # Inject exact real canary value into shadow Excel AND profile.json -> exit 1, zero leak!
    full_canary_val = f"CÔNG TY {canary} 0"
    wb_s = openpyxl.load_workbook(sh_dir / "accounting.xlsx")
    try:
        wb_s.active.cell(row=2, column=4, value=full_canary_val)
        wb_s.save(sh_dir / "accounting.xlsx")
    finally:
        wb_s.close()

    bad_prof = tmp_path / "leaked_p.json"
    bad_prof.write_text(
        json.dumps({"schema_version": "1.0", "note": full_canary_val}), encoding="utf-8"
    )

    r_fail = runner.invoke(
        app,
        [
            "shadow",
            "verify",
            "leak",
            str(sh_dir),
            "--real",
            str(real_xlsx),
            "--profile",
            str(bad_prof),
            "--lang",
            "vi",
        ],
    )
    assert r_fail.exit_code == EXIT_FINDINGS
    assert canary not in r_fail.stdout
    assert canary not in r_fail.stderr
    assert "SUPER_SECRET_REAL_DIR" not in r_fail.stdout
    assert "SUPER_SECRET_REAL_DIR" not in r_fail.stderr

    # Error branches: k < 2, missing shadow_dir, missing profile
    assert (
        runner.invoke(
            app, ["shadow", "verify", "leak", str(sh_dir), "--real", str(real_xlsx), "--k", "1"]
        ).exit_code
        == EXIT_USAGE
    )
    assert (
        runner.invoke(
            app,
            ["shadow", "verify", "leak", str(tmp_path / "missing_sh"), "--real", str(real_xlsx)],
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "verify",
                "leak",
                str(sh_dir),
                "--real",
                str(real_xlsx),
                "--profile",
                str(tmp_path / "missing_p.json"),
            ],
        ).exit_code
        == EXIT_INPUT_ERROR
    )

    # verify fidelity on empty profile (no tables) against empty dir -> PASS or missing dir -> 3
    empty_dir = tmp_path / "empty_sh"
    empty_dir.mkdir()
    assert (
        runner.invoke(
            app,
            [
                "shadow",
                "verify",
                "fidelity",
                str(sh_dir / "profile.json"),
                str(tmp_path / "no_dir"),
            ],
        ).exit_code
        == EXIT_INPUT_ERROR
    )
    # Populated profile vs empty shadow dir -> SH011 FAIL exit 1
    pop_prof = _make_populated_profile(tmp_path / "pop.json")
    r_fid_fail = runner.invoke(
        app,
        ["shadow", "verify", "fidelity", str(pop_prof), str(empty_dir), "--json", "--lang", "en"],
    )
    assert r_fid_fail.exit_code == EXIT_FINDINGS
    assert json.loads(r_fid_fail.stdout)["passed"] is False

    # Human table output for verify fidelity (pass & fail) + verify leak without --profile
    r_fid_tbl = runner.invoke(
        app,
        ["shadow", "verify", "fidelity", str(pop_prof), str(empty_dir), "--lang", "vi"],
    )
    assert r_fid_tbl.exit_code == EXIT_FINDINGS
    assert "0" in r_fid_tbl.stdout

    r_leak_no_prof = runner.invoke(
        app,
        ["shadow", "verify", "leak", str(empty_dir), "--real", str(real_xlsx)],
    )
    assert r_leak_no_prof.exit_code == EXIT_OK

    # shadow generate bank & three-way across xlsx / csv / html_xls (in-process coverage)
    for bank_fmt, want_json in (("csv", False), ("xlsx", True), ("html_xls", False)):
        args_b = [
            "shadow",
            "generate",
            "bank",
            "--bank",
            "vcb",
            "--bank-format",
            bank_fmt,
            "--rows",
            "6",
            "--seed",
            "42",
            "--out",
            str(tmp_path / f"cli_bank_{bank_fmt}"),
        ]
        if want_json:
            args_b.append("--json")
        rb = runner.invoke(app, args_b)
        assert rb.exit_code == EXIT_OK

        args_tw = [
            "shadow",
            "generate",
            "three-way",
            "--bank",
            "vcb",
            "--bank-format",
            bank_fmt,
            "--rows",
            "6",
            "--seed",
            "42",
            "--out",
            str(tmp_path / f"cli_tw_{bank_fmt}"),
        ]
        if want_json:
            args_tw.append("--json")
        rtw = runner.invoke(app, args_tw)
        assert rtw.exit_code == EXIT_OK

    # ProfileLeakError during shadow generate (caught in inner try block) -> exit 1
    from unittest.mock import patch

    with patch(
        "vn_invoice_mcp.cli.shadow_cmd.generate_recon_pair",
        side_effect=ProfileLeakError("inner leak"),
    ):
        r_inner = runner.invoke(
            app,
            [
                "shadow",
                "generate",
                "recon-pair",
                "--rows",
                "6",
                "--seed",
                "1",
                "--out",
                str(tmp_path / "cli_inner_leak"),
            ],
        )
    assert r_inner.exit_code == EXIT_FINDINGS


@pytest.mark.unit
def test_doctor_init_and_hidden_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test `doctor`, `init` idempotence + `git check-ignore`, and hidden `_guard`."""
    runner = CliRunner()

    # _guard must NOT appear in `vninv --help`
    r_root_help = runner.invoke(app, ["--help"])
    assert r_root_help.exit_code == EXIT_OK
    assert "_guard" not in r_root_help.stdout

    # doctor normal run (table + JSON)
    r_doc = runner.invoke(app, ["doctor", "--lang", "vi"])
    assert r_doc.exit_code == EXIT_OK
    assert "duckdb" in r_doc.stdout
    assert "signxml" in r_doc.stdout
    r_doc_json = runner.invoke(app, ["doctor", "--json", "--lang", "en"])
    assert r_doc_json.exit_code == EXIT_OK
    doc_data = json.loads(r_doc_json.stdout)
    assert doc_data["ok"] is True
    opt_levels = {
        c["name"]: c["level"]
        for c in doc_data["checks"]
        if c["name"] in ("duckdb", "pyarrow", "signxml")
    }
    assert opt_levels == {"duckdb": "INFO", "pyarrow": "INFO", "signxml": "INFO"}

    # Simulated missing required package -> ok=False -> exit 1
    def _missing_pkg(name: str) -> str:
        if name == "lxml":
            raise importlib.metadata.PackageNotFoundError(name)
        return "1.0.0"

    bad_report = collect_doctor_report(version_lookup=_missing_pkg)
    assert bad_report["ok"] is False
    monkeypatch.setattr("vn_invoice_mcp.cli.doctor_cmd.collect_doctor_report", lambda: bad_report)
    assert runner.invoke(app, ["doctor"]).exit_code == EXIT_FINDINGS

    # Simulated unwritable temp dir -> ok=False
    @contextmanager
    def _bad_temp(prefix: str = "") -> Any:
        raise OSError("read-only temp")
        yield ""

    bad_tmp_report = collect_doctor_report(temp_dir_factory=_bad_temp)
    assert bad_tmp_report["ok"] is False

    # init idempotence + never writes .git/hooks
    proj = tmp_path / "proj"
    r_init1 = runner.invoke(app, ["init", str(proj), "--lang", "vi"])
    assert r_init1.exit_code == EXIT_OK
    assert (proj / "tolerance.yaml").is_file()
    assert (proj / "recon_config.yaml").is_file()
    assert (proj / "pre-commit.sample").is_file()
    assert not (proj / ".git" / "hooks" / "pre-commit").exists()
    gi_first = (proj / ".gitignore").read_text(encoding="utf-8")
    assert "recon_state.json" in gi_first
    assert gi_first.index("!examples/**") > gi_first.index("*.xlsx")
    assert gi_first.index("!tests/fixtures/synthetic/**") > gi_first.index("*.xml")

    # Second run skips existing configs & adds 0 duplicate lines to .gitignore
    r_init2 = runner.invoke(app, ["init", str(proj), "--json", "--lang", "en"])
    assert r_init2.exit_code == EXIT_OK
    init2_data = json.loads(r_init2.stdout)
    assert init2_data["gitignore_lines_added"] == 0
    assert init2_data["created_files"] == []
    assert len(init2_data["skipped_files"]) == 3
    assert (proj / ".gitignore").read_text(encoding="utf-8") == gi_first
    assert update_gitignore_idempotent(proj / ".gitignore") == 0

    # git check-ignore verification inside tmp_path (skip if git is unavailable)
    if shutil.which("git") is not None:
        subprocess.run(["git", "init", str(proj)], check=True, capture_output=True)
        assert (
            subprocess.run(
                ["git", "-C", str(proj), "check-ignore", "tmp.xlsx"], capture_output=True
            ).returncode
            == 0
        )
        assert (
            subprocess.run(
                ["git", "-C", str(proj), "check-ignore", "examples/a.xlsx"], capture_output=True
            ).returncode
            != 0
        )
        assert (
            subprocess.run(
                ["git", "-C", str(proj), "check-ignore", "tests/fixtures/synthetic/b.xml"],
                capture_output=True,
            ).returncode
            != 0
        )

    # Hidden _guard: blocks runtime real MST (no raw MST echoed), allows synthetic 99...
    real_mst = _make_runtime_real_mst("031234567")
    synth_mst = make_synthetic_mst("5555")
    bad_file = tmp_path / "bad_note.txt"
    bad_file.write_text(f"MST={real_mst}\n", encoding="utf-8")
    good_file = tmp_path / "good_note.txt"
    good_file.write_text(f"MST={synth_mst}\n", encoding="utf-8")

    r_guard_bad = runner.invoke(app, ["_guard", str(bad_file)])
    assert r_guard_bad.exit_code == EXIT_FINDINGS
    assert real_mst not in r_guard_bad.stderr
    assert r_guard_bad.exit_code == 1

    r_guard_good = runner.invoke(app, ["_guard", str(good_file)])
    assert r_guard_good.exit_code == EXIT_OK

    # Forbidden names, dirs, and raw extension outside allowlist
    viols = check_staged_paths([".env", "real_data/secret.csv", "out/raw.xlsx"])
    assert len(viols) == 3


@pytest.mark.unit
def test_guard_parity_with_check_sensitive_data_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`vninv _guard` matches `scripts/check_sensitive_data.py` across the same test corpus."""
    import importlib.util
    import sys

    hook_path = REPO_ROOT / "scripts" / "check_sensitive_data.py"
    spec = importlib.util.spec_from_file_location("check_sensitive_data_parity", hook_path)
    assert spec is not None and spec.loader is not None
    hook = importlib.util.module_from_spec(spec)
    sys.modules["check_sensitive_data_parity"] = hook
    spec.loader.exec_module(hook)

    monkeypatch.chdir(tmp_path)
    synth_dir = tmp_path / "tests" / "fixtures" / "synthetic"
    synth_dir.mkdir(parents=True)
    runner = CliRunner()

    real_mst = _make_runtime_real_mst("031234567")
    synth_mst = make_synthetic_mst("5555")
    corpus: list[tuple[str, str, int]] = [
        ("real_10.xml", f"<MST>{real_mst}</MST>", EXIT_FINDINGS),
        ("real_13_valid.xml", f"<MST>{real_mst}-001</MST>", EXIT_FINDINGS),
        ("real_13_zero.xml", f"<MST>{real_mst}-000</MST>", EXIT_FINDINGS),
        ("synth_99.xml", f"<MST>{synth_mst}</MST>", EXIT_OK),
        ("amt_10_a.xml", "<Total>1000000000</Total>", EXIT_OK),
        ("amt_10_b.xml", "<Total>2500000000</Total>", EXIT_OK),
        ("phone_a.xml", "<Tel>0912345678</Tel>", EXIT_OK),
        ("phone_b.xml", "<Tel>0987654321</Tel>", EXIT_OK),
        ("phone_c.xml", "<Tel>0990123456</Tel>", EXIT_OK),
    ]
    for fname, content, expected in corpus:
        rel = f"tests/fixtures/synthetic/{fname}"
        (tmp_path / rel).write_text(content, encoding="utf-8")
        guard_rc = runner.invoke(app, ["_guard", rel]).exit_code
        script_rc = hook.main([rel])
        assert guard_rc == script_rc == expected, (
            f"Parity mismatch for {fname}: guard={guard_rc}, script={script_rc}, exp={expected}"
        )

    for bad_path in (".env", "profile.json", "real_data/x.csv", "out/raw.xlsx"):
        guard_rc = runner.invoke(app, ["_guard", bad_path]).exit_code
        script_rc = hook.main([bad_path])
        assert guard_rc == script_rc == EXIT_FINDINGS, f"Mismatch for {bad_path}"
