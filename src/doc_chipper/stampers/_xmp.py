"""Read and replace the stamp's XMP property by namespace, preserving other properties."""

from __future__ import annotations

from typing import Optional

from doc_chipper.core.stamper import STAMP_NAMESPACE, DocumentStampError
from doc_chipper.stampers import _xml

_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_XMLNS = "http://www.w3.org/2000/xmlns/"
_PACKET = (
    '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
    f'<rdf:RDF xmlns:rdf="{_RDF}"></rdf:RDF></x:xmpmeta>'
    '<?xpacket end="w"?>'
).encode()


def with_stamp(existing: Optional[bytes], token: str) -> bytes:
    """Replace every stamp property, retaining unrelated XML and namespace bindings."""
    with _xml.parse(existing or _PACKET) as document:
        containers = document.getElementsByTagNameNS(_RDF, "RDF")
        if not containers:
            raise DocumentStampError("XMP has no RDF element", is_transient=False, code="corrupt")
        changed = []
        for element in list(document.getElementsByTagNameNS(STAMP_NAMESPACE, "stamp")):
            changed.append(element.parentNode)
            element.parentNode.removeChild(element)
        for element in document.getElementsByTagName("*"):
            if element.hasAttributeNS(STAMP_NAMESPACE, "stamp"):
                changed.append(element)
                element.removeAttributeNS(STAMP_NAMESPACE, "stamp")
        # Drop descriptions emptied by replacing the stamp, but keep other properties.
        for element in dict.fromkeys(changed):
            if (
                element.namespaceURI != _RDF
                or element.localName != "Description"
                or element.getAttributeNS(_RDF, "about")
            ):
                continue
            if all(
                attr.namespaceURI == _XMLNS
                or (attr.namespaceURI == _RDF and attr.localName == "about")
                for attr in element.attributes.values()
            ) and all(
                child.nodeType == child.TEXT_NODE and not child.data.strip()
                for child in element.childNodes
            ):
                element.parentNode.removeChild(element)

        description = document.createElementNS(_RDF, "rdf:Description")
        description.setAttributeNS(_XMLNS, "xmlns:rdf", _RDF)
        description.setAttributeNS(_RDF, "rdf:about", "")
        description.setAttributeNS(_XMLNS, "xmlns:docchipper", STAMP_NAMESPACE)
        stamp = document.createElementNS(STAMP_NAMESPACE, "docchipper:stamp")
        stamp.appendChild(document.createTextNode(token))
        description.appendChild(stamp)
        containers[0].appendChild(description)
        # Keep xpacket first instead of inserting an XML declaration ahead of it.
        return b"".join(node.toxml(encoding="utf-8") for node in document.childNodes)


def read_stamp(xmp: bytes) -> Optional[str]:
    """Read either the element or RDF attribute representation of the stamp."""
    with _xml.parse(xmp) as document:
        for element in document.getElementsByTagNameNS(STAMP_NAMESPACE, "stamp"):
            return _xml.text(element)
        for element in document.getElementsByTagName("*"):
            if element.hasAttributeNS(STAMP_NAMESPACE, "stamp"):
                return element.getAttributeNS(STAMP_NAMESPACE, "stamp")
    return None
