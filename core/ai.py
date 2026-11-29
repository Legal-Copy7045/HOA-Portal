"""Gemini: reading scanned, signed ARC sign-off forms, and drafting the
President's letter from its approved facts sheet (D128, ``write_letter``:
only the facts sheet and a style brief are sent, never owner data).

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


# --- The President's letter (D128) ---------------------------------------------------------

LETTER_MAX_CHARS = 12_000


def write_letter(brief: str, facts_json: str) -> str:
    """Draft the President's letter: the style brief as the system
    instruction and the approved facts sheet (JSON) as the only content.
    Nothing else is sent: no names, no owner data, no portal records. Returns
    the draft text (plain paragraphs and "## " headings). Raises AIError."""
    key, model = api_key(), credentials.get("GEMINI_MODEL") or DEFAULT_MODEL
    if not key:
        raise AIError("No Gemini key is configured.")
    body = {
        "systemInstruction": {"parts": [{"text": brief}]},
        "contents": [{"role": "user", "parts": [{"text": "FACTS SHEET (JSON):\n" + facts_json}]}],
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 4096},
    }
    req = urllib.request.Request(  # noqa: S310 - fixed https endpoint
        ENDPOINT.format(model=urllib.parse.quote(model, safe="")),
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:  # noqa: S310  # nosec B310
            payload = json.loads(resp.read(2 * 1024 * 1024))
    except urllib.error.HTTPError as exc:
        log.warning("gemini letter request failed", extra={"status": exc.code})
        raise AIError(f"The writing service refused the request (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        log.warning("gemini letter request failed", extra={"exc_type": type(exc).__name__})
        raise AIError("The writing service could not be reached.") from exc
    try:
        parts = payload["candidates"][0]["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise AIError("The writing service returned something unexpected.") from exc
    text = text.strip()
    if not text:
        raise AIError("The writing service returned an empty draft.")
    return text[:LETTER_MAX_CHARS]
