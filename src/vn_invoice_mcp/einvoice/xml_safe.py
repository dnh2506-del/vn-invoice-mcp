"""Hardened XML parsing: blocks XXE, DTD/entities, XInclude, deep nesting and oversize input.

Business/data faults (malformed, hostile, truncated or mis-encoded XML) never raise; they are
returned as structured `Finding` records (`P001`, `P002`, `P007`). The module also hosts the small
namespace-agnostic tree helpers (`local-name()` matching, XPath evidence) shared by the parser and
the signature checker.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, TypeAlias

from lxml import etree

from vn_invoice_mcp.core.errors import build_finding
from vn_invoice_mcp.models.finding import Finding

XmlElement: TypeAlias = Any

DEFAULT_MAX_BYTES = 50 * 1024 * 1024
DEFAULT_MAX_DEPTH = 50

_DTD_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY|ELEMENT|ATTLIST|NOTATION)", re.IGNORECASE)
_XINCLUDE_NS = "www.w3.org/2001/xinclude"
_COMMENT_CDATA_RE = re.compile(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>", re.DOTALL)
_TAG_RE = re.compile(r"<(/?)([^\s<>/!?][^<>]*?)(/?)>", re.DOTALL)
_DECLARED_ENCODING_RE = re.compile(
    rb"^\s*<\?xml[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._:-]+)[\"']", re.IGNORECASE
)
_FALLBACK_ENCODINGS: tuple[str, ...] = ("utf-8", "utf-8-sig", "cp1258")
_PROLOG_ENCODING_RE = re.compile(
    r"^(\s*<\?xml[^>]*?)\s+encoding\s*=\s*([\"'])[^\"']*\2", re.IGNORECASE
)


@dataclass(frozen=True, slots=True)
class XmlLimits:
    """Safety limits applied to every XML document."""

    max_bytes: int = DEFAULT_MAX_BYTES
    max_depth: int = DEFAULT_MAX_DEPTH


@dataclass(frozen=True, slots=True)
class SafeXmlResult:
    """Outcome of a hardened parse: either a root element or blocking findings."""

    root: XmlElement | None
    encoding: str | None
    findings: tuple[Finding, ...]

    @property
    def ok(self) -> bool:
        """True when a root element was produced."""
        return self.root is not None


@dataclass(frozen=True, slots=True)
class DecodeResult:
    """Outcome of byte-to-text decoding."""

    text: str | None
    encoding: str | None
    guessed: bool


def _short(text: str, limit: int = 200) -> str:
    first_line = text.strip().splitlines()[0] if text.strip() else ""
    return first_line[:limit]


def _blocked(source_ref: str, reason: str, **evidence: str) -> Finding:
    return build_finding(
        "P002_XML_SECURITY_BLOCKED",
        evidence={"reason": reason, **evidence},
        source_ref=source_ref,
    )


def _syntax(source_ref: str, reason: str, **evidence: str) -> Finding:
    return build_finding(
        "P001_XML_SYNTAX_ERROR",
        evidence={"reason": reason, **evidence},
        source_ref=source_ref,
    )


def _try_decode(data: bytes, encoding: str) -> str | None:
    try:
        return data.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return None


def decode_xml_bytes(data: bytes) -> DecodeResult:
    """Decode XML bytes using BOM, BOM-less UTF-16 pattern, prolog declaration, then fallbacks."""
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        text = _try_decode(data, "utf-32")
        return DecodeResult(text, "utf-32", False)
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = _try_decode(data, "utf-16")
        return DecodeResult(text, "utf-16", False)
    if data.startswith(codecs.BOM_UTF8):
        text = _try_decode(data, "utf-8-sig")
        return DecodeResult(text, "utf-8-sig", False)
    if data[:4] == b"<\x00?\x00":
        return DecodeResult(_try_decode(data, "utf-16-le"), "utf-16-le", False)
    if data[:4] == b"\x00<\x00?":
        return DecodeResult(_try_decode(data, "utf-16-be"), "utf-16-be", False)

    declared_match = _DECLARED_ENCODING_RE.match(data[:512])
    if declared_match is not None:
        declared = declared_match.group(1).decode("ascii", errors="ignore")
        wide_family = declared.lower().startswith(("utf-16", "utf16", "utf-32", "utf32", "ucs"))
        text = None if wide_family else _try_decode(data, declared)
        if text is not None:
            return DecodeResult(text, declared.lower(), False)
    else:
        text = _try_decode(data, "utf-8")
        if text is not None:
            return DecodeResult(text, "utf-8", False)

    for candidate in _FALLBACK_ENCODINGS:
        text = _try_decode(data, candidate)
        if text is not None:
            return DecodeResult(text, candidate, True)
    return DecodeResult(None, None, True)


def _max_depth(text: str) -> int:
    stripped = _COMMENT_CDATA_RE.sub("", text)
    depth = 0
    deepest = 0
    for match in _TAG_RE.finditer(stripped):
        closing, _name, self_closing = match.group(1), match.group(2), match.group(3)
        if closing:
            depth = max(depth - 1, 0)
        elif not self_closing:
            depth += 1
            deepest = max(deepest, depth)
        else:
            deepest = max(deepest, depth + 1)
    return deepest


def _build_parser() -> Any:
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
        collect_ids=False,
        encoding="utf-8",
    )


def parse_xml_safe(
    data: bytes,
    *,
    source_ref: str = "",
    limits: XmlLimits | None = None,
) -> SafeXmlResult:
    """Parse XML bytes defensively. Never raises on hostile or malformed input."""
    effective = limits if limits is not None else XmlLimits()
    if len(data) > effective.max_bytes:
        finding = _blocked(
            source_ref, "size_limit", size=str(len(data)), limit=str(effective.max_bytes)
        )
        return SafeXmlResult(None, None, (finding,))
    if not data.strip():
        return SafeXmlResult(None, None, (_syntax(source_ref, "empty_document"),))

    decoded = decode_xml_bytes(data)
    if decoded.text is None:
        return SafeXmlResult(None, None, (_syntax(source_ref, "undecodable_bytes"),))
    text = decoded.text.lstrip("\ufeff")
    if "\x00" in text:
        return SafeXmlResult(None, decoded.encoding, (_syntax(source_ref, "null_byte"),))

    findings: list[Finding] = []
    if decoded.guessed:
        findings.append(
            build_finding(
                "P007_ENCODING_GUESSED",
                evidence={"encoding": decoded.encoding or ""},
                source_ref=source_ref,
            )
        )

    if _DTD_RE.search(text):
        findings.append(_blocked(source_ref, "dtd_or_entity_declaration"))
        return SafeXmlResult(None, decoded.encoding, tuple(findings))
    if _XINCLUDE_NS in text.lower():
        findings.append(_blocked(source_ref, "xinclude"))
        return SafeXmlResult(None, decoded.encoding, tuple(findings))
    depth = _max_depth(text)
    if depth > effective.max_depth:
        findings.append(
            _blocked(source_ref, "depth_limit", depth=str(depth), limit=str(effective.max_depth))
        )
        return SafeXmlResult(None, decoded.encoding, tuple(findings))

    try:
        root = etree.fromstring(
            _PROLOG_ENCODING_RE.sub(r"\1", text, count=1).encode("utf-8"), parser=_build_parser()
        )
    except etree.XMLSyntaxError as exc:
        reason = _short(str(exc))
        if "depth" in reason.lower():
            findings.append(_blocked(source_ref, "depth_limit", detail=reason))
        else:
            findings.append(_syntax(source_ref, "xml_syntax", detail=reason))
        return SafeXmlResult(None, decoded.encoding, tuple(findings))
    except (etree.LxmlError, ValueError) as exc:
        findings.append(_syntax(source_ref, "xml_parser_error", detail=_short(str(exc))))
        return SafeXmlResult(None, decoded.encoding, tuple(findings))

    if root is None:
        findings.append(_syntax(source_ref, "no_root"))
        return SafeXmlResult(None, decoded.encoding, tuple(findings))
    return SafeXmlResult(root, decoded.encoding, tuple(findings))


# ----------------------------------------------------------------------------
# Namespace-agnostic tree helpers
# ----------------------------------------------------------------------------


def local_name(element: XmlElement) -> str:
    """Return the element's tag without namespace (`local-name()`)."""
    tag = element.tag
    if not isinstance(tag, str):
        return ""
    return str(etree.QName(tag).localname)


def iter_children(element: XmlElement, name: str) -> Iterator[XmlElement]:
    """Yield direct children whose local name equals `name`."""
    for child in element:
        if local_name(child) == name:
            yield child


def find_all(element: XmlElement, path: str) -> list[XmlElement]:
    """Resolve a `/`-separated local-name path relative to `element` (all matches)."""
    current: list[XmlElement] = [element]
    for step in path.split("/"):
        nxt: list[XmlElement] = []
        for node in current:
            nxt.extend(iter_children(node, step))
        current = nxt
        if not current:
            return []
    return current


def find_first(element: XmlElement, path: str) -> XmlElement | None:
    """Return the first element matching `path`, or None."""
    matches = find_all(element, path)
    return matches[0] if matches else None


def iter_descendants(element: XmlElement, name: str) -> Iterator[XmlElement]:
    """Yield descendants (document order) whose local name equals `name`."""
    for node in element.iter():
        if node is not element and local_name(node) == name:
            yield node


def element_text(element: XmlElement | None) -> str | None:
    """Return stripped text of `element`, or None when missing/blank."""
    if element is None:
        return None
    raw = element.text
    if raw is None:
        return None
    value = str(raw).strip()
    return value or None


def xpath_of(element: XmlElement) -> str:
    """Build a readable, namespace-free XPath (positional index only when siblings repeat)."""
    steps: list[str] = []
    node: XmlElement | None = element
    while node is not None:
        name = local_name(node)
        parent = node.getparent()
        if parent is None:
            steps.append(name)
        else:
            same = [sib for sib in parent if local_name(sib) == name]
            if len(same) > 1:
                steps.append(f"{name}[{same.index(node) + 1}]")
            else:
                steps.append(name)
        node = parent
    return "/" + "/".join(reversed(steps))
