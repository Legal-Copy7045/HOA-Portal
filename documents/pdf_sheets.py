"""An untrusted PDF's pages on US letter sheets, to print behind a form of the
portal's own (D-ARC-PAPER-FILES).

``sheets`` runs this file as a separate Python with a processor, memory and
time limit, like ``documents/pdf_cut.py``. Each page becomes one drawing on a
sheet of its own, shrunk to fit under a strip left free for a label. Only what
draws the page is taken along: links, scripts, form fields and attached files
stay behind, but what someone marked on the page (a drawn fence line, a typed
note) is an annotation with a picture of its own, and that is drawn. A file
with layers switched off is refused: copied, its hidden layers would show.
The child imports nothing of the portal.
"""

from __future__ import annotations

import io
import logging
import subprocess  # nosec B404 - one fixed command, no shell
import sys
from dataclasses import dataclass

SECONDS = 15
MEMORY = 384 * 1024 * 1024
LOCKED = 11  # the child's exit code: it needs a password

SHORT, LONG = 612.0, 792.0  # US letter, points
EDGE = 36.0  # white at the sides and the foot
LABEL_H = 54.0  # the strip at the top, for the label
MAX_NOTES = 500  # marks drawn from one page


@dataclass(frozen=True)
class Sheets:
    data: bytes  # a PDF of the printed pages; b"" when there are none
    printed: int = 0
    total: int = 0
    locked: bool = False


def sheets(data: bytes, pages: int, *, seconds: float = SECONDS) -> Sheets:
    """At most ``pages`` first pages of ``data``, each on its own sheet."""
    seconds = max(1, min(SECONDS, int(seconds)))
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__, str(int(pages)), str(seconds)],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=seconds + 1,
            check=False,
            env={},
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logging.getLogger(__name__).warning("pdf not laid", extra={"exc_type": type(exc).__name__})
        return Sheets(b"")
    if done.returncode != 0:
        return Sheets(b"", locked=done.returncode == LOCKED)
    counts, _, made = done.stdout.partition(b"\n")
    printed, total = (int(n) for n in counts.split())
    return Sheets(made, printed, total)


def fit(width: float, height: float) -> tuple[float, float, float, float, float]:
    """(sheet width, sheet height, scale, left, bottom) for something that
    size: a wide one gets a sheet on its side; shrunk to fit, never enlarged."""
    across, up = (LONG, SHORT) if width > height else (SHORT, LONG)
    room_w, room_h = across - 2 * EDGE, up - EDGE - LABEL_H
    scale = min(1.0, room_w / width, room_h / height)
    left = (across - width * scale) / 2
    return across, up, scale, left, up - LABEL_H - height * scale


# --- The child ---------------------------------------------------------------------------


def _seen(page) -> tuple[float, float, float, float]:
    """(left, bottom, right, top) of what is shown of a page: its crop box
    inside the page itself."""

    def corners(box):
        xs = sorted((float(box.left), float(box.right)))
        ys = sorted((float(box.bottom), float(box.top)))
        return xs[0], ys[0], xs[1], ys[1]

    whole, crop = corners(page.mediabox), corners(page.cropbox)
    box = (
        max(whole[0], crop[0]),
        max(whole[1], crop[1]),
        min(whole[2], crop[2]),
        min(whole[3], crop[3]),
    )
    if box[2] - box[0] < 1 or box[3] - box[1] < 1:
        box = whole
    if box[2] - box[0] < 1 or box[3] - box[1] < 1:
        raise ValueError("a page without a size")
    return box


def _turned(box, rotate: int) -> tuple[tuple, float, float]:
    """The matrix that puts ``box``, turned clockwise as the page says, with
    its lower left corner at 0,0; and its width and height as shown."""
    x0, y0, x1, y1 = box
    w, h = x1 - x0, y1 - y0
    return {
        0: ((1, 0, 0, 1, -x0, -y0), w, h),
        90: ((0, -1, 1, 0, -y0, x1), h, w),
        180: ((-1, 0, 0, -1, x1, y1), w, h),
        270: ((0, 1, -1, 0, y1, -x0), h, w),
    }[rotate % 360]


def _note_matrix(look, rect) -> tuple | None:
    """Where a mark's own picture goes on the page (PDF 32000-1, 12.5.5)."""
    a, b, c, d, e, f = (float(v) for v in look.get("/Matrix", (1, 0, 0, 1, 0, 0)))
    x0, y0, x1, y1 = (float(v) for v in look["/BBox"])
    at = [(x * a + y * c + e, x * b + y * d + f) for x in (x0, x1) for y in (y0, y1)]
    left, low = min(p[0] for p in at), min(p[1] for p in at)
    wide, tall = max(p[0] for p in at) - left, max(p[1] for p in at) - low
    if not wide or not tall:
        return None
    to = [float(v) for v in rect]
    to_left, to_low = min(to[0], to[2]), min(to[1], to[3])
    sx, sy = abs(to[2] - to[0]) / wide, abs(to[3] - to[1]) / tall
    return (sx, 0, 0, sy, to_left - left * sx, to_low - low * sy)


def _marks(page) -> list:
    """(the picture, its matrix) of everything marked on the page that shows."""
    from pypdf.generic import StreamObject

    found = []
    notes = page["/Annots"].get_object() if "/Annots" in page else []
    for note in list(notes)[:MAX_NOTES]:
        note = note.get_object()
        hidden = int(note.get("/F", 0)) & (2 | 32)  # Hidden, NoView
        if hidden or note.get("/Subtype") in ("/Popup", "/Link") or "/AP" not in note:
            continue
        looks = note["/AP"].get_object()
        look = looks["/N"].get_object() if "/N" in looks else None
        if look is not None and not isinstance(look, StreamObject):  # one for each state
            state = note.get("/AS")
            look = look[state].get_object() if state in look else None
        if not isinstance(look, StreamObject) or "/BBox" not in look or "/Rect" not in note:
            continue
        matrix = _note_matrix(look, note["/Rect"])
        if matrix is not None:
            found.append((look, matrix))
    return found


def _numbers(values) -> str:
    return " ".join(f"{float(v):.5f}" for v in values)


def _hides_layers(reader) -> bool:
    root = reader.trailer["/Root"].get_object()
    if "/OCProperties" not in root:
        return False
    shown = root["/OCProperties"].get_object().get("/D")
    shown = shown.get_object() if shown is not None else {}
    off = shown.get("/OFF")
    return bool(off is not None and len(off.get_object())) or shown.get("/BaseState") == "/OFF"


def _lay(writer, page) -> None:
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        FloatObject,
        NameObject,
    )

    box = _seen(page)
    turn, width, height = _turned(box, int(page.get("/Rotate", 0) or 0))
    across, up, scale, left, bottom = fit(width, height)

    def stream(data: bytes):
        made = DecodedStreamObject()
        made.set_data(data)
        return made.flate_encode()

    contents = page.get_contents()
    drawing = stream(contents.get_data() if contents is not None else b"")
    drawing[NameObject("/Type")] = NameObject("/XObject")
    drawing[NameObject("/Subtype")] = NameObject("/Form")
    drawing[NameObject("/BBox")] = ArrayObject(FloatObject(v) for v in box)
    resources = page["/Resources"].get_object() if "/Resources" in page else DictionaryObject()
    drawing[NameObject("/Resources")] = resources.clone(writer)
    drawn = DictionaryObject({NameObject("/Page"): writer._add_object(drawing)})
    ops = [
        f"q {_numbers((scale, 0, 0, scale, left, bottom))} cm",
        f"{_numbers(turn)} cm",
        f"{_numbers((box[0], box[1], box[2] - box[0], box[3] - box[1]))} re W n",
        "/Page Do",
    ]
    for n, (look, matrix) in enumerate(_marks(page)):
        copy = look.clone(writer)
        copy[NameObject("/Type")] = NameObject("/XObject")
        copy[NameObject("/Subtype")] = NameObject("/Form")
        drawn[NameObject(f"/Mark{n}")] = copy.indirect_reference or writer._add_object(copy)
        ops.append(f"q {_numbers(matrix)} cm /Mark{n} Do Q")
    sheet = writer.add_blank_page(width=across, height=up)
    sheet[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): drawn})
    sheet[NameObject("/Contents")] = writer._add_object(stream("\n".join([*ops, "Q"]).encode()))


def _child(pages: int, seconds: int) -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read()))
        if reader.is_encrypted and not reader.decrypt(""):
            return LOCKED
        total = len(reader.pages)
        if not total or _hides_layers(reader):
            return 1
        writer = pypdf.PdfWriter()
        for page in reader.pages[:pages]:
            _lay(writer, page)
        out = io.BytesIO()
        writer.write(out)
    except Exception:  # whatever an odd file raises: not printed
        return 1
    sys.stdout.buffer.write(f"{len(writer.pages)} {total}\n".encode() + out.getvalue())
    return 0


if __name__ == "__main__":
    sys.exit(_child(int(sys.argv[1]), int(sys.argv[2])))
