#!/usr/bin/env python3
"""The illustrated guides' pictures and word check (owner 2026-12-12: pictures refreshed once a
week, picking up every change since; the words are checked every release; community/guides.py).

    python3 regression/run.py guide-pictures            # retake every picture, save, check words
    python3 regression/run.py guide-pictures --check    # take and check only; save nothing

A fresh demo community (fictional data) and the walkthrough's personas, then
regression/guide_shots.js takes every picture in regression/guide_shots.yaml. Saving writes
only pictures that changed visibly (more than ``CHANGED`` of their pixels, or a new size) to
community/guide_files/pictures/<guide>/<name>.png, 256 colors, no metadata, and stamps
manifest.json with this VERSION: ``community/tests/test_guides.py`` fails a release whose
pictures were not retaken. The word check: every ``[[label]]`` of a guide's task must still
be on one of that task's pictured pages (else its chapter's, else the guide's), so a renamed
button or heading is flagged with the task that names it.

The walkthrough stage runs the same capture in check mode on its own demo site
(``walk_checks``), one check per picture and per task.
"""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 - fixed node command
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SPEC = HERE / "guide_shots.yaml"
PICTURES = ROOT / "community" / "guide_files" / "pictures"
MANIFEST = PICTURES / "manifest.json"
# A picture is replaced only when more than this share of its pixels changed (a date or a
# count moving is not a new picture; keeps the repository from growing with every refresh).
CHANGED = 0.004


def spec() -> list[dict]:
    data = yaml.safe_load(SPEC.read_text(encoding="utf-8"))
    return data["pictures"]


def guides():
    """community.guides without a database (parsing only)."""
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "regression.page_settings")
    # Parsing only: run.py's own process has no database (the nightly walk sets none;
    # 0.100.0 review BUG-001). Nothing connects to this address.
    os.environ.setdefault("DATABASE_URL", "postgres://x:x@127.0.0.1:1/none")
    import django

    django.setup()
    from community import guides as mod

    return mod


def capture(base: str, sessions: Path, out_dir: Path, result: Path, *, env=None) -> dict:
    spec_json = out_dir.parent / "guide-spec.json"
    out_dir.mkdir(parents=True, exist_ok=True)
    spec_json.write_text(json.dumps({"pictures": spec()}), encoding="utf-8")
    result.unlink(missing_ok=True)
    subprocess.run(  # nosec B603 B607
        [
            "node",
            str(HERE / "guide_shots.js"),
            base,
            str(sessions),
            str(spec_json),
            str(out_dir),
            str(result),
        ],
        cwd=ROOT,
        env={**os.environ, **(env or {})},
        check=False,
    )
    if not result.exists():
        return {}
    return json.loads(result.read_text(encoding="utf-8")).get("pictures", {})


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


def word_checks(found: dict) -> list[tuple[str, str, str]]:
    """(check, status, detail) for every guide task with [[labels]]."""
    mod = guides()
    checks = []
    for guide in mod.all_guides():
        every = [found.get(p, {}) for p in guide.pictures]
        for chapter in guide.chapters:
            in_chapter = [found.get(p, {}) for t in chapter.tasks for p in t.pictures]
            for task in chapter.tasks:
                if not task.labels:
                    continue
                own = [found.get(p, {}) for p in task.pictures]
                pages = next(
                    (ps for ps in (own, in_chapter, every) if any(x.get("ok") for x in ps)), []
                )
                text = " | ".join(
                    _norm(" | ".join(x.get("items", []))) + " | " + _norm(x.get("text", ""))
                    for x in pages
                    if x.get("ok")
                )
                missing = [label for label in task.labels if _norm(label) not in text]
                if missing and not task.pictures:
                    # A task with no picture of its own speaks of the role's pages in general
                    # ("pages also show Switch to Homeowner Mode when you open board work"):
                    # any page this guide pictures may show it (0.101.0 walk: whether the
                    # chapter's dashboard showed the switch depended on the demo's data).
                    every_text = " | ".join(
                        _norm(" | ".join(x.get("items", []))) + " | " + _norm(x.get("text", ""))
                        for x in every
                        if x.get("ok")
                    )
                    missing = [label for label in missing if _norm(label) not in every_text]
                name = f"guide {guide.slug}: {chapter.title}{' / ' + task.title if task.title else ''} matches the portal"
                if not pages:
                    checks.append((name, "warn", "no picture of this part was taken"))
                elif missing:
                    checks.append(
                        (
                            name,
                            "fail",
                            "not on the pictured pages now: "
                            + ", ".join(f'"{m}"' for m in missing),
                        )
                    )
                else:
                    checks.append((name, "pass", ""))
    return checks


def picture_checks(found: dict) -> list[tuple[str, str, str]]:
    out = []
    for shot in spec():
        rec = found.get(shot["name"], {})
        status = "pass" if rec.get("ok") else "fail"
        out.append((f"guide picture {shot['name']} taken", status, rec.get("error", "not taken")))
    return out


def _changed(old: Path, new: Path) -> bool:
    from PIL import Image, ImageChops

    if not old.exists():
        return True
    with Image.open(old) as a, Image.open(new) as b:
        if a.size != b.size:
            return True
        diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L")
        moved = sum(diff.point(lambda v: 255 if v > 24 else 0).histogram()[255:])
        return moved > CHANGED * a.size[0] * a.size[1]


def _write(src: Path, dest: Path) -> tuple[int, int]:
    from PIL import Image

    dest.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as img:
        small = img.convert("RGB").quantize(colors=256, method=Image.Quantize.MEDIANCUT)
        small.save(dest, format="PNG", optimize=True)  # no text chunks: no metadata
        return img.size


def save(found: dict, version: str) -> dict:
    """Write changed pictures, drop retired ones, stamp the manifest with ``version``."""
    from PIL import Image

    by_name = {s["name"]: s for s in spec()}
    pictures, written = {}, []
    for name, shot in by_name.items():
        rec = found.get(name, {})
        dest = PICTURES / shot["guide"] / f"{name}.png"
        if rec.get("ok"):
            src = Path(rec["file"])
            if _changed(dest, src):
                _write(src, dest)
                written.append(name)
        if dest.exists():
            with Image.open(dest) as img:
                w, h = img.size
            pictures[name] = {"guide": shot["guide"], "width": w, "height": h}
    keep = {PICTURES / s["guide"] / f"{n}.png" for n, s in by_name.items()}
    for old in PICTURES.glob("*/*.png"):
        if old not in keep:
            old.unlink()
    data = {
        "release": version,
        "taken": datetime.now(UTC).strftime("%Y-%m-%d"),
        "note": "Fictional demo community. Retaken weekly (the first release more than 7 days after 'taken'): python3 regression/run.py guide-pictures",
        "pictures": dict(sorted(pictures.items())),
    }
    MANIFEST.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    return {"written": written, "kept": len(pictures)}


def attach_files(found: dict, out_dir: Path) -> dict:
    for name, rec in found.items():
        rec["file"] = str(out_dir / f"{name}.png")
    return found
