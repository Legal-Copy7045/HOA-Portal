"""Persona walks for 0.105.0: reopening initial setup mode by two board
members (D-SETUPREOPEN, owner 2026-12-13) and the typed-matter vote check.

A board member asks with a fresh check; the one who asked is refused when
they try to agree; a different board member agrees with a fresh check and
setup mode is on, with only those two able to act alone. Staff and owners
can't ask. A vote whose wording names a typed matter is refused under
another type. Every scenario runs in the shared persona world's savepoint.
All data is fictional."""

from __future__ import annotations

from importlib import import_module

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

FUNCTION = "security.setup_reopen"


def _fresh_request(as_, world, who):
    """The session the persona signed in with (allauth recorded the code's
    use there, which ``core.fresh_mfa.is_fresh`` reads)."""
    from django.test import RequestFactory

    client = as_(who)
    request = RequestFactory().post("/")
    request.session = import_module(settings.SESSION_ENGINE).SessionStore(
        client.session.session_key
    )
    request.user = world.user(who)
    return request


def _off():
    from core import setup_mode
    from core.models import SetupModeEvent

    if setup_mode.on():
        SetupModeEvent.objects.create(kind=SetupModeEvent.Kind.ENDED_EARLY, reason="persona walk")


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize(("who", "second"), [("president", "treasurer"), ("secretary", "director")])
def test_one_board_member_asks_and_a_different_one_agrees(world, as_, effects, who, second):
    from core import delayed, setup_mode

    _off()
    action = setup_mode.request_reopen(
        actor=world.user(who), request=_fresh_request(as_, world, who), reason="persona walk"
    )
    assert not setup_mode.on() and effects.audit("setup_mode.reopen_requested")
    with pytest.raises(delayed.DelayedError):  # never their own request
        delayed.agree(action, actor=world.user(who), request=_fresh_request(as_, world, who))
    delayed.agree(action, actor=world.user(second), request=_fresh_request(as_, world, second))
    assert setup_mode.on() and setup_mode.reopened()
    assert effects.audit("setup_mode.reopened")
    others = [b for b in P.BOARD if b not in (who, second)]
    for b in others:  # only the two who reopened it act alone
        assert not setup_mode.may_act_alone(world.user(b), _fresh_request(as_, world, b))
    assert setup_mode.may_act_alone(world.user(second), _fresh_request(as_, world, second))


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["manager", "auditor", "sysadmin", "sole_owner"])
def test_nobody_off_the_board_asks_to_reopen(world, as_, effects, who):
    from core import setup_mode

    _off()
    effects.mark()
    with pytest.raises(PermissionDenied):
        setup_mode.request_reopen(
            actor=world.user(who), request=_fresh_request(as_, world, who), reason="x"
        )
    assert not setup_mode.on() and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", P.BOARD)
def test_a_typed_matter_is_refused_under_another_type(world, as_, effects, who):
    from governance import services
    from governance.models import Vote, VoteKind

    before = Vote.objects.count()
    with pytest.raises(services.GovernanceError, match="Remove a director"):
        services.create_vote(
            title="Remove director Pat Example (persona)",
            kind=VoteKind.FORMAL,
            options=["Yes", "No"],
            vote_type="budget_rejection",
            actor=world.user(who),
        )
    assert Vote.objects.count() == before
