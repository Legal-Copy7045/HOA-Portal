"""AWS Signature Version 4 for the portal's two AWS calls (0.87.0, Amazon SES
and SQS): a small signer instead of botocore, so the image gains no new
dependency (a requirements change also moves CI to GitHub's runners,
EXP-001). Standard library only; checked against AWS's published example
(comms/tests/test_ses.py).

Only what the portal needs: a request with a JSON or empty body, the
``host`` and ``x-amz-*`` headers signed, no session token, no chunked or
unsigned payloads. Nothing here logs; the secret never leaves this module
except as an HMAC.
"""

from __future__ import annotations

import datetime
import hashlib
import hmac
import urllib.parse

from django.views.decorators.debug import sensitive_variables

ALGORITHM = "AWS4-HMAC-SHA256"


def _hmac(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode(), hashlib.sha256).digest()


@sensitive_variables("secret", "k_date", "k_region", "k_service")
def signing_key(secret: str, date: str, region: str, service: str) -> bytes:
    """The derived key for ``date`` (YYYYMMDD), region and service."""
    k_date = _hmac(("AWS4" + secret).encode(), date)
    k_region = _hmac(k_date, region)
    k_service = _hmac(k_region, service)
    return _hmac(k_service, "aws4_request")


def _encode(value: str) -> str:
    return urllib.parse.quote(value, safe="-_.~")


def canonical_query(query: str) -> str:
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    return "&".join(f"{_encode(k)}={_encode(v)}" for k, v in sorted(pairs))


def canonical_path(path: str) -> str:
    # Non-S3 services: each segment URI-encoded (the portal's paths are plain).
    return "/".join(_encode(urllib.parse.unquote(p)) for p in (path or "/").split("/")) or "/"


@sensitive_variables("secret", "key_id", "out", "signature", "headers")
def sign(
    method: str,
    url: str,
    headers: dict,
    body: bytes,
    *,
    region: str,
    service: str,
    key_id: str,
    secret: str,
    now: datetime.datetime | None = None,
) -> dict:
    """``headers`` plus ``X-Amz-Date`` and ``Authorization`` for the request.
    ``host`` is taken from the URL. Returns a new dict."""
    now = (now or datetime.datetime.now(datetime.UTC)).astimezone(datetime.UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = amz_date[:8]
    parts = urllib.parse.urlsplit(url)
    out = {k: v for k, v in headers.items() if k.lower() not in ("authorization", "x-amz-date")}
    out["X-Amz-Date"] = amz_date
    signed = {k.lower(): " ".join(str(v).split()) for k, v in out.items()}
    signed["host"] = parts.netloc
    names = sorted(signed)
    canonical_headers = "".join(f"{n}:{signed[n]}\n" for n in names)
    signed_headers = ";".join(names)
    payload_hash = hashlib.sha256(body or b"").hexdigest()
    request = "\n".join(
        (
            method.upper(),
            canonical_path(parts.path),
            canonical_query(parts.query),
            canonical_headers,
            signed_headers,
            payload_hash,
        )
    )
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join((ALGORITHM, amz_date, scope, hashlib.sha256(request.encode()).hexdigest()))
    signature = hmac.new(
        signing_key(secret, date, region, service), to_sign.encode(), hashlib.sha256
    ).hexdigest()
    out["Authorization"] = (
        f"{ALGORITHM} Credential={key_id}/{scope}, SignedHeaders={signed_headers}, "
        f"Signature={signature}"
    )
    return out
