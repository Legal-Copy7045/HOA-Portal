"""Paper mail batch page (owner request, 0.90.0): a statement batch's homes
list comes after the way to send it, collapsed, with a filter. Fictional data."""

from __future__ import annotations

import pytest
from django.urls import reverse

from comms import paper_statements
from comms.tests import test_paper_statements as statements_tests

pytestmark = pytest.mark.django_db

w = statements_tests.w  # the paper statements tests' homes


def test_the_homes_list_is_collapsed_after_the_send_choice(w, client):
    statements_tests._rule("statements.paper_frequency", "monthly")
    mailing = paper_statements.prepare(actor=w["board"])
    client.force_login(w["manager"])
    page = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    homes = page.index('data-testid="statement-homes"')
    assert (
        page.index('data-testid="paper-summary"')
        < page.index('data-testid="print-yourself"')
        < homes
    )
    tag = page[page.rindex("<details", 0, homes) : page.index(">", homes)]
    assert " open" not in tag
    assert "in this batch" in page and 'data-list-filter="homes-list"' in page
    assert "Cover list and statements" in page  # the print action is still there
