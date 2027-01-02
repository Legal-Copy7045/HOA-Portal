"""Who the portal's texts come from, for owners (D-TEXT-CHOICES, owner
2026-12-22): the sending number in words and as a contact card (a vCard, which
iPhones, Android phones and computers all open), so a text shows the
association's name and logo instead of an unknown number.

The card holds only what the association already publishes to its owners: its
name, the sending number, the logo, the portal's address and the board's email
when the Community settings carry one. Its picture is the helper the
person picked, else the logo or the leaf in their color scheme (owner
2027-01-02); nothing else is about them.
"""

from __future__ import annotations

import base64
import re

from django.conf import settings
from django.http import HttpResponse

VCARD_TYPE = "text/vcard; charset=utf-8"
LOGO_SIZE = 192
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")


def sending_number() -> str:
    """The number texts come from (+1...), or "" while none is set."""
    from core import credentials

    return (credentials.get("SMS_FROM") or "").strip()


def shown_number() -> str:
    """The sending number as people read it: (215) 555-0100."""
    from core import phones

    return phones.display(sending_number())


def board_email(*, public: bool = False) -> str:
    """The first email address in the board's contact lines (Community
    settings: the sign-in help contact, else the letters' contact), or "".
    ``public``: only the sign-in help contact, which signed-out pages already
    show; the letters' contact may be one person's (0.162 review EXP-002)."""
    from community.models import CommunityProfile

    profile = CommunityProfile.get()
    lines = [profile.signin_help_contact] + ([] if public else [profile.letter_contact])
    for line in lines:
        found = _EMAIL.search(line or "")
        if found:
            return found.group()
    return ""


# --- The contact card (vCard 3.0, RFC 2426: the version every phone reads) -------------


def _escape(value: str) -> str:
    """A text value: one that can't end its line or start another property."""
    value = " ".join(value.split())
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")


def _fold(line: str) -> str:
    """Lines of at most 75 octets, continued with a space, never splitting a
    character."""
    out, size = [], 0
    for char in line:
        width = len(char.encode())
        if size + width > 75:
            out.append("\r\n ")
            size = 1
        out.append(char)
        size += width
    return "".join(out)


def own_helper(user):
    """The helper this person picked themselves (D-HELPERS), or None: never the
    community's default, and only while they can use the help assistant."""
    from community import assistant, helpers
    from core import features, policy

    picked = helpers.HELPERS.get(user.helper)
    if picked and features.enabled(assistant.FEATURE) and policy.can(user, assistant.PERMISSION):
        return picked
    return None


def _picture(user) -> bytes:
    """The card's picture: the helper this person picked, on a light tint of
    their color scheme. Without one, the board's own logo as uploaded, else the
    leaf in the scheme they picked under My profile, Appearance; the
    association's green for someone who never picked one (as in emails,
    D-EMAIL-COLORS)."""
    from comms import helper_pictures
    from community import branding
    from core import palettes

    scheme = user.color_scheme
    helper = own_helper(user)
    if helper is not None:
        palette = palettes.BY_KEY[palettes.valid_scheme(scheme)]
        return helper_pictures.picture(helper.key, palette.tokens("light")["--green-100"])
    if scheme in palettes.BY_KEY and not branding.has_custom_icons():
        return (branding.STATIC_DIR / "schemes" / scheme / f"icon-{LOGO_SIZE}.png").read_bytes()
    return branding.icon_png(LOGO_SIZE)


def card_note(request) -> dict | None:
    """For the places where a person picks their helper: that the contact card
    shows it, and that a card saved before has to be added again (a phone never
    updates one). None for someone who gets no texts."""
    from comms import sms, sms_helper
    from community.services import confirmed_number, text_choices
    from core import policy

    user = request.user
    if not (sms.available(request) and policy.can(user, "sms.opt_in")):
        return None
    if not (sms.can_send() and sending_number()):
        return None
    # Someone with every switch off may still text the helper.
    texting = sms_helper.available(request) and confirmed_number(user.pk)
    if not (texting or any((text_choices(user) or {}).values())):
        return None
    helper = own_helper(user)
    if helper is None:
        return {"shows": ""}
    return {"shows": "the help bubble" if helper.key == "plain" else helper.name}


def vcard(user) -> str:
    name = _escape(settings.SITE_NAME)
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        # The whole name is the first name (owner 2027-01-02). No company line:
        # with the same words there, phones show the name twice.
        f"N:;{name};;;",
        f"FN:{name}",
        f"TEL;TYPE=CELL:{sending_number()}",
    ]
    email = board_email()
    if email:
        lines.append(f"EMAIL;TYPE=INTERNET:{_escape(email)}")
    lines.append(f"URL:{settings.PORTAL_BASE_URL}")
    lines.append("NOTE:" + _escape("Text messages from the portal come from this number."))
    logo = base64.b64encode(_picture(user)).decode()
    lines.append(f"PHOTO;ENCODING=b;TYPE=PNG:{logo}")
    lines.append("END:VCARD")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"


def vcard_response(user) -> HttpResponse:
    response = HttpResponse(vcard(user), content_type=VCARD_TYPE)
    # Inline: an iPhone then opens the card with its own Add button at once;
    # other phones and computers download it and open it in their contacts app.
    response["Content-Disposition"] = 'inline; filename="contact.vcf"'
    response["Cache-Control"] = "private, no-store"
    return response
