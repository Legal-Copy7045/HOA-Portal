"""Acorn dressed for the day (D-ACORN-LOOKS, owner 2026-12-18: "a little night cap for late
nights, and maybe seasonal different looks, a santa hat for christmas"; "multiple per event ...
pick one randomly per session"; "Make community event ones").

The server picks one look for each page, by the community's own date and time
(``community.site_time``):

1. From 10 PM to 6 AM he wears a night cap (feature ``acorn_night_cap``), whatever the day.
2. Otherwise, with ``acorn_seasonal`` on, the first that applies today:
   a new owner's first week (their own view only), a community event the board gave a look on
   the calendar, the annual owners' meeting, a holiday, then the season.
3. Otherwise his everyday look.

Where the day has several looks, one is picked at random once per visit (kept in the
session for the day), so he doesn't change from page to page.

The day also changes the panel's greeting and his "busy" line, never an answer. On the days
of remembrance (MLK Day, Presidents' Day, Memorial Day, Veterans Day, Juneteenth) he is
plain: no greeting joke and his usual lines. Nothing here reads or shows personal data beyond
whether the signed-in person's own ownership started this week.
"""

from __future__ import annotations

import datetime
import re
import secrets
from dataclasses import dataclass

from dateutil.easter import easter

from community import acorn_lines
from core import request_cache

NIGHT_FEATURE = "acorn_night_cap"
SEASONAL_FEATURE = "acorn_seasonal"
NIGHT_STARTS = 22  # 10 PM community time
NIGHT_ENDS = 6  # 6 AM
SESSION_KEY = "acorn_look"
WELCOME_DAYS = 7


@dataclass(frozen=True)
class Occasion:
    key: str
    label: str
    looks: tuple[str, ...]
    quiet: bool = False  # a day of remembrance: plain greeting and lines

    # The words for the day live with Acorn's other lines (community.acorn_lines.DAYS).
    @property
    def greeting(self) -> str:  # panel header; empty: "Hi, I'm Acorn"
        return acorn_lines.day(self.key)[0]

    @property
    def subtitle(self) -> str:  # under it; empty: one of acorn_lines.SUBTITLES
        return acorn_lines.day(self.key)[1]

    @property
    def busy(self) -> str:  # his line when the AI is busy; empty: his usual lines
        return acorn_lines.day(self.key)[2]


EVERYDAY = Occasion("everyday", "Everyday", ("everyday",))
NIGHT = Occasion("night", "Night", ("night", "night2"))
_O = [
    Occasion("new_year", "New Year", ("party",)),
    Occasion("winter", "Winter", ("earmuffs", "beanie", "snowfall")),
    Occasion("mlk", "Martin Luther King Jr. Day", ("flagpin",), quiet=True),
    Occasion("groundhog", "Groundhog Day", ("groundhog",)),
    Occasion("presidents", "Presidents' Day", ("flagpin",), quiet=True),
    Occasion("valentines", "Valentine's Day", ("valentine",)),
    Occasion("st_patricks", "St Patrick's Day", ("shamrock",)),
    Occasion("spring", "Spring", ("flower", "butterfly")),
    Occasion("easter", "Easter", ("bunny",)),
    Occasion("earth_day", "Earth Day", ("earth",)),
    Occasion("arbor_day", "Arbor Day", ("arbor",)),
    Occasion("mothers_day", "Mother's Day", ("mothers",)),
    Occasion("memorial_day", "Memorial Day", ("poppy",), quiet=True),
    Occasion("summer", "Summer", ("straw",)),
    Occasion("fathers_day", "Father's Day", ("fathers",)),
    Occasion("juneteenth", "Juneteenth", ("juneteenth",), quiet=True),
    Occasion("july_4", "Fourth of July", ("flag", "usahat")),
    Occasion("back_to_school", "Back to school", ("school",)),
    Occasion("labor_day", "Labor Day", ("labor",)),
    Occasion("fall", "Fall", ("fall", "crown")),
    Occasion("halloween", "Halloween", ("witch", "pumpkin", "ghost")),
    Occasion("veterans_day", "Veterans Day", ("poppy",), quiet=True),
    Occasion("thanksgiving", "Thanksgiving", ("turkey",)),
    Occasion("christmas", "Christmas", ("santa", "elf", "reindeer", "holly")),
    Occasion("annual_meeting", "Annual meeting day", ("meeting",)),
    Occasion("welcome", "Welcome week", ("welcome",)),
]
# Community events: the look the board picks for a calendar event (comms.Event.acorn_look).
EVENT_LOOKS = {
    "cookout": "Picnic or cook-out (chef's hat)",
    "yard_sale": "Yard sale (price tag)",
    "cleanup": "Clean-up day (hard hat and rake)",
    "night_out": "National Night Out (lantern)",
}
_EVENT_ART = {
    "cookout": "chef",
    "yard_sale": "yardsale",
    "cleanup": "cleanup",
    "night_out": "nightout",
}
COMMUNITY_EVENT = Occasion("community_event", "Community event", tuple(_EVENT_ART.values()))
OCCASIONS = {o.key: o for o in [EVERYDAY, NIGHT, COMMUNITY_EVENT, *_O]}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> datetime.date:
    """The ``n``th ``weekday`` (Monday 0) of the month; ``n`` -1 is the last."""
    if n > 0:
        first = datetime.date(year, month, 1)
        return first + datetime.timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    nxt = datetime.date(year + month // 12, month % 12 + 1, 1)
    last = nxt - datetime.timedelta(days=1)
    return last - datetime.timedelta(days=(last.weekday() - weekday) % 7)


def _holiday(day: datetime.date) -> str:
    """Today's holiday, or ''. Short holidays win over the seasons around them."""
    y, md = day.year, (day.month, day.day)
    mon, fri, sun, thu = 0, 4, 6, 3
    days = {
        _nth_weekday(y, 1, mon, 3): "mlk",
        datetime.date(y, 2, 2): "groundhog",
        _nth_weekday(y, 2, mon, 3): "presidents",
        datetime.date(y, 4, 22): "earth_day",
        _nth_weekday(y, 4, fri, -1): "arbor_day",
        _nth_weekday(y, 5, sun, 2): "mothers_day",
        _nth_weekday(y, 6, sun, 3): "fathers_day",
        datetime.date(y, 6, 19): "juneteenth",
        _nth_weekday(y, 9, mon, 1): "labor_day",
        datetime.date(y, 11, 11): "veterans_day",
    }
    memorial = _nth_weekday(y, 5, mon, -1)
    for d in (
        memorial - datetime.timedelta(days=2),
        memorial - datetime.timedelta(days=1),
        memorial,
    ):
        days[d] = "memorial_day"
    sunday = easter(y)
    days[sunday - datetime.timedelta(days=1)] = days[sunday] = "easter"
    if day in days:
        return days[day]
    thanksgiving = _nth_weekday(y, 11, thu, 4)
    if (
        thanksgiving - datetime.timedelta(days=3)
        <= day
        <= thanksgiving + datetime.timedelta(days=3)
    ):
        return "thanksgiving"
    ranges = [
        ((12, 31), (12, 31), "new_year"),
        ((1, 1), (1, 2), "new_year"),
        ((2, 12), (2, 14), "valentines"),
        ((3, 14), (3, 17), "st_patricks"),
        ((7, 1), (7, 5), "july_4"),
        ((8, 25), (9, 7), "back_to_school"),
        ((10, 24), (10, 31), "halloween"),
        ((12, 15), (12, 26), "christmas"),
    ]
    for start, end, key in ranges:
        if start <= md <= end:
            return key
    return ""


def _season(day: datetime.date) -> str:
    md = (day.month, day.day)
    if md <= (3, 13) or md >= (12, 1):
        return "winter"
    if (3, 20) <= md <= (5, 31):
        return "spring"
    if (6, 21) <= md <= (9, 1):
        return "summer"
    if (9, 22) <= md <= (11, 30):
        return "fall"
    return ""


def calendar_occasion(day: datetime.date) -> str:
    """The holiday or season for ``day`` (no community events), or ''."""
    return _holiday(day) or _season(day)


def _community_event_look(day: datetime.date) -> str:
    """The look of a community event on ``day`` the board gave one (comms.Event.acorn_look)."""
    from django.db.models import Q
    from django.utils import timezone

    from comms.models import Audience, Event
    from core import features

    if not features.enabled("calendar"):
        return ""
    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    end = start + datetime.timedelta(days=1)
    event = (
        Event.objects.filter(
            audience=Audience.MEMBERS,
            cancelled=False,
            starts_at__lt=end,
            acorn_look__in=list(_EVENT_ART),
        )
        .filter(Q(ends_at__gte=start) | Q(ends_at__isnull=True, starts_at__gte=start))
        .order_by("starts_at", "id")
        .values_list("acorn_look", flat=True)
        .first()
    )
    return event or ""


def _annual_meeting_on(day: datetime.date) -> bool:
    from django.utils import timezone

    from governance.models import Meeting, MeetingKind, MeetingStatus

    start = timezone.make_aware(datetime.datetime.combine(day, datetime.time.min))
    return Meeting.objects.filter(
        kind=MeetingKind.ANNUAL,
        status=MeetingStatus.SCHEDULED,
        starts_at__gte=start,
        starts_at__lt=start + datetime.timedelta(days=1),
    ).exists()


def _community_day(day: datetime.date) -> tuple[str, str]:
    """(occasion key, fixed look or '') for everyone today, read once per page."""

    def compute():
        look = _community_event_look(day)
        if look:
            return ("community_event", _EVENT_ART[look])
        if _annual_meeting_on(day):
            return ("annual_meeting", "")
        return (calendar_occasion(day) or "everyday", "")

    return request_cache.remember(f"acorn_looks:{day.isoformat()}", compute)


def _new_owner(user, day: datetime.date) -> bool:
    """The signed-in login is new to the portal: made in the last week (owner 2026-12-18: "a
    little more agnostic to moving in - it might just be a new member added to the household,
    or at go-live, everyone will be new"). He holds a welcome banner then (D-ACORN-NEWCOMER)."""
    from community import newcomer

    return newcomer.is_new(user, WELCOME_DAYS, day)


@dataclass(frozen=True)
class Today:
    occasion: Occasion
    look: str

    helper: object = None  # community.helpers.Visit (D-HELPERS); None: Acorn

    @property
    def greeting(self) -> str:
        words = self.occasion.greeting or "Hi, I'm Acorn"
        if self.helper is None:
            return words
        from community import helpers

        return helpers.greeting(self.helper, words)

    @property
    def subtitle(self) -> str:
        # Lilly and Duncan: where the other one is today (D-HELPERS).
        if self.helper is not None and self.helper.other:
            from community import helpers

            return helpers.away_line(self.helper, self.occasion.quiet)
        if self.occasion.subtitle:
            return self.occasion.subtitle
        if self.helper is not None and not self.helper.is_acorn and self.helper.helper.subtitles:
            return secrets.choice(self.helper.helper.subtitles)
        return secrets.choice(acorn_lines.SUBTITLES)


def _signed_in(user) -> bool:
    return user is not None and getattr(user, "is_authenticated", False)


def _sees_calendar(user) -> bool:
    """Community event looks only for people who may see the community calendar."""
    from core import policy

    return _signed_in(user) and policy.can(user, "calendar.view")


def _occasion_on(user, day: datetime.date) -> tuple[Occasion, str]:
    """(occasion, fixed look or '') for ``user`` on ``day``, before the night cap."""
    from core import features

    if not features.enabled(SEASONAL_FEATURE):
        return EVERYDAY, ""
    if _signed_in(user) and _new_owner(user, day):
        return OCCASIONS["welcome"], ""
    key, look = _community_day(day)
    if key == "community_event" and not _sees_calendar(user):
        key, look = (calendar_occasion(day) or "everyday"), ""
    return OCCASIONS.get(key, EVERYDAY), look


def occasion_for(user, now: datetime.datetime | None = None) -> Occasion:
    """Which occasion applies for ``user`` at ``now`` (community time), before the night cap."""
    from django.utils import timezone

    return _occasion_on(user, timezone.localtime(now).date())[0]


def is_night(now: datetime.datetime | None = None) -> bool:
    from django.utils import timezone

    hour = timezone.localtime(now).hour
    return hour >= NIGHT_STARTS or hour < NIGHT_ENDS


def today(request, now: datetime.datetime | None = None) -> Today:
    """Acorn's look, greeting and lines for this page (read once per page)."""
    cached = getattr(request, "_acorn_today", None) if request is not None else None
    if cached is not None:
        return cached
    from django.utils import timezone

    from core import features

    local = timezone.localtime(now)  # the clock is read once per page
    day = local.date()
    user = getattr(request, "user", None)
    occasion, fixed = _occasion_on(user, day)
    if features.enabled(NIGHT_FEATURE) and is_night(local):
        # The night cap wins; a day of remembrance keeps its plain words.
        occasion = occasion if occasion.quiet else NIGHT
        looks = NIGHT.looks
        fixed = ""
    else:
        looks = occasion.looks
    look = fixed or _pick(request, occasion.key, looks, day)
    from community import helpers

    result = Today(occasion, look, helpers.visit(request))
    if request is not None:
        request._acorn_today = result
    return result


def _pick(request, key: str, looks: tuple[str, ...], day: datetime.date) -> str:
    """One of ``looks``, chosen at random once per visit and kept for the day."""
    if len(looks) == 1:
        return looks[0]
    session = getattr(request, "session", None)
    tag = f"{key}:{day.isoformat()}"
    if session is not None:
        kept = session.get(SESSION_KEY)
        if isinstance(kept, dict) and kept.get("tag") == tag and kept.get("look") in looks:
            return kept["look"]
    look = secrets.choice(looks)
    if session is not None:
        session[SESSION_KEY] = {"tag": tag, "look": look}
    return look


def busy_line(request) -> str:
    """Today's "busy" line on a fun day, or '' for his usual lines."""
    occasion = today(request).occasion
    return "" if occasion.quiet else occasion.busy


# --- "Why do you look like that?" (owner 2026-12-18: "If someone asks acorn why he looks like he
# does or has turkey feathers for example, he should answer.") Answered here from today's look,
# without the AI and without using up a question.
WEARING = {
    "everyday": "my reading glasses, my book and an oak leaf on my cap",
    "night": "my striped night cap",
    "night2": "my starry night cap",
    "party": "a party hat",
    "earmuffs": "my earmuffs",
    "beanie": "my bobble hat",
    "snowfall": "a cap full of snow",
    "flagpin": "a small flag pin",
    "groundhog": "a groundhog friend",
    "valentine": "some hearts",
    "shamrock": "a shamrock",
    "flower": "a spring flower",
    "butterfly": "a butterfly on my stem",
    "bunny": "bunny ears",
    "earth": "a little globe",
    "arbor": "an oak sapling",
    "mothers": "some flowers",
    "poppy": "a poppy",
    "straw": "my straw sun hat",
    "fathers": "a necktie",
    "juneteenth": "a star badge",
    "flag": "a little flag",
    "usahat": "my stars and stripes hat",
    "school": "an apple and a pencil",
    "labor": "my tools",
    "fall": "an autumn leaf",
    "crown": "a crown of autumn leaves",
    "witch": "a witch hat",
    "pumpkin": "a pumpkin",
    "ghost": "a ghost friend and a bat",
    "turkey": "my turkey feathers",
    "santa": "a Santa hat",
    "elf": "an elf hat",
    "reindeer": "reindeer antlers and a red nose",
    "holly": "a sprig of holly",
    "meeting": "my bow tie",
    "chef": "a chef's hat",
    "yardsale": "a price tag",
    "cleanup": "my hard hat",
    "nightout": "my lantern",
    "welcome": "a welcome banner",
}
_WHY = {
    "night": "It's late, so I've got {w} on. I'm still happy to help!",
    "welcome": "You're new here, so I'm holding {w} this week. Welcome aboard!",
    "community_event": "There's a community event today, so I'm wearing {w}.",
    "annual_meeting": "It's the annual owners' meeting today, so I've put on {w}.",
    "everyday": (
        "I'm an acorn because acorns grow on oak trees and this is Oak Creek. I wear round "
        "glasses and hold a book because I answer by reading the Help guide and the community's "
        "documents, and the oak leaf on my cap is for the community's name. Now and then I dress "
        "up for a season or a holiday."
    ),
    "memorial_day": "Today is Memorial Day. I'm wearing {w} to remember those who served.",
    "veterans_day": "Today is Veterans Day. I'm wearing {w} to remember those who served.",
    "juneteenth": "Today is Juneteenth. I'm wearing {w} to mark the day.",
    "mlk": "Today is Martin Luther King Jr. Day. I'm wearing {w} to mark the day.",
    "presidents": "Today is Presidents' Day. I'm wearing {w} to mark the day.",
}
_SEASONS = {"winter", "spring", "summer", "fall"}
# Things he wears that no question about the community would name with "your" (no house, flag,
# book, tools or snow: "why do you have to approve my house color?" goes to the AI).
_THINGS = (
    r"hat|cap|night ?cap|(turkey )?feathers|ears|bunny ears|antlers|tie|bow ?tie|necktie|"
    r"flowers?|butterfly|earmuffs|beanie|bobble|glasses|pumpkin|ghost|poppy|leaf|outfit|"
    r"costume|badge|lantern|apple|pencil|spatula|price tag|sapling|globe|shamrock|hearts|"
    r"confetti|groundhog"
)
_ABOUT_ME = (
    # "Why do you look like that?", "how come Acorn is dressed up?"
    re.compile(r"\b(why|how come)\b (do|does|are|is) (you|acorn) (look|looking|dressed|wearing)\b"),
    # "Why do you have turkey feathers?", "why are you wearing a night cap?"
    re.compile(
        r"\b(why|how come)\b (do|does|are|is) (you|acorn) (have|got|wearing|in)"
        r"( (a|an|the|those|that|these|this|your|his|on))* (" + _THINGS + r")\b"
    ),
    # "What's with your hat?" (the thing must be his: release 0.132.0 review BUG-002)
    re.compile(
        r"\b(why|how come|what'?s with|what is with|what'?s that|what is that)\b"
        r".*\b(your|acorn'?s) (" + _THINGS + r")\b"
    ),
    # "why the antlers, Acorn?"
    re.compile(r"^why the (" + _THINGS + r")\b.*\b(you|acorn)\b"),
    re.compile(r"\bwhat are you wearing\b|\bwhat is acorn wearing\b"),
)


def asks_about_me(question: str) -> bool:
    """The question asks about Acorn's own look ("why do you have turkey feathers?")."""
    q = " ".join((question or "").lower().replace("\u2019", "'").rstrip("?!. ").split())
    if re.search(r"[?!.]\s+\w", q):
        return False  # a second question goes to the documents (release 0.132.0 BUG-002)
    return any(p.search(q) for p in _ABOUT_ME)


# Words that only fit Acorn (his stem, his cap): the other helpers' own (D-HELPERS).
OTHERS_WEARING = {"butterfly": "a butterfly", "snowfall": "some snow on my head"}


def about_me(request) -> str:
    """The helper explains today's look in their own words (plain on days of remembrance)."""
    now = today(request)
    occasion, wearing = now.occasion, WEARING.get(now.look, "my reading glasses")
    helper = now.helper
    if helper is not None and not helper.is_acorn:
        wearing = OTHERS_WEARING.get(now.look, wearing)
        if now.look == "everyday":
            return helper.helper.about + " Now and then I dress up for a season or a holiday."
    if now.look in NIGHT.looks:
        if occasion.quiet:
            return f"It's late, so I've got {wearing} on."
        key = "night"
    else:
        key = occasion.key
    if key in _WHY:
        text = _WHY[key].format(w=wearing)
    elif key in _SEASONS:
        text = f"It's {occasion.label.lower()}, so I'm wearing {wearing}."
    else:
        text = f"It's {occasion.label}, so I'm wearing {wearing}!"
    if not occasion.quiet and key != "everyday":
        text += " It's just for fun and changes nothing about my answers."
    return text
