# vn-invoice-mcp

> Vietnam E-Invoice XML Parser, `Decimal`-Exact Math Auditor, 3-Tier Fuzzy Reconciler (XML ↔ Excel / Excel ↔ Excel), and Privacy-Preserving Shadow Data Generator — delivered via offline Desktop GUI (`vninv gui`), Excel Add-in, CLI (`vninv`), and a local `stdio` MCP Server.

**v0.3.1 · 100% Local-First · Deterministic Core (0 AI Tokens in Math) · `Decimal`-Only · `1071 passed, 3 skipped` · `95.66%` branch coverage**

---

## Capabilities (v1.1 Spec + M11 Desktop/Excel + M12A 3-Way + M12B C&B & Exporters)
1. **E-Invoice Parser & Math Auditor (`einvoice/`, `audit/`):** Version-agnostic XML parsing across vendors (TT 78/2021, TT 32/2025, TT 91/2026, QĐ 1233/QĐ-CT `2.1.0`/`2.1.1`, XMLDSig/XAdES), 20 deterministic audit rules (`A001`–`A020`), and Vietnamese number-to-words verification.
2. **3-Tier Fuzzy Reconciler (`recon/`):** Configurable YAML column profiles for Excel/CSV, Vietnamese text normalization (including `đ`/`Đ` and company legal forms), line-level and invoice-group reconciliation (**Green / Yellow / Red**), automated diff explanation (`explain_diff`), and live-formula `.xlsx` reports with review workflows.
3. **Bank Statement Engine & 3-Way Matching (`bank/`, `profiles/bank/`):** Magic-byte loader (`.xlsx`, `.csv`, HTML-`.xls`, clear error for BIFF8/OLE2 `.xls` & password `.xlsx`) with 5 packaged bank YAML profiles (`vcb`, `tcb`, `mb`, `acb`, `bidv`, marked `PENDING_REAL_SAMPLE`), HTML bomb/DoS guards, Vietnamese narration parser (`memo_parser.py`), permutation-invariant XML ↔ Ledger ↔ Bank reconciliation (1-1, N-1 lump-sum, 1-N installments, duplicate-payment detection, separate bank-fee & opposite-flow/interest sheets), and 4-format reports (`xlsx`/`csv`/`json`/`md`).
4. **C&B / BHXH 2-Tier Reconciler & Accounting Exporters (`cnb/`, `profiles/cnb/`, `exporters/`):** Permutation-invariant unit- and employee-level reconciliation (Payroll ↔ C12-TS / D02-LT ↔ Batch / Bank), period-aware statutory BHXH/BHTN caps (`2026-01..2026-06`, `2026-07+`, `2027-01+` per NĐ 293/2025 & NĐ 399/2026; pre-`2026-01` requires explicit override), 4 packaged YAML profiles (`PENDING_REAL_SAMPLE`), **MISA (AMIS/SME)** & **Fast Accounting** `.xlsx` exports, and advisory input VAT schedule (`vat-schedule`, NĐ 181/2025 `5_000_000` VND same-seller/same-day aggregate marked *"review required"* only; zero fake HTKK XML).
5. **Privacy Shadow Generator (`shadow/`):** Two-stage pipeline (`profile` statistical summary -> `generate` synthetic XML/Excel/SQL/bank statements/`three-way`/`cnb`), statistical fidelity verification (`verify fidelity`), and leak detection (`verify leak`, including bank account and BHXH/CCCD canaries).
6. **Offline Desktop GUI, Excel Add-in, CLI & Local MCP Server (`ui/`, `addin/`, `cli/`, `mcp_server/`):** 3-tab stdlib Tkinter desktop app (`vninv gui`, zero network ports, tab-aware Win32 native drag-and-drop, shared browse directory memory, `Sinh mẫu C&B` / `Mở báo cáo` / `Xóa ô` buttons across all 3 tabs, `RECON_3WAY`, `RECON_CNB`, `EXPORT_ACCOUNTING`, `SHADOW_CNB`), Windows Desktop/SendTo `.lnk` installer (`vninv desktop`), pure-ASCII CRLF Excel VBA Add-in + OOXML Ribbon patcher (`vninv excel-addin`), `vninv` CLI (incl. `recon-3way`, `recon-cnb`, `export-accounting`), and sandboxed `stdio` MCP server (**11 tools**: 6 read-only + 5 writable incl. `reconcile_three_way`, `reconcile_cnb_payroll`, `export_accounting_sheet`; 3 resources; 2 prompts) with strict redaction by default, all-input `--shadow-only`, `--read-only`, and indirect prompt-injection guards.

---

## Quickstart & Guides

```powershell
vninv doctor
vninv gui
vninv desktop install
vninv excel-addin export-source --out-dir C:\path\to\addin_export
vninv recon --a C:\path\to\invoices --b C:\path\to\table.xlsx --out C:\path\to\out_recon --review-sheet
vninv recon-3way --xml-dir C:\path\to\invoices --ledger C:\path\to\table.xlsx --bank C:\path\to\bank_vcb.xlsx --bank-profile auto --flow-mode payable --out-dir C:\path\to\out_3way
vninv recon-cnb --payroll C:\path\to\payroll.xlsx --c12 C:\path\to\c12_ts.xlsx --d02 C:\path\to\d02_lt.xlsx --bank C:\path\to\payroll_bank.csv --period 2026-08 --region 1 --out-dir C:\path\to\out_cnb
vninv export-accounting --xml-dir C:\path\to\invoices --target misa --granularity line --out C:\path\to\misa_import.xlsx
vninv export-accounting --xml-dir C:\path\to\invoices --target vat-schedule --non-cash-threshold-vnd 5000000 --out C:\path\to\vat_schedule.xlsx
vninv shadow generate three-way --bank vcb --bank-format xlsx --rows 12 --seed 42 --out C:\path\to\shadow_3way
vninv shadow generate cnb --period 2026-08 --seed 42 --out C:\path\to\shadow_cnb
vninv mcp --roots C:\path\to\shadow_out --shadow-only --redact strict --read-only
```

- Offline Desktop GUI, SendTo `.lnk`, and Excel Add-in setup: [docs/EXCEL_ADDIN.md](docs/EXCEL_ADDIN.md)
- MCP JSON configuration guide: [docs/MCP_SETUP.md](docs/MCP_SETUP.md)
- Privacy model & shadow pipeline: [docs/PRIVACY_MODEL.md](docs/PRIVACY_MODEL.md)
- Security policy: [SECURITY.md](SECURITY.md)

---

## Development Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,crypto]"
.\.venv\Scripts\vninv.exe --version
```

Run quality checks:

```powershell
.\.venv\Scripts\ruff.exe check src tests scripts addin
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe --strict src
.\.venv\Scripts\pytest.exe --disable-socket
```

## Legal & Template Verification Note
All packaged bank/C&B profiles (`profiles/bank/*.yaml`, `profiles/cnb/*.yaml`) and MISA/Fast export templates carry `PENDING_REAL_SAMPLE`. Verify statutory BHXH/BHTN caps and tax-deductibility rules against current official legislation when running on real data.

## Roadmap (Post-`v0.3.1`)
Out of scope for `v0.3.1` (M0–M12B + UX/Excel polish): `sql-shadow-mcp`, `ZeroQuota-Judge`.

## Project Status
See [docs/PROGRESS.md](docs/PROGRESS.md), [docs/DECISIONS.md](docs/DECISIONS.md), and [CHANGELOG.md](CHANGELOG.md).
