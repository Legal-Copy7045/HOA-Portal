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
    from accounts.connector import CONNECTION_DAYS
    from governance.models import PacketVariant
    from payments import hub

    words = _screen_words()
    # Written by the code from its parts.
    words += "\n".join(hub._button(option, None) for option in (hub.MONTHLY, hub.ANNUAL))
    words += (
        f"\nBuild {PacketVariant.BOARD.label.lower()}\nBuild {PacketVariant.OWNER.label.lower()}"
    )
    words += "\nRecord my decisions for the board"  # core.workflow.for_board
    words += f"\nRenew for {CONNECTION_DAYS} days"  # accounts/connector.html
    words += "\nDraft the notice"  # governance/meeting/_workspace.html: "a second" once sent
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
def switched_on(db, monkeypatch):
    # Loaded before the patch: ledger.views copies the name when it is first imported, and
    # would otherwise keep the patched one for every later test in this process.
    import ledger.views  # noqa: F401
    from payments import services as payment_services

    _switch_all_on()
    # A key this server may use, so My account shows the payment buttons.
    monkeypatch.setattr(payment_services, "online_payments_enabled", lambda request=None: True)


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


def _searched(question) -> list[str]:
    """The titles the word search looks at, best first."""
    plain = [w for w in assistant.WORD.findall(question.lower()) if w not in assistant.STOP]
    extra = [w for w in assistant.terms(question) if w not in plain]
    keys = [h.key for h in ALL]
    return [f.howto.title for f in howtos.search(plain, keys, extra=extra, limit=5)]


@pytest.mark.django_db
@pytest.mark.parametrize("question, title", ASKED)
def test_a_question_finds_its_howto(question, title):
    assert len(ASKED) >= 20
    assert title in _searched(question)


NEW_VENDOR = "Pay an invoice from a vendor who isn't in the portal yet"
# The owner's own question of 2026-12-23 found nothing: "process", "isn't" and "portal" are in no
# how-to and counted most. The same tasks asked many ways: filler, contractions, typos, slang.
WORDINGS = {
    NEW_VENDOR: [
        "How do I process an invoice from a vendor that isn't in the portal?",
        "How do I process an invoice from a vendor that isn\u2019t in the portal?",
        "how do i proces an invioce from a vender thats not in the portal",
        "hey duncan how do i pay a bill for a company that's new",
        "How do I handle a bill from a company we haven't used before",
        "How do I pay a contractor who isn't set up yet",
        "How can I get a new landscaper paid?",
        "whats the process for paying a new vendor",
        "How do I get the lawn company paid if they're not set up",
        "I need to pay the snow plow guy",
    ],
    "Follow up on overdue balances": [
        "How do I chase somebody who is behind on their dues",
        "what are the steps when an owner hasn't paid",
        "How do I deal with someone who's late on dues?",
    ],
    "Cancel or correct an invoice": [
        "how to void a bill i entered twice",
        "How do I correct a mistake on an invoice",
    ],
    "Raise or change the monthly dues": ["How do I increase the dues next year?"],
    "Decide something by written consent": ["How do I make a decision between meetings?"],
    "Get paid back for something you bought": [
        "how do we reimburse a board member",
        "How do I pay a board member back for stamps?",
    ],
    "Import a bank statement": ["wheres the place to upload a bank statment"],
    "Match and code bank lines": ["How do I reconcile the bank account?"],
    "Bring in a new board member after an election or a resignation": [
        "How do I add someone to the board after an election?",
        "How do I replace a board member who quit?",
    ],
    "Handle the sale of a home from start to finish": [
        "How do I onboard a new owner after a house sale?",
        "How do I give a refund to somebody who sold their house?",
    ],
    "Get a repair done, from the request to the payment": [
        "How do I get a streetlight fixed?",
        "How do I arrange a repair of the entrance sign",
    ],
}


@pytest.mark.django_db
def test_everyday_wordings_find_the_howto():
    missed = []
    for title, asked in WORDINGS.items():
        for question in asked:
            found = _searched(question)
            if title not in found:
                missed.append((question, found))
    assert missed == []


@pytest.mark.django_db
def test_the_owners_question_leads_with_the_whole_job():
    for question in WORDINGS[NEW_VENDOR][:6]:
        assert assistant.search_howtos(question, list(ALL))[0].title == NEW_VENDOR, question


@pytest.mark.django_db
def test_a_question_about_something_else_has_no_good_howto():
    """Nothing is offered as close, and nobody is told to switch to Board Mode, for these."""
    for question in (
        "How do I cook a turkey?",
        "How do I fix my dishwasher?",
        "How do I train my dog?",
        "How can I get rid of moles in my yard?",
        "Where is the nearest pizza place?",
        "How do I change the oil in my car?",
        "How do I book a flight?",
    ):
        assert assistant.search_howtos(question, list(ALL)) == [], question


@pytest.mark.django_db
def test_search_offers_a_few_or_none():
    assert assistant.search_howtos("Can I have chickens?", list(ALL)) == []
    for question in ("What is the fence height limit?", "How do I add a document?"):
        assert len(assistant.search_howtos(question, list(ALL))) <= assistant.MAX_NEAR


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


def _says(monkeypatch, *titles, **extra):
    """The AI picks the guides with these titles from the list it was sent. Returns that list."""
    sent = []

    def answer(question, passages, pages, *, guides=(), **_kw):
        sent.extend(g["title"] for g in guides)
        by_title = {g["title"]: g["id"] for g in guides}
        return {
            "found": False,
            "summary": "",
            "passages": [],
            "guides": [by_title[t] for t in titles if t in by_title],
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
    sent = _says(monkeypatch, title)
    client.force_login(helper.board)
    page = client.post(reverse("assistant"), {"question": "How do I do a written consent?"})
    text = html.unescape(page.content.decode())
    howto = next(h for h in ALL if h.title == title)
    assert title in sent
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


def test_the_ai_never_writes_a_step_or_names_a_guide_of_its_own(helper, monkeypatch):
    title = "Make a one-time payment"
    _says(monkeypatch, title, found=True, summary="Send 99 gold coins by pigeon.")
    answer = assistant.ask("How do I make a payment?", actor=helper.owner_a)
    assert answer.outcome == "answered" and [s.title for s in answer.steps] == [title]
    assert answer.summary == assistant.STEPS_LINE and answer.next_step is None
    # An id that isn't in the list it was sent counts for nothing.
    made_up = ["T999", "P1", 7, None, "Approve an invoice"]
    _says(monkeypatch, guides=made_up)
    assert assistant.ask("Hello, may I pay something?", actor=helper.owner_a).steps == []


def test_their_own_records_fold_under_the_steps(helper, monkeypatch):
    _says(
        monkeypatch,
        "Set up, change or stop autopay",
        intent="balance",
    )
    answer = assistant.ask("How do I set up automatic payments?", actor=helper.owner_a)
    assert answer.steps and answer.mine is None
    assert answer.follow is not None and answer.follow_label


def test_an_owner_is_never_sent_a_board_howto(helper, monkeypatch):
    for question, _title in ASKED:
        sent = _says(monkeypatch)
        assistant.ask(question, actor=helper.owner_a)
        theirs = {h.title for h in ALL if howtos.open_to(h, helper.owner_a)}
        assert sent and set(sent) <= theirs, question
        assert not set(sent) & {"Approve an invoice", "Add a vendor", "Install a portal update"}


def test_a_board_member_in_the_homeowner_view_is_told_to_switch(helper, monkeypatch, client):
    question = "How do I send letters through PostGrid?"
    _says(monkeypatch, "Send letters through PostGrid")
    client.force_login(helper.board)
    page = client.post(reverse("assistant"), {"question": question})
    assert b'data-testid="assistant-board-mode"' in page.content
    # Said even when the AI took it for a question about their own records, and no gap to fill.
    from community.models import AssistantQuestion

    _says(monkeypatch, "Send letters through PostGrid", intent="arc_queue")
    assert assistant.ask(question, actor=helper.board).board_mode == "Board Mode"
    assert set(AssistantQuestion.objects.values_list("outcome", flat=True)) == {"answered"}
    # Never to an owner: it would only say there is something they can't open.
    assert not assistant.ask(question, actor=helper.owner_a).board_mode


def test_the_owners_question_is_answered_in_both_views(helper, monkeypatch, client):
    question = WORDINGS[NEW_VENDOR][0]
    _says(monkeypatch)
    client.force_login(helper.board)
    page = client.post(reverse("assistant"), {"question": question})
    text = html.unescape(page.content.decode())
    assert (
        f"<strong>{NEW_VENDOR}</strong>: you do this in Board Mode." in text
    )  # the search's guess
    _says(monkeypatch, NEW_VENDOR)
    page = client.post(reverse("assistant"), {"question": question})
    assert b'data-testid="assistant-board-mode"' in page.content
    _board_view(monkeypatch)
    sent = _says(monkeypatch, NEW_VENDOR)
    answer = assistant.ask(question, actor=helper.board)
    assert NEW_VENDOR in sent
    assert answer.outcome == "answered" and answer.steps[0].title == NEW_VENDOR


def test_close_howtos_are_offered_when_the_ai_finds_no_answer(helper, monkeypatch, client):
    """The AI's "not covered" no longer hides steps that fit; it still counts as unanswered."""
    from community.models import AssistantQuestion

    _board_view(monkeypatch)
    _says(monkeypatch)
    client.force_login(helper.board)
    page = client.post(reverse("assistant"), {"question": WORDINGS[NEW_VENDOR][0]})
    text = html.unescape(page.content.decode())
    assert 'data-testid="assistant-near"' in text and NEW_VENDOR in text
    assert text.count('data-testid="assistant-near-steps"') <= assistant.MAX_NEAR
    assert AssistantQuestion.objects.get().outcome == "not_found"
    # Nothing close: the plain line, as before. An owner is never offered a board task.
    assert not assistant.ask("How do I cook a turkey?", actor=helper.board).near
    monkeypatch.setattr(assistant_mine, "board_side", lambda user, request: False)
    near = assistant.ask(WORDINGS[NEW_VENDOR][0], actor=helper.owner_a).near
    assert NEW_VENDOR not in [s.title for s in near]


def test_can_i_is_never_answered_with_a_bare_heres_how(helper, monkeypatch):
    title = "Start a home change request (ARC)"
    _says(monkeypatch, title)
    answer = assistant.ask("Can I put in a fence?", actor=helper.owner_a)
    assert answer.steps and answer.summary == assistant.APPROVAL_LINE
    # A "can" that asks no permission isn't told there is no yes or no.
    _says(monkeypatch, "Make a one-time payment")
    answer = assistant.ask("Can I pay my dues online?", actor=helper.owner_a)
    assert answer.summary == assistant.LEAVE_LINE
    answer = assistant.ask("Can you show me how to pay my dues?", actor=helper.owner_a)
    assert answer.summary == assistant.STEPS_LINE
    # With a rule to rest on, the rule leads and the approval is still not the helper's call.
    monkeypatch.setattr(assistant, "supported", lambda *a: True)
    says = "You need approval from the Architectural Review Committee first."
    _says(monkeypatch, title, found=True, passages=["P1"], summary=says)
    answer = assistant.ask("Can I put in a fence?", actor=helper.owner_a)
    assert answer.summary == says and answer.lead and answer.quotes and answer.steps


def test_several_tasks_show_every_guide_in_working_order(helper, monkeypatch, client):
    """Owner 2026-12-23: "how to pay an invoice and how to create a vendor"."""
    _board_view(monkeypatch)
    _says(monkeypatch, "Pay an approved invoice", "Add a vendor")  # the AI's order is wrong
    client.force_login(helper.board)
    page = client.post(
        reverse("assistant"), {"question": "How do I pay an invoice and how do I create a vendor?"}
    )
    text = html.unescape(page.content.decode())
    assert 'data-testid="assistant-in-parts"' in text and "There are 2 tasks to this" in text
    assert text.index("1. Add a vendor") < text.index("2. Pay an approved invoice")
    for title in ("Add a vendor", "Pay an approved invoice"):  # word for word, both of them
        howto = next(h for h in ALL if h.title == title)
        plain = text.replace("<strong>", "").replace("</strong>", "")
        assert all(line in plain for _k, lines in howtos.split(howto.text) for line in lines)
    # A whole job stands in for its own parts.
    _says(monkeypatch, "Add a vendor", NEW_VENDOR)
    answer = assistant.ask("How do I add a vendor and pay the bill?", actor=helper.board)
    assert [s.title for s in answer.steps] == [NEW_VENDOR] and not answer.in_parts


def test_two_ways_to_do_one_thing_are_not_numbered(helper, monkeypatch):
    _says(monkeypatch, "Make a one-time payment", "Set up, change or stop autopay")
    answer = assistant.ask("How do I pay my dues?", actor=helper.owner_a)
    assert len(answer.steps) == 2 and not answer.in_parts


def test_a_whole_job_someone_cannot_do_leaves_the_parts_they_can(helper, monkeypatch):
    _board_view(monkeypatch)
    _says(monkeypatch, "Handle the sale of a home from start to finish")
    answer = assistant.ask("What do I do when a home is sold?", actor=helper.manager)
    assert "Prepare a resale certificate" in [s.title for s in answer.steps]
    assert ("Record a sale to a new owner", "a board member does this") in answer.others


def test_a_guess_about_board_mode_is_not_counted_as_an_answer(helper, monkeypatch):
    from community.models import AssistantQuestion

    _says(monkeypatch)
    # Their own homeowner steps come first in the homeowner view.
    answer = assistant.ask("How do I pay my late fee?", actor=helper.board)
    assert not answer.board_mode
    answer = assistant.ask("How do I approve an invoice?", actor=helper.board)
    assert answer.board_mode == "Board Mode"
    assert set(AssistantQuestion.objects.values_list("outcome", flat=True)) == {"not_found"}


def test_a_failed_ai_call_is_not_an_answer_either(helper, monkeypatch):
    """The word search then guesses the Board Mode steps (#576 SIR-601)."""
    from community.models import AssistantQuestion

    def down(*_a, **_kw):
        raise ai.AIError("down")

    monkeypatch.setattr(ai, "answer_question", down)
    assistant.ask("How do I approve an invoice?", actor=helper.board)
    assert "answered" not in set(AssistantQuestion.objects.values_list("outcome", flat=True))


def test_payment_steps_wait_for_a_key_that_can_take_payments(switched_on, community, monkeypatch):
    """My account hides those buttons without one (#571)."""
    from payments import services as payment_services

    steps = {"Make a one-time payment", "Set up, change or stop autopay"}
    assert steps <= _titles(community.owner_a, board_view=False)
    monkeypatch.setattr(payment_services, "online_payments_enabled", lambda request=None: False)
    without = _titles(community.owner_a, board_view=False)
    # What can still be ended has its own steps, only then.
    assert not steps & without and "Turn off automatic payments" in without
    monkeypatch.undo()


def test_ending_automatic_payments_reads_right_with_online_payments_on(switched_on, community):
    from core.models import FeatureSetting

    FeatureSetting.objects.update_or_create(key="autopay", defaults={"enabled": False})
    assert "Turn off automatic payments" in _titles(community.owner_a, board_view=False)
    (howto,) = [h for h in ALL if h.title == "Turn off automatic payments"]
    assert "Online payments are off" not in howto.text


def test_a_kept_conversation_ends_when_no_payment_can_be_taken(
    switched_on, community, monkeypatch, rf
):
    from community import assistant_views
    from payments import services as payment_services

    assert "Turn off automatic payments" not in _titles(community.owner_a, board_view=False)
    request = rf.get("/")
    request.user, request.session = community.owner_a, {}
    before = assistant_views._access(request)
    monkeypatch.setattr(payment_services, "online_payments_enabled", lambda request=None: False)
    assert assistant_views._access(request) != before


def test_a_kept_conversation_ends_when_board_permissions_change(
    switched_on, community, monkeypatch, rf
):
    from community import assistant_views

    request = rf.get("/")
    request.user, request.session = community.board, {}
    before = assistant_views._access(request)
    assert assistant_views._access(request) == before
    can = policy.can
    monkeypatch.setattr(policy, "can", lambda user, p, *a: p != "invoice.enter" and can(user, p))
    assert assistant_views._access(request) != before  # (#571)


def test_a_name_goes_before_the_library_is_first_built(db):
    """A quick question is kept with no AI call, so nothing else built it (#574)."""
    from community.models import AssistantPassage

    assert not AssistantPassage.objects.exists()
    said = assistant.scrub_unknown_names("What does Zebulon owe on my account in May?")
    assert "Zebulon" not in said and "May" in said and said.startswith("What does")


def test_parts_someone_else_does_are_named_without_their_steps(helper, monkeypatch, client):
    _board_view(monkeypatch)
    _says(monkeypatch, "Enter an invoice", "Approve an invoice")
    client.force_login(helper.manager)
    page = client.post(
        reverse("assistant"), {"question": "How do I enter an invoice and approve it?"}
    )
    text = html.unescape(page.content.decode())
    assert "<strong>Approve an invoice</strong>: a board member does this." in text
    assert "Before you approve" not in text
    # The step between two of theirs is named too, though nobody asked about it.
    _says(monkeypatch, "Enter an invoice", "Pay an approved invoice")
    answer = assistant.ask("How do I enter and pay an invoice?", actor=helper.manager)
    assert ("Approve an invoice", "a board member does this") in answer.others
    # Only that part asked about: said plainly.
    _says(monkeypatch, "Approve an invoice")
    answer = assistant.ask("How do I approve an invoice?", actor=helper.manager)
    assert answer.summary == assistant.OTHERS_LINE and not answer.steps


def test_a_part_done_in_board_mode_is_named_in_the_homeowner_view(helper, monkeypatch):
    _says(monkeypatch, "Make a one-time payment", "Approve an invoice")
    answer = assistant.ask("How do I pay my dues and approve an invoice?", actor=helper.board)
    assert [s.title for s in answer.steps] == ["Make a one-time payment"]
    assert answer.others == [("Approve an invoice", "you do this in Board Mode")]


def test_without_the_ai_the_closest_steps_still_show(helper, monkeypatch, client):
    _board_view(monkeypatch)

    def down(*_a, **_kw):
        raise ai.AIError("down")

    monkeypatch.setattr(ai, "answer_question", down)
    client.force_login(helper.board)
    question = WORDINGS[NEW_VENDOR][0]
    page = client.post(reverse("assistant"), {"question": question})
    assert b'data-testid="assistant-near"' in page.content
    monkeypatch.setattr(ai_usage, "usable", lambda: False)  # not even asked
    answer = assistant.ask(question, actor=helper.board)
    assert answer.near[0].title == NEW_VENDOR
    with pytest.raises(assistant.AssistantError):
        assistant.ask("What is the late fee?", actor=helper.board)


def test_the_steps_go_with_a_question_sent_to_the_board(helper):
    from community.assistant_views import _answer_text

    howto = next(h for h in ALL if h.title == "Make a one-time payment")
    answer = assistant.Answer(
        "answered", summary="x", steps=[assistant._steps(howto, helper.owner_a)]
    )
    assert howto.text.splitlines()[0] in _answer_text(answer)


def test_the_ai_gets_titles_to_pick_from_and_never_a_step(monkeypatch):
    sent = {}
    monkeypatch.setattr(
        ai,
        "_generate_json",
        lambda parts, schema, **kw: sent.update(kw, text=parts[0]["text"]) or {},
    )
    ai.answer_question("How?", [], [], guides=[{"id": "T1", "title": "Add a vendor"}])
    assert "[T1] Add a vendor" in sent["text"] and "Vendors" not in sent["text"]
    assert "never write a step" in sent["system"]
    ai.answer_question("How?", [], [])
    assert "GUIDES" not in sent["text"] + sent["system"]


def test_a_whole_job_names_its_parts():
    known = {h.key for h in ALL}
    assert howtos.jobs()
    for h in ALL:
        assert set(h.covers) <= known - {h.key}, (h.title, h.covers)


@pytest.mark.django_db
def test_the_question_set_names_real_guides_and_the_search_keeps_its_score():
    """community/assistant_questions.json scores the helper (``score_helper``); without the AI, the
    word search must not slip below what it found when the set was written."""
    from community import assistant_score as score

    cases = [c for c in score.cases() if "sections" not in c]
    titles = {h.title for h in ALL}
    for case in cases:
        assert set(case["guides"]) | set(case.get("or") or []) <= titles, case["ask"]
    right = sum(score.found_by_search(case) for case in cases)
    assert len(cases) >= 110 and right >= 97, right
