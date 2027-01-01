"""Keep the association's configuration across a demo reseed (D53, D-RESEED).

``infra/poc/reseed-demo.sh`` replaces the community's data with a demo
dataset. Before it empties the database it runs ``keep_config export`` (with
the owner role, right after ``keep_logins export``) into the same root-only
temporary directory, shredded on exit; after migrating and after
``keep_logins import`` (the real logins are back under their ids), ``keep_config
import`` puts the configuration back, before the dataset is seeded. The seed
then only fills what is still unset (``community.demo.fill_rule``,
``default_feature``, ``unset_fields``) and leaves the security level and setup
mode alone (``seed_demo --kept-config``).

What is configuration and what is data is decided here, model by model, in
one place: :data:`CONFIG_MODELS` (carried over row for row, same ids),
:data:`KEPT_WITH_LOGINS` (``accounts.keep_logins``) and :data:`RESET_MODELS`
(replaced by the dataset). ``core/tests/test_keep_config.py`` fails for a
model in none of them, so a new model forces a decision.

* Saved service keys (Keys and connections, D93) are copied exactly as
  stored: the sealed bytes, never opened. They stay readable because the
  server's ``CREDENTIALS_KEK`` (and web's key) are in ``.env``, which a reseed
  never touches, and because a value's associated data names its change id,
  which is kept. Pins (the Stripe account, the SimpleFIN bank login) are read
  from the same records, so they come along. Only the changes in effect are
  kept: one still waiting (board approval, a notice period) is not, and the
  new data's board must see it proposed again (counted in the audit event).
* Delayed actions (D111) of configuration kinds that took effect come along
  (the security level and board permissions name them); open ones are not
  kept, and those about data (disposals) never are.
* Bank connections: a demo dataset's connection is marked ``demo`` and never
  reads a bank; it is never kept. A kept bank account comes back as a
  statement-file account: a kept bank-feed key reads nothing into the new
  data until a board member links the account again.
* A kept record may name a login that is not kept (a demo persona who
  approved a change in demo mode). That login comes back as a "former
  login": the same id, signed out for good (inactive, no password, no
  person, no sign-in method, an ``.invalid`` address), so the record still
  says the same thing. ``keep_logins`` never keeps former logins as logins.
* The books' structure is configuration (owner 2026-12-02): the chart of
  accounts, books categories and coding rules, expense lines, bank and cash
  accounts with their fund and chart account (and the bank connections
  feeding them), the accounting setup's account mapping, the reporting
  basis, the historic category mapping. The books' activity is data:
  entries, bank lines, matches, reconciliations, closes, budgets, the
  opening balances and the books' start date (:data:`ACTIVITY_FIELDS`
  clears those two from kept rows), because the dataset brings its own
  history. A dataset without books starts from the standard chart when none
  was kept (``community.demo.default_chart``).
* The audit log is not kept (POC only, as before); the import records one
  ``system.config_kept`` event naming the groups kept, never a value.

The file holds sealed keys and settings: never copy it anywhere.
"""

from __future__ import annotations

import hashlib
import json

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.management.color import no_style
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction

FORMAT = 1
KIND = "keep_config"
FORMER_DOMAIN = "reseed.invalid"

# What a person sets on Settings, Keys and connections and Server tasks, in
# import order (a row's foreign keys point at rows imported before it), with
# the group named in the audit event.
CONFIG_MODELS: tuple[tuple[str, str], ...] = (
    ("core.CredentialChange", "keys_and_connections"),
    ("core.CredentialValue", "keys_and_connections"),
    ("core.CredentialReseal", "keys_and_connections"),
    ("core.CredentialDecision", "keys_and_connections"),
    # Whether the kept Gemini key is on a paid plan: the answer is about that key (#591).
    ("core.AIKeyPlan", "keys_and_connections"),
    ("core.DelayedAction", "security_and_setup_mode"),
    ("core.DelayedActionEvent", "security_and_setup_mode"),
    ("core.SecurityLevelChange", "security_and_setup_mode"),
    ("core.ApprovalRuleChange", "security_and_setup_mode"),
    ("core.BoardPermissionMatrix", "security_and_setup_mode"),
    ("core.SetupModeEvent", "security_and_setup_mode"),
    ("core.SoleBoardAcknowledgement", "security_and_setup_mode"),
    ("core.FeatureSetting", "features"),
    ("core.BackupSchedule", "server_settings"),
    ("core.JobTime", "server_settings"),
    ("core.RestartWindow", "server_settings"),
    ("core.EnvironmentAppearance", "server_settings"),  # D182: read only on its own server
    ("core.UpdateStatus", "server_settings"),
    ("core.FileStoreSwitch", "server_settings"),
    ("core.TestCopyState", "server_settings"),
    ("core.RecoveryKitDeferral", "server_settings"),
    ("core.ServicePrice", "server_settings"),  # D-SERVICE-COSTS: prices a person typed
    ("comms.Tester", "testers"),
    ("comms.TestPhone", "testers"),
    # The association inbox's lists (0.70.0): topic addresses and blocked senders.
    ("comms.InboxTopicAddress", "community_settings"),
    ("comms.InboxBlockedSender", "community_settings"),
    # Inbox tags (0.73.0), filing rules and saved replies (0.74.0).
    ("comms.InboxTag", "community_settings"),
    ("comms.InboxFilingRule", "community_settings"),
    ("comms.InboxSavedReply", "community_settings"),
    ("comms.PaperMailSettings", "letters_and_mail"),
    ("comms.ImbSerial", "letters_and_mail"),
    ("ledger.LetterTemplate", "letters_and_mail"),
    ("ledger.CheckPrintSettings", "letters_and_mail"),
    ("community.WelcomeLetterVersion", "letters_and_mail"),
    # D-ARC-ACK: the board's "About this approval" wording (its versions).
    ("arc.ApprovalNoticeVersion", "letters_and_mail"),
    ("community.CommunityProfile", "community_settings"),
    ("community.GoverningRule", "community_settings"),
    ("community.HelpText", "community_settings"),
    # D-COMMUNITY-GUIDE: the board's Community guide answers are the community's own words.
    ("community.GuideEntry", "community_settings"),
    ("community.BrandLogo", "community_settings"),
    ("community.LotMapSettings", "community_settings"),
    ("community.LoginBackground", "community_settings"),
    # D-VOLUNTEER: the adopted volunteer terms (version 1 is the migration's seed).
    ("operations.VolunteerTerms", "community_settings"),
    ("comms.PushSubscription", "notification_choices"),
    # The books' structure (owner 2026-12-02: "the reseed appears to have
    # wiped out the GL structure"): accounts, funds, bank and cash accounts
    # with their fund and chart account, categories, coding rules, the
    # reporting basis. Activity (entries, lines, matches, closes, opening
    # balances, budgets) is the dataset's.
    ("ledger.FeedConnection", "books_structure"),
    ("ledger.SimpleFINAccount", "books_structure"),
    ("ledger.BankConnection", "books_structure"),
    ("ledger.BankAccountSetup", "books_structure"),
    ("ledger.StatementMapping", "books_structure"),
    ("ledger.GLCategory", "books_structure"),
    ("ledger.CodingRule", "books_structure"),
    ("ledger.ChartAccount", "books_structure"),
    ("operations.ExpenseCategory", "books_structure"),
    ("ledger.AccountingSetup", "books_structure"),
    ("ledger.ReportingBasisChange", "books_structure"),
    ("ledger.ReportingBasisDecision", "books_structure"),
    ("ledger.HistoricCategoryMap", "books_structure"),
    ("ledger.InsightAccountFlag", "books_structure"),
    # Last: each is about a row of any table above, and is kept only with it.
    ("core.ApprovalRuleUse", "security_and_setup_mode"),
    ("core.SoloApproval", "security_and_setup_mode"),
)
# Fields of kept rows that belong to the old data's history: opening
# balances and the books' start date (the opening balance date) go with the
# activity, and the dataset sets its own.
ACTIVITY_FIELDS = {
    "ledger.BankAccountSetup": {"opening_balance_cents": None},
    "ledger.AccountingSetup": {"opening_cash_cents": 0, "opening_cash_on": None},
    # A tester the board added from People (0.63.0) names that person, who is
    # community data: the row is kept (same address) without the link.
    "comms.Tester": {"person": None},
    # A kept bank account is never fed by a bank into the new (demo) data: it
    # comes back as a statement-file account, and a board member links it to
    # a bank connection's account again, on purpose (map_account).
    "ledger.BankConnection": {
        "feed": None,
        "provider": "file",
        "external_account_id": "",
        "last_synced_at": None,
        "last_error_status": None,
    },
}
GROUPS = tuple(dict.fromkeys(group for _, group in CONFIG_MODELS))
# The kept logins' own notification choices on their contact details (the
# rest of a contact profile is community data, like the person).
CONTACT_PREFERENCES = ("weekly_digest", "board_email_mode")

# Carried by accounts.keep_logins (the real logins, D53).
KEPT_WITH_LOGINS = frozenset(
    {
        "accounts.User",
        "mfa.Authenticator",
        "account.EmailAddress",
        "core.HostTask",  # the kept logins' server tasks
        "core.Heartbeat",  # the backup heartbeats
    }
)

# Community data and run-time state: replaced by the dataset (or emptied).
# Simple-history tables follow their model and are reset either way.
_RESET = {
    "auth": "Permission Group",
    "contenttypes": "ContentType",
    "sessions": "Session",
    "procrastinate": "ProcrastinateWorker ProcrastinateJob ProcrastinateEvent "
    "ProcrastinatePeriodicDefer",
    "account": "EmailConfirmation",
    "axes": "AccessFailureLog AccessAttempt AccessAttemptExpiration AccessLog",
    "core": """
        WorkflowEvent ErrorTally ErrorSignature IssueRecord AlertState DemoSeed DemoPersona OpsEvent
        OpsTally JobRun WorkerLife ProviderCheck GrowthSnapshot ServerSample Incident IncidentEntry
        IncidentClosure
        AIPlanWarning
        DashboardVisit PortalPresence HostTaskDecision DrTest EmergencySheet
        EmergencySheetEvent EmergencySheetAnswer
        BackgroundRun FailedWork AIUsage AIUsageNotice ServiceBill ServiceBillRead
        ChainEpoch ChainSeal ChainWatermark ChainAnchor ChainVerification
    """,
    "accounts": """
        Invitation MfaReset AccessReview AccountRecovery RecoveryShortening
        RecoveryShorteningDecision RecoveryLink PhoneSignIn PhoneCodeEvent AuthenticatorHold
        ReminderDismissal LoginStatusEvent ConnectorClient ConnectorCode ConnectorGrant
    """,
    "audit": "AuditEvent AuditEventNetwork WorkerJob WorkerDay",
    "community": """
        Lot Person Account Ownership BoardSeat OfficeHolding RoleAssignment SysadminNomination
        AssistantPassage AssistantLibrary AssistantQuestion AssistantUse AssistantSynonym
        AssistantTally
        CommonArea ContactProfile AccountContact ContactMethod AccountChangeRequest
        PersonNameChange BoardSeatNomination ReservationSettings Reservation RetentionRun
        OwnerSetupProgress
        SetupStepRecord RegisterImport RegisterImportScan HelpMark GoverningSource
        DocumentReading RuleProposal RuleProposalDecision VendorTrade CommunityVendor
        ScanReading ScanPage ScanLine ScanLineCheck
        VendorReview ReviewRevision ReviewDecision ReviewWithdrawal ReviewPhoto PhotoDecision
        ReviewReport ReportDecision VendorMerge VendorMergeMember PersonMerge
        PersonMergeProposal DeliveryRequest DeliveryRequestDecision
    """,
    "comms": """
        Announcement AnnouncementRead AnnouncementDismissal
        AnnouncementChange Event ThreadMessage FaqEntry
        DigestItem BoardDigestItem SmsVerification UrgentNotice EventRsvp EventRsvpHousehold
        TextMessage HelperText
        VolunteerSlot
        VolunteerSignup Mailing MailingEvent CombinedPart PaperMailFee MailPiece MailPieceScan
        MailPieceOutcome
        UspsPollState EmailBounce EmailBounceClear BounceFollowUp BouncePollState OutgoingEmail
        SentEmailDetail EmailDelivery EmailProviderState EmailUsageNotice ProviderMailing
        ProviderPiece ProviderPieceEvent MailPrice HeldStatement HeldStatementMark EmailSendFailure
        AfterCommitSend AfterCommitSendAttempt BoardNotice ProviderSettlement CaseLetterCopy
        PrintMailState PostGridTrueUp PostGridBillPiece ServiceSend ServiceSendStep
        StatementRun NoticeAutoRun SavedDraft
        InboxReplyCode InboundEmail InboundEmailPerson InboundAttachment InboundAttachmentScan
        InboxAction InboxActionTag InboxPollState BringItem BringWant ThreadParticipant
        ThreadParticipantEnd
        ThreadOutsideCode ThreadOutsideCodeRevoke ThreadDelivery ThreadAnonymity
        ThreadMessageDiscard InboxDigestChoice InboxPhishingCheck MailHold HeldMessage
        InboundReading
        HeldPayload HeldRelease HeldOutcome
        OwnerCommunication CommunicationDecision CommunicationRelease CommunicationDelivery
        CommunicationReminder
    """,
    "operations": """
        BoardTask Vendor WorkOrder Contract Invoice InvoiceApproval
        ContractApproval WorkOrderEstimate WorkOrderEstimateApproval InvoicePayment OwnerRequest
        ComplianceItem CapitalProject CapitalProjectEvent CapitalProjectApproval ChangeOrder
        ChangeOrderDecision CapitalProjectLink InsuranceClaim InsuranceClaimEvent
        SettlementOffer SettlementApproval InsuranceMoney ReimbursementClaim
        ReimbursementRequest ReimbursementDecision ReimbursementInvoice RequestPayout
        RequestPayoutItem ClaimCreditChoice ClaimCredit ClaimCreditUndo VendorCheck
        VendorCheckEvent VendorProfile OnboardingRound OnboardingLink VendorFile
        VendorFileScan OnboardingSubmission OnboardingDecision VendorConflict
        VendorRequirement VendorTerms VendorFileDisposal WorkOrderSend DeclarationsReading
        BillReading DisbursementRegisterSignature ServiceInvoiceRule ServiceInvoice
        ServiceBilling ServiceTopUpRule ServiceTopUpStep ServiceTopUp CertificateCheck
        StandingApproval StandingApprovalStep StandingAct RoutineBillApproval
        ExpenseLineChange SpendAuthorization VendorCharge VendorChargeBill
        VolunteerActivity VolunteerTurn VolunteerTurnChange VolunteerSwap VolunteerDone
        VolunteerBackup VolunteerTermsAcceptance VolunteerNotice
        VolunteerShift VolunteerShiftPlace VolunteerCall VolunteerCallAnswer
        VolunteerWorkRecord VolunteerWorkHelper
        InspectionPlan Inspection InspectionRecord InspectionNote InspectionPhoto Finding
        RainReading InspectionReminderMark
    """,
    "documents": """
        Folder Document DocumentVersion VersionScan Attachment AttachmentScan SignatureEnvelope
        SignerSlot SignatureEvent SignedDocument SignedCopy StandingAcknowledgement InsurancePolicy
        VendorCertificate ContractTerms RenewalDecision RenewalReminder RenewalSetAside LegalHold
        InsuranceCoveragePart InsuranceCoverageLine InsuranceLapseNotice
        RecordsRequestDocument
        LegalHoldRelease DisposalRequest DisposalRequestItem DisposalDecision DocumentDisposal
        RetentionScan DisposalCertificate
        SigningDraft SigningDraftPage
        AdoptedSignature BoardLetter BoardLetterVersion BoardLetterEvent
        BoardLetterTracking
        MailAttachment
        AddedDocument
    """,
    "governance": """
        Meeting Attendance Resolution ResolutionRead DailySummaryLine DailySummaryPaper
        DailySummaryRun RecordsRequest Vote VoteOption Ballot SecretChoice Committee
        CommitteeMembership CommitteeTopic Election Candidate ElectionParticipation
        ElectionChoice ElectionResult Proxy ConsentRequest ConsentSignature BallotLink
        MeetingPacket MeetingPacketItem MinutesApproval Survey SurveyQuestion SurveyChoice
        SurveyParticipation SurveyResponse SurveyAnswer PendingSecretChoice VoteDocument
        VoteDocumentFreeze FrozenVoteDocument AgendaItem BoardDecision BoardDecisionReminder
        BoardVote BoardDecisionResult BoardDecisionRecord MeetingMinutesNotes
        MeetingPublication TopicRequest
        AgendaComment AgendaReply AgendaReplyAgreement GovernanceTopicCycle PresidentsLetter
        PresidentsLetterApproval PublishedLetter PublishedLetterDelivery LetterSkip
        LiveMeeting MeetingCheckIn LiveBallot PhoneVoteAnswer PhoneVoteDisputeResolution
        LivePhase LiveItemWork MeetingQR MeetingArrival MeetingArrivalReversal AttendanceEvent
        AttendancePing MeetingPlace
        LiveMinutes LiveMinutesApproval CertifiedMinutes MinutesWithheld ActionItem
        CommitteeSenderProposal CommitteeConversation BaseCalendarEntry
        CandidateSessionRequest CandidateSession MeetingRecording AmendmentReviewer
        AmendmentBallot Amendment AmendmentPaperCode AmendmentPaperScan AmendmentPaperCheck
        AmendmentRecord AmendmentBallotCopy
        AmendmentReviewCertificate QuorumAdjournment
    """,
    "arc": """
        ArcRequest ArcRequestRevision ReviewerVote Decision DecisionVote ArcProjectType
        LotNeighbor NeighborImport NeighborImportScan SignoffRequest SignoffResponse ScanReading
        SignoffProposal SignoffReminder
        SignoffLapse ArcPaperReference ArcPaperScan ArcPaperCheck DecisionNotice
        ApprovalAcknowledgement ApprovalReminder ApprovalReminderStop
        VoteReminder ArcFileRemoval CompletionReminder
    """,
    "compliance": "Violation OwnerResponse",
    # Site use counts (owner 2026-12-05): usage, not configuration.
    "analytics": "DailyCount SearchWord",
    "ledger": """
        LedgerEntry EntryMoveNotice Budget BudgetLine CollectionCase ResaleRequest
        ResaleCertificateRevision
        DepositBatch DepositItem BankReconciliation ReconciledItem
        CourtesyReminder StatementEmail CollectionLetter FormerOwnerNotice ReserveComponent
        ReservePlanSettings ReserveStudySnapshot BankTransaction BankBalance
        BankMatch BankSettlement BankSettlementItem ChargeNumber PaymentApplication
        AssessmentPostingCheck DisbursementBatch
        DisbursementLine DisbursementDecision DisbursementEntry DisbursementCheck
        DisbursementCheckEvent BankFeedFetch StatementImport
        StatementImportLine ImportBatch ImportReversalRequest ImportReversal
        ImportReversalDecision
        BankLineVoid OpeningBalance OpeningCorrection
        OpeningCorrectionAgreement GLEntry PeriodClose ClosedFigures GLMappingChange
        PeriodReopenRequest
        PeriodReopenDecision ExceptionNote ExceptionAgreement CloseRun YearEndPackage
        InvoiceAccrual BooksStartRequest
        BooksStartDecision BooksStartFromHistory HistoryCloseRequest HistoryCloseDecision
        HistoricUpload HistoricUploadScan HistoricBatch
        HistoricRecord HistoricCorrection HistoricCorrectionDecision
        HistoricMonthBasis HistoricDifferenceNote JournalEntry JournalLine
        JournalDecision ChargeBack ChargeBackDecision AnomalyRun AnomalyFinding AnomalyDecision
        AuditExport AuditExportResult BudgetVersion ReserveMinimum ReserveExcess
        ReserveExcessProposal CapitalContribution CapitalContributionDecision
        CapitalContributionEntry ReturnedCheck CheckFee CollectionMailingCost
        BankSignerEvent CheckSignature AssessmentIncreaseApproval AssessmentRate
        AssessmentRateCancel AssessmentRateHold SpecialAssessment SpecialAssessmentShare
        SpecialAssessmentInstallment SpecialAssessmentCharge SpecialAssessmentLateFee
        SpecialAssessmentCancel SpecialAssessmentNotice PaymentPlan PaymentPlanInstallment
        PaymentPlanEvent InterfundLoan InterfundLoanInstallment InterfundLoanDecision
        InterfundLoanMovement PettyCashSetup PettyCashReceipt PettyCashReplenishment
        PettyCashCount ReserveStudyImport ReserveStudyImportDecision CarriedCollectionStage
        OpeningStatementSend OpeningStatementEmailFailure DoublePaymentCheck Investment
        InvestmentDecision InvestmentEvent InvestmentBankLink LegalEvent ChargeReversalRequest
        ChargeReversalDecision WriteOff WriteOffCharge WriteOffDecision WriteOffPosting
        WriteOffRecovery YearEndProposal ReserveSweep ExpectedTransferLine ExpectedTransferMatch
        ExpectedTransferClose YearEndOutcome StatementSend ReserveDue CollectionHold
        CollectionAutoStep
    """,
    "payments": """
        PendingCheckout StripePayment StripeEvent PaymentAlert StripeBalanceTransaction
        StripePayout StripePayoutItem StripeReconciliation StripeCustomer AutopaySetup
        AutopayAttempt AutopayEvent AutopayReview AutopayReviewDecision
        StripeDifferenceClosure StripeDifferenceClosureDecision StripeTestReset
        SavedBankEvent RefundRequest RefundStep StatementPayCode StripeRefundStatus
        AutopayPauseAll
    """,
}
RESET_MODELS = frozenset(f"{app}.{name}" for app, names in _RESET.items() for name in names.split())

# Delayed actions (core.delayed kinds): configuration ones are kept, those
# about community data are not.
CONFIG_DELAYED_KINDS = frozenset(
    {
        "security.lower",
        "security.window_longer",
        "board.permissions",
        "backup.retention_lower",
        "rules.loosen",
        "rules.household_private",
        "approval_rules.loosen",
        "setup_mode.reopen",  # kept with the setup mode history it explains
        "feature_turn_on",  # D-ASSISTANT: a feature switched on by two board members
        "connector_turn_on",  # D-CONNECTOR: the same, asked before 0.230.0
    }
)
DATA_DELAYED_KINDS = frozenset(
    {
        "vendor.w9_disposal",
        "records.disposal",
        "inbox_save_address",
        "inbox_purge",
        "thread_anonymous_off",
        # D-GOLIVE-SIGNUP: about this community's mail, money and homes.
        "mail_hold.signups_open",
        "payments.autopay_resume",
        "ledger.opening_import",
    }
)

# Governing rules that are the books' activity rather than configuration: the
# monthly assessment is scheduled in the ledger (D149) and every dataset's
# history (charges, credits, refunds) is built on its own amount.
DATASET_RULES = frozenset({"dues.monthly_cents"})


class KeepConfigError(Exception):
    pass


def classification(model) -> str:
    """'config', 'logins', 'reset', or '' for a model nobody classified."""
    label = model._meta.label
    if label in dict(CONFIG_MODELS):
        return "config"
    if label in KEPT_WITH_LOGINS:
        return "logins"
    if label in RESET_MODELS:
        return "reset"
    base = getattr(model, "instance_type", None)  # a simple-history table
    if base is not None and classification(base):
        return "reset"
    return ""


def _require_demo_allowed() -> None:
    if not settings.SEED_DEMO_ALLOWED:
        raise KeepConfigError("Refusing: only on a demo deployment (SEED_DEMO_ALLOWED=true).")


# Append-only tables a migration seeds a first row in (operations 0028 seeds volunteer
# terms version 1): on import the seeded rows are matched by id, not refused.
SEEDED_APPEND_ONLY = frozenset({"operations.VolunteerTerms"})


def _models():
    return [(apps.get_model(label), group) for label, group in CONFIG_MODELS]


def schema() -> str:
    """A fingerprint of the kept tables' columns: a file from other code is refused."""
    parts = []
    for model, _ in _models():
        cols = sorted(f.attname for f in model._meta.concrete_fields)
        parts.append(f"{model._meta.label}:{','.join(cols)}")
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _user_fields(model):
    from accounts.models import User

    return [
        f
        for f in model._meta.concrete_fields
        if f.is_relation and f.related_model is User and f.many_to_one | f.one_to_one
    ]


def _key_changes() -> tuple[set[int], int]:
    """The saved key changes in effect (their ids), and how many were still
    waiting (board approval or a notice period): those are not kept and must
    be proposed again to the new data's board. Read from the records alone,
    never opening a value (core.credentials._load's rules)."""
    from django.utils import timezone

    from core import credentials
    from core.models import CredentialChange, CredentialDecision, SoloApproval

    now = timezone.now()
    changes = list(CredentialChange.objects.order_by("requested_at", "id"))
    decisions: dict[int, list] = {}
    for d in CredentialDecision.objects.order_by("at", "id"):
        decisions.setdefault(d.change_id, []).append(d)
    alone = frozenset(
        SoloApproval.objects.filter(target_type="core.credentialchange").values_list(
            "target_id", flat=True
        )
    )
    newest = {c.service: c.pk for c in changes}
    applied, waiting = set(), 0
    for c in changes:
        state = credentials._evaluate(c, decisions.get(c.pk, []), now, alone).state
        if state == credentials.ACTIVE:
            applied.add(c.pk)
        elif state == credentials.WAITING or (
            state == credentials.PENDING and newest[c.service] == c.pk
        ):
            waiting += 1
    return applied, waiting


def _delayed_actions() -> tuple[set[int], int]:
    """Configuration delayed actions that took effect (their ids), and how
    many were still open: open ones are not kept (proposed again)."""
    from core.models import DelayedAction, DelayedActionEvent

    actions = set(
        DelayedAction.objects.filter(kind__in=CONFIG_DELAYED_KINDS).values_list("pk", flat=True)
    )
    ended = dict(
        DelayedActionEvent.objects.filter(
            action_id__in=actions, kind__in=["applied", "cancelled", "failed"]
        ).values_list("action_id", "kind")
    )
    applied = {pk for pk, kind in ended.items() if kind == "applied"}
    return applied, len(actions - set(ended))


def _is_demo_name(name: str) -> bool:
    from community import demo

    return (name or "").rstrip().endswith(demo.DEMO_SUFFIX)


def _rows(model, kept_users: set[int], exported: dict[str, set], keep: dict) -> list:
    """The rows of ``model`` that are kept (most: all of them)."""
    label = model._meta.label
    qs = model._base_manager.order_by("pk")
    if label == "core.CredentialChange":
        qs = qs.filter(pk__in=keep["key_changes"])
    elif label in ("core.CredentialValue", "core.CredentialDecision"):
        qs = qs.filter(change_id__in=exported["core.CredentialChange"])
    elif label == "core.CredentialReseal":
        qs = qs.filter(value_id__in=exported["core.CredentialValue"])
    elif label == "core.DelayedAction":
        qs = qs.filter(pk__in=keep["actions"])
    elif label == "ledger.FeedConnection":
        # A demo dataset's connection never reads a bank and is never kept.
        qs = qs.filter(demo=False)
    elif label == "ledger.SimpleFINAccount":
        qs = qs.filter(feed_id__in=exported["ledger.FeedConnection"])
    elif label == "ledger.BankConnection":
        rows = [
            r
            for r in qs.select_related("feed")
            if not _is_demo_name(r.display_name) and not (r.feed and r.feed.demo)
        ]
        return rows
    elif label in ("ledger.BankAccountSetup", "ledger.StatementMapping"):
        qs = qs.filter(connection_id__in=exported["ledger.BankConnection"])
    elif label == "ledger.CodingRule":
        rows = [
            r
            for r in qs
            if not _is_demo_name(r.name)
            and (r.connection_id is None or r.connection_id in exported["ledger.BankConnection"])
        ]
        return rows
    elif label == "core.DelayedActionEvent":
        qs = qs.filter(action_id__in=exported["core.DelayedAction"])
    elif label in ("core.SoloApproval", "core.ApprovalRuleUse"):
        # One about something that is not kept would count for a new record that
        # happens to get the same number.
        rows = []
        for row in qs:
            ids = exported.get(_label_from_lower(row.target_type), set())
            if str(row.target_id) in {str(i) for i in ids}:
                rows.append(row)
        return rows
    elif label == "community.GoverningRule":
        qs = qs.exclude(key__in=DATASET_RULES)
    elif label == "comms.PushSubscription":
        qs = qs.filter(user_id__in=kept_users)
    return list(qs)


def _label_from_lower(target_type: str) -> str:
    for label, _ in CONFIG_MODELS:
        if label.lower() == target_type:
            return label
    return ""


def export_data() -> dict:
    from accounts import keep_logins
    from community.models import ContactProfile, Person
    from core.scoping import system_access

    _require_demo_allowed()
    with system_access("keep_config export"):
        kept_users = set(keep_logins.kept_users().values_list("pk", flat=True))
        exported: dict[str, set] = {}
        tables = []
        referenced: set[int] = set()
        key_changes, waiting_keys = _key_changes()
        actions, waiting_actions = _delayed_actions()
        keep = {"key_changes": key_changes, "actions": actions}
        for model, group in _models():
            rows = _rows(model, kept_users, exported, keep)
            exported[model._meta.label] = {r.pk for r in rows}
            for row in rows:
                for f in _user_fields(model):
                    value = getattr(row, f.attname)
                    if value is not None:
                        referenced.add(value)
            serialized = serializers.serialize("python", rows)
            for row in serialized:
                row["fields"].update(ACTIVITY_FIELDS.get(model._meta.label, {}))
            tables.append({"model": model._meta.label, "group": group, "rows": serialized})
        preferences = []
        for person in Person.objects.filter(user_id__in=kept_users).order_by("pk"):
            profile = ContactProfile.objects.filter(person=person).first()
            if profile is not None:
                preferences.append(
                    {"user": person.user_id}
                    | {name: getattr(profile, name) for name in CONTACT_PREFERENCES}
                )
    return {
        "format": FORMAT,
        "kind": KIND,
        "schema": schema(),
        "former_logins": sorted(referenced - kept_users),
        "tables": tables,
        "preferences": preferences,
        # Counts only: what was waiting and is not kept (proposed again).
        "not_kept": {"waiting_key_changes": waiting_keys, "waiting_actions": waiting_actions},
    }


def dumps(data: dict) -> str:
    return json.dumps(data, cls=DjangoJSONEncoder, sort_keys=True)


def check(data) -> None:
    """Refuse a file this version cannot read (another format or other code)."""
    if not isinstance(data, dict) or data.get("kind") != KIND or data.get("format") != FORMAT:
        raise KeepConfigError("Not a keep_config file this version can read.")
    if data.get("schema") != schema():
        raise KeepConfigError(
            "Refusing: the kept configuration was saved by other code (its tables differ)."
        )
    known = {label for label, _ in CONFIG_MODELS}
    if any(t.get("model") not in known for t in data.get("tables") or []):
        raise KeepConfigError("Refusing: the file names a table that is not configuration.")


def _former_login(user_id: int):
    from accounts.models import User

    user = User(
        pk=user_id,
        email=f"former-login-{user_id}@{FORMER_DOMAIN}",
        is_active=False,
        is_staff=False,
        is_superuser=False,
    )
    user.set_unusable_password()
    user.save(force_insert=True)
    return user


def import_data(data: dict) -> dict:
    """Put the kept configuration into a freshly migrated database (after
    keep_logins import, before seeding). Returns counts for the summary."""
    from accounts.models import User
    from audit.models import Channel
    from audit.services import record_event
    from community.models import ContactProfile, GoverningRule, Person
    from core.append_only import AppendOnlyModel
    from core.scoping import system_access

    _require_demo_allowed()
    check(data)
    former = [int(i) for i in data.get("former_logins") or []]
    if User.objects.filter(pk__in=former).exists():
        raise KeepConfigError("Refusing: a login with a former login's id already exists.")
    by_label = {t["model"]: t for t in data["tables"]}
    not_kept = data.get("not_kept") or {}
    rows = 0
    groups = []
    with transaction.atomic(), system_access("keep_config import"):
        # Rows point at rows of their own table (a chart account's parent):
        # checked when the whole configuration is in.
        with connection.cursor() as cursor:
            cursor.execute("SET CONSTRAINTS ALL DEFERRED")
        for user_id in former:
            _former_login(user_id)
        imported = []
        for model, group in _models():
            table = by_label.get(model._meta.label)
            if table is None:
                continue
            seeded = set()
            if model._base_manager.exists():
                if model._meta.label in SEEDED_APPEND_ONLY:
                    # Append-only rows a migration seeds (volunteer terms version 1):
                    # the kept copy of a seeded row is the same row, so it is skipped;
                    # every later kept version goes in. Anything else already there
                    # is still refused.
                    seeded = set(model._base_manager.values_list("pk", flat=True))
                    kept = {r.get("pk") for r in table["rows"]}
                    if not seeded <= kept:
                        raise KeepConfigError(
                            f"Refusing: {model._meta.label} already has records in this database."
                        )
                elif issubclass(model, AppendOnlyModel):
                    raise KeepConfigError(
                        f"Refusing: {model._meta.label} already has records in this database."
                    )
                else:
                    # A default row a migration made (one-row settings): the kept one wins.
                    model._base_manager.all().delete()
            for obj in serializers.deserialize("python", table["rows"]):
                if obj.object.pk in seeded:
                    continue
                since = getattr(obj.object, "updated_at", None)
                obj.save(force_insert=True)
                if isinstance(obj.object, GoverningRule):
                    # Loading writes no history: the value counts from its last change
                    # (``rules.rule_at``, #468 SIR-5405).
                    GoverningRule.history.bulk_history_create(
                        [obj.object], default_date=since, default_change_reason="kept"
                    )
                rows += 1
            imported.append(model)
            if table["rows"] and group not in groups:
                groups.append(group)
        for pref in data.get("preferences") or []:
            person = Person.objects.filter(user_id=pref.get("user")).first()
            if person is None:
                continue
            profile = ContactProfile.objects.filter(person=person).first() or ContactProfile(
                person=person
            )
            for name in CONTACT_PREFERENCES:
                if name in pref:
                    setattr(profile, name, pref[name])
            profile.save()
            if "notification_choices" not in groups:
                groups.append("notification_choices")
        # New rows continue after the kept ids.
        with connection.cursor() as cursor:
            for statement in connection.ops.sequence_reset_sql(no_style(), [User, *imported]):
                cursor.execute(statement)
        record_event(
            "system.config_kept",
            actor=None,
            channel=Channel.CLI,
            metadata={
                "groups": ",".join(groups),
                "rows": rows,
                "former_logins": len(former),
                "waiting_key_changes": int(not_kept.get("waiting_key_changes") or 0),
                "waiting_actions": int(not_kept.get("waiting_actions") or 0),
            },
        )
    from core import credentials

    credentials.forget()
    return {
        "rows": rows,
        "groups": groups,
        "former_logins": len(former),
        "waiting_key_changes": int(not_kept.get("waiting_key_changes") or 0),
    }


def summary(result: dict) -> str:
    groups = ", ".join(g.replace("_", " ") for g in result["groups"]) or "nothing"
    waiting = result.get("waiting_key_changes") or 0
    dropped = f" {waiting} waiting key change(s) not kept." if waiting else ""
    return f"Kept the configuration ({groups}).{dropped}"
