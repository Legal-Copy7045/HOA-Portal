"""Saving the persona suite's emails and PDFs (PERSONA_OUTPUTS) and the index.
No database needed."""

from __future__ import annotations

import json

from django.core.mail import EmailMultiAlternatives

from regression.scenarios import outputs, outputs_index

PDF = b"%PDF-1.4\n% fictional\n"


def _message():
    m = EmailMultiAlternatives(
        subject="[Oak Creek] Meeting notice",
        body="Notice of the annual meeting.",
        to=["sole.owner@persona.example.com"],
        cc=["someone@example.com"],
    )
    m.attach_alternative("<p>Notice of the annual meeting.</p>", "text/html")
    m.attach("notice.pdf", PDF, "application/pdf")
    m.attach("agenda", "Agenda", "text/plain")
    return m


def test_nothing_is_saved_without_the_variable(monkeypatch):
    monkeypatch.delenv(outputs.ENV, raising=False)
    assert outputs.root() is None


def test_a_scenarios_emails_and_pdfs_are_saved_with_role_labels(tmp_path, monkeypatch):
    monkeypatch.setenv(outputs.ENV, str(tmp_path))
    assert outputs.root() == tmp_path
    name = outputs.folder_name(
        "regression/scenarios/test_notices_people.py::test_the_meeting_notice[paper_owner]",
        "paper_owner",
    )
    assert name == "notices_people__test_the_meeting_notice__paper_owner"
    folder = tmp_path / name
    counts = outputs.save(
        folder,
        meta={
            "test": "t",
            "persona": "paper_owner",
            "function": "notice.meeting",
            "area": "Notices",
        },
        messages=[_message()],
        pdfs=[("/finance/letter.pdf", PDF)],
        labels={"sole.owner@persona.example.com": "sole_owner"},
    )
    assert counts == {"emails": 1, "attachments": 2, "pdfs": 1}
    text = (folder / "email-01.txt").read_text()
    assert "To: persona:sole_owner" in text and "Cc: someone@example.com" in text
    assert "sole.owner@persona.example.com" not in text
    assert (folder / "email-01.html").read_text().startswith("<p>")
    assert (folder / "email-01-notice.pdf").read_bytes() == PDF
    assert (folder / "email-01-agenda").read_text() == "Agenda"
    assert (folder / "pdf-01.pdf").read_bytes() == PDF
    meta = json.loads((folder / "meta.json").read_text())
    assert meta["counts"] == counts and meta["area"] == "Notices"


def test_a_scenario_with_no_output_writes_no_folder(tmp_path):
    counts = outputs.save(tmp_path / "x", meta={}, messages=[], pdfs=[], labels={})
    assert counts == {"emails": 0, "attachments": 0, "pdfs": 0}
    assert not (tmp_path / "x").exists()


def test_the_index_groups_by_function_then_persona_and_links_every_file(tmp_path):
    for persona in ("paper_owner", "sole_owner"):
        outputs.save(
            tmp_path / outputs.folder_name(f"x/test_a.py::test_b[{persona}]", persona),
            meta={
                "test": f"x/test_a.py::test_b[{persona}]",
                "persona": persona,
                "function": "notice.meeting",
                "area": "Notices",
            },
            messages=[_message()],
            pdfs=[("/letter.pdf", PDF)],
            labels={},
        )
    assert outputs_index.main([str(tmp_path)]) == 0
    page = (tmp_path / "index.html").read_text()
    assert "<h2>Notices / notice.meeting</h2>" in page
    assert page.index("paper_owner") < page.index("sole_owner")
    assert "2 scenarios with output: 2 emails, 4 attachments, 2 PDFs" in page
    assert 'href="a__test_b__paper_owner/email-01.html"' in page
    assert 'href="a__test_b__sole_owner/pdf-01.pdf"' in page
    assert "email-01-notice.pdf" in page
