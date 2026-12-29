"""The board's manuals as the help assistant quotes them (D-ASSISTANT-MANUALS, owner 2026-12-23):
a board member only, only the manuals their role covers, the manual's own words with its name and
section, and never anything about sign-in security, keys, servers or how the portal is built. All
data is fictional."""

from __future__ import annotations

import re
from io import StringIO
from pathlib import Path

import pytest
from django.conf import settings
from django.core.management import CommandError, call_command
from django.urls import reverse

from community import assistant, assistant_mine, assistant_score, howtos, manuals, rules
from community.tests.test_howtos import (  # noqa: F401
    _board_view,
    _says,
    community,
    helper,
    switched_on,
)
from core import ai, ai_usage, policy
from core.models import AIUsage, FeatureSetting

ROOT = Path(settings.BASE_DIR)
ASKED = "Why does a write-off need someone else to approve it?"
SECTION = "Board manual: Approval rules"


def _section(label: str) -> manuals.Section:
    return next(s for s in manuals.all_sections() if s.label == label)


def _everything() -> list[manuals.Passage]:
    return [p for s in manuals.all_sections() for p in manuals.passages(s)]


# --- What may be quoted ----------------------------------------------------------------------


def test_the_four_manuals_are_in_the_image_and_no_other_page_of_docs():
    kept = {
        line[1:]
        for line in (ROOT / ".dockerignore").read_text().splitlines()
        if line.startswith("!docs")
    }
    assert kept == {f"docs/manual/{m}.md" for m in manuals.MANUALS}
    assert {s.manual for s in manuals.all_sections()} == set(manuals.MANUALS)
    assert all(permission in policy.PERMISSIONS for _name, permission in manuals.MANUALS.values())


@pytest.mark.django_db
def test_nothing_about_security_servers_or_the_build_is_quoted():
    """Checked with words of its own, not the filter's."""
    secret = re.compile(
        r"passkey|authenticat|password|backup code|recovery|encrypt|server|\bscripts?\b|docker|"
        r"cloudflare|postgres|\bAPI\b|(?<!arrow )\bkeys?\b|\bSES\b|SMTP|\.env\b|"
        r"github|pull request|migration|decisions\.md|(?-i:\bD-?[A-Z]{3,}-|\bD\d{2,3}\b)|"
        r"`|\*\*|\]\(",
        re.I,
    )
    found = [p for p in _everything() if secret.search(p.text)]
    assert not [(p.label, secret.search(p.text).group(0), p.text[:160]) for p in found]
    shown = "\n".join(s.listed for s in manuals.all_sections())
    assert not secret.search(shown), secret.search(shown)


@pytest.mark.django_db
def test_most_of_the_manuals_can_be_quoted_and_each_quote_shows_whole():
    everything = _everything()
    assert len(everything) > 400
    long = [p for p in everything if len(p.text) > assistant.QUOTE_CHARS]
    assert not [(p.label, p.text[:120]) for p in long]


@pytest.mark.django_db
def test_a_quote_carries_todays_setting_never_the_manuals_example(monkeypatch):
    text = "## Dues\n\nThe grace period is `finance.late_fee_grace_days` (15). It is `made.up` (3)."
    key = "finance.late_fee_grace_days"
    spec = next(iter(rules.REGISTRY.values()))
    monkeypatch.setitem(rules.REGISTRY, key, spec)
    monkeypatch.setattr(rules, "rule", lambda k, *a, **kw: "today's")
    monkeypatch.setattr(rules, "value_display", lambda s, v: f"{v} value")
    whole = "## Dues\n\nThe grace period is `finance.late_fee_grace_days` (15)."
    [passage] = manuals.passages(manuals.parse("finance", whole)[0])
    assert (
        passage.text == f"The grace period is \u201c{spec.shown_label}\u201d (now: today's value)."
    )
    # An internal name that is no setting leaves the passage out.
    assert manuals.passages(manuals.parse("finance", text)[0]) == []


@pytest.mark.django_db
def test_no_quote_gives_the_manuals_default_for_a_setting(monkeypatch):
    """In a table, in brackets on its own or without its marks: always today's value."""
    monkeypatch.setattr(rules, "value_display", lambda spec, v: "TODAY")
    quoted = {p.section_title: "" for p in _everything()}
    for p in _everything():
        quoted[p.section_title] += p.text + "\n"
    assert (
        "Days neighbors are asked to respond within (now: TODAY): 1 to 90."
        in (quoted["Setting it up"])
    )
    decision = quoted["5. Decision"]
    assert "agree as the rule asks for (\u201c" in decision
    everything = "\n".join(quoted.values())
    assert not re.search(r"default (?:\d|wait)|\b[a-z]+\.[a-z]+_[a-z_]+", everything)


@pytest.mark.django_db
def test_a_quote_about_a_switched_off_feature_says_so():
    section = _section("Finance manual: Petty cash")
    FeatureSetting.objects.update_or_create(key="petty_cash", defaults={"enabled": False})
    assert all(p.label.endswith(manuals.OFF) for p in manuals.passages(section))
    FeatureSetting.objects.update_or_create(key="petty_cash", defaults={"enabled": True})
    assert all(p.label == section.label for p in manuals.passages(section))


@pytest.mark.django_db
def test_an_optional_part_that_is_off_marks_that_part_and_not_the_section():
    collections = _section("Finance manual: Collections")
    FeatureSetting.objects.update_or_create(key="collections_legal", defaults={"enabled": False})
    every = manuals.passages(collections)
    marked = [p.text for p in every if p.label.endswith(manuals.OFF)]
    assert len(marked) < len(every) / 2 and every[0].text not in marked
    assert "Liens and legal collection (switched off now)" in " ".join(p.text for p in every)
    # A section of several features is marked whole only when all of them are off.
    votes = _section("Board manual: Votes, elections and surveys")
    keys = ("votes", "elections", "surveys")
    for off in (("elections",), keys):
        for key in keys:
            FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": key not in off})
        marks = [p.label.endswith(manuals.OFF) for p in manuals.passages(votes)]
        assert all(marks) if off == keys else not marks[0]
    reserves = _section("Finance manual: Reserves")
    FeatureSetting.objects.update_or_create(key="reserves", defaults={"enabled": False})
    assert all(p.label.endswith(manuals.OFF) for p in manuals.passages(reserves))
    signatures = _section("Board manual: Signatures")
    FeatureSetting.objects.update_or_create(key="esign", defaults={"enabled": False})
    assert all(p.label.endswith(manuals.OFF) for p in manuals.passages(signatures))
    statements = _section("Finance manual: Bank feeds and statement imports")
    FeatureSetting.objects.update_or_create(key="bank_feeds", defaults={"enabled": False})
    own = [p for p in manuals.passages(statements) if p.text.startswith("Import a statement")]
    assert own and not own[0].label.endswith(manuals.OFF)
    # The manual's own "(off)" is never quoted.
    shown = " ".join(p.text for p in _everything()) + " ".join(
        s.listed for s in manuals.all_sections()
    )
    assert not re.search(r"\((?:feature )?(?:on|off)(?:\)|, )", shown)


@pytest.mark.django_db
def test_a_section_named_otherwise_than_its_feature_is_marked_too():
    for label, key in (
        ("Board manual: Inspections and upkeep", "inspections"),
        ("Finance manual: Anomaly checks", "anomaly_checks"),
        (
            'Finance manual: Historic data and "start the books where the history ends"',
            "historic_import",
        ),
        ("Finance manual: Month and year close", "books"),
        ("Finance manual: Contracts and their totals", "contracts"),
        ("Finance manual: Work orders, quotes and estimates (no purchase orders)", "work_orders"),
        ("Board manual: Choosing the print-and-mail service", "print_mail_service"),
    ):
        section = _section(label)
        for on in (False, True):
            FeatureSetting.objects.update_or_create(key=key, defaults={"enabled": on})
            quoted = manuals.passages(section)
            assert quoted and all(p.label.endswith(manuals.OFF) != on for p in quoted), (label, on)
    # "(feature on)" is enough only right after the feature's own name.
    for name in manuals.MANUALS:
        text = (manuals.HERE / f"{name}.md").read_text(encoding="utf-8")
        for before in re.findall(r"([^\n]*?)\(feature o(?:n|ff)\b", text):
            named = re.search(r"\*\*([^*]+)\*\* $", before)
            assert named and manuals._known(named.group(1)), (name, before[-80:])


@pytest.mark.django_db
def test_no_quote_is_cut_inside_brackets_or_quotation_marks():
    cut = [
        p.text[:160]
        for p in _everything()
        if p.text.count("(") != p.text.count(")") or p.text.count('"') % 2
    ]
    assert not cut, cut


def test_a_rule_the_board_can_change_has_no_number_of_its_own_beside_it():
    """0.180.0 review: "Two board members (... now: 3)" contradicts itself."""
    text = (manuals.HERE / "arc.md").read_text(encoding="utf-8")
    count = (
        r"\b(?:one|two|three|second)\b[^.;(]{0,90}"
        r"\([^()`]*`arc\.(?:(?:appeal_)?approvals|return_votes)_required`"
    )
    assert not re.search(count, text, re.I)
    assert "two ARC reviewers agree" not in text


def test_nothing_the_portal_runs_needs_the_yaml_reader():
    """The image installs requirements/base.txt only, and PyYAML is in dev.txt: ``score_helper``
    could not start on the test site (0.180.0 review)."""
    assert not re.search(r"(?im)^pyyaml", (ROOT / "requirements/base.txt").read_text())
    skip = {"regression", "tests", ".github", ".venv", "scripts", "infra", "node_modules"}
    found = [
        str(path.relative_to(ROOT))
        for app in ROOT.iterdir()
        if app.is_dir() and app.name not in skip and not app.name.startswith(".")
        for path in app.rglob("*.py")
        if "tests" not in path.parts
        and re.search(r"(?m)^\s*(?:import|from) yaml\b", path.read_text(encoding="utf-8"))
    ]
    # A developer's tool, run on a checkout and read by the guard tests only.
    assert found == ["core/guard_inventory.py"], found


@pytest.mark.django_db
def test_a_row_says_whose_column_its_words_come_from():
    """0.180.0 review: "Enter; Approve" under "What the manager can do" read as if the manager
    approves."""
    rows = [p.text for p in manuals.passages(_section("Manager's manual: What the manager can do"))]
    [invoices] = [r for r in rows if r.startswith("Invoices:")]
    assert "The manager can: Enter, submit, record payment; The board decides: Approve" in invoices
    assert not [r for r in rows if r.rstrip().endswith("\u2014")]


@pytest.mark.django_db
def test_a_piece_that_leans_on_one_left_out_goes_with_it():
    filler = "The letter goes out the next working day after the board has signed it. " * 9
    text = f"## Letters\n\nThe server sends it. {filler}The same when the answer was lost. {filler}"
    [section] = manuals.parse("board", text)
    assert not [p for p in manuals.passages(section) if p.text.startswith("The same")]


@pytest.mark.django_db
def test_notes_to_the_maintainers_are_taken_out():
    text = (
        "## Checks (D-CHECKS, 0.91.0)\n\n"
        "- **Void** (owner 2026-12-08; `finance.view`): a void check (not cashed; D44) stays.\n"
        "- Keys and connections holds the key.\n"
        "- **Passkeys**: add one.\n"
        "- Since 0.55.0 the old page is gone.\n"
        "- See [the plan](plan.md).\n\n"
        "| Who | May |\n|---|---|\n| Treasurer | print, sign |\n\n"
        "## Server backups\n\nRun them nightly.\n"
    )
    [section] = manuals.parse("finance", text)
    assert section.label == "Finance manual: Checks"
    assert [p.text for p in manuals.passages(section)] == [
        "Void: a void check (not cashed) stays.",
        "Treasurer: print, sign",
    ]


@pytest.mark.django_db
def test_a_long_section_sends_the_pieces_nearest_the_question():
    body = "\n".join(f"- Line {i} is about ordinary things." for i in range(40))
    [section] = manuals.parse("board", f"## Long\n\n{body}\n- The gazebo is painted yearly.\n")
    chosen = manuals.choose("Why is the gazebo painted?", [section])
    assert len(chosen) == manuals.MAX_PASSAGES
    assert chosen[-1].text == "The gazebo is painted yearly."


# --- Who may be quoted what ------------------------------------------------------------------


def test_only_a_board_member_in_board_mode_gets_the_manuals(switched_on, community):  # noqa: F811
    for name, user in vars(community).items():
        groups = policy.roles_for(user).groups
        for board_view in (True, False):
            got = {s.manual for s in manuals.sections_for(user, board_view=board_view)}
            if policy.BOARD not in groups or not board_view:
                assert got == set(), name
            else:
                assert "board" in got, name
                assert all(policy.can(user, manuals.MANUALS[m][1]) for m in got), name
                assert got == {"board", "finance", "arc"} or "manager" in got, name


# --- The answer ------------------------------------------------------------------------------


def _finds(monkeypatch, *labels, summary, cite=1, first=None, second=None):
    """The AI picks these sections by title, then answers from their first passages. Returns what
    each request was sent."""
    calls = []

    def answer(question, passages, pages, *, guides=(), sections=(), manual=False, **_kw):
        calls.append({"passages": passages, "sections": sections, "manual": manual})
        reply = {"found": False, "summary": "", "passages": [], "next_step": "none"}
        reply["intent"] = "none"
        if not manual:
            by_label = {m["title"].split(" (")[0]: m["id"] for m in sections}
            return {
                **reply,
                "sections": [by_label[x] for x in labels if x in by_label],
                **(first or {}),
            }
        if isinstance(second, Exception):
            raise second
        ids = [p["id"] for p in passages[:cite]]
        return {**reply, "found": True, "summary": summary, "passages": ids, **(second or {})}

    monkeypatch.setattr(ai, "answer_question", answer)
    return calls


def test_a_why_question_is_answered_with_the_manuals_own_words(helper, monkeypatch, client):  # noqa: F811
    _board_view(monkeypatch)
    passages = manuals.passages(_section(SECTION))
    first = passages[0].text
    calls = _finds(monkeypatch, SECTION, summary=first[:150])
    answer = assistant.ask(ASKED, actor=helper.board)
    assert [c["manual"] for c in calls] == [False, True]
    assert len(calls[1]["passages"]) == len(passages) and not calls[1]["sections"]
    assert answer.outcome == "answered" and not answer.steps and not answer.lead
    [quote] = answer.quotes
    assert (quote.label, quote.text, quote.url, quote.cut) == (SECTION, first, "", False)
    assert answer.note == assistant.MANUAL_LINE
    client.force_login(helper.board)
    html = client.post(reverse("assistant"), {"question": ASKED}).content.decode()
    assert SECTION in html and 'href=""' not in html


def test_steps_and_documents_come_before_the_manuals(helper, monkeypatch):  # noqa: F811
    _board_view(monkeypatch)
    calls = _finds(monkeypatch, SECTION, summary="x")
    picked = {"guides": ["T1"]}
    monkeypatch.setattr(ai, "answer_question", _with(ai.answer_question, picked))
    answer = assistant.ask("How do I approve an invoice?", actor=helper.board)
    assert answer.steps and not answer.quotes and len(calls) == 1


def _with(answer, more):
    return lambda *a, **kw: {**answer(*a, **kw), **more}


def test_an_owner_or_a_homeowner_view_never_sends_or_reads_a_manual(helper, monkeypatch):  # noqa: F811
    for who, board_view in (("owner_a", False), ("board", False), ("manager", True)):
        monkeypatch.setattr(assistant_mine, "board_side", lambda user, request, v=board_view: v)
        forged = {"sections": ["M1"]}
        calls = _finds(monkeypatch, SECTION, summary="x", first=forged)
        answer = assistant.ask("Why can owners vote on the rules?", actor=getattr(helper, who))
        assert all(not c["sections"] and not c["manual"] for c in calls), who
        assert not answer.quotes, who


def test_an_answer_the_manual_does_not_support_is_not_shown(helper, monkeypatch):  # noqa: F811
    _board_view(monkeypatch)
    for wrong in (
        {"summary": "Exactly 97 pelicans decide this at midnight."},
        {"passages": ["P99"]},
        {"found": False},
    ):
        _finds(monkeypatch, SECTION, summary="Approval rules", second=wrong)
        answer = assistant.ask(ASKED, actor=helper.board)
        assert answer.outcome == "not_found" and not answer.quotes


def test_a_failed_second_request_costs_the_person_nothing(helper, monkeypatch):  # noqa: F811
    _board_view(monkeypatch)
    _finds(monkeypatch, SECTION, summary="x", second=ai.AIError("busy"))
    before = assistant.uses(helper.board)["today"]
    answer = assistant.ask(ASKED, actor=helper.board)
    assert answer.outcome == "failed"
    assert assistant.uses(helper.board)["today"] == before
    # A how question still gets the closest steps, as when the first request fails.
    answer = assistant.ask("How do I approve an invoice?", actor=helper.board)
    assert answer.outcome == "failed" and answer.near


def test_personal_details_never_go_with_a_manuals_words(helper, monkeypatch):  # noqa: F811
    """A setting's value may hold a name or an address: shown to the board member, not sent."""
    _board_view(monkeypatch)
    text = "Ask Pat Quillfeather at pat@example.com or 610-555-0134 about dues."
    monkeypatch.setattr(manuals, "passages", lambda s: [manuals.Passage(s.label, text, s.title)])
    calls = _finds(monkeypatch, SECTION, summary="Ask about dues.")
    answer = assistant.ask(ASKED, actor=helper.board)
    [sent] = calls[1]["passages"]
    assert "example.com" not in sent["text"] and "0134" not in sent["text"]
    assert answer.quotes[0].text == text


def test_an_amount_the_board_set_is_sent_and_a_removed_part_never_shown(helper, monkeypatch):  # noqa: F811
    _board_view(monkeypatch)
    text = "\u201cReturned check fee\u201d (now: $35.00) is added; Pat Smith paid $12.50."
    monkeypatch.setattr(manuals, "passages", lambda s: [manuals.Passage(s.label, text, s.title)])
    calls = _finds(monkeypatch, SECTION, summary="The returned check fee is $35.00.")
    answer = assistant.ask(ASKED, actor=helper.board)
    [sent] = calls[1]["passages"]
    assert "(now: $35.00)" in sent["text"] and "12.50" not in sent["text"]
    assert "$35.00" in answer.summary
    _finds(monkeypatch, SECTION, summary="The returned check fee is [removed].")
    answer = assistant.ask(ASKED, actor=helper.board)
    assert answer.summary == assistant.MANUAL_SAYS and answer.quotes[0].text == text


def test_the_ai_is_told_about_sections_only_when_there_are_some(monkeypatch):
    sent = []

    def generate(parts, schema, **kw):
        sent.append((parts[0]["text"], kw["system"]))
        return {}

    monkeypatch.setattr(ai, "_generate_json", generate)
    ai.answer_question("Why?", [], [], sections=[{"id": "M1", "title": "Board manual: Meetings"}])
    ai.answer_question("Why?", [], [], manual=True)
    ai.answer_question("Why?", [], [])
    assert "[M1] Board manual: Meetings" in sent[0][0]
    assert ai.ASSISTANT_SECTION_RULES in sent[0][1]
    assert ai.ASSISTANT_MANUAL_RULES in sent[1][1] and "MANUAL:" not in sent[1][0]
    assert ai.ASSISTANT_SECTION_RULES not in sent[2][1] + sent[1][1]


def test_about_the_helper_tells_board_members_he_reads_the_manuals(helper, client):  # noqa: F811
    for who, told in (("board", True), ("owner_a", False), ("manager", False)):
        client.force_login(getattr(helper, who))
        html = client.get(reverse("about_acorn")).content.decode()
        assert ("about-acorn-manuals" in html) is told, who


# --- The score -------------------------------------------------------------------------------


def test_the_question_set_names_real_sections():
    labels = {s.label for s in manuals.all_sections()}
    asked = [c for c in assistant_score.cases() if "sections" in c]
    assert len(asked) >= 10
    for case in asked:
        assert case["as"] == "board" and set(case["sections"]) <= labels, case["ask"]


def test_the_score_command_counts_picks_tokens_and_seconds(db, settings, monkeypatch):
    settings.DEPLOYMENT_STAGE = "poc"
    monkeypatch.setattr(ai_usage, "usable", lambda: True)
    cases = {c["ask"]: c for c in assistant_score.cases()}

    def answer(question, passages, pages, *, guides=(), sections=(), **_kw):
        case = cases[question]
        AIUsage.objects.create(
            feature="assistant", model="m", input_tokens=1000, output_tokens=10, cost_micros=500
        )
        if question.startswith("How do I approve an invoice"):
            return {"guides": []}
        titles = {g["title"]: g["id"] for g in guides}
        labels = {m["title"]: m["id"] for m in sections}
        wanted = [i for t, i in labels.items() for x in case.get("sections", []) if t.startswith(x)]
        return {"guides": [titles[t] for t in case["guides"]], "sections": wanted[:1]}

    monkeypatch.setattr(ai, "answer_question", answer)
    out = StringIO()
    call_command("score_helper", "--pause", "0", "--misses", stdout=out)
    n = len(cases)
    assert f"{n - 1} of {n} right, 0 with no reply. Each: 1000 tokens read, 10 written" in (
        out.getvalue()
    )
    assert out.getvalue().count("MISS") == 1


def test_the_score_command_never_uses_a_live_portals_allowance(db, settings, monkeypatch):
    monkeypatch.setattr(ai, "answer_question", lambda *a, **kw: pytest.fail("asked the AI"))
    settings.DEPLOYMENT_STAGE = "production"
    with pytest.raises(CommandError, match="test site"):
        call_command("score_helper")
    settings.DEPLOYMENT_STAGE = "poc"
    monkeypatch.setattr(ai_usage, "usable", lambda: False)
    with pytest.raises(CommandError, match="can't be used"):
        call_command("score_helper")


def test_the_score_stops_at_the_months_limit(db, settings, monkeypatch):
    settings.DEPLOYMENT_STAGE = "poc"
    monkeypatch.setattr(ai_usage, "usable", lambda: True)
    monkeypatch.setattr(ai_usage, "available", lambda: False)

    def refused(*_a, **_kw):
        raise ai.AIError("limit")

    monkeypatch.setattr(ai, "answer_question", refused)
    out = StringIO()
    call_command("score_helper", "--pause", "0", stdout=out)
    assert "Stopped after 1 of" in out.getvalue() and "0 of 1 right, 1 with no" in out.getvalue()


def test_the_word_search_is_scored_without_the_ai(db, monkeypatch):
    monkeypatch.setattr(ai, "answer_question", lambda *a, **kw: pytest.fail("asked the AI"))
    out = StringIO()
    call_command("score_helper", "--search", stdout=out)
    assert re.search(r"Search: \d+ of \d+ right", out.getvalue())
    assert howtos.all_howtos()
