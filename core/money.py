"""Money is integer cents (CLAUDE.md rule 7). Parse and format without floats."""

from __future__ import annotations

import re

from django import forms
from django.core import validators

_PATTERN = re.compile(r"^-?\d{1,9}(\.\d{1,2})?$")


_GROUPED = re.compile(r"^-?\d{1,3}(,\d{3})+(\.\d{1,2})?$")


def parse_cents(text: str) -> int:
    """'1,234.56', '$1234.5', '$ 75', '-$5' -> cents. Commas only as thousands
    separators and one leading "$" (0.106.0 review BUG-006: "12 34" and
    "1,2,3" are refused, never read as 1234 or 123)."""
    raw = (text or "").strip()
    raw = re.sub(r"^(-?)\s*\$\s*", r"\1", raw)
    if "," in raw:
        if not _GROUPED.match(raw):
            raise ValueError("Enter an amount like 125.00")
        raw = raw.replace(",", "")
    if not _PATTERN.match(raw):
        raise ValueError("Enter an amount like 125.00")
    negative = raw.startswith("-")
    raw = raw.lstrip("-")
    dollars, _, cents = raw.partition(".")
    value = int(dollars) * 100 + int((cents + "00")[:2])
    return -value if negative else value


def format_cents(cents: int | None) -> str:
    if cents is None:
        return ""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


class MoneyField(forms.CharField):
    """Form field: accepts '1,234.56' or '$1234.5'; cleans to integer cents."""

    def __init__(self, *args, allow_negative: bool = False, **kwargs):
        kwargs.setdefault("max_length", 16)
        self.allow_negative = allow_negative
        super().__init__(*args, **kwargs)
        # The length limit applies to the typed text (the widget's maxlength
        # and to_python below), not to the cleaned integer: Django's
        # MaxLengthValidator would call len() on an int.
        self.validators = [
            v for v in self.validators if not isinstance(v, validators.MaxLengthValidator)
        ]

    def widget_attrs(self, widget):
        # static/js/currency.js adds thousands separators while typing.
        attrs = super().widget_attrs(widget)
        attrs.update({"data-currency": "", "inputmode": "decimal"})
        return attrs

    def to_python(self, value):
        value = super().to_python(value)
        if value in self.empty_values:
            return None
        if self.max_length is not None and len(value) > self.max_length:
            raise forms.ValidationError("Enter a shorter amount.")
        try:
            cents = parse_cents(value)
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc
        if cents < 0 and not self.allow_negative:
            raise forms.ValidationError("Enter a positive amount.")
        return cents
