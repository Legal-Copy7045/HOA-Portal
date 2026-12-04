"""The short name (owner request 2026-11-29): a board-editable short form of the
association's name for the menu, tab titles and email subject prefixes. Blank means
SITE_NAME; the legal name stays in documents."""

from __future__ import annotations

import pytest
from django.conf import settings
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community import services
from community.models import CommunityProfile, Role
from community.services import CommunityError
from community.tests.factories import LotFactory, make_member
from core import task_mail
from core.models import HostTask
from core.site_name import short_name

pytestmark = pytest.mark.django_db


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory(street_address="1 Short Way")])


def _set(actor, value, **kw):
    return services.update_profile(
        legal_name="Fictional Farms Homeowners Association",
        fiscal_year_start_month=1,
        short_name=value,
        actor=actor,
        **kw,
    )


def test_blank_short_name_falls_back_to_site_name(client, board):
    assert short_name() == settings.SITE_NAME
    client.force_login(board)
    html = client.get(reverse("home")).content.decode()
    assert f'class="brand-name" title="{settings.SITE_NAME} portal"' in html


def test_set_short_name_shows_in_brand_title_and_aria_label(client, board):
    _set(board, "Oak Creek")
    assert short_name() == "Oak Creek"
    client.force_login(board)
    html = client.get(reverse("home")).content.decode()
    assert '<span class="brand-name" title="Oak Creek portal">Oak Creek portal</span>' in html
    assert 'aria-label="Oak Creek"' in html
    assert "<title>" in html and "Oak Creek</title>" in html


def test_short_name_in_email_subject_but_legal_name_kept(board):
    _set(board, "Oak Creek")
    sysadmin = make_member(roles=[Role.SYSADMIN])
    assert sysadmin
    task = HostTask.objects.create(
        kind=HostTask.Kind.BACKUP,
        state="failed",
        started_at=timezone.now(),
        finished_at=timezone.now(),
    )
    mail.outbox = []
    assert task_mail.task_finished(task) >= 1
    assert mail.outbox[0].subject.startswith("[Oak Creek] ")
    assert CommunityProfile.get().legal_name == "Fictional Farms Homeowners Association"


def test_length_limit(board):
    _set(board, "x" * 24)
    with pytest.raises(CommunityError):
        _set(board, "x" * 25)
    assert CommunityProfile.get().short_name == "x" * 24


def test_plain_text_only_and_escaped_in_the_page(client, board):
    with pytest.raises(CommunityError):
        _set(board, "<b>Oak</b>")
    CommunityProfile.get()
    CommunityProfile.objects.filter(pk=1).update(short_name="<i>x</i>")  # even if stored raw
    client.force_login(board)
    html = client.get(reverse("home")).content.decode()
    assert 'title="<i>' not in html and 'aria-label="<i>' not in html
    assert "&lt;i&gt;x&lt;/i&gt;" in html.split("brand-name")[1][:80]
    assert html.count('aria-label="&lt;i&gt;x&lt;/i&gt;"') == 1


def test_only_the_board_can_change_it_and_it_is_audited(client, board):
    owner = make_member(lots=[LotFactory(street_address="2 Short Way")])
    manager = make_member(roles=[Role.MANAGER])
    for actor in (owner, manager):
        with pytest.raises(PermissionDenied):
            _set(actor, "Nope")
    assert CommunityProfile.get().short_name == ""
    client.force_login(board)
    r = client.post(
        reverse("community_profile_save"),
        {
            "legal_name": "Fictional Farms Homeowners Association",
            "fiscal_year_start_month": 1,
            "short_name": "Oak Creek",
        },
    )
    assert r.status_code in (200, 302)
    assert CommunityProfile.get().short_name == "Oak Creek"
    event = AuditEvent.objects.get(action="community.short_name_changed")
    assert event.metadata == {"from": "", "to": "Oak Creek"}


def test_wizard_details_step_shows_the_field(client, board):
    client.force_login(board)
    from community import setup

    key = next(s.key for s in setup.STEPS if s.kind == setup.PROFILE)
    page = client.get(reverse("setup_step", args=[key])).content.decode()
    assert 'name="short_name"' in page


def test_brand_name_wraps_never_an_ellipsis():
    """Owner 2026-12-04: the association name wraps or fits; an ellipsis does not help."""
    from pathlib import Path

    css = Path("static/css/site.css").read_text()
    rule = css.split(".brand .brand-name {")[1].split("}")[0]
    assert "white-space: normal" in rule and "ellipsis" not in rule and "nowrap" not in rule
    text = css.split(".brand .brand-text {")[1].split("}")[0]
    assert "overflow: hidden" not in text
