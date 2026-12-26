"""Compare portals (D-COMPARE, owner 2026-12-22): see what is set differently
on two portals, such as the live one and the test one.

The two servers never talk to each other. One portal saves a small settings
file (:func:`snapshot`), a person carries it to the other portal, and that
portal sets it beside its own settings (:func:`compare`). The file is read in
memory and never stored, and nothing is changed on either side.

What the file holds
-------------------
Plain JSON, no passphrase, because nothing in it is a secret:

* switches, numbers, dates, choices and the names of set-up items (features,
  rules, approval rules, accounts in the chart, booking areas and so on);
* for a citation that is only a section number, that number;
* for other free text (letter wording, help pages, addresses, notes, citations),
  never the words, which can name a person: only their length and a
  fingerprint salted with this file's own random salt, enough to say "same" or
  "different";
* for a short number a fingerprint would not hide (a bank account's last four
  digits, the resale certificate's amounts, any text that is only digits and
  separators), and for the location and lists of lots, only whether it is
  filled in;
* for a service key, only whether it is set, and test or live where the
  portal can tell. A key is never shown, shortened or fingerprinted.

Two sides that are the same can still be wrong: once it is known which portal
is live, a test portal that can charge, mail or email real people, and a live
one with test-only behavior, are listed too (``WRONG_ON_TEST``,
``WRONG_ON_LIVE``).

No people, homes, balances or records. Each section goes in only when the
person saving the file may see it in the portal, and is compared only when the
person comparing may see it too.

Reading a file
--------------
The file is hostile input: size, strict JSON, one known shape, every string
bounded; an unknown section is ignored and a setting only one side has is
shown as such, so two portals on different releases still compare.

``COVERED`` and ``NOT_COMPARED`` classify every model a reseed keeps as
configuration (``core.keep_config.CONFIG_MODELS``); a test fails for a new one
in neither, so a new kind of setting forces a decision here.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core import policy

PERMISSION = "config.export"
KIND = "oak-creek-portal-settings"
FORMAT = 1
FILE_SUFFIX = ".portal-settings.txt"
MAX_FILE_BYTES = 2 * 1024 * 1024
# In one section: five for each of the 2,000 accounts and four for each of the 500
# categories the books allow, and the bank accounts.
MAX_ITEMS = 13_000
MAX_KEY, MAX_LABEL, MAX_RAW, MAX_SHOWN = 200, 300, 400, 400

WRONG_FILE = "This is not a settings file saved from Compare portals."
LOCKED_FILE = (
    "This is the passphrase-locked file from Export configuration. On the other portal open "
    "Compare portals and choose Save this portal's settings instead."
)


class CompareError(Exception):
    """A refusal; the message is safe to show."""


# --- One setting ----------------------------------------------------------------------------


def _item(label: str, raw, shown: str | None = None) -> dict:
    """A setting whose value may be read by anyone holding the file."""
    raw = "" if raw is None else str(raw)
    return {
        "label": str(label)[:MAX_LABEL],
        "raw": raw[:MAX_RAW],
        "shown": (str(shown) if shown is not None else raw)[:MAX_SHOWN],
    }


def _yes(label: str, on: bool, yes: str = "On", no: str = "Off") -> dict:
    return _item(label, "1" if on else "0", yes if on else no)


def _filled(label: str, value) -> dict:
    """For a short number, which a fingerprint would not hide: only whether
    there is one."""
    blank = value is None or value == ""
    return _yes(f"{label} (only whether it is filled in)", not blank, "Filled in", "Blank")


# Digits and what is written between them; no letters, so few enough to try them all.
_ONLY_DIGITS = re.compile(r"[\d\s,;:.+()/#*\-]{1,40}")


class _Words:
    """Free text as a salted fingerprint: the same words give the same mark in
    one comparison, and the words are never in the file."""

    def __init__(self, salt: str):
        self.salt = salt.encode("ascii")

    def __call__(self, label: str, text) -> dict:
        text = str(text or "").replace("\r\n", "\n").strip()
        if not text:
            return _item(label, "", "Blank")
        if _ONLY_DIGITS.fullmatch(text):
            # A phone number or a USPS Mailer ID: the salt is in the file, so
            # trying every number would find it.
            return _filled(label, text)
        mark = hmac.new(self.salt, text.encode("utf-8"), hashlib.sha256).hexdigest()
        count = len(text)
        return _item(label, f"w:{mark}", f"Text, {count:,} character{'' if count == 1 else 's'}")


def _citation(words: _Words, label: str, text) -> dict:
    """Where a rule comes from. A bare section number names nobody, so it goes
    in as it is; anything else as other free text."""
    text = str(text or "").strip()
    return _item(label, text) if _ONLY_DIGITS.fullmatch(text) else words(label, text)


def _listed(words: _Words, label: str, entries, one: str, many: str) -> dict:
    """A list whose words can name a person: how many, and a mark for them all."""
    lines = sorted(json.dumps(e, sort_keys=True, default=str) for e in entries)
    count = len(lines)
    return {**words(label, "\n".join(lines)), "shown": f"{count} {one if count == 1 else many}"}


# --- What is read, section by section ---------------------------------------------------------


EVERYONE, TESTERS, ONE_ADDRESS = "everyone", "testers", "one"
MAIL_GOES_TO = {
    EVERYONE: "The people it is for",
    TESTERS: "Only testers",
    ONE_ADDRESS: "One address, whoever it is for",
}


def _mail_goes_to() -> str:
    from comms import testmail
    from core import environment

    if environment.is_test() or settings.EMAIL_REDIRECT_ALL_TO:
        return ONE_ADDRESS
    return TESTERS if testmail.active() else EVERYONE


def _server(words: _Words) -> dict:
    from core import env_appearance, file_store, palettes, setup_mode
    from core.models import UpdateStatus

    status = UpdateStatus.objects.filter(pk=1).first()
    site, scheme = env_appearance.key(), env_appearance.site_default()
    seconds = settings.SESSION_COOKIE_AGE
    mail_to = _mail_goes_to()
    return {
        "version": _item("Release", settings.APP_RELEASE),
        "address": _item("Address", settings.PORTAL_BASE_URL),
        "site": _item("Type of site", site, env_appearance.NAMES[site]),
        "stage": _item("Deployment stage", settings.DEPLOYMENT_STAGE),
        "scheme": _item("Site color scheme", scheme, palettes.BY_KEY[scheme].name),
        "auto_install": _yes("Install new releases by itself", _auto_install(status)),
        "demo_allowed": _yes("Demo data allowed", settings.SEED_DEMO_ALLOWED, "Yes", "No"),
        "setup_mode": _yes("Initial setup mode", setup_mode.on()),
        "file_store": _item(
            "Where uploaded files are kept",
            "r2" if file_store.on_r2() else "local",
            "Cloudflare R2" if file_store.on_r2() else "This server",
        ),
        "mail_goes_to": _item("Email goes to", mail_to, MAIL_GOES_TO[mail_to]),
        "scan": _item("Virus scanner for uploads", settings.DOCUMENT_SCANNER),
        "scan_required": _yes(
            "Uploads wait for a clean scan", settings.DOCUMENT_REQUIRE_CLEAN_SCAN
        ),
        "breach_check": _yes("Check passwords against known leaks", settings.PASSWORD_BREACH_CHECK),
        "session": _item("Sign-in lasts (board and staff)", seconds, f"{seconds / 3600:g} hours"),
        "lockout": _item("Wrong passwords before a pause", settings.AXES_FAILURE_LIMIT),
        "invite_hours": _item("Invitation lasts (hours)", settings.INVITE_TTL_HOURS),
        "https_redirect": _yes("Always use HTTPS", settings.SECURE_SSL_REDIRECT),
        "hsts": _item("Browsers told to use HTTPS only (seconds)", settings.SECURE_HSTS_SECONDS),
        "admin": _yes("Django admin pages", settings.ADMIN_ENABLED),
        "seat_second": _yes(
            "Board seats need a second approval", settings.BOARD_SEAT_SECOND_APPROVAL
        ),
        "late_fees": _yes("Late fees allowed by the server", settings.LEDGER_LATE_FEES_ENABLED),
    }


def _auto_install(status) -> bool:
    from core import auto_install

    return auto_install.is_on(status)


def _backups(words: _Words) -> dict:
    from core.models import BackupSchedule

    s = BackupSchedule.objects.filter(pk=1).first() or BackupSchedule()
    return {
        "mode": _item("How often", s.mode, s.get_mode_display()),
        "run_at": _item("Time of day", f"{s.run_at:%H:%M}"),
        **{
            f"{where}_{span}": _item(f"{title}: {span} copies kept", getattr(s, f"{where}_{span}"))
            for where, title in (("local", "On the server"), ("offsite", "Off-site"))
            for span in ("daily", "weekly", "monthly")
        },
    }


def _jobs(words: _Words) -> dict:
    """The restart window, and the jobs moved to another time (D-JOB-TIMES)."""
    from core import job_health, job_times, restart_window

    saved = restart_window.row()
    out = {
        "window": _item("Restart window", restart_window.current().words),
        "software_day": _item(
            "Night for the server's own software", restart_window.DAY_NAMES[saved.software_day]
        ),
        "when_needed": _item("Restart by itself when needed", saved.when_needed),
    }
    for name, at in job_times.coming().items():
        if at != job_times.usual_time(name):
            out[f"job_{name}"] = _item(f"Time of: {job_health.what(name)}", job_times.clock(at))
    return out


TEST_KEY, LIVE_KEY = "test", "live"
MODE_WORDS = {TEST_KEY: "Test", LIVE_KEY: "Live"}


def _key_mode(service_key: str) -> str:
    """Test or live, only where the portal can tell; "" otherwise. Reads the
    key's own prefix or the service's environment choice; returns no part of
    the key."""
    from core import credentials

    if service_key == "stripe":
        key = str(credentials.get("STRIPE_SECRET_KEY") or "")
        kind = re.match(r"(?:rk|sk)_(test|live)_", key)
        return kind.group(1) if kind else ""
    if service_key == "postgrid":
        key = str(credentials.get("POSTGRID_API_KEY") or "")
        return next((m for m in (TEST_KEY, LIVE_KEY) if key.startswith(f"{m}_")), "")
    if service_key == "docupost":
        from comms import print_mail

        sandbox = print_mail.test_mode(print_mail.DOCUPOST)
        return "" if sandbox is None else (TEST_KEY if sandbox else LIVE_KEY)
    return ""


def _services(words: _Words) -> dict:
    from core import credentials

    out = {}
    for service in credentials.SERVICES:
        info = credentials.overview(service)
        k, label = service.key, service.label
        rows = info["rows"]
        if service.key == "payments_live":
            from payments import providers

            out[k] = _yes(label, providers.live_allowed(), "Allowed", "Not allowed")
            continue
        if service.key in ("ai_model", "test_box"):
            # Not a connection: the model's name, and which public keys were pasted.
            for r in rows:
                name = r["field"].name
                if service.key == "ai_model" and not r["field"].secret:
                    out[f"{k}.{name}"] = _item(label, credentials.get(name))
                else:
                    out[f"{k}.{name}"] = _yes(r["field"].label, r["set"], "Set", "Missing")
            continue
        unreadable = info["unreadable"]
        state = "unreadable" if unreadable else ("set" if info["configured"] else "missing")
        out[k] = _item(
            label,
            state,
            {"unreadable": "Can't be read", "set": "Set", "missing": "Missing"}[state],
        )
        if state != "set":
            continue
        mode = _key_mode(k)
        if mode:
            out[f"{k}.mode"] = _item(f"{label}: test or live", mode, MODE_WORDS[mode])
        for r in rows:
            f = r["field"]
            if f.secret:
                continue  # never more than set or missing
            value = credentials.get(f.name) if f.name in credentials.NAMES else r["shown"]
            if f.name == "EMAIL_SECURITY":
                value = r["shown"]
            title = f"{label}: {f.label}"
            if f.kind in (credentials.CHOICE, credentials.INT, credentials.BOOL):
                shown = dict(f.choices).get(str(value), str(value or ""))
                out[f"{k}.{f.name}"] = _item(title, value, shown or "Blank")
            else:
                out[f"{k}.{f.name}"] = words(title, value)
    method = credentials.sending_method()
    out["email.method"] = _item(
        "Service that sends email", method, credentials.method_label(method)
    )
    return out


def _features(words: _Words) -> dict:
    from core import features

    states = features.states()
    return {f.key: _yes(f.label, bool(states.get(f.key, f.default))) for f in features.FEATURES}


MONTHLY_ASSESSMENT = "dues.monthly_cents"
# A free-text rule whose recorded value is only digits, times and separators
# goes in as it is, except where that is a place or a list of homes.
_PLAIN_TEXT_VALUE = re.compile(r"[0-9:.,\s%\-]{1,40}")


def _rules(words: _Words) -> dict:
    from community import rules
    from community.models import GoverningRule
    from ledger import services as ledger
    from payments import costs

    hidden = rules.LOCATION_RULES | rules.LOT_NUMBER_RULES
    # An empty limit the board recorded means "no limit", not the default.
    limits = {costs.cap_key(method) for method in costs.METHODS}
    rows = {r.key: r for r in GoverningRule.objects.all()}
    out = {}
    for key, spec in rules.REGISTRY.items():
        row = rows.get(key)
        raw = row.value if row is not None and row.value != "" else rules.default_of(spec)
        label = f"{spec.group}: {spec.shown_label}"
        if key == MONTHLY_ASSESSMENT:
            # The dues schedule decides the amount, not the recorded rule.
            raw = str(ledger.monthly_assessment_cents(timezone.localdate()))
        if key in limits and row is not None and row.value == "":
            out[key] = _item(label, "cleared", "No limit")
        elif spec.kind != rules.TEXT or (
            key not in hidden and (spec.choices or _PLAIN_TEXT_VALUE.fullmatch(raw or ""))
        ):
            out[key] = _item(label, raw, rules.value_display(spec, raw) or "Not set")
        elif key in hidden:
            out[key] = _filled(label, raw)
        else:
            out[key] = words(label, raw)
        citation = row.citation if row is not None else ""
        if citation:
            out[f"{key}.citation"] = _citation(words, f"{label} (citation)", citation)
    return out


def _approvals(words: _Words) -> dict:
    from core import approval_rules, security_level

    out = {
        "level": _item("Security level", security_level.current(), security_level.label()),
    }
    for row in approval_rules.rows():
        for s in row.settings:
            out[f"{row.entry.key}.{s.setting}"] = _item(
                f"{row.entry.name}: {s.words}",
                "" if s.value is None else json.dumps(s.value),
                s.shown,
            )
    return out


def _board_permissions(words: _Words) -> dict:
    from core import board_matrix

    narrowed = board_matrix.to_json(board_matrix.current())
    out = {}
    for action in sorted(board_matrix.narrowable()):
        cols = narrowed.get(action)
        start = board_matrix.starting(action)
        if cols is None and start != frozenset(board_matrix.COLUMN_KEYS):
            cols = [c for c in board_matrix.COLUMN_KEYS if c in start]
        elif cols is not None and set(cols) == set(board_matrix.COLUMN_KEYS):
            cols = None
        out[action] = _item(
            board_matrix.label(action),
            "all" if cols is None else ",".join(cols),
            "Every office" if cols is None else board_matrix._words(cols),
        )
    return out


def _community(words: _Words) -> dict:
    from community import config_transfer
    from community.branding import VARIANTS
    from community.models import BrandLogo, CommunityProfile, LoginBackground

    p = CommunityProfile.get()
    logo = BrandLogo.objects.first()  # the newest row; one with no file is "use the default"
    out = {
        "legal_name": _item("Legal name", p.legal_name),
        "short_name": _item("Short name", p.short_name),
        "time_zone": _item("Time zone", p.time_zone, p.time_zone or "The server's"),
        "fiscal_year_start_month": _item("Fiscal year starts in month", p.fiscal_year_start_month),
        "inbox_keep_originals_months": _item(
            "Inbox: original messages kept (months)", p.inbox_keep_originals_months
        ),
        "clarity_enabled": _yes("Microsoft Clarity", p.clarity_enabled),
        "clarity_masking": _item("Microsoft Clarity masking", p.clarity_masking),
        "logo": _yes("Logo", bool(logo and logo.file), "Set", "None"),
    }
    for variant in VARIANTS:
        picture = LoginBackground.objects.filter(variant=variant).first()
        out[f"login_picture.{variant}"] = _yes(
            f"Sign-in page picture ({variant.label})",
            bool(picture and picture.file),
            "Set",
            "None",
        )
    plain = {"legal_name", "short_name", "time_zone", "fiscal_year_start_month"}
    names = (*config_transfer.PROFILE_FIELDS, *config_transfer.LETTER_FIELDS)
    for name in (*names, "management_company_name", "clarity_project_id"):
        if name not in plain:
            title = str(CommunityProfile._meta.get_field(name).verbose_name)
            out[name] = words(title[:1].upper() + title[1:], getattr(p, name))
    for f in CommunityProfile._meta.concrete_fields:
        if f.name.startswith("resale_"):
            title = f"Resale certificate: {f.verbose_name.removeprefix('resale ')}"
            value = getattr(p, f.name)
            # An amount of money the association holds never goes in the file.
            out[f.name] = (
                _filled(title, value) if f.name.endswith("_cents") else words(title, value)
            )
    return out


def _wording(words: _Words) -> dict:
    from arc import approval_notice
    from community import config_transfer, welcome_letter
    from community import help as helpdocs
    from community.models_guide import GuideEntry
    from ledger import letters
    from ledger.models import LetterKind
    from operations.volunteering_models import VolunteerTerms

    out = {}
    # The words the portal really sends: the board's, else its own default.
    for kind, title in LetterKind.choices:
        t = letters.template(kind)
        out[f"letter.{kind}"] = words(title, f"{t.subject}\n{t.body}")
        out[f"letter.{kind}.certified"] = _yes(f"{title}: certified mail", t.certified, "Yes", "No")
    for kind, title in (
        (welcome_letter.OWNER, "Welcome letter"),
        (welcome_letter.LAUNCH, "First letter for owners already here"),
        (welcome_letter.HOUSEHOLD, "Welcome letter for household members and tenants"),
    ):
        # Owners already here get the board's welcome letter until it saves theirs.
        sent = welcome_letter.launch_or_owner() if kind == welcome_letter.LAUNCH else kind
        subject, body, _version_row = welcome_letter.current(sent)
        out[f"welcome.{kind}"] = words(title, f"{subject}\n{body}")
    out["arc_approval"] = words("ARC approval wording", approval_notice.current_text())
    terms = VolunteerTerms.objects.order_by("-version").first()
    out["volunteer_terms"] = words(
        "Volunteer terms", f"{terms.title}\n{terms.summary}\n{terms.body}" if terms else ""
    )
    for entry in config_transfer._help_texts():
        topic = helpdocs.BY_SLUG.get(entry["topic"])
        title = topic.title if topic is not None else "Privacy policy"
        out[f"help.{entry['topic']}"] = words(f"Board's words: {title}", entry["body"])
    newest = {}
    for g in GuideEntry.objects.order_by("saved_at", "id"):
        newest[g.key] = g
    live = [g for g in newest.values() if not (g.removed or g.switched_off)]
    names = ("key", "section", "question", "wordings", "values", "note", "runner", "link")
    out["guide"] = _listed(
        words,
        "Community guide answers",
        ([getattr(g, name) for name in names] for g in live),
        "answer",
        "answers",
    )
    return out


def _model_items(obj, names: tuple[str, ...]) -> dict:
    out = {}
    for name in names:
        f = obj._meta.get_field(name)
        title = str(f.verbose_name)
        title = title[:1].upper() + title[1:]
        value = getattr(obj, name)
        if isinstance(value, bool):
            out[name] = _yes(title, value)
        else:
            shown = getattr(obj, f"get_{name}_display")() if f.choices else str(value)
            out[name] = _item(title, value, shown)
    return out


PAPER_FIELDS = (
    "window",
    "address_left_in",
    "address_top_in",
    "return_left_in",
    "return_top_in",
    "envelope_shift_x_in",
    "envelope_shift_y_in",
    "label_shift_x_in",
    "label_shift_y_in",
    "duplex",
    "imb_enabled",
    "barcode_id",
    "service_type",
)


def _mail(words: _Words) -> dict:
    from comms.models import PaperMailSettings
    from ledger.models import CheckPrintSettings

    paper = PaperMailSettings.objects.filter(pk=1).first() or PaperMailSettings()
    checks = CheckPrintSettings.objects.filter(pk=1).first() or CheckPrintSettings()
    out = _model_items(paper, PAPER_FIELDS)
    out["mailer_id"] = words("USPS Mailer ID", paper.mailer_id)
    names = tuple(
        f.name for f in CheckPrintSettings._meta.concrete_fields if f.name.endswith(("_x", "_y"))
    )
    out.update({f"check.{k}": v for k, v in _model_items(checks, names).items()})
    for key, value in out.items():
        if key.startswith("check."):
            value["label"] = f"Check printing: {value['label']}"
    return out


def _places(words: _Words) -> dict:
    from community.models import CommonArea, ReservationSettings
    from core.money import format_cents

    booking = {
        s.area_id: s for s in ReservationSettings.objects.select_related("area").order_by("pk")
    }
    out = {}
    for area in CommonArea.objects.order_by("name", "pk"):
        name, first = area.name, f"area.{area.name.lower()}"
        key, n = first, 1
        while key in out:  # a retired area and a new one may share a name
            n += 1
            key, name = f"{first} #{n}", f"{area.name} (#{n} of this name)"
        out[key] = _yes(name, area.active, "In use", "Not in use")
        out[f"{key}.kind"] = _item(f"{name}: type", area.kind, area.get_kind_display())
        out[f"{key}.notes"] = words(f"{name}: notes", area.notes)
        s = booking.get(area.pk)
        if s is None:
            continue
        for field_name, item in _model_items(
            s,
            (
                "bookable",
                "needs_approval",
                "max_hours",
                "advance_days",
                "monthly_limit_per_lot",
                "allow_authorized",
                "allow_tenants",
            ),
        ).items():
            out[f"{key}.{field_name}"] = {**item, "label": f"{name}: {item['label']}"[:MAX_LABEL]}
        for field_name, title in (("fee_cents", "fee"), ("deposit_cents", "deposit")):
            cents = getattr(s, field_name)
            shown = "None" if cents is None else format_cents(cents)
            out[f"{key}.{field_name}"] = _item(f"{name}: {title}", cents, shown)
        out[f"{key}.terms"] = words(f"{name}: booking rules", s.terms)
        out[f"{key}.citation"] = _citation(words, f"{name}: citation", s.citation)
    return out


def _arc(words: _Words) -> dict:
    from arc.models import ArcProjectType

    out = {}
    for t in ArcProjectType.objects.order_by("name", "pk"):
        first = f"type.{t.name.lower()}"
        key, n = first, 1
        while key in out:  # "Fence" and "fence" are two types
            n += 1
            key = f"{first} #{n}"
        out[key] = _yes(t.name, t.active, "In use", "Not in use")
        size = "" if t.permit_threshold is None else f" {t.permit_threshold.normalize():f}"
        unit = f" {t.get_permit_unit_display()}" if size and t.permit_unit else ""
        out[f"{key}.permit"] = _item(
            f"{t.name}: township permit",
            f"{t.permit_rule}{size}{unit}",
            f"{t.get_permit_rule_display() if t.permit_rule else 'Not decided'}{size}{unit}",
        )
        out[f"{key}.sort_order"] = _item(f"{t.name}: place in the list", t.sort_order)
        for field_name, title in (
            ("guidance", "guidance"),
            ("citation", "citation"),
            ("permit_note", "permit note"),
            ("permit_citation", "permit citation"),
        ):
            put = _citation if field_name.endswith("citation") else _Words.__call__
            out[f"{key}.{field_name}"] = put(words, f"{t.name}: {title}", getattr(t, field_name))
    return out


def _inbox(words: _Words) -> dict:
    from comms.models import InboxFilingRule, InboxSavedReply, InboxTag, InboxTopicAddress

    out = {}
    for a in InboxTopicAddress.objects.order_by("local_part"):
        key = f"address.{a.local_part}"
        out[key] = _yes(f"Topic address {a.local_part}@", a.active, "In use", "Not in use")
        out[f"{key}.kind"] = _item(
            f"Topic address {a.local_part}@: about", a.kind, a.get_kind_display()
        )
        out[f"{key}.arc"] = _yes(
            f"Topic address {a.local_part}@: ARC reviewers see it", a.arc_reviewers_see, "Yes", "No"
        )
        out[f"{key}.reads"] = _yes(
            f"Topic address {a.local_part}@: reads documents", bool(a.read_since), "Yes", "No"
        )
        out[f"{key}.label"] = words(f"Topic address {a.local_part}@: label", a.label)
    for t in InboxTag.objects.order_by("name_key"):
        out[f"tag.{t.name_key}"] = _yes(f"Tag {t.name}", t.active, "In use", "Archived")
        out[f"tag.{t.name_key}.description"] = words(f"Tag {t.name}: description", t.description)
    rules = InboxFilingRule.objects.filter(active=True)
    names = ("name", "match", "value", "tag__name_key", "precheck", "item_kind")
    out["filing_rules"] = _listed(
        words, "Filing rules in use", rules.values_list(*names), "rule", "rules"
    )
    replies = InboxSavedReply.objects.filter(active=True)
    out["saved_replies"] = _listed(
        words, "Saved replies in use", replies.values_list("title", "body"), "reply", "replies"
    )
    return out


def _books(words: _Words) -> dict:
    from ledger import services as ledger
    from ledger.books_config import BooksConfigError
    from ledger.models_chart import ChartAccount

    try:
        # Reading the books adds the standard accounts of a chart nobody has
        # opened yet: read as they would be, and nothing kept.
        with transaction.atomic():
            books = ledger.books_config()
            transaction.set_rollback(True)
    except BooksConfigError as exc:
        # Its own words end in "then export again", which is another page's advice.
        raise CompareError(
            "The chart of accounts is not ready to compare. Export configuration says what to "
            "put right."
        ) from exc
    out = {}
    for a in books["accounts"]:
        key, name = f"account.{a['number']}", f"Account {a['number']}"
        out[key] = _item(name, a["name"])
        out[f"{key}.kind"] = _item(f"{name}: type and fund", f"{a['kind']} {a['fund']}".strip())
        out[f"{key}.parent"] = _item(f"{name}: sits under", a["parent"] or "", a["parent"] or "Top")
        out[f"{key}.active"] = _yes(name + ": in use", a["active"], "Yes", "No")
        out[f"{key}.line"] = _yes(name + ": expense line", a["expense_line"], "Yes", "No")
    merged = ChartAccount.objects.exclude(merged_into=None).exclude(number=None)
    for account in merged.select_related("merged_into"):
        into = account.merged_into
        out[f"account.{account.number}"] = _item(
            f"Account {account.number}",
            f"merged:{into.number or into.name}",
            f"{account.name}, merged into {into.label}",
        )
    for key, number in books["account_mapping"].items():
        out[f"mapping.{key}"] = _item(f"Posts to: {key.replace('_', ' ')}", number)
    for c in books["categories"]:
        key, name = f"category.{c['key']}", f"Category {c['name']}"
        shown = f"{c['name']}, {c['kind']} {c['fund']}".strip()
        out[key] = _item(name, json.dumps([c["name"], c["kind"], c["fund"]]), shown)
        out[f"{key}.account"] = _item(f"{name}: account", c["account"])
        out[f"{key}.exempt"] = _yes(f"{name}: exempt function", c["exempt_function"], "Yes", "No")
        out[f"{key}.active"] = _yes(f"{name}: in use", c["active"], "Yes", "No")
    for b in books["bank_accounts"]:
        first, name = f"bank.{b['name'].lower()}"[: MAX_KEY - 20], f"Bank account {b['name']}"
        key, n = first, 1
        while key in out:  # nothing stops two accounts from sharing a name
            n += 1
            key, name = f"{first} #{n}", f"Bank account {b['name']} (#{n} of this name)"
        out[key] = _item(name, f"{b['fund']}{', main account' if b['primary'] else ''}")
        out[f"{key}.account"] = _item(f"{name}: account", b["account"])
        out[f"{key}.institution"] = words(f"{name}: bank", b["institution"])
        out[f"{key}.last_four"] = _filled(f"{name}: last four digits", b["last_four"])
    # The rules' words can name a payer: how many, and whether they are the same.
    # A bank account by its name: its place in the list depends on when it was added.
    banks = [b["name"] for b in books["bank_accounts"]]
    coding = [
        {**r, "bank_account": None if r["bank_account"] is None else banks[r["bank_account"]]}
        for r in books["coding_rules"]
    ]
    out["coding_rules"] = _listed(words, "Coding rules", coding, "rule", "rules")
    return out


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    collect: Callable[[_Words], dict]
    may: tuple[str, ...]  # any of these permissions sees the section
    page: str  # url name of the page that changes these settings
    page_label: str
    page_may: str  # who may open that page
    # Every portal has the same list of settings here, so one missing on a
    # side means that side runs another release.
    fixed: bool = False


SECTIONS: tuple[Section, ...] = (
    Section(
        "services",
        "Keys and connections",
        _services,
        ("system.manage_keys", "system.approve_keys"),
        "keys_connections",
        "Keys and connections",
        "system.manage_keys",
    ),
    Section(
        "features",
        "Features",
        _features,
        (PERMISSION,),
        "feature_settings",
        "Features",
        "features.manage",
        True,
    ),
    Section(
        "rules",
        "Community settings and rules",
        _rules,
        (PERMISSION,),
        "community_settings",
        "Community settings",
        "lot.view_all",
        True,
    ),
    Section(
        "approvals",
        "Security level and approval rules",
        _approvals,
        ("approval_rules.view",),
        "approval_rules",
        "Approval rules",
        "approval_rules.view",
        True,
    ),
    Section(
        "board_permissions",
        "Board permissions",
        _board_permissions,
        ("board_permissions.view",),
        "board_permissions",
        "Board permissions",
        "board_permissions.view",
        True,
    ),
    Section(
        "community",
        "Community details and letterhead",
        _community,
        (PERMISSION,),
        "community_settings",
        "Community settings",
        "lot.view_all",
        True,
    ),
    Section(
        "wording",
        "Letters, help pages and other wording",
        _wording,
        (PERMISSION,),
        "settings_hub",
        "Settings",
        PERMISSION,
    ),
    Section(
        "mail",
        "Paper mail and check printing",
        _mail,
        ("mail.print",),
        "paper_mail_settings",
        "Paper mail settings",
        "mail.print",
        True,
    ),
    Section(
        "places",
        "Common areas and bookings",
        _places,
        ("reservation.configure",),
        "reservation_settings",
        "Common area booking rules",
        "reservation.configure",
    ),
    Section(
        "arc",
        "ARC request types",
        _arc,
        ("arc.configure",),
        "arc_project_types",
        "ARC request types",
        "arc.configure",
    ),
    Section(
        "inbox",
        "Association inbox",
        _inbox,
        ("inbox.configure",),
        "community_settings",
        "Community settings",
        "lot.view_all",
    ),
    Section(
        "books",
        "Chart of accounts and books set-up",
        _books,
        ("books.view",),
        "chart_of_accounts",
        "Chart of accounts",
        "books.view",
    ),
    Section(
        "server",
        "Server",
        _server,
        ("system.view_status",),
        "sysadmin_home",
        "System administration",
        "system.view_status",
        True,
    ),
    Section(
        "backups",
        "Backup schedule",
        _backups,
        ("system.view_status",),
        "backup_schedule",
        "Backup schedule",
        "system.view_status",
        True,
    ),
    Section(
        "jobs",
        "Scheduled jobs and restarts",
        _jobs,
        ("system.view_status",),
        "scheduled_jobs",
        "Scheduled jobs and restarts",
        "system.view_status",
        True,
    ),
)
BY_KEY = {s.key: s for s in SECTIONS}


# Every model kept as configuration, and where it is compared.
COVERED = {
    "core.CredentialChange": "services",
    "core.CredentialValue": "services",
    "core.SecurityLevelChange": "approvals",
    "core.ApprovalRuleChange": "approvals",
    "core.BoardPermissionMatrix": "board_permissions",
    "core.SetupModeEvent": "server",
    "core.FeatureSetting": "features",
    "core.BackupSchedule": "backups",
    "core.JobTime": "jobs",
    "core.RestartWindow": "jobs",
    "core.EnvironmentAppearance": "server",
    "core.UpdateStatus": "server",
    "core.FileStoreSwitch": "server",
    "comms.InboxTopicAddress": "inbox",
    "comms.InboxTag": "inbox",
    "comms.InboxFilingRule": "inbox",
    "comms.InboxSavedReply": "inbox",
    "comms.PaperMailSettings": "mail",
    "ledger.LetterTemplate": "wording",
    "ledger.CheckPrintSettings": "mail",
    "community.WelcomeLetterVersion": "wording",
    "arc.ApprovalNoticeVersion": "wording",
    "community.CommunityProfile": "community",
    "community.GoverningRule": "rules",
    "community.HelpText": "wording",
    "community.GuideEntry": "wording",
    "community.BrandLogo": "community",
    "community.LoginBackground": "community",
    "operations.VolunteerTerms": "wording",
    "ledger.BankConnection": "books",
    "ledger.BankAccountSetup": "books",
    "ledger.GLCategory": "books",
    "ledger.CodingRule": "books",
    "ledger.ChartAccount": "books",
    "operations.ExpenseCategory": "books",
    "ledger.AccountingSetup": "books",
}
_RECORD = "a record of who did what, not a setting"
_PEOPLE = "names people"
_HISTORY = "tied to this portal's own books history"
NOT_COMPARED = {
    "core.CredentialReseal": "sealed copies of a key",
    "core.CredentialDecision": _RECORD,
    "core.AIKeyPlan": "an answer about this portal's own key",
    "core.DelayedAction": _RECORD,
    "core.DelayedActionEvent": _RECORD,
    "core.ApprovalRuleUse": _RECORD,
    "core.SoloApproval": _RECORD,
    "core.SoleBoardAcknowledgement": _RECORD,
    "core.TestCopyState": "a run-time state",
    "core.RecoveryKitDeferral": _RECORD,
    "core.ServicePrice": "prices typed in for each portal's own services",
    "comms.Tester": _PEOPLE,
    "comms.TestPhone": _PEOPLE,
    "comms.InboxBlockedSender": _PEOPLE,
    "comms.ImbSerial": "a running number",
    "community.LotMapSettings": "names streets and homes",
    "comms.PushSubscription": _PEOPLE,
    "ledger.FeedConnection": "bank connections: never compared",
    "ledger.SimpleFINAccount": "bank connections: never compared",
    "ledger.StatementMapping": _HISTORY,
    "ledger.ReportingBasisChange": _HISTORY,
    "ledger.ReportingBasisDecision": _HISTORY,
    "ledger.HistoricCategoryMap": _HISTORY,
    "ledger.InsightAccountFlag": _HISTORY,
}

CONTENTS = (
    "Features, community settings and rules, the security level, approval rules and board "
    "permissions",
    "Which services are connected: set or missing, and test or live where the portal can tell",
    "Paper mail, booking, ARC and inbox settings, the chart of accounts, and the server's release "
    "and settings",
    "For letters, help pages and other free text: only whether the words are the same",
    "For account, phone and mailer numbers, the resale certificate's amounts, the location and "
    "lists of lots: only whether they are filled in, so two different ones are not listed",
)
NOT_CONTENTS = (
    "Keys or passwords, or any part of one",
    "People, homes, balances, payments or any other record",
    "The words of letters, notes, addresses or citations",
)


# --- The file ---------------------------------------------------------------------------------


def may_use(user) -> bool:
    return policy.can(user, PERMISSION)


def sections_for(actor) -> list[Section]:
    """The sections this person may see in the portal."""
    return [s for s in SECTIONS if any(policy.can(actor, p) for p in s.may)]


def _audit(action, actor, request=None, **metadata):
    from audit.services import record_event

    record_event(action, actor=actor, request=request, metadata=metadata)


def collect(actor, salt: str) -> tuple[dict, dict]:
    """({section: {setting: item}}, {section: why it could not be read})."""
    words = _Words(salt)
    found, problems = {}, {}
    for section in sections_for(actor):
        try:
            found[section.key] = section.collect(words)
        except CompareError as exc:
            problems[section.key] = str(exc)
    return found, problems


def _here(actor, salt: str) -> tuple[dict, dict]:
    from core import env_appearance

    found, problems = collect(actor, salt)
    about = {
        "address": settings.PORTAL_BASE_URL,
        "version": settings.APP_RELEASE,
        "site": env_appearance.key(),
        "sections": found,
    }
    return about, problems


def left_out(actor) -> list[dict]:
    """The sections that can't be read now, so a file saved here would not hold them."""
    _found, problems = collect(actor, "")
    return [
        {"title": s.title, "problem": problems[s.key]}
        for s in sections_for(actor)
        if s.key in problems
    ]


def snapshot(*, actor, request=None) -> str:
    """This portal's settings file, for the other portal to compare with."""
    policy.require(actor, PERMISSION, request=request)
    salt = secrets.token_hex(16)
    about, _problems = _here(actor, salt)
    text = json.dumps(
        {
            "kind": KIND,
            "format": FORMAT,
            "made": timezone.now().strftime("%Y-%m-%dT%H:%MZ"),
            "salt": salt,
            **about,
        },
        indent=1,
        sort_keys=True,
    )
    try:
        read_file(text.encode("utf-8"))  # as the other portal will
    except CompareError as exc:
        raise CompareError(
            "This portal's set-up is larger than a settings file can hold, so the other portal "
            "could not read it. Nothing was saved."
        ) from exc
    _audit("config.settings_saved", actor, request, sections=len(about["sections"]))
    return text


def filename() -> str:
    host = re.sub(r"^https?://", "", settings.PORTAL_BASE_URL)
    stem = re.sub(r"[^a-z0-9]+", "-", host.lower()).strip("-") or "portal"
    return f"{stem}-{timezone.localdate():%Y-%m-%d}{FILE_SUFFIX}"


def _no_duplicates(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise CompareError(WRONG_FILE)
    return out


def _refuse_constant(_name):
    raise CompareError(WRONG_FILE)


def _string(value, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or "\x00" in value:
        raise CompareError(WRONG_FILE)
    try:
        value.encode("utf-8")  # JSON can carry half a character, which no page can show
    except UnicodeEncodeError as exc:
        raise CompareError(WRONG_FILE) from exc
    return value


FILE_KEYS = frozenset({"kind", "format", "made", "salt", "address", "version", "site", "sections"})


def read_file(raw: bytes) -> dict:
    """The checked contents of a settings file."""
    from community import config_transfer
    from core import env_appearance

    if len(raw) > MAX_FILE_BYTES:
        raise CompareError("The file is too large to be a settings file.")
    if raw.startswith(config_transfer.MAGIC.encode("ascii")):
        raise CompareError(LOCKED_FILE)
    try:
        data = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_no_duplicates,
            parse_constant=_refuse_constant,
        )
    except (ValueError, RecursionError) as exc:
        raise CompareError(WRONG_FILE) from exc
    if (
        not isinstance(data, dict)
        or data.get("kind") != KIND
        or type(data.get("format")) is not int
    ):
        raise CompareError(WRONG_FILE)
    if data["format"] > FORMAT:
        raise CompareError(
            "This file was saved by a newer version of the portal. Compare from that portal "
            "instead: save this portal's settings and choose the file there."
        )
    if data["format"] != FORMAT or set(data) != FILE_KEYS:
        raise CompareError(WRONG_FILE)
    if not re.fullmatch(r"[0-9a-f]{32}", _string(data["salt"], 32)):
        raise CompareError(WRONG_FILE)
    made = _string(data["made"], 20)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", made):
        raise CompareError(WRONG_FILE)
    try:
        data["made_at"] = datetime.fromisoformat(made)
    except ValueError as exc:
        raise CompareError(WRONG_FILE) from exc
    if not 2020 <= data["made_at"].year <= 2100:  # the first and last years have no local time
        raise CompareError(WRONG_FILE)
    _string(data["address"], MAX_RAW)
    # A portal whose VERSION can't be read says "unknown".
    if _string(data["version"], 20) != "unknown" and not _version(data["version"]):
        raise CompareError(WRONG_FILE)
    if _string(data["site"], 20) not in env_appearance.NAMES:
        raise CompareError(WRONG_FILE)
    if not isinstance(data["sections"], dict) or len(data["sections"]) > 100:
        raise CompareError(WRONG_FILE)
    for name, items in data["sections"].items():
        _string(name, MAX_KEY)
        if not isinstance(items, dict) or len(items) > MAX_ITEMS:
            raise CompareError(WRONG_FILE)
        for key, item in items.items():
            _string(key, MAX_KEY)
            if not isinstance(item, dict) or set(item) != {"label", "raw", "shown"}:
                raise CompareError(WRONG_FILE)
            _string(item["label"], MAX_LABEL)
            _string(item["raw"], MAX_RAW)
            _string(item["shown"], MAX_SHOWN)
    return data


# --- Comparing --------------------------------------------------------------------------------


@dataclass
class Difference:
    label: str
    here: str
    there: str
    why: str = ""  # why it is expected, or what is wrong; "" for a plain difference


@dataclass
class SectionResult:
    section: Section
    look: list[Difference] = field(default_factory=list)
    expected: list[Difference] = field(default_factory=list)
    same: int = 0
    problem: str = ""  # why it was not compared


@dataclass
class Comparison:
    here: dict
    there: dict
    sections: list[SectionResult]
    live: str = ""  # which portal is the live one: HERE, THERE or "" (can't tell)

    @property
    def look(self) -> int:
        return sum(len(s.look) for s in self.sections)

    @property
    def to_look_at(self) -> list[SectionResult]:
        return [s for s in self.sections if s.look]

    @property
    def as_expected(self) -> list[SectionResult]:
        return [s for s in self.sections if s.expected]

    @property
    def expected(self) -> int:
        return sum(len(s.expected) for s in self.sections)

    @property
    def same(self) -> int:
        return sum(s.same for s in self.sections)

    @property
    def not_compared(self) -> list[SectionResult]:
        return [s for s in self.sections if s.problem]


OWN_ADDRESS = "Each portal has its own address."
OWN_KIND = "The live portal and the test portal are not the same type of site."
OWN_COLOR = "The test portal uses another color so the two are easy to tell apart."
TEST_ONLY = "Only a test portal may do this."
OWN_ACCOUNT = "Each portal may use its own account or address with this service."
LIVE_ONLY = "Only the live portal takes real payments or mails real letters."
LIVE_ONLY_USPS = "Only the live portal follows real mail."
TEST_FIRST = "New releases go to the test portal first."
OTHER_RELEASE = "The two portals run different releases, and only one of them has this setting."

ALWAYS_EXPECTED = {
    ("server", "address"): OWN_ADDRESS,
    ("server", "site"): OWN_KIND,
    ("server", "stage"): OWN_KIND,
    ("server", "scheme"): OWN_COLOR,
}
# Expected only when the live portal has the first value, or the test portal the
# second: the other way round is exactly what the page must point out.
ONE_WAY = {
    ("server", "auto_install"): ("0", "1", TEST_ONLY),
    ("server", "demo_allowed"): ("0", "1", TEST_ONLY),
    ("server", "mail_goes_to"): (EVERYONE, (TESTERS, ONE_ADDRESS), TEST_ONLY),
    ("server", "seat_second"): ("1", "0", "The live portal always needs it."),
    ("services", "payments_live"): ("1", "0", LIVE_ONLY),
    ("services", "stripe.mode"): (LIVE_KEY, TEST_KEY, LIVE_ONLY),
    ("services", "postgrid.mode"): (LIVE_KEY, TEST_KEY, LIVE_ONLY),
    ("services", "docupost.mode"): (LIVE_KEY, TEST_KEY, LIVE_ONLY),
    ("services", "click2mail.CLICK2MAIL_ENVIRONMENT"): ("production", "staging", LIVE_ONLY),
    ("services", "usps.USPS_IV_ENVIRONMENT"): ("production", "cat", LIVE_ONLY_USPS),
    ("services", "test_box.TEST_BOX_PUBLIC_KEY"): ("1", "0", "Pasted on the live portal only."),
    ("services", "test_box.PRODUCTION_COPY_PUBLIC_KEY"): (
        "0",
        "1",
        "Pasted on the test box only.",
    ),
}


# Wrong on that portal whatever the other one has, so listed even when both are
# the same: real money or real mail from the test portal, and test-only
# behavior on the live one.
TEST_CAN_CHARGE = "The test portal could take real payments."
TEST_CAN_MAIL = "The test portal could mail real letters."
WRONG_ON_TEST = {
    ("services", "payments_live"): ("1", TEST_CAN_CHARGE),
    ("services", "stripe.mode"): (LIVE_KEY, TEST_CAN_CHARGE),
    ("services", "postgrid.mode"): (LIVE_KEY, TEST_CAN_MAIL),
    ("services", "docupost.mode"): (LIVE_KEY, TEST_CAN_MAIL),
    ("services", "click2mail.CLICK2MAIL_ENVIRONMENT"): ("production", TEST_CAN_MAIL),
    ("server", "mail_goes_to"): (EVERYONE, "The test portal could email real people."),
}
WRONG_ON_LIVE = {
    ("server", "demo_allowed"): ("1", "The live portal still allows demo data."),
    ("server", "mail_goes_to"): (
        (TESTERS, ONE_ADDRESS),
        "The live portal's email does not reach the people it is for.",
    ),
}


def _is(item: dict | None, wanted: str | tuple[str, ...]) -> bool:
    values = (wanted,) if isinstance(wanted, str) else wanted
    return item is not None and item["raw"] in values


_RELEASE = re.compile(r"\d{1,4}\.\d{1,4}\.\d{1,4}", re.ASCII)


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split(".")) if _RELEASE.fullmatch(text) else ()


HERE, THERE = "here", "there"


def _live_side(here: dict, there: dict, said: str = "") -> str:
    """Which portal is the live one: as the person said, else from the kind of
    site each is; "" when both say the same kind (neither, or both, on the
    production stage)."""
    from core import env_appearance

    if said in (HERE, THERE):
        return said

    live = env_appearance.PRODUCTION
    if (here["site"] == live) == (there["site"] == live):
        return ""
    return HERE if here["site"] == live else THERE


def what_is_wrong(section: str, key: str, a: dict | None, b: dict | None, live: str) -> str:
    """What is wrong with a setting on the portal that has it, or "". Needs to
    know which portal is live."""
    if not live:
        return ""
    on_live, on_test = (b, a) if live == THERE else (a, b)
    for item, table in ((on_test, WRONG_ON_TEST), (on_live, WRONG_ON_LIVE)):
        wrong = table.get((section, key))
        if wrong and _is(item, wrong[0]):
            return wrong[1]
    return ""


def why_expected(section: str, key: str, a: dict | None, b: dict | None, live: str) -> str:
    """Why a difference is expected, or "" when it needs a look. ``a`` is this
    portal's setting and ``b`` the other's; ``live`` as :func:`_live_side`."""
    if (section, key) in ALWAYS_EXPECTED:
        return ALWAYS_EXPECTED[(section, key)]
    if a is None or b is None:
        return ""
    if (section, key) in ONE_WAY:
        on_live, on_test, why = ONE_WAY[(section, key)]
        first, second = (b, a) if live == THERE else (a, b)
        return why if live and _is(first, on_live) and _is(second, on_test) else ""
    if section == "server" and key == "version" and live:
        first, second = (b, a) if live == THERE else (a, b)
        old, new = _version(first["raw"]), _version(second["raw"])
        return TEST_FIRST if old and new > old else ""
    # An account name, sender or bucket: a service's own free text.
    if section == "services" and a["raw"].startswith("w:") and b["raw"].startswith("w:"):
        return OWN_ACCOUNT
    return ""


def _sides(a: dict | None, b: dict | None) -> tuple[str, str]:
    missing = "Not there"
    here = missing if a is None else (a["shown"] or "Blank")
    there = missing if b is None else (b["shown"] or "Blank")
    if a and b and a["raw"].startswith("w:") and b["raw"].startswith("w:") and here == there:
        there = f"{there}, different words"
    return here, there


_ACCOUNT_PARTS = (".kind", ".parent", ".active", ".line")


def _item_of(key: str) -> str:
    """The item a detail belongs to, "" for an item itself. An account's number
    may have a dot of its own (``account.6000.1``)."""
    if key.startswith("account."):
        return next((key.removesuffix(p) for p in _ACCOUNT_PARTS if key.endswith(p)), "")
    return key.rpartition(".")[0]


def _told_by_its_item(key: str, mine: dict, theirs: dict) -> bool:
    """A detail (``stripe.mode``) only one side has because its item
    (``stripe``) is missing or different on the other: the item's own row
    already says so."""
    head = key
    while head := _item_of(head):
        a, b = mine.get(head), theirs.get(head)
        if a and b and key.endswith(".citation"):
            return False  # the item's row tells of the value, not of a missing citation
        if a or b:
            return not (a and b and a["raw"] == b["raw"])
    return False


SAME_NAME = "The same name on both, under another number."


def _by_name(mine: dict, theirs: dict) -> tuple[dict, list[Difference]]:
    """The other portal's books with its accounts under this portal's numbers
    where only the number differs, and those renumbered accounts. Accounts are
    matched by number first; one left over on each side with the same name (and
    no other of that name) is the same account."""

    def left_over(books: dict, other: dict) -> dict[str, list[str]]:
        names: dict[str, list[str]] = {}
        for key, item in books.items():
            merged = item["raw"].startswith("merged:")
            account = key.startswith("account.") and not _item_of(key)
            if account and key not in other and not merged:
                names.setdefault(" ".join(item["raw"].lower().split()), []).append(key)
        return names

    here, there = left_over(mine, theirs), left_over(theirs, mine)
    renamed = {
        there[name][0]: keys[0]
        for name, keys in here.items()
        if len(keys) == 1 and len(there.get(name, [])) == 1
    }
    numbers = {a.partition(".")[2]: b.partition(".")[2] for a, b in renamed.items()}
    out = {}
    for key, item in theirs.items():
        head = (_item_of(key) or key) if key.startswith("account.") else key
        names_one = (".parent",) if key.startswith("account.") else (".account",)
        if key.startswith("mapping.") or key.endswith(names_one):
            # These name an account by its number: the renumbered one is the same.
            item = {**item, "raw": numbers.get(item["raw"], item["raw"])}
        elif item["raw"].startswith("merged:"):
            into = item["raw"].removeprefix("merged:")
            item = {**item, "raw": f"merged:{numbers.get(into, into)}"}
        out[renamed.get(head, head) + key[len(head) :]] = item
    rows = [
        Difference(
            f"Account {mine[b]['shown']}: number",
            numbers[a.partition(".")[2]],
            a.partition(".")[2],
            SAME_NAME,
        )
        for a, b in renamed.items()
    ]
    return out, rows


def _wrong_by_itself(section: str, here: dict, there: dict, live: str) -> list[Difference]:
    """What is wrong on one portal when the other's side of the section is not
    known: a test portal that takes real payments is wrong either way."""
    mine, theirs = (side.get("sections", {}).get(section, {}) for side in (here, there))
    out = []
    for key, item in (mine or theirs).items():
        a, b = (item, None) if mine else (None, item)
        wrong = what_is_wrong(section, key, a, b, live)
        if wrong:
            shown = item["shown"] or "Blank"
            unknown = "Not known"
            sides = (shown, unknown) if mine else (unknown, shown)
            out.append(Difference(item["label"], *sides, wrong))
    return out


def compare(*, actor, raw: bytes, live: str = "", request=None) -> Comparison:
    """This portal's settings beside a file saved on another portal."""
    policy.require(actor, PERMISSION, request=request)
    there = read_file(raw)
    here, problems = _here(actor, there["salt"])
    live = _live_side(here, there, live)
    other_release = here["version"] != there["version"]
    results = []
    for section in sections_for(actor):
        result = SectionResult(section)
        results.append(result)
        if section.key in problems:
            result.problem = f"This portal's could not be read: {problems[section.key]}"
            result.look.extend(_wrong_by_itself(section.key, {}, there, live))
            continue
        if section.key not in there["sections"]:
            result.problem = (
                "Not in the file: whoever saved it does not see these settings there, or they "
                "could not be read."
            )
            result.look.extend(_wrong_by_itself(section.key, here, {}, live))
            continue
        mine, theirs = here["sections"][section.key], there["sections"][section.key]
        if section.key == "books":
            theirs, renumbered = _by_name(mine, theirs)
            result.look.extend(renumbered)
        for key in [*mine, *(k for k in theirs if k not in mine)]:
            a, b = mine.get(key), theirs.get(key)
            wrong = what_is_wrong(section.key, key, a, b, live)
            if wrong:
                result.look.append(Difference((a or b)["label"], *_sides(a, b), wrong))
                continue
            if a and b and a["raw"] == b["raw"]:
                result.same += 1
                continue
            if (a is None or b is None) and _told_by_its_item(key, mine, theirs):
                continue
            why = why_expected(section.key, key, a, b, live)
            one_sided = (a is None or b is None) and not key.endswith(".citation")
            if not why and section.fixed and other_release and one_sided:
                why = OTHER_RELEASE
            label = (a or b)["label"]
            diff = Difference(label, *_sides(a, b), why)
            (result.expected if why else result.look).append(diff)
    seen = {r.section.key for r in results}
    results += [
        SectionResult(s, problem="It is in the file, but you may not see these settings here.")
        for s in SECTIONS
        if s.key in there["sections"] and s.key not in seen
    ]
    result = Comparison(here, there, results, live)
    _audit(
        "config.compared",
        actor,
        request,
        look=result.look,
        expected=result.expected,
        same=result.same,
    )
    return result
