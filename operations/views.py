from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from community.forms import PersonChoiceField
from community.models import Person
from core import policy
from documents import add_document, add_places, attachments
from documents.services import DocumentError
from operations import services
from operations.models import BoardTask, TaskStatus


class TaskForm(forms.Form):
    title = forms.CharField(max_length=200)
    description = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    assignee = PersonChoiceField(queryset=Person.objects.none(), required=False)
    due_date = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        from community.services import staff_people

        # Only people who can open the task, as in the deadline form.
        may = [p.pk for p in staff_people("task.manage")]
        self.fields["assignee"].queryset = Person.objects.for_user(user).filter(pk__in=may)


class NoticeTaskForm(TaskForm):
    """A task made from an added notice (D-ADD-DOC): the board can be told."""

    tell_board = forms.BooleanField(
        required=False,
        initial=True,
        label="Email the board about it",
        help_text="Says a notice came in and when it is due, with a link. Not what it says.",
    )


def _task_from_notice(form, added, *, request):
    """The task, with the notice attached, and the board told if asked."""
    data = dict(form.cleaned_data)
    tell = data.pop("tell_board")
    with add_document.filing(added, actor=request.user, request=request) as step:
        task = services.create_task(actor=request.user, request=request, **data)
        attachments.attach(
            task,
            step.file,
            actor=request.user,
            label="Notice",
            allowed=set(add_places.BY_KEY["task"].types),
            request=request,
        )
        step.done(task)
        if tell:
            from core.delayed import tell_board

            due = task.due_date
            tell_board(
                "A notice needs the board's attention",
                "A notice the association received was added as a board task."
                + (f" It is due {due:%B} {due.day}, {due.year}." if due else ""),
                link=_tasks_url(),
            )
    return task


def _tasks_url() -> str:
    from django.urls import reverse

    return reverse("tasks")


def _with_files(tasks) -> list:
    """The tasks, each with its attached files (``files``)."""
    from documents.models import Attachment

    tasks = list(tasks)
    found: dict[str, list] = {}
    for a in Attachment.objects.filter(
        owner_type="operations.boardtask", owner_id__in=[str(t.pk) for t in tasks]
    ):
        found.setdefault(a.owner_id, []).append(a)
    for t in tasks:
        t.files = found.get(str(t.pk), [])
    return tasks


@login_required
def task_file(request, pk, file_id):
    """A task's attached notice: whoever may see the board's tasks."""
    policy.require(request.user, "task.manage")
    task = get_object_or_404(
        BoardTask.objects.unscoped("task file: board tasks").filter(committee__isnull=True), pk=pk
    )
    return attachments.serve(request, task, file_id)


def _deadlines_on(request) -> bool:
    """The Recurring deadlines tab: the "compliance" feature and permission."""
    from core import features

    return features.enabled("compliance", request) and policy.can(request.user, "compliance.manage")


@login_required
def tasks(request):
    """Tasks and deadlines, with the compliance calendar as its Recurring deadlines
    tab (``?tab=deadlines``, streamlining)."""
    policy.require(request.user, "task.manage")
    deadlines_on = _deadlines_on(request)
    if request.GET.get("tab") == "deadlines":
        if deadlines_on:
            return _deadlines(request)
        if request.method == "POST":
            raise Http404  # never turn a deadline form into a task
    added = add_document.from_request(request, "task")
    if added is not None:
        form = NoticeTaskForm(
            request.POST or None,
            user=request.user,
            initial={"assignee": getattr(request.user, "person", None)},
        )
        if not form.is_bound:
            add_places.fill(form, added, "task")
    else:
        form = TaskForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            if added is not None:
                _task_from_notice(form, added, request=request)
            else:
                services.create_task(actor=request.user, request=request, **form.cleaned_data)
        except (services.OperationsError, DocumentError) as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Task added.")
            return redirect("tasks")
    # Invalid: shown again below with what was typed and the errors.
    return render(
        request,
        "operations/tasks.html",
        {
            "tab": "tasks",
            "deadlines_on": deadlines_on,
            "open": _with_files(
                BoardTask.objects.unscoped("tasks: board tasks")
                .filter(status=TaskStatus.OPEN)
                .select_related("assignee")
            ),
            "closed": _with_files(
                BoardTask.objects.unscoped("tasks: board tasks").exclude(status=TaskStatus.OPEN)[
                    :50
                ]
            ),
            "form": form,
            "added": added,
        },
    )


@login_required
@require_POST
def task_close(request, pk, status):
    policy.require(request.user, "task.manage")
    task = get_object_or_404(BoardTask.objects.unscoped("task close: board tasks"), pk=pk)
    try:
        services.close_task(task, status=status, actor=request.user, request=request)
    except services.OperationsError as exc:
        messages.error(request, str(exc))
    return redirect("tasks")


# --- Compliance calendar (Milestone 4) ------------------------------------------------


def _deadlines_url() -> str:
    from django.urls import reverse

    return reverse("tasks") + "?tab=deadlines"


@login_required
def compliance(request):
    """The old Compliance calendar: now Tasks and deadlines → Recurring deadlines."""
    policy.require(request.user, "compliance.manage")
    return redirect(_deadlines_url())


def _deadlines(request):
    import datetime

    from django.contrib import messages

    from community.models import Person
    from operations.models import ComplianceCategory, ComplianceItem, Recurrence

    policy.require(request.user, "compliance.manage")
    if request.method == "POST":
        action = request.POST.get("action")
        try:
            if action == "starters":
                n = services.add_starter_items(actor=request.user)
                messages.success(request, f"{n} suggested item(s) added: set their real dates.")
            elif action == "done":
                item = get_object_or_404(
                    ComplianceItem.objects.unscoped("deadlines: compliance items"),
                    pk=request.POST.get("item"),
                )
                seen = request.POST.get("due_on")
                services.complete_compliance_item(
                    item,
                    actor=request.user,
                    seen_due_on=datetime.date.fromisoformat(seen) if seen else None,
                    request=request,
                )
                messages.success(request, "Marked done.")
            else:
                item = None
                if request.POST.get("item"):
                    item = get_object_or_404(
                        ComplianceItem.objects.unscoped("deadlines: compliance items"),
                        pk=request.POST["item"],
                    )
                responsible = None
                if request.POST.get("responsible"):
                    responsible = get_object_or_404(
                        Person.objects.for_user(request.user), pk=request.POST["responsible"]
                    )
                seen = request.POST.get("seen_due_on")
                services.save_compliance_item(
                    item=item,
                    seen_due_on=datetime.date.fromisoformat(seen) if seen else None,
                    title=request.POST.get("title", ""),
                    category=request.POST.get("category") or "other",
                    due_on=datetime.date.fromisoformat(request.POST.get("due_on", "")),
                    recurrence=request.POST.get("recurrence") or "annual",
                    remind_days=int(request.POST.get("remind_days") or 30),  # ValueError -> message
                    notes=request.POST.get("notes", ""),
                    citation=request.POST.get("citation", ""),
                    responsible=responsible,
                    actor=request.user,
                    request=request,
                )
                messages.success(request, "Saved.")
        except (services.OperationsError, ValueError) as exc:
            messages.error(
                request,
                str(exc)
                if isinstance(exc, services.OperationsError)
                else "Check the date and the reminder days.",
            )
        return redirect(_deadlines_url())
    today = timezone.localdate()
    from community.services import staff_people

    return render(
        request,
        "operations/tasks.html",
        {
            "tab": "deadlines",
            "deadlines_on": True,
            "items": ComplianceItem.objects.unscoped("deadlines: compliance items")
            .filter(active=True)
            .select_related("responsible"),
            "done": ComplianceItem.objects.unscoped("deadlines: compliance items")
            .filter(active=False)
            .order_by("-last_done_on")[:20],
            "soon": {i.pk for i in services.due_soon(today)},
            "today": today,
            "categories": ComplianceCategory.choices,
            "recurrences": Recurrence.choices,
            "people": staff_people("compliance.manage"),
        },
    )
