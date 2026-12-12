"""Illustrated guides in Help (owner 2026-12-12: "Portal Help, by role, printable"; the
manual is updated after every release).

Each role reads only its own guide (the board reads every guide); pictures are streamed only
after that check; the guides' words are escaped; every picture a guide shows is in the
walkthrough's capture list and was taken on this release (`run.py guide-pictures`)."""

from __future__ import annotations

import datetime
import json
import re
from pathlib import Path
from unittest import mock

import pytest
import yaml
from django.conf import settings
from django.urls import reverse

from community import guides, services
from community.models import Account, Person, Role
from community.tests.factories import LotFactory, make_member
from core import policy
from core.policy import SYSTEM

ROOT = Path(settings.BASE_DIR)
SPEC = ROOT / "regression" / "guide_shots.yaml"


def _spec() -> dict[str, dict]:
    return {s["name"]: s for s in yaml.safe_load(SPEC.read_text(encoding="utf-8"))["pictures"]}


# --- The guides themselves (no database) -----------------------------------------------------


def test_every_guide_has_its_permission_and_words():
    found = guides.all_guides()
    assert {g.slug for g in found} == set(guides.SLUGS)
    for g in found:
        assert g.action in policy.PERMISSIONS, g.slug
        assert g.title and g.summary, g.slug
        assert len(g.chapters) >= 2, g.slug
        assert g.pictures, f"guide {g.slug} has no pictures"


def test_every_picture_is_taken_by_the_walkthrough_and_none_is_left_over():
    spec = _spec()
    shown = {p: g.slug for g in guides.all_guides() for p in g.pictures}
    assert sorted(set(shown) - set(spec)) == [], "add these pictures to regression/guide_shots.yaml"
    assert sorted(set(spec) - set(shown)) == [], "no guide shows these pictures: remove them"
    for name, slug in shown.items():
        assert spec[name]["guide"] == slug, name
        assert spec[name]["role"], name
        assert spec[name]["path"].startswith("/"), name
    # A picture is shown once: its name is its place in the guide.
    every = [p for g in guides.all_guides() for p in g.pictures]
    assert len(every) == len(set(every))


REFRESH_DAYS = 7


def _newest_release_date():
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    found = re.search(r"^## \d+\.\d+\.\d+ \u2014 (\d{4}-\d{2}-\d{2})", text, re.M)
    assert found, "CHANGELOG.md has no dated release section"
    return datetime.date.fromisoformat(found.group(1))


def test_the_pictures_are_at_most_a_week_older_than_the_newest_release():
    """The weekly picture refresh (owner 2026-12-12: once a week, picking up every change since,
    not every release): the first release more than a week after the pictures were taken runs
    `python3 regression/run.py guide-pictures` and commits the result, or this fails. Releases in
    between keep the pictures; the walkthrough still checks the guides' words on every release."""
    data = json.loads(guides.MANIFEST.read_text(encoding="utf-8"))
    taken = datetime.date.fromisoformat(data["taken"])
    newest = _newest_release_date()
    assert (newest - taken).days <= REFRESH_DAYS, (
        f"The guides' pictures were taken on {taken}, more than {REFRESH_DAYS} days before the "
        f"release of {newest}: run `python3 regression/run.py guide-pictures` and commit "
        "community/guide_files/pictures/"
    )


def test_the_picture_files_match_the_manifest():
    data = json.loads(guides.MANIFEST.read_text(encoding="utf-8"))
    spec = _spec()
    assert set(data["pictures"]) == set(spec)
    for name, entry in data["pictures"].items():
        assert entry["guide"] == spec[name]["guide"]
        assert (guides.PICTURES / entry["guide"] / f"{name}.png").is_file(), name
    on_disk = {p.stem for p in guides.PICTURES.glob("*/*.png")}
    assert on_disk == set(spec), "pictures on disk that no guide shows"


def test_the_words_are_escaped_and_labels_marked():
    g = guides._parse(
        "owners",
        "title: T\nsummary: S\n---\n## One <b>\n### Pay <script>\n"
        "1. Open [[My account]] & **pay**.\n"
        "> Tip: <i>x</i>\n![Cap <x>](owners-pay)\n[bad](javascript:alert(1))\n",
    )
    html = guides.render(g, lambda name: f"/p/{name}.png")
    assert "<script>" not in html and "<b>" not in html and "<i>" not in html
    assert '<strong class="ui-label">My account</strong>' in html
    assert "&amp;" in html and "<strong>pay</strong>" in html
    assert "javascript:" not in html.replace("[bad](javascript:alert(1))", "")
    assert 'href="javascript' not in html
    assert g.chapters[0].tasks[0].labels == ("My account",)
    assert g.chapters[0].tasks[0].pictures == ("owners-pay",)
    # The contents' anchors are the headings' ids.
    assert f'id="{g.chapters[0].anchor}"' in html
    assert f'id="{g.chapters[0].tasks[0].anchor}"' in html


def test_a_picture_name_never_reaches_the_file_system():
    for name in ("../secret", "a/b", "", "..", "x.png", "A"):
        assert guides.picture("owners", name) is None
    # A real picture of another guide is not served under this guide's address.
    data = guides.manifest()["pictures"]
    board = next(n for n, e in data.items() if e["guide"] == "board")
    assert guides.picture("owners", board) is None
    assert guides.picture("board", board) is not None


# --- Who reads which guide ---------------------------------------------------------------------


def _contact(lot, kind):
    user = make_member()
    person = Person.objects.unscoped("t").get(user=user)
    account = Account.objects.unscoped("t").get(lot=lot, closed_on__isnull=True)
    services.add_account_contact(account, person=person, kind=kind, actor=SYSTEM)
    return user


@pytest.fixture
def people():
    lot = LotFactory(street_address="1 Alpha Way")
    other = LotFactory(street_address="2 Bravo Way")
    with mock.patch("community.tasks.notify_board.defer"):
        return {
            "owner": make_member(lots=[lot]),
            "board": make_member(board=True, lots=[other]),
            "tenant": _contact(lot, "tenant"),
            "view_only": _contact(lot, "view_only"),
            "manager": make_member(roles=[Role.MANAGER]),
            "arc_reviewer": make_member(roles=[Role.ARC_REVIEWER]),
            "auditor": make_member(roles=[Role.AUDITOR]),
            "sysadmin": make_member(roles=[Role.SYSADMIN]),
        }


EXPECTED = {
    "owner": {"owners"},
    "tenant": {"owners"},
    "view_only": {"owners"},
    "board": set(guides.SLUGS),
    "manager": {"owners", "manager"},
    "arc_reviewer": {"arc"},
    "auditor": {"auditor"},
    "sysadmin": {"sysadmin"},
}


@pytest.mark.django_db
@pytest.mark.parametrize("who", sorted(EXPECTED))
def test_each_role_reads_only_its_own_guides(client, people, who):
    client.force_login(people[who])
    mine = EXPECTED[who]
    for slug in guides.SLUGS:
        response = client.get(reverse("guide", args=[slug]))
        if slug in mine:
            assert response.status_code == 200, (who, slug)
            assert b"Print or save as PDF" in response.content
            assert b"demo community" in response.content
        else:
            assert response.status_code == 403, (who, slug, response.status_code)
        g = guides.get(slug)
        name = g.pictures[0]
        pic = client.get(reverse("guide_picture", args=[slug, name]))
        if slug in mine:
            assert pic.status_code == 200 and pic["Content-Type"] == "image/png", (who, slug)
            assert "private" in pic["Cache-Control"]
            assert b"".join(pic.streaming_content).startswith(b"\x89PNG")
        else:
            assert pic.status_code == 403, (who, slug)
    # Help's tile and the guides list name only the person's own guides.
    help_page = client.get(reverse("help")).content.decode()
    assert 'data-testid="help-tile-guides"' in help_page
    # The guides list opens as a page for everyone, even with one guide, and each
    # guide's breadcrumb leads to it (0.100.0 readiness PAGE-2288/2232: a forward
    # read as a broken page, and an owner never reached the list).
    listing = client.get(reverse("guides"))
    assert listing.status_code == 200
    body = listing.content.decode()
    for slug in guides.SLUGS:
        assert (reverse("guide", args=[slug]) in body) == (slug in mine), (who, slug)
    first = client.get(reverse("guide", args=[next(iter(mine))])).content.decode()
    assert f'<a href="{reverse("guides")}">Guides</a>' in first


@pytest.mark.django_db
def test_someone_with_no_role_reads_no_guide(client, people):
    stranger = make_member()
    client.force_login(stranger)
    assert client.get(reverse("guide", args=["owners"])).status_code == 403
    assert client.get(reverse("guides")).status_code == 403


@pytest.mark.django_db
def test_an_unknown_guide_or_picture_is_not_found(client, people):
    client.force_login(people["board"])
    assert client.get(reverse("guide", args=["nobody"])).status_code == 404
    assert (
        client.get(reverse("guide_picture", args=["owners", "no-such-picture"])).status_code == 404
    )


@pytest.mark.django_db
def test_anonymous_visitors_are_sent_to_sign_in(client):
    for url in (
        reverse("guides"),
        reverse("guide", args=["owners"]),
        reverse("guide_picture", args=["owners", guides.get("owners").pictures[0]]),
    ):
        response = client.get(url)
        assert response.status_code == 302
        assert response["Location"].startswith(reverse("account_login"))


@pytest.mark.django_db
def test_the_guides_close_with_help(client):
    """0.100.0 review SEC-001: switching Help off closes the guides too."""
    from community.tests.factories import LotFactory, make_member
    from core.models import FeatureSetting

    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    FeatureSetting.objects.update_or_create(key="owner_help", defaults={"enabled": False})
    assert client.get(reverse("guides")).status_code == 404
    assert client.get(reverse("guide", args=["owners"])).status_code == 404


def test_the_word_check_needs_no_database(monkeypatch):
    """0.100.0 review BUG-001: run.py's own process has no DATABASE_URL."""
    import importlib
    import sys

    sys.path.insert(0, str(Path(settings.BASE_DIR) / "regression"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    mod = importlib.import_module("guide_pictures")
    assert mod.guides().all_guides()


def test_a_task_without_its_own_picture_may_find_its_words_on_any_page_of_the_guide(monkeypatch):
    """0.101.0 walk: the board guide's "Board Mode and Homeowner Mode" has no picture of its
    own; "Switch to Homeowner Mode" shows on board work pages (Inbox), not always on the
    chapter's dashboard. A word on no pictured page still fails."""
    import importlib
    import sys

    sys.path.insert(0, str(Path(settings.BASE_DIR) / "regression"))
    mod = importlib.import_module("guide_pictures")
    board = next(g for g in mod.guides().all_guides() if g.slug == "board")
    chapter = next(
        c
        for c in board.chapters
        if any(t.title == "Board Mode and Homeowner Mode" for t in c.tasks)
    )
    task = next(t for t in chapter.tasks if t.title == "Board Mode and Homeowner Mode")
    assert not task.pictures and "Switch to Homeowner Mode" in task.labels
    others = [p for p in board.pictures if p not in {q for t in chapter.tasks for q in t.pictures}]
    found = {p: {"ok": True, "text": "nothing", "items": []} for p in board.pictures}
    name = f"guide board: {chapter.title} / {task.title} matches the portal"

    def status():
        return next(st for check, st, _ in mod.word_checks(found) if check == name)

    assert status() == "fail"
    found[others[0]]["text"] = "Board Mode Switch to Homeowner Mode"
    assert status() == "pass"
