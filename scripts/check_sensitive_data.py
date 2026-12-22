"""Pre-commit guard preventing real sensitive invoice/financial data from being committed."""

from __future__ import annotations

import re
import sys
import unicodedata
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

TEXT_SCAN_EXTENSIONS = frozenset({".xml", ".csv", ".json", ".yaml", ".yml", ".txt", ".sql"})

MST_WEIGHTS = (31, 29, 23, 19, 17, 13, 7, 5, 3)
MST_PATTERN = re.compile(r"(?<!\d)(\d{10})(?:-\d{3})?(?!\d)")

# Context-gated bank account number (STK) PII rule — kept in exact parity with cli/guards.py.
BANK_ACCOUNT_CONTEXT_RE = re.compile(
    r"(?i)\b(?:stknhang|stk|so[\s_]+tai[\s_]+khoan|số[\s_]+tài[\s_]+khoản|"
    r"account[\s_]+no|account[\s_]+number|bank[\s_]+account|iban)\b"
    r"[ \t\"'`:=\\\-><\/#|,;]{1,8}"
    r"(?:[A-Za-z]{2}\d{2}[ \t.\-]?)?"
    r"(\d(?:[ \t.\-]?\d){7,18})(?!\d)"
)
_STK_SEP_RE = re.compile(r"[ \t.\-]+")

# Context-gated 10-digit BHXH ID PII rule — kept in exact parity with cli/guards.py.
BHXH_CONTEXT_RE = re.compile(
    r"(?i)\b(?:ma[\s_]*so[\s_]*bhxh|ma[\s_]*bhxh|so[\s_]*so[\s_]*bhxh|"
    r"so[\s_]*bhxh|bhxh[\s_]*(?:id|no|number|code)|"
    r"social[\s_]+insurance[\s_]+(?:no|id|number))\b"
    r"[ \t\"'`:=\\\-><\/#|,;]{1,8}"
    r"(\d(?:[ \t.\-]{0,2}\d){9})(?!\d)"
)


def _fold_vi_ascii(text: str) -> str:
    """Fold Vietnamese diacritics to ASCII (stdlib-only) for context-gated PII scanning."""
    nfc = unicodedata.normalize("NFC", text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", nfc)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")


def is_exempt_synthetic_bhxh_id(digits: str) -> bool:
    """Return True if normalized BHXH ID digits carry synthetic `99...` or `0000...` prefix."""
    return digits.startswith("99") or digits.startswith("0000")


def has_real_bhxh_id_pii(text: str) -> bool:
    """Return True if `text` contains a context-gated non-synthetic 10-digit BHXH ID."""
    folded = _fold_vi_ascii(text)
    for match in BHXH_CONTEXT_RE.finditer(folded):
        digits = _STK_SEP_RE.sub("", match.group(1))
        if len(digits) == 10 and digits.isdigit() and not is_exempt_synthetic_bhxh_id(digits):
            return True
    return False


def is_exempt_synthetic_bank_account(digits: str) -> bool:
    """Return True if normalized bank account digits carry synthetic `99...` or `0000...` prefix."""
    return digits.startswith("99") or digits.startswith("0000")


def has_real_bank_account_pii(text: str) -> bool:
    """Return True if `text` contains a context-gated non-synthetic 8-19 digit bank account."""
    nfc = unicodedata.normalize("NFC", text)
    for match in BANK_ACCOUNT_CONTEXT_RE.finditer(nfc):
        digits = _STK_SEP_RE.sub("", match.group(1))
        if (
            8 <= len(digits) <= 19
            and digits.isdigit()
            and not is_exempt_synthetic_bank_account(digits)
        ):
            return True
    return False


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

    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if "__pycache__" in child.parts or not child.is_file():
                continue
            violations.extend(check_file(str(child)))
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

    if suffix in TEXT_SCAN_EXTENSIONS and path.is_file():
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            violations.append(f"{normalized}: cannot read file for sensitive data scan ({exc})")
            return violations

        for match in MST_PATTERN.finditer(content):
            root_mst = match.group(1)
            if is_valid_real_enterprise_mst(root_mst):
                violations.append(
                    f"{normalized}: potential real enterprise MST '{match.group(0)}' detected "
                    "(use synthetic '99...' prefix in fixtures/examples)"
                )
                break

        if has_real_bank_account_pii(content):
            violations.append(
                f"{normalized}: potential real bank account number detected "
                "(use synthetic '99...' or '0000...' prefix)"
            )

        if has_real_bhxh_id_pii(content):
            violations.append(
                f"{normalized}: potential real BHXH social insurance ID detected "
                "(use synthetic '99...' or '0000...' prefix)"
            )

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
