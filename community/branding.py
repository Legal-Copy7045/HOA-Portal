"""Branding: the sign-in page background and the logo (D87, D126).

Both are uploaded by the board (or a sysadmin), malware-scanned, re-encoded or
sanitised, and served from the portal itself (no third-party hosting). Neither
holds personal data, so both may be fetched without signing in: the sign-in
page shows them.

For the logo, other modules use only this module's helpers:

* ``logo(kind)`` -> a ``Logo`` (url, absolute URL, data URI, bytes, size);
  ``{% site_logo %}`` (``core.templatetags.portal``) draws it in a template;
* ``logo_png()`` -> raw PNG bytes of the raster version (custom or default),
  or ``logo_pixels()`` for the PDF writer, ``icon_png(size)`` for app icons;
* ``email_logo()`` -> the PNG, a content id and an absolute URL for an HTML
  email (inline attachment preferred, URL as a fallback).
"""

from __future__ import annotations

import base64
import dataclasses
import io
import re
import time
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import DatabaseError, transaction
from django.urls import reverse

from audit.services import record_event
from community.models import BrandLogo, LoginBackground
from core.policy import require
from documents.validation import UploadRejected, check_upload, take_upload

MAX_SIDE = 2560
VARIANTS = (LoginBackground.Variant.DESKTOP, LoginBackground.Variant.PHONE)
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 60_000_000  # decompression-bomb guard (about 8000 x 7500)


class BrandingError(ValueError):
    pass


def _reencode(uploaded) -> tuple[bytes, str, int, int]:
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        uploaded.seek(0)
        with Image.open(uploaded) as img:
            if img.format not in ("JPEG", "PNG"):
                raise BrandingError("Use a JPEG or PNG picture.")
            img.load()
            img = ImageOps.exif_transpose(img)  # keep the intended orientation
            img.thumbnail((MAX_SIDE, MAX_SIDE))
            out = io.BytesIO()
            # A fresh JPEG with no metadata: no EXIF/GPS, no comments, no
            # trailing data from the original file.
            img.convert("RGB").save(out, "JPEG", quality=85, optimize=True, progressive=True)
            return out.getvalue(), "image/jpeg", img.width, img.height
    except BrandingError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise BrandingError("That picture could not be read. Try a JPEG or PNG.") from exc


def scan(fileobj):  # a seam for tests, like documents.services.scan
    from documents.scanning import scan as run

    return run(fileobj)


def _scan_gate(uploaded) -> None:
    """The original upload passes the malware scan before Pillow decodes it
    (D87): the same rule as every stored file (``scan_allows_download``), and
    since the picture is shown without sign-in, nothing unscanned is kept
    where scanning is required."""
    from documents.models import ScanResult
    from documents.services import scan_allows_download

    uploaded.seek(0)
    result, _scanner = scan(uploaded)
    uploaded.seek(0)
    if result == ScanResult.INFECTED:
        raise BrandingError("The picture was flagged by the malware scanner and was not used.")
    if not scan_allows_download(result):
        raise BrandingError(
            "The picture could not be checked for malware just now. Try again in a few minutes."
        )


def _variant(value: str) -> str:
    if value not in VARIANTS:
        raise BrandingError("Choose desktop or phone.")
    return value


def set_login_background(
    uploaded, *, variant: str = LoginBackground.Variant.DESKTOP, actor, request=None
) -> LoginBackground:
    require(actor, "branding.manage")
    variant = _variant(variant)
    if uploaded.size > MAX_UPLOAD_BYTES:
        raise BrandingError(f"Pictures must be {MAX_UPLOAD_BYTES // (1024 * 1024)} MB or smaller.")
    try:
        uploaded, _kind = take_upload(uploaded, allowed={"jpg", "jpeg", "png"})
    except UploadRejected as exc:
        raise BrandingError(str(exc)) from exc
    _scan_gate(uploaded)
    data, content_type, width, height = _reencode(uploaded)
    image = LoginBackground(
        variant=variant,
        content_type=content_type,
        width=width,
        height=height,
        uploaded_by=actor,
    )
    image.file.save("background.jpg", ContentFile(data), save=False)
    image.save()
    make_renditions(image)
    record_event(
        "branding.login_background_set",
        actor=actor,
        request=request,
        target=image,
        metadata={"variant": variant, "width": width, "height": height},
    )
    return image


def clear_login_background(
    *, variant: str = LoginBackground.Variant.DESKTOP, actor, request=None
) -> None:
    require(actor, "branding.manage")
    variant = _variant(variant)
    image = LoginBackground.objects.create(variant=variant, uploaded_by=actor)
    record_event(
        "branding.login_background_removed",
        actor=actor,
        request=request,
        target=image,
        metadata={"variant": variant},
    )


def current_login_background(
    variant: str = LoginBackground.Variant.DESKTOP,
) -> LoginBackground | None:
    latest = LoginBackground.objects.filter(variant=variant).first()
    return latest if latest and latest.file else None


def current_backgrounds() -> dict[str, LoginBackground | None]:
    """{"desktop": ..., "phone": ...}; either may be None."""
    return {v: current_login_background(v) for v in VARIANTS}


# --- Smaller copies of the background (0.90.x) ---------------------------------------------
#
# The JPEG above is the picture of record. Beside it, the same picture at a few
# widths in AVIF and WebP, so a browser downloads the smallest file that covers
# its screen (``srcset``) in the best format it reads; the JPEG stays the
# fallback. The copies are made from the stored (already cleaned) JPEG, never
# from the upload, and are named after it: "<file>-<width>.avif" / ".webp".

RENDITION_WIDTHS = (720, 1280, 1920, 2560)
RENDITION_FORMATS = {
    # format: (Pillow format, content type, save options)
    "avif": ("AVIF", "image/avif", {"quality": 60}),
    "webp": ("WEBP", "image/webp", {"quality": 80, "method": 4}),
}


def rendition_widths(width: int) -> list[int]:
    """The copies' widths for a picture ``width`` pixels wide: each standard
    width below it, and the picture's own width (never enlarged)."""
    if width <= 0:
        return []
    return [w for w in RENDITION_WIDTHS if w < width] + [width]


def rendition_name(image: LoginBackground, fmt: str, width: int) -> str:
    return f"{image.file.name}-{width}.{fmt}"


def make_renditions(image: LoginBackground) -> bool:
    """Make the AVIF and WebP copies of ``image`` and record their widths.
    Returns True when made. A failure is logged by its class only and leaves
    the picture served as the JPEG alone; the hourly job tries again."""
    import logging

    from PIL import Image

    if not image.file or image.renditions:
        return False
    storage = image.file.storage
    try:
        # Only the server's own cleaned JPEG, under the same pixel cap as an
        # upload (0.92.0 review): never another format from the file store.
        Image.MAX_IMAGE_PIXELS = MAX_PIXELS
        with image.file.open("rb") as fh, Image.open(fh, formats=["JPEG"]) as src:
            if src.width * src.height > MAX_PIXELS:
                raise ValueError("picture too large")
            src.load()
            src = src.convert("RGB")
            widths = rendition_widths(src.width)
            for width in widths:
                size = (width, max(1, round(src.height * width / src.width)))
                img = src if size == src.size else src.resize(size, Image.Resampling.LANCZOS)
                for fmt, (pil_format, _type, options) in RENDITION_FORMATS.items():
                    out = io.BytesIO()
                    img.save(out, pil_format, **options)
                    name = rendition_name(image, fmt, width)
                    if storage.exists(name):
                        storage.delete(name)
                    saved = storage.save(name, ContentFile(out.getvalue()))
                    if saved != name:
                        raise OSError("The file store renamed a copy.")
    except Exception as exc:  # the JPEG keeps working; never break an upload
        logging.getLogger(__name__).warning(
            "Sign-in background copies not made: %s", type(exc).__name__
        )
        return False
    image.renditions = widths
    image.save(update_fields=["renditions"])
    return True


def make_missing_renditions() -> int:
    """Make the copies for the pictures in use that have none yet (a picture
    uploaded before 0.90.x, or one whose copies failed). Returns how many."""
    return sum(1 for image in current_backgrounds().values() if image and make_renditions(image))


def rendition_keys() -> set[str]:
    """Every stored copy's key, so the clean-up of files no record refers to
    (``core.backups.referenced_files``) keeps them."""
    keys = set()
    for image in LoginBackground.objects.exclude(file="").exclude(renditions=[]):
        for width in image.renditions:
            keys.update(rendition_name(image, fmt, width) for fmt in RENDITION_FORMATS)
    return keys


def rendition_file(image: LoginBackground, fmt: str, width: int):
    """(open file, content type) of one copy, or None when it does not exist."""
    if fmt not in RENDITION_FORMATS or width not in (image.renditions or []):
        return None
    try:
        return image.file.storage.open(rendition_name(image, fmt, width), "rb"), (
            RENDITION_FORMATS[fmt][1]
        )
    except (OSError, ValueError):
        return None


def background_sources(image: LoginBackground) -> dict:
    """What the page's ``<picture>`` needs for one picture: the JPEG's URL,
    a ``srcset`` per format (empty without copies) and ``sizes``. The
    picture covers the screen (``object-fit: cover``), so on a screen taller
    than the picture's shape it is drawn wider than the screen."""
    url = reverse("login_background_image", args=[image.pk])
    srcsets = {}
    for fmt in RENDITION_FORMATS:
        srcsets[fmt] = ", ".join(
            f"{reverse('login_background_rendition', args=[image.pk, w, fmt])} {w}w"
            for w in image.renditions or []
        )
    ratio = image.width / image.height if image.width and image.height else 16 / 9
    return {
        "url": url,
        "avif": srcsets.get("avif", ""),
        "webp": srcsets.get("webp", ""),
        "sizes": f"max(100vw, {round(ratio * 100)}vh)",
    }


# --- The logo (D126) ---------------------------------------------------------------------

MAX_LOGO_BYTES = 2 * 1024 * 1024
MAX_SVG_BYTES = 200 * 1024
LOGO_MAX_SIDE = 1024
LOGO_TYPES = {"svg", "png", "jpg", "jpeg"}
STATIC_DIR = Path(__file__).resolve().parent.parent / "static" / "img"
DEFAULT_SVG, DEFAULT_PNG = "logo-default.svg", "logo-default.png"
ICON_SIZES = (32, 180, 192, 512)

_SVG = "http://www.w3.org/2000/svg"
# Elements that run code, fetch things or embed other documents: a file with
# any of them is refused outright, never quietly cleaned.
_SVG_REFUSED = frozenset(
    {
        "script", "foreignobject", "iframe", "object", "embed", "use", "image", "a",
        "animate", "animatetransform", "animatemotion", "set", "style", "link",
        "video", "audio", "canvas", "handler", "listener", "feimage", "mpath",
    }
)  # fmt: skip
# Shapes and gradients only; anything else (metadata, editor leftovers, filters)
# is dropped.
_SVG_ALLOWED = frozenset(
    {
        "svg", "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
        "defs", "lineargradient", "radialgradient", "stop", "title", "desc", "clippath",
        "text", "tspan",
    }
)  # fmt: skip
_SVG_ATTRS = frozenset(
    {
        "d", "x", "y", "width", "height", "cx", "cy", "r", "rx", "ry", "x1", "y1", "x2", "y2",
        "fx", "fy", "points", "transform", "viewbox", "preserveaspectratio", "id", "offset",
        "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
        "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset", "opacity",
        "fill-opacity", "stroke-opacity", "fill-rule", "clip-rule", "clip-path", "stop-color",
        "stop-opacity", "gradientunits", "gradienttransform", "spreadmethod", "style",
        "font-family", "font-size", "font-weight", "font-style", "text-anchor", "letter-spacing",
        "dominant-baseline", "clippathunits", "version", "xmlns",
    }
)  # fmt: skip
_STYLE_PROPS = frozenset(_SVG_ATTRS - {"id", "style", "d", "points", "version", "xmlns", "viewbox"})
_BAD_VALUE = re.compile(r"javascript:|data:|vbscript:|expression\s*\(|@import|[<>&\\]", re.I)
_URL = re.compile(r"url\(\s*#[\w.-]+\s*\)", re.I)


def _safe_value(value: str) -> bool:
    if _BAD_VALUE.search(value):
        return False
    remainder = _URL.sub("", value)
    return "url(" not in remainder.lower() and "http" not in remainder.lower()


def _clean_style(value: str) -> str:
    kept = []
    for declaration in value.split(";"):
        name, _, val = declaration.partition(":")
        name, val = name.strip().lower(), val.strip()
        if name in _STYLE_PROPS and val:
            if not _safe_value(val):
                raise BrandingError("That SVG contains an unsafe value and was not used.")
            kept.append(f"{name}:{val}")
    return ";".join(kept)


def _number(text: str) -> float | None:
    match = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*(px)?\s*", text or "")
    return float(match.group(1)) if match else None


def _drop(element) -> None:
    parent = element.getparent()
    if parent is not None:
        parent.remove(element)


def sanitize_svg(data: bytes) -> tuple[bytes, int, int]:
    """A logo SVG made safe: (clean bytes, width, height). Script-bearing,
    linking or embedding files are refused; unknown elements and attributes
    are dropped; only the shapes, gradients and presentation attributes a
    logo needs are kept."""
    from lxml import etree

    if len(data) > MAX_SVG_BYTES:
        raise BrandingError(f"An SVG logo must be {MAX_SVG_BYTES // 1024} KB or smaller.")
    lowered = data.lower()
    if b"<!doctype" in lowered or b"<!entity" in lowered:
        raise BrandingError("That SVG uses a document type or entities and was not used.")
    head = data.lstrip()[:200].lower()
    if not (head.startswith(b"<?xml") or head.startswith(b"<svg") or head.startswith(b"<!--")):
        raise BrandingError("That file is not an SVG picture.")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
    )
    try:
        root = etree.fromstring(data, parser)
    except etree.XMLSyntaxError as exc:
        raise BrandingError("That SVG could not be read.") from exc
    if not isinstance(root.tag, str) or root.tag != f"{{{_SVG}}}svg":
        raise BrandingError("That file is not an SVG picture.")
    count = 0
    for element in list(root.iter()):
        count += 1
        if count > 3000:
            raise BrandingError("That SVG is too complex for a logo.")
        if not isinstance(element.tag, str):
            continue
        namespace, _, local = element.tag.rpartition("}")
        local = local.lower()
        if local in _SVG_REFUSED:
            raise BrandingError(
                f"That SVG contains a <{local}> element (scripts, links and embedded "
                "files are not allowed) and was not used."
            )
        if namespace != f"{{{_SVG}":
            _drop(element)  # editor leftovers (inkscape:, sodipodi:, rdf:)
            continue
        if local not in _SVG_ALLOWED:
            _drop(element)
            continue
        for key in list(element.attrib):
            value = element.attrib[key]
            attr_ns, _, attr = key.rpartition("}")
            attr = attr.lower()
            if attr.startswith("on") or attr == "href":
                raise BrandingError("That SVG contains scripts or links and was not used.")
            if attr_ns or attr not in _SVG_ATTRS:
                del element.attrib[key]
                continue
            if attr == "style":
                cleaned = _clean_style(value)
                if cleaned:
                    element.attrib[key] = cleaned
                else:
                    del element.attrib[key]
            elif not _safe_value(value):
                raise BrandingError("That SVG contains an unsafe value and was not used.")
        if local in ("text", "tspan"):
            element.text = (element.text or "")[:200]
    etree.cleanup_namespaces(root)
    for key in list(root.attrib):
        if key.lower() in ("width", "height") and _number(root.attrib[key]) is None:
            del root.attrib[key]  # percentages and units: the viewBox sizes it
    view = root.attrib.get("viewBox", "")
    parts = re.split(r"[ ,]+", view.strip()) if view else []
    try:
        width, height = (float(parts[2]), float(parts[3])) if len(parts) == 4 else (0.0, 0.0)
    except ValueError:
        width = height = 0.0
    if width <= 0 or height <= 0:
        width = _number(root.attrib.get("width", "")) or 0.0
        height = _number(root.attrib.get("height", "")) or 0.0
        if not width or not height:
            raise BrandingError("That SVG needs a viewBox (or a width and a height).")
        root.attrib["viewBox"] = f"0 0 {width:g} {height:g}"
    if not 0 < width <= 100000 or not 0 < height <= 100000:
        raise BrandingError("That SVG's size is not usable.")
    clean = etree.tostring(root, encoding="utf-8", xml_declaration=False)
    return clean, round(width), round(height)


def _reencode_png(uploaded) -> tuple[bytes, int, int]:
    """A fresh PNG (alpha kept, no metadata) at most ``LOGO_MAX_SIDE`` wide or high."""
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        uploaded.seek(0)
        with Image.open(uploaded) as img:
            if img.format not in ("JPEG", "PNG"):
                raise BrandingError("Use an SVG, PNG or JPEG picture.")
            img.load()
            img = ImageOps.exif_transpose(img).convert("RGBA")
            img.thumbnail((LOGO_MAX_SIDE, LOGO_MAX_SIDE))
            out = io.BytesIO()
            img.save(out, "PNG", optimize=True)
            return out.getvalue(), img.width, img.height
    except BrandingError:
        raise
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise BrandingError("That picture could not be read. Try an SVG, PNG or JPEG.") from exc


def _checked_raster(uploaded, what: str) -> tuple[bytes, int, int]:
    if uploaded.size > MAX_LOGO_BYTES:
        raise BrandingError(f"The {what} must be {MAX_LOGO_BYTES // (1024 * 1024)} MB or smaller.")
    try:
        check_upload(uploaded, allowed={"png", "jpg", "jpeg"})
    except UploadRejected as exc:
        raise BrandingError(str(exc)) from exc
    _scan_gate(uploaded)
    return _reencode_png(uploaded)


def set_logo(
    uploaded,
    *,
    raster=None,
    includes_name: bool = False,
    actor,
    request=None,
) -> BrandLogo:
    """Use ``uploaded`` (SVG, PNG or JPEG) as the logo. An SVG may come with
    ``raster`` (PNG or JPEG), the picture letters, PDFs and emails use."""
    require(actor, "branding.manage")
    name = (getattr(uploaded, "name", "") or "").lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""
    if ext not in LOGO_TYPES:
        raise BrandingError("Use an SVG, PNG or JPEG picture.")
    row = BrandLogo(includes_name=bool(includes_name), uploaded_by=actor)
    if ext == "svg":
        if uploaded.size > MAX_SVG_BYTES:
            raise BrandingError(f"An SVG logo must be {MAX_SVG_BYTES // 1024} KB or smaller.")
        uploaded.seek(0)
        raw = uploaded.read(MAX_SVG_BYTES + 1)
        uploaded.seek(0)
        clean, width, height = sanitize_svg(raw)
        _scan_gate(uploaded)
        row.content_type, row.width, row.height = "image/svg+xml", width, height
        row.file.save("logo.svg", ContentFile(clean), save=False)
        if raster is not None:
            png, _w, _h = _checked_raster(raster, "picture for letters and email")
            row.raster.save("logo.png", ContentFile(png), save=False)
    else:
        if raster is not None:
            raise BrandingError("The extra picture for letters is only for an SVG logo.")
        png, width, height = _checked_raster(uploaded, "logo")
        row.content_type, row.width, row.height = "image/png", width, height
        row.file.save("logo.png", ContentFile(png), save=False)
    row.save()
    _forget_logo()
    record_event(
        "branding.logo_set",
        actor=actor,
        request=request,
        target=row,
        metadata={
            "kind": "svg" if row.content_type == "image/svg+xml" else "png",
            "width": row.width,
            "height": row.height,
            "includes_name": row.includes_name,
            "has_raster": bool(row.raster),
        },
    )
    return row


def clear_logo(*, actor, request=None) -> BrandLogo:
    """Back to the default logo; the earlier ones stay in the history."""
    require(actor, "branding.manage")
    row = BrandLogo.objects.create(uploaded_by=actor)
    _forget_logo()
    record_event("branding.logo_removed", actor=actor, request=request, target=row, metadata={})
    return row


@dataclasses.dataclass(frozen=True)
class _Current:
    pk: int | None  # None: the default logo
    content_type: str
    width: int
    height: int
    includes_name: bool
    has_raster: bool  # a PNG exists for letters, emails and app icons


_DEFAULT = _Current(None, "image/svg+xml", 64, 64, False, True)
_cached: dict = {"value": None, "until": 0.0}
_TTL = 30.0


def _forget_logo() -> None:
    """Drop the remembered choice (after a change, and between tests)."""
    _cached["value"] = None
    _cached["until"] = 0.0
    _rendered.clear()


# The public logo and icon addresses serve these (EXP-003): each picture is
# read and drawn once per logo and process, then served from memory, so
# repeated anonymous requests (any query string) do no file or image work. A
# new or removed logo is a new row, hence a new key.
_rendered: dict = {}
_RENDERED_MAX = 16
_NONE = object()


def rendered(what: str):
    """(body, content type, ETag) of ``what``: "logo", "png" (None when an SVG
    logo came without one) or "icon-<size>"."""
    import hashlib

    cur = _current()
    key = (cur.pk, what)
    hit = _rendered.get(key)
    if hit is None:
        if what == "logo":
            body, content_type = logo_bytes(), cur.content_type
        elif what == "png":
            body, content_type = logo_png(), "image/png"
        elif what.startswith("icon-") and what[5:].isdigit():
            body, content_type = icon_png(int(what[5:])), "image/png"
        else:
            raise ValueError("Unknown picture.")
        if body is None:
            hit = _NONE
        else:
            hit = (body, content_type, f'"{hashlib.sha256(body).hexdigest()[:32]}"')
        if len(_rendered) >= _RENDERED_MAX:
            _rendered.clear()
        _rendered[key] = hit
    return None if hit is _NONE else hit


def _current() -> _Current:
    now = time.monotonic()
    if _cached["value"] is None or now >= _cached["until"]:
        try:
            with transaction.atomic():  # an error page must still draw when the database is down
                row = BrandLogo.objects.first()
        except (DatabaseError, RuntimeError):  # no database (or a test that has none)
            return _DEFAULT
        if row is None or not row.file:
            value = _DEFAULT
        else:
            png = row.content_type == "image/png"
            value = _Current(
                row.pk,
                row.content_type,
                row.width,
                row.height,
                row.includes_name,
                png or bool(row.raster),
            )
        _cached["value"], _cached["until"] = value, now + _TTL
    return _cached["value"]


def current_logo() -> BrandLogo | None:
    """The uploaded logo row in use, or None while the default is used."""
    cur = _current()
    return BrandLogo.objects.filter(pk=cur.pk).first() if cur.pk else None


@dataclasses.dataclass(frozen=True)
class Logo:
    """What a page, email or PDF needs to show the logo. ``kind`` "mark" is the
    picture alone; "lockup" puts the association's name, as text, beside it
    (unless the uploaded picture already contains the name)."""

    kind: str
    name: str
    url: str  # a path on the portal, e.g. /branding/logo/?v=3
    content_type: str
    width: int
    height: int
    is_default: bool
    includes_name: bool
    has_raster: bool

    @property
    def show_name(self) -> bool:
        return self.kind == "lockup" and not self.includes_name

    @property
    def absolute_url(self) -> str:
        return f"{settings.PORTAL_BASE_URL}{self.url}"

    def data(self) -> bytes:
        return logo_bytes()

    def data_uri(self) -> str:
        return f"data:{self.content_type};base64,{base64.b64encode(logo_bytes()).decode()}"


def logo(kind: str = "lockup") -> Logo:
    """The logo in use: the uploaded one, else the default leaf mark."""
    if kind not in ("mark", "lockup"):
        raise ValueError(
            "kind is 'mark' or 'lockup'"  # us-english: keep (names the argument)
        )
    cur = _current()
    return Logo(
        kind=kind,
        name=settings.SITE_NAME,
        url=reverse("branding_logo") + (f"?v={cur.pk}" if cur.pk else ""),
        content_type=cur.content_type,
        width=cur.width,
        height=cur.height,
        is_default=cur.pk is None,
        includes_name=cur.includes_name,
        has_raster=cur.has_raster,
    )


def _read(field) -> bytes:
    with field.open("rb") as fh:
        return fh.read()


def logo_bytes() -> bytes:
    """The logo file as served (sanitised SVG, PNG, or the default SVG)."""
    row = current_logo()
    if row is None:
        return (STATIC_DIR / DEFAULT_SVG).read_bytes()
    return _read(row.file)


def logo_png() -> bytes | None:
    """The logo as PNG bytes for letters, PDFs and emails (the uploaded
    raster, else the default's). None for an SVG logo that came with no PNG:
    callers then print the association's name only."""
    row = current_logo()
    if row is None:
        return (STATIC_DIR / DEFAULT_PNG).read_bytes()
    if row.content_type == "image/png":
        return _read(row.file)
    return _read(row.raster) if row.raster else None


def logo_pixels(max_px: int = 1024):
    """(width, height, RGB bytes, alpha bytes) of the PNG logo for the PDF
    writer, at its stored full resolution: scaled down (Lanczos) only when
    longer than ``max_px``, never up; None if there is no PNG. Transparent
    areas are kept in the alpha channel."""
    png = logo_png()
    if png is None:
        return None
    from PIL import Image

    with Image.open(io.BytesIO(png)) as img:
        img = img.convert("RGBA")
        img.thumbnail((max_px, max_px), Image.LANCZOS)
        return img.width, img.height, img.convert("RGB").tobytes(), img.getchannel("A").tobytes()


def pdf_logo():
    """The logo for a PDF letterhead (``core.pdf.letterhead``, 0.52.0):
    ("svg", sanitised SVG bytes, includes_name) when the logo in use is an SVG
    (the default leaf too), so it prints as vector drawing; ("png", pixels
    from ``logo_pixels()``, includes_name) for a picture; None without one.
    The stored SVG goes through ``sanitize_svg`` again before it is drawn (D126)."""
    cur = _current()
    if cur.content_type == "image/svg+xml":
        try:
            clean, _w, _h = sanitize_svg(logo_bytes())
        except BrandingError:
            clean = None
        if clean is not None:
            return ("svg", clean, cur.includes_name)
    pixels = logo_pixels()
    return ("png", pixels, cur.includes_name) if pixels is not None else None


def icon_png(size: int) -> bytes:
    """A square PNG icon of ``size`` pixels (the logo centred on a transparent
    square, or the default mark) for the favicon, app icons and the manifest."""
    if size not in ICON_SIZES:
        raise ValueError("Unsupported icon size.")
    from PIL import Image

    png = logo_png() or (STATIC_DIR / DEFAULT_PNG).read_bytes()
    with Image.open(io.BytesIO(png)) as img:
        img = img.convert("RGBA")
        img.thumbnail((size, size), Image.LANCZOS)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        canvas.alpha_composite(img, ((size - img.width) // 2, (size - img.height) // 2))
        out = io.BytesIO()
        canvas.save(out, "PNG", optimize=True)
        return out.getvalue()


def has_custom_icons() -> bool:
    """Whether the app icons come from an uploaded logo with a PNG (an SVG
    logo with no PNG keeps the default app icons)."""
    cur = _current()
    return cur.pk is not None and cur.has_raster


def email_logo() -> dict | None:
    """What an HTML email needs: {"png": bytes, "cid": ..., "url": absolute
    URL of the picture, "width": px, "height": px} or None when there is no
    PNG. Attach ``png`` inline with Content-ID ``<cid>`` (clients that block
    remote images still show it); ``url`` is the fallback."""
    png = logo_png()
    if png is None:
        return None
    cur = _current()
    return {
        "png": png,
        "cid": "site-logo",
        "url": f"{settings.PORTAL_BASE_URL}{reverse('branding_logo')}?png=1"
        + (f"&v={cur.pk}" if cur.pk else ""),
        "width": cur.width,
        "height": cur.height,
    }


def attach_email_logo(message) -> str | None:
    """Attach the logo's PNG inline to a Django ``EmailMultiAlternatives`` and
    return the ``src`` to use in its HTML (``cid:site-logo``); if there is no
    PNG logo, return None and print the association's name only. Inline, so
    mail programs that block remote pictures still show it (no third-party
    hosting, no tracking). ``email_logo()["url"]`` is the portal address of the
    same picture, for a program that cannot use an inline part."""
    from email.mime.image import MIMEImage

    data = email_logo()
    if data is None:
        return None
    part = MIMEImage(data["png"], _subtype="png")
    part.add_header("Content-ID", f"<{data['cid']}>")
    part.add_header("Content-Disposition", "inline", filename="logo.png")
    message.mixed_subtype = "related"
    message.attach(part)
    return f"cid:{data['cid']}"
