from django import forms as djforms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from accounts.auth import has_strong_authenticator
from community import name_changes, notices, services
from community.models import (
    ContactMethod,
    ContactMethodKind,
    ContactProfile,
    Ownership,
    Person,
    PhoneType,
)
from core import appearance, palettes, phones, policy


def _described(field_name: str) -> dict:
    return {"aria-describedby": f"id_{field_name}_help"}


class ProfileForm(djforms.Form):
    """Directory and routine-update choices (the contact details have their
    own forms in the "Contact details" card, D44)."""

    # 0.108 (owner 2026-12-14): the choice reads as hiding, since property
    # ownership is public; ticked means not listed (``in_directory`` False).
    hide_details = djforms.BooleanField(
        required=False,
        label="Hide my details in the Directory "
        "(I understand property ownership is public information).",
        widget=djforms.CheckboxInput(attrs=_described("hide_details")),
        help_text="Checked, neighbors don't see your name on the lot map or in the directory. "
        "The board and the manager still see who owns each home.",
    )
    directory_show_email = djforms.BooleanField(required=False, label="My email address")
    directory_show_phone = djforms.BooleanField(
        required=False, label="My phone number (the first on my Phone list)"
    )
    # 0.88.0 (owner 2026-12-08): off by default for everyone.
    directory_show_photo = djforms.BooleanField(required=False, label="My photo")
    weekly_digest = djforms.TypedChoiceField(
        label="Routine updates (replies, discussions, requests to you)",
        choices=[
            ("now", "One email per update"),
            ("weekly", "A weekly summary, only sent in weeks when there is something new"),
        ],
        coerce=lambda v: v == "weekly",
        # 0.108: the choice in force shows picked, also before a profile exists.
        initial="now",
        widget=djforms.RadioSelect(attrs=_described("weekly_digest")),
        help_text="Official notices always come straight away.",
    )
    # D133: only for board and staff (the field is removed for anyone else).
    board_email_mode = djforms.ChoiceField(
        label="Board emails",
        choices=[
            ("now", "Immediately (as today)"),
            ("daily", "Daily digest (one email each morning, community time)"),
            ("weekly", "Weekly digest (Monday morning)"),
        ],
        initial="now",
        widget=djforms.RadioSelect(attrs=_described("board_email_mode")),
        help_text="Emails about board and staff work. Anything due within 2 days or overdue, "
        "security alerts and urgent items always come at once. Emails about your own home "
        "and official notices are never held.",
    )
    # The statement email follows the one delivery choice since 0.86.0
    # ("Notices, statements and letters", section ``notices``).

    def __init__(self, *args, board_member: bool = False, owner: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        if not board_member:
            del self.fields["board_email_mode"]
        if not owner:
            # The owner directory lists current owners only (b068, WD-HOME-023):
            # nobody else is offered a choice that does nothing for them.
            for name in DIRECTORY_FIELDS:
                del self.fields[name]

    def clean(self):
        data = super().clean()
        if "hide_details" in self.fields:
            data["in_directory"] = not data.pop("hide_details", False)
        return data


DIRECTORY_FIELDS = ("hide_details", "directory_show_email", "directory_show_phone")
DIRECTORY_FIELDS += ("directory_show_photo",)


class DirectoryForm(ProfileForm):
    """My profile's Neighbor directory card (0.88.0; renamed 0.89.0): the listing alone."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, owner=True, **kwargs)
        for name in [n for n in self.fields if n not in DIRECTORY_FIELDS]:
            del self.fields[name]


class ResidentDirectoryForm(djforms.Form):
    """My profile's Neighbor directory card for a household member or tenant
    (owner 2026-12-14): never listed unless they choose to show on their
    home's card, under its owners."""

    resident_in_directory = djforms.BooleanField(
        required=False,
        label="Show me on my home's card in the Neighbor directory",
        widget=djforms.CheckboxInput(attrs=_described("resident_in_directory")),
        help_text="Off, neighbors see only the owners of your home. On, your name shows under "
        "them, with only what you check below.",
    )
    directory_show_email = djforms.BooleanField(required=False, label="My email address")
    directory_show_phone = djforms.BooleanField(
        required=False, label="My phone number (the first on my Phone list)"
    )
    directory_show_photo = djforms.BooleanField(required=False, label="My photo")


class UpdatesForm(ProfileForm):
    """My profile's Email updates card (0.88.0): the email choices alone; the
    directory listing is left as it is."""

    def __init__(self, *args, board_member: bool = False, **kwargs):
        super().__init__(*args, board_member=board_member, owner=False, **kwargs)


class StatementEveryForm(djforms.Form):
    """D-PAPERFEE (owner 2026-12-17): an owner on paper may ask for a paper
    statement every period even when they owe nothing."""

    statement_every_month = djforms.BooleanField(required=False)


class NoticeChoiceForm(djforms.Form):
    choice = djforms.ChoiceField(
        choices=[("email", notices.YES_LABEL), ("post", notices.NO_LABEL)],
        error_messages={"required": "Choose email or mail."},
    )


class EmailAddForm(djforms.Form):
    email = djforms.EmailField(
        label="Email address",
        max_length=254,
        widget=djforms.EmailInput(attrs={"autocomplete": "email"}),
    )
    label = djforms.CharField(
        label="Label (optional)",
        max_length=60,
        required=False,
        widget=djforms.TextInput(attrs={"placeholder": "Work, spouse..."}),
    )
    notices = djforms.BooleanField(required=False, label="Also send official notices here")


class PhoneAddForm(djforms.Form):
    phone_type = djforms.ChoiceField(label="Type", choices=PhoneType.choices)
    number = phones.form_field("Phone number", required=True, attrs={"type": "tel"})
    label = djforms.CharField(label="Label (optional)", max_length=60, required=False)


STATE_CHOICES = [(s, s) for s in services.US_STATES]


OTHER = ("other", "A different address (for example if you don't live there)")


class MailingForm(djforms.Form):
    """Where post goes: one "Same as my home's address" option per current
    home of the person (0.86.0, owner 2026-12-08; ``home-<lot id>``, plus
    plain ``home`` for one home), or a different address."""

    where = djforms.ChoiceField(
        label="Send post to",
        choices=[("home", "Same as my home's address"), OTHER],
        widget=djforms.RadioSelect,
        initial="home",
    )

    def __init__(self, *args, homes=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.homes = {str(lot.pk): lot for lot in homes}
        if len(homes) > 1:
            self.fields["where"].choices = [
                (f"home-{lot.pk}", f"Same as my home's address: {_one_line(lot)}") for lot in homes
            ] + [OTHER]

    def home(self):
        """The lot picked (several homes), or None (one home: each letter to
        the home it is about; or a different address)."""
        where = self.cleaned_data.get("where", "")
        return self.homes.get(where[5:]) if where.startswith("home-") else None

    def to_home(self) -> bool:
        return self.cleaned_data.get("where", "").startswith("home")

    street = djforms.CharField(
        label="Street address",
        max_length=200,
        required=False,
        widget=djforms.TextInput(attrs={"autocomplete": "address-line1"}),
    )
    unit = djforms.CharField(
        label="Apartment, suite or unit (optional)",
        max_length=60,
        required=False,
        widget=djforms.TextInput(attrs={"autocomplete": "address-line2"}),
    )
    city = djforms.CharField(
        label="City or town",
        max_length=80,
        required=False,
        widget=djforms.TextInput(attrs={"autocomplete": "address-level2"}),
    )
    state = djforms.ChoiceField(label="State", choices=STATE_CHOICES, initial="PA")
    zip_code = djforms.RegexField(
        label="ZIP code",
        regex=r"^[0-9]{5}(-?[0-9]{4})?$",
        required=False,
        max_length=10,
        error_messages={"invalid": "Enter a 5-digit ZIP code (or ZIP+4, like 19380-1234)."},
        widget=djforms.TextInput(attrs={"inputmode": "numeric", "autocomplete": "postal-code"}),
    )

    def clean(self):
        data = super().clean()
        if data.get("where") == "other":
            for name, message in (
                ("street", "Enter the street address."),
                ("city", "Enter the city or town."),
                ("zip_code", "Enter the ZIP code."),
            ):
                if not data.get(name) and name not in self.errors:
                    self.add_error(name, message)
        return data


SECTIONS = (
    "notices",
    "email_add",
    "phone_add",
    "mailing",
    "prefs",
    "directory",
    "resident_directory",
    "updates",
    "statement_every",
)


def _has_account(user) -> bool:
    """An owner or account contact (a tenant has no account, b068)."""
    return bool(policy.roles_for(user).groups & policy.ACCOUNT_VIEWERS)


def _tenant_only(user) -> bool:
    groups = policy.roles_for(user).groups
    return policy.TENANT in groups and not groups & policy.ACCOUNT_VIEWERS


def _is_resident(person) -> bool:
    """A household member or tenant of a home's open account who is not on
    the deed (owner 2026-12-14): offered the choice to show in the directory."""
    if person is None or _is_owner(person):
        return False
    from community.models import AccountContact, ContactKind, open_account_q
    from core.scoping import system_access

    with system_access("my profile: a resident not on the deed"):
        return (
            AccountContact.objects.active()
            .filter(
                open_account_q(),
                person=person,
                kind__in=(ContactKind.AUTHORIZED, ContactKind.TENANT),
            )
            .exists()
        )


def _is_owner(person) -> bool:
    if person is None:
        return False
    from core.scoping import system_access

    with system_access("my profile: owner on the deed"):
        return Ownership.objects.active().filter(person=person).exists()


def _connector_shown(request, user) -> bool:
    from core import features

    return features.enabled("claude_connector", request) and policy.can(user, "connector.use")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def my_profile(request):
    user = request.user
    person = Person.objects.for_user(user).filter(user=user).first()
    profile = (
        ContactProfile.objects.for_user(user).filter(person=person).first() if person else None
    )
    initial = {}
    if profile:
        initial = {f: getattr(profile, f) for f in ProfileForm.base_fields if f != "hide_details"}
        initial["hide_details"] = not profile.in_directory
        initial["resident_in_directory"] = profile.resident_in_directory
        initial["statement_every_month"] = profile.statement_every_month
        initial.setdefault("board_email_mode", profile.board_email_mode)
        initial["weekly_digest"] = "weekly" if profile.weekly_digest else "now"
    homes = services.current_homes(person) if person else []
    home_choice = "home"
    if len(homes) > 1:
        picked = profile.mail_lot_id if profile and profile.mail_to_home else None
        home_choice = f"home-{picked if picked in {h.pk for h in homes} else homes[0].pk}"
    mailing_initial = {"where": home_choice, "state": "PA"}
    if profile and profile.mail_to_home is False:
        mailing_initial = {
            "where": "other",
            "street": profile.mail_street,
            "unit": profile.mail_unit,
            "city": profile.mail_city,
            "state": profile.mail_state or "PA",
            "zip_code": profile.mail_zip,
        }
    section = request.POST.get("section", "prefs") if request.method == "POST" else ""
    if section and section not in SECTIONS:
        section = "prefs"
    posted = request.POST if request.method == "POST" else None
    forms = {
        "notices": NoticeChoiceForm(posted if section == "notices" else None),
        "statement_every": StatementEveryForm(
            posted if section == "statement_every" else None, initial=initial
        )
        if _is_owner(person)
        else None,
        "email_add": EmailAddForm(posted if section == "email_add" else None),
        # Its own ids: "Add another email" on the same page has a Label box too.
        "phone_add": PhoneAddForm(posted if section == "phone_add" else None, auto_id="phone-%s"),
        "mailing": MailingForm(
            posted if section == "mailing" else None, initial=mailing_initial, homes=homes
        ),
        "prefs": ProfileForm(
            posted if section == "prefs" else None,
            initial=initial,
            board_member=services.has_board_work(user),
            owner=_is_owner(person),
        ),
        # 0.88.0: the Owner directory and Email updates cards save on their own.
        "directory": DirectoryForm(posted if section == "directory" else None, initial=initial),
        "resident_directory": ResidentDirectoryForm(
            posted if section == "resident_directory" else None, initial=initial
        )
        if _is_resident(person)
        else None,
        "updates": UpdatesForm(
            posted if section == "updates" else None,
            initial=initial,
            board_member=services.has_board_work(user),
        ),
    }
    if section and forms[section] is None:
        raise PermissionDenied
    if section:
        form = forms[section]
        if form.is_valid():
            try:
                ok, anchor = _save(request, section, form, person)
            except services.FreshCheckNeeded as exc:
                # EXP-003: a phone-code login confirms it's them first.
                from accounts.services import fresh_check_url

                messages.info(request, str(exc))
                return redirect(fresh_check_url(request, reverse("my_profile") + "#email"))
            except services.CommunityError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, ok)
                # Opened from Getting started: back to its step (a checked
                # local address of the flow only, community.checklist).
                from community import checklist

                return redirect(checklist.flow_return(request) or reverse("my_profile") + anchor)
    return render(request, "community/my_profile.html", _context(request, person, profile, forms))


def _save(request, section: str, form, person) -> tuple[str, str]:
    user = request.user
    data = form.cleaned_data
    if section == "notices":
        # The one delivery choice (0.86.0): owners, and the household members
        # and contacts who get the account's statement; never a tenant.
        if not (_is_owner(person) or _has_account(user)):
            raise services.CommunityError("Official notices go to the owners on the deed.")
        services.record_notice_choice(
            user=user, consent=data["choice"] == "email", via="profile", request=request
        )
        return "Your choice for notices, statements and letters is saved.", "#notices"
    if section == "statement_every":
        services.update_my_profile(
            user=user,
            request=request,
            in_directory=None,
            statement_every_month=data["statement_every_month"],
        )
        if data["statement_every_month"]:
            return "Saved: you get a paper statement every time, even when you owe nothing.", (
                "#notices"
            )
        return "Saved: paper statements only when you owe something.", "#notices"
    if section == "email_add":
        if person is None:
            raise services.CommunityError("Your login is not linked to a person yet.")
        services.add_contact_method(
            person,
            kind=ContactMethodKind.EMAIL,
            value=data["email"],
            label=data["label"],
            notices=data["notices"],
            actor=user,
            request=request,
        )
        return "Email added.", "#email"
    if section == "phone_add":
        if person is None:
            raise services.CommunityError("Your login is not linked to a person yet.")
        services.add_contact_method(
            person,
            kind=ContactMethodKind.PHONE,
            value=data["number"],
            label=data["label"],
            phone_type=data["phone_type"],
            actor=user,
            request=request,
        )
        return "Phone added.", "#phone"
    if section == "mailing":
        services.set_mailing_address(
            user=user,
            to_home=form.to_home(),
            home=form.home(),
            street=data["street"],
            unit=data["unit"],
            city=data["city"],
            state=data["state"],
            zip_code=data["zip_code"],
            request=request,
        )
        return "Mailing address saved.", "#mailing"
    if section == "directory":
        if not _is_owner(person):
            raise services.CommunityError("The neighbor directory lists current owners only.")
        services.update_my_profile(user=user, request=request, **data)
        return "Directory listing saved.", "#directory"
    if section == "resident_directory":
        if not _is_resident(person):
            raise services.CommunityError(
                "Only someone living at a home but not on its deed chooses this."
            )
        services.update_my_profile(user=user, request=request, in_directory=None, **data)
        return "Directory choice saved.", "#directory"
    if section == "updates":
        services.update_my_profile(user=user, request=request, in_directory=None, **data)
        return "Email updates saved.", "#choices"
    services.update_my_profile(user=user, request=request, **data)
    return "Profile saved.", "#choices"


def _signature_card(request) -> dict:
    from core import features
    from documents import esign

    user = request.user
    if not (features.enabled("esign", request) and policy.can(user, "esign.sign")):
        return {"signature_card": False}
    return {"signature_card": True, "saved_signature": esign.adopted_for(user)}


def _context(request, person, profile, forms) -> dict:
    user = request.user
    methods = list(ContactMethod.objects.for_user(user).filter(person=person)) if person else []
    owner = _is_owner(person)
    home_address, source = services.postal_address(person) if person else ("", "none")
    old = services.old_address(person.pk, profile) if person else ""
    return {
        "forms": forms,
        "form": forms["prefs"],
        "person": person,
        "profile": profile,
        "is_owner": owner,
        "has_account": _has_account(user),
        "has_login_email": bool(user.is_active and user.email),
        # About me (0.88.0): Change my name, one's own only, for the board.
        "name_waiting": name_changes.pending_own_request(person) if person else None,
        "name_can_ask": bool(person)
        and name_changes.own_ownership(person) is not None
        and policy.can(user, "account.request_change"),
        # Sign-in and security (0.88.0): on/off chips; the pages are mfa_index's.
        "has_mfa": has_strong_authenticator(user),
        # Set a password / Change password (owner 2026-12-20).
        "has_password": user.has_usable_password(),
        "signin_methods": _signin_methods(user),
        # D-ESIGN-ART: the saved signature picture, for those who sign.
        **_signature_card(request),
        # About me (0.88.0): home, role and the photo (or initials).
        "homes": services.current_homes(person) if person else [],
        "role_words": _role_words(user, owner),
        "photo_url": _photo_url(person),
        "initials": _initials(person),
        "emails": [m for m in methods if m.kind == ContactMethodKind.EMAIL],
        "phones": [m for m in methods if m.kind == ContactMethodKind.PHONE],
        "old_methods": [m for m in methods if m.kind == ContactMethodKind.ADDRESS],
        # A texted code to enter, or the answer to one: the folded contact
        # details open on it.
        "texts_open": _texts_open(request),
        "consent": bool(profile and profile.electronic_notice_consent),
        "answered": bool(profile and profile.consent_changed_at),
        "notice_kinds": notices.NOTICE_KINDS,
        "notice_text": notices.CONSENT_TEXT,
        "yes_label": notices.YES_LABEL,
        "no_label": notices.NO_LABEL,
        **_statement_every_context(),
        "post_address": home_address,
        "post_source": source,
        "old_address": old,
        "address_check": bool(person) and services.needs_address_check(person.pk),
        "home_address": _home_address(person),
        "bouncing": _bouncing(person),
        # Only what applies to this person (b068, WD-HOME-023): the official
        # notices line is not drawn for a tenant, the finance words choice
        # only for someone who can open a page that explains them.
        "show_notices": owner or not _tenant_only(user),
        "show_finance_words": policy.can(user, "budget.view_owner")
        or policy.can(user, "finance.view"),
        # D-CONNECTOR: a board member's own Claude connector page, while the board has it on.
        "show_claude_connector": _connector_shown(request, user),
        # Arrived by the short link on a mailed letter (owner 2026-12-02).
        "from_letter": request.GET.get("from") == FROM_LETTER,
        # Appearance (D182): this login's own choice, drawn by the server.
        "appearance_modes": palettes.MODES,
        "appearance_palettes": palettes.PALETTES,
        "appearance_mode": user.theme_mode if user.theme_mode in palettes.MODE_KEYS else "system",
        "appearance_scheme": user.color_scheme if user.color_scheme in palettes.BY_KEY else "",
        "appearance_default": appearance.site_default(),
        # The help assistant's helper (D-HELPERS): this login's own pick.
        **_helper_context(request),
        # D-WEATHER-WIDGET: the weather's units, while the dashboard shows the weather.
        "units": _units_context(user),
    }


def _texts_open(request) -> bool:
    from comms import sms

    return sms.available(request) and (
        sms.NOTE_KEY in request.session or sms.pending(request.user) is not None
    )


def _units_context(user) -> dict | None:
    from community import weather_now

    if not weather_now.dashboard_on():
        return None
    return {
        "temp": user.temp_unit if user.temp_unit in dict(weather_now.TEMP_UNITS) else "f",
        "wind": user.wind_unit if user.wind_unit in dict(weather_now.WIND_UNITS) else "mph",
        "temp_choices": weather_now.TEMP_UNITS,
        "wind_choices": weather_now.WIND_UNITS,
    }


def _helper_context(request) -> dict:
    """My profile -> Your helper, while the help assistant is on for this person."""
    from comms import text_info
    from community import assistant, helpers
    from core import features

    user = request.user
    if not features.enabled(assistant.FEATURE, request) or not policy.can(
        user, assistant.PERMISSION
    ):
        return {}
    return {
        "helper_choices": helpers.picker(user),
        "helper_default": helpers.community_default(),
        "helper_own": getattr(user, "helper", ""),
        # The contact card for our texts shows the helper (D-TEXT-CHOICES).
        "card_note": text_info.card_note(request),
    }


def _signin_methods(user) -> list[tuple[str, bool]]:
    """(label, on) for the Sign-in and security card's chips: passkey,
    authenticator app, and codes by phone while the board offers them."""
    from allauth.mfa.models import Authenticator

    from accounts import phone_signin

    types = set(Authenticator.objects.filter(user_id=user.pk).values_list("type", flat=True))
    rows = [
        ("Passkey", Authenticator.Type.WEBAUTHN in types),
        ("Authenticator app", Authenticator.Type.TOTP in types),
    ]
    if phone_signin.feature_on() or phone_signin.method_of(user) is not None:
        rows.append(("Codes by phone", phone_signin.method_of(user) is not None))
    return rows


def _role_words(user, owner: bool) -> str:
    """What the person is here, in plain words (About me)."""
    roles = policy.roles_for(user)
    words = []
    if owner:
        words.append("Owner")
    elif roles.authorized_lot_ids:
        words.append("Household member")
    elif roles.groups & policy.ACCOUNT_VIEWERS:
        words.append("View-only contact")
    elif policy.TENANT in roles.groups:
        words.append("Tenant")
    if policy.BOARD in roles.groups:
        words.append("Board member")
    for group, label in (
        (policy.MANAGER, "Manager"),
        (policy.AUDITOR, "Auditor"),
        (policy.SYSADMIN, "System administrator"),
        (policy.ARC_REVIEWER, "ARC reviewer"),
    ):
        if group in roles.groups:
            words.append(label)
    return ", ".join(words)


def _photo_url(person) -> str:
    if person is None:
        return ""
    from community import profile_photo

    return reverse("profile_photo", args=[person.pk]) if profile_photo.photo_of(person.pk) else ""


def _initials(person) -> str:
    from community import profile_photo

    return profile_photo.initials(person.display_name if person else "")


def _bouncing(person) -> list[dict]:
    """The person's own addresses that bounce (D74)."""
    from comms import bounces

    return bounces.bouncing(person) if person and bounces.feature_on() else []


def _one_line(lot) -> str:
    """A home's address as a letter to it prints it, on one line."""
    return ", ".join(
        line.strip() for line in services.home_mailing_address(lot).splitlines() if line.strip()
    )


def _home_address(person) -> str:
    """The person's own home's address beside "Same as my home's address"
    when they have one home (several homes: one option each, with its
    address, 0.86.0): the address a letter to the home prints (street, then
    the community's town, state and ZIP line when it is set, 0.65.0), on one
    line."""
    homes = services.current_homes(person) if person is not None else []
    return _one_line(homes[0]) if len(homes) == 1 else ""


# --- Profile photo (owner 2026-12-08, 0.88.0) -----------------------------------------------


@login_required
@require_http_methods(["POST"])
def my_photo(request):
    """Set or remove the signed-in person's own photo (no id in the address:
    nobody sets another person's)."""
    from community import profile_photo

    try:
        if request.POST.get("action") == "remove":
            profile_photo.remove_photo(actor=request.user, request=request)
            messages.success(request, "Your photo is removed.")
        else:
            profile_photo.set_photo(request.FILES.get("photo"), actor=request.user, request=request)
            messages.success(request, "Your photo is saved.")
    except (profile_photo.PhotoError, services.CommunityError) as exc:
        messages.error(request, str(exc))
    return redirect(reverse("my_profile") + "#about")


@login_required
@never_cache
@require_http_methods(["GET"])
def profile_photo(request, pk):
    """A person's photo: to themselves, or to a directory viewer while they
    show it in the owner directory; anyone else 404. Private, never cached."""
    from django.http import FileResponse

    from community import profile_photo as photos

    if not photos.can_view(request.user, pk):
        raise Http404
    profile = photos.photo_of(pk)
    if profile is None:
        raise Http404
    try:
        stream = profile.photo.open("rb")
    except (FileNotFoundError, OSError):
        raise Http404 from None
    response = FileResponse(stream, content_type="image/jpeg")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response


# --- The short link printed on mailed letters (owner 2026-12-02) ------------------------

# The query that marks a visit from a printed letter's short link.
FROM_LETTER = "letter"


@login_required
@require_http_methods(["GET"])
def prefer_email(request):
    """``/email``, printed on mailed letters ("Prefer to get these by
    email?"): a redirect only, to the signed-in person's own How we reach
    you. Signed out, sign-in comes first (``next`` brings them back here);
    no content is shown to anyone signed out (D79)."""
    return redirect(reverse("my_profile") + f"?from={FROM_LETTER}#notices")


# --- Official notices step (D44) ----------------------------------------------------------


def _statement_every_context() -> dict:
    """The "paper statement every month" choice (D-PAPERFEE, owner
    2026-12-17: "a paper statement fee where it's charged if the HO opts to
    receive a statement by mail each month"): offered unless the board
    already mails every paper home; the fee's price on the choice itself."""
    from comms import paper_fee, paper_statements

    if paper_statements.every_paper_home():
        return {"statement_every_offered": False}
    fee = paper_fee.current()
    period = "quarter" if paper_statements.frequency() == paper_statements.QUARTERLY else "month"
    price = f" ({fee.amount} paper statement fee each)" if fee is not None else ""
    return {
        "statement_every_offered": True,
        "statement_every_label": f"Mail me a statement every {period}, even when I owe "
        f"nothing{price}",
        "paper_fee_words": paper_fee.owner_words(fee),
    }


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def notice_choice(request):
    """The one-time "Official notices" step after sign-up (and the page the
    My items to-do opens). Only for current owners on the deed, only once a
    passkey or authenticator app is set up (the MFA middleware sends anyone
    without one to enrollment first; this check repeats it), and only for the
    signed-in person: there is no id in the URL."""
    from accounts.auth import has_second_factor

    user = request.user
    if not has_second_factor(user):
        return redirect("mfa_index")
    person = Person.objects.for_user(user).filter(user=user).first()
    if not _is_owner(person) or not policy.roles_for(user).owned_lot_ids:
        raise Http404
    profile = ContactProfile.objects.for_user(user).filter(person=person).first()
    answered = bool(profile and profile.consent_changed_at)
    if request.method == "GET" and request.GET.get("chosen") == "post" and answered:
        address, _source = services.postal_address(person)
        from community.help import after_setup_url

        return render(
            request,
            "community/notice_choice_done.html",
            {"address": address, "person": person, "next_url": after_setup_url(user, request)},
        )
    if request.method == "GET" and answered:
        # Answered already (here or on My profile): never asked again.
        return redirect(reverse("my_profile") + "#notices")
    form = NoticeChoiceForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.record_notice_choice(
                user=user,
                consent=form.cleaned_data["choice"] == "email",
                via="signup",
                request=request,
            )
        except services.CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            if form.cleaned_data["choice"] == "email":
                messages.success(
                    request, "Notices, statements and letters will come to you by email."
                )
                from community.help import after_setup_url

                return redirect(after_setup_url(user, request))
            return redirect(reverse("notice_choice") + "?chosen=post")
    return render(
        request,
        "community/notice_choice.html",
        {
            "form": form,
            "notice_kinds": notices.NOTICE_KINDS,
            "notice_text": notices.CONSENT_TEXT,
            "yes_label": notices.YES_LABEL,
            "no_label": notices.NO_LABEL,
        },
    )


@login_required
def directory(request):
    policy.require(request.user, "directory.view")
    tab = request.GET.get("tab", "owners")
    context = {"tab": tab}
    if tab == "board":
        context["board"] = services.board_roster_public()
    elif tab == "committees":
        from governance.services import committee_directory

        context["committees"] = committee_directory()
    else:
        context["tab"] = "owners"
        context["entries"] = services.directory_entries(request.user)
        # Owner 2026-12-14: one card per home, its owners then its residents.
        context["houses"] = services.directory_houses(context["entries"])
    # The lot map (owner 2026-12-10): the map sits at the top of every tab
    # (owner 2026-12-13), under the same access rules as before.
    from community import lot_map
    from core import features

    if features.enabled("lot_map", request):
        context["lot_map"] = lot_map.map_for(request.user)
        context["can_name_streets"] = policy.can(request.user, "lot_map.manage")
    return render(request, "community/directory.html", context)
