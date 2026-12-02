"""Owner, 0.60.0: every email the portal sends carries enough information,
and docs/emails.md lists every one of them. This guard reads the
code: each place that sends mail (``send_now``, ``send_update``,
``mail_board``, ``send_mail``, ``EmailMessage``, ``EmailMultiAlternatives``,
``send_mass_mail``, ``mail_admins``) is named in the inventory as
``path.py:function`` (the outermost function or class around the call).
A new sender without an inventory row fails here: add the row (trigger,
recipients, subject, what it says) and make the email name the item, the
outcome, what to do and the link."""

from __future__ import annotations

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "docs" / "emails.md"
SENDERS = {
    "send_now",
    "send_update",
    "mail_board",
    "send_mail",
    "EmailMessage",
    "EmailMultiAlternatives",
    "send_mass_mail",
    "mail_admins",
}
SKIP_DIRS = {".venv", "node_modules", "tests", "migrations", "regression", "simulation"}
# The mail machinery itself: the senders' own definitions and the backends.
MACHINERY = {
    "comms/notify.py:send_now",
    "comms/notify.py:send_update",
    "comms/notify.py:mail_board",
}


def _name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def scan() -> set[str]:
    """Every "path.py:function" whose code sends an email."""
    found: set[str] = set()
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        text = path.read_text()
        if not any(f"{name}(" in text for name in SENDERS):
            continue
        tree = ast.parse(text)

        def visit(node, outer, rel=rel):
            for child in ast.iter_child_nodes(node):
                here = outer
                if outer is None and isinstance(
                    child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
                ):
                    here = child.name
                if isinstance(child, ast.Call) and _name(child) in SENDERS:
                    found.add(f"{rel.as_posix()}:{here or '<module>'}")
                visit(child, here, rel)

        visit(tree, None)
    return found - MACHINERY


def test_every_sender_has_an_inventory_row():
    text = INVENTORY.read_text()
    missing = sorted(site for site in scan() if f"`{site}`" not in text)
    assert not missing, (
        "These send email but are not in docs/emails.md (add a row: trigger, "
        f"recipients, subject, what it says, code): {missing}"
    )


def test_the_scan_finds_the_known_senders():
    # The guard itself works: a few senders it must always see.
    sites = scan()
    assert "governance/agenda.py:_board_mail" in sites
    assert "comms/threads.py:_send" in sites
    assert "arc/notify.py:send_decision_email" in sites
    assert "comms/notify.py:send_digests" in sites
    assert len(sites) > 50


def test_inventory_is_linked_from_comms():
    comms = (ROOT / "docs" / "claude" / "comms.md").read_text()
    assert "docs/emails.md" in comms
