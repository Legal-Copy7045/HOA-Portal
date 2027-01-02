"""Branded HTML for every outgoing email (D117, item 3).

One base template (``templates/email/base.html``: association name, brand
colour, clean responsive inline-CSS layout, footer saying why the person got
the email and how to change notices) and per-email blocks built from the plain
text that every sender already writes: paragraphs, a button for a link on a
line of its own, bullet lists and a signature trimmed off. The theme
(D-EMAIL-THEME, owner 2026-12-17) adds a header with the kind of email and the
subject as its title, fact panels for "Label: value" lines, large codes,
headings over lists and link rows (``theme_blocks``), phone layout and dark
mode, in the reader's own color scheme (``core.email_colors``,
D-EMAIL-COLORS). Names come from the community settings: the legal name, and the short
name in a phone's header. The plain-text part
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

import email.utils
import re
from dataclasses import dataclass

from django.conf import settings
from django.template.loader import render_to_string

from core import email_colors

URL_RE = re.compile(r"https?://[^\s<>\"']+")
# The portal's own way to stop a conversation's emails (comms.thread_people.stop_link); an
# address a person typed stays as they typed it.
STOP_LINK = r"mailto:[\w.-]+\+[a-km-np-z2-9]{12}@[\w.-]+\?subject=STOP\b"
LINK_RE = re.compile(rf"{STOP_LINK}|https?://[^\s<>\"']+")  # in a sentence
LONE_URL_RE = re.compile(r"^\s*(https?://[^\s<>\"']+)\s*$")
SIGNATURE_RE = re.compile(r"\n-- ?\n.*\Z", re.DOTALL)

BRAND = email_colors.OAK_LIGHT["head"]  # the association's green; a reader's own: email_colors

# D-EMAIL-THEME: each kind of email has a label over its title and an accent
# strip under the header (the second colour is the label's, on the dark header).
KIND_STYLE = {
    "notice": ("Official notice", "#c8892b", "#f6cf86"),
    "statement": ("Your account", "#2a8f5f", "#a8e6c2"),
    "digest": ("Your summary", "#2a8f5f", "#a8e6c2"),
    "board": ("Board", "#7a68b8", "#d2c8f5"),
    "account": ("Account & sign-in", "#3a7ca5", "#a9d4f0"),
    "other": ("", "#2a8f5f", "#a8e6c2"),
}


@dataclass
class Block:
    # "p", "button", "list", "small"; theme_blocks adds "facts", "code", "heading", "links"
    kind: str
    text: str = ""
    label: str = ""  # a button's words; "" -> "Open the link"
    url: str = ""
    items: tuple[str, ...] = ()
    parts: tuple = ()  # for "p": (text, url or "") pieces, links made safe
    rows: tuple = ()  # for "facts": Fact rows
    links: tuple = ()  # for "links": (text, url) rows
    secondary: bool = False  # a button after the first one is drawn outlined


@dataclass
class Fact:
    label: str
    value: str
    strong: bool = False  # an amount or an outcome, set large


def _pieces(text: str) -> tuple:
    out, pos = [], 0
    for m in LINK_RE.finditer(text):
        if m.start() > pos:
            out.append((text[pos : m.start()], ""))
        url = m.group(0).rstrip(".,;:)")
        # The way to stop reads as that, not as "mailto:..." (#690).
        out.append(("send STOP by email" if url.startswith("mailto:") else url, url))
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


# D-EMAIL-THEME: lines the theme sets apart from the running text. Only the
# HTML changes; the plain-text part keeps every line exactly as written.
FACT_RE = re.compile(r"^\s*([A-Z][A-Za-z0-9 ,'()/&-]{0,29}):\s+(\S.{0,59})$")
STRONG_FACT_RE = re.compile(
    r"amount due|amount past due|balance|total|outcome|your share|each payment",
    re.IGNORECASE,
)
# A code on a line of its own (sign-in codes: "ABCD-EFGH", "123-456-789"):
# capitals and digits in one to three groups, with a digit or a dash, so a
# shouted word alone on a line is never taken for a code.
CODE_RE = re.compile(r"^(?=[A-Z0-9-]*[\d-])[A-Z0-9]{3,10}(?:-[A-Z0-9]{3,6}){0,2}$")
SUBJECT_PREFIX_RE = re.compile(r"^\s*\[[^\]]{1,60}\]\s*")


def _fact(line: str) -> Fact | None:
    m = FACT_RE.match(line)
    if not m or URL_RE.search(line):
        return None
    label, value = m.group(1).strip(), m.group(2).strip()
    if label.isupper():
        return None  # a warning ("TEST SYSTEM: ...") stays a sentence
    if value.endswith("."):
        if len(value.split()) > 5:
            return None  # a sentence after a colon, not a value
        value = value[:-1]
    return Fact(label, value, bool(STRONG_FACT_RE.search(label)))


def _split_facts(block: Block) -> list[Block]:
    """A paragraph whose lines include "Label: value" lines becomes runs of
    text and fact panels, in order. A paragraph with no fact is unchanged."""
    lines = block.text.split("\n")
    if block.kind != "p" or not any(_fact(ln) for ln in lines):
        return [block]
    out: list[Block] = []
    text: list[str] = []
    facts: list[Fact] = []
    for ln in lines:
        f = _fact(ln)
        if f is not None:
            if text:
                out.append(_para(text))
                text = []
            facts.append(f)
        else:
            if facts:
                out.append(Block("facts", rows=tuple(facts)))
                facts = []
            text.append(ln)
    if text and "".join(text).strip():
        out.append(_para(text))
    if facts:
        out.append(Block("facts", rows=tuple(facts)))
    return out


def theme_blocks(blocks: list[Block], title: str = "") -> list[Block]:
    """The themed email's blocks (D-EMAIL-THEME), built from blocks_from_text:
    "Label: value" lines become a fact panel, a code on its own line a large
    code, a short line just above a list its heading, a bullet followed by its
    own link a tappable row, buttons after the first are outlined, and a first
    paragraph that only repeats the title is left out (the header says it)."""
    if title and blocks and blocks[0].kind == "p":
        first = blocks[0].text.strip().rstrip(".").casefold()
        if first and first in title.casefold() and len(first) >= len(title) // 2:
            blocks = blocks[1:]
    out: list[Block] = []
    for b in blocks:
        if b.kind == "p" and "\n" not in b.text and CODE_RE.match(b.text.strip()):
            out.append(Block("code", text=b.text.strip()))
            continue
        # A bullet with its link on the next line (the board digest): one row.
        if b.kind == "button" and not b.label and out and out[-1].kind == "list":
            prev = out[-1]
            row = (prev.items[-1], b.url)
            prev.items = prev.items[:-1]
            if not prev.items:
                out.pop()
            if out and out[-1].kind == "links":
                out[-1].links = (*out[-1].links, row)
            else:
                out.append(Block("links", links=(row,)))
            continue
        out.extend(_split_facts(b))
    for i, b in enumerate(out):
        nxt = out[i + 1] if i + 1 < len(out) else None
        if (
            b.kind == "p"
            and nxt is not None
            and nxt.kind in ("list", "links")
            and "\n" not in b.text
            and len(b.text) <= 40
            and not b.text.rstrip().endswith((".", ":", "?", "!"))
            and not any(url for _t, url in b.parts)
        ):
            b.kind = "heading"
    seen = False
    for b in out:
        if b.kind == "button":
            b.secondary = seen
            seen = True
    return out


def email_title(subject: str) -> str:
    """The subject as the email's title, without the "[Short name]" prefix."""
    return SUBJECT_PREFIX_RE.sub("", subject or "").strip() or (subject or "")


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


# The same for someone with no account here (an owner without a login, a
# vendor, someone added to a conversation): nothing points them to My profile
# (#690). A kind not named here only ever goes to people with an account.
NO_ACCOUNT_FOOTERS = {
    "notice": (
        "This is an official notice from {name}. To change how official notices reach you, "
        "ask the board."
    ),
    "statement": (
        "You are receiving this statement because you own or manage a home in {name}. To "
        "change how statements and notices reach you, ask the board."
    ),
    "other": "You are receiving this because {name} has this email address on record.",
}


def footer_text(kind: str, name: str, *, account: bool = True) -> str:
    if not account:
        words = NO_ACCOUNT_FOOTERS.get(kind if kind in FOOTERS else "other")
        if words:
            return words.format(name=name)
    return FOOTERS.get(kind, FOOTERS["other"]).format(name=name)


def has_account(message) -> bool:
    """Whether anyone this message goes to has an account (True when that
    can't be told: the usual footer). A sender that knows there is none yet says so
    (``portal_no_account``: an invitation, #673)."""
    if getattr(message, "portal_no_account", False):
        return False
    try:
        from community.services import address_has_login

        to = [email.utils.parseaddr(str(a))[1] for a in getattr(message, "to", None) or []]
        return not to or any(address_has_login(a) for a in to)
    except Exception:  # an email never fails for its footer
        return True


def takes_replies(message) -> bool:
    """Whether an answer to this email is read: it carries a reply address, or
    asks for a reply in its own words."""
    asks = "reply to this email" in (getattr(message, "body", "") or "").lower()
    return bool(getattr(message, "reply_to", None)) or asks


def profile_url() -> str:
    from django.urls import reverse

    return settings.PORTAL_BASE_URL + reverse("my_profile")


INLINE_LOGO_MAX = 200 * 1024  # bytes; a bigger logo is linked, not attached


def short_name() -> str:
    """The community's short name (a phone's header; never fails)."""
    try:
        from core.site_name import short_name as community_short_name

        return community_short_name()
    except Exception:  # an email never fails for its branding
        return settings.SITE_NAME


def render_html(
    subject: str,
    body: str,
    kind: str = "other",
    logo_src: str = "",
    *,
    buttons: dict[str, str] | None = None,
    small: tuple[str, ...] = (),
    eyebrow: str | None = None,
    content_html: str = "",
    account: bool = True,
    replies: bool = False,
    look: dict | None = None,
) -> str:
    """``buttons`` names the button of a link (url -> words, e.g. "Create
    your Account"); a paragraph whose text is in ``small`` is set as a small
    grey line (e.g. a link's expiry under its button). ``eyebrow`` replaces
    the kind's label over the title. ``content_html`` (already escaped, e.g.
    the Annual Board Letter) replaces the blocks built from ``body``.
    ``account``: the reader has one (``has_account``); ``replies``: an answer
    to it is read (``takes_replies``). ``look``: the reader's colors
    (``email_colors.for_message``); none given is the association's green."""
    look = look or email_colors.look()
    name = association_name()
    title = email_title(subject)
    blocks = blocks_from_text(body)
    for b in blocks:
        if b.kind == "button" and buttons and b.url in buttons:
            b.label = buttons[b.url]
        elif b.kind == "p" and b.text in small:
            b.kind = "small"
    blocks = theme_blocks(blocks, title)
    label, accent, accent_on_dark = KIND_STYLE.get(kind, KIND_STYLE["other"])
    accent, accent_on_dark = email_colors.strip(look["c"], accent, accent_on_dark)
    first = next((b.text for b in blocks if b.kind == "p"), "")
    return render_to_string(
        "email/base.html",
        {
            "subject": subject,
            "title": title,
            "eyebrow": label if eyebrow is None else eyebrow,
            "preheader": " ".join(first.split())[:140] or title,
            "association": name,
            "short_name": short_name(),
            "blocks": blocks,
            "content_html": content_html,
            "footer": footer_text(kind, name, account=account),
            "account": account,
            "replies": replies,
            "profile_url": profile_url(),
            **look,
            "accent": accent,
            "accent_on_dark": accent_on_dark,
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
            eyebrow=getattr(message, "portal_eyebrow", None),
            account=has_account(message),
            replies=takes_replies(message),
            look=email_colors.for_message(message),
        ),
        "text/html",
    )
