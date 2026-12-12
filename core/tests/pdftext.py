"""Read the text back out of a PDF made by core.pdf (tests only)."""

import re


def pdf_text(data: bytes) -> str:
    """All text runs, one line per BT..ET block, whitespace collapsed, with
    the PDF string escapes undone, e.g. "165 Orchard Way (Lot 30)"."""
    raw = data.decode("latin-1")
    lines = []
    for block in re.findall(r"BT\n(.*?)\nET", raw, flags=re.S):
        runs = re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", block)
        lines.append("".join(re.sub(r"\\(.)", r"\1", r) for r in runs))
    return " ".join(" ".join(lines).split())


def page_total(data: bytes) -> int:
    """How many pages a core.pdf document has (its page tree's count)."""
    found = re.search(rb"/Type /Pages /Kids \[[^\]]*\] /Count (\d+)", data)
    return int(found.group(1)) if found else 0


def paragraph_text(payload) -> str:
    """A core.pdf paragraph's payload as text (tests only): the letterhead's
    name, an address block's lines (house style, 0.58.0), else the text."""
    from core import pdf

    if isinstance(payload, pdf.Letterhead):
        return payload.name
    if isinstance(payload, pdf.AddressBlock):
        # The address, then the lines beside it (date, account; D180).
        return "\n".join((*payload.lines, *payload.side))
    if isinstance(payload, pdf.QrBlock):
        return "\n".join(payload.caption)
    return payload
