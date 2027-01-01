"""Keys and connections (decision D93): third-party service keys and settings
entered in the browser, stored encrypted, read through one accessor.

* ``get(name)`` is the only way the portal reads these settings: the value a
  sysadmin saved on System status -> Keys and connections when there is one,
  else the server's environment (``.env`` through Django settings), so an
  install set up with the server scripts keeps working and they stay a
  fallback. Web reads a worker-only secret as empty and asks ``is_set``.
* Storage is append-only (``CredentialChange`` / ``CredentialValue`` /
  ``CredentialDecision`` / ``CredentialReseal``, model + trigger + grants).
  Each value is sealed (AES-256-GCM, keys derived with HKDF-SHA256, their own
  salt and labels) for the background worker, whose root key
  ``CREDENTIALS_KEK`` lives only in the server's ``.env`` (created there
  automatically) and in the worker, never in web, the database, the backups
  or DJANGO_SECRET_KEY. Web seals to the worker's public key and keeps its
  own copy, under the narrower ``CREDENTIALS_WEB_KEK``, of only the values it
  needs while answering a request (D-KEYS, the key section below). The
  associated data binds a value to its name and change, so a sealed value
  cannot be moved to another setting.
* Write-only: no page, log, audit entry, email, export or error report ever
  carries a value. The page shows Set / Not set, the last four characters of a
  secret (after a fresh passkey or authenticator check), who saved it and when,
  and the last test.
* Fails closed: a value that cannot be opened (the KEK is missing or is not
  the one it was sealed with) reads as empty, never as the older ``.env``
  value, and the page says why.
* Changes take effect without a restart: each process keeps what it read for
  ``CREDENTIALS_CACHE_SECONDS`` (15 s) and forgets it at once on its own saves.
* Stripe and SimpleFIN changes (every bank connection's, D148) wait for a
  board member other than the person who entered them (48 hours), and their
  provider account is pinned: a key for a
  different account is refused, and moving the pin needs two board members
  plus a 72-hour wait, with the board told at every step.
"""

from __future__ import annotations

import base64
import contextlib
import datetime
import hashlib
import hmac
import logging
import os
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

logger = logging.getLogger(__name__)

FORMAT = b"SC1\x00"
NONCE_BYTES = 12
MIN_KEK_LENGTH = 32
_SALT = b"oak-creek-portal service credentials"
_INFO = b"oak-creek-portal service credentials aes-256-gcm v1"

APPROVAL_HOURS = 48  # a Stripe or SimpleFIN change waits this long for a board member
PIN_CHANGE_APPROVALS = 2  # the default of its approval rule (D181)
PIN_CHANGE_WAIT_HOURS = 72  # the default of its approval rule (D181)
# Approval rules (D181, core.approval_rules).
PIN_RULE = "keys.pin_move"
STRIPE_RULE = "keys.stripe_change"
BANK_RULE = "keys.bank_connection"
SERVICE_RULE = "keys.service_change"


def pin_wait_hours() -> int:
    """The wait before a pin move takes effect (its approval rule, D181)."""
    from core import approval_rules

    return approval_rules.wait_hours(PIN_RULE)


def pin_approvals() -> int:
    """Board members who approve a pin move (its approval rule, D181)."""
    from core import approval_rules

    if not approval_rules.needs_second(PIN_RULE):
        return 0
    return approval_rules.approvals_needed(PIN_RULE)


def pin_words() -> str:
    """ "two board members and a 72-hour wait", as the rule stands."""
    n = pin_approvals()
    who = {0: "no other board member", 1: "a second board member"}.get(n, f"{n} board members")
    hours = pin_wait_hours()
    return who + (f" and a {hours}-hour wait" if hours else "")


def change_rule_words(service) -> str:
    """What a change of ``service``'s keys needs, from its approval rule
    (D181): the wording fix of the inventory (every service that waits for
    the board follows "Change other service keys", not only email and AI)."""
    from core import approval_rules

    rule = rule_for(service)
    if approval_rules.needs_second(rule):
        n = approval_rules.approvals_needed(rule)
        who = "a board member who did not enter it" if n == 1 else f"{n} board members, not "
        if n > 1:
            who += "the one who entered it,"
        return (
            f"{who} approves the change (removing the values here too) within "
            f"{APPROVAL_HOURS} hours"
        )
    hours = approval_rules.wait_hours(rule)
    if hours:
        return (
            f"the change takes effect after a {hours}-hour notice to the board, and any board "
            "member may refuse it"
        )
    return "the change takes effect at once, and the board is told"


def rule_for(service, *, pin_change: bool = False) -> str:
    """The approval rule a change of ``service`` follows."""
    if pin_change:
        return PIN_RULE
    if service.key == "stripe":
        return STRIPE_RULE
    if service.pinned:
        return BANK_RULE
    return SERVICE_RULE


PIN_CHANGE_EXPIRY_DAYS = 7
SAVES_PER_HOUR = 10  # per sysadmin (tests count separately, TESTS_PER_HOUR)
TESTS_PER_HOUR = 30

TEXT, SECRET, CHOICE, BOOL, INT, FILE, GENERATED, LIST, TEST_ONLY = (
    "text",
    "secret",
    "choice",
    "bool",
    "int",
    "file",
    "generated",
    "list",
    # Typed for the test only (a phone number to text), never saved (D136).
    "test_only",
)
SECRET_KINDS = frozenset({SECRET, FILE, GENERATED, LIST})


class CredentialError(Exception):
    """A save, test or decision was refused; the message is safe to show."""


@dataclass(frozen=True)
class Field:
    name: str  # the environment variable it replaces
    label: str
    kind: str = TEXT
    help: str = ""
    choices: tuple[tuple[str, str], ...] = ()
    required: bool = True
    max_length: int = 200

    @property
    def secret(self) -> bool:
        return self.kind in SECRET_KINDS


@dataclass(frozen=True)
class Service:
    key: str
    label: str
    summary: str
    fields: tuple[Field, ...]
    # Set alongside every save (e.g. EMAIL_PROVIDER=smtp2go).
    implied: dict = field(default_factory=dict)
    # A board member who did not make the change approves it (D93): Stripe and
    # SimpleFIN; email and Gemini too since review EXP-001 (0.44.0), because the
    # relay carries every sign-in link and invitation.
    approval: bool = False
    pinned: str = ""  # what the pin is ("Stripe account", "SimpleFIN bank login")
    feature: str = ""  # the optional feature that uses it, if any
    generated: bool = False  # made in the portal, nothing typed (vendor key)
    # Where the secrets go (host, port, user, region): when one of these
    # changes, the service's secrets must be typed again, so a saved secret is
    # never sent to a new endpoint (review SEC-001, 0.44.0).
    endpoint: tuple[str, ...] = ()
    # The email sending method this service provides (EMAIL_PROVIDER value),
    # for the two email services; the method is chosen explicitly ("Use this
    # for sending", 0.48.0), never as a side effect of saving keys.
    method: str = ""
    # The test must pass: no "save anyway" (the off-site read-only key, D137:
    # a key that can write is refused, whatever the person ticks).
    must_pass: bool = False
    # Its values are not secrets and may be named in the audit and the board's
    # notice, old and new (the AI model id, 0.52.0).
    audit_values: bool = False

    def field(self, name: str) -> Field:
        return next(f for f in self.fields if f.name == name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(f.name for f in self.fields if f.kind != TEST_ONLY) + tuple(self.implied)


SECURITY_CHOICES = (("tls", "STARTTLS (port 587)"), ("ssl", "TLS from the start (port 465)"))
METHOD_SMTP, METHOD_SMTP2GO, METHOD_SES = "smtp", "smtp2go", "ses"
METHOD_CHOICES = (
    (METHOD_SMTP, "SMTP relay (an SMTP server)"),
    (METHOD_SMTP2GO, "SMTP2Go API"),
    (METHOD_SES, "Amazon SES API"),
)
# The one-line comparison of the two email APIs (0.87.0), shown on Keys and
# connections and the set-up wizard. No prices: the providers change them.
EMAIL_API_COMPARISON = (
    "SMTP2Go and Amazon SES both send the portal's email over an HTTP API and report delivery "
    "and bounces back, so no bounce mailbox is needed; choose one. SMTP2Go is quick to set "
    "up; Amazon SES takes more set-up in AWS (a verified domain, production access, a queue "
    "for the reports) and suits higher volumes (compare their current pricing on their own "
    "sites). With Amazon SES chosen, a saved SMTP2Go key makes SMTP2Go the backup: it sends "
    "what Amazon SES cannot."
)

SERVICES: tuple[Service, ...] = (
    Service(
        "smtp2go",
        "Email through SMTP2Go",
        "The relay's HTTP API sends the portal's email and reports delivery and bounces.",
        (
            Field(
                "SMTP2GO_API_KEY",
                "SMTP2Go API key",
                SECRET,
                "Sending -> API Keys in SMTP2Go, with Emails, Activity and Statistics only. "
                "Starts with api-.",
                max_length=80,
            ),
            Field(
                "SMTP2GO_REGION",
                "Region",
                CHOICE,
                "The API host your account uses.",
                choices=(("global", "Global"), ("us", "US"), ("eu", "EU"), ("au", "Australia")),
            ),
            Field(
                "DEFAULT_FROM_EMAIL",
                "Sender",
                TEXT,
                'Name and address on the verified domain, e.g. "Oak Creek Farms HOA '
                '<portal@example.org>".',
            ),
        ),
        approval=True,
        endpoint=("SMTP2GO_REGION",),
        method=METHOD_SMTP2GO,
    ),
    # Amazon SES (owner 2026-12-08, 0.87.0): the alternative to SMTP2Go
    # (comms/ses.py). The key change follows the email row of the approval
    # rules, as SMTP2Go's does; the region, key ID and queue are where the
    # secret goes, so changing one asks for the secret again.
    Service(
        "ses",
        "Email through Amazon SES",
        "SES's API sends the portal's email; delivery and bounce reports come back through "
        "an SQS queue the portal reads.",
        (
            Field(
                "SES_REGION",
                "Region",
                TEXT,
                "The AWS region where SES and the queue are, e.g. us-east-1.",
                max_length=20,
            ),
            Field(
                "SES_ACCESS_KEY_ID",
                "Access key ID",
                TEXT,
                "The IAM user's access key ID (AKIA...), for the least-privilege policy in the "
                "Setup guide.",
                max_length=20,
            ),
            Field(
                "SES_SECRET_ACCESS_KEY",
                "Secret access key",
                SECRET,
                "Shown once by AWS when the access key is made.",
                max_length=40,
            ),
            Field(
                "SES_CONFIGURATION_SET",
                "Configuration set",
                TEXT,
                "The SES configuration set that publishes delivery events to the SNS topic.",
                max_length=64,
            ),
            Field(
                "SES_QUEUE_URL",
                "Report queue URL",
                TEXT,
                "The SQS queue subscribed to that topic: https://sqs.<region>.amazonaws.com/"
                "<account>/<queue>.",
                max_length=200,
            ),
            Field(
                "DEFAULT_FROM_EMAIL",
                "Sender",
                TEXT,
                'Name and address on the domain verified in SES, e.g. "Oak Creek Farms '
                'HOA <portal@example.org>".',
            ),
        ),
        approval=True,
        endpoint=("SES_REGION", "SES_ACCESS_KEY_ID", "SES_QUEUE_URL"),
        method=METHOD_SES,
    ),
    Service(
        "smtp",
        "Email through an SMTP server",
        "Any mail server with a login (also SMTP2Go's SMTP relay).",
        (
            Field("EMAIL_HOST", "Server", TEXT, "e.g. smtp.example.org", max_length=253),
            Field("EMAIL_PORT", "Port", INT, "587 with STARTTLS, 465 with TLS, or 2525; never 25."),
            Field("EMAIL_HOST_USER", "User name", TEXT, max_length=200),
            Field("EMAIL_HOST_PASSWORD", "Password", SECRET, max_length=200),
            Field("EMAIL_SECURITY", "Encryption", CHOICE, choices=SECURITY_CHOICES),
            Field("DEFAULT_FROM_EMAIL", "Sender", TEXT, 'e.g. "Oak Creek Farms HOA <portal@...>"'),
        ),
        approval=True,
        endpoint=("EMAIL_HOST", "EMAIL_PORT", "EMAIL_HOST_USER"),
        method=METHOD_SMTP,
    ),
    Service(
        "stripe",
        "Online payments (Stripe)",
        "A restricted key (rk_...) with the rights in the runbook; never a full secret key.",
        (
            Field(
                "STRIPE_SECRET_KEY",
                "Stripe restricted key",
                SECRET,
                "rk_test_... on the POC, rk_live_... in production. A live key takes no payment "
                "until Allow live payments is on.",
                max_length=255,
            ),
        ),
        implied={"PAYMENTS_PROVIDER": "stripe"},
        approval=True,
        pinned="Stripe account",
        feature="online_payments",
    ),
    # SimpleFIN Bridge (D123, replacing Teller): the sysadmin pastes a
    # Setup Token; the portal claims it once on save (credential_checks.
    # PREPARE_SAVE) and seals only the Access URL it gets back. The pin is
    # the bank login (0.48.0 review EXP-004): the bridge host and a
    # fingerprint of the accounts the Access URL lists
    # (simplefin.login_ref), not the per-token user name (a new token always
    # has a new one). Reconnecting the same login stays a one-approval
    # change; another login (another SimpleFIN account, or one with other
    # bank accounts) is a pin change: two board members and the wait.
    Service(
        "simplefin",
        "Bank feed (SimpleFIN Bridge)",
        "A Setup Token from SimpleFIN Bridge. It works once: the portal claims it when you "
        "save and keeps only the access it returns, encrypted and never shown.",
        (
            Field(
                "SIMPLEFIN_ACCESS_URL",
                "Setup Token",
                SECRET,
                "SimpleFIN Bridge -> My account -> New connection -> Setup Token.",
                max_length=2000,
            ),
        ),
        approval=True,
        pinned="SimpleFIN bank login",
        feature="bank_feeds",
    ),
    Service(
        "usps",
        "USPS tracking",
        "The association's Business Customer Gateway login with IV-MTR access.",
        (
            Field(
                "USPS_IV_ENVIRONMENT",
                "Environment",
                CHOICE,
                choices=(("cat", "USPS test environment (CAT)"), ("production", "Production")),
            ),
            Field("USPS_IV_USERNAME", "BCG user name", TEXT, max_length=100),
            Field("USPS_IV_PASSWORD", "BCG password", SECRET, max_length=200),
        ),
        feature="usps_tracking",
        endpoint=("USPS_IV_ENVIRONMENT", "USPS_IV_USERNAME"),
    ),
    # The print-and-mail service (D155): mails paper letters for the
    # association. A test key (test_sk_...) mails nothing. A board member who
    # did not make the change approves it, as for email: the service receives
    # owners' names and postal addresses.
    Service(
        "postgrid",
        "Print and mail service (PostGrid)",
        "Mails the portal's paper letters, regular or certified. A test key mails nothing.",
        (
            Field(
                "POSTGRID_API_KEY",
                "PostGrid API key",
                SECRET,
                "PostGrid dashboard -> Settings -> API keys. test_sk_... mails nothing; "
                "live_sk_... mails real letters.",
                max_length=130,
            ),
        ),
        approval=True,
        feature="print_mail_service",
    ),
    # The second print-and-mail service (owner 2026-11-30): the board picks
    # PostGrid or DocuPost (Community settings, Print and mail service).
    # DocuPost quotes each send and charges a prepaid balance; its Sandbox
    # Mode (set in DocuPost) mails nothing. Approved by a second board member,
    # as for PostGrid: the service receives owners' names and postal addresses.
    Service(
        "docupost",
        "Print and mail service (DocuPost)",
        "Mails the portal's paper letters, regular or certified, from DocuPost's prepaid "
        "balance. Sandbox Mode (set in DocuPost) mails nothing.",
        (
            Field(
                "DOCUPOST_API_TOKEN",
                "DocuPost API token",
                SECRET,
                "DocuPost: Account Settings -> API -> API token. Turn on Sandbox Mode there while "
                "testing: nothing is printed or billed.",
                max_length=200,
            ),
        ),
        approval=True,
        feature="print_mail_service",
    ),
    # The third print-and-mail service (0.60.0): Click2Mail signs in with the
    # account's user name and password (HTTP Basic). Staging is a separate
    # Click2Mail site that never mails; production mails real letters and is
    # refused on a test system. Approved by a second board member, as for
    # PostGrid: the service receives owners' names and postal addresses.
    Service(
        "click2mail",
        "Print and mail service (Click2Mail)",
        "Mails the portal's paper letters, regular or certified. Its staging site mails nothing.",
        (
            Field(
                "CLICK2MAIL_ENVIRONMENT",
                "Click2Mail site",
                CHOICE,
                "Staging is a separate Click2Mail account that never prints or mails; choose "
                "production only when the board is ready to mail real letters.",
                choices=(
                    ("staging", "Staging (mails nothing)"),
                    ("production", "Production (mails real letters)"),
                ),
            ),
            Field(
                "CLICK2MAIL_USERNAME",
                "Click2Mail user name",
                TEXT,
                "The user name you sign in to Click2Mail with (staging and production have "
                "separate accounts).",
                max_length=100,
            ),
            Field(
                "CLICK2MAIL_PASSWORD",
                "Click2Mail password",
                SECRET,
                "The password of that Click2Mail account.",
                max_length=200,
            ),
        ),
        approval=True,
        feature="print_mail_service",
        endpoint=("CLICK2MAIL_ENVIRONMENT", "CLICK2MAIL_USERNAME"),
    ),
    Service(
        "bounce",
        "Bounce mailbox (IMAP)",
        "Only for plain SMTP: with SMTP2Go or Amazon SES, bounces come from their reports.",
        (
            Field("BOUNCE_IMAP_HOST", "IMAP server", TEXT, "IMAP over TLS.", max_length=253),
            Field("BOUNCE_IMAP_PORT", "Port", INT, "Usually 993."),
            Field("BOUNCE_IMAP_USER", "User name", TEXT),
            Field("BOUNCE_IMAP_PASSWORD", "Password or app password", SECRET),
            Field("BOUNCE_IMAP_FOLDER", "Folder", TEXT, "Usually INBOX.", max_length=100),
        ),
        feature="bounce_tracking",
        endpoint=("BOUNCE_IMAP_HOST", "BOUNCE_IMAP_PORT", "BOUNCE_IMAP_USER"),
    ),
    # The association inbox (0.70.0, docs/claude/inbox.md): the board's own
    # mailbox, read every 2 minutes over IMAP over TLS (port 993 only). Its
    # first connection is one sysadmin's with a passing test and a fresh check,
    # the board told (D171, ``inbox_step``); every later change follows the
    # email-key rule (D111): a second board member at High, a 24-hour notice
    # any board member can refuse at Medium and Low, because a mailbox login
    # carries owners' mail.
    Service(
        "inbox",
        "Association inbox",
        "The association's own mailbox: replies to portal emails land on their item and "
        "everything else waits in the Inbox. Read over TLS on port 993; nothing is ever deleted "
        "from it. The test signs in and sends one email to a fresh reply address and to each "
        "topic address, and the Association inbox check shows whether they arrived.",
        (
            Field("INBOX_IMAP_HOST", "IMAP server", TEXT, "IMAP over TLS.", max_length=253),
            Field("INBOX_IMAP_PORT", "Port", INT, "993 (IMAP over TLS) only."),
            Field("INBOX_IMAP_USER", "User name", TEXT, max_length=200),
            Field("INBOX_IMAP_PASSWORD", "Password or app password", SECRET, max_length=200),
            Field("INBOX_IMAP_FOLDER", "Folder to read", TEXT, "Usually INBOX.", max_length=100),
            Field(
                "INBOX_REPLY_ADDRESS",
                "Reply address",
                TEXT,
                "e.g. board@your-domain. Reply codes are added after a +.",
                max_length=254,
            ),
            Field(
                "INBOX_AUTHSERV_ID",
                "Mail server's name in Authentication-Results",
                TEXT,
                (
                    "Optional. Blank: Gmail and Google Workspace (imap.gmail.com) use "
                    "mx.google.com; Microsoft 365 (outlook.office365.com) is recognized by "
                    "its own marks; any other provider uses the IMAP server's domain. If the "
                    "connection test's email comes back Not checked, enter the name your "
                    "provider writes first in Authentication-Results."
                ),
                required=False,
                max_length=253,
            ),
        ),
        approval=True,
        feature="inbox",
        endpoint=("INBOX_IMAP_HOST", "INBOX_IMAP_PORT", "INBOX_IMAP_USER"),
    ),
    Service(
        "ai",
        "Reading documents (Gemini)",
        "Reads scanned neighbor sign-off forms and PDF bank statements; a person confirms "
        "what it reads.",
        (Field("GEMINI_API_KEY", "Gemini API key", SECRET, max_length=200),),
        approval=True,
    ),
    # The AI model on its own (0.52.0, owner): not a secret, so changing it
    # never means typing the key again. Tested with the saved key before it is
    # saved (the test must pass: a model the provider does not know is
    # refused), audited with the old and new model ids, the board told, and
    # the same board rule as the Gemini key (D111: a second board member at
    # High, a 24-hour notice at Medium and Low).
    Service(
        "ai_model",
        "AI model (Gemini)",
        "Which Gemini model reads documents and drafts the Annual Board Letter. Not a secret: "
        "a change keeps the saved key and is tested with it before it is saved.",
        (
            Field(
                "GEMINI_MODEL",
                "Model",
                TEXT,
                "A Gemini model id such as gemini-flash-lite-latest: letters, digits, dots, "
                "dashes and underscores, at most 64 characters.",
                max_length=64,
            ),
        ),
        approval=True,
        must_pass=True,
        audit_values=True,
    ),
    Service(
        "vendor_key",
        "Vendor document key",
        "Encrypts vendors' W-9s and insurance certificates. Made here: nothing to type.",
        (
            Field("VENDOR_DOCUMENT_KEY", "Current key", GENERATED),
            Field(
                "VENDOR_DOCUMENT_KEY_FALLBACKS",
                "Older keys (still open old files)",
                LIST,
                required=False,
            ),
        ),
        feature="vendor_onboarding",
        generated=True,
    ),
    # Electronic signatures (D121): the certificate that seals signed PDFs.
    # Made here (self-signed) or taken from a CA-issued PKCS#12 file; the key
    # is never typed or shown. A board member who did not make the change
    # approves it, as for email and Gemini.
    Service(
        "esign_seal",
        "Document seal certificate",
        "Seals every signed PDF so PDF readers show it has not changed. Made here as a "
        "self-signed certificate, or a CA-issued one uploaded as a PKCS#12 file.",
        (
            Field("ESIGN_SEAL_CERTIFICATE", "Certificate", GENERATED),
            Field("ESIGN_SEAL_KEY", "Private key", GENERATED),
            Field("ESIGN_SEAL_CHAIN", "Issuer certificates", LIST, required=False),
        ),
        approval=True,
        feature="esign",
        generated=True,
    ),
    # --- D136: the rest of the server set-up, in the browser ---------------------------
    Service(
        "offsite_backup",
        "Off-site backups (bucket with object lock)",
        "Where the nightly encrypted backups are copied: a bucket that refuses to delete "
        "them for the lock period. Not the bucket that holds the portal's files. Keep these "
        "keys in the password manager too: a new server needs them to restore.",
        (
            Field(
                "BACKUP_S3_ENDPOINT_URL",
                "Endpoint",
                TEXT,
                "https://<account id>.r2.cloudflarestorage.com for Cloudflare R2, or the "
                "provider's S3 endpoint (https only).",
                max_length=253,
            ),
            Field("BACKUP_S3_BUCKET", "Bucket", TEXT, "e.g. oak-creek-backups", max_length=63),
            Field("BACKUP_S3_REGION", "Region", TEXT, "auto for R2.", required=False),
            Field("BACKUP_S3_ACCESS_KEY_ID", "Access key ID", TEXT, max_length=128),
            Field("BACKUP_S3_SECRET_ACCESS_KEY", "Secret access key", SECRET, max_length=128),
        ),
        # Pointing the backups elsewhere, or switching them off, is a change the
        # board must see before it applies (D136).
        approval=True,
        endpoint=("BACKUP_S3_ENDPOINT_URL", "BACKUP_S3_BUCKET", "BACKUP_S3_ACCESS_KEY_ID"),
    ),
    # D137: the off-site bucket's read-only key, for the recovery kit and
    # the quarterly disaster recovery test. Never the write key above.
    Service(
        "offsite_readonly",
        "Off-site backups: read-only key",
        "A second key for the off-site backup bucket that can only list and read it. The "
        "recovery kit carries it (with the bucket's name and endpoint), so a new server can "
        "fetch the newest backup, and the quarterly disaster recovery test restores with it. "
        "The test proves it can read and cannot write; a key that can write is refused.",
        (
            Field(
                "BACKUP_S3_READ_ACCESS_KEY_ID",
                "Read-only access key ID",
                TEXT,
                "Cloudflare R2: Manage API tokens, Object Read only, for the backup bucket "
                "alone. Not the key above.",
                max_length=128,
            ),
            Field(
                "BACKUP_S3_READ_SECRET_ACCESS_KEY",
                "Read-only secret access key",
                SECRET,
                max_length=128,
            ),
        ),
        must_pass=True,
        endpoint=("BACKUP_S3_READ_ACCESS_KEY_ID",),
    ),
    Service(
        "file_store_r2",
        "File store (Cloudflare R2)",
        "A private R2 bucket for the portal's uploaded files. Saving the keys changes "
        "nothing yet: System administration, Files and storage, Move files to "
        "Cloudflare R2 copies and checks every file first.",
        (
            Field(
                "R2_ACCOUNT_ID",
                "Cloudflare account ID",
                TEXT,
                "32 letters and digits (0-9, a-f), on the R2 overview page.",
                max_length=32,
            ),
            Field("R2_FILES_BUCKET", "Bucket", TEXT, "e.g. hoa-portal-files", max_length=63),
            Field(
                "R2_ACCESS_KEY_ID",
                "Access key ID",
                TEXT,
                "From an R2 API token with Object Read & Write applied to this bucket only "
                "(never Admin): the test refuses a key that can manage buckets.",
                max_length=128,
            ),
            Field("R2_SECRET_ACCESS_KEY", "Secret access key", SECRET, max_length=128),
        ),
        approval=True,
        endpoint=("R2_ACCOUNT_ID", "R2_FILES_BUCKET", "R2_ACCESS_KEY_ID"),
    ),
    Service(
        "sms",
        "Text messages (Twilio)",
        "Sends urgent alerts as texts to people who chose them. The test sends one text to "
        "the number you enter (with Twilio's test credentials nothing is delivered).",
        (
            Field("SMS_ACCOUNT_SID", "Account SID", TEXT, "Starts with AC.", max_length=34),
            Field("SMS_AUTH_TOKEN", "Auth token", SECRET, max_length=64),
            Field("SMS_FROM", "Sending number", TEXT, "In +1... form.", max_length=16),
            Field(
                "SMS_TEST_TO",
                "Send the test text to",
                TEST_ONLY,
                "Your own cell number in +1... form. Used for the test only, never saved.",
                required=False,
                max_length=16,
            ),
        ),
        implied={"SMS_PROVIDER": "twilio"},
        # Same rules as the email relay (D93): texts reach owners in the
        # association's name.
        approval=True,
        feature="sms",
        endpoint=("SMS_ACCOUNT_SID",),
    ),
    # Phone sign-in codes for homeowners (D164, owner 2026-12-01): Twilio
    # Verify makes, sends and checks the codes; Lookup checks the number
    # first. Keys only here (no .env fallback). Same rules as the text
    # messages entry: the codes sign people in.
    Service(
        "twilio_verify",
        "Sign-in codes by phone (Twilio Verify)",
        "Texts or calls homeowners who chose it a one-time sign-in code, and checks the line "
        "with Twilio Lookup first. The test asks Twilio for the Verify Service and says which "
        "line checks answer and which are off for the account: nothing is sent. Off the "
        "live portal every code goes to the test phone only.",
        (
            Field(
                "TWILIO_VERIFY_ACCOUNT_SID",
                "Account SID",
                TEXT,
                "Starts with AC. Not Twilio's test credentials: Verify does not accept them.",
                max_length=34,
            ),
            Field("TWILIO_VERIFY_AUTH_TOKEN", "Auth token", SECRET, max_length=64),
            Field(
                "TWILIO_VERIFY_SERVICE_SID",
                "Verify Service SID",
                TEXT,
                "Twilio console -> Verify -> Services. Starts with VA.",
                max_length=34,
            ),
        ),
        approval=True,
        feature="phone_signin",
        endpoint=("TWILIO_VERIFY_ACCOUNT_SID", "TWILIO_VERIFY_SERVICE_SID"),
    ),
    Service(
        "push",
        "Push notification keys (VAPID)",
        "The key pair the portal signs push notifications with. Made here: nothing to type.",
        (
            Field("VAPID_PRIVATE_KEY", "Private key", GENERATED),
            Field("VAPID_PUBLIC_KEY", "Public key", TEXT, required=False, max_length=120),
        ),
        feature="push",
        generated=True,
    ),
    Service(
        "livepatch",
        "Ubuntu Pro / Livepatch",
        "Your Ubuntu Pro token (free for personal use, from ubuntu.com/pro/dashboard). The "
        "server attaches with it and Livepatch applies kernel security fixes without a "
        "restart. Saved encrypted; handed to the server sealed for its own key.",
        (Field("UBUNTU_PRO_TOKEN", "Ubuntu Pro token", SECRET, max_length=64),),
        # Host security: the same rules as the email relay (D93, D136).
        approval=True,
    ),
    Service(
        "heartbeat",
        "Outside heartbeat (Checkly)",
        "A heartbeat monitor's ping URL (Checkly, or any service that waits for a regular "
        "ping). The background worker pings it every 5 minutes; if the pings stop, the "
        "monitor alerts you, even when the whole server is down. Saved encrypted; only the "
        "worker can read it.",
        (
            Field(
                "HEARTBEAT_URL",
                "Ping URL",
                SECRET,
                "Checkly -> Heartbeat monitor -> its ping URL (https://ping.checklyhq.com/...).",
                max_length=300,
            ),
        ),
        # Owner 2026-12-16: a monitoring ping, one sysadmin, like the push keys.
    ),
    # Owner 2026-12-19 ("Do pirate weather ... use it for both purposes"): the
    # community's weather, for the rain watch and Acorn (core/weather.py). A
    # free key with no money or personal data behind it: one sysadmin, like
    # the heartbeat. Only the worker reads it; web shows what it last read.
    Service(
        "weather",
        "Weather (Pirate Weather)",
        "The community's rain and current weather, for the rain watch's after-storm "
        "inspections and the helper. Free account at pirateweather.net (10,000 reads a "
        "month; the portal uses about 3,000). Saved encrypted; only the worker can read it.",
        (
            Field(
                "PIRATE_WEATHER_API_KEY",
                "API key",
                SECRET,
                "pirate-weather.apiable.io -> sign up for the free plan -> API key.",
                max_length=64,
            ),
        ),
    ),
    # D-SERVICE-COSTS (owner 2026-12-22): what Cloudflare charges, for Outside
    # service costs. A read-only billing token that can change nothing and see
    # no owner data: one sysadmin, like the weather key. The worker's only.
    Service(
        "cloudflare_billing",
        "Cloudflare costs (billing token)",
        "Lets the portal read what Cloudflare charges for use above its free allowance, once a "
        "week, for Outside service costs. The token can only read billing: it can't change "
        "anything. Free. Saved encrypted; only the worker can read it.",
        (
            Field(
                "CLOUDFLARE_BILLING_ACCOUNT_ID",
                "Account ID",
                TEXT,
                "Cloudflare dashboard -> your account -> Copy account ID (32 letters and digits).",
                max_length=32,
            ),
            Field(
                "CLOUDFLARE_BILLING_TOKEN",
                "API token",
                SECRET,
                "Cloudflare dashboard -> Manage account -> Account API tokens -> Create token "
                "-> Custom token with one permission: Account, Billing, Read.",
                max_length=120,
            ),
        ),
        endpoint=("CLOUDFLARE_BILLING_ACCOUNT_ID",),
    ),
    # D-CONTROL-CHECKIN (owner 2027-01-01): counts go out, nothing comes in.
    # One sysadmin, like the heartbeat. The worker's only.
    Service(
        "control_portal",
        "Provider's control portal",
        "Once a day the portal tells its provider's control portal which version runs here, how "
        "many homes the community has, and how many letters, helper answers and online payments "
        "the month had. Only these numbers go out: no names, addresses, balances or messages. "
        "Nothing comes back: the control portal can't switch off, limit or change anything here, "
        "and if it is down this portal carries on as usual. Off until you save both entries.",
        (
            Field(
                "CONTROL_PORTAL_URL",
                "Address",
                TEXT,
                "The control portal's address, starting with https:// and with nothing after the "
                "name.",
                max_length=200,
            ),
            Field(
                "CONTROL_PORTAL_KEY",
                "This community's key",
                SECRET,
                "Control portal -> the community -> Make a key. It is shown once.",
                max_length=60,
            ),
        ),
        endpoint=("CONTROL_PORTAL_URL",),
    ),
    Service(
        "payments_live",
        "Allow live payments",
        "The brake on real money: a live Stripe key can be saved, but no payment can be taken "
        "until this is on. One sysadmin turns it on with a fresh second factor and the board is "
        "told; production only, never in setup mode. Switching it off stops new payments at "
        "once, but a Stripe payment page an owner already opened can still be paid for up to 24 "
        "hours, and the portal records nothing from Stripe until it is on again.",
        (
            Field(
                "PAYMENTS_LIVE_ALLOWED",
                "Live payments",
                CHOICE,
                choices=(("false", "Not allowed"), ("true", "Allowed")),
            ),
        ),
        # D135 (the owner's rule): switching live payments on is one sysadmin's,
        # with the board told; no second board member.
    ),
    Service(
        "test_box",
        "Test box (masked copy)",
        "Public keys only, never a secret. On production: the test box's key, "
        "so masked copies are encrypted to it and its heartbeat is checked. On the test "
        "box: production's copy-signing key, so only copies production signed load.",
        (
            Field(
                "TEST_BOX_PUBLIC_KEY",
                "The test box's public key (paste on production)",
                TEXT,
                "Shown on the test box's System administration; starts with hoatest1:.",
                required=False,
                max_length=120,
            ),
            Field(
                "PRODUCTION_COPY_PUBLIC_KEY",
                "Production's copy-signing key (paste on the test box)",
                TEXT,
                "Shown on production's System administration; starts with hoaprod1:.",
                required=False,
                max_length=120,
            ),
        ),
        # Where the masked copy goes: the "Change other service keys" approval
        # rule (D181; by default a board member who did not make the change
        # approves it at High, a 24-hour notice at Medium and Low).
        approval=True,
    ),
)


# --- Bank connections (D148): one credential entry per connection ------------------------
# Several bank connections may be set up at once (two SimpleFIN logins and a
# Stripe financial account, say). Each connection
# (``ledger.bankfeeds.models.FeedConnection``) holds one of these entries:
# ``simplefin`` (the first SimpleFIN connection, as before 0.55) or another
# SimpleFIN or Stripe financial account entry. Every one follows the
# SimpleFIN rules: a second board member approves each change (48 hours), the
# provider login is pinned, and moving the pin takes two board members and
# 72 hours. An entry not held by a connection is not offered on the page.
SIMPLEFIN_EXTRA_CONNECTIONS = 4  # simplefin_2 .. simplefin_5
STRIPE_FA_CONNECTIONS = 3  # stripe_fa_1 .. stripe_fa_3
STRIPE_FA_HELP = (
    "A Stripe restricted key (rk_...) with read rights only, as the manual says (Finance, "
    "Stripe financial account): never the payments key and never a full secret key. "
    "rk_test_... on the test server, rk_live_... in production."
)


def _bank_feed_services() -> tuple[Service, ...]:
    out = []
    for n in range(2, 2 + SIMPLEFIN_EXTRA_CONNECTIONS):
        out.append(
            Service(
                f"simplefin_{n}",
                f"Bank connection: SimpleFIN Bridge #{n}",
                "Another SimpleFIN Bridge login (another bank). A Setup Token: the portal claims "
                "it when you save and keeps only the access it returns, encrypted and never shown.",
                (
                    Field(
                        f"SIMPLEFIN_{n}_ACCESS_URL",
                        "Setup Token",
                        SECRET,
                        "SimpleFIN Bridge -> My account -> New connection -> Setup Token.",
                        max_length=2000,
                    ),
                ),
                approval=True,
                pinned="SimpleFIN bank login",
                feature="bank_feeds",
            )
        )
    for n in range(1, 1 + STRIPE_FA_CONNECTIONS):
        out.append(
            Service(
                f"stripe_fa_{n}",
                f"Bank connection: Stripe financial account #{n}",
                "Reads a Stripe financial account's balance and posted transactions. Its own "
                "read-only key, so the payments key is never widened; the portal never moves "
                "money with it.",
                (
                    Field(
                        f"STRIPE_FA_{n}_KEY",
                        "Stripe restricted key (read-only)",
                        SECRET,
                        STRIPE_FA_HELP,
                        max_length=255,
                    ),
                ),
                approval=True,
                pinned="Stripe account",
                feature="bank_feeds",
            )
        )
    return tuple(out)


SERVICES = SERVICES + _bank_feed_services()
# Service key -> (provider, the name its secret is read by).
BANK_FEED_CREDENTIALS: dict[str, tuple[str, str]] = {
    "simplefin": ("simplefin", "SIMPLEFIN_ACCESS_URL")
}
for _service in SERVICES:
    if _service.key.startswith(("simplefin_", "stripe_fa_")):
        BANK_FEED_CREDENTIALS[_service.key] = (
            "simplefin" if _service.key.startswith("simplefin") else "stripe_fa",
            _service.fields[0].name,
        )


def bank_feed_secret_name(service_key: str) -> str:
    """The name a bank connection's credential is read by ("" if none)."""
    return BANK_FEED_CREDENTIALS.get(service_key, ("", ""))[1]


BY_KEY: dict[str, Service] = {s.key: s for s in SERVICES}
FIELDS: dict[str, Field] = {}
for _service in SERVICES:
    for _f in _service.fields:
        if _f.kind != TEST_ONLY:
            FIELDS.setdefault(_f.name, _f)
IMPLIED_NAMES = frozenset(n for s in SERVICES for n in s.implied)
BY_METHOD: dict[str, Service] = {s.method: s for s in SERVICES if s.method}
# The sending method is chosen explicitly on either email service ("Use this
# for sending", 0.48.0) and recorded with that service's change; removing a
# service's keys never removes the choice (it is not one of its names).
FIELDS["EMAIL_PROVIDER"] = Field("EMAIL_PROVIDER", "Sending method", CHOICE, choices=METHOD_CHOICES)
KEPT_ON_CLEAR = frozenset({"EMAIL_PROVIDER"})
# A name that moved to its own service: before 0.52.0 the AI model was saved
# with the Gemini key ("ai"); the AI model service now owns that saved value
# (it shows it and "Use the default" removes it), and removing the key leaves it.
FORMERLY = {"GEMINI_MODEL": frozenset({"ai"})}


def _holds(name: str, held_by: str, service_key: str) -> bool:
    """Whether ``service_key`` owns ``name`` saved by a change of ``held_by``."""
    if name not in BY_KEY[service_key].names:
        return False
    return held_by == service_key or held_by in FORMERLY.get(name, ())


# EMAIL_SECURITY is the form's choice; the portal reads these two.
DERIVED = {"EMAIL_USE_TLS": ("EMAIL_SECURITY", "tls"), "EMAIL_USE_SSL": ("EMAIL_SECURITY", "ssl")}
NAMES = frozenset(FIELDS) | IMPLIED_NAMES | frozenset(DERIVED)


# --- The key-encryption keys (D93; split between web and worker, D-KEYS) ----------------
#
# Three keys, each in the server's .env, never in the database or the backups:
#
# * ``CREDENTIALS_KEK``: the root key, in the worker (and the server's
#   one-shot ``keys-rewrap``) only, never in web. It opens every saved value,
#   and from it the worker derives an X25519 key pair.
# * ``CREDENTIALS_PUBLIC_KEY``: that pair's public half (not a secret), in web
#   too. Web seals every value it saves to it ("SP1"), so the worker can open
#   what web saved while web itself cannot.
# * ``CREDENTIALS_WEB_KEK``: web's own, narrower key. A second copy of each
#   value web needs while answering a request (``web_readable``) is sealed
#   under it ("SW1", a ``CredentialReseal`` row). Values only the worker uses
#   (``WORKER_ONLY``) never get such a copy, so the internet-facing web
#   process holds no key that opens them (review EXP-002, 0.44.0).
#
# The original format ("SC1", AES-256-GCM under a key derived from
# CREDENTIALS_KEK) stays readable by the worker: values saved before the split
# and copies made by a KEK rotation (D136) or the test box's restore. The
# worker's ``rewrap`` gives each web-readable value its web copy.

WEB_FORMAT = b"SW1\x00"
PUBLIC_FORMAT = b"SP1\x00"
MIN_WEB_KEK_LENGTH = MIN_KEK_LENGTH
_WEB_INFO = b"oak-creek-portal service credentials web aes-256-gcm v1"
_X25519_INFO = b"oak-creek-portal service credentials worker x25519 v1"
_PUBLIC_INFO = b"oak-creek-portal service credentials sealed to the worker aes-256-gcm v1"
_PUBLIC_ID_LABEL = b"oak-creek-portal credentials public key id v1\x00"

# Secrets that only the background worker uses: web never receives a key that
# opens them. Web asks ``is_set`` whether one is saved; a test that needs one
# runs as a worker job (``core.credential_checks.needs_worker``). Everything
# else (every setting that is not a secret, and each secret web needs while
# answering a request) is web-readable; docs/decisions.md D-KEYS lists why
# each of those stays in web.
WORKER_ONLY = frozenset(
    {
        "USPS_IV_PASSWORD",  # the worker polls USPS (D87)
        "BOUNCE_IMAP_PASSWORD",  # the worker reads the bounce mailbox
        "INBOX_IMAP_PASSWORD",  # the worker reads the association inbox
        "VAPID_PRIVATE_KEY",  # the worker sends push messages
        "BACKUP_S3_SECRET_ACCESS_KEY",  # off-site copies: worker and the server's agent
        "BACKUP_S3_READ_SECRET_ACCESS_KEY",  # the read-only key (D137)
        # Owner decision 2026-12-02 (D-KEYS): the Ubuntu Pro token is sealed
        # for the server's agent by a worker job (core.tasks.seal_pro_token).
        "UBUNTU_PRO_TOKEN",
        # 0.119.0 (owner 2026-12-16): the worker pings it (core.heartbeat_ping).
        "HEARTBEAT_URL",
        # 2026-12-19: the worker reads the weather (core.weather); web shows
        # only what the worker last read (the shared cache and RainReading).
        "PIRATE_WEATHER_API_KEY",
        # D-SERVICE-COSTS: the worker reads the bill (core.service_bills).
        "CLOUDFLARE_BILLING_TOKEN",
        # D-CONTROL-CHECKIN: the worker checks in (core.control_checkin).
        "CONTROL_PORTAL_KEY",
    }
)
# Owner decision 2026-12-02 (D-KEYS): every bank connection's secret (each
# SimpleFIN Access URL, each Stripe financial account key). "Refresh" and
# "Sync" are worker jobs (ledger.tasks.bank_feed_run); web knows only whether
# one is set, and the pin is the change's ``account_ref``, saved at save time.
BANK_FEED_SECRETS = frozenset(name for _p, name in BANK_FEED_CREDENTIALS.values())
WORKER_ONLY = WORKER_ONLY | BANK_FEED_SECRETS


def web_readable(name: str) -> bool:
    """Whether web may hold a copy of ``name`` it can open (D-KEYS)."""
    return name not in WORKER_ONLY


def kek_configured() -> bool:
    """This process holds the root key (the worker; web never does)."""
    return len(getattr(settings, "CREDENTIALS_KEK", "") or "") >= MIN_KEK_LENGTH


def web_kek_configured() -> bool:
    return len(getattr(settings, "CREDENTIALS_WEB_KEK", "") or "") >= MIN_WEB_KEK_LENGTH


def can_save() -> bool:
    """Values can be saved here: they can be sealed for the worker (its
    public key, or the root key itself) and for web (the web key)."""
    return web_kek_configured() and _public_key_bytes() is not None


MISSING_KEYS_WORDS = (
    "The server's key-encryption keys (CREDENTIALS_WEB_KEK, and CREDENTIALS_PUBLIC_KEY made "
    "from CREDENTIALS_KEK) are missing, so nothing can be saved here. Use Restart the "
    "portal, or ask whoever manages the server."
)


@sensitive_variables("kek")
def _data_key(kek: str | None = None) -> bytes:
    kek = (getattr(settings, "CREDENTIALS_KEK", "") or "") if kek is None else kek
    if len(kek) < MIN_KEK_LENGTH:
        raise CredentialError(
            "The server's key-encryption key (CREDENTIALS_KEK) is missing, so nothing can be "
            "saved here. Use Restart the portal, or ask whoever manages the server."
        )
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_INFO).derive(kek.encode())


@sensitive_variables("kek")
def key_id(kek: str | None = None) -> str:
    """A keyed fingerprint of the current data key (not the key)."""
    return hmac.new(_data_key(kek), b"key id", hashlib.sha256).hexdigest()[:16]


@sensitive_variables("web_kek")
def _web_key(web_kek: str | None = None) -> bytes:
    if web_kek is None:
        web_kek = getattr(settings, "CREDENTIALS_WEB_KEK", "") or ""
    if len(web_kek) < MIN_WEB_KEK_LENGTH:
        raise CredentialError(MISSING_KEYS_WORDS)
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_WEB_INFO).derive(
        web_kek.encode()
    )


@sensitive_variables("web_kek")
def web_key_id(web_kek: str | None = None) -> str:
    """A keyed fingerprint of the web key (not the key)."""
    return hmac.new(_web_key(web_kek), b"web key id", hashlib.sha256).hexdigest()[:16]


@sensitive_variables("kek", "seed")
def _worker_private(kek: str | None = None) -> X25519PrivateKey:
    """The worker's X25519 key, derived from the root key (raises
    CredentialError without it: web never has it)."""
    kek = (getattr(settings, "CREDENTIALS_KEK", "") or "") if kek is None else kek
    if len(kek) < MIN_KEK_LENGTH:
        raise CredentialError("Only the background worker opens this value.")
    seed = HKDF(algorithm=hashes.SHA256(), length=32, salt=_SALT, info=_X25519_INFO).derive(
        kek.encode()
    )
    return X25519PrivateKey.from_private_bytes(seed)


def _raw_public(key) -> bytes:
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


@sensitive_variables("kek")
def derived_public_key(kek: str | None = None) -> str:
    """The public key for ``CREDENTIALS_PUBLIC_KEY`` (base64url, no padding),
    made from the root key by the server (``manage.py credentials_public_key``)."""
    raw = _raw_public(_worker_private(kek).public_key())
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _decode_public(text: str) -> bytes | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError):
        return None
    return raw if len(raw) == 32 else None


def _public_key_bytes() -> bytes | None:
    """The worker's public key: derived from the root key where it is held
    (the worker; it then wins over a stale setting), else the setting."""
    if kek_configured():
        configured = _decode_public(getattr(settings, "CREDENTIALS_PUBLIC_KEY", ""))
        derived = _raw_public(_worker_private().public_key())
        if configured is not None and configured != derived:
            logger.error("credentials.public_key_mismatch")
        return derived
    return _decode_public(getattr(settings, "CREDENTIALS_PUBLIC_KEY", ""))


def public_key_id(raw: bytes | None = None) -> str:
    raw = _public_key_bytes() if raw is None else raw
    if raw is None:
        raise CredentialError(MISSING_KEYS_WORDS)
    return hashlib.sha256(_PUBLIC_ID_LABEL + raw).hexdigest()[:16]


def public_key_matches() -> bool | None:
    """In the worker: whether the configured public key (the one web seals
    to) is this root key's. None where it cannot be told (web)."""
    if not kek_configured():
        return None
    configured = _decode_public(getattr(settings, "CREDENTIALS_PUBLIC_KEY", ""))
    return configured is not None and configured == _raw_public(_worker_private().public_key())


def _aad(name: str, change_id: int) -> bytes:
    return f"service-credential:{name}:{change_id}".encode()


@sensitive_variables("value", "key", "kek")
def seal(value: str, name: str, change_id: int, *, kek: str | None = None) -> bytes:
    """Under the root key (the worker's own format, "SC1")."""
    key = _data_key(kek)
    nonce = os.urandom(NONCE_BYTES)
    return FORMAT + nonce + AESGCM(key).encrypt(nonce, value.encode(), _aad(name, change_id))


@sensitive_variables("value", "key", "web_kek")
def seal_web(value: str, name: str, change_id: int, *, web_kek: str | None = None) -> bytes:
    """Under the web key ("SW1"): only for a web-readable name."""
    if not web_readable(name):
        raise CredentialError("This value is opened by the background worker only.")
    key = _web_key(web_kek)
    nonce = os.urandom(NONCE_BYTES)
    return WEB_FORMAT + nonce + AESGCM(key).encrypt(nonce, value.encode(), _aad(name, change_id))


def _sealed_key(shared: bytes, ephemeral: bytes, recipient: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT,
        info=_PUBLIC_INFO + ephemeral + recipient,
    ).derive(shared)


@sensitive_variables("value", "key", "shared")
def seal_for_worker(value: str, name: str, change_id: int, *, public: bytes | None = None) -> bytes:
    """Sealed to the worker's public key ("SP1"): ephemeral X25519, HKDF,
    AES-256-GCM. Web can seal this way but never open it."""
    recipient = _public_key_bytes() if public is None else public
    if recipient is None:
        raise CredentialError(MISSING_KEYS_WORDS)
    ephemeral = X25519PrivateKey.generate()
    eph_raw = _raw_public(ephemeral.public_key())
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(recipient))
    key = _sealed_key(shared, eph_raw, recipient)
    nonce = os.urandom(NONCE_BYTES)
    return (
        PUBLIC_FORMAT
        + eph_raw
        + nonce
        + AESGCM(key).encrypt(nonce, value.encode(), _aad(name, change_id))
    )


class Unreadable(Exception):
    """A stored value no configured key opens (fails closed)."""


def _open_aead(key: bytes, nonce: bytes, body: bytes, aad: bytes) -> str:
    try:
        return AESGCM(key).decrypt(nonce, body, aad).decode()
    except (InvalidTag, UnicodeDecodeError) as exc:
        raise Unreadable() from exc


@sensitive_variables("key", "kek", "web_kek", "shared", "private")
def unseal(
    blob: bytes,
    name: str,
    change_id: int,
    *,
    kek: str | None = None,
    web_kek: str | None = None,
    use_web: bool = True,
) -> str:
    """Open one sealed copy with whichever key this process holds for its
    format. Raises ``Unreadable`` otherwise (fails closed)."""
    blob = bytes(blob)
    aad = _aad(name, change_id)
    if blob.startswith(WEB_FORMAT):
        # Never for a worker-only name, whatever copy the database holds.
        if not use_web or not web_readable(name):
            raise Unreadable()
        if len(blob) < len(WEB_FORMAT) + NONCE_BYTES + 16:
            raise Unreadable()
        try:
            key = _web_key(web_kek)
        except CredentialError as exc:
            raise Unreadable() from exc
        start = len(WEB_FORMAT)
        return _open_aead(key, blob[start : start + NONCE_BYTES], blob[start + NONCE_BYTES :], aad)
    if blob.startswith(PUBLIC_FORMAT):
        start = len(PUBLIC_FORMAT)
        if len(blob) < start + 32 + NONCE_BYTES + 16:
            raise Unreadable()
        try:
            private = _worker_private(kek)
        except CredentialError as exc:
            raise Unreadable() from exc
        eph_raw = blob[start : start + 32]
        nonce = blob[start + 32 : start + 32 + NONCE_BYTES]
        try:
            shared = private.exchange(X25519PublicKey.from_public_bytes(eph_raw))
        except ValueError as exc:
            raise Unreadable() from exc
        key = _sealed_key(shared, eph_raw, _raw_public(private.public_key()))
        return _open_aead(key, nonce, blob[start + 32 + NONCE_BYTES :], aad)
    if not blob.startswith(FORMAT) or len(blob) < len(FORMAT) + NONCE_BYTES + 16:
        raise Unreadable()
    try:
        key = _data_key(kek)
    except CredentialError as exc:
        raise Unreadable() from exc
    start = len(FORMAT)
    return _open_aead(key, blob[start : start + NONCE_BYTES], blob[start + NONCE_BYTES :], aad)


def _held_ids(kek: str | None) -> set[str]:
    """The key ids of the keys this process holds (to try those copies first)."""
    ids = set()
    for make in (
        lambda: key_id(kek),
        lambda: public_key_id(_raw_public(_worker_private(kek).public_key())),
        lambda: web_key_id() if kek is None else "",
    ):
        with contextlib.suppress(CredentialError):
            ids.add(make())
    ids.discard("")
    return ids


@sensitive_variables("kek")
def open_value(
    v, reseals: list | None = None, *, kek: str | None = None, web: bool | None = None
) -> str:
    """The plaintext of a ``CredentialValue``: whichever of its copies (the
    original, or a ``CredentialReseal`` after a KEK rotation (D136) or the
    web copy (D-KEYS)) a key this process holds opens, copies under a held
    key first. The web copy counts only in web (no root key here), never
    with ``kek`` given (a rotation's check of a new root key) or
    ``web=False``. Raises ``Unreadable``."""
    if reseals is None:
        reseals = list(v.reseals.all())
    # The worker opens with its root key alone, as before D-KEYS: a web copy
    # never hides a lost or replaced root key there (fails closed).
    use_web = (kek is None and not kek_configured()) if web is None else (web and kek is None)
    held = _held_ids(kek)
    if not held:
        raise Unreadable()
    copies = [(v.key_id, v.ciphertext)] + [(r.key_id, r.ciphertext) for r in reversed(reseals)]
    # Copies under a held key first; the rest are still tried (an id is a
    # hint, never trusted alone), but each only with the keys held here.
    ordered = [c for c in copies if c[0] in held] + [c for c in copies if c[0] not in held]
    for _kid, blob in ordered:
        try:
            return unseal(blob, v.name, v.change_id, kek=kek, use_web=use_web)
        except Unreadable:
            continue
    raise Unreadable()


def split_status() -> dict:
    """For the setup wizard's server step and System status (D-KEYS): whether
    this process (web) holds only its narrower key. Words only, no key."""
    if kek_configured():
        return {
            "state": "off",
            "text": "The web server has the root key-encryption key (CREDENTIALS_KEK), so it can "
            "open every saved key. Restart the portal from this release: it then goes to the "
            "background worker only.",
        }
    if not can_save():
        return {
            "state": "not_set_up",
            "text": "The web server's key-encryption keys are missing, so no key can be saved "
            "on Keys and connections yet. Restart the portal; it makes them.",
        }
    return {
        "state": "on",
        "text": "The web server holds only its own key: it opens the keys it needs while "
        "answering a request, and seals the others for the background worker, which alone "
        "opens them.",
    }


def opens_here(name: str) -> bool:
    """Whether this process can open a saved ``name`` at all: the worker
    (root key) every one, web only the web-readable ones."""
    return kek_configured() or web_readable(name)


# --- Reading: the state of every change, cached briefly ---------------------------------

PENDING, WAITING, ACTIVE, SUPERSEDED, EXPIRED, REFUSED, CANCELLED, OTHER_ACCOUNT = (
    "pending",
    "waiting",
    "active",
    "superseded",
    "expired",
    "refused",
    "cancelled",
    "other_account",
)
STOPS_EMAIL = "stops_email"
STATE_WORDS = {
    PENDING: "Waiting for board approval",
    WAITING: "Approved; waiting period running",
    ACTIVE: "In use",
    SUPERSEDED: "Replaced by a newer change",
    EXPIRED: "Lapsed without approval",
    REFUSED: "Refused by the board",
    CANCELLED: "Canceled",
    OTHER_ACCOUNT: "Not used: its account is not the pinned one",
    STOPS_EMAIL: "Not done: email is sent this way and removing it would stop email",
}
# Until it takes effect, a change can still be refused or cancelled (review
# BUG-001, 0.44.0): a pin move in its 72-hour wait too.
OPEN_STATES = (PENDING, WAITING)


@dataclass
class ChangeState:
    change: object
    state: str
    active_at: datetime.datetime | None
    approvers: list = field(default_factory=list)

    @property
    def words(self) -> str:
        if self.state == ACTIVE and self.change.service == "stripe" and self._held():
            return "Saved; no payment is taken with it while live payments are off"
        return STATE_WORDS[self.state]

    def _held(self) -> bool:
        """This very change saved the live key that waits; not a removal or an older key."""
        key = state().values.get("STRIPE_SECRET_KEY")
        return key is not None and key.change.pk == self.change.pk and live_key_held()


@dataclass
class Current:
    """What a name currently reads as."""

    value: object = None
    source: str = ""  # "portal", "server" or ""
    change: object = None
    last4: str = ""
    shown: str = ""
    unreadable: bool = False
    # Saved, but sealed for the background worker only (D-KEYS): this
    # process (web) reads it as empty; ``is_set`` still says it is saved.
    worker_only: bool = False


@dataclass
class State:
    changes: list[ChangeState] = field(default_factory=list)
    values: dict[str, Current] = field(default_factory=dict)  # names saved in the portal
    pins: dict[str, str] = field(default_factory=dict)


_lock = threading.Lock()
_cache: list = [0.0, None]  # [expires (monotonic), State]
_candidate: ContextVar[dict | None] = ContextVar("credential_candidate", default=None)
# A snapshot read instead of the live state: the board's notice of a change
# goes through the settings in effect before it (review EXP-001 / SEC-004).
_frozen: ContextVar[State | None] = ContextVar("credential_frozen_state", default=None)


@contextlib.contextmanager
def as_of(snapshot: State | None):
    """Within the block, ``get`` reads ``snapshot`` (a ``State``)."""
    token = _frozen.set(snapshot)
    try:
        yield
    finally:
        _frozen.reset(token)


def snapshot() -> State:
    """What is in effect right now, read afresh from the database."""
    forget()
    return state()


def forget() -> None:
    """Drop this process's copy (after a save; tests)."""
    with _lock:
        _cache[0], _cache[1] = 0.0, None


def _evaluate(change, decisions, now, alone: frozenset = frozenset()) -> ChangeState:
    by_kind = {}
    for d in decisions:
        by_kind.setdefault(d.decision, []).append(d)
    if by_kind.get("cancel"):
        return ChangeState(change, CANCELLED, None)
    if by_kind.get("reject"):
        return ChangeState(change, REFUSED, None)
    approvals = [
        d
        for d in by_kind.get("approve", [])
        if (d.by_id != change.requested_by_id or str(change.pk) in alone)
        and (change.expires_at is None or d.at <= change.expires_at)
    ]
    approvers = [d.by_id for d in approvals]
    # Initial setup mode (D112): one board member's approval completes it.
    enough = len(approvals) >= change.approvals_needed or (approvals and str(change.pk) in alone)
    if enough:
        last = max([d.at for d in approvals], default=change.requested_at)
        active_at = max(last, change.requested_at + datetime.timedelta(hours=change.wait_hours))
        state = ACTIVE if active_at <= now else WAITING
        return ChangeState(change, state, active_at, approvers)
    if change.expires_at and now > change.expires_at:
        return ChangeState(change, EXPIRED, None, approvers)
    return ChangeState(change, PENDING, None, approvers)


def _removal_stops_email(service_key: str, state: State) -> bool:
    service = BY_KEY.get(service_key)
    if service is None or not service.method:
        return False
    held = state.values.get("EMAIL_PROVIDER")
    raw = held.value if held is not None else _server_value("EMAIL_PROVIDER")
    method = str(raw or METHOD_SMTP).strip().lower()
    if method != service.method:
        return False
    return not method_configured(service.method, server=True)


def _load(now=None) -> State:
    from core.models import CredentialChange, CredentialDecision, CredentialValue

    now = now or timezone.now()
    state = State()
    changes = list(CredentialChange.objects.order_by("requested_at", "id"))
    if not changes:
        return state
    decisions: dict[int, list] = {}
    for d in CredentialDecision.objects.order_by("at", "id"):
        decisions.setdefault(d.change_id, []).append(d)
    values: dict[int, list] = {}
    for v in CredentialValue.objects.order_by("id"):
        values.setdefault(v.change_id, []).append(v)
    reseals = _reseals()
    newest: dict[str, int] = {}
    for c in changes:
        newest[c.service] = c.pk
    from core.models import SoloApproval

    alone = frozenset(
        SoloApproval.objects.filter(target_type="core.credentialchange").values_list(
            "target_id", flat=True
        )
    )
    for c in changes:
        cs = _evaluate(c, decisions.get(c.pk, []), now, alone)
        # A newer change for the service replaces one still waiting for approval.
        if cs.state == PENDING and newest[c.service] != c.pk:
            cs = ChangeState(c, SUPERSEDED, None, cs.approvers)
        state.changes.append(cs)
    active = sorted(
        (cs for cs in state.changes if cs.state == ACTIVE),
        key=lambda cs: (cs.active_at, cs.change.pk),
    )
    for cs in active:
        c = cs.change
        pinned = c.service in state.pins
        if (
            c.kind == "set"
            and c.account_ref
            and pinned
            and c.service in BY_KEY
            and BY_KEY[c.service].pinned
            and c.account_ref != state.pins[c.service]
        ):
            # Approved after the pin moved to another account (review BUG-006,
            # 0.44.0): the pin is checked when a key takes effect, not only
            # when it is saved, so it is never used.
            cs.state = OTHER_ACCOUNT
            continue
        # The server operator's own removal (no requester) is theirs to make.
        if c.kind == "clear" and c.requested_by_id and _removal_stops_email(c.service, state):
            # A delayed removal is checked again when it takes effect (0.48.0):
            # if its method is still the one sending and the server's own
            # settings would not send that way, nothing is removed.
            cs.state = STOPS_EMAIL
            continue
        if c.account_ref and (not pinned or c.kind == "pin_change"):
            state.pins[c.service] = c.account_ref
        for v in values.get(c.pk, []):
            if v.cleared:
                # A removal clears only what its own service saved (review
                # BUG-005, 0.44.0): the sender and provider are shared by the
                # two email services.
                held = state.values.get(v.name)
                if held is not None and _owned(v.name, held.change.service, c.service):
                    state.values.pop(v.name, None)
                continue
            cur = Current(source="portal", change=c, last4=v.last4, shown=v.shown)
            if not opens_here(v.name):
                # Web never opens a worker-only value (D-KEYS): not an error.
                cur.value, cur.worker_only = "", True
                state.values[v.name] = cur
                continue
            try:
                cur.value = open_value(v, reseals.get(v.pk, []))
            except Unreadable:
                cur.value, cur.unreadable = "", True
                logger.error("credentials.unreadable", extra={"setting": v.name})
            state.values[v.name] = cur
    return state


def _owned(name: str, held_by: str, service_key: str) -> bool:
    """Whether a removal by ``service_key`` takes away ``name`` that
    ``held_by`` saved: only its own names, and never the sending method
    (a removal made before 0.48.0 listed it too)."""
    if name in KEPT_ON_CLEAR:
        return False
    # A removal row lists only what its service held when it was made, so an
    # older "ai" removal still takes away the model it held then.
    return held_by == service_key or (service_key in BY_KEY and _holds(name, held_by, service_key))


def _reseals() -> dict[int, list]:
    from core.models import CredentialReseal

    out: dict[int, list] = {}
    for r in CredentialReseal.objects.order_by("id"):
        out.setdefault(r.value_id, []).append(r)
    return out


def state() -> State:
    frozen = _frozen.get()
    if frozen is not None:
        return frozen
    ttl = max(0, int(getattr(settings, "CREDENTIALS_CACHE_SECONDS", 15)))
    with _lock:
        if _cache[1] is not None and time.monotonic() < _cache[0]:
            return _cache[1]
    try:
        loaded = _load()
    except (DatabaseError, RuntimeError):
        # No database to read (before the first migrate, or a process without
        # one, e.g. a test that does not use it): the server's settings, not
        # remembered, so the next read tries again.
        logger.warning("credentials.not_loaded")
        return State()
    with _lock:
        _cache[0], _cache[1] = time.monotonic() + ttl, loaded
    return loaded


def _convert(name: str, raw):
    kind = FIELDS[name].kind if name in FIELDS else TEXT
    if kind == INT:
        try:
            return int(raw)
        except (TypeError, ValueError):
            return 0
    if kind == BOOL:
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    if kind == LIST:
        return [p for p in str(raw).split(",") if p]
    return raw


def _raw(name: str, st: State):
    over = _candidate.get()
    if over is not None and name in over:
        return True, over[name]
    cur = st.values.get(name)
    if cur is not None:
        return True, cur.value
    return False, None


def get(name: str):
    """The setting ``name``: saved in the portal, else the server's settings.
    A saved value that cannot be opened reads as empty (fails closed)."""
    if name not in NAMES:
        raise KeyError(f"{name} is not a Keys and connections setting")
    st = state()
    if name in DERIVED:
        source, wanted = DERIVED[name]
        found, raw = _raw(source, st)
        if found:
            return str(raw) == wanted
        return getattr(settings, name, False)
    found, raw = _raw(name, st)
    if found:
        return _convert(name, raw)
    if name == "EMAIL_SECURITY":
        return _server_value(name)
    return getattr(settings, name, "" if FIELDS.get(name, Field(name, "")).kind != LIST else [])


def is_set(name: str) -> bool:
    """Whether ``name`` has a value, without opening it: what web asks of a
    worker-only secret (D-KEYS). A saved value counts (the worker opens it;
    one it cannot open shows on the page as unreadable), else the server's
    own setting, else a value typed for the running test."""
    if name not in NAMES:
        raise KeyError(f"{name} is not a Keys and connections setting")
    over = _candidate.get()
    if over is not None and name in over:
        return over[name] not in (None, "", [])
    cur = state().values.get(name)
    if cur is not None:
        return cur.worker_only or cur.value not in (None, "", [])
    return server_set(name)


def server_set(name: str) -> bool:
    """Whether the server's own settings (.env) hold ``name``: its value
    here, or, for a secret that goes to the worker alone, the ``<NAME>_SET``
    flag web is given instead (``USPS_IV_PASSWORD_SET``, D-KEYS)."""
    return bool(_server_value(name)) or bool(getattr(settings, f"{name}_SET", False))


def source(name: str) -> str:
    """Where ``name`` comes from: "portal", "server" (a non-empty setting) or ""."""
    if name in state().values:
        return "portal"
    if name in DERIVED:
        return "server"
    return "server" if server_set(name) else ""


@contextlib.contextmanager
def candidate(values: dict):
    """Within the block, ``get`` reads ``values`` first: the test before a
    save runs the portal's own code against what was typed, nothing stored."""
    token = _candidate.set(dict(values))
    try:
        yield
    finally:
        _candidate.reset(token)


def typed(name: str) -> str:
    """A test-only value typed for the running test (never saved)."""
    over = _candidate.get() or {}
    return str(over.get(name) or "")


def pin(service: str) -> str:
    return state().pins.get(service, "")


def portal_names(service_key: str) -> list[str]:
    """The names a service's own changes hold in the portal now (a shared
    name saved by the other email service is not counted)."""
    service = BY_KEY[service_key]
    st = state()
    return [
        n
        for n in service.names
        if n in st.values
        and n not in KEPT_ON_CLEAR
        and _holds(n, getattr(st.values[n].change, "service", ""), service_key)
    ]


def removable_names(service_key: str) -> list[str]:
    """The names Remove takes out: not the sender while another email method
    is sending, because the email services share it (D-EMAIL-BACKUP)."""
    service = BY_KEY[service_key]
    names = portal_names(service_key)
    if service.method and service.method != sending_method():
        names = [n for n in names if n != "DEFAULT_FROM_EMAIL"]
    return names


@sensitive_variables("values")
def server_values(service_key: str) -> dict:
    """The server's own (.env) settings for a service, as ``candidate`` takes them."""
    service = BY_KEY[service_key]
    values = {}
    for name in service.names:
        value = _server_value(name)
        values[name] = ",".join(value) if isinstance(value, list | tuple) else value
    return values


@contextlib.contextmanager
def server_only(service_key: str):
    """Within the block, the service reads the server's .env values, not the
    portal's: the server scripts' checks test what they just wrote (review
    EXP-006, 0.44.0)."""
    with candidate(server_values(service_key)):
        yield


def override_note(service_key: str) -> str:
    """For the server scripts: say when the portal's values win over .env."""
    names = [n for n in removable_names(service_key) if n not in IMPLIED_NAMES]
    if not names:
        return ""
    return (
        f"Note: Keys and connections in the portal holds {', '.join(sorted(names))} for "
        f"{BY_KEY[service_key].label}, and the portal's values win over the server's own "
        "settings. This check tested the server's own values; the portal keeps using its "
        "own until they are removed from Keys and connections."
    )


def _same(name: str, typed, current) -> bool:
    if current in (None, ""):
        return typed in (None, "")
    if FIELDS.get(name) and FIELDS[name].kind == INT:
        try:
            return int(typed) == int(current)
        except (TypeError, ValueError):
            return False
    return str(typed).strip().lower() == str(current).strip().lower()


@sensitive_variables("values")
def secrets_to_retype(service_key: str, values: dict) -> list[str]:
    """Labels of the secrets that must be typed again because ``values``
    change where they would be sent (host, port, user, region): a saved
    secret is never reused for a new endpoint (review SEC-001, 0.44.0)."""
    service = BY_KEY[service_key]
    changed = [
        n
        for n in service.endpoint
        if values.get(n) not in (None, "") and not _same(n, values[n], get(n))
    ]
    if not changed:
        return []
    return [
        f.label
        for f in service.fields
        # is_set, not get: a saved worker-only secret reads as empty in web
        # but the worker would still use it (CodeRabbit sweep), so it too
        # must be typed again for a new endpoint, without web opening it.
        if f.kind == SECRET and values.get(f.name) in (None, "") and is_set(f.name)
    ]


# --- The email sending method (0.48.0) -----------------------------------------------------


def sending_method() -> str:
    """The method the portal sends email with: "smtp", "smtp2go" or "ses"."""
    method = str(get("EMAIL_PROVIDER") or METHOD_SMTP).strip().lower()
    return method if method in BY_METHOD else METHOD_SMTP


def _smtp_host_set(host) -> bool:
    return str(host or "").strip().lower() not in ("", "localhost")


def method_configured(method: str, *, server: bool = False) -> bool:
    """Whether ``method`` has what it needs to send: an API key for SMTP2Go
    or the keys and queue for Amazon SES, a mail server for SMTP. ``server``:
    the server's .env only (what applies once the portal's values are removed)."""
    read = _server_value if server else get
    if method == METHOD_SMTP2GO:
        return bool(str(read("SMTP2GO_API_KEY") or "").strip())
    if method == METHOD_SES:
        return all(
            str(read(name) or "").strip()
            for name in (
                "SES_REGION",
                "SES_ACCESS_KEY_ID",
                "SES_SECRET_ACCESS_KEY",
                "SES_CONFIGURATION_SET",
                "SES_QUEUE_URL",
            )
        )
    if method == METHOD_SMTP:
        return _smtp_host_set(read("EMAIL_HOST"))
    return False


def method_problem(method: str) -> str:
    """Why ``method`` cannot be chosen yet ("" when it can)."""
    if method not in BY_METHOD:
        return "Choose SMTP relay, SMTP2Go API or Amazon SES API."
    if not method_configured(method):
        return (
            f"{BY_METHOD[method].label} is not set up yet: enter its keys first (they can be "
            "saved and chosen in one step)."
        )
    return ""


def method_label(method: str) -> str:
    return dict(METHOD_CHOICES).get(method, method)


def _check_method_removal(service: Service, actor, request) -> None:
    """Removing keys must not stop email (owner's report, 0.48.0): the keys of
    the method in use go only when the server's own settings would still
    send that way; otherwise the other method is chosen first."""
    if service.method and sending_method() == service.method:
        if method_configured(service.method, server=True):
            return
        others = [m for m in BY_METHOD if m != service.method]
        ready = [m for m in others if method_configured(m)]
        named = " or ".join(BY_METHOD[m].label for m in (ready or others))
        words = (
            f"Email is sent through {service.label} now, so removing its keys would stop "
            f'email. Set up {named} and choose "Use this for sending" '
            "there first, then remove these. Nothing was removed."
        )
    else:
        return
    _audit(
        "system.credential_refused",
        actor,
        request,
        "denied",
        service=service.key,
        reason="method_in_use",
    )
    raise CredentialError(words)


# --- Writing ------------------------------------------------------------------------------


def last4(value: str) -> str:
    value = (value or "").strip()
    return value[-4:] if len(value) >= 12 else ""


def _rate_limited(actor) -> bool:
    from core.models import CredentialChange

    since = timezone.now() - datetime.timedelta(hours=1)
    return (
        CredentialChange.objects.filter(requested_by=actor, requested_at__gte=since).count()
        >= SAVES_PER_HOUR
    )


def note_test(actor) -> bool:
    """Count a test for the rate limit; False once over it."""
    from core import rate_limit

    # One fixed hour from the first test (catch-up #295 SEC-002).
    return not rate_limit.over(f"credentials:tests:{getattr(actor, 'pk', 0)}", TESTS_PER_HOUR)


def _audit(action, actor, request=None, outcome="success", **metadata):
    from audit.services import record_event

    user = actor if getattr(actor, "pk", None) else None  # SYSTEM: the server operator
    record_event(action, actor=user, request=request, outcome=outcome, metadata=metadata)


def _require(actor, action):
    from core import policy

    policy.require(actor, action)


ROTATING_WORDS = (
    "The server is replacing the key that protects saved keys. Nothing was saved: try again in "
    "a few minutes."
)
_ROTATING_KEY = "credentials:kek-rotating"
# An interrupted replacement never blocks saving for longer. It covers the restart in the
# middle, which waits up to 20 minutes for running jobs (core.restart_window.DRAIN_MOST).
ROTATING_SECONDS = 40 * 60


def rotating() -> bool:
    """The server is replacing CREDENTIALS_KEK: a key saved now could be sealed under a
    key about to be retired (CodeRabbit sweep signin-security F002)."""
    from django.core.cache import cache

    return bool(cache.get(_ROTATING_KEY))


def mark_rotating(on: bool) -> None:
    from django.core.cache import cache

    if on:
        cache.set(_ROTATING_KEY, 1, ROTATING_SECONDS)
    else:
        cache.delete(_ROTATING_KEY)


@sensitive_variables("values", "clean")
def save(
    actor,
    service_key: str,
    values: dict,
    *,
    test=None,
    saved_anyway: bool = False,
    pin_change: bool = False,
    use_for_sending: bool = False,
    request=None,
):
    """Record a change of ``service_key``'s settings. ``values``: name ->
    text (secrets left blank keep the saved one). ``test``: the TestResult
    run on them just before. ``use_for_sending``: an email service's save also
    chooses it as the sending method (an explicit tick, never implied).
    Returns the ``CredentialChange``."""
    from core.models import CredentialChange

    _require(actor, "system.manage_keys")
    service = BY_KEY.get(service_key)
    if service is None:
        raise CredentialError("Unknown service.")
    if not can_save():
        raise CredentialError(MISSING_KEYS_WORDS)
    if rotating():
        raise CredentialError(ROTATING_WORDS)
    if _rate_limited(actor):
        _audit(
            "system.credential_refused",
            actor,
            request,
            "denied",
            service=service_key,
            reason="rate_limited",
        )
        raise CredentialError("Too many changes in the last hour. Try again later.")
    if service.must_pass and (test is None or not test.ok):
        # No "save anyway" here (D137): e.g. a backup key that can write.
        _audit(
            "system.credential_refused",
            actor,
            request,
            "denied",
            service=service_key,
            reason=(test.code if test is not None else "not_tested")[:40],
        )
        raise CredentialError(
            "Nothing was saved: "
            + (test.words if test is not None else "the key must pass its test first.")
        )
    if test is not None and not test.ok and not saved_anyway:
        raise CredentialError("The test failed, so nothing was saved: " + test.words)
    clean = {k: v for k, v in values.items() if k in service.names and v not in (None, "")}
    if "INBOX_REPLY_ADDRESS" in clean:
        clean["INBOX_REPLY_ADDRESS"] = clean_reply_address(clean["INBOX_REPLY_ADDRESS"])
    from core import setup_mode

    setup_mode.refuse_live_keys(service_key, clean)
    clean.update(service.implied)
    if service.method and use_for_sending:
        clean["EMAIL_PROVIDER"] = service.method
    if not any(k for k in clean if k not in service.implied):
        raise CredentialError("Nothing to save: enter at least one value.")
    if set(clean) == {"EMAIL_PROVIDER"} and not method_configured(service.method):
        raise CredentialError(method_problem(service.method))
    before = snapshot()  # the notice goes through the settings in effect now
    named = _named_values(service, before, clean)
    retype = secrets_to_retype(service_key, clean)
    if retype:
        raise CredentialError(_retype_words(retype))
    account = (test.account_ref if test is not None else "") or ""
    current_pin = pin(service_key)
    if service.pinned:
        if pin_change:
            if not current_pin:
                raise CredentialError("No account is pinned yet: save the key normally.")
            if not account or account == current_pin:
                raise CredentialError("This key belongs to the pinned account: save it normally.")
        elif current_pin and account != current_pin:
            _audit(
                "system.credential_refused",
                actor,
                request,
                "denied",
                service=service_key,
                reason="other_account",
            )
            raise CredentialError(
                f"This key belongs to a different {service.pinned.lower()} than the pinned one, "
                f"so it was refused. Changing the pinned account needs {pin_words()}: check "
                '"Change the pinned account".'
            )
        elif not account:
            raise CredentialError(
                f"The test did not say which {service.pinned.lower()} the key belongs to, so it "
                "cannot be pinned. Run the test (it must pass) and save again."
            )
    now = timezone.now()
    step = stripe_step(clean) if service.key == STRIPE and not pin_change else ""
    # D171: the association inbox's first connection is one sysadmin's, only
    # with a passing test and a fresh check from this request.
    first_inbox = (
        service.key == INBOX
        and not pin_change
        and test is not None
        and bool(test.ok)
        and request is not None
        and fresh_mfa_ok(request)
        and inbox_step() == INBOX_FIRST
    )
    needed, wait, expires = board_terms(
        service, actor, pin_change=pin_change, now=now, values=clean, inbox_first=first_inbox
    )
    from core import approval_rules

    rule = rule_for(service, pin_change=pin_change)
    alone = (needed > 0 or wait > 0) and approval_rules.fallback(rule, actor, request)
    # D135: a Stripe key change while no other board member has a second
    # factor follows the one-person rule of D112 (recorded as approved alone).
    # D181: a bank connection's key the same way (the inventory found it
    # waiting for ever), both as the row's "sole board member" fallback says.
    sole = (
        (step == STRIPE_CHANGE or rule == BANK_RULE)
        and not pin_change
        and needed > 0
        and not alone
        and approval_rules.value(rule, approval_rules.FALLBACK_SOLE)
        and not _other_approver_exists(actor)
        and request is not None
        and fresh_mfa_ok(request)
    )
    if sole:
        alone = approval_rules.BASIS_SOLE
    by_rule = (
        "" if (alone or first_inbox) else _by_rule(service, rule, actor, needed, pin_change, step)
    )
    if alone:
        # Initial setup mode (D112): a sysadmin who is also on the board
        # completes it alone with a fresh second factor and a notice period
        # ends at once; a pin move keeps its 72-hour wait (a floor, D111).
        needed, expires = 0, None
        if not pin_change:
            wait = 0
    with transaction.atomic():
        if first_inbox:
            # Two first connections at once: the second waits here, then
            # finds the first's row and is refused (it follows the rule).
            from core.locks import lock

            lock(CredentialChange, INBOX)
            if inbox_step() != INBOX_FIRST:
                raise CredentialError(
                    "The association inbox was connected a moment ago, so this is a change: "
                    "nothing was saved. Open Keys and connections again and save it once more."
                )
        change = CredentialChange.objects.create(
            service=service_key,
            kind=CredentialChange.Kind.PIN_CHANGE if pin_change else CredentialChange.Kind.SET,
            requested_by=actor if getattr(actor, "pk", None) else None,
            requested_at=now,
            approvals_needed=needed,
            wait_hours=wait,
            expires_at=expires,
            account_ref=account[:64],
            test_ok=None if test is None else bool(test.ok),
            test_code=(test.code if test is not None else "")[:40],
            saved_anyway=bool(saved_anyway and test is not None and not test.ok),
        )
        if alone or by_rule:
            approval_rules.record_alone(
                rule,
                actor,
                request,
                "credentials.save_sole_mfa" if sole else "credentials.save",
                change,
                basis=alone or by_rule,
            )
        for name, value in sorted(clean.items()):
            fld = FIELDS.get(name)
            is_secret = bool(fld and fld.secret)
            _store_value(
                change,
                name,
                str(value),
                # A PEM certificate or key (D121) ends in its armour: no last four.
                last4=last4(str(value))
                if is_secret and fld.kind != FILE and not str(value).startswith("-----")
                else "",
                shown="" if is_secret else str(value)[:200],
            )
        _audit(
            "system.credential_saved",
            actor,
            request,
            service=service_key,
            change_id=change.pk,
            names=",".join(sorted(clean))[:200],
            waits_for_board=needed > 0 or wait > 0,
            tested=test is not None,
            test_ok=None if test is None else bool(test.ok),
            saved_anyway=change.saved_anyway,
            pin_change=pin_change,
            stripe_step=step,
            inbox_step=(
                (INBOX_FIRST if first_inbox else INBOX_CHANGE) if service.key == INBOX else ""
            ),
            **named,
        )
        transaction.on_commit(forget)
        transaction.on_commit(
            lambda: _tell_board_saved(
                change, service, actor, before, step=step, sole=sole, inbox_first=first_inbox
            )
        )
    forget()
    return change


@sensitive_variables("value", "public", "web_id")
def _store_value(change, name: str, value: str, *, last4: str = "", shown: str = ""):
    """One saved value (D-KEYS): sealed to the worker's public key, and, for a
    web-readable name, a second copy under the web key. Web holds no key that
    opens the first copy."""
    from core.models import CredentialReseal, CredentialValue

    public = _public_key_bytes()
    if public is None or not web_kek_configured():
        raise CredentialError(MISSING_KEYS_WORDS)
    row = CredentialValue.objects.create(
        change=change,
        name=name,
        ciphertext=seal_for_worker(value, name, change.pk, public=public),
        last4=last4,
        shown=shown,
        key_id=public_key_id(public),
    )
    if web_readable(name):
        CredentialReseal.objects.create(
            value=row, key_id=web_key_id(), ciphertext=seal_web(value, name, change.pk)
        )
    return row


def _named_values(service: Service, before: State, new: dict | None = None) -> dict:
    """For a service whose values are not secrets (``audit_values``, the AI
    model): the value in effect before the change and the new one, for the
    audit row. Nothing for any other service."""
    if not service.audit_values:
        return {}
    shown = [f.name for f in service.fields if not f.secret and f.kind != TEST_ONLY]
    with as_of(before):
        old = "; ".join(str(get(n) or "") for n in shown)
    out = {"old_value": old[:100]}
    if new is not None:
        out["new_value"] = "; ".join(str(new.get(n) or "") for n in shown)[:100]
    return out


def _retype_words(labels: list[str]) -> str:
    return (
        f"You changed where this service connects, so type the {' and the '.join(labels)} "
        "again: a saved secret is never sent to a new server, port or user name."
    )


# --- Stripe (D135, owner's decision) -------------------------------------------------------

STRIPE = "stripe"
STRIPE_FIRST, STRIPE_LIVE_ON, STRIPE_CHANGE = "first", "live_on", "change"
LIVE_PREFIXES = ("sk_live_", "rk_live_")


def stripe_step(values: dict | None = None) -> str:
    """Which of the owner's Stripe rules a save of ``values`` follows (D135):

    * ``first``: no Stripe key has been in use (none in the portal or the
      server's ``.env``, no account pinned): one sysadmin, the board told;
    * ``live_on``: the key in use is a test key (or none) and the new one is
      live: one sysadmin, the board told. Payments start with it, or once
      Allow live payments is on (D-LIVE-KEY-EARLY);
    * ``change``: every other change of existing keys: one other board
      member confirms it (in person, a tick and a fresh check), and it goes
      live on that confirmation; the board is emailed at once.
    Moving the pinned account is not a step here (two board members, 72 h)."""
    current = str(get("STRIPE_SECRET_KEY") or "")
    if not current and not pin(STRIPE):
        return STRIPE_FIRST
    new = str((values or {}).get("STRIPE_SECRET_KEY") or "")
    if new.startswith(LIVE_PREFIXES) and not current.startswith(LIVE_PREFIXES):
        return STRIPE_LIVE_ON
    return STRIPE_CHANGE


def live_key_held() -> bool:
    """The Stripe key in use is live and waits for Allow live payments."""
    from payments import providers

    return providers.config().held


# --- Association inbox (D171, owner's decision 2026-12-04) ---------------------------------

INBOX = "inbox"
INBOX_FIRST, INBOX_CHANGE = "first", "change"


def inbox_step() -> str:
    """Whether a save of the association inbox is its first connection (D171).

    ``first`` only while the inbox has never been set up anywhere: no
    ``CredentialChange`` for the service at all, of any kind or outcome
    (append-only, so a saved, removed, refused, cancelled, lapsed or still
    pending change all count: keys removed and entered again are a change),
    no ``system.credential_saved`` / ``_cleared`` audit row for it (the
    audit log is append-only too; a second witness to the same history) and
    no inbox setting in the server's ``.env``. Everything else: ``change``."""
    from audit.models import AuditEvent
    from core.models import CredentialChange

    if CredentialChange.objects.filter(service=INBOX).exists():
        return INBOX_CHANGE
    if AuditEvent.objects.filter(
        action__in=("system.credential_saved", "system.credential_cleared"),
        metadata__service=INBOX,
    ).exists():
        return INBOX_CHANGE
    if any(server_set(name) for name in BY_KEY[INBOX].names):
        return INBOX_CHANGE
    return INBOX_FIRST


REPLY_PLUS_WORDS = (
    "Enter the address without a +, e.g. board@your-domain: the portal adds +code itself."
)


def clean_reply_address(value) -> str:
    """The inbox's reply address (``INBOX_REPLY_ADDRESS``): one plain address,
    no display name, no ``+`` in its local part (the portal adds ``+<code>``;
    ``board+@`` made ``board++<code>@`` that never matched), at most 254
    characters; returned in lower case. Else ``CredentialError`` in plain words."""
    from comms.inbox_parse import normalize_address

    raw = str(value or "").strip()
    if any(ch in raw for ch in '<>",;') or any(ch.isspace() for ch in raw):
        raise CredentialError(
            "Enter one plain address, e.g. board@your-domain, without a name, quotes or <>."
        )
    if "+" in raw.rpartition("@")[0]:
        raise CredentialError(REPLY_PLUS_WORDS)
    address = normalize_address(raw)
    if not address:
        raise CredentialError(
            "Enter one plain address of at most 254 characters, e.g. board@your-domain."
        )
    return address


def inbox_rule_words(actor=None) -> str:
    """The Keys and connections page and the setup wizard (D171): what the
    first connection needs, and the rule for every later change at the
    approval rule in force now (D181, "Change other service keys")."""
    from core import approval_rules, setup_mode

    hours = approval_rules.wait_hours(SERVICE_RULE)
    if approval_rules.needs_second(SERVICE_RULE):
        later = (
            "another board member, not the one who made the change, approves it within "
            f"{APPROVAL_HOURS} hours (Approval rules)"
        )
    elif hours:
        later = (
            f"it takes effect after a {hours}-hour notice to the board, and any board member "
            "may refuse it (Approval rules)"
        )
    else:
        later = "it takes effect at once, the board told (Approval rules)"
    if setup_mode.on():
        later += (
            "; in initial setup mode a board member with a fresh passkey or app check "
            "completes it alone, recorded as approved alone"
        )
    elif actor is not None and not _other_approver_exists(actor):
        later += (
            "; until another board member has signed in with a second factor, it takes effect "
            "at once"
        )
    return (
        "First connection: live once the test passes; the board is told. Later changes "
        f"(login, password, server, folder or reply address, or removing them): {later}."
    )


def board_terms(
    service: Service,
    actor,
    *,
    pin_change: bool = False,
    now=None,
    values: dict | None = None,
    inbox_first: bool = False,
):
    """(approvals needed, hours to wait, expiry) for a change (D93, D111).
    A pin move: two board members within 7 days, at the earliest 72 hours
    after it was made, at every security level. Stripe (D135): first keys
    and switching live payments on, one sysadmin; a change of existing keys,
    one other board member within 48 hours, live at once on confirmation.
    SimpleFIN: a board member within 48 hours, at every level. Email and
    Gemini: a board member within 48 hours at High; at Medium and Low they
    take effect after 24 hours' notice to the board, during which any board
    member may refuse. The association inbox (D171): its first connection
    (``inbox_first``, decided by ``save``: no inbox keys ever, a passing
    test, a fresh check) is one sysadmin's, live at once; later changes
    follow the email rule."""
    from core import approval_rules

    now = now or timezone.now()
    if pin_change:
        # Its approval rule (D181): by default two board members and 72 hours.
        needed = (
            approval_rules.approvals_needed(PIN_RULE)
            if approval_rules.needs_second(PIN_RULE)
            else _one_means_a_board_member(actor)
        )
        return (
            needed,
            approval_rules.wait_hours(PIN_RULE),
            now + datetime.timedelta(days=PIN_CHANGE_EXPIRY_DAYS) if needed else None,
        )
    if service.key == STRIPE and stripe_step(values) in (STRIPE_FIRST, STRIPE_LIVE_ON):
        return 0, 0, None
    if service.key == INBOX and inbox_first:
        return 0, 0, None
    if not needs_board(service, actor):
        return 0, 0, None
    rule = rule_for(service)
    if approval_rules.needs_second(rule):
        return (
            approval_rules.approvals_needed(rule),
            approval_rules.wait_hours(rule),
            now + datetime.timedelta(hours=APPROVAL_HOURS),
        )
    if rule in BOARD_MEMBER_ROWS and _one_means_a_board_member(actor):
        return 1, approval_rules.wait_hours(rule), now + datetime.timedelta(hours=APPROVAL_HOURS)
    return 0, approval_rules.wait_hours(rule), None


# "One board member" (the owner's word, 2026-12-08) means a board member
# approves: on these rows a sysadmin who is not on the board never completes
# the change alone; one board member approves it (0.87.0 security review B2).
# Other service keys keep their notice instead (its row's note).
BOARD_MEMBER_ROWS = frozenset({STRIPE_RULE, BANK_RULE, PIN_RULE})


def _by_rule(service, rule, actor, needed, pin_change, step) -> str:
    """A change one board member makes alone because its row is set to "one
    board member" (not a fallback, not a one-sysadmin step such as Stripe's
    first keys): recorded by name and emailed to the board (0.87.0 security
    review B4). The page asked the fresh check (D93)."""
    from core import approval_rules

    if needed or not getattr(service, "approval", False):
        return ""
    if not pin_change and not needs_board(service, actor):
        return ""
    if step in (STRIPE_FIRST, STRIPE_LIVE_ON):
        return ""
    if approval_rules.needs_second(rule) or not approval_rules._board(actor):
        return ""
    return approval_rules.BASIS_RULE


def _one_means_a_board_member(actor) -> int:
    """1 when the actor is not on the board (one board member must approve),
    else 0 (the board member who made it, with the page's fresh check)."""
    from core import approval_rules

    return 0 if approval_rules._board(actor) else 1


def needs_board(service: Service, actor) -> bool:
    """Whether a change waits for a board member who did not make it (D93).
    SimpleFIN always; Stripe for a change of existing keys (D135). Email and
    Gemini (review EXP-001, 0.44.0) too,
    except while nobody else could approve: until another board member has
    signed up with a second factor, the first officer sets up email alone, as
    the install needs (invitations go by email), and the page says so."""
    if not service.approval:
        return False
    if service.pinned:
        return True
    return _other_approver_exists(actor)


def fresh_mfa_ok(request) -> bool:
    from core import fresh_mfa

    return fresh_mfa.is_fresh(request)


def _other_approver_exists(actor) -> bool:
    from allauth.mfa.models import Authenticator

    from community.services import board_user_ids

    others = [u for u in board_user_ids() if u != getattr(actor, "pk", None)]
    return Authenticator.objects.filter(
        user_id__in=others,
        type__in=(Authenticator.Type.TOTP, Authenticator.Type.WEBAUTHN),
    ).exists()


@sensitive_variables("new", "current", "fallbacks")
def make_vendor_key(actor, *, rotate: bool = False, request=None):
    """Make the vendor document key in the portal (D79, D93): 48 random bytes,
    nothing typed or shown. ``rotate`` keeps the current key (and the older
    ones) as fallbacks and re-encrypts stored documents in the background."""
    from core.locks import lock
    from core.models import CredentialChange

    refused = None
    with transaction.atomic():
        # One at a time, reading the keys afresh under the lock: two rotations at once
        # would each keep only the older key and lose the files sealed in between
        # (BUG-007; CodeRabbit sweep signin-security F021).
        lock(CredentialChange, "vendor_key")
        forget()
        try:
            return _new_vendor_key(actor, rotate=rotate, request=request)
        except CredentialError as exc:
            refused = exc  # raised once this commits, so the refusal's audit row stays
    raise refused


@sensitive_variables("new", "current", "fallbacks")
def _new_vendor_key(actor, *, rotate: bool, request):
    import secrets

    current = get("VENDOR_DOCUMENT_KEY") or ""
    if current and not rotate:
        raise CredentialError("A vendor document key is already set: use Rotate to replace it.")
    if rotate and not current:
        raise CredentialError("There is no key to rotate yet: make one first.")
    new = secrets.token_urlsafe(48)
    fallbacks = []
    # Every vendor key the portal or the server ever held stays a fallback, so
    # a key removed or replaced earlier still opens the files it sealed
    # (review BUG-003, 0.44.0).
    for old in [
        current,
        *(get("VENDOR_DOCUMENT_KEY_FALLBACKS") or []),
        *_vendor_key_history(),
        _server_value("VENDOR_DOCUMENT_KEY") or "",
        *(_server_value("VENDOR_DOCUMENT_KEY_FALLBACKS") or []),
    ]:
        if old and old not in fallbacks and old != new:
            fallbacks.append(old)
    values = {"VENDOR_DOCUMENT_KEY": new}
    if fallbacks:
        values["VENDOR_DOCUMENT_KEY_FALLBACKS"] = ",".join(fallbacks)
    change = save(actor, "vendor_key", values, request=request)
    _audit("system.vendor_key_made", actor, request, change_id=change.pk, rotated=rotate)
    if rotate:

        def queue():
            from core.tasks import reencrypt_vendor_documents

            reencrypt_vendor_documents.defer()

        transaction.on_commit(queue)
    return change


@sensitive_variables("public", "private")
def make_push_keys(actor, *, rotate: bool = False, request=None):
    """Make the push notification (VAPID) key pair in the portal (D136):
    generated here, the private key sealed for the background worker alone
    (D-KEYS), the public key shown. ``rotate`` replaces a pair in use: every
    device's subscription was made for the old public key, so they are
    removed and each person turns push on again (the page warns first)."""
    from comms import webpush

    forget()
    # Web cannot open the private key (worker only, D-KEYS): whether one is set.
    current = is_set("VAPID_PRIVATE_KEY")
    if current and not rotate:
        raise CredentialError("Push keys are already set: use Rotate to replace them.")
    if rotate and not current:
        raise CredentialError("There are no push keys to rotate yet: make them first.")
    public, private = webpush.generate_vapid_keys()
    change = save(
        actor,
        "push",
        {"VAPID_PRIVATE_KEY": private, "VAPID_PUBLIC_KEY": public},
        request=request,
    )
    removed = 0
    if rotate:
        from comms.models import PushSubscription

        removed, _ = PushSubscription.objects.unscoped("push keys rotated (D136)").delete()
    _audit(
        "system.push_keys_made",
        actor,
        request,
        change_id=change.pk,
        rotated=rotate,
        devices_removed=removed,
    )
    return change


@sensitive_variables("out", "value")
def _vendor_key_history() -> list[str]:
    """Every vendor document key a change that took effect ever held."""
    from core.models import CredentialValue

    active = {cs.change.pk for cs in state().changes if cs.state == ACTIVE}
    out: list[str] = []
    for v in CredentialValue.objects.filter(
        change__service="vendor_key",
        name__in=("VENDOR_DOCUMENT_KEY", "VENDOR_DOCUMENT_KEY_FALLBACKS"),
        cleared=False,
    ).order_by("id"):
        if v.change_id not in active:
            continue
        try:
            value = open_value(v)
        except Unreadable:
            continue
        out.extend(p for p in value.split(",") if p)
    return out


def clear(actor, service_key: str, *, request=None, from_server: bool = False):
    """Remove the portal's values for a service: the server's .env applies
    again. Review fixes (0.44.0): only the names this service saved are
    removed (BUG-005); a removal on a service that needs the board waits for
    a board member who did not make it, like a save (BUG-002 / SEC-002); a
    pinned service's .env fallback must be for the pinned account; the vendor
    document key is never removed while vendor documents are held (BUG-003 /
    EXP-003). ``from_server``: the server operator's ``clear_portal_keys``
    command (root on the server already controls .env): at once, audited,
    and the board told through the server's own settings."""
    from core.models import CredentialChange, CredentialValue

    _require(actor, "system.manage_keys")
    service = BY_KEY.get(service_key)
    if service is None:
        raise CredentialError("Unknown service.")
    if getattr(actor, "pk", None) and _rate_limited(actor):
        raise CredentialError("Too many changes in the last hour. Try again later.")
    before = snapshot()
    # The operator's command takes out everything the service saved.
    names = portal_names(service_key) if from_server else removable_names(service_key)
    named = _named_values(service, before)
    if not names:
        raise CredentialError(f"Nothing is saved in the portal for {service.label}.")
    if service.key == "vendor_key":
        from operations.vendor_onboarding import stored_document_count

        held = stored_document_count()
        if held:
            _audit(
                "system.credential_refused",
                actor,
                request,
                "denied",
                service=service_key,
                reason="documents_held",
            )
            raise CredentialError(
                f"{held} vendor document(s) are encrypted under this key, so it cannot be "
                "removed: they could no longer be opened. Rotate it instead."
            )
    current_pin = pin(service_key)
    if service.pinned and current_pin and not from_server:
        _check_server_fallback(service, current_pin, actor, request)
    if not from_server:
        _check_method_removal(service, actor, request)
    from core import approval_rules

    rule = rule_for(service)
    needed, wait, expires = 0, 0, None
    if not from_server:
        needed, wait, expires = board_terms(service, actor)
    alone = (needed > 0 or wait > 0) and approval_rules.fallback(rule, actor, request)
    by_rule = "" if (alone or from_server) else _by_rule(service, rule, actor, needed, False, "")
    if alone:
        needed, wait, expires = 0, 0, None
    with transaction.atomic():
        change = CredentialChange.objects.create(
            service=service_key,
            kind=CredentialChange.Kind.CLEAR,
            requested_by=actor if getattr(actor, "pk", None) else None,
            approvals_needed=needed,
            wait_hours=wait,
            expires_at=expires,
        )
        if alone or by_rule:
            approval_rules.record_alone(
                rule, actor, request, "credentials.clear", change, basis=alone or by_rule
            )
        for name in names:
            CredentialValue.objects.create(change=change, name=name, cleared=True)
        _audit(
            "system.credential_cleared",
            actor,
            request,
            service=service_key,
            change_id=change.pk,
            waits_for_board=needed > 0 or wait > 0,
            from_server=from_server,
            **{k: v for k, v in named.items() if k == "old_value"},
        )
        if wait and not needed:
            subject = f"Notice: removing the {service.label} keys"
            body = (
                f"{_name(actor)} asked to remove the keys saved in the portal for "
                f"{service.label} on {_when(change.requested_at)}. It takes effect after "
                f"{wait} hours unless a board member refuses it before then."
            )
        elif needed:
            subject = f"Approval needed: removing the {service.label} keys"
            body = (
                f"{_name(actor)} asked to remove the keys saved in the portal for "
                f"{service.label} on {_when(change.requested_at)}; the server's own settings, "
                f"if any, would apply again. It takes effect once another board member "
                f"approves it, within {APPROVAL_HOURS} hours; otherwise it lapses."
            )
        else:
            subject = f"{service.label}: the keys saved in the portal were removed"
            body = (
                f"{_name(actor)} removed the keys saved in the portal for {service.label}"
                f"{' on the server' if from_server else ''}. The server's own settings, if "
                "any, apply again."
            )
            if service.key == "payments_live":
                # The server's settings never switch live payments on (#480 SIR-517).
                was_on = _live_was_on(before)
                subject = f"Live payments {'switched' if was_on else 'stay'} off: {service.label}"
                body = (
                    f"{_name(actor)} removed the saved Allow live payments choice"
                    f"{' on the server' if from_server else ''}. "
                    + (
                        "No new online or automatic payment can start until a sysadmin "
                        "switches live payments on again. If you did not expect this, contact "
                        "the sysadmin and the board."
                        if was_on
                        else "Live payments were off already, so nothing changes for owners."
                    )
                )
        # The notice goes through the settings in effect before the change,
        # except the server operator's removal, which restores the server's.
        notice_state = None if from_server else before
        transaction.on_commit(forget)
        transaction.on_commit(lambda: _tell_board(subject, body, change, before=notice_state))
    forget()
    return change


def _check_server_fallback(service: Service, current_pin: str, actor, request) -> None:
    """Removing a pinned service's portal keys falls back to the server's
    .env: refuse unless that is nothing or a key for the pinned account."""
    if not any(server_set(f.name) for f in service.fields if f.required):
        return  # nothing on the server: the service is simply switched off
    if not all(opens_here(f.name) for f in service.fields if f.required):
        # D-KEYS: the server's own key is the worker's alone, so web cannot
        # test which account it belongs to: fail closed, nothing removed.
        _audit(
            "system.credential_refused",
            actor,
            request,
            "denied",
            service=service.key,
            reason="server_worker_only",
        )
        raise CredentialError(
            f"The server's own {service.label} settings would apply after this, and only the "
            f"background worker can open them, so the portal cannot check that they belong to "
            f"the pinned {service.pinned.lower()}. Nothing was removed. Ask the server's "
            "administrator to remove them from the server's settings first, or save a new key here."
        )
    from core import credential_checks

    result = credential_checks.run_server(service.key)
    if result.ok and result.account_ref == current_pin:
        return
    _audit(
        "system.credential_refused",
        actor,
        request,
        "denied",
        service=service.key,
        reason="server_other_account" if result.ok else "server_untested",
    )
    raise CredentialError(
        f"The server's own {service.label} settings would apply after this, and "
        + (
            f"they belong to a different {service.pinned.lower()} than the pinned one"
            if result.ok
            else "the test of them failed"
        )
        + ", so nothing was removed. Fix the server's settings first, or save a new key here."
    )


def _alone_in_setup(actor, change, request) -> bool:
    """The requester approving their own change: only in initial setup mode,
    as a board member with a fresh second factor (D112)."""
    from core import approval_rules

    if change.service == "stripe" and settings.DEPLOYMENT_STAGE == "production":
        from core import setup_mode

        if setup_mode.reopened():
            # As setup_mode.refuse_live_keys: never one person's, for a
            # change saved before setup mode was reopened too.
            return False
    return getattr(actor, "pk", None) == change.requested_by_id and bool(
        approval_rules.fallback(_change_rule(change), actor, request)
    )


def _change_rule(change) -> str:
    service = BY_KEY.get(change.service)
    if service is None:
        return SERVICE_RULE
    return rule_for(service, pin_change=change.kind == "pin_change")


def change_state(change) -> ChangeState:
    for cs in state().changes:
        if cs.change.pk == change.pk:
            return cs
    forget()
    for cs in state().changes:
        if cs.change.pk == change.pk:
            return cs
    raise CredentialError("Unknown change.")


IN_PERSON_WORDS = (
    "Confirm a Stripe key change only after checking it in person with the sysadmin who made "
    'it: check "I confirmed this change in person", then confirm it\'s you.'
)


def needs_in_person(change) -> bool:
    """A Stripe key change confirmed by a board member (D135)."""
    return change.service == STRIPE and change.kind == "set" and change.approvals_needed > 0


def decide(actor, change, decision: str, *, request=None, confirmed_in_person: bool = False):
    """A board member approves or refuses a waiting change, or its requester
    cancels it. Nobody approves their own change (D65). Until it takes effect
    a change can be refused (any board member who has not decided on it and
    did not make it) or cancelled (its requester): a pin move in its waiting
    period too (review BUG-001, 0.44.0). The notice goes through the settings
    in effect before the decision (review EXP-001)."""
    from core import conflicts
    from core.models import CredentialDecision

    before = snapshot()
    cs = change_state(change)
    if decision == "approve" and cs.state != PENDING:
        raise CredentialError(f"This change is not waiting for a decision ({cs.words.lower()}).")
    if cs.state not in OPEN_STATES:
        raise CredentialError(f"This change can no longer be decided ({cs.words.lower()}).")
    service = BY_KEY[change.service]
    if (
        decision == "approve"
        and service.pinned
        and change.kind == "set"
        and change.account_ref
        and pin(change.service)
        and change.account_ref != pin(change.service)
    ):
        raise CredentialError(
            f"The pinned {service.pinned.lower()} has moved since this key was saved, so it "
            "cannot be approved: it would not be used."
        )
    if decision == "cancel":
        if getattr(actor, "pk", None) != change.requested_by_id:
            raise CredentialError("Only the person who made the change can cancel it.")
        _require(actor, "system.manage_keys")
    elif decision == "approve" and _alone_in_setup(actor, change, request):
        _require(actor, "system.approve_keys")
    elif decision in ("approve", "reject"):
        _require(actor, "system.approve_keys")
        conflicts.refuse(
            actor,
            change,
            area="credentials",
            action=decision,
            request=request,
            error=CredentialError,
            message="You made this change, so another board member has to decide on it.",
        )
        if CredentialDecision.objects.filter(change=change, by=actor).exists():
            raise CredentialError("You have already decided on this change.")
        if decision == "approve" and needs_in_person(change):
            # D135: the tick, and a fresh passkey or app check on the page.
            if not confirmed_in_person:
                raise CredentialError(IN_PERSON_WORDS)
            if request is not None and not fresh_mfa_ok(request):
                from core import fresh_mfa

                raise CredentialError(fresh_mfa.confirm_words(request))
    else:
        raise CredentialError("Unknown decision.")
    from core import approval_rules

    rule = _change_rule(change)
    alone = decision == "approve" and approval_rules.fallback(rule, actor, request)
    with transaction.atomic():
        # Aikido #46: one decision at a time per change (append-only: an
        # advisory lock), and its state judged again under it, so a refusal
        # or cancel never lands after an approval made the change active.
        from core.locks import lock

        lock(type(change), change.pk)
        forget()
        now = change_state(change)
        if decision == "approve" and now.state != PENDING:
            raise CredentialError(
                f"This change is not waiting for a decision ({now.words.lower()})."
            )
        if now.state not in OPEN_STATES:
            raise CredentialError(f"This change can no longer be decided ({now.words.lower()}).")
        row = CredentialDecision.objects.create(change=change, decision=decision, by=actor)
        if alone:
            approval_rules.record_alone(
                rule, actor, request, "credentials.approve", change, basis=alone
            )
        _audit(
            "system.credential_decided",
            actor,
            request,
            service=change.service,
            change_id=change.pk,
            decision=decision,
            in_person=bool(confirmed_in_person and decision == "approve"),
        )
        transaction.on_commit(forget)
    forget()
    after = change_state(change)
    words = {"approve": "approved", "reject": "refused", "cancel": "canceled"}[decision]
    body = (
        f"{_name(actor)} {words} the change of {service.label} made by "
        f"{_name(change.requested_by)} on {_when(change.requested_at)}."
    )
    if after.state == ACTIVE:
        body += (
            " It is saved, but no payment can be taken with it while live payments are off."
            if service.key == "stripe" and live_key_held()
            else " It is now in use."
        )
    elif after.state == WAITING:
        body += f" It takes effect on {_when(after.active_at)} (the waiting period)."
    elif after.state == PENDING and decision == "approve":
        body += " It needs one more board member's approval."
    _tell_board(f"{service.label}: change {words}", body, change, before=before)
    return row


# --- Board notices (names only, never a value) --------------------------------------------


def _name(user) -> str:
    if user is None:
        return "The system"
    if not getattr(user, "pk", None):
        return "The server operator"
    try:
        from core.people import display_name

        return display_name(user)
    except Exception:  # a name is only a courtesy here
        return "A sysadmin"


def _when(at) -> str:
    return timezone.localtime(at).strftime("%b %-d, %Y at %-I:%M %p")


def _tell_board(subject: str, body: str, change, *, before: State | None = None) -> None:
    """Email the board. ``before``: the settings in effect before the change,
    so a change of the email relay never carries its own notice (review
    EXP-001 / SEC-004, 0.44.0); recent changes also show on System status and
    in the board's My items, so the notice does not rest on email alone."""
    from django.urls import reverse

    from comms.notify import mail_board
    from community.services import board_emails

    link = settings.PORTAL_BASE_URL + reverse("keys_change", args=[change.pk])
    try:
        with as_of(before):
            mail_board(
                board_emails(),
                subject=subject,
                body=f"{body}\n\nSee the change: {link}",
                urgent=True,  # a key change is a security alert (D133)
            )
    except Exception as exc:  # the change stands; only the notice failed
        logger.warning("credentials.board_not_told", extra={"exc_type": type(exc).__name__})


def _tell_board_saved(
    change,
    service,
    actor,
    before: State | None = None,
    *,
    step: str = "",
    sole: bool = False,
    inbox_first: bool = False,
) -> None:
    from payments import providers

    names = ", ".join(sorted(f.label for f in service.fields if _in_change(change, f.name)))
    chosen = bool(service.method) and _in_change(change, "EMAIL_PROVIDER")
    what = "setting" if service.audit_values else "key"
    subject = f"{what.capitalize()} changed: {service.label}"
    if names:
        body = (
            f"{service.label} ({names}) was changed by {_name(actor)} on "
            f"{_when(change.requested_at)}."
        )
        if chosen:
            body += f" It was also chosen as the way the portal sends email ({service.label})."
    else:
        subject = f"Email sending method: {service.label}"
        body = (
            f"{_name(actor)} chose {service.label} as the way the portal sends email on "
            f"{_when(change.requested_at)}. The other method's keys are kept but not used."
        )
    if service.audit_values and names:
        old = _named_values(service, before)["old_value"] if before is not None else ""
        new = "; ".join(
            v.shown for v in change.values.filter(cleared=False).order_by("name") if v.shown
        )
        body += f" It is now \u201c{new}\u201d" + (f" (was \u201c{old}\u201d)." if old else ".")
    if change.saved_anyway:
        body += " Its test failed and it was saved anyway."
    if change.kind == "pin_change":
        subject = f"Approval needed: change of the pinned {service.pinned.lower()}"
        body += (
            f" It moves the pinned {service.pinned.lower()} to one ending "
            f"{change.account_ref[-4:]}. It needs {change.approvals_needed} board members' "
            f"approval (not the person who made it) within {PIN_CHANGE_EXPIRY_DAYS} days and then "
            f"takes effect {change.wait_hours} hours after it was made at the earliest. If you "
            "did not expect this, refuse it."
        )
    elif step == STRIPE_CHANGE and change.approvals_needed:
        # D135: told at once, so a board member who did not expect it acts.
        subject = f"Unusual activity: confirm in person: {service.label} key change"
        body += (
            f" Changing existing {service.label} keys needs one other board member (not "
            f"{_name(actor)}) to confirm it in person with them: check with {_name(actor)} "
            "face to face or by a call you place to them, then open the change, check that you "
            "confirmed it in person and confirm it's you with your passkey or authenticator app. "
            f"It goes live at once on that confirmation; without one it lapses in "
            f"{APPROVAL_HOURS} hours. If you did not expect this, refuse it."
        )
        if providers.live_payments_wait():
            body += " Live payments are off, so no payment is taken until they are switched on."
    elif step in (STRIPE_FIRST, STRIPE_LIVE_ON) and live_key_held():
        # D-LIVE-KEY-EARLY: saved ahead, with Allow live payments off.
        subject = f"Live key saved, not in use yet: {service.label}"
        body += (
            f" It is a live Stripe key for the account ending {change.account_ref[-4:]}, which is "
            f"now pinned. {providers.waits_words()} The board is told when live payments are "
            "switched on. If you did not expect this, contact the sysadmin and the board."
        )
    elif step == STRIPE_LIVE_ON:
        subject = f"Live payments switched on: {service.label}"
        body += (
            " This switches online payments from test mode to live payments: owners' payments "
            f"now go to the pinned Stripe account (ending {change.account_ref[-4:]}). One "
            "sysadmin may do this with a fresh passkey or app check; it took effect at once. If "
            "you did not expect this, contact the sysadmin and the board."
        )
    elif (
        service.key == "payments_live"
        and change.values.filter(name="PAYMENTS_LIVE_ALLOWED", shown="true").exists()
    ):
        subject = f"Live payments switched on: {service.label}"
        body += (
            " Owners' payments can now be real money: at once if a live Stripe key is "
            "already in use, otherwise as soon as one is. One "
            "sysadmin may do this with a fresh passkey or app check; it took effect at "
            "once. If you did not expect this, contact the sysadmin and the board."
        )
    elif service.key == "payments_live" and not _live_was_on(before):
        subject = f"Live payments stay off: {service.label}"
        body += " Live payments were off already, so nothing changes for owners."
    elif service.key == "payments_live":
        subject = f"Live payments switched off: {service.label}"
        body += (
            " No new online or automatic payment can start. A Stripe payment page an owner "
            "already opened can still be paid for up to 24 hours, and the portal records nothing "
            "from Stripe until live payments are on again. If you did not expect this, contact "
            "the sysadmin and the board."
        )
    elif inbox_first:
        subject = f"Connected: {service.label} (first connection)"
        body += (
            f" This is the {service.label.lower()}'s first connection, so one sysadmin set it "
            "up with a fresh passkey or app check after its connection test passed, and it is "
            "in use at once: replies to portal emails now go to the reply address it names. "
            "Any later change of the inbox's login, password, server, folder or reply address "
            "follows the board's rule for email keys at the security level. If you did not "
            "expect this, contact the sysadmin and the board."
        )
    elif step == STRIPE_FIRST:
        cfg = providers.config()
        if cfg.available and cfg.livemode:
            subject = f"Live payments switched on: {service.label}"
            body += " It is a live key and live payments are allowed: owners' payments are real."
        body += (
            " These are the association's first Stripe keys, so one sysadmin set them up and "
            f"they are in use at once; the Stripe account ending {change.account_ref[-4:]} is "
            "now pinned. Any later change of these keys needs another board member to confirm it."
        )
    elif sole:
        body += (
            " It took effect at once: no other board member has a second factor yet to confirm "
            "it, so it was approved alone (as in initial setup mode) with a fresh passkey or app "
            "check."
        )
    elif change.wait_hours and not change.approvals_needed:
        subject = f"Notice: {service.label} {what} changed"
        body += (
            f" It takes effect after {change.wait_hours} hours unless a board member refuses "
            "it before then. If you did not expect this, refuse it."
        )
    elif change.approvals_needed:
        subject = f"Approval needed: {service.label} {what}"
        body += (
            f" It takes effect once another board member approves it, within {APPROVAL_HOURS} "
            "hours; otherwise it lapses. If you did not expect this, refuse it."
        )
    elif service.approval:
        from core import setup_mode

        if setup_mode.approved_alone(change):
            body += (
                " It took effect at once: a board member approved it alone in initial setup "
                "mode with a fresh passkey or app check."
            )
        else:
            body += (
                " It took effect at once because no other board member has signed in with a "
                "second factor yet to approve it."
            )
    if (
        service.key == "stripe"
        and not change.approvals_needed
        and live_key_held()
        and step not in (STRIPE_FIRST, STRIPE_LIVE_ON)  # said above for those
    ):
        body += f" {providers.waits_words()}"
    _tell_board(subject, body, change, before=before)


def _live_was_on(before: State | None) -> bool:
    """Whether live payments were allowed before a change of Allow live payments."""
    from payments import providers

    with as_of(before):
        return providers.live_allowed()


def _in_change(change, name) -> bool:
    return change.values.filter(name=name).exists()


# --- What the page shows ------------------------------------------------------------------


def overview(service: Service) -> dict:
    st = state()
    rows = []
    for f in service.fields:
        if f.kind == TEST_ONLY:
            continue
        cur = st.values.get(f.name)
        src = "portal" if cur else ("server" if server_set(f.name) else "")
        rows.append(
            {
                "field": f,
                "set": bool(cur and not cur.unreadable) or src == "server",
                "source": src,
                "unreadable": bool(cur and cur.unreadable),
                # Sealed for the background worker only (D-KEYS).
                "worker_only": bool(cur and cur.worker_only),
                "last4": cur.last4 if cur else "",
                "shown": (cur.shown if cur else ("" if f.secret else _server_shown(f))),
                "change": cur.change if cur else None,
            }
        )
    history = [cs for cs in st.changes if cs.change.service == service.key]
    history.reverse()
    last_test = next((cs.change for cs in history if cs.change.test_ok is not None), None)
    in_portal = all(r["set"] for r in rows if r["field"].required)
    # Ubuntu Pro / Livepatch may have been set up on the server itself (when the host was
    # hardened): the agent reports it attached with Livepatch on, so it counts as set up.
    on_server = False
    if service.key == "livepatch" and not in_portal:
        from core import credential_checks

        on_server = credential_checks.livepatch_state()["label"] == "on"
    return {
        "service": service,
        "rows": rows,
        "configured": in_portal or on_server,
        "on_server_only": on_server,
        # Only what this service saved (the other email service's sender is not "here").
        "any_portal": bool(removable_names(service.key)),
        "unreadable": any(r["unreadable"] for r in rows),
        "pending": [cs for cs in history if cs.state in (PENDING, WAITING)],
        "history": history[:10],
        "last_test": last_test,
        "pin": st.pins.get(service.key, ""),
    }


def recent_changes(days: int = 14, limit: int = 10) -> list[ChangeState]:
    """Key changes of the last ``days`` days and every one still open, newest
    first: System status shows them (review EXP-001, 0.44.0), so a change is
    seen in the portal whatever happened to its email."""
    since = timezone.now() - datetime.timedelta(days=days)
    rows = [
        cs for cs in state().changes if cs.state in OPEN_STATES or cs.change.requested_at >= since
    ]
    rows.sort(key=lambda cs: (cs.change.requested_at, cs.change.pk), reverse=True)
    return rows[:limit]


def board_items(user) -> list:
    """My items for a board member: key changes that are still open and
    that this person may refuse or approve (not their own, not decided)."""
    from core import conflicts, policy
    from core.models import CredentialDecision

    if not policy.can(user, "system.approve_keys"):
        return []
    from django.urls import reverse

    from core.my_items import Item

    open_ = [cs for cs in state().changes if cs.state in OPEN_STATES]
    if not open_:
        return []
    decided = set(CredentialDecision.objects.filter(by=user).values_list("change_id", flat=True))
    items = []
    for cs in open_:
        c = cs.change
        if c.pk in decided or conflicts.own_matter(user, c):
            continue
        service = BY_KEY.get(c.service)
        label = service.label if service else c.service
        decision = ()
        if cs.state == PENDING:
            title, detail, due = (
                f"Key change: {label}",
                "Needs a board member's approval",
                timezone.localdate(c.expires_at) if c.expires_at else None,
            )
            # Decisions waiting for you (D134): decided on its own page.
            decision = ("key_change", c.pk)
        else:
            title, detail, due = (
                f"Key change: {label}",
                f"Approved; takes effect {_when(cs.active_at)} unless refused",
                timezone.localdate(cs.active_at) if cs.active_at else None,
            )
        items.append(
            Item(
                "Keys and connections",
                title,
                detail,
                reverse("keys_change", args=[c.pk]),
                "warning",
                due,
                nav="",
                icon="key",
                decision=decision,
            )
        )
    return items


def _server_value(name: str):
    if name == "EMAIL_SECURITY":
        if getattr(settings, "EMAIL_USE_SSL", False):
            return "ssl"
        return "tls" if getattr(settings, "EMAIL_USE_TLS", False) else ""
    return getattr(settings, name, "")


def _server_shown(f: Field) -> str:
    value = _server_value(f.name)
    if f.name == "PAYMENTS_LIVE_ALLOWED":
        # Only the portal's own choice switches live payments on (#480 SIR-510).
        from payments import providers

        return (
            "holds live payments off, whatever is chosen here"
            if providers.server_brake()
            else "allows nothing by itself: live payments are off until Allowed is saved here"
        )
    return str(value)[:200] if value not in (None, "") else ""


def status(service_key: str) -> dict:
    """Configured or not, for the setup wizard (board): no values."""
    service = BY_KEY[service_key]
    info = overview(service)
    return {
        "label": service.label,
        "configured": info["configured"],
        "in_portal": info["any_portal"],
        "pending": bool(info["pending"]),
        "unreadable": info["unreadable"],
    }
