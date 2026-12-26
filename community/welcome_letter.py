"""The formal welcome letter (owner 2026-12-01, D157).

The board writes it once (Letters and certificates), with a few fixed
{placeholders} filled for each owner, the way the delinquency letters work
(plain string substitution, never str.format). It is used:

* as page 1 of every printed invitation letter, with the personal sign-up
  code and payment details on page 2 (accounts.rollout.letters_pdf; a sign-up from a letter
  still tells the whole board, BUG-004);
* as the emailed invitation itself, for an owner of record (owner
  2026-12-08, D157 amended, B084): the letter with the sign-up button where
  {signup} is (accounts.invite_email);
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
    "due_day": "The day of the month it is due, as a number (1)",
    "due_on": "The day of the month it is due, in words (1st)",
    "community": "The community's short name",
    "term": "What the monthly charge is called (e.g. assessment)",
    "contact": "The contact line from Letters and certificates",
    "documents": "The governing documents in the library, by title",
    "email_topics": "The association's topic email addresses (e.g. arc@...), when the inbox is on",
    "how_to_pay": "How to pay, online first (the owner portal, autopay)",
    "signup": "Where the button to activate the account goes in an emailed invitation",
}

# {signup} (owner 2026-12-08, B084): in the emailed invitation it becomes the
# "Activate your Account" button (the plain link in the text part); in the printed
# letter, whose code box is on the next page, it says so (``CODE_ON_NEXT_PAGE``) and the
# board's own lead-in line ending in ":" is left out; everywhere else (the after-sale
# email, the Welcome page) it and any lead-in line are left out.
SIGNUP = "{signup}"
SIGNUP_LEAD = "You can now activate your Homeowner Account on our portal:"
HOUSEHOLD_SIGNUP_LEAD = "You can now activate your account on our portal:"

# Two kinds of wording (owner 2026-12-08, B084): the owner letter for an owner
# of record, and a letter for household members and tenants at a home (no
# dues, no paying). Which one a person gets comes from their relationship to
# the home (``kind_for``), never from a choice anyone makes.
OWNER, HOUSEHOLD = "owner", "household"
KINDS = (OWNER, HOUSEHOLD, "launch")

# A third wording (#664, D-LAUNCH-LETTER): owners who already lived here when the portal
# opened aren't new to the neighborhood. Only an invitation uses it (``invitation_kind``).
LAUNCH = "launch"
ALREADY_HERE_DAYS = 90
# What the printed letter says where the email has its button: the code is overleaf.
CODE_ON_NEXT_PAGE = "Your personal activation code is on the next page, with a QR code to scan."

# The default wording (owner 2026-12-01): short, warm, a welcome to the
# neighborhood and the assessment; sign-up and payment details go on the
# printed invitation's second page. Boards that saved their own keep it.
DEFAULT_SUBJECT = "Welcome to the neighborhood!"
DEFAULT_BODY = (
    "Dear {salutation},\n\n"
    "Welcome to {association}, and welcome home to {home}! We're so glad you're here, and "
    "we hope you'll soon feel part of the neighborhood.\n\n"
    "The association looks after the things we all share and keeps our community a lovely "
    "place to live. Every home contributes a monthly {term} of {dues}, due on the {due_on} "
    "of each month. It pays for upkeep, insurance and our savings for future repairs. "
    "{how_to_pay}\n\n"
    "Our governing documents ({documents}) explain how the community runs, and they are "
    "always online, in the owner portal at {portal_address}. If you ever have a question, "
    "{contact} "
    "is happy to help.\n\n"
    f"{SIGNUP_LEAD}\n\n"
    "{signup}\n\n"
    "We look forward to meeting you. Welcome to the neighborhood!"
)

HOUSEHOLD_DEFAULT_SUBJECT = "Welcome to the neighborhood!"
HOUSEHOLD_DEFAULT_BODY = (
    "Dear {salutation},\n\n"
    "Welcome to {association}, and welcome home to {home}! We're so glad you're here, and "
    "we hope you'll soon feel part of the neighborhood.\n\n"
    "The owner portal is where the community shares news, events and meetings, and where "
    "you can find our governing documents ({documents}) and the neighborhood's rules. It's "
    "at {portal_address}. If you ever have a question, {contact} is happy to help.\n\n"
    f"{HOUSEHOLD_SIGNUP_LEAD}\n\n"
    "{signup}\n\n"
    "We look forward to meeting you. Welcome to the neighborhood!"
)

LAUNCH_DEFAULT_SUBJECT = "Activate your {community} account"
LAUNCH_DEFAULT_BODY = (
    "Dear {salutation},\n\n"
    "{association} now has an owner portal, and your account for {home} is ready. "
    "Activating it takes a few minutes, and there is no password to remember.\n\n"
    f"{SIGNUP_LEAD}\n\n"
    "{signup}\n\n"
    "In the portal you can see your account and pay the monthly {term} of {dues}, due on "
    "the {due_on} of each month. {how_to_pay} You can also follow news and meetings, send "
    "requests to the board, and read our governing documents ({documents}).\n\n"
    "You can always open the portal at {portal_address}. If you have a question, "
    "{contact} is happy to help."
)

_DEFAULTS = {
    LAUNCH: (LAUNCH_DEFAULT_SUBJECT, LAUNCH_DEFAULT_BODY),
    OWNER: (DEFAULT_SUBJECT, DEFAULT_BODY),
    HOUSEHOLD: (HOUSEHOLD_DEFAULT_SUBJECT, HOUSEHOLD_DEFAULT_BODY),
}
_SAVED_EVENT = {
    OWNER: "welcome.letter_saved",
    HOUSEHOLD: "welcome.household_letter_saved",
    LAUNCH: "welcome.launch_letter_saved",
}

_TOKEN = re.compile(r"\{([a-z_]+)\}")


class WelcomeLetterError(ValueError):
    """A refusal with a message safe to show."""


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise WelcomeLetterError("Choose which welcome letter to change.")
    return kind


def current(kind: str = OWNER):
    """(subject, body, version or None): the board's newest wording of this
    kind, else its default."""
    from community.models import WelcomeLetterVersion

    kind = _kind(kind)
    with system_access("welcome letter wording"):
        row = WelcomeLetterVersion.objects.filter(kind=kind).order_by("-saved_at", "-id").first()
    if row is None:
        subject, body = _DEFAULTS[kind]
        return subject, body, None
    return row.subject, row.body, row


def history(limit: int = 10, kind: str = OWNER) -> list:
    from community.models import WelcomeLetterVersion

    kind = _kind(kind)
    with system_access("welcome letter history"):
        return list(
            WelcomeLetterVersion.objects.filter(kind=kind)
            .select_related("saved_by")
            .order_by("-saved_at", "-id")[:limit]
        )


def save(*, subject: str, body: str, actor, request=None, kind: str = OWNER):
    """A new version of the wording of one kind (board, ``letters.manage``)."""
    from audit.services import record_event
    from community.models import WelcomeLetterVersion
    from core.policy import require

    require(actor, "letters.manage")
    kind = _kind(kind)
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
        row = WelcomeLetterVersion.objects.create(
            kind=kind, subject=subject, body=body, saved_by=actor
        )
    record_event(_SAVED_EVENT[kind], actor=actor, request=request, target=row)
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
    from core.site_name import short_name
    from ledger import dues
    from ledger.letters import _ordinal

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
        "portal_address": pdf_portal_address(),
        "dues": format_cents(amount) if amount is not None else "an amount the board sets",
        "due_day": str(due_day or 1),
        "due_on": _ordinal(int(due_day or 1)),
        "community": short_name(),
        "term": charge_term().variants()["term"],
        "contact": (profile.letter_contact or profile.signin_help_contact or "the board").strip(),
        "documents": _documents(),
        "email_topics": email_topics_line(),
        "how_to_pay": how_to_pay(),
    }


def _ordinal(day: int) -> str:
    end = "th" if 11 <= day % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{day}{end}"


def email_topics_line() -> str:
    """The topic addresses owners may write to (0.70.0, when the association
    inbox is on and has any), as one sentence; "" otherwise."""
    from comms.inbox_ui import published_topics

    topics = published_topics()
    if not topics:
        return ""
    parts = [f"{address} ({what.lower()})" for address, what in topics]
    return "You can also email the association by topic: " + "; ".join(parts) + "."


def how_to_pay() -> str:
    """One sentence, online first (owner 2026-12-04): the owner portal and
    autopay; never a check (the printed invitation's second page says how
    to pay by check while checks are accepted)."""
    from payments.services import autopay_on, online_payments_enabled

    if online_payments_enabled():
        from ledger.go_live import online_from

        return f"The quickest way to pay{online_from()} is online" + (
            ", where you can also set up autopay so it is paid automatically."
            if autopay_on()
            else "."
        )
    return "Your account page online shows how to pay."


def pdf_portal_address() -> str:
    """The portal's address as printed (no scheme, no "www.")."""
    from core.pdf import portal_address

    return portal_address()


def kind_for(person, lot) -> str:
    """The owner letter for an owner of record of ``lot`` (and for a sample
    with no person), the household letter for anyone else at the home."""
    from community.models import Ownership

    if person is None or lot is None:
        return OWNER
    with system_access("welcome letter: owner of record?"):
        owner = Ownership.objects.active().filter(person=person, lot=lot).exists()
    return OWNER if owner else HOUSEHOLD


def home_for(person):
    """(kind, lot) for the person's own home: their first active ownership by
    start date (the owner letter), else the first home where they are an
    active household member or tenant (the household letter), else
    (None, None). A view-only contact is not at the home."""
    from community.models import AccountContact, ContactKind, Ownership, open_account_q

    if person is None:
        return None, None
    with system_access("welcome letter: the person's own home"):
        own = (
            Ownership.objects.active()
            .filter(person=person)
            .select_related("lot")
            .order_by("start_date", "pk")
            .first()
        )
        if own is not None:
            return OWNER, own.lot
        contact = (
            AccountContact.objects.active()
            .filter(
                open_account_q(),
                person=person,
                kind__in=[ContactKind.AUTHORIZED, ContactKind.TENANT],
            )
            .select_related("account__lot")
            .order_by("start_date", "pk")
            .first()
        )
    if contact is not None:
        return HOUSEHOLD, contact.account.lot
    return None, None


def already_here(person, lot) -> bool:
    """Whether an owner of ``lot`` lived here before the portal opened: on the deed for
    ``ALREADY_HERE_DAYS`` or more, or, while the portal's first charge is still ahead,
    the home's first owner on record (their start date may be the day they were loaded)."""
    import datetime

    from django.utils import timezone

    from community.models import Ownership
    from ledger import go_live

    if person is None or lot is None:
        return False
    with system_access("welcome letter: already an owner?"):
        own = (
            Ownership.objects.active()
            .filter(person=person, lot=lot)
            .order_by("start_date", "pk")
            .first()
        )
        if own is None:
            return False
        if own.start_date <= timezone.localdate() - datetime.timedelta(days=ALREADY_HERE_DAYS):
            return True
        return (
            go_live.before_first_charge() is not None
            and not Ownership.objects.filter(lot=lot, start_date__lt=own.start_date).exists()
        )


def launch_or_owner() -> str:
    """The wording owners already here get: the launch letter, unless the board wrote
    only its own welcome letter (its words are never replaced by a default)."""
    if current(LAUNCH)[2] is None and current(OWNER)[2] is not None:
        return OWNER
    return LAUNCH


def invitation_kind(person, lot) -> str:
    """Which wording opens this person's invitation, printed or emailed."""
    kind = kind_for(person, lot)
    if kind == OWNER and already_here(person, lot):
        return launch_or_owner()
    return kind


def editor_anchor() -> str:
    """Where Letters and certificates has the wording most owners get now."""
    return "#welcome-letter-launch" if sample_kind() == LAUNCH else "#welcome-letter"


def sample_kind() -> str:
    """The wording most owners get now, for the roll-out page's preview: before the first
    charge the one for owners already here; otherwise what most owners still without a
    login get (``already_here``)."""
    import datetime

    from django.db.models import Count, Q
    from django.utils import timezone

    from community.models import Ownership
    from ledger import go_live

    if go_live.before_first_charge() is None:
        since = timezone.localdate() - datetime.timedelta(days=ALREADY_HERE_DAYS)
        with system_access("welcome letter: which wording most owners get"):
            waiting = (
                Ownership.objects.active()
                .filter(person__user__isnull=True)
                .aggregate(
                    long=Count("person", filter=Q(start_date__lte=since), distinct=True),
                    people=Count("person", distinct=True),
                )
            )
        # An owner of two homes gets one letter, by the older one (``home_for``).
        if waiting["long"] * 2 <= waiting["people"]:
            return OWNER
    return launch_or_owner()


def _place_signup(paras: list[str], signup: str, lead: str = SIGNUP_LEAD) -> list[str]:
    """The paragraphs with {signup} replaced by ``signup`` (a paragraph of its
    own), or, when ``signup`` is "", with it and its lead-in line left out.
    A wording without {signup} gets the sign-up paragraph before its last
    paragraph when ``signup`` is given. On paper (``CODE_ON_NEXT_PAGE``) a lead-in the
    board wrote is left out: it speaks of a button the paper doesn't have."""
    ours = (SIGNUP_LEAD, HOUSEHOLD_SIGNUP_LEAD)
    paper = signup == CODE_ON_NEXT_PAGE
    out: list[str] = []
    found = False
    for p in paras:
        if SIGNUP not in p:
            out.append(p)
            continue
        found = True
        rest = p.replace(SIGNUP, "").strip()
        if signup:
            if rest and not (paper and rest.endswith(":")):
                out.append(rest)
            elif paper and out and out[-1].rstrip().endswith(":") and out[-1] not in ours:
                out.pop()
            out.append(signup)
        elif rest and not rest.endswith(":"):
            out.append(rest)
        elif not rest and out and out[-1].rstrip().endswith(":"):
            out.pop()  # the lead-in ("You can now set up ... portal:")
    if signup and not found:
        at = len(out) - 1 if len(out) > 1 else len(out)
        out[at:at] = [lead, signup]
    return out


def rendered(
    person=None, lot=None, *, signup: str = "", kind: str | None = None, salutation: str = ""
) -> tuple[str, list[str]]:
    """(subject, paragraphs) for one person at one home, in the wording of
    their relationship to it (``kind_for``) unless ``kind`` is given (the
    board's samples). ``signup`` is the paragraph that takes {signup}'s
    place (the emailed invitation's marker); "" leaves it out. ``salutation``: who the
    letter greets, when it is for more than ``person`` (both owners of a home)."""
    kind = kind or kind_for(person, lot)
    subject, body, _row = current(kind)
    vals = values(person, lot)
    if salutation:
        vals["salutation"] = salutation
    raw = [p.strip() for p in body.split("\n\n") if p.strip()]
    lead = HOUSEHOLD_SIGNUP_LEAD if kind == HOUSEHOLD else SIGNUP_LEAD
    paras = [fill(p, vals) for p in _place_signup(raw, signup, lead)]
    paras = [p for p in paras if p]
    if vals["email_topics"] and "{email_topics}" not in body:
        # 0.70.0: owners are told the topic addresses (after the body).
        paras.append(vals["email_topics"])
    return fill(subject.replace(SIGNUP, "").strip(), vals), paras


def letter_paragraphs(
    person=None, lot=None, *, signup: str = "", kind=None, salutation: str = ""
) -> list:
    """The letter's body as house-style core.pdf paragraphs (no letterhead,
    address block or subject: ``letter_pdf_paragraphs`` adds those)."""
    from core import pdf

    _subject, paras = rendered(person, lot, signup=signup, kind=kind, salutation=salutation)
    return pdf.paragraphs([pdf.plain(p) for p in paras])


# The board's sample PDF shows where the emailed invitation's button goes.
PREVIEW_SIGNUP = '[In the emailed invitation, the "Activate your Account" button goes here.]'


def letter_pdf_paragraphs(
    *,
    names: str,
    address_lines,
    salutation: str,
    person=None,
    lot=None,
    signup: str = "",
    kind: str | None = None,
):
    """The whole letter in the house style (0.58.0): letterhead, the
    recipient at the envelope window, the date, the subject in bold, "Dear
    ...,", the paragraphs with space between them. The printed invitation adds
    its code box after these; the copy after a sale adds the closing."""
    from django.utils import timezone

    from core import pdf

    who = salutation if person is not None else ""
    subject, paras = rendered(person, lot, signup=signup, kind=kind, salutation=who)
    # The wording may open with its own "Dear {salutation}," (the default does).
    own_greeting = bool(paras) and paras[0].lower().startswith("dear ")
    return [
        *pdf.letter_opening(
            recipient=[pdf.plain(names), *[pdf.plain(x) for x in address_lines]],
            date=timezone.localdate(),
            subject=pdf.plain(subject),
            salutation="" if own_greeting else f"Dear {pdf.plain(salutation)},",
        ),
        *letter_paragraphs(person, lot, signup=signup, kind=kind, salutation=who),
    ]


def preview_pdf(actor, kind: str = OWNER) -> bytes:
    """A sample letter with made-up owner details, for the board to check
    before printing (``letters.manage``)."""
    from core import pdf
    from core.policy import require

    require(actor, "letters.manage")
    kind = _kind(kind)
    paras = letter_pdf_paragraphs(
        names="Pat & Sam Example",
        address_lines=["1 Example Lane", "Example Town, PA 00000"],
        salutation="Pat Example",
        signup=PREVIEW_SIGNUP,
        kind=kind,
    )
    # Just the letter page: a printed invitation adds its "Getting started"
    # page (activation code, payments) after it.
    paras += pdf.letter_closing()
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
        body="\n\n".join(
            paras
            if paras and paras[0].lower().startswith("dear ")
            else [f"Dear {person.display_name},", *paras]
        ),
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
    from community.services import postal_address
    from core import pdf

    address, _source = postal_address(person, lot)
    lines = [x for x in (address or lot.street_address).splitlines() if x.strip()]
    # Emailed as an attachment, never mailed: plain (D180).
    with pdf.default_layout(pdf.PLAIN):
        paras = letter_pdf_paragraphs(
            names=person.display_name,
            address_lines=lines,
            salutation=person.display_name,
            person=person,
            lot=lot,
        )
    # Emailed as an attachment, never mailed: no prefer-email box (core.pdf).
    box = pdf.prefer_email_box("welcome_after_sale")
    return pdf.render([*paras, *pdf.letter_closing(), *box], title="Welcome letter")
