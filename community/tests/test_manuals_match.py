"""The manuals and the how-tos name today's portal (D-MANUALS-MATCH, 0.210.0): the optional
features and their starting state, the setup guide's steps, the menu, and links that open."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from django.conf import settings

from community import assistant, assistant_score, howtos, setup
from community import help as help_pages
from core import features, navigation

MANUAL = Path(settings.BASE_DIR) / "docs" / "manual"
PAGES = sorted(MANUAL.glob("*.md"))


def _read(name: str) -> str:
    return (MANUAL / name).read_text(encoding="utf-8")


def _menu() -> set[tuple[str, str]]:
    """(menu section, page) as the menu and the sections' overview pages show them."""
    label = {name: words for _t, items in navigation.SECTIONS for words, name, *_ in items}
    places = {(t, words) for t, items in navigation.SECTIONS for words, *_ in items}
    for title, _subtitle, rows in navigation.SECTION_HUBS.values():
        places |= {(title, words) for words, *_ in rows}
    places |= {("Settings", words) for words, *_ in navigation.HUBS["settings_hub"]}
    for title, names in navigation.OWNER_GROUPS:
        places |= {(title, label[n]) for n in names if n in label}
    return places


def _anchor(heading: str) -> str:
    """A heading's link, as GitHub makes it."""
    words = re.sub(r"[^\w\- ]", "", heading.strip().lower().replace("`", ""))
    return words.replace(" ", "-")


def test_the_feature_table_lists_every_optional_feature_and_its_starting_state():
    table = _read("feature-index.md").split("## Optional features", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| ([^|]+?) \| (on|off) \|", table, re.M)
    shown = {name: state == "on" for name, state in rows}
    assert len(shown) == len(rows)
    assert shown == {f.label: f.default for f in features.FEATURES}


def test_the_setup_chapter_follows_the_setup_guide():
    told = re.findall(r"^### Step (\d+)\. (.+)$", _read("sysadmin-setup.md"), re.M)
    assert told == [(str(n), step.title) for n, step in enumerate(setup.STEPS, 1)]


def test_a_how_to_names_the_menu_section_its_page_is_in():
    places = _menu()
    named = [
        (h.title, section, page)
        for h in howtos.all_howtos()
        for line in h.body.splitlines()
        for page, section in re.findall(r"\[\[([^\]]+)\]\] \(under ([^)]+)\)", line)
    ]
    assert len(named) > 100
    assert [n for n in named if (n[1], n[2]) not in places] == []


def test_the_feature_index_names_the_menu_section_a_page_is_in():
    places = _menu()
    sections = {title for title, _page in places if title}
    every = {page for _title, page in places}
    wrong = []
    for line in _read("feature-index.md").splitlines():
        if not line.startswith("| ") or line.count(" | ") < 3:
            continue
        for section, page in re.findall(r"(?:HM|BM) → ([^→|;]+?) → ([^→|;,(]+)", line):
            page = page.strip()
            if section not in sections or (page in every and (section, page) not in places):
                wrong.append((section, page))
    assert wrong == []


def test_links_between_the_manuals_open_a_heading_that_exists():
    anchors = {
        p.name: {_anchor(h) for h in re.findall(r"^#+ (.+)$", p.read_text("utf-8"), re.M)}
        for p in PAGES
    }
    broken = []
    for page in PAGES:
        for name, anchor in re.findall(r"\]\(([\w-]+\.md)?#([^)\s]+)\)", page.read_text("utf-8")):
            if anchor not in anchors.get(name or page.name, set()):
                broken.append((page.name, name, anchor))
        for name in re.findall(r"\]\(([\w-]+\.md)\)", page.read_text("utf-8")):
            if name not in anchors:
                broken.append((page.name, name, ""))
    assert broken == []


def test_an_owners_help_page_never_sends_them_to_my_items(db):
    """My items is the board's and staff's list: an owner's is For you to do."""
    for topic in help_pages.TOPICS:
        assert "My items" not in help_pages.plain_text(topic), topic.slug


@pytest.mark.django_db
def test_a_question_told_as_a_story_still_finds_its_how_to():
    """Most of its words are the story's, so no how-to covers much of it: the nearest is offered,
    and a month or weekday counts for nothing. Another subject still finds nothing."""

    def found(asked_by: str, question: str) -> list[str]:
        return assistant_score.by_search({"as": asked_by, "ask": question, "guides": []})

    assert found("board", "how do I close out December")[:1] == ["Close the month"]
    assert "Cancel or move a board meeting" in found(
        "board", "we need to move the March meeting to a different night, how do I do that"
    )
    assert "Send an ARC request again after changes were requested" in found(
        "owner", "The board asked for more drawings of my deck, how do I send them"
    )
    assert found("owner", "How do I set up my new TV?") == []
    assert found("owner", "How do I get a passport renewed?") == []


@pytest.mark.django_db
def test_the_nearest_how_to_never_goes_before_one_that_fits():
    """The nearest is a guess: only when nothing fits the question, a part of it, or the tasks done
    in the other mode; and site search never lists it, because only the helper says it is one."""
    everything = list(howtos.all_howtos())

    def titles(question: str, among=everything, **how) -> list[str]:
        return [h.title for h in assistant.search_howtos(question, among, **how)]

    story = "My brother visits every summer with his camper, how do I make a one-time payment"
    assert "Make a one-time payment" in titles(story)
    home = [h for h in everything if h.side == "home"]
    approvals = "How do I change how many people have to approve a payment?"
    picked = assistant.closest(approvals, everything, {"howtos": [h.key for h in home]})
    assert [h.title for h in picked][:1] == ["Change who has to approve something"]
    # Without a comma the best match shares one word only: the next one is the nearest.
    told = "The board asked for more drawings of my deck how do I send them"
    assert titles(told) == ["Send an ARC request again after changes were requested"]
    assert titles(told, near=False) == []
    # "Log in" is signing in only when nothing is logged and it isn't the activity log.
    for logging in ("How do I log in a payment", "How do I log in the payment"):
        assert "Record payments received" in titles(logging)
    assert "See everything that happened in the portal" in titles(
        "How do I read the activity log on my phone"
    )
    assert "Add a passkey or change how you sign in" in titles("How do I log in with a passkey?")
    assert titles("an owner can't log in, how do I help")[0] == "Help someone who can't sign in"
    for asked in ("How do I log in?", "How do I log into the portal?", "how do I login"):
        assert "Add a passkey or change how you sign in" in titles(asked), asked
    # A question that doesn't ask how gets no guess: it would cost one of the day's questions.
    said = "My brother sold his truck and moved to a different meeting of his club in Ohio"
    assert titles(said) and not assistant.closest(said, everything, {"howtos": []})
