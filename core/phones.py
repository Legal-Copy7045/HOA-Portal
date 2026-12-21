"""Phone numbers in one place (owner's report, 0.48.0: "Phone numbers need
validation so they form properly").

Every phone field (contact phones on a profile or a person's page, the
register import, vendors and the vendor onboarding form, the texts opt-in)
goes through ``normalize``: a US (NANP) number in any common form, e.g.
``(215) 555-0100``, ``215.555.0100``, ``215-555-0100``, ``+1 215 555 0100`` or
``1 215 555 0100``, is stored as E.164 ``+12155550100``, the form the text
message code (comms/sms.py) already sends to; a number written with another
country's ``+`` code is kept as ``+`` and its digits (8 to 15). Letters, too
few or too many digits, or an area code or exchange starting with 0 or 1 are
refused with a message that shows the expected form. ``display`` shows a
stored number as ``(215) 555-0100`` (the ``phone`` template filter); a value
saved before 0.48.0 that does not parse is shown as it was typed.

A small local validator on purpose: the portal serves one Pennsylvania
community, and the ``phonenumbers`` package is not a dependency.
"""

from __future__ import annotations

import re

EXAMPLE = "(215) 555-0100"
_ALLOWED = re.compile(r"^[0-9+().\-\s]*$")


class PhoneError(ValueError):
    """The text is not a phone number; the message is safe to show."""


def normalize(raw: str, *, what: str = "phone number") -> str:
    """``raw`` as E.164 (``+12155550100``), or ``PhoneError``. Blank stays blank."""
    value = (raw or "").strip()
    if not value:
        return ""
    if not _ALLOWED.match(value):
        raise PhoneError(
            f"Enter the {what} with digits only (spaces, dashes, dots and brackets are "
            f"fine), for example {EXAMPLE}."
        )
    if value.count("+") > 1 or ("+" in value and not value.startswith("+")):
        raise PhoneError(f"Put the + only at the start of the {what}, for example +1 215 555 0100.")
    digits = re.sub(r"\D", "", value)
    if value.startswith("+") and not digits.startswith("1"):
        if 8 <= len(digits) <= 15:
            return "+" + digits
        raise PhoneError(f"An international {what} has 8 to 15 digits after the +.")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) < 10:
        raise PhoneError(
            f"The {what} is too short: enter all 10 digits with the area code, for example "
            f"{EXAMPLE}."
        )
    if len(digits) > 10:
        raise PhoneError(
            f"The {what} is too long: a US number has 10 digits (with the area code), for "
            f"example {EXAMPLE}."
        )
    if digits[0] in "01":
        raise PhoneError(f"The area code of a US {what} cannot start with 0 or 1.")
    if digits[3] in "01":
        raise PhoneError(
            f"That is not a valid US {what}: the three digits after the area code cannot "
            "start with 0 or 1."
        )
    return "+1" + digits


def is_valid(raw: str) -> bool:
    try:
        return bool(normalize(raw))
    except PhoneError:
        return False


def display(value: str) -> str:
    """A stored number for people: ``(215) 555-0100`` for a US number,
    ``+44 2079460000`` style for others, an unparseable older value as typed."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        e164 = normalize(value)
    except PhoneError:
        return value
    if e164.startswith("+1") and len(e164) == 12:
        d = e164[2:]
        return f"({d[:3]}) {d[3:6]}-{d[6:]}"
    return e164


def tel(value: str) -> str:
    """A ``tel:`` link target ("" when it does not parse)."""
    try:
        return normalize(value)
    except PhoneError:
        return ""


def django_validator(value: str) -> None:
    """For a form field: raises Django's ValidationError with the message."""
    from django.core.exceptions import ValidationError

    try:
        normalize(value)
    except PhoneError as exc:
        raise ValidationError(str(exc), code="phone") from exc


def form_field(label: str = "Phone", *, required: bool = False, **kwargs):
    """A Django form field that validates and returns the E.164 number."""
    from django import forms

    class PhoneField(forms.CharField):
        def to_python(self, value):
            text = super().to_python(value)
            try:
                return normalize(text)
            except PhoneError as exc:
                raise forms.ValidationError(str(exc), code="phone") from exc

        def prepare_value(self, value):
            # Show what was stored in the friendly form when editing.
            return display(value) if isinstance(value, str) and value.startswith("+") else value

    attrs = {"inputmode": "tel", "autocomplete": "tel", "placeholder": EXAMPLE}
    attrs.update(kwargs.pop("attrs", {}))
    return PhoneField(
        label=label,
        required=required,
        max_length=kwargs.pop("max_length", 40),
        widget=forms.TextInput(attrs=attrs),
        help_text=kwargs.pop("help_text", f"A US number, e.g. {EXAMPLE}."),
        **kwargs,
    )
