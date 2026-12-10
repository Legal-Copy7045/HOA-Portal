"""Parts of a rendered page for tests that check one list on it (0.89.0).

The "Waiting for you" strip (partials/waiting_strip.html) lists the items a
page's menu count stands for, whatever filter the page shows below it. A test
that checks what a filtered list leaves out reads the page without the strip."""

import re

_STRIP = re.compile(r'<section class="waiting-strip".*?</section>', re.S)


def without_waiting_strip(html: str) -> str:
    """The page with the Waiting for you strip taken out (there is one at most)."""
    return _STRIP.sub("", html, count=1)
