"""Registry of governing rules (CLAUDE.md rule 6).

Each rule's *value* and *citation* are data in community.GoverningRule, set
by the board from the Declaration, bylaws or a recorded board decision. Code
reads them through ``rule()``; nothing here hard-codes a community's numbers.
Defaults are used only when noted, and a rule without a citation is listed
as needing attention on the board dashboard.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from dataclasses import dataclass

CENTS, DAYS, INT, PERCENT, BOOL, TEXT = "cents", "days", "int", "percent", "bool", "text"
# A calendar date, stored as YYYY-MM-DD (the go-live grace period, 2026-12-01).
DATE = "date"
# Stored as whole hundredths of a percent (basis points), typed and shown as a
# percent: "3" or "2.5" on the page is 300 or 250 in the database (WT-007).
BASIS_POINTS = "bp"


@dataclass(frozen=True)
class RuleSpec:
    key: str
    label: str
    kind: str
    default: str | None = None  # used until the board sets a value
    group: str = "General"
    help: str = ""
    maximum: int | None = None  # a hard upper limit (card-network caps)
    minimum: int | None = None  # a hard lower limit (security floors, D58)
    # D124: a TEXT rule whose value is one of these (key, label) pairs, or
    # with ``multiple`` a comma-separated set of them ("none" for an empty
    # set). People see the labels; the governing-documents reader may return
    # a key or a label.
    choices: tuple[tuple[str, str], ...] = ()
    multiple: bool = False
    # D124: values that may be saved only with a citation (the board may
    # decide by majority without a meeting only where the Bylaws allow it).
    citation_required_for: tuple[str, ...] = ()
    # For a yes/no rule whose two answers are a clear choice (D127): the labels
    # the setup wizard shows for "true" and "false".
    bool_labels: tuple[str, str] | None = None
    # Every value needs a citation (a board resolution), not only some values.
    citation_required: bool = False
    # D205: a blank value is a complete answer (an optional requirement the
    # documents may not set); it never needs attention while blank.
    optional: bool = False

    # Owner 2026-12-02: whether the rule is governing (it comes from the
    # Declaration, Bylaws, Rules and Regulations, a board resolution or the
    # law, so it is recorded with a citation) or an operational choice the
    # board or a sysadmin makes (no citation asked or flagged). Classified by
    # group and key in GOVERNING_GROUPS, OPERATIONAL_GROUPS and
    # OPERATIONAL_KEYS below (a test checks every group is classified).
    @property
    def cited(self) -> bool:
        if self.citation_required or self.citation_required_for:
            return True
        return self.group not in OPERATIONAL_GROUPS and self.key not in OPERATIONAL_KEYS

    # The setup wizard gives a list of choices, and free text (a provision, a
    # description), the whole row, its citation beneath: a short column cut the
    # text off (walk 2026-12-17, the officers' Bylaws provision on Resale).
    @property
    def wide(self) -> bool:
        return self.multiple or (self.kind == TEXT and not self.choices)

    # Labels and help may name the monthly charge with {term}/{Terms}
    # placeholders (community/terms.py, D42); people always see these.
    @property
    def shown_label(self) -> str:
        from community.terms import term_text

        return term_text(self.label)

    @property
    def shown_help(self) -> str:
        from community.terms import term_text

        return term_text(self.help)


# D205: the Declaration's or Bylaws' insurance requirements.
INSURANCE_REQ_GROUP = "Insurance requirements"
INSURANCE_SOURCE_HELP = (
    "Optional: where it comes from, in your own words (for example Declaration §6.3, a "
    "lender's requirement or a board resolution)."
)
# The citation's first words name the source (documents.insurance.source_of).
INSURANCE_SOURCES = (
    ("Declaration", "Declaration"),
    ("Bylaws", "Bylaws"),
    ("68 Pa.C.S.", "The Act"),
    ("Board resolution", "Board resolution"),
    ("Lender:", "Lender"),
    ("Other:", "Other requirement"),
)

# D-AI-CHECKS: when the AI service is checked (``ai.check_hours``); "a-b" runs from hour a up to
# hour b in the community's time zone (core.provider_checks.check_hours reads it).
AI_CHECK_HOURS = (
    ("all", "Around the clock"),
    ("6-23", "6 a.m. to 11 p.m."),
    ("7-22", "7 a.m. to 10 p.m."),
    ("8-20", "8 a.m. to 8 p.m."),
)


def group_title(group: str, term=None) -> str:
    """The heading people see for a group: the "Dues" group is named after
    the board's word for the monthly charge ("Assessments", D42)."""
    if group == "Dues":
        from community.terms import charge_term

        return (term or charge_term()).variants()["Terms"]
    return group


# D72: records retention by document category (documents/retention.py):
# (category, what people call it, what the period counts from, default
# years; 0 keeps forever). Defaults and their basis: community/pa_law.py.
AFTER_DATE, AFTER_SUPERSEDED, AFTER_CONTRACT_END = "date", "superseded", "contract_end"
BASIS_PHRASES = {
    AFTER_DATE: "after the document's date",
    AFTER_SUPERSEDED: "after a newer version replaces them",
    AFTER_CONTRACT_END: "after the contract ends",
}
RECORDS_SCHEDULE: tuple[tuple[str, str, str, str], ...] = (
    ("governing", "governing documents (old versions)", AFTER_SUPERSEDED, "0"),
    ("policies", "rules and policies (old versions)", AFTER_SUPERSEDED, "0"),
    ("minutes", "meeting minutes", AFTER_DATE, "0"),
    ("financial", "financial records", AFTER_DATE, "7"),
    ("forms", "forms (old versions)", AFTER_SUPERSEDED, "3"),
    ("arc", "architectural guidelines (old versions)", AFTER_SUPERSEDED, "0"),
    ("lot", "documents about one home", AFTER_DATE, "0"),
    ("insurance", "insurance policies and certificates (old versions)", AFTER_SUPERSEDED, "0"),
    ("contracts", "contracts", AFTER_CONTRACT_END, "7"),
    ("other", "other documents (old versions)", AFTER_SUPERSEDED, "0"),
)


# Owner 2026-12-04 (D-B076-COSTS): processing costs per way of paying, the
# processor's published prices as defaults (cards 2.9% + $0.30; bank 0.8%,
# at most $5.00). Percent at most 10%, fee at most $10.00, cap blank or
# positive (a blank cap is no cap, ``recorded_blank``).
PROCESSING_COST_DEFAULTS: tuple[tuple[str, str, str, str, str | None], ...] = (
    ("bank", "bank account", "80", "0", "500"),
    ("debit", "debit card", "290", "30", None),
    ("credit", "credit card", "290", "30", None),
)


def _processing_cost_specs() -> list[RuleSpec]:
    specs = []
    for method, words, bp, fixed, cap in PROCESSING_COST_DEFAULTS:
        specs += [
            RuleSpec(
                f"payments.cost_{method}_bp",
                f"HOA cost to process a {words} payment: percent (%)",
                BASIS_POINTS,
                bp,
                "Online payments",
                f"The processor's percent on each {words} payment, of the amount charged "
                "(surcharge included). At most 10%. Never charged to the payer"
                + (
                    "; it also caps the credit card surcharge: the surcharge on a payment is "
                    "never more than this cost on that payment (0 here and in the fixed fee "
                    "means no surcharge)."
                    if method == "credit"
                    else "; used only to show the cost."
                ),
                maximum=1000,
            ),
            RuleSpec(
                f"payments.cost_{method}_fixed_cents",
                f"HOA cost to process a {words} payment: fixed fee",
                CENTS,
                fixed,
                "Online payments",
                f"Added to the percent on each {words} payment. At most $10.00."
                + (" It also caps the credit card surcharge." if method == "credit" else ""),
                maximum=1000,
            ),
            RuleSpec(
                f"payments.cost_{method}_cap_cents",
                f"HOA cost to process a {words} payment: most per payment",
                CENTS,
                cap,
                "Online payments",
                f"The most one {words} payment costs, whatever the percent. Leave blank for no "
                "limit."
                + (" It also caps the credit card surcharge." if method == "credit" else ""),
                minimum=1,
            ),
        ]
    return specs


REGISTRY: dict[str, RuleSpec] = {
    spec.key: spec
    for spec in [
        # D42: what the monthly charge is called on pages, emails, letters and
        # new ledger entries. No default here: the Act's own word
        # ("assessments") is the statutory fallback in community/pa_law.py.
        RuleSpec(
            "charge.term",
            "Official name of the regular monthly charge",
            TEXT,
            None,
            "Dues",
            "The title in your covenants, e.g. Assessment or Common Facility Assessment. For an "
            "unusual plural type both: Levy / Levies. Used on new charges in the books and on "
            "legal papers, and everywhere else unless you set an everyday name below; charges "
            "already posted keep their wording.",
        ),
        # D-EVERYDAY-TERM (owner 2026-12-18): the official title above can be
        # long ("Common Facility Assessment"); owners read this shorter name on
        # pages, statements, emails, letters and the help assistant. Legal
        # papers and the books keep the official title (community/terms.py).
        RuleSpec(
            "charge.everyday_term",
            "Everyday name for the monthly charge",
            TEXT,
            None,
            "Dues",
            'What owners call it day to day, e.g. Dues or HOA fee (without "monthly": the '
            "portal adds it where it fits). Shown on pages, "
            "statements, emails, letters and Acorn's answers; delinquency notices, payment plan "
            "agreements, resale certificates and the books keep the official title above. "
            "Leave blank to use the official title everywhere.",
            optional=True,
        ),
        RuleSpec(
            "dues.monthly_cents",
            "Monthly {term} per home",
            CENTS,
            None,
            "Dues",
            "Charged on the 1st of each month to every home's account.",
        ),
        RuleSpec(
            "dues.due_day",
            "Day of the month the {term} is due",
            DAYS,
            "1",
            "Dues",
            "From 1 to 28, so it is the same day in every month.",
            minimum=1,
            maximum=28,
        ),
        RuleSpec(
            "dues.auto_post",
            "Post the monthly {term} automatically on the 1st",
            BOOL,
            "false",
            "Dues",
            "Board decision. Recording the date of the portal's first charge turns it on. "
            "Otherwise the board posts each month with a button.",
        ),
        RuleSpec(
            "dues.prorate_first_month",
            "Prorate a new home's first month",
            BOOL,
            "true",
            "Dues",
            "D175 (owner 2026-12-07): when a home gets its first owner, the {term} for the "
            "month the ownership starts is charged by day (e.g. 11 of 30 days). Sales between "
            "owners are whole months; the title company prorates at closing.",
        ),
        RuleSpec(
            "late_fee.cents",
            "Late fee per late month",
            CENTS,
            None,
            "Dues",
            "The Declaration provides for interest, not for a late fee: nobody can charge one "
            "until the board's resolution is recorded here as the citation. The board posts it "
            "from the late list, or the portal does once turned on in Settings, Automations.",
        ),
        RuleSpec(
            "collections.notice_days",
            "Days given in a delinquency notice to bring the account current",
            DAYS,
            "10",
            "Dues",
            "Printed in the first and second notices (collection policy).",
        ),
        RuleSpec(
            "collections.courtesy_reminder_day",
            "Day of the month for a courtesy email to owners with a past-due balance",
            INT,
            None,
            "Dues",
            "Blank means no courtesy emails. Formal notices are the printed letters.",
        ),
        RuleSpec(
            "texts.dues_reminder_days",
            "Days before a payment is due to text people who chose {term} reminders",
            INT,
            "3",
            "Notices",
            "Only owners and household members who turned on {Term} reminders on My profile, and "
            "only when automatic payments or a credit won't cover it. Sent once a month, in the "
            "daytime. 0 means no reminder texts.",
            maximum=28,
        ),
        RuleSpec(
            "accounting.1099_threshold_cents",
            "Payments to a vendor in a year at which a 1099 is likely needed",
            CENTS,
            "200000",
            "Dues",
            "Used to flag vendors on the 1099 worksheet; the treasurer decides.",
        ),
        RuleSpec(
            "late_fee.grace_days",
            "Days after the due date before a payment is late",
            DAYS,
            None,
            "Dues",
        ),
        RuleSpec(
            "invoice.dual_approval_cents",
            "Invoice amount needing two board approvals",
            CENTS,
            "50000",
            "Invoices",
            "Two approvals at the security level's amount (Medium: $2,500) unless the board "
            "sets its own.",
        ),
        # 0.55 (invoice UX): spending against approved estimates and contracts.
        RuleSpec(
            "workorder.estimate_over_percent",
            "Flag an invoice this far over its work order's approved estimate (%)",
            PERCENT,
            "10",
            "Invoices",
            "The invoice page warns, and approving it needs a note saying why. The work "
            "order with its approved estimate stands in for a purchase order.",
        ),
        RuleSpec(
            "contract.missing_invoice_grace_days",
            "Days past a contract's usual invoice interval before a missing invoice is flagged",
            DAYS,
            "15",
            "Invoices",
            "Added to the contract's month, quarter or year: 15 flags a monthly contract "
            "with no invoice for 45 days on My items.",
        ),
        RuleSpec(
            "arc.completeness_days",
            "Days to check an ARC request is complete",
            DAYS,
            None,
            "Architectural review",
        ),
        RuleSpec(
            "arc.review_days",
            "Days to decide a complete ARC request",
            DAYS,
            None,
            "Architectural review",
        ),
        RuleSpec(
            "arc.deemed_approval",
            "Request is deemed approved if not decided in time",
            BOOL,
            None,
            "Architectural review",
        ),
        RuleSpec(
            "arc.appeal_days",
            "Days an applicant has to appeal an ARC decision",
            DAYS,
            None,
            "Architectural review",
        ),
        RuleSpec(
            "arc.approvals_required",
            "Committee members who must agree to decide an ARC request",
            INT,
            "2",
            "Architectural review",
            "The decision (approve, approve with conditions, approve pending a permit, deny or "
            "send back for changes) takes effect when this many committee members not recused "
            "record the same one. Nobody counts on their own request. 1 suits a very small "
            "committee only: one member then decides alone, with no second member checking.",
            minimum=1,
            maximum=9,
        ),
        RuleSpec(
            "arc.refer_days_before_deadline",
            "Business days before the ARC review deadline to send a request short of reviewers "
            "to the board meeting",
            INT,
            "5",
            "Architectural review",
            "When too few committee members not recused can decide a request, the board is "
            "first asked to appoint another reviewer. If it is still short this many business "
            "days before the review deadline, it goes on the next board meeting's agenda "
            "(never on the day the review starts).",
            minimum=1,
            maximum=30,
        ),
        RuleSpec(
            "arc.appeal_approvals_required",
            "Board members who must agree to decide an ARC appeal",
            INT,
            "2",
            "Architectural review",
            "Board members who took no part in the original decision and are not recused. If "
            "fewer remain, the appeal goes to the next board meeting.",
            minimum=1,
            maximum=9,
        ),
        RuleSpec(
            "arc.clock_on_resubmission",
            "When an owner resubmits after changes were requested, the review clock",
            TEXT,
            "restart",
            "Architectural review",
            "Restart: a full review period from the resubmission. Continue: the days that were "
            "left when the request was sent back.",
            choices=(("restart", "Restarts"), ("continue", "Continues where it stopped")),
        ),
        RuleSpec(
            "arc.return_votes_required",
            "Committee members needed to send an ARC request back to the owner (changes or a "
            "township permit)",
            INT,
            "1",
            "Architectural review",
            'Owner 2026-12-14: one member\'s "send back for changes" or "approve pending '
            'township permit" vote returns the request to the owner at once, waiting for '
            "their update; it is not an approval. Set a higher number to have that many agree "
            "first (never more than the members needed to decide).",
            minimum=1,
            maximum=9,
        ),
        RuleSpec(
            "arc.deny_and_return",
            "When one member votes to deny and another to send the request back to the owner",
            TEXT,
            "wait",
            "Architectural review",
            "Wait (owner 2026-12-14): a vote to deny goes to the full committee, holding the "
            "request in review until enough members agree on one decision. Return: the request "
            "still goes back to the owner for their update, and the committee votes again on "
            "the updated request.",
            choices=(
                ("return", "It goes back to the owner"),
                ("wait", "It waits until the members agree"),
            ),
        ),
        RuleSpec(
            "arc.resubmit_days",
            "Days an owner has to resubmit after changes were requested",
            DAYS,
            "90",
            "Architectural review",
            "After this the request closes as withdrawn (not denied); the owner can start "
            "a new one.",
        ),
        RuleSpec(
            "arc.signoff_respond_days",
            "Days neighbors are asked to respond within",
            DAYS,
            "14",
            "Architectural review",
            "Shown to neighbors as 'Please respond by ...'. Neighbors who have not answered are "
            "reminded before it; at the deadline the request moves on as the next rule says.",
            minimum=1,
            maximum=90,
        ),
        # D-ARC-ACK (owner 2026-12-04): reminders to acknowledge an approval.
        RuleSpec(
            "arc.approval_reminder_days",
            "Remind owners to acknowledge an ARC approval every (days)",
            DAYS,
            "3",
            "Architectural review",
            "Until an owner of the home acknowledges the approval wording, the decision letter "
            "is emailed again this often, with the link to the request. Reminders stop after 12 "
            "emails, when "
            "an owner acknowledges, when the request is withdrawn or closed, or when the home "
            "is sold.",
            minimum=1,
            maximum=30,
        ),
        RuleSpec(
            "arc.approval_unacknowledged_days",
            "Tell the board when an ARC approval is still not acknowledged after (days)",
            DAYS,
            "30",
            "Architectural review",
            'The board then sees "Approval not acknowledged" on My items, with Stop '
            "reminders. From then on the owners are reminded weekly, until 12 emails in all. A "
            "home whose owners have no email is shown at once.",
            minimum=1,
            maximum=365,
        ),
        # 0.48.0: reminders, and what happens at the deadline.
        RuleSpec(
            "arc.signoff_first_reminder_days",
            "First reminder to neighbors who have not answered (days before the deadline)",
            DAYS,
            "7",
            "Architectural review",
            "By email to a neighbor with a portal login; for one without, a paper reminder "
            "appears on My items for the committee to mail. 0: no first reminder.",
            maximum=90,
        ),
        RuleSpec(
            "arc.signoff_last_reminder_days",
            "Last reminder to neighbors who have not answered (days before the deadline)",
            DAYS,
            "2",
            "Architectural review",
            "0: no last reminder.",
            maximum=90,
        ),
        RuleSpec(
            "arc.signoff_on_no_response",
            "At the deadline, if some neighbors have not answered",
            TEXT,
            "proceed",
            "Architectural review",
            "proceed: the request goes to the committee and each neighbor who did not answer is "
            "recorded as 'no response' (neither an approval nor an objection); a late answer is "
            "still recorded and shown to the committee before it decides. wait: the request "
            "waits for every answer (cite the governing document that requires it).",
            choices=(
                ("proceed", "Go to the committee without the missing answers"),
                ("wait", "Wait for every neighbor's answer"),
            ),
            citation_required_for=("wait",),
        ),
        RuleSpec("violation.cure_days", "Days given to cure a violation", DAYS, None, "Violations"),
        RuleSpec(
            "violation.hearing_notice_days",
            "Notice before a violation hearing",
            DAYS,
            None,
            "Violations",
        ),
        RuleSpec(
            "meeting.owner_notice_days", "Notice to owners before a meeting", DAYS, None, "Meetings"
        ),
        RuleSpec(
            "meeting.packet_notice_days",
            "Days before a meeting the board packet is ready",
            DAYS,
            "7",
            "Meetings",
            "Board members are told the board packet is ready this many days before each "
            "meeting (or when it is built, if later), by their own choice of board email. Record "
            "where it comes from (the Bylaws or a board resolution). 0 switches the notice off.",
            maximum=60,
        ),
        RuleSpec(
            "meeting.recordings_allowed",
            "The board may record owners' meetings",
            BOOL,
            "true",
            "Meetings",
            "68 Pa.C.S. § 5308(e): unless the Bylaws say otherwise, the board may record a "
            "meeting of the association if the presiding officer announces it at the start. "
            "The recording stays available to owners for at least six months. Turn this off "
            "only if your Bylaws forbid recording.",
            bool_labels=("Allowed (the Act's default)", "Not allowed (the Bylaws forbid it)"),
        ),
        RuleSpec(
            "meeting.quorum_fallback",
            "Quorum fallback after two owners' meetings without a quorum",
            BOOL,
            "true",
            "Meetings",
            "68 Pa.C.S. § 5309(a)(2): if the association fails to meet a quorum at two meetings in "
            "a row, the next adjourned meeting may use 15 Pa.C.S. § 5756(b): those who attend "
            "are a quorum for electing directors, and (with 15 days of adjournment and a notice "
            "that says so) for the matters in the notice. Turn this off only if the Declaration "
            "or Bylaws provide otherwise.",
            bool_labels=(
                "Use it (the Act's default)",
                "Do not use it (our documents say otherwise)",
            ),
        ),
        RuleSpec(
            "records.response_days", "Days to respond to a records request", DAYS, None, "Records"
        ),
        RuleSpec(
            "vendor_reviews.per_day",
            "New vendor reviews each person may write in a day",
            INT,
            "3",
            "Vendor reviews",
            "Keeps one person from filling the board's queue. Edits of a review are limited "
            "separately (six versions of one review).",
            minimum=1,
            maximum=20,
        ),
        RuleSpec(
            "vendor_reviews.photo_max_side",
            "Longest side of a review photo as stored (pixels)",
            INT,
            "1600",
            "Vendor reviews",
            "Every photo is re-encoded when it is added: resized so its longest side is at "
            "most this (never enlarged) and stripped of all location and camera data. "
            "Larger means sharper and bigger files. A thumbnail 400 pixels wide is made too.",
            minimum=800,
            maximum=4000,
        ),
        RuleSpec(
            "vendor_reviews.photo_quality",
            "JPEG quality of a stored review photo (50 to 95)",
            INT,
            "80",
            "Vendor reviews",
            "Higher is sharper and makes bigger files; 80 gives about 200 to 400 KB for "
            "a typical phone photo.",
            minimum=50,
            maximum=95,
        ),
        # D-ASSISTANT (owner 2026-12-17): the help assistant's limits.
        RuleSpec(
            "assistant.per_day",
            "Questions each person may ask the help assistant in a day",
            INT,
            "10",
            "Help assistant",
            "Keeps the AI bill small: once a person reaches it, the Ask Acorn button "
            "says Back tomorrow until midnight. The portal-wide monthly AI limit (Server "
            "warnings) applies as well. 0: no limit for each person (the monthly AI limit still "
            "applies).",
            minimum=0,
            maximum=1000,
        ),
        RuleSpec(
            "assistant.per_month",
            "Questions each person may ask the help assistant in a month",
            INT,
            "60",
            "Help assistant",
            "As the daily number, for the calendar month. 0: no monthly limit for each person.",
            minimum=0,
            maximum=10_000,
        ),
        # D-ASSISTANT-THINKING (owner 2026-12-18: "make the thinking concept something tunable
        # in the portal settings"): how much the AI model thinks before it answers.
        RuleSpec(
            "assistant.thinking",
            "How hard the help assistant thinks before answering",
            TEXT,
            "least",
            "Help assistant",
            "Less thinking answers sooner; more can help with harder questions about the "
            "documents but takes longer and uses more of the monthly AI allowance. Questions "
            "about a person's own account are answered by the portal and never wait for this.",
            choices=(
                ("least", "As little as possible (quickest)"),
                ("low", "A little"),
                ("medium", "Some"),
                ("high", "A lot (slowest)"),
                ("google", "Whatever Google's model does by default"),
            ),
        ),
        # D-AI-CHECKS (owner 2026-12-18: "they could be settings on the AI tool, so they can be
        # tuned without a release each time"): how often the portal checks that Gemini answers
        # (core/provider_checks.py) and how long a failure hides Ask Acorn (core/ai_usage.py).
        RuleSpec(
            "ai.check_minutes",
            "Minutes between checks that the AI service is answering",
            INT,
            "15",
            "Help assistant",
            "Each check only asks Google for the AI model's description: nothing is sent and "
            "nothing is billed. A question that was answered in that time counts as the check.",
            minimum=5,
            maximum=240,
        ),
        RuleSpec(
            "ai.check_hours",
            "When the AI service is checked",
            TEXT,
            "all",
            "Help assistant",
            "Owners can ask Acorn at any hour, so around the clock is the default. Outside these "
            "hours a failed question still sets Acorn to the portal's own answers, and the next "
            "question tries again.",
            choices=AI_CHECK_HOURS,
        ),
        RuleSpec(
            "ai.recheck_minutes",
            "Minutes between checks while the AI service is down",
            INT,
            "2",
            "Help assistant",
            "After a failed check or a failed question the portal checks this often until the "
            "service answers again, and brings Acorn's full answers back as soon as it does.",
            minimum=1,
            maximum=60,
        ),
        RuleSpec(
            "ai.hide_minutes",
            "Minutes Acorn answers only from the portal after the AI service fails",
            INT,
            "15",
            "Help assistant",
            "The longest Acorn answers only from the portal (balance, statements, payment method, "
            "home) after a failure; a check that finds the service answering brings his full "
            "answers back sooner. A short busy spell (Google's \u201coverloaded\u201d or a rate "
            "limit, after the backup models were tried too) lasts 2 minutes only.",
            minimum=1,
            maximum=240,
        ),
        # D-HELPERS (owner 2026-12-18): who the help assistant is for everyone who hasn't
        # picked their own on My profile.
        RuleSpec(
            "assistant.helper",
            "The community's help assistant helper",
            TEXT,
            "acorn",
            "Help assistant",
            "Who answers in Ask: the name and drawing people see until they pick their own "
            "on My profile. Only the name, the drawing and a few playful lines change; the "
            "answers are the same whoever is chosen.",
            choices=(
                ("acorn", "Acorn (an acorn in reading glasses)"),
                ("marina", "Marina (an otter)"),
                ("oakley", "Oakley (an owl)"),
                ("benny", "Benny (a beaver in a hard hat)"),
                ("rusty", "Rusty (a fox)"),
                ("hazel", "Hazel (a squirrel)"),
                ("duncan_lilly", "Duncan and Lilly (two bulldogs who take turns)"),
                ("mittens", "Mittens (a tabby cat)"),
                ("porch", "Porch (a little house)"),
                ("plain", "Help (no character)"),
            ),
        ),
        # D-ACORN-WEATHER (owner 2026-12-19): a short remark about snow, a storm or strong
        # wind in the helper's first message.
        RuleSpec(
            "assistant.weather",
            "The helper mentions snow, storms and strong wind",
            BOOL,
            "true",
            "Help assistant",
            "When it is snowing, a thunderstorm is about or the wind is very strong, the "
            "helper's first message may carry one short friendly remark about it. The weather "
            "comes from the community's weather service (Pirate Weather) at the "
            "community's location; nothing about anyone is sent, and nothing about the weather "
            "goes to the AI. Without the community's location there is no remark.",
        ),
        RuleSpec(
            "assistant.keep_days",
            "Days the help assistant keeps questions (without names)",
            DAYS,
            "30",
            "Help assistant",
            "Questions are kept without the asker's name, with personal details removed, so "
            "the board can see what people ask and improve the Help guides; then deleted. One "
            "asked by text keeps the reply it got too. 0 keeps none.",
            minimum=0,
            maximum=90,
        ),
        # D-COMMUNITY-GUIDE (owner 2026-12-18): the state's extra ready-made topics.
        RuleSpec(
            "guide.state_pack",
            "State topics in the Community guide",
            TEXT,
            "pa",
            "Community guide",
            "Adds the ready-made topics that only apply in your state (for Pennsylvania: "
            "homestead exclusion, earned income tax, dog licenses, use and occupancy "
            "inspections and more). None shows the topics every community shares.",
            choices=(("pa", "Pennsylvania"), ("none", "None")),
        ),
        RuleSpec("resale.fee_cents", "Resale certificate fee", CENTS, None, "Resale"),
        RuleSpec(
            "resale.deadline_days", "Days to provide a resale certificate", DAYS, None, "Resale"
        ),
        # Capital contribution on a sale (0.55.0, ledger/capital_contribution.py):
        # often called a working-capital or initiation fee; the buyer pays it.
        RuleSpec(
            "resale.capital_contribution_cents",
            "Capital contribution a buyer pays on a sale (fixed amount)",
            CENTS,
            None,
            "Resale",
            "A fixed amount the buyer of a home pays to the association when the sale is "
            "recorded (often called a working-capital or initiation fee). Leave empty to use "
            "a number of months of the monthly {term} instead, or for none.",
        ),
        RuleSpec(
            "resale.capital_contribution_months",
            "Capital contribution a buyer pays on a sale (months of the {term})",
            INT,
            None,
            "Resale",
            "Used only when no fixed amount is set: the buyer pays this many months of the "
            "monthly {term}. Empty or 0: no capital contribution.",
            maximum=24,
        ),
        RuleSpec(
            "resale.capital_contribution_fund",
            "Fund the capital contribution goes to",
            TEXT,
            "reserve",
            "Resale",
            "Always the reserve fund: capital contributions never count as operating income "
            "(owner decision D-CAPRES, 2026-12-12).",
            choices=(("reserve", "Reserve fund"),),
        ),
        RuleSpec(
            "resale.capital_contribution_exemptions",
            "Transfers the board may exempt from the capital contribution",
            TEXT,
            "spouse,trust,estate",
            "Resale",
            "The types of transfer the Declaration exempts. For each sale the board may check "
            "one with a reason; a second board member approves the exemption.",
            choices=(
                ("spouse", "To a spouse or former spouse"),
                ("trust", "To the owner's own trust"),
                ("estate", "To heirs or the estate of a deceased owner"),
                ("family", "To a child, parent or other close relative"),
                ("lender", "To a lender by foreclosure or deed in lieu"),
            ),
            multiple=True,
        ),
        # The resale certificate's answers (68 Pa.C.S. § 5407(a), 0.89.0, owner
        # 2026-12-09): no defaults, so a certificate is never issued with an
        # answer nobody gave (ledger/resale.py refuses Issue and names it).
        RuleSpec(
            "resale.cert.voting",
            "Resale certificate: cumulative or class voting (item 13)",
            TEXT,
            None,
            "Resale",
            "Whether the Declaration provides for cumulative voting or class voting.",
            choices=(
                ("neither", "Neither cumulative nor class voting"),
                ("cumulative", "Cumulative voting"),
                ("class", "Class voting"),
                ("both", "Both cumulative and class voting"),
            ),
        ),
        RuleSpec(
            "resale.cert.master",
            "Resale certificate: master association (item 15)",
            TEXT,
            None,
            "Resale",
            "Whether the planned community is, is part of, or could become (part of) a master "
            "association.",
            choices=(
                ("no", "Is not and could not become a master association or part of one"),
                ("is_master", "Is a master association"),
                ("part_of", "Is part of a master association"),
                ("could", "Could become a master association or part of one"),
            ),
        ),
        RuleSpec(
            "resale.cert.master_details",
            "Resale certificate: the master association (item 15)",
            TEXT,
            None,
            "Resale",
            "Unless the answer is no: which master association, or how it could become one.",
        ),
        RuleSpec(
            "resale.cert.timeshare",
            "Resale certificate: time-share estates (item 16)",
            TEXT,
            None,
            "Resale",
            "Whether any units may be owned in time-share estates.",
            choices=(("none", "No units"), ("some", "Some units")),
        ),
        RuleSpec(
            "resale.cert.timeshare_units",
            "Resale certificate: units that may be time-share estates (item 16)",
            TEXT,
            None,
            "Resale",
            "Only when some may be: which units.",
        ),
        RuleSpec(
            "resale.cert.timeshare_max",
            "Resale certificate: the most time-share estates that may be created (item 16)",
            INT,
            None,
            "Resale",
            "Only when some units may be time-share estates.",
        ),
        RuleSpec(
            "resale.cert.merger",
            "Resale certificate: the declarant's right to merge or consolidate (item 17)",
            TEXT,
            None,
            "Resale",
            "Whether the declarant retains the special declarant right to cause a merger or "
            "consolidation of the planned community.",
            choices=(("not_retained", "Not retained"), ("retained", "Retained")),
        ),
        RuleSpec(
            "resale.cert.merger_details",
            "Resale certificate: the merger right as the Declaration describes it (item 17)",
            TEXT,
            None,
            "Resale",
            "Only when retained: the information the Declaration gives under § 5205(13).",
        ),
        RuleSpec(
            "resale.cert.no_insurance",
            "Resale certificate: no insurance for the benefit of owners (item 9)",
            TEXT,
            None,
            "Resale",
            "Only when no policy is recorded under Renewals: say so explicitly.",
            choices=(
                ("none", "The Association maintains no insurance for the benefit of unit owners"),
            ),
        ),
        RuleSpec(
            "resale.cert.officer_authority",
            "Resale certificate: the Bylaws provision under which officers act",
            TEXT,
            None,
            "Resale",
            'The officer\'s authority line on a certificate, e.g. "Bylaws Article V, Section 3".',
        ),
        RuleSpec(
            "resale.cert.management_agreement_date",
            "Resale certificate: the date of the management agreement",
            DATE,
            None,
            "Resale",
            "The manager's authority line on a certificate. Without it the manager cannot issue.",
        ),
        RuleSpec(
            "vote.quorum_percent", "Quorum for formal votes (% of homes)", PERCENT, None, "Voting"
        ),
        RuleSpec(
            "vote.pass_percent", "Share of votes cast needed to pass", PERCENT, None, "Voting"
        ),
        # D61: every formal vote and election has a voting window.
        RuleSpec(
            "vote.min_open_days",
            "Shortest voting period for formal votes and elections (days)",
            DAYS,
            "7",
            "Voting",
            "Opening a vote or an election is refused if its closing time is sooner than this "
            "after it opens. Voting closes by itself at the closing time.",
        ),
        RuleSpec(
            "vote.allow_early_close",
            "Allow the board to close a formal vote or election before its deadline",
            BOOL,
            "false",
            "Voting",
            "Off: voting runs until the closing time (the board may extend it once, with a "
            "reason, before it passes). On: the board may close early, giving a reason.",
        ),
        RuleSpec(
            "vote.show_turnout_to_owners",
            "Show owners the turnout while voting is open",
            BOOL,
            "false",
            "Voting",
            "Off: owners see only whether their own home has voted and the deadline. On: they "
            "also see how many homes have voted. Choices are never shown while voting is open.",
        ),
        # G-02 (owner 2026-12-12): each type of formal vote has its own threshold
        # and basis; a general vote keeps vote.pass_percent, of the ballots cast.
        RuleSpec(
            "vote.declaration_amendment_percent",
            "Votes needed to amend the Declaration (%)",
            PERCENT,
            "75",
            "Voting thresholds",
            "The Act's floor is 67% of the votes in the association (68 Pa.C.S. § 5219); a "
            "Declaration may ask for more. The default, three-quarters of all homes, is Oak "
            "Creek's (Declaration § 13.1).",
        ),
        RuleSpec(
            "vote.declaration_amendment_basis",
            "What the share to amend the Declaration is measured against",
            TEXT,
            "all",
            "Voting thresholds",
            "Ballots cast: the share of the homes that voted. All homes: the share of every "
            "home that can vote (homes with no owner are not counted, D175), so a home that "
            "does not vote counts against.",
            choices=(
                ("cast", "Share of the ballots cast"),
                ("all", "Share of all homes that can vote"),
            ),
        ),
        RuleSpec(
            "vote.bylaws_amendment_percent",
            "Votes needed to amend the Bylaws (%)",
            PERCENT,
            "51",
            "Voting thresholds",
            "Set by the Bylaws. The vote is taken at a noticed owners' meeting (68 Pa.C.S. § "
            "5306(a)(6)(ii)). The default, 51% of all votes, is Oak Creek's draft Bylaws (§ "
            "10.1).",
        ),
        RuleSpec(
            "vote.bylaws_amendment_basis",
            "What the share to amend the Bylaws is measured against",
            TEXT,
            "all",
            "Voting thresholds",
            "Ballots cast: the share of the homes that voted. All homes: the share of every "
            "home that can vote (homes with no owner are not counted, D175), so a home that "
            "does not vote counts against.",
            choices=(
                ("cast", "Share of the ballots cast"),
                ("all", "Share of all homes that can vote"),
            ),
        ),
        RuleSpec(
            "vote.capital_improvement_percent",
            "Votes needed to approve a capital improvement over the Declaration's limit (%)",
            PERCENT,
            "67",
            "Voting thresholds",
            "Set by the Declaration. The default, two-thirds of all homes for an improvement "
            "costing more than 25% of the year's budget, is Oak Creek's (Declaration § 8.6); 67% "
            "counts as exactly two-thirds (30 of 44 homes, 28 of 42).",
        ),
        RuleSpec(
            "vote.capital_improvement_basis",
            "What the share for a capital improvement over the limit is measured against",
            TEXT,
            "all",
            "Voting thresholds",
            "Ballots cast: the share of the homes that voted. All homes: the share of every "
            "home that can vote (homes with no owner are not counted, D175), so a home that "
            "does not vote counts against.",
            choices=(
                ("cast", "Share of the ballots cast"),
                ("all", "Share of all homes that can vote"),
            ),
        ),
        RuleSpec(
            "vote.termination_percent",
            "Votes needed to end (terminate) the planned community (%)",
            PERCENT,
            "80",
            "Voting thresholds",
            "The Act needs at least 80% of the votes in the association, or more if the "
            "Declaration says so (68 Pa.C.S. § 5220). A Declaration that says less (Oak Creek's "
            "says three-quarters) cannot go below the Act.",
        ),
        RuleSpec(
            "vote.termination_basis",
            "What the share to end (terminate) the planned community is measured against",
            TEXT,
            "all",
            "Voting thresholds",
            "Ballots cast: the share of the homes that voted. All homes: the share of every "
            "home that can vote (homes with no owner are not counted, D175), so a home that "
            "does not vote counts against.",
            choices=(
                ("cast", "Share of the ballots cast"),
                ("all", "Share of all homes that can vote"),
            ),
        ),
        RuleSpec(
            "vote.director_removal_percent",
            "Votes needed to remove a director (%)",
            PERCENT,
            "67",
            "Voting thresholds",
            "Owners at a meeting with a quorum may remove a director by two-thirds of those "
            "present and entitled to vote (68 Pa.C.S. § 5303; Oak Creek's draft Bylaws § 3.6 add "
            "10 days' notice to the director). 67% counts as "
            "exactly two-thirds. Ballots cast counts the ballots of that meeting.",
        ),
        RuleSpec(
            "vote.director_removal_basis",
            "What the share to remove a director is measured against",
            TEXT,
            "cast",
            "Voting thresholds",
            "Ballots cast: the share of the homes that voted. All homes: the share of every "
            "home that can vote (homes with no owner are not counted, D175), so a home that "
            "does not vote counts against.",
            choices=(
                ("cast", "Share of the ballots cast"),
                ("all", "Share of all homes that can vote"),
            ),
        ),
        RuleSpec(
            "vote.budget_rejection_percent",
            "Votes needed to reject the budget the board adopted (%)",
            PERCENT,
            "51",
            "Voting thresholds",
            "The adopted budget stands unless a majority of all the votes in the association "
            "reject it (68 Pa.C.S. § 5303(b)). 51% of all homes is a majority with 44 homes (23).",
        ),
        RuleSpec(
            "vote.budget_rejection_basis",
            "What the share to reject the budget the board adopted is measured against",
            TEXT,
            "all",
            "Voting thresholds",
            "Ballots cast: the share of the homes that voted. All homes: the share of every "
            "home that can vote (homes with no owner are not counted, D175), so a home that "
            "does not vote counts against.",
            choices=(
                ("cast", "Share of the ballots cast"),
                ("all", "Share of all homes that can vote"),
            ),
        ),
        RuleSpec(
            "ledger.assessments_before_fees",
            "The Declaration has payments pay {terms} before late fees and other charges",
            BOOL,
            "false",
            "Dues",
            "Off: the order the law sets: interest, late fees, collection costs, then the oldest "
            "charge; an owner chooses among charges that aren't past due. On, only when the "
            "Declaration says so: {terms} first (oldest first), then "
            "late fees and other charges, and an owner may send a payment to any charge.",
        ),
        # Decision D32-payments (replaces the D21 card and bank fees, whose
        # recorded values stay in the rule history): credit cards only.
        RuleSpec(
            "payments.credit_card_surcharge_bp",
            "Credit card surcharge (%)",
            BASIS_POINTS,
            "300",
            "Online payments",
            "Added to credit card payments only and shown before the owner pays; at most 3%, "
            "and never more than the HOA cost to process a credit card payment below, for each "
            "payment. Bank and debit card payments never carry a fee.",
            maximum=300,
        ),
        # Owner 2026-12-04 (D-B076-COSTS): what each way of paying costs the
        # association, shown under the Pay buttons only when switched on.
        RuleSpec(
            "payments.show_processing_costs",
            "Show HOA costs to payers",
            BOOL,
            "false",
            "Online payments",
            "On: under each Pay button on the one-time payment page, payers see what that way "
            'of paying costs the association to process ("HOA costs: $0.32"). Off: hidden. The '
            "cheapest option for the payer is marked either way. Nobody is charged these costs.",
        ),
        *_processing_cost_specs(),
        # D44: official notices go by email only to owners who agreed.
        RuleSpec(
            "notices.electronic_consent_required",
            "Ask owners to agree before official notices go to them by email",
            BOOL,
            "true",
            "Notices",
            "On: new owners choose email or mail when they sign up, and owners who have not "
            "answered see a to-do. Official notices are always emailed only to owners who "
            "agreed; everyone else gets paper. Turning this off only stops asking.",
        ),
        # Owner 2026-12-07: "create a settings option to allow communication
        # to go to just the homeowner with an email address." Off by default:
        # it relies on the Declaration (or Bylaws) allowing notice to one
        # co-owner to count for all, so the board records that citation.
        RuleSpec(
            "notices.one_owner_by_email_is_enough",
            "A notice emailed to one owner of a home counts for every owner of that home",
            BOOL,
            "false",
            "Notices",
            "Off (the default): every owner gets their own notice, by email if they agreed, "
            "otherwise a paper letter. On: when at least one current owner of a home gets an "
            "owner notice (meeting, budget and special assessment notices, announcements also "
            "mailed, paper statements) by email, the home's other owners get no paper letter, "
            "even an owner who lives at a different mailing address. If that email bounces, "
            "the letter goes to the home's owners as usual. Turn it on only where your "
            "Declaration or Bylaws allow notice to one owner to count for all, and enter that "
            "section as the citation.",
        ),
        # Paper statements (0.55): owners who never sign in, or who have not
        # chosen email, get their periodic statement by post; always on since
        # 0.88.0 (owner 2026-12-08), so only how often is a choice.
        RuleSpec(
            "statements.paper_frequency",
            "How often to mail statements to owners without email",
            TEXT,
            "monthly",
            "Notices",
            "Owners on the deed who have not chosen email for notices, statements and letters "
            "(they chose mail, never answered, or have no portal login) get their statement on "
            "paper. The board or manager prepares the batch on Paper mail (My items says "
            "when), prints and mails it. Each person gets one or the other, never both.",
            choices=(
                ("monthly", "Every month"),
                ("quarterly", "Every quarter (January, April, July, October)"),
            ),
        ),
        RuleSpec(
            "statements.paper_every_home",
            "Mail statements to every paper home",
            BOOL,
            "false",
            "Notices",
            "No (the default): only homes with a balance owed get a paper statement, "
            "former owners who still owe included. Yes: every home whose owners get paper, "
            "whatever the balance. Either way the board sends the batch each month; the "
            "portal never spends on the print-and-mail service by itself.",
            bool_labels=(
                "Every home whose owners get paper",
                "Only homes with a balance owed",
            ),
        ),
        # D-PAPERFEE (owner 2026-12-17): "a paper statement fee where it's
        # charged if the HO opts to receive a statement by mail each month,
        # as opposed to electronically"; off until the board records the fee
        # and its first day with the resolution. Statements only (comms/
        # paper_fee.py classifies every kind of paper); official notices and
        # letters never carry it.
        RuleSpec(
            "notices.paper_fee_cents",
            "Paper statement fee",
            CENTS,
            None,
            "Notices",
            "Blank (the default): no fee. Charged on each paper statement mailed to an owner "
            "who asked on My profile for a statement every month, when it is recorded mailed. "
            "A statement mailed because a home owes, to an owner who did not ask, is free, and "
            "so are official notices and letters. Owners see the price where they ask, and every "
            "statement that carries it says so. Enter the board resolution as the citation.",
            maximum=2500,
            citation_required=True,
            optional=True,  # D205: blank (no fee) is a complete answer
        ),
        RuleSpec(
            "notices.paper_fee_from",
            "Paper statement fee: first mailing day it applies to",
            DATE,
            None,
            "Notices",
            "Give owners notice first: until this day owners who asked for monthly paper "
            "statements see a warning, and their statements print when the fee starts. Blank: "
            "no fee is charged. Enter the board resolution as the citation.",
            citation_required=True,
            optional=True,
        ),
        # Automatic payments (D47, replacing D46's percent ceiling): a review
        # limit, not a fee.
        RuleSpec(
            "payments.autopay_review_cents",
            "Automatic payments above this wait for the board's review",
            CENTS,
            "50000",
            "Online payments",
            "An automatic payment (monthly or once a year, surcharge included) above this is "
            "not charged until a board member approves it; the payer sees that it is waiting.",
        ),
        # Owner, 2026-12-01: paying by check is a setting. Automatic (the
        # default) accepts checks only while online payments are off, so the
        # statements, letters and My account stop inviting checks once Stripe
        # is set up and switched on, unless the board says yes here.
        RuleSpec(
            "payments.accept_checks",
            "Accept payments by check",
            TEXT,
            "auto",
            "Online payments",
            "Automatic: owners are told how to pay by check only while online payments are "
            "off. Yes: statements, letters, payment slips and My account always say how to "
            "pay by check. No: they never do. A check that arrives anyway can still be "
            "recorded on the owner's account, and a title company may always pay by check at a "
            "closing (the payoff page says where to send it).",
            choices=(
                ("auto", "Automatic: only while online payments are off"),
                ("yes", "Yes, always"),
                ("no", "No"),
            ),
        ),
        # Owner 2026-12-17 (D-FEES): an optional convenience fee for paying by
        # check, set by board resolution, added to the account when a check
        # is recorded; told to owners wherever they are told how to pay by check.
        RuleSpec(
            "payments.check_fee_cents",
            "Convenience fee for each payment by check",
            CENTS,
            None,
            "Online payments",
            "Optional, and only while checks are accepted (above). Added to the owner's "
            "account when a check payment is recorded, and shown wherever owners are told how "
            "to pay by check. Blank: no fee. Needs the board resolution that sets it.",
            citation_required=True,
            optional=True,
        ),
        # Disbursements (D52): money paid back to owners.
        RuleSpec(
            "disbursement.surplus_by_share_paid",
            "Split a surplus in proportion to what each owner paid that year",
            BOOL,
            "true",
            "Disbursements",
            "On: each owner who paid {terms} in the surplus's fiscal year gets a share in "
            "proportion to what they paid, a seller for their part of the year included. Off: "
            "an equal share for every home with an owner today. With an equal {term} per home "
            "and everyone paid up, both give the same split.",
        ),
        RuleSpec(
            "disbursement.surplus_stays_with_home",
            "A surplus credit stays with the home, not the owner who paid",
            BOOL,
            "true",
            "Disbursements",
            "On: each home's share (from everything paid on it that year, whoever owned it) "
            "is credited to the home's account today, so a buyer receives what a seller "
            "paid towards. Off: each share goes to the ownership account that paid it, a "
            "seller's old account included, from which the board refunds it.",
        ),
        RuleSpec(
            "disbursement.surplus_cash_allowed",
            "Allow paying a surplus share by check",
            BOOL,
            "false",
            "Disbursements",
            "Off: every share is a statement credit that pays the next {terms} until it is "
            "used up. On: the board may pay chosen homes by check (and, when shares follow "
            "the owner, a seller's share is paid by check).",
        ),
        RuleSpec(
            "disbursement.second_approval_cents",
            "Disbursement total needing a second board approval",
            CENTS,
            "50000",
            "Disbursements",
            "At or over this, two board members other than the one who proposed it must "
            "approve. A surplus distribution approved by an owner who receives part of it "
            "always needs two.",
        ),
        # Books and close (D69-D71): the association's own books.
        RuleSpec(
            "books.auto_close",
            "Close a month by itself when every check passes",
            BOOL,
            "true",
            "Books and close",
            "On: from the close day, last month closes by itself once every bank line is "
            "matched or coded, every account reconciles and nothing else needs the treasurer. "
            "Off: a board member presses Close.",
        ),
        RuleSpec(
            "books.auto_close_year",
            "Close a fiscal year by itself once its twelve months are closed",
            BOOL,
            "true",
            "Books and close",
            "On: the year closes when its checks pass, and the year-end package is built.",
        ),
        RuleSpec(
            "books.close_day",
            "Day of the month the automatic close starts on last month",
            DAYS,
            "3",
            "Books and close",
            "Gives the bank time to post the month's last lines. 1 to 28.",
            maximum=28,
            minimum=1,
        ),
        RuleSpec(
            "books.undeposited_days",
            "Days a received payment may wait to be deposited",
            DAYS,
            "5",
            "Books and close",
            "Older undeposited checks are an exception at month end.",
        ),
        RuleSpec(
            "books.stale_check_days",
            "Days after which an uncleared check is flagged",
            DAYS,
            "90",
            "Books and close",
            "A warning on the close, not a block.",
        ),
        RuleSpec(
            "books.reserve_monthly_cents",
            "Monthly reserve contribution",
            CENTS,
            None,
            "Books and close",
            "What is transferred to the reserve account each month (the reserve the board "
            "determines). Blank: the reserve plan's annual contribution divided by 12. A "
            "shortfall is a warning on the close.",
        ),
        RuleSpec(
            "books.auto_match",
            "Confirm unambiguous bank matches by itself",
            BOOL,
            "true",
            "Books and close",
            "On: a deposit, payout or check that is the only one fitting a bank line (amount, "
            "date, check number) is matched without waiting for a person.",
        ),
        RuleSpec(
            "books.rule_suggest_after",
            "Suggest a coding rule after this many lines coded the same way",
            INT,
            "3",
            "Books and close",
            "Lines coded by hand with the same words and category.",
            minimum=2,
        ),
        # Year-end tax documents (D71-tax).
        # Financial controls (0.55.0): the bank signers register and checks
        # needing two signatures (ledger/signers.py).
        RuleSpec(
            "checks.two_signatures_cents",
            "Checks needing two signatures (at or above)",
            CENTS,
            None,
            "Books and close",
            'A check for this amount or more is printed "Two signatures required" and is '
            "recorded as issued only with two different signers from the bank signers "
            "register. Leave empty when one signature is enough for any check.",
        ),
        RuleSpec(
            "tax.hoa_rate_bp",
            "Federal tax rate on a homeowners association's taxable income (Form 1120-H)",
            BASIS_POINTS,
            "3000",
            "Books and close",
            "30% for homeowners associations (32% applies only to timeshare associations). "
            "Used on the Form 1120-H worksheet; confirm with your tax preparer.",
            maximum=10000,
        ),
        RuleSpec(
            "tax.nonqualifying_accounts",
            "Expense accounts that are not spending on association property (90% test)",
            TEXT,
            "6400 6900",
            "Books and close",
            "Account numbers (or their first digits), separated by spaces: e.g. income taxes "
            "and penalties. Everything else spent counts towards the 90% test; money moved to "
            "the reserve counts when it is spent.",
        ),
        RuleSpec(
            "tax.1099_misc_categories",
            "Expense category codes reported on Form 1099-MISC, box 3 (other income)",
            TEXT,
            "",
            "Books and close",
            "For example prizes and awards. Rents have their own list. Separated by spaces; "
            "blank: all on 1099-NEC (services).",
        ),
        RuleSpec(
            "tax.1099_rent_categories",
            "Expense category codes reported on Form 1099-MISC, box 1 (rents)",
            TEXT,
            "",
            "Books and close",
            "For example rent paid for a meeting room. Separated by spaces; blank: none.",
        ),
        RuleSpec(
            "tax.federal_form",
            "Federal tax return the association files",
            TEXT,
            "1120h",
            "Books and close",
            "The tax worksheet states this form and checks it against the year's tests: Form "
            "1120-H needs the 60%, 90% and 85% tests to pass, or Form 1120 is filed that "
            "year. Confirm with your tax preparer.",
            choices=(("1120h", "Form 1120-H"), ("1120", "Form 1120")),
        ),
        RuleSpec(
            "tax.nonresidential_lots",
            "Lots not for residences (85% test)",
            TEXT,
            "",
            "Books and close",
            "Lot numbers, separated by spaces, of lots that are not zoned or used for homes "
            "(for example a commercial lot). Blank: every lot is for a home. Form 1120-H needs "
            "at least 85% of the lots to be for residences.",
            optional=True,
        ),
        # --- Finance gaps (D75-D78): special assessments, payment plans,
        # reimbursements and budget preparation. Self-contained block.
        RuleSpec(
            "special_assessment.equal_shares",
            "Split a special assessment equally among the homes",
            BOOL,
            "true",
            "Special assessments",
            "On: every home pays the same share (the remainder cent by cent in address order), "
            "as most Declarations allocate common expenses equally per lot. Off: the board "
            "enters each home's amount when it levies the assessment.",
        ),
        RuleSpec(
            "special_assessment.vote_required_cents",
            "Special assessments above this need an owners' vote",
            CENTS,
            None,
            "Special assessments",
            "Total of the special assessment (all homes, all installments). Above it the board "
            "may levy only after the owners approve it; the vote is linked to the levy. Leave "
            "empty when the Declaration lets the board levy any special assessment.",
        ),
        RuleSpec(
            "special_assessment.vote_percent",
            "Share of the owners' votes needed to approve a special assessment",
            PERCENT,
            None,
            "Special assessments",
            "Recorded on the levy with its citation, so the vote's result can be checked "
            "against it.",
        ),
        RuleSpec(
            "special_assessment.late_fees",
            "Charge late fees on special assessment installments",
            BOOL,
            "false",
            "Special assessments",
            "On: an installment still unpaid after the late-fee grace period gets the late fee "
            "(once per installment), posted by the board's late fee button or automatically "
            "when late fees post by themselves.",
        ),
        RuleSpec(
            "payment_plan.suspend_late_fees",
            "No late fees while a payment plan is kept",
            BOOL,
            "true",
            "Payment plans",
            "On: a home whose payment plan is current gets no monthly late fee. The fee comes "
            "back if the plan is defaulted.",
        ),
        RuleSpec(
            "payment_plan.grace_days",
            "Days after a plan installment's due date before it counts as missed",
            DAYS,
            "10",
            "Payment plans",
            "A missed installment puts an item on the board's My items.",
        ),
        RuleSpec(
            "payment_plan.default_days",
            "Days after a missed plan installment's due date before the plan defaults",
            DAYS,
            "30",
            "Payment plans",
            "Still unpaid by then, the plan ends as defaulted and the collection case returns "
            "to where it was before the plan (letters and late fees resume).",
        ),
        RuleSpec(
            "reimbursement.second_approval_cents",
            "Reimbursement claims needing a second board approval",
            CENTS,
            "50000",
            "Reimbursements",
            "At or over this, two board members other than the claimant must approve. Below "
            "it, one.",
        ),
        RuleSpec(
            "budget.assessment_rounding_cents",
            "Round next year's monthly {term} up to a multiple of",
            CENTS,
            "100",
            "Budget preparation",
            "When the board prepares next year's budget, the monthly {term} per home is the "
            "budget's net need divided by the homes and twelve months, rounded up to this "
            "(100 = whole dollars, 1 = to the cent).",
        ),
        # Financial controls (0.55.0): the Declaration's cap on a yearly
        # increase of the monthly charge (ledger/dues_cap.py).
        RuleSpec(
            "assessment.max_increase_bp",
            "Largest yearly increase of the monthly {term} without an owners' vote (%)",
            BASIS_POINTS,
            None,
            "Budget preparation",
            "Many Declarations cap how much the {term} may rise in a year. Above this, a budget "
            "(or a scheduled change of the {term}) is adopted only after the owners approve the "
            "increase in a vote linked on the budget page. Leave empty when the Declaration sets "
            "no cap.",
            maximum=10000,
        ),
        RuleSpec(
            "retention.former_owner_contact_days",
            "Days after someone leaves before their contact details are cleared",
            DAYS,
            "730",
            "Privacy",
            "Former owners and contacts: phone, mailing address, photo, extra contact methods and "
            "directory choices are cleared; names and records are kept. 0 means never.",
        ),
        # D58: self-service account recovery. Board security policy; the
        # floors are enforced here and again where the values are read.
        RuleSpec(
            "recovery.wait_hours",
            "Hours an account recovery waits before the person can finish it",
            INT,
            "24",
            "Account recovery",
            "Owners and residents who lost their phone and recovery codes can recover their "
            "sign-in themselves after this wait; they, the board and every address on file "
            "are told at once and anyone can cancel. At least 24, at most 336 (14 days). A "
            "change applies to recoveries started afterwards.",
            maximum=336,
            minimum=24,
        ),
        RuleSpec(
            "recovery.lock_hours",
            "Hours after a recovery before votes, proxies, contact details and automatic "
            "payments can be changed",
            INT,
            "24",
            "Account recovery",
            "For this long after a self-service recovery the account cannot vote, give a "
            "proxy, change email, phone, mailing address, notice or text choices, set up, "
            "change or cancel automatic payments or ask for account changes. At least 24, at "
            "most 720 (30 days). A change applies to recoveries started afterwards.",
            maximum=720,
            minimum=24,
        ),
        # D104: when two board members shorten a recovery's wait after
        # confirming who it is, it still waits this long after their approval.
        RuleSpec(
            "recovery.shortened_wait_hours",
            "Hours a recovery still waits after the board shortens it",
            INT,
            "2",
            "Account recovery",
            "After one board member confirms it is really the person (in person with photo "
            "ID, a video call, or a call to the number on file), and a second approves where "
            "Approval rules ask for one, the recovery can be finished this many hours later "
            "instead of after the full wait. "
            "The person and every address on file are told and can still cancel until then. "
            "At least 1, at most 24.",
            maximum=24,
            minimum=1,
        ),
        # D74: how early System status warns that the server's disk will fill.
        RuleSpec(
            "monitoring.disk_full_warn_days",
            "Warn when the server's disk will be full within this many days",
            DAYS,
            "60",
            "Server warnings",
            "From the last 90 days' growth, System administration estimates when the server's disk "
            "will be full; below this many days the sysadmins are emailed. At least 7.",
            maximum=365,
            minimum=7,
        ),
        # 0.87.0: the email usage counter (comms/usage.py). 0 = the provider's own
        # figure; never stops or delays email.
        RuleSpec(
            "email.daily_limit",
            "Warn the board when a day's email reaches this limit",
            INT,
            "0",
            "Server warnings",
            "The portal counts the email it sends each day (each recipient counts) and tells "
            "the board at 80% and at 100% of this number, once each day; nothing is stopped or "
            "delayed. 0 uses the email provider's own figure: 200 for SMTP2Go, the 24-hour "
            "quota Amazon SES reports, none for an SMTP server. A sysadmin can also change it "
            "on System administration.",
            maximum=10_000_000,
        ),
        RuleSpec(
            "email.monthly_limit",
            "Warn the board when a month's email reaches this limit",
            INT,
            "0",
            "Server warnings",
            "As the daily limit, for the calendar month in the community's time zone. 0 uses "
            "the provider's own figure: 1,000 for SMTP2Go, none for Amazon SES or an SMTP "
            "server.",
            maximum=100_000_000,
        ),
        # D-AI-USAGE (owner 2026-12-17): the portal-wide monthly AI limit
        # (core/ai_usage.py); unlike email, reaching it stops every AI feature.
        RuleSpec(
            "ai.monthly_limit_cents",
            "Monthly limit on the portal's estimated AI cost",
            CENTS,
            "500",
            "Server warnings",
            "Every AI feature (reading scans, statements and documents, the Annual Board "
            "Letter, the help assistant) counts toward this estimate, at the AI provider's paid "
            "prices. The board is emailed at 80%; at 100% every AI feature stops until the 1st "
            "of next month and the work is done by hand. 0 stops all AI use.",
            minimum=0,
            maximum=100_000,
        ),
        # D137: the quarterly disaster recovery test (core/dr_test.py).
        RuleSpec(
            "monitoring.quarterly_dr_test",
            "Run the disaster recovery test once a quarter",
            BOOL,
            "true",
            "Server warnings",
            "The first Sunday of January, April, July and October from 5:00 a.m. community "
            "time, the server restores the newest off-site backup into a throwaway copy with "
            "the read-only key, checks it and times it against the 2-hour target; the "
            "sysadmins and the board get the result. A sysadmin can also run one from Server "
            "tasks.",
        ),
        # D132: releases go to the test box first.
        RuleSpec(
            "releases.require_test_soak_hours",
            "Hours a release must run on the test box before production installs it",
            INT,
            "0",
            "Releases",
            "0 (the default) switches this off. Above 0, Install update on production refuses "
            "a release the test box has not reported running for this long (its signed "
            "heartbeat). Off while no test box key is set on Keys and connections.",
            maximum=720,
            minimum=0,
        ),
        # D73: how long a new login sees the getting-started checklist.
        RuleSpec(
            "help.welcome_days",
            "Days a new owner, contact or tenant sees the getting-started checklist",
            DAYS,
            "90",
            "Owner requests",
            "Counted from the day they accept their invitation. The checklist also goes once "
            "every step is done or they hide it. 0 turns the checklist off.",
            maximum=365,
        ),
        # Roll-out (0.55): inviting the owners in batches (accounts/rollout.py).
        RuleSpec(
            "invitations.daily_cap",
            "Most invitation emails sent in one day from the roll-out",
            INT,
            "40",
            "Invitations",
            "Batches, reminders and Invite everyone stop at this many emails a day (community "
            "time), so a burst of mail does not hurt the association's sending reputation. "
            "An invitation sent from one person's page still counts. 1 to 500.",
            maximum=500,
            minimum=1,
        ),
        RuleSpec(
            "invitations.reminder_days",
            "Days before the roll-out offers a reminder to someone who hasn't signed up",
            DAYS,
            "7",
            "Invitations",
            "The reminder is a shorter, gentler email with a new link; the old link stops "
            "working. 1 to 60.",
            maximum=60,
            minimum=1,
        ),
        RuleSpec(
            "invitations.board_nudge_days",
            "Days after an invitation before My items tells the board someone hasn't signed up",
            DAYS,
            "14",
            "Invitations",
            "One line on the board's My items and, once a week, in the board's email or "
            "digest, with the count only. 1 to 90.",
            maximum=90,
            minimum=1,
        ),
        RuleSpec(
            "invitations.letter_days",
            "Days a printed invitation letter's activation code stays valid",
            DAYS,
            "30",
            "Invitations",
            "Only with the Printed invitation letters feature. Long enough for the mail and a "
            "few days' delay; printing the letter again replaces the code. 7 to 90.",
            maximum=90,
            minimum=7,
        ),
        RuleSpec(
            "statements.pay_code_days",
            "Days a statement's pay code works",
            DAYS,
            "60",
            "Online payments",
            "Only with the Pay codes on statements feature. Each statement mailed or emailed to "
            "a home where no owner has signed up gets a new code; older ones keep working "
            "until they run out. 14 to 120.",
            maximum=120,
            minimum=14,
        ),
        # D79: vendor onboarding (board vendor policy).
        RuleSpec(
            "vendor.onboarding_link_days",
            "Days a vendor's onboarding link stays open",
            DAYS,
            "14",
            "Vendors",
            "The emailed link to the vendor information form ends after this many days, or "
            "when the vendor submits, whichever comes first. 1 to 60.",
            maximum=60,
            minimum=1,
        ),
        RuleSpec(
            "vendor.min_general_liability_cents",
            "Least general liability insurance a vendor should carry",
            CENTS,
            "100000000",
            "Vendors",
            "Board reviewers see a warning when a certificate shows less. Blank: no warning.",
        ),
        RuleSpec(
            "vendor.min_auto_liability_cents",
            "Least auto liability insurance a vendor should carry",
            CENTS,
            "100000000",
            "Vendors",
            "For vendors who bring vehicles onto the property. Blank: no warning.",
        ),
        RuleSpec(
            "vendor.w9_retention_years",
            "Years a W-9 is kept after the last 1099 year it supports",
            INT,
            "4",
            "Vendors",
            "After this, the W-9 is listed for the board to dispose of. At least 3. "
            "Not changed by keeping everything forever under Document retention: a W-9 holds a "
            "tax ID number, so it is kept no longer than the tax rules need.",
            maximum=20,
            minimum=3,
        ),
        # D184 follow-up (owner 2026-12-08, "make it configurable"): changed
        # with a fresh check, audited, the board told (community.services).
        RuleSpec(
            "requests.household_staff_see_private",
            "Board members and staff see their own household's private requests",
            BOOL,
            "true",
            "Owner requests",
            "Owner requests are private to the person who asked unless they share them with "
            "their household. On (as before): a board member, the manager or another staff "
            "member who lives at that home still sees them on the board side, as the rest of "
            "the board does, but never acts on them (their own matter). Off: they no longer "
            "see their own household's private requests anywhere on the board side; the rest "
            "of the board handles them. Not applied while the board has one member: the only "
            "board member must be able to handle every request.",
            bool_labels=("Yes, they see them", "No, hide them from them"),
        ),
        *[
            RuleSpec(
                f"request.sla_days.{key}",
                f"First response target: {label.lower()}s (business days)",
                DAYS,
                default,
                "Owner requests",
                "Board decision. Requests not answered by then are flagged as overdue.",
            )
            for key, label, default in (
                ("general", "General question", "5"),
                ("billing", "Billing question", "5"),
                ("maintenance", "Maintenance report", "3"),
                ("common_area", "Common area issue", "3"),
            )
        ],
        # D72: renewal reminders (documents/renewals.py). Board decisions.
        RuleSpec(
            "renewals.insurance_reminder_days",
            "Days before an association insurance policy ends to start reminding the board",
            DAYS,
            "60",
            "Renewals",
            "My items and an email to the board from then on, again 30 and 7 days before and "
            "on the day. Renewal quotes take time: 60 days is usual.",
            maximum=365,
        ),
        RuleSpec(
            "renewals.vendor_certificate_reminder_days",
            "Days before a vendor's insurance certificate expires to start reminding",
            DAYS,
            "30",
            "Renewals",
            "Ask the vendor for a new certificate before it lapses; a vendor working without "
            "insurance puts the association at risk.",
            maximum=365,
        ),
        RuleSpec(
            "renewals.contract_notice_lead_days",
            "Days before a contract's cancellation-notice deadline to start reminding",
            DAYS,
            "30",
            "Renewals",
            "For a contract that renews by itself, the deadline is its end less the notice it "
            "needs to cancel; for one that does not, its end.",
            maximum=365,
        ),
        # D205 (owner corrections 2026-12-10): insurance requirements the
        # Declaration, the Bylaws, a board resolution or a lender set, each
        # optional and cited with its source (documents/insurance.py); the
        # Act's own requirements (68 Pa.C.S. § 5312) are built in there. No
        # starting values and no assumed minimums.
        RuleSpec(
            "insurance.req.documents",
            "Do the Declaration, the Bylaws or the board set insurance minimums?",
            TEXT,
            None,
            INSURANCE_REQ_GROUP,
            "Optional. Many Declarations set none: answer No, or leave it blank. Yes only if "
            "you want to note the minimums below so the portal can point out a policy that "
            "falls short. Nothing is ever blocked.",
            choices=(
                ("none", "No: the documents set no minimums"),
                ("recorded", "Yes: I'll note them below"),
            ),
            optional=True,
        ),
        RuleSpec(
            "insurance.req.gl_occurrence_cents",
            "General liability amount, per occurrence",
            CENTS,
            None,
            INSURANCE_REQ_GROUP,
            "Only if you want it compared: the Act leaves the amount to the board (68 Pa.C.S. "
            "§ 5312(a)(2)), not less than any amount in the Declaration. " + INSURANCE_SOURCE_HELP,
            optional=True,
        ),
        RuleSpec(
            "insurance.req.gl_aggregate_cents",
            "General liability amount, aggregate",
            CENTS,
            None,
            INSURANCE_REQ_GROUP,
            "Only when the documents, the board or a lender name one. " + INSURANCE_SOURCE_HELP,
            optional=True,
        ),
        RuleSpec(
            "insurance.req.d_and_o",
            "Directors and officers (D&O) insurance",
            TEXT,
            None,
            INSURANCE_REQ_GROUP,
            "Only when the documents or the board require it. " + INSURANCE_SOURCE_HELP,
            choices=(("required", "Required"), ("not_required", "Not required")),
            optional=True,
        ),
        RuleSpec(
            "insurance.req.d_and_o_cents",
            "Directors and officers (D&O) insurance, least limit per claim",
            CENTS,
            None,
            INSURANCE_REQ_GROUP,
            "Only when an amount is named. " + INSURANCE_SOURCE_HELP,
            optional=True,
        ),
        RuleSpec(
            "insurance.req.fidelity",
            "Fidelity (crime) coverage",
            TEXT,
            None,
            INSURANCE_REQ_GROUP,
            "Only when the documents or the board require fidelity (employee dishonesty or "
            "crime) coverage. " + INSURANCE_SOURCE_HELP,
            choices=(("required", "Required"), ("not_required", "Not required")),
            optional=True,
        ),
        RuleSpec(
            "insurance.req.fidelity_cents",
            "Fidelity coverage: at least this amount",
            CENTS,
            None,
            INSURANCE_REQ_GROUP,
            "A fixed least amount. With the months below as well, the larger of the two is "
            "checked. " + INSURANCE_SOURCE_HELP,
            optional=True,
        ),
        RuleSpec(
            "insurance.req.fidelity_months",
            "Fidelity coverage: at least the reserve balance plus this many months of assessments",
            INT,
            None,
            INSURANCE_REQ_GROUP,
            "An option a board resolution (or the documents) may choose: the current reserve "
            "balance plus this many months of every home's assessments. " + INSURANCE_SOURCE_HELP,
            maximum=24,
            minimum=0,
            optional=True,
        ),
        RuleSpec(
            "insurance.common_facilities_value_cents",
            "Actual cash value of the common facilities",
            CENTS,
            None,
            INSURANCE_REQ_GROUP,
            "For the property check (68 Pa.C.S. § 5312(a)(1)): the actual cash value of the "
            "common and controlled facilities, without land, excavations, foundations and other "
            "items normally excluded from property policies, for example an entrance monument, "
            "signs, fences, lighting and landscaping; open land itself is not counted. The "
            "property limit, after deductibles, is compared with 80% of it. Some "
            "communities' only facilities are open space and a monument, so a small value is "
            'normal. Cite where it comes from, starting with its source: "Other: appraisal '
            '...", "Other: agent\'s valuation ..." or "Board resolution" with its date. '
            "Blank: confirm with your agent.",
            optional=True,
        ),
        # D127: the board may keep every record forever, with no disposal at all.
        RuleSpec(
            "records.keep_forever",
            "Keep every record forever (no disposal)",
            BOOL,
            "false",
            "Document retention",
            "Yes: the nightly check lists nothing for disposal, no disposal can be proposed or "
            "confirmed, and the pages say everything is kept by the board's choice. The years "
            "below stay as they are and apply again if you choose to follow the schedule. "
            "Vendors' W-9s are separate: they hold tax ID numbers, so their own period under "
            "Vendors still applies.",
            bool_labels=("Keep everything forever (no disposal)", "Follow the retention schedule"),
        ),
        *[
            RuleSpec(
                f"records.keep_years.{category}",
                f"Years to keep {label} {BASIS_PHRASES[basis]}",
                INT,
                default,
                "Document retention",
                "0 keeps them forever. Files past the period are listed for the board; nothing "
                "is removed until the board disposes of it, and never under a legal hold.",
                maximum=100,
            )
            for category, label, basis, default in RECORDS_SCHEDULE
        ],
    ]
}

# --- Finance options (D80-D85): each belongs to an optional feature and is
# shown on the setup wizard's "Interest, forecast, legal, projects and
# claims" step (community/setup.py). Interest is simple interest only: the
# portal never compounds it.
INTEREST_GROUP = "Interest on overdue balances"
# 68 Pa.C.S. § 5314(b): "not more than 15% per year" (docs/reference/pa-68-5314.txt).
INTEREST_MAX_BP = 1500
LEGAL_GROUP = "Collections legal"
FORECAST_GROUP = "Cash-flow forecast"
PROJECTS_GROUP = "Capital projects"
CLAIMS_GROUP = "Insurance claims"
REGISTRY.update(
    {
        spec.key: spec
        for spec in [
            RuleSpec(
                "interest.annual_rate_bp",
                "Yearly interest rate on overdue {terms}",
                BASIS_POINTS,
                None,
                INTEREST_GROUP,
                "Only if the Declaration allows interest. Simple interest, posted monthly at "
                "one twelfth of this rate on what is past due; never compounded. Blank: no "
                "interest is charged even with the feature on. The law allows at most 15% a year.",
                maximum=INTEREST_MAX_BP,
            ),
            RuleSpec(
                "interest.max_annual_rate_bp",
                "Highest yearly interest rate the Declaration allows",
                BASIS_POINTS,
                None,
                INTEREST_GROUP,
                "Interest is never posted at a rate above this. Blank: the law's 15% a year.",
                maximum=INTEREST_MAX_BP,
            ),
            RuleSpec(
                "interest.grace_days",
                "Days past due before a {term} earns interest",
                DAYS,
                "30",
                INTEREST_GROUP,
            ),
            RuleSpec(
                "interest.min_balance_cents",
                "Smallest past-due amount that earns interest",
                CENTS,
                "0",
                INTEREST_GROUP,
            ),
            RuleSpec(
                "interest.include_fees",
                "Charge interest on late fees and earlier interest too",
                BOOL,
                "false",
                INTEREST_GROUP,
                "Off (the default): interest only on the past-due {term} itself. On only where "
                "the Declaration charges interest on fees and on interest itself (many, such as "
                "one charging interest on sums assessed as a regular or special assessment, do "
                "not): interest on interest compounds. Needs that section as its citation.",
                # D-FEES (owner 2026-12-17): interest only where allowed.
                citation_required_for=("true",),
            ),
            RuleSpec(
                "interest.posting_day",
                "Day of the month interest is posted",
                DAYS,
                "15",
                INTEREST_GROUP,
                "It is posted the day after, so 27 is the latest that is still in the same month.",
                maximum=27,
                minimum=1,
            ),
            RuleSpec(
                "interest.suspend_on_payment_plan",
                "No interest while an owner keeps to a payment plan",
                BOOL,
                "true",
                INTEREST_GROUP,
            ),
            RuleSpec(
                "legal.costs_chargeable",
                "Collection costs and attorney fees can be charged to the owner",
                BOOL,
                None,
                LEGAL_GROUP,
                "Only where the Declaration says so. Each cost is still charged by a board "
                "member, one at a time.",
            ),
            RuleSpec(
                "cashflow.collection_rate_percent",
                "Share of the {terms} expected to be collected each month (forecast)",
                PERCENT,
                None,
                FORECAST_GROUP,
                "Blank: worked out from the last 12 months' payments.",
            ),
            RuleSpec(
                "cashflow.min_operating_cents",
                "Lowest operating cash the forecast should show before it warns",
                CENTS,
                "0",
                FORECAST_GROUP,
            ),
            RuleSpec(
                "capital.second_approval_cents",
                "Capital project or change order amount needing two board approvals",
                CENTS,
                "500000",
                PROJECTS_GROUP,
            ),
            # D111: the fresh passkey or app check window, preset by the
            # security level (High 5, Medium 30, Low 30); one clock for every
            # fresh-checked action (D168, core.fresh_mfa).
            RuleSpec(
                "security.confirm_window_minutes",
                "Minutes a passkey or app check stays valid for approvals",
                INT,
                "30",
                "Security",
                "How long after confirming it's you a person may take the destructive and "
                "security steps without being asked again (keys and connections, server "
                "secrets, the recovery kit, restoring a backup, disposing of records, lowering "
                "the security level, granting a role or seat, resetting someone's sign-in). "
                "Ordinary approvals never ask. Between 1 and 30.",
                maximum=30,
                minimum=1,
            ),
            # Owner 2026-12-21 ("frictionless ... it's an HOA portal, not a nuclear
            # facility"; owners sign in about once a month to pay): owners stay signed
            # in, and a device that did the second step is remembered, for this many
            # days from last use. Board and staff keep the server's 12 hours and are
            # always asked (accounts.owner_session).
            RuleSpec(
                "security.owner_session_days",
                "Days an owner stays signed in on their own device",
                INT,
                "90",
                "Security",
                "Owners only (no board seat, office or staff role now or in the last 30 days): "
                "counted from the last time they used the portal. Board and staff are signed "
                "out after 12 hours. Between 1 and 365.",
                maximum=365,
                minimum=1,
            ),
            RuleSpec(
                "security.owner_device_days",
                "Days an owner's device skips the second sign-in step",
                INT,
                "365",
                "Security",
                "After an owner signs in with an emailed code and their app or text code, that "
                "browser is remembered, so next time the emailed code is enough. It is "
                "forgotten once it has not been used to sign in with an emailed code for this "
                "many days. Changing a passkey, app or password forgets every device. Board and "
                "staff are always asked. 0 turns it off; at most 365.",
                maximum=365,
                minimum=0,
            ),
            RuleSpec(
                "insurance.second_approval_cents",
                "Insurance settlement needing two board approvals to accept",
                CENTS,
                "500000",
                CLAIMS_GROUP,
            ),
        ]
    }
)

# The collection policy (0.55.0, ledger/collection_policy.py): the days past
# due at which each step of the board's adopted policy comes due, the smallest
# past-due amount it acts on, and the returned-check fee. No defaults: the
# board records its own policy with its citation. Nothing is sent or charged
# by these rules alone; a person clicks each step.
COLLECTION_POLICY_GROUP = "Collection policy"
REGISTRY.update(
    {
        spec.key: spec
        for spec in [
            RuleSpec(
                "collections.reminder_days",
                "Days past due for a reminder email",
                DAYS,
                None,
                COLLECTION_POLICY_GROUP,
                "Blank: no reminder step. The reminder is an email to the owners who get email; "
                "someone clicks Send (or the courtesy email day sends it).",
            ),
            RuleSpec(
                "collections.first_notice_days",
                "Days past due for the first delinquency notice",
                DAYS,
                None,
                COLLECTION_POLICY_GROUP,
                "Blank: no timeline. With a value, the Collections page shows each home's next "
                "step and its date, and My items says when one is due. For what the go-live grace "
                "period held, the notices' days start when it ends.",
            ),
            RuleSpec(
                "collections.second_notice_days",
                "Days past due for the second notice",
                DAYS,
                None,
                COLLECTION_POLICY_GROUP,
                "Never sooner than the notice period after the first notice. Blank: as soon as "
                "that period runs out.",
            ),
            RuleSpec(
                "collections.final_notice_days",
                "Days past due for the final notice (intent to lien or refer)",
                DAYS,
                None,
                COLLECTION_POLICY_GROUP,
                "Never sooner than the notice period after the second notice. Blank: as soon as "
                "that period runs out.",
            ),
            RuleSpec(
                "collections.refer_days",
                "Days past due before the board may refer the account to counsel",
                DAYS,
                None,
                COLLECTION_POLICY_GROUP,
                "Never sooner than the notice period after the final notice. Referral is always "
                "the board's decision.",
            ),
            RuleSpec(
                "collections.min_balance_cents",
                "Smallest past-due amount the collection policy acts on",
                CENTS,
                None,
                COLLECTION_POLICY_GROUP,
                "Below this, no step comes due. Blank: any past-due amount.",
            ),
            RuleSpec(
                "collections.returned_check_fee_cents",
                "Fee for a check the bank returns unpaid",
                CENTS,
                None,
                COLLECTION_POLICY_GROUP,
                "Only if the Declaration or a board collection policy allows it. Blank: no fee; "
                "the returned check is still reversed and the owners told.",
            ),
            RuleSpec(
                "collections.mailing_costs_chargeable",
                "The cost of mailing collection notices can be charged to the owner",
                BOOL,
                None,
                COLLECTION_POLICY_GROUP,
                "Only where the Declaration or the board's collection policy allows it. Yes: "
                "each notice's mailing cost (the print-and-mail service's price, or the postage "
                "entered for a notice mailed by hand) goes on the owner's account when the "
                "notice is sent, citing this rule. Blank or no: nothing is charged.",
            ),
        ]
    }
)

# The go-live grace period (owner, 2026-12-01): while the association moves
# owners to the portal, balances that were already owed when it went live
# carry no late fees or interest and get no new collection notice or stage
# until the end date. Charges posted from the start date follow the normal
# rules, unless golive.grace_all_charges (owner 2026-12-18) holds them too.
# All three need the board resolution as their citation
# (ledger/go_live.py).
GO_LIVE_GROUP = "Go-live grace period"
REGISTRY.update(
    {
        spec.key: spec
        for spec in [
            RuleSpec(
                "golive.grace_start",
                "Go-live grace period: first day (balances owed before it are held)",
                DATE,
                None,
                GO_LIVE_GROUP,
                "Usually the day the portal's books start. Balances already owed before this day "
                "get no late fee, no interest and no new collection notice or step until the last "
                "day below. Charges posted from this day follow the normal rules. Blank: no grace "
                "period.",
                citation_required=True,
            ),
            RuleSpec(
                "golive.grace_end",
                "Go-live grace period: last day",
                DATE,
                None,
                GO_LIVE_GROUP,
                "After this day the opening balances follow the normal late fee, interest and "
                "collection rules again. Owners with an opening balance see the date on My "
                "account and on their statements.",
                citation_required=True,
            ),
            RuleSpec(
                "golive.grace_all_charges",
                "Go-live grace period: also hold charges made during it",
                BOOL,
                "false",
                GO_LIVE_GROUP,
                "Yes: from the first to the last day no balance gets a late fee, interest or an "
                "overdue reminder or notice, including the monthly charges posted during the "
                "period, and a charge that falls late during it never gets that late fee. "
                "Every owner sees the date on My account and on their statements. No: only "
                "balances owed before the first day are held.",
                citation_required=True,
                bool_labels=(
                    "Hold every balance, including new charges",
                    "Hold only balances owed before the first day",
                ),
            ),
            # G3 (go-live plan, owner 2026-12-21): owners sign up early and
            # nothing is charged until the first portal charge (ledger/go_live.py).
            RuleSpec(
                "golive.first_charge_on",
                "Go-live: first portal charge (nothing is due through the portal before it)",
                DATE,
                None,
                GO_LIVE_GROUP,
                "The day the portal starts taking payments, usually the first {term} it posts "
                "(e.g. April 1). Before it: no {term} for an earlier month is posted, automatic "
                "payments charge nothing, no one-time payment is taken, and owners read that "
                "nothing is due yet, with the first month the portal collects; they pay earlier "
                "months the way they do today. Owners can still "
                "activate their accounts and save a payment method or set up automatic payments. "
                "Blank: the portal takes payments as soon as a charge is posted. Setting the day "
                "also turns on automatic monthly posting, unless you already chose there.",
                citation_required=True,
                optional=True,
            ),
            # #652: automatic payments wait for the opening balances (payments/opening_hold.py).
            RuleSpec(
                "golive.no_opening_balances",
                "Go-live: there are no opening balances to load",
                BOOL,
                "false",
                GO_LIVE_GROUP,
                "From the first portal charge on, automatic payments wait until the opening "
                "balances are loaded and agreed, so an owner who paid ahead isn't charged for a "
                "month already paid. Yes: no home has a balance from before the portal left to "
                "load, so automatic payments start on the first charge day. Also the way on when a "
                "loaded balance was reversed and that home has none.",
                citation_required=True,
                bool_labels=(
                    "No home has a balance left to carry over",
                    "Balances are loaded first",
                ),
            ),
        ]
    }
)

# The print-and-mail service (D155, comms/postgrid.py): what each piece
# costs, so a mailing's cost can be entered as the service's invoice and a
# collection notice's cost charged where the rule above allows. PostGrid's
# orders carry no price; the defaults are its published per-piece prices on
# 2026-11-30 (www.postgrid.com/pricing-print-mail, Starter plan), checked
# against its monthly bill.
PRINT_MAIL_GROUP = "Print and mail service"
REGISTRY.update(
    {
        spec.key: spec
        for spec in [
            RuleSpec(
                "print_mail.letter_cents",
                "Price of a black-and-white First-Class letter (first page)",
                CENTS,
                "106",
                PRINT_MAIL_GROUP,
                "Printing, envelope and postage, from the service's price list. With PostGrid, the "
                "portal then follows its bank charges: see Paper mail, Print and mail service.",
            ),
            RuleSpec(
                "print_mail.extra_page_cents",
                "Price of each further black-and-white page",
                CENTS,
                "10",
                PRINT_MAIL_GROUP,
                "When the service adds its own address page (Paper mail settings), it counts "
                "here too.",
            ),
            RuleSpec(
                "print_mail.certified_cents",
                "Added for Certified Mail",
                CENTS,
                "694",
                PRINT_MAIL_GROUP,
                "Added to the letter's price for a certified copy without a return receipt "
                "(on top of the letter price, confirmed by the owner 2026-11-30).",
            ),
            RuleSpec(
                "print_mail.certified_receipt_cents",
                "Added for Certified Mail with an electronic return receipt",
                CENTS,
                "985",
                PRINT_MAIL_GROUP,
                "Added to the letter's price for a certified copy with a return receipt (on top of "
                "the letter price, confirmed by the owner 2026-11-30).",
            ),
            # Owner 2026-11-30: PostGrid or DocuPost, the board chooses. DocuPost
            # quotes each send and reports each letter's actual cost and the
            # account's prepaid balance, so its pieces need none of the prices
            # above.
            RuleSpec(
                "print_mail.provider",
                "Which print-and-mail service sends paper mail",
                TEXT,
                "postgrid",
                PRINT_MAIL_GROUP,
                "self: the portal makes the letters and someone posts them. postgrid: costs are "
                "estimated from the prices above and checked against "
                "PostGrid's monthly bill. docupost: DocuPost quotes the exact price before each "
                "send, charges a prepaid balance, and reports each letter's actual cost, which "
                "goes into the books. click2mail: as PostGrid, costs estimated from the prices "
                "above (enter the prices on your Click2Mail account) and checked against "
                "Click2Mail's statement. Letters already sent keep being followed with the "
                "service that sent them.",
                choices=(
                    ("self", "Print it yourself"),
                    ("postgrid", "PostGrid"),
                    ("docupost", "DocuPost"),
                    ("click2mail", "Click2Mail"),
                ),
            ),
            RuleSpec(
                "print_mail.docupost_low_balance_cents",
                "Warn the board when the DocuPost balance falls below",
                CENTS,
                "2500",
                PRINT_MAIL_GROUP,
                "A My items reminder to add funds in DocuPost. Sending is refused when the "
                "quote is more than the balance.",
            ),
        ]
    }
)

ANOMALY_GROUP = "Anomaly checks"
_A = [
    (
        "anomaly.lookback_days",
        "Days of recent records the daily checks look at",
        "days",
        "45",
        "Older records are the baseline, not checked again.",
        1,
    ),
    (
        "anomaly.duplicate_window_days",
        "Days apart two same-amount invoices of a vendor count as a possible duplicate",
        "days",
        "14",
        "Invoices whose numbers match (ignoring spaces, punctuation and leading zeros, "
        "or one character apart) are flagged at any distance; two numbers of the same length "
        "one digit apart, like a vendor's next invoice, only when dated within these days.",
        0,
    ),
    (
        "anomaly.payee_change_days",
        "Days after a vendor's payee details change that a payment is flagged",
        "days",
        "30",
        "A change to the vendor's name, address or email, then a payment: confirm the "
        "change with the vendor by a known phone number.",
        0,
    ),
    (
        "anomaly.new_vendor_days",
        "Days after a vendor is added that an approved or paid invoice without its W-9 is flagged",
        "days",
        "90",
        "A vendor added recently, approved or paid before its W-9 is on file (a vendor that "
        "may not exist): get the W-9 first. 0: off.",
        0,
    ),
    (
        "anomaly.history_multiple",
        "A payment this many times its usual (median) amount is flagged",
        "int",
        "3",
        "",
        2,
    ),
    (
        "anomaly.history_min_count",
        "Earlier payments needed before an amount counts as unusual",
        "int",
        "3",
        "",
        2,
    ),
    (
        "anomaly.large_min_cents",
        "Smallest payment the unusual-amount check looks at",
        "cents",
        "50000",
        "",
        0,
    ),
    (
        "anomaly.round_amount_cents",
        "Invoices that are an exact multiple of this are flagged",
        "cents",
        "100000",
        "Blank or 0: off.",
        0,
    ),
    (
        "anomaly.just_under_percent",
        "Invoices within this many percent below the two-approval limit are flagged",
        "percent",
        "5",
        "0: off.",
        0,
    ),
    (
        "anomaly.owner_credit_cents",
        "Owner credits and refunds of at least this are flagged",
        "cents",
        "25000",
        "",
        0,
    ),
    (
        "anomaly.split_window_days",
        "Days over which smaller credits, invoices or expense claims under a limit are added up",
        "days",
        "7",
        "Owner credits and refunds below the credit threshold that one person posts on one home, "
        "one vendor's invoices each under the two-approval limit, or expense claims each under "
        "the reimbursement second-approval amount (by one claimant or paid to one shop) are "
        "flagged when together they reach that threshold or limit within this many days: one "
        "amount split into parts.",
        1,
    ),
    (
        "anomaly.business_hours_start",
        "Business hours start (hour, 0 to 23)",
        "int",
        "7",
        "Money posted by a person before this hour is flagged.",
        0,
    ),
    (
        "anomaly.business_hours_end",
        "Business hours end (hour, 1 to 24)",
        "int",
        "21",
        "Money posted by a person from this hour on is flagged.",
        1,
    ),
    (
        "anomaly.unusual_actor_days",
        "Days without recording a vendor payment before a person's next one is flagged",
        "days",
        "365",
        "",
        1,
    ),
    (
        "anomaly.reversal_cluster_count",
        "Reversals by one person that count as a cluster",
        "int",
        "3",
        "",
        2,
    ),
    (
        "anomaly.reversal_cluster_days",
        "Days the reversal cluster is counted over",
        "days",
        "7",
        "",
        1,
    ),
    (
        "anomaly.check_gap_max",
        "Largest run of missing check numbers flagged (bigger is a new check book)",
        "int",
        "20",
        "",
        1,
    ),
    (
        "anomaly.email_summary",
        "Email the board a summary of new findings",
        "bool",
        "true",
        "One message per daily run that finds something; titles and counts only.",
        None,
    ),
]
REGISTRY.update(
    {
        key: RuleSpec(
            key,
            label,
            kind,
            default,
            ANOMALY_GROUP,
            help_,
            maximum={"anomaly.business_hours_start": 23, "anomaly.business_hours_end": 24}.get(key),
            minimum=minimum,
        )
        for key, label, kind, default, help_, minimum in _A
    }
)
# D115, reworked in 0.109.0 (D-NOVEMBER, owner 2026-12-14): the November
# sweep fills the reserve up to its target from operating above the operating
# minimum; what is left is credited to the owners. Never out of the reserve.
REGISTRY["reserves.year_end_credit"] = RuleSpec(
    "reserves.year_end_credit",
    "In November, credit owners what is left in operating once the reserve reaches its target",
    BOOL,
    "true",
    "Disbursements",
    "On: the November sweep proposes crediting the operating money above the operating minimum "
    "that the reserve target does not take, in proportion to what each owner paid, against "
    "their next {terms}. Off: it stays in operating. Nothing is ever paid out of the reserve. "
    "The board approves it, and the credits post only after the disbursement approvals.",
)
REGISTRY["reserves.sweep_month"] = RuleSpec(
    "reserves.sweep_month",
    "Month of the yearly sweep to reserve and owner credit",
    INT,
    "11",
    "Disbursements",
    "From the first day of this month (11 = November), once the month before is closed in the "
    "books, the portal puts the sweep to reserve and the owner credit on the board agenda.",
    maximum=12,
    minimum=1,
)
REGISTRY["finance.operating_cash_floor_cents"] = RuleSpec(
    "finance.operating_cash_floor_cents",
    "Operating minimum when the reserve target resolution sets none",
    CENTS,
    "",
    "Disbursements",
    "The November sweep moves only the operating money above the operating minimum (after "
    "prepayments and credits owed to owners). The board normally sets the minimum with the "
    "reserve target each year; this is the fallback. Blank: next month's budgeted operating "
    "expenses, else a twelfth of the year's.",
)

# --- Board decisions (D124): how the board decides agenda items without a
# meeting, how long a written consent stays open, which items must be
# decided at a meeting owners may attend, and which topics the board may take
# in executive session. The kinds of agenda item are listed here (not in
# governance) so the rules stay data the setup wizard and the governing-
# documents reader can show without importing the agenda.
BOARD_GROUP = "Board decisions"
UNANIMOUS, MAJORITY = "unanimous", "majority"
BOARD_ITEM_KINDS: tuple[tuple[str, str], ...] = (
    ("budget", "Annual budget adoption"),
    ("reserve_plan", "Reserve plan and reserve target"),
    ("policy", "Policies and rules changes"),
    ("contract", "Contracts above the invoice two-approver limit"),
    ("special_assessment", "Special assessments"),
    ("collection_referral", "Collection referrals to counsel"),
    ("other", "Other business"),
)
EXECUTIVE_TOPICS: tuple[tuple[str, str], ...] = (
    ("personnel", "Personnel or an individual owner's matter"),
    ("collections", "Collections or delinquency of a named owner"),
    ("legal", "Legal matters: litigation or counsel's advice"),
    ("contracts", "Contract negotiation (including the management company)"),
    ("violations", "Violations or a hearing about a named owner"),
    ("other", "Other confidential matter"),
)
REGISTRY.update(
    {
        spec.key: spec
        for spec in [
            RuleSpec(
                "board.action_without_meeting",
                "How the board decides without a meeting (written consent)",
                TEXT,
                None,
                BOARD_GROUP,
                "unanimous: every serving board member must approve in writing. majority: a "
                "majority of the serving board members is enough, and only where the Bylaws "
                "allow it: saving majority needs the Bylaws section as its citation.",
                choices=(
                    (UNANIMOUS, "Unanimous written consent"),
                    (MAJORITY, "Majority of the serving board members"),
                ),
                citation_required_for=(MAJORITY,),
            ),
            # A1 (owner 2026-12-12): the clause that gives the board its general
            # powers; shown as the source of every "Board's call" setting.
            RuleSpec(
                "board.general_powers",
                "Where the board's general powers are written",
                TEXT,
                None,
                BOARD_GROUP,
                "The section that lets the board act in matters the documents leave to it, for "
                "example Bylaws § 3.2. Settings that are the board's call show it as their "
                "source, so they need no resolution of their own.",
                optional=True,
            ),
            RuleSpec(
                "board.consent_days",
                "Days a written consent stays open for the board's signatures",
                DAYS,
                "7",
                BOARD_GROUP,
                "After this the consent closes: without the approvals it needs, it lapses and "
                "the item goes to the next board meeting's agenda.",
                maximum=30,
                minimum=1,
            ),
            RuleSpec(
                "board.open_meeting_items",
                "Items the board decides only at a meeting owners may attend",
                TEXT,
                "budget,special_assessment",
                BOARD_GROUP,
                "These are never offered for decision without a meeting. Separate several with "
                "commas; none for no such items.",
                choices=BOARD_ITEM_KINDS,
                multiple=True,
            ),
            RuleSpec(
                "board.executive_session_topics",
                "Topics the board may take in executive session (private)",
                TEXT,
                ",".join(k for k, _label in EXECUTIVE_TOPICS),
                BOARD_GROUP,
                "A private agenda item names one of these. Owners see only 'Executive "
                "session' and the topic, never the item's title or details.",
                choices=EXECUTIVE_TOPICS,
                multiple=True,
            ),
        ]
    }
)

# --- Governance calendar (D124): topics the portal puts on the board agenda
# ahead of their due date (governance/govcal.py). One rule per topic: how
# many days ahead (0 switches the topic off). (key, what it is, default days)
GOVCAL_GROUP = "Governance calendar"
GOVCAL_TOPICS: tuple[tuple[str, str, str], ...] = (
    ("budget_preparation", "Prepare next year's budget", "120"),
    ("budget_adoption", "Adopt next year's budget and notify owners", "60"),
    ("annual_meeting", "Annual owners' meeting and its notice", "90"),
    ("board_terms", "Board terms ending (elections)", "120"),
    ("officer_appointments", "Appoint officers after an election", "30"),
    ("reserve_review", "Yearly review of the reserve plan and reserve target", "60"),
    ("insurance_renewals", "Insurance renewals", "60"),
    ("contract_renewals", "Contract renewals and notice deadlines", "60"),
    ("financial_review", "Annual financial review or audit", "60"),
    ("tax_return", "Federal tax return (Form 1120-H)", "45"),
    ("iris_access", "IRS online filing (IRIS) access code for the 1099s", "30"),
    ("tax_1099", "Forms 1099 to vendors", "45"),
    ("pa_annual_report", "PA Department of State annual report", "45"),
    ("conflict_of_interest", "Board conflict-of-interest acknowledgments", "30"),
    ("records_retention", "Yearly records retention review", "30"),
    ("county_sales", "Yearly check of the county's records for sales nobody reported", "45"),
    # 0.48.0: the three year-end resolutions (minimum, sweep, owner credit).
    ("year_end_reserve", "Year-end reserve review (minimum, sweep, owner credit)", "30"),
    # 0.54.0: a CD or Treasury maturing (also My items' reminder lead time).
    ("investment_maturities", "Investments maturing (CDs and Treasuries)", "30"),
)
REGISTRY.update(
    {
        f"govcal.{key}_days": RuleSpec(
            f"govcal.{key}_days",
            f"Board agenda: {label} (days ahead)",
            DAYS,
            default,
            GOVCAL_GROUP,
            "Put this on the board agenda this many days before it is due (on the last board "
            "meeting scheduled before then, else the agenda inbox). 0 switches it off.",
            maximum=365,
        )
        for key, label, default in GOVCAL_TOPICS
    }
)

# --- Base operational calendar (0.94.0, owner 2026-12-11): the board's timing
# for the year of required meetings and owner publications the portal proposes
# (governance/opcal.py). Only what the Act does not settle is a setting here;
# the Act's own periods (§ 5303(b), § 5308, § 5316(b)) are applied with their
# citations. Bylaws matters are governing (cited); the weekday, week and time
# the board likes to meet are operational choices (OPERATIONAL_KEYS).
OPCAL_GROUP = "Operational calendar"
WEEKDAYS: tuple[tuple[str, str], ...] = (
    ("mon", "Monday"),
    ("tue", "Tuesday"),
    ("wed", "Wednesday"),
    ("thu", "Thursday"),
    ("fri", "Friday"),
    ("sat", "Saturday"),
    ("sun", "Sunday"),
)
MONTH_WEEKS: tuple[tuple[str, str], ...] = (
    ("1", "First"),
    ("2", "Second"),
    ("3", "Third"),
    ("4", "Fourth"),
    ("last", "Last"),
)
BOARD_MEETING_CADENCES: tuple[tuple[str, str], ...] = (
    ("monthly", "Every month"),
    ("every_other_month", "Every other month"),
    ("quarterly", "Every quarter"),
    ("none", "No regular schedule (only the meetings below)"),
)


def _clock(h: int, m: int) -> str:
    return f"{(h - 1) % 12 + 1}:{m:02d} {'AM' if h < 12 else 'PM'}"


MEETING_TIMES: tuple[tuple[str, str], ...] = tuple(
    (f"{h:02d}:{m:02d}", _clock(h, m)) for h in range(7, 22) for m in (0, 30)
)
REGISTRY.update(
    {
        spec.key: spec
        for spec in [
            RuleSpec(
                "opcal.board_meetings",
                "How often the board meets",
                TEXT,
                None,
                OPCAL_GROUP,
                "The regular board meetings the base calendar proposes for the year. The Act "
                "leaves this to the Bylaws: confirm with your governing documents.",
                choices=BOARD_MEETING_CADENCES,
            ),
            RuleSpec(
                "opcal.annual_meeting_month",
                "Month of the annual owners' meeting (1-12)",
                INT,
                None,
                OPCAL_GROUP,
                "The month the Bylaws set for the annual meeting (1 is January). Left empty, the "
                "month of the last annual meeting is used.",
                maximum=12,
                minimum=1,
                optional=True,
            ),
            RuleSpec(
                "opcal.budget_meeting_days",
                "Adopt the budget at least this many days before the fiscal year",
                DAYS,
                "30",
                OPCAL_GROUP,
                "The base calendar makes the last board meeting on or before this day the budget "
                "adoption meeting (or adds one). Confirm with your governing documents.",
                maximum=180,
                minimum=1,
            ),
            RuleSpec(
                "opcal.proposed_budget_days",
                "Send owners the proposed budget this many days before adoption",
                DAYS,
                "30",
                OPCAL_GROUP,
                "A publication deadline before the budget adoption meeting. The Act does not "
                "require it; confirm with your governing documents. 0 leaves it out.",
                maximum=120,
            ),
            RuleSpec(
                "opcal.adopted_budget_days",
                "Send every owner the adopted budget within this many days",
                DAYS,
                "10",
                OPCAL_GROUP,
                "The Act says promptly after the board approves it (68 Pa.C.S. § 5303(b)): this "
                "is the board's own deadline for promptly.",
                maximum=60,
                minimum=1,
            ),
            # G-03 (owner 2026-12-12): "Build G-03 as a 9+3 to meet the requirement
            # while we try and change it" (Oak Creek Declaration § 8.8: an itemized
            # accounting of the year to owners 55 days before the next fiscal year).
            RuleSpec(
                "opcal.accounting_days",
                "Give owners the itemized accounting (9 + 3) this many days before the fiscal year",
                DAYS,
                "55",
                OPCAL_GROUP,
                "The year is not over yet, so the accounting shows nine months of actual "
                "income and expenses and the last three months from the budget, line by line. "
                "The default follows Oak Creek's Declaration (§ 8.8). 0 leaves it out of the "
                "base calendar.",
                maximum=120,
            ),
            RuleSpec(
                "opcal.meeting_week",
                "Week of the month the board meets",
                TEXT,
                "2",
                OPCAL_GROUP,
                "With the weekday below: the second Tuesday, the last Thursday. The annual "
                "meeting is proposed on the same weekday; you can change each date before "
                "confirming.",
                choices=MONTH_WEEKS,
            ),
            RuleSpec(
                "opcal.meeting_weekday",
                "Weekday the board meets",
                TEXT,
                "tue",
                OPCAL_GROUP,
                "The weekday of each proposed meeting.",
                choices=WEEKDAYS,
            ),
            RuleSpec(
                "opcal.meeting_time",
                "Time meetings start",
                TEXT,
                "19:00",
                OPCAL_GROUP,
                "The start time of each proposed meeting, in the community's time zone.",
                choices=MEETING_TIMES,
            ),
        ]
    }
)


def choice_values(spec: RuleSpec, raw: str | None) -> list[str]:
    """The chosen keys of a choice rule's stored value, in the rule's order."""
    if not spec.choices or raw in (None, ""):
        return []
    chosen = {p.strip() for p in str(raw).split(",")}
    return [k for k, _label in spec.choices if k in chosen]


def _choice_stored(spec: RuleSpec, raw: str) -> str:
    """Normalise a choice rule's typed value: keys or labels, any case,
    separated by commas or semicolons; "none" for an empty set."""
    by_word = {}
    for k, label in spec.choices:
        by_word[k.lower()] = k
        by_word[label.lower()] = k
        by_word[k.replace("_", " ").lower()] = k
    text = raw.strip().strip(".").lower()
    if spec.multiple and text in ("none", "no items", "nothing"):
        return "none"
    parts = [text] if not spec.multiple else re.split(r"\s*[,;]\s*", text)
    out = []
    for part in parts:
        part = part.strip().strip(".")
        if not part:
            continue
        key = by_word.get(part)
        if key is None:
            allowed = ", ".join(k for k, _label in spec.choices)
            raise ValueError(f"{spec.shown_label}: choose from {allowed}.")
        out.append(key)
    if not out:
        raise ValueError(f"{spec.shown_label}: choose a value.")
    if not spec.multiple and len(out) != 1:
        raise ValueError(f"{spec.shown_label}: choose one value.")
    chosen = set(out)
    return ",".join(k for k, _label in spec.choices if k in chosen)


def citation_problem(key: str, value: str, citation: str, silent: bool | None = None) -> str:
    """Why this value may not be saved with this citation, or "" (D124).
    A citation is free text, never refused for its wording. ``silent`` says
    whether the documents-are-silent answer is in force when the caller holds
    values not saved yet (a form, an import); None reads what is recorded."""
    spec = REGISTRY.get(key)
    if spec is not None and spec.group == INSURANCE_REQ_GROUP:
        # Owner 2026-12-13 ("way too confusing"): insurance minimums are
        # optional and advisory; where one comes from is optional too.
        return ""
    # 0.106.0 review BUG-009: the documents-are-silent answer (this form's or
    # import's own, else the recorded one) makes the governed settings the
    # board's call, needing no citation.
    if spec is not None:
        if silent is None:
            silent = any(spec.group == group for _a, group in SILENT_GATES.values()) and (
                documents_silent(spec)
            )
        if silent:
            return ""
    if spec is not None and spec.citation_required and (value or "") != "":
        if not (citation or "").strip():
            return (
                f"{spec.shown_label}: enter the citation, the board resolution that sets it "
                "(for example Board resolution 2026-12)."
            )
        return ""
    if spec is None or not spec.citation_required_for:
        return ""
    if (value or "") in spec.citation_required_for and not (citation or "").strip():
        if key == "board.action_without_meeting":
            return (
                "Deciding by a majority without a meeting is allowed only where the Bylaws say "
                "so: enter the Bylaws section as the citation (for example Bylaws §3.9)."
            )
        return f"{spec.shown_label}: this value needs a citation."
    return ""


# Keys no longer in use. A value the board recorded for one stays in the
# database (rules are never deleted, their history is kept) but nothing reads
# it and the settings page does not list it.
RETIRED: dict[str, str] = {
    "late_fee.auto_apply": (
        "D-LATE-FEE-AUTO (owner 2026-12-24): replaced by the automation Post the late fees, with "
        "its limits and a second board member's approval."
    ),
    "arc.signoff_auto_confirm": (
        "D-ARC-LOOK (owner 2026-12-25): a person looks at every document uploaded for an ARC "
        "request, so a scanned acknowledgment form always waits for someone to confirm it."
    ),
    "inspection.rain_station": (
        "D-INSPECT (owner 2026-12-19): the rain watch reads an open weather service at the "
        "community's location (weather.location), not an airport's station."
    ),
    "books.surplus_from_reserve": (
        "D-NOVEMBER (owner 2026-12-14): nothing is paid out of the reserve; a surplus "
        "distribution is always the operating fund's."
    ),
    "reserve.excess_margin_pct": (
        "D-NOVEMBER (owner 2026-12-14): the owner credit of the reserve above the minimum is "
        "retired; the November sweep credits what is left in operating."
    ),
    "disbursement.surplus_equal_shares": (
        "D67: replaced by disbursement.surplus_by_share_paid (off = equal shares) and "
        "disbursement.surplus_cash_allowed."
    ),
    "payments.autopay_ceiling_percent": (
        "D47: replaced by payments.autopay_review_cents (a dollar limit with board review)."
    ),
    **dict.fromkeys(
        (
            "resale.cert.termination",
            "resale.cert.termination_details",
            "resale.cert.gov_requirements",
            "resale.cert.gov_requirements_details",
            "resale.cert.hazardous",
            "resale.cert.hazardous_details",
        ),
        "D-NEEDS (owner 2026-12-12): what the board knows on the day is answered on each "
        "resale certificate (ledger.ResaleRequest), prefilled from the last one.",
    ),
    "statements.paper_only_due_or_activity": (
        "0.83.0 (owner 2026-12-07): replaced by statements.paper_every_home (off = only homes "
        "with a balance owed)."
    ),
}


def _parse(spec: RuleSpec, raw: str | None):
    if raw in (None, ""):
        return None
    if spec.kind in (CENTS, DAYS, INT, PERCENT, BASIS_POINTS):
        return int(raw)
    if spec.kind == BOOL:
        return raw.strip().lower() in ("1", "true", "yes")
    if spec.kind == DATE:
        try:
            return datetime.date.fromisoformat(raw.strip())
        except ValueError:
            return None
    return raw


# The one-word rules (the covenants' word for the charge): one or two plain
# words. Every other free-text rule is plain text (B084: the board offices'
# duties and the tax lists were refused by the word check).
TERM_RULES = frozenset({"charge.term", "charge.everyday_term"})
TEXT_MAX = 200  # GoverningRule.value's length


# Settings whose highest value was lowered (0.204.0). A later day already saved stays until it
# is changed; a choice that no longer exists is refused as always.
LOWERED_LIMITS = {"dues.due_day": 28, "interest.posting_day": 27}


def validate_value(key: str, raw: str) -> str:
    spec = REGISTRY[key]
    raw = (raw or "").strip()
    if raw == "":
        return raw
    if spec.kind in (CENTS, DAYS, INT, PERCENT, BASIS_POINTS):
        # ASCII digits only and a sane size (review D9): str.isdigit() also
        # accepts characters like "²" that int() then refuses on every read.
        if not re.fullmatch(r"[0-9]{1,12}", raw):
            if spec.kind == PERCENT:
                raise ValueError(f"{spec.shown_label}: enter a whole percent, e.g. 51.")
            raise ValueError(f"{spec.shown_label}: enter a whole number.")
        if spec.kind == PERCENT and int(raw) > 100:
            raise ValueError(f"{spec.shown_label}: must be 0-100%.")
        if spec.maximum is not None and int(raw) > spec.maximum:
            if spec.kind == BASIS_POINTS:
                raise ValueError(f"{spec.shown_label}: at most {bp_display(spec.maximum)}%.")
            raise ValueError(f"{spec.shown_label}: at most {spec.maximum}.")
        if spec.minimum is not None and int(raw) < spec.minimum:
            raise ValueError(f"{spec.shown_label}: at least {spec.minimum}.")
    if spec.kind == BOOL and raw.lower() not in ("true", "false", "yes", "no", "1", "0"):
        raise ValueError(f"{spec.shown_label}: enter yes or no.")
    if spec.kind == DATE:
        return _date_stored(spec, raw)
    if spec.kind == TEXT and spec.choices:
        return _choice_stored(spec, raw)
    if spec.kind == TEXT and key in TERM_RULES:
        from community.terms import VALID

        if not VALID.fullmatch(raw):
            raise ValueError(
                f"{spec.shown_label}: one or two plain words (letters only), e.g. Assessment, "
                "or Levy / Levies."
            )
        if key == "charge.everyday_term" and raw.lower().split(" ", 1)[0] == "monthly":
            # D-EVERYDAY-TERM: pages already say "the monthly {term}".
            raise ValueError(
                f'{spec.shown_label}: leave out "monthly" (the portal adds it where it '
                "fits), e.g. Dues or HOA fee."
            )
    elif spec.kind == TEXT:
        # Words people read or a list the code splits (a board office's duties,
        # account numbers, 1099 codes): plain text that fits the stored value.
        if len(raw) > TEXT_MAX:
            raise ValueError(
                f"{spec.shown_label}: plain text on one line, at most {TEXT_MAX} characters."
            )
        if any(hidden_character(c) for c in raw):
            # Review 0.85.0 finding 8: control characters, line and paragraph
            # breaks, and invisible formatting (a direction override can make
            # text show reversed in emails and PDFs).
            raise ValueError(
                f"{spec.shown_label}: plain text on one line, with no line breaks or "
                "hidden characters. Type it again rather than pasting it."
            )
        if key in LOCATION_RULES and raw and not _location_ok(raw):
            raise ValueError(f"{spec.shown_label}: latitude, then longitude, like 40.70, -79.80.")
        if key in LOT_NUMBER_RULES and not LOT_NUMBERS.fullmatch(raw):
            # 0.125 review EXP-001/BUG-004: lot numbers only (no ranges or
            # suffixes, which would be silently ignored).
            raise ValueError(
                f"{spec.shown_label}: lot numbers separated by spaces, e.g. 12 40. No ranges."
            )
    return raw


# Free-text rules whose value is a list of lot numbers (0.125).
LOT_NUMBER_RULES = frozenset({"tax.nonresidential_lots"})
# D-INSPECT: a place as "latitude, longitude" (owner 2026-12-19: an open
# weather service by location, not an airport's station).
LOCATION_RULES = frozenset({"weather.location"})


def _location_ok(raw: str) -> bool:
    from core.weather import parse_location

    return parse_location(raw) is not None


# Blank, or at least one lot number (Aikido PR 186: "," alone is refused).
LOT_NUMBERS = re.compile(r"(?:[ ,]*[0-9]{1,5}(?:[ ,]+[0-9]{1,5})*[ ,]*)?")


# Control (Cc), invisible formatting (Cf: direction overrides, zero-width
# characters) and line and paragraph separators (Zl, Zp).
HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp"})


def hidden_character(c: str) -> bool:
    return unicodedata.category(c) in HIDDEN_CATEGORIES


def _date_stored(spec: RuleSpec, raw: str) -> str:
    """A typed date as YYYY-MM-DD: "2027-01-31" or "1/31/2027"."""
    text = raw.strip()
    m = re.fullmatch(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})", text)
    try:
        if m:
            day = datetime.date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        elif re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
            day = datetime.date.fromisoformat(text)
        else:
            raise ValueError
    except ValueError:
        raise ValueError(f"{spec.shown_label}: enter a date, e.g. 2027-01-31.") from None
    if not 2000 <= day.year <= 2100:
        raise ValueError(f"{spec.shown_label}: enter a date between 2000 and 2100.")
    return day.isoformat()


def default_of(spec: RuleSpec) -> str | None:
    """The value used until the board records one: the security level's
    preset for the approval thresholds it governs (D111), else the default."""
    from core import security_level

    value = security_level.preset(spec.key)
    return str(value) if value is not None else spec.default


def preset_note(key: str, raw: str | None) -> str:
    """ "differs from the Medium preset" when the board's recorded value is
    not the security level's preset, else "" (D111)."""
    from core import security_level

    value = security_level.preset(key)
    if value is None or raw in (None, "") or str(raw).strip() == str(value):
        return ""
    return f"differs from the {security_level.label()} preset"


def _resolve(key: str, with_citation: bool = True) -> tuple[str | None, str, str]:
    """(raw value, citation, origin) where origin is "recorded", "default",
    "pa_law" (a statutory fallback, community/pa_law.py) or "unset"."""
    from community.models import GoverningRule
    from community.pa_law import guide
    from core import request_cache

    spec = REGISTRY[key]
    if request_cache.active():
        # Every rule row in one query, once per request (core.request_cache).
        rows = request_cache.remember(
            "rules", lambda: {r.key: r for r in GoverningRule.objects.all()}
        )
        row = rows.get(key)
    else:
        row = GoverningRule.objects.filter(key=key).first()
    citation = row.citation if row else ""
    if not citation and spec.key in LAW_CITATIONS:
        citation = LAW_CITATIONS[spec.key]  # A2
    elif (
        with_citation
        and not citation
        and (
            spec.key in BOARD_CALL_KEYS
            or documents_silent(spec, rows if request_cache.active() else None)
        )
        and spec.key != "board.general_powers"
    ):
        # Only when the source is shown: a plain value read costs no query.
        citation = "Board's call under " + _general_powers_words(
            rows if request_cache.active() else None
        )
    if row and row.value != "":
        return row.value, citation, "recorded"
    default = default_of(spec)
    if default is not None:
        return default, citation, "default"
    g = guide(key)
    if g and g.fallback is not None:
        return g.fallback, g.fallback_citation, "pa_law"
    return None, citation, "unset"


def recorded_blank(key: str) -> bool:
    """Whether the board recorded the rule as blank (cleared), as opposed to
    never setting it: an optional limit whose default is a number (the bank
    processing-cost cap, D-B076-COSTS) reads a recorded blank as "none"."""
    from community.models import GoverningRule
    from core import request_cache

    REGISTRY[key]  # unknown keys fail loudly
    if request_cache.active():
        rows = request_cache.remember(
            "rules", lambda: {r.key: r for r in GoverningRule.objects.all()}
        )
        row = rows.get(key)
    else:
        row = GoverningRule.objects.filter(key=key).first()
    return row is not None and row.value == ""


def rule(key: str):
    """The rule's value (parsed): the board's recorded value, else the default,
    else the Pennsylvania statutory fallback, else None."""
    raw, _citation, _origin = _resolve(key, with_citation=False)
    return _parse(REGISTRY[key], raw)


def rule_at(key: str, at) -> object:
    """The rule's value (parsed) as it stood at the moment ``at``, from its history:
    for a row that keeps the terms it was made under. Before the board recorded one
    it is the default; a value kept without its history (a reseeded server) counts
    as it is now."""
    from community.models import GoverningRule

    spec = REGISTRY[key]
    kept = GoverningRule.history.filter(key=key)
    row = kept.filter(history_date__lte=at).order_by("-history_date", "-history_id").first()
    if row is None and not kept.exists():
        return rule(key)
    return _parse(spec, row.value if row and row.value != "" else default_of(spec))


def rule_with_citation(key: str) -> tuple[object, str]:
    raw, citation, _origin = _resolve(key)
    return _parse(REGISTRY[key], raw), citation


def rule_origin(key: str) -> str:
    return _resolve(key, with_citation=False)[2]


# A1 (owner 2026-12-12: "if there is no need for a citation, for example in
# operational choices that the board has permission to do without some kind of
# resolution, remove the need for a resolution from the portal, or make it
# completely optional"). Governing settings the documents leave to the board's
# general powers: a citation is optional and never flagged as missing; the
# clause recorded in ``board.general_powers`` is shown as their source. Chosen
# from the Oak Creek citations map; a setting that a document says needs a
# resolution (a late charge, the resale fee) or has its own source rules
# (insurance requirements, D205) is not one of them.
BOARD_CALL_KEYS: frozenset[str] = frozenset(
    {
        "dues.prorate_first_month",
        "collections.notice_days",
        "invoice.dual_approval_cents",
        "arc.approvals_required",
        "arc.refer_days_before_deadline",
        "arc.clock_on_resubmission",
        "arc.return_votes_required",
        "arc.deny_and_return",
        "arc.resubmit_days",
        "meeting.packet_notice_days",
        "resale.cert.management_agreement_date",
        "payments.credit_card_surcharge_bp",
        "payments.autopay_review_cents",
        "disbursement.second_approval_cents",
        "special_assessment.late_fees",
        "payment_plan.suspend_late_fees",
        "reimbursement.second_approval_cents",
        "records.keep_forever",
        "records.keep_years.policies",
        "records.keep_years.forms",
        "records.keep_years.lot",
        "records.keep_years.insurance",
        "records.keep_years.contracts",
        "records.keep_years.other",
        "interest.min_balance_cents",
        "interest.suspend_on_payment_plan",
        "capital.second_approval_cents",
        "insurance.second_approval_cents",
        "collections.min_balance_cents",
        "finance.operating_cash_floor_cents",
        "tax.federal_form",
        "reserves.sweep_month",
        "board.consent_days",
    }
)
BOARD_CALL_WORDS = "the board's general powers"
# A2: settings the law itself fixes: the statute is their citation.
LAW_CITATIONS: dict[str, str] = {
    "accounting.1099_threshold_cents": "26 U.S.C. § 6041 (Form 1099 reporting threshold)",
    "tax.hoa_rate_bp": "26 U.S.C. § 528(b) (tax on a homeowners association's taxable income)",
    "vendor.w9_retention_years": "IRS Form W-9 instructions (keep at least 4 years)",
}


# Owner 2026-12-13: when a "the documents are silent" answer is chosen, the
# settings it governs need no citation: they are recorded as the board's call.
# gate key -> (answer meaning "silent", group it governs).
SILENT_GATES: dict[str, tuple[str, str]] = {
    "insurance.req.documents": ("none", INSURANCE_REQ_GROUP),
}


def _rows_by_key(rows: dict | None = None) -> dict:
    from community.models import GoverningRule
    from core import request_cache

    if rows is not None:
        return rows
    if request_cache.active():
        return request_cache.remember(
            "rules", lambda: {r.key: r for r in GoverningRule.objects.all()}
        )
    return {r.key: r for r in GoverningRule.objects.filter(key__in=list(SILENT_GATES))}


def documents_silent(spec: RuleSpec, rows: dict | None = None) -> bool:
    """True when ``spec`` is a silent-answer gate or a setting one governs and
    the board answered that the governing documents are silent."""
    for gate, (answer, group) in SILENT_GATES.items():
        if spec.key == gate or spec.group == group:
            row = _rows_by_key(rows).get(gate)
            return row is not None and row.value == answer
    return False


def citation_kind(spec: RuleSpec, rows: dict | None = None) -> str:
    """ "documents" (a citation is needed), "board_call" (optional), "law"
    (filled from the statute), "optional" (a source is welcome, never needed:
    the insurance minimums) or "operational" (none asked)."""
    if not spec.cited:
        return "operational"
    if spec.key in LAW_CITATIONS:
        return "law"
    if spec.key in BOARD_CALL_KEYS and not (spec.citation_required or spec.citation_required_for):
        return "board_call"
    if spec.key in SILENT_GATES or documents_silent(spec, rows):
        return "board_call"
    if spec.group == INSURANCE_REQ_GROUP:
        # Owner 2026-12-13: the insurance minimums are advisory; a source is
        # welcome but never needed.
        return "optional"
    return "documents"


def needs_citation(spec: RuleSpec, rows: dict | None = None) -> bool:
    return citation_kind(spec, rows) == "documents"


def _general_powers_words(rows: dict | None = None) -> str:
    """The words shown as a Board's call setting's source."""
    from community.models import GoverningRule

    if rows is not None:
        row = rows.get("board.general_powers")
    else:
        row = GoverningRule.objects.filter(key="board.general_powers").first()
    clause = (row.value if row else "") or ""
    return f"{BOARD_CALL_WORDS} ({clause})" if clause else BOARD_CALL_WORDS


def rules_needing_attention() -> list[RuleSpec]:
    """Rules with no value, or a governing rule with a value but no citation.
    An operational rule (``RuleSpec.cited`` false) needs only a value. A
    statutory fallback carries its own citation, so it does not need
    attention (though the board should still check its documents don't set
    something stricter)."""
    from community.models import GoverningRule
    from community.pa_law import guide

    rows = {r.key: r for r in GoverningRule.objects.all()}
    missing = []
    for spec in REGISTRY.values():
        row = rows.get(spec.key)
        if row and row.value != "":
            if needs_citation(spec, rows) and not row.citation:
                missing.append(spec)
            continue
        if default_of(spec) is not None:
            if needs_citation(spec, rows) and not (row and row.citation):
                missing.append(spec)
            continue
        if spec.optional:
            continue  # D205: blank is a complete answer
        g = guide(spec.key)
        if not (g and g.fallback is not None):
            missing.append(spec)
    return missing


def percent_to_bp(text: str) -> int:
    """A percent as typed ("3", "2.5", "2.75%") in whole basis points. Up to
    two decimals; anything else is refused rather than rounded."""
    raw = (text or "").strip().rstrip("%").strip()
    m = re.fullmatch(r"([0-9]{1,6})(?:\.([0-9]{0,2}))?", raw)
    if not m:
        raise ValueError("Enter a percent, e.g. 3 or 2.5.")
    whole, frac = m.group(1), (m.group(2) or "").ljust(2, "0")
    return int(whole) * 100 + int(frac)


def bp_display(bp: int | str | None) -> str:
    """Basis points as a percent without trailing zeros: 300 -> "3", 250 -> "2.5"."""
    if bp in (None, ""):
        return ""
    bp = int(bp)
    whole, frac = divmod(bp, 100)
    return f"{whole}" if frac == 0 else f"{whole}.{frac:02d}".rstrip("0")


def unit_suffix(spec: RuleSpec) -> str:
    """The unit shown after a rule's input and value: "%" for percents and
    basis points (typed and shown as a percent), else ""."""
    return "%" if spec.kind in (PERCENT, BASIS_POINTS) else ""


def value_display(spec: RuleSpec, raw: str | int | None) -> str:
    """A stored rule value as people read it everywhere (settings, the setup
    wizard's defaults and review, help): "$75.00", "51%", "2.5%", "Yes". ""
    for nothing stored."""
    if raw in (None, ""):
        return ""
    text = str(raw).strip()
    if spec.kind == CENTS and text.lstrip("-").isdigit():
        return cents_display(int(text))
    if spec.kind == BASIS_POINTS and text.isdigit():
        return f"{bp_display(text)}%"
    if spec.kind == PERCENT and text.isdigit():
        return f"{int(text)}%"
    if spec.kind == BOOL:
        return "Yes" if text.lower() in ("1", "true", "yes") else "No"
    if spec.kind == DATE:
        try:
            day = datetime.date.fromisoformat(text)
        except ValueError:
            return text
        return f"{day:%B} {day.day}, {day.year}"
    if spec.choices:
        if text == "none":
            return "None"
        labels = dict(spec.choices)
        return "; ".join(labels[k] for k in choice_values(spec, text)) or text
    return text


def cents_display(cents: int | None) -> str:
    if cents is None:
        return "-"
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


# Board offices (owner 2026-12-01, D158): each office's duties from the
# Bylaws, shown on Who can do what. Powers stay equal: these are words for
# people to read, never a permission. No defaults (the Bylaws say).
OFFICE_DUTIES_GROUP = "Board offices"
OFFICE_DUTY_RULES = (
    ("office.president_duties", "President's duties (from the Bylaws)"),
    ("office.vice_president_duties", "Vice president's duties (from the Bylaws)"),
    ("office.treasurer_duties", "Treasurer's duties (from the Bylaws)"),
    ("office.secretary_duties", "Secretary's duties (from the Bylaws)"),
)
REGISTRY.update(
    {
        key: RuleSpec(
            key,
            label,
            TEXT,
            None,
            OFFICE_DUTIES_GROUP,
            "What the Bylaws say this officer does, in a sentence or two, with the article. "
            "Shown on Who can do what for everyone; every board member keeps the same powers "
            "in the portal.",
        )
        for key, label in OFFICE_DUTY_RULES
    }
)
# Board permissions (D170, owner 2026-12-02): when the board narrows an
# action to certain offices, any board member may act on an item that has
# waited this long without an eligible officer acting (core.board_matrix).
REGISTRY["board.permission_fallback_days"] = RuleSpec(
    "board.permission_fallback_days",
    "Days an item waits for the chosen offices before any board member may act",
    DAYS,
    "3",
    OFFICE_DUTIES_GROUP,
    "Only for actions the board has narrowed to certain offices on Board permissions. An "
    "item (an invoice, a request, a case) that has waited this long without one of those "
    "officers acting may be taken by any board member, recorded as such. Between 1 and 14.",
    maximum=14,
    minimum=1,
)

# The welcome letter to new owners after a sale (owner 2026-12-01, D157).
REGISTRY["welcome.after_sale"] = RuleSpec(
    "welcome.after_sale",
    "Email the welcome letter to a new owner who already has a login",
    BOOL,
    "true",
    "Notices",
    "On from the start (D-SIMPLER). When an ownership is recorded after a sale, a new owner "
    "who already has a portal login gets the welcome letter by email (PDF attached). New "
    "owners without a login get it inside "
    "their invitation anyway.",
)

# The rain watch (D-INSPECT, owner 2026-12-18; 2026-12-19 by location): where
# rain is measured to open after-storm inspections. Weather, not a governing rule.
REGISTRY["weather.location"] = RuleSpec(
    "weather.location",
    "The community's location, for its weather",
    TEXT,
    "",
    "Inspections",
    "The community's location as latitude, longitude (for example 40.70, -79.80). On a "
    "computer, right-click the stormwater basin in Google Maps and click the numbers to copy "
    "them. The portal reads that spot's weather from Pirate Weather, a free weather "
    "service (it needs the service's free key): twice a day its rain, "
    "and when a day passes an inspection plan's amount it "
    "opens an after-storm inspection and tells the board. Leave blank for no rain watch; "
    "storms can still be logged by hand.",
    optional=True,
)


# The weather right now (D-WEATHER-WIDGET, owner 2026-12-19): the dashboard's weather card and
# how often the weather is read for it and the helper's remark.
REGISTRY["inspection.owner_cost_source"] = RuleSpec(
    "inspection.owner_cost_source",
    "Where your documents make an owner pay for damage to the stormwater facilities",
    TEXT,
    "Declaration § 3.3",
    "Inspections",
    "Named when the board starts a violation from an inspection finding an owner caused: "
    "the notice says the owner pays the cost of putting it right, under this section. "
    "Leave blank to say it without naming a section.",
    optional=True,
)
REGISTRY["weather.dashboard"] = RuleSpec(
    "weather.dashboard",
    "Show the weather on the dashboard",
    BOOL,
    "true",
    "Inspections",
    "A small card at the top right of the dashboard on a computer: the temperature, the sky "
    "and the wind at the community's location, in each person's own units (My profile). "
    "Hidden when there is no recent reading. Needs the community's location.",
)
REGISTRY["weather.read_minutes"] = RuleSpec(
    "weather.read_minutes",
    "Minutes between weather readings",
    INT,
    "15",
    "Inspections",
    "How often the portal reads the weather for the dashboard card and the helper's remark. "
    "Pirate Weather's free use is 10,000 calls a month: every 15 minutes is about 2,900, "
    "leaving room for the rain watch. A reading older than one and a "
    "half times this is never shown, so only the weather as it is now appears. Pages never "
    "wait for a reading.",
    minimum=15,
    maximum=360,
)


# --- Governing or operational (owner 2026-12-02) ------------------------------------------
# Governing: the value comes from the Declaration, the Bylaws, the Rules and
# Regulations, a board resolution (the board's financial controls included)
# or the law, so the board records where it is written. Operational: a
# working choice the board or a sysadmin makes (reminder timing, check
# windows, link lifetimes, server warnings, prices); no citation is asked for
# or flagged, and one already recorded is kept. A new group must be put in
# one of the two lists (community/tests/test_rule_citations.py).
GOVERNING_GROUPS: frozenset[str] = frozenset(
    {
        "Dues",
        "Invoices",
        "Architectural review",
        "Violations",
        "Meetings",
        "Records",
        "Resale",
        "Voting",
        "Voting thresholds",
        "Online payments",
        "Notices",
        "Disbursements",
        "Books and close",
        "Special assessments",
        "Payment plans",
        "Reimbursements",
        "Budget preparation",
        "Vendors",
        "Document retention",
        "Interest on overdue balances",
        "Collections legal",
        "Capital projects",
        "Insurance claims",
        "Insurance requirements",
        "Collection policy",
        "Go-live grace period",
        "Board decisions",
        "Board offices",
        # 0.94.0: the base operational calendar's Bylaws timing.
        "Operational calendar",
    }
)
OPERATIONAL_GROUPS: frozenset[str] = frozenset(
    {
        "Inspections",
        "Vendor reviews",
        "Help assistant",
        "Community guide",
        "Privacy",
        "Account recovery",
        "Server warnings",
        "Releases",
        "Owner requests",
        "Invitations",
        "Renewals",
        "Cash-flow forecast",
        "Security",
        "Print and mail service",
        "Anomaly checks",
        "Governance calendar",
    }
)
# Operational rules inside a governing group.
OPERATIONAL_KEYS: frozenset[str] = frozenset(
    {
        # A1: it is itself a citation.
        "board.general_powers",
        # D-EVERYDAY-TERM: a plain-words choice, not a governing rule.
        "charge.everyday_term",
        # D-PAY-CODE: how long a statement's pay code works, not a governing rule.
        "statements.pay_code_days",
        # Dues: how the portal posts and reminds, not what is owed.
        "dues.auto_post",
        "collections.courtesy_reminder_day",
        # Invoices: flags for a person to look at.
        "workorder.estimate_over_percent",
        "contract.missing_invoice_grace_days",
        # Architectural review: how neighbors are reminded and read.
        "arc.approval_reminder_days",
        "arc.approval_unacknowledged_days",
        "arc.signoff_first_reminder_days",
        "arc.signoff_last_reminder_days",
        # Voting: what the ballot page shows while open.
        "vote.show_turnout_to_owners",
        # Online payments: whether the check address is shown.
        "payments.accept_checks",
        # Online payments: the HOA's processing costs and whether payers see
        # them (D-B076-COSTS), the processor's prices, not a governing rule.
        "payments.show_processing_costs",
        *(
            f"payments.cost_{m}_{part}"
            for m in ("bank", "debit", "credit")
            for part in ("bp", "fixed_cents", "cap_cents")
        ),
        # Notices: paper statements and the welcome email.
        "statements.paper_frequency",
        "statements.paper_every_home",
        "welcome.after_sale",
        # Notices: how early the opt-in dues reminder text goes out.
        "texts.dues_reminder_days",
        # Books and close: bookkeeping routines and coding.
        "books.auto_close",
        "books.auto_close_year",
        "books.close_day",
        "books.undeposited_days",
        "books.stale_check_days",
        "books.auto_match",
        "books.rule_suggest_after",
        "tax.nonqualifying_accounts",
        "tax.1099_misc_categories",
        "tax.1099_rent_categories",
        # Budget preparation: rounding of the proposed amount.
        "budget.assessment_rounding_cents",
        # Vendors: the onboarding link and the insurance the board expects.
        "vendor.onboarding_link_days",
        "vendor.min_general_liability_cents",
        "vendor.min_auto_liability_cents",
        # Interest: the posting day.
        "interest.posting_day",
        # Board offices: how long an item waits for the chosen offices.
        "board.permission_fallback_days",
        # Operational calendar: when the board likes to meet.
        "opcal.meeting_week",
        "opcal.meeting_weekday",
        "opcal.meeting_time",
    }
)
