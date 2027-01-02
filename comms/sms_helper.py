"""Text the portal's number and the helper answers (D-SMS-HELPER, owner 2026-12-31).

A person with a confirmed cell number texts the number the portal's texts come from. Their
own helper (``community.helpers``) answers by text through ``community.assistant.ask``, so
what it may read and each person's limits are the same as in the portal. What it can't answer
becomes the person's own request to the board, which waits in the Inbox.

* **Pull only**: the worker asks Twilio for new texts every minute (``poll``), and every few
  seconds while someone is texting. No webhook and no page without a sign-in.
* **Information, not links** (owner 2027-01-02): the portal's own answer stands in the text
  (``assistant_mine.TEXTED``): of the person's records what they see as a homeowner, of the
  community's what every owner can see, never anything board-only or from an executive session.
  Statements, how they pay and the board's lists are a link to sign in. Every figure is filled in
  by the portal. A sender can be faked, but the answer only goes to the number on file.
* **Kept**: that a text came in, from which login and what became of it (``HelperText``).
  Never the number. The question and the reply stand in What people asked, without who asked.
* **Carrier words** (STOP, START, HELP ...) are answered by Twilio itself: the portal adds
  nothing, and STOP turns every text off here too.
* Each text is answered once. One cut off before its answer is taken up again; one cut off
  while the answer was being sent is not, since it may have gone.
"""

from __future__ import annotations

import datetime
import logging
import re
import unicodedata
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from comms import own_home, sms
from comms.models import HelperText, HelperTextState, HelperTextWhy
from core import rate_limit

logger = logging.getLogger(__name__)

FEATURE = "sms_helper"
BEAT = "sms_helper_since"  # core.Heartbeat: when the portal first looked
LOOKED = "sms_helper_looked"  # core.Heartbeat: when Twilio last handed the texts over
MAX_AGE = timedelta(hours=12)  # an older text is not answered out of the blue
STUCK_AFTER = timedelta(minutes=5)
MAX_TRIES = 3
TALKING = timedelta(minutes=5)  # look again within seconds this long after a text
AGAIN_SECONDS = 8
KEEP = timedelta(days=90)
MAX_REPLY = 480  # about three texts
MAX_QUESTION = 1600  # the longest text a phone sends
REPLIES_PER_DAY = 40
TO_BOARD_PER_DAY = 5
STRANGERS_PER_DAY = 20  # numbers the portal doesn't know, all together

NOT_LISTED = "Items only for the board or a committee are in the portal."
LEAVES_OUT = frozenset({"next_meeting", "events", "announcements", "decisions", "open_votes"})
STOP_WORDS = frozenset(
    {"stop", "stopall", "stop all", "unsubscribe", "cancel", "end", "quit", "revoke", "optout"}
    | {"opt out", "opt-out"}
)
# "Please stop texting me": Twilio acts only on its own words, so the portal does it here.
STOP_ASKED = re.compile(
    r"(?:please )?(?:(?:stop|quit|end|unsubscribe|opt out)|(?:do not|don't|dont) (?:text|message))"
    r"(?: (?:please|now|texting|messaging|sending|texts?|messages?|me|us|all|these|the|from|of"
    r"|any ?more|again|thanks|thank you))*"
)
TWILIO_WORDS = frozenset({"start", "yes", "unstop", "help", "info"})
# "Thanks" after a reminder is not a question for the board.
NO_ANSWER = (
    frozenset({"ok", "okay", "k", "kk", "no", "nope", "yep", "yup", "yeah", "sure", "got", "it"})
    | frozenset({"will", "do", "sounds", "good", "great", "perfect", "cool", "nice", "awesome"})
    | frozenset({"thx", "ty", "thanks", "thank", "you", "u", "many", "much", "appreciated", "so"})
    | frozenset({"very", "a", "lot", "again", "all", "done", "paid", "received"})
    | frozenset(
        {"that", "s", "thats", "worked", "works", "helped", "helps", "helpful", "for", "your"}
    )
)
EMERGENCY = re.compile(
    r"\b(?:emergency|911|fire(?! ?(?:pits?|places?|works?|hydrants?|lanes?|wood|rings?)\b)|"
    r"smoke (?:coming|pouring)|(?:smell|see)(?:s|ing)? (?:of )?(?:gas|smoke)|gas leak|"
    r"break-?ins?|(?:broke|broken|breaking) in(?:to)?|"
    r"intruder|shooting|gun|unconscious|heart attack|overdose|suicid\w*)\b",
    re.I,
)


def available(request=None) -> bool:
    from community import assistant
    from core import features

    on = all(features.enabled(key, request) for key in (FEATURE, "sms", assistant.FEATURE))
    return on and sms.can_send()


# --- Who is texting ------------------------------------------------------------------


def person_at(number: str):
    """The login that confirmed ``number`` and may use the helper, or None. Two people of a
    home on one phone: the one who confirmed it last."""
    from community import assistant
    from community.services import logins_at_number
    from core import policy

    return next((u for u in logins_at_number(number) if policy.can(u, assistant.PERMISSION)), None)


def number_of(user_id: int) -> str:
    """The confirmed number of a login that may use the helper now, or ""."""
    from community.services import confirmed_number

    number = confirmed_number(user_id)
    return number if number and available() else ""


def name_for(user) -> str:
    """The helper this person picked; of Duncan and Lilly, the one on duty today."""
    from types import SimpleNamespace

    from community import helpers

    return helpers.visit(SimpleNamespace(user=user)).name


def invitation(number: str = "", *, user=None) -> str:
    """ "Reply for help from Duncan, the portal's helper. " for the end of a text, or ""."""
    if not available():
        return ""
    user = user or person_at(number)
    if user is None:
        return ""
    name = name_for(user)
    who = "the portal's helper" if name == "Help" else f"{name}, the portal's helper"
    return f"Reply for help from {who}. "


# --- Words ---------------------------------------------------------------------------

_PLAIN = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2010": "-",
        "\u2011": "-",
        "\u2012": "-",
        "\u2212": "-",
        "\u2032": "'",
        "\u2033": '"',
        "\u00d7": "x",
        "\u2044": "/",
        "\u2013": "-",
        "\u2014": "-",
        "\u2026": "...",
        "\u2022": "-",
        "\u00a0": " ",
        "\u00a7": "Section ",
    }
)

_FRACTION = re.compile("(\\d)([\u00bc-\u00be\u2150-\u215e])")


def plain(text: str) -> str:
    """Letters every phone gets at the cheap rate: one curly quote or emoji more than
    doubles what a text costs."""
    text = _FRACTION.sub(r"\1 \2", text or "")  # 6\u00bd is 6 1/2, never 612
    text = unicodedata.normalize("NFKD", text.translate(_PLAIN)).replace("\u2044", "/")
    # An accent goes, its letter stays; anything else leaves a gap, so nothing runs together.
    kept = "".join(
        c if c.isascii() else "" if unicodedata.category(c) in ("Mn", "Cf") else " " for c in text
    )
    return " ".join(kept.split())


def link(path: str) -> str:
    return settings.PORTAL_BASE_URL + path if path.startswith("/") else path


def _without_phones(text: str) -> tuple[str, bool]:
    """Phone numbers out: the texting registration says the portal's texts carry none."""
    from community import assistant

    short = assistant.PHONE.sub("(number in the portal)", text)
    short = assistant.SHORT_PHONE.sub("(number in the portal)", short)
    return short, short != text


def fit(words: str, url: str = "", *, always: bool = False) -> str:
    """``words`` in one reply, cut at a word when long; ``url`` where there is more to read
    (``always``: also under a short one)."""
    words, hidden = _without_phones(plain(words))
    cut = len(words) > MAX_REPLY
    if cut:
        words = words[:MAX_REPLY].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
    if url and (cut or hidden or always):
        words += f" More: {link(url)}"
    return words


# What is behind the link, for what isn't texted.
TO_SEE = {
    "statement": "your statement",
    "payment_method": "how you pay",
    "waiting": "what's waiting for you",
    "arc_queue": "the architectural requests in progress",
    "past_due": "the homes past due",
    "unpaid_bills": "the unpaid vendor bills",
    "violations": "the open violations",
    "owner_requests": "the open owner requests",
    "vendor_insurance": "the vendors' insurance",
    "inspections": "the inspections",
}


def _records(mine) -> str:
    """A link instead of the answer, saying what it opens."""
    url = mine.link[1] if mine.link else reverse("home")
    return f"Sign in to see {TO_SEE.get(mine.intent, 'that')}: {link(url)}"


def _lines(mine) -> tuple[list[str], bool]:
    """(the portal's own answer, line by line; whether its page has more)."""
    from community import assistant_mine

    if mine is None or mine.intent not in assistant_mine.TEXTED:
        return [], False
    said = [line.text if line.by_text is None else line.by_text for line in mine.lines]
    said = [words for words, line in zip(said, mine.lines, strict=True) if words and not line.more]
    if said and mine.intent == "vendors" and not said[0].startswith("No resident"):
        said.insert(0, "From residents' reviews, not a recommendation by the association:")
    return said, any(line.more for line in mine.lines)


def _whole_lines(lines: list[str], url: str, *, more: bool, before: str = "") -> str:
    """As many whole lines as fit a reply after ``before``, and the page's link for the rest:
    a figure is never cut in half."""
    words = before
    for line in lines:
        line = plain(line)
        gap = "" if not words else " " if words[-1] in ".:!?" else "; "
        if words and len(words + gap + line) > MAX_REPLY:
            more = True
            break
        words += gap + line
    words = words[:1].upper() + words[1:]
    return fit(words, url, always=more)


def _for_this_person(answer, user, question: str, number: str) -> None:
    """The answer's own records as they may go out (``comms.own_home``): none for a question
    about somebody else or for a phone others share, each says whose home it is about, and a line
    that names another home is left out. Someone on the board or a committee is told that they
    get what every owner can see, so "nothing on the calendar" isn't taken for all of it."""
    from community import assistant_mine
    from core import navigation, policy

    mine = answer.mine
    if answer.outcome == "answered" and own_home.asks_a_fact_elsewhere(user, question):
        answer.mine = assistant_mine.Mine("home", "One home")
        return
    if mine is None or mine.intent not in assistant_mine.TEXTED:
        return
    of_a_home = mine.intent in assistant_mine.OF_A_HOME
    instead = ""
    if own_home.asks_elsewhere(user, question) or (of_a_home and own_home.asks_of_others(question)):
        instead = "home"
    elif of_a_home and not own_home.sole_holder(user, number):
        instead = "shared"
    if instead:  # what the documents say about the question still goes out
        answered = answer.outcome == "answered"
        answer.mine = None if answered else assistant_mine.Mine(instead, "One home")
        return
    kept = []
    for line in mine.lines:
        words = line.text if line.by_text is None else line.by_text
        if not own_home.tells_of_another(
            user,
            words,
            names=mine.intent not in ("board", "vendors"),
            board=False,
            strict=mine.intent in LEAVES_OUT,
        ):
            kept.append(line)
    if len(kept) < len(mine.lines):
        kept.append(assistant_mine.Line("", more=True))
    mine.lines = kept
    if of_a_home:
        homes = [address for _number, address in own_home.own_lots(user).values()]
        named = all(any(home in line.text for home in homes) for line in kept if line.text)
        if homes and any(line.text for line in kept) and not named:
            label = f"Your home{'s' if len(homes) > 1 else ''}, {' and '.join(homes)}:"
            mine.lines.insert(0, assistant_mine.Line(label))
        return
    roles = policy.roles_for(user)
    if mine.intent in LEAVES_OUT and (roles.committee_ids or navigation.has_modes(roles.groups)):
        mine.lines.append(assistant_mine.Line(NOT_LISTED))


def _all_words(answer) -> str:
    """Everything of an answer that may go out, before it is cut to length."""
    said = [answer.lead, answer.summary, answer.note]
    said += [given.text for given in answer.given]
    said += [f"{step.title}: {step.text}" for step in answer.steps]
    said += [f"{task}: {who}" for task, who in answer.others]
    said += [source.label for source in answer.sources]
    return "\n".join(part for part in said if part)


def words_for(answer) -> str | None:
    """An answer of the assistant as a text, or None when it has none for the board to
    be spared the question."""
    from community import assistant_mine

    if answer.outcome in ("about_me", "playful"):
        return fit(answer.summary)
    if answer.outcome == "failed":
        return None
    lead = f"{answer.lead} " if answer.lead else ""
    mine = answer.mine
    if mine is not None and mine.intent == "home":
        return own_home.REFUSAL
    if mine is not None and mine.intent == "shared":
        return f"{SHARED_PHONE} {link(reverse('home'))}"
    said, more = _lines(mine)
    if answer.outcome == "answered":
        url = answer.sources[0].url if answer.sources else ""
        if answer.steps and not url:
            url = answer.steps[0].button[1]
        if answer.given:
            return fit(answer.given[0].text, answer.given[0].url)
        steps = answer.steps if answer.in_parts else answer.steps[:1]
        words = " ".join(
            [answer.summary, answer.note]
            + ([] if answer.sources else [f"{step.title}: {step.text}" for step in steps])
            + [f"{task}: {who}." for task, who in answer.others]
        )
        if mine is not None and mine.link:
            url = mine.link[1]
        if answer.sources:
            words += f" (Source: {answer.sources[0].label})"
            if any(source.read_once for source in answer.sources):
                words += " Read from a scan: check the figures on the page itself."
        words = lead + words
        if said and len(words) < MAX_REPLY:
            return _whole_lines(said, url, more=True, before=plain(words))
        return fit(words, url, always=True)
    if mine is not None:
        if said:
            return _whole_lines(said, mine.link[1] if mine.link else "", more=more)
        if mine.link is None and [line.text for line in mine.lines] == [assistant_mine.NO_HOME]:
            return fit(assistant_mine.NO_HOME)
        return _records(mine)
    if answer.board_mode:
        return f"The steps for that are in {answer.board_mode}. Sign in: {link(reverse('home'))}"
    if answer.cant_see:
        return f"I can't find anything about that for you in the portal: {link(reverse('home'))}"
    return None


# --- To the board --------------------------------------------------------------------


def to_board(user, question: str, row: HelperText, *, why: str) -> str:
    """Make the question the person's own request to the board; what to tell them."""
    from community import assistant
    from core import features

    ask = link(reverse("home"))
    if not assistant.can_send_to_board(user) or not features.url_name_enabled("requests"):
        return f"{why}. Please ask the board in the portal: {ask}"
    if row.request_id:  # sent already, before this text's answer was cut off
        return _forwarded(why, row.request_id)
    if rate_limit.over(f"sms-helper-board:{user.pk}", TO_BOARD_PER_DAY, window=86400):
        return (
            f"{why}, and I've passed on several of your questions today. "
            f"Please add this one in the portal: {ask}"
        )
    note = "(Sent by text message to the portal's helper, which had no answer.)"
    try:
        with transaction.atomic():  # cut off in between, no second request is made for it
            made = assistant.send_to_board(
                f"{question[:MAX_QUESTION]}\n\n{note}",
                [],
                lot=assistant.send_lots(user)[0],
                actor=user,
            )
            HelperText.objects.unscoped("sms helper: sent on").filter(pk=row.pk).update(
                request_id=made.pk
            )
    except assistant.AssistantError as exc:
        return f"{why}, and I couldn't pass it on. {plain(str(exc))} {ask}"
    return _forwarded(why, made.pk)


def _forwarded(why: str, request_id: int) -> str:
    url = link(reverse("request_detail", args=[request_id]))
    return f"{why}, so I've forwarded your question to the board. Their reply will be here: {url}"


CALL_911 = "If this is an emergency, call 911 now. "
SHARED_PHONE = (
    "This number belongs to more than one login, so I keep what is about a home out of its texts. "
    "Sign in to see it:"
)
DONT_KNOW = "I don't know the answer to that"
NOT_NOW = "I can't look things up right now"


def reply_to(user, question: str, row: HelperText, number: str) -> str:
    """The helper's answer to one text, without its name. What was said is kept with the
    question, for the board (What people asked)."""
    from community import assistant

    words, kept_id = _answer(user, question, row, number)
    try:
        with transaction.atomic():
            assistant.keep_reply(kept_id, words, actor=user)
    except Exception as exc:  # never costs the person their answer
        logger.warning("sms_helper.reply_not_kept", extra={"exc_type": type(exc).__name__})
    return words


def _answer(user, question: str, row: HelperText, number: str) -> tuple[str, int | None]:
    """(the answer, the question's row in What people asked)."""
    from community import assistant, assistant_mine

    if own_home.names_another(user, question):
        where = link(reverse("home"))
        return f"{own_home.REFUSAL} To tell the board something, sign in: {where}", None
    asked, question = question, own_home.own_question(user, question)
    if len(question) > assistant.MAX_QUESTION:
        return to_board(user, asked, row, why="That's a long one for me"), None
    if assistant.state(user) == "used_up" and not assistant_mine.quick_for(user, question):
        return fit(assistant.used_up_words(user)), None
    try:
        answer = assistant.ask(question, actor=user, by_text=True)
    except assistant.AssistantError as exc:
        if len(question) < 3:
            return str(exc), None
        return to_board(user, asked, row, why=NOT_NOW), exc.kept_id
    except Exception as exc:  # a fault in one answer: a person gets the question instead
        logger.exception("sms_helper.ask_failed", extra={"exc_type": type(exc).__name__})
        return to_board(user, asked, row, why=NOT_NOW), None
    _for_this_person(answer, user, question, number)
    words = words_for(answer)
    if words is None:
        why = NOT_NOW if answer.outcome == "failed" else DONT_KNOW
        words = to_board(user, asked, row, why=why)
    elif own_home.tells_of_another(user, _all_words(answer)) or any(
        own_home.tells_of_another(user, text) for text in answer.rests_on
    ):
        # Whatever it came from: a document, the AI, the board's own answer. A passage that names
        # a home may be a fact about it, also where the AI's words don't repeat the name.
        url = next((quote.url for quote in [*answer.given, *answer.sources]), "")
        if not url and answer.mine is not None and answer.mine.link:
            url = answer.mine.link[1]
        words = (
            f"I can't put that answer in a text. Sign in to see it: {link(url or reverse('home'))}"
        )
    return words, answer.kept_id


# --- Reading and answering -------------------------------------------------------------


def _finish(row: HelperText, state: str, why: str = "") -> None:
    HelperText.objects.unscoped("sms helper: result").filter(pk=row.pk).update(
        state=state, why=why, finished_at=timezone.now()
    )


# Why an answer didn't go out, from the words of ``sms.SendResult.reason``.
_NOT_SENT = {
    "no_answer": HelperTextWhy.NO_ANSWER,
    "unregistered": HelperTextWhy.UNREGISTERED,
    "opted_out": HelperTextWhy.OPTED_OUT,
    "no_test_phone": HelperTextWhy.NO_TEST_PHONE,
}


def _reply(row: HelperText, number: str, words: str, why: str = "") -> None:
    from community.services import stop_sms

    # Marked first: cut off during the send, it may have gone, so it is never sent again.
    HelperText.objects.unscoped("sms helper: replying").filter(pk=row.pk).update(
        state=HelperTextState.REPLYING
    )
    try:
        result = sms.provider().send(number, words)
    except sms.SmsError:
        result = sms.SendResult(ok=False)
    if result.ok:
        _finish(row, HelperTextState.ANSWERED, why)
    else:
        reason = "opted_out" if result.opted_out else result.reason
        _finish(row, HelperTextState.FAILED, _NOT_SENT.get(reason, HelperTextWhy.REFUSED))
    if result.opted_out and stop_sms(number=number):
        _stopped()


def _stopped() -> None:
    from audit.services import record_event

    record_event("sms.opted_out", actor=None, metadata={"by": "text"})


def _stranger(row: HelperText, number: str, *, urgent: bool) -> None:
    """A number no login confirmed: told once a month how to be recognized (once a day when
    it sounds like an emergency, which has its own daily limit for all numbers together)."""
    who = salted_hmac("comms.sms_helper.stranger", number).hexdigest()[:24]
    kind, days = ("-911", 1) if urgent else ("", 30)
    own, shared = f"sms-helper-stranger{kind}:{who}", f"sms-helper-strangers{kind}"
    refused = rate_limit.over(own, 1, window=days * 86400)
    if not refused and rate_limit.over(shared, STRANGERS_PER_DAY, window=86400):
        cache.delete(own)  # it wasn't answered, so its one answer isn't used up
        refused = True
    if refused:
        _finish(row, HelperTextState.IGNORED, HelperTextWhy.UNKNOWN_AGAIN)
        return
    _reply(
        row,
        number,
        (CALL_911 if urgent else "")
        + plain(
            f"{settings.SITE_NAME}: I don't recognize this number, so I can't answer here. If "
            "you live here, sign in and confirm your cell number on My profile, then text me "
            f"again: {link(reverse('home'))} {sms.STOP_NOTE}"
        ),
        why=HelperTextWhy.UNKNOWN,
    )


def _stop_asked(text: sms.Incoming) -> bool:
    """A text that ends the texts: done here at once. True when it was one."""
    from community.services import stop_sms

    word = " ".join(
        re.sub(r"[,.!\"-]", " ", text.body or "").replace("\u2019", "'").lower().split()
    )
    word = word.strip("' ")
    if word not in STOP_WORDS and not STOP_ASKED.fullmatch(word):
        return False
    # A number confirmed again after this text stays.
    if stop_sms(number=text.sender, before=text.at):
        _stopped()
    return True


def _unanswered(text: sms.Incoming, word: str) -> str:
    """Why this text gets no answer at all, or "" when it gets one."""
    from comms import mailhold

    if _stop_asked(text):
        return HelperTextWhy.STOP
    if word in TWILIO_WORDS:
        return HelperTextWhy.KEYWORD
    # Only words of thanks, a thumbs up, or a photo on its own.
    if set(re.findall(r"\w+", word)) <= NO_ANSWER:
        return HelperTextWhy.THANKS
    # A test system answers its test phone only: the live portal may share the number.
    if not sms.answers(text.sender):
        return HelperTextWhy.TEST_PHONE
    # Before the launch only the board and sysadmins get texts, and an answer kept
    # for the launch would arrive weeks late.
    if mailhold.active() and not mailhold.number_allowed(text.sender):
        return HelperTextWhy.BEFORE_LAUNCH
    return ""


def handle(row: HelperText, text: sms.Incoming) -> None:
    words = " ".join((text.body or "").split())
    number = text.sender
    why = _unanswered(text, words.lower().strip(" .!\"'"))
    if why:
        return _finish(row, HelperTextState.IGNORED, why)
    urgent = bool(EMERGENCY.search(words))
    user = person_at(number)
    if user is None:
        return _stranger(row, number, urgent=urgent)
    if rate_limit.over(f"sms-helper:{user.pk}", REPLIES_PER_DAY, window=86400):
        # Also two machines answering each other.
        return _finish(row, HelperTextState.IGNORED, HelperTextWhy.DAY_LIMIT)
    mine = HelperText.objects.for_user(user)
    first = not mine.filter(
        state=HelperTextState.ANSWERED, received_at__gte=timezone.now() - timedelta(days=30)
    ).exists()
    HelperText.objects.unscoped("sms helper: who").filter(pk=row.pk).update(user=user)
    reply = f"{name_for(user)}: {reply_to(user, words, row, number)}"
    if urgent:
        reply = CALL_911 + reply
    if first:
        reply += f" I'm an AI helper and can be wrong. {sms.STOP_NOTE}"
    return _reply(row, number, plain(reply))


def _started() -> datetime.datetime:
    """When the portal first looked: texts from before are nobody's question to the helper."""
    from core.models import Heartbeat

    now = timezone.now()
    # A minute back: someone may text in the seconds before the first look.
    row, made = Heartbeat.objects.get_or_create(
        name=BEAT, defaults={"at": now - timedelta(minutes=1)}
    )
    if made or now.minute == 0:  # hourly too: Twilio may not have answered the first time
        sms.drop_sample_reply()
    return row.at


def _pause(now) -> None:
    """Off, or held after a restore: what comes in meanwhile is never answered later."""
    from core.models import Heartbeat

    Heartbeat.objects.filter(name=BEAT).update(at=now)


def _claim(text: sms.Incoming, now) -> HelperText | None:
    """The row for this text when it is ours to answer: new, or cut off before its answer."""
    rows = HelperText.objects.unscoped("sms helper: claim")
    row, made = rows.get_or_create(
        ref=text.ref, defaults={"received_at": text.at, "started_at": now}
    )
    if made:
        return row
    again = rows.filter(
        pk=row.pk, state=HelperTextState.NEW, started_at__lt=now - STUCK_AFTER, tries__lt=MAX_TRIES
    ).update(started_at=now, tries=row.tries + 1)
    return row if again else None


def poll(now: datetime.datetime | None = None) -> dict:
    """Worker: read the texts sent to the portal's number and answer the new ones."""
    from core import restored
    from core.models import Heartbeat

    now = now or timezone.now()
    if not available() or not sms.can_send():
        _pause(now)
        return {"state": "off"}
    if restored.holding():  # after a restore: what the backup doesn't know was answered
        try:
            for text in sms.read_incoming(max(_started(), now - MAX_AGE)):
                _stop_asked(text)  # nobody waits for the board to end their texts
        finally:
            _pause(now)
        return {"held": True}
    since = max(_started(), now - MAX_AGE)
    counts = {"read": 0, "failed": 0}
    found = sms.read_incoming(since)
    Heartbeat.objects.update_or_create(name=LOOKED, defaults={"at": now})
    for text in sorted(found, key=lambda t: t.at):
        row = _claim(text, now)
        if row is None:
            continue
        counts["read"] += 1
        try:
            handle(row, text)
        except Exception as exc:  # one text never stops the rest; tried again, then given up
            counts["failed"] += 1
            logger.exception("sms_helper.failed", extra={"exc_type": type(exc).__name__})
    talking = HelperText.objects.unscoped("sms helper: talking").filter(
        user__isnull=False, received_at__gte=now - TALKING
    )
    return {**counts, "again": talking.exists()}


def forget(now=None) -> int:
    """Rows go after 90 days; one whose request is still open stays until it is closed, so
    the board's late reply is texted too."""
    from operations.models import OPEN_REQUEST_STATES

    old = (now or timezone.now()) - KEEP
    rows = HelperText.objects.unscoped("sms helper: old").filter(received_at__lt=old)
    return rows.exclude(request__state__in=OPEN_REQUEST_STATES).delete()[0]


# --- Is it ready, and what became of the last texts ------------------------------------

SHOWN = 10
LATE = timedelta(minutes=5)  # it looks every minute


def may_see_status(user) -> bool:
    from core import policy

    return any(
        policy.can(user, p) for p in ("sms.send_urgent", "features.manage", "system.manage_keys")
    )


def missing(request=None) -> list:
    """What has to be set before anybody gets an answer, each with its link."""
    from comms import testmail
    from community import assistant
    from core import features
    from core.needs import Need

    out = [
        Need(f"{features.BY_KEY[key].label} is off. A board member turns it on.", "features")
        for key in (FEATURE, "sms", assistant.FEATURE)
        if not features.enabled(key, request)
    ]
    need = None if sms.can_send() else sms.setup_need()
    if need:
        out.append(need)
    elif testmail.active() and not testmail.any_phone():
        out.append(
            Need(
                "This is a test system, and no tester's phone is set, so no text is answered.",
                "testers",
            )
        )
    elif not sms.can_send():  # the test box without its number
        out.append("This test system has no phone to text.")
    return out


def test_note() -> str:
    """On a test system: whom it answers, for the switch and the status. "" elsewhere."""
    from comms import testmail
    from core import environment

    if not (testmail.active() or environment.is_test()):
        return ""
    return (
        "This is a test system: it answers only the phones on its Testers page, and says "
        "nothing to any other."
    )


def _own_phone(user) -> str:
    """Whether a text from the reader's own phone would be answered here, and why not."""
    from comms import testmail
    from community.services import confirmed_number

    number = confirmed_number(user.pk)
    if not number:
        return (
            "Your own cell number isn't confirmed on this portal's My profile, so a text from "
            "your phone isn't recognized."
        )
    with testmail.caused_by(None):  # as the worker sees it, not as this click
        answered = sms.answers(number)
    if not answered:
        return (
            "Your confirmed number isn't a tester's phone here, so a text from it gets no answer."
        )
    return "Your own number is confirmed, so a text from your phone is answered."


def _became(row: HelperText, now) -> tuple[str, str]:
    """(what became of one text, its tone), never who sent it or what it said."""
    state = HelperTextState
    if row.state == state.ANSWERED:
        if row.request_id:
            return "No answer found: sent to the Inbox, and the sender was told", "success"
        return row.get_why_display() or "Answered", "success"
    if row.state == state.IGNORED:
        return row.get_why_display() or row.get_state_display(), "neutral"
    if row.state == state.FAILED:
        return row.get_why_display() or row.get_state_display(), "danger"
    if now - row.started_at < STUCK_AFTER:
        return "Being answered now", "neutral"
    if row.state == state.REPLYING:
        return "Cut off while the answer went out, so it may not have arrived", "warning"
    if row.tries >= MAX_TRIES:
        return "Something went wrong each time, so it got no answer", "danger"
    return "Cut off before the answer; tried again within minutes", "warning"


def status(user, request=None) -> dict:
    """For the board and sysadmins: is it ready here, and what became of the last texts."""
    from comms import mailhold
    from core import restored
    from core.models import Heartbeat

    now = timezone.now()
    lacking = missing(request)
    beats = dict(Heartbeat.objects.filter(name__in=(BEAT, LOOKED)).values_list("name", "at"))
    since, looked = beats.get(BEAT), beats.get(LOOKED)
    notes = []
    if not lacking:
        if restored.holding():
            notes.append("After a restore no text is answered until the restore is settled.")
        elif since and (looked is None or looked < since) and now - since < LATE:
            looked = None
            notes.append("Just turned on. The first look for texts comes within a minute or two.")
        elif looked is None or now - looked > LATE:
            notes.append(
                "The portal hasn't been able to read the texts lately, so none is answered. "
                "Failed work says more."
            )
        if test_note():
            notes.append(test_note())
        elif mailhold.active():
            notes.append("Until the launch only the board and sysadmins get an answer.")
        notes.append(_own_phone(user))
    rows = HelperText.objects.unscoped("sms helper: status").order_by("-received_at", "-pk")
    return {
        "ready": not lacking,
        "missing": lacking,
        "notes": notes,
        "since": since if not lacking else None,
        "looked": looked if not lacking else None,
        "texts": [(r.received_at, *_became(r, now)) for r in rows[:SHOWN]],
    }


# --- The board's reply -----------------------------------------------------------------


def board_resolved(obj, actor) -> None:
    """Closed without a reply: the same text, unless a reply was announced already."""
    from comms import texts

    if not texts.reply_announced(obj.pk):
        board_replied(obj, None, author_id=actor.pk)


def board_replied(obj, message, *, author_id: int | None = None) -> None:
    """The board answered a question that came by text: a text with the link to its reply
    (never the reply's words, as in the email). A problem here never touches the reply."""
    from comms import texts

    try:
        with transaction.atomic():
            row = (
                HelperText.objects.unscoped("sms helper: asked by text")
                .filter(request_id=obj.pk, user_id=obj.requested_by_id)
                .first()
            )
            author_id = message.author_id if message is not None else author_id
            if row is not None and row.user_id != author_id:
                texts.queue_board_reply(
                    row.user_id,
                    request_id=obj.pk,
                    message_id=message.pk if message else 0,
                )
    except Exception as exc:
        logger.warning("sms_helper.reply_not_texted", extra={"exc_type": type(exc).__name__})


def sent_since(start) -> int:
    return (
        HelperText.objects.unscoped("sms helper: month count")
        .filter(state=HelperTextState.ANSWERED, finished_at__gte=start)
        .count()
    )
