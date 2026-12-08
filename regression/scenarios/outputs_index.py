"""``<PERSONA_OUTPUTS>/index.html``: the saved emails and PDFs of a persona-suite
run (``outputs.py``), one table grouped by area and function, then persona,
then scenario, linking each email (its HTML, else its text) and each PDF,
with counts.

    PERSONA_OUTPUTS=regression/out/persona-outputs pytest -n 3 regression/scenarios
    python3 -m regression.scenarios.outputs_index regression/out/persona-outputs
"""

from __future__ import annotations

import html
import json
import sys
from collections import defaultdict
from pathlib import Path

from regression.scenarios import outputs


def load(folder: Path) -> list[dict]:
    rows = []
    for meta_file in sorted(folder.glob("*/meta.json")):
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta["folder"] = meta_file.parent.name
        rows.append(meta)
    return rows


def _links(row: dict) -> str:
    parts = []
    for f in row.get("files", []):
        base = f"{html.escape(row['folder'])}/"
        if f["kind"] == "email":
            target = f.get("html") or f["text"]
            label = html.escape(f["subject"] or "(no subject)")
            to = html.escape(", ".join(f.get("to", [])))
            extra = "".join(
                f' <a href="{base}{html.escape(a)}">[{html.escape(a.split("-", 2)[-1])}]</a>'
                for a in f.get("attachments", [])
            )
            text_link = (
                f' <a href="{base}{html.escape(f["text"])}">(text)</a>' if f.get("html") else ""
            )
            parts.append(
                f'<li>Email: <a href="{base}{html.escape(target)}">{label}</a>{text_link}'
                f' <span class="to">to {to}</span>{extra}</li>'
            )
        else:
            parts.append(
                f'<li>PDF: <a href="{base}{html.escape(f["file"])}">{html.escape(f["url"])}</a></li>'
            )
    return "<ul>" + "".join(parts) + "</ul>"


def render(rows: list[dict]) -> str:
    tree: dict = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for r in rows:
        group = f"{r.get('area') or 'Other'} / {r.get('function') or 'unmapped'}"
        tree[group][r.get("persona") or "all"][r["test"]].append(r)
    total = {k: sum(r["counts"][k] for r in rows) for k in ("emails", "attachments", "pdfs")}
    out = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width, initial-scale=1'>",
        "<title>Persona outputs</title><style>",
        "body{font:15px/1.5 system-ui,sans-serif;margin:1rem;max-width:1100px}",
        "table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ccc;",
        "padding:.3rem .5rem;vertical-align:top;text-align:left}ul{margin:0;padding-left:1.1rem}",
        ".to{color:#666;font-size:.85em}h2{margin-top:2rem}",
        "</style></head><body><h1>Persona suite outputs</h1>",
        f"<p>{len(rows)} scenarios with output: {total['emails']} emails, "
        f"{total['attachments']} attachments, {total['pdfs']} PDFs. Fictional community only.</p>",
    ]
    for group in sorted(tree):
        out.append(f"<h2>{html.escape(group)}</h2><table><thead><tr><th>Persona</th>")
        out.append(
            "<th>Scenario</th><th>Emails</th><th>PDFs</th><th>Files</th></tr></thead><tbody>"
        )
        for persona in sorted(tree[group]):
            for test in sorted(tree[group][persona]):
                for r in tree[group][persona][test]:
                    c = r["counts"]
                    out.append(
                        f"<tr><td>{html.escape(persona)}</td><td>{html.escape(test)}</td>"
                        f"<td>{c['emails']}</td><td>{c['pdfs']}</td><td>{_links(r)}</td></tr>"
                    )
        out.append("</tbody></table>")
    out.append("</body></html>")
    return "\n".join(out)


def write(folder: Path) -> Path:
    rows = load(folder)
    path = folder / "index.html"
    path.write_text(render(rows), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    folder = Path(args[0]) if args else outputs.root()
    if folder is None or not folder.is_dir():
        print(f"usage: outputs_index.py <dir> (or set {outputs.ENV})")
        return 2
    path = write(folder)
    print(f"wrote {path} ({len(load(folder))} scenarios)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
