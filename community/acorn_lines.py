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
    "I'm resting for now. The board can answer your question.",
    "My reading room is closed for a while. The board can help in the meantime.",
)

# His welcome, the first message in the panel and on the page (owner 2026-12-18: "move the
# disclaimer type text into the first message - and personalise it", "make each one slightly
# randomly different - I want acorn to have a little bit of personality. Or a lot of
# personality"). A hello, an invitation and a careful line, each picked at random, so the
# welcome is rarely the same twice. ``{name}`` is the person's first name, built into the page
# on the server and never sent to the AI; each hello has a twin for a login with no name.
HELLO = (
    ("Hello {name}!", "Hello!"),
    ("Hi {name}!", "Hi there!"),
    ("Hey there, {name}!", "Hey there!"),
    ("Good to see you, {name}!", "Good to see you!"),
    ("Well hello, {name}!", "Well hello!"),
    ("Howdy, {name}!", "Howdy, neighbor!"),
    ("Ahoy, {name}!", "Ahoy there!"),
    ("{name}! Just the person I hoped to see.", "Just the person I hoped to see!"),
    ("Oh hi, {name}! I was just reading.", "Oh hi! I was just reading."),
    ("Greetings, {name}!", "Greetings, neighbor!"),
    ("Hi {name}, pull up a stump!", "Hi! Pull up a stump."),
    ("{name}! Welcome to my little library.", "Welcome to my little library!"),
)
ASK = (
    "Ask me about your community, rules, or how to do something in the portal.",
    "What can I dig up for you? Rules, your home or the portal, I'm all ears (well, all cap).",
    "I've read every page of the rules and the Help guide. Go on, test me.",
    "Fences, fees, forms or finding your way around the portal: ask away.",
    "Got a question about the rules, your home or the portal? I love a good question.",
    "I'm a small nut with a big library. What would you like to know?",
    "Ask me anything about the community's rules or how the portal works.",
    "My glasses are on and my book is open. What shall we look up?",
    "Wondering if you can paint the shed purple, or where your statement is? Ask me.",
    "Tell me what you're trying to do and I'll find the page or the rule for it.",
)
CAREFUL = (
    "Sometimes I get things wrong, so don't treat my answers as facts, board decisions or"
    " legal advice: check the linked source or ask the board.",
    "Even a well-read acorn slips up now and then. My answers aren't facts, board "
    "decisions or legal advice, so check the linked source or ask the board.",
    "I'm only a nut with a book, so I can get things wrong. Don't take my answers as "
    "facts, board decisions or legal advice: check the linked source or ask the board.",
    "I do my best, but I'm not always right. My answers aren't facts, board decisions or "
    "legal advice, so check the linked source or ask the board.",
    "Fair warning: I sometimes muddle my pages. Treat my answers as a pointer, not facts,"
    " board decisions or legal advice, and check the linked source or ask the board.",
)
# While he looks something up (owner 2026-12-18: "'Acorn is looking that up in the
# documents' needs to change to something 1st person and rotating light hearted phrases, for
# example 'I'm looking through the archives'", "Or 'I'm digging around for answers'").
THINKING = (
    "I'm looking through the archives…",
    "I'm digging around for answers…",
    "Let me flip through my books…",
    "Rummaging through the filing cabinet…",
    "Hang on, checking my notes…",
    "Turning pages as fast as I can…",
    "Let me have a look…",
    "Dusting off the rulebook…",
)

# Before the person's own figures (owner 2026-12-18: "he could have started with 'here's
# what I found on your account:' then the 'your account' snapshot").
FOUND_ACCOUNT = (
    "Here's what I found on your account:",
    "I had a look at your account. Here it is:",
    "Here's your account at a glance:",
    "Found it! Here's your account:",
)
FOUND_RECORDS = (
    "Here's what I found:",
    "I had a look. Here's what I found:",
    "Found it! Here you go:",
)
# A question about their own records the portal can't show here. Plain, never a joke.
CANT_SEE = (
    "I can't look that up for you yet. My account and My home have most of your details, "
    "or the board can help.",
)

# Under the portal's own figures (owner 2026-12-18: "the 'not from AI' is an unnecessary
# qualifier", "give it a little personality - 'I got this from your account records'").
FROM_ACCOUNT = (
    "I got this from your account records.",
    "Fresh from your account records.",
    "Straight from your account in the portal.",
    "I checked your account records for this one.",
)
FROM_RECORDS = (
    "I got this from your records in the portal.",
    "Straight from the portal's records.",
    "I looked this up in the portal's records.",
)
FROM_BUDGET = (
    "Straight from the community's budget.",
    "I got this from the adopted budget.",
)

# Under the board's names (D-ASSISTANT-COMMON): the community's list, not the person's records.
FROM_BOARD_PAGE = (
    "Straight from the Board and committees page.",
    "I checked the community's Board and committees page.",
)


ACCOUNT_INTENTS = ("balance", "statement", "payment_method", "next_payment")


def found(intent: str) -> str:
    """Acorn's line before the person's own figures for ``intent``."""
    if intent in ACCOUNT_INTENTS:
        return secrets.choice(FOUND_ACCOUNT)
    return secrets.choice(FOUND_RECORDS)


def source(intent: str) -> str:
    """Acorn's line under the portal's own figures for ``intent`` (community.assistant_mine)."""
    if intent in ACCOUNT_INTENTS:
        return secrets.choice(FROM_ACCOUNT)
    if intent == "budget":
        return secrets.choice(FROM_BUDGET)
    if intent == "board":
        return secrets.choice(FROM_BOARD_PAGE)
    return secrets.choice(FROM_RECORDS)


# A day of remembrance (community.acorn_looks, quiet): plain words, no jokes.
# The line under his name in the panel header (owner 2026-12-18: "rephrase the 'Your AI Helper'
# subtitle ... rotating subtitles, that don't lean on it being AI"; "As long as it fits on one
# line and doesn't spill over"). One at random each page; a day's own subtitle wins. That he is an
# AI helper is said on About Acorn. Each must fit one line at 320 px (checked in a browser).
SUBTITLES = (
    "Oak Creek's bookworm",
    "Small nut, big library",
    "Nose always in a book",
    "Your friendly rule finder",
    "Happy to look it up",
    "I've read everything",
    "Reads the rules for you",
)


# Page-aware welcome (D-ACORN-PAGE-TIPS, owner 2026-12-18: "Can Acorn be context aware...";
# "Build it, but if there's going to be short-cut questions, they need to be visible on the
# screen"; "I'd prefer for the initial message to be context aware, and have 'something else?
# ask in the box below'"). On a few pages where owners get stuck, his first message speaks to the
# page with two or three questions to tap, then a line pointing to the box; the panel is taller
# there so the whole welcome shows without scrolling. A tap
# asks the question exactly as if it were typed (same answer, same daily count). Acorn only knows
# which page he was opened on (its address name, read on the server): nothing on the page and
# nothing typed is used, and nothing extra goes to the AI.
PAGE_TIPS = {
    "arc": (
        (
            "Starting a home change request? People often ask:",
            "Planning a project? Here's what neighbors usually ask me:",
            "Home change requests are my jam. Try one of these:",
        ),
        ("What needs approval?", "What are the fence rules?", "How long does a decision take?"),
    ),
    "fees": (
        (
            "Looking at fees and fines? People often ask:",
            "Fees can be puzzling. Here's what people usually ask me:",
            "Need a hand with fees? Try one of these:",
        ),
        ("When is a late fee charged?", "How can I avoid a late fee?", "Can I appeal a fine?"),
    ),
    "voting": (
        (
            "Got a vote to cast? People often ask:",
            "Every vote counts! Here's what people usually ask me:",
            "Voting questions? Try one of these:",
        ),
        ("How do I vote?", "Can I change my vote?", "Can I vote on paper?"),
    ),
}
# The line under the questions (owner 2026-12-18: "something else? ask in the box below" or
# similar words).
ELSE = (
    "Something else? Ask me in the box below.",
    "Got a different question? Type it in the box below.",
    "Not quite it? Ask me anything in the box below.",
    "Wondering about something else? The box below is all yours.",
)
# Which pages (by their address name) get which questions.
PAGE_TOPICS = {
    "arc_list": "arc",
    "arc_detail": "arc",
    "arc_edit": "arc",
    "fees_and_fines": "fees",
    "voting": "voting",
    "votes": "voting",
    "vote_detail": "voting",
}


def page_tips(url_name: str | None, quiet: bool = False) -> dict | None:
    """The line and questions for the page Acorn was opened on, or None. On a quiet day of
    remembrance the plain first line is used."""
    topic = PAGE_TOPICS.get(url_name or "")
    if topic is None:
        return None
    leads, questions = PAGE_TIPS[topic]
    pick = (lambda options: options[0]) if quiet else secrets.choice
    return {"topic": topic, "lead": pick(leads), "questions": questions, "other": pick(ELSE)}


QUIET_HELLO = ("Hello, {name}.", "Hello.")
QUIET_ASK = ASK[0]
QUIET_CAREFUL = CAREFUL[0]


def welcome(quiet: bool = False, helper=None) -> tuple[tuple[str, str], str, str]:
    """((hello with {name}, hello without a name), invitation, careful line): the helper's
    welcome, picked at random each time; the plain one on a day of remembrance."""
    if quiet:
        return QUIET_HELLO, QUIET_ASK, QUIET_CAREFUL
    return (
        secrets.choice(_fits(HELLO, helper)),
        secrets.choice(_fits(ASK, helper)),
        secrets.choice(_fits(CAREFUL, helper)),
    )


SETS = {
    "away": AWAY,
    "busy": BUSY,
    "not_found": NOT_FOUND,
    "limit_day": LIMIT_DAY,
    "limit_month": LIMIT_MONTH,
    "off_topic": OFF_TOPIC,
}


# Lines that only fit Acorn (his acorns, oaks, branch and glasses): the other helpers (D-HELPERS)
# use the rest, plus their own "busy" lines.
ACORN_ONLY = frozenset(
    {
        BUSY[0],
        BUSY[1],
        BUSY[3],
        BUSY[4],
        NOT_FOUND[2],
        LIMIT_DAY[0],
        OFF_TOPIC[1],
        HELLO[10],
        ASK[1],
        ASK[5],
        ASK[7],
        CAREFUL[1],
        CAREFUL[2],
    }
)


def _fits(options, helper):
    if helper is None or helper.key == "acorn":
        return options
    return tuple(x for x in options if x not in ACORN_ONLY)


def line(kind: str, helper=None) -> str:
    """One of the helper's lines for ``kind`` (a key of SETS), a different pick each time.
    ``helper``: a community.helpers.Helper; None or Acorn gets all of Acorn's lines."""
    if helper is None or helper.key == "acorn":
        return secrets.choice(SETS[kind])
    options = list(_fits(SETS[kind], helper))
    if kind == "busy":
        options += list(helper.busy)
    return secrets.choice(options)


def unavailable(helper=None) -> str:
    """The line when the AI can't be used: busy only when it is a short
    blip, else a plain one with no "try again in a minute"."""
    from core import ai_usage

    return line("busy" if ai_usage.only_briefly_down() else "away", helper)


# Fun days (D-ACORN-LOOKS, owner 2026-12-18: "for each event/day, do you think Acorn's
# response or greeting should be aware?"): the panel's greeting, the line under it and his
# "busy" line, keyed by community.acorn_looks occasion. Empty: the usual words. Days of
# remembrance keep a plain greeting and no joke; answers themselves never change.
DAYS = {
    "night": (
        "Burning the midnight oil? I'm Acorn",
        "",
        "It's late and my candle's low. Try again in a minute, or ask the board in the morning.",
    ),
    "community_event": (
        "Hi, neighbor! I'm Acorn",
        "",
        "Out at the community event. Back in a minute!",
    ),
    "new_year": (
        "Happy New Year! I'm Acorn",
        "",
        "Still recovering from the countdown. Try me again in a minute?",
    ),
    "winter": (
        "Stay warm! I'm Acorn",
        "",
        "My pages are frozen. Give me a minute to thaw out.",
    ),
    "groundhog": (
        "Happy Groundhog Day! I'm Acorn",
        "",
        "I saw my shadow and ducked back in. Six more seconds, then try again.",
    ),
    "valentines": (
        "Happy Valentine's Day! I'm Acorn",
        "",
        "I'm a little lovestruck just now. Try me again in a minute.",
    ),
    "st_patricks": (
        "Happy St Patrick's Day! I'm Acorn",
        "",
        "I went looking for a four-leaf clover. Back in a minute!",
    ),
    "spring": (
        "Happy spring! I'm Acorn",
        "",
        "Spring cleaning my shelves. Try me again in a minute.",
    ),
    "easter": (
        "Happy Easter! I'm Acorn",
        "",
        "Off on an egg hunt. Back in a minute!",
    ),
    "earth_day": (
        "Happy Earth Day! I'm Acorn",
        "",
        "Recycling my thoughts. Try me again in a minute.",
    ),
    "arbor_day": (
        "Happy Arbor Day! I'm Acorn",
        "From little acorns...",
        "Busy planting. Back in a minute!",
    ),
    "mothers_day": (
        "Happy Mother's Day! I'm Acorn",
        "",
        "Out picking flowers. Try me again in a minute.",
    ),
    "memorial_day": (
        "",
        "In remembrance.",
        "",
    ),
    "summer": (
        "Happy summer! I'm Acorn",
        "",
        "Too sunny to read. Give me a minute in the shade.",
    ),
    "fathers_day": (
        "Happy Father's Day! I'm Acorn",
        "",
        "Still tying my tie. Try me again in a minute.",
    ),
    "juneteenth": (
        "",
        "Marking Juneteenth.",
        "",
    ),
    "july_4": (
        "Happy Fourth of July! I'm Acorn",
        "",
        "Watching the fireworks. Back in a minute!",
    ),
    "back_to_school": (
        "Back to school! I'm Acorn",
        "",
        "Sharpening my pencil. Try me again in a minute.",
    ),
    "labor_day": (
        "Happy Labor Day! I'm Acorn",
        "",
        "Taking the day off like everyone else. Try me again shortly.",
    ),
    "fall": (
        "Happy fall! I'm Acorn",
        "",
        "Raking leaves. Try me again in a minute.",
    ),
    "halloween": (
        "Happy Halloween! I'm Acorn",
        "",
        "Boo! My books are haunted. Try again in a minute.",
    ),
    "veterans_day": (
        "",
        "In remembrance.",
        "",
    ),
    "thanksgiving": (
        "Happy Thanksgiving! I'm Acorn",
        "",
        "Too much pie. Give me a minute to recover.",
    ),
    "christmas": (
        "Merry Christmas! I'm Acorn",
        "",
        "Helping the elves wrap. Back in a minute!",
    ),
    "annual_meeting": (
        "Meeting day! I'm Acorn",
        "",
        "Taking minutes. Try me again shortly.",
    ),
    "welcome": (
        "Welcome! I'm Acorn",
        "",
        "",
    ),
}


def day(key: str) -> tuple[str, str, str]:
    """(greeting, subtitle, busy line) for a fun day; empty strings for the usual words."""
    return DAYS.get(key, ("", "", ""))
