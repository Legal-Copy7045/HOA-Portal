"""The progress fragment of a background run (core/background.py). Only the
person who asked, or someone allowed to do that work, sees it; anyone else
gets 404, like any record out of scope."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render

from core import background
from core.models import BackgroundRun


@login_required
def background_status(request, pk: int):
    run = BackgroundRun.objects.filter(pk=pk).first()
    if run is None or not background.may_watch(request.user, run):
        raise Http404
    response = render(request, "core/_background_status.html", background.context(run))
    response["Cache-Control"] = "no-store"
    return response
