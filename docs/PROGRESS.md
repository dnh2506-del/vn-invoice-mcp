# Project Progress (`PROGRESS.md`)

> Always read `AGENTS.md`, `docs/PROGRESS.md`, and `docs/DECISIONS.md` at the start of every session.

## Current Status
- **Active Milestone:** `M1` completed; ready for `M2` (Safe XML loader, parser, fieldmap, vendor detection, structural signature checks, and synthetic XML fixtures) once confirmed to proceed.
- **Last Completed Milestone:** `M1` (`core/` + `models/` frozen Pydantic v2 models, 95.30% branch coverage).
- **Next Action:** Begin `M2`: implement `src/vn_invoice_mcp/einvoice/` (`loader.py`, `xml_safe.py`, `fieldmap.py`, `parser.py`, `signature.py`, `vendors.py`) and generate the synthetic multi-vendor XML fixtures (`Viettel SInvoice`, `VNPT`, `MISA meInvoice`, `PBan 2.1.0 + XMLDSig`, `PBan 2.1.1 + XAdES`, `KTPVDC`, 10/13-digit `99...` MST & 12-digit CCCD, original/adjustment/replacement) plus XML attack fixtures.

---

## Milestone Tracker

| # | Milestone | Status | Exit Criteria |
|---|-----------|--------|---------------|
| M0 | Repo scaffold, CI, lint/type, `AGENTS.md`/`PROGRESS.md`/`DECISIONS.md`; Section 15 decisions recorded | `DONE` | CI config ready; `ruff`, `mypy --strict`, `pytest` green; Section 15 decisions `D008`–`D013` logged |
| M1 | `core/`: money, text (incl. `đ`), numwords_vi, dates, ids; Pydantic v2 frozen models | `DONE` | 459 tests passed (unit + Hypothesis 500-example property + AST zero-float); 95.30% branch coverage |
| M2 | Safe XML loader + tolerant parser + fieldmap + vendor heuristics + structural signature checks + synthetic XML fixtures | `PENDING` | 100% fixture parse; attack fixtures blocked; unknown tags handled safely |
| M3 | Auditor A001–A020 + audit reports (`xlsx`/`json`/`md`/`csv`) | `PENDING` | Mutation-injection 100% rule coverage; golden snapshots green |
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

### M1 Verification (2026-12-18 — Core Primitives & Frozen Models)
All M1 checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `38 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 20 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe --cov=vn_invoice_mcp.core --cov=vn_invoice_mcp.models --cov-report=term-missing --cov-fail-under=90` -> `459 passed` in `3.57s` (`95.30%` branch coverage, `--disable-socket` active, zero `float` in `core/` and `models/` verified by AST test)
