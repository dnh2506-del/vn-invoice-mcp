# Architectural & Technical Decisions (`DECISIONS.md`)

This log records all architectural decisions, assumptions, `[VERIFY]` items from `vn-invoice-mcp-SPEC.md` (v1.1), and open project questions.

---

## Decision Log

| ID | Milestone | Decision | Rationale | Status |
|----|-----------|----------|-----------|--------|
| D001 | M0 | Use `src/` layout with `hatchling` build backend and Python `>=3.11`. | Clean editable installs, prevents accidental import of uninstalled root modules, aligns with spec §4.1–§4.2. | Accepted |
| D002 | M0 | Enforce `decimal.localcontext()` with `prec=40`, `ROUND_HALF_UP` for all monetary logic; forbid `float` in `core/`, `audit/`, `recon/`. | Guarantees zero floating-point drift on VND and FX amounts (§5.2). | Accepted |
| D003 | M0 | Enable `mypy --strict` on `src/` with `ignore_missing_imports = true` overrides scoped strictly to untyped external libs (`openpyxl`, `lxml`, `signxml`, `python_calamine`, `rapidfuzz`, `duckdb`, `pyarrow`). | Satisfies §4.1 and Appendix B strict typing while avoiding false positives on third-party packages lacking stubs. | Accepted |
| D004 | M0 | Block raw data files (`*.xml`, `*.xlsx`, `*.xls`, `*.xlsm`, `*.csv`, `*.db`, `*.sqlite`, `*.duckdb`, `*.parquet`, `.env`, `profile.json`, `real_data/`, `browser_profile/`) via both `.gitignore` and `scripts/check_sensitive_data.py` pre-commit hook; whitelist only `tests/fixtures/synthetic/`, `tests/fixtures/real_sanitized/`, and `examples/shadow_demo/` (which are also scanned for real non-`99` MSTs). | Enforces §0.8 and §10.8 privacy protections at git stage time. | Accepted |
| D005 | M0 | Implement `vninv` CLI entrypoint via `typer` (`vn_invoice_mcp.cli.main:main`) with `--version`/`-V` at M0. | Satisfies zero-stub rule (§0.1) with a real working CLI smoke target in CI from M0 onward. | Accepted |
| D006 | M0 | Initialize Git repository with default branch `main` matching CI workflow triggers. | Aligns `.github/workflows/ci.yml` with local git branch. | Accepted |
| D007 | M0 | Ignore Ruff rules `RUF001`, `RUF002`, `RUF003` (ambiguous Unicode characters) in `pyproject.toml`. | Vietnamese diacritics, en-dash, and Unicode minus signs are expected in user messages, tests, and docstrings. | Accepted |

---

## `[VERIFY]` Items Tracking Table

Per spec §0.2 & §14, every item marked `[VERIFY]` in `vn-invoice-mcp-SPEC.md` must be verified against real sanitized XML/Excel samples or official regulatory documents before locking final behavior.

| Spec Ref | Item | Safe Fallback Assumption (Current) | Verification Status |
|----------|------|-------------------------------------|---------------------|
| §3 (line 79) | QĐ 1233/QĐ-CT XML `PBan` `2.1.1` new/changed tags | Parser strips XML namespaces, locates fields via candidate path lists in `fieldmap.py`, and captures unrecognized tags in `extra`/`unknown_tags` without failing. | `PENDING_USER_SAMPLES` |
| §5.1 (line 158) | `LineItem.nature` mapping from `TChat` | Tolerant mapping of known TT78/QĐ1450/QĐ1233 `TChat` integer/string values (`1`=NORMAL, `2`=PROMO, `3`=DISCOUNT, `4`=NOTE), falling back to `UNKNOWN` rather than failing. | `PENDING_USER_SAMPLES` |
| §5.1 (line 190) | `Invoice.total_discount` tag (`TTCKTMai` or vendor variants) | Candidate path list starting with `NDHDon/TToan/TTCKTMai` and optional fallback paths when observed in real samples. | `PENDING_USER_SAMPLES` |
| §5.1 (line 193) & §6.2 (line 261) | `related_invoice` tags for replacement / adjustment / cancellation | Candidate XPaths under `TTChung/TTHDLQuan` (and `HDon/TTChung/...` variants) captured tolerantly when present. | `PENDING_USER_SAMPLES` |
| §6.2 (line 235, 258) | Outer message wrappers (`TDiep/DLieu/HDon`, `HDon/DLHDon`, `DLHDon`) & full vendor `FIELD_MAP` (MISA, VNPT, Viettel, BKAV) | Multi-root search (`DLHDon` anywhere under `HDon` or `TDiep/DLieu`) + candidate XPath lists per field. | `PENDING_USER_SAMPLES` |
| §6.4 (line 290) | `A017` format rules for `SHDon` (numeric, length) and `KHHDon` (6-char pattern: `C/K` + 2-digit year + type letter + 2 letters, plus TT32 `X` / legacy TT78) | Configurable regex with WARN severity; supports historical TT78, TT32 (`X`), and TT91 patterns without blocking parsing. | `PENDING_USER_SAMPLES` |

---

## Section 15 Open Questions (Awaiting User Response)

Status: `AWAITING_USER_RESPONSE` (asked at completion of M0).

1. Sanitized real XML samples per vendor (MISA, VNPT, Viettel, BKAV, etc.) — at least 3 per vendor, with/without CQT code, plus adjustment/replacement invoices if available.
2. Latest sanitized Excel layouts for the 4 sources (monthly sheet with `TỔNG CỘNG` rows, standard table, airline debt statement, invoice request slips).
3. Desired default tolerances (rounding VND threshold, date shift tolerance in days).
4. Legacy incomplete data policy (e.g., 2022 standard table missing lines/quantities): report missing only vs. attempt inference.
5. Company policy on redacted data leaving machine via cloud AI MCP tools (sets default `redact` mode).
6. Additional output formats required beyond `xlsx`/`json`/`md` (e.g., accounting CSV).
