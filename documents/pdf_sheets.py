"""Untrusted PDFs and photos on US letter sheets, to print behind a form of the
portal's own (D-ARC-PAPER-FILES).

``sheets`` (a PDF) and ``photo`` run this file as a separate Python with a
processor, memory and time limit, like ``documents/pdf_cut.py``. A photo is
turned upright and saved afresh: no place, date or camera goes along. Each page
of a PDF becomes one drawing on a sheet of its own, shrunk to fit under a strip
left free for a label. Only what draws the page is taken along: links, scripts,
form fields and attached files stay behind, but what someone marked on the page
(a drawn fence line, a typed note) is an annotation with a picture of its own,
and that is drawn. A file with layers switched off is refused: copied, its
hidden layers would show. The child imports nothing of the portal.
"""

from __future__ import annotations

import contextlib
import io
import logging
import subprocess  # nosec B404 - one fixed command, no shell
import sys
from dataclasses import dataclass

SECONDS = 15
MEMORY = 384 * 1024 * 1024
MAX_OUT = 30 * 1024 * 1024  # the child gives nothing back above this
LOCKED, TOO_LARGE = 11, 12  # the child's exit codes

MAX_PIXELS = 50_000_000  # a photo is refused above this, before it is decoded
MAX_PNG_PIXELS = 25_000_000  # a PNG can't be decoded smaller, as a JPEG can
PHOTO_SIDE = 1650  # about 200 dots an inch across the sheet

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
    too_large: bool = False


def sheets(data: bytes, pages: int, *, seconds: float = SECONDS) -> Sheets:
    """At most ``pages`` first pages of ``data``, each on its own sheet."""
    return _run("pdf", data, int(pages), seconds)


def photo(data: bytes, *, seconds: float = SECONDS) -> Sheets:
    """A JPEG or PNG, upright and as large as an upright sheet allows."""
    return _run("photo", data, 1, seconds)


def _run(kind: str, data: bytes, pages: int, seconds: float) -> Sheets:
    seconds = max(1, min(SECONDS, int(seconds)))
    try:
        done = subprocess.run(  # noqa: S603  # nosec B603
            [sys.executable, "-I", __file__, kind, str(pages), str(seconds)],
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=seconds + 1,
            check=False,
            env={},
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        logging.getLogger(__name__).warning("not laid out", extra={"exc_type": type(exc).__name__})
        return Sheets(b"")
    if done.returncode != 0:
        return Sheets(
            b"",
            locked=done.returncode == LOCKED,
            too_large=done.returncode == TOO_LARGE,
        )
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


def _mark(note) -> tuple | None:
    from pypdf.generic import StreamObject

    hidden = int(note.get("/F", 0)) & (2 | 32)  # Hidden, NoView
    if hidden or note.get("/Subtype") in ("/Popup", "/Link") or "/AP" not in note:
        return None
    looks = note["/AP"].get_object()
    look = looks["/N"].get_object() if "/N" in looks else None
    if look is not None and not isinstance(look, StreamObject):  # one for each state
        state = note.get("/AS")
        look = look[state].get_object() if state in look else None
    if not isinstance(look, StreamObject) or "/BBox" not in look or "/Rect" not in note:
        return None
    matrix = _note_matrix(look, note["/Rect"])
    return (look, matrix) if matrix is not None else None


def _marks(page) -> list:
    """(the picture, its matrix) of everything marked on the page that shows.
    An empty or broken mark is passed over: the page itself is still printed."""
    notes, found = [], []
    with contextlib.suppress(Exception):
        notes = list(page["/Annots"].get_object())[:MAX_NOTES] if "/Annots" in page else []
    for note in notes:
        with contextlib.suppress(Exception):
            mark = _mark(note.get_object())
            if mark is not None:
                found.append(mark)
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


def _pdf_child(data: bytes, pages: int) -> tuple[object, int] | int:
    import pypdf

    reader = pypdf.PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        return LOCKED
    total = len(reader.pages)
    if not total or _hides_layers(reader):
        return 1
    writer = pypdf.PdfWriter()
    for page in reader.pages[:pages]:
        _lay(writer, page)
    return writer, total


def _upright(data: bytes):
    """The photo in plain colors, no larger than it prints; None: too large."""
    from PIL import Image, ImageOps

    # A phone's multi-picture JPEG ("MPO") opens as a JPEG.
    with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as img:
        is_png = img.format == "PNG"
        if img.width * img.height > (MAX_PNG_PIXELS if is_png else MAX_PIXELS):
            return None  # from the header, before decoding
        if not is_png:
            img.draft("RGB", (PHOTO_SIDE, PHOTO_SIDE))
        img.load()
        if img.mode in ("RGB", "RGBA", "L", "CMYK"):  # small first: a copy of it all is large
            img.thumbnail((PHOTO_SIDE, PHOTO_SIDE), Image.Resampling.LANCZOS)
        with contextlib.suppress(Exception):  # odd camera data: printed as it lies
            img = ImageOps.exif_transpose(img)
        if img.mode.startswith("I"):  # 16 bits of gray
            img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
        # Colors first: lines of a two-color or palette plan shrink softly, never vanish.
        clear = img.mode in ("RGBA", "LA", "PA", "P") or "transparency" in img.info
        img = img.convert("RGBA" if clear else "RGB")
        img.thumbnail((PHOTO_SIDE, PHOTO_SIDE), Image.Resampling.LANCZOS)
        bare = Image.new("RGB", img.size, "white")  # the pixels alone
        bare.paste(img, mask=img.getchannel("A") if clear else None)
        return bare


def _photo_child(data: bytes) -> tuple[object, int] | int:
    from pypdf import PdfWriter
    from pypdf.generic import (
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        StreamObject,
    )

    img = _upright(data)
    if img is None:
        return TOO_LARGE
    jpeg = io.BytesIO()
    img.save(jpeg, "JPEG", quality=82)
    picture = StreamObject()
    picture._data = jpeg.getvalue()
    picture.update(
        {
            NameObject("/Type"): NameObject("/XObject"),
            NameObject("/Subtype"): NameObject("/Image"),
            NameObject("/Width"): NumberObject(img.width),
            NameObject("/Height"): NumberObject(img.height),
            NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
            NameObject("/BitsPerComponent"): NumberObject(8),
            NameObject("/Filter"): NameObject("/DCTDecode"),
        }
    )
    scale = min((SHORT - 2 * EDGE) / img.width, (LONG - EDGE - LABEL_H) / img.height)
    w, h = img.width * scale, img.height * scale
    writer = PdfWriter()
    sheet = writer.add_blank_page(width=SHORT, height=LONG)
    content = DecodedStreamObject()
    place = _numbers((w, 0, 0, h, (SHORT - w) / 2, LONG - LABEL_H - h))
    content.set_data(f"q {place} cm /Photo Do Q".encode())
    drawn = DictionaryObject({NameObject("/Photo"): writer._add_object(picture)})
    sheet[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): drawn})
    sheet[NameObject("/Contents")] = writer._add_object(content)
    return writer, 1


def _child(kind: str, pages: int, seconds: int) -> int:
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))
    # If the server runs out of memory, this process is stopped, never the web's.
    with contextlib.suppress(OSError), open("/proc/self/oom_score_adj", "w") as fh:
        fh.write("1000")
    try:
        data = sys.stdin.buffer.read()
        made = _photo_child(data) if kind == "photo" else _pdf_child(data, pages)
        if isinstance(made, int):
            return made
        writer, total = made
        out = io.BytesIO()
        writer.write(out)
        if out.tell() > MAX_OUT:
            return TOO_LARGE
    except MemoryError:
        return TOO_LARGE
    except Exception:  # whatever an odd file raises: not printed
        return 1
    sys.stdout.buffer.write(f"{len(writer.pages)} {total}\n".encode() + out.getvalue())
    return 0


if __name__ == "__main__":
    sys.exit(_child(sys.argv[1], int(sys.argv[2]), int(sys.argv[3])))
