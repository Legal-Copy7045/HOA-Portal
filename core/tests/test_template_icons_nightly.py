"""Nightly walk 2026-12-19 fixes: every icon a template names is in the sprite, and the
Community guide's Cancel links are full-size buttons (tap targets at least 40x40 px on phones)."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPRITE = (ROOT / "static/img/icons.svg").read_text()
ICON_TAG = re.compile(r"""\{%\s*icon\s+["']([\w-]+)["']""")


def test_every_icon_a_template_names_is_in_the_sprite():
    missing = []
    for path in (ROOT / "templates").rglob("*.html"):
        for name in ICON_TAG.findall(path.read_text()):
            if f'<symbol id="{name}"' not in SPRITE:
                missing.append((str(path.relative_to(ROOT)), name))
    assert not missing, missing


def test_community_guide_cancel_links_are_buttons():
    folder = ROOT / "templates/community/community_guide"
    found = 0
    for path in folder.glob("*.html"):
        for link in re.findall(r"<a\b[^>]*>Cancel</a>", path.read_text()):
            found += 1
            assert 'class="btn secondary"' in link, (path.name, link)
    assert found >= 3
