from django import forms
from django.utils.formats import date_format

from community.home_picker import HomeField
from community.models import (
    DeliveryAskHow,
    Lot,
    Office,
    Ownership,
    OwnershipType,
    Person,
    Role,
    SeatEndReason,
    today,
)


class DateInput(forms.DateInput):
    input_type = "date"


class TimeZoneWidget(forms.TextInput):
    """A text box with a searchable list of every IANA time zone (type "Den"
    to find America/Denver); the form refuses anything not on the list."""

    def render(self, name, value, attrs=None, renderer=None):
        from django.utils.html import format_html, format_html_join

        from community import site_time

        attrs = {**(attrs or {}), "list": f"{name}-zones", "autocomplete": "off"}
        attrs.setdefault("spellcheck", "false")
        box = super().render(name, value, attrs, renderer)
        options = format_html_join("", '<option value="{}">', ((n,) for n in site_time.all_names()))
        return format_html('{}<datalist id="{}-zones">{}</datalist>', box, name, options)


def _people(user):
    # A record merged into another is hidden from pickers (D-MERGE).
    return Person.objects.for_user(user).filter(merged_into__isnull=True).order_by("display_name")


class _PersonLabels:
    """Pickers show people by name and current home(s), never "Person #12"
    (a person's own __str__ stays an id so names never reach logs)."""

    _homes: dict | None = None

    def label_from_instance(self, obj):
        if self._homes is None:
            homes: dict[int, list[str]] = {}
            people = self.queryset.values("pk")
            for o in (
                # Only the homes of the people this picker already lists
                # (its queryset is scoped to the viewer).
                Ownership.objects.unscoped("person picker labels")
                .active()
                .filter(person__in=people)
                .select_related("lot")
                .order_by("lot__street_address", "lot__number")
            ):
                homes.setdefault(o.person_id, []).append(o.lot.label)
            self._homes = homes
        where = self._homes.get(obj.pk)
        return f"{obj.display_name} ({', '.join(where)})" if where else obj.display_name


class PersonChoiceField(_PersonLabels, forms.ModelChoiceField):
    pass


class PeopleChoiceField(_PersonLabels, forms.ModelMultipleChoiceField):
    # The searchable picker (static/js/multi-picker.js) names what is chosen.
    widget = forms.SelectMultiple(
        attrs={"data-picker-noun": "person", "data-picker-nouns": "people"}
    )


class PersonForm(forms.Form):
    display_name = forms.CharField(label="Name", max_length=150)
    email = forms.EmailField(label="Email (for the invitation)", required=False)


class PersonEmailForm(forms.Form):
    """The person page's "Email on record" (D54 addendum, owner 2026-12-07):
    the board, for someone who has not signed up."""

    email = forms.EmailField(max_length=254, label="Email on record")


class DeliveryRequestForm(forms.Form):
    """The person page's "Asked for email or mail" (D-NOLOGIN, owner
    2026-12-17): the board records an owner's request, for an owner without
    a login."""

    choice = forms.ChoiceField(
        choices=[("email", "Email, at the email on record"), ("post", "Mail")],
        label="They asked for notices, statements and letters by",
        widget=forms.RadioSelect,
    )
    asked_on = forms.DateField(widget=DateInput, initial=today, label="When they asked")
    how = forms.ChoiceField(choices=DeliveryAskHow.choices, label="How they asked")
    note = forms.CharField(
        max_length=500,
        label="Note",
        help_text="For example: their signed form, filed in Documents.",
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class DeliveryDecideForm(forms.Form):
    note = forms.CharField(max_length=500, required=False, label="Reason (when refusing)")


class OwnershipForm(forms.Form):
    person = PersonChoiceField(queryset=Person.objects.none())
    ownership_type = forms.ChoiceField(choices=OwnershipType.choices)
    start_date = forms.DateField(widget=DateInput, initial=today)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["person"].queryset = _people(user)


class LotOwnershipForm(forms.Form):
    lot = HomeField(label="Home")  # picked by street address (D96)
    ownership_type = forms.ChoiceField(choices=OwnershipType.choices)
    start_date = forms.DateField(widget=DateInput, initial=today)
    # D-OWN-ERA (0.117 review EXP-001): a person added to a home that has
    # owners joins their account; a sale goes through Transfer so the buyers
    # start a new account and never owe the sellers' money.
    joins_household = forms.BooleanField(
        required=False,
        label="Add this person to the current ownership",
        help_text="For example a spouse or a trust. For a sale, use Transfer to new "
        "owner on the home's page: the buyers start a new account.",
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lot"].queryset = Lot.objects.for_user(user).order_by(
            "street_address", "number"
        )

    def clean(self):
        data = super().clean()
        lot, on = data.get("lot"), data.get("start_date")
        if lot is not None and on is not None and not data.get("joins_household"):
            from core.scoping import system_access

            with system_access("ownership form: does the home have owners that day"):
                owned = Ownership.objects.filter(lot=lot).active(on).exists()
            if owned:
                raise forms.ValidationError(
                    "This home already has owners on that date. For a sale, use Transfer to "
                    "new owner on the home's page, so the buyers start a new account. Check "
                    '"Add this person to the current ownership" only when it is not a sale.'
                )
        data.pop("joins_household", None)
        return data


class EndDateForm(forms.Form):
    end_date = forms.DateField(
        widget=DateInput, initial=today, help_text="Access ends at the start of this day."
    )


class TransferForm(forms.Form):
    new_owners = PeopleChoiceField(queryset=Person.objects.none())
    transfer_date = forms.DateField(widget=DateInput, initial=today)
    ownership_type = forms.ChoiceField(
        choices=[("", "Automatic (sole or joint)"), *OwnershipType.choices], required=False
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["new_owners"].queryset = _people(user)
        # Capital contribution on a sale (0.55.0): only when the governing
        # rules set one.
        from ledger.services import capital_contribution_terms

        on = self._shown_date()
        self.contribution_terms = terms = capital_contribution_terms(on)
        if terms is None:
            return
        from core.money import format_cents

        self.fields["contribution_method"] = forms.ChoiceField(
            label=f"Capital contribution ({format_cents(terms.amount_cents)}, paid by the buyer)",
            choices=[
                ("charge", "Charge it to the buyer's new account"),
                ("closing", "Collected at closing by the title company"),
                ("exempt", "Exempt this transfer (a second board member approves)"),
            ],
            initial="charge",
            help_text="Not asked when the same household carries on (a spouse or trust added). "
            f"The amount is for a transfer on {date_format(on, 'N j, Y')}; when it depends on the "
            "monthly amount, another transfer date can change it.",
        )
        self.fields["check_reference"] = forms.CharField(
            label="Title company's check number",
            max_length=40,
            required=False,
            help_text="When collected at closing. Never a bank account number.",
        )
        self.fields["exemption"] = forms.ChoiceField(
            label="Exempt because the transfer is",
            choices=[("", "-"), *terms.exemptions],
            required=False,
        )
        self.fields["exemption_reason"] = forms.CharField(
            label="Reason for the exemption", max_length=300, required=False
        )

    def _shown_date(self):
        """The transfer date the form shows (typed, kept from before, or today).
        Never through ``self["transfer_date"]``: Django keeps that bound field,
        without the label and help text a form built on this one gives it."""
        name = "transfer_date"
        field = self.fields[name]
        raw = (
            self.data.get(self.add_prefix(name))
            if self.is_bound
            else self.get_initial_for_field(field, name)
        )
        try:
            day = field.clean(raw)
        except forms.ValidationError:
            day = None
        return day or today()

    def contribution(self) -> dict | None:
        if self.contribution_terms is None:
            return None
        d = self.cleaned_data
        return {
            "method": d.get("contribution_method") or "charge",
            "check_reference": d.get("check_reference") or "",
            "exemption": d.get("exemption") or "",
            "exemption_reason": d.get("exemption_reason") or "",
        }


class SeatForm(forms.Form):
    # Owner 2026-12-08 (0.88.0): no seat type is asked; a new seat is
    # owner-elected (community.services.record_board_seat).
    term_start = forms.DateField(widget=DateInput, initial=today)
    term_end = forms.DateField(widget=DateInput, required=False)
    citation = forms.CharField(max_length=200, required=False, help_text='e.g. "Bylaws §3.2"')


class EndSeatForm(forms.Form):
    # Shown without a visible label beside the seat, so it names itself.
    reason = forms.ChoiceField(
        choices=SeatEndReason.choices,
        widget=forms.Select(attrs={"aria-label": "Why the seat ends"}),
    )
    ended_on = forms.DateField(widget=DateInput, initial=today)


class OfficeForm(forms.Form):
    office = forms.ChoiceField(choices=Office.choices)
    start_date = forms.DateField(widget=DateInput, initial=today)


class RoleForm(forms.Form):
    role = forms.ChoiceField(
        choices=[
            (Role.ARC_REVIEWER, Role.ARC_REVIEWER.label),
            (Role.AUDITOR, Role.AUDITOR.label),
            (Role.MANAGER, Role.MANAGER.label),
        ]
    )
    start_date = forms.DateField(widget=DateInput, initial=today)
    # Owner 2026-12-08 (0.88.0): "Appointed by" is not asked; an ARC member
    # is recorded as appointed by the board.
    citation = forms.CharField(max_length=200, required=False)


TIME_ZONE_HELP = (
    "The association's own clock (an IANA name such as America/New_York; type to search). "
    "Statements, late fees, reminders, closes, deadlines and the times in emails and letters "
    "all use it. Changing it is recorded. Scheduled jobs keep their fixed times on the "
    "server's clock, so after a change they run at a different local hour."
)


class ProfileForm(forms.Form):
    legal_name = forms.CharField(max_length=200)
    fiscal_year_start_month = forms.IntegerField(min_value=1, max_value=12)
    time_zone = forms.CharField(
        required=False,
        max_length=64,
        label="Time zone",
        widget=TimeZoneWidget,
        help_text=TIME_ZONE_HELP,
    )
    short_name = forms.CharField(
        required=False,
        max_length=24,
        label="Short name",
        help_text="Up to 24 characters, plain text. Used in the menu, the phone logo label, "
        "browser tab titles and the [ ] at the start of email subjects. Leave empty to use "
        "the site name. "
        "Letters, statements and certificates keep the legal name.",
    )
    welcome_message = forms.CharField(
        required=False,
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Shown at the top of everyone's dashboard. Plain text; leave empty for none.",
    )
    arc_form_return_to = forms.CharField(
        required=False,
        max_length=300,
        label="Alteration form: where to return it",
        help_text="Printed at the top of the alteration request form, e.g. the management "
        "office's address and email.",
    )
    signin_help_contact = forms.CharField(
        required=False,
        max_length=200,
        label="Sign-in help: who owners contact",
        help_text="For a lost password, phone or passkey, e.g. the board's email and phone. "
        "Shown on the sign-in help page, which anyone can open: use association contacts, "
        "not a personal number.",
    )
    arc_form_conditions = forms.CharField(
        required=False,
        max_length=3000,
        label="Alteration form: conditions owners agree to",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Leave empty for the standard wording.",
    )
    home_town_line = forms.CharField(
        required=False,
        max_length=80,
        label="Town, state and ZIP for the homes",
        help_text='Shared by every home, e.g. "Anytown, PA 17000". Letters mailed to a home '
        "print its street, then this line; screens show the street alone.",
    )


def _clean_home_town_line(self):
    from community.services import CommunityError, clean_home_town_line

    try:
        return clean_home_town_line(self.cleaned_data.get("home_town_line"))
    except CommunityError as exc:
        raise forms.ValidationError(str(exc)) from exc


ProfileForm.clean_home_town_line = _clean_home_town_line


def _clean_time_zone(self):
    from community import site_time

    value = (self.cleaned_data.get("time_zone") or "").strip()
    if value and not site_time.is_valid(value):
        raise forms.ValidationError("Choose a time zone from the list, e.g. America/Chicago.")
    return value


ProfileForm.clean_time_zone = _clean_time_zone


class RuleForm(forms.Form):
    key = forms.CharField(max_length=64, widget=forms.HiddenInput)
    value = forms.CharField(max_length=200, required=False)
    citation = forms.CharField(max_length=200, required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


class CommonAreaForm(forms.Form):
    from community.models import CommonAreaKind

    name = forms.CharField(max_length=120)
    kind = forms.ChoiceField(choices=CommonAreaKind.choices)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))


# --- Owners ask the board to change who is on their account (D41) -------------------

EMAIL_LABEL = "Their email (they sign in with this)"
NO_LOGIN_LABEL = "They don't use email: keep them on the account without a sign-in"
NO_LOGIN_HELP = (
    "Without an email they cannot sign in until the board adds one to their record and"
    " invites them."
)


class _AddedPersonForm(forms.Form):
    name = forms.CharField(label="Their name", max_length=200)
    email = forms.EmailField(label=EMAIL_LABEL, required=False, max_length=254)
    no_login = forms.BooleanField(label=NO_LOGIN_LABEL, required=False, help_text=NO_LOGIN_HELP)

    def clean(self):
        data = super().clean()
        if not data.get("email") and not data.get("no_login") and "email" not in self.errors:
            self.add_error("email", "Enter their email, or check that they don't use email.")
        return data


class ContactAddRequestForm(_AddedPersonForm):
    from community.models import ContactKind

    kind = forms.ChoiceField(label="What they may do", choices=ContactKind.choices)
    reason = forms.CharField(label="Reason (optional)", required=False, max_length=500)


DEED_HELP = "A scan or photo of the deed as recorded (PDF, JPG, PNG, HEIC or WebP)."


class OwnerAddRequestForm(_AddedPersonForm):
    from community.models import ADDED_OWNER_TYPES

    ownership_type = forms.ChoiceField(
        label="How they hold the deed",
        choices=[(t.value, t.label) for t in ADDED_OWNER_TYPES],
    )
    deed_date = forms.DateField(
        label="Date on the recorded deed", widget=DateInput, help_text="Not in the future."
    )
    deed = forms.FileField(label="The recorded deed", help_text=DEED_HELP)
    reason = forms.CharField(
        label="Anything the board should know (optional)", required=False, max_length=500
    )

    def clean_deed_date(self):
        value = self.cleaned_data["deed_date"]
        if value and value > today():
            raise forms.ValidationError("The deed date cannot be in the future.")
        return value


class TransferRequestForm(forms.Form):
    """Request a transfer to a new owner (owner 2026-12-08, 0.88.0): the
    owners tell the board the home is being sold; the board records the sale
    with Transfer to new owner."""

    settlement_date = forms.DateField(
        label="Expected closing date",
        widget=DateInput,
        help_text="The settlement date on the agreement of sale. You can change it by "
        "withdrawing and asking again.",
    )
    name = forms.CharField(
        label="Buyers' names (optional, if you know them)", required=False, max_length=200
    )
    reason = forms.CharField(
        label="Anything the board should know (optional)",
        required=False,
        max_length=500,
        help_text="For example the title company's name. No account numbers.",
    )
    resale_certificate = forms.BooleanField(
        label="Also ask for the resale certificate the buyers must get before closing",
        required=False,
        initial=True,
    )

    def __init__(self, *args, resale: bool = True, **kwargs):
        super().__init__(*args, **kwargs)
        if not resale:
            del self.fields["resale_certificate"]


class OwnerRemoveRequestForm(forms.Form):
    ownership = forms.ModelChoiceField(
        label="Owner to remove", queryset=Ownership.objects.none(), empty_label=None
    )
    deed_date = forms.DateField(
        label="Date on the recorded deed", widget=DateInput, help_text="Not in the future."
    )
    deed = forms.FileField(
        label="The recorded deed",
        help_text="The deed or other recorded document that removes them (for example after a"
        " death or a quitclaim). " + DEED_HELP,
    )
    reason = forms.CharField(
        label="Anything the board should know (optional)", required=False, max_length=500
    )

    def __init__(self, *args, ownerships, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["ownership"].queryset = ownerships
        self.fields["ownership"].label_from_instance = lambda o: o.person.display_name

    def clean_deed_date(self):
        value = self.cleaned_data["deed_date"]
        if value and value > today():
            raise forms.ValidationError("The deed date cannot be in the future.")
        return value


class SaleChangeForm(forms.Form):
    """The new day of a recorded sale (``community.sale_change``)."""

    new_date = forms.DateField(
        label="New transfer date",
        widget=DateInput,
        error_messages={"required": "Enter the new transfer date."},
        help_text="The previous owners own the home until the start of this day.",
    )


# --- Transfer to new owner (one guided flow, owner 2026-12-01) ----------------------


class TransferSaleForm(TransferForm):
    """Step 1: the transfer's date and kind and how the capital contribution
    is settled (the same fields and rules as the home's transfer form)."""

    kind = forms.ChoiceField(
        label="What type of transfer is it?",
        choices=[
            ("sale", "A sale"),
            ("other", "Another transfer (for example to a spouse, a trust or an estate)"),
        ],
        widget=forms.RadioSelect,
        initial="sale",
    )

    agent_name = forms.CharField(
        label="Closing agent's name (optional)", max_length=150, required=False
    )
    agent_email = forms.EmailField(
        label="Closing agent's email (optional)",
        required=False,
        help_text="Gets a copy of the notice to the previous owners only if you check it on "
        "the review step.",
    )

    field_order = [
        "transfer_date",
        "kind",
        "ownership_type",
        "contribution_method",
        "check_reference",
        "exemption",
        "exemption_reason",
        "agent_name",
        "agent_email",
    ]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, user=user, **kwargs)
        del self.fields["new_owners"]
        self.fields["transfer_date"].label = "Transfer date"
        self.fields[
            "transfer_date"
        ].help_text = "The previous owners' access ends at the start of this day."
        self.fields["ownership_type"].label = "How the new owners hold the home"
        self.order_fields(self.field_order)

    def clean(self):
        data = super().clean()
        if self.contribution_terms is not None and data.get("kind") == "other":
            # Another transfer is an exemption the governing rules allow; a
            # second board member approves it (unchanged contribution rules).
            if data.get("contribution_method") != "exempt":
                self.add_error(
                    "contribution_method",
                    "For a transfer that is not a sale, choose Exempt this transfer.",
                )
            if not data.get("exemption"):
                self.add_error("exemption", "Choose why the transfer is exempt.")
        return data

    def stored(self) -> dict:
        """What the flow keeps between steps (plain values)."""
        d = self.cleaned_data
        return {
            "transfer_date": d["transfer_date"].isoformat(),
            "kind": d.get("kind") or "sale",
            "ownership_type": d.get("ownership_type") or "",
            "contribution": self.contribution(),
            "agent_name": " ".join((d.get("agent_name") or "").split()),
            "agent_email": (d.get("agent_email") or "").strip(),
        }


class TransferPickForm(forms.Form):
    """Step 2: someone already in the portal."""

    person = PersonChoiceField(
        label="Someone already in the portal", queryset=Person.objects.none()
    )

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        # Never oneself: nobody records an ownership for themselves (D4).
        self.fields["person"].queryset = _people(user).exclude(user_id=user.pk)


class TransferNewOwnerForm(forms.Form):
    """Step 2: a new person. Email is optional (no email: a printed
    invitation where that is on); a postal address for anyone without one
    (blank: the home's address); a phone, optional."""

    display_name = forms.CharField(label="Full name", max_length=150)
    email = forms.EmailField(
        label="Email (optional)",
        required=False,
        help_text="Their invitation goes here. Leave blank if they don't use email.",
    )
    street = forms.CharField(label="Mailing address: street", max_length=200, required=False)
    unit = forms.CharField(label="Apartment or unit (optional)", max_length=60, required=False)
    city = forms.CharField(label="City or town", max_length=80, required=False)
    state = forms.ChoiceField(label="State", choices=[], required=False, initial="PA")
    zip_code = forms.CharField(label="ZIP code", max_length=10, required=False)

    def __init__(self, *args, **kwargs):
        from community.services import US_STATES
        from core import phones

        super().__init__(*args, **kwargs)
        self.fields["state"].choices = [(s, s) for s in US_STATES]
        self.fields["phone"] = phones.form_field("Phone (optional)", required=False)

    def clean(self):
        import re

        data = super().clean()
        street = " ".join((data.get("street") or "").split())
        city = " ".join((data.get("city") or "").split())
        zip_code = (data.get("zip_code") or "").strip()
        if street or city or zip_code:
            if not street:
                self.add_error("street", "Enter the street address.")
            if not city:
                self.add_error("city", "Enter the city or town.")
            if not re.fullmatch(r"[0-9]{5}(-?[0-9]{4})?", zip_code):
                self.add_error("zip_code", "Enter a 5-digit ZIP code (or ZIP+4).")
            elif len(zip_code) == 9:
                zip_code = f"{zip_code[:5]}-{zip_code[5:]}"
        data["street"], data["city"], data["zip_code"] = street, city, zip_code
        return data

    def stored(self) -> dict:
        d = self.cleaned_data
        return {
            "name": " ".join(d["display_name"].split()),
            "email": (d.get("email") or "").strip(),
            "street": d.get("street") or "",
            "unit": " ".join((d.get("unit") or "").split()),
            "city": d.get("city") or "",
            "state": d.get("state") or "PA",
            "zip": d.get("zip_code") or "",
            "phone": d.get("phone") or "",
        }
