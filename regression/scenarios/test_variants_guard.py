"""Guard: every declared settings variant has a scenario, and the settings a
function's product code reads are declared (or excused with a reason).

The declarations are matrix.VARIANTS / MODULES / NOT_VARIANTS; scenarios
register what they walk through ``variants.cases`` when their module is
imported (variants.REGISTERED)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

from regression.scenarios import matrix, variants

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

# Readers whose answer depends on a setting (the setting names they stand for).
HELPERS = {
    "checks_accepted": ("rule:payments.accept_checks", "feature:online_payments"),
    "online_payments_enabled": ("feature:online_payments",),
    "autopay_on": ("feature:autopay", "feature:online_payments"),
    "autopay_enabled": ("feature:autopay", "feature:online_payments"),
    "one_owner_rule": ("rule:notices.one_owner_by_email_is_enough",),
    "mailhold.active": ("mail_hold",),
    "setup_mode.on": ("setup_mode",),
    "may_act_alone": ("setup_mode",),
    "security_level.current": ("security_level",),
    "communication_approvals_needed": ("security_level",),
}
_RULE = re.compile(r"\brule(?:_with_citation)?\(\s*(?:\"([\w.]+)\"|'([\w.]+)'|([A-Z_][A-Z0-9_]*))")
_FEATURE = re.compile(r"features\.(?:enabled|on)\(\s*[\"'](\w+)[\"']")
_CONST = re.compile(r"^([A-Z_][A-Z0-9_]*)\s*=\s*[\"']([\w.]+)[\"']", re.M)


def settings_read(path: Path) -> set[str]:
    """Best effort: the settings a product module reads (rule("..."), rule of
    a module constant, features.enabled("..."), and the HELPERS readers)."""
    src = path.read_text(encoding="utf-8")
    consts = dict(_CONST.findall(src))
    found: set[str] = set()
    for a, b, c in _RULE.findall(src):
        key = a or b or consts.get(c)
        if key:
            found.add(f"rule:{key}")
    found |= {f"feature:{k}" for k in _FEATURE.findall(src)}
    for helper, names in HELPERS.items():
        if re.search(rf"\b{re.escape(helper)}\(", src):
            found |= set(names)
    return found


def _declared(key: str) -> set[str]:
    return {axis.setting for group in matrix.VARIANTS.get(key, ()) for axis in group}


def _import_scenarios() -> None:
    for path in sorted(HERE.glob("test_*.py")):
        importlib.import_module(f"regression.scenarios.{path.stem}")


def test_variants_are_declared_for_real_functions_and_values():
    problems = []
    for key, groups in matrix.VARIANTS.items():
        if key not in matrix.BY_KEY:
            problems.append(f"{key}: not a function")
        if key not in matrix.MODULES:
            problems.append(f"{key}: no MODULES (the undeclared-setting check needs them)")
        for group in groups:
            assert group, f"{key}: an empty group"
            for axis in group:
                try:
                    values = axis.values or variants.values_of(axis.setting)
                except (KeyError, ValueError) as exc:
                    problems.append(f"{key}: {exc}")
                    continue
                problems += [
                    f"{key}: {why}"
                    for v in values
                    if (why := variants.check_value(axis.setting, v))
                ]
    for key, excused in matrix.NOT_VARIANTS.items():
        for name, reason in excused.items():
            if not reason.strip():
                problems.append(f"{key}: {name} excused without a reason")
            if name in _declared(key):
                problems.append(f"{key}: {name} is both declared and excused")
    assert not problems, "\n".join(problems)


def test_every_declared_variant_has_a_scenario():
    _import_scenarios()
    covered: dict[str, set[str]] = {}
    for function, ident, _test in variants.REGISTERED:
        covered.setdefault(function, set()).add(ident)
    missing = [
        f"{key}: {variants.ident(state)}"
        for key in matrix.VARIANTS
        for state in variants.combinations(key)
        if variants.ident(state) not in covered.get(key, set())
    ]
    assert not missing, "declared variants without a scenario:\n" + "\n".join(missing)


def test_variant_scenarios_carry_their_functions_marker():
    """``@variants.cases(f)`` only on a scenario of function ``f``."""
    _import_scenarios()
    wrong = []
    for function, _ident, test in set(variants.REGISTERED):
        module, name = test.split("::")
        fn = getattr(importlib.import_module(module), name)
        marks = [m for m in getattr(fn, "pytestmark", []) if m.name == "scenario"]
        if not marks or (marks[0].args or (None,))[0] != function:
            wrong.append(f"{test}: walks {function} but is not its scenario")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("key", sorted(matrix.MODULES))
def test_settings_read_on_the_path_are_declared(key):
    read: set[str] = set()
    for rel in matrix.MODULES[key]:
        path = ROOT / rel
        assert path.exists(), f"{key}: {rel} does not exist"
        read |= settings_read(path)
    undeclared = sorted(
        read - _declared(key) - set(matrix.NOT_VARIANTS.get(key, {})),
    )
    assert not undeclared, (
        f"{key}: settings read in {matrix.MODULES[key]} are neither in VARIANTS nor in "
        f"NOT_VARIANTS (with a reason): {undeclared}"
    )


def test_the_scanner_finds_rules_features_and_helpers(tmp_path):
    sample = tmp_path / "m.py"
    sample.write_text(
        'X_RULE = "a.b"\nrule("c.d")\nrule(X_RULE)\nfeatures.enabled("autopay")\n'
        "checks_accepted()\n",
        encoding="utf-8",
    )
    assert settings_read(sample) == {
        "rule:a.b",
        "rule:c.d",
        "feature:autopay",
        "rule:payments.accept_checks",
        "feature:online_payments",
    }
