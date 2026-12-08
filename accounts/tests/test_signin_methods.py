"""Sign-in methods on the People list and its CSV (owner 2026-12-07)."""

from __future__ import annotations

import csv
import io

import pytest
from allauth.mfa.models import Authenticator
from django.urls import reverse
from django.utils import timezone

from accounts import signin_methods
from accounts.models import PhoneSignIn
from audit.models import AuditEvent
from community.models import Person, Role
from community.tests.factories import LotFactory, PersonFactory, make_member
from core.scoping import system_access

pytestmark = pytest.mark.django_db

PHONE = "+15555550142"  # fictional (555-01xx)
CREDENTIAL_ID = "cred-id-not-shown-7731"


@pytest.fixture
def people():
    board = make_member(board=True, lots=[LotFactory()])
    # An app (make_member enrolls one) and two passkeys.
    keys = make_member(lots=[LotFactory()])
    for _ in range(2):
        Authenticator.objects.create(
            user=keys, type=Authenticator.Type.WEBAUTHN, data={"credential_id": CREDENTIAL_ID}
        )
    # A homeowner with phone codes only (D164).
    phone = make_member(lots=[LotFactory()], mfa=False)
    with system_access("test setup"):
        PhoneSignIn.objects.create(user=phone, number=PHONE, usable_from=timezone.now())
    # A login with nothing yet, and a person with no login at all.
    nothing = make_member(lots=[LotFactory()], mfa=False)
    nologin = PersonFactory(display_name="Nolan Nologin")
    return {
        "board": board,
        "keys": keys,
        "phone": phone,
        "nothing": nothing,
        "nologin": nologin,
    }


def _csv(response) -> list[dict]:
    return list(csv.DictReader(io.StringIO(response.content.decode())))


def test_methods_are_types_and_counts(people):
    found = signin_methods.methods_for(
        people["board"], [people[k].pk for k in ("keys", "phone", "nothing")]
    )
    keys = found[people["keys"].pk]
    assert (keys.passkeys, keys.apps, keys.phone) == (2, 1, False)
    assert keys.labels == ["2 passkeys", "Authenticator app"]
    assert found[people["phone"].pk].labels == ["Text message"]
    assert found[people["nothing"].pk].text == "None yet"
    assert not found[people["nothing"].pk].any


def test_board_sees_the_column_without_numbers_or_ids(client, people):
    client.force_login(people["board"])
    html = client.get(reverse("people")).content.decode()
    assert "<th>Sign-in methods</th>" in html
    assert "2 passkeys" in html and "Text message" in html and "None yet" in html
    assert reverse("people_signin_methods") in html
    assert PHONE not in html and "5550142" not in html and CREDENTIAL_ID not in html


def test_csv_lists_methods_and_last_sign_in_without_secrets(client, people):
    people["keys"].last_login = timezone.now()
    people["keys"].save(update_fields=["last_login"])
    client.force_login(people["board"])
    response = client.get(reverse("people_signin_methods"))
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert "attachment;" in response["Content-Disposition"]
    body = response.content.decode()
    for secret in (PHONE, "5550142", CREDENTIAL_ID, "data", "seed"):
        assert secret not in body
    rows = {r["Name"]: r for r in _csv(response)}
    keys = rows[people["keys"].person.display_name]
    assert keys["Sign-in methods"] == "2 passkeys, Authenticator app"
    assert (keys["Passkeys"], keys["Authenticator apps"], keys["Text message"]) == ("2", "1", "No")
    assert keys["Last sign-in"] == timezone.localdate().isoformat()
    assert "Owner" in keys["Roles"]
    phone = rows[people["phone"].person.display_name]
    assert phone["Sign-in methods"] == "Text message" and phone["Text message"] == "Yes"
    nothing = rows[people["nothing"].person.display_name]
    assert nothing["Sign-in methods"] == "None yet" and nothing["Last sign-in"] == "Never"
    # Only people with a login are listed.
    assert "Nolan Nologin" not in rows
    with system_access("test check"):
        expected = {
            p.display_name
            for p in Person.objects.filter(user__isnull=False, merged_into__isnull=True)
        }
    assert set(rows) == expected


def test_csv_download_is_audited_by_count_only(client, people):
    client.force_login(people["board"])
    client.get(reverse("people_signin_methods"))
    event = AuditEvent.objects.get(action="people.signin_methods_exported")
    assert set(event.metadata) <= {"rows"}
    with system_access("test check"):
        assert event.metadata["rows"] == Person.objects.filter(user__isnull=False).count()


def test_csv_cells_cannot_start_a_formula(client, people):
    person = people["nothing"].person
    person.display_name = "=HYPERLINK(1)"
    person.save(update_fields=["display_name"])
    client.force_login(people["board"])
    names = [r["Name"] for r in _csv(client.get(reverse("people_signin_methods")))]
    assert "'=HYPERLINK(1)" in names


@pytest.mark.parametrize("who", ["owner", "manager", "sysadmin"])
def test_others_get_neither_the_column_nor_the_csv(client, people, who):
    user = {
        "owner": people["keys"],
        "manager": make_member(roles=[Role.MANAGER]),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
    }[who]
    client.force_login(user)
    assert client.get(reverse("people_signin_methods")).status_code == 403
    page = client.get(reverse("people"))
    assert "Sign-in methods" not in page.content.decode()
    assert not AuditEvent.objects.filter(action="people.signin_methods_exported").exists()


def test_anonymous_is_sent_to_sign_in(client):
    response = client.get(reverse("people_signin_methods"))
    assert response.status_code == 302 and "login" in response["Location"]
