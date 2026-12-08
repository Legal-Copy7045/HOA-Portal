"""Settings for the accelerated simulation (regression stage ``simulation``, D102).

The test settings (fast hashing, no outside calls, throwaway keys) on the
simulation's own database (``SIM_DATABASE_URL``, default ``hoa_sim`` on the
local Postgres), files on disk under ``regression/out/simulation/media/<db>``
so a snapshot can be served, and every outside service replaced by the fakes
in ``regression/simulation/fakes.py`` (installed by the engine, never here).
Every key below is a marked, test-only value: nothing here is a secret.
"""

import os
from pathlib import Path

os.environ.setdefault(
    "DATABASE_URL",
    os.environ.get("SIM_DATABASE_URL", "postgres://hoa_owner:hoa_owner@localhost:5432/hoa_sim"),
)
os.environ.setdefault("SEED_DEMO_ALLOWED", "true")

from core.settings.test import *  # noqa: F403

OUT = Path(__file__).resolve().parent.parent / "out" / "simulation"


def media_dir(database_url: str) -> Path:
    name = (database_url.rsplit("/", 1)[-1] or "default").split("?", 1)[0]
    safe = "".join(c for c in name if c.isalnum() or c in "_-") or "default"
    return OUT / "media" / safe


MEDIA_DIR = media_dir(os.environ["DATABASE_URL"])
STORAGES["default"] = {  # noqa: F405
    "BACKEND": "django.core.files.storage.FileSystemStorage",
    "OPTIONS": {"location": str(MEDIA_DIR)},
}
SEED_DEMO_ALLOWED = True
DEPLOYMENT_STAGE = "poc"
PORTAL_BASE_URL = "https://portal.example.org"
# Email: the SMTP2Go relay, answered by the fake (fakes.FakeSmtp2go); the
# messages also land in django.core.mail.outbox through locmem.
EMAIL_BACKEND = "core.email.RedirectingBackend"
EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
# SIM_EMAIL_PROVIDER=ses runs it through Amazon SES's fake instead (0.87.0).
EMAIL_PROVIDER = os.environ.get("SIM_EMAIL_PROVIDER", "smtp2go").strip().lower()
SMTP2GO_API_KEY = "api-SIMONLY0123456789ABCDEFnotreal"  # nosec B105 - fake relay only, not-a-secret
SMTP2GO_REGION = "global"
# Assembled so they are never literal key-shaped strings; fake SES only.
SES_REGION = "us-east-1"
SES_ACCESS_KEY_ID = "AKIA" + "SIMONLYNOTREAL00"  # nosec B105 - not-a-secret
SES_SECRET_ACCESS_KEY = "SIMONLY" + "x" * 33  # nosec B105 - not-a-secret
SES_CONFIGURATION_SET = "portal-sim"
SES_QUEUE_URL = "https://sqs.us-east-1.amazonaws.com/" + "000000000000/portal-sim-reports"
EMAIL_REDIRECT_ALL_TO = ""
# Stripe in test mode, answered by payments/tests/fake_stripe.py. The key is
# assembled so it is never a literal key-shaped string.
PAYMENTS_PROVIDER = "stripe"
STRIPE_SECRET_KEY = "rk_" + "test_" + "SIMULATION" * 3  # nosec B105 - fake Stripe, not-a-secret
# Bank feed (SimpleFIN, answered by fakes.FakeBank), vendor documents, books
# package: throwaway values. The Access URL is assembled so it is never a
# literal credential-shaped string.
SIMPLEFIN_ACCESS_URL = "https://" + "sim:" + "sim-only" + "@beta-bridge.simplefin.org/simplefin"
VENDOR_DOCUMENT_KEY = "sim-only-vendor-document-key-not-a-secret-0123"  # nosec B105
BOOKS_PACKAGE_KEY = "sim-only-books-package-key-not-a-secret-0123456"  # nosec B105
GEMINI_API_KEY = ""  # the AI reader is the fake (fakes.fake_ai)
USPS_IV_USERNAME = ""
USPS_IV_PASSWORD = ""  # nosec B105 - off
# Outside services the simulation has no fake for are pinned off here, whatever
# the shell exports (review EXP-002, 0.47.0); netguard.py is the backstop.
SMS_PROVIDER = "none"
SMS_ACCOUNT_SID = ""
SMS_AUTH_TOKEN = ""  # nosec B105 - off
SMS_FROM = ""
VAPID_PUBLIC_KEY = ""
VAPID_PRIVATE_KEY = ""
VAPID_SUBJECT = ""
BACKUP_S3_BUCKET = ""
BACKUP_S3_ENDPOINT_URL = ""
BACKUP_S3_ACCESS_KEY_ID = ""
BACKUP_S3_SECRET_ACCESS_KEY = ""  # nosec B105 - off
BACKUP_S3_READ_ACCESS_KEY_ID = ""
BACKUP_S3_READ_SECRET_ACCESS_KEY = ""  # nosec B105 - off
BACKUP_S3_READ_BUCKET = ""
BACKUP_S3_READ_ENDPOINT_URL = ""
BOUNCE_IMAP_HOST = ""
BOUNCE_IMAP_USER = ""
BOUNCE_IMAP_PASSWORD = ""  # nosec B105 - off
PASSWORD_BREACH_CHECK = False
SECRET_BALLOT_MIX_MIN = 2
LOGGING["root"]["level"] = "ERROR"  # noqa: F405
for _name in list(LOGGING.get("loggers", {})):  # noqa: F405
    LOGGING["loggers"][_name]["level"] = "ERROR"  # noqa: F405
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
# Malware scanning as in production: every upload is scanned (the fake
# scanner in fakes.py answers "clean") and only clean files may be opened.
DOCUMENT_SCANNER = "clamd"
DOCUMENT_CLAMD_ADDRESS = "fake-clamd:3310"
DOCUMENT_REQUIRE_CLEAN_SCAN = True
