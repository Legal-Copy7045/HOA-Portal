"""Export configuration (Settings) and Start from an exported configuration
(the Community setup wizard's first step): D-CONFIG. Compare portals: D-COMPARE.

The first two ask for a fresh passkey or authenticator check before the page opens
(the file can carry service keys). The passphrase is never stored, logged or
shown again; the response to an export is the sealed file only.
"""

from __future__ import annotations

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from community import config_transfer as transfer
from community import settings_compare, setup
from core import demo_mode, fresh_mfa, policy

_PASSWORD = forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"})


class ExportForm(forms.Form):
    passphrase = forms.CharField(
        label="Passphrase to lock the file",
        max_length=transfer.MAX_PASSPHRASE,
        strip=False,
        widget=_PASSWORD,
        help_text="At least 16 characters or 5 words. Keep it in the password manager: the "
        "file cannot be opened without it.",
    )
    again = forms.CharField(
        label="The passphrase again",
        max_length=transfer.MAX_PASSPHRASE,
        strip=False,
        widget=_PASSWORD,
    )
    include_keys = forms.BooleanField(
        label="Include the service keys (email, texts, printing and mail, reading documents)",
        required=False,
    )

    def clean(self):
        data = super().clean()
        problem = transfer.passphrase_problem(data.get("passphrase", ""), data.get("again", ""))
        if problem:
            self.add_error("passphrase", problem)
        return data


class ImportForm(forms.Form):
    file = forms.FileField(label="Configuration file")
    passphrase = forms.CharField(
        label="Its passphrase",
        max_length=transfer.MAX_PASSPHRASE,
        strip=False,
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
    )


@sensitive_post_parameters("passphrase", "again")
@login_required
def config_export(request):
    """Settings -> Export configuration: a board member or the sysadmin."""
    policy.require(request.user, transfer.EXPORT)
    # The file can carry service keys: never while viewing as a demo persona.
    demo_mode.refuse_switched(request)
    return _export_page(request)


@sensitive_variables("text")
def _export_page(request):
    """The page reads without the check (what the file holds); the form
    shows, and a POST is taken, only after a fresh passkey or app check."""
    fresh = fresh_mfa.is_fresh(request)
    if request.method == "POST" and not fresh:
        return fresh_mfa.ask(request)
    keys_allowed = transfer.may_include_keys(request.user)
    books_allowed = transfer.may_export_books(request.user)
    form = ExportForm(request.POST or None)
    if not keys_allowed:
        del form.fields["include_keys"]
    if request.method == "POST" and form.is_valid():
        try:
            text, _left_out = transfer.export(
                actor=request.user,
                passphrase=form.cleaned_data["passphrase"],
                include_keys=bool(form.cleaned_data.get("include_keys")),
                request=request,
            )
        except transfer.ConfigTransferError as exc:
            form.add_error(None, str(exc))
        else:
            response = HttpResponse(text, content_type="text/plain; charset=us-ascii")
            response["Content-Disposition"] = f'attachment; filename="{transfer.filename()}"'
            response["Cache-Control"] = "no-store"
            return response
    return render(
        request,
        "community/config_export.html",
        {
            "form": form,
            "fresh": fresh,
            "confirm_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "keys_allowed": keys_allowed,
            "books_allowed": books_allowed,
            "books_left_out": transfer.BOOKS_LEFT_OUT,
            "contents": transfer.CONTENTS if books_allowed else transfer.BASE_CONTENTS,
            "not_contents": transfer.NOT_CONTENTS,
            "key_services": _key_service_labels(),
        },
    )


def _key_service_labels() -> list[str]:
    from core import credentials

    return [credentials.BY_KEY[k].label for k in transfer.KEY_SERVICES]


@sensitive_post_parameters("passphrase")
@login_required
def setup_import(request):
    """Community setup -> Start from an exported configuration (board, a
    blank install only; refused on every request otherwise)."""
    policy.require(request.user, transfer.IMPORT)
    demo_mode.refuse_switched(request)
    return _import_page(request)


@fresh_mfa.required
def _import_page(request):
    from documents.validation import UploadRejected, check_upload

    # The books' part applies only to a file carrying the books (BUG-004):
    # the form stays open for a file without them.
    problems = transfer.blank_problems(books=False)
    books_problems = [] if problems else transfer.books_problems()
    form = ImportForm(request.POST or None, request.FILES or None)
    error = ""
    if request.method == "POST" and problems:
        # Refused on the server too, not only by hiding the form (audited).
        form = ImportForm()
        try:
            transfer.import_file(  # nosec B106 - no passphrase: refused first
                actor=request.user, raw=b"", passphrase="", request=request
            )
        except transfer.ConfigTransferError as exc:
            error = str(exc)
    elif request.method == "POST" and form.is_valid():
        uploaded = form.cleaned_data["file"]
        try:
            if uploaded.size > transfer.MAX_FILE_BYTES:
                raise transfer.ConfigTransferError(
                    "The file is too large to be a configuration file."
                )
            try:
                check_upload(uploaded, allowed={"txt"})
            except UploadRejected as exc:
                raise transfer.ConfigTransferError(str(exc)) from exc
            result = transfer.import_file(
                actor=request.user,
                raw=uploaded.read(transfer.MAX_FILE_BYTES + 1),
                passphrase=form.cleaned_data["passphrase"],
                request=request,
            )
        except transfer.ConfigTransferError as exc:
            error = str(exc)
        else:
            messages.success(request, _done_words(result))
            return redirect("setup_step", step=setup.KEYS[0])
    return render(
        request,
        "community/config_import.html",
        {
            "form": form,
            "error": error,
            "problems": problems,
            "books_problems": books_problems,
            "contents": transfer.CONTENTS,
            "not_contents": transfer.NOT_CONTENTS,
        },
    )


def _done_words(result) -> str:
    words = (
        f"The configuration was imported: {result.rules} rule{'s' if result.rules != 1 else ''}, "
        f"{result.features} feature change{'s' if result.features != 1 else ''}, the security "
        f"level ({result.security_level}) and the wording."
    )
    if result.books:
        words += (
            f" The books: {result.accounts} chart account{'s' if result.accounts != 1 else ''} "
            f"added or changed, {result.categories} categor"
            f"{'ies' if result.categories != 1 else 'y'} added or changed, "
            f"{result.coding_rules} coding rule{'s' if result.coding_rules != 1 else ''} and "
            f"{result.bank_accounts} bank account{'s' if result.bank_accounts != 1 else ''} "
            "(statement files only: set up any bank connection on Keys and connections, "
            "and enter each opening balance on Bank accounts and funds)."
        )
        if result.accounts_retired:
            words += (
                f" {result.accounts_retired} standard account"
                f"{'s' if result.accounts_retired != 1 else ''} not in the file "
                f"{'were' if result.accounts_retired != 1 else 'was'} retired."
            )
        if result.accounts_left_in_use:
            words += (
                f" {result.accounts_left_in_use} account"
                f"{'s' if result.accounts_left_in_use != 1 else ''} could not be retired "
                "because something still uses them; see Chart of accounts."
            )
    else:
        words += (
            " The file has no books section (an older file, or one exported by a login that "
            "does not see the books), so the books here are as they were: set them up on "
            "their step."
        )
    if result.auto_post_note:
        words += f" {result.auto_post_note}"
    if result.keys:
        words += f" Service keys saved on Keys and connections: {', '.join(result.keys)}."
    if result.keys_skipped:
        words += (
            f" Not taken from the file (enter them on Keys and connections): "
            f"{', '.join(result.keys_skipped)}."
        )
    if result.keys_failed:
        words += (
            " Not saved, because their test failed or could not run (enter them by hand on "
            f"Keys and connections): {', '.join(result.keys_failed)}."
        )
    if result.waiting:
        words += f" {result.waiting} change{'s' if result.waiting != 1 else ''} wait for the board."
    return words + " Now go through each step and check it."


# --- Compare portals (D-COMPARE) -------------------------------------------------------------


class CompareForm(forms.Form):
    file = forms.FileField(
        label="Settings file from the other portal",
        widget=forms.ClearableFileInput(attrs={"accept": ".txt,text/plain"}),
    )
    live = forms.ChoiceField(
        label="Which one is the live portal?",
        choices=(
            ("", "Work it out"),
            (settings_compare.HERE, "This one"),
            (settings_compare.THERE, "The other one"),
        ),
        required=False,
        help_text="Used to tell what is expected, and what is wrong, on a live or a test portal.",
    )


@login_required
def config_compare(request):
    """Settings -> Compare portals: save this portal's settings file, or set
    another portal's file beside this portal's settings. Changes nothing."""
    policy.require(request.user, settings_compare.PERMISSION)
    demo_mode.refuse_switched(request)
    saving = request.method == "POST" and request.POST.get("step") == "save"
    if saving:
        try:
            text = settings_compare.snapshot(actor=request.user, request=request)
        except settings_compare.CompareError as exc:
            messages.error(request, str(exc))
            return redirect("config_compare")
        response = HttpResponse(text, content_type="text/plain; charset=utf-8")
        name = settings_compare.filename()
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        response["Cache-Control"] = "no-store"
        return response
    form = CompareForm(request.POST or None, request.FILES or None)
    result = None
    if request.method == "POST" and form.is_valid():
        try:
            result = settings_compare.compare(
                actor=request.user,
                raw=_settings_file(form.cleaned_data["file"]),
                live=form.cleaned_data["live"],
                request=request,
            )
        except settings_compare.CompareError as exc:
            form.add_error("file", str(exc))
    return render(
        request,
        "community/config_compare.html",
        {
            "form": form,
            "result": result,
            "links": _section_links(request.user, result) if result else set(),
            "left_out": settings_compare.left_out(request.user),
            "contents": settings_compare.CONTENTS,
            "not_contents": settings_compare.NOT_CONTENTS,
        },
    )


def _settings_file(uploaded) -> bytes:
    from documents.validation import UploadRejected, check_upload

    if uploaded.size > settings_compare.MAX_FILE_BYTES:
        raise settings_compare.CompareError("The file is too large to be a settings file.")
    try:
        check_upload(uploaded, allowed={"txt"})
    except UploadRejected as exc:
        raise settings_compare.CompareError(str(exc)) from exc
    return uploaded.read(settings_compare.MAX_FILE_BYTES + 1)


def _section_links(user, result) -> set[str]:
    """The sections whose own page this person may open."""
    return {r.section.key for r in result.sections if policy.can(user, r.section.page_may)}
