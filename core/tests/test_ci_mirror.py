"""CI's Docker Hub images through Google's free mirror (owner 2026-12-16, D-MIRROR): the walk
job's database (a job service, which cannot fall back by itself: job "changes" picks the
reference) and the image build's base and syntax images (a copy of the Dockerfile with the
references swapped), each falling back to Docker Hub when the mirror has no copy. No account or
secret."""

import os
import shutil
import stat
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import yaml

from core.child_env import child_env

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts"
PG = "postgres:16.16-alpine@sha256:" + "ab" * 32
BASH = shutil.which("bash")
PY = "python:3.13-slim-bookworm@sha256:" + "cd" * 32


def _ci():
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())


def _fake_bin(tmp_path, code="200"):
    """A curl logging its URL and answering ``code``; a docker keeping the Dockerfile it builds."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "curl.log"
    (bin_dir / "curl").write_text(
        "#!/usr/bin/env bash\n"
        f'for a in "$@"; do last="$a"; done\necho "$last" >> "{log}"\nprintf {code}\n'
    )
    (bin_dir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f'while [ $# -gt 0 ]; do [ "$1" = -f ] && cp "$2" "{tmp_path / "built"}"; shift; done\n'
    )
    for name in ("curl", "docker"):
        (bin_dir / name).chmod(stat.S_IRWXU)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}
    return env, log


def _ref(tmp_path, image, code="200"):
    env, log = _fake_bin(tmp_path, code)
    out = subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(SCRIPTS / "mirror_ref.sh"), image],
        env=child_env(env),
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip(), (log.read_text() if log.exists() else "")


def test_a_docker_hub_image_the_mirror_has_is_read_from_the_mirror_by_the_same_digest(tmp_path):
    ref, asked = _ref(tmp_path, PG)
    assert ref == "mirror.gcr.io/library/postgres@sha256:" + "ab" * 32
    url = "https://mirror.gcr.io/v2/library/postgres/manifests/sha256:" + "ab" * 32
    assert asked.strip() == url


def test_an_image_the_mirror_lacks_or_cannot_answer_for_stays_on_docker_hub(tmp_path):
    for code in ("404", "000", "429"):
        sub = tmp_path / code
        sub.mkdir()
        assert _ref(sub, PG, code)[0] == PG


def test_a_tag_and_a_user_image_keep_their_tag_and_owner(tmp_path):
    assert _ref(tmp_path, "docker/dockerfile:1.7")[0] == "mirror.gcr.io/docker/dockerfile:1.7"


def test_other_registries_and_odd_references_are_never_asked_about(tmp_path):
    for n, image in enumerate(
        (
            "mcr.microsoft.com/playwright:v1.63.0-noble",
            "ghcr.io/owner/x:1",
            "localhost:5000/x:1",
            "postgres:1$(id)",
        )
    ):
        (tmp_path / str(n)).mkdir()
        ref, asked = _ref(tmp_path / str(n), image)
        assert ref == image and asked == ""


def test_the_build_swaps_only_the_docker_hub_references_in_a_copy(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    dockerfile = (
        "# syntax=docker/dockerfile:1.7\n"
        "# a comment naming FROM python:3.12\n"
        f"FROM {PY} AS base\n"
        "RUN echo FROM nowhere\n"
        "FROM --platform=linux/amd64 base AS final\n"
        "COPY --from=ghcr.io/owner/tool:1 /x /x\n"
    )
    (work / "Dockerfile").write_text(dockerfile)
    env, _ = _fake_bin(tmp_path)
    subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(SCRIPTS / "build_image.sh"), "x:ci"], cwd=work, env=child_env(env), check=True
    )
    built = (tmp_path / "built").read_text().splitlines()
    assert built[0] == "# syntax=mirror.gcr.io/docker/dockerfile:1.7"
    assert built[2] == "FROM mirror.gcr.io/library/python@sha256:" + "cd" * 32 + " AS base"
    assert built[4] == "FROM --platform=linux/amd64 base AS final"  # an earlier stage, untouched
    assert [built[1], built[3], built[5]] == dockerfile.splitlines()[1::2]
    assert (work / "Dockerfile").read_text() == dockerfile  # the committed file is never changed
    assert not list(tmp_path.glob("Dockerfile.mirror.*"))  # the copy is removed


def test_the_walk_database_and_the_image_build_go_through_the_mirror():
    jobs = _ci()["jobs"]
    changes = jobs["changes"]
    assert changes["outputs"]["walk_pg_image"] == "${{ steps.images.outputs.walk_pg_image }}"
    (images,) = [s for s in changes["steps"] if s.get("id") == "images"]
    assert images["if"] == "steps.c.outputs.walk == 'true'"  # asked only when the walk runs
    assert "mirror_ref.sh" in images["run"]
    (pages_db,) = [s for s in jobs["pages"]["steps"] if s.get("name") == "Database"]
    assert images["env"]["PG_IMAGE"] == pages_db["env"]["PG_IMAGE"]  # the same pin everywhere
    walk = jobs["walk"]
    assert "changes" in walk["needs"]
    assert walk["services"]["postgres"]["image"] == "${{ needs.changes.outputs.walk_pg_image }}"
    (build,) = [s for s in jobs["image-scan"]["steps"] if s.get("name") == "Build image"]
    assert build["run"] == "bash .github/scripts/build_image.sh oak-creek-portal:ci"
    scan = " ".join(s.get("run", "") for s in jobs["image-scan"]["steps"])
    assert "trivy image" in scan and "mirror_ref.sh" in scan


def test_a_pull_the_mirror_cannot_serve_falls_back_to_docker_hub(tmp_path):
    env, _ = _fake_bin(tmp_path)
    pulled = tmp_path / "pulled"
    (tmp_path / "bin" / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$3" >> "{pulled}"\n'
        'case "$3" in mirror.gcr.io/*) [ -e "$FAIL_MIRROR" ] && exit 1;; esac\nexit 0\n'
    )
    fail = tmp_path / "fail"
    for broken, expect in ((False, "mirror.gcr.io/library/postgres@sha256:"), (True, PG)):
        if broken:
            fail.touch()
        out = subprocess.run(  # noqa: S603  # nosec B603
            [BASH, str(SCRIPTS / "pull_image.sh"), PG],
            env=child_env({**env, "FAIL_MIRROR": str(fail)}),
            capture_output=True,
            text=True,
            check=True,
        )
        assert out.stdout.strip().startswith(expect)
    assert pulled.read_text().splitlines()[-2:] == [
        "mirror.gcr.io/library/postgres@sha256:" + "ab" * 32,
        PG,
    ]
