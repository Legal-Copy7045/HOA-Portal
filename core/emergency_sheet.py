"""The printed emergency access sheet (D-EMERGENCY-SHEET, owner 2026-12-22).

One sheet of paper, both sides, for a sealed envelope that a second board
member can also reach: how to get back in when nobody can sign in, when the
sysadmin is gone, or when the server is lost, and lines to write by hand
where each login is kept. The portal never prints or stores a secret: no
password, passphrase, key or recovery code is on it, and the lines are filled
in with a pen.

"The worst situation would be the need for it and it's incorrect" (owner), so
three things keep it right:

1. **The sheet matches the program.** Its commands and steps are built here,
   and ``core/tests/test_emergency_sheet.py`` reads them back out of the
   printed PDF and carries them out on every release: a change that breaks
   one cannot ship. A new outside service fails the same tests until
   ``ACCOUNTS`` says whether it has a login to write down.
2. **An old printout is noticed.** Each print keeps a fingerprint of every
   part (``EmergencySheet.facts``, salted hashes, never the words). When what
   the portal would print now differs, the sheet in the envelope is out of
   date: System administration, My items and an email say so, naming the
   part, until a new one is printed **and** someone confirms that it is in
   the envelope. Printing alone never clears it.
3. **The handwritten part.** The portal cannot see it, so every
   ``CHECK_DAYS`` it asks a sysadmin or a board member to open the envelope
   and confirm that it is still right.

This paper is the one exception to "nothing names a script or a command"
(D117): it is needed exactly when the portal's own pages cannot be opened.
The pages and emails about it still name none.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import secrets
import shlex
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import pdf
from core.models import EmergencySheet, EmergencySheetEvent

Kind = EmergencySheetEvent.Kind

NAMED = 4  # sysadmins listed by name: more would push the steps onto a third side
LINE_CHARS = 96  # a longer command line would be cut at the edge of the paper
CHECK_DAYS = 180  # how often someone confirms the handwritten part
REMIND_DAYS = 30  # the same reminder is emailed again after this long
UNSTORED_GRACE = datetime.timedelta(days=1)  # before an unconfirmed print is emailed about

APP_DIR = "/opt/hoa-portal"  # the installer's default (infra/poc/install.sh)
COMPOSE = "sudo docker compose -f docker-compose.yml -f docker-compose.tunnel.yml"
INSTALLER = "https://raw.githubusercontent.com/Legal-Copy7045/HOA-Portal/{tag}/infra/poc/install.sh"


class SheetError(ValueError):
    """A refusal; the message is safe to show."""


def when_words(at) -> str:
    """ "Dec 22, 2026 at 3:04 PM EST": the community's time zone, named."""
    at = timezone.localtime(at)
    hour = at.strftime("%I").lstrip("0")
    return f"{at.strftime('%b')} {at.day}, {at.year} at {hour}:{at.strftime('%M %p %Z')}"


# --- What is printed ---------------------------------------------------------------------

# Every service on Keys and connections -> the login to write down for it, or
# "" when it has none of its own (made in the portal, a switch, or an account
# another line covers). The guard test fails for a service left out.
ACCOUNTS: dict[str, str] = {
    "smtp2go": "SMTP2Go (sends the portal's email)",
    "ses": "Amazon Web Services (sends email)",
    "smtp": "Mail server account (sends the portal's email)",
    "stripe": "Stripe (online payments)",
    "simplefin": "SimpleFIN Bridge (bank feed)",
    "usps": "USPS Business Customer Gateway",
    "postgrid": "PostGrid (mails letters)",
    "docupost": "DocuPost (mails letters)",
    "click2mail": "Click2Mail (mails letters)",
    "bounce": "",  # a mailbox: the association's email line
    "inbox": "",  # a mailbox: the association's email line
    "ai": "Google AI Studio (Gemini)",
    "ai_model": "",
    "vendor_key": "",
    "esign_seal": "",
    "offsite_backup": "Off-site backup storage",
    "offsite_readonly": "Off-site backup storage",
    "file_store_r2": "",  # Cloudflare, always listed
    "sms": "Twilio (texts and sign-in codes)",
    "twilio_verify": "Twilio (texts and sign-in codes)",
    "push": "",
    "livepatch": "Ubuntu Pro (server updates)",
    "heartbeat": "Checkly (outside monitoring)",
    "weather": "Pirate Weather",
    "cloudflare_billing": "",  # Cloudflare is always listed below
    "payments_live": "",
    "test_box": "",
}
# Always listed: the portal cannot run or be reached without them.
ALWAYS = (
    "Server provider or host (the server's console)",
    "Cloudflare (the web address and the tunnel)",
    "Domain name registrar",
    "The association's email mailbox",
    "Shared password manager",
    "GitHub (the portal's program)",
)


def account_for(service_key: str) -> str:
    """The account line of a service. The extra bank connections share their
    provider's; an unknown service is a programming error (the guard test)."""
    if service_key.startswith("simplefin_"):
        service_key = "simplefin"
    elif service_key.startswith("stripe_fa_"):
        service_key = "stripe"
    return ACCOUNTS[service_key]


def _pro_attached() -> bool:
    from core.credential_checks import livepatch_state

    return livepatch_state()["pro"] == "attached"


def _in_use(service) -> bool:
    from core import credentials

    # Web prints and the worker reminds, so both must get the same answer: nothing here opens
    # a key, and a key only the worker holds (.env) is named to both (docker-compose.yml).
    if service.method:
        # Of the email services only the one that sends counts.
        if service.method != credentials.sending_method():
            return False
        return service.method != credentials.METHOD_SMTP or credentials.method_configured("smtp")
    if service.key in settings.WORKER_KEY_SERVICES:
        return True
    if service.key == "livepatch" and _pro_attached():
        return True  # attached on the server itself, with no key saved here
    named = [f for f in service.fields if f.kind != credentials.TEST_ONLY and f.required]
    needed = [f for f in named if f.secret] or named
    return bool(needed) and all(credentials.is_set(f.name) for f in needed)


def accounts() -> list[str]:
    """The accounts to write down, in a stable order, each once."""
    from core import credentials

    out = list(ALWAYS)
    for service in credentials.SERVICES:
        label = account_for(service.key)
        if label and label not in out and _in_use(service):
            out.append(label)
    return out


def sysadmins() -> list[tuple[str, str]]:
    """(name, sign-in email) of each sysadmin who can sign in, by name."""
    from community.models import RoleAssignment
    from core.policy import SYSADMIN
    from core.scoping import system_access

    with system_access("emergency sheet: the sysadmins"):
        rows = (
            RoleAssignment.objects.active()
            .filter(role=SYSADMIN, person__user__is_active=True)
            .select_related("person__user")
        )
        found = {(r.person.display_name, r.person.user.email.lower()) for r in rows}
    return sorted(found)


def printed_actor(people: list[tuple[str, str]]) -> str:
    """The sysadmin the console command is printed with: the first who may run
    it from the console, where no session vouches for them (D164)."""
    from accounts.models import User
    from core import elevation

    for _name, email in people:
        user = User.objects.filter(email=email).first()
        if user is not None and not elevation.held_back_outside_session(user):
            return email
    return ""


def printed_people(people: list[tuple[str, str]], actor: str) -> tuple[list, int]:
    """(the sysadmins listed by name, how many more there are). The one in the command comes
    first: the steps call them "a sysadmin listed above"."""
    return sorted(people, key=lambda p: p[1] != actor)[:NAMED], max(len(people) - NAMED, 0)


LOCKED_OUT = "--board-locked-out"  # breakglass_signin_link: go ahead without the board


def signin_command(email: str, actor: str) -> list[str]:
    """The console command that makes a one-time sign-in link, as the lines
    to type: each ends with a backslash, so they also work typed as one."""
    return [
        f"cd {APP_DIR}",
        f"{COMPOSE} \\",
        "  exec web python manage.py breakglass_signin_link \\",
        f"  --email {shlex.quote(email)} \\",
        f"  --actor {shlex.quote(actor)} \\",
        '  --reason "Lost every way to sign in"',
    ]


def install_command(tag: str, *, address: str = "", repair: bool = False) -> list[str]:
    """Repair this server, or set up a new one at ``address``."""
    options = "--repair" if repair else f"--hostname {_host(address)}"
    end = f"  | sudo bash -s -- {options}"
    return ["curl -fsSL \\", f"  {INSTALLER.format(tag=tag)} \\", end]


def _host(address: str) -> str:
    return address.split("://", 1)[-1].split("/", 1)[0]


def _tag() -> str:
    return f"v{settings.APP_RELEASE}"


@dataclass(frozen=True)
class Page:
    """A page a step sends the reader to: its URL name and the words the step
    uses, which the page must show (checked by the release test)."""

    url_name: str
    words: tuple[str, ...]


# The pages and buttons the steps name.
PAGES: tuple[Page, ...] = (
    Page("people", ("People",)),
    Page("person_detail", ("Start a sign-in reset", "Nominate as sysadmin")),
    Page("decisions", ("Decisions waiting for you", "Approve for the board and show code")),
    Page("recovery_kit_restore", ("Restore from a recovery kit",)),
    Page("backup_restore", ("Restore from a backup",)),
)


def _steps(address: str, email: str, tag: str) -> list:
    """The four situations. ``steps_text`` fingerprints this with stand-ins,
    so only a change of the words or commands counts as a change here."""

    def step(text):
        return ("para", text)

    def typed(lines):
        return [*(("mono", line) for line in lines), ("itemgap", "")]

    return [
        ("formhead", "A. Someone can't sign in, and two other board members can"),
        step(
            "Use the portal. One board member opens **People**, the person's page, "
            "**Start a sign-in reset**. A different board member opens **Decisions waiting for "
            "you**, presses **Approve for the board and show code** and reads the code to the "
            "person by phone or face to face. The person signs in with their email address and "
            "types the code."
        ),
        ("formhead", "B. Nobody can approve a reset"),
        step(
            "1. Open the server's console (the login is on the other side) and type this. It "
            "removes the person's old passkeys, apps and recovery codes, and the board is emailed."
        ),
        *typed(signin_command(email, email)),
        step(
            "2. It shows a link that works once, for one hour. Open it in a browser and add a new "
            "passkey or app. To let someone else in, put their sign-in email after --email and "
            "leave --actor as it is (a sysadmin listed above)."
        ),
        step(
            "3. If it answers that two other board members can sign in, use A. If they can't sign "
            f"in or be reached either, type it again with {LOCKED_OUT} at the end. That is logged "
            "and the whole board is emailed."
        ),
        ("formhead", "C. The sysadmin is gone for good"),
        step(
            "One board member opens **People**, the new sysadmin's page, **Nominate as "
            "sysadmin**. A different board member approves it under **Decisions waiting for "
            "you**. If they can't sign in, do B first. Then change the logins on the other side."
        ),
        ("formhead", "D. The portal doesn't open"),
        step(
            f"First look from another connection at {address}, and at cloudflarestatus.com: "
            "if Cloudflare is down, wait. If the server is there, restart it from its provider's "
            "page. Still down after 15 minutes: type this on the server's console. It repairs and "
            "loses nothing."
        ),
        *typed(install_command(tag, repair=True)),
        step(
            "**If the server is lost**, get a new one (Ubuntu 24.04 LTS, 2 CPUs, 4 GB memory, "
            "40 GB disk) and a tunnel token (Cloudflare, Zero Trust, Networks, Tunnels, the "
            "portal's tunnel). On its console type this and give your name and email when asked:"
        ),
        *typed(install_command(tag, address=address)),
        step(
            "Open the link it shows. Under System administration choose **Restore from a recovery "
            "kit** (you need the kit and its passphrase), then **Restore from a backup** and pick "
            "the newest off-site backup. Then sign in again as you always did."
        ),
    ]


@dataclass(frozen=True)
class Part:
    """One part of the sheet: the ``key`` its fingerprint is kept under and
    how the reminders name it."""

    key: str
    label: str
    text: str


def _kit():
    from core import recovery_kit

    return recovery_kit.last_downloaded()


def _kit_words(kit) -> str:
    if kit is None:
        return (
            "No recovery kit had been saved when this was printed. Without one, a new server "
            "cannot open the backups."
        )
    return (
        f"Newest recovery kit when this was printed: saved {when_words(kit.downloaded_at)}. An "
        "older one may not open the backups."
    )


def parts() -> list[Part]:
    """What the sheet says now, part by part (``status`` compares these)."""
    people = sysadmins()
    actor = printed_actor(people)
    kit = _kit()
    # Ubuntu Pro is only the server's last report, which can miss a day: listed when it is
    # reported, never a reason to print again.
    compared = [a for a in accounts() if a != ACCOUNTS["livepatch"]]
    return [
        Part("address", "the portal's address", settings.PORTAL_BASE_URL),
        Part(
            "sysadmins",
            "the sysadmins or their sign-in emails",
            json.dumps([*printed_people(people, actor), actor]),
        ),
        Part("kit", "the recovery kit", _kit_words(kit) if kit is None else str(kit.pk)),
        Part("accounts", "the outside services in use", json.dumps(compared)),
        Part("steps", "the steps or commands", steps_text()),
    ]


def steps_text() -> str:
    """The words and commands themselves. The release tag is left out: the
    installer of any release fetches the newest one, so a new release alone
    never makes a printed sheet wrong."""
    return json.dumps(_steps("ADDRESS", "EMAIL", "TAG") + _storage_notes())


def _fingerprint(part: Part, salt: str) -> str:
    return hashlib.sha256(f"{salt}\0{part.key}\0{part.text}".encode()).hexdigest()


def _storage_notes() -> list:
    return [
        (
            "para",
            "Write **where** each login is kept and who can open it, never the password itself. "
            "Keep the kit's passphrase somewhere other than the kit. Two people should be able "
            "to reach everything here.",
        ),
    ]


def render(number: str, printed_at, printed_by: str) -> bytes:
    """The sheet as PDF bytes: the steps on one side, the lines on the other."""
    from community.models import CommunityProfile

    people = sysadmins()
    if not people:
        raise SheetError("No sysadmin has a login that works, so the sheet can't be made.")
    actor = printed_actor(people)
    if not actor:
        raise SheetError(
            "No sysadmin has used a passkey or an authenticator app yet, so the command on the "
            "sheet would be refused. Sign in with one, then print again."
        )
    address = settings.PORTAL_BASE_URL
    footer = (f"Emergency access sheet no. {number}", f"Printed {when_words(printed_at)}")
    listed, more = printed_people(people, actor)
    named = ", ".join(f"{pdf.plain(name)} ({pdf.plain(email)})" for name, email in listed)
    if more:
        named += f" and {more} more"
    front = [
        *pdf.letterhead(CommunityProfile.get().legal_name or None, footer=footer),
        ("title", f"Emergency access sheet no. {number}"),
        (
            "note",
            f"Printed {when_words(printed_at)} by {pdf.plain(printed_by)}, portal version "
            f"{settings.APP_RELEASE}. Keep it sealed: with the logins it leads to, it opens the "
            "whole portal. If a later one exists, destroy this one.",
        ),
        ("gap", ""),
        ("normal", f"**Portal:** {pdf.plain(address)}"),
        ("normal", f"**Sysadmin{'s' if len(people) > 1 else ''}:** {named}"),
        ("gap", ""),
        *_steps(pdf.plain(address), actor, _tag()),
    ]
    if any(style == "mono" and len(line) > LINE_CHARS for style, line in front):
        raise SheetError(
            "A sign-in email or the portal's address is too long to print on one line. Give the "
            "sysadmin a shorter sign-in email, then print again."
        )

    logins = accounts()
    # Room to write on every line, and still one side of paper with every service on.
    line = 20.0 if len(logins) <= 16 else 16.0

    def cells(labels):
        return [
            pdf.SignatureCell(
                box=pdf.SignatureBox(key=n, width=240.0, height=line), name=pdf.plain(label)
            )
            for n, label in enumerate(labels)
        ]

    back = [
        ("pagebreak", ""),
        ("title", "Where everything is kept (fill in by hand)"),
        *_storage_notes(),
        ("formhead", "Recovery kit"),
        ("para", pdf.plain(_kit_words(_kit()))),
        ("signatures", cells(["The kit is kept", "Its passphrase is kept"])),
        ("formhead", "Logins"),
        ("signatures", cells([*logins, *2 * ["Can open this envelope (name, phone)"]])),
    ]
    return pdf.render(front + back, title=f"Emergency access sheet no. {number}")


# --- Printing, confirming, and whether the paper is still right --------------------------


def changes(sheet: EmergencySheet, now: list[Part] | None = None) -> list[str]:
    """The parts of ``sheet`` that are no longer what the portal would print."""
    now = parts() if now is None else now
    return [p.label for p in now if sheet.facts.get(p.key) != _fingerprint(p, sheet.salt)]


def _print_lock() -> None:
    """One print or confirmation at a time, held to the end of the transaction."""
    from core.locks import lock

    lock(EmergencySheet, 0)


def print_sheet(actor, *, request=None) -> tuple[EmergencySheet, bytes]:
    """A new numbered sheet: what it says is fingerprinted, the PDF is not kept."""
    from audit.services import record_event
    from core import policy

    policy.require(actor, "system.run_task")
    with transaction.atomic():
        _print_lock()
        salt = secrets.token_hex(16)
        sheet = EmergencySheet.objects.create(
            printed_by=actor,
            release=settings.APP_RELEASE,
            salt=salt,
            facts={p.key: _fingerprint(p, salt) for p in parts()},
        )
        data = render(sheet.number, sheet.printed_at, _name(actor))
        record_event(
            "system.emergency_sheet_printed",
            actor=actor,
            request=request,
            target=sheet,
            metadata={"sheet": sheet.pk},
        )
    return sheet, data


def _name(user) -> str:
    person = getattr(user, "person", None)
    return person.display_name if person is not None else "a sysadmin"


def status() -> dict:
    """``state``: "none" (never printed), "unstored" (a right one is printed,
    nobody confirmed that it is in the envelope), "stale" (what is in the
    envelope, or was printed last, is no longer right), "check" (time to look
    at the handwritten part) or "current"."""
    latest = EmergencySheet.objects.select_related("printed_by").order_by("-pk").first()
    out = {
        "state": "none",
        "latest": latest,
        "envelope": None,
        "checked": None,
        "changed": [],
        "check_due": None,
        "can_store": False,
    }
    if latest is None:
        return out
    now = parts()
    confirmed = (
        EmergencySheetEvent.objects.filter(kind__in=(Kind.STORED, Kind.CHECKED))
        .select_related("sheet", "by")
        .order_by("-pk")
        .first()
    )
    envelope = confirmed.sheet if confirmed else None
    latest_right = not changes(latest, now)
    out["envelope"] = envelope
    out["checked"] = confirmed
    out["can_store"] = latest_right and (envelope is None or envelope.pk != latest.pk)
    if envelope is not None:
        out["changed"] = changes(envelope, now)
        out["check_due"] = confirmed.at + datetime.timedelta(days=CHECK_DAYS)
        if not out["changed"]:
            out["state"] = "check" if timezone.now() >= out["check_due"] else "current"
            return out
    if latest_right:
        out["state"] = "unstored"
    else:
        out["state"] = "stale"
        out["changed"] = out["changed"] or changes(latest, now)
    return out


def _refuse_an_old_page(st: dict, sheet_pk: int) -> None:
    """Pressed on a page opened before a newer sheet went into the envelope."""
    envelope = st["envelope"]
    if envelope and not st["changed"] and not st["can_store"] and envelope.pk != sheet_pk:
        raise SheetError(f"Sheet no. {envelope.number} is in the envelope now, and it is right.")


def confirm(actor, sheet_pk: int, kind: str, *, request=None) -> EmergencySheetEvent:
    """Someone says the newest sheet is in the envelope (``stored``), or that
    they opened it and it is all still right (``checked``)."""
    from audit.services import record_event
    from core import policy

    policy.require(actor, "system.confirm_emergency_sheet")
    with transaction.atomic():
        _print_lock()
        st = status()
        if kind == Kind.STORED:
            if st["envelope"] and st["envelope"].pk == sheet_pk and not st["changed"]:
                return st["checked"]  # someone else has just confirmed it
            _refuse_an_old_page(st, sheet_pk)
            if st["latest"] is None or st["latest"].pk != sheet_pk or not st["can_store"]:
                if st["latest"] is not None and st["can_store"]:
                    raise SheetError(
                        f"Sheet no. {st['latest'].number} is newer: put that one in the envelope."
                    )
                raise SheetError("Something on that sheet has changed since. Print a new one.")
            sheet = st["latest"]
        elif kind == Kind.CHECKED:
            _refuse_an_old_page(st, sheet_pk)
            if st["envelope"] is None or st["envelope"].pk != sheet_pk or st["changed"]:
                raise SheetError("The sheet in the envelope is out of date. Print a new one.")
            sheet = st["envelope"]
        else:
            raise SheetError("Choose what you are confirming.")
        event = EmergencySheetEvent.objects.create(sheet=sheet, kind=kind, by=actor)
        record_event(
            f"system.emergency_sheet_{event.kind}",
            actor=actor,
            request=request,
            target=sheet,
            metadata={"sheet": sheet.pk},
        )
    return event


# --- Reminders ---------------------------------------------------------------------------


def words(st: dict) -> tuple[str, str]:
    """(what to do, why) for a state that needs someone; ("", "") otherwise."""
    if st["state"] == "stale":
        return (
            "Print a new emergency sheet",
            "Changed since the last one: " + ", ".join(st["changed"]),
        )
    if st["state"] == "unstored":
        return (
            f"Put emergency sheet no. {st['latest'].number} in the envelope",
            "Printed, but nobody has confirmed that it replaced the old one",
        )
    if st["state"] == "check":
        return (
            "Check the emergency sheet in the envelope",
            f"The handwritten part was last confirmed on {when_words(st['checked'].at)}",
        )
    return "", ""


def board_items(user) -> list:
    """My items, for sysadmins and the board. Their groups are on the login,
    so nobody else's pages read anything here."""
    from django.urls import reverse

    from core import policy
    from core.my_items import Item

    if not policy.roles_for(user).groups & {policy.BOARD, policy.SYSADMIN}:
        return []
    st = status()
    title, why = words(st)
    if not title or not policy.can(user, "system.confirm_emergency_sheet"):
        return []
    # Only a sysadmin prints; the board confirms and checks.
    if st["state"] == "stale" and not policy.can(user, "system.run_task"):
        return []
    return [
        Item(
            "System administration",
            title,
            why,
            reverse("emergency_sheet"),
            "warning",
            None,
            nav="",
            icon="key",
        )
    ]


def remind() -> int:
    """Daily: email the sysadmins and the board while the paper needs someone,
    once for each reason and again every ``REMIND_DAYS``. How many went."""
    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails

    st = status()
    title, why = words(st)
    if not title:
        return 0
    if st["state"] == "unstored" and timezone.now() < st["latest"].printed_at + UNSTORED_GRACE:
        return 0
    sheet = st["envelope"] or st["latest"]
    since = timezone.now() - datetime.timedelta(days=REMIND_DAYS)
    recent = EmergencySheetEvent.objects.filter(kind=Kind.REMINDED, sheet=sheet, at__gt=since)
    admins = {email for _name, email in sysadmins()}
    link = settings.PORTAL_BASE_URL + reverse("emergency_sheet")
    # Only a sysadmin prints.
    asked = "Ask a sysadmin to print a new emergency sheet" if st["state"] == "stale" else title
    sent = 0
    # Each group is noted apart: mail that one never got is tried again the next day, and
    # never stops or repeats the other's.
    for group, to, ask in (
        ("sysadmins", admins, title),
        ("board", set(board_emails()) - admins, asked),
    ):
        said = f"{group}\0{st['state']}\0{title}\0{why}"
        reason = hashlib.sha256(said.encode()).hexdigest()
        if not to or recent.filter(reason=reason).exists():
            continue
        went = mail_board(
            to,
            subject=ask,
            body=(
                f"{why}.\n\nThe emergency access sheet is the paper in the sealed envelope that "
                "says how to get back into the portal. It has to be right on the day it is needed."
                f"\n\n{ask}: {link}"
            ),
            urgent=True,
        )
        if went:
            EmergencySheetEvent.objects.create(sheet=sheet, kind=Kind.REMINDED, reason=reason)
        sent += went
    return sent
