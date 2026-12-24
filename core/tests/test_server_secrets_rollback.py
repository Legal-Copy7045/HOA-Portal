"""infra/poc/server-secrets.sh puts the old values back when the portal
does not come up (owner-approved fix, 2026-12-08): ``recreate_app`` runs as
``if ! recreate_app``, where set -e is off, so a failed start must make it
return non-zero. Run with a fake docker whose first start fails."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs the repository's own scripts
from pathlib import Path

import pytest

from core.tests.script_env import script_env

POC = Path("infra/poc")
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="bash not installed")

OLD_KEY = "test-only-not-a-secret-" + "0" * 40
ENV = f"""DJANGO_SECRET_KEY={OLD_KEY}
DJANGO_SECRET_KEY_FALLBACKS=
OTHER_SETTING=kept as it is
"""


@pytest.fixture
def vm(tmp_path):
    poc = tmp_path / "infra" / "poc"
    poc.mkdir(parents=True)
    for name in ("server-secrets.sh", "lib.sh", "server_secrets.py"):
        shutil.copy(POC / name, poc / name)
    (tmp_path / ".env").write_text(ENV)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "id").write_text("#!/usr/bin/env bash\necho 0\n")
    (bin_dir / "docker").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "docker $* | $(grep ^DJANGO_SECRET_KEY= {tmp_path}/.env)" >> {tmp_path}/docker.log\n'
        'case " $* " in *" up "*)\n'
        f"  n=$(cat {tmp_path}/fail_ups 2>/dev/null || echo 0)\n"
        f'  if [ "$n" -gt 0 ]; then echo $((n-1)) > {tmp_path}/fail_ups; exit 1; fi ;;\n'
        "esac\nexit 0\n"
    )
    for name in ("id", "docker"):
        (bin_dir / name).chmod(0o755)
    return tmp_path


def _rotate(vm, fail_ups, task="rotate-secret-key"):
    (vm / "fail_ups").write_text(str(fail_ups))
    env = script_env(
        {
            "PATH": f"{vm}/bin:/usr/bin:/bin",
            "HOA_EGRESS_BIN": f"{vm}/no-firewall",
            "HOA_STATE_DIR": f"{vm}/state",
        }
    )
    return subprocess.run(  # noqa: S603  # nosec B603
        [BASH, str(vm / "infra/poc/server-secrets.sh"), task],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@needs_bash
def test_a_failed_start_puts_the_old_key_back(vm):
    result = _rotate(vm, fail_ups=1)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "the old key is put back" in result.stderr
    assert (vm / ".env").read_text() == ENV
    ups = [line for line in (vm / "docker.log").read_text().splitlines() if " up " in line]
    assert len(ups) == 2 and ups[-1].endswith(OLD_KEY)  # started again with the old key
    assert "end_all_sessions" not in (vm / "docker.log").read_text()


@needs_bash
def test_a_good_start_keeps_the_new_key(vm):
    result = _rotate(vm, fail_ups=0)
    assert result.returncode == 0, result.stdout + result.stderr
    text = (vm / ".env").read_text()
    assert f"DJANGO_SECRET_KEY={OLD_KEY}\n" not in text
    assert f"DJANGO_SECRET_KEY_FALLBACKS={OLD_KEY}" in text
    assert "OTHER_SETTING=kept as it is" in text


def test_every_recreate_app_failure_returns_non_zero():
    script = (POC / "server-secrets.sh").read_text()
    body = script[script.index("recreate_app() {") :]
    body = body[: body.index("\n}\n")]
    assert "web worker || return 1" in body


@needs_bash
@pytest.mark.parametrize("fail_ups", [1, 2])
def test_a_key_rotation_that_is_given_up_lets_keys_be_saved_again(vm, fail_ups):
    """#522: only once the old key is in use again; else the 15 minutes stay."""
    old = "0123456789abcdef" * 4
    (vm / ".env").write_text(f"{ENV}CREDENTIALS_KEK={old}\nCREDENTIALS_WEB_KEK={old[::-1]}\n")
    docker = vm / "bin" / "docker"
    text = docker.read_text().replace(
        "exit 0\n",
        'case " $* " in *credentials_public_key*)\n'
        f"  echo CREDENTIALS_PUBLIC_KEY={'A' * 43}; echo CREDENTIALS_KEK_ID={'a' * 16} ;;\n"
        "esac\nexit 0\n",
    )
    docker.write_text(text)
    result = _rotate(vm, fail_ups=fail_ups, task="rotate-kek")
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"CREDENTIALS_KEK={old}\n" in (vm / ".env").read_text()
    log = (vm / "docker.log").read_text()
    assert ("--given-up" in log) is (fail_ups == 1)
