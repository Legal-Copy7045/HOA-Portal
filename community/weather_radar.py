"""Weather radar on the weather page (D-WEATHER-RADAR; owner 2026-12-20: "is there a map or
radar that can also be shown on the actual weather page?", then 2026-12-21 "can we make the
radar nicer?").

The portal draws its own radar map in the site's look, light and dark: a quiet base map of the
area around the community (state and county lines, main roads, built-up areas and towns, from
the Census Bureau's TIGERweb service), the National Weather Service's radar mosaic on top (base
reflectivity, quality-controlled, from NOAA's map server, smoothed), the community as a green
dot, and an hour's loop (seven frames ten minutes apart, the time on each) as an animated WebP.
Both sources are U.S. government works: free, no key, no account, no licence terms and no
credit rule, so the page names no one beside the map. The radar mosaic covers the lower 48
states; a location outside it shows no radar.

The worker draws it (``refresh``, on every 15-minute tick while the weather page is on, from
``community.tasks.helper_weather``) and keeps both pictures in the shared cache; the page
shows them from the portal (``weather_radar`` view), so a visitor's browser never contacts
either service, the site's CSP stays ``img-src 'self'`` and nothing waits on a service. The
base map is drawn once per location and kept 30 days. Two fixed hosts, no redirects, a size
cap on every answer, a 90-second limit on the whole draw, and every picture from NOAA must be a
PNG that Pillow decodes, or it is dropped. A loop older than 25 minutes is never shown; the
page says when it was drawn. Only the map's area leaves the portal: about 300 km across around
a center snapped to a quarter-degree grid, so not where the community is within it.
"""

from __future__ import annotations

import datetime as _dt
import http.client
import io
import json
import math
import time
import urllib.error
import urllib.parse

from core.outbound import http_request, read_within

RADAR_URL = "https://opengeo.ncep.noaa.gov/geoserver/conus/conus_bref_qcd/ows"
MAP_URL = "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/{service}/MapServer/{layer}/query"
HOSTS = ("opengeo.ncep.noaa.gov", "tigerweb.geo.census.gov")
FULL_RADAR = "https://radar.weather.gov/"
CACHE_KEY = "weather_radar_drawn"  # the place and draw time (small: the page reads it)
PICTURE_KEY = "weather_radar_picture"  # one loop a theme (only the picture's own address reads it)
MAP_KEY = "weather_radar_map"  # the drawn base map, per place (30 days)
MAP_SECONDS = 30 * 24 * 3600
W, H = 900, 600
SPAN_KM = 300
FRAMES = 7
STEP_MINUTES = 10
SCALE = 2  # the map is drawn at twice the size and scaled down (smooth lines)
TIMEOUT = 30
MAX_JSON = 6 * 1024 * 1024
MAX_PNG = 2 * 1024 * 1024
MAX_POINTS = 400_000
# Read on every worker tick (no key, no quota), so the loop is never older than this,
# whatever the board's weather interval.
EVERY_MINUTES = 15
STALE_MINUTES = 25
THEMES = ("light", "dark")


def picture_key(theme: str) -> str:
    """Each theme's loop on its own: a visitor's request loads only the one it shows
    (#419 EXP-004)."""
    return f"{PICTURE_KEY}_{theme}"


# The radar mosaic's area (the lower 48 states, with a margin).
CONUS = (23.0, 51.0, -126.0, -65.0)

# (service, layer, fields, generalization in meters): TIGERweb's layers for the base map.
LAYERS = {
    "states": ("tigerWMS_Current", 80, "", 500),
    "counties": ("tigerWMS_Current", 82, "", 400),
    "urban": ("tigerWMS_Current", 88, "", 300),
    "roads": ("Transportation", 1, "", 250),
    "places": ("tigerWMS_Current", 28, "BASENAME,AREALAND,CENTLAT,CENTLON,CBSAPCI", 2000),
}

# Colors per theme (RGBA), quiet so the radar stands out; the page's card gives the background.
STYLE = {
    "light": {
        "urban": (128, 128, 128, 34),
        "county": (120, 120, 120, 70),
        "road": (196, 140, 60, 120),
        "state": (100, 100, 100, 170),
        "dot": (110, 110, 110, 220),
        "label": (88, 88, 88, 255),
        "halo": (255, 255, 255, 170),
        "home": (31, 90, 67, 255),
        "home_ring": (255, 255, 255, 240),
        "pill": (24, 34, 29, 190),
    },
    "dark": {
        "urban": (200, 210, 205, 22),
        "county": (190, 200, 195, 55),
        "road": (214, 160, 80, 110),
        "state": (210, 215, 212, 140),
        "dot": (200, 206, 203, 220),
        "label": (208, 214, 210, 255),
        "halo": (15, 21, 18, 190),
        "home": (111, 212, 154, 255),
        "home_ring": (15, 21, 18, 240),
        "pill": (232, 238, 234, 215),
    },
}


class RadarError(Exception):
    pass


# --- Where ------------------------------------------------------------------------------------


def covered(loc: tuple[float, float] | None) -> bool:
    """Whether the radar mosaic covers ``loc``."""
    if loc is None:
        return False
    lat, lon = loc
    return CONUS[0] <= lat <= CONUS[1] and CONUS[2] <= lon <= CONUS[3]


def place() -> tuple[float, float] | None:
    """The community's location (rounded as the weather is), when the radar covers it."""
    from core import weather

    loc = weather.location()
    return loc if covered(loc) else None


def _merc(lat: float, lon: float) -> tuple[float, float]:
    r = 6378137.0
    lat = max(min(lat, 85.0), -85.0)
    return r * math.radians(lon), r * math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


GRID = 0.25  # degrees: the map's center is snapped to this grid (about 25 km)


def center(loc: tuple[float, float]) -> tuple[float, float]:
    """The map's center: ``loc`` snapped to a quarter-degree grid, so the services asked for the
    map learn only the area, never where the community is within it (stand-in SIR-002)."""
    return (round(loc[0] / GRID) * GRID, round(loc[1] / GRID) * GRID)


def bbox(loc: tuple[float, float]) -> tuple[float, float, float, float]:
    """The map's area in web mercator meters: ``SPAN_KM`` across, centered on the snapped
    ``center(loc)`` (the community is within about 18 km of the middle)."""
    loc = center(loc)
    cx, cy = _merc(*loc)
    half_w = SPAN_KM * 500 / math.cos(math.radians(loc[0]))
    half_h = half_w * H / W
    return (round(cx - half_w), round(cy - half_h), round(cx + half_w), round(cy + half_h))


# --- Reading ----------------------------------------------------------------------------------


def _opener():
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(_NoRedirect)


def _get(url: str, kind: str, limit: int, deadline: float | None = None) -> bytes:
    """One answer from a fixed host: ``kind`` content, at most ``limit`` bytes, or RadarError.
    ``deadline`` (a ``time.monotonic()`` moment) ends the whole draw: no request starts after
    it and none waits past it (stand-in SIR-003/506)."""
    if urllib.parse.urlsplit(url).hostname not in HOSTS:
        raise RadarError("Not a radar host.")
    wait = TIMEOUT
    if deadline is not None:
        wait = min(TIMEOUT, deadline - time.monotonic())
        if wait < 1:
            raise RadarError("The radar draw ran out of time.")
    request = http_request(url, headers={"Accept": kind})
    try:
        with _opener().open(request, timeout=wait) as response:  # nosec B310 - fixed https hosts
            got = response.headers.get("Content-Type", "")
            data = read_within(response, limit + 1, deadline or time.monotonic() + TIMEOUT)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        # HTTPException: a download cut off part way (IncompleteRead).
        raise RadarError("The radar service did not answer.") from None
    if len(data) > limit:
        raise RadarError("The radar service's answer was too large.")
    if not got.split(";")[0].strip().endswith(kind.split("/")[-1]):
        raise RadarError("The radar service sent something else.")
    return data


def _number(value, low, high) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= high and math.isfinite(n) else None


def _lines(geometry) -> list[list[tuple[float, float]]]:
    """A feature's rings or paths as lists of (x, y), every number checked."""
    out = []
    if not isinstance(geometry, dict):
        return out
    parts = []
    for key in ("rings", "paths"):
        value = geometry.get(key)
        if isinstance(value, list):
            parts.extend(value)
    for part in parts:
        if not isinstance(part, list):
            continue
        line = []
        for point in part:
            if isinstance(point, list) and len(point) >= 2:
                x, y = _number(point[0], -2.1e7, 2.1e7), _number(point[1], -2.1e7, 2.1e7)
                if x is not None and y is not None:
                    line.append((x, y))
        if len(line) >= 2:
            out.append(line)
    return out


def _features(box, deadline: float | None = None) -> dict:
    """The base map's features in ``box``: lines per layer and towns (name, lat, lon, main)."""
    found: dict = {}
    points = 0
    for name, (service, layer, fields, offset) in LAYERS.items():
        query = {
            "where": "1=1",
            "geometry": ",".join(str(v) for v in box),
            "geometryType": "esriGeometryEnvelope",
            "inSR": 3857,
            "outSR": 3857,
            "spatialRel": "esriSpatialRelIntersects",
            "outFields": fields,
            "returnGeometry": "false" if name == "places" else "true",
            "maxAllowableOffset": offset,
            "f": "json",
        }
        url = MAP_URL.format(service=service, layer=layer) + "?" + urllib.parse.urlencode(query)
        try:
            data = json.loads(_get(url, "application/json", MAX_JSON, deadline))
        except (ValueError, RecursionError):
            raise RadarError("The map service's answer could not be read.") from None
        rows = data.get("features") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise RadarError("The map service's answer could not be read.")
        if name == "places":
            towns = []
            for row in rows:
                a = row.get("attributes") if isinstance(row, dict) else None
                if not isinstance(a, dict):
                    continue
                label = a.get("BASENAME")
                lat, lon = _number(a.get("CENTLAT"), -90, 90), _number(a.get("CENTLON"), -180, 180)
                if not isinstance(label, str) or lat is None or lon is None:
                    continue
                area = _number(a.get("AREALAND"), 0, 1e12) or 0.0
                towns.append(
                    (" ".join(label.split())[:30], lat, lon, a.get("CBSAPCI") == "Y", area)
                )
            found[name] = towns
            continue
        lines = []
        for row in rows:
            for line in _lines(row.get("geometry") if isinstance(row, dict) else None):
                points += len(line)
                if points > MAX_POINTS:
                    raise RadarError("The map service's answer was too large.")
                lines.append(line)
        found[name] = lines
    return found


def _font(size: int):
    from PIL import ImageFont

    return ImageFont.load_default(size=size)


def _draw_map(features: dict, box, loc) -> dict:
    """The base map (under the radar) and its labels (over it), per theme, as PNG bytes."""
    from PIL import Image, ImageDraw

    s = SCALE

    def px(x, y):
        return ((x - box[0]) / (box[2] - box[0]) * W * s, (box[3] - y) / (box[3] - box[1]) * H * s)

    out = {}
    for theme in THEMES:
        c = STYLE[theme]
        under = Image.new("RGBA", (W * s, H * s), (0, 0, 0, 0))
        d = ImageDraw.Draw(under, "RGBA")
        for line in features.get("urban", []):
            if len(line) > 2:
                d.polygon([px(*p) for p in line], fill=c["urban"])
        for line in features.get("counties", []):
            d.line([px(*p) for p in line], fill=c["county"], width=s)
        for line in features.get("roads", []):
            d.line([px(*p) for p in line], fill=c["road"], width=round(1.6 * s), joint="curve")
        for line in features.get("states", []):
            d.line([px(*p) for p in line], fill=c["state"], width=round(1.6 * s))
        over = Image.new("RGBA", (W * s, H * s), (0, 0, 0, 0))
        d = ImageDraw.Draw(over, "RGBA")
        font = _font(13 * s)
        towns = sorted(features.get("places", []), key=lambda t: (not t[3], -t[4]))
        taken: list[tuple[float, float, float, float]] = []
        for label, lat, lon, _main, _area in towns[:60]:
            x, y = px(*_merc(lat, lon))
            if not (30 * s < x < (W - 130) * s and 20 * s < y < (H - 45) * s):
                continue
            box_ = (x - 8 * s, y - 12 * s, x + (10 + 8 * len(label)) * s, y + 12 * s)
            if any(
                not (box_[2] < t[0] or box_[0] > t[2] or box_[3] < t[1] or box_[1] > t[3])
                for t in taken
            ):
                continue
            taken.append(box_)
            d.ellipse((x - 2.5 * s, y - 2.5 * s, x + 2.5 * s, y + 2.5 * s), fill=c["dot"])
            d.text(
                (x + 6 * s, y),
                label,
                font=font,
                fill=c["label"],
                anchor="lm",
                stroke_width=2 * s,
                stroke_fill=c["halo"],
            )
            if len(taken) >= 12:
                break
        mx, my = px(*_merc(*loc))
        d.ellipse((mx - 11 * s, my - 11 * s, mx + 11 * s, my + 11 * s), fill=(*c["home"][:3], 70))
        d.ellipse((mx - 8 * s, my - 8 * s, mx + 8 * s, my + 8 * s), fill=c["home_ring"])
        d.ellipse((mx - 5.5 * s, my - 5.5 * s, mx + 5.5 * s, my + 5.5 * s), fill=c["home"])
        layers = {}
        for name, img in (("under", under), ("over", over)):
            buf = io.BytesIO()
            img.resize((W, H), Image.LANCZOS).save(buf, format="PNG")
            layers[name] = buf.getvalue()
        out[theme] = layers
    return out


def _png(data: bytes):
    """A checked PNG from NOAA as an RGBA image, else RadarError."""
    from PIL import Image

    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise RadarError("The radar picture was not a PNG.")
    try:
        img = Image.open(io.BytesIO(data))
        if img.format != "PNG" or img.size != (W // 2, H // 2):
            raise RadarError("The radar picture could not be used.")
        img.load()
        return img.convert("RGBA")
    except RadarError:
        raise
    except Exception:  # Pillow raises many kinds for a broken or cut-off file
        raise RadarError("The radar picture could not be read.") from None


def frame_times(now: _dt.datetime) -> list[_dt.datetime]:
    """The loop's moments, oldest first: the last one two minutes ago (the mosaic's delay),
    then back in ``STEP_MINUTES`` steps; the map server gives the scan nearest each."""
    last = (now - _dt.timedelta(minutes=2)).replace(second=0, microsecond=0)
    return [last - _dt.timedelta(minutes=STEP_MINUTES * k) for k in range(FRAMES - 1, -1, -1)]


def _frame(box, when: _dt.datetime, deadline: float | None = None):
    query = {
        "service": "WMS",
        "version": "1.3.0",
        "request": "GetMap",
        "layers": "conus_bref_qcd",
        "styles": "",
        "crs": "EPSG:3857",
        "bbox": ",".join(str(v) for v in box),
        "width": W // 2,
        "height": H // 2,
        "format": "image/png",
        "transparent": "true",
        "time": when.astimezone(_dt.UTC).strftime("%Y-%m-%dT%H:%M:00Z"),
    }
    url = RADAR_URL + "?" + urllib.parse.urlencode(query)
    return _png(_get(url, "image/png", MAX_PNG, deadline))


def _loop(layers: dict, frames: list) -> dict:
    """The animated WebP per theme from the drawn map and the radar frames."""
    from django.utils import timezone
    from PIL import Image, ImageDraw, ImageFilter

    smooth = []
    for when, radar in frames:
        radar = radar.resize((W, H), Image.BICUBIC).filter(ImageFilter.GaussianBlur(1.4))
        radar.putalpha(radar.getchannel("A").point(lambda v: int(min(255, v * 1.4) * 0.72)))
        smooth.append((when, radar))
    out = {}
    font = _font(14)
    for theme in THEMES:
        c = STYLE[theme]
        under = Image.open(io.BytesIO(layers[theme]["under"])).convert("RGBA")
        over = Image.open(io.BytesIO(layers[theme]["over"])).convert("RGBA")
        pictures = []
        for when, radar in smooth:
            pic = Image.alpha_composite(Image.alpha_composite(under, radar), over)
            d = ImageDraw.Draw(pic, "RGBA")
            d.rounded_rectangle((10, H - 36, 104, H - 10), 13, fill=c["pill"])
            words = timezone.localtime(when).strftime("%I:%M %p").lstrip("0")
            ink = (255, 255, 255, 255) if theme == "light" else (15, 21, 18, 255)
            d.text((57, H - 23), words, font=font, fill=ink, anchor="mm")
            pictures.append(pic)
        buf = io.BytesIO()
        pictures[0].save(
            buf,
            format="WEBP",
            save_all=True,
            append_images=pictures[1:],
            duration=[600] * (len(pictures) - 1) + [2000],
            loop=0,
            quality=72,
            method=4,
        )
        out[theme] = buf.getvalue()
    return out


def place_key(loc: tuple[float, float]) -> str:
    return f"{loc[0]:.2f},{loc[1]:.2f}"


MAP_RETRY_KEY = "weather_radar_map_failed"
MAP_RETRY_SECONDS = 2 * 3600
DRAW_SECONDS = 90  # the whole draw's limit


def _map_for(loc, deadline: float | None = None) -> dict:
    """The drawn base map for ``loc``, from the cache or drawn now (kept 30 days). After a
    failed map read the next try waits ``MAP_RETRY_SECONDS``."""
    from django.core.cache import cache

    kept = cache.get(MAP_KEY)
    if isinstance(kept, dict) and kept.get("place") == place_key(loc) and kept.get("layers"):
        return kept["layers"]
    if cache.get(MAP_RETRY_KEY) == place_key(loc):
        raise RadarError("The map service failed a moment ago.")
    box = bbox(loc)
    try:
        layers = _draw_map(_features(box, deadline), box, loc)
    except RadarError:
        cache.set(MAP_RETRY_KEY, place_key(loc), timeout=MAP_RETRY_SECONDS)
        raise
    cache.set(MAP_KEY, {"place": place_key(loc), "layers": layers}, timeout=MAP_SECONDS)
    return layers


# --- The worker -------------------------------------------------------------------------------


def due() -> bool:
    """The worker's tick: draw again once ``EVERY_MINUTES`` has passed (a minute early allowed)."""
    from django.core.cache import cache
    from django.utils import timezone

    when = _read_at(cache.get(CACHE_KEY))
    return when is None or timezone.now() - when >= _dt.timedelta(minutes=EVERY_MINUTES - 1)


def refresh() -> bool:
    """Draw the loop now and keep it (the worker). False when the radar doesn't cover the
    community or a service fails: the last loop then goes stale. A missing frame is skipped;
    the newest one must be there."""
    from django.core.cache import cache
    from django.utils import timezone

    loc = place()
    if loc is None:
        cache.delete_many([CACHE_KEY, *map(picture_key, THEMES)])
        return False
    started = timezone.now()  # the draw's time is when it began (stand-in SIR-506)
    deadline = time.monotonic() + DRAW_SECONDS
    try:
        layers = _map_for(loc, deadline)
        box = bbox(loc)
        frames = []
        times = frame_times(started)
        for when in times:
            try:
                frames.append((when, _frame(box, when, deadline)))
            except RadarError:
                if when == times[-1]:
                    raise
        pictures = _loop(layers, frames)
    except RadarError:
        return False
    read_at = started.isoformat()
    keep = STALE_MINUTES * 60
    meta = {"place": place_key(loc), "read_at": read_at}
    # The pictures carry their own place and time, so the picture's address never depends on
    # which of the entries was saved first (stand-in SIR-509).
    for theme in THEMES:
        cache.set(picture_key(theme), {"picture": pictures[theme], **meta}, timeout=keep)
    cache.set(CACHE_KEY, meta, timeout=keep)
    return True


# --- The page ---------------------------------------------------------------------------------


def _read_at(kept) -> _dt.datetime | None:
    if not isinstance(kept, dict):
        return None
    try:
        when = _dt.datetime.fromisoformat(kept["read_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def current() -> dict | None:
    """The kept loop's ``read_at`` (a datetime), or None when there's none, it's stale or the
    community's location has moved since. Never loads the pictures."""
    from django.core.cache import cache

    when = _fresh(cache.get(CACHE_KEY))
    return {"read_at": when} if when is not None else None


def _fresh(kept) -> _dt.datetime | None:
    """The draw time of ``kept`` when it is recent and of the community's place now."""
    from django.utils import timezone

    when = _read_at(kept)
    if when is None or timezone.now() - when > _dt.timedelta(minutes=STALE_MINUTES):
        return None
    loc = place()
    if loc is None or kept.get("place") != place_key(loc):
        return None
    return when


def picture(theme: str) -> bytes | None:
    """The kept loop for ``theme`` (light or dark), when it is recent and of the community's
    place now."""
    from django.core.cache import cache

    if theme not in THEMES:
        return None
    kept = cache.get(picture_key(theme))
    if not isinstance(kept, dict) or not isinstance(kept.get("picture"), bytes):
        return None
    return kept["picture"] if _fresh(kept) is not None else None
