"""The setup steps' Paying step opens the secure payment page (owner 2026-12-30, a buyer
after a sale: "doesn't seem to take me to the actual Stripe portal, it just let me pick an
option and continue on"). A fake stands in for Stripe: nothing here reaches the network."""

import datetime
import json
import subprocess  # nosec B404 - a fixed node command on this checkout
from types import SimpleNamespace

import pytest
from django.urls import reverse
from django.utils import timezone

from community import services as community
from community.models import OwnerSetupProgress, Person
from community.tests.factories import make_member
from core.policy import SYSTEM
from core.scoping import system_access
from core.tests.test_working_buttons_browser import ROOT, _playwright
from payments import autopay, stripe_api
from payments.models import AutopaySetup

pytestmark = pytest.mark.django_db


@pytest.fixture
def buyer(client, aw, monkeypatch):
    """The new owner of a home sold yesterday, signed in."""
    monkeypatch.setattr(autopay, "_today", timezone.localdate)
    user = make_member()
    with system_access("t"):
        person = Person.objects.get(user=user)
    community.transfer_lot(
        aw["lot"],
        new_owners=[person],
        transfer_date=timezone.localdate() - datetime.timedelta(days=1),
        actor=SYSTEM,
    )
    client.force_login(user)
    return user


def _pay():
    return reverse("owner_setup_step", args=["pay"])


def _send(client, **data):
    return client.post(
        _pay(), {"action": "next", "schedule": "monthly", "from_wizard": "1", **data}
    )


def _setups():
    with system_access("t"):
        return list(AutopaySetup.objects.all())


def _passed(user):
    with system_access("t"):
        return OwnerSetupProgress.objects.get(person__user=user).pay_at


@pytest.mark.parametrize("method", ["us_bank_account", "card"])
def test_set_up_on_a_card_opens_the_payment_page_and_comes_back(client, aw, buyer, method):
    page = client.get(_pay()).content.decode()
    assert page.count('type="submit" name="method"') == 3
    response = _send(client, method=method)
    assert response.status_code == 200
    assert 'href="https://checkout.stripe.com/' in response.content.decode()
    (setup,) = _setups()
    assert setup.user_id == buyer.pk and setup.method_type == method
    assert _passed(buyer) is None  # only the return from the payment page passes the step
    aw["fake"].complete_setup(setup.session_id)
    back = client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    assert back["Location"] == reverse("owner_setup_step", args=["done"])
    assert _passed(buyer)


def test_continue_without_a_set_up_is_refused_and_stays(client, buyer):
    for data in ({}, {"method": "cash"}):
        response = _send(client, **data)
        assert response["Location"] == _pay()
        assert "or Skip for now." in client.get(_pay()).content.decode()
    assert _passed(buyer) is None and not _setups()
    assert client.post(_pay(), {"action": "skip"})["Location"] == reverse(
        "owner_setup_step", args=["done"]
    )


def test_a_payment_page_that_cannot_open_keeps_them_on_the_step(client, buyer, monkeypatch):
    monkeypatch.setattr(
        stripe_api, "transport", lambda *a: (503, b'{"error": {"type": "api_error"}}')
    )
    response = _send(client, method="card")
    assert response["Location"] == _pay()
    page = client.get(_pay()).content.decode()
    assert "could not be set up right now" in page and "Skip for now and set this up" in page
    assert _passed(buyer) is None


GATE = """
const fs = require("fs"), { chromium } = require("playwright");
(async () => {
  const browser = await chromium.launch(), tab = await browser.newPage();
  const page = fs.readFileSync(0, "utf8"), sent = [];
  await tab.route("**/*", (route) => {
    const request = route.request(), file = new URL(request.url()).pathname;
    if (request.method() === "POST") { sent.push(request.postData()); return route.abort(); }
    if (/^\\/static\\/js\\/(ask|app)\\.js$/.test(file))
      return route.fulfill({ contentType: "text/javascript", body: fs.readFileSync("." + file) });
    if (file === "/welcome/setup/pay/")
      return route.fulfill({ contentType: "text/html", body: page });
    return route.abort();
  });
  await tab.goto("http://portal.test/welcome/setup/pay/");
  const off = () => tab.$$eval("#wizard-next button", (all) =>
    all.map((b) => [b.value, b.disabled]));
  const before = await off();
  const skip = async (answer) => {
    await tab.click("[data-testid=wizard-skip]");
    const box = tab.getByTestId("ask");
    const words = await box.innerText(), icon = await box.locator("h2 svg use").count();
    const main = await box.locator("button.primary").innerText();
    await tab.waitForTimeout(500);
    await tab.getByTestId(answer).click();
    await tab.waitForTimeout(300);
    return { words, icon, main, sent: sent.filter((d) => /action=skip/.test(d || "")).length };
  };
  const stay = await skip("ask-no"), go = await skip("ask-yes");
  await tab.goto("http://portal.test/welcome/setup/pay/");
  await tab.click("[data-testid=wizard-pay-debit] button");
  await tab.waitForTimeout(300);
  const setUp = sent.pop();
  await browser.close();
  console.log(JSON.stringify({ before, stay, go, setUp }));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def test_continue_is_grayed_out_and_skip_asks(client, buyer):
    """Owner 2026-12-30: "Continue should be unclickable and grayed out because it's too easy
    to hit it and not set up a payment". Skip for now stays the way past."""
    node = _playwright()
    if node is None:
        pytest.skip("Node with Playwright is not installed here")
    run = subprocess.run(  # noqa: S603  # nosec B603
        [node, "-e", GATE],
        input=client.get(_pay()).content.decode(),
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert run.returncode == 0, run.stderr
    said = json.loads(run.stdout)
    assert said["before"] == [["skip", False], ["next", True]]
    assert "action=next" in said["setUp"] and "method=card" in said["setUp"]
    # "if people click skip can we pop a warning (in the correct UI)", with a triangle.
    assert "Skip setting up a payment?" in said["stay"]["words"]
    assert said["stay"]["icon"] == 1 and said["stay"]["main"] == "Go back"
    assert (said["stay"]["sent"], said["go"]["sent"]) == (0, 1)


def test_skipping_asks_only_while_there_is_something_to_set_up(client, buyer, monkeypatch):
    from community import owner_setup

    assert "Skip setting up a payment?" in client.get(_pay()).content.decode()
    monkeypatch.setattr(
        owner_setup, "household_autopay", lambda u, lot: {"who": "Casey", "kind": "card"}
    )
    page = client.get(_pay()).content.decode()
    assert (
        "Skip setting up a payment?" not in page
        and " disabled" not in page.split("wizard-foot")[1].split("</form>")[0]
    )
    assert client.post(_pay(), {"action": "next"})["Location"].endswith("/done/")


@pytest.mark.parametrize("fee", [0, 500])
def test_paying_by_check_is_named_only_while_checks_are_accepted(client, buyer, monkeypatch, fee):
    """Owner 2026-12-30: "I like this: Paying by check? Press Skip for now. My account shows
    where to mail it.", with the check fee when the board set one."""
    from community.models import CommunityProfile
    from payments import services as pay_services

    with system_access("t"):
        profile = CommunityProfile.get()
        profile.remit_to = "Lakeview HOA\nPO Box 1"
        profile.save()
    line = "Paying by check? Press Skip for now. My account shows where to mail it."
    words = "A $5.00 convenience fee is added to your account for each check."
    rules = {
        pay_services.ACCEPT_CHECKS_RULE: "yes",
        pay_services.CHECK_FEE_RULE: fee,
    }
    real, real_cited = pay_services.rule, pay_services.rule_with_citation
    monkeypatch.setattr(pay_services, "rule", lambda k: rules[k] if k in rules else real(k))
    monkeypatch.setattr(
        pay_services,
        "rule_with_citation",
        lambda k: (rules[k], "Res. 2027-01") if k in rules else real_cited(k),
    )
    page = client.get(_pay()).content.decode()
    assert line in page and (words in page) is bool(fee)
    assert "no longer accepts checks" not in page
    with system_access("t"):
        profile.remit_to = ""
        profile.save()
    page = client.get(_pay()).content.decode()
    assert line not in page and "ask the board where to mail it." in page
    rules[pay_services.ACCEPT_CHECKS_RULE] = "no"
    page = client.get(_pay()).content.decode()
    assert line not in page and words not in page and "no longer accepts checks" in page


def test_a_waiting_bank_account_is_not_set_up_twice(client, aw, buyer):
    """0.238.0 review (SIR-003): "Nothing is set up yet" was untrue while the bank account
    was being verified, and Continue was grayed out."""
    _send(client, method="us_bank_account")
    (setup,) = _setups()
    aw["fake"].complete_setup(setup.session_id, status="requires_action")
    client.get(reverse("autopay_return", args=[setup.pk]), {"session_id": setup.session_id})
    page = client.get(_pay()).content.decode()
    assert "A bank account for your home is being verified." in page and 'name="method"' not in page
    assert "Nothing is set up yet" not in page
    assert " disabled" not in page.split("wizard-foot")[1].split("</form>")[0]
    # A Set up pressed on the page as it was before starts nothing.
    assert _send(client, method="us_bank_account")["Location"] == _pay()
    assert len(_setups()) == 1
    assert client.post(_pay(), {"action": "next"})["Location"].endswith("/done/")


def test_paused_automatic_payments_can_be_set_up_again(client, buyer, monkeypatch):
    from community import owner_setup

    monkeypatch.setattr(owner_setup, "autopay_pending", lambda user, lot: "paused")
    page = client.get(_pay()).content.decode()
    assert 'data-testid="autopay-paused"' in page and page.count('name="method"') == 3
    assert "Automatic payments are paused, so" in page and "Nothing is set up yet" not in page


def test_set_up_after_automatic_payments_were_switched_off_says_so(client, buyer, monkeypatch):
    """0.238.0 review (SIR-508): the step was passed without a word."""
    from payments import services as pay_services

    monkeypatch.setattr(pay_services, "autopay_on", lambda request=None: False)
    assert _send(client, method="card")["Location"] == _pay()
    assert "Automatic payments can&#x27;t be set up right now." in (
        client.get(_pay()).content.decode()
    )
    assert _passed(buyer) is None and not _setups()


def test_no_set_up_starts_while_viewing_as_a_demo_persona(client, buyer, monkeypatch):
    """0.238.0 security review (SIR-505): demo mode refuses the payment pages by address,
    and this step has its own."""
    from core import demo_mode

    monkeypatch.setattr(demo_mode, "switched", lambda request=None: True)
    assert _send(client, method="card").status_code == 403
    assert not _setups()


def test_no_text_code_is_sent_while_viewing_as_a_demo_persona(buyer, monkeypatch):
    """0.238.0 security review (EXP-001): the same gap in the step before, for texts."""
    from comms import sms
    from core import demo_mode

    monkeypatch.setattr(demo_mode, "switched", lambda request=None: True)
    for call in (
        lambda: sms.start_verification(user=buyer, number="+1 610 555 0100"),
        lambda: sms.confirm(user=buyer, code="123456"),
        lambda: sms.turn_on_with_signin_number(user=buyer, number="+1 610 555 0100"),
    ):
        with pytest.raises(sms.SmsError, match="demo persona"):
            call()


def test_the_last_page_is_not_all_set_while_automatic_payments_are_paused(
    client, buyer, monkeypatch
):
    """#858: paused after a payment that didn't go through counted as set up."""
    from community import checklist, owner_setup

    reach = reverse("owner_setup_step", args=["reach"])
    client.post(reach, {"action": "next", "delivery": "email"})
    client.post(_pay(), {"action": "skip"})
    monkeypatch.setattr(checklist, "autopay_on", lambda user, request: True)
    done = reverse("owner_setup_step", args=["done"])
    assert "You're all set!" in client.get(done).content.decode()
    # At any of their homes, not only the first.
    first, second = SimpleNamespace(pk=1), SimpleNamespace(pk=2)
    monkeypatch.setattr(owner_setup, "homes", lambda user: [first, second])
    monkeypatch.setattr(
        owner_setup, "autopay_pending", lambda user, lot: "paused" if lot is second else ""
    )
    page = client.get(done).content.decode()
    assert "Almost done" in page and "automatic payments are paused" in page
    assert f'href="{reverse("autopay", args=[2])}" data-testid="wizard-done-setup-pay"' in page
