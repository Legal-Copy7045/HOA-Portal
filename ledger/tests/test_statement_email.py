"""The monthly statement email (D42): who gets it, once per account and
month, what it says, the attached PDF, the autopay hook and the audit."""

import datetime
import sys
import types
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from audit.actions import ACTIONS
from audit.models import AuditEvent
from community import services as community
from community.models import Account, ContactProfile, Person
from community.tests.factories import LotFactory, make_member
from core.policy import SYSTEM
from core.scoping import system_access
from ledger import services, statement_email
from ledger.models import StatementEmail

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()
YEAR, MONTH = TODAY.year, TODAY.month
DUES = 4500


@pytest.fixture(autouse=True)
def run_queued_task(monkeypatch):
    """Run the queued statement task at once instead of through the worker."""
    from ledger import tasks

    monkeypatch.setattr(
        tasks.send_statement_emails,
        "defer",
        lambda **kw: statement_email.send_monthly_statements(**kw),
    )


@pytest.fixture
def w():
    board = make_member(board=True)
    community.set_rule(key="dues.monthly_cents", value=str(DUES), citation="Decl §6", actor=SYSTEM)
    lot, other_lot = LotFactory(), LotFactory()
    owner = make_member(lots=[lot])
    neighbor = make_member(lots=[other_lot])
    # 0.88.0 (owner 2026-12-08): only those who chose email get the statement
    # email, so the people here chose it.
    for user in (owner, neighbor):
        _set_pref(user, True)
    return {
        "board": board,
        "lot": lot,
        "other_lot": other_lot,
        "owner": owner,
        "neighbor": neighbor,
        "account": _account(lot),
    }


def _account(lot):
    with system_access("t"):
        return Account.objects.get(lot=lot, closed_on__isnull=True)


def _person(user):
    with system_access("t"):
        return Person.objects.get(user=user)


def _contact(w, kind, *, email: bool = True):
    user = make_member()
    community.add_account_contact(w["account"], person=_person(user), kind=kind, actor=SYSTEM)
    if email:
        _set_pref(user, True)
    return user


def _set_pref(user, on: bool):
    """The one delivery choice (0.86.0): email, or mail (no statement email;
    since 0.88.0 whatever the paper statements setting)."""
    with system_access("t"):
        profile, _ = ContactProfile.objects.get_or_create(person=_person(user))
        profile.electronic_notice_consent = on
        profile.consent_changed_at = timezone.now()
        profile.save()


def recipients_for(w):
    from ledger.statement_email import recipients

    return [r.email for r in recipients(w["account"]) if r.email == w["owner"].email]


def _post(capture):
    with capture(execute=True):
        services.post_monthly_assessments(year=YEAR, month=MONTH, actor=SYSTEM)


def _to(mail, user):
    return [m for m in mail if m.to == [user.email]]


def test_the_statement_email_waits_for_the_email_choice(w):
    """0.88.0 (owner 2026-12-08): never answered means paper, not the email
    (D42's "email until they choose" is gone)."""
    from community.services import delivery_choice, statement_by_email, statement_by_post

    unanswered = make_member(lots=[LotFactory()])
    with system_access("t"):
        profile = ContactProfile.objects.get_or_create(person=_person(unanswered))[0]
        person = _person(unanswered)
    assert delivery_choice(profile) == "" and not statement_by_email(person, profile)
    assert statement_by_post(person, profile)
    # The separate statement choices are gone (folded into the one choice).
    from django.db import connection

    with connection.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'community_contactprofile' "
            "AND column_name IN ('statement_emails', 'statement_paper')"
        )
        assert cur.fetchall() == []


def test_owner_gets_the_statement_with_pdf_amount_and_links(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    _post(django_capture_on_commit_callbacks)
    [msg] = _to(mailoutbox, w["owner"])
    month = datetime.date(YEAR, MONTH, 1).strftime("%B")
    assert msg.subject.endswith(f"Your {month} assessment statement")
    assert w["lot"].street_address in msg.body
    assert "Amount due now: $45.00" in msg.body
    assert "Please pay $45.00 by" in msg.body
    assert reverse("my_account") in msg.body and reverse("my_profile") in msg.body
    assert "you chose email for notices, statements and letters" in msg.body
    assert "token" not in msg.body.lower()
    [(name, content, mime)] = msg.attachments
    assert name == f"statement-{YEAR:04d}-{MONTH:02d}.pdf" and mime == "application/pdf"
    assert content.startswith(b"%PDF")
    # The file name carries no names, lot numbers or addresses.
    # (the date part is removed first: "statement-2026-12.pdf" holds a 12 in December)
    import re as _re

    bare = _re.sub(r"\d{4}-\d{2}", "", name)
    assert w["owner"].email.split("@")[0] not in name and str(w["lot"].number) not in bare


def test_attachment_is_the_current_accounts_statement(w, mailoutbox, monkeypatch):
    seen = []

    def fake_pdf(lot, **kw):
        seen.append((lot.pk, kw))
        return b"%PDF-fake"

    monkeypatch.setattr(services, "statement_pdf", fake_pdf)
    statement_email.send_for_account(w["account"], year=YEAR, month=MONTH)
    # services.statement_pdf is the current owners' account only (D33-acctfix-1).
    assert seen == [(w["lot"].pk, {})]
    assert mailoutbox[0].attachments[0][1] == b"%PDF-fake"


def test_only_people_who_see_the_balance_get_it(w, mailoutbox, django_capture_on_commit_callbacks):
    authorized = _contact(w, "authorized")
    view_only = _contact(w, "view_only")
    tenant = _contact(w, "tenant")
    _post(django_capture_on_commit_callbacks)
    assert _to(mailoutbox, authorized) and _to(mailoutbox, view_only)
    assert not _to(mailoutbox, tenant)
    # Another home's owner gets only their own home's statement.
    [theirs] = _to(mailoutbox, w["neighbor"])
    assert w["other_lot"].street_address in theirs.body
    assert w["lot"].street_address not in theirs.body
    # The view-only contact is not offered a pay link (they cannot pay).
    assert "Pay online" not in _to(mailoutbox, view_only)[0].body


def test_former_owners_never_get_it(w, mailoutbox, django_capture_on_commit_callbacks):
    buyer = make_member()
    community.transfer_lot(
        w["lot"],
        new_owners=[_person(buyer)],
        transfer_date=TODAY - datetime.timedelta(days=3),
        actor=w["board"],
    )
    _set_pref(buyer, True)  # 0.88.0: the statement email only with the email choice
    _post(django_capture_on_commit_callbacks)
    # The monthly statement email: never to a former owner (a former owner who
    # chose email and still owes gets the separate "Statement of your account").
    assert not [m for m in _to(mailoutbox, w["owner"]) if "assessment statement" in m.subject]
    assert _to(mailoutbox, buyer)


def test_an_account_sold_since_the_run_began_gets_nothing(w, mailoutbox):
    account = w["account"]  # read before the sale
    community.transfer_lot(
        account.lot,
        new_owners=[_person(make_member())],
        transfer_date=timezone.localdate(),
        actor=SYSTEM,
    )
    mailoutbox.clear()
    assert statement_email.send_for_account(account, year=YEAR, month=MONTH) == 0
    assert not mailoutbox
    from ledger.models import StatementEmail

    assert not StatementEmail.objects.unscoped("t").filter(account=account).exists()


def test_unticking_stops_it(w, mailoutbox, django_capture_on_commit_callbacks):
    _set_pref(w["owner"], False)
    _post(django_capture_on_commit_callbacks)
    assert not _to(mailoutbox, w["owner"])
    assert _to(mailoutbox, w["neighbor"])


def test_choosing_mail_on_my_profile_stops_the_statement_email(client, w):
    community.set_rule(
        key="statements.paper_frequency", value="monthly", citation="t", actor=SYSTEM
    )
    client.force_login(w["owner"])
    page = client.get(reverse("my_profile")).content.decode()
    assert "Email me a statement when the monthly assessment is charged" not in page
    assert 'data-testid="statement-follows-choice"' in page
    client.post(reverse("my_profile"), {"section": "notices", "choice": "post"})
    with system_access("t"):
        assert not recipients_for(w)
    client.post(reverse("my_profile"), {"section": "notices", "choice": "email"})
    with system_access("t"):
        assert w["owner"].email in recipients_for(w)


def test_once_per_account_per_month(w, mailoutbox, django_capture_on_commit_callbacks):
    _post(django_capture_on_commit_callbacks)
    first = len(mailoutbox)
    assert first >= 2
    _post(django_capture_on_commit_callbacks)  # the board posts again
    statement_email.send_monthly_statements(year=YEAR, month=MONTH)  # the task re-runs
    assert len(mailoutbox) == first
    with system_access("t"):
        assert StatementEmail.objects.filter(account=w["account"]).count() == 1


def test_prepaid_credit_wording(w, mailoutbox):
    services.record_payment(
        lot=w["lot"],
        amount_cents=10000,
        received_on=TODAY - datetime.timedelta(days=40),
        reference="pre-1",
        actor=w["board"],
    )
    services.post_monthly_assessments(year=YEAR, month=MONTH, actor=SYSTEM)
    statement_email.send_for_account(w["account"], year=YEAR, month=MONTH)
    [msg] = _to(mailoutbox, w["owner"])
    assert (
        "Nothing to pay: this month is covered by your prepaid credit "
        "(credit left after this month: $55.00)." in msg.body
    )
    assert "Amount due now: $0.00" in msg.body


def test_nothing_to_pay_wording(w, mailoutbox):
    # No charge for the month on this account and nothing owed.
    statement_email.send_for_account(w["account"], year=YEAR, month=MONTH)
    [msg] = _to(mailoutbox, w["owner"])
    assert "Nothing to pay." in msg.body and "prepaid" not in msg.body


def test_autopay_hook_is_used_when_present(w, mailoutbox, monkeypatch):
    module = types.ModuleType("payments.autopay")
    module.describe_for_statement = lambda account: f"Autopay will pay this ({account.pk})."
    monkeypatch.setitem(sys.modules, "payments.autopay", module)
    services.post_monthly_assessments(year=YEAR, month=MONTH, actor=SYSTEM)
    statement_email.send_for_account(w["account"], year=YEAR, month=MONTH)
    [msg] = _to(mailoutbox, w["owner"])
    assert f"Autopay will pay this ({w['account'].pk})." in msg.body
    assert "Please pay" not in msg.body


def test_autopay_stub_returns_none_without_the_module(w, monkeypatch):
    monkeypatch.setitem(sys.modules, "payments.autopay", None)  # import fails
    assert statement_email.autopay_line(w["account"]) is None


def test_audit_one_event_per_account_with_allowlisted_counts(w, django_capture_on_commit_callbacks):
    _contact(w, "authorized")
    _post(django_capture_on_commit_callbacks)
    events = list(AuditEvent.objects.filter(action="ledger.statement_emailed"))
    mine = [e for e in events if e.metadata.get("account_id") == w["account"].pk]
    assert len(mine) == 1
    assert mine[0].metadata == {
        "account_id": w["account"].pk,
        "period": f"{YEAR:04d}-{MONTH:02d}",
        "recipients": 2,
    }
    assert set(mine[0].metadata) <= ACTIONS["ledger.statement_emailed"].metadata_fields
    assert "@" not in str(mine[0].metadata)


def test_one_bad_address_never_stops_the_rest(w, mailoutbox, monkeypatch):
    from django.core.mail import EmailMessage

    real = EmailMessage.send
    calls = []

    def flaky(self, *a, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("smtp down")
        return real(self, *a, **kw)

    authorized = _contact(w, "authorized")
    monkeypatch.setattr(EmailMessage, "send", flaky)
    sent = statement_email.send_for_account(w["account"], year=YEAR, month=MONTH)
    assert sent == 1 and len(mailoutbox) == 1
    assert mailoutbox[0].to[0] in {w["owner"].email, authorized.email}


def test_a_statement_that_failed_ends_the_run_as_failed_and_only_it_is_sent_again(
    w, mailoutbox, monkeypatch
):
    """D-FAILED-WORK: the run goes on past one home, then ends as failed so that it is run
    again; the homes that have theirs get nothing twice."""
    from ledger.tasks import send_statement_emails

    make_member(lots=[LotFactory()])
    real, broken = statement_email.send_for_account, [w["account"].pk]

    def flaky(account, **kw):
        if account.pk in broken:
            raise OSError("no file store")
        return real(account, **kw)

    monkeypatch.setattr(statement_email, "send_for_account", flaky)
    with pytest.raises(RuntimeError, match="1 part"):
        send_statement_emails(YEAR, MONTH)
    before = len(mailoutbox)
    assert w["owner"].email not in [a for m in mailoutbox for a in m.to]
    broken.clear()
    send_statement_emails(YEAR, MONTH)
    new = mailoutbox[before:]
    assert w["owner"].email in [a for m in new for a in m.to]
    assert not {a for m in new for a in m.to} & {a for m in mailoutbox[:before] for a in m.to}


def test_a_home_whose_every_statement_email_was_refused_is_told_to_the_board(w, monkeypatch):
    """D-FAILED-WORK: it counts as sent for the month, so no run repeats it: a person looks."""
    from core import failed_work
    from core.models import FailedWork
    from ledger.tasks import send_statement_emails

    monkeypatch.setattr(
        "django.core.mail.message.EmailMessage.send", mock.Mock(side_effect=OSError("refused"))
    )
    send_statement_emails(YEAR, MONTH)
    send_statement_emails(YEAR, MONTH)  # nothing new
    row = FailedWork.objects.get()
    assert (row.state, row.count) == (FailedWork.State.OPEN, 2)  # homes
    work = failed_work.work_of(row)
    assert work.urgent and "Sends" in work.do and not failed_work.can_run(row)
    failed_work.collect_checks(timezone.now())  # no health check ends it: a person does
    assert FailedWork.objects.get().state == FailedWork.State.OPEN


# --- 0.86.0 release review B1: the footer follows the one delivery choice ---------------


def test_an_email_chooser_is_told_where_to_change_the_one_choice(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    _post(django_capture_on_commit_callbacks)
    [msg] = _to(mailoutbox, w["owner"])
    assert '"Notices, statements and letters" on My profile' in msg.body
    assert reverse("my_profile") + "#notices" in msg.body
    assert "Until the association mails statements" not in msg.body


def test_a_mail_chooser_gets_no_statement_email_whatever_the_setting(
    w, mailoutbox, django_capture_on_commit_callbacks
):
    """0.88.0 (owner 2026-12-08): "If the HO hasn't opted into email, then we
    should mail everything, including statements". The mail chooser and the
    neighbor who never chose get no statement email (both get paper); 0.86.0's
    "Until the association mails statements, we email yours" is gone."""
    with system_access("t"):
        profile, _ = ContactProfile.objects.get_or_create(person=_person(w["owner"]))
        profile.electronic_notice_consent = False
        profile.consent_changed_at = timezone.now()
        profile.save()
    _post(django_capture_on_commit_callbacks)
    assert _to(mailoutbox, w["owner"]) == []
    assert not hasattr(statement_email, "CHOSE_MAIL_LINE")


REMOVED_BOXES = ("Email me a statement", "Also mail me a paper statement", "uncheck it there")


def test_no_email_or_page_names_the_removed_statement_boxes():
    """The two statement boxes were folded into the one choice (D183): no
    product code, template or email text may still send people to them."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[2]
    skip = {".venv", ".git", "node_modules", "regression", "docs", "static", "media"}
    bad = []
    for top in sorted(p for p in root.iterdir() if p.is_dir() and p.name not in skip):
        for path in [*top.rglob("*.py"), *top.rglob("*.html"), *top.rglob("*.txt")]:
            rel = path.relative_to(root).as_posix()
            if "/tests/" in rel or "/migrations/" in rel:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            bad += [f"{rel}: {box}" for box in REMOVED_BOXES if box in text]
    assert not bad, bad


def test_a_login_with_no_way_in_yet_reads_the_words_for_someone_without_one(w):
    """#411 SIR-503: as on the mailed statement, which gives that home a pay code."""
    from allauth.mfa.models import Authenticator

    from ledger.statement_email import recipients

    owner = w["owner"]
    Authenticator.objects.filter(user=owner).delete()
    (found,) = recipients(w["account"])
    assert found.email == owner.email and not found.has_login and found.may_pay
    Authenticator.objects.create(user=owner, type=Authenticator.Type.WEBAUTHN, data={})
    (found,) = recipients(w["account"])
    assert found.has_login
