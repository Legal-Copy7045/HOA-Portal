"""The Inbox pages (0.70.0 part 3, docs/claude/inbox.md).

Every page checks its permission first, then reads through the scoped
querysets (out of scope is 404). The auditor reads (``inbox.view``) and sees
no forms; every POST asks for ``inbox.act`` (or the narrower permission of
its step) in the service as well. Feature ``inbox`` off: 404 everywhere
(core.features), except the Inbox list itself, which is also the board's list
of owner questions (D179, ``comms.inbox_one``)."""

from __future__ import annotations

import datetime
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from comms import inbox as inbox_svc
from comms import (
    inbox_filing,
    inbox_list,
    inbox_one,
    inbox_phishing,
    inbox_speed,
    inbox_tags,
    inbox_ui,
)
from comms.inbox_ui import InboxUIError
from comms.models import InboxAction, InboxActionKind, InboxBlockedSender, InboxTopicAddress
from core import approval_rules, bulk, fresh_mfa, policy

REFUSALS = (InboxUIError, ValueError)  # comms.inbox.InboxError is a ValueError


def _back(email) -> str:
    return reverse("inbox_email", args=[email.pk])


def _error(request, exc) -> None:
    messages.error(request, str(exc) or "That could not be done.")


def _list_context(request, params, *, selected=(), find="", results=None) -> dict:
    """The Inbox page's context (D200), from GET (the page) or the bulk
    form's POST (its hidden copy of view, show, q, sort, tag and page): the
    views with what waits in each, one toolbar, and the rows of the view."""
    user = request.user
    main, more = inbox_list.view_keys(user, request)
    keys = main + more
    if not keys:
        raise Http404
    view = params.get("view") or keys[0]
    if view == "snoozed" and inbox_one.email_on(user, request):
        keys = [*keys, "snoozed"]  # opens with nothing snoozed too, as the old tab did
    if view not in keys:
        src = inbox_list.source(view)
        if src and src[0] == "folder" and inbox_one.email_on(user, request):
            raise Http404  # an email folder this person does not have (as the old tabs)
        view = keys[0]  # asking for a view never widens it: the first one
    kind, src = inbox_list.source(view)
    closed = view == "owners" and params.get("closed") == "1"
    own_sort = inbox_list.own_sort(user, view, closed=closed)
    sort = inbox_list.clean_sort(params.get("sort"), user, view, closed=closed)
    show = inbox_list.clean_show(params.get("show"))
    q = " ".join(params.get("q", "").split())[: inbox_one.QUERY_MAX]
    context = {
        "view": view,
        "views": inbox_list.views(user, request),
        "sort": sort,
        "own_sort": own_sort,
        "show": show,
        "q": q,
        "closed": closed,
        "sorts": inbox_list.SORTS,
        "shows": inbox_list.SHOWS,
        "intro": inbox_list.INTRO,
        "footnote": inbox_list.FOOTNOTE,
        "records_citation": inbox_one.RECORDS_CITATION,
        "may_export": inbox_one.portal_on(user),
        "email_on": inbox_one.email_on(user, request),
        "pending": inbox_ui.pending_addresses(user) if inbox_one.email_on(user, request) else [],
        "digest": {"on": inbox_speed.digest_on(user)}
        if inbox_one.email_on(user, request) and policy.can(user, "inbox.digest")
        else None,
        "waiting_view": view not in inbox_list.NOT_WAITING,
        "may_file_many": False,
        "may_act": inbox_ui.may_act(user),
    }
    context["has_more"] = any(v.more for v in context["views"])
    context["current"] = next((v for v in context["views"] if v.key == view), None)
    context["more_current"] = bool(context["current"] and context["current"].more)
    if kind == "one":
        rows = inbox_one.rows_for(user, request, key=src, q=q, closed=closed)
        rows = inbox_list.sort_rows(inbox_list.show_rows(rows, show), sort)
        page = Paginator(rows, inbox_ui.PAGE_SIZE).get_page(params.get("page"))
        context.update({"rows": list(page), "page": page, "total": len(rows)})
    else:
        context.update(
            _folder_context(
                request,
                params,
                view,
                src,
                sort=sort,
                show=show,
                q=q,
                selected=selected,
                find=find,
                results=results,
            )
        )
    days = inbox_speed.response_days()
    now = timezone.now()
    for r in context["rows"]:
        r.wait = inbox_list.waiting_words(r, days, now) if context["waiting_view"] else None
    context["response_days"] = days
    context["late_days"] = days or inbox_list.LATE_DAYS
    keep = {
        "sort": sort if sort != own_sort else "",
        "show": show,
        "q": q,
        "closed": "1" if closed else "",
        "tag": context.get("tag", ""),
        "group": params.get("group", "") if kind == "folder" else "",
    }
    context["keep"] = {k: v for k, v in keep.items() if v}
    page = context["page"]
    if page.has_next():
        context["next_url"] = inbox_list.address(
            view, **context["keep"], page=page.next_page_number()
        )
    if page.has_previous():
        context["previous_url"] = inbox_list.address(
            view, **context["keep"], page=page.previous_page_number()
        )
    return context


def _folder_context(request, params, view, key, *, sort, show, q, selected, find, results):
    """An email folder view (Held replies, Not yet sorted, Filed, Junk,
    Everything, a topic address, Snoozed): grouped conversations or each
    email, the bulk "File the selected…" and Filed's tags, as before."""
    user = request.user
    rows = inbox_ui.tab_rows(user, key)
    if rows is None:
        raise Http404
    if view == "junk":
        rows = inbox_ui.filed_bulk(rows)
    rows = inbox_list.email_search(rows, q)
    # Tags (0.73.0): Filed shows the counts per tag and filters by one ("none":
    # filed before tags, or never tagged).
    tag = params.get("tag", "") if view == "filed" else ""
    tag_counts, untagged = inbox_tags.counts(rows) if view == "filed" else ([], 0)
    if tag:
        rows = inbox_tags.filter_by_tag(rows, tag)
    if show == "files":
        from comms.models import InboundAttachment

        with_files = InboundAttachment.objects.unscoped("inbox list files").values("email_id")
        rows = rows.filter(pk__in=with_files)
    elif show in ("assigned", "unassigned"):
        held = list(inbox_speed.claims_for(list(rows.values_list("pk", flat=True)[:5000])))
        rows = rows.filter(pk__in=held) if show == "assigned" else rows.exclude(pk__in=held)
    order = "newest" if sort == "newest" else "oldest"  # "due" follows the waiting order
    # Waiting folders group conversations unless group=0; Filed, Junk and
    # Everything show each email unless group=1 (review B4: at most
    # GROUP_ROWS_MAX rows grouped, and the page says so).
    waits = view not in inbox_list.NOT_WAITING or view == "snoozed"
    grouped = params.get("group") != "0" if waits else params.get("group") == "1"
    capped = False
    if grouped:
        light = list(rows.values(*inbox_speed.LIGHT)[: inbox_speed.GROUP_ROWS_MAX + 1])
        capped = len(light) > inbox_speed.GROUP_ROWS_MAX
        light = light[: inbox_speed.GROUP_ROWS_MAX]
        groups = inbox_speed.sort_groups(inbox_speed.group(light), order)
        page = Paginator(groups, inbox_ui.PAGE_SIZE).get_page(params.get("page"))
        found = {e.pk: e for e in rows.filter(pk__in=[g.newest for g in page])}
        entries = [(found[g.newest], g) for g in page if g.newest in found]
        total = len(groups)
    else:
        rows = (
            rows.order_by("imported_at", "id")
            if order == "oldest"
            else rows.order_by("-received_at", "-id")
        )
        page = Paginator(rows, inbox_ui.PAGE_SIZE).get_page(params.get("page"))
        entries = [(e, None) for e in page]
        total = page.paginator.count
    all_ids = [i for e, g in entries for i in (g.ids if g else [e.pk])]
    see_claims = inbox_speed.may_see_claims(user)
    out_rows = inbox_list.folder_rows(
        user,
        entries,
        view,
        claims=inbox_speed.claims_for(all_ids) if see_claims else {},
        see_claims=see_claims,
        files=inbox_one.files_by_email(user, all_ids),
        tags_of=inbox_tags.current_tags([e for e, _ in entries]),
        # 0.77.0: the phishing check (a warning only), for the row's email.
        phishing=inbox_phishing.warnings_for([e for e, _ in entries]),
    )
    selected = set(selected)
    for r in out_rows:
        r.selected = any(i in selected for i in r.ids)
    return {
        "rows": out_rows,
        "page": page,
        "total": total,
        "tab": key,
        "tag": tag,
        "tag_counts": tag_counts,
        "untagged": untagged,
        "bulk_label": inbox_ui.BULK_LABEL,
        "may_act": inbox_ui.may_act(user),
        "sees_all": inbox_ui.sees_all(user),
        # "File under..." (0.73.0): board and manager, on the email folder views.
        "may_file_many": inbox_filing.may_file_many(user),
        # D203: "Assign the selected to me" (core/bulk.py, the single claim per email).
        "may_claim_many": bulk.offered(user, "inbox.claim"),
        "find": find,
        "find_results": results,
        "selected_count": len(selected),
        "tag_choices": list(inbox_tags.active_tags()) if inbox_ui.may_act(user) else [],
        "chosen_tags": set(_int_list(params.getlist("tags")))
        if hasattr(params, "getlist")
        else set(),
        "may_create_tag": inbox_tags.may_manage(user),
        "grouped": grouped,
        "group_toggle": True,
        "capped": capped,
        "group_max": inbox_speed.GROUP_ROWS_MAX,
        "see_claims": see_claims,
    }


@login_required
def inbox(request):
    """The Inbox (D179, D200): one row of views over one toolbar. Owner
    questions and email by view (``?view=``), the email folders under
    "More"; the old ``?f=`` and ``?tab=`` addresses redirect. An ARC reviewer
    who is nothing else keeps the ARC email views only."""
    user = request.user
    if not inbox_one.may_open(user, request):
        if policy.can(user, "inbox.view"):
            raise Http404  # email only, feature "inbox" off: as before D179
        policy.require(user, "request.manage")
    new = inbox_list.new_address(request.GET)
    if new is not None:
        return redirect(new)
    params, chosen = inbox_list.take_sort(user, request.GET)
    if chosen:
        # A clean address, so Back or a bookmark never saves an old choice again.
        query = {k: v for k, v in params.items() if v}
        return redirect(reverse("inbox") + (f"?{urlencode(query)}" if query else ""))
    return render(request, "comms/inbox_one.html", _list_context(request, params))


@login_required
@require_POST
def inbox_to_question(request, pk):
    """D179: turn a matched owner's email into an owner question in one step
    (``comms.inbox_one.turn_into_question``)."""
    email = _email_post(request, pk)
    try:
        item = inbox_one.turn_into_question(email, request.user, request=request)
    except PermissionDenied as exc:
        _error(request, exc)
        return redirect(_back(email))
    except REFUSALS as exc:
        _error(request, exc)
        return redirect(_back(email))
    messages.success(
        request,
        "Turned into an owner question. The email is part of it; reply here and the owner "
        "is told their usual way.",
    )
    return redirect("request_detail", pk=item.pk)


@login_required
def inbox_bulk(request):
    """ "File under..." from the Inbox list (0.73.0): ``step=find`` shows the
    list again with the ticks kept and the items found; ``step=file`` files
    every ticked email under the chosen item, one result per email."""
    if request.method == "GET":
        # A link or Back button that lands here (the list was shown from a
        # Find or new-tag step) goes to the Inbox with the same tab and filters.
        policy.require(request.user, "inbox.view")
        return redirect(reverse("inbox") + _list_query(request.GET))
    if request.method != "POST":
        return HttpResponseNotAllowed(["GET", "POST"])
    policy.require(request.user, "inbox.file_many")
    user = request.user
    ids = _int_list(request.POST.getlist("emails"))
    if request.POST.get("all_on_page") == "1":
        ids += _int_list(request.POST.getlist("page_ids"))
    ids = list(dict.fromkeys(ids))
    step = request.POST.get("step")
    if len(ids) > inbox_filing.MAX_BULK and step in ("file", "file_tags"):
        # Review F11: refused as a whole, never cut short without a word.
        messages.error(
            request,
            f"{len(ids)} emails are selected: file at most {inbox_filing.MAX_BULK} at once.",
        )
        return redirect(reverse("inbox") + _list_query(request.POST))
    ids = ids[: inbox_filing.MAX_BULK]
    if step == "create_tag":
        # Without JavaScript: make the tag, then show the list again with the
        # ticks kept and the new tag chosen.
        post = request.POST.copy()
        try:
            new_tag, _ = inbox_tags.create_tag(post.get("new_tag", ""), user, request=request)
        except PermissionDenied:
            messages.error(request, "Only a board member can create tags.")
        except inbox_tags.TagError as exc:
            _error(request, exc)
        else:
            post.setlist("tags", [*post.getlist("tags"), str(new_tag.pk)])
            messages.success(request, f"Tag “{new_tag.name}” created and chosen.")
        find = post.get("find", "")
        ctx = _list_context(
            request,
            post,
            selected=ids,
            find=find,
            results=inbox_filing.search(find, user) if find else None,
        )
        return render(request, "comms/inbox_one.html", ctx)
    if step == "file_tags":
        back = reverse("inbox") + _list_query(request.POST)
        if not ids:
            messages.error(request, "Check at least one email first.")
            return redirect(back)
        emails = {e.pk: e for e in inbox_ui.visible_emails(user).filter(pk__in=ids)}
        try:
            tags = _tags_from_post(request)
            results = inbox_filing.file_many(
                [emails[i] for i in ids if i in emails], user, tags=tags, request=request
            )
        except PermissionDenied:
            messages.error(request, "Only a board member can create tags.")
            return redirect(back)
        except REFUSALS as exc:
            _error(request, exc)
            return redirect(back)
        _report(request, results, emails, ids, "Filed")
        return redirect(back)
    if step == "find":
        find = request.POST.get("find", "")
        ctx = _list_context(
            request,
            request.POST,
            selected=ids,
            find=find,
            results=inbox_filing.search(find, user),
        )
        return render(request, "comms/inbox_one.html", ctx)
    back = reverse("inbox") + _list_query(request.POST)
    if not ids:
        messages.error(request, "Check at least one email first.")
        return redirect(back)
    try:
        kind, pk = inbox_filing.parse_choice(request.POST.get("item", ""))
    except inbox_filing.FilingError as exc:
        _error(request, exc)
        return redirect(back)
    # Each email through the actor's own scoping (out of scope: skipped as not found).
    emails = {e.pk: e for e in inbox_ui.visible_emails(user).filter(pk__in=ids)}
    try:
        # Review F8: the item is checked before a typed tag is created.
        inbox_filing.check_item(kind, pk, user, request=request)
        _obj, results = inbox_filing.file_under(
            [emails[i] for i in ids if i in emails],
            user,
            kind=kind,
            subject_id=pk,
            confirmed=request.POST.get("confirmed") == "1",
            request=request,
            tags=_tags_from_post(request, required=False),  # optional under an item
        )
    except PermissionDenied:
        messages.error(request, "You cannot file email under that item.")
        return redirect(back)
    except REFUSALS as exc:
        _error(request, exc)
        return redirect(back)
    _report(request, results, emails, ids, "Filed under the chosen item")
    return redirect(back)


def _report(request, results, emails, ids, done_words: str) -> None:
    """One message for what was done and one per email that was not."""
    done = sum(1 for r in results if r.ok)
    if done:
        messages.success(request, f"{done_words}: {done} email{'' if done == 1 else 's'}.")
    for r in results:
        if not r.ok:
            subject = emails[r.email_id].subject or "(no subject)"
            messages.error(request, f"Not filed: “{subject[:80]}”: {r.message}")
    for i in ids:
        if i not in emails:
            messages.error(request, "Not filed: an email that is no longer in the Inbox.")


def _tags_from_post(request, *, required: bool = True) -> list:
    """The chosen active tags, plus a new one typed in ``new_tag`` (a board
    member with inbox.configure only: anyone else is refused)."""
    tags = inbox_tags.chosen(request.POST.getlist("tags"))
    new_name = (request.POST.get("new_tag") or "").strip()
    if new_name:
        tag, created = inbox_tags.create_tag(new_name, request.user, request=request)
        if created:
            # Review F8: said plainly, as it stays even if the filing is refused.
            messages.info(request, f"Tag \u201c{tag.name}\u201d created.")
        if tag not in tags:
            tags.append(tag)
    if required and not tags:
        raise inbox_tags.TagError("Choose at least one tag.")
    return tags


def _int_list(values) -> list[int]:
    """Whole numbers from form values; a conversation's checkbox carries its
    emails as "12,15,19" (0.74.0)."""
    out = []
    for v in values:
        for part in str(v or "").split(",")[:200]:
            try:
                out.append(int(part))
            except (TypeError, ValueError):
                continue
    return out


def _list_query(params, *, with_page: bool = True) -> str:
    names = ("view", "show", "q", "tag", "sort", "group", "closed") + (
        ("page",) if with_page else ()
    )
    keep = {k: params.get(k) for k in names if params.get(k)}
    # An old form or link (``tab``) still lands on its view (D200).
    if not keep.get("view") and params.get("tab"):
        new = inbox_list.new_address(params)
        return new[len(reverse("inbox")) :] if new else ""
    return ("?" + urlencode(keep)) if keep else ""


def _email_picker(email, user, find: str, *, people=None, known=None) -> dict:
    """The email page's "Add to an item" picker: the sender's people's items
    and their homes' (``choices``), and the items a search finds (``found``,
    without those already listed; review F5: a known sender may write about
    someone else's). The type-ahead (0.77.0) renders ``found`` alone."""
    people = inbox_ui.people_of(email) if people is None else people
    known = inbox_svc.people_for_address(email.sender_address) if known is None else known
    pick_people = list({p.pk: p for p in [*people, *known]}.values())
    choices = inbox_filing.items_for_people(pick_people, user) if pick_people else []
    seen = {c.value for c in choices}
    found = [
        c
        for c in inbox_filing.search(find, user, kinds=inbox_filing.THREAD_KINDS)
        if c.value not in seen
    ]
    return {
        "mode": "person" if pick_people else "search",
        "person_count": len(choices),
        "choices": choices,
        "found": found,
        "people": people,
    }


@login_required
def inbox_find_items(request):
    """The File under type-ahead (0.77.0, owner 2026-12-05): the items that
    match what is typed so far, as a piece of the page (``static/js/
    item-find.js`` asks with a short delay and puts it in place). The same
    scoped lookup as the plain Find button, which keeps working without a
    script. ``for=bulk``: the Inbox list's "File the selected…" (``inbox.
    file_many``); ``for=email&email=<id>``: the email page's "Add to an item"
    (``inbox.act``, the email through scoping: out of scope is 404)."""
    user = request.user
    find = " ".join((request.GET.get("q") or "").split())[: inbox_filing.SEARCH_MAX]
    if request.GET.get("for") == "email":
        policy.require(user, "inbox.view")
        try:
            pk = int(request.GET.get("email") or 0)
        except ValueError:
            raise Http404 from None
        email = inbox_ui.email_for(user, pk)
        policy.require(user, "inbox.act")
        picker = _email_picker(email, user, find)
        return render(
            request,
            "comms/inbox/_add_found.html",
            {"email": email, "picker": picker, "find": find, "people": picker["people"]},
        )
    policy.require(user, "inbox.file_many")
    return render(
        request,
        "comms/inbox/_bulk_found.html",
        {"find": find, "find_results": inbox_filing.search(find, user) if find else None},
    )


@login_required
def inbox_email(request, pk):
    policy.require(request.user, "inbox.view")
    user = request.user
    email = inbox_ui.email_for(user, pk)
    from comms.inbox import current_state
    from community.models import Person

    may_act = inbox_ui.may_act(user)
    people = inbox_ui.people_of(email)
    files = inbox_ui.files_of(email, user)
    # 0.73.0: the people the sender's address is known for. One: "From <name>"
    # and no "Link to a person"; several: link to pick one; none: link to anyone.
    known = inbox_svc.people_for_address(email.sender_address)
    from_people = people or known
    # One known person: no "Link to a person" panel, but "Not this person?"
    # under the From line opens the same picker (owner 2026-12-04, review F6).
    link_to = "correct" if len(known) == 1 else ("shared" if known else "anyone")
    find = request.GET.get("find", "") if may_act else ""
    current_tags = inbox_tags.current_tags([email]).get(email.pk, [])
    picker = _email_picker(email, user, find, people=people, known=known) if may_act else None
    # 0.74.0: filing rules, the one-click item, who is handling it, snooze,
    # the person's own reminders and the rest of the conversation.
    state = current_state(email)
    rules = inbox_speed.rules_for(email) if may_act else []
    ticked, suggested_tags = inbox_speed.rule_tags(rules)
    suggest = inbox_speed.suggestion(email, user, [*people, *known], rules) if may_act else None
    see_claims = inbox_speed.may_see_claims(user)
    holder = inbox_speed.current_claim(email) if see_claims else None
    may_snooze = policy.can(user, "inbox.snooze")
    may_follow_up = policy.can(user, "inbox.follow_up")
    snoozed = inbox_speed.current_snooze(email)
    return render(
        request,
        "comms/inbox_email.html",
        {
            "email": email,
            "hold_label": inbox_ui.hold_label(email),
            "state": state,
            "rules": rules,
            "rule_ticked": ticked,
            "rule_suggested_tags": suggested_tags,
            "suggestion": suggest,
            "see_claims": see_claims,
            "holder": holder,
            "holder_name": inbox_speed.holder_name(holder, user),
            "holder_is_me": holder is not None and holder.actor_id == user.pk,
            "own_household": inbox_speed.own_household(user, email),
            "may_snooze": may_snooze,
            "snoozed": snoozed,
            "snoozed_by": inbox_speed.holder_name(snoozed, user),
            "returned_snooze": inbox_speed.returned_snooze(email, user) if may_snooze else None,
            "may_follow_up": may_follow_up,
            "follow_ups": inbox_speed.open_follow_ups(email, user) if may_follow_up else [],
            "conversation": inbox_speed.conversation_of(email, user),
            "age": inbox_speed.age(email.imported_at, inbox_speed.response_days())
            if state == "inbox"
            else None,
            "tomorrow": timezone.localdate() + datetime.timedelta(days=1),
            "week": timezone.localdate() + datetime.timedelta(days=7),
            "people": people,
            "files": files,
            "history": inbox_ui.history(email, user),
            "may_act": may_act,
            "may_junk": policy.can(user, "inbox.junk") and inbox_ui.may_block(email),
            "deletable": policy.can(user, "inbox.junk") and inbox_ui.is_deletable(email),
            "bulk": inbox_ui.filed_automatically(email),
            "bulk_label": inbox_ui.BULK_LABEL,
            "may_propose": policy.can(user, "inbox.save_address_propose"),
            "add_kinds": inbox_ui.ADD_KINDS,
            "from_people": from_people,
            "link_to": link_to,
            "known": known,
            "picker": picker,
            "current_tags": current_tags,
            "current_tag_ids": {t.pk for t in current_tags} | ticked,
            "tag_choices": list(inbox_tags.active_tags()) if may_act else [],
            "may_create_tag": inbox_tags.may_manage(user),
            "find": find,
            # An email that is part of an item already makes no second one.
            "new_kinds": [] if inbox_ui.on_an_item(email) else inbox_ui.new_kinds_for(user),
            "default_kind": inbox_ui.default_kind(email),
            "all_people": Person.objects.for_user(user).filter(merged_into__isnull=True)
            if may_act and link_to in ("anyone", "correct")
            else [p for p in known if may_act],
            "pending": [p for p in inbox_ui.pending_addresses(user) if p["email_id"] == email.pk],
            "paper_application": _paper_application(email),
            "phishing": inbox_phishing.warnings_for([email]).get(email.pk, []),
            "phishing_note": inbox_phishing.WARNING_ONLY,
            # D179: one step from a matched owner's email to an owner question.
            "to_question": inbox_one.question_target(email, user) if may_act else None,
            # D186: Other email to a topic address it was sent to (To or Cc).
            "move_topics": _move_topics(email, user) if may_act else [],
            "moved_to": _moved_to(email),
            # D185: a staff member's emailed reply waiting for them.
            "staff_wait": _staff_wait(email),
            "waited_for": _waited_for(email),
            **_documents_context(email, user, state),
        },
    )


def _arc_context(values, from_files, user) -> dict:
    from arc.services import active_project_types
    from comms import inbox_documents

    return {
        "from_files": from_files,
        "project_types": [t.name for t in active_project_types()] or ["Other"],
        "open_requests": inbox_documents.open_arc_requests(values.get("lot"), user),
    }


def _documents_context(email, user, state) -> dict:
    """The email's documents (D-EMAIL-DOC): what was read, and the forms."""
    from comms import inbox_documents
    from core import background

    rows = inbox_documents.rows_for(email, user)
    if not inbox_documents.worth_showing(rows, state, inbox_ui.may_act(user)):
        rows = []
    run = background.latest(inbox_documents.READ_RUN, f"{email.pk}/") if rows else None
    panel = background.shown(run) if run is not None and run.state != "done" else None
    may_read = bool(rows) and inbox_ui.may_act(user) and inbox_documents.ready()
    return {
        "documents": rows,
        "documents_bill": any(r.place and r.place.key == "bill" for r in rows),
        "may_make": {k for k, _label in inbox_ui.new_kinds_for(user)},
        "documents_read": any(r.read or r.note for r in rows),
        "documents_run": panel,
        "may_read_documents": may_read and (run is None or run.finished) and not email.encrypted,
    }


@login_required
@require_POST
def inbox_read(request, pk):
    """ "Read it and suggest": this email's files (or words) go to the AI."""
    from comms import inbox_documents

    email = _email_post(request, pk)
    try:
        inbox_documents.start_reading(email, actor=request.user)
    except inbox_documents.DocumentsError as exc:
        _error(request, exc)
    return redirect(_back(email) + "#documents")


@login_required
@require_POST
def inbox_use(request, pk):
    """Open the form for one of the email's documents, filled in."""
    from comms import inbox_documents
    from documents.services import DocumentError

    policy.require(request.user, "document.add")
    email = _email_post(request, pk)
    try:
        if "not_policy" in request.POST:
            inbox_documents.not_a_policy(
                email, request.POST["not_policy"], actor=request.user, request=request
            )
            messages.success(request, "Not a policy, then. Choose what it is.")
            return redirect(_back(email) + "#documents")
        return redirect(
            inbox_documents.use(
                email,
                request.POST.get("document", ""),
                actor=request.user,
                place=request.POST.get("place"),
                request=request,
            )
        )
    except (inbox_documents.DocumentsError, DocumentError) as exc:
        _error(request, exc)
    return redirect(_back(email) + "#documents")


def _paper_application(email):
    """0.71.0: the blank paper ARC application this email was matched to."""
    from arc import services as arc_services

    return arc_services.paper_application_for_email(email)


def _email_post(request, pk, permission: str = "inbox.act"):
    policy.require(request.user, permission)
    return inbox_ui.email_for(request.user, pk)


@login_required
@require_POST
def inbox_add(request, pk):
    email = _email_post(request, pk)
    from community.models import Person

    person = None
    if request.POST.get("person"):
        person = get_object_or_404(Person.objects.for_user(request.user), pk=request.POST["person"])
    kind = request.POST.get("kind", "")
    if request.POST.get("item"):
        # The item picker (0.73.0): "kind:number", fetched through scoping below.
        try:
            kind, subject_id = inbox_filing.parse_choice(request.POST["item"])
        except inbox_filing.FilingError as exc:
            _error(request, exc)
            return redirect(_back(email))
    else:
        try:
            subject_id = int(request.POST.get("subject_id") or 0)
        except ValueError:
            subject_id = 0
    if subject_id <= 0:
        messages.error(request, "Choose the item.")
        return redirect(_back(email))
    try:
        inbox_ui.add_to_item(
            email,
            request.user,
            kind=kind,
            subject_id=subject_id,
            person=person,
            confirmed=request.POST.get("confirmed") == "1",
            request=request,
        )
    except PermissionDenied as exc:
        _error(request, exc)
        return redirect(_back(email))
    except REFUSALS as exc:
        _error(request, exc)
        return redirect(_back(email))
    messages.success(request, "Added to the item's thread.")
    return redirect(reverse("inbox"))


@login_required
def inbox_new_item(request, pk):
    """ "Make it a new item": the form opens filled in from the email; nothing
    is saved until Save."""
    policy.require(request.user, "inbox.act")
    user = request.user
    email = inbox_ui.email_for(user, pk)
    kinds = inbox_ui.new_kinds_for(user)
    if not kinds:
        raise PermissionDenied("inbox new item")
    if inbox_ui.on_an_item(email):
        messages.error(request, inbox_ui.ON_AN_ITEM)
        return redirect("inbox_email", pk=email.pk)
    kind = request.POST.get("kind") or request.GET.get("kind") or inbox_ui.default_kind(email)
    if kind not in dict(kinds):
        kind = kinds[0][0]
    from community.models import Lot, Person

    values = inbox_ui.new_item_prefill(email, kind, user)
    from_files = values.pop("from_files", False)
    if request.method == "POST":
        data = {k: request.POST.get(k, "") for k in values}
        data["project_type"] = request.POST.get("project_type", "")
        data["confirmed"] = request.POST.get("confirmed", "")
        try:
            item = inbox_ui.make_new_item(email, kind, user, data=data, request=request)
        except PermissionDenied as exc:
            _error(request, exc)
            values.update(data)
        except REFUSALS as exc:
            _error(request, exc)
            values.update(data)
        else:
            messages.success(request, "Saved. The email is part of it from now on.")
            url = inbox_ui.item_url(
                "records_request" if kind == "records" else ("arc" if kind == "arc" else "request"),
                item.pk,
            )
            return redirect(url or reverse("inbox"))
    from operations.models import RequestType

    return render(
        request,
        "comms/inbox_new_item.html",
        {
            "email": email,
            "kind": kind,
            "kinds": kinds,
            "values": values,
            "people": Person.objects.for_user(user).filter(merged_into__isnull=True),
            "lots": Lot.objects.for_user(user).order_by("street_address"),
            "request_types": RequestType.choices,
            "files": [a for a in inbox_ui.files_of(email, user) if not a.quarantined],
            "trusted": inbox_ui.trusted_people(email),
            "phishing": inbox_phishing.warnings_for([email]).get(email.pk, []),
            "phishing_note": inbox_phishing.WARNING_ONLY,
            **(_arc_context(values, from_files, user) if kind == "arc" else {}),
        },
    )


@login_required
@require_POST
def inbox_link(request, pk):
    email = _email_post(request, pk)
    from community.models import Person

    person = get_object_or_404(
        Person.objects.for_user(request.user), pk=request.POST.get("person") or 0
    )
    save = request.POST.get("save_address") == "1"
    if save:
        # The fresh check, while its approval rule asks for one (D-INBOX-ADDRESS,
        # D-SIMPLER): before anything is done, the POST finished after it.
        policy.require(request.user, "inbox.save_address_propose")
        rule = inbox_ui.SAVE_ADDRESS_RULE
        if approval_rules.fresh_on(rule) and not approval_rules.is_fresh(rule, request):
            return fresh_mfa.ask(request, _back(email))
    try:
        if request.POST.get("link", "1") == "1" and person not in inbox_ui.people_of(email):
            inbox_ui.link_person(email, person, request.user, request=request)
            messages.success(request, f"Linked to {person.display_name}.")
        elif not save:
            messages.info(
                request,
                f"{person.display_name} is already matched to this email: pick them under "
                "Written by when you add it to an item.",
            )
        if save:
            inbox_ui.save_address(email, person, request.user, request=request)
            messages.success(
                request,
                f"Address saved for {person.display_name}: they were emailed about it at "
                "the addresses already on file, and the board was told.",
            )
    except REFUSALS as exc:
        _error(request, exc)
    return redirect(_back(email))


@login_required
@require_POST
def inbox_address_decide(request, pk, decision):
    policy.require(request.user, "inbox.save_address_approve")
    proposal = get_object_or_404(
        InboxAction.objects.for_user(request.user),
        pk=pk,
        kind=InboxActionKind.SAVE_ADDRESS_PROPOSE,
    )
    try:
        st = inbox_ui.decide_save_address(
            proposal, request.user, approve=decision == "approve", request=request
        )
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(
            request,
            "Approved: the address is saved."
            if decision == "approve" and st.state == "applied"
            else "Done.",
        )
    return redirect(reverse("inbox_email", args=[proposal.email_id]))


@login_required
@require_POST
def inbox_file(request, pk):
    email = _email_post(request, pk)
    try:
        tags = _tags_from_post(request)
        inbox_ui.file_email(email, request.user, request=request, tags=tags)
    except PermissionDenied:
        messages.error(request, "Only a board member can create tags.")
        return redirect(_back(email))
    except REFUSALS as exc:
        _error(request, exc)
        return redirect(_back(email))
    messages.success(request, "Filed. It stays searchable and on the person's history.")
    return redirect(reverse("inbox"))


@login_required
@require_POST
def inbox_block(request, pk):
    """Block the sender (address or domain); with ``and_delete`` also delete
    this email in the same step when it is junk (0.71.0)."""
    email = _email_post(request, pk, "inbox.junk")
    back = _list_after(email)
    domain = request.POST.get("scope") == "domain"
    and_delete = request.POST.get("and_delete") == "1"
    try:
        if and_delete:
            inbox_ui.block_and_delete(email, request.user, domain=domain, request=request)
        else:
            inbox_ui.block_sender(email, request.user, domain=domain, request=request)
    except REFUSALS as exc:
        _error(request, exc)
        return redirect(_back(email))
    if and_delete:
        messages.success(
            request,
            "Blocked and deleted: this email is moved to the mailbox's Trash; new mail from "
            "the sender stays in the mailbox and is not shown here.",
        )
    else:
        messages.success(
            request, "Blocked: mail from it stays in the mailbox and is not shown here again."
        )
    return redirect(back)


@login_required
@require_POST
def inbox_delete(request, pk):
    email = _email_post(request, pk, "inbox.junk")
    back = _list_after(email)
    try:
        inbox_ui.delete_junk(email, request.user, request=request)
    except REFUSALS as exc:
        _error(request, exc)
        return redirect(_back(email))
    messages.success(request, "Deleted: moved to the mailbox's Trash.")
    return redirect(back)


@login_required
@require_POST
def inbox_retag(request, pk):
    """Change a filed email's tags (0.73.0): a new action with the new set."""
    email = _email_post(request, pk)
    try:
        tags = _tags_from_post(request)
        inbox_tags.retag(email, tags, request.user, request=request)
    except PermissionDenied:
        messages.error(request, "Only a board member can create tags.")
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(request, "Tags changed. The earlier ones stay in What was done.")
    return redirect(_back(email))


@login_required
@require_POST
def inbox_tag_create(request):
    """Create a tag (board, inbox.configure): from Community settings, or from
    a tag picker while filing (static/js/app.js asks for JSON and adds the new
    tag to the picker, chosen, without leaving the page)."""
    from django.http import JsonResponse

    policy.require(request.user, "inbox.configure")
    wants_json = "application/json" in request.headers.get("Accept", "")
    try:
        tag, created = inbox_tags.create_tag(
            request.POST.get("name", ""),
            request.user,
            description=request.POST.get("description", ""),
            request=request,
        )
    except inbox_tags.TagError as exc:
        if wants_json:
            return JsonResponse({"error": str(exc)}, status=400)
        _error(request, exc)
        return redirect(_settings_back())
    if wants_json:
        return JsonResponse({"id": tag.pk, "name": tag.name, "created": created})
    messages.success(request, "Tag created." if created else "That tag already exists.")
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_tag_toggle(request, pk):
    policy.require(request.user, "inbox.configure")
    from comms.models import InboxTag

    tag = get_object_or_404(InboxTag, pk=pk)
    inbox_tags.set_active(
        tag, active=request.POST.get("active") == "1", actor=request.user, request=request
    )
    state = "unarchived" if tag.active else "archived"
    messages.success(request, f"Tag “{tag.name}” {state}.")
    return redirect(_settings_back())


# --- Inbox speed (0.74.0) ----------------------------------------------------------------------


def _speed(request, fn, done: str, back: str):
    try:
        fn()
    except PermissionDenied:
        messages.error(request, "You cannot do that here.")
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(request, done)
    return redirect(back)


@login_required
@require_POST
def inbox_claim(request, pk):
    """ "I'm handling this", or take it over with a note (board, manager)."""
    email = _email_post(request, pk, "inbox.claim")
    note = request.POST.get("note", "")
    back = request.POST.get("back") == "list"
    return _speed(
        request,
        lambda: inbox_speed.claim(email, request.user, note=note, request=request),
        "You're handling it: the board and the manager see your name on it.",
        reverse("inbox") + _list_query(request.POST) if back else _back(email),
    )


@login_required
@require_POST
def inbox_release(request, pk):
    email = _email_post(request, pk, "inbox.claim")
    return _speed(
        request,
        lambda: inbox_speed.release(email, request.user, request=request),
        "You're no longer handling it.",
        _back(email),
    )


@login_required
@require_POST
def inbox_snooze(request, pk):
    email = _email_post(request, pk, "inbox.snooze")
    until = request.POST.get("until", "")
    note = request.POST.get("note", "")
    return _speed(
        request,
        lambda: inbox_speed.snooze(email, request.user, until, note=note, request=request),
        "Snoozed: it comes back to the Inbox, and to your My items, on that date.",
        reverse("inbox"),
    )


@login_required
@require_POST
def inbox_unsnooze(request, pk):
    email = _email_post(request, pk, "inbox.snooze")
    return _speed(
        request,
        lambda: inbox_speed.end_snooze(email, request.user, request=request),
        "Back in the Inbox.",
        _back(email),
    )


@login_required
@require_POST
def inbox_follow_up(request, pk):
    email = _email_post(request, pk, "inbox.follow_up")
    until = request.POST.get("until", "")
    note = request.POST.get("note", "")
    return _speed(
        request,
        lambda: inbox_speed.follow_up(email, request.user, until, note=note, request=request),
        "Reminder set: it shows in your My items on that date.",
        _back(email),
    )


@login_required
@require_POST
def inbox_follow_up_done(request, pk, action_id):
    email = _email_post(request, pk, "inbox.follow_up")
    reminder = get_object_or_404(
        InboxAction.objects.for_user(request.user),
        pk=action_id,
        email=email,
        kind=InboxActionKind.FOLLOW_UP,
        actor=request.user,
    )
    return _speed(
        request,
        lambda: inbox_speed.follow_up_done(reminder, request.user, request=request),
        "Reminder done.",
        _back(email),
    )


@login_required
@require_POST
def inbox_digest_choice(request):
    """A board member turns the daily Inbox email on or off for their own
    login."""
    policy.require(request.user, "inbox.digest")
    daily = request.POST.get("daily") == "1"
    return _speed(
        request,
        lambda: inbox_speed.set_digest(request.user, daily=daily, request=request),
        "Daily Inbox email " + ("on." if daily else "off for your login."),
        reverse("inbox"),
    )


@login_required
@require_POST
def inbox_rule_create(request):
    policy.require(request.user, "inbox.configure")
    p = request.POST
    return _speed(
        request,
        lambda: inbox_speed.create_rule(
            request.user,
            name=p.get("name", ""),
            match=p.get("match", ""),
            value=p.get("value", ""),
            tag_id=p.get("tag") or None,
            precheck=p.get("precheck") == "1",
            item=p.get("item", ""),
            request=request,
        ),
        "Filing rule added. It suggests; a person still files.",
        _settings_back(),
    )


@login_required
@require_POST
def inbox_rule_toggle(request, pk):
    policy.require(request.user, "inbox.configure")
    from comms.models import InboxFilingRule

    rule_obj = get_object_or_404(InboxFilingRule, pk=pk)
    active = request.POST.get("active") == "1"
    return _speed(
        request,
        lambda: inbox_speed.set_rule_active(
            rule_obj, active=active, actor=request.user, request=request
        ),
        "Filing rule switched " + ("on." if active else "off."),
        _settings_back(),
    )


@login_required
@require_POST
def inbox_reply_save(request):
    """Create a saved reply, or change one (``reply`` names it)."""
    policy.require(request.user, "inbox.configure")
    from comms.models import InboxSavedReply

    reply = None
    if request.POST.get("reply"):
        reply_id = (_int_list([request.POST["reply"]]) or [0])[0]
        reply = get_object_or_404(InboxSavedReply, pk=reply_id)
    return _speed(
        request,
        lambda: inbox_speed.save_reply(
            request.user,
            title=request.POST.get("title", ""),
            body=request.POST.get("body", ""),
            reply=reply,
            request=request,
        ),
        "Saved reply changed." if reply else "Saved reply added.",
        _settings_back(),
    )


@login_required
@require_POST
def inbox_reply_toggle(request, pk):
    policy.require(request.user, "inbox.configure")
    from comms.models import InboxSavedReply

    reply = get_object_or_404(InboxSavedReply, pk=pk)
    active = request.POST.get("active") == "1"
    return _speed(
        request,
        lambda: inbox_speed.set_reply_active(
            reply, active=active, actor=request.user, request=request
        ),
        "Saved reply " + ("unarchived." if active else "archived."),
        _settings_back(),
    )


def _list_after(email) -> str:
    """The tab an email came from: Filed for filed mail, else Other email."""
    from comms.inbox import current_state
    from comms.models import InboxState

    if current_state(email) == InboxState.FILED:
        return inbox_list.address("filed")
    return inbox_list.address("unsorted")


@login_required
def inbox_attachment(request, pk, file_id):
    """An email's file, streamed only after the email's own scoped check, and
    never while quarantined or not scanned clean."""
    policy.require(request.user, "inbox.view")
    email = inbox_ui.email_for(request.user, pk)
    att = next((a for a in inbox_ui.files_of(email, request.user) if a.pk == file_id), None)
    if att is None or not att.released:
        raise Http404
    from django.http import FileResponse

    from audit.services import record_event
    from documents.validation import download_filename

    stream = att.file.open("rb")
    # Every file opened from the inbox is in the audit log, as other private files are.
    try:
        record_event(
            "inbox.attachment_downloaded",
            request=request,
            actor=request.user,
            target=email,
            metadata={"email_id": email.pk, "attachment_id": att.pk},
        )
    except Exception:
        stream.close()
        raise
    response = FileResponse(
        stream,
        as_attachment=True,
        filename=download_filename(att.original_filename, att.content_type),
        content_type=att.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


# --- Settings (posted from the Community settings section) ----------------------------------


def _settings_back() -> str:
    return reverse("community_settings") + "#sec-inbox"


@login_required
@require_POST
def inbox_settings_save(request):
    policy.require(request.user, "inbox.configure")
    try:
        inbox_ui.save_settings(
            actor=request.user,
            company=request.POST.get("company"),
            months=request.POST.get("keep_months") or None,
            request=request,
        )
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(request, "Inbox settings saved.")
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_topic_add(request):
    policy.require(request.user, "inbox.configure")
    try:
        inbox_ui.add_topic(
            local_part=request.POST.get("local_part", ""),
            kind=request.POST.get("kind", ""),
            label=request.POST.get("label", ""),
            actor=request.user,
            request=request,
        )
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(request, "Topic address added.")
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_topic_toggle(request, pk):
    policy.require(request.user, "inbox.configure")
    topic = get_object_or_404(InboxTopicAddress, pk=pk)
    inbox_ui.set_topic_active(
        topic, active=request.POST.get("active") == "1", actor=request.user, request=request
    )
    messages.success(request, "Topic address switched " + ("on." if topic.active else "off."))
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_topic_reading(request, pk):
    """D-EMAIL-DOC: whether mail sent to this address is read by the AI."""
    policy.require(request.user, "inbox.configure")
    topic = get_object_or_404(InboxTopicAddress, pk=pk)
    on = request.POST.get("on") == "1"
    try:
        inbox_ui.set_topic_reading(topic, on=on, actor=request.user, request=request)
    except inbox_ui.InboxUIError as exc:
        messages.error(request, str(exc))
        return redirect(_settings_back())
    messages.success(
        request,
        f"Mail sent to {topic.local_part}@ from now on is read when it arrives."
        if on
        else f"Mail sent to {topic.local_part}@ is no longer read by itself.",
    )
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_unblock(request, pk):
    policy.require(request.user, "inbox.configure")
    block = get_object_or_404(InboxBlockedSender, pk=pk)
    try:
        inbox_ui.unblock_sender(block, request.user, request=request)
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(request, "Unblocked: new mail from it is read again.")
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_purge(request):
    policy.require(request.user, "inbox.purge")
    try:
        outcome, _ = inbox_ui.request_purge(
            request.POST.get("months"), request.user, request=request
        )
    except PermissionDenied as exc:
        _error(request, exc)
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(
            request,
            "Purged. What the portal shows stays: only the stored originals went."
            if outcome == "done"
            else "The purge waits for a second board member to agree.",
        )
    return redirect(_settings_back())


@login_required
@require_POST
def inbox_purge_decide(request, pk):
    policy.require(request.user, "inbox.purge_approve")
    proposal = get_object_or_404(
        InboxAction.objects.for_user(request.user), pk=pk, kind=InboxActionKind.PURGE_PROPOSE
    )
    try:
        inbox_ui.decide_purge(proposal, request.user, request=request)
    except PermissionDenied as exc:
        _error(request, exc)
    except REFUSALS as exc:
        _error(request, exc)
    else:
        messages.success(request, "Approved: the stored originals were purged.")
    return redirect(_settings_back())


# --- A person's Communication tab ------------------------------------------------------------


@login_required
def person_communication(request, pk):
    policy.require(request.user, "inbox.view")
    if not inbox_ui.sees_all(request.user):
        raise PermissionDenied("communication")
    from community.models import Person

    person = get_object_or_404(Person.objects.for_user(request.user), pk=pk)
    rows = inbox_ui.communication_for(person, request.user)
    return render(
        request,
        "comms/person_communication.html",
        {
            "person": person,
            "rows": rows,
            "may_open_person": policy.can(request.user, "person.manage"),
        },
    )


# --- 0.86.0 (D185): one's own emailed reply, held for one to confirm ------------------------


@login_required
def inbox_staff_reply(request, pk):
    """Only the staff member the thread email was sent to opens it (404 for
    everyone else, the auditor included). GET shows the text, the item and
    why it waits; POST ``do`` = ``reply`` | ``note`` | ``not_mine``."""
    from comms import inbox_staff_reply as staff_reply

    policy.require(request.user, "inbox.view")
    email = staff_reply.held_email(pk, request.user)
    found = staff_reply.thread_item(email, request.user)
    if request.method == "POST":
        do = request.POST.get("do", "")
        try:
            if do == "not_mine":
                staff_reply.not_mine(email, request.user, request=request)
                messages.success(
                    request, "Marked as not from you. It stays in the Inbox for the board to sort."
                )
                return redirect(reverse("my_items"))
            if do != "reply":
                # D185 / review M1: no internal note from an email; write one
                # in the item's own note box.
                messages.error(request, "Choose what to do with it.")
                return redirect(reverse("inbox_staff_reply", args=[email.pk]))
            message = staff_reply.confirm(email, request.user, request=request)
        except staff_reply.StaffReplyError as exc:
            _error(request, exc)
            return redirect(reverse("inbox_staff_reply", args=[email.pk]))
        messages.success(request, "Posted as your reply.")
        if found is None:
            return redirect(reverse("my_items"))
        return redirect(f"{_item_url(found)}#msg-{message.pk}")
    kind_label = ""
    if found:
        from comms import threads

        kind_label = threads.describe(found[0], found[1])[0]
    return render(
        request,
        "comms/inbox_staff_reply.html",
        {
            "email": email,
            "item": found[1] if found else None,
            "item_name": kind_label,
            "item_url": _item_url(found) if found else "",
            "reason": staff_reply.REASON_WORDS.get(staff_reply.reason(email), ""),
        },
    )


def _item_url(found) -> str:
    from comms import threads

    return reverse(threads.DETAIL_URLS[found[0]], args=[found[1].pk])


def _move_topics(email, user) -> list:
    from comms import inbox_topic_move

    return inbox_topic_move.choices(email) if inbox_ui.sees_all(user) else []


def _moved_to(email):
    from comms import inbox_topic_move

    return inbox_topic_move.moved_to(email) if inbox_ui.is_other(email) else None


def _staff_wait(email) -> bool:
    from comms import inbox_staff_reply

    return inbox_staff_reply.waits_for_its_staff_member(email)


def _waited_for(email) -> str:
    from comms import inbox_staff_reply

    return inbox_staff_reply.waited_for(email)


# --- 0.86.0 (D186): Other email moved to its topic address ----------------------------------


@login_required
@require_POST
def inbox_move_topic(request, pk):
    from comms import inbox_topic_move

    email = _email_post(request, pk)
    try:
        action = inbox_topic_move.move(
            email, request.user, request.POST.get("topic"), request=request
        )
    except inbox_topic_move.TopicMoveError as exc:
        _error(request, exc)
        return redirect(_back(email))
    messages.success(request, f"Moved to {action.topic.local_part}@.")
    return redirect(inbox_list.address(f"t-{action.topic.local_part}"))
