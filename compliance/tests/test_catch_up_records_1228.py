"""Catch-up 0.218.0, review of 12-28: sales recorded after the deed's date (SIR-501 to 504).

Whoever was the owner on record when a notice went out reads it, with its steps, files,
messages and letters until anybody recorded the sale; nobody else ever does."""

from __future__ import annotations

import datetime

import pytest
import time_machine
from django.urls import reverse

from comms import threads
from community import services as community
from community.tests.factories import LotFactory, make_member
from compliance import services
from compliance.models import Violation
from compliance.tests.test_home_sold import EXEMPT, _fresh, png
from core.tests.pdftext import pdf_text
from documents.attachments import attach, attachments_for
from documents.home_documents import for_home
from ledger import yearly_summary

pytestmark = pytest.mark.django_db
OPEN = ("open", "noticed", "responded", "hearing")


def _at(day: int, hour: int = 15):
    return datetime.datetime(2026, 6, day, hour, tzinfo=datetime.UTC)


def _sell(w, buyer, day: int):
    community.transfer_lot(
        w["lot"],
        new_owners=[buyer.person],
        transfer_date=datetime.date(2026, 6, day),
        actor=w["board"],
        contribution=EXEMPT,
    )


def _notice(w):
    v = services.report(
        lot=w["lot"], category="parking", description="Fictional boat", actor=w["board"]
    )
    return services.VIOLATION.apply(v, "send_notice", actor=w["board"])


@pytest.fixture
def w():
    with time_machine.travel(_at(1).replace(year=2025)):
        board, lot = make_member(board=True), LotFactory()
        community.set_rule(key="violation.cure_days", value="14", citation="Rules 2", actor=board)
        community.set_rule(
            key="violation.hearing_notice_days", value="10", citation="Rules 9", actor=board
        )
        users = {name: make_member() for name in ("middle", "last")}
        first = make_member(lots=[lot], since=datetime.date(2025, 1, 1))
    return {"board": board, "lot": lot, "first": first, **users}


def _reads_nothing(client, user, v):
    client.force_login(user)
    for name in ("violation_detail", "violation_letter", "timeline_violation"):
        assert client.get(reverse(name, args=[v.pk])).status_code == 404
    for f in attachments_for(v):
        assert client.get(reverse("violation_file", args=[v.pk, f.pk])).status_code == 404
    assert not Violation.objects.for_user(user).filter(pk=v.pk).exists()


@pytest.mark.parametrize("sent", [5, 12], ids=["in the middle owner's dates", "after both deeds"])
def test_two_sales_recorded_late_together_leave_the_notice_with_who_got_it(client, w, sent):
    """SIR-501: the owner between two sales read the first owner's notice, in their own name."""
    with time_machine.travel(_at(sent)) as clock:
        v = _notice(w)
        attach(v, png(), actor=w["first"], label=services.OWNER_FIX_LABEL)
        threads.post("violation", v, body="Fictional words", actor=w["first"])
        clock.move_to(_at(20))
        _sell(w, w["middle"], 1)
        _sell(w, w["last"], 10)
        clock.move_to(_at(21))
        for user in (w["middle"], w["last"]):
            _reads_nothing(client, user, v)
        client.force_login(w["first"])
        text = pdf_text(client.get(reverse("violation_letter", args=[v.pk])).content)
        assert w["first"].person.display_name in text
        assert not any(w[who].person.display_name in text for who in ("middle", "last"))
        (photo,) = attachments_for(v)
        assert client.get(reverse("violation_file", args=[v.pk, photo.pk])).status_code == 200


def test_the_owner_between_two_sales_reads_only_the_notice_sent_to_them(client, w):
    """SIR-501, the other way: their own stays theirs, without the first owner's part."""
    with time_machine.travel(_at(5)) as clock:
        v = _notice(w)
        services.respond(v, text="First answer", actor=w["first"])
        attach(v, png("first.png"), actor=w["first"], label=services.OWNER_FIX_LABEL)
        threads.post("violation", v, body="First words", actor=w["first"])
        clock.move_to(_at(8))
        _sell(w, w["middle"], 1)
        clock.move_to(_at(9))
        services.VIOLATION.apply(_fresh(v), "send_notice", actor=w["board"])
        assert not threads.messages_for("violation", v, w["middle"])  # still the owner
        attach(v, png("middle.png"), actor=w["middle"], label=services.OWNER_FIX_LABEL)
        clock.move_to(_at(15))
        _sell(w, w["last"], 15)
        clock.move_to(_at(16))
        middle, first = w["middle"], w["first"]
        files = list(attachments_for(v))
        for user, name in ((middle, "middle.png"), (first, "first.png")):
            assert Violation.objects.for_user(user).filter(pk=v.pk).exists()
            read = [f.original_filename for f in services.readable_files(user, _fresh(v), files)]
            assert read == [name]
        assert [e.action for e in services.history_for(middle, v)] == ["send_notice"]
        assert not threads.messages_for("violation", v, middle)
        assert [m.body for m in threads.messages_for("violation", v, first)] == ["First words"]
        client.force_login(middle)
        text = pdf_text(client.get(reverse("violation_letter", args=[v.pk])).content)
        assert middle.person.display_name in text and first.person.display_name not in text


def test_an_end_changed_to_an_earlier_day_gives_the_seller_nothing_of_the_buyers(w):
    """SIR-501: the history row of the new end is later than the buyer's notice."""
    from community.models import Ownership
    from core.scoping import system_access

    with time_machine.travel(_at(10)) as clock:
        with system_access("t"):
            deed = Ownership.objects.get(lot=w["lot"])
        community.end_ownership(deed, end_date=datetime.date(2026, 6, 10), actor=w["board"])
        clock.move_to(_at(11))
        community.record_ownership(
            person=w["middle"].person,
            lot=w["lot"],
            start_date=datetime.date(2026, 6, 10),
            actor=w["board"],
        )
        clock.move_to(_at(12))
        v = _notice(w)
        clock.move_to(_at(14))
        community.end_ownership(deed, end_date=datetime.date(2026, 6, 8), actor=w["board"])
        assert not Violation.objects.for_user(w["first"]).filter(pk=v.pk).exists()
        assert Violation.objects.for_user(w["middle"]).filter(pk=v.pk).exists()


def test_a_co_owner_who_left_never_reads_a_hearing_set_after(client, w):
    """Release review SIR-001: their letter showed the date and place the hearing moved to."""
    from community.models import Ownership
    from core.scoping import system_access

    first = w["first"]
    with time_machine.travel(_at(5)) as clock:
        community.record_ownership(
            person=w["middle"].person,
            lot=w["lot"],
            start_date=datetime.date(2026, 6, 1),
            actor=w["board"],
        )
        v = _notice(w)
        clock.move_to(_at(14))
        with system_access("t"):
            deed = Ownership.objects.get(lot=w["lot"], person=first.person)
        community.end_ownership(deed, end_date=datetime.date(2026, 6, 10), actor=w["board"])
        clock.move_to(_at(16))
        services.VIOLATION.apply(
            _fresh(v), "schedule_hearing", actor=w["board"], note="June 30, 7 PM (test)"
        )
        Violation.objects.unscoped("t").filter(pk=v.pk).update(
            hearing_at=_at(30), hearing_place="Fictional Hall"
        )
        assert services._for_reader(_fresh(v), w["middle"]).hearing_place == "Fictional Hall"
        read = services._for_reader(_fresh(v), first)
        assert (read.hearing_at, read.hearing_place) == (None, "")


def test_a_notice_settled_before_the_sale_was_recorded_reads_settled(client, w):
    """SIR-502 and SIR-503: it read "Notice sent" for ever, and the year's summary left it out."""
    first = w["first"]
    with time_machine.travel(_at(5)) as clock:
        v = _notice(w)
        clock.move_to(_at(6))
        services.VIOLATION.apply(
            _fresh(v), "schedule_hearing", actor=w["board"], note="June 30, 7 PM (test)"
        )
        clock.move_to(_at(7))
        services.respond(_fresh(v), text="Moved it", actor=first)
        attach(v, png(), actor=first, label=services.OWNER_FIX_LABEL)
        clock.move_to(_at(9))
        services.VIOLATION.apply(_fresh(v), "mark_cured", actor=w["board"])
        clock.move_to(_at(15))
        _sell(w, w["middle"], 1)
        clock.move_to(_at(16))
        (row,) = services.rows_as_read(first, Violation.objects.for_user(first))
        assert row.state == "cured"
        rows = Violation.objects.for_user(first)
        assert not rows.filter(services.open_as_read(first, OPEN)).exists()
        assert len(services.readable_files(first, _fresh(v), list(attachments_for(v)))) == 1
        assert services.letters_for(_fresh(v), first) == ["notice", "hearing", "decision"]
        client.force_login(first)
        for part in ("notice", "hearing", "decision"):
            got = client.get(reverse("violation_letter", args=[v.pk]) + f"?letter={part}")
            text = pdf_text(got.content)
            assert first.person.display_name in text
            assert w["middle"].person.display_name not in text
        labels = [d.title for _k, _l, docs in for_home(w["lot"], first) for d in docs]
        assert {*services.LETTERS.values()} <= {*labels}
        (line,) = yearly_summary.for_owner(first, w["lot"], 2026).violations
        assert (line["opened"], line["closed"]) == (
            datetime.date(2026, 6, 5),
            datetime.date(2026, 6, 9),
        )
        assert line["state"] == "Cured" and line["era"].end == datetime.date(2026, 5, 31)
        assert not yearly_summary.for_owner(w["middle"], w["lot"], 2026).violations
        _reads_nothing(client, w["middle"], v)


def test_the_sellers_letter_keeps_the_rules_it_named(client, w):
    """SIR-504: after the sale it lost its days and rule; later it named the buyer's rule."""

    def letter():
        client.force_login(w["first"])
        text = pdf_text(client.get(reverse("violation_letter", args=[v.pk])).content)
        return " ".join(text.split())

    with time_machine.travel(_at(5)) as clock:
        v = _notice(w)
        clock.move_to(_at(7))
        assert services.notice_went_out(v.pk)
        clock.move_to(_at(10))
        _sell(w, w["middle"], 10)
        clock.move_to(_at(11))
        text = letter()
        assert "by June 21, 2026 (14 days, Rules 2)" in text and "Rules 9" in text
        community.set_rule(
            key="violation.hearing_notice_days", value="10", citation="Rules 77", actor=w["board"]
        )
        services.VIOLATION.apply(_fresh(v), "send_notice", actor=w["board"])
        text = letter()
        assert "by June 21, 2026." in text
        assert "Rules 77" not in text and "Rules 9" not in text
