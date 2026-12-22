"""Excel add-in resource loader, idempotent OOXML Ribbon injector, and safe `.xlam` installer."""

from __future__ import annotations

import hashlib
import hmac
import importlib.resources
import os
import secrets
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from lxml import etree

from vn_invoice_mcp.cli.exit_codes import EXIT_INPUT_ERROR, EXIT_USAGE
from vn_invoice_mcp.ui.job_protocol import JobProtocolError, _assert_not_reparse_or_symlink

ADDIN_BAS_FILENAME = "VnInvRibbon.bas"
ADDIN_CUSTOM_UI_FILENAME = "customUI14.xml"
ADDIN_RESOURCE_FILENAMES: tuple[str, ...] = (ADDIN_BAS_FILENAME, ADDIN_CUSTOM_UI_FILENAME)
ADDIN_INSTALL_FILENAME = "vninv-addin.xlam"

_CUSTOM_UI_PART = "customUI/customUI14.xml"
_CUSTOM_UI_PARTNAME = "/customUI/customUI14.xml"
_CUSTOM_UI_REL_ID = "rIdVnInvCustomUI14"
_CUSTOM_UI_REL_TYPE = "http://schemas.microsoft.com/office/2007/relationships/ui/extensibility"
_RELS_PART = "_rels/.rels"
_CONTENT_TYPES_PART = "[Content_Types].xml"
_VBA_PROJECT_PART = "xl/vbaProject.bin"

_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_HEX_CHARS = frozenset("0123456789abcdef")


@dataclass(frozen=True, slots=True)
class AddinInstallResult:
    """Outcome of installing a validated `.xlam` Excel add-in."""

    installed_path: Path
    sha256: str
    motw_removed: bool


def _safe_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def get_addin_resource_bytes(filename: str) -> bytes:
    """Load packaged add-in asset as raw bytes (preserving CRLF on `.bas` across all OSes)."""
    if filename not in ADDIN_RESOURCE_FILENAMES:
        raise JobProtocolError(
            EXIT_USAGE,
            f"Tài nguyên add-in không nằm trong allowlist: '{filename}'.",
        )
    pkg_addin = importlib.resources.files("vn_invoice_mcp").joinpath("addin", filename)
    if pkg_addin.is_file():
        return pkg_addin.read_bytes()

    repo_file = Path(__file__).resolve().parents[3] / "addin" / filename
    if repo_file.is_file():
        return repo_file.read_bytes()

    raise JobProtocolError(
        EXIT_INPUT_ERROR,
        f"Không tìm thấy tài nguyên add-in '{filename}'.",
    )


def get_addin_resource_text(filename: str) -> str:
    """Load packaged add-in asset decoded as UTF-8."""
    return get_addin_resource_bytes(filename).decode("utf-8")


def export_addin_sources(out_dir: Path) -> tuple[Path, ...]:
    """Export `VnInvRibbon.bas` (raw CRLF bytes) and `customUI14.xml` to `out_dir`."""
    _assert_not_reparse_or_symlink(out_dir, check_parent=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename in ADDIN_RESOURCE_FILENAMES:
        target = out_dir / filename
        _assert_not_reparse_or_symlink(target, check_parent=False)
        target.write_bytes(get_addin_resource_bytes(filename))
        written.append(target)
    return tuple(written)


def _update_rels_xml(raw_rels: bytes) -> bytes:
    root = etree.fromstring(raw_rels, parser=_safe_xml_parser())
    rel_tag = f"{{{_RELS_NS}}}Relationship"
    existing = None
    for elem in root.findall(rel_tag):
        if elem.get("Target") == _CUSTOM_UI_PART or elem.get("Id") == _CUSTOM_UI_REL_ID:
            existing = elem
            break
    if existing is not None:
        existing.set("Id", _CUSTOM_UI_REL_ID)
        existing.set("Type", _CUSTOM_UI_REL_TYPE)
        existing.set("Target", _CUSTOM_UI_PART)
    else:
        rel_elem = etree.SubElement(root, rel_tag)
        rel_elem.set("Id", _CUSTOM_UI_REL_ID)
        rel_elem.set("Type", _CUSTOM_UI_REL_TYPE)
        rel_elem.set("Target", _CUSTOM_UI_PART)
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True))


def _update_content_types_xml(raw_ct: bytes) -> bytes:
    root = etree.fromstring(raw_ct, parser=_safe_xml_parser())
    default_tag = f"{{{_CONTENT_TYPES_NS}}}Default"
    override_tag = f"{{{_CONTENT_TYPES_NS}}}Override"
    has_xml_default = any(
        (elem.get("Extension") or "").lower() == "xml" for elem in root.findall(default_tag)
    )
    has_override = any(
        elem.get("PartName") == _CUSTOM_UI_PARTNAME for elem in root.findall(override_tag)
    )
    if not has_xml_default and not has_override:
        ov_elem = etree.SubElement(root, override_tag)
        ov_elem.set("PartName", _CUSTOM_UI_PARTNAME)
        ov_elem.set("ContentType", "application/xml")
    return bytes(etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True))


def inject_ribbon_custom_ui(
    xlam_in: Path,
    xlam_out: Path,
    custom_ui_xml: str | None = None,
) -> Path:
    """Idempotently inject `customUI/customUI14.xml` into an `.xlam`, keeping `vbaProject.bin`."""
    _assert_not_reparse_or_symlink(xlam_in, check_parent=True)
    _assert_not_reparse_or_symlink(xlam_out, check_parent=True)
    if not xlam_in.is_file():
        raise JobProtocolError(EXIT_INPUT_ERROR, "Không tìm thấy file .xlam đầu vào.")

    ui_bytes = (
        custom_ui_xml.encode("utf-8")
        if custom_ui_xml is not None
        else get_addin_resource_bytes(ADDIN_CUSTOM_UI_FILENAME)
    )
    try:
        etree.fromstring(ui_bytes, parser=_safe_xml_parser())
    except etree.XMLSyntaxError as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Nội dung customUI14.xml không phải XML hợp lệ.",
        ) from exc

    try:
        with zipfile.ZipFile(xlam_in, "r") as src_zip:
            names = src_zip.namelist()
            if _RELS_PART not in names or _CONTENT_TYPES_PART not in names:
                raise JobProtocolError(
                    EXIT_INPUT_ERROR,
                    "File .xlam thiếu _rels/.rels hoặc [Content_Types].xml.",
                )
            entries: list[tuple[zipfile.ZipInfo, bytes]] = [
                (info, src_zip.read(info.filename))
                for info in src_zip.infolist()
                if info.filename != _CUSTOM_UI_PART
            ]
    except zipfile.BadZipFile as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "File .xlam đầu vào không phải gói ZIP OOXML hợp lệ.",
        ) from exc

    xlam_out.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = xlam_out.with_name(f".{xlam_out.name}.{secrets.token_hex(6)}.tmp")
    _assert_not_reparse_or_symlink(tmp_path, check_parent=False)
    replaced = False
    try:
        with zipfile.ZipFile(tmp_path, "w") as dst_zip:
            for info, data in entries:
                if info.filename == _RELS_PART:
                    payload = _update_rels_xml(data)
                elif info.filename == _CONTENT_TYPES_PART:
                    payload = _update_content_types_xml(data)
                else:
                    payload = data
                dst_zip.writestr(info, payload)
            dst_zip.writestr(_CUSTOM_UI_PART, ui_bytes)
        os.replace(tmp_path, xlam_out)
        replaced = True
    except etree.XMLSyntaxError as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "XML bên trong gói .xlam không hợp lệ.",
        ) from exc
    finally:
        if not replaced and tmp_path.exists():
            tmp_path.unlink()
    return xlam_out


def remove_motw_ads(
    target_path: Path,
    unlink_fn: Callable[[str], None] = os.unlink,
) -> bool:
    """Best-effort removal of NTFS `Zone.Identifier` Mark-of-the-Web alternate data stream."""
    try:
        unlink_fn(f"{target_path}:Zone.Identifier")
    except FileNotFoundError:
        return False
    except OSError:
        return False
    return True


def compute_file_sha256(path: Path) -> str:
    """Return lowercase hexadecimal SHA-256 digest of `path`."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_addin_dest_dir(dest_dir: Path | None) -> Path:
    if dest_dir is not None:
        return dest_dir
    appdata = os.environ.get("APPDATA", "").strip()
    if not appdata:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "Không tìm thấy biến môi trường APPDATA để cài đặt Excel Add-in.",
        )
    return Path(appdata) / "Microsoft" / "Excel" / "AddIns"


def install_excel_addin(
    from_file: Path,
    *,
    expected_sha256: str | None = None,
    dest_dir: Path | None = None,
    unlink_fn: Callable[[str], None] = os.unlink,
) -> AddinInstallResult:
    """Validate `.xlam` + optional SHA-256, copy atomically to AddIns dir, and clear MotW."""
    _assert_not_reparse_or_symlink(from_file, check_parent=True)
    if not from_file.is_file():
        raise JobProtocolError(EXIT_INPUT_ERROR, "Không tìm thấy file .xlam cần cài đặt.")
    if from_file.suffix.lower() != ".xlam":
        raise JobProtocolError(EXIT_USAGE, "File cài đặt Excel Add-in bắt buộc có đuôi .xlam.")

    try:
        with zipfile.ZipFile(from_file, "r") as zf:
            if _VBA_PROJECT_PART not in zf.namelist():
                raise JobProtocolError(
                    EXIT_INPUT_ERROR,
                    "File .xlam không hợp lệ vì thiếu xl/vbaProject.bin.",
                )
    except zipfile.BadZipFile as exc:
        raise JobProtocolError(
            EXIT_INPUT_ERROR,
            "File .xlam không phải gói ZIP OOXML hợp lệ.",
        ) from exc

    actual_sha = compute_file_sha256(from_file)
    if expected_sha256 is not None:
        norm_expected = expected_sha256.strip().lower()
        if len(norm_expected) != 64 or not all(ch in _HEX_CHARS for ch in norm_expected):
            raise JobProtocolError(EXIT_USAGE, "Mã SHA-256 mong đợi phải gồm 64 ký tự hex.")
        if not hmac.compare_digest(actual_sha, norm_expected):
            raise JobProtocolError(
                EXIT_INPUT_ERROR,
                "Mã SHA-256 của file .xlam không khớp giá trị mong đợi.",
            )

    target_dir = _resolve_addin_dest_dir(dest_dir)
    _assert_not_reparse_or_symlink(target_dir, check_parent=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    installed_path = target_dir / ADDIN_INSTALL_FILENAME
    _assert_not_reparse_or_symlink(installed_path, check_parent=False)
    tmp_path = installed_path.with_name(f".{installed_path.name}.{secrets.token_hex(6)}.tmp")
    _assert_not_reparse_or_symlink(tmp_path, check_parent=False)

    replaced = False
    try:
        tmp_path.write_bytes(from_file.read_bytes())
        os.replace(tmp_path, installed_path)
        replaced = True
    finally:
        if not replaced and tmp_path.exists():
            tmp_path.unlink()

    motw_removed = remove_motw_ads(installed_path, unlink_fn=unlink_fn)
    return AddinInstallResult(
        installed_path=installed_path,
        sha256=actual_sha,
        motw_removed=motw_removed,
    )


__all__ = [
    "ADDIN_BAS_FILENAME",
    "ADDIN_CUSTOM_UI_FILENAME",
    "ADDIN_INSTALL_FILENAME",
    "ADDIN_RESOURCE_FILENAMES",
    "AddinInstallResult",
    "compute_file_sha256",
    "export_addin_sources",
    "get_addin_resource_bytes",
    "get_addin_resource_text",
    "inject_ribbon_custom_ui",
    "install_excel_addin",
    "remove_motw_ads",
]
