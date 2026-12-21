"""The association's SVG logo as PDF drawing operators (the letterhead, 0.52.0).

The portal ships no SVG renderer (D126), so a sanitised SVG logo is turned
into a short list of drawing steps here: paths (lines, curves and arcs as
Bezier curves), rectangles, circles, ellipses, lines, polylines and polygons,
with their fill and stroke colours, widths, opacities and transforms, and
plain text in the PDF's own Helvetica. Gradients print as their average
colour; clip paths, filters and anything else are left out.

Only numbers leave this module, plus the text of a ``<text>`` element, which
``core.pdf`` escapes like every other text. The input is the logo as stored
(already sanitised by ``community.branding.sanitize_svg``, which the caller
runs again), parsed with entities, DTDs and the network off.
"""

from __future__ import annotations

import math
import re

_SVG = "{http://www.w3.org/2000/svg}"
MAX_STEPS = 20000  # a logo needs far fewer; a bigger drawing is refused

_NAMED = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "orange": (255, 165, 0),
    "purple": (128, 0, 128),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "silver": (192, 192, 192),
    "maroon": (128, 0, 0),
    "navy": (0, 0, 128),
    "teal": (0, 128, 128),
    "olive": (128, 128, 0),
    "lime": (0, 255, 0),
    "aqua": (0, 255, 255),
    "fuchsia": (255, 0, 255),
    "brown": (165, 42, 42),
    "darkgreen": (0, 100, 0),
    "forestgreen": (34, 139, 34),
    "gold": (255, 215, 0),
}
_INHERITED = {
    "fill": "#000000",
    "fill-opacity": "1",
    "fill-rule": "nonzero",
    "stroke": "none",
    "stroke-opacity": "1",
    "stroke-width": "1",
    "stroke-linecap": "butt",
    "stroke-linejoin": "miter",
    "stroke-miterlimit": "4",
    "font-size": "16",
    "font-weight": "normal",
    "text-anchor": "start",
}
_CAP = {"butt": 0, "round": 1, "square": 2}
_JOIN = {"miter": 0, "round": 1, "bevel": 2}
_NUMBER = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_SKIP = {"defs", "clippath", "lineargradient", "radialgradient", "stop", "title", "desc"}


class SvgError(ValueError):
    """The SVG cannot be drawn as vector operators (too complex or unreadable)."""


def _float(text, default: float = 0.0) -> float:
    match = _NUMBER.match((text or "").strip())
    if not match:
        return default
    value = float(match.group(0))
    if not math.isfinite(value):
        raise SvgError("A number is out of range.")
    return value


def _numbers(text: str) -> list[float]:
    out = [float(n) for n in _NUMBER.findall(text or "")]
    if any(not math.isfinite(n) for n in out):
        raise SvgError("A number is out of range.")
    return out


def _color(value: str, gradients: dict) -> tuple[float, float, float] | None:
    """(r, g, b) from 0 to 1, or None for no paint."""
    value = (value or "").strip().lower()
    if value in ("", "none", "transparent"):
        return None
    if value.startswith("url("):
        match = re.match(r"url\(\s*#([^)\s]+)\s*\)", value)
        return gradients.get(match.group(1)) if match else None
    if value == "currentcolor":
        return (0.0, 0.0, 0.0)
    if value.startswith("#"):
        digits = value[1:]
        if len(digits) in (3, 4):
            digits = "".join(c * 2 for c in digits[:3])
        if len(digits) in (6, 8) and re.fullmatch(r"[0-9a-f]+", digits):
            return tuple(int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4))
        return None
    if value.startswith("rgb"):
        parts = re.findall(r"([-+]?[0-9.]+)(%?)", value)[:3]
        if len(parts) == 3:
            return tuple(max(0.0, min(1.0, float(n) / (100 if pct else 255))) for n, pct in parts)
        return None
    rgb = _NAMED.get(value)
    return tuple(c / 255 for c in rgb) if rgb else None


def _unit(value: str) -> float:
    return max(0.0, min(1.0, _float(value, 1.0)))


def _style(element, inherited: dict) -> dict:
    style = dict(inherited)
    for key in _INHERITED:
        if key in element.attrib:
            style[key] = element.attrib[key]
    style["opacity"] = element.attrib.get("opacity", "1")
    for declaration in (element.attrib.get("style") or "").split(";"):
        name, _, value = declaration.partition(":")
        name, value = name.strip().lower(), value.strip()
        if name in _INHERITED or name == "opacity":
            style[name] = value
    return style


_TRANSFORM = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)")


def _transform(text: str) -> list[float] | None:
    """The SVG transform list as one matrix [a b c d e f], or None."""
    if not text:
        return None
    m = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]

    def mul(n):
        a, b, c, d, e, f = m
        a2, b2, c2, d2, e2, f2 = n
        m[:] = [
            a * a2 + c * b2,
            b * a2 + d * b2,
            a * c2 + c * d2,
            b * c2 + d * d2,
            a * e2 + c * f2 + e,
            b * e2 + d * f2 + f,
        ]

    for name, args in _TRANSFORM.findall(text):
        v = _numbers(args)
        if name == "matrix" and len(v) == 6:
            mul(v)
        elif name == "translate" and v:
            mul([1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0])
        elif name == "scale" and v:
            mul([v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0])
        elif name == "rotate" and v:
            r = math.radians(v[0])
            cos, sin = math.cos(r), math.sin(r)
            if len(v) == 3:
                mul([1, 0, 0, 1, v[1], v[2]])
            mul([cos, sin, -sin, cos, 0, 0])
            if len(v) == 3:
                mul([1, 0, 0, 1, -v[1], -v[2]])
        elif name == "skewX" and v:
            mul([1, 0, math.tan(math.radians(v[0])), 1, 0, 0])
        elif name == "skewY" and v:
            mul([1, math.tan(math.radians(v[0])), 0, 1, 0, 0])
    if any(not math.isfinite(x) for x in m):
        raise SvgError("A transform is out of range.")
    return m


# --- Shapes as path steps ---------------------------------------------------------------

_K = 0.5522847498  # a quarter circle as one cubic Bezier curve


def _ellipse(cx, cy, rx, ry) -> list[tuple]:
    kx, ky = rx * _K, ry * _K
    return [
        ("m", cx + rx, cy),
        ("c", cx + rx, cy + ky, cx + kx, cy + ry, cx, cy + ry),
        ("c", cx - kx, cy + ry, cx - rx, cy + ky, cx - rx, cy),
        ("c", cx - rx, cy - ky, cx - kx, cy - ry, cx, cy - ry),
        ("c", cx + kx, cy - ry, cx + rx, cy - ky, cx + rx, cy),
        ("h",),
    ]


def _rect(x, y, w, h, rx, ry) -> list[tuple]:
    if w <= 0 or h <= 0:
        return []
    rx, ry = min(rx, w / 2), min(ry, h / 2)
    if rx <= 0 or ry <= 0:
        return [("m", x, y), ("l", x + w, y), ("l", x + w, y + h), ("l", x, y + h), ("h",)]
    kx, ky = rx * _K, ry * _K
    return [
        ("m", x + rx, y),
        ("l", x + w - rx, y),
        ("c", x + w - rx + kx, y, x + w, y + ry - ky, x + w, y + ry),
        ("l", x + w, y + h - ry),
        ("c", x + w, y + h - ry + ky, x + w - rx + kx, y + h, x + w - rx, y + h),
        ("l", x + rx, y + h),
        ("c", x + rx - kx, y + h, x, y + h - ry + ky, x, y + h - ry),
        ("l", x, y + ry),
        ("c", x, y + ry - ky, x + rx - kx, y, x + rx, y),
        ("h",),
    ]


def _arc(x1, y1, rx, ry, angle, large, sweep, x2, y2) -> list[tuple]:
    """An SVG elliptical arc as cubic Bezier curves (SVG 1.1 appendix F.6)."""
    if (x1, y1) == (x2, y2):
        return []
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0:
        return [("l", x2, y2)]
    phi = math.radians(angle % 360)
    cos, sin = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cos * dx + sin * dy, -sin * dx + cos * dy
    scale = (x1p / rx) ** 2 + (y1p / ry) ** 2
    if scale > 1:
        rx, ry = rx * math.sqrt(scale), ry * math.sqrt(scale)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx = cos * cxp - sin * cyp + (x1 + x2) / 2
    cy = sin * cxp + cos * cyp + (y1 + y2) / 2

    def angle_of(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    start = angle_of(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    delta = angle_of((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and delta > 0:
        delta -= 2 * math.pi
    elif sweep and delta < 0:
        delta += 2 * math.pi
    pieces = max(1, math.ceil(abs(delta) / (math.pi / 2) - 1e-9))
    step = delta / pieces
    t = 4 / 3 * math.tan(step / 4)
    out = []

    def point(a):
        ex, ey = rx * math.cos(a), ry * math.sin(a)
        return cos * ex - sin * ey + cx, sin * ex + cos * ey + cy

    def deriv(a):
        ex, ey = -rx * math.sin(a), ry * math.cos(a)
        return cos * ex - sin * ey, sin * ex + cos * ey

    a = start
    for _ in range(pieces):
        b = a + step
        p0, p3 = point(a), point(b)
        d0, d3 = deriv(a), deriv(b)
        out.append(
            (
                "c",
                p0[0] + t * d0[0],
                p0[1] + t * d0[1],
                p3[0] - t * d3[0],
                p3[1] - t * d3[1],
                p3[0],
                p3[1],
            )
        )
        a = b
    out[-1] = (*out[-1][:5], x2, y2)
    return out


_PATH_TOKEN = re.compile(r"[MmLlHhVvCcSsQqTtAaZz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_ARGS = {"m": 2, "l": 2, "h": 1, "v": 1, "c": 6, "s": 4, "q": 4, "t": 2, "a": 7, "z": 0}


def _path(d: str) -> list[tuple]:
    """The ``d`` attribute as m / l / c / h steps in user units."""
    tokens = _PATH_TOKEN.findall(d or "")
    out: list[tuple] = []
    i, cmd = 0, None
    x = y = sx = sy = 0.0
    last_c = last_q = None  # the previous control point, for S and T
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                out.append(("h",))
                x, y = sx, sy
                last_c = last_q = None
                continue
        if cmd is None:
            raise SvgError("A path must start with a command.")
        if cmd in "Zz":
            # A number straight after a close-path has no command (CodeRabbit
            # sweep: "M0 0Z0" looped for ever).
            raise SvgError("A number follows a close-path command.")
        n = _ARGS[cmd.lower()]
        if cmd in "Aa":
            # Flags may be written without separators ("a1 1 0 01 5 5").
            args: list[float] = []
            while len(args) < 7 and i < len(tokens) and not tokens[i].isalpha():
                tok = tokens[i]
                if len(args) in (3, 4) and len(tok) > 1 and tok[0] in "01":
                    args.append(float(tok[0]))
                    tokens[i] = tok[1:]
                    continue
                args.append(float(tok))
                i += 1
            if len(args) < 7:
                break
        else:
            if i + n > len(tokens) or any(t.isalpha() for t in tokens[i : i + n]):
                break
            args = [float(t) for t in tokens[i : i + n]]
            i += n
        if any(not math.isfinite(a) for a in args):
            raise SvgError("A number is out of range.")
        rel = cmd.islower()
        c = cmd.lower()
        ox, oy = (x, y) if rel else (0.0, 0.0)
        if c == "m":
            x, y = ox + args[0], oy + args[1]
            sx, sy = x, y
            out.append(("m", x, y))
            cmd = "l" if rel else "L"  # further pairs are lines
            last_c = last_q = None
        elif c == "l":
            x, y = ox + args[0], oy + args[1]
            out.append(("l", x, y))
            last_c = last_q = None
        elif c == "h":
            x = (x if rel else 0.0) + args[0]
            out.append(("l", x, y))
            last_c = last_q = None
        elif c == "v":
            y = (y if rel else 0.0) + args[0]
            out.append(("l", x, y))
            last_c = last_q = None
        elif c in "cs":
            if c == "c":
                x1, y1 = ox + args[0], oy + args[1]
                rest = args[2:]
            else:
                x1, y1 = (2 * x - last_c[0], 2 * y - last_c[1]) if last_c else (x, y)
                rest = args
            x2, y2 = ox + rest[0], oy + rest[1]
            x, y = ox + rest[2], oy + rest[3]
            out.append(("c", x1, y1, x2, y2, x, y))
            last_c, last_q = (x2, y2), None
        elif c in "qt":
            if c == "q":
                qx, qy = ox + args[0], oy + args[1]
                ex, ey = ox + args[2], oy + args[3]
            else:
                qx, qy = (2 * x - last_q[0], 2 * y - last_q[1]) if last_q else (x, y)
                ex, ey = ox + args[0], oy + args[1]
            out.append(
                (
                    "c",
                    x + 2 / 3 * (qx - x),
                    y + 2 / 3 * (qy - y),
                    ex + 2 / 3 * (qx - ex),
                    ey + 2 / 3 * (qy - ey),
                    ex,
                    ey,
                )
            )
            x, y = ex, ey
            last_q, last_c = (qx, qy), None
        elif c == "a":
            ex, ey = ox + args[5], oy + args[6]
            out += _arc(x, y, args[0], args[1], args[2], bool(args[3]), bool(args[4]), ex, ey)
            x, y = ex, ey
            last_c = last_q = None
        if len(out) > MAX_STEPS:
            raise SvgError("That logo is too complex to draw.")
    return out


def _points(text: str, close: bool) -> list[tuple]:
    v = _numbers(text)
    pairs = list(zip(v[0::2], v[1::2], strict=False))
    if len(pairs) < 2:
        return []
    out = [("m", *pairs[0])] + [("l", *p) for p in pairs[1:]]
    return [*out, ("h",)] if close else out


def _shape(local: str, el) -> list[tuple]:
    a = el.attrib
    if local == "path":
        return _path(a.get("d", ""))
    if local == "rect":
        rx, ry = a.get("rx"), a.get("ry")
        rx_v = _float(rx if rx is not None else ry)
        ry_v = _float(ry if ry is not None else rx)
        return _rect(
            _float(a.get("x")), _float(a.get("y")), _float(a.get("width")),
            _float(a.get("height")), rx_v, ry_v,
        )  # fmt: skip
    if local == "circle":
        r = _float(a.get("r"))
        return _ellipse(_float(a.get("cx")), _float(a.get("cy")), r, r) if r > 0 else []
    if local == "ellipse":
        rx, ry = _float(a.get("rx")), _float(a.get("ry"))
        if rx <= 0 or ry <= 0:
            return []
        return _ellipse(_float(a.get("cx")), _float(a.get("cy")), rx, ry)
    if local == "line":
        return [
            ("m", _float(a.get("x1")), _float(a.get("y1"))),
            ("l", _float(a.get("x2")), _float(a.get("y2"))),
        ]
    if local == "polyline":
        return _points(a.get("points", ""), close=False)
    if local == "polygon":
        return _points(a.get("points", ""), close=True)
    return []


def _gradients(root) -> dict:
    """Each gradient's average stop colour: what it prints as."""
    out = {}
    for el in root.iter(f"{_SVG}linearGradient", f"{_SVG}radialGradient"):
        colors = []
        for stop in el.iter(f"{_SVG}stop"):
            value = stop.attrib.get("stop-color") or ""
            for declaration in (stop.attrib.get("style") or "").split(";"):
                name, _, v = declaration.partition(":")
                if name.strip().lower() == "stop-color":
                    value = v.strip()
            rgb = _color(value or "#000000", {})
            if rgb:
                colors.append(rgb)
        if colors and el.attrib.get("id"):
            out[el.attrib["id"]] = tuple(sum(c[i] for c in colors) / len(colors) for i in range(3))
    return out


def _paint(steps: list[tuple], style: dict, opacity: float, gradients: dict) -> list[tuple]:
    if not steps:
        return []
    fill = _color(style["fill"], gradients)
    stroke = _color(style["stroke"], gradients)
    width = max(0.0, _float(style["stroke-width"], 1.0))
    if stroke is not None and width == 0:
        stroke = None
    if fill is None and stroke is None:
        return []
    fa = _unit(style["fill-opacity"]) * opacity
    sa = _unit(style["stroke-opacity"]) * opacity
    out: list[tuple] = [("q",)]
    if fa < 1 or sa < 1:
        out.append(("gs", round(fa, 2), round(sa, 2)))
    if fill is not None:
        out.append(("rg", *fill))
    if stroke is not None:
        out += [
            ("RG", *stroke),
            ("w", width),
            ("J", _CAP.get(style["stroke-linecap"].strip(), 0)),
            ("j", _JOIN.get(style["stroke-linejoin"].strip(), 0)),
            ("M", max(1.0, _float(style["stroke-miterlimit"], 4.0))),
        ]
    out += steps
    evenodd = style["fill-rule"].strip() == "evenodd"
    if fill is not None and stroke is not None:
        out.append(("B*",) if evenodd else ("B",))
    elif fill is not None:
        out.append(("f*",) if evenodd else ("f",))
    else:
        out.append(("S",))
    out.append(("Q",))
    return out


def _text(el, style: dict, opacity: float, gradients: dict) -> list[tuple]:
    words = " ".join("".join(el.itertext()).split())[:200]
    fill = _color(style["fill"], gradients)
    if not words or fill is None:
        return []
    xs, ys = _numbers(el.attrib.get("x", "0")), _numbers(el.attrib.get("y", "0"))
    size = max(1.0, min(_float(style["font-size"], 16.0), 1000.0))
    bold = style["font-weight"].strip() in ("bold", "bolder", "600", "700", "800", "900")
    anchor = {"middle": 0.5, "end": 1.0}.get(style["text-anchor"].strip(), 0.0)
    out: list[tuple] = [("q",)]
    fa = _unit(style["fill-opacity"]) * opacity
    if fa < 1:
        out.append(("gs", round(fa, 2), 1.0))
    x, y = (xs[0] if xs else 0.0), (ys[0] if ys else 0.0)
    out += [("rg", *fill), ("text", bold, size, x, y, anchor, words)]
    return [*out, ("Q",)]


def _walk(el, inherited: dict, opacity: float, gradients: dict, out: list) -> None:
    if not isinstance(el.tag, str) or not el.tag.startswith(_SVG):
        return
    local = el.tag[len(_SVG) :].lower()
    if local in _SKIP:
        return
    style = _style(el, inherited)
    opacity *= _unit(style.pop("opacity"))
    matrix = _transform(el.attrib.get("transform", "")) if local != "svg" else None
    if matrix:
        out += [("q",), ("cm", *matrix)]
    if local in ("svg", "g"):
        for child in el:
            _walk(child, style, opacity, gradients, out)
    elif local == "text":
        out += _text(el, style, opacity, gradients)
    else:
        out += _paint(_shape(local, el), style, opacity, gradients)
    if matrix:
        out.append(("Q",))
    if len(out) > MAX_STEPS:
        raise SvgError("That logo is too complex to draw.")


def svg_steps(data: bytes) -> tuple[tuple[float, float, float, float], tuple]:
    """((x, y, width, height) of the viewBox, drawing steps) for a sanitised SVG."""
    from lxml import etree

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
        raise SvgError("That SVG could not be read.") from exc
    if root.tag != f"{_SVG}svg":
        raise SvgError("That file is not an SVG picture.")
    view = _numbers(root.attrib.get("viewBox", ""))
    if len(view) != 4 or view[2] <= 0 or view[3] <= 0:
        w, h = _float(root.attrib.get("width")), _float(root.attrib.get("height"))
        if w <= 0 or h <= 0:
            raise SvgError("That SVG has no size.")
        view = [0.0, 0.0, w, h]
    out: list[tuple] = []
    _walk(root, dict(_INHERITED), 1.0, _gradients(root), out)
    return tuple(view), tuple(out)
