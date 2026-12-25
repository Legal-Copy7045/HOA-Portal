"""Amendment ballots (owner 2026-12-18, "Build the amendment voting").

The board picks one or more sections of the Declaration or the Bylaws and
proposes a change to each: new wording, a rewrite in full, striking the
section, a new section, or moving it to the other document. Each change
shows today's text, the proposed text, the reason and the impact, and its
document. Owners vote on each change separately, on one ballot.

Each change is a formal vote of its document's type (G-02 thresholds: the
Declaration's three quarters of all homes, the Bylaws' own share), tied to a
scheduled owners' meeting whose notice went out at least 14 days before it;
ballots before the meeting are absentee ballots and close when the meeting
starts (owner's choice 2026-12-18, Declaration § 13.1, 68 Pa.C.S.
§ 5306(a)(6)(ii)). An independent teller (an owner, never a board member or
the manager) is named once per ballot and certifies the count.

A ballot and its changes are edited only while a draft; the database
refuses any change once it opens (the services refuse first).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.utils import timezone


class AmendDocument(models.TextChoices):
    DECLARATION = "declaration", "Declaration"
    BYLAWS = "bylaws", "Bylaws"


# The G-02 vote type each document's amendments use.
DOCUMENT_VOTE_TYPES = {
    AmendDocument.DECLARATION: "declaration_amendment",
    AmendDocument.BYLAWS: "bylaws_amendment",
}


class AmendKind(models.TextChoices):
    CHANGE = "change", "Change the wording"
    REWRITE = "rewrite", "Rewrite in full"
    STRIKE = "strike", "Strike the section"
    ADD = "add", "Add a new section"
    MOVE = "move", "Move to the other document"


class AmendmentBallotStatus(models.TextChoices):
    DRAFT = "draft", "Draft"
    OPEN = "open", "Open"


class AmendmentBallot(models.Model):
    """One ballot of proposed amendments, sent to the owners together."""

    title = models.CharField(max_length=200)
    # The cover letter's purpose paragraph: why the board proposes these.
    purpose = models.TextField()
    meeting = models.ForeignKey(
        "governance.Meeting", on_delete=models.PROTECT, related_name="amendment_ballots"
    )
    teller = models.ForeignKey(
        "community.Person", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    closes_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=8,
        choices=AmendmentBallotStatus.choices,
        default=AmendmentBallotStatus.DRAFT,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now)
    opened_at = models.DateTimeField(null=True, blank=True)
    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return self.title


class Amendment(models.Model):
    """One proposed change to one section: its own question on the ballot."""

    ballot = models.ForeignKey(AmendmentBallot, on_delete=models.PROTECT, related_name="amendments")
    position = models.PositiveSmallIntegerField()
    document = models.CharField(max_length=12, choices=AmendDocument.choices)
    kind = models.CharField(max_length=8, choices=AmendKind.choices, default=AmendKind.CHANGE)
    section = models.CharField(max_length=20)
    heading = models.CharField(max_length=200, blank=True)
    # The amendment in one line for owners (owner 2026-12-21, the easier
    # booklet): "At a glance" and the top of its page; the heading if empty.
    summary = models.CharField(max_length=160, blank=True)
    current_text = models.TextField(blank=True)
    proposed_text = models.TextField(blank=True)
    # A struck section: what applies instead (the Act, another section, nothing).
    applies_instead = models.TextField(blank=True)
    # A move: where the section goes.
    moves_to_document = models.CharField(max_length=12, choices=AmendDocument.choices, blank=True)
    moves_to_section = models.CharField(max_length=20, blank=True)
    reason = models.TextField()
    impact = models.TextField()
    # 68 Pa.C.S. § 5219(d): a change to a use of a home, an allocated
    # interest, a boundary or a Declarant right needs every affected owner and
    # the Declarant, never a ballot like this one; the board says so here and
    # the ballot cannot open until the change is taken off it. The board must
    # answer for every amendment ("no" or "yes"); an unanswered one ("", as a
    # picked section starts) never opens (Aikido PR 232: never a checkbox
    # that is off by default).
    special_matter = models.CharField(
        max_length=3, blank=True, choices=[("no", "No"), ("yes", "Yes")]
    )
    # Set when the ballot opens: the formal vote that counts this question.
    vote = models.OneToOneField(
        "governance.Vote",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="amendment",
    )
    # A move must also reach the receiving document's majority, frozen at opening.
    also_vote_type = models.CharField(max_length=32, blank=True)
    also_pass_percent = models.PositiveSmallIntegerField(null=True, blank=True)
    also_basis = models.CharField(max_length=8, blank=True)
    also_citation = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["ballot", "position", "id"]
        constraints = [
            models.UniqueConstraint(fields=["ballot", "position"], name="amendment_one_position"),
        ]

    def __str__(self) -> str:
        return f"{self.get_document_display()} § {self.section}"

    @property
    def label(self) -> str:
        return f"{self.get_document_display()} § {self.section}"

    @property
    def reworded(self) -> bool:
        """A move whose wording also changes (owner 2026-12-21: owners must
        see plainly that it is moved AND amended)."""
        if self.kind != AmendKind.MOVE:
            return False
        return " ".join((self.proposed_text or "").split()) != " ".join(
            (self.current_text or "").split()
        ) and bool((self.proposed_text or "").strip())

    @property
    def kind_title(self) -> str:
        """The type of change as owners read it: "Move and reword" for a
        move that also changes its words."""
        if self.reworded:
            return "Move to the other document and reword"
        return self.get_kind_display()
