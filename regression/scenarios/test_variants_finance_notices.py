"""Settings variants for finance, statements and notices (owner 2026-12-08:
"Make sure these scenarios, such as checks on/off, are covered in the
persona tests").

Each scenario walks a function under every declared state of the settings
that change it (matrix.VARIANTS), set through the real services by the
``variant`` fixture, and asserts the facts that follow: whether a check line,
an online line or an autopay line is there, who gets a letter, how many
approvals a notice needs. Facts, not tone (a wording pass is coming): the
assertions look for the short fixed phrases the code prints for each fact.
"""

from __future__ import annotations

import datetime
import io

import pytest
from django.urls import reverse
from django.utils import timezone

from regression.scenarios import variants

pytestmark = pytest.mark.django_db

# The check line (friendly wording, 0.86.0): "Paying by check?" beside online
# payment, "To pay, mail a check." (a slip's head "Pay by check:") when a check
# is the only way.
CHECK_LINES = ("Paying by check?", "To pay, mail a check.", "Pay by check:")
ONLINE_EMAIL = "The quickest way to pay is online"


def _has_check(text: str) -> bool:
    return any(line in text for line in CHECK_LINES)


AUTOPAY_WORDS = "autopay"


def _sys(reason="persona variants"):
    from core.scoping import system_access

    return system_access(reason)


def _checks_expected(variant) -> bool:
    """payments.accept_checks: yes always, no never, auto while online is off."""
    value = variant.get("rule:payments.accept_checks", "auto")
    online = variant.get("feature:online_payments", "off") == "on"
    return {"yes": True, "no": False}.get(value, not online)


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return " ".join(" ".join((page.extract_text() or "") for page in reader.pages).split())


def _owe(world, key, cents=7_500):
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    ledger.post_charge(
        lot=world[key].lot,
        kind=EntryKind.OTHER_CHARGE,
        amount_cents=cents,
        description="Key fob (persona)",
        actor=SYSTEM,
    )


# --- Sending a home's statement ------------------------------------------------------------


def _send_statement(world, lot_name="arrears_owner"):
    from ledger import statement_send

    return statement_send.send(
        world.lots[lot_name],
        channel=statement_send.CHOSEN,
        period=statement_send.CURRENT,
        actor=world.user("manager"),
    )


def _statement_email(effects, who="arrears_owner"):
    got = effects.emailed(who)
    assert len(got) == 1, f"{who}: {len(got)} statement emails"
    message = got[0]
    pdfs = [a for a in message.attachments if a[2] == "application/pdf"]
    assert len(pdfs) == 1, "the statement PDF is not attached"
    return message.body, _pdf_text(pdfs[0][1])


@pytest.mark.scenario("statements.send", persona="arrears_owner")
@variants.cases("statements.send", group=0)
def test_the_statement_says_how_to_pay_by_check_and_online(world, effects, variant):
    result = _send_statement(world)
    assert result["emailed"] == 1
    body, pdf = _statement_email(effects)
    checks = _checks_expected(variant)
    online = variant.on("feature:online_payments")
    # The amount owed is a fact on both.
    assert "Amount due now: $" in body
    assert _has_check(body) is checks, f"email check line, {variant}"
    assert _has_check(pdf) is checks, f"PDF check line, {variant}"
    if checks:
        from community.models import CommunityProfile

        assert CommunityProfile.get().legal_name in pdf, "the check's payee is not named"
    assert (ONLINE_EMAIL in body) is online, f"email online line, {variant}"
    assert (reverse("my_account") in body) is True  # the account link is always there
    if not online and not checks:
        assert "to arrange payment" in pdf, "no way to pay is given at all"
    assert effects.audit("ledger.statement_sent")


@pytest.mark.scenario("statements.send", persona="arrears_owner")
@variants.cases("statements.send", group=1)
def test_the_statement_offers_autopay_only_while_it_is_on(world, effects, variant):
    from payments.services import AUTOPAY_LINE

    _send_statement(world)
    body, pdf = _statement_email(effects)
    autopay = variant.on("feature:autopay")
    assert (AUTOPAY_LINE in body) is autopay, f"email autopay line, {variant}"
    assert ("Autopay:" in pdf) is autopay, f"PDF autopay line, {variant}"
    assert ONLINE_EMAIL in body


@pytest.mark.scenario("statements.send", persona="arrears_owner")
@variants.cases("statements.send", group=2)
def test_the_statement_goes_once_the_way_the_owner_chose(world, effects, variant):
    """One delivery choice (D183, owner 2026-12-08: "if they select email,
    they get email for everything"): email gets the statement email only,
    mail gets the paper letter only once the association mails statements
    (paper statements on); never both (statement_send.py)."""
    from community import services
    from core.policy import SYSTEM

    services.set_rule(
        key="statements.paper_frequency", value="monthly", citation="Persona", actor=SYSTEM
    )
    result = _send_statement(world)
    emails, letters = effects.emailed("arrears_owner"), effects.letters_for("arrears_owner")
    if variant["delivery"] == "email":
        assert len(emails) == 1 and not letters, f"{variant}: {len(emails)} emails, {len(letters)}"
        assert result["emailed"] == 1 and not result["mailing_id"]
    else:
        assert not emails and letters, f"{variant}: {len(emails)} emails, {len(letters)}"
        assert result["emailed"] == 0 and result["mailing_id"]


# --- Monthly paper statements --------------------------------------------------------------


def _paper_lots():
    from comms import paper_statements

    with _sys():
        period = paper_statements.current()
        if period is None:
            return None
        return {g["lot"].pk for g in paper_statements.recipients(period)}


@pytest.mark.scenario("statements.monthly_paper", persona="paper_no_login")
@variants.cases("statements.monthly_paper", group=0)
def test_paper_statements_run_only_when_the_board_chose_a_frequency(world, variant):
    """Since 0.88.0 paper statements are always on (owner 2026-12-08: without
    email consent, everything by mail); the setting is only how often."""
    from comms import paper_statements

    _owe(world, "paper_no_login")
    lots = _paper_lots()
    today = timezone.localdate()
    period = paper_statements.current()
    if variant["rule:statements.paper_frequency"] == "quarterly":
        assert period["key"] == f"{today:%Y}-Q{(today.month - 1) // 3 + 1}"
    else:
        assert period["key"] == f"{today:%Y-%m}"
    assert world.lots["paper_no_login"].pk in lots


@pytest.mark.scenario("statements.monthly_paper", persona="sole_no_login")
@variants.cases("statements.monthly_paper", group=1)
def test_paper_statements_go_to_homes_owing_or_every_paper_home(world, settings, variant):
    from community import services
    from core.policy import SYSTEM

    services.set_rule(
        key="statements.paper_frequency", value="monthly", citation="Persona", actor=SYSTEM
    )
    _owe(world, "paper_no_login")
    lots = _paper_lots()
    every = variant.on("rule:statements.paper_every_home")
    assert world.lots["paper_no_login"].pk in lots, "a paper home owing always gets one"
    assert (world.lots["demo_join"].pk in lots) is every, f"{variant}: a paper home in credit"
    assert world.lots["sole_owner"].pk not in lots, "an email home never gets paper"


@pytest.mark.scenario("statements.monthly_paper", persona="paper_no_login")
@variants.cases("statements.monthly_paper", group=2)
def test_the_paper_statement_letter_says_how_to_pay(world, variant):
    from comms import paper_statements

    body = paper_statements.body()
    checks, online = _checks_expected(variant), variant.on("feature:online_payments")
    assert _has_check(body) is checks, f"check line, {variant}"
    assert ("The quickest way to pay is online" in body) is online, f"online line, {variant}"
    assert paper_statements.BODY in body


@pytest.mark.scenario("statements.monthly_paper", persona="paper_no_login")
@variants.cases("statements.monthly_paper", group=3)
def test_the_paper_statement_letter_mentions_autopay_only_while_on(world, variant):
    from comms import paper_statements

    body = paper_statements.body()
    assert ("set up autopay" in body) is variant.on("feature:autopay"), str(variant)


@pytest.mark.scenario("statements.monthly_paper", persona="sole_no_login")
@variants.cases("statements.monthly_paper", group=4)
def test_one_owner_by_email_covers_the_homes_paper_statement(world, variant):
    """demo_join: the director takes statements by email, the co-owner without
    a login is on paper. With D174's rule the home's paper statement is not
    made; without it the co-owner gets one."""
    from community import services
    from core.policy import SYSTEM

    services.set_rule(
        key="statements.paper_frequency", value="monthly", citation="Persona", actor=SYSTEM
    )
    _owe(world, "sole_no_login")
    lots = _paper_lots()
    rule_on = variant.on("rule:notices.one_owner_by_email_is_enough")
    assert (world.lots["demo_join"].pk in lots) is (not rule_on), str(variant)


# --- Collection notices ------------------------------------------------------------------------


def _collection_letter(world, effects):
    from ledger import accounting
    from ledger.models import CollectionCase

    with _sys():
        case = CollectionCase.objects.get(lot=world.lots["arrears_owner"])
    data, _name = accounting.generate_case_letter(case, actor=world.user("manager"))
    assert effects.audit("ledger.notice_generated")
    return _pdf_text(data)


@pytest.mark.scenario("collections.letter", persona="arrears_owner")
@variants.cases("collections.letter", group=0)
def test_the_collection_notice_says_how_to_pay(world, effects, variant):
    text = _collection_letter(world, effects)
    checks = _checks_expected(variant)
    assert _has_check(text) is checks, f"check line, {variant}"
    online = variant.on("feature:online_payments")
    assert ("Pay online" in text or "Scan the code" in text) is online, f"online, {variant}"
    assert effects.emailed("arrears_owner"), "the email copy (D153) did not go"


@pytest.mark.scenario("collections.letter", persona="arrears_owner")
@variants.cases("collections.letter", group=1)
def test_the_collection_notice_offers_autopay_only_while_on(world, effects, variant):
    text = _collection_letter(world, effects)
    assert ("Autopay:" in text) is variant.on("feature:autopay"), str(variant)


@pytest.mark.scenario("collections.letter", persona="arrears_owner")
@variants.cases("collections.letter", group=2)
def test_the_collection_notice_gives_the_boards_days_to_pay(world, effects, variant):
    text = _collection_letter(world, effects)
    days = variant["rule:collections.notice_days"]
    assert f"({days})" in text, f"the notice does not give {days} days"


# --- Automatic payments ------------------------------------------------------------------------


@pytest.mark.scenario("autopay.state", persona="autopay_owner")
@variants.cases("autopay.state")
def test_my_account_shows_autopay_only_with_online_payments_and_autopay_on(world, variant):
    from payments import autopay

    usable = variant.on("feature:online_payments") and variant.on("feature:autopay")
    with _sys():
        mine = autopay.for_payer(world.user("autopay_owner"), world.lots["autopay_owner"])
        other = autopay.for_payer(world.user("sole_owner"), world.lots["sole_owner"])
        # The recorded state never changes with the switches.
        lot = world.lots["autopay_owner"]
        assert autopay.state(autopay._current_account(lot.pk).pk).status == "on"
    if usable:
        assert mine is not None and mine["status"] == "on", str(variant)
        assert other is not None and other["status"] == "off"
    else:
        assert mine is None and other is None, f"autopay shown while unusable, {variant}"


# --- Owner notices ----------------------------------------------------------------------------


def _drafted(world, by="manager"):
    from ledger import special_assessments

    sa = special_assessments.levy(
        title="Pond dredging (persona variants)",
        purpose="Dredge the stormwater pond.",
        total_cents=4_400,
        due_dates=[timezone.localdate() + datetime.timedelta(days=30)],
        resolution_ref="R-2026-21 (persona)",
        vote_ref="Owners' vote 2026-11 (persona)",
        actor=world.user("president"),
    )
    return sa, special_assessments.draft_notice(sa, actor=world.user(by))


def _approve(world, comm, by, background_worker):
    from comms import owner_comms

    with background_worker():
        return owner_comms.approve(comm, actor=world.user(by))


@pytest.mark.scenario("notice.special_assessment", persona="sole_owner")
@variants.cases("notice.special_assessment", group=0)
def test_the_notice_reaches_the_owner_the_way_they_chose(
    world, effects, background_worker, variant
):
    _sa, comm = _drafted(world)
    _approve(world, comm, "treasurer", background_worker)
    emailed, letters = effects.emailed("sole_owner"), effects.letters_for("sole_owner")
    if variant["delivery"] == "email":
        assert len(emailed) == 1 and not letters, f"{len(emailed)} emails, {len(letters)}"
        assert "Pond dredging" in emailed[0].subject + emailed[0].body
    else:
        assert letters and not emailed, f"{len(emailed)} emails, {len(letters)} letters"


@pytest.mark.scenario("notice.special_assessment", persona="sole_no_login")
@variants.cases("notice.special_assessment", group=1)
def test_the_co_owner_on_paper_gets_a_letter_unless_one_owner_by_email_covers_it(
    world, effects, background_worker, variant
):
    _sa, comm = _drafted(world)
    _approve(world, comm, "treasurer", background_worker)
    assert effects.emailed("director"), "the emailed co-owner of demo_join"
    covered = variant.on("rule:notices.one_owner_by_email_is_enough")
    assert bool(effects.letters_for("sole_no_login")) is (not covered), str(variant)
    # A home where nobody takes email gets its letter either way.
    assert effects.letters_for("paper_no_login")


@pytest.mark.scenario("notice.one_owner_rule", persona="sole_no_login")
@variants.cases("notice.one_owner_rule")
def test_the_one_owner_rule_reads_as_recorded_and_decides_the_letter(
    world, effects, background_worker, variant
):
    from comms import owner_comms

    on = variant.on("rule:notices.one_owner_by_email_is_enough")
    value, citation = owner_comms.one_owner_rule()
    assert value is on and citation, "the rule and its citation"
    _sa, comm = _drafted(world)
    _approve(world, comm, "secretary", background_worker)
    assert bool(effects.letters_for("sole_no_login")) is (not on), str(variant)


@pytest.mark.scenario("comms.approval", persona="treasurer")
@variants.cases("comms.approval", group=0)
def test_the_security_level_sets_how_many_board_members_approve(
    world, effects, background_worker, variant
):
    from comms import owner_comms

    _sa, comm = _drafted(world)
    st = _approve(world, comm, "treasurer", background_worker)
    if variant["security_level"] == "high":
        assert st.state == owner_comms.WAITING and st.need == 2, "High needs a second"
        assert not effects.emailed("sole_owner") and not effects.mailings
        st = _approve(world, comm, "director", background_worker)
    else:
        assert st.need == 1
    assert st.state == owner_comms.SENT, str(variant)
    assert effects.emailed("sole_owner") and effects.letters_for("paper_no_login")
    assert len(effects.audit("owner_comm.approved")) == st.need


@pytest.mark.scenario("comms.approval", persona="president")
@variants.cases("comms.approval", group=1)
def test_in_setup_mode_the_writer_approves_alone_with_a_fresh_check(
    world, as_, effects, background_worker, variant
):
    """D112: in initial setup mode one board member with a fresh second
    factor completes the step alone (recorded as approved alone); otherwise
    the writer never approves their own notice where the board asks for another
    member (at first it doesn't: D-ASK)."""
    from comms import owner_comms
    from core import approval_rules as ar

    ar._record(owner_comms.RULE, ar.APPROVERS, ar.OTHER, actor=None, how="persona")
    ar.forget()
    _sa, comm = _drafted(world, by="president")
    client = as_("president")  # signed in just now: a fresh second factor
    with background_worker():
        client.post(reverse("owner_communication_approve", args=[comm.pk]))
    st = owner_comms.status(comm)
    if variant["setup_mode"] == "on":
        assert st.state == owner_comms.SENT, "setup mode: one board member alone"
        approved = effects.audit("owner_comm.approved")
        assert approved and approved[-1].metadata.get("alone") is True
    else:
        assert st.state == owner_comms.WAITING, "the writer approved their own notice"
        assert not effects.audit("owner_comm.approved")
        assert not effects.mailings


# --- The pre-launch message hold ---------------------------------------------------------------------


def _send(*to):
    from django.core.mail import EmailMessage

    from core import email as core_email

    with core_email.mail_kind("notice"), core_email.mail_about("arc_decision", 7):
        EmailMessage("Persona notice", "Body", None, list(to)).send()


@pytest.mark.scenario("mail.prelaunch_hold", persona="sole_owner")
@variants.cases("mail.prelaunch_hold", group=0)
def test_owners_get_mail_unless_the_production_hold_is_on(world, as_, effects, variant):
    from comms.models import HeldMessage

    with _sys():
        before = HeldMessage.objects.count()
    _send(world["sole_owner"].email, world["president"].email)
    held = variant["mail_hold"] == "held"
    assert bool(effects.emailed("sole_owner")) is (not held), str(variant)
    assert effects.emailed("president"), "the board always gets mail"
    with _sys():
        assert HeldMessage.objects.count() == before + (1 if held else 0)


@pytest.mark.scenario("mail.prelaunch_hold", persona="president")
@variants.cases("mail.prelaunch_hold", group=1)
def test_opening_mail_always_needs_a_fresh_check(world, as_, effects, variant):
    """D178 (it may send what waited to the whole community): a fresh passkey or
    authenticator check in and out of setup mode. Without one the service
    refuses and nothing changes; on the pages, with the sign-in's check, the
    board member opens it."""
    from comms import mailhold, mailhold_release
    from comms.models import MailHold

    with pytest.raises(mailhold_release.ReleaseError, match="fresh check"):
        mailhold.switch_off(actor=world.user("president"))  # no request: not fresh
    with _sys():
        assert MailHold.get().on, "the hold opened without a fresh check"
    assert not effects.audit("comms.mail_hold_changed")
    variants.open_mail(as_("president"))
    with _sys():
        assert not MailHold.get().on
    assert effects.audit("comms.mail_hold_changed")
