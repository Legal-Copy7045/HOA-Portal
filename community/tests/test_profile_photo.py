"""Profile photo (owner 2026-12-08, 0.88.0): each person sets, replaces or
removes only their own photo from My profile; the upload is type-checked,
scanned and re-encoded (no EXIF or GPS); it is private, shown to the person
and, while they are a listed owner who ticked "Also show my photo" (off by
default), to those who may see the owner directory; anyone else 404. Never
in the data export or the test box. Fictional data only."""

from __future__ import annotations

import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from audit.models import AuditEvent
from community import profile_photo, services
from community.models import AccountContact, ContactKind, ContactProfile, Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from documents.models import ScanResult

pytestmark = pytest.mark.django_db


def _jpeg(size=(900, 600), gps=True) -> SimpleUploadedFile:
    img = Image.new("RGB", size, (40, 120, 70))
    out = io.BytesIO()
    if gps:
        exif = Image.Exif()
        exif[0x010E] = "Taken at 40.6N 79.9W"
        img.save(out, "JPEG", exif=exif)
    else:
        img.save(out, "JPEG")
    return SimpleUploadedFile("me.jpg", out.getvalue(), content_type="image/jpeg")


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _profile(user):
    with system_access("t"):
        return ContactProfile.objects.filter(person__user=user).first()


@pytest.fixture
def w():
    lot, other = LotFactory(), LotFactory()
    owner = make_member(lots=[lot])
    neighbor = make_member(lots=[other])
    tenant = make_member()
    with system_access("t"):
        from community.models import Account

        account = Account.objects.get(lot=lot, closed_on__isnull=True)
    services.add_account_contact(
        account, person=_person(tenant), kind=ContactKind.TENANT, actor=SYSTEM
    )
    return {"lot": lot, "owner": owner, "neighbor": neighbor, "tenant": tenant}


def _upload(client, user, upload=None):
    client.force_login(user)
    return client.post(reverse("my_photo"), {"photo": upload or _jpeg()})


def _list(user, *, photo: bool):
    services.update_my_profile(user=user, in_directory=True, directory_show_photo=photo)


def test_an_owner_sets_their_photo_and_it_is_stripped_and_square(client, w):
    response = _upload(client, w["owner"])
    assert response.status_code == 302 and response.url == reverse("my_profile") + "#about"
    profile = _profile(w["owner"])
    assert profile.photo and profile.photo_updated_at
    with profile.photo.open("rb") as f:
        img = Image.open(io.BytesIO(f.read()))
        assert img.format == "JPEG" and img.size == (512, 512)
        assert not img.getexif()  # no EXIF (or GPS) survives
    event = AuditEvent.objects.get(action="profile.photo_set")
    assert event.metadata == {"person_id": _person(w["owner"]).pk}
    page = client.get(reverse("my_profile")).content.decode()
    url = reverse("profile_photo", args=[_person(w["owner"]).pk])
    assert f'src="{url}"' in page
    photo = client.get(url)
    assert photo.status_code == 200 and photo["Content-Type"] == "image/jpeg"
    assert "private" in photo["Cache-Control"] and "no-store" in photo["Cache-Control"]


def test_replacing_or_removing_deletes_the_old_file(client, w, django_capture_on_commit_callbacks):
    from django.core.files.storage import default_storage

    _upload(client, w["owner"])
    first = _profile(w["owner"]).photo.name
    with django_capture_on_commit_callbacks(execute=True):
        _upload(client, w["owner"], _jpeg(gps=False))
    second = _profile(w["owner"]).photo.name
    assert second != first and not default_storage.exists(first)
    with django_capture_on_commit_callbacks(execute=True):
        client.post(reverse("my_photo"), {"action": "remove"})
    assert not _profile(w["owner"]).photo and not default_storage.exists(second)
    assert AuditEvent.objects.filter(action="profile.photo_removed").count() == 1
    pk = _person(w["owner"]).pk
    assert client.get(reverse("profile_photo", args=[pk])).status_code == 404


def test_hostile_and_wrong_files_are_refused(client, w, monkeypatch):
    fake = SimpleUploadedFile("x.jpg", b"<script>alert(1)</script>", content_type="image/jpeg")
    _upload(client, w["owner"], fake)
    assert not getattr(_profile(w["owner"]), "photo", None)
    pdf = SimpleUploadedFile("x.pdf", b"%PDF-1.4\n%%EOF", content_type="application/pdf")
    _upload(client, w["owner"], pdf)
    monkeypatch.setattr(profile_photo, "scan", lambda f: (ScanResult.INFECTED, "clamd"))
    _upload(client, w["owner"])
    assert not getattr(_profile(w["owner"]), "photo", None)
    assert not AuditEvent.objects.filter(action="profile.photo_set").exists()
    monkeypatch.setattr(profile_photo, "MAX_UPLOAD_BYTES", 10)
    with pytest.raises(profile_photo.PhotoError, match="MB or smaller"):
        profile_photo.set_photo(_jpeg(), actor=w["owner"])


def test_the_directory_shows_it_only_when_listed_and_chosen(client, w):
    _upload(client, w["owner"])
    pk = _person(w["owner"]).pk
    url = reverse("profile_photo", args=[pk])
    client.force_login(w["neighbor"])
    # Not listed: neither the directory nor the address shows it.
    assert client.get(url).status_code == 404
    _list(w["owner"], photo=False)  # listed, photo not ticked (the default)
    assert _profile(w["owner"]).directory_show_photo is False
    page = client.get(reverse("directory")).content.decode()
    assert url not in page and client.get(url).status_code == 404
    _list(w["owner"], photo=True)
    page = client.get(reverse("directory")).content.decode()
    assert f'src="{url}"' in page and 'data-testid="directory-photo"' in page
    assert client.get(url).status_code == 200


def test_another_homes_owner_and_a_tenant_never_reach_an_unshown_photo(client, w):
    """Cross-owner: a neighbor, a tenant and the signed-out visitor never get a
    photo that is not shown in the directory; nobody sets another's photo
    (the address has no person: it is always one's own)."""
    _upload(client, w["owner"])
    url = reverse("profile_photo", args=[_person(w["owner"]).pk])
    for who in (w["neighbor"], w["tenant"]):
        client.force_login(who)
        assert client.get(url).status_code == 404
    client.logout()
    assert client.get(url).status_code in (302, 404)
    # The neighbor's upload changes only the neighbor's own photo.
    before = _profile(w["owner"]).photo.name
    _upload(client, w["neighbor"])
    assert _profile(w["owner"]).photo.name == before and _profile(w["neighbor"]).photo


def test_a_tenant_never_sees_it_even_when_shown(client, w):
    """Directory viewers only: a tenant whose role cannot open the directory
    gets 404 even for a photo shown there."""
    from core import policy

    _upload(client, w["owner"])
    _list(w["owner"], photo=True)
    url = reverse("profile_photo", args=[_person(w["owner"]).pk])
    client.force_login(w["tenant"])
    expected = 200 if policy.can(w["tenant"], "directory.view") else 404
    assert client.get(url).status_code == expected


def test_a_sold_owner_leaves_the_directory_photo_behind(client, w):
    """Ownership transfer: once the home is sold the seller is no longer a
    current owner, so their photo is no longer served to the directory."""
    _upload(client, w["owner"])
    _list(w["owner"], photo=True)
    url = reverse("profile_photo", args=[_person(w["owner"]).pk])
    client.force_login(w["neighbor"])
    assert client.get(url).status_code == 200
    buyer = make_member()
    board = make_member(board=True)
    services.transfer_lot(w["lot"], new_owners=[_person(buyer)], actor=board)
    assert client.get(url).status_code == 404
    assert url not in client.get(reverse("directory")).content.decode()


def test_the_export_says_only_whether_a_photo_is_set(client, w):
    import json

    _upload(client, w["owner"])
    data = json.loads(client.get(reverse("export_my_data")).content)
    profile = data["community"]["profile"]
    assert profile["has_photo"] is True and profile["directory_show_photo"] is False
    assert "photos/" not in json.dumps(data)


def test_the_test_box_never_gets_the_photo():
    from core.maskcopy_fields import CLEAR, FIELDS

    assert FIELDS["community.ContactProfile"]["photo"] == CLEAR


def test_initials_for_the_circle():
    assert profile_photo.initials("Morgan Ellery") == "ME"
    assert profile_photo.initials("Prince") == "P"
    assert profile_photo.initials("") == "?"


def test_contacts_and_tenants_can_set_their_own_photo_too(client, w):
    with system_access("t"):
        assert AccountContact.objects.filter(person__user=w["tenant"]).exists()
    _upload(client, w["tenant"])
    assert _profile(w["tenant"]).photo


# --- 0.88.0 security review (decided overnight, 2026-12-09) ---------------------------------


def _mpo() -> SimpleUploadedFile:
    """A phone camera's multi-picture JPEG (Pillow's "MPO": Android, Samsung)."""
    first = Image.new("RGB", (800, 600), (10, 90, 160))
    second = Image.new("RGB", (160, 120), (200, 30, 30))
    out = io.BytesIO()
    first.save(out, "MPO", save_all=True, append_images=[second])
    data = out.getvalue()
    assert Image.open(io.BytesIO(data)).format == "MPO"
    return SimpleUploadedFile("phone.jpg", data, content_type="image/jpeg")


def test_a_phone_cameras_multi_picture_jpeg_is_accepted(client, w):
    """B7: the MPO JPEG is a JPEG; stored as a plain square JPEG."""
    response = _upload(client, w["owner"], _mpo())
    assert response.status_code == 302
    profile = _profile(w["owner"])
    assert profile.photo
    with profile.photo.open("rb") as f:
        stored = Image.open(f)
        assert stored.format == "JPEG" and stored.size == (512, 512)


def _huge_png(width, height) -> SimpleUploadedFile:
    """A tiny file that claims a huge picture: a PNG header and one IDAT."""
    import struct
    import zlib

    def chunk(kind, data):
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)  # 8-bit grayscale
    data = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", head)
        + chunk(b"IDAT", zlib.compress(b"\x00" * 64))
        + chunk(b"IEND", b"")
    )
    return SimpleUploadedFile("big.png", data, content_type="image/png")


def test_a_picture_over_25_megapixels_is_refused_before_decoding(w, monkeypatch):
    """C-F1: a 50-megapixel picture is refused on its header (nothing decoded,
    Pillow's own limit left alone)."""
    from PIL import ImageFile

    limit = Image.MAX_IMAGE_PIXELS

    def no_load(self):  # pragma: no cover - reached only if the cap failed
        raise AssertionError("decoded a picture over the cap")

    monkeypatch.setattr(ImageFile.ImageFile, "load", no_load)
    with pytest.raises(profile_photo.PhotoError, match="25 megapixels"):
        profile_photo.set_photo(_huge_png(10_000, 5_000), actor=w["owner"])
    assert limit == Image.MAX_IMAGE_PIXELS
    assert not getattr(_profile(w["owner"]), "photo", None)


def test_a_large_jpeg_is_decoded_scaled_down(w, monkeypatch):
    """C-F1: a JPEG under the cap is decoded already reduced (``draft``)."""
    from PIL import JpegImagePlugin

    calls = []

    original = JpegImagePlugin.JpegImageFile.draft

    def spy(self, mode, size):
        calls.append(size)
        return original(self, mode, size)

    monkeypatch.setattr(JpegImagePlugin.JpegImageFile, "draft", spy)
    profile_photo.set_photo(_jpeg(size=(4000, 3000), gps=False), actor=w["owner"])
    assert calls == [(512, 512)]
    with _profile(w["owner"]).photo.open("rb") as f:
        assert Image.open(f).size == (512, 512)


def test_photos_are_not_shown_to_others_while_the_directory_is_off(client, w):
    """C-F2: with the Owner directory feature off, a listed owner's photo is
    404 to everyone else; the owner still sees their own."""
    from core import features

    board = make_member(board=True)
    _upload(client, w["owner"])
    _list(w["owner"], photo=True)
    url = reverse("profile_photo", args=[_person(w["owner"]).pk])
    client.force_login(w["neighbor"])
    assert client.get(url).status_code == 200
    features.set_feature("directory", False, actor=board)
    assert client.get(url).status_code == 404
    client.force_login(w["owner"])
    assert client.get(url).status_code == 200


def test_a_form_without_the_photo_choice_keeps_it(w):
    """B8: update_my_profile without directory_show_photo (None) keeps the
    owner's choice; given, it is set; leaving the directory clears it."""
    _list(w["owner"], photo=True)
    services.update_my_profile(user=w["owner"], in_directory=True, directory_show_email=True)
    assert _profile(w["owner"]).directory_show_photo is True
    services.update_my_profile(user=w["owner"], in_directory=True, directory_show_photo=False)
    assert _profile(w["owner"]).directory_show_photo is False
    _list(w["owner"], photo=True)
    services.update_my_profile(user=w["owner"], in_directory=False)
    assert _profile(w["owner"]).directory_show_photo is False


def test_a_photo_file_the_store_could_not_delete_is_tried_again(
    client, w, django_capture_on_commit_callbacks
):
    """#481: the owner took it off, so it is deleted once the file store answers."""
    from unittest import mock

    from django.core.files.storage import default_storage

    from community.tasks import delete_photo_file

    _upload(client, w["owner"])
    name = _profile(w["owner"]).photo.name
    with (
        mock.patch.object(
            type(default_storage._wrapped), "delete", side_effect=ConnectionError("away")
        ),
        mock.patch.object(delete_photo_file, "defer") as later,
        django_capture_on_commit_callbacks(execute=True),
    ):
        profile_photo.remove_photo(actor=w["owner"])
    later.assert_called_once_with(name=name)
    assert default_storage.exists(name) and not _profile(w["owner"]).photo
    delete_photo_file(name=name)
    assert not default_storage.exists(name)
