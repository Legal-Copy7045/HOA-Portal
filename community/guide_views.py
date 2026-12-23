"""The Community guide's pages (D-COMMUNITY-GUIDE; ``community/community_guide.py``).

Help, Community guide: the owners' page (``community_guide.view``). The board's pages
(``community_guide.edit``): Needs the board (questions Acorn couldn't answer, answers past
their check date, how full the guide is), every topic, the board's own questions and
answers, a topic's form, a question and answer's form, and the import of a file of answers.
Feature ``community_guide``: every page answers 404 while it is off (core.features).
"""

from __future__ import annotations

import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from community import community_guide as cg
from community import guide_catalogue as catalogue
from core import policy

TABS = (("needs", "Needs the board"), ("all", "All topics"), ("qa", "Board questions and answers"))


@login_required
def community_guide(request):
    policy.require(request.user, cg.VIEW)
    q = (request.GET.get("q") or "").strip()[:100]
    found = cg.search(q) if q else None
    return render(
        request,
        "community/community_guide/page.html",
        {
            "q": q,
            "found": found,
            "groups": cg.sections_with(cg.items()),
            "can_edit": policy.can(request.user, cg.EDIT),
        },
    )


@login_required
def community_guide_manage(request):
    policy.require(request.user, cg.EDIT)
    tab = request.GET.get("tab") or "needs"
    if tab not in dict(TABS):
        tab = "needs"
    context = {"tab": tab, "tabs": TABS, "counts": cg.counts()}
    if tab == "needs":
        context.update(
            gaps=cg.gaps(),
            stale=cg.needs_checking(),
            sections=cg.section_counts(),
        )
    elif tab == "all":
        context["groups"] = cg.sections_with(cg.items(include_blank=True))
    else:
        context["answers"] = [i for i in cg.items(include_blank=True) if i.is_qa]
        context["guidance"] = cg.guidance_items()
    return render(request, "community/community_guide/manage.html", context)


def _manage_url(tab: str = "needs", anchor: str = "") -> str:
    url = reverse("community_guide_manage")
    if tab != "needs":
        url += f"?tab={tab}"
    return url + (f"#{anchor}" if anchor else "")


@login_required
@require_http_methods(["GET", "POST"])
def community_guide_edit(request, key):
    policy.require(request.user, cg.EDIT)
    item = cg.get_item(key)
    if item is None or item.is_qa:
        raise Http404
    topic = item.topic
    error, posted = "", None
    if request.method == "POST":
        action = request.POST.get("action", "save")
        try:
            if action == "checked":
                cg.mark_checked(key, actor=request.user, request=request)
                messages.success(request, f"{topic.title}: marked still right today.")
                return redirect(_manage_url())
            if action in ("off", "on"):
                cg.switch(key, off=action == "off", actor=request.user, request=request)
                messages.success(
                    request,
                    f"{topic.title} is switched off for this community."
                    if action == "off"
                    else f"{topic.title} is back on.",
                )
                return redirect(_manage_url("all", f"g-{key}"))
            values = {f.key: request.POST.get(f"v_{f.key}", "") for f in topic.fields}
            posted = {
                "values": values,
                "note": request.POST.get("note", ""),
                "runner": request.POST.get("runner", ""),
                "link": request.POST.get("link", ""),
                "check_months": request.POST.get("check_months", ""),
            }
            cg.save_topic(
                key,
                values=values,
                note=posted["note"],
                runner=posted["runner"],
                link=posted["link"],
                check_months=posted["check_months"],
                actor=request.user,
                request=request,
            )
        except cg.GuideError as exc:
            error = str(exc)
        else:
            note = cg.warnings(" ".join([*values.values(), posted["note"]]))
            messages.success(request, f"{topic.title} saved. Owners and Acorn see it now.")
            for w in note:
                messages.warning(request, w)
            return redirect(_manage_url("all", f"g-{key}"))
    entry = item.entry
    form = posted or {
        "values": dict(entry.values) if entry else {},
        "note": entry.note if entry else "",
        "runner": entry.runner if entry else "",
        "link": entry.link if entry else "",
        "check_months": str(entry.check_months if entry else topic.check_months),
    }
    return render(
        request,
        "community/community_guide/topic_form.html",
        {
            "item": item,
            "topic": topic,
            "fields": [(f, form["values"].get(f.key, "")) for f in topic.fields],
            "form": form,
            "error": error,
            "check_choices": cg.CHECK_CHOICES,
            "history": cg.history(key),
            "section": catalogue.SECTION_BY_KEY.get(topic.section),
        },
        status=400 if error else 200,
    )


def _kind(item, asked) -> str:
    """ "answer" or "guidance": a saved one keeps its kind; a new one is what was chosen."""
    if item is not None:
        return "guidance" if item.is_guidance else "answer"
    return "guidance" if asked == "guidance" else "answer"


@login_required
@require_http_methods(["GET", "POST"])
def community_guide_answer(request, key=None):
    policy.require(request.user, cg.EDIT)
    item = None
    if key is not None:
        item = cg.get_item(key)
        if item is None or not item.is_qa:
            raise Http404
    error = ""
    if request.method == "POST":
        form = {
            "question": request.POST.get("question", ""),
            "answer": request.POST.get("answer", ""),
            "wordings": request.POST.get("wordings", ""),
            "section": request.POST.get("section", "qa"),
            "runner": request.POST.get("runner", ""),
            "link": request.POST.get("link", ""),
            "check_months": request.POST.get("check_months", "12"),
            "count": request.POST.get("count", ""),
            "kind": _kind(item, request.POST.get("kind")),
        }
        try:
            if request.POST.get("action") == "remove" and key is not None:
                cg.remove_answer(key, actor=request.user, request=request)
                messages.success(
                    request,
                    "Taken down. Acorn no longer follows that guidance."
                    if item.is_guidance
                    else "Taken down. Acorn no longer gives that answer.",
                )
                return redirect(_manage_url("qa"))
            cg.save_answer(
                key,
                question=form["question"],
                answer=form["answer"],
                wordings=form["wordings"],
                section=form["section"],
                runner=form["runner"],
                link=form["link"],
                check_months=form["check_months"],
                actor=request.user,
                request=request,
                # A new question a live board answer already has is refused (two board
                # members answering one Helper insights question at once).
                refuse_answered=key is None,
                guidance=form["kind"] == "guidance",
            )
        except cg.GuideError as exc:
            error = str(exc)
        else:
            if form["kind"] == "guidance":
                messages.success(request, "Saved. Acorn follows it for questions like this.")
            else:
                messages.success(request, "Saved. Acorn answers it from now on.")
                for w in cg.warnings(form["answer"]):
                    messages.warning(request, w)
            return redirect(_manage_url("qa"))
    elif item is not None:
        e = item.entry
        form = {
            "question": e.question,
            "answer": e.note,
            "wordings": e.wordings,
            "section": e.section,
            "runner": e.runner,
            "link": e.link,
            "check_months": str(e.check_months),
            "count": "",
            "kind": _kind(item, None),
        }
    else:
        # From a group of questions Acorn couldn't answer: the question and its wordings.
        asked = [w.strip()[: cg.MAX_QUESTION] for w in request.GET.getlist("w") if w.strip()]
        form = {
            "question": (request.GET.get("q") or (asked[0] if asked else ""))[: cg.MAX_QUESTION],
            "answer": "",
            "wordings": "\n".join(w for w in asked if w != request.GET.get("q"))[:2000],
            "section": "qa",
            "runner": "",
            "link": "",
            "check_months": "12",
            "count": (request.GET.get("n") or "")[:4],
            "kind": _kind(None, request.GET.get("kind")),
        }
    match = None
    if item is None and form["question"]:
        topic = cg.topic_for(set(cg.words_of(form["question"])))
        current = cg.current().get(topic.key) if topic else None
        if topic is not None and topic in cg.topics() and not cg.filled(current):
            match = topic
    return render(
        request,
        "community/community_guide/answer_form.html",
        {
            "item": item,
            "form": form,
            "error": error,
            "match": match,
            "sections": [*catalogue.SECTIONS, catalogue.QA_SECTION],
            "check_choices": cg.CHECK_CHOICES,
            "history": cg.history(key) if key else [],
        },
        status=400 if error else 200,
    )


@login_required
@require_http_methods(["GET", "POST"])
def community_guide_import(request):
    policy.require(request.user, cg.EDIT)
    error, text, done = "", "", None
    if request.method == "POST":
        text = request.POST.get("answers", "")
        try:
            done = cg.import_answers(text.encode("utf-8"), actor=request.user, request=request)
        except cg.GuideError as exc:
            error = str(exc)
        else:
            messages.success(
                request,
                f"Imported: {done['filled']} topic{'s' if done['filled'] != 1 else ''} filled, "
                f"{done['added']} question{'s' if done['added'] != 1 else ''} added, "
                f"{done['off']} switched off. {done['kept']} already answered were kept.",
            )
            return redirect(_manage_url("all"))
    return render(
        request,
        "community/community_guide/import.html",
        {"error": error, "text": text if error else "", "max_bytes": cg.MAX_IMPORT_BYTES},
        status=400 if error else 200,
    )


@login_required
@require_http_methods(["GET"])
def community_guide_export(request):
    """The guide's answers as a file the Import page reads back (board only)."""
    policy.require(request.user, cg.EDIT)
    data = cg.export_answers(actor=request.user, request=request)
    day = timezone.localdate().isoformat()
    response = HttpResponse(
        json.dumps(data, indent=1, ensure_ascii=False) + "\n",
        content_type="application/json; charset=utf-8",
    )
    response["Content-Disposition"] = f'attachment; filename="community-guide-answers-{day}.json"'
    response["Cache-Control"] = "no-store"
    return response
