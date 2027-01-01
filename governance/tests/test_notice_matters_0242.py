"""A meeting notice's page names its matters by their titles (D-PAGES-0242, WP-005)."""

from __future__ import annotations

import pytest
from django.urls import reverse

from governance import services as gov
from governance.tests.test_second_notice_1225 import _meeting, _removal, w  # noqa: F401

pytestmark = pytest.mark.django_db


def test_the_notice_page_shows_titles_not_keys(client, w):  # noqa: F811
    meeting = _meeting(w)
    vote = _removal(w, meeting)
    comm = gov.draft_notice(meeting, actor=w["board"][0])
    key = f"vote:{vote.pk}"
    assert comm.facts["matters"] == [key]
    client.force_login(w["board"][0])
    page = client.get(reverse("owner_communication", args=[comm.pk])).content.decode()
    facts = page.split('data-testid="notice-facts"', 1)[1].split("</ul>", 1)[0]
    assert vote.title in facts and key not in facts and "[" not in facts


def test_a_matter_that_is_gone_or_unreadable_is_left_out(w):  # noqa: F811
    vote = _removal(w, _meeting(w))
    keys = [f"vote:{vote.pk}", "vote:999999", "election:x", "other:1", None]
    assert gov.named_matters(keys) == [f"Owners' vote: {vote.title}"]
    assert gov.named_matters(None) == []
