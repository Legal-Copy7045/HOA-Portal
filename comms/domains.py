"""Registrable domains (0.77.0, owner 2026-12-05): the Public Suffix List,
shipped inside the ``publicsuffixlist`` package (nothing is fetched at run
time). Used by the inbox's sender check (``inbox_parse.trusted_authserv``:
a public suffix such as ``co.uk`` is never trusted as a base) and by the
phishing check (``inbox_phishing``: look-alike domains are compared by their
registrable part, e.g. ``oakcreekfarms.org`` for ``mail.oakcreekfarms.org``).

Every function takes outside input: names are lower-cased, stripped of a
trailing dot, limited to 253 characters and 63 per label; anything else is
"no domain" ("" or False), never an error."""

from __future__ import annotations

import functools
import re

MAX_NAME = 253
_LABEL_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?$")


@functools.cache
def _psl():
    from publicsuffixlist import PublicSuffixList

    return PublicSuffixList()


def clean(name: str) -> str:
    """A usable domain name in lower case (IDNs as their ``xn--`` form), else ""."""
    name = (name or "").strip().rstrip(".").lower()
    if not name or len(name) > MAX_NAME:
        return ""
    if not name.isascii():
        try:
            name = name.encode("idna").decode("ascii")
        except UnicodeError:
            return ""
        if len(name) > MAX_NAME:
            return ""
    labels = name.split(".")
    if any(not _LABEL_RE.match(label) for label in labels):
        return ""
    return name


def is_public_suffix(name: str) -> bool:
    """Whether ``name`` is itself a public suffix (``com``, ``co.uk``,
    ``github.io``): a name anyone can register under. A name that is not a
    usable domain counts as one (never trusted)."""
    name = clean(name)
    if not name:
        return True
    return bool(_psl().is_public(name))


def registrable(name: str) -> str:
    """The registrable domain of ``name`` (``example.co.uk`` for
    ``mail.example.co.uk``); "" for a public suffix or an unusable name."""
    name = clean(name)
    if not name:
        return ""
    return _psl().privatesuffix(name) or ""


def suffix(name: str) -> str:
    """The public suffix of ``name`` (``co.uk`` for ``mail.example.co.uk``)."""
    name = clean(name)
    if not name:
        return ""
    return _psl().publicsuffix(name) or ""


def label(name: str) -> str:
    """The registrable domain without its public suffix: ``example`` for
    ``mail.example.co.uk``; "" when there is none."""
    reg = registrable(name)
    if not reg:
        return ""
    suf = suffix(reg)
    return reg[: -len(suf) - 1] if suf and reg.endswith("." + suf) else reg
