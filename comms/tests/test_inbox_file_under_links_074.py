"""0.74.0 (owner 2026-12-04): after "Find items" or a new tag in "File the
selected…", the list is shown from the file-under address. Its tab, filter,
order and page links and its search box must go to the Inbox, never to the
file-under address (that gave the owner a 405 on ``?view=held``). A GET on
the file-under address (an old link or Back) goes to the Inbox with the same
tab and filters; someone without the Inbox still cannot see it. Fictional
data only.
"""

from __future__ import annotations

import re

import pytest
from django.urls import reverse

from comms.tests.test_inbox_filing_073 import inbox_on, mail, w  # noqa: F401

pytestmark = pytest.mark.django_db


def test_list_shown_after_find_links_only_to_the_inbox(client, w):  # noqa: F811
    a = mail(subject="First")
    client.force_login(w["board"])
    response = client.post(
        reverse("inbox_bulk"),
        {"step": "find", "emails": [str(a.pk)], "find": "Gate", "view": "unsorted"},
    )
    assert response.status_code == 200
    html = response.content.decode()
    inbox = reverse("inbox")
    assert 'href="?' not in html
    assert f'href="{inbox}?view=held#results"' in html
    search = re.search(r'<form method="get"[^>]*role="search"', html).group(0)
    assert f'action="{inbox}"' in search


def test_get_on_file_under_goes_to_the_inbox_with_the_same_tab(client, w):  # noqa: F811
    client.force_login(w["board"])
    response = client.get(reverse("inbox_bulk") + "?tab=held&q=gate&sort=oldest")  # an old link
    assert response.status_code == 302
    assert response["Location"].startswith(reverse("inbox") + "?")
    assert "view=held" in response["Location"] and "q=gate" in response["Location"]
    assert "sort=oldest" in response["Location"]


def test_get_on_file_under_without_the_inbox_is_refused(client, w):  # noqa: F811
    client.force_login(w["owner_a"])
    response = client.get(reverse("inbox_bulk") + "?view=held")
    assert response.status_code in (403, 404)


def test_other_methods_on_file_under_are_not_allowed(client, w):  # noqa: F811
    client.force_login(w["board"])
    assert client.put(reverse("inbox_bulk")).status_code == 405
