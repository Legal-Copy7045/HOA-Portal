"""Board permissions (D170): the board's actions by office, for the board.

GET shows the matrix in force (every box ticked by default), the offices'
holders today, a waiting change with Agree and Cancel (``delayed_action``),
the fallback wait and the history. POST proposes a change (the whole matrix
sent as ticked boxes, or going back to an earlier version); it needs a fresh
second-factor check and takes effect when a second board member agrees.
Nothing here shows or changes the owners', manager's, ARC reviewers',
auditors' or sysadmin's permissions.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render

from core import board_matrix, delayed, fresh_mfa, policy, role_map, setup_mode


def _rows(narrowed: dict, proposed: dict | None) -> list[dict]:
    """[{name, rows: [{action, label, cells, locked, changed}]}] by the role
    map's areas, the board's actions only."""
    actions = set(board_matrix.board_actions())
    out = []
    for area, labels in role_map.AREAS:
        rows = []
        for action in labels:
            if action not in actions:
                continue
            locked = board_matrix.LOCKED.get(action, "")
            ticked = narrowed.get(action, frozenset(board_matrix.COLUMN_KEYS))
            after = (proposed or {}).get(action, frozenset(board_matrix.COLUMN_KEYS))
            rows.append(
                {
                    "action": action,
                    "label": labels[action],
                    "locked": locked,
                    "narrowed": action in narrowed,
                    "changed": proposed is not None and after != ticked,
                    "cells": [
                        {"key": key, "label": label, "ok": key in ticked}
                        for key, label in board_matrix.COLUMNS
                    ],
                }
            )
        if rows:
            out.append({"name": area, "rows": rows})
    return out


@login_required
def board_permissions_page(request):
    policy.require(request.user, "board_permissions.view")
    if request.method == "POST":
        policy.require(request.user, "board_permissions.change")
        # The ticked boxes name actions (some about keys), never a secret.
        request.fresh_safe_fields = {k for k in request.POST if k.startswith("a__")}
        if request.POST.get("revert"):
            narrowed = board_matrix.version(request.POST.get("revert"))
            if narrowed is None:
                raise Http404
        elif request.POST.get("all") == "1":
            narrowed = {}
        else:
            narrowed = board_matrix.parse(request.POST)
        try:
            board_matrix.propose(narrowed, actor=request.user, request=request)
        except board_matrix.MatrixError as exc:
            messages.error(request, str(exc))
        else:
            if board_matrix.pending() is None:
                messages.success(
                    request, "Saved: done alone in initial setup mode, recorded as such."
                )
            else:
                messages.info(
                    request,
                    "Proposed. It takes effect when a second board member agrees (with a fresh "
                    "passkey or app check). The board has been told.",
                )
        return redirect("board_permissions")
    narrowed = board_matrix.current(request.user)
    waiting = board_matrix.pending()
    proposed = board_matrix.clean(waiting.payload.get("narrowed")) if waiting else None
    found = board_matrix.holders()
    columns = [
        {
            "key": key,
            "label": label,
            "people": len([p for p, u in found.get(key, ()) if u]),
        }
        for key, label in board_matrix.COLUMNS
    ]
    return render(
        request,
        "core/board_permissions.html",
        {
            "columns": columns,
            "areas": _rows(narrowed, proposed),
            "narrowed_count": len(narrowed),
            "waiting": waiting,
            "waiting_state": delayed.state(waiting) if waiting else None,
            "waiting_changes": board_matrix.changes(narrowed, proposed) if waiting else [],
            "history": board_matrix.history(),
            "can_change": policy.can(request.user, "board_permissions.change"),
            "fallback_days": board_matrix.fallback_days(),
            "fresh": fresh_mfa.is_fresh(request),
            "fresh_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "window_minutes": fresh_mfa.window_seconds(request) // 60,
            "setup_mode": setup_mode.status(),
        },
    )
