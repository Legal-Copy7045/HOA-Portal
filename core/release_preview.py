"""System status -> Use preview (D198, owner 0.90.0): try the next release's
combined code on a test system while its full test suite runs.

* Where: off the production stage only (``DEPLOYMENT_STAGE`` is not
  ``production``: the POC, the test box, local development). On the
  production stage the page 404s, the buttons are hidden, this service
  refuses, the server-task list leaves it out, and the server agent and the
  update script refuse it too (``infra/poc/host-tasks.sh``,
  ``infra/poc/update-portal.sh --preview-tag``).
* What: nobody types a branch or a tag. The coordinator publishes a preview
  by pushing a lightweight tag ``preview/<version>-<n>`` at a gated
  integration head; the agent's update check finds the newest such tag on
  GitHub that is on a ``claude/integ-*`` branch there and records it, with
  its commit and the draft notes (the commit's CHANGELOG "Unreleased"
  section), in ``UpdateStatus.preview``. The request copies that tag and
  commit; the agent checks both again before it installs.
* Who: a sysadmin with a fresh passkey or authenticator check, as the
  approval rule ``server.release_preview`` says (starting value: one
  sysadmin; set to a second person, another sysadmin or a board member who
  did not ask approves it on the task's page). The board is emailed and the
  request is audited with ids and labels only (tag, version, commit).
* Back: "Back to the release" is the normal Install now (release notes
  review), which installs the newest release tag again.

Migrations: a preview may apply migrations the release will also have. The
integrator rule (docs/claude/deployment.md): migrations in a pushed preview
are frozen; a later preview or the release never edits or renumbers them.
No page names a script or a command (D117).
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core import policy
from core.host_tasks import HostTaskRefused
from core.models import HostTask

Kind = HostTask.Kind
State = HostTask.State

RULE = "server.release_preview"  # its approval rule (D181, core.approval_rules)
WARNING = "A preview may change before release. Take a backup first."
MIGRATIONS_WARNING = (
    "A preview may change the database the way the release will. Going back to the release "
    "keeps those changes; restore a backup if the release cannot work with them."
)
TAG_RE = re.compile(r"^preview/(\d{1,4}\.\d{1,4}\.\d{1,4})-(\d{1,4})$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_NOTES = 8000


@dataclass(frozen=True)
class Preview:
    tag: str
    version: str
    number: int
    commit: str
    notes: str
    seen_at: datetime.datetime | None
    shortened: bool = False

    @property
    def short(self) -> str:
        return self.commit[:7]

    @property
    def label(self) -> str:
        return f"Preview of {self.version} ({self.short})"

    @property
    def blocks(self):
        """The draft notes as the release notes review shows them (D141)."""
        from core.update_notes import blocks

        return blocks(self.notes)

    @property
    def actions(self) -> list[str]:
        from core.update_notes import action_items

        return action_items(self.notes)


def offered() -> bool:
    """Previews exist only on a POC install (the test box included): the
    stage is exactly "poc", as the server scripts require (lib.sh
    preview_allowed, security review E-5); local development and the
    production stage never offer one."""
    return getattr(settings, "DEPLOYMENT_STAGE", "production") == "poc"


def _status():
    from core.models import UpdateStatus

    return UpdateStatus.objects.filter(pk=1).first()


def _data(status) -> dict:
    raw = getattr(status, "preview", None) if status is not None else None
    return raw if isinstance(raw, dict) else {}


def available(status=None) -> Preview | None:
    """The newest preview the agent recorded, checked again here (shape of
    tag and commit, the version in the tag); None when there is none."""
    if not offered():
        return None
    data = _data(status if status is not None else _status())
    tag = str(data.get("tag") or "")
    commit = str(data.get("commit") or "")
    m = TAG_RE.match(tag)
    if not m or not COMMIT_RE.match(commit):
        return None
    seen = data.get("seen_at")
    seen_at = parse_datetime(seen) if isinstance(seen, str) else None
    return Preview(
        tag=tag,
        version=m.group(1),
        number=int(m.group(2)),
        commit=commit,
        notes=str(data.get("notes") or "")[:MAX_NOTES],
        seen_at=seen_at,
        shortened=data.get("short") is True,
    )


def running(status=None) -> dict | None:
    """The preview the server runs now, as the agent last saw it:
    {"tag", "version", "short", "label"}, or None (a release runs)."""
    status = status if status is not None else _status()
    tag = str(_data(status).get("running_tag") or "")
    m = TAG_RE.match(tag)
    if not m:
        return None
    short = re.sub(r"[^0-9a-f]", "", getattr(status, "running_commit", "") or "")[:7]
    version = m.group(1)
    return {
        "tag": tag,
        "version": version,
        "short": short,
        "label": f"Preview of {version}" + (f" ({short})" if short else ""),
    }


def summary(user=None, status=None) -> dict | None:
    """What System status and Server tasks show: the preview running now,
    the one on offer, and whether this person may use it. None on the
    production stage (nothing is shown there)."""
    if not offered():
        return None
    status = status if status is not None else _status()
    offer = available(status)
    now = running(status)
    if offer is not None and now is not None and now["tag"] == offer.tag:
        same = offer.short == now["short"] or not now["short"]
    else:
        same = False
    return {
        "running": now,
        "offer": offer,
        "offer_is_running": same,
        "can_use": user is not None and policy.can(user, "system.run_task"),
        "warning": WARNING,
    }


def preflight_problem(offer: Preview | None = None) -> str:
    """Why a preview cannot be asked for now ("" when it can)."""
    from core import host_tasks
    from core.models import UpdateStatus

    if not offered():
        return "Previews are only for a test system, never the production site."
    status = _status()
    offer = offer if offer is not None else available(status)
    if offer is None:
        return "No preview of the next release has been published yet. Check again later."
    now = running(status)
    if now is not None and now["tag"] == offer.tag and now["short"] == offer.short:
        return "This preview is already running."
    if UpdateStatus.objects.filter(pk=1, state__in=["requested", "running"]).exists():
        return "An update is being installed. Ask again once it has finished."
    busy = host_tasks.current() or HostTask.objects.filter(state=State.SEALING).first()
    if busy is not None:
        return f"“{busy.get_kind_display()}” is waiting or running. Ask again once it has finished."
    from core import browser_ops

    if browser_ops.pending(Kind.INSTALL_PREVIEW).exists():
        # One request at a time (Aikido #60): no pile of approvals and emails.
        return "A request to use the preview is already waiting for approval."
    if not host_tasks.agent_ok():
        return "The server's update agent is not answering, so nothing on the server can change."
    return ""


def approve_problem(task: HostTask) -> str:
    """Why a waiting preview request cannot be approved now ("" when it can):
    never on the production stage, and only the preview still on offer."""
    if not offered():
        return "Previews are only for a test system, never the production site."
    offer = available()
    if offer is None or offer.tag != task.preview_tag or offer.commit != task.preview_commit:
        return "A newer preview was published since this was asked for. Refuse this and ask again."
    return ""


# approval-rule: server.release_preview — one sysadmin with a fresh passkey or
# authenticator check (starting value, D198); set to a second person, another
# sysadmin or a board member who did not ask approves it. The board is told.
def request_install(actor, *, request=None, commit: str = "", confirmation: str = "") -> HostTask:
    """A sysadmin asks the server to install the preview on offer. ``commit``
    is the commit the page showed: a preview that changed meanwhile is
    refused. The tag and commit come from the agent's own check, never from
    the form."""
    from audit.services import record_event
    from core import approval_rules, demo_mode, preview
    from core.browser_ops import APPROVAL_HOURS, _name, _tell_board, _when
    from core.models import HostTaskDecision

    demo_mode.refuse_switched(request, error=HostTaskRefused)
    policy.require(actor, "system.run_task")
    if not offered():
        raise HostTaskRefused("Previews are only for a test system, never the production site.")
    if request is not None and preview.current_for(request.user) is not None:
        raise HostTaskRefused("Leave the homeowner view first.")
    approval_rules.require_fresh(RULE, request, error=HostTaskRefused)
    if confirmation != "on":
        raise HostTaskRefused("Check the box to say you have read the warning first.")
    offer = available()
    if offer is not None and commit != offer.commit:
        raise HostTaskRefused(
            "A newer preview was published while you were reading. Read the page again."
        )
    problem = preflight_problem(offer)
    if problem:
        raise HostTaskRefused(problem)
    needs_second = approval_rules.needs_second(RULE)
    if not needs_second and approval_rules.alone(RULE, actor, request) != approval_rules.BASIS_RULE:
        raise HostTaskRefused(
            approval_rules.refusal(RULE, "Another sysadmin must approve this.", request=request)
        )
    try:
        with transaction.atomic():
            from core.locks import lock

            # One request at a time, checked again under the lock: two
            # sysadmins asking together never make two approvals (0.118
            # Aikido PR comment).
            lock("core_hosttask", "install_preview")
            problem = preflight_problem(offer)
            if problem:
                raise HostTaskRefused(problem)
            task = HostTask.objects.create(
                kind=Kind.INSTALL_PREVIEW,
                requested_by=actor,
                requested_by_user_id=getattr(actor, "pk", None),
                preview_tag=offer.tag,
                preview_commit=offer.commit,
                state=State.APPROVAL if needs_second else State.REQUESTED,
                approved_at=None if needs_second else timezone.now(),
            )
            if not needs_second:
                # Recorded as taken alone, as the approval rule allows.
                HostTaskDecision.objects.create(
                    task=task, decision=HostTaskDecision.Decision.APPROVE, by=actor, alone=True
                )
                approval_rules.record_alone(
                    RULE, actor, request, "install_preview", task, basis=approval_rules.BASIS_RULE
                )
    except IntegrityError as exc:
        raise HostTaskRefused(
            "Another server task is already waiting or running. Try again once it has finished."
        ) from exc
    record_event(
        "system.preview_requested",
        actor=actor,
        request=request,
        target=task,
        metadata={
            "tag": offer.tag,
            "version": offer.version,
            "commit": offer.commit,
            "waits_for_approval": needs_second,
        },
    )
    _tell_board(
        task,
        f"Server task: use a preview of {offer.version}",
        f"{_name(actor)} asked on {_when(task.requested_at)} for this test system to run a "
        f"preview of the next release, {offer.version} (preview {offer.number}, build "
        f"{offer.short}), before it is released. "
        + (
            f"It starts once another sysadmin or a board member approves it, within "
            f"{APPROVAL_HOURS} hours; otherwise it lapses. "
            if needs_second
            else "It starts within a minute. "
        )
        + "This is never offered on the production site. If you did not expect this, talk to "
        "the sysadmins.",
    )
    return task


def last() -> HostTask | None:
    return HostTask.objects.filter(kind=Kind.INSTALL_PREVIEW).select_related("requested_by").first()
