"""The stamp as an XMP property, shared by the PDF and JPEG stampers.

The stamp is one ``rdf:Description`` in its own namespace. It is written in a
fixed form, so it can be found and replaced with string operations. Other
XMP in the packet is kept byte for byte.
"""

from __future__ import annotations

import re
from typing import Optional
from xml.sax.saxutils import escape, unescape

from gremlins.core.stamper import STAMP_NAMESPACE

_DESCRIPTION = (
    '<rdf:Description rdf:about="" xmlns:gremlins="' + STAMP_NAMESPACE + '">'
    "<gremlins:stamp>{token}</gremlins:stamp></rdf:Description>"
)
_DESCRIPTION_RE = re.compile(
    r'<rdf:Description rdf:about="" xmlns:gremlins="'
    + re.escape(STAMP_NAMESPACE)
    + r'">.*?</rdf:Description>',
    re.DOTALL,
)
_TOKEN_RE = re.compile(r"<gremlins:stamp>(.*?)</gremlins:stamp>", re.DOTALL)
_PACKET = (
    '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    "{description}</rdf:RDF></x:xmpmeta>"
    '<?xpacket end="w"?>'
)


def with_stamp(existing: Optional[bytes], token: str) -> bytes:
    """``existing`` XMP with the stamp set (added, or replacing an old one).

    Without a usable packet, a new one holding only the stamp is returned.
    """
    description = _DESCRIPTION.format(token=escape(token, {'"': "&quot;"}))
    text = existing.decode("utf-8", errors="replace") if existing else ""
    text = _DESCRIPTION_RE.sub("", text)
    if "</rdf:RDF>" not in text:
        return _PACKET.format(description=description).encode("utf-8")
    head, _, tail = text.rpartition("</rdf:RDF>")
    return f"{head}{description}</rdf:RDF>{tail}".encode()


def read_stamp(xmp: bytes) -> Optional[str]:
    """The stamp in an XMP packet, or None."""
    match = _TOKEN_RE.search(xmp.decode("utf-8", errors="replace"))
    return unescape(match.group(1), {"&quot;": '"'}) if match else None
