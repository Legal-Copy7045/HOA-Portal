"""Setup guide (the community setup wizard) pages, decision D51.

One page per step (``community.setup.STEPS``), each saving through the same
service as the page that normally owns the setting, with the same checks,
audit events and confirmations. Board members only
(``community.manage_rules``); everyone else gets 403.
"""

from __future__ import annotations

import re

from django import forms as djforms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import NoReverseMatch, reverse
from django.views.decorators.http import require_POST

from community import forms, services, setup, site_time
from community.rule_input import (
    citation_example,
    example_value,
    is_demo_citation,
    to_stored,
    to_typed,
)
from community.rules import (
    BOOL,
    CENTS,
    DATE,
    LOWERED_LIMITS,
    TEXT,
    choice_values,
    citation_problem,
    default_of,
    group_title,
    unit_suffix,
    validate_value,
    value_display,
)
from community.services import CommunityError
from core import features, policy

# --- Rule steps --------------------------------------------------------------------------


def _citation_help(spec) -> str:
    """A1/A2: a Board's call setting's citation is optional; a law-fixed one
    already cites the statute."""
    from community.rules import LAW_CITATIONS, _general_powers_words, citation_kind

    kind = citation_kind(spec)
    if kind == "board_call":
        # Typed by a person; the step's page escapes it (templates/community/setup/step.html).
        return (
            f"Optional: the board's call under {_general_powers_words().removeprefix('the ')}. "
            "Add a resolution only if the board made one."
        )
    if kind == "law":
        return f"Optional: left empty, the law is cited ({LAW_CITATIONS[spec.key]})."
    if kind == "optional":
        return "Optional: where it comes from, if you want it on record."
    return ""


def _slug(key: str) -> str:
    return key.replace(".", "-")


def _bool_text(raw) -> str:
    return "Yes" if str(raw).strip().lower() in ("1", "true", "yes") else "No"


def _shown(spec, raw) -> str:
    """A stored value as people read it ("$75.00", "51%", "3%", "Yes")."""
    return value_display(spec, raw)


def _default_typed(spec) -> str:
    """The default as a greyed placeholder: as it would be typed for a
    percent (the % is shown after the box), as people read it otherwise."""
    from community.pa_law import guide

    raw = default_of(spec)
    if raw is None:
        g = guide(spec.key)
        raw = g.fallback if g else None
    if raw in (None, ""):
        return ""
    if unit_suffix(spec):
        return to_typed(spec, raw)
    return _shown(spec, raw)


def _default_text(spec) -> str:
    """What applies when nothing is recorded: the default or the PA law
    fallback, as people read it, or ""."""
    from community.pa_law import guide

    if default_of(spec) is not None:
        return _shown(spec, default_of(spec))
    g = guide(spec.key)
    if g and g.fallback is not None:
        return _shown(spec, g.fallback)
    return ""


class _ChoiceSet(djforms.MultipleChoiceField):
    """Tick boxes for a choice rule (D124); an empty value is ignored."""

    def to_python(self, value):
        return [v for v in super().to_python(value) if v != ""]


class RuleStepForm(djforms.Form):
    """One value and one citation field per rule of a step. Values are typed
    as on Community settings (money in dollars) and checked by the same code
    (``rule_input.to_stored``, ``rules.validate_value``)."""

    def __init__(self, specs, rows, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.specs = specs
        self.rows = rows
        self.stored: dict[str, tuple[str, str]] = {}
        for spec in specs:
            row = rows.get(spec.key)
            slug = _slug(spec.key)
            default = _default_text(spec)
            if spec.choices and spec.multiple:
                # D124: a set of choices, ticked; the default is ticked
                # until the board records its own set.
                field = _ChoiceSet(
                    required=False,
                    choices=list(spec.choices),
                    widget=djforms.CheckboxSelectMultiple,
                    help_text="Nothing checked means none."
                    + (f" Default: {default}." if default else ""),
                )
                recorded = row.value if row and row.value else (spec.default or "")
                initial = choice_values(spec, recorded)
            elif spec.choices:
                field = djforms.ChoiceField(
                    required=False,
                    choices=[
                        ("", f"Not set (default: {default})" if default else "Not set"),
                        *spec.choices,
                    ],
                )
                initial = row.value if row else ""
            elif spec.kind == BOOL:
                field = djforms.ChoiceField(
                    required=False,
                    choices=[
                        ("", f"Not set (default: {default})" if default else "Not set"),
                        ("true", spec.bool_labels[0] if spec.bool_labels else "Yes"),
                        ("false", spec.bool_labels[1] if spec.bool_labels else "No"),
                    ],
                )
                recorded = row.value if row else ""
                initial = ("true" if _bool_text(recorded) == "Yes" else "false") if recorded else ""
            else:
                attrs = {"inputmode": "decimal" if spec.kind == CENTS else "numeric"}
                if spec.kind == CENTS:
                    attrs["data-currency"] = ""  # static/js/currency.js
                if spec.kind == TEXT:
                    attrs = {}
                elif spec.kind == DATE:
                    attrs = {"type": "date"}
                # Greyed: the default that applies when left empty, else an
                # example of what goes there.
                placeholder = _default_typed(spec) or example_value(spec)
                if placeholder:
                    attrs["placeholder"] = placeholder
                field = djforms.CharField(
                    required=False, max_length=200, widget=djforms.TextInput(attrs=attrs)
                )
                initial = to_typed(spec, row.value if row else "")
            field.label = spec.shown_label + (" (dollars)" if spec.kind == CENTS else "")
            if unit_suffix(spec) and "%" not in field.label:
                field.label += " (%)"
            field.initial = initial
            self.fields[f"{slug}__value"] = field
            if default_of(spec) not in (None, ""):
                # Owner 2026-12-02: a default is accepted on purpose, never
                # by leaving a box empty (that keeps it unrecorded).
                self.fields[f"{slug}__use_default"] = djforms.BooleanField(
                    required=False, label=f"Use the default ({default})"
                )
            if not spec.cited:
                # Operational (owner 2026-12-02): no citation box; one
                # already recorded is kept as it is.
                continue
            citation = row.citation if row else ""
            demo = is_demo_citation(citation)
            self.fields[f"{slug}__citation"] = djforms.CharField(
                required=False,
                max_length=200,
                label=f"Citation for: {spec.shown_label}",
                # The demo data's "DEMO - replace" is not a citation to edit:
                # the box shows an example instead (and keeps it if left empty).
                initial="" if demo else citation,
                help_text=(
                    "The demo data has no real citation here: enter where this rule is written."
                    if demo
                    else _citation_help(spec)
                ),
                widget=djforms.TextInput(attrs={"placeholder": citation_example(spec)}),
            )

    def clean(self):
        cleaned = super().clean()
        for spec in self.specs:
            slug = _slug(spec.key)
            typed = cleaned.get(f"{slug}__value") or ""
            row = self.rows.get(spec.key)
            if spec.choices and spec.multiple:
                posted = (
                    self.data.getlist(f"{slug}__value") if hasattr(self.data, "getlist") else []
                )
                if posted and all(v == "" for v in posted):
                    # An empty value posted (not tick boxes left unticked):
                    # what is recorded stays as it is.
                    typed = row.value if row else ""
                else:
                    typed = ",".join(typed) if typed else "none"
                if typed and (
                    not (row and row.value)
                    and set(choice_values(spec, typed))
                    == set(choice_values(spec, spec.default or ""))
                    and typed != "none"
                ):
                    typed = ""  # still the default: nothing to record
            try:
                raw = to_stored(spec, typed)
                if (
                    raw == ""
                    and cleaned.get(f"{slug}__use_default")
                    and not (row and row.value != "")
                ):
                    raw = default_of(spec) or ""
                # A value saved before its limit was lowered stays until it is changed.
                kept = spec.key in LOWERED_LIMITS and raw != "" and row and raw == row.value
                value = raw if kept else validate_value(spec.key, raw)
            except ValueError as exc:
                self.add_error(f"{slug}__value", str(exc))
                continue
            if not spec.cited:
                self.stored[spec.key] = (value, row.citation if row else "")
                continue
            citation = (cleaned.get(f"{slug}__citation") or "").strip()
            if not citation and row and is_demo_citation(row.citation):
                citation = row.citation  # left empty: the demo citation stays as it was
            problem = citation_problem(
                spec.key, value, citation, silent=self._documents_silent(cleaned, spec)
            )
            if problem:
                self.add_error(f"{slug}__citation", problem)
                continue
            self.stored[spec.key] = (value, citation)
        return cleaned

    def _documents_silent(self, cleaned, spec) -> bool | None:
        """Whether the documents-are-silent answer on this very form (or, if
        it is not on this step, the recorded one) covers this setting."""
        from community.rules import SILENT_GATES

        for gate, (answer, group) in SILENT_GATES.items():
            if spec.group != group:
                continue
            posted = self.stored.get(gate)
            if posted is not None:
                return posted[0] == answer
        return None

    def changed_keys(self) -> list[str]:
        """Rules whose value or citation differs from what is recorded: only
        those are saved (and audited)."""
        out = []
        for key, (value, citation) in self.stored.items():
            row = self.rows.get(key)
            if (value, citation[:200]) != (
                (row.value if row else ""),
                (row.citation if row else ""),
            ):
                out.append(key)
        return out


def _rule_rows():
    from community.models import GoverningRule

    return {r.key: r for r in GoverningRule.objects.all()}


def _since():
    """When the last finished run ended: values changed after it are marked."""
    record = setup.last_finished()
    return record.at if record else None


def _help_parts(text: str) -> tuple[str, str]:
    """A setting's help as one line to show and the rest for "More" (owner
    2026-12-02: each field's help in one line)."""
    text = (text or "").strip()
    m = re.search(r"(?<=[.!?])\s+(?=[A-Z(])", text)
    if not m:
        return text, ""
    return text[: m.start()], text[m.end() :]


def _rule_items(form, since, proposal_errors=None):
    """Template rows for a rule step, grouped under their group headings,
    each with the governing documents' proposal for it, if any (D103)."""
    from community import docread, pa_law
    from community.rules import citation_kind, rule_origin, rules_needing_attention

    needing = {s.key for s in rules_needing_attention()}
    proposals = docread.pending()
    groups: dict[str, dict] = {}
    for spec in form.specs:
        title = group_title(spec.group)
        group = groups.setdefault(
            title, {"title": title, "note": pa_law.GROUP_NOTES.get(spec.group, ""), "rules": []}
        )
        row = form.rows.get(spec.key)
        slug = _slug(spec.key)
        short, more = _help_parts(spec.shown_help)
        group["rules"].append(
            {
                "spec": spec,
                "citation_kind": citation_kind(spec),
                "value": form[f"{slug}__value"],
                "use_default": form[f"{slug}__use_default"]
                if f"{slug}__use_default" in form.fields
                else None,
                "help_short": short,
                "help_more": more,
                "citation": form[f"{slug}__citation"] if spec.cited else None,
                "help": spec.shown_help,
                "guide": pa_law.guide(spec.key),
                "origin": rule_origin(spec.key),
                "default": _default_text(spec),
                "suffix": unit_suffix(spec),
                "needs_attention": spec.key in needing,
                "changed": bool(since and row and row.updated_at > since),
                "proposal": _proposal_view(proposals.get(spec.key), spec, row, proposal_errors),
                "current": _shown(spec, row.value)
                if row and row.value != ""
                else (_default_text(spec) or "Not set"),
            }
        )
    out = list(groups.values())
    for group in out:
        _fold_group(form, group)
    return out


# Walkthrough 0.53.0 (WT-022): a settings group is one summary line (name,
# current values, Change) that opens on tap; a group with a problem (a value
# or citation needed, a proposal from the documents waiting, an error on the
# form) starts open. Every field stays in the form, open or folded.
SUMMARY_VALUES = 3


def _fold_group(form, group) -> None:
    rules = group["rules"]
    errors = (
        any(
            r["value"].errors or (r["citation"] is not None and r["citation"].errors) for r in rules
        )
        if form.is_bound
        else False
    )
    group["attention"] = sum(1 for r in rules if r["needs_attention"] or r["proposal"])
    # B5 (0.104.0): "Use the defaults for this group" while any setting of the
    # group still stands on an unrecorded default.
    group["can_default"] = any(
        r.get("use_default") is not None and r.get("origin") == "default" for r in rules
    )
    group["open"] = bool(errors or group["attention"])
    shown = [f"{r['spec'].shown_label}: {r['current']}" for r in rules[:SUMMARY_VALUES]]
    if len(rules) > SUMMARY_VALUES:
        shown.append(f"{len(rules) - SUMMARY_VALUES} more")
    group["summary"] = "; ".join(shown)


def _proposal_view(proposal, spec, row, errors=None) -> dict | None:
    """What the page shows of one proposal: the value as people read it and
    as it would be typed, where it came from, the quote and its check."""
    if proposal is None:
        return None
    from community import docread

    errors = errors or {}
    return {
        "obj": proposal,
        "typed": to_typed(spec, proposal.value),
        "shown": _shown(spec, proposal.value),
        "is_bool": spec.kind == BOOL,
        "bool_on": _bool_text(proposal.value) == "Yes",
        "suffix": unit_suffix(spec),
        "label": spec.shown_label,
        "url": reverse(
            "document_version_download", args=[proposal.document_id, proposal.version.number]
        ),
        "same": bool(row and row.value == proposal.value),
        "high": docread.high_confidence(proposal),
        "error": errors.get(proposal.pk, ""),
    }


# --- Feature switches --------------------------------------------------------------------


def _feature_keys(step) -> list[str]:
    if step.kind == setup.FEATURES:
        return [f.key for f in features.FEATURES]
    return [k for k in step.features if k in features.BY_KEY]


def _feature_rows(request, keys, since, data=None):
    from comms import sms_helper
    from core.models import FeatureSetting

    states = features.states(request)
    stored = {f.key: f for f in FeatureSetting.objects.filter(key__in=keys)}
    rows = []
    for key in keys:
        f = features.BY_KEY[key]
        on = states.get(key, f.default)
        if data is not None:
            on = data.get(f"feature__{key}") == "on"
        row = stored.get(key)
        rows.append(
            {
                "feature": f,
                "on": on,
                "is_default": row is None,
                "changed": bool(since and row and row.updated_at > since),
                "note": sms_helper.test_note() if key == sms_helper.FEATURE else "",
            }
        )
    return rows


def _feature_groups(step, rows) -> list[dict]:
    """WT-022: the switches as folded groups, each one summary line. The
    Features step splits them into those on and those off; a step's own
    switches are one group. Every switch stays in the form."""
    if not rows:
        return []
    if step.kind == setup.FEATURES:
        parts = [
            ("Switched on", [r for r in rows if r["on"]]),
            ("Switched off", [r for r in rows if not r["on"]]),
        ]
    else:
        parts = [("Switches", rows)]
    out = []
    on = sum(1 for r in rows if r["on"])
    for title, part in parts:
        if not part:
            continue
        names = [r["feature"].label for r in part[:SUMMARY_VALUES]]
        if len(part) > SUMMARY_VALUES:
            names.append(f"{len(part) - SUMMARY_VALUES} more")
        out.append(
            {
                "title": title,
                "rows": part,
                # Out of every switch, never of this group alone: "58 of 58 on"
                # hid the five that were off (owner 2026-12-29).
                "count": f"{len(rows) - on} of {len(rows)} off"
                if title == "Switched off"
                else f"{on} of {len(rows)} on",
                "summary": ", ".join(names),
            }
        )
    return out


def _feature_changes(request, keys) -> dict[str, bool]:
    states = features.states(request)
    out = {}
    for key in keys:
        want = request.POST.get(f"feature__{key}") == "on"
        if want != states.get(key, features.BY_KEY[key].default):
            out[key] = want
    return out


def _switch_off_warnings(changes) -> list[str]:
    """The Features page's own warning for each feature being switched off."""
    from core.views import _feature_open_items, _switch_off_warning

    off = [k for k, on in changes.items() if not on]
    if not off:
        return []
    open_items = _feature_open_items()
    return [_switch_off_warning(features.BY_KEY[k], open_items.get(k)) for k in off]


# --- Status steps ------------------------------------------------------------------------


def _branding_status():
    from community.branding import current_backgrounds

    return current_backgrounds()


def _logo_status():
    from community import branding

    return branding.logo("mark")


def _people_status(user):
    from accounts.models import Invitation
    from community.models import BoardSeat, Lot, OfficeHolding, Ownership, Role, RoleAssignment

    seats = list(BoardSeat.objects.for_user(user).active().select_related("person"))
    offices = list(OfficeHolding.objects.for_user(user).active().select_related("person"))
    lots = list(Lot.objects.for_user(user))
    owned = set(Ownership.objects.for_user(user).active().values_list("lot_id", flat=True))
    roles = RoleAssignment.objects.for_user(user).active()
    return {
        "seats": seats,
        "offices": offices,
        "thin": policy.thinly_covered_actions(),
        "sysadmins": roles.filter(role=Role.SYSADMIN).count(),
        "managers": roles.filter(role=Role.MANAGER).count(),
        "pending_invitations": Invitation.objects.for_user(user).pending().count(),
        "homes": len(lots),
        "homes_without_owner": sum(1 for lot in lots if lot.pk not in owned),
        "homes_without_address": sum(1 for lot in lots if not lot.has_address),
        # D164: the board sees how many people use codes by phone, nothing more.
        "phone_signin": _phone_signin_count(),
    }


def _phone_signin_count() -> int:
    from accounts.phone_signin import count_users

    return count_users()


def _restart_window() -> dict:
    from core import restart_window

    return {
        "words": restart_window.current().words,
        "when_needed": restart_window.row().when_needed,
    }


def _backup_schedule() -> dict:
    from core import backup_schedule

    s = backup_schedule.BackupSchedule.get()
    return {
        "mode": s.mode,
        "run_at": s.run_at,
        "clock": backup_schedule.clock_words(s.run_at),
        "local": backup_schedule.counts("local", s),
        "offsite": backup_schedule.counts("offsite", s),
    }


def _server_status():
    """Where the server-side set-up stands: yes/no facts and the command a
    sysadmin runs. Never a key, and never a field to type one into (D36)."""
    from django.conf import settings

    from audit.models import AuditEvent
    from core import health, host_tasks, offsite, provider_checks
    from core.models import HostTask
    from ledger.bankfeeds import feed as bank_feed
    from payments.providers import config

    try:
        email_ok, email_detail = health._email()
    except Exception as exc:  # shown like a failed check
        email_ok, email_detail = False, f"Check failed ({type(exc).__name__})"
    try:
        email_set_up = health.email_set_up()
    except Exception:  # the line above already shows the failed check
        email_set_up = True
    test = AuditEvent.objects.filter(action="system.test_email_sent").order_by("-occurred_at")
    test = test.only("occurred_at", "metadata").first()
    stripe = config()
    last_health = HostTask.objects.filter(kind=HostTask.Kind.HEALTH_CHECK).first()
    try:
        from comms import push

        push_ready = push.configured()
    except Exception:
        push_ready = False
    try:
        from comms import usps_tracking

        usps = usps_tracking.setup_status()
    except Exception as exc:  # shown like a failed check
        usps = {"state": "failing", "text": f"Check failed ({type(exc).__name__})"}
    try:
        from comms import bounces

        bounce = bounces.setup_status()
    except Exception as exc:  # shown like a failed check
        bounce = {"state": "failing", "text": f"Check failed ({type(exc).__name__})"}
    try:
        from comms import delivery

        relay = delivery.setup_status()
    except Exception as exc:  # shown like a failed check
        relay = {"state": "failing", "provider": "", "text": f"Check failed ({type(exc).__name__})"}
    try:
        # The outbound firewall (D101), as the VM agent last reported it;
        # None away from the VM (local development, no recent report).
        egress = health._egress_firewall()
    except Exception as exc:  # shown like a failed check
        egress = (False, f"Check failed ({type(exc).__name__})")
    try:
        # Provider tests (D107): how many configured providers pass now.
        results = provider_checks.health_results()
        provider_tests = (
            {"total": len(results), "passing": sum(1 for r in results if r.ok)}
            if provider_checks.latest()
            else None
        )
    except Exception:  # shown as not run
        provider_tests = None
    from core import environment

    return {
        # The test box (D132): which environment, and what is redirected.
        "environment": environment.summary(),
        # D178: a POC install can be made the production site (Server tasks).
        "stage": getattr(settings, "DEPLOYMENT_STAGE", "local"),
        "production_offered": _production_offered(),
        # 0.119.0: the address the portal answers at and puts in emailed links.
        "address": {
            "base_url": settings.PORTAL_BASE_URL,
            "hosts": [h for h in settings.ALLOWED_HOSTS if h and h != "*"],
        },
        # D163: who a test system's mail reaches (None in production).
        "testers": _testers_status(),
        "provider_tests": provider_tests,
        "canary": bool(settings.PROVIDER_CANARY_EMAIL),
        "egress": egress,
        "relay": relay,
        # SMTP2Go or Amazon SES (0.87.0): the one-line comparison, no prices.
        "email_api_comparison": _email_api_comparison(),
        "email_ok": email_ok,
        # Full review 1228 O4: a new portal with no email service says so.
        "email_set_up": email_set_up,
        "email_detail": email_detail,
        "email_redirect": bool(settings.EMAIL_REDIRECT_ALL_TO),
        "test_email": test,
        "test_email_ok": bool(test and test.metadata.get("ok")),
        "backups": host_tasks.backups_overview(),
        "schedule": _backup_schedule(),
        "restart_window": _restart_window(),
        "offsite": offsite.configured(),
        "last_health": last_health,
        "stripe": stripe,
        "simplefin": bank_feed.configured(),
        "push": push_ready,
        "usps": usps,
        "bounce": bounce,
        "vendor_key": _vendor_key_ready(),
        "keys_split": _keys_split(),
        "sms": _sms_ready(),
        "file_store_r2": _file_store_is_r2(),
        "dr_test": _dr_test_status(),
        **_browser_ops_status(),
    }


def _testers_status():
    from comms import testmail

    try:
        summary = testmail.summary()
    except Exception:  # a status read never breaks the wizard
        return None
    return summary if summary["active"] else None


def _dr_test_status():
    """D137: the quarterly disaster recovery test, its schedule and the last
    result (words and dates only)."""
    from core import dr_test

    try:
        return dr_test.overview()
    except Exception:  # a status read never breaks the wizard
        return None


def _keys_split():
    """D-KEYS: whether the web server holds only its narrower key."""
    from core import credentials

    try:
        return credentials.split_status()
    except Exception:  # a status read never breaks the wizard
        return None


def _sms_ready() -> bool:
    from django.conf import settings

    from core import credentials

    return (credentials.get("SMS_PROVIDER") or getattr(settings, "SMS_PROVIDER", "none")) != "none"


def _browser_ops_status() -> dict:
    """D136: the recovery kit's state, the channels to the server, the
    agent's key (for typed secrets); names and states only."""
    from core import agent_seal, browser_ops, emergency_sheet, recovery_kit

    try:
        return {
            "sheet": emergency_sheet.status(ask_restored=True),
            "kit": recovery_kit.status(),
            "channels": browser_ops.server_channels(),
            "seal_ready": agent_seal.available(),
        }
    except Exception:  # a status read never breaks the wizard
        return {}


def _key_services(step_key: str) -> list[dict]:
    """Keys and connections (D93) for this step: configured or not, and
    whether saved in the portal. Never a value, never a field to type one."""
    from core import credentials

    out = []
    for key in setup.KEY_SERVICES[step_key]:
        try:
            info = credentials.status(key)
        except Exception as exc:  # shown like a failed check
            info = {
                "label": credentials.BY_KEY[key].label,
                "configured": False,
                "in_portal": False,
                "pending": False,
                "unreadable": False,
                "error": type(exc).__name__,
            }
        info["key"] = key
        out.append(info)
    return out


def _bank_connections() -> list[dict]:
    """The bank connections (D148): names, kinds and states only."""
    from ledger.bankfeeds import services as bank_services

    try:
        rows = bank_services.connection_overview()
    except Exception:  # a status read never breaks the wizard
        return []
    return [
        {
            "name": r["conn"].name,
            "kind": r["conn"].get_provider_display(),
            "configured": r["configured"],
            "pending": bool(r["status"].get("pending")),
            "ok": r["health_ok"],
            "health": r["health"],
            "accounts": r["accounts"],
        }
        for r in rows
    ]


def _vendor_key_ready() -> bool:
    """Whether the vendor document key is set (D79). Never the key."""
    from operations import vendor_crypto

    return vendor_crypto.configured()


def _file_store_is_r2() -> bool:
    """Whether uploads go to Cloudflare R2 (else the local SeaweedFS store).
    Only the endpoint's host name is read, never a key."""
    from urllib.parse import urlsplit

    from django.conf import settings

    from core import file_store

    if file_store.on_r2():  # moved from Server tasks (D136)
        return True
    options = settings.STORAGES.get("default", {}).get("OPTIONS", {})
    host = urlsplit(options.get("endpoint_url") or "").hostname or ""
    return host.endswith(".r2.cloudflarestorage.com")


def _links(request, step):
    groups = policy.roles_for(request.user).groups
    from core.navigation import allowed

    out = []
    for label, name, permission in step.links:
        if not allowed(groups, permission) or not features.url_name_enabled(name, request):
            continue
        try:
            if name == "committees":
                # The old Committees address only redirects (0.78.0): link where it lands for
                # this login, so the setup step never goes through the redirect (0.91.0 walk).
                from governance.committee_views import committees_crumb

                out.append({"label": label, "url": committees_crumb(request.user)[1]})
                continue
            out.append({"label": label, "url": reverse(name)})
        except NoReverseMatch:
            continue
    return out


# --- Pages -------------------------------------------------------------------------------


def _require(request):
    policy.require(request.user, setup.PERMISSION)


def _step_list(states, current=None):
    """The steps that are part of setup with today's features (owner
    2026-12-02: a switched-off feature's step is left out)."""
    from community.terms import term_text

    keys = setup.active_keys()
    counts = setup.step_rule_counts()
    number = 0
    out = []
    for k in keys:
        step = setup.BY_KEY[k]
        if step.kind != setup.REVIEW:
            number += 1
        out.append((k, step.section, number if step.kind != setup.REVIEW else 1))
    return [
        {
            "step": setup.BY_KEY[k],
            "part": section,
            "part_title": setup.SECTION_TITLES.get(section, "Finish"),
            "needed": setup.BY_KEY[k].needed,
            "skip": setup.BY_KEY[k].skip,
            "title": term_text(setup.BY_KEY[k].title),
            "number": place,
            "state": states.get(k, ""),
            "url": reverse("setup_step", args=[k]),
            "current": k == current,
            # B4: how many settings the step holds and how many need attention.
            "settings": counts.get(k, {}).get("settings", 0),
            "attention": counts.get(k, {}).get("attention", 0),
            "later": section not in (setup.OPENING_SECTION, setup.FINISH),
        }
        for k, section, place in out
    ]


def _section_count(section, states):
    keys = setup.section_keys(section)
    return {"done": sum(1 for k in keys if states.get(k) == "completed"), "total": len(keys)}


def setup_front() -> dict:
    """Where setup stands and every step: the front of Settings for the
    board (core.hub_views.settings_hub, WT-004)."""
    run = setup.current_run()
    done = setup.finished(run)
    states = setup.data_states(run) if run and not done else {}
    resume = next((k for k in setup.active_work_steps() if states.get(k) != "completed"), "review")
    steps = _step_list(states)
    # WD-019: the one step to show unfolded: the next to do in an open run,
    # else the first (a run not started, or a finished one is run again).
    wanted = resume if run and not done else None
    next_step = next((s for s in steps if s["step"].key == wanted), None) if wanted else None
    if next_step is None and not done:
        next_step = steps[0] if steps else None
    return {
        "run": run,
        "finished": done,
        "steps": steps,
        "next_step": next_step,
        "left": setup.steps_left(run) if run and not done else len(setup.active_work_steps()),
        # One count per part, the same words on the Settings card, the
        # dashboard card and in the wizard (0.69.0).
        "progress": setup.progress(run if run and not done else None),
        "parts": [
            {
                "key": key,
                "title": title,
                "count": _section_count(key, states),
                "steps": [s for s in steps if s["part"] == key],
                # B5: every section after the required path is "Review when ready".
                "later": key != setup.OPENING_SECTION,
            }
            for key, title, _keys in setup.SECTIONS
            if any(s["part"] == key for s in steps)
        ],
        "resume_url": reverse("setup_step", args=[resume]),
        "last": setup.last_finished(),
        "total": len(setup.active_keys()),
        "later_title": setup.LATER_TITLE,
        "later_count": sum(1 for s in steps if s["later"]),
    }


@login_required
def setup_home(request):
    """The Setup guide is the front of Settings (WT-004): the old address
    (My items, bookmarks, the steps' Back) opens it there."""
    _require(request)
    return redirect("settings_hub")


@login_required
@require_POST
def setup_start(request):
    """Start setup, or run it again after a finished run. An open run is
    continued, not replaced."""
    _require(request)
    run = setup.current_run()
    if run is None or setup.finished(run):
        run = setup.start_run(actor=request.user, request=request)
        messages.success(request, f"Setup run {run} started. Every step shows today's values.")
    return redirect("setup_step", step=setup.KEYS[0])


_SECTION = re.compile(r"§\s*(\d{4}(?:\([a-z0-9]+\))*)")


def _same_act_entry(pa: list[dict], citation: str) -> dict | None:
    """The PA Act entry whose text already cites every section of a
    68 Pa.C.S. citation (WT-013), or None."""
    if "68 Pa.C.S." not in citation:
        return None
    wanted = set(_SECTION.findall(citation))
    if not wanted:
        return None
    for entry in pa:
        if wanted <= set(_SECTION.findall(entry["text"])):
            return entry
    return None


def law_panel(step) -> dict:
    """The step's "What the law says" panel: the Pennsylvania Act's notes for
    the rule groups it shows (community/pa_law.py) and the federal and other
    PA notes for the step (community/us_law.py), or its "no specific law"
    note. Data only; each rule's own PA guidance is shown beside it."""
    from community import pa_law, us_law

    # A rule a step claims by key from another group (the 1099 threshold on
    # Vendors) brings no note of that group: the step's own notes cover it.
    groups = list(step.groups) + [
        s.group
        for s in setup.visible_rules(step.key)
        if s.group not in step.groups and not step.claims(s.key)
    ]
    pa = []
    seen_text = set()
    for group in dict.fromkeys(groups):
        text = pa_law.GROUP_NOTES.get(group)
        if text and text not in seen_text:
            seen_text.add(text)
            pa.append({"title": group_title(group), "text": text})
    notes = []
    seen_citations = set()
    for note in us_law.for_step(step.key):
        if note.citation in seen_citations:
            continue  # the same law twice in one step (WT-013)
        seen_citations.add(note.citation)
        same = _same_act_entry(pa, note.citation)
        if same is not None and "citation" not in same:
            # The Act's note already says this, citing the same sections:
            # one block, keeping the citation, "For this choice" and caveat.
            same.update(citation=note.citation, meaning=note.meaning, caveat=note.caveat)
            continue
        notes.append(note)
    return {
        "pa": pa,
        "notes": notes,
        "none": us_law.NO_SPECIFIC_LAW.get(step.key, ""),
        "footer": us_law.FOOTER,
    }


def _context(request, step, run, states, **extra):
    from community.terms import term_text

    prev, _next = setup.neighbours(step.key)
    active = setup.step_active(step.key)
    is_review = step.kind == setup.REVIEW
    if is_review:
        number, total, part = 1, 1, ""
    else:
        number, total, part = setup.position(step.key)

    return {
        "law": law_panel(step),
        "step": step,
        "title": term_text(step.title),
        "heading": setup.heading(step.key, term_text(step.title)),
        "intro": term_text(step.intro),
        "number": number,
        "total": total,
        "percent": round(number * 100 / total) if active else 0,
        "part": part,
        "part_title": setup.SECTION_TITLES.get(part, ""),
        "needed": step.needed,
        "needed_tag": setup.NEEDED_TAG,
        "skip_note": step.skip,
        "progress": setup.progress(run if run and not setup.finished(run) else None),
        # Owner 2026-12-02: a step of a switched-off feature is not part of
        # setup; opened directly it says so and offers its switch.
        "active": active,
        "off_features": [features.BY_KEY[k].label for k in step.requires if k in features.BY_KEY]
        if not active
        else [],
        "step_list": _step_list(states, current=step.key),
        "prev_url": (
            reverse("setup_step", args=[prev]) if prev else reverse("settings_hub") + "#setup"
        ),
        "run": run,
        "state": states.get(step.key, ""),
        "links": _links(request, step),
        # D171: the association inbox's first connection and its later changes.
        "key_rule": _key_rule(request, step),
        **extra,
    }


def _key_rule(request, step) -> str:
    if step.key != "inbox":
        return ""
    from core import credentials

    return credentials.inbox_rule_words(request.user)


def _go_next(step_key):
    _prev, nxt = setup.neighbours(step_key)
    if setup.BY_KEY[step_key].needed and nxt and not setup.BY_KEY[nxt].needed:
        # B5 (0.104.0): the required path ends at Review; the steps after it
        # are reviewed when ready, from the Setup guide's list.
        nxt = "review"
    return redirect("setup_step", step=nxt or "review")


@login_required
def setup_step(request, step):
    _require(request)
    if step not in setup.BY_KEY:
        raise Http404
    s = setup.BY_KEY[step]
    run = setup.current_run()
    states = setup.data_states(run) if run and not setup.finished(run) else {}
    if s.kind == setup.REVIEW:
        return _review(request, s, run, states)
    if request.method == "POST" and s.kind == setup.DOCUMENTS and request.POST.get("docs_action"):
        return _documents_action(request, s, run, states)
    if request.method == "POST" and request.POST.get("proposal_action"):
        return _proposal_action(request, s, run, states)
    if request.method == "POST" and request.POST.get("action") == "skip":
        setup.record_step(step, skipped=True, actor=request.user, request=request)
        messages.info(request, f"Skipped for now: {s.title}. It stays on the list.")
        return _go_next(step)
    since = _since()
    data = request.POST if request.method == "POST" else None
    group_defaults = (data.get("group_defaults") or "").strip() if data is not None else ""
    if group_defaults:
        data = _with_group_defaults(data, step, group_defaults)

    # Each kind of step: build the form(s), and on POST save through the
    # owning service. A response means "show this" (errors, a confirmation).
    profile_form = rule_form = area_form = None
    if s.kind == setup.PROFILE:
        profile_form = _profile_form(data)
    specs = (
        setup.visible_rules(step)
        if s.kind in (setup.RULES, setup.SECURITY, setup.PEOPLE) and setup.step_active(step)
        else []
    )
    if specs:
        rule_form = RuleStepForm(specs, _rule_rows(), data)
    if step == "common_areas":
        area_form = _area_form(data)
        if request.method == "POST":
            response = _area_in_use(request, s)
            if response is not None:
                return response
    feature_keys = _feature_keys(s)

    if request.method == "POST" and s.kind == setup.SECURITY:
        response = _save_security_level(request, s)
        if response is not None:
            return response
    if request.method == "POST":
        response = _save(
            request, s, profile_form, rule_form, area_form, feature_keys, run, states, since
        )
        if response is not None:
            return response
        if group_defaults:
            # The group's defaults are recorded; the step stays open.
            messages.success(request, f"Saved the defaults for: {group_defaults}.")
            return redirect("setup_step", step=step)
        run = setup.record_step(step, actor=request.user, request=request)
        messages.success(request, f"Saved: {s.title}.")
        return _go_next(step)

    return _render_step(request, s, run, states, since, profile_form, rule_form, area_form)


def _with_group_defaults(data, step_key, group_title_shown):
    """B5 (0.104.0): the posted step with "Use the default" ticked for every
    setting of one group that is still empty and has a default. A setting the
    documents govern is ticked only when it has a citation (recorded or typed),
    so the button never trips the citation check; it stays flagged instead.
    The save itself is the step's ordinary save (same checks and audit)."""
    from community.rules import needs_citation

    rows = _rule_rows()
    data = data.copy()
    for spec in setup.visible_rules(step_key):
        if group_title(spec.group) != group_title_shown or default_of(spec) in (None, ""):
            continue
        slug = _slug(spec.key)
        row = rows.get(spec.key)
        if (row and row.value != "") or (data.get(f"{slug}__value") or "").strip():
            continue
        citation = (data.get(f"{slug}__citation") or "").strip() or (row.citation if row else "")
        if needs_citation(spec) and not citation:
            continue
        data[f"{slug}__use_default"] = "on"
    return data


AREA_PLACEHOLDERS = {
    "name": "e.g. Pond and walking path",
    "notes": "e.g. Mowed by the landscaper April to October; the gate key is with the manager.",
}


def _area_form(data):
    """The optional "Add a common area" fields. No browser "required": the
    step saves with no area added (and with no areas at all)."""
    form = forms.CommonAreaForm(data, prefix="area", use_required_attribute=False)
    for name, text in AREA_PLACEHOLDERS.items():
        form.fields[name].widget.attrs["placeholder"] = text
    form.fields["name"].required = False  # checked only when an area is being added
    return form


def _area_in_use(request, s):
    """The Remove / Put back buttons beside each area: the area is taken out
    of use or put back (never deleted: its bookings and history stay), then
    the step shows again."""
    from community.models import CommonArea

    for field, in_use in (("area_remove", False), ("area_restore", True)):
        pk = (request.POST.get(field) or "").strip()
        if not pk:
            continue
        if not pk.isdigit():
            raise Http404
        area = CommonArea.objects.filter(pk=int(pk)).first()
        if area is None:
            raise Http404
        try:
            services.set_common_area_in_use(
                area=area, in_use=in_use, actor=request.user, request=request
            )
        except CommunityError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"{area.name} put back in use."
                if in_use
                else f"{area.name} removed: no longer offered or bookable. Its history is kept.",
            )
        return redirect("setup_step", step=s.key)
    return None


def _render_step(
    request,
    s,
    run,
    states,
    since,
    profile_form,
    rule_form,
    area_form,
    data=None,
    status=200,
    docs_form=None,
    docs_error="",
    proposal_errors=None,
):
    from community.models import CommonArea, CommunityProfile

    extra = {
        "profile_form": profile_form,
        "rule_form": rule_form,
        "rule_groups": _rule_items(rule_form, since, proposal_errors)
        if rule_form is not None
        else [],
        "area_form": area_form,
        "feature_rows": _feature_rows(request, _feature_keys(s), since, data),
        "since": since,
    }
    extra["feature_groups"] = _feature_groups(s, extra["feature_rows"])
    if s.kind == setup.PROFILE:
        profile = CommunityProfile.get()
        extra["profile_changed"] = bool(since and profile.updated_at > since)
    if s.key == "common_areas":
        extra["areas"] = CommonArea.objects.all()
    if s.key == "homes":
        extra["homes"] = setup.homes_check()
    if s.key == "committees":
        from governance.models import Committee

        extra["committee_rows"] = list(
            Committee.objects.filter(active=True).select_related("budget_category")
        )
    if s.kind == setup.BRANDING:
        extra["backgrounds"] = _branding_status()
        extra["logo"] = _logo_status()
    if s.kind == setup.PEOPLE:
        extra["people"] = _people_status(request.user)
    if s.kind == setup.SECURITY:
        extra["security"] = _security_status()
    if s.kind == setup.SERVER or s.key == "payments":
        extra["server"] = _server_status()
    if s.key == "notices":
        extra["sms_ready"] = _server_status()["sms"]
    if s.key in setup.KEY_SERVICES:
        extra["key_services"] = _key_services(s.key)
    if s.key in setup.BANK_CONNECTION_STEPS:
        extra["bank_connections"] = _bank_connections()
    if s.key == "books":
        # D138: the official reporting basis, changed on its own page by two
        # board members (never one of this step's rule boxes).
        from ledger.books import basis as books_basis

        extra["reporting_basis"] = books_basis.years()
    extra["has_proposals"] = any(
        r["proposal"] for group in extra["rule_groups"] for r in group["rules"]
    )
    # B5: the step's proposals whose words were found in the documents, for
    # "Accept every proposal that matches the documents" (docread.confirm_shown
    # checks each again).
    extra["matching_proposals"] = [
        r["proposal"]["obj"].pk
        for group in extra["rule_groups"]
        for r in group["rules"]
        if r["proposal"] and r["proposal"]["high"]
    ]
    if s.kind == setup.DOCUMENTS:
        extra["docs"] = _documents_status(request, docs_form, docs_error, proposal_errors)
    return render(
        request,
        "community/setup/step.html",
        _context(request, s, run, states, **extra),
        status=status,
    )


def _security_status() -> dict:
    """D111/D112: the level in force, its presets, a lowering waiting, and
    initial setup mode."""
    from core import approval_rules, security_level, setup_mode

    level = security_level.current()
    return {
        "level": level,
        "label": security_level.label(level),
        "levels": [(k, security_level.LABELS[k]) for k in security_level.LEVELS],
        "presets": security_level.PRESET_WORDS,
        "rules": approval_rules.summary(),
        "pending": security_level.pending_lowering(),
        "setup_mode": setup_mode.status(),
    }


def _save_security_level(request, s):
    """The level chosen on the step: raised at once, or a lowering proposed
    (core.security_level). Same choice as the level stays; the step saves."""
    from core import security_level

    level = (request.POST.get("level") or "").strip()
    if not level or level == security_level.current():
        return None
    try:
        outcome, _row = security_level.change(level=level, actor=request.user, request=request)
    except security_level.SecurityLevelError as exc:
        messages.error(request, str(exc))
        return redirect("setup_step", step=s.key)
    if outcome == "raised":
        messages.success(request, f"Security level raised to {security_level.label()}.")
    elif security_level.current() == level:
        messages.success(
            request, f"Security level lowered to {security_level.label()} (setup mode)."
        )
    else:
        messages.info(
            request,
            "Lowering the security level was proposed: a second board member agrees, then it "
            "takes effect after the notice on Approval rules (24 hours to start with).",
        )
    return None


# --- Saving ------------------------------------------------------------------------------

LETTER_FIELDS = services.LETTER_FIELDS


class CommunityDetailsForm(forms.ProfileForm):
    """The community profile plus the letter lines (Letters and certificates)."""

    letterhead = djforms.CharField(
        required=False,
        max_length=3000,
        widget=djforms.Textarea(attrs={"rows": 4}),
        label="Letterhead",
        help_text="Lines at the top of letters and statements; the first line is the heading, "
        "e.g. the association's name, c/o the manager, address, email.",
    )
    remit_to = djforms.CharField(
        required=False,
        max_length=3000,
        widget=djforms.Textarea(attrs={"rows": 3}),
        label="Where owners mail checks",
        help_text="The mailing address printed on statements and the payment slip.",
    )
    letter_contact = djforms.CharField(
        required=False,
        max_length=200,
        label="Contact line used in letters",
        help_text="How owners reach accounting, e.g. the management office's email and phone.",
    )
    letter_signature = djforms.CharField(
        required=False,
        max_length=3000,
        widget=djforms.Textarea(attrs={"rows": 3}),
        label="Signature block",
        help_text="e.g. the association, by its managing agent.",
    )

    @property
    def legal_name_note(self) -> str:
        """0.89.0: legal documents head the page with the legal name."""
        from core import pdf

        return pdf.legal_name_note()

    # A greyed example in every box, so each says what goes there (fictional).
    PLACEHOLDERS = {
        "legal_name": "e.g. Maple Hollow Homeowners Association",
        "fiscal_year_start_month": "e.g. 1 (January)",
        "signin_help_contact": "e.g. board@example.org or (555) 010-0142",
        "welcome_message": "e.g. Welcome to the portal. The annual meeting is on May 12.",
        "arc_form_return_to": "e.g. Maple Hollow HOA, c/o Example Management, PO Box 100, "
        "Anytown PA 17000",
        "arc_form_conditions": "e.g. Work starts only after written approval and follows the "
        "approved plans.",
        "letterhead": "e.g. Maple Hollow Homeowners Association\nc/o Example Management\n"
        "PO Box 100, Anytown PA 17000",
        "remit_to": "e.g. Maple Hollow HOA\nPO Box 100\nAnytown, PA 17000",
        "home_town_line": "e.g. Anytown, PA 17000",
        "letter_contact": "e.g. accounts@example.org, (555) 010-0100",
        "letter_signature": "e.g. Maple Hollow Homeowners Association\nby Example Management, "
        "its managing agent",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name, text in self.PLACEHOLDERS.items():
            if name in self.fields:
                self.fields[name].widget.attrs["placeholder"] = text


PROFILE_FIELDS = (
    "legal_name",
    "fiscal_year_start_month",
    "time_zone",
    "short_name",
    "welcome_message",
    "arc_form_return_to",
    "arc_form_conditions",
    "signin_help_contact",
    "home_town_line",
)


def _profile_form(data):
    from community.models import CommunityProfile

    if data is not None:
        return CommunityDetailsForm(data)
    profile = CommunityProfile.get()
    initial = {f: getattr(profile, f) for f in PROFILE_FIELDS + LETTER_FIELDS}
    initial["time_zone"] = site_time.name()  # blank means the server's zone
    return CommunityDetailsForm(initial=initial)


def _dues_default():
    from ledger.services import dues_default_effective

    return dues_default_effective()


def _save(request, s, profile_form, rule_form, area_form, feature_keys, run, states, since):
    from community.models import CommunityProfile
    from community.views import _big_dues_change

    def again(status=200):
        return _render_step(
            request,
            s,
            run,
            states,
            since,
            profile_form,
            rule_form,
            area_form,
            data=request.POST,
            status=status,
        )

    valid = True
    for form in (profile_form, rule_form):
        if form is not None and not form.is_valid():
            valid = False
    adding_area = area_form is not None and (request.POST.get("area-name") or "").strip()
    if area_form is not None and not adding_area:
        # Adding an area is optional: an empty one is not an error.
        area_form = _area_form(None)
    if adding_area and not area_form.is_valid():
        valid = False
    if not valid:
        return again()

    changes = _feature_changes(request, feature_keys)
    changed_rules = rule_form.changed_keys() if rule_form is not None else []

    # EXP-004: a sign-in feature (codes by phone) needs a fresh passkey or
    # app check before anything on the step is saved.
    if any(features.needs_fresh_check(k, request) for k in changes) or any(
        features.needs_fresh_to_turn_on(k, request) for k, on in changes.items() if on
    ):
        from core import fresh_mfa

        messages.info(request, str(features.FreshCheckNeeded()))
        return fresh_mfa.resume_prompt(request, reverse("setup_step", args=[s.key]))
    # D184 follow-up: a privacy setting (who sees a household's private
    # requests) needs the same fresh check before anything is saved.
    if any(k in services.FRESH_CHECK_RULES for k in changed_rules):
        from core import fresh_mfa

        if not fresh_mfa.is_fresh(request):
            return fresh_mfa.ask(request, reverse("setup_step", args=[s.key]))

    # Two-step confirmations, as on Community settings and Features.
    if request.POST.get("confirm") != "yes":
        dues = None
        if "dues.monthly_cents" in changed_rules:
            value, citation = rule_form.stored["dues.monthly_cents"]
            dues = _big_dues_change({"key": "dues.monthly_cents", "value": value})
        warnings = _switch_off_warnings(changes)
        if dues or warnings:
            return render(
                request,
                "community/setup/confirm.html",
                {
                    "step": s,
                    "dues": dues,
                    "warnings": warnings,
                    "post": [
                        (k, v)
                        for k in request.POST
                        if k not in ("csrfmiddlewaretoken", "confirm")
                        for v in request.POST.getlist(k)
                    ],
                    "back_url": reverse("setup_step", args=[s.key]),
                },
            )

    notes = []  # said only once everything is saved (SIR-1511)
    try:
        with transaction.atomic():
            if profile_form is not None:
                cleaned = profile_form.cleaned_data
                profile = CommunityProfile.get()
                zone_before = site_time.name()
                shown = {f: getattr(profile, f) for f in PROFILE_FIELDS}
                shown["time_zone"] = zone_before
                if any(
                    shown[f] != (cleaned[f] or (zone_before if f == "time_zone" else cleaned[f]))
                    for f in PROFILE_FIELDS
                ):
                    services.update_profile(
                        actor=request.user,
                        request=request,
                        **{f: cleaned[f] for f in PROFILE_FIELDS},
                    )
                zone_notice = site_time.change_notice(zone_before, site_time.name())
                if zone_notice:
                    notes.append((messages.WARNING, zone_notice))
                letters = {f: cleaned[f] for f in LETTER_FIELDS}
                if any((getattr(profile, f) or "") != (letters[f] or "").strip() for f in letters):
                    services.update_letter_settings(actor=request.user, request=request, **letters)
            for key in changed_rules:
                value, citation = rule_form.stored[key]
                row = rule_form.rows.get(key)
                result = services.set_rule(
                    key=key,
                    value=value,
                    citation=citation,
                    notes=row.notes if row else "",
                    actor=request.user,
                    request=request,
                    # D149: a new monthly {term} starts next month (this
                    # month while none is in effect).
                    effective_month=_dues_default() if key == "dues.monthly_cents" else None,
                )
                if note := getattr(result, "auto_post_note", ""):
                    notes.append((messages.INFO, note))
                if result is not None and not hasattr(result, "citation"):
                    # A loosened control or a longer confirm window waits.
                    from core import rule_guard

                    notes.append((messages.INFO, rule_guard.proposal_words(result)))
            if adding_area:
                services.save_common_area(
                    actor=request.user, request=request, **area_form.cleaned_data
                )
            for key, on in changes.items():
                waiting = features.set_feature(key, on, actor=request.user, request=request)
                if waiting is not None:
                    words = (
                        f"{features.BY_KEY[key].label} goes on once another board member "
                        "agrees (it is in their My items)."
                    )
                    notes.append((messages.INFO, words))
    except features.FreshCheckNeeded as exc:
        # The check went stale after the one above (#456): nothing was saved,
        # and what was typed is kept for after it.
        from core import fresh_mfa

        messages.info(request, str(exc))
        return fresh_mfa.resume_prompt(request, reverse("setup_step", args=[s.key]))
    except CommunityError as exc:
        form = profile_form or rule_form or area_form
        if form is not None:
            form.add_error(None, str(exc))
        else:
            messages.error(request, str(exc))
        return again()
    for level, words in notes:
        messages.add_message(request, level, words)
    return None


# --- Review ------------------------------------------------------------------------------


def _review_rows(request):
    """Every decision, step by step, with flags for defaults, missing values
    and missing citations."""
    from community.models import CommunityProfile, GoverningRule
    from community.rules import rule_origin, rules_needing_attention
    from community.terms import term_text

    rows = {r.key: r for r in GoverningRule.objects.all()}
    needing = {s.key for s in rules_needing_attention()}
    assigned = setup.assign_rules()
    profile = CommunityProfile.get()
    states_ = features.states(request)
    from core.models import FeatureSetting

    stored_features = set(FeatureSetting.objects.values_list("key", flat=True))
    out = []
    for s in setup.STEPS:
        if s.kind == setup.REVIEW or not setup.step_active(s.key, states_):
            continue  # a switched-off feature's step is not part of setup
        lines = []
        if s.kind == setup.PROFILE:
            for field, label in (
                ("legal_name", "Legal name"),
                ("letterhead", "Letterhead"),
                ("remit_to", "Where owners mail checks"),
                ("letter_contact", "Contact line used in letters"),
                ("home_town_line", "Town, state and ZIP for the homes"),
                ("signin_help_contact", "Sign-in help contact"),
                ("short_name", "Short name"),
                ("time_zone", "Time zone"),
            ):
                value = (getattr(profile, field) or "").strip()
                if field == "time_zone":
                    value = site_time.name()
                lines.append(
                    {
                        "label": label,
                        "value": value.splitlines()[0] if value else "",
                        "flag": "" if value else "Missing",
                    }
                )
        if s.kind == setup.DOCUMENTS:
            from community import docread

            listed = docread.sources()
            for kind, label in DOC_KINDS:
                if kind == docread.AMENDMENT:
                    continue
                document = listed.single.get(kind)
                lines.append(
                    {
                        "label": label,
                        "value": document.title if document else "",
                        "flag": "" if document else "Not listed",
                    }
                )
            waiting = len(docread.pending())
            if waiting:
                lines.append(
                    {
                        "label": "Proposals from the documents not yet confirmed or rejected",
                        "value": str(waiting),
                        "flag": "Waiting",
                    }
                )
        if s.kind == setup.SECURITY:
            from core import security_level

            lines.append({"label": "Security level", "value": security_level.label(), "flag": ""})
        for spec in assigned.get(s.key, []):
            if not setup.rule_active(spec, states_):
                continue
            row = rows.get(spec.key)
            origin = rule_origin(spec.key)
            raw = row.value if row and row.value != "" else None
            if origin == "recorded":
                flag = "No citation" if spec.key in needing else ""
                value = _shown(spec, raw)
            elif origin == "default":
                flag = "Default, no citation" if spec.key in needing else "Default"
                value = _shown(spec, default_of(spec))
            elif origin == "pa_law":
                flag = "PA law fallback"
                value = _default_text(spec)
            else:
                flag, value = "Not set", ""
            lines.append(
                {
                    "label": term_text(spec.label),
                    "value": value,
                    # Owner 2026-12-02: a citation only for governing settings.
                    "citation": (row.citation if row else "") if spec.cited else "",
                    "flag": flag,
                }
            )
        if s.kind == setup.FEATURES:
            # The features in use, once; those not in use are listed once
            # at the end of the review (owner 2026-12-02).
            on = [f.label for f in features.FEATURES if states_.get(f.key, f.default)]
            lines.append(
                {
                    "label": "In use",
                    "value": ", ".join(on),
                    "flag": "" if stored_features else "Default",
                }
            )
        out.append({"step": s, "title": term_text(s.title), "lines": lines})
    return out


# Flags that only say a value is the default or the PA law fallback: worth a
# look, shown with the step's settings, but not a reason to list the step as
# unfinished (WT-022).
SOFT_FLAGS = frozenset({"Default", "PA law fallback"})


def _is_problem(flag: str) -> bool:
    return bool(flag) and flag not in SOFT_FLAGS


def _review(request, s, run, states):
    from core import policy as core_policy
    from core import recovery_kit

    if request.method == "POST":
        # The last step (D136, owner 2026-11-29): setup ends only once a
        # recovery kit is saved or "I'll do this later" is ticked.
        ok, why = recovery_kit.setup_may_end()
        if not ok and request.POST.get("defer_kit") == "on":
            recovery_kit.defer(request.user, request=request)
            ok = True
        if not ok:
            messages.error(request, why)
            return redirect(reverse("setup_step", args=["review"]) + "#review-recovery-kit")
        run = setup.finish_run(actor=request.user, request=request)
        messages.success(
            request,
            f"The Setup guide is finished (run {run}). Run it again at any time from Settings.",
        )
        return redirect(reverse("settings_hub") + "#setup")
    sections = _review_rows(request)
    for section in sections:
        section["state"] = states.get(section["step"].key, "")
        section["url"] = reverse("setup_step", args=[section["step"].key])
        # D100 (WT-021): a step's lines fold away unless one is flagged or
        # the step was skipped, so the review is a short list of steps.
        section["flags"] = sum(1 for line in section["lines"] if line["flag"])
        section["open"] = bool(section["flags"]) or section["state"] == "skipped"
        # WT-022 (0.54.0): what needs attention comes first, each with its
        # step's link; a finished step with nothing to fix folds into "Done
        # (N)". A plain default is not a problem by itself (it is still
        # shown, flagged, under the step's other settings).
        section["problems"] = [ln for ln in section["lines"] if _is_problem(ln["flag"])]
        section["others"] = [ln for ln in section["lines"] if not _is_problem(ln["flag"])]
        section["attention"] = bool(section["problems"]) or (
            section["state"] != "completed" and not section["step"].optional
        )
    flagged = sum(1 for sec in sections for line in sec["lines"] if line["flag"])
    # Owner 2026-12-02: one short "Needs attention" list at the top, each item
    # linking to its step; the sections follow in the order of the steps.
    needs = []
    for sec in sections:
        why = []
        if sec["state"] != "completed" and not sec["step"].optional:
            why.append("skipped" if sec["state"] == "skipped" else "not done yet")
        if sec["problems"]:
            n = len(sec["problems"])
            why.append(f"{n} setting{'s' if n != 1 else ''} to check")
        if why:
            needs.append({"url": sec["url"], "step": sec["title"], "label": ", ".join(why)})
    states_ = features.states(request)
    not_in_use = [f.label for f in features.FEATURES if not states_.get(f.key, f.default)]
    return render(
        request,
        "community/setup/review.html",
        _context(
            request,
            s,
            run,
            states,
            sections=sections,
            needs=needs,
            not_in_use=not_in_use,
            homes=setup.homes_check(),
            attention=[sec for sec in sections if sec["attention"]],
            done=[sec for sec in sections if not sec["attention"]],
            flagged=flagged,
            finished=setup.finished(run),
            not_done=[
                sec for sec in sections if sec["state"] != "completed" and not sec["step"].optional
            ],
            kit=recovery_kit.status(),
            can_make_kit=core_policy.can(request.user, "system.run_task"),
            mail_hold=_mail_hold(),
        ),
    )


def _production_offered() -> bool:
    from core import make_production

    try:
        return make_production.offered()
    except Exception:  # shown as not offered
        return False


def _mail_hold():
    """The pre-launch message hold (D173) for the Review step: counts only."""
    from comms import mailhold

    try:
        return mailhold.status()
    except Exception:  # never breaks the page
        return None


# --- Governing documents (D103) ----------------------------------------------------------

DOC_KINDS = (
    ("declaration", "Declaration (covenants)"),
    ("bylaws", "Bylaws"),
    ("rules", "Rules and Regulations"),
    ("amendment", "Amendment"),
)


class GoverningUploadForm(djforms.Form):
    """Upload one governing document. The file goes through the document
    library's own checks (documents.services): type by content, size, malware
    scan, private storage, versions."""

    kind = djforms.ChoiceField(choices=DOC_KINDS, label="Which document")
    file = djforms.FileField(label="File (PDF, Word or plain text)")
    title = djforms.CharField(
        required=False,
        max_length=200,
        label="Title in the library (optional)",
        widget=djforms.TextInput(attrs={"placeholder": "e.g. Declaration of Covenants (2004)"}),
    )
    board_only = djforms.BooleanField(
        required=False,
        label="Board only for now",
        help_text="Otherwise it is filed in Governing documents, which every owner can read "
        "(recorded governing documents are public).",
    )


def _documents_status(request, docs_form=None, docs_error="", proposal_errors=None) -> dict:
    """The Governing documents step: what is listed, what the library holds,
    the reading and the proposals waiting, grouped by the step they belong to."""
    from community import docread
    from community.rules import REGISTRY

    listed = docread.sources()

    from community import scantext

    def row(kind, label, document):
        ok, why = docread.readable(document) if document is not None else (False, "")
        scan = scantext.status(document) if document is not None else None
        if scan and scan["reading"] is not None and scan["reading"].pages:
            scan["url"] = reverse("setup_scan_check", args=[scan["reading"].pk])
        return {
            "kind": kind,
            "label": label,
            "document": document,
            "readable": ok,
            "why": why,
            "scan": scan,
            "url": reverse("document_detail", args=[document.pk]) if document is not None else "",
        }

    rows = [row(k, label, listed.single.get(k)) for k, label in DOC_KINDS if k != "amendment"]
    amendments = [row("amendment", "Amendment", d) for d in listed.amendments]
    proposals = docread.pending()
    assigned = setup.assign_rules()
    step_of = {spec.key: step for step, specs in assigned.items() for spec in specs}
    recorded = _rule_rows()
    by_step: dict[str, dict] = {}
    for key, proposal in proposals.items():
        spec = REGISTRY.get(key)
        if spec is None:
            continue
        step_key = step_of.get(key, "")
        entry = by_step.setdefault(
            step_key,
            {
                "step": setup.BY_KEY.get(step_key),
                "url": reverse("setup_step", args=[step_key]) if step_key else "",
                "items": [],
            },
        )
        entry["items"].append(_proposal_view(proposal, spec, recorded.get(key), proposal_errors))
    groups = [by_step[k] for k in setup.KEYS if k in by_step]
    high = [item for g in groups for item in g["items"] if item["high"]]
    return {
        "rows": rows,
        "amendments": amendments,
        "choices": list(docread.library_choices(request.user)),
        "form": docs_form or GoverningUploadForm(),
        "error": docs_error,
        "ai_ready": docread.ai_ready(),
        "reading": docread.latest_reading(),
        "can_read": any(r["readable"] for r in rows + amendments),
        "groups": groups,
        "high": high,
        "pending_count": len(proposals),
        "threshold": docread.HIGH_CONFIDENCE,
    }


def _documents_action(request, s, run, states):
    """Upload, pick or take off a governing document, or start a reading.
    A refusal re-renders the step with the form and its error (never a
    redirect); success goes back to the step."""
    from community import docread
    from documents.models import Document

    action = request.POST.get("docs_action")
    form = None

    def again(error=""):
        return _render_step(
            request,
            s,
            run,
            states,
            _since(),
            None,
            None,
            None,
            docs_form=form,
            docs_error=error,
        )

    try:
        if action == "upload":
            form = GoverningUploadForm(request.POST, request.FILES)
            if not form.is_valid():
                return again()
            document = docread.upload(
                form.cleaned_data["kind"],
                form.cleaned_data["file"],
                title=form.cleaned_data["title"],
                board_only=form.cleaned_data["board_only"],
                actor=request.user,
                request=request,
            )
            messages.success(
                request,
                f"Uploaded: {document.title}. It can be read once its malware scan has passed.",
            )
        elif action in ("pick", "remove"):
            kind = request.POST.get("kind", "")
            pk = (request.POST.get("document") or "").strip()
            if not pk.isdigit():
                return again("Choose a document from the library.")
            document = docread.library_choices(request.user).filter(pk=int(pk)).first()
            if document is None and action == "remove":
                document = Document.objects.for_user(request.user).filter(pk=int(pk)).first()
            if document is None:
                return again("Choose a document from the library.")
            if action == "pick":
                docread.add_source(kind, document, actor=request.user, request=request)
                messages.success(request, f"Listed: {document.title}.")
            else:
                docread.remove_source(kind, document, actor=request.user, request=request)
                messages.success(
                    request, f"Taken off the list: {document.title}. It stays in the library."
                )
        elif action == "read":
            docread.request_reading(actor=request.user, request=request)
            messages.success(
                request,
                "The documents are being read. This takes a minute or two: refresh this page "
                "to see the proposals.",
            )
        else:
            raise Http404
    except docread.DocReadError as exc:
        if form is not None:
            form.add_error(None, str(exc))
            return again()
        return again(str(exc))
    return redirect("setup_step", step=s.key)


def _proposal_action(request, s, run, states):
    """Confirm (as proposed or edited), reject, or confirm the
    high-confidence proposals shown. Board only (``community.manage_rules``,
    checked again in community.docread)."""
    from community import docread
    from community.models import RuleProposal
    from community.rules import REGISTRY

    action = request.POST.get("proposal_action", "")
    if action == "confirm_shown":
        done = docread.confirm_shown(
            request.POST.getlist("shown"), actor=request.user, request=request
        )
        if done:
            messages.success(
                request,
                f"Confirmed {done} setting{'s' if done != 1 else ''} from the governing documents.",
            )
        else:
            messages.info(
                request, "Nothing was confirmed: the proposals shown were dealt with or replaced."
            )
        return redirect("setup_step", step=s.key)
    verb, _sep, pk = action.partition(":")
    if verb not in ("confirm", "reject") or not pk.isdigit():
        raise Http404
    proposal = RuleProposal.objects.filter(pk=int(pk)).select_related("version").first()
    if proposal is None or proposal.key not in REGISTRY:
        raise Http404
    spec = REGISTRY[proposal.key]
    try:
        if verb == "reject":
            docread.reject(proposal, actor=request.user, request=request)
            messages.info(request, f"Rejected the proposal for: {spec.shown_label}.")
        else:
            typed = request.POST.get(f"proposal-{proposal.pk}-value")
            citation = request.POST.get(f"proposal-{proposal.pk}-citation")
            decision = docread.confirm(
                proposal, actor=request.user, typed=typed, citation=citation, request=request
            )
            messages.success(request, f"Saved: {spec.shown_label}, citing {decision.citation}.")
    except docread.DocReadError as exc:
        return _proposal_error(request, s, run, states, proposal, str(exc))
    return redirect(reverse("setup_step", args=[s.key]) + f"#rule-{proposal.key}")


def _proposal_error(request, s, run, states, proposal, message):
    """Show the step again with the refusal beside the proposal."""
    specs = (
        setup.visible_rules(s.key)
        if s.kind in (setup.RULES, setup.SECURITY, setup.PEOPLE) and setup.step_active(s.key)
        else []
    )
    rule_form = RuleStepForm(specs, _rule_rows()) if specs else None
    profile_form = _profile_form(None) if s.kind == setup.PROFILE else None
    area_form = _area_form(None) if s.key == "common_areas" else None
    return _render_step(
        request,
        s,
        run,
        states,
        _since(),
        profile_form,
        rule_form,
        area_form,
        proposal_errors={proposal.pk: message},
    )


def _email_api_comparison() -> str:
    from core import credentials

    return credentials.EMAIL_API_COMPARISON


# --- Needs attention: every open setting on one page (B1, owner 2026-12-12) --------------


def _needs_specs():
    """Settings that still need a value or a citation, from every step, in
    the order of the steps, and the ones of them that are set in Community
    settings instead: the monthly assessment and the privacy setting
    (scheduled by month, D149; a fresh check, D184)."""
    open_ = {s.key for s in setup.open_rules()}
    here, elsewhere = [], []
    for step in setup.STEPS:
        for spec in setup.rules_for(step.key):
            if spec.key not in open_:
                continue
            if spec.key == "dues.monthly_cents" or spec.key in services.FRESH_CHECK_RULES:
                elsewhere.append(spec)
            else:
                here.append((step, spec))
    return here, elsewhere


@login_required
def setup_needs(request):
    """One row per setting that needs a value or citation; save the page at
    once. The same form, checks and service as the wizard's steps."""
    from community.terms import term_text

    _require(request)
    pairs, elsewhere = _needs_specs()
    specs = [spec for _step, spec in pairs]
    data = request.POST if request.method == "POST" else None
    form = RuleStepForm(specs, _rule_rows(), data) if specs else None
    if request.method == "POST" and form is not None and form.is_valid():
        saved = waiting = 0
        try:
            with transaction.atomic():
                for key in form.changed_keys():
                    value, citation = form.stored[key]
                    row = form.rows.get(key)
                    result = services.set_rule(
                        key=key,
                        value=value,
                        citation=citation,
                        notes=row.notes if row else "",
                        actor=request.user,
                        request=request,
                    )
                    if result is not None and not hasattr(result, "citation"):
                        waiting += 1
                    else:
                        saved += 1
        except CommunityError as exc:
            form.add_error(None, str(exc))
        else:
            words = f"{saved} setting{'s' if saved != 1 else ''} saved"
            if waiting:
                words += f"; {waiting} waiting for another board member or the notice period"
            messages.success(request, words + ".")
            return redirect("setup_needs")
    rows = []
    for step, spec in pairs:
        slug = _slug(spec.key)
        rows.append(
            {
                "step": step,
                "spec": spec,
                "value": form[f"{slug}__value"],
                "citation": form[f"{slug}__citation"]
                if f"{slug}__citation" in form.fields
                else None,
                "suffix": unit_suffix(spec),
            }
        )
    return render(
        request,
        "community/setup/needs.html",
        {
            "rows": rows,
            "form": form,
            # The same number as Settings, My items and Community settings (WD-015).
            "count": len(rows) + len(elsewhere),
            "elsewhere": [{"key": s.key, "label": term_text(s.label)} for s in elsewhere],
        },
    )
