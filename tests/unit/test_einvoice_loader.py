"""Loader unit & security tests: directories, globs, ZIP bombs, zip-slip, workers, vendors."""

from __future__ import annotations

import io
import shutil
import zipfile
from pathlib import Path

import pytest

from vn_invoice_mcp.einvoice import (
    LoadOptions,
    XmlLimits,
    ZipLimits,
    detect_vendor,
    load_invoices,
)
from vn_invoice_mcp.einvoice.loader import _unsafe_member_name


def _make_zip_bytes(entries: dict[str, bytes], *, compress: int = zipfile.ZIP_DEFLATED) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.mark.unit
def test_load_single_file_and_all_valid_fixtures(valid_dir: Path) -> None:
    single = valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"
    report_one = load_invoices([single])
    assert len(report_one.invoices) == 1
    assert report_one.xml_files == 1
    assert report_one.files_seen == 1
    assert report_one.skipped_non_xml == 0
    assert report_one.failed_files == ()
    assert report_one.findings == ()

    report_all = load_invoices([valid_dir])
    # 15 files, fixture 09 contains 2 invoices => 16 invoices total
    assert report_all.xml_files == 15
    assert len(report_all.invoices) == 16
    assert report_all.failed_files == ()
    assert report_all.skipped_non_xml == 0
    files_order = [inv.file for inv in report_all.invoices]
    assert files_order == sorted(files_order)


@pytest.mark.unit
def test_directory_recursive_vs_non_recursive_and_skip_non_xml(
    valid_dir: Path, tmp_path: Path
) -> None:
    src1 = valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"
    src2 = valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml"
    sub = tmp_path / "nested"
    sub.mkdir()
    shutil.copy2(src1, tmp_path / "a.xml")
    shutil.copy2(src2, sub / "b.xml")
    (tmp_path / "invoice.pdf").write_bytes(b"%PDF-1.4\n")
    (sub / "preview.html").write_text("<html></html>", encoding="utf-8")

    rec = load_invoices([tmp_path], LoadOptions(recursive=True))
    assert rec.xml_files == 2
    assert len(rec.invoices) == 2
    assert rec.skipped_non_xml == 2
    assert rec.files_seen == 4
    l001 = [f for f in rec.findings if f.code == "L001_SKIPPED_NON_XML"]
    assert len(l001) == 1
    assert l001[0].evidence["count"] == "2"
    assert "2" in l001[0].message_vi
    assert "2" in l001[0].message_en

    non_rec = load_invoices([tmp_path], LoadOptions(recursive=False))
    assert non_rec.xml_files == 1
    assert len(non_rec.invoices) == 1
    assert non_rec.skipped_non_xml == 1
    assert non_rec.files_seen == 2


@pytest.mark.unit
def test_glob_inputs_and_deduplication(valid_dir: Path) -> None:
    pattern = str(valid_dir / "0[1-3]_*.xml")
    report = load_invoices([pattern, valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"])
    assert report.xml_files == 3
    assert len(report.invoices) == 3
    assert [inv.number for inv in report.invoices] == ["1", "25", "102"]


@pytest.mark.unit
def test_missing_file_and_io_error_are_fail_soft(
    valid_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "does_not_exist.xml"
    valid_copy = tmp_path / "good.xml"
    shutil.copy2(valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml", valid_copy)

    report = load_invoices([missing, valid_copy])
    assert len(report.invoices) == 1
    assert len(report.failed_files) == 1
    p009 = [f for f in report.findings if f.code == "P009_FILE_READ_ERROR"]
    assert len(p009) == 1
    assert p009[0].evidence["reason"] == "not_found"

    # Simulate PermissionError while reading an existing file
    original_read_bytes = Path.read_bytes

    def _boom(self: Path) -> bytes:
        if self.name == "locked.xml":
            raise PermissionError("file locked by Excel")
        return original_read_bytes(self)

    locked = tmp_path / "locked.xml"
    locked.write_bytes(b"<HDon/>")
    monkeypatch.setattr(Path, "read_bytes", _boom)

    report_locked = load_invoices([locked, valid_copy])
    assert len(report_locked.invoices) == 1
    assert any(
        f.code == "P009_FILE_READ_ERROR" and f.evidence.get("detail") == "PermissionError"
        for f in report_locked.findings
    )


@pytest.mark.security
def test_oversize_disk_xml_blocked_as_p002(valid_dir: Path) -> None:
    sample = valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"
    report = load_invoices([sample], LoadOptions(xml_limits=XmlLimits(max_bytes=100)))
    assert report.invoices == ()
    assert len(report.failed_files) == 1
    assert report.findings[0].code == "P002_XML_SECURITY_BLOCKED"
    assert report.findings[0].evidence["reason"] == "size_limit"


@pytest.mark.unit
def test_zip_flat_and_nested_one_level_and_non_xml_skipped(valid_dir: Path, tmp_path: Path) -> None:
    xml_a = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()
    xml_b = (valid_dir / "03_misa_2_1_1_xades_ktpvdc_mix.xml").read_bytes()
    inner_zip = _make_zip_bytes({"sub/b.xml": xml_b, "sub/readme.pdf": b"%PDF"})
    outer_path = tmp_path / "batch.zip"
    outer_path.write_bytes(
        _make_zip_bytes(
            {
                "a.xml": xml_a,
                "inner.zip": inner_zip,
                "companion.html": b"<p>hi</p>",
            }
        )
    )

    report = load_invoices([outer_path])
    assert len(report.invoices) == 2
    assert report.xml_files == 2
    assert report.skipped_non_xml == 2
    assert report.files_seen >= report.xml_files + report.skipped_non_xml
    assert report.failed_files == ()
    assert [inv.file.split("!/", 1)[1] for inv in report.invoices] == [
        "a.xml",
        "inner.zip!/sub/b.xml",
    ]


@pytest.mark.security
def test_zip_nested_depth_limit_blocks_level_two(valid_dir: Path, tmp_path: Path) -> None:
    xml_a = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()
    lvl2 = _make_zip_bytes({"deep.xml": xml_a})
    lvl1 = _make_zip_bytes({"lvl2.zip": lvl2})
    outer = tmp_path / "nested_too_deep.zip"
    outer.write_bytes(_make_zip_bytes({"lvl1.zip": lvl1, "top.xml": xml_a}))

    report = load_invoices([outer])
    assert len(report.invoices) == 1
    assert any(
        f.code == "P008_ZIP_SECURITY_BLOCKED" and f.evidence.get("reason") == "nested_depth"
        for f in report.findings
    )


@pytest.mark.security
@pytest.mark.parametrize(
    "bad_name",
    [
        "../evil.xml",
        "sub/../../evil.xml",
        "..\\evil.xml",
        "/etc/passwd.xml",
        "C:/Windows/evil.xml",
    ],
)
def test_zip_slip_and_unsafe_paths_blocked(valid_dir: Path, tmp_path: Path, bad_name: str) -> None:
    xml_a = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()
    zpath = tmp_path / "slip.zip"
    zpath.write_bytes(_make_zip_bytes({bad_name: xml_a, "safe.xml": xml_a}))

    report = load_invoices([zpath])
    assert len(report.invoices) == 1
    assert report.invoices[0].file.endswith("!/safe.xml")
    p008 = [f for f in report.findings if f.code == "P008_ZIP_SECURITY_BLOCKED"]
    assert len(p008) == 1
    assert p008[0].evidence["reason"] == "path_traversal_or_absolute"


@pytest.mark.security
def test_unsafe_member_name_rejects_null_byte() -> None:
    # ZipInfo strips NUL bytes on write; verify the predicate directly for crafted archives.
    assert _unsafe_member_name("a\x00b.xml") is True
    assert _unsafe_member_name("valid/invoice.xml") is False


@pytest.mark.security
def test_zip_bomb_compression_ratio_blocked(tmp_path: Path) -> None:
    # 200 KiB of zeros compresses to ~250 bytes => ratio ~800 > 100
    bomb = tmp_path / "ratio_bomb.zip"
    bomb.write_bytes(_make_zip_bytes({"bomb.xml": b"0" * (200 * 1024)}))

    report = load_invoices([bomb])
    assert report.invoices == ()
    assert len(report.failed_files) == 1
    assert report.findings[0].code == "P008_ZIP_SECURITY_BLOCKED"
    assert report.findings[0].evidence["reason"] == "compression_ratio"


@pytest.mark.security
def test_zip_total_size_and_file_count_and_member_size_limits(
    valid_dir: Path, tmp_path: Path
) -> None:
    xml_a = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()

    # max_files limit
    many_zip = tmp_path / "many.zip"
    many_zip.write_bytes(_make_zip_bytes({f"{i:02d}.xml": xml_a for i in range(5)}))
    rep_files = load_invoices([many_zip], LoadOptions(zip_limits=ZipLimits(max_files=2)))
    assert len(rep_files.invoices) == 2
    assert any(
        f.code == "P008_ZIP_SECURITY_BLOCKED" and f.evidence.get("reason") == "too_many_files"
        for f in rep_files.findings
    )

    # max_member_bytes limit
    rep_member = load_invoices(
        [many_zip], LoadOptions(zip_limits=ZipLimits(max_member_bytes=200, max_total_bytes=100_000))
    )
    assert rep_member.invoices == ()
    assert all(f.code == "P002_XML_SECURITY_BLOCKED" for f in rep_member.findings)

    # max_total_bytes limit: zip file fits under total_cap, 1 XML fits, 2 expanded XMLs exceed it
    two_zip = tmp_path / "two.zip"
    two_zip.write_bytes(_make_zip_bytes({"01.xml": xml_a, "02.xml": xml_a}))
    total_cap = max(two_zip.stat().st_size, len(xml_a)) + 200
    assert two_zip.stat().st_size < total_cap < 2 * len(xml_a)
    rep_total = load_invoices(
        [two_zip], LoadOptions(zip_limits=ZipLimits(max_total_bytes=total_cap))
    )
    assert len(rep_total.invoices) == 1
    assert any(
        f.code == "P008_ZIP_SECURITY_BLOCKED" and f.evidence.get("reason") == "total_size"
        for f in rep_total.findings
    )


@pytest.mark.security
def test_corrupt_zip_and_corrupt_member_and_batch_isolation(
    valid_dir: Path, attack_dir: Path, tmp_path: Path
) -> None:
    # 1. Corrupt ZIP file
    bad_zip = tmp_path / "01_corrupt.zip"
    bad_zip.write_bytes(b"PK\x03\x04not a valid zip payload")

    # 2. Zip bomb hitting max_files must NOT poison subsequent valid zip in same folder
    xml_a = (valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml").read_bytes()
    bomb_zip = tmp_path / "02_bomb.zip"
    bomb_zip.write_bytes(_make_zip_bytes({f"{i}.xml": xml_a for i in range(4)}))

    # 3. Valid zip after the bomb
    good_zip = tmp_path / "03_good.zip"
    good_zip.write_bytes(_make_zip_bytes({"ok.xml": xml_a}))

    # 4. Attack XML in same batch
    shutil.copy2(attack_dir / "xxe_file.xml", tmp_path / "04_xxe.xml")

    # 5. Zip with CRC-corrupted member
    crc_bytes = bytearray(_make_zip_bytes({"badcrc.xml": xml_a}))
    # Flip a byte inside the compressed stream (between local header and central dir)
    crc_bytes[45] ^= 0xFF
    crc_zip = tmp_path / "05_badcrc.zip"
    crc_zip.write_bytes(bytes(crc_bytes))

    report = load_invoices([tmp_path], LoadOptions(zip_limits=ZipLimits(max_files=2)))
    # 2 from bomb_zip before halt + 1 from good_zip = 3 valid invoices
    assert len(report.invoices) == 3
    codes = {f.code for f in report.findings}
    assert "P009_FILE_READ_ERROR" in codes
    assert "P008_ZIP_SECURITY_BLOCKED" in codes
    assert "P002_XML_SECURITY_BLOCKED" in codes


@pytest.mark.unit
def test_parallel_workers_preserve_order_and_determinism(valid_dir: Path) -> None:
    serial = load_invoices([valid_dir], LoadOptions(workers=1))
    parallel = load_invoices([valid_dir], LoadOptions(workers=2))

    assert len(serial.invoices) == len(parallel.invoices) == 16
    assert [inv.model_dump_json() for inv in serial.invoices] == [
        inv.model_dump_json() for inv in parallel.invoices
    ]


@pytest.mark.unit
def test_loader_propagates_verify_signature(valid_dir: Path) -> None:
    sample = valid_dir / "01_viettel_sinvoice_2_1_0_xmldsig_original.xml"
    report = load_invoices([sample], LoadOptions(verify_signature=True))
    assert len(report.invoices) == 1
    # Synthetic fixture has placeholder base64 cert, so crypto_verified is False (when crypto
    # extra installed) or None (with C001 when missing); either way verification ran.
    inv = report.invoices[0]
    assert inv.signature.structurally_valid is True
    assert any(f.code.startswith("C00") for f in inv.parse_issues)


@pytest.mark.unit
def test_vendor_detection_all_flavors_and_ambiguity() -> None:
    assert detect_vendor([]) is None
    assert detect_vendor(["", "unrecognized software"]) is None
    assert detect_vendor(["Viettel SInvoice"]) == "viettel_sinvoice"
    assert detect_vendor(["VNPT-Invoice"]) == "vnpt"
    assert detect_vendor(["MISA meInvoice"]) == "misa_meinvoice"
    assert detect_vendor(["BKAV eHoadon"]) == "bkav"
    assert detect_vendor(["FPT.eInvoice"]) == "fpt"
    # Ambiguous signal mentioning two vendors => None
    assert detect_vendor(["Viettel", "VNPT"]) is None
