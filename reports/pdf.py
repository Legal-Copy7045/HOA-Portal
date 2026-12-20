"""A report as a PDF (D122): the same rows as the CSV, laid out with a summary,
grouped and subtotalled tables and totals, through ``core.report_pdf``."""

from __future__ import annotations

import datetime
from collections import defaultdict

from core.report_pdf import Col, ReportDoc, Row, cell_text
from reports.registry import AS_OF, FISCAL_YEAR, RANGE, cents, money


def params_line(rep, params) -> str:
    if rep.params == RANGE:
        return f"Period: {cell_text(params['start'])} to {cell_text(params['end'])}"
    if rep.params == AS_OF:
        return f"As of {cell_text(params['as_of'])}"
    if rep.params == FISCAL_YEAR:
        return f"Fiscal year {params['fiscal_year']}"
    return ""


def summary_items(rep, head, rows, params):
    if rep.pdf.summary is None:
        return [("Rows", str(len(rows)))]
    return rep.pdf.summary(head, rows, params)


def _total_cells(spec, keep, rows, label):
    cells = []
    for pos, i in enumerate(keep):
        if pos == 0:
            cells.append(label)
        elif i in spec.sum_money:
            cells.append(money(sum(cents(r[i]) for r in rows)))
        elif i in spec.sum_counts:
            cells.append(str(sum(int(r[i] or 0) for r in rows)))
        else:
            cells.append("")
    return cells


def _group_key(spec, row):
    value = row[spec.group]
    if spec.group_month and isinstance(value, datetime.date):
        return f"{value:%B %Y}"
    return cell_text(value) or "(none)"


def build(rep, head, rows, params, *, generated_by, generated_on, org) -> bytes:
    spec = rep.pdf
    dropped = set(spec.drop)
    if spec.drop_group_column and spec.group is not None:
        dropped.add(spec.group)
    keep = [i for i in range(len(head)) if i not in dropped]
    right = set(spec.money) | set(spec.counts)
    columns = [Col(head[i], right=i in right) for i in keep]

    doc = ReportDoc(
        title=rep.title,
        org=org,
        description=rep.description,
        params_line=params_line(rep, params),
        generated_on=generated_on,
        generated_by=generated_by,
        landscape=spec.landscape,
    )
    doc.summary(summary_items(rep, head, rows, params))

    def cells_of(row):
        return [cell_text(row[i]) for i in keep]

    sums = bool(spec.sum_money or spec.sum_counts)
    out: list[Row] = []
    if spec.group is None:
        out = [Row(cells_of(r)) for r in rows]
    else:
        ordered = rows
        if spec.group_month:
            ordered = sorted(rows, key=lambda r: r[spec.group] or datetime.date.min)
        groups = defaultdict(list)
        for r in ordered:
            groups[_group_key(spec, r)].append(r)
        for key, members in groups.items():
            heading = f"{key} ({len(members)})" if spec.subtotals else key
            out.append(Row([heading], "group"))
            out += [Row(cells_of(r)) for r in members]
            if sums and spec.subtotals:
                out.append(Row(_total_cells(spec, keep, members, "Subtotal"), "subtotal"))
    if sums and rows:
        out.append(Row(_total_cells(spec, keep, rows, "Total"), "total"))
    doc.table(columns, out)
    if spec.financial:
        doc.signature()
    return doc.render()
