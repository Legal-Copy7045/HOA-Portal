"""The persona community (B083, owner 2026-12-07): one deterministic,
fictional Oak Creek Farms with a named person for every role and every
configuration that changes what the portal does.

Everyone is set up through the community services (as ``SYSTEM``, the way the
register import and the board's own pages record them), never by switching a
rule, authorization or MFA off. Every persona with a login has an
authenticator app enrolled and a password, and the scenarios sign them in
through the real sign-in pages (password, then the app's code): see
:func:`sign_in`. One login (``unenrolled``) has no second factor yet, to
prove such a login can only enroll.

The world is built once per test module and rolled back at its end
(``regression/scenarios/conftest.py``); every test runs in a savepoint inside
it, so a scenario may change anything.

Persona keys are stable: the coverage report (``matrix.py``) and the stage's
check names use them. Add a persona here and in ``PERSONAS`` together.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from unittest import mock

from django.urls import reverse
from django.utils import timezone

PASSWORD = "persona suite only 2026 horse"  # nosec B105 - fictional test-only password
PHONE_NUMBER = "+12155550199"  # fictional (555 exchange)
PHONE_CODE = "482913"  # what the fake Verify provider accepts (tests only)
MONTHLY_CENTS = 25_000


@dataclass(frozen=True)
class Spec:
    key: str
    label: str
    group: str  # board | staff | committee | owner | household | other
    login: bool = True


# Every persona, in the order the coverage report shows them.
PERSONAS: tuple[Spec, ...] = (
    Spec("president", "Board president (owns a home)", "board"),
    Spec("treasurer", "Treasurer (owns a home)", "board"),
    Spec("secretary", "Secretary (owns a home)", "board"),
    Spec("director", "Board member, no office (owns a home)", "board"),
    Spec("manager", "Community manager (management company)", "staff"),
    Spec("auditor", "Auditor (read-only)", "staff"),
    Spec("sysadmin", "System administrator", "staff"),
    Spec("arc_reviewer", "ARC committee member (owns a home)", "committee"),
    Spec("committee_chair", "Committee chair (owns a home)", "committee"),
    Spec("committee_member", "Committee member, same committee (owns a home)", "committee"),
    Spec("other_committee", "Member of another committee (owns a home)", "committee"),
    Spec("sole_owner", "Sole owner, notices by email", "owner"),
    Spec("joint_a", "Joint owner A (both joint)", "owner"),
    Spec("joint_b", "Joint owner B (both joint)", "owner"),
    Spec("mixed_sole", "Co-owner recorded as sole (mixed record)", "owner"),
    Spec("mixed_joint", "Co-owner recorded as joint (mixed record)", "owner"),
    Spec("two_lots", "Owner of two homes", "owner"),
    Spec(
        "sole_no_login",
        "Co-owner recorded as sole, no login (a board member joined as joint today)",
        "owner",
        login=False,
    ),
    Spec("phone_only", "Homeowner who signs in with text-message codes only (D164)", "owner"),
    Spec("paper_owner", "Owner on paper mail only (has a login)", "owner"),
    Spec("paper_no_login", "Owner on paper mail, no login", "owner", login=False),
    Spec("autopay_owner", "Owner on automatic payments", "owner"),
    Spec("credit_owner", "Owner with a credit balance", "owner"),
    Spec("arrears_owner", "Owner in arrears, collection case open", "owner"),
    Spec("buyer", "New owner after a sale", "owner"),
    Spec("former_owner", "Former owner (sold)", "other"),
    Spec("tenant", "Tenant", "household"),
    Spec("authorized", "Authorized contact (household)", "household"),
    Spec("view_only", "View-only contact (household)", "household"),
    Spec("household_no_login", "Household member without a login", "household", login=False),
    Spec("unenrolled", "Invited login, no second factor yet", "other"),
    Spec("vendor", "Vendor (onboarding form, no login)", "other", login=False),
    Spec("anonymous", "Not signed in", "other", login=False),
)
KEYS = tuple(s.key for s in PERSONAS)
BY_KEY = {s.key: s for s in PERSONAS}
BOARD = ("president", "treasurer", "secretary", "director")
STAFF = ("manager", "auditor", "sysadmin")
# People on the deed of a current home (each has a home of their own).
OWNERS = (
    *BOARD,
    "arc_reviewer",
    "committee_chair",
    "committee_member",
    "other_committee",
    "sole_owner",
    "joint_a",
    "joint_b",
    "mixed_sole",
    "mixed_joint",
    "two_lots",
    "sole_no_login",
    "phone_only",
    "paper_owner",
    "paper_no_login",
    "autopay_owner",
    "credit_owner",
    "arrears_owner",
    "buyer",
)
LOGINS = tuple(s.key for s in PERSONAS if s.login)
# Each persona's role groups (core.policy), as the world records them: what
# mutate.py uses to pick who lacks or holds a permission without a database.
# test_access.py::test_the_persona_groups_match_the_roles_the_portal_computes
# keeps this honest.
_OWNER = frozenset({"owner"})
GROUPS: dict[str, frozenset[str]] = {
    **{
        k: frozenset({"owner", "board"})
        for k in ("president", "treasurer", "secretary", "director")
    },
    "manager": frozenset({"manager"}),
    "auditor": frozenset({"auditor"}),
    "sysadmin": frozenset({"sysadmin"}),
    "arc_reviewer": frozenset({"owner", "arc_reviewer"}),
    **{
        k: frozenset({"owner", "committee_member"})
        for k in ("committee_chair", "committee_member", "other_committee")
    },
    **dict.fromkeys(
        (
            "sole_owner",
            "joint_a",
            "joint_b",
            "mixed_sole",
            "mixed_joint",
            "two_lots",
            "sole_no_login",
            "phone_only",
            "paper_owner",
            "paper_no_login",
            "autopay_owner",
            "credit_owner",
            "arrears_owner",
            "buyer",
        ),
        _OWNER,
    ),
    "former_owner": frozenset({"former_owner"}),
    "tenant": frozenset({"tenant"}),
    "authorized": frozenset({"authorized_contact"}),
    "view_only": frozenset({"view_only_contact"}),
    "household_no_login": frozenset({"authorized_contact"}),
    "unenrolled": frozenset(),
    "vendor": frozenset(),
    "anonymous": frozenset(),
}
OWNER_LOGINS = tuple(k for k in OWNERS if BY_KEY[k].login)
# Official notices (D44, D55): every owner with a login chose email except the
# paper owner; owners without a login never answered, so they get paper.
PAPER_OWNERS = ("paper_owner", *(k for k in OWNERS if not BY_KEY[k].login))
EMAIL_OWNERS = tuple(k for k in OWNERS if k not in PAPER_OWNERS)


@dataclass
class Persona:
    key: str
    label: str
    person: object | None = None
    user: object | None = None
    secret: str = ""  # the authenticator app's TOTP secret
    lots: list = field(default_factory=list)
    phone: bool = False  # signs in with text-message codes (D164)

    @property
    def email(self) -> str:
        return self.user.email if self.user else (self.person.email if self.person else "")

    @property
    def lot(self):
        return self.lots[0] if self.lots else None


@dataclass
class World:
    personas: dict[str, Persona]
    lots: dict[str, object]
    committees: dict[str, object]
    extra: dict = field(default_factory=dict)
    # When the build was done (conftest.py: scenarios after midnight run then).
    ready: datetime.datetime | None = None

    def __getitem__(self, key: str) -> Persona:
        return self.personas[key]

    def user(self, key: str):
        return self.personas[key].user


def email_of(key: str) -> str:
    return f"{key.replace('_', '.')}@persona.example.com"


def _days_ago(n: int) -> datetime.date:
    return timezone.localdate() - datetime.timedelta(days=n)


def build() -> World:
    """The persona community. Deterministic apart from database ids, the
    TOTP secrets and today's date."""
    with (
        mock.patch("accounts.tasks.send_invitation.defer"),
        mock.patch("community.tasks.notify_board.defer"),
    ):
        return _build()


def _build() -> World:
    from allauth.mfa.totp.internal.auth import TOTP, generate_totp_secret

    from accounts.models import User
    from community import services
    from community.models import (
        AppointedBy,
        ContactKind,
        Lot,
        Office,
        OwnershipType,
        Person,
        Role,
        RoleAssignment,
        SeatType,
    )
    from core.models import FeatureSetting
    from core.policy import SYSTEM
    from core.scoping import system_access

    for key in ("paper_invitations", "vendor_onboarding", "autopay"):
        FeatureSetting.objects.get_or_create(key=key, defaults={"enabled": True})
    services.set_rule(
        key="dues.monthly_cents", value=str(MONTHLY_CENTS), citation="Decl. 8.1", actor=SYSTEM
    )
    services.set_rule(key="dues.due_day", value="1", citation="Decl. 8.2", actor=SYSTEM)
    services.set_rule(key="vote.quorum_percent", value="20", citation="Bylaws 2.6", actor=SYSTEM)
    services.set_rule(key="vote.pass_percent", value="51", citation="Decl. 14", actor=SYSTEM)

    lot_names = (
        "president",
        "treasurer",
        "secretary",
        "director",
        "arc_reviewer",
        "committee_chair",
        "committee_member",
        "other_committee",
        "sole_owner",
        "joint",
        "mixed",
        "two_lots_1",
        "two_lots_2",
        "paper_owner",
        "paper_no_login",
        "autopay_owner",
        "credit_owner",
        "arrears_owner",
        "sold",
        "demo_join",
        "phone_only",
    )
    lots = {}
    for number, name in enumerate(lot_names, start=101):
        lots[name] = Lot.objects.create(
            number=number, street_address=f"{number} Persona Lane (fictional)"
        )

    personas: dict[str, Persona] = {}

    def person(key: str, *, login: bool = True, mfa: bool = True) -> Persona:
        spec = BY_KEY[key]
        user = None
        secret = ""  # nosec B105 - no TOTP secret yet
        if login:
            user = User.objects.create(email=email_of(key))
            user.set_password(PASSWORD)
            user.save()
            if mfa:
                secret = generate_totp_secret()
                TOTP.activate(user, secret)
        p = Person.objects.create(
            display_name=spec.label.split(" (")[0].replace(",", "") + f" [{key}]",
            email=email_of(key),
            user=user,
        )
        personas[key] = Persona(key, spec.label, p, user, secret)
        return personas[key]

    def own(key: str, lot_name: str, kind: str = OwnershipType.SOLE, start: int = 400):
        p = personas[key]
        services.record_ownership(
            person=p.person,
            lot=lots[lot_name],
            start_date=_days_ago(start),
            ownership_type=kind,
            actor=SYSTEM,
        )
        p.lots.append(lots[lot_name])

    # Board: four seats, three offices.
    for key in BOARD:
        person(key)
        own(key, key)
        services.record_board_seat(
            person=personas[key].person,
            seat_type=SeatType.OWNER_ELECTED,
            term_start=_days_ago(300),
            actor=SYSTEM,
        )
    for key, office in (
        ("president", Office.PRESIDENT),
        ("treasurer", Office.TREASURER),
        ("secretary", Office.SECRETARY),
    ):
        services.record_office(
            person=personas[key].person, office=office, start_date=_days_ago(290), actor=SYSTEM
        )

    # Staff.
    for key, role in (
        ("manager", Role.MANAGER),
        ("auditor", Role.AUDITOR),
        ("sysadmin", Role.SYSADMIN),
    ):
        person(key)
        if role == Role.SYSADMIN:
            # A sysadmin is nominated and approved by two board members; the
            # world records the outcome directly, as make_member does.
            with system_access("persona world: sysadmin"):
                RoleAssignment.objects.create(
                    person=personas[key].person, role=role, start_date=_days_ago(100)
                )
        else:
            services.grant_role(
                person=personas[key].person,
                role=role,
                start_date=_days_ago(100),
                appointed_by=AppointedBy.BOARD,
                actor=SYSTEM,
            )

    # ARC committee member (the ARC reviewer role) and two committees.
    person("arc_reviewer")
    own("arc_reviewer", "arc_reviewer")
    services.grant_role(
        person=personas["arc_reviewer"].person,
        role=Role.ARC_REVIEWER,
        start_date=_days_ago(100),
        appointed_by=AppointedBy.BOARD,
        actor=SYSTEM,
    )
    from governance import services as governance
    from governance.models import CommitteeKind, CommitteeRole

    landscaping = governance.create_committee(
        name="Landscaping committee (persona)",
        purpose="Entrance beds",
        actor=personas["president"].user,
    )
    social = governance.create_committee(
        name="Social committee (persona)", purpose="Events", actor=personas["president"].user
    )
    with system_access("persona world: committee kind"):
        type(social).objects.filter(pk=social.pk).update(kind=CommitteeKind.SOCIAL)
        social.refresh_from_db()
    for key, committee, role in (
        ("committee_chair", landscaping, CommitteeRole.CHAIR),
        ("committee_member", landscaping, CommitteeRole.MEMBER),
        ("other_committee", social, CommitteeRole.MEMBER),
    ):
        person(key)
        own(key, key)
        governance.appoint_committee_member(
            committee, person=personas[key].person, role=role, actor=personas["president"].user
        )

    # Owners.
    person("sole_owner")
    own("sole_owner", "sole_owner")
    person("joint_a")
    person("joint_b")
    own("joint_a", "joint", OwnershipType.JOINT)
    own("joint_b", "joint", OwnershipType.JOINT)
    # The mixed record (owner 2026-12-07): one co-owner on the deed recorded
    # as sole, the other as joint, as a register import or a later deed
    # change can leave it.
    person("mixed_sole")
    person("mixed_joint")
    own("mixed_sole", "mixed", OwnershipType.SOLE)
    own("mixed_joint", "mixed", OwnershipType.JOINT, start=200)
    person("two_lots")
    own("two_lots", "two_lots_1")
    own("two_lots", "two_lots_2")
    # The owner's case of 2026-12-07 (the demo's "make me owner"): a long-time
    # owner recorded as sole, without a login, and a board member added to
    # the deed as joint owner today.
    person("sole_no_login", login=False)
    own("sole_no_login", "demo_join", start=700)
    own("director", "demo_join", OwnershipType.JOINT, start=0)
    # Text-message codes only (D164, homeowners only): phone codes switched on by
    # the board, a confirmed number (fictional 555 exchange), no passkey or app.
    from accounts.models import PhoneSignIn
    from core import features

    features.set_feature("phone_signin", True, actor=SYSTEM)
    person("phone_only", mfa=False)
    own("phone_only", "phone_only")
    with system_access("persona world: phone sign-in"):
        PhoneSignIn.objects.create(
            user=personas["phone_only"].user,
            number=PHONE_NUMBER,
            usable_from=timezone.now(),
            last_verified_at=timezone.now(),
        )
    personas["phone_only"].phone = True
    person("paper_owner")
    own("paper_owner", "paper_owner")
    person("paper_no_login", login=False)
    own("paper_no_login", "paper_no_login")
    person("autopay_owner")
    own("autopay_owner", "autopay_owner")
    person("credit_owner")
    own("credit_owner", "credit_owner")
    person("arrears_owner")
    own("arrears_owner", "arrears_owner")

    # A sale: the former owner sold to the buyer 30 days ago.
    person("former_owner")
    own("former_owner", "sold", start=900)
    # Their notice choice, made while they owned the home (read-only after the sale).
    services.record_notice_choice(user=personas["former_owner"].user, consent=True)
    person("buyer")
    services.transfer_lot(
        lots["sold"],
        new_owners=[personas["buyer"].person],
        transfer_date=_days_ago(30),
        contribution={"method": "exempt", "exemption": "other", "exemption_reason": "Persona"},
        actor=SYSTEM,
    )
    personas["buyer"].lots.append(lots["sold"])
    personas["former_owner"].lots.append(lots["sold"])

    # Household: contacts on the sole owner's and the joint owners' accounts.
    from community.models import Account

    def account(lot_name):
        with system_access("persona world: account"):
            return Account.objects.get(lot=lots[lot_name], closed_on__isnull=True)

    for key, lot_name, kind, login in (
        ("tenant", "sole_owner", ContactKind.TENANT, True),
        ("authorized", "joint", ContactKind.AUTHORIZED, True),
        ("view_only", "joint", ContactKind.VIEW_ONLY, True),
        ("household_no_login", "two_lots_1", ContactKind.AUTHORIZED, False),
    ):
        person(key, login=login)
        services.add_account_contact(
            account(lot_name),
            person=personas[key].person,
            kind=kind,
            start_date=_days_ago(60),
            actor=SYSTEM,
        )
        personas[key].lots.append(lots[lot_name])

    # An invited login that never enrolled a second factor.
    person("unenrolled", mfa=False)
    personas["vendor"] = Persona("vendor", BY_KEY["vendor"].label)
    personas["anonymous"] = Persona("anonymous", BY_KEY["anonymous"].label)

    # Notice consent (D44): everyone with a login says "by email" except the
    # paper owner, who chose post; people without a login never answered.
    for key, p in personas.items():
        if p.user is None or key in ("unenrolled", "former_owner"):
            continue
        services.record_notice_choice(user=p.user, consent=key != "paper_owner")

    # Money: one month's charge on every home, then the configurations.
    _money(personas, lots)
    _autopay(personas["autopay_owner"], account("autopay_owner"))
    return World(
        personas=personas,
        lots=lots,
        committees={"landscaping": landscaping, "social": social},
    )


def _money(personas, lots) -> None:
    """Last month's assessment on every home; everyone but the arrears owner
    and the credit owner pays it; the credit owner paid double; the arrears
    owner owes three months and has a collection case open."""
    from community import services as community
    from core.policy import SYSTEM
    from ledger import services as ledger
    from ledger.models import EntryKind

    today = timezone.localdate()
    first = today.replace(day=1)
    months = []
    day = first
    for _ in range(3):
        day = (day - datetime.timedelta(days=1)).replace(day=1)
        months.append(day)
    months.reverse()
    for month in months:
        ledger.post_monthly_assessments(year=month.year, month=month.month, actor=SYSTEM)
    from community.models import Lot
    from core.scoping import system_access

    with system_access("persona world: lots"):
        every = list(Lot.objects.all())
    payers = [lot for lot in every if lot.pk != lots["arrears_owner"].pk]
    for lot in payers:
        cents = MONTHLY_CENTS * len(months)
        if lot.pk == lots["credit_owner"].pk:
            cents += MONTHLY_CENTS  # a month paid twice: a credit balance
        ledger.record_payment(
            lot=lot,
            amount_cents=cents,
            received_on=today - datetime.timedelta(days=2),
            method="check",
            reference=f"PERSONA-{lot.number}",
            actor=SYSTEM,
        )
    community.set_rule(
        key="late_fee.cents", value="2500", citation="Board resolution (persona)", actor=SYSTEM
    )
    ledger.post_charge(
        lot=lots["arrears_owner"],
        kind=EntryKind.LATE_FEE,
        amount_cents=2_500,
        description="Late fee (persona)",
        actor=SYSTEM,
    )
    ledger.open_case(
        lot=lots["arrears_owner"], notes="Persona arrears", actor=personas["treasurer"].user
    )


def _autopay(p: Persona, account) -> None:
    """Automatic monthly payments on: the set-up record the hosted Stripe page
    starts from, then the enrollment the return from Stripe records
    (``payments.autopay._enrol``, with the card's display details only)."""
    from core.scoping import system_access
    from payments import autopay
    from payments.models import AutopaySetup, SetupState

    with system_access("persona world: autopay"):
        setup = AutopaySetup.objects.create(
            nonce=f"persona-autopay-{p.lot.pk}",
            lot=p.lot,
            account=account,
            person=p.person,
            user=p.user,
            method_type="card",
            customer_id=f"cus_persona{p.lot.pk}",
            livemode=False,
            state=SetupState.OPEN,
            expires_at=timezone.now() + datetime.timedelta(hours=1),
        )
        autopay._enrol(
            setup,
            {
                "payment_method_id": f"pm_persona{p.lot.pk}",
                "method_type": "card",
                "funding": "debit",
                "brand": "visa",
                "last4": "4242",
            },
        )


# --- Signing in ----------------------------------------------------------------------------


_ADDRESS = iter(range(1, 10**9))


def sign_in(client, persona: Persona):
    """Sign ``persona`` in through the real pages: the password, then the
    authenticator app's current code (D5, D6: never password-only). Each
    client gets its own address so the sign-in rate limits are per persona.
    Returns the client."""
    from allauth.mfa.totp.internal.auth import format_hotp_value, hotp_value

    if persona.user is None:
        return client
    n = next(_ADDRESS)
    client.defaults["REMOTE_ADDR"] = f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}"
    if persona.phone:
        return _phone_code(client, persona)
    response = client.post(
        reverse("account_login"), {"login": persona.user.email, "password": PASSWORD}
    )
    assert response.status_code == 302, f"{persona.key}: password step {response.status_code}"
    if not persona.secret:
        return client  # no second factor: the session may only enroll
    assert response["Location"] == reverse("mfa_authenticate"), persona.key
    import time

    code = format_hotp_value(hotp_value(persona.secret, int(time.time()) // 30))
    response = client.post(reverse("mfa_authenticate"), {"code": code})
    assert response.status_code == 302, f"{persona.key}: code step {response.status_code}"
    assert client.session.get("_auth_user_id") == str(persona.user.pk), persona.key
    return client


class FakeVerify:
    """Twilio Verify without the network (as accounts/tests/test_phone_signin.py):
    ``PHONE_CODE`` passes; nothing is sent anywhere."""

    name = "fake"
    available = True

    def start(self, to, channel):
        self.sent = (to, channel)

    def check(self, to, code):
        return code == PHONE_CODE

    def lookup(self, number, *, last_verified=None):
        from accounts.twilio_verify import LineCheck

        return LineCheck(True)

    def check_service(self):
        return True


def _phone_code(client, persona: Persona):
    """Sign-in with a text code (D164): the password, then send and enter the
    code, with the Verify provider faked for the whole sign-in."""
    from unittest import mock

    from accounts import phone_signin

    with mock.patch.object(phone_signin, "provider", lambda: FakeVerify()):
        response = client.post(
            reverse("account_login"), {"login": persona.user.email, "password": PASSWORD}
        )
        assert response["Location"] == reverse("mfa_phone_authenticate"), persona.key
        client.post(reverse("mfa_phone_authenticate"), {"action": "send", "channel": "sms"})
        client.post(reverse("mfa_phone_authenticate"), {"action": "verify", "code": PHONE_CODE})
    assert client.session.get("_auth_user_id") == str(persona.user.pk), persona.key
    return client
