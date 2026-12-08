"""Print-and-mail letters with less paper (D180, owner 2026-12-08): PostGrid
and Click2Mail add their own address sheet in front and our letter is laid
out plain (no window gap), its enclosed statement plain too; letters go on
both sides of the sheet unless the board switches it off. Test keys and
staging only; fake transports; fictional data."""

from __future__ import annotations

import io
import re

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from pypdf import PdfReader

from comms import click2mail, papermail, print_mail
from comms.models import PaperMailSettings, ProviderMailing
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


# --- The service's own address sheet, our letter plain, both sides --------------------------


def test_new_settings_print_on_both_sides():
    assert PaperMailSettings.get().duplex is True
    assert print_mail.double_sided_default() is True


def test_postgrid_gets_its_address_sheet_both_sides_and_a_plain_letter(w):
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    (call,) = w["fake"].letters()
    fields = _fields(call)
    assert fields["addressPlacement"] == "insert_blank_page"
    assert fields["doubleSided"] == "true"
    row = ProviderMailing.objects.unscoped("t").get(pk=result.provider_mailing.pk)
    assert row.double_sided is True
    # Our letter is plain (owner 2026-12-08): the recipient at the margin
    # under the letterhead, the letter starting well above the window line.
    data = _pdf(call)
    first = _runs(data, 0)
    street = [(x, y) for x, y, t in first if t.startswith("1 Alpha Way")]
    assert street and street[0][0] == pytest.approx(pdf.HOUSE_MARGIN)
    assert pdf.PAGE_H - street[0][1] < 1.5 * 72
    dear = [y for _x, y, t in first if t.startswith("Dear ")]
    window_bottom = float(PaperMailSettings.get().address_top_in) * 72 + pdf.WINDOW_H
    assert dear and pdf.PAGE_H - dear[0] < window_bottom - 36
    # The statement behind it is plain too.
    reader = PdfReader(io.BytesIO(data))
    assert len(reader.pages) == 2
    xs = [x for x, _y, t in _runs(data, 1) if t.startswith("1 Alpha Way")]
    assert xs and xs[0] == pytest.approx(pdf.HOUSE_MARGIN)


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


def test_the_estimate_counts_the_address_sheet(w, settings):
    _live(w, settings)
    _, _, mailing = _case_copy(w)
    result = print_mail.send(mailing, actor=w["board"], category=w["postage"])
    assert result.estimated_cents == 106 + 2 * 10  # letter, statement and the address sheet


def test_sheets_per_piece():
    assert print_mail.sheets(1, double_sided=True) == 2  # the address sheet is its own
    assert print_mail.sheets(2, double_sided=True) == 2
    assert print_mail.sheets(3, double_sided=True) == 3
    assert print_mail.sheets(2, double_sided=False) == 3
    assert print_mail.sheets(2, double_sided=True, address_page=False) == 1


def test_click2mail_gets_its_address_page_and_both_sides(w, settings, monkeypatch):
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


# --- Settings, pages and the setup wizard -----------------------------------------------------


def test_paper_mail_settings_save_both_sides(w):
    papermail.save_settings(actor=w["board"], duplex=False)
    assert PaperMailSettings.get().duplex is False
    papermail.save_settings(actor=w["board"], duplex=True)
    assert PaperMailSettings.get().duplex is True
    with pytest.raises(PermissionDenied):
        papermail.save_settings(actor=w["owner_a"], duplex=False)


def test_the_settings_page_and_the_send_form_show_the_defaults(w, client):
    client.force_login(w["board"])
    page = client.get(reverse("paper_mail_settings")).content.decode()
    assert "Print on both sides" in page and "where it prints the address" not in page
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
