"""One-click meeting packets (M5).

Two variants, built on a meeting page by the board or the manager:

* Board packet: cover, agenda, draft minutes of the previous meeting for
  approval, financial summary (totals only, with receivables aging marked
  "Confidential - board only"), open-items counts (also confidential) and an
  attachment index. Filed in the board-only "Meeting packets (board)" folder.
* Owner packet (not for executive sessions): cover, agenda, the previous
  meeting's approved minutes and the financial summary totals. Nothing about
  delinquency, violations or collections of any kind. Filed in the
  owner-visible "Meeting packets" folder, which publishes it.

Money figures come from the one money source (``ledger.money.position``,
D147) with their source named, and both variants end with the last closed
month's financial statements from the books (balance sheet, income and
expenses against the budget; totals only, no unpaid balances by age).

The PDF comes from core/pdf.py and is saved through the documents service as
a new version of one document per meeting and variant, so it is immutable,
scanned and access-controlled like any document. Attachments are library
documents chosen by the builder; they are never opened or parsed. Each
attachment's exact version and scan status is recorded on the packet, and
the ".zip" download bundles the PDF with the attachments that pass the
download rules at that moment (others are listed as not included).
"""

from __future__ import annotations

import contextlib
import datetime
import logging
import zipfile
from dataclasses import replace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from audit.services import record_event
from core import pdf
from core.money import format_cents
from core.policy import SYSTEM, can, require
from core.scoping import internal, system_access
from documents.models import (
    Category,
    Document,
    DocumentVersion,
    Folder,
    ScanResult,
    Visibility,
    executive_session_document_ids,
)
from governance.models import (
    Meeting,
    MeetingKind,
    MeetingPacket,
    MeetingPacketItem,
    MeetingStatus,
    PacketVariant,
)

MAX_ATTACHMENTS = 20
# Bundled into one .zip at most; beyond this the rest stay in Documents.
ZIP_MAX_BYTES = 150 * 1024 * 1024
FOLDER_NAMES = {
    PacketVariant.OWNER: ("Meeting packets", Visibility.OWNERS),
    PacketVariant.BOARD: ("Meeting packets (board)", Visibility.BOARD),
    PacketVariant.AUDITOR: ("Meeting packets (board)", Visibility.BOARD),
    PacketVariant.RECUSED: ("Meeting packets (board)", Visibility.BOARD),
}
# The variants a person builds; the auditor's copy is built with the board's.
BUILT_BY_HAND = (PacketVariant.BOARD, PacketVariant.OWNER)
CONFIDENTIAL = "Confidential \u2013 board only"


class PacketError(ValueError):
    pass


def _user(actor):
    return None if actor is SYSTEM else actor


# --- What can go in a packet --------------------------------------------------------------


def _visibilities(variant: str) -> list[str]:
    if variant == PacketVariant.OWNER:
        return [Visibility.OWNERS]
    return [Visibility.OWNERS, Visibility.BOARD]


def _packet_folders():
    return Folder.objects.filter(
        parent__isnull=True, name__in={name for name, _ in FOLDER_NAMES.values()}
    )


def attachment_choices(user, variant: str, *, own_matters: bool = False):
    """Library documents the builder may attach: current, not archived,
    owner-wide (owner packet) or owner-wide and board-only (board packet).
    Never lot or committee documents, and never other packets. ``own_matters``: a rebuild
    keeps the first build's choices, also what is withheld from its builder since (#606)."""
    from governance.packet_sections import library

    return (
        library(user, own_matters=own_matters)
        .filter(
            archived=False,
            current_version__isnull=False,
            visibility__in=_visibilities(variant),
        )
        .exclude(folder__in=_packet_folders())
        .select_related("current_version")
        .order_by("-created_at", "-id")
    )


def minutes_choices(user):
    """Minutes the builder may offer for approval. Also a draft withheld from the builder as
    their own matter: the others approve it, and the builder's own copy leaves it out."""
    from governance.certified_minutes import document_ids
    from governance.vote_record import record_document_ids

    return (
        attachment_choices(user, PacketVariant.BOARD, own_matters=True)
        .filter(category=Category.MINUTES)
        # Neither a vote record nor a certified copy is a meeting's minutes.
        .exclude(pk__in=record_document_ids())
        .exclude(pk__in=document_ids())
    )


def minutes_label(user):
    """How the form names each of ``minutes_choices``: minutes withheld from the builder by
    their meeting only, never by the title someone gave them (#615)."""
    from governance.minutes_withheld import own_item_document_ids, withheld_document_ids
    from governance.models import LiveMinutes

    closed = set(
        withheld_document_ids(user).values_list("document_id", flat=True)
    ) | own_item_document_ids(user)

    def label(document) -> str:
        if document.pk not in closed:
            return str(document)
        with system_access("packets: which meeting's minutes these are"):
            live = LiveMinutes.objects.filter(
                Q(document=document) | Q(private_document=document)
            ).values("meeting_id")
            meeting = Meeting.objects.filter(Q(minutes_document=document) | Q(pk__in=live)).first()
        when = timezone.localdate(meeting.starts_at) if meeting else None
        of = f" of the {_day(when)} meeting" if when else ""
        return f"Draft minutes{of}, withheld from you"

    return label


def previous_meeting(meeting: Meeting) -> Meeting | None:
    """The last held meeting of the same kind before this one."""
    return (
        Meeting.objects.filter(
            kind=meeting.kind, status=MeetingStatus.HELD, starts_at__lt=meeting.starts_at
        )
        .exclude(pk=meeting.pk)
        .order_by("-starts_at")
        .first()
    )


def approved_minutes(meeting: Meeting) -> Document | None:
    """The previous meeting's minutes when the board has marked their current
    version approved (SEC-003: attaching is only a draft, and the manager may
    attach) and owners may see them."""
    from governance.services import minutes_approval

    previous = previous_meeting(meeting)
    if previous is None or minutes_approval(previous) is None:
        return None
    with system_access("packet: approved minutes"):
        doc = (
            Document.objects.filter(
                pk=previous.minutes_document_id,
                visibility=Visibility.OWNERS,
                archived=False,
                current_version__isnull=False,
            )
            .select_related("current_version")
            .first()
        )
    return doc


def agenda_document_ids(meeting: Meeting, *, owners: bool) -> set[int]:
    """The documents attached to this meeting's agenda items (not withdrawn),
    which the packet builder ticks to start with (b068, WD-BOARD-023). For
    the owner packet only public items' documents; the form's own choices
    then keep only what the builder may attach to that packet."""
    from governance.models_agenda import AgendaItem, AgendaState

    with system_access("packet: the agenda's documents"):
        items = AgendaItem.objects.filter(meeting=meeting).exclude(state=AgendaState.WITHDRAWN)
        if owners:
            items = items.filter(private=False)
        return set(
            AgendaItem.documents.through.objects.filter(agendaitem__in=items).values_list(
                "document_id", flat=True
            )
        )


def default_draft_minutes(user, meeting: Meeting) -> Document | None:
    """The minutes the board approves at this meeting (0.90.0: "Minutes of
    the previous meeting, for approval"): the last unapproved draft minutes,
    that is the latest earlier held meeting of this kind whose minutes are
    attached and not yet approved; else, with none attached, a Minutes
    document filed since the previous meeting."""
    from governance.models import LiveMinutes, MinutesMode
    from governance.services import minutes_approval

    # Out for "approve now": the draft filed earlier may be an older text. The
    # executive part is its own document: a person adds it.
    live = LiveMinutes.objects.filter(document_id__isnull=False)
    stale = live.filter(mode=MinutesMode.NOW, published_at__isnull=True)
    executive = live.filter(private_document_id__isnull=False)
    choices = (
        minutes_choices(user)
        .exclude(pk__in=stale.values("document_id"))
        .exclude(pk__in=executive.values("private_document_id"))
    )
    earlier = (
        Meeting.objects.filter(
            kind=meeting.kind,
            status=MeetingStatus.HELD,
            starts_at__lt=meeting.starts_at,
            minutes_document__isnull=False,
        )
        .exclude(pk=meeting.pk)
        .order_by("-starts_at")[:12]
    )
    for held in earlier:
        if minutes_approval(held) is None:
            found = choices.filter(pk=held.minutes_document_id).first()
            if found:
                return found
    previous = previous_meeting(meeting)
    if previous and not previous.minutes_document_id:
        return choices.filter(created_at__gte=previous.starts_at).first()
    return None


# --- Figures ------------------------------------------------------------------------------


def _as_of(meeting: Meeting) -> datetime.date:
    return min(timezone.localdate(), timezone.localdate(meeting.starts_at))


def _fiscal_year(day: datetime.date) -> int:
    from community.models import CommunityProfile

    start = CommunityProfile.get().fiscal_year_start_month
    return day.year if day.month >= start else day.year - 1


def financial_summary(as_of: datetime.date, *, board: bool) -> dict:
    """Totals only. Receivables aging is included for the board packet only."""
    from community.models import Lot
    from ledger import money
    from ledger import services as ledger
    from ledger.models import Budget, BudgetStatus

    # D147: the one money source (the books, else the typed figures so
    # labelled), the same figure as the Finance overview and the forecast.
    pos = money.position(as_of)
    statements = money.latest_closed_statements(as_of)
    out: dict = {
        "as_of": as_of,
        "money_as_of": pos.as_of,
        "money_label": pos.label,
        "operating": pos.operating,
        "reserves": pos.reserve,
        "investments": pos.investments,
        "total": pos.total,
        # The last closed month's statements (balance sheet, income and
        # expenses against the budget), appended to the packet.
        "statements": money.statement_paragraphs(statements) if statements else None,
        "statements_label": statements["period"]["label"] if statements else "",
    }
    fy = _fiscal_year(as_of)
    budget = Budget.objects.filter(fiscal_year=fy).first()
    if budget is not None and not board and budget.status != BudgetStatus.ADOPTED:
        budget = None  # owners see adopted budgets only in a packet
    if budget is not None:
        months = ledger.fiscal_months(fy)
        elapsed = [i for i, (y, m) in enumerate(months) if (y, m) <= (as_of.year, as_of.month)]
        data = ledger.budget_vs_actual(budget)
        totals = {"income": [0, 0], "expense": [0, 0]}
        for row in data["rows"]:
            key = "income" if row["line"].kind == "income" else "expense"
            totals[key][0] += sum(row["planned"][i] for i in elapsed)
            totals[key][1] += sum(row["actual"][i] for i in elapsed)
        out["budget"] = {
            "label": f"{budget} ({budget.get_status_display().lower()})",
            "months": len(elapsed),
            "income": totals["income"],
            "expense": totals["expense"],
        }
    if board:
        buckets = dict.fromkeys(ledger.BUCKETS, 0)
        credit = 0
        with system_access("packet: receivables totals"):
            lot_ids = list(Lot.objects.values_list("pk", flat=True))
        for lot_id in lot_ids:
            a = ledger.aging(lot_id, as_of)
            for b in ledger.BUCKETS:
                buckets[b] += a[b]
            credit += a["credit"]
        out["aging"] = {
            "rows": [(ledger.BUCKET_LABELS[b], buckets[b]) for b in ledger.BUCKETS],
            "credit": credit,
            "total": sum(buckets.values()),
        }
    return out


def open_items() -> dict:
    """Counts for the board packet: no names, no lots, no balances."""
    from arc.models import ArcRequest, ArcState
    from compliance.models import Violation, ViolationState
    from ledger.models import CollectionCase
    from operations.models import OPEN_REQUEST_STATES, Invoice, OwnerRequest

    with system_access("packet: open-item counts"):
        arc = list(
            ArcRequest.objects.filter(
                state__in=[ArcState.SUBMITTED, ArcState.IN_REVIEW, ArcState.APPEAL]
            )
            .order_by("review_due_on", "pk")
            .values_list("pk", "state", "review_due_on", "appeal_due_on")
        )
        return {
            "arc": [
                (pk, appeal_due if state == ArcState.APPEAL else review_due)
                for pk, state, review_due, appeal_due in arc
            ],
            "violations": Violation.objects.filter(
                state__in=[
                    ViolationState.OPEN,
                    ViolationState.NOTICED,
                    ViolationState.RESPONDED,
                    ViolationState.HEARING,
                ]
            ).count(),
            "requests": OwnerRequest.objects.filter(state__in=OPEN_REQUEST_STATES).count(),
            "invoices": Invoice.objects.filter(state="pending_approval").count(),
            "collections": CollectionCase.objects.exclude(state="closed").count(),
        }


# --- The PDF ------------------------------------------------------------------------------


def _day(d) -> str:
    return f"{d:%B} {d.day}, {d.year}"


def _row(label: str, *values: str) -> str:
    """A label and its amounts on the shared table grid (D180)."""
    return pdf.label_values(label, *values)


def _size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{max(1, n // 1024)} KB"


def _skip_reason(version: DocumentVersion) -> str:
    from documents.services import downloadable

    if downloadable(version):
        return ""
    latest = version.scans.first()
    if latest and latest.result in (ScanResult.INFECTED, ScanResult.ERROR):
        return "did not pass the malware scan"
    return "waiting for a clean malware scan"


MINUTES_HELP = (
    "These are the minutes of the previous meeting, which the board approves at this meeting. "
    "Tonight's minutes are written during the meeting and published after it."
)


def minutes_heading(meeting: Meeting, *, board: bool) -> str:
    """ "Minutes of the previous meeting (Nov 11), for approval" (0.90.0,
    owner: "Minutes for approval" read as tonight's minutes)."""
    previous = previous_meeting(meeting)
    on = ""
    if previous is not None:
        d = timezone.localdate(previous.starts_at)
        on = f" ({d:%b} {d.day})"
    return f"Minutes of the previous meeting{on}" + (", for approval" if board else "")


def _finance_paragraphs(finance: dict, *, board: bool) -> list:
    p = [("small", f"As of {_day(finance['as_of'])}. Totals only.")]
    p.append(("small", pdf.plain(f"Money: {finance['money_label']}.")))
    p.append(("mono", _row("Operating fund", format_cents(finance["operating"]))))
    p.append(("mono", _row("Reserve fund", format_cents(finance["reserves"]))))
    if finance.get("investments"):
        p.append(("mono", _row("  of which investments", format_cents(finance["investments"]))))
    p.append(("mono", _row("Total", format_cents(finance["total"]))))
    p.append(("normal", ""))
    budget = finance.get("budget")
    if budget:
        p.append(("normal", f"**Budget vs. actual, year to date** ({pdf.plain(budget['label'])})"))
        p.append(("small", f"{budget['months']} of 12 months of the fiscal year."))
        p.append(("mono", _row("", "Budget", "Actual", "Variance")))
        for label, (planned, actual) in (
            ("Income", budget["income"]),
            ("Expenses", budget["expense"]),
        ):
            p.append(
                (
                    "mono",
                    _row(
                        label,
                        format_cents(planned),
                        format_cents(actual),
                        format_cents(actual - planned),
                    ),
                )
            )
        net_plan = budget["income"][0] - budget["expense"][0]
        net_actual = budget["income"][1] - budget["expense"][1]
        p.append(
            (
                "mono",
                _row(
                    "Net",
                    format_cents(net_plan),
                    format_cents(net_actual),
                    format_cents(net_actual - net_plan),
                ),
            )
        )
    else:
        p.append(("normal", "No budget for this fiscal year is available."))
    if board and "aging" in finance:
        aging = finance["aging"]
        p += [("normal", ""), ("normal", f"**Receivables aging \u2013 {CONFIDENTIAL.lower()}**")]
        p.append(("small", "Totals across all accounts; no names or lot balances."))
        for label, cents in aging["rows"]:
            p.append(("mono", _row(label, format_cents(cents))))
        p.append(("mono", _row("Total owed", format_cents(aging["total"]))))
        p.append(("mono", _row("Credits on account", format_cents(aging["credit"]))))
    if finance.get("statements"):
        # D147: the last closed month's statements from the books, generated
        # here (totals only: no unpaid balances by age).
        p += [
            ("normal", ""),
            ("normal", f"**Financial statements: {finance['statements_label']}**"),
        ]
        p += finance["statements"]
    else:
        p += [
            ("normal", ""),
            ("small", "No closed month in the books yet: no financial statements attached."),
        ]
    return p


def _section_paragraphs(section, positions: dict[int, int]) -> list:
    """An item's own section: its details, then the documents the board
    added to it (their numbers in the attachment index)."""
    p = list(section.paragraphs)
    if section.documents:
        p += [("normal", ""), ("normal", "**Documents for this item**")]
        for doc in section.documents:
            at = positions.get(doc.pk)
            where = f", attachment {at} in the index" if at else ""
            p.append(("normal", pdf.plain(doc.title) + where))
    return p


CONTENTS_PAGE_W = 4  # the page-number column of the contents


def _contents_row(label: str, page: int | None) -> tuple[str, str]:
    return (
        "mono",
        pdf.label_values(
            pdf.plain(label), "" if page is None else str(page), value_w=CONTENTS_PAGE_W
        ),
    )


def render_packet(
    meeting: Meeting,
    variant: str,
    items: list[dict],
    *,
    minutes_note: str,
    finance: dict,
    counts: dict | None,
    sections: tuple[list, list] = ([], []),
    member=None,
) -> bytes:
    """The packet PDF: a cover with a contents page (page numbers), the
    agenda, the minutes of the previous meeting, the financial summary and
    statements, one section per agenda item (D197) with its own details,
    the board packet's sealed executive-session sections, the open-item
    counts (board) and the attachment index."""
    from community.models import CommunityProfile

    # The auditor's copy is a board packet without the executive session.
    board = variant in (PacketVariant.BOARD, PacketVariant.AUDITOR, PacketVariant.RECUSED)
    private = variant in (PacketVariant.BOARD, PacketVariant.RECUSED)
    name = "Board packet" if board else "Owner packet"
    when = timezone.localtime(meeting.starts_at)
    cover: list[tuple[str, str]] = [
        *pdf.letterhead(CommunityProfile.get().legal_name),
        ("heading", name),
        ("normal", ""),
        ("heading", pdf.plain(meeting.title)),
        ("normal", pdf.plain(meeting.get_kind_display())),
        ("normal", f"{_day(when)} at {when:%-I:%M %p}"),
    ]
    if meeting.location:
        cover.append(("normal", pdf.plain(f"Location: {meeting.location}")))
    cover += [("normal", ""), ("small", f"Prepared {_day(timezone.localdate())}.")]
    if board:
        cover += [
            ("normal", ""),
            ("heading", CONFIDENTIAL.upper()),
            ("normal", "For the board. Do not share with owners or post to the owner library."),
        ]

    # The parts after the cover, each from a new page: (contents label,
    # contents sub-line, paragraphs).
    parts: list[tuple[str, str, list]] = []
    from governance.agenda import packet_agenda_lines, text_agenda

    agenda = []
    # D124: the board agenda's items for this meeting; the owner packet
    # lists only public items and one generic line for private business.
    lines = packet_agenda_lines(meeting, board=board, private=private)
    # A typed list agenda is numbered with the items (WD-BOARD-022); prose
    # stays above them as typed.
    intro, _typed = text_agenda(meeting.agenda)
    if intro or not lines:
        agenda.append(("normal", pdf.plain(intro) if intro else "No agenda yet."))
    agenda += [("normal", pdf.plain(line)) for line in lines]
    parts.append(("Agenda", "", agenda))

    minutes = [("normal", minutes_note)]
    if board:
        minutes += [("normal", ""), ("small", MINUTES_HELP)]
    if private:
        # 0.90.0 (D195): action items from earlier meetings, open or done
        # since the previous meeting (board packet only).
        from governance.live_chair import packet_action_lines

        actions = packet_action_lines(meeting, member=member)
        if actions:
            minutes += [("normal", ""), ("normal", "**Action items from earlier meetings**")]
            minutes += [("normal", pdf.plain(f"- {line}")) for line in actions]
    parts.append((minutes_heading(meeting, board=board), "", minutes))
    parts.append(
        ("Financial summary and statements", "", _finance_paragraphs(finance, board=board))
    )

    positions = {i["document"].pk: i["position"] for i in items}
    public, sealed = sections
    for section in public:
        parts.append(
            (
                f"Item {section.number}: {section.title}",
                section.summary,
                _section_paragraphs(section, positions),
            )
        )
    if private:
        from governance.packet_sections import SEALED_HEADING, SEALED_WORDS

        for section in sealed:
            parts.append(
                (
                    f"{SEALED_HEADING}: Item {section.number}, {section.title}",
                    section.summary,
                    [
                        ("heading", SEALED_WORDS.split(".")[0].upper()),
                        ("small", SEALED_WORDS),
                        *_section_paragraphs(section, positions),
                    ],
                )
            )

    if board and counts is not None:
        open_items_p = [("small", "Counts only. Details are on each page of the portal.")]
        open_items_p.append(
            ("mono", _row("ARC requests awaiting a decision", str(len(counts["arc"]))))
        )
        for pk, due in counts["arc"][:15]:
            open_items_p.append(
                ("mono", f"    Request {pk}: due {_day(due) if due else 'no date set'}")
            )
        if len(counts["arc"]) > 15:
            open_items_p.append(("mono", f"    and {len(counts['arc']) - 15} more"))
        open_items_p.append(("mono", _row("Violations open", str(counts["violations"]))))
        open_items_p.append(("mono", _row("Owner requests open", str(counts["requests"]))))
        open_items_p.append(("mono", _row("Invoices awaiting approval", str(counts["invoices"]))))
        open_items_p.append(("mono", _row("Collection cases open", str(counts["collections"]))))
        parts.append((f"Open items (counts, {CONFIDENTIAL.lower()})", "", open_items_p))

    index: list = []
    if items:
        index.append(
            (
                "small",
                "Attachments are separate files, not reproduced here. Download "
                '"Packet with attachments (.zip)" from the meeting page.',
            )
        )
        for item in items:
            v = item["version"]
            index.append(
                (
                    "normal",
                    f"{item['position']}. {pdf.plain(item['document'].title)}"
                    f" (version {v.number}, {v.original_filename.rsplit('.', 1)[-1].upper()},"
                    f" {_size(v.size)})",
                )
            )
            if item["included"]:
                index.append(("small", "    Included in the .zip."))
            else:
                index.append(("small", f"    Not included: {item['skipped_reason']}."))
    else:
        index.append(("normal", "No attachments."))
    parts.append(("Attachment index", "", index))

    def contents(pages: list[int | None]) -> list:
        out = [("normal", ""), ("normal", "**Contents**"), _contents_row("", None)]
        for n, ((label, sub, _p), page) in enumerate(zip(parts, pages, strict=True), start=1):
            out.append(_contents_row(f"{n}. {label}", page))
            if sub:
                out.append(("small", pdf.plain(f"      {sub}")))
        return out

    def assemble(pages: list[int | None]) -> tuple[list, list[int]]:
        doc = cover + contents(pages)
        starts = []
        for n, (label, _sub, body) in enumerate(parts, start=1):
            starts.append(pdf.page_count(doc) + 1)
            doc = [*doc, ("pagebreak", ""), ("heading", pdf.plain(f"{n}. {label}")), *body]
        return doc, starts

    # Two passes: the page numbers take the same room as the blanks, so the
    # second layout is the first one with its numbers filled in.
    _doc, starts = assemble([None] * len(parts))
    doc, _starts = assemble(starts)
    return pdf.render(doc, title=f"{name}: {meeting.title}")


# --- Building and saving ------------------------------------------------------------------

BOARD_AUDIENCE, OWNER_AUDIENCE = "board", "owner"  # packet_sections.BOARD / OWNER


def _folder(variant: str) -> Folder:
    from documents import services as documents

    name, visibility = FOLDER_NAMES[variant]
    existing = Folder.objects.filter(parent__isnull=True, name=name).first()
    if existing is not None:
        if existing.visibility != visibility:
            raise PacketError(
                f'The "{name}" folder has the wrong visibility; ask a board member to fix it.'
            )
        return existing
    return documents.create_folder(name=name, visibility=visibility, actor=SYSTEM)


def _minutes_note(meeting, variant, minutes_doc) -> str:
    previous = previous_meeting(meeting)
    if minutes_doc is None:
        if variant == PacketVariant.BOARD:
            return "No draft minutes of the previous meeting were chosen for approval."
        return "No approved minutes from a previous meeting of this type are on file."
    of = (
        f" of {pdf.plain(previous.title)} on {_day(timezone.localdate(previous.starts_at))}"
        if previous
        else ""
    )
    title = pdf.plain(minutes_doc.title)
    if variant == PacketVariant.BOARD:
        return (
            f"Draft minutes{of}: {title}, attachment 1 in the index. "
            "The board is asked to approve them."
        )
    from governance.services import minutes_approval

    approval = minutes_approval(previous) if previous else None
    on = f" (approved by the board on {_day(approval.approved_on)})" if approval else ""
    return f"Approved minutes{of}: {title}{on}, attachment 1 in the index."


def _item_rows(docs, *, start: int, role: str) -> list[dict]:
    rows = []
    for position, doc in enumerate(docs, start=start):
        version = doc.current_version
        reason = _skip_reason(version)
        if not reason and role == "item":
            # D197: an item's own documents only once a scan found them clean,
            # whatever the download setting.
            latest = version.scans.first()
            if latest is None or latest.result != ScanResult.CLEAN:
                reason = "waiting for a clean malware scan"
        rows.append(
            {
                "position": position,
                "document": doc,
                "version": version,
                "role": role,
                "included": not reason,
                "skipped_reason": reason,
            }
        )
    return rows


def _sections(meeting, actor, audience):
    from governance import packet_sections

    ctx = packet_sections.Context(
        meeting=meeting, actor=actor, audience=audience, as_of=_as_of(meeting)
    )
    return packet_sections.sections(meeting, ctx)


def _attachments(minutes_doc, chosen, sections) -> list[dict]:
    """The index: the minutes first, then the builder's attachments, then
    the documents the board added to the agenda's items (D197), once each."""
    docs = ([minutes_doc] if minutes_doc else []) + [d for d in chosen if d != minutes_doc]
    seen = {d.pk for d in docs}
    extra = []
    for section in [*sections[0], *sections[1]]:
        for doc in section.documents:
            if doc.pk not in seen:
                seen.add(doc.pk)
                extra.append(doc)
    rows = _item_rows(docs, start=1, role="attachment")
    if minutes_doc is not None and rows:
        rows[0]["role"] = "minutes"
    return rows + _item_rows(extra, start=len(rows) + 1, role="item")


def build_packet(
    meeting: Meeting,
    *,
    variant: str,
    attachment_ids=(),
    minutes_id=None,
    owner_copy: bool | None = None,
    actor,
    request=None,
    rebuild: bool = False,
    with_owners: bool = True,
) -> MeetingPacket:
    """Build the PDF, save it as a new document version and record the build.
    ``meeting`` must have been fetched through ``Meeting.objects.for_user``.
    ``owner_copy`` (board packet, open meetings): publish an owner-safe copy
    with it now and with every rebuild (saved on the meeting, D197); None
    keeps the meeting's choice. ``rebuild``: the portal repeats an earlier build with its
    choices, which its builder may not all open any more. ``with_owners`` False: the
    owners' packet is not published with it, its caller builds that one itself."""

    require(actor, "meeting.packet_build")
    if variant not in BUILT_BY_HAND:
        raise PacketError("Choose a board packet or an owner packet.")
    if meeting.status == MeetingStatus.CANCELLED:
        raise PacketError("This meeting was canceled.")
    if variant == PacketVariant.OWNER and meeting.kind == MeetingKind.EXECUTIVE:
        raise PacketError("Executive sessions are board only: build a board packet.")
    ids = {int(i) for i in attachment_ids}
    if len(ids) > MAX_ATTACHMENTS:
        raise PacketError(f"Attach at most {MAX_ATTACHMENTS} documents.")
    chosen = list(attachment_choices(actor, variant, own_matters=rebuild).filter(pk__in=ids))
    if len(chosen) != len(ids) and not rebuild:  # a rebuild leaves out one archived since
        raise PacketError("One of the chosen documents can't go in this packet.")
    if variant == PacketVariant.BOARD:
        minutes_doc = None
        if minutes_id:
            minutes_doc = minutes_choices(actor).filter(pk=minutes_id).first()
            if minutes_doc is None and not rebuild:
                raise PacketError("Choose minutes from the Minutes documents.")
    else:
        minutes_doc = approved_minutes(meeting)
    board = variant == PacketVariant.BOARD
    if (
        board
        and owner_copy is not None
        and meeting.kind != MeetingKind.EXECUTIVE
        and bool(owner_copy) != meeting.owner_packet_with_board
    ):
        Meeting.objects.filter(pk=meeting.pk).update(owner_packet_with_board=bool(owner_copy))
        meeting.owner_packet_with_board = bool(owner_copy)
    sections = _sections(meeting, actor, BOARD_AUDIENCE if board else OWNER_AUDIENCE)
    items = _attachments(minutes_doc, chosen, sections)
    finance = financial_summary(_as_of(meeting), board=board)
    counts = open_items() if board else None
    note = _minutes_note(meeting, variant, minutes_doc)
    data = render_packet(
        meeting,
        variant,
        items,
        minutes_note=note,
        finance=finance,
        counts=counts,
        sections=sections,
    )
    with transaction.atomic():
        Meeting.objects.select_for_update().filter(pk=meeting.pk).exists()
        _refuse_made_private_since(sections)
        packet = _save(
            meeting,
            variant,
            data,
            items,
            actor=actor,
            request=request,
            files=_item_files(sections),
            sections=sections,
        )
        if board:
            _recused_copies(
                meeting,
                sections,
                items,
                actor=actor,
                request=request,
                minutes_note=note,
                finance=finance,
                counts=counts,
            )
        if board and _needs_auditor_copy(meeting, items):
            # 0.85.0 review: the same packet without the executive session, for
            # people without meeting.view_executive (the auditor).
            hidden = set(executive_session_document_ids())
            private_docs = {d.pk for s in sections[1] for d in s.documents}
            public_docs = {d.pk for s in sections[0] for d in s.documents}
            hidden |= private_docs - public_docs - {d.pk for d in chosen}
            kept = [
                {**item, "position": position}
                for position, item in enumerate(
                    (i for i in items if i["document"].pk not in hidden), start=1
                )
            ]
            copy = render_packet(
                meeting,
                PacketVariant.AUDITOR,
                kept,
                minutes_note=note
                if minutes_doc is None or minutes_doc.pk not in hidden
                else "No draft minutes of the previous meeting were chosen for approval.",
                finance=finance,
                counts=counts,
                sections=(sections[0], []),
            )
            _save(
                meeting,
                PacketVariant.AUDITOR,
                copy,
                kept,
                actor=actor,
                request=request,
                sections=sections,
            )
        # And after the save: a change that commits later is later than ``built_at`` too, so
        # a build saved since a change (``_rebuild_owners``) never shows what it closed.
        _refuse_made_private_since(sections)
    if (
        board
        and with_owners
        and meeting.owner_packet_with_board
        and meeting.kind != MeetingKind.EXECUTIVE
    ):
        # D197: the board chose to publish the owner packet with each board
        # packet for this meeting: owner-wide documents only, public items.
        owner_ids = set(
            attachment_choices(actor, PacketVariant.OWNER)
            .filter(pk__in=[d.pk for d in chosen])
            .values_list("pk", flat=True)
        )
        build_packet(
            meeting,
            variant=PacketVariant.OWNER,
            attachment_ids=owner_ids,
            actor=actor,
            request=request,
        )
    return packet


def _refuse_made_private_since(sections) -> None:
    """Under the meeting's lock, before and after a build is saved: an item it shows as public may
    have been made private while it was drawn. That build would replace the one made for
    the change (CodeRabbit, 0.194.0)."""
    from governance.models import AgendaItem

    shown = [x.item.pk for x in sections[0]]
    if AgendaItem.objects.unscoped("packet check").filter(pk__in=shown, private=True).exists():
        raise PacketError(
            "An item was made private while this packet was being built. Build it again."
        )


OWN_MINUTES = "The draft minutes for approval are withheld from you: they cover your own matter."


def _recused_copies(
    meeting, sections, items, *, actor, request, minutes_note, finance, counts
) -> int:
    """D197 (coordinator's decision): the board packet carries every item's
    details; each serving member recused from an item (their own matter,
    D65) gets their own copy without that item's details, documents or
    files, and without any other paper the library withholds from them
    (``_closed_to``), and the library then serves them that copy instead of the full
    packet (documents.models.packets_with_recused_copy_document_ids). A
    member who had a copy of this meeting's packet keeps getting one on
    every rebuild. Returns how many copies were built."""
    from governance import packet_sections

    recused = packet_sections.recused_members(meeting)
    earlier = (
        MeetingPacket.objects.filter(meeting=meeting, variant=PacketVariant.RECUSED)
        .exclude(member__isnull=True)
        .select_related("member")
    )
    for old in earlier:
        recused.setdefault(old.member, set())
    closed = _closed_to({i["document"].pk for i in items if i.get("document")}, also=actor)
    for member in closed:
        recused.setdefault(member, set())
    built = 0
    for member, own in sorted(recused.items(), key=lambda kv: kv[0].pk):
        shut = closed.get(member, set())
        # The minutes offered for approval may be the ones withheld.
        no_minutes = any(i["role"] == "minutes" and i["document"].pk in shut for i in items)
        mine = tuple(
            [
                packet_sections.withheld(x)
                if x.item.pk in own
                else replace(
                    x,
                    documents=[d for d in x.documents if d.pk not in shut],
                    paragraphs=[("normal", OWN_MINUTES)]
                    if no_minutes and x.item.source_key == "minutes"
                    else x.paragraphs,
                )
                for x in part
            ]
            for part in sections
        )
        hidden = {
            d.pk for part in sections for x in part if x.item.pk in own for d in x.documents
        } - {d.pk for part in mine for x in part for d in x.documents}
        hidden |= shut
        kept = [
            {**item, "position": position}
            for position, item in enumerate(
                # Every role, the agenda's own documents too (CodeRabbit sweep).
                (i for i in items if i.get("document") is None or i["document"].pk not in hidden),
                start=1,
            )
        ]
        data = render_packet(
            meeting,
            PacketVariant.RECUSED,
            kept,
            minutes_note=OWN_MINUTES if no_minutes else minutes_note,
            finance=finance,
            counts=counts,
            sections=mine,
            member=member,
        )
        _save(
            meeting,
            PacketVariant.RECUSED,
            data,
            kept,
            actor=actor,
            request=request,
            member=member,
            files=_item_files(mine),
            sections=mine,
        )
        built += 1
    return built


def _closed_to(ids: set[int], *, also=None) -> dict:
    """{user: {document ids}} of the packet's papers that the library withholds from a
    reader of the board packet as their own matter (#606): executive minutes, a vote record,
    or a paper of another meeting's private item."""
    from documents.own_matters import withheld_as_own_matter
    from governance import packet_sections

    people = packet_sections.readers(also) if ids else ()
    found = {user: ids & withheld_as_own_matter(user) for user in people}
    return {user: shut for user, shut in found.items() if shut}


def rebuild_for_new_recusals(meeting_id, *, made_private: bool = False, since=None) -> bool:
    """``_rebuild_board``, and for an item ``made_private`` also the owners' packet, however
    it was published: owners may have the item in it. Neither waits for the other: one that
    fails leaves the other built. A build that fails then is tried again (``since``: when the
    item was made private). Whether all that was needed was rebuilt."""
    start = since or timezone.now()
    done, failed = False, None
    builds = [lambda: _rebuild_board(meeting_id, made_private=made_private, since=since)]
    if made_private:
        builds.append(lambda: _rebuild_owners(meeting_id, since))
    for build in builds:
        try:
            done = build() or done
        except Exception as exc:  # also the file store being away: the change itself is saved
            logging.getLogger(__name__).warning(
                "packet rebuild for a new recusal failed: meeting %s",
                meeting_id,
                extra={"exc_type": type(exc).__name__},
            )
            failed = failed or exc
    if failed is not None:
        if since is not None:  # one of the later tries: its task counts it
            raise failed
        if made_private:
            _try_again(meeting_id, start)
        return False
    return done


@internal("packets: meetings whose newest packets show an item")
def meetings_showing(item_id: int) -> set[int]:
    """The meetings whose newest board or owners' packet still shows this item as public,
    though it was taken off or moved since: only these are built again when it is made
    private, never every open meeting's, which would publish changes nobody chose to yet."""
    shown = [PacketVariant.BOARD, PacketVariant.OWNER]
    found = set(
        MeetingPacket.objects.filter(
            variant__in=shown, agenda_items__contains=[item_id]
        ).values_list("meeting_id", "variant")
    )
    out = set()
    for meeting_id, variant in found:
        latest = MeetingPacket.objects.filter(meeting_id=meeting_id, variant=variant).first()
        if item_id in (latest.agenda_items or ()):
            out.add(meeting_id)
    return out


def _latest(meeting_id, variant) -> MeetingPacket | None:
    """The newest build, one being saved now included: that waits for its lock."""
    with transaction.atomic():
        Meeting.objects.select_for_update().filter(pk=meeting_id).exists()
        return MeetingPacket.objects.filter(meeting_id=meeting_id, variant=variant).first()


def _rebuild_owners(meeting_id, since) -> bool:
    """The owners' packet again with its own choices. A later try leaves one built
    ``since`` the change; the first never does: one saved just after the change may have
    been drawn just before it."""
    latest = _latest(meeting_id, PacketVariant.OWNER)
    if latest is None or (since is not None and latest.built_at >= since):
        return False
    meeting = Meeting.objects.get(pk=meeting_id)
    if meeting.status == MeetingStatus.CANCELLED or meeting.kind == MeetingKind.EXECUTIVE:
        return False
    build_packet(
        meeting,
        variant=PacketVariant.OWNER,
        attachment_ids=[r.document_id for r in latest.items.all() if r.role == "attachment"],
        actor=_rebuilder(latest.built_by),
        rebuild=True,
    )
    return True


def _rebuild_board(meeting_id, *, made_private: bool, since) -> bool:
    """0.90.0 review C-9: a member recused (D65) from an item after the board
    packet was built has no copy of their own yet, so the full packet would
    still reach them: rebuild it now with the earlier build's choices (its
    builder, attachments and minutes), which makes their copy and hides the
    full packet from them. ``made_private``: an item was just made private, so a copy
    someone already has can still hold it, a member's or the auditor's (#615)."""
    from core import sole_board
    from governance import packet_sections

    latest = _latest(meeting_id, PacketVariant.BOARD)
    if latest is None:
        return False
    builder = latest.built_by or SYSTEM  # the portal built it (governance.meeting_prep)
    if since is not None and latest.built_at >= since:
        return False  # built again meanwhile
    meeting = Meeting.objects.get(pk=meeting_id)
    if meeting.status == MeetingStatus.CANCELLED:
        return False
    # A sole board member reads all (D177): nothing is made again for them alone. Whoever joins
    # them ends that, so a build and the minutes still record whose own matter it is.
    recused = {
        user: ids
        for user, ids in packet_sections.recused_members(meeting).items()
        if not sole_board.applies(user)
    }
    copies = MeetingPacket.objects.filter(
        meeting=meeting, variant=PacketVariant.RECUSED, built_at__gte=latest.built_at
    )
    have = set(copies.values_list("member_id", flat=True))
    held = {
        (member, doc)
        for member, doc in copies.values_list("member_id", "items__document_id")
        if doc is not None
    }
    rows = list(latest.items.all())
    closed = _closed_to({r.document_id for r in rows}, also=builder)
    # A copy that still lists a paper withheld since is made again too.
    stale = any((user.pk, doc) in held for user, docs in closed.items() for doc in docs)
    stale = stale or made_private
    if not stale and all(user.pk in have for user in [*recused, *closed]):
        return False
    minutes = next((r.document_id for r in rows if r.role == "minutes"), None)
    made = build_packet(
        meeting,
        variant=PacketVariant.BOARD,
        attachment_ids=[r.document_id for r in rows if r.role == "attachment"],
        minutes_id=minutes,
        actor=_rebuilder(latest.built_by),
        rebuild=True,
        with_owners=not made_private,  # ``_rebuild_owners`` keeps that packet's own choices
    )
    # Its builds are recorded in a board member's name: say that the portal did it.
    record_event(
        "meeting.packet_rebuilt",
        actor=None,
        target=meeting,
        metadata={"in_the_name_of": made.built_by_id},
    )
    return True


def _try_again(meeting_id, since) -> None:
    from governance.tasks import rebuild_private_packet

    # A queue that can't be reached must not turn a saved change into an error page.
    with contextlib.suppress(Exception):
        rebuild_private_packet.configure(schedule_in={"minutes": 5}).defer(
            meeting_id=int(meeting_id), since=since.isoformat()
        )


def newest_only(document) -> bool:
    """Whether only the newest build of this packet is ever handed out: a recused member's
    copy and the auditor's. An older build keeps what was in it before a paper or an item
    was withheld from its reader (#615). The board's own packet keeps its earlier builds."""
    return MeetingPacket.objects.filter(
        document=document, variant__in=[PacketVariant.RECUSED, PacketVariant.AUDITOR]
    ).exists()


def _rebuilder(first):
    """Who built it, or, once they may not any more, a serving board member who may (#615).
    The portal, when it built it itself (``governance.meeting_prep``)."""
    from core import policy
    from governance import agenda

    if first is None:
        return SYSTEM
    serving = (p.user for p in agenda.serving_people() if p.user_id is not None)
    able = (u for u in (first, *serving) if policy.can(u, "meeting.packet_build"))
    return next(able, first)


def rebuild_coming() -> int:
    """Nightly: the packets of meetings still to come that hold a paper withheld from one of
    their readers since they were built, in an item of another meeting (#615). Past meetings
    keep theirs: that member has had it."""
    built = MeetingPacket.objects.filter(variant=PacketVariant.BOARD).values("meeting_id")
    with system_access("packets: coming meetings to look at again"):
        coming = Meeting.objects.filter(pk__in=built, starts_at__gte=timezone.now())
        done = 0
        for pk in list(coming.values_list("pk", flat=True)):
            try:
                done += rebuild_for_new_recusals(pk)
            except Exception as exc:  # the file store is away: the others still get theirs
                logging.getLogger(__name__).warning(
                    "packets.nightly_rebuild_failed", extra={"exc_type": type(exc).__name__}
                )
        return done


def _needs_auditor_copy(meeting, items) -> bool:
    """A board packet of an open meeting needs a copy without the executive
    session when it lists a private item or attaches a document that belongs
    to the executive session, or when an earlier copy exists (kept current)."""
    if meeting.kind == MeetingKind.EXECUTIVE:
        return False  # the whole meeting is hidden from the auditor
    if MeetingPacket.objects.filter(meeting=meeting, variant=PacketVariant.AUDITOR).exists():
        return True
    from governance.agenda import numbered

    if any(r["private"] for r in numbered(meeting, board=True) if r["item"] is not None):
        return True
    hidden = set(executive_session_document_ids())
    return any(i["document"].pk in hidden for i in items)


def _item_folder(label) -> str:
    """ "item-03", or "item-E1" for a private item (R1: the agenda's label;
    older packets stored a plain number)."""
    text = str(label or "0")
    if text.isdigit():
        return f"item-{int(text):02d}"
    clean = "".join(ch for ch in text if ch.isalnum())[:8]
    return f"item-{clean or '00'}"


def _item_files(sections) -> list[dict]:
    """The workflow files bundled per item (D197): [{"item", "attachment"}]."""
    return [
        {"item": section.number, "attachment": f.pk}
        for section in [*sections[0], *sections[1]]
        for f in section.files
    ]


def _save(
    meeting, variant, data, items, *, actor, request, member=None, files=(), sections
) -> MeetingPacket:
    """File the PDF as a new version of the meeting's document of this variant
    and record the build (inside the caller's transaction)."""
    from documents import services as documents

    when = timezone.localdate(meeting.starts_at)
    upload = SimpleUploadedFile(
        f"{variant}-packet-{when:%Y-%m-%d}.pdf", data, content_type="application/pdf"
    )
    label = {
        PacketVariant.BOARD: "Board packet",
        PacketVariant.OWNER: "Owner packet",
        PacketVariant.AUDITOR: "Board packet (without the executive session)",
        PacketVariant.RECUSED: "Board packet (a recused member's copy)",
    }[variant]
    earlier = MeetingPacket.objects.filter(meeting=meeting, variant=variant, member=member).first()
    try:
        if earlier is not None:
            version = documents.add_version(
                earlier.document, file=upload, note="Rebuilt", actor=actor, request=request
            )
            document = earlier.document
        else:
            document = documents.create_document(
                title=f"{label}: {meeting.title} ({when:%b} {when.day}, {when.year})"[:200],
                category=Category.OTHER,
                visibility=FOLDER_NAMES[variant][1],
                folder=_folder(variant),
                file=upload,
                actor=actor,
                request=request,
            )
            version = document.current_version
    except documents.DocumentError as exc:
        raise PacketError(str(exc)) from exc
    packet = MeetingPacket.objects.create(
        meeting=meeting,
        variant=variant,
        document=document,
        version=version,
        built_by=_user(actor),
        member=member,
        item_files=list(files),
        agenda_items=[x.item.pk for x in sections[0]],
    )
    MeetingPacketItem.objects.bulk_create(
        MeetingPacketItem(
            packet=packet,
            position=i["position"],
            document=i["document"],
            version=i["version"],
            role=i["role"],
            included=i["included"],
            skipped_reason=i["skipped_reason"],
        )
        for i in items
    )
    record_event(
        "meeting.packet_built",
        actor=_user(actor),
        request=request,
        target=meeting,
        metadata={
            "variant": variant,
            "document_id": document.pk,
            "version": version.number,
            "attachments": len(items),
            "skipped": sum(1 for i in items if not i["included"]),
            "owner_copy": bool(variant == PacketVariant.BOARD and meeting.owner_packet_with_board),
            # D197: which member a recused copy is for (an id, no name), and
            # the workflow files bundled per item; only when there are any.
            **({"member": member.pk} if member is not None else {}),
            **({"item_files": len(files)} if files else {}),
        },
    )
    return packet


# --- Reading ------------------------------------------------------------------------------


def visible_packets(user, meeting: Meeting) -> dict[str, MeetingPacket]:
    """The latest packet of each variant whose document this person may open.
    Someone who may not see the executive session (the auditor) gets the
    board packet's copy without it, shown as the board packet (0.85.0
    review)."""
    out = {}
    visible = Document.objects.for_user(user)
    for variant in BUILT_BY_HAND:
        latest = MeetingPacket.objects.filter(meeting=meeting, variant=variant)
        packet = latest.select_related("document", "version").first()
        if packet is not None and not visible.filter(pk=packet.document_id).exists():
            packet = None
        if packet is None and variant == PacketVariant.BOARD:
            # D197: a recused member's own copy, shown as the board packet.
            packet = (
                MeetingPacket.objects.filter(
                    meeting=meeting, variant=PacketVariant.RECUSED, member_id=user.pk
                )
                .select_related("document", "version")
                .first()
            )
            if packet is not None and not visible.filter(pk=packet.document_id).exists():
                packet = None
        if packet is None and variant == PacketVariant.BOARD:
            packet = (
                MeetingPacket.objects.filter(meeting=meeting, variant=PacketVariant.AUDITOR)
                .select_related("document", "version")
                .first()
            )
            if packet is not None and not visible.filter(pk=packet.document_id).exists():
                packet = None
        if packet is not None:
            packet.not_in_zip = _not_in_zip(packet)
            out[variant] = packet
    return out


def _not_in_zip(packet: MeetingPacket) -> int:
    """How many attachments the .zip leaves out for a reason known without
    opening the file store (skipped at build, or not passing the scan rule);
    the meeting page says so next to the button (WT-003). Files missing from
    the store are found while downloading and listed in NOT-INCLUDED.txt."""
    from documents.services import downloadable

    return sum(
        1
        for item in packet.items.select_related("version")
        if item.skipped_reason or not downloadable(item.version)
    )


def packet_for(user, meeting: Meeting, packet_id) -> MeetingPacket | None:
    """A packet of this (already scoped) meeting that this person may open.
    People without board access get the latest build only (owners see a
    document's current version, never earlier ones)."""
    packet = (
        MeetingPacket.objects.filter(meeting=meeting, pk=packet_id)
        .select_related("document", "version")
        .first()
    )
    if packet is None:
        return None
    if not Document.objects.for_user(user).filter(pk=packet.document_id).exists():
        return None
    if not can(user, "document.view_board"):
        latest = MeetingPacket.objects.filter(meeting=meeting, variant=packet.variant).first()
        if latest.pk != packet.pk or packet.document.current_version_id != packet.version_id:
            return None
    if packet.document.current_version_id != packet.version_id and newest_only(packet.document):
        return None
    return packet


def item_file_ids(meeting: Meeting) -> list[int]:
    """The workflow files a board packet built now would hold: one joins once its scan is
    clean."""
    items = _sections(meeting, SYSTEM, BOARD_AUDIENCE)
    return sorted(f.pk for s in [*items[0], *items[1]] for f in s.files)


def _item_file(row: dict):
    """(attachment, why it is left out or "") for a bundled workflow file."""
    from documents.attachments import current_scan
    from documents.models import Attachment

    attachment = Attachment.objects.filter(pk=row.get("attachment")).first()
    if attachment is None:
        return None, "no longer available"
    if current_scan(attachment) != ScanResult.CLEAN:
        return None, "waiting for a clean malware scan"
    return attachment, ""


def _file_name(attachment) -> str:
    from documents.validation import download_filename

    return download_filename(attachment.original_filename, attachment.content_type)


def _zip_name(position: int, version: DocumentVersion) -> str:
    from documents.validation import download_filename

    return f"{position:02d}-{download_filename(version.original_filename, version.content_type)}"


# --- The .zip download (streamed) ----------------------------------------------------------
# SEC-002 / R2-003: the archive is never held in memory or on the /tmp tmpfs
# (which counts against the container's memory). It is written straight into
# the response a chunk at a time (zipfile on an unseekable sink uses data
# descriptors), so a download holds about one chunk plus the compressor's state.
ZIP_CHUNK_BYTES = 256 * 1024
# One .zip at a time per person, and at most this many per window (counted from
# the audit log, so it holds across web processes).
ZIP_RATE_LIMIT = 10
ZIP_RATE_WINDOW = datetime.timedelta(minutes=15)
# A download may run this long; then the stream stops (fixres SEC-002).
ZIP_MAX_SECONDS = 30 * 60
# The person's slot lives as long as the stream: it is renewed whenever a
# chunk is sent and freed when the response closes; one left behind by a
# dead process expires this long after its last chunk.
ZIP_SLOT_SECONDS = ZIP_MAX_SECONDS + 10 * 60
ZIP_RENEW_SECONDS = 60  # renew at most this often (one cache write)


class PacketBusy(PacketError):
    """Too many .zip downloads by this person right now (rate limit)."""


def _slot_key(user) -> str:
    return f"packet-zip-slot:{user.pk}"


def _take_slot(user) -> bool:
    from django.core.cache import cache

    return cache.add(_slot_key(user), 1, timeout=ZIP_SLOT_SECONDS)


def _renew_slot(user) -> None:
    from django.core.cache import cache

    cache.touch(_slot_key(user), timeout=ZIP_SLOT_SECONDS)


def _free_slot(user) -> None:
    from django.core.cache import cache

    cache.delete(_slot_key(user))


def _recent_downloads(user) -> int:
    from audit.models import AuditEvent

    since = timezone.now() - ZIP_RATE_WINDOW
    return AuditEvent.objects.filter(
        action="meeting.packet_zip_downloaded", actor=user, occurred_at__gte=since
    ).count()


class _Sink:
    """Write-only target for ZipFile: keeps only what was written since the
    last drain (no tell/seek, so zipfile streams with data descriptors)."""

    def __init__(self):
        self._parts: list[bytes] = []
        self.held = 0
        self.most_held = 0

    def write(self, data) -> int:
        self._parts.append(bytes(data))
        self.held += len(data)
        self.most_held = max(self.most_held, self.held)
        return len(data)

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        self.held = 0
        return data


_NOTICE_HEAD = "These files are listed in the index but not in this .zip:\r\n\r\n"
UNREADABLE = "the stored file could not be read; ask the board for a copy"


def _readable(version: DocumentVersion) -> bool:
    """The stored file is there (WT-003): a version whose file is missing from
    the file store is left out of the .zip and listed, never a server error."""
    try:
        return bool(version.file.name) and version.file.storage.exists(version.file.name)
    except (OSError, ValueError):
        return False


class PacketZipStream:
    """Iterator of the .zip's bytes for a StreamingHttpResponse. ``close()``
    (called by Django when the response ends, even if never iterated) frees the
    person's download slot."""

    def __init__(self, entries, notice: str, stamp, user):
        self._entries = entries
        self._notice = notice
        # Files that could not be opened while streaming (WT-003): listed in
        # NOT-INCLUDED.txt at the end of the archive, never a server error.
        self.unreadable: list[str] = []
        self._stamp = stamp
        self._user = user
        self.sink = _Sink()
        self._gen = self._chunks()
        self._closed = False
        self._started = timezone.now()
        self._renewed = self._started

    def __iter__(self):
        return self

    def __next__(self) -> bytes:
        now = timezone.now()
        if (now - self._started).total_seconds() > ZIP_MAX_SECONDS:
            # Too slow: stop, so one download never holds a web thread for long.
            self.close()
            raise StopIteration
        chunk = next(self._gen)
        if (now - self._renewed).total_seconds() >= ZIP_RENEW_SECONDS:
            _renew_slot(self._user)  # still sending: the slot stays taken
            self._renewed = now
        return chunk

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._gen.close()
        finally:
            _free_slot(self._user)

    def _chunks(self):
        sink = self.sink
        with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, version in self._entries:
                info = zipfile.ZipInfo(name, date_time=self._stamp)
                info.compress_type = zipfile.ZIP_DEFLATED
                try:
                    src = version.file.open("rb")
                except (OSError, ValueError):
                    # Gone from the file store since the check in packet_zip:
                    # opened before the entry starts, so the archive stays whole.
                    self.unreadable.append(name)
                    continue
                with src, archive.open(info, "w") as dst:
                    while chunk := src.read(ZIP_CHUNK_BYTES):
                        dst.write(chunk)
                        if sink.held:
                            yield sink.drain()
                if sink.held:
                    yield sink.drain()
            notice = self._notice
            if self.unreadable:
                if not notice:
                    notice = _NOTICE_HEAD
                notice += "".join(
                    f"{name}: Not included: the stored file could not be read.\r\n"
                    for name in self.unreadable
                )
            if notice:
                info = zipfile.ZipInfo("NOT-INCLUDED.txt", date_time=self._stamp)
                archive.writestr(info, notice)
        if sink.held:
            yield sink.drain()


def packet_zip(packet: MeetingPacket, *, user, request=None) -> tuple[PacketZipStream, str]:
    """The packet PDF plus every attachment that may be downloaded now by this
    person, as a stream. Entry names are generated (number + sanitized name
    ending in the validated extension); file contents are copied, never
    opened. Raises PacketBusy when this person already has a download running
    or has reached ZIP_RATE_LIMIT in the window."""
    from documents import esign
    from documents.services import downloadable
    from documents.validation import safe_filename

    if not downloadable(packet.version):
        raise PacketError("The packet can't be downloaded until it passes a malware scan.")
    if _recent_downloads(user) >= ZIP_RATE_LIMIT:
        raise PacketBusy(
            "You have downloaded several packets in the last few minutes. Please try again later."
        )
    if not _take_slot(user):
        raise PacketBusy("Your other packet download is still running. Try again when it ends.")
    try:
        can_board = can(user, "document.view_board")
        visible = set(Document.objects.for_user(user).values_list("pk", flat=True))
        when = timezone.localdate(packet.meeting.starts_at)
        stamp = timezone.localtime(packet.built_at).timetuple()[:6]
        included, skipped = [], []
        entries = []
        if _readable(packet.version):
            entries.append((_zip_name(0, packet.version), packet.version))
        else:
            skipped.append(("The packet PDF", UNREADABLE + " or download the PDF again later"))
        total = packet.version.size
        for item in packet.items.select_related("document", "version"):
            reason = item.skipped_reason
            if not reason:
                if item.document_id not in visible or (
                    not can_board
                    and item.document.current_version_id != item.version_id
                    and not esign.is_copy_of(item.document.current_version_id, item.version_id)
                ):
                    reason = "no longer available to you"
                elif not downloadable(item.version):
                    reason = _skip_reason(item.version) or "not available"
                elif total + item.version.size > ZIP_MAX_BYTES:
                    reason = "too large to bundle; download it from Documents"
                elif not _readable(item.version):
                    reason = UNREADABLE
            if reason:
                skipped.append((item.position, reason))
                continue
            entries.append((_zip_name(item.position, item.version), item.version))
            total += item.version.size
            included.append(item)
        # D197: workflow files bundled under their item's folder (an ARC
        # request's plans and photos), checked again now: a clean scan only.
        bundled = 0
        for row in packet.item_files or []:
            attachment, reason = _item_file(row)
            name = _item_folder(row.get("item"))
            if attachment is not None and not reason:
                if total + attachment.size > ZIP_MAX_BYTES:
                    reason = "too large to bundle; open it in the portal"
                elif not _readable(attachment):
                    reason = UNREADABLE
            if reason:
                skipped.append((f"{name} file", reason))
                continue
            entries.append((f"{name}/{_file_name(attachment)}", attachment))
            total += attachment.size
            bundled += 1
        notice = ""
        if skipped:
            lines = [f"{pos}. Not included: {why}." for pos, why in skipped]
            notice = _NOTICE_HEAD + "\r\n".join(lines) + "\r\n"
        for item in included:
            record_event(
                "document.downloaded",
                request=request,
                actor=user,
                target=item.document,
                metadata={"version": item.version.number},
            )
        record_event(
            "meeting.packet_zip_downloaded",
            request=request,
            actor=user,
            target=packet.meeting,
            metadata={
                "variant": packet.variant,
                "packet_id": packet.pk,
                "files": len(entries),
                "skipped": len(skipped),
                **({"item_files": bundled} if bundled else {}),
            },
        )
    except BaseException:
        _free_slot(user)
        raise
    filename = safe_filename(f"{packet.variant} packet {when:%Y-%m-%d}", "zip")
    return PacketZipStream(entries, notice, stamp, user), filename


__all__ = [
    "PacketBusy",
    "PacketError",
    "PacketZipStream",
    "attachment_choices",
    "build_packet",
    "minutes_choices",
    "packet_for",
    "packet_zip",
    "visible_packets",
]
