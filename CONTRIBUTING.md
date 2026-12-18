# Contributing to `vn-invoice-mcp`

Thank you for contributing! Please read `AGENTS.md` and `vn-invoice-mcp-SPEC.md` before submitting changes.

## Development Setup (Windows PowerShell)
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\pre-commit.exe install
```

## Required Quality Gates
All checks must pass before committing any milestone or pull request:
```powershell
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\mypy.exe --strict src
.\.venv\Scripts\pytest.exe
```

## Coding & Privacy Rules
- Use `from __future__ import annotations` and complete type annotations (`mypy --strict`).
- Never use `float` for money, quantity, unit price, discount, or tax rate; always use `decimal.Decimal`.
- Keep business logic in pure functions; isolate I/O in loaders, sources, reporters, CLI, and MCP server.
- Never leave `TODO`, `FIXME`, `pass` stubs, or `NotImplementedError` in `src/`.
- **Never commit real invoice or financial data.** Only sanitized/synthetic fixtures (`99...` synthetic tax codes) are permitted in `tests/fixtures/` and `examples/shadow_demo/`.
- Follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat(...)`, `fix(...)`, `chore(...)`, `docs(...)`, `test(...)`).
