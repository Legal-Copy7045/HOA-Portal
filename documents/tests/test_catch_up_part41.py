"""Catch-up part 41 for documents. Fictional data only."""
# ruff: noqa: F811 (other files' own fixtures are imported)

from __future__ import annotations

import io

import pytest
from django.utils import timezone

from audit.models import AuditEvent
from community.tests.factories import days_ago
from core import pdf as portal_pdf
from documents import esign, esign_pdf, pdf_sheets, renewals, services
from documents.models import ScanResult
from documents.tests.test_esign import (  # noqa: F401
    _at_high_security_level,
    _rewrite,
    _rules_before_0870,
    board,
    completed,
    library_doc,
    real_pdf,
    signed_bytes,
    signer1,
)

pytestmark = pytest.mark.django_db


# --- Verify: pages exchanged (#590) -------------------------------------------------------------


@pytest.mark.parametrize("whole", [True, False])
def test_exchanged_pages_are_named_also_when_only_part_was_read(completed, whole):
    data = _rewrite(signed_bytes(completed), lambda n: [1, 0, *range(2, n)])
    seen = esign_pdf.inspect(data)
    if not whole:
        seen.looked, seen.footers = 2, [*seen.footers[:2], *[None] * (seen.pages - 2)]
    found = esign._compare(data, seen)
    assert "The pages are out of order or some were swapped." in found.differences
    same = _rewrite(signed_bytes(completed), lambda n: range(n))
    assert "out of order" not in " ".join(esign._compare(same, esign_pdf.inspect(same)).differences)


# --- A flagged file filed by a service with its own transaction (#635) ---------------------------


def test_a_flagged_file_stays_in_the_audit_log_whoever_files_it(board, monkeypatch):
    from governance import services as governance
    from governance.models import Meeting

    meeting = Meeting.objects.create(
        kind="board", title="Board meeting", starts_at=timezone.now(), created_by=board
    )
    monkeypatch.setattr(services, "scan", lambda f: (ScanResult.INFECTED, "test"))
    blocked = AuditEvent.objects.filter(action="document.upload_blocked")
    with pytest.raises(governance.GovernanceError, match="malware"):
        governance.upload_minutes(meeting, file=real_pdf(), actor=board)
    assert blocked.count() == 1
    with pytest.raises(services.DocumentError, match="malware"):
        renewals.record_policy(
            kind="general_liability",
            carrier="Fictional Mutual",
            coverage_cents=100_000_000,
            starts_on=days_ago(30),
            ends_on=days_ago(-335),
            file=real_pdf(),
            actor=board,
        )
    assert blocked.count() == 2


# --- What is printed behind the ARC paper form (#635) --------------------------------------------


def _swapped_profile() -> bytes:
    """A color profile whose red is green and whose green is red."""
    from PIL import ImageCms

    raw = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    head, tags = raw[:128], raw[128:]
    count = int.from_bytes(tags[:4], "big")
    table, rest = tags[4 : 4 + 12 * count], tags[4 + 12 * count :]
    table = table.replace(b"rXYZ", b"####").replace(b"gXYZ", b"rXYZ").replace(b"####", b"gXYZ")
    return head + tags[:4] + table + rest


@pytest.mark.parametrize("profile", ["used", "broken", "none"])
def test_a_photo_is_printed_in_the_colors_its_profile_means(profile):
    from PIL import Image
    from pypdf import PdfReader

    icc = {"used": _swapped_profile(), "broken": b"no profile", "none": None}[profile]
    out = io.BytesIO()
    Image.new("RGB", (40, 40), (250, 0, 0)).save(out, "JPEG", quality=95, icc_profile=icc)
    (picture,) = PdfReader(io.BytesIO(pdf_sheets.photo(out.getvalue()).data)).pages[0].images
    red, green, _blue = picture.image.convert("RGB").getpixel((20, 20))
    assert (green > 200 > red) if profile == "used" else (red > 200 > green)


def test_sheets_up_to_their_limit_still_leave_room_for_the_form(monkeypatch, capsysbinary):
    """The child's own limit, run here with small numbers."""
    import sys
    from types import SimpleNamespace

    form = portal_pdf.render([("normal", "Form")], title="x")
    sheet = pdf_sheets.sheets(real_pdf().read(), 1).data
    parts = [form, form, form, sheet]
    data = " ".join(str(len(p)) for p in parts).encode() + b"\n" + b"".join(parts)
    monkeypatch.setattr("resource.setrlimit", lambda *a: None)
    monkeypatch.setattr("builtins.open", _no_oom_score(open))
    monkeypatch.setattr(pdf_sheets, "MAX_OUT", len(sheet))
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
    assert pdf_sheets._child("join", 0, 5) == 0
    capsysbinary.readouterr()
    monkeypatch.setattr(pdf_sheets, "JOIN_ROOM", 0)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data)))
    assert pdf_sheets._child("join", 0, 5) == pdf_sheets.TOO_LARGE


def _no_oom_score(real):
    def opened(path, *args, **kw):
        if str(path) == "/proc/self/oom_score_adj":
            raise OSError("left alone in a test")
        return real(path, *args, **kw)

    return opened
