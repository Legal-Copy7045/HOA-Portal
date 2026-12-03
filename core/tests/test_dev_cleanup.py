"""The development clean-up keeps what is in use and removes the rest (owner, 2026-12-03)."""

import importlib.util
import pathlib

_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "dev_cleanup.py"
_spec = importlib.util.spec_from_file_location("dev_cleanup", _PATH)
dev_cleanup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dev_cleanup)


def test_keeps_the_main_checkout_the_current_one_and_kept_worktrees():
    paths = ["/w/HOA-Platform", "/w/b066-money", "/w/b067-votes", "/w/b066-integ"]
    # Run from a worktree: git lists the main checkout first, whatever its name.
    gone = dev_cleanup.worktrees_to_remove(paths, "/w/b066-integ", ["067"])
    assert gone == ["/w/b066-money"]


def test_never_drops_the_servers_own_databases():
    names = ["postgres", "template0", "template1", "hoa", "hoa_b066_x", "test_hoa_b067_gw0"]
    assert dev_cleanup.databases_to_drop(names, ["b067"]) == ["hoa_b066_x"]


def test_an_empty_keep_word_keeps_nothing_extra():
    assert dev_cleanup.databases_to_drop(["hoa_x"], [""]) == ["hoa_x"]


def test_the_routine_is_written_down_for_every_release():
    text = (_PATH.parents[1] / "docs" / "claude" / "development.md").read_text()
    assert "scripts/dev_cleanup.py --apply" in text


def test_a_name_that_is_not_plain_is_never_dropped():
    names = ['x" ; drop database "hoa', "Hoa_Mixed", "hoa_old"]
    assert dev_cleanup.databases_to_drop(names, []) == ["hoa_old"]


def test_a_worktree_changed_in_the_last_half_hour_is_left_alone():
    now = 1_000_000.0
    assert dev_cleanup.is_recent([now - 60], now)
    assert not dev_cleanup.is_recent([now - 31 * 60, now - 3600], now)
    assert not dev_cleanup.is_recent([], now)


def test_patch_names_never_collide_and_keep_binary_content():
    a = dev_cleanup.patch_name("/w/one/b067-money", "20261203-1800")
    b = dev_cleanup.patch_name("/w/two/b067-money", "20261203-1800")
    assert a != b and a.startswith("b067-money-") and a.endswith(".patch")
    assert '"--binary"' in _PATH.read_text()
