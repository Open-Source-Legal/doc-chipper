"""DOCX stamper: a custom XML part plus a custom document property.

- **Custom XML part** ``customXml/docChipperStamp.xml``, related from the main
  document part, with its ``itemProps`` part. Re-saved parts are located by
  relationship and namespace, even when an office application renames them.
- **Custom property** ``DocChipperStamp`` in ``docProps/custom.xml`` (created,
  or merged into the existing one). It shows under File > Properties. Word
  may cut values longer than 255 characters there, so :meth:`read` prefers
  the custom XML part.

The main document part (``word/document.xml``) and unrelated parts keep their
exact content. Stamp metadata, relationships, content types and custom
properties are rewritten as needed. Unchanged members are copied in bounded
chunks, with per-part, aggregate and member-count limits. New zip members carry
a fixed timestamp, so the output is deterministic. Visible marks are not
supported: in DOCX any visible mark sits in the text flow.
"""

from __future__ import annotations

import posixpath
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from copy import copy
from io import BytesIO
from typing import Any, Optional
from xml.sax.saxutils import escape

from doc_chipper.core.stamper import STAMP_KEY, STAMP_NAMESPACE, BaseStamper, DocumentStampError
from doc_chipper.stampers import _xml

ITEM_PART = "customXml/docChipperStamp.xml"
ITEM_PROPS_PART = "customXml/docChipperStampProps.xml"
ITEM_RELS_PART = "customXml/_rels/docChipperStamp.xml.rels"
CUSTOM_PROPS_PART = "docProps/custom.xml"
# Fixed so the output is deterministic; discover re-saved items by namespace.
ITEM_ID = "{6F1D4C1E-0B8A-4E55-9A51-5A0E6C9D2B7E}"
REL_ID = "rIdDocChipperStamp"
_FIXED_DATE = (1980, 1, 1, 0, 0, 0)
MAX_PART_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_MEMBERS = 10000
_COPY_CHUNK_BYTES = 64 * 1024

_RELS_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
_REL_TYPES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_OFFICE_DOCUMENT = f"{_REL_TYPES}/officeDocument"
_CUSTOM_PROPERTIES = f"{_REL_TYPES}/custom-properties"
_CUSTOM_XML = f"{_REL_TYPES}/customXml"
_PROPS_NS = "http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"
_VT_NS = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
_PROPS_FMTID = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
_CUSTOM_PROPS_TYPE = "application/vnd.openxmlformats-officedocument.custom-properties+xml"
_ITEM_PROPS_TYPE = "application/vnd.openxmlformats-officedocument.customXmlProperties+xml"


def _rels_path(part: str) -> str:
    directory, name = posixpath.split(part)
    return posixpath.join(directory, "_rels", f"{name}.rels")


def _targets(rels_xml: bytes, rel_type: str, source: str) -> list[str]:
    """Internal part names referenced by relationships of ``rel_type``."""
    targets = []
    with _xml.parse(rels_xml) as document:
        for rel in document.getElementsByTagNameNS(_RELS_NS, "Relationship"):
            if rel.getAttribute("Type") != rel_type or rel.getAttribute("TargetMode") == "External":
                continue
            target = rel.getAttribute("Target")
            targets.append(
                target.lstrip("/")
                if target.startswith("/")
                else posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
            )
    return targets


def _target_of(rels_xml: bytes, rel_type: str, source: str) -> Optional[str]:
    return next(iter(_targets(rels_xml, rel_type, source)), None)


def _limit_error() -> DocumentStampError:
    return DocumentStampError("DOCX exceeds the archive size or member limit", is_transient=False)


def _read_part(package: zipfile.ZipFile, name: str) -> bytes:
    limit = min(MAX_PART_BYTES, _xml.MAX_XML_BYTES)
    with package.open(name) as member:
        data = member.read(limit + 1)
    if len(data) > limit:
        raise _limit_error()
    return data


class DocxStamper(BaseStamper):
    """Embed a stamp token in a DOCX's custom XML part and custom properties."""

    title = "DOCX Stamper"
    description = (
        "Embeds a caller's token in a DOCX as a custom XML part and a custom document "
        "property. The document body and every existing part keep their content."
    )
    author = "Doc Chipper"
    supported_mime_types = [
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ]

    @contextmanager
    def _open(self, data: bytes) -> Iterator[zipfile.ZipFile]:
        try:
            with zipfile.ZipFile(BytesIO(data)) as package:
                members = package.infolist()
                if (
                    len(members) > MAX_MEMBERS
                    or any(info.file_size > MAX_PART_BYTES for info in members)
                    or sum(info.file_size for info in members) > MAX_TOTAL_BYTES
                ):
                    raise _limit_error()
                yield package
        except (zipfile.BadZipFile, zlib.error, EOFError, ValueError) as e:
            raise DocumentStampError(
                "Unreadable DOCX package", is_transient=False, code="corrupt"
            ) from e
        except (NotImplementedError, RuntimeError) as e:
            raise DocumentStampError(
                "Encrypted or unsupported DOCX member", is_transient=False, code="unsupported"
            ) from e

    def _stamp_parts(
        self, package: zipfile.ZipFile, names: set[str], main: Optional[str]
    ) -> dict[str, str]:
        candidates = []
        if main and _rels_path(main) in names:
            candidates = _targets(_read_part(package, _rels_path(main)), _CUSTOM_XML, main)
        if ITEM_PART in names:
            candidates.append(ITEM_PART)
        stamps = {}
        for name in dict.fromkeys(candidates):
            if name not in names:
                continue
            with _xml.parse(_read_part(package, name)) as document:
                root = document.documentElement
                if root.namespaceURI == STAMP_NAMESPACE and root.localName == "stamp":
                    stamps[name] = _xml.text(root)
        return stamps

    def _read_impl(self, document) -> Optional[str]:
        with self._open(bytes(document.data)) as package:
            names = set(package.namelist())
            rels = (
                _read_part(package, "_rels/.rels")
                if "_rels/.rels" in names
                else f'<Relationships xmlns="{_RELS_NS}"/>'.encode()
            )
            main = _target_of(rels, _OFFICE_DOCUMENT, "")
            stamps = self._stamp_parts(package, names, main)
            if stamps:
                return next(iter(stamps.values()))
            custom = _target_of(rels, _CUSTOM_PROPERTIES, "")
            if custom and custom in names:
                with _xml.parse(_read_part(package, custom)) as properties:
                    for prop in properties.getElementsByTagNameNS(_PROPS_NS, "property"):
                        if prop.getAttribute("name") == STAMP_KEY:
                            values = prop.getElementsByTagNameNS(_VT_NS, "lpwstr")
                            if values:
                                return _xml.text(values[0])
        return None

    def _stamp_impl(self, document, token: str, **all_kwargs: Any) -> bytes:
        with self._open(bytes(document.data)) as package:
            names = set(package.namelist())
            for required in ("[Content_Types].xml", "_rels/.rels"):
                if required not in names:
                    raise DocumentStampError(
                        f"DOCX package has no {required}", is_transient=False, code="corrupt"
                    )

            package_rels = _read_part(package, "_rels/.rels")
            main = _target_of(package_rels, _OFFICE_DOCUMENT, "")
            if not main or main not in names:
                raise DocumentStampError(
                    "DOCX package has no main document part", is_transient=False, code="corrupt"
                )
            main_rels = _rels_path(main)
            content_types = _read_part(package, "[Content_Types].xml")
            custom = _target_of(package_rels, _CUSTOM_PROPERTIES, "")

            changed: dict[str, bytes] = {}
            overrides = []
            stamps = self._stamp_parts(package, names, main)
            if stamps:
                # Preserve Office-assigned part names and relationships, replacing
                # all copies of the stamp rather than adding another custom XML part.
                for part in stamps:
                    changed[part] = self._item(token).encode("utf-8")
            else:
                changed[ITEM_PART] = self._item(token).encode("utf-8")
                changed[ITEM_PROPS_PART] = self._item_props().encode("utf-8")
                changed[ITEM_RELS_PART] = self._item_rels().encode("utf-8")
                rels_xml = (
                    _read_part(package, main_rels)
                    if main_rels in names
                    else f'<Relationships xmlns="{_RELS_NS}"/>'.encode()
                )
                target = posixpath.relpath(ITEM_PART, posixpath.dirname(main))
                changed[main_rels] = self._with_relationship(rels_xml, REL_ID, _CUSTOM_XML, target)
                overrides.extend(
                    [(ITEM_PART, "application/xml"), (ITEM_PROPS_PART, _ITEM_PROPS_TYPE)]
                )

            if custom and custom in names:
                changed[custom] = self._merge_property(_read_part(package, custom), token)
            else:
                custom = CUSTOM_PROPS_PART
                changed[custom] = self._new_properties(token)
                changed["_rels/.rels"] = self._with_relationship(
                    package_rels, REL_ID, _CUSTOM_PROPERTIES, custom
                )

            overrides.append((custom, _CUSTOM_PROPS_TYPE))
            for part, media_type in overrides:
                content_types = self._with_override(content_types, part, media_type)
            changed["[Content_Types].xml"] = content_types
            return self._rewrite(package, changed)

    # --- parts ------------------------------------------------------------------
    @staticmethod
    def _item(token: str) -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<docchipper:stamp xmlns:docchipper="{STAMP_NAMESPACE}">{escape(token)}</docchipper:stamp>'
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

    def _new_properties(self, token: str) -> bytes:
        return self._merge_property(
            f'<Properties xmlns="{_PROPS_NS}" xmlns:vt="{_VT_NS}"/>'.encode(), token
        )

    def _merge_property(self, xml: bytes, token: str) -> bytes:
        with _xml.parse(xml) as document:
            for prop in list(document.getElementsByTagNameNS(_PROPS_NS, "property")):
                if prop.getAttribute("name") == STAMP_KEY:
                    prop.parentNode.removeChild(prop)
            # Custom property ids start at 2 and must be unique.
            ids = [
                int(prop.getAttribute("pid"))
                for prop in document.getElementsByTagNameNS(_PROPS_NS, "property")
            ]
            prop = _xml.append(
                document.documentElement,
                _PROPS_NS,
                "property",
                fmtid=_PROPS_FMTID,
                pid=str(max([1, *ids]) + 1),
                name=STAMP_KEY,
            )
            value = _xml.append(prop, _VT_NS, "vt:lpwstr")
            value.appendChild(document.createTextNode(token))
            return document.toxml(encoding="utf-8")

    @staticmethod
    def _with_relationship(xml: bytes, rel_id: str, rel_type: str, target: str) -> bytes:
        with _xml.parse(xml) as document:
            rels = document.getElementsByTagNameNS(_RELS_NS, "Relationship")
            if any(
                rel.getAttribute("Type") == rel_type
                and rel.getAttribute("Target") == target
                and rel.getAttribute("TargetMode") != "External"
                for rel in rels
            ):
                return xml
            used = {rel.getAttribute("Id") for rel in rels}
            candidate, suffix = rel_id, 1
            while candidate in used:
                candidate = f"{rel_id}{suffix}"
                suffix += 1
            _xml.append(
                document.documentElement,
                _RELS_NS,
                "Relationship",
                Id=candidate,
                Type=rel_type,
                Target=target,
            )
            return document.toxml(encoding="utf-8")

    @staticmethod
    def _with_override(xml: bytes, part: str, media_type: str) -> bytes:
        with _xml.parse(xml) as document:
            for override in list(document.getElementsByTagNameNS(_TYPES_NS, "Override")):
                if override.getAttribute("PartName") == "/" + part:
                    override.parentNode.removeChild(override)
            _xml.append(
                document.documentElement,
                _TYPES_NS,
                "Override",
                PartName="/" + part,
                ContentType=media_type,
            )
            return document.toxml(encoding="utf-8")

    @staticmethod
    def _rewrite(package: zipfile.ZipFile, changed: dict[str, bytes]) -> bytes:
        """Copy every member in order, swapping changed ones; append new ones."""
        out = BytesIO()
        total = 0
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
            for info in package.infolist():
                data = changed.pop(info.filename, None)
                if data is not None:
                    total += len(data)
                    if total > MAX_TOTAL_BYTES:
                        raise _limit_error()
                    target.writestr(copy(info), data)
                    continue
                # ZipInfo is mutable: writing must not change the input member's
                # size or CRC while it is still being read.
                with package.open(info) as source, target.open(copy(info), "w") as member:
                    size = 0
                    while chunk := source.read(_COPY_CHUNK_BYTES):
                        size += len(chunk)
                        total += len(chunk)
                        if size > MAX_PART_BYTES or total > MAX_TOTAL_BYTES:
                            raise _limit_error()
                        member.write(chunk)
            for name in sorted(changed):
                total += len(changed[name])
                if total > MAX_TOTAL_BYTES:
                    raise _limit_error()
                info = zipfile.ZipInfo(name, date_time=_FIXED_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                target.writestr(info, changed[name])
        return out.getvalue()
