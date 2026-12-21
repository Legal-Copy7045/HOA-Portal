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
