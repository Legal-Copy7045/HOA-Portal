"""0.91.0, D202: a home's yearly summary, walked as each person it concerns.

* ``ledger.yearly_summary``: the persona world's sale (the former owner sold
  to the buyer 30 days ago) splits the sale's year. The buyer and the former
  owner each open their own part from My account / My history (page and PDF)
  and never the other's; an owner of another home gets 404 on the sold home;
  a household member reads their own home's; the tenant is refused. The
  board, manager and auditor read the whole year with both eras marked; the
  board and manager are offered Send, the auditor only reads.

Fictional people only."""

from __future__ import annotations

import datetime

import pytest
from django.urls import reverse
from django.utils import timezone

pytestmark = pytest.mark.django_db
FUNCTION = "ledger.yearly_summary"


def _sale_year() -> int:
    # The world's sale was 30 days ago: its year has both owners' parts.
    return (timezone.localdate() - datetime.timedelta(days=30)).year


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["buyer", "former_owner"])
def test_each_side_of_the_sale_sees_only_their_own_part(world, as_, who):
    client = as_(who)
    lot = world.lots["sold"]
    year = _sale_year()
    page = client.get(reverse("my_yearly_summary", args=[lot.pk]), {"year": year})
    assert page.status_code == 200
    summary = page.context["summary"]
    (era,) = summary.eras
    sale = timezone.localdate() - datetime.timedelta(days=30)
    if who == "buyer":
        assert era.start == max(sale, datetime.date(year, 1, 1))
    else:
        assert era.end == sale - datetime.timedelta(days=1)
    body = page.content.decode()
    assert 'data-testid="era-sold"' not in body and "Account " not in body
    pdf = client.get(reverse("my_yearly_summary_pdf", args=[lot.pk]), {"year": year})
    assert pdf.status_code == 200 and pdf["Content-Type"] == "application/pdf"


@pytest.mark.scenario(FUNCTION, persona="sole_owner")
def test_another_homes_owner_gets_not_found(world, as_):
    client = as_("sole_owner")
    lot = world.lots["sold"]
    for name in ("my_yearly_summary", "my_yearly_summary_pdf"):
        assert client.get(reverse(name, args=[lot.pk])).status_code == 404
    # Nor the board's page.
    assert client.get(reverse("lot_yearly_summary", args=[lot.pk])).status_code == 403


@pytest.mark.scenario(FUNCTION, persona="authorized")
def test_a_household_member_reads_their_own_homes_summary(world, as_):
    lot = world["authorized"].lot or world.lots["joint"]
    page = as_("authorized").get(reverse("my_yearly_summary", args=[lot.pk]))
    assert page.status_code == 200 and not page.context["summary"].board


@pytest.mark.scenario(FUNCTION, persona="tenant")
def test_the_tenant_is_refused(world, as_):
    lot = world["tenant"].lot
    assert as_("tenant").get(reverse("my_yearly_summary", args=[lot.pk])).status_code in (
        403,
        404,
    )


@pytest.mark.scenario(FUNCTION)
@pytest.mark.parametrize("who", ["president", "manager", "auditor"])
def test_the_board_side_reads_the_whole_year_with_the_eras_marked(world, as_, who):
    client = as_(who)
    lot = world.lots["sold"]
    page = client.get(reverse("lot_yearly_summary", args=[lot.pk]), {"year": _sale_year()})
    assert page.status_code == 200
    summary = page.context["summary"]
    assert summary.board and len(summary.eras) >= 2
    body = page.content.decode()
    assert 'data-testid="era-sold"' in body and 'data-testid="era-bought"' in body
    # Board and manager may send the current owners' part; the auditor only reads.
    assert ('data-testid="yearly-summary-send"' in body) == (who != "auditor")
    pdf = client.get(reverse("lot_yearly_summary_pdf", args=[lot.pk]), {"year": _sale_year()})
    assert pdf.status_code == 200
