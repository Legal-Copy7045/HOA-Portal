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
_FIXES = [(10, "<"), (pdf.FLEX, "<"), (30, "<")]
_ITEMS = [(pdf.FLEX, "<"), (9, "<")]
_MONEY = [(10, "<"), (pdf.FLEX, "<"), (pdf.MONEY_W, ">")]
MAX_PHOTO_PAGES = 60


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
    cites = sorted({p.citation for p in plans if p.citation})
    if cites:
        paras.append(("small", pdf.plain("Required by: " + "; ".join(cites))))
    for plan in plans:
        places = ", ".join(p.name for p in plan.places.order_by("name"))
        paras += [("gap", ""), ("subheading", pdf.plain(plan.title))]
        line = svc.schedule_words(plan)
        if svc.rain_words(plan):
            line += f", and {svc.rain_words(plan)} (within {plan.rain_days} days)"
        paras.append(
            ("small", pdf.plain(f"When: {line}." + (f" Where: {places}." if places else "")))
        )
        paras.append(("rowhead", pdf.grid(["Due", "Done", "Result", "Findings"], _ROUNDS)))
        by_round = {
            i.round_due: i for i in filed if i.plan_id == plan.pk and i.reason != Reason.STORM
        }
        rows = 0
        for when in svc.due_dates(plan, start, end):
            i = by_round.pop(when, None)
            if i is None:
                late = when < timezone.localdate()
                cells = [_d(when), "", "Not done" if late else "Not due yet", ""]
            else:
                cells = [_d(when), _d(i.done_on), i.get_rating_display(), str(i.findings.count())]
            paras += [("row", r) for r in pdf.grid_rows(cells, _ROUNDS)]
            rows += 1
        for i in [x for x in filed if x.plan_id == plan.pk and x.reason == Reason.STORM]:
            rain = f" ({svc.inches(i.rain_hundredths)} in)" if i.rain_hundredths else ""
            cells = [
                f"Storm {_d(i.storm_on)}"[:12],
                _d(i.done_on),
                f"{i.get_rating_display()}, due {_d(i.round_due)}{rain}",
                str(i.findings.count()),
            ]
            paras += [("row", r) for r in pdf.grid_rows(cells, _ROUNDS)]
            rows += 1
        # A filed round the plan's schedule no longer lists (its dates were
        # changed since) still shows, under the round it answered when filed.
        for i in [*by_round.values()]:
            due = i.record.round_due if i.record.round_due else None
            label = _d(due)[:12] if due else "Extra"
            cells = [label, _d(i.done_on), i.get_rating_display(), str(i.findings.count())]
            paras += [("row", r) for r in pdf.grid_rows(cells, _ROUNDS)]
            rows += 1
        if not rows:
            paras.append(("row", "Nothing due or done in this period."))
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
                action = f"Closed {_d(timezone.localdate(f.resolved_at))}: {f.resolution}"
            elif f.work_order_id:
                action = f"Work order WO-{f.work_order_id} open"
            else:
                action = "Open" + (f", follow up {_d(f.follow_up_on)}" if f.follow_up_on else "")
            text = f"{f.item_text}: {f.note}" if f.note else f.item_text
            cells = [_d(f.inspection.done_on)[:10], pdf.plain(text), pdf.plain(action)]
            paras += [("row", r) for r in pdf.grid_rows(cells, _FIXES, max_lines=6)]
    else:
        paras.append(("row", "None found in this period."))
    if with_costs:
        spent = svc.costs(plans=plans)
        paras += [("gap", ""), ("subheading", "Costs (approved invoices)")]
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
                    for r in pdf.grid_rows([pdf.plain(text), result], _ITEMS, max_lines=6)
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
