"""Sign-in for every persona (D5, D6, D59): password then authenticator code."""

import pytest
from django.urls import reverse

from regression.scenarios import personas as P

pytestmark = pytest.mark.django_db

WITH_MFA = [k for k in P.LOGINS if k != "unenrolled"]


@pytest.mark.scenario("auth.sign_in")
@pytest.mark.parametrize("who", WITH_MFA)
def test_every_persona_signs_in_with_password_and_code(world, as_, effects, who):
    client = as_(who)
    assert client.session["_auth_user_id"] == str(world.user(who).pk)
    events = effects.audit("auth.login")
    assert events and events[-1].actor_id == world.user(who).pk
    factor = "phone_sms" if world[who].phone else "totp"
    assert events[-1].metadata == {"method": "password", "factor": factor}
    response = client.get(reverse("home"))
    assert response.status_code in (200, 302), who
