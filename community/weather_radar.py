"""Weather radar on the weather page (D-WEATHER-RADAR; owner 2026-12-20: "is there a map or
radar that can also be shown on the actual weather page?").

The picture is the National Weather Service's own local radar loop (radar.weather.gov, the
"standard" RIDGE loop: an animated GIF of the last hour of rain and snow over a base map with
towns and roads, about 300 KB). It is free, needs no key or account, and as a work of the
U.S. government it carries no licence terms; its NWS heading is part of the picture.

The radar site is the WSR-88D nearest the community's location (``STATIONS``, from the
weather service's own station list; none farther than ``MAX_KM``, so a location outside the
US shows no radar). The worker reads the loop on the same tick as the weather
(``community.tasks.helper_weather``) and keeps it in the shared cache; the page shows it from
the portal (``weather_radar`` view), so a visitor's browser never contacts the weather service,
the site's CSP stays ``img-src 'self'`` and nothing waits on the service. One fixed host, no
redirects, a size cap, and the answer must be a GIF that Pillow opens, within size, or it is
dropped. It is read on every 15-minute tick whatever the weather interval, and a loop older
than 25 minutes is never shown; the page says when it was read.
"""

from __future__ import annotations

import datetime as _dt
import http.client
import io
import math
import re
import urllib.error

from core.outbound import http_request

HOST = "radar.weather.gov"
LOOP_URL = "https://radar.weather.gov/ridge/standard/{station}_loop.gif"
PAGE_URL = "https://radar.weather.gov/station/{station}/standard"
CACHE_KEY = "weather_radar"  # the station and read time (small: the page reads it)
GIF_KEY = "weather_radar_gif"  # the picture itself (only the picture's own address reads it)
MAX_BYTES = 3 * 1024 * 1024
MAX_SIDE = 1600
MAX_FRAMES = 60
# Read on every worker tick (the radar has no key and no quota), so the loop is never older
# than this, whatever the board's weather interval (stand-in SIR-503).
EVERY_MINUTES = 15
STALE_MINUTES = 25
MAX_KM = 400
TIMEOUT = 20
STATION_RE = re.compile(r"^[A-Z]{4}$")

# (id, latitude, longitude): the weather service's WSR-88D sites with a RIDGE loop
# (api.weather.gov/radar/stations?stationType=WSR-88D, 2026-12-21; the three overseas
# military sites without a loop left out).
STATIONS = (
    ("KABR", 45.46, -98.41),
    ("KABX", 35.15, -106.82),
    ("KAKQ", 36.98, -77.01),
    ("KAMA", 35.23, -101.71),
    ("KAMX", 25.61, -80.41),
    ("KAPX", 44.91, -84.72),
    ("KARX", 43.82, -91.19),
    ("KATX", 48.19, -122.5),
    ("KBBX", 39.5, -121.63),
    ("KBGM", 42.2, -75.98),
    ("KBHX", 40.5, -124.29),
    ("KBIS", 46.77, -100.76),
    ("KBLX", 45.85, -108.61),
    ("KBMX", 33.17, -86.77),
    ("KBOX", 41.96, -71.14),
    ("KBRO", 25.92, -97.42),
    ("KBUF", 42.95, -78.74),
    ("KBYX", 24.6, -81.7),
    ("KCAE", 33.95, -81.12),
    ("KCBW", 46.04, -67.81),
    ("KCBX", 43.49, -116.24),
    ("KCCX", 40.92, -78.0),
    ("KCLE", 41.41, -81.86),
    ("KCLX", 32.66, -81.04),
    ("KCRP", 27.78, -97.51),
    ("KCXX", 44.51, -73.17),
    ("KCYS", 41.15, -104.81),
    ("KDAX", 38.5, -121.68),
    ("KDDC", 37.76, -99.97),
    ("KDFX", 29.27, -100.28),
    ("KDGX", 32.28, -89.98),
    ("KDIX", 39.95, -74.41),
    ("KDLH", 46.84, -92.21),
    ("KDMX", 41.73, -93.72),
    ("KDOX", 38.83, -75.44),
    ("KDTX", 42.7, -83.47),
    ("KDVN", 41.61, -90.58),
    ("KDYX", 32.54, -99.25),
    ("KEAX", 38.81, -94.26),
    ("KEMX", 31.89, -110.63),
    ("KENX", 42.59, -74.06),
    ("KEOX", 31.46, -85.46),
    ("KEPZ", 31.87, -106.7),
    ("KESX", 35.7, -114.89),
    ("KEVX", 30.57, -85.92),
    ("KEWX", 29.7, -98.03),
    ("KEYX", 35.1, -117.56),
    ("KFCX", 37.02, -80.27),
    ("KFDR", 34.36, -98.98),
    ("KFDX", 34.63, -103.62),
    ("KFFC", 33.36, -84.57),
    ("KFSD", 43.59, -96.73),
    ("KFSX", 34.57, -111.2),
    ("KFTG", 39.79, -104.55),
    ("KFWS", 32.57, -97.3),
    ("KGGW", 48.21, -106.62),
    ("KGJX", 39.06, -108.21),
    ("KGLD", 39.37, -101.7),
    ("KGRB", 44.5, -88.11),
    ("KGRK", 30.72, -97.38),
    ("KGRR", 42.89, -85.54),
    ("KGSP", 34.88, -82.22),
    ("KGWX", 33.9, -88.33),
    ("KGYX", 43.89, -70.26),
    ("KHDC", 30.52, -90.41),
    ("KHDX", 33.08, -106.12),
    ("KHGX", 29.47, -95.08),
    ("KHNX", 36.31, -119.63),
    ("KHPX", 36.74, -87.28),
    ("KHTX", 34.93, -86.08),
    ("KICT", 37.65, -97.44),
    ("KICX", 37.59, -112.86),
    ("KILN", 39.42, -83.82),
    ("KILX", 40.15, -89.34),
    ("KIND", 39.71, -86.28),
    ("KINX", 36.17, -95.56),
    ("KIWA", 33.29, -111.67),
    ("KIWX", 41.36, -85.7),
    ("KJAX", 30.48, -81.7),
    ("KJGX", 32.67, -83.35),
    ("KJKL", 37.59, -83.31),
    ("KLBB", 33.65, -101.81),
    ("KLCH", 30.13, -93.22),
    ("KLGX", 47.12, -124.11),
    ("KLNX", 41.96, -100.58),
    ("KLOT", 41.6, -88.08),
    ("KLRX", 40.74, -116.8),
    ("KLSX", 38.7, -90.68),
    ("KLTX", 33.99, -78.43),
    ("KLVX", 37.98, -85.94),
    ("KLWX", 38.98, -77.49),
    ("KLZK", 34.84, -92.26),
    ("KMAF", 31.94, -102.19),
    ("KMAX", 42.08, -122.72),
    ("KMBX", 48.39, -100.86),
    ("KMHX", 34.78, -76.88),
    ("KMKX", 42.97, -88.55),
    ("KMLB", 28.11, -80.65),
    ("KMOB", 30.68, -88.24),
    ("KMPX", 44.85, -93.57),
    ("KMQT", 46.53, -87.55),
    ("KMRX", 36.17, -83.4),
    ("KMSX", 47.04, -113.99),
    ("KMTX", 41.26, -112.45),
    ("KMUX", 37.16, -121.9),
    ("KMVX", 47.53, -97.32),
    ("KMXX", 32.54, -85.79),
    ("KNKX", 32.92, -117.04),
    ("KNQA", 35.34, -89.87),
    ("KOAX", 41.32, -96.37),
    ("KOHX", 36.25, -86.56),
    ("KOKX", 40.87, -72.86),
    ("KOTX", 47.68, -117.63),
    ("KPAH", 37.07, -88.77),
    ("KPBZ", 40.53, -80.22),
    ("KPDT", 45.69, -118.85),
    ("KPOE", 31.16, -92.98),
    ("KPUX", 38.46, -104.18),
    ("KRAX", 35.67, -78.49),
    ("KRGX", 39.75, -119.46),
    ("KRIW", 43.07, -108.48),
    ("KRLX", 38.31, -81.72),
    ("KRTX", 45.71, -122.96),
    ("KSFX", 43.11, -112.69),
    ("KSGF", 37.24, -93.4),
    ("KSHV", 32.45, -93.84),
    ("KSJT", 31.37, -100.49),
    ("KSOX", 33.82, -117.64),
    ("KSRX", 35.29, -94.36),
    ("KTBW", 27.71, -82.4),
    ("KTFX", 47.46, -111.39),
    ("KTLH", 30.4, -84.33),
    ("KTLX", 35.33, -97.28),
    ("KTWX", 39.0, -96.23),
    ("KTYX", 43.76, -75.68),
    ("KUDX", 44.12, -102.83),
    ("KUEX", 40.32, -98.44),
    ("KVAX", 30.89, -83.0),
    ("KVBX", 34.84, -120.4),
    ("KVNX", 36.74, -98.13),
    ("KVTX", 34.41, -119.18),
    ("KVWX", 38.26, -87.72),
    ("KYUX", 32.5, -114.66),
    ("PABC", 60.79, -161.88),
    ("PACG", 56.85, -135.53),
    ("PAEC", 64.51, -165.29),
    ("PAHG", 60.73, -151.35),
    ("PAIH", 59.46, -146.3),
    ("PAKC", 58.68, -156.63),
    ("PAPD", 65.04, -147.5),
    ("PGUA", 13.46, 144.81),
    ("PHKI", 21.89, -159.55),
    ("PHKM", 20.13, -155.78),
    ("PHMO", 21.13, -157.18),
    ("PHWA", 19.09, -155.57),
    ("TJUA", 18.12, -66.08),
)


class RadarError(Exception):
    pass


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, h)))


def nearest(loc: tuple[float, float] | None) -> str:
    """The id of the radar site nearest ``loc`` ("" when none is within ``MAX_KM``)."""
    if loc is None:
        return ""
    best, best_km = "", float(MAX_KM)
    for station, lat, lon in STATIONS:
        km = _km(loc, (lat, lon))
        if km <= best_km:
            best, best_km = station, km
    return best


def station() -> str:
    """The community's radar site, from its location setting."""
    from core import weather

    return nearest(weather.location())


def page_url(site: str) -> str:
    return PAGE_URL.format(station=site.lower()) if STATION_RE.match(site or "") else ""


def _opener():
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    return urllib.request.build_opener(_NoRedirect)


def _checked(data: bytes, expected: int | None = None) -> bytes:
    """``data`` when it is a whole GIF within the size limits, else RadarError. Every frame is
    decoded: ``verify()`` alone passes a GIF cut short (stand-in SIR-001)."""
    if len(data) > MAX_BYTES:
        raise RadarError("The radar picture was too large.")
    if expected is not None and len(data) != expected:
        raise RadarError("The radar picture was cut short.")
    if not data.startswith((b"GIF87a", b"GIF89a")):
        raise RadarError("The radar picture was not a GIF.")
    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format != "GIF" or max(img.size) > MAX_SIDE:
                raise RadarError("The radar picture could not be used.")
            frames = getattr(img, "n_frames", 1)
            if frames > MAX_FRAMES:
                raise RadarError("The radar picture had too many frames.")
            for frame in range(frames):
                img.seek(frame)
                img.load()
    except RadarError:
        raise
    except Exception:  # Pillow raises many kinds for a broken or cut-off file
        raise RadarError("The radar picture could not be read.") from None
    return data


def fetch(site: str) -> bytes:
    """The current loop for radar site ``site`` (the worker)."""
    if not STATION_RE.match(site or ""):
        raise RadarError("No radar site.")
    request = http_request(LOOP_URL.format(station=site), headers={"Accept": "image/gif"})
    try:
        with _opener().open(request, timeout=TIMEOUT) as response:  # nosec B310 - fixed https host
            kind = response.headers.get("Content-Type", "")
            length = response.headers.get("Content-Length", "")
            data = response.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException):
        # HTTPException: a download cut off part way (IncompleteRead) (stand-in SIR-002).
        raise RadarError("The radar did not answer.") from None
    if not kind.startswith("image/gif"):
        raise RadarError("The radar picture was not a GIF.")
    expected = int(length) if str(length).isdigit() else None
    return _checked(data, expected)


def due() -> bool:
    """The worker's tick: read again once ``EVERY_MINUTES`` has passed (a minute early allowed)."""
    from django.core.cache import cache
    from django.utils import timezone

    when = _read_at(cache.get(CACHE_KEY))
    return when is None or timezone.now() - when >= _dt.timedelta(minutes=EVERY_MINUTES - 1)


def refresh() -> bool:
    """Read the loop now and keep it (the worker, beside the weather). False when there's no
    radar site near the community or the service fails: the last loop then goes stale."""
    from django.core.cache import cache
    from django.utils import timezone

    site = station()
    if not site:
        cache.delete_many([CACHE_KEY, GIF_KEY])
        return False
    try:
        data = fetch(site)
    except RadarError:
        return False
    read_at = timezone.now().isoformat()
    keep = STALE_MINUTES * 60
    cache.set(GIF_KEY, {"gif": data, "read_at": read_at}, timeout=keep)
    cache.set(CACHE_KEY, {"station": site, "read_at": read_at}, timeout=keep)
    return True


def _read_at(kept) -> _dt.datetime | None:
    if not isinstance(kept, dict):
        return None
    try:
        when = _dt.datetime.fromisoformat(kept["read_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else None


def current() -> dict | None:
    """The kept loop's ``station`` and ``read_at`` (a datetime), or None when there's none, it's
    stale or the community's location now points at another site. Never loads the picture."""
    from django.core.cache import cache
    from django.utils import timezone

    kept = cache.get(CACHE_KEY)
    when = _read_at(kept)
    if when is None or timezone.now() - when > _dt.timedelta(minutes=STALE_MINUTES):
        return None
    if kept.get("station") != station():
        return None
    return {"station": kept["station"], "read_at": when}


def picture() -> bytes | None:
    """The kept loop's GIF, when ``current()`` holds and the picture is from the same read."""
    from django.core.cache import cache

    meta = current()
    kept = cache.get(GIF_KEY)
    if meta is None or not isinstance(kept, dict) or not isinstance(kept.get("gif"), bytes):
        return None
    if _read_at(kept) != meta["read_at"]:
        return None
    return kept["gif"]
