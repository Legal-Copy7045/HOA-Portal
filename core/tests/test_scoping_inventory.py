"""Every scoping bypass in production code has a reason (0.90.0).

``system_access(...)``, ``@internal(...)`` and ``.unscoped(...)`` step around
``core.scoping``'s net. Each use is listed in ``core/scoping_allowlist.yaml``,
keyed by file and function, with its count and a one-line reason; a new use,
a changed count or an entry whose code is gone fails here until a person
updates the list (``python3 -m core.guard_inventory --write`` adds the entry
with reason TODO, which this test refuses). A read with a real actor uses
``Model.objects.for_user(actor)`` instead (docs/claude/authorization.md).
"""

from __future__ import annotations

import pytest

from core import guard_inventory as inv


def test_every_scoping_bypass_has_a_reason():
    issues = inv.problems(inv.scan_scoping(), inv.load(inv.SCOPING_FILE))
    assert not issues, (
        "Scoping bypasses without a matching entry in core/scoping_allowlist.yaml. "
        "Read with Model.objects.for_user(actor) where there is an actor; otherwise run "
        "`python3 -m core.guard_inventory --write` and replace each TODO with a one-line "
        "reason:\n  " + "\n  ".join(issues[:40])
    )


def test_the_scan_finds_each_form_and_keys_by_function(tmp_path, monkeypatch):
    source = (
        "from core.scoping import internal, system_access\n"
        "@internal('svc')\n"
        "def a(user):\n"
        "    with system_access('x'):\n"
        "        pass\n"
        "    def inner():\n"
        "        return Thing.objects.unscoped('y')\n"
        "class B:\n"
        "    def c(self):\n"
        "        return Thing.objects.for_user(self.user)\n"
    )
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "svc.py").write_text(source)
    monkeypatch.setattr(inv, "ROOT", tmp_path)
    found = inv._calls("app/svc.py", inv.SCOPING_CALLS)
    assert found == {
        "a": {"uses": 2, "said": ["x", "svc"]},  # the body, then the decorator
        "a.inner": {"uses": 1, "said": ["y"]},
    }


def test_new_changed_stale_and_todo_entries_fail():
    found = {
        "a.py": {"f": {"uses": 2, "said": []}, "g": {"uses": 1, "said": []}},
        "b.py": {"h": {"uses": 1, "said": []}},
    }
    allowed = {
        "a.py": {"f": {"uses": 1, "reason": "ok"}, "gone": {"uses": 1, "reason": "ok"}},
        "b.py": {"h": {"uses": 1, "reason": "TODO: say why"}},
    }
    kinds = sorted(i.split(":")[0] for i in inv.problems(found, allowed))
    assert kinds == ["changed", "new", "no reason", "stale"]


def test_tests_migrations_and_tooling_are_not_production():
    assert inv.is_production("community/services.py")
    for path in (
        "community/tests/test_x.py",
        "community/migrations/0001_initial.py",
        "regression/gate.py",
        "conftest.py",
        "core/test_x.py",
    ):
        assert not inv.is_production(path), path


def test_the_allowlist_written_back_is_the_same_list():
    """``--write`` keeps every reason and adds nothing when nothing changed."""
    import yaml

    found = inv.scan_scoping()
    allowed = inv.load(inv.SCOPING_FILE)
    text = inv.dump(found, allowed, inv.SCOPING_HEADER)
    assert yaml.safe_load(text) == allowed


# --- C-6 (0.90.0 security review, 0.91.0): a reason says more than the label -------------
# The 1,392 entries of 2026-12-10 whose reason only repeats the code's own label
# are frozen in core/scoping_label_reasons_frozen.txt and left alone; the list may
# only shrink. Any NEW entry must give a reason that is not just its label.
FROZEN_COUNT = 1391
# C-3 (0.91.0 review): the list's contents are pinned (sha256 of its sorted
# "file :: function :: uses" lines), so swapping an entry for another fails.
# When a line is removed, put the new digest here and lower FROZEN_COUNT.
FROZEN_SHA256 = "5eb30a3fff81dc75437397b6f9a92ebec9d795c9c907b91022b3e298e4a4ed7a"


def test_the_frozen_lists_contents_are_pinned():
    frozen = inv.load_frozen_counts()
    assert len(frozen) == FROZEN_COUNT, (
        f"the frozen list has {len(frozen)} entries; FROZEN_COUNT says {FROZEN_COUNT}"
    )
    digest = inv.frozen_digest()
    assert digest == FROZEN_SHA256, (
        "core/scoping_label_reasons_frozen.txt changed: it may only lose lines (and "
        f"FROZEN_COUNT and FROZEN_SHA256 follow). New digest: {digest}"
    )


def test_a_new_use_in_a_frozen_function_is_not_frozen():
    found = inv.scan_scoping()
    grown = sorted(
        f"{key} ({found[path][fn]['uses']} uses, frozen at {n})"
        for key, n in inv.load_frozen_counts().items()
        for path, _sep, fn in [key.partition(" :: ")]
        if fn in found.get(path, {}) and found[path][fn]["uses"] > n
    )
    assert not grown, (
        "A frozen function gained a system_access/unscoped/internal use: give its "
        "allowlist entry a real reason and take it out of the frozen list:\n  "
        + "\n  ".join(grown[:40])
    )


def test_a_new_entry_says_more_than_the_codes_own_label():
    repeats = inv.label_repeats(inv.scan_scoping(), inv.load(inv.SCOPING_FILE))
    frozen = inv.load_frozen()
    new = sorted(repeats - frozen)
    assert not new, (
        "These core/scoping_allowlist.yaml reasons only repeat the code's own label: "
        "say why the bypass is safe (who is served, what is read and why no actor "
        "applies):\n  " + "\n  ".join(new[:40])
    )


def test_the_frozen_list_only_shrinks():
    repeats = inv.label_repeats(inv.scan_scoping(), inv.load(inv.SCOPING_FILE))
    frozen = inv.load_frozen()
    assert len(frozen) <= FROZEN_COUNT, "the frozen list never grows"
    gone = sorted(frozen - repeats)
    assert not gone, (
        "Improved or removed: take these lines out of "
        "core/scoping_label_reasons_frozen.txt (and lower FROZEN_COUNT):\n  "
        + "\n  ".join(gone[:40])
    )


@pytest.mark.parametrize(
    ("reason", "said", "only"),
    [
        ("access review", ["access review"], True),
        ("Access review.", ["access review"], True),
        ("new sign-in method; new method", ["new sign-in method", "new method"], True),
        ("keep_logins", ["keep_logins export"], False),
        ("the board's list of every home; no single actor", ["access review"], False),
        ("anything", [], False),
    ],
)
def test_label_only_spots_a_reason_that_repeats_the_label(reason, said, only):
    assert inv.label_only(reason, said) is only
