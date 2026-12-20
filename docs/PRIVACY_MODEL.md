# Privacy Model & Guarantees (`docs/PRIVACY_MODEL.md`)

> Applies to `vn_invoice_mcp.shadow` (Milestone M7). Read this before publishing any synthetic dataset to `examples/` or sharing `profile.json`.

## 1. Core Design Goals
- **Offline-only & local-first:** Profiling, generation, fidelity checks, and leak verification never touch the network and keep raw real-data references (`RealReference`, `NameBlocklist`) strictly in RAM.
- **Fail-closed profiling:** String columns default to sensitive (only shape/length/character-class statistics stored). Sheet, table, and column names are preserved only if allowlisted; everything else is aliased (`sheet_01`, `table_01`, `col_01`).
- **Deterministic & auditable:** Every output carries explicit synthetic markers (XML comment + `SYNTHETIC-NOT-VALID` certificate marker, `.xlsx` `keywords = "vn-invoice-mcp;is_synthetic=true"`, SQLite `__shadow_manifest__`, and `shadow.manifest.json`).

## 2. Guarantees vs. Limitations (Explicit)

| Mechanism | What it Guarantees | Explicit Limit |
|---|---|---|
| **Differential Privacy (`dp_epsilon`)** | Strict Laplace mechanism applies **only when `dp_epsilon` is enabled**, using fixed VND integer `bin_edges`, equal budget split across amount histograms (`ε / num_histograms`), `prec=28 / ROUND_HALF_EVEN` Decimal math, and percentiles (`p1`/`p99`) derived solely from the noisy histogram. | Without `dp_epsilon`, `profile.json` provides k-anonymity + redaction/aliasing, **not** formal differential privacy. |
| **k-Anonymity (`k=5`)** | Non-sensitive categorical frequencies with `count < k` are collapsed into `__OTHER__`. Rare phrases and rare triples `(category, period, amount_bin)` trigger regeneration warnings in `verify_leak`. | Protects against low-frequency category disclosure in `profile.json`; cannot guarantee immunity against auxiliary external knowledge. |
| **Pre-write Scanner & `verify_leak`** | Blocks raw sensitive values (`< 8` chars exact whole leaf, `>= 8` chars substring), high-entropy IDs, out-of-vocabulary real tokens (2-layer `VOCAB` rule), real MST/CCCD, absolute dates, and `profile.json` leaks. Never prints raw canaries into `leak_report.json`. | Static `VOCAB` covers common Vietnamese names, legal forms, and places; domain-specific non-vocabulary words in free text are treated conservatively as potential leaks. |
| **`shadow.manifest.json` (`manifest.files` SHA-256)** | Detects accidental corruption, missing files, or extra untracked files on the **same machine** before `publish_examples`. | SHA-256 digests are **integrity checks, not cryptographic signatures** against a malicious actor with write access to both data and manifest. |
| **`leak_report.json` (`report_sha256`)** | Binds `passed: true` to a canonical JSON payload and current `manifest_sha256` to guard against **accidental operational mistakes** (stale report or forgotten re-run). | Does **not** defend against intentional tampering by someone rewriting both `shadow.manifest.json` and `leak_report.json`. |
| **Deterministic Reproducibility** | Same input + config + seed produces byte-identical XML, `.xlsx` (`ZIP_STORED` + fixed `ZipInfo`/`wb.properties`), `profile.json`, and canonical SQLite content hash. | Byte-for-byte reproducibility of `.xlsx` and SQLite internals is guaranteed **within the same `openpyxl` / SQLite versions**. |

## 3. Recommended Publishing Workflow
1. Run `profile_sources(..., k=5, dp_epsilon=..., alias_columns=True)` on local real data; review `profile.json` (never commit `profile.json` outside verified shadow outputs).
2. Generate shadow data with explicit `--seed` and fixed `reference_date`; run `run_regen_loop` so any rare in-vocabulary collisions or rare triples are regenerated and `shadow.manifest.json` + `leak_report.json` stay synchronized.
3. Run `verify_fidelity` to verify statistical utility against `profile.json`.
4. Publish **only** via `publish_examples(shadow_dir, examples_dir, leak_report_path)` into an empty or non-existent target directory.
5. Run `scripts/check_sensitive_data.py` before committing anything under `examples/shadow_demo/`.

## 4. `recon-pair` Output & Minimal `profile.json`
- `generate_recon_pair` (`vninv shadow generate recon-pair`) always writes `profile.json` with `alias_columns: false` so canonical structural column headers from `recon/profiles.py` (`DEFAULT_FIELD_CATALOG`) remain intact for automatic M4-M6 reconciliation column mapping.
- Only structural header names are preserved; all XML and Excel cell values are 100% synthetic and pass through the leak gate (`write_profile_json` / `verify_leak`).
- When generated without a source profile (`profile=None`), `profile.json` is a minimal structural skeleton only and **must not** be used as a statistical baseline for `verify_fidelity`.
