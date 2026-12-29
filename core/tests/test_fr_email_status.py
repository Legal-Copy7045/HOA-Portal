"""Full review 1228 (reviewer 6), O4: with no email service set up at all, System
status and the Setup guide's Server and email step said "Outgoing email: OK".

They now say "Not set up yet", and "Save and next" on that step does not count it as
done. The health check itself stays green: a brand-new portal emails nobody about it
and the outside monitor does not turn red. Fictional data only."""

import pytest
from django.urls import reverse

from community import setup
from community.tests.factories import LotFactory, make_member
from core import credentials, health

pytestmark = pytest.mark.django_db

REAL = "core.email.RedirectingBackend"


@pytest.fixture
def new_server(settings):
    """A real server's email settings with nothing entered yet (the tests' own
    memory outbox counts as set up: nothing leaves the machine)."""
    settings.EMAIL_BACKEND = REAL
    settings.EMAIL_TRANSPORT_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    settings.EMAIL_HOST = "localhost"
    health.clear("email")
    return settings


def _email_row():
    return next(r for r in health.run_checks() if r.key == "email")


def test_o4_no_email_service_reads_not_set_up(new_server):
    assert credentials.sending_method() == "smtp"
    assert not credentials.method_configured("smtp")
    assert not credentials.method_configured("smtp2go") and not credentials.method_configured("ses")
    assert not health.email_set_up()
    ok, detail = health._email()
    assert detail.startswith("Not set up yet: no email service is connected")
    assert "No send failures" not in detail
    # Chosen: words, not a failing check (nobody is paged on a new portal).
    assert ok
    row = _email_row()
    assert row.ok and row.waiting


def test_o4_a_mail_server_from_the_environment_reads_ok(new_server):
    new_server.EMAIL_HOST = "mail.example.org"
    assert health.email_set_up()
    row = _email_row()
    assert row.ok and not row.waiting
    assert row.detail == "No send failures in the last day"


def test_o4_the_tests_own_outbox_counts_as_set_up():
    assert health.email_set_up()
    assert not _email_row().waiting


def test_o4_the_setup_step_says_so_and_is_not_done(client, new_server):
    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    client.force_login(board)
    setup.start_run(actor=board)
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    line = page.split('data-testid="setup-email-line"')[1].split("</p>")[0]
    assert "Not set up yet" in line and ">OK<" not in line
    assert "no email service is connected" in line

    run = setup.record_step("server", actor=board)
    assert setup.step_states(run)["server"] == "completed"  # the click is kept
    assert setup.data_states(run)["server"] == "skipped"  # but it is not done
    new_server.EMAIL_HOST = "mail.example.org"
    assert setup.data_states(run)["server"] == "completed"
    page = client.get(reverse("setup_step", args=["server"])).content.decode()
    line = page.split('data-testid="setup-email-line"')[1].split("</p>")[0]
    assert ">OK<" in line and "Not set up yet" not in line


def test_o4_system_status_marks_the_row_as_waiting(client, new_server):
    admin = make_member(roles=["sysadmin"])
    client.force_login(admin)
    page = client.get(reverse("sysadmin_area", args=["health"])).content.decode()
    row = page.split('id="check-email"')[1].split("</li>")[0]
    assert 'data-testid="check-waiting"' in row
    assert "Not set up yet" in row
    # A warning, not a failure: no red mark and no "Clear" button.
    assert "tone-warning" in row and "tone-danger" not in row and "clear_check" not in row
