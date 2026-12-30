"""Acorn's lines when he can't answer (D-ACORN, owner 2026-12-18: "give it some fun
responses when it can't answer a question - it needs a little bit of humor /
personality", "I also mean for when google isn't responding").

Friendly, never sarcastic. Each line ends with the useful next step (try again,
ask the board). Lines never joke about money owed, fines or legal matters: those
answers come from the portal's own records or the documents and stay plain, and
none of these lines is used for them. Chosen on the server, a different one each
time, so a page never needs a script to vary them."""

from __future__ import annotations

import re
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
    # More, so the same words rarely come twice (D-ACORN-DAFT, owner 2026-12-19: "when it can't
    # answer a question, mix up its responses").
    "I flipped through everything and found zip. The board's your best bet on this one.",
    "Nope, nothing on that in my pile of pages. The board will know.",
    "Well, that's a stumper! The board can sort that one out for you.",
    "I came up short on that one. Want to send it to the board?",
    "Not a peep about that in the documents or the guides. The board can help.",
    "I'd love to tell you, but my pages don't cover it. Let's ask the board.",
    "That's outside everything I've read. The board can give you a straight answer.",
    "Hmm, I've got nothing. Better to hear it from the board than a guess from me.",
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
    "Ooh, that's a new one! I stick to the community's rules and the portal, though.",
    "You've stumped me there. Rules, your home or the portal are more my thing.",
    "I'd only be guessing, and I don't like guessing. Ask me about the rules or the portal?",
    "That's a bit outside my bookshelf. Try me on the rules, your home or the portal.",
    "Great question, wrong helper! I know the community's rules and the portal inside out.",
    "If it's not in the rules or the portal, it's not in my head. Try me on those!",
)

# A question about money owed, fines or legal matters that the documents don't settle: plain
# words, never a joke (owner 2026-12-18; 0.131.0 review BUG-002), but not the same sentence
# every time.
SERIOUS_NOT_FOUND = (
    "I couldn't find that in the Help guide or the community's documents. The board can give "
    "you a proper answer.",
    "The Help guide and the community's documents don't answer that. Please ask the board.",
    "I didn't find an answer to that in the documents or the Help guide. The board can help "
    "with it.",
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


ACCOUNT_INTENTS = ("balance", "statement", "payment_method", "next_payment", "my_payments")
# Money owed and notices: the plain line, never a cheerful one.
PLAIN_INTENTS = ("my_violations", "past_due", "violations", "home")
# The community's or the board's records, not the person's own (D-ASSISTANT-LOOKUPS).
COMMUNITY_INTENTS = (
    "events",
    "open_votes",
    "announcements",
    "decisions",
    "funds",
    "past_due",
    "unpaid_bills",
    "home",
    "violations",
    "owner_requests",
    "vendor_insurance",
    "inspections",
)


def found(intent: str) -> str:
    """Acorn's line before the person's own figures for ``intent``."""
    if intent in ACCOUNT_INTENTS:
        return secrets.choice(FOUND_ACCOUNT)
    if intent in PLAIN_INTENTS:
        return FOUND_RECORDS[0]
    return secrets.choice(FOUND_RECORDS)


def source(intent: str) -> str:
    """Acorn's line under the portal's own figures for ``intent`` (community.assistant_mine)."""
    if intent in ACCOUNT_INTENTS:
        return secrets.choice(FROM_ACCOUNT)
    if intent in COMMUNITY_INTENTS:
        return secrets.choice(FROM_RECORDS[1:])
    if intent in ("budget", "budget_status"):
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
    "serious": SERIOUS_NOT_FOUND,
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


# Each helper's own "not found" and "off topic" lines (D-ACORN-DAFT), added to the shared ones.
# Duncan and Lilly share theirs (``{other}`` is the one who didn't come).
OWN = {
    "acorn": {
        "not_found": (
            "I've shaken every branch and nothing fell out. The board will know.",
            "Not in any of my books, and I've read them all twice. Try the board?",
        ),
        "off_topic": (
            "That's one for a bigger tree than me. I'm all about the rules and the portal.",
        ),
    },
    "marina": {
        "not_found": ("I've fished the whole creek and come up empty. The board will know.",),
        "off_topic": ("That's in deeper water than I swim. Try me on the rules or the portal!",),
    },
    "oakley": {
        "not_found": ("I've hooted through every page. Nothing! The board can help.",),
        "off_topic": ("Even a wise old owl has limits. Rules and the portal are my specialty.",),
    },
    "benny": {
        "not_found": ("No blueprint for that one in my files. Let's ask the board.",),
        "off_topic": ("That's not in my toolbox. Try me on the rules or the portal!",),
    },
    "rusty": {
        "not_found": ("I followed every trail and it went cold. The board will know.",),
        "off_topic": ("That's off my trail. I know the rules and the portal best.",),
    },
    "hazel": {
        "not_found": ("I dug through my whole stash and couldn't find it. Ask the board?",),
        "off_topic": (
            "Not filed anywhere in my tree, I'm afraid. Try me on the rules or the portal!",
        ),
    },
    "duncan_lilly": {
        "not_found": (
            "I sniffed every page. Nothing! Even {other} couldn't find it. The board will know.",
            "I dug and dug, but no bone there. The board can help.",
        ),
        "off_topic": (
            "*head tilt* That's a new one. I only know the rules and the portal. And treats.",
            "Ruff question! I'm better with the rules and the portal.",
        ),
    },
    "mittens": {
        "not_found": ("I poked my nose in every drawer. Nothing. Ask the board?",),
        "off_topic": (
            "Curious question, but not one for this cat. Rules and the portal are my thing.",
        ),
    },
    "porch": {
        "not_found": ("I've checked every room in the house. Not there. The board will know.",),
        "off_topic": ("That's not under my roof. Try me on the rules or the portal!",),
    },
}
# The plain Help helper and days of remembrance: plain words when there's no answer.
PLAIN_CANT = {
    "not_found": (
        "That isn't in the Help guide or the community's documents. The board can answer it.",
        "I couldn't find that in the Help guide or the community's documents. Please ask the "
        "board.",
    ),
    "off_topic": (
        "I can only help with the community's rules and the portal.",
        "That's outside the community's rules and the portal, so I can't help with it.",
    ),
}
LAST_KEY = "acorn_last_line"
# Only lines shown as an answer are remembered: the "busy" line sits unseen in every page's
# panel, so remembering it would write the session on every page (D-ACORN-DAFT review).
REMEMBER = frozenset({"not_found", "off_topic", "serious"})


def options(kind: str, helper=None, other: str = "", plain: bool = False) -> list[str]:
    """Every line the helper may say for ``kind``: the shared ones that fit, their own "busy"
    lines and their own lines from OWN (``{other}`` filled in, or left out without a name).
    ``plain`` (a day of remembrance) or the plain Help helper: plain words where there are some."""
    key = "acorn" if helper is None else helper.key
    if kind in PLAIN_CANT and (plain or key == "plain"):
        return list(PLAIN_CANT[kind])
    found = list(_fits(SETS[kind], helper))
    if kind == "busy" and helper is not None and key != "acorn":
        found += list(helper.busy)
    for own in OWN.get(key, {}).get(kind, ()):
        if "{other}" not in own:
            found.append(own)
        elif other:
            found.append(own.format(other=other))
    return found


def line(kind: str, helper=None, request=None, other: str = "", plain: bool = False) -> str:
    """One of the helper's lines for ``kind`` (a key of SETS), a different pick each time and
    never the one this person saw last time for ``kind`` (kept in their own session).
    ``helper``: a community.helpers.Helper; None or Acorn gets all of Acorn's lines.
    ``other``: for Duncan and Lilly, the bulldog who didn't come."""
    choices = options(kind, helper, other, plain)
    session = getattr(request, "session", None) if kind in REMEMBER else None
    last = session.get(LAST_KEY) if session is not None else None
    last = last if isinstance(last, dict) else {}
    fresh = [o for o in choices if o != last.get(kind)] or choices
    choice = secrets.choice(fresh)
    if session is not None:
        session[LAST_KEY] = {**last, kind: choice}
    return choice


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


# A "can I...?" whose answer is someone else's approval (D-ACORN-APPROVAL, owner 2026-12-19: "I'd
# prefer it didn't say yes because people see that and will think it's permission", "or even a
# funny answer like 'I love purple, but it's not for me to decide'"). Never a yes or a no: the
# line says the helper doesn't decide, and the answer under it says who does.
NOT_MY_CALL = (
    "I'd love to say yes, but it's not my call!",
    "Great idea, but it's not for me to decide.",
    "Ooh, I like it! But that one isn't up to me.",
    "Sounds lovely, but I don't get a say in that one!",
    "Not my call, I'm afraid, but here's who decides.",
)
# When the question names a color: "I love purple, but it's not for me to decide."
NOT_MY_CALL_COLOR = (
    "I love {color}, but it's not for me to decide!",
    "{Color}? Lovely! But it's not my call.",
    "I'm a fan of {color}, but I don't get a say in that one.",
)
PLAIN_NOT_MY_CALL = ("That needs approval before you start.",)
_COLORS = (  # private: "grey" is only matched, never said
    "purple|red|blue|green|yellow|orange|pink|black|white|gray|grey|brown|teal|turquoise|"
    "beige|tan|navy|lavender|lilac|violet|magenta|gold|silver|cream|maroon|burgundy|lime"
)


def not_my_call(question: str, helper=None, plain: bool = False) -> str:
    """The playful lead over an approval-needed answer; plain words on a quiet day or for the
    plain Help helper. A color named in the question is named back."""
    if plain or (helper is not None and helper.key == "plain"):
        return PLAIN_NOT_MY_CALL[0]
    # Only a color the question paints with (stand-in SIR-506: "my red truck" is no paint job).
    m = re.search(
        rf"\b(?:paint|repaint|stain|color|colour)\w*\s+(?:[\w']+\s+){{0,4}}?({_COLORS})\b",
        question or "",
        re.I,
    )
    if m:
        color = m.group(1).lower().replace("grey", "gray")
        return secrets.choice(NOT_MY_CALL_COLOR).format(color=color, Color=color.capitalize())
    return secrets.choice(NOT_MY_CALL)
