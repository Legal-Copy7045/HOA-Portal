"""The checks behind Keys and connections (D93): the format of what was typed
and a harmless test against the provider, run on the typed values (through
``credentials.candidate``) before anything is saved. Nothing here sends an
email, moves money or reads a message; no value reaches a log or the result.

Each test returns a ``TestResult``: ok, a short code, plain words and, for
Stripe and SimpleFIN, the provider account or host the key belongs to (the pin)."""

from __future__ import annotations

import base64
import functools
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from core import credentials, environment

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TestResult:
    ok: bool
    code: str
    words: str
    account_ref: str = ""


def passed(words: str, account_ref: str = "") -> TestResult:
    return TestResult(True, "ok", words, account_ref)


def failed(code: str, words: str) -> TestResult:
    return TestResult(False, code[:40], words)


_HOST = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")
_SENDER = re.compile(r"^[^<>\r\n]{0,80}<?[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+>?$")
# The mail server and bounce mailbox tests connect from inside the portal, so
# they reach public mail hosts only (review EXP-004, 0.44.0): no IP address,
# no internal name, the usual ports only, and a name must resolve to public
# addresses alone.
_INTERNAL_SUFFIXES = (".internal", ".local", ".localhost", ".lan", ".home.arpa", ".localdomain")
PORTS = {
    # Never 25: the outbound firewall (D101) drops it (relays take mail on
    # 587, 465 or 2525; no direct-to-MX sending), review BUG-001, 0.46.0.
    "EMAIL_PORT": frozenset({465, 587, 2525}),
    "BOUNCE_IMAP_PORT": frozenset({993}),
    "INBOX_IMAP_PORT": frozenset({993}),
}


def host_problem(host: str) -> str:
    """Why ``host`` may not be used as a mail or IMAP server ("" when it may)."""
    host = (host or "").strip().lower().rstrip(".")
    if not _HOST.match(host):
        return "is not a host name"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return "must be a host name, not an IP address"
    if host == "localhost" or host.endswith(_INTERNAL_SUFFIXES) or host.split(".")[-1].isdigit():
        return "must be a public host name"
    return ""


# Replaced in tests: host -> the addresses it resolves to.
def _resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]


resolve = _resolve


def public_addresses(host: str) -> list[str]:
    """The addresses ``host`` resolves to, if it resolves and only to public
    (global) ones; [] otherwise. Resolved once: the tests then connect to
    one of these very addresses (:func:`pinned_smtp`, :func:`pinned_imap`),
    so a second lookup cannot switch the connection to an internal one (DNS
    rebinding, review BUG-004 / EXP-003, 0.45.0)."""
    try:
        addresses = resolve(host)
    except (OSError, UnicodeError):
        return []
    if not addresses:
        return []
    checked = []
    for address in addresses:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return []
        if not ip.is_global or ip.is_multicast:
            return []
        checked.append(str(ip))
    return checked


def public_host(host: str) -> bool:
    """``host`` resolves, and only to public (global) addresses."""
    return bool(public_addresses(host))


def _connect(address: str, port: int, timeout, source_address=None) -> socket.socket:
    if timeout is not None and not timeout:
        raise ValueError("Non-blocking socket (timeout=0) is not supported")
    return socket.create_connection((address, port), timeout, source_address)


def _addresses(address) -> tuple[str, ...]:
    out = (address,) if isinstance(address, str) else tuple(address)
    if not out:
        raise ValueError("no checked address to connect to")
    return out


def _connect_any(addresses, port: int, timeout, source_address=None) -> socket.socket:
    """Connect to the first of the checked ``addresses`` that answers, in the
    order the name resolved (review BUG-004, 0.47.0: a relay's other
    addresses are tried when one is down, as socket.create_connection does
    for a host name). Only checked public addresses are ever passed in; the
    last failure is raised when none answers."""
    last: OSError | None = None
    for address in _addresses(addresses):
        try:
            return _connect(address, port, timeout, source_address)
        except OSError as exc:
            last = exc
    raise last  # type: ignore[misc]


def pinned_smtp(address, *, ssl: bool):
    """smtplib's SMTP (or SMTP_SSL) class that connects to the checked
    ``address`` (or the first of a list of checked addresses that answers)
    while keeping the host name for TLS (SNI and certificate checks, STARTTLS
    included: smtplib uses the name it was given)."""
    import smtplib

    base = smtplib.SMTP_SSL if ssl else smtplib.SMTP
    addresses = _addresses(address)

    class PinnedSMTP(base):
        def _get_socket(self, host, port, timeout):
            sock = _connect_any(addresses, port, timeout, self.source_address)
            if ssl:
                sock = self.context.wrap_socket(sock, server_hostname=self._host)
            return sock

    return PinnedSMTP


def pinned_imap(address):
    """imaplib.IMAP4_SSL that connects to the checked ``address`` (or the
    first of a list of checked addresses that answers); TLS verifies the host
    name it was given."""
    import imaplib

    addresses = _addresses(address)

    class PinnedIMAP(imaplib.IMAP4_SSL):
        def _create_socket(self, timeout):
            sock = _connect_any(addresses, self.port, timeout)
            return self.ssl_context.wrap_socket(sock, server_hostname=self.host)

    return PinnedIMAP


# --- Format checks (what was typed) -------------------------------------------------------


def _port_digits(value) -> bool:
    """ASCII digits only, at most five (review BUG-005, 0.47.0): str.isdigit()
    also accepts characters such as a superscript two that int() rejects."""
    return bool(_PORT_RE.fullmatch(str(value)))


_PORT_RE = re.compile(r"[0-9]{1,5}")


@sensitive_variables("values")
def validate(service_key: str, values: dict, *, merged: dict) -> list[str]:
    """Problems with the typed values, in words (never the values).
    ``merged``: the typed values over what is saved now."""
    problems: list[str] = []
    service = credentials.BY_KEY[service_key]
    for f in service.fields:
        v = values.get(f.name)
        if v in (None, ""):
            continue
        if f.kind == credentials.CHOICE and v not in {c for c, _ in f.choices}:
            problems.append(f"Choose one of the offered values for {f.label}.")
        if f.kind == credentials.INT and not (_port_digits(v) and 1 <= int(v) <= 65535):
            problems.append(f"{f.label} must be a port number.")
        elif f.name == "EMAIL_PORT" and int(v) == 25:
            problems.append(
                f"{f.label} 25 is blocked by the server's outbound firewall (no direct "
                "mail-server delivery): use your relay's submission port, 587 with "
                "STARTTLS, 465 with TLS, or 2525."
            )
        elif f.name in PORTS and int(v) not in PORTS[f.name]:
            allowed = ", ".join(str(p) for p in sorted(PORTS[f.name]))
            problems.append(f"{f.label} must be one of {allowed}.")
        # Files and values made by the portal (a PEM certificate) are checked by
        # their own test, not as typed text.
        typed = f.kind not in (credentials.FILE, credentials.GENERATED, credentials.LIST)
        if isinstance(v, str) and len(v) > f.max_length and typed:
            problems.append(f"{f.label} is too long.")
        if isinstance(v, str) and ("\n" in v or "\r" in v) and typed:
            problems.append(f"{f.label} may not contain a line break.")
    docupost_token = values.get("DOCUPOST_API_TOKEN")
    if docupost_token:
        from comms.docupost import TOKEN_RE as DOCUPOST_TOKEN_RE

        if not DOCUPOST_TOKEN_RE.match(docupost_token):
            problems.append("That is not a DocuPost API token (letters, digits and - _ . only).")
    postgrid_key = values.get("POSTGRID_API_KEY")
    if postgrid_key:
        from comms.postgrid import KEY_RE as POSTGRID_KEY_RE

        if not POSTGRID_KEY_RE.match(postgrid_key):
            problems.append("That is not a PostGrid API key (test_sk_... or live_sk_...).")
        elif postgrid_key.startswith("live_") and environment.mail_live_refused():
            problems.append(environment.LIVE_MAIL_REFUSED)
    c2m_user = values.get("CLICK2MAIL_USERNAME")
    if c2m_user:
        from comms.click2mail import USERNAME_RE as C2M_USERNAME_RE

        if not C2M_USERNAME_RE.match(c2m_user):
            problems.append(
                "That is not a Click2Mail user name (letters, digits and . _ @ + - only)."
            )
    if values.get("CLICK2MAIL_ENVIRONMENT") == "production" and environment.mail_live_refused():
        problems.append(environment.CLICK2MAIL_LIVE_REFUSED)
    key = values.get("SMTP2GO_API_KEY")
    if key:
        from comms.smtp2go import KEY_RE

        if not KEY_RE.match(key):
            problems.append("That is not an SMTP2Go API key (api- and letters/digits).")
    if any(values.get(n) for n in ("SES_REGION", "SES_ACCESS_KEY_ID", "SES_SECRET_ACCESS_KEY",
                                    "SES_CONFIGURATION_SET", "SES_QUEUE_URL")):  # fmt: skip
        problems.extend(_ses_format(values))
    if values.get("DEFAULT_FROM_EMAIL") and not _SENDER.match(values["DEFAULT_FROM_EMAIL"]):
        problems.append('The sender must look like "Name <address@domain>".')
    for name in ("EMAIL_HOST", "BOUNCE_IMAP_HOST"):
        problem = host_problem(values[name]) if values.get(name) else ""
        if problem:
            problems.append(f"{credentials.FIELDS[name].label} {problem}.")
    retype = credentials.secrets_to_retype(service_key, values)
    if retype:
        problems.append(credentials._retype_words(retype))
    stripe = values.get("STRIPE_SECRET_KEY")
    if stripe:
        if stripe.startswith("sk_"):
            problems.append(
                "That is a full secret key (sk_...). Only a restricted key (rk_...) with the "
                'rights in the runbook ("Online payments (Stripe)") is accepted.'
            )
        elif not re.match(r"^rk_(test|live)_[A-Za-z0-9]{10,}$", stripe):
            problems.append("That is not a Stripe restricted key (rk_...).")
        elif stripe.startswith("rk_live_") and environment.stripe_live_refused():
            problems.append(environment.LIVE_STRIPE_REFUSED)
        elif stripe.startswith("rk_live_") and settings.DEPLOYMENT_STAGE != "production":
            problems.append("This is not the production portal: use a test key (rk_test_...).")
        elif (
            stripe.startswith("rk_test_")
            and settings.DEPLOYMENT_STAGE == "production"
            and not environment.is_test()
        ):
            problems.append("Test keys are refused in production.")
    for entry, (provider, name) in credentials.BANK_FEED_CREDENTIALS.items():
        typed = values.get(name)
        if not typed or entry != service_key:
            continue
        if provider == "simplefin":
            problems += _simplefin_format(typed)
            from ledger.bankfeeds import simplefin

            # The test box (D132): only the SimpleFIN demo bridge.
            if not environment.bank_environment_allowed(simplefin.host_of(typed)):
                problems.append(environment.LIVE_BANK_REFUSED)
        else:
            problems += _stripe_fa_format(typed)
            # The test box (D132): Stripe test keys only, financial accounts too.
            if environment.stripe_live_refused() and "_live_" in typed:
                problems.append(environment.LIVE_STRIPE_REFUSED)
    problems += _d136_problems(service_key, values, merged)
    model = values.get("GEMINI_MODEL")
    if model:
        from core import ai

        if not ai.valid_model(model):
            problems.append(
                "The model id may use only letters, digits, dots, dashes and underscores "
                "(at most 64, starting with a letter or digit), e.g. gemini-flash-lite-latest."
            )
    return problems


@sensitive_variables("value")
def _simplefin_format(value: str) -> list[str]:
    """A Setup Token (typed on the page) or an Access URL (the server's .env
    fallback): readable, and for the SimpleFIN Bridge host only."""
    from ledger.bankfeeds import simplefin

    try:
        if simplefin.looks_like_access_url(value):
            simplefin.parse_access_url(value)
        else:
            simplefin.decode_setup_token(value)
    except simplefin.SimpleFINError as exc:
        return [str(exc)]
    return []


@sensitive_variables("value")
def _stripe_fa_format(value: str) -> list[str]:
    """A Stripe financial account key (D148): a restricted key, in the mode
    this server allows (test keys off production, live keys in production
    and never in setup mode)."""
    from ledger.bankfeeds import stripe_fa

    code = stripe_fa.key_problem(value)
    if code == "live_in_setup_mode":
        return []  # refused on save by setup_mode, with its own words
    return [stripe_fa.WORDS[code]] if code else []


def pem_upload_b64(upload, *, max_bytes: int = 20_000) -> str:
    """A small uploaded PEM file as base64 (for a FILE setting).
    Read in the request, never stored as a file."""
    if upload is None:
        return ""
    if upload.size > max_bytes:
        raise credentials.CredentialError("That file is too large for a certificate or key.")
    data = upload.read(max_bytes + 1)
    if b"-----BEGIN" not in data:
        raise credentials.CredentialError("Upload a .pem file.")
    return base64.b64encode(data).decode()


# --- Tests against the provider -----------------------------------------------------------


def _smtp2go() -> TestResult:
    from comms import smtp2go

    cfg = smtp2go.config()
    if not cfg.configured:
        return failed(cfg.code or "not_configured", cfg.problem)
    try:
        smtp2go.check_key()
    except smtp2go.Smtp2goError as exc:
        return failed(exc.code, f"SMTP2Go: {exc.words}.")
    return passed(f"SMTP2Go ({cfg.host}) accepted the key; no email was sent.")


def _ses_format(values: dict) -> list[str]:
    """Amazon SES's values, checked before any call (the ones typed; the
    saved ones fill the gaps)."""
    from comms import ses

    def value(name):
        return str(values.get(name) or credentials.get(name) or "").strip()

    out = []
    region = value("SES_REGION").lower()
    if region and not ses.REGION_RE.match(region):
        out.append("The region must look like us-east-1.")
    key_id = values.get("SES_ACCESS_KEY_ID")
    if key_id and not ses.KEY_ID_RE.match(key_id.strip()):
        out.append("That is not an AWS access key ID (AKIA and 16 capital letters or digits).")
    secret = values.get("SES_SECRET_ACCESS_KEY")
    if secret and not ses.SECRET_RE.match(secret.strip()):
        out.append("That is not an AWS secret access key (40 characters).")
    config_set = values.get("SES_CONFIGURATION_SET")
    if config_set and not ses.CONFIG_SET_RE.match(config_set.strip()):
        out.append("The configuration set name may use letters, digits, - and _ only.")
    queue = values.get("SES_QUEUE_URL")
    if queue and ses.queue_problem(queue.strip(), region):
        out.append(
            "The queue URL must be the SQS queue's own address in the same region: "
            "https://sqs.<region>.amazonaws.com/<account>/<queue>."
        )
    return out


def _ses() -> TestResult:
    from comms import delivery, ses

    cfg = ses.config()
    if not cfg.configured:
        return failed(cfg.code or "not_configured", cfg.problem)
    try:
        state = ses.check_key()
    except ses.SesError as exc:
        return failed(exc.code, f"Amazon SES: {exc.words}.")
    delivery.store_account(state)
    mode = "production" if state["production"] else "the sandbox (verified addresses only)"
    quota = f"{state['daily_quota']:,} a day" if state["daily_quota"] is not None else "not given"
    waiting = "" if state["waiting"] is None else f"; {state['waiting']} report(s) waiting"
    paused = "" if state["sending"] else " SES has sending paused for this account."
    return passed(
        f"Amazon SES ({cfg.region}) accepted the keys: {mode}, quota {quota}; the report "
        f"queue answered{waiting}. No email was sent.{paused}"
    )


def _docupost() -> TestResult:
    from comms import docupost
    from core.money import format_cents

    cfg = docupost.config()
    if not cfg.configured:
        return failed(cfg.code or "not_configured", cfg.problem)
    try:
        balance = docupost.check_key()
    except docupost.DocuPostError as exc:
        return failed(exc.code, f"DocuPost: {exc.words}.")
    shown = "not reported" if balance is None else format_cents(balance)
    return passed(f"DocuPost accepted the token (balance {shown}); nothing was sent.")


def _click2mail() -> TestResult:
    from comms import click2mail
    from core.money import format_cents

    cfg = click2mail.config()
    if not cfg.configured:
        return failed(cfg.code or "not_configured", cfg.problem)
    try:
        balance = click2mail.check_key()
    except click2mail.Click2MailError as exc:
        return failed(exc.code, f"Click2Mail: {exc.words}.")
    site = "production: letters are mailed" if cfg.live else "staging: nothing is mailed"
    shown = "not reported" if balance is None else format_cents(balance)
    return passed(f"Click2Mail accepted the login ({site}; credit {shown}); nothing was sent.")


def _postgrid() -> TestResult:
    from comms import postgrid

    cfg = postgrid.config()
    if not cfg.configured:
        return failed(cfg.code or "not_configured", cfg.problem)
    try:
        postgrid.check_key()
    except postgrid.PostGridError as exc:
        return failed(exc.code, f"PostGrid: {exc.words}.")
    mode = "live: letters are mailed" if cfg.live else "test: nothing is mailed"
    return passed(f"PostGrid accepted the key ({mode}); nothing was sent.")


def _smtp() -> TestResult:
    import smtplib

    from django.core.mail.backends.smtp import EmailBackend

    from core.email import smtp_options

    options = smtp_options()
    if not options["host"]:
        return failed("not_configured", "Enter the SMTP server.")
    if str(options["port"]) == "25":  # a setting saved before 0.46.1, or .env
        return failed(
            "port_blocked",
            "Port 25 is blocked by the server's outbound firewall: use 587, 465 or 2525.",
        )
    addresses = [] if host_problem(options["host"]) else public_addresses(options["host"])
    if not addresses:
        return failed("not_public", "The mail server must be a public host name that resolves.")
    try:
        backend = _pinned_backend(EmailBackend, addresses)(
            fail_silently=False, timeout=20, **options
        )
        backend.open()  # connect, encrypt and sign in; nothing is sent
        backend.close()
    except smtplib.SMTPAuthenticationError:
        return failed("auth", "The mail server refused the user name or password.")
    except ValueError:
        return failed("bad_security", "Choose STARTTLS or TLS, not both.")
    except (OSError, smtplib.SMTPException) as exc:
        logger.warning("credentials.smtp_test_failed", extra={"exc_type": type(exc).__name__})
        return failed("connect", "The mail server could not be reached or refused TLS.")
    return passed(f"Signed in to {options['host']}:{options['port']}; nothing was sent.")


def _pinned_backend(backend_class, address):
    """Django's SMTP backend, connecting only to the checked address(es)."""
    if not isinstance(backend_class, type):  # replaced in tests
        return backend_class

    class PinnedBackend(backend_class):
        @property
        def connection_class(self):
            return pinned_smtp(address, ssl=bool(self.use_ssl))

    return PinnedBackend


def _stripe() -> TestResult:
    from payments import providers, stripe_api

    cfg = providers.config()
    if not (cfg.available or cfg.held):
        return failed("not_usable", cfg.problem)
    try:
        account = stripe_api.key_test_get("/v1/account", what="keys_account")
        stripe_api.key_test_get("/v1/balance", what="keys_balance")
    except stripe_api.StripeError as exc:
        if exc.status == 0:
            return failed("network", "Stripe could not be reached from the server.")
        if exc.status == 401:
            return failed("auth", "Stripe refused the key (wrong or revoked).")
        return failed(
            f"http_{exc.status}",
            "The key lacks a read right (Account and Balance read are needed; see the "
            f'runbook, "Online payments"). Stripe answered HTTP {exc.status}.',
        )
    acct = account.get("id") if isinstance(account, dict) else ""
    if not (isinstance(acct, str) and re.match(r"^acct_[A-Za-z0-9]{6,60}$", acct)):
        return failed("no_account", "Stripe did not say which account the key belongs to.")
    words = f"Stripe accepted the key ({cfg.mode_label}); account ending {acct[-4:]}."
    if cfg.held:
        words += f" {providers.waits_words()}"
    return passed(words, acct)


def _usps() -> TestResult:
    from comms import usps_iv

    cfg = usps_iv.config()
    if not cfg.configured:
        return failed("not_configured", cfg.problem)
    try:
        usps_iv.check_login()
    except usps_iv.UspsAuthError:
        return failed("auth", "USPS refused the sign-in (user name, password, IV-MTR access).")
    except usps_iv.UspsRateLimited:
        return failed("rate_limited", "USPS said too many requests; try again in a minute.")
    except usps_iv.UspsError as exc:
        if exc.status == 0:
            return failed("network", f"USPS ({cfg.auth_host}) could not be reached.")
        return failed(f"http_{exc.status}", f"USPS answered with an error (HTTP {exc.status}).")
    finally:
        usps_iv.forget_token()
    return passed(f"Signed in to {cfg.label}; no mail piece was looked up.")


def _bank_feed_source(service_key: str):
    """The bank connection holding ``service_key`` (D148), if any."""
    from ledger.bankfeeds import connections

    # Never made here: a test runs on typed values (``credentials.candidate``).
    # Requests of the first SimpleFIN entry without a connection count as its.
    return connections.for_credential(service_key)


@sensitive_variables("value")
def _simplefin(service_key: str = "simplefin") -> TestResult:
    """A Setup Token is only read (claiming it uses it up, so that happens
    on save, see ``prepare_save``); an Access URL is tried with one
    balances-only request, counted against the connection's daily SimpleFIN
    budget."""
    from ledger.bankfeeds import feed, simplefin
    from ledger.bankfeeds.models import FetchKind

    value = credentials.get(credentials.bank_feed_secret_name(service_key)) or ""
    if not value:
        return failed("not_configured", "Paste the Setup Token from SimpleFIN Bridge.")
    host = simplefin.host_of(value)
    if not host:
        return failed("format", "That is not a SimpleFIN Setup Token for SimpleFIN Bridge.")
    if not simplefin.looks_like_access_url(value):
        return passed(
            f"The Setup Token reads correctly and points to {host}. It works once, so it is "
            "claimed only when you save.",
            host,
        )
    source = _bank_feed_source(service_key)
    if feed.requests_left(source) <= 0:
        return failed("too_many", str(simplefin.SimpleFINError("too_many")))
    try:
        snap = simplefin.fetch(value, balances_only=True)
    except simplefin.SimpleFINError as exc:
        feed.note_request(
            FetchKind.TEST, source=source, ok=False, code=exc.code, http_status=exc.status
        )
        return failed(exc.code, str(exc))
    feed.note_request(FetchKind.TEST, source=source, ok=True, accounts=len(snap.accounts))
    ref = simplefin.login_ref(host, snap.accounts)
    if not ref:
        return failed(
            "no_accounts",
            f"SimpleFIN Bridge ({host}) answered but listed no account, so the bank login cannot "
            "be checked. Connect the association's accounts on SimpleFIN Bridge first.",
        )
    names = ", ".join(
        a.name + (f" ending {a.last_four}" if a.last_four else "") for a in snap.accounts[:6]
    )
    return passed(
        f"SimpleFIN Bridge ({host}) answered: {len(snap.accounts)} account(s): {names}.", ref
    )


@sensitive_variables("value")
def _stripe_fa(service_key: str) -> TestResult:
    """A Stripe financial account key (D148): which Stripe account it is
    (the pin) and the financial accounts it can read, balances only. Only
    GET requests: nothing is moved, created or changed."""
    from ledger.bankfeeds import feed, stripe_fa
    from ledger.bankfeeds.models import FetchKind

    value = credentials.get(credentials.bank_feed_secret_name(service_key)) or ""
    code = stripe_fa.key_problem(value)
    if code:
        return failed(code, stripe_fa.WORDS[code])
    source = _bank_feed_source(service_key)
    try:
        acct = stripe_fa.account_id(value)
        snap = stripe_fa.fetch(value, balances_only=True)
    except stripe_fa.StripeFAError as exc:
        feed.note_request(
            FetchKind.TEST, source=source, ok=False, code=exc.code, http_status=exc.status
        )
        return failed(exc.code, str(exc))
    feed.note_request(FetchKind.TEST, source=source, ok=True, accounts=len(snap.accounts))
    mode = "live" if stripe_fa.livemode_of(value) else "test mode"
    if not snap.accounts:
        return passed(
            f"Stripe accepted the key ({mode}; account ending {acct[-4:]}) but lists no open "
            "US-dollar financial account yet.",
            stripe_fa.login_ref(acct),
        )
    names = ", ".join(
        a.name + (f" ending {a.last_four}" if a.last_four else "") for a in snap.accounts[:6]
    )
    return passed(
        f"Stripe accepted the key ({mode}; account ending {acct[-4:]}): "
        f"{len(snap.accounts)} financial account(s): {names}. Nothing was moved or changed.",
        stripe_fa.login_ref(acct),
    )


@sensitive_variables("values", "token", "access")
def _simplefin_claim(values: dict, service_key: str = "simplefin") -> dict:
    """On save: claim the Setup Token (once) and keep only the Access URL.
    Raises CredentialError; nothing is saved when the claim fails."""
    from ledger.bankfeeds import feed, simplefin
    from ledger.bankfeeds.models import FetchKind

    name = credentials.bank_feed_secret_name(service_key)
    token = values.get(name) or ""
    if not token or simplefin.looks_like_access_url(token):
        raise credentials.CredentialError("Paste a new Setup Token from SimpleFIN Bridge.")
    from core import setup_mode

    setup_mode.refuse_live_simplefin(token)  # before the claim, which uses the token up
    source = _bank_feed_source(service_key)
    try:
        access = simplefin.claim(token)
    except simplefin.SimpleFINError as exc:
        feed.note_request(
            FetchKind.CLAIM, source=source, ok=False, code=exc.code, http_status=exc.status
        )
        raise credentials.CredentialError(f"Nothing was saved: {exc}") from None
    feed.note_request(FetchKind.CLAIM, source=source, ok=True)
    return {**values, name: access}


# Services whose typed value is exchanged for the one that is stored, on save
# only (after the confirmation): a SimpleFIN Setup Token for its Access URL,
# for every SimpleFIN connection (D148).
PREPARE_SAVE = {
    key: functools.partial(_simplefin_claim, service_key=key)
    for key, (provider, _name) in credentials.BANK_FEED_CREDENTIALS.items()
    if provider == "simplefin"
}


@sensitive_variables("values")
def after_prepare(service_key: str, values: dict, before: TestResult) -> TestResult:
    """The test on the exchanged value: its account list says which bank
    login it is (the pin, EXP-004). When the list cannot be read the login
    cannot be checked against the pin, so nothing is saved: a new Setup Token
    is made and saved again (a claimed one cannot be claimed twice)."""
    result = run(service_key, values)
    if result.ok:
        return result
    from ledger.bankfeeds import simplefin

    name = credentials.bank_feed_secret_name(service_key) or "SIMPLEFIN_ACCESS_URL"
    host = simplefin.host_of(values.get(name, "")) or before.account_ref
    return failed(
        result.code,
        f"The Setup Token was claimed at {host}, but its accounts could not be read just now "
        f"({result.code}), so which bank login it is cannot be checked and nothing was saved. "
        "Make a new Setup Token on SimpleFIN Bridge and save it again in a few minutes.",
    )


@sensitive_variables("values")
def prepare_save(service_key: str, values: dict) -> dict:
    hook = PREPARE_SAVE.get(service_key)
    return hook(values) if hook else values


def _bounce() -> TestResult:
    from comms import bounces

    cfg = bounces.config()
    if not cfg.configured:
        return failed("not_configured", cfg.problem)
    addresses = [] if host_problem(cfg.host) else public_addresses(cfg.host)
    if not addresses:
        return failed("not_public", "The IMAP server must be a public host name that resolves.")
    try:
        bounces.check_login(factory=pinned_imap(addresses))
    except bounces.MailboxError as exc:
        words = {
            "auth": "The mailbox refused the sign-in.",
            "connect": f"{cfg.host}:{cfg.port} could not be reached.",
            "tls": f"{cfg.host}'s certificate did not check out.",
            "folder": "Signed in, but the folder was not found.",
        }.get(exc.code, f"The check failed ({exc.code}).")
        return failed(exc.code, words)
    return passed(f"Signed in to {cfg.host}:{cfg.port} over TLS; no message was read.")


def _inbox() -> TestResult:
    """Sign in, select the folder, then send the test emails (a fresh
    board+code@ and each topic address); the next reads record which came
    back (the Association inbox health check)."""
    from comms import inbox_reader
    from comms.bounces import MailboxError

    cfg = inbox_reader.config()
    if not cfg.configured:
        return failed("not_configured", cfg.problem)
    addresses = [] if host_problem(cfg.host) else public_addresses(cfg.host)
    if not addresses:
        return failed("not_public", "The IMAP server must be a public host name that resolves.")
    try:
        inbox_reader.check_login(factory=pinned_imap(addresses))
    except MailboxError as exc:
        words = {
            "auth": "The mailbox refused the sign-in.",
            "connect": f"{cfg.host}:{cfg.port} could not be reached.",
            "tls": f"{cfg.host}'s certificate did not check out.",
            "folder": "Signed in, but the folder to read was not found.",
        }.get(exc.code, f"The check failed ({exc.code}).")
        return failed(exc.code, words)
    sent = inbox_reader.send_connection_test()
    return passed(
        f"Signed in to {cfg.host}:{cfg.port} over TLS; no message was read. "
        f"{sent['sent']} test email(s) sent to the reply address and the topic addresses: the "
        "Association inbox check on System administration shows within a few minutes whether they "
        "arrived."
    )


def _ai() -> TestResult:
    from core import ai

    try:
        ai.ping()
    except ai.AIError as exc:
        return failed("refused", str(exc))
    return passed("Gemini accepted the key; nothing was sent to it.")


def _ai_model() -> TestResult:
    """The new model, asked for with the saved key (0.52.0): nothing is sent."""
    from core import ai

    if not ai.api_key():
        return failed(
            "no_key", "Save the Gemini key first: a new model is tested with the saved key."
        )
    model = ai.current_model()
    try:
        ai.ping()
    except ai.AIError as exc:
        if exc.status == 404:
            return failed(
                "model_not_found",
                f"Gemini has no model called \u201c{model}\u201d (it may be misspelt or "
                "retired), so it was not saved. Check the model id in Google AI Studio.",
            )
        return failed("refused", str(exc))
    return passed(f"Gemini knows the model \u201c{model}\u201d and accepted the saved key.")


def _vendor_key() -> TestResult:
    from operations import vendor_crypto

    if not vendor_crypto.configured():
        return failed("not_configured", "No vendor document key.")
    probe = vendor_crypto.encrypt(b"vendor key check", "probe")
    if vendor_crypto.decrypt(probe, "probe") != b"vendor key check":
        return failed("round_trip", "The key does not round-trip.")
    return passed("A test value was encrypted and opened.")


def _esign_seal() -> TestResult:
    """D121: the certificate and key seal a small PDF that then validates
    (offline: no timestamp server, no revocation lookups)."""
    from documents import esign_seal

    ok, words = esign_seal.test_values()
    return passed(words) if ok else failed("seal", words)


_BUCKET = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_E164 = re.compile(r"^\+[1-9][0-9]{6,14}$")


def _https_endpoint_problem(url: str) -> str:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return "must be a plain https:// address"
    if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
        return "must be an https:// address with no path"
    if port not in (None, 443) or parts.username or parts.query or parts.fragment:
        return "must be a plain https:// address"
    return host_problem(parts.hostname.lower())


def _d136_problems(service_key: str, values: dict, merged: dict) -> list[str]:
    """Checks for the D136 services: endpoints are public https hosts (the
    test connects from inside the portal), names have their shapes."""
    problems: list[str] = []
    url = values.get("BACKUP_S3_ENDPOINT_URL")
    if url:
        problem = _https_endpoint_problem(url)
        if problem:
            problems.append(f"The endpoint {problem}.")
    for name in ("BACKUP_S3_BUCKET", "R2_FILES_BUCKET"):
        if values.get(name) and not _BUCKET.match(values[name]):
            problems.append(f"{credentials.FIELDS[name].label}: that isn't a valid bucket name.")
    if values.get("R2_ACCOUNT_ID") and not re.match(r"^[0-9a-f]{32}$", values["R2_ACCOUNT_ID"]):
        problems.append("The Cloudflare account ID is 32 letters and digits (0-9, a-f).")
    files = merged.get("R2_FILES_BUCKET") if service_key == "file_store_r2" else ""
    if files and files == credentials.get("BACKUP_S3_BUCKET"):
        problems.append("Use a different bucket from the off-site backups.")
    backups = merged.get("BACKUP_S3_BUCKET") if service_key == "offsite_backup" else ""
    if backups and backups == credentials.get("R2_FILES_BUCKET"):
        problems.append("Use a different bucket from the portal's files.")
    sid = values.get("SMS_ACCOUNT_SID")
    if sid and not re.match(r"^AC[0-9a-f]{32}$", sid):
        problems.append("A Twilio Account SID is AC and 32 letters and digits (0-9, a-f).")
    sid = values.get("TWILIO_VERIFY_ACCOUNT_SID")
    if sid and not re.match(r"^AC[0-9a-f]{32}$", sid):
        problems.append("A Twilio Account SID is AC and 32 letters and digits (0-9, a-f).")
    sid = values.get("TWILIO_VERIFY_SERVICE_SID")
    if sid and not re.match(r"^VA[0-9a-f]{32}$", sid):
        problems.append("A Verify Service SID is VA and 32 letters and digits (0-9, a-f).")
    if values.get("SMS_FROM") and not _E164.match(values["SMS_FROM"]):
        problems.append("The sending number must be in +1... form.")
    if values.get("SMS_TEST_TO") and not _E164.match(values["SMS_TEST_TO"]):
        problems.append("The test number must be in +1... form.")
    url = values.get("HEARTBEAT_URL")
    if url:
        from core import heartbeat_ping

        problem = heartbeat_ping.url_problem(url)
        if problem:
            problems.append(f"The ping URL {problem}.")
    token = values.get("UBUNTU_PRO_TOKEN")
    if token and not re.match(r"^[A-Za-z0-9]{16,64}$", token):
        problems.append("An Ubuntu Pro token is 16 to 64 letters and digits.")
    key = values.get("PIRATE_WEATHER_API_KEY")
    if key and not re.match(r"^[A-Za-z0-9_-]{16,64}$", key):
        problems.append("A Pirate Weather key is 16 to 64 letters, digits, dashes or underscores.")
    account = values.get("CLOUDFLARE_BILLING_ACCOUNT_ID")
    if account and not re.match(r"^[0-9a-f]{32}$", account):
        problems.append("A Cloudflare account ID is 32 digits and lowercase letters a to f.")
    token = values.get("CLOUDFLARE_BILLING_TOKEN")
    if token and not re.match(r"^[A-Za-z0-9_-]{30,120}$", token):
        problems.append(
            "A Cloudflare API token is 30 or more letters, digits, dashes or underscores."
        )
    url = values.get("CONTROL_PORTAL_URL")
    if url:
        from core import control_checkin

        problem = control_checkin.address_problem(url)
        if problem:
            problems.append(f"The control portal's address {problem}.")
    key = values.get("CONTROL_PORTAL_KEY")
    if key and not re.match(r"\Ahoac_[A-Za-z0-9_-]{43}\Z", key):
        problems.append(
            "A community's key starts with hoac_ and has 43 letters, digits, dashes or "
            "underscores after it."
        )
    if service_key == "payments_live" and values.get("PAYMENTS_LIVE_ALLOWED") == "true":
        from core import browser_ops

        if browser_ops.setup_mode():
            problems.append("Live payments cannot be allowed while the portal is in setup mode.")
        if settings.DEPLOYMENT_STAGE != "production":
            problems.append("Live payments are allowed only on the production portal.")
        from payments import providers

        if providers.server_brake():
            problems.append(providers.SERVER_BRAKE_WORDS)
    return problems


def s3_client(endpoint: str, key_id: str, secret: str, region: str = "auto"):
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=key_id,
        aws_secret_access_key=secret,
        region_name=region or "auto",
        config=Config(
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            connect_timeout=8,
            read_timeout=15,
            retries={"max_attempts": 1},
        ),
    )


def s3_code(exc) -> str:
    response = getattr(exc, "response", None) or {}
    return ((response.get("Error") or {}).get("Code") or type(exc).__name__)[:40]


PROBE_BODY = b"connection test: no data\n"


def _bucket_round_trip(client, bucket: str) -> TestResult | None:
    """List, then write, read and delete a probe outside backups/ (never
    under the lock). None when it all worked. On the test box, inside
    test-copies/, the only folder its key may reach (EXP-003)."""
    import uuid

    from core import environment

    folder = "test-copies/" if environment.is_test() else ""
    key = f"{folder}connection-test/probe-{uuid.uuid4().hex}.txt"
    try:
        client.list_objects_v2(Bucket=bucket, MaxKeys=1, **({"Prefix": folder} if folder else {}))
    except Exception as exc:
        return failed("list", f"Listing the bucket failed ({s3_code(exc)}).")
    try:
        client.put_object(Bucket=bucket, Key=key, Body=PROBE_BODY)
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        return failed("write", f"Writing to the bucket failed ({s3_code(exc)}).")
    try:
        client.delete_object(Bucket=bucket, Key=key)
    except Exception as exc:
        return failed("delete", f"The probe could not be removed again ({s3_code(exc)}).")
    if body != PROBE_BODY:
        return failed("read", "The probe read back differently.")
    return None


def lock_state(client, bucket: str) -> str:
    """The bucket's default object lock as the S3 API reports it: "off",
    "unknown" (the provider does not say) or "on: <mode>, <days> days"."""
    try:
        conf = client.get_object_lock_configuration(Bucket=bucket)
    except Exception as exc:
        code = s3_code(exc)
        if code in ("ObjectLockConfigurationNotFoundError", "NoSuchObjectLockConfiguration"):
            return "off"
        return "unknown"
    conf = conf.get("ObjectLockConfiguration") or {}
    if conf.get("ObjectLockEnabled") != "Enabled":
        return "off"
    rule = (conf.get("Rule") or {}).get("DefaultRetention") or {}
    if not rule:
        return "on"
    days = rule.get("Days") or (rule.get("Years") or 0) * 365
    return f"on: {str(rule.get('Mode', '')).lower() or 'mode not set'}, {days} days"


def offsite_client():
    return s3_client(
        credentials.get("BACKUP_S3_ENDPOINT_URL"),
        credentials.get("BACKUP_S3_ACCESS_KEY_ID"),
        credentials.get("BACKUP_S3_SECRET_ACCESS_KEY"),
        credentials.get("BACKUP_S3_REGION"),
    )


TEST_BOX_REACH_WORDS = (
    "This is the test box, and this key can reach production's backups/ folder (list, read "
    "or write). Make a key "
    "in the provider's dashboard limited to the test-copies/ folder of this bucket, and "
    "enter that one here: the test box must never reach production's backups."
)


def test_box_reach_problem(client, bucket: str) -> TestResult | None:
    """On the test box the bucket key must not reach production's backups
    (EXP-003, 0.55.0 full check; EXP-002, 0.56.0 review): listing backups/,
    reading a backup by its name and writing under backups/ all have to be
    refused. None when they are (or off the test box).

    Read: a HEAD and a one-byte GET of a name shaped like a real backup file
    (``backups/<stamp>-db.dump.enc``); a key that may read is told the name is
    missing (or gets the file), one that may not is refused. Write: a PUT under
    backups/ that cannot succeed even when it is allowed (a Content-MD5 that does
    not match the body, and If-Match on a name that does not exist), so a key
    that may write is told so by the bucket and nothing is stored; should a
    provider store it anyway, it is deleted again at once."""
    import base64
    import hashlib
    import uuid

    from django.utils import timezone

    from core import environment, offsite

    if not environment.is_test():
        return None
    try:
        client.list_objects_v2(Bucket=bucket, Prefix=offsite.PREFIX, MaxKeys=1)
    except Exception as exc:
        if s3_code(exc) not in _DENIED:
            return failed("reach", f"Could not check what the key reaches ({s3_code(exc)}).")
    else:
        return failed("reach", TEST_BOX_REACH_WORDS)
    name = f"{offsite.PREFIX}{timezone.now():%Y-%m-%dT%H%MZ}-{offsite.BACKUP_FILES[0]}"
    for read in (
        lambda: client.head_object(Bucket=bucket, Key=name),
        lambda: client.get_object(Bucket=bucket, Key=name, Range="bytes=0-0")["Body"].read(),
    ):
        try:
            read()
        except Exception as exc:
            code = s3_code(exc)
            if code in _DENIED:
                continue
            if code in _MISSING:
                return failed("reach", TEST_BOX_REACH_WORDS)
            return failed("reach", f"Could not check what the key reaches ({code}).")
        return failed("reach", TEST_BOX_REACH_WORDS)
    probe = f"{offsite.PREFIX}test-box-reach-probe-{uuid.uuid4().hex}.txt"
    wrong_md5 = base64.b64encode(hashlib.md5(b"not the body", usedforsecurity=False).digest())
    try:
        client.put_object(
            Bucket=bucket,
            Key=probe,
            Body=PROBE_BODY,
            ContentMD5=wrong_md5.decode(),
            IfMatch='"00000000000000000000000000000000"',
        )
    except Exception as exc:
        code = s3_code(exc)
        if code in _DENIED:
            return None
        if code in _WRITE_REFUSED_AFTER_AUTH:
            return failed("reach", TEST_BOX_REACH_WORDS)
        return failed("reach", f"Could not check what the key reaches ({code}).")
    import contextlib

    with contextlib.suppress(Exception):
        client.delete_object(Bucket=bucket, Key=probe)
    return failed("reach", TEST_BOX_REACH_WORDS)


# What a bucket answers a write the key IS allowed to make but whose checks fail:
# the key could have written there.
_WRITE_REFUSED_AFTER_AUTH = frozenset(
    {"BadDigest", "InvalidDigest", "PreconditionFailed", "412", "NoSuchKey", "404"}
)


def _offsite_backup() -> TestResult:
    client = offsite_client()
    bucket = credentials.get("BACKUP_S3_BUCKET")
    problem = test_box_reach_problem(client, bucket)
    if problem:
        return problem
    problem = _bucket_round_trip(client, bucket)
    if problem:
        return problem
    lock = lock_state(client, bucket)
    words = {
        "off": "Object lock is off: turn it on below where the provider allows it, or add a "
        "bucket lock rule on backups/ in the provider's dashboard, then run Check the "
        "off-site lock on System administration.",
        "unknown": "The provider does not report object lock through this API (Cloudflare R2 "
        "uses bucket lock rules): Check the off-site lock on System administration proves it.",
    }.get(lock, f"Object lock is {lock}.")
    return passed(f"The bucket was listed, and a probe written, read and deleted. {words}")


_DENIED = frozenset({"AccessDenied", "403", "Forbidden", "Unauthorized", "401"})
_MISSING = frozenset({"NoSuchKey", "404", "NotFound"})
CAN_WRITE_WORDS = (
    "This key can write to the backup bucket, so it was refused: anyone holding the "
    "recovery kit could then change or add backups. In the provider's dashboard make a key "
    "with read-only permission for this bucket alone (Cloudflare R2: an API token with "
    "Object Read only), and enter that one."
)


def offsite_read_client(key_id: str | None = None, secret: str | None = None):
    """An S3 client with the off-site bucket's read-only key (D137)."""
    from core import offsite

    return s3_client(
        offsite.endpoint() or None,
        key_id or credentials.get("BACKUP_S3_READ_ACCESS_KEY_ID"),
        secret or credentials.get("BACKUP_S3_READ_SECRET_ACCESS_KEY"),
        offsite.region(),
    )


def read_only_problem(client, bucket: str) -> TestResult | None:
    """Prove a key lists and reads the bucket and can neither write nor
    delete (D137). None when it is read-only. The storing write probe goes
    outside backups/ (never under the lock); if a write goes through, the
    probe is removed again with the same key and the key is refused. Under
    backups/ only probes that can't store or remove anything are made."""
    import hashlib
    import uuid

    from core import offsite

    try:
        listed = client.list_objects_v2(Bucket=bucket, Prefix=offsite.PREFIX, MaxKeys=5)
    except Exception as exc:
        return failed("list", f"The key could not list the bucket ({s3_code(exc)}).")
    keys = [o["Key"] for o in listed.get("Contents", []) if o.get("Key")]
    # Read: one byte of a real backup file when there is one; otherwise a
    # name that does not exist, which a key allowed to read is told is
    # missing (and one that may not read is refused).
    read_key = keys[0] if keys else f"{offsite.PREFIX}read-probe-{uuid.uuid4().hex}.txt"
    try:
        client.get_object(Bucket=bucket, Key=read_key, Range="bytes=0-0")["Body"].read()
    except Exception as exc:
        if keys or s3_code(exc) not in _MISSING:
            return failed("read", f"The key could not read from the bucket ({s3_code(exc)}).")
    probe = f"connection-test/read-only-probe-{uuid.uuid4().hex}.txt"
    try:
        client.put_object(Bucket=bucket, Key=probe, Body=PROBE_BODY)
    except Exception as exc:
        if s3_code(exc) not in _DENIED:
            return failed(
                "write_check",
                f"It could not be proved that the key cannot write ({s3_code(exc)}); "
                "nothing was saved. Try the test again.",
            )
    else:
        import contextlib

        with contextlib.suppress(Exception):
            client.delete_object(Bucket=bucket, Key=probe)
        return failed("can_write", CAN_WRITE_WORDS)
    # 0.118 Aikido PR comment (with #19): a write under backups/ itself, where
    # a key scoped by prefix could still be allowed to write. A write that
    # can't succeed even where it is allowed (wrong digest, a version that
    # isn't there), so nothing lands under the lock: refused before the
    # checks = read-only; refused by the checks = it may write.
    wrong_md5 = base64.b64encode(hashlib.md5(b"not the body", usedforsecurity=False).digest())
    backup_probe = f"{offsite.PREFIX}read-only-probe-{uuid.uuid4().hex}.txt"
    try:
        client.put_object(
            Bucket=bucket,
            Key=backup_probe,
            Body=PROBE_BODY,
            ContentMD5=wrong_md5.decode(),
            IfMatch='"00000000000000000000000000000000"',
        )
    except Exception as exc:
        code = s3_code(exc)
        if code in _WRITE_REFUSED_AFTER_AUTH:
            return failed("can_write", CAN_WRITE_WORDS)
        if code not in _DENIED:
            return failed(
                "write_check",
                f"It could not be proved that the key cannot write ({code}); "
                "nothing was saved. Try the test again.",
            )
    else:
        import contextlib

        with contextlib.suppress(Exception):
            client.delete_object(Bucket=bucket, Key=backup_probe)
        return failed("can_write", CAN_WRITE_WORDS)
    try:
        client.delete_object(Bucket=bucket, Key=f"connection-test/absent-{uuid.uuid4().hex}.txt")
    except Exception as exc:
        if s3_code(exc) not in _DENIED:
            return failed(
                "write_check",
                f"It could not be proved that the key cannot delete ({s3_code(exc)}); "
                "nothing was saved. Try the test again.",
            )
    else:
        return failed("can_write", CAN_WRITE_WORDS)
    # Aikido #19: also under backups/ itself, where a key scoped by prefix
    # could still be allowed to change things. A delete of a name that does
    # not exist (on a versioned bucket, at most a delete marker on that name).
    try:
        client.delete_object(
            Bucket=bucket, Key=f"{offsite.PREFIX}absent-probe-{uuid.uuid4().hex}.txt"
        )
    except Exception as exc:
        if s3_code(exc) not in _DENIED:
            return failed(
                "write_check",
                f"It could not be proved that the key cannot delete ({s3_code(exc)}); "
                "nothing was saved. Try the test again.",
            )
    else:
        return failed("can_write", CAN_WRITE_WORDS)
    return None


def _offsite_readonly() -> TestResult:
    from core import offsite

    bucket = offsite.bucket()
    if not bucket:
        return failed(
            "no_bucket",
            "Save the off-site bucket first (Off-site backups): this key is a second key for "
            "the same bucket.",
        )
    key_id = credentials.get("BACKUP_S3_READ_ACCESS_KEY_ID")
    if key_id and key_id == credentials.get("BACKUP_S3_ACCESS_KEY_ID"):
        return failed(
            "same_key",
            "This is the key the server writes the backups with. Make a separate key that "
            "can only read the bucket.",
        )
    problem = read_only_problem(offsite_read_client(), bucket)
    return problem or passed(
        "The key listed the bucket and read from it, and the bucket refused it a write and "
        "a delete: it can only read."
    )


def _file_store_r2() -> TestResult:
    account = credentials.get("R2_ACCOUNT_ID")
    client = s3_client(
        f"https://{account}.r2.cloudflarestorage.com",
        credentials.get("R2_ACCESS_KEY_ID"),
        credentials.get("R2_SECRET_ACCESS_KEY"),
    )
    problem = _bucket_round_trip(client, credentials.get("R2_FILES_BUCKET"))
    return (
        problem
        or _object_only(client)
        or passed(
            "The bucket was listed, and a probe written, read and deleted. The key cannot "
            "manage buckets."
        )
    )


def _object_only(client) -> TestResult | None:
    """D-STORE: the portal's file key must be an object key for its one
    bucket (R2: Object Read & Write, applied to this bucket only), never one
    that can manage the account's buckets. Listing the account's buckets is
    refused to such a key; if it works, the key is too strong."""
    try:
        client.list_buckets()
    except Exception:  # refused, as it should be
        return None
    return failed(
        "too_broad",
        "This key can manage the account's buckets. Make an R2 API token with Object Read "
        "& Write, applied to this bucket only, and save that instead.",
    )


def _sms() -> TestResult:
    from comms import sms

    provider = sms.TwilioProvider()
    if not provider.available:
        return failed("not_configured", "The Account SID, auth token and number are needed.")
    to = credentials.typed("SMS_TEST_TO")
    if not to:
        if provider.check_account():
            return passed("Twilio accepted the credentials; no text was sent.")
        return failed("refused", "Twilio refused the Account SID or the auth token.")
    result = provider.send(to, "Test text from the HOA portal: text alerts are set up.")
    if result.ok:
        return passed("Twilio accepted a test text to the number you entered.")
    return failed("refused", "Twilio refused the test text (check the credentials and number).")


def _twilio_verify() -> TestResult:
    from accounts import twilio_verify

    client = twilio_verify.TwilioVerify()
    if not client.available:
        return failed(
            "not_configured", "The Account SID, auth token and Verify Service SID are needed."
        )
    try:
        ok = client.check_service()
    except twilio_verify.VerifyError:
        return failed("unreachable", "Twilio could not be reached.")
    if not ok:
        return failed("refused", "Twilio refused the keys or does not know that Verify Service.")
    # Aikido #1 (owner 2026-12-16): a code is refused unless every line check
    # answers, except a SIM change or reassigned number check Twilio has not
    # approved for this account, which codes skip (D164 addendum, owner
    # 2026-12-22). Say which checks answer, which are off and which fail.
    checks = client.lookup_checks()
    if checks is None:
        return passed(
            "Twilio accepted the keys and found the Verify Service; nothing was sent. The "
            "line checks were not tried (no test phone is set): a code is refused whenever "
            "the line type check gives no answer, or another check Twilio has turned on "
            "gives none."
        )
    labels = {
        twilio_verify.ANSWERS: "answers",
        twilio_verify.OFF: "off (not approved for this Twilio account yet)",
        twilio_verify.NO_ANSWER: "NO ANSWER",
    }
    words = "; ".join(
        f"{twilio_verify.PACKAGES[key]}: {labels.get(state, 'NO ANSWER')}"
        for key, state in checks.items()
    )
    if all(state in (twilio_verify.ANSWERS, twilio_verify.OFF) for state in checks.values()) and (
        checks.get("line_type_intelligence") == twilio_verify.ANSWERS
    ):
        uncaught = " or ".join(
            risk
            for key, risk in (
                ("sim_swap", "a SIM swap"),
                ("reassigned_number", "a number given to someone else"),
            )
            if checks.get(key) == twilio_verify.OFF
        )
        if uncaught:
            return passed(
                "Twilio accepted the keys and found the Verify Service; nothing was sent. Line "
                f"checks on the test phone: {words}. Codes work without the checks that are "
                f"off, so {uncaught} is not caught; internet "
                "phone numbers are still refused. Once Twilio approves a check, the portal "
                "uses it by itself."
            )
        return passed(
            "Twilio accepted the keys and found the Verify Service; nothing was sent. Line "
            f"checks on the test phone: {words}."
        )
    return failed(
        "lookup_checks",
        f"Line checks on the test phone: {words}. Codes are refused while the line type "
        "check, or a check Twilio has turned on, gives no answer: try again later, or ask "
        "Twilio about Lookup for this account.",
    )


def _push() -> TestResult:
    from comms import webpush

    try:
        webpush.private_key_from_b64u(credentials.get("VAPID_PRIVATE_KEY"))
        webpush.b64u_decode(credentials.get("VAPID_PUBLIC_KEY"))
    except Exception:
        return failed("format", "The push keys are not a valid pair.")
    return passed("The push key pair is valid.")


def _payments_live() -> TestResult:
    from payments import providers

    allowed = str(credentials.get("PAYMENTS_LIVE_ALLOWED")).lower() == "true"
    if allowed and providers.server_brake():
        return failed("server_brake", providers.SERVER_BRAKE_WORDS)
    return passed(
        "Saved as Allowed, live payments run (production, not in setup mode)."
        if allowed
        else "Live payments stay refused."
    )


def livepatch_state() -> dict:
    """Ubuntu Pro and Livepatch as the server's agent last reported them
    (``pro status``, ``canonical-livepatch status``): words only."""
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    states = (status.host_security if status else None) or {}
    states = states if isinstance(states, dict) else {}

    def word(key):
        value = str(states.get(key) or "")
        return value if re.fullmatch(r"[a-z-]{1,30}", value) else ""

    pro, live, kernel = word("pro"), word("livepatch_state"), word("kernel_patch")
    if not pro:
        label = "not reported"
    elif pro != "attached":
        label = "not attached"
    elif live == "enabled":
        label = "on"
    else:
        label = "off"
    return {"pro": pro, "livepatch": live, "kernel": kernel, "label": label}


def _livepatch() -> TestResult:
    st = livepatch_state()
    where = (
        "The server has not reported Ubuntu Pro yet."
        if st["label"] == "not reported"
        else f"On the server now: Ubuntu Pro {st['pro'] or 'unknown'}, Livepatch "
        f"{st['livepatch'] or 'unknown'}"
        + (f", kernel {st['kernel']}" if st["kernel"] else "")
        + "."
    )
    return passed(
        "The token has the right form (Ubuntu checks it when the server attaches). " + where
    )


def _test_box() -> TestResult:
    from core import testcopy

    box, prod = (
        credentials.get("TEST_BOX_PUBLIC_KEY"),
        credentials.get("PRODUCTION_COPY_PUBLIC_KEY"),
    )
    try:
        if box:
            testcopy.parse_box_public(box)
        if prod:
            testcopy.parse_production_public(prod)
    except testcopy.CopyError as exc:
        return failed("format", str(exc))
    if not box and not prod:
        return failed("not_configured", "No key entered.")
    return passed("The key is well formed. Nothing was sent anywhere.")


def _heartbeat() -> TestResult:
    from core import heartbeat_ping

    url = credentials.get("HEARTBEAT_URL")
    if not url:
        return failed("not_configured", "No ping URL entered.")
    ok, words = heartbeat_ping.send(str(url))
    if not ok:
        return failed("refused", words + " Check the URL in the monitor's settings.")
    return passed(words + " One ping was sent; the monitor shows it as received.")


def _weather() -> TestResult:
    """One forecast read at the community's location (D-KEYS: the worker
    runs it, as the key is the worker's only)."""
    from core import weather

    if not weather._key():
        return failed("not_configured", "No key entered.")
    loc = weather.location()
    if loc is None:
        loc = (40.0, -98.0)  # middle of the country until the location is set
    try:
        now = weather.reading(loc, fresh=True)
    except weather.WeatherError as exc:
        return failed("refused", str(exc))
    temp = (now or {}).get("current", {}).get("temp_f")
    words = f" It is {round(temp)}°F there now." if temp is not None else ""
    return passed("Pirate Weather answered with this key." + words)


def _cloudflare_billing() -> TestResult:
    """One read of the billing period under way (the worker runs it: the
    token is the worker's only)."""
    import datetime

    from django.utils import timezone

    from core import service_bills, service_costs

    try:
        found = service_bills.read_cloudflare(timezone.now().astimezone(datetime.UTC))
    except service_bills.BillError as exc:
        return failed(exc.code, service_bills.words("cloudflare", exc.code))
    newest = found[max(found)][0]
    return passed(
        f"Cloudflare showed the bill: {service_costs.dollars(newest)} so far this billing period."
    )


def _control_portal() -> TestResult:
    """One real check-in for the month under way. A saved key is the worker's
    only, so the worker runs the test then; a key just typed is tried at once."""
    import datetime

    from django.utils import timezone

    from core import control_checkin

    body = control_checkin.report(timezone.now().astimezone(datetime.UTC).date())
    accepted, words = control_checkin.send(body)
    if not accepted:
        return failed("refused", words + " Check the address and the key.")
    return passed(words + " It goes again every day once both entries are saved.")


TESTERS = {
    "control_portal": _control_portal,
    "cloudflare_billing": _cloudflare_billing,
    "livepatch": _livepatch,
    "heartbeat": _heartbeat,
    "weather": _weather,
    "offsite_backup": _offsite_backup,
    "offsite_readonly": _offsite_readonly,
    "file_store_r2": _file_store_r2,
    "sms": _sms,
    "twilio_verify": _twilio_verify,
    "push": _push,
    "payments_live": _payments_live,
    "smtp2go": _smtp2go,
    "ses": _ses,
    "postgrid": _postgrid,
    "docupost": _docupost,
    "click2mail": _click2mail,
    "smtp": _smtp,
    "stripe": _stripe,
    "usps": _usps,
    "simplefin": _simplefin,
    "bounce": _bounce,
    "inbox": _inbox,
    "ai": _ai,
    "ai_model": _ai_model,
    "vendor_key": _vendor_key,
    "esign_seal": _esign_seal,
    "test_box": _test_box,
}
# Every bank connection's entry (D148): its provider's test, for that entry.
for _key, (_provider, _name) in credentials.BANK_FEED_CREDENTIALS.items():
    if _key not in TESTERS:
        TESTERS[_key] = functools.partial(
            _simplefin if _provider == "simplefin" else _stripe_fa, _key
        )


@sensitive_variables("values", "merged")
def run(service_key: str, values: dict) -> TestResult:
    """Run the service's test on ``values`` over what is in use now. Never
    raises for a provider problem; the result says what failed."""
    service = credentials.BY_KEY[service_key]
    merged = {}
    for name in service.names:
        if name in credentials.FIELDS:
            current = credentials.get(name)
            if current not in (None, "", []):
                merged[name] = ",".join(current) if isinstance(current, list) else current
    merged.update({k: v for k, v in values.items() if v not in (None, "")})
    merged.update(service.implied)
    problems = validate(service_key, values, merged=merged)
    if problems:
        return failed("format", " ".join(problems))
    return _run_tester(service_key, merged)


@sensitive_variables("values")
def _run_tester(service_key: str, values: dict) -> TestResult:
    try:
        with credentials.candidate(values):
            return TESTERS[service_key]()
    except Exception as exc:  # a test must never show a value or fail the page
        logger.warning("credentials.test_error", extra={"exc_type": type(exc).__name__})
        return failed("error", f"The test could not run ({type(exc).__name__}).")


def run_server(service_key: str) -> TestResult:
    """The service's test on the server's own .env settings only (what would
    apply if the portal's values were removed)."""
    return _run_tester(service_key, credentials.server_values(service_key))


# --- Tests of saved keys only the worker opens (D-KEYS) ---------------------------------

WORKER_TEST_MINUTES = 15  # how long a worker's passed test lets the same settings be saved
_WORKER_TEST_KEY = "credentials:worker-test:{actor}:{service}"


def needs_worker(service_key: str, values: dict) -> list[str]:
    """The worker-only secrets the test of ``service_key`` would use that
    this process cannot open and that were not typed for the test: web then
    has the worker run it. Empty in the worker (it opens every value)."""
    if credentials.kek_configured():
        return []
    service = credentials.BY_KEY[service_key]
    return [
        n
        for n in service.names
        if n in credentials.WORKER_ONLY and values.get(n) in (None, "") and credentials.is_set(n)
    ]


def plain_values(service_key: str, values: dict) -> dict:
    """``values`` without any secret: what may go to the worker in a job's
    arguments (the job table is in the database; a secret never is)."""
    service = credentials.BY_KEY[service_key]
    plain = {f.name for f in service.fields if not f.secret and f.kind != credentials.TEST_ONLY}
    return {k: str(v) for k, v in values.items() if k in plain and v not in (None, "")}


def _digest(service_key: str, plain: dict) -> str:
    import hashlib
    import json

    text = json.dumps([service_key, sorted(plain.items())], separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _cache_key(actor_id: int, service_key: str) -> str:
    return _WORKER_TEST_KEY.format(actor=int(actor_id), service=service_key)


def request_worker_test(actor, service_key: str, plain: dict, *, request=None) -> None:
    """Queue the test for the worker (the person who asked keeps the
    result for WORKER_TEST_MINUTES). ``plain`` holds no secret."""
    from django.core.cache import cache
    from django.db import transaction
    from django.utils import timezone

    from core.tasks import test_saved_credentials

    plain = plain_values(service_key, plain)
    cache.set(
        _cache_key(actor.pk, service_key),
        {"waiting": True, "digest": _digest(service_key, plain), "at": timezone.now()},
        WORKER_TEST_MINUTES * 60,
    )
    transaction.on_commit(
        lambda: test_saved_credentials.defer(
            service_key=service_key, values=plain, actor_id=actor.pk
        )
    )


def run_for_person(service_key: str, values: dict) -> TestResult:
    """``run`` when a person pressed Test or Save."""
    result = run(service_key, values)
    if service_key == "ses" and result.ok:
        from comms import ses

        ses.ask_tracking_again()
    return result


def run_for_worker(service_key: str, plain: dict, actor_id: int) -> TestResult:
    """The worker's side: the service's test on the saved keys and the
    settings typed (never a secret), its result kept for the person who
    asked, and audited like a test in web."""
    from django.contrib.auth import get_user_model
    from django.core.cache import cache
    from django.utils import timezone

    from audit.services import record_event

    plain = plain_values(service_key, plain)
    credentials.forget()
    result = run_for_person(service_key, plain)
    actor = get_user_model().objects.filter(pk=actor_id).first()
    record_event(
        "system.credential_tested",
        actor=actor,
        outcome="success" if result.ok else "failure",
        metadata={"service": service_key, "ok": result.ok, "code": result.code, "worker": True},
    )
    cache.set(
        _cache_key(actor_id, service_key),
        {
            "waiting": False,
            "digest": _digest(service_key, plain),
            "at": timezone.now(),
            "ok": result.ok,
            "code": result.code,
            "words": result.words,
            "account_ref": result.account_ref,
        },
        WORKER_TEST_MINUTES * 60,
    )
    return result


def worker_test_shown(actor, service_key: str) -> dict | None:
    """The newest worker test this person asked for, for the page."""
    from django.core.cache import cache

    found = cache.get(_cache_key(actor.pk, service_key))
    if not found:
        return None
    return {**found, "minutes": WORKER_TEST_MINUTES}


def worker_result(actor, service_key: str, plain: dict) -> TestResult | None:
    """The worker's finished test of exactly these settings, asked for by
    this person in the last WORKER_TEST_MINUTES, else None."""
    found = worker_test_shown(actor, service_key)
    if not found or found.get("waiting"):
        return None
    if found.get("digest") != _digest(service_key, plain_values(service_key, plain)):
        return None
    return TestResult(
        bool(found.get("ok")),
        str(found.get("code") or ""),
        str(found.get("words") or ""),
        str(found.get("account_ref") or ""),
    )
