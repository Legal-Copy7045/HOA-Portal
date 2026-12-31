"""Text the portal's number and the helper answers (D-SMS-HELPER, owner 2026-12-31).

A person with a confirmed cell number texts the number the portal's texts come from. Their
own helper (``community.helpers``) answers by text through ``community.assistant.ask``, so
what it may read and each person's limits are the same as in the portal. What it can't answer
becomes the person's own request to the board, which waits in the Inbox.

* **Pull only**: the worker asks Twilio for new texts every minute (``poll``), and every few
  seconds while someone is texting. No webhook and no page without a sign-in.
* **Nothing of the person's records goes in a text**: a question about their account, home or
  requests is answered with a link to sign in. A text's sender can be faked, but the answer
  only ever goes to the number on file.
* **Kept**: that a text came in, from which login and what became of it (``HelperText``).
  Never the number or the words.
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

from comms import sms
from comms.models import HelperText, HelperTextState
from core import rate_limit

logger = logging.getLogger(__name__)

FEATURE = "sms_helper"
BEAT = "sms_helper_since"  # core.Heartbeat: when the portal first looked
MAX_AGE = timedelta(hours=12)  # an older text is not answered out of the blue
STUCK_AFTER = timedelta(minutes=5)
TALKING = timedelta(minutes=5)  # look again within seconds this long after a text
AGAIN_SECONDS = 8
KEEP = timedelta(days=90)
MAX_REPLY = 480  # about three texts
MAX_QUESTION = 1600  # the longest text a phone sends
REPLIES_PER_DAY = 40
TO_BOARD_PER_DAY = 5
STRANGERS_PER_DAY = 20  # numbers the portal doesn't know, all together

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
# The community's own news, the same for every owner. Every other kind of record is the
# person's own (or the board's) and stays behind sign-in.
PUBLIC_INTENTS = frozenset({"next_meeting", "events", "announcements"})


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


def _records(url: str = "") -> str:
    return (
        f"I keep personal details out of texts. Sign in to see that: {link(url or reverse('home'))}"
    )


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
    # What every owner sees. For someone on the board or a committee, home or not, the answer
    # can hold items only they may see (``mine.board``): never in a text.
    news = mine is not None and mine.intent in PUBLIC_INTENTS and not mine.board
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
        if mine is not None and not news:
            url = mine.link[1] if mine.link else url
        if answer.sources:
            words += f" (Source: {answer.sources[0].label})"
            if any(source.read_once for source in answer.sources):
                words += " Read from a scan: check the figures on the page itself."
        if news:
            words += " " + "; ".join(line.text for line in mine.lines)
        return fit(lead + words, url, always=True)
    if mine is not None:
        url = mine.link[1] if mine.link else ""
        if news:
            return fit("; ".join(line.text for line in mine.lines), url, always=True)
        if mine.link is None and [line.text for line in mine.lines] == [assistant_mine.NO_HOME]:
            return fit(assistant_mine.NO_HOME)
        return _records(url)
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
DONT_KNOW = "I don't know the answer to that"
NOT_NOW = "I can't look things up right now"


def reply_to(user, question: str, row: HelperText) -> str:
    """The helper's answer to one text, without its name."""
    from community import assistant

    if len(question) > assistant.MAX_QUESTION:
        return to_board(user, question, row, why="That's a long one for me")
    if assistant.state(user) == "used_up" and not assistant.assistant_mine.quick_for(
        user, question
    ):
        return fit(assistant.used_up_words(user))
    try:
        answer = assistant.ask(question, actor=user)
    except assistant.AssistantError as exc:
        if len(question) < 3:
            return str(exc)
        return to_board(user, question, row, why=NOT_NOW)
    except Exception as exc:  # a fault in one answer: a person gets the question instead
        logger.exception("sms_helper.ask_failed", extra={"exc_type": type(exc).__name__})
        return to_board(user, question, row, why=NOT_NOW)
    words = words_for(answer)
    if words is not None:
        return words
    why = NOT_NOW if answer.outcome == "failed" else DONT_KNOW
    return to_board(user, question, row, why=why)


# --- Reading and answering -------------------------------------------------------------


def _finish(row: HelperText, state: str) -> None:
    HelperText.objects.unscoped("sms helper: result").filter(pk=row.pk).update(
        state=state, finished_at=timezone.now()
    )


def _reply(row: HelperText, number: str, words: str) -> None:
    from community.services import stop_sms

    # Marked first: cut off during the send, it may have gone, so it is never sent again.
    HelperText.objects.unscoped("sms helper: replying").filter(pk=row.pk).update(
        state=HelperTextState.REPLYING
    )
    try:
        result = sms.provider().send(number, words)
    except sms.SmsError:
        result = sms.SendResult(ok=False)
    _finish(row, HelperTextState.ANSWERED if result.ok else HelperTextState.FAILED)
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
        _finish(row, HelperTextState.IGNORED)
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


def handle(row: HelperText, text: sms.Incoming) -> None:
    from comms import mailhold

    words = " ".join((text.body or "").split())
    word = words.lower().strip(" .!\"'")
    number = text.sender
    if _stop_asked(text):
        return _finish(row, HelperTextState.IGNORED)
    if (
        word in TWILIO_WORDS
        # Only words of thanks, a thumbs up, or a photo on its own.
        or set(re.findall(r"\w+", word)) <= NO_ANSWER
        # A test system answers its test phone only: the live portal may share the number.
        or not sms.answers(number)
        # Before the launch only the board and sysadmins get texts, and an answer kept
        # for the launch would arrive weeks late.
        or (mailhold.active() and not mailhold.number_allowed(number))
    ):
        return _finish(row, HelperTextState.IGNORED)
    urgent = bool(EMERGENCY.search(words))
    user = person_at(number)
    if user is None:
        return _stranger(row, number, urgent=urgent)
    if rate_limit.over(f"sms-helper:{user.pk}", REPLIES_PER_DAY, window=86400):
        return _finish(row, HelperTextState.IGNORED)  # also two machines answering each other
    mine = HelperText.objects.for_user(user)
    first = not mine.filter(
        state=HelperTextState.ANSWERED, received_at__gte=timezone.now() - timedelta(days=30)
    ).exists()
    HelperText.objects.unscoped("sms helper: who").filter(pk=row.pk).update(user=user)
    reply = f"{name_for(user)}: {reply_to(user, words, row)}"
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
        pk=row.pk, state=HelperTextState.NEW, started_at__lt=now - STUCK_AFTER, tries__lt=3
    ).update(started_at=now, tries=row.tries + 1)
    return row if again else None


def poll(now: datetime.datetime | None = None) -> dict:
    """Worker: read the texts sent to the portal's number and answer the new ones."""
    from core import restored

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
    for text in sorted(sms.read_incoming(since), key=lambda t: t.at):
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
