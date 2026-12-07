#!/usr/bin/env python3
"""A full check before a release when one is due (D91, amended 2026-11-28).

A full check is the regression and the walkthrough together, logged in both
regression/RUNS.md and regression/WALKTHROUGHS.md (`/full-check`, then
`python3 regression/run.py log --full-check`): the newest RUNS.md row whose
Audit says "full check" and whose commit also has a WALKTHROUGHS.md row.

A release (VERSION without its v<VERSION> tag) needs a new full check when any
of these is true, otherwise not:

1. Weekly: the newest full check is more than ``max_age_days`` (14) older than
   the release date (the CHANGELOG.md section date of VERSION, else today).
2. Every N releases: ``every_releases`` or more releases (CHANGELOG.md
   sections, patches included, the one being released counted) since the
   version on the newest full check. 0 switches the rule off (the owner,
   2026-12-01: a full check weekly, not every N releases).
3. Material security or accounting change: since the last release tag, a file
   matching ``full_check.material_paths`` in regression/profile.yaml changed
   and matches none of ``full_check.not_material`` (templates, static, docs,
   tests, regression). Since 2026-12-01 (owner) this needs a *security review*
   on the version being released, not a whole full check: the three security
   reviewers (bugs, claims, exposure) on the release's changes, logged with
   ``run.py log --security-review`` (a RUNS.md row whose Audit says
   "security review"); a full check on that version also counts. Needs the
   git history; skipped, and said so, in a shallow clone.
4. Major release: X.0.0 (X >= 1) always needs a full check on that version.

A dependency-only maintenance release (``--maintenance``, standard 1.4.0,
STANDARD.md 3.7) is exempt from 1 and 2; 3 and 4 still apply.

    python3 regression/release_logs.py [--maintenance]   # prints the problems; exit 1 if any
    python3 regression/run.py full-check-due [--maintenance]   # the standard's form: exit 0 if due, 3 if not

Run by `python3 regression/run.py check` (ci stage, CI-014) and by
regression/tests/test_release_logs.py. Standard library only.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess  # nosec B404 - read-only git commands on this checkout
import sys
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

# The standard tables' headers (regression/standard.py, vendored: not imported
# here so this file needs no PyYAML). Date, commit and version are the first
# three columns in both; Audit is the fourth in RUNS.md.
RUNS_HEADER = (
    "| Date (UTC) | Commit | Version | Audit | Pass | Fail | Skip | Manual due "
    "| Failing IDs | Findings | Report |"
)
WALKS_HEADER = (
    "| Date (UTC) | Commit | Version | Roles | Pages | UX checks failing | Findings | Report |"
)
HOW = "run /full-check and `python3 regression/run.py log --full-check`."
HOW_REVIEW = (
    "run `python3 regression/run.py brief`, the three security reviewers (bugs, claims, "
    "exposure) on its briefs, then `python3 regression/run.py log --security-review`."
)
_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)")
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")

Version = tuple[int, int, int]


@dataclass
class Settings:
    max_age_days: int = 14
    every_releases: int = 5
    material_paths: tuple[str, ...] = ()
    not_material: tuple[str, ...] = ()


@dataclass
class Entry:
    date: dt.date
    commit: str
    version: Version


def parse(version: str) -> Version | None:
    match = _SEMVER.match((version or "").strip().strip("`"))
    return tuple(int(n) for n in match.groups()) if match else None  # type: ignore[return-value]


def show(version: Version) -> str:
    return ".".join(map(str, version))


def rows(text: str, header: str) -> list[list[str]]:
    """The cells of the standard table's rows, newest (first) first."""
    lines = text.splitlines()
    try:
        start = lines.index(header) + 2
    except ValueError:
        return []
    out = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        out.append([c.strip() for c in line.strip().strip("|").split("|")])
    return out


def newest_full_check(runs_md: str, walks_md: str) -> Entry | None:
    """The newest RUNS.md full-check row whose commit is also in WALKTHROUGHS.md."""
    walked = {r[1].strip("`") for r in rows(walks_md, WALKS_HEADER) if len(r) > 1}
    for cells in rows(runs_md, RUNS_HEADER):
        if len(cells) < 4 or "full check" not in cells[3]:
            continue
        commit, version, date = cells[1].strip("`"), parse(cells[2]), _DATE.match(cells[0])
        if commit in walked and version and date:
            return Entry(dt.date.fromisoformat(date.group(1)), commit, version)
    return None


def security_reviewed(runs_md: str, version: Version) -> bool:
    """A RUNS.md row on exactly ``version`` whose Audit names a security review or
    a full check (rule 3 since 2026-12-01)."""
    for cells in rows(runs_md, RUNS_HEADER):
        reviewed = (
            "security review" in cells[3] or "full check" in cells[3] if len(cells) >= 4 else False
        )
        if reviewed and parse(cells[2]) == version:
            return True
    return False


def changelog(text: str) -> dict[Version, dt.date | None]:
    """Each released version in CHANGELOG.md and its section date, if any."""
    found: dict[Version, dt.date | None] = {}
    for match in re.finditer(r"^## \[?(\d+\.\d+\.\d+)\]?(.*)$", text, re.M):
        version, date = parse(match.group(1)), _DATE.search(match.group(2))
        if version:
            found[version] = dt.date.fromisoformat(date.group(1)) if date else None
    return found


# --- material paths -------------------------------------------------------


def glob_regex(pattern: str) -> re.Pattern[str]:
    """``**/`` any directories (or none), ``**`` anything, ``*`` and ``?`` within one name."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(f"^{out}$")


def material(files: list[str], settings: Settings) -> list[str]:
    keep = [glob_regex(p) for p in settings.material_paths]
    drop = [glob_regex(p) for p in settings.not_material]
    return [f for f in files if any(p.match(f) for p in keep) and not any(p.match(f) for p in drop)]


def load_settings(profile_yaml: str) -> Settings:
    """``full_check:`` from regression/profile.yaml: integers and lists of strings
    only, read without PyYAML (the test compares it with yaml.safe_load)."""
    block: dict[str, object] = {}
    inside, key = False, None
    for raw in profile_yaml.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line:
            continue
        if not line.startswith(" "):
            inside = line == "full_check:"
            continue
        if not inside:
            continue
        stripped = line.strip()
        if stripped.startswith("- ") and key:
            block.setdefault(key, [])
            block[key].append(stripped[2:].strip().strip("'\""))  # type: ignore[union-attr]
            continue
        name, _, value = stripped.partition(":")
        key, value = name.strip(), value.strip()
        if value:
            block[key] = int(value) if value.isdigit() else value.strip("'\"")
    return Settings(
        max_age_days=int(block.get("max_age_days", 14)),  # type: ignore[arg-type]
        every_releases=int(block.get("every_releases", 5)),  # type: ignore[arg-type]
        material_paths=tuple(block.get("material_paths", ()) or ()),  # type: ignore[arg-type]
        not_material=tuple(block.get("not_material", ()) or ()),  # type: ignore[arg-type]
    )


# --- the rule ---------------------------------------------------------------


def problems(
    version: str,
    runs_md: str,
    walks_md: str,
    changelog_md: str,
    settings: Settings | None = None,
    changed: list[str] | None = None,
    today: dt.date | None = None,
    maintenance: bool = False,
) -> list[str]:
    """Why the release of ``version`` needs a full check first (empty: none due).

    ``changed`` is the list of files changed in this release, since the last
    release tag (``git diff --name-only <tag>..HEAD``), or None when it cannot be told.
    """
    settings = settings or Settings()
    current = parse(version)
    if current is None:
        return [f"VERSION {version!r} is not MAJOR.MINOR.PATCH"]
    released = changelog(changelog_md)
    entry = newest_full_check(runs_md, walks_md)
    major = current[0] >= 1 and current[1:] == (0, 0)
    if entry is None:
        if maintenance:
            # Exempt from the weekly and every-N rules; 3 has no full check to compare with.
            return (
                [
                    f"A full check is due (major release): {version} needs a full check on "
                    f"{version} itself — {HOW}"
                ]
                if major
                else []
            )
        if not released or set(released) <= {current}:
            return []  # the first release: nothing to check against yet
        return [
            "A full check is due: none is logged in both regression/RUNS.md and "
            f"regression/WALKTHROUGHS.md — {HOW}"
        ]
    last = show(entry.version)
    out = []
    # 4. A major release: a full check on exactly this version.
    if major and entry.version != current:
        out.append(
            f"A full check is due (major release): {version} needs a full check on "
            f"{version} itself; the last one was on {last} — {HOW}"
        )
    # 1. Weekly.
    release_date = released.get(current) or today or dt.date.today()
    age = (release_date - entry.date).days
    if age > settings.max_age_days and not maintenance:
        out.append(
            f"A full check is due (weekly): the last one ({last}, {entry.date}) is {age} "
            f"days older than this release ({release_date}) — {HOW}"
        )
    # 2. Every N releases, patches included; the one being released counts.
    since = sorted(v for v in set(released) | {current} if entry.version < v <= current)
    if settings.every_releases and len(since) >= settings.every_releases and not maintenance:
        out.append(
            f"A full check is due (every {settings.every_releases} releases): "
            f"{len(since)} releases since the last one ({last}) — {HOW}"
        )
    # 3. A material security or accounting change in this release (files changed
    #    since the last release tag): it needs a full check on this version itself.
    #    Fixes made after that full check (often its own findings) are covered by it.
    if changed is not None and entry.version != current and not security_reviewed(runs_md, current):
        hits = material(changed, settings)
        if hits:
            shown = ", ".join(hits[:5]) + (f" and {len(hits) - 5} more" if len(hits) > 5 else "")
            out.append(
                f"A security review is due (security or accounting change): {shown} changed "
                f"in this release, and no security review or full check is logged on {version} "
                f"— {HOW_REVIEW}"
            )
    return out


# --- the checkout -------------------------------------------------------------


def git(root: Path, *args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(  # nosec B603 B607 - fixed git arguments
            ["git", *args], cwd=root, capture_output=True, text=True, check=False
        )
    except OSError:
        return 1, ""
    return proc.returncode, proc.stdout.strip()


def is_release(root: Path, version: str) -> bool:
    """VERSION differs from the last tag: it has no v<VERSION> tag. Without any
    tags (a fresh or shallow clone) every checkout counts as a release."""
    code, tags = git(root, "tag", "--list", "v*")
    if code != 0 or not tags:
        return True
    return f"v{version}" not in tags.split()


def changed_since(root: Path, commit: str) -> list[str] | None:
    code, out = git(root, "diff", "--name-only", f"{commit}..HEAD")
    return out.splitlines() if code == 0 else None


# What a full check writes after it ran (run.py log, run.py manual): a commit that changes
# only these leaves the code the full check tested as it was (the weekly scheduled full
# check, .github/workflows/full-check.yml, skips then).
RUN_RECORDS = (
    "regression/RUNS.md",
    "regression/WALKTHROUGHS.md",
    "regression/SIMULATIONS.md",
    "regression/published.yaml",
    "regression/manual-log.yaml",
)


def full_check_covers_head(root: Path = ROOT) -> tuple[bool, str]:
    """(covered, why): whether the newest logged full check already tested what HEAD
    holds. Covered when its commit is HEAD, or when everything that differs between
    its commit and HEAD is a run record (RUN_RECORDS). The comparison is by content,
    so a full check on a pull request's commit covers the squash-merged main. Not
    covered (run it) when no full check is logged or its commit is not in this clone."""

    def read(rel: str) -> str:
        path = root / rel
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    entry = newest_full_check(read("regression/RUNS.md"), read("regression/WALKTHROUGHS.md"))
    if entry is None:
        return False, "no full check is logged in regression/RUNS.md"
    changed = changed_since(root, entry.commit)
    if changed is None:
        return False, f"the newest full check's commit {entry.commit} is not in this clone"
    code = [path for path in changed if path not in RUN_RECORDS]
    if code:
        return False, (
            f"{len(code)} file(s) changed since the full check on {entry.commit} "
            f"({entry.date.isoformat()})"
        )
    return True, (
        f"nothing but run records changed since the full check on {entry.commit} "
        f"({entry.date.isoformat()})"
    )


def check(root: Path = ROOT, today: dt.date | None = None) -> list[str]:
    return report(root, today)[0]


def full_check_due(argv: list[str], root: Path = ROOT) -> int:
    """`run.py full-check-due [--maintenance]` (standard 1.4.0): the same answer as the
    regression kit's command, from this project's rule. Exit 0 and the reasons when a
    full check is required before this release, 3 when not."""
    maintenance = "--maintenance" in argv
    found, notes = report(root, maintenance=maintenance)
    for line in notes:
        print(line)
    if found:
        print("full check required before this release: " + "; ".join(found))
        return 0
    print("no full check required before this release")
    return 3


def waived(text: str, version: str) -> str | None:
    """The owner's reason when regression/waivers.yaml waives the security or accounting
    change rule (rule 3) for ``version``; None otherwise. Each entry needs version,
    rule: material, approved_by: owner and a reason."""
    import yaml

    for entry in yaml.safe_load(text or "") or []:
        if (
            isinstance(entry, dict)
            and str(entry.get("version")) == version
            and entry.get("rule") == "material"
            and entry.get("approved_by") == "owner"
            and str(entry.get("reason") or "").strip()
        ):
            return str(entry["reason"]).strip()
    return None


def report(
    root: Path = ROOT, today: dt.date | None = None, maintenance: bool = False
) -> tuple[list[str], list[str]]:
    """(problems, notes) for the checkout under ``root``."""

    def read(rel: str) -> str:
        path = root / rel
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    version = read("VERSION").strip()
    if parse(version) and not is_release(root, version):
        return [], [f"{version} is already tagged: not a release, nothing to check"]
    runs_md, walks_md = read("regression/RUNS.md"), read("regression/WALKTHROUGHS.md")
    notes, changed = [], None
    code, tag = git(root, "describe", "--tags", "--abbrev=0", "--match", "v*", "HEAD")
    if code == 0 and tag:
        changed = changed_since(root, tag)
        if changed is None:
            notes.append(
                f"could not compare with {tag}: the security or accounting change rule "
                "was not checked"
            )
    else:
        notes.append(
            "no release tag in this clone: the security or accounting change rule was not checked"
        )
    # An owner's waiver of the security or accounting change rule for one release
    # (regression/waivers.yaml). The weekly, every-N and major rules still apply.
    waiver = waived(read("regression/waivers.yaml"), version)
    if waiver is not None and changed is not None:
        changed = None
        notes.append(
            f"the security or accounting change rule is waived by the owner for {version}: {waiver}"
        )
    found = problems(
        version,
        runs_md,
        walks_md,
        read("CHANGELOG.md"),
        load_settings(read("regression/profile.yaml")),
        changed,
        today,
        maintenance,
    )
    return found, notes


def main() -> int:
    found, notes = report(maintenance="--maintenance" in sys.argv[1:])
    for line in notes + found:
        print(line)
    if not found:
        print("no full check due for this release")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
