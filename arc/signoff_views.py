"""Neighbor acknowledgement pages: the panel on an ARC request, the neighbor's
portal list, and the public single-use link."""

import datetime

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from arc import signoffs
from arc.models import (
    ArcRequest,
    ArcState,
    ScanReading,
    SignoffChannel,
    SignoffProposal,
    SignoffRequest,
    SignoffState,
)
from community.models import Lot
from core import policy
from core.scoping import own_records
from documents import attachments
from documents.services import DocumentError

SIGNED_FORM = "Signed acknowledgment form"
# Forms uploaded before the rename keep their old label: never show either to neighbors.
# Every label a signed form has ever carried: the US English pass (0.63.0)
# renamed "acknowledgement"; forms uploaded before keep their old label and must
# stay hidden from other neighbors (0.64.0 review BUG-001).
SIGNED_FORM_LABELS = (
    SIGNED_FORM,
    "Signed acknowledgement form",  # us-english: keep (stored value)
    "Signed sign-off form",
)  # us-english: keep (stored value)


def _arc(request, pk) -> ArcRequest:
    return get_object_or_404(ArcRequest.objects.for_user(request.user), pk=pk)


UPLOAD_SIGNED = "upload-signed-form"  # 0.88.0: the error shows beside this upload


def _flash(request, fn, ok, error_tags=""):
    try:
        result = fn()
    except (signoffs.SignoffError, DocumentError) as exc:
        messages.error(request, str(exc), extra_tags=error_tags)
        return None
    messages.success(request, ok)
    return result


def _recorded(request, fn, ok) -> None:
    """As ``_flash``, for an answer from a paper form: also says when the form is an old one."""
    answer = _flash(request, fn, ok)
    if answer is not None:
        for words in signoffs.old_form_words([answer]):
            messages.warning(request, words)


def panel_context(user, req: ArcRequest) -> dict:
    """For the sign-off panel on the ARC detail page."""
    can_arrange = signoffs.can_arrange(user, req)
    staff = policy.can(user, "arc.intake")
    from arc.services import is_recused

    staff = staff and not is_recused(user, req)
    reviewer = policy.can(user, "arc.view_all") and not is_recused(user, req)
    summary = signoffs.summary(req)
    data = {
        "signoff": summary,
        # Reviewers who are not recused are pointed to an objection at the top
        # of the request while it can still inform the decision, and read every
        # comment in full; everyone else reads its start, as before.
        "signoff_reviewer": reviewer,
        "signoff_objection_notice": bool(
            reviewer and summary["objections"] and req.state in signoffs.OBJECTION_STATES
        ),
        # 0.88.0: waiting neighbors never asked yet (the email button then
        # says "Send by email", otherwise it is a reminder).
        "signoff_not_asked": sum(
            1 for s in summary["rows"] if s.state == SignoffState.PENDING and not s.sent_at
        ),
        # Owner 2026-12-14: a reminder at most every three days per neighbor.
        "signoff_next_reminder": signoffs.next_reminder_at(summary["rows"]),
        "signoff_can_arrange": can_arrange and req.state in signoffs.OPEN_FOR_SIGNOFF,
        "signoff_staff": staff,
        "signoff_neighbors": signoffs.neighbors_of(req.lot),
        "signoff_has_reader": bool(_gemini_configured()),
        "signoff_board": signoffs.is_board_side(user, req),
        "signoff_max_extra": signoffs.MAX_EXTRA,
    }
    # 0.109.0 (D-SENDS, owner 2026-12-14): who emailed each neighbor, when,
    # and whether the email service confirmed it; never to the homeowner's side.
    if (staff or policy.can(user, "comms.view_deliveries")) and not is_recused(user, req):
        from comms import sends

        found = sends.for_abouts([f"arc_signoff:{s.pk}" for s in summary["rows"]])
        for s in summary["rows"]:
            s.sends = found.get(f"arc_signoff:{s.pk}", [])
        data["signoff_sends_shown"] = True
    if staff:
        from arc.services import removed_file_ids

        gone = removed_file_ids(req)  # a form taken off the request confirms nothing
        data["signoff_readings"] = ScanReading.objects.filter(arc_request=req).order_by("-id")[:5]
        data["signoff_proposals"] = (
            SignoffProposal.objects.filter(reading__arc_request=req, state="pending")
            .exclude(reading__attachment_id__in=gone)
            .select_related("signoff__lot")
        )
        data["signoff_forms"] = (
            attachments.attachments_for(req)
            .filter(label__in=SIGNED_FORM_LABELS)
            .exclude(pk__in=gone)
        )
    return data


def _gemini_configured():
    from core import ai

    return ai.papers_ready()


@login_required
@require_POST
def arc_signoff_action(request, pk, action):
    req = _arc(request, pk)
    user = request.user
    if action == "prepare":
        _flash(
            request,
            lambda: signoffs.prepare_signoffs(req, actor=user, request=request),
            "Neighbors added from the development plan.",
        )
    elif action == "add_lot":
        # Homes and their owners are public within the community (D96);
        # picked by street address, and the service checks the caller may
        # arrange sign-offs for this request.
        from community import home_picker

        try:
            lot = home_picker.resolve(request.POST.get("lot", ""), home_picker.all_homes())
        except home_picker.HomeNotFound as exc:
            messages.error(request, exc.message)
            return redirect("arc_detail", pk=req.pk)
        if lot is None:
            messages.error(request, "Choose a home: type part of its address.")
            return redirect("arc_detail", pk=req.pk)
        added = _flash(
            request,
            lambda: signoffs.add_signoff_lot(req, lot, actor=user, request=request),
            "Neighbor added.",
        )
        if added is not None and req.state != ArcState.DRAFT:
            # Owner 2026-12-09 (0.88.0): once the neighbors have been asked,
            # a home added later is asked at once (email with the review
            # link, or counted as asked on the printed form), never left
            # "not asked yet".
            try:
                sent = signoffs.send_signoffs(req, actor=user, request=request, only=[added.pk])
            except signoffs.SignoffError as exc:  # decided a moment ago
                messages.error(request, str(exc))
                return redirect("arc_detail", pk=req.pk)
            if sent["portal"]:
                messages.info(request, "They were emailed a link to review it.")
            elif sent["no_contact"]:
                messages.info(
                    request,
                    "They have no portal login: mail or print the acknowledgment form for them.",
                )
    elif action == "add_address":
        # D-ARC-OUTSIDE (owner, 2026-12-02): asking someone outside the
        # community is no longer offered. Refused before anything is read;
        # addresses asked earlier still show and count.
        messages.error(
            request,
            "Asking someone outside the community is no longer offered. Ask another "
            "homeowner instead, or print the paper form.",
        )
    elif action == "withdraw":
        signoff = get_object_or_404(_of(req), pk=request.POST.get("signoff"))
        _flash(
            request,
            lambda: signoffs.withdraw_signoff(signoff, actor=user, request=request),
            "No longer asked.",
        )
    elif action == "send":
        # Say what actually happened: emailed, held back (emailed in the last
        # day) or no portal login (owner 2026-12-04: "nothing seems to have sent").
        try:
            sent = signoffs.send_signoffs(req, actor=user, request=request)
        except (signoffs.SignoffError, DocumentError) as exc:
            messages.error(request, str(exc))
            sent = None
        if sent is not None:
            if sent["portal"]:
                messages.success(request, f"Reminder emailed to {sent['portal']} neighbor(s).")
            if sent["recent"]:
                messages.info(
                    request,
                    f"{sent['recent']} neighbor(s) were emailed in the last three days, so "
                    "no reminder went to them now: a neighbor gets at most one reminder "
                    "every three days.",
                )
            if sent["no_contact"]:
                messages.warning(
                    request,
                    f"{sent['no_contact']} neighbor(s) have no portal login, so nothing was "
                    "emailed: print the acknowledgment form for them.",
                )
            if not (sent["portal"] or sent["recent"] or sent["no_contact"]):
                messages.info(request, "No neighbor is waiting to respond: nothing was sent.")
    elif action == "paper":
        if not policy.can(user, "arc.intake"):
            raise PermissionDenied
        signoff = get_object_or_404(_of(req), pk=request.POST.get("signoff"))
        _recorded(
            request,
            lambda: signoffs.respond(
                signoff,
                position=SignoffState.ACKNOWLEDGED,  # paper only acknowledges (BUG-001)
                signer_name=request.POST.get("signer_name", ""),
                comment=request.POST.get("comment", ""),
                channel=SignoffChannel.PAPER,
                signed_on=_date(request.POST.get("signed_on")),
                actor=user,
                request=request,
            ),
            "Paper acknowledgment recorded.",
        )
    elif action == "upload_form":
        upload = request.FILES.get("file")
        if upload is None:
            messages.error(request, "Choose the scanned form.", extra_tags=UPLOAD_SIGNED)
            return redirect(f"{_detail_url(req)}#signed-form-upload")
        else:
            stored = _flash(
                request,
                lambda: signoffs.add_signed_form(req, upload, actor=user, request=request),
                "Signed form uploaded.",
                error_tags=UPLOAD_SIGNED,
            )
            if stored is None:
                return redirect(f"{_detail_url(req)}#signed-form-upload")
    elif action == "read_form":
        _flash(
            request,
            lambda: signoffs.request_reading(
                req, int(request.POST.get("attachment") or 0), actor=user, request=request
            ),
            "Reading the form. Proposals appear here in a minute; refresh the page.",
        )
    elif action in ("confirm", "reject"):
        proposal = get_object_or_404(
            SignoffProposal, pk=request.POST.get("proposal"), reading__arc_request=req
        )
        if action == "reject":
            signoffs.reject_proposal(proposal, actor=user)
            messages.success(request, "Proposal discarded.")
        else:
            target = None
            if request.POST.get("signoff"):
                target = get_object_or_404(_of(req), pk=request.POST["signoff"])
            _recorded(
                request,
                lambda: signoffs.confirm_proposal(
                    proposal,
                    actor=user,
                    signer_name=request.POST.get("signer_name") or None,
                    retarget=target,
                    request=request,
                ),
                "Acknowledgment recorded from the scanned form.",
            )
    else:
        raise Http404
    return redirect(f"{_detail_url(req)}#signoffs")


def _of(req):
    """Sign-offs of an ARC request the caller already fetched through scoping."""
    return SignoffRequest.objects.unscoped("arc request already scoped").filter(arc_request=req)


def _detail_url(req):
    from django.urls import reverse

    return reverse("arc_detail", args=[req.pk])


def _date(value):
    try:
        return datetime.date.fromisoformat(value) if value else None
    except ValueError:
        return None


@login_required
def arc_signoff_form(request, pk):
    req = _arc(request, pk)
    if not (signoffs.can_arrange(request.user, req) or policy.can(request.user, "arc.view_all")):
        raise PermissionDenied
    # "?files=0": the form alone, for whoever has the plans already.
    data = signoffs.signoff_form_pdf(
        req, actor=request.user, with_files=request.GET.get("files") != "0", request=request
    )
    return attachments.pdf_response(data, f"ARC-{req.pk}-signoffs.pdf")


# --- The neighbor's side (portal) ---------------------------------------------------


def asked_of_me(user):
    """Acknowledgements neighbors have asked of the lots this person owns
    (the owner side only, also for a board member: SEC-001 owner era)."""
    roles = policy.roles_for(user)
    return (
        own_records(SignoffRequest.objects.for_user(user), user)
        .filter(lot_id__in=roles.owned_lot_ids)
        .exclude(state="withdrawn")
    )


def asked_of_me_waiting(user) -> int:
    """How many are still waiting for this person's answer (the tab count)."""
    from arc.models import NEIGHBOR_VISIBLE_STATES

    return (
        asked_of_me(user)
        .filter(
            state="pending",
            sent_at__isnull=False,
            arc_request__state__in=NEIGHBOR_VISIBLE_STATES,
        )
        .count()
    )


@login_required
def signoffs_mine(request):
    """The "Asked of me" tab of the owner's ARC page: sign-offs neighbors
    have asked of the lots I own."""
    policy.require(request.user, "arc.submit")
    rows = list(
        asked_of_me(request.user)
        .select_related("arc_request__lot", "lot")
        .order_by("state", "-created_at")
    )
    for row in rows:
        row.asked_because = signoffs.asked_because(row)
        row.respond_by = signoffs.respond_by(row) if row.state == "pending" else None
    return render(
        request,
        "arc/signoffs_mine.html",
        {"rows": rows, "arc_tab": "asked", "asked_count": asked_of_me_waiting(request.user)},
    )


def _neighbor_signoff(request, pk) -> SignoffRequest:
    # The owner side only, also for a board member: acknowledgements sent
    # since this person owns the lot, on requests still open (SEC-001).
    signoff = get_object_or_404(
        own_records(SignoffRequest.objects.for_user(request.user), request.user).select_related(
            "arc_request__lot"
        ),
        pk=pk,
    )
    if signoff.lot_id not in policy.roles_for(request.user).owned_lot_ids:
        raise Http404  # the applicant sees statuses on their request, not this page
    if signoff.state == SignoffState.WITHDRAWN:
        raise Http404  # no longer asked: the plans are not shown (BUG-004)
    return signoff


@login_required
def signoff_detail(request, pk):
    signoff = _neighbor_signoff(request, pk)
    can_answer = signoffs.may_answer_in_portal(request.user, signoff)
    posted = {}
    error = ""
    shown_round = signoff.ask_round
    if request.method == "POST":
        posted = {
            "position": request.POST.get("position", ""),
            "comment": request.POST.get("comment", ""),
            "signer_name": request.POST.get("signer_name", ""),
        }
        seen = request.POST.get("round", "")
        # A page from before it carried its round shows the project as first asked about.
        seen_round = int(seen) if seen.isdecimal() and len(seen) < 6 else 1
        try:
            signoffs.respond(
                signoff,
                **posted,
                seen_round=seen_round,
                channel=SignoffChannel.PORTAL,
                actor=request.user,
                request=request,
            )
        except (signoffs.SignoffError, DocumentError) as exc:
            # Shown again with what the neighbor chose and typed.
            error = str(exc)
            if isinstance(exc, signoffs.ProjectChanged):
                posted["position"] = ""  # chosen for the project as it was
            else:
                shown_round = seen_round  # still the page they looked at
        else:
            messages.success(
                request, "Thank you. Your acknowledgment has been sent to the committee."
            )
            return redirect("signoff_detail", pk=signoff.pk)
    context = _answer_context(signoff, can_answer=can_answer)
    from core.preview import current_for

    context.update(
        {
            "posted": posted,
            "error": error,
            "shown_round": shown_round,
            # View as a person: the page as they see it, without the form.
            "previewing": current_for(request.user) is not None,
        }
    )
    if can_answer:
        context["answering_as"] = signoffs.answering_as(request.user, signoff)
    return render(request, "arc/signoff_answer.html", context)


@login_required
def signoff_file(request, pk, file_id):
    signoff = _neighbor_signoff(request, pk)
    req = signoff.arc_request
    return attachments.serve(
        request,
        req,
        file_id,
        exclude_labels=SIGNED_FORM_LABELS,
        exclude_ids=signoffs.hidden_from_neighbors(req),
    )


def _answer_context(signoff, *, can_answer, token=None):
    req = signoff.arc_request
    from documents.services import scan_allows_download

    files = list(signoffs.neighbor_files(req))
    for f in files:
        f.thumbnail = f.content_type.startswith("image/") and scan_allows_download(
            attachments.current_scan(f)
        )
    return {
        "signoff": signoff,
        "req": req,
        "files": files,
        "can_answer": can_answer,
        "token": token,
        "last": signoff.responses.order_by("created_at", "id").last(),
        "asked_because": signoffs.asked_because(signoff),
        "respond_by": signoffs.respond_by(signoff),
        "contact": signoffs.contact_line(),
    }


# --- The single-use emailed link (no login) ------------------------------------------


@login_required
def signoff_link(request, token):
    """Links emailed before sign-in became mandatory (D24): after signing in,
    an owner of the neighboring lot goes to their review page. Nobody sees
    anything without signing in."""
    signoff = signoffs.signoff_for_token(token)
    if signoff is None or signoff.lot_id not in policy.roles_for(request.user).owned_lot_ids:
        return render(
            request,
            "arc/signoff_link_expired.html",
            {"contact": signoffs.contact_line()},
            status=404,
        )
    return redirect("signoff_detail", pk=signoff.pk)


@login_required
def signoff_link_file(request, token, file_id):
    signoff = signoffs.signoff_for_token(token)
    if signoff is None or signoff.lot_id not in policy.roles_for(request.user).owned_lot_ids:
        raise Http404
    return redirect("signoff_file", pk=signoff.pk, file_id=file_id)


# --- Board: the adjacency list ---------------------------------------------------------


@login_required
def neighbors_page(request):
    """Board: each home's left and right neighbors and other affected homes,
    picked by street address (D96; a lot number is still accepted)."""
    from community import home_picker

    policy.require(request.user, "arc.configure")
    lots = list(Lot.objects.for_user(request.user).order_by("number"))
    by_number = {lot.number: lot for lot in lots}

    def row_lot(value):
        # The row being saved is named internally by its lot number.
        value = (value or "").strip()
        return by_number.get(int(value)) if value.isdigit() else None

    def wanted(suffix):
        """(left, right, others, typed values, errors) from the posted text."""
        values = {k: request.POST.get(f"{k}{suffix}", "") for k in ("left", "right", "others")}
        errors = []
        sides = {}
        for key, name in (("left", "Left neighbor"), ("right", "Right neighbor")):
            try:
                sides[key] = home_picker.resolve(values[key], lots)
            except home_picker.HomeNotFound as exc:
                sides[key] = None
                errors.append(f"{name}: {exc.message}")
        others, other_errors = home_picker.resolve_many(values["others"], lots)
        errors += [f"Also affected: {e}" for e in other_errors]
        return sides["left"], sides["right"], others, values, errors

    def save(lot, left, right, others):
        signoffs.set_neighbors(
            lot, left=left, right=right, others=others, actor=request.user, request=request
        )

    posted = {}  # lot pk -> (typed values, errors) for a form that needs fixing
    all_rows = any(k.startswith("left_") for k in request.POST)
    if request.method == "POST" and (request.POST.get("save_all") or all_rows):
        # Every row is in one form: "Save all" saves each row that changed
        # (and audits it). A row whose text names no home stops the save and
        # the page comes back with every typed value and the errors.
        plans = []
        for lot in lots:
            if f"left_{lot.number}" not in request.POST:
                continue
            left, right, others, values, errors = wanted(f"_{lot.number}")
            if errors:
                posted[lot.pk] = (values, errors)
                continue
            posted.setdefault(lot.pk, (values, []))
            sides = signoffs.neighbor_sides(lot)
            if (left, right, sorted(o.pk for o in others)) != (
                sides["left"],
                sides["right"],
                sorted(o.pk for o in sides["other"]),
            ):
                plans.append((lot, left, right, others))
        if not any(errs for _, errs in posted.values()):
            for plan in plans:
                save(*plan)
            messages.success(
                request,
                f"Neighbors saved for {len(plans)} home{'s' if len(plans) != 1 else ''}."
                if plans
                else "No changes to save.",
            )
            row = row_lot(request.POST.get("lot"))
            return redirect(_neighbors_url() + (f"#lot-{row.number}" if row else ""))
        messages.error(request, "Nothing was saved: check the homes marked below.")
    elif request.method == "POST":
        lot = row_lot(request.POST.get("lot"))
        if lot is None:
            raise Http404
        left, right, others, values, errors = wanted("")
        if not errors:
            save(lot, left, right, others)
            messages.success(request, f"Neighbors of {lot.label} saved.")
            # Back to the list it was opened from (WT-035: one home at a time).
            back = "?show=missing" if request.POST.get("show") == "missing" else ""
            return redirect(f"{_neighbors_url()}{back}#home-{lot.number}")
        posted[lot.pk] = (values, errors)
    names = signoffs.owner_names([lot.pk for lot in lots])
    dup = home_picker._duplicates(lots)
    rows = []
    for lot in lots:
        sides = signoffs.neighbor_sides(lot)
        values, errors = posted.get(lot.pk, (None, []))
        if values is None:
            values = {
                "left": home_picker.picker_value(sides["left"], dup),
                "right": home_picker.picker_value(sides["right"], dup),
                "others": "; ".join(home_picker.picker_value(o, dup) for o in sides["other"]),
            }
        rows.append(
            {
                "lot": lot,
                "owners": names.get(lot.pk, ""),
                "left": sides["left"],
                "right": sides["right"],
                "others": sides["other"],
                "left_name": names.get(sides["left"].pk, "") if sides["left"] else "",
                "right_name": names.get(sides["right"].pk, "") if sides["right"] else "",
                "missing": not (sides["left"] and sides["right"]),
                "values": values,
                "errors": errors,
                "left_field": f"left_{lot.number}",
                "right_field": f"right_{lot.number}",
                "others_field": f"others_{lot.number}",
                "left_id": f"nl-{lot.number}",
                "right_id": f"nr-{lot.number}",
                "others_id": f"no-{lot.number}",
            }
        )
    # WT-035: a find box, a Missing neighbors filter and one home at a time
    # (?home=N: three fields and Save, the single-row POST above, the same
    # service as Save all). Phones get the compact list; the bulk form stays
    # for computers. Never logged or audited, like the other find boxes.
    missing = sum(r["missing"] for r in rows)
    total = len(rows)
    show = request.GET.get("show", "") or request.POST.get("show", "")
    if show != "missing":
        show = ""
    q = request.GET.get("q", "").strip()[:100]
    shown = [r for r in rows if r["missing"] or r["errors"]] if show else rows
    if q:
        needle = q.lower()
        shown = [
            r
            for r in shown
            if (q.isdigit() and r["lot"].number == int(q))
            or needle in r["lot"].label.lower()
            or needle in r["owners"].lower()
        ]
    edit = row_lot(request.GET.get("home") or request.POST.get("lot"))
    if request.method == "POST" and all_rows:
        edit = None
    edit_row = next((r for r in rows if edit and r["lot"].pk == edit.pk), None)
    status = 400 if request.method == "POST" else 200
    return render(
        request,
        "arc/neighbors.html",
        {
            "rows": shown,
            "total": total,
            "missing": missing,
            "show": show,
            "q": q,
            "edit": edit_row,
        },
        status=status,
    )


def _neighbors_url():
    from django.urls import reverse

    return reverse("arc_neighbors")
