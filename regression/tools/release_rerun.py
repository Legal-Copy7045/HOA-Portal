"""A release pull request's fix push reruns what it needs, not the whole suite
(D-CI-HALF, owner 2026-12-21: "build all of it").

A release pull request (one that changes ``VERSION``) used to run the whole suite,
about 40 minutes on the owner's PC, on every push: red, fix, run everything again,
1.8 full runs a release on average. Now, on the owner's PC only:

* ``record`` (after the full run): the pull request, its base (``HEAD^1`` of the
  merge commit CI checks out) and its head (``HEAD^2``) are written beside the last
  run's failures (``HOA_TEST_FAILFAST_FILE``, core/tests/failfast.py), as
  ``<name>.full-run.json``. Only a run that ended with every test run (pytest exit 0
  or 1, and no module failed to collect) is recorded; any other end removes the record, so the next push runs in
  full.
* ``plan`` (before the test run): ``mode=rerun`` only when every one of these
  holds, else ``mode=full`` with the reason printed:

  - a pull request event, a release pull request, not the readiness run;
  - a record for this repository and this pull request exists (so the first run of
    every release pull request is the whole suite);
  - the base is the same commit (main has not moved) and the recorded head is an
    ancestor of the new head (no force-push);
  - the push changes at most ``MAX_FILES`` files, none of them shared test set-up
    or the environment (``FULL``: conftest, fixtures, factories, settings,
    migrations, requirements, workflows, the demo seed, base templates, the
    policy, scoping and navigation modules, these tools);
  - regression/tools/affected_tests.py's selection of the push is whole (not cut
    by its cap), and every changed file that is not Python or a template is named
    by at least one test file (else nothing would test it: full);
  - every changed template and Python module that is not a test belongs to an app
    whose tests can all run (so a shared partial, a form or sign-in template, a core
    command or a regression tool runs everything);
  - the rerun stays under ``MAX_TESTS`` tests.

  The rerun is: the failures of the last run (the failfast list) and of the recorded
  full run, the selection, every
  test file of an app whose code or templates changed (``<app>/tests/``), the test files
  naming a changed non-Python file, and the guards (``GUARDS``: the URL matrix, the
  task list, every ``*guard*`` test, the release notes, versions, IDs and
  CLAUDE.md checks). Written to the ``--out`` file, one pytest argument a line.

* ``share`` (after either run): the record and the last failures are copied to
  ``regression/out/full-run``, which CI keeps in the pull request's own GitHub cache and
  puts back before ``plan``, so the PC's other runner has them too (2026-12-22). ``plan``
  takes the newer record of the two and the failures of both; with no copy it goes by this runner's own
  record, and with neither it is the full run.

The weekly Sunday run still runs every test, and the full run on the release pull
request and the next release's full run run every test but the demo-seed rebuild
tests when the pull request touches no demo code (core/tests/ci_select.py). Elsewhere (GitHub's runners, a builder's
pull request, a manual run) there is no record: ``mode=full``.

    python3 regression/tools/release_rerun.py plan --out rerun.txt
    python3 regression/tools/release_rerun.py record --exit-code 1
    python3 regression/tools/release_rerun.py share --exit-code 1

Environment: ``EVENT``, ``RELEASE_PR`` (true/false), ``READINESS`` (true/false),
``PR_NUMBER``, ``GITHUB_REPOSITORY``, ``HOA_TEST_FAILFAST_FILE``, ``GITHUB_OUTPUT``.
"""

from __future__ import annotations

import argparse
import datetime
import fnmatch
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from regression.tools import affected_tests as at  # noqa: E402

FORMAT = "hoa-full-run/1"
SHARED = "regression/out/full-run"  # kept between the runners (ci.yml, actions/cache)
SHARED_RECORD = "full-run.json"
SHARED_FAILURES = "failures.json"
MAX_FILES = 40
MAX_TESTS = 6000
APP_DIR_MAX = 4000
NOT_WHOLE_APPS = {"core", "regression"}

# A change here can make any test pass or fail: the whole suite runs.
FULL = [
    re.compile(p)
    for p in (
        r"(^|/)conftest\.py$",
        r"^(pyproject\.toml|setup\.cfg|pytest\.ini|tox\.ini|manage\.py)$",
        r"(^|/)factories\.py$",
        r"(^|/)tests/(helpers|fixtures|.*_helpers)\.py$",
        r"^core/tests/(template_db|failfast|passed_once|ci_select|seeded_copy|clock|sequences|shuffle|script_env|runner_python)\.py$",
        r"^core/settings/",
        r"/migrations/",
        r"^requirements/",
        r"^\.github/",
        r"^(docker|infra)/",
        r"(^|/)Dockerfile",
        r"^docker-compose",
        r"^regression/tools/",
        r"^regression/flaky\.py$",
        r"^regression/scenarios/(conftest|personas|flows|matrix|quality|mutants|mutate)\.py$",
        r"(^|/)demo/",
        r"(^|/)seed[^/]*\.py$",
        r"^templates/[^/]+$",
        r"(^|/)templates/partials/",  # included by pages of every app
        r"^core/[^/]+\.py$",  # core's modules are used by every app (review SIR-002)
        r"/templatetags/",  # filters every template loads (money, permissions)
        r"^[^/]+/apps\.py$",
    )
]

GUARDS = (
    "core/tests/test_url_matrix.py",
    "core/tests/test_host_tasks.py",
    "core/tests/test_changelog_format.py",
    "core/tests/test_child_env.py",
    "core/tests/test_claude_md.py",
    "core/tests/test_versioning.py",
    "regression/tests/test_ids_files.py",
)
GUARD_GLOB = "test_*guard*.py"


def _say(line: str) -> None:
    print(f"release-rerun: {line}")


def record_path() -> Path | None:
    value = os.environ.get("HOA_TEST_FAILFAST_FILE", "").strip()
    if not value:
        return None
    path = Path(value)
    return path.with_name(f"{path.stem}.full-run.json")


def _git(*args: str) -> str | None:
    out = at._git(ROOT, *args)
    return None if out is None else out.strip()


def read_record(path: Path | None) -> dict | None:
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return None
    if data.get("repository") != os.environ.get("GITHUB_REPOSITORY", ""):
        return None
    for key in ("pr", "base", "head"):
        if not isinstance(data.get(key), str) or not data[key]:
            return None
    failed = data.get("failed")
    if not isinstance(failed, list) or not all(isinstance(n, str) and "::" in n for n in failed):
        return None
    return data


def _loads(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _removed_at(pr: str) -> str:
    """When a later full run took the shared record back (``_remove``); "" when none did."""
    data = _loads(ROOT / SHARED / SHARED_RECORD) or {}
    same = data.get("format") == FORMAT and data.get("removed") is True
    same = same and data.get("repository") == os.environ.get("GITHUB_REPOSITORY", "")
    return str(data.get("at", "")) if same and data.get("pr") == pr else ""


def newest_record(pr: str) -> dict | None:
    """This runner's record or the shared copy, whichever full run is later; none when a
    later run on either runner took it back. Another pull request's only when alone."""
    found = [
        rec
        for rec in (read_record(record_path()), read_record(ROOT / SHARED / SHARED_RECORD))
        if rec is not None
    ]
    newest = max(found, key=lambda rec: (rec["pr"] == pr, str(rec.get("at", ""))), default=None)
    if newest is not None and str(newest.get("at", "")) <= _removed_at(pr):
        return None
    return newest


def _written_after(path: Path | None, rec: dict) -> bool:
    """Whether the list at ``path`` is newer than the full run ``rec``; any doubt is yes."""
    try:
        at_ = datetime.datetime.fromisoformat(str(rec.get("at", "")))
        return path is None or path.stat().st_mtime >= at_.timestamp()
    except (OSError, ValueError, TypeError):
        return True


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="microseconds")


def _remove(path: Path) -> None:
    """No record: here, and (through ``share``) on the other runner."""
    path.unlink(missing_ok=True)
    note = {
        "format": FORMAT,
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "pr": os.environ.get("PR_NUMBER", "").strip(),
        "removed": True,
        "at": _now(),
    }
    folder = ROOT / SHARED
    folder.mkdir(parents=True, exist_ok=True)
    (folder / SHARED_RECORD).write_text(json.dumps(note, indent=1), encoding="utf-8")


def share(exit_code: int) -> str:
    """Leave this pull request's newest record (or its removal) and the last failures in
    ``SHARED``. A run cut short adds its failures to the ones already there."""
    from core.tests import failfast

    pr = os.environ.get("PR_NUMBER", "").strip()
    rec = newest_record(pr)
    known = rec is not None and rec["pr"] == pr
    if record_path() is None or not (known or _removed_at(pr)):
        _output(shared="false")
        return "nothing to share"
    folder = ROOT / SHARED
    folder.mkdir(parents=True, exist_ok=True)
    if known:
        (folder / SHARED_RECORD).write_text(json.dumps(rec, indent=1), encoding="utf-8")
    failed = failfast.read(failfast.file_from_environment(os.environ.get("SHARD")))
    if exit_code not in (0, 1):
        failed += [n for n in failfast.read(folder / SHARED_FAILURES) if n not in failed]
    failfast.write(folder / SHARED_FAILURES, failed)
    _output(shared="true")
    what = f"full run of {rec['head'][:12]}" if known else "removed record"
    return f"{what} and {len(failed)} failures shared with the other runner"


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() == "true"


def _is_test_file(rel: str) -> bool:
    return at.is_test_file(rel)


def _tests_in(rel_dir: str) -> list[str]:
    base = ROOT / rel_dir
    return sorted(
        str(p.relative_to(ROOT)) for p in base.rglob("test_*.py") if "__pycache__" not in p.parts
    )


def _count(files) -> int:
    return sum(at.tests_per_file(ROOT, rel) for rel in files)


def _guards() -> list[str]:
    found = [g for g in GUARDS if (ROOT / g).is_file()]
    for p in at.python_files(ROOT):
        rel = str(p.relative_to(ROOT))
        if fnmatch.fnmatch(p.name, GUARD_GLOB) and rel not in found:
            found.append(rel)
    return found


def _template_app(rel: str) -> str | None:
    """``templates/finance/x.html`` and ``finance/templates/finance/x.html`` -> finance."""
    parts = rel.split("/")
    if parts[0] == "templates" and len(parts) > 2:
        return parts[1]
    if len(parts) > 2 and parts[1] == "templates":
        return parts[0]
    return None


def _whole_app(app: str | None) -> bool:
    """Whether every test of ``app`` can go in the rerun. False for core, regression, a
    folder without tests (templates/django, templates/account) and an app too big: a
    change there runs the whole suite (0.156.0 review)."""
    if not app or app in NOT_WHOLE_APPS or not (ROOT / app / "tests").is_dir():
        return False
    return _count(_tests_in(f"{app}/tests")) <= APP_DIR_MAX


def _cases_per_file() -> dict[str, int]:
    """Test cases per file from the stable IDs (regression/ids/unit.yaml): a parametrized
    test counts each case (review SIR-504)."""
    out: dict[str, int] = {}
    try:
        text = (ROOT / "regression/ids/unit.yaml").read_text(encoding="utf-8")
    except OSError:
        return out
    for match in re.finditer(r'^UNIT-\d+: "([^":]+)::', text, re.M):
        out[match.group(1)] = out.get(match.group(1), 0) + 1
    return out


def _naming(rel: str, test_files: list[str]) -> list[str]:
    """Test files naming a changed file: its name, or its folder's path."""
    path = Path(rel)
    needles = {path.name}
    if str(path.parent) not in ("", "."):
        needles.add(str(path.parent))
    return sorted(at.mentions(ROOT, test_files, needles))


def plan(out: Path) -> tuple[str, str]:
    """(mode, reason); writes the rerun's arguments to ``out`` for mode rerun."""
    if os.environ.get("EVENT") != "pull_request":
        return "full", "not a pull request"
    if not _flag("RELEASE_PR"):
        return "full", "not a release pull request"
    if _flag("READINESS"):
        return "full", "the readiness run runs everything"
    path = record_path()
    if path is None:
        return "full", "no record kept here (not the owner's PC)"
    pr = os.environ.get("PR_NUMBER", "").strip()
    rec = newest_record(pr)
    if rec is None:
        return "full", "no full run recorded for this pull request yet (the first run is full)"
    if rec["pr"] != pr:
        return "full", f"the record is for pull request {rec['pr']}, not {pr}"
    base, head = _git("rev-parse", "HEAD^1"), _git("rev-parse", "HEAD^2")
    if not base or not head:
        return "full", "the merge commit's base and head are not both here"
    if base != rec["base"]:
        return "full", "main moved since the full run"
    if _git("cat-file", "-e", f"{rec['head']}^{{commit}}") is None:
        return "full", "the fully tested commit is not here (history too shallow)"
    if at._git(ROOT, "merge-base", "--is-ancestor", rec["head"], head) is None:
        return "full", "the fully tested commit is not an ancestor of this one (force-push?)"
    changed = at.changed_files(ROOT, rec["head"], head)
    if changed is None:
        return "full", "git could not compare this push with the fully tested commit"
    if len(changed) > MAX_FILES:
        return "full", f"{len(changed)} files changed since the full run (more than {MAX_FILES})"
    shared = [rel for rel in changed if any(p.search(rel) for p in FULL)]
    if shared:
        return "full", f"shared test set-up or environment changed: {', '.join(shared[:5])}"
    from core.tests import failfast

    # This runner's last failures, unless a later full run (on either runner) replaced them:
    # that run's own failures are in its record.
    kept = failfast.file_from_environment(os.environ.get("SHARD"))
    failed = failfast.read(kept) if _written_after(kept, rec) else []
    # The other runner's last failures (share).
    others = failfast.read(ROOT / SHARED / SHARED_FAILURES)
    failed += [n for n in others if n not in failed]
    # The full run's own failures too: a rerun that passed emptied the list, and a later push
    # may take that fix back, leaving no change against the recorded head.
    failed += [n for n in rec["failed"] if n not in failed]
    if len(failed) >= failfast.LIMIT:
        return "full", f"{len(failed)} failures or more: the list may be cut short"
    gone = [n for n in failed if not (ROOT / n.partition("::")[0]).is_file()]
    if gone:
        return "full", f"a test that failed last time is gone or moved: {gone[0]}"
    chosen, whole = at.selection(ROOT, rec["head"], at.DEFAULT_CAP, failed, head=head)
    if not whole:
        return "full", "the affected-test selection was cut short by its cap"
    test_files = sorted(rel for rel in at.import_map(ROOT) if _is_test_file(rel))
    extra: list[str] = []
    for rel in changed:
        top = rel.split("/", 1)[0]
        is_template = "/templates/" in f"/{rel}" and rel.endswith((".html", ".txt", ".xml", ".md"))
        if is_template:
            app = _template_app(rel)
            if not _whole_app(app):
                return "full", f"{rel} belongs to no one app whose tests could check it"
            extra.append(f"{app}/tests/")
        elif rel.endswith(".py") and not _is_test_file(rel):
            if not _whole_app(top):
                return "full", f"{rel} belongs to no one app whose tests could check it"
            extra.append(f"{top}/tests/")
        elif not rel.endswith(".py"):
            named = _naming(rel, test_files)
            if not named:
                return "full", f"no test names {rel}: nothing would check it"
            extra += named
    if not changed:
        _say("nothing changed since the full run: only its failures and the guards run")
    args: list[str] = []
    for arg in [*chosen, *extra, *_guards()]:
        if arg not in args:
            args.append(arg)
    files = set()
    for arg in args:
        if "::" in arg:
            continue
        files.update(_tests_in(arg) if arg.endswith("/") else [arg])
    cases = _cases_per_file()
    total = sum(max(at.tests_per_file(ROOT, f), cases.get(f, 0)) for f in files)
    total += sum(1 for a in args if "::" in a)
    if total > MAX_TESTS:
        return "full", f"the rerun would be about {total} tests (more than {MAX_TESTS})"
    out.write_text("".join(f"{a}\n" for a in args), encoding="utf-8")
    reason = (
        f"{len(changed)} files changed since the full run of {rec['head'][:12]}; rerunning "
        f"{len(failed)} earlier failures, the affected tests and the guards ({len(args)} "
        f"arguments, about {total} tests)"
    )
    return "rerun", reason


def record(exit_code: int) -> str:
    path = record_path()
    if path is None:
        return "no record kept here"
    if os.environ.get("EVENT") != "pull_request" or not _flag("RELEASE_PR") or _flag("READINESS"):
        return "not a release pull request: nothing recorded"
    if exit_code not in (0, 1):
        _remove(path)
        return (
            f"the full run ended with exit {exit_code}: record removed, the next push runs in full"
        )
    from core.tests import failfast

    kept = failfast.file_from_environment(os.environ.get("SHARD"))
    if not failfast.collected_whole(kept):
        _remove(path)
        return "a test module did not collect (or no result was kept): record removed"
    base, head = _git("rev-parse", "HEAD^1"), _git("rev-parse", "HEAD^2")
    if not base or not head:
        _remove(path)
        return "base or head unknown: record removed"
    data = {
        "format": FORMAT,
        "repository": os.environ.get("GITHUB_REPOSITORY", ""),
        "pr": os.environ.get("PR_NUMBER", "").strip(),
        "base": base,
        "head": head,
        "exit": exit_code,
        "failed": failfast.read(kept),
        "at": _now(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        partial.write_text(json.dumps(data, indent=1), encoding="utf-8")
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return f"full run of {head[:12]} recorded (exit {exit_code})"


def _output(**values: str) -> None:
    target = os.environ.get("GITHUB_OUTPUT", "")
    if target:
        with open(target, "a", encoding="utf-8") as fh:
            fh.writelines(f"{k}={v}\n" for k, v in values.items())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("--out", required=True)
    p_share = sub.add_parser("share")
    p_share.add_argument("--exit-code", type=int, required=True)
    p_record = sub.add_parser("record")
    p_record.add_argument("--exit-code", type=int, required=True)
    args = parser.parse_args(argv)
    if args.command == "plan":
        out = Path(args.out)
        out.unlink(missing_ok=True)
        try:
            mode, reason = plan(out)
        except Exception as exc:  # any doubt: the whole suite
            mode, reason = "full", f"could not plan a rerun ({type(exc).__name__})"
        if mode != "rerun":
            out.unlink(missing_ok=True)
        _say(f"{mode}: {reason}")
        _output(mode=mode)
        return 0
    _say(share(args.exit_code) if args.command == "share" else record(args.exit_code))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
