# vn-invoice-mcp

> Vietnam E-Invoice XML Parser, `Decimal`-Exact Math Auditor, 3-Tier Fuzzy Reconciler (XML ↔ Excel / Excel ↔ Excel), and Privacy-Preserving Shadow Data Generator — delivered via offline Desktop GUI (`vninv gui`), Excel Add-in, CLI (`vninv`), and a local `stdio` MCP Server.

**v0.2.0 · 100% Local-First · Deterministic Core (0 AI Tokens in Math) · `Decimal`-Only · `957 passed, 3 skipped` · `95.20%` branch coverage**

---

## Capabilities (v1.1 Spec + M11 Desktop/Excel)
1. **E-Invoice Parser & Math Auditor (`einvoice/`, `audit/`):** Version-agnostic XML parsing across vendors (TT 78/2021, TT 32/2025, TT 91/2026, QĐ 1233/QĐ-CT `2.1.0`/`2.1.1`, XMLDSig/XAdES), 20 deterministic audit rules (`A001`–`A020`), and Vietnamese number-to-words verification.
2. **3-Tier Fuzzy Reconciler (`recon/`):** Configurable YAML column profiles for Excel/CSV, Vietnamese text normalization (including `đ`/`Đ` and company legal forms), line-level and invoice-group reconciliation (**Green / Yellow / Red**), automated diff explanation (`explain_diff`), and live-formula `.xlsx` reports with review workflows.
3. **Privacy Shadow Generator (`shadow/`):** Two-stage pipeline (`profile` statistical summary -> `generate` synthetic XML/Excel/SQL), statistical fidelity verification (`verify fidelity`), and leak detection (`verify leak`).
4. **Offline Desktop GUI, Excel Add-in, CLI & Local MCP Server (`ui/`, `addin/`, `cli/`, `mcp_server/`):** Stdlib Tkinter desktop app (`vninv gui`, zero network ports, Win32 native drag-and-drop), Windows Desktop/SendTo `.lnk` installer (`vninv desktop`), pure-ASCII CRLF Excel VBA Add-in + OOXML Ribbon patcher (`vninv excel-addin`), `vninv` CLI, and sandboxed `stdio` MCP server with strict redaction by default, `--shadow-only`, `--read-only`, and indirect prompt-injection guards.

---

## Quickstart & Guides

```powershell
vninv doctor
vninv gui
vninv desktop install
vninv excel-addin export-source --out-dir C:\path\to\addin_export
vninv recon --a C:\path\to\invoices --b C:\path\to\table.xlsx --out C:\path\to\out_recon --review-sheet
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

## Roadmap (Post-M11)
Out of scope for `v0.2.0` (M0–M11): **M12** (3-Way Matching & C&B/HR), `sql-shadow-mcp`, `ZeroQuota-Judge`.

## Project Status
See [docs/PROGRESS.md](docs/PROGRESS.md), [docs/DECISIONS.md](docs/DECISIONS.md), and [CHANGELOG.md](CHANGELOG.md).
