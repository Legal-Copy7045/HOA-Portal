"""The township records package (D-INSPECT): every inspection and corrective
action of a period as one PDF (Declaration Exhibit C: "maintain written
records of all inspections and maintenance actions, and make such records
available to officials of the township upon request").

Page one is the compliance summary (each scheduled round and storm, when it
was done, the result), then the deficiencies and what was done about them,
then each filed inspection's checklist, then the photos of the problems, one
to a page. Costs only when asked. Nothing about owners is printed.
"""

from __future__ import annotations

import io

from django.utils import timezone

from audit.services import record_event
from core import pdf
from operations import inspections as svc
from operations.inspection_models import (
    Finding,
    Inspection,
    InspectionState,
    Reason,
    Result,
)

_ROUNDS = [(12, "<"), (12, "<"), (pdf.FLEX, "<"), (10, "<")]
_FIXES = [(12, "<"), (pdf.FLEX, "<"), (30, "<")]
_ITEMS = [(pdf.FLEX, "<"), (9, "<")]
_MONEY = [(10, "<"), (pdf.FLEX, "<"), (pdf.MONEY_W, ">")]
MAX_PHOTO_PAGES = 60
MAX_YEARS = 5  # one package covers this many years at most (catch-up #315)
_WHOLE = 200  # lines: a note or a reason is printed whole (catch-up #321)


def _d(day) -> str:
    return f"{day:%b} {day.day}, {day.year}" if day else ""


def _filed(plans, start, end):
    return (
        Inspection.objects.filter(
            plan__in=plans,
            state=InspectionState.FILED,
            filed_at__date__gte=start,
            filed_at__date__lte=end,
        )
        .select_related("plan", "record")
        .order_by("filed_at", "pk")
    )


def records_pdf(
    plans, start, end, *, actor, with_costs=False, with_photos=True, request=None
) -> bytes:
    from core.money import format_cents

    plans = list(plans)
    filed = list(_filed(plans, start, end))
    paras: list = [*pdf.letterhead(), ("gap", "")]
    paras.append(("title", "Inspection and maintenance records"))
    paras.append(
        ("normal", f"**{_d(start)}** to **{_d(end)}** · prepared {_d(timezone.localdate())}")
    )
    # What was done comes only from the filed records (frozen when filed), so
    # a later change to a plan never rewrites them (Aikido PR 236). The plan
    # as it is now gives only its heading and the rounds still to do.
    cites = sorted({i.record.citation for i in filed if i.record.citation})
    if cites:
        paras.append(("small", pdf.plain("Required by: " + "; ".join(cites))))
    for plan in plans:
        mine = [i for i in filed if i.plan_id == plan.pk]
        paras += [("gap", ""), ("subheading", pdf.plain(plan.title))]
        earlier = sorted({i.record.plan_title for i in mine} - {plan.title})
        if earlier:
            paras.append(("small", pdf.plain("Filed as: " + "; ".join(earlier) + ".")))
        line = svc.schedule_words(plan)
        if svc.rain_words(plan):
            line += f", and {svc.rain_words(plan)} (within {plan.rain_days} days)"
        now = f" ({plan.citation})" if plan.citation else ""
        paras.append(("small", pdf.plain(f"Schedule now: {line}{now}.")))
        places = sorted({name for i in mine for name in i.record.places})
        if places:
            paras.append(("small", pdf.plain("Places inspected: " + ", ".join(places) + ".")))
        paras.append(("rowhead", pdf.grid(["Due", "Done", "Result", "Findings"], _ROUNDS)))
        rows = []  # (sort day, cells)
        answered = set()
        # A round filed before or after this period was done, on that day (#321).
        others = {
            i.record.round_due: i.record
            for i in Inspection.objects.filter(
                plan=plan,
                state=InspectionState.FILED,
                record__round_due__gte=start,
                record__round_due__lte=end,
            )
            .exclude(record__reason=Reason.STORM)
            .exclude(pk__in=[i.pk for i in mine])
            .select_related("record")
        }
        for i in mine:
            r = i.record
            result = r.get_rating_display()
            if r.reason == Reason.STORM:
                rain = f" ({svc.inches(r.rain_hundredths)} in)" if r.rain_hundredths else ""
                label = f"Storm {_d(r.storm_on)}"[:12]
                result = f"{result}, due {_d(r.round_due)}{rain}"
            elif r.round_due:
                label = _d(r.round_due)[:12]
                answered.add(r.round_due)
            else:
                label = "Extra"
            day = r.storm_on or r.round_due or timezone.localdate(r.filed_at)
            cells = [label, _d(timezone.localdate(r.filed_at)), result, str(i.findings.count())]
            rows.append((day, cells))
        for when in svc.due_dates(plan, start, end):
            if when in answered:
                continue
            if when in others:
                r = others[when]
                done = _d(timezone.localdate(r.filed_at))
                rows.append((when, [_d(when), done, r.get_rating_display(), ""]))
                continue
            late = when < timezone.localdate()
            rows.append((when, [_d(when), "", "Not done" if late else "Not due yet", ""]))
        for _day, cells in sorted(rows, key=lambda x: x[0]):
            paras += [("row", r) for r in pdf.grid_rows(cells, _ROUNDS)]
        if not rows:
            paras.append(("row", "Nothing due or done in this period."))
        changed = svc.schedule_changes(plan, start, end)
        if changed:
            # The "Not done" rows come from the schedule as it is now (catch-up #267).
            paras.append(
                (
                    "small",
                    pdf.plain(
                        "The schedule changed during or after this period ("
                        + ", ".join(_d(d) for d in changed)
                        + "): rounds not done follow the schedule as it is now."
                    ),
                )
            )
    findings = list(
        Finding.objects.filter(inspection__in=filed).select_related("inspection", "work_order")
    )
    paras += [("gap", ""), ("subheading", "Deficiencies and corrective actions")]
    if findings:
        paras.append(("rowhead", pdf.grid(["Found", "Deficiency", "Action"], _FIXES)))
        for f in findings:
            if f.state == "fixed":
                action = f"Fixed {_d(timezone.localdate(f.resolved_at))}"
            elif f.state == "closed":
                action = f"Closed {_d(timezone.localdate(f.resolved_at))}"
            elif f.work_order_id and f.work_order.state != "cancelled":  # SIR-503
                action = f"Work order WO-{f.work_order_id} open"
            else:
                action = "Open" + (f", follow up {_d(f.follow_up_on)}" if f.follow_up_on else "")
            text = f"{f.item_text}: {f.note}" if f.note else f.item_text
            cells = [_d(f.inspection.done_on), pdf.plain(text), pdf.plain(action)]
            paras += [("row", r) for r in pdf.grid_rows(cells, _FIXES, max_lines=_WHOLE)]
            if f.state == "closed":  # under its row: the column would cut it (#321)
                paras.append(("note", pdf.plain(f"Why it was closed: {f.resolution}")))
    else:
        paras.append(("row", "None found in this period."))
    if with_costs:
        spent = svc.costs(plans=plans)
        # The plan's current contract and places pick the invoices, so a later
        # change to them changes this list (catch-up #266): the heading says so.
        paras += [
            ("gap", ""),
            ("subheading", "Costs in this period (approved invoices)"),
            (
                "small",
                "By each plan's current contract and places: a later change to them changes "
                "this list.",
            ),
        ]
        shown = [i for i in spent["invoices"] if start <= i.invoice_date <= end]
        for inv in shown:
            cells = [
                f"{inv.invoice_date:%Y-%m-%d}",
                pdf.plain(f"{inv.vendor.name} · {inv.get_fund_display()}"),
                format_cents(inv.amount_cents),
            ]
            paras += [("row", r) for r in pdf.grid_rows(cells, _MONEY)]
        if not shown:
            paras.append(("row", "None in this period."))
        else:
            total = sum(i.amount_cents for i in shown)
            paras.append(("row", pdf.label_values("Total", format_cents(total))))
    for i in filed:
        record = i.record
        paras += [
            ("pagebreak", ""),
            ("subheading", pdf.plain(f"{record.plan_title}: {_d(i.done_on)}")),
        ]
        bits = [f"Result: **{i.get_rating_display()}**", f"Reason: {i.get_reason_display()}"]
        if record.round_due and record.reason != Reason.STORM:
            bits.append(f"for the round due {_d(record.round_due)}")
        if record.storm_on:
            bits.append(f"rain on {_d(record.storm_on)}")
        if record.rain_hundredths:
            bits.append(f"{svc.inches(record.rain_hundredths)} in")
        if record.weather:
            bits.append(pdf.plain(f"weather: {record.weather}"))
        paras.append(("normal", " · ".join(bits)))
        if record.places:
            paras.append(("small", pdf.plain("Places: " + ", ".join(record.places))))
        # From the filed record alone: a later change to the plan (its kind,
        # checklist or dates) never rewrites what was filed (Aikido PR 236).
        if record.checklist and any(a.get("result") for a in record.answers.values()):
            paras.append(("rowhead", pdf.grid(["Item", "Result"], _ITEMS)))
            for item in record.checklist:
                answer = record.answers.get(item["key"], {})
                result = dict(Result.choices).get(answer.get("result", ""), "")
                text = item["text"] + (f": {answer['note']}" if answer.get("note") else "")
                paras += [
                    ("row", r)
                    for r in pdf.grid_rows([pdf.plain(text), result], _ITEMS, max_lines=_WHOLE)
                ]
        if record.summary:
            paras += [("gap", ""), *pdf.paragraphs(pdf.plain(record.summary))]
        for note in i.notes.all():
            paras.append(
                ("note", pdf.plain(f"Note added {_d(timezone.localdate(note.at))}: {note.text}"))
            )
    text = pdf.render(paras, title="Inspection and maintenance records", margin=54)
    photo_pages = _photo_pages(findings) if with_photos else []
    record_event(
        "inspection.records_made",
        actor=actor,
        request=request,
        metadata={
            "plans": len(plans),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "inspections": len(filed),
            "costs": bool(with_costs),
        },
    )
    if not photo_pages:
        return text
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in PdfReader(io.BytesIO(text)).pages:
        writer.add_page(page)
    for data in photo_pages:
        for page in PdfReader(io.BytesIO(data)).pages:
            writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _photo_pages(findings) -> list[bytes]:
    """One letter-size page per photo of a problem, with its caption."""
    from PIL import Image, ImageDraw, ImageFont

    from operations.inspection_models import InspectionPhoto

    pages = []
    for f in findings:
        photos = InspectionPhoto.objects.filter(
            inspection_id=f.inspection_id, item_key=f.item_key, removed=False
        )
        for photo in photos:
            if len(pages) >= MAX_PHOTO_PAGES:
                return pages
            att = svc.photo_file(photo)
            if att is None:
                continue
            from documents.attachments import current_scan
            from documents.services import scan_allows_download

            if not scan_allows_download(current_scan(att)):
                continue
            try:
                with att.file.open("rb") as fh, Image.open(fh) as img:
                    img = img.convert("RGB")
                    img.thumbnail((1530, 1500))
                    page = Image.new("RGB", (1700, 2200), "white")
                    page.paste(img, ((1700 - img.width) // 2, 260))
                    draw = ImageDraw.Draw(page)
                    font = ImageFont.load_default(size=34)
                    small = ImageFont.load_default(size=28)
                    when = timezone.localtime(photo.added_at)
                    draw.text((85, 110), _caption(f.item_text), fill="black", font=font)
                    draw.text(
                        (85, 170),
                        f"Found {_d(f.inspection.done_on)} · photo taken {when:%b} {when.day}, "
                        f"{when.year} {when:%I:%M %p}",
                        fill=(80, 80, 80),
                        font=small,
                    )
                    if photo.caption:
                        draw.text(
                            (85, 260 + img.height + 30),
                            _caption(photo.caption),
                            fill="black",
                            font=small,
                        )
                    out = io.BytesIO()
                    page.save(out, "PDF", resolution=200)
                    pages.append(out.getvalue())
            except (OSError, ValueError):
                continue
    return pages


def _caption(text: str) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= 80 else text[:79] + "…"
