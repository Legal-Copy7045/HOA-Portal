"""Transfer to new owner (owner request 2026-12-01): one guided flow that
records the sale and gets the buyers into the portal.

Three steps kept in the board member's session (plain values, nothing
recorded until Confirm): the sale details, the new owners (people already
in the portal or new people), and a review in plain words. Confirm records
everything in one transaction through the existing services
(``record_person``, ``record_imported_contact``, ``transfer_lot``, so the
transfer rules, the capital contribution, the end of the sellers' access and
of their automatic payments are unchanged), then, after the commit:

* each new owner with no login gets an invitation (``accounts.rollout.
  send_capped`` under the daily cap; those over it wait for tomorrow in the
  job queue), or, with no email, a printed letter the board prints from the
  finish page (feature ``paper_invitations``), or nothing, and My items says
  so; a new owner who already has a login gets the welcome letter by email;
* each previous owner who is leaving gets a short notice: by email when they
  chose email for official notices (D44), otherwise a letter prepared in
  Paper mail (one mailing for the home, grouped by postal address).

Board only (``ownership.manage``), never on one's own home (D65, the same
refusal as the transfer itself). Audit: one event per step outcome, ids and
counts only, never a name, address or email.
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community import services
from community.models import Account, Lot, Ownership, Person, today
from core.policy import can, require
from core.scoping import system_access

logger = logging.getLogger(__name__)

SESSION_PREFIX = "transfer_flow:"
DONE_PREFIX = "transfer_flow_done:"
# Invitations held back by the daily cap try again each day for this long.
QUEUE_DAYS = 7
# My items look back this far for new owners who could not be invited.
ITEMS_DAYS = 60

# How a new owner hears about the portal.
HOW_BUYER = {
    "email": "Invitation email to {email}",
    "queued": "Invitation email to {email}, tomorrow: today's limit of invitation emails "
    "is reached",
    "letter": "No email: a printed invitation letter with the welcome letter, to print on "
    "the next page",
    "none": "No email and printed invitations are off: no invitation can be sent. Add their "
    "email to their record (or switch on printed invitations), then invite them from Roll-out",
    "login": "Already has a login: the welcome letter is emailed to them",
    "login_off": "Has a login that is switched off: nothing is sent",
    "not_invited": "Not invited now (you can invite them later from Roll-out)",
    "skipped": "Not invited: their email already belongs to another login, or they were "
    "invited already",
    "welcome_failed": "The welcome letter email could not be sent; it is on their Welcome page",
}
# How a previous owner is told.
HOW_SELLER = {
    "email": "By email: they chose email for official notices",
    "paper": "By post: a letter is prepared in Paper mail for you to print and mail (they "
    "chose post, or haven't chosen)",
    "not_told": "Not told (you unticked it)",
    "email_failed": "The email could not be sent; tell them another way",
}


class TransferFlowError(ValueError):
    """Safe to show to the board."""


# --- The draft in the session -----------------------------------------------------


def draft(request, lot) -> dict:
    data = request.session.get(SESSION_PREFIX + str(lot.pk)) or {}
    data.setdefault("sale", None)
    data.setdefault("existing", [])
    data.setdefault("new", [])
    return data


def save_draft(request, lot, data: dict) -> None:
    request.session[SESSION_PREFIX + str(lot.pk)] = data


def clear(request, lot) -> None:
    request.session.pop(SESSION_PREFIX + str(lot.pk), None)


def guard(actor, lot, request=None) -> None:
    """Board only, never one's own home (raises PermissionDenied or
    CommunityError, audited like the transfer itself)."""
    require(actor, "ownership.manage")
    services._refuse_own_account(actor, lot, "transfer", request)


def audit_step(action: str, *, actor, lot, request, metadata: dict) -> None:
    record_event(
        f"transfer_flow.{action}",
        actor=actor,
        request=request,
        target=lot,
        metadata={"lot_id": lot.pk, **metadata},
    )


def email_taken(email: str, data: dict) -> bool:
    """A new person's email that someone in the portal (or another new
    person in this draft) already has: pick them from the list instead."""
    email = (email or "").strip().lower()
    if not email:
        return False
    if any((n.get("email") or "").lower() == email for n in data["new"]):
        return True
    from accounts.models import User

    with system_access("transfer: email already on a record"):
        return (
            Person.objects.filter(email__iexact=email).exists()
            or User.objects.filter(email__iexact=email).exists()
        )


# --- Who gets what ----------------------------------------------------------------


def _date(data: dict) -> datetime.date:
    return datetime.date.fromisoformat(data["sale"]["transfer_date"])


def _paper_on() -> bool:
    from core import features

    return features.enabled("paper_invitations")


def _bouncing(person) -> bool:
    if not person.email:
        return False
    from comms import bounces

    return bool(bounces.bouncing(person))


def buyer_how(person: Person | None, email: str = "") -> str:
    """How a new owner hears about the portal (before the daily cap)."""
    if person is not None and person.user_id:
        return "login" if person.user.is_active else "login_off"
    email = person.email if person is not None else email
    usable = bool(email) and not (person is not None and _bouncing(person))
    if usable:
        return "email"
    return "letter" if _paper_on() else "none"


def seller_how(person: Person) -> tuple[str, list[str]]:
    """("email", addresses) for a previous owner who chose email notices
    (D44, as the notice emails decide), else ("paper", [])."""
    from community.models import ContactProfile

    with system_access("transfer: how the previous owner is told"):
        consent = ContactProfile.objects.filter(
            person=person, electronic_notice_consent=True
        ).exists()
    address = person.user.email if person.user_id else person.email
    if consent and address:
        extra = [e for e in services.notice_emails(person) if e != address]
        return "email", [address, *extra]
    return "paper", []


def _current(lot, on) -> list[Ownership]:
    with system_access("transfer: current owners"):
        return list(
            Ownership.objects.filter(lot=lot)
            .active(on)
            .select_related("person", "person__user")
            .order_by("start_date", "pk")
        )


def _existing(ids) -> list[Person]:
    with system_access("transfer: chosen people"):
        found = {p.pk: p for p in Person.objects.filter(pk__in=ids).select_related("user")}
    return [found[i] for i in ids if i in found]


def plan(lot, data: dict) -> dict:
    """The review: who loses access and is told how, who is invited and how.
    Nothing is recorded."""
    from accounts import rollout
    from community import welcome_letter

    on = _date(data)
    current = _current(lot, on)
    chosen = _existing(data["existing"])
    current_ids = {o.person_id for o in current}
    continuing = [p for p in chosen if p.pk in current_ids]
    buyers = [
        {"name": p.display_name, "person": p, "email": p.email, "how": buyer_how(p)}
        for p in chosen
        if p.pk not in current_ids
    ]
    buyers += [
        {"name": n["name"], "person": None, "email": n["email"], "how": buyer_how(None, n["email"])}
        for n in data["new"]
    ]
    left = rollout.remaining_today()
    for row in buyers:
        if row["how"] == "email":
            if left <= 0:
                row["how"] = "queued"
            left -= 1
        row["text"] = HOW_BUYER[row["how"]].format(email=row["email"])
    sellers = []
    seen = set()
    for o in current:
        if o.person_id in seen or o.person_id in {p.pk for p in continuing}:
            continue
        seen.add(o.person_id)
        how, _addresses = seller_how(o.person)
        sellers.append(
            {
                "name": o.person.display_name,
                "person": o.person,
                "how": how,
                "text": HOW_SELLER[how],
                "has_login": bool(o.person.user_id),
            }
        )
    from ledger.services import capital_contribution_terms

    terms = capital_contribution_terms()
    contribution = data["sale"].get("contribution") or {}
    return {
        "date": on,
        "future": on > today(),
        "sale": not continuing,
        "kind": data["sale"].get("kind") or "sale",
        "sellers": sellers,
        "continuing": continuing,
        "buyers": buyers,
        "terms": terms if not continuing else None,
        "method": contribution.get("method") or "",
        "check_reference": contribution.get("check_reference") or "",
        "welcome_rule": welcome_letter.after_sale_enabled(),
        "cap": rollout.daily_cap(),
        "remaining": rollout.remaining_today(),
        "paper_on": _paper_on(),
        "agent_name": data["sale"].get("agent_name") or "",
        "agent_email": data["sale"].get("agent_email") or "",
    }


# --- Confirm ----------------------------------------------------------------------


def _create_new(n: dict, *, actor, request) -> Person:
    person = services.record_person(
        display_name=n["name"], email=n["email"], actor=actor, request=request
    )
    mailing = None
    if n.get("street"):
        street = n["street"] + (f", {n['unit']}" if n.get("unit") else "")
        mailing = {"street": street, "city": n["city"], "state": n["state"], "zip": n["zip"]}
    if n.get("phone") or mailing:
        services.record_imported_contact(
            person,
            phone=n.get("phone") or "",
            mailing=mailing,
            via="transfer",
            actor=actor,
            request=request,
        )
    return person


def complete(
    lot, data: dict, *, invite: bool, tell: bool, agent_copy: bool = False, actor, request=None
) -> dict:
    """Record the transfer (one transaction), then invite the new owners and
    tell the previous ones. Returns the finish page's summary (ids only)."""
    guard(actor, lot, request)
    if not data.get("sale"):
        raise TransferFlowError("Start with the sale details.")
    if not data["existing"] and not data["new"]:
        raise TransferFlowError("Add at least one new owner.")
    sale = data["sale"]
    on = _date(data)
    current = _current(lot, on)
    with transaction.atomic():
        new_people = [_create_new(n, actor=actor, request=request) for n in data["new"]]
        owners = _existing(data["existing"]) + new_people
        if len(owners) != len(data["existing"]) + len(new_people):
            raise TransferFlowError("Someone you chose is no longer in the portal: go back.")
        created = services.transfer_lot(
            lot,
            new_owners=owners,
            transfer_date=on,
            ownership_type=sale.get("ownership_type") or None,
            contribution=sale.get("contribution"),
            actor=actor,
            request=request,
        )
        owner_ids = {p.pk for p in owners}
        continuing = {o.person_id for o in current} & owner_ids
        account_id = created[0].account_id if created else None
        audit_step(
            "confirmed",
            actor=actor,
            lot=lot,
            request=request,
            metadata={
                "transfer_date": on.isoformat(),
                "kind": sale.get("kind") or "sale",
                "new_people": len(new_people),
                "buyer_ids": ",".join(str(p.pk) for p in owners if p.pk not in continuing),
                "seller_count": len({o.person_id for o in current} - owner_ids),
                "invite": bool(invite),
                "tell": bool(tell),
            },
        )
    # After the commit: mail trouble never undoes the transfer.
    buyers = [p for p in _existing([p.pk for p in owners]) if p.pk not in continuing]
    buyer_rows = _invite(lot, buyers, invite=invite, actor=actor, request=request)
    leaving = []
    seller_account_id = None
    for o in current:
        if o.person_id not in owner_ids and o.person not in leaving:
            leaving.append(o.person)
            seller_account_id = seller_account_id or o.account_id
    agent = {
        "name": sale.get("agent_name") or "",
        "email": sale.get("agent_email") or "",
        "copy": bool(agent_copy and sale.get("agent_email")),
    }
    seller_rows, mailing_id = _tell(
        lot,
        leaving,
        on,
        seller_account_id,
        tell=tell,
        agent=agent,
        actor=actor,
        request=request,
    )
    return {
        "lot_id": lot.pk,
        "transfer_date": on.isoformat(),
        "account_id": account_id,
        "seller_account_id": seller_account_id if leaving else None,
        "buyers": buyer_rows,
        "sellers": seller_rows,
        "mailing_id": mailing_id,
        "agent_copy": agent["copy"] and tell and bool(leaving),
    }


def _invite(lot, buyers, *, invite: bool, actor, request) -> list[dict]:
    from accounts import rollout
    from community import welcome_letter

    rows = {p.pk: {"person_id": p.pk, "how": "not_invited"} for p in buyers}
    if invite:
        to_email = []
        for p in buyers:
            how = buyer_how(p)
            rows[p.pk]["how"] = how
            if how == "email":
                to_email.append(p)
            elif how == "login" and not welcome_letter.after_sale_enabled():
                # With welcome.after_sale on, recording the ownership sent it.
                try:
                    if not welcome_letter.send_after_sale(p, lot, always=True):
                        rows[p.pk]["how"] = "welcome_failed"
                except Exception as exc:  # mail trouble never undoes the sale
                    logger.warning(
                        "transfer.welcome_failed", extra={"exc_type": type(exc).__name__}
                    )
                    rows[p.pk]["how"] = "welcome_failed"
        if to_email:
            result = rollout.send_capped(to_email, actor=actor, request=request)
            for pid in result.capped_ids:
                rows[pid]["how"] = "queued"
            for pid in result.skipped_ids:
                rows[pid]["how"] = "skipped"
            if result.capped_ids:
                _queue(lot.pk, result.capped_ids, actor.pk, attempt=1)
    out = list(rows.values())
    by_how: dict[str, list[str]] = {}
    for row in out:
        by_how.setdefault(row["how"], []).append(str(row["person_id"]))
    audit_step(
        "invitations",
        actor=actor,
        lot=lot,
        request=request,
        metadata={"invite": bool(invite), **{k: ",".join(v) for k, v in sorted(by_how.items())}},
    )
    return out


# --- The previous owners: notice, settlement statement, copies ---------------------


def settlement(lot, account_id: int | None, on: datetime.date):
    """(account, statement) of the sellers' ownership account from its
    opening through the transfer date (inclusive); (None, None) without one."""
    from ledger.services import period_statement

    if account_id is None:
        return None, None
    with system_access("transfer: the sellers' settlement"):
        account = Account.objects.filter(pk=account_id, lot_id=lot.pk).first()
        if account is None:
            return None, None
        statement = period_statement(
            lot.pk, account.opened_on, on + datetime.timedelta(days=1), account=account.pk
        )
    return account, statement


def _contribution_note(account) -> str:
    """The capital contribution on this sale for the settlement statement:
    it is the buyer's, so it is a note, never a line on the seller's account."""
    from core.money import format_cents
    from ledger.models import CapitalContribution

    with system_access("transfer: contribution note"):
        c = CapitalContribution.objects.filter(seller_account=account).order_by("-id").first()
    if c is None:
        return ""
    how = {
        "charge": "charged to the buyer's new account",
        "closing": "collected at closing by the title company"
        + (f" (check {c.check_reference})" if c.check_reference else ""),
        "exempt": "exemption requested; nothing is charged unless the board declines it",
    }.get(c.method, "")
    return (
        f"Capital contribution on this sale: {format_cents(c.amount_cents)}, paid by the "
        f"buyer, {how}. It is not part of this account."
    )


def settlement_pdf(lot, account, statement, on, names: str) -> bytes:
    """The sellers' settlement statement (house-style account statement
    through the transfer date, the capital contribution noted)."""
    from ledger.letters import period_statement_pdf

    return period_statement_pdf(
        name=names,
        lot=lot,
        account_number=account.number,
        start=account.opened_on,
        end=on,
        statement=statement,
        totals=True,
        note=_contribution_note(account),
    )


def _association() -> str:
    from community.models import CommunityProfile

    return CommunityProfile.get().legal_name or settings.SITE_NAME


def balance_paragraph(balance_cents: int | None, on, *, has_login: bool | None) -> str:
    """Their balance on the transfer date in plain words: a credit (the board
    refunds it), an amount still owed (how to pay it) or settled."""
    from core.money import format_cents
    from ledger.letters import balance_questions

    if balance_cents is None:
        return ""
    if balance_cents < 0:
        return (
            f"Your account shows a credit of {format_cents(-balance_cents)} as of "
            f"{_long(on)}. The board will refund it to you."
        )
    if balance_cents > 0:
        from payments.services import checks_accepted

        # Former owners keep read-only access and cannot pay in the portal, so
        # by check only while checks are accepted (D161); otherwise the board
        # arranges it.
        if checks_accepted():
            q = balance_questions()
            where = ", ".join(q["remit_lines"])
            pay = f"Please pay it by check payable to {q['payable_to']}" + (
                f", mailed to {where}" if where else ""
            )
        else:
            pay = "Please contact the board to arrange payment"
        seen = {
            True: " You can see it in My history when you sign in.",
            False: "",
            None: " With a portal login you can also see it in My history.",
        }[has_login]
        return (
            f"Your account shows {format_cents(balance_cents)} still owed as of "
            f"{_long(on)}. {pay}.{seen}"
        )
    return f"Your account is settled: nothing is owed as of {_long(on)}."


def notice_paragraphs(
    lot,
    on: datetime.date,
    *,
    has_login: bool | None,
    balance_cents: int | None = None,
    statement: bool = False,
) -> list[str]:
    """The previous owners' notice, in plain words (``has_login`` None: a
    letter that may reach either)."""
    from ledger.letters import balance_questions

    contact = balance_questions()["contact"] or "the association's management office"
    paras = [
        f"The association has recorded the transfer of {lot.street_address} to its new "
        f"owners on {_long(on)}.",
        f"Your access to this home in the owner portal ends on {_long(on)}.",
        "Automatic payments for this home have been stopped: nothing more is charged "
        "automatically.",
    ]
    balance = balance_paragraph(balance_cents, on, has_login=has_login)
    if balance:
        paras.append(balance)
    if statement:
        paras.append(
            "Your settlement statement, your account through the transfer date, is "
            + ("attached." if has_login is not None else "enclosed.")
        )
    login = (
        "After that date you can still sign in with your login: the portal then shows My "
        "history, your statements and requests from your time as an owner (read only), "
        "where you can download your final statement."
    )
    ask = f"For your final statement or any question about your balance, contact {contact}."
    if has_login is True:
        paras += [login, f"Questions about your balance: {contact}."]
    elif has_login is False:
        paras.append(ask)
    else:
        paras += [
            "If you have a portal login, you can still sign in after that date: the portal "
            "then shows My history, your statements and requests from your time as an owner "
            "(read only), where you can download your final statement.",
            ask,
        ]
    paras.append(
        f"Thank you for being part of {_association()}. We wish you all the best in your new home."
    )
    return paras


def _tell(
    lot, leaving, on, seller_account_id, *, tell: bool, agent: dict, actor, request
) -> tuple[list[dict], int | None]:
    rows = []
    paper = []
    if not tell or not leaving:
        rows = [{"person_id": p.pk, "how": "not_told"} for p in leaving]
        if leaving:
            _audit_told(lot, rows, None, actor=actor, request=request)
        return rows, None
    account, statement = settlement(lot, seller_account_id, on)
    balance = statement.balance if statement is not None else None
    names = services._names([p.display_name for p in leaving])
    data = settlement_pdf(lot, account, statement, on, names) if account is not None else None
    for person in leaving:
        how, addresses = seller_how(person)
        if how == "email":
            try:
                _send_notice(person, lot, on, addresses, balance=balance, pdf_data=data)
            except Exception as exc:  # mail trouble never undoes the sale
                logger.warning("transfer.notice_failed", extra={"exc_type": type(exc).__name__})
                how = "email_failed"
        else:
            paper.append(person)
        rows.append({"person_id": person.pk, "how": how})
    mailing_id = None
    if paper:
        mailing_id = _prepare_letters(
            lot,
            paper,
            on,
            balance=balance,
            statement=data is not None,
            actor=actor,
            request=request,
        )
    copy = notice_paragraphs(
        lot, on, has_login=None, balance_cents=balance, statement=data is not None
    )
    board = _board_copy(lot, copy, rows)
    agent_sent = False
    if agent["copy"]:
        try:
            _agent_copy(agent, lot, copy, data)
            agent_sent = True
        except Exception as exc:  # mail trouble never undoes the sale
            logger.warning("transfer.agent_copy_failed", extra={"exc_type": type(exc).__name__})
    _audit_told(
        lot,
        rows,
        mailing_id,
        board_copy=board,
        agent_copy=agent_sent,
        balance_kind="none"
        if balance is None
        else ("credit" if balance < 0 else "owed" if balance > 0 else "settled"),
        actor=actor,
        request=request,
    )
    return rows, mailing_id


def _audit_told(lot, rows, mailing_id, *, actor, request, **extra) -> None:
    by_how: dict[str, list[str]] = {}
    for row in rows:
        by_how.setdefault(row["how"], []).append(str(row["person_id"]))
    audit_step(
        "sellers_told",
        actor=actor,
        lot=lot,
        request=request,
        metadata={
            "mailing_id": mailing_id,
            **extra,
            **{k: ",".join(v) for k, v in sorted(by_how.items())},
        },
    )


def _long(day: datetime.date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _send_notice(person, lot, on, addresses: list[str], *, balance, pdf_data) -> None:
    from django.core.mail import EmailMessage

    paras = notice_paragraphs(
        lot,
        on,
        has_login=bool(person.user_id),
        balance_cents=balance,
        statement=pdf_data is not None,
    )
    body = "\n\n".join([f"Dear {person.display_name},", *paras, f"-- \n{settings.SITE_NAME}"])
    message = EmailMessage(
        subject=f"{settings.SITE_NAME}: your home's transfer is recorded",
        body=body,
        to=addresses,
    )
    if pdf_data is not None:
        message.attach("settlement-statement.pdf", pdf_data, "application/pdf")
    message.send()
    record_event(
        "transfer_flow.notice_emailed",
        target=person,
        metadata={"person_id": person.pk, "lot_id": lot.pk},
    )


def _board_copy(lot, paras: list[str], rows: list[dict]) -> bool:
    """A copy to the board as board mail ("[Board] ", digest-aware, D64)."""
    from comms.notify import mail_board

    told = {
        "email": sum(1 for r in rows if r["how"] == "email"),
        "paper": sum(1 for r in rows if r["how"] == "paper"),
    }
    head = (
        f"Copy of the notice to the previous owners of {lot.street_address} "
        f"({told['email']} by email, {told['paper']} by post from Paper mail). "
        f"The home's page: {settings.PORTAL_BASE_URL}{reverse('lot_detail', args=[lot.pk])}"
    )
    body = "\n\n".join([head, "---", *paras, f"-- \n{settings.SITE_NAME}"])
    try:
        mail_board(
            services.board_emails(),
            subject=f"Copy: notice to the previous owners of {lot.street_address}",
            body=body,
            area="People",
        )
    except Exception as exc:  # mail trouble never undoes the sale
        logger.warning("transfer.board_copy_failed", extra={"exc_type": type(exc).__name__})
        return False
    return True


def _agent_copy(agent: dict, lot, paras: list[str], pdf_data) -> None:
    """The closing agent's copy, only when the board ticked it (it shares the
    sellers' balance with a third party). The address is never recorded."""
    from django.core.mail import EmailMessage

    greeting = f"Dear {agent['name']}," if agent["name"] else "Hello,"
    body = "\n\n".join(
        [
            greeting,
            f"For your file: the association has recorded the transfer of "
            f"{lot.street_address}. This is a copy of the notice sent to the previous "
            "owners" + (", with their settlement statement attached." if pdf_data else "."),
            "---",
            *paras,
            f"-- \n{settings.SITE_NAME}",
        ]
    )
    message = EmailMessage(
        subject=f"{settings.SITE_NAME}: transfer of {lot.street_address} recorded",
        body=body,
        to=[agent["email"]],
    )
    if pdf_data is not None:
        message.attach("settlement-statement.pdf", pdf_data, "application/pdf")
    message.send()


def _prepare_letters(lot, people, on, *, balance, statement, actor, request) -> int | None:
    """One Paper mail mailing for this home's previous owners who get post
    (one letter per postal address), to print and mail from Paper mail with
    the settlement statement (the finish page's download)."""
    from comms import papermail

    if not can(actor, "mail.print"):
        return None
    groups: dict[tuple, dict] = {}
    for person in people:
        address, _source = services.postal_address(person, lot)
        key = services._address_key(address)
        group = groups.setdefault(
            key, {"lot": lot, "people": [], "names": [], "address": address.strip()}
        )
        group["people"].append(person.pk)
        group["names"].append(person.display_name)
    letters = list(groups.values())
    for g in letters:
        g["owner_names"] = services._names(g["names"])
    body = "\n\n".join(
        notice_paragraphs(lot, on, has_login=None, balance_cents=balance, statement=statement)
    )
    try:
        mailing = papermail.create_mailing(
            actor=actor,
            defaults=papermail.source_defaults(),
            subject="Your home's transfer is recorded",
            body=body,
            lot_id=lot.pk,
            groups=letters,
            request=request,
        )
    except papermail.PaperMailError:
        return None
    return mailing.pk


# --- The daily cap: invitations that wait for tomorrow ----------------------------


def _tomorrow() -> datetime.datetime:
    day = timezone.localdate() + datetime.timedelta(days=1)
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(0, 10)))


def _queue(lot_id: int, person_ids, actor_id: int, *, attempt: int) -> None:
    from community.tasks import send_queued_transfer_invitations

    ids = [int(x) for x in person_ids]

    def defer():
        send_queued_transfer_invitations.configure(schedule_at=_tomorrow()).defer(
            lot_id=lot_id, person_ids=ids, actor_id=actor_id, attempt=attempt
        )

    transaction.on_commit(defer)


def send_queued(lot_id: int, person_ids, actor_id: int, attempt: int = 1) -> int:
    """Worker: send the invitations the daily cap held back, as the board
    member who confirmed the transfer (still on the board), to the new owners
    who still have no login, an email and no open invitation. Those over
    the cap again wait one more day, for up to ``QUEUE_DAYS``."""
    from accounts import rollout
    from accounts.models import Invitation, User

    ids = [int(x) for x in person_ids]
    with system_access("queued transfer invitations"):
        actor = User.objects.filter(pk=actor_id, is_active=True).first()
    if actor is None or not can(actor, "invite.send"):
        record_event("transfer_flow.queue_dropped", metadata={"lot_id": lot_id, "count": len(ids)})
        return 0
    with system_access("queued transfer invitations"):
        owners = set(
            Ownership.objects.filter(
                lot_id=lot_id, person_id__in=ids, end_date__isnull=True
            ).values_list("person_id", flat=True)
        )
        waiting = set(
            Invitation.objects.pending()
            .filter(person_id__in=ids)
            .values_list("person_id", flat=True)
        )
        people = [
            p
            for p in Person.objects.filter(pk__in=ids, user__isnull=True).exclude(email="")
            if p.pk in owners and p.pk not in waiting
        ]
    result = rollout.send_capped(people, actor=actor)
    if result.capped_ids and attempt < QUEUE_DAYS:
        _queue(lot_id, result.capped_ids, actor_id, attempt=attempt + 1)
    record_event(
        "transfer_flow.queued_sent",
        actor=actor,
        metadata={
            "lot_id": lot_id,
            "sent": result.sent,
            "capped": result.capped,
            "skipped": result.skipped,
            "attempt": attempt,
        },
    )
    return result.sent


# --- The finish page and My items -------------------------------------------------


def summary(result: dict, *, actor) -> dict:
    """The finish page from the stored result (ids) and today's records."""
    from accounts.models import Invitation

    lot = Lot.objects.for_user(actor).filter(pk=result["lot_id"]).first()
    if lot is None:
        return {}
    ids = [r["person_id"] for r in result["buyers"] + result["sellers"]]
    people = {p.pk: p for p in Person.objects.for_user(actor).filter(pk__in=ids)}
    with system_access("transfer finish: invitations"):
        latest = {}
        for inv in Invitation.objects.filter(person_id__in=ids).order_by("created_at", "id"):
            latest[inv.person_id] = inv
        account_id = result["account_id"]
        account = Account.objects.filter(pk=account_id).first() if account_id else None

    def rows(items, words):
        out = []
        for r in items:
            person = people.get(r["person_id"])
            if person is None:
                continue
            inv = latest.get(person.pk)
            out.append(
                {
                    "person": person,
                    "how": r["how"],
                    "text": words[r["how"]].format(email=person.email),
                    "invitation": inv.status if inv is not None else "",
                }
            )
        return out

    buyers = rows(result["buyers"], HOW_BUYER)
    return {
        "lot": lot,
        "date": datetime.date.fromisoformat(result["transfer_date"]),
        "account": account,
        "buyers": buyers,
        "sellers": rows(result["sellers"], HOW_SELLER),
        "mailing_id": result.get("mailing_id"),
        "letter_ids": [b["person"].pk for b in buyers if b["how"] == "letter"],
        "rollout_url": reverse("rollout"),
        "seller_account_id": result.get("seller_account_id"),
        "seller_credit": _refundable(actor, result.get("seller_account_id")),
        "told": any(r["how"] in ("email", "paper") for r in result["sellers"]),
        "agent_copy": bool(result.get("agent_copy")),
    }


def _refundable(actor, account_id) -> int:
    """The sellers' credit the board can refund now (the existing owner
    refund, D52), for the finish page's link; 0 when none or not allowed."""
    from core import features

    if not account_id or not (
        can(actor, "disbursement.propose") and features.enabled("disbursements")
    ):
        return 0
    from ledger.disbursements import account_credit, reserved_cents

    with system_access("transfer finish: sellers' credit"):
        account = Account.objects.filter(pk=account_id, closed_on__isnull=False).first()
        if account is None:
            return 0
        return max(0, account_credit(account) - reserved_cents(account.pk))


def board_items(user) -> list:
    """My items: a new owner recorded by Transfer to new owner who could not
    be invited (no email, printed invitations off) or whose printed letter
    still waits, while they have no login and no open invitation. Never on
    one's own home (D65)."""
    from accounts.models import Invitation
    from audit.models import AuditEvent
    from core import conflicts
    from core.my_items import Item

    if not can(user, "invite.send"):
        return []
    since = timezone.now() - datetime.timedelta(days=ITEMS_DAYS)
    wanted: dict[int, tuple[int, str]] = {}
    for meta in AuditEvent.objects.filter(
        action="transfer_flow.invitations", occurred_at__gte=since
    ).values_list("metadata", flat=True):
        for how in ("none", "letter"):
            for pid in (meta.get(how) or "").split(","):
                if pid.isdigit():
                    wanted[int(pid)] = (int(meta.get("lot_id") or 0), how)
    if not wanted:
        return []
    with system_access("transfer: owners not invited"):
        open_ = set(
            Invitation.objects.pending()
            .filter(person_id__in=list(wanted))
            .values_list("person_id", flat=True)
        )
        owned = {
            (o.person_id, o.lot_id): o
            for o in Ownership.objects.filter(
                person_id__in=list(wanted), end_date__isnull=True
            ).select_related("person", "lot")
        }
    out = []
    for pid, (lot_id, how) in sorted(wanted.items()):
        own = owned.get((pid, lot_id))
        if own is None or own.person.user_id or pid in open_:
            continue
        if conflicts.own_matter(user, own.lot):
            continue
        if how == "letter" and _paper_on():
            detail = "No email on record: print their invitation letter from Roll-out"
            url = reverse("rollout") + "?status=paper"
        else:
            detail = (
                "No email on record and printed invitations are off: add their email, or "
                "switch on printed invitations, then invite them from Roll-out"
            )
            url = reverse("person_detail", args=[pid])
        out.append(
            Item(
                "People",
                f"New owner {own.person.display_name} ({own.lot.label}) has no invitation",
                detail,
                url,
                "warning",
            )
        )
    return out
