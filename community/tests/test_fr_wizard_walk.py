"""Full review 1228 (reviewer 6): walk the Community setup wizard in order as the one
sysadmin + board member in setup mode, on a database with only what migrations create."""

import time

import pytest
import lxml.html
from django.core.management import call_command
from django.urls import reverse

from community import setup
from community.models import Person
from community.tests.factories import UserFactory, enroll_totp
from core import fresh_mfa, setup_mode
from core.scoping import system_access

pytestmark = pytest.mark.django_db


@pytest.fixture
def steve(client):
    call_command(
        "bootstrap_first_officer", name="Sam Example", email="sam@example.org", also_sysadmin=True
    )
    with system_access("fr"):
        person = Person.objects.get()
        user = UserFactory(email="sam@example.org")
        person.user = user
        person.save()
    enroll_totp(user)
    client.force_login(user)
    s = client.session
    s[fresh_mfa.SESSION_KEY] = [
        {"method": "mfa", "type": "totp", "at": time.time(), "reauthenticated": True}
    ]
    s.save()
    assert setup_mode.on()
    return user


def form_data(page: str, want_action="save"):
    doc = lxml.html.fromstring(page)
    for form in doc.iter("form"):
        if (form.get("method") or "").lower() != "post":
            continue
        fid = form.get("id")
        buttons = form.xpath(".//*[@name='action']")
        if fid:
            buttons += doc.xpath(f"//*[@form='{fid}'][@name='action']")
        if not any(b.get("value") == want_action for b in buttons):
            continue
        data = {}
        fields = form.xpath(".//input|.//select|.//textarea")
        if fid:
            fields += doc.xpath(f"//input[@form='{fid}']|//select[@form='{fid}']|//textarea[@form='{fid}']")
        for el in fields:
            name = el.get("name")
            if not name or name in ("action", "csrfmiddlewaretoken"):
                continue
            if el.tag == "input":
                t = (el.get("type") or "text").lower()
                if t in ("submit", "button", "file", "image"):
                    continue
                if t in ("checkbox", "radio"):
                    if el.get("checked") is not None:
                        data.setdefault(name, []).append(el.get("value", "on"))
                    continue
                data.setdefault(name, []).append(el.get("value", ""))
            elif el.tag == "textarea":
                data.setdefault(name, []).append((el.text or "").lstrip("\n"))
            else:
                opts = el.xpath(".//option[@selected]")
                if not opts and el.get("multiple") is None:
                    opts = el.xpath(".//option")[:1]
                for o in opts:
                    data.setdefault(name, []).append(o.get("value", o.text or ""))
        data["action"] = want_action
        return data
    return None


def errors(page: str):
    doc = lxml.html.fromstring(page)
    out = []
    for el in doc.xpath(
        "//*[contains(@class,'errorlist') or contains(@class,'error') or @role='alert']"
    ):
        t = " ".join(el.text_content().split())
        if t and t not in out:
            out.append(t[:300])
    return out


def main_text(page: str) -> str:
    doc = lxml.html.fromstring(page)
    m = doc.xpath("//main")
    return " ".join((m[0] if m else doc).text_content().split())


def test_walk_every_step_in_order(client, steve):
    assert client.get(reverse("settings_hub")).status_code == 200
    r = client.post(reverse("setup_start"))
    print("start", r.status_code, r.get("Location"))
    report = []
    for key in setup.KEYS:
        url = reverse("setup_step", args=[key])
        g = client.get(url)
        line = [key, f"GET {g.status_code}", "active" if setup.step_active(key) else "OFF"]
        if g.status_code != 200:
            report.append(line)
            continue
        page = g.content.decode()
        data = form_data(page)
        if data is None:
            line.append("no save form")
            report.append(line)
            continue
        p = client.post(url, data)
        line.append(f"POST {p.status_code} -> {p.get('Location', '')}")
        if p.status_code == 200:
            body = p.content.decode()
            line.append("ERRORS: " + " | ".join(errors(body))[:900])
            if "confirm" in body and 'name="confirm"' in body:
                data["confirm"] = "yes"
                p2 = client.post(url, data)
                line.append(f"confirm POST {p2.status_code} -> {p2.get('Location', '')}")
        report.append(line)
    run = setup.current_run()
    states = setup.data_states(run)
    for line in report:
        print(" ; ".join(line), ";", states.get(line[0], "-"))
    print("steps left", setup.steps_left(run), "setup mode", setup_mode.on())
    rv = client.get(reverse("setup_step", args=["review"]))
    print("review", rv.status_code)
    print("REVIEW TEXT", main_text(rv.content.decode())[7500:16000])


def test_show_first_pages(client, steve):
    client.post(reverse("setup_start"))
    for key in ("homes", "server", "people", "payments", "charge"):
        print("=====", key)
        print(main_text(client.get(reverse("setup_step", args=[key])).content.decode())[:5000])


def test_o1_save_and_next_with_nothing_set_says_ready_and_ends_setup_mode(client, steve):
    """O1: no home, no email service, no monthly amount: pressing "Save and next" on each
    step marks each done (Homes included, which says it is done by the data), the review
    says "Ready to open · Every step is done", and initial setup mode ends for good."""
    from community.models import Lot
    from community.rules import rule

    client.post(reverse("setup_start"))
    for key in setup.KEYS:
        url = reverse("setup_step", args=[key])
        data = form_data(client.get(url).content.decode())
        if data is None:
            continue
        p = client.post(url, data)
        assert p.status_code == 302, key
    with system_access("fr"):
        assert not Lot.objects.exists()
    assert rule("dues.monthly_cents") in (None, 0, "")
    assert not setup.homes_check()["ok"]
    run = setup.current_run()
    # Should be: Homes and owners not done, setup mode still on.
    assert setup.data_states(run).get("homes") != "completed", "Homes shows Done with no home"
    assert setup_mode.on(), "setup mode ended with no home, no email and no monthly amount"


def _post(client, key, **values):
    url = reverse("setup_step", args=[key])
    g = client.get(url)
    assert g.status_code == 200, (g.status_code, g.get("Location"))
    data = form_data(g.content.decode())
    for k, v in values.items():
        assert k in data, (k, sorted(data)[:80])
        data[k] = v
    p = client.post(url, data)
    body = p.content.decode() if p.status_code == 200 else ""
    if p.status_code == 200 and 'name="confirm"' in body:
        data["confirm"] = "yes"
        p = client.post(url, data)
        body = p.content.decode() if p.status_code == 200 else ""
    print(key, values, "->", p.status_code, p.get("Location", ""), errors(body)[:6] if body else "")
    msgs = [str(m) for m in (p.wsgi_request._messages if hasattr(p.wsgi_request, "_messages") else [])]
    print("   messages:", msgs)
    return p


def test_real_values_on_the_money_steps(client, steve):
    """The values the owner will type: $150 a month, first portal charge Apr 1 2027."""
    from community.rules import rule

    client.post(reverse("setup_start"))
    _post(client, "charge", **{"dues-monthly_cents__value": "150.00"})
    print("monthly", rule("dues.monthly_cents"))
    _post(
        client,
        "charge",
        **{"dues-monthly_cents__value": "150.00", "dues-monthly_cents__citation": "Board resolution 2026-11"},
    )
    print("monthly", rule("dues.monthly_cents"), "auto", rule("dues.auto_post"))
    _post(client, "collections", **{"golive-first_charge_on__value": "2027-04-01"})
    print("first", rule("golive.first_charge_on"), "auto", rule("dues.auto_post"))
    _post(
        client,
        "collections",
        **{
            "golive-first_charge_on__value": "2027-04-01",
            "golive-first_charge_on__citation": "Board resolution 2026-11",
        },
    )
    print("first", rule("golive.first_charge_on"), "auto", rule("dues.auto_post"))
    _post(client, "late_fees", **{"late_fee-cents__value": "25.00", "late_fee-grace_days__value": "15"})
    print("late", rule("late_fee.cents"), rule("late_fee.grace_days"))
    from ledger.dues import amount_for

    for y, m in ((2026, 12), (2027, 1), (2027, 3), (2027, 4)):
        print("amount_for", y, m, amount_for(y, m))


def test_show_server_step_status(client, steve):
    client.post(reverse("setup_start"))
    t = main_text(client.get(reverse("setup_step", args=["server"])).content.decode())
    i = t.find("Vendor document key")
    print("SERVER", t[i : i + 6000])
    t = main_text(client.get(reverse("setup_step", args=["people"])).content.decode())
    i = t.find("Encourage stronger sign-in", 3000)
    print("PEOPLE", t[-3500:])


def test_governing_documents_step_with_no_ai_key(client, steve, django_capture_on_commit_callbacks):
    """Upload the Declaration and press Read on a portal with no Gemini key."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    client.post(reverse("setup_start"))
    url = reverse("setup_step", args=["documents"])
    text = ("DECLARATION OF COVENANTS (made up)\n\nSection 8.1 The monthly assessment is due on "
            "the first day of each month.\n" * 40).encode()
    for kind, name in (("declaration", "declaration.txt"), ("bylaws", "bylaws.txt")):
        with django_capture_on_commit_callbacks(execute=True):
            r = client.post(
                url,
                {"docs_action": "upload", "kind": kind, "title": "",
                 "file": SimpleUploadedFile(name, text, content_type="text/plain")},
            )
        print("upload", kind, r.status_code, r.get("Location", ""), errors(r.content.decode())[:3] if r.status_code == 200 else "")
    page = client.get(url)
    t = main_text(page.content.decode())
    i = t.find("Governing documents", 2500)
    print("STEP", t[-3800:])
    with django_capture_on_commit_callbacks(execute=True):
        r = client.post(url, {"docs_action": "read"})
    print("read", r.status_code, r.get("Location", ""), errors(r.content.decode())[:3] if r.status_code == 200 else "")


def test_finish_and_auto_post_before_the_date(client, steve):
    from community.rules import rule
    from core import my_items

    client.post(reverse("setup_start"))
    _post(client, "charge", **{"dues-monthly_cents__value": "150.00", "dues-auto_post__value": "true"})
    print("auto", rule("dues.auto_post"), "first", rule("golive.first_charge_on"))
    try:
        items = my_items.items_for(steve) if hasattr(my_items, "items_for") else []
        print("MY ITEMS", [(getattr(i, "title", ""), getattr(i, "area", "")) for i in items][:30])
    except Exception as exc:
        print("my items", type(exc).__name__, exc)
    url = reverse("setup_step", args=["review"])
    r = client.post(url, {})
    print("finish without kit:", r.status_code, r.get("Location"))
    f = client.get(r["Location"].split("#")[0])
    print("   ", [e for e in errors(f.content.decode())][:3])
    r = client.post(url, {"defer_kit": "on"})
    print("finish deferring the kit:", r.status_code, r.get("Location"))
    print("finished", setup.finished(setup.current_run()), "setup mode", setup_mode.on())


@pytest.mark.parametrize("colleague", [False, True])
def test_every_feature_switched_on_from_the_features_step(client, steve, colleague):
    """Alone in setup mode; then with a colleague who holds a seat but has no login yet."""
    import core.features as f

    if colleague:
        from community import services
        from community.models import SeatType
        from community.tests.factories import PersonFactory
        from core.policy import SYSTEM

        services.record_board_seat(
            person=PersonFactory(display_name="Robin Colleague", email="robin@example.org"),
            seat_type=SeatType.OWNER_ELECTED, term_start=services.today(), actor=SYSTEM,
        )
    client.post(reverse("setup_start"))
    url = reverse("setup_step", args=["features"])
    data = form_data(client.get(url).content.decode())
    names = [k for k in data if k.startswith("feature__")]
    doc = lxml.html.fromstring(client.get(url).content.decode())
    for el in doc.xpath("//input[starts-with(@name,'feature__')]"):
        data[el.get("name")] = el.get("value", "on")
    p = client.post(url, data)
    body = p.content.decode() if p.status_code == 200 else ""
    if body and 'name="confirm"' in body:
        data["confirm"] = "yes"
        p = client.post(url, data)
        body = p.content.decode() if p.status_code == 200 else ""
    print("features", len(names), "->", p.status_code, p.get("Location", ""), errors(body)[:4] if body else "")
    f._load.cache_clear() if hasattr(f._load, "cache_clear") else None
    states = f.states()
    off = [x.key for x in f.FEATURES if not states.get(x.key, x.default)]
    print("STILL OFF", off)
    nxt = client.get(p["Location"]) if p.status_code == 302 else None
    if nxt is not None:
        print("NOTES", [e for e in errors(nxt.content.decode())][:6])


def test_community_details_typed(client, steve):
    from community.models import CommunityProfile

    client.post(reverse("setup_start"))
    url = reverse("setup_step", args=["community"])
    data = form_data(client.get(url).content.decode())
    print("FIELDS", {k: v for k, v in data.items()})
    fill = {
        "legal_name": "Made Up Farms Homeowners Association, Inc.",
        "short_name": "Made Up Farms",
        "letterhead": "Made Up Farms HOA\nPO Box 1\nSometown, PA 19000",
        "remit_to": "Made Up Farms HOA, PO Box 1, Sometown, PA 19000",
        "letter_contact": "the board at board@example.org",
        "signin_help_contact": "board@example.org",
        "homes_city_state_zip": "Sometown, PA 19000",
    }
    for k, v in fill.items():
        hit = [name for name in data if name == k or name.endswith("-" + k)]
        if not hit:
            print("NO FIELD", k)
            continue
        data[hit[0]] = v
    p = client.post(url, data)
    body = p.content.decode() if p.status_code == 200 else ""
    print("community ->", p.status_code, p.get("Location", ""), errors(body)[:5] if body else "")
    prof = CommunityProfile.get()
    print({f: getattr(prof, f, None) for f in ("legal_name", "short_name", "letterhead", "remit_to", "letter_contact", "signin_help_contact")})


def test_my_items_after_setup_mode_ended_with_nothing(client, steve):
    from core import my_items

    client.post(reverse("setup_start"))
    for key in setup.KEYS:
        url = reverse("setup_step", args=[key])
        data = form_data(client.get(url).content.decode())
        if data is not None:
            client.post(url, data)
    assert not setup_mode.on()
    for i in my_items.items_for(steve):
        print("ITEM", getattr(i, "area", ""), "|", getattr(i, "title", ""), "|", str(getattr(i, "detail", ""))[:260])
    t = main_text(client.get("/").content.decode())
    print("DASH", t[:1500])
