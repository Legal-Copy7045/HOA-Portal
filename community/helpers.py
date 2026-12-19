"""Who the help assistant is (D-HELPERS, owner 2026-12-18: "These are great, build them all.
Default community setting and each login can choose their own helper in their profile page - on
first use, ask if the person wants to pick a different friend").

Ten helpers, one help assistant: the board picks the community's default (the
``assistant.helper`` setting in Community setup) and each login may pick their own on My
profile (``User.helper``; empty means the community's default). The helper changes only the
name, the drawing and a few playful lines: the answers, the limits and what the assistant may
see are exactly the same whoever is chosen. A display choice, never a permission, and not
audited (like Appearance, D182).

"Duncan and Lilly" is one choice: one of the two bulldogs turns up for the day (fixed per login
and day, random when signed out) and says where the other one is; on a day of remembrance the line
is plain ("Duncan says hello too").

Every helper wears Acorn's looks for the day (community.acorn_looks, D-ACORN-LOOKS): Acorn has
his own drawings (acorn_looks.html); the others wear the same hats, pins and props, placed for
their own head (``helper_art.json``: fixed drawings, stored as data, never built from anything
a person typed).
"""

from __future__ import annotations

import functools
import hashlib
import json
import pathlib
import secrets
from dataclasses import dataclass, field

SETTING = "assistant.helper"
DEFAULT = "acorn"
SESSION_KEY = "helper_visit"
PAIR = "duncan_lilly"


@dataclass(frozen=True)
class Helper:
    key: str
    name: str  # what the button, the panel and the menu call it
    what: str  # on the profile picker and About: "a small acorn in reading glasses"
    about: str  # About page: who they are, in their own words
    subtitles: tuple[str, ...] = ()  # under the panel greeting (Acorn's own: acorn_lines)
    busy: tuple[str, ...] = ()  # their own "busy" lines, added to the shared ones
    art: str = ""  # key in helper_art.json ("" for Acorn: acorn.html draws him)
    dogs: tuple[str, ...] = field(default=())  # Duncan and Lilly: the two who take turns


HELPERS: dict[str, Helper] = {
    h.key: h
    for h in (
        Helper(
            "acorn",
            "Acorn",
            "a small acorn in reading glasses",
            "I'm a small acorn in reading glasses, because acorns grow on oak trees and this is "
            "Oak Creek. The book is because I answer by reading, and the leaf on my cap is for "
            "the community's name.",
        ),
        Helper(
            "marina",
            "Marina",
            "a playful otter",
            "I'm an otter. Otters love the creek, and I love fishing answers out of the "
            "community's documents for you.",
            ("Fishing out answers", "Happy to dive in"),
            ("I'm caught in the current. Paddle back in a minute?",),
            "marina",
        ),
        Helper(
            "oakley",
            "Oakley",
            "a wise owl",
            "I'm an owl, so reading late into the night is my specialty. I keep an oak leaf on "
            "my ear for the community's name.",
            ("Wide awake and reading", "Wise about the rules"),
            ("I'm resting my eyes. Do ask again in a minute.",),
            "oakley",
        ),
        Helper(
            "benny",
            "Benny",
            "a beaver in a hard hat",
            "I'm a beaver, and beavers are the best builders on any creek. Planning a project? "
            "I'll find what the rules say first.",
            ("Ready to build answers", "Plans before projects"),
            ("Taking a quick break on the job site. Back in a minute!",),
            "benny",
        ),
        Helper(
            "rusty",
            "Rusty",
            "a friendly fox",
            "I'm a fox, quick on the trail of an answer. I read the portal's guides and the "
            "community's documents so you don't have to.",
            ("On the trail of an answer", "Quick with a shortcut"),
            ("I've lost the trail for a moment. Try me again soon.",),
            "rusty",
        ),
        Helper(
            "hazel",
            "Hazel",
            "a squirrel with a little acorn",
            "I'm a squirrel, and I keep everything filed away for later, just like the "
            "community's documents. Ask me and I'll dig it out.",
            ("Everything's filed", "Busy and organized"),
            ("I've misplaced my notes. Give me a minute to find them.",),
            "hazel",
        ),
        Helper(
            PAIR,
            "Duncan and Lilly",
            "two English bulldogs who take turns",
            "We're Duncan and Lilly, two English bulldogs. One of us turns up each day while "
            "the other one is busy with something important, like a nap.",
            ("Loyal and a little cheeky",),
            ("I'm having a quick nap. Nudge me again in a minute?",),
            dogs=("duncan", "lilly"),
        ),
        Helper(
            "mittens",
            "Mittens",
            "a tabby cat with white paws",
            "I'm a tabby cat: curious, quick and tidy. I'll poke my nose into the community's "
            "documents for you.",
            ("Curious about everything", "Nose in the rulebook"),
            ("I'm curled up for a moment. Try me again shortly.",),
            "mittens",
        ),
        Helper(
            "porch",
            "Porch",
            "a little house with the lights on",
            "I'm a little house with the porch light on, because the portal is about our homes. "
            "Come on in and ask.",
            ("The light's always on", "Welcome home"),
            ("The lights flickered. Try me again in a minute.",),
            "porch",
        ),
        Helper(
            "plain",
            "Help",
            "no character, just a help bubble",
            "I'm the portal's help, plain and to the point.",
            ("Answers from the portal",),
            ("Help isn't available just now. Try again in a minute.",),
            "plain",
        ),
    )
}
CHOICES = tuple((h.key, h.name) for h in HELPERS.values())
DOG_NAMES = {"lilly": "Lilly", "duncan": "Duncan"}


@functools.cache
def _art() -> dict:
    return json.loads((pathlib.Path(__file__).with_name("helper_art.json")).read_text("utf-8"))


def community_default() -> Helper:
    """The board's pick for everyone who hasn't picked their own."""
    from community.rules import rule

    return HELPERS.get(str(rule(SETTING) or DEFAULT), HELPERS[DEFAULT])


def chosen(user) -> Helper:
    """The helper this login sees: their own pick, else the community's default."""
    own = getattr(user, "helper", "") if getattr(user, "is_authenticated", False) else ""
    return HELPERS.get(own) or community_default()


def set_personal(user, key: str) -> None:
    """Save this login's own pick ("" = the community's default); answering the first-use
    question either way also stops it being asked again."""
    from accounts.models import User

    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    if key and key not in HELPERS:
        raise ValueError("Choose one of the helpers.")
    User.objects.filter(pk=user.pk).update(helper=key, helper_asked=True)
    user.helper, user.helper_asked = key, True


def keep(user) -> None:
    """The first-use question answered with "keep": nothing else changes."""
    from accounts.models import User

    if user is None or not user.is_authenticated:
        raise PermissionError("Sign in first.")
    User.objects.filter(pk=user.pk).update(helper_asked=True)
    user.helper_asked = True


def should_ask(user) -> bool:
    """The first time this login uses the helper: ask whether they'd like a different one."""
    return bool(getattr(user, "is_authenticated", False)) and not getattr(
        user, "helper_asked", True
    )


@dataclass(frozen=True)
class Visit:
    """The helper for this page: ``name`` is who turned up (Lilly or Duncan for the pair)."""

    helper: Helper
    name: str
    art: str  # helper_art.json key, "" for Acorn
    other: str = ""  # the bulldog who didn't come

    @property
    def key(self) -> str:
        return self.helper.key

    @property
    def is_acorn(self) -> bool:
        return self.helper.key == "acorn"

    @property
    def ask(self) -> str:
        """The button, tab and page title: "Ask Acorn"; plain Help says "Ask a question"."""
        return "Ask a question" if self.helper.key == "plain" else f"Ask {self.name}"

    @property
    def about_title(self) -> str:
        """About page title: "About Acorn", "About Duncan and Lilly"."""
        return (
            "About the help assistant"
            if self.helper.key == "plain"
            else f"About {self.helper.name}"
        )

    @property
    def motion(self) -> str:
        return _art()["anchors"][self.art]["motion"] if self.art else "bob"


def visit(request) -> Visit:
    """Who is helping on this page (read once per page)."""
    cached = getattr(request, "_helper_visit", None) if request is not None else None
    if cached is not None:
        return cached
    helper = chosen(getattr(request, "user", None))
    if helper.dogs:
        dog = _pick_dog(request, helper.dogs)
        other = next(d for d in helper.dogs if d != dog)
        result = Visit(helper, DOG_NAMES[dog], dog, DOG_NAMES[other])
    else:
        result = Visit(helper, helper.name, helper.art)
    if request is not None:
        request._helper_visit = result
    return result


def _pick_dog(request, dogs: tuple[str, ...]) -> str:
    """One of the two for the day: fixed per login and day; signed out, at random and kept in the
    session for the day."""
    from django.utils import timezone

    session = getattr(request, "session", None)
    tag = timezone.localdate().isoformat()
    user = getattr(request, "user", None)
    if getattr(user, "is_authenticated", False) and getattr(user, "pk", None) is not None:
        # Signed in: the login and the day decide, never a value kept from before (a session
        # value can be overwritten by a request that started earlier).
        return _dog_of_the_day(user, tag, dogs)
    if session is not None:
        kept = session.get(SESSION_KEY)
        if isinstance(kept, dict) and kept.get("day") == tag and kept.get("dog") in dogs:
            return kept["dog"]
    # Picked from the login and the day, not at random (owner report 2026-12-19: Duncan was on
    # duty but answered "Duncan is hunting for the tennis ball", Lilly's line). Two requests that
    # start a visit together (the page and the panel, or a question) each picked at random and the
    # last to save its session won, so the page could show one dog and the answers come from the
    # other. The same login and day now always give the same dog, whichever request saves.
    dog = _dog_of_the_day(user, tag, dogs)
    if session is not None:
        session[SESSION_KEY] = {"day": tag, "dog": dog}
    return dog


def _dog_of_the_day(user, tag: str, dogs: tuple[str, ...]) -> str:
    """Which dog turns up for ``user`` on day ``tag``: fixed for the day, varies from day to day
    and login to login; random for someone signed out."""
    pk = getattr(user, "pk", None) if getattr(user, "is_authenticated", False) else None
    if pk is None:
        return secrets.choice(dogs)
    digest = hashlib.sha256(f"helper-dog:{pk}:{tag}".encode()).digest()
    return dogs[digest[0] % len(dogs)]


def away_line(v: Visit, quiet: bool) -> str:
    """Duncan and Lilly: where the other one is today (plain on a day of remembrance)."""
    if not v.other:
        return ""
    lines = _art()
    return (lines["quiet"] if quiet else secrets.choice(lines["away"])).format(other=v.other)


def greeting(v: Visit, words: str) -> str:
    """A day's greeting ("Merry Christmas! I'm Acorn") with this helper's own name."""
    return words.replace("I'm Acorn", f"I'm {v.name}")


# --- Drawings. Acorn is drawn by acorn.html; the others are fixed drawings from helper_art.json
# with Acorn's look for the day placed on their own head, chest or nose.


def _g(transform: str, svg: str) -> str:
    return f'<g transform="{transform}">{svg}</g>'


def _dress(key: str, look: str) -> tuple[str, str, float, str]:
    """(behind, in front, shrink, scene) for helper drawing ``key`` in ``look``."""
    data = _art()
    a = data["anchors"][key]
    pieces = data["looks"].get(look) or {}
    x, y, w, t = a["head"]
    cx, cy, cs = a["chest"]
    s = w / 45
    front = back = ""
    top_y = y
    if key == "benny" and look == "cleanup":  # he has his own hard hat on
        pieces = {k: v for k, v in pieces.items() if k != "head"}
    if "head" in pieces:
        svg, by, ty, k = pieces["head"]
        sk = s * k
        front += _g(f"translate({x} {y}) rotate({t}) scale({sk:.3f}) translate(-32 -{by})", svg)
        top_y = y - (by - ty) * sk
    if "top" in pieces:
        ax, ay = pieces.get("topat") or (40.5, 9.5)
        sk = s * 1.45
        front += (
            f'<g transform="translate({x + w * 0.22:.2f} {y + 0.5}) rotate({t}) scale({sk:.3f}) '
            f'translate(-{ax} -{ay})">{pieces["top"]}</g>'
        )
        top_y = min(top_y, y - 9 * sk)
    if "back" in pieces:
        svg, by, k = pieces["back"]
        sk = s * k * {"rusty": 1.35, "porch": 1.4}.get(key, 1)
        back = _g(f"translate({x} {y + 13}) scale({sk:.3f}) translate(-32 -{by})", svg)
    if "chest" in pieces:
        front += _g(
            f"translate({cx} {cy}) scale({cs * 1.15:.2f}) translate(-32 -51.6)", pieces["chest"]
        )
    if "banner" in pieces:
        by = min(max(cy + 1, 51), 56.5)
        front += _g(f"translate({cx} {by}) scale(.85) translate(-32 -55)", pieces["banner"])
    if "nose" in pieces and a["nose"]:
        nx, ny = a["nose"]
        front += _g(f"translate({nx} {ny}) scale(1.1) translate(-32 -46.4)", pieces["nose"])
    shrink = max(0.74, min(1, 62 / (62 - top_y + 1))) if top_y < 1 else 1
    return back, front, round(shrink, 3), pieces.get("scene", "")


@functools.cache
def drawing(key: str, look: str) -> str:
    """The inside of the helper's <svg viewBox="0 0 64 64"> for ``look``: fixed drawings only."""
    data = _art()
    back, front, shrink, scene = _dress(key, look)
    inner = back + data["art"][key] + front
    if shrink < 1:
        inner = f'<g transform="translate(32 62) scale({shrink}) translate(-32 -62)">{inner}</g>'
    return f'<g class="acorn-all helper-all">{inner}</g>{scene}'


def defs() -> str:
    """The helpers' colours, once per page beside Acorn's (acorn_defs.html)."""
    return _art()["defs"]


def picker(user) -> list[dict]:
    """My profile's choices: every helper with its everyday drawing."""
    from django.utils.safestring import mark_safe

    own = getattr(user, "helper", "")
    default = community_default()
    out = []
    for h in HELPERS.values():
        arts = h.dogs or ((h.art,) if h.art else ())
        out.append(
            {
                "key": h.key,
                "name": h.name,
                "what": h.what,
                "acorn": not arts,
                # Fixed drawings stored in the repository, nothing a person typed.
                "drawings": [mark_safe(drawing(a, "everyday")) for a in arts],  # noqa: S308  # nosec B308 B703
                "chosen": own == h.key,
                "default": h.key == default.key,
            }
        )
    return out
