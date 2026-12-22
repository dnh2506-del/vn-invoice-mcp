"""Schema-aware MCP field redactor with secondary regex safety net (Step 2 of pipeline)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from vn_invoice_mcp.core.errors import MESSAGE_REGISTRY
from vn_invoice_mcp.core.text import normalize_text, split_company_name
from vn_invoice_mcp.mcp_server.config import RedactMode
from vn_invoice_mcp.mcp_server.errors import McpErrorCode, McpToolError
from vn_invoice_mcp.mcp_server.field_policy import (
    STANDARD_COLUMN_LABELS,
    FieldClass,
    FieldRule,
    get_field_rule,
)
from vn_invoice_mcp.recon.report_xlsx import shorten_report_paths
from vn_invoice_mcp.shadow.models import SHADOW_MESSAGES

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_MST_BRANCH_RE = re.compile(r"(?<!\d)(\d{2})\d{6}(\d{2})-(\d{3})(?!\d)")
_VN_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|84|0)(?:3|5|7|8|9)\d{8}(?!\d)")
_DIGITS_9_PLUS_RE = re.compile(r"(?<!\d)\d{9,}(?!\d)")
_SHEET_REF_RE = re.compile(r"#([^!#]+)(?=!|$)")
_CELL_REF_RE = re.compile(r"![A-Za-z]{1,4}\d+")
_ROW_HASH_RE = re.compile(r"^row#\d+$")

_EXEMPT_REGEX_CLASSES: frozenset[FieldClass] = frozenset(
    {FieldClass.MONEY, FieldClass.CODE, FieldClass.STATUS, FieldClass.COUNT}
)
_LEGAL_FORM_LABELS: dict[str, str] = {
    "TNHH_MTV": "TNHH MTV",
    "TNHH": "TNHH",
    "CP": "CP",
    "DNTN": "DNTN",
    "HTX": "HTX",
    "HKD": "HKD",
    "VPDD": "VPDD",
    "CN": "CN",
    "CORP": "CORP",
}


def redact_tax_id(raw: str) -> str:
    """Mask MST/CCCD leaving 2 leading and 2 trailing digits on the root (`12******89[-xxx]`)."""
    cleaned = raw.strip()
    if not cleaned:
        return ""
    digits_only = re.sub(r"[^0-9-]", "", cleaned)
    if "-" in digits_only:
        parts = digits_only.split("-", 1)
        root, branch = parts[0], parts[1]
        if len(root) == 10 and len(branch) == 3:
            return f"{root[:2]}******{root[-2:]}-xxx"
    pure = digits_only.replace("-", "")
    if len(pure) == 13:
        return f"{pure[:2]}******{pure[8:10]}-xxx"
    if len(pure) == 10:
        return f"{pure[:2]}******{pure[-2:]}"
    if len(pure) == 12:
        return f"{pure[:2]}********{pure[-2:]}"
    if len(pure) <= 4:
        return "*" * len(pure)
    return f"{pure[:2]}{'*' * (len(pure) - 4)}{pure[-2:]}"


def redact_person_id(raw: str, *, mode: RedactMode) -> str | None:
    """Drop `PERSONID` in `strict`; keep only last 3 digits in `partial`."""
    if mode == "strict":
        return None
    pure = re.sub(r"\D+", "", raw)
    if not pure:
        return ""
    if len(pure) <= 3:
        return "***"
    return f"{'*' * (len(pure) - 3)}{pure[-3:]}"


def redact_name(raw: str, *, mode: RedactMode) -> str:
    """Redact company/person names: legal form + initials in `strict`, masked core in `partial`."""
    text = raw.strip()
    if not text:
        return ""
    parts = split_company_name(text)
    tokens = [tok for tok in parts.core_name.split() if tok]
    if mode == "strict":
        initials = "".join(tok[0].upper() for tok in tokens[:6])
        form = _LEGAL_FORM_LABELS.get(parts.legal_form or "", "")
        if form and initials:
            return f"{form} {initials}."
        if initials:
            return f"{initials}."
        return "[NAME]"

    # partial mode: show legal form + first 2 chars of core tokens.
    masked_tokens = [f"{tok[:2]}***" if len(tok) > 2 else f"{tok[0]}*" for tok in tokens[:6]]
    form = _LEGAL_FORM_LABELS.get(parts.legal_form or "", "")
    body = " ".join(masked_tokens)
    if form and body:
        return f"{form} {body}"
    return body or "[NAME]"


def _sheet_index_label(name: str, sheet_counter: dict[str, int]) -> str:
    idx = sheet_counter.get(name)
    if idx is None:
        idx = len(sheet_counter) + 1
        sheet_counter[name] = idx
    return f"sheet#{idx}"


def redact_sheet_name(name: str, *, mode: RedactMode, sheet_counter: dict[str, int]) -> str:
    """Under `strict`, emit ONLY `sheet#N`; under `partial`, mask the sheet name."""
    if mode == "strict":
        return _sheet_index_label(name, sheet_counter)
    cleaned = name.strip()
    if not cleaned:
        return _sheet_index_label(name, sheet_counter)
    return f"{cleaned[:2]}***" if len(cleaned) > 2 else f"{cleaned[0]}*"


def redact_label(
    label: str,
    *,
    mode: RedactMode,
    col_counter: dict[str, int],
) -> str:
    """Under `strict`, keep ONLY canonical profile YAML labels, else `col#N`."""
    norm = normalize_text(label)
    if norm and norm in STANDARD_COLUMN_LABELS:
        return label
    if mode == "strict":
        idx = col_counter.get(label)
        if idx is None:
            idx = len(col_counter) + 1
            col_counter[label] = idx
        return f"col#{idx}"
    cleaned = label.strip()
    if not cleaned:
        return "col#0"
    return f"{cleaned[:2]}***" if len(cleaned) > 2 else f"{cleaned[0]}*"


def redact_rowref(raw: str, *, mode: RedactMode, row_counter: dict[str, int]) -> str:
    """Convert raw file/sheet/cell refs to `row#N` in `strict`, shortened ref in `partial`."""
    text = raw.strip()
    if not text:
        return ""
    if _ROW_HASH_RE.fullmatch(text):
        return text
    if mode == "strict":
        idx = row_counter.get(text)
        if idx is None:
            idx = len(row_counter) + 1
            row_counter[text] = idx
        return f"row#{idx}"
    shortened = shorten_report_paths(text)
    return apply_regex_safety_net(shortened)


def redact_path(raw: str) -> str:
    """Shorten absolute/UNC/ZIP paths to basename using `recon.report_xlsx` helper."""
    text = raw.strip()
    if not text:
        return ""
    shortened = shorten_report_paths(text)
    if "/" in shortened or "\\" in shortened:
        return Path(shortened.replace("\\", "/")).name
    return shortened


def apply_regex_safety_net(text: str) -> str:
    """Secondary regex guard masking emails, MSTs, phones, and >=9-digit runs."""
    out = _EMAIL_RE.sub("[EMAIL]", text)
    out = _MST_BRANCH_RE.sub(r"\1******\2-xxx", out)
    out = _VN_PHONE_RE.sub("[PHONE]", out)

    def _mask_long_digits(match: re.Match[str]) -> str:
        digits = match.group(0)
        if len(digits) == 10:
            return f"{digits[:2]}******{digits[-2:]}"
        if len(digits) == 12:
            return f"{digits[:2]}********{digits[-2:]}"
        return f"{digits[:2]}***{digits[-2:]}"

    return _DIGITS_9_PLUS_RE.sub(_mask_long_digits, out)


def catalog_reason_for_code(code: str, *, lang: str = "vi") -> str:
    """Return fixed catalog message for a known diagnostic/reason code (never raw file text)."""
    spec = MESSAGE_REGISTRY.get(code)
    if spec is not None:
        return spec.vi if lang == "vi" else spec.en
    shadow_spec = SHADOW_MESSAGES.get(code)
    if shadow_spec is not None:
        return shadow_spec.vi if lang == "vi" else shadow_spec.en
    from vn_invoice_mcp.bank.models import BANK_MESSAGES

    bank_spec = BANK_MESSAGES.get(code)
    if bank_spec is not None:
        return bank_spec.vi if lang == "vi" else bank_spec.en
    from vn_invoice_mcp.cnb.models import CNB_MESSAGES

    cnb_spec = CNB_MESSAGES.get(code)
    if cnb_spec is not None:
        return cnb_spec.vi if lang == "vi" else cnb_spec.en
    from vn_invoice_mcp.exporters.models import EXPORTER_MESSAGES

    exp_spec = EXPORTER_MESSAGES.get(code)
    if exp_spec is not None:
        return exp_spec.vi if lang == "vi" else exp_spec.en
    return f"Diagnostic code: {code}"


def redact_evidence(
    evidence: Any,
    *,
    mode: RedactMode,
    sheet_counter: dict[str, int],
) -> Any:
    """Redact XML XPaths or Excel sheet/cell references inside `evidence`."""
    if isinstance(evidence, Mapping):
        result: dict[str, Any] = {}
        for key, value in evidence.items():
            key_str = str(key)
            if isinstance(value, str):
                result[key_str] = _redact_evidence_str(
                    value, mode=mode, sheet_counter=sheet_counter
                )
            else:
                result[key_str] = value
        return result
    if isinstance(evidence, str):
        return _redact_evidence_str(evidence, mode=mode, sheet_counter=sheet_counter)
    return evidence


def _redact_evidence_str(
    value: str,
    *,
    mode: RedactMode,
    sheet_counter: dict[str, int],
) -> str:
    shortened = shorten_report_paths(value)

    def _replace_sheet(match: re.Match[str]) -> str:
        raw_sheet = match.group(1)
        replaced = redact_sheet_name(raw_sheet, mode=mode, sheet_counter=sheet_counter)
        return f"#{replaced}"

    masked = _SHEET_REF_RE.sub(_replace_sheet, shortened)
    if mode == "strict" and _CELL_REF_RE.search(masked):
        masked = apply_regex_safety_net(masked)
    else:
        masked = apply_regex_safety_net(masked)
    return masked


def _redact_scalar(
    value: Any,
    rule: FieldRule,
    *,
    mode: RedactMode,
    sheet_counter: dict[str, int],
    col_counter: dict[str, int],
    row_counter: dict[str, int],
) -> tuple[bool, Any]:
    """Return `(keep, redacted_value)` for a single leaf value."""
    fclass = rule.field_class

    if value is None:
        if fclass in {FieldClass.CONTACT, FieldClass.ADDRESS, FieldClass.FREETEXT}:
            return False, None
        return True, None

    if fclass in {FieldClass.CONTACT, FieldClass.ADDRESS, FieldClass.FREETEXT}:
        return False, None

    if fclass == FieldClass.MONEY:
        if mode == "strict" and rule.money_scope == "detail":
            return False, None
        return True, value

    if fclass == FieldClass.PERSONID:
        if not isinstance(value, str):
            value = str(value)
        redacted = redact_person_id(value, mode=mode)
        return (redacted is not None), redacted

    if fclass == FieldClass.TAXID:
        return True, redact_tax_id(str(value))

    if fclass == FieldClass.NAME:
        return True, redact_name(str(value), mode=mode)

    if fclass == FieldClass.SHEET_NAME:
        return True, redact_sheet_name(str(value), mode=mode, sheet_counter=sheet_counter)

    if fclass == FieldClass.LABEL:
        return True, redact_label(str(value), mode=mode, col_counter=col_counter)

    if fclass == FieldClass.ROWREF:
        return True, redact_rowref(str(value), mode=mode, row_counter=row_counter)

    if fclass == FieldClass.PATH:
        return True, redact_path(str(value))

    if fclass == FieldClass.EVIDENCE:
        return True, redact_evidence(value, mode=mode, sheet_counter=sheet_counter)

    # CODE, STATUS, COUNT: exempt from regex safety net.
    if isinstance(value, str) and fclass not in _EXEMPT_REGEX_CLASSES:
        return True, apply_regex_safety_net(value)
    return True, value


def _redact_field_value(
    value: Any,
    rule: FieldRule,
    *,
    mode: RedactMode,
    allow_unredacted: bool,
    sheet_counter: dict[str, int],
    col_counter: dict[str, int],
    row_counter: dict[str, int],
) -> tuple[bool, Any]:
    if rule.nested_model is not None:
        if value is None:
            return True, None
        if isinstance(value, Mapping):
            # Support both nested model dict and dict[str, NestedModel] (e.g. unconverted_fx).
            if any(isinstance(v, Mapping) for v in value.values()) and not any(
                get_field_rule(rule.nested_model, k) is not None for k in value
            ):
                nested_map: dict[str, Any] = {}
                for k, v in value.items():
                    if isinstance(v, Mapping):
                        nested_map[str(k)] = redact_model_dict(
                            v,
                            rule.nested_model,
                            mode,
                            allow_unredacted=allow_unredacted,
                            sheet_counter=sheet_counter,
                            col_counter=col_counter,
                            row_counter=row_counter,
                        )
                return True, nested_map
            return True, redact_model_dict(
                value,
                rule.nested_model,
                mode,
                allow_unredacted=allow_unredacted,
                sheet_counter=sheet_counter,
                col_counter=col_counter,
                row_counter=row_counter,
            )
        if isinstance(value, list):
            return True, [
                redact_model_dict(
                    item,
                    rule.nested_model,
                    mode,
                    allow_unredacted=allow_unredacted,
                    sheet_counter=sheet_counter,
                    col_counter=col_counter,
                    row_counter=row_counter,
                )
                for item in value
                if isinstance(item, Mapping)
            ]
        return False, None

    if isinstance(value, list):
        if rule.field_class in {FieldClass.CONTACT, FieldClass.ADDRESS, FieldClass.FREETEXT}:
            return False, None
        if (
            mode == "strict"
            and rule.field_class == FieldClass.MONEY
            and rule.money_scope == "detail"
        ):
            return False, None
        out_list: list[Any] = []
        for item in value:
            keep, redacted_item = _redact_scalar(
                item,
                rule,
                mode=mode,
                sheet_counter=sheet_counter,
                col_counter=col_counter,
                row_counter=row_counter,
            )
            if keep:
                out_list.append(redacted_item)
        return True, out_list

    if isinstance(value, Mapping) and rule.field_class != FieldClass.EVIDENCE:
        if rule.field_class in {FieldClass.CONTACT, FieldClass.ADDRESS, FieldClass.FREETEXT}:
            return False, None
        if (
            mode == "strict"
            and rule.field_class == FieldClass.MONEY
            and rule.money_scope == "detail"
        ):
            return False, None
        return True, dict(value)

    return _redact_scalar(
        value,
        rule,
        mode=mode,
        sheet_counter=sheet_counter,
        col_counter=col_counter,
        row_counter=row_counter,
    )


def redact_model_dict(
    data: Mapping[str, Any],
    model_name: str,
    mode: RedactMode,
    *,
    allow_unredacted: bool = False,
    sheet_counter: dict[str, int] | None = None,
    col_counter: dict[str, int] | None = None,
    row_counter: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Redact a sanitized model dict using `field_policy.MODEL_POLICIES` (fail-closed `DROP`)."""
    if mode == "off":
        if not allow_unredacted:
            raise McpToolError(
                McpErrorCode.E_REDACT_DENIED,
                reason_code="unredacted_not_allowed",
            )
        return dict(data)

    s_cnt = {} if sheet_counter is None else sheet_counter
    c_cnt = {} if col_counter is None else col_counter
    r_cnt = {} if row_counter is None else row_counter

    result: dict[str, Any] = {}
    code_value = str(data.get("code") or data.get("reason_code") or "")

    for key, value in data.items():
        key_str = str(key)
        rule = get_field_rule(model_name, key_str)
        if rule is None:
            # Fail-closed: unregistered fields are DROPPED under strict/partial.
            continue

        # Preserve fixed catalog reason messages for Finding / MatchResult instead of raw text.
        if model_name == "Finding" and key_str in {"message_vi", "message_en"} and code_value:
            lang = "vi" if key_str == "message_vi" else "en"
            result[key_str] = catalog_reason_for_code(code_value, lang=lang)
            continue
        if model_name == "MatchResult" and key_str == "reason_detail" and code_value:
            result[key_str] = catalog_reason_for_code(code_value, lang="vi")
            continue

        keep, redacted = _redact_field_value(
            value,
            rule,
            mode=mode,
            allow_unredacted=allow_unredacted,
            sheet_counter=s_cnt,
            col_counter=c_cnt,
            row_counter=r_cnt,
        )
        if keep:
            result[key_str] = redacted

    return result
