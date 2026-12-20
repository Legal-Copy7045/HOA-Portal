"""Server tasks -> Make this the production site (D178, owner 2026-12-08:
"Add a "Make this a production site" which then also prompts to turn off
the Mail Hold").

The one-command installer always writes ``DEPLOYMENT_STAGE=poc``, so a
server meant to be the live portal said "Development site", and the only
way to change it was editing the server's ``.env``. This is that change as
a guarded server task (D136):

* a sysadmin, with a fresh passkey or authenticator check (D168), types
  PRODUCTION; offered only on a POC install that is not the test box
  (D132), and gone once the server is the production site (one way: the
  portal offers no way back);
* the page lists what changes and what blocks it first (``checks``), each
  with a plain fix: demo data refuses it; saved Stripe test keys, the
  Testers list, a short HSTS setting, the admin and debug pages are warned
  about or changed;
* the pre-launch message hold (D173) is switched on in the same transaction
  that asks the server, so nothing reaches the community before a board
  member opens mail (``mailhold.ensure_on``);
* the server agent runs one fixed script (``infra/poc/make-production.sh``)
  that changes only its own settings and puts them back if the portal does
  not come up healthy;
* audited by setting name (``system.production_requested``,
  ``system.production_switched``); the board is emailed before (here) and
  after (``core.task_mail``), and the result page leads to "Open mail to the
  community" (D178 part 2, ``comms/mailhold_release.py``).

No page names a script or a command (D117).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction

from core.models import HostTask

logger = logging.getLogger(__name__)

Kind = HostTask.Kind
CONFIRM_WORD = "PRODUCTION"
HSTS_YEAR = 31536000
# The server settings the switch changes, by name (the audit names these,
# never a value).
SETTINGS = (
    "DEPLOYMENT_STAGE",
    "SEED_DEMO_ALLOWED",
    "EMAIL_REDIRECT_ALL_TO",
    "BOARD_SEAT_SECOND_APPROVAL",
    "ADMIN_ENABLED",
    "DJANGO_DEBUG",
    "SECURE_HSTS_SECONDS",
)

BLOCK, WARN, CHANGE, OK = "block", "warn", "change", "ok"


@dataclass(frozen=True)
class Check:
    key: str
    title: str
    state: str  # block / warn / change / ok
    words: str
    fix: str = ""


def offered() -> bool:
    """A POC install that is not the test box (D132): the only place the
    switch is offered."""
    from core import environment

    return getattr(settings, "DEPLOYMENT_STAGE", "local") == "poc" and not environment.is_test()


def demo_people() -> int:
    """People from demo data: named "... (demo)" or with a reserved
    example address (``community.demo``)."""
    from django.db.models import Q

    from community.demo import DEMO_EMAIL_DOMAINS, DEMO_SUFFIX
    from community.models import Person
    from core.scoping import system_access

    q = Q(display_name__endswith=DEMO_SUFFIX)
    for domain in DEMO_EMAIL_DOMAINS:
        q |= Q(email__iendswith=f"@{domain}") | Q(user__email__iendswith=f"@{domain}")
    with system_access("make production: demo data"):
        return Person.objects.filter(q, merged_into__isnull=True).count()


def _stripe_test_keys() -> bool:
    from core import credentials

    try:
        key = credentials.get("STRIPE_SECRET_KEY") or ""
    except Exception:  # unreadable here: nothing to warn about
        return False
    return key.startswith(("sk_test_", "rk_test_"))


def _testers() -> int:
    from comms.models import Tester

    return Tester.objects.unscoped("testers: testers").count()


def checks() -> list[Check]:
    """What the switch changes and what blocks it, each with a plain fix."""
    from comms import mailhold
    from core import host_tasks
    from core.models import UpdateStatus

    out: list[Check] = []
    demo = demo_people()
    out.append(
        Check(
            "demo",
            "Demo data",
            BLOCK if demo else OK,
            f"{demo} {'person comes' if demo == 1 else 'people come'} from demo data (named "
            "“(demo)” or with an example.com address)."
            if demo
            else "No demo people.",
            "Replace the demo data with the Blank dataset on Settings, Demo data, then load "
            "the real register on Homes and owners, Upload."
            if demo
            else "",
        )
    )
    busy = host_tasks.current()
    updating = UpdateStatus.objects.filter(pk=1, state__in=["requested", "running"]).exists()
    if busy is not None or updating:
        out.append(
            Check(
                "busy",
                "Server busy",
                BLOCK,
                "An update is being installed."
                if updating
                else f"“{busy.get_kind_display()}” is waiting or running.",
                "Ask again once it has finished.",
            )
        )
    from core import release_preview

    preview = release_preview.running()
    if preview is not None:
        # Security review E-2: a preview is code that is not a release; the
        # production site starts only from a release.
        out.append(
            Check(
                "preview",
                "Preview running",
                BLOCK,
                f"This server runs {preview['label']}, which is not a release.",
                "On Use preview, choose Back to the release, then ask again.",
            )
        )
    if not host_tasks.agent_ok():
        out.append(
            Check(
                "agent",
                "Server agent",
                BLOCK,
                "The server's update agent is not answering, so nothing on the server can change.",
                "See System administration, Repair.",
            )
        )
    hold = mailhold.setting_on()
    out.append(
        Check(
            "mail_hold",
            "Pre-launch message hold",
            OK if hold else CHANGE,
            "On: only the board and the sysadmins will get messages."
            if hold
            else "Off now: it is switched on before anything changes, so nothing reaches the "
            "community until a board member opens mail.",
        )
    )
    if _stripe_test_keys():
        out.append(
            Check(
                "stripe",
                "Stripe test keys",
                WARN,
                "Stripe test keys are saved; the production site refuses them, so online "
                "payments stop until live keys are entered.",
                "After the switch, enter the live restricted key on Keys and connections and "
                "switch on live payments there.",
            )
        )
    testers = _testers()
    if testers:
        out.append(
            Check(
                "testers",
                "Testers",
                CHANGE,
                f"The Testers list ({testers}) is cleared when the switch is done: the "
                "production site sends mail as addressed.",
            )
        )
    hsts = int(getattr(settings, "SECURE_HSTS_SECONDS", HSTS_YEAR) or 0)
    if hsts < HSTS_YEAR:
        out.append(
            Check(
                "hsts",
                "HSTS",
                CHANGE,
                "The server's shorter HSTS setting is removed: browsers keep to HTTPS for a year.",
            )
        )
    if getattr(settings, "ADMIN_ENABLED", False) or getattr(settings, "DEBUG", False):
        out.append(
            Check(
                "admin_debug",
                "Admin and debug pages",
                CHANGE,
                "The Django admin and debug pages are switched off (production refuses them).",
            )
        )
    if getattr(settings, "EMAIL_REDIRECT_ALL_TO", ""):
        out.append(
            Check(
                "redirect",
                "Email redirect",
                CHANGE,
                "Email is no longer redirected to one test inbox: it goes as addressed "
                "(the message hold still holds it).",
            )
        )
    return out


def preflight_problem() -> str:
    """Why the switch cannot be asked for now ("" when it can)."""
    if not offered():
        return "Only a server installed as the test system can be made the production site."
    for check in checks():
        if check.state == BLOCK:
            return f"{check.words} {check.fix}".strip()
    return ""


# approval-rule: system.make_production — one sysadmin, a fresh passkey or
# authenticator check, PRODUCTION typed; no second person; the board is
# emailed before and after (D178).
def request_switch(actor, *, request=None, confirmation: str = "") -> HostTask:
    """A sysadmin asks the server to become the production site.
    ``browser_ops.request`` checks the role, the fresh second factor, the
    typed word and the preflight; the message hold goes on in the same
    transaction, so the agent never sees the request with the hold off."""
    from audit.services import record_event
    from comms import mailhold
    from core import browser_ops
    from core.host_tasks import HostTaskRefused

    if not offered():
        raise HostTaskRefused("This server cannot be made the production site.")
    with transaction.atomic():
        task = browser_ops.request(
            actor, Kind.MAKE_PRODUCTION, request=request, confirmation=confirmation
        )
        switched = mailhold.ensure_on(actor=actor, request=request)
        record_event(
            "system.production_requested",
            actor=actor,
            request=request,
            target=task,
            metadata={"settings": ",".join(SETTINGS), "mail_hold_switched_on": switched},
        )
    _tell_board_before(task, actor)
    return task


def _tell_board_before(task, actor) -> None:
    from core.browser_ops import _name, _tell_board, _when

    _tell_board(
        task,
        "Server task: Make this the production site",
        f"{_name(actor)} asked on {_when(task.requested_at)} for this server to become the "
        "production site. The pre-launch message hold is on, so nothing reaches owners until a "
        "board member opens mail to the community and decides which held messages to send. "
        "If you did not expect this, talk to the sysadmins.",
    )


def after_switch(task) -> int:
    """Once the server reports the switch done (``record_finished``, run in
    the recreated web container): the Testers list is cleared, audited by
    count, and the change audited by setting name. Returns how many testers
    were removed. Never on a server that is still a test system."""
    from audit.models import Channel
    from audit.services import record_event
    from comms.models import Tester

    if getattr(settings, "DEPLOYMENT_STAGE", "") != "production":
        return 0
    removed = 0
    try:
        removed, _ = Tester.objects.unscoped("after switch: testers").all().delete()
    except Exception as exc:  # the switch stands; the list stays for a sysadmin to clear
        logger.warning("make_production.testers_not_cleared", extra={"exc": type(exc).__name__})
    record_event(
        "system.production_switched",
        actor=None,
        channel=Channel.CLI,
        target=task,
        metadata={"settings": ",".join(SETTINGS), "testers_removed": removed},
    )
    return removed


def last() -> HostTask | None:
    return HostTask.objects.filter(kind=Kind.MAKE_PRODUCTION).select_related("requested_by").first()
