"""Phone, account and card numbers written in groups, kept from the AI (#514)."""

import time

import pytest

from core.contact_numbers import without


@pytest.mark.parametrize(
    "text, left",
    [
        ("Call +44 20 7946 0958", "Call [removed]"),
        ("Call +44 (0)20 7946 0958 now", "Call [removed] now"),
        ("Call 0044 20 7946 0958", "Call [removed]"),
        ("call 011 44 20 7946 0958", "call [removed]"),
        ("+49 30/1234567", "[removed]"),
        ("+44 20 2034 5678", "[removed]"),  # a group that looks like a year
        ("+44 20 7946 2034", "[removed]"),
        ("Account 125 000 1234", "[removed]"),
        ("acct. no. 12-3456-789", "[removed]"),
        ("routing number: 031 000 503", "[removed]"),
        ("my card ending in 4111 1111 1111 1111", "my [removed]"),
        ("pay with 4111-1111-1111-1111", "pay with [removed]"),
        ("account numbers 1234 5678 9012", "[removed]"),
        ("policy 12-34-2056-789", "[removed]"),
        ("account number 2012-2034-5678", "[removed]"),
        ("my IBAN is GB29 NWBK 6016 1331 9268 19 ok", "my IBAN is [removed] ok"),
        ("our account at First Bank is 1234 5678 9012", "our [removed]"),
        ("the account (1234 5678 9012)", "the [removed])"),
        ("from account 1234-5678-90 to 9876-5432-10", "from [removed] to [removed]"),
        # Broken over two lines (#520).
        ("Account 4400 1234\n5678 9012 was", "[removed] was"),
        (
            "Please send the refund to our reserve account 4400\n1234 5678 9012",
            "Please send the refund to our reserve [removed]",
        ),
        ("card 4111 1111 1111\n1111", "[removed]"),
        ("card 4111-1111-1111-\n      1111 ok", "[removed] ok"),
        ("4111 1111\n1111 1111", "[removed]"),
        ("GB29 NWBK 6016\n1331 9268 19 ok", "[removed] ok"),
        ("policy 12-34-\n56789", "[removed]"),
        ("policy 12-34\u00a0\n\u00a056789", "[removed]"),
        ("+44 20\n7946 0958", "[removed]"),
        ("In 2026\naccount 0012 3456 789", "In 2026\n[removed]"),
        ("Account number 1234\n5678", "[removed]"),
        ("Account number: 1234 56\n78 9012", "[removed]"),
        # On the line below its label (#520; the first two are from 0.170's letter check).
        ("Account:\n1234 5678", "[removed]"),
        ("Account number:\r\n\r\n1234 5678", "[removed]"),
        ("Account number at Lakeview Bank:\nnumber 1234 5678", "[removed]"),
        ("Account number at Lakeview Bank:\n1234 5678 was", "[removed] was"),
        ("The bank account at Lakeview Bank:\n1234-5678-90", "The bank [removed]"),
        ("Our reserve account is at Lakeview Bank\nNo. 1234 5678", "Our reserve [removed]"),
        ("Account number for 2026:\n- 1234 5678", "[removed]"),
        ("Dues for 2026\nAccount number 1234 5678", "Dues for 2026\n[removed]"),
        ("Account number:\n(1234) 5678 90", "[removed]"),
        ('Account number:\n"1234 5678 90"', '[removed]"'),
        ("Account numbers:\n- 1234 5678 90\n- 2345 6789 01", "[removed]\n- [removed]"),
        (
            "Account number 1234 5678\n44 of 44 homes voted yes",
            "[removed]\n44 of 44 homes voted yes",
        ),
        ("Account number 1234 5678\n10:30 am meeting", "[removed]\n10:30 am meeting"),
        ("Account number 1234 5678\n100-150 homes", "[removed]\n100-150 homes"),
        ("Account number 1234 5678\n10-12 homes", "[removed]\n10-12 homes"),
        ("Account number 1234 5678\n100 to 150 homes", "[removed]\n100 to 150 homes"),
        ("Account number 1234 5678\n12/31 is the date", "[removed]\n12/31 is the date"),
        # A bank's name, a bracket or a dash before it, and a plain list below (#530).
        ("account at First Bank 1234 5678 90", "[removed]"),
        ("account at Lakeview 1234 5678 90 was", "[removed] was"),
        ("account with First Bank and Trust no. 1234 5678 90", "[removed]"),
        ("the account (First Bank) 1234 5678 90", "the [removed]"),
        ("ACCOUNT NUMBER FIRST SAVINGS 0012 3456 78", "[removed]"),
        ("account number (savings) 0012 3456 78", "[removed]"),
        ("account at first bank (1234 5678 90)", "[removed])"),
        ("account - Hillcrest Credit Union - 1234 5678 90", "[removed]"),
        ("account \u2013 1234 5678 90", "[removed]"),
        ("Account number \u2014 1234 5678 90", "[removed]"),
        ("account at Lakeview Bank, N.A. 1234 5678 90", "[removed]"),
        ("account at 1st Hillcrest Bank 1234-5678-90 was", "[removed] was"),
        ("the account (LCB) 1234 5678 9012", "the [removed]"),
        ("account (1st Hillcrest Bank) 1234 5678 90", "[removed]"),
        ("Account numbers:\n1234 5678 90\n2345 6789 01", "[removed]\n[removed]"),
        (
            "Account numbers:\n1234 5678 90\n\n2345 6789 01\nThanks",
            "[removed]\n\n[removed]\nThanks",
        ),
        # What stands next to the number stays whole.
        ("Account numbers:\n1234 5678 90\n12 homes paid", "[removed]\n12 homes paid"),
        ("Account numbers:\n1234 5678 90\n2026-12-31", "[removed]\n2026-12-31"),
        ("account 1234 5678\n1. Roof", "[removed]\n1. Roof"),
        ("account 125-000-1234 5,000 dollars to reserves", "[removed] 5,000 dollars to reserves"),
        ("+44 20 7946 0958\n2027 budget", "[removed]\n2027 budget"),
        ("+44 20 7946 0958 14 Maple Court", "[removed] 14 Maple Court"),
        ("+44 20 7946 0958 2 times", "[removed] 2 times"),
        ("account 125 000 1234 2027 budget", "[removed] 2027 budget"),
    ],
)
def test_a_grouped_number_is_taken_out_whole(text, left):
    assert without(text) == left


@pytest.mark.parametrize(
    "text",
    [
        "Dues are $1,234,567.00",
        "125 000 1234",
        "The reserve account 2026-12-31 balance",
        "The operating account 2025 2026 2027",
        "The operating account 2025-26 2026-27",
        "Reserve account $125,000.00 and $43,000.00",
        "Change: +4 250 and +1 100",
        "Homes sold: +5 (2025-2026)",
        "Account 6100: 12 bills",
        "Account 5300 2026 budget",
        "Account 6100 2026-12-31",
        "account 6100\n2027 budget is $4,000",
        "account 6100 1,250 dollars",
        "account 6100\n1,250 dollars",
        "account 6100\n5300 bills",
        "account 6100\n12 homes",
        "account number 6100\n12 homes",
        "account number 6100\n2027 budget",
        "Account number 6100\n5300 bills were paid",
        "Account no. 6100\n1200 due in May",
        "Account numbers 6100\n5300\n4400",
        "Account numbers in the budget:\n6100 5300 4400",
        "Budget by account number\n6100 1200\n5300 4500",
        "Accounts past due:\n2024 12\n2025 10",
        "Accounts in the budget:\n6100 5300 4400",
        "Reserve account by quarter:\n1200 1300 1250 1400",
        "Account:\n2026-12-31",
        "Account 6100, spent by quarter:\n1200 1300 1250 1400",
        "Card payments by month\n1200 1300 1250",
        "account 6100\n1200-1500 dollars",
        "account 6100\n1200 1300 1250 1400",
        "2023 2024 2025 2026",
        "Transfer to account 6100 7/1/26",
        "the insurance policy 7/1/26 - 7/1/27",
        "policy 07/01/2026-07/01/2027 premium $9,000",
        "Reserve account: 125000.00 in 2026",
        "Mowing by quarter 5400 5400 5400 5400",  # passes a card's check digit (#535)
        "Mowing by quarter:\n5400\n5400\n5400\n5400",
        "Reserve account savings 1200 1300 1250 1400",
        "Move money from the operating account to savings 5000 5200 5400 by quarter",
        "loan from the bank 5000 5200 5400",
        "the loan (HOA) 2500 3000 4000",
        "account (YTD) 1200 1300 1400",
        "Reserve account at year end 1200 1300 1250 1400",
        "Transfer to the bank 1200 1300 1250",
        "Reserve account - savings goal $125,000.00",
        "Snow costs by quarter 1200 1300 1250 1400",
        "FY26 1200 1300 1250",
        "Charge to account 6100 125 homes at $40",
        "a loan of 125000 for 10 years, a loan 125000 10 years",
    ],
)
def test_figures_dates_and_years_stay(text):
    assert without(text) == text


def test_a_run_of_spaces_is_read_at_once():
    """No text a person can send keeps the server busy (part 24 review, SIR-501)."""
    start = time.process_time()
    without("account number" + " " * 45 + "\n\n\nthe loan no" + " " * 7900 + "x")
    without("account number at" + " \n" * 5000 + "account no " * 2000)
    without("aba." * 16000)
    without("account " + "at Bank and of the " * 900 + "x")
    without("account numbers:\n" + "1234 5678 90\n" * 700 + "account - (" + "bank " * 1500)
    assert time.process_time() - start < 2
