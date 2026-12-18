"""Email and paper mail are unmistakable (owner 2026-12-14: "review the email vs mail
iconography - what's set everywhere and should we make it more explicit that one is E and one is
not"; 0.110).

Before 0.110 one envelope stood for email in about 25 places, for paper mail in about 12 and for
"Ask the board" in 7, and on the send buttons the envelope meant email while the paper plane
meant paper. Now each icon has one meaning:

- ``email`` (an envelope with an @ in its corner): an email, an email address, sending by email;
- ``paper-mail`` (the same envelope with a small delivery truck in its corner): a paper letter,
  Paper mail, sending through the print and mail service;
- ``message`` (a speech bubble): a message inside the portal (Ask the board, a committee topic);
- ``send`` (paper plane): sending that goes each person's chosen way (notices, statements);
- the plain envelope (``mail``) is gone, so it cannot mean both again.

Owner 2026-12-17 ("the @ on its own is a little confusing"; option A of the mockup): the two
share one envelope and differ only in the corner badge, @ for email and a truck for paper mail.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPRITE = (ROOT / "static" / "img" / "icons.svg").read_text(encoding="utf-8")
TEMPLATES = sorted((ROOT / "templates").rglob("*.html"))
PY = [
    p
    for p in ROOT.glob("*/*.py")
    if p.parts[-2] not in {".venv", "node_modules", "regression", "docs"}
]


def _icon_uses(name):
    pattern = re.compile(
        r"""(\{%\s*icon\s+["']NAME["']|icon\s*=\s*["']NAME["']|["']icon["']\s*:\s*["']NAME["'])""".replace(
            "NAME", re.escape(name)
        )
    )
    found = []
    for path in [*TEMPLATES, *PY]:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line):
                found.append((path.relative_to(ROOT).as_posix(), n, line))
    return found


def test_the_ambiguous_envelope_is_gone():
    assert '<symbol id="mail"' not in SPRITE
    assert _icon_uses("mail") == []


def test_each_channel_has_its_own_icon():
    for name in ("email", "paper-mail", "message", "send"):
        assert f'<symbol id="{name}"' in SPRITE, name


def test_the_send_buttons_say_which_way():
    text = (ROOT / "templates/comms/partials/send_document.html").read_text(encoding="utf-8")
    email = re.search(r'data-testid="send-email">\{% icon "([\w-]+)" %\}', text)
    assert email and email.group(1) == "email"
    mail = re.search(r'value="mail">.*?\{% icon "([\w-]+)" %\}', text, re.S)
    assert mail and mail.group(1) == "paper-mail"


def test_email_icons_sit_beside_email_and_paper_icons_beside_paper():
    # A line with the email icon never talks about paper or printing, and a line with the paper
    # icon never offers an email.
    for path, n, line in _icon_uses("email"):
        visible = re.sub(r"<[^>]+>|\{[%{].*?[%}]\}", " ", line).lower()
        assert not re.search(r"\bpaper\b|\bprint", visible), f"{path}:{n} email icon beside paper"
    for path, n, line in _icon_uses("paper-mail"):
        visible = re.sub(r"<[^>]+>|\{[%{].*?[%}]\}", " ", line).lower()
        assert "by email" not in visible and "send-email" not in line, (
            f"{path}:{n} paper icon beside email"
        )


def test_the_paper_mail_page_and_ask_the_board_use_their_icons():
    nav = (ROOT / "core/navigation.py").read_text(encoding="utf-8")
    assert re.search(r'"Paper mail",\s*"paper_mail",\s*"paper-mail"', nav)
    dash = (ROOT / "core/dashboard.py").read_text(encoding="utf-8")
    assert re.search(r'"label": "Ask the board",\s*"url": [^\n]+\n\s*"icon": "message"', dash)


def test_the_words_say_paper_mail_and_message_hold():
    # Owner 2026-12-14 chose the scheme with its words: "Send by paper mail", never a bare
    # "Send by mail"; the hold that keeps back email, texts and paper is the message hold.
    bad = []
    for path in [*TEMPLATES, *PY]:
        text = path.read_text(encoding="utf-8")
        for phrase in ("Send by mail", "re-launch mail hold"):
            if phrase in text:
                bad.append(f"{path.relative_to(ROOT).as_posix()}: {phrase}")
    assert bad == []


def _symbol(name):
    found = re.search(rf'<symbol id="{name}" viewBox="0 0 24 24">(.*?)</symbol>', SPRITE)
    assert found, name
    return found.group(1)


def test_email_and_paper_mail_share_one_envelope_with_their_own_badge():
    # D-MAIL-ICONS, owner 2026-12-17: the same envelope for both, the corner says which.
    email, paper = _symbol("email"), _symbol("paper-mail")
    envelope = re.match(r'(<path d="[^"]+"/><path d="M2 4\.5l8 6 8-6"/>)', email)
    assert envelope, "email starts with the envelope and its flap"
    assert paper.startswith(envelope.group(1)), "paper mail uses the same envelope"
    assert email != paper
    # The @ badge: a small circle with the @ tail; the truck badge: box, cab and two wheels.
    assert '<circle cx="18" cy="17.5" r="2"/>' in email and "a5 5 0 1 0" in email
    assert paper.count("<circle") == 2 and "h6v6.5h-6z" in paper
    # No badge spills out of the 24 x 24 box, which would be clipped at small sizes.
    for body in (email, paper):
        for cx, cy, r in re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)" r="([\d.]+)"', body):
            assert float(cx) + float(r) <= 24 and float(cy) + float(r) <= 24


def test_the_icons_draw_in_the_text_colour():
    # Stroked in currentColor through .icon, so dark mode and every scheme work; never filled.
    for body in (_symbol("email"), _symbol("paper-mail")):
        assert "fill=" not in body and "stroke=" not in body and "style=" not in body
