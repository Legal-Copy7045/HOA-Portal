"""Hub pages that hold rarely used links, so the sidebar stays short."""

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render

from core import nav_labels, navigation, policy

PAGES = {
    "settings_hub": (
        "Settings",
        "Set-up pages the board uses now and then. Each page is open only to the roles"
        " that manage it.",
    ),
}
SITE_SETTINGS_PAGE = (
    nav_labels.SITE_SETTINGS,
    "The portal's logo and sign-in page picture, and the site's tools.",
)


def _hub(request, name, template="core/hub.html", **extra):
    links = navigation.hub_links(request, name)
    if not links:
        groups = policy.roles_for(request.user).groups
        if any(navigation.allowed(groups, row[3]) for row in navigation.HUBS[name]):
            raise Http404  # allowed, but every page here is switched off
        raise PermissionDenied
    heading, subtitle = PAGES[name]
    if name == "settings_hub" and nav_labels.settings_label(request.user) != heading:
        # A sysadmin's hub holds only site pieces (Branding, Demo data): it is
        # "Site settings", as their menu says (WD-002).
        heading, subtitle = SITE_SETTINGS_PAGE
    return render(
        request,
        template,
        {
            "heading": heading,
            "subtitle": subtitle,
            "links": links,
            # Items for the hub page itself, beside the tiles' own counts (D89).
            "own_count": navigation.waiting_counts(request).get(name, 0),
            **extra,
        },
    )


@login_required
def settings_hub(request):
    """Settings. For the board (0.78.0, owner 2026-12-05) its pages grouped
    under seven headings (navigation.SETTINGS_GROUPS), the Setup guide's card
    (where the run stands and every step, WT-004) first under Setup. Other
    roles get the plain hub."""
    if not policy.can(request.user, "community.manage_rules"):
        return _hub(request, "settings_hub")
    from community.setup_views import setup_front

    every = navigation.hub_links(request, "settings_hub")
    by_name = {link["name"]: link for link in every}
    groups = []
    for title, names in navigation.SETTINGS_GROUPS:
        links = [by_name[n] for n in names if n in by_name]
        if links or title == navigation.SETTINGS_GROUPS[0][0]:
            groups.append({"title": title, "key": title.lower().split(" ")[0], "links": links})
    # "Finish the Setup guide" and the hub's own items wait on the guide's
    # card, so the page's numbers add up to the menu bubble (D89).
    setup_count = navigation.waiting_counts(request).get("settings_hub", 0) + sum(
        link["count"] for link in every if link["name"] == "setup_home"
    )
    heading, _subtitle = PAGES["settings_hub"]
    front = setup_front()
    return render(
        request,
        "community/setup/home.html",
        {
            **front,
            "import_offered": _import_offered(request, front),
            "heading": heading,
            "groups": groups,
            "setup_count": setup_count,
            "settings_front": True,
        },
    )


def _import_offered(request, front) -> bool:
    """D-CONFIG: "Start from an exported configuration" beside starting from
    scratch, while no setup step is done and the install is blank (the
    import page and its service refuse otherwise too)."""
    if front["finished"] or not policy.can(request.user, "config.import"):
        return False
    if front["run"] and any(s["state"] for s in front["steps"]):
        return False
    from community import config_transfer

    return config_transfer.is_blank()


@login_required
def section_hub(request, hub):
    """A work section's overview (D145): every page of the section this
    person may open, as tiles with their own waiting counts; the rare pages
    are reached only from here. 403 for someone who may open none."""
    if hub not in navigation.SECTION_HUBS:
        raise Http404
    links = navigation.section_hub_links(request, hub)
    if not links:
        raise PermissionDenied
    section, subtitle, _rows = navigation.SECTION_HUBS[hub]
    return render(
        request,
        "core/hub.html",
        {
            "heading": f"{section} overview",
            "subtitle": subtitle,
            "links": links,
            "own_count": navigation.waiting_counts(request).get(hub, 0),
            "section_hub": True,
        },
    )


@login_required
def community_info(request):
    """About the community is part of Our community since 0.89.0 (owner
    2026-12-09: one page): its Board and committees and owner directory
    tiles are cards there. The old address forwards permanently, keeping its
    query string, to anyone who may open Our community (403 otherwise, as
    there)."""
    from django.http import HttpResponsePermanentRedirect
    from django.urls import reverse

    policy.require(request.user, "community.overview")
    target = reverse("our_community")
    query = request.GET.urlencode()
    return HttpResponsePermanentRedirect(f"{target}?{query}" if query else target)


@login_required
def our_community(request):
    """Our community (0.81.0, owner 2026-12-06): coming up, have your say,
    board and committees, the neighbor directory (a count), places to book,
    projects and news; each card only where the viewer may open its page and
    its feature is on. Since 0.89.0 also the About the community hub."""
    from core import our_community as oc

    policy.require(request.user, "community.overview")
    return render(request, "core/our_community.html", {"oc": oc.build(request.user, request)})


@login_required
def finance_more(request):
    """The More finance hub became the Finance overview (D89)."""
    policy.require(request.user, "finance.view")
    return redirect("finance_overview")
