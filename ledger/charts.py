"""Server-rendered inline SVG charts for the finance insights (D130).

No script, no external request, no inline style (strict CSP): shapes carry
CSS classes (``.chart .c-in`` ...) coloured from the site's tokens in
static/css/site.css, so they follow the theme. Each chart has a <title> and
a <desc> for screen readers (role="img"); the pages put the same figures in a
table next to it. Every label is escaped. Amounts are integer cents.
"""

from __future__ import annotations

import itertools

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

W, H = 640, 240
LEFT, RIGHT, TOP, BOTTOM = 58, 12, 26, 34
_ids = itertools.count(1)


def short_money(cents: int) -> str:
    dollars = cents / 100
    sign = "-" if dollars < 0 else ""
    dollars = abs(dollars)
    if dollars >= 1_000_000:
        return f"{sign}${dollars / 1_000_000:.1f}M"
    if dollars >= 10_000:
        return f"{sign}${dollars / 1000:.0f}k"
    if dollars >= 1000:
        return f"{sign}${dollars / 1000:.1f}k"
    return f"{sign}${dollars:.0f}"


def _nice(value: int) -> int:
    """A round axis maximum at or above ``value`` (cents)."""
    if value <= 0:
        return 100
    step = 1
    while step * 10 <= value:
        step *= 10
    for m in (1, 2, 2.5, 5, 10):
        if m * step >= value:
            return int(m * step)
    return value


def _open(title: str, desc: str, height: int = H) -> tuple[str, str]:
    n = next(_ids)
    tid, did = f"chart-t{n}", f"chart-d{n}"
    head = (
        f'<svg class="chart" viewBox="0 0 {W} {height}" role="img" '
        f'aria-labelledby="{tid} {did}" xmlns="http://www.w3.org/2000/svg" focusable="false">'
        f'<title id="{tid}">{escape(title)}</title><desc id="{did}">{escape(desc)}</desc>'
    )
    return head, "</svg>"


def _axis(lo: int, hi: int, height: int = H, fmt=None) -> tuple[list[str], callable]:
    fmt = fmt or short_money
    span = hi - lo or 1
    plot_h = height - TOP - BOTTOM

    def y(v: int) -> float:
        return TOP + plot_h * (hi - v) / span

    parts = []
    for i in range(5):
        v = lo + span * i // 4
        yy = y(v)
        parts.append(
            f'<line class="grid" x1="{LEFT}" y1="{yy:.1f}" x2="{W - RIGHT}" y2="{yy:.1f}"/>'
            f'<text class="tick" x="{LEFT - 6}" y="{yy + 4:.1f}" text-anchor="end">'
            f"{escape(fmt(v))}</text>"
        )
    if lo < 0 < hi:
        parts.append(
            f'<line class="zero" x1="{LEFT}" y1="{y(0):.1f}" x2="{W - RIGHT}" y2="{y(0):.1f}"/>'
        )
    return parts, y


def _x_labels(labels: list[str], xs: list[float], height: int = H) -> list[str]:
    every = max(1, len(labels) // 12 + (1 if len(labels) % 12 else 0)) if len(labels) > 12 else 1
    out = []
    for i, (label, x) in enumerate(zip(labels, xs, strict=True)):
        if i % every:
            continue
        out.append(
            f'<text class="tick" x="{x:.1f}" y="{height - BOTTOM + 16}" text-anchor="middle">'
            f"{escape(label)}</text>"
        )
    return out


def paired_bars(
    labels: list[str],
    series: list[tuple[str, str, list[int]]],
    *,
    title: str,
    desc: str,
) -> SafeString:
    """Grouped bars: ``series`` is [(name, css class, values)], one value per
    label (money in and money out per month)."""
    head, tail = _open(title, desc)
    values = [v for _n, _c, vals in series for v in vals]
    hi = _nice(max([0, *values]))
    # A month whose net is below zero (credits and reversals larger than the
    # month's charges, D139) gets a bar below the zero line, never hidden.
    lo = min([0, *values])
    if lo < 0:
        lo = -_nice(-lo)
    parts, y = _axis(lo, hi)
    n = max(1, len(labels))
    slot = (W - LEFT - RIGHT) / n
    bar = max(2.0, slot * 0.8 / max(1, len(series)))
    xs = []
    for i in range(len(labels)):
        x0 = LEFT + slot * i + slot * 0.1
        xs.append(LEFT + slot * i + slot / 2)
        for k, (name, css, vals) in enumerate(series):
            v = vals[i]
            top = y(max(0, v))
            bottom = y(min(0, v))
            parts.append(
                f'<rect class="{css}" x="{x0 + bar * k:.1f}" y="{top:.1f}" width="{bar:.1f}" '
                f'height="{max(0.0, bottom - top):.1f}"><title>{escape(name)} '
                f"{escape(labels[i])}: {escape(short_money(v))}</title></rect>"
            )
    parts += _x_labels(labels, xs)
    parts += _legend([(name, css) for name, css, _v in series])
    return mark_safe(head + "".join(parts) + tail)  # noqa: S308  # nosec B308 B703


def _legend(items: list[tuple[str, str]]) -> list[str]:
    out = []
    x = LEFT
    for name, css in items:
        out.append(
            f'<rect class="{css}" x="{x}" y="6" width="10" height="10"/>'
            f'<text class="legend" x="{x + 14}" y="15">{escape(name)}</text>'
        )
        x += 24 + 7 * len(name)
    return out


def line_chart(
    labels: list[str],
    series: list[tuple[str, str, list[int | None]]],
    *,
    title: str,
    desc: str,
    marker_at: int | None = None,
    marker_label: str = "",
    threshold: int | None = None,
    threshold_label: str = "",
    percent: bool = False,
) -> SafeString:
    """Lines over months; ``None`` breaks a line. ``marker_at`` draws a
    vertical line before that label's point (where the historic layer ends
    and the live books begin); ``threshold`` a horizontal line (a minimum).
    ``percent``: the values are whole percents (0-100), not cents."""
    head, tail = _open(title, desc)
    values = [v for _n, _c, vals in series for v in vals if v is not None]
    if threshold is not None:
        values.append(threshold)
    lo = min([0, *values])
    hi = 100 if percent else _nice(max([0, *values]))
    if lo < 0:
        lo = -_nice(-lo)
    parts, y = _axis(lo, hi, fmt=(lambda v: f"{v}%") if percent else None)
    n = max(1, len(labels))
    step = (W - LEFT - RIGHT) / n
    xs = [LEFT + step * i + step / 2 for i in range(len(labels))]
    if threshold is not None:
        ty = y(threshold)
        parts.append(
            f'<line class="c-min" x1="{LEFT}" y1="{ty:.1f}" x2="{W - RIGHT}" y2="{ty:.1f}"/>'
            f'<text class="note" x="{W - RIGHT}" y="{ty - 4:.1f}" text-anchor="end">'
            f"{escape(threshold_label)}</text>"
        )
    if marker_at is not None and 0 < marker_at < len(labels):
        mx = LEFT + step * marker_at
        parts.append(
            f'<line class="marker" x1="{mx:.1f}" y1="{TOP}" x2="{mx:.1f}" y2="{H - BOTTOM}"/>'
            f'<text class="note" x="{mx + 4:.1f}" y="{TOP + 10}">{escape(marker_label)}</text>'
        )
    for name, css, vals in series:
        runs, run = [], []
        for x, v in zip(xs, vals, strict=True):
            if v is None:
                if run:
                    runs.append(run)
                run = []
            else:
                run.append((x, y(v), v))
        if run:
            runs.append(run)
        for r in runs:
            if len(r) == 1:
                x, yy, v = r[0]
                parts.append(f'<circle class="{css}" cx="{x:.1f}" cy="{yy:.1f}" r="3"/>')
                continue
            points = " ".join(f"{x:.1f},{yy:.1f}" for x, yy, _v in r)
            parts.append(
                f'<polyline class="{css}" points="{points}">'
                f"<title>{escape(name)}</title></polyline>"
            )
    parts += _x_labels(labels, xs)
    parts += _legend([(name, css) for name, css, _v in series])
    return mark_safe(head + "".join(parts) + tail)  # noqa: S308  # nosec B308 B703


LABEL_CHARS = 30


def short_label(text: str, limit: int = LABEL_CHARS) -> str:
    """A bar's label that fits beside it (0.67.0, WD-HOME-022): a trailing
    "(...)" is dropped first ("Reserve contribution (to the reserve fund)"
    reads "Reserve contribution"), then whole words with an ellipsis; never
    cut mid-word. The full label stays in the bar's tooltip."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    if text.endswith(")") and " (" in text:
        text = text[: text.rindex(" (")]
        if len(text) <= limit:
            return text
    cut = text[: limit - 1].rsplit(" ", 1)[0] or text[: limit - 1]
    return cut.rstrip(" ,;:-") + "\u2026"


def budget_bars(rows: list[dict], *, title: str, desc: str) -> SafeString:
    """One horizontal bar per category: spent so far against the year's
    budget, with a marker at the budget for the time of year. ``rows``:
    {label, actual, budget_ytd, annual}."""
    row_h = 30
    height = TOP + row_h * max(1, len(rows)) + 10
    head, tail = _open(title, desc, height)
    label_w = 190
    plot_w = W - label_w - RIGHT - 60
    hi = _nice(max([1, *(max(r["actual"], r["annual"] or 0) for r in rows)]))
    # A category whose net is below zero (credits and reversals, D139) draws
    # its bar to the left of a zero line, never hidden.
    lo = min([0, *(r["actual"] for r in rows)])
    if lo < 0:
        lo = -_nice(-lo)
    scale = plot_w / (hi - lo)
    zero = label_w - lo * scale
    parts = _legend([("Spent so far", "c-out"), ("Budget for the time of year", "marker-key")])
    if lo < 0:
        parts.append(
            f'<line class="zero" x1="{zero:.1f}" y1="{TOP}" x2="{zero:.1f}" '
            f'y2="{TOP + row_h * max(1, len(rows))}"/>'
        )
    for i, r in enumerate(rows):
        top = TOP + row_h * i
        actual = r["actual"]
        bar_x = zero + min(0, actual) * scale
        parts.append(
            f'<text class="label" x="{label_w - 8}" y="{top + 15}" text-anchor="end">'
            f"{escape(short_label(r['label']))}</text>"
            f'<rect class="track" x="{zero:.1f}" y="{top + 4}" '
            f'width="{(r["annual"] or 0) * scale:.1f}" height="14"/>'
            f'<rect class="{"c-over" if r.get("over") else "c-out"}" x="{bar_x:.1f}" '
            f'y="{top + 4}" width="{abs(actual) * scale:.1f}" height="14">'
            f"<title>{escape(r['label'][:200])}: {escape(short_money(actual))}</title></rect>"
            f'<text class="tick" x="{label_w + plot_w + 6}" y="{top + 15}">'
            f"{escape(short_money(actual))}</text>"
        )
        if r.get("budget_ytd"):
            mx = zero + r["budget_ytd"] * scale
            parts.append(
                f'<line class="marker" x1="{mx:.1f}" y1="{top}" x2="{mx:.1f}" y2="{top + 22}"/>'
            )
    return mark_safe(head + "".join(parts) + tail)  # noqa: S308  # nosec B308 B703
