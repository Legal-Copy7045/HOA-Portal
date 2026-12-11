"""Who did something is shown by name, never by email address (0.91 follow-up).

0.91.0 showed reimbursement approvers by name; register import, retention
runs, the recovery kit, sysadmin activity, capital contributions, server
tasks, write-offs, payment plans, contracts and the historic books import
still printed the login's email address beside "by". The ``person_name``
filter (core/templatetags/portal.py) gives the Person's display name; these
tests keep a template from printing an actor's email again.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings
from django.template import Context, Template
from django.urls import reverse

from community.models import Role
from community.tests.factories import LotFactory, make_member
from core.people import display_name

TEMPLATES = Path(settings.BASE_DIR) / "templates"

# A template variable naming who did something, read as an email address:
# ``x.requested_by.email``, ``d.by.email``, ``e.actor.email``,
# ``a.approver.email``, ``c.author.email``, ``h.history_user.email``.
ACTOR_EMAIL = re.compile(r"\b[a-z_.]*(?:_by|\bby|actor|approver|author|history_user)\.email\b")
# ``by_channel`` (Mail hold's counts per channel) is not a person.
NOT_A_PERSON = ("by_channel.email",)
# The login has no name of its own: get_full_name is empty and get_username is
# the email, so a fallback to either printed the email address.
LOGIN_NAME = re.compile(r"\.get_full_name\b|\.get_username\b")


def _template_files():
    return sorted(TEMPLATES.rglob("*.html")) + sorted(TEMPLATES.rglob("*.txt"))


def test_no_template_prints_an_actors_email():
    found = []
    for path in _template_files():
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for tag in re.findall(r"\{\{.*?\}\}", line):
                hit = ACTOR_EMAIL.search(tag)
                if hit and not any(ok in tag for ok in NOT_A_PERSON):
                    found.append(f"{path.relative_to(TEMPLATES)}:{number}: {hit.group(0)}")
    assert not found, (
        "Show who did something with |person_name (their community name), never "
        "their email address:\n" + "\n".join(found)
    )


def test_no_template_falls_back_to_the_login_name():
    found = [
        f"{path.relative_to(TEMPLATES)}:{number}"
        for path in _template_files()
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if LOGIN_NAME.search(line)
    ]
    assert not found, "Use |person_name, not get_full_name or get_username:\n" + "\n".join(found)


@pytest.mark.django_db
def test_person_name_filter_gives_the_display_name():
    user = make_member(email="first.officer@example.com")
    template = Template(
        '{% load portal %}{{ who|person_name }}|{{ none|person_name:"the system" }}'
    )
    out = template.render(Context({"who": user, "none": None}))
    name = display_name(user)
    assert out == f"{name}|the system"
    assert "@" not in out


@pytest.mark.django_db
def test_person_name_without_a_person_never_shows_the_whole_address():
    from community.tests.factories import UserFactory

    login = UserFactory(email="lonely.login@example.com")
    out = Template("{% load portal %}{{ who|person_name }}").render(Context({"who": login}))
    # 0.96.0 (owner): a neutral label, never any part of the address.
    assert out == "Account holder (no name on record)" and "lonely" not in out


@pytest.mark.django_db
def test_emails_greet_a_login_with_no_name_without_the_label():
    """0.96.0 review BUG-003: "Hello <name>," and "<first name> from your
    household" leave the name out rather than print the neutral label."""
    from community.tests.factories import UserFactory
    from core.people import known_name

    login = UserFactory(email="lonely.login@example.com")
    assert known_name(login) == ""
    assert known_name(None) == ""


@pytest.mark.django_db
def test_retention_runs_show_who_ran_them_by_name(client):
    from community import retention

    board = make_member(board=True, email="runs.retention@example.com")
    retention.run(actor=board)
    client.force_login(board)
    page = client.get(reverse("retention")).content.decode()
    assert display_name(board) in page
    assert "runs.retention@example.com" not in page


@pytest.mark.django_db
def test_sysadmin_activity_lists_people_by_name(client):
    from audit.services import record_event

    sysadmin = make_member(roles=[Role.SYSADMIN], email="the.sysadmin@example.com")
    record_event("role.sysadmin_nominated", actor=sysadmin, metadata={"person_id": 1})
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    response = client.get(reverse("sysadmin_activity"))
    page = response.content.decode()
    assert response.status_code == 200
    assert display_name(sysadmin) in page
    assert "the.sysadmin@example.com" not in page
    csv = client.get(reverse("sysadmin_activity"), {"export": "csv"}).content.decode()
    assert "the.sysadmin@example.com" not in csv
