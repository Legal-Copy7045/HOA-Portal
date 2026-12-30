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
* each previous owner who is leaving gets a short notice the way the board
  ticked on the review (owner 2026-12-02): by email (ticked by default when
  they have an email), by post to a forwarding address (ticked by default
  when they have no email or did not choose email notices, D44), both, or
  neither with an explicit "Don't tell". The posted letter is one Paper
  mail mailing for the home (grouped by postal address) with the settlement
  statement printed as its following pages; when a print-and-mail service is
  set up it is sent through it at once (First-Class), otherwise it waits in
  Paper mail to print. A service failure never undoes the transfer: the
  mailing stays in Paper mail, not sent, with a My item to send it again.

Board only (``ownership.manage``), never on one's own home (D65, the same
refusal as the transfer itself). Audit: one event per step outcome, ids and
counts only, never a name, address or email.
"""

from __future__ import annotations

import datetime
import logging

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from audit.services import record_event
from community import services
from community.models import Account, Lot, Ownership, Person, today
from core import pdf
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
    "email to their record (or switch on printed invitations), then invite them from Invitations",
    "login": "Already has a login: the welcome letter is emailed to them",
    "login_off": "Has a login that is switched off: nothing is sent",
    "not_invited": "Not invited now (you can invite them later from Invitations)",
    "skipped": "Not invited: their email already belongs to another login, or they were "
    "invited already",
    "closed": "Not invited: owner sign-ups are still closed. Open sign-ups on Pre-launch "
    "message hold, then invite them from Invitations",
    "welcome_failed": "The welcome letter email could not be sent; it is on their Welcome page",
}
# How a previous owner was told (the finish page; ``{service}`` is the
# print-and-mail service's name).
HOW_SELLER = {
    "email": "By email",
    "email_held": "By email, not sent yet: the pre-launch message hold is on and keeps it. "
    "It goes out when a board member opens mail to the community and sends the held "
    "messages; if it is not sent then, My items asks you to mail it",
    "paper": "By mail: the letter is ready to print in Paper mail, with the settlement "
    "statement (if any) as its following pages; print it and mail it in one envelope",
    "service": "By mail: sent through {service} as a First-Class letter, with the settlement "
    "statement (if any) as its following pages",
    "service_queued": "By mail: queued at {service} as a First-Class letter; Paper mail marks it "
    "once {service} accepts it",
    "service_test": "By mail: {service} is in test mode, so it accepted the letter and mails "
    "nothing; the mailing is closed as not sent",
    "service_failed": "By mail: {service} could not send it. The letter waits in Paper mail, not "
    "sent, and My items reminds you to send it again",
    "not_told": "Not told (you chose not to tell them)",
    "email_failed": "The email could not be sent; tell them another way",
    "no_address": "No letter: no forwarding address, and the notice never goes to the home "
    "they sold. Add their forwarding address from My items to send it, or tell them another "
    "way",
    "no_letter": "No letter: Paper mail could not prepare it; tell them another way",
}
# The previous owners' letter in Paper mail (found again when the sale is changed).
LETTER_SUBJECT = "Your home's transfer is recorded"
FORWARD_MAX_LINES, FORWARD_MAX_LINE = 5, 80


class AlreadyConfirmed(Exception):
    """This Confirm was already recorded (a double post, BUG-005)."""


def already_confirmed(token: str) -> bool:
    """Whether the Confirm with this one-time token recorded its transfer."""
    from audit.models import AuditEvent

    return (
        bool(token)
        and AuditEvent.objects.filter(
            action="transfer_flow.confirmed", metadata__confirm_ref=token_ref(token)
        ).exists()
    )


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


def new_token() -> str:
    import secrets

    return secrets.token_urlsafe(18)


def token_ref(token: str) -> str:
    """A keyed reference to a one-time Confirm token (BUG-005): stored with
    the confirmed event so a second post of the same token is recognised."""
    import hashlib

    try:
        from audit.services import hash_identifier

        return hash_identifier(f"transfer-confirm:{token}")[:32]
    except Exception:  # no audit key configured (tests of other parts)
        return hashlib.sha256(f"transfer-confirm:{token}".encode()).hexdigest()[:32]


def agent_reference(email: str) -> tuple[str, str]:
    """(domain, keyed hash) of the closing agent's address for the audit
    (EXP-001): enough to check later where a copy went, never the address."""
    email = (email or "").strip().lower()
    if not email:
        return "", ""
    domain = email.rsplit("@", 1)[-1][:120]
    try:
        from audit.services import hash_identifier

        ref = hash_identifier(f"email:{email}")
    except Exception:
        ref = ""
    return domain, ref


# --- Forwarding addresses for the previous owners' letter (BUG-001) ----------------

_SUFFIXES = {
    "street": "st",
    "avenue": "ave",
    "road": "rd",
    "lane": "ln",
    "court": "ct",
    "drive": "dr",
    "circle": "cir",
    "place": "pl",
    "boulevard": "blvd",
    "terrace": "ter",
    "way": "way",
    "trail": "trl",
    "square": "sq",
    "parkway": "pkwy",
    "highway": "hwy",
    "alley": "aly",
    "crossing": "xing",
    "cove": "cv",
    "ridge": "rdg",
    "heights": "hts",
}


def _street_key(line: str) -> str:
    import re

    words = re.sub(r"[^0-9a-z ]+", " ", (line or "").casefold()).split()
    return " ".join(_SUFFIXES.get(w, w) for w in words)


def is_sold_home(address: str, lot) -> bool:
    """Whether a postal address is the sold home's street address (its first
    line, or any line, matching the home's street ignoring case,
    punctuation and the usual abbreviations)."""
    from community.right_home import at_home

    return at_home(address, lot.street_address)


def clean_forwarding(text: str) -> tuple[str, str]:
    """(address, problem): a typed forwarding address as letter lines, or a
    problem to show. Empty is allowed (no letter)."""
    lines = [" ".join(x.split()) for x in (text or "").splitlines() if x.strip()]
    if not lines:
        return "", ""
    if len(lines) < 2:
        return "", "A forwarding address needs at least the street and the town lines."
    if len(lines) > FORWARD_MAX_LINES or any(len(x) > FORWARD_MAX_LINE for x in lines):
        return "", (
            f"A forwarding address is at most {FORWARD_MAX_LINES} lines of "
            f"{FORWARD_MAX_LINE} characters."
        )
    return "\n".join(lines), ""


def forwarding_prefill(person, lot) -> str:
    """Their own mailing address when it is not the sold home (structured, or
    one typed before D44); otherwise empty."""
    address, source = services.postal_address(person, lot)
    if source in ("structured", "old") and address.strip() and not is_sold_home(address, lot):
        return address.strip()
    return ""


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
        from comms import mailhold

        return "closed" if mailhold.invitation_held(email) else "email"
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


def _consented(person) -> bool:
    from community.models import ContactProfile

    with system_access("transfer: how the previous owner is told"):
        return ContactProfile.objects.filter(person=person, electronic_notice_consent=True).exists()


def seller_emails(person) -> list[str]:
    """Where the emailed notice goes: their login's email (else their
    record's) and, when they chose email notices (D44), their other notice
    addresses; [] without an email."""
    address = person.user.email if person.user_id else person.email
    if not address:
        return []
    if _consented(person):
        return [address, *[e for e in services.notice_emails(person) if e != address]]
    return [address]


def _held_now(address: str) -> bool:
    """Whether the pre-launch message hold would keep an email to this
    address back now (the review says so; S5)."""
    from comms import mailhold

    return bool(address) and mailhold.active() and not mailhold.address_allowed(address)


def seller_options(person, lot) -> dict:
    """The review's choices for one leaving owner (owner 2026-12-02): Email
    only when they have an email, ticked by default then; Post ticked by
    default when they have no email or did not choose email notices (D44),
    with the forwarding address prefilled from their own mailing address
    when it is not the sold home."""
    address = person.user.email if person.user_id else person.email
    consent = bool(address) and _consented(person)
    return {
        "email_address": address or "",
        "consent": consent,
        "email": bool(address),
        "email_held": _held_now(address),
        "post": not address or not consent,
        "forwarding": forwarding_prefill(person, lot),
        "skip": False,
    }


def read_choices(post, sellers: list[dict], lot, *, tell: bool) -> tuple[dict, list[str]]:
    """({person id: {email, post, address, skip, forward}}, problems) from the
    review's form. Post needs a valid forwarding address that is not the sold
    home (BUG-001); neither Email nor Post needs "Don't tell <name>". With
    "Tell the previous owners" unticked nobody is told and nothing is checked."""
    choices: dict = {}
    problems: list[str] = []
    for s in sellers:
        pid = s["person"].pk
        raw = post.get(f"forward_{pid}", "") or ""
        row = {
            "email": post.get(f"email_{pid}") == "1" and bool(s["email_address"]),
            "post": post.get(f"post_{pid}") == "1",
            "skip": post.get(f"skip_{pid}") == "1",
            "forward": raw[: FORWARD_MAX_LINES * (FORWARD_MAX_LINE + 2)],
            "address": "",
        }
        choices[pid] = row
        # A valid forwarding address is kept on their record (owner
        # 2026-12-02), ticked for Post or not.
        typed, bad = clean_forwarding(raw)
        usable = typed and not bad and not is_sold_home(typed, lot)
        if usable and services.parse_postal_lines(typed):
            row["address"] = typed
        if not tell:
            continue
        if row["post"]:
            address, problem = clean_forwarding(raw)
            if not problem and not address:
                problem = (
                    "Mail needs their forwarding mailing address (where they get mail after the "
                    "sale), or uncheck Mail."
                )
            if not problem and is_sold_home(address, lot):
                problem = (
                    "that is the home being sold. Enter where they will get mail, or uncheck Mail."
                )
            if not problem and not services.parse_postal_lines(address):
                problem = (
                    "the forwarding address does not read as a US address: the street, then "
                    '"City, ST 12345".'
                )
            if problem:
                problems.append(f"{s['name']}: {problem}")
            row["address"] = address
        if not row["email"] and not row["post"] and not row["skip"]:
            problems.append(
                f'{s["name"]}: check Email or Mail, or check "Don\'t tell {s["name"]}".'
            )
    return choices, problems


def post_service() -> dict:
    """What happens to a posted letter on Confirm: sent through the chosen
    print-and-mail service when it is ready (``print_mail.service_ready``,
    the Paper mail page's own checks), else prepared in Paper mail."""
    from comms import print_mail

    ready, why = print_mail.service_ready(enclosure=True)
    chosen = print_mail.feature_on() and print_mail.provider() != print_mail.SELF
    return {
        "ready": ready,
        "name": print_mail.provider_name() if chosen else "",
        "test": bool(print_mail.test_mode()) if ready else False,
        "why": why if chosen else "",
    }


def _current(lot, on) -> list[Ownership]:
    with system_access("transfer: current owners"):
        return list(
            Ownership.objects.filter(lot=lot)
            .active(on)
            .select_related("person", "person__user")
            .order_by("start_date", "pk")
        )


def may_stay(lot, data: dict) -> list[Person]:
    """Today's owners who could stay in "another transfer" (to a spouse or a trust) and are
    not on the list of new owners yet; none for a sale. The portal treats everyone left out
    as a seller, so the board answers for each of them (#830, S3)."""
    if (data["sale"] or {}).get("kind") != "other":
        return []
    out = []
    for o in _current(lot, _date(data)):
        if o.person_id not in data["existing"] and o.person not in out:
            out.append(o.person)
    return out


def stays(lot, data: dict) -> bool:
    """Whether one of today's owners is among the new ones."""
    return any(o.person_id in data["existing"] for o in _current(lot, _date(data)))


def _existing(ids) -> list[Person]:
    with system_access("transfer: chosen people"):
        found = {p.pk: p for p in Person.objects.filter(pk__in=ids).select_related("user")}
    return [found[i] for i in ids if i in found]


def _contribution_cents(on, *, continuing) -> int | None:
    """What Confirm would charge the buyers today for a transfer on that day
    (None: nothing; a household carrying on pays nothing)."""
    from ledger.services import capital_contribution_terms

    terms = None if continuing else capital_contribution_terms(on)
    return terms.amount_cents if terms else None


def plan(lot, data: dict) -> dict:
    """The review: who loses access and is told how, who is invited and how.
    Nothing is recorded."""
    from accounts import rollout
    from community import welcome_letter
    from payments import opening_hold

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
    kept = data.get("seller_choices") or {}
    for o in current:
        if o.person_id in seen or o.person_id in {p.pk for p in continuing}:
            continue
        seen.add(o.person_id)
        options = seller_options(o.person, lot)
        # What the board ticked before a refused Confirm, shown again.
        before = kept.get(str(o.person_id)) or kept.get(o.person_id)
        if before:
            options.update(
                email=bool(before.get("email")) and bool(options["email_address"]),
                post=bool(before.get("post")),
                skip=bool(before.get("skip")),
                forwarding=before.get("forward") or "",
            )
        sellers.append(
            {
                "name": o.person.display_name,
                "person": o.person,
                "has_login": bool(o.person.user_id),
                "holds": services.positions_held(o.person),
                **options,
            }
        )
    from ledger.services import capital_contribution_terms

    terms = capital_contribution_terms(on)  # what Confirm charges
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
        "as_of": min(on, today()),
        "post_service": post_service() if sellers else None,
        "balance_unknown": opening_hold.balance_unknown(lot.pk),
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
    lot,
    data: dict,
    *,
    invite: bool,
    tell: bool,
    agent_copy: bool = False,
    actor,
    request=None,
    token: str = "",
    forwarding: dict | None = None,
    choices: dict | None = None,
) -> dict:
    """Record the transfer (one transaction), then invite the new owners and
    tell the previous ones. Returns the finish page's summary (ids only).

    ``token``: the review page's one-time Confirm token (BUG-005). The lot's
    row is locked for the transfer and the token is consumed with it, so a
    double post records the sale once (the second raises
    ``AlreadyConfirmed``). ``choices``: {person id: {"email", "post",
    "address"}} from the review (``read_choices``, owner 2026-12-02); without
    it each previous owner is told as ``seller_how`` says, by post to
    ``forwarding`` ({person id: forwarding address}, BUG-001)."""
    guard(actor, lot, request)
    if not data.get("sale"):
        raise TransferFlowError("Start with the sale details.")
    if not data["existing"] and not data["new"]:
        raise TransferFlowError("Add at least one new owner.")
    if data.get("token") and token != data["token"]:
        raise TransferFlowError("This review is out of date: check it and confirm again.")
    sale = data["sale"]
    on = _date(data)
    ref = token_ref(token) if token else ""
    with transaction.atomic():
        with system_access("transfer: lock the home"):
            Lot.objects.select_for_update().filter(pk=lot.pk).first()
        if already_confirmed(token):
            raise AlreadyConfirmed()
        current = _current(lot, on)
        seen = data.get("owners_seen")
        if seen is not None and sorted({o.person_id for o in current}) != sorted(seen):
            raise TransferFlowError(
                "The owners of this home changed since you opened the review: check it again."
            )
        if "contribution_seen" in data and data["contribution_seen"] != _contribution_cents(
            on, continuing={o.person_id for o in current} & set(data["existing"])
        ):
            raise TransferFlowError(
                "The capital contribution changed since you opened the review: check it again."
            )
        if any(_email_on_record(n.get("email")) for n in data["new"]):
            raise TransferFlowError(
                "Someone in the portal now has a new owner's email: go back and choose them "
                "from the list instead."
            )
        new_people = [_create_new(n, actor=actor, request=request) for n in data["new"]]
        owners = _existing(data["existing"]) + new_people
        if len(owners) != len(data["existing"]) + len(new_people):
            raise TransferFlowError("Someone you chose is no longer in the portal: go back.")
        # Refused here, before the sale is recorded, never halfway through the finish.
        staying = {o.person_id for o in current}
        _check_follow_ups(
            actor,
            invites=invite and any(buyer_how(p) == "email" for p in owners if p.pk not in staying),
            choices=choices,
            forwarding=forwarding,
        )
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
                "confirm_ref": ref,
            },
        )
    # After the commit: mail trouble never undoes the transfer.
    buyers = [p for p in _existing([p.pk for p in owners]) if p.pk not in continuing]
    sent = {
        o.person_id: not o.letter_failed
        for o in created
        if o.person_id not in continuing and services.letter_after_sale(o)
    }
    buyer_rows = _invite(lot, buyers, invite=invite, sent=sent, actor=actor, request=request)
    leaving = []
    seller_account_id = None
    for o in current:
        if o.person_id not in owner_ids and o.person not in leaving:
            leaving.append(o.person)
            seller_account_id = seller_account_id or o.account_id
    if continuing:
        # The household carries on (BUG-003): the account is the remaining
        # owners' live account, never the leaving owner's settlement.
        seller_account_id = None
    as_of = min(on, today())
    agent = {
        "name": sale.get("agent_name") or "",
        "email": sale.get("agent_email") or "",
        "copy": bool(agent_copy and sale.get("agent_email")),
    }
    if choices is None:
        choices = {}
        for person in leaving:
            how, _addresses = seller_how(person)
            fwd = forwarding or {}
            choices[person.pk] = {
                "email": how == "email",
                "post": how != "email",
                "address": fwd.get(person.pk) or fwd.get(str(person.pk)) or "",
            }
    from payments import opening_hold

    kept = _keep_forwarding(leaving, choices, lot, actor=actor, request=request)
    seller_rows, mailing_id, posted = _tell(
        lot,
        leaving,
        on,
        seller_account_id,
        tell=tell,
        agent=agent,
        actor=actor,
        request=request,
        continuing=bool(continuing),
        choices=choices,
    )
    agent_wanted = agent["copy"] and tell and bool(leaving)
    agent_sent = agent_wanted and bool(agent.get("sent"))
    return {
        "lot_id": lot.pk,
        "transfer_date": on.isoformat(),
        "as_of": as_of.isoformat(),
        "account_id": account_id,
        "seller_account_id": seller_account_id if leaving else None,
        "balance_unknown": opening_hold.balance_unknown(lot.pk),  # as the notice was sent
        "continuing": bool(continuing),
        "buyers": buyer_rows,
        "sellers": seller_rows,
        "mailing_id": mailing_id,
        # The print-and-mail service's name and, when it was not used or
        # failed, why in plain words (the finish page only, never audited).
        "post_service": posted,
        # The forwarding addresses now on their records (the finish page).
        "addresses": kept,
        "agent_copy": agent_sent,
        "agent_failed": agent_wanted and not agent_sent,
        # Shown on the finish page only (kept in the session, never audited).
        "agent_email": agent["email"] if agent_wanted else "",
        "confirm_ref": ref,
    }


def _keep_forwarding(leaving, choices: dict, lot, *, actor, request) -> list[dict]:
    """Each leaving owner's forwarding address typed on the review, kept as
    their mailing address for post (``services.record_mailing_address``,
    the change history keeps an earlier one), so later letters about their
    old account go there, never to the sold home. Returns, for the finish
    page, {person_id, changed, previous, now}; trouble never undoes the sale."""
    from core import fresh_mfa

    out = []
    for person in leaving:
        choice = choices.get(person.pk) or choices.get(str(person.pk)) or {}
        address = (choice.get("address") or "").strip()
        fields = services.parse_postal_lines(address) if address else None
        if not fields or is_sold_home(address, lot):
            continue
        try:
            done = services.record_mailing_address(
                person,
                **fields,
                actor=actor,
                request=request,
                via="transfer",
                # Confirm asked for the check when an address is kept (the
                # review view, 0.60.0 review EXP-001); trusted server code
                # (no request) has nobody to ask.
                fresh_checked=request is None or fresh_mfa.is_fresh(request),
            )
        except (services.CommunityError, services.FreshCheckNeeded) as exc:
            logger.warning("transfer.address_not_kept", extra={"exc_type": type(exc).__name__})
            continue
        out.append({"person_id": person.pk, **done})
    return out


def _email_on_record(email) -> bool:
    email = (email or "").strip()
    if not email:
        return False
    from accounts.models import User

    with system_access("transfer: email already on a record"):
        return (
            Person.objects.filter(email__iexact=email).exists()
            or User.objects.filter(email__iexact=email).exists()
        )


def _check_follow_ups(actor, *, invites, choices, forwarding) -> None:
    """The steps chosen for after the sale need their own permissions."""
    if invites and not can(actor, "invite.send"):
        raise TransferFlowError(
            "The Board permissions don't let you send invitations: clear \u201cInvite the new "
            "owners now\u201d and ask a board member who may to invite them."
        )
    kept = [(c or {}).get("address") for c in (choices or {}).values()]
    kept += list((forwarding or {}).values())
    if any((a or "").strip() for a in kept) and not can(actor, "person.manage"):
        raise TransferFlowError(
            "The Board permissions don't let you change a person's mailing address: leave the "
            "forwarding address empty and ask a board member who may to record it."
        )


def out_of_date(data: dict) -> None:
    """The sale or the new owners changed: a review opened before can't confirm this, and
    who stays is asked again."""
    data.pop("nobody_stays", None)
    if data.get("token"):
        data["token"] = new_token()


def _invite(lot, buyers, *, invite: bool, sent: dict[int, bool], actor, request) -> list[dict]:
    from accounts import rollout
    from community import welcome_letter

    rows = {p.pk: {"person_id": p.pk, "how": "not_invited"} for p in buyers}
    # ``sent``: recording the sale emailed them the welcome letter, invited or not; whether
    # it went.
    after_sale = {p.pk: "login" if sent[p.pk] else "welcome_failed" for p in buyers if p.pk in sent}
    for p in buyers:
        if p.pk in after_sale and buyer_how(p) == "login":
            rows[p.pk]["how"] = after_sale[p.pk]
    if invite:
        to_email = []
        for p in buyers:
            how = buyer_how(p)
            if how == "login" and p.pk in after_sale:
                continue
            rows[p.pk]["how"] = how
            if how == "email":
                to_email.append(p)
            elif how == "login":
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
            for pid in result.closed_ids:
                rows[pid]["how"] = "closed"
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


def _settlement_args(lot, account, statement, on, names: str, *, transfer_on=None) -> dict:
    note = _contribution_note(account)
    later = later_charges_sentence(on, transfer_on)
    return {
        "name": names,
        "lot": lot,
        "account_number": account.number,
        "start": account.opened_on,
        "end": on,
        "statement": statement,
        "totals": True,
        "former": True,
        "note": " ".join(x for x in (later, note) if x),
        "heading": f"Settlement statement: your account from {_long(account.opened_on)} to "
        f"{_long(on)}",
    }


def settlement_paragraphs(lot, account, statement, on, names: str, *, transfer_on=None) -> list:
    """The sellers' settlement statement (house-style account statement
    through ``on``, the capital contribution noted). For a future transfer
    ``on`` is today and ``transfer_on`` the transfer date: the note says that
    charges posted before it are still theirs (BUG-004). It carries no
    envelope address: posted, it follows the letter in the same envelope."""
    from ledger.letters import period_statement_paragraphs

    return period_statement_paragraphs(
        **_settlement_args(lot, account, statement, on, names, transfer_on=transfer_on)
    )


def settlement_pdf(lot, account, statement, on, names: str, *, transfer_on=None) -> bytes:
    from ledger.letters import period_statement_pdf

    return period_statement_pdf(
        **_settlement_args(lot, account, statement, on, names, transfer_on=transfer_on)
    )


def enclosure_spec(lot, seller_account_id, as_of, transfer_on, people) -> dict:
    """The settlement statement as a Paper mail enclosure: ids and dates only."""
    return {
        "kind": "transfer_settlement",
        "lot": lot.pk,
        "account": int(seller_account_id),
        "as_of": as_of.isoformat(),
        "transfer_on": transfer_on.isoformat(),
        "people": [int(p.pk) for p in people],
    }


def enclosure_paragraphs(spec: dict):
    """(paragraphs, margin) of the settlement statement a Paper mail letter
    carries (``enclosure_spec``), made again from the ledger; None when the
    account is gone."""
    from ledger.letters import STATEMENT_MARGIN

    try:
        as_of = datetime.date.fromisoformat(spec["as_of"])
        transfer_on = datetime.date.fromisoformat(spec["transfer_on"])
        lot_id, account_id = int(spec["lot"]), int(spec["account"])
        ids = [int(x) for x in spec.get("people") or []]
    except (KeyError, TypeError, ValueError):
        return None
    with system_access("paper mail: the settlement statement enclosed"):
        lot = Lot.objects.filter(pk=lot_id).first()
        found = {p.pk: p.display_name for p in Person.objects.filter(pk__in=ids)}
    if lot is None:
        return None
    account, statement = settlement(lot, account_id, as_of)
    if account is None:
        return None
    names = services._names([found[i] for i in ids if i in found])
    paras = settlement_paragraphs(lot, account, statement, as_of, names, transfer_on=transfer_on)
    return paras, STATEMENT_MARGIN


def later_charges_sentence(as_of, transfer_on) -> str:
    """For a transfer dated after today (BUG-004)."""
    if transfer_on is None or transfer_on <= as_of:
        return ""
    return (
        f"This balance is as of {_long(as_of)}. Charges that post before the transfer date, "
        f"{_long(transfer_on)} (such as the next assessment), will still be on your account."
    )


# D-BALANCE-UNKNOWN: before the opening balances are loaded.
BALANCE_UNKNOWN = (
    "This notice doesn't state your balance: the accounts from before this portal haven't been "
    "carried over yet. Anything you owe, or any credit, through the transfer date is settled "
    "from the association's earlier records."
)


def _association() -> str:
    from community.models import CommunityProfile

    return CommunityProfile.get().legal_name or settings.SITE_NAME


def balance_paragraph(
    balance_cents: int | None, on, *, has_login: bool | None, transfer_on=None
) -> str:
    """Their balance as of ``on`` (the transfer date, or today for a future
    transfer, BUG-004) in plain words: a credit (the board refunds it), an
    amount still owed (how to pay it) or settled."""
    text = _balance_words(balance_cents, on, has_login=has_login)
    later = later_charges_sentence(on, transfer_on)
    return f"{text} {later}" if text and later else text


def _balance_words(balance_cents: int | None, on, *, has_login: bool | None) -> str:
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
        from payments.services import former_owner_checks

        # Former owners keep read-only access and cannot pay in the portal, so
        # by check unless the board said no checks (D161); then the board
        # arranges it.
        if former_owner_checks():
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
    continuing: bool = False,
    as_of: datetime.date | None = None,
    copy: bool = False,
    unknown: bool = False,
) -> list[str]:
    """The previous owners' notice, in plain words (``has_login`` None: a
    letter that may reach either; ``copy``: the board's and the closing
    agent's email copy of both notices). ``continuing``: only some owners leave and
    the household carries on (BUG-003): their name comes off the home, the
    account continues with the remaining owners, and nothing is said about a
    balance, a refund, autopay or a settlement statement. ``as_of``: the day
    the balance is stated for (today for a future transfer, BUG-004). ``unknown``:
    the balances from before the portal aren't loaded, so none is stated."""
    contact = pdf.letter_contact()
    if continuing:
        return _removed_paragraphs(lot, on, has_login=has_login, contact=contact)
    as_of = as_of or on
    paras = [
        f"The association has recorded the transfer of {lot.street_address} to its new "
        f"owners on {_long(on)}.",
        f"Your online access to this home, through the owner portal at {_portal()}, ends on "
        f"{_long(on)}.",
        # A sale recorded ahead ends nothing until its day (D-SALE-AHEAD-SAID).
        f"Automatic payments for this home stop on {_long(on)}: a payment due before that "
        "day is still made, and nothing is charged automatically after it."
        if on > timezone.localdate()
        else "Automatic payments for this home have been stopped: nothing more is charged "
        "automatically.",
    ]
    balance = balance_paragraph(balance_cents, as_of, has_login=has_login, transfer_on=on)
    if unknown:
        paras.append(BALANCE_UNKNOWN)
    elif balance:
        paras.append(balance)
    if statement:
        through = "the transfer date" if as_of >= on else _long(as_of)
        paras.append(
            f"Your settlement statement, your account through {through}, is "
            + (
                "attached."
                if has_login is not None
                # The copies to the board and the closing agent quote both
                # notices: an email copy has nothing "enclosed" (owner
                # 2026-12-04, "Enclosures by letter").
                else "attached to the email and enclosed with the letter."
                if copy
                else "enclosed."
            )
        )
    login = (
        "After that date you can still sign in with your login. You will find My history there, "
        "with your statements and requests from your time as an owner (view only)"
        + ("." if unknown else ", and you can download your final statement.")
    )
    ask = f"For your final statement or any question about your balance, contact {contact}."
    if has_login is True:
        paras += [login, f"Questions about your balance: {contact}."]
    elif has_login is False:
        paras.append(ask)
    else:
        paras += [
            "If you have an online login, you can still sign in after that date. You will find "
            "My history there, with your statements and requests from your time as an owner "
            "(view only)" + ("." if unknown else ", and you can download your final statement."),
            ask,
        ]
    paras.append(
        f"Thank you for being part of {_association()}. We wish you all the best in your new home."
    )
    return paras


def _portal() -> str:
    from core.pdf import portal_address

    return portal_address()


def _removed_paragraphs(lot, on, *, has_login: bool | None, contact: str) -> list[str]:
    paras = [
        f"The association has recorded that your name is removed from {lot.street_address} "
        f"on {_long(on)}. The home stays with its remaining owners.",
        f"Your online access to this home, through the owner portal at {_portal()}, ends on "
        f"{_long(on)}.",
        "The home's account continues with the remaining owners, with its balance and any "
        "automatic payments.",
    ]
    if has_login is not False:
        paras.append(
            ("If you have an online login, you" if has_login is None else "You")
            + " can still sign in after that date. You will find My history there, with your "
            "statements and requests from your time as an owner (view only)."
        )
    paras.append(f"For any question, contact {contact}.")
    paras.append(f"Thank you for being part of {_association()}.")
    return paras


def notice_facts(lot, on, seller_account_id, leaving, *, continuing: bool) -> dict:
    """What the notice says, computed when it is sent: the balance as of
    today for a future transfer (BUG-004), none when the household carries
    on (BUG-003)."""
    as_of = min(on, today())
    if continuing:
        return {"as_of": as_of, "balance": None, "pdf": None, "continuing": True}
    from payments import opening_hold

    if opening_hold.balance_unknown(lot.pk):  # D-BALANCE-UNKNOWN: never "nothing is owed"
        return {
            "as_of": as_of,
            "balance": None,
            "pdf": None,
            "continuing": False,
            "unknown": True,
        }
    account, statement = settlement(lot, seller_account_id, as_of)
    balance = statement.balance if statement is not None else None
    names = services._names([p.display_name for p in leaving])
    data = (
        settlement_pdf(lot, account, statement, as_of, names, transfer_on=on)
        if account is not None
        else None
    )
    return {"as_of": as_of, "balance": balance, "pdf": data, "continuing": False}


def _paras(lot, on, facts: dict, *, has_login: bool | None, copy: bool = False) -> list[str]:
    return notice_paragraphs(
        lot,
        on,
        has_login=has_login,
        copy=copy,
        balance_cents=facts["balance"],
        statement=facts["pdf"] is not None,
        continuing=facts["continuing"],
        as_of=facts["as_of"],
        unknown=facts.get("unknown", False),
    )


def _tell(
    lot,
    leaving,
    on,
    seller_account_id,
    *,
    tell: bool,
    agent: dict,
    actor,
    request,
    continuing: bool = False,
    choices: dict | None = None,
) -> tuple[list[dict], int | None, dict]:
    """Tell each leaving owner as the board chose; returns (rows, the
    mailing's id, the print-and-mail service's outcome for the finish page).
    A row: {"person_id", "hows": [outcome, ...], "how": the first}."""
    from comms import mailhold

    paper = []
    choices = choices or {}
    if not tell or not leaving:
        rows = [{"person_id": p.pk, "how": "not_told", "hows": ["not_told"]} for p in leaving]
        if leaving:
            _audit_told(lot, rows, None, actor=actor, request=request)
        return rows, None, {}
    facts = notice_facts(lot, on, seller_account_id, leaving, continuing=continuing)
    data, balance = facts["pdf"], facts["balance"]
    rows = []
    for person in leaving:
        choice = choices.get(person.pk) or choices.get(str(person.pk)) or {}
        hows = []
        if choice.get("email"):
            addresses = seller_emails(person)
            try:
                if not addresses:
                    raise ValueError("no email")
                last = mailhold.last_held()
                _send_notice(person, lot, on, addresses, facts=facts)
                # Kept back by the pre-launch message hold: said so, never
                # "By email" (S5). It goes out when mail opens.
                held, _kept = mailhold.held_about(f"{NOTICE_ABOUT}:{lot.pk}", last)
                if held is None and mailhold.held_since(last):
                    held = _held_now(addresses[0]) or None
                hows.append("email_held" if held is not None else "email")
            except Exception as exc:  # mail trouble never undoes the sale
                logger.warning("transfer.notice_failed", extra={"exc_type": type(exc).__name__})
                hows.append("email_failed")
        if choice.get("post"):
            address = (choice.get("address") or "").strip()
            if address and not is_sold_home(address, lot):
                paper.append((person, address))
                hows.append("paper")
            else:
                # Never to the home they sold (BUG-001): no letter, My items.
                hows.append("no_address")
        rows.append({"person_id": person.pk, "hows": hows or ["not_told"]})
    mailing_id = None
    posted: dict = {}
    if paper:
        enclosure = (
            enclosure_spec(lot, seller_account_id, facts["as_of"], on, leaving)
            if data is not None
            else None
        )
        mailing_id = _prepare_letters(
            lot, paper, on, facts=facts, actor=actor, request=request, enclosure=enclosure
        )
        if mailing_id is None:
            outcome = "no_letter"
        else:
            outcome, posted = _post_by_service(mailing_id, actor=actor, request=request)
        for row in rows:
            row["hows"] = [outcome if h == "paper" else h for h in row["hows"]]
    for row in rows:
        row["how"] = row["hows"][0]
    copy = _paras(lot, on, facts, has_login=None, copy=True)
    board = _board_copy(lot, copy, rows, statement=facts["pdf"] is not None)
    agent_sent = False
    if agent["copy"]:
        try:
            _agent_copy(agent, lot, copy, data)
            agent_sent = agent["sent"] = True
        except Exception as exc:  # mail trouble never undoes the sale
            logger.warning("transfer.agent_copy_failed", extra={"exc_type": type(exc).__name__})
    domain, ref = agent_reference(agent["email"]) if agent_sent else ("", "")
    _audit_told(
        lot,
        rows,
        mailing_id,
        board_copy=board,
        agent_copy=agent_sent,
        # EXP-001: where the agent's copy went, without the address.
        agent_domain=domain,
        agent_ref=ref,
        balance_kind="none"
        if balance is None
        else ("credit" if balance < 0 else "owed" if balance > 0 else "settled"),
        transfer_date=on.isoformat(),
        seller_account_id=seller_account_id,
        continuing=bool(continuing),
        service_provider=posted.get("provider", ""),
        actor=actor,
        request=request,
    )
    return rows, mailing_id, posted


SERVICE_OUTCOMES = ("service", "service_queued", "service_test", "service_failed")


def _post_by_service(mailing_id: int, *, actor, request) -> tuple[str, dict]:
    """(outcome, {"provider", "name", "problem"}): the mailing sent through
    the chosen print-and-mail service when it is ready, as Paper mail's own
    Send does (``comms.services.send_if_service_ready``); else "paper" (it
    waits in Paper mail to print). A failure leaves the mailing open, not
    sent ("service_failed", My items) and never undoes the transfer."""
    from comms import services as comms

    return comms.send_if_service_ready(mailing_id, actor=actor, request=request)


def _audit_told(lot, rows, mailing_id, *, actor, request, **extra) -> None:
    by_how: dict[str, list[str]] = {}
    for row in rows:
        for how in row.get("hows") or [row["how"]]:
            by_how.setdefault(how, []).append(str(row["person_id"]))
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


NOTICE_ABOUT = "transfer_notice"  # comms.mailhold_release.FORMER_OWNER_AREAS


def _send_notice(person, lot, on, addresses: list[str], *, facts: dict) -> None:
    """The previous owners' notice is an official notice (D44): sent inside
    ``mail_kind(NOTICE)``, one message per address, so a bounce of it shows
    as a bounced notice for that person (D74), like a meeting notice."""
    from django.core.mail import EmailMessage

    from core.email import NOTICE, mail_about, mail_kind

    pdf_data = facts["pdf"]
    paras = _paras(lot, on, facts, has_login=bool(person.user_id))
    body = "\n\n".join([f"Dear {person.display_name},", *paras, f"-- \n{settings.SITE_NAME}"])
    for address in addresses:
        message = EmailMessage(
            subject=f"{settings.SITE_NAME}: the transfer of your home is recorded",
            body=body,
            to=[address],
        )
        if pdf_data is not None:
            message.attach("settlement-statement.pdf", pdf_data, "application/pdf")
        # Named, so that one the pre-launch hold keeps is still sent to them
        # when mail opens, though they are no owner any more (S5).
        with mail_kind(NOTICE), mail_about(NOTICE_ABOUT, lot.pk):
            message.send()
    record_event(
        "transfer_flow.notice_emailed",
        target=person,
        metadata={"person_id": person.pk, "lot_id": lot.pk},
    )


def _board_copy(lot, paras: list[str], rows: list[dict], *, statement: bool = True) -> bool:
    """A copy to the board as board mail ("[Board] ", digest-aware, D64)."""
    from comms.notify import mail_board

    held = sum(1 for r in rows if "email_held" in r["hows"])
    told = {
        "email": sum(1 for r in rows if "email" in r["hows"]),
        "paper": sum(1 for r in rows if "paper" in r["hows"]),
        "service": sum(
            1 for r in rows if set(r["hows"]) & {"service", "service_queued", "service_test"}
        ),
    }
    sent = told["email"] + told["paper"] + told["service"]
    post = f"{told['paper']} by mail from Paper mail"
    if told["service"]:
        post += f", {told['service']} by mail through the print-and-mail service"
    if held:
        post += (
            f"; {held} more by email is not sent yet: the pre-launch message hold keeps it "
            "until a board member opens mail to the community and sends the held messages"
        )
    head = (
        f"Here is a copy of the notice {'for' if held and not sent else 'we sent to'} the previous "
        f"owners of {lot.street_address} "
        f"({told['email']} by email, {post}). "
        + (
            "Their settlement statement went with the notice; it is not attached to this copy. "
            if statement
            else ""
        )
        + f"See the home's page (sign in to open it): "
        f"{settings.PORTAL_BASE_URL}{reverse('lot_detail', args=[lot.pk])}"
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


def _prepare_letters(
    lot, people, on, *, facts: dict, actor, request, enclosure: dict | None = None
) -> int | None:
    """One Paper mail mailing for this home's previous owners who get post
    (one letter per forwarding address, ``people`` as (person, address)),
    with the settlement statement (``enclosure``) printed as each letter's
    following pages: one envelope (owner 2026-12-02). The address is kept
    with the letter: never the sold home (BUG-001)."""
    from comms import papermail

    if not can(actor, "mail.print"):
        return None
    groups: dict[tuple, dict] = {}
    for person, address in people:
        if not address.strip() or is_sold_home(address, lot):
            continue
        key = services._address_key(address)
        group = groups.setdefault(
            key,
            {"lot": lot, "people": [], "names": [], "address": address.strip(), "fixed": True},
        )
        group["people"].append(person.pk)
        group["names"].append(person.display_name)
    letters = list(groups.values())
    for g in letters:
        g["owner_names"] = services._names(g["names"])
    if not letters:
        return None
    body = "\n\n".join(_paras(lot, on, facts, has_login=None))
    try:
        mailing = papermail.create_mailing(
            actor=actor,
            defaults=papermail.source_defaults(),
            subject=LETTER_SUBJECT,
            body=body,
            lot_id=lot.pk,
            groups=letters,
            request=request,
            enclosure=enclosure,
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
            # Still an owner, also with a later sale already on record; or one from a
            # date still to come.
            Ownership.objects.exclude(end_date__lte=timezone.localdate())
            .filter(lot_id=lot_id, person_id__in=ids)
            .values_list("person_id", flat=True)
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
    later = result.capped_ids + result.closed_ids  # sign-ups may open again
    if later and attempt < QUEUE_DAYS:
        _queue(lot_id, later, actor_id, attempt=attempt + 1)
    elif later:  # not tried again: My items asks for it (_invitation_items)
        record_event(
            "transfer_flow.invitations",
            actor=actor,
            metadata={"lot_id": lot_id, "closed": ",".join(str(pid) for pid in later)},
        )
    record_event(
        "transfer_flow.queued_sent",
        actor=actor,
        metadata={
            "lot_id": lot_id,
            "sent": result.sent,
            "capped": result.capped,
            "skipped": result.skipped + result.closed,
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

    service = (result.get("post_service") or {}).get("name") or "the print-and-mail service"

    def rows(items, words):
        out = []
        for r in items:
            person = people.get(r["person_id"])
            if person is None:
                continue
            inv = latest.get(person.pk)
            hows = r.get("hows") or [r["how"]]
            out.append(
                {
                    "person": person,
                    "how": r["how"],
                    "hows": hows,
                    "text": "; ".join(
                        words[h].format(email=person.email, service=service) for h in hows
                    ),
                    "invitation": inv.status if inv is not None else "",
                }
            )
        return out

    buyers = rows(result["buyers"], HOW_BUYER)
    sellers = rows(result["sellers"], HOW_SELLER)
    return {
        "lot": lot,
        "date": datetime.date.fromisoformat(result["transfer_date"]),
        "account": account,
        "buyers": buyers,
        "sellers": sellers,
        "mailing_id": result.get("mailing_id"),
        "letter_ids": [b["person"].pk for b in buyers if b["how"] == "letter"],
        "rollout_url": reverse("rollout"),
        "seller_account_id": result.get("seller_account_id"),
        "balance_unknown": bool(result.get("balance_unknown")),
        "seller_credit": 0
        if result.get("balance_unknown")
        else _refundable(actor, result.get("seller_account_id")),
        "told": any(
            set(r.get("hows") or [r["how"]]) & {"email", "email_held", "paper", *SERVICE_OUTCOMES}
            for r in result["sellers"]
        ),
        "post_service": result.get("post_service") or {},
        "addresses": [
            {**a, "person": people[a["person_id"]]}
            for a in result.get("addresses") or []
            if a["person_id"] in people
        ],
        "post_outcome": next(
            (h for r in sellers for h in r["hows"] if h in ("paper", *SERVICE_OUTCOMES)), ""
        ),
        "agent_copy": bool(result.get("agent_copy")),
        "agent_failed": bool(result.get("agent_failed")),
        "agent_email": result.get("agent_email") or "",
        "no_address": [s for s in sellers if "no_address" in s["hows"]],
        "continuing": bool(result.get("continuing")),
        "as_of": datetime.date.fromisoformat(result.get("as_of") or result["transfer_date"]),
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
    return _invitation_items(user) + forwarding_items(user) + service_items(user)


def service_items(user) -> list:
    """My items: a previous owners' letter the print-and-mail service could
    not send (owner 2026-12-02), while its mailing is still open in Paper
    mail and was not sent through the service since: "Send the letter to
    <home>'s previous owners". Board or manager with Paper mail; never on
    one's own home (D65)."""
    from audit.models import AuditEvent
    from comms import papermail, print_mail
    from comms.models import Mailing
    from core import conflicts
    from core.my_items import Item

    if not can(user, "mail.print"):
        return []
    since = timezone.now() - datetime.timedelta(days=ITEMS_DAYS)
    wanted: dict[int, int] = {}
    for meta in AuditEvent.objects.filter(
        action="transfer_flow.sellers_told", occurred_at__gte=since
    ).values_list("metadata", flat=True):
        if meta.get("service_failed") and meta.get("mailing_id"):
            wanted[int(meta["mailing_id"])] = int(meta.get("lot_id") or 0)
    for meta in AuditEvent.objects.filter(
        action="transfer_flow.forwarding_done", occurred_at__gte=since
    ).values_list("metadata", flat=True):
        if meta.get("post") == "service_failed" and meta.get("mailing_id"):
            wanted[int(meta["mailing_id"])] = int(meta.get("lot_id") or 0)
    if not wanted:
        return []
    with system_access("transfer: letters the service could not send"):
        mailings = list(Mailing.objects.filter(pk__in=list(wanted)))
        lots = {lot.pk: lot for lot in Lot.objects.filter(pk__in=set(wanted.values()))}
    out = []
    for mailing in sorted(mailings, key=lambda m: m.pk):
        lot = lots.get(wanted[mailing.pk])
        if lot is None or conflicts.own_matter(user, lot):
            continue
        if papermail.closing_event(mailing) is not None or print_mail.provider_mailing(mailing):
            continue
        out.append(
            Item(
                "People",
                f"Send the letter to {lot.street_address}'s previous owners",
                "The print-and-mail service could not send it: it waits in Paper mail, not "
                "sent. Send it again from Paper mail, or print and mail it.",
                papermail.detail_url(mailing) + "#service",
                "warning",
            )
        )
    return out


def notice_not_emailed(lot_id: int, person_id: int | None = None) -> bool:
    """A previous owner's notice that the pre-launch message hold kept and
    that will never be emailed (skipped or not chosen when mail opened, or
    kept too long): the board is asked on My items, with the home, to mail it
    (the forwarding-address page), unless a letter went to them as well. One
    whose person is not known asks for everyone whose email was held (S5)."""
    from audit.models import AuditEvent

    with system_access("transfer: a held notice that was never emailed"):
        lot = Lot.objects.filter(pk=lot_id).first()
        told = AuditEvent.objects.filter(
            action__in=("transfer_flow.sellers_told", "ownership.sale_changed"),
            metadata__lot_id=lot_id,
        ).order_by("-occurred_at", "-id")
        metas, moved = [], {}
        for action, meta in told.values_list("action", "metadata")[:20]:
            if action == "ownership.sale_changed":
                if not meta.get("new_date"):
                    break  # called off since: there is no transfer to write about
                moved = moved or {"transfer_date": meta["new_date"]}
            else:
                metas.append({**meta, **moved})
    if lot is None:
        return False

    def ids(meta, *keys):
        return {int(p) for k in keys for p in (meta.get(k) or "").split(",") if p.isdigit()}

    asked = {p for m in metas for p in ids(m, "email_lost")}
    for meta in metas:
        held = ids(meta, "email_held")
        if not held:
            continue
        who = {person_id} if person_id in held else held
        who -= ids(meta, "paper", "service", "service_queued") | asked
        if not who:
            return False
        lost = ",".join(str(p) for p in sorted(who))
        audit_step(
            "sellers_told",
            actor=None,
            lot=lot,
            request=None,
            metadata={
                "email_lost": lost,
                "no_address": lost,
                "transfer_date": meta.get("transfer_date"),
                "seller_account_id": meta.get("seller_account_id"),
                "continuing": bool(meta.get("continuing")),
            },
        )
        return True
    return False


def told_events(lot_id: int | None = None) -> list[tuple[str, dict]]:
    """(action, metadata), oldest first: who was told of a sale in the last ``ITEMS_DAYS``
    days, and of a sale's change at any time. One read for both lists of My items
    (``waiting_forwarding``, ``sale_change.untold``)."""
    from audit.models import AuditEvent

    since = timezone.now() - datetime.timedelta(days=ITEMS_DAYS)
    told = AuditEvent.objects.filter(
        Q(
            action__in=("transfer_flow.sellers_told", "ownership.sale_changed"),
            occurred_at__gte=since,
        )
        # Until a member says they told them, however long that takes.
        | Q(action__in=("ownership.sale_change_not_told", "ownership.sale_change_told"))
    )
    if lot_id is not None:
        told = told.filter(metadata__lot_id=lot_id)
    return list(told.order_by("occurred_at", "id").values_list("action", "metadata"))


def waiting_forwarding(
    lot_id: int | None = None, *, events: list | None = None
) -> dict[tuple[int, int], dict]:
    """{(lot id, person id): the sellers_told metadata} for previous owners
    whose notice waits for a forwarding address (BUG-001), not yet sent or
    dismissed, from the last ``ITEMS_DAYS`` days."""
    from audit.models import AuditEvent

    since = timezone.now() - datetime.timedelta(days=ITEMS_DAYS)
    wanted: dict[tuple[int, int], dict] = {}
    for action, meta in told_events(lot_id) if events is None else events:
        if action not in ("transfer_flow.sellers_told", "ownership.sale_changed"):
            continue
        if action == "ownership.sale_changed":  # D-SALE-MOVED: another day, or no notice at all
            for key in [k for k in wanted if k[0] == int(meta.get("lot_id") or 0)]:
                if meta.get("new_date"):
                    wanted[key] = {**wanted[key], "transfer_date": meta["new_date"]}
                else:
                    del wanted[key]
            continue
        for pid in (meta.get("no_address") or "").split(","):
            if pid.isdigit():
                wanted[(int(meta.get("lot_id") or 0), int(pid))] = meta
    if not wanted:
        return {}
    done = AuditEvent.objects.filter(action="transfer_flow.forwarding_done", occurred_at__gte=since)
    for meta in done.values_list("metadata", flat=True):
        wanted.pop((int(meta.get("lot_id") or 0), int(meta.get("person_id") or 0)), None)
    return wanted


def forwarding_items(user) -> list:
    """My items: "Add a forwarding address for <home>'s previous owner to
    send their notice", until it is sent or dismissed (BUG-001). Board with
    Paper mail; never on one's own home (D65)."""
    from core import conflicts
    from core.my_items import Item

    if not (can(user, "ownership.manage") and can(user, "mail.print")):
        return []
    from community import sale_change

    with system_access("transfer: notices waiting for an address"):
        events = told_events()
        wanted = waiting_forwarding(events=events)
        untold = sale_change.untold(events=events)
        if not wanted and not untold:
            return []
        lots = {
            lot.pk: lot for lot in Lot.objects.filter(pk__in={k[0] for k in {**wanted, **untold}})
        }
        names = {p.pk: p.display_name for p in Person.objects.filter(pk__in={k[1] for k in untold})}
    out = []
    for (lot_id, pid), day in sorted(untold.items()):
        lot = lots.get(lot_id)
        if lot is None or conflicts.own_matter(user, lot):
            continue
        news = f"is now dated {_long(day)}" if day else "is called off"
        out.append(
            Item(
                "People",
                f"Tell {names.get(pid, 'an owner')} that the sale of {lot.street_address} {news}",
                "Their email was kept by the pre-launch message hold and was never sent.",
                reverse("lot_transfer_forward", args=[lot_id, pid]),
                "warning",
            )
        )
    for lot_id, pid in sorted(wanted):
        lot = lots.get(lot_id)
        if lot is None or conflicts.own_matter(user, lot):
            continue
        lost = str(pid) in (wanted[(lot_id, pid)].get("email_lost") or "").split(",")
        out.append(
            Item(
                "People",
                f"Mail the notice of the transfer to {lot.street_address}'s previous owner"
                if lost
                else f"Add a forwarding address for {lot.street_address}'s previous owner to "
                "send their notice",
                "Their email was kept by the pre-launch message hold and was never sent. Add "
                "where they get mail now and the letter is prepared, or tell them another way."
                if lost
                else "The notice of the transfer is never mailed to the home they sold.",
                reverse("lot_transfer_forward", args=[lot_id, pid]),
                "warning",
            )
        )
    return out


def send_forwarded(lot, person, address: str, meta: dict, *, actor, request=None) -> tuple:
    """The previous owner's notice to the forwarding address the board added
    later (BUG-001): a Paper mail letter with the settlement statement, sent
    through the print-and-mail service when it is ready, as at Confirm.
    Returns (mailing id, outcome, the service's details)."""
    guard(actor, lot, request)
    require(actor, "mail.print")
    if is_sold_home(address, lot):
        raise TransferFlowError("That is the home they sold: enter where they get mail now.")
    on = datetime.date.fromisoformat(meta["transfer_date"])
    facts = notice_facts(
        lot,
        on,
        meta.get("seller_account_id"),
        [person],
        continuing=bool(meta.get("continuing")),
    )
    seller_account_id = meta.get("seller_account_id")
    enclosure = (
        enclosure_spec(lot, seller_account_id, facts["as_of"], on, [person])
        if facts["pdf"] is not None and seller_account_id
        else None
    )
    mailing_id = _prepare_letters(
        lot,
        [(person, address)],
        on,
        facts=facts,
        actor=actor,
        request=request,
        enclosure=enclosure,
    )
    if mailing_id is None:
        raise TransferFlowError("Paper mail could not prepare the letter.")
    outcome, posted = _post_by_service(mailing_id, actor=actor, request=request)
    audit_step(
        "forwarding_done",
        actor=actor,
        lot=lot,
        request=request,
        metadata={
            "person_id": person.pk,
            "outcome": "letter",
            "mailing_id": mailing_id,
            "post": outcome,
        },
    )
    return mailing_id, outcome, posted


def dismiss_forwarding(lot, person, *, actor, request=None) -> None:
    guard(actor, lot, request)
    audit_step(
        "forwarding_done",
        actor=actor,
        lot=lot,
        request=request,
        metadata={"person_id": person.pk, "outcome": "dismissed"},
    )


def _invitation_items(user) -> list:
    """My items: a new owner recorded by Transfer to new owner who could not
    be invited (no email, printed invitations off) or whose printed letter
    still waits, or who was not invited because sign-ups were closed (once
    they are open), while they have no login and no open invitation. Never on
    one's own home (D65)."""
    from accounts import rollout
    from accounts.models import Invitation
    from audit.models import AuditEvent
    from core import conflicts
    from core.my_items import Item

    if not can(user, "invite.send"):
        return []
    since = timezone.now() - datetime.timedelta(days=ITEMS_DAYS)
    wanted: dict[int, tuple[int, str]] = {}
    closed_at: dict[int, datetime.datetime] = {}
    for meta, when in AuditEvent.objects.filter(
        action="transfer_flow.invitations", occurred_at__gte=since
    ).values_list("metadata", "occurred_at"):
        for how in ("none", "letter", "closed"):
            for pid in (meta.get(how) or "").split(","):
                if pid.isdigit():
                    wanted[int(pid)] = (int(meta.get("lot_id") or 0), how)
                    if how == "closed":
                        closed_at[int(pid)] = max(when, closed_at.get(int(pid), when))
    if not wanted:
        return []
    with system_access("transfer: owners not invited"):
        open_ = set(
            Invitation.objects.pending()
            .filter(person_id__in=list(wanted))
            .values_list("person_id", flat=True)
        )
        # Invited since: a slow sign-up now, which Invitations follows.
        for pid, made in Invitation.objects.filter(person_id__in=list(closed_at)).values_list(
            "person_id", "created_at"
        ):
            if made >= closed_at[pid]:
                open_.add(pid)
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
        if how == "closed" and own.person.email:
            if rollout.signups_closed():
                continue  # nothing to do yet: Invitations says why
            detail = "Their invitation could not go out earlier: invite them from Invitations"
            url = reverse("rollout") + "?status=needs"
        elif how == "letter" and _paper_on():
            detail = "No email on record: print their invitation letter from Invitations"
            url = reverse("rollout") + "?status=paper"
        else:
            detail = (
                "No email on record and printed invitations are off: add their email, or "
                "switch on printed invitations, then invite them from Invitations"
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
