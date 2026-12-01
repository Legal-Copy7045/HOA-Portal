"""The formal welcome letter (owner 2026-12-01, D157).

The board writes it once (Letters and certificates), with a few fixed
{placeholders} filled for each owner, the way the delinquency letters work
(plain string substitution, never str.format). It is used:

* as the body of every printed invitation letter, with the personal sign-up
  code box below it (accounts.rollout.letters_pdf; a sign-up from a letter
  still tells the whole board, BUG-004);
* as the opening of the emailed invitation (accounts.services);
* optionally (rule ``welcome.after_sale``, off by default) emailed with a PDF
  copy to a new owner who already has a login when an ownership is recorded.

Every save is a new append-only ``WelcomeLetterVersion`` (audited
``welcome.letter_saved``, ids only); the newest is used.
"""

from __future__ import annotations

import re

from django.conf import settings

from core.scoping import system_access

PLACEHOLDERS = {
    "association": "The association's legal name",
    "owner_names": "Everyone on the deed, e.g. Pat & Sam Example",
    "salutation": "The owner the letter is addressed to",
    "home": "The home's street address",
    "portal_address": "The owner portal's web address",
    "dues": "The monthly {term} per home in effect today",
    "due_day": "The day of the month it is due",
    "term": "What the monthly charge is called (e.g. assessment)",
    "contact": "The contact line from Letters and certificates",
    "documents": "The governing documents in the library, by title",
}

DEFAULT_SUBJECT = "Welcome to {association}"
DEFAULT_BODY = (
    "Welcome to {association}. This letter introduces the association and the owner "
    "portal for {home}.\n\n"
    "The monthly {term} is {dues}, due on day {due_day} of each month. You can see your "
    "account, pay online, read notices and meeting papers, and apply for architectural "
    "approval at {portal_address}.\n\n"
    "The association's governing documents ({documents}) are in the portal's Documents. "
    "Please take a few minutes to read them.\n\n"
    "If you have any questions, please contact {contact}."
)

_TOKEN = re.compile(r"\{([a-z_]+)\}")


class WelcomeLetterError(ValueError):
    """A refusal with a message safe to show."""


def current():
    """(subject, body, version or None): the board's newest wording, else the
    default."""
    from community.models import WelcomeLetterVersion

    with system_access("welcome letter wording"):
        row = WelcomeLetterVersion.objects.order_by("-saved_at", "-id").first()
    if row is None:
        return DEFAULT_SUBJECT, DEFAULT_BODY, None
    return row.subject, row.body, row


def history(limit: int = 10) -> list:
    from community.models import WelcomeLetterVersion

    with system_access("welcome letter history"):
        return list(
            WelcomeLetterVersion.objects.select_related("saved_by").order_by("-saved_at", "-id")[
                :limit
            ]
        )


def save(*, subject: str, body: str, actor, request=None):
    """A new version of the wording (board, ``letters.manage``)."""
    from audit.services import record_event
    from community.models import WelcomeLetterVersion
    from core.policy import require

    require(actor, "letters.manage")
    subject = " ".join((subject or "").split())[:200]
    body = (body or "").replace("\r\n", "\n").strip()
    if not body:
        raise WelcomeLetterError("Write the letter before saving it.")
    if len(body) > 6000:
        raise WelcomeLetterError("Keep the letter to one or two pages (6,000 characters).")
    unknown = sorted({m.group(1) for m in _TOKEN.finditer(subject + body)} - set(PLACEHOLDERS))
    if unknown:
        raise WelcomeLetterError(
            "These placeholders aren't known: " + ", ".join("{" + u + "}" for u in unknown) + "."
        )
    with system_access("welcome letter save"):
        row = WelcomeLetterVersion.objects.create(subject=subject, body=body, saved_by=actor)
    record_event("welcome.letter_saved", actor=actor, request=request, target=row)
    return row


def fill(text: str, values: dict[str, str]) -> str:
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), text)


def _documents() -> str:
    from documents.models import Document

    with system_access("welcome letter documents"):
        titles = list(
            Document.objects.filter(category="governing", visibility="owners", archived=False)
            .order_by("title")
            .values_list("title", flat=True)[:6]
        )
    if not titles:
        return "the Declaration, Bylaws and rules"
    if len(titles) == 1:
        return titles[0]
    return ", ".join(titles[:-1]) + " and " + titles[-1]


def values(person=None, lot=None) -> dict[str, str]:
    """The placeholder values for one owner (or sample values for a preview
    with no person)."""
    from community.models import CommunityProfile, Ownership
    from community.rules import rule
    from community.terms import charge_term
    from core.money import format_cents
    from ledger import dues

    profile = CommunityProfile.get()
    amount = dues.current_amount()
    due_day = rule("dues.due_day")
    names, salutation, home = "Pat & Sam Example", "Pat Example", "1 Example Lane"
    if person is not None:
        salutation = person.display_name
        names = person.display_name
    if lot is not None:
        home = lot.street_address
        with system_access("welcome letter owners"):
            owners = list(
                Ownership.objects.active()
                .filter(lot=lot)
                .select_related("person")
                .order_by("start_date", "pk")
            )
        if owners:
            names = " & ".join(o.person.display_name for o in owners)
    return {
        "association": profile.legal_name or settings.SITE_NAME,
        "owner_names": names,
        "salutation": salutation,
        "home": home,
        "portal_address": settings.PORTAL_BASE_URL,
        "dues": format_cents(amount) if amount is not None else "set by the board",
        "due_day": str(due_day or 1),
        "term": charge_term().variants()["term"],
        "contact": (profile.letter_contact or profile.signin_help_contact or "the board").strip(),
        "documents": _documents(),
    }


def rendered(person=None, lot=None) -> tuple[str, list[str]]:
    """(subject, paragraphs) for one owner."""
    subject, body, _row = current()
    vals = values(person, lot)
    paras = [fill(p.strip(), vals) for p in body.split("\n\n") if p.strip()]
    return fill(subject, vals), paras


def letter_paragraphs(person=None, lot=None) -> list:
    """The letter as core.pdf paragraphs (no letterhead, no address block)."""
    from core import pdf

    subject, paras = rendered(person, lot)
    out: list = []
    if subject:
        out.append(("subheading", pdf.plain(subject)))
    out += [("normal", pdf.plain(p)) for p in paras]
    return out


def preview_pdf(actor) -> bytes:
    """A sample letter with made-up owner details, for the board to check
    before printing (``letters.manage``)."""
    from django.utils import timezone

    from community.models import CommunityProfile
    from core import pdf
    from core.policy import require

    require(actor, "letters.manage")
    profile = CommunityProfile.get()
    head = [line for line in (profile.letterhead or "").splitlines() if line.strip()]
    if not head:
        head = [profile.legal_name or settings.SITE_NAME]
    today = timezone.localdate()
    paras: list = [*pdf.letterhead(head[0])] + [("small", pdf.plain(x)) for x in head[1:]]
    paras += [
        ("gap", ""),
        ("normal", "Pat & Sam Example"),
        ("normal", "1 Example Lane"),
        ("gap", ""),
        ("normal", f"{today:%B} {today.day}, {today.year}"),
        ("gap", ""),
        ("normal", "Dear Pat Example,"),
        *letter_paragraphs(None, None),
        ("normal", "Your personal sign-up code: (each printed letter shows its own code here)"),
    ]
    return pdf.render(paras, title="Welcome letter (sample)")


def after_sale_enabled() -> bool:
    from community.rules import rule

    return bool(rule("welcome.after_sale"))


def send_after_sale(person, lot, *, always: bool = False) -> bool:
    """Email the welcome letter (PDF attached) to a new owner who already has a
    login, when the board switched ``welcome.after_sale`` on, or ``always``
    (Transfer to new owner, where the board ticked "Invite the new owners
    now"). Owners without a login get it inside their invitation instead.
    Returns whether one was sent."""
    from django.core.mail import EmailMessage

    from audit.models import Channel
    from audit.services import record_event

    if not (always or after_sale_enabled()):
        return False
    user = getattr(person, "user", None)
    if user is None or not user.is_active or not user.email:
        return False
    subject, paras = rendered(person, lot)
    data = _owner_pdf(person, lot)
    message = EmailMessage(
        subject=subject or "Welcome",
        body="\n\n".join([f"Dear {person.display_name},", *paras]),
        to=[user.email],
    )
    message.attach("welcome-letter.pdf", data, "application/pdf")
    message.send()
    record_event(
        "welcome.letter_sent",
        target=person,
        channel=Channel.WORKER,
        metadata={
            "person_id": person.pk,
            "lot_id": lot.pk,
            "how": "transfer" if always else "after_sale",
        },
    )
    return True


def _owner_pdf(person, lot) -> bytes:
    from django.utils import timezone

    from community.models import CommunityProfile
    from core import pdf

    profile = CommunityProfile.get()
    head = [line for line in (profile.letterhead or "").splitlines() if line.strip()]
    if not head:
        head = [profile.legal_name or settings.SITE_NAME]
    today = timezone.localdate()
    paras: list = [*pdf.letterhead(head[0])] + [("small", pdf.plain(x)) for x in head[1:]]
    paras += [
        ("gap", ""),
        ("normal", pdf.plain(person.display_name)),
        ("normal", pdf.plain(lot.street_address)),
        ("gap", ""),
        ("normal", f"{today:%B} {today.day}, {today.year}"),
        ("gap", ""),
        ("normal", f"Dear {pdf.plain(person.display_name)},"),
        *letter_paragraphs(person, lot),
    ]
    return pdf.render(paras, title="Welcome letter")
