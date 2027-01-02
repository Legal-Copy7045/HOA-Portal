"""The help assistant (D-ASSISTANT, owner 2026-12-17; optional feature
"help_assistant"; ``community/assistant.py``).

* ``AssistantPassage``: the library it answers from, rebuilt from the
  owners' Help guide and the adopted governing documents whenever they
  change. Public text only.
* ``AssistantLibrary``: one row, the fingerprint of what the library was
  built from.
* ``AssistantQuestion``: a question as asked, with personal details removed
  and WITHOUT who asked, kept ``assistant.keep_days`` days for the board to
  see what people ask, then deleted. One that came by text keeps the reply too.
* ``AssistantUse``: one row per person per day, a count only (no text, no
  time of day), for the per-person daily and monthly limits; deleted after
  40 days. One counter, not a row per question, so nothing lines a
  question up with the login that asked it (release review SEC-001).
* ``AssistantTally``: Helper insights (D-HELPER-INSIGHTS): a count per
  day for one dimension at a time (the topic, the helper, the outcome, the
  hour, phone or computer, the page asked from). Never text, never who;
  each dimension is counted on its own so no row joins an hour to a topic
  or a helper to a page. Kept two years.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class AssistantPassage(models.Model):
    class Source(models.TextChoices):
        GUIDE = "guide", "Help guide"
        DOCUMENT = "document", "Governing document"
        SETTING = "setting", "Portal setting"
        HELP = "help", "How it works page"
        COMMUNITY = "community", "Community guide"

    source = models.CharField(max_length=10, choices=Source.choices)
    # The governing document's kind (declaration, bylaws, rules, amendment),
    # or the guide's slug.
    kind = models.CharField(max_length=40)
    document = models.ForeignKey(
        "documents.Document", null=True, blank=True, on_delete=models.CASCADE, related_name="+"
    )
    title = models.CharField(max_length=200)  # the document's or the guide's title
    label = models.CharField(max_length=200)  # "Declaration § 5.1(g)", a guide task
    url = models.CharField(max_length=300)  # a portal path, never outside
    text = models.TextField()
    position = models.PositiveIntegerField(default=0)
    # Release B, amendments: the section number of a document passage
    # ("5.1(g)"), the section an amendment passage changes ("5.1"), and the
    # amendment's date (the newest amendment wins).
    section = models.CharField(max_length=20, blank=True)
    amends = models.CharField(max_length=20, blank=True)
    dated = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["source", "position", "id"]

    def __str__(self) -> str:
        return self.label


class AssistantLibrary(models.Model):
    fingerprint = models.CharField(max_length=64, blank=True)
    built_at = models.DateTimeField(null=True, blank=True)
    passages = models.PositiveIntegerField(default=0)
    # Listed governing documents with no text the portal can read (a scan).
    unreadable = models.PositiveIntegerField(default=0)

    def __str__(self) -> str:
        return f"assistant library ({self.passages} passages)"


class AssistantQuestion(models.Model):
    class Outcome(models.TextChoices):
        ANSWERED = "answered", "Answered"
        NOT_FOUND = "not_found", "Not in the documents"
        FAILED = "failed", "Could not answer"
        MINE = "mine", "Answered from their own records"

    asked_at = models.DateTimeField(default=timezone.now, db_index=True)
    # Who kind of person asked (resident, board, manager): never who.
    audience = models.CharField(max_length=12)
    text = models.CharField(max_length=500)  # personal details removed
    outcome = models.CharField(max_length=10, choices=Outcome.choices)
    sources = models.CharField(max_length=500, blank=True)  # passage labels
    helpful = models.BooleanField(null=True, blank=True)
    # Helper insights (D-HELPER-INSIGHTS): the question's topic and the helper
    # that answered, so a later "Helpful" tap lands on the right counts.
    topic = models.CharField(max_length=24, blank=True)
    helper = models.CharField(max_length=24, blank=True)
    # Asked by text message (D-SMS-HELPER), and then the reply that went out (owner 2027-01-02:
    # "Include replies"), without the asker's home or any link.
    by_text = models.BooleanField(default=False)
    reply = models.CharField(max_length=1000, blank=True)

    class Meta:
        ordering = ["-asked_at", "-id"]

    def __str__(self) -> str:
        return f"question #{self.pk} ({self.outcome})"


class AssistantUse(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    # The start of the community's day: never the moment of a question.
    at = models.DateTimeField(default=timezone.now)
    count = models.PositiveIntegerField(default=1)

    class Meta:
        indexes = [models.Index(fields=["user", "at"])]
        constraints = [
            models.UniqueConstraint(fields=["user", "at"], name="assistant_use_one_per_day"),
        ]

    def __str__(self) -> str:
        return f"assistant use #{self.pk}"


class AssistantSynonym(models.Model):
    """An everyday word people asked with and the library's own words for it
    (D-ASSISTANT-SYNONYMS, owner 2026-12-17: "auto populate the synonym
    list"). Learned once a day from questions the assistant couldn't answer
    or that were marked not helpful: only the single word goes to the AI,
    and only suggested words that appear in the library are kept. A word
    with no useful match is kept with no terms so it isn't asked again. A
    board member may stop one; it stays stopped and is never learned again."""

    word = models.CharField(max_length=40, unique=True)
    terms = models.CharField(max_length=200, blank=True)  # space separated
    learned_on = models.DateField(default=timezone.localdate)
    stopped = models.BooleanField(default=False)

    class Meta:
        ordering = ["word"]

    def __str__(self) -> str:
        return f"synonym {self.word}"


class AssistantTally(models.Model):
    """Helper insights (D-HELPER-INSIGHTS, owner 2026-12-18): how many
    questions on ``day`` had ``value`` for ``dimension`` (``topic``,
    ``helper``, ``outcome``, ``audience``, ``device``, ``page``, ``hour``,
    and the per-topic and per-helper ratings, gaps and sends). Counts only:
    no text, no login, and one dimension per row."""

    day = models.DateField()
    dimension = models.CharField(max_length=16)
    value = models.CharField(max_length=40)
    count = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["day", "dimension", "value"]
        indexes = [models.Index(fields=["dimension", "day"])]
        constraints = [
            models.UniqueConstraint(
                fields=["day", "dimension", "value"], name="assistant_tally_one_per_value"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.day} {self.dimension}={self.value}: {self.count}"
