"""Persona scenarios for HEIC photos (D-HEIC): an owner adds an iPhone photo to
their own ARC request and it is kept as a JPEG; others can't add or open one."""

import pytest
from django.urls import reverse

from documents.tests.test_heic_uploads import photo
from regression.scenarios.test_governance import _arc

pytestmark = pytest.mark.django_db


def _files(req):
    from documents.attachments import attachments_for

    return list(attachments_for(req))


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize("who", ["sole_owner", "joint_a", "two_lots"])
def test_an_owner_adds_an_iphone_photo_to_their_request(world, as_, effects, who):
    req = _arc(world, who)
    response = as_(who).post(reverse("arc_attach", args=[req.pk]), {"file": [photo()]})
    assert response.status_code == 302
    [kept] = _files(req)
    assert (kept.content_type, kept.original_filename) == ("image/jpeg", "IMG_0042.jpg")
    assert "attachment.added" in str(effects.audit())


@pytest.mark.scenario("arc.request")
@pytest.mark.parametrize("who", ["tenant", "former_owner"])
def test_someone_elses_request_takes_no_photo_from_them(world, as_, effects, who):
    req = _arc(world, "two_lots")
    effects.mark()
    response = as_(who).post(reverse("arc_attach", args=[req.pk]), {"file": [photo()]})
    assert response.status_code in (403, 404)
    assert _files(req) == []
    assert effects.nothing_changed(), effects.changes()
