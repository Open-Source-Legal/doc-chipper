"""Cheap structural checks on a PDF before it is parsed.

The pipeline uses them to give failures a diagnostic code (G2). A
password-protected PDF fails with ``code="encrypted"`` before any parser
service sees it. A PDF that pypdf cannot open at all is flagged as possibly
``corrupt``; the pipeline attaches that code only if the parser then fails
too, because some parsers read PDFs that pypdf rejects.
"""

from __future__ import annotations

import io
import logging
from typing import Literal, Optional

logger = logging.getLogger(__name__)

PdfProblem = Literal["encrypted", "corrupt"]


def inspect_pdf(data: bytes) -> Optional[PdfProblem]:
    """``"encrypted"``, ``"corrupt"`` or None (no problem found)."""
    from pypdf import PdfReader
    from pypdf.errors import DependencyError

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                # Many "encrypted" PDFs only restrict permissions and open
                # with the empty user password.
                if not reader.decrypt(""):
                    return "encrypted"
            except DependencyError:
                # AES without the optional crypto backend: cannot tell.
                logger.info("Cannot check PDF encryption: pypdf crypto backend missing")
                return None
            except Exception as e:
                # A malformed or unsupported /Encrypt dict: unknown, so let the
                # parser try rather than failing a file it might read.
                logger.info("Cannot check PDF encryption (%s)", type(e).__name__)
                return None
        len(reader.pages)
    except Exception as e:
        logger.info("pypdf could not open the PDF (%s)", type(e).__name__)
        return "corrupt"
    return None
