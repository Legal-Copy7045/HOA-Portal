"""Catch-up 0.218.0: logs, jobs held after a restore, the masked copy, backups, old paper forms."""

from __future__ import annotations

import ast
import datetime
from types import SimpleNamespace

import pytest
from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from arc import services as arc
from arc import signoffs
from arc.models import SignoffRequest
from arc.tests.test_signoffs import w as arc_w  # noqa: F401
from core import environment, maskcopy
from core.scoping import system_access

ROOT = settings.BASE_DIR
# ruff: noqa: F811 (other files' own fixtures are imported)

LEVELS = {"debug", "info", "warning", "error", "critical", "log"}
# Errors of the portal's own whose words never hold anything of a person's.
OWN_WORDS = {
    ("core/pdf_reader.py", "ReaderError"),
    ("core/record_chain.py", "ChainError"),
    ("community/scantext.py", "DocumentError"),
    ("community/scantext.py", "ReaderError"),
}


def _names(node) -> set[str]:
    if node is None:
        return {"everything"}
    parts = node.elts if isinstance(node, ast.Tuple) else [node]
    return {ast.unparse(p).rsplit(".", 1)[-1] for p in parts}


def _own_text(arg, name) -> bool:
    """The exception itself, or ``str`` of it (sliced or not), as one of a log call's values."""
    if isinstance(arg, ast.Subscript):
        arg = arg.value
    if isinstance(arg, ast.Call) and getattr(arg.func, "id", "") in ("str", "repr"):
        arg = arg.args[0]
    if isinstance(arg, ast.Dict):
        return any(_own_text(v, name) for v in arg.values)
    if isinstance(arg, ast.JoinedStr):
        return any(
            _own_text(v.value, name) for v in arg.values if isinstance(v, ast.FormattedValue)
        )
    return isinstance(arg, ast.Name) and arg.id == name


def _logged_exceptions(tree):
    for handler in ast.walk(tree):
        if not isinstance(handler, ast.ExceptHandler) or not handler.name:
            continue
        for call in ast.walk(handler):
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr in LEVELS
                and "log" in ast.unparse(call.func.value).lower()
                and any(
                    _own_text(a, handler.name)
                    for a in [*call.args, *(k.value for k in call.keywords if k.arg != "exc_info")]
                )
            ):
                yield call.lineno, _names(handler.type)


def test_no_log_line_holds_an_exceptions_own_words():
    """#775 point 2: its words can hold an address or a name. Log its type."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if "/tests/" in rel or rel.startswith((".", "regression/", "node_modules/", "venv/")):
            continue
        for line, kinds in _logged_exceptions(ast.parse(path.read_text(encoding="utf-8"))):
            if not {(rel, k) for k in kinds} <= OWN_WORDS:
                found.append(f"{rel}:{line}")
    assert not found, "log type(exc).__name__ instead"


def test_the_guard_on_log_lines_sees_each_way_of_writing_it():
    for words in (
        '"%s", exc',
        '"%s", str(exc)[:80]',
        'f"no {exc}"',
        '"no", extra={"why": str(exc)}',
    ):
        code = f"try:\n    pass\nexcept OSError as exc:\n    logger.info({words})\n"
        assert list(_logged_exceptions(ast.parse(code))) == [(4, {"OSError"})], words
    fine = "try:\n    pass\nexcept OSError as exc:\n    log.info('%s', type(exc).__name__)\n"
    assert not list(_logged_exceptions(ast.parse(fine)))


# --- Reminders held after a restore (#746 point 11) -----------------------------------------


@pytest.mark.django_db
def test_setup_and_signature_reminders_wait_after_a_restore(monkeypatch):
    from accounts import tasks as accounts_tasks
    from community import owner_setup
    from core import features, restored
    from documents import esign
    from documents import tasks as documents_tasks

    ran = []
    monkeypatch.setattr(features, "enabled", lambda key: True)
    monkeypatch.setattr(owner_setup, "remind_stalled", lambda: ran.append("setup") or 1)
    for name in ("complete_due", "standing_sweep", "send_reminders"):
        monkeypatch.setattr(esign, name, lambda name=name: ran.append(name) or 1)
    restored.mark("2026-12-24T0715Z")
    assert accounts_tasks.owner_setup_reminders(timestamp=0) == 0
    documents_tasks.esign_daily(timestamp=0)
    assert ran == ["complete_due"]  # what everybody signed is still finished
    restored.resume()
    ran.clear()
    accounts_tasks.owner_setup_reminders(timestamp=0)
    documents_tasks.esign_daily(timestamp=0)
    assert ran == ["setup", "complete_due", "standing_sweep", "send_reminders"]
    assert {"owner_setup_reminders", "esign_daily"} <= set(environment.JOBS_BY_NAME)


# --- The masked copy (#756 point 2) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "kept"),
    [(arc.PERMIT_TO_CHECK, True), ("Paint it the color Pat Example chose.", False)],
    ids=["the mark", "typed"],
)
def test_the_masked_copy_keeps_the_mark_that_a_permit_waits_to_be_checked(words, kept):
    from arc.models import Decision
    from core import maskcopy_fields

    masker = maskcopy._Masker("default", b"s" * 32)
    field = Decision._meta.get_field("conditions")
    out = masker.value(maskcopy_fields.TEXT, words, field, 1)
    assert (out == words) is kept
    if kept:
        assert arc.permit_to_check(SimpleNamespace(deemed=True, conditions=out))


# --- Backups (#640 point 10) ----------------------------------------------------------------


def test_a_backup_leaves_out_who_was_using_the_portal():
    from core import dr_test
    from core.models import PortalPresence

    text = (ROOT / "infra" / "poc" / "backup.sh").read_text()
    dump = text[text.index("pg_dump -h") : text.index('| encrypt > "$DEST/db.dump.enc"')]
    left_out = [w for w in dump.split() if w.startswith("--exclude")]
    table = PortalPresence._meta.db_table
    assert left_out == [f"--exclude-table-data={table}"]  # its rows only, and nothing else
    assert table not in dr_test.key_tables()  # the disaster recovery test counts these


# --- A paper form from before the project changed (#773 point 1) -----------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("ask", "signed_ago", "warned"),
    [(2, 5, "is dated before"), (2, 0, ""), (1, 5, ""), (0, 5, "may show the project as it was")],
    ids=["signed before", "signed after", "never asked again", "not asked again yet"],
)
def test_a_form_signed_before_the_neighbors_were_asked_again_is_pointed_out(
    client, arc_w, ask, signed_ago, warned
):
    signoffs.prepare_signoffs(arc_w["req"], actor=arc_w["applicant"])
    today = timezone.localdate()
    with system_access("t"):
        arc_w["req"].__class__.objects.filter(pk=arc_w["req"].pk).update(
            created_at=timezone.now() - datetime.timedelta(days=30)
        )
        SignoffRequest.objects.filter(arc_request=arc_w["req"]).update(
            ask_round=ask or 2,  # 0: changed, and nobody has asked again yet (SIR-506)
            sent_at=timezone.now() - datetime.timedelta(days=2) if ask else None,
        )
        signoff = SignoffRequest.objects.get(arc_request=arc_w["req"], lot=arc_w["paper_lot"])
    client.force_login(arc_w["board"])
    page = client.post(
        reverse("arc_signoff_action", args=[arc_w["req"].pk, "paper"]),
        {
            "signoff": signoff.pk,
            "signer_name": "Pat Paper",
            "signed_on": (today - datetime.timedelta(days=signed_ago)).isoformat(),
        },
        follow=True,
    ).content.decode()
    assert "Paper acknowledgment recorded." in page
    assert ("The form from Pat Paper" in page) is bool(warned) and warned in page
    assert "because the project changed" not in page  # it may only have been listed again (507)
    signoff.refresh_from_db()
    assert signoff.state == "acknowledged"  # it counts all the same: a person decides
