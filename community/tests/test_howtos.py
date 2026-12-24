"""The how-tos the help assistant guides people with (D-ASSISTANT-HOWTO, owner 2026-12-23: "I
want him to know how to use the portal so he can guide people"): the steps name buttons that are
on the screens, each reaches only the people who may take them, the portal shows them word for
word, and a new page, switch or feature without one is caught. All data is fictional."""

from __future__ import annotations

import ast
import html
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from django.conf import settings
from django.urls import reverse

from accounts.models import User
from community import assistant, assistant_mine, howtos
from community.tests.factories import LotFactory, days_ago, make_member
from community.tests.test_acorn_american import BRITISH
from core import ai, ai_usage, features, navigation, policy
from core.models import ProviderCheck
from ledger.finance_overview import CARDS

ROOT = Path(settings.BASE_DIR)
MAP = yaml.safe_load((ROOT / "regression" / "howto_map.yaml").read_text(encoding="utf-8"))
ALL = howtos.all_howtos()
REASONS = {"nothing_to_do", "guide_only"}


# --- The files -------------------------------------------------------------------------------


def _screen_words() -> str:
    """Everything a screen could say: the templates, the scripts and the strings in the code
    (never comments or docstrings, nor the how-tos themselves)."""

    def plain(text):
        return re.sub(r"\s+", " ", html.unescape(text)).replace("\u2019", "'")

    out = []
    for path in (ROOT / "templates").rglob("*.html"):
        text = re.sub(r"(?s)\{#.*?#\}|\{% comment.*?endcomment %\}", "", path.read_text())
        out.append(plain(text))
    for path in (ROOT / "static" / "js").glob("*.js"):
        out.append(plain(re.sub(r"(?m)^\s*(//|/?\*).*$", "", path.read_text())))
    for app in {c.split(".")[0] for c in settings.INSTALLED_APPS} | {"core"}:
        for path in (ROOT / app).rglob("*.py"):
            if {"tests", "migrations"} & set(path.parts) or path.name == "howtos.py":
                continue
            tree = ast.parse(path.read_text())
            docs = {
                id(node.body[0].value)
                for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
            }
            out += [
                plain(node.value)
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in docs
            ]
    return "\n".join(out)


def test_every_button_a_step_names_is_on_a_screen():
    from payments import hub

    words = _screen_words()
    # Written by the code from its parts.
    words += "\n".join(hub._button(option, None) for option in (hub.MONTHLY, hub.ANNUAL))
    missing = [
        f"{h.title}: {label}"
        for h in ALL
        for label in h.labels
        if label.replace("\u2019", "'") not in words
    ]
    assert missing == [], "The how-to names something no screen says. Put its words right"


def test_every_howto_is_complete():
    keys = [h.key for h in ALL]
    assert len(keys) == len(set(keys)), "two how-tos with the same name"
    known = {f.key for f in features.FEATURES}
    for h in ALL:
        assert h.url, f"{h.title}: no page {h.page}"
        assert not h.feature or h.feature in known, (h.title, h.feature)
        assert set(h.permissions) <= set(policy.PERMISSIONS), (h.title, h.permissions)
        assert howtos.button(h)[0] != "Open the page", f"{h.title}: its page needs a name"
        assert "ol" in dict(howtos.split(h.text)) and len(h.text) < 1500, h.title


def test_the_howtos_are_plain_american_and_name_no_command():
    for h in ALL:
        said = f"{h.title}\n{h.text}\n{h.words}"
        assert not BRITISH.search(said), h.title
        # No script or operating system command (D117), nor how the portal is built.
        assert not re.search(r"\.(sh|py)\b|\b(sudo|docker|ssh|manage\.py|postgres)\b", said, re.I)
        assert "\u2014" not in said and "[[" not in h.text, h.title
        if h.side == "home":  # payment screens never name the supplier
            assert not re.search(r"\bstripe\b", said, re.I), h.title


# --- Nothing new without one -----------------------------------------------------------------


def _menu_pages() -> set[str]:
    rows = [r for _title, items in navigation.SECTIONS for r in items]
    rows += [r for hub in navigation.SECTION_HUBS.values() for r in hub[2]]
    rows += [r for hub in navigation.HUBS.values() for r in hub]
    return {r[1].partition("?")[0] for r in rows} | {c.url_name for c in CARDS}


HOW = "Write a how-to in community/howto_files, or give a reason in regression/howto_map.yaml"


def test_every_menu_page_has_a_howto_or_a_reason():
    covered = {h.page.partition("?")[0] for h in ALL}
    pages = _menu_pages()
    assert pages - covered - set(MAP["pages"]) == set(), HOW
    assert set(MAP["pages"]) - pages == set(), "no longer a menu page: take the line out"
    assert set(MAP["pages"]) & covered == set(), "it has a how-to now: take the line out"


def test_every_switch_has_a_howto_or_a_reason():
    covered = {h.feature for h in ALL}
    for h in ALL:
        name = h.page.partition("?")[0]
        covered |= {features.BY_URL.get(name)} | set(features.ANY_OF.get(name, ()))
    switches = {f.key for f in features.FEATURES}
    assert switches - covered - set(MAP["switches"]) == set(), HOW
    assert set(MAP["switches"]) - switches == set(), "no longer a switch: take the line out"


def _version(text) -> tuple[int, ...]:
    text = str(text)
    if not re.fullmatch(r"\d+(\.\d+){1,2}", text):
        return ()  # the milestones before 0.1 ("M5")
    return tuple(int(n) for n in f"{text}.0".split(".")[:3])


def _unmapped(catalogue: dict[str, list[dict]], mapped: dict, exempt: set[str]) -> list[str]:
    """The catalogue's new features (``file@version``) nobody has said how to guide through."""
    start = _version(MAP["from"])
    new = {
        f"{name}@{entry['since']}"
        for name, entries in catalogue.items()
        for entry in entries or []
        if name not in exempt and _version(entry.get("since", "")) >= start
    }
    return sorted(new - set(mapped))


def test_every_new_feature_has_howtos_or_a_reason():
    folder = ROOT / "regression" / "catalogue"
    catalogue = {p.name: yaml.safe_load(p.read_text()) for p in sorted(folder.glob("*.yaml"))}
    people = yaml.safe_load((ROOT / "regression/scenarios/catalogue_map.yaml").read_text())
    exempt = set(people["not_persona"])
    assert _unmapped(catalogue, MAP["features"], exempt) == [], (
        "New in the catalogue: under features in regression/howto_map.yaml, list the titles of "
        "the how-tos (community/howto_files) that guide people through it, or a reason"
    )
    titles = {h.title for h in ALL}
    for name, value in MAP["features"].items():
        assert name.partition("@")[0] in catalogue, f"{name}: no such catalogue file"
        assert value in REASONS if isinstance(value, str) else value and set(value) <= titles, name


def test_a_new_feature_nobody_mapped_is_caught():
    new = {
        "old.yaml": [{"since": "0.150"}, {"since": "M5"}],
        "new.yaml": [{"since": "0.150"}, {"since": "9.1.0"}],
        "tool.yaml": [{"since": "9.1.0"}],
    }
    assert _unmapped(new, {}, {"tool.yaml"}) == ["new.yaml@9.1.0"]
    assert _unmapped(new, {"new.yaml@9.1.0": "nothing_to_do"}, {"tool.yaml"}) == []


# --- Who gets which --------------------------------------------------------------------------

BOARD_ONLY = (
    "Decide something by written consent",
    "Write a Board letter to a person or company",
    "Place signatures on a PDF",
    "Set up a volunteer activity with turns or shifts",
    "Set the reserve target and move money to the reserve",
    "Send letters through PostGrid",
)


def _switch_all_on():
    from core.models import FeatureSetting

    for f in features.FEATURES:
        FeatureSetting.objects.update_or_create(key=f.key, defaults={"enabled": True})


def _titles(user, *, board_view):
    return {howtos.get(k).title for k in howtos.keys_for(user, board_view=board_view)}


@pytest.fixture
def switched_on(db):
    _switch_all_on()


@pytest.fixture
def community(db):
    return SimpleNamespace(
        board=make_member(board=True, lots=[LotFactory(street_address="1 Hillcrest Way")]),
        owner_a=make_member(lots=[LotFactory(street_address="9 Hillcrest Way")]),
        manager=make_member(roles=[policy.MANAGER]),
    )


def test_an_owner_gets_the_homes_howtos_and_none_of_the_boards(switched_on, community):
    # Even if the board view were asked for: each how-to has its own permission.
    mine = _titles(community.owner_a, board_view=False)
    assert {"Make a one-time payment", "Volunteer for a turn or a shift"} <= mine
    forced = _titles(community.owner_a, board_view=True)
    server = {h.title for h in ALL if "System administration" in h.text}
    assert not forced & (set(BOARD_ONLY) | server)
    for h in ALL:
        if h.title in forced:
            assert any(policy.can(community.owner_a, p) for p in h.permissions)


def test_the_board_gets_the_boards_in_board_mode_only(switched_on, community):
    assert set(BOARD_ONLY) <= _titles(community.board, board_view=True)
    assert not set(BOARD_ONLY) & _titles(community.board, board_view=False)


def test_every_role_gets_only_what_it_may_do(switched_on, community):
    manager = _titles(community.manager, board_view=True)
    assert "Enter an invoice" in manager
    assert "Sign or object to a written consent" not in manager  # the manager never decides
    reviewer = _titles(make_member(roles=[policy.ARC_REVIEWER]), board_view=True)
    assert "Review and decide a home change request" in reviewer
    assert "Approve an invoice" not in reviewer
    auditor = _titles(make_member(roles=[policy.AUDITOR]), board_view=True)
    assert "See the financial statements" in auditor and "Enter an invoice" not in auditor
    sysadmin = _titles(make_member(roles=[policy.SYSADMIN]), board_view=True)
    assert "Install a portal update" in sysadmin and "Approve an invoice" not in sysadmin


@pytest.mark.parametrize("who", ["owner_a", "board", "manager", "arc", "sysadmin"])
def test_the_button_opens_for_everyone_who_gets_the_howto(switched_on, community, client, who):
    roles = {"arc": policy.ARC_REVIEWER, "sysadmin": policy.SYSADMIN}
    user = make_member(roles=[roles[who]]) if who in roles else getattr(community, who)
    client.force_login(user)
    pages = {howtos.get(k).url: howtos.get(k).title for k in howtos.keys_for(user, board_view=True)}
    refused = {
        title: status
        for url, title in pages.items()
        if (status := client.get(url).status_code) not in (200, 302)
    }
    assert pages and refused == {}


def test_a_committee_member_gets_the_tasks_a_committee_takes(switched_on, community, client):
    from governance.models import Committee, CommitteeMembership

    committee = Committee.objects.create(name="Grounds (fictional)", created_by=community.board)
    CommitteeMembership.objects.create(
        committee=committee,
        person=community.owner_a.person,
        start_date=days_ago(5),
        appointed_by=community.board,
    )
    member = User.objects.get(pk=community.owner_a.pk)
    mine = _titles(member, board_view=False)
    assert {
        "Get paid back for something you bought",
        "Run volunteer shifts and record who came",
        "Record an inspection",
    } <= mine
    assert not mine & (set(BOARD_ONLY) - {"Set up a volunteer activity with turns or shifts"})
    client.force_login(member)
    for key in howtos.keys_for(member, board_view=False):
        assert client.get(howtos.get(key).url).status_code in (200, 302), key


def test_only_people_who_can_take_it_get_a_step(switched_on, community):
    manager = _titles(community.manager, board_view=True)
    assert not {"Choose email or paper mail", "Respond to a violation notice"} & manager


def test_an_election_alone_keeps_the_voting_howto(switched_on, community):
    from core.models import FeatureSetting

    FeatureSetting.objects.filter(key__in=["votes", "surveys"]).update(enabled=False)
    mine = _titles(community.owner_a, board_view=False)
    assert {"Vote in an owners' vote or a board election", "Name a proxy to vote for you"} <= mine


def test_a_switched_off_feature_has_no_howto(switched_on, community):
    from core.models import FeatureSetting

    title = "Decide something by written consent"
    howto = next(h for h in ALL if h.title == title)
    key = howto.feature or features.BY_URL[howto.page]
    FeatureSetting.objects.filter(key=key).update(enabled=False)
    assert title not in _titles(community.board, board_view=True)


# --- Finding the right one -------------------------------------------------------------------

QUESTIONS = yaml.safe_load(
    (ROOT / "regression" / "assistant" / "questions.yaml").read_text(encoding="utf-8")
)
ASKED = [
    (e["ask"], e["expect"].removeprefix("How to: "))
    for e in QUESTIONS
    if str(e["expect"]).startswith("How to: ")
]


@pytest.mark.django_db
@pytest.mark.parametrize("question, title", ASKED)
def test_a_question_finds_its_howto(question, title):
    assert len(ASKED) >= 20
    found = [p.howto.title for p in assistant.find_howtos(question, [h.key for h in ALL])]
    assert title in found and len(found) <= howtos.MAX_SENT


@pytest.mark.django_db
def test_a_question_about_the_rules_brings_at_most_one():
    everything = [h.key for h in ALL]
    for question in ("Can I have chickens?", "What is the fence height limit?", "what's up"):
        assert len(assistant.find_howtos(question, everything)) <= howtos.MAX_OTHER
    assert assistant.find_howtos("Can I have chickens?", everything) == []


@pytest.mark.parametrize(
    "question, how",
    [
        ("I'd like to pay my dues", True),
        ("I\u2019d like to pay my dues", True),
        ("I need to add my spouse", True),
        ("Do I need to get approval for a fence?", False),
        ("When do I need to pay my dues?", False),
    ],
)
def test_what_counts_as_asking_how(question, how):
    assert howtos.asks_how(question) is how


def test_page_names_are_not_taken_for_a_persons(monkeypatch):
    monkeypatch.setattr(assistant, "_library_words_cached", lambda: {"how", "change"})
    asked = "How do I change the Branding for Quillfeather?"
    assert assistant.scrub_unknown_names(asked) == "How do I change the Branding for [removed]?"


@pytest.mark.django_db
def test_step_numbers_never_vouch_for_a_figure():
    howto = next(h for h in ALL if h.title == "Set up, change or stop auto-pay")
    passage = assistant.find_howtos("How do I set up auto-pay?", [howto.key])[0]
    line = "Auto-pay on My account pays the regular assessment 3 days late."
    assert not assistant.supported(line, [passage])


# --- The answer ------------------------------------------------------------------------------


@pytest.fixture
def helper(settings, switched_on, community, monkeypatch):
    settings.GEMINI_API_KEY = "test-key"
    settings.SESSION_ENGINE = "django.contrib.sessions.backends.db"
    ProviderCheck.objects.update_or_create(provider="gemini", defaults={"ok": True, "code": "ok"})
    monkeypatch.setattr(ai_usage, "usable", lambda: True)
    monkeypatch.setattr(assistant, "limits", lambda: {"day": 0, "month": 0})
    monkeypatch.setattr(assistant_mine, "board_side", lambda user, request: False)
    return community


def _says(monkeypatch, title, summary, **extra):
    """The AI rests its summary on the how-to with this title, if it was sent."""
    sent = []

    def answer(question, passages, pages, **_kw):
        sent.extend(passages)
        ids = [p["id"] for p in passages if p["label"] == f"How to: {title}"]
        return {
            "found": bool(ids),
            "summary": summary,
            "passages": ids,
            "next_step": "none",
            "intent": "none",
            **extra,
        }

    monkeypatch.setattr(ai, "answer_question", answer)
    return sent


def _board_view(monkeypatch):
    monkeypatch.setattr(assistant_mine, "board_side", lambda user, request: True)


def test_the_answer_shows_the_steps_word_for_word_with_a_button(helper, monkeypatch, client):
    _board_view(monkeypatch)
    title = "Decide something by written consent"
    sent = _says(monkeypatch, title, "Open Board agenda and open the item, then draft a motion.")
    client.force_login(helper.board)
    page = client.post(reverse("assistant"), {"question": "How do I do a written consent?"})
    text = html.unescape(page.content.decode())
    howto = next(h for h in ALL if h.title == title)
    assert sent[0]["label"].startswith("How to: ")  # first, since it asks how
    assert 'data-testid="assistant-steps"' in text
    text = text.replace("<strong>", "").replace("</strong>", "")  # button names are in bold
    for kind, lines in howtos.split(howto.text):
        for line in lines:
            assert (f"<li>{line}</li>" if kind == "ol" else line) in text
    assert f'href="{howto.url}"' in text and "Open Board agenda" in text
    assert "In Board Mode" in text


def test_button_names_are_bold_and_the_rest_is_escaped():
    line = howtos.marked("Choose [[Save & <b>go</b>]] <script>")
    assert line == "Choose <strong>Save &amp; &lt;b&gt;go&lt;/b&gt;</strong> &lt;script&gt;"


def test_steps_show_even_when_the_line_above_them_does_not_hold_up(helper, monkeypatch):
    _says(monkeypatch, "Make a one-time payment", "Send 99 gold coins by pigeon.")
    answer = assistant.ask("How do I make a payment?", actor=helper.owner_a)
    assert answer.outcome == "answered" and answer.steps[0].title == "Make a one-time payment"
    assert answer.summary == "Here's how: Make a one-time payment."
    assert "pigeon" not in answer.summary and answer.next_step is None


def test_their_own_records_fold_under_the_steps(helper, monkeypatch):
    _says(
        monkeypatch,
        "Set up, change or stop auto-pay",
        "Open My account and choose the auto-pay button.",
        intent="balance",
    )
    answer = assistant.ask("How do I set up automatic payments?", actor=helper.owner_a)
    assert answer.steps and answer.mine is None
    assert answer.follow is not None and answer.follow_label


def test_an_owner_is_never_sent_a_board_howto(helper, monkeypatch):
    for question, _title in ASKED:
        sent = _says(monkeypatch, "none", "")
        assistant.ask(question, actor=helper.owner_a)
        labels = {p["label"].removeprefix("How to: ") for p in sent}
        assert not labels & {h.title for h in ALL if h.side == "board"}, question


def test_a_board_member_in_the_homeowner_view_is_told_to_switch(helper, monkeypatch, client):
    _says(monkeypatch, "none", "")
    question = "How do I send letters through PostGrid?"
    client.force_login(helper.board)
    page = client.post(reverse("assistant"), {"question": question})
    assert b'data-testid="assistant-board-mode"' in page.content
    # Said even when the AI took it for a question about their own records, and no gap to fill.
    from community.models import AssistantQuestion

    _says(monkeypatch, "none", "", intent="arc_queue")
    assert assistant.ask(question, actor=helper.board).board_mode == "Board Mode"
    assert set(AssistantQuestion.objects.values_list("outcome", flat=True)) == {"answered"}
    # Never to an owner: it would only say there is something they can't open.
    assert not assistant.ask(question, actor=helper.owner_a).board_mode


def test_can_i_still_gets_not_my_call_with_an_owners_howto(helper, monkeypatch):
    title = "Start a home change request (ARC)"
    summary = "You need approval first: open Home change requests (ARC) and start a request."
    _says(monkeypatch, title, summary)
    answer = assistant.ask("Can I put in a fence?", actor=helper.owner_a)
    assert answer.steps and answer.lead


def test_the_steps_go_with_a_question_sent_to_the_board(helper):
    from community.assistant_views import _answer_text

    howto = next(h for h in ALL if h.title == "Make a one-time payment")
    passage = assistant.find_howtos("How do I make a one-time payment?", [howto.key])[0]
    answer = assistant.Answer(
        "answered", summary="x", steps=[assistant._steps(passage, helper.owner_a)]
    )
    assert howto.text.splitlines()[0] in _answer_text(answer)


def test_the_ai_is_told_what_a_howto_is():
    assert "(How to: ...)" in ai.ASSISTANT_SYSTEM and "never list them" in ai.ASSISTANT_SYSTEM
