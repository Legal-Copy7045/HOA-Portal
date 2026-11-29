"""Gemini, used only to read scanned, signed ARC sign-off forms and bank
statement PDFs (D123, ``read_bank_statement``).

Sends the scanned file and the list of expected neighbors (reference and
address) and asks for JSON: which reference each signature is for, approve
or object, the printed name, the date and a confidence. Nothing here decides
anything: results are proposals that a person confirms (arc.signoffs).

Standard library only (urllib). The key comes from GEMINI_API_KEY and is sent
in a header, never in the URL. No personal data is logged.
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from core import credentials

log = logging.getLogger(__name__)

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_BYTES = 15 * 1024 * 1024  # inline data limit, with headroom
ALLOWED = {"application/pdf", "image/png", "image/jpeg"}
DEFAULT_MODEL = "gemini-2.5-flash"
MODEL_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}"


def api_key() -> str:
    """The Gemini key: Keys and connections (D93), else GEMINI_API_KEY."""
    return credentials.get("GEMINI_API_KEY") or ""


def ping() -> None:
    """Ask for the model's description (no data is sent): proves the key and
    the model name. Raises AIError."""
    key, model = api_key(), credentials.get("GEMINI_MODEL") or DEFAULT_MODEL
    if not key:
        raise AIError("No Gemini key is configured.")
    req = urllib.request.Request(  # noqa: S310 - fixed https endpoint
        MODEL_URL.format(model=urllib.parse.quote(model, safe="")),
        headers={"x-goog-api-key": key},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:  # noqa: S310  # nosec B310
            resp.read(65536)
    except urllib.error.HTTPError as exc:
        log.warning("gemini ping failed", extra={"status": exc.code})
        raise AIError(f"The reading service refused the key (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        log.warning("gemini ping failed", extra={"exc_type": type(exc).__name__})
        raise AIError("The reading service could not be reached.") from exc


class AIError(RuntimeError):
    """Reading failed; the message is safe to show to staff."""


PROMPT = (
    "This is a scanned paper form on which neighbors approve or object to a homeowner's "
    "architectural project. Each signature block has a reference like SO-12. For every "
    "block that has been filled in, return: reference, position ('approve' or 'object', "
    "from the ticked box), signer_name (as printed), signed_on (YYYY-MM-DD if a date is "
    "written, else empty), and confidence (0-100, how sure you are of the position and "
    "name). Skip blocks left blank. Expected blocks: {expected}"
)

SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "reference": {"type": "STRING"},
            "position": {"type": "STRING", "enum": ["approve", "object"]},
            "signer_name": {"type": "STRING"},
            "signed_on": {"type": "STRING"},
            "confidence": {"type": "INTEGER"},
        },
        "required": ["reference", "position", "signer_name", "confidence"],
    },
}


def read_signed_form(data: bytes, content_type: str, expected: list[dict]) -> list[dict]:
    key, model = api_key(), credentials.get("GEMINI_MODEL") or DEFAULT_MODEL
    if not key:
        raise AIError("No Gemini key is configured.")
    if content_type not in ALLOWED:
        raise AIError("Only PDF, PNG or JPEG scans can be read.")
    if len(data) > MAX_BYTES:
        raise AIError("The scan is too large to read automatically (15 MB at most).")
    body = {
        "contents": [
            {
                "parts": [
                    {"text": PROMPT.format(expected=json.dumps(expected))},
                    {
                        "inline_data": {
                            "mime_type": content_type,
                            "data": base64.b64encode(data).decode(),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": SCHEMA,
            "temperature": 0,
        },
    }
    url = ENDPOINT.format(model=urllib.parse.quote(model, safe=""))
    req = urllib.request.Request(  # noqa: S310 - fixed https endpoint
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:  # noqa: S310  # nosec B310
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        log.warning("gemini request failed", extra={"status": exc.code})
        raise AIError(f"The reading service refused the request (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        log.warning("gemini request failed", extra={"exc_type": type(exc).__name__})
        raise AIError("The reading service could not be reached.") from exc
    try:
        text = payload["candidates"][0]["content"]["parts"][0]["text"]
        items = json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise AIError("The reading service returned something unexpected.") from exc
    if not isinstance(items, list):
        raise AIError("The reading service returned something unexpected.")
    return [i for i in items if isinstance(i, dict)][:200]


# --- Bank statement PDFs (D123) ---------------------------------------------------------------
# The same pattern: the PDF goes to Gemini (the page says so before upload),
# the answer is only a proposal. Amounts come back as text and are parsed to
# exact cents by the portal (ledger.bankfeeds.imports), never as numbers.

STATEMENT_PROMPT = (
    "This PDF is a bank account statement. Return JSON with: period_start and period_end "
    "(YYYY-MM-DD, the statement period), opening_balance and closing_balance (as printed, "
    "as text, e.g. '1234.56'; a negative balance with a minus sign), account_last_four (the "
    "last four digits of the account number printed, else empty; never more digits), and "
    "lines: every "
    "transaction in the account activity, in order, each with page (the PDF page number, "
    "starting at 1), date (YYYY-MM-DD), description (as printed), amount (as text: money "
    "into the account positive, money out negative, e.g. '-45.00'), check_number (if "
    "printed, else empty) and balance (the running balance if printed, else empty). Do "
    "not include totals, summaries or balance lines as transactions. Do not invent lines."
)

STATEMENT_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "period_start": {"type": "STRING"},
        "period_end": {"type": "STRING"},
        "opening_balance": {"type": "STRING"},
        "closing_balance": {"type": "STRING"},
        "account_last_four": {"type": "STRING"},
        "lines": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "page": {"type": "INTEGER"},
                    "date": {"type": "STRING"},
                    "description": {"type": "STRING"},
                    "amount": {"type": "STRING"},
                    "check_number": {"type": "STRING"},
                    "balance": {"type": "STRING"},
                },
                "required": ["page", "date", "description", "amount"],
            },
        },
    },
    "required": ["period_start", "period_end", "opening_balance", "closing_balance", "lines"],
}

STATEMENT_MAX_LINES = 2000


def read_bank_statement(data: bytes) -> dict:
    """Ask Gemini to read a statement PDF. Returns the raw proposal (a dict:
    period, balances as text, lines); the caller validates every value.
    Raises AIError. Nothing about the statement is logged."""
    key, model = api_key(), credentials.get("GEMINI_MODEL") or DEFAULT_MODEL
    if not key:
        raise AIError("No Gemini key is configured.")
    if not data.startswith(b"%PDF-"):
        raise AIError("Only a PDF statement can be read.")
    if len(data) > MAX_BYTES:
        raise AIError("The statement is too large to read automatically (15 MB at most).")
    body = {
        "contents": [
            {
                "parts": [
                    {"text": STATEMENT_PROMPT},
                    {
                        "inline_data": {
                            "mime_type": "application/pdf",
                            "data": base64.b64encode(data).decode(),
                        }
                    },
                ]
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": STATEMENT_SCHEMA,
            "temperature": 0,
        },
    }
    url = ENDPOINT.format(model=urllib.parse.quote(model, safe=""))
    req = urllib.request.Request(  # noqa: S310 - fixed https endpoint
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310  # nosec B310
            payload = json.loads(resp.read(8 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        log.warning("gemini statement request failed", extra={"status": exc.code})
        raise AIError(f"The reading service refused the request (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        log.warning("gemini statement request failed", extra={"exc_type": type(exc).__name__})
        raise AIError("The reading service could not be reached.") from exc
    try:
        text = payload["candidates"][0]["content"]["parts"][0]["text"]
        result = json.loads(text)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise AIError("The reading service returned something unexpected.") from exc
    if not isinstance(result, dict) or not isinstance(result.get("lines"), list):
        raise AIError("The reading service returned something unexpected.")
    result["lines"] = [x for x in result["lines"] if isinstance(x, dict)][:STATEMENT_MAX_LINES]
    return result
