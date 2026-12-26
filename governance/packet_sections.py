"""Each agenda item's own section in the meeting packet (0.90.0, D197).

The packet used to list the agenda's titles only. Now every item on the
meeting's agenda carries its details, built from the page or record it came
from, keyed on the item's source (``AgendaItem.source_key``):

* a registry ``DETAILS`` maps a source key (``budget``, ``reserve_plan``,
  ``govcal:records_retention``, ``arc_request``...) to a function that
  returns the section's one-line summary (for the contents page) and its
  paragraphs (for the PDF);
* a source with nothing more to say gets the common head (type, state,
  motion, description) and a clear "Details: open in the portal" line;
* the board adds documents per item on the item's page (``AgendaItem.documents``);
  they are listed under the item and bundled in the packet's .zip.

Every read is scoped: documents through ``Document.objects.for_user`` (the
builder, a board member or the manager), other areas' records the way their
own pages read them for the board (``system_access`` with a reason, as the
existing packet's figures do). A file is listed only once it passed the
malware scan. Items whose matter is a serving board member's own (D65) get
no details in the shared packet: that member gets the packet too.

Audiences: ``owner`` (the owner packet: public items only, no confidential
figures, no names), ``board`` (every item; private items in a separate,
sealed executive-session section), ``auditor`` (the board packet without
the executive session, as before).
"""

from __future__ import annotations

import datetime
from collections.abc import Callable
from dataclasses import dataclass, field

from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core import pdf
from core.money import format_cents
from core.scoping import system_access

OWNER, BOARD, AUDITOR = "owner", "board", "auditor"
OPEN_IN_PORTAL = "Details: open in the portal"
RECUSED_WORDS = (
    "You're recused from this item (your own matter, D65): its details are not in your copy "
    "of the packet. The other board members have them."
)
SEALED_HEADING = "Executive session (sealed)"
SEALED_WORDS = (
    "CONFIDENTIAL \u2013 executive session. For the board only: never in an owner copy or "
    "the copy without the executive session. Do not share or post."
)
MAX_ROWS = 40  # a list longer than this ends with "and N more" (open the page)


@dataclass(frozen=True)
class Context:
    meeting: object
    actor: object
    audience: str  # OWNER | BOARD | AUDITOR
    as_of: datetime.date

    @property
    def owner(self) -> bool:
        return self.audience == OWNER


@dataclass
class Section:
    number: str  # the item's label on the agenda ("3", or "E1" for a private item)
    item: object
    title: str
    summary: str
    paragraphs: list = field(default_factory=list)
    documents: list = field(default_factory=list)  # library Documents (scoped)
    private: bool = False
    # Workflow files bundled in the .zip under the item's folder (an ARC
    # request's plans and photos that passed the scan): documents.Attachment.
    files: list = field(default_factory=list)


# --- Helpers -------------------------------------------------------------------------------


def _day(d) -> str:
    if d is None:
        return "no date set"
    return f"{d:%B} {d.day}, {d.year}"


def _row(label: str, *values: str) -> tuple[str, str]:
    return ("mono", pdf.label_values(pdf.plain(label)[:60], *values))


def _url(name: str, *args) -> str:
    try:
        return reverse(name, args=args)
    except NoReverseMatch:
        return ""


def _portal(path: str) -> str:
    if not path:
        return OPEN_IN_PORTAL + "."
    return f"{OPEN_IN_PORTAL}: {pdf.portal_address()}{path}"


def _more(rows: list, shown: int = MAX_ROWS) -> list:
    if len(rows) <= shown:
        return []
    return [("small", f"and {len(rows) - shown} more: open the page in the portal")]


# --- Per-source details --------------------------------------------------------------------
# Each takes (item, ctx) and returns (summary, paragraphs). They read through
# the source's own record; owners get only what the owner pages show.

Details = Callable[[object, Context], tuple[str, list]]
DETAILS: dict[str, Details] = {}


def details(*keys: str):
    def wrap(func: Details) -> Details:
        for key in keys:
            DETAILS[key] = func
        return func

    return wrap


def _source_obj(item):
    from governance import agenda_sources

    return agenda_sources.source_object(item)


def _budget_for(item):
    """The proposed budget an item is about: its source record, else (a
    governance-calendar budget topic) the coming fiscal year's draft."""
    from ledger.models import Budget, BudgetStatus

    if item.source_key == "budget":
        return _source_obj(item)
    from ledger.books import periods

    fy = periods.fiscal_year_of(timezone.localdate()) + 1
    return (
        Budget.objects.filter(fiscal_year=fy).first()
        or Budget.objects.filter(status=BudgetStatus.DRAFT).order_by("-fiscal_year").first()
    )


@details("budget", "govcal:budget_adoption", "govcal:budget_preparation")
def _budget(item, ctx):
    from ledger import services as ledger
    from ledger.models import Budget, BudgetStatus

    budget = _budget_for(item)
    if budget is None:
        return "No budget drafted yet", [
            ("normal", "No budget for the coming year is drafted yet."),
            ("small", _portal(_url("budgets"))),
        ]
    summary = ledger.budget_summary(budget)
    last = Budget.objects.filter(fiscal_year=budget.fiscal_year - 1).first()
    last_lines = {}
    if last is not None:
        for line in last.lines.all():
            last_lines[(line.kind, line.name)] = line.annual_cents
    out = [
        ("normal", f"**{pdf.plain(str(budget))}** ({budget.get_status_display().lower()})."),
        ("normal", "**Proposed budget by line**"),
        _row("", "Proposed", f"FY{budget.fiscal_year - 1}", "Change"),
    ]
    lines = sorted(summary["lines"], key=lambda ln: (ln.kind != "income", ln.name.lower()))
    for line in lines[:MAX_ROWS]:
        before = last_lines.get((line.kind, line.name))
        out.append(
            _row(
                f"{'Income' if line.kind == 'income' else 'Expense'}: {line.name}",
                format_cents(line.annual_cents),
                format_cents(before) if before is not None else "new",
                format_cents(line.annual_cents - before) if before is not None else "",
            )
        )
    out += _more(lines)
    last_summary = ledger.budget_summary(last) if last is not None else None
    for label, key in (("Total income", "income"), ("Total expenses", "expense"), ("Net", "net")):
        prior = last_summary[key] if last_summary else None
        out.append(
            _row(
                label,
                format_cents(summary[key]),
                format_cents(prior) if prior is not None else "",
                format_cents(summary[key] - prior) if prior is not None else "",
            )
        )
    # The assessment effect (owner 2026-12-12): the monthly amount per home
    # adoption charges and where it goes, from the one source the budget
    # page, the owners' page and the notices use (budget_prep.assessment_split).
    from ledger import budget_prep

    with system_access("packet: assessment split"):
        split = budget_prep.assessment_split(budget)
        spending = budget_prep.spending_check(budget, split)
    out.append(("normal", ""))
    out += assessment_effect_rows(split, spending=spending)
    # The draft owner notice.
    out.append(("normal", ""))
    out.append(("normal", "**Draft owner notice**"))
    stage = "adopted" if budget.status == BudgetStatus.ADOPTED else "proposed"
    try:
        subject, body, _facts = ledger.budget_notice_wording(budget, stage)
    except ledger.LedgerError:
        subject, body = "", ""
    status = ledger.budget_notice_status(budget, stage)
    if status:
        out.append(("small", pdf.plain(f"Owner notices: {status.get('words') or ''}".strip())))
    if subject:
        out.append(("normal", pdf.plain(f"Subject: {subject}")))
        out += [("normal", pdf.plain(p)) for p in body.split("\n\n") if p.strip()]
    if not ctx.owner:
        out.append(("small", _portal(_url("budget_detail", budget.pk))))
    return (
        f"Proposed budget by line \u00b7 change from FY{budget.fiscal_year - 1} \u00b7 "
        "assessment effect \u00b7 draft owner notice",
        out,
    )


@details("govcal:annual_meeting")
def _annual_meeting(item, ctx):
    from community.rules import rule_with_citation
    from governance import services
    from governance.models import Meeting, MeetingKind, MeetingStatus

    annual = (
        Meeting.objects.filter(
            kind=MeetingKind.ANNUAL,
            status=MeetingStatus.SCHEDULED,
            starts_at__gte=timezone.now() - datetime.timedelta(days=1),
        )
        .order_by("starts_at")
        .first()
    )
    out = [("normal", "**Proposed date and place**")]
    if annual is None:
        out.append(
            (
                "normal",
                "Not scheduled yet: the board sets the date and place"
                + (f" (due by {_day(item.due_on)})." if item.due_on else "."),
            )
        )
    else:
        when = timezone.localtime(annual.starts_at)
        out.append(("normal", f"{when:%A}, {_day(when)} at {when:%-I:%M %p}"))
        out.append(("normal", pdf.plain(f"Where: {annual.location or 'not set yet'}")))
    if annual is None:
        days, citation = rule_with_citation("meeting.owner_notice_days")
    else:
        days, citation = services.required_notice(annual)
    out += [("normal", ""), ("normal", "**Notice deadline**")]
    if days is None:
        out.append(("normal", "The owners' notice period is not set (Community settings)."))
    else:
        cite = f" ({pdf.plain(citation)})" if citation else " (no citation recorded)"
        out.append(("normal", f"Owners get at least {days} days' notice{cite}."))
        if annual is not None:
            out.append(
                ("normal", f"Last day to send the notice: {_day(services.notice_mail_by(annual))}.")
            )
    out += [("normal", ""), ("normal", "**Draft notice**")]
    if annual is None:
        out.append(("normal", "Drafted once the meeting is scheduled."))
    else:
        subject, body, _facts = services.meeting_notice_wording(annual)
        status = services.notice_status(annual)
        if status:
            out.append(("small", pdf.plain(f"Notice: {status.get('words') or ''}".strip())))
        out.append(("normal", pdf.plain(f"Subject: {subject}")))
        out += [("normal", pdf.plain(p)) for p in body.split("\n\n") if p.strip()]
    if not ctx.owner:
        out.append(("small", _portal(_url("meeting_detail", annual.pk) if annual else "")))
    return "Proposed date and place \u00b7 notice deadline and bylaw \u00b7 draft notice", out


@details(
    "reserve_plan",
    "year_end_minimum",
    "year_end_sweep",
    "year_end_credit",
    "govcal:reserve_review",
    "govcal:year_end_reserve",
)
def _reserves(item, ctx):
    from core import features

    if not features.enabled("reserves"):
        return "Reserves are switched off", [("normal", "The reserves feature is off.")]
    from ledger import reserve_minimum, reserve_plan

    out = [("normal", "**Reserve balance**")]
    cents, source, as_of = reserve_minimum.balance(ctx.as_of)
    out.append(_row(f"Reserve fund ({source}, as of {_day(as_of)})", format_cents(cents)))
    result, _balance = reserve_plan.current_projection()
    out += [("normal", ""), ("normal", "**The plan**")]
    from ledger.models import ReservePlanSettings

    plan = ReservePlanSettings.get()
    years = len(result.rows)
    if result.percent_funded is not None:
        out.append(_row("Percent funded", f"{result.percent_funded}%"))
    out.append(_row("Annual contribution", format_cents(plan.annual_contribution_cents)))
    out.append(_row("Contribution the plan needs", format_cents(result.needed_contribution_cents)))
    out.append(
        _row(
            f"Lowest balance in {years} years ({result.lowest_year})",
            format_cents(result.lowest_end_cents),
        )
    )
    if result.first_negative_year:
        out.append(("normal", f"The fund runs short in {result.first_negative_year}."))
    horizon = ctx.as_of.year + 3
    due = [
        (row.year, name, cents)
        for row in result.rows
        if row.year <= horizon
        for name, cents in row.items
    ]
    out += [("normal", ""), ("normal", "**Components due in the next 3 years**")]
    if due:
        for year, name, c in due[:MAX_ROWS]:
            out.append(_row(f"{year}: {name}", format_cents(c)))
        out += _more(due)
    else:
        out.append(("normal", "None."))
    out += [("normal", ""), ("normal", "**Reserve target: now and proposed**")]
    now = reserve_minimum.current()
    out.append(
        _row("Reserve target in force now", format_cents(now.amount_cents) if now else "none")
    )
    from ledger import year_end

    for prop in year_end.waiting():
        out.append(
            _row(
                pdf.plain(year_end.title(prop)),
                format_cents(prop.amount_cents + prop.credit_cents),
            )
        )
        if not ctx.owner:
            for line in (year_end.working_text(prop) or "").splitlines()[:MAX_ROWS]:
                if line.startswith(year_end.SECTION):  # a section heading (0.111.0)
                    out.append(("normal", pdf.plain(line[len(year_end.SECTION) :])))
                elif line.strip():
                    out.append(("small", pdf.plain(line)))
    if not ctx.owner:
        out.append(("small", _portal(_url("reserve_plan"))))
    return (
        "Reserve balance \u00b7 the plan \u00b7 components due in 3 years \u00b7 "
        "current target and the proposal",
        out,
    )


@details("govcal:records_retention", "records_retention", "records_disposal")
def _retention(item, ctx):
    from documents import retention
    from documents.own_matters import withheld_as_own_matter

    due = retention.due(ctx.as_of)
    visible = set(
        library(ctx.actor, own_matters=True)
        .filter(pk__in={d.document.pk for d in due})
        .values_list("pk", flat=True)
    )
    rows = [d for d in due if d.document.pk in visible]
    if ctx.owner:
        return "Records past their retention period (count)", [
            (
                "normal",
                f"{len(rows)} record version(s) are past their retention period. The board "
                "decides which to dispose of; no record is destroyed without that decision.",
            )
        ]
    out = [
        (
            "small",
            "Each record, its category, the retention rule, when it became eligible and the "
            "proposed action.",
        )
    ]
    if not rows:
        out.append(("normal", "No record is past its retention period."))
    # Everyone reads this item, so a record withheld from one of them is not named (#606).
    people = readers(ctx.actor) if rows else ()
    unnamed = set().union(*(withheld_as_own_matter(u) for u in people))
    for d in rows[:MAX_ROWS]:
        if d.held:
            action = "Keep: under a legal hold"
        elif d.pending is not None:
            action = "Dispose of: already proposed, waiting for the board's decision"
        else:
            action = "Dispose of (proposed)"
        name = (
            "A record about a board member's own matter"
            if d.document.pk in unnamed
            else d.document.title
        )
        rule = f"keep {d.years} year(s) after {d.basis_phrase}"
        out.append(
            (
                "normal",
                pdf.plain(
                    f"{name} (version {d.version.number}) \u2013 "
                    f"{d.document.get_category_display()}; {rule}; eligible since "
                )
                + f"{_day(d.kept_until)}. Proposed action: {action}.",
            )
        )
    out += _more(rows)
    out.append(("small", _portal(_url("records_retention"))))
    return (
        "Each record: title, category, retention rule, date it became eligible \u00b7 "
        "proposed action",
        out,
    )


def _arc_request(item):
    from arc.models import ArcRequest

    with system_access("packet: ARC request of an agenda item"):
        return ArcRequest.objects.filter(pk=item.source_id).select_related("lot").first()


@details("arc_request", "arc_appeal", "arc_referral")
def _arc(item, ctx):
    from arc import services as arc
    from arc.models import ArcState, ReviewerVote
    from documents.attachments import attachments_for, current_scan
    from documents.models import ScanResult
    from documents.services import scan_allows_download

    if ctx.owner:
        # 0.90.0 review C-5: an ARC request (private) never reaches the
        # owner packet; guard in depth.
        return OPEN_IN_PORTAL, [("normal", OPEN_IN_PORTAL + ".")]
    req = _arc_request(item)
    if req is None:
        return OPEN_IN_PORTAL, [("normal", OPEN_IN_PORTAL + ".")]
    out = [("normal", "**Application**")]
    out.append(("normal", pdf.plain(f"ARC request #{req.pk}: {req.title}")))
    out.append(("normal", pdf.plain(f"Home: {req.lot.street_address.splitlines()[0]}")))
    out.append(("normal", f"State: {req.get_state_display()}"))
    out.append(("normal", pdf.plain(req.description)))
    if req.materials:
        out.append(("normal", pdf.plain(f"Materials: {req.materials}")))
    if req.planned_start or req.planned_completion:
        out.append(
            (
                "normal",
                f"Planned: {_day(req.planned_start)} to {_day(req.planned_completion)}",
            )
        )
    out += [
        ("normal", ""),
        ("normal", "**Plans and photos** (files that passed the malware scan; in the .zip)"),
    ]
    removed = arc.removed_file_ids(req)
    files = [a for a in attachments_for(req) if a.pk not in removed]
    # D197: only files a scan found clean, whatever the download setting.
    clean = [
        a
        for a in files
        if scan_allows_download(current_scan(a)) and current_scan(a) == ScanResult.CLEAN
    ]
    for a in clean[:MAX_ROWS]:
        label = f" ({a.label})" if a.label else ""
        out.append(
            ("normal", pdf.plain(f"{a.original_filename}{label}, {max(1, a.size // 1024)} KB"))
        )
    if not clean:
        out.append(("normal", "No scanned files."))
    if len(files) > len(clean):
        out.append(
            (
                "small",
                f"{len(files) - len(clean)} file(s) not listed: waiting for a clean malware scan.",
            )
        )
    out += [("normal", ""), ("normal", "**Committee recommendation**")]
    latest = {}
    for v in ReviewerVote.objects.filter(request=req).order_by("created_at", "pk"):
        latest[v.reviewer_id] = v
    if latest:
        counts: dict[str, int] = {}
        for v in latest.values():
            label = v.get_position_display()
            counts[label] = counts.get(label, 0) + 1
        for label, n in sorted(counts.items()):
            out.append(_row(label, str(n)))
        for v in list(latest.values())[:MAX_ROWS]:
            if v.comment.strip():
                out.append(
                    (
                        "small",
                        pdf.plain(f"\u2013 {v.get_position_display()}: {v.comment.strip()[:400]}"),
                    )
                )
    else:
        out.append(("normal", "No committee positions recorded yet."))
    out += [("normal", ""), ("normal", "**Neighbor sign-offs**")]
    from arc.signoffs import summary as signoff_summary

    with system_access("packet: the request's neighbor sign-off counts"):
        signoffs = signoff_summary(req)["rows"]
    if signoffs:
        objecting = sum(s.objects for s in signoffs)
        if objecting:
            out.append(("normal", f"**Neighbors who object: {objecting}**"))
        counts = {}
        # Each neighbor once: under the objections, else by what is recorded.
        for s in signoffs:
            if s.objects:
                continue
            counts[s.get_state_display()] = counts.get(s.get_state_display(), 0) + 1
        for label, n in sorted(counts.items()):
            out.append(_row(label, str(n)))
    else:
        out.append(("normal", "No neighbor was asked."))
    out += [("normal", ""), ("normal", "**Rule citations**")]
    cites = []
    for name in req.project_types or ([req.project_type] if req.project_type else []):
        pt = arc.project_type_named(name)
        if pt is not None and pt.citation:
            cites.append(f"{pt.name}: {pt.citation}")
    review = arc.review_period_words()
    cites.append(f"Review period: {review}")
    out += [("normal", pdf.plain(c)) for c in cites]
    due = req.appeal_due_on if req.state == ArcState.APPEAL else req.review_due_on
    out += [("normal", ""), ("normal", f"**Deadline**: {_day(due)}")]
    out.append(("small", _portal(_url("arc_detail", req.pk))))
    return (
        "Application, plans and photos \u00b7 committee recommendation \u00b7 neighbor sign-offs "
        f"\u00b7 rule citations \u00b7 deadline {_day(due)}",
        out,
        clean,
    )


@details("contract", "govcal:contract_renewals")
def _contract(item, ctx):
    contract = _source_obj(item) if item.source_key == "contract" else None
    if contract is None:
        return OPEN_IN_PORTAL, [("small", _portal(item.link_url))]
    out = [
        _row("Vendor", pdf.plain(contract.vendor.name)[:30]),
        _row("Each invoice up to", format_cents(contract.amount_cap_cents)),
    ]
    if contract.total_cap_cents:
        out.append(_row("Total up to", format_cents(contract.total_cap_cents)))
    out.append(_row("Schedule", contract.get_schedule_display()))
    out.append(_row("Starts", _day(contract.starts_on)))
    out.append(_row("Ends", _day(contract.ends_on) if contract.ends_on else "open-ended"))
    if contract.citation:
        out.append(("small", pdf.plain(f"Authority: {contract.citation}")))
    if not ctx.owner:
        out.append(("small", _portal(_url("contract_detail", contract.pk))))
    return "Vendor, amounts, term and authority", out


@details("govcal:insurance_renewals")
def _insurance(item, ctx):
    """D205: the policies in force, any minimums the board noted with how
    the policies compare (advisory, owner 2026-12-13), a lapse (§ 5312(c))
    and one short "what the law says" line.
    The board's packet only: an owner's copy gets the due date and authority
    (as any calendar topic)."""
    if ctx.owner:
        return _govcal(item, ctx)
    from documents import insurance

    summary, out = _govcal(item, ctx)
    out = out[:-1]  # the portal line goes last
    policies = insurance.in_force(ctx.as_of)
    out.append(("normal", "**Policies in force**"))
    for p in policies[:MAX_ROWS]:
        out.append(_row(f"{p.get_kind_display()}: {p.carrier}"[:40], f"ends {_day(p.ends_on)}"))
        if p.coverage_reduced:
            out.append(("small", "Coverage reduced at this renewal (see the policy)."))
    out += _more(policies)
    if not policies:
        out.append(("normal", "No policy in force is recorded under Renewals."))
    chk = insurance.check(ctx.as_of)
    # Owner 2026-12-13: advisory. The minimums the board noted, each with how
    # the policies compare; the Act's lines in one short paragraph.
    out.append(("normal", "**Insurance minimums noted**"))
    if chk.silent:
        out.append(("normal", "None noted (nothing is required here)."))
    for r in chk.recorded:
        out.append(_row(r.label[:40], r.status_label))
        out.append(("small", pdf.plain(f"Noted: {r.needed}; on file: {r.found}. {r.citation}")))
    if chk.lapsed:
        out.append(
            (
                "normal",
                "**Required insurance is not in force: every owner is to be told promptly "
                "by hand delivery or prepaid U.S. mail (\u00a7 5312(c)).** A draft letter is "
                "in Paper mail.",
            )
        )
    looks = [r for r in chk.act if r.status != insurance.MET]
    out.append(
        (
            "small",
            pdf.plain(
                "What the law says (68 Pa.C.S. \u00a7 5312): property insurance on the common "
                "facilities and general liability with medical payments, to the extent "
                "reasonably available"
                + (
                    f"; {len(looks)} point(s) worth checking with the agent (see Renewals)"
                    if looks
                    else ""
                )
                + "."
            ),
        )
    )
    below = chk.below
    if below:
        out.insert(0, ("normal", f"{len(below)} policy limit(s) below a minimum the board noted."))
    out.append(("small", _portal(_url("renewals"))))
    return ("Below a noted minimum \u00b7 " if below else "") + summary + (
        " \u00b7 policies and coverage"
    ), out


@details("collection_referral")
def _collection(item, ctx):
    from ledger import services as ledger

    case = _source_obj(item)
    if case is None or ctx.owner:
        return OPEN_IN_PORTAL, [("normal", OPEN_IN_PORTAL + ".")]
    out = [("small", "Account totals only; no owner is named here.")]
    with system_access("packet: collection case totals"):
        aging = ledger.aging(case.lot_id, ctx.as_of)
    for bucket in ledger.BUCKETS:
        out.append(_row(ledger.BUCKET_LABELS[bucket], format_cents(aging[bucket])))
    out.append(_row("Stage", case.state.replace("_", " ")))
    out.append(_row("Open since", _day(timezone.localdate(case.opened_at))))
    out.append(("small", _portal(_url("collection_detail", case.pk))))
    return "Amounts owed by age \u00b7 stage \u00b7 open since", out


@details("topic_request")
def _topic(item, ctx):
    from governance.models import TopicRequest

    with system_access("packet: owner's topic of an agenda item"):
        req = TopicRequest.objects.filter(agenda_item=item).select_related("lot").first()
    if req is None:
        return OPEN_IN_PORTAL, [("normal", OPEN_IN_PORTAL + ".")]
    out = [("normal", pdf.plain(req.title))]
    if req.description:
        out.append(("normal", pdf.plain(req.description)))
    out.append(("small", f"Asked for by an owner on {_day(timezone.localdate(req.created_at))}."))
    if not ctx.owner:
        out.append(("small", pdf.plain(f"Home: {req.lot.street_address.splitlines()[0]}")))
        if req.wants_to_speak:
            out.append(("small", "The owner asks to speak at the meeting."))
    return "The owner's topic as asked", out


@details("minutes")
def _previous_minutes(item, ctx):
    """Item 2 of a board meeting (D-ONE-AGENDA): the minutes themselves are
    the packet's "Minutes of the previous meeting" part."""
    from governance import minutes_item

    previous = _source_obj(item)
    if previous is None:
        return OPEN_IN_PORTAL, [("normal", OPEN_IN_PORTAL + ".")]
    out = [_row("Meeting", minutes_item._full_day(minutes_item._held(previous)))]
    if ctx.owner:
        # Owner packets carry approved minutes only (0.133 review BUG-003).
        out.append(
            (
                "normal",
                "The board approves these minutes at this meeting; owners get them once "
                "they are approved.",
            )
        )
    else:
        out.append(
            (
                "normal",
                "The draft is in this packet under \u201cMinutes of the previous meeting\u201d.",
            )
        )
    if minutes_item.approved(previous):
        out.append(("small", "Already approved."))
    elif not ctx.owner:
        out.append(("small", _portal(item.link_url)))
    return "The minutes to approve", out


def _govcal(item, ctx):
    from governance import govcal

    topic = govcal.TOPICS.get(item.source_key.split(":", 1)[1]) if ":" in item.source_key else None
    out = []
    if item.due_on:
        out.append(_row("Due by", _day(item.due_on)))
    if topic is not None and topic.citation:
        out.append(("small", pdf.plain(f"Authority: {topic.citation}")))
    out.append(("small", _portal(item.link_url) if not ctx.owner else OPEN_IN_PORTAL + "."))
    return "Due date and authority", out


# --- Building the sections -----------------------------------------------------------------


def details_for(item) -> Details | None:
    """The details function for this item's source, or None (the common
    head and "Details: open in the portal")."""
    key = item.source_key or ""
    if key in DETAILS:
        return DETAILS[key]
    if key.startswith("govcal:"):
        return _govcal
    return None


def readers(builder=None) -> set:
    """Everyone who reads the board packet: the serving board members and the manager with a
    login, and whoever builds it."""
    from core.manager_routing import who_must_act
    from governance import agenda

    out = {p.user for p in agenda.serving_people() if p.user_id is not None}
    out |= set(who_must_act("meeting.view_executive"))
    return out | {builder} if getattr(builder, "pk", None) is not None else out


def recused_members(meeting) -> dict:
    """{user: {item ids}} for each serving board member with a login whose
    own matter (D65) is on this meeting's agenda, and the manager whose own a
    private item is, as the item's page has it (0.179.6): they get their own copy
    without those items' details (coordinator's decision, 0.90.0)."""
    from governance import agenda

    # The items the meeting's agenda lists, tabled ones it ended with too
    # (Aikido, 0.133), so a recused member keeps their copy without them.
    items = [r["item"] for r in agenda.numbered(meeting, board=True) if r["item"] is not None]
    out: dict = {}
    for person in agenda.serving_people():
        if person.user_id is None:
            continue
        own = {item.pk for item in items if agenda.is_own_item(person.user, item)}
        if own:
            out[person.user] = own
    serving = {p.user for p in agenda.serving_people() if p.user_id is not None}
    for user in readers() - serving if items else ():
        own = {item.pk for item in items if agenda.withheld_from(user, item)}
        if own:
            out[user] = own
    return out


def _head(item, ctx) -> list:
    from governance import agenda

    out = [("small", f"Type: {agenda.kind_label(item.kind)} \u00b7 {item.stage_label}")]
    if item.description:
        out.append(("normal", pdf.plain(item.description)))
    if item.needs_decision and (item.motion_text or "").strip():
        out.append(("normal", "**Motion**"))
        out.append(("normal", pdf.plain(item.motion_text)))
    return out


def library(actor, *, own_matters: bool = False):
    """The library documents whoever makes a packet may put in it: a person's own, and for
    one the portal builds (D-MEETING-PREP) all but the copies made for one reader. Who may
    read the packet is judged as for any other."""
    from core.policy import SYSTEM
    from documents.models import (
        Document,
        auditor_packet_document_ids,
        recused_copy_document_ids,
        signed_copies,
    )

    if actor is not SYSTEM:
        return Document.objects.for_user(actor, own_matters=own_matters)
    found = Document.objects.unscoped("the portal builds the board's packet")
    for hidden in (auditor_packet_document_ids(), recused_copy_document_ids(None)):
        found = found.exclude(pk__in=hidden).exclude(pk__in=signed_copies(hidden))
    return found


def item_documents(item, ctx) -> list:
    """The documents the board added to this item, as this packet may hold
    them: current, not archived; the owner packet only owner-wide ones."""
    from documents.models import Visibility
    from governance.models_agenda import AgendaItem

    ids = AgendaItem.documents.through.objects.filter(agendaitem_id=item.pk).values_list(
        "document_id", flat=True
    )
    # Whoever makes the packet: the copy of a member whose own matter the item is leaves it out.
    docs = library(ctx.actor, own_matters=True).filter(
        pk__in=list(ids), archived=False, current_version__isnull=False
    )
    if ctx.owner:
        docs = docs.filter(visibility=Visibility.OWNERS)
    else:
        docs = docs.filter(visibility__in=[Visibility.OWNERS, Visibility.BOARD])
    return list(docs.select_related("current_version").order_by("title", "pk"))


def build(item, number: str, ctx: Context) -> Section:
    out = _head(item, ctx)
    summary = OPEN_IN_PORTAL
    files: list = []
    func = details_for(item)
    if func is not None:
        found = func(item, ctx)
        summary, more = found[0], found[1]
        files = list(found[2]) if len(found) > 2 else []
        out += more
    else:
        path = item.link_url or ("" if ctx.owner else _url("agenda_item", item.pk))
        out.append(("normal", _portal(path)))
    return Section(
        number=number,
        item=item,
        title=item.title,
        summary=summary,
        paragraphs=out,
        documents=item_documents(item, ctx),
        private=item.private,
        files=files,
    )


def withheld(section: Section) -> Section:
    """The same item for the member recused from it: its head only and the
    recusal line, no details, documents or files."""
    return Section(
        number=section.number,
        item=section.item,
        title=section.title,
        summary="You're recused from this item",
        paragraphs=[("normal", RECUSED_WORDS)],
        private=section.private,
    )


def sections(meeting, ctx: Context) -> tuple[list[Section], list[Section]]:
    """(open-session sections, executive-session sections) in agenda order,
    numbered as the packet's agenda numbers them. The owner packet and the
    copy without the executive session get no private item at all."""
    from governance import agenda

    public, private = [], []
    # One agenda (R1, owner 2026-12-17): the numbers of every screen, the
    # private items as E1, E2 (board packet only).
    for row in agenda.numbered(meeting, board=ctx.audience == BOARD):
        item = row["item"]
        if item is None:
            continue
        section = build(item, row["n"], ctx)
        # Private now or when the meeting ended (its E label): a tabled item
        # made public later stays sealed in this meeting's packets (Aikido, 0.133).
        section.private = row["private"]
        (private if row["private"] else public).append(section)
    return public, private


__all__ = [
    "AUDITOR",
    "BOARD",
    "DETAILS",
    "OPEN_IN_PORTAL",
    "OWNER",
    "SEALED_HEADING",
    "Context",
    "Section",
    "build",
    "details_for",
    "recused_members",
    "sections",
    "withheld",
]

# 0.91.0 (D204): the record sources' sections (violations, invoices,
# disbursements, approval-rule notices, resale certificates).
from governance import record_sections  # noqa: E402,F401


def assessment_effect_rows(split: dict, *, spending: dict | None = None) -> list:
    """The pack's "Assessment effect": the amount per home, today's, the
    change, and the split into operating costs, reserve contribution and
    reserve contribution, the rest (they add up to the amount), with the capital contributions,
    the reserve plan and the warnings, as the budget page shows them."""
    out = [("normal", "**Assessment effect**")]
    if not split["homes"]:
        return [*out, ("normal", "No homes are recorded yet.")]
    out.append(_row("Homes sharing the budget", str(split["homes"])))
    out.append(_row("Monthly assessment per home", format_cents(split["monthly_cents"])))
    if split["current_cents"] is not None:
        out.append(_row("Monthly assessment now", format_cents(split["current_cents"])))
        out.append(_row("Change per home, per month", format_cents(split["change_cents"])))
    out.append(("normal", "**Where each home's monthly assessment goes**"))
    out.append(_row("", "Per home, a month", "All homes, a year"))
    out.append(
        _row(
            "Operating costs",
            format_cents(split["operating_month_cents"]),
            format_cents(split["operating_year_cents"]),
        )
    )
    out.append(
        _row(
            "Reserve contribution",
            format_cents(split["reserve_month_cents"]),
            format_cents(split["reserve_year_cents"]),
        )
    )
    out.append(
        _row(
            "Monthly assessment",
            format_cents(split["monthly_cents"]),
            format_cents(split["monthly_year_cents"]),
        )
    )
    notes = [
        f"Operating costs are {format_cents(split['operating_expense_cents'])} a year"
        + (
            f", less {format_cents(split['other_income_cents'])} of other income"
            if split["other_income_cents"]
            else ""
        )
        + f", shared equally by the {split['homes']} homes over twelve months and rounded up "
        "to the cent; the reserve contribution is the rest of the assessment."
    ]
    if split["kept"]:
        notes.append(
            f"The budget needs {format_cents(split['needed_monthly_cents'])} a month per home; "
            f"the board keeps today's {format_cents(split['monthly_cents'])}, and the "
            f"{format_cents(split['kept_year_cents'])} a year difference is in the reserve "
            "contribution; the budget balances to zero."
        )
    if split["capital_cents"]:
        notes.append(
            f"Capital contributions from home sales ({format_cents(split['capital_cents'])} "
            "expected) go straight to the reserve fund and do not lower the assessment."
        )
    if split["reserve_plan_cents"] is not None:
        plan_year = format_cents(split["reserve_plan_cents"])
        plan = f"The adopted reserve plan calls for {plan_year} a year"
        notes.append(
            plan
            + (
                f"; this budget puts {format_cents(split['reserve_short_cents'])} less in."
                if split["reserve_short_cents"]
                else "; this budget meets it."
            )
        )
    if split["needs_sync"] or split["unassigned_cents"]:
        notes.append(
            "The draft does not balance to zero yet: Balance to Zero sets the assessment line "
            "and puts the rest into the reserve contribution. The figures above are what the "
            "monthly amount collects."
        )
    if spending:
        notes.append(
            f"Operating expenses look too low: {format_cents(spending['budgeted_cents'])} "
            f"budgeted against {format_cents(spending['actual_cents'])} actually spent in "
            f"FY{spending['year']}."
        )
    out += [("small", pdf.plain(n)) for n in notes]
    return out
