from allauth.account.forms import RequestLoginCodeForm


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

    def clean(self):
        cleaned = super().clean()
        # Owner 2026-12-21 (Sign-in insights): an address with no account gets no
        # email; count it (its hash and the country, never the address).
        email = (cleaned.get("email") or "").strip().lower()
        if email and not self.errors and getattr(self, "_user", None) is None:
            _record_unknown(email)
        return cleaned


def _record_unknown(email: str) -> None:
    from accounts.models import User
    from accounts.signals import country
    from audit.models import Outcome
    from audit.services import hash_identifier, record_event
    from core.sole_board import current_request

    if User.objects.filter(email__iexact=email).exists():
        return
    request = current_request()
    record_event(
        "auth.code_unknown_email",
        request=request,
        actor=None,
        outcome=Outcome.FAILURE,
        subject_hash=hash_identifier(email),
        metadata=country(request),
    )
