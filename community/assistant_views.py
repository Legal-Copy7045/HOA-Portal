"""The help assistant's pages (D-ASSISTANT; ``community/assistant.py``).

``assistant``: the page (and, with ``?panel=1``, the side panel's inside, which
static/js/assistant.js opens from the floating button). Asking posts here, or
to ``assistant_ask`` from the panel (an HTML fragment back). Feedback is
accepted only for a question asked in this session.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime

from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.views.decorators.http import require_POST

from community import assistant, assistant_insights, assistant_mine, howtos
from core import policy

SESSION_KEY = "assistant_asked"
HELPERS_KEY = "assistant_asked_helpers"  # question id -> the helper that answered


def _context(request, **extra) -> dict:
    from community.rules import rule

    return {
        "can_send": assistant.can_send_to_board(request.user),
        "assistant_state": assistant.state(request.user, request),
        "used_up_words": assistant.used_up_words(request.user),
        "keep_days": int(rule("assistant.keep_days") or 0),
        **extra,
    }


# This session's conversation, kept only in the person's own session so they
# can send it to the board themselves (owner 2026-12-18): their own words and
# the answers shown, never stored anywhere else.
HISTORY_KEY = "assistant_history"
HISTORY_KEEP = 6
LAST_KEY = "assistant_last_number"


def _answer_text(answer) -> str:
    if answer.outcome == "failed" and not (answer.near or answer.board_mode):
        return "(The help assistant couldn't answer just then.)"
    lines = []
    if answer.summary:
        lines.append(answer.summary)
    for steps in answer.steps:
        lines.append(f"{steps.title}:\n{steps.text}")
    lines += [f"{task}: {who}." for task, who in answer.others]
    lines += [f"{q.label}: {q.text}" for q in answer.given]
    # Named, not copied out, as in the answer itself (D-ASSISTANT-SOURCES).
    lines += [f"Source: {q.label}" for q in answer.sources]
    for mine in (answer.mine, answer.budget):
        if mine is not None:
            # A home's own heading is its address.
            lines.append("One home" if mine.intent == "home" else mine.heading)
            lines += [BOARD_FIGURES] if mine.board else [line.text for line in mine.lines]
    if answer.near:
        lines.append("Not found. The closest steps: " + "; ".join(s.title for s in answer.near))
    if answer.board_mode:
        lines.append(f"The steps are in {answer.board_mode}.")
    if not lines:
        lines.append("Not found in the Help guide or the community's documents.")
    return "\n".join(lines)[:1500]


# In place of the board's own figures in a conversation sent as a request (D-ASSISTANT-LOOKUPS).
BOARD_FIGURES = "(What the portal showed isn't copied here.)"


def _remember(request, question, answer) -> int | None:
    """Keep this exchange for "Send this question to the board". Nothing is
    kept when the board keeps no questions (assistant.keep_days 0): no send
    link then, only Ask the board (Aikido PR 217)."""
    if answer.question_id:
        asked = [i for i in request.session.get(SESSION_KEY, []) if isinstance(i, int)]
        asked = request.session[SESSION_KEY] = [*asked, answer.question_id][-20:]
        # Who answered, for a rating given after the person chose another helper (#615).
        helpers = request.session.get(HELPERS_KEY, {})
        with contextlib.suppress(Exception):  # a count never costs someone their answer
            helpers[str(answer.question_id)] = assistant_insights.helper_for(request.user, request)
        request.session[HELPERS_KEY] = {k: v for k, v in helpers.items() if int(k) in asked}
    from community.rules import rule

    # The board's "keep no questions" is honoured first (0.132.0 Aikido low): an
    # about-me question never skips clearing a conversation kept before the change.
    if int(rule("assistant.keep_days") or 0) <= 0:
        request.session.pop(HISTORY_KEY, None)
        return None
    if answer.outcome in ("about_me", "playful"):
        return None  # release 0.132.0 review BUG-005: nothing for the board in it
    access = _access(request)
    history = _kept_history(request, access)
    # Counted over every exchange, also one from other access: a number is never used
    # twice, or a Send form opened before would carry another conversation.
    n = 1 + max(
        [h.get("n", 0) for h in request.session.get(HISTORY_KEY, []) if isinstance(h, dict)]
        + [request.session.get(LAST_KEY, 0)]
    )
    request.session[LAST_KEY] = n
    history.append({"n": n, "q": question[:500], "a": _answer_text(answer), "s": access})
    request.session[HISTORY_KEY] = history[-HISTORY_KEEP:]
    return n


def _ask(request):
    question = (request.POST.get("question") or "").strip()
    try:
        answer = assistant.ask(
            question,
            actor=request.user,
            request=request,
            documents=request.POST.get("documents") == "1",
        )
    except assistant.AssistantError as exc:
        return {"question": question, "refusal": str(exc)}
    answer.serious = assistant.serious(question)
    n = _remember(request, question, answer)
    return {"question": question, "answer": answer, "exchange_n": n}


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
def helper_save(request):
    """My profile -> Your helper (D-HELPERS): this login's own helper, or "keep" from the
    first-use question in the panel. A display choice for the person themselves only."""
    from django.contrib import messages
    from django.http import JsonResponse
    from django.urls import reverse
    from django.utils.http import url_has_allowed_host_and_scheme

    from community import helpers
    from core import features

    policy.require(request.user, assistant.PERMISSION)
    if not features.enabled(assistant.FEATURE, request):
        raise Http404
    keep = request.POST.get("keep") == "1"
    if keep:
        helpers.keep(request.user)
    else:
        key = request.POST.get("helper", "")
        key = "" if key == "default" else key
        try:
            helpers.set_personal(request.user, key)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect(reverse("my_profile") + "#helper")
        messages.success(
            request, f"Saved. {helpers.chosen(request.user).name} will help you from now on."
        )
    if request.headers.get("X-Requested-With") == "fetch":
        return JsonResponse({"ok": True})
    nxt = request.POST.get("next", "")
    if (
        keep
        and nxt
        and url_has_allowed_host_and_scheme(nxt, {request.get_host()}, request.is_secure())
    ):
        return redirect(nxt)
    return redirect(reverse("my_profile") + "#helper")


@login_required
def about_acorn(request):
    """About Acorn (owner 2026-12-18: "Create an About Acorn page in the help"): who he is,
    what he reads, what goes to the AI, what is kept and for how long, his limits and his
    looks. The small print that used to sit in his welcome."""
    policy.require(request.user, assistant.PERMISSION)
    from comms import sms_helper
    from community import acorn_looks, acorn_weather
    from core import features

    if not features.enabled(assistant.FEATURE, request):
        raise Http404
    return render(
        request,
        "community/assistant/about.html",
        _context(
            request,
            limits=assistant.limits(),
            reads_manuals=policy.BOARD in policy.roles_for(request.user).groups,
            look_words=acorn_looks.about_me(request),
            # D-ACORN-WEATHER: whether the helper may mention the weather.
            weather_on=acorn_weather.on(),
            by_text=sms_helper.available(request),  # D-SMS-HELPER
        ),
    )


@login_required
@require_POST
def assistant_ask(request):
    """The panel's question: the question and its answer as an HTML fragment. The fragment is
    also kept in the person's own session so the conversation follows them from page to page
    (D-ASSISTANT-CARRY, owner 2026-12-18)."""
    policy.require(request.user, assistant.PERMISSION)
    response = render(
        request, "community/assistant/exchange.html", _context(request, **_ask(request))
    )
    _carry(request, response.content.decode())
    return response


# The conversation follows the person from page to page (owner 2026-12-18: "Navigating to a new
# page, Acorn loses the conversation ... can his conversation remain current and open through
# the session?"): each exchange as the portal drew it, in the person's own session only (like
# HISTORY_KEY), the last CARRY_KEEP, gone when they sign out or the session ends (the daily
# purge). Nothing is carried when the board keeps no questions (assistant.keep_days 0).
CARRY_KEY = "assistant_convo"
CARRY_SCOPE_KEY = "assistant_convo_scope"
CARRY_KEEP = 6
CARRY_MAX = 60_000  # characters in all
# Feature switches whose cards a carried conversation can hold (catch-up #268).
CARRY_FEATURES = (
    "vendor_reviews",
    "owner_budget",
    # D-ASSISTANT-LOOKUPS
    "owner_finance_dashboard",
    "finance_insights",
    "reserves",
    "votes",
    "elections",
    "surveys",
)  # and the switches of assistant_mine.PAGES


def _stable(value):
    """``value`` with every set in order: a set of words prints in another order after
    each restart of the portal."""
    if isinstance(value, (set, frozenset)):
        return sorted((_stable(v) for v in value), key=repr)
    if dataclasses.is_dataclass(value):
        return [(f.name, _stable(getattr(value, f.name))) for f in dataclasses.fields(value)]
    if isinstance(value, dict):
        return sorted(((repr(k), _stable(v)) for k, v in value.items()), key=repr)
    if isinstance(value, (list, tuple)):
        return [_stable(v) for v in value]
    return value


def _access(request) -> str:
    """What the person may see right now, whichever helper answers: an exchange kept for
    Send to the board is shown and sent only while this is unchanged."""
    import hashlib

    from core import features, navigation
    from payments.services import online_payments_enabled

    parts = (
        _stable(policy.roles_for(request.user)),
        # Board permissions can change what a role may do (#571).
        tuple(howtos.may_take(request.user)),
        # The steps of a how-to go with its switch too (D-ASSISTANT-HOWTO).
        tuple(features.enabled(key, request) for key in (*CARRY_FEATURES, *howtos.switches())),
        tuple(features.url_name_enabled(p, request) for p in assistant_mine.PAGES),
        # Nor steps to pay once no payment can be taken (no usable key).
        online_payments_enabled(request),
        _stable(navigation.mode_flips(request)),
    )
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _kept_history(request, access: str) -> list[dict]:
    rows = [h for h in request.session.get(HISTORY_KEY, []) if isinstance(h, dict)]
    return [h for h in rows if h.get("s") == access]


def _scope(request) -> str:
    """What the person may see right now (their roles: homes, accounts, offices, committees,
    a preview). A carried answer about their account is only replayed while this is unchanged
    (Aikido, PR 263): after a sale, a removed household member or a role change the carried
    conversation is dropped, never shown from before the change. The switches of the features
    a carried card can show (vendor reviews, the owners' budget; catch-up #268) and the
    person's own flips of the Homeowner/Board Mode switch (catch-up #270) are part of it too.
    The helper who answered is part of it too (owner report 2026-12-19): yesterday's Lilly
    answers, with Lilly's drawing, must not show under today's Duncan, nor Rusty's under a
    newly picked Hazel."""
    import hashlib

    from community import helpers

    v = helpers.visit(request)
    parts = (_access(request), v.key, v.art)
    return hashlib.sha256(repr(parts).encode()).hexdigest()


def _forget(session) -> None:
    session.pop(CARRY_KEY, None)
    session.pop(CARRY_SCOPE_KEY, None)


def _carry(request, fragment: str) -> None:
    from community.rules import rule

    if int(rule("assistant.keep_days") or 0) <= 0:
        _forget(request.session)
        return
    scope = _scope(request)
    if request.session.get(CARRY_SCOPE_KEY) != scope:
        _forget(request.session)
    kept = [f for f in request.session.get(CARRY_KEY, []) if isinstance(f, str)]
    kept = [*kept, fragment][-CARRY_KEEP:]
    while len(kept) > 1 and sum(map(len, kept)) > CARRY_MAX:
        kept.pop(0)
    request.session[CARRY_KEY] = kept
    request.session[CARRY_SCOPE_KEY] = scope


def carried(request) -> list[str]:
    """This session's conversation so far (fragments this portal rendered), for the panel."""
    session = getattr(request, "session", None)
    if session is None:
        return []
    from community.rules import rule

    if int(rule("assistant.keep_days") or 0) <= 0:
        # Keeping nothing means nothing stays stored either (Aikido, PR 263): a conversation
        # carried before the board set 0 is dropped now, so it can't come back if they raise it.
        _forget(session)
        return []
    if CARRY_KEY not in session:
        return []
    if session.get(CARRY_SCOPE_KEY) != _scope(request):
        _forget(session)
        return []
    return [f for f in session.get(CARRY_KEY, []) if isinstance(f, str)]


@login_required
@require_POST
def assistant_feedback(request, pk: int):
    policy.require(request.user, assistant.PERMISSION)
    if pk not in request.session.get(SESSION_KEY, []):
        raise Http404
    helpful = request.POST.get("helpful") == "yes"
    helper = request.session.get(HELPERS_KEY, {}).get(str(pk), "")
    assistant.feedback(pk, helpful, actor=request.user, helper=helper, request=request)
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
    elif outcome == "unanswered":  # what Helper insights counts (#378 SIR-505)
        rows = rows.filter(outcome__in=assistant_insights.GAPS)
    # A topic from Helper insights' "Worth a look" (D-HELPER-INSIGHTS).
    topic = request.GET.get("topic", "")
    if topic in assistant_insights.TOPIC_LABELS:
        rows = rows.filter(topic=topic)
        if request.GET.get("rated") == "unhelpful":
            rows = rows.filter(helpful=False)
    texted = request.GET.get("by") == "text"  # D-SMS-HELPER
    if texted:
        rows = rows.filter(by_text=True)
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
            texted=texted,
            texts=recent.filter(by_text=True).count(),
            topic_label=assistant_insights.TOPIC_LABELS.get(topic, ""),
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


@login_required
def assistant_send(request, pk: int):
    n = pk
    """Send a question (and, if the person ticks it, this conversation) to the
    board as their own "Ask the board" request (owner 2026-12-18). The person
    sees exactly what goes and sends it themselves; the AI sends nothing."""
    from django.contrib import messages
    from django.urls import reverse

    policy.require(request.user, assistant.PERMISSION)
    from community.rules import rule

    if int(rule("assistant.keep_days") or 0) <= 0:
        # 0.132.0 Aikido low: the board switched to keeping no questions after this
        # conversation was kept; it is dropped, never shown or sent.
        request.session.pop(HISTORY_KEY, None)
        raise Http404
    history = _kept_history(request, _access(request))
    upto = [h for h in history if h.get("n", 0) <= n]
    if not upto or upto[-1].get("n") != n or not assistant.can_send_to_board(request.user):
        raise Http404
    lots = assistant.send_lots(request.user)
    message = upto[-1]["q"]
    # Included unless they untick it (owner 2026-12-18: "acorn convo should be included by
    # default"); they still see what it adds before sending.
    include = True
    error = ""
    inline = request.headers.get("X-Assistant") == "1"
    if request.method == "POST":
        message = (request.POST.get("message") or "").strip()
        include = request.POST.get("include") == "1"
        lot_id = request.POST.get("lot") or (str(lots[0].pk) if len(lots) == 1 else "")
        lot = next((x for x in lots if str(x.pk) == lot_id), None)
        if lot is None:
            error = "Choose which home this is about."
        else:
            try:
                made = assistant.send_to_board(
                    message,
                    upto if include else [],
                    lot=lot,
                    actor=request.user,
                    request=request,
                )
            except assistant.AssistantError as exc:
                error = str(exc)
            else:
                # Helper insights (D-HELPER-INSIGHTS): a count by the question's topic.
                assistant_insights.record_sent(str(upto[-1].get("q") or ""))
                if inline:
                    # Inside Acorn's panel: a line saying it went, with a link to the request.
                    response = render(
                        request, "community/assistant/sent_inline.html", {"made": made}
                    )
                    patch_cache_control(response, private=True, no_store=True)
                    return response
                messages.success(request, "Sent to the board. You'll see their answer here.")
                return redirect(reverse("request_detail", args=[made.pk]))
    elif request.method != "GET":
        return HttpResponseNotAllowed(["GET", "POST"])
    shown, left_out = assistant.fit_conversation(message, upto)
    response = render(
        request,
        "community/assistant/send_inline.html" if inline else "community/assistant/send.html",
        {
            "n": n,
            "message": message,
            "include": include,
            "conversation": shown,
            "left_out": left_out,
            "lots": lots,
            "error": error,
        },
    )
    # The page shows the person's questions and answers: never kept by the
    # browser for Back after sign-out on a shared device (Aikido PR 217).
    patch_cache_control(response, private=True, no_store=True)
    return response


@login_required
def helper_insights(request):
    """Helper insights (D-HELPER-INSIGHTS, owner 2026-12-18): which helper
    people use, what they ask, how well it answers and what it costs, as
    counts only. A System administration page (``system.helper_insights``)."""
    policy.require(request.user, assistant_insights.PERMISSION)
    try:
        days = int(request.GET.get("days") or 30)
    except ValueError:
        days = 30
    data = assistant_insights.insights(request.user, days)
    response = render(request, "community/assistant/insights.html", data)
    patch_cache_control(response, private=True, no_store=True)
    return response


def _already_answered(request, form: dict, back: str):
    """Someone answered it first. The same answer again is done; another one opens the guide's
    form for the answer there, with what was typed under it, so no words are lost (#378)."""
    from django.contrib import messages
    from django.urls import reverse

    from community import community_guide as cg
    from community import guide_catalogue as catalogue

    guidance = form["kind"] == "guidance"
    entry = cg.answer_to(form["question"], guidance=guidance)
    # As the guide saves it: a form sends its line breaks as two characters.
    typed = form["answer"].replace("\r\n", "\n").strip()
    # Every wording sent with it too, so none of the group comes up as unanswered again.
    wordings = (entry.wordings or "").splitlines() if entry else []
    before = len(wordings)
    known = {cg._as_saved(w) for w in [entry.question if entry else "", *wordings]}
    for line in [form["question"], *(form.get("wordings") or "").splitlines()]:
        if line.strip() and cg._as_saved(line) not in known:
            known.add(cg._as_saved(line))
            wordings.append(line.strip())
    said = cg.answered_words(form["question"])
    if not typed or (entry is not None and typed in entry.note and len(wordings) == before):
        messages.info(request, said)
        return redirect(back + "#unanswered")
    if entry is None:
        # An answer where there is guidance, or the other way round: never joined, as owners
        # read one and not the other. The form keeps what was typed and says what to do.
        response = render(
            request,
            "community/community_guide/answer_form.html",
            {
                "item": None,
                "form": form,
                "error": f"{said} Nothing is saved yet.".strip(),
                "match": None,
                "sections": [*catalogue.SECTIONS, catalogue.QA_SECTION],
                "check_choices": cg.CHECK_CHOICES,
                "history": [],
                "form_action": reverse("community_guide_answer"),
            },
            status=409,
        )
        patch_cache_control(response, private=True, no_store=True)
        return response
    response = render(
        request,
        "community/community_guide/answer_form.html",
        {
            "item": cg.get_item(entry.key),
            "form": {
                "question": entry.question,
                "answer": entry.note if typed in entry.note else f"{entry.note}\n\n{typed}",
                # Not cut: with too many, saving says so and the board picks.
                "wordings": "\n".join(wordings),
                "section": entry.section,
                "runner": entry.runner,
                "link": entry.link,
                "check_months": str(entry.check_months),
                "count": "",
                "kind": form["kind"],
            },
            "error": "This question was answered in the meantime. Nothing is saved yet: that "
            "answer is below, with yours under it. Keep what is right, then save, or cancel.",
            "match": None,
            "sections": [*catalogue.SECTIONS, catalogue.QA_SECTION],
            "check_choices": cg.CHECK_CHOICES,
            "history": [],
            "form_action": reverse("community_guide_answer", args=[entry.key]),
        },
        status=409,
    )
    patch_cache_control(response, private=True, no_store=True)
    return response


@login_required
@require_POST
def helper_insights_answer(request):
    """Teach the helper in one step from Helper insights (owner 2026-12-20: "help easily
    tune the AI with topics that get asked. It has to be easy"): a group of questions it
    couldn't answer, answered right there, becomes a Community guide question and answer
    with those wordings, which the helper reads from then on. The sysadmin page's action,
    for who may also edit the guide (the board): ``community_guide.save_answer`` checks
    and audits it as the guide's own form does."""
    from django.contrib import messages
    from django.urls import reverse

    from community import community_guide as cg
    from community import guide_catalogue as catalogue

    policy.require(request.user, assistant_insights.PERMISSION)
    policy.require(request.user, cg.EDIT)
    form = {
        # Acorn keeps questions up to 300 characters; the guide's question is shorter, and
        # is_answered compares the same cut, so the group leaves the list once answered.
        "question": request.POST.get("question", "").strip()[: cg.MAX_QUESTION].strip(),
        "answer": request.POST.get("answer", ""),
        "wordings": request.POST.get("wordings", ""),
        "section": "qa",
        "runner": "",
        "link": "",
        "check_months": "12",
        "count": "",
        # "Exact answer" or "Guidance for Acorn" (D-ACORN-GUIDANCE, owner 2026-12-21).
        "kind": "guidance" if request.POST.get("kind") == "guidance" else "answer",
    }
    guidance = form["kind"] == "guidance"
    try:
        days = int(request.POST.get("days") or 30)
    except ValueError:
        days = 30
    back = reverse("helper_insights") + (
        f"?days={days}" if days in assistant_insights.PERIODS and days != 30 else ""
    )
    # Already answered (a second Save, or another board member first): never a second
    # live answer to one question (stand-in review SIR-003/502).
    if form["question"].strip() and cg.is_answered(form["question"]):
        return _already_answered(request, form, back)
    try:
        cg.save_answer(
            None,
            question=form["question"],
            answer=form["answer"],
            wordings=form["wordings"],
            actor=request.user,
            request=request,
            refuse_answered=True,
            guidance=guidance,
        )
    except cg.AlreadyAnswered:
        return _already_answered(request, form, back)
    except cg.GuideError as exc:
        # The guide's own form, filled in as typed, says what to change: nothing is lost.
        response = render(
            request,
            "community/community_guide/answer_form.html",
            {
                "item": None,
                "form": form,
                "error": str(exc),
                "match": None,
                "sections": [*catalogue.SECTIONS, catalogue.QA_SECTION],
                "check_choices": cg.CHECK_CHOICES,
                "history": [],
                # Sent again, it goes to the guide's own form, which keeps every field.
                "form_action": reverse("community_guide_answer"),
            },
            status=400,
        )
        patch_cache_control(response, private=True, no_store=True)
        return response
    if guidance:
        messages.success(
            request,
            "Guidance saved to the Community guide. The helper follows it for questions like "
            "this from now on.",
        )
        return redirect(back + "#unanswered")
    messages.success(request, "Saved to the Community guide. The helper answers it from now on.")
    for w in cg.warnings(form["answer"]):
        messages.warning(request, w)
    return redirect(back + "#unanswered")
