"""The public Verify page (D-VERIFY-PUBLIC): no sign-in, built as tightly as
the pay-code pages: the Electronic signatures switch (404 while off), a
per-client limit on every check, a file read into memory only, neutral
answers, no portal navigation."""

from __future__ import annotations

from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from documents import esign
from documents import public_verify as pv

PAGE = "documents/esign/public_verify.html"


def _limited(request) -> bool:
    from accounts.views import _limited as limited

    return limited("verify_ip", request)


@never_cache
@csrf_exempt  # checked inside, once the upload limits are set (core.uploads.limit_uploads)
@require_http_methods(["GET", "POST"])
def public_verify(request):
    """Upload a signed PDF or type the code from its footer."""
    if request.method == "POST":
        # The per-client limit and the size limit come before the body is
        # read: a client over either never has a file received, and a file
        # that is read stays in memory (never a temporary file on disk).
        from core.uploads import limit_uploads

        if _limited(request):
            return render(request, PAGE, {"limited": True}, status=429)
        if not limit_uploads(request, esign.VERIFY_MAX_BYTES):
            # Answered before anything reads the body (no CSRF read, no file).
            return _page(request, error="That file is too large to be a signed document from here.")
        return _post(request, True)
    return _page(request)


@never_cache
@csrf_exempt  # checked inside, as public_verify
@require_POST
def public_certificate(request):
    """The certificate of a genuine signing, for its code (D-ONE-SHEET). A
    POST, so the code is never in an address or a log; the same per-client
    limit, before the body is read, and the same "no match" as the page."""
    from core.uploads import limit_uploads

    if _limited(request):
        return render(request, PAGE, {"limited": True}, status=429)
    if not limit_uploads(request, 0):  # a code only, never a file
        return _page(request, error="Type the code from the foot of the page.")
    return _certificate(request)


@csrf_protect
def _certificate(request):
    code = request.POST.get("code", "")[:20]
    made = pv.certificate(code, request=request)
    if made is None:
        return _page(request, answer=pv.Answer(False, "code"), code=pv.normalize(code)[:20])
    data, ref = made
    response = HttpResponse(data, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="certificate-{ref}.pdf"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@csrf_protect
def _post(request, ok: bool):
    answer = None
    error = ""
    code = ""
    if not ok or getattr(request, "upload_too_large", False):
        error = "That file is too large to be a signed document from here."
    else:
        upload = request.FILES.get("copy")
        code = pv.normalize(request.POST.get("code", ""))[:20]
        if upload is not None:
            data = upload.read(esign.VERIFY_MAX_BYTES + 1)
            answer = pv.check_file(data, code=code, request=request)
        elif code:
            answer = pv.check_code(code, request=request)
        else:
            error = "Type the code from the foot of the page, or choose the PDF."
    return _page(request, answer=answer, error=error, code=code)


def _page(request, *, answer=None, error="", code=""):
    return render(
        request,
        PAGE,
        {
            "answer": answer,
            "error": error,
            "code": code,
            "max_mb": esign.VERIFY_MAX_BYTES // (1024 * 1024),
        },
    )
