"""What the masker does with every field that can hold text (D132).

Every CharField, TextField, EmailField, URLField, SlugField, FileField,
JSONField, BinaryField and GenericIPAddressField of every model is listed
here, or its whole table is dropped (``DROPPED``). A field added without a
classification fails ``core/tests/test_maskcopy.py`` (the completeness test),
so nothing new reaches the test box by default. simple_history's historical
tables take their model's classification (``history_change_reason`` is free
text, ``history_type`` a code).

The categories (core/maskcopy.py applies them):

* ``KEEP``: codes, states, amounts, dates as text, citations, settings,
  identifiers the portal makes itself. Kept as they are.
* ``NAME`` / ``ORG`` / ``EMAIL`` / ``PHONE``: a consistent fictional person,
  business, person-N@example.invalid address or 555-01xx number. The same real value
  maps to the same fictional one everywhere in one copy, differently in the
  next copy (a random salt per copy).
* ``STREET``: a home's street address: the house number is kept, the street
  name becomes a fictional one (the 44 homes, their numbers and lots stay).
  ``ADDRESS``: a mailing address (one or more lines): a fictional address.
  ``CITY`` / ``ZIP``: a fictional town and ZIP code. ``TOWN_LINE``: a
  "Town, ST 12345" line: a fictional one that still reads as one (0.64.1).
* ``CONTACT``: an email address or a phone number, whichever it is.
* ``TEXT``: free text people typed: placeholder text of about the same
  length (empty stays empty).
* ``FILE``: an uploaded file: a placeholder of the same type, written on the
  test box; ``FILENAME`` the name shown; ``FILE_SHA`` its checksum.
* ``REF``: an outside reference (Stripe ids, bank ids, policy numbers): a
  meaningless value with the same prefix, consistent within the copy.
* ``HASH``: a keyed hash or a token's hash: re-hashed with the copy's salt
  (equal stays equal, nothing opens a link or matches a real address).
* ``CLEAR``: emptied (meeting links, stored bank tokens, sealed values).
* ``LAST4``: the last four digits of an account: "0000".
* ``PASSWORD``: an unusable password (test logins are set up fresh).
* ``JSON_TEXT``: JSON whose text values people typed: every string becomes
  placeholder text, except a number, a date, a checksum, a plain yes or no, and
  a code under a name the portal itself writes codes to (``_CODE_KEYS`` in
  core/maskcopy.py); keys and numbers are kept.
* ``DEFAULT``: free text the portal has its own wording for: replaced by that
  default wording (``DEFAULT_VALUES``), so the test box still reads sensibly.
"""

from __future__ import annotations

KEEP = "keep"
NAME = "name"
ORG = "org"
EMAIL = "email"
PHONE = "phone"
STREET = "street"
ADDRESS = "address"
CITY = "city"
ZIP = "zip"
TOWN_LINE = "town_line"
CONTACT = "contact"
TEXT = "text"
FILE = "file"
FILE_KEEPNAME = "file_keepname"  # vendor files: the name is a random id bound to the blob
FILENAME = "filename"
FILE_SHA = "file_sha"
REF = "ref"
HASH = "hash"
CLEAR = "clear"
LAST4 = "last4"
PASSWORD = "password"  # noqa: S105  # nosec B105 - a category name, not a password
JSON_TEXT = "json_text"
DEFAULT = "default"

CATEGORIES = frozenset(
    {
        KEEP,
        NAME,
        ORG,
        EMAIL,
        PHONE,
        STREET,
        ADDRESS,
        CITY,
        ZIP,
        TOWN_LINE,
        CONTACT,
        TEXT,
        FILE,
        FILE_KEEPNAME,
        FILENAME,
        FILE_SHA,
        REF,
        HASH,
        CLEAR,
        LAST4,
        PASSWORD,
        JSON_TEXT,
        DEFAULT,
    }
)

# ``DEFAULT`` fields: (model label, field) -> (module, constant) holding the
# portal's own wording. Read when a copy is masked, never at import.
DEFAULT_VALUES: dict[tuple[str, str], tuple[str, str]] = {
    ("community.WelcomeLetterVersion", "subject"): ("community.welcome_letter", "DEFAULT_SUBJECT"),
    ("community.WelcomeLetterVersion", "body"): ("community.welcome_letter", "DEFAULT_BODY"),
}

# The portal's own sentence a page goes by, kept as it is in a ``TEXT`` field:
# (model label, field) -> (module, constant). Anything else there is masked.
OWN_WORDS: dict[tuple[str, str], tuple[str, str]] = {
    ("arc.Decision", "conditions"): ("arc.services", "PERMIT_TO_CHECK"),
}

# Tables emptied in the copy: sign-in secrets, sessions, devices, queues,
# every Keys-and-connections credential, source addresses, and the sealed
# pool of secret choices (sealed under production's key; D68).
DROPPED: frozenset[str] = frozenset(
    {
        "sessions.Session",
        "core.PortalPresence",  # who is using this portal now (D-BUSY)
        "procrastinate.ProcrastinateJob",
        "procrastinate.ProcrastinateEvent",
        "procrastinate.ProcrastinatePeriodicDefer",
        "account.EmailConfirmation",
        "mfa.Authenticator",  # passkeys, authenticator apps and recovery codes
        "axes.AccessFailureLog",
        "axes.AccessAttempt",
        "axes.AccessLog",
        "core.CredentialChange",
        "core.CredentialValue",
        "core.CredentialDecision",
        "core.CredentialReseal",  # values sealed again under a new KEK (D136)
        # Claude connections (D-CONNECTOR) never reach the test box.
        "accounts.ConnectorGrant",
        "accounts.ConnectorCode",
        "accounts.ConnectorClient",
        "audit.AuditEventNetwork",  # source IP addresses
        "comms.PushSubscription",
        "comms.SmsVerification",
        "comms.HelperText",  # who texted the helper: never answered from a copy
        "comms.TextMessage",  # texts waiting or sent: never sent again from a copy
        # Testers (D163): a test system's own list, never copied.
        "comms.Tester",
        # The test phone (b085): each server's own, never copied.
        "comms.TestPhone",
        "governance.PendingSecretChoice",
        # D164: send and retry counters (keyed client-address hashes).
        "accounts.PhoneCodeEvent",
        # BUG-001: holds on new passkeys and apps (their authenticators are dropped).
        "accounts.AuthenticatorHold",
        # D-CHAIN: production's record chain (seals, anchors, results); the
        # copy was rewritten by the masker, so the test box starts its own.
        "core.ChainEpoch",
        "core.ChainSeal",
        "core.ChainWatermark",
        "core.ChainAnchor",
        "core.ChainVerification",
        # 0.78.0: search words (a searched name may be a person's): never
        # copied to the test box.
        "analytics.SearchWord",
        # D182: each site keeps its own environment colour; production's rows
        # never reach the test box (and a row is only read where its
        # fingerprint matches the running server).
        "core.EnvironmentAppearance",
        # D178: held messages' sealed content (production's keys): never copied.
        "comms.HeldPayload",
        # D-SENT-LIST: production's email subjects and shortened addresses.
        "comms.SentEmailDetail",
        # D-SENDREC (Aikido PR 233): production's pending sends must never be
        # swept again on the test box.
        "comms.AfterCommitSendAttempt",
        "comms.AfterCommitSend",
        # Catch-up #290: production's board notices not sent yet must never go out from the
        # test box; their words may name owners.
        "comms.BoardNotice",
        # D-FAILED-WORK: production's jobs, runs and server tasks, not the test box's.
        "core.FailedWork",
        # D-EMERGENCY-SHEET: production's paper; the test box has its own address, people
        # and keys, so production's rows would call its sheet out of date.
        "core.EmergencySheet",
        "core.EmergencySheetEvent",
        "core.EmergencySheetAnswer",
        # D-AI-PAID-KEY: said about production's Gemini key; the test box has its own.
        "core.AIKeyPlan",
        "core.AIPlanWarning",
    }
)
# Tables of apps that are installed only sometimes (the Django admin, behind
# ADMIN_ENABLED): emptied by table name whenever the copy has them, whether or
# not the app is installed where the masker runs.
DROPPED_TABLES: tuple[str, ...] = ("django_admin_log",)
# The order rows are deleted in (children before the rows they point at).
DROP_ORDER: tuple[str, ...] = (
    "accounts.ConnectorGrant",
    "accounts.ConnectorCode",
    "accounts.ConnectorClient",
    "procrastinate.ProcrastinateEvent",
    "procrastinate.ProcrastinatePeriodicDefer",
    "procrastinate.ProcrastinateJob",
    "core.CredentialDecision",
    "core.CredentialReseal",
    "core.CredentialValue",
    "core.CredentialChange",
    "sessions.Session",
    "core.PortalPresence",
    "account.EmailConfirmation",
    "accounts.AuthenticatorHold",
    "mfa.Authenticator",
    "axes.AccessFailureLog",
    "axes.AccessAttempt",
    "axes.AccessLog",
    "audit.AuditEventNetwork",
    "comms.PushSubscription",
    "comms.SmsVerification",
    "comms.HelperText",
    "comms.TextMessage",
    "comms.Tester",
    "comms.TestPhone",
    "governance.PendingSecretChoice",
    "accounts.PhoneCodeEvent",
    "core.ChainEpoch",
    "core.ChainSeal",
    "core.ChainWatermark",
    "core.ChainAnchor",
    "core.ChainVerification",
    "analytics.SearchWord",
    "core.EnvironmentAppearance",
    "comms.HeldPayload",
    "comms.SentEmailDetail",
    "comms.AfterCommitSendAttempt",
    "comms.AfterCommitSend",
    "comms.BoardNotice",
    "core.FailedWork",
    "core.EmergencySheetEvent",
    "core.EmergencySheet",
    "core.EmergencySheetAnswer",
    "core.AIKeyPlan",
    "core.AIPlanWarning",
)

K = KEEP
SIGN = {"signing_kind": KEEP, "signing_as": TEXT, "signing_address": STREET}
FIELDS: dict[str, dict[str, str]] = {
    # --- Django and third-party apps -----------------------------------------------------
    "auth.Permission": {"name": K, "codename": K},
    "auth.Group": {"name": K},
    "contenttypes.ContentType": {"app_label": K, "model": K},
    "account.EmailAddress": {"email": EMAIL},
    # --- core ----------------------------------------------------------------------------
    "core.WorkflowEvent": {
        "workflow": K,
        "object_id": K,
        "action": K,
        "from_state": K,
        "to_state": K,
        "note": TEXT,
    },
    "core.Heartbeat": {"name": K},
    "core.ErrorSignature": {
        "fingerprint": K,
        "exc_type": K,
        "route": K,
        "method": K,
        "where": K,
        "release": K,
        "frames": K,
    },
    # Error reports (0.82.0): event names, codes and code locations, cleaned
    # (core/log_clean.py) when stored; no personal data to mask.
    "core.IssueRecord": {
        "fingerprint": K,
        "kind": K,
        "level": K,
        "source": K,
        "event": K,
        "exc_type": K,
        "where": K,
        "frames": K,
        "details": K,
        "release": K,
    },
    # D-JOB-LOG: job names, codes and results, cleaned (core/job_log.py) when stored.
    "core.JobRun": {"task": K, "outcome": K, "said": K, "events": K},
    "core.WorkerLife": {"reason": K, "detail": K, "release": K},
    "core.AlertState": {"name": K},
    "core.FeatureSetting": {"key": K},
    "core.UpdateStatus": {
        "branch": K,
        "running_commit": K,
        "latest_commit": K,
        "latest_version": K,
        "changes": K,
        "state": K,
        "message": K,
        "host_security": K,
        "host_resources": K,
        "backup_points": K,
        # Production's agent key: the test box's own agent publishes its own.
        "agent_public_key": CLEAR,
        "release_notes": K,
        "releases_url": K,
        # D198: a preview's tag, commit and draft notes (the repository's own text).
        "preview": K,
        # 0.91.2 (D206): the agent's own words about a failed check; no personal data.
        "check_error": K,
        # D-AUTOINSTALL: the release commit the last install went for (an identifier).
        "auto_install_commit": K,
        # D-CODE-KEY: production's own key; the test box's agent writes its own.
        "code_key_state": CLEAR,
        "code_key_public": CLEAR,
    },
    "core.HostTask": {
        "kind": K,
        "dataset": K,
        "backup": K,
        "state": K,
        "summary": K,
        "output_tail": K,
        "progress": K,
        "reason": TEXT,  # 0.88.0: typed by the sysadmin (Start a new records integrity run)
        # D198: the preview tag and commit the agent found (identifiers, never typed).
        "preview_tag": K,
        "preview_commit": K,
        # Sealed for production's agent (a token, a passphrase, a kit): never copied.
        "payload": CLEAR,
        "sealed_input": CLEAR,
    },
    "core.DemoSeed": {"dataset": K},
    "core.DemoPersona": {"key": K, "label": K},
    "core.OpsEvent": {"kind": K, "key": K, "state": K, "message": K},
    "core.OpsTally": {"name": K, "last_code": K},
    "core.GrowthSnapshot": {"largest_tables": K, "disk_source": K},
    "core.TestCopyState": {
        "box_public_key": K,
        "production_public_key": K,
        "last_sent_stamp": K,
        "loaded_stamp": K,
        "loaded_release": K,
        "heartbeat_version": K,
        "box_heartbeat": K,  # signed: a release number and two times
    },
    # --- accounts ------------------------------------------------------------------------
    "accounts.User": {
        "password": PASSWORD,
        "email": EMAIL,
        "theme_mode": K,  # D182: a display choice
        "color_scheme": K,
        "helper": K,  # D-HELPERS: a display choice
        "temp_unit": K,  # D-WEATHER-WIDGET: a display choice
        "wind_unit": K,
        "inbox_sort": K,  # D-INBOX-SORT: a display choice
    },
    "accounts.Invitation": {"email": EMAIL, "token_hash": HASH, "past_hashes": CLEAR},
    "accounts.MfaReset": {"verification_method": K, "code_hash": HASH},
    "accounts.AccountRecovery": {"cancel_reason": K},
    "accounts.RecoveryLink": {"purpose": K, "token_hash": HASH},
    # D164: the numbers sign-in codes go to become fictional 555-01xx numbers.
    "accounts.PhoneSignIn": {"number": PHONE, "previous_number": PHONE},
    # --- audit: the structure is kept; ids only (CLAUDE.md), addresses dropped -----------
    # 0.109.0 (D-ACTIVITY): background job runs, task names and states only.
    "audit.WorkerJob": {"task": K, "status": K},
    "audit.WorkerDay": {"task": K},
    "audit.AuditEvent": {
        "action": K,
        "outcome": K,
        "actor_type": K,
        "channel": K,
        "target_type": K,
        "target_id": K,
        "subject_hash": HASH,
        "request_id": K,
        "metadata": K,
    },
    # --- community -----------------------------------------------------------------------
    "community.Lot": {"street_address": STREET, "record_spans": K},
    "community.Person": {"display_name": NAME, "legal_name": NAME, "email": EMAIL},
    "community.PersonNameChange": {
        "old_display_name": NAME,
        "old_legal_name": NAME,
        "new_display_name": NAME,
        "new_legal_name": NAME,
        "reason": TEXT,
        "how": K,
    },
    # D-MERGE: codes and ids only (what moved, by id and field name).
    "community.PersonMerge": {"action": K, "how": K, "moved": K},
    "community.PersonMergeProposal": {"action": K, "outcome": K},
    # D-NOLOGIN (owner 2026-12-17): an owner's request for email or mail.
    "community.DeliveryRequest": {"choice": K, "email": EMAIL, "how": K, "note": TEXT},
    "community.DeliveryRequestDecision": {"outcome": K, "note": TEXT, "alone": K},
    "community.Account": {"number": K},
    "community.Ownership": {"ownership_type": K},
    "community.BoardSeat": {"seat_type": K, "end_reason": K, "citation": K},
    "community.OfficeHolding": {"office": K},
    "community.RoleAssignment": {"role": K, "appointed_by": TEXT, "citation": K},
    "community.SysadminNomination": {"outcome": K},
    "community.CommunityProfile": {
        "short_name": K,
        "management_company_name": ORG,
        "time_zone": K,
        "legal_name": K,
        "welcome_message": TEXT,
        "arc_form_return_to": TEXT,
        "arc_form_conditions": TEXT,
        "signin_help_contact": TEXT,
        "letterhead": TEXT,
        "remit_to": TEXT,
        "letter_contact": TEXT,
        "letter_signature": TEXT,
        # The homes' shared "Town, ST 12345" line: a fictional one that still
        # reads as a US address, so mail tests work on the test box (EXP-001).
        "home_town_line": TOWN_LINE,
        "resale_restraints": TEXT,
        "resale_other_fees": TEXT,
        "resale_capital_expenditures": TEXT,
        "resale_reserve_designations": TEXT,
        "resale_judgments": TEXT,
        "resale_insurance_company": K,
        "clarity_project_id": K,
        "clarity_masking": K,
    },
    # Site use counts: URL and form names from the code, never personal data.
    "analytics.DailyCount": {"kind": K, "name": K, "to_name": K, "role": K, "device": K},
    "community.GoverningRule": {"key": K, "value": K, "citation": K, "notes": TEXT},
    "community.CommonArea": {"name": K, "kind": K, "notes": TEXT},
    "community.GuideEntry": {
        "key": K,
        "section": K,
        "values": JSON_TEXT,
        "note": TEXT,
        "question": TEXT,
        "wordings": TEXT,
        "runner": TEXT,
        "link": CLEAR,
    },
    "community.ContactProfile": {
        "phone": PHONE,
        "mailing_address": ADDRESS,
        "notice_consent_version": K,
        "mail_street": STREET,
        "mail_unit": TEXT,
        "mail_city": CITY,
        "mail_state": K,
        "mail_zip": ZIP,
        "sms_number": PHONE,
        "board_email_mode": K,
        # 0.88.0: a person's photo is never copied to the test box.
        "photo": CLEAR,
    },
    "community.LoginBackground": {
        "variant": K,
        "file": FILE,
        "content_type": K,
        # The AVIF/WebP copies are not copied: the test box serves the JPEG.
        "renditions": CLEAR,
    },
    "community.AccountContact": {"kind": K},
    "community.ContactMethod": {"kind": K, "label": TEXT, "value": CONTACT, "phone_type": K},
    "community.AccountChangeRequest": {
        "action": K,
        "kind": K,
        "name": NAME,
        "legal_name": NAME,
        "email": EMAIL,
        "ownership_type": K,
        "reason": TEXT,
        "state": K,
        "decision_note": TEXT,
    },
    "community.BoardSeatNomination": {"seat_type": K, "citation": K, "outcome": K},
    "community.ReservationSettings": {"terms": K, "citation": K},
    "community.Reservation": {"purpose": TEXT, "state": K, "note": TEXT},
    "community.SetupStepRecord": {"step": K, "action": K},
    "community.RegisterImport": {
        "file": FILE,
        "kind": K,
        "original_filename": FILENAME,
        "sha256": FILE_SHA,
        "scan_result": K,
        "counts": K,
    },
    "community.RegisterImportScan": {"result": K, "scanner": K},
    "community.HelpText": {"topic": K, "body": K},
    # The board's welcome letter wording (D157): free text that may carry a board
    # member's name or a contact (EXP-005, 0.56.0 review): the default wording.
    "community.WelcomeLetterVersion": {"kind": K, "subject": DEFAULT, "body": DEFAULT},
    "community.HelpMark": {"kind": K, "key": K},
    "accounts.ReminderDismissal": {"key": K},
    # --- comms ---------------------------------------------------------------------------
    "comms.Announcement": {"title": TEXT, "body": TEXT, "audience": K},
    "comms.Event": {
        # The board writes the title (CodeRabbit sweep): it may name someone.
        "title": TEXT,
        "location": TEXT,
        "join_url": CLEAR,
        "description": TEXT,
        "audience": K,
        "category": K,
        "acorn_look": K,  # a fixed choice of Acorn's look (D-ACORN-LOOKS)
    },
    "comms.ThreadMessage": {"subject_kind": K, "body": TEXT},
    # Board-written FAQ text may name an outside contact (CodeRabbit sweep).
    "comms.FaqEntry": {"question": TEXT, "answer": TEXT, "category": TEXT},
    "comms.DigestItem": {"subject": TEXT, "link": K, "reminder": K},
    "comms.SavedDraft": {"kind": K, "key": K, "data": JSON_TEXT},
    "comms.UrgentNotice": {"message": TEXT, "link_path": K},
    "comms.EventRsvp": {"answer": K},
    # A household's counts of people not in the portal (0.77.0): numbers only.
    "comms.EventRsvpHousehold": {},
    "comms.VolunteerSlot": {"title": K},
    "comms.VolunteerSignup": {},
    # Bring lists (0.72.0): what someone brings and their note are their words.
    "comms.BringItem": {"item": TEXT, "note": TEXT, "assignment": KEEP},
    # Items the committee wants brought (0.73.0): its own words.
    "comms.BringWant": {"item": TEXT},
    "comms.PaperMailSettings": {
        "window": K,
        "mailer_id": K,
        "barcode_id": K,
        "service_type": K,
        "expense_lines": K,
    },
    "comms.Mailing": {
        "kind": K,
        "subject": TEXT,
        "body": TEXT,
        "audience": K,
        "budget_stage": K,
        "template_kind": K,
        "shared_values": JSON_TEXT,
        "groups": K,
        "consent_version": K,
    },
    "comms.MailingEvent": {"kind": K},
    # Paper mail fees (D-PAPERFEE): a document kind code and the board's citation.
    "comms.PaperMailFee": {"document": K, "citation": K},
    # Owner communications (0.83.0): the notice's wording and facts are the
    # board's and manager's words; lot ids, kinds, channels and reasons are codes.
    "comms.OwnerCommunication": {
        "kind": K,
        "source_key": K,
        "subject": TEXT,
        "body": TEXT,
        "facts": JSON_TEXT,
        "options": JSON_TEXT,
        "matter_lot_ids": K,
    },
    "comms.CommunicationDecision": {"kind": K, "note": TEXT},
    # The citation of the one-owner rule at release (a Declaration section).
    "comms.CommunicationRelease": {"one_owner_citation": K},
    "comms.CommunicationDelivery": {"channel": K, "reason": K},
    "comms.CommunicationReminder": {},
    "comms.ImbSerial": {"mailer_id": K},
    # The routing code is the delivery point's ZIP+4: an address.
    "comms.MailPiece": {"mailer_id": K, "tracking": K, "routing": CLEAR},
    "comms.MailPieceScan": {
        "opcode": K,
        "facility_city": K,
        "facility_state": K,
        "facility_zip": K,
        "handling_event_type": K,
        "mail_phase": K,
    },
    "comms.MailPieceOutcome": {"kind": K},
    "comms.UspsPollState": {"last_failure": K},
    "comms.EmailBounce": {
        "address_hash": HASH,
        "kind": K,
        "mail_kind": K,
        "status": K,
        "dedupe": REF,
    },
    "comms.EmailBounceClear": {"address_hash": HASH},
    # The association inbox (0.70.0): mail people wrote is placeholder text,
    # senders fictional, originals and files placeholders of the same type.
    "comms.InboundEmail": {
        "dedupe": REF,
        "message_id": REF,
        "in_reply_to": CLEAR,
        "sender_address": EMAIL,
        "sender_name": NAME,
        "sender_hash": HASH,
        "to_address": EMAIL,
        "topic_kind": K,
        "subject": TEXT,
        "text": TEXT,
        "auth": K,
        "auth_detail": K,
        "state": K,
        "hold": K,
        "noise": K,
        "subject_kind": K,
        "original": FILE,
        "mailbox_uid": K,
    },
    "comms.InboundAttachment": {
        "file": FILE,
        "original_filename": FILENAME,
        "content_type": K,
        "sha256": FILE_SHA,
        "scan_result": K,
        "scan_detail": K,
        "quarantine_reason": K,
    },
    "comms.InboundAttachmentScan": {"result": K, "scanner": K, "detail": K},
    "comms.InboxReplyCode": {"code": REF, "subject_kind": K},
    # Replies to several people (0.73.0, D-MULTI-REPLY): outside addresses,
    # the names the board gave them and their live reply codes never reach
    # the test box as they are.
    "comms.ThreadParticipant": {"subject_kind": K},
    "comms.ThreadParticipantEnd": {},
    "comms.ThreadOutsideCode": {
        "code": REF,
        "address": EMAIL,
        "address_hash": HASH,
        "name": NAME,
        "subject_kind": K,
    },
    "comms.ThreadOutsideCodeRevoke": {"why": K},
    "comms.ThreadDelivery": {"how": K, "outcome": K},
    "comms.ThreadAnonymity": {"subject_kind": K},
    "comms.ThreadMessageDiscard": {"why": K},
    "comms.InboxTopicAddress": {"local_part": K, "kind": K, "label": TEXT},
    "comms.InboxBlockedSender": {"value": CLEAR, "value_hash": HASH},
    # Inbox tags (0.73.0): the board's filing categories ("Maintenance"), like
    # expense categories; a typed description is masked.
    "comms.InboxTag": {"name": K, "name_key": K, "description": TEXT},
    "comms.InboxActionTag": {},
    # 0.77.0: the phishing check's reasons name domains: placeholder text on the test box.
    "comms.InboxPhishingCheck": {"codes": K, "reasons": TEXT},
    # D-EMAIL-DOC: what the AI read in an email's file.
    "comms.InboundReading": {"kind": K, "details": JSON_TEXT, "note": TEXT, "model_name": K},
    "comms.InboxAction": {"kind": K, "state": K, "subject_kind": K, "note": TEXT},
    # Inbox speed (0.74.0): the board's own words.
    "comms.InboxFilingRule": {"name": TEXT, "match": K, "value": TEXT, "item_kind": K},
    "comms.InboxSavedReply": {"title": K, "title_key": K, "body": TEXT},
    "comms.InboxPollState": {
        "last_failure": K,
        "test_token": CLEAR,
        "test_missing": K,
        "test_auth": K,
        "test_auth_detail": TEXT,
        "uid_validity": K,
    },
    "comms.BouncePollState": {"last_failure": K},
    "comms.OutgoingEmail": {
        "ref": K,
        "provider": K,
        "provider_message_id": REF,
        "mail_kind": K,
        "about": K,
        "address_hash": HASH,
        "address_hashes": HASH,
    },
    # 0.109.0 (D-SENDS): a send the relay refused, codes and hashes only.
    "comms.EmailSendFailure": {
        "ref": K,
        "provider": K,
        "mail_kind": K,
        "about": K,
        "address_hashes": HASH,
        "reason": K,
    },
    "comms.EmailDelivery": {
        "provider_message_id": REF,
        "address_hash": HASH,
        "kind": K,
        "status": K,
        "dedupe": REF,
    },
    "comms.EmailProviderState": {
        "last_send_provider": K,
        "last_send_failure": K,
        "last_pull_failure": K,
    },
    # 0.87.0: the email usage warnings sent (period and provider codes only).
    "comms.EmailUsageNotice": {"period": K, "provider": K},
    # D173: what the pre-launch message hold held, by channel, kind and area only.
    "comms.HeldMessage": {"channel": K, "kind": K, "area": K},
    # D178: the board's decision and each held message's outcome (codes only).
    "comms.HeldRelease": {"choice": K, "chosen_ids": K},
    "comms.HeldOutcome": {"outcome": K, "reason": K},
    # --- operations ----------------------------------------------------------------------
    "operations.BoardTask": {"title": TEXT, "description": TEXT, "status": K},
    "operations.ExpenseCategory": {"code": K, "name": K},
    "operations.Vendor": {
        "name": ORG,
        "contact_name": NAME,
        "email": EMAIL,
        "phone": PHONE,
        "address": ADDRESS,
        "services": K,
        "notes": TEXT,
    },
    "operations.WorkOrder": {"title": TEXT, "description": TEXT, "priority": K, "state": K},
    # D-INSPECT: plans are the board's wording; answers, notes and summaries typed text.
    "operations.InspectionPlan": {
        "title": TEXT,
        "kind": K,
        "citation": K,
        "schedule": K,
        "dates": K,
        "checklist": JSON_TEXT,
    },
    "operations.Inspection": {
        "reason": K,
        "weather": TEXT,
        "checklist": JSON_TEXT,
        "places": K,
        "place_ids": K,
        "answers": JSON_TEXT,
        "rating": K,
        "summary": TEXT,
        "state": K,
    },
    "operations.InspectionRecord": {
        "plan_title": TEXT,
        "citation": K,
        "places": K,
        "checklist": JSON_TEXT,
        "answers": JSON_TEXT,
        "rating": K,
        "summary": TEXT,
        "reason": K,
        "weather": TEXT,
    },
    "operations.InspectionNote": {"text": TEXT},
    "operations.RainReading": {"station": K},
    "operations.InspectionReminderMark": {"reason": K, "kind": K},
    "operations.InspectionPhoto": {"item_key": K, "caption": TEXT},
    "operations.Finding": {
        "item_key": K,
        "item_text": TEXT,
        "note": TEXT,
        "state": K,
        "resolution": TEXT,
    },
    "operations.Contract": {"title": TEXT, "schedule": K, "citation": K, "state": K},
    "operations.Invoice": {
        "contract_period": K,
        "entry_flags": K,
        "number": K,
        "description": TEXT,
        "state": K,
        "fund": K,
    },
    "operations.InvoiceApproval": {"decision": K, "note": TEXT},
    "operations.ContractApproval": {"note": TEXT},
    "operations.InvoicePayment": {"method": K, "reference": REF, "note": TEXT},
    "operations.OwnerRequest": {
        "request_type": K,
        "subject": TEXT,
        "description": TEXT,
        "state": K,
        "sla_citation": K,
    },
    "operations.ComplianceItem": {
        "title": K,
        "category": K,
        "recurrence": K,
        "notes": TEXT,
        "citation": K,
    },
    "operations.CapitalProject": {
        "title": K,
        "description": TEXT,
        "funding": K,
        "special_assessment_ref": K,
        "resolution_ref": K,
        "state": K,
    },
    "operations.CapitalProjectEvent": {"action": K, "from_state": K, "to_state": K, "note": TEXT},
    "operations.CapitalProjectApproval": {"resolution_ref": K},
    "operations.ChangeOrder": {"reason": TEXT},
    "operations.ChangeOrderDecision": {"decision": K, "note": TEXT},
    "operations.CapitalProjectLink": {"kind": K},
    "operations.InsuranceClaim": {
        # A business: the same fictional one as the vendor of that name.
        "carrier": ORG,
        "policy_number": REF,
        "description": TEXT,
        "location": TEXT,
        "claim_number": REF,
        "adjuster_name": NAME,
        "adjuster_contact": CONTACT,
        "state": K,
    },
    # D199: values read from an insurance declarations page (the association's
    # policy): names in the proposal become placeholder text.
    "operations.DeclarationsReading": {
        "state": K,
        "proposal": JSON_TEXT,
        "fields_found": K,
        "model_name": K,
        "message": K,
    },
    # D-BILL-READ: values read from a vendor's bill (names, a mailing address).
    "operations.BillReading": {
        "state": K,
        "proposal": JSON_TEXT,
        "fields_found": K,
        "model_name": K,
        "message": K,
        "flags": K,
        "held": TEXT,
    },
    "operations.ServiceInvoiceRule": {"service": K, "trouble": K},
    "operations.ServiceInvoice": {"service": K, "state": K, "matched": K},
    "operations.ServiceBilling": {"service": K, "how": K},
    "operations.ServiceTopUpRule": {"service": K, "contains": REF},
    "operations.ServiceTopUpStep": {"step": K, "note": TEXT},
    "operations.ServiceTopUp": {"note": TEXT},
    "operations.StandingApproval": {"kind": K, "limits": K},
    "operations.StandingAct": {"kind": K, "key": K, "detail": K},
    "operations.StandingApprovalStep": {"step": K, "how": K, "note": TEXT, "values": K},
    "operations.InsuranceClaimEvent": {"action": K, "from_state": K, "to_state": K, "note": TEXT},
    "operations.SettlementOffer": {"note": TEXT},
    "operations.InsuranceMoney": {"kind": K, "reference": REF},
    "operations.ReimbursementClaim": {"payee": NAME, "description": TEXT},
    "operations.ReimbursementDecision": {"decision": K, "note": TEXT},
    "operations.ClaimCreditChoice": {"wish": K, "agreed_words": TEXT},
    "operations.ClaimCreditUndo": {"reason": TEXT},
    "operations.VendorCheck": {"number": K, "payee_name": ORG, "mail_to": ADDRESS, "memo": TEXT},
    "operations.VendorCheckEvent": {"kind": K, "reason": TEXT},
    "operations.VendorProfile": {
        "status": K,
        "vendor_type": K,
        "entity_type": K,
        "legal_name": ORG,
        "dba": ORG,
        "remit_address": ADDRESS,
        "w9_revision": K,
        "hic_registration": REF,
        "licences": TEXT,
        "approved_answers": JSON_TEXT,
    },
    "operations.OnboardingRound": {
        "mode": K,
        "items": K,
        "status": K,
        "answers": JSON_TEXT,
        "return_reason": TEXT,
    },
    "operations.OnboardingLink": {"token_hash": HASH, "end_reason": K},
    "operations.VendorFile": {
        "kind": K,
        "storage_name": K,
        "file": FILE_KEEPNAME,
        "original_filename": FILENAME,
        "content_type": K,
        "sha256": FILE_SHA,
        "scan_result": K,
        "scan_detail": K,
    },
    "operations.VendorFileScan": {"result": K, "scanner": K, "detail": K},
    "operations.OnboardingSubmission": {
        "answers": JSON_TEXT,
        "files": JSON_TEXT,
        "terms_sha256": K,
    },
    # The version is a hash of the vendor's record. It never matches the masked one, so a vendor
    # waiting for its second approval starts again there; emptied, two approvals of one person
    # would clash (#615).
    "operations.OnboardingDecision": {"decision": K, "reason": TEXT, "version": HASH},
    "operations.CertificateCheck": {"points": K, "model_name": K},
    "operations.VendorConflict": {"note": TEXT},
    "operations.VendorRequirement": {"vendor_type": K, "item": K, "citation": K},
    "operations.VendorTerms": {"text": K, "citation": K},
    "operations.VendorFileDisposal": {"step": K, "reason": TEXT},
    # Volunteering (D-VOLUNTEER): the committee's own words can name people; the terms
    # are the association's adopted text; the typed signature is a name.
    "operations.VolunteerActivity": {
        "title": TEXT,
        "subtitle": TEXT,
        "job_text": TEXT,
        "places": TEXT,
        "kind": K,
        "state": K,
    },
    # A shift's label and a request for help are the committee's words too (D-VOLUNTEER-KINDS).
    "operations.VolunteerShift": {"label": TEXT, "cancel_note": TEXT},
    "operations.VolunteerShiftPlace": {},
    "operations.VolunteerCall": {
        "what": TEXT,
        "details": TEXT,
        "place": TEXT,
        "state": K,
        "close_note": TEXT,
    },
    "operations.VolunteerCallAnswer": {},
    "operations.VolunteerWorkRecord": {"note": TEXT},
    "operations.VolunteerWorkHelper": {},
    "operations.VolunteerTurnChange": {"action": K, "note": TEXT},
    "operations.VolunteerSwap": {"note": TEXT, "state": K},
    "operations.VolunteerDone": {"covered": TEXT, "height": K, "note": TEXT},
    "operations.VolunteerTerms": {"title": K, "summary": K, "body": K},
    "operations.VolunteerTermsAcceptance": {"typed_name": NAME},
    "operations.VolunteerNotice": {"kind": K},
    # --- documents -----------------------------------------------------------------------
    "documents.Folder": {"name": K, "visibility": K},
    "documents.Document": {
        "title": TEXT,
        "category": K,
        "visibility": K,
        "description": TEXT,
        # 0.89.0 (D192): the county recorder's book and page, or instrument number.
        "recording_reference": K,
    },
    "documents.DocumentVersion": {
        "file": FILE,
        "original_filename": FILENAME,
        "content_type": K,
        "sha256": FILE_SHA,
        "note": TEXT,
    },
    "documents.VersionScan": {"result": K, "scanner": K, "detail": K},
    "documents.Attachment": {
        "owner_type": K,
        "owner_id": K,
        "file": FILE,
        "original_filename": FILENAME,
        "content_type": K,
        "sha256": FILE_SHA,
        "scan_result": K,
        "scan_detail": K,
        "label": TEXT,
    },
    "documents.AttachmentScan": {"result": K, "scanner": K, "detail": K},
    "documents.AddedDocument": {
        "state": K,
        "file": FILE,
        "original_filename": FILENAME,
        "ext": K,
        "content_type": K,
        "scan_result": K,
        "suggested": K,
        "place": K,
        "details": CLEAR,
        "note": TEXT,
        "filed_type": K,
        "filed_id": K,
    },
    "documents.InsurancePolicy": {
        "kind": K,
        "carrier": K,
        "policy_number": REF,
        "notes": TEXT,
        # D205: the declarations page's fields (businesses' names kept, as
        # the carrier is; the c/o line and free wording become placeholders).
        "insurer_group": K,
        "term_kind": K,
        "named_insured": K,
        "named_insured_care_of": TEXT,
        "agency_name": K,
        "agency_phone": PHONE,
        "agency_code": REF,
        "billing": K,
        "terrorism": K,
        "additional_insureds_text": TEXT,
        "waiver_of_subrogation_text": TEXT,
        "mortgagees": TEXT,
        "forms_endorsements": K,
        "coverage_reduced_note": TEXT,
        "audit_type": K,
        "am_best_rating": K,
    },
    "documents.InsuranceCoveragePart": {"name": K},
    "documents.InsuranceLapseNotice": {"coverage": K},
    "documents.InsuranceCoverageLine": {
        "kind": K,
        "name": K,
        "limit_text": K,
        "limit_basis": K,
        "valuation": K,
        "location": ADDRESS,
    },
    "documents.VendorCertificate": {"insurer": K},
    "documents.ContractTerms": {"renewal": K},
    "documents.RenewalDecision": {"decision": K, "note": TEXT},
    "documents.RenewalReminder": {"kind": K},
    "documents.RenewalSetAside": {"kind": K, "action": K, "note": TEXT},
    "documents.RecordsRequestDocument": {"action": K},
    "documents.LegalHold": {"category": K, "reason": TEXT},
    "documents.LegalHoldRelease": {"reason": TEXT},
    "documents.DisposalRequest": {"reason": TEXT},
    "documents.DisposalDecision": {"note": TEXT},
    "documents.DocumentDisposal": {"category": K, "basis": K, "reason": TEXT},
    # --- governance: secret choices stay in their own unlinkable tables, untouched -------
    "governance.Meeting": {
        "title": K,
        "kind": K,
        "location": TEXT,
        "join_url": CLEAR,
        "attend_mode": K,
        "agenda": TEXT,
        "status": K,
    },
    # Meeting places (owner 2026-12-16): may be a member's home address.
    "governance.MeetingPlace": {
        "name": TEXT,
        "street": ADDRESS,
        "town": CITY,
        "zip_code": ZIP,
    },
    "governance.Resolution": {
        "number": K,
        "kind": K,
        "title": K,
        "text": TEXT,
        "citation": K,
    },
    "governance.DailySummaryLine": {"kind": K, "via": K},
    "governance.DailySummaryPaper": {"kind": K},
    "governance.RecordsRequest": {"description": TEXT, "state": K},
    "governance.Vote": {
        "title": K,
        "description": TEXT,
        "kind": K,
        "status": K,
        "extension_reason": TEXT,
        "early_close_reason": TEXT,
        "rules_citation": K,
        "vote_type": K,
        "threshold_basis": K,
    },
    "governance.VoteOption": {"label": K},
    # Amendment ballots (2026-12-18): the board's own words are free text.
    "governance.AmendmentBallot": {"title": K, "purpose": TEXT, "status": K},
    "governance.Amendment": {
        "document": K,
        "kind": K,
        "section": K,
        "heading": TEXT,
        "current_text": TEXT,
        "proposed_text": TEXT,
        "applies_instead": TEXT,
        "moves_to_document": K,
        "moves_to_section": K,
        "reason": TEXT,
        "impact": TEXT,
        "summary": TEXT,
        "also_vote_type": K,
        "also_basis": K,
        "also_citation": K,
        "special_matter": K,
    },
    # Paper amendment ballots (2026-12-18): the reference code, how it came,
    # and the teller's reading (a name as signed, marks, a note).
    "governance.AmendmentPaperCode": {"code": REF},
    "governance.AmendmentPaperScan": {"source": K, "attachment_ids": K},
    "governance.AmendmentPaperCheck": {
        "outcome": K,
        "signer_name": NAME,
        "marks": K,
        "ballot_ids": K,
        "not_counted": K,
        "note": TEXT,
    },
    # Signed copies of online amendment ballots (2026-12-19): numbers and
    # the seal's certificate and file digests only.
    "governance.AmendmentBallotCopy": {
        "ballot_ids": K,
        "seal_certificate_sha256": K,
        "sha256": K,
    },
    "governance.AmendmentRecord": {
        "step": K,
        "office": K,
        "instrument": K,
        "note": TEXT,
    },
    "operations.DisbursementRegisterSignature": {
        "month": K,
        "digest": K,
        "capacity": K,
        "note": TEXT,
    },
    "governance.Committee": {
        "name": K,
        "purpose": K,
        "citation": K,
        "kind": K,
        "sender_name": K,  # a committee's name on its emails (0.72.0), like its name
    },
    "governance.CommitteeSenderProposal": {"name": K},
    "governance.CommitteeMembership": {"role": K},
    "governance.CommitteeTopic": {"title": TEXT},
    "governance.Election": {
        "title": K,
        "citation": K,
        "state": K,
        "extension_reason": TEXT,
        "early_close_reason": TEXT,
    },
    "governance.Candidate": {"statement": TEXT},
    "governance.ConsentRequest": {"title": K, "text": TEXT, "citation": K, "state": K},
    "governance.BallotLink": {"token_hash": HASH},
    "governance.MeetingPacket": {
        "variant": K,
        "item_files": JSON_TEXT,
        "agenda_items": JSON_TEXT,
    },
    "governance.MeetingPacketItem": {"role": K, "skipped_reason": K},
    "governance.MinutesApproval": {"note": TEXT},
    "governance.Survey": {"title": K, "intro": TEXT, "audience": K, "status": K},
    "governance.SurveyQuestion": {"kind": K, "prompt": K},
    "governance.SurveyChoice": {"label": K},
    "governance.SurveyAnswer": {"text": TEXT},
    # --- arc -----------------------------------------------------------------------------
    "arc.ArcRequest": {
        "title": TEXT,
        "description": TEXT,
        "project_type": K,
        "project_types": K,
        "project_sizes": K,
        "location": TEXT,
        "locations": K,
        "location_detail": TEXT,
        "materials": TEXT,
        "state": K,
        "referred_stage": K,
    },
    "arc.ArcRequestRevision": {
        "title": TEXT,
        "description": TEXT,
        "project_type": K,
        "project_types": K,
        "project_sizes": K,
        "location": TEXT,
        "locations": K,
        "location_detail": TEXT,
        "materials": TEXT,
    },
    "arc.ReviewerVote": {"position": K, "comment": TEXT},
    "arc.Decision": {
        "outcome": K,
        "conditions": TEXT,
        "reasons": TEXT,
        "citation": K,
        "agreed_by": K,
        "at_board_meeting": TEXT,
    },
    "arc.DecisionVote": {
        "stage": K,
        "outcome": K,
        "conditions": TEXT,
        "reasons": TEXT,
        "citation": K,
        "at_board_meeting": TEXT,
    },
    "arc.ArcProjectType": {
        "name": K,
        "former_names": K,
        "guidance": K,
        "citation": K,
        "permit_rule": K,
        "permit_unit": K,
        "permit_note": K,
        "permit_citation": K,
    },
    "arc.LotNeighbor": {"side": K},
    "arc.NeighborImport": {
        "file": FILE,
        "kind": K,
        "original_filename": FILENAME,
        "sha256": FILE_SHA,
        "scan_result": K,
        "counts": K,
    },
    "arc.NeighborImportScan": {"result": K, "scanner": K},
    "arc.SignoffRequest": {
        "name": NAME,
        "address": STREET,
        "email": EMAIL,
        "state": K,
        "token_hash": HASH,
    },
    "arc.SignoffResponse": {
        "position": K,
        "signer_name": NAME,
        "comment": TEXT,
        "channel": K,
        **SIGN,
    },
    "arc.ScanReading": {"state": K, "error": K},
    "arc.ArcPaperReference": {"code": REF, "kind": K},
    "arc.ArcPaperScan": {"attachment_ids": K, "found_in": K},
    "arc.ArcPaperCheck": {"outcome": K, "note": TEXT, "responses": K, "objection_marked": K},
    "arc.SignoffProposal": {"signer_name": NAME, "position": K, "state": K},
    # D-ARC-ACK: the board's approval wording and the copy each approval kept
    # (the association's words, no personal data); reminders' channel.
    "arc.ApprovalNoticeVersion": {"text": K, "citation": K},
    "arc.DecisionNotice": {"text": K},
    "arc.ApprovalReminder": {"channel": K},
    # --- compliance ----------------------------------------------------------------------
    "compliance.Violation": {
        "category": K,
        "description": TEXT,
        "state": K,
        "notice_citation": K,
        "hearing_citation": K,
        "hearing_place": TEXT,
    },
    "compliance.OwnerResponse": {"text": TEXT},
    # --- ledger: amounts, periods and states kept; what people typed masked --------------
    "ledger.LedgerEntry": {"kind": K, "description": TEXT, "reference": REF, "period": K},
    "ledger.EntryMoveNotice": {"copy_ids": K, "from_accounts": K, "to_accounts": K},
    "ledger.Budget": {"status": K, "notes": TEXT},
    "ledger.BudgetLine": {
        "kind": K,
        "name": K,
        "income_source": K,
        "month_cents": K,
        "role": K,
    },
    "ledger.CollectionCase": {"state": K, "notes": TEXT},
    "ledger.FormerOwnerNotice": {"kind": K, "period": K, "missed": K},
    "ledger.StatementSend": {"channel": K, "period": K},
    # 0.59.0 (D169): typed citations, reasons and notes are free text.
    "ledger.CarriedCollectionStage": {"stage": K, "citation": TEXT, "source": K, "reason": TEXT},
    "ledger.DoublePaymentCheck": {"month": K, "note": TEXT},
    "ledger.ResaleRequest": {
        "purpose": K,
        "requester_name": NAME,
        "requester_email": EMAIL,
        "state": K,
        "other_disclosures": TEXT,
        # 0.89.0 (D192): item 11 for the home, and the issuer as signatory. The
        # capacity and authority lines are typed office and company wording
        # (TEXT, like SIGN's signing_as); the hashes as documents.SignedDocument.
        "unit_conditions_answer": K,
        "unit_conditions": TEXT,
        # D-NEEDS: the answers given on each certificate (items 3, 5, 8, 11, 14).
        "other_fees": TEXT,
        "reserve_designations": TEXT,
        "judgments": TEXT,
        "area_gov_answer": K,
        "area_gov": TEXT,
        "hazardous_answer": K,
        "hazardous": TEXT,
        "termination_answer": K,
        "termination": TEXT,
        "issuer_name": NAME,
        "issuer_capacity": TEXT,
        "issuer_capacity_kind": K,
        "issuer_authority": TEXT,
        "issued_method": K,
        "issued_sha256": K,
        "seal_certificate_sha256": K,
    },
    # 0.107.0 (D-RESALE-CORRECT): each certificate issued, with its signer,
    # the answers it printed and what a correction changed.
    "ledger.ResaleCertificateRevision": {
        "issuer_name": NAME,
        "issuer_capacity": TEXT,
        "issuer_capacity_kind": K,
        "issuer_authority": TEXT,
        "issued_method": K,
        "sha256": K,
        "seal_certificate_sha256": K,
        "answers": JSON_TEXT,
        "reason": TEXT,
    },
    "ledger.LetterTemplate": {"kind": K, "subject": K, "body": K},
    "ledger.AccountingSetup": {"gl_accounts": K},
    "ledger.DepositBatch": {"bank_reference": REF},
    "ledger.BankReconciliation": {"note": TEXT},
    "ledger.ReconciledItem": {"kind": K},
    "ledger.CourtesyReminder": {"period": K},
    "ledger.StatementEmail": {"period": K},
    "ledger.CollectionLetter": {"kind": K},
    "ledger.CollectionHold": {"reason": K, "note": TEXT},
    "ledger.CollectionAutoStep": {"step": K, "outcome": K, "reason": K},
    "ledger.ReserveComponent": {"name": K, "category": K, "quantity": K, "notes": TEXT},
    "ledger.ReservePlanSettings": {},
    "ledger.ReserveStudySnapshot": {"components": K, "next_items": K},
    "ledger.BankConnection": {
        "provider": K,
        "display_name": TEXT,
        "institution_name": K,
        "account_last_four": LAST4,
        "external_account_id": REF,
        "status": K,
    },
    "ledger.BankTransaction": {
        "bank_id": REF,
        "description": TEXT,
        "kind": K,
        "source": K,
        "check_number": K,
    },
    "ledger.BankBalance": {"source": K},
    "ledger.BankMatch": {"kind": K},
    "ledger.BankSettlement": {"note": TEXT},
    "ledger.PaymentApplication": {"kind": K},
    "ledger.AssessmentPostingCheck": {"period": K, "reason": K},
    "ledger.DisbursementBatch": {
        "kind": K,
        # Typed by the board; can name a person or a vendor.
        "title": TEXT,
        "note": TEXT,
        "resolution_ref": K,
        "rule_citation": K,
    },
    "ledger.DisbursementLine": {
        "method": K,
        "payee_name": NAME,
        "mail_to": ADDRESS,
        "address_source": K,
    },
    "ledger.DisbursementDecision": {"decision": K, "note": TEXT},
    "ledger.DisbursementCheck": {"number": K, "payee_name": NAME, "mail_to": ADDRESS},
    "ledger.DisbursementCheckEvent": {"kind": K, "reason": TEXT},
    "ledger.BankAccountSetup": {"fund": K, "gl_account": K},
    "ledger.GLCategory": {"key": K, "name": K, "account": K, "kind": K, "fund": K},
    "ledger.CodingRule": {"name": K, "contains": REF, "sign": K},
    "ledger.GLEntry": {
        "fund": K,
        "cash_fund": K,
        "cash_account": K,
        "category_account": K,
        "memo": TEXT,
        "reference": REF,
    },
    "ledger.PeriodClose": {"kind": K, "period": K, "how": K, "summary": K},
    # Finance review F7: a closed month's nets by fund and account; account changes.
    "ledger.ClosedFigures": {"figures": K},
    "ledger.GLMappingChange": {"key": K, "old_account": K, "new_account": K},
    "ledger.PeriodReopenRequest": {"reason": TEXT},
    "ledger.PeriodReopenDecision": {"note": TEXT},
    "ledger.ExceptionNote": {"period": K, "check_key": K, "item": K, "reason": TEXT},
    "ledger.CloseRun": {"kind": K, "period": K, "results": K},
    "ledger.YearEndPackage": {"file": FILE, "sha256": FILE_SHA, "manifest": K, "signature": K},
    "ledger.SpecialAssessment": {
        "title": K,
        "purpose": TEXT,
        "allocation": K,
        "fund": K,
        "resolution_ref": K,
        "vote_ref": K,
        "rule_citation": K,
    },
    "ledger.SpecialAssessmentCancel": {"reason": TEXT},
    "ledger.PaymentPlan": {"charge_ids": K, "prior_state": K, "rule_citation": K, "note": TEXT},
    "ledger.PaymentPlanEvent": {"kind": K, "note": TEXT, **SIGN},
    "ledger.LegalEvent": {
        "kind": K,
        "firm": K,
        "attorney": NAME,
        "reference": REF,
        "fee_arrangement": K,
        "court": K,
        "lien_filing": REF,
        "detail": TEXT,
    },
    # --- payments: every Stripe id is replaced, nothing reaches a real customer ----------
    "payments.PendingCheckout": {
        "nonce": HASH,
        "method": K,
        "charge_ids": K,
        "session_id": REF,
        "payment_intent_id": REF,
        "state": K,
        "customer_id": REF,
    },
    "payments.StripePayment": {
        "payment_intent_id": REF,
        "charge_id": REF,
        "balance_transaction_id": REF,
        "method": K,
        "funding": K,
    },
    # D-PAY-CODE: only the hash of a statement's pay code is kept.
    "payments.StatementPayCode": {"token_hash": HASH},
    "payments.StripeEvent": {"kind": K, "stripe_id": REF},
    # D-REFUND-RECEIPT: Stripe's refund status, and the last four digits of
    # the card or bank it went back to (display details, masked like others).
    "payments.StripeRefundStatus": {"status": K, "last4": LAST4},
    "payments.PaymentAlert": {
        "kind": K,
        "key": REF,
        "stripe_ref": REF,
        "detail": TEXT,
        "resolution": TEXT,
    },
    "payments.StripeBalanceTransaction": {
        "bt_id": REF,
        "type": K,
        "source_id": REF,
        "payment_intent_id": REF,
    },
    "payments.StripePayout": {"payout_id": REF, "status": K},
    "payments.StripePayoutItem": {"bt_id": REF},
    "payments.StripeReconciliation": {"problems": K, "closed_problems": K},
    # D-STRIPE-CLOSE: codes and Stripe ids kept as in ``problems`` (so a
    # closure still matches its difference on the test box); the reason and
    # note are typed text.
    "payments.StripeDifferenceClosure": {
        "code": K,
        "stripe_id": K,
        "amounts": K,
        "reason": TEXT,
    },
    "payments.StripeDifferenceClosureDecision": {"outcome": K, "note": TEXT},
    "payments.StripeTestReset": {"dataset": K},
    # D-REFUND-REQUEST: the reason and notes are typed text; the refund's
    # Stripe id is a reference like a payment's.
    "payments.RefundRequest": {"reason": TEXT},
    "payments.RefundStep": {"kind": K, "note": TEXT, "stripe_id": REF},
    "payments.StripeCustomer": {"customer_id": REF},
    "payments.AutopaySetup": {
        "nonce": HASH,
        "method_type": K,
        "schedule": K,
        "customer_id": REF,
        "session_id": REF,
        "setup_intent_id": REF,
        "state": K,
    },
    "payments.AutopayAttempt": {
        "schedule": K,
        "period": K,
        "covers_from": K,
        "covers_through": K,
        "payment_method_id": REF,
        "idempotency_key": REF,
    },
    "payments.AutopayEvent": {
        "kind": K,
        "customer_id": REF,
        "payment_method_id": REF,
        "method_type": K,
        "funding": K,
        "brand": K,
        "bank_name": CLEAR,
        "last4": LAST4,
        "mandate_id": REF,
        "schedule": K,
        "code": K,
    },
    # D-SAVED-BANK: as the automatic-payment method on AutopayEvent.
    "payments.SavedBankEvent": {
        "kind": K,
        "customer_id": REF,
        "payment_method_id": REF,
        "bank_name": CLEAR,
        "last4": LAST4,
        "mandate_id": REF,
        "code": K,
    },
    "payments.AutopayReview": {
        "schedule": K,
        "period": K,
        "covers_from": K,
        "covers_through": K,
        "method": K,
    },
    "payments.AutopayReviewDecision": {"outcome": K, "reason": TEXT},
    # G6 (go-live plan): the board's reason for pausing every automatic payment.
    "payments.AutopayPauseAll": {"reason": TEXT},
    # --- Added at the 0.55.0 integration (models since the masker was first built) --------
    # The "signing as" snapshot (D142): the home's street line keeps its
    # number; the whole line ("Owner of 12 ...") becomes placeholder text.
    "accounts.RecoveryShortening": {"identity_check": K, "identity_note": TEXT, "reason": TEXT},
    "accounts.RecoveryShorteningDecision": {"decision": K},
    # D-SUSPEND (0.65.0): the reason is a category; the note is free text.
    "accounts.LoginStatusEvent": {"kind": K, "reason": K, "note": TEXT},
    "arc.SignoffReminder": {"channel": K},
    # 0.88.0: a vote reminder's stage is a code; a removal has no text.
    "arc.VoteReminder": {"stage": K},
    "arc.ArcFileRemoval": {},
    "comms.BoardDigestItem": {"area": K, "link": K, "reminder": K, "subject": TEXT},
    "community.BrandLogo": {"content_type": K, "file": FILE, "raster": FILE},
    # The lot map (owner 2026-12-10): street names typed by the board.
    "community.LotMapSettings": {"street_names": JSON_TEXT},
    "community.CommunityVendor": {
        "name": ORG,
        "phone": PHONE,
        "service_area": TEXT,
        "website": CLEAR,
    },
    "community.DocumentReading": {"documents": JSON_TEXT, "error": K, "state": K},
    # D-SCAN-TEXT: the text read from a scan can hold names from a signature page.
    "community.ScanReading": {"error": K, "readers": K, "second_note": K, "state": K},
    "community.ScanPage": {"gemini": TEXT, "image": FILE, "tesseract": TEXT},
    "community.ScanLine": {"gemini": TEXT, "tesseract": TEXT},
    "community.ScanLineCheck": {"choice": K, "text": TEXT},
    "community.GoverningSource": {"action": K, "kind": K},
    "community.PhotoDecision": {"outcome": K, "reason": TEXT},
    "community.ReportDecision": {"outcome": K, "reason": TEXT},
    "community.ReviewDecision": {"outcome": K, "reason": TEXT},
    "community.ReviewPhoto": {"caption": TEXT, "state": K},
    "community.ReviewReport": {"reason": TEXT},
    "community.ReviewRevision": {"cost_band": K, "text": TEXT, "work_kind": TEXT},
    "community.RuleProposal": {
        "citation": K,
        "key": K,
        "quote": K,
        "quote_check": K,
        "section": K,
        "source_kind": K,
        "value": K,
    },
    "community.RuleProposalDecision": {"action": K, "citation": K, "value": K},
    "community.VendorMerge": {"kind": K, "reason": TEXT},
    "community.VendorMergeMember": {"name": ORG},
    "community.VendorReview": {"state": K},
    "community.VendorTrade": {"name": K},
    "core.BackupSchedule": {"mode": K},
    "core.JobTime": {"name": K, "earlier": K},
    "core.RestartWindow": {"zone": K},
    "core.DelayedAction": {
        "kind": K,
        "payload": JSON_TEXT,
        "summary": TEXT,
        "target_id": K,
        "target_type": K,
    },
    "core.DelayedActionEvent": {"kind": K, "note": TEXT},
    # Board permissions (D170): action names and office codes only.
    "core.BoardPermissionMatrix": {"narrowed": K},
    "core.DrTest": {
        "backup_stamp": K,
        "checks": K,
        "failed_step": K,
        "outcome": K,
        "reason": K,
        "trigger": K,
    },
    "core.FileStoreSwitch": {"target": K},
    "core.HostTaskDecision": {"decision": K},
    "core.Incident": {"kind": K, "severity": K, "summary": TEXT, "title": TEXT},
    "core.IncidentClosure": {
        "breach_assessment": K,
        "cause": TEXT,
        "follow_ups": TEXT,
        "review": TEXT,
    },
    "core.IncidentEntry": {"kind": K, "severity": K, "text": TEXT},
    "core.ProviderCheck": {"code": K, "provider": K, "words": K},
    "core.AIUsage": {"feature": K, "model": K, "reason": K},
    # D-SERVICE-COSTS: a provider's own names for what it charges; a typed name.
    "core.ServiceBill": {"service": K, "lines": K},
    "core.ServiceBillRead": {"service": K, "code": K},
    "core.ServicePrice": {"name": TEXT, "per": K},
    # D-ASSISTANT: the library is rebuilt from the (masked) documents: the
    # fingerprint is cleared so the first question rebuilds it.
    "community.AssistantLibrary": {"fingerprint": CLEAR},
    "community.AssistantPassage": {
        "source": K,
        "kind": K,
        "title": TEXT,
        "label": TEXT,
        "url": K,
        "text": TEXT,
        "section": K,
        "amends": K,
    },
    "community.AssistantQuestion": {
        "audience": K,
        "text": TEXT,
        "outcome": K,
        "sources": TEXT,
        "topic": K,
        "helper": K,
    },
    "community.AssistantSynonym": {"word": TEXT, "terms": TEXT},
    "community.AssistantTally": {"dimension": K, "value": K},
    "core.SecurityLevelChange": {"level": K, "previous": K},
    "core.ApprovalRuleChange": {"how": K, "key": K, "previous": K, "setting": K, "value": K},
    "core.ApprovalRuleUse": {
        "action": K,
        "basis": K,
        "key": K,
        "target_id": K,
        "target_type": K,
    },
    "core.SetupModeEvent": {"kind": K, "reason": TEXT},
    "core.SoloApproval": {
        "action": K,
        "area": K,
        "basis": K,
        "lot_number": K,
        "target_id": K,
        "target_type": K,
    },
    "documents.DisposalCertificate": {
        "by_category": K,
        "manifest": K,  # ids, checksums, dates and the category's code, never a title
        "manifest_sha256": K,
    },
    "documents.SignatureEnvelope": {
        "kind": K,
        "message": TEXT,
        "order": K,
        "original_sha256": K,
        "ref": K,
        "spot_choice": K,
        "title": TEXT,
    },
    "documents.SignatureEvent": {
        **SIGN,
        "consent_version": K,
        "kind": K,
        "method": K,
        "office_label": K,
        "original_sha256": K,
        "reason": TEXT,
        "typed_name": NAME,
    },
    "documents.SignedCopy": {"seal_certificate_sha256": K, "sha256": K},
    "documents.SignedDocument": {"seal_certificate_sha256": K, "sha256": K},
    "documents.SignerSlot": {"chosen_as": K, "office": K, "reason": TEXT},
    # D-ESIGN-PLACE: a signing being prepared; the page pictures show the real
    # document, so they are cleared (the page is drawn again when opened).
    "documents.SigningDraft": {
        "title": TEXT,
        "kind": K,
        "order": K,
        "message": TEXT,
        "lines": K,
    },
    "documents.SigningDraftPage": {"problem": K, "png": CLEAR},
    # D-ESIGN-ART: a signature picture is personal data: the picture is
    # cleared in the copy (the signing page then offers the styles again).
    "documents.AdoptedSignature": {"style": K, "name_text": NAME, "png": CLEAR, "sha256": HASH},
    # D-LETTERS: letters to one person or company.
    "documents.BoardLetter": {"ref": K},
    "documents.BoardLetterVersion": {
        "recipient_name": ORG,
        "recipient_address": ADDRESS,
        "subject": TEXT,
        "salutation": TEXT,
        "body": TEXT,
        "closing": TEXT,
        "signers": K,
        "sha256": K,
    },
    # D-MAIL-ATTACH: its file is an Attachment, masked as every other. One person's
    # rows differ in the upload's checksum or in the title, so both masked values stay distinct.
    "documents.MailAttachment": {"title": REF, "sha256": HASH},
    "documents.BoardLetterEvent": {
        "kind": K,
        "text": TEXT,
        "alone": K,
        "mail_class": K,
        "provider_orders": REF,
    },
    # D-LETTER-TRACK: PostGrid's order and the USPS number lead to the recipient.
    "documents.BoardLetterTracking": {
        "order_id": REF,
        "field": K,
        "value": K,
        "tracking_number": REF,
    },
    "documents.StandingAcknowledgement": {"kind": K},
    "governance.AgendaComment": {"body": TEXT},
    "governance.AgendaItem": {
        "description": TEXT,
        "kind": K,
        "link_url": CLEAR,
        "motion_text": TEXT,
        "outcome_note": TEXT,
        "private_reason": TEXT,
        "private_topic": K,
        "public_outcome_text": TEXT,
        "source_fingerprint": K,
        "source_key": K,
        "state": K,
        "tags": K,
        "title": TEXT,
    },
    "governance.AgendaReply": {"text": TEXT},
    "governance.BoardDecision": {
        "documents": JSON_TEXT,
        "eligible": JSON_TEXT,
        "excluded": JSON_TEXT,
        "path": K,
        "record_outcome": K,
        "rule": K,
        "rule_citation": K,
        "text": TEXT,
    },
    # D-VOTE-RECORD: the random R- code and the file's hash, as SignedDocument.
    "governance.BoardDecisionRecord": {"ref": K, "sha256": K},
    # D-MINUTES-COPY: names and offices as printed; the M- code and the hash.
    "governance.CertifiedMinutes": {
        "attendance": JSON_TEXT,
        "ref": K,
        "sha256": K,
        "signer_name": TEXT,
        "signer_office": TEXT,
    },
    "governance.BoardDecisionResult": {"executive_number": K, "how": K, "outcome": K},
    "governance.BoardVote": {"choice": K, "how": K, "note": TEXT},
    "governance.LiveBallot": {"choice": K, "how": K},
    "governance.MeetingCheckIn": {"how": K, "token_hash": HASH, "fresh_method": K, "basis": K},
    "governance.PhoneVoteAnswer": {"note": TEXT},
    # 0.90.0 (D195, D196): the chair's notes and the minutes are free text; the
    # check-in code's key is a secret (a masked copy gets a new one).
    "governance.LiveMeeting": {
        "general_notes": TEXT,
        "private_notes": TEXT,
        "agenda_numbers": KEEP,  # item ids to their agenda labels (1, E1)
    },
    "governance.LiveItemWork": {"notes": TEXT, "outcome": K, "record_outcome": K},
    "governance.LiveMinutes": {
        "text": TEXT,
        "private": TEXT,
        "mode": K,
        "sha256": K,
        "correction_by": K,
    },
    "governance.LiveMinutesApproval": {"sha256": K},
    "governance.ActionItem": {"text": TEXT},
    "governance.MeetingArrival": {"how": K},
    "governance.MeetingArrivalReversal": {"reason": TEXT},
    # The attendance log (owner 2026-12-16): codes kept; the homes snapshot
    # names street addresses, so its strings become placeholder text.
    "governance.AttendanceEvent": {
        "kind": K,
        "how": K,
        "where": K,
        "device": K,
        "role": K,
        "homes": JSON_TEXT,
    },
    "governance.MeetingQR": {"key": HASH},
    "governance.PhoneVoteDisputeResolution": {"outcome": K, "note": TEXT},
    "core.BackgroundRun": {
        "kind": K,
        "key": K,
        "params": K,
        "state": K,
        "step": K,
        "message": TEXT,
        "error": TEXT,
        "result_url": K,
    },
    "governance.ConsentSignature": SIGN,
    "governance.FrozenVoteDocument": {"sha256": K, "title": TEXT},
    # 0.95.0 (D-STATUTE-0.95): a recording's link may name a private host.
    "governance.MeetingRecording": {"url": CLEAR},
    "governance.GovernanceTopicCycle": {"topic": K},
    # 0.94.0: generated titles and citations; no personal data.
    "governance.BaseCalendarEntry": {"key": K, "kind": K, "title": K, "citation": K},
    "governance.MeetingMinutesNotes": {"private_notes": TEXT, "public_notes": TEXT},
    "governance.MeetingPublication": {"content": JSON_TEXT, "search_text": TEXT, "sha256": K},
    "governance.PresidentsLetter": {
        "body": TEXT,
        "computed_facts": JSON_TEXT,
        "draft_source": K,
        "facts": JSON_TEXT,
        "personal_notes": TEXT,
        "sent_sha256": K,
        "state": K,
        "title": TEXT,
        "tone": K,
    },
    # D-LETTER-SKIP: the board's reason for not sending a year's letter.
    "governance.LetterSkip": {"reason": TEXT},
    "governance.PresidentsLetterApproval": {"body_sha256": K, "decision": K, "note": TEXT},
    "governance.PublishedLetter": {
        "body": TEXT,
        "facts": JSON_TEXT,
        "pdf_sha256": K,
        "sha256": K,
        "signature": TEXT,
        "title": TEXT,
    },
    "governance.TopicRequest": {
        "board_reply": TEXT,
        "decline_reason": TEXT,
        "description": TEXT,
        "state": K,
        "title": TEXT,
    },
    "governance.VoteDocument": {"subject_kind": K, "title": TEXT},
    "governance.VoteDocumentFreeze": {"manifest_sha256": K, "subject_kind": K},
    "ledger.AnomalyDecision": {"outcome": K, "reason": TEXT},
    "ledger.AnomalyFinding": {
        "explanation": TEXT,
        "key": K,
        "rule": K,
        "severity": K,
        "target_id": K,
        "target_type": K,
        "title": TEXT,
    },
    "ledger.AnomalyRun": {"by_rule": K},
    "ledger.AuditExport": {"label": TEXT},
    "ledger.AuditExportResult": {
        "error": K,
        "file": FILE,
        "manifest": JSON_TEXT,
        "sha256": FILE_SHA,
        "signature": K,
    },
    "ledger.BankFeedFetch": {"code": K, "kind": K, "message": K},
    "ledger.BooksStartDecision": {"note": TEXT},
    # The chart of accounts, budgets and opening balances: the association's
    # own account names and amounts, kept so finance stays realistic.
    "ledger.BooksStartFromHistory": {"accounts": K, "closings": K},
    "ledger.BooksStartRequest": {"accounts": K, "closings": K, "plan_key": K},
    "ledger.HistoryCloseDecision": {"how": K, "note": TEXT},
    "ledger.HistoryCloseRequest": {
        "months": K,
        "plan_key": K,
        "years": K,
    },
    "ledger.BudgetVersion": {"kind": K, "lines": K, "reason": TEXT, "resolution_ref": K},
    "ledger.ChartAccount": {"found_as": K, "fund": K, "kind": K, "name": K, "number": K},
    "ledger.HistoricBatch": {
        "basis": K,
        "counts": K,
        "period_end": K,
        "period_start": K,
        "sha256": K,
    },
    "ledger.HistoricCategoryMap": {"account": K, "category_code": K, "side": K},
    # Historic rows carry payees and memos: every typed string becomes
    # placeholder text, codes, dates and amounts stay.
    "ledger.HistoricCorrection": {"file": K, "row_id": K, "values": JSON_TEXT},
    "ledger.HistoricCorrectionDecision": {"reason": TEXT},
    "ledger.HistoricDifferenceNote": {"basis": K, "fund": K, "reason": TEXT},
    "ledger.HistoricMonthBasis": {"basis": K},
    "ledger.HistoricRecord": {"file": K, "row_id": K, "values": JSON_TEXT},
    "ledger.HistoricUpload": {
        "file": FILE,
        "kind": K,
        "manifest": JSON_TEXT,
        "original_filename": FILENAME,
        "period_end": K,
        "period_start": K,
        "scan_result": K,
        "sha256": FILE_SHA,
    },
    "ledger.HistoricUploadScan": {"result": K, "scanner": K},
    "ledger.ImportBatch": {"sha256": K, "warnings": JSON_TEXT},
    "ledger.ImportReversal": {"reason": TEXT},
    "ledger.ImportReversalDecision": {"outcome": K, "reason": TEXT},
    "ledger.ImportReversalRequest": {"reason": TEXT},
    "ledger.InsightAccountFlag": {"account": K},
    "ledger.InvoiceAccrual": {
        "expense_account": K,
        "payable_account": K,
        "fund": K,
        "kind": K,
        "reference": REF,
    },
    "ledger.OpeningBalance": {"note": TEXT},
    "ledger.OpeningCorrection": {"reason": TEXT},
    "ledger.ReportingBasisChange": {"basis": K, "citation": K, "note": TEXT},
    "ledger.ReportingBasisDecision": {"note": TEXT},
    "ledger.ReserveExcess": {"source": K},
    "ledger.ReserveMinimum": {"resolution_ref": K},
    "ledger.SimpleFINAccount": {
        "currency": K,
        "external_id": REF,
        "last_four": LAST4,
        "name": TEXT,
        "org_name": K,
    },
    "ledger.StatementImport": {"kind": K, "mapping": JSON_TEXT, "missing_note": TEXT, "status": K},
    "ledger.StatementImportLine": {
        "bank_id": REF,
        "check_number": K,
        "description": TEXT,
        "duplicate_kind": K,
        "problem": K,
    },
    "ledger.StatementMapping": {"kind": K, "mapping": K},
    "ledger.YearEndProposal": {"step": K, "working": K},
    "ledger.ReserveDue": {"kind": K},
    "ledger.ExpectedTransferClose": {"reason": TEXT},
}

# simple_history's own columns on every historical table.
HISTORY_FIELDS = {"history_change_reason": TEXT, "history_type": KEEP}


# --- 0.54.0 and 0.55.0 finance records (classified at the 0.55.0 integration) ---------------
_LATER: dict[str, dict[str, str]] = {
    "accounts.Invitation": {"channel": K},
    "comms.Mailing": {"statement_period": K},
    "community.CommunityProfile": {"resale_code_notices": TEXT, "resale_leaseholds": TEXT},
    "ledger.AssessmentIncreaseApproval": {"rule_citation": K},
    "ledger.AssessmentRate": {"citation": K, "source": K},
    "ledger.AssessmentRateCancel": {"reason": TEXT, "resolution_ref": K},
    "ledger.BankSignerEvent": {"capacity": K, "change": K, "resolution_ref": K},
    "ledger.CapitalContribution": {
        "basis": K,
        "check_reference": REF,
        "citation": K,
        "exemption": K,
        "exemption_reason": TEXT,
        "fund": K,
        "method": K,
    },
    "ledger.CapitalContributionDecision": {"note": TEXT},
    "ledger.CapitalContributionEntry": {"role": K},
    "ledger.ChargeBack": {"citation": K, "citation_kind": K, "description": TEXT, "form_key": K},
    "ledger.ChargeBackDecision": {"note": TEXT, "outcome": K},
    "ledger.ChargeReversalDecision": {"note": TEXT, "outcome": K},
    "ledger.ChargeReversalRequest": {"kind": K, "reason": TEXT},
    "ledger.CheckSignature": {"check_kind": K, "check_number": K, "rule_citation": K},
    "ledger.FeedConnection": {"credential": K, "name": TEXT, "provider": K},
    "ledger.InterfundLoan": {
        "borrower_fund": K,
        "lender_fund": K,
        "purpose": TEXT,
        "resolution": K,
    },
    "ledger.InterfundLoanDecision": {"note": TEXT, "outcome": K},
    "ledger.InterfundLoanMovement": {"kind": K},
    "ledger.Investment": {
        "fund": K,
        "institution": ORG,
        "interest_paid": K,
        "kind": K,
        "last_four": LAST4,
        "note": TEXT,
    },
    "ledger.InvestmentDecision": {"note": TEXT},
    "ledger.InvestmentEvent": {
        "asset_account": K,
        "cash_account": K,
        "cash_fund": K,
        "fund": K,
        "income_account": K,
        "kind": K,
        "memo": TEXT,
    },
    "ledger.JournalDecision": {"note": TEXT, "outcome": K},
    "ledger.JournalEntry": {"basis": K, "reason": TEXT},
    "ledger.JournalLine": {"account": K, "account_kind": K, "fund": K, "memo": TEXT},
    "ledger.PettyCashCount": {"note": TEXT},
    "ledger.PettyCashReceipt": {
        "account": K,
        "account_kind": K,
        "description": TEXT,
        "paid_to": ORG,
    },
    "ledger.PettyCashReplenishment": {"check_number": K},
    "ledger.PettyCashSetup": {"note": TEXT},
    "ledger.ReserveStudyImport": {"rows": JSON_TEXT, "study_name": TEXT},
    "ledger.ReserveStudyImportDecision": {"outcome": K},
    "ledger.ReturnedCheck": {"fee_citation": K},
    "ledger.CheckFee": {"citation": K},
    "ledger.SimpleFINAccount": {"note": TEXT},
    "ledger.WriteOff": {"citation": K, "lien": K, "note": TEXT, "reason": K},
    "ledger.WriteOffCharge": {"fund": K},
    "ledger.WriteOffDecision": {"kind": K, "note": TEXT},
    "ledger.WriteOffPosting": {"fund": K},
    "ledger.WriteOffRecovery": {"fund": K, "method": K},
    "operations.VendorProfile": {"tin_last4": LAST4, "tin_type": K},
    "operations.WorkOrderEstimate": {"note": TEXT},
    "operations.WorkOrderEstimateApproval": {"note": TEXT},
    # Print and mail (D155), collection mailing costs, work order sends.
    "comms.PostGridTrueUp": {"journal_problem": K, "reason": TEXT, "bill_number": TEXT},
    "comms.PrintMailState": {"last_failure": TEXT},
    "comms.ProviderMailing": {"provider": K, "priced": K},
    "comms.MailPrice": {"key": K},
    # Send pressed on a mailing, followed by the worker (owner 2026-12-04).
    "comms.ServiceSend": {"provider": K, "token": REF},
    "comms.ServiceSendStep": {
        "kind": K,
        "copy": K,
        "idempotency_key": K,
        "order_id": REF,
        "message": TEXT,
        "result": JSON_TEXT,
    },
    "comms.HeldStatement": {"reason": TEXT},
    "comms.StatementRun": {"period": K, "outcome": K, "reason": TEXT},
    "comms.NoticeAutoRun": {"kind": K, "outcome": K, "reason": TEXT},
    "comms.ProviderPiece": {
        "copy": K,
        "idempotency_key": K,
        "mailing_class": K,
        "order_id": REF,
    },
    "comms.ProviderPieceEvent": {"field": K, "tracking_number": REF, "value": TEXT},
    "comms.ProviderSettlement": {"charge_problem": K},
    "ledger.CollectionMailingCost": {"citation": K, "how": K},
    "operations.WorkOrderSend": {
        "message_id": REF,
        "sent_by_role": K,
        "address_hash": HASH,
        "mode": K,
    },
}
for _model, _fields in _LATER.items():
    FIELDS.setdefault(_model, {}).update(_fields)
del _LATER
