"""The daily check-in with the provider's control portal (D-CONTROL-CHECKIN, owner 2027-01-01:
"connect oak creek to it").

Once a day the background worker tells the control portal which version runs here, how many homes
the community has and how much was used in the month: counts only, never a name, an address, a
balance or a word anyone wrote. Off until a sysadmin saves the control portal's address and this
community's key on Keys and connections.

**One way.** The answer's status code is all that is looked at; its body is never read. So nothing
the control portal says can change, limit or switch off anything here, and when it is down the
portal carries on as before: a check-in that fails is recorded and tried again the next day.

The months are UTC months, as the control portal counts them. A count the portal doesn't keep
(texts) is sent as unknown, never as zero.
"""

from __future__ import annotations

import datetime
import http.client
import json
import logging
import re
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from django.conf import settings
from django.db.models import Count, Sum
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from core.scoping import system_access

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 10  # for each wait
TOTAL_SECONDS = 30  # for the whole call, however slowly the other side answers
OK, FAILED = "control_checkin", "control_checkin_failed"
PATH = "/v1/usage"
KEY_RE = re.compile(r"\Ahoac_[A-Za-z0-9_-]{43}\Z")
# Last month is sent again in the first days of the next one, until everything in it is in.
SETTLE_DAYS = 3
LATE = datetime.timedelta(hours=49)  # two daily runs missed


def address_problem(url: str) -> str:
    """Why ``url`` is not a control portal's address ('' when it is)."""
    from core.heartbeat_ping import url_problem

    problem = url_problem(url)
    if problem:
        return problem
    parts = urlsplit(url)
    if parts.path not in ("", "/") or "?" in url or "#" in url:
        return "must end after the name, with nothing behind it"
    return ""


def _month(day: datetime.date) -> tuple[datetime.datetime, datetime.datetime]:
    """The UTC month ``day`` is in: its first moment and the next month's."""
    start = datetime.datetime(day.year, day.month, 1, tzinfo=datetime.UTC)
    return start, (start + datetime.timedelta(days=32)).replace(day=1)


def counts(start, end) -> dict[str, int | None]:
    """What was used from ``start`` up to ``end``, as numbers. None: not known here."""
    from comms.models import ProviderMailing, ProviderPieceEvent, ProviderSettlement
    from comms.print_mail import CANCELED
    from community.models import AssistantQuestion, AssistantTally
    from documents.models import BoardLetterEvent, BoardLetterEventKind
    from payments.models import Method, StripePayment

    with system_access("control portal check-in: counts only"):
        pieces = ProviderMailing.objects.filter(
            live=True, sent_at__gte=start, sent_at__lt=end
        ).aggregate(n=Sum("pieces_count"))["n"]
        # Taken by the service and canceled by it later: nobody gets it.
        canceled = ProviderPieceEvent.objects.filter(
            field=ProviderPieceEvent.ERROR,
            value=CANCELED,
            piece__provider_mailing__live=True,
            piece__provider_mailing__sent_at__gte=start,
            piece__provider_mailing__sent_at__lt=end,
        ).count()
        # DocuPost says only at the end how many pieces were mailed outside its Sandbox Mode.
        settled = ProviderSettlement.objects.filter(
            settled_at__gte=start, settled_at__lt=end
        ).aggregate(n=Sum("live_pieces"))["n"]
        # A certified board letter is two pieces: the certified one and its First-Class copy.
        orders = BoardLetterEvent.objects.filter(
            kind=BoardLetterEventKind.MAILED_SERVICE, live=True, at__gte=start, at__lt=end
        ).values_list("provider_orders", flat=True)
        letters = sum(max(1, len(ids.split())) for ids in orders)
        paid = dict(
            StripePayment.objects.filter(livemode=True, recorded_at__gte=start, recorded_at__lt=end)
            .order_by()
            .values_list("method")
            .annotate(n=Count("pk"))
        )
        # Questions answered, not calls to the AI: one question can take two calls. Kept by
        # the community's own day.
        answers = AssistantTally.objects.filter(
            dimension="outcome",
            value__in=(
                AssistantQuestion.Outcome.ANSWERED,
                AssistantQuestion.Outcome.MINE,  # from the person's own records
            ),
            day__gte=start.date(),
            day__lt=end.date(),
        ).aggregate(n=Sum("count"))["n"]
    bank = paid.pop(Method.BANK, 0)
    return {
        "letters": max(0, (pieces or 0) - canceled) + (settled or 0) + letters,
        # Twilio sends them and the portal keeps no list of every text it sent.
        "texts": None,
        "ai_answers": answers or 0,
        "bank_payments": bank,
        "card_payments": sum(paid.values()),
    }


def report(day: datetime.date) -> dict:
    """Everything one check-in says, for the UTC month ``day`` is in."""
    from community.models import Lot

    start, end = _month(day)
    with system_access("control portal check-in: number of homes"):
        homes = Lot.objects.count()
    return {
        "month": f"{start:%Y-%m}",
        "version": settings.APP_RELEASE,
        "homes": homes,
        "counts": counts(start, end),
    }


@sensitive_variables("key", "request")
def send(body: dict) -> tuple[bool, str]:
    """Post one report. (accepted, words): the words never hold the address or the key."""
    from core import credentials
    from core.credential_checks import public_addresses
    from core.heartbeat_ping import _NoRedirect, _pinned_https
    from core.outbound import http_request

    url = str(credentials.get("CONTROL_PORTAL_URL") or "").strip()
    key = str(credentials.get("CONTROL_PORTAL_KEY") or "").strip()
    if not (url and key):
        return False, "No address and key entered."
    if address_problem(url) or not KEY_RE.match(key):
        return False, "The address or the key is not well formed."
    addresses = public_addresses(urlsplit(url).hostname.lower())
    if not addresses:
        return False, "The address does not lead to a public server."
    request = http_request(
        url.rstrip("/") + PATH,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    # No proxy and no redirect: the key goes to the checked address and nowhere else.
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect, _pinned_https(addresses, total=TOTAL_SECONDS)
    )
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:  # nosec B310
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        return False, f"No answer ({type(exc).__name__})."
    if 200 <= status < 300:
        return True, "The control portal took the report."
    if status in (401, 403):
        return False, "The control portal refused the key."
    if status in (301, 302, 303, 307, 308):
        return False, "The address answers with a sign-in page or leads elsewhere."
    return False, f"The control portal answered {status}."


def _changed_at():
    """When the address or the key was last saved or removed here, or None."""
    from core.models import CredentialChange

    return (
        CredentialChange.objects.filter(service="control_portal")
        .order_by("-requested_at")
        .values_list("requested_at", flat=True)
        .first()
    )


def check_in(now=None) -> str:
    """The daily check-in: "off", "sent" or "failed". Never raises."""
    from core import credentials
    from core.models import Heartbeat

    now = now or timezone.now()
    try:
        if not (
            credentials.is_set("CONTROL_PORTAL_URL") and credentials.is_set("CONTROL_PORTAL_KEY")
        ):
            return "off"
        today = now.astimezone(datetime.UTC).date()
        days = [today]
        # The last month again in the first days, and after them until it got through.
        settled = datetime.datetime(today.year, today.month, SETTLE_DAYS, tzinfo=datetime.UTC)
        last_ok = Heartbeat.objects.filter(name=OK).values_list("at", flat=True).first()
        connected = _changed_at()
        # Nothing got through yet: last month too, if the entries were in use in it.
        waiting = last_ok < settled if last_ok else connected and connected < _month(today)[0]
        if today.day <= SETTLE_DAYS or waiting:
            days.insert(0, today.replace(day=1) - datetime.timedelta(days=1))
        # Every month is tried, also after one was refused.
        sent = [send(report(day))[0] for day in days]
        ok = all(sent)
    except Exception as exc:  # nothing here may trouble the portal
        logger.warning("control_checkin.error", extra={"exc_type": type(exc).__name__})
        ok = False
    Heartbeat.objects.update_or_create(name=OK if ok else FAILED, defaults={"at": now})
    return "sent" if ok else "failed"


def status(now=None) -> dict:
    """What Keys and connections shows: set or not, and when it last worked and failed."""
    from core import credentials
    from core.models import Heartbeat

    # What an earlier address or key did says nothing about the entries in use now.
    changed = _changed_at()
    beats = Heartbeat.objects.filter(name__in=(OK, FAILED))
    rows = {h.name: h.at for h in beats if not changed or h.at >= changed}
    last_ok, last_failed = rows.get(OK), rows.get(FAILED)
    since = last_ok or changed  # saved entries that never sent anything are late too
    failing = bool(last_failed and (not last_ok or last_failed > last_ok))
    return {
        "configured": credentials.is_set("CONTROL_PORTAL_URL")
        and credentials.is_set("CONTROL_PORTAL_KEY"),
        "last_ok": last_ok,
        "last_failed": last_failed,
        "failing": failing,
        "late": bool(since and not failing and (now or timezone.now()) - since > LATE),
    }
