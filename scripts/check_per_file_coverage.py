"""Check per-file branch+statement coverage in a pytest-cov JSON report."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path


def _norm_path(value: str) -> str:
    return value.replace("\\", "/").lstrip("./")


def _calc_pct(covered: int, total: int) -> Decimal:
    if total == 0:
        return Decimal("100.00")
    return (Decimal(covered) * Decimal("100") / Decimal(total)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def _matches_prefix(norm_key: str, norm_prefix: str) -> bool:
    if not norm_prefix:
        return True
    return norm_key.startswith(norm_prefix) or f"/{norm_prefix}" in norm_key


def _matches_exclude(norm_key: str, norm_excludes: tuple[str, ...]) -> bool:
    return any(norm_key == exc or norm_key.endswith(f"/{exc}") for exc in norm_excludes)


def check_per_file_coverage(
    json_path: Path,
    *,
    min_coverage: Decimal = Decimal("90"),
    prefix: str = "src/vn_invoice_mcp/recon/",
    exclude: Sequence[str] = (),
) -> int:
    """Return 0 iff every matching Python module meets `min_coverage`, else 1."""
    if not json_path.is_file():
        sys.stderr.write(f"[per-file-cov] Coverage JSON not found: {json_path}\n")
        return 1

    try:
        payload = json.loads(json_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"[per-file-cov] Failed to read {json_path}: {exc}\n")
        return 1

    files_map = payload.get("files")
    if not isinstance(files_map, dict):
        sys.stderr.write(f"[per-file-cov] Invalid coverage JSON structure in {json_path}\n")
        return 1

    norm_prefix = _norm_path(prefix)
    norm_excludes = tuple(cleaned for item in exclude if (cleaned := _norm_path(item).lstrip("/")))
    matched: list[tuple[str, dict[str, object]]] = []
    for raw_key, info in files_map.items():
        norm_key = _norm_path(str(raw_key))
        if not norm_key.endswith(".py"):
            continue
        if not _matches_prefix(norm_key, norm_prefix):
            continue
        if _matches_exclude(norm_key, norm_excludes):
            continue
        if isinstance(info, dict):
            matched.append((norm_key, info))

    if not matched:
        sys.stderr.write(
            f"[per-file-cov] No Python files matching prefix '{norm_prefix}' found in {json_path}\n"
        )
        return 1

    matched.sort(key=lambda item: item[0])
    print(f"{'File':<52} {'Stmts':>6} {'Branch':>7} {'Cover':>8}  Status")
    print("-" * 84)

    failures: list[tuple[str, Decimal]] = []
    for path_key, info in matched:
        summary = info.get("summary")
        if not isinstance(summary, dict):
            failures.append((path_key, Decimal("0.00")))
            print(f"{path_key:<52} {'?':>6} {'?':>7} {'0.00%':>8}  FAIL")
            continue
        num_stmts = int(summary.get("num_statements", 0))
        cov_lines = int(summary.get("covered_lines", 0))
        num_branches = int(summary.get("num_branches", 0))
        cov_branches = int(summary.get("covered_branches", 0))
        total = num_stmts + num_branches
        covered = cov_lines + cov_branches
        pct = _calc_pct(covered, total)
        status = "PASS" if pct >= min_coverage else "FAIL"
        if status == "FAIL":
            failures.append((path_key, pct))
        print(f"{path_key:<52} {num_stmts:>6} {num_branches:>7} {pct:>7}%  {status}")

    if failures:
        sys.stderr.write(f"\n[per-file-cov] Files below {min_coverage}% branch coverage:\n")
        for path_key, pct in failures:
            sys.stderr.write(f"  - {path_key}: {pct}% < {min_coverage}%\n")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for per-file branch coverage enforcement."""
    parser = argparse.ArgumentParser(
        description="Enforce minimum per-file statement+branch coverage from pytest-cov JSON."
    )
    parser.add_argument("json_path", type=Path, help="Path to coverage JSON report")
    parser.add_argument(
        "--min-coverage",
        type=Decimal,
        default=Decimal("90"),
        help="Minimum required coverage percentage per file (default: 90)",
    )
    parser.add_argument(
        "--prefix",
        type=str,
        default="src/vn_invoice_mcp/recon/",
        help="Normalized path prefix to check (default: src/vn_invoice_mcp/recon/)",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="Normalized path suffix to exclude (repeatable, segment-boundary match)",
    )
    args = parser.parse_args(argv)
    return check_per_file_coverage(
        args.json_path,
        min_coverage=args.min_coverage,
        prefix=args.prefix,
        exclude=args.exclude,
    )


if __name__ == "__main__":
    raise SystemExit(main())
