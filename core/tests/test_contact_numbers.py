"""Phone, account and card numbers written in groups, kept from the AI (#514)."""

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
        # What stands next to the number stays whole.
        ("account 125-000-1234 5,000 dollars to reserves", "[removed] 5,000 dollars to reserves"),
        ("+44 20 7946 0958\n2027 budget", "[removed]\n2027 budget"),
        ("+44 20 7946 0958 14 Maple Court", "[removed] 14 Maple Court"),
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
        "2023 2024 2025 2026",
    ],
)
def test_figures_dates_and_years_stay(text):
    assert without(text) == text
