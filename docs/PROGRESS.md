# Project Progress (`PROGRESS.md`)

> Always read `AGENTS.md`, `docs/PROGRESS.md`, and `docs/DECISIONS.md` at the start of every session.

## Current Status
- **Active Milestone:** `v0.3.1` UX & Excel Polish completed (`DONE`) on top of `M12B` (`v0.3.0`); zero changes to core `einvoice`, `recon`, `bank`, `cnb/engine.py`, or `mcp_server/field_policy.py`.
- **Last Completed Milestone:** `v0.3.1` UX & Excel Polish (following `6deaa16`, commit này; `1071 passed, 3 skipped, 3 warnings`, `95.66%` total branch coverage, `fail_under = 94`, 100% checked `src/vn_invoice_mcp` files PASS `>= 90%`).
- **Next Action:** Review `PENDING_REAL_SAMPLE` profiles/templates against real sanitized enterprise samples; optional future roadmap (`sql-shadow-mcp`, `ZeroQuota-Judge`).

---

## Milestone Tracker

| # | Milestone | Status | Exit Criteria |
|---|-----------|--------|---------------|
| M0 | Repo scaffold, CI, lint/type, `AGENTS.md`/`PROGRESS.md`/`DECISIONS.md`; Section 15 decisions recorded | `DONE` | CI config ready; `ruff`, `mypy --strict`, `pytest` green; Section 15 decisions `D008`–`D013` logged |
| M1 | `core/`: money, text (incl. `đ`), numwords_vi, dates, ids; Pydantic v2 frozen models | `DONE` | 459 tests passed (unit + Hypothesis 500-example property + AST zero-float); 95.30% branch coverage |
| M2 | Safe XML loader + tolerant parser + fieldmap + vendor heuristics + structural signature checks + synthetic XML fixtures | `DONE` | 596 tests passed (15 valid/16 invoices parsed 100%, 16 attack + 13 defect fixtures + ZIP bomb/zip-slip blocked, 2-layer XMLDSig/XAdES verified, AST zero-float covers `einvoice/`); 97.05% branch coverage |
| M3 | Auditor A001–A020 + audit reports (`xlsx`/`json`/`md`/`csv`) | `DONE` | 632 tests passed (mutation-injection 100% `A001`–`A020`, 20-permutation order-invariance, 2 golden snapshots, `xlsx`/`csv` formula-injection & roundtrip); 93.61% branch coverage |
| M4 | Excel/CSV sources + YAML profiles + `profile inspect` + header/merged-cell/uncalculated-formula handling | `DONE` | 653 tests passed (reads all 4 Excel/CSV role fixtures, `S001`/`S004`/`S005`/`S006`/`S008`/`P010` verified, AST zero-float covers `recon/`); 92.83% branch coverage |
| M5 | 3-tier reconciliation engine: extractors, blocking, scoring, gates, global assignment, group & replacement/adjustment logic | `DONE` | 701 tests passed (unit + Hypothesis property + `5_000 x 5_000` perf + 20-seed 2-way permutation invariance incl. identical siblings + downward ADJUST +/- variants + AST zero-float); 92.10% branch coverage |
| M6 | `explain_diff` + 3-color Excel report + `--review-sheet` / `apply-review` | `DONE` | 719 tests passed (live `COUNTIFS`/`SUMIFS`/`IF` formula evaluator, XML `DataValidation` check, 4-format round-trip, fixed-point `apply_review` + Hypothesis conservation, AST zero-float); 94.45% total branch coverage (all 12 `recon/` files >= 91.93%) |
| M7 | Privacy shadow: profiler, privacy guarantees, generators (`invoices`/`excel`/`sql`), `verify fidelity` & `verify leak` | `DONE` | 773 passed, 2 skipped; 13/13 `shadow/` >= 92.14%, 12/12 `recon/` >= 91.93%; exact `A001`–`A020` & M4–M6 E2E parity; canary caught; 2,000-row negative control green |
| M8 | Full `vninv` CLI + `doctor` + `init` + Windows UTF-8 & file-lock UX | `DONE` | 798 passed, 2 skipped; 17/17 `cli/` >= 91.74%, 13/13 `shadow/` >= 92.36%, 12/12 `recon/` >= 91.93%; full closed-loop CLI E2E green |
| M9 | Local stdio MCP server + path sandbox + redaction + `--shadow-only` + prompt-injection defense | `DONE` | Commits `98a38f7`, `fa741b4`, `aa13cdf`; 896 passed, 3 skipped (incl. 3 subprocess `stdio` E2E under `PYTHONUTF8=0`/`cp1252`); `95.19%` total branch coverage; 16/16 `mcp_server/` >= `92.23%`, 18/18 `cli/` >= `91.74%` (`mcp_cmd.py` 100.00%, `app.py` 100.00%) |
| M10 | Hardening, packaging (`v0.1.0`), `scripts/verify_wheel.py`, CI verification, Python 3.11 AST & comment guards, cross-CWD E2E, release docs | `DONE` | Commit 1 `897dcc5` + Commit 2 `2b029ef` + CI fix `dc4836e`; `904 passed, 3 skipped, 3 warnings`, `95.10%` total branch coverage (`fail_under = 94`), 100% checked files >= `90%` (`__main__.py` `100.00%`); 0 debt comments, 0 personal paths |
| M11 | Offline Tkinter desktop GUI, JSON IPC `--job-file`, Win32 native DnD, Windows Desktop/SendTo `.lnk`, Excel Add-in VBA/Ribbon/installer, CI `xvfb`, `v0.2.0` | `DONE` | Commits `e9c58e5`, `1d54a7d`, `f3a0305`, commit này; `957 passed, 3 skipped, 3 warnings`, `95.20%` total branch coverage (`fail_under = 94`), 100% checked files >= `90%`; `0` `float` (incl. `ui/`), `0` debt comments, `0` personal paths |
| M12A | Bank Statement Engine & 3-Way Matching (`bank/`, 5 bank YAML profiles, STK PII guard parity, narration parser, `gen_bank.py`, `three_way.py`, `report_3way.py`, `vninv recon-3way`, MCP tool #9 `reconcile_three_way`, GUI `RECON_3WAY`, E2E; version kept at `0.2.0`) | `DONE` | Commits `4065f44`, `ab1aa42`, `5cd8c1b`, commit này; `1043 passed, 3 skipped, 3 warnings`, `95.21%` total branch coverage (`fail_under = 94`), 100% checked files >= `90%`; `0` `float` (incl. `bank/`), `0` circular imports (`IMPORT_OK`), `0` debt comments, `0` personal paths |
| M12B | C&B/BHXH 2-Tier Reconciliation, MISA/Fast/VAT Exporters, 11-tool MCP, 3-tab GUI, E2E & `v0.3.0` (`cnb/`, `exporters/`, 4 C&B YAML profiles, BHXH PII guard parity, `gen_cnb.py`, `vninv recon-cnb`, `vninv export-accounting`, MCP tools #10–#11, GUI `RECON_CNB`/`EXPORT_ACCOUNTING`, cross-CWD Vietnamese E2E) | `DONE` | Commits `679ab68`, `2394fbf`, `a03300a`, `2c2595c`, `6deaa16`; `1067 passed, 3 skipped, 3 warnings`, `95.67%` total branch coverage (`fail_under = 94`), 100% checked files >= `90%`; `0` `float`, `0` circular imports (`IMPORT_OK`), `0` debt comments, `vninv --version` == `0.3.0` |
| v0.3.1 | GUI UX & Excel Polish (tab-aware DnD across 3 tabs, Windows `normpath` & shared `_last_browse_dir`, `out_cnb`/`out_export` auto-suggest, `JobAction.SHADOW_CNB` + `Sinh mẫu C&B`/`Mở báo cáo`/`Xóa ô`, MISA/Fast integer qty & `int` guide counts, C&B comma caps, non-clipping titles & balanced auto-width, `freeze_panes = "A2"`) | `DONE` | Commit này (after `6deaa16`); `1071 passed, 3 skipped, 3 warnings`, `95.66%` total branch coverage (`fail_under = 94`), 100% checked files >= `90%` (`ui/controller.py` `99.12%`, `ui/tk_app.py` `95.13%`, `exporters/misa_fast.py` `100.00%`, `exporters/vat_schedule.py` `99.28%`, `cnb/report_cnb.py` `97.50%`); `0` `float`, `0` circular imports, `vninv --version` == `0.3.1` |

---

## Verification History

### M0 Verification (2026-12-18 — Scaffold & Tooling)
All M0 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `20 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 10 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe` -> `5 passed` in `0.80s` with `--disable-socket` (exit 0)
- `.\.venv\Scripts\vninv.exe --version` -> `vn-invoice-mcp 0.1.0` (exit 0)

### M1 Verification (2026-12-18 — Core Primitives & Frozen Models)
All M1 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `38 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 20 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.core --cov=vn_invoice_mcp.models --cov-report=term-missing --cov-fail-under=90` -> `459 passed` in `3.57s` (`95.30%` branch coverage, `--disable-socket` active, zero `float` in `core/` and `models/` verified by AST test)

### M2 Verification (2026-12-18 — Safe XML Loader, Parser, Fieldmap, Vendors & 2-Layer Signatures)
All M2 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `51 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 26 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.einvoice --cov-report=term-missing --cov-fail-under=90` -> `596 passed` in `6.28s` (`97.05%` branch coverage on `einvoice/`, `--disable-socket` active, AST zero-float check expanded to `core/` + `models/` + `einvoice/`)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> `60 files checked`, exit 0 (all 44 synthetic XML fixtures use `99...` MST / synthetic IDs)
- `.\.venv\Scripts\vninv.exe --version` -> `vn-invoice-mcp 0.1.0` (exit 0)

### M3 Verification (2026-12-18 — Auditor A001–A020, Series/TT 91/2026 & 4-Format Reports)
All M3 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `60 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 30 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.audit --cov-report=term-missing --cov-fail-under=90` -> `632 passed` (`93.61%` branch coverage on `audit/`, `--disable-socket` active, 2 `syrupy` golden snapshots passed, AST zero-float check expanded to `core/` + `models/` + `einvoice/` + `audit/`)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> clean on all staged M3 files (exit 0)

### M4 Verification (2026-12-18 — Excel/CSV Sources, YAML Profiles, `profile inspect` & Fixtures)
All M4 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `65 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 32 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.recon --cov-report=term-missing --cov-fail-under=90` -> `653 passed` in `8.70s` (`92.83%` branch coverage on `recon/`, `--disable-socket` active, AST zero-float check expanded to `core/` + `models/` + `einvoice/` + `audit/` + `recon/`)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> clean on all M4 new & modified files (exit 0)

### M5 Verification (2026-12-20 — 3-Tier Reconciliation Engine)
All M5 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `79 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 38 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.recon --cov-report=term-missing --cov-fail-under=90` -> `701 passed` in `13.20s` (`92.10%` branch coverage on `recon/`, `--disable-socket` active, `test_no_float_ast.py` green, Hypothesis property tests green, `5_000 x 5_000` perf test green, 2 `syrupy` snapshots passed)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> clean on all M5 new & modified files (exit 0)

### M4–M5 Per-File Branch Coverage Hardening (2026-12-20)
All checks executed in `.venv` (Python 3.15.2, Windows) passed after adding `scripts/check_per_file_coverage.py`, updating `.gitignore` (`.coverage*`, `coverage*.json`), fixing unreachable `fuzzy_key` ordering in `recon/scoring.py`, and adding targeted M4–M5 branch unit tests:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `80 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 38 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --disable-socket --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.recon.json --cov-fail-under=90` -> `705 passed` in `13.18s` (`94.92%` total branch coverage, 2 `syrupy` snapshots passed)
- `.\.venv\Scripts\python.exe scripts\check_per_file_coverage.py .coverage.recon.json` -> all 9 files in `src/vn_invoice_mcp/recon/` `PASS` (`__init__.py` 100.00%, `assign.py` 98.73%, `blocking.py` 95.79%, `engine.py` 92.78%, `extract.py` 97.98%, `normalize.py` 97.51%, `profiles.py` 96.08%, `scoring.py` 96.81%, `sources.py` 91.93%)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> clean on all staged files (exit 0)

### M6 Verification (2026-12-20 — `row_ids`, `explain_diff`, 4-Format Reports & Fixed-Point `apply_review`)
All checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `86 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 41 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --disable-socket --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.recon.json --cov-fail-under=90` -> `719 passed` in `22.58s` (`94.45%` total branch coverage, 2 `syrupy` snapshots passed, `test_no_float_ast.py` green, Hypothesis review conservation test green)
- `.\.venv\Scripts\python.exe scripts\check_per_file_coverage.py .coverage.recon.json` -> all 12 files in `src/vn_invoice_mcp/recon/` `PASS` (`__init__.py` 100.00%, `assign.py` 98.73%, `blocking.py` 96.32%, `engine.py` 93.30%, `explain_diff.py` 92.84%, `extract.py` 97.98%, `normalize.py` 97.51%, `profiles.py` 96.08%, `report_xlsx.py` 92.83%, `row_ids.py` 97.93%, `scoring.py` 96.81%, `sources.py` 91.93%)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> clean on all staged M6 files (exit 0)

### M7 Commit 1 Verification (2026-12-20 — RNG, Vocab, Privacy, Profiler, Manifest, `verify_leak`)
All Section 2 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check src tests scripts` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `102 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 49 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --disable-socket -q --cov=vn_invoice_mcp.shadow --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m7.json --cov-fail-under=90` -> `756 passed, 2 skipped` (`94.42%` total branch coverage, 2 `syrupy` snapshots passed, `test_no_float_ast.py` expanded to `shadow/` green)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m7.json --prefix src/vn_invoice_mcp/shadow/ --exclude backends_optional.py` -> 8/8 `PASS` (`__init__.py` 100.00%, `manifest.py` 97.32%, `models.py` 100.00%, `privacy.py` 94.55%, `profiler.py` 91.78%, `rng.py` 100.00%, `verify.py` 95.16%, `vocab.py` 97.87%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m7.json --prefix src/vn_invoice_mcp/recon/` -> 12/12 `PASS` (all >= 91.93%)
- `.\.venv\Scripts\python.exe scripts/check_sensitive_data.py` -> exit 0

### M7 Commit 2 Verification (2026-12-20 — Generators, `verify_fidelity`, `publish_examples`, `docs/PRIVACY_MODEL.md`)
All Section 2 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check src tests scripts` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `114 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 54 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --disable-socket -q --cov=vn_invoice_mcp.shadow --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m7.json --cov-fail-under=90` -> `773 passed, 2 skipped, 1 warning` (`94.48%` total branch coverage, 2 `syrupy` snapshots passed)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m7.json --prefix src/vn_invoice_mcp/shadow/ --exclude backends_optional.py` -> 13/13 `PASS` (`__init__.py` 100.00%, `gen_excel.py` 94.17%, `gen_invoice.py` 92.80%, `gen_numeric.py` 100.00%, `gen_sql.py` 96.98%, `gen_text.py` 97.46%, `manifest.py` 98.73%, `models.py` 100.00%, `privacy.py` 94.55%, `profiler.py` 92.14%, `rng.py` 100.00%, `verify.py` 93.52%, `vocab.py` 97.87%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m7.json --prefix src/vn_invoice_mcp/recon/` -> 12/12 `PASS` (all >= 91.93%)
- `.\.venv\Scripts\python.exe scripts/check_sensitive_data.py` -> exit 0

### M8 Commit 1 Verification (2026-12-21 — CLI Framework, Entry Point, `parse`, `audit`, `exporters`)
All Section 2 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check src tests scripts` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `126 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 64 source files` (exit 0, 0 new `# type: ignore`)
- `.\.venv\Scripts\pytest.exe --disable-socket -q --cov=vn_invoice_mcp.cli --cov=vn_invoice_mcp.shadow --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m8.json --cov-fail-under=90` -> `786 passed, 2 skipped, 1 warning` (`94.58%` total branch coverage, 2 `syrupy` snapshots passed, `test_no_float_ast.py` expanded to `cli/` green)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/cli/` -> 11/11 `PASS` (`__init__.py` 100.00%, `app.py` 100.00%, `audit_cmd.py` 95.86%, `exit_codes.py` 100.00%, `exporters.py` 94.47%, `guards.py` 100.00%, `main.py` 100.00%, `messages.py` 100.00%, `out_dir.py` 100.00%, `output.py` 100.00%, `parse_cmd.py` 91.74%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/shadow/ --exclude backends_optional.py` -> 13/13 `PASS` (all >= 92.14%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/recon/` -> 12/12 `PASS` (all >= 91.93%)
- `.\.venv\Scripts\python.exe scripts/check_sensitive_data.py` -> exit 0
- Smoke tests: `.\.venv\Scripts\vninv.exe --version`, `.\.venv\Scripts\vninv.exe --help`, `.\.venv\Scripts\python.exe -m vn_invoice_mcp --help`, `.\.venv\Scripts\python.exe -m vn_invoice_mcp --version` -> all exit 0 (Vietnamese UTF-8 clean; `hatchling` missing offline so `cli/main.py` re-exports `cli/app.py`)

### M8 Commit 2 Verification (2026-12-21 — M6-M7 Cleanup, `recon_state.py`, `recon`, `apply-review`, `profile inspect`)
All Section 2 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check src tests scripts` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `131 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 67 source files` (exit 0, 0 new `# type: ignore`)
- `.\.venv\Scripts\pytest.exe --disable-socket -q --cov=vn_invoice_mcp.cli --cov=vn_invoice_mcp.shadow --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m8.json --cov-fail-under=90` -> `792 passed, 2 skipped, 1 warning` (`94.62%` total branch coverage, 2 `syrupy` snapshots passed)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/cli/` -> 14/14 `PASS` (all >= 91.74%, 9 files at 100.00%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/shadow/ --exclude backends_optional.py` -> 13/13 `PASS` (`gen_excel.py` 94.61%, all >= 92.14%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/recon/` -> 12/12 `PASS` (`report_xlsx.py` 93.21%, all >= 91.93%)
- `.\.venv\Scripts\python.exe scripts/check_sensitive_data.py` -> `SENSITIVE_EXIT=0`
- Smoke tests: `vninv.exe --version`, `--help`, `recon --help`, `recon apply-review --help`, `profile inspect --help`, `python -m vn_invoice_mcp --help` -> all exit 0

### M8 Commit 3 Verification (2026-12-21 — `shadow`, `doctor`, `init`, hidden `_guard`, E2E & README)
All Section 2 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check src tests scripts` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `136 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 70 source files` (exit 0, 0 new `# type: ignore`)
- `.\.venv\Scripts\pytest.exe --disable-socket -q --cov=vn_invoice_mcp.cli --cov=vn_invoice_mcp.shadow --cov=vn_invoice_mcp.recon --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m8.json --cov-fail-under=90` -> `798 passed, 2 skipped, 1 warning` (`94.79%` total branch coverage, 2 `syrupy` snapshots passed; `1 warning` is the intentional `pytest_socket` UserWarning in `tests/unit/test_m0_scaffold.py::test_network_blocked_by_pytest_socket`)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/cli/` -> 17/17 `PASS` (10 files at 100.00%, lowest `parse_cmd.py` 91.74%, `recon_cmd.py` 91.79%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/shadow/ --exclude backends_optional.py` -> 13/13 `PASS` (all >= 92.36%)
- `.\.venv\Scripts\python.exe scripts/check_per_file_coverage.py .coverage.m8.json --prefix src/vn_invoice_mcp/recon/` -> 12/12 `PASS` (all >= 91.93%)
- `.\.venv\Scripts\python.exe scripts/check_sensitive_data.py ...` -> `SENSITIVE_EXIT=0`
- Smoke tests: `vninv.exe --version`, `vninv.exe --help`, `vninv.exe doctor`, `python -m vn_invoice_mcp --help` -> all exit 0 (`_guard` hidden, `mcp` not registered)

### M9 Commit 1 Verification (2026-12-21 — `98a38f7`, Security & Runtime Core)
All Turn 1 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `ruff check src tests scripts` -> `All checks passed!` (exit 0)
- `ruff format --check .` -> `151 files already formatted` (exit 0)
- `mypy --strict src` -> `Success: no issues found in 81 source files` (exit 0)
- `pytest --disable-socket --cov=vn_invoice_mcp --cov-branch --cov-report=term-missing -q` -> `872 passed, 3 skipped, 2 warnings` (`95.05%` total branch coverage, 12/12 `mcp_server/` >= `90.74%`, AST zero-float expanded to `mcp_server/` green)
- `check_sensitive_data.py` -> exit 0

### M9 Commit 2 Verification (2026-12-21 — `fa741b4`, `MCPServer` 8 Tools, 3 Resources, 2 Prompts)
All Turn 2 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `ruff check src tests scripts` -> `All checks passed!` (exit 0)
- `ruff format --check .` -> `156 files already formatted` (exit 0)
- `mypy --strict src` -> `Success: no issues found in 85 source files` (exit 0, 0 new `# type: ignore`)
- `pytest --disable-socket --cov=vn_invoice_mcp --cov-branch --cov-report=term-missing -q` -> `882 passed, 3 skipped, 2 warnings` (`95.18%` total branch coverage, 2 snapshots passed, 16/16 `mcp_server/` >= `92.23%`, `errors.py` `100.00%`)
- `check_sensitive_data.py` -> exit 0

### M9 Commit 3 Verification (2026-12-21 — `aa13cdf`, `vninv mcp` CLI, Subprocess `stdio` E2E, `MCP_SETUP.md` & `D026`)
All Turn 3 gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `ruff check src tests scripts` -> `All checks passed!` (exit 0)
- `ruff format --check .` -> `160 files already formatted` (exit 0)
- `mypy --strict src` -> `Success: no issues found in 86 source files` (exit 0, 0 new `# type: ignore`)
- `pytest --disable-socket --cov=vn_invoice_mcp --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m9.json -q` -> `896 passed, 3 skipped, 2 warnings` (`14026 stmts, 469 miss, 5306 branches, 460 brpart` -> `95.19%` total branch coverage, 2 snapshots passed; 3/3 subprocess `stdio` E2E tests passed including `PYTHONUTF8=0`/`cp1252` Vietnamese UTF-8, `--read-only`, and fail-closed `--roots C:\`)
- `scripts/check_per_file_coverage.py .coverage.m9.json --prefix src/vn_invoice_mcp/mcp_server --min-coverage 90` -> 16/16 `PASS` (all >= `92.23%`)
- `scripts/check_per_file_coverage.py .coverage.m9.json --prefix src/vn_invoice_mcp/cli --min-coverage 90` -> 18/18 `PASS` (`mcp_cmd.py` `100.00%`, `app.py` `100.00%`, all >= `91.74%`)
- `scripts/check_sensitive_data.py` -> exit 0
- Smoke tests: `vninv.exe --help`, `vninv.exe mcp --help` -> exit 0 (`mcp` visible, `_guard` hidden)

### M10 Commit 1 Verification (2026-12-21 — `897dcc5`, Hardening, Packaging, `verify_wheel.py`, Cross-CWD E2E & CI)
All mandatory gates executed in `.venv` (Python 3.15.2, Windows) passed:
- `ruff check src tests scripts` -> `All checks passed!` (exit 0)
- `ruff format --check .` -> `163 files already formatted` (exit 0)
- `mypy --strict src` -> `Success: no issues found in 86 source files` (exit 0)
- `pytest --disable-socket --cov=vn_invoice_mcp --cov-branch --cov-report=term-missing --cov-report=json:.coverage.m10.json -q` -> `904 passed, 3 skipped, 3 warnings` (`14046 stmts, 468 miss, 5320 branches, 461 brpart` -> `95.10%` total branch coverage, `fail_under = 94` passed, 2 snapshots passed)
- `scripts/check_per_file_coverage.py .coverage.m10.json --prefix src/vn_invoice_mcp --exclude backends_optional.py --min-coverage 90` -> 100% checked files `PASS` (`__main__.py` `100.00%`, `profiles.py` `95.77%`, `field_policy.py` `94.48%`)
- `scripts/check_sensitive_data.py` & `vninv.exe _guard` -> both exit 0
- Note: local offline sandbox blocked `pip install build hatchling` in an external temp venv (`NameResolutionError` resolving `pypi.org`); temp venv cleaned up with zero `dist/`/`build/` in repo. Full wheel build + `scripts/verify_wheel.py --dist-dir dist` is wired into GitHub Actions CI.

### M10 Commit 2 (`2b029ef` — Release Docs, `CHANGELOG.md`, `MCP_SETUP.md`, `PROGRESS.md`, `DECISIONS.md` `D027`)
- Finalized `README.md`, `CHANGELOG.md` (`v0.1.0`), `docs/MCP_SETUP.md` (personal paths replaced with placeholders), `docs/PROGRESS.md`, and `docs/DECISIONS.md` (`D027`).

### M11 Turn 1 & Turn 2 (`v0.2.0` — Offline Desktop UI, IPC, Shortcuts, Excel Add-in & E2E)
- Commit 1 `e9c58e5`: headless `UiController`, JSON IPC `job_protocol.py`, `cli/gui_cmd.py`, extended `test_no_float_ast.py` to `ui/`.
- Commit 2 `1d54a7d`: `ui/win32_dnd.py` (64/32-bit `ctypes` + GC pinning), `ui/tk_app.py` (stdlib `ttk`, injectable `DialogProvider`, `after_id` cancel + `detach()`), Ubuntu CI `xvfb`.
- Commit 3 `f3a0305`: `ui/desktop_shortcut.py` (`pythonw.exe` + `-EncodedCommand` Unicode env), `addin/VnInvRibbon.bas` (100% ASCII + CRLF via `.gitattributes` + `ChrW()` + JSON unescape), `addin/customUI14.xml`, `ui/excel_addin.py` (idempotent OOXML Ribbon injector preserving `xl/vbaProject.bin`, SHA-256, MotW removal), `cli/desktop_cmd.py`, `cli/excel_addin_cmd.py`, `pythonw.exe` `stdout/stderr=None` guard, wheel `force-include` + `verify_wheel.py` updates.
- Commit 4 (commit này): `tests/e2e/test_m11_gui_e2e.py`, version bump `0.2.0` (incl. golden snapshot `tool_version`), `docs/EXCEL_ADDIN.md`, `README.md`, `README.en.md`, `CHANGELOG.md`, `docs/PROGRESS.md`, and `docs/DECISIONS.md` (`D028`).
- Full test suite: `957 passed, 3 skipped, 3 warnings`, `95.20%` total branch coverage (`15343` stmts / `495` miss, `5666` branches / `494` brpart).
- Note: local offline sandbox has `build` installed but `hatchling` is absent offline; zero `dist/`/`build/` left in repo. Full wheel build + `scripts/verify_wheel.py --dist-dir dist` remains wired into GitHub Actions CI.

### M12A Verification (2026-12-22 — Bank Statement Engine & 3-Way Matching, version kept at `0.2.0`)
- Commit 1 `4065f44`: bank STK PII guard parity (`check_sensitive_data.py` <-> `vninv _guard`), `bank/{models,profiles,loader}.py`, 5 `profiles/bank/{vcb,tcb,mb,acb,bidv}.yaml` (`PENDING_REAL_SAMPLE`), wheel `force-include` + `verify_wheel.py` bank profile checks, `test_no_float_ast.py` expanded to `bank/`.
- Commit 2 `ab1aa42`: `bank/memo_parser.py` & `shadow/gen_bank.py` (`xlsx`/`csv`/`html_xls`, `shadow.manifest.json`, unit tests).
- Commit 3 `5cd8c1b`: Turn-1 patches (`shadow/verify.py` bank canary leak scan, `bank/loader.py` HTML bomb DoS caps + tag stripping + content-derived `tx_id`, `generate_three_way_shadow_bundle`), `bank/three_way.py`, `bank/report_3way.py`, unit tests.
- Commit 4 (commit này): `cli/recon_3way_cmd.py`, `cli/shadow_cmd.py` (`bank`/`three-way`), MCP tool #9 `reconcile_three_way` (`tools.py`, `field_policy.py`, `redactor.py`), GUI `JobAction.RECON_3WAY` (`job_protocol.py`, `controller.py`, `tk_app.py`), `scripts/verify_wheel.py` (`vninv recon-3way --help`), `tests/e2e/test_m12a_three_way_e2e.py`, `tests/unit/test_m12a_wiring_unit.py`, leaf-normalized `_canonical_ob_id` + business-key obligation sorting in `three_way.py`, and docs (`D029`, `PROGRESS.md`, `CHANGELOG.md`, `README.md`, `README.en.md`).
- Full verification gate (`.venv`, Python 3.15.2, Windows):
  - `ruff check src tests scripts addin` -> `All checks passed!` (exit 0)
  - `ruff format --check .` -> `199 files already formatted` (exit 0)
  - `mypy --strict src` -> `Success: no issues found in 105 source files` (exit 0)
  - Circular import check -> `IMPORT_OK`
  - `pytest --disable-socket --cov=vn_invoice_mcp --cov-branch` -> `1043 passed, 3 skipped, 3 warnings`, `2 snapshots passed` (`17546` stmts / `568` miss, `6438` branches / `556` brpart -> **`95.21%`** total branch coverage)
  - `scripts/check_per_file_coverage.py --prefix src/vn_invoice_mcp --exclude backends_optional.py --min-coverage 90` -> 100% files `PASS` (`bank/models.py` `100.00%`, `bank/profiles.py` `95.77%`, `bank/loader.py` `94.35%`, `bank/memo_parser.py` `95.86%`, `bank/three_way.py` `92.92%`, `bank/report_3way.py` `96.63%`, `shadow/gen_bank.py` `99.38%`, `shadow/verify.py` `94.04%`, `cli/recon_3way_cmd.py` `98.44%`, `cli/shadow_cmd.py` `91.48%`, `mcp_server/tools.py` `95.02%`, `mcp_server/field_policy.py` `94.48%`, `mcp_server/redactor.py` `96.58%`, `ui/job_protocol.py` `100.00%`, `ui/controller.py` `90.58%`, `ui/tk_app.py` `96.23%`)
  - `scripts/check_sensitive_data.py` & `vninv _guard` -> exit 0; `vninv --version` -> `vn-invoice-mcp 0.2.0`.
  - Note: `hatchling` is absent offline (`build: True`, `hatchling: False`); zero `dist/`/`build/` left in repo. Offline archive checks in `tests/unit/test_m10_hardening.py` (verifying `profiles/bank/*.yaml` in `inspect_wheel`/`inspect_sdist`) passed; full wheel build + `scripts/verify_wheel.py --dist-dir dist` stays wired in GitHub Actions CI.

### M12B Verification (2026-12-23 — C&B/BHXH 2-Tier Recon, Accounting Exporters & `v0.3.0`)
- Commit 1 `679ab68`: BHXH 10-digit PII guard parity (`check_sensitive_data.py`, `cli/guards.py`, `cli/init_cmd.py`), `cnb/{models,profiles,loader}.py`, 4 `profiles/cnb/*.yaml` (`PENDING_REAL_SAMPLE`), `shadow/{privacy,verify,gen_cnb}.py`, `test_no_float_ast.py` expanded to `cnb/` & `exporters/`.
- Commit 2 `2394fbf`: `cnb/engine.py` (permutation-invariant 2-tier engine), `cnb/report_cnb.py` (4 formats, 5-sheet `xlsx`), `exporters/{models,misa_fast,vat_schedule}.py` (MISA/Fast & NĐ 181/2025 5M VND advisory `vat-schedule`).
- Commit 3 `a03300a`: `EXP007_INVALID_BANK_RECON_JSON` + `load_three_way_result_json`, CLI `recon-cnb`, `export-accounting`, `shadow generate cnb`, MCP tools #10 `reconcile_cnb_payroll` & #11 `export_accounting_sheet` (11 tools: 6 RO + 5 RW, `--read-only`, all-input `--shadow-only` incl. fail-closed `bank_recon_json`, full PII/free-text DROP in `strict`/`partial`), GUI `RECON_CNB`/`EXPORT_ACCOUNTING` (3-tab `ttk.Notebook`), `scripts/verify_wheel.py` CLI help checks (`1062 passed, 3 skipped`, `95.66%` branch cov).
- Commit 4 `2c2595c`: bumped `0.2.0` -> `0.3.0` (incl. golden snapshot `tool_version` only), added `tests/e2e/test_m12b_cnb_and_export_e2e.py` (Vietnamese CWD outside repo, boundary XML test, GUI IPC, real MCP stdio 11-tool `--shadow-only --redact strict`), updated `CHANGELOG.md`, `docs/DECISIONS.md` (`D030`), `docs/PROGRESS.md`, `docs/MCP_SETUP.md`, `README.md`, `README.en.md`.
- Commit 5 `6deaa16`: pre-public security hardening — formula-injection sanitization in `exporters/misa_fast.py` & `exporters/vat_schedule.py` (with `A{row}` cell-reference `COUNTIF`/`SUMIF` formulas), atomic no-overwrite `commit_staging_file` in `mcp_server/sandbox.py`, TOCTOU `run_with_two_pass_hash` wrapping for `reconcile_cnb_payroll` & `bank_recon_json` in `mcp_server/tools.py`, M12B `[VERIFY]` table entry in `docs/DECISIONS.md`, and synced release metrics (`1067 passed, 3 skipped, 3 warnings`, `95.67%` total branch coverage, `20278` stmts / `582` miss, `7292` branches / `584` brpart).
- Note: smoke-test wheel CHƯA chạy local (`hatchling` absent offline); full wheel build + `scripts/verify_wheel.py --dist-dir dist` remains wired in GitHub Actions CI.

### v0.3.1 UX & Excel Polish Verification (2026-12-23 — commit này, after `6deaa16`)
All mandatory gates executed in `.venv` (Python 3.15.2, Windows) passed with zero core-logic changes:
- `ruff check src tests scripts addin` & `ruff format --check .` -> exit 0
- `mypy --strict src` -> `Success: no issues found in 118 source files` (exit 0)
- Circular import check -> `IMPORT_OK`
- `pytest --disable-socket --cov=vn_invoice_mcp --cov-branch` -> `1071 passed, 3 skipped, 3 warnings`, `2 snapshots passed` (`20681` stmts / `587` miss, `7454` branches / `605` brpart -> **`95.66%`** total branch coverage)
- `scripts/check_per_file_coverage.py --prefix src/vn_invoice_mcp --exclude backends_optional.py --min-coverage 90` -> 100% files `PASS` (`ui/controller.py` `99.12%`, `ui/tk_app.py` `95.13%`, `ui/job_protocol.py` `98.98%`, `exporters/misa_fast.py` `100.00%`, `exporters/vat_schedule.py` `99.28%`, `cnb/report_cnb.py` `97.50%`)
- `scripts/check_sensitive_data.py` & `vninv _guard` -> exit 0; `vninv --version` -> `vn-invoice-mcp 0.3.1`; `git diff tests/golden/` changes only the 2 `0.3.0` -> `0.3.1` version lines.
