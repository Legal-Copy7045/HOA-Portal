"""The portal's digital seal on signed PDFs (D121): a PAdES signature made
with pyHanko under the association's signing certificate, so PDF readers
show that the file has not changed since the portal completed it.

The certificate and its private key are Keys and connections settings
(``core.credentials``, service ``esign_seal``): made here as a self-signed
certificate (nothing typed, the key never shown) or taken from a CA-issued
PKCS#12 file, both by a sysadmin after a fresh second factor, a board member
who did not make the change approving it (D93). The key is stored only
sealed under ``CREDENTIALS_KEK`` and read with ``credentials.get``.

Nothing here contacts the network: no timestamp server, no revocation
lookups (``allow_fetching=False``).
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
from dataclasses import dataclass

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

CERT_NAME = "ESIGN_SEAL_CERTIFICATE"
KEY_NAME = "ESIGN_SEAL_KEY"
CHAIN_NAME = "ESIGN_SEAL_CHAIN"
SERVICE = "esign_seal"
FIELD_NAME = "PortalSeal"
SELF_SIGNED_YEARS = 5
PKCS12_MAX_BYTES = 50_000


class SealError(ValueError):
    """The certificate or key cannot be used; the message is safe to show."""


@dataclass(frozen=True)
class CertInfo:
    subject: str
    issuer: str
    self_signed: bool
    not_before: datetime.datetime
    not_after: datetime.datetime
    sha256: str  # of the DER certificate

    @property
    def expired(self) -> bool:
        return self.not_after <= datetime.datetime.now(datetime.UTC)


def _name(attrs: x509.Name) -> str:
    return ", ".join(a.rfc4514_string() for a in attrs)[:200]


def info(cert: x509.Certificate) -> CertInfo:
    return CertInfo(
        subject=_name(cert.subject),
        issuer=_name(cert.issuer),
        self_signed=cert.subject == cert.issuer,
        not_before=cert.not_valid_before_utc,
        not_after=cert.not_valid_after_utc,
        sha256=cert.fingerprint(hashes.SHA256()).hex(),
    )


@sensitive_variables("key", "key_pem")
def make_self_signed() -> dict[str, str]:
    """A new RSA-3072 key and a self-signed certificate for the association
    (document signing: digital signature and non-repudiation only). Returns
    the Keys and connections values; the key is never shown."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    org = settings.SITE_NAME[:64] or "Homeowners association"
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, f"{org} document seal"[:64]),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, org),
            x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
        ]
    )
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=365 * SELF_SIGNED_YEARS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=True,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return {
        CERT_NAME: cert.public_bytes(serialization.Encoding.PEM).decode(),
        KEY_NAME: key_pem,
    }


@sensitive_variables("password", "key", "key_pem", "data")
def from_pkcs12(data: bytes, password: str) -> dict[str, str]:
    """A CA-issued certificate, its key and chain from a PKCS#12 (.p12/.pfx)
    file. Refuses a file without a key, an expired certificate, or a key that
    is not RSA (2048 bits or more) or EC."""
    if not data or len(data) > PKCS12_MAX_BYTES:
        raise SealError("Choose a PKCS#12 file (.p12 or .pfx) under 50 KB.")
    try:
        key, cert, extra = pkcs12.load_key_and_certificates(data, (password or "").encode() or None)
    except (ValueError, TypeError) as exc:
        raise SealError("The file could not be opened: check the file and its password.") from exc
    if key is None or cert is None:
        raise SealError("The file must hold the certificate and its private key.")
    if isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            raise SealError("The key is too short (RSA keys need 2048 bits or more).")
    elif not isinstance(key, ec.EllipticCurvePrivateKey):
        raise SealError("Only RSA and EC keys can seal documents.")
    if info(cert).expired:
        raise SealError("This certificate has expired.")
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    values = {
        CERT_NAME: cert.public_bytes(serialization.Encoding.PEM).decode(),
        KEY_NAME: key_pem,
    }
    chain = [
        base64.b64encode(c.public_bytes(serialization.Encoding.DER)).decode()
        for c in (extra or [])[:5]
    ]
    if chain:
        values[CHAIN_NAME] = ",".join(chain)
    return values


NO_CHAIN = "-"  # a certificate without issuer certificates (clears an older chain)


@sensitive_variables("values")
def save_certificate(actor, values: dict, *, source: str, request=None):
    """Save a made or uploaded certificate on Keys and connections after its
    test passes (never "save anyway": a seal that does not validate is no
    use). The change waits for a second board member like other keys (D93)."""
    from audit.services import record_event
    from core import credential_checks, credentials

    values = dict(values)
    values.setdefault(CHAIN_NAME, NO_CHAIN)
    result = credential_checks.run(SERVICE, values)
    record_event(
        "system.credential_tested",
        actor=actor,
        request=request,
        outcome="success" if result.ok else "failure",
        metadata={"service": SERVICE, "ok": result.ok, "code": result.code},
    )
    if not result.ok:
        raise credentials.CredentialError("Nothing was saved: " + result.words)
    change = credentials.save(actor, SERVICE, values, test=result, request=request)
    record_event(
        "esign.seal_certificate_saved",
        actor=actor,
        request=request,
        metadata={"change_id": change.pk, "source": source},
    )
    return change


@sensitive_variables("key_pem", "key")
def check(cert_pem: str, key_pem: str) -> CertInfo:
    """The certificate parses, is not expired, and the key belongs to it."""
    try:
        cert = x509.load_pem_x509_certificate((cert_pem or "").encode())
        key = serialization.load_pem_private_key((key_pem or "").encode(), password=None)
    except (ValueError, TypeError) as exc:
        raise SealError("The certificate or its key cannot be read.") from exc
    pub = serialization.PublicFormat.SubjectPublicKeyInfo
    if key.public_key().public_bytes(
        serialization.Encoding.DER, pub
    ) != cert.public_key().public_bytes(serialization.Encoding.DER, pub):
        raise SealError("The private key does not belong to the certificate.")
    details = info(cert)
    if details.expired:
        raise SealError("The certificate has expired.")
    return details


def configured() -> CertInfo | None:
    """The certificate in use, or None when the seal is off (nothing saved,
    unreadable, expired or not matching its key)."""
    from core import credentials

    try:
        return check(credentials.get(CERT_NAME) or "", credentials.get(KEY_NAME) or "")
    except SealError:
        return None


@sensitive_variables("key_pem")
def _signer(cert_pem: str, key_pem: str, chain: list[str]):
    from pyhanko.keys import load_certs_from_pemder_data, load_private_key_from_pemder_data
    from pyhanko.sign import signers
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    cert = next(iter(load_certs_from_pemder_data(cert_pem.encode())))
    key = load_private_key_from_pemder_data(key_pem.encode(), None)
    others = []
    for der in [c for c in chain if c and c != NO_CHAIN]:
        from asn1crypto import x509 as asn1_x509

        others.append(asn1_x509.Certificate.load(base64.b64decode(der)))
    return signers.SimpleSigner(
        signing_cert=cert,
        signing_key=key,
        cert_registry=SimpleCertificateStore.from_certs([cert, *others]),
    )


@sensitive_variables("key_pem")
def seal(pdf: bytes, *, reason: str, cert_pem: str | None = None, key_pem: str | None = None):
    """``pdf`` sealed (an incremental update certifying it, no changes
    allowed afterwards). Returns (sealed bytes, certificate SHA-256)."""
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.sign import fields, signers

    from core import credentials

    if cert_pem is None:
        cert_pem = credentials.get(CERT_NAME) or ""
        key_pem = credentials.get(KEY_NAME) or ""
        chain = credentials.get(CHAIN_NAME) or []
    else:
        chain = []
    details = check(cert_pem, key_pem or "")
    meta = signers.PdfSignatureMetadata(
        field_name=FIELD_NAME,
        reason=reason[:200],
        location=settings.SITE_NAME[:100],
        name=settings.SITE_NAME[:100],
        subfilter=fields.SigSeedSubFilter.PADES,
        md_algorithm="sha256",
        certify=True,
        docmdp_permissions=fields.MDPPerm.NO_CHANGES,
    )
    writer = IncrementalPdfFileWriter(io.BytesIO(pdf), strict=False)
    out = signers.sign_pdf(writer, meta, signer=_signer(cert_pem, key_pem or "", chain))
    return out.getvalue(), details.sha256


@dataclass(frozen=True)
class SealStatus:
    present: bool
    intact: bool = False
    trusted: bool = False
    unchanged: bool = False  # nothing was added after the seal
    certificate_sha256: str = ""


def validate(pdf: bytes, trust_pem: str | None = None) -> SealStatus:
    """Check the seal of ``pdf`` offline. ``trust_pem``: the certificate to
    trust (the portal's own by default)."""
    from asn1crypto import x509 as asn1_x509
    from pyhanko.pdf_utils.reader import PdfFileReader
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    try:
        reader = PdfFileReader(io.BytesIO(pdf), strict=False)
        sigs = [s for s in reader.embedded_signatures if s.field_name == FIELD_NAME]
    except Exception:
        return SealStatus(False)
    if not sigs:
        return SealStatus(False)
    if trust_pem is None:
        from core import credentials

        trust_pem = credentials.get(CERT_NAME) or ""
    roots = []
    if trust_pem:
        der = x509.load_pem_x509_certificate(trust_pem.encode()).public_bytes(
            serialization.Encoding.DER
        )
        roots.append(asn1_x509.Certificate.load(der))
    sig = sigs[0]
    try:
        status = validate_pdf_signature(
            sig, ValidationContext(trust_roots=roots, allow_fetching=False)
        )
    except Exception:
        return SealStatus(True)
    cert_sha = hashlib.sha256(sig.signer_cert.dump()).hexdigest()
    return SealStatus(
        True,
        intact=bool(status.intact and status.valid),
        trusted=bool(status.trusted),
        unchanged=bool(status.docmdp_ok) and sig.coverage.name == "ENTIRE_FILE",
        certificate_sha256=cert_sha,
    )


def test_values() -> tuple[bool, str]:
    """The Keys and connections test (no network): the certificate and key in
    effect (the candidate values while testing) seal a small PDF and the seal
    validates against the certificate."""
    from core import credentials
    from core import pdf as portal_pdf

    cert_pem = credentials.get(CERT_NAME) or ""
    key_pem = credentials.get(KEY_NAME) or ""
    try:
        details = check(cert_pem, key_pem)
        sample = portal_pdf.render([("normal", "Seal test")], title="Seal test")
        sealed, _ = seal(sample, reason="Seal test", cert_pem=cert_pem, key_pem=key_pem)
    except SealError as exc:
        return False, str(exc)
    status = validate(sealed, trust_pem=cert_pem)
    if not status.intact:
        return False, "A test seal made with this certificate did not validate."
    kind = "self-signed" if details.self_signed else f"issued by {details.issuer}"
    return True, (
        f"A test document was sealed and checked: {details.subject} ({kind}), valid until "
        f"{details.not_after:%b %-d, %Y}."
    )
