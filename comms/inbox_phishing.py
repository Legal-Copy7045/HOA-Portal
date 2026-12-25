"""The Inbox's phishing check (0.77.0, owner 2026-12-05: "Agreed").

A warning only: it never deletes, blocks, holds or files anything, and no
action depends on it. The Inbox list and the email page show "Possible
phishing" with the reasons in plain words:

- a look-alike domain: the sender's domain resembles, but is not, the
  association's own domain or a domain known for a contact (an owner, a
  person in People, a vendor): one letter changed, added or swapped, letters
  that look alike (``0``/``o``, ``rn``/``m``, accented or other scripts'
  letters), the same name under another ending (``.com`` for ``.org``), the
  name with words added (``oakcreekfarms-billing``) or the real domain at the
  front of another (``oakcreekfarms.org.example.net``). Registrable domains
  come from the Public Suffix List (``comms.domains``);
- a borrowed name: the sender's name is a current board member's or the
  association's (or the management company's), but the address is not one
  known for that board member, or not the association's own; or the address
  is the association's own but the mail server could not confirm it;
- a link whose shown words name one site while it goes to another (or to a
  bare internet address);
- wording about payments or changing bank details; urgent wording counts
  only together with another reason (a homeowner's "urgent: water leak" is
  not phishing by itself);
- the mail server's sender check failed, or found no result.

The result is computed once, when the email is read (and, for an email read
before 0.77.0, the first time a page shows it), and kept on an append-only
``InboxPhishingCheck`` row: what was true when it arrived. Logs carry only
counts and reason codes, never an address, a domain, a name, a subject or
text (CLAUDE.md, privacy). One email's failure never stops the others.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from django.conf import settings
from django.db import IntegrityError, transaction

from comms import domains
from core.scoping import system_access

log = logging.getLogger(__name__)

# Reason codes (kept on the row; logs carry these only).
LOOKALIKE = "lookalike"
NAME_BOARD = "name_board"
NAME_ASSOCIATION = "name_association"
OWN_DOMAIN_UNCONFIRMED = "own_domain_unconfirmed"
LINK_MISMATCH = "link_mismatch"
LINK_NUMBERS = "link_numbers"
PAYMENT = "payment"
URGENT = "urgent"
AUTH_FAILED = "auth_failed"
AUTH_MISSING = "auth_missing"

MAX_REASONS = 8
MAX_REASON_CHARS = 300
MAX_SCAN_CHARS = 20000  # of subject and text read for wording
MAX_KNOWN_DOMAINS = 5000
MAX_BOARD = 60

TITLE = "Possible phishing"
CONTACTS_DOMAIN = "a domain known for one of the association's contacts"
WARNING_ONLY = (
    "This is a warning only: nothing was deleted or blocked. Do not pay, change bank "
    "details or sign in from a link in this email; check with the person another way."
)

# --- Wording ----------------------------------------------------------------------------------

_PAYMENT_RE = re.compile(
    r"\b("
    r"wire (?:transfer|the (?:funds|payment|money))|wire instructions"
    r"|bank (?:details|information|info|account (?:details|information|number|has changed))"
    r"|(?:new|updated|different|change(?:d)? (?:(?:of|to|in|our|my) )?)\s{0,3}bank(?:ing)? "
    r"(?:account|details|information)"
    r"|routing (?:number|no\.?)|account number|\biban\b|swift code|sort code"
    r"|gift ?cards?|itunes card|google play card"
    r"|zelle|venmo|cash ?app|bitcoin|crypto(?:currency)?"
    r"|payment (?:details|instructions|information) (?:have|has) changed"
    r"|update (?:your|the) payment (?:details|information|method)"
    r"|send (?:the )?payment to|pay (?:it )?to (?:this|the following|our new) account"
    r"|overdue invoice|outstanding invoice|unpaid invoice"
    r")\b",
    re.I,
)
_URGENT_RE = re.compile(
    r"\b("
    r"urgent(?:ly)?|immediately|right away|asap|act now|as soon as possible"
    r"|within (?:24|48|twenty-four|forty-eight) hours|today only|final (?:notice|warning)"
    r"|(?:account|access|service) (?:will be|has been) (?:suspended|closed|locked|disabled)"
    r"|verify your (?:account|identity|password|login)|confirm your (?:password|login)"
    r"|password (?:expires|will expire|has expired)|unusual (?:sign-in|activity)"
    r"|failure to (?:respond|pay|comply)|legal action|keep this (?:confidential|between us)"
    r"|are you available\??"
    r")\b",
    re.I,
)

# Generic sender names that claim to be the association.
_ASSOCIATION_WORDS = {
    "board",
    "the board",
    "hoa",
    "hoa board",
    "the hoa",
    "board of directors",
    "hoa board of directors",
    "treasurer",
    "hoa treasurer",
    "the treasurer",
    "board president",
    "hoa president",
    "association",
    "homeowners association",
    "property manager",
    "hoa manager",
    "community manager",
}

# Letters that look alike, after accents are removed (lower case).
_CONFUSABLE = str.maketrans(
    {
        "0": "o",
        "1": "l",
        "i": "l",
        "|": "l",
        "!": "l",
        "3": "e",
        "4": "a",
        "5": "s",
        "7": "t",
        "8": "b",
        "9": "g",
        "$": "s",
        "@": "a",
        # Common Cyrillic and Greek look-alikes (written as escapes).
        "\u0430": "a",
        "\u0435": "e",
        "\u043e": "o",
        "\u0440": "p",
        "\u0441": "c",
        "\u0443": "y",
        "\u0445": "x",
        "\u0456": "l",
        "\u0458": "j",
        "\u0455": "s",
        "\u0501": "d",
        "\u0261": "g",
        "\u03bf": "o",
        "\u03b1": "a",
        "\u03bd": "v",
        "\u03b9": "l",
        "\u03ba": "k",
        "\u03c1": "p",
        "\u03c4": "t",
    }
)


def _skeleton(text: str) -> str:
    """``text`` with look-alike letters made the same: Unicode compatibility
    forms, accents removed, confusable letters and digits mapped, "rn" as
    "m", "vv" as "w", "cl" as "d"; hyphens, dots and underscores dropped."""
    text = unicodedata.normalize("NFKD", text or "").lower()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.translate(_CONFUSABLE)
    text = text.replace("rn", "m").replace("vv", "w").replace("cl", "d")
    return re.sub(r"[-._]", "", text)


def _unicode_label(label: str) -> str:
    """An ``xn--`` label shown as its letters (for the skeleton only)."""
    if not label.startswith("xn--"):
        return label
    try:
        return label.encode("ascii").decode("idna")
    except UnicodeError:
        return label


def _distance(a: str, b: str, limit: int) -> int:
    """Edit distance with swaps of neighbours (optimal string alignment),
    stopping early past ``limit``."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev2: list[int] = []
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
            best = min(best, cur[j])
        if best > limit:
            return limit + 1
        prev2, prev = prev, cur
    return prev[-1]


def looks_like(sender_domain: str, known: str) -> bool:
    """Whether ``sender_domain`` imitates the registrable domain ``known``
    (never true for the same registrable domain)."""
    full = domains.clean(sender_domain)
    sender = domains.registrable(full)
    known = domains.registrable(known)
    if not sender or not known or sender == known:
        return False
    s_label, k_label = domains.label(sender), domains.label(known)
    if not s_label or not k_label:
        return False
    # The real domain inside another: (mail.)oakcreekfarms.org.example.net.
    if f".{known}." in f".{full}":
        return True
    s_text = ".".join(_unicode_label(p) for p in s_label.split("."))
    s_skel, k_skel = _skeleton(s_text), _skeleton(k_label)
    if len(k_skel) >= 4 and s_skel == k_skel:
        # The same name under another ending, or letters that look alike.
        return len(k_label) >= 5 or s_label != k_label
    if len(k_skel) >= 6:
        limit = 2 if len(k_skel) >= 10 else 1
        if _distance(s_skel, k_skel, limit) <= limit:
            return True
        # The name with words added: oakcreekfarms-billing, secure-oakcreekfarms.
        parts = re.split(r"[-.]", s_text.lower())
        if len(parts) > 1 and any(_skeleton(p) == k_skel for p in parts):
            return True
        if s_skel != k_skel and (s_skel.startswith(k_skel) or s_skel.endswith(k_skel)):
            extra = len(s_skel) - len(k_skel)
            if 2 <= extra <= 12:
                return True
    return False


def _norm_name(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").lower()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return " ".join(text.split())


# --- What the portal knows --------------------------------------------------------------------


@dataclass
class Known:
    own: set[str] = field(default_factory=set)  # registrable domains
    contacts: set[str] = field(default_factory=set)  # registrable domains
    board: list[tuple[str, set[str]]] = field(default_factory=list)  # (name, addresses)
    association: list[str] = field(default_factory=list)  # normalized names


def _domain_of(address: str) -> str:
    return (address or "").rpartition("@")[2].strip().lower()


def known() -> Known:
    """The association's own domains, known contacts' domains, current board
    members' names and addresses, and the association's names (read once per
    batch or page)."""
    from comms import inbox
    from community.models import CommunityProfile, ContactMethod, ContactMethodKind, Person
    from operations.services import vendor_email_addresses

    out = Known()
    own_sources = [
        inbox.configured_reply_address(),
        getattr(settings, "DEFAULT_FROM_EMAIL", ""),
        getattr(settings, "INBOX_DOMAIN", ""),
    ]
    base_url = getattr(settings, "PORTAL_BASE_URL", "")
    host = (urlsplit(base_url).hostname or "") if base_url else ""
    for value in [*own_sources, host]:
        reg = domains.registrable(_domain_of(value) if "@" in (value or "") else value)
        if reg and reg not in ("example.com", "localhost"):
            out.own.add(reg)
    with system_access("inbox phishing check"):
        addresses: list[str] = []
        addresses += list(
            Person.objects.filter(merged_into__isnull=True)
            .exclude(email="")
            .values_list("email", flat=True)[:MAX_KNOWN_DOMAINS]
        )
        addresses += list(
            Person.objects.filter(merged_into__isnull=True, user__isnull=False).values_list(
                "user__email", flat=True
            )[:MAX_KNOWN_DOMAINS]
        )
        addresses += list(
            ContactMethod.objects.filter(kind=ContactMethodKind.EMAIL).values_list(
                "value", flat=True
            )[:MAX_KNOWN_DOMAINS]
        )
        addresses += vendor_email_addresses(MAX_KNOWN_DOMAINS)
        for address in addresses:
            reg = domains.registrable(_domain_of(address))
            if reg:
                out.contacts.add(reg)
        out.contacts -= out.own
        from community.models import BoardSeat

        people = (
            Person.objects.filter(
                pk__in=BoardSeat.objects.active().values("person_id"), merged_into__isnull=True
            )
            .select_related("user")
            .order_by("pk")[:MAX_BOARD]
        )
        for person in people:
            for name in {person.display_name, getattr(person, "legal_name", "")}:
                norm = _norm_name(name)
                if len(norm.split()) >= 2:
                    out.board.append((norm, inbox.known_addresses(person) - {""}))
        profile = CommunityProfile.get()
    for name in (
        profile.legal_name,
        profile.short_name,
        profile.management_company_name,
        getattr(settings, "SITE_NAME", ""),
    ):
        norm = _norm_name(name)
        if len(norm) >= 6:
            out.association.append(norm)
            # "Oak Creek Farms Homeowners Association" -> also "oak creek farms".
            short = re.sub(r"\b(homeowners?|owners|association|hoa|inc|llc)\b", " ", norm)
            short = " ".join(short.split())
            if len(short) >= 6 and short != norm:
                out.association.append(short)
    return out


# --- The checks -------------------------------------------------------------------------------


@dataclass
class Result:
    codes: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)

    def add(self, code: str, reason: str) -> None:
        if code in self.codes or len(self.codes) >= MAX_REASONS:
            return
        self.codes.append(code)
        self.reasons.append(reason[:MAX_REASON_CHARS])


def _show(domain: str) -> str:
    """A domain for display: its letters when it is an ``xn--`` name, with the
    ``xn--`` form beside it so the look-alike is visible."""
    labels = domain.split(".")
    shown = ".".join(_unicode_label(p) for p in labels)
    return f"{shown} ({domain})" if shown != domain else domain


def _contains_name(display: str, name: str) -> bool:
    return f" {name} " in f" {display} "


def _host_of(value: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if "://" not in value:
        value = "http://" + value
    try:
        host = urlsplit(value).hostname or ""
    except ValueError:
        return ""
    return host.strip(".").lower()


_SHOWN_DOMAIN_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?((?:[a-z0-9¡-￿-]{1,63}\.)+[a-z¡-￿]{2,63})"
    r"(?::\d{1,5})?(?:[/?#]\S*)?$",
    re.I,
)


def _is_numbers(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def check_links(links, result: Result) -> None:
    for words, href in links or ():
        href_host = _host_of(href) if href.lower().startswith(("http://", "https://")) else ""
        if not href_host:
            continue
        if _is_numbers(href_host):
            result.add(
                LINK_NUMBERS,
                "A link goes to a bare internet address (numbers) instead of a named site.",
            )
            continue
        match = _SHOWN_DOMAIN_RE.match((words or "").strip())
        if not match:
            continue
        shown = domains.registrable(_host_of(match.group(0)))
        went = domains.registrable(href_host)
        if shown and went and shown != went:
            result.add(
                LINK_MISMATCH,
                f"A link shows {_show(shown)} but goes to {_show(went)}.",
            )


def check(
    *,
    sender_address: str,
    sender_name: str,
    subject: str,
    text: str,
    auth: str,
    auth_detail: str,
    links=(),
    facts: Known | None = None,
) -> Result:
    """The reasons an email may be phishing (empty when none)."""
    from comms import inbox_parse

    facts = facts if facts is not None else known()
    result = Result()
    address = (sender_address or "").strip().lower()
    sender_domain = domains.clean(_domain_of(address))
    sender_reg = domains.registrable(sender_domain)
    checked = auth == "checked"
    own_sender = bool(sender_reg) and sender_reg in facts.own

    # Look-alike domains.
    if sender_reg and not own_sender and sender_reg not in facts.contacts:
        for target, whose in (
            *((d, "the association's own domain") for d in sorted(facts.own)),
            *((d, CONTACTS_DOMAIN) for d in sorted(facts.contacts)),
        ):
            if looks_like(sender_domain, target):
                result.add(
                    LOOKALIKE,
                    f"The sender's domain {_show(sender_reg)} looks like {target}, {whose}, "
                    "but is not the same.",
                )
                break

    # Borrowed names.
    display = _norm_name(sender_name)
    if display:
        for name, addresses in facts.board:
            if _contains_name(display, name) and address not in addresses and not own_sender:
                result.add(
                    NAME_BOARD,
                    "The sender's name is a board member's name, but the address is not one "
                    "the portal knows for that board member.",
                )
                break
        names_association = display in _ASSOCIATION_WORDS or any(
            _contains_name(display, n) for n in facts.association
        )
        if names_association and not own_sender:
            result.add(
                NAME_ASSOCIATION,
                "The sender's name uses the association's name, but the email came from an "
                "outside address.",
            )
    if own_sender and not checked:
        result.add(
            OWN_DOMAIN_UNCONFIRMED,
            "It claims to come from the association's own domain, but the mail server could "
            "not confirm that.",
        )

    # Links.
    check_links(links, result)

    # Wording (subject and text).
    words = f"{(subject or '')[:500]}\n{(text or '')[:MAX_SCAN_CHARS]}"
    if _PAYMENT_RE.search(words):
        result.add(
            PAYMENT,
            "It talks about payments or bank details (for example a new account to pay into).",
        )

    # The mail server's sender check.
    if not checked:
        reason = inbox_parse.auth_reason(auth_detail)
        if reason == inbox_parse.REASON_FAILED:
            result.add(AUTH_FAILED, "The mail server's sender check failed for this email.")
        else:
            result.add(
                AUTH_MISSING,
                "The mail server could not confirm who sent it (no sender check result).",
            )

    # Urgent wording counts only with another reason.
    if result.codes and _URGENT_RE.search(words):
        result.add(URGENT, "It uses urgent wording (for example “act now” or “immediately”).")
    return result


# --- Kept results -----------------------------------------------------------------------------


def _store(email, result: Result, *, links_read: bool):
    from comms.models import InboxPhishingCheck

    try:
        with transaction.atomic():
            return InboxPhishingCheck.objects.create(
                email=email,
                codes=",".join(result.codes)[:200],
                reasons="\n".join(result.reasons)[:4000],
                links_read=links_read,
            )
    except IntegrityError:  # checked at the same moment by another page or the reader
        return InboxPhishingCheck.objects.unscoped("phishing check").filter(email=email).first()


def record(email, parsed, *, facts: Known | None = None):
    """Check a newly read email (the reader, after keeping it) and keep the
    result. Never raises: an error is logged by its type only and the email
    is left without a check (a page checks it later)."""
    try:
        with system_access("inbox phishing check"):
            result = check(
                sender_address=email.sender_address,
                sender_name=email.sender_name,
                subject=email.subject,
                text=email.text,  # what was kept, a forwarded part included
                auth=email.auth,
                auth_detail=email.auth_detail,
                links=getattr(parsed, "links", ()) if parsed is not None else (),
                facts=facts,
            )
            row = _store(email, result, links_read=parsed is not None)
        if result.codes:
            log.info(
                "inbox.phishing_warned",
                extra={"email_id": email.pk, "codes": ",".join(result.codes)},
            )
        return row
    except Exception as exc:  # one email never stops the rest
        log.warning("inbox.phishing_check_failed", extra={"exc_type": type(exc).__name__})
        return None


def _parsed_original(email):
    """The stored original parsed again (for its links), or None."""
    from comms import inbox_parse, inbox_receive

    if not email.original or not inbox_receive.original_kept(email):
        return None
    try:
        with email.original.open("rb") as fh:
            raw = fh.read(inbox_parse.MAX_HTML * 4)
    except Exception:
        return None
    return inbox_parse.parse(raw)


def warnings_for(emails, *, limit: int = 50) -> dict[int, list[str]]:
    """Each email's reasons by id (only emails with at least one). An email
    read before 0.77.0 is checked now, once, from its stored original when
    it is still kept (at most ``limit`` a call), and the result kept."""
    from comms.models import InboxPhishingCheck

    emails = [e for e in emails if e is not None]
    if not emails:
        return {}
    ids = [e.pk for e in emails]
    with system_access("inbox phishing check"):
        rows = {r.email_id: r for r in InboxPhishingCheck.objects.filter(email_id__in=ids)}
    missing = [e for e in emails if e.pk not in rows][:limit]
    if missing:
        facts = known()
        for email in missing:
            try:
                parsed = _parsed_original(email)
            except Exception:
                parsed = None
            row = record(email, parsed, facts=facts)
            if row is not None:
                rows[email.pk] = row
    return {pk: row.reason_list for pk, row in rows.items() if row.codes}
