"""Phone numbers are validated and stored in one form (owner's report,
0.48.0: "Phone numbers need validation so they form properly"): every phone
field accepts the common US forms, stores E.164 (+12155550100, the form the
text messages already use), refuses letters and too few or too many digits
with a clear message, and shows (215) 555-0100."""

from __future__ import annotations

import pytest
from django.template import Context, Template
from django.urls import reverse

from community import services
from community.models import ContactMethod, ContactProfile, Person, Role
from community.tests.factories import LotFactory, make_member
from core import phones
from core.scoping import system_access

E164 = "+12155550100"


@pytest.mark.parametrize(
    "raw",
    [
        "(215) 555-0100",
        "215.555.0100",
        "215-555-0100",
        "2155550100",
        "+1 215 555 0100",
        "1 (215) 555-0100",
        "1-215-555-0100",
        "  215 555 0100  ",
        "+12155550100",
    ],
)
def test_common_us_forms_are_stored_as_e164(raw):
    assert phones.normalize(raw) == E164


def test_another_countrys_number_keeps_its_code():
    assert phones.normalize("+44 20 7946 0000") == "+442079460000"
    assert phones.display("+442079460000") == "+442079460000"


@pytest.mark.parametrize(
    "raw,words",
    [
        ("215-555-01OO", "digits only"),
        ("call me", "digits only"),
        ("555-0100", "too short"),
        ("215-555-01000", "too long"),
        ("1 215 555 01000", "too long"),
        ("015-555-0100", "area code"),
        ("215-055-0100", "cannot start with 0 or 1"),
        ("215+555-0100", "only at the start"),
        ("+44 12", "8 to 15 digits"),
        ("<script>", "digits only"),
    ],
)
def test_bad_numbers_are_refused_with_a_clear_message(raw, words):
    with pytest.raises(phones.PhoneError, match=words):
        phones.normalize(raw)
    assert not phones.is_valid(raw)


def test_blank_stays_blank_and_display_is_friendly():
    assert phones.normalize("") == "" and phones.display("") == ""
    assert phones.display(E164) == "(215) 555-0100"
    assert phones.display("215.555.0100") == "(215) 555-0100"  # saved before 0.48.0
    assert phones.display("ext. 12") == "ext. 12"  # unparseable older value, as typed
    rendered = Template("{% load portal %}{{ n|phone }}").render(Context({"n": E164}))
    assert rendered == "(215) 555-0100"


# --- every phone field ---------------------------------------------------------------------


@pytest.mark.django_db
def test_my_profile_phone_is_normalised_and_shown_formatted(client):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    client.post(
        reverse("my_profile"),
        {"section": "phone_add", "phone_type": "mobile", "number": "215.555.0100"},
    )
    phone = ContactMethod.objects.unscoped("t").get(person__user=owner, kind="phone")
    assert phone.value == E164
    assert ContactProfile.objects.unscoped("t").get(person__user=owner).phone == E164
    page = client.get(reverse("my_profile")).content.decode()
    assert "(215) 555-0100" in page
    # The same number typed another way is a duplicate.
    response = client.post(
        reverse("my_profile"),
        {"section": "phone_add", "phone_type": "home", "number": "+1 215 555 0100"},
    )
    assert "already on your list" in response.content.decode()
    response = client.post(
        reverse("my_profile"),
        {"section": "phone_add", "phone_type": "home", "number": "215-555-01"},
    )
    assert "too short" in response.content.decode()
    assert ContactMethod.objects.unscoped("t").filter(person__user=owner).count() == 1


@pytest.mark.django_db
def test_a_number_saved_before_0_48_still_counts_as_a_duplicate():
    owner = make_member(lots=[LotFactory()])
    with system_access("t"):
        person = Person.objects.get(user=owner)
    ContactMethod.objects.unscoped("t").create(
        person=person, kind="phone", value="(215) 555-0100", phone_type="home"
    )
    with pytest.raises(services.CommunityError, match="already"):
        services.add_contact_method(
            person, kind="phone", value="215-555-0100", phone_type="mobile", actor=owner
        )


@pytest.mark.django_db
def test_the_board_adding_a_phone_for_a_person_is_validated(rf):
    import time

    board = make_member(board=True)
    owner = make_member(lots=[LotFactory()])
    with system_access("t"):
        person = Person.objects.get(user=owner)
    # Someone else's details need the board member's fresh second factor (0.59.0).
    request = rf.post("/")
    request.user = board
    request.session = {
        "account_authentication_methods": [{"method": "mfa", "type": "totp", "at": time.time()}]
    }
    with pytest.raises(services.CommunityError, match="digits only"):
        services.add_contact_method(
            person,
            kind="phone",
            value="215-CALL-NOW",
            phone_type="home",
            actor=board,
            request=request,
        )
    method = services.add_contact_method(
        person,
        kind="phone",
        value="(610) 555-0199",
        phone_type="home",
        actor=board,
        request=request,
    )
    assert method.value == "+16105550199"


@pytest.mark.django_db
def test_another_owner_cannot_add_a_phone_to_someone_else():
    a = make_member(lots=[LotFactory()])
    b = make_member(lots=[LotFactory()])
    with system_access("t"):
        person_b = Person.objects.get(user=b)
    with pytest.raises(services.PermissionDenied):
        services.add_contact_method(
            person_b, kind="phone", value="215-555-0100", phone_type="home", actor=a
        )


@pytest.mark.django_db
def test_vendor_phone_is_validated_and_normalised(client):
    from operations import services as ops
    from operations.models import Vendor

    board = make_member(board=True)
    client.force_login(board)
    response = client.post(reverse("vendors"), {"name": "Fictional Mowing", "phone": "555"})
    assert response.status_code == 200 and "too short" in response.content.decode()
    assert not Vendor.objects.exists()
    response = client.post(
        reverse("vendors"), {"name": "Fictional Mowing", "phone": "(610) 555-0123"}
    )
    vendor = Vendor.objects.get()
    assert vendor.phone == "+16105550123"
    assert (
        "(610) 555-0123" in client.get(reverse("vendor_detail", args=[vendor.pk])).content.decode()
    )
    with pytest.raises(ops.OperationsError, match="digits only"):
        ops.save_vendor(vendor=vendor, actor=board, name="Fictional Mowing", phone="x")


@pytest.mark.django_db
def test_owners_cannot_save_a_vendor():
    from django.core.exceptions import PermissionDenied

    from operations import services as ops

    owner = make_member(lots=[LotFactory()])
    with pytest.raises(PermissionDenied):
        ops.save_vendor(actor=owner, name="Fictional", phone="215-555-0100")


@pytest.mark.django_db
def test_vendor_onboarding_contact_phone_is_normalised(settings):
    from operations import vendor_onboarding as vo
    from operations.onboarding_views import VendorInfoForm
    from operations.tests.vendor_helpers import enable

    enable(settings)
    manager = make_member(roles=[Role.MANAGER])
    vendor = vo.invite_vendor(
        name="Pond Pros (demo)",
        email="vendor@example.test",
        services="Pond care",
        vendor_type="contractor",
        actor=manager,
    )
    rnd = vendor.onboarding_rounds.get()
    vo.save_answers(rnd, {"contact_phone": "610.555.0142"})
    rnd.refresh_from_db()
    assert rnd.answers["contact_phone"] == "+16105550142"
    with pytest.raises(vo.OnboardingError, match="too short"):
        vo.save_answers(rnd, {"contact_phone": "555-0142"})
    form = VendorInfoForm({"contact_phone": "61O-555-0142"}, rnd=rnd)
    form.is_valid()
    assert "digits only" in " ".join(form.errors.get("contact_phone", []))
    form = VendorInfoForm({"contact_phone": "+1 610 555 0142"}, rnd=rnd)
    form.is_valid()
    assert form.cleaned_data["contact_phone"] == "+16105550142"


@pytest.mark.django_db
def test_text_alert_numbers_follow_the_same_rules():
    from django.core.exceptions import ValidationError

    from comms import sms

    assert sms.normalize_number("(215) 555-0100") == E164
    with pytest.raises(ValidationError, match="mobile number is too short"):
        sms.normalize_number("555-0100")


def test_the_register_import_checks_phones_the_same_way():
    from community import register_import

    assert register_import._valid_phone("215.555.0100")
    assert not register_import._valid_phone("12345")
    assert not register_import._valid_phone("215-555-CALL")
