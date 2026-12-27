"""infra/cloudflare/apply.py and a domain that changed Cloudflare accounts
(D-CF-ACCOUNT): the plan is made for the one live zone, never for the one the
domain left, and refused when it can't tell; DNSSEC can be left alone. A fake
Cloudflare API: nothing here reaches the network."""

from __future__ import annotations

import json

import pytest

from core.tests.test_cloudflare_edge import ACCOUNT, TOKEN, ZONE, FakeCloudflare, cf_apply

OLD = {"id": "z0", "status": "moved", "account": {"id": "a0"}}
NEW = {"id": ZONE, "status": "active", "account": {"id": ACCOUNT}}


class TwoAccounts(FakeCloudflare):
    """The token sees the domain once per account; only the new one answers."""

    def __init__(self, zones, **kwargs):
        super().__init__(**kwargs)
        self.zones = zones

    def __call__(self, method, url, headers, body):
        status, payload = super().__call__(method, url, headers, body)
        if "/zones?name=" in url and status == 200:
            return 200, {"success": True, "result": self.zones}
        return status, payload


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", TOKEN)


def run(fake, *extra):
    args = ["--zone", "example.org", "--portal-host", "portal.example.org", *extra]
    return cf_apply.main(args, transport=fake)


def paths(fake):
    return [path for _method, path, _body in fake.calls]


@pytest.mark.parametrize("zones", [[OLD, NEW], [NEW, OLD]], ids=["old-first", "new-first"])
def test_the_account_the_domain_left_is_never_used(zones, capsys):
    fake = TwoAccounts(zones)
    assert run(fake, "--apply") == 0
    assert fake.writes()
    assert not [p for p in paths(fake) if "z0" in p or "a0" in p]


def test_two_live_accounts_are_refused_until_one_is_named(capsys):
    waiting = {"id": "z0", "status": "pending", "account": {"id": "a0"}}
    fake = TwoAccounts([waiting, NEW])
    assert run(fake, "--apply") == 1
    out = capsys.readouterr().out
    assert "name one with --account" in out
    assert "account a0: pending" in out and f"account {ACCOUNT}: active" in out
    assert fake.writes() == []

    assert run(fake, "--apply", "--account", ACCOUNT) == 0
    assert fake.writes()
    assert not [p for p in paths(fake) if "z0" in p]


@pytest.mark.parametrize(
    ("zones", "account", "words"),
    [
        ([NEW], "a9", "not found in that account"),
        ([OLD, NEW], "a0", "it left that account: leave out --account"),
        ([OLD], None, "which this token can't see"),
        ([], None, "not found"),
    ],
    ids=["other-account", "left-account-named", "only-the-left-one", "none"],
)
def test_no_zone_to_use_is_refused(zones, account, words, capsys):
    fake = TwoAccounts(zones)
    assert run(fake, "--apply", *(["--account", account] if account else [])) == 1
    assert words in capsys.readouterr().out
    assert fake.writes() == []


def test_a_cutover_uses_the_same_choice(capsys):
    fake = TwoAccounts([{**OLD, "status": "active"}, NEW])
    assert run(fake, "--cutover", "--tunnel", "prod", "--apply") == 1
    assert "name one with --account" in capsys.readouterr().out
    assert fake.writes() == []


def test_a_rollback_file_from_the_old_account_puts_nothing_back(tmp_path, capsys):
    saved = tmp_path / "rollback.json"
    saved.write_text(
        json.dumps(
            {
                "zone": "example.org",
                "zone_id": "z0",
                "account_id": "a0",
                "records": [{"name": "example.org", "type": "A", "content": "192.0.2.1"}],
            }
        )
    )
    fake = TwoAccounts([OLD, NEW])
    assert run(fake, "--rollback", str(saved), "--apply") == 1
    assert "written for another zone or account (account a0)" in capsys.readouterr().out
    assert fake.writes() == []


def test_dnssec_is_left_alone_only_when_asked(capsys):
    fake = FakeCloudflare()
    assert run(fake, "--leave-dnssec", "--apply") == 0
    assert "disabled; left as it is (--leave-dnssec)" in capsys.readouterr().out
    assert fake.dnssec == "disabled"
    assert not [p for _m, p in fake.writes() if p.endswith("/dnssec")]
    # Left off by choice is no drift: a check of the same run passes.
    assert run(fake, "--leave-dnssec", "--check") == 0

    assert run(fake, "--check") == 1
    assert run(fake, "--apply") == 0
    assert fake.dnssec == "pending"


@pytest.mark.parametrize("status", ["active", "pending"])
def test_dnssec_still_on_before_a_move_is_said(status, capsys):
    fake = FakeCloudflare(dnssec=status)
    assert run(fake, "--leave-dnssec") == 0
    out = capsys.readouterr().out
    assert f"{status}; left as it is (--leave-dnssec): before a move, turn it off" in out
    assert "DS record for the registrar" not in out
    assert fake.writes() == []


def test_turning_dnssec_on_during_its_removal_is_said(capsys):
    assert run(FakeCloudflare(dnssec="pending-disabled")) == 0
    assert "this cancels that" in capsys.readouterr().out


@pytest.mark.parametrize(
    "mode", [["--cutover", "--tunnel", "prod"], ["--rollback", "f.json"]], ids=["cutover", "back"]
)
def test_leave_dnssec_belongs_to_the_plan_run(mode, capsys):
    with pytest.raises(SystemExit):
        run(FakeCloudflare(), "--leave-dnssec", *mode)
    assert "belongs to the plan run" in capsys.readouterr().err
