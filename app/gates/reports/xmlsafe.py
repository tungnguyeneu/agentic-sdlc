"""Safe XML loading for untrusted reports: size limit first, then `defusedxml`.

A DOCTYPE declaration is allowed (JaCoCo writes one, by public id; it is never loaded). Entity declarations and
external references are forbidden, which stops entity expansion and external entities.
"""

from pathlib import Path
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as DefusedET
from defusedxml import DefusedXmlException

MAX_REPORT_BYTES = 20 * 1024 * 1024
MAX_REPORT_FILES = 5000


class ReportRejected(Exception):
    """A report that is too large, malformed or hostile. Gates fail on it; they never pass."""


def parse_xml(path: Path) -> Element:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ReportRejected(f"{path.name}: cannot read ({exc.strerror})") from exc
    if size > MAX_REPORT_BYTES:
        raise ReportRejected(f"{path.name}: too large ({size} bytes > {MAX_REPORT_BYTES})")
    try:
        tree = DefusedET.parse(path, forbid_dtd=False, forbid_entities=True, forbid_external=True)
    except DefusedXmlException as exc:
        raise ReportRejected(f"{path.name}: forbidden XML construct ({type(exc).__name__})") from exc
    except (ParseError, OSError, ValueError) as exc:
        raise ReportRejected(f"{path.name}: malformed XML ({exc})") from exc
    root = tree.getroot()
    if root is None:
        raise ReportRejected(f"{path.name}: empty document")
    return root
