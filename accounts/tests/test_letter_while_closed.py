"""A printed letter used while owner sign-ups are closed never promises a code that the message
hold drops, and a signed-in owner sees a recovery they may not have started. Fictional data only."""

import re

import pytest
from django.core import mail
from django.urls import reverse

from accounts import recovery, rollout
from accounts.tests.test_closed_signups import _open_signups
from accounts.tests.test_recovery import _owner as _login
from accounts.tests.test_recovery import _start
from accounts.tests.test_rollout import _owner, _pdf_code
from comms.models import MailHold
from comms.tests.test_mailhold import production  # noqa: F401
from community.tests.factories import make_member
from core import features

pytestmark = pytest.mark.django_db
CLOSED = "Sign-ups aren&#x27;t open yet"


@pytest.fixture
def board():
    user = make_member(board=True, email="board.a@example.com")
    features.set_feature("paper_invitations", True, actor=user)
    return user


def _use(client, code, email="new.owner@example.com"):
    client.logout()
    assert client.post(reverse("invite_code"), {"code": code}).status_code == 302
    mail.outbox.clear()
    answer = client.post(reverse("invite_accept"), {"step": "email", "email": email})
    return answer.content.decode()


def _letter(board):
    data, _n = rollout.print_letters([_owner("Morgan Imaginary", "").pk], actor=board)
    return _pdf_code(data)


def test_open_signups_send_the_code(client, production, board):  # noqa: F811
    _open_signups()
    page = _use(client, _letter(board))
    assert "We emailed a 6-digit code" in page and CLOSED not in page
    assert re.search(r"\b\d{6}\b", mail.outbox[0].body)


def test_a_letter_used_while_signups_are_closed_says_so(client, production, board):  # noqa: F811
    code = _letter(board)
    page = _use(client, code)
    assert CLOSED in page and "We emailed" not in page and not mail.outbox
    _open_signups()
    assert "We emailed a 6-digit code" in _use(client, code)  # the letter still works
    MailHold.objects.update(signups_open=False)
    assert CLOSED in _use(client, code)


def test_a_closed_sign_up_never_says_whose_address_it_is(client, production, board):  # noqa: F811
    assert CLOSED in _use(client, _letter(board), email="board.a@example.com")
    assert not mail.outbox


def test_the_invitations_page_warns_before_letters_are_mailed(client, production, board):  # noqa: F811
    words = "open sign-ups before you mail letters"
    client.force_login(board)
    assert words in client.get(reverse("rollout")).content.decode()
    _open_signups()
    assert words not in client.get(reverse("rollout")).content.decode()


def test_a_signed_in_owner_is_told_of_a_recovery_and_can_cancel_it(
    client, django_capture_on_commit_callbacks
):
    owner = _login()
    row = _start(client.__class__(), owner, django_capture_on_commit_callbacks)
    client.force_login(owner)
    page = client.get(reverse("home"), follow=True).content.decode()
    assert "recovery-waiting" in page and reverse("account_recovery_status") in page
    assert "recovery-waiting" not in client.get(reverse("account_recovery_status")).content.decode()
    client.post(reverse("account_recovery_status"))
    row.refresh_from_db()
    assert row.cancelled_at and recovery.open_recovery(owner) is None
    assert "recovery-waiting" not in client.get(reverse("home"), follow=True).content.decode()


def test_nobody_else_sees_the_recovery(client, django_capture_on_commit_callbacks):
    _start(client.__class__(), _login(), django_capture_on_commit_callbacks)
    client.force_login(make_member(board=True))
    assert "recovery-waiting" not in client.get(reverse("home"), follow=True).content.decode()
