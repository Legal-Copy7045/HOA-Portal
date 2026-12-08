"""Print-and-mail letters with less paper (D180, owner 2026-12-08): by
default PostGrid and Click2Mail add their own address sheet and our letter
is laid out plain (no window gap); Paper mail settings can choose the
address on our first page instead (one sheet less), the portal's PDF then
leaving their clear zone empty; the cost estimate follows the choice; letters
go on both sides of the sheet unless the board switches it off. Test keys and
staging only; fake transports; fictional data."""

from __future__ import annotations

import io
import re

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from pypdf import PdfReader

from comms import click2mail, papermail, postgrid, print_mail
from comms.models import AddressPlacement, PaperMailSettings, ProviderMailing
from comms.tests.test_print_mail import _case_copy, _live
from comms.tests.test_print_mail import w as postgrid_w  # noqa: F401 - the shared fixture
from comms.tests.test_print_mail_click2mail import FakeClick2Mail
from community import services as community
from core import pdf

pytestmark = pytest.mark.django_db


@pytest.fixture
def w(postgrid_w):  # noqa: F811
    return postgrid_w


def _fields(call) -> dict[str, str]:
    data = call["data"]
    out = {}
    for name, value in re.findall(rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', data, flags=re.S):
        out[name.decode()] = value.decode("latin-1")
    return out


def _pdf(call) -> bytes:
    data = call["data"]
    start = data.index(b"Content-Type: application/pdf\r\n\r\n") + 34
    return data[start : data.rindex(b"\r\n--")]


def _runs(data: bytes, page: int) -> list[tuple[float, float, str]]:
    content = PdfReader(io.BytesIO(data)).pages[page].get_contents().get_data().decode("latin-1")
    out = []
    for block in re.findall(r"BT\n(.*?)\nET", content, flags=re.S):
        m = re.search(r"([\d.-]+) ([\d.-]+) Td", block)
        runs = re.findall(r"\(((?:\\.|[^\\)])*)\) Tj", block)
        if m:
            text = "".join(re.sub(r"\\(.)", r"\1", r) for r in runs)
            out.append((float(m.group(1)), float(m.group(2)), text))
    return out


def _settings(**values):
    conf = PaperMailSettings.get()
    for key, value in values.items():
        setattr(conf, key, value)
    conf.save()


# --- Defaults: the service's own address sheet, our letter plain, both sides -------------------


def _first_page():
    _settings(address_placement=AddressPlacement.FIRST_PAGE)


def test_new_settings_print_on_both_sides_with_the_services_own_address_sheet():
    conf = PaperMailSettings.get()
    assert conf.duplex is True
    assert conf.address_placement == AddressPlacement.SEPARATE_PAGE
    assert print_mail.double_sided_default() is True
    assert not print_mail.address_on_first_page(print_mail.POSTGRID)
    assert not print_mail.address_on_first_page(print_mail.CLICK2MAIL)
    _first_page()
    assert print_mail.address_on_first_page(print_mail.POSTGRID)
    assert print_mail.address_on_first_page(print_mail.CLICK2MAIL)
    # DocuPost is sent HTML and lays out its own page: the choice does not apply.
    assert not print_mail.address_on_first_page(print_mail.DOCUPOST)
    assert print_mail.clear_zone(print_mail.DOCUPOST) is None


def test_postgrid_gets_its_address_sheet_both_sides_and_a_plain_letter_by_default(w):
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    (call,) = w["fake"].letters()
    fields = _fields(call)
    assert fields["addressPlacement"] == "insert_blank_page"
    assert fields["doubleSided"] == "true"
    row = ProviderMailing.objects.unscoped("t").get(pk=result.provider_mailing.pk)
    assert row.address_on_first_page is False and row.double_sided is True
    # Our letter is plain (owner 2026-12-08): the recipient at the margin
    # under the letterhead, the letter starting well above the window line.
    first = _runs(_pdf(call), 0)
    street = [(x, y) for x, y, t in first if t.startswith("1 Alpha Way")]
    assert street and street[0][0] == pytest.approx(pdf.HOUSE_MARGIN)
    assert pdf.PAGE_H - street[0][1] < 1.5 * 72
    dear = [y for _x, y, t in first if t.startswith("Dear ")]
    window_bottom = float(PaperMailSettings.get().address_top_in) * 72 + pdf.WINDOW_H
    assert dear and pdf.PAGE_H - dear[0] < window_bottom - 36


def test_the_address_on_our_first_page_when_the_board_chooses_it(w):
    _first_page()
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    fields = _fields(w["fake"].letters()[0])
    assert fields["addressPlacement"] == "top_first_page"
    row = ProviderMailing.objects.unscoped("t").get(pk=result.provider_mailing.pk)
    assert row.address_on_first_page is True


def test_one_side_when_the_board_switches_both_sides_off(w):
    _settings(duplex=False)
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert _fields(w["fake"].letters()[0])["doubleSided"] == "false"
    row = ProviderMailing.objects.unscoped("t").get(pk=result.provider_mailing.pk)
    assert row.double_sided is False


def test_a_person_can_still_choose_one_side_for_one_mailing(w):
    _, _, mailing = _case_copy(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"], double_sided=False)
    assert _fields(w["fake"].letters()[0])["doubleSided"] == "false"


def test_with_the_first_page_the_clear_zone_is_empty_and_the_statement_plain(w):
    _first_page()
    _, _, mailing = _case_copy(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    data = _pdf(w["fake"].letters()[0])
    zone = postgrid.CLEAR_ZONE
    first = _runs(data, 0)
    assert first, "the letter has text"
    for x, y, t in first:
        assert not (x < zone.right and pdf.PAGE_H - y < zone.bottom), t
    # The statement behind the letter is plain: its address at the margin,
    # never at the window (only the first page shows through an envelope).
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 2
    second = _runs(data, 1)
    xs = [x for x, _y, t in second if t.startswith("1 Alpha Way")]
    assert xs and xs[0] == pytest.approx(pdf.HOUSE_MARGIN)


# --- The cost estimate follows the choice ------------------------------------------------------


def test_the_price_counts_the_address_sheet_only_when_the_service_adds_one():
    letter, extra = 106, 10  # the published defaults of the price rules
    assert print_mail.price(1, "regular", receipt=False, address_page=False) == letter
    assert print_mail.price(2, "regular", receipt=False, address_page=False) == letter + extra
    assert print_mail.price(1, "regular", receipt=False, address_page=True) == letter + extra
    assert print_mail.price(2, "regular", receipt=False, address_page=True) == letter + 2 * extra
    # Default: what the chosen service does now (its own address sheet).
    assert print_mail.price(2, "regular", receipt=False) == letter + 2 * extra
    _first_page()
    assert print_mail.price(2, "regular", receipt=False) == letter + extra


def test_the_estimate_on_a_sent_mailing_follows_the_placement(w, settings):
    _live(w, settings)
    _, _, mailing = _case_copy(w)
    first = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert first.estimated_cents == 106 + 2 * 10  # letter, statement and the address sheet
    _first_page()
    _, _, other = _case_copy(w, lot=w["lot_b"])
    second = print_mail.send(other, actor=w["board"], category=w["postage"])
    assert second.estimated_cents == 106 + 10  # no address sheet: one page fee less


def test_sheets_per_piece():
    assert print_mail.sheets(1, double_sided=True, address_page=False) == 1
    assert print_mail.sheets(2, double_sided=True, address_page=False) == 1
    assert print_mail.sheets(3, double_sided=True, address_page=False) == 2
    assert print_mail.sheets(2, double_sided=False, address_page=True) == 3
    assert print_mail.sheets(2, double_sided=True, address_page=True) == 2
    assert print_mail.sheets(1, double_sided=True, address_page=True) == 2  # its own sheet


# --- Click2Mail -------------------------------------------------------------------------------


def test_click2mail_gets_its_address_page_both_sides_and_the_first_page_on_request(
    w, settings, monkeypatch
):
    settings.CLICK2MAIL_ENVIRONMENT = "staging"
    settings.CLICK2MAIL_USERNAME = "portal-demo"
    settings.CLICK2MAIL_PASSWORD = "fictional-" + "pw-12345"
    fake = FakeClick2Mail()
    monkeypatch.setattr(click2mail, "transport", fake)
    community.set_rule(key="print_mail.provider", value="click2mail", actor=w["board"])
    _, _, mailing = _case_copy(w)
    print_mail.send(mailing, actor=w["board"], category=w["postage"])
    (job,) = fake.jobs.values()
    assert job["fields"]["layout"] == "Address on Separate Page"
    assert job["fields"]["printOption"] == "Printing both sides"
    _settings(address_placement=AddressPlacement.FIRST_PAGE, duplex=False)
    _, _, other = _case_copy(w, lot=w["lot_b"])
    print_mail.send(other, actor=w["board"], category=w["postage"])
    layouts = sorted(j["fields"]["layout"] for j in fake.jobs.values())
    assert layouts == ["Address on First Page", "Address on Separate Page"]
    assert any(j["fields"]["printOption"] == "Printing One side" for j in fake.jobs.values())


def test_click2mail_job_fields_default_to_the_separate_page():
    sender = postgrid.parse_address("Example HOA", ["9 Office Park", "Anytown, PA 19380"])
    kwargs = {
        "document_id": "1",
        "address_id": "2",
        "sender": sender,
        "mailing_class": click2mail.FIRST_CLASS,
        "double_sided": True,
    }
    assert click2mail.job_fields(**kwargs)["layout"] == "Address on Separate Page"
    first = click2mail.job_fields(**kwargs, address_on_first_page=True)
    assert first["layout"] == "Address on First Page"


# --- Settings, pages and the setup wizard -----------------------------------------------------


def test_paper_mail_settings_save_both_choices_and_refuse_others(w):
    papermail.save_settings(
        actor=w["board"], duplex=False, address_placement=AddressPlacement.SEPARATE_PAGE
    )
    conf = PaperMailSettings.get()
    assert conf.duplex is False and conf.address_placement == "separate_page"
    with pytest.raises(papermail.PaperMailError):
        papermail.save_settings(actor=w["board"], address_placement="on_the_envelope")
    with pytest.raises(PermissionDenied):
        papermail.save_settings(actor=w["owner_a"], duplex=True)


def test_the_settings_page_and_the_send_form_show_the_defaults(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_settings")).content.decode()
    assert "where it prints the address" in page and "Print on both sides" in page
    _, _, mailing = _case_copy(w)
    detail = client.get(reverse("paper_mail_detail", args=[mailing.pk])).content.decode()
    assert re.search(r'name="double_sided" value="1" checked', detail)
    assert "adds its own address page and USPS barcode" in detail
    # Owners never see Paper mail settings.
    client.force_login(w["owner_a"])
    assert client.get(reverse("paper_mail_settings")).status_code in (403, 404)


def test_the_setup_wizard_links_the_settings(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("setup_step", args=["notices"])).content.decode()
    assert reverse("paper_mail_settings") in page
    assert "both sides" in page
