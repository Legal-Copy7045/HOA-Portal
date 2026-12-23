"""Security level (D111), delayed-with-notice actions and initial setup mode
(D112) pages.

* ``security_level``: every staff role sees the level, its presets, what is
  always two people, waiting changes and the history; a board member raises
  it or proposes lowering it (POST).
* ``delayed_action``: a board member agrees to or cancels one waiting action.
* ``setup_mode``: its state and history; a board member ends it early (POST),
  or asks to reopen it (POST ``action=reopen``), which a different board
  member agrees to or cancels here (``delayed_action``; D-SETUPREOPEN).
* ``setup_mode_reenter``: a sysadmin enters it again, only where demo data is
  allowed (404 elsewhere), with a fresh second factor. Under ``/ops/`` so it
  is refused while demo-switched.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core import (
    approval_rules,
    delayed,
    demo_mode,
    fresh_mfa,
    policy,
    security_level,
    setup_mode,
    sole_board,
)


@login_required
def security_level_page(request):
    policy.require(request.user, "security.view")
    if request.method == "POST":
        policy.require(request.user, "security.change_level")
        try:
            outcome, _row = security_level.change(
                level=(request.POST.get("level") or "").strip(),
                actor=request.user,
                request=request,
            )
        except security_level.SecurityLevelError as exc:
            messages.error(request, str(exc))
        else:
            if outcome == "raised":
                messages.success(request, f"Security level raised to {security_level.label()}.")
            elif security_level.pending_lowering() is None:
                messages.success(
                    request,
                    f"Security level lowered to {security_level.label()}: done alone in "
                    "initial setup mode.",
                )
            else:
                messages.info(
                    request,
                    "Proposed. A second board member agrees (with a fresh passkey or app "
                    "check), then it takes effect after 7 days' notice to the board.",
                )
        return redirect("security_level")
    delayed.apply_due()
    level = security_level.current()
    notices = delayed.recent()
    # 0.91.0 (D204): a waiting notice can go on the board agenda.
    from governance import record_sources

    offers = record_sources.put_offers(
        request.user, "approval_notice", [n.action for n in notices if n.is_open]
    )
    for n in notices:
        n.put = offers.get(n.action.pk)
    return render(
        request,
        "core/security_level.html",
        {
            "level": level,
            "label": security_level.label(level),
            "levels": [(k, security_level.LABELS[k]) for k in security_level.LEVELS],
            "presets": security_level.PRESET_WORDS,
            "rules": approval_rules.summary(),
            "unchanged": security_level.UNCHANGED,
            "history": security_level.history(),
            "notices": notices,
            "can_change": policy.can(request.user, "security.change_level"),
            "can_cancel": policy.can(request.user, "delayed.cancel"),
            "fresh": fresh_mfa.is_fresh(request),
            "fresh_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "window_minutes": fresh_mfa.window_seconds(request) // 60,
            "setup_mode": setup_mode.status(),
        },
    )


@login_required
@require_POST
def delayed_action(request, pk, decision):
    policy.require(request.user, "delayed.cancel")
    from core.models import DelayedAction

    action = DelayedAction.objects.filter(pk=pk).first()
    if action is None or decision not in ("agree", "cancel"):
        raise Http404
    try:
        if decision == "agree":
            after = delayed.agree(action, actor=request.user, request=request)
            if after.state == delayed.FAILED:
                # Agreed, but it could not be carried out (#452): say why.
                why = getattr(after.ended, "note", "") or "It could not be carried out."
                messages.error(request, f"Not done: {why}")
            else:
                messages.success(request, "Agreed.")
        else:
            delayed.cancel(
                action, actor=request.user, request=request, note=request.POST.get("note", "")
            )
            messages.success(request, "Canceled: nothing was changed.")
    except delayed.DelayedError as exc:
        messages.error(request, str(exc))
    url = delayed._url(action)
    return redirect(url or "security_level")


@login_required
def setup_mode_page(request):
    policy.require(request.user, "security.view")
    if request.method == "POST" and request.POST.get("action") == "reopen":
        # D-SETUPREOPEN: one board member asks; a different one agrees.
        try:
            setup_mode.request_reopen(
                actor=request.user, request=request, reason=request.POST.get("reason", "")
            )
        except setup_mode.SetupModeError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                "Asked. Setup mode reopens when a different board member agrees; the board "
                "has been told.",
            )
        return redirect("setup_mode")
    if request.method == "POST":
        try:
            setup_mode.end_early(actor=request.user, request=request)
        except setup_mode.SetupModeError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Initial setup mode has ended. Two-person rules apply.")
        return redirect("setup_mode")
    delayed.apply_due()
    pending = setup_mode.pending_reopen()
    return render(
        request,
        "core/setup_mode.html",
        {
            "status": setup_mode.status(),
            "history": setup_mode.history(),
            "solo": setup_mode.solo_history(),
            "can_end": policy.can(request.user, "setup_mode.end"),
            "can_reopen": policy.can(request.user, "setup_mode.reopen")
            and not demo_mode.switched(request),
            "can_decide": policy.can(request.user, "delayed.cancel"),
            "pending": pending,
            "pending_expires": delayed.expires_at(pending) if pending is not None else None,
            # Not policy.can: no operations permission is asked on this page,
            # so it stays open to a switched demo persona (D97); the button
            # posts under /ops/, which is refused while switched.
            "can_reenter": setup_mode.reentry_allowed()
            and policy.is_sysadmin(request.user)
            and not demo_mode.switched(request),
            "fresh": fresh_mfa.is_fresh(request),
            "fresh_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "banner": setup_mode.BANNER,
        },
    )


@login_required
@require_POST
def setup_mode_reenter(request):
    policy.require(request.user, "setup_mode.reenter")
    if not setup_mode.reentry_allowed():
        raise Http404
    try:
        setup_mode.reenter(
            actor=request.user, request=request, reason=request.POST.get("reason", "")
        )
    except setup_mode.SetupModeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Initial setup mode is on again.")
    return redirect("setup_mode")


@login_required
def sole_board_page(request):
    """The steps a sole board member completed alone (D177): date, area,
    action and lot number, no personal data; the next board member
    acknowledges them here (POST)."""
    policy.require(request.user, "sole_board.view")
    if request.method == "GET" and "confirm" in request.GET:
        # The banner's link (on every page, so it asks no question itself).
        from core import fresh_mfa
        from core.middleware import _safe_back

        back = _safe_back(request, request.GET["confirm"]) or reverse("sole_board")
        return redirect(
            back if fresh_mfa.is_fresh(request) else fresh_mfa.prompt_url(request, back)
        )
    if request.method == "POST":
        if sole_board.acknowledge(request.user, request=request) is not None:
            messages.success(request, "Acknowledged. The list stays here for reference.")
        return redirect("sole_board")
    return render(
        request,
        "core/sole_board.html",
        {
            "rows": sole_board.history(),
            "pending": sole_board.unacknowledged(request.user),
            "holds": sole_board.holds(),
            "applies": sole_board.applies(request.user),
            "banner": sole_board.BANNER,
        },
    )
