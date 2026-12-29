"""Approval rules (D181): every action that needs more than one person, its
settings, and the way to change them.

The board reaches it from Settings (``approval_rules``), a sysadmin from
Server (``server_approval_rules``); both see every row. A tightening is
recorded at once; a loosening is proposed and goes the way of its own row
("Loosen an approval rule"); a preset applies High, Medium or Low to every
row by the same rule. The own-matter rule (D65) is shown and never edited.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from core import approval_rules as ar
from core import delayed, fresh_mfa, policy, security_level, setup_mode
from core.money import parse_cents

PREFIX = "s__"


def _field(key: str, setting: str) -> str:
    return f"{PREFIX}{key}__{setting}"


def _posted_changes(post) -> list[tuple[str, str, object]]:
    """The settings of the one row sent (``key``), as typed."""
    key = post.get("key", "")
    e = ar.REGISTRY.get(key)
    if e is None:
        raise ar.ApprovalRuleError("Choose a rule.")
    changes = []
    for setting in e.settings:
        name = _field(key, setting)
        if setting in (ar.FALLBACK_SETUP, ar.FALLBACK_SOLE, ar.FRESH):
            if post.get(f"has__{name}") != "1":
                continue
            raw = post.get(name) == "on"
        elif name not in post:
            continue
        else:
            raw = post.get(name, "").strip()
            if setting in (ar.THRESHOLD, ar.OWN_UP_TO) and raw:
                try:
                    raw = parse_cents(raw)
                except (TypeError, ValueError):
                    raise ar.ApprovalRuleError(
                        f"{e.name}: enter an amount in dollars, e.g. 2,500."
                    ) from None
        new = ar.clean(key, setting, raw)
        if not ar.same(key, setting, new):
            changes.append((key, setting, new))
    return changes


def _say(request, applied, proposal) -> None:
    if applied:
        messages.success(
            request,
            f"Tightened at once: {len(applied)} setting{'s' if len(applied) != 1 else ''}. "
            "The board has been told.",
        )
    if proposal is not None:
        messages.info(request, ar.proposal_words(proposal))


@login_required
def approval_rules_page(request, server: bool = False):
    policy.require(request.user, "approval_rules.view")
    here = "server_approval_rules" if server else "approval_rules"
    if request.method == "POST":
        policy.require(request.user, "approval_rules.change")
        # Rule names and numbers only, never a secret: kept across a fresh check.
        request.fresh_safe_fields = set(request.POST) - {"csrfmiddlewaretoken"}
        try:
            if request.POST.get("preset"):
                applied, proposal = ar.apply_preset(
                    request.POST["preset"], actor=request.user, request=request
                )
            else:
                changes = _posted_changes(request.POST)
                if not changes:
                    raise ar.ApprovalRuleError("Nothing changed.")
                applied, proposal = ar.change(changes=changes, actor=request.user, request=request)
        except ar.ApprovalRuleError as exc:
            messages.error(request, str(exc))
        else:
            _say(request, applied, proposal)
        anchor = request.POST.get("key", "")
        return redirect(f"{request.path}#rule-{anchor}" if anchor else request.path)
    delayed.apply_due()
    level = security_level.current()
    pending = []
    for action in ar.pending():
        st = delayed.state(action)
        pending.append({"action": action, "state": st})
    groups = []
    warnings = 0
    for area, rows in ar.grouped():
        shown = []
        for row in rows:
            if row.warning:
                warnings += 1
            shown.append(
                {
                    "row": row,
                    "e": row.entry,
                    "settings": [
                        {
                            "s": s,
                            "name": _field(row.entry.key, s.setting),
                            "choices": [
                                (c, ar.show_value(row.entry, s.setting, c)) for c in s.choices
                            ],
                            "input": _input_value(row.entry, s),
                        }
                        for s in row.settings
                    ],
                }
            )
        groups.append({"area": area, "rows": shown})
    return render(
        request,
        "core/approval_rules.html",
        {
            "here": here,
            "server": server,
            "groups": groups,
            "warnings": warnings,
            "pending": pending,
            "history": ar.history(),
            "names": {e.key: e.name for e in ar.REGISTRY.values()},
            "words": ar.SETTING_WORDS,
            "fixed_rule": ar.OWN_MATTER,
            "level": level,
            "level_label": security_level.label(level),
            "levels": [(k, security_level.LABELS[k]) for k in security_level.LEVELS],
            "can_change": policy.can(request.user, "approval_rules.change"),
            "can_agree": policy.can(request.user, "delayed.cancel"),
            "on_board": ar._board(request.user),
            "fresh": fresh_mfa.is_fresh(request),
            "fresh_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "window_minutes": fresh_mfa.window_seconds(request) // 60,
            "setup_mode": setup_mode.status(),
            "loosen": ar.REGISTRY[ar.LOOSEN_KEY],
            "loosen_words": loosen_words(),
        },
    )


def _input_value(e, s) -> str:
    """What the box shows: dollars for an amount, numbers, blank for none."""
    v = s.value
    if s.setting in (ar.THRESHOLD, ar.OWN_UP_TO):
        if v is None:
            return ""
        return f"{int(v) / 100:,.2f}".replace(".00", "")
    if v is None or isinstance(v, bool):
        return ""
    return str(v)


def loosen_words() -> str:
    """How a loosening goes today (its own row), in words for the page."""
    key = ar.LOOSEN_KEY
    e = ar.REGISTRY[key]
    parts = []
    if ar.needs_second(key):
        parts.append("a second board member agrees")
    else:
        parts.append("no second board member (one board member proposes it)")
    hours = ar.wait_hours(key)
    if hours:
        parts.append(
            f"then {ar.show_value(e, ar.WAIT, hours)} of notice any board member may cancel"
        )
    if ar.fresh_on(key):
        parts.append("both with a fresh passkey or app check")
    return (
        ", ".join(parts)
        + ". A sysadmin who is not on the board may propose one; a board member must agree."
    )


@login_required
def server_approval_rules_page(request):
    """The same page under Server (a sysadmin's menu), its own view so the
    menu marks Server, not Settings, as where it is."""
    return approval_rules_page(request, server=True)
