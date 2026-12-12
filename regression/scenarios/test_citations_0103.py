"""Persona walks for 0.103.0: the settings workbook, the Settings that need
attention page, the itemized accounting (9 + 3) and the Treasurer's
disbursement register.

Board members download the workbook and open the Needs page; the manager and
the auditor read the books pages but cannot publish, sign or touch settings;
an owner reaches none of them and a visitor is sent to sign in. Only the
Treasurer (an officer) is offered Sign on the register; a director without
an office is refused and nothing is recorded. Every scenario runs in the
shared persona world's savepoint and asserts that a refusal changed nothing.
All data is fictional."""

from __future__ import annotations

import pytest
from django.urls import reverse

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

FUNCTION = "settings.citations_0103"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _month() -> str:
    from django.utils import timezone

    return timezone.localdate().strftime("%Y-%m")


def _signatures() -> int:
    from operations.models import DisbursementRegisterSignature

    return DisbursementRegisterSignature.objects.count()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", P.BOARD)
def test_a_board_member_downloads_the_workbook_and_reads_the_needs_page(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    download = client.get(reverse("rules_workbook_download"))
    assert download.status_code == 200 and download["Content-Type"].startswith(XLSX)
    assert client.get(reverse("rules_workbook")).status_code == 200
    assert client.get(reverse("setup_needs")).status_code == 200
    page = client.get(reverse("itemized_accounting"))
    assert page.status_code == 200 and b"Itemized accounting (9 + 3)" in page.content
    assert effects.nothing_changed(), effects.changes()  # reading records nothing


@pytest.mark.scenario(FUNCTION, persona="treasurer")
def test_only_an_officer_is_offered_the_register_signature(world, as_, effects):
    url = reverse("treasurer_register") + f"?month={_month()}"
    page = as_("treasurer").get(url)
    assert page.status_code == 200 and b'data-testid="register-state"' in page.content
    effects.mark()
    before = _signatures()
    director = as_("director")
    assert b'data-testid="register-sign"' not in director.get(url).content
    response = director.post(reverse("treasurer_register"), {"month": _month()})
    assert response.status_code in (302, 403)
    assert _signatures() == before and effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["manager", "auditor"])
def test_staff_read_the_books_pages_but_never_publish_sign_or_set(world, as_, effects, who):
    client = as_(who)
    page = client.get(reverse("itemized_accounting"))
    assert page.status_code == 200 and b'data-testid="itemized-publish"' not in page.content
    register = client.get(reverse("treasurer_register") + f"?month={_month()}")
    assert register.status_code == 200 and b'data-testid="register-sign"' not in register.content
    effects.mark()
    assert client.get(reverse("rules_workbook_download")).status_code in (403, 404)
    assert client.get(reverse("setup_needs")).status_code in (403, 404)
    assert client.post(reverse("itemized_accounting"), {"year": 2026}).status_code in (403, 404)
    assert client.post(reverse("treasurer_register"), {"month": _month()}).status_code in (
        403,
        404,
    )
    assert effects.nothing_changed(), effects.changes()


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["sole_owner", "anonymous"])
def test_owners_and_visitors_reach_none_of_it(world, as_, effects, who):
    client = as_(who)
    effects.mark()
    for name in ("rules_workbook", "rules_workbook_download", "setup_needs", "itemized_accounting"):
        response = client.get(reverse(name))
        if who == "anonymous":
            assert response.status_code == 302 and "login" in response["Location"], name
        else:
            assert response.status_code in (403, 404), name
    response = client.get(reverse("treasurer_register") + f"?month={_month()}")
    assert response.status_code in ((302,) if who == "anonymous" else (403, 404))
    assert effects.nothing_changed(), effects.changes()
