from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET

from community import branding
from community.models import BrandLogo, LoginBackground
from core import policy


@login_required
def branding_settings(request):
    policy.require(request.user, "branding.manage")
    if request.method == "POST":
        variant = request.POST.get("variant") or "desktop"
        try:
            if request.POST.get("action") == "logo_default":
                branding.clear_logo(actor=request.user, request=request)
                messages.success(request, "The default logo is used again.")
            elif request.POST.get("action") == "logo_upload":
                if "logo" not in request.FILES:
                    raise branding.BrandingError("Choose a logo to upload.")
                branding.set_logo(
                    request.FILES["logo"],
                    raster=request.FILES.get("logo_png"),
                    includes_name=request.POST.get("includes_name") == "on",
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "New logo saved.")
            elif request.POST.get("action") == "remove":
                branding.clear_login_background(
                    variant=variant, actor=request.user, request=request
                )
                messages.success(request, "Picture removed from the sign-in page.")
            elif "image" in request.FILES:
                branding.set_login_background(
                    request.FILES["image"], variant=variant, actor=request.user, request=request
                )
                messages.success(request, "New sign-in background saved.")
            else:
                messages.error(request, "Choose a picture to upload.")
        except branding.BrandingError as exc:
            messages.error(request, str(exc))
        return redirect("branding_settings")
    current = branding.current_backgrounds()
    slots = [
        {
            "variant": "desktop",
            "title": "Desktop and tablet",
            "image": current["desktop"],
            "hint": "Landscape, at least 1920 by 1080.",
        },
        {
            "variant": "phone",
            "title": "Phone",
            "image": current["phone"],
            "hint": "Portrait, at least 1080 by 1920. Without one, phones use the desktop picture.",
        },
    ]
    return render(
        request,
        "community/branding.html",
        {
            "slots": slots,
            "history": LoginBackground.objects.select_related("uploaded_by")[:12],
            "logo": branding.logo("lockup"),
            "mark": branding.logo("mark"),
            "logo_row": branding.current_logo(),
            "logo_history": BrandLogo.objects.select_related("uploaded_by")[:12],
            "max_logo_mb": branding.MAX_LOGO_BYTES // (1024 * 1024),
            "max_svg_kb": branding.MAX_SVG_BYTES // 1024,
            "max_mb": branding.MAX_UPLOAD_BYTES // (1024 * 1024),
        },
    )


# Each upload gets a new address and a picture's bytes never change, so the
# browser may keep them for a year without asking again (0.92.0). A shared
# cache (the tunnel's edge) keeps them a day only, so a picture the board
# removes stops being served there within a day (0.92.0 review).
IMMUTABLE = "public, max-age=31536000, s-maxage=86400, immutable"


def _current_background(pk):
    """The picture in use with this id (desktop or phone), else 404: only
    the current picture is served."""
    current = next(
        (img for img in branding.current_backgrounds().values() if img and img.pk == pk), None
    )
    if current is None:
        raise Http404
    return current


def _picture_response(request, opener, content_type, etag):
    if etag in [t.strip() for t in request.headers.get("If-None-Match", "").split(",")]:
        response = HttpResponse(status=304)
    else:
        response = FileResponse(opener(), content_type=content_type)
    response["ETag"] = etag
    response["Cache-Control"] = IMMUTABLE
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


@require_GET
def login_background_image(request, pk):
    """Public on purpose: the sign-in page is seen before anyone signs in.
    Only the current picture is served; it holds no personal data."""
    current = _current_background(pk)
    return _picture_response(
        request, lambda: current.file.open("rb"), current.content_type, f'"lb-{current.pk}"'
    )


@require_GET
def login_background_rendition(request, pk, width, fmt):
    """One smaller AVIF or WebP copy of the current picture (public, like the
    picture). A copy the file store has lost sends the browser to the JPEG,
    which every browser draws, so the sign-in page never shows a gap."""
    current = _current_background(pk)
    found = branding.rendition_file(current, fmt, width)
    if found is None:
        if fmt in branding.RENDITION_FORMATS and width in (current.renditions or []):
            return redirect("login_background_image", pk=current.pk)
        raise Http404
    fh, content_type = found
    response = _picture_response(
        request, lambda: fh, content_type, f'"lb-{current.pk}-{width}-{fmt}"'
    )
    if response.status_code == 304:
        fh.close()
    return response


def _public_image(request, picture) -> HttpResponse:
    """Serve a remembered picture (``branding.rendered``) with its ETag; a
    matching If-None-Match gets 304 and no body."""
    if picture is None:
        raise Http404
    body, content_type, etag = picture
    if etag in [t.strip() for t in request.headers.get("If-None-Match", "").split(",")]:
        response = HttpResponse(status=304)
    else:
        response = HttpResponse(body, content_type=content_type)
    response["ETag"] = etag
    response["Cache-Control"] = "public, max-age=86400"
    response["X-Content-Type-Options"] = "nosniff"
    # An SVG opened on its own address can run nothing: no scripts, no fetches.
    response["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
    return response


@require_GET
def branding_logo(request):
    """The logo in use (uploaded or the default), public on purpose: the
    sign-in page, the favicon and emails show it. ``?png=1`` gives the PNG
    version (404 when an SVG logo came without one). It holds no personal
    data and only the current logo is served."""
    return _public_image(request, branding.rendered("png" if request.GET.get("png") else "logo"))


@require_GET
def branding_icon(request, size):
    """A square PNG of the logo for the favicon, app icons and the manifest."""
    if size not in branding.ICON_SIZES:
        raise Http404
    return _public_image(request, branding.rendered(f"icon-{size}"))
