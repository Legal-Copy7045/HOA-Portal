"""Acorn's lines when he can't answer (D-ACORN, owner 2026-12-18: "give it some fun
responses when it can't answer a question - it needs a little bit of humor /
personality", "I also mean for when google isn't responding").

Friendly, never sarcastic. Each line ends with the useful next step (try again,
ask the board). Lines never joke about money owed, fines or legal matters: those
answers come from the portal's own records or the documents and stay plain, and
none of these lines is used for them. Chosen on the server, a different one each
time, so a page never needs a script to vary them."""

from __future__ import annotations

import secrets

# Google (Gemini) busy, timing out or failing; the assistant switched off for a
# while after a failure.
BUSY = (
    "My acorn-net seems to be down. Give me a minute and try again.",
    "I've read every page twice and my glasses are fogging up. Try me again in a minute?",
    "Hmm, my library card isn't working just now. Back in a couple of minutes.",
    "Even oaks take a breather. Ask me again shortly, or ask the board.",
    "I'm stuck up a tree for a moment. Try again in a minute or two.",
)
# The documents and guides don't settle the question.
NOT_FOUND = (
    "That one's not in my books. The board will know, want to ask them?",
    "I've searched every shelf and come up empty-handed. Let's ask the board.",
    "Good question, and too tough a nut for me to crack. Send it to the board?",
    "The rulebook is quiet on that one. The board can give you a real answer.",
)
# The person's questions for today are used up.
LIMIT_DAY = (
    "I've done a lot of reading today. Back tomorrow, fresh as a new acorn.",
    "My reading lamp is off for the day. Try me tomorrow.",
    "That's all my questions for today. See you tomorrow!",
)
# ... or for this month.
LIMIT_MONTH = (
    "I've done a whole month of reading. Back next month.",
    "My bookmark says that's all for this month. See you next month!",
)
# Nothing in the documents, the guides or the person's records comes close.
OFF_TOPIC = (
    "I only know Oak Creek's rules and the portal, so I can't help with that one.",
    "Ha! That's beyond my branch. Try me on fences, fees or the portal.",
)

# The AI can't be used for longer (the month's AI allowance used up, no key):
# no "try again in a minute" (0.131.0 review BUG-001).
AWAY = (
    "Acorn is resting for now. The board can answer your question.",
    "My reading room is closed for a while. The board can help in the meantime.",
)

SETS = {
    "away": AWAY,
    "busy": BUSY,
    "not_found": NOT_FOUND,
    "limit_day": LIMIT_DAY,
    "limit_month": LIMIT_MONTH,
    "off_topic": OFF_TOPIC,
}


def line(kind: str) -> str:
    """One of Acorn's lines for ``kind`` (a key of SETS), a different pick each time."""
    return secrets.choice(SETS[kind])


def unavailable() -> str:
    """The line when the AI can't be used: busy only when it is a short
    blip, else a plain one with no "try again in a minute"."""
    from core import ai_usage

    return line("busy" if ai_usage.only_briefly_down() else "away")
