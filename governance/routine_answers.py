"""Owners' routine requests answered at once (D-ROUTINE-ANSWERS, owner 2026-12-24). Off
until the board turns it on (``operations.standing``).

* A records request is acknowledged the moment it arrives, and the owner is shown the
  documents about it that they may already open (``offered``). The request stays open: a
  person still provides the rest, or says why not, by the date the law gives.
* An owner's request (Help and requests) gets an email that it arrived, with such
  documents for a general question. Its response time keeps running until a person answers.

Only documents for all owners are offered, through the owner's own access to the library.
A record they can't open is never named here.
"""

from __future__ import annotations

import re

from django.conf import settings
from django.db import transaction
from django.urls import reverse

from core.policy import SYSTEM
from core.scoping import system_access
from core.workflow import WorkflowError
from operations import standing, standing_acts
from operations.standing_specs import ANSWERS

MOST = 5  # documents offered
_WORD = re.compile(r"[a-z]{4,}|(?:19|20)\d\d")
# Words that say nothing about which record is meant.
_COMMON = frozenset(
    """
    about access account address after also another answer association available been before
    board both check community copies copy could date days does document documents down each
    every file files find from give going hello help home homeowner homeowners homes house
    information inspect inspection just know like last latest letter list look looking lot
    made make many meet meeting month more most much name need neighbor neighborhood next note
    office only open other over owner owners page past people please portal property provide
    question questions reading record records regarding relating request requesting review
    send share should show since some street sure thank thanks that their them there these
    they this those time under until view want week well were what when where which will with
    within would year years your
    """.split()  # noqa: SIM905  one readable block
)


def _stem(word: str) -> str:
    return word[:-3] + "y" if word.endswith("ies") else word.removesuffix("s")


def _words(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall((text or "").casefold()) if w not in _COMMON}


def _about(text: str, documents) -> list:
    """The documents whose title, folder or category best fits the words of ``text``: at
    least one word besides a year, and only those with the most."""
    asked = _words(text)
    if not any(w.isalpha() for w in asked):
        return []
    scored = []
    for doc in documents:
        named = _words(f"{doc.title} {doc.get_category_display()}")
        found = asked & named
        if any(w.isalpha() for w in found):
            scored.append((len(found), doc.created_at, doc.pk, doc))
    best = max((s[0] for s in scored), default=0)
    scored = [s for s in scored if s[0] == best]
    return [s[-1] for s in sorted(scored, key=lambda s: s[1:3], reverse=True)[:MOST]]


def _open_to_owners(rows):
    from documents.models import Visibility

    return rows.filter(
        visibility=Visibility.OWNERS, archived=False, current_version__isnull=False
    ).select_related("folder")


def offer_lines(documents) -> str:
    base = settings.PORTAL_BASE_URL
    return "You may be looking for one of these. Sign in to open them:\n" + "\n".join(
        f"- {d.title}: {base}{reverse('document_detail', args=[d.pk])}" for d in documents
    )


# --- Records requests ---------------------------------------------------------------------


def acknowledge(obj) -> bool:
    """Acknowledge a records request that just came in, with what the owner may open
    already. Whether it was; False leaves it to a person as before."""
    from governance import services

    st = standing.in_force(ANSWERS)
    if st is None:
        return False
    found = []
    if services._requester_user(obj) is not None:  # a document opens only after signing in
        with system_access("records request: documents to offer"):
            found = _about(
                obj.description, _open_to_owners(services.documents_requester_may_open(obj))
            )
    try:
        with transaction.atomic():
            if not standing_acts.record(st, f"records:{obj.pk}", documents=[d.pk for d in found]):
                return False
            services.take_records_step(obj, "acknowledge", actor=SYSTEM)
    except WorkflowError:
        return False
    obj.refresh_from_db()
    return True


def offered(obj) -> list:
    """For the request's page: the documents the portal offered that the owner can still open."""
    from governance import services

    act = standing_acts.latest(ANSWERS, f"records:{obj.pk}")
    if act is None or act.key != f"records:{obj.pk}" or not act.detail.get("documents"):
        return []
    with system_access("records request: documents offered"):
        rows = _open_to_owners(services.documents_requester_may_open(obj))
        return list(rows.filter(pk__in=act.detail["documents"]))


# --- Help and requests --------------------------------------------------------------------


def received(req) -> bool:
    """Tell the owner that a request arrived. It stays Submitted, so its response time and
    the board's My items don't change. Whether they were told."""
    from comms.notify import send_now
    from core.dates import short_date
    from core.site_name import short_name
    from documents.models import Document
    from operations.models import RequestType

    st = standing.in_force(ANSWERS)
    user = req.requested_by
    if st is None or not user.is_active or not user.email:
        return False
    found = []
    if req.request_type == RequestType.GENERAL:
        found = _about(
            f"{req.subject} {req.description}", _open_to_owners(Document.objects.for_user(user))
        )
    with transaction.atomic():
        if not standing_acts.record(st, f"request:{req.pk}", documents=[d.pk for d in found]):
            return False
        link = f"{settings.PORTAL_BASE_URL}{reverse('request_detail', args=[req.pk])}"
        lines = [
            f"Your request #{req.pk} arrived. A person will answer it"
            + (f" by {short_date(req.respond_by)}." if req.respond_by else "."),
            offer_lines(found) if found else "",
            f"Your request:\n{link}",
            f"-- \n{settings.SITE_NAME}",
        ]
        send_now(
            [user.email],
            subject=f"[{short_name()}] Request #{req.pk} received",
            body="\n\n".join(x for x in lines if x),
        )
    return True


# --- What people see ----------------------------------------------------------------------


def recent() -> list[tuple]:
    out = []
    for a in standing_acts.rows(ANSWERS):
        what, number = a.key.split(":")
        count = len(a.detail.get("documents", []))
        more = f", with {count} document{'' if count == 1 else 's'}" if count else ""
        records = what == "records"
        out.append(
            (
                a.at,
                f"Acknowledged {'records request' if records else 'request'} #{number}{more}",
                reverse("records_request_detail" if records else "request_detail", args=[number]),
            )
        )
    return out
