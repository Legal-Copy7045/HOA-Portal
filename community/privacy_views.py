"""The public privacy policy and its edit page (D-PRIVACY-POLICY)."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from community import clarity, privacy_policy
from community.models import CommunityProfile
from core import features, policy


@never_cache
@require_safe
def privacy_page(request):
    """The association's privacy policy. No sign-in (D-PRIVACY-POLICY, owner
    2026-12-22). No form, and nothing about an owner."""
    from comms import text_info

    return render(
        request,
        "community/privacy.html",
        {
            "policy_html": privacy_policy.html(),
            "updated_on": privacy_policy.updated_on(),
            "services": privacy_policy.services(),
            "clarity_on": bool(clarity.active_project_id()),
            "clarity_since": clarity.on_since(),
            "clarity_wording": clarity.masking() == clarity.WORDING,
            "periods": privacy_policy.periods(),
            "contact_email": text_info.board_email(public=True),
            "help_contact": CommunityProfile.get().signin_help_contact.strip(),
            # Never sends anyone to a Help page that refuses them (a former
            # owner) or is switched off.
            "can_ask": policy.can(request.user, "help.view")
            and features.enabled("owner_help", request),
            "can_edit": policy.can(request.user, privacy_policy.PERMISSION),
        },
    )


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def privacy_edit(request):
    """A board member rewrites the policy; saving publishes it at once."""
    policy.require(request.user, privacy_policy.PERMISSION)
    context = privacy_policy.edit_context()
    status = 200
    if request.method == "POST":
        text = request.POST.get("body", "")
        try:
            privacy_policy.save(
                text,
                actor=request.user,
                request=request,
                based_on=request.POST.get("version", ""),
            )
        except privacy_policy.PolicyError as exc:
            # Shown again with what was typed (CLAUDE.md "Forms").
            context, status = privacy_policy.edit_context(text, str(exc)), 400
            if not isinstance(exc, privacy_policy.NewerVersion):
                context["version"] = request.POST.get("version", "")
        else:
            messages.success(request, "Published. Everyone sees the new policy now.")
            return redirect(reverse("privacy_policy"))
    return render(request, "community/privacy_edit.html", context, status=status)
