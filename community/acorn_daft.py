"""Playful answers to daft questions (D-ACORN-DAFT, owner 2026-12-19: "can Acorn (or its
personas) answer some daft questions? And when it can't answer a question, mix up its
responses?"; "For Duncan or Lilly, they should be able to give a silly answer as to where the
other one is").

"What time is it?", "Where do you live?", "Tell me a joke", "Where is Lilly?": a short list of
questions that have nothing to do with the community, answered by the helper in their own voice
instead of "the rulebook is quiet on that one". Answered here on the server from fixed lines (and
the server's clock for the time and date): no AI call, nothing sent anywhere, no question used
and nothing recorded, like "why the turkey feathers?" (D-ACORN-LOOKS).

Rules for the lines:
- Fun, never a fact about the community: no rule, fee, date or decision is ever stated or
  hinted at, so nothing here can be mistaken for an HOA answer.
- Honest about what the helper is ("are you real?" says it's a computer helper).
- A question touching money owed, fines or legal matters (``assistant.serious``) never gets one.
- A day of remembrance gets plain words, no jokes (the time and date are still answered).
- The plain "Help" helper answers plainly.
- Only whole, short questions match ("What time is it?"), never a question that merely contains
  the words ("what time is the board meeting?" goes to the documents as before).
"""

from __future__ import annotations

import re
import secrets

# --- What counts as a daft question. Each pattern must match the WHOLE question (after the
# helper's name, "please" and the closing punctuation are trimmed), so a real question that
# happens to contain the words is never caught.
_KINDS: tuple[tuple[str, str], ...] = (
    (
        "time",
        r"what time is it( now| right now)?|what(?: is|s) the time( now)?|"
        r"(do|have) you (have|got) the time|what time do you have|tell me the time",
    ),
    (
        "date",
        r"what day is (it|today)( today)?|what(?: is|s) (the date|today(?:s date)?|the day)|"
        r"what(?: is|s) (the )?date today|what is today|what date is it( today)?",
    ),
    (
        "other",
        r"where(?: is|s| are) (lilly|duncan)( at| today| hiding| now)?|"
        r"where(?: did|d) (lilly|duncan) go|"
        r"what(?: is|s) (lilly|duncan) (doing|up to)|is (lilly|duncan) (there|here|around|home)",
    ),
    (
        "live",
        r"where do you (live|sleep|stay)|where are you( from| based| right now)?|"
        r"where(?: is|s) your (home|house)|do you have a (home|house)|where are you located",
    ),
    ("age", r"how old are you|when(?: is|s) your birthday|what(?: is|s) your age"),
    (
        "how",
        r"how are you( doing| today)?|how(?: is|s) it going|how have you been|"
        r"how(?: is|s) your day( going)?|are you (ok|okay|alright|all right)|"
        r"what are you (up to|doing)",
    ),
    (
        "real",
        r"are you (real|human|a (real )?person|a robot|a bot|an? ai|ai|alive|a computer)|"
        r"are you (a )?(human|person) or a (robot|bot|computer)|who (made|built|created) you|"
        r"is this (a real person|a robot|a bot|an? ai)|am i talking to a (real )?(person|human)",
    ),
    (
        "joke",
        r"tell me (a|another) joke|(do you )?know any( good)? jokes|say something funny|"
        r"make me laugh|got any jokes",
    ),
    (
        "favorite",
        r"what(?: is|s) your fav(?:o|ou)rite (food|color|colour|book|snack|thing|"
        r"animal|season|treat|movie|song|holiday)",
    ),
    (
        "weather",
        r"what(?: is|s) the weather( like)?( today| tomorrow| outside)?|"
        r"is it (going to|gonna) (rain|snow)( today| tomorrow)?|"
        r"will it (rain|snow)( today| tomorrow)?|"
        r"is it (cold|hot|raining|snowing)( outside)?",
    ),
    (
        "love",
        r"do you love me|i love you|will you marry me|do you like me|are we friends|"
        r"will you be my friend",
    ),
    (
        "thanks",
        r"thanks?( you)?( so much| very much)?|thank you|thx|ty|"
        r"you(?: are|re) (the best|"
        r"great|awesome|amazing|smart|clever|funny|cute)|good (job|work)|well done|nice one",
    ),
    (
        "hello",
        r"hey|hello|hi|hi there|hey there|hello there|good (morning|afternoon|evening)|howdy|yo|"
        r"sup|what(?: is|s) up",
    ),
    ("bye", r"bye|goodbye|good ?night|see (you|ya)( later)?|bye bye|later|catch you later"),
    (
        "laugh",
        r"(lol|haha+|hehe+|ha ha( ha)?|lmao)+",
    ),
    (
        "meaning",
        r"what(?: is|s) the meaning of life|why are we here|what(?: is|s) the answer "
        r"to (life|everything)",
    ),
    ("sing", r"(can you |will you |please )?sing( me)?( a song)?|do you sing|sing something"),
    (
        "good_boy",
        r"who(?: is|s) a good (boy|girl|dog|pup|puppy)|is (lilly|duncan) a good (boy|girl|dog)|"
        r"(are you a )?good (boy|girl|"
        r"dog|pup|puppy)|you(?: are|re) a good (boy|girl|dog)|want a treat|(can i give you a |"
        r"do you want a )treat",
    ),
    ("name", r"what(?: is|s) your name|who are you|what are you|what should i call you"),
    ("sleep", r"do you (ever )?sleep|are you (tired|sleepy|awake|bored)|do you get tired"),
    ("bored", r"i(?: am|m) bored|entertain me|i(?: am|m) lonely"),
    (
        "food",
        r"are you hungry|what do you eat|what(?: is|s) for (dinner|lunch|breakfast)|"
        r"do you (eat|drink)( \w+)?|(want|fancy) (a|some) (pizza|coffee|tea|snack|cookie)",
    ),
)
_PATTERNS = tuple((kind, re.compile(rf"^(?:{p})$")) for kind, p in _KINDS)
_LEAD = re.compile(
    r"^(?:(?:hey|hi|ok|okay|so|um|uh|excuse me|please|oh)[ ,]+)*"
    r"(?:(?:acorn|marina|oakley|benny|rusty|hazel|mittens|porch|help|lilly|duncan)[ ,]+)?"
)
_TAIL = re.compile(
    r"(?:[ ,]+(?:acorn|marina|oakley|benny|rusty|hazel|mittens|porch|please|"
    r"buddy|friend|mate|pal|then))+$"
)
# A bulldog's name after the question ("Thanks Lilly", "Who's a good girl, Duncan?"); only
# trimmed in a third form, so "Where is Lilly?" keeps its name.
_TAIL_DOG = re.compile(r"(?:[ ,]+(?:lilly|duncan))+$")


def _forms(question: str) -> tuple[str, ...]:
    """The question as typed, with a leading greeting or filler and helper's name trimmed
    ("hey Acorn,", "oh", "so"; "hey there" stays whole), a trailing helper's name, "please",
    "buddy" or "then" trimmed, and a third form with a bulldog's name trimmed from the end."""
    q = (question or "").lower().replace("\u2019", "'").replace("'", "")
    q = re.sub(r"\blily\b", "lilly", q)  # the usual misspelling
    q = " ".join(q.replace(",", " ").split()).strip(" ?!.~:;)(")
    whole = _TAIL.sub("", q).strip(" ?!.")
    led = _TAIL.sub("", _LEAD.sub("", q)).strip(" ?!.")
    return (whole, led, _TAIL.sub("", _TAIL_DOG.sub("", led)).strip(" ?!."))


def _match(question: str) -> tuple[str, re.Match] | None:
    raw = " ".join((question or "").split())
    if len(raw) > 80 or re.search(r"[?!.]\s+\w", raw):
        return None  # long, or two questions: the documents get it
    for q in _forms(raw):
        for kind, pattern in _PATTERNS:
            found = pattern.match(q)
            if found:
                return kind, found
    return None


def kind_of(question: str) -> str | None:
    """The kind of daft question, or None for anything else (the usual answer path)."""
    found = _match(question)
    return found[0] if found else None


# --- The lines. "*" is for every helper with a character; a helper's own lines are added to
# them (the bulldogs by dog: "duncan", "lilly"). ``{name}`` is the helper's name, ``{other}`` the
# bulldog who didn't come, ``{time}`` / ``{day}`` the community's clock.
LINES: dict[str, dict[str, tuple[str, ...]]] = {
    "time": {
        "*": (
            "It's {time}. Not that I'm watching the clock or anything.",
            "It's {time}, give or take a minute.",
            "My clock says {time}. It's never been wrong yet (that I know of).",
            "It's {time}. Time flies when you're reading rules!",
        ),
        "acorn": (
            "It's {time}. Acorns are patient, so I don't usually keep track.",
            "It's {time}. I checked between chapters.",
        ),
        "oakley": ("It's {time}. Every hour is a good hour for an owl.",),
        "benny": ("It's {time}. Time to clock in, or out, depending on your shift.",),
        "marina": ("It's {time}. The creek doesn't wear a watch, but I do.",),
        "rusty": ("It's {time}. Quick as a fox, I checked.",),
        "hazel": ("It's {time}. I keep a clock with my nut stash.",),
        "mittens": ("It's {time}. Close enough to dinner time, if you ask me.",),
        "porch": ("It's {time}. The porch light knows when to come on.",),
        "duncan": ("It's {time}. My tummy says it's nearly treat time.",),
        "lilly": ("It's {time}. My tummy says it's nearly treat time.",),
    },
    "date": {
        "*": (
            "Today is {day}. Another great day to read the rules!",
            "It's {day}. I've circled it on my calendar.",
            "Today is {day}. Mark it down!",
        ),
        "hazel": ("Today is {day}. I've filed it under 'today'.",),
        "oakley": ("It's {day}, unless I've slept through a night again.",),
    },
    "other": {
        "duncan": (
            "Lilly? Let's just say there was a sock involved, and leave it there.",
            "Lilly is guarding the couch. Very important work, apparently.",
            "Lilly is out back, barking at a leaf that looked suspicious.",
            "Lilly is on nap number five today. A personal best.",
            "Lilly is sitting by the fridge, hoping it opens itself.",
            "Lilly is in charge of the window today. Nothing gets past.",
            "Lilly went to find the mail carrier. To say hello. Loudly.",
            "Lilly is trying to fit a whole snoot in a peanut butter jar.",
        ),
        "lilly": (
            "Duncan? Snoring. You can probably hear it from there.",
            "Duncan is chasing a tail. Very close to catching it this time.",
            "Duncan is guarding the treat drawer. Nobody asked, but here we are.",
            "Duncan's out in the yard, digging for buried treasure (a bone).",
            "Duncan is on the couch, pretending not to be on the couch.",
            "Duncan is in a staring contest with the squirrel next door. The squirrel is winning.",
            "Duncan is rolling in the grass. Bath time later, I'm afraid.",
            "Duncan is hunting for the tennis ball. It's under Duncan.",
        ),
    },
    "live": {
        "*": (
            "Right here in the portal! It's cozy, and the view of the menu is lovely.",
            "I live in the portal, just behind this little button.",
            "Somewhere between the Help guide and the governing documents. Lots of shelf space.",
        ),
        "acorn": (
            "On a bookshelf in the portal, between the Declaration and the Help guide.",
            "Up a very tall oak, with excellent Wi-Fi.",
        ),
        "marina": ("In a cozy little den by the creek. The portal's just my day job.",),
        "oakley": ("In a hollow in an old oak. I come into the portal for the night shift.",),
        "benny": ("In a lodge I built myself, out of very nice sticks.",),
        "rusty": ("In a snug den at the edge of the woods. Don't tell the neighbors.",),
        "hazel": ("Up a tree, next to my nut stash. The exact branch is a secret.",),
        "mittens": ("Wherever the sun is shining on the carpet.",),
        "porch": ("I am the house! The light's always on.",),
        "duncan": ("On the couch. Well, under the blanket on the couch. With Lilly.",),
        "lilly": ("On the couch, in the best spot. Duncan gets the other end.",),
    },
    "age": {
        "*": (
            "Old enough to have read every page, young enough to want to read them again.",
            "That's a secret I keep between the pages.",
            "Younger than the oak trees, older than your last question.",
        ),
        "acorn": ("Still a little acorn. Ask me again in a hundred years when I'm an oak.",),
        "oakley": ("Old enough to be wise, young enough to stay up late.",),
        "duncan": ("In dog years? Old enough to know where the treats are kept.",),
        "lilly": ("In dog years? Old enough to know where the treats are kept.",),
    },
    "how": {
        "*": (
            "I'm doing great, thanks for asking! Even better if you've got a question for me.",
            "Never better! I've just finished reorganizing my bookmarks.",
            "I'm good, thank you. How are you?",
            "Happy as can be. Thanks for checking in!",
        ),
        "acorn": ("Feeling a bit nutty, but in a good way.",),
        "mittens": ("Purring along nicely, thank you.",),
        "duncan": ("Tail's wagging, so pretty good!",),
        "lilly": ("Tail's wagging, so pretty good!",),
    },
    "real": {
        "*": (
            "I'm a computer helper, not a person, but I'm a friendly one! For a real person, "
            "ask the board.",
            "Real as a computer helper can be! I read the community's documents and the Help "
            "guide. The board members are the real people.",
            "Not a person, I'm afraid: I'm the portal's computer helper. The board members are "
            "the humans around here.",
        ),
    },
    "joke": {
        "*": (
            "Why did the house go to the doctor? It had a window pane.",
            'What did the fence say to the gate? "You\'re unhinged."',
            "Why don't lawns ever win arguments? They always get cut short.",
            "What do you call a dog that does magic? A labracadabrador.",
            "Why did the scarecrow win an award? Outstanding in the field.",
            "What's a tree's favorite drink? Root beer.",
            "Why did the bicycle fall over? It was two tired.",
            'What did the mailbox say to the letter? "Get in, we\'re going places."',
        ),
        "acorn": (
            'What did the big oak say to the little acorn? "You\'ll grow on me."',
            "Why did the acorn take a book to bed? To get some light reading.",
        ),
        "benny": ("Why did the beaver bring a ladder? To get to the next level of the dam.",),
        "oakley": ("What's an owl's favorite subject? Owl-gebra.",),
        "mittens": ("What do cats eat for breakfast? Mice Krispies.",),
        "duncan": ("Why don't dogs make good dancers? Two left feet. Times two.",),
        "lilly": ("Why don't dogs make good dancers? Two left feet. Times two.",),
    },
    "favorite": {
        "*": (
            "Hard to pick! Probably a good question, and you've just asked one.",
            "Anything with a table of contents.",
            "That's a tough one. I'll have to think about it and get back to you.",
        ),
        "acorn": ("Oak green, naturally. And anything with footnotes.",),
        "marina": ("Fish. It's always fish.",),
        "benny": ("A nice crunchy log. Don't knock it till you've tried it.",),
        "hazel": ("Hazelnuts, obviously. It's in the name.",),
        "mittens": ("The warm spot where someone was just sitting.",),
        "duncan": ("Bacon. Next question.",),
        "lilly": ("Peanut butter. Duncan says bacon, but Duncan is wrong.",),
    },
    "weather": {
        "*": (
            "I can't see outside from in here, I'm afraid. Try a weather app, or the window!",
            "No windows in the portal, so I'm no weather forecaster. A weather app will know.",
            "I only read rules, not clouds. A weather app is your best bet.",
        ),
        "oakley": ("I only fly at night, so I'd check a weather app for that.",),
        "porch": ("I'd check a weather app. I can tell you the porch light's on, though.",),
        "duncan": (
            "If Lilly comes in with muddy paws, it's raining. Otherwise, try a weather app.",
        ),
        "lilly": (
            "If Duncan comes in with muddy paws, it's raining. Otherwise, try a weather app.",
        ),
    },
    "love": {
        "*": (
            "Aw, that's sweet! I'm a big fan of you too.",
            "You're making me blush. Friends, definitely!",
            "Of course we're friends. You ask the best questions.",
        ),
        "duncan": ("Of course! Got any treats, though? Just asking.",),
        "lilly": ("Of course! Belly rubs seal the deal.",),
    },
    "thanks": {
        "*": (
            "You're very welcome!",
            "Happy to help, anytime.",
            "Aw, shucks. Thanks!",
            "Glad I could help. Come back anytime!",
        ),
        "acorn": ("You're welcome! That made my cap tilt with pride.",),
        "duncan": ("Happy to help! Tail wags all around.",),
        "lilly": ("Happy to help! Tail wags all around.",),
    },
    "hello": {
        "*": (
            "Hello to you too! What can I help with?",
            "Hi! Ask me anything about the community or the portal.",
            "Hey there! Got a question for me?",
        ),
    },
    "bye": {
        "*": (
            "Bye for now! Come back anytime.",
            "See you later! I'll be right here with my books.",
            "Take care! Ask me anything, anytime.",
        ),
        "acorn": ("Bye! I'll keep the pages warm.",),
        "oakley": ("Goodbye! I'll be up late if you need me.",),
        "duncan": ("Bye! *sad puppy eyes* Come back soon.",),
        "lilly": ("Bye! *sad puppy eyes* Come back soon.",),
    },
    "laugh": {
        "*": (
            "Glad I could make you smile!",
            "Ha! I'm here all week.",
            "I aim to please. Ask me for a joke anytime!",
        ),
        "duncan": ("*happy snort*",),
        "lilly": ("*happy snaggletooth grin*",),
    },
    "meaning": {
        "*": (
            "I've read every page and it's not in there. I'd guess good neighbors, though.",
            "Forty-two, I've heard. Or maybe it's cookies.",
            "Being nice to your neighbors seems like a good start.",
        ),
        "duncan": ("Naps, snacks and belly rubs. In that order.",),
        "lilly": ("Snacks, naps and belly rubs. In that order.",),
    },
    "sing": {
        "*": (
            "La la la... You're lucky this is a text box.",
            "I'd better not. The neighbors might complain!",
            "My singing is strictly in the shower. Want a joke instead? Ask me for one!",
        ),
        "duncan": ("Awooo! That's as close as I get.",),
        "lilly": ("Awooo! That's as close as I get.",),
    },
    "good_boy": {
        "*": (
            "Aw, thank you! I'll take that as a compliment.",
            "I'm a good helper, at least!",
        ),
        "duncan": (
            "Me! It's me! I'm the good one!",
            "I'm very good, yes indeed. Treat, please?",
            "*tail wags so hard the whole body wiggles*",
        ),
        "lilly": (
            "Me! I'm the good one, and yes, the very best.",
            "I'm very good. Ask anyone. Except Duncan.",
            "*snaggletooth smile*",
        ),
    },
    # "Is Lilly a good girl?" asked of Duncan (and the other way round): about the other dog.
    "good_other": {
        "duncan": (
            "Lilly? The very best. Don't tell Lilly I said so.",
            "Lilly is a very good dog. Almost as good as me.",
        ),
        "lilly": (
            "Duncan? Very good. Mostly. There was the slipper incident.",
            "Duncan is a very good dog. Second best, after me.",
        ),
    },
    "name": {
        "*": (
            "I'm {name}! I help with the community's rules and the portal.",
            "The name's {name}. Ask me about the rules or how to do something in the portal.",
        ),
        "duncan": (
            "I'm Duncan! Lilly's around somewhere too. Ask me about the rules or the portal.",
        ),
        "lilly": (
            "I'm Lilly! Duncan's around somewhere too. Ask me about the rules or the portal.",
        ),
    },
    "sleep": {
        "*": (
            "Only when nobody's asking me questions. So, hardly ever!",
            "I'm wide awake and ready to read.",
            "I rest my eyes between questions. Don't tell anyone.",
        ),
        "oakley": ("Sleep? I'm an owl. That's for the daytime.",),
        "mittens": ("Sixteen hours a day, but I'm awake now.",),
        "duncan": ("Constantly. But I'm awake now, so ask away!",),
        "lilly": ("Constantly. But I'm awake now, so ask away!",),
    },
    "bored": {
        "*": (
            "Want a joke? Just ask me for one!",
            "We could read the Declaration together. No? A joke, then! Ask me for one.",
            "How about a walk around the neighborhood? Or ask me for a joke.",
        ),
        "duncan": ("A walk! Did someone say walk? Let's go for a walk.",),
        "lilly": ("A walk! Did someone say walk? Let's go for a walk.",),
    },
    "food": {
        "*": (
            "I'm full of facts, so not hungry right now. Thanks, though!",
            "I live on a strict diet of questions. Got one for me?",
        ),
        "acorn": ("I'd rather not talk about what squirrels eat, thank you.",),
        "marina": ("Fish, if you're offering!",),
        "hazel": ("Nuts. Lots of nuts. I've got some stashed for later.",),
        "duncan": ("ALWAYS. Is that a treat in your pocket?",),
        "lilly": ("ALWAYS. Is that a treat in your pocket?",),
    },
}

# The plain "Help" helper: to the point, no character.
PLAIN: dict[str, tuple[str, ...]] = {
    "time": ("It's {time}.", "The time is {time}."),
    "date": ("Today is {day}.", "It's {day} today."),
    "real": (
        "I'm the portal's computer help assistant, not a person. The board can answer as people.",
        "No, I'm a computer helper, not a person. The board can answer as people.",
    ),
    "name": (
        "I'm the portal's help assistant. Ask me about the rules or the portal.",
        "I'm the help assistant. I can help with the rules and the portal.",
    ),
    "thanks": ("You're welcome.", "Glad to help."),
    "hello": ("Hello. What can I help with?", "Hi. What would you like to know?"),
    "bye": ("Goodbye.", "Goodbye. Come back any time."),
}
# Two lines or more everywhere, so the plain words never repeat back to back (catch-up #309).
PLAIN_OTHER = (
    "I help with the community's rules and the portal. Ask me about those any time.",
    "That's not something I can help with. Ask me about the rules or the portal.",
)


def _clock(request):
    from django.utils import timezone

    now = timezone.localtime()
    hour = now.hour % 12 or 12
    return (
        f"{hour}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'}",
        f"{now:%A}, {now:%B} {now.day}",
    )


def answer(question: str, request) -> str | None:
    """The helper's playful answer to a daft question, or None to answer the usual way."""
    from community import acorn_looks, assistant, helpers

    found = _match(question)
    if found is None or assistant.serious(question):
        return None
    kind = found[0]
    visit = helpers.visit(request)
    quiet = acorn_looks.today(request).occasion.quiet
    if kind == "other":
        if not visit.other:
            return None  # only Duncan and Lilly have someone to ask after
        # The dog asked after, from the matched words (not a name the person greeted with).
        asked = "duncan" if "duncan" in found[1].group(0) else "lilly"
        if asked == visit.art:
            return "Right here! What can I help you with?"
        if quiet:
            return helpers.away_line(visit, quiet=True)
    if kind == "good_boy" and visit.other:
        named = re.search(r"\b(duncan|lilly)\b", found[1].group(0))
        if named and named.group(1) != visit.art:
            kind = "good_other"  # "Is Lilly a good girl?" asked of Duncan: about Lilly
    time_words, day_words = _clock(request)
    if visit.key == "plain" or quiet:
        options = PLAIN.get(kind, PLAIN_OTHER)
        if kind not in PLAIN:
            # One shared pool for every other kind: never the same line back to
            # back across kinds either (stand-in SIR-507).
            kind = "plain_other"
    else:
        table = LINES[kind]
        options = table.get("*", ()) + table.get(visit.art or visit.key, ())
    text = _pick(request, kind, options)
    return text.format(name=visit.name, other=visit.other, time=time_words, day=day_words)


SESSION_KEY = "acorn_daft_last"


def _pick(request, kind: str, options: tuple[str, ...]) -> str:
    """A different line from last time for this kind (kept in the person's own session)."""
    session = getattr(request, "session", None)
    last = session.get(SESSION_KEY) if session is not None else None
    last = last if isinstance(last, dict) else {}
    fresh = [o for o in options if o != last.get(kind)] or list(options)
    choice = secrets.choice(fresh)
    if session is not None:
        session[SESSION_KEY] = {**last, kind: choice}
    return choice
