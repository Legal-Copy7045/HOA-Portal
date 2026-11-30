"""0.52.0: a new install posts "other owner charges" to 4910 Other owner
charges, so it never shares 4900 with the books' "4900 Other income"
category. An install that saved its setup before keeps what it had: nothing
saved is changed."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.urls import reverse

from community.tests.factories import make_member
from ledger import accounting as acc
from ledger.books import funds
from ledger.historic import services as historic
from ledger.models import DEFAULT_GL, AccountingSetup

pytestmark = pytest.mark.django_db

OLD_DEFAULT = DEFAULT_GL.replace("other_charge = 4910", "other_charge = 4900")


def test_a_fresh_setup_uses_4910():
    setup = AccountingSetup.get()
    assert setup.accounts()["other_charge"] == "4910 Other owner charges"
    assert acc.standard_accounts()["other_charge"] == "4910 Other owner charges"
    funds.ensure_default_categories()
    income = historic.chart_accounts()["income"]
    assert "4910 Other owner charges" in income and "4900 Other income" in income
    assert len({a.split()[0] for a in income}) == len(income)  # no number twice


def test_a_fresh_install_saving_the_form_or_a_blank_setup_keeps_4910():
    board = make_member(board=True)
    setup = AccountingSetup.get()
    text = acc.gl_text(setup, dict.fromkeys(acc.GL_LABELS, ""))
    assert "other_charge = 4910 Other owner charges" in text
    acc.save_setup(gl_accounts="", opening_cash_cents=0, opening_cash_on=None, actor=board)
    setup = AccountingSetup.get()
    assert "other_charge = 4910 Other owner charges" in setup.gl_accounts
    assert setup.accounts()["other_charge"] == "4910 Other owner charges"


def test_an_existing_saved_choice_is_unchanged():
    """A row created before 0.52.0 holds the old default text, with 4900."""
    AccountingSetup.objects.create(pk=1, gl_accounts=OLD_DEFAULT)
    assert AccountingSetup.get().accounts()["other_charge"] == "4900 Other owner charges"
    AccountingSetup.objects.filter(pk=1).update(gl_accounts="other_charge = 4800 Our own choice")
    assert AccountingSetup.get().accounts()["other_charge"] == "4800 Our own choice"


@pytest.mark.parametrize("stored", ["", "cash = 1010 Our bank"])
def test_a_setup_saved_before_on_the_standard_keeps_4900(stored):
    """Saved before 0.52.0 with the box left on the standard (no line was
    stored): it has been posting to 4900 and keeps doing so, and a later save
    stores it by name."""
    AccountingSetup.objects.create(pk=1, gl_accounts=stored)
    setup = AccountingSetup.get()
    assert setup.accounts()["other_charge"] == "4900 Other owner charges"
    # The form shows it as differing from the new standard, so saving keeps it.
    row = next(r for g in acc.setup_groups(setup) for r in g["rows"] if r["key"] == "other_charge")
    assert row["value"] == "4900 Other owner charges"
    board = make_member(board=True)
    acc.save_setup(gl_accounts=stored, opening_cash_cents=0, opening_cash_on=None, actor=board)
    setup = AccountingSetup.get()
    assert "other_charge = 4900 Other owner charges" in setup.gl_accounts
    assert setup.accounts()["other_charge"] == "4900 Other owner charges"


def test_the_migration_changes_only_the_default():
    source = (
        Path(acc.__file__).resolve().parent / "migrations" / "0039_other_charge_4910.py"
    ).read_text()
    assert "RunPython" not in source and "RunSQL" not in source
    assert "other_charge = 4910 Other owner charges" in source


def test_the_setup_wizard_links_the_accounts_and_names_4910(client):
    user = make_member(board=True)
    client.force_login(user)
    page = client.get(reverse("setup_step", args=["books"])).content.decode()
    assert "4910 Other owner charges" in page
    assert reverse("accounting") in page


def test_owner_charges_post_to_4910_on_a_fresh_install():
    from ledger.models import EntryKind

    gl = AccountingSetup.get().accounts()
    assert gl.get(EntryKind.OTHER_CHARGE, gl["other_charge"]) == "4910 Other owner charges"
