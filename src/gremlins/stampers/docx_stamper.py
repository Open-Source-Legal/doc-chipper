"""DOCX stamper: a custom XML part plus a custom document property.

- **Custom XML part** ``customXml/gremlinsStamp.xml``, related from the main
  document part, with its ``itemProps`` part. Word keeps custom XML parts when
  it re-saves a file.
- **Custom property** ``GremlinsStamp`` in ``docProps/custom.xml`` (created,
  or merged into the existing one). It shows under File > Properties. Word
  may cut values longer than 255 characters there, so :meth:`read` prefers
  the custom XML part.

The main document part (``word/document.xml``) and every other existing part
keep their exact content. Only the package's relationship, content-type and
custom-property parts gain entries. New zip members carry a fixed timestamp,
so the output is deterministic. Visible marks are not supported: in DOCX any
visible mark sits in the text flow.
"""

from __future__ import annotations

import logging
import posixpath
import re
import zipfile
from io import BytesIO
from typing import Any, Optional
from xml.sax.saxutils import escape, unescape

from gremlins.core.stamper import STAMP_KEY, STAMP_NAMESPACE, BaseStamper, DocumentStampError

logger = logging.getLogger(__name__)

ITEM_PART = "customXml/gremlinsStamp.xml"
ITEM_PROPS_PART = "customXml/gremlinsStampProps.xml"
ITEM_RELS_PART = "customXml/_rels/gremlinsStamp.xml.rels"
CUSTOM_PROPS_PART = "docProps/custom.xml"
# Fixed so the output is deterministic; the item is found by its part name.
ITEM_ID = "{6F1D4C1E-0B8A-4E55-9A51-5A0E6C9D2B7E}"
REL_ID = "rIdGremlinsStamp"
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)

_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_REL_TYPES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_OFFICE_DOCUMENT = f"{_REL_TYPES}/officeDocument"
_CUSTOM_PROPERTIES = f"{_REL_TYPES}/custom-properties"
_PROPS_FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
_CUSTOM_PROPS_TYPE = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
_ITEM_PROPS_TYPE = "application/vnd.openxmlformats-officedocument.customXmlProperties+xml"

_ITEM_RE = re.compile(r"<gremlins:stamp[^>]*>(.*?)</gremlins:stamp>", re.DOTALL)
_PROPERTY_RE = re.compile(
    r'<property\b[^>]*\bname="' + STAMP_KEY + r'"[^>]*>(.*?)</property>', re.DOTALL
)
_LPWSTR_RE = re.compile(r"<vt:lpwstr>(.*?)</vt:lpwstr>", re.DOTALL)
_PID_RE = re.compile(r'\bpid="(\d+)"')
_REL_RE = re.compile(r"<Relationship\b[^>]*/>")


def _attr(tag: str, name: str) -> Optional[str]:
    match = re.search(r"\b" + name + r'="([^"]*)"', tag)
    return unescape(match.group(1)) if match else None


def _insert_before(xml: str, closing_tag: str, snippet: str) -> str:
    head, found, tail = xml.rpartition(closing_tag)
    if not found:
        raise DocumentStampError(
            f"Malformed package part: no {closing_tag}", is_transient=False, code="corrupt"
        )
    return f"{head}{snippet}{closing_tag}{tail}"


def _rels_path(part: str) -> str:
    directory, name = posixpath.split(part)
    return posixpath.join(directory, "_rels", f"{name}.rels")


def _target_of(rels_xml: str, rel_type: str, source: str) -> Optional[str]:
    """Part name of the first relationship of ``rel_type`` in a rels part."""
    for tag in _REL_RE.findall(rels_xml):
        if _attr(tag, "Type") == rel_type and _attr(tag, "TargetMode") != "External":
            target = _attr(tag, "Target") or ""
            if target.startswith("/"):
                return target.lstrip("/")
            return posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
    return None


class DocxStamper(BaseStamper):
    """Embed a stamp token in a DOCX's custom XML part and custom properties."""

    title = "DOCX Stamper"
    description = (
        "Embeds a caller's token in a DOCX as a custom XML part and a custom document "
        "property. The document body and every existing part keep their content."
    )
    author = "Gremlins"
    supported_mime_types = [
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ]

    def _open(self, data: bytes) -> zipfile.ZipFile:
        try:
            return zipfile.ZipFile(BytesIO(data))
        except zipfile.BadZipFile as e:
            raise DocumentStampError(
                f"Not a DOCX package: {e}", is_transient=False, code="corrupt"
            ) from e

    def _read_impl(self, document) -> Optional[str]:
        with self._open(bytes(document.data)) as package:
            names = set(package.namelist())
            if ITEM_PART in names:
                match = _ITEM_RE.search(package.read(ITEM_PART).decode("utf-8", "replace"))
                if match:
                    return unescape(match.group(1))
            rels = package.read("_rels/.rels").decode("utf-8") if "_rels/.rels" in names else ""
            custom = _target_of(rels, _CUSTOM_PROPERTIES, "")
            if custom and custom in names:
                prop = _PROPERTY_RE.search(package.read(custom).decode("utf-8", "replace"))
                value = _LPWSTR_RE.search(prop.group(1)) if prop else None
                if value:
                    return unescape(value.group(1))
        return None

    def _stamp_impl(self, document, token: str, **all_kwargs: Any) -> bytes:
        with self._open(bytes(document.data)) as package:
            names = set(package.namelist())
            for required in ("[Content_Types].xml", "_rels/.rels"):
                if required not in names:
                    raise DocumentStampError(
                        f"DOCX package has no {required}", is_transient=False, code="corrupt"
                    )

            def text(name: str) -> str:
                return package.read(name).decode("utf-8")

            package_rels = text("_rels/.rels")
            main = _target_of(package_rels, _OFFICE_DOCUMENT, "")
            if not main or main not in names:
                raise DocumentStampError(
                    "DOCX package has no main document part", is_transient=False, code="corrupt"
                )
            main_rels = _rels_path(main)
            content_types = text("[Content_Types].xml")
            custom = _target_of(package_rels, _CUSTOM_PROPERTIES, "")

            changed: dict[str, bytes] = {}
            changed[ITEM_PART] = self._item(token).encode("utf-8")
            changed[ITEM_PROPS_PART] = self._item_props().encode("utf-8")
            changed[ITEM_RELS_PART] = self._item_rels().encode("utf-8")

            rels_xml = (
                text(main_rels)
                if main_rels in names
                else (
                    f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<Relationships xmlns="{_RELS_NS}"></Relationships>'
                )
            )
            target = posixpath.relpath(ITEM_PART, posixpath.dirname(main))
            changed[main_rels] = self._with_relationship(
                rels_xml, REL_ID, f"{_REL_TYPES}/customXml", target
            ).encode("utf-8")

            if custom and custom in names:
                changed[custom] = self._merge_property(text(custom), token).encode("utf-8")
            else:
                custom = CUSTOM_PROPS_PART
                changed[custom] = self._new_properties(token).encode("utf-8")
                changed["_rels/.rels"] = self._with_relationship(
                    package_rels, REL_ID, _CUSTOM_PROPERTIES, custom
                ).encode("utf-8")

            for part, media_type in (
                (ITEM_PART, "application/xml"),
                (ITEM_PROPS_PART, _ITEM_PROPS_TYPE),
                (custom, _CUSTOM_PROPS_TYPE),
            ):
                content_types = self._with_override(content_types, part, media_type)
            changed["[Content_Types].xml"] = content_types.encode("utf-8")
            return self._rewrite(package, changed)

    # --- parts ------------------------------------------------------------------
    @staticmethod
    def _item(token: str) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<gremlins:stamp xmlns:gremlins="{STAMP_NAMESPACE}">{escape(token)}</gremlins:stamp>'
        )

    @staticmethod
    def _item_props() -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="no"?>'
            f'<ds:datastoreItem ds:itemID="{ITEM_ID}" '
            'xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml">'
            f'<ds:schemaRefs><ds:schemaRef ds:uri="{STAMP_NAMESPACE}"/></ds:schemaRefs>'
            "</ds:datastoreItem>"
        )

    @staticmethod
    def _item_rels() -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_RELS_NS}">'
            f'<Relationship Id="rId1" Type="{_REL_TYPES}/customXmlProps" '
            f'Target="{posixpath.basename(ITEM_PROPS_PART)}"/></Relationships>'
        )

    @staticmethod
    def _property(token: str, pid: int) -> str:
        return (
            f'<property fmtid="{_PROPS_FMTID}" pid="{pid}" name="{STAMP_KEY}">'
            f"<vt:lpwstr>{escape(token)}</vt:lpwstr></property>"
        )

    def _new_properties(self, token: str) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/'
            'custom-properties" xmlns:vt="http://schemas.openxmlformats.org/officeDocument/'
            f'2006/docPropsVTypes">{self._property(token, 2)}</Properties>'
        )

    def _merge_property(self, xml: str, token: str) -> str:
        xml = _PROPERTY_RE.sub("", xml)
        # Custom property ids start at 2 and must be unique.
        pid = max([1, *(int(p) for p in _PID_RE.findall(xml))]) + 1
        return _insert_before(xml, "</Properties>", self._property(token, pid))

    @staticmethod
    def _with_relationship(xml: str, rel_id: str, rel_type: str, target: str) -> str:
        xml = re.sub(r'<Relationship\b[^>]*\bId="' + rel_id + r'"[^>]*/>', "", xml)
        tag = f'<Relationship Id="{rel_id}" Type="{rel_type}" Target="{escape(target)}"/>'
        return _insert_before(xml, "</Relationships>", tag)

    @staticmethod
    def _with_override(xml: str, part: str, media_type: str) -> str:
        name = "/" + part
        xml = re.sub(r'<Override\b[^>]*\bPartName="' + re.escape(name) + r'"[^>]*/>', "", xml)
        tag = f'<Override PartName="{name}" ContentType="{media_type}"/>'
        return _insert_before(xml, "</Types>", tag)

    @staticmethod
    def _rewrite(package: zipfile.ZipFile, changed: dict[str, bytes]) -> bytes:
        """Copy every member in order, swapping changed ones; append new ones."""
        out = BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
            for info in package.infolist():
                data = changed.pop(info.filename, None)
                target.writestr(info, data if data is not None else package.read(info))
            for name in sorted(changed):
                info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                target.writestr(info, changed[name])
        return out.getvalue()
