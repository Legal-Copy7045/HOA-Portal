"""This server's own key for the portal's code on GitHub (D-CODE-KEY).

The server makes the key and tries it with every update check
(``infra/poc/lib.sh`` ``code_source_refresh``); only its public half comes
here. A person adds that to the repository's deploy keys on GitHub, where it
can only read that one repository. This module words what the agent found.
"""

from __future__ import annotations

import re

from django.conf import settings

# Where a person adds it: the deploy keys of the repository the servers fetch.
ADD_URL = "https://github.com/suspicious-goose/HOA-Portal/settings/keys/new"
_PUBLIC = re.compile(r"[a-z0-9-]{5,20} [A-Za-z0-9+/=]{60,120}")

_WORDS = {
    "ok": ("success", "This server's own key"),
    "waiting": ("warning", "The public address; this server's key is not on GitHub yet"),
    "refused": ("danger", "Stopped: GitHub no longer accepts this server's key"),
    "mismatch": ("danger", "The server that answered could not prove that it is GitHub"),
    "unreachable": ("warning", "GitHub did not answer the last time; it is tried again"),
    "no-key": ("warning", "This server could not set up its key; it is tried again"),
    "other": ("warning", "An address set by hand on the server"),
}


def row(status) -> dict | None:
    """The "Updates come from" line, or None before the agent reported."""
    state = getattr(status, "code_key_state", "") or ""
    if state not in _WORDS:
        return None
    tone, words = _WORDS[state]
    public = getattr(status, "code_key_public", "") or ""
    return {
        "state": state,
        "tone": tone,
        "words": words,
        # Asked for only while GitHub does not know it.
        "add": public if state in ("waiting", "refused") and _PUBLIC.fullmatch(public) else "",
        "title": settings.PORTAL_BASE_URL.split("://", 1)[-1].split("/", 1)[0],
        "add_url": ADD_URL,
    }
