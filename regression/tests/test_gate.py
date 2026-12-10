"""The builder's gate (regression/gate.py): its secrets fallback and its test list."""

from __future__ import annotations

from pathlib import Path

from regression import gate

KEY = "rk_" + "live_" + "0123456789abcdefXYZ"


def test_added_key_shaped_lines_are_found_and_removed_lines_are_not():
    diff = (
        "commit 1234567890abcdef\n"
        "+++ b/core/settings.py\n"
        f'+STRIPE = "{KEY}"\n'
        f'-OLD = "{KEY}"\n'
        '+SPLIT = "rk_live_" + "0123456789abcdef"\n'
    )
    hits = gate.added_line_hits(diff)
    assert len(hits) == 1 and "core/settings.py" in hits[0] and "123456789" in hits[0]


def test_private_keys_and_other_tokens_are_found():
    header = "-----BEGIN " + "PRIVATE KEY-----"
    diff = f"commit abc\n+++ b/x.pem\n+{header}\n+token = 'AKIA' 'ABCDEFGHIJKLMNOP'\n"
    assert len(gate.added_line_hits(diff)) == 1


def test_every_gate_test_exists():
    root = Path(gate.ROOT)
    for test in gate.GATE_TESTS:
        assert (root / test.split("::")[0]).exists(), test


def test_run_py_offers_the_gate():
    text = (Path(gate.HERE) / "run.py").read_text()
    assert '"gate"' in text and "gate.main" in text


def _as_root(monkeypatch, tmp_path):
    """Pretend to be root, with scratch folders this user can write."""
    monkeypatch.setattr(gate.os, "geteuid", lambda: 0)
    monkeypatch.setattr(gate.shutil, "which", lambda name: "/usr/sbin/" + name)
    monkeypatch.setattr(gate, "HERE", tmp_path)
    monkeypatch.setattr(gate.tempfile, "gettempdir", lambda: str(tmp_path))


def test_runuser_gets_the_environment_by_name_never_values_on_the_command_line(
    monkeypatch, tmp_path
):
    """E-6 (0.90.0): `ps` shows a process's arguments to every user, so the
    database password in DATABASE_URL must never be one of them."""
    secret = "postgres://hoa_owner:" + "s3cret-pw" + "@db:5432/hoa"
    _as_root(monkeypatch, tmp_path)
    env = {"PATH": "/usr/bin", "DATABASE_URL": secret, "HOA_TEST_NOW": "2026-06-15"}
    cmd = gate._as_ci(["python", "-m", "pytest", "-q"], env)
    assert cmd[:3] == ["runuser", "-u", "nobody"]
    assert not any("s3cret" in part for part in cmd), cmd
    assert not any(part.startswith(("DATABASE_URL=", "GIT_CONFIG")) for part in cmd), cmd
    kept = cmd[cmd.index("-w") + 1].split(",")
    assert "DATABASE_URL" in kept and "GIT_CONFIG_VALUE_0" in kept and "PATH" not in kept
    # The values travel in the process environment tests() hands to runuser.
    assert env["DATABASE_URL"] == secret and env["HOME"].endswith("hoa-gate-nobody")
    assert [p for p in cmd if p.startswith("HOME=")] == [f"HOME={env['HOME']}"]


def test_the_tests_step_passes_the_environment_to_the_process_not_the_arguments(
    monkeypatch, tmp_path
):
    secret = "postgres://u:" + "pw-e6" + "@h/db"
    monkeypatch.setenv("DATABASE_URL", secret)
    _as_root(monkeypatch, tmp_path)
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env", {})
        return 0, "1 passed"

    monkeypatch.setattr(gate, "_run", fake_run)
    assert gate.tests([], guards=True)[0]
    assert not any("pw-e6" in part for part in seen["cmd"])
    assert seen["env"]["DATABASE_URL"] == secret
    assert "core/tests/test_scoping_inventory.py" in seen["cmd"]
    assert "core/tests/test_url_matrix.py" not in seen["cmd"]  # the guards only


def test_every_guard_test_exists_and_is_also_in_the_full_gate():
    root = Path(gate.ROOT)
    for test in gate.GUARD_TESTS:
        assert (root / test.split("::")[0]).exists(), test
    full = {t.split("::")[0] for t in gate.GATE_TESTS}
    for test in gate.GUARD_TESTS:
        if "::" not in test:
            assert test in full, test


def test_the_summary_names_the_gate_that_ran(monkeypatch, capsys):
    for step in ("lint", "migrations", "secrets"):
        monkeypatch.setattr(gate, step, lambda: (True, "ok"))
    monkeypatch.setattr(gate, "tests", lambda extra, guards=False: (True, "1 passed"))
    assert gate.main(["--guards"]) == 0
    assert "gate --guards: passed in" in capsys.readouterr().out
    assert gate.main([]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("gate: passed in")
