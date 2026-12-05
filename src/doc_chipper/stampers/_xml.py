"""Namespace-aware metadata parsing without external resources or DTDs."""

from xml.dom import minidom
from xml.parsers import expat

from doc_chipper.core.stamper import DocumentStampError

MAX_XML_BYTES = 8 * 1024 * 1024


def _reject_doctype(*args):
    raise DocumentStampError(
        "Metadata DTDs are unsupported", is_transient=False, code="unsupported"
    )


def parse(data: bytes) -> minidom.Document:
    if len(data) > MAX_XML_BYTES:
        raise DocumentStampError("XML metadata exceeds the size limit", is_transient=False)
    try:
        # Reject declarations before constructing a DOM or expanding entities.
        parser = expat.ParserCreate()
        parser.StartDoctypeDeclHandler = _reject_doctype
        parser.Parse(data, True)
        return minidom.parseString(data)
    except expat.ExpatError as e:
        raise DocumentStampError(
            "Malformed XML metadata", is_transient=False, code="corrupt"
        ) from e


def text(element: minidom.Element) -> str:
    return "".join(
        child.data
        for child in element.childNodes
        if child.nodeType in (child.TEXT_NODE, child.CDATA_SECTION_NODE)
    )


def append(
    parent: minidom.Element, namespace: str, qualified_name: str, **attributes: str
) -> minidom.Element:
    """Append an element with its own namespace binding, independent of the parent."""
    element = parent.ownerDocument.createElementNS(namespace, qualified_name)
    declaration = f"xmlns:{qualified_name.split(':')[0]}" if ":" in qualified_name else "xmlns"
    element.setAttributeNS("http://www.w3.org/2000/xmlns/", declaration, namespace)
    for key, value in attributes.items():
        element.setAttribute(key, value)
    parent.appendChild(element)
    return element
