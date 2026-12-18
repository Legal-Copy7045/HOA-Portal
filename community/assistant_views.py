"""The help assistant's pages (D-ASSISTANT; ``community/assistant.py``).

``assistant``: the page (and, with ``?panel=1``, the side panel's inside, which
static/js/assistant.js opens from the floating button). Asking posts here, or
to ``assistant_ask`` from the panel (an HTML fragment back). Feedback is
accepted only for a question asked in this session.
"""

from __future__ import annotations

import datetime

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from community import assistant
from core import policy

SESSION_KEY = "assistant_asked"


def _context(request, **extra) -> dict:
    from community.rules import rule

    return {
        "assistant_state": assistant.state(request.user, request),
        "used_up_words": assistant.used_up_words(request.user),
        "keep_days": int(rule("assistant.keep_days") or 0),
        **extra,
    }


def _remember(request, answer) -> None:
    if answer.question_id:
        asked = [i for i in request.session.get(SESSION_KEY, []) if isinstance(i, int)]
        request.session[SESSION_KEY] = [*asked, answer.question_id][-20:]


def _ask(request):
    question = (request.POST.get("question") or "").strip()
    try:
        answer = assistant.ask(question, actor=request.user, request=request)
    except assistant.AssistantError as exc:
        return {"question": question, "refusal": str(exc)}
    _remember(request, answer)
    return {"question": question, "answer": answer}


@login_required
def assistant_page(request):
    policy.require(request.user, assistant.PERMISSION)
    if request.method == "POST":
        return render(request, "community/assistant/page.html", _context(request, **_ask(request)))
    if request.method != "GET":
        return HttpResponseNotAllowed(["GET", "POST"])
    if request.GET.get("panel") == "1":
        return render(request, "community/assistant/panel_body.html", _context(request))
    return render(request, "community/assistant/page.html", _context(request))


@login_required
@require_POST
def assistant_ask(request):
    """The panel's question: the question and its answer as an HTML fragment."""
    policy.require(request.user, assistant.PERMISSION)
    return render(request, "community/assistant/exchange.html", _context(request, **_ask(request)))


@login_required
@require_POST
def assistant_feedback(request, pk: int):
    policy.require(request.user, assistant.PERMISSION)
    if pk not in request.session.get(SESSION_KEY, []):
        raise Http404
    helpful = request.POST.get("helpful") == "yes"
    assistant.feedback(pk, helpful, actor=request.user, request=request)
    if request.headers.get("X-Assistant") == "1":
        return render(request, "community/assistant/thanks.html", {})
    return redirect("assistant")


@login_required
def assistant_asked(request):
    """Release B: what people asked in the last ``assistant.keep_days`` days,
    without who asked (the board), so the guides and documents can fill the
    gaps the assistant couldn't answer."""
    policy.require(request.user, "assistant.review")
    from community.models import AssistantQuestion, AssistantSynonym
    from community.rules import rule

    # Only the kept days, even if the daily purge hasn't run (Aikido 2026-12-17).
    keep = int(rule("assistant.keep_days") or 0)
    recent = AssistantQuestion.objects.filter(
        asked_at__gte=timezone.now() - datetime.timedelta(days=keep)
    )
    outcome = request.GET.get("outcome", "")
    rows = recent
    if outcome in AssistantQuestion.Outcome.values:
        rows = rows.filter(outcome=outcome)
    totals = dict.fromkeys(AssistantQuestion.Outcome.values, 0)
    for o in recent.values_list("outcome", flat=True):
        totals[o] = totals.get(o, 0) + 1
    return render(
        request,
        "community/assistant/asked.html",
        _context(
            request,
            rows=rows[:200],
            outcome=outcome,
            outcomes=AssistantQuestion.Outcome.choices,
            totals=totals,
            unhelpful=recent.filter(helpful=False).count(),
            synonyms=AssistantSynonym.objects.exclude(terms=""),
        ),
    )


@login_required
@require_POST
def assistant_synonym(request, pk: int):
    """Stop a learned word (or use it again): What people asked's list."""
    policy.require(request.user, "assistant.review")
    assistant.set_synonym(
        pk, stopped=request.POST.get("stopped") == "1", actor=request.user, request=request
    )
    return redirect("assistant_asked")
