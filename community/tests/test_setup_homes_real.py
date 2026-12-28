"""D-SETUP-HOMES-REAL: pressing Save and next through the Setup guide with nothing loaded
never marks Homes and owners done, so initial setup mode does not end on an empty portal."""

import time

import lxml.html
import pytest
from django.core.management import call_command
from django.urls import reverse

from community import setup
from community.models import Person
from community.tests.factories import UserFactory, enroll_totp
from core import fresh_mfa, setup_mode
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def steve(client):
    call_command(
        "bootstrap_first_officer", name="Sam Example", email="sam@example.org", also_sysadmin=True
    )
    with system_access("fr"):
        person = Person.objects.get()
        user = UserFactory(email="sam@example.org")
        person.user = user
        person.save()
    enroll_totp(user)
    client.force_login(user)
    s = client.session
    s[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    s.save()
    assert setup_mode.on()
    return user


def form_data(page: str, want_action="save"):
    doc = lxml.html.fromstring(page)
    for form in doc.iter("form"):
        if (form.get("method") or "").lower() != "post":
            continue
        fid = form.get("id")
        buttons = form.xpath(".//*[@name='action']")
        if fid:
            buttons += doc.xpath(f"//*[@form='{fid}'][@name='action']")
        if not any(b.get("value") == want_action for b in buttons):
            continue
        data = {}
        fields = form.xpath(".//input|.//select|.//textarea")
        if fid:
            fields += doc.xpath(
                f"//input[@form='{fid}']|//select[@form='{fid}']|//textarea[@form='{fid}']"
            )
        for el in fields:
            name = el.get("name")
            if not name or name in ("action", "csrfmiddlewaretoken"):
                continue
            if el.tag == "input":
                t = (el.get("type") or "text").lower()
                if t in ("submit", "button", "file", "image"):
                    continue
                if t in ("checkbox", "radio"):
                    if el.get("checked") is not None:
                        data.setdefault(name, []).append(el.get("value", "on"))
                    continue
                data.setdefault(name, []).append(el.get("value", ""))
            elif el.tag == "textarea":
                data.setdefault(name, []).append((el.text or "").lstrip("\n"))
            else:
                opts = el.xpath(".//option[@selected]")
                if not opts and el.get("multiple") is None:
                    opts = el.xpath(".//option")[:1]
                for o in opts:
                    data.setdefault(name, []).append(o.get("value", o.text or ""))
        data["action"] = want_action
        return data
    return None


def test_save_and_next_with_nothing_loaded_leaves_homes_undone_and_setup_mode_on(client, steve):
    """No home, no email service, no monthly amount: "Save and next" on every step. Homes
    and owners is done by its data only, so it reads as passed over and setup mode stays."""
    from community.models import Lot
    from community.rules import rule

    client.post(reverse("setup_start"))
    for key in setup.KEYS:
        url = reverse("setup_step", args=[key])
        data = form_data(client.get(url).content.decode())
        if data is None:
            continue
        p = client.post(url, data)
        assert p.status_code == 302, key
    with system_access("fr"):
        assert not Lot.objects.exists()
    assert rule("dues.monthly_cents") in (None, 0, "")
    assert not setup.homes_check()["ok"]
    run = setup.current_run()
    assert setup.data_states(run).get("homes") != "completed", "Homes shows Done with no home"
    assert setup_mode.on(), "setup mode ended with no home, no email and no monthly amount"
