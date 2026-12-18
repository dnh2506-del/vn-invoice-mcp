# Project Progress (`PROGRESS.md`)

> Always read `AGENTS.md`, `docs/PROGRESS.md`, and `docs/DECISIONS.md` at the start of every session.

## Current Status
- **Active Milestone:** `M3` completed; ready for `M4` (Excel/CSV sources, YAML column profiles, header/merged-cell/uncalculated-formula handling) once confirmed to proceed.
- **Last Completed Milestone:** `M3` (`audit/`: pure rules `A001`–`A020`, batch/series & TT 91/2026 Art. 10 chain validation, order-invariant engine, 4-format reports `xlsx`/`json`/`md`/`csv` with formula-injection protection & live Excel formulas, mutation-injection tests covering 100% of `A001`–`A020`, and `syrupy` golden snapshots; 93.61% branch coverage).
- **Next Action:** Begin `M4`: implement `src/vn_invoice_mcp/recon/sources.py`, `profiles.py`, YAML profiles in `profiles/`, and synthetic Excel fixtures across all 4 roles (`monthly_sheet`, `standard_table`, `airline_statement`, `invoice_request`).

---

## Milestone Tracker

| # | Milestone | Status | Exit Criteria |
|---|-----------|--------|---------------|
| M0 | Repo scaffold, CI, lint/type, `AGENTS.md`/`PROGRESS.md`/`DECISIONS.md`; Section 15 decisions recorded | `DONE` | CI config ready; `ruff`, `mypy --strict`, `pytest` green; Section 15 decisions `D008`–`D013` logged |
| M1 | `core/`: money, text (incl. `đ`), numwords_vi, dates, ids; Pydantic v2 frozen models | `DONE` | 459 tests passed (unit + Hypothesis 500-example property + AST zero-float); 95.30% branch coverage |
| M2 | Safe XML loader + tolerant parser + fieldmap + vendor heuristics + structural signature checks + synthetic XML fixtures | `DONE` | 596 tests passed (15 valid/16 invoices parsed 100%, 16 attack + 13 defect fixtures + ZIP bomb/zip-slip blocked, 2-layer XMLDSig/XAdES verified, AST zero-float covers `einvoice/`); 97.05% branch coverage |
| M3 | Auditor A001–A020 + audit reports (`xlsx`/`json`/`md`/`csv`) | `DONE` | 632 tests passed (mutation-injection 100% `A001`–`A020`, 20-permutation order-invariance, 2 golden snapshots, `xlsx`/`csv` formula-injection & roundtrip); 93.61% branch coverage |
| M4 | Excel/CSV sources + YAML profiles + `profile inspect` + header/merged-cell/uncalculated-formula handling | `PENDING` | Reads all 4 Excel role fixtures; `S001` & `S004` warnings verified |
| M5 | 3-tier reconciliation engine: extractors, blocking, scoring, gates, global assignment, group & replacement/adjustment logic | `PENDING` | Permutation-invariant; never GREEN on money mismatch; perf target met |
| M6 | `explain_diff` + 3-color Excel report + `--review-sheet` / `apply-review` | `PENDING` | Live Excel formulas match Python totals; opens cleanly in Excel/LibreOffice |
| M7 | Privacy shadow: profiler, privacy guarantees, generators (`invoices`/`excel`/`sql`), `verify fidelity` & `verify leak` | `PENDING` | Canary leak caught; fidelity checks pass; seed-deterministic |
| M8 | Full `vninv` CLI + `doctor` + `init` + Windows UTF-8 & file-lock UX | `PENDING` | All commands documented with `--help` (`vi`/`en`); CLI E2E green |
| M9 | Local stdio MCP server + path sandbox + redaction + `--shadow-only` + prompt-injection defense | `PENDING` | Stdio MCP E2E green; security & redaction tests pass |
| M10 | Full docs (`README`, `FIELD_MAP`, `ERROR_CODES`, etc.), 500-row `examples/shadow_demo/`, demo script, packaging v1.0.0 | `PENDING` | Definition of Done (§14) 100% checked |

---

## Verification History

### M0 Verification (2026-12-18 — Scaffold & Tooling)
All M0 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `20 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 10 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe` -> `5 passed` in `0.80s` with `--disable-socket` (exit 0)
- `.\.venv\Scripts\vninv.exe --version` -> `vn-invoice-mcp 0.1.0` (exit 0)

### M3 Verification (2026-12-18 — Auditor A001–A020, Series/TT 91/2026 & 4-Format Reports)
All M3 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `60 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 30 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.audit --cov-report=term-missing --cov-fail-under=90` -> `632 passed` (`93.61%` branch coverage on `audit/`, `--disable-socket` active, 2 `syrupy` golden snapshots passed, AST zero-float check expanded to `core/` + `models/` + `einvoice/` + `audit/`)
- `.\.venv\Scripts\python.exe scripts\check_sensitive_data.py` -> clean on all staged M3 files (exit 0)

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
