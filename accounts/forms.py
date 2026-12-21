from allauth.account.forms import RequestLoginCodeForm
from django import forms
from django.contrib.auth.password_validation import (
    MinimumLengthValidator,
    get_default_password_validators,
)


class SigninCodeForm(RequestLoginCodeForm):
    """ "Email me a sign-in code" on the sign-in page (owner 2026-12-20): the page
    asks for the email once, in the field the password sign-in also reads
    (``login``), so the code request takes it from there when no ``email`` is
    sent."""

    def __init__(self, *args, **kwargs) -> None:
        data = kwargs.get("data")
        if data is not None and not data.get("email") and data.get("login"):
            data = data.copy()
            data["email"] = data["login"]
            kwargs["data"] = data
        super().__init__(*args, **kwargs)


def password_min_length() -> int:
    """The minimum from AUTH_PASSWORD_VALIDATORS, so the page states the real rule."""
    for validator in get_default_password_validators():
        if isinstance(validator, MinimumLengthValidator):
            return validator.min_length
    return 12


class AcceptInvitationForm(forms.Form):
    """The optional password on an invitation, offered only to a board, office or
    staff login (stand-in SIR-506): the first officer signs up before email works,
    and an app-only login with no password could not get back in without email.
    Owners sign up passwordless only (owner 2026-12-20)."""

    password1 = forms.CharField(
        label="Choose a password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        strip=False,
    )
    password2 = forms.CharField(
        label="Type it again",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
        strip=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.min_length = password_min_length()
        self.fields["password1"].help_text = (
            f"At least {self.min_length} characters, with capital and lower-case letters, "
            "a number and a symbol. Don't reuse a password from another site."
        )

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("password1") != cleaned.get("password2"):
            raise forms.ValidationError("The two passwords do not match.")
        return cleaned
