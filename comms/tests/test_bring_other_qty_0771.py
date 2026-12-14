"""What to bring, 0.77.1 (owner 2026-12-05): "I'll bring something else"
takes how many, and the line reads "Tents x3 · Test User" (a times sign) on one line like
the sign-up sheet. Fictional data only."""

from __future__ import annotations

import datetime
import html

import pytest
from django.urls import reverse
from django.utils import timezone

from comms import social
from comms.models import BringItem
from community.tests.factories import LotFactory, make_member
from core.tests.pdftext import pdf_text
from governance import committee_settings as cs
from governance import services as gov
from governance.models import CommitteeKind

pytestmark = pytest.mark.django_db

TIMES = chr(0xD7)


@pytest.fixture
def party():
    board = make_member(board=True)
    ben = make_member(lots=[LotFactory(street_address="3 Heron Lane")])
    bob = make_member(lots=[LotFactory(street_address="5 Heron Lane")])
    dina = make_member(lots=[LotFactory(street_address="9 Heron Lane")])
    club = gov.create_committee(name="Social", actor=board)
    cs.update_settings(club, kind=CommitteeKind.SOCIAL, actor=board)
    gov.appoint_committee_member(club, person=ben.person, role="chair", actor=board)
    e = social.create_event(
        club,
        title="Fall Block Party",
        starts_at=timezone.now() + datetime.timedelta(days=7),
        actor=ben,
    )
    return {"board": board, "ben": ben, "bob": bob, "dina": dina, "event": e}


def _page(client, user, event):
    client.force_login(user)
    return html.unescape(client.get(reverse("event_detail", args=[event.pk])).content.decode())


def test_something_else_takes_how_many_and_shows_item_times_n_on_one_line(client, party):
    e = party["event"]
    client.force_login(party["bob"])
    page = _page(client, party["bob"], e)
    assert "How many" in page.split("I'll bring something else")[1]
    response = client.post(
        reverse("event_bring_add", args=[e.pk]), {"item": "Tents", "quantity": "3"}
    )
    assert response.status_code == 302
    (line,) = BringItem.objects.unscoped("t").filter(event=e, removed=False)
    assert line.quantity == 3 and line.item == "Tents"
    # 0.108: everyone reads "Tents" in the Item column and 3 in Quantity,
    # laid out as the "What to bring" table.
    for who in ("bob", "dina", "ben"):
        page = _page(client, party[who], e)
        others = page.split('data-testid="others-list"')[1].split("</table>")[0]
        assert 'data-testid="bring-other-item">Tents</span>' in others
        assert '<td class="num qty">3</td>' in others


def test_one_shows_no_times_and_missing_how_many_means_one(client, party):
    e = party["event"]
    client.force_login(party["bob"])
    client.post(reverse("event_bring_add", args=[e.pk]), {"item": "Lawn games"})
    (line,) = BringItem.objects.unscoped("t").filter(event=e, removed=False)
    assert line.quantity == 1
    page = _page(client, party["bob"], e)
    assert 'data-testid="bring-other-item">Lawn games</span>' in page


@pytest.mark.parametrize("bad", ["0", "1000", "-2", "lots"])
def test_how_many_out_of_range_is_refused(client, party, bad):
    e = party["event"]
    client.force_login(party["bob"])
    response = client.post(
        reverse("event_bring_add", args=[e.pk]), {"item": "Tents", "quantity": bad}
    )
    assert response.status_code == 400
    assert not BringItem.objects.unscoped("t").filter(event=e).exists()


def test_the_service_refuses_out_of_range_too(party):
    with pytest.raises(social.SocialError):
        social.add_bring_item(party["event"], item="Tents", quantity=0, actor=party["bob"])
    with pytest.raises(social.SocialError):
        social.add_bring_item(party["event"], item="Tents", quantity=1000, actor=party["bob"])


def test_own_line_changes_how_many_and_another_persons_line_is_404(client, party):
    e = party["event"]
    mine = social.add_bring_item(e, item="Tents", quantity=3, actor=party["bob"])
    client.force_login(party["bob"])
    url = reverse("event_bring_action", args=[mine.pk, "change"])
    client.post(url, {"item": "Tents", "quantity": "2"})
    mine.refresh_from_db()
    assert mine.quantity == 2
    client.force_login(party["dina"])
    assert client.post(url, {"item": "Tents", "quantity": "9"}).status_code == 404
    mine.refresh_from_db()
    assert mine.quantity == 2


def test_the_printed_list_shows_how_many_for_something_else(client, party):
    e = party["event"]
    social.add_bring_item(e, item="Tents", quantity=3, actor=party["bob"])
    client.force_login(party["ben"])
    text = pdf_text(client.get(reverse("event_bring_pdf", args=[e.pk])).content)
    row = next(ln for ln in text.splitlines() if "Tents" in ln)
    assert "3" in row.replace("Tents", "")
