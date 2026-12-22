"""Pre-commit guard preventing real sensitive invoice/financial data from being committed."""

from __future__ import annotations

import re
import sys
from pathlib import Path

FORBIDDEN_EXTENSIONS = frozenset(
    {
        ".db",
        ".sqlite",
        ".sqlite3",
        ".duckdb",
        ".parquet",
        ".csv",
        ".xlsx",
        ".xls",
        ".xlsm",
        ".xml",
    }
)

ALLOWED_DATA_PREFIXES = (
    "tests/fixtures/synthetic/",
    "tests/fixtures/real_sanitized/",
    "examples/shadow_demo/",
)

ALLOWED_ASSET_PATHS = frozenset({"addin/customUI14.xml"})

FORBIDDEN_DIR_PREFIXES = (
    "real_data/",
    "browser_profile/",
)

FORBIDDEN_FILENAMES = frozenset({".env", "profile.json"})

TEXT_SCAN_EXTENSIONS = frozenset({".xml", ".csv", ".json"})

MST_WEIGHTS = (31, 29, 23, 19, 17, 13, 7, 5, 3)
MST_PATTERN = re.compile(r"(?<!\d)(\d{10})(?:-\d{3})?(?!\d)")


def is_valid_real_enterprise_mst(candidate: str) -> bool:
    """Return True if candidate is a checksum-valid non-synthetic 10-digit MST."""
    if len(candidate) != 10 or not candidate.isdigit():
        return False
    if candidate.startswith("99"):
        return False
    digits = [int(ch) for ch in candidate]
    total = sum(digits[i] * MST_WEIGHTS[i] for i in range(9))
    remainder = total % 11
    if remainder == 10:
        return False
    expected_check = 10 - remainder
    return digits[9] == expected_check


def check_file(path_str: str) -> list[str]:
    """Return a list of policy violation messages for a single staged file path."""
    normalized = path_str.replace("\\", "/").lstrip("./")
    path = Path(path_str)
    name = path.name
    suffix = path.suffix.lower()
    violations: list[str] = []

    if name in FORBIDDEN_FILENAMES or name.startswith(".env."):
        violations.append(f"{normalized}: forbidden sensitive file name '{name}'")
        return violations

    if any(normalized.startswith(prefix) for prefix in FORBIDDEN_DIR_PREFIXES):
        violations.append(f"{normalized}: files under sensitive directory are not allowed")
        return violations

    if normalized in ALLOWED_ASSET_PATHS:
        return violations

    is_allowed_data_path = any(normalized.startswith(prefix) for prefix in ALLOWED_DATA_PREFIXES)
    if suffix in FORBIDDEN_EXTENSIONS and not is_allowed_data_path:
        violations.append(
            f"{normalized}: raw data extension '{suffix}' is blocked outside "
            "tests/fixtures/synthetic/, tests/fixtures/real_sanitized/, or examples/shadow_demo/"
        )
        return violations

    if is_allowed_data_path and suffix in TEXT_SCAN_EXTENSIONS and path.is_file():
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            violations.append(f"{normalized}: cannot read file for MST scan ({exc})")
            return violations

        for match in MST_PATTERN.finditer(content):
            root_mst = match.group(1)
            if is_valid_real_enterprise_mst(root_mst):
                violations.append(
                    f"{normalized}: potential real enterprise MST '{match.group(0)}' detected "
                    "(use synthetic '99...' prefix in fixtures/examples)"
                )
                break

    return violations


def main(argv: list[str] | None = None) -> int:
    """Validate staged file paths passed as arguments. Return 0 if clean, 1 otherwise."""
    paths = sys.argv[1:] if argv is None else argv
    all_violations: list[str] = []
    for path_str in paths:
        all_violations.extend(check_file(path_str))

    if all_violations:
        for item in all_violations:
            sys.stderr.write(f"[sensitive-data-guard] {item}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
