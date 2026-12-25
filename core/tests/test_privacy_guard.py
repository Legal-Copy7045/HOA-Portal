"""The privacy guard's private terms (owner 2026-12-18): only exact real values are denied.

A term in PRIVACY_DENYLIST that also matches made-up test data (an email, phone, UUID or
street shape) is a format, not a real value: it is left out with a warning naming only its
number, so made-up test fixtures never hold back a release again (0.119.0 term #9, 0.130.0
term #7). Exact terms still fail the check.
"""

import importlib.util
import os
import subprocess  # nosec B404 - runs git and the guard in a temporary repository
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / ".github" / "scripts" / "privacy_guard.py"


def _load():
    spec = importlib.util.spec_from_file_location("privacy_guard_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load()

# Made-up stand-ins: an "exact real value" the owner might list, and formats that caught fixtures.
EXACT = "Quillfeather Orchard"
FORMATS = [
    r"[\w.+-]+@[\w-]+\.\w+",  # any email
    r"\d{3}[-. ]\d{3}[-. ]\d{4}",  # any phone number
    r"\d{3}-\d{4}",  # any short phone number
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",  # any UUID
    r"\d+ \w+ (Lane|Court|Road|Street)",  # any street address
    r"lot \d+",  # any lot number
    r"(\w\w:){5}\w\w",  # any MAC address
    r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}",  # any IP address
    r"-?\d+\.\d{5,}",  # any coordinate
]
TRIPPED = [
    # The lines that held back the 0.119.0 and 0.130.0 tags.
    'URL = "https://ping.example.org/TESTONLY-11111111-2222-3333-4444-555555555555"',
    "I'm Morgan at 12 Hillcrest Lane, lot 14, morgan@example.org or 555-201-3344: fence?",
]


def test_an_exact_term_is_checked(monkeypatch):
    monkeypatch.setenv("PRIVACY_DENYLIST", EXACT)
    (rule,) = guard.denylist()
    assert rule.search(f"lives at {EXACT.lower()}")


def test_every_format_is_left_out_with_a_warning_naming_only_its_number(monkeypatch, capsys):
    monkeypatch.setenv("PRIVACY_DENYLIST", "\n".join(FORMATS))
    rules = guard.denylist()
    assert len(rules) == len(FORMATS)
    out = capsys.readouterr().out
    for n, term in enumerate(FORMATS, 1):
        assert f"term #{n} matches many different made-up values" in out
        assert term not in out  # the term itself is never printed
    for line in TRIPPED:
        assert not any(rule.search(line) for rule in rules)


def test_numbers_stay_those_of_the_owners_list(monkeypatch, capsys):
    terms = ["# a comment", EXACT, "", r"\d{3}-\d{4}", "(unclosed", "Zebrawood Hollow"]
    monkeypatch.setenv("PRIVACY_DENYLIST", "\n".join(terms))
    rules = guard.denylist()
    assert len(rules) == 4  # comments and blank lines don't count
    assert rules[0].search(EXACT) and rules[3].search("zebrawood hollow")
    assert not rules[1].search("555-0142") and not rules[2].search("(unclosed")
    out = capsys.readouterr().out
    assert "term #2 matches many different made-up values" in out
    assert "term #3 isn't a valid regular expression" in out


def test_an_exact_term_inside_a_made_up_value_is_still_checked(monkeypatch, capsys):
    # Aikido PR 216: a real value that is also part of a fixture (a name in a made-up email, a
    # street in a made-up address) always matches the same text: an exact value, not a format.
    terms = ["Morgan", "Hillcrest", "Hillcrest Lane", "555-0142", r"Steven?", r"Hillcrest\s+Lane"]
    monkeypatch.setenv("PRIVACY_DENYLIST", "\n".join(terms))
    rules = guard.denylist()
    assert "made-up values" not in capsys.readouterr().out
    assert all(rule.pattern != guard.NEVER.pattern for rule in rules)
    assert rules[0].search("morgan@example.org") and rules[3].search("call 555-0142")


def test_a_term_that_matches_everything_is_a_format(monkeypatch):
    monkeypatch.setenv("PRIVACY_DENYLIST", "x*")
    (rule,) = guard.denylist()
    assert rule is guard.NEVER


def test_made_up_data_is_reserved_or_random():
    first, second = guard.made_up(), guard.made_up()
    assert first != second  # fresh random UUIDs, MAC addresses and tokens each run
    assert all(EXACT.lower() not in sample.lower() for sample in first)


def _repo(tmp_path, text):
    env = {
        "PATH": os.environ["PATH"],
        # A runner's own Python (actions/setup-python on Bruce) finds libpython only
        # through LD_LIBRARY_PATH: without it the guard never starts (exit 127).
        **{k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ},
        "HOME": str(tmp_path),
        "GIT_AUTHOR_NAME": "Casey",
        "GIT_AUTHOR_EMAIL": "1+casey@users.noreply.github.com",
        "GIT_COMMITTER_NAME": "Casey",
        "GIT_COMMITTER_EMAIL": "1+casey@users.noreply.github.com",
    }
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True, env=env)  # noqa: S603, S607  # nosec B603 B607
    (tmp_path / "fixture.py").write_text(text)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True, env=env)  # noqa: S603, S607  # nosec B603 B607
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-qm", "x"], check=True, env=env)  # noqa: S603, S607  # nosec B603 B607
    return env


def _run(tmp_path, env, terms):
    env = {
        **env,
        "PRIVACY_DENYLIST": "\n".join(terms),
        "PRIVACY_DENYLIST_REQUIRED": "1",
        "HEAD": "HEAD",
    }
    return subprocess.run(  # noqa: S603  # nosec B603
        [sys.executable, str(SCRIPT)], cwd=tmp_path, env=env, capture_output=True, text=True
    )


def test_made_up_fixtures_pass_main_even_when_every_term_is_a_format(tmp_path):
    env = _repo(tmp_path, "\n".join(TRIPPED) + "\n")
    result = _run(tmp_path, env, FORMATS)
    assert result.returncode == 0, result.stdout
    assert "isn't available" not in result.stdout  # a list of formats is still a list


def test_a_list_of_only_comments_is_missing_on_main(tmp_path):
    # Aikido PR 216: comments and blank lines are no list at all.
    env = _repo(tmp_path, "nothing private\n")
    result = _run(tmp_path, env, ["# only a comment", ""])
    assert result.returncode == 1
    assert "PRIVACY_DENYLIST isn't available" in result.stdout


def test_an_exact_real_value_still_fails_main_without_repeating_it(tmp_path):
    env = _repo(tmp_path, f"owner = '{EXACT}'\n")
    result = _run(tmp_path, env, [*FORMATS, EXACT])
    assert result.returncode == 1
    assert f"private term #{len(FORMATS) + 1}" in result.stdout
    assert EXACT not in result.stdout


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("fictional \u00e9 x.txt", "owner = '{}'\n"),
        ("fictional-notes.txt", "++ a list item\nowner = '{}'\n"),
        ("fictional-page.txt", "one page\x0cowner = '{}'\n"),
    ],
    ids=["non_ascii_and_a_space", "a_line_like_a_header", "after_a_form_feed"],
)
def test_no_added_line_escapes_the_patch_reader(tmp_path, name, text):
    """Stand-in SIR-001 and SIR-511: git ends a spaced path with a tab, and
    an added line may itself look like a file header."""
    env = _repo(tmp_path, "nothing private\n")

    def git(*args):
        return subprocess.run(  # noqa: S603  # nosec B603 B607
            ["git", "-C", str(tmp_path), *args],  # noqa: S607
            check=True,
            env=env,
            capture_output=True,
            text=True,
        ).stdout.strip()

    base = git("rev-parse", "HEAD")
    (tmp_path / name).write_text(text.format(EXACT))
    git("add", ".")
    git("commit", "-qm", "add")
    git("rm", "-q", name)
    git("commit", "-qm", "rm")
    result = _run(tmp_path, {**env, "BASE": base}, [*FORMATS, EXACT])
    assert result.returncode == 1, result.stdout


def test_an_attribute_never_hides_added_lines(tmp_path):
    """Release 0.158 review (#457 EXP-004): "-diff" makes git call a file binary."""
    env = _repo(tmp_path, "nothing private\n")

    def git(*args):
        return subprocess.run(  # noqa: S603  # nosec B603 B607
            ["git", "-C", str(tmp_path), *args],  # noqa: S607
            check=True,
            env=env,
            capture_output=True,
            text=True,
        ).stdout.strip()

    base = git("rev-parse", "HEAD")
    (tmp_path / ".gitattributes").write_text("*.txt -diff\n")
    (tmp_path / "fictional.txt").write_text(f"owner = '{EXACT}'\n")
    git("add", ".")
    git("commit", "-qm", "add")
    git("rm", "-q", "fictional.txt")
    git("commit", "-qm", "rm")
    result = _run(tmp_path, {**env, "BASE": base}, [*FORMATS, EXACT])
    assert result.returncode == 1, result.stdout


def test_the_bytes_of_a_picture_are_not_read_as_words(tmp_path):
    """Stand-in SIR-3509: they match a short term by chance."""
    env = _repo(tmp_path, "nothing private\n")

    def git(*args):
        return subprocess.run(  # noqa: S603  # nosec B603 B607
            ["git", "-C", str(tmp_path), *args],  # noqa: S607
            check=True,
            env=env,
            capture_output=True,
            text=True,
        ).stdout.strip()

    base = git("rev-parse", "HEAD")
    (tmp_path / "fictional.woff2").write_bytes(b"wOF2\0\1" + EXACT.encode() + b"\0\n")
    git("add", ".")
    git("commit", "-qm", "add")
    result = _run(tmp_path, {**env, "BASE": base}, [*FORMATS, EXACT])
    assert result.returncode == 0, result.stdout


def test_a_quoted_patch_path_is_read(tmp_path):
    """CodeRabbit sweep (infra-ci-1): git quotes a path holding non-ASCII
    characters; its added lines are still checked, also when a later commit
    deletes them again."""
    assert guard.unquote_path('"b/fictional-\\303\\251.txt"') == "b/fictional-\u00e9.txt"
    assert guard.unquote_path("b/plain.txt") == "b/plain.txt"
    env = _repo(tmp_path, "nothing private\n")

    def git(*args):
        return subprocess.run(  # noqa: S603  # nosec B603 B607
            ["git", "-C", str(tmp_path), *args],  # noqa: S607
            check=True,
            env=env,
            capture_output=True,
            text=True,
        ).stdout.strip()

    base = git("rev-parse", "HEAD")
    odd = tmp_path / "fictional-\u00e9.txt"
    odd.write_text(f"owner = '{EXACT}'\n")
    git("add", ".")
    git("commit", "-qm", "add")
    git("rm", "-q", odd.name)
    git("commit", "-qm", "rm")
    result = _run(tmp_path, {**env, "BASE": base}, [*FORMATS, EXACT])
    assert result.returncode == 1, result.stdout
    assert EXACT not in result.stdout
