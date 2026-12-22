"""Verify a signed document without signing in (D-VERIFY-PUBLIC, owner card
2026-12-21: "Yes, public Verify page").

Someone outside the association (a vendor, the builder, a lawyer) holding a
signed PDF from the portal checks it here: upload the file (hashed in
memory, never stored) or type the code printed on its certificate page and
every page's footer (the signing's ID, ``S-`` and 10 random letters and
digits, about 49 bits: never a sequence). The answer is only "genuine" with
the document's title, each signer's name and office and the date it was
completed, or "no match". Nothing else: no file, no original's fingerprint,
no unfinished signing, no comparison of a changed copy (signed in, Verify
says what differs). Rate limited per client; audited without the address.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from audit.services import record_event
from documents import esign
from documents.models import SignatureEnvelope, SignedDocument

PER_HOUR = 20  # checks per client and hour (accounts.views.CODE_LIMITS "verify_ip")


@dataclass
class Answer:
    genuine: bool
    by: str  # "file" or "code"
    title: str = ""
    completed_on: object = None
    signers: list[tuple[str, str]] = field(default_factory=list)  # (name, office or capacity)


def _signed(envelope: SignatureEnvelope) -> SignedDocument | None:
    return SignedDocument.objects.filter(envelope=envelope).first()


def _answer(signed: SignedDocument, by: str) -> Answer:
    from core.scoping import system_access

    envelope = signed.envelope
    with system_access("public verify: the signers of a completed signing"):
        st = esign.state(envelope)
        signers = [
            (s.slot.person.display_name, s.signature.office_label or "")
            for s in st.slots
            if s.status == esign.SIGNED and getattr(s, "signature", None) is not None
        ]
    return Answer(True, by, title=envelope.title, completed_on=signed.created_at, signers=signers)


def _record(outcome: str, envelope, request) -> None:
    # No request: the audit keeps no address and no signed-in name for an
    # anonymous page's check (only the outcome and the signing's id).
    record_event(
        "esign.verified",
        actor=None,
        request=None,
        target=envelope,
        metadata={"outcome": outcome, "envelope_id": envelope.pk if envelope else None},
    )


def check_file(data: bytes, *, request=None) -> Answer:
    """A copy, hashed in memory: genuine only when it is exactly a completed
    signed file."""
    digest = hashlib.sha256(data).hexdigest()
    signed = (
        SignedDocument.objects.filter(sha256=digest)
        .select_related("envelope", "envelope__version")
        .first()
    )
    if signed is not None:
        _record("public_genuine", signed.envelope, request)
        return _answer(signed, "file")
    # A resale certificate issued here (D192) tells buyers to check it on
    # Verify: genuine only for the exact issued file; its date, nothing else.
    resale = esign._resale_check(data, digest, by_title=False)
    if resale is not None and resale.outcome == "resale_genuine":
        _record("public_resale_genuine", None, request)
        issued = (resale.resale_revision or resale.resale).issued_at
        title = "Resale certificate issued by the association"
        if resale.superseded_by is not None:
            title += " (later replaced by a corrected certificate)"
        return Answer(True, "file", title=title, completed_on=issued)
    _record("public_no_match", None, request)
    return Answer(False, "file")


def normalize(code: str) -> str:
    code = "".join((code or "").split()).upper()
    if code and not code.startswith("S-"):
        code = "S-" + code
    return code


def check_code(code: str, *, request=None) -> Answer:
    """The code on the certificate page: genuine only for a completed signing."""
    code = normalize(code)
    envelope = (
        SignatureEnvelope.objects.filter(ref=code).first() if esign.REF_RE.match(code) else None
    )
    signed = _signed(envelope) if envelope is not None else None
    _record("public_genuine" if signed else "public_no_match", signed and envelope, request)
    return _answer(signed, "code") if signed is not None else Answer(False, "code")
