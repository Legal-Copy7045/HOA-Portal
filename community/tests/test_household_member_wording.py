"""The authorized account contact kind reads "Household member" (owner 2026-12-07)."""

from __future__ import annotations

import re
from pathlib import Path

from community.models import CONTACT_KIND_HELP, ContactKind
from core.capacity import CapacityKind

ROOT = Path(__file__).resolve().parents[2]
OLD = re.compile(r"authori[sz]ed contacts?|contact \(authori[sz]ed\)", re.I)


def test_choice_labels_and_help():
    assert ContactKind.AUTHORIZED.label == "Household member"
    assert ContactKind.AUTHORIZED == "authorized"  # stored value unchanged
    assert ContactKind.VIEW_ONLY.label == "View-only contact"
    assert ContactKind.TENANT.label == "Tenant"
    assert CapacityKind.CONTACT.label == "Household member for a home"
    help_text = CONTACT_KIND_HELP[ContactKind.AUTHORIZED]
    assert "isn't on the deed" in help_text and "don't" in help_text


def test_no_user_facing_template_or_text_says_authorized_contact():
    hits = []
    for base in ("templates", "docs/manual", "docs/glossary.md"):
        path = ROOT / base
        files = [path] if path.is_file() else list(path.rglob("*"))
        for f in files:
            if f.is_file() and f.suffix in {".html", ".txt", ".md"}:
                for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                    if OLD.search(line):
                        hits.append(f"{f.relative_to(ROOT)}:{n}")
    # Display strings in Python: the choice labels and people-list labels.
    from community import people_list

    shown = [str(v) for v in people_list.CONTACT_HOME_LABELS.values()]
    shown += [label for _, label in people_list.FILTERS]
    shown += [str(c.label) for c in ContactKind] + [str(c.label) for c in CapacityKind]
    shown += list(CONTACT_KIND_HELP.values())
    hits += [s for s in shown if OLD.search(s)]
    assert not hits, hits
