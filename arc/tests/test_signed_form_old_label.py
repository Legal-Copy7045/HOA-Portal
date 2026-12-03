"""0.64.0 review BUG-001: the US English pass renamed the signed form's label
("acknowledgement" to "acknowledgment"). Forms uploaded before keep the old
label and must stay hidden from other neighbors and in the scan queue."""

from __future__ import annotations

from arc import signoff_views
from documents import scan_queue


def test_every_label_a_signed_form_ever_had_is_hidden_from_neighbors():
    for label in (
        "Signed acknowledgment form",
        "Signed acknowledgement form",
        "Signed sign-off form",
    ):
        assert label in signoff_views.SIGNED_FORM_LABELS
        assert label in scan_queue.ARC_FORM_LABELS


def test_the_current_label_is_the_first():
    assert signoff_views.SIGNED_FORM_LABELS[0] == signoff_views.SIGNED_FORM
