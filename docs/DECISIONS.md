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
| D007 | M0 | Ignore Ruff rules `RUF001`, `RUF002`, `RUF003` (ambiguous Unicode characters) in `pyproject.toml`, and exclude `vn-invoice-mcp-SPEC.md` from Ruff formatting/linting. | Vietnamese diacritics, en-dash, and Unicode minus signs are expected in user messages, tests, and docstrings; the spec file must stay unmodified. | Accepted |
| D008 | M0 | Prioritize open-source synthetic fixtures first: generate synthetic XML fixtures compliant with QĐ 1450 and QĐ 1233/QĐ-CT (`PBan 2.1.0 + XMLDSig` and `PBan 2.1.1 + XAdES`, `KTPVDC` rate code, checksum-valid `99...` 10/13-digit MST & 12-digit CCCD, original/adjustment/replacement invoices) simulating >= 3 vendors (`Viettel SInvoice`, `VNPT`, `MISA meInvoice`) in `tests/fixtures/synthetic/`. Keep `tests/fixtures/real_sanitized/` ready for future real sanitized samples. | Confirmed by project owner (Section 15 #1, 2026-12-18). | Accepted |
| D009 | M0 | Never hard-code Excel layouts. Use YAML column profiles (§7.2) and provide synthetic Excel fixtures + matching YAML profiles in `profiles/` and `examples/` covering all 4 roles (`monthly_sheet` with `TỔNG CỘNG` per invoice, `standard_table`, `airline_statement`, `invoice_request`). | Confirmed by project owner (Section 15 #2, 2026-12-18). | Accepted |
| D010 | M0 | Default tolerances (`Decimal`/`int` only, configurable via YAML & CLI `--money-tol`, `--date-tol`): Audit XML uses `line_amount_vnd = 1`, `sum_rounding_per_line_vnd = 1`, `tax_per_rate_vnd = 1`, `total_payable_vnd = 5` (recorded as `INFO_ROUNDING`/`A020`, not `ERROR`); Recon uses `tol_green_vnd = 0`, `date_tol_green_days = 0`, `tol_yellow_vnd = 5000` (flat 5,000 VND cap, no 1% scaling on large invoices), `date_tol_days = 3`. | Confirmed by project owner (Section 15 #3, 2026-12-18). Prevents large discrepancies from leaking into YELLOW on high-value invoices. | Accepted |
| D011 | M0 | Legacy incomplete data (e.g., 2022 standard tables missing lines or quantities) MUST be reported explicitly via `Finding` (`S004_MISSING_DATA_EXPLICIT`); silent inference or interpolation is strictly forbidden. | Confirmed by project owner (Section 15 #4, 2026-12-18). | Accepted |
| D012 | M0 | MCP defaults to `redact="strict"` (masking all PII, real MST, and real company names); `--shadow-only` hard-locks reading to sources carrying an `is_synthetic: true` manifest; `redact="off"` is allowed ONLY when all sources are synthetic shadow OR the user passes `--i-understand-data-leaves-machine` explicitly. | Confirmed by project owner (Section 15 #5, 2026-12-18). | Accepted |
| D013 | M0 | Add `.csv` export (`utf-8-sig`, UTF-8 with BOM) alongside `xlsx`, `json`, and `md`. Sanitize cells starting with `=`, `+`, `-`, `@`, `\t`, `\r` by prefixing `'`, EXCEPT valid pure signed numeric strings (e.g. `-50000`, `+1000`, `-12500.50`) from credit/adjustment invoices so Excel preserves numeric type and `SUM` accuracy. | Confirmed by project owner (Section 15 #6, 2026-12-18). | Accepted |
| D014 | M2 | Implement 2-layer digital signature inspection in `einvoice/signature.py`: default structural layer (XMLDSig + XAdES + `MIXED`, `DSCKS/{NBan,NMua,CQT}`, `Reference@URI` resolution across `Id`/`ID`/`id` with duplicate-ID wrapping detection, `A008`/`A009` findings) and opt-in cryptographic layer (`verify_signature=True` via `[crypto]` extra, emitting `C001`/`C002`/`C003` with explicit disclaimer that trust chain, CRL/OCSP, validity period, and legal validity are NOT checked). | Aligns with §6.3 and QĐ 1233/QĐ-CT parallel XMLDSig/XAdES transition while keeping core zero-crypto-dependency and offline-safe. | Accepted |
| D015 | M2 | Enforce defense-in-depth XML & ZIP hardening: decode bounded bytes (BOM, BOM-less UTF-16, prolog encoding, fallback `utf-8`/`utf-8-sig`/`cp1258` with `P007`), pre-scan for DTD/ENTITY/XInclude and nesting depth (`<= 50`), parse with `lxml` (`resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False`), and isolate `_ZipState` per top-level `.zip` archive (bounded read cap, integer ratio check, zip-slip/absolute/NUL rejection, max 1 nested level). | Blocks XXE, billion laughs, quadratic blowup, XInclude, zip bombs, and zip-slip while preserving fail-soft batch isolation (Invariant #5). | Accepted |
| D016 | M2 | Register loader and crypto diagnostic codes (`L001_SKIPPED_NON_XML`, `C001_CRYPTO_EXTRA_MISSING`, `C002_SIGNATURE_CRYPTO_FAILED`, `C003_SIGNATURE_CRYPTO_OK`) in `core/errors.py` with full `vi`/`en` messages and expand `test_no_float_ast.py` to scan `einvoice/` alongside `core/` and `models/`. | Preserves centralized bilingual registry (Appendix B) and guarantees zero `float` across XML parsing and loading paths. | Accepted |

---

## `[VERIFY]` Items Tracking Table

Per spec §0.2 & §14, every item marked `[VERIFY]` in `vn-invoice-mcp-SPEC.md` must be verified against real sanitized XML/Excel samples or official regulatory documents before locking final behavior.

| Spec Ref | Item | Safe Fallback Assumption (Current) | Verification Status |
|----------|------|-------------------------------------|---------------------|
| §3 (line 79) | QĐ 1233/QĐ-CT XML `PBan` `2.1.1` new/changed tags | Parser strips XML namespaces, locates fields via candidate path lists in `fieldmap.py`, and captures unrecognized tags in `extra`/`unknown_tags` without failing. | `PENDING_REAL_SAMPLE` |
| §5.1 (line 158) | `LineItem.nature` mapping from `TChat` | Tolerant mapping of known TT78/QĐ1450/QĐ1233 `TChat` integer/string values (`1`=NORMAL, `2`=PROMO, `3`=DISCOUNT, `4`=NOTE), falling back to `UNKNOWN` rather than failing. | `PENDING_REAL_SAMPLE` |
| §5.1 (line 190) | `Invoice.total_discount` tag (`TTCKTMai` or vendor variants) | Candidate path list starting with `NDHDon/TToan/TTCKTMai` and optional fallback paths when observed in real samples. | `PENDING_REAL_SAMPLE` |
| §5.1 (line 193) & §6.2 (line 261) | `related_invoice` tags for replacement / adjustment / cancellation | Candidate XPaths under `TTChung/TTHDLQuan` (and `HDon/TTChung/...` variants) captured tolerantly when present. | `PENDING_REAL_SAMPLE` |
| §6.2 (line 235, 258) | Outer message wrappers (`TDiep/DLieu/HDon`, `HDon/DLHDon`, `DLHDon`) & full vendor `FIELD_MAP` (MISA, VNPT, Viettel, BKAV) | Multi-root search (`DLHDon` anywhere under `HDon` or `TDiep/DLieu`) + candidate XPath lists per field. | `PENDING_REAL_SAMPLE` |
| §6.4 (line 290) | `A017` format rules for `SHDon` (numeric, length) and `KHHDon` (6-char pattern: `C/K` + 2-digit year + type letter + 2 letters, plus TT32 `X` / legacy TT78) | Configurable regex with WARN severity; supports historical TT78, TT32 (`X`), and TT91 patterns without blocking parsing. | `PENDING_REAL_SAMPLE` |
| §6.2 & §6.3 (M2) | Vendor-specific structural markers (`vendors.py`), buyer `HVTNMHang` fallback, and vendor `DSCKS` / `Id`/`ID`/`id` quirks (Viettel SInvoice, VNPT, MISA meInvoice, BKAV, FPT) | Keyword heuristics over `TTKhac`, root IDs, and signer subject (never required to parse); `Id`/`ID`/`id` resolution supported across all signatures; synthetic fixtures cover >= 3 vendors. | `PENDING_REAL_SAMPLE` |

---

## Section 15 Open Questions — Resolution

Status: `CONFIRMED (2026-12-18)`

1. **Real XML samples:** No real samples yet; build synthetic QĐ 1450 & QĐ 1233/QĐ-CT fixtures (`PBan 2.1.0 + XMLDSig`, `PBan 2.1.1 + XAdES`, `KTPVDC`, 10/13-digit `99...` MST & 12-digit CCCD, original/adjustment/replacement) simulating >= 3 vendors (`Viettel SInvoice`, `VNPT`, `MISA meInvoice`) in `tests/fixtures/synthetic/`, keep `tests/fixtures/real_sanitized/` ready, and mark vendor-specific `[VERIFY]` items `PENDING_REAL_SAMPLE` (`D008`).
2. **Excel layouts:** Zero hard-coding; YAML profiles + synthetic fixtures for all 4 roles (`monthly_sheet`, `standard_table`, `airline_statement`, `invoice_request`) in `profiles/` and `examples/` (`D009`).
3. **Default tolerances:** Audit (`1 VND` per line, `5 VND` total payable -> `A020` `INFO_ROUNDING`); Recon (`0 VND` / `0 days` for GREEN; flat `5,000 VND` cap / `3 days` for YELLOW; `> 5,000 VND` -> RED) (`D010`).
4. **Legacy missing data (2022):** Always report missing explicitly via `Finding` (`S004_MISSING_DATA_EXPLICIT`); never infer or interpolate (`D011`).
5. **MCP outbound data policy:** Default `redact="strict"`; `--shadow-only` locks to `is_synthetic: true`; `redact="off"` only when all sources are shadow or `--i-understand-data-leaves-machine` is explicitly passed (`D012`).
6. **Additional export formats:** Add `utf-8-sig` `.csv` export alongside `xlsx`/`json`/`md`; protect formulas while preserving pure signed numeric strings (`-50000`, `+1000`, `-12500.50`) (`D013`).
