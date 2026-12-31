import re

from django import template
from django.urls import reverse

from core import conflicts, policy

register = template.Library()


@register.simple_tag
def alone_words(obj=None) -> str:
    """ "approved alone in setup mode" or "approved alone (sole board
    member)" (D177), by the record behind ``obj``."""
    from core import setup_mode

    return setup_mode.alone_words(obj)


@register.filter
def can(user, action: str) -> bool:
    """{% if user|can:"lot.view_all" %} - the same policy the views enforce."""
    return bool(user and user.is_authenticated and policy.can(user, action))


@register.filter
def can_view_deed(user, change) -> bool:
    """{% if user|can_view_deed:ch %} - the deed download's own check (0.89.0:
    the manager was offered a deed link that answers 404)."""
    from community.account_views import can_view_deed as check

    return bool(user and user.is_authenticated and check(user, change))


@register.filter
def cents(value) -> str:
    """{{ amount_cents|cents }} -> $1,234.56"""
    from core.money import format_cents

    return format_cents(value) if value is not None else ""


@register.filter
def variance(actual, budget) -> str:
    """{{ actual|variance:budget }} (cents) -> "+$1,200.00" or "-$350.00" with a real
    minus sign: the plain difference, no judgement and no colour."""
    from core.money import format_cents

    if actual is None or budget is None:
        return ""
    diff = int(actual) - int(budget)
    if diff == 0:
        return "$0.00"
    return ("+" if diff > 0 else "\u2212") + format_cents(abs(diff))


@register.filter
def dr_minutes(seconds) -> str:
    """{{ dr.restore_seconds|dr_minutes }} -> "14 min 05 s" (D137)."""
    from core.dr_test import minutes_text

    return minutes_text(seconds)


@register.simple_tag
def server_channels() -> dict:
    """Which channels to the server answer (D136), for the one "Tasks can't
    start" notice of the Server tasks pages (WP-BOARD-010)."""
    from core import browser_ops

    return browser_ops.server_channels()


@register.simple_tag
def max_upload_bytes() -> int:
    """The most one form submission may carry (all its files together)."""
    from core.uploads import max_request_bytes

    return max_request_bytes()


@register.filter
def bp_percent(value) -> str:
    """{{ rate_bp|bp_percent }} -> 2.5% (basis points read as a percent)."""
    from community.rules import bp_display

    if value in (None, ""):
        return ""
    return f"{bp_display(int(value))}%"


@register.filter
def cents_plain(value) -> str:
    """{{ amount_cents|cents_plain }} -> 1234.56 (for form inputs)."""
    if value is None:
        return ""
    sign = "-" if value < 0 else ""
    value = abs(int(value))
    return f"{sign}{value // 100}.{value % 100:02d}"


def _logo_size(logo, size: int) -> tuple[int, int]:
    """Width and height in pixels for a logo shown ``size`` px high."""
    ratio = (logo.width / logo.height) if logo.width and logo.height else 1
    return max(1, round(size * min(ratio, 6))), size


def _scheme_logo(context, logo):
    """The default leaf in the viewer's color scheme (D182); an uploaded logo
    is shown as it is."""
    import dataclasses

    from django.templatetags.static import static

    from core import palettes, scheme_icons

    scheme = context.get("ui_scheme")
    if not logo.is_default or scheme not in palettes.BY_KEY:
        return logo
    return dataclasses.replace(
        logo, url=static(scheme_icons.static_path(scheme, "logo.svg")), content_type="image/svg+xml"
    )


@register.simple_tag(takes_context=True)
def site_logo_img(context, size: int = 34, extra_class: str = ""):
    """{% site_logo_img 34 %} -> the logo picture alone, ``size`` px high
    (the uploaded logo, else the default leaf mark; D126). The picture's text
    alternative is empty: the association's name is printed beside it."""
    from django.utils.html import format_html

    from community import branding

    logo = _scheme_logo(context, branding.logo("mark"))
    width, height = _logo_size(logo, int(size))
    return format_html(
        '<img class="site-logo-img {}" src="{}" width="{}" height="{}" alt="">',
        extra_class,
        logo.url,
        width,
        height,
    )


@register.simple_tag(takes_context=True)
def site_logo(context, kind: str = "lockup", size: int = 34):
    """{% site_logo %} -> the logo with the association's name as text beside
    it ("lockup", the default), or {% site_logo "mark" 32 %} for the picture
    alone. The name comes from settings, never from the picture, unless the
    uploaded picture already contains it."""
    from django.template.loader import render_to_string

    from community import branding

    logo = _scheme_logo(context, branding.logo(kind if kind in ("mark", "lockup") else "lockup"))
    width, height = _logo_size(logo, int(size))
    return render_to_string(
        "partials/site_logo.html", {"logo": logo, "width": width, "height": height}
    )


@register.filter
def first_name(display_name) -> str:
    """ "Jordan Reyes (demo)" -> "Jordan" for "Welcome back, Jordan" (owner,
    2026-12-02); "" for a login with no person record (its email is never
    used as a name)."""
    name = str(display_name or "").replace("(demo)", "").strip()
    if not name or "@" in name:
        return ""
    return name.split()[0]


@register.simple_tag
def icon(name: str, extra_class: str = ""):
    """{% icon "home" %} -> inline <svg> using the self-hosted sprite."""
    from django.templatetags.static import static
    from django.utils.html import format_html

    return format_html(
        '<svg class="icon {}" aria-hidden="true" focusable="false"><use href="{}#{}"></use></svg>',
        extra_class,
        static("img/icons.svg"),
        name,
    )


# Workflow and record states -> (label, tone). Unknown states fall back to a
# readable label and a neutral tone.
_TONES = {
    "success": {
        "approved",
        "applied",  # a reserve study import applied (0.55)
        "confirmed",
        "approved_with_conditions",
        "paid",
        "completed",
        "fulfilled",
        "issued",
        "cured",
        "closed",
        "held",
        "entered",  # a service's bill entered as an invoice (D-SERVICE-INVOICES)
        "same",  # that bill was already entered by hand
        "adopted",
        "accepted",
        "dismissed",
        "appeal_decided",
        "done",
        "clean",
        "resolved",
        "certified",
        "counted",  # a paper amendment ballot the teller counted (D-AMEND-PAPER)
        "success",
        "active",  # bank feed connection
        "succeeded",  # server task
        "committed",  # statement import (D123)
        "task",  # an anomaly finding turned into a task (D106)
        "recorded",  # board agenda item (D124)
        "noted",  # board agenda item discussed, no decision
        "answered",  # owner's topic request answered
        "published",  # Annual Board Letter (D128)
        "passed",  # disaster recovery test (D137)
        "on_thread",  # an inbound email added to its thread (0.70.0)
        "released",  # a held message sent when mail opened (D178)
        "read",  # an insurance declarations page read (D199)
        "fixed",  # an inspection finding fixed by its work order (D-INSPECT)
    },
    "info": {
        "mine",  # D-ASSISTANT: answered from the person's own records
        "nominations",
        "acknowledged",  # a paper ARC acknowledgement (0.62)
        "received",  # a paper ARC form checked and received (0.71.0)
        "minutes",  # a phone-vote dispute settled by correcting the minutes (0.71.0)
        "revote",  # a phone-vote dispute settled by a new vote (0.71.0)
        "tabled",  # a live meeting's item tabled to the next meeting (0.90.0)
        "no_action",  # a live meeting's item that needed no action (0.90.0)
        "owner_vote",  # a live meeting's question sent to an owner vote (0.90.0)
        "redirected",  # an outside thread email sent to testers only (0.73.0)
        "ai_off",  # a declarations page attached, AI reading off (D199)
        "not_scanned",  # a declarations page waiting for its malware scan (D199)
        "work_order",  # an inspection finding being fixed by a work order (D-INSPECT)
    },
    "warning": {
        "cut_off",
        "not_found",  # D-ASSISTANT: not in the documents
        "inbox",  # an inbound email waiting in the Inbox (0.70.0)
        "pending_approval",
        "submitted",
        "in_review",
        "in_progress",
        "noticed",
        "responded",
        "hearing",
        "appeal",
        "assigned",
        "reminder_sent",
        "second_reminder",
        "payment_plan",
        "awaiting_approval",
        "awaiting_code",
        "mapping",  # statement import: columns to choose (D123)
        "preview",  # statement import: waiting for a person to confirm
        "open",
        "pending",
        "queued",
        "reading",  # an added document being sorted (D-ADD-DOC)
        "choose",
        "handing",
        "sending",  # a text message being handed over (D-TEXT-CHOICES)
        "scheduled",
        "draft",
        "waiting",
        "voting",
        "neighbors",
        "objected",
        "needs_reauth",  # bank feed connection
        "processing",
        "requested",  # server task
        "trying",  # failed work the portal runs again (D-FAILED-WORK)
        "sealing",  # server task: the worker hands the token over (D-KEYS)
        "running",  # server task
        "approval",  # server task: waiting for a board member (D136)
        "input",  # server task: approved, waiting for the sysadmin (D136)
        "invited",  # vendor onboarding (D79)
        "approved_pending_permit",  # ARC: waiting for the township permit (D119)
        "changes_requested",  # ARC: sent back to the owner (owner 2026-12-01)
        "permit_review",  # ARC: the permit is being checked (D119)
        "facts",  # Annual Board Letter (D128)
        "drafting",
        "board_review",
        "returned",  # vendor onboarding: back with the vendor
        "planned",  # capital project (D83)
        "reported",  # insurance claim (D85)
        "under_review",  # insurance claim (D85)
        "proposed",  # board agenda item (D124)
        "sent",  # board agenda item sent for approval
        "considering",  # owner's topic request being considered
        "lapsed",  # written consent without the approvals by its deadline
    },
    "danger": {
        "denied",
        "rejected",
        "invalid",  # a paper amendment ballot that is not valid (D-AMEND-PAPER)
        "late",  # a paper amendment ballot received after voting closed
        "upheld",
        "referred",
        "expired",
        "code_expired",
        "code_locked",
        "infected",
        "overdue",
        "declined",
        "failed",
        "failure",
        "mismatch",
        "unreachable",
        "refused",  # server task
        "bouncing",  # an outside thread email not sent: the address bounces (0.73.0)
        "canceled",  # a refund Stripe canceled: the money did not go back (D-REFUND-RECEIPT)
    },
    "neutral": {
        "new",  # a text to the helper (D-SMS-HELPER)
        "replying",
        "ignored",
        "filed",  # an inbound email filed (0.70.0)
        "junk_deleted",  # junk deleted from the Inbox (0.70.0)
        "void",
        "discarded",  # statement import (D123)
        "skipped",  # a held message whose recipient failed the re-check (D178)
        "withdrawn",
        "cancelled",
        "revoked",
        "dropped",
        "unscanned",
        "disconnected",
        "no_response",  # an ARC neighbor who did not answer (0.48.0)
        "hidden",  # a vendor review the board hid (D140)
        "kept",  # a reported vendor review the board kept visible (D140)
        "removed",  # a review photo its writer took off (D140)
        "nothing",  # a service's bill its credits covered: no invoice (#592)
        "direct",  # a reversal proposal closed: reversed directly (0.54.0 BUG-007)
    },
}
_LABELS = {
    "nothing": "Nothing left to pay",
    "pending_approval": "Awaiting approval",
    "needs_reauth": "Needs reconnecting",
    "in_review": "In review",
    "noticed": "Notice sent",
    "approved_with_conditions": "Approved with conditions",
    "appeal_decided": "Appeal decided",
    "reminder_sent": "Reminder sent",
    "second_reminder": "Second reminder",
    "payment_plan": "Payment plan",
    "awaiting_approval": "Awaiting approval",
    "awaiting_code": "Awaiting code",
    "code_expired": "Code expired",
    "code_locked": "Locked",
    "in_progress": "In progress",
    "submitted": "Submitted",
    "referred": "Referred to counsel",
    "neighbors": "Awaiting neighbor acknowledgments",
    "hidden": "Hidden by the board",
    "removed": "Removed by the writer",
    "direct": "Reversed directly",
}


def status_parts(state: str, label: str | None = None) -> tuple[str, str]:
    state = (state or "").lower()
    tone = next((t for t, states in _TONES.items() if state in states), "neutral")
    text = label or _LABELS.get(state) or state.replace("_", " ").capitalize()
    return text, tone


@register.simple_tag
def status(state: str, label: str = ""):
    """{% status obj.state %} -> a colored, human-readable badge."""
    from django.utils.html import format_html

    text, tone = status_parts(state, label or None)
    return format_html('<span class="status tone-{}">{}</span>', tone, text)


@register.filter
def state_label(state: str) -> str:
    return status_parts(state)[0]


_DANGER_ACTIONS = {
    "void",
    "void_approved",
    "cancel",
    "reject",
    "deny",
    "dismiss",
    "withdraw",
    "return_incomplete",
    "refer",
    "uphold",
    "revoke",
    "decline",
}


@register.filter
def is_danger(action: str) -> bool:
    """Workflow steps that close or refuse something get a confirm and red styling."""
    return action in _DANGER_ACTIONS


@register.simple_tag(takes_context=True)
def page_label(context, name):
    """A shared page's heading, "Manage …" on the board's side (0.78.0,
    core.nav_labels.page_label)."""
    from core import nav_labels

    return nav_labels.page_label(name, context.get("request"))


@register.simple_tag(takes_context=True)
def feature_on(context, url_name: str) -> bool:
    """{% feature_on "elections" as on %}: is this page's feature switched on?"""
    from core import features

    return features.url_name_enabled(url_name, context.get("request"))


@register.filter
def list_messages(messages) -> dict:
    """Split flashed messages into errors (announced at once) and the rest."""
    errors, others = [], []
    for message in messages:
        (errors if "error" in (message.tags or "").split() else others).append(message)
    return {"errors": errors, "others": others}


@register.filter
def plain_citation(value) -> str:
    """A recorded citation without the old reminder to ask a lawyer
    (community/pa_law.py)."""
    from community import pa_law

    return pa_law.plain_citation(str(value or ""))


@register.filter
def phone(value) -> str:
    """A stored phone number for people: (215) 555-0100 (core/phones.py)."""
    from core import phones

    return phones.display(str(value or ""))


@register.filter
def short_date(value) -> str:
    """{{ d|short_date }}: "Nov 3" this month, "Nov 3, 2027" otherwise."""
    from core.dates import short_date as _short

    return _short(value)


@register.filter
def humanize_action(action: str) -> str:
    """ "invoice.approve" -> "Invoice: approve"; "request_changes" -> "Request changes"."""
    text = (action or "").replace("_", " ")
    if "." in text:
        head, _, tail = text.partition(".")
        return f"{head.capitalize()}: {tail.replace('.', ' ')}"
    return text.capitalize()


@register.filter
def audit_label(action: str) -> str:
    """An audit action in plain words, from its registered description
    ("Person added to the community register"), else humanized (WT-022)."""
    from audit.actions import ACTIONS

    spec = ACTIONS.get(action or "")
    return spec.description if spec else humanize_action(action)


@register.filter
def pairs(mapping) -> list:
    """A dict's (key, value) pairs for a template loop. ``{{ d.items }}`` looks
    up the key "items" first, so a record whose details hold an "items"
    count broke the page (Sysadmin activity, 0.50.0)."""
    return list(mapping.items()) if isinstance(mapping, dict) else []


@register.filter
def step_label(event) -> str:
    """A workflow history entry as people see it: the step's own label
    ("Submit for review"), not its code name ("submit")."""
    from core.workflow import REGISTRY

    workflow = REGISTRY.get(getattr(event, "workflow", ""))
    step = workflow.transitions.get(event.action) if workflow else None
    return step.label if step else humanize_action(getattr(event, "action", ""))


@register.filter
def person_name(user, default: str = "") -> str:
    """Who did something, by their community name (0.91 follow-up): the
    Person's display name, never the login's email address. ``default`` when
    there is no login ("the system", "the portal"). Read once per login per
    page, so a list of rows by the same few people costs a query each."""
    if user is None or not getattr(user, "pk", None):
        return default
    from core import request_cache
    from core.people import display_name

    name = request_cache.remember(f"person_name:{user.pk}", lambda: display_name(user))
    return name or default


@register.filter
def audit_name(user, default: str = "") -> str:
    """``person_name`` for audit and approval pages (board, staff, sysadmins):
    a name two logins share adds the login's email, a login with no name on
    record its login number (``core.people.audit_name``)."""
    if user is None or not getattr(user, "pk", None):
        return default
    from core import request_cache
    from core.people import audit_name as name_of

    return request_cache.remember(f"audit_name:{user.pk}", lambda: name_of(user)) or default


@register.simple_tag(takes_context=True)
def actor_label(context, actor) -> str:
    """Who took a workflow step, as an owner may see it (review A4).

    Board, managers and auditors see the login; owners see a role, never a
    staff member's or a previous owner's email address.
    """
    from core import policy

    if actor is None:
        return "automatic"
    viewer = context.get("user")
    if viewer is not None and getattr(viewer, "pk", None) == actor.pk:
        return "you"
    if viewer is not None and policy.can(viewer, "lot.view_all"):
        from core.people import display_name

        return display_name(actor)
    groups = policy.roles_for(actor).groups
    for group, label in (
        (policy.BOARD, "the board"),
        (policy.ARC_REVIEWER, "the architectural committee"),
        (policy.MANAGER, "the management company"),
    ):
        if group in groups:
            return label
    return "an owner"


@register.simple_tag(takes_context=True)
def reviewer_label(context, actor) -> str:
    """A fellow reviewer by name, only on the parts of an ARC request that
    reviewers alone see (votes, who can vote, private opinions): "Remind"
    says who is reminded. The owner's page and letters use ``actor_label``,
    which names nobody."""
    if actor is None:
        return "automatic"
    viewer = context.get("user")
    if viewer is not None and getattr(viewer, "pk", None) == actor.pk:
        return "you"
    from core.people import display_name

    return display_name(actor)


@register.inclusion_tag("partials/thread.html", takes_context=True)
def thread_panel(context, kind, obj, reply_hint=""):
    """The message thread on a request, ARC request, violation or work order.
    ``obj`` was already fetched through its scoping by the page's view.
    ``reply_hint``: for the owner side, show this instead of the message box
    (a page with one formal reply box, e.g. a notice awaiting a response)."""
    from comms import thread_anonymity, thread_people, threads

    user = context["user"]
    acc = threads.access(kind, obj, user)
    rows = thread_anonymity.rows_for(kind, obj.pk)
    entries = [
        (m, threads.byline(m, user, acc, rows)) for m in threads.messages_for(kind, obj, user)
    ]
    if acc.read_internal and kind in thread_people.RECIPIENT_KINDS:
        # Discard as spam or phishing (0.73.0, owner 2026-12-04): board side.
        from core.people import display_name

        found = thread_people.discards(kind, obj.pk)
        for m, by in entries:
            d = m._discard = found.get(m.pk)
            if d is not None:
                who = "you" if d.by_id == user.pk else display_name(d.by)
                by["discarded"] = (
                    f"Discarded as {d.get_why_display().lower()} by {who}: hidden from "
                    "everyone off the board side"
                )
            by["can_discard"] = d is None and thread_people.may_discard(kind, obj, m, user)
    threads.group_bylines(entries)
    return {
        # Replies to several people and Anonymous mode (0.73.0, D-MULTI-REPLY).
        "people": thread_people.panel(kind, obj, user),
        "reply_hint": reply_hint,
        "kind": kind,
        "obj": obj,
        "entries": entries,
        "messages_list": [m for m, _ in entries],
        # One board voice (0.70.0): how a staff reply is signed to the owner.
        "board_voice": threads.board_voice() if kind not in threads.COMMITTEE_KINDS else "",
        # Owner 2026-12-08: the board side's reply is addressed to the person.
        "replying_to": _replying_to(kind, obj, acc),
        # Emailed replies held in the Inbox for this thread (board side, 0.70.0).
        "held": threads.held_emails(kind, obj, user),
        "acc": acc,
        "csrf_token": context.get("csrf_token"),
        "user": user,
    }


def _replying_to(kind, obj, acc) -> str:
    if kind != "request" or not acc.post_internal:
        return ""
    from operations.services import asker_name

    name = asker_name(obj)
    if not name:
        return ""
    if obj.shared_with_household:
        return f"{name} (their household follows it too)"
    return name


@register.inclusion_tag("partials/follow_up.html", takes_context=True)
def follow_up_form(context, kind, obj):
    perms = {
        "violation": "violation.manage",
        "collection": "collections.manage",
        "work_order": "workorder.manage",
    }
    from core.my_items import FOLLOW_UP_ENDED

    user = context["user"]
    return {
        "kind": kind,
        "obj": obj,
        # Own matters (D65): no staff follow-up date on one's own home's matter;
        # none once the matter is finished (WD-BOARD-033).
        "allowed": conflicts.acting_as_staff(user, obj, perms[kind])
        and getattr(obj, "state", "") not in FOLLOW_UP_ENDED[kind],
        "csrf_token": context.get("csrf_token"),
    }


@register.inclusion_tag("partials/no_expense_lines.html", takes_context=True)
def no_expense_lines(context, what):
    """What to do while there is no expense line to choose (a new portal), above
    a form that needs one; nothing once there is one (part 26)."""
    from core import policy
    from operations.models import ExpenseCategory

    return {
        "missing": not ExpenseCategory.objects.filter(active=True).exists(),
        "can_add": all(
            policy.can(context["user"], action) for action in ("books.manage", "budget.manage")
        ),
        "what": what,
    }


@register.inclusion_tag("partials/quick_actions.html", takes_context=True)
def quick_actions(context):
    """Staff shortcuts (core.my_items.quick_actions), e.g. "Record payments received"."""
    from core.my_items import quick_actions as actions_for

    return {"actions": actions_for(context["user"])}


@register.inclusion_tag("partials/home_title.html")
def home_title(lot, level="h1", show_lot_ref=True, prefix=""):
    """A home as a heading (D40): the address is the title, the plat lot
    number a muted subtitle in ``.lot-ref`` (the only place a page outside
    the formal documents may show "Lot N"). ``prefix`` names the page kind
    before the address ("Account:", WD-008)."""
    return {"lot": lot, "level": level, "show_lot_ref": show_lot_ref, "prefix": prefix}


@register.filter
def get_item(mapping, key):
    """{{ dict|get_item:key }} for dictionaries keyed by a variable."""
    try:
        return mapping.get(key)
    except AttributeError:
        return None


def _charge_term(context):
    """The board's word for the monthly charge, read once per render (D42)."""
    from community.terms import charge_term

    cache = context.render_context
    if "charge_term" not in cache:
        cache["charge_term"] = charge_term()
    return cache["charge_term"]


@register.simple_tag(takes_context=True)
def term(context, form: str = "Term") -> str:
    """{% term %} -> Assessment; {% term "terms" %} -> assessments. Forms:
    term, terms, Term, Terms, TERM, TERMS (community/terms.py)."""
    return _charge_term(context).variants().get(form, "")


@register.simple_tag(takes_context=True)
def with_term(context, text: str) -> str:
    """{% with_term "Monthly {term} per home" %}: fills the placeholders."""
    from community.terms import term_text

    return term_text(str(text), _charge_term(context))


@register.simple_tag(takes_context=True)
def hub_crumb(context, hub):
    """The breadcrumb link to a hub ("Settings / "), or nothing when the hub
    would show this person only the page they are on: the menu links straight
    to a one-page hub, so the crumb does too (WT-009)."""
    from django.utils.html import format_html

    from core import navigation
    from core.hub_views import PAGES

    request = context.get("request")
    if request is None:
        return ""
    if hub in navigation.SECTION_HUBS:
        # A work section's overview (D145), when its entry shows for this person.
        groups = policy.roles_for(request.user).groups
        if not navigation.section_hub_shown(request, hub, groups):
            return ""
        section = navigation.SECTION_HUBS[hub][0]
        return format_html('<a href="{}">{} overview</a> / ', reverse(hub), section)
    if hub in navigation.CRUMB_PAGES:
        # A parent page that is not a hub (the Finance overview, D89).
        label, permission = navigation.CRUMB_PAGES[hub]
        if not policy.can(request.user, permission):
            return ""
        target = navigation.CRUMB_TARGETS.get(hub, hub)
        return format_html('<a href="{}">{}</a> / ', reverse(target), label)
    if len(navigation.hub_links(request, hub)) < 2 and not (
        hub == "settings_hub" and policy.can(request.user, "community.manage_rules")
    ):
        return ""
    label = PAGES[hub][0]
    if hub == "settings_hub":
        from core import nav_labels

        label = nav_labels.settings_label(request.user)  # "Site settings" (WD-002)
    return format_html('<a href="{}">{}</a> / ', reverse(hub), label)


# --- Who is acting (D64): decision buttons and confirmations ------------------------------


def _acting_on_page(context) -> bool:
    """The page already says who is acting: a work-section page draws the
    Board strip ("You're acting for the association on this page.", D64)
    unless it is about the viewer's own matter (D65)."""
    nav = context.get("nav") or {}
    return bool(nav.get("board_page")) and not context.get("own_matter")


@register.simple_tag(takes_context=True)
def for_board(context, label):
    """{% for_board "Approve" %}: "Approve for the board" for a board member,
    plain "Approve" on a board-only page whose strip already says so
    (finance review U7)."""
    from core import workflow

    if _acting_on_page(context):
        return label.removesuffix(" (board)")
    return workflow.for_board(label, context.get("user"))


@register.simple_tag
def acting_confirm(text=""):
    """{% acting_confirm "Approve this invoice for payment?" %}: the text plus
    "You're acting for the association." """
    from core import workflow

    return workflow.acting_confirm(text)


@register.filter
def is_own_matter(reason) -> bool:
    """A blocked step's reason is the own-matter rule (D65): the step is
    shown disabled under the one own-home note, without repeating it."""
    return isinstance(reason, conflicts.OwnMatter)


@register.simple_tag
def own_home_note():
    """The note shown, before any button, on a decision about the board
    member's own home: another board member must decide (the service still
    refuses it)."""
    from core import workflow

    return workflow.OWN_HOME_NOTE


@register.simple_tag(takes_context=True)
def step_button(context, t):
    """A workflow step's button label (partials/workflow.html)."""
    from core import workflow

    if workflow.is_decision(t.action):
        if _acting_on_page(context):
            return t.label.removesuffix(" (board)")
        return workflow.for_board(t.label, context.get("user"))
    return t.label


@register.simple_tag
def step_confirm(t):
    """A workflow step's confirmation: its own text, the generic one for a
    step that closes or refuses something, and for a decision who is acting."""
    from core import workflow

    text = t.confirm or (f"{t.label}? This can't be undone." if is_danger(t.action) else "")
    if workflow.is_decision(t.action):
        return workflow.acting_confirm(text or f"{t.label}?")
    return text


@register.simple_tag
def step_effect(t) -> str:
    """What a workflow step sends or changes, beside its button (WD-BOARD-019)."""
    return t.effect


@register.filter
def steps_needing_note(actions) -> list[str]:
    """The labels of the steps that need the shared note (partials/workflow.html)."""
    return [t.label.removesuffix(" (board)") for t in actions or () if t.note_required]


# --- Stage tracker (D99) ------------------------------------------------------------------


@register.inclusion_tag("partials/stages.html", takes_context=True)
def workflow_stages(context, obj):
    """{% workflow_stages obj %}: where the item is on its workflow's declared
    path (core.workflow.Stages), as the signed-in viewer may see it."""
    from core import workflow

    return {"strip": workflow.strip(obj, context.get("user")) if obj is not None else None}


@register.simple_tag(takes_context=True)
def reauth_purpose(context):
    """The task a fresh second-factor check is for (WD-017): from the
    page's ``next`` address, matched against core.reauth_purpose's table."""
    from core import reauth_purpose as purposes

    request = context.get("request")
    if request is None:
        return None
    return purposes.for_next(request.GET.get("next") or request.POST.get("next"))


_ROLE_WORDS = (
    ("owner", "owners"),
    ("authorized_contact", "account contacts"),
    ("view_only_contact", "view-only contacts"),
    ("tenant", "tenants"),
    ("former_owner", "former owners"),
    ("board", "board members"),
    ("manager", "the manager"),
    ("arc_reviewer", "ARC reviewers"),
    ("auditor", "the auditor"),
    ("sysadmin", "system administrators"),
    ("committee_member", "committee members"),
)


@register.simple_tag
def who_can(action) -> str:
    """Plain words for who may open a page refused with this action
    (WD-003): "owners, board members and the manager"; "" for an unknown
    action (the 403 page then says nothing about who)."""
    from core import policy

    groups = policy.PERMISSIONS.get(str(action or ""))
    if not groups:
        return ""
    words = [w for g, w in _ROLE_WORDS if g in groups]
    if not words:
        return ""
    if len(words) == 1:
        return words[0]
    return ", ".join(words[:-1]) + " and " + words[-1]


@register.filter
def voting_label(user):
    """{{ user|voting_label }}: the voting list's name, as the menu shows it:
    "Votes and surveys" for every reader since D-MENUS (owner 2026-12-02)."""
    from core import nav_labels

    return nav_labels.voting_label(user)


# --- Finance words explained (owner 2026-12-02, D-TERMS) -----------------------------------
# {% explain "payables" %} / {% explain "payables" "Payables" here="2 bills waiting" %}: the
# word with a dotted underline and a popover (ledger/finance_words.py). The definition is in
# the page for screen readers (aria-describedby) and shown on hover, focus or tap
# (static/js/app.js, CSS in site.css's "Finance words" block). Off for this login, or a second
# use of the same word on one page: the plain word. Not to be confused with {% term %} (D42).
EXPLAIN_SEEN = "_explain_terms_seen"


def explain_on(request) -> bool:
    """Explanations are drawn for this request: a signed-in person who has not
    turned them off. No request (emails, PDFs): never."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return False
    return bool(getattr(user, "explain_finance_terms", True))


@register.simple_tag(takes_context=True)
def explain(context, key: str, text: str = "", here: str = ""):
    from django.utils.html import format_html

    from ledger import finance_words

    word = finance_words.get(str(key))
    if word is None:
        raise template.TemplateSyntaxError(f"explain: no finance word {key!r}")
    shown = str(text) if text else word.term
    request = context.get("request")
    if request is None:
        return shown  # escaped by the autoescaping of simple tags
    seen = getattr(request, EXPLAIN_SEEN, None)
    if seen is None:
        seen = {}
        setattr(request, EXPLAIN_SEEN, seen)
    if not explain_on(request) or key in seen:
        seen.setdefault(key, 0)
        return shown
    seen[key] = len(seen) + 1
    pop_id = f"xp-{key.replace('_', '-')}-{seen[key]}"
    here_html = format_html('<span class="explain-here">Here: {}</span>', str(here)) if here else ""
    return format_html(
        '<span class="explain" data-explain>'
        '<button type="button" class="explain-term" aria-describedby="{}" aria-expanded="false"'
        ' aria-controls="{}">{}</button>'
        '<span class="explain-pop" id="{}" role="tooltip">'
        '<strong class="explain-name">{}</strong> <span class="explain-def">{}</span>{}'
        "</span></span>",
        pop_id,
        pop_id,
        shown,
        pop_id,
        word.term,
        finance_words.definition(word),
        here_html,
    )


@register.inclusion_tag("partials/explain_toggle.html", takes_context=True)
def explain_toggle(context, always: bool = False):
    """ "Explain finance words" on or off: at the bottom of any page that drew a
    finance word (base.html, after the page's content), and always on My
    profile. Not in a preview as another person (read-only there)."""
    request = context.get("request")
    show = bool(
        request is not None
        and request.user.is_authenticated
        and not getattr(request, "owner_preview", None)
        and (always or getattr(request, EXPLAIN_SEEN, None))
    )
    return {
        "show": show,
        "on": explain_on(request) if request is not None else False,
        "next": request.get_full_path() if request is not None else "/",
        "csrf_token": context.get("csrf_token"),
        "always": always,
    }


@register.simple_tag(takes_context=True)
def my_items_url(context, side: str = "") -> str:
    """{% my_items_url "home" %}: My items listing one side's items, for a
    board or staff member who switches modes (b067: a zone's "See all N"
    opens a list with the same total); plain My items for everyone else."""
    base = reverse("my_items")
    nav = context.get("nav") or {}
    if side in ("home", "board") and nav.get("mode_info"):
        return f"{base}?side={side}"
    return base


@register.inclusion_tag("partials/related_emails.html", takes_context=True)
def related_emails(context, kind, obj):
    """{% related_emails "event" obj %}: emails filed under an item without a
    thread from the Inbox's "File under..." (0.73.0). Board side only: the
    list is empty for anyone who cannot read the Inbox (owners never)."""
    from comms.inbox_filing import related_emails as rows

    user = context.get("user")
    request = context.get("request")
    return {"rows": rows(kind, obj, user, request) if user is not None else []}


@register.filter
def cap99(value):
    """A menu count as shown on its chip: "99+" past 99 (the Inbox, 0.73.0)."""
    try:
        n = int(value)
    except (TypeError, ValueError):
        return value
    return "99+" if n > 99 else str(n)


@register.simple_tag(takes_context=True)
def inbox_claims_words(context):
    """The Inbox count chip's words about who handles the waiting email
    (0.74.0): ": 2 yours, 4 nobody is handling", or ""."""
    from core.my_items import inbox_claims_words as words

    return words(context.get("request"))


@register.simple_tag(takes_context=True)
def clarity_project(context) -> str:
    """Microsoft Clarity's project ID for this page, or "" (community.clarity:
    off, signed out or an excluded page). Marks the request so the
    Content-Security-Policy is widened to Clarity's hosts on this page only."""
    from community import clarity

    request = context.get("request")
    project = clarity.project_for(request)
    if project:
        setattr(request, clarity.LOADED_FLAG, True)
        try:
            if clarity.masking() == clarity.WORDING:
                clarity.mark_unmask(request)
        except Exception:  # fails closed: Strict
            setattr(request, clarity.UNMASK_FLAG, False)
    return project


@register.simple_tag(takes_context=True)
def clarity_unmask(context) -> str:
    """' data-clarity-unmask="True"' on an element that holds only the
    portal's fixed wording, when this page shows it (community.clarity,
    "Show the portal's own wording"); "" otherwise (Strict, Clarity off, an
    excluded page or an HTMX partial). Never put it on an element that holds
    an input, a page title, a breadcrumb or anything from a record."""
    from community import clarity

    if clarity.unmask_on(context.get("request")):
        return _unmask_attr()
    return ""


def _unmask_attr():
    from django.utils.html import format_html

    return format_html(' {}="{}"', "data-clarity-unmask", "True")


def _declared(bound_field, attr: str) -> bool:
    """True when the field's label or help text is the one its form class
    declares (fixed wording); False when the form set it at run time (a lot,
    an amount, a survey question) or the field was added at run time."""
    form = getattr(bound_field, "form", None)
    name = getattr(bound_field, "name", None)
    base = getattr(type(form), "base_fields", {}) if form is not None else {}
    if name not in base:
        return False
    declared = getattr(base[name], attr, None)
    if getattr(bound_field.field, attr, None) != declared:
        return False
    # What the template shows is the bound field's own copy: a view may set
    # it directly (0.79.0 review R-1), so it must match too.
    if attr == "label":
        from django.forms.utils import pretty_name

        expected = declared if declared is not None else pretty_name(name)
        return bound_field.label == expected
    return getattr(bound_field, attr, None) == declared


@register.simple_tag(takes_context=True)
def clarity_field(context, bound_field, part: str = "label") -> str:
    # Forms render without the request (TemplatesSetting renderer); the
    # request's own cache says whether this page shows the wording.
    """The unmask attribute for a form field's label ("label") or help text
    ("help_text"), only when that wording is the form class's own."""
    from community import clarity

    if not clarity.unmask_on(context.get("request")):
        return ""
    if part not in ("label", "help_text") or not _declared(bound_field, part):
        return ""
    return _unmask_attr()


@register.simple_tag
def starter_may_finish(key: str, started_at) -> bool:
    """{% starter_may_finish "books.reopen" req.requested_at as ok %}: the
    approval rule (D181) lets the one who started it finish it alone and its
    notice, if any, has ended (the service still asks the fresh check)."""
    from core import approval_rules

    return approval_rules.starter_may_approve(key) and not approval_rules.notice_waiting(
        key, started_at
    )


@register.simple_tag(takes_context=True)
def starter_could_finish(context, key: str, started_at, amount_cents=None) -> bool:
    """{% starter_could_finish "ledger.writeoff" wo.created_at as ok %}: the
    signed-in starter could complete this alone now (the rule, after its
    notice, or a fallback: setup mode, sole board member, escalation)."""
    from core import approval_rules

    request = context.get("request")
    return approval_rules.starter_could_finish(
        key, getattr(request, "user", None), started_at=started_at, amount_cents=amount_cents
    )


@register.simple_tag(takes_context=True)
def decide_offered(context, key: str, starter_id, started_at=None) -> bool:
    """{% decide_offered "agenda.reply" reply.proposed_by_id reply.created_at as ok %}:
    show the signed-in person the deciding button (``approval_rules.decide_offered``)."""
    from core import approval_rules

    user = getattr(context.get("request"), "user", None)
    return approval_rules.decide_offered(key, user, starter_id, started_at=started_at)


@register.simple_tag(takes_context=True)
def could_agree(context, action) -> bool:
    """{% could_agree pending as ok %}: show the signed-in board member Agree on a
    waiting ``core.delayed`` proposal (``delayed.could_agree``)."""
    from core import delayed

    return delayed.could_agree(action, getattr(context.get("request"), "user", None))


@register.simple_tag
def notice_words(key: str, started_at) -> str:
    """Who may finish a step under its approval rule (D181), for the one who
    started it: "You can approve it yourself from <date> unless another
    board member declines it first." or ""."""
    from core import approval_rules, delayed

    if not approval_rules.starter_may_approve(key):
        return ""
    ends = approval_rules.notice_ends(key, started_at)
    if ends is None:
        return "You can complete it yourself (a fresh passkey or app check is asked)."
    if approval_rules.notice_waiting(key, started_at):
        return (
            f"You can complete it yourself from {delayed.when(ends)}, unless another board "
            "member declines it first."
        )
    return "The notice has ended: you can complete it yourself."


# --- What is missing, and where it is set (D-NEEDS, owner 2026-12-12) ---------------------------
# {% need n %}: a blocker's sentence with a "Set it" link to the exact field where it is set, for a
# viewer who may set it there; otherwise who can. A plain string is shown as it is
# (core/needs.py). {{ text|place_links }}: the place names in prose (flash messages) linked.


@register.simple_tag(takes_context=True)
def need(context, item):
    from core import needs

    request = context.get("request")
    user = getattr(request, "user", None) or context.get("user")
    return needs.render(item, user, getattr(request, "path", ""))


@register.simple_tag
def gemini_papers():
    """Whether the key in use still reads papers, and until when (D-AI-PAID-KEY-OLDER)."""
    from core import ai

    return {"until": ai.papers_warned(), "stopped": ai.papers_stopped()}


@register.filter(needs_autoescape=True)
def place_links(text, user, autoescape=True):
    from core import needs

    return needs.link_places(text, user)


@register.simple_tag(takes_context=True)
def place(context, key, *args, anchor="", text=""):
    """{% place "keys" %}: a place where something is set, by name, linked for a viewer who may
    set things there (core.needs.PLACES); plain words otherwise. ``text`` replaces the name."""
    from django.urls import reverse
    from django.utils.html import escape, format_html

    from core import needs, policy

    where = needs.PLACES[key]
    words = text or where.label
    request = context.get("request")
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return escape(words)
    if not policy.can(user, where.perm):
        return escape(words)
    url = reverse(where.url_name, args=args or needs.DEFAULT_ARGS.get(key, ()))
    return format_html(
        '<a href="{}" class="need-link">{}</a>', f"{url}#{anchor}" if anchor else url, words
    )


@register.simple_tag(takes_context=True)
def linked(context, text):
    """{% linked message %}: ``text`` with the places it names linked for the viewer (the
    request's user, when the template has a request), as ``|place_links``."""
    from core import needs

    request = context.get("request")
    return needs.link_places(text, getattr(request, "user", None))


LAST_SEEN_RELATIVE_DAYS = 14


@register.filter
def last_seen(when) -> str:
    """{{ user.last_login|last_seen }} -> "Today", "Yesterday", "3 days ago"
    (up to two weeks), then the date ("Oct 3, 2026"); "" when never (owner
    2026-12-12, People page). Days are counted in the portal's time zone."""
    if not when:
        return ""
    from django.utils import timezone
    from django.utils.dateformat import format as date_format

    days = (timezone.localdate() - timezone.localdate(when)).days
    if days <= 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    if days < LAST_SEEN_RELATIVE_DAYS:
        return f"{days} days ago"
    return date_format(timezone.localtime(when), "M j, Y")


_FIGURE_LINE = re.compile(r"^(?P<label>.+?): (?P<value>-?\$[\d,]+\.\d\d)$")


@register.filter
def figures(text):
    """An agenda item's description (owner 2026-12-15, the November sweep's
    working): when every line reads "label: $amount", a two-column table with
    the amounts right-aligned; otherwise the text with line breaks, as before."""
    from django.template.defaultfilters import linebreaks_filter
    from django.utils.html import format_html, format_html_join

    def linebreaks(value):
        # 0.118: escaped, then marked safe (the plain utils function left
        # "<p>" showing as text on every agenda item since 0.111).
        return linebreaks_filter(value, autoescape=True)

    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    rows = []
    for ln in lines:
        if ln.startswith("## "):  # a section heading (0.111.0, the sweep's working)
            rows.append((ln[3:], None, ""))
            continue
        m = _FIGURE_LINE.match(ln)
        if m is None:
            # A line with a word value (a date, "the day the board adopts it").
            label, sep, value = ln.rpartition(": ")
            if not sep:
                return linebreaks(text)
            rows.append((label, value, ""))
            continue
        value = m["value"]
        rows.append((m["label"], value, ""))
    if len(rows) < 2 or not any((r[1] or "").lstrip("-").startswith("$") for r in rows):
        return linebreaks(text)
    body = format_html_join(
        "",
        "{}",
        (
            (
                format_html('<tr><th colspan="2" scope="colgroup">{}</th></tr>', label)
                if value is None
                else format_html('<tr><td>{}</td><td class="num">{}</td></tr>', label, value),
            )
            for label, value, _tone in rows
        ),
    )
    return format_html(
        '<table class="table compact figures" data-testid="figures"><tbody>{}</tbody></table>', body
    )


@register.simple_tag(takes_context=True)
def sysadmin_url(context):
    """{% sysadmin_url %} -> where "System administration" opens for the
    signed-in person (``core.sysadmin.home_url``): the dashboard for a
    sysadmin, Task history for the board."""
    from core import sysadmin

    return sysadmin.home_url(context["request"].user)


@register.simple_tag
def notice_approvers(sentence=False):
    """Who approves an owner notice under today's approval rule: "two other board members
    approve it" (comms.owner_comms.who_approves); capitalized as a sentence."""
    from comms import owner_comms

    return owner_comms.approvers_line() if sentence else f"{owner_comms.who_approves()} it"


@register.simple_tag
def confirm_send(what="", on="", unless="", **words):
    """{% confirm_send "the statement" homes=44 email=38 letters=6 cents=750 %}
    inside a form: the question before a formal communication goes out
    (core.send_confirm)."""
    from core import send_confirm

    return send_confirm.field(send_confirm.question(what, **words), on=on, unless=unless)
