"""Draw each helper's everyday picture (D-HELPERS) as a PNG for the texting
number's contact card (D-TEXT-CHOICES), into static/img/helpers/.

Phones show no SVG on a contact, so the same drawings the portal uses
(community/helper_art.json, templates/community/assistant/acorn_everyday.html)
are drawn once by Chromium on a clear background; comms.text_info puts the
person's color behind them. Placed for a round picture: every phone crops one.
Run: python3 scripts/make_helper_pictures.py (needs node with Playwright), then
commit the files. sources.json keeps what each was drawn from, and
comms/tests/test_text_helper_picture.py fails when a drawing changed since."""

from __future__ import annotations

import json
import re
import subprocess  # nosec B404
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from comms.helper_pictures import OUT, SIZE, source, source_hash  # noqa: E402
from community.helpers import HELPERS  # noqa: E402

SHOOT = """
const { chromium } = require('playwright');
(async () => {
  const jobs = JSON.parse(require('fs').readFileSync(process.argv[1], 'utf8'));
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: jobs.size, height: jobs.size } });
  for (const [path, html] of jobs.pages) {
    await page.setContent(html);
    await page.screenshot({ path, omitBackground: true });
  }
  await browser.close();
})();
"""


def _defs() -> str:
    text = (ROOT / "templates/community/assistant/acorn_defs.html").read_text("utf-8")
    own = re.sub(r"\{%.*?%\}", "", text[text.index("<defs>") + 6 : text.rindex("</defs>")])
    art = json.loads((ROOT / "community/helper_art.json").read_text("utf-8"))
    return own + art["defs"]


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    defs, pages = _defs(), []
    for key in HELPERS:
        svg = (
            f'<style>body{{margin:0}}</style><svg viewBox="0 0 64 64" width="{SIZE}" '
            f'height="{SIZE}" style="display:block"><defs>{defs}</defs>{source(key)}</svg>'
        )
        pages.append([str(OUT / f"{key}.png"), svg])
    with tempfile.TemporaryDirectory() as tmp:
        jobs = Path(tmp) / "jobs.json"
        jobs.write_text(json.dumps({"size": SIZE, "pages": pages}), "utf-8")
        subprocess.run(["node", "-e", SHOOT, str(jobs)], check=True)  # noqa: S603, S607  # nosec B603 B607
    sources = {key: source_hash(key) for key in HELPERS}
    (OUT / "sources.json").write_text(json.dumps(sources, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    main()
