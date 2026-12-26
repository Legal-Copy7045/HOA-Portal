"""Catch-up part 41: the emergency sheet's lines, masked bank rules, the update log, the scan
reader, off-site backups and R2 moves. Fictional data only."""

from __future__ import annotations

import pytest
from django.urls import reverse

from community.models import Role
from community.tests.factories import make_member
from core import emergency_answers, maskcopy_fields
from core.models import EmergencySheetAnswer
from core.tests.test_emergency_sheet import _client, _fresh

pytestmark = pytest.mark.django_db


# --- The emergency sheet's lines (#643) ---------------------------------------------------------


def test_the_first_lines_are_saved_only_after_a_fresh_check():
    admin = make_member(board=True, roles=[Role.SYSADMIN])
    page, line = reverse("emergency_sheet_lines"), {"seen": "", "line-server": "Safe in the attic"}
    client = _client(admin)
    refused = client.post(page, line)
    assert refused.status_code == 302 and refused["Location"] == page  # which asks for the check
    assert not EmergencySheetAnswer.objects.exists()
    _fresh(client)
    assert client.get(page).status_code == 200
    session = client.session  # a long form: the check is over when it is saved
    session["account_authentication_methods"] = []
    session.save()
    client.post(page, line)
    assert EmergencySheetAnswer.objects.count() == 1


@pytest.mark.parametrize(
    "text", ["combination of the safe 12-34-56", "Code for Morgan's safe 7 21 33, Casey knows"]
)
def test_a_combination_after_words_is_refused(text):
    assert "looks like a password" in emergency_answers.problem(text)


@pytest.mark.parametrize(
    "text", ["Codes printed on 12-24-26, in the safe", "Code is with Casey 717-555-0100"]
)
def test_a_day_or_a_phone_number_after_words_is_fine(text):
    assert emergency_answers.problem(text) == ""


def test_a_masked_bank_rule_fits_no_line_by_accident():
    from core.maskcopy import _Masker

    category = maskcopy_fields.FIELDS["ledger.CodingRule"]["contains"]
    from ledger.models import CodingRule

    field = CodingRule._meta.get_field("contains")
    masked = _Masker("default", b"salt").value(category, "LAKEVIEW POWER", field, 1)
    assert masked.startswith("masked") and "lakeview" not in masked.lower()


# --- Quoted secrets in the update log (#615) ----------------------------------------------------


@pytest.mark.parametrize(
    "line",
    [
        r'KEY="ab"\\,Zq7',
        r'KEY="ab"\\}Zq7',
        r"KEY=\\'\''Zq7 Zq7' done",
        r"DB_PASS \\'\''Zq7 Zq7' done",
        r"KEY=\\'it\'s Zq7' done",
        r"KEY='it'\''s Zq7' done",
    ],
)
def test_a_quoted_secret_is_hidden_whole(line):
    from core import log_clean

    assert "Zq7" not in log_clean.clean_line(line)


def test_what_follows_a_quoted_secret_still_reads_in_a_list():
    from core import log_clean

    line = r'"{\"key\": \"x\", \"host\": \"mail\"}" sent'
    assert log_clean.clean_line(line) == r'"{\"key\": [hidden], \"host\": \"mail\"}" sent'


# --- Off-site backups and copies in R2 (#590, #615, #618) ---------------------------------------


def test_a_lock_on_the_files_sent_last_leaves_the_whole_backup(monkeypatch):
    from core import offsite
    from core.tests.test_offsite_prune_lock import _Versioned

    client = _Versioned(locked=("HMAC-SHA256",))
    monkeypatch.setattr(offsite, "_client", lambda: client)
    monkeypatch.setattr(offsite, "bucket", lambda: "backups")
    assert offsite.remove_backup("2026-11-01T0230Z") == (0, 1)
    assert client.deleted == []


def test_a_clean_up_stays_with_the_storage_it_listed(monkeypatch, settings):
    from django.core.management import call_command

    from core import backup_schedule, offsite

    settings.BACKUP_S3_BUCKET = "old-storage"
    old, asked = ["2025-01-01T0230Z", "2025-01-02T0230Z"], []

    def remove(stamp):
        asked.append(offsite.bucket())
        settings.BACKUP_S3_BUCKET = "new-storage"
        return (1, 0)

    monkeypatch.setattr(offsite, "configured", lambda: True)
    monkeypatch.setattr(offsite, "listed", lambda: (old, frozenset(), []))
    monkeypatch.setattr(backup_schedule, "plan_for", lambda *a, **k: old)
    monkeypatch.setattr(offsite, "remove_backup", remove)
    call_command("prune_offsite_backups")
    assert asked == ["old-storage", "old-storage"]
    assert offsite.bucket() == "new-storage"


def test_the_schedule_counts_both_lists_of_one_moment(monkeypatch):
    from core import backup_points, backup_schedule

    day, older = "2026-12-01T0230Z", "2025-01-01T0230Z"
    first = {"offsite": [{"stamp": day, "size_kb": 1, "version": ""}], "offsite_older": [older]}
    after = {"offsite": first["offsite"], "offsite_older": []}  # refreshed in between
    reads = iter([first])
    monkeypatch.setattr(backup_points, "_stored", lambda: next(reads, after))
    assert backup_schedule.will_keep()["offsite"]["have"] == 2


def test_a_move_only_asked_for_put_no_copy_in_r2():
    from core import file_store
    from core.models import HostTask

    task = HostTask.objects.create(
        kind="files_to_r2", requested_by=make_member(roles=[Role.SYSADMIN])
    )
    assert not file_store._copied_to_r2()
    HostTask.objects.filter(pk=task.pk).update(state="failed")  # it may have copied some
    assert file_store._copied_to_r2()


# --- The scan reader (#618) ---------------------------------------------------------------------


@pytest.mark.parametrize(("answer", "away"), [(b"", True), (b'{"sizes": [50]}\n\x89PNG', False)])
def test_a_reader_that_stopped_before_it_answered_is_away(tmp_path, answer, away):
    import socket
    import threading

    from core import pdf_reader

    address = str(tmp_path / "s")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listening:
        listening.bind(address)
        listening.listen(1)

        def stop():
            conn, _ = listening.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(answer)

        thread = threading.Thread(target=stop)
        thread.start()
        with pytest.raises(pdf_reader.ReaderError) as told:
            pdf_reader.draw_page(b"%PDF-1.4", 1, address=address)
        thread.join()
    assert isinstance(told.value, pdf_reader.ReaderAway) is away
