"""regression/ids/*.yaml: every line is one the ID tool (regression/run.py Ids) reads.

A line the tool's pattern does not match (for example a two-digit "MAN-54")
is silently ignored by the loader, so its check would be issued a second
number on the next run. No database needed.
"""

from __future__ import annotations

import json
import re

import pytest
import yaml

from regression import run

FILES = sorted(run.IDS.glob("*.yaml"))


def test_there_is_an_ids_file_per_stage():
    assert {path.stem for path in FILES} >= set(run.PREFIX)


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_line_matches_the_tool_pattern(path):
    prefix = run.PREFIX[path.stem]
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[:2] == [
        f"# Stable check IDs for the {path.stem} stage (regression/run.py). Append-only: never",
        "# renumber or reuse an ID. Renamed a check? Edit its key here to keep its ID.",
    ]
    high = run._HIGH.match(lines[2])
    assert high, f"{path.name}: line 3 must be '# highest issued: {prefix}-NNN'"
    assert lines[2] == f"# highest issued: {prefix}-{int(high.group(1)):03d}"
    numbers, keys = [], []
    for number, line in enumerate(lines[3:], start=4):
        match = run._LINE.match(line)
        assert match, f"{path.name}:{number} is not read by the ID tool: {line!r}"
        rid = match.group(1)
        assert rid.startswith(prefix + "-"), f"{path.name}:{number}: wrong prefix {rid}"
        assert rid == f"{prefix}-{int(rid.split('-')[1]):03d}", f"{path.name}:{number}: {rid}"
        numbers.append(int(rid.split("-")[1]))
        keys.append(json.loads(match.group(2)))
    assert len(numbers) == len(set(numbers)), f"{path.name}: a number is issued twice"
    assert len(keys) == len(set(keys)), f"{path.name}: a check has two numbers"
    assert not numbers or int(high.group(1)) >= max(numbers)


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_the_loader_reads_every_line(path):
    entries = sum(1 for line in path.read_text(encoding="utf-8").splitlines()[3:] if line)
    ids = run.Ids(path.stem)
    assert len(ids.by_key) == entries


def test_every_manual_check_has_an_id():
    checks = yaml.safe_load((run.HERE / "manual.yaml").read_text(encoding="utf-8"))
    ids = run.Ids("manual")
    missing = [check["key"] for check in checks if check["key"] not in ids.by_key]
    assert not missing, f"issue IDs for these manual checks: {missing}"


def test_new_ids_are_zero_padded(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "IDS", tmp_path)
    (tmp_path / "manual.yaml").write_text(
        '# highest issued: MAN-009\nMAN-009: "old"\n', encoding="utf-8"
    )
    ids = run.Ids("manual")
    assert ids.get("old") == "MAN-009"
    assert ids.get("new") == "MAN-010"
    ids.save()
    assert re.search(r"^MAN-010: \"new\"$", (tmp_path / "manual.yaml").read_text(), re.M)


def test_no_id_file_holds_anything_shaped_like_a_service_key():
    """GitHub push protection rejects key-shaped strings; parametrised tests must label
    fake keys with ids= so their node ids never carry one (0.48.0)."""
    import re
    from pathlib import Path

    pattern = re.compile(r"\b(?:sk|rk|pk|whsec)_(?:live|test)_[A-Za-z0-9]{8,}")
    for path in (Path(__file__).resolve().parents[1] / "ids").glob("*.yaml"):
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name


class _StrictLoader(yaml.SafeLoader):
    """A safe loader that refuses a key written twice in one mapping (C-7 of
    the 0.91.0 review: YAML keeps the last one silently)."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _value in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _strict_load(text: str):
    return yaml.load(text, Loader=_StrictLoader)  # noqa: S506  # nosec B506 - a SafeLoader subclass


def _list_problems(name: str, text: str, required: tuple[str, ...], either=()) -> list[str]:
    """Problems reading one list-of-entries YAML file: it loads (no duplicate
    keys), is a list, each entry a mapping with ``required`` (and one of
    ``either`` when given)."""
    try:
        items = _strict_load(text) or []
    except yaml.YAMLError as exc:
        return [f"{name}: {' '.join(str(exc).split())[:200]}"]
    if not isinstance(items, list):
        return [f"{name}: not a list of entries"]
    problems = []
    for n, item in enumerate(items, 1):
        if not isinstance(item, dict):
            problems.append(
                f"{name}: entry {n} is not a mapping ({type(item).__name__}: {item!r:.60})"
            )
            continue
        for key in required:
            if not item.get(key):
                problems.append(f"{name}: entry {n} has no {key}")
        if either and not any(item.get(k) for k in either):
            label = str(item.get(required[0]) or "")[:60] if required else ""
            problems.append(f"{name}: entry {n} ({label}): no {' or '.join(either)}")
    return problems


def test_every_catalogue_file_loads_and_each_feature_says_what_covers_it():
    # 0.91.0 integration: gaps_089.yaml had a bare quote inside a quoted string
    # from 0.89.0 to 0.90.0, so the catalogue (report, guards) could not load it.
    problems = []
    for path in sorted((run.HERE / "catalogue").glob("*.yaml")):
        problems += _list_problems(
            path.name, path.read_text(encoding="utf-8"), ("feature",), ("match", "checks")
        )
    assert not problems, "\n".join(problems)


def test_manual_yaml_loads_and_each_check_has_a_key_and_says_what_to_check():
    path = run.HERE / "manual.yaml"
    problems = _list_problems(path.name, path.read_text(encoding="utf-8"), ("key", "check"))
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("- feature: a\n  match: x\n  match: y\n", "duplicate key 'match'"),
        ("- just a string\n", "entry 1 is not a mapping"),
        ("feature: a\n", "not a list"),
        ("- feature: a\n", "no match or checks"),
    ],
)
def test_the_catalogue_check_names_each_problem(text, said):
    problems = _list_problems("t.yaml", text, ("feature",), ("match", "checks"))
    assert any(said in p for p in problems), problems
