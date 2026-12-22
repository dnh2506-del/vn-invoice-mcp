# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

Completes Milestone M12A (Bank Statement Engine & 3-Way Matching; package version stays `0.2.0` until M12B finishes).

### Added
- **Bank Statement Engine (`src/vn_invoice_mcp/bank/`, `profiles/bank/`):** One-way `bank/ -> recon/` package (AST zero-`float` enforced), 5 bank YAML profiles (`vcb`, `tcb`, `mb`, `acb`, `bidv`, marked `PENDING_REAL_SAMPLE`) packaged via wheel `force-include` and verified in `scripts/verify_wheel.py`, context-gated bank STK PII guard parity (`check_sensitive_data.py` <-> `vninv _guard`), magic-byte loader (`.xlsx`, `B001_LEGACY_XLS_UNSUPPORTED` for OLE2 `.xls`/password `.xlsx`, deterministic CSV delimiter/BOM/NFC/`cp1258`, `lxml.etree.HTMLParser` with DoS caps and active-tag stripping), 3-rule `Decimal` `parse_bank_amount`, content-derived `tx_id`, and Vietnamese narration parser (`memo_parser.py`).
- **Shadow Bank Generator & Leak Verification (`shadow/gen_bank.py`, `shadow/verify.py`):** Deterministic synthetic bank statements (`xlsx`/`csv`/`html_xls`) with `shadow.manifest.json`, `generate_three_way_shadow_bundle`, and bank canary leak checks (`LK010_REAL_BANK_ACCOUNT_OR_REF`).
- **Permutation-Invariant 3-Way Matching & 4-Format Reports (`bank/three_way.py`, `bank/report_3way.py`):** Unified parameters (`flow_mode=payable|receivable|auto`, `early_pay_days=3`, `payment_lag_days=45`, `fee_tol_vnd=11000`, `max_group_size=6`, `max_installments=4`), leaf-normalized obligation IDs, duplicate-payment threshold guard, amount-only/tie `YELLOW` downgrades, separate bank-fee and opposite-flow/interest/refund sheets, and 4-format reports (`xlsx` 7 sheets with live single-quoted formulas, `csv` `utf-8-sig`, `json` shortened paths, `md`).
- **CLI, MCP Tool #9 & GUI Wiring:** Added `vninv recon-3way`, `vninv shadow generate bank|three-way`, MCP tool #9 `reconcile_three_way` (enforcing `--shadow-only` on all 3 inputs, `--read-only`, and `strict`/`partial` PII redaction), GUI `JobAction.RECON_3WAY` (with backward-compatible `recon` auto-upgrade when `bank_path` is provided), cross-CWD E2E (`tests/e2e/test_m12a_three_way_e2e.py`), and `D029`.

## [0.2.0] - 2026-12-22

Completes Milestone M11: offline Tkinter desktop UI, headless IPC job protocol, Windows Desktop/SendTo `.lnk` shortcuts, Excel Add-in VBA/Ribbon source & installer, CI `xvfb` support, and cross-CWD E2E coverage (zero network ports, zero new dependencies, zero `float`).

### Added
- **Headless UI Core & JSON IPC (`ui/job_protocol.py`, `ui/controller.py`):** Strict allowlist `JobAction` (`audit`, `recon`, `apply_review`, `shadow`), 64 KB limit, symlink/reparse guards via `os.lstat` + `getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)`, deterministic BOM decoding (`utf-16` / `utf-8-sig`), atomic `job_result.json` write (never deleted on exit), `SafeFileOpener` extension allowlist (`.xlsx`/`.csv`/`.json`/`.md`), non-blocking `queue.Queue` worker controller, and AST zero-`float` guard expanded to `ui/`.
- **Offline Tkinter Desktop UI & Win32 Drag-and-Drop (`ui/tk_app.py`, `ui/win32_dnd.py`, `vninv gui`):** Stdlib `ttk` Vietnamese UI with injectable `DialogProvider`, `after_id` cleanup and `detach()` on root `<Destroy>`, explicit 64-bit/32-bit `ctypes` `argtypes`/`restype` with GC hard-reference pinning for `WM_DROPFILES`, and Ubuntu CI `xvfb` integration.
- **Windows Desktop/SendTo `.lnk` (`ui/desktop_shortcut.py`, `vninv desktop`):** Uses `pythonw.exe -m vn_invoice_mcp gui` (no CMD flash, console-less `stdout`/`stderr = None` safe) and static PowerShell `-EncodedCommand` reading Unicode `VNINV_*` env vars (zero `.cmd`/`.bat` in SendTo).
- **Excel Add-in Source, OOXML Patcher & Installer (`addin/`, `ui/excel_addin.py`, `vninv excel-addin`):** Pure-ASCII CRLF `VnInvRibbon.bas` (`.gitattributes` `*.bas text eol=crlf`, `ChrW(...)` Vietnamese strings, `MessageBoxW`, full JSON unescape, `ADODB.Stream` UTF-8, `WScript.Shell.Run(..., 0, True)`, Ribbon + QAT macros), `customUI14.xml` packaged via wheel `force-include` and verified in `scripts/verify_wheel.py`, idempotent namespace-correct `inject_ribbon_custom_ui` preserving `xl/vbaProject.bin`, SHA-256 verification, and NTFS MotW removal.
- **Docs & E2E:** Added `docs/EXCEL_ADDIN.md`, `tests/e2e/test_m11_gui_e2e.py`, updated `README.md`, `README.en.md`, `docs/PROGRESS.md`, `docs/DECISIONS.md` (`D028`), and bumped golden snapshots for `tool_version = "0.2.0"`.

## [0.1.0] - 2026-12-21

First release candidate completing Milestones M0–M10 (local-first, offline-only, `Decimal`-only).

### Added
- **M0 (Scaffold & Guards):** `src/vn_invoice_mcp` layout, `pyproject.toml`, `.gitignore`, `.pre-commit-config.yaml`, `scripts/check_sensitive_data.py`, GitHub Actions CI matrix (`windows-latest` / `ubuntu-latest` × Python `3.11`/`3.12`/`3.13`), and baseline docs (`AGENTS.md`, `PROGRESS.md`, `DECISIONS.md`, `SECURITY.md`, `CONTRIBUTING.md`, `LICENSE`).
- **M1 (`core/`, `models/`):** `Decimal`-only money context (`prec=40`, `ROUND_HALF_UP`), Vietnamese text normalization (incl. `đ`/`Đ`), `numwords_vi`, date parsing, MST/CCCD validation (`A010`), and frozen Pydantic v2 models.
- **M2 (`einvoice/`):** Defense-in-depth XML/ZIP loader (XXE/billion laughs/zip bomb/zip-slip protection), version-agnostic parser (`PBan` `2.1.0`/`2.1.1`, `KTPVDC`), vendor heuristics, 2-layer XMLDSig/XAdES signature inspection (opt-in `[crypto]`), and synthetic `99...` XML fixtures.
- **M3 (`audit/`):** Deterministic auditor `A001`–`A020`, adjustment/replacement chain checks (TT 91/2026), and 4-format exports (`xlsx`, `json`, `md`, `csv`) with formula-injection protection.
- **M4 (`recon/sources.py`, `recon/profiles.py`):** Excel/CSV reader (merged cells, uncalculated formula warnings `S001`, ghost-row trimming, `cp1258` CSV handling), YAML column profiles (`monthly_sheet`, `standard_table`, `airline_statement`, `invoice_request`), and `profile inspect`.
- **M5 (`recon/` engine):** 3-tier fuzzy reconciliation (extractors, blocking, scoring, Hard Gates, exact integer Hungarian assignment with greedy fallback, two-sided ambiguity handling, group & adjustment/replacement chains).
- **M6 (`recon/explain_diff.py`, `recon/report_xlsx.py`):** Effective-VND diff explanation (bounded MITM suggestions), 3-color live-formula `.xlsx` reports, `--review-sheet`, and fixed-point `apply_review`.
- **M7 (`shadow/`):** Offline 2-phase privacy shadow pipeline (`profile` with k-anonymity & optional Laplace DP -> deterministic `generate` for XML/Excel/SQL/`recon-pair`), `verify fidelity`, `verify leak`, manifest integrity, and `docs/PRIVACY_MODEL.md`.
- **M8 (`cli/`):** Full `vninv` CLI (`parse`, `audit`, `profile inspect`, `recon`, `recon apply-review`, `shadow`, `doctor`, `init`, hidden `_guard`), Windows UTF-8 & file-lock UX, and deterministic `state_token` protection.
- **M9 (`mcp_server/`, `vninv mcp`):** Hardened local `stdio` MCP server on `mcp>=2.3.0,<3.0.0` (8 tools, 3 resources, 2 Vietnamese prompt templates), fail-closed `--roots` sandbox, `strict` redaction default, `--shadow-only`, `--read-only`, prompt-injection pipeline, RAM-only `run_store`, and `docs/MCP_SETUP.md`.
- **M10 (Hardening, Packaging & Release Docs):** Packaged all 4 built-in `profiles/example_*.yaml` into wheel/sdist with CWD-independent `importlib.resources` loading, added `scripts/verify_wheel.py` and CI wheel/sdist verification, pinned `mcp>=2.3.0,<3.0.0`, enforced `[tool.coverage.report] fail_under = 94`, added Python 3.11 AST & `tokenize.COMMENT` debt guards, added cross-CWD release E2E tests, cleaned personal paths, and finalized release docs (`README.md`, `CHANGELOG.md`, `MCP_SETUP.md`, `PROGRESS.md`, `DECISIONS.md`).
