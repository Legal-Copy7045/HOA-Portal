"""Owner help pages (D73): Help, the "How it works" pages, Welcome, Getting
started and Ask the board. All signed-in; each checks its permission, and
the help pages (feature "owner_help") answer 404 while it is off."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from community import checklist, clarity, first_month
from community import help as helpdocs
from community.terms import term_text
from core import features, policy, weather
from core.scoping import system_access


def _topic_cards(request) -> list[dict]:
    out = []
    for topic in helpdocs.topics_for(request.user, request):
        out.append(
            {
                "topic": topic,
                "summary": term_text(topic.summary),
                "url": reverse("help_topic", args=[topic.slug]),
                "section": helpdocs.section_link(request.user, topic, request),
            }
        )
    return out


def _guides_for(user) -> list:
    from community import guides

    return guides.for_user(user)


def _ask_context(request, topic=None) -> dict:
    return {
        "ask_url": helpdocs.ask_url(topic),
        "can_ask": policy.can(request.user, "request.submit"),
    }


@login_required
def help_index(request):
    policy.require(request.user, "help.view")
    return render(
        request,
        "community/help.html",
        {
            "topics": _topic_cards(request),
            "guides": _guides_for(request.user),
            "faq_on": features.enabled("faq", request),
            "checklist": checklist.for_user(request.user, request),
            "first_month": first_month.lists(request.user, request),
            "clarity_on": bool(clarity.active_project_id()),
            "clarity_wording": clarity.masking() == clarity.WORDING,
            "assistant_ready": _assistant_ready(request),
            # The weather's data credit lives here (owner 2026-12-19), once
            # the community's location is set.
            "weather_credit": _weather_credit(),
            "weather_credit_url": weather.CREDIT_URL,
            "guide_on": features.enabled("community_guide", request)
            and policy.can(request.user, "community_guide.view"),
            **_ask_context(request),
        },
    )


def _weather_credit() -> str:
    return weather.CREDIT if weather.location() else ""


def _assistant_ready(request) -> bool:
    """D-ASSISTANT: Help's "Ask Acorn" tile, only while it can answer."""
    from community import assistant

    if not features.enabled(assistant.FEATURE, request):
        return False
    return assistant.state(request.user, request) == "ready"


def _topic_page(request, topic, *, form_body=None, error=""):
    can_edit = policy.can(request.user, "help.edit")
    extra = helpdocs.current_text(topic.slug)
    return render(
        request,
        "community/help_topic.html",
        {
            "topic": topic,
            "summary": term_text(topic.summary),
            "sections": helpdocs.sections(topic, request),
            "extra": extra,
            "extra_html": helpdocs.render_text(extra.body) if extra and extra.body else "",
            "section": helpdocs.section_link(request.user, topic, request),
            "can_edit": can_edit,
            "history": helpdocs.text_history(topic.slug) if can_edit else [],
            "form_body": form_body if form_body is not None else (extra.body if extra else ""),
            "edit_error": error,
            "max_text": helpdocs.MAX_TEXT,
            "others": [c for c in _topic_cards(request) if c["topic"].slug != topic.slug],
            **_ask_context(request, topic),
        },
        status=400 if error else 200,
    )


def _topic_or_404(request, slug):
    topic = helpdocs.BY_SLUG.get(slug)
    if topic is None or not helpdocs.may_open(request.user, topic, request):
        raise Http404
    return topic


@login_required
def help_topic(request, slug):
    policy.require(request.user, "help.view")
    return _topic_page(request, _topic_or_404(request, slug))


@login_required
@require_POST
def help_text_save(request, slug):
    policy.require(request.user, "help.edit")
    topic = _topic_or_404(request, slug)
    body = request.POST.get("body", "")
    try:
        helpdocs.save_text(topic.slug, body, actor=request.user, request=request)
    except helpdocs.HelpError as exc:
        # Shown again with what was typed (CLAUDE.md "Forms").
        return _topic_page(request, topic, form_body=body, error=str(exc))
    messages.success(request, "Saved. Owners see the new text now.")
    return redirect(reverse("help_topic", args=[topic.slug]) + "#from-the-board")


@login_required
@require_POST
def acorn_welcome_hide(request):
    """Hide me on Acorn's welcome card (D-ACORN-NEWCOMER): this login's own mark only."""
    from community import newcomer

    newcomer.hide(request.user)
    return redirect(reverse("home"))


@login_required
def welcome(request):
    """Welcome: for someone with a checklist it is Getting started (redirect);
    shown once after the guided first sign-in for anyone without one."""
    from community.models import HelpMark

    policy.require(request.user, "help.view")
    checklist.mark(request.user, HelpMark.Kind.WELCOME)
    # 0.69.0 (owner 2026-12-03): Welcome is part of Getting started. Anyone
    # with a checklist goes there (the old address redirects); this page stays
    # only for someone who has none.
    if checklist.for_user(request.user, request) is not None:
        return redirect(reverse("getting_started"))
    roles = policy.roles_for(request.user)
    return render(
        request,
        "community/welcome.html",
        {
            "checklist": checklist.for_user(request.user, request),
            "owner": bool(roles.groups & policy.ACCOUNT_VIEWERS),
            "tenant": policy.TENANT in roles.groups and not roles.groups & policy.ACCOUNT_VIEWERS,
            "board": policy.BOARD in roles.groups,
            "welcome_letter": _own_welcome_letter(request.user),
            **_ask_context(request),
        },
    )


def _own_welcome_letter(user) -> dict | None:
    """The board's welcome letter (D157) for the signed-in person's own home:
    the owner letter for an owner of record, the household letter for a
    household member or tenant there (B084); never another person's home."""
    from community import welcome_letter
    from community.models import Person

    with system_access("welcome letter for the signed-in person"):
        person = Person.objects.filter(user=user).first()
    kind, lot = welcome_letter.home_for(person)
    if lot is None:
        return None
    if welcome_letter.invitation_kind(person, lot) == welcome_letter.LAUNCH:
        return None  # it asks owners already here to activate, and they have (D-LAUNCH-LETTER)
    subject, paras = welcome_letter.rendered(person, lot, kind=kind)
    return {"subject": subject, "paragraphs": paras}


def _refuse_switched_sysadmin(request):
    """A sysadmin's Getting started is their server checklist: an operations
    page, so it (and every step page of its flow) is refused while a board
    member views as the sysadmin persona in demo mode (D97)."""
    from core import demo_mode

    if demo_mode.switched(request) and policy.SYSADMIN in policy.roles_for(request.user).groups:
        raise PermissionDenied


@login_required
@require_http_methods(["GET", "POST"])
def getting_started(request):
    policy.require(request.user, "help.checklist")
    _refuse_switched_sysadmin(request)
    if request.method == "POST":
        try:
            target = checklist.act(request.user, request.POST.get("action", ""), request)
        except ValueError as exc:
            messages.error(request, str(exc))
            target = None
        except PermissionError as exc:
            raise PermissionDenied from exc
        return redirect(target or reverse("getting_started"))
    found = checklist.for_user(request.user, request)
    first = first_month.lists(request.user, request)
    if found is None and not first_month.offices(request.user):
        raise Http404
    from documents.models import Category, Document

    docs = list(
        Document.objects.for_user(request.user)
        .filter(category=Category.GOVERNING, archived=False)
        .order_by("title")[:12]
    )
    return render(
        request,
        "community/getting_started.html",
        {
            "checklist": found,
            "first_month": first,
            "welcome_letter": _own_welcome_letter(request.user),
            "documents": docs,
            "on_dashboard": checklist.for_dashboard(request.user, request) is not None,
            **_ask_context(request),
        },
    )


@login_required
def ask_board(request):
    """The one "Ask the board" entry (D73): opens a new owner request (of the
    kind a help page suggests) for anyone who may raise one, and explains
    what to do for everyone else. Not gated by the help feature."""
    from community.models import HelpMark
    from operations import services as operations
    from operations.models import RequestType

    user = request.user
    about = request.GET.get("about")
    about = about if about in RequestType.values else ""
    if policy.can(user, "help.checklist"):
        checklist.mark(user, HelpMark.Kind.OPENED, "ask")
    if policy.can(user, "request.submit") and operations.request_lots(user):
        url = reverse("requests") + "?mine=1&new=1"
        if about:
            url += f"&about={about}"
        return redirect(url + "#new-request")
    roles = policy.roles_for(user)
    staff = policy.can(user, "request.manage")
    board = []
    if policy.can(user, "board_committees.view"):
        from community.services import board_members_public

        board = board_members_public(actor=user)
    former = policy.FORMER_OWNER in roles.groups
    mail_to = []
    if former:
        # Former owners write to the association's mailing address (no phone
        # number on any page, owner 2026-12-03).
        from community.models import CommunityProfile

        profile = CommunityProfile.get()
        mail_to = [profile.legal_name.strip()] if profile.legal_name.strip() else []
        mail_to += [line.strip() for line in profile.remit_to.splitlines() if line.strip()]
    return render(
        request,
        "community/ask_board.html",
        {
            "view_only": policy.VIEW_ONLY in roles.groups,
            "former": former,
            "mail_to": mail_to,
            "staff": staff,
            "board": board,
            "help_on": helpdocs.enabled(request) and policy.can(user, "help.view"),
        },
    )


# --- Getting started, one step per screen (owner, 2026-11-30) ----------------------------


def _flow_or_404(request):
    policy.require(request.user, "help.checklist")
    _refuse_switched_sysadmin(request)
    found = checklist.for_user(request.user, request)
    if found is None:
        raise Http404
    return found


def _payments_extra(user, request) -> list[dict]:
    """What each home this person may pay for owes, with the three options
    of Make a Payment (My account). The person's own homes only."""
    from community.models import Lot
    from ledger import go_live
    from ledger import services as ledger
    from payments import hub
    from payments.checkout import payable_lot_ids

    roles = policy.roles_for(user)
    # No one-time payment before the portal's first charge (#440 SIR-951).
    early = go_live.before_first_charge() is not None
    ids = sorted(payable_lot_ids(user) & roles.owned_lot_ids)
    out = []
    for lot in sorted(Lot.objects.for_user(user).filter(pk__in=ids), key=lambda x: x.sort_key):
        out.append(
            {
                "lot": lot,
                # Today's owners' account only, as Make a payment shows it: a
                # former owner's balance is never the buyer's (0.54.0 BUG-004).
                "owed": max(0, ledger.balance(lot.pk, account=ledger.CURRENT)),
                "pay": "" if early else hub.option_url(lot.pk, hub.PAY),
                "monthly": hub.option_url(lot.pk, hub.MONTHLY),
                "annual": hub.option_url(lot.pk, hub.ANNUAL),
            }
        )
    return out


def _flow_choices(user, request, key: str) -> dict[str, str]:
    """The extra links a step screen offers (the autopay step's payment
    options per home), by choice name, recomputed
    from what this person may open now. ``getting_started_go`` opens only
    an exact match, so the flow never redirects to an address it was given
    (owner report 2026-12-03: these links skipped the way back)."""
    if key == "autopay":
        return {
            f"{option}-{p['lot'].pk}": p[option]
            for p in _payments_extra(user, request)
            for option in ("pay", "monthly", "annual")
            if p[option]
        }
    return {}


def _go_url(key: str, choice: str) -> str:
    from django.utils.http import urlencode

    return reverse("getting_started_go", args=[key]) + "?" + urlencode({"to": choice})


@login_required
def getting_started_flow(request):
    """The start of the guided flow: the first step not yet done, or the
    end screen (also with ``?end=1`` after the last step). Seeing it counts
    as the once-only landing after the first sign-in."""
    from community.models import HelpMark

    found = _flow_or_404(request)
    checklist.mark(request.user, HelpMark.Kind.WELCOME)
    checklist.forget_return(request)
    first = checklist.first_waiting(found)
    if first is not None and not request.GET.get("end"):
        return redirect(checklist.step_url(first.key))
    return render(
        request,
        "community/getting_started_flow.html",
        {"checklist": found, "step": None, "waiting": found.waiting},
    )


@login_required
@require_http_methods(["GET", "POST"])
def getting_started_step(request, key):
    """One step's screen: Step N of M, what it is, the button to its page
    (which comes back here when saved), Back / Skip for now / Continue.
    Continue applies the step's own button (``checklist.act``) when it has
    one, then opens the next step not yet done."""
    from community.models import HelpMark

    found = _flow_or_404(request)
    index = checklist.position(found, key)
    if index is None:
        raise Http404
    step = found.steps[index]
    if request.method == "POST":
        if request.POST.get("action") == "continue" and step.action and not step.done:
            try:
                checklist.act(request.user, step.action, request)
            except PermissionError as exc:
                raise PermissionDenied from exc
            found = checklist.for_user(request.user, request)
        nxt = checklist.next_waiting(found, index)
        return redirect(
            checklist.step_url(nxt.key) if nxt else reverse("getting_started_flow") + "?end=1"
        )
    checklist.mark(request.user, HelpMark.Kind.WELCOME)
    checklist.forget_return(request)
    nxt = checklist.next_waiting(found, index)
    back = checklist.previous(found, index)
    return render(
        request,
        "community/getting_started_flow.html",
        {
            "checklist": found,
            "step": step,
            "number": index + 1,
            "back_url": checklist.step_url(back.key) if back else reverse("getting_started"),
            "skip_url": checklist.step_url(nxt.key)
            if nxt
            else reverse("getting_started_flow") + "?end=1",
            "go_url": reverse("getting_started_go", args=[step.key]),
            # Every link on the step screen opens through the flow, so the
            # page shows "You are setting up your account" and the way back.
            "payments": [
                {
                    **p,
                    **{
                        option: _go_url(key, f"{option}-{p['lot'].pk}")
                        for option in ("pay", "monthly", "annual")
                        if p[option]
                    },
                }
                for p in (_payments_extra(request.user, request) if key == "autopay" else [])
            ],
        },
    )


@login_required
def getting_started_go(request, key):
    """Open a step's own page from the flow: remember the step to come back
    to (a path built here) and pass it as ``?next=``. ``?to=`` names one of
    the step screen's extra links (``_flow_choices``); anything else is 404."""
    found = _flow_or_404(request)
    index = checklist.position(found, key)
    if index is None:
        raise Http404
    step = found.steps[index]
    target = step.url
    choice = request.GET.get("to")
    if choice is not None:
        target = _flow_choices(request.user, request, step.key).get(choice)
        if target is None:
            raise Http404
    back = checklist.step_url(step.key)
    checklist.remember_return(request, back)
    if step.key in checklist.SEEN:
        checklist.act(request.user, f"seen_{step.key}", request)
    elif step.action == "open_board":
        checklist.act(request.user, "open_board", request)
    return redirect(checklist.with_next(target, back))


@login_required
def howto(request, key):
    """One how-to's steps, word for word, with the button to its page: what Search opens. Only
    for someone who may take the task; anything else is not found."""
    from community import howtos

    policy.require(request.user, "help.view")
    found = howtos.get(key)
    if found is None or key not in howtos.keys_for(request.user, request, board_view=True):
        raise Http404
    where = found.where
    if found.side == "board":
        where = howtos.board_side_name(request.user)
    label, url = howtos.button(found)
    return render(
        request,
        "community/howto.html",
        {
            "howto": found,
            "where": where if howtos.has_two_sides(request.user) else "",
            "blocks": [
                (kind, [howtos.marked(line) for line in lines])
                for kind, lines in howtos.split(found.body)
            ],
            "button_label": label,
            "button_url": url,
        },
    )


# --- Illustrated guides (owner 2026-12-12: "Portal Help, by role, printable") ---------------


def _guide_or_refuse(request, slug):
    from community import guides

    guide = guides.get(slug)
    if guide is None:
        raise Http404
    policy.require(request.user, guide.action)
    return guide


@login_required
def guides_index(request):
    """Guides: the illustrated guides of the person's roles (a list even with one: the
    guide's breadcrumb leads here, and a forward would read as a broken page)."""
    from community import guides

    policy.require(request.user, "help.view")
    found = guides.for_user(request.user)
    if not found:
        raise PermissionDenied
    return render(
        request,
        "community/guides.html",
        {"guides": found, "pictures": guides.manifest()},
    )


@login_required
def guide(request, slug):
    from community import guides

    found = _guide_or_refuse(request, slug)
    body = guides.render(found, lambda name: reverse("guide_picture", args=[found.slug, name]))
    return render(
        request,
        "community/guide.html",
        {
            "guide": found,
            "body": body,
            "pictures": guides.manifest(),
            "others": [g for g in guides.for_user(request.user) if g.slug != found.slug],
            **_ask_context(request),
        },
    )


@login_required
def guide_picture(request, slug, name):
    """One of a guide's pictures (fictional demo data), only for someone who may read the
    guide: streamed after the check, never a static file anyone could open."""
    from django.http import FileResponse

    from community import guides

    found = _guide_or_refuse(request, slug)
    path = guides.picture(found.slug, name)
    if path is None:
        raise Http404
    response = FileResponse(path.open("rb"), content_type="image/png")
    response["Cache-Control"] = "private, max-age=86400"
    response["X-Content-Type-Options"] = "nosniff"
    return response
