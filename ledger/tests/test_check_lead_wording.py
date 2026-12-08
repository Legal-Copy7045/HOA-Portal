"""Owner 2026-12-08: "Paying by check?" is an aside beside online payment.
With online payments off, a check is the only way, so the text says
"To pay, mail a check." (as My account does). Fictional data only."""

from __future__ import annotations

import pytest

from comms import paper_statements
from ledger import letters, payment_slips
from ledger.tests.test_accept_checks import _set, _text, online, w  # noqa: F401  (fixtures)
from payments import services as fees

pytestmark = pytest.mark.django_db
LINK = "https://portal.example.com/my-account/"


def test_email_lines_with_online_on_keep_the_aside(w, online):  # noqa: F811
    _set("yes")
    assert fees.email_pay_lines(pay_link=LINK)[-1].startswith("Paying by check? ")


def test_email_lines_with_online_off_say_to_mail_a_check(w):  # noqa: F811
    _set("yes")
    lines = fees.email_pay_lines(pay_link=LINK)
    assert lines and lines[0].startswith("To pay, mail a check. ")
    assert "Paying by check?" not in "\n".join(lines)


def test_no_check_line_when_checks_are_not_accepted(w):  # noqa: F811
    _set("no")
    assert fees.email_pay_lines(pay_link=LINK) == []


def test_statement_letter_and_slip_follow_online(w):  # noqa: F811
    _set("yes")
    text = _text(letters.statement_paragraphs(w["lot"])[0])
    assert "To pay, mail a check." in text and "Paying by check?" not in text
    assert "Pay by check:" in text


def test_statement_letter_with_online_on_keeps_the_aside(w, online):  # noqa: F811
    _set("yes")
    text = _text(letters.statement_paragraphs(w["lot"])[0])
    assert "Paying by check?" in text and "To pay, mail a check." not in text


def test_slips_and_paper_covering_letter_follow_online(w):  # noqa: F811
    _set("yes")
    paras = "\n".join(str(t) for _s, t in payment_slips._paragraphs(w["lot"], 2027))
    assert "To pay, mail a check." in paras and "Pay by check: " in paras
    assert "To pay, mail a check." in paper_statements.body()


def test_paper_covering_letter_with_online_on(w, online):  # noqa: F811
    _set("yes")
    assert "Paying by check?" in paper_statements.body()
