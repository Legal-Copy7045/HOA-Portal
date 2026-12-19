"""Pages of paper amendment ballots (governance/amendment_paper.py).

* The public photo page (``amendment_photo_start`` ... ``_done``): the one
  page the owner approved on 2026-12-18 ("Photo upload by code; voting signs
  in"), built like the vendor form (D79). The QR link's token is swapped for
  a short session bound to that one home's paper ballot and the address bar
  is redirected to a token-free URL. The page takes a photo or PDF of the
  signed ballot and nothing else; it shows the ballot's title and reference,
  never a name, an address or a choice. Unknown, expired and closed links
  get the same answer; opening a link and every post are rate limited per client and per link,
  never cached, sent with a strict Content Security Policy, no script and no
  referrer, and shows nothing of the portal. Voting online is a link to the
  ballot page, which signs in first.
* The teller's pages: each received paper ballot with its files, the check
  form, and adding a ballot that came by mail. Only the ballot's teller.
"""

from __future__ import annotations

import functools
import hashlib
import hmac

from csp.decorators import csp_replace
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from core import policy
from core.net import client_ip
from core.scoping import system_access
from governance import amendment_paper as paper
from governance import amendments
from governance.models_amendment_paper import AmendmentPaperCode, PaperSource
from governance.models_amendments import AmendmentBallot

SESSION_REF = "amendment_photo_ref"
SESSION_LINK = "amendment_photo_link"
SESSION_STARTED = "amendment_photo_started"
SESSION_SECONDS = 30 * 60

PUBLIC_CSP = {
    "default-src": ["'none'"],
    "script-src": ["'none'"],
    "connect-src": ["'none'"],
    "worker-src": ["'none'"],
    "manifest-src": ["'none'"],
    "img-src": ["'self'"],
    "style-src": ["'self'"],
    "font-src": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
    "base-uri": ["'none'"],
    "object-src": ["'none'"],
}
# (per hour) opening a link per client and per link; posts per client and
# per home's ballot.
LIMITS = {"open_ip": 30, "open_token": 10, "post_ip": 60, "post_ref": 20}  # nosec B105
INVALID = "governance/amendment_photo/invalid.html"
# As the vendor form (D79 addendum): the form sends the referrer to this site
# only, so the browser's post carries the site's Origin and passes the CSRF
# check; the link that carries the token keeps no-referrer.
FORM_REFERRER_POLICY = "same-origin"
LINK_REFERRER_POLICY = "no-referrer"


def _public(view, referrer_policy: str = FORM_REFERRER_POLICY):
    def wrapped(request, *args, **kwargs):
        request.vendor_referrer_policy = referrer_policy
        response = view(request, *args, **kwargs)
        response["Referrer-Policy"] = referrer_policy
        response["X-Robots-Tag"] = "noindex, nofollow"
        response["Cache-Control"] = "no-store, private"
        return response

    wrapped.__name__ = view.__name__
    wrapped.__doc__ = view.__doc__
    return csp_replace(PUBLIC_CSP)(never_cache(wrapped))


RATE_LOCK = 7_310_022  # pg_advisory_xact_lock namespace (the vendor form uses 7_310_021)


def _limited(kind: str, key: str) -> bool:
    """Count one hit; True once the hourly limit for ``kind`` is passed.

    As the vendor form (whole-codebase review L-2): each bucket is counted
    under a transaction-scoped advisory lock, because the database cache's
    ``incr`` reads then writes. ``incr`` also stores the count with the cache's
    default timeout (5 minutes), so the hour is set again after it (release
    review EXP-003)."""
    from django.db import connection, transaction

    digest = hmac.new(settings.SECRET_KEY.encode(), (key or "-").encode(), hashlib.sha256)
    bucket = f"amd-rl:{kind}:{digest.hexdigest()[:40]}"
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", [RATE_LOCK, bucket])
        cache.add(bucket, 0, timeout=3600)
        try:
            count = cache.incr(bucket)
        except ValueError:
            cache.set(bucket, 1, timeout=3600)
            count = 1
        cache.touch(bucket, 3600)
    return count > LIMITS[kind]


def _association() -> str:
    from community.models import CommunityProfile

    return CommunityProfile.get().legal_name


def _neutral(request, status=404, **ctx):
    return render(request, INVALID, {"association": _association(), **ctx}, status=status)


def _too_many(request):
    return render(
        request,
        "governance/amendment_photo/limited.html",
        {"association": _association()},
        status=429,
    )


def _forget(request) -> None:
    for key in (SESSION_REF, SESSION_LINK, SESSION_STARTED):
        request.session.pop(key, None)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _session_ref(request) -> AmendmentPaperCode | None:
    """The home's paper ballot this browser's session may send a photo for."""
    if request.user.is_authenticated:
        return None
    ref_id = request.session.get(SESSION_REF)
    token = request.session.get(SESSION_LINK) or ""
    started = request.session.get(SESSION_STARTED) or 0
    if not ref_id or not token:
        return None
    if timezone.now().timestamp() - float(started) > SESSION_SECONDS:
        _forget(request)
        return None
    ref = paper.find_by_token(token)
    if ref is None or ref.pk != ref_id:
        _forget(request)
        return None
    return ref


def _ballot_of(ref: AmendmentPaperCode) -> AmendmentBallot:
    with system_access("amendment photo page"):
        return AmendmentBallot.objects.get(pk=ref.ballot_id)


@functools.partial(_public, referrer_policy=LINK_REFERRER_POLICY)
@require_GET
def photo_start(request, token):
    """Swap the QR link's token for a short session and leave the URL bar."""
    ip = client_ip(request) or "-"
    if _limited("open_ip", ip) or _limited("open_token", _token_hash(token)):
        return _too_many(request)
    ref = paper.find_by_token(token)
    if ref is None:
        return _neutral(request)
    if request.user.is_authenticated:
        # Signed in: voting online is the ballot page (it checks who may vote).
        return redirect("amendment_ballot", pk=ref.ballot_id)
    if not paper.receiving(_ballot_of(ref)):
        return _neutral(request)
    request.session.cycle_key()
    _forget(request)
    request.session[SESSION_REF] = ref.pk
    request.session[SESSION_LINK] = token
    request.session[SESSION_STARTED] = timezone.now().timestamp()
    request.session.set_expiry(SESSION_SECONDS)
    return redirect("amendment_photo")


def _page(request, ref, status=200):
    ballot = _ballot_of(ref)
    return render(
        request,
        "governance/amendment_photo/page.html",
        {
            "association": _association(),
            "ballot": ballot,
            "reference": ref.text,
            "deadline": amendments.closes_at(ballot),
            "max_mb": paper.MAX_FILE_BYTES // (1024 * 1024),
            "vote_online": amendments.page_url(ballot),
        },
        status=status,
    )


@csrf_exempt
@_public
@require_http_methods(["GET", "POST"])
def photo(request):
    """GET: the upload form. POST: one photo or PDF (the size limit applies
    before the body is buffered, then CSRF is checked)."""
    if request.method == "GET":
        ref = _session_ref(request)
        if ref is None or not paper.receiving(_ballot_of(ref)):
            return _neutral(request)
        return _page(request, ref)
    from core.uploads import limit_uploads

    ok = limit_uploads(request, paper.MAX_FILE_BYTES)
    return _photo_post(request, ok)


@csrf_protect
def _photo_post(request, ok):
    ref = _session_ref(request)
    if ref is None:
        return _neutral(request)
    if _limited("post_ip", client_ip(request) or "-") or _limited("post_ref", str(ref.pk)):
        return _too_many(request)
    if not ok or getattr(request, "upload_too_large", False):
        messages.error(
            request, f"Files must be {paper.MAX_FILE_BYTES // (1024 * 1024)} MB or smaller."
        )
        return redirect("amendment_photo")
    try:
        paper.add_photo(ref, request.FILES.get("file"), request=request)
    except paper.PaperBallotError as exc:
        messages.error(request, str(exc))
        return redirect("amendment_photo")
    _forget(request)
    request.session.cycle_key()
    return redirect("amendment_photo_done")


@_public
@require_GET
def photo_done(request):
    return render(request, "governance/amendment_photo/done.html", {"association": _association()})


# --- The teller -------------------------------------------------------------------------------


def _teller_ballot(request, pk) -> AmendmentBallot:
    policy.require(request.user, "vote.view")
    ballot = get_object_or_404(amendments.visible_ballots(request.user), pk=pk)
    if not paper.is_teller(request.user, ballot):
        raise Http404
    from governance import statute_rules

    # A teller who joined the board or became the manager reads nothing more.
    if statute_rules._not_independent(paper._person(request.user)):
        raise Http404
    return ballot


def _scan(ballot, scan_id):
    scan = paper.scan_for(ballot, scan_id)
    if scan is None:
        raise Http404
    return scan


@login_required
@require_http_methods(["GET", "POST"])
def paper_scan(request, pk, scan_id):
    """One received paper ballot: its files and the teller's check."""
    ballot = _teller_ballot(request, pk)
    scan = _scan(ballot, scan_id)
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            if action == "count":
                marks = {
                    a.pk: request.POST.get(f"q{a.pk}", "") for a in amendments.amendments(ballot)
                }
                row = paper.check(
                    scan,
                    actor=request.user,
                    signer_id=request.POST.get("signer"),
                    signer_name=request.POST.get("signer_name", ""),
                    marks=marks,
                    request=request,
                )
                messages.success(request, f"Checked: {row.get_outcome_display()}.")
            elif action == "invalid":
                paper.reject(
                    scan, actor=request.user, note=request.POST.get("note", ""), request=request
                )
                messages.success(request, "Recorded as not valid. Nothing was counted.")
            elif action == "return":
                paper.return_to_inbox(
                    scan, actor=request.user, note=request.POST.get("note", ""), request=request
                )
                messages.success(request, "Sent back to the Inbox. Nothing was counted.")
            else:
                raise Http404
        except paper.PaperBallotError as exc:
            messages.error(request, str(exc))
            return redirect("amendment_paper_scan", pk=ballot.pk, scan_id=scan.pk)
        return redirect(amendments.page_url(ballot) + "#paper")
    checked = next((s.check_record for s in paper.scans(ballot) if s.pk == scan.pk), None)
    files = paper.files(scan)
    return render(
        request,
        "governance/amendment_paper_scan.html",
        {
            "ballot": ballot,
            "scan": scan,
            "checked": checked,
            "files": files,
            "owners": paper.owners_at(scan),
            "amendments": amendments.amendments(ballot),
            "late": scan.received_at >= (amendments.closes_at(ballot) or scan.received_at),
            "emailed": scan.source == PaperSource.EMAIL,
        },
    )


@login_required
@require_GET
def paper_file(request, pk, scan_id, file_id):
    """A received paper ballot's file, for the teller only (streamed after
    the check, never cached)."""
    from documents.attachments import serve

    ballot = _teller_ballot(request, pk)
    scan = _scan(ballot, scan_id)
    with system_access("amendment paper file"):
        return serve(request, scan, file_id, inline=request.GET.get("view") == "inline")


@csrf_exempt
@login_required
@require_POST
def paper_mailed(request, pk):
    """The teller adds a paper ballot that came by mail (its scan and the
    reference printed on it)."""
    from core.uploads import limit_uploads

    ok = limit_uploads(request, paper.MAX_FILE_BYTES)
    return _paper_mailed(request, pk, ok)


@csrf_protect
def _paper_mailed(request, pk, ok):
    ballot = _teller_ballot(request, pk)
    if not ok or getattr(request, "upload_too_large", False):
        messages.error(
            request, f"Files must be {paper.MAX_FILE_BYTES // (1024 * 1024)} MB or smaller."
        )
        return redirect(amendments.page_url(ballot) + "#paper")
    arrived = None
    if raw := request.POST.get("arrived", "").strip():
        from django.utils.dateparse import parse_datetime

        try:
            parsed = parse_datetime(raw)
        except ValueError:
            parsed = None
        if parsed is None:
            messages.error(request, "Enter the day and time the ballot arrived, or leave it empty.")
            return redirect(amendments.page_url(ballot) + "#paper")
        arrived = timezone.make_aware(parsed) if timezone.is_naive(parsed) else parsed
    try:
        scan = paper.add_mailed(
            ballot,
            reference=request.POST.get("reference", ""),
            uploaded=request.FILES.get("file"),
            actor=request.user,
            request=request,
            arrived=arrived,
        )
    except paper.PaperBallotError as exc:
        messages.error(request, str(exc))
        return redirect(amendments.page_url(ballot) + "#paper")
    messages.success(request, "Paper ballot added. Check it now.")
    return redirect("amendment_paper_scan", pk=ballot.pk, scan_id=scan.pk)
