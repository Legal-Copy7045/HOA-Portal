import pytest
from django.urls import reverse

from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db
OUT = "/tmp/claude-0/-home-user/1a281da5-ed34-53ae-9d85-247bbfb3c14a/scratchpad/modepill-{}.html"


def test_render(client, monkeypatch):
    from core import my_items

    real = my_items.side_stats if hasattr(my_items, "side_stats") else None
    board = make_member(board=True, lots=[LotFactory()])
    client.force_login(board)
    for mode in ("board", "home"):
        client.post(reverse("ui_mode"), {"mode": mode, "next": "/"})
        html = client.get(reverse("my_items")).content.decode()
        open(OUT.format(mode), "w").write(html)
    assert real is None or real
