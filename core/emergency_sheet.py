"""The printed emergency access sheet (D-EMERGENCY-SHEET, owner 2026-12-22).

One sheet of paper, both sides, for a sealed envelope that a second board
member can also reach: how to get back in when nobody can sign in, when the
sysadmin is gone, or when the server is lost, and a line for each login that
says where it is kept: typed in the portal (``core.emergency_answers``, owner
2026-12-24) or, left empty there, written with a pen. The portal never prints
or stores a secret: no password, passphrase, key or recovery code is on it.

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
3. **Where things are kept.** The portal cannot see whether that is still
   true, so every ``CHECK_DAYS`` it asks a sysadmin or a board member to open
   the envelope and confirm that it is.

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
from django.db.models import Subquery
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core import emergency_answers, pdf
from core.models import ChainEpoch, EmergencySheet, EmergencySheetEvent

Kind = EmergencySheetEvent.Kind
_BLANK = emergency_answers.Answer()

NAMED = 4  # sysadmins listed by name: more would push the steps onto a third side
LINE_CHARS = 96  # a longer command line would be cut at the edge of the paper
CHECK_DAYS = 180  # how often someone confirms where things are kept
REMIND_DAYS = 30  # the same reminder is emailed again after this long
UNSTORED_GRACE = datetime.timedelta(days=1)  # before an unconfirmed print is emailed about

DEFAULT_DIR = "/opt/hoa-portal"  # the installer's own (infra/poc/install.sh)
COMPOSE = "sudo docker compose -f docker-compose.yml -f docker-compose.tunnel.yml"
INSTALLER = "infra/poc/install.sh"  # in the portal's folder, and in a clone of its code
CODE_REPO = "suspicious-goose/HOA-Portal"
# Port 443, as the servers fetch it: open wherever the web is (infra/poc/lib.sh CODE_SSH_URL).
CODE = f"ssh://git@ssh.github.com:443/{CODE_REPO}.git"
CODE_KEY = "/root/key"  # a new server's own key for the code (D-CODE-KEY)
CODE_CLONE = "/root/portal"
GITHUB_PRINT = "+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"  # GitHub's published host key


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
    "control_portal": "",  # the portal runs without it
    "test_box": "",
}
# Always listed: the portal cannot run or be reached without them. The key is
# the line's slot (``EmergencySheetAnswer.slot``): never change one.
ALWAYS: dict[str, str] = {
    "server": "Server provider or host (the server's console)",
    "cloudflare": "Cloudflare (the web address and the tunnel)",
    "domain": "Domain name registrar",
    "mailbox": "The association's email mailbox",
    "vault": "Shared password manager",
    "github": "GitHub (the portal's program)",
}
# Not every association has this: "we don't have one" leaves the line out. GitHub is never
# left out: a new server gets the portal's program with that login (D-CODE-KEY).
OPTIONAL = frozenset({"vault"})
KIT_LINES = {"kit": "The kit is kept", "kit_words": "Its passphrase is kept"}
PEOPLE_LINES = {
    "envelope_1": "Can open this envelope (name, phone)",
    "envelope_2": "Can open this envelope too (name, phone)",
}


def slot_for(label: str) -> str:
    """The slot of a login's line: its own, or the first service that shares it."""
    for named in (ALWAYS, ACCOUNTS):
        for slot, known in named.items():
            if known == label:
                return slot
    raise KeyError(label)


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

    out = list(ALWAYS.values())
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
        f"cd {shlex.quote(settings.HOST_APP_DIR)}",
        f"{COMPOSE} \\",
        "  exec web python manage.py breakglass_signin_link \\",
        f"  --email {shlex.quote(email)} \\",
        f"  --actor {shlex.quote(actor)} \\",
        '  --reason "Lost every way to sign in"',
    ]


def repair_command() -> list[str]:
    """Repair this server with the installer it already has."""
    return [f"sudo bash {shlex.quote(settings.HOST_APP_DIR)}/{INSTALLER} --repair"]


def key_commands() -> list[str]:
    """A new server's key for the code, shown as a code to scan with a phone."""
    return [
        f"sudo ssh-keygen -q -t ed25519 -N '' -f {CODE_KEY}",
        "sudo apt-get update; sudo apt-get install -y git qrencode",
        f"sudo cat {CODE_KEY}.pub | tee /dev/tty | qrencode -t UTF8",
    ]


def install_commands(address: str) -> list[str]:
    """Set up a new server at ``address`` with that key."""
    return [
        f'sudo GIT_SSH_COMMAND="ssh -i {CODE_KEY}" git clone \\',
        f"  {CODE} {CODE_CLONE}",
        *_fitting(f"sudo bash {CODE_CLONE}/{INSTALLER} --code-key {CODE_KEY}", address),
    ]


def _fitting(command: str, address: str) -> list[str]:
    """One line, or two when the portal's address is too long for it."""
    option = f"--hostname {_host(address)}"
    whole = f"{command} {option}"
    return [whole] if len(whole) <= LINE_CHARS else [f"{command} \\", f"  {option}"]


def _host(address: str) -> str:
    return address.split("://", 1)[-1].split("/", 1)[0]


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
    Page("make_production", ("Make this the production site",)),
)


def _steps(address: str, email: str) -> list:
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
            "person, who signs in with their email address and types it."
        ),
        ("formhead", "B. Nobody can approve a reset"),
        step(
            "1. Open the server's console (login: other side) and type this. It removes the "
            "person's passkeys, apps and codes."
        ),
        *typed(signin_command(email, email)),
        step(
            "2. It shows a link that works once, for one hour. Open it in a browser and add a new "
            "passkey or app. To let someone else in, put their sign-in email after --email and "
            "leave --actor as it is (a sysadmin listed above)."
        ),
        step(
            "3. If it answers that two other board members can sign in, use A. If they can't sign "
            f"in or be reached either, type it again with {LOCKED_OUT} at the end. The whole "
            "board is emailed."
        ),
        ("formhead", "C. The sysadmin is gone for good"),
        step(
            "One board member opens **People**, the new sysadmin's page, **Nominate as "
            "sysadmin**. Another approves it under **Decisions waiting for you**. If they can't "
            "sign in, do B first. Then change the logins on the other side."
        ),
        ("formhead", "D. The portal doesn't open"),
        step(
            f"Look from another connection at {address}, and at cloudflarestatus.com: if "
            "Cloudflare is down, wait. If the server is there, restart it from its provider's "
            "page. Still down after 15 minutes: type this there."
        ),
        *typed(repair_command()),
        step(
            "**If the server is lost**, get a new one (Ubuntu 24.04 LTS, 2 CPUs, 4 GB memory, "
            "40 GB disk) and a tunnel token (Cloudflare, Zero Trust, Networks, Tunnels). Type "
            "this on its console; it shows a key:"
        ),
        *typed(key_commands()),
        step(
            f"Add that key at github.com/{CODE_REPO}/settings/keys "
            "(GitHub login: other side), without write access. Type this. Say yes only to a "
            f"fingerprint starting {GITHUB_PRINT[:12]}. Paste the token if asked:"
        ),
        *typed(install_commands(address)),
        step(
            "Open the link it shows. Under System administration choose **Restore from a recovery "
            "kit**, then **Restore from a backup** and the newest off-site one from before the "
            "loss. Then **Make this the production site**, so email goes out."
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


@dataclass(frozen=True)
class Facts:
    """What the sheet is made from, read once: its fingerprint and its PDF never differ."""

    people: list
    actor: str
    kit: object
    logins: list
    saved: list  # EmergencySheetAnswer, still sealed


def read_facts() -> Facts:
    people = sysadmins()
    return Facts(people, printed_actor(people), _kit(), accounts(), emergency_answers.rows())


def parts(facts: Facts | None = None) -> list[Part]:
    """What the sheet says now, part by part (``status`` compares these)."""
    facts = facts or read_facts()
    people, actor, kit = facts.people, facts.actor, facts.kit
    # Ubuntu Pro is only the server's last report, which can miss a day: listed when it is
    # reported, never a reason to print again.
    compared = [a for a in facts.logins if a != ACCOUNTS["livepatch"]]
    return [
        Part("address", "the portal's address", settings.PORTAL_BASE_URL),
        Part(
            "sysadmins",
            "the sysadmins or their sign-in emails",
            json.dumps([*printed_people(people, actor), actor]),
        ),
        Part("kit", "the recovery kit", _kit_words(kit) if kit is None else str(kit.pk)),
        Part("accounts", "the outside services in use", json.dumps(compared)),
        # Each line's revision, never its words. "" while none is typed, so a sheet
        # printed before lines could be typed stays right.
        Part(
            "kept",
            "where things are kept",
            json.dumps([[r.slot, r.revision] for r in facts.saved]) if facts.saved else "",
        ),
        Part("steps", "the steps or commands", steps_text()),
    ]


def steps_text() -> str:
    """The words and commands themselves. No release is named: the
    installer fetches the newest one, so a new release alone never makes a
    printed sheet wrong."""
    return json.dumps(_steps("ADDRESS", "EMAIL") + _storage_notes())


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


def render(number: str, printed_at, printed_by: str, facts: Facts | None = None) -> bytes:
    """The sheet as PDF bytes: the steps on one side, where things are kept on the other."""
    from community.models import CommunityProfile

    facts = facts or read_facts()
    people, actor, logins = facts.people, facts.actor, facts.logins
    if not people:
        raise SheetError("No sysadmin has a login that works, so the sheet can't be made.")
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
        *_steps(pdf.plain(address), actor),
    ]
    if any(style == "mono" and len(line) > LINE_CHARS for style, line in front):
        raise SheetError(
            "A command is too long to print on one line. Give the sysadmin a shorter sign-in "
            "email, or move the portal to a shorter address or a folder on the server with a "
            f"shorter name (now {settings.HOST_APP_DIR}), then print again."
        )

    answers = emergency_answers.read(facts.saved)
    shown = {*KIT_LINES, *PEOPLE_LINES, *map(slot_for, logins)}
    if any(not a.readable for slot, a in answers.items() if slot in shown):
        raise SheetError(
            "Some of the lines typed in can't be opened any more. Open Where things are kept, "
            "type the marked ones again, then print."
        )
    lines = {slot_for(label): label for label in logins}
    # "We don't have one" counts only where it may be said: GitHub's line could be left out once.
    lines = {
        s: label
        for s, label in lines.items()
        if s not in OPTIONAL or not answers.get(s, _BLANK).unused
    }
    # Room to write on every line, and still one side of paper with every service on.
    line = 20.0 if len(lines) <= 16 else 16.0

    def cells(labels):
        return [
            pdf.SignatureCell(
                box=pdf.SignatureBox(key=n, width=emergency_answers.PRINT_WIDTH, height=line),
                name=pdf.plain(label),
                written=answers.get(slot, _BLANK).text,
            )
            for n, (slot, label) in enumerate(labels.items())
        ]

    printed = [*KIT_LINES, *lines, *PEOPLE_LINES]
    blank = any(not answers.get(slot, _BLANK).text for slot in printed)
    back = [
        ("pagebreak", ""),
        (
            "title",
            "Where everything is kept" + (" (fill in empty lines by hand)" if blank else ""),
        ),
        *_storage_notes(),
        ("formhead", "Recovery kit"),
        ("para", pdf.plain(_kit_words(facts.kit))),
        ("signatures", cells(KIT_LINES)),
        ("formhead", "Logins"),
        ("signatures", cells(lines | PEOPLE_LINES)),
    ]
    return pdf.render(front + back, title=f"Emergency access sheet no. {number}")


# --- Printing, confirming, and whether the paper is still right --------------------------


def changes(sheet: EmergencySheet, now: list[Part] | None = None) -> list[str]:
    """The parts of ``sheet`` that are no longer what the portal would print."""
    now = parts() if now is None else now
    return [
        p.label
        for p in now
        # A part that an older sheet knows nothing of counts once it says something.
        if (p.key in sheet.facts or p.text)
        and sheet.facts.get(p.key) != _fingerprint(p, sheet.salt)
    ]


def print_sheet(actor, *, request=None) -> tuple[EmergencySheet, bytes]:
    """A new numbered sheet: what it says is fingerprinted, the PDF is not kept."""
    from audit.services import record_event
    from core import fresh_mfa, policy

    policy.require(actor, "system.run_task")
    with transaction.atomic():
        emergency_answers.lock_lines()
        salt = secrets.token_hex(16)
        facts = read_facts()
        if facts.saved:  # it says where things are kept
            fresh_mfa.require(request, error=SheetError)
        sheet = EmergencySheet.objects.create(
            printed_by=actor,
            release=settings.APP_RELEASE,
            salt=salt,
            facts={p.key: _fingerprint(p, salt) for p in parts(facts)},
        )
        data = render(sheet.number, sheet.printed_at, _name(actor), facts)
        record_event(
            "system.emergency_sheet_printed",
            actor=actor,
            request=request,
            target=sheet,
            metadata={"sheet": sheet.pk},
        )
    return sheet, data


# --- The typed lines ---------------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    slot: str
    label: str
    optional: bool
    answer: emergency_answers.Answer


def has_answers(*, words: bool = False) -> bool:
    """Whether a line is saved; ``words``: other than "we don't have one"."""
    saved = emergency_answers.EmergencySheetAnswer.objects.all()
    return (saved.filter(unused=False) if words else saved).exists()


def record_seen(actor, *, request=None) -> None:
    """Someone opened the page that shows the typed lines."""
    from audit.services import record_event

    record_event("system.emergency_sheet_lines_viewed", actor=actor, request=request)


def lines_to_fill() -> tuple[list[tuple[str, list[Line]]], str]:
    """(the lines of the back in groups, with what is saved; the version they were read at)."""
    saved = emergency_answers.rows()
    answers = emergency_answers.read(saved)
    logins = {slot_for(label): label for label in accounts()}
    groups = [
        (
            title,
            [Line(s, label, s in OPTIONAL, answers.get(s, _BLANK)) for s, label in named.items()],
        )
        for title, named in (
            ("Recovery kit", KIT_LINES),
            ("Logins", logins),
            ("Who can open the envelope", PEOPLE_LINES),
        )
    ]
    return groups, emergency_answers.version(saved)


@sensitive_variables("typed")
def save_answers(actor, typed: dict, *, seen: str, request=None) -> int:
    """Save the typed lines (``emergency_answers.save``); how many changed."""
    from audit.services import record_event
    from core import policy

    policy.require(actor, "system.run_task")
    known = {*ALWAYS, *ACCOUNTS, *KIT_LINES, *PEOPLE_LINES}
    typed = {
        s: emergency_answers.Answer() if a.unused and s not in OPTIONAL else a
        for s, a in typed.items()
        if s in known
    }
    with transaction.atomic():
        emergency_answers.lock_lines()
        changed = emergency_answers.save(typed, actor, seen=seen)
        if changed:
            record_event(
                "system.emergency_sheet_lines_changed",
                actor=actor,
                request=request,
                metadata={"lines": changed},
            )
    return changed


def _name(user) -> str:
    person = getattr(user, "person", None)
    return person.display_name if person is not None else "a sysadmin"


def status(*, ask_restored: bool = False) -> dict:
    """``state``: "none" (never printed), "unstored" (a right one is printed,
    nobody confirmed that it is in the envelope), "stale" (what is in the
    envelope, or was printed last, is no longer right), "check" (time to look
    at where things are kept, or in the envelope after a restore: ``restored``)
    or "current". ``ask_restored``: also say so when no sheet is known (one more query, so
    not for My items, which every page of the board reads)."""
    restores = ChainEpoch.objects.filter(reason="restore").order_by("-pk")
    latest = (
        EmergencySheet.objects.select_related("printed_by")
        .annotate(restored_at=Subquery(restores.values("started_at")[:1]))
        .order_by("-pk")
        .first()
    )
    out = {
        "state": "none",
        "latest": latest,
        "envelope": None,
        "checked": None,
        "changed": [],
        "check_due": None,
        "restored": None,
        "expected": latest.number if latest else "",  # what the envelope should hold
        "can_store": False,
    }
    if latest is None:
        if ask_restored:
            out["restored"] = restores.values_list("started_at", flat=True).first()
        return out
    restored = latest.restored_at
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
        if not out["changed"] and envelope.pk != latest.pk:
            # A newer right one may have gone in without anyone confirming it.
            out["expected"] = envelope.number + (
                f" or no. {latest.number}" if out["can_store"] else ""
            )
        out["check_due"] = confirmed.at + datetime.timedelta(days=CHECK_DAYS)
    # The restored records may not know the sheet that is really in the envelope (#507), until
    # someone looks, or a newer one is printed to go in it.
    known = max(confirmed.at if confirmed else latest.printed_at, latest.printed_at)
    if restored and restored > known:
        out["restored"] = restored
    newer = out["can_store"] and restored and not out["restored"]
    if envelope is not None and not out["changed"] and not (newer and confirmed.at < restored):
        due = timezone.now() >= out["check_due"]
        out["state"] = "check" if due or out["restored"] else "current"
    elif latest_right:
        out["state"] = "check" if out["restored"] else "unstored"
    else:
        out["state"] = "stale"
        out["changed"] = out["changed"] or changes(latest, now)
    return out


def _is(sheet, number: str) -> bool:
    """The full number on the paper: a restored backup gives the same row ids out again, so
    the id alone could name another print (#507)."""
    return sheet is not None and sheet.number == (number or "").strip().upper()


def _refuse_an_old_page(st: dict, number: str) -> None:
    """Pressed on a page opened before a newer sheet went into the envelope."""
    envelope = st["envelope"]
    if envelope and not st["changed"] and not st["can_store"] and not _is(envelope, number):
        raise SheetError(f"Sheet no. {envelope.number} is in the envelope now, and it is right.")


def confirm(actor, number: str, kind: str, *, request=None) -> EmergencySheetEvent:
    """Someone says the newest sheet is in the envelope (``stored``), or that
    they opened it and it is all still right (``checked``). ``number``: as printed."""
    from audit.services import record_event
    from core import policy

    policy.require(actor, "system.confirm_emergency_sheet")
    with transaction.atomic():
        emergency_answers.lock_lines()
        st = status()
        if kind == Kind.STORED:
            if _is(st["envelope"], number) and not st["changed"]:
                return st["checked"]  # someone else has just confirmed it
            _refuse_an_old_page(st, number)
            if not _is(st["latest"], number) or not st["can_store"]:
                if st["latest"] is not None and st["can_store"]:
                    raise SheetError(
                        f"Sheet no. {st['latest'].number} is newer: put that one in the envelope."
                    )
                raise SheetError("Something on that sheet has changed since. Print a new one.")
            sheet = st["latest"]
        elif kind == Kind.CHECKED:
            _refuse_an_old_page(st, number)
            if not _is(st["envelope"], number) or st["changed"]:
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
    if st["state"] == "check" and st["restored"]:
        after = f"The portal was restored from a backup on {when_words(st['restored'])}"
        return (
            "Check the emergency sheet in the envelope",
            f"{after}. Open the envelope: if it isn't no. {st['expected']}, a sysadmin "
            "prints a new one",
        )
    if st["state"] == "check":
        return (
            "Check the emergency sheet in the envelope",
            f"Where things are kept was last confirmed on {when_words(st['checked'].at)}",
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
    # Each address is noted apart (hashed): mail that one never got is tried again the next
    # day, and never stops or repeats anyone else's (#507).
    for group, to, ask in (
        ("sysadmins", admins, title),
        ("board", set(board_emails()) - admins, asked),
    ):
        body = (
            f"{why}.\n\nThe emergency access sheet is the paper in the sealed envelope that "
            "says how to get back into the portal. It has to be right on the day it is needed."
            f"\n\n{ask}: {link}"
        )
        for address in sorted(to):
            said = f"{sheet.salt}\0{group}\0{address}\0{st['state']}\0{title}\0{why}"
            reason = hashlib.sha256(said.encode()).hexdigest()
            if recent.filter(reason=reason).exists():
                continue
            if mail_board({address}, subject=ask, body=body, urgent=True):
                EmergencySheetEvent.objects.create(sheet=sheet, kind=Kind.REMINDED, reason=reason)
                sent += 1
    return sent
