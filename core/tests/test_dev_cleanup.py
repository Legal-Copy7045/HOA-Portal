"""The development clean-up keeps what is in use and removes the rest (owner, 2026-12-03)."""

import importlib.util
import pathlib
import shutil

import pytest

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
    assert dev_cleanup.databases_to_drop(["hoa_b066"], [""]) == ["hoa_b066"]


def test_only_test_and_builder_databases_are_dropped(tmp_path):
    """CodeRabbit sweep: a portal's own database may have any plain name."""
    names = ["hoa_dev", "shop", "hoa_production", "test_hoa_gw0", "hoa5", "hoa_b066_x"]
    drop = dev_cleanup.databases_to_drop
    assert drop(names, []) == ["test_hoa_gw0", "hoa5", "hoa_b066_x"]
    assert "shop" in drop(names, [], also=("shop", "hoa"))
    (tmp_path / ".env").write_text("# HOA_DB_NAME=no\nHOA_DB_NAME = 'hoa5' # ours\n")
    in_use = dev_cleanup.configured_databases(
        [str(tmp_path)], {"DATABASE_URL": "postgres://u@localhost:5432/hoa_b066_x?sslmode=disable"}
    )
    assert in_use == {"hoa5", "hoa_b066_x"}
    assert drop(names, [], also=("hoa5",), in_use=in_use) == ["test_hoa_gw0"]


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("postgres://u:p@localhost:5432/postgres", True),
        ("postgresql:///postgres?sslmode=disable", True),
        ("postgres://u:p@192.0.2.10/postgres", False),
        ("postgres://localhost/postgres?hostaddr=192.0.2.10", False),
        ("postgres://localhost/postgres?host=db.example.com", False),
        ("postgres:///postgres?service=live", False),
        ("postgres://localhost,db.example.com/postgres", False),
        ("postgres://u:p@localhost:5432,db.example.com:5432/postgres", False),
        ("host=db.example.com dbname=postgres", False),
        ("postgres://u@db.example.com@localhost/postgres", False),
        # Python and libpq read these differently: refused as malformed (#606).
        ("postgres://db.example.com\\@localhost/postgres", False),
        ("postgres://localhost\t.example.com/postgres", False),
        ("postgres://[::1]db.example.com/postgres", False),
    ],
)
def test_only_a_server_on_this_machine_is_cleaned(url, local):
    assert dev_cleanup.is_local(url) is local


def test_psql_never_follows_the_environment_to_another_server(monkeypatch):
    seen = {}
    monkeypatch.setenv("PGHOSTADDR", "192.0.2.10")
    monkeypatch.setenv("PGSERVICE", "live")
    monkeypatch.setattr(dev_cleanup, "_run", lambda cmd, **kw: seen.update(kw) or "")
    dev_cleanup._psql("postgres://localhost/postgres", "select 1")
    assert not {"PGHOSTADDR", "PGSERVICE"} & set(seen["env"]) and "PATH" in seen["env"]


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_commits_only_a_removed_worktree_holds_get_a_branch(tmp_path):
    def git(where, *args):
        who = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
        return dev_cleanup._run(["git", "-C", str(where), *who, *args]).strip()

    main, tree = tmp_path / "main", tmp_path / "tree"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, "commit", "-q", "--allow-empty", "-m", "one")
    git(main, "worktree", "add", "-q", "--detach", str(tree))
    assert dev_cleanup.keep_detached_commits(str(main), str(tree), "s") == ""  # main has it
    git(tree, "commit", "-q", "--allow-empty", "-m", "only here")
    only = git(tree, "rev-parse", "HEAD")
    branch = dev_cleanup.keep_detached_commits(str(main), str(tree), "20270105-1200")
    assert branch.startswith("kept/tree-") and git(main, "rev-parse", branch) == only
    assert dev_cleanup.keep_detached_commits(str(main), str(main), "s") == ""
    # One whose folder is gone already: git still knows its commit.
    gone = tmp_path / "gone"
    git(main, "worktree", "add", "-q", "--detach", str(gone))
    git(gone, "commit", "-q", "--allow-empty", "-m", "also only here")
    lost = git(gone, "rev-parse", "HEAD")
    shutil.rmtree(gone)
    branch = dev_cleanup.keep_detached_commits(str(main), str(gone), "s")
    assert git(main, "rev-parse", branch) == lost


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_a_kept_worktree_whose_folder_is_gone_keeps_its_commits(tmp_path, monkeypatch):
    """Stand-in SIR-604, SIR-658: the closing prune forgot it, --keep or not."""

    def git(where, *args):
        who = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
        return dev_cleanup._run(["git", "-C", str(where), *who, *args]).strip()

    main, tree = tmp_path / "main", tmp_path / "b067-money"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    git(main, "commit", "-q", "--allow-empty", "-m", "one")
    git(main, "worktree", "add", "-q", "--detach", str(tree))
    git(tree, "commit", "-q", "--allow-empty", "-m", "only here")
    only = git(tree, "rev-parse", "HEAD")
    shutil.rmtree(tree)
    monkeypatch.setattr(dev_cleanup, "_psql", lambda url, sql: "")
    monkeypatch.setattr(dev_cleanup.pathlib.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        "sys.argv", ["dev_cleanup", "--apply", "--keep", "b067", "--here", str(main)]
    )
    assert dev_cleanup.main() == 0
    assert only in git(main, "for-each-ref", "--format=%(objectname)", "refs/heads/kept")


def test_the_routine_is_written_down_for_every_release():
    text = (_PATH.parents[1] / "docs" / "claude" / "development.md").read_text()
    assert "scripts/dev_cleanup.py --apply" in text


def test_a_name_that_is_not_plain_is_never_dropped():
    names = ['x" ; drop database "hoa', "Hoa_Mixed", "test_hoa_old"]
    assert dev_cleanup.databases_to_drop(names, [], also=tuple(names[:2])) == ["test_hoa_old"]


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
