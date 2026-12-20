"""D108 incident records: declared, worked and closed by the board and
sysadmins, read by the auditor, refused to everyone else; append-only;
audited with ids and codes only; the board and sysadmins emailed; linked
from System status and on My items while open."""

import pytest
from django.core import mail
from django.core.exceptions import PermissionDenied
from django.urls import reverse

from audit.models import AuditEvent
from community.models import Role
from community.tests.factories import LotFactory, make_member
from core import incidents
from core.append_only import AppendOnlyError
from core.models import Incident, IncidentClosure, IncidentEntry, OpsEvent
from core.tests.ops_pages import ops_page

pytestmark = pytest.mark.django_db


@pytest.fixture
def people():
    return {
        "board": make_member(board=True),
        "sysadmin": make_member(roles=[Role.SYSADMIN]),
        "auditor": make_member(roles=[Role.AUDITOR]),
        "owner": make_member(lots=[LotFactory()]),
    }


def _declare(actor, **kw):
    data = {
        "title": "Outgoing email down",
        "kind": "operational",
        "severity": "sev3",
        "summary": "Provider tests show the relay refusing the key.",
    }
    data.update(kw)
    return incidents.declare(**data, actor=actor)


def test_declare_work_and_close_with_review(people, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        incident = _declare(people["sysadmin"])
    assert {m.to[0] for m in mail.outbox} == {people["board"].email, people["sysadmin"].email}
    assert "[Board]" in mail.outbox[0].subject and "relay" not in mail.outbox[0].body
    with django_capture_on_commit_callbacks(execute=True):
        incidents.add_entry(
            incident, kind="containment", text="Key revoked; new key saved.", actor=people["board"]
        )
        incidents.add_entry(
            incident,
            kind="severity",
            severity="sev2",
            text="Statements due.",
            actor=people["board"],
        )
    assert incidents.current_severity(incident) == "sev2"
    assert len(mail.outbox) == 4  # declared (2) + severity change (2)
    with django_capture_on_commit_callbacks(execute=True):
        incidents.close(
            incident,
            breach_assessment="none",
            cause="Key revoked at the provider.",
            review="Found by the provider tests within the hour.",
            actor=people["sysadmin"],
        )
    assert not incidents.is_open(incident)
    with pytest.raises(incidents.IncidentError):
        incidents.add_entry(incident, kind="note", text="late", actor=people["board"])
    actions = list(
        AuditEvent.objects.filter(action__startswith="incident.").values_list("action", "metadata")
    )
    names = {a for a, _ in actions}
    assert names == {
        "incident.declared",
        "incident.entry_added",
        "incident.severity_changed",
        "incident.closed",
    }
    for _, metadata in actions:
        assert "relay" not in str(metadata) and "Key revoked" not in str(metadata)
    keys = set(OpsEvent.objects.filter(key="incident").values_list("state", flat=True))
    assert keys == {"problem", "info", "recovered"}


def test_closing_needs_the_review_and_a_breach_assessment(people):
    incident = _declare(people["board"], kind="privacy", severity="sev1")
    with pytest.raises(incidents.IncidentError):
        incidents.close(
            incident, breach_assessment="", cause="x", review="y", actor=people["board"]
        )
    with pytest.raises(incidents.IncidentError):
        incidents.close(
            incident, breach_assessment="none", cause="", review="", actor=people["board"]
        )
    incidents.close(
        incident, breach_assessment="not_breach", cause="c", review="r", actor=people["board"]
    )
    with pytest.raises(incidents.IncidentError):
        incidents.close(
            incident, breach_assessment="none", cause="c", review="r", actor=people["board"]
        )


def test_records_are_append_only(people):
    incident = _declare(people["board"])
    entry = incidents.add_entry(incident, kind="note", text="n", actor=people["board"])
    closure = incidents.close(
        incident, breach_assessment="none", cause="c", review="r", actor=people["board"]
    )
    for row in (incident, entry, closure):
        with pytest.raises(AppendOnlyError):
            row.save()
        with pytest.raises(AppendOnlyError):
            row.delete()
    for model in (Incident, IncidentEntry, IncidentClosure):
        with pytest.raises(AppendOnlyError):
            model.objects.all().delete()


def test_only_board_and_sysadmins_declare_the_auditor_reads(people):
    for who in ("auditor", "owner"):
        with pytest.raises(PermissionDenied):
            _declare(people[who])
    incident = _declare(people["board"])
    with pytest.raises(PermissionDenied):
        incidents.add_entry(incident, kind="note", text="n", actor=people["auditor"])


def test_pages_and_links(client, people):
    incident = _declare(people["sysadmin"])
    url = reverse("incident_detail", args=[incident.pk])
    client.force_login(people["owner"])
    assert client.get(reverse("incidents")).status_code == 403
    assert client.get(url).status_code == 403
    client.force_login(people["auditor"])
    page = client.get(url).content.decode()
    assert "Outgoing email down" in page and "Add to the timeline" not in page
    assert client.post(url, {"step": "entry", "kind": "note", "text": "x"}).status_code == 403
    client.force_login(people["board"])
    response = client.post(url, {"step": "entry", "kind": "action", "text": "Relay switched."})
    assert response.status_code == 302 and incident.entries.count() == 1
    # Invalid: re-rendered with the error, nothing recorded.
    response = client.post(url, {"step": "close", "breach_assessment": "none"})
    assert response.status_code == 200 and not hasattr(
        Incident.objects.get(pk=incident.pk), "closure"
    )
    response = client.post(
        reverse("incidents"),
        {"title": "Backups failing", "kind": "operational", "severity": "sev2", "summary": "36 h."},
    )
    assert response.status_code == 302 and Incident.objects.count() == 2
    titles = [i.title for i in incidents.my_items(people["board"])]
    assert "Open incident: Backups failing" in titles
    assert incidents.my_items(people["auditor"]) == []
    client.force_login(people["sysadmin"])
    status = ops_page(client, "system_status").content.decode()
    assert 'id="open-incidents"' in status and url in status
