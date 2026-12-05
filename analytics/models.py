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
