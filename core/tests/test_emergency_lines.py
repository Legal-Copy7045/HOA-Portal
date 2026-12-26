"""The emergency sheet's typed lines (owner 2026-12-24: "can the emergency
sheet hold the values that are being handwritten in? my handwriting is
terrible"): printed instead of written, never a password, read only by someone
who may print, and an old printout noticed when one changes."""

from __future__ import annotations

import pytest
from django.core import mail
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import credentials, emergency_answers, emergency_sheet, kek_rotation, pdf
from core.emergency_answers import Answer
from core.models import EmergencySheet, EmergencySheetAnswer, EmergencySheetEvent
from core.tests.test_emergency_sheet import _client, _fresh, _stored, _text

pytestmark = pytest.mark.django_db

PAGE = "emergency_sheet_lines"
SAFE = "Safe in Morgan's attic, Jordan has the spare key"
NEW_KEK = "a-new-test-credentials-kek-not-a-secret-9876"
NEW_WEB_KEK = "a-new-test-credentials-web-kek-not-a-secret-9"


@pytest.fixture
def admin():
    return make_member(board=True, roles=[Role.SYSADMIN])


@pytest.fixture
def browser(admin):
    client = _client(admin)
    _fresh(client)
    return client


def _type(actor, **lines) -> int:
    typed = {s: a if isinstance(a, Answer) else Answer(a) for s, a in lines.items()}
    seen = emergency_answers.version(emergency_answers.rows())
    return emergency_sheet.save_answers(actor, typed, seen=seen)


def _back(data: bytes) -> str:
    return " ".join(_text(data)[1].split())


# --- Typed, then printed ----------------------------------------------------------------------


def test_a_line_typed_on_the_page_is_printed_on_the_back(admin, browser):
    page = browser.get(reverse(PAGE))
    assert page.status_code == 200 and "no-store" in page["Cache-Control"]
    response = browser.post(
        reverse(PAGE),
        {"seen": "", "line-server": f"  {SAFE} ", "line-envelope_1": "Casey Doe, 717-555-0100"},
    )
    assert response.status_code == 302
    assert SAFE.replace("'", "&#x27;") in browser.get(reverse(PAGE)).content.decode()
    printed = browser.post(reverse("emergency_sheet_print"))
    assert printed["Content-Type"] == "application/pdf"
    back = _back(printed.content)
    assert SAFE in back and "Casey Doe, 717-555-0100" in back
    assert "fill in empty lines by hand" in back  # the others are still blank


def test_the_longest_lines_on_every_place_still_fit_one_side(admin, monkeypatch):
    monkeypatch.setattr(emergency_sheet, "_in_use", lambda service: True)
    longest = (
        "Metal cabinet in the mailroom, second drawer from the top; Morgan, Casey have keys " * 2
    )[: emergency_answers.MAX_CHARS].strip()
    assert not emergency_answers.problem(longest)
    assert len(emergency_answers.printed(longest)) == 2
    groups, _seen = emergency_sheet.lines_to_fill()
    slots = [line.slot for _title, lines in groups for line in lines]
    assert len(slots) == len(set(slots)) > 16
    _type(admin, **dict.fromkeys(slots, longest))
    _sheet, data = emergency_sheet.print_sheet(admin)
    assert len(_text(data)) == 2
    back = _back(data)
    for part in emergency_answers.printed(longest):  # the two columns are read across
        assert back.count(part) == len(slots)
    assert "by hand" not in back


def test_every_line_has_a_place_of_its_own():
    """A slot that two lines shared would print one's place on the other."""
    slots = [*emergency_sheet.KIT_LINES, *emergency_sheet.PEOPLE_LINES]
    labels = {v for v in emergency_sheet.ACCOUNTS.values() if v}
    slots += [emergency_sheet.slot_for(x) for x in {*emergency_sheet.ALWAYS.values(), *labels}]
    assert len(slots) == len(set(slots))
    assert not set(emergency_sheet.ALWAYS) & set(emergency_sheet.ACCOUNTS)


def test_what_the_association_does_not_have_is_left_off(admin, browser):
    label = emergency_sheet.ALWAYS["vault"]
    assert label in _back(emergency_sheet.print_sheet(admin)[1])
    browser.post(reverse(PAGE), {"seen": "", "line-vault": "x", "unused-vault": "on"})
    assert label not in _back(emergency_sheet.print_sheet(admin)[1])
    # Only the optional lines: the portal can't be recovered without the others.
    _type(admin, server=Answer(unused=True))
    assert emergency_sheet.ALWAYS["server"] in _back(emergency_sheet.print_sheet(admin)[1])


# --- Never a password -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Password: hunter",
        "PIN 4471",
        "the combination is 12-34-56",
        "Summer2026!",
        pytest.param("sk_live_" + "x" * 12, id="a service key"),
        "in the safe, abcd1-efgh2",
        "kJ8vQ2mZ7pL4",
        "Safe, 83749283 11223344",
        "Passwords: hunter",
        "password Hunter2",
        "combination to the safe: 12-34-56",
        "P4ss.w0rd99",
        "Winter-2026",
        "https://demo:Hunter22xyz@vault.example.com",
        pytest.param(
            "https://example.com/reset?" + "token" + "=h7Gk29xQwLm4",
            id="an address with a reset code",
        ),
        "maple7742river",
        "4821-9032-1145-7781",
        "4821 9032 1145",
        "The code for the safe is 4471",
        "password for the vault is Hunter2",
        "K7QF 9ZTM 2XWB 11AB",
        "jbsw y3dp ehpk 3pxp",
        "4821 9034",
        "password - Hunter2",
        "pass: tiger",
        "secret Hunter2",
        "Password is Swordfish",
        "safe: 12-34-56",
        "combination of the safe 12-34-56",
        "abcd efgh ijkl mnop",
        "ABCD EFGH IJKL MNOP",
        "password \u2014 Hunter2",
    ],
)
def test_what_looks_like_a_password_is_refused_and_nothing_is_saved(admin, browser, text):
    response = browser.post(reverse(PAGE), {"seen": "", "line-server": text, "line-domain": SAFE})
    assert response.status_code == 200
    assert "looks like a password" in response.content.decode()
    assert not EmergencySheetAnswer.objects.exists()


@pytest.mark.parametrize(
    "text",
    [
        SAFE,
        "1Password, shared vault; Morgan and Casey",
        "The password is in the safe, 12 Lakeview Drive",
        "Casey Doe (717) 555-0100",
        "casey.doe2@example.com",
        "https://dash.example.com/login",
        "Drawer-2b, garage",
        "2nd-floor closet, 12 Main St, zip code 17055",
        "Casey, cell:717-555-0100",
        "Casey Reed,717-555-0100x12",
        "Password manager: Bitwarden, Lakeview vault",
        "Password manager https://vault.example.com:8443/login",
        "Passphrase in the safe: Morgan's study",
        "1Password\u2019s shared vault, since 2026-12-24",
        "Safe with Jane Reed, room 12th, code with Casey 717-555-0100",
        "In the sketchbook on the study shelf",
        "Bitwarden, login skyline-hoa@example.org",
        "in the safe with jane reed, blue desk",
    ],
)
def test_a_place_or_a_name_is_not_taken_for_a_password(text):
    assert emergency_answers.problem(text) == ""


def test_what_the_paper_cannot_show_is_refused():
    assert "Too long" in emergency_answers.problem("place " * 30)
    assert "Too long" in emergency_answers.problem("w" * 80)
    assert "can't print" in emergency_answers.problem("金庫")
    assert emergency_answers.problem("José, blue safe") == ""


# --- Who reads them ---------------------------------------------------------------------------


def test_only_a_sysadmin_after_a_fresh_check_sees_them(admin):
    _type(admin, server=SAFE)
    words = SAFE.split(",")[1]
    for user in (
        make_member(board=True),
        make_member(roles=[Role.AUDITOR]),
        make_member(lots=[LotFactory()]),
    ):
        client = _client(user)
        _fresh(client)
        assert client.get(reverse(PAGE)).status_code == 403
        assert client.post(reverse(PAGE), {"line-server": "x"}).status_code == 403
    client = _client(admin)
    print_ = reverse("emergency_sheet_print")
    sent = client.post(print_)
    assert sent.status_code == 302 and sent["Location"] == print_
    for asked in (client.get(reverse(PAGE)), client.get(print_)):
        assert asked.status_code == 302 and "reauthenticate" in asked["Location"]
    assert not EmergencySheet.objects.exists()
    _fresh(client)  # back from the check: to the page, and nothing is printed by itself
    assert client.get(print_)["Location"] == reverse("emergency_sheet")
    assert not EmergencySheet.objects.exists()
    client.get(reverse(PAGE))
    assert AuditEvent.objects.filter(action="system.emergency_sheet_lines_viewed").count() == 1
    client = _client(admin)
    # The sheet's own page, which the board opens too, never says them.
    assert words not in client.get(reverse("emergency_sheet")).content.decode()
    # A save without a fresh check never shows what others typed.
    refused = client.post(reverse(PAGE), {"seen": "", "line-domain": "Password: x"})
    assert refused.status_code == 200 and words not in refused.content.decode()


def test_the_words_are_kept_nowhere_in_the_clear(admin):
    _type(admin, server=SAFE)
    row = EmergencySheetAnswer.objects.get()
    assert "Morgan" not in repr(vars(row)) and len(row.copies) == 2
    [event] = AuditEvent.objects.filter(action="system.emergency_sheet_lines_changed")
    assert event.metadata == {"lines": 1}
    # Bound to its line: moved to another, it doesn't open.
    EmergencySheetAnswer.objects.update(slot="domain")
    assert not emergency_answers.read()["domain"].readable


# --- An old printout is noticed ---------------------------------------------------------------


def test_a_changed_line_makes_the_sheet_out_of_date(admin):
    _stored(admin)
    assert emergency_sheet.status()["state"] == "current"
    assert _type(admin, server=SAFE) == 1
    st = emergency_sheet.status()
    assert (st["state"], st["changed"]) == ("stale", ["where things are kept"])
    mail.outbox.clear()
    assert emergency_sheet.remind() and all("Morgan" not in m.body for m in mail.outbox)
    sheet, _data = emergency_sheet.print_sheet(admin)
    emergency_sheet.confirm(admin, sheet.number, EmergencySheetEvent.Kind.STORED)
    assert emergency_sheet.status()["state"] == "current"
    assert _type(admin, server=SAFE) == 0  # saved again as it was
    assert emergency_sheet.status()["state"] == "current"
    assert _type(admin, server="") == 1  # emptied
    assert emergency_sheet.status()["state"] == "stale"


def test_a_sheet_printed_before_lines_could_be_typed_stays_right(admin):
    sheet, _data = emergency_sheet.print_sheet(admin)
    facts = {k: v for k, v in sheet.facts.items() if k != "kept"}
    before = EmergencySheet.objects.create(
        printed_by=admin, release="0.165.0", salt=sheet.salt, facts=facts
    )
    assert emergency_sheet.changes(before) == []
    _type(admin, server=SAFE)
    assert emergency_sheet.changes(before) == ["where things are kept"]


def test_someone_elses_change_is_never_overwritten(admin, browser):
    seen = emergency_answers.version(emergency_answers.rows())
    _type(admin, server=SAFE)
    response = browser.post(reverse(PAGE), {"seen": seen, "line-server": "Old place"})
    assert "Someone else changed these lines" in response.content.decode()
    assert emergency_answers.read()["server"].text == SAFE


# --- The server's keys ------------------------------------------------------------------------


def test_the_lines_survive_a_change_of_the_servers_keys(admin, settings):
    _type(admin, server=SAFE, vault=Answer(unused=True))
    revisions = [r.revision for r in emergency_answers.rows()]
    kek_rotation.reseal(NEW_KEK, new_web_kek=NEW_WEB_KEK)
    assert emergency_answers.read()["server"].text == SAFE  # the server can still go back
    with pytest.raises(emergency_answers.AnswerError, match="being replaced"):
        _type(admin, server="Elsewhere")
    settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK = NEW_KEK, NEW_WEB_KEK
    settings.CREDENTIALS_PUBLIC_KEY = credentials.derived_public_key(NEW_KEK)
    credentials.mark_rotating(False)
    assert emergency_answers.read()["server"].text == SAFE
    settings.CREDENTIALS_KEK = ""  # as in web, which holds only its own key
    assert emergency_answers.read()["server"].text == SAFE
    assert [r.revision for r in emergency_answers.rows()] == revisions  # the paper stays right


def test_a_line_saved_before_the_restart_puts_the_old_keys_back(admin, settings):
    """#725: replacing the keys took longer than saving waits."""
    _type(admin, server=SAFE)
    kek_rotation.reseal(NEW_KEK, new_web_kek=NEW_WEB_KEK)
    credentials.mark_rotating(False)  # 15 minutes later
    _type(admin, vault="Shelf in the hall")
    old = settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK, settings.CREDENTIALS_PUBLIC_KEY

    def use_new():
        settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK = NEW_KEK, NEW_WEB_KEK
        settings.CREDENTIALS_PUBLIC_KEY = credentials.derived_public_key(NEW_KEK)

    use_new()
    with pytest.raises(kek_rotation.RotationError, match="emergency sheet"):
        kek_rotation.verify()
    # The server agent puts the old keys back, and the next replacement takes the line along.
    settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK, settings.CREDENTIALS_PUBLIC_KEY = old
    assert emergency_answers.read()["vault"].text == "Shelf in the hall"
    kek_rotation.reseal(NEW_KEK, new_web_kek=NEW_WEB_KEK)
    use_new()
    kek_rotation.verify()
    assert emergency_answers.read()["vault"].text == "Shelf in the hall"


def test_a_line_lost_before_never_stops_a_change_of_the_keys(admin, settings):
    _type(admin, server=SAFE)
    settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK = "k" * 50, "w" * 50
    settings.CREDENTIALS_PUBLIC_KEY = credentials.derived_public_key("k" * 50)
    kek_rotation.reseal(NEW_KEK, new_web_kek=NEW_WEB_KEK)
    settings.CREDENTIALS_KEK, settings.CREDENTIALS_WEB_KEK = NEW_KEK, NEW_WEB_KEK
    settings.CREDENTIALS_PUBLIC_KEY = credentials.derived_public_key(NEW_KEK)
    kek_rotation.verify()


def test_web_reads_them_again_after_a_restore_on_a_new_server(admin, settings):
    _type(admin, server=SAFE)
    settings.CREDENTIALS_WEB_KEK = NEW_WEB_KEK
    kek, settings.CREDENTIALS_KEK = settings.CREDENTIALS_KEK, ""
    assert not emergency_answers.read()["server"].readable
    settings.CREDENTIALS_KEK = kek
    kek_rotation.rewrap()
    settings.CREDENTIALS_KEK = ""
    assert emergency_answers.read()["server"].text == SAFE


def test_a_line_nobody_can_open_is_asked_for_again_not_printed_blank(admin, browser, settings):
    _type(admin, server=SAFE)
    EmergencySheetAnswer.objects.update(copies={})
    with pytest.raises(emergency_sheet.SheetError, match="type the marked ones again"):
        emergency_sheet.print_sheet(admin)
    page = browser.get(reverse(PAGE)).content.decode()
    assert "can&#x27;t be opened any more" in page or "can't be opened any more" in page
    assert _type(admin, server="") == 0 and EmergencySheetAnswer.objects.exists()
    assert _type(admin, server=SAFE) == 1
    assert SAFE in _back(emergency_sheet.print_sheet(admin)[1])


def test_a_line_nobody_can_open_stays_marked_until_it_is_typed(admin, browser):
    _type(admin, server=SAFE)
    EmergencySheetAnswer.objects.update(copies={})
    seen = emergency_answers.version(emergency_answers.rows())
    form = {"seen": seen, "line-server": "", "line-domain": "Password: x"}
    page = browser.post(reverse(PAGE), form).content.decode()
    assert "be opened any more. Type it again" in page
    saved = browser.post(reverse(PAGE), {**form, "line-domain": SAFE}, follow=True)
    assert saved.redirect_chain[-1][0] == reverse(PAGE)
    page = saved.content.decode()
    assert "before you print a new sheet" in page and "Print a new sheet and put" not in page


def test_a_line_listed_since_the_form_was_opened_is_never_emptied(admin, browser, monkeypatch):
    _type(admin, stripe="In the safe")
    monkeypatch.setattr(emergency_sheet, "_in_use", lambda service: True)
    seen = emergency_answers.version(emergency_answers.rows())
    form = {"seen": seen, "line-server": "Password: x"}  # opened before Stripe was connected
    page = browser.post(reverse(PAGE), form).content.decode()
    assert 'name="line-server"' in page and 'name="line-stripe"' not in page


def test_a_line_of_a_service_no_longer_used_never_stops_the_printing(admin):
    """The page doesn't list it, so nobody could put it right."""
    _type(admin, stripe="In the safe", server=SAFE)
    EmergencySheetAnswer.objects.filter(slot="stripe").update(copies={})
    assert SAFE in _back(emergency_sheet.print_sheet(admin)[1])


def test_a_pens_line_is_unchanged_when_nothing_is_typed():
    box = pdf.SignatureBox(width=240.0, height=20.0)
    blank, written = (
        pdf.render([("signatures", [pdf.SignatureCell(box=box, name="Server", written=w)])])
        for w in ("", "In the safe")
    )
    assert _text(blank)[0].split() == ["Server"]
    assert "In the safe" in _text(written)[0]
