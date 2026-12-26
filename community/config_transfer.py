"""Export the community's configuration and import it into a blank install
(D-CONFIG, owner-approved design 2026-12-03).

Purpose: set a community up on a test install, export its configuration and
start a fresh production install from it. What travels is the community's
settings and set-up choices only (:data:`CONTENTS`), with the books'
structure since format 2 (the chart of accounts, funds, account mapping,
categories, coding rules and bank accounts: ``ledger.books_config``), never
people, homes, owners, balances, the books' entries, bank connections, votes,
documents, the audit log or any other record.

The file
--------
A text file, ``OAK-CREEK-PORTAL-CONFIGURATION v1`` on its first line (the
container, unchanged since format 1), an
authenticated header on the second (format, the portal's release, the key
derivation's fixed parameters, salt, nonce, when it was made, whether it
holds service keys) and the ciphertext (base64) after it. The whole payload
(JSON) is sealed with AES-256-GCM under a key derived from a passphrase the
exporter types (scrypt, n=2**17, r=8, p=1, as the recovery kit), with the
header as associated data: a wrong passphrase, a changed byte or a changed
header all give the same one plain error. Service keys are inside the
payload, so in the file they are only ever ciphertext.

Service keys
------------
Only someone who may manage keys (the sysadmin) can include them, and only
the services in :data:`KEY_SERVICES`: values a sysadmin typed in the portal
that web may open (D-KEYS). Left out on purpose: payments and bank
connections (pinned to one account and a second board member, D93/D148),
the worker-only secrets web never opens (D-KEYS), keys the portal makes
itself (vendor document key, seal certificate, push keys), and the server's
own settings (file store, off-site backups, test box, live payments). On
import, keys go through the same provider test Keys and connections runs on
a typed key (and on choosing the email sending method); a key that fails
its test or can't be tested here is not saved, and the result names it to
enter by hand (SEC-001). A key that passes goes through
``core.credentials.save`` like a typed key: sealed with the new server's
keys, audited by name, the board told, and a second board member's approval
where the rules ask for one (in initial setup mode one board member with a
fresh check completes it, D112). Whoever holds the file and its passphrase
can read the keys in it, so only the sysadmin may include them.

Import
------
Only into a blank install (:func:`blank_problems`), as the first step of the
Community setup wizard; refused otherwise, on every request. Blank includes
the books: the standard chart a new install makes for itself may be
replaced by the file's only while nothing references it and nobody changed
it (``ledger.books_config.problems``), checked only for a file that carries
the books. A format 1 file (0.65), or a format 2 file exported by a login
that may not view the books (the section is then left out), has no books
section and imports as before, leaving the books here as they are. Imports
are serialised by a transaction lock, and the blank check runs again under
it before anything is written. The file is
hostile input: the shape is checked before anything is opened, every field
is checked against the schema (unknown keys refused, no code ever
deserialized), then everything is written through the owning services
(``set_rule``, ``update_profile``, ``set_feature``, ``security_level.change``
and so on), with their own checks, audit events and notices, in one
transaction. Afterwards the wizard continues so the board reviews each step.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import re
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core import policy

logger = logging.getLogger(__name__)

EXPORT = "config.export"
IMPORT = "config.import"

# Format 2 (0.66.0): the books' structure (``books``). Format 1 files (0.65)
# are still read: they simply have no books section.
FORMAT = 2
READABLE_FORMATS = (1, 2)
MAGIC = "OAK-CREEK-PORTAL-CONFIGURATION v1"
KDF = "scrypt"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2**17, 8, 1
SALT_BYTES, NONCE_BYTES = 16, 12
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_PASSPHRASE = 300
FILE_SUFFIX = ".portal-config.txt"

# What a file holds, in the words the pages use (D-CONFIG).
BASE_CONTENTS = (
    "Community details (name, short name, time zone, fiscal year, welcome message, ARC form "
    "and sign-in help wording)",
    "Letterhead, remittance address, letter contact and signature",
    "Every governing rule with its citation and notes (not the monthly charge)",
    "Which optional features are on",
    "The security level",
    "The wording of statements, delinquency notices and the welcome letter",
    "The board's own words on help pages and in the privacy policy",
)
# Only when the exporter may see the books (``books.view``: BUG-002/EXP-001;
# a sysadmin-only export leaves the whole books section out).
BOOKS_CONTENTS = (
    "The chart of accounts (numbers, names, types, funds and which account sits under which), "
    "the owner-account mapping and the books categories",
    "The coding rules in use, with the words each one looks for on bank lines (these can "
    "include a payer's or vendor's name, as it appears on the bank's lines)",
    "The bank and cash accounts in the books (name, bank name, last four digits, fund and "
    "chart account), without any bank connection",
)
CONTENTS = BASE_CONTENTS + BOOKS_CONTENTS
BOOKS_LEFT_OUT = "The books' structure is left out: your role does not see the books."
NOT_CONTENTS = (
    "People, logins, homes and owners, board seats and roles (apart from any name a coding "
    "rule looks for on bank lines)",
    "Balances, opening balances and the books' start date, entries, bank lines, statements, "
    "reconciliations and budgets",
    "Payments, votes, meetings, documents, requests and every other record",
    "The audit log",
    "The monthly charge (set on its step, with the month it starts)",
    "Bank connections (each is set up again by hand, with a second board member)",
    "Pictures (logo and sign-in page), board permissions and the reporting basis",
    "Payment, bank and server keys",
)

PROFILE_FIELDS = (
    "legal_name",
    "short_name",
    "time_zone",
    "fiscal_year_start_month",
    "welcome_message",
    "arc_form_return_to",
    "arc_form_conditions",
    "signin_help_contact",
    "home_town_line",
)
LETTER_FIELDS = ("letterhead", "remit_to", "letter_contact", "letter_signature")
# The monthly charge is scheduled in the ledger from a month (D149): the
# board sets it on its own step, as the reseed leaves it to the dataset.
NOT_EXPORTED_RULES = frozenset({"dues.monthly_cents"})
# Keys and connections services whose keys may travel (see the module doc).
KEY_SERVICES = (
    "smtp2go",
    "ses",
    "smtp",
    "postgrid",
    "docupost",
    "click2mail",
    "ai",
    "sms",
    "twilio_verify",
)
_TEXT_MAX = 6000
_LIST_MAX = 1000

WRONG_FILE = "This is not a configuration file exported from the portal."
WRONG_PASSPHRASE = (  # nosec B105 - words, not a password
    "The passphrase is wrong, or the file was changed after it was exported."  # noqa: S105
)


class ConfigTransferError(Exception):
    """A refusal; the message is safe to show."""


# --- Who may --------------------------------------------------------------------------------


def may_export(user) -> bool:
    return policy.can(user, EXPORT)


def may_include_keys(user) -> bool:
    """Keys travel only with someone who may manage them (the sysadmin): a
    board member's export never carries a key they could not see."""
    return policy.can(user, "system.manage_keys")


# --- Blank install --------------------------------------------------------------------------


def may_export_books(actor) -> bool:
    """Whether an export by ``actor`` carries the books' structure: only for
    whoever may view the books (the books pages' own permission). A
    sysadmin-only login exports without it (BUG-002/EXP-001)."""
    return policy.can(actor, "books.view")


def books_problems() -> list[str]:
    """Why a file carrying the books' structure may not be imported here
    ([] when it may): the books' part of the blank check."""
    from ledger import services as ledger

    return ledger.books_config_problems()


def blank_problems(*, books: bool = True) -> list[str]:
    """Why this install is not blank, in plain words ([] when it is).
    ``books``: include the books' part (:func:`books_problems`), which
    applies only to a file that carries a books section (BUG-004: a format
    1 file, or one exported without the books, leaves them as they are).

    Blank means what a fresh install creates and nothing more: the first
    officer (and anyone else invited with a board seat or a role, but no
    home), no homes or owners, no records of any kind, no setup step done,
    no setting recorded (rules, features, security level, wording, help
    text, community details) and no earlier import. Service keys a sysadmin
    already saved here are allowed: the file's keys for those services are
    then left out (the ones here are kept)."""
    from arc.models import ArcRequest
    from audit.models import AuditEvent
    from comms.models import Announcement
    from community.models import (
        BoardSeat,
        GoverningRule,
        HelpText,
        Lot,
        Ownership,
        Person,
        RoleAssignment,
        SetupStepRecord,
        WelcomeLetterVersion,
    )
    from core.models import ApprovalRuleChange, FeatureSetting, SecurityLevelChange
    from core.scoping import system_access
    from documents.models import Document
    from governance.models import Meeting, Survey, Vote
    from ledger.models import BankTransaction, Budget, GLEntry, LedgerEntry, LetterTemplate
    from operations.models import Invoice, Vendor, WorkOrder

    problems = []
    with system_access("config import: is this install blank"):
        if SetupStepRecord.objects.exclude(action=SetupStepRecord.Action.STARTED).exists():
            problems.append("The Setup guide has already been worked on here.")
        if Lot.objects.exists() or Ownership.objects.exists():
            problems.append("Homes or owners have been added.")
        staff = set(BoardSeat.objects.values_list("person_id", flat=True)) | set(
            RoleAssignment.objects.values_list("person_id", flat=True)
        )
        if Person.objects.exclude(pk__in=staff).exists():
            problems.append("People other than the board and staff have been added.")
        records = (
            LedgerEntry,
            GLEntry,
            BankTransaction,
            Budget,
            Vote,
            Meeting,
            Survey,
            Document,
            ArcRequest,
            Vendor,
            WorkOrder,
            Invoice,
            Announcement,
        )
        if any(model.objects.exists() for model in records):
            problems.append("Records (books, votes, meetings, documents or others) exist.")
        settings_rows = (
            GoverningRule,
            FeatureSetting,
            SecurityLevelChange,
            ApprovalRuleChange,
            LetterTemplate,
            HelpText,
            WelcomeLetterVersion,
        )
        if any(model.objects.exists() for model in settings_rows) or (
            AuditEvent.objects.filter(
                action__in=("community.profile_changed", "community.letters_changed")
            ).exists()
        ):
            problems.append("Settings have already been recorded here.")
        if AuditEvent.objects.filter(action="config.imported").exists():
            problems.append("A configuration was already imported here.")
    if books:
        problems.extend(books_problems())
    return problems


def is_blank() -> bool:
    """Whether a configuration may be imported here at all (a file with the
    books' structure needs :func:`books_problems` empty too)."""
    return not blank_problems(books=False)


# --- Reading the configuration --------------------------------------------------------------


@dataclass
class KeysLeftOut:
    services: list[str] = field(default_factory=list)  # labels, for the page


def _profile() -> dict:
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    out = {name: getattr(profile, name) for name in PROFILE_FIELDS}
    out["fiscal_year_start_month"] = int(out["fiscal_year_start_month"])
    return out


def _letters() -> dict:
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    return {name: getattr(profile, name) or "" for name in LETTER_FIELDS}


# Settings whose highest value was lowered (0.204.0): an older file's is brought down to it.
LOWERED_LIMITS = {"dues.due_day": 28, "interest.posting_day": 27}


def _rules() -> list[dict]:
    from community.models import GoverningRule
    from community.rules import REGISTRY

    return [
        {"key": r.key, "value": r.value, "citation": r.citation or "", "notes": r.notes or ""}
        for r in GoverningRule.objects.order_by("key")
        if r.key in REGISTRY and r.key not in NOT_EXPORTED_RULES and (r.value or "") != ""
    ]


def _features() -> dict:
    from core import features
    from core.models import FeatureSetting

    return {
        row.key: bool(row.enabled)
        for row in FeatureSetting.objects.order_by("key")
        if row.key in features.BY_KEY
    }


def _letter_templates() -> list[dict]:
    from ledger.models import LetterKind, LetterTemplate

    return [
        {"kind": t.kind, "subject": t.subject, "body": t.body, "certified": bool(t.certified)}
        for t in LetterTemplate.objects.order_by("kind")
        if t.kind in LetterKind.values
    ]


def _welcome_entries(value) -> list:
    """One entry for each kind of letter; a file made before 0.190 holds only the new
    owners' letter, without its kind."""
    from community import welcome_letter

    if isinstance(value, dict):
        return [{"kind": welcome_letter.OWNER, **value}]
    return _list(value, "the welcome letters", len(welcome_letter.KINDS))


def _welcome_letter():
    from community import welcome_letter

    out = []
    for kind in welcome_letter.KINDS:
        subject, body, row = welcome_letter.current(kind)
        if row is not None:
            out.append({"kind": kind, "subject": subject, "body": body})
    return out or None


def _help_texts() -> list[dict]:
    from community import help as helpdocs
    from community import privacy_policy

    out = []
    for slug in sorted(helpdocs.BY_SLUG):
        row = helpdocs.current_text(slug)
        if row is not None and row.body:
            out.append({"topic": slug, "body": row.body})
    policy_row = helpdocs.current_text(privacy_policy.TOPIC)
    if policy_row is not None and policy_row.body:
        out.append({"topic": privacy_policy.TOPIC, "body": policy_row.body})
    return out


SENDER = "DEFAULT_FROM_EMAIL"


@sensitive_variables("values", "st")
def _keys(left_out: KeysLeftOut) -> list[dict]:
    """The portal's own values of each service in :data:`KEY_SERVICES` that
    web can open. A service with a value web cannot open (unreadable, or
    sealed for the worker) is left out whole and named for the page."""
    from core import credentials

    st = credentials.snapshot()
    out = []
    for key in KEY_SERVICES:
        service = credentials.BY_KEY[key]
        names = [n for n in credentials.portal_names(key) if n not in service.implied]
        # The email services share the sender: it travels with the method that
        # sends, and one left from a removed key is no key to export.
        sending = bool(service.method) and credentials.sending_method() == service.method
        # Also when its keys are only in the server's settings (#551), never for a service
        # that has none at all.
        sends = sending and (names or credentials.method_configured(service.method))
        if sends and SENDER in st.values and SENDER not in names:
            names.append(SENDER)
        if not names or (names == [SENDER] and not sending):
            continue
        values = {}
        usable = True
        for name in names:
            cur = st.values.get(name)
            if (
                cur is None
                or cur.unreadable
                or cur.worker_only
                or not credentials.web_readable(name)
            ):
                usable = False
                break
            values[name] = "" if cur.value is None else str(cur.value)
        if not usable:
            left_out.services.append(service.label)
            continue
        out.append({"service": key, "values": values, "use_for_sending": sending})
    return out


@sensitive_variables("payload")
def collect(*, include_keys: bool, books: bool = True) -> tuple[dict, KeysLeftOut]:
    """The payload. ``books``: whether the books' structure goes in (the
    caller checks :func:`may_export_books`); without it ``books`` is None."""
    from core import security_level
    from ledger import services as ledger
    from ledger.books_config import BooksConfigError

    left_out = KeysLeftOut()
    payload = {
        "profile": _profile(),
        "letters": _letters(),
        "rules": _rules(),
        "features": _features(),
        "security_level": security_level.current(),
        "letter_templates": _letter_templates(),
        "welcome_letter": _welcome_letter(),
        "help_texts": _help_texts(),
        "keys": _keys(left_out) if include_keys else [],
    }
    payload["books"] = None
    if books:
        try:
            payload["books"] = ledger.books_config()
        except BooksConfigError as exc:
            raise ConfigTransferError(str(exc)) from exc
    return payload, left_out


# --- The file -------------------------------------------------------------------------------


def passphrase_problem(passphrase: str, again: str) -> str:
    """The recovery kit's rule (at least 16 characters or 5 words)."""
    from core.recovery_kit import passphrase_problem as kit_rule

    return kit_rule(passphrase, again)


@sensitive_variables("passphrase")
def _derive(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P).derive(
        passphrase.encode("utf-8")
    )


def _version_tuple(text: str) -> tuple[int, int, int] | None:
    match = re.fullmatch(r"(\d{1,4})\.(\d{1,4})\.(\d{1,4})", text or "")
    return tuple(int(p) for p in match.groups()) if match else None


def _header_line(header: dict) -> str:
    return json.dumps(header, sort_keys=True, separators=(",", ":"))


@sensitive_variables("passphrase", "payload", "plain", "key")
def seal(payload: dict, passphrase: str, *, keys_included: bool, fmt: int = FORMAT) -> str:
    salt, nonce = os.urandom(SALT_BYTES), os.urandom(NONCE_BYTES)
    header = {
        "app_version": settings.APP_RELEASE,
        "format": fmt,
        "kdf": KDF,
        "keys": bool(keys_included),
        "made": timezone.now().strftime("%Y-%m-%dT%H:%MZ"),
        "n": SCRYPT_N,
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "p": SCRYPT_P,
        "r": SCRYPT_R,
        "salt": base64.b64encode(salt).decode("ascii"),
    }
    head = f"{MAGIC}\n{_header_line(header)}"
    plain = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    key = _derive(passphrase, salt)
    body = base64.b64encode(AESGCM(key).encrypt(nonce, plain, head.encode("ascii"))).decode()
    lines = [body[i : i + 76] for i in range(0, len(body), 76)]
    return head + "\n" + "\n".join(lines) + "\n"


def _no_duplicates(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise ConfigTransferError(WRONG_FILE)
        out[k] = v
    return out


def _refuse_constant(_name):
    raise ConfigTransferError(WRONG_FILE)


def _loads(text: str):
    try:
        return json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_refuse_constant)
    except (ValueError, RecursionError) as exc:
        raise ConfigTransferError(WRONG_FILE) from exc


HEADER_KEYS = frozenset(
    {"app_version", "format", "kdf", "keys", "made", "n", "nonce", "p", "r", "salt"}
)


def read_header(raw: bytes) -> tuple[dict, str, bytes]:
    """The checked header, the authenticated text and the ciphertext; refuses
    a file of another shape, a newer format or a newer release before any
    key is derived."""
    if len(raw) > MAX_FILE_BYTES:
        raise ConfigTransferError(
            f"The file is too large to be a configuration file ({MAX_FILE_BYTES // 1024 // 1024} "
            "MB at most)."
        )
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ConfigTransferError(WRONG_FILE) from exc
    lines = text.replace("\r\n", "\n").split("\n")
    if len(lines) < 3 or lines[0] != MAGIC:
        raise ConfigTransferError(WRONG_FILE)
    header = _loads(lines[1])
    if not isinstance(header, dict) or set(header) != HEADER_KEYS:
        raise ConfigTransferError(WRONG_FILE)
    fmt = header["format"]
    if type(fmt) is not int:
        raise ConfigTransferError(WRONG_FILE)
    file_version = (
        _version_tuple(header["app_version"]) if isinstance(header["app_version"], str) else None
    )
    if file_version is None:
        raise ConfigTransferError(WRONG_FILE)
    ours = _version_tuple(settings.APP_RELEASE)
    if fmt > FORMAT or ours is None or file_version > ours:
        raise ConfigTransferError(
            f"This file was exported by a newer version of the portal ({header['app_version']}) "
            f"than this one ({settings.APP_RELEASE}). Update this portal first, then import it."
        )
    if fmt not in READABLE_FORMATS:
        # Format 1 (0.65) is read by the schema below (no books section).
        raise ConfigTransferError(
            "This file is in an older format this version cannot read. Export it again from a "
            "current portal."
        )
    if (
        header["kdf"] != KDF
        or header["n"] != SCRYPT_N
        or header["r"] != SCRYPT_R
        or header["p"] != SCRYPT_P
        or type(header["keys"]) is not bool
        or not isinstance(header["made"], str)
        or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", header["made"])
    ):
        raise ConfigTransferError(WRONG_FILE)
    try:
        salt = base64.b64decode(str(header["salt"]), validate=True)
        nonce = base64.b64decode(str(header["nonce"]), validate=True)
        body = base64.b64decode("".join(lines[2:]).strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ConfigTransferError(WRONG_FILE) from exc
    if len(salt) != SALT_BYTES or len(nonce) != NONCE_BYTES or len(body) < 17:
        raise ConfigTransferError(WRONG_FILE)
    return header, f"{lines[0]}\n{lines[1]}", body


@sensitive_variables("passphrase", "plain", "key")
def open_file(raw: bytes, passphrase: str) -> tuple[dict, dict]:
    """(header, payload) of a file, the payload checked against the schema."""
    header, head, body = read_header(raw)
    if not passphrase or len(passphrase) > MAX_PASSPHRASE:
        raise ConfigTransferError(WRONG_PASSPHRASE)
    salt = base64.b64decode(header["salt"])
    nonce = base64.b64decode(header["nonce"])
    key = _derive(passphrase, salt)
    try:
        plain = AESGCM(key).decrypt(nonce, body, head.encode("ascii"))
    except InvalidTag as exc:
        raise ConfigTransferError(WRONG_PASSPHRASE) from exc
    try:
        text = plain.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigTransferError(WRONG_FILE) from exc
    return header, validate(_loads(text), keys_expected=header["keys"], fmt=header["format"])


# --- The schema (format 2; format 1 has no books section) ---------------------------------


def _bad(where: str) -> ConfigTransferError:
    return ConfigTransferError(f"The file has something this portal does not accept ({where}).")


def _object(value, required: tuple[str, ...], where: str) -> dict:
    if not isinstance(value, dict) or set(value) != set(required):
        raise _bad(where)
    return value


def _text(value, where: str, max_length: int = _TEXT_MAX) -> str:
    if not isinstance(value, str) or len(value) > max_length or "\x00" in value:
        raise _bad(where)
    return value


def _list(value, where: str, limit: int = _LIST_MAX) -> list:
    if not isinstance(value, list) or len(value) > limit:
        raise _bad(where)
    return value


def _model_max(model, name: str) -> int:
    return model._meta.get_field(name).max_length or _TEXT_MAX


PAYLOAD_KEYS = (
    "profile",
    "letters",
    "rules",
    "features",
    "security_level",
    "letter_templates",
    "welcome_letter",
    "help_texts",
    "keys",
    "books",
)
# A format 1 file (0.65.x): the same sections without the books.
PAYLOAD_KEYS_V1 = tuple(k for k in PAYLOAD_KEYS if k != "books")


@sensitive_variables("data", "values", "entry")
def validate(data, *, keys_expected: bool = True, fmt: int = FORMAT) -> dict:
    """Check every field of a decoded payload (unknown keys refused), with
    the same rules the owning services apply. Returns the payload; a format
    1 payload comes back with ``books`` None (it has no books section)."""
    from community import help as helpdocs
    from community import privacy_policy, site_time
    from community.models import CommunityProfile
    from community.rules import REGISTRY, citation_problem, validate_value
    from core import credentials, features, security_level
    from ledger import services as ledger
    from ledger.books_config import BooksConfigError
    from ledger.models import LetterKind

    if fmt == 1:
        data = {**_object(data, PAYLOAD_KEYS_V1, "its sections"), "books": None}
    elif fmt == FORMAT:
        data = _object(data, PAYLOAD_KEYS, "its sections")
    else:
        raise _bad("its format")
    profile = _object(data["profile"], PROFILE_FIELDS, "community details")
    for name in PROFILE_FIELDS:
        if name == "fiscal_year_start_month":
            month = profile[name]
            if type(month) is not int or not 1 <= month <= 12:
                raise _bad("the fiscal year")
        else:
            _text(profile[name], "community details", _model_max(CommunityProfile, name))
    if profile["time_zone"] and not site_time.is_valid(profile["time_zone"]):
        raise _bad("the time zone")
    if not profile["legal_name"].strip():
        raise _bad("the community's legal name")
    letters = _object(data["letters"], LETTER_FIELDS, "letters")
    for name in LETTER_FIELDS:
        _text(letters[name], "letters", _model_max(CommunityProfile, name))
    seen = set()
    from community.rules import RETIRED, SILENT_GATES

    # An older export's retired rule (e.g. inspection.rain_station) is left
    # out, not refused (stand-in review SIR-504).
    if isinstance(data["rules"], list):
        data["rules"] = [
            e
            for e in data["rules"]
            if not (isinstance(e, dict) and str(e.get("key")) in set(RETIRED) - set(REGISTRY))
        ]
    gate_values = {
        e.get("key"): e.get("value")
        for e in (data["rules"] if isinstance(data["rules"], list) else [])
        if isinstance(e, dict) and isinstance(e.get("key"), str) and e.get("key") in SILENT_GATES
    }
    for entry in _list(data["rules"], "rules", len(REGISTRY)):
        entry = _object(entry, ("key", "value", "citation", "notes"), "a rule")
        key = entry["key"]
        if not isinstance(key, str) or key not in REGISTRY or key in NOT_EXPORTED_RULES:
            raise _bad("a rule this portal does not know")
        if key in seen:
            raise _bad("a rule given twice")
        seen.add(key)
        _text(entry["value"], "a rule's value", 200)
        _text(entry["citation"], "a rule's citation", 200)
        _text(entry["notes"], "a rule's notes")
        latest = LOWERED_LIMITS.get(key)
        if latest and re.fullmatch(r"[0-9]{1,12}", entry["value"]):
            # A day saved while a later one was allowed: the latest there is now.
            entry["value"] = str(min(int(entry["value"]), latest))
        try:
            value = validate_value(key, entry["value"])
        except ValueError as exc:
            raise _bad(f"the value of {REGISTRY[key].shown_label}") from exc
        silent = None
        for gate, (answer, group) in SILENT_GATES.items():
            if REGISTRY[key].group == group and gate in gate_values:
                silent = gate_values[gate] == answer
        if citation_problem(key, value, entry["citation"], silent=silent):
            raise _bad(f"the citation of {REGISTRY[key].shown_label}")
    feats = data["features"]
    if not isinstance(feats, dict) or len(feats) > len(features.BY_KEY):
        raise _bad("features")
    for key, on in feats.items():
        if key not in features.BY_KEY or type(on) is not bool:
            raise _bad("a feature this portal does not know")
    if data["security_level"] not in security_level.LEVELS:
        raise _bad("the security level")
    kinds = set()
    for entry in _list(data["letter_templates"], "letters", len(LetterKind.values)):
        entry = _object(entry, ("kind", "subject", "body", "certified"), "a letter")
        if entry["kind"] not in LetterKind.values or entry["kind"] in kinds:
            raise _bad("a letter this portal does not know")
        kinds.add(entry["kind"])
        _text(entry["subject"], "a letter's subject", 200)
        if not _text(entry["body"], "a letter's text").strip():
            raise _bad("a letter's text")
        if type(entry["certified"]) is not bool:
            raise _bad("a letter")
    from community import welcome_letter

    welcome = data["welcome_letter"]
    if welcome is not None:
        kinds = set()
        for entry in _welcome_entries(welcome):
            entry = _object(entry, ("kind", "subject", "body"), "the welcome letter")
            if entry["kind"] not in welcome_letter.KINDS or entry["kind"] in kinds:
                raise _bad("a welcome letter this portal does not know")
            kinds.add(entry["kind"])
            _text(entry["subject"], "the welcome letter", 200)
            if not _text(entry["body"], "the welcome letter").strip():
                raise _bad("the welcome letter")
    topics = set()
    # Each topic's longest text: a help page, or the public privacy policy.
    longest = dict.fromkeys(helpdocs.BY_SLUG, helpdocs.MAX_TEXT)
    longest[privacy_policy.TOPIC] = privacy_policy.MAX_TEXT
    for entry in _list(data["help_texts"], "help pages", len(longest)):
        entry = _object(entry, ("topic", "body"), "a help page")
        if entry["topic"] not in longest or entry["topic"] in topics:
            raise _bad("a help page this portal does not know")
        topics.add(entry["topic"])
        if not _text(entry["body"], "a help page", longest[entry["topic"]]).strip():
            raise _bad("a help page")
    services = set()
    entries = _list(data["keys"], "service keys", len(KEY_SERVICES))
    if entries and not keys_expected:
        raise _bad("service keys")
    for entry in entries:
        entry = _object(entry, ("service", "values", "use_for_sending"), "a service key")
        key = entry["service"]
        if key not in KEY_SERVICES or key in services:
            raise _bad("a service this portal does not take from a file")
        services.add(key)
        service = credentials.BY_KEY[key]
        values = entry["values"]
        allowed = {f.name: f for f in service.fields if f.kind != credentials.TEST_ONLY}
        if not isinstance(values, dict) or not values or set(values) - set(allowed):
            raise _bad(f"{service.label}")
        for name, value in values.items():
            fld = allowed[name]
            _text(value, service.label, fld.max_length)
            if fld.choices and value not in {c for c, _ in fld.choices}:
                raise _bad(service.label)
        if type(entry["use_for_sending"]) is not bool or (
            entry["use_for_sending"] and not service.method
        ):
            raise _bad(service.label)
    # Format 2 may leave the books out (an exporter who does not see them).
    if data["books"] is not None:
        try:
            ledger.books_config_check(data["books"])
        except BooksConfigError as exc:
            raise _bad(str(exc)) from exc
    return data


# --- Export ---------------------------------------------------------------------------------


def _audit(action, actor, request=None, outcome="success", **metadata):
    from audit.services import record_event

    record_event(action, actor=actor, request=request, outcome=outcome, metadata=metadata)


def _tell_board(subject: str, body: str) -> None:
    """The board's notice (as for a key change, D93): after commit, urgent."""
    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails

    link = settings.PORTAL_BASE_URL + reverse("settings_hub")

    def go():
        try:
            mail_board(
                board_emails(),
                subject=subject,
                body=f"{body}\n\n{link}",
                urgent=True,
                area="Settings",
            )
        except Exception as exc:  # the action stands; only the notice failed
            logger.warning("config_transfer.board_not_told", extra={"exc_type": type(exc).__name__})

    transaction.on_commit(go)


BOOKS_WORDS = " and the books' structure"


def _name(user) -> str:
    from core import setup_mode

    return setup_mode._name(user)


@sensitive_variables("passphrase", "payload")
def export(*, actor, passphrase: str, include_keys: bool, request=None) -> tuple[str, KeysLeftOut]:
    """The sealed file's text, and which keys were left out. One person
    (owner's decision), with a fresh second-factor check on the page."""
    from core import fresh_mfa

    policy.require(actor, EXPORT, request=request)
    fresh_mfa.require(request, error=ConfigTransferError)
    if include_keys and not may_include_keys(actor):
        raise ConfigTransferError("Only the sysadmin can include the service keys.")
    problem = passphrase_problem(passphrase, passphrase)
    if problem:
        raise ConfigTransferError(problem)
    books = may_export_books(actor)
    payload, left_out = collect(include_keys=include_keys, books=books)
    keys = bool(payload["keys"])
    text = seal(payload, passphrase, keys_included=keys)
    with transaction.atomic():
        _audit(
            "config.exported",
            actor,
            request,
            keys_included=keys,
            services=len(payload["keys"]),
            rules=len(payload["rules"]),
            books=books,
            accounts=len(payload["books"]["accounts"]) if books else 0,
            bank_accounts=len(payload["books"]["bank_accounts"]) if books else 0,
        )
        _tell_board(
            "The community's configuration was exported",
            f"{_name(actor)} exported the community's configuration (its settings, "
            f"rules, wording{BOOKS_WORDS if books else ''}) on "
            f"{timezone.localtime():%B %-d, %Y at %-I:%M %p}, "
            + (
                f"with the keys of {len(payload['keys'])} service"
                f"{'s' if len(payload['keys']) != 1 else ''} (locked in the file). "
                if keys
                else "without any service keys. "
            )
            + "The file is locked with a passphrase and holds no logins, homes, owners, "
            "balances, records or bank connections"
            + (
                "; its coding rules keep the words they look for on bank lines, which can "
                "include a payer's or vendor's name. "
                if books
                else ". "
            )
            + "Nothing to do if you expected this; if not, tell the other board members.",
        )
    return text, left_out


def filename() -> str:
    from core.site_name import short_name

    stem = re.sub(r"[^a-z0-9]+", "-", short_name().lower()).strip("-") or "community"
    return f"{stem}-{timezone.localdate():%Y-%m-%d}{FILE_SUFFIX}"


# --- Import ---------------------------------------------------------------------------------


@dataclass
class ImportResult:
    rules: int = 0
    features: int = 0
    waiting: int = 0  # changes that wait for a second board member or a notice
    keys: list[str] = field(default_factory=list)  # service labels saved
    keys_skipped: list[str] = field(default_factory=list)  # labels, with why on the page
    # Not saved: the provider test failed or could not run here (SEC-001).
    keys_failed: list[str] = field(default_factory=list)
    security_level: str = ""
    auto_post_note: str = ""  # what a first charge date turned on or off
    # The books' structure (format 2; all zero for a format 1 file).
    books: bool = False
    accounts: int = 0  # chart accounts added or changed
    categories: int = 0  # books categories added or changed
    bank_accounts: int = 0
    coding_rules: int = 0
    accounts_retired: int = 0  # standard accounts the file doesn't have
    accounts_left_in_use: int = 0


def _refuse(actor, request, reason: str, words: str):
    _audit("config.import_refused", actor, request, "denied", reason=reason)
    raise ConfigTransferError(words)


_SERVICE_ERRORS: tuple = ()


def _service_errors() -> tuple:
    from community.help import HelpError
    from community.privacy_policy import PolicyError
    from community.services import CommunityError
    from community.welcome_letter import WelcomeLetterError
    from core.credentials import CredentialError
    from core.security_level import SecurityLevelError
    from ledger.books_config import BooksConfigError
    from ledger.services import LedgerError

    return (
        BooksConfigError,
        CommunityError,
        HelpError,
        PolicyError,
        WelcomeLetterError,
        LedgerError,
        SecurityLevelError,
        CredentialError,
    )


class _NotBlank(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("not blank")
        self.problems = problems


def _not_blank_words(problems: list[str]) -> str:
    return "A configuration can only be imported into a new, empty portal: " + " ".join(problems)


def _books_not_blank_words(problems: list[str]) -> str:
    return (
        "This file carries the books' structure, which can only be imported into a new, empty "
        "portal whose books are untouched: "
        + " ".join(problems)
        + " A file without the books (exported before version 0.66, or by a login that does "
        "not see the books) can still be imported."
    )


def _lock_import() -> None:
    """The import's own transaction lock (advisory, until commit): one
    singleton key, so two imports never run side by side (BUG-003)."""
    from audit.models import AuditEvent
    from core import locks

    locks.lock(AuditEvent, "config.import")


@sensitive_variables("passphrase", "payload", "values", "entry")
def import_file(*, actor, raw: bytes, passphrase: str, request=None) -> ImportResult:
    """Put a file's configuration into this blank install, through the
    owning services, in one transaction. Refused (and audited) otherwise."""
    from core import fresh_mfa

    policy.require(actor, IMPORT, request=request)
    fresh_mfa.require(request, error=ConfigTransferError)
    # The books' part waits until the file says whether it carries books
    # (BUG-004): a file without them leaves the books here as they are.
    if blank_problems(books=False):
        _refuse(actor, request, "not_blank", _not_blank_words(blank_problems(books=False)))
    try:
        header, payload = open_file(raw, passphrase)
    except ConfigTransferError as exc:
        reason = (
            "passphrase"
            if str(exc) == WRONG_PASSPHRASE
            else "version"
            if "version" in str(exc) or "format" in str(exc)
            else "shape"
        )
        _audit("config.import_refused", actor, request, "denied", reason=reason)
        raise
    with_books = payload["books"] is not None
    if with_books and books_problems():
        _refuse(actor, request, "not_blank", _books_not_blank_words(books_problems()))
    errors = _service_errors()
    try:
        with transaction.atomic():
            # One import at a time (BUG-003): a second waits here until the
            # first commits, then finds the install no longer blank. The check
            # runs again under the lock, before anything is written.
            _lock_import()
            late = blank_problems(books=with_books)
            if late:
                raise _NotBlank(late)
            result = _apply(payload, actor=actor, request=request)
            _audit(
                "config.imported",
                actor,
                request,
                file_version=header["app_version"],
                file_format=header["format"],
                rules=result.rules,
                features=result.features,
                waiting=result.waiting,
                keys=len(result.keys),
                keys_skipped=len(result.keys_skipped),
                keys_failed=len(result.keys_failed),
                books=result.books,
                accounts=result.accounts,
                categories=result.categories,
                bank_accounts=result.bank_accounts,
                coding_rules=result.coding_rules,
            )
            _tell_board(
                "A configuration was imported",
                f"{_name(actor)} started the community's setup from a configuration exported "
                f"from another site (version {header['app_version']}) on "
                f"{timezone.localtime():%B %-d, %Y at %-I:%M %p}: the community's details, "
                f"{result.rules} rule{'s' if result.rules != 1 else ''}, the features, the "
                "security level and the wording of letters and help pages"
                + (
                    ", the chart of accounts, books categories and coding rules, and "
                    f"{result.bank_accounts} bank "
                    f"account{'s' if result.bank_accounts != 1 else ''} "
                    "(without any bank connection)"
                    if result.books
                    else ""
                )
                + (
                    f", and the keys of {', '.join(result.keys)}"
                    if result.keys
                    else ", without service keys"
                )
                + ". Each setup step is now reviewed in the Setup guide. Nothing to do if you "
                "expected this; if not, tell the other board members.",
            )
    except _NotBlank as exc:
        _refuse(actor, request, "not_blank", _not_blank_words(exc.problems))
    except (*errors, PermissionDenied, PermissionError) as exc:
        _audit("config.import_refused", actor, request, "denied", reason="service")
        words = str(exc) if isinstance(exc, errors) else "You may not change one of these settings."
        raise ConfigTransferError(f"Nothing was imported: {words}") from exc
    return result


@sensitive_variables("values")
def _test_key(service_key: str, values: dict, *, actor, request):
    """The provider test Keys and connections runs on a typed key, on the
    imported values (it also covers choosing the email sending method:
    the method is tested with these settings). Audited like a test there
    (service, outcome and code only). A key whose test needs the worker
    (a secret web can't open) counts as not tested."""
    from audit.services import record_event
    from core import credential_checks

    if credential_checks.needs_worker(service_key, values):
        result = credential_checks.failed("not_tested", "It can't be tested here.")
    else:
        result = credential_checks.run_for_person(service_key, values)
    record_event(
        "system.credential_tested",
        actor=actor,
        request=request,
        outcome="success" if result.ok else "failure",
        metadata={"service": service_key, "ok": result.ok, "code": result.code},
    )
    return result


@sensitive_variables("payload", "values", "entry")
def _apply(payload: dict, *, actor, request) -> ImportResult:
    from community import help as helpdocs
    from community import privacy_policy, setup, welcome_letter
    from community import services as community
    from core import credentials, features, security_level
    from ledger import services as ledger

    result = ImportResult()
    setup.ensure_run(actor=actor, request=request)
    community.update_profile(**payload["profile"], actor=actor, request=request)
    letters = payload["letters"]
    if any(v.strip() for v in letters.values()):
        community.update_letter_settings(actor=actor, request=request, **letters)
    for entry in payload["rules"]:
        row = community.set_rule(
            key=entry["key"],
            value=entry["value"],
            citation=entry["citation"],
            notes=entry["notes"],
            actor=actor,
            request=request,
        )
        result.rules += 1
        if row.__class__.__name__ != "GoverningRule":
            result.waiting += 1  # a loosening waiting for the board (core.rule_guard)
        result.auto_post_note = getattr(row, "auto_post_note", "") or result.auto_post_note
    states = features.states(request)
    for key, on in sorted(payload["features"].items()):
        if states.get(key, features.BY_KEY[key].default) != on:
            if features.set_feature(key, on, actor=actor, request=request) is not None:
                result.waiting += 1  # a second board member agrees first (D-ASSISTANT)
            else:
                result.features += 1
    level = payload["security_level"]
    if level != security_level.current():
        outcome, _row = security_level.change(level=level, actor=actor, request=request)
        if outcome == "proposed" and security_level.current() != level:
            result.waiting += 1
    result.security_level = security_level.label(level)
    for entry in payload["letter_templates"]:
        ledger.save_letter_template(
            entry["kind"],
            subject=entry["subject"],
            body=entry["body"],
            certified=entry["certified"],
            actor=actor,
            request=request,
        )
    if payload["welcome_letter"] is not None:
        for entry in _welcome_entries(payload["welcome_letter"]):
            welcome_letter.save(**entry, actor=actor, request=request)
    for entry in payload["help_texts"]:
        if entry["topic"] == privacy_policy.TOPIC:
            if entry["body"].strip() == privacy_policy.STANDARD.strip():
                continue  # what a new portal shows already
            privacy_policy.save(entry["body"], actor=actor, request=request)
        else:
            helpdocs.save_text(entry["topic"], entry["body"], actor=actor, request=request)
    if payload["books"] is not None:
        books = ledger.import_books_config(payload["books"], actor=actor, request=request)
        result.books = True
        result.accounts = books.accounts
        result.categories = books.categories
        result.bank_accounts = books.bank_accounts
        result.coding_rules = books.coding_rules
        result.accounts_retired = books.retired
        result.accounts_left_in_use = books.left_in_use
    entries = payload["keys"]
    if entries and not may_include_keys(actor):
        result.keys_skipped = [credentials.BY_KEY[e["service"]].label for e in entries]
        entries = []
    for entry in entries:
        service = credentials.BY_KEY[entry["service"]]
        if credentials.removable_names(service.key):
            result.keys_skipped.append(service.label)  # the one saved here is kept
            continue
        values = dict(entry["values"])
        if service.method and not entry["use_for_sending"]:
            # The email services share one sender: that of a service saved for later never
            # replaces the one this portal already sends with (#551).
            if credentials.method_configured(credentials.sending_method()):
                values.pop(SENDER, None)
            if not values:
                result.keys_skipped.append(service.label)
                continue
        test = _test_key(service.key, values, actor=actor, request=request)
        if not test.ok:
            result.keys_failed.append(service.label)  # entered by hand, tested there
            continue
        change = credentials.save(
            actor,
            service.key,
            values,
            test=test,
            use_for_sending=entry["use_for_sending"],
            request=request,
        )
        result.keys.append(service.label)
        if change.approvals_needed or change.wait_hours:
            result.waiting += 1
    return result
