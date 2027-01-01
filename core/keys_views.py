"""System status -> Keys and connections (D93): sysadmins enter, test and
remove third-party service keys in the browser; the board approves Stripe
and SimpleFIN changes. Every page is checked in this order: signed in, the role
(403 before anything else), then a fresh passkey or authenticator check for
anything that saves, decides or shows a key's last four characters.

Values are write-only: secret inputs never render a value back, POST data is
marked sensitive for error reports, and nothing here logs or audits a value."""

from __future__ import annotations

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from core import credential_checks, credentials, fresh_mfa, policy
from core.models import CredentialChange, HostTask

CONFIRM_VALUE = "keys-confirmed"

# Settings that stay on the server, and why (shown on the page; D93), with
# the in-app step that changes each since D136: the value is made on the
# server by its agent and never shown here. (url name, its argument, words).
SERVER_ONLY = (
    (
        "DJANGO_SECRET_KEY",
        "Django's secret key",
        "Signs sessions and seals secret ballots; the portal cannot start without it.",
        ("server_secret", "rotate_secret_key", "Rotate the Django secret key"),
    ),
    (
        "CREDENTIALS_KEK",
        "Key-encryption key for this page",
        "Unlocks the keys saved here, in the background worker only (never the web server). "
        "It must never be in the database it protects.",
        ("server_secret", "rotate_kek", "Rotate the key-encryption key"),
    ),
    (
        "CREDENTIALS_WEB_KEK",
        "The web server's own key-encryption key",
        "Opens only the keys the web server needs while answering a request (email, Stripe, "
        "sign-in codes, files and the like); keys only the background worker uses are never "
        "sealed under it. Rotated with the key-encryption key.",
        ("server_secret", "rotate_kek", "Rotate the key-encryption key"),
    ),
    (
        "AUDIT_HASH_KEY",
        "Audit hash key",
        "Hashes unknown sign-in addresses in the audit log and bounced addresses. It is "
        "never rotated: earlier hashes could no longer be matched.",
        None,
    ),
    (
        "DATABASE",
        "Database passwords and roles",
        "The portal needs them to reach its database at all, before it could read this page.",
        ("server_secret", "rotate_db_password", "Rotate the database passwords"),
    ),
    (
        "S3_SECRET_ACCESS_KEY",
        "File store credentials",
        "The server's own file store is made at install; Cloudflare R2's keys are saved here.",
        ("file_store", "", "File store: move files to Cloudflare R2"),
    ),
    (
        "TUNNEL_TOKEN",
        "Cloudflare tunnel token",
        "Only the tunnel container has it; the portal never sees it.",
        ("server_secret", "replace_tunnel_token", "Replace the Cloudflare tunnel token"),
    ),
    (
        "BACKUP_KEY",
        "Backup encryption key",
        "Encrypts every backup on the server; a new server needs it to open them.",
        ("recovery_kit", "", "Save it in a recovery kit"),
    ),
)


def _server_only_rows():
    rows = []
    for name, label, why, step in SERVER_ONLY:
        if name in ("DATABASE", "BACKUP_KEY"):
            is_set, visible = True, True
        elif name == "TUNNEL_TOKEN":
            is_set, visible = None, False
        elif name == "CREDENTIALS_KEK":
            # Web never holds it (D-KEYS): its public key here says it is set.
            is_set, visible = credentials.can_save() or credentials.kek_configured(), True
        elif name == "CREDENTIALS_WEB_KEK":
            is_set, visible = credentials.web_kek_configured(), True
        elif name == "DJANGO_SECRET_KEY":
            # Django reads it into settings.SECRET_KEY; there is no setting of this name.
            is_set, visible = bool(getattr(settings, "SECRET_KEY", "")), True
        else:
            is_set, visible = bool(getattr(settings, name, "")), True
        url = ""
        if step:
            url = reverse(step[0], args=[step[1]]) if step[1] else reverse(step[0])
        rows.append(
            {
                "name": name,
                "label": label,
                "why": why,
                "todo": step[2] if step else "",
                "url": url,
                "set": is_set,
                "visible": visible,
            }
        )
    return rows


def _reports_until(svc):
    if not svc.method:
        return None
    try:
        from comms import delivery

        return delivery.tail_until(svc.method)
    except Exception:  # never breaks the page
        return None


def _method_context() -> dict:
    """Which email method sends now, for the email cards (0.48.0)."""
    method = credentials.sending_method()
    return {
        "sending_method": method,
        "sending_label": credentials.method_label(method),
        "sending_ready": credentials.method_configured(method),
        "email_api_comparison": credentials.EMAIL_API_COMPARISON,
    }


def _is_backup(service) -> bool:
    """SMTP2Go's page while Amazon SES sends (comms/email_backup.py)."""
    return (
        service.method == credentials.METHOD_SMTP2GO
        and credentials.sending_method() == credentials.METHOD_SES
    )


def _can_view_change(user) -> bool:
    return policy.can(user, "system.manage_keys") or policy.can(user, "system.approve_keys")


def _bank_connections() -> list[dict]:
    """Each bank connection (D148) with its key's state and health."""
    from ledger.bankfeeds import services as bank_services

    try:
        rows = bank_services.connection_overview()
    except Exception:  # a status read never breaks the page
        return []
    for row in rows:
        row["info"] = credentials.overview(row["service"]) if row["service"] else None
    return rows


@login_required
def keys_connections(request):
    """The overview: every service, Set / Not set, who and when, pending
    changes, the bank connections (D148), and the server-only settings with
    what to do."""
    policy.require(request.user, "system.manage_keys")
    fresh = fresh_mfa.is_fresh(request)
    from ledger.bankfeeds.models import FeedProvider

    return render(
        request,
        "core/keys.html",
        {
            # A bank connection's key is shown with its connection (D148).
            "services": [
                credentials.overview(s)
                for s in credentials.SERVICES
                if s.key not in credentials.BANK_FEED_CREDENTIALS
            ],
            "bank_connections": _bank_connections(),
            "bank_providers": FeedProvider.choices,
            "can_manage_connections": policy.can(request.user, "bank_feed.manage_connections"),
            "check_value": CONFIRM_VALUE,
            "server_only": _server_only_rows(),
            "kek": credentials.can_save(),
            "fresh": fresh,
            "reveal_url": fresh_mfa.prompt_url(request, reverse("keys_connections")),
            "has_passkey": fresh_mfa.has_passkey(request.user),
            "window_minutes": fresh_mfa.window_seconds(request) // 60,
            **_method_context(),
        },
    )


def _service_form(service: credentials.Service, data=None, files=None):
    fields: dict[str, forms.Field] = {}
    for f in service.fields:
        if f.kind == credentials.SECRET:
            fields[f.name] = forms.CharField(
                label=f.label,
                required=False,
                help_text=f.help or "Leave blank to keep the saved one.",
                max_length=f.max_length,
                strip=True,
                widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "off"}),
            )
        elif f.kind == credentials.FILE:
            fields[f.name] = forms.FileField(label=f.label, required=False, help_text=f.help)
        elif f.kind == credentials.CHOICE:
            fields[f.name] = forms.ChoiceField(
                label=f.label,
                required=False,
                choices=[("", "(keep as it is)"), *f.choices],
                help_text=f.help,
            )
        elif f.kind in (credentials.GENERATED, credentials.LIST):
            continue
        else:
            fields[f.name] = forms.CharField(
                label=f.label, required=False, max_length=f.max_length, help_text=f.help
            )
    fields["confirm"] = forms.BooleanField(
        label="I am changing the association's connection to this service.", required=False
    )
    if not service.must_pass:
        fields["save_anyway"] = forms.BooleanField(
            label="Save even though the test fails (recorded and the board is told)",
            required=False,
        )
    if service.method:
        in_use = credentials.sending_method()
        fields["use_for_sending"] = forms.BooleanField(
            label="Send the portal's email this way (the sending method)",
            required=False,
            initial=in_use == service.method or not credentials.method_configured(in_use),
            help_text="Only the chosen method sends email; the others' keys are kept but unused "
            "(a saved SMTP2Go key is Amazon SES's backup).",
        )
    if service.pinned:
        fields["pin_change"] = forms.BooleanField(
            label=f"Change the pinned {service.pinned.lower()} ({credentials.pin_words()})",
            required=False,
        )
    form_class = type("ServiceKeysForm", (forms.Form,), fields)
    return form_class(data, files)


@sensitive_variables("values")
def _typed_values(service, form) -> dict:
    values: dict[str, str] = {}
    for f in service.fields:
        if f.name not in form.cleaned_data:
            continue
        raw = form.cleaned_data[f.name]
        if f.kind == credentials.FILE:
            values[f.name] = credential_checks.pem_upload_b64(raw) if raw else ""
        else:
            values[f.name] = (raw or "").strip() if isinstance(raw, str) else raw
    if values.get("INBOX_REPLY_ADDRESS"):
        # Checked before the test sends to it (refused in plain words).
        values["INBOX_REPLY_ADDRESS"] = credentials.clean_reply_address(
            values["INBOX_REPLY_ADDRESS"]
        )
    return {k: v for k, v in values.items() if v not in (None, "")}


@sensitive_post_parameters()
@login_required
def keys_service(request, service):
    """One service: enter and test its keys, save, or remove them."""
    policy.require(request.user, "system.manage_keys")
    svc = credentials.BY_KEY.get(service)
    if svc is None:
        raise Http404
    if _bank_entry_unheld(svc.key):
        raise Http404  # offered only for a bank connection that holds it (D148)
    # Kept while the person confirms it's them, never: its secrets and files
    # (core.fresh_resume; names like *_KEY or *_TOKEN are never kept either).
    request.fresh_secret_fields = [
        f.name for f in svc.fields if f.secret or f.kind == credentials.FILE
    ]
    return _keys_service(request, svc)


def _bank_entry_unheld(key: str) -> bool:
    """A bank connection's key entry no connection holds. The first
    SimpleFIN entry stays offered: saving it makes its connection."""
    if key not in credentials.BANK_FEED_CREDENTIALS or key == "simplefin":
        return False
    from ledger.bankfeeds import services as bank_services

    return bank_services.connection_for_credential(key) is None


def _bank_connection_of(key: str):
    if key not in credentials.BANK_FEED_CREDENTIALS:
        return None
    from ledger.bankfeeds import services as bank_services

    return bank_services.connection_for_credential(key)


@sensitive_post_parameters()
@login_required
def keys_bank_connections(request):
    """Add, rename or remove a bank connection (D148): sysadmins, after a
    fresh passkey or authenticator check. Its key is entered on its own card."""
    policy.require(request.user, "bank_feed.manage_connections")
    request.fresh_secret_fields = []  # a name and a provider: nothing secret
    return _keys_bank_connections(request)


@fresh_mfa.required
def _keys_bank_connections(request):
    from ledger.bankfeeds import services as bank_services
    from ledger.bankfeeds.base import BankFeedError

    if request.method != "POST":
        return redirect(reverse("keys_connections") + "#bank-connections")
    if request.POST.get("check") != CONFIRM_VALUE:
        raise PermissionDenied("keys form")
    action = request.POST.get("action", "")
    pk = request.POST.get("connection", "")
    try:
        if action == "add":
            conn = bank_services.add_connection(
                name=request.POST.get("name", ""),
                provider=request.POST.get("provider", ""),
                actor=request.user,
                request=request,
            )
            messages.success(
                request,
                f"{conn.label} added. Enter its key next: it takes effect once another board "
                "member approves it.",
            )
            return redirect("keys_service", service=conn.credential)
        conn = get_object_or_404(
            bank_services.live_connections(), pk=int(pk) if pk.isdigit() else 0
        )
        if action == "rename":
            bank_services.rename_connection(
                conn, name=request.POST.get("name", ""), actor=request.user, request=request
            )
            messages.success(request, "Connection renamed.")
        elif action == "remove":
            if request.POST.get("confirm") != "on":
                raise BankFeedError("Check the confirmation to remove the connection.")
            bank_services.remove_connection(conn, actor=request.user, request=request)
            messages.success(request, f"{conn.name} removed. Its lines and matches are kept.")
        else:
            raise Http404
    except BankFeedError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("keys_connections") + "#bank-connections")


@fresh_mfa.required
@sensitive_variables("values")
def _keys_service(request, svc):
    result = None
    form = _service_form(svc)
    if request.method == "GET":
        _prefill(request, svc, form)
    if request.method == "POST":
        action = request.POST.get("action", "")
        if request.POST.get("check") != CONFIRM_VALUE:
            raise PermissionDenied("keys form")
        if svc.key == "esign_seal":
            return _seal_action(request, svc, action)
        if svc.generated:
            return _vendor_key_action(request, svc, action)
        if action == "use" and svc.method:
            return _use_for_sending(request, svc)
        if svc.key == "offsite_backup" and action == "lock":
            return _offsite_lock_action(request, svc)
        if svc.key == "livepatch" and action in ("livepatch_on", "livepatch_off"):
            return _livepatch_action(request, svc, action)
        if action == "clear":
            if request.POST.get("confirm") != "on":
                messages.error(request, "Check the confirmation to remove the saved keys.")
            else:
                try:
                    change = credentials.clear(request.user, svc.key, request=request)
                except credentials.CredentialError as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, _cleared_words(svc, change))
            return redirect("keys_service", service=svc.key)
        form = _service_form(svc, request.POST, request.FILES)
        if form.is_valid():
            try:
                values = _typed_values(svc, form)
            except credentials.CredentialError as exc:
                messages.error(request, str(exc))
                values = None
            if values is not None:
                result = _test_and_maybe_save(request, svc, form, values, action)
                if result == "saved":
                    return redirect("keys_connections")
        form = _service_form(svc, None) if result == "saved" else _rebound(svc, request)
    return render(
        request,
        "core/keys_service.html",
        {
            "svc": svc,
            "bank_connection": _bank_connection_of(svc.key),
            "info": credentials.overview(svc),
            "form": form,
            "result": result if result != "saved" else None,
            "check_value": CONFIRM_VALUE,
            "kek": credentials.can_save(),
            "has_passkey": fresh_mfa.has_passkey(request.user),
            "approval_hours": credentials.APPROVAL_HOURS,
            "pin_wait": credentials.pin_wait_hours(),
            "pin_words": credentials.pin_words(),
            "change_rule": credentials.change_rule_words(svc),
            "needs_board": credentials.needs_board(svc, request.user)
            and (
                svc.key != credentials.STRIPE
                or credentials.stripe_step() == credentials.STRIPE_CHANGE
            )
            and (
                svc.key != credentials.INBOX or credentials.inbox_step() == credentials.INBOX_CHANGE
            ),
            # D171: the first connection and the rule for later changes, said plainly.
            # 0.87.0: the previous email provider's reports are still being read.
            "reports_until": _reports_until(svc),
            "email_backup": _is_backup(svc),
            "inbox_rule": credentials.inbox_rule_words(request.user)
            if svc.key == credentials.INBOX
            else "",
            **_method_context(),
            "seal": _seal_info() if svc.key == "esign_seal" else None,
            "default_model": _default_model() if svc.key == "ai_model" else "",
            "model_in_use": _model_in_use() if svc.key == "ai_model" else "",
            "livepatch": credential_checks.livepatch_state() if svc.key == "livepatch" else None,
            "ping": _heartbeat_status() if svc.key == "heartbeat" else None,
            "checkin": _checkin_status() if svc.key == "control_portal" else None,
            # D-KEYS: a test the background worker ran for this person.
            "worker_test": credential_checks.worker_test_shown(request.user, svc.key),
            "lock_result": _lock_result() if svc.key == "offsite_backup" else None,
        },
    )


def _heartbeat_status():
    """The outside heartbeat's last pings (0.119.0): times only, never the URL."""
    from core import heartbeat_ping

    return heartbeat_ping.status()


def _checkin_status():
    """The daily check-in with the control portal (D-CONTROL-CHECKIN): times only."""
    from core import control_checkin

    return control_checkin.status()


def _lock_result():
    """The worker's answer to the last "Turn on object lock" (D-KEYS)."""
    from django.core.cache import cache

    from core import offsite

    return cache.get(offsite.LOCK_RESULT_KEY)


def _default_model() -> str:
    from core import ai

    return ai.default_model()


def _model_in_use() -> str:
    from core import ai

    return ai.current_model()


def _cleared_words(svc, change) -> str:
    what = "going back to the default model" if svc.audit_values else "removing the keys saved here"
    if change.approvals_needed:
        return (
            f"{svc.label}: {what} waits for another board member's approval (within "
            f"{credentials.APPROVAL_HOURS} hours). The board was told."
        )
    if change.wait_hours:
        return (
            f"{svc.label}: {what} takes effect after {change.wait_hours} hours unless a board "
            "member refuses it. The board was told."
        )
    if svc.audit_values:
        return f"{svc.label}: the default model is in use now. The board was told."
    if svc.key == "payments_live":
        return "Live payments are off. The board was told."
    return (
        f"{svc.label}: the keys saved here were removed; the server's own settings apply "
        "again. The board was told."
    )


def _seal_info():
    """The document seal certificate in use (D121): public details only."""
    from documents import esign_seal

    return esign_seal.configured()


@sensitive_variables("password", "values")
def _seal_action(request, svc, action):
    """Document seal certificate (D121): make a self-signed certificate, or
    take a CA-issued one from a PKCS#12 file; its test seals a sample PDF.
    The private key is never typed back or shown."""
    from documents import esign_seal

    if request.POST.get("confirm") != "on" and action != "test":
        messages.error(request, "Check the confirmation first. Nothing was changed.")
        return redirect("keys_service", service=svc.key)
    try:
        if action == "make":
            values = esign_seal.make_self_signed()
            change = esign_seal.save_certificate(
                request.user, values, source="self_signed", request=request
            )
        elif action == "upload":
            upload = request.FILES.get("pkcs12")
            if upload is None or upload.size > esign_seal.PKCS12_MAX_BYTES:
                raise esign_seal.SealError("Choose a PKCS#12 file (.p12 or .pfx) under 50 KB.")
            password = request.POST.get("password", "")
            values = esign_seal.from_pkcs12(upload.read(esign_seal.PKCS12_MAX_BYTES + 1), password)
            change = esign_seal.save_certificate(
                request.user, values, source="pkcs12", request=request
            )
        elif action == "clear":
            change = credentials.clear(request.user, svc.key, request=request)
            messages.success(
                request,
                "Removing the certificate waits for another board member's approval."
                if change.approvals_needed
                else "The certificate was removed: signed documents are no longer sealed.",
            )
            return redirect("keys_service", service=svc.key)
        else:
            raise Http404
    except (credentials.CredentialError, esign_seal.SealError) as exc:
        messages.error(request, str(exc))
        return redirect("keys_service", service=svc.key)
    messages.success(
        request,
        "Certificate saved and waiting for another board member's approval (within "
        f"{credentials.APPROVAL_HOURS} hours)."
        if change.approvals_needed
        else "Certificate saved and in use: signed documents are sealed from now on. The board "
        "was told.",
    )
    return redirect("keys_service", service=svc.key)


def _prefill(request, svc, form) -> None:
    """After a passkey or app check that interrupted a save with a secret in
    it: the plain settings typed before, never a secret (core.fresh_resume)."""
    from core import fresh_resume

    kept = fresh_resume.take_prefill(request)
    for f in svc.fields:
        if f.secret or f.kind == credentials.FILE or f.name not in form.fields:
            continue
        if kept.get(f.name):
            form.initial[f.name] = kept[f.name][0]


def _rebound(svc, request):
    """The form again after a test: plain settings keep what was typed,
    secrets and files are never put back into the page."""
    data = request.POST.copy()
    for f in svc.fields:
        if f.secret:
            data.pop(f.name, None)
    data.pop("confirm", None)
    data.pop("save_anyway", None)
    form = _service_form(svc, data)
    form.is_valid()
    return form


@sensitive_variables("values")
def _test_and_maybe_save(request, svc, form, values, action):
    if not credentials.note_test(request.user):
        messages.error(request, "Too many tests in the last hour. Try again later.")
        return None
    from audit.services import record_event

    missing = credential_checks.needs_worker(svc.key, values)
    if missing:
        # D-KEYS: a saved key here is opened by the background worker only,
        # so the worker runs the test (the settings typed go with it, never
        # a secret) and a save needs its passed test of the same settings.
        labels = _retype_labels(svc, missing)
        if any(v for k, v in values.items() if _svc_secret(svc, k)):
            messages.error(request, f"Type the {labels} too: the test needs every key typed.")
            return None
        if action != "save":
            credential_checks.request_worker_test(request.user, svc.key, values, request=request)
            messages.info(
                request,
                f"The saved {labels} is opened by the background worker only, so it runs this "
                "test. The result shows here within a minute (reload the page).",
            )
            return None
        result = credential_checks.worker_result(request.user, svc.key, values)
        if result is None:
            messages.error(
                request,
                f"Nothing was saved: the saved {labels} is opened by the background worker "
                "only. Press Test first and wait for its result, then save the same settings "
                f"within {credential_checks.WORKER_TEST_MINUTES} minutes; or type the "
                f"{labels} again.",
            )
            return None
    else:
        result = credential_checks.run_for_person(svc.key, values)
        record_event(
            "system.credential_tested",
            actor=request.user,
            request=request,
            outcome="success" if result.ok else "failure",
            metadata={"service": svc.key, "ok": result.ok, "code": result.code},
        )
    if action != "save":
        return result
    if not form.cleaned_data.get("confirm"):
        messages.error(request, "Check the confirmation to save. Nothing was saved.")
        return result
    anyway = bool(form.cleaned_data.get("save_anyway"))
    if result.code == "format":
        messages.error(request, "Nothing was saved: " + result.words)
        return result
    if svc.key in credential_checks.PREPARE_SAVE:
        # A single-use value (a SimpleFIN Setup Token, D123) is exchanged
        # for what is stored, only now that the save is confirmed.
        try:
            values = credential_checks.prepare_save(svc.key, values)
        except credentials.CredentialError as exc:
            messages.error(request, str(exc))
            return result
        result = credential_checks.after_prepare(svc.key, values, result)
    try:
        change = credentials.save(
            request.user,
            svc.key,
            values,
            test=result,
            saved_anyway=anyway,
            pin_change=bool(form.cleaned_data.get("pin_change")),
            use_for_sending=bool(form.cleaned_data.get("use_for_sending")),
            request=request,
        )
    except credentials.CredentialError as exc:
        messages.error(request, str(exc))
        return result
    if change.approvals_needed:
        messages.success(
            request,
            f"{svc.label}: saved and waiting for the board. It takes effect once "
            + (
                f"two board members approve and {change.wait_hours} hours have passed."
                if change.kind == CredentialChange.Kind.PIN_CHANGE
                else "another board member confirms it in person with you (within "
                f"{credentials.APPROVAL_HOURS} hours); every board member was emailed now."
                if credentials.needs_in_person(change)
                else f"another board member approves it (within {credentials.APPROVAL_HOURS} "
                "hours)."
            ),
        )
    elif change.wait_hours:
        messages.success(
            request,
            f"{svc.label}: saved. It takes effect after {change.wait_hours} hours unless a board "
            "member refuses it; every board member was told.",
        )
    elif svc.key == "stripe" and credentials.live_key_held():
        from payments import providers

        messages.success(
            request,
            f"{svc.label}: saved, not in use yet. {providers.waits_words()} The board was told.",
        )
    else:
        messages.success(
            request, f"{svc.label}: saved and in use now (no restart needed). The board was told."
        )
    return "saved"


def _svc_secret(svc, name: str) -> bool:
    return any(f.name == name and f.secret for f in svc.fields)


def _retype_labels(svc, names) -> str:
    labels = [f.label for f in svc.fields if f.name in names]
    return " and ".join(labels) or "key"


def _use_for_sending(request, svc):
    """Choose this email service as the sending method (owner's report,
    0.48.0): its saved settings are tested first, then the choice is saved
    like any key change (fresh second factor, a second board member, the
    board told)."""
    if request.POST.get("confirm") != "on":
        messages.error(request, "Check the confirmation first. Nothing was changed.")
        return redirect("keys_service", service=svc.key)
    problem = credentials.method_problem(svc.method)
    if problem:
        messages.error(request, problem)
        return redirect("keys_service", service=svc.key)
    if not credentials.note_test(request.user):
        messages.error(request, "Too many tests in the last hour. Try again later.")
        return redirect("keys_service", service=svc.key)
    result = credential_checks.run_for_person(svc.key, {})
    from audit.services import record_event

    record_event(
        "system.credential_tested",
        actor=request.user,
        request=request,
        outcome="success" if result.ok else "failure",
        metadata={"service": svc.key, "ok": result.ok, "code": result.code},
    )
    if not result.ok:
        messages.error(
            request, "Not switched: the test of the saved settings failed. " + result.words
        )
        return redirect("keys_service", service=svc.key)
    try:
        change = credentials.save(
            request.user, svc.key, {}, test=result, use_for_sending=True, request=request
        )
    except credentials.CredentialError as exc:
        messages.error(request, str(exc))
        return redirect("keys_service", service=svc.key)
    if change.approvals_needed:
        messages.success(
            request,
            f"Sending through {svc.label} waits for another board member's approval (within "
            f"{credentials.APPROVAL_HOURS} hours). The board was told.",
        )
    else:
        words = (
            f"Email is now sent through {svc.label}."
            if not change.wait_hours
            else f"Email will be sent through {svc.label} after {change.wait_hours} hours, "
            "unless a board member refuses it."
        )
        messages.success(request, f"{words} The board was told.")
    return redirect("keys_service", service=svc.key)


def _push_key_action(request, svc, action):
    try:
        if action == "make":
            credentials.make_push_keys(request.user, request=request)
            messages.success(request, "Push keys made and in use. The board was told.")
        elif action == "rotate":
            credentials.make_push_keys(request.user, rotate=True, request=request)
            messages.success(
                request,
                "New push keys in use. Every device was signed off push: each person turns "
                "push on again on their device.",
            )
        elif action == "clear":
            credentials.clear(request.user, svc.key, request=request)
            messages.success(request, "The push keys made here were removed.")
        else:
            raise Http404
    except credentials.CredentialError as exc:
        messages.error(request, str(exc))
    return redirect("keys_service", service=svc.key)


def _livepatch_action(request, svc, action):
    """Ubuntu Pro / Livepatch (D136): hand the saved token to the server,
    sealed for its agent, as the livepatch_on server task; or detach
    (livepatch_off, a board member approves). The token is the worker's
    alone (D-KEYS, 2026-12-02): the worker seals it into the task."""
    from core import agent_seal, browser_ops, host_tasks

    try:
        if action == "livepatch_on":
            if not host_tasks.pro_token_saved():
                raise host_tasks.HostTaskRefused(
                    "Save the Ubuntu Pro token first (and wait for the board's approval)."
                )
            try:
                # Said now, not after the worker tried (no key, no hand-over).
                agent_seal.check_available()
            except agent_seal.SealError as exc:
                raise host_tasks.HostTaskRefused(str(exc)) from exc
            task = browser_ops.request(
                request.user,
                HostTask.Kind.LIVEPATCH_ON,
                request=request,
                confirmation=request.POST.get("confirm", ""),
            )
        else:
            task = browser_ops.request(
                request.user,
                HostTask.Kind.LIVEPATCH_OFF,
                request=request,
                confirmation=request.POST.get("confirm", ""),
            )
    except host_tasks.HostTaskRefused as exc:
        messages.error(request, str(exc))
        return redirect("keys_service", service=svc.key)
    messages.success(request, "Requested. Follow it here.")
    return redirect("host_task_detail", pk=task.pk)


def _offsite_lock_action(request, svc):
    """Off-site backups -> Turn on object lock (D136), where the provider's
    S3 API allows it; audited (state only)."""
    from audit.services import record_event
    from core import offsite

    if request.POST.get("confirm") != "on":
        messages.error(request, "Check the confirmation first. Nothing was changed.")
        return redirect("keys_service", service=svc.key)
    if not credentials.kek_configured():
        # D-KEYS: the bucket's write key is the worker's alone, so the worker
        # turns the lock on; its answer shows on this page and is audited.
        from django.core.cache import cache
        from django.db import transaction

        from core.tasks import offsite_lock_on

        cache.delete(offsite.LOCK_RESULT_KEY)
        user_id = request.user.pk
        transaction.on_commit(lambda: offsite_lock_on.defer(actor_id=user_id))
        messages.info(
            request,
            "Asked: the background worker turns object lock on (it holds the bucket's key). "
            "The result shows on this page within a minute (reload it).",
        )
        return redirect("keys_service", service=svc.key)
    try:
        state = offsite.turn_on_lock()
    except offsite.OffsiteError as exc:
        record_event(
            "system.offsite_lock_set",
            actor=request.user,
            request=request,
            outcome="failure",
            metadata={"ok": False},
        )
        messages.error(
            request,
            f"{exc}. With Cloudflare R2, add a bucket lock rule on backups/ (90 days) in the "
            "R2 dashboard instead, then run Check the off-site lock on System administration.",
        )
    else:
        record_event(
            "system.offsite_lock_set", actor=request.user, request=request, metadata={"ok": True}
        )
        messages.success(request, f"Object lock: {state}. The board was told.")
    return redirect("keys_service", service=svc.key)


def _vendor_key_action(request, svc, action):
    if request.POST.get("confirm") != "on":
        messages.error(request, "Check the confirmation first. Nothing was changed.")
        return redirect("keys_service", service=svc.key)
    if svc.key == "push":
        return _push_key_action(request, svc, action)
    try:
        if action == "make":
            credentials.make_vendor_key(request.user, request=request)
            messages.success(request, "Vendor document key made and in use. The board was told.")
        elif action == "rotate":
            credentials.make_vendor_key(request.user, rotate=True, request=request)
            messages.success(
                request,
                "New vendor document key in use; the old one opens older files until the "
                "background worker has re-encrypted them (a few minutes).",
            )
        elif action == "clear":
            credentials.clear(request.user, svc.key, request=request)
            messages.success(
                request,
                "The key made here was removed; the server's applies. It stays an older key "
                "(fallback) the next time a key is made here.",
            )
        else:
            raise Http404
    except credentials.CredentialError as exc:
        messages.error(request, str(exc))
    return redirect("keys_service", service=svc.key)


@sensitive_post_parameters()
@login_required
def keys_change(request, pk):
    """One change: what it is, its state, and the board's decision on a
    Stripe or SimpleFIN change (never by the person who made it)."""
    if not _can_view_change(request.user):
        raise PermissionDenied("system.approve_keys")
    change = get_object_or_404(CredentialChange, pk=pk)
    if request.method == "POST":
        request.fresh_secret_fields = []  # a decision: nothing secret is typed
        return _decide(request, change)
    cs = credentials.change_state(change)
    svc = credentials.BY_KEY.get(change.service)
    fresh = fresh_mfa.is_fresh(request)
    from core import conflicts
    from core.models import CredentialDecision

    can_decide = (
        policy.can(request.user, "system.approve_keys")
        and not conflicts.own_matter(request.user, change)
        and not CredentialDecision.objects.filter(change=change, by=request.user).exists()
    )
    return render(
        request,
        "core/keys_change.html",
        {
            "change": change,
            "cs": cs,
            "svc": svc,
            "names": [
                {
                    "label": credentials.FIELDS[v.name].label
                    if v.name in credentials.FIELDS
                    else v.name,
                    "secret": v.name in credentials.FIELDS and credentials.FIELDS[v.name].secret,
                    "last4": v.last4 if fresh else "",
                    "shown": v.shown,
                    "cleared": v.cleared,
                }
                for v in change.values.all()
                if v.name not in credentials.IMPLIED_NAMES
            ],
            "fresh": fresh,
            "reveal_url": fresh_mfa.prompt_url(request, request.get_full_path()),
            "can_decide": can_decide and cs.state == credentials.PENDING,
            # Until it takes effect a change can still be refused or cancelled,
            # a pin move in its waiting period too (review BUG-001, 0.44.0).
            "can_refuse": can_decide and cs.state in credentials.OPEN_STATES,
            "own": conflicts.own_matter(request.user, change),
            "can_cancel": cs.state in credentials.OPEN_STATES
            and change.requested_by_id == request.user.pk,
            "check_value": CONFIRM_VALUE,
            "pin": credentials.pin(change.service),
            # D135: a Stripe key change is confirmed in person (a tick).
            "in_person": credentials.needs_in_person(change),
        },
    )


@fresh_mfa.required
def _decide(request, change):
    decision = request.POST.get("decision", "")
    if request.POST.get("check") != CONFIRM_VALUE:
        raise PermissionDenied("keys decision")
    if decision in ("approve", "reject"):
        policy.require(request.user, "system.approve_keys")
    try:
        credentials.decide(
            request.user,
            change,
            decision,
            request=request,
            confirmed_in_person=request.POST.get("in_person") == "on",
        )
    except credentials.CredentialError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Recorded. The board was told.")
    return redirect("keys_change", pk=change.pk)
