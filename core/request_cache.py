"""Values read many times while one page is drawn, read once (0.54.0).

A page asks for the same community-wide settings dozens of times: the
features switched on (core.features), the governing rules
(community.rules.rule) and so on, from the menu, its counts, My items and the
page itself. Inside a request they are remembered in a dict that lives only
for that request (a context variable set by ``RequestCacheMiddleware``), so

* nothing is kept between requests: the next page reads the database again,
  and a change takes effect on the very next request;
* nothing is shared between people: each request has its own dict, and only
  community-wide values (the same for every reader) are stored here; a
  person's roles stay on their own login object (core.policy.roles_for);
* only pages being read (GET and HEAD) remember anything: a form sent
  (POST), where a service checks a rule or the security level before acting,
  always reads the database;
* outside a request (the worker, management commands, tests calling a
  service directly) nothing is remembered at all.

Any write in the request (a model saved or deleted, signals in core.apps)
drops everything remembered, so a page never shows a value older than its
own change.
"""

from __future__ import annotations

import contextvars
from collections.abc import Callable

_store: contextvars.ContextVar[dict | None] = contextvars.ContextVar("request_cache", default=None)


def remember[T](key: str, compute: Callable[[], T]) -> T:
    """``compute()``, once per request for this key (every call outside one)."""
    store = _store.get()
    if store is None:
        return compute()
    if key not in store:
        store[key] = compute()
    return store[key]


def forget(prefix: str = "") -> None:
    """Drop what this request remembered (every key starting with ``prefix``)."""
    store = _store.get()
    if not store:
        return
    for key in [k for k in store if k.startswith(prefix)]:
        del store[key]


def forget_all(*args, **kwargs) -> None:
    """Drop everything this request remembered (a signal receiver)."""
    store = _store.get()
    if store:
        store.clear()


def active() -> bool:
    return _store.get() is not None


class RequestCacheMiddleware:
    """Opens an empty memo for each page read and drops it afterwards."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in ("GET", "HEAD"):
            return self.get_response(request)
        token = _store.set({})
        try:
            return self.get_response(request)
        finally:
            _store.reset(token)
