"""Verify a signed document without signing in (D-VERIFY-PUBLIC, owner card
2026-12-21: "Yes, public Verify page").

Someone outside the association (a vendor, the builder, a lawyer) holding a
signed PDF from the portal checks it here: upload the file (hashed in
memory, never stored) or type the code printed on its certificate page and
every page's footer (the signing's ID, ``S-`` and 10 random letters and
digits, about 49 bits: never a sequence). The answer is only "genuine" with
the document's title, each signer's name and office, the pages and the date it was
completed, or "no match"; a genuine signing also offers a certificate to
download, which adds when each signer signed (D-ONE-SHEET). Nothing else: no
file, no original's fingerprint, no unfinished signing, no comparison of a
changed copy (signed in, Verify says what differs). Rate limited
per client; audited without the address.

A file sent with a code (D-VERIFY-REDESIGN) that is not genuine says so beside
what the code alone would show (``mismatch``), never more.

A board vote record (D-VOTE-RECORD, ``R-`` code) is checked the same way:
genuine with the decision's title, outcome and each member's name, office
that day and vote; an executive-session decision's record is "no match".
Certified minutes (D-MINUTES-COPY, ``M-`` code) too: the meeting, the approval,
who certified the copy and each board member's office and attendance.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

from audit.services import record_event
from documents import esign
from documents.models import SignatureEnvelope, SignedDocument

MISMATCH = "public_mismatch"  # a file checked with a code whose document it is not
PER_HOUR = 20  # checks per client and hour (accounts.views.CODE_LIMITS "verify_ip")


@dataclass
class Answer:
    genuine: bool
    by: str  # "file" or "code"
    title: str = ""
    completed_on: object = None
    signers: list[tuple[str, str]] = field(default_factory=list)  # (name, office or capacity)
    # D-VOTE-RECORD: a board vote record ("record"): its outcome line and
    # each member's (name, office that day, vote).
    kind: str = "signing"
    outcome: str = ""
    votes: list[tuple[str, str, str]] = field(default_factory=list)
    replaced: str = ""  # a signing whose changed document was sent again (#685)
    code: str = ""  # a signing whose certificate the page offers (D-ONE-SHEET)
    ref: str = ""  # the code printed on it, for the page and for the next upload
    pages: int = 0
    first_pages: int = 0  # of an earlier copy that ends with its Signing Details sheet
    other_code: str = ""  # the code typed, when this genuine file is another document
    # The file checked is not the document of the code it came with, shown here.
    mismatch: bool = False


def _signed(envelope: SignatureEnvelope) -> SignedDocument | None:
    return SignedDocument.objects.filter(envelope=envelope).first()


def _pages(signed: SignedDocument) -> int:
    """The pages of the signed PDF people get: the shorter copy, unless it can't be
    downloaded (``esign_views.signature_signed`` then gives the first one)."""
    from documents import services

    short = esign.short_copy(signed)
    if short is not None and services.downloadable(short.version):
        return short.pages
    return signed.pages


def _first_pages(signed: SignedDocument) -> int:
    """The pages of the first signed PDF, when people now get a shorter one (0: none)."""
    return signed.pages if signed.pages != _pages(signed) else 0


def _answer(signed: SignedDocument, by: str, pages: int = 0) -> Answer:
    from core.scoping import system_access

    envelope = signed.envelope
    with system_access("public verify: the signers of a completed signing"):
        st = esign.state(envelope)
        signers = [
            # The name signed under, whatever the person is called now.
            (s.signature.typed_name or s.slot.person.display_name, s.signature.office_label or "")
            for s in st.slots
            if s.status == esign.SIGNED and getattr(s, "signature", None) is not None
        ]
    return Answer(
        True,
        by,
        title=envelope.title,
        completed_on=signed.created_at,
        signers=signers,
        replaced=esign.replaced_words(envelope, unfinished=False),
        code="" if _executive(envelope) else envelope.ref,
        ref=envelope.ref,
        pages=pages or _pages(signed),
        first_pages=0 if pages else _first_pages(signed),
    )


def certificate(code: str, *, request=None) -> tuple[bytes, str] | None:
    """(PDF, code) of the certificate for a completed signing's code, or None
    (the same "no match" as the page's, an executive session's included)."""
    from core.scoping import system_access
    from documents import verify_certificate

    code = normalize(code)
    envelope = (
        SignatureEnvelope.objects.filter(ref=code).first() if esign.REF_RE.match(code) else None
    )
    signed = _signed(envelope) if envelope is not None else None
    if signed is None or _executive(envelope):
        _record("public_no_match", None, request)
        return None
    with system_access("public verify: the signers of a completed signing"):
        signers = [
            (
                s.signature.typed_name or s.slot.person.display_name,
                s.signature.office_label or "",
                s.signature.at,
                s.signature.original_sha256 == envelope.original_sha256,
                bool(s.signature.consent_version),
            )
            for s in esign.state(envelope).slots
            if s.status == esign.SIGNED and getattr(s, "signature", None) is not None
        ]
    data = verify_certificate.make(
        title=envelope.title,
        ref=envelope.ref,
        signers=signers,
        completed=signed.created_at,
        pages=_pages(signed),
        first_pages=_first_pages(signed),
    )
    _record("public_certificate", envelope, request)
    return data, envelope.ref


NO_MATCH_RECORDS = 60  # an hour, for everyone together: wrong guesses never fill the log


def _record(outcome: str, envelope, request, *, vote_record=None, copy=None) -> None:
    from core import rate_limit

    if outcome == "public_no_match" and rate_limit.over("verify-no-match", NO_MATCH_RECORDS):
        return
    # No request: the audit keeps no address and no signed-in name for an
    # anonymous page's check (only the outcome and the signing's id).
    metadata = {"outcome": outcome, "envelope_id": envelope.pk if envelope else None}
    if vote_record is not None:
        metadata["record_id"] = vote_record.pk
    if copy is not None:
        metadata["copy_id"] = copy.pk
    record_event(
        "esign.verified",
        actor=None,
        request=None,
        target=envelope,
        metadata=metadata,
    )


def _vote_record(record, by: str, request, *, mismatch: bool = False) -> Answer:
    """A board vote record (D-VOTE-RECORD). An executive-session decision's
    is never confirmed here: the same "no match" as a file never made, so
    the public page names no private decision."""
    from governance import vote_record

    if vote_record.is_private(record):
        _record("public_no_match", None, request)
        return Answer(False, by)
    outcome = MISMATCH if mismatch else "public_record_genuine"
    _record(outcome, None, request, vote_record=record)
    f = vote_record.facts(record.result, made_at=record.made_at)
    title = f"Record of board action: {f.number + ', ' if f.number else ''}{f.title}"
    return Answer(
        True,
        by,
        title=title,
        completed_on=f.decided_on,
        kind="record",
        outcome=f"{f.outcome}. {f.how_words}. Votes: {f.count}."
        + (f" {f.disputes}" if f.disputes else "")
        + (
            " A vote was questioned after this record was made: ask the board."
            if f.questioned
            else ""
        )
        + (f" Replaced since by {f.superseded_by}." if f.superseded_by else ""),
        votes=[(v.name, v.office, v.vote) for v in f.votes],
        ref=record.ref,
    )


def _minutes_copy(copy, by: str, request, *, mismatch: bool = False) -> Answer:
    """A certified copy of approved minutes (D-MINUTES-COPY): only what the
    copy itself prints about the board; never the minutes' text."""
    from core.scoping import system_access
    from governance import certified_minutes

    _record(MISMATCH if mismatch else "public_minutes_genuine", None, request, copy=copy)
    with system_access("public verify: a certified copy's meeting"):
        return Answer(
            True,
            by,
            title=certified_minutes.title_of(copy),
            completed_on=certified_minutes.approved_on(copy.approval.meeting, copy.approval),
            kind="minutes",
            outcome=certified_minutes.status_words(copy),
            votes=certified_minutes.attendance_words(copy),
            ref=copy.ref,
        )


@dataclass
class Checks:
    """How often a completed signing was checked on Verify (owner 2026-12-29), from
    the audit log, which never holds who asked without signing in."""

    outside: int = 0  # without signing in, found by code or by file
    inside: int = 0  # signed in
    mismatches: int = 0  # copies that were not the signed document
    certificates: int = 0  # certificates downloaded
    last: object = None

    @property
    def total(self) -> int:
        return self.outside + self.inside + self.mismatches


CHECK_KINDS = {
    "public_genuine": "outside",
    "genuine": "inside",
    "by_id": "inside",
    MISMATCH: "mismatches",
    "tampered": "mismatches",
    # Not "original": several signings can share one unsigned file, so it says nothing of this one.
    "public_certificate": "certificates",
}


def checks_of(signed: SignedDocument) -> Checks:
    """``Checks`` of a completed signing since its signed PDF was made, those before
    this was shown included."""
    envelope = signed.envelope
    from django.db.models import Count, Max

    from audit.models import AuditEvent

    rows = (
        AuditEvent.objects.filter(
            target_type=envelope._meta.label_lower,
            target_id=str(envelope.pk),
            action="esign.verified",
            occurred_at__gte=signed.created_at,
            metadata__outcome__in=list(CHECK_KINDS),
        )
        .order_by()
        .values_list("metadata__outcome")
        .annotate(Count("pk"), Max("occurred_at"))
    )
    out = Checks()
    for outcome, n, last in rows:
        kind = CHECK_KINDS[outcome]
        setattr(out, kind, getattr(out, kind) + n)
        if kind != "certificates":
            out.last = max(last, out.last or last)
    return out


def check_file(data: bytes, *, code: str = "", request=None) -> Answer:
    """``_check_file``, and whether a genuine file is another document than the code's."""
    answer = _check_file(data, code=code, request=request)
    if answer.genuine and code and normalize(code) != answer.ref:
        answer.other_code = normalize(code)
    return answer


def _check_file(data: bytes, *, code: str, request) -> Answer:
    """A copy, hashed in memory: genuine only when it is exactly a completed
    signed file. ``code``: the one already typed; when the file is not genuine the
    answer still shows that code's document (``mismatch``)."""
    digest = hashlib.sha256(data).hexdigest()
    signed, exact = esign.signed_by_hash(digest)
    if signed is not None:
        _record("public_genuine", signed.envelope, request)
        return _answer(signed, "file", exact.pages)
    from governance import vote_record

    record = vote_record.by_hash(digest)
    if record is not None:
        return _vote_record(record, "file", request)
    from governance import certified_minutes

    copy = certified_minutes.by_hash(digest)
    if copy is not None:
        return _minutes_copy(copy, "file", request)
    # A resale certificate issued here (D192) tells buyers to check it on
    # Verify: genuine only for the exact issued file; its date, nothing else.
    resale = esign._resale_check(data, digest, by_title=False)
    if resale is not None and resale.outcome == "resale_genuine":
        _record("public_resale_genuine", None, request)
        issued = (resale.resale_revision or resale.resale).issued_at
        title = f"{resale.resale.doc_name} issued by the association"
        if resale.superseded_by is not None:
            title += " (later replaced by a corrected certificate)"
        return Answer(True, "file", title=title, completed_on=issued)
    coded = _by_code(normalize(code), request, mismatch=True) if code else None
    if coded is not None:
        coded.genuine, coded.mismatch, coded.code = False, True, ""
        return coded
    _record("public_no_match", None, request)
    return Answer(False, "file")


def normalize(code: str) -> str:
    code = "".join((code or "").split()).upper()
    if code and not code.startswith(("S-", "R-", "M-")):
        code = "S-" + code
    return code


def _executive(envelope) -> bool:
    """A document of an executive session: its title and signers are never told to someone
    who only has the code. The file itself still verifies: whoever holds it has read them
    (catch-up #466 SEC-003)."""
    from documents.models import SignedDocument, executive_session_document_ids

    ids = executive_session_document_ids()
    if envelope.version.document_id in ids:
        return True
    # The signed file, not the one sent for signature, may be what the meeting holds.
    return SignedDocument.objects.filter(envelope=envelope, document_id__in=ids).exists()


def _by_code(code: str, request, *, mismatch: bool = False) -> Answer | None:
    """What a normalized code's document says, or None; recorded as found, or as a
    copy that did not match (``mismatch``: a file was checked with the code)."""
    by = "file" if mismatch else "code"
    if code.startswith("M-"):
        from governance import certified_minutes

        copy = certified_minutes.by_code(code)
        return _minutes_copy(copy, by, request, mismatch=mismatch) if copy is not None else None
    if code.startswith("R-"):
        from governance import vote_record

        record = vote_record.by_code(code)
        if record is None or vote_record.is_private(record):
            return None
        return _vote_record(record, by, request, mismatch=mismatch)
    envelope = (
        SignatureEnvelope.objects.filter(ref=code).first() if esign.REF_RE.match(code) else None
    )
    signed = _signed(envelope) if envelope is not None else None
    if signed is None or _executive(envelope):
        return None
    _record(MISMATCH if mismatch else "public_genuine", envelope, request)
    return _answer(signed, by)


def check_code(code: str, *, request=None) -> Answer:
    """The code on the certificate page: genuine only for a completed signing
    (``S-``), or on the footer of a board vote record (``R-``, D-VOTE-RECORD)
    or certified minutes (``M-``, D-MINUTES-COPY)."""
    answer = _by_code(normalize(code), request)
    if answer is None:
        _record("public_no_match", None, request)
        return Answer(False, "code")
    return answer
