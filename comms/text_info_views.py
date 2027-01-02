"""The texting terms and privacy page and the contact card (D-TEXT-CHOICES)."""

from __future__ import annotations

from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from comms import sms, sms_helper, text_info
from core import policy


@never_cache
@require_safe
def text_terms(request):
    """How the association texts its owners and what it does with their
    numbers. No sign-in (D-TEXT-CHOICES, owner card 2026-12-22): phone
    companies read it before they carry the texts, so it also answers before
    texting is switched on. Fixed words: no form, and nothing about an owner."""
    from community.models import CommunityProfile

    return render(
        request,
        "comms/text_terms.html",
        {
            "sending_number": text_info.shown_number(),
            "helper_on": sms_helper.available(),
            "help_contact": CommunityProfile.get().signin_help_contact.strip(),
        },
    )


@login_required
@require_safe
def text_contact(request):
    """The sending number as a contact card, for anyone who may get texts."""
    policy.require(request.user, "sms.opt_in")
    if not sms.available(request) or not sms.can_send() or not text_info.sending_number():
        raise Http404
    return text_info.vcard_response(request.user)
