"""Community settings as a workbook (D-RULESBOOK, owner 2026-12-12): the
board downloads every setting, fills in values and citations, uploads it,
sees every change first and confirms. Each change goes through
``services.set_rule`` (same checks, waiting loosenings, audit). Who may, hostile
files, the preview token (tied to the login, tamper-proof, an hour), rows left
out and why, and the counts audited without values. Fictional data only."""

from __future__ import annotations

import io
import zipfile

import pytest
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from audit.models import AuditEvent
from community import rules_workbook as rw
from community import services
from community.models import GoverningRule, Role
from community.rules import REGISTRY, rule
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db


def _book(rows, header=("Setting key", "Value", "Citation", "Notes"), title="Settings") -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append(list(header))
    for r in rows:
        ws.append(list(r))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


@pytest.fixture
def board():
    return make_member(board=True)


@pytest.fixture
def board2():
    return make_member(board=True)


# --- Who may --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "who",
    [
        lambda: make_member(lots=[LotFactory()]),
        lambda: make_member(roles=[Role.ARC_REVIEWER]),
        lambda: make_member(roles=[Role.SYSADMIN]),
        lambda: make_member(roles=[Role.AUDITOR]),
    ],
)
def test_only_the_board_may_download_check_or_save(who):
    user = who()
    with pytest.raises(PermissionDenied):
        rw.export_xlsx(actor=user)
    with pytest.raises(PermissionDenied):
        rw.check(_book([("vote.min_open_days", "10", "Bylaws § 2.11(a)", "")]), actor=user)
    with pytest.raises(PermissionDenied):
        rw.apply("x", actor=user)


@pytest.mark.parametrize("name", ["rules_workbook", "rules_workbook_download"])
def test_pages_refuse_non_board(client, name):
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    assert client.get(reverse(name)).status_code == 403


def test_save_page_refuses_non_board(client, board):
    token = rw.sign(
        rw.check_rows([{"row": 2, "key": "vote.min_open_days", "value": "10"}]), actor=board
    )
    owner = make_member(lots=[LotFactory()])
    client.force_login(owner)
    resp = client.post(reverse("rules_workbook_apply"), {"token": token})
    assert resp.status_code == 403
    assert not GoverningRule.objects.filter(key="vote.min_open_days").exists()


def test_anonymous_is_sent_to_sign_in(client):
    for name in ("rules_workbook", "rules_workbook_download"):
        resp = client.get(reverse(name))
        assert resp.status_code in (302, 403)
        assert "workbook" not in resp.content.decode().lower() or resp.status_code == 302


# --- Download -------------------------------------------------------------------------------


def test_download_has_every_setting_and_what_is_recorded(board):
    services.set_rule(
        key="vote.min_open_days", value="10", citation="Bylaws § 2.11(a)", actor=board
    )
    data = rw.export_xlsx(actor=board)
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["Settings", "How to use"]
    ws = wb["Settings"]
    header = [c.value for c in ws[1]]
    assert header == rw.HEADERS
    rows = {r[0]: r for r in ws.iter_rows(min_row=2, values_only=True)}
    assert set(rows) == set(REGISTRY)
    assert rows["vote.min_open_days"][4] == "10"
    assert rows["vote.min_open_days"][5] == "Bylaws § 2.11(a)"
    assert rows["vote.min_open_days"][3].startswith("Citation needed")
    assert rows["collections.min_balance_cents"][3].endswith("Board's call (citation optional)")
    # A3: rows that need attention come first.
    needs = [r[3].startswith("Needs attention") for r in ws.iter_rows(min_row=2, values_only=True)]
    assert needs == sorted(needs, reverse=True)


def test_downloaded_workbook_uploads_with_no_changes(board):
    services.set_rule(
        key="vote.min_open_days", value="10", citation="Bylaws § 2.11(a)", actor=board
    )
    result = rw.check(rw.export_xlsx(actor=board), actor=board)
    assert result.changes == [] and result.waiting == []
    assert result.left_out == [r for r in result.left_out if r.key == "dues.monthly_cents"]
    assert result.unchanged >= 1


def test_download_cells_cannot_run_as_formulas(board):
    services.set_rule(
        key="office.secretary_duties",
        value="Keeps the minutes.",
        citation="=HYPERLINK(1)",
        actor=board,
    )
    wb = load_workbook(io.BytesIO(rw.export_xlsx(actor=board)))
    cells = [c.value for row in wb["Settings"].iter_rows() for c in row]
    assert not any(isinstance(v, str) and v.startswith("=") for v in cells)
    # ... and the upload reads the citation back exactly.
    result = rw.check(rw.export_xlsx(actor=board), actor=board)
    assert all(r.key != "office.secretary_duties" for r in result.to_save)


def test_download_view_is_an_attachment_not_cached(client, board):
    client.force_login(board)
    resp = client.get(reverse("rules_workbook_download"))
    assert resp.status_code == 200
    assert "attachment" in resp["Content-Disposition"]
    assert "no-store" in resp["Cache-Control"]


# --- Checking -------------------------------------------------------------------------------


def test_check_sorts_rows_and_saves_nothing(board):
    data = _book(
        [
            ("vote.min_open_days", "10", "Bylaws § 2.11(a)", ""),
            ("payment_plan.default_days", "15", "Rules 5.7", "Draft rules"),
            ("arc.approvals_required", "1", "Board resolution 2027-01-15", ""),
            ("no.such_key", "3", "", ""),
            ("vote.min_open_days", "12", "", ""),
            ("dues.monthly_cents", "40", "Budget 2027", ""),
            ("requests.household_staff_see_private", "yes", "", ""),
            ("vote.allow_early_close", "maybe", "", ""),
            ("opcal.budget_meeting_days", "", "Bylaws § 4.4", ""),
        ]
    )
    result = rw.check(data, actor=board)
    assert [r.key for r in result.changes] == ["vote.min_open_days", "payment_plan.default_days"]
    assert [r.key for r in result.waiting] == ["arc.approvals_required"]
    left = {r.key: r.reason for r in result.left_out}
    assert set(left) == {
        "no.such_key",
        "vote.min_open_days",
        "dues.monthly_cents",
        "requests.household_staff_see_private",
        "vote.allow_early_close",
    }
    assert "more than once" in left["vote.min_open_days"]
    assert result.ignored_blank == 1
    assert not GoverningRule.objects.filter(
        key__in=["vote.min_open_days", "payment_plan.default_days"]
    ).exists()


def test_the_value_is_read_as_on_community_settings(board):
    result = rw.check_rows(
        [
            {"row": 2, "key": "vote.allow_early_close", "value": "Yes"},
            {"row": 3, "key": "vote.min_open_days", "value": "10"},
        ]
    )
    shown = {r.key: r.value for r in result.changes}
    assert shown == {"vote.allow_early_close": "true", "vote.min_open_days": "10"}


def test_blank_word_records_an_empty_value(board):
    result = rw.check_rows(
        [{"row": 2, "key": "office.secretary_duties", "value": "(blank)", "citation": "Bylaws"}]
    )
    assert [r.value for r in result.changes] == [""]


def test_header_aliases_and_any_sheet(board):
    data = _book(
        [("vote.min_open_days", "10", "Bylaws § 2.11(a)")],
        header=("Setting key", "Value to set", "Citation to record"),
        title="Portal settings",
    )
    result = rw.check(data, actor=board)
    assert result.sheet == "Portal settings"
    assert [(r.key, r.citation) for r in result.changes] == [
        ("vote.min_open_days", "Bylaws § 2.11(a)")
    ]


@pytest.mark.parametrize(
    "data, words",
    [
        (b"", "Choose the workbook"),
        (b"not a zip file at all", "not an Excel workbook"),
        (_book([("x", "y")], header=("Name", "Other")), "Setting key and Value"),
    ],
    ids=["empty", "not-a-zip", "no-key-column"],
)
def test_bad_files_get_one_plain_message(board, data, words):
    with pytest.raises(rw.WorkbookError, match=words):
        rw.check(data, actor=board)


def test_too_big_is_refused(board):
    with pytest.raises(rw.WorkbookError, match="MB or smaller"):
        rw.check(b"x" * (rw.MAX_BYTES + 1), actor=board)


def test_a_zip_bomb_is_refused(board):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("xl/worksheets/sheet1.xml", "0" * 60_000_000)
    with pytest.raises(rw.WorkbookError):
        rw.check(out.getvalue(), actor=board)


def test_macros_are_refused(board):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("xl/vbaProject.bin", b"\x00" * 10)
    with pytest.raises(rw.WorkbookError):
        rw.check(out.getvalue(), actor=board)


def test_too_many_rows_is_refused(board):
    rows = [("vote.min_open_days", "", "", "")] * (rw.MAX_ROWS + 2)
    with pytest.raises(rw.WorkbookError, match="too many rows"):
        rw.check(_book(rows), actor=board)


def test_a_formula_cell_is_read_as_its_text_never_run(board):
    data = _book([("office.secretary_duties", "=1+1", "Bylaws", "")])
    result = rw.check(data, actor=board)
    # data_only gives no cached value for a formula never calculated: blank,
    # so the setting is left as it is.
    assert result.to_save == []


# --- Preview token --------------------------------------------------------------------------


def test_token_is_tied_to_the_login(board, board2):
    token = rw.sign(
        rw.check_rows([{"row": 2, "key": "vote.min_open_days", "value": "10"}]), actor=board
    )
    with pytest.raises(rw.WorkbookError):
        rw.apply(token, actor=board2)
    assert not GoverningRule.objects.filter(key="vote.min_open_days").exists()


def test_a_changed_token_is_refused(board):
    token = rw.sign(
        rw.check_rows([{"row": 2, "key": "vote.min_open_days", "value": "10"}]), actor=board
    )
    with pytest.raises(rw.WorkbookError):
        rw.apply(token[:-3] + "abc", actor=board)


def test_an_old_token_is_refused(board, monkeypatch):
    token = rw.sign(
        rw.check_rows([{"row": 2, "key": "vote.min_open_days", "value": "10"}]), actor=board
    )
    monkeypatch.setattr(rw, "SIGN_MAX_AGE", -1)
    with pytest.raises(rw.WorkbookError, match="more than an hour"):
        rw.apply(token, actor=board)


def test_a_forged_payload_still_goes_through_every_check(board):
    # Signed by us but holding a row the preview would never let through.
    token = signing.dumps(
        {
            "u": board.pk,
            "n": "forged-once",
            "rows": [
                {"row": 2, "key": "requests.household_staff_see_private", "value": "true"},
                {"row": 3, "key": "dues.monthly_cents", "value": "1"},
            ],
            "sheet": "",
        },
        salt=rw.SIGN_SALT,
        compress=True,
    )
    out = rw.apply(token, actor=board)
    assert out["saved"] == 0 and len(out["left_out"]) == 2
    assert not GoverningRule.objects.filter(
        key__in=["requests.household_staff_see_private", "dues.monthly_cents"]
    ).exists()


# --- Saving ---------------------------------------------------------------------------------


def test_apply_saves_through_set_rule_with_citations(board):
    result = rw.check(
        _book(
            [
                ("vote.min_open_days", "10", "Bylaws § 2.11(a)", ""),
                ("payment_plan.default_days", "15", "Rules 5.7", "Draft rules"),
            ]
        ),
        actor=board,
    )
    out = rw.apply(rw.sign(result, actor=board), actor=board)
    assert out["saved"] == 2 and out["waiting"] == 0
    assert rule("vote.min_open_days") == 10 or str(rule("vote.min_open_days")) == "10"
    gr = GoverningRule.objects.get(key="payment_plan.default_days")
    assert (gr.value, gr.citation) == ("15", "Rules 5.7")
    changed = AuditEvent.objects.filter(action="community.rule_changed")
    assert changed.count() == 2
    imported = AuditEvent.objects.get(action="community.rules_imported")
    preview = imported.metadata.pop("preview")
    assert len(preview) == 24  # a hash of the preview's one-time id, nothing typed
    assert imported.metadata == {
        "saved": 2,
        "waiting": 0,
        "left_out": 0,
        "unchanged": 0,
        "changed_since_preview": 0,
    }


def test_a_loosening_waits_as_on_community_settings(board):
    result = rw.check_rows(
        [{"row": 2, "key": "arc.approvals_required", "value": "1", "citation": "Board res."}]
    )
    out = rw.apply(rw.sign(result, actor=board), actor=board)
    assert out == {**out, "saved": 0, "waiting": 1}
    assert not GoverningRule.objects.filter(key="arc.approvals_required", value="1").exists()


def test_a_tightening_saves_at_once(board):
    result = rw.check_rows(
        [{"row": 2, "key": "arc.approvals_required", "value": "3", "citation": "Board res."}]
    )
    assert [r.key for r in result.changes] == ["arc.approvals_required"]
    rw.apply(rw.sign(result, actor=board), actor=board)
    assert GoverningRule.objects.get(key="arc.approvals_required").value == "3"


def test_the_audit_holds_counts_not_values(board):
    result = rw.check_rows(
        [{"row": 2, "key": "office.secretary_duties", "value": "Secret words", "citation": "B"}]
    )
    rw.apply(rw.sign(result, actor=board), actor=board)
    ev = AuditEvent.objects.get(action="community.rules_imported")
    assert "Secret words" not in str(ev.metadata)


def test_the_whole_flow_through_the_pages(client, board):
    client.force_login(board)
    page = client.get(reverse("rules_workbook"))
    assert page.status_code == 200
    assert b'data-testid="rules-workbook-download"' in page.content
    upload = io.BytesIO(_book([("vote.min_open_days", "10", "Bylaws § 2.11(a)", "")]))
    upload.name = "oak-creek.xlsx"
    preview = client.post(reverse("rules_workbook"), {"file": upload})
    assert preview.status_code == 200
    body = preview.content.decode()
    assert 'data-testid="rules-workbook-changes"' in body
    assert "Bylaws § 2.11(a)" in body
    assert not GoverningRule.objects.filter(key="vote.min_open_days").exists()
    token = preview.context["token"]
    done = client.post(reverse("rules_workbook_apply"), {"token": token})
    assert done.status_code == 302
    assert done["Location"] == reverse("community_settings")
    assert GoverningRule.objects.get(key="vote.min_open_days").citation == "Bylaws § 2.11(a)"


def test_upload_page_refuses_other_file_types(client, board):
    client.force_login(board)
    upload = io.BytesIO(b"a,b\n")
    upload.name = "settings.csv"
    resp = client.post(reverse("rules_workbook"), {"file": upload})
    assert resp.status_code == 400
    assert b'data-testid="rules-workbook-error"' in resp.content
    assert b'data-testid="rules-workbook-changes"' not in resp.content


def test_settings_page_links_to_it_for_the_board_only(client, board):
    client.force_login(board)
    assert b'data-testid="rules-workbook-link"' in client.get(reverse("community_settings")).content
    manager = make_member(roles=[Role.MANAGER]) if hasattr(Role, "MANAGER") else None
    if manager is not None:
        client.force_login(manager)
        resp = client.get(reverse("community_settings"))
        assert b'data-testid="rules-workbook-link"' not in resp.content


def test_a_blank_notes_cell_keeps_the_notes_on_record(board):
    """0.103.0 review BUG-004: the download leaves Notes empty, so an upload
    erased every changed setting's notes."""
    from community import services as community

    community.set_rule(
        key="vote.min_open_days",
        value="8",
        citation="Bylaws § 2.11(a)",
        notes="Board resolution 2026-11",
        actor=board,
    )
    rows = [{"row": 2, "key": "vote.min_open_days", "value": "10", "citation": "Bylaws § 2.11(a)"}]
    rw.apply(rw.sign(rw.check_rows(rows), actor=board), actor=board)
    saved = GoverningRule.objects.get(key="vote.min_open_days")
    assert (saved.value, saved.notes) == ("10", "Board resolution 2026-11")


def test_a_long_run_of_empty_rows_ends_the_sheet(board):
    """0.103.0 review EXP-004: a sheet declaring a million rows is not walked."""
    blanks = [("", "", "", "")] * (rw.MAX_BLANK_RUN + 1)
    data = _book(
        [
            ("vote.min_open_days", "10", "Bylaws § 2.11(a)", ""),
            *blanks,
            ("payment_plan.default_days", "15", "Rules 5.7", ""),
        ]
    )
    result = rw.check(data, actor=board)
    assert [r.key for r in result.changes] == ["vote.min_open_days"]


# --- 0.103 review EXP-003 (0.104.0) -------------------------------------------------------


def _preview(board, rows):
    return rw.sign(rw.check(_book(rows), actor=board), actor=board)


def test_a_preview_is_confirmed_once(board):
    token = _preview(board, [("vote.min_open_days", "10", "Bylaws § 2.11(a)", "")])
    assert rw.apply(token, actor=board)["saved"] == 1
    with pytest.raises(rw.WorkbookError, match="already confirmed"):
        rw.apply(token, actor=board)


def test_a_token_without_its_one_time_id_is_refused(board):
    token = signing.dumps(
        {"u": board.pk, "rows": [], "sheet": ""}, salt=rw.SIGN_SALT, compress=True
    )
    with pytest.raises(rw.WorkbookError, match="expired"):
        rw.apply(token, actor=board)


def test_a_preview_stays_used_when_the_cache_forgets_it(board):
    from django.core.cache import cache

    token = _preview(board, [("vote.min_open_days", "10", "Bylaws § 2.11(a)", "")])
    assert rw.apply(token, actor=board)["saved"] == 1
    cache.clear()  # culled or restarted
    with pytest.raises(rw.WorkbookError, match="already confirmed"):
        rw.apply(token, actor=board)


def test_a_setting_changed_since_the_preview_is_left_out(board):
    from community.services import set_rule

    token = _preview(
        board,
        [
            ("vote.min_open_days", "10", "Bylaws § 2.11(a)", ""),
            ("payment_plan.default_days", "15", "Rules 5.7", ""),
        ],
    )
    # Someone else records a value after the preview was shown.
    set_rule(key="vote.min_open_days", value="12", citation="Bylaws § 2.11", actor=board)
    out = rw.apply(token, actor=board)
    assert out["saved"] == 1
    assert [r.key for r in out["left_out"]] == ["vote.min_open_days"]
    assert "since the preview" in out["left_out"][0].reason
    assert GoverningRule.objects.get(key="vote.min_open_days").value == "12"


def test_a_refused_confirm_can_be_tried_again(board, monkeypatch):
    token = _preview(board, [("vote.min_open_days", "10", "Bylaws § 2.11(a)", "")])
    real = rw._apply

    def boom(*a, **k):
        raise rw.WorkbookError("refused")

    monkeypatch.setattr(rw, "_apply", boom)
    with pytest.raises(rw.WorkbookError):
        rw.apply(token, actor=board)
    monkeypatch.setattr(rw, "_apply", real)
    assert rw.apply(token, actor=board)["saved"] == 1


def test_the_preview_value_is_checked_again_under_the_rules_lock(board):
    """Aikido #34: set_rule takes the row's lock first, then refuses when the
    value is not the one the preview showed (a change between the workbook's
    first look and the write)."""
    from community.services import CommunityError, set_rule

    set_rule(key="vote.min_open_days", value="12", citation="Bylaws § 2.11", actor=board)
    with pytest.raises(CommunityError, match="Changed by someone"):
        set_rule(
            key="vote.min_open_days",
            value="10",
            citation="Bylaws § 2.11(a)",
            expected=["", ""],
            actor=board,
        )
    set_rule(
        key="vote.min_open_days",
        value="10",
        citation="Bylaws § 2.11(a)",
        expected=["12", "Bylaws § 2.11"],
        actor=board,
    )


@pytest.mark.parametrize("auto", ["true", "false"])
def test_a_first_charge_date_and_its_posting_choice_save_together(board, auto):
    """The date turns on automatic posting (D-GOLIVE-FIXES): in one workbook the
    board's own row for it is saved first and stands, whichever row comes first."""
    result = rw.check(
        _book(
            [
                ("golive.first_charge_on", "2027-04-01", "Board resolution 2027-02", ""),
                ("dues.auto_post", auto, "", ""),
            ]
        ),
        actor=board,
    )
    out = rw.apply(rw.sign(result, actor=board), actor=board)
    assert out["saved"] == 2 and not out["left_out"]
    assert GoverningRule.objects.get(key="dues.auto_post").value == auto


def test_a_day_saved_before_its_limit_was_lowered_stays_in_the_workbook(board):
    """#796 point 5: it was left out as out of range although nobody had changed it."""
    GoverningRule.objects.create(key="dues.due_day", value="30", citation="Declaration 8 (QA)")
    row = {"row": 2, "key": "dues.due_day", "value": "30", "citation": "Declaration 8 (QA)"}
    same = rw.check_rows([row])
    assert same.unchanged == 1 and not same.left_out
    cited = rw.check_rows([{**row, "citation": "Declaration 8.1 (QA)"}])
    assert [r.key for r in cited.changes] == ["dues.due_day"]
    assert rw.check_rows([{**row, "value": "29"}]).left_out
