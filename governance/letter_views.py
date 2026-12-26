"""The Annual Board Letter pages (D128): board only (``letter.manage``).

It is one type of board letter (D-LETTER-TYPES, owner 2026-12-22): the Board
letters page lists it, and New letter there leads to the start page here.

Owners read the published letter in Documents ("Annual letters") and on
their dashboard; they never open these pages.
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import approval_rules, background, features, policy
from governance import letter_draft, letter_facts
from governance import presidents_letter as service
from governance.models_letter import (
    ApprovalDecision,
    LetterState,
    LetterTone,
    PresidentsLetter,
)


def _letter(request, pk) -> PresidentsLetter:
    policy.require(request.user, "letter.manage")
    return get_object_or_404(PresidentsLetter.objects.unscoped("letter: board letters"), pk=pk)


@login_required
def presidents_letters(request):
    policy.require(request.user, "letter.manage")
    error = skip_error = skip_reason = ""
    if request.method == "POST" and request.POST.get("skip") == "1":
        skip_reason = request.POST.get("reason", "")
        try:
            year = int(request.POST.get("fiscal_year", ""))
        except ValueError:
            year = 0
        try:
            service.skip_year(year, reason=skip_reason, actor=request.user, request=request)
        except service.LetterError as exc:
            skip_error = str(exc)
        else:
            messages.success(
                request, f"The {year} letter is marked as not being sent. Nothing will ask for it."
            )
            return redirect("presidents_letters")
    elif request.method == "POST" and request.POST.get("unskip"):
        try:
            year = int(request.POST.get("unskip", ""))
        except ValueError:
            year = 0
        try:
            service.unskip_year(year, actor=request.user, request=request)
        except service.LetterError as exc:
            skip_error = str(exc)
        else:
            messages.success(request, f"The {year} letter is being sent after all.")
            return redirect("presidents_letters")
    elif request.method == "POST":
        try:
            year = int(request.POST.get("fiscal_year", ""))
        except ValueError:
            year = 0
        try:
            letter = service.start(year, actor=request.user, request=request)
        except service.LetterError as exc:
            error = str(exc)
        else:
            return redirect("presidents_letter", pk=letter.pk)
    latest = letter_facts.latest_closed_year()
    skipped = service.skipped_years()
    started = set(
        PresidentsLetter.objects.unscoped("annual board letter: board letters").values_list(
            "fiscal_year", flat=True
        )
    )
    return render(
        request,
        "governance/presidents_letters.html",
        {
            "skipped": [s for _y, s in sorted(skipped.items(), reverse=True)],
            "started": started,
            "skip_years": _skip_years(skipped),
            "skip_error": skip_error,
            "skip_reason": skip_reason,
            # A year marked as not sent is not offered until it is sent after all.
            "years": [
                {"year": y, "started": y in started}
                for y in letter_facts.year_choices()
                if y not in skipped
            ],
            "other_type": _other_type(request),
            "default_year": latest,
            "latest_closed": latest if latest is not None and service.year_closed(latest) else None,
            "error": error,
        },
    )


def _other_type(request) -> bool:
    """May this person also write a letter to a person or company here?"""
    return features.enabled("esign", request) and policy.can(request.user, "letters.write")


def _skip_years(skipped: dict) -> list[int]:
    """Years the board may mark as not sending: ended, not published, not
    already skipped."""
    published = set(
        PresidentsLetter.objects.unscoped("skip years: board letters")
        .filter(state=LetterState.PUBLISHED)
        .values_list("fiscal_year", flat=True)
    )
    return [y for y in letter_facts.year_choices() if y not in published and y not in skipped]


def _context(request, letter: PresidentsLetter, **extra) -> dict:
    found = service.unverified(letter) if letter.body else []
    person, office = service.signer(letter)
    published = (
        getattr(letter, "published", None) if letter.state == LetterState.PUBLISHED else None
    )
    run = service.draft_run(letter) if policy.can(request.user, "letter.manage") else None
    skip = service.skip_for(letter.fiscal_year)
    return {
        "letter": letter,
        "sheet": letter_facts.for_page(letter.facts),
        "unverified": found,
        "preview": letter_draft.highlighted(letter.body, found),
        "missing_headings": letter_draft.missing_headings(letter.body) if letter.body else [],
        "signer": person,
        "signer_office": office,
        "signature": service.signature(letter),
        "president": service.president(),
        "board_people": service.board_people(),
        "approvals": letter.approvals.select_related("decided_by"),
        "approval": service.current_approval(letter),
        "ai_available": service.ai_available(),
        "tones": LetterTone.choices,
        "lengths": letter_draft.LENGTHS,
        "headings": letter_draft.HEADINGS,
        "published": published,
        "verified": service.verify(published) if published else None,
        # The sender too, when the approval rule lets them finish alone
        # (setup mode, a one-person rule; CodeRabbit sweep). The service
        # still checks the fallback and the fresh check.
        "can_approve": policy.can(request.user, "letter.approve")
        and (
            letter.sent_for_approval_by_id != request.user.pk
            or approval_rules.starter_could_finish(
                service.APPROVE_RULE, request.user, started_at=letter.sent_for_approval_at
            )
        ),
        "sender_may_approve": approval_rules.starter_may_approve(service.APPROVE_RULE),
        "is_signer": person is not None and person.user_id == request.user.pk,
        "year_closed": service.year_closed(letter.fiscal_year),
        "skip": skip,
        "editable": letter.state != LetterState.PUBLISHED and skip is None,
        "draft_run": background.shown(run),
        "draft_busy": bool(run and not run.finished),
        "run_key": background.form_token(),
        **extra,
    }


@login_required
def presidents_letter(request, pk):
    letter = _letter(request, pk)
    return render(request, "governance/presidents_letter.html", _context(request, letter))


ACTIONS = (
    "facts",
    "refresh",
    "approve_facts",
    "draft",
    "save",
    "signer",
    "send",
    "decide",
    "skip",
    "unskip",
)


def _refuse_if_changed(letter, post) -> None:
    """Each form carries when the letter it shows was last changed: a step from a page
    opened before someone else's edit never approves, sends or replaces that edit."""
    seen = post.get("seen", "")
    if seen and seen != letter.updated_at.isoformat():
        raise service.LetterError(service.CHANGED_MESSAGE)


@login_required
@require_POST
def presidents_letter_action(request, pk, action):
    letter = _letter(request, pk)
    if action not in ACTIONS:
        raise Http404
    post, user = request.POST, request.user
    try:
        _refuse_if_changed(letter, post)
        if action == "facts":
            values, removed = {}, []
            for section in letter.facts.get("sections", []):
                for item in section.get("items", []):
                    key = item["key"]
                    if post.get(f"drop-{key}"):
                        removed.append(key)
                    elif f"v-{key}" in post:
                        value = post.get(f"v-{key}", "")
                        # A fact the records cannot give keeps its note until someone
                        # types it (0.114 review BUG-001).
                        if value.strip() or not letter_facts.unavailable(item):
                            values[key] = value
            service.save_facts(letter, values=values, removed=removed, actor=user, request=request)
            messages.success(request, "Facts sheet saved. Approve it before drafting.")
        elif action == "refresh":
            service.refresh_facts(letter, actor=user, request=request)
            messages.success(request, "Facts sheet computed again from the books and records.")
        elif action == "approve_facts":
            service.approve_facts(letter, actor=user, request=request)
            messages.success(request, "Facts sheet approved: you can draft the letter now.")
        elif action == "draft" and post.get("use_ai") == "1" and service.ai_available():
            # Gemini can take a minute and a half: the worker writes the
            # draft while this page shows its status (owner 2026-12-04).
            try:
                length = int(post.get("length_words", "600"))
            except ValueError:
                length = 0
            page = reverse("presidents_letter", args=[letter.pk])
            _, created = service.queue_draft(
                letter,
                tone=post.get("tone", ""),
                length_words=length,
                notes=post.get("notes", ""),
                actor=user,
                press=background.token_from(request),
                page=page,
            )
            if created:
                messages.success(request, "The draft is being written: see its status below.")
            return redirect(f"{page}#draft-run")
        elif action == "draft":
            try:
                length = int(post.get("length_words", "600"))
            except ValueError:
                length = 0
            result = service.draft(
                letter,
                tone=post.get("tone", ""),
                length_words=length,
                notes=post.get("notes", ""),
                use_ai=post.get("use_ai") == "1",
                actor=user,
                request=request,
            )
            if result["source"] == "ai":
                messages.success(request, "Draft written with AI from the facts sheet. Check it.")
            elif result["fallback"]:
                messages.warning(
                    request,
                    f"{result['fallback']} The draft was written from the facts sheet instead.",
                )
            else:
                messages.success(request, "Draft written from the facts sheet.")
        elif action == "save":
            found = service.save_text(
                letter,
                title=post.get("title", ""),
                body=post.get("body", ""),
                actor=user,
                request=request,
            )
            if found:
                messages.warning(
                    request,
                    "Saved. Numbers not in the facts sheet are marked: " + ", ".join(found[:6]),
                )
            else:
                messages.success(request, "Saved.")
        elif action == "signer":
            try:
                person_id = int(post.get("person", ""))
            except ValueError:
                person_id = 0
            service.choose_signer(letter, person_id=person_id, actor=user, request=request)
            messages.success(request, "Signer chosen.")
        elif action == "send":
            service.send_for_approval(letter, actor=user, request=request)
            messages.success(request, "Sent to the board for approval.")
        elif action == "skip":
            service.skip_year(
                letter.fiscal_year, reason=post.get("reason", ""), actor=user, request=request
            )
            messages.success(
                request, "Marked as not being sent this year. Nothing will ask for it."
            )
        elif action == "unskip":
            service.unskip_year(letter.fiscal_year, actor=user, request=request)
            messages.success(request, "The letter is being sent after all: carry on below.")
        elif action == "decide":
            decision = post.get("decision", "")
            service.decide(
                letter, decision=decision, note=post.get("note", ""), actor=user, request=request
            )
            messages.success(
                request,
                "Approved: the signer can sign and publish it."
                if decision == ApprovalDecision.APPROVE
                else "Returned for changes.",
            )
    except service.LetterError as exc:
        letter.refresh_from_db()
        if action == "save":  # keep what was typed
            letter.title, letter.body = post.get("title", ""), post.get("body", "")
        ctx = _context(request, letter, error=str(exc), error_action=action)
        if action == "save" and str(exc) == service.CHANGED_MESSAGE:
            # The typed text still belongs to the older letter: pressing Save again is
            # refused too, never written over the other person's.
            ctx["typed_on"] = post.get("seen") or "older"
        if action == "draft":
            ctx["posted_notes"] = post.get("notes", "")
        if action == "skip":
            ctx["skip_reason"] = post.get("reason", "")
        return render(request, "governance/presidents_letter.html", ctx, status=200)
    return redirect("presidents_letter", pk=letter.pk)


@login_required
def presidents_letter_sign(request, pk):
    policy.require(request.user, "letter.sign")
    letter = get_object_or_404(
        PresidentsLetter.objects.unscoped("annual board letter sign: board letters"), pk=pk
    )
    person, _office = service.signer(letter)
    if person is None or person.user_id != request.user.pk:
        raise Http404
    return _sign(request, letter)


def _sign(request, letter):
    error = service.SKIPPED_MESSAGE if service.skip_for(letter.fiscal_year) else ""
    if request.method == "POST":
        try:
            _refuse_if_changed(letter, request.POST)
            service.sign_and_publish(letter, actor=request.user, request=request)
        except service.LetterError as exc:
            error = str(exc)
        else:
            messages.success(
                request,
                "Published: filed in Documents, on owners' dashboards, emailed, and the paper "
                "copies are on Paper mail.",
            )
            return redirect("presidents_letter", pk=letter.pk)
    return render(
        request,
        "governance/presidents_letter_sign.html",
        {
            "letter": letter,
            "preview": letter_draft.highlighted(letter.body),
            "signature": service.signature(letter),
            "approval": service.current_approval(letter),
            "error": error,
        },
    )


@login_required
def presidents_letter_pdf(request, pk):
    """A print preview of the current text (marked as a draft until it is
    published; the published PDF is the document in Documents)."""
    letter = _letter(request, pk)
    if letter.state == LetterState.PUBLISHED:
        return redirect("document_download", pk=letter.published.document_id)
    data = service.render_pdf(
        title=f"DRAFT - {letter.title}",
        body=letter.body,
        signature_line=service.signature(letter) or "(signer to be chosen)",
        on=timezone.localdate(),
    )
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'inline; filename="presidents-letter-{letter.fiscal_year}-draft.pdf"'
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
