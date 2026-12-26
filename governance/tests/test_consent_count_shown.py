"""How far a written consent has got is the first thing on the item, and on the Board agenda
list (owner 2026-12-22: "1 approved · 0 objected" was one small line beside a second copy of
the motion). Fictional data only."""

import datetime

import pytest
import time_machine
from django.core import mail

from community.models import BoardSeat
from governance import agenda
from governance.models import AgendaItem
from governance.tests.test_board_agenda import (  # noqa: F401  (fixtures)
    _rule,
    _rules_before_0870,
    board,
    manager,
    owner,
)

pytestmark = pytest.mark.django_db

MOTION = "Resolved, that the pond fence is repaired by the spring."


def _sent(board, **kw):  # noqa: F811
    item = agenda.add_item(
        title="Repair the pond fence",
        kind="policy",
        needs_decision=True,
        motion_text=MOTION,
        actor=board[0],
        **kw,
    )
    return item, agenda.send(item, path="consent", actor=board[0])


def _page(client, user, item):
    client.force_login(user)
    return client.get(f"/board/agenda/{item.pk}/").content.decode()


def _part(page, testid, end):
    return page.split(f'data-testid="{testid}"', 1)[1].split(end, 1)[0]


def test_the_count_and_who_has_signed_come_before_the_motion_shown_once(client, board):  # noqa: F811
    item, decision = _sent(board)
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    page = _page(client, board[1], item)
    assert "1 of 3 approved" in _part(page, "consent-count", "</p>")
    assert "2 more approvals needed" in _part(page, "consent-needed", "</p>")
    signers = _part(page, "consent-signers", "</ul>")
    assert signers.count("Signed<") == 1 and signers.count("Not signed yet") == 2
    for member in board:
        assert member.person.display_name in signers
    assert page.count(MOTION) == 1
    assert page.index("consent-count") < page.index('value="approve"') < page.index(MOTION)
    # The signer reads their own answer, and is not asked again.
    own = _page(client, board[0], item)
    assert "You approved" in own and 'value="approve"' not in own


def test_an_open_majority_consent_counts_objections_and_what_is_still_needed(client, board):  # noqa: F811
    _rule("board.action_without_meeting", "majority", "Bylaws § 4.9")
    item, decision = _sent(board)
    agenda.sign(decision, approve=False, fresh=True, actor=board[0])
    page = _page(client, board[1], item)
    assert "0 of 3 approved · 1 objected" in _part(page, "consent-count", "</p>")
    assert "2 more approvals needed" in _part(page, "consent-needed", "</p>")
    signers = _part(page, "consent-signers", "</ul>")
    assert "Signed<" in signers and "objected" not in signers
    assert "You objected" in _page(client, board[0], item)


def test_a_signer_who_left_the_board_is_not_shown_as_still_to_sign(client, board):  # noqa: F811
    item, _decision = _sent(board)
    BoardSeat.objects.unscoped("t").filter(person=board[2].person).delete()
    signers = _part(_page(client, board[0], item), "consent-signers", "</ul>")
    # Someone who left without signing is no longer asked (#680).
    assert "Can no longer sign" not in signers and signers.count("Not signed yet") == 2


def test_nobody_is_asked_to_sign_their_own_matter_or_after_the_deadline(
    client,
    board,  # noqa: F811
    monkeypatch,
    django_capture_on_commit_callbacks,
):
    item, decision = _sent(board)
    real = agenda._is_own
    with monkeypatch.context() as m:
        m.setattr(agenda, "_is_own", lambda p, i: p.pk == board[1].person.pk or real(p, i))
        page = _page(client, board[1], item)
        assert "Can no longer sign" in page and 'value="approve"' not in page
        assert "It stays open until" in page
        assert 'value="approve"' in _page(client, board[2], item)
        # Nor do Decisions waiting for you, My items or the reminder ask them.
        assert agenda.awaiting_signature(board[1]) == []
        assert agenda.awaiting_signature(board[2]) == [decision]
        mail.outbox.clear()
        with django_capture_on_commit_callbacks(execute=True):
            agenda.send_reminders(decision.closes_at - datetime.timedelta(days=1))
        told = {a for m_ in mail.outbox for a in m_.to}
        assert board[2].email in told and board[1].email not in told
    with time_machine.travel(decision.closes_at + datetime.timedelta(minutes=2), tick=False):
        page = _page(client, board[1], item)
    assert "The deadline has passed" in page and 'value="approve"' not in page


def test_the_agenda_list_and_the_decisions_page_show_the_count(client, board):  # noqa: F811
    item, decision = _sent(board)
    AgendaItem.objects.unscoped("t").filter(pk=item.pk).update(due_on=datetime.date(2030, 1, 31))
    agenda.add_item(title="Not sent yet", kind="policy", needs_decision=True, actor=board[0])
    agenda.sign(decision, approve=True, fresh=True, actor=board[0])
    client.force_login(board[1])
    page = client.get("/board/agenda/").content.decode()
    # As small as the row's other small text (owner, 2026-12-23).
    assert page.count('<div class="small" data-testid="row-consent-count"') == 1
    assert "1 of 3 approved" in _part(page, "row-consent-count", "</div>")
    assert "Open until" in page and "Due by Jan 31" in page
    waiting = client.get("/board/decisions/").content.decode()
    assert "1 of 3 approved" in _part(waiting, "decision-consent-count", "</strong>")


def test_the_manager_sees_the_count_but_never_signs_and_an_owner_sees_nothing(
    client,
    board,  # noqa: F811
    manager,  # noqa: F811
    owner,  # noqa: F811
):
    item, _decision = _sent(board)
    page = _page(client, manager, item)
    assert "0 of 3 approved" in page and 'value="approve"' not in page
    client.force_login(owner)
    assert client.get(f"/board/agenda/{item.pk}/").status_code == 404
