# vn-invoice-mcp

> Vietnam E-Invoice XML Parser, `Decimal`-Exact Math Auditor, 3-Tier Fuzzy Reconciler (XML ↔ Excel / Excel ↔ Excel), and Privacy-Preserving Shadow Data Generator — delivered via CLI (`vninv`) and a local `stdio` MCP Server.

**100% Local-First · Deterministic Core (0 AI Tokens in Math) · `Decimal`-Only**

---

## Capabilities (v1.1 Spec)
1. **E-Invoice Parser & Math Auditor (`einvoice/`, `audit/`):** Version-agnostic XML parsing across vendors (TT 78/2021, TT 32/2025, TT 91/2026, QĐ 1233/QĐ-CT `2.1.0`/`2.1.1`, XMLDSig/XAdES), 20 deterministic audit rules (`A001`–`A020`), and Vietnamese number-to-words verification.
2. **3-Tier Fuzzy Reconciler (`recon/`):** Configurable YAML column profiles for Excel/CSV, Vietnamese text normalization (including `đ`/`Đ` and company legal forms), line-level and invoice-group reconciliation (**Green / Yellow / Red**), automated diff explanation (`explain_diff`), and live-formula `.xlsx` reports with review workflows.
3. **Privacy Shadow Generator (`shadow/`):** Two-stage pipeline (`profile` statistical summary -> `generate` synthetic XML/Excel/SQL), statistical fidelity verification (`verify fidelity`), and leak detection (`verify leak`).
4. **CLI & Local MCP Server (`cli/`, `mcp_server/`):** `vninv` CLI and sandboxed `stdio` MCP server with strict redaction by default, `--shadow-only` mode, and indirect prompt-injection guards.

---

## Development Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\vninv.exe --version
```

Run quality checks:

```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe --strict src
.\.venv\Scripts\pytest.exe
```

## Project Status
See [docs/PROGRESS.md](docs/PROGRESS.md) and [docs/DECISIONS.md](docs/DECISIONS.md).
