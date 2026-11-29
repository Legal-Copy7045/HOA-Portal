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


@require_GET
def login_background_image(request, pk):
    """Public on purpose: the sign-in page is seen before anyone signs in.
    Only the current picture is served; it holds no personal data."""
    current = next(
        (img for img in branding.current_backgrounds().values() if img and img.pk == pk), None
    )
    if current is None:
        raise Http404
    response = FileResponse(current.file.open("rb"), content_type=current.content_type)
    response["Cache-Control"] = "public, max-age=86400"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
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
