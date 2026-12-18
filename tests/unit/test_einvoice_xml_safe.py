"""Hardened XML parsing: attack fixtures, encodings, limits, tree helpers."""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from vn_invoice_mcp.einvoice.xml_safe import (
    SafeXmlResult,
    XmlLimits,
    decode_xml_bytes,
    element_text,
    find_all,
    find_first,
    iter_children,
    iter_descendants,
    local_name,
    parse_xml_safe,
    xpath_of,
)

BLOCKED = [
    "xxe_file.xml",
    "xxe_http.xml",
    "billion_laughs.xml",
    "quadratic_blowup.xml",
    "parameter_entity.xml",
    "doctype_only.xml",
    "xinclude.xml",
    "deep_nesting.xml",
    "utf16_doctype_xxe.xml",
]
SYNTAX = [
    "truncated.xml",
    "not_xml.xml",
    "blank.xml",
    "undecodable_bytes.xml",
    "null_byte.xml",
    "undefined_entity.xml",
    "mismatched_tags.xml",
]


def _assert_clean(result: SafeXmlResult) -> None:
    assert result.root is None
    assert result.findings
    for finding in result.findings:
        text = " ".join(
            [
                finding.message_vi,
                finding.message_en,
                finding.fix_hint_en,
                *finding.evidence.values(),
            ]
        )
        assert "Traceback" not in text
        assert 'File "' not in text
        assert finding.message_vi
        assert finding.message_en


@pytest.mark.security
@pytest.mark.parametrize("name", BLOCKED)
def test_attack_fixtures_return_p002(attack_dir: Path, name: str) -> None:
    result = parse_xml_safe((attack_dir / name).read_bytes(), source_ref=name)
    _assert_clean(result)
    assert result.findings[-1].code.startswith("P002")
    assert result.findings[-1].source_ref == name
    assert not result.ok


@pytest.mark.security
@pytest.mark.parametrize("name", SYNTAX)
def test_malformed_fixtures_return_p001(attack_dir: Path, name: str) -> None:
    result = parse_xml_safe((attack_dir / name).read_bytes(), source_ref=name)
    _assert_clean(result)
    assert result.findings[-1].code.startswith("P001")


@pytest.mark.security
def test_oversize_file_blocked_without_parsing() -> None:
    payload = b"<a>" + b"x" * 200 + b"</a>"
    result = parse_xml_safe(payload, limits=XmlLimits(max_bytes=100))
    _assert_clean(result)
    assert result.findings[0].code.startswith("P002")
    assert result.findings[0].evidence["reason"] == "size_limit"


@pytest.mark.security
def test_depth_boundary() -> None:
    limits = XmlLimits(max_depth=50)
    ok = "<a>" * 50 + "x" + "</a>" * 50
    too_deep = "<a>" * 51 + "x" + "</a>" * 51
    assert parse_xml_safe(ok.encode(), limits=limits).ok
    blocked = parse_xml_safe(too_deep.encode(), limits=limits)
    assert blocked.findings[0].evidence["reason"] == "depth_limit"


@pytest.mark.security
def test_depth_ignores_comments_cdata_and_selfclosing() -> None:
    doc = "<a><!-- <b><b><b> --><![CDATA[<c><c><c>]]><d/></a>"
    assert parse_xml_safe(doc.encode(), limits=XmlLimits(max_depth=3)).ok


@pytest.mark.security
def test_lxml_depth_error_is_reported_as_p002() -> None:
    doc = "<a>" * 300 + "x" + "</a>" * 300
    result = parse_xml_safe(doc.encode(), limits=XmlLimits(max_depth=10_000))
    _assert_clean(result)
    assert result.findings[0].code.startswith("P002")


@pytest.mark.security
def test_entity_reference_text_is_not_expanded() -> None:
    result = parse_xml_safe(b"<a>&amp;&lt;ok&gt;</a>")
    assert result.root is not None
    assert result.root.text == "&<ok>"


def test_utf8_bom_and_utf16_decode() -> None:
    xml = '<?xml version="1.0" encoding="UTF-8"?><a>Đồng</a>'
    bom8 = codecs.BOM_UTF8 + xml.encode("utf-8")
    le = codecs.BOM_UTF16_LE + xml.replace("UTF-8", "UTF-16").encode("utf-16-le")
    be = codecs.BOM_UTF16_BE + xml.replace("UTF-8", "UTF-16").encode("utf-16-be")
    bomless_le = xml.encode("utf-16-le")
    bomless_be = xml.encode("utf-16-be")
    for data in (bom8, le, be, bomless_le, bomless_be):
        result = parse_xml_safe(data)
        assert result.root is not None, data[:8]
        assert result.root.text == "Đồng"
        assert not result.findings


def test_utf32_bom_decodes() -> None:
    data = codecs.BOM_UTF32_LE + "<a>x</a>".encode("utf-32-le")
    assert decode_xml_bytes(data).encoding == "utf-32"
    assert parse_xml_safe(data).ok


def test_declared_encoding_cp1258_is_not_guessed() -> None:
    data = '<?xml version="1.0" encoding="windows-1258"?><a>Hà Nội</a>'.encode(
        "cp1258", errors="xmlcharrefreplace"
    )
    result = parse_xml_safe(data)
    assert result.root is not None
    assert not result.findings


def test_undeclared_cp1258_is_guessed_with_p007() -> None:
    data = "<a>Công ty</a>".encode("cp1258", errors="xmlcharrefreplace")
    result = parse_xml_safe(data, source_ref="f.xml")
    assert result.root is not None
    assert [f.code for f in result.findings] == ["P007_ENCODING_GUESSED"]


def test_wide_declaration_without_bom_falls_back() -> None:
    data = b'<?xml version="1.0" encoding="UTF-16"?><a>x</a>'
    result = parse_xml_safe(data)
    assert result.root is not None


def test_unknown_declared_encoding_falls_back() -> None:
    data = b'<?xml version="1.0" encoding="no-such-codec"?><a>x</a>'
    result = parse_xml_safe(data)
    assert result.root is not None
    assert result.findings[0].code.startswith("P007")


def test_undecodable_everywhere() -> None:
    assert decode_xml_bytes(b"<a>\x81\x8d</a>").text is None
    assert decode_xml_bytes(codecs.BOM_UTF16_LE + b"\x00").text is None


def test_tree_helpers() -> None:
    result = parse_xml_safe(b'<r xmlns="urn:x"><a><b>1</b><b> 2 </b><c/></a><a><b>3</b></a></r>')
    root = result.root
    assert root is not None
    assert local_name(root) == "r"
    assert len(find_all(root, "a/b")) == 3
    first = find_first(root, "a/b")
    assert element_text(first) == "1"
    assert element_text(find_first(root, "a/c")) is None
    assert element_text(None) is None
    assert find_first(root, "zzz/b") is None
    assert [local_name(x) for x in iter_children(root, "a")] == ["a", "a"]
    assert len(list(iter_descendants(root, "b"))) == 3
    second_b = find_all(root, "a/b")[1]
    assert xpath_of(second_b) == "/r/a[1]/b[2]"
    assert xpath_of(find_first(root, "a/c")) == "/r/a[1]/c"
    assert xpath_of(root) == "/r"
