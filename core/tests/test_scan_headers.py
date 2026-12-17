"""Weekly scan 2026-12-17 (D-SCAN-HEADERS): static files and pages are for
this site only (no "Access-Control-Allow-Origin: *"), with
Cross-Origin-Resource-Policy, and pages carry an embedder policy unless they
loaded the board's optional Clarity script."""

from pathlib import Path
from wsgiref.headers import Headers

from django.http import HttpResponse
from django.test import RequestFactory

from core.middleware import RequestIDMiddleware
from core.static_headers import add_headers


def test_static_files_lose_the_any_site_header_and_say_same_origin():
    headers = Headers([("Access-Control-Allow-Origin", "*"), ("Content-Type", "text/css")])
    add_headers(headers, "/app/static/css/site.css", "/static/css/site.css")
    assert headers.get("Access-Control-Allow-Origin") is None
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"
    assert headers["Content-Type"] == "text/css"


def test_whitenoise_uses_the_function():
    from django.conf import settings

    assert settings.WHITENOISE_ADD_HEADERS_FUNCTION is add_headers


def test_a_served_static_file_has_no_any_site_header():
    from whitenoise.middleware import WhiteNoiseMiddleware

    wn = WhiteNoiseMiddleware(lambda request: HttpResponse("page"))
    wn.add_files(str(Path(__file__).resolve().parents[2] / "static"), prefix="probe/")
    response = wn(RequestFactory().get("/probe/css/site.css"))
    assert response.status_code == 200
    assert "Access-Control-Allow-Origin" not in response
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"


def test_pages_carry_resource_and_embedder_policies(client):
    response = client.get("/healthz")
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"
    assert response["Cross-Origin-Embedder-Policy"] == "credentialless"
    assert "Access-Control-Allow-Origin" not in response


def test_a_page_that_loaded_clarity_keeps_no_embedder_policy():
    from community import clarity

    def view(request):
        setattr(request, clarity.LOADED_FLAG, True)
        return HttpResponse("page")

    request = RequestFactory().get("/")
    response = RequestIDMiddleware(view)(request)
    assert "Cross-Origin-Embedder-Policy" not in response
    assert response["Cross-Origin-Resource-Policy"] == "same-origin"
