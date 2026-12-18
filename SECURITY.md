# Security Policy

## Scope & Threat Model
`vn-invoice-mcp` processes untrusted electronic invoice XML files, ZIP archives, and Excel/CSV spreadsheets locally without making network connections.

Core security boundaries:
1. **No Network Access:** The runtime performs zero outbound HTTP/socket calls and zero telemetry. Automated test suites run with `pytest-socket --disable-socket`.
2. **XML Hardening (`xml_safe.py`):** Rejects `DOCTYPE`/entity declarations before parsing, disables external entity resolution and DTD loading (`resolve_entities=False`, `no_network=True`, `load_dtd=False`, `huge_tree=False`), and enforces file size and depth limits to defend against XXE, billion laughs, and quadratic blowup attacks.
3. **Archive Hardening (`loader.py`):** Protects against zip bombs (compression ratio, total uncompressed size, and file count limits) and zip-slip path traversal (`..` and absolute paths rejected).
4. **Spreadsheet Formula Injection:** Neutralizes strings starting with `=`, `+`, `-`, `@`, `\t`, or `\r` via `safe_cell()` when writing `.xlsx` reports.
5. **MCP Server Isolation:** Enforces `--roots` path sandboxing (rejecting symlinks escaping roots and unlisted UNC paths), defaults to `strict` redaction for non-shadow data, supports `--shadow-only` and `--read-only`, enforces response size/row limits, and tags file-derived strings as untrusted data to mitigate indirect prompt injection.
6. **Repository Data Protection:** `.gitignore` and a pre-commit hook block committing real invoices, spreadsheets, databases, `.env`, or unmasked enterprise tax codes.

## Reporting a Vulnerability
Please do **not** open a public issue containing real invoice data or exploit payloads targeting third-party systems. Report security vulnerabilities privately to the project maintainers with reproduction steps and affected versions.
