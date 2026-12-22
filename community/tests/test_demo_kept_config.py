"""A reseed keeps the board's configuration (D-RESEED): the dataset fills only
settings that are still unset, never switches a feature the board chose, and
with --kept-config leaves the security level and initial setup mode alone."""

from __future__ import annotations

import io

import pytest
from django.core.management import call_command

from community import demo, services
from community.models import CommunityProfile, GoverningRule
from core import features, security_level, setup_mode
from core.models import FeatureSetting, SecurityLevelChange
from core.policy import SYSTEM

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _migration_categories():
    """The books' standard categories come from a migration; a serialized-
    rollback test that ran earlier on the same worker flushes them (the
    project's pattern: ledger.books.funds.ensure_default_categories)."""
    from ledger.books import funds

    funds.ensure_default_categories()


def test_fill_rule_keeps_a_configured_value():
    services.set_rule(key="late_fee.cents", value="900", citation="Declaration §6.3", actor=SYSTEM)
    assert demo.fill_rule("late_fee.cents", "600", "DEMO - replace") is False
    assert demo.fill_rule("late_fee.grace_days", "15", "DEMO - replace") is True
    rule = GoverningRule.objects.get(key="late_fee.cents")
    assert (rule.value, rule.citation) == ("900", "Declaration §6.3")
    assert GoverningRule.objects.get(key="late_fee.grace_days").value == "15"


def test_default_feature_respects_the_boards_choice_either_way():
    features.set_feature("reservations", False, actor=SYSTEM)
    assert demo.default_feature("reservations") is False
    assert demo.default_feature("bank_feeds") is True
    assert FeatureSetting.objects.get(key="reservations").enabled is False
    assert FeatureSetting.objects.get(key="bank_feeds").enabled is True


def test_unset_fields_offers_only_blank_or_default_fields():
    profile = CommunityProfile.get()
    profile.welcome_message = "The board's own welcome"
    profile.save()
    offered = demo.unset_fields(
        profile, {"welcome_message": "demo", "arc_form_return_to": "demo address"}
    )
    assert offered == {"arc_form_return_to": "demo address"}


def test_blank_with_kept_config_leaves_setup_mode_as_kept(settings):
    settings.SEED_DEMO_ALLOWED = True
    setup_mode.start(reason="fresh install")
    setup_mode.mark_complete_for_demo()  # the board finished setting up
    call_command("seed_demo", dataset="blank", kept_config=True, stdout=io.StringIO())
    assert not setup_mode.on()


# Re-runs the whole demo seed (D-CI-HALF): on a pull request only when demo code changes.
@pytest.mark.demo_rebuild
def test_oak_creek_with_kept_config_does_not_clobber_kept_settings(settings):
    settings.SEED_DEMO_ALLOWED = True
    # What keep_config import put back before the seed.
    security_level.set_initial(security_level.LOW)
    setup_mode.start(reason="fresh install")
    levels = SecurityLevelChange.objects.count()
    features.set_feature("reservations", False, actor=SYSTEM)
    services.set_rule(key="vote.quorum_percent", value="30", citation="Bylaws §3.6", actor=SYSTEM)
    services.update_letter_settings(letterhead="The Board's Letterhead", actor=SYSTEM)

    call_command("seed_demo", dataset="oak_creek", kept_config=True, stdout=io.StringIO())

    assert security_level.current() == security_level.LOW
    assert SecurityLevelChange.objects.count() == levels
    assert setup_mode.on()
    assert FeatureSetting.objects.get(key="reservations").enabled is False
    assert GoverningRule.objects.get(key="dues.monthly_cents").value == "4500"  # the dataset's
    rule = GoverningRule.objects.get(key="vote.quorum_percent")
    assert (rule.value, rule.citation) == ("30", "Bylaws §3.6")
    profile = CommunityProfile.get()
    assert profile.letterhead == "The Board's Letterhead"
    # What was unset the dataset still fills in.
    assert profile.remit_to.startswith("Oak Creek Farms HOA (demo)")
    assert GoverningRule.objects.get(key="late_fee.cents").value == "600"
    assert FeatureSetting.objects.get(key="bank_feeds").enabled is True


@pytest.mark.parametrize("dataset", ["fresh_start", "blank"])
def test_a_dataset_without_books_gets_a_standard_chart(settings, dataset):
    from ledger.models_chart import ChartAccount

    settings.SEED_DEMO_ALLOWED = True
    call_command("seed_demo", dataset=dataset, stdout=io.StringIO())
    accounts = {a.label: a for a in ChartAccount.objects.filter(active=True)}
    assert accounts["1005 Operating bank account"].fund == "operating"
    assert accounts["1010 Reserve bank account"].fund == "reserve"
    assert accounts["7000 Reserve expenditures"].fund == "reserve"
    assert "4000 Assessment income" in accounts and "6100 Bank fees" in accounts


def test_a_kept_chart_is_left_alone(settings):
    from ledger import chart
    from ledger.models_chart import ChartAccount

    settings.SEED_DEMO_ALLOWED = True
    chart.claim("1990 Board's own suspense", kind="asset")
    before = ChartAccount.objects.count()
    assert demo.default_chart() is False
    assert ChartAccount.objects.count() == before
    assert not ChartAccount.objects.filter(number="1010").exists()
