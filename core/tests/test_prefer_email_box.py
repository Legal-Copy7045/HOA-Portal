"""The "Prefer to get these by email?" box and the short link (owner
2026-12-02): every mailed letter whose kind could have come by email ends
with a ruled box naming the short address (the portal's host without the
scheme or "www.", then /email) and a QR code of the full address; letters
that go by post whatever the owner chose have none. A mailed letter that
mentions the owner portal states its address. Fictional data only."""

from __future__ import annotations

import datetime
import io
import re
from pathlib import Path
from unittest import mock

import pytest
from django.urls import reverse

from arc.tests import test_arc
from comms import papermail
from comms.models import Mailing, MailingKind
from community import services as community
from community.models import CommunityProfile, ContactProfile, Person
from community.tests.factories import LotFactory, PersonFactory, days_ago, make_member
from core import pdf
from core.policy import SYSTEM
from core.qr import matrix
from core.scoping import system_access
from core.tests.pdftext import pdf_text
from core.tests.test_pdf_house_style import MAILED

pytestmark = pytest.mark.django_db

w = test_arc.w  # the ARC tests' fixture: a home, its owner, reviewers, a manager
submitted = test_arc.submitted

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://www.example.org"
SHORT = "example.org/email"
TITLE = pdf.PE_TITLE  # owner 2026-12-07: save the association money

# Every mailed-letter generator and the letter kinds it makes; each kind is
# classified "box" (PREFER_EMAIL_KINDS) or "no box" with its reason
# (POST_ONLY_KINDS) in core/pdf.py.
MODULE_KINDS = {
    "accounts/services.py": {"email_request"},
    "community/welcome_letter.py": {"welcome_after_sale"},
    "ledger/letters.py": {"statement", "delinquency_notice", "payment_plan"},
    "compliance/services.py": {"violation_notice"},
    "arc/services.py": {"arc_decision"},
    "ledger/books/tax.py": {"tax_form"},
    # Paper mail's placed letters: the kind follows the mailing
    # (papermail.prefer_email_kind); paper statements are ledger/letters.py's.
    "comms/papermail.py": {"meeting", "budget", "letter", "certified_letter", "delinquency_notice"},
}


@pytest.fixture
def base(settings):
    settings.PORTAL_BASE_URL = BASE
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    }
    profile = CommunityProfile.get()
    profile.legal_name = "Oak Creek Farms Homeowners Association"
    profile.letterhead = "Oak Creek Farms Homeowners Association\nc/o Example Management (demo)"
    profile.save()
    return settings


def _pages(data: bytes) -> list[str]:
    """Each page's text (pdf_text over that page's content stream)."""
    from pypdf import PdfReader

    out = []
    for page in PdfReader(io.BytesIO(data)).pages:
        raw = page.get_contents().get_data()
        out.append(pdf_text(raw))
    return out


def _has_box(data: bytes) -> bool:
    text = pdf_text(data)
    # A statement to a home where nobody has signed up asks for the email
    # address instead of the short link (owner 2026-12-20).
    return TITLE in text and (SHORT in text or "No account needed" in text)


def _box_after_signature(data: bytes) -> bool:
    """Owner request (0.90.0): the box comes below the letter, after its
    signature ("Sincerely,"), never above the letter's text."""
    text = " ".join(_pages(data))
    return text.index("Sincerely,") < text.index(TITLE)


# --- The one rule ---------------------------------------------------------------------------


NO_BOX = {
    # Mailed, but its one QR code is the activation code's (#664, D-LAUNCH-LETTER).
    "accounts/rollout.py",
    # Only the name and address over a document somebody asked for on paper or has to sign
    # (D-RIGHT-HOME); the document behind it says what it needs to.
    "comms/document_send.py",
}


def test_every_mailed_generator_is_classified_and_calls_the_helper():
    assert set(MODULE_KINDS) >= MAILED - NO_BOX, sorted(MAILED - NO_BOX - set(MODULE_KINDS))
    assert not set(MODULE_KINDS) & NO_BOX
    for rel, kinds in MODULE_KINDS.items():
        for kind in kinds:
            assert kind in pdf.PREFER_EMAIL_KINDS or kind in pdf.POST_ONLY_KINDS, (rel, kind)
        source = (ROOT / rel).read_text()
        assert re.search(r"prefer_email_(box|block|placed)\(", source), rel
    assert not set(pdf.PREFER_EMAIL_KINDS) & set(pdf.POST_ONLY_KINDS)
    assert all(reason.strip() for reason in pdf.POST_ONLY_KINDS.values())
    # The no-box letters named by the owner: collection notices, vendors, checks.
    for kind in ("delinquency_notice", "certified_letter", "work_order", "check"):
        assert not pdf.prefers_email(kind)


def test_an_unknown_kind_must_be_classified():
    with pytest.raises(ValueError, match="Classify"):
        pdf.prefers_email("something_new")


def test_every_paper_mail_kind_is_classified():
    for kind in MailingKind.values:
        mailing = Mailing(kind=kind, template_kind="", shared_values={})
        pdf.prefers_email(papermail.prefer_email_kind(mailing))  # raises if not classified
    assert papermail.prefer_email_kind(Mailing(kind=MailingKind.MEETING)) == "meeting"
    delinquency = Mailing(kind=MailingKind.TEMPLATE, template_kind="second", shared_values={})
    assert not pdf.prefers_email(papermail.prefer_email_kind(delinquency))


# --- The printed address and the QR code ----------------------------------------------------


@pytest.mark.parametrize(
    ("base_url", "printed"),
    [
        ("https://www.example.org", "example.org"),
        ("https://example.org", "example.org"),
        ("https://portal-dev.example.org", "portal-dev.example.org"),
        ("https://WWW.Example.org/", "example.org"),
    ],
)
def test_the_printed_address_drops_the_scheme_and_www(settings, base_url, printed):
    settings.PORTAL_BASE_URL = base_url.rstrip("/")
    assert pdf.portal_address() == printed
    assert pdf.prefer_email_address() == printed + "/email"
    assert pdf.prefer_email_url() == base_url.rstrip("/") + "/email"


def test_the_qr_code_encodes_the_full_https_address(base):
    box = pdf.prefer_email_block("statement")
    assert box.address == SHORT
    assert pdf.prefer_email_url() == "https://www.example.org/email"
    assert box.modules == matrix("https://www.example.org/email")
    assert pdf.prefer_email_block("delinquency_notice") is None


def test_the_box_uses_only_the_house_fonts_and_sizes(base):
    box = pdf.prefer_email_block("statement")
    ops = pdf._prefer_email_ops(box, pdf.MARGIN, 400, pdf.PAGE_W - 2 * pdf.MARGIN)
    fonts = re.findall(r"(/F\d+) ([\d.]+) Tf", "\n".join(ops))
    assert fonts and {f for f, _s in fonts} <= {"/F1", "/F2"}
    assert {float(s) for _f, s in fonts} == {pdf._TEXT["small"][1], float(pdf.SIZE), 12.5}
    # The address line: body size, bold; the title larger than the letter.
    assert ("/F2", str(pdf.SIZE)) in fonts and ("/F2", "12.5") in fonts
    # A heavy rule round it (obvious), no fill behind the text; nothing embedded.
    assert "1.6 w" in ops and "0.95 g" not in ops
    data = pdf.render([*pdf.letterhead(), ("para", "A letter."), *pdf.prefer_email_box("letter")])
    from pypdf import PdfReader

    page = PdfReader(io.BytesIO(data)).pages[0]
    for run in re.findall(r"(/F\d+) [\d.]+ Tf", page.get_contents().get_data().decode("latin-1")):
        assert run in {"/F1", "/F2", "/F3", "/F4"}
    assert b"/FontFile" not in data
    assert _has_box(data)


def test_the_box_never_splits_across_pages(base):
    paras = [*pdf.letterhead(), *pdf.paragraphs(["Fictional words. " * 40] * 9)]
    paras += pdf.prefer_email_box("letter")
    data = pdf.render(paras)
    pages = _pages(data)
    assert len(pages) == pdf.page_count(paras) >= 2
    with_box = [p for p in pages if TITLE in p]
    assert len(with_box) == 1 and SHORT in with_box[0]


# --- The letters ----------------------------------------------------------------------------


def _paper_owner(board, name="Paper Owner (demo)", street="7 Fictional Lane"):
    from core import features

    features.set_feature("paper_invitations", True, actor=board)
    person = community.record_person(display_name=name, email="", actor=SYSTEM)
    lot = LotFactory(street_address=street)
    community.record_ownership(
        person=person, lot=lot, start_date=datetime.date(2026, 1, 1), actor=SYSTEM
    )
    return person, lot


@mock.patch("accounts.tasks.send_invitation.defer")
def test_box_letters_carry_the_box(_defer, base):
    from accounts import rollout
    from accounts import services as accounts
    from community import welcome_letter
    from ledger import letters
    from ledger.services import paper_statement_paragraphs

    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    person, lot = _paper_owner(board)
    docs = {}
    data_invitation, _n = rollout.print_letters([person.pk], actor=board)
    docs["email request"] = accounts.email_request_letters_pdf(
        [{"person": person, "lot": lot, "status": "no_email"}]
    )
    docs["statement printed to mail"] = letters.statement_pdf(lot, mailed=True)
    paras, _amount = paper_statement_paragraphs(lot, names="Paper Owner (demo)", address="7 X")
    docs["paper statement"] = pdf.render(paras, margin=letters.STATEMENT_MARGIN)
    for label, data in docs.items():
        assert _has_box(data), label
        if "statement" not in label:  # a statement is not signed
            # Owner request (0.90.0): below the letter, after the signature.
            assert _box_after_signature(data), label
    # The invitation carries the activation code, so its one QR code is that one (#664).
    first, second = _pages(data_invitation)
    assert TITLE not in first + second
    assert "activation code is on the next page" in " ".join(first.split())
    assert not _has_box(welcome_letter.preview_pdf(board))


def test_post_only_letters_have_no_box(base):
    from community import welcome_letter
    from compliance.models import Violation
    from compliance.services import notice_letter
    from ledger import letters
    from ledger.models import LetterKind

    lot = LotFactory(street_address="9 Window Way")
    make_member(lots=[lot])
    docs = {
        "emailed statement": letters.statement_pdf(lot),
        **{
            f"notice {k}": letters.notice_pdf(lot, k) for k in LetterKind.values if k != "statement"
        },
    }
    with system_access("test"):
        from community.models import Ownership

        own = Ownership.objects.filter(lot=lot).select_related("person").first()
        docs["welcome after sale (emailed)"] = welcome_letter._owner_pdf(own.person, lot)
    with mock.patch("compliance.services.rule_with_citation", return_value=(14, "")):
        with system_access("test"):
            v = Violation(
                lot=lot,
                category=Violation._meta.get_field("category").choices[0][0],
                description="Fictional trash cans at the curb.",
                observed_on=datetime.date(2026, 11, 1),
            )
        docs["violation"] = notice_letter(v)
    for label, data in docs.items():
        assert TITLE not in pdf_text(data), label


def test_arc_decision_letter_carries_the_box(base, w):
    from arc import services
    from arc.models import ArcState

    req = submitted(w)
    decision = services.decide(req, outcome=ArcState.APPROVED, actor=w["reviewer"])
    data = services.decision_letter(req, decision)
    assert _has_box(data) and _box_after_signature(data)


# --- Paper mail ------------------------------------------------------------------------------


def _paper_mail_world():
    board = make_member(board=True)
    lot = LotFactory(street_address="10 Example Lane\nAnytown, PA 19380")
    owner = PersonFactory(display_name="Pat Alpha")
    community.record_ownership(person=owner, lot=lot, start_date=days_ago(100), actor=SYSTEM)
    return board, lot


def test_paper_mail_letters_get_the_box_by_kind(base):
    board, lot = _paper_mail_world()
    letter = papermail.create_mailing(
        actor=board,
        defaults=papermail.source_defaults(),
        subject="Pool opening",
        body="Hello {owner_names}.",
        everyone=False,
        lot_id=lot.pk,
    )
    data, _n = papermail.letters_pdf(letter, duplex=False)
    assert _has_box(data) and _box_after_signature(data)
    one, _n = papermail.one_letter_pdf(letter, papermail.letters(letter)[0])
    assert _has_box(one)
    delinquency = papermail.source_defaults(template="first")
    notice = papermail.create_mailing(
        actor=board,
        defaults=delinquency,
        subject=delinquency["subject"],
        body=delinquency["body"],
        everyone=True,
        lot_id=lot.pk,
    )
    data, _n = papermail.letters_pdf(notice, duplex=False)
    assert TITLE not in pdf_text(data)


def test_a_long_paper_mail_letter_ends_with_the_box_after_its_signature(base):
    board, lot = _paper_mail_world()
    mailing = papermail.create_mailing(
        actor=board,
        defaults=papermail.source_defaults(),
        subject="A long letter",
        body="\n\n".join(["Fictional words of a long letter. " * 12] * 9),
        everyone=False,
        lot_id=lot.pk,
    )
    data, pages = papermail.letters_pdf(mailing, duplex=False)
    texts = _pages(data)
    assert pages >= 2 and sum(TITLE in t for t in texts) == 1 and TITLE in texts[-1]
    assert TITLE not in texts[0] and _box_after_signature(data)
    assert all(f"of {pages}" in t for t in texts)  # numbered as one letter
    # Nothing of the letter is lost: every paragraph is printed.
    whole = " ".join(texts)
    assert whole.count("Fictional words of a long letter.") >= 9 * 12 - 12


def test_the_box_invites_and_never_decides(base, settings):
    """It asks; it never says email is required, never switches anything,
    and names no script or command (D117)."""
    box = pdf.prefer_email_block("letter")
    words = " ".join(text for _f, _s, text, _step in box.lines()).lower()
    assert "sign in" in words and "email notices" in words
    for banned in ("required", "must", "will be switched", "automatically", "manage.py"):
        assert banned not in words
    # Owner request (0.90.0): these two sentences are gone.
    assert "it is your choice" not in words
    assert "until you do" not in words and "letters keep coming" not in words


def test_the_box_states_the_cost_only_when_known(base):
    from comms import print_mail

    assert pdf.letter_cost_words() == ""  # printing it yourself: no figure
    box = pdf.prefer_email_block("letter")
    assert "$" not in " ".join(t for *_x, t, _s in box.lines())
    with (
        mock.patch.object(print_mail, "feature_on", return_value=True),
        mock.patch.object(print_mail, "provider", return_value=print_mail.POSTGRID),
    ):
        assert pdf.letter_cost_words() == "$1.06"
        box = pdf.prefer_email_block("letter")
    assert "about $1.06 to print and mail" in " ".join(t for *_x, t, _s in box.lines())


def test_owners_without_a_sign_in_get_the_invitation_route(base):
    from core import features

    board = make_member(board=True)
    features.set_feature("paper_invitations", False, actor=board)
    assert "Ask the board for your invitation" in " ".join(
        t for *_x, t, _s in pdf.prefer_email_block("letter").lines()
    )
    features.set_feature("paper_invitations", True, actor=board)
    box = pdf.prefer_email_block("letter")
    assert box.invite == "example.org" + reverse("invite_code").rstrip("/")
    assert box.invite in " ".join(t for *_x, t, _s in box.lines())
    # Every line fits the letter's text column: nothing is cut short.
    ops = pdf._prefer_email_ops(box, pdf.MARGIN, 400, pdf.PAGE_W - 2 * pdf.MARGIN)
    assert "..." not in "\n".join(ops)


# --- Mailed letters state the portal's address ---------------------------------------------


@mock.patch("accounts.tasks.send_invitation.defer")
def test_every_mailed_letter_that_mentions_the_portal_states_its_address(_defer, base):
    from accounts import rollout
    from accounts import services as accounts
    from community import welcome_letter
    from compliance.models import Violation
    from compliance.services import notice_letter
    from ledger import letters
    from ledger.models import LetterKind

    board = make_member(board=True, lots=[LotFactory(street_address="1 Alpha Way")])
    person, lot = _paper_owner(board)
    docs = {
        "invitation": rollout.print_letters([person.pk], actor=board)[0],
        "welcome preview": welcome_letter.preview_pdf(board),
        "email request": accounts.email_request_letters_pdf(
            [{"person": person, "lot": lot, "status": "no_email"}]
        ),
        "statement": letters.statement_pdf(lot, mailed=True),
    }
    for kind in LetterKind.values:
        if kind != "statement":
            docs[f"notice {kind}"] = letters.notice_pdf(lot, kind)
    with mock.patch("compliance.services.rule_with_citation", return_value=(14, "")):
        with system_access("test"):
            v = Violation(
                lot=lot,
                category=Violation._meta.get_field("category").choices[0][0],
                description="Fictional trash cans at the curb.",
                observed_on=datetime.date(2026, 11, 1),
            )
        docs["violation"] = notice_letter(v)
    for label, data in docs.items():
        text = pdf_text(data)
        if "portal" in text.lower():
            assert "example.org" in text, label
    assert "portal at example.org" in pdf_text(docs["violation"])
    assert "portal at example.org" in pdf_text(docs["invitation"])


# --- The short link --------------------------------------------------------------------------


def test_the_short_link_is_at_the_portal_root():
    assert reverse("prefer_email") == "/email"


@pytest.mark.parametrize("path", ["/email", "/email/"])
def test_signed_out_the_short_link_goes_to_sign_in_then_back(client, path):
    response = client.get(path)
    assert response.status_code == 302
    login = reverse("account_login")
    assert response["Location"].startswith(login)
    assert "next=/email" in response["Location"].replace("%2F", "/")
    # The redirect shows nothing (D79): no content without sign-in.
    assert not response.content


def test_the_sign_in_page_explains_signing_up_with_the_invitation_code(client):
    from core import features

    board = make_member(board=True)
    features.set_feature("paper_invitations", False, actor=board)
    page = client.get(reverse("account_login") + "?next=/email").content.decode()
    assert 'data-testid="prefer-email-signin"' in page
    # No printed letters: no code to have, and its page is a 404.
    assert reverse("invite_code") not in page and "Ask the board for an invitation" in page
    features.set_feature("paper_invitations", True, actor=board)
    page = client.get(reverse("account_login") + "?next=/email").content.decode()
    assert reverse("invite_code") in page and "personal activation code" in page
    plain = client.get(reverse("account_login")).content.decode()
    assert 'data-testid="prefer-email-signin"' not in plain


def test_signed_in_the_short_link_opens_the_notices_choice_with_email_first(client):
    owner = make_member(lots=[LotFactory(street_address="5 Fictional Lane")])
    client.force_login(owner)
    response = client.get("/email")
    assert response.status_code == 302
    assert response["Location"] == reverse("my_profile") + "?from=letter#notices"
    assert client.post("/email").status_code == 405
    page = client.get(reverse("my_profile") + "?from=letter").content.decode()
    assert (
        'data-testid="prefer-email"' in page
        and "Yes, email me notices, statements and letters" in page
    )
    assert page.index('data-testid="prefer-email"') < page.index('id="notices"')
    # One click: the consent is recorded like the choice on My profile (D44).
    response = client.post(reverse("my_profile"), {"section": "notices", "choice": "email"})
    assert response.status_code == 302
    with system_access("test"):
        profile = ContactProfile.objects.get(person=Person.objects.get(user=owner))
    assert profile.electronic_notice_consent and profile.consent_changed_at
    page = client.get(reverse("my_profile") + "?from=letter").content.decode()
    assert "You already get official notices, statements and letters by email" in page
    # Without the short link the card is not shown.
    assert 'data-testid="prefer-email"' not in client.get(reverse("my_profile")).content.decode()


def test_a_non_owner_arriving_by_the_short_link_is_told_notices_go_to_owners(client):
    member = make_member()
    client.force_login(member)
    page = client.get(reverse("my_profile") + "?from=letter").content.decode()
    assert "Official notices go to the owners on the deed" in page
