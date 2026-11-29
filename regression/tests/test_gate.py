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
