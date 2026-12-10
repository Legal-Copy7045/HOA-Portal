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
