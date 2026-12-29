"""A document sent by paper mail through the fake PostGrid, for the tests of its own app."""

from __future__ import annotations

from comms import document_send, postgrid
from comms.tests.test_print_mail import TEST_KEY, FakePostGrid
from community.models import CommunityProfile
from core import features
from core.policy import SYSTEM


def through_postgrid(settings, monkeypatch, board, kind, key):
    settings.POSTGRID_API_KEY = TEST_KEY
    fake = FakePostGrid()
    monkeypatch.setattr(postgrid, "transport", fake)
    features.set_feature("print_mail_service", True, actor=SYSTEM)
    profile = CommunityProfile.get()
    profile.letterhead = "Example Farms HOA\n9 Office Park\nAnytown, PA 19380"
    profile.save()
    lots = {g["lot"] for g in document_send.mail_groups(document_send.load(kind, key, board))}
    for lot in lots:
        if "\n" not in lot.street_address:
            type(lot).objects.unscoped("test").filter(pk=lot.pk).update(
                street_address=f"{lot.street_address}\nAnytown, PA 19380"
            )
    result = document_send.send(kind, key, channel="mail", actor=board)
    assert result["post"] == "service_test"
    # On the cover page itself: PostGrid adds no page of its own.
    assert fake.letters() and all(b"top_first_page" in c["data"] for c in fake.letters())
    return fake
