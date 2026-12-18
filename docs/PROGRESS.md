# Project Progress (`PROGRESS.md`)

> Always read `AGENTS.md`, `docs/PROGRESS.md`, and `docs/DECISIONS.md` at the start of every session.

## Current Status
- **Active Milestone:** `M0` (Repo scaffold, CI, lint/type/test, governance docs complete; awaiting user's Section 15 answers & sanitized sample files for `tests/fixtures/real_sanitized/`).
- **Last Completed Milestone:** `M0` (Core scaffold & tooling verified; fixture collection pending user input).
- **Next Action:** Collect user's answers to Section 15 questions + sanitized real XML/Excel samples, log them in `docs/DECISIONS.md`, place sanitized fixtures in `tests/fixtures/real_sanitized/`, then proceed to `M1` (`core/` + `models/`).

---

## Milestone Tracker

| # | Milestone | Status | Exit Criteria |
|---|-----------|--------|---------------|
| M0 | Repo scaffold, CI, lint/type, `AGENTS.md`/`PROGRESS.md`/`DECISIONS.md`; request real XML & Excel samples | `IN_PROGRESS (Scaffold Done, Awaiting Samples)` | CI config ready; `ruff`, `mypy --strict`, `pytest` green; sanitized real fixtures & Section 15 answers collected |
| M1 | `core/`: money, text (incl. `đ`), numwords_vi, dates, ids; Pydantic v2 frozen models | `PENDING` | Unit + hypothesis property tests green; coverage >= 90% |
| M2 | Safe XML loader + tolerant parser + fieldmap + vendor heuristics + structural signature checks | `PENDING` | 100% fixture parse; attack fixtures blocked; unknown tags handled safely |
| M3 | Auditor A001–A020 + audit reports (`xlsx`/`json`/`md`) | `PENDING` | Mutation-injection 100% rule coverage; golden snapshots green |
| M4 | Excel/CSV sources + YAML profiles + `profile inspect` + header/merged-cell/uncalculated-formula handling | `PENDING` | Reads all real Excel fixtures; `S001` warning verified |
| M5 | 3-tier reconciliation engine: extractors, blocking, scoring, gates, global assignment, group & replacement/adjustment logic | `PENDING` | Permutation-invariant; never GREEN on money mismatch; perf target met |
| M6 | `explain_diff` + 3-color Excel report + `--review-sheet` / `apply-review` | `PENDING` | Live Excel formulas match Python totals; opens cleanly in Excel/LibreOffice |
| M7 | Privacy shadow: profiler, privacy guarantees, generators (`invoices`/`excel`/`sql`), `verify fidelity` & `verify leak` | `PENDING` | Canary leak caught; fidelity checks pass; seed-deterministic |
| M8 | Full `vninv` CLI + `doctor` + `init` + Windows UTF-8 & file-lock UX | `PENDING` | All commands documented with `--help` (`vi`/`en`); CLI E2E green |
| M9 | Local stdio MCP server + path sandbox + redaction + `--shadow-only` + prompt-injection defense | `PENDING` | Stdio MCP E2E green; security & redaction tests pass |
| M10 | Full docs (`README`, `FIELD_MAP`, `ERROR_CODES`, etc.), 500-row `examples/shadow_demo/`, demo script, packaging v1.0.0 | `PENDING` | Definition of Done (§14) 100% checked |

---

## Verification History

### M0 Verification (2026-12-18 — Scaffold & Tooling)
All M0 scaffold checks executed in `.venv` (Python 3.15.2, Windows) passed:
- `.\.venv\Scripts\ruff.exe check .` -> `All checks passed!` (exit 0)
- `.\.venv\Scripts\ruff.exe format --check .` -> `20 files already formatted` (exit 0)
- `.\.venv\Scripts\mypy.exe --strict src` -> `Success: no issues found in 10 source files` (exit 0)
- `.\.venv\Scripts\pytest.exe` -> `5 passed` in `1.68s` with `--disable-socket` (exit 0)
- `.\.venv\Scripts\vninv.exe --version` -> `vn-invoice-mcp 0.1.0` (exit 0)
