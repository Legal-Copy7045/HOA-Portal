"""What is missing, and where it is set (D-NEEDS, owner 2026-12-12: "This needs links to
where it is set, for every item that isn't set (not just these)").

Guards: every place resolves to a page and a known permission; a blocker list's template
renders its items through {% need %} (or says why its items are not settings); a new
sentence that tells someone where to set something is a ``core.needs.Need`` (or is on the
frozen list below, which may only shrink); and the resale certificate's "Before it can be
issued" links every item to the exact field, for the board, and says who can for others."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse

from core import needs, policy
from core.needs import PLACES, SAMPLE_ARGS, Need

ROOT = Path(settings.BASE_DIR)
FROZEN = Path(__file__).with_name("needs_plain_frozen.txt")


# --- Places -------------------------------------------------------------------------------------


@pytest.mark.parametrize("key", sorted(PLACES))
def test_every_place_is_a_page_with_a_known_permission(key):
    place = PLACES[key]
    assert reverse(place.url_name, args=SAMPLE_ARGS.get(key, ()))
    assert place.perm in policy.PERMISSIONS, f"{key}: unknown permission {place.perm}"


def test_a_need_names_a_known_place():
    with pytest.raises(ValueError):
        Need("Something is missing.", "nowhere")


def test_a_need_is_still_its_sentence():
    n = needs.rule("Set the late fee first.", "late_fee.cents")
    assert n == "Set the late fee first." and isinstance(n, str)
    assert n.url().endswith("#rule-late_fee.cents")
    import copy

    again = copy.deepcopy(n)  # __reduce__, as a cache or a queued task would copy it
    assert again.place == "rules" and again.anchor == "rule-late_fee.cents"


def test_an_anonymous_viewer_gets_no_link():
    n = needs.rule("Set the late fee first.", "late_fee.cents")
    html = needs.render(n, AnonymousUser())
    assert "href" not in html and "Only board members can set this." in html


def test_place_names_in_prose_are_escaped_and_linked_only_for_who_may_open():
    text = "<b>x</b> Check it on Keys and connections and on Keys and connections again."
    assert needs.link_places(text, AnonymousUser()) == (
        "&lt;b&gt;x&lt;/b&gt; Check it on Keys and connections and on Keys and connections again."
    )


# --- Templates: blocker lists render through {% need %} ----------------------------------------

LIST = re.compile(r"\{% for (\w+) in ([\w.]*(?:needs|problems|blockers|missing))\b[^%]*%\}")
# Lists whose items are not settings anyone sets (a file's own errors, the audit chain's
# integrity, a vendor's own form): plain text is right there.
NOT_SETTINGS = {
    "templates/ledger/historic/upload.html": "rows of an uploaded file that could not be read",
    "templates/ledger/opening_import.html": "problems with the opening balances file, not settings",
    "templates/ledger/bank_import_review.html": "lines of a bank statement, not settings",
    "templates/core/ops/_status_record_chain.html": "the audit chain's integrity findings",
    "templates/community/config_import.html": "what the portal already holds, not settings",
    "templates/operations/onboarding/public_form.html": "the vendor's own form fields",
    "templates/operations/inspections/inspection.html": "checklist items still to answer or "
    "photograph before filing, not settings",
    "templates/governance/meeting/_workspace.html": "papers and answers a meeting lacks",
}


def _template_lists():
    for path in sorted((ROOT / "templates").rglob("*.html")):
        text = path.read_text()
        for m in LIST.finditer(text):
            var = m.group(1)
            body = text[m.end() : text.find("{% endfor %}", m.end())]
            yield path.relative_to(ROOT).as_posix(), m.group(2), var, body


def test_blocker_lists_link_each_item():
    bare = []
    for rel, name, var, body in _template_lists():
        if re.search(r"\{\{\s*" + var + r"\s*\}\}", body) and rel not in NOT_SETTINGS:
            bare.append(f"{rel}: {name}")
    assert not bare, (
        "A list of what is missing renders its items as plain text: render each with "
        "{% need item %} (core/needs.py) so it links to where it is set, or add the template "
        "to NOT_SETTINGS saying why its items are not settings:\n" + "\n".join(bare)
    )


def test_the_not_settings_list_is_current():
    found = {rel for rel, _n, var, body in _template_lists()}
    assert set(NOT_SETTINGS) <= found


# --- Python: a sentence that says where to set something is a Need -----------------------------


def _phrase() -> re.Pattern:
    names = sorted(
        {n for p in PLACES.values() for n in (p.label, *p.aliases)} - {"this certificate"},
        key=len,
        reverse=True,
    )
    return re.compile(r"\b(?:on|under|in)\s+(?:" + "|".join(re.escape(n) for n in names) + r")\b")


SKIP_DIRS = ("tests", "migrations", "regression", ".github", "infra", "scripts", "docs")


def _is_need_call(fn) -> bool:
    """Need(...), Place(...) or needs.rule(...)."""
    if isinstance(fn, ast.Name):
        return fn.id in ("Need", "Place")
    if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
        return fn.attr == "Need" or (fn.value.id == "needs" and fn.attr == "rule")
    return False


def _plain_sentences():
    phrase = _phrase()
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if any(part in SKIP_DIRS for part in rel.split("/")[:-1]) or "/." in f"/{rel}":
            continue
        if rel.startswith(("venv", ".venv", "node_modules")) or "site-packages" in rel:
            continue
        tree = ast.parse(path.read_text(), filename=rel)
        inside: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_need_call(node.func):
                for sub in ast.walk(node):
                    inside.add(id(sub))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
                body = node.body
                if (
                    body
                    and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                ):
                    inside.add(id(body[0].value))  # a docstring
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in inside
                and phrase.search(node.value)
            ):
                yield f"{rel} | {' '.join(node.value.split())[:70]}"


def _frozen() -> list[str]:
    return [
        line
        for line in FROZEN.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]


def test_a_new_sentence_saying_where_to_set_something_is_a_need():
    frozen = set(_frozen())
    new = sorted(set(_plain_sentences()) - frozen)
    assert not new, (
        "These sentences tell someone where to set something but carry no link: make each a "
        "core.needs.Need (or needs.rule for a governing rule) with the place and the field's "
        "anchor, and render it with {% need %}. A refusal or flash message is linked by place "
        "name already (|place_links); an email, a printed letter, an audit label or help text "
        "describing a page may go on core/tests/needs_plain_frozen.txt instead, under the "
        "heading that says why:\n" + "\n".join(new)
    )


def test_the_frozen_list_only_shrinks():
    stale = sorted(set(_frozen()) - set(_plain_sentences()))
    assert not stale, (
        "Take these off core/tests/needs_plain_frozen.txt (the sentence changed or became a "
        "Need):\n" + "\n".join(stale)
    )
