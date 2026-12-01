"""CI runs the suite in parallel shards (`pytest --shard K/N`, conftest.py):
every test runs in exactly one shard."""

import pytest

from conftest import parse_shard, shard_items


def test_every_item_lands_in_exactly_one_shard():
    items = list(range(103))
    for n in (1, 3, 4):
        shards = [shard_items(items, k, n) for k in range(n)]
        assert sorted(x for s in shards for x in s) == items
        assert max(map(len, shards)) - min(map(len, shards)) <= 1


def test_shard_option_is_checked():
    assert parse_shard("") is None and parse_shard("2/4") == (2, 4)
    for bad in ("4/4", "x/4", "1", "-1/4"):
        with pytest.raises(pytest.UsageError):
            parse_shard(bad)


def test_ci_runs_every_shard():
    from pathlib import Path

    import yaml

    from core.tests.test_ci_local_runner import where

    ci = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    job = ci["jobs"]["test-shard"]
    shards = "${{ fromJSON(needs.changes.outputs.test_shards) }}"
    assert job["strategy"]["matrix"]["shard"] == shards
    pytest_step = next(s for s in job["steps"] if s.get("name") == "pytest")
    assert pytest_step["env"]["SHARD"] == "${{ matrix.shard }}"
    assert '--shard "$SHARD"' in pytest_step["run"]
    # Every shard list the workflow can choose covers every test once (D160).
    for own, local in ((True, ""), (False, "")):
        shards = where(own_branch=own, local_runner=local)["test_shards"]
        parsed = [parse_shard(s) for s in shards]
        assert sorted(k for k, _ in parsed) == list(range(len(shards)))
        assert {n for _, n in parsed} == {len(shards)}
    # The summary job keeps the "test" line and fails if any shard failed; the
    # required check is ci-result (D90), which needs both.
    assert ci["jobs"]["test"]["needs"] == ["changes", "test-shard"]
    assert {"test", "test-shard"} <= set(ci["jobs"]["ci-result"]["needs"])


def test_ci_result_runs_and_fails_on_a_draft():
    """0.56.0: a skipped required check counts as passed, so ci-result must never be
    skipped: on a draft it runs and fails, so auto-merge cannot merge a draft's run."""
    from pathlib import Path

    import yaml as _yaml

    ci = _yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    gate = ci["jobs"]["ci-result"]
    assert gate["if"] == "always()"
    step = gate["steps"][0]
    assert "pull_request.draft" in step["env"]["IS_DRAFT"]
    assert 'if [ "$IS_DRAFT" = "true" ]' in step["run"] and "exit 1" in step["run"]
