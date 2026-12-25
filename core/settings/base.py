"""Settings shared by every environment.

All configuration comes from environment variables (CLAUDE.md rule 2). Every
variable read here is documented in .env.example. Defaults are the *secure*
choice; local.py relaxes only what plain-HTTP localhost development needs.
"""

from pathlib import Path

import environ
from botocore.config import Config as BotoConfig

BASE_DIR = Path(__file__).resolve().parent.parent.parent

env = environ.Env()

# --- Core -------------------------------------------------------------------
SECRET_KEY = env("DJANGO_SECRET_KEY")
# Previous keys, still accepted for signatures and for opening secret choices
# sealed in the mixing pool (D68) after DJANGO_SECRET_KEY is rotated. Keep the
# old key here until every secret vote, election and anonymous survey open at
# the rotation has closed.
SECRET_KEY_FALLBACKS = env.list("DJANGO_SECRET_KEY_FALLBACKS", default=[])
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])
CSRF_TRUSTED_ORIGINS = env.list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])
USE_X_FORWARDED_HOST = False  # never trust a client-supplied Host override

SITE_NAME = env("SITE_NAME", default="Oak Creek Farms HOA")
# Shown on the sysadmin status page; start-portal.sh sets it to the git commit.
APP_VERSION = env("APP_VERSION", default="dev")


def _release() -> str:
    """The release number from VERSION (decision D37), e.g. "0.6.0"."""
    import re as _re

    try:
        text = (BASE_DIR / "VERSION").read_text().strip()
    except OSError:
        return "unknown"
    return text if _re.fullmatch(r"\d+\.\d+\.\d+", text) else "unknown"


APP_RELEASE = _release()
# "Install tonight" on System status runs the update at this hour, site time
# (America/New_York), when nobody is likely to be using the portal (D38).
UPDATE_NIGHTLY_HOUR = env.int("UPDATE_NIGHTLY_HOUR", default=4)
# The live portal or the test box fed by a masked production copy (D132):
# "production" (default) or "test", read once here. On the test box every
# page carries a TEST banner, all email goes to TEST_EMAIL_INBOX (nothing is
# sent while it is empty), texts to TEST_SMS_NUMBER, push is off, Stripe live
# keys and live bank feeds are refused, and the people-facing scheduled jobs
# are paused (core/environment.py).
ENVIRONMENT = env("ENVIRONMENT", default="production").strip().lower()
if ENVIRONMENT not in ("production", "test"):
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured('ENVIRONMENT must be "production" or "test"')
TEST_EMAIL_INBOX = env("TEST_EMAIL_INBOX", default="").strip()
TEST_SMS_NUMBER = env("TEST_SMS_NUMBER", default="").strip()
# The masked production copy (D132). On the test box: the seed of its own
# key pair (X25519 to decrypt copies, Ed25519 to sign its heartbeat), made
# there by start-portal.sh and never leaving it. On production: the seed of
# the key that signs each copy. Both server-only, like CREDENTIALS_KEK; the
# public halves are pasted on the other box's Keys and connections.
TEST_COPY_SEED = env("TEST_COPY_SEED", default="")
MASKCOPY_SIGNING_SEED = env("MASKCOPY_SIGNING_SEED", default="")
# The live database's name as configured, read before test runners rename
# it: the masker never touches this database (core/maskcopy.py).
LIVE_DATABASE_NAME = env.db("DATABASE_URL").get("NAME", "")
# seed_demo refuses to run unless this is true (never set it in production).
SEED_DEMO_ALLOWED = env.bool("SEED_DEMO_ALLOWED", default=False)
# Decision D21 (security review A3): a new board seat needs a second board
# member's approval. On in production; the POC turns it off (see production.py).
BOARD_SEAT_SECOND_APPROVAL = env.bool("BOARD_SEAT_SECOND_APPROVAL", default=True)

# Secret ballots, elections and anonymous surveys (D56): choices wait in a
# mixing pool with no identity and are written to the permanent tables in
# shuffled batches, in a separate transaction, keeping at least this many
# behind while voting is open; closing writes everything. Never below 2.
# Pooled choices are sealed with a key derived from DJANGO_SECRET_KEY (D68).
SECRET_BALLOT_MIX_MIN = max(2, env.int("SECRET_BALLOT_MIX_MIN", default=5))

# ARC neighbor sign-off (Milestone 3): single-use links expire after this
# many days. Gemini reads scanned signed forms when a key is set; a person
# always confirms what it reads (D-ARC-LOOK).
SIGNOFF_LINK_DAYS = env.int("SIGNOFF_LINK_DAYS", default=14)

# Off-site backups (Milestone 4): an S3-compatible bucket the HOA owns,
# separate from the portal's file store. Empty bucket = local backups only.
BACKUP_S3_BUCKET = env("BACKUP_S3_BUCKET", default="")
BACKUP_S3_ENDPOINT_URL = env("BACKUP_S3_ENDPOINT_URL", default="")
BACKUP_S3_ACCESS_KEY_ID = env("BACKUP_S3_ACCESS_KEY_ID", default="")
BACKUP_S3_SECRET_ACCESS_KEY = env("BACKUP_S3_SECRET_ACCESS_KEY", default="")
BACKUP_S3_REGION = env("BACKUP_S3_REGION", default="auto")
# Provider tests (D107): when set, one short "mail check" email a day goes to
# this address (an association mailbox, never a person's address on file).
PROVIDER_CANARY_EMAIL = env("PROVIDER_CANARY_EMAIL", default="")

# The read-only key for the off-site bucket (D137): saved on Keys and
# connections and carried by the recovery kit; on a new server "Restore from
# a recovery kit" writes these to .env (with the bucket, endpoint and region
# the kit names), so the newest off-site backup can be listed and fetched
# before the database is back. It can list and read, never write.
BACKUP_S3_READ_ACCESS_KEY_ID = env("BACKUP_S3_READ_ACCESS_KEY_ID", default="")
BACKUP_S3_READ_SECRET_ACCESS_KEY = env("BACKUP_S3_READ_SECRET_ACCESS_KEY", default="")
BACKUP_S3_READ_BUCKET = env("BACKUP_S3_READ_BUCKET", default="")
BACKUP_S3_READ_ENDPOINT_URL = env("BACKUP_S3_READ_ENDPOINT_URL", default="")
BACKUP_S3_READ_REGION = env("BACKUP_S3_READ_REGION", default="")
# The bucket's two secrets in .env go to the worker alone (D-KEYS, like the
# USPS and bounce mailbox passwords); web is told only that the read-only one
# is set, for the recovery kit's status lines.
BACKUP_S3_READ_SECRET_SET = env.bool("BACKUP_S3_READ_SECRET_SET", default=False)
# Services whose key is in .env and goes to the worker alone: their names, told to web
# and the worker alike, so both list the same logins on the emergency sheet.
WORKER_KEY_SERVICES = env.list("WORKER_KEY_SERVICES", default=[])
# The folder the portal is installed in on the server, for the commands on the emergency
# sheet. The server's scripts put it in .env when it isn't the installer's own (#507).
HOST_APP_DIR = env("HOST_APP_DIR", default="") or "/opt/hoa-portal"
# The test box (D132): public keys only, normally pasted on Keys and
# connections. On production, the test box's public key (copies are
# encrypted to it; its heartbeat is checked with it). On the test box,
# production's copy-signing public key (a copy not signed by it is refused).
TEST_BOX_PUBLIC_KEY = env("TEST_BOX_PUBLIC_KEY", default="")
PRODUCTION_COPY_PUBLIC_KEY = env("PRODUCTION_COPY_PUBLIC_KEY", default="")
GEMINI_API_KEY = env("GEMINI_API_KEY", default="")
GEMINI_MODEL = env("GEMINI_MODEL", default="gemini-flash-lite-latest")
# Absolute address used in emailed links (the worker has no request to ask).
PORTAL_BASE_URL = (env("PORTAL_BASE_URL", default="") or "http://localhost:8000").rstrip("/")
INVITE_TTL_HOURS = env.int("INVITE_TTL_HOURS", default=168)
# Two-person flows (decisions D4, D5)
SYSADMIN_NOMINATION_TTL_DAYS = env.int("SYSADMIN_NOMINATION_TTL_DAYS", default=7)
MFA_RESET_REQUEST_TTL_DAYS = env.int("MFA_RESET_REQUEST_TTL_DAYS", default=7)
MFA_RESET_CODE_TTL_HOURS = env.int("MFA_RESET_CODE_TTL_HOURS", default=24)

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.forms",
    "django.contrib.postgres",
    "simple_history",
    "procrastinate.contrib.django",
    "allauth",
    "allauth.account",
    "allauth.mfa",
    "axes",
    "core",
    "accounts",
    "audit",
    "community",
    "comms",
    "operations",
    "documents",
    "governance",
    "arc",
    "compliance",
    "analytics",
    "ledger",
    "payments",
    "reports",
]

AUTH_USER_MODEL = "accounts.User"

ADMIN_ENABLED = env.bool("ADMIN_ENABLED", default=False)
ADMIN_URL = env("ADMIN_URL", default="admin/")
if ADMIN_ENABLED:
    INSTALLED_APPS.insert(0, "django.contrib.admin")

MIDDLEWARE = [
    "core.middleware.RequestIDMiddleware",
    # One memo per request for community-wide settings (core.request_cache).
    "core.request_cache.RequestCacheMiddleware",
    "core.net.TrustedProxyMiddleware",
    "core.middleware.CommunityTimeZoneMiddleware",
    "core.uploads.RequestSizeLimitMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "csp.middleware.CSPMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # The request being served, for the sole board member's own-matter checks (D177).
    "core.sole_board.CurrentRequestMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # A submit-only address opened after a sign-in or a fresh check (owner 2026-12-02).
    "core.middleware.PostOnlyReturnMiddleware",
    # A change refused for want of a fresh check is kept and finished after it.
    "core.middleware.FreshResumeMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "accounts.middleware.RequireMFAMiddleware",
    # Owner 2026-12-21: owners stay signed in and may have a remembered device.
    "accounts.owner_session.OwnerSessionMiddleware",
    # D-BUSY: who is active now, noted for the person's own login (outside the
    # demo and preview middlewares below).
    "core.busy.PresenceMiddleware",
    # D164: whether this session used a passkey or app (the elevation guard).
    "core.elevation.ElevationSessionMiddleware",
    # Demo mode (D97, POC only): after the real user's MFA check.
    "core.demo_mode.DemoSwitchMiddleware",
    "core.features.FeatureGateMiddleware",
    "core.middleware.EmailUnavailableMiddleware",
    "core.preview.OwnerPreviewMiddleware",
    # A formal communication sent without the question box's script is asked
    # about on a page of its own (D-ASK).
    "core.send_confirm.SendConfirmMiddleware",
    "core.sysadmin_audit.SysadminRequestAuditMiddleware",
    "simple_history.middleware.HistoryRequestMiddleware",
    # Site use counts and the Clarity page policy (owner 2026-12-05): after
    # the CSP middleware, so it can widen one page's policy before the header.
    "analytics.middleware.SiteUseMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Must be last: turns an axes lockout into the lockout page.
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "core.urls"
WSGI_APPLICATION = "core.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.site",
                "core.context_processors.branding",
                "core.context_processors.appearance",
                "core.context_processors.navigation",
                "core.context_processors.login_background",
                "core.context_processors.demo_mode",
                "core.context_processors.setup_mode",
                "core.context_processors.sole_board",
                "core.context_processors.mail_hold",
            ],
        },
    },
]

# Forms render through our templates (templates/django/forms/).
FORM_RENDERER = "django.forms.renderers.TemplatesSetting"

# --- Database ---------------------------------------------------------------
# DATABASE_URL is the *runtime* (app role) connection. Migrations run in a
# separate one-shot process whose DATABASE_URL is the owner role (decision Q8).
DATABASES = {"default": env.db("DATABASE_URL")}
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DATABASE_CONN_MAX_AGE", default=600)
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

# The worker is woken instantly by Postgres notifications; polling is only a
# fallback, so once a minute is plenty (optimization review A7).
PROCRASTINATE_WORKER_DEFAULTS = {
    "fetch_job_polling_interval": 60,
    "abort_job_polling_interval": 60,
}
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
DB_APP_ROLE = env("DB_APP_ROLE", default="")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Cache (shared by all processes: login throttling, allauth rate limits) ---
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "hoa_cache",
        # Sign-in lockouts (axes), allauth's code limits and core.rate_limit keep their counts
        # here. Django's default of 300 entries culls a third of the keys once passed, so one
        # visitor making 300 failed sign-ins wiped every lockout and limit (release 0.145
        # security review BUG-001 / SEC-001). A cull removes expired rows first; live counters
        # stay until a million entries, which the edge's request limits keep out of reach.
        "OPTIONS": {"MAX_ENTRIES": 1_000_000},
    }
}

# --- Authentication (decisions D5, D6) ------------------------------------------
AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",  # must be first
    "allauth.account.auth_backends.AuthenticationBackend",
]
LOGIN_URL = "account_login"
LOGIN_REDIRECT_URL = "home"

ACCOUNT_ADAPTER = "accounts.adapter.AccountAdapter"
ACCOUNT_LOGIN_METHODS = {"email"}
# The sign-in page asks for the email once (owner 2026-12-20): the code request
# reads the password sign-in's field.
ACCOUNT_FORMS = {"request_login_code": "accounts.forms.SigninCodeForm"}
# No email to an address with no login (owner 2026-12-20: "The email address can't do
# anything"): a sign-in code or password reset asked for an unknown address sends
# nothing, and the page answers the same either way (no account enumeration).
ACCOUNT_EMAIL_UNKNOWN_ACCOUNTS = False
# The email to a known address goes after the answer (accounts/later_mail.py, #407); the
# tests send it at once.
SIGNIN_MAIL_INLINE = False
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]  # signup is closed anyway
ACCOUNT_USER_MODEL_USERNAME_FIELD = None
ACCOUNT_UNIQUE_EMAIL = True
ACCOUNT_USER_DISPLAY = "core.people.display_name"  # names, never "User #1"
# Invitations prove the address; there is no self-service email change.
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_PREVENT_ENUMERATION = True
ACCOUNT_SESSION_REMEMBER = False
ACCOUNT_LOGIN_ON_PASSWORD_RESET = False
ACCOUNT_LOGOUT_ON_PASSWORD_CHANGE = False
ACCOUNT_REAUTHENTICATION_REQUIRED = True
# Re-authentication before sensitive changes (adding or removing an
# authenticator, recovery codes) never accepts an emailed code: email is not
# a factor (D5; security review B6). Password or an authenticator only.
ACCOUNT_REAUTHENTICATION_METHODS = ("password", "mfa")
# Emailed sign-in code instead of a password (D5): first factor only.
ACCOUNT_LOGIN_BY_CODE_ENABLED = True
# Owner 2026-12-21 ("frictionless ... not a nuclear facility"): 15 minutes and 5 tries
# (an 8-character random code; still a first factor only).
ACCOUNT_LOGIN_BY_CODE_TIMEOUT = 900
ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS = 5
ACCOUNT_RATE_LIMITS = {
    # D6: per-email ceiling regardless of IP; axes handles email+IP below.
    "login_failed": "10/m/ip,20/h/key",
    # D58: "lost my phone and recovery codes" form, per client and per address.
    "account_recovery": "10/h/ip,3/h/key",
    # D62: "Ask the board for a new setup link" on Can't sign in?
    "setup_link_request": "10/h/ip,3/h/key",
    # 0.117 (Aikido scan): the passkey or app step after an emailed reset link,
    # per login and per client, so a stolen mailbox cannot guess app codes.
    "password_reset_verify": "20/h/ip,5/h/key",  # nosec B105 - a rate, not a password
    # D-SIGNIN-EASY: the sign-in page's "passkey canceled" count, per client and for everyone
    # together (each one is kept in the audit log; #431 EXP-001).
    "passkey_canceled": "20/h/ip,1000/d/key",
}
# D58: emailed password reset links work once (the token changes with the
# password) and only for an hour. The link still needs the passkey or app.
PASSWORD_RESET_TIMEOUT = env.int("PASSWORD_RESET_TIMEOUT_SECONDS", default=3600)
ACCOUNT_EMAIL_SUBJECT_PREFIX = ""

MFA_SUPPORTED_TYPES = ["totp", "recovery_codes", "webauthn"]
MFA_ADAPTER = "accounts.mfa_adapter.MFAAdapter"
MFA_PASSKEY_LOGIN_ENABLED = True
MFA_PASSKEY_SIGNUP_ENABLED = False
MFA_TRUST_ENABLED = False  # never skip the second factor on a "trusted" browser
MFA_TOTP_ISSUER = env("SITE_NAME", default="Oak Creek Farms HOA")
# Accept the code from the neighboring 30-second window too (RFC 6238 s.5.2),
# so a code typed as it rolls over, or a few seconds of clock drift, still works.
MFA_TOTP_TOLERANCE = 1
MFA_WEBAUTHN_ALLOW_INSECURE_ORIGIN = False
MFA_RECOVERY_CODE_COUNT = 10

# django-axes: failures for one email from one IP -> a lockout (D6, eased by D-SIGNIN-EASY).
AXES_HANDLER = "axes.handlers.cache.AxesCacheHandler"  # no per-attempt DB rows
# Owner 2026-12-21: 10 wrong passwords, then 15 minutes (a password never signs in alone).
AXES_FAILURE_LIMIT = env.int("AXES_FAILURE_LIMIT", default=10)
AXES_COOLOFF_TIME = env.float("AXES_COOLOFF_HOURS", default=0.25)
AXES_LOCKOUT_PARAMETERS = [["username", "ip_address"]]
AXES_RESET_ON_SUCCESS = True
AXES_CLIENT_IP_CALLABLE = "core.net.client_network"  # an IPv6 /64 counts once
AXES_USERNAME_CALLABLE = "accounts.auth.axes_username"
AXES_LOCKOUT_TEMPLATE = "account/lockout.html"
AXES_VERBOSE = False

# --- Passwords --------------------------------------------------------------
# 12 characters minimum, and a mix of kinds: the owner's choice, stricter than NIST SP
# 800-63B rev 4, which asks for length without composition rules. 12, not 15, because every
# account also needs a second factor (decisions Q5/Q5b).
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "accounts.validators.BreachedPasswordValidator"},
    # Owner 2026-12-20: a password, when someone chooses to set one, must be complex.
    {"NAME": "accounts.validators.ComplexPasswordValidator"},
]
# HIBP k-anonymity check (decision D3). Only a 5-character hash prefix leaves.
PASSWORD_BREACH_CHECK = env.bool("PASSWORD_BREACH_CHECK", default=True)
PASSWORD_BREACH_CHECK_TIMEOUT = env.float("PASSWORD_BREACH_CHECK_TIMEOUT", default=3.0)

# --- I18N -------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = env("TIME_ZONE", default="America/New_York")
USE_I18N = True
USE_TZ = True

# --- Static and media -------------------------------------------------------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

# Uploads never touch local disk (CLAUDE.md): private S3-compatible bucket
# under random keys, streamed only through the app after an authorization
# check (D57, docs/claude/security.md), never handed out as a signed URL.
# Signed-URL generation is off (SEC-003): a stray ``.url`` call yields a
# plain address the private bucket refuses, never a working bearer link.
# S3_SIGNED_URL_TTL_SECONDS is no longer read.
# The server's own file store. Since D136 the backend is core.file_store's
# PortalStorage: these options, or Cloudflare R2 (keys on Keys and
# connections) once a "Move files to Cloudflare R2" server task has copied and
# checked every file.
FILE_STORE_LOCAL_OPTIONS = {
    "endpoint_url": env("S3_ENDPOINT_URL", default=None),
    "bucket_name": env("S3_BUCKET", default=""),
    "access_key": env("S3_ACCESS_KEY_ID", default=""),
    "secret_key": env("S3_SECRET_ACCESS_KEY", default=""),
    "region_name": env("S3_REGION", default="auto"),
    "signature_version": "s3v4",
    "addressing_style": "path",
    "default_acl": None,
    "querystring_auth": False,
    "file_overwrite": False,
    # Send upload checksums only when the store requires them. Newer
    # boto3 adds one to every upload by default, which S3-compatible
    # stores such as SeaweedFS can reject (POC, 2026-11).
    "client_config": BotoConfig(
        request_checksum_calculation=env("S3_CHECKSUMS", default="when_required"),
        response_checksum_validation=env("S3_CHECKSUMS", default="when_required"),
    ),
}
# The restore drill's throwaway copy (D136): never the R2 switch in its data.
FILE_STORE_FORCE_LOCAL = env.bool("FILE_STORE_FORCE_LOCAL", default=False)
STORAGES = {
    "default": {"BACKEND": "core.file_store.PortalStorage", "OPTIONS": FILE_STORE_LOCAL_OPTIONS},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Document uploads (CLAUDE.md "File uploads")
DOCUMENT_MAX_BYTES = env.int("DOCUMENT_MAX_BYTES", default=25 * 1024 * 1024)
# Malware scanning: "none" (record as unscanned) or "clamd" (host:port in
# DOCUMENT_CLAMD_ADDRESS). With DOCUMENT_REQUIRE_CLEAN_SCAN, only files a
# scanner marked clean can be downloaded.
DOCUMENT_SCANNER = env("DOCUMENT_SCANNER", default="none")
DOCUMENT_CLAMD_ADDRESS = env("DOCUMENT_CLAMD_ADDRESS", default="")
DOCUMENT_REQUIRE_CLEAN_SCAN = env.bool("DOCUMENT_REQUIRE_CLEAN_SCAN", default=False)
# The scan reader's Unix socket (core/pdf_reader.py, D-SCAN-READER): the container without keys
# or network that opens people's PDF files with OCRmyPDF and Ghostscript. Without one those
# programs run in the process itself, which production never does (production.py).
SCAN_READER_SOCKET = env("SCAN_READER_SOCKET", default="")
SCAN_READER_LOCAL = True
# Files per ARC request, violation or invoice. Attachments are permanent, so
# this stops one account filling the bucket.
# How long a new login (fresh invitation or assisted reset) has to enroll a
# passkey or authenticator app, in that same browser session (finding B2).
MFA_ENROLLMENT_WINDOW_SECONDS = env.int("MFA_ENROLLMENT_WINDOW_SECONDS", default=3600)
ATTACHMENTS_PER_OBJECT_MAX = env.int("ATTACHMENTS_PER_OBJECT_MAX", default=40)
# Register import (D54): days an uploaded register file is kept (it holds
# owners' names and emails); the record of the import stays.
REGISTER_IMPORT_FILE_DAYS = env.int("REGISTER_IMPORT_FILE_DAYS", default=30)
FILE_UPLOAD_HANDLERS = [
    "core.uploads.LimitedUploadHandler",
    "django.core.files.uploadhandler.MemoryFileUploadHandler",
    "django.core.files.uploadhandler.TemporaryFileUploadHandler",
]

# Ledger, decision D21: the board posts late fees from the late list with a
# button (on by default); the daily task posts them automatically only under
# the board's standing approval (Settings, Automations; D-LATE-FEE-AUTO). This
# setting is the server's emergency off switch for both.
LEDGER_LATE_FEES_ENABLED = env.bool("LEDGER_LATE_FEES_ENABLED", default=True)
# Online payments (D32-payments): "none" or "stripe" (hosted Checkout; the app
# never sees card or bank numbers). The key lives only in the server's .env:
# a Stripe restricted key (rk_...) with read-only rights except Checkout
# Sessions. Test keys are refused in production; live keys only in
# production, and they take no payment until Allow live payments is on (Keys
# and connections, payments/providers.py).
PAYMENTS_PROVIDER = env("PAYMENTS_PROVIDER", default="none")
STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", default="")
PAYMENTS_LIVE_ALLOWED = env.bool("PAYMENTS_LIVE_ALLOWED", default=False)
# In .env it can only hold live payments back ("false"); "true" allows nothing
# by itself, and empty the portal decides (payments.providers.live_allowed).
PAYMENTS_LIVE_ALLOWED_ENV = env("PAYMENTS_LIVE_ALLOWED", default="")
# Where this server runs: "local", "poc" or "production" (production
# settings default to "production").
DEPLOYMENT_STAGE = env("DEPLOYMENT_STAGE", default="local")

# --- Installable app: push notifications (Milestone 4) ---------------------------------
# Web Push (VAPID) keys: base64url, as printed by `manage.py generate_vapid_keys`.
# Push is off while either key is empty (and while the board leaves the
# "push" feature off). The subject is a mailto: or https: contact for the
# push services.
VAPID_PUBLIC_KEY = env("VAPID_PUBLIC_KEY", default="")
VAPID_PRIVATE_KEY = env("VAPID_PRIVATE_KEY", default="")
VAPID_SUBJECT = env("VAPID_SUBJECT", default="")
# Push services the portal will post to (subscriptions elsewhere are refused,
# so a browser cannot point the server at an arbitrary address).
PUSH_ALLOWED_HOSTS = env.list(
    "PUSH_ALLOWED_HOSTS",
    default=[
        "fcm.googleapis.com",
        "updates.push.services.mozilla.com",
        "push.services.mozilla.com",
        "web.push.apple.com",
        "notify.windows.com",
    ],
)

# --- Text messages for urgent notices (Milestone 4) -------------------------------------
# "none" (off) or "twilio" (Twilio's Messages API, or a compatible service at
# SMS_API_BASE). Credentials from the environment only.
SMS_PROVIDER = env("SMS_PROVIDER", default="none")
SMS_ACCOUNT_SID = env("SMS_ACCOUNT_SID", default="")
SMS_AUTH_TOKEN = env("SMS_AUTH_TOKEN", default="")
SMS_FROM = env("SMS_FROM", default="")
SMS_API_BASE = env("SMS_API_BASE", default="https://api.twilio.com")

# --- Bank feed (optional feature "bank_feeds", D32-bankfeeds, D123) -------------------
# SimpleFIN Bridge: the Access URL is entered on Keys and connections (a Setup
# Token, claimed once by the portal). SIMPLEFIN_ACCESS_URL here is only the
# server fallback, given to the worker alone (D-KEYS, 2026-12-02: the worker
# syncs); web is told only that one is set (SIMPLEFIN_ACCESS_URL_SET).
# SIMPLEFIN_HOSTS: the only hosts the feed ever calls.
SIMPLEFIN_ACCESS_URL = env("SIMPLEFIN_ACCESS_URL", default="")
SIMPLEFIN_ACCESS_URL_SET = env.bool("SIMPLEFIN_ACCESS_URL_SET", default=False)
SIMPLEFIN_HOSTS = env.list(
    "SIMPLEFIN_HOSTS", default=["beta-bridge.simplefin.org", "bridge.simplefin.org"]
)
# Year-end packages (D71): the manifest's HMAC key. Empty: a key derived from
# the Django secret (verifiable on the server only).
BOOKS_PACKAGE_KEY = env("BOOKS_PACKAGE_KEY", default="")

# --- Vendor onboarding (optional feature "vendor_onboarding", D79) -------------------
# Key that encrypts vendors' uploaded documents (W-9s, insurance certificates)
# at the application layer (AES-256-GCM, key derived with HKDF). Generated on
# the server by infra/poc/set-vendor-key.sh, never typed or put in the
# repository; keep a copy apart from the backups (D79). Old keys go in the
# fallbacks (comma-separated) while files are re-encrypted. Without a key the
# feature refuses uploads and viewing.
VENDOR_DOCUMENT_KEY = env("VENDOR_DOCUMENT_KEY", default="")
VENDOR_DOCUMENT_KEY_FALLBACKS = env.list("VENDOR_DOCUMENT_KEY_FALLBACKS", default=[])

# --- USPS tracking: Informed Visibility scans (optional feature "usps_tracking", D60) ----
# The HOA's Business Customer Gateway login, put into the server's .env by
# infra/poc/set-usps.sh (never through the web app). "cat" is USPS's test
# environment, "production" the real one. The hosts default to USPS's own for
# that environment; overrides must be *.usps.com names (comms/usps_iv.py).
USPS_IV_ENVIRONMENT = env("USPS_IV_ENVIRONMENT", default="cat")
USPS_IV_USERNAME = env("USPS_IV_USERNAME", default="")
USPS_IV_PASSWORD = env("USPS_IV_PASSWORD", default="")
# Only the worker container receives the password (docker-compose.yml); the
# web container gets this flag so its status lines know one is set (D87).
USPS_IV_PASSWORD_SET = env.bool("USPS_IV_PASSWORD_SET", default=False)
USPS_IV_API_HOST = env("USPS_IV_API_HOST", default="")
USPS_IV_AUTH_HOST = env("USPS_IV_AUTH_HOST", default="")

# --- Bounced email: a bounce mailbox read over IMAP over TLS (D74) -----------------
# Optional feature "bounce_tracking". The mailbox login goes into the server's
# .env through infra/poc/set-bounce-mailbox.sh (never through the web app).
# The portal connects only to BOUNCE_IMAP_HOST (TLS, certificate verified).
# BOUNCE_RETURN_PATH (e.g. bounces@example.org, not a secret) makes outgoing
# mail's envelope sender bounces+<token>@example.org so bounces land there.
BOUNCE_IMAP_HOST = env("BOUNCE_IMAP_HOST", default="")
BOUNCE_IMAP_PORT = env.int("BOUNCE_IMAP_PORT", default=993)
BOUNCE_IMAP_USER = env("BOUNCE_IMAP_USER", default="")
BOUNCE_IMAP_PASSWORD = env("BOUNCE_IMAP_PASSWORD", default="")
# The password reaches the worker only (it reads the mailbox; EXP-003); the
# web container is told that one is set, for the status lines.
BOUNCE_IMAP_PASSWORD_SET = env.bool("BOUNCE_IMAP_PASSWORD_SET", default=False)
BOUNCE_IMAP_FOLDER = env("BOUNCE_IMAP_FOLDER", default="INBOX")
BOUNCE_RETURN_PATH = env("BOUNCE_RETURN_PATH", default="")

# --- Keys and connections (D93) ---------------------------------------------------------
# Third-party service keys a sysadmin enters on System status -> Keys and
# connections are stored encrypted in the database under a key derived (HKDF,
# its own label) from this key-encryption key: never DJANGO_SECRET_KEY, never
# in the database or the backups. make-env.sh / start-portal.sh create it on
# the server when it is missing; only web and worker receive it. Without it the
# page refuses to save and saved values are not read (fail closed); the .env
# values below stay the fallback.
CREDENTIALS_KEK = env("CREDENTIALS_KEK", default="")
# Split between web and worker (D-KEYS, review EXP-002): the root key above is
# given to the worker only. Web gets the root key's public key (not a secret;
# it seals what it saves for the worker), web's own narrower key, which opens
# only the values web needs while answering a request, and the root key's id
# (for the recovery kit's comparison, D137). start-portal.sh makes the web
# key and writes the public key and id from the root key on every start.
CREDENTIALS_WEB_KEK = env("CREDENTIALS_WEB_KEK", default="")
CREDENTIALS_PUBLIC_KEY = env("CREDENTIALS_PUBLIC_KEY", default="")
CREDENTIALS_KEK_ID = env("CREDENTIALS_KEK_ID", default="")
# The server agent's public key as the agent itself wrote it on the host
# (EXP-001 of the 0.61.0 review): a folder bind-mounted read-only into the
# worker alone (docker-compose.tunnel.yml). The worker seals the Ubuntu Pro
# token only when this file and the key published in the database agree.
AGENT_PUBLIC_KEY_FILE = env("AGENT_PUBLIC_KEY_FILE", default="/run/hoa-agent/agent-key.pub")
# Error reports (DEBUG pages, mailed reports) hide it too: Django's own
# filter does not match "KEK" (review EXP-007, 0.44.0).
DEFAULT_EXCEPTION_REPORTER_FILTER = "core.errors.PortalExceptionReporterFilter"
# How long a process keeps the saved values before reading them again (a
# save in the same process is seen at once; web and worker within this).
CREDENTIALS_CACHE_SECONDS = env.int("CREDENTIALS_CACHE_SECONDS", default=15)

# --- Email ------------------------------------------------------------------
# The real transport; core.email.RedirectingBackend wraps it (POC redirect, D2).
EMAIL_BACKEND = "core.email.RedirectingBackend"
EMAIL_TRANSPORT_BACKEND = env(
    "EMAIL_TRANSPORT_BACKEND", default="django.core.mail.backends.smtp.EmailBackend"
)
EMAIL_HOST = env("EMAIL_HOST", default="localhost")
EMAIL_PORT = env.int("EMAIL_PORT", default=587)
EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")
EMAIL_USE_TLS = env.bool("EMAIL_USE_TLS", default=False)
EMAIL_USE_SSL = env.bool("EMAIL_USE_SSL", default=False)
EMAIL_TIMEOUT = env.int("EMAIL_TIMEOUT", default=20)
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="portal@example.com")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
# Which relay sends the mail (comms/smtp2go.py, comms/ses.py): "smtp" (the EMAIL_HOST settings
# above, the default), "ses" (below) or "smtp2go" (SMTP2Go's HTTP API; delivery and bounces
# are then read back from SMTP2Go's activity API, pull only, no webhook, and
# no bounce mailbox is needed). SMTP2GO_API_KEY goes into the server's .env
# only through infra/poc/set-smtp2go.sh. SMTP2GO_REGION: global, us, eu or au
# (the API host; only SMTP2Go's own hosts are ever contacted).
EMAIL_PROVIDER = env("EMAIL_PROVIDER", default="smtp").strip().lower()
SMTP2GO_API_KEY = env("SMTP2GO_API_KEY", default="")
SMTP2GO_REGION = env("SMTP2GO_REGION", default="global").strip().lower()
SMTP2GO_TIMEOUT = env.int("SMTP2GO_TIMEOUT", default=15)
# Amazon SES (0.87.0, comms/ses.py): EMAIL_PROVIDER=ses, the alternative to
# SMTP2Go (raw SendEmail; delivery reports pulled from an SQS queue, no
# webhook). Only email.<region>.amazonaws.com and sqs.<region>.amazonaws.com
# are contacted. Entered on Keys and connections (D93); these .env values are
# the fallback (set-ses.sh).
SES_REGION = env("SES_REGION", default="").strip().lower()
SES_ACCESS_KEY_ID = env("SES_ACCESS_KEY_ID", default="")
SES_SECRET_ACCESS_KEY = env("SES_SECRET_ACCESS_KEY", default="")
SES_CONFIGURATION_SET = env("SES_CONFIGURATION_SET", default="")
SES_QUEUE_URL = env("SES_QUEUE_URL", default="")
SES_TIMEOUT = env.int("SES_TIMEOUT", default=15)
# The print-and-mail service (D155, comms/postgrid.py). The key is
# entered on Keys and connections; this is only the fallback, empty by default.
POSTGRID_API_KEY = env("POSTGRID_API_KEY", default="")
POSTGRID_TIMEOUT = env.int("POSTGRID_TIMEOUT", default=30)
# DocuPost, the second print-and-mail service (comms/docupost.py): the token is
# entered on Keys and connections; this is only the fallback, empty by default.
DOCUPOST_API_TOKEN = env("DOCUPOST_API_TOKEN", default="")
DOCUPOST_TIMEOUT = env.int("DOCUPOST_TIMEOUT", default=30)
# Click2Mail, the third print-and-mail service (comms/click2mail.py): its
# login is entered on Keys and connections; staging mails nothing.
CLICK2MAIL_ENVIRONMENT = env("CLICK2MAIL_ENVIRONMENT", default="staging")
CLICK2MAIL_USERNAME = env("CLICK2MAIL_USERNAME", default="")
CLICK2MAIL_PASSWORD = env("CLICK2MAIL_PASSWORD", default="")
CLICK2MAIL_TIMEOUT = env.int("CLICK2MAIL_TIMEOUT", default=30)
# POC only: deliver every message to one inbox (decision Q2). Unset in production.
EMAIL_REDIRECT_ALL_TO = env("EMAIL_REDIRECT_ALL_TO", default="")

# --- Sessions, cookies, transport security ----------------------------------
SESSION_COOKIE_SECURE = env.bool("SESSION_COOKIE_SECURE", default=True)
CSRF_COOKIE_SECURE = env.bool("CSRF_COOKIE_SECURE", default=True)
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = env.int("SESSION_COOKIE_AGE", default=12 * 60 * 60)
SESSION_EXPIRE_AT_BROWSER_CLOSE = False

SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
# Static files are for this site only: no "Access-Control-Allow-Origin: *",
# and Cross-Origin-Resource-Policy on every file (weekly scan 2026-12-17).
from core.static_headers import add_headers as _static_file_headers  # noqa: E402

WHITENOISE_ADD_HEADERS_FUNCTION = _static_file_headers
X_FRAME_OPTIONS = "DENY"
SECURE_SSL_REDIRECT = env.bool("SECURE_SSL_REDIRECT", default=False)
# The container healthcheck calls /healthz over plain HTTP from inside.
SECURE_REDIRECT_EXEMPT = [r"^healthz$"]

# Reverse proxy trust (decision D6). Empty = trust no proxy headers.
TRUSTED_PROXY_CIDRS = env.list("TRUSTED_PROXY_CIDRS", default=[])
CLIENT_IP_HEADER = env("CLIENT_IP_HEADER", default="CF-Connecting-IP")
# An empty value (the tunnel overlay passes one when .env leaves it out)
# means the default here, never a start-up error (CodeRabbit sweep);
# production then applies its one-year default.
_hsts_base = env("SECURE_HSTS_SECONDS", default="").strip()
SECURE_HSTS_SECONDS = int(_hsts_base) if _hsts_base else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool("SECURE_HSTS_INCLUDE_SUBDOMAINS", default=False)
SECURE_HSTS_PRELOAD = False

# Content Security Policy (django-csp 4). Everything self-hosted; no inline
# script or style, no third-party origins.
CONTENT_SECURITY_POLICY = {
    "DIRECTIVES": {
        "default-src": ["'self'"],
        "script-src": ["'self'"],
        "style-src": ["'self'"],
        "img-src": ["'self'", "data:"],
        "font-src": ["'self'"],
        "connect-src": ["'self'"],
        "form-action": ["'self'"],
        "frame-ancestors": ["'none'"],
        "base-uri": ["'none'"],
        "object-src": ["'none'"],
        # Installable app: the service worker and manifest come from this site only.
        "worker-src": ["'self'"],
        "manifest-src": ["'self'"],
    },
}

# Site use counts (analytics.recorder, owner 2026-12-05): always on in the
# portal; off in the test settings so other tests' query counts stay exact
# (the site use tests switch it on).
SITE_USE_RECORDING = True
# Who is active now, for the warning before a restart (D-BUSY, core.busy).
PRESENCE_RECORDING = True

# --- Audit (decision D7) ------------------------------------------------------
# Key for hashing identifiers we must not store in clear (unknown login emails).
AUDIT_HASH_KEY = env("AUDIT_HASH_KEY", default="")
AUDIT_IP_RETENTION_DAYS = env.int("AUDIT_IP_RETENTION_DAYS", default=365)

# --- Governance rules from the Declaration/bylaws (CLAUDE.md rule 6) ----------
# Officers must hold an active board seat (decision D1, 1a).
OFFICERS_REQUIRE_BOARD_SEAT = env.bool("OFFICERS_REQUIRE_BOARD_SEAT", default=True)
OFFICERS_REQUIRE_BOARD_SEAT_CITATION = env("OFFICERS_REQUIRE_BOARD_SEAT_CITATION", default="")

# --- Logging ----------------------------------------------------------------
LOG_LEVEL = env("LOG_LEVEL", default="INFO")
# Error reports (0.82.0): count logged problems for Server > Error reports.
# The tests switch it off (core/settings/test.py) and on where they test it.
ISSUE_LOG_CAPTURE = True
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "core.logging.JsonFormatter"}},
    "handlers": {
        "stdout": {"class": "logging.StreamHandler", "formatter": "json"},
        # Error reports (0.82.0): warnings and errors of the portal's own code,
        # failed mail sends and failed jobs, counted for Server > Error reports
        # (event names, codes and code locations only; core/issue_log.py).
        "issues": {"class": "core.issue_log.IssueLogHandler", "level": "WARNING"},
    },
    "root": {"handlers": ["stdout", "issues"], "level": LOG_LEVEL},
    "loggers": {
        # Request-level errors are summarised by our formatter (no bodies).
        "django.request": {"level": "ERROR", "propagate": True},
        "django.security": {"level": "WARNING", "propagate": True},
        "procrastinate": {"level": "WARNING", "propagate": True},
    },
}
