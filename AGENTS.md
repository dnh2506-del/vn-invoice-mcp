# AGENTS.md — Operational Guide for AI Builders

> Condensed operational reference for `vn-invoice-mcp` based on [vn-invoice-mcp-SPEC.md](vn-invoice-mcp-SPEC.md) (v1.1).

## 1. Session Startup Protocol (Mandatory)
At the start of **every** new session or resumed task:
1. Read `AGENTS.md`, `docs/PROGRESS.md`, and `docs/DECISIONS.md` first.
2. Check current git status and run existing checks before editing.
3. Work strictly sequentially by milestone (`M0` -> `M1` -> ... -> `M10`). Never start a new milestone until the current milestone passes `ruff`, `mypy --strict`, `pytest`, updates `docs/PROGRESS.md` + `docs/DECISIONS.md`, and has a clean Conventional Commit.

## 2. Non-Negotiable Invariants
1. **Deterministic:** Same input + same config + same seed = byte-identical output (timestamps separated).
2. **`Decimal`-only for money:** Never use `float` anywhere near money, quantity, unit price, discount, or tax rate. Run arithmetic inside `decimal.localcontext()` with `prec=40`, `rounding=ROUND_HALF_UP`. Only convert fractional values at the final Excel cell write step.
3. **Local-first / Offline-only:** Zero network calls, zero telemetry, zero `requests`/`urllib` imports at runtime. `pytest` runs with `--disable-socket`.
4. **Explainable:** Every audit finding and reconciliation color (`GREEN`/`YELLOW`/`RED`) includes a `code`, `reason`, and concrete `evidence` (XML XPath or Excel cell reference).
5. **Fail-soft:** One corrupt XML/Excel file never crashes a batch; record structured `Finding` errors and continue.
6. **Never silently mutate data:** Normalization happens only in the matching layer; original values remain intact in outputs.
7. **Zero stubs / TODOs:** Never leave `TODO`, `FIXME`, `pass` stubs, or `NotImplementedError` anywhere in `src/`.
8. **Verify `[VERIFY]` items:** Never invent XML tag names, tax rules, or series patterns. Cross-check against real sanitized samples or official legal texts; document assumptions in `docs/DECISIONS.md`.

## 3. Legal & XML Baseline (Verified Dec 2026)
- **NĐ 123/2020/NĐ-CP & TT 78/2021/TT-BTC:** Historical invoices prior to 01/06/2025.
- **NĐ 70/2025/NĐ-CP & TT 32/2025/TT-BTC:** Transition 01/06/2025–30/06/2026 (template 7 / series `X`, authorized invoicing).
- **Luật QLT 108/2025/QH15, NĐ 254/2026/NĐ-CP & TT 91/2026/TT-BTC (effective 01/07/2026):** Current framework; consistent error handling (adjustment chain stays adjustment; replacement chain stays replacement; POS errors require replacement).
- **TT 86/2024/TT-BTC & TT 90/2026/TT-BTC (effective 01/07/2025):** Individuals/households use 12-digit personal ID (CCCD). Validator `A010` must support 10-digit enterprise MST (mod-11 weights `[31,29,23,19,17,13,7,5,3]`), 13-digit branch MST (`10-3`, suffix `001..999`), and 12-digit CCCD (province `001..096`, no mod-11).
- **QĐ 1233/QĐ-CT (effective 27/08/2026):** Current XML standard; parallel `PBan` `2.1.0` (through 31/12/2026) and `2.1.1`; parallel `XMLDSig` (through 09/04/2027) and `XAdES`; tax rate code `KTPVDC` (Appendix V). Parser must remain **version-agnostic**.

## 4. Coding Conventions (Appendix B)
- `from __future__ import annotations` at top of every Python module.
- Full strict type annotations; `mypy --strict src` must report zero errors.
- Pure functions for all business logic (`core/`, `models/`, `audit/`, `recon/` matching, `shadow/` stats/gen); isolate all file/console/stdio I/O in `loader`, `sources`, `report_*`, `cli`, `mcp_server`.
- Business/data errors are represented as `Finding` records, not exceptions; reserve exceptions for programming/environment faults.
- All user-facing messages must have both `vi` and `en` entries in a centralized message registry.
- No stray `print()` calls; use CLI output layer. No mutable global state.
- Follow Conventional Commits (`feat(m1): ...`, `chore(m0): ...`, `fix(...): ...`).
- Never commit `.env`, `*.db`, `*.csv`, `*.xlsx`, `*.xls`, `*.xml` outside allowed synthetic/sanitized/demo paths, `real_data/`, `browser_profile/`, or `profile.json`.

## 5. Architecture & Milestones
- `core/` (M1) -> `models/` (M1) -> `einvoice/` (M2) -> `audit/` (M3) -> `recon/sources` (M4) -> `recon/engine` (M5) -> `recon/explain_diff + report_xlsx` (M6) -> `shadow/` (M7) -> `cli/` (M8) -> `mcp_server/` (M9) -> docs/demo/release (M10).
- CLI and MCP Server must call the exact same service layer (no duplicated logic).

## 6. Local Dev & Verification Commands (Windows)
Use the project `.venv` explicitly:
```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe --strict src
.\.venv\Scripts\pytest.exe
.\.venv\Scripts\vninv.exe --version
```
