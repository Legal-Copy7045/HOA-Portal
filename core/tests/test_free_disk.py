"""Free disk space (0.88.0): what earlier updates left behind in Docker.

The owner's test server warned "Disk full in about 27 days" with a database
of 71 MB: every update built a new portal image on the server and nothing
ever removed the older ones or Docker's build cache. Covered here, with a
fake docker (the VM is out of reach): the clean-up's filters (only this
project's portal images, never the running one or the one kept for going
back or one a container uses, never --force, never volumes), its dry run,
the build cache limit on old and new Docker, the image kept for going back,
the update running the clean-up only after a healthy start, the server task
(allowlist, summary, who may ask, audit) and the growth estimate leaving
update days out."""

from __future__ import annotations

import datetime
import re
import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import growth, host_tasks
from core.child_env import child_env
from core.models import GrowthSnapshot, HostTask, OpsEvent, UpdateStatus
from core.tests.ops_pages import ops_page

POC = Path("infra/poc")
SCRIPT = POC / "free-disk.sh"
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")

RUNNING = "sha256:" + "a" * 64
PREVIOUS = "sha256:" + "b" * 64
OLD_1 = "sha256:" + "c" * 64
OLD_2 = "sha256:" + "d" * 64
IN_USE = "sha256:" + "e" * 64
STUCK = "sha256:" + "f" * 64

# A fake docker: every call logged; answers from files in its folder.
FAKE_DOCKER = r"""#!/usr/bin/env bash
D="$(dirname "$0")/state"
printf '%s\n' "$*" >> "$D/calls.log"
case "$1" in
  info)
    [ -f "$D/down" ] && exit 1
    case "$*" in *DockerRootDir*) cat "$D/root" ;; esac ;;
  ps) cat "$D/containers" ;;
  inspect) cat "$D/container-images" ;;
  tag) printf '%s %s\n' "$3" "$2" >> "$D/tags" ;;
  system) printf 'Images: 2GB (1GB reclaimable)\nBuild Cache: 3.1GB (2.5GB reclaimable)\n' ;;
  image)
    case "$2" in
      inspect)
        ref="${@: -1}"
        awk -v r="$ref" '$1 == r { id = $2 } END { if (id) print id; else exit 1 }' "$D/tags" ;;
      ls)
        case "$*" in
          *label=com.docker.compose.project=oak-creek-portal*label=com.docker.compose.service=web*)
            cat "$D/ours" ;;
          *)
            f="$D/base-$(printf '%s' "${@: -1}" | tr '/' '_')"
            [ -f "$f" ] && cat "$f" ;;
        esac ;;
      rm)
        if grep -qx -- "$3" "$D/refuse" 2>/dev/null; then exit 1; fi
        awk -v r="$3" '$1 != r' "$D/tags" > "$D/tags.new"; mv "$D/tags.new" "$D/tags" ;;
    esac ;;
  builder)
    case "$*" in
      *--help*) [ -f "$D/builder-help" ] && cat "$D/builder-help" ;;
      *prune*) if [ -f "$D/prune-fail" ]; then cat "$D/prune-fail" >&2; exit 1; fi ;;
    esac ;;
  buildx)
    # No buildx plugin: no help file, and the command fails like a missing plugin.
    [ -f "$D/buildx-help" ] || exit 1
    case "$*" in
      *--help*) cat "$D/buildx-help" ;;
      *prune*) if [ -f "$D/prune-fail" ]; then cat "$D/prune-fail" >&2; exit 1; fi ;;
    esac ;;
esac
exit 0
"""


# What the two prune commands print for --help (the script picks its cap option from this
# text). Shapes follow the option tables of Docker's reference pages:
#   https://docs.docker.com/reference/cli/docker/builder/prune/  (only --keep-storage)
#   https://docs.docker.com/reference/cli/docker/buildx/prune/   (--max-used-space,
#                                                    --min-free-space, --reserved-space)
#  - HELP_BUILDER is `docker builder prune --help` of a Docker where that command is its own
#    (before Docker 29, where it became an alias of buildx prune): only --keep-storage.
#    Imitated from the reference page, not copied from a machine.
#  - HELP_BUILDX_OLD is `docker buildx prune --help` of a buildx without --max-used-space
#    (older buildx): --keep-storage only. Imitated from the reference page.
#  - HELP_BUILDX_NEW is the real output of `docker buildx prune --help` of Docker client
#    29.9.3, copied in this session: --max-used-space, --min-free-space, --reserved-space.
HELP_BUILDER = """\
Usage:  docker builder prune [OPTIONS]

Remove build cache

Options:
  -a, --all                 Remove all unused build cache, not just dangling ones
      --filter filter       Provide filter values (e.g., "until=24h")
  -f, --force               Do not prompt for confirmation
      --keep-storage bytes  Amount of disk space to keep for cache
"""
HELP_BUILDX_OLD = """\
Usage:  docker buildx prune

Remove build cache

Options:
  -a, --all                  Include internal/frontend images
      --builder string       Override the configured builder instance
                             (default "default")
  -D, --debug                Enable debug logging
      --filter filter        Provide filter values
  -f, --force                Do not prompt for confirmation
      --keep-storage bytes   Amount of disk space to keep for cache
      --timeout duration     Override the default timeout for loading
                             builder status (default 20s)
      --verbose              Provide a more verbose output
"""
HELP_BUILDX_NEW = """\
Usage:  docker buildx prune

Remove build cache

Options:
  -a, --all                    Include internal/frontend images
      --builder string         Override the configured builder instance
  -D, --debug                  Enable debug logging
      --filter filter          Provide filter values
  -f, --force                  Do not prompt for confirmation
      --max-used-space bytes   Maximum amount of disk space allowed to
                               keep for cache
      --min-free-space bytes   Target amount of free disk space after pruning
      --reserved-space bytes   Amount of disk space always allowed to
                               keep for cache
      --timeout duration       Override the default timeout for loading
                               builder status (default 20s)
      --verbose                Provide a more verbose output
"""


def _fake(tmp_path, *, builder_help=HELP_BUILDER, buildx_help=HELP_BUILDX_NEW, containers=True):
    bin_dir = tmp_path / "bin"
    state = bin_dir / "state"
    state.mkdir(parents=True)
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)
    root = tmp_path / "docker-root"
    root.mkdir()
    (state / "root").write_text(f"{root}\n")
    (state / "tags").write_text(
        f"oak-creek-portal:local {RUNNING}\noak-creek-portal:previous {PREVIOUS}\n"
    )
    (state / "ours").write_text("\n".join([RUNNING, PREVIOUS, OLD_1, OLD_2, IN_USE, OLD_1]) + "\n")
    (state / "containers").write_text("1111\n2222\n" if containers else "")
    (state / "container-images").write_text(f"{RUNNING}\n{IN_USE}\n" if containers else "")
    (state / "calls.log").write_text("")
    if builder_help is not None:
        (state / "builder-help").write_text(builder_help)
    if buildx_help is not None:
        (state / "buildx-help").write_text(buildx_help)
    return bin_dir, state


def _run(bin_dir, *args, compose_dir=None):
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "LC_ALL": "C"}
    if compose_dir is not None:
        env["FREE_DISK_COMPOSE_DIR"] = str(compose_dir)
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=child_env(env),
        timeout=3 * 3600,
    )


def _calls(state) -> list[str]:
    return (state / "calls.log").read_text().splitlines()


# --- The clean-up's filters ---------------------------------------------------------------


@needs_bash
def test_dry_run_lists_what_would_go_and_removes_nothing(tmp_path):
    bin_dir, state = _fake(tmp_path)
    result = _run(bin_dir, "--dry-run")
    assert result.returncode == 0, result.stderr
    out = result.stdout
    for old in (OLD_1, OLD_2):
        assert f"Would remove old portal image {old[7:19]}" in out
    for kept, why in ((RUNNING, "running"), (PREVIOUS, "previous"), (IN_USE, "in-use")):
        assert f"Keeping portal image {kept[7:19]} ({why})" in out
        assert f"Would remove old portal image {kept[7:19]}" not in out
    assert "Would trim Docker's build cache to 2GB (now 3.1GB" in out
    assert "Dry run: nothing removed. 2 old portal image(s) would go; 3 kept;" in out
    calls = _calls(state)
    assert not [
        c
        for c in calls
        if c.startswith(("image rm", "builder prune --force", "buildx prune --force"))
    ]


@needs_bash
def test_only_old_portal_images_go_and_the_cache_is_capped(tmp_path):
    bin_dir, state = _fake(tmp_path)
    result = _run(bin_dir)
    assert result.returncode == 0, result.stderr
    calls = _calls(state)
    removed = [c.split()[-1] for c in calls if c.startswith("image rm")]
    assert removed == [OLD_1, OLD_2]  # once each, by full ID, never the kept ones
    assert "buildx prune --force --all --max-used-space 2GB" in calls
    # Both compose labels name the images; nothing else is listed or removed.
    listing = next(c for c in calls if c.startswith("image ls"))
    assert "label=com.docker.compose.project=oak-creek-portal" in listing
    assert "label=com.docker.compose.service=web" in listing
    last = [ln for ln in result.stdout.splitlines() if ln.startswith("Freed ")]
    assert len(last) == 1 and "2 old portal image(s) removed, 3 kept" in last[0]
    assert "bytes)" in last[0] and "/" not in last[0]  # no paths in what reaches the portal


@needs_bash
@pytest.mark.parametrize(
    ("builder_help", "buildx_help", "command"),
    [
        (HELP_BUILDER, None, "builder prune --force --all --keep-storage 2GB"),  # no buildx at all
        (HELP_BUILDER, HELP_BUILDX_OLD, "builder prune --force --all --keep-storage 2GB"),
        (HELP_BUILDER, HELP_BUILDX_NEW, "buildx prune --force --all --max-used-space 2GB"),
        (None, HELP_BUILDX_NEW, "buildx prune --force --all --max-used-space 2GB"),
    ],
    ids=["no-buildx", "buildx-without-max-used-space", "buildx-with-it", "docker-29"],
)
def test_the_cache_cap_uses_the_command_and_option_this_docker_lists(
    tmp_path, builder_help, buildx_help, command
):
    bin_dir, state = _fake(tmp_path, builder_help=builder_help, buildx_help=buildx_help)
    assert _run(bin_dir).returncode == 0
    calls = _calls(state)
    assert command in calls
    prunes = [c for c in calls if c.startswith(("builder prune --force", "buildx prune --force"))]
    assert prunes == [command]  # one trim, nothing else
    # --reserved-space is "always keep this much", not a cap: never used.
    assert not [c for c in calls if "--reserved-space" in c or "--min-free-space" in c]


@needs_bash
@pytest.mark.parametrize(
    ("raw", "plain"),
    [
        (
            (
                "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
                "Is the docker daemon running?"
            ),
            "Docker is not reachable",
        ),
        (
            (
                "failed to connect to the docker API at unix:///var/run/docker.sock; "
                "check if the path is correct"
            ),
            "Docker is not reachable",
        ),
        (
            "permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock",
            "Docker refused access",
        ),
        ("docker: 'buildx' is not a docker command.", "Docker's build tool is not installed"),
        (
            "unknown flag: --max-used-space",
            "this version of Docker does not support the cache limit",
        ),
        ("ERROR: another prune is running", "Docker refused the cache trim"),
        ("", "Docker refused the cache trim"),
    ],
    ids=["daemon", "daemon-api", "permission", "no-buildx", "unknown-flag", "other", "no-message"],
)
def test_a_failed_cache_trim_is_told_in_plain_words_and_the_update_still_succeeds(
    tmp_path, raw, plain
):
    bin_dir, state = _fake(tmp_path)
    (state / "prune-fail").write_text(raw + "\x1b\n\n")
    result = _run(bin_dir)
    assert result.returncode == 0, result.stderr  # the update that ran it still succeeds
    assert f"Docker's build cache was not trimmed: {plain}" in result.stdout
    # What the Free disk space task shows is the Freed line: plain words, nothing raw.
    last = [ln for ln in result.stdout.splitlines() if ln.startswith("Freed ")]
    assert len(last) == 1
    assert f"build cache NOT trimmed ({plain})" in last[0]
    assert "build cache at most" not in last[0]
    # No path, socket or command name from Docker's own message reaches the output (D117).
    shown = result.stdout + result.stderr
    for word in ("unix://", "docker.sock", "/var/", "--max-used-space", "buildx", "docker:"):
        assert word not in shown, word
    assert "\x1b" not in shown


@needs_bash
def test_the_help_text_is_captured_before_it_is_searched(tmp_path):
    """A long help text with the flag near the top must not break the choice."""
    code = SCRIPT.read_text(encoding="utf-8")
    assert 'BUILDX_HELP="$(docker buildx prune --help' in code
    assert not re.search(r"--help 2>/dev/null \| *grep", code)
    long_help = HELP_BUILDX_NEW + ("      --padding-line  " + "x" * 80 + "\n") * 4000
    bin_dir, state = _fake(tmp_path, buildx_help=long_help)
    assert _run(bin_dir).returncode == 0
    assert "buildx prune --force --all --max-used-space 2GB" in _calls(state)


@needs_bash
def test_a_flag_that_only_contains_the_name_does_not_count(tmp_path):
    lookalike = HELP_BUILDX_OLD + "      --max-used-space-gb bytes  x\n"
    bin_dir, state = _fake(tmp_path, buildx_help=lookalike)
    assert _run(bin_dir).returncode == 0
    assert "builder prune --force --all --keep-storage 2GB" in _calls(state)


def test_the_script_never_names_reserved_space_as_an_option():
    code = SCRIPT.read_text(encoding="utf-8")
    assert "KEEP_FLAG=--reserved-space" not in code
    assert "--max-used-space" in code and "--keep-storage" in code


@needs_bash
def test_an_image_docker_refuses_is_left_and_said(tmp_path):
    bin_dir, state = _fake(tmp_path)
    (state / "ours").write_text(f"{RUNNING}\n{STUCK}\n")
    (state / "refuse").write_text(f"{STUCK}\n")
    result = _run(bin_dir)
    assert result.returncode == 0
    assert f"Kept portal image {STUCK[7:19]}: Docker would not remove it" in result.stdout
    assert "0 old portal image(s) removed" in result.stdout


@needs_bash
def test_without_containers_or_a_previous_image(tmp_path):
    bin_dir, state = _fake(tmp_path, containers=False)
    (state / "tags").write_text(f"oak-creek-portal:local {RUNNING}\n")
    result = _run(bin_dir)
    assert result.returncode == 0, result.stderr
    removed = [c.split()[-1] for c in _calls(state) if c.startswith("image rm")]
    assert removed == [PREVIOUS, OLD_1, OLD_2, IN_USE]
    assert RUNNING not in removed


@needs_bash
def test_docker_not_answering_removes_nothing(tmp_path):
    bin_dir, state = _fake(tmp_path)
    (state / "down").write_text("")
    result = _run(bin_dir)
    assert result.returncode == 1 and "nothing was removed" in result.stderr
    assert not [c for c in _calls(state) if c.startswith(("image", "builder"))]


@needs_bash
def test_a_strange_option_is_refused(tmp_path):
    bin_dir, state = _fake(tmp_path)
    result = _run(bin_dir, "--all-volumes")
    assert result.returncode == 2 and _calls(state) == []


def test_the_script_never_touches_volumes_containers_or_other_images():
    text = SCRIPT.read_text()
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    for banned in (
        "volume",
        "system prune",
        "container prune",
        "network prune",
        "image prune",
        "docker rm ",
        "rmi",
        "image rm -f",
        "image rm --force",
        "eval ",
    ):
        assert banned not in code, banned
    assert 'docker image rm "$id"' in code
    # --force appears only in the two build-cache prune commands (buildx or builder).
    assert code.count("--force") == 2 and code.count("prune --force") == 2


# --- Superseded service images (0.105.0) ---------------------------------------------------

PG_NOW = "sha256:" + "1" * 64
PG_OLD = "sha256:" + "2" * 64
PG_USED = "sha256:" + "3" * 64
AV_OLD = "sha256:" + "4" * 64
SW_OLD = "sha256:" + "5" * 64
PG_REF = "postgres:16.16-alpine@sha256:" + "9" * 64
AV_REF = "clamav/clamav:1.5.5@sha256:" + "8" * 64
SW_REF = "chrislusf/seaweedfs:4.57@sha256:" + "7" * 64


def _services(tmp_path, state):
    compose = tmp_path / "compose"
    compose.mkdir()
    (compose / "docker-compose.yml").write_text(
        "services:\n  web:\n    image: oak-creek-portal:local\n"
        f"  db:\n    image: {PG_REF}\n  files:\n    image: {SW_REF}\n"
    )
    (compose / "docker-compose.tunnel.yml").write_text(
        f"services:\n  clamav:\n    image: {AV_REF}  # pinned\n"
    )
    with (state / "tags").open("a") as tags:
        tags.write(f"{PG_REF} {PG_NOW}\n")  # postgres's pin is here; clamav's is not
    (state / "base-postgres").write_text(f"{PG_NOW}\n{PG_OLD}\n{PG_USED}\n")
    (state / "base-clamav_clamav").write_text(f"{AV_OLD}\n")
    (state / "base-chrislusf_seaweedfs").write_text(f"{SW_OLD}\n")
    (state / "container-images").write_text(f"{RUNNING}\n{IN_USE}\n{PG_USED}\n")
    return compose


@needs_bash
def test_superseded_service_images_go_and_the_pinned_ones_stay(tmp_path):
    """0.105.0 (owner 2026-12-13, the test system's "Disk full in about 34
    days"): a pin refresh left the image the pin pointed to before. Only
    images of a pinned repository whose current pin is on the server go,
    never the pinned one or one a container uses."""
    bin_dir, state = _fake(tmp_path)
    compose = _services(tmp_path, state)
    result = _run(bin_dir, compose_dir=compose)
    assert result.returncode == 0, result.stderr
    removed = [c.split()[-1] for c in _calls(state) if c.startswith("image rm")]
    assert PG_OLD in removed
    for kept in (PG_NOW, PG_USED, AV_OLD, SW_OLD):  # pinned, in use, pins not here
        assert kept not in removed
    assert f"Removed superseded postgres image {PG_OLD[7:19]}" in result.stdout
    last = [ln for ln in result.stdout.splitlines() if ln.startswith("Freed ")]
    assert "1 superseded service image(s) removed" in last[0]


@needs_bash
def test_a_dry_run_only_lists_superseded_service_images(tmp_path):
    bin_dir, state = _fake(tmp_path)
    compose = _services(tmp_path, state)
    result = _run(bin_dir, "--dry-run", compose_dir=compose)
    assert result.returncode == 0, result.stderr
    assert f"Would remove superseded postgres image {PG_OLD[7:19]}" in result.stdout
    assert "1 superseded service image(s) would go" in result.stdout
    assert not [c for c in _calls(state) if c.startswith("image rm")]


# --- The image kept for going back, and the update ----------------------------------------


@needs_bash
def test_the_image_that_ran_until_now_becomes_previous(tmp_path):
    bin_dir, state = _fake(tmp_path)
    (state / "tags").write_text(f"oak-creek-portal:local {OLD_1}\n")
    harness = (
        "set -euo pipefail; source infra/poc/lib.sh; hold_previous_image; "
        f'printf "oak-creek-portal:local {RUNNING}\\n" >> "{state}/tags"; keep_previous_image'
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", harness],
        capture_output=True,
        text=True,
        env=child_env({"PATH": f"{bin_dir}:/usr/bin:/bin"}),
        timeout=3 * 3600,
    )
    assert result.returncode == 0, result.stderr
    calls = _calls(state)
    assert f"tag {OLD_1} oak-creek-portal:building-from" in calls
    assert f"tag {OLD_1} oak-creek-portal:previous" in calls
    assert calls[-1] == "image rm oak-creek-portal:building-from"  # the extra tag only
    assert "as oak-creek-portal:previous" in result.stdout


@needs_bash
def test_a_rebuild_of_the_same_image_keeps_the_previous_there_was(tmp_path):
    bin_dir, state = _fake(tmp_path)
    harness = "set -euo pipefail; source infra/poc/lib.sh; hold_previous_image; keep_previous_image"
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", harness],
        capture_output=True,
        text=True,
        env=child_env({"PATH": f"{bin_dir}:/usr/bin:/bin"}),
        timeout=3 * 3600,
    )
    assert result.returncode == 0, result.stderr
    assert not [c for c in _calls(state) if c.endswith("oak-creek-portal:previous")]


def test_start_portal_holds_builds_keeps_then_cleans_after_a_healthy_start():
    text = (POC / "start-portal.sh").read_text()
    hold = text.index("\nhold_previous_image\n")
    build = text.index('"${COMPOSE[@]}" build')
    keep = text.index("\nkeep_previous_image\n")
    up = text.index("&& UP_OK=1 || { UP_OK=0;")
    clean = text.index('bash "$APP_DIR/infra/poc/free-disk.sh"')
    assert hold < build < keep < up < clean
    assert 'if [ "$UP_OK" -eq 1 ]; then' in text[up:clean]
    # A failed clean-up never fails the start (or the update).
    assert '|| echo "WARNING: the Docker clean-up did not finish' in text[clean:]


# --- The server task ----------------------------------------------------------------------


def test_free_disk_is_on_the_agents_allowlist_with_a_time_limit():
    tasks = (POC / "host-tasks.sh").read_text()
    assert (
        "    free_disk)\n      TASK_MINUTES=15; "
        'TASK_CMD=(bash "$APP_DIR/infra/poc/free-disk.sh") ;;' in tasks
    )
    assert "free_disk:0)\n        grep '^Freed ' \"$out\" | tail -1 ;;" in tasks


@needs_bash
def test_the_summary_is_the_freed_line(tmp_path):
    out = tmp_path / "out.txt"
    out.write_text(
        "Removed old portal image cccccccccccc\n"
        "Freed 1.2GiB (1288490188 bytes): 1 old portal image(s) removed, 2 kept, "
        "build cache at most 2GB. Free now: 24.4GiB.\n"
        "(1 image(s) Docker would not remove were left as they are.)\n"
    )
    harness = (
        f'TASK_MINUTES=15; source infra/poc/host-tasks.sh; host_task_summary free_disk 0 "{out}"'
    )
    result = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, "-c", harness],
        capture_output=True,
        text=True,
        env=child_env({"PATH": "/usr/bin:/bin"}),
        timeout=3 * 3600,
    )
    assert result.stdout.startswith("Freed 1.2GiB (1288490188 bytes): 1 old portal image(s)")


@pytest.mark.django_db
def test_sysadmins_ask_for_it_and_it_is_audited(client):
    admin = make_member(roles=[Role.SYSADMIN])
    UpdateStatus.objects.update_or_create(pk=1, defaults={"agent_seen_at": timezone.now()})
    spec = host_tasks.BY_KIND["free_disk"]
    assert spec.label == "Free disk space" and not spec.own_page
    assert "free_disk" in {s.kind for s in host_tasks.offered()}
    for word in ("sudo", "docker", "infra/poc", ".sh"):  # D117: no command on a page
        assert word not in spec.description.lower() and word not in spec.confirm.lower()
    client.force_login(admin)
    page = ops_page(client, "server_tasks").content.decode()
    assert "Free disk space" in page
    response = client.post(reverse("server_tasks"), {"kind": "free_disk"})
    assert response.status_code == 302
    task = HostTask.objects.get()
    assert task.kind == "free_disk" and task.requested_by == admin
    event = AuditEvent.objects.get(action="system.task_requested")
    assert event.metadata == {"kind": "free_disk"}


@pytest.mark.django_db
@pytest.mark.parametrize("who", ["owner", "manager", "board", "auditor"])
def test_others_may_not(client, who):
    user = {
        "owner": lambda: make_member(lots=[LotFactory()]),
        "manager": lambda: make_member(roles=[Role.MANAGER]),
        "board": lambda: make_member(board=True),
        "auditor": lambda: make_member(roles=[Role.AUDITOR]),
    }[who]()
    client.force_login(user)
    assert client.post(reverse("server_tasks"), {"kind": "free_disk"}).status_code == 403
    assert not HostTask.objects.exists()
    with pytest.raises(Exception, match=r"system\.run_task"):
        host_tasks.request_task(user, "free_disk")


def test_free_disk_sits_with_updates_and_repairs():
    from core.server_task_views import TASK_GROUPS

    groups = dict(TASK_GROUPS)
    assert "free_disk" in groups["Updates, restarts and repairs"]


# --- The growth estimate ------------------------------------------------------------------

GB = 1024**3
MB = 1024**2


def _snap(day, used, total=40 * GB):
    at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(3, 0)))
    return GrowthSnapshot.objects.create(
        taken_on=day,
        taken_at=at,
        database_bytes=70 * MB,
        largest_tables=[],
        connections=3,
        max_connections=100,
        disk_total_bytes=total,
        disk_free_bytes=total - used,
        disk_source="agent",
    )


def _days(n):
    today = timezone.localdate()
    return [today - datetime.timedelta(days=n - i) for i in range(n)]


@pytest.mark.django_db
def test_growth_on_update_days_counts_and_a_drop_is_left_out():
    """0.88.0 review (D-L1): growth on an update day is kept in the fit (an
    update that leaves more behind is real growth); a stretch with an update
    in which disk use went down (older copies removed) is left out."""
    days = _days(10)
    used = 14 * GB
    for i, day in enumerate(days):
        if i in (3, 6):  # an update between the snapshots
            used += 900 * MB if i == 3 else -900 * MB
            at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(1, 0)))
            OpsEvent.objects.create(at=at, kind="updates", key="update", message="Update installed")
        used += 4 * MB  # the database's own growth
        _snap(day, used)
    est = growth.estimate()
    assert est["updates_left_out"] == 1  # only the drop
    # 0.105.0: the drop takes back what the earlier update added, so the
    # rate is the database's own growth, not the image that came and went.
    assert est["disk_per_day"] < 50 * MB
    ok, detail = growth.growth_check()
    assert ok and detail == "Disk use is not growing"


@pytest.mark.django_db
def test_without_updates_the_fit_is_unchanged():
    days = _days(10)
    for i, day in enumerate(days):
        _snap(day, 14 * GB + i * 900 * MB)
    est = growth.estimate()
    assert est["updates_left_out"] == 0 and est["disk_per_day"] == 900 * MB
    ok, detail = growth.growth_check()
    assert (
        not ok
        and "left out" not in detail
        and "Run Free disk space on System administration" in detail
    )


@pytest.mark.django_db
def test_a_clean_up_drop_is_left_out_too():
    admin = make_member(roles=[Role.SYSADMIN])
    days = _days(8)
    used = 20 * GB
    for i, day in enumerate(days):
        if i == 4:  # Free disk space gave 6 GB back
            used -= 6 * GB
            at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(2, 0)))
            HostTask.objects.create(
                kind="free_disk", requested_by=admin, state="succeeded", finished_at=at
            )
        used += 10 * MB
        _snap(day, used)
    est = growth.estimate()
    assert est["updates_left_out"] == 1 and est["disk_per_day"] == 10 * MB


def test_steady_points_keep_the_first_level():
    class Row:
        def __init__(self, day, used, at):
            self.taken_on, self.taken_at = day, at
            self.disk_total_bytes, self.disk_free_bytes = 100, 100 - used

    t0 = timezone.now()
    rows = [
        Row(datetime.date(2026, 12, d), u, t0 + datetime.timedelta(days=d))
        for d, u in ((1, 10), (2, 12), (3, 5), (4, 6))
    ]
    points, left_out = growth.steady_points(rows, [t0 + datetime.timedelta(days=2, hours=12)])
    assert left_out == 1
    assert points == [
        (datetime.date(2026, 12, 1), 10),
        (datetime.date(2026, 12, 2), 12),
        (datetime.date(2026, 12, 3), 13),
    ]
    # Growth across the same update is kept as it is.
    rows[2].disk_free_bytes = 100 - 40
    rows[3].disk_free_bytes = 100 - 41
    points, left_out = growth.steady_points(rows, [t0 + datetime.timedelta(days=2, hours=12)])
    assert left_out == 0 and points[-1] == (datetime.date(2026, 12, 4), 41)


@pytest.mark.django_db
def test_the_card_says_when_updates_are_left_out(client):
    days = _days(8)
    for i, day in enumerate(days):
        _snap(day, 14 * GB + i * MB - (900 * MB if i >= 4 else 0))  # the update freed space
    at = timezone.make_aware(datetime.datetime.combine(days[4], datetime.time(1, 0)))
    OpsEvent.objects.create(at=at, kind="updates", key="update", message="Update installed")
    client.force_login(make_member(roles=[Role.SYSADMIN]))
    page = ops_page(client, "system_status").content.decode()
    assert 'data-testid="growth-updates-note"' in page
    assert "1 day when an update or a clean-up freed space is left out of this estimate" in page
    assert "take back what earlier updates added" in page
    assert "free-disk" not in page and "docker" not in page.lower()


@pytest.mark.django_db
def test_an_update_that_leaves_more_behind_still_counts():
    """D-L1 kept: growth on update days with no clean-up taking it back."""
    days = _days(10)
    used = 14 * GB
    for day in days:
        at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(1, 0)))
        OpsEvent.objects.create(at=at, kind="updates", key="update", message="Update installed")
        used += 500 * MB
        _snap(day, used)
    est = growth.estimate()
    assert est["updates_left_out"] == 0 and est["disk_per_day"] == 500 * MB


@pytest.mark.django_db
def test_daily_releases_then_a_clean_up_and_a_flat_disk_do_not_warn():
    """0.105.0 (owner 2026-12-13, the test system's "Disk full in about 34
    days"): releases add images for a week, one clean-up removes most of
    them, then the disk is flat: no warning."""
    days = _days(11)
    used = 10 * GB
    for i, day in enumerate(days):
        at = timezone.make_aware(datetime.datetime.combine(day, datetime.time(1, 0)))
        if i in range(1, 7):
            OpsEvent.objects.create(at=at, kind="updates", key="update", message="Update installed")
            used += 900 * MB
        elif i == 7:
            OpsEvent.objects.create(at=at, kind="updates", key="update", message="Update installed")
            used -= 5 * GB
        used += 4 * MB
        _snap(day, used)
    est = growth.estimate()
    ok, _detail = growth.growth_check()
    assert ok, est
    assert est["days_left"] is None or est["days_left"] >= est["warn_days"]


def test_freed_space_beyond_what_updates_added_is_left_out():
    class Row:
        def __init__(self, day, used, at):
            self.taken_on, self.taken_at = day, at
            self.disk_total_bytes, self.disk_free_bytes = 100, 100 - used

    t0 = timezone.now()
    rows = [
        Row(datetime.date(2026, 12, d), u, t0 + datetime.timedelta(days=d))
        for d, u in ((1, 10), (2, 15), (3, 5), (4, 6))
    ]
    update_2 = t0 + datetime.timedelta(days=1, hours=12)  # 10 -> 15 (an update)
    update_3 = t0 + datetime.timedelta(days=2, hours=12)  # 15 -> 5 (a clean-up)
    points, freed = growth.steady_points(rows, [update_2, update_3])
    assert freed == 1
    # The 5 the update added is taken back; the other 5 freed is left out.
    assert points == [
        (datetime.date(2026, 12, 1), 10),
        (datetime.date(2026, 12, 2), 15),
        (datetime.date(2026, 12, 3), 10),
        (datetime.date(2026, 12, 4), 11),
    ]
