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
        "inbox.new_item",
        "An item made from an Inbox email",
        ("email_id", "kind", "item_id", "files"),
    ),
    (
        "inbox.settings_changed",
        "Inbox settings changed (keeping period, management company name)",
        ("field", "months"),
    ),
    (
        "inbox.topic_saved",
        "A topic address added or switched on or off",
        ("topic_id", "kind", "active", "arc_reviewers_see"),
    ),
    (
        "inbox.purge_approval_requested",
        "A purge of stored original emails waits for a second board member (High)",
        ("proposal_id", "months"),
    ),
    (
        "inbox.purge_approval_decided",
        "A second board member approved or refused a purge of stored original emails",
        ("proposal_id", "months", "approved"),
    ),
)

for _name, _text, _fields in _ACTIONS:
    audit_actions.register(audit_actions.ActionSpec(_name, _text, frozenset(_fields)))
