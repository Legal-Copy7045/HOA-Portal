import logging

from django.conf import settings
from django.http import HttpRequest

logger = logging.getLogger(__name__)


def site(request: HttpRequest) -> dict:
    from core import environment
    from core.site_name import short_name

    # The test box (D132): every page, signed in or not, carries the banner.
    data = {"SITE_NAME": settings.SITE_NAME, "SHORT_NAME": short_name()}
    if environment.is_test():
        data["test_environment_banner"] = environment.BANNER_TEXT
    return data


def branding(request):
    """The logo and icons for every page (D126): the uploaded logo or the
    default leaf mark. ``site_logo`` is the logo; ``brand`` holds the tab icon
    and the home-screen icon addresses."""
    from django.templatetags.static import static
    from django.urls import reverse

    from community import branding as brand

    lg = brand.logo("lockup")
    version = lg.url.partition("?")[2]
    suffix = f"?{version}" if version else ""
    custom_icons = brand.has_custom_icons()
    favicon_url = static("img/favicon.svg") if lg.is_default else lg.url
    favicon_type = "image/svg+xml" if lg.is_default else lg.content_type
    # D182: the tab icon follows the person's scheme (with a tint dot on a test
    # or development site); an uploaded logo stays as uploaded.
    touch_icon = static("img/apple-touch-icon.png")
    try:
        from core import appearance, env_appearance, scheme_icons

        _mode, scheme = appearance.for_user(getattr(request, "user", None))
        if lg.is_default or env_appearance.tint():
            favicon_url = reverse("scheme_favicon") + f"?s={scheme}&t={env_appearance.tint()[1:]}"
            favicon_type = "image/svg+xml"
        if lg.is_default:
            # The home-screen icon follows the site's default (an app cannot change per person).
            touch_icon = static(
                scheme_icons.static_path(env_appearance.site_default(), "apple-touch-icon.png")
            )
    except Exception:  # nosec B110 - the icon never breaks a page
        logger.debug("scheme icon unavailable", exc_info=True)
    return {
        "site_logo": lg,
        "brand": {
            "favicon_url": favicon_url,
            "favicon_type": favicon_type,
            "touch_icon_url": (
                reverse("branding_icon", args=[180]) + suffix
                if custom_icons and not lg.is_default
                else touch_icon
            ),
        },
    }


def appearance(request):
    """The person's color mode and scheme and the site's tab tint (D182), for
    every page, signed in or not."""
    from core import appearance as appearance_module

    try:
        return appearance_module.context(request)
    except Exception:  # appearance never breaks a page
        return {"ui_scheme": "oak", "ui_theme": ""}


def navigation(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    from accounts import setup

    # During the guided sign-in setup the sidebar stays hidden (UX review #2).
    signin_setup = setup.state(request)
    if signin_setup is not None:
        return {"signin_setup": signin_setup}
    # The owner setup wizard (D-OWNER-SETUP) is full screen: no sidebar either.
    match = getattr(request, "resolver_match", None)
    if match is not None and (match.url_name or "").startswith("owner_setup"):
        return {"owner_setup_page": True}
    from community.models import Person
    from core import navigation as nav
    from core.scoping import system_access

    data = nav.build(request)
    # Labels that depend on the reader (Site settings, Votes and results).
    from core import nav_labels, policy

    nav_labels.apply(data, policy.roles_for(request.user).groups)
    with system_access("sidebar display name"):
        person = Person.objects.filter(user=request.user).only("display_name").first()
    data["display_name"] = person.display_name if person else request.user.email
    # D58: while the lock after a self-service recovery lasts, every page says so.
    from accounts.recovery import for_every_page, when

    until, waiting = for_every_page(request.user)
    data["recovery_locked_until"] = when(until) if until else ""
    # Someone still signed in is told of a recovery they may not have started: the emails
    # about it may be read by whoever did (D-RECOVERY-SEEN).
    on_its_page = match is not None and match.url_name == "account_recovery_status"
    data["recovery_waiting"] = waiting and not on_its_page
    # 0.89.0: what this page's menu or tile count stands for (core.waiting_strip).
    from core import waiting_strip

    try:
        data["waiting_strip"] = waiting_strip.strip(request, data)
    except Exception:  # a count's explanation must never break the page
        data["waiting_strip"] = None
    return {"nav": data}


# Signed-in pages shown full screen like the sign-in page, with its picture.
BACKGROUND_SIGNED_IN = frozenset(
    {
        "owner_setup",
        "owner_setup_step",
        "owner_setup_try",
        # Pay codes on paper statements (D-PAY-CODE): the same picture for whoever opens them.
        "pay_code",
        "pay_code_open",
        "pay_guest",
        "pay_guest_return",
        "pay_guest_account",
        # D-VERIFY-PUBLIC: the no-sign-in Verify page.
        "public_verify",
        "public_certificate",
        # D-TEXT-CHOICES: the no-sign-in texting terms and privacy page.
        "text_terms",
        # D-PRIVACY-POLICY: the no-sign-in privacy policy.
        "privacy_policy",
    }
)


def login_background(request):
    """The sign-in page picture, for pages shown before signing in and the
    full-screen owner setup steps (owner 2026-12-19: "it should use the
    portal's background images"): the desktop and phone pictures' sources
    (``community.branding.background_sources``)."""
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        from accounts import setup

        match = getattr(request, "resolver_match", None)
        name = getattr(match, "url_name", None)
        # The guided sign-in setup is full screen too (owner 2026-12-30). Outside it
        # these pages have the menu, and base.html draws no picture there.
        if name not in BACKGROUND_SIGNED_IN | setup.FULL_SCREEN_URL_NAMES:
            return {}
    from community.branding import background_sources, current_backgrounds

    current = current_backgrounds()
    desktop, phone = current["desktop"], current["phone"]
    if desktop is None and phone is None:
        return {}
    # One picture serves both sizes when only one is set.
    desktop_bg = background_sources(desktop or phone)
    phone_bg = background_sources(phone or desktop)
    return {
        "login_background_url": desktop_bg["url"],
        "login_background_phone_url": phone_bg["url"],
        "login_bg": desktop_bg,
        "login_bg_phone": phone_bg,
    }


def demo_mode(request):
    """The demo banner (D97): only on the POC with a seeded demo dataset."""
    from core import demo_mode as demo

    if not demo.configured():
        return {}
    data = demo.banner(request)
    return {"demo_banner": data} if data else {}


def setup_mode(request):
    """The initial setup mode banner (D112) on every staff page while it is on."""
    from core import setup_mode as mode

    data = mode.banner(request)
    return {"setup_mode_banner": data} if data else {}


def mail_hold(request):
    """The pre-launch message hold banner (D173) on every board, staff and
    sysadmin page while it is on; owners never see it."""
    from comms import mailhold

    try:
        data = mailhold.banner(request)
    except Exception:  # a banner never breaks a page
        return {}
    return {"mail_hold_banner": data} if data else {}


def sole_board(request):
    """The sole board member banner (D177)."""
    from core import sole_board as rule

    data = rule.banner(request)
    return {"sole_board_banner": data} if data else {}
