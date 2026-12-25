"""Site use counts (owner 2026-12-05, Monday list item 16).

Daily totals only, upserted: one row per day, kind, page (URL name, never an
id or query string), next page (for steps), role group and device class.
No user ids, no IP addresses, no per-person trails. These are not financial,
legal, decision, vote or audit records: rows older than the keeping period
(13 months) are deleted by ``prune_site_use`` (analytics.tasks)."""

from django.db import models


class Kind(models.TextChoices):
    VIEW = "view", "Page opened"
    ENTRY = "entry", "First page of a visit"
    CONTINUED = "continued", "Went on from the first page"
    STEP = "step", "Page to page"
    NOT_FOUND = "not_found", "Page not found"
    REFUSED = "refused", "Page refused"
    FORM_ERROR = "form_error", "Form sent back with an error"
    # Search (0.78.0, owner 2026-12-05): name is "search" or, for an opened
    # result, the search area's key (core.search AREAS, e.g. "lots").
    SEARCH = "search", "Search run"
    SEARCH_EMPTY = "search_empty", "Search with no results"
    SEARCH_OPENED = "search_opened", "Search with a result opened"
    SEARCH_RESULT = "search_result", "Result opened, by type"
    # Owner setup steps (D-SETUP-FUNNEL, owner 2026-12-22): name is the step's
    # key; once per step and visit.
    SETUP_OPENED = "setup_opened", "Setup step opened"
    SETUP_PASSED = "setup_passed", "Setup step passed"


class DailyCount(models.Model):
    day = models.DateField()
    kind = models.CharField(max_length=16, choices=Kind.choices)
    # A URL name, a form's name or "(unknown address)": names from the code.
    name = models.CharField(max_length=100)
    # The next page's URL name (steps only); "" otherwise.
    to_name = models.CharField(max_length=100, blank=True, default="")
    role = models.CharField(max_length=16)
    device = models.CharField(max_length=8)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "kind", "name", "to_name", "role", "device"],
                name="analytics_dailycount_unique",
            )
        ]
        indexes = [models.Index(fields=["day", "kind"], name="analytics_day_kind")]

    def __str__(self) -> str:
        return f"{self.day} {self.kind} {self.name}"


class SearchWord(models.Model):
    """One word searched for, per day (0.78.0, owner 2026-12-05).

    Only words: lower-cased, trimmed, with numbers, email addresses and
    phone-like text dropped before anything is stored
    (``analytics.services.search_words``). Never a person, account, lot,
    role or device with a word. Kept 90 days (``analytics.services.prune``);
    shown only when 3 or more searches used it."""

    day = models.DateField()
    word = models.CharField(max_length=30)
    # False: the search found nothing.
    found = models.BooleanField()
    count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["day", "word", "found"], name="analytics_searchword_unique"
            )
        ]
        indexes = [models.Index(fields=["day"], name="analytics_searchword_day")]

    def __str__(self) -> str:
        return f"{self.day} {self.word}"
