"""The meeting notice reads "notice of the annual owners' meeting", never
"a annual" (found by the persona outputs review, 0.84.0)."""

import pytest

from governance import services as gov
from governance.tests.test_calendar_meetings import meeting, w  # noqa: F401

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind", ["annual", "special", "board"])
def test_the_notice_wording_reads_well_for_every_kind(w, kind):  # noqa: F811
    _subject, body, _facts = gov.meeting_notice_wording(meeting(w, kind=kind))
    assert "notice of a " not in body
    assert "gives notice of the " in body
