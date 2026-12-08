"""Branded HTML for every outgoing email (D117, item 3).

One base template (``templates/email/base.html``: association name, brand
colour, clean responsive inline-CSS layout, footer saying why the person got
the email and how to change notices) and per-email blocks built from the plain
text that every sender already writes: paragraphs, a button for a link on a
line of its own, bullet lists and a signature trimmed off. The plain-text part
stays exactly as written (multipart/alternative).

Safe by construction: everything is escaped by the template engine, only
``http(s)`` links with no spaces or quotes become links, and no third-party
images. The association's logo (D126) is attached inline (Content-ID, so mail
programs that block remote pictures still show it; 0.48.0) through
``community.branding.attach_email_logo``; a logo too big to attach is shown
from the portal's own absolute address instead, and without a PNG logo the
association's name alone is the wordmark.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.conf import settings
from django.template.loader import render_to_string

URL_RE = re.compile(r"https?://[^\s<>\"']+")
LONE_URL_RE = re.compile(r"^\s*(https?://[^\s<>\"']+)\s*$")
SIGNATURE_RE = re.compile(r"\n-- ?\n.*\Z", re.DOTALL)

BRAND = "#1f5a43"  # --green-700 (static/css/site.css); Branding has no colour setting yet
BRAND_SOFT = "#f1f7f3"  # --green-50


@dataclass
class Block:
    kind: str  # "p", "button", "list", "small"
    text: str = ""
    label: str = ""  # a button's words; "" -> "Open the link"
    url: str = ""
    items: tuple[str, ...] = ()
    parts: tuple = ()  # for "p": (text, url or "") pieces, links made safe


def _pieces(text: str) -> tuple:
    out, pos = [], 0
    for m in URL_RE.finditer(text):
        if m.start() > pos:
            out.append((text[pos : m.start()], ""))
        url = m.group(0).rstrip(".,;:)")
        out.append((url, url))
        pos = m.start() + len(url)
    if pos < len(text):
        out.append((text[pos:], ""))
    return tuple(out)


def blocks_from_text(body: str) -> list[Block]:
    body = SIGNATURE_RE.sub("", body.replace("\r\n", "\n")).strip()
    blocks: list[Block] = []
    for chunk in re.split(r"\n\s*\n", body):
        text_lines: list[str] = []
        bullets: list[str] = []

        def flush(text_lines=text_lines, bullets=bullets):
            if bullets:
                blocks.append(Block("list", items=tuple(bullets)))
                bullets.clear()
            if "".join(text_lines).strip():
                blocks.append(_para(text_lines))
            text_lines.clear()

        for line in chunk.split("\n"):
            lone = LONE_URL_RE.match(line)
            if line.lstrip().startswith(("- ", "* ")):
                if text_lines:
                    flush()
                bullets.append(line.lstrip()[2:].strip())
            elif lone:
                flush()
                # A link on a line of its own becomes a button.
                blocks.append(Block("button", url=lone.group(1).rstrip(".,;:)")))
            else:
                if bullets:
                    flush()
                text_lines.append(line)
        flush()
    return blocks


def _para(lines: list[str]) -> Block:
    text = "\n".join(lines).strip()
    return Block("p", text=text, parts=_pieces(text))


def association_name() -> str:
    try:
        from community.models import CommunityProfile

        return CommunityProfile.get().legal_name or settings.SITE_NAME
    except Exception:  # an email never fails for its branding
        return settings.SITE_NAME


FOOTERS = {
    "notice": (
        "This is an official notice from {name}. Official notices cannot be switched "
        "off; under My profile you can choose how you receive them."
    ),
    "statement": (
        "You are receiving this statement because you own or manage a home in {name}. "
        "Under My profile you can change how statements and notices reach you."
    ),
    "digest": (
        "You are receiving this weekly summary because you chose it. Under My profile "
        "you can switch back to updates as they happen, or change which emails you get."
    ),
    "board": (
        "You are receiving this because of your role at {name}. Roles and how you are "
        "notified are managed in the portal; My profile shows your choices."
    ),
    "account": (
        "You are receiving this because of a sign-in or account step on the {name} "
        "portal. If it was not you, you can ignore it; nothing changes until a link in "
        "it is used."
    ),
    "other": (
        "You are receiving this because you have an account or a record with {name}. "
        "Under My profile you can change which emails you get."
    ),
}


def footer_text(kind: str, name: str) -> str:
    return FOOTERS.get(kind, FOOTERS["other"]).format(name=name)


def profile_url() -> str:
    from django.urls import reverse

    return settings.PORTAL_BASE_URL + reverse("my_profile")


INLINE_LOGO_MAX = 200 * 1024  # bytes; a bigger logo is linked, not attached


def render_html(
    subject: str,
    body: str,
    kind: str = "other",
    logo_src: str = "",
    *,
    buttons: dict[str, str] | None = None,
    small: tuple[str, ...] = (),
) -> str:
    """``buttons`` names the button of a link (url -> words, e.g. "Create
    your Account"); a paragraph whose text is in ``small`` is set as a small
    grey line (e.g. a link's expiry under its button)."""
    name = association_name()
    blocks = blocks_from_text(body)
    for b in blocks:
        if b.kind == "button" and buttons and b.url in buttons:
            b.label = buttons[b.url]
        elif b.kind == "p" and b.text in small:
            b.kind = "small"
    return render_to_string(
        "email/base.html",
        {
            "subject": subject,
            "association": name,
            "blocks": blocks,
            "footer": footer_text(kind, name),
            "profile_url": profile_url(),
            "brand": BRAND,
            "brand_soft": BRAND_SOFT,
            "portal_url": settings.PORTAL_BASE_URL,
            "logo_src": logo_src,
        },
    )


def logo_src(message) -> str:
    """The logo for this message's HTML: inline (``cid:``, attached to the
    message) when it is small enough, else the portal's absolute URL of the
    same picture, else "" (the name alone). Never fails a send."""
    try:
        from community import branding

        data = branding.email_logo()
        if data is None:
            return ""
        if len(data["png"]) > INLINE_LOGO_MAX or not hasattr(message, "attach"):
            return data["url"]
        return branding.attach_email_logo(message) or ""
    except Exception:  # an email never fails for its branding
        return ""


def add_html(message, kind: str = "other") -> None:
    """Attach the branded HTML alternative to a plain-text message, unless it
    already is HTML or already has one. Never fails a send."""
    if getattr(message, "content_subtype", "plain") != "plain":
        return
    if any(mime == "text/html" for _c, mime in getattr(message, "alternatives", []) or []):
        return
    if not hasattr(message, "attach_alternative"):
        # A plain EmailMessage (statements, tasks): the same message as the
        # multipart class, which only adds the alternatives.
        from django.core.mail import EmailMultiAlternatives

        message.__class__ = EmailMultiAlternatives
        message.alternatives = []
    src = logo_src(message)
    # A sender may name its buttons and small lines on the message itself
    # (``portal_buttons``, ``portal_small``; the emailed invitation, B084).
    message.attach_alternative(
        render_html(
            message.subject,
            message.body or "",
            kind,
            logo_src=src,
            buttons=getattr(message, "portal_buttons", None),
            small=tuple(getattr(message, "portal_small", ()) or ()),
        ),
        "text/html",
    )
