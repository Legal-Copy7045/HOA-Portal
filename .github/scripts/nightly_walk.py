#!/usr/bin/env python3
"""The nightly walkthrough on the owner's PC (.github/workflows/nightly-walkthrough.yml, owner 2026-12-08).

    python3 .github/scripts/nightly_walk.py due          # run=true|false, name=walkthrough-<date>-<shortsha> to $GITHUB_OUTPUT
    python3 .github/scripts/nightly_walk.py mark [red|green]   # record this commit as walked, with its verdict (after the upload)
    python3 .github/scripts/nightly_walk.py skipped      # on a skipped night: red again when that walk was red
    python3 .github/scripts/nightly_walk.py artifact DIR # make DIR safe to upload; exit 1 if it is not
    python3 .github/scripts/nightly_walk.py keep         # keep the night's results (names and statuses) on this PC
    python3 .github/scripts/nightly_walk.py reference    # a pull request's walk: WALK_REFERENCE=last night's results
    python3 .github/scripts/nightly_walk.py morning      # the morning list: failing pages, new since the night before

`due`: skipped quietly (green) when this commit was already walked: a marker file per commit beside the
runner's checkouts (<runner work dir>/_hoa_nightly_walk/<repository>/<sha>), as test_database.sh keeps
its files there; GitHub's runners start empty, so a run there always walks. FORCE=true always runs.

Where it runs is decided before this script is checked out (the workflow's job "where", 0.88.0 review
E1): only main runs on the owner's PC; any other branch runs on GitHub's runner, so no branch's own files
(this script included) are read to make that choice.

`artifact`: the repository is public, so the report folder is checked before upload even though it holds
the fictional demo community only: sign-in material (session files, secrets, passkey files) is removed,
then every file must be report.html, walkthrough.json or a screenshot (JPEG or PNG) under shots/; no
links; no credential-looking line, private term (PRIVACY_DENYLIST) or server address in the text; no
image metadata (the repository's privacy guard). The private terms are read only where PRIVACY_DENYLIST is
set (main on the PC, environment "privacy", 0.88.0 review E5); elsewhere the check says they were not read.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess  # nosec B404 - fixed git commands
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))

import privacy_guard  # noqa: E402

SIGN_IN_FILES = frozenset(
    {
        "page-sessions.json",
        "walk-sessions.json",
        "walk-secrets.json",
        "passkey-user.json",
        "effort-spec.json",
        "flow-people.json",  # the flows' sign-ins (regression/flows/scene.py, D201)
    }
)
TOP_FILES = frozenset({"report.html", "walkthrough.json"})
SHOT_SUFFIXES = frozenset({".jpg", ".png"})
# A server address or a sign-in cookie in the report would mean something leaked from the run.
LEAKS = re.compile(r"127\.0\.0\.1|localhost|sessionid=|csrftoken=", re.I)
KEEP_MARKERS = 60


def marker_dir() -> Path | None:
    workspace = os.environ.get("RUNNER_WORKSPACE", "")
    if os.environ.get("RUNNER_ENVIRONMENT") != "self-hosted" or not workspace:
        return None
    repo = re.sub(r"[^A-Za-z0-9._-]", "_", os.environ.get("GITHUB_REPOSITORY", "unknown"))
    return Path(workspace).parent / "_hoa_nightly_walk" / repo


def head() -> str:
    return subprocess.run(  # nosec B603 B607
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()


def due(sha: str, force: bool = False, markers: Path | None = None) -> tuple[bool, str]:
    if force:
        return True, "run by hand with force"
    if markers is None:
        return True, "no record of earlier walks on this runner"
    if (markers / sha).is_file():
        verdict, when = read_marker(sha, markers)
        note = f" (last walk {when}: {verdict})" if verdict else ""
        return False, f"commit {sha[:7]} was already walked{note}"
    return True, f"commit {sha[:7]} has not been walked"


def read_marker(sha: str, markers: Path | None) -> tuple[str, str]:
    """(verdict, date) stored for a walked commit: ("", "") when there is none.

    A marker is the time of the walk, then "verdict=red" or "verdict=green". An older marker
    (the time only) counts as green; anything unreadable counts as red, the safe side."""
    if markers is None or not (markers / sha).is_file():
        return "", ""
    try:
        lines = (markers / sha).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return "red", ""
    if not lines or not re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", lines[0]):
        return "red", ""  # empty or cut off
    when = lines[0][:10]
    word = next(
        (ln.split("=", 1)[1].strip() for ln in lines[1:] if ln.startswith("verdict=")), "green"
    )
    return ("red" if word != "green" else "green"), when


def mark(sha: str, markers: Path | None, verdict: str = "green") -> None:
    if markers is None:
        return
    verdict = "green" if verdict == "green" else "red"  # anything but a clear green is red
    markers.mkdir(parents=True, exist_ok=True)
    # Whole or not at all: a write that fails leaves the earlier verdict.
    fresh = markers / f".{sha}.new"
    fresh.write_text(
        datetime.now(UTC).isoformat(timespec="seconds") + f"\nverdict={verdict}\n",
        encoding="utf-8",
    )
    fresh.replace(markers / sha)
    old = sorted(markers.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP_MARKERS:]
    for path in old:
        path.unlink(missing_ok=True)


def artifact_name(sha: str, when: datetime | None = None) -> str:
    when = when or datetime.now(UTC)
    return f"walkthrough-{when:%Y-%m-%d}-{sha[:7]}"


def clean(dest: Path) -> list[str]:
    """Remove sign-in material anywhere in dest; the paths removed."""
    removed = []
    for path in sorted(dest.rglob("*")):
        if path.name in SIGN_IN_FILES and (path.is_file() or path.is_symlink()):
            path.unlink()
            removed.append(path.relative_to(dest).as_posix())
    return removed


def problems(dest: Path) -> list[str]:
    """Why dest must not be uploaded (nothing: it may)."""
    if not dest.is_dir():
        return [f"{dest} does not exist"]
    found = [f"{name}: missing" for name in sorted(TOP_FILES) if not (dest / name).is_file()]
    rules = privacy_guard.denylist()
    found += [f"private term #{n} can't be read" for n in privacy_guard.broken_terms()]
    for path in sorted(dest.rglob("*")):
        rel = path.relative_to(dest).as_posix()
        if path.is_symlink():
            found.append(f"{rel}: a link")
            continue
        if path.is_dir():
            if rel != "shots" and not rel.startswith("shots/"):
                found.append(f"{rel}: an unexpected folder")
            continue
        if path.name in SIGN_IN_FILES:
            found.append(f"{rel}: sign-in material")
            continue
        data = path.read_bytes()
        if rel.startswith("shots/"):
            suffix = path.suffix.lower()
            if suffix not in SHOT_SUFFIXES:
                found.append(f"{rel}: not an expected file type")
            elif suffix == ".png" and data[:8] != b"\x89PNG\r\n\x1a\n":
                found.append(f"{rel}: not a PNG image")
            elif suffix == ".jpg" and data[:3] != b"\xff\xd8\xff":
                found.append(f"{rel}: not a JPEG image")
            elif privacy_guard.check_image(rel, data, "nightly walkthrough artifact: "):
                found.append(f"{rel}: image metadata")
            continue
        if rel not in TOP_FILES:
            found.append(f"{rel}: not an expected file")
            continue
        if b"\0" in data:
            found.append(f"{rel}: binary data in a text file")
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if privacy_guard.CREDENTIALS.search(line):
                found.append(f"{rel}:{n}: looks like a credential")
            if LEAKS.search(line):
                found.append(f"{rel}:{n}: a server address or sign-in cookie")
            for i, rule in enumerate(rules, 1):
                if rule.search(line):
                    found.append(f"{rel}:{n}: matches private term #{i}")
    return found


# D-WALK-NIGHTLY (owner 2026-12-15: "Do full walks overnight"; "then we can look at fixes each
# morning"): the night's results, kept beside the markers so a pull request's walk on this
# machine can be compared with last night's main (keep / reference), and the morning list.
RESULTS = ROOT / "regression" / "out" / "walkthrough-checks.json"
CHECK = re.compile(r"^(?P<who>[a-z_]+(?:-homeowner)? (?:desktop|phone)): (?:Homeowner Mode )?(?P<page>/\S*) (?P<words>.+)$")
MORNING_LINES = 60


def results_dir(markers: Path | None) -> Path | None:
    return None if markers is None else markers.parent / f"{markers.name}-results"


def summarize(results: list[dict], sha: str) -> dict:
    """The night's results without any detail (names and statuses only)."""
    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {
        "commit": sha[:9],
        "date": datetime.now(UTC).strftime("%Y-%m-%d %H:%M"),
        "counts": dict(sorted(counts.items())),
        "not_passing": sorted(
            ({"check": r["check"], "status": r["status"]} for r in results if r["status"] != "pass"),
            key=lambda r: r["check"],
        ),
    }


def _read_results(path: Path = RESULTS) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return [
        r for r in data.get("results", [])
        if r.get("check") and not str(r["check"]).startswith("baseline: ")
        and r.get("detail") != "not produced by this run"
    ]  # fmt: skip


def keep(sha: str, store: Path | None, path: Path = RESULTS) -> Path | None:
    """Last night's results become the reference (latest.json; the one before, previous.json)."""
    if store is None or not path.is_file():
        return None
    store.mkdir(parents=True, exist_ok=True)
    latest = store / "latest.json"
    if latest.is_file():
        latest.replace(store / "previous.json")
    latest.write_text(json.dumps(summarize(_read_results(path), sha), indent=1) + "\n", encoding="utf-8")
    return latest


def _failing(summary: dict) -> set[str]:
    """Failing checks, and the flows that passed only on their retry (0.120.2
    D-WALK-LOWS: flaky flows stay on the morning list)."""
    return {
        r["check"]
        for r in summary.get("not_passing", [])
        if r.get("status") == "fail" or str(r.get("check", "")).startswith("flow retried: ")
    }


def _by_page(checks: set[str]) -> list[str]:
    """'/page/ words (who, who)' lines, one per page and problem; other checks as they are."""
    grouped: dict[tuple[str, str], list[str]] = {}
    other = []
    for check in sorted(checks):
        found = CHECK.match(check)
        if found:
            grouped.setdefault((found["page"], found["words"]), []).append(found["who"])
        else:
            other.append(check)
    lines = [f"{page} {words} ({', '.join(who)})" for (page, words), who in sorted(grouped.items())]
    return lines + other


def morning(latest: dict, previous: dict | None) -> list[str]:
    """The morning list: what failed last night, new since the night before first."""
    now = _failing(latest)
    before = _failing(previous) if previous else None
    new = now - before if before is not None else now
    fixed = before - now if before is not None else set()
    pages = {m["page"] for c in now if (m := CHECK.match(c))}
    lines = [
        f"Morning list: whole walk of main {latest.get('commit', '?')} at {latest.get('date', '?')} UTC",
        f"{len(now)} failing check(s) on {len(pages)} page(s); "
        + (f"{len(new)} new since the night before, {len(fixed)} fixed." if before is not None
           else "no earlier night to compare with."),
    ]
    if new and before is not None:
        lines.append("New since the night before:")
        lines += [f"- {line}" for line in _by_page(new)]
    old = now - new if before is not None else now
    if old:
        lines.append("Still failing:" if before is not None else "Failing:")
        lines += [f"- {line}" for line in _by_page(old)]
    if fixed:
        lines.append("Fixed since the night before:")
        lines += [f"- {line}" for line in _by_page(fixed)]
    if len(lines) > MORNING_LINES:
        lines = lines[:MORNING_LINES] + [f"... and {len(lines) - MORNING_LINES} more lines in the report"]
    return lines


def _output(**values: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as fh:
            for key, value in values.items():
                fh.write(f"{key}={value}\n")


def main(argv: list[str]) -> int:
    command = argv[0] if argv else ""
    if command == "due":
        sha = head()
        run, why = due(sha, os.environ.get("FORCE", "") == "true", marker_dir())
        print(("nightly walkthrough due: " if run else "nightly walkthrough skipped: ") + why)
        _output(run="true" if run else "false", sha=sha, name=artifact_name(sha))
        return 0
    if command == "mark":
        mark(head(), marker_dir(), argv[1] if len(argv) > 1 else "green")
        return 0
    if command == "skipped":
        # A night skipped because the commit was walked before shows that walk's verdict again.
        verdict, when = read_marker(head(), marker_dir())
        if verdict != "red":
            return 0
        line = (
            f"This commit's last walk{f' on {when}' if when else ''} failed; see that run's report "
            "(kept 1 day) or run with force, which makes the report again"
        )
        print(f"::error::{line}")
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return 1
    if command == "keep":
        kept = keep(head(), results_dir(marker_dir()))
        print(f"kept last night's results as {kept}" if kept else "nothing kept (not the owner's PC, or no results)")
        return 0
    if command == "reference":
        # A pull request's walk (ci.yml) on this machine: compare with last night's main.
        store = results_dir(marker_dir())
        latest = store / "latest.json" if store else None
        if latest is None or not latest.is_file():
            print("no night walked on this machine yet: the walk is compared with regression/baselines/walk.json")
            return 0
        info = json.loads(latest.read_text(encoding="utf-8"))
        print(f"compared with last night's walk of main {info.get('commit')} ({info.get('date')} UTC)")
        env = os.environ.get("GITHUB_ENV")
        if env:
            with open(env, "a", encoding="utf-8") as fh:
                fh.write(f"WALK_REFERENCE={latest}\n")
        return 0
    if command == "morning":
        store = results_dir(marker_dir())
        if store and (store / "latest.json").is_file():
            latest = json.loads((store / "latest.json").read_text(encoding="utf-8"))
            prev_path = store / "previous.json"
            previous = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.is_file() else None
        elif RESULTS.is_file():
            latest, previous = summarize(_read_results(), head()), None
        else:
            print("no walk results: no morning list")
            return 0
        rules = privacy_guard.denylist()
        lines = [
            line for line in morning(latest, previous)
            if not LEAKS.search(line) and not privacy_guard.CREDENTIALS.search(line)
            and not any(rule.search(line) for rule in rules)
        ]  # fmt: skip
        print("\n".join(lines))
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("\n## " + lines[0] + "\n\n" + "\n".join(lines[1:]) + "\n")
        # One notice on the run (readable through the API: the check run's annotations), for the
        # morning summary and the weekday release check.
        body = "%0A".join(line.replace("%", "%25").replace("\r", "") for line in lines[1:])
        print(f"::notice title={lines[0].replace(',', ' ').replace(':', ' -')}::{body}")
        return 0
    if command == "artifact" and len(argv) == 2:
        dest = Path(argv[1])
        for rel in clean(dest):
            print(f"removed {rel}")
        found = problems(dest)
        if not privacy_guard.denylist():
            print("private terms not read: PRIVACY_DENYLIST is set only for main on the owner's PC")
        for line in found:
            print(f"::error::{line}")
        print(f"nightly walkthrough artifact: {len(found)} problem(s)")
        return 1 if found else 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
