# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
