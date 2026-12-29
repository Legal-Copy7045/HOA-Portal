# ruff: noqa: F811
"""Review 2026-12-28 (C6): the pre-launch send. The letter made afterwards for an owner
whose email of that send bounced passes the hold at the print-and-mail service, as the
send's own letters do; any other mailing is still refused. Fictional data only."""

from __future__ import annotations

import pytest

from comms import mailhold, owner_comms
from comms.models import DeliveryReason
from comms.tests.test_prelaunch_send import (  # noqa: F401
    _approve,
    _draft,
    _no_worker,
    production,
    w,
)

pytestmark = pytest.mark.django_db


def test_c6_the_letter_after_a_bounced_pre_launch_email_may_go_through_the_service(
    production,
    w,
):
    """A pre-launch send emails every address on file (nobody confirmed them). The
    letter made for an owner whose email bounced is a new mailing of the same
    approved send: it has the same pass."""
    comm = _draft(w)
    _approve(comm, w["board"])
    release = owner_comms.release_of(comm)
    assert release is not None
    assert not mailhold.paper_refused(True, mailing_id=release.mailing_id)  # its own letters go
    made = owner_comms.paper_instead(comm, [w["on_file"].pk], reason=DeliveryReason.BOUNCED)
    assert made, "the bounced owner's paper copy is made"
    assert not mailhold.paper_refused(True, mailing_id=made[0])
    # Another mailing, of no pre-launch send, is still refused while the hold is on.
    assert mailhold.paper_refused(True, mailing_id=made[0] + 1000)
