"""Every reminder is sent only while it is still needed (owner 2026-12-27, D-STILL-NEEDED).

Each function that reminds somebody is listed in ``core.reminders`` with the check it makes,
or here with why it is not a reminder of something to do."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from core import reminders

ROOT = Path(__file__).resolve().parents[2]
SKIP = {"tests", "migrations", "regression", "scripts", "node_modules", "staticfiles"}
NAME = re.compile(r"(^|_)(remind|nudge|chase)(er|ers|s|d)?($|_)")
SENDS = re.compile(
    r"\b(send_update|send_now|send_mail|mail_board|tell_board|board_notice\.record|"
    r"EmailMessage|_mail|_send|send_\w*sms|send_\w*text|resend_\w+|_enqueue_send|send_capped)\("
)
SUBJECT = re.compile(r"subject\s*=[^=]*\breminder\b(?!\s*=)", re.IGNORECASE)
# Functions that word or pass on what a listed one sends.
NOT_LISTED = {
    "governance.elections:_email_nominee": "written for governance.elections:remind_nominee",
}


def _functions():
    for path in ROOT.rglob("*.py"):
        parts = path.relative_to(ROOT).parts
        if any(p in SKIP or p.startswith(".") for p in parts):
            continue
        text = path.read_text()
        if not re.search(r"remind|nudge|chase", text, re.IGNORECASE):
            continue
        module = ".".join(parts)[: -len(".py")]
        lines = text.splitlines()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.FunctionDef):
                yield f"{module}:{node.name}", "\n".join(lines[node.lineno - 1 : node.end_lineno])


@pytest.fixture(scope="module")
def functions():
    return dict(_functions())


def _senders(functions):
    for name, source in functions.items():
        reminds = NAME.search(name.partition(":")[2]) or SUBJECT.search(source)
        if reminds and SENDS.search(source):
            yield name


def test_every_function_that_reminds_is_listed(functions):
    listed = {s for r in reminders.REMINDERS for s in r.senders} | set(NOT_LISTED)
    missing = sorted(set(_senders(functions)) - listed)
    assert not missing, (
        f"{missing} remind people and are not in core.reminders.REMINDERS: say there how each "
        "checks, right before it sends, that the reminder is still needed (D-STILL-NEEDED)."
    )


def test_the_guard_sees_a_new_reminder():
    new = {"comms.new:send_nudges": "def send_nudges():\n    send_mail('x')"}
    worded = {"comms.new:tell": 'def tell():\n    send_now(a, subject=f"A reminder: {x}")'}
    assert list(_senders(new | worded)) == [*new, *worded]


@pytest.mark.parametrize("entry", reminders.REMINDERS, ids=lambda r: r.key)
def test_every_reminder_says_how_it_is_checked(entry, functions):
    assert bool(entry.check) != bool(entry.inside), "one check, or where the sender makes it"
    for sender in entry.senders:
        assert sender in functions, f"{sender} is gone: take it off core.reminders"
    if not entry.check:
        return
    assert entry.check in functions
    # Asked where it is sent.
    modules = {s.partition(":")[0] for s in entry.senders}
    for module in modules:
        text = (ROOT / f"{module.replace('.', '/')}.py").read_text()
        assert f'"{entry.key}"' in text, f"{module} never asks about {entry.key}"


def _call(check: str) -> str:
    """ "governance.window:reminder_needed" as a test calls it: window.reminder_needed."""
    module, _, name = check.partition(":")
    return re.escape(f"{module.rpartition('.')[2]}.{name}")


def test_every_check_has_a_test_of_its_own():
    tests = "".join(
        p.read_text() for p in ROOT.glob("*/tests/test_*.py") if p.name != Path(__file__).name
    )
    untested = [
        r.key
        for r in reminders.REMINDERS
        if r.check and not re.search(rf'ref\(\s*"{r.key}"|\b{_call(r.check)}\(', tests)
    ]
    assert not untested


@pytest.mark.django_db
def test_a_check_that_fails_never_loses_the_reminder(monkeypatch):
    from arc import signoffs

    def broken(args, user=None):
        raise RuntimeError("database away")

    monkeypatch.setattr(signoffs, "reminder_needed", broken)
    needed = reminders.ref("arc_neighbor", 1)
    assert reminders.still(needed) and not reminders.about_done("arc_signoff:1")
    with pytest.raises(RuntimeError):
        reminders.needed(needed)


@pytest.mark.django_db
def test_what_is_not_a_reminder_always_goes():
    assert reminders.still("") and not reminders.about_done("")
    assert not reminders.about_done("arc_decision:7")
    with pytest.raises(LookupError):
        reminders.ref("esign", 1)  # checked inside its own module


ARGS = {
    "vote": [["vote", "1", "1"], ["election", "1", "1"]],
    "volunteer_turn": [["1", "1"]],
    "volunteer_gap": [["open", "1"], ["missed", "1"], ["quiet", "1", "2026-06-01"]],
    "volunteer_shift": [["1", "2026-06-01", "on"]],
    "volunteer_call": [["1", "open"]],
    "inspection": [["1", "scheduled", "2026-06-01"]],
    "compliance": [["1=2026-06-01"]],
    "arc_review": [["1.1"]],
}


@pytest.mark.django_db
@pytest.mark.parametrize("entry", [r for r in reminders.REMINDERS if r.check], ids=lambda r: r.key)
def test_every_check_runs_in_a_job_and_says_no_for_what_is_gone(entry):
    """``still`` would hide a check that needs a scope its job does not open."""
    for args in ARGS.get(entry.key, [["1"]]):
        assert reminders.needed(reminders.ref(entry.key, *args)) is False
