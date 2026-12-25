"""Audit actions of the Inbox pages (0.70.0 part 3), registered next to the
code that records them (as governance.vote_documents does). Metadata: ids,
counts, kinds and keyed hashes only, never an address, subject or text."""

from __future__ import annotations

from audit import actions as audit_actions

_ACTIONS = (
    ("inbox.person_linked", "An Inbox email linked to a person", ("email_id", "person_id")),
    (
        "inbox.save_address_proposed",
        "Saving an Inbox sender's address for a person proposed",
        ("email_id", "person_id", "address_hash", "proposal_id"),
    ),
    (
        "inbox.save_address_decided",
        "A proposed address from the Inbox approved or refused by a second board member",
        ("email_id", "person_id", "proposal_id", "approved", "alone_in_setup_mode"),
    ),
    (
        "inbox.address_saved",
        "An Inbox sender's address saved for a person by one board member or the manager "
        "with a fresh check",
        ("email_id", "person_id", "address_hash", "action_id"),
    ),
    (
        "inbox.new_item",
        "An item made from an Inbox email",
        ("email_id", "kind", "item_id", "files", "staff_filed"),
    ),
    # D179 (owner 2026-12-08): "Turn into an owner question" in one step.
    (
        "inbox.to_question",
        "An Inbox email turned into an owner question in one step",
        ("email_id", "item_id"),
    ),
    (
        "inbox.settings_changed",
        "Inbox settings changed (keeping period, management company name)",
        ("field", "months"),
    ),
    (
        "inbox.topic_saved",
        "A topic address added or switched on or off",
        ("topic_id", "kind", "active", "arc_reviewers_see", "read_by_ai"),
    ),
    # D-EMAIL-DOC: kinds, counts and field names, never what was read.
    (
        "inbox.document_read",
        "The files of an Inbox email read by AI, as a suggestion",
        ("email_id", "count", "kinds", "fields", "automatic"),
    ),
    # Inbox speed (0.74.0): ids, counts and dates only.
    (
        "inbox.claimed",
        "Handling an Inbox email (and its conversation)",
        ("email_id", "count", "from_user_ids"),
    ),
    (
        "inbox.taken_over",
        "Took over an Inbox email from someone else, with a note",
        ("email_id", "count", "from_user_ids"),
    ),
    ("inbox.released", "Stopped handling an Inbox email", ("email_id", "count")),
    ("inbox.snoozed", "Inbox email snoozed until a date", ("email_id", "until")),
    ("inbox.snooze_ended", "Inbox email back from snooze", ("email_id",)),
    ("inbox.follow_up_set", "Follow-up reminder set on an Inbox email", ("email_id", "until")),
    (
        "inbox.follow_up_done",
        "Follow-up reminder on an Inbox email done",
        ("email_id", "action_id"),
    ),
    ("inbox.rule_created", "Inbox filing rule created", ("rule_id",)),
    ("inbox.rule_on", "Inbox filing rule switched on", ("rule_id",)),
    ("inbox.rule_off", "Inbox filing rule switched off", ("rule_id",)),
    ("inbox.saved_reply_created", "Saved reply created", ("reply_id",)),
    ("inbox.saved_reply_changed", "Saved reply changed", ("reply_id",)),
    ("inbox.saved_reply_archived", "Saved reply archived", ("reply_id",)),
    ("inbox.saved_reply_unarchived", "Saved reply unarchived", ("reply_id",)),
    ("inbox.digest_choice", "Daily Inbox email turned on or off for one's own login", ("daily",)),
    ("inbox.digest_sent", "Daily Inbox emails sent to the board", ("sent", "failed")),
)

for _name, _text, _fields in _ACTIONS:
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))
