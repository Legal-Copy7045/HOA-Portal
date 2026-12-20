"""Test helper for D-SYSADMIN (owner 2026-12-18): System status and Server
tasks became the System administration dashboard and its area pages, and
the old addresses redirect. Tests written against the old pages ask for
``ops_page(client, "system_status")``: everything the signed-in person can
open there (the dashboard and each area page they may see), as one page.
A refusal on the old address (403, 404) comes back as it was."""

from __future__ import annotations

from dataclasses import dataclass

from django.urls import reverse

from core import sysadmin


@dataclass
class OpsPages:
    content: bytes
    status_code: int = 200
    pages: tuple = ()
    context: dict | None = None


def ops_page(client, old: str = "system_status"):
    first = client.get(reverse(old))
    if first.status_code != 302:
        return first
    parts, opened, context = [], [], {}
    for url in [reverse("sysadmin_home")] + [
        sysadmin.url(a.slug) for a in sysadmin.AREAS if not a.url_name
    ]:
        response = client.get(url)
        if response.status_code == 200:
            parts.append(response.content)
            opened.append(url)
            page_context = response.context
            if isinstance(page_context, list):  # a ContextList: the page's own first
                page_context = page_context[0]
            for key, value in page_context.flatten().items():
                context.setdefault(key, value)
    if old == "server_tasks" and "task_do_first" in context:
        # Server tasks' own "Do these first" and update card (the dashboard
        # keeps System status's under the old names).
        context["do_first"] = context["task_do_first"]
        context["update"] = context["task_update"]
    assert parts, f"{old}: no System administration page opens"
    return OpsPages(content=b"\n".join(parts), pages=tuple(opened), context=context)
