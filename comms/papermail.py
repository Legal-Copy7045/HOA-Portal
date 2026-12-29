"""Paper mail: mail merge for letters, envelopes and labels (D55).

Owners on the deed who have not agreed to official notices by email (D44)
get them on paper. This module prepares a mailing (who gets a letter, the
wording with its {placeholders}), prints it on demand as one PDF of letters
laid out for a #10 window envelope, a PDF of #10 envelopes or a sheet of
Avery 5160-style labels, and records that it was mailed. Nothing is stored
but the append-only ``Mailing`` record: the PDFs are made again from it
whenever they are downloaded, and never saved.

Board and manager only (``mail.print``): preparing and printing is data
entry; who gets paper follows each owner's own choice. Audit events carry
counts only, never names or addresses; nothing here is logged.

The optional USPS Intelligent Mail barcode (core/imb.py) goes in the
address block of window letters and envelopes once a Mailer ID is entered on
Paper mail settings; each letter gets a serial number, kept with the ZIP
routing in an append-only ``MailPiece`` so a delivery scan can be matched to
the home. Labels never carry it: the barcode (about 2.9 inches) is longer
than a 2-5/8 inch label.
"""

from __future__ import annotations

import datetime
import re
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from comms.models import (
    CaseLetterCopy,
    ImbSerial,
    Mailing,
    MailingAudience,
    MailingEvent,
    MailingEventKind,
    MailingKind,
    MailPiece,
    PaperMailSettings,
    ProviderMailing,
    WindowStyle,
)
from core import imb, pdf
from core.locks import lock
from core.policy import SYSTEM, require
from core.scoping import system_access


class PaperMailError(ValueError):
    """A mailing that cannot be prepared, printed or recorded as asked."""


PLACEHOLDERS = {
    "owner_names": "Everyone named on this letter, e.g. Pat Example & Sam Example",
    "salutation": 'The same names for "Dear ...:" (the letter adds that line itself)',
    "address": "The home's address, then its lot number in brackets",
    "mailing_address": "Where this letter goes, on one line",
    "account_number": "The home's current account number",
    "date": "The letter's date",
    "association": "The association's legal name",
    "contact": "The contact line from Letters and certificates",
}
MEETING_PLACEHOLDERS = {
    "meeting_title": "The meeting's title",
    "meeting_kind": "Board meeting, annual meeting, ...",
    "meeting_when": "Day, date and time",
    "meeting_where": "The place and the join link, as in the notice email",
    "join_link": "The portal's join page for online meetings (blank if in person only)",
    "meeting_agenda": "The items on the agenda, as owners see them",
    "agenda_link": "The meeting's page online (people sign in to see it)",
}
BUDGET_PLACEHOLDERS = {
    "budget": "The budget's name, e.g. FY2027 budget",
    "budget_income": "Total income",
    "budget_expense": "Total expenses",
    "monthly_amount": "The monthly charge and its citation",
    "adopted_on": "The date the board adopted it",
    "budget_link": "Budget and money, online",
}
TEMPLATE_PLACEHOLDERS = {
    "amount": "The amount past due on this home's current account",
    "days": "The notice period, in words and figures",
}

_TOKEN = re.compile(r"\{([a-z_]+)\}")
# shared_values key: what each letter of the mailing carries after it, in the
# same envelope (owner 2026-12-02: the previous owners' settlement statement).
ENCLOSURE = "enclosure"
# shared_values key: a prepared letter whose wording goes certified and
# regular mail (a former owner's final notice, owner 2026-12-02).
CERTIFIED = "certified"
# A document sent by mail (0.71.0, comms/document_send.py): ids only, the
# document printed as the letter; and whether a certified copy asks for a
# return receipt.
DOCUMENT = "document"
RECEIPT = "return_receipt"
# An uploaded PDF that goes behind each letter (D-MAIL-ATTACH): its id only
# (``documents.mail_attachments``).
ATTACHMENT = "attachment"
LABELS_PER_SHEET = 30
MAX_BODY = 8000

# --- Settings -------------------------------------------------------------------------

_LIMITS = {
    "address_left_in": (Decimal("0.25"), Decimal("4.50")),
    "address_top_in": (Decimal("0.50"), Decimal("5.00")),
    "return_left_in": (Decimal("0.25"), Decimal("4.50")),
    "return_top_in": (Decimal("0.25"), Decimal("3.00")),
    "envelope_shift_x_in": (Decimal("-0.50"), Decimal("0.50")),
    "envelope_shift_y_in": (Decimal("-0.50"), Decimal("0.50")),
    "label_shift_x_in": (Decimal("-0.25"), Decimal("0.25")),
    "label_shift_y_in": (Decimal("-0.25"), Decimal("0.25")),
}
# A few Service Type IDs (USPS table effective 2023-11-30). Which one fits
# the association's mailing is for USPS to confirm; the portal only offers.
SERVICE_TYPES = (
    (
        "310",
        "310: First-Class, basic, with Informed Visibility tracking "
        "(recommended; confirm with USPS)",
    ),
    ("300", "300: First-Class, basic, no tracking"),
    ("040", "040: older First-Class basic code; use only if USPS tells you to"),
)
STID_URL = "https://postalpro.usps.com/mailing/service-type-identifiers"


def settings() -> PaperMailSettings:
    return PaperMailSettings.get()


def _lines_said(lines: dict) -> str:
    """Type of mailing and expense line number, for the audit log."""
    return " ".join(f"{kind}:{pk}" for kind, pk in sorted(lines.items()))


def save_settings(*, actor, request=None, **values) -> PaperMailSettings:
    """Window style and positions (inches), duplex, and the Intelligent
    Mail barcode settings. Audited without values."""
    require(actor, "mail.print")
    problems = []
    with transaction.atomic():
        current = PaperMailSettings.objects.select_for_update().get(pk=settings().pk)
        if "window" in values:
            if values["window"] not in WindowStyle.values:
                problems.append("Choose the type of window envelope.")
            else:
                current.window = values["window"]
        for field, (low, high) in _LIMITS.items():
            if field not in values:
                continue
            try:
                value = Decimal(str(values[field]).strip()).quantize(Decimal("0.01"))
            except Exception:
                problems.append(f"Enter a number of inches for {field.replace('_', ' ')}.")
                continue
            if not low <= value <= high:
                problems.append(
                    f"{field.replace('_in', '').replace('_', ' ').capitalize()} must be "
                    f"between {low} and {high} inches."
                )
                continue
            setattr(current, field, value)
        lines_changed = values.get("expense_lines", current.expense_lines) != current.expense_lines
        if lines_changed:
            current.expense_lines = values["expense_lines"]
        if "duplex" in values:
            current.duplex = bool(values["duplex"])
        if "mailer_id" in values:
            mid = (values["mailer_id"] or "").strip()
            if mid and not re.fullmatch(r"[0-9]{6}|[0-9]{9}", mid):
                problems.append("A USPS Mailer ID is 6 or 9 digits.")
            else:
                current.mailer_id = mid
        if "barcode_id" in values:
            bid = (values["barcode_id"] or "").strip()
            if not re.fullmatch(r"[0-9][0-4]", bid):
                problems.append("The Barcode ID is 2 digits; the second is 0 to 4.")
            else:
                current.barcode_id = bid
        if "service_type" in values:
            stid = (values["service_type"] or "").strip()
            if not re.fullmatch(r"[0-9]{3}", stid):
                problems.append("The Service Type ID is 3 digits.")
            else:
                current.service_type = stid
        if "imb_enabled" in values:
            current.imb_enabled = bool(values["imb_enabled"])
        if current.imb_enabled and len(current.mailer_id) not in (6, 9):
            problems.append("Enter your USPS Mailer ID before switching the barcode on.")
        if problems:
            raise PaperMailError(" ".join(problems))
        current.updated_by = actor if getattr(actor, "pk", None) else None
        current.save()
        record_event(
            "mailing.settings_changed",
            actor=actor,
            request=request,
            target=current,
            metadata={
                "window": current.window,
                "barcode": current.barcode_on,
                **({"expense_lines": _lines_said(current.expense_lines)} if lines_changed else {}),
            },
        )
    return current


# --- Recipients -----------------------------------------------------------------------


def who_gets_paper(*, everyone: bool = False, lot_id: int | None = None) -> list[dict]:
    """Letter groups now: one per home and postal address (community
    service). Internal: views check ``mail.print`` first."""
    from community.services import paper_mail_groups

    return paper_mail_groups(everyone=everyone, lot_id=lot_id)


def counts(groups: list[dict]) -> dict[str, int]:
    return {
        "letters": len(groups),
        "homes": len({g["lot"].pk for g in groups}),
        "owners": sum(len(g["people"]) for g in groups),
        "no_address": sum(1 for g in groups if not g["address"]),
    }


# --- Wording --------------------------------------------------------------------------


def fill(text: str, values: dict[str, str]) -> str:
    """Replace known {placeholders} by plain substitution (never
    str.format); anything else is left as written."""
    return _TOKEN.sub(lambda m: values.get(m.group(1), m.group(0)), text or "")


def _long(d: datetime.date) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _names_and(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _profile():
    from community.models import CommunityProfile

    return CommunityProfile.get()


def printed_names(letter: dict) -> str:
    """Who the letter is to, as the PDF fonts can print it."""
    if pdf.readable_name(letter["owner_names"]) == letter["owner_names"]:
        return letter["owner_names"]
    return _names_and([pdf.readable_name(n) for n in letter["names"]])


def letter_values(letter: dict, mailing: Mailing, profile=None) -> dict[str, str]:
    profile = profile or _profile()
    values = dict(mailing.shared_values or {})
    values.pop(ENCLOSURE, None)  # what is printed after the letter, not a placeholder
    values.pop(CERTIFIED, None)
    values.pop(DOCUMENT, None)
    values.pop(RECEIPT, None)
    values.pop(ATTACHMENT, None)
    values.pop("paper_fee", None)  # the statement fee kept on the batch, not a placeholder
    values.update(
        {
            "owner_names": printed_names(letter),
            "salutation": _names_and([pdf.readable_name(n, "Owner") for n in letter["names"]]),
            "address": letter["lot"].legal_label,
            "mailing_address": ", ".join(
                " ".join(line.split()) for line in letter["address"].splitlines() if line.strip()
            ),
            "account_number": letter.get("account_number", ""),
            "date": _long(mailing.letter_date),
            "association": profile.legal_name,
            "contact": pdf.letter_contact(profile),
        }
    )
    if mailing.kind == MailingKind.TEMPLATE:
        from comms.paper_statements import letter_account
        from ledger.services import paper_letter_values

        # The account the letter was prepared about, not the one open today: a
        # sale before printing never puts the buyer's balance on it.
        values.update(paper_letter_values(letter["lot"], account=letter_account(mailing, letter)))
    return {k: str(v) for k, v in values.items()}


def source_defaults(*, meeting=None, budget=None, stage: str = "", template: str = "") -> dict:
    """Prefill for a new mailing: kind, subject, body, the shared values and
    which source it came from. Meetings and budgets come through their own
    services; the caller fetched them through their scoping."""
    if meeting is not None:
        from governance.services import GovernanceError, meeting_notice_values

        try:
            found = meeting_notice_values(meeting)
        except GovernanceError as exc:
            raise PaperMailError(str(exc)) from exc
        return {"kind": MailingKind.MEETING, "meeting_id": meeting.pk, **found}
    if budget is not None:
        from ledger.services import LedgerError, budget_notice_values

        try:
            found = budget_notice_values(budget, stage)
        except LedgerError as exc:
            raise PaperMailError(str(exc)) from exc
        return {"kind": MailingKind.BUDGET, "budget_id": budget.pk, "budget_stage": stage, **found}
    if template:
        from ledger.services import LedgerError, paper_letter_template

        try:
            found = paper_letter_template(template)
        except LedgerError as exc:
            raise PaperMailError(str(exc)) from exc
        return {"kind": MailingKind.TEMPLATE, "template_kind": template, "values": {}, **found}
    return {"kind": MailingKind.LETTER, "values": {}, "subject": "", "body": ""}


def _no_live_mailing(**source) -> bool:
    """No mailing of this source that is open or was mailed (one marked not
    sent may be prepared again)."""
    with system_access("legacy notices"):
        discarded = MailingEvent.objects.filter(kind=MailingEventKind.DISCARDED).values(
            "mailing_id"
        )
        return not Mailing.objects.filter(**source).exclude(pk__in=discarded).exists()


def _on_the_layer(kind: str, source_id: int) -> bool:
    from comms.models import OwnerCommunication

    with system_access("legacy notices"):
        return OwnerCommunication.objects.filter(kind=kind, source_id=source_id).exists()


def legacy_meetings(meetings) -> list:
    """Of ``meetings`` (fetched through the caller's scoping), those whose
    owner notice went out before 0.83.0 (sent, not an owner communication)
    and whose paper notice is still to prepare: the only ones Paper mail
    still offers by hand (owner 2026-12-07: the hand-run option disappears
    once no such notice waits)."""
    return [
        m
        for m in meetings
        if m.notice_sent_at is not None
        and not _on_the_layer("meeting", m.pk)
        and _no_live_mailing(meeting_id=m.pk)
    ]


def legacy_budget_notices(budgets) -> list[tuple]:
    """(budget, stage) pairs whose owner notice went out before 0.83.0 and
    whose paper notice is still to prepare (see :func:`legacy_meetings`)."""
    out = []
    for budget in budgets:
        for stage, sent in (
            ("proposed", budget.proposed_notice_sent_at),
            ("adopted", budget.adopted_notice_sent_at),
        ):
            if (
                sent is not None
                and not _on_the_layer(f"budget_{stage}", budget.pk)
                and _no_live_mailing(budget_id=budget.pk, budget_stage=stage)
            ):
                out.append((budget, stage))
    return out


def placeholders_for(kind: str) -> dict[str, str]:
    extra = {
        MailingKind.MEETING: MEETING_PLACEHOLDERS,
        MailingKind.BUDGET: BUDGET_PLACEHOLDERS,
        MailingKind.TEMPLATE: TEMPLATE_PLACEHOLDERS,
    }.get(kind, {})
    return {**PLACEHOLDERS, **extra}


# --- Creating and recording -----------------------------------------------------------


def as_kept(subject: str, body: str) -> tuple[str, str]:
    from community.terms import term_text

    subject = " ".join((subject or "").split())[:200]
    body = (body or "").replace("\r\n", "\n").strip()
    if not subject:
        raise PaperMailError("Enter a subject.")
    if not body:
        raise PaperMailError("Write the letter.")
    if len(body) > MAX_BODY:
        raise PaperMailError(f"The letter is too long (at most {MAX_BODY} characters).")
    return term_text(subject), term_text(body)


def preview(
    *,
    actor,
    defaults: dict,
    subject: str,
    body: str,
    everyone: bool,
    lot_id: int | None,
    attachment=None,
) -> dict:
    """The groups this would go to and the first letter, filled in, as text
    (nothing is recorded). Board and manager."""
    require(actor, "mail.print")
    subject, body = as_kept(subject, body)
    groups = who_gets_paper(everyone=everyone, lot_id=lot_id)
    draft = _unsaved(defaults, subject, body, everyone, lot_id, groups, attachment=attachment)
    first = None
    if groups:
        from community.services import paper_mail_letters

        letters = paper_mail_letters(draft.groups[:1])
        if letters:
            first = rendered_text(draft, letters[0])
    return {"groups": groups, "counts": counts(groups), "first": first}


def refuse_unaddressed(groups) -> None:
    """Owner 2026-12-07: never print or mail a letter with no address: a home
    still being built has no street address yet, and if its owner has no
    mailing address of their own there is nowhere to send it."""
    missing = [g["lot"].label for g in groups if not (g.get("address") or "").strip()]
    if missing:
        raise PaperMailError(
            f"No address to mail to for {', '.join(missing[:5])}"
            + (f" and {len(missing) - 5} more" if len(missing) > 5 else "")
            + ": the home has no street address yet and its owner has no mailing address. "
            "Add the owner's mailing address on their page (or the home's address) first."
        )


def refuse_unknown_placeholders(mailing: Mailing) -> None:
    """A placeholder the portal can't fill would print as it was typed, braces
    and all (#690): the writer corrects it first."""
    used = set(_TOKEN.findall(f"{mailing.subject}\n{mailing.body}"))
    if not used:
        return
    from community.services import paper_mail_letters

    letters = paper_mail_letters(mailing.groups[:1])
    unknown = sorted(used - set(letter_values(letters[0], mailing))) if letters else []
    if unknown:
        many = len(unknown) != 1
        raise PaperMailError(
            f"{', '.join('{' + u + '}' for u in unknown)} "
            f"{'are not placeholders' if many else 'is not a placeholder'} this letter can "
            f"fill in, so {'they' if many else 'it'} would print as typed. Correct the spelling "
            "or write the words instead."
        )


def preview_pdf(
    *,
    actor,
    defaults: dict,
    subject: str,
    body: str,
    everyone: bool,
    lot_id: int | None,
    groups: list[dict] | None = None,
    attachment=None,
) -> tuple[bytes, int]:
    """(PDF, pages) of the letters as they would print, for review before the
    mailing is prepared (owner 2026-11-30): nothing is recorded, no barcodes
    are given out. Board and manager. ``groups`` names the letters instead,
    as for :func:`create_mailing`."""
    require(actor, "mail.print")
    subject, body = as_kept(subject, body)
    if groups is None:
        groups = who_gets_paper(everyone=everyone, lot_id=lot_id)
    if not groups:
        raise PaperMailError("Nobody to write to: no owner here gets paper.")
    refuse_unaddressed(groups)
    draft = _unsaved(defaults, subject, body, everyone, lot_id, groups, attachment=attachment)
    conf, profile = settings(), _profile()
    parts: list = []
    total = 0
    if attachment is not None:
        each = [_letter_pages(draft, letter, conf, profile, None) for letter in _letters(draft)]
        return _attached(draft, each, duplex=False)
    for letter in _letters(draft):
        own = _letter_pages(draft, letter, conf, profile, None)
        parts.append(("placed", own))
        total += len(own)
        # What goes with each letter (a delinquency notice's statement).
        extra = letter_enclosure(draft, letter)
        if extra is not None:
            parts.append(extra)
            total += pdf.part_pages(extra)
    if not parts:
        parts = [("placed", [[]])]
    return pdf.render_parts(parts, title="Paper mail preview"), max(total, 1)


def _unsaved(
    defaults,
    subject,
    body,
    everyone,
    lot_id,
    groups,
    enclosure=None,
    certified=False,
    document=None,
    receipt=None,
    attachment=None,
) -> Mailing:
    from community.notices import CONSENT_VERSION

    shared = dict(defaults.get("values") or {})
    if enclosure:
        shared[ENCLOSURE] = dict(enclosure)
    if certified:
        shared[CERTIFIED] = True
        if receipt is not None:
            shared[RECEIPT] = bool(receipt)
    if document:
        shared[DOCUMENT] = {"kind": str(document["kind"]), "key": str(document["key"])}
        # Which copy it was made for (a resale certificate's number, 0.107.0).
        if isinstance(document.get("revision"), int):
            shared[DOCUMENT]["revision"] = document["revision"]
    if attachment is not None:
        from documents import mail_attachments

        if enclosure or document or not takes_attachment(defaults["kind"]):
            raise PaperMailError("An attachment can't go with this mailing.")
        shared[ATTACHMENT] = attachment.pk
        body = f"{body}\n\n{mail_attachments.line(attachment)}"
    return Mailing(
        kind=defaults["kind"],
        subject=subject,
        body=body,
        audience=MailingAudience.ALL if everyone else MailingAudience.PAPER,
        only_lot_id=lot_id,
        meeting_id=defaults.get("meeting_id"),
        budget_id=defaults.get("budget_id"),
        budget_stage=defaults.get("budget_stage", ""),
        template_kind=defaults.get("template_kind", ""),
        shared_values=shared,
        groups=[
            {
                "lot": g["lot"].pk,
                "people": list(g["people"]),
                # A forwarding address typed for this letter (the previous
                # owners' notice, BUG-001) is kept with it: printing never
                # falls back to the home they sold.
                **({"address": g["address"]} if g.get("fixed") else {}),
                **_about_account(defaults["kind"], g),
            }
            for g in groups
        ],
        homes_count=len({g["lot"].pk for g in groups}),
        letters_count=len(groups),
        consent_version=CONSENT_VERSION,
        letter_date=timezone.localdate(),
    )


def _about_account(kind: str, group: dict) -> dict:
    """A delinquency letter keeps the account it is about: its amount, its
    account number and the statement it says is attached all follow it."""
    if kind != MailingKind.TEMPLATE:
        return {}
    from ledger.accounts import current_account_id

    account = group.get("account") or current_account_id(group["lot"].pk)
    return {"account": int(account)} if account else {}


def create_mailing(
    *,
    actor,
    defaults: dict,
    subject: str,
    body: str,
    everyone: bool = False,
    lot_id: int | None = None,
    request=None,
    groups: list[dict] | None = None,
    enclosure: dict | None = None,
    certified: bool = False,
    document: dict | None = None,
    receipt: bool | None = None,
    by_portal: bool = False,
    attachment=None,
) -> Mailing:
    """Record a mailing (append-only) with who it goes to as of now. ``by_portal``: the
    portal makes it by itself in ``actor``'s name, and the audit log says so (#590).
    ``groups`` (lot, people, names, address, as ``who_gets_paper`` returns
    them) names the letters instead, for people who are no longer owners on
    the deed (the notice to the previous owners after a transfer).
    ``enclosure``: ids (never text) of a document printed after each letter
    in the same envelope, made again whenever the letters print
    (``community.services.mailing_enclosure``). ``document``: the ids of a
    document printed as the letter itself (comms/document_send.py);
    ``receipt``: whether a certified copy asks for a return receipt.
    ``attachment``: an uploaded PDF behind every letter, which names it
    (``documents.mail_attachments``, D-MAIL-ATTACH)."""
    require(actor, "mail.print")
    subject, body = as_kept(subject, body)
    if groups is None:
        groups = who_gets_paper(everyone=everyone, lot_id=lot_id)
    if not groups:
        raise PaperMailError("Nobody to write to: no owner here gets paper.")
    refuse_unaddressed(groups)
    mailing = _unsaved(
        defaults,
        subject,
        body,
        everyone,
        lot_id,
        groups,
        enclosure,
        certified,
        document,
        receipt,
        attachment,
    )
    if actor is not SYSTEM and not by_portal and not document:
        refuse_unknown_placeholders(mailing)
    mailing.created_by = None if actor is SYSTEM else actor
    with transaction.atomic():
        mailing.save()
        record_event(
            "mailing.created",
            actor=None if actor is SYSTEM or by_portal else actor,
            request=request,
            target=mailing,
            metadata={
                "kind": mailing.kind,
                "audience": mailing.audience,
                "letters": mailing.letters_count,
                "homes": mailing.homes_count,
                "consent_version": mailing.consent_version,
                **({"enclosure": True} if enclosure else {}),
                **({"attachment_id": attachment.pk} if attachment is not None else {}),
                **({"document": str(document["kind"])} if document else {}),
                **({"certified": True} if certified else {}),
                **({"in_name_of": actor.pk} if by_portal and actor is not SYSTEM else {}),
            },
        )
    return mailing


CASE_ACCOUNT_CLOSED = (
    "The home was sold since this case was opened: it is about the previous owner's account, "
    "so its letter cannot go to today's owners. Write to the previous owner from Former owners "
    "still owing."
)


def case_account_closed(case) -> bool:
    """The case is about an account that is not the home's open one. A sale recorded
    after the case was opened counts whatever date it carries: until it was recorded,
    the case could only be about the sellers. A sale still ahead, or one that fell
    through, leaves the case with today's owners. A case that kept its account
    (0.169) says it itself; the dates are for those from before."""
    from community.models import Account
    from ledger.accounts import case_account_id, current_account_id

    if case_account_id(case) != current_account_id(case.lot_id):
        return True
    if case.account_id is not None:
        return False
    with system_access("collection case: sold since"):
        return (
            Account.objects.filter(
                lot_id=case.lot_id,
                closed_on__gt=F("opened_on"),
                closed_on__lte=timezone.localdate(),
                closed_recorded_at__gte=case.opened_at,
            )
        ).exists()


def case_costs_misplaced(case) -> bool:
    """A cost of the case would go to later owners although it is about the
    sellers: their sale was recorded after the case, with a date before it. Never
    for a case that kept its account: the cost goes there."""
    from community.models import Account
    from ledger.accounts import case_account_id, current_account_id

    if case.account_id is not None:
        return False
    if case_account_id(case) is None and current_account_id(case.lot_id) is not None:
        return True  # nobody's day: the entry would go to today's account
    with system_access("collection case: sold since"):
        return Account.objects.filter(
            lot_id=case.lot_id,
            closed_on__gt=F("opened_on"),
            closed_on__lte=timezone.localdate(case.opened_at),
            closed_recorded_at__gte=case.opened_at,
        ).exists()


def case_copy_state(letter) -> str:
    """What became of the paper copies of this case letter so far, as
    ``document_send.mailings_state`` says it: "sent", "sending", "waiting" or ""."""
    from comms.document_send import mailings_state

    with system_access("collection letter: its paper copies"):
        return mailings_state(Mailing.objects.filter(pk__in=_copy_ids(letter)))


def _copy_ids(letter):
    return CaseLetterCopy.objects.filter(letter=letter).values("mailing_id")


def prepare_case_copy(letter, *, actor, request=None, again: bool = True) -> Mailing:
    """A paper copy of one collection-case letter (WT-006): a mailing for that
    home only, to every owner on the deed (delinquency notices are not a
    consent choice), with the case letter's wording. The caller fetched the
    letter through its scoping and checked ``collections.manage``. ``again``:
    a second copy is meant; False refuses one that has a copy already."""
    require(actor, "mail.print")
    case = letter.case
    if case.state in ("closed", "referred"):
        raise PaperMailError("This case is closed or referred.")
    if case_account_closed(case):
        # Its letter goes to the owners of today, about their own account.
        raise PaperMailError(CASE_ACCOUNT_CLOSED)
    from ledger import collection_holds

    if held := collection_holds.refusal(case.lot_id):
        raise PaperMailError(held)
    defaults = source_defaults(template=letter.kind)
    with transaction.atomic():
        lock(CaseLetterCopy, letter.pk)  # one press at a time per letter (#689)
        if not again and case_copy_state(letter):
            raise PaperMailError(
                "A paper copy of this letter was already prepared or mailed. This page now shows "
                "that: prepare another only if a second copy is meant."
            )
        mailing = create_mailing(
            actor=actor,
            defaults=defaults,
            subject=defaults["subject"],
            body=defaults["body"],
            everyone=True,
            lot_id=case.lot_id,
            request=request,
        )
        # Which case letter this copy carries (D155: its mailing cost
        # can then follow the case).
        CaseLetterCopy.objects.create(letter=letter, mailing=mailing)
    return mailing


def closing_event(mailing: Mailing) -> MailingEvent | None:
    with system_access("mailing status"):
        return MailingEvent.objects.filter(mailing=mailing).first()


def _mailed_moment(mailed_on: datetime.date) -> datetime.datetime:
    """When a letter mailed on ``mailed_on`` counts as sent: now when that is
    today, else noon that day (a date entered after the fact)."""
    if mailed_on >= timezone.localdate():
        return timezone.now()
    return timezone.make_aware(datetime.datetime.combine(mailed_on, datetime.time(12)))


def record_mailed(
    mailing: Mailing,
    *,
    actor,
    mailed_on: datetime.date | None = None,
    discard=False,
    request=None,
    by_service: bool = False,
    by_combined: Mailing | None = None,
    sender=None,
) -> MailingEvent:
    """Mailed on a date (not in the future), or not sent: once, append-only.
    A mailing sent through the print-and-mail service is closed by the
    service's own record (``by_service``), never by hand: DocuPost letters are
    still on their way to being accepted when the person clicks Send. A
    mailing carried by a combined mailing (D-COMBINE) is closed with it
    (``by_combined``), never alone. ``sender``: who clicked Send, kept on the
    record when the portal (SYSTEM) closes it after they left their role."""
    from comms import combine

    require(actor, "mail.print")
    if by_combined is None:
        combine.refuse_if_carried(mailing, error=PaperMailError)
        if not by_service:
            # Marking starts what follows a letter (a neighbor's days to answer), so it
            # follows the send's own-matter rule; a combined mailing, each of its parts'.
            from comms import print_mail

            print_mail.refuse_own(
                mailing, actor=actor, request=request, action="mark_mailed", error=PaperMailError
            )
    if not by_service:
        from comms import print_mail

        with system_access("service mailing"):
            sent = ProviderMailing.objects.filter(mailing=mailing).exists()
        if sent and not print_mail.none_sent(mailing):
            raise PaperMailError(
                "This mailing was sent through the print-and-mail service; it is marked when "
                "the service reports it."
            )
        if discard:
            from comms import service_send

            words = service_send.to_check_words(mailing)
            if words:  # it may still be mailed
                raise PaperMailError(words)
    if not discard:
        if mailed_on is None:
            raise PaperMailError("Enter the date it was mailed.")
        if mailed_on > timezone.localdate():
            raise PaperMailError("The mailing date cannot be in the future.")
        if mailed_on < timezone.localdate(mailing.created_at) - datetime.timedelta(days=1):
            raise PaperMailError("The mailing date is before the mailing was prepared.")
    try:
        with transaction.atomic():
            event = MailingEvent.objects.create(
                mailing=mailing,
                kind=MailingEventKind.DISCARDED if discard else MailingEventKind.MAILED,
                mailed_on=None if discard else mailed_on,
                # None: sent by the portal under a standing approval (D-STATEMENT-AUTO).
                recorded_by=sender or (None if actor is SYSTEM else actor),
                combined=by_combined,
            )
            record_event(
                "mailing.mailed",
                actor=None if actor is SYSTEM else actor,
                request=request,
                target=mailing,
                metadata={
                    "kind": event.kind,
                    "letters": mailing.letters_count,
                    "homes": mailing.homes_count,
                    **({"combined": by_combined.pk} if by_combined is not None else {}),
                },
            )
            if not discard:
                from comms import document_send

                # 0.88.0 review (C-N1): a document's step for "it went out"
                # (the ARC neighbor form: those homes are asked from now).
                document_send.mailing_mailed(
                    mailing,
                    _mailed_moment(mailed_on),
                    by=None
                    if by_service or not getattr(actor, "is_authenticated", False)
                    else actor,
                    sender=next(
                        (u for u in (sender, actor) if getattr(u, "is_authenticated", False)), None
                    ),
                )
            if combine.is_combined(mailing):
                combine.close_parts(
                    mailing,
                    event,
                    actor=actor,
                    request=request,
                    by_service=by_service,
                    sender=sender,
                )
            if not discard:
                # D-PAPERFEE (owner 2026-12-17): the board's fee on each
                # letter of an optional document, once it is really mailed.
                from comms import paper_fee

                paper_fee.on_mailed(mailing, mailed_on, request=request)
    except IntegrityError as exc:
        raise PaperMailError("This mailing is already marked.") from exc
    return event


def meeting_status(meeting) -> dict:
    """For the meeting page (board and manager): the latest paper notice
    mailing for this meeting and when it was mailed, counts only."""
    with system_access("meeting paper notices"):
        mailings = list(Mailing.objects.filter(meeting_id=meeting.pk).order_by("-created_at"))
        events = {
            e.mailing_id: e
            for e in MailingEvent.objects.filter(mailing__in=[m.pk for m in mailings])
        }
    mailed = [(m, events[m.pk]) for m in mailings if m.pk in events and events[m.pk].mailed_on]
    open_ = [m for m in mailings if m.pk not in events]
    sorted_count = None
    if mailed:
        from comms import usps_tracking

        if usps_tracking.feature_on():
            sorted_count = usps_tracking.sorted_count(mailed[0][0])
    return {
        "paper_mailed": mailed[0] if mailed else None,
        "paper_open": open_[0] if open_ else None,
        # USPS tracking (D60): letters sorted for delivery, None when off.
        "paper_sorted": sorted_count,
    }


def open_mailings() -> list[Mailing]:
    """Mailings not yet marked mailed or not sent (for My items); a mailing
    in an open combined mailing is listed as that one (D-COMBINE)."""
    from comms import combine

    with system_access("open mailings"):
        carried = combine.in_open_combined()
        closed = MailingEvent.objects.values("mailing_id")
        return list(
            Mailing.objects.exclude(pk__in=closed).exclude(pk__in=carried).order_by("created_at")
        )


def meeting_titles(ids) -> dict[int, str]:
    from governance.models import Meeting

    return dict(Meeting.objects.filter(pk__in=list(ids)).values_list("pk", "title"))


# --- Intelligent Mail barcode ---------------------------------------------------------


def _pieces(mailing: Mailing, letters: list[dict]) -> dict[int, str]:
    """{group index: bars} for this mailing's letters, when the barcode is
    on. Serial numbers are taken once per letter (locked counter), recorded
    as append-only MailPiece rows and reused when the mailing is reprinted."""
    conf = settings()
    with system_access("mail pieces"):
        existing = list(MailPiece.objects.filter(mailing=mailing))
    if not existing and not conf.barcode_on:
        return {}
    if not existing:
        mid = conf.mailer_id
        width = 9 if len(mid) == 6 else 6
        with transaction.atomic():
            ImbSerial.objects.get_or_create(mailer_id=mid)
            counter = ImbSerial.objects.select_for_update().get(mailer_id=mid)
            with system_access("mail pieces"):
                existing = list(MailPiece.objects.filter(mailing=mailing))
                if not existing:
                    first = counter.next_serial
                    if first + len(letters) > 10**width:
                        raise PaperMailError(
                            "This Mailer ID has used all its serial numbers. Ask USPS for help."
                        )
                    rows = []
                    for n, letter in enumerate(letters):
                        routing = imb.routing_from_address(letter["address"].splitlines())
                        rows.append(
                            MailPiece(
                                mailing=mailing,
                                group=letter["index"],
                                lot_id=letter["lot"].pk,
                                mailer_id=mid,
                                serial=first + n,
                                tracking=imb.tracking_code(
                                    conf.barcode_id, conf.service_type, mid, first + n
                                ),
                                routing=routing,
                            )
                        )
                    MailPiece.objects.bulk_create(rows)
                    counter.next_serial = first + len(letters)
                    counter.save(update_fields=["next_serial"])
                    existing = rows
    return {p.group: imb.encode(p.tracking, p.routing) for p in existing}


# --- Layout ---------------------------------------------------------------------------

W, H = pdf.PAGE_W, pdf.PAGE_H
IN = pdf.INCH
ADDRESS_SIZE, ADDRESS_LEAD = 10.5, 12.5
# Compact house style (D180): the body at the house size, 3/4 inch sides.
BODY_SIZE, BODY_LEAD = pdf.SIZE, pdf.LEADING
MARGIN = pdf.HOUSE_MARGIN
WINDOW_W = 3.9 * IN  # the text width inside a 4.5 inch window, with room


def _mailed_at(mailing: Mailing) -> datetime.datetime | None:
    """When its letters were mailed, or handed to a print-and-mail service: who
    they were to does not change after."""
    event = closing_event(mailing) if mailing.pk else None
    if event is None or event.mailed_on is None:
        return None
    end = timezone.make_aware(datetime.datetime.combine(event.mailed_on, datetime.time.max))
    from comms import print_mail

    with system_access("mailing status"):
        handed = ProviderMailing.objects.filter(mailing=mailing).values_list("sent_at", flat=True)
        if handed and print_mail.none_sent(mailing):
            handed = []  # the service mailed none: a person did, on ``mailed_on``
        return min(event.recorded_at, end, *handed)


def _letters(mailing: Mailing) -> list[dict]:
    from community.services import paper_mail_letters

    letters = paper_mail_letters(mailing.groups, at=_mailed_at(mailing))
    for i, letter in enumerate(letters):
        letter.setdefault("index", i)
    return letters


def _address_lines(letter: dict, width: float, size: float, max_lines: int) -> list[str]:
    names = pdf.wrap_text(printed_names(letter), size, width)[:2]
    address = [
        pdf.fit_text(line, size, width) for line in letter["address"].splitlines() if line.strip()
    ]
    return (names + address)[:max_lines]


def _return_lines(profile) -> list[str]:
    """The association's return address: Letters and certificates
    letterhead lines without email or web lines, else name and remit-to."""
    lines = [
        line.strip()
        for line in (profile.letterhead or "").splitlines()
        if line.strip() and not re.search(r"@|https?:|www\.", line, re.I)
    ]
    if len(lines) < 2:
        remit = [line.strip() for line in (profile.remit_to or "").splitlines() if line.strip()]
        lines = [profile.legal_name, *remit]
    return lines[:5]


def _address_block(x: float, top: float, lines: list[str], bars: str | None) -> list:
    """Recipient lines from ``top`` down, with the barcode above the first
    line when there is one (USPS: inside the address block, with clear
    space above and below)."""
    items: list = []
    y = top
    if bars:
        clear = 0.03 * IN
        bottom = y - clear - pdf.IMB_FULL
        items.append(pdf.Bars(x, bottom, bars))
        y = bottom - clear
    y -= ADDRESS_SIZE - 1
    for line in lines:
        items.append(pdf.Text(x, y, line, size=ADDRESS_SIZE))
        y -= ADDRESS_LEAD
    return items


def _f(value) -> float:
    return float(value)


def _letter_pages(mailing: Mailing, letter: dict, conf, profile, bars: str | None) -> list:
    """One placed letter's pages, laid out for the copy being made (D180):
    the recipient at Paper mail's window with the date beside it and the
    letter right below the window; or, plain (a print-and-mail service's
    copy, behind its own address sheet), the recipient under the letterhead
    and the letter straight after."""
    values = letter_values(letter, mailing, profile)
    subject = fill(mailing.subject, values)
    body = fill(mailing.body, values)
    first: list = []
    kind = pdf.current_layout()
    right = W - MARGIN
    # House style (0.58.0): the shared letterhead (logo beside the name), the
    # contact lines and page numbers in the footer.
    (_style, block), *_rest = pdf.letterhead()
    side_x = None
    if kind == pdf.PLAIN:
        # A service's copy with its own address sheet in front (owner
        # 2026-12-08): no window gap; the recipient under the letterhead,
        # the date beside it, the letter straight after.
        first.append(
            pdf.PlacedLetterhead(MARGIN, H - pdf.TOP_EDGE - block.height, block, W - 2 * MARGIN)
        )
        side_top = H - pdf.TOP_EDGE - block.height - 8
        first += _address_block(
            MARGIN,
            side_top,
            _address_lines(letter, pdf.PLAIN_ADDRESS_W, ADDRESS_SIZE, 6),
            None,
        )
        side_x = pdf.PLAIN_SIDE_LEFT
        body_top = _lowest(first) - BODY_LEAD - 2
    else:
        if conf.window == WindowStyle.DOUBLE:
            # The letterhead in the upper window, the return address below it.
            x, top = _f(conf.return_left_in) * IN, H - _f(conf.return_top_in) * IN
            small = pdf.Letterhead(block.name, block.logo, 26, 11, block.footer)
            first.append(pdf.PlacedLetterhead(x, top - small.height, small, 3.4 * IN))
            y = top - small.height - 9.5
            for line in _return_lines(profile)[1:4]:
                first.append(pdf.Text(x, y, pdf.fit_text(line, 8.5, 3.4 * IN), size=8.5))
                y -= 10
        else:
            first.append(
                pdf.PlacedLetterhead(MARGIN, H - pdf.TOP_EDGE - block.height, block, W - 2 * MARGIN)
            )
        left, window_top = _f(conf.address_left_in) * IN, _f(conf.address_top_in) * IN
        first += _address_block(
            left,
            H - window_top,
            _address_lines(letter, WINDOW_W, ADDRESS_SIZE, 6),
            bars,
        )
        if right - (left + pdf.WINDOW_W) >= pdf.SIDE_MIN_W:
            side_x = left + pdf.WINDOW_W
        side_top = H - window_top
        body_top = min(H - window_top - pdf.WINDOW_H - 6, _lowest(first) - 0.2 * IN)
    # Fold marks for a letter folded in thirds here (a service folds its own).
    if kind == pdf.WINDOW:
        for third in (H * 2 / 3, H / 3):
            first.append(pdf.Line(0.15 * IN, third, 0.4 * IN, third))

    head: list[tuple[str, bool]] = [(_long(mailing.letter_date), False)]
    if certified(mailing):
        head += [("CERTIFIED AND REGULAR MAIL", True)]
    lines: list[tuple[str, bool]] = []
    if side_x is not None:
        # Beside the window (D180): the date and the mailing line.
        y = side_top - BODY_SIZE
        for text, bold in head:
            for part in pdf.wrap_text(text, BODY_SIZE, right - side_x, bold):
                first.append(pdf.Text(side_x, y, part, size=BODY_SIZE, bold=bold))
                y -= BODY_LEAD
        body_top = min(body_top, y - 2)
    else:
        for text, bold in head:
            lines += [(text, bold), ("", False)]
    lines += [
        (line, True) for line in pdf.wrap_text(f"RE: {subject}", BODY_SIZE, W - 2 * MARGIN, True)
    ]
    dear = pdf.wrap_text(f"Dear {values['salutation']}:", BODY_SIZE, W - 2 * MARGIN)
    lines += [("", False), *[(line, False) for line in dear], ("", False)]
    for para in re.split(r"\n\s*\n", body):
        for raw in para.splitlines():
            lines += [(w, False) for w in pdf.wrap_text(raw, BODY_SIZE, W - 2 * MARGIN)]
        lines.append(("", False))
    signature = list((profile.letter_signature or "").splitlines()) or [
        profile.legal_name,
        "Board of Directors",
    ]
    lines += [("Sincerely,", False), ("", False)] + [(s, False) for s in signature]

    pages = [first]
    y = body_top
    floor = pdf.BOTTOM_FLOOR
    top = H - pdf.TOP_EDGE - 8.5 - BODY_LEAD - 4  # a further page's first line
    for text, bold in lines:
        if y < floor:
            pages.append([_continued(letter, mailing)])
            y = top
        if text:
            pages[-1].append(pdf.Text(MARGIN, y, text, size=BODY_SIZE, bold=bold))
        y -= BODY_LEAD if text else BODY_LEAD / 2
    # The email invitation box (owner 2026-12-07; below the signature since
    # 0.90.0, owner request): after the letter, for a mailing whose kind
    # could have gone by email (core.pdf's one rule), whole on one page.
    from comms import paper_fee

    box = pdf.prefer_email_block(
        prefer_email_kind(mailing), paper_fee.letter_words(mailing, letter)
    )
    if box is not None:
        y -= pdf.PREFER_EMAIL_GAP
        if y + BODY_SIZE - box.height < floor:
            pages.append([_continued(letter, mailing)])
            y = top
        pages[-1].append(pdf.PlacedPreferEmail(MARGIN, y + BODY_SIZE, W - 2 * MARGIN, box))
    for n, page in enumerate(pages, start=1):
        page += pdf.footer_items(block.footer, n, len(pages), MARGIN)
    return pages


def _own_page_part(mailing: Mailing, letter: dict, profile) -> tuple:
    """The letter as a ``core.pdf.render_parts`` part that starts on its own
    first page (STAMPED, D-ONE-SHEET): the service prints both addresses there."""
    from comms import paper_fee

    values = letter_values(letter, mailing, profile)
    signature = list((profile.letter_signature or "").splitlines()) or [
        profile.legal_name,
        "Board of Directors",
    ]
    paras = pdf.letter_opening(
        recipient=[printed_names(letter), *letter["address"].splitlines()],
        date=_long(mailing.letter_date),
        before_subject=["CERTIFIED AND REGULAR MAIL"] if certified(mailing) else (),
        subject=pdf.plain(f"RE: {fill(mailing.subject, values)}"),
        salutation=pdf.plain(f"Dear {values['salutation']}:"),
    )
    paras += pdf.paragraphs(pdf.plain(fill(mailing.body, values)))
    paras += pdf.letter_closing([pdf.plain(x) for x in signature])
    paras += pdf.prefer_email_box(
        prefer_email_kind(mailing), paper_fee.letter_words(mailing, letter)
    )
    return ("flow", paras, pdf.HOUSE_MARGIN)


def _continued(letter: dict, mailing: Mailing):
    """The small line at the top of a letter's next page."""
    return pdf.Text(
        MARGIN,
        H - pdf.TOP_EDGE - 8.5,
        f"{printed_names(letter)} - {_long(mailing.letter_date)}",
        size=8.5,
    )


def prefer_email_kind(mailing: Mailing) -> str:
    """The letter kind core.pdf's prefer-email rule decides on: a mailing
    whose wording goes certified, or a Letters and certificates delinquency
    notice, goes by post whatever the owner chose; any other mailing is its
    own kind (meeting, budget, letter, statement, and kinds added later,
    which must be classified in core.pdf)."""
    if certified(mailing):
        return "certified_letter"
    if mailing.kind == MailingKind.TEMPLATE:
        return "delinquency_notice"
    return str(mailing.kind)


def _lowest(items: list) -> float:
    ys = [i.y for i in items if isinstance(i, pdf.Text)] + [
        i.y for i in items if isinstance(i, pdf.Bars)
    ]
    return min(ys) if ys else H


def _certified(kind: str) -> bool:
    from ledger.services import paper_letter_certified

    return paper_letter_certified(kind)


def rendered_text(mailing: Mailing, letter: dict) -> dict:
    """The first letter as plain text parts, for the preview on the page."""
    profile = _profile()
    values = letter_values(letter, mailing, profile)
    return {
        "recipient": [printed_names(letter), *letter["address"].splitlines()],
        "date": _long(mailing.letter_date),
        "subject": fill(mailing.subject, values),
        "salutation": values["salutation"],
        "body": fill(mailing.body, values),
        "signature": (profile.letter_signature or "").splitlines()
        or [profile.legal_name, "Board of Directors"],
    }


def letters_pdf(
    mailing: Mailing, *, duplex: bool, first_only: bool = False, only=None
) -> tuple[bytes, int]:
    """(PDF, pages): one letter per recipient group, each starting on a new
    sheet; with ``duplex``, a blank back page after any letter with an odd
    number of pages, so every letter starts on a front side. ``only``: the
    letter indexes to print (the ones a print-and-mail service skipped)."""
    if mailing.kind == MailingKind.STATEMENT:
        # Paper statements (0.55): a cover list and each home's statement.
        from comms import paper_statements

        return paper_statements.batch_pdf(mailing, duplex=duplex, first_only=first_only, only=only)
    if mailing.kind == MailingKind.COMBINED:
        # D-COMBINE: each envelope's documents, as their own mailings make them.
        from comms import combine

        return combine.letters_pdf(mailing, duplex=duplex, first_only=first_only, only=only)
    if document_spec(mailing):
        return _documents_pdf(mailing, duplex=duplex, first_only=first_only, only=only)
    conf, profile = settings(), _profile()
    letters = _letters(mailing)
    if first_only:
        letters = letters[:1]
    # Serials for every letter first (review F4), then print the chosen ones.
    bars = {} if first_only else _pieces(mailing, letters)
    if only is not None:
        letters = [x for x in letters if x["index"] in only]
    if attachment_of(mailing) is not None:
        each = [
            _letter_pages(mailing, letter, conf, profile, bars.get(letter["index"]))
            for letter in letters
        ]
        return _attached(mailing, each, duplex=duplex)
    if carries_enclosure(mailing):
        # Each letter, then its enclosure, padded as one piece (one envelope).
        parts: list = []
        total = 0
        # Only the copy to be mailed by hand carries a pay code, as in a batch.
        final = not first_only and _printing_for_mail(mailing, only)
        for letter in letters:
            bar = bars.get(letter["index"])
            # Only a letter has a place for the tracking barcode; the first letter shown by
            # itself has no barcode yet, and looks as the printed ones will (SIR-505).
            by_itself = goes_alone(mailing) if first_only else statement_alone(mailing) and not bar
            alone = _alone_part(mailing, letter, final=final) if by_itself else None
            if alone is not None:
                parts.append(alone)
                count, extra = pdf.part_pages(alone), None
            else:
                own = _letter_pages(mailing, letter, conf, profile, bar)
                extra = letter_enclosure(mailing, letter, final=final)
                parts.append(("placed", own))
                count = len(own)
            if extra is not None:
                parts.append(extra)
                count += pdf.part_pages(extra)
            if duplex and count % 2:
                parts.append(("placed", [[]]))
                count += 1
            total += count
        if not parts:
            parts = [("placed", [[]])]
        return pdf.render_parts(parts, title=f"Paper mail {mailing.pk}"), max(total, 1)
    pages: list = []
    for letter in letters:
        own = _letter_pages(mailing, letter, conf, profile, bars.get(letter["index"]))
        pages += own
        if duplex and len(own) % 2:
            pages.append([])
    return pdf.render_placed(pages, title=f"Paper mail {mailing.pk}"), max(len(pages), 1)


def attachment_of(mailing: Mailing):
    """The uploaded PDF behind each of its letters (D-MAIL-ATTACH), or None."""
    from documents import mail_attachments

    pk = (mailing.shared_values or {}).get(ATTACHMENT)
    if pk is None:
        return None
    found = mail_attachments.get(pk)
    if found is None:  # never a letter without what it says is attached
        raise PaperMailError("This mailing's attachment can't be found.")
    return found


def takes_attachment(kind: str) -> bool:
    """A delinquency notice carries the home's statement, which is checked before it
    is mailed: nothing else goes with it."""
    return kind != MailingKind.TEMPLATE


def _attached(mailing: Mailing, each: list[list], *, duplex: bool) -> tuple[bytes, int]:
    """(PDF, pages) of the letters (each its placed pages), each followed by the mailing's
    uploaded PDF."""
    from core import pdf_pages
    from documents import mail_attachments

    title = f"Paper mail {mailing.pk}" if mailing.pk else "Paper mail preview"
    made = [pdf.render_placed(pages, title=title) for pages in each]
    if not made:
        return pdf.render_placed([[]], title=title), 1
    try:
        sheets = mail_attachments.sheets(attachment_of(mailing))
    except mail_attachments.AttachmentError as exc:
        raise PaperMailError(str(exc)) from exc
    data = pdf_pages.followed_by(made, sheets, duplex=duplex)
    return data, _pdf_pages(data)


def document_spec(mailing: Mailing) -> dict | None:
    """The ids of the document a mailing prints as its letter (0.71.0)."""
    spec = (mailing.shared_values or {}).get(DOCUMENT)
    return spec if isinstance(spec, dict) else None


def receipt_wanted(mailing: Mailing) -> bool:
    """Whether a certified copy asks for a return receipt (the sender's
    choice when it was prepared; yes unless chosen otherwise)."""
    return bool((mailing.shared_values or {}).get(RECEIPT, True))


def _document_letter(mailing: Mailing, letter: dict, *, final: bool) -> bytes | None:
    from comms import document_send

    return document_send.render_letter(document_spec(mailing), letter, final=final)


def _pdf_pages(data: bytes) -> int:
    import io

    from pypdf import PdfReader

    return max(len(PdfReader(io.BytesIO(data)).pages), 1)


def _printing_for_mail(mailing: Mailing, only) -> bool:
    """Whether printing a document mailing's letters now is the copy that is
    mailed by hand: the mailing is open, no print-and-mail send is pending,
    and the service took none of these letters (``only``: the letters it did
    not take, printed to mail by hand)."""
    from comms import print_mail, service_send

    if only and print_mail.held_to_print(mailing, only):
        return True  # a held statement (D-ONE-SHEET): mailed by hand after the others
    if closing_event(mailing) is not None:
        return False
    if service_send.pending(mailing) is not None:
        return False
    return print_mail.provider_mailing(mailing) is None or only is not None


def _documents_pdf(mailing: Mailing, *, duplex: bool, first_only: bool, only) -> tuple[bytes, int]:
    """A document mailing's letters: the document once per letter with that
    letter's address at the window, each starting on a front side with
    ``duplex``. Printing it for real (not the first-letter preview) is the
    final copy: a printed invitation gets its code then."""
    import io

    from pypdf import PdfReader, PdfWriter

    letters = _letters(mailing)
    if first_only:
        letters = letters[:1]
    if only is not None:
        letters = [x for x in letters if x["index"] in only]
    # The final copy (a printed invitation's one-time code is made now) only
    # while the letters are still to be mailed by hand: once they went (the
    # service took them, or the mailing is closed) or while the background
    # worker is sending them, printing again must not replace the code in
    # the envelope; it shows a copy with a sample code instead (review 0.71.0).
    final = not first_only and _printing_for_mail(mailing, only)
    writer = PdfWriter()
    for letter in letters:
        data = _document_letter(mailing, letter, final=final)
        if data is None:
            continue
        reader = PdfReader(io.BytesIO(data))
        for page in reader.pages:
            writer.add_page(page)
        if duplex and len(reader.pages) % 2:
            writer.add_blank_page(width=W, height=H)
    if not writer.pages:
        return pdf.render_placed([[]], title=f"Paper mail {mailing.pk}"), 1
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue(), len(writer.pages)


def one_letter_pdf(mailing: Mailing, letter: dict, *, final: bool = False) -> tuple[bytes, int]:
    """(PDF, pages) of one letter alone, every page on a US letter portrait
    sheet (``core.pdf_pages``, 0.106.0: print-and-mail services refuse mixed
    page sizes; a landscape page is turned on its own sheet). The pages: see
    ``_one_letter_pdf``."""
    from core import pdf_pages

    data, pages = _one_letter_pdf(mailing, letter, final=final)
    data = pdf_pages.letter_portrait(data)
    if (attachment := attachment_of(mailing)) is not None:
        from documents import mail_attachments

        try:
            data = mail_attachments.behind(data, attachment)
        except mail_attachments.AttachmentError as exc:
            raise PaperMailError(str(exc)) from exc
        pages += attachment.pages
    return data, pages


def _one_letter_pdf(mailing: Mailing, letter: dict, *, final: bool = False) -> tuple[bytes, int]:
    """(PDF, pages) of one letter alone, without the tracking barcode: what
    the print-and-mail service prints (it adds the barcode and its own
    address page, or prints the addresses on a letter laid out for that,
    ``core.pdf.STAMPED``). A mailing with an enclosure: the letter, then the
    enclosure's pages, in one piece. A document mailing: the document (``final``: the
    copy the service prints, not an estimate). A combined mailing: the
    envelope's documents one after another (D-COMBINE)."""
    if mailing.kind == MailingKind.COMBINED:
        from comms import combine

        return combine.envelope_pdf(mailing, letter, final=final)
    if document_spec(mailing):
        data = _document_letter(mailing, letter, final=final)
        if data is None:
            raise PaperMailError("This letter's document can no longer be made.")
        from comms import document_send
        from core import pdf_pages

        cover = document_send.cover_letter(document_spec(mailing), letter, mailing.letter_date)
        if cover is not None:
            data = pdf_pages.followed_by([cover], data)
        return data, _pdf_pages(data)
    if statement_alone(mailing):
        part = _alone_part(mailing, letter, final=final)
        if part is None:
            raise PaperMailError("This letter's statement can no longer be made.")
        return pdf.render_parts([part], title=f"Paper mail {mailing.pk}"), pdf.part_pages(part)
    conf, profile = settings(), _profile()
    if pdf.current_layout() == pdf.STAMPED:
        if mailing.kind == MailingKind.STATEMENT:
            # The statement is the letter: no covering page (D-ONE-SHEET).
            from comms import paper_statements

            parts = [paper_statements.statement_part(mailing, letter, final=final)]
        else:
            parts = [_own_page_part(mailing, letter, profile)]
            extra = letter_enclosure(mailing, letter, final=final)
            parts += [] if extra is None else [extra]
        data = pdf.render_parts(parts, title=f"Paper mail {mailing.pk}")
        return data, sum(pdf.part_pages(part) for part in parts)
    pages = _letter_pages(mailing, letter, conf, profile, None)
    # A statement batch: the covering letter ("Your account statement is
    # enclosed"), then that home's statement; before 0.70.0 the service got
    # the letter alone (owner 2026-12-04). A delinquency notice: the letter,
    # then the statement it says is attached.
    extra = letter_enclosure(mailing, letter, final=final)
    if extra is not None:
        data = pdf.render_parts([("placed", pages), extra], title=f"Paper mail {mailing.pk}")
        return data, len(pages) + pdf.part_pages(extra)
    return pdf.render_placed(pages, title=f"Paper mail {mailing.pk}"), max(len(pages), 1)


def has_enclosure(mailing: Mailing) -> bool:
    """A PDF beyond the portal's own letter text (an enclosure, or a document
    printed as the letter): a service that prints from text only cannot
    take it."""
    shared = mailing.shared_values or {}
    return bool(
        shared.get(ENCLOSURE)
        or shared.get(DOCUMENT)
        or shared.get(ATTACHMENT)
        or mailing.kind == MailingKind.COMBINED
    )


# Letters and certificates wording that encloses the home's account
# statement ("please review the attached statement of your account"), as
# ``ledger.letters.notice_pdf`` does on its page 2.
STATEMENT_NOTICES = frozenset({"first", "second", "final"})


def encloses_statement(mailing: Mailing) -> bool:
    """A Letters and certificates delinquency notice: each letter carries
    its home's account statement."""
    return mailing.kind == MailingKind.TEMPLATE and mailing.template_kind in STATEMENT_NOTICES


def carries_enclosure(mailing: Mailing) -> bool:
    """Does each letter of this mailing travel with pages after it (owner
    2026-12-04, "Enclosures by letter" in docs/claude/comms.md)? A paper
    statement batch (the covering letter and the statement), a delinquency
    notice (the statement), or a mailing with an enclosure spec. A service
    that prints from text only cannot send it."""
    return (
        mailing.kind == MailingKind.STATEMENT
        or encloses_statement(mailing)
        or has_enclosure(mailing)
    )


def statement_alone(mailing: Mailing) -> bool:
    """One home's or a former owner's statement sent on its own: the statement is
    the letter, with no page before it that says it is enclosed (#538). A mailing
    prepared before that keeps its letter."""
    spec = (mailing.shared_values or {}).get(ENCLOSURE)
    return mailing.kind == MailingKind.LETTER and isinstance(spec, dict) and bool(spec.get("alone"))


def goes_alone(mailing: Mailing) -> bool:
    """That statement, printed with no letter: the tracking barcode, if used, needs
    one, never on the print-and-mail service's own copy."""
    from comms.print_mail import provider_mailing

    if not statement_alone(mailing):
        return False
    if provider_mailing(mailing) is not None:
        return True
    with system_access("paper mail: a statement's tracking"):
        return not (settings().barcode_on or MailPiece.objects.filter(mailing=mailing).exists())


def _alone_part(mailing: Mailing, letter: dict, *, final: bool = False):
    """That statement as a ``core.pdf.render_parts`` part, addressed in the layout
    in use; None when it can no longer be made. ``final``: the copy that is
    mailed, the only one with a pay code of its own (D-PAY-CODE)."""
    from comms import paper_fee
    from community.services import mailing_enclosure
    from payments.pay_codes import issuing_for

    by_certified = certified(mailing)
    with issuing_for(mailing):
        found = mailing_enclosure(
            mailing.shared_values[ENCLOSURE],
            pay_code=final,
            to=(letter["owner_names"], letter["address"]),
            side=("Certified and regular mail",) if by_certified else (),
            certified=by_certified,
            paper_fee=paper_fee.letter_words(mailing, letter),
        )
    if found is None:
        return None
    paras, margin = found
    return ("flow", paras, margin)


def letter_enclosure(mailing: Mailing, letter: dict, *, final: bool = False):
    """What prints after this letter in the same envelope, as a
    ``core.pdf.render_parts`` part, or None: every path that prints or sends
    a letter (download, print-and-mail service) takes it from here. Laid
    out plain (D180): only the letter's first page sits in the window.
    ``final``: the copy that goes in the mail (a statement's pay code is made
    only then, never for a preview or a page count; catch-up #329, SIR-512)."""
    with pdf.plain_layout():
        return _letter_enclosure(mailing, letter, final=final)


def _letter_enclosure(mailing: Mailing, letter: dict, *, final: bool = False):
    if mailing.kind == MailingKind.STATEMENT:
        from comms import paper_statements

        return paper_statements.statement_part(mailing, letter, final=final)
    if encloses_statement(mailing):
        from comms.paper_statements import letter_account
        from ledger.letters import STATEMENT_MARGIN
        from ledger.services import notice_statement_paragraphs

        # The account open when the mailing was made (Aikido #53), never
        # one a sale opened since.
        paras, _amount = notice_statement_paragraphs(
            letter["lot"],
            names=letter["owner_names"],
            address=letter["address"],
            account=letter_account(mailing, letter),
        )
        return ("flow", paras, STATEMENT_MARGIN)
    spec = (mailing.shared_values or {}).get(ENCLOSURE) or {}
    if isinstance(spec, dict) and spec.get("kind") == "amendment_ballot":
        # An amendment ballot's cover letter (2026-12-18): the booklet and
        # that home's coded paper ballot follow it in the same envelope.
        from governance import amendment_paper

        return amendment_paper.enclosure_part(mailing, letter)
    return enclosure_part(mailing, final=final)


def enclosure_part(mailing: Mailing, *, final: bool = False):
    """("flow", paragraphs, margin) printed after each letter, or None. The
    enclosure is made again from its ids (never stored as text); it carries
    no envelope address: only the letter's first page sits in the window.
    ``final``: as in ``letter_enclosure``."""
    spec = (mailing.shared_values or {}).get(ENCLOSURE)
    if not spec:
        return None
    from community.services import mailing_enclosure
    from payments.pay_codes import issuing_for

    with issuing_for(mailing):
        found = mailing_enclosure(spec, pay_code=final)
    if found is None:
        return None
    paragraphs, margin = found
    return ("flow", paragraphs, margin)


def letters(mailing: Mailing) -> list[dict]:
    """The mailing's letters as they would print now (for the service)."""
    return _letters(mailing)


def profile():
    """The community profile (name, letterhead, remit-to)."""
    return _profile()


def return_lines() -> tuple[str, list[str]]:
    """(the association's name, its return address lines)."""
    profile = _profile()
    return profile.legal_name, _return_lines(profile)


def certified(mailing: Mailing) -> bool:
    """Is this mailing's wording sent certified and regular mail?"""
    if (mailing.shared_values or {}).get(CERTIFIED):
        return True
    return mailing.kind == MailingKind.TEMPLATE and _certified(mailing.template_kind)


ENV_W, ENV_H = 9.5 * IN, 4.125 * IN


def _envelope(letter: dict | None, conf, profile, bars: str | None, sample=False) -> list:
    dx, dy = _f(conf.envelope_shift_x_in) * IN, _f(conf.envelope_shift_y_in) * IN
    items: list = []
    y = ENV_H - 0.375 * IN - 9 + dy
    for i, line in enumerate(_return_lines(profile)):
        items.append(
            pdf.Text(
                0.375 * IN + dx, y, pdf.fit_text(line, 9, 3.5 * IN, i == 0), size=9, bold=i == 0
            )
        )
        y -= 11
    lines = (
        _address_lines(letter, 4.5 * IN, 11, 6)
        if letter
        else ["SAMPLE RECIPIENT", "123 EXAMPLE LANE", "ANYTOWN PA 00000"]
    )
    width = max([pdf.text_width(line, 11) for line in lines] + [pdf.IMB_LENGTH if bars else 0])
    height = len(lines) * 13 + ((pdf.IMB_FULL + 0.06 * IN) if bars else 0)
    x = max(3.25 * IN, (ENV_W - width) / 2) + dx
    top = min(2.6 * IN, 1.55 * IN + height / 2) + dy
    items += _address_block(x, top, lines, bars)
    if sample:
        items.append(pdf.Rect(x - 4, top - height - 6, width + 8, height + 8))
    return items


def envelopes_pdf(mailing: Mailing) -> tuple[bytes, int]:
    """#10 envelopes (9.5 x 4.125 in, landscape), one per page."""
    conf, profile = settings(), _profile()
    letters = _letters(mailing)
    bars = _pieces(mailing, letters)
    pages = [_envelope(letter, conf, profile, bars.get(letter["index"])) for letter in letters]
    return (
        pdf.render_placed(pages, width=ENV_W, height=ENV_H, title=f"Envelopes {mailing.pk}"),
        max(len(pages), 1),
    )


# Avery 5160 and compatible: 3 x 10 labels of 1 x 2-5/8 in on US Letter.
LABEL_W, LABEL_H = 2.625 * IN, 1.0 * IN
LABEL_LEFT, LABEL_TOP, LABEL_PITCH_X = 0.1875 * IN, 0.5 * IN, 2.75 * IN
LABEL_SIZE, LABEL_LEAD = 8.5, 10


def _label(col: int, row: int, lines: list[str], conf) -> list:
    x0 = LABEL_LEFT + col * LABEL_PITCH_X + _f(conf.label_shift_x_in) * IN
    top = H - LABEL_TOP - row * LABEL_H - _f(conf.label_shift_y_in) * IN
    lines = [pdf.fit_text(line, LABEL_SIZE, LABEL_W - 0.3 * IN) for line in lines][:5]
    y = top - (LABEL_H - len(lines) * LABEL_LEAD) / 2 - LABEL_SIZE + 1
    out = []
    for line in lines:
        out.append(pdf.Text(x0 + 0.15 * IN, y, line, size=LABEL_SIZE))
        y -= LABEL_LEAD
    return out


def labels_pdf(mailing: Mailing, *, start: int = 1) -> tuple[bytes, int]:
    """Address labels, 30 to a sheet, starting at label ``start`` (1-30,
    across then down) to reuse a partly used sheet."""
    if not 1 <= int(start) <= LABELS_PER_SHEET:
        raise PaperMailError("Start at a label from 1 to 30.")
    conf = settings()
    pages: list = [[]]
    slot = int(start) - 1
    for letter in _letters(mailing):
        if slot == LABELS_PER_SHEET:
            pages.append([])
            slot = 0
        lines = [letter["owner_names"], *[s for s in letter["address"].splitlines() if s.strip()]]
        pages[-1] += _label(slot % 3, slot // 3, lines, conf)
        slot += 1
    return pdf.render_placed(pages, title=f"Labels {mailing.pk}"), len(pages)


def test_pdf(kind: str) -> bytes:
    """An alignment test with sample text only: a letter page with the
    windows outlined, an envelope, or a full label sheet."""
    conf, profile = settings(), _profile()
    sample = {
        "lot": None,
        "names": ["SAMPLE RECIPIENT"],
        "owner_names": "SAMPLE RECIPIENT",
        "address": "123 EXAMPLE LANE\nANYTOWN, PA 00000",
    }
    bars = imb.encode("00310000000000000000", "00000") if conf.barcode_on else None
    if kind == "envelope":
        return pdf.render_placed(
            [_envelope(sample, conf, profile, bars, sample=True)],
            width=ENV_W,
            height=ENV_H,
            title="Envelope alignment test",
        )
    if kind == "labels":
        page = []
        for slot in range(LABELS_PER_SHEET):
            page += _label(slot % 3, slot // 3, [f"LABEL {slot + 1}", "123 EXAMPLE LANE"], conf)
        return pdf.render_placed([page], title="Label alignment test")
    if kind != "letter":
        raise PaperMailError("Unknown test page.")
    left, top = _f(conf.address_left_in) * IN, H - _f(conf.address_top_in) * IN
    items = _address_block(left, top, _address_lines(sample, WINDOW_W, ADDRESS_SIZE, 6), bars)
    # A #10 window is about 4.5 x 1.125 in; the outline shows where the
    # recipient block must fall.
    items.append(pdf.Rect(left - 0.12 * IN, top - 1.125 * IN, 4.5 * IN, 1.125 * IN))
    if conf.window == WindowStyle.DOUBLE:
        rl, rt = _f(conf.return_left_in) * IN, H - _f(conf.return_top_in) * IN
        items.append(pdf.Rect(rl - 0.12 * IN, rt - 0.875 * IN, 3.5 * IN, 0.875 * IN))
        y = rt - 9
        for i, line in enumerate(_return_lines(profile)):
            items.append(pdf.Text(rl, y, line, size=9.5, bold=i == 0))
            y -= 11.5
    for third in (H * 2 / 3, H / 3):
        items.append(pdf.Line(0, third, W, third, dashed=True))
    items.append(
        pdf.Text(
            W / 2,
            3.0 * IN,
            "Alignment test: print at actual size, fold in thirds on the dashed lines,",
            size=10,
            align="center",
        )
    )
    items.append(
        pdf.Text(
            W / 2,
            3.0 * IN - 13,
            "put it in an envelope and check the address shows fully in the window.",
            size=10,
            align="center",
        )
    )
    return pdf.render_placed([items], title="Letter alignment test")


def audit_printed(mailing: Mailing, *, actor, request, fmt: str, pages: int) -> None:
    require(actor, "mail.print")
    with system_access("mail pieces"):
        barcoded = MailPiece.objects.filter(mailing=mailing).exists()
    record_event(
        "mailing.printed",
        actor=actor,
        request=request,
        target=mailing,
        metadata={
            "format": fmt,
            "letters": mailing.letters_count,
            "pages": pages,
            "barcode": barcoded,
        },
    )


def detail_url(mailing: Mailing) -> str:
    return reverse("paper_mail_detail", args=[mailing.pk])
