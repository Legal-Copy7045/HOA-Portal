"""Pennsylvania guidance for each community setting.

For every governing rule this records where the value normally comes from,
what the Pennsylvania Uniform Planned Community Act (68 Pa.C.S. Chapters 51 to 54)
says about it, and a worked example. Where the Act itself supplies a value
when the community's documents are silent, that is a *fallback*: the portal
uses it until the board records a value with its own citation.

This is orientation for the board, not legal advice. The statute is
summarised, not quoted; confirm the current text, and whether the
Declaration or Bylaws set something stricter, with the association's
counsel before relying on any of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

ACT = "68 Pa.C.S."

DISCLAIMER = (
    "Summaries of the Pennsylvania Uniform Planned Community Act (68 Pa.C.S. Chapters 51 to 54) "
    "for orientation only, not legal advice. Your Declaration and Bylaws may set stricter "
    "rules."
)

# Where a value usually comes from.
DECLARATION = "Declaration"
BYLAWS = "Bylaws"
RULES = "Rules and Regulations"
BOARD = "Board resolution"


@dataclass(frozen=True)
class Guide:
    source: str  # where the value usually comes from
    law: str  # what the Act says (or that it is silent)
    example: str  # a worked example, with the kind of citation to record
    fallback: str | None = None  # value used when nothing is recorded
    fallback_citation: str = ""


GROUP_NOTES: dict[str, str] = {
    "Invitations": (
        "Not covered by the Act: how the portal invites owners to sign up. Invitations go to the "
        "email on the owner's record (a printed letter, when switched on, to the mailing address "
        "on the record); nobody is required to use the portal."
    ),
    "Releases": (
        "Not covered by the Act: how the portal's own updates are installed on the server."
    ),
    "Dues": (
        f"The board adopts budgets and collects assessments ({ACT} § 5302(a)), allocated among "
        "lots as the Declaration says (§ 5207, § 5314). Unpaid assessments, late charges, fines "
        "and interest are a lien on the lot (§ 5315)."
    ),
    "Books and close": (
        f"The association keeps financial records sufficiently detailed for its resale "
        f"certificates and makes them reasonably available to owners ({ACT} § 5316, § 5407). "
        f"How the books are kept and closed is for the board, the Bylaws and the Declaration "
        f"(the annual accounting, the reserves)."
    ),
    "Invoices": (
        "The Act does not regulate how the board approves spending; these are internal "
        "controls the board sets by resolution."
    ),
    "Architectural review": (
        "The Act does not set architectural review deadlines. They come from the Declaration "
        "(or design guidelines adopted under it); a deemed-approval rule applies only if the "
        "Declaration provides one."
    ),
    "Violations": (
        f"The association may levy reasonable fines for violations only after notice and an "
        f"opportunity to be heard ({ACT} § 5302(a)(11)). The Act does not set day counts."
    ),
    "Meetings": (
        f"The association must meet at least once a year. Notice goes to every lot owner not "
        f"less than 10 nor more than 60 days before a meeting, stating the time, place and "
        f"business ({ACT} § 5308)."
    ),
    "Records": (
        f"The association keeps financial and other records and makes them reasonably "
        f"available for owners to examine ({ACT} § 5316)."
    ),
    "Resale": (
        f"A selling owner must give the buyer a certificate; the association supplies its part "
        f"within 10 days of the owner's request. The buyer may cancel within 5 days of receiving "
        f"it, or until conveyance, whichever comes first ({ACT} § 5407)."
    ),
    "Voting": (
        f"Unless the Bylaws say otherwise, a meeting has a quorum if owners holding 20% of the "
        f"votes are present in person or by proxy at the start ({ACT} § 5309). Amending the "
        f"Declaration needs at least 67% of the votes, or more if it says so (§ 5219)."
    ),
    "Online payments": (
        "The Act does not regulate how owners pay. Card networks allow surcharges on credit "
        "cards only, capped at 3% and disclosed before payment; bank and debit card payments "
        "carry no fee."
    ),
    "Privacy": (
        "The Act does not say how long an association keeps owners' contact details. Records "
        f"the Act requires (financial records, {ACT} § 5316), and the minutes and ballots the "
        "association keeps, are kept in full; contact details of people who "
        "have left are a board privacy policy."
    ),
    "Notices": (
        "Pennsylvania law generally lets an association give notice by electronic means to an "
        "owner who has agreed to receive it that way. See the notice provisions of the Uniform "
        f"Planned Community Act ({ACT} Chapter 53) and of the Nonprofit Corporation Law "
        "(15 Pa.C.S.). "
        "Owners who have not agreed get paper notices."
    ),
    "Disbursements": (
        f"Unless the Declaration says otherwise, any surplus the association has after paying "
        f"common expenses and funding reserves is paid to the owners in proportion to their "
        f"common expense liability or credited to them to reduce their future assessments "
        f'({ACT} § 5313, "Surplus funds"). Check what the '
        f"Declaration says. Many Declarations credit the "
        f"surplus to each owner who paid a share of the common expenses, in proportion to the "
        f"share paid, and apply it to the next assessments until it is used up; that gives no "
        f"basis for paying it in cash. Whether a credit stays with the home or follows the owner "
        f"who paid (a seller) is for the Bylaws or a board resolution, and belongs on the resale "
        f"certificate. Refunding an owner's own credit (for example after a sale) is not a "
        f"surplus distribution."
    ),
    "Server warnings": (
        "Not set by the Act; an operations choice. Keeping the portal running protects the "
        f"association's records, which it must keep ({ACT} § 5316)."
    ),
    # Finance gaps (D75-D78).
    "Special assessments": (
        f"The board levies assessments, including special assessments, under its powers "
        f"({ACT} § 5302(a)) and allocates them among the lots as the Declaration says "
        f"(§ 5314); unpaid installments are a lien on the lot like any assessment (§ 5315). "
        f"Many Declarations require the owners' approval of a special assessment above an "
        f"amount, or of capital improvements. Check the Declaration's limits, the vote needed "
        f"and the notice before the board levies."
    ),
    "Payment plans": (
        f"The Act does not regulate payment plans; agreeing one is part of collecting "
        f"assessments ({ACT} § 5302(a)) and does not release the lien (§ 5315). Waiving late "
        f"fees while a plan is kept is a board collection policy."
    ),
    "Reimbursements": (
        "The Act does not regulate how the association repays expenses a volunteer paid; "
        "these are internal financial controls the board sets by resolution, like invoice "
        "approval. Nobody approves or pays their own claim."
    ),
    "Budget preparation": (
        f"The board adopts the budget and the assessments that fund it ({ACT} § 5302(a)), "
        f"allocated among the lots as the Declaration says (§ 5314). Rounding the monthly "
        f"amount is a board decision; owners must get the notices the Bylaws require. The Act "
        f"sets no cap on increases; a Declaration's cap, and the owners' vote above it, are "
        f"the Declaration's."
    ),
    "Account recovery": (
        "Not set by the Act; a board security policy. The Act does not regulate how owners "
        "sign in. The waiting period and the lock afterwards protect votes, notices and "
        "payments if someone else gets into an owner's email."
    ),
    "Vendors": (
        "The Act does not regulate how the association onboards vendors; these are board "
        f"policy and internal controls. The association keeps its financial records ({ACT} "
        "§ 5316), which include what supports payments to vendors. Federal tax rules (Form W-9, "
        "Form 1099) and Pennsylvania's Home Improvement Consumer Protection Act and Workers' "
        "Compensation Act are summarized under What the law says; the tax preparer "
        "should confirm the tax rules."
    ),
    "Owner requests": (
        "The Act sets no response times for owner questions. These are service targets the "
        "board chooses."
    ),
    # D72
    "Renewals": (
        f"The Act requires the association to carry, to the extent reasonably available, "
        f"property insurance on the common and controlled facilities and comprehensive general "
        f"liability insurance including medical payments, and to tell every owner promptly, by "
        f"hand delivery or prepaid U.S. mail, if that insurance is not maintained "
        f"({ACT} § 5312(a), (c)). The Declaration often adds fidelity (crime) coverage and "
        f"directors' and officers' insurance. Reminder periods are a board decision."
    ),
    # D205
    "Insurance requirements": (
        "Optional. If the Declaration, the Bylaws, the board or a lender set insurance "
        "minimums, you can note them here. The portal compares them with the policies on file "
        "and only points out a difference; nothing is blocked. Leave everything blank if the "
        f"documents set none (many don't). What the Act says ({ACT} § 5312) is shown with "
        "each policy."
    ),
    "Document retention": (
        f"The association must keep financial and other records sufficiently detailed to "
        f"answer resale certificates and make them reasonably available to owners "
        f"({ACT} § 5316, § 5407); the Nonprofit Corporation Law adds minutes of members' and "
        f"board meetings and the membership register (15 Pa.C.S. § 5508). The Acts set no "
        f"number of years: the defaults (governing documents, minutes and the home records "
        f"forever, financial records 7 years, contracts 7 years after they end) are common "
        f"practice."
    ),
}

GUIDES: dict[str, Guide] = {
    # D42: the Act's own word is the fallback; most declarations use it too.
    "charge.term": Guide(
        DECLARATION,
        f"The Act calls the owners' regular share of the common expenses an assessment "
        f"({ACT} § 5302(a)(2), § 5314). The portal uses your covenants' word everywhere.",
        "Assessment: Declaration §6.1 (or Dues, if that is the word your covenants use).",
        fallback="Assessment",
        fallback_citation=f"{ACT} § 5302(a)(2) (the Act's word)",
    ),
    # D-EVERYDAY-TERM: a plain-words choice; blank uses the official title.
    "charge.everyday_term": Guide(
        BOARD,
        "Not covered by the Act: the name owners read day to day. Legal papers keep the "
        "covenants' title.",
        "Dues (the official title stays Common Facility Assessment).",
    ),
    "dues.monthly_cents": Guide(
        BOARD,
        f"Set by the board's adopted budget ({ACT} § 5302(a)), divided among lots by the "
        "Declaration's allocation (§ 5207). No statutory amount.",
        "$45.00 a month: Board resolution adopting the 2027 budget, under Declaration §6.",
    ),
    # D205: insurance requirements (no statutory amount: the documents say).
    "insurance.req.gl_occurrence_cents": Guide(
        DECLARATION,
        f"The board sets the amount ({ACT} § 5312(a)(2)), not less than any amount in the "
        "Declaration; the Act names no figure.",
        "$1,000,000 per occurrence: Declaration §11.2.",
    ),
    "insurance.req.gl_aggregate_cents": Guide(
        DECLARATION,
        "No amount in the Act.",
        "$2,000,000 aggregate: Declaration §11.2.",
    ),
    "insurance.req.d_and_o": Guide(
        BYLAWS,
        "Not required by the Act; many Declarations and Bylaws require it to protect "
        "volunteer board members.",
        "Required: Bylaws Article VIII, Section 4.",
    ),
    "insurance.req.d_and_o_cents": Guide(
        BYLAWS,
        "Not set by the Act.",
        "$1,000,000 each claim: Bylaws Article VIII, Section 4.",
    ),
    "insurance.req.fidelity": Guide(
        DECLARATION,
        "Not required by the Act; Declarations often require fidelity (crime) coverage for "
        "anyone who handles the association's money.",
        "Required: Declaration §11.5.",
    ),
    "insurance.req.fidelity_cents": Guide(
        DECLARATION,
        "Not set by the Act.",
        "$100,000: Declaration §11.5.",
    ),
    "insurance.req.fidelity_months": Guide(
        DECLARATION,
        "Not set by the Act. A common form is the reserve balance plus three months of "
        "assessments (the most money the association holds at one time).",
        "3: Declaration §11.5 (reserves plus three months of assessments).",
    ),
    "insurance.req.documents": Guide(
        DECLARATION,
        f"The Act's own insurance requirements ({ACT} § 5312) apply whatever the documents "
        "say and are checked separately; this asks only whether the Declaration, the Bylaws "
        "or the board add minimums.",
        "None: the Declaration and Bylaws are silent on insurance.",
    ),
    "insurance.common_facilities_value_cents": Guide(
        BOARD,
        f"Used for the property check under {ACT} § 5312(a)(1): the insurance, after "
        "deductibles, must be at least 80% of the actual cash value of the insured property, "
        "without land, excavations, foundations and other items normally excluded from "
        "property policies. The value comes from an appraisal or the agent.",
        "$40,000: Board resolution 2026-12-01 (agent's valuation of the entrance monument, "
        "signs and lighting).",
    ),
    "dues.due_day": Guide(
        DECLARATION,
        "Not set by the Act.",
        "Due on the 1st: Declaration §6.3 (or a board collection policy).",
    ),
    "dues.auto_post": Guide(
        BOARD,
        "Not covered by the Act; a bookkeeping choice.",
        "Yes: Board resolution 2027-01, monthly assessments posted automatically.",
    ),
    "dues.prorate_first_month": Guide(
        DECLARATION,
        "Not set by the Act; assessments follow the Declaration's allocation (§ 5207). "
        "Charging a new home's first owner from the day they took title is a board choice "
        "to confirm against the Declaration's assessment article (D175).",
        "Yes: Board resolution 2027-02, a new home's first month charged by day.",
    ),
    "late_fee.cents": Guide(
        DECLARATION,
        f"The association may charge for late payment of assessments ({ACT} § 5302(a)(11)), "
        "and late charges form part of its lien (§ 5315). The Act sets no amount, and the "
        "Declaration names interest only: adopt the fee by resolution and cite it here.",
        "$25.00 per late month: collection policy adopted by Board resolution under "
        "Declaration §6.5.",
    ),
    "collections.notice_days": Guide(
        BOARD,
        f"The Act does not set a notice period for collection letters; the association's "
        f"lien for unpaid assessments arises under {ACT} § 5315.",
        "10 days: collection policy, Board resolution 2027-02.",
    ),
    "collections.courtesy_reminder_day": Guide(
        BOARD,
        "Not set by the Act. A courtesy email is not a statutory notice; the printed "
        "delinquency letters are the association's formal notices.",
        "20: a courtesy email on the 20th to owners with a past-due balance.",
    ),
    "accounting.1099_threshold_cents": Guide(
        BOARD,
        "The IRS sets when a 1099-NEC or 1099-MISC is required, and Pennsylvania wants a copy "
        "of each one that is required for income from Pennsylvania. "
        "For payments made in 2026 and later it is $2,000 (it was $600), adjusted for "
        "inflation from 2027. Check the IRS instructions each January.",
        "$2,000 for 2026 payments.",
    ),
    "late_fee.grace_days": Guide(
        BOARD,
        "Not set by the Act.",
        "15 days after the due date: collection policy, Board resolution 2027-02.",
    ),
    "invoice.dual_approval_cents": Guide(
        BOARD,
        "Not covered by the Act; an internal financial control.",
        "Two approvals at $500 and over: Board resolution 2026-07 (spending controls).",
    ),
    "workorder.estimate_over_percent": Guide(
        BOARD,
        "Not covered by the Act; an internal financial control.",
        "Flag invoices more than 10% over the approved estimate: Board resolution 2026-07 "
        "(spending controls).",
    ),
    "contract.missing_invoice_grace_days": Guide(
        BOARD,
        "Not covered by the Act; an internal financial control.",
        "Chase a contract's invoice 15 days after it was due: Board resolution 2026-07 "
        "(spending controls).",
    ),
    "arc.completeness_days": Guide(
        DECLARATION,
        "Not set by the Act.",
        "10 days to confirm the application is complete: Declaration §9.2 or ARC guidelines.",
    ),
    "arc.review_days": Guide(
        DECLARATION,
        "Not set by the Act.",
        "30 days to decide a complete application: Declaration §9.3.",
    ),
    "arc.deemed_approval": Guide(
        DECLARATION,
        "Applies only if the Declaration provides it; the Act has no deemed-approval rule.",
        "Yes, deemed approved if not decided in 30 days: Declaration §9.3 (only if it says so).",
    ),
    "arc.appeal_days": Guide(
        DECLARATION,
        "Not set by the Act.",
        "30 days to appeal to the board: Declaration §9.6 or ARC guidelines.",
    ),
    "arc.approvals_required": Guide(
        DECLARATION,
        "Not set by the Act. Who decides architectural requests, and how many must agree, "
        "comes from the Declaration and the committee's charter.",
        "2 committee members must agree: ARC charter §3 (Board resolution).",
    ),
    "arc.return_votes_required": Guide(
        BOARD,
        "Not set by the Act. How many committee members' votes send a request back to the "
        "owner, or ask for a township permit, is the board's procedure (nothing is decided).",
        "1 vote returns it to the owner: Board resolution 2026-12 (ARC procedure).",
    ),
    "arc.deny_and_return": Guide(
        BOARD,
        "Not set by the Act. Whether a Deny vote holds a return until the full committee "
        "decides is the board's procedure.",
        "Wait for the full committee when anyone voted Deny: Board resolution 2026-12.",
    ),
    "arc.refer_days_before_deadline": Guide(
        BOARD,
        "Not set by the Act. When a request goes to the board because too few committee "
        "members may decide it is the board's procedure.",
        "5 business days before the review deadline: Board resolution 2026-12 (ARC procedure).",
    ),
    "arc.appeal_approvals_required": Guide(
        DECLARATION,
        "Not set by the Act. Appeals go to the board as the Declaration or Bylaws provide; "
        "board members who took part in the original decision do not decide the appeal.",
        "2 board members who took no part: Declaration §9.5.",
    ),
    "arc.clock_on_resubmission": Guide(
        BOARD,
        "Not covered by the Act. The review period is the Declaration's; whether a revised "
        "request starts a new period is the board's reading of it, recorded with a citation.",
        "Restarts: a revised request is a new application (Board resolution).",
    ),
    "arc.resubmit_days": Guide(
        BOARD,
        "Not covered by the Act. A request sent back and not revised is closed as withdrawn, "
        "never denied; the owner may apply again.",
        "90 days to resubmit (ARC guidelines).",
    ),
    "arc.approval_reminder_days": Guide(
        BOARD,
        "Not covered by the Act. How often the portal reminds owners to acknowledge the approval "
        "wording; the approval itself stands either way.",
        "Every 3 days, up to 12 emails (Board choice).",
    ),
    "arc.approval_unacknowledged_days": Guide(
        BOARD,
        "Not covered by the Act. When the board is told an approval is still not acknowledged; "
        "reminders go on weekly until it stops them or 12 have gone out.",
        "30 days (Board choice).",
    ),
    "arc.signoff_respond_days": Guide(
        BOARD,
        "Not covered by the Act. Neighbor acknowledgments inform the reviewers; the review "
        "deadlines that bind the committee come from the Declaration.",
        "14 days to respond (Board resolution or ARC guidelines).",
    ),
    "arc.signoff_first_reminder_days": Guide(
        BOARD,
        "Not covered by the Act; how neighbors are reminded is the board's practice.",
        "7 days before the deadline (Board resolution or ARC guidelines).",
    ),
    "arc.signoff_last_reminder_days": Guide(
        BOARD,
        "Not covered by the Act; how neighbors are reminded is the board's practice.",
        "2 days before the deadline (Board resolution or ARC guidelines).",
    ),
    "arc.signoff_on_no_response": Guide(
        DECLARATION,
        "Not covered by the Act. Neighbor acknowledgments inform the committee; unless the "
        "Declaration or the ARC guidelines require every neighbor's answer, a silent neighbor "
        "should not hold up the review deadlines.",
        "proceed (Board resolution); wait only where the Declaration or ARC guidelines say so.",
    ),
    "violation.cure_days": Guide(
        RULES,
        "Not set by the Act.",
        "14 days to cure: Rules and Regulations §2 (enforcement policy).",
    ),
    "violation.hearing_notice_days": Guide(
        RULES,
        f"Fines need notice and an opportunity to be heard first ({ACT} § 5302(a)(11)); "
        "the Act does not say how many days' notice.",
        "10 days' written notice of the hearing: enforcement policy, Rules and Regulations §3.",
    ),
    "meeting.owner_notice_days": Guide(
        BYLAWS,
        f"At least 10 and at most 60 days before an association meeting ({ACT} § 5308). "
        "Bylaws may require more notice, never less.",
        "10 days: 68 Pa.C.S. § 5308 (or Bylaws §2.4 if they require more).",
        fallback="10",
        fallback_citation=f"{ACT} § 5308 (statutory minimum)",
    ),
    "meeting.packet_notice_days": Guide(
        BOARD,
        "Not set by the Act: when board members receive the meeting packet is the board's own "
        "practice (the Bylaws or a board resolution may set it).",
        "7 days before each meeting: Board resolution 2027-05 (board packets).",
    ),
    "meeting.recordings_allowed": Guide(
        BYLAWS,
        f"Unless the Bylaws provide otherwise, the board may record meetings of the association "
        f"by audio or video if the presiding officer announces it when the meeting starts; a "
        f"recording stays available to owners for at least six months ({ACT} § 5308(e), added "
        f"by Act 115 of 2022). Board meetings are not covered.",
        "Allowed: 68 Pa.C.S. § 5308(e) (the Bylaws say nothing about recording).",
        fallback="true",
        fallback_citation=f"{ACT} § 5308(e) (unless the Bylaws provide otherwise)",
    ),
    "meeting.quorum_fallback": Guide(
        BYLAWS,
        f"If the association fails to meet a quorum at two subsequent meetings, it may use "
        f"15 Pa.C.S. § 5756(b) to meet quorum requirements, except as otherwise provided in the "
        f"Declaration or Bylaws ({ACT} § 5309(a)(2), added by Act 115 of 2022). § 5756(b): "
        f"those who attend an adjourned meeting are a quorum for electing directors, and, after "
        f"adjournments adding up to at least 15 days and a notice saying so, for the matters in "
        f"the notice.",
        "Use it: 68 Pa.C.S. § 5309(a)(2) (the Bylaws are silent on a second failed quorum).",
        fallback="true",
        fallback_citation=f"{ACT} § 5309(a)(2) (unless the Declaration or Bylaws say otherwise)",
    ),
    "records.response_days": Guide(
        BYLAWS,
        f"Records must be reasonably available to owners ({ACT} § 5316(a)). A copy of the annual "
        "financial statements is due within 30 days of an owner's written request (§ 5316(b)). "
        "This setting is the association's own response target for the rest.",
        "10 days to make records available: records policy, Board resolution 2027-03.",
    ),
    "resale.fee_cents": Guide(
        BOARD,
        f"The association prepares the certificate information ({ACT} § 5407). Check "
        "whether a statutory limit applies to the fee before setting it.",
        "Fee set by Board resolution 2027-04.",
    ),
    "resale.deadline_days": Guide(
        DECLARATION,
        f"Within 10 days of the owner's request ({ACT} § 5407). The buyer may cancel within "
        "5 days of receiving the certificate, or until conveyance, whichever comes first "
        "(§ 5407(d)).",
        "10 days: 68 Pa.C.S. § 5407.",
        fallback="10",
        fallback_citation=f"{ACT} § 5407",
    ),
    "vote.quorum_percent": Guide(
        BYLAWS,
        f"20% of the votes, present in person or by proxy, unless the Bylaws set another "
        f"quorum ({ACT} § 5309).",
        "20%: 68 Pa.C.S. § 5309 (or Bylaws §2.6 if different).",
        fallback="20",
        fallback_citation=f"{ACT} § 5309 (unless the Bylaws provide otherwise)",
    ),
    "vote.pass_percent": Guide(
        DECLARATION,
        f"Depends on the question. Amending the Declaration needs at least 67% of the votes in "
        f"the association ({ACT} § 5219); other matters follow the Declaration and Bylaws.",
        "51% of votes cast for ordinary business (Bylaws §2.7); 67% of all votes for a "
        "Declaration amendment (§ 5219).",
    ),
}

# D61: the voting window. The Act sets no voting period for ballots outside a
# meeting, so no statutory fallback: the default is a board choice.
GUIDES["vote.min_open_days"] = Guide(
    BYLAWS,
    "The Act does not set how long owners must have to vote when ballots are cast outside "
    f"a meeting; the meeting notice period ({ACT} § 5308) applies to votes taken at a "
    "meeting. The Bylaws (or the Nonprofit Corporation Law, 15 Pa.C.S., for votes by "
    "ballot) may set a period.",
    "7 days: Bylaws voting article, or Board resolution adopting electronic voting.",
)
GUIDES["vote.allow_early_close"] = Guide(
    BYLAWS,
    "Not covered by the Act. Owners rely on the deadline they were given; closing early "
    "can cut off owners who planned to vote later, so most associations do not allow it "
    "unless the Bylaws or the ballot itself says voting ends once a set number vote.",
    "Off: voting runs to the announced deadline (Bylaws voting article).",
)
GUIDES["vote.show_turnout_to_owners"] = Guide(
    BOARD,
    f"Not covered by the Act. Who voted is part of the association's records ({ACT} "
    "§ 5316) but how a home voted on a secret ballot never is. Showing the running turnout "
    "can encourage voting; some boards prefer to report it only with the result.",
    "Off: turnout is reported with the result (Board resolution on elections).",
)

GUIDES["ledger.assessments_before_fees"] = Guide(
    DECLARATION,
    "Unless the Declaration sets another order, the Act applies a payment on a past-due account "
    f"to interest first, then late fees, then collection costs, then the assessment ({ACT} "
    "§ 5315(i)), whatever the payer writes on it. The portal follows that order with this off. "
    "It charges no new late fee when the month's assessment was paid in full and an older fee "
    "took part of the money.",
    "Off (the Act's order). On only if the Declaration says payments apply to assessments first "
    "(e.g. Declaration §7.6).",
)
GUIDES["payments.credit_card_surcharge_bp"] = Guide(
    BOARD,
    "Not covered by the Act. Card-network rules allow a surcharge on credit cards only (never "
    "debit or prepaid), no more than the cost of acceptance and at most 3%, disclosed before "
    "payment, after registering with Visa and Mastercard 30 days ahead.",
    "3% (not more than the processor's credit card cost): Board resolution 2027-09.",
)

# Owner 2026-12-04 (D-B076-COSTS): the association's processing costs.
GUIDES["payments.show_processing_costs"] = Guide(
    BOARD,
    "Not covered by the Act: whether owners see what each way of paying costs the "
    "association is the board's choice. The costs are never charged to the payer; only the "
    "credit card surcharge is.",
    "Off until the board decides to show them; on to nudge owners towards bank payments.",
)
for _method, _words, _bp, _fixed, _cap in (
    ("bank", "bank account (ACH)", "0.8%", "$0.00", "$5.00"),
    ("debit", "debit card", "2.9%", "$0.30", "no limit"),
    ("credit", "credit card", "2.9%", "$0.30", "no limit"),
):
    for _part, _example in (
        ("bp", _bp),
        ("fixed_cents", _fixed),
        ("cap_cents", _cap),
    ):
        GUIDES[f"payments.cost_{_method}_{_part}"] = Guide(
            BOARD,
            "Not covered by the Act: the payment processor's published price for a "
            f"{_words} payment, from the processor's pricing page or the association's "
            "statement. Shown to payers only when the board switches it on; never charged."
            + (
                " The credit card cost also caps the credit card surcharge for each payment "
                "(card-network rules: no more than the cost of acceptance; owner 2026-12-04)."
                if _method == "credit"
                else ""
            ),
            f"{_example}: the processor's standard pricing.",
        )

GUIDES["notices.electronic_consent_required"] = Guide(
    BYLAWS,
    "Pennsylvania law generally permits notice by electronic means to an owner who has "
    f"consented to it (Uniform Planned Community Act, {ACT} Chapter 53, and the Nonprofit "
    "Corporation Law, 15 Pa.C.S.). "
    "Without consent, notices go by mail.",
    "On: owners choose email or mail at sign-up; Bylaws notice article.",
)

GUIDES["notices.one_owner_by_email_is_enough"] = Guide(
    DECLARATION,
    "Whether notice to one owner of a home counts as notice to all its owners is set by the "
    "Declaration or the Bylaws (many say notice to any co-owner is notice to all); the Act "
    f"({ACT} Chapter 53) does not say so by itself.",
    "Off: every owner gets their own notice. On only with the Declaration's notice section "
    "as the citation.",
)

GUIDES["payments.autopay_review_cents"] = Guide(
    BOARD,
    "Not covered by the Act. A safeguard of the portal, not a fee: an owner authorizes "
    "automatic payment of the assessment (monthly, or twelve months at once), and a charge "
    "above this amount waits until a board member who does not pay for that home approves "
    "it. NACHA rules (bank debits) and card-network rules expect a recurring charge to stay "
    "within what the payer authorized.",
    "$500.00: Board resolution adopting automatic payments.",
)

GUIDES["retention.former_owner_contact_days"] = Guide(
    BOARD,
    "Not covered by the Act. Only contact details are cleared: ledger, ARC, violation, vote "
    f"and audit records stay, as the association must keep its records ({ACT} § 5316).",
    "730 days (two years after leaving): Board privacy policy, resolution 2027-11.",
)

GUIDES["resale.capital_contribution_cents"] = Guide(
    DECLARATION,
    f"The Act does not require a capital contribution; an association may collect one only "
    f"if the Declaration provides for it. The resale certificate states the fees due on the "
    f"sale ({ACT} § 5407).",
    "$200.00: Declaration §8.7 (collected from each buyer at settlement to start the reserve).",
)
GUIDES["resale.capital_contribution_months"] = Guide(
    DECLARATION,
    "As for the fixed amount: only where the Declaration provides for it. Many Declarations "
    "set it as a number of months of the regular assessment.",
    "Leave empty when the Declaration sets a fixed amount (Declaration §8.7 sets $200.00).",
)
GUIDES["resale.capital_contribution_fund"] = Guide(
    DECLARATION,
    "The Declaration usually says where the contribution goes; most put it in the reserves "
    "and say it is not an advance payment of assessments.",
    'Reserve fund: Declaration §8.7 ("to initiate such reserve").',
)
GUIDES["resale.capital_contribution_exemptions"] = Guide(
    DECLARATION,
    "Exemptions come from the Declaration: commonly transfers between spouses, to the "
    "owner's own trust, and to heirs or an estate.",
    "None listed: Declaration §8.7 names no exemptions, so record only what your Declaration "
    "allows.",
)

# The resale certificate's answers (0.89.0, D192; docs/reference/pa-68-5407.txt). No
# fallback: the certificate is never issued with an answer nobody gave.
_CERT = f"The resale certificate states it ({ACT} § 5407(a)"
GUIDES["resale.cert.voting"] = Guide(
    DECLARATION,
    f"{_CERT}(13)): whether the Declaration provides for cumulative voting or class voting.",
    "Neither: Declaration Art. IV (one vote per lot).",
)
GUIDES["resale.cert.master"] = Guide(
    DECLARATION,
    f"{_CERT}(15)): whether the planned community is, is part of, or could become a master "
    "association or part of one.",
    "Is not and could not become one: Declaration Art. I.",
)
GUIDES["resale.cert.master_details"] = Guide(
    DECLARATION,
    f"{_CERT}(15)): unless the answer is no, which master association, or how the community "
    "could become one.",
    "Part of the Example Valley Master Association: Declaration §1.4.",
)
GUIDES["resale.cert.timeshare"] = Guide(
    DECLARATION,
    f"{_CERT}(16)): which units, if any, may be owned in time-share estates.",
    "No units: Declaration Art. II.",
)
GUIDES["resale.cert.timeshare_units"] = Guide(
    DECLARATION,
    f"{_CERT}(16)): only when some may be, which units.",
    "Lots 40 to 44: Declaration §2.6.",
)
GUIDES["resale.cert.timeshare_max"] = Guide(
    DECLARATION,
    f"{_CERT}(16)): the maximum number of time-share estates that may be created.",
    "20: Declaration §2.6.",
)
GUIDES["resale.cert.merger"] = Guide(
    DECLARATION,
    f"{_CERT}(17)): whether the declarant retains the special declarant right to cause a "
    "merger or consolidation of the planned community.",
    "Not retained: Declaration Art. XII.",
)
GUIDES["resale.cert.merger_details"] = Guide(
    DECLARATION,
    f"{_CERT}(17)): when retained, the information the Declaration supplies about the right "
    f"({ACT} § 5205(13)).",
    "Merger with the adjoining phase until 2030: Declaration §12.3.",
)
GUIDES["resale.cert.no_insurance"] = Guide(
    BOARD,
    f"{_CERT}(9)): a statement describing any insurance coverage provided for the benefit of "
    "unit owners. Policies come from Renewals; record this only when there truly is none.",
    "No insurance for the benefit of owners: board minutes of March 3, 2027.",
)
GUIDES["resale.cert.officer_authority"] = Guide(
    BYLAWS,
    f"Not set by the Act: the Bylaws provision under which an officer acts for the "
    f"association, printed as the issuer's authority on the certificate ({ACT} § 5407).",
    "Bylaws Article V, Section 3.",
)
GUIDES["resale.cert.management_agreement_date"] = Guide(
    BOARD,
    f"Not set by the Act: the date of the management agreement under which the community "
    f"manager issues certificates for the association ({ACT} § 5407).",
    "January 15, 2025: the management agreement approved by Board resolution 2025-01.",
)

GUIDES["disbursement.surplus_by_share_paid"] = Guide(
    DECLARATION,
    f"Unless the Declaration provides otherwise, surplus funds are paid to the owners in "
    f"proportion to their common expense liability, or credited to them to reduce future "
    f"assessments ({ACT} § 5313). Many Declarations have their own surplus section that "
    f"credits the excess to each owner who paid a share of the common expenses, in proportion "
    f"to what they paid; a surplus is what is left after the actual common expenses and the "
    f"board's reserves.",
    "On: Declaration §8.10 (surplus credited to each owner who paid a share of the common "
    "expenses, in proportion to the share paid); §8.4 and §8.14 (equal assessment per lot).",
)

GUIDES["disbursement.surplus_stays_with_home"] = Guide(
    DECLARATION,
    f"The Act does not say whether a surplus credit follows the home or the owner who paid "
    f"({ACT} § 5313 only says it is paid or credited to the owners). A Declaration that "
    f"applies the credit to the next assessments points to the home; the Bylaws or a board "
    f"resolution (and the resale certificate, {ACT} § 5407) should say which, so buyers and "
    f"sellers know at settlement.",
    "On: Declaration §8.10 (credit applied to the next monthly assessments); board resolution "
    "setting the procedure under §8.13.",
)

GUIDES["disbursement.surplus_cash_allowed"] = Guide(
    DECLARATION,
    f"The Act allows either a payment or a credit against future assessments unless the "
    f"Declaration provides otherwise ({ACT} § 5313). If the Declaration says the surplus "
    f'"shall be credited" and applied to the next assessments, a cash payment has no basis in '
    f"it: leave this off. If the board does switch it on, record the reason in the board "
    f"resolution.",
    "Off: Declaration §8.10 (credited and applied to the next monthly assessments until "
    "exhausted).",
)

GUIDES["disbursement.second_approval_cents"] = Guide(
    BOARD,
    "Not covered by the Act; an internal financial control like the invoice approval rule.",
    "Two approvals at $500 and over: Board resolution 2026-07 (spending controls).",
)

GUIDES["monitoring.disk_full_warn_days"] = Guide(
    BOARD,
    "Not covered by the Act. A full disk stops the portal and its backups; an early warning "
    f"keeps the association's records ({ACT} § 5316) safe and available.",
    "60 days: Board operations policy.",
)

GUIDES["email.daily_limit"] = Guide(
    BOARD,
    "Not covered by the Act; not a legal requirement. An operational warning: email past the "
    "provider's own daily limit may be refused or held, and notices the association sends by "
    "email could be late. Nothing is ever stopped by this setting.",
    "0 (the email provider's own daily figure): Board operations policy.",
)

GUIDES["email.monthly_limit"] = Guide(
    BOARD,
    "Not covered by the Act; not a legal requirement. An operational warning: email past the "
    "provider's own monthly limit may be refused or held. Nothing is ever stopped by this "
    "setting.",
    "0 (the email provider's own monthly figure): Board operations policy.",
)

GUIDES["monitoring.quarterly_dr_test"] = Guide(
    BOARD,
    "Not covered by the Act. Proving every quarter that the backups restore keeps the "
    f"association's records ({ACT} § 5316) recoverable if the server is lost.",
    "On: Board operations policy (a quarterly disaster recovery test).",
)

GUIDES["books.auto_close"] = Guide(
    BOARD,
    f"The Act requires financial records sufficiently detailed to enable the association to "
    f"comply with its resale certificate duty, and that they be available to owners ({ACT} "
    f"§ 5316, § 5407). It does not say how or when the books are closed; an internal control "
    f"the board sets.",
    "On: Board resolution 2027-01 (financial controls), closing each month when it balances.",
)
GUIDES["books.auto_close_year"] = Guide(
    BYLAWS,
    f"The Act does not set the fiscal year or a closing procedure; the Bylaws usually name "
    f"the fiscal year and the annual accounting. Records stay available to owners ({ACT} "
    f"§ 5316).",
    "On: Bylaws §6.4 (fiscal year), Board resolution 2027-01.",
)
GUIDES["books.close_day"] = Guide(
    BOARD,
    "Not covered by the Act; an internal timetable.",
    "3: Board resolution 2027-01 (financial controls).",
)
GUIDES["books.undeposited_days"] = Guide(
    BOARD,
    "Not covered by the Act; an internal control (money received is deposited promptly).",
    "5 days: Board resolution 2027-01 (financial controls).",
)
GUIDES["books.stale_check_days"] = Guide(
    BOARD,
    "Not covered by the Act. Pennsylvania's unclaimed property law applies to long-uncashed "
    "checks; the treasurer confirms the dormancy period with the PA Treasury.",
    "90 days: Board resolution 2027-01 (financial controls).",
)
GUIDES["books.reserve_monthly_cents"] = Guide(
    DECLARATION,
    f"The budget the board adopts includes the reserves ({ACT} § 5302(a)); many Declarations "
    f"require a reserve for replacement of common elements in an amount the board "
    f"determines, collected as part of the assessments.",
    "$500.00 a month: Declaration §8.7 (reserves as the board determines), budget 2027.",
)
GUIDES["books.auto_match"] = Guide(
    BOARD,
    "Not covered by the Act; an internal control. Only exact amounts with one possible item "
    "are matched by themselves.",
    "On: Board resolution 2027-01 (financial controls).",
)
GUIDES["books.rule_suggest_after"] = Guide(
    BOARD,
    "Not covered by the Act; a convenience for the treasurer.",
    "3: Board resolution 2027-01.",
)

GUIDES["tax.hoa_rate_bp"] = Guide(
    BOARD,
    "Federal, not the Act: IRC § 528(b) taxes a qualifying homeowners association's taxable "
    "income at 30% (32% for timeshare associations); see the Form 1120-H instructions. Have "
    "the tax preparer confirm the rate each year.",
    "30%: IRC § 528(b); Instructions for Form 1120-H.",
)
GUIDES["tax.nonqualifying_accounts"] = Guide(
    BOARD,
    "Federal, not the Act: IRC § 528(c)(1)(C) and Treas. Reg. § 1.528-6 require at least 90% "
    "of expenditures to be for acquiring, constructing, managing, maintaining and caring for "
    "association property; money moved to the reserve counts when it is spent, not when it is "
    "set aside (§ 1.528-6(a)). The preparer "
    "decides which accounts do not qualify.",
    "6400 6900: tax preparer's advice, 2027 (income taxes and penalties).",
)
GUIDES["tax.federal_form"] = Guide(
    BOARD,
    "Federal, not the Act: a homeowners association that meets the tests of IRC § 528(c) may "
    "elect each year to file Form 1120-H (the election is made by filing it); otherwise, or by "
    "choice, it files Form 1120. Have the tax preparer confirm the form each year.",
    "Form 1120-H: board decision recorded in the minutes (e.g. from fiscal year 2026).",
)
GUIDES["tax.nonresidential_lots"] = Guide(
    DECLARATION,
    "Federal, not the Act: Treas. Reg. § 1.528-4(c) counts a subdivision's lots as residential "
    "when at least 85% of them are zoned for residences. The Declaration's use restrictions "
    "say which lots may be used for homes.",
    "Blank (every lot is for a home): Declaration, use restrictions.",
)
GUIDES["tax.1099_misc_categories"] = Guide(
    BOARD,
    "Federal, not the Act: the IRS Instructions for Forms 1099-MISC and 1099-NEC say which "
    "payments go on which form (services on 1099-NEC; rents and some other payments on "
    "1099-MISC). Filed through IRIS or on paper; the preparer confirms.",
    "Blank (all services): tax preparer's advice, 2027.",
)
GUIDES["tax.1099_rent_categories"] = Guide(
    BOARD,
    "Federal, not the Act: the IRS Instructions for Forms 1099-MISC and 1099-NEC put rents in "
    "box 1 of Form 1099-MISC. The preparer confirms.",
    "Blank (no rents paid): tax preparer's advice, 2027.",
)

# --- Finance gaps (D75-D78) ------------------------------------------------------------
GUIDES["special_assessment.equal_shares"] = Guide(
    DECLARATION,
    f"Assessments are allocated among the lots as the Declaration says ({ACT} § 5314); "
    f"special assessments follow the same allocation unless the Declaration sets another "
    f"(for example, a limited common element benefiting some lots only).",
    "On: Declaration §8.4 and §8.14 (assessments equal per lot).",
)
GUIDES["special_assessment.vote_required_cents"] = Guide(
    DECLARATION,
    f"The Act lets the board levy assessments ({ACT} § 5302(a)) but leaves limits to the "
    f"Declaration and Bylaws, which often require the owners' approval of a special "
    f"assessment or capital improvement above an amount.",
    "$10,000: Declaration §8.6 (special assessments over $10,000 need owner approval).",
)
GUIDES["special_assessment.vote_percent"] = Guide(
    DECLARATION,
    f"The share of votes comes from the Declaration or Bylaws; the Act sets the quorum "
    f"fallback for meetings ({ACT} § 5309), not this threshold.",
    "67%: Declaration §8.6 (two-thirds of the votes cast).",
)
GUIDES["special_assessment.late_fees"] = Guide(
    DECLARATION,
    f"The association may charge late fees on assessments ({ACT} § 5302(a)(11)); they are "
    f"part of the lien (§ 5315). Whether they apply to special assessment installments is "
    f"for the Declaration or the board's collection policy.",
    "Off: Board collection policy, resolution 2026-09.",
)
GUIDES["payment_plan.suspend_late_fees"] = Guide(
    BOARD,
    f"Not covered by the Act; a board collection policy. The lien for the unpaid "
    f"assessments stays in place while a plan is kept ({ACT} § 5315).",
    "On: Board collection policy, resolution 2026-09.",
)
GUIDES["payment_plan.grace_days"] = Guide(
    BOARD,
    "Not covered by the Act; a board collection policy.",
    "10 days: Board collection policy, resolution 2026-09.",
)
GUIDES["payment_plan.default_days"] = Guide(
    BOARD,
    "Not covered by the Act; a board collection policy. A defaulted plan returns the "
    "account to the normal collection steps.",
    "30 days: Board collection policy, resolution 2026-09.",
)
GUIDES["reimbursement.second_approval_cents"] = Guide(
    BOARD,
    "Not covered by the Act; an internal financial control like the invoice approval rule.",
    "Two approvals at $500 and over: Board resolution 2026-07 (spending controls).",
)
GUIDES["budget.assessment_rounding_cents"] = Guide(
    BOARD,
    f"Not covered by the Act; the board adopts the budget and assessments ({ACT} § 5302(a)) "
    f"and may round the monthly amount, keeping the allocation of § 5314.",
    "Whole dollars: Board budget procedure, resolution 2026-10.",
)

# Financial controls (0.55.0).
GUIDES["assessment.max_increase_bp"] = Guide(
    DECLARATION,
    f"The Act gives the board the power to adopt budgets and levy assessments "
    f"({ACT} § 5302(a)) subject to the Declaration; it sets no cap on increases itself and "
    f"does not require the owners to ratify the budget. A cap, and the owners' vote that "
    f"lifts it, come from the Declaration or Bylaws.",
    "10%: Declaration §8.3 (an increase of more than 10% over the previous year needs a "
    "majority of the owners' votes).",
)
GUIDES["checks.two_signatures_cents"] = Guide(
    BOARD,
    "Not covered by the Act; an internal financial control the board sets by resolution "
    "and gives the bank with the signers.",
    "$2,500 and over: Board resolution 2026-07 (spending controls).",
)

GUIDES["recovery.wait_hours"] = Guide(
    BOARD,
    "Not set by the Act; a board security policy. While the request waits, the person, every "
    "email address on file, their verified text number and the board are told, and any of "
    "them can cancel it. The portal never allows less than 24 hours.",
    "24 hours: Board security policy (sign-in recovery), resolution 2026-12.",
)

GUIDES["recovery.lock_hours"] = Guide(
    BOARD,
    "Not set by the Act; a board security policy. Votes and ballots stay the owner's own "
    "(the association keeps its ballots), so a recently recovered "
    "sign-in cannot cast or change them, give a proxy, or change where notices go until the "
    "lock ends. The portal never allows less than 24 hours.",
    "24 hours: Board security policy (sign-in recovery), resolution 2026-12.",
)

GUIDES["recovery.shortened_wait_hours"] = Guide(
    BOARD,
    "Not set by the Act; a board security policy. Shortening a recovery's wait needs one "
    "board member who confirmed the person's identity and a second who approves, both with a "
    "fresh passkey or authenticator check. The remaining wait lets the alerts to every "
    "address on file arrive and be acted on. The portal never allows less than 1 hour.",
    "2 hours: Board security policy (sign-in recovery), resolution 2026-12.",
)

# D72: renewals and records retention.
GUIDES["renewals.insurance_reminder_days"] = Guide(
    BOARD,
    f"The Act requires property insurance on the common and controlled facilities and "
    f"general liability insurance to the extent reasonably available, and prompt notice to "
    f"every owner if that insurance is not maintained ({ACT} § 5312(a), (c)). The insurer "
    f"may not cancel until 30 days after mailing notice of the proposed cancellation to the "
    f"association and each owner (§ 5312(g)). It sets no reminder period.",
    "60 days: Board resolution 2027-02 (insurance renewals).",
)

GUIDES["renewals.vendor_certificate_reminder_days"] = Guide(
    BOARD,
    "Not covered by the Act; a risk-management practice. Contracts usually require vendors "
    "to carry liability (and workers' compensation) insurance naming the association as "
    "certificate holder.",
    "30 days: Board resolution 2027-02 (vendor insurance).",
)

GUIDES["renewals.contract_notice_lead_days"] = Guide(
    BOARD,
    "Not covered by the Act. A contract's own terms set the notice needed to cancel an "
    "automatic renewal; the board needs time to meet and decide before that date.",
    "30 days before the notice deadline: Board resolution 2027-02 (contract renewals).",
)

_RETENTION_GUIDES = {
    "governing": (
        DECLARATION,
        f"The Declaration, Bylaws and their amendments are the community's founding records "
        f"({ACT} § 5205, § 5219); superseded versions show what applied when. Keep forever.",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
    "policies": (
        BOARD,
        f"Rules and policies in force at a past date may matter in a dispute or a resale "
        f"certificate ({ACT} § 5407). Common practice keeps superseded versions permanently.",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
    "minutes": (
        BOARD,
        f"Minutes of members' and board meetings are corporate records kept permanently "
        f"(15 Pa.C.S. § 5508; {ACT} § 5316 makes records available to owners).",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
    "financial": (
        BOARD,
        f"Financial records must be detailed enough for resale certificates and available to "
        f"owners ({ACT} § 5316, § 5407). The Act sets no period; 7 years covers federal tax "
        f"assessment periods and audits and is common practice. Budgets and audited "
        f"statements are often kept forever: file them under Governing or set a hold.",
        "7 years after the statement or record date: Board records policy, resolution 2027-03.",
    ),
    "forms": (
        BOARD,
        "Not covered by the Act. Old blank forms have little value; submitted forms live with "
        "the request they belong to.",
        "3 years after replaced: Board records policy, resolution 2027-03.",
    ),
    "arc": (
        DECLARATION,
        "Architectural guidelines adopted under the Declaration decide past approvals; keep "
        "superseded versions permanently.",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
    "lot": (
        BOARD,
        f"Records about one home (approvals, surveys, notices) answer resale certificates "
        f"({ACT} § 5407) for as long as the home stands. Keep forever.",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
    "insurance": (
        BOARD,
        f"The Act requires the coverage ({ACT} § 5312) but no retention period. Claims under an "
        f"occurrence policy can be made years later, so common practice keeps old policies "
        f"permanently.",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
    "contracts": (
        BOARD,
        "Not covered by the Act. Pennsylvania's limitation period for a written contract claim "
        "is 4 years (42 Pa.C.S. § 5525); 7 years after the contract ends is common practice.",
        "7 years after the contract ends: Board records policy, resolution 2027-03.",
    ),
    "other": (
        BOARD,
        "Not covered by the Act. Old versions of other documents are kept unless the board "
        "sets a period.",
        "0 (forever): Board records policy, resolution 2027-03.",
    ),
}
GUIDES["records.keep_forever"] = Guide(
    BOARD,
    f"Not required or forbidden by the Act ({ACT} § 5316 has an association "
    "keep financial records and sets no date for disposal of any). Keeping records forever is "
    "allowed; the cost is storage, and old records can be asked for in a dispute. Personal "
    "data in them (for example tax ID numbers on W-9s) is the reason vendors' W-9s keep their "
    "own period.",
    "Keep everything forever: Board records policy, resolution 2027-03.",
)
for _category, (_source, _law, _example) in _RETENTION_GUIDES.items():
    GUIDES[f"records.keep_years.{_category}"] = Guide(_source, _law, _example)

for _key in ("general", "billing", "maintenance", "common_area"):
    GUIDES[f"request.sla_days.{_key}"] = Guide(
        BOARD,
        "Not covered by the Act; a service target.",
        "5 business days for questions, 3 for maintenance: Board resolution 2027-05.",
    )


GUIDES["help.welcome_days"] = Guide(
    BOARD,
    "Not covered by the Act; a service choice of the board.",
    "90 days: Board decision adopting the owner portal's help pages (D73).",
)

GUIDES["requests.household_staff_see_private"] = Guide(
    BOARD,
    "Not covered by the Act; a privacy choice of the board about its own members and staff "
    "(owner requests are private to whoever asked, D184).",
    "Yes: Board decision keeping the board side as it was; No: board members and staff who "
    "live at a home do not see its private requests (never with a board of one).",
)

# --- Finance options (D80-D85) --------------------------------------------------------

GROUP_NOTES["Interest on overdue balances"] = (
    f"Unpaid assessments, late charges, fines and interest are a lien on the lot ({ACT} § 5315), "
    f"and the association may impose charges for late payment ({ACT} § 5302(a)(11)). A past "
    "due assessment or installment bears interest at the rate the association sets, at most 15% "
    "a year (§ 5314(b)); a lower limit in the Declaration applies as well. The Act speaks of "
    "assessments, not of interest on fees or on earlier interest, so the portal charges simple "
    "interest and never compounds it."
)
GROUP_NOTES["Collections legal"] = (
    f"The association's lien for assessments arises automatically when an assessment is due "
    f"({ACT} § 5315(a)); recording the Declaration is notice of it, and no further filing is "
    f"required to perfect it. It is enforced like a mortgage foreclosure or by an action for the "
    f"debt, and costs and reasonable attorney fees are recoverable when the Declaration provides "
    f"for them (§ 5315). The lien is extinguished unless proceedings are begun within four years "
    f"after the assessments become due (§ 5315(e)). Counsel collecting the debt is subject to the "
    f"federal Fair Debt Collection Practices Act and the Pennsylvania Fair Credit Extension "
    f"Uniformity Act."
)
GROUP_NOTES["Cash-flow forecast"] = (
    "No law governs the forecast; it is a planning tool for the board. The Act requires the "
    f"board to adopt budgets and reserves as the Declaration and Bylaws say ({ACT} § 5302(a))."
)
GROUP_NOTES["Capital projects"] = (
    f"The board acts for the association in contracting for and maintaining the common elements "
    f"({ACT} § 5302(a), § 5303). Spending reserve funds on the components they were set aside for "
    f"is a board decision recorded by resolution; the Declaration or Bylaws may require an owner "
    f"vote above an amount, and a special assessment follows § 5302 and the Declaration. Owners "
    f"get notice of any capital expenditure the board approves promptly after it does, and may "
    f"reject it within 30 days, by a majority or any larger vote the Declaration specifies "
    f"(§ 5303(b))."
)
GROUP_NOTES["Insurance claims"] = (
    f"The association must carry the insurance § 5312 of the Act and the Declaration require. "
    f"A property loss is adjusted with the association and the proceeds are paid to it (or an "
    f"insurance trustee), not to a mortgagee, and held in trust for the owners and lienholders "
    f"({ACT} § 5312(e)). Damaged property the association must insure is repaired or replaced "
    f"promptly unless the community is terminated, repair would be illegal, or 80% of the "
    f"owners, including every owner whose home or limited common element will not be rebuilt, "
    f"vote not to rebuild (§ 5312(h)). The part of a loss not covered because of a deductible, "
    f"and any loss the association self-insures, is levied by the board under § 5314(c) "
    f"(§ 5312(j)). The policy sets the claim deadlines (notice, proof of loss, suit "
    f"limitation); the board should read them with the agent."
)

GUIDES["interest.annual_rate_bp"] = Guide(
    DECLARATION,
    f"The association sets the rate, at most 15% a year ({ACT} § 5314(b)); the portal takes no "
    "higher one. A lower limit in the Declaration applies as well. Interest is part of the lien "
    "(§ 5315).",
    "10% a year: Declaration §6.6 (interest on unpaid assessments).",
)
GUIDES["interest.max_annual_rate_bp"] = Guide(
    DECLARATION,
    f"The Act's ceiling is 15% a year ({ACT} § 5314(b)), which the portal always keeps to. Record "
    "a lower one here when the Declaration sets it, or when the board chooses one.",
    "15% a year: Declaration §6.6 (the highest rate permitted by law).",
)
GUIDES["interest.grace_days"] = Guide(
    DECLARATION,
    "Not set by the Act.",
    "30 days after the due date: Declaration §6.6, collection policy resolution 2027-02.",
)
GUIDES["interest.min_balance_cents"] = Guide(
    BOARD,
    "Not set by the Act; a collection policy choice to avoid charging cents of interest.",
    "$50.00: collection policy, Board resolution 2027-02.",
)
GUIDES["interest.include_fees"] = Guide(
    DECLARATION,
    "The Act lists interest and late charges separately as part of the lien (§ 5315); it does "
    "not say interest may be charged on fees or on earlier interest. Charging interest on "
    "interest compounds it: leave this off unless the Declaration clearly allows it.",
    "Off: Declaration §6.6 (interest on the unpaid assessment only).",
)
GUIDES["interest.posting_day"] = Guide(
    BOARD,
    "Not set by the Act; a bookkeeping choice.",
    "The 15th: collection policy, Board resolution 2027-02.",
)
GUIDES["interest.suspend_on_payment_plan"] = Guide(
    BOARD,
    "Not set by the Act. Payment plans are a collection policy choice; the plan agreement "
    "should say whether interest stops while the owner keeps to it.",
    "On: payment plan policy, Board resolution 2027-04.",
)
GUIDES["legal.costs_chargeable"] = Guide(
    DECLARATION,
    f"Costs and reasonable attorney fees of collecting are part of the lien and recoverable when "
    f"the Declaration provides for them ({ACT} § 5315). Without such a clause they generally stay "
    f"with the association.",
    "Yes: Declaration §6.7 (costs of collection, including reasonable attorney fees).",
)
GUIDES["cashflow.collection_rate_percent"] = Guide(
    BOARD,
    "Not covered by the Act; a planning assumption.",
    "95%: Treasurer's forecast assumption, budget workshop 2027.",
)
GUIDES["cashflow.min_operating_cents"] = Guide(
    BOARD,
    "Not covered by the Act; an internal financial control.",
    "$10,000.00: operating cash floor, Board resolution 2027-06 (financial controls).",
)
GUIDES["capital.second_approval_cents"] = Guide(
    BOARD,
    "Not covered by the Act; an internal control like the invoice approval rule. The Bylaws or "
    "Declaration may also require an owner vote above an amount.",
    "Two approvals at $5,000 and over: Board resolution 2026-07 (spending controls).",
)
GUIDES["insurance.second_approval_cents"] = Guide(
    BOARD,
    f"Not covered by the Act; the proceeds still go first to repair or restore the damaged "
    f"property, unless § 5312(h) says otherwise ({ACT} § 5312(e), (h)).",
    "Two approvals at $5,000 and over: Board resolution 2026-07 (spending controls).",
)

# D111: the confirmation window for approvals (board internal control).
GROUP_NOTES["Security"] = (
    "Not covered by the Act: how the board confirms who takes a destructive or security step "
    "is an internal control. The security level presets it; one window for every such step."
)
GUIDES["security.confirm_window_minutes"] = Guide(
    BOARD,
    "Not covered by the Act; an internal control. Between 1 and 30 minutes; the security level "
    "presets 5 (High) or 30 (Medium, Low).",
    "30 minutes: Board resolution 2026-12 (sign-in controls).",
)

GUIDES["security.owner_session_days"] = Guide(
    BOARD,
    "Not covered by the Act; a board security choice. Owners sign in about once a month to "
    "pay, so a long sign-in saves them a step; board and staff keep 12 hours.",
    "90 days: owner's choice 2026-12-21 (sign-in friction review).",
)
GUIDES["security.owner_device_days"] = Guide(
    BOARD,
    "Not covered by the Act; a board security choice. Someone with both the remembered "
    "device and the owner's mailbox could sign in; owners cannot move money or keys.",
    "365 days: owner's choice 2026-12-25 (simpler approvals).",
)
GUIDES["vendor.onboarding_link_days"] = Guide(
    BOARD,
    "Not covered by the Act; a board security choice. The link is the only way into the "
    "public vendor form, so a short life limits what a forwarded or leaked email exposes.",
    "14 days: Board vendor policy, resolution 2027-02.",
)
GUIDES["vendor.min_general_liability_cents"] = Guide(
    BOARD,
    "Not set by the Act. Check the Declaration's insurance article and the association's own "
    "policy; Pennsylvania's Home Improvement Consumer Protection Act requires registered home "
    "improvement contractors to carry liability insurance (73 P.S. § 517.1 et seq.). The "
    "association's insurance agent should confirm the amount.",
    "$1,000,000 per occurrence: Board vendor policy, resolution 2027-02.",
)
GUIDES["vendor.min_auto_liability_cents"] = Guide(
    BOARD,
    "Not set by the Act; Pennsylvania's own minimum auto insurance is far lower than what an "
    "association usually asks of vendors on its property. The insurance agent should advise.",
    "$1,000,000 combined single limit: Board vendor policy, resolution 2027-02.",
)
GUIDES["vendor.w9_retention_years"] = Guide(
    BOARD,
    f"Not set by the Act ({ACT} § 5316 only requires the association to keep its records). "
    "IRS record-keeping guidance asks payers to keep information-return records for at least "
    "3 years and employment tax records for 4; the tax preparer should confirm the period. W-9s "
    "carry tax identification numbers, so keeping them no longer than needed reduces risk. "
    "Keeping every other record forever (Document retention) does not apply to W-9s.",
    "4 years after the last 1099 year: Board records retention policy, resolution 2027-02.",
)


GROUP_NOTES["Anomaly checks"] = (
    f"The Act does not prescribe internal controls; it requires financial records detailed "
    f"enough for resale certificates and reasonably available to owners ({ACT} § 5316). These "
    f"checks are a board control: they find things to look at and decide nothing."
)
for _key in (
    "anomaly.lookback_days",
    "anomaly.duplicate_window_days",
    "anomaly.payee_change_days",
    "anomaly.new_vendor_days",
    "anomaly.history_multiple",
    "anomaly.history_min_count",
    "anomaly.large_min_cents",
    "anomaly.round_amount_cents",
    "anomaly.just_under_percent",
    "anomaly.owner_credit_cents",
    "anomaly.split_window_days",
    "anomaly.business_hours_start",
    "anomaly.business_hours_end",
    "anomaly.unusual_actor_days",
    "anomaly.reversal_cluster_count",
    "anomaly.reversal_cluster_days",
    "anomaly.check_gap_max",
    "anomaly.email_summary",
):
    GUIDES[_key] = Guide(
        BOARD,
        "Not covered by the Act; an internal control the board sets (see the group note).",
        "The default: Board resolution 2027-03 (financial controls).",
    )
GUIDES["reserves.year_end_credit"] = Guide(
    DECLARATION,
    f"The Act lets the Declaration say what happens to common expense surpluses ({ACT} "
    f"§ 5313): unless it says otherwise, a surplus is paid to the owners or credited against "
    f"their future assessments. Reserves the board decides to hold are not surplus, so the "
    f"credit only ever comes from operating money above the operating minimum.",
    "On: Declaration §8.10 (surplus credited in proportion to what each owner paid).",
)


# 0.48.0: the year-end resolutions (ledger/year_end.py).
GUIDES["finance.operating_cash_floor_cents"] = Guide(
    BOARD,
    "Not covered by the Act; how much operating cash the board keeps back from the November "
    "sweep and owner credit is the board's financial policy.",
    "Blank (next month's budgeted operating expenses): Board resolution 2027-03.",
)
GUIDES["reserves.sweep_month"] = Guide(
    BOARD,
    "Not covered by the Act; when in the year the board moves operating money to the reserve "
    "and credits owners is the board's financial policy.",
    "11 (November): the board's financial policy.",
)


# Owner, 2026-12-01: paying by check, and the go-live grace period.
GUIDES["payments.accept_checks"] = Guide(
    BOARD,
    "Not covered by the Act: how owners pay is the board's choice, as long as the Declaration's "
    "assessments can be paid. Automatic keeps checks while online payments are off, so owners "
    "always have a way to pay; a check that arrives anyway is still recorded.",
    "Automatic: Board resolution 2026-12 (payments by the portal).",
)
GROUP_NOTES["Go-live grace period"] = (
    f"The association may impose charges for late payment ({ACT} § 5302(a)(11)), and the board "
    "may decide not to charge them for a time. A grace period at go-live is a board decision "
    "recorded by resolution: it pauses late fees, interest and new notices on balances owed "
    "before the portal started (or, if the board chooses, on every balance while it runs), "
    "and waives nothing (the balance stays owed and keeps its lien "
    f"under § 5315)."
)
for _key, _example in (
    ("golive.grace_start", "2026-12-01: Board resolution 2026-12 (go-live grace period)."),
    ("golive.grace_end", "2027-02-28: Board resolution 2026-12 (go-live grace period)."),
):
    GUIDES[_key] = Guide(
        BOARD,
        "Not covered by the Act; a board decision on its collection policy. The opening balance "
        "is still owed: only late fees, interest and new collection notices on it wait until "
        "the last day. Charges posted from the first day follow the normal rules.",
        _example,
    )
GUIDES["golive.grace_all_charges"] = Guide(
    BOARD,
    "Not covered by the Act; a board decision on its collection policy (the association may "
    f"impose charges for late payment, {ACT} § 5302(a)(11), and may choose not to for a time). "
    "Every charge stays owed: only late fees, interest and overdue notices wait, and a month "
    "that falls late inside the period never gets its late fee.",
    "Yes: Board resolution 2027-03 (no late payment penalties for the first 60 days).",
)
GUIDES["golive.first_charge_on"] = Guide(
    BOARD,
    "Not covered by the Act; when the association starts collecting through the portal is a "
    "board decision recorded by resolution (it may collect assessments, "
    f"{ACT} § 5302(a)(2)). It changes no amount and waives nothing: months before it are still "
    "owed and paid as before.",
    "2027-04-01: Board resolution 2027-02 (payments through the portal from April 1).",
)
GUIDES["golive.no_opening_balances"] = Guide(
    BOARD,
    "Not covered by the Act; whether any home owes or has paid ahead anything on the hand-over "
    "day is a fact from the association's records, which the board confirms. It changes no "
    "balance.",
    "Yes: Board resolution 2027-02 (every home's account was at zero on March 31).",
)


def guide(key: str) -> Guide | None:
    return GUIDES.get(key)


# --- Board decisions (D124) ---------------------------------------------------------------
NPCL = "15 Pa.C.S."
GROUP_NOTES["Board decisions"] = (
    f"How the board acts is set by the Bylaws and the Pennsylvania Nonprofit Corporation Law "
    f"({NPCL}). At a meeting, the board acts by a majority of the directors present "
    f"and voting once a quorum is present; without a meeting, the board may act by written "
    f"consent, which the law requires of every director in office unless the Bylaws provide "
    f"otherwise "
    f"({NPCL} § 5727). The Uniform Planned Community Act ({ACT} § 5302, § 5303) gives the "
    f"executive board its powers; it has no open-meetings (Sunshine) law for private "
    f"associations, so whether owners may attend board meetings and what may be discussed "
    f"in executive session is for the Bylaws and the board's own policy."
)
# What the fallback citation adds to the section number.
CONSENT_NOTE = "unanimous unless the Bylaws provide otherwise"
# Records made before D-NO-COUNSEL-ASIDE hold the older wording, with a reminder to
# the board; a citation cut at its field's length may end inside the reminder.
_REMINDER = " check with counsel"
_CUT_OFF = "|".join(_REMINDER[:n] for n in range(len(_REMINDER), -1, -1))
# Only the reminder itself: a clause the board wrote there stays.
_OLD_CONSENT_NOTE = re.compile(rf" \({CONSENT_NOTE};(?:{_REMINDER}\)|(?:{_CUT_OFF})$)")


def plain_citation(text: str) -> str:
    """A recorded citation as people read it: without the old "check with
    counsel" reminder. The record itself is never changed."""
    return _OLD_CONSENT_NOTE.sub(f", {CONSENT_NOTE}", text or "")


GUIDES["board.action_without_meeting"] = Guide(
    BYLAWS,
    f"Unless the Bylaws provide otherwise, action without a meeting needs the written consent "
    f"of every director in office ({NPCL} § 5727). Choose majority only if the Bylaws allow "
    f"less than unanimous consent, and cite the section.",
    "unanimous: 15 Pa.C.S. § 5727; or majority: Bylaws §3.9 (action without a meeting).",
    fallback="unanimous",
    fallback_citation=f"{NPCL} § 5727, {CONSENT_NOTE}",
)
GUIDES["board.consent_days"] = Guide(
    BOARD,
    f"The law sets no period for collecting written consents ({NPCL} § 5727 asks only that "
    "they be filed with the secretary). A deadline keeps an unanswered consent from staying "
    "open: after it, the item goes to the next meeting.",
    "7 days: Board resolution on electronic written consents.",
)
GUIDES["board.open_meeting_items"] = Guide(
    BYLAWS,
    f"The Act has the executive board adopt budgets and levy assessments ({ACT} § 5302(a)) "
    "but does not say they must be decided at a meeting owners may attend. Many Bylaws and "
    "board policies reserve the annual budget and special assessments for an open board "
    "meeting.",
    "budget, special_assessment: Bylaws §4.3 (open board meetings).",
)
GUIDES["board.executive_session_topics"] = Guide(
    BYLAWS,
    "Pennsylvania's Sunshine Act covers public agencies, not private associations, and the "
    f"Act ({ACT}) does not list executive session topics. Bylaws and board policies usually "
    "allow personnel matters, a named owner's delinquency or violations, litigation and "
    "counsel's advice, and contract negotiations.",
    "personnel, collections, legal, contracts, violations: Bylaws §4.4 (executive session).",
)


# Governance calendar (D124): where each yearly topic's due date comes from.
GROUP_NOTES["Governance calendar"] = (
    "Not set by the Act: the portal puts these recurring governance topics on the board "
    "agenda ahead of their due dates, from your governing rules and the portal's own "
    "deadlines. Change how far ahead, or switch a topic off with 0. Check tax due dates "
    "with your tax preparer."
)
_GOVCAL_LAW = {
    "budget_preparation": (
        BOARD,
        f"The board prepares and adopts the budget ({ACT} § 5302(a)(2)); "
        "the Bylaws usually say when.",
    ),
    "budget_adoption": (
        BYLAWS,
        f"The board adopts the budget ({ACT} § 5302(a)(2)) and owners are "
        f"told of it and of their assessments; meeting notice {ACT} § 5308.",
    ),
    "annual_meeting": (
        BYLAWS,
        f"At least one owners' meeting a year, noticed 10 to 60 days ahead ({ACT} § 5308).",
    ),
    "board_terms": (BYLAWS, "Board terms and elections follow the Bylaws."),
    "officer_appointments": (
        BYLAWS,
        f"Officers are chosen by the board as the Bylaws say ({NPCL} § 5732).",
    ),
    "reserve_review": (
        BOARD,
        "The Act does not require a reserve study; a yearly review is good "
        "practice and the resale certificate reports reserves (§ 5407).",
    ),
    "insurance_renewals": (
        DECLARATION,
        f"The association keeps the insurance the Act and the Declaration require ({ACT} § 5312).",
    ),
    "contract_renewals": (BOARD, "Contract terms and notice deadlines come from each contract."),
    "financial_review": (
        BYLAWS,
        f"Financial records must be kept and available to owners ({ACT} "
        "§ 5316); the Bylaws may require a yearly review or audit.",
    ),
    "tax_return": (
        BOARD,
        "Form 1120-H is due the 15th day of the 4th month after the fiscal year "
        "(IRC § 6072(a)); confirm with your tax preparer.",
    ),
    "iris_access": (
        BOARD,
        "Not a law: the IRS says an IRIS access code can take 45 days, so an application made by "
        "December 1 is in time for the 1099s due January 31.",
    ),
    "tax_1099": (
        BOARD,
        "Forms 1099-NEC and 1099-MISC are due January 31 (IRC § 6071(c)). Pennsylvania's copy, "
        "filed with the Department of Revenue, is due the same day.",
    ),
    "pa_annual_report": (
        BOARD,
        f"Pennsylvania nonprofit corporations file an annual report with the "
        f"Department of State ({NPCL} § 146).",
    ),
    "conflict_of_interest": (
        BOARD,
        "A board policy, not the Act: directors acknowledge the "
        "conflict-of-interest policy each year.",
    ),
    "records_retention": (
        BOARD,
        f"Records the Act requires are kept ({ACT} § 5316); the board "
        "reviews what is past its retention period.",
    ),
    "county_sales": (
        BOARD,
        f"A board practice, not the Act: a seller has to give the buyer a resale certificate "
        f"({ACT} § 5407), so most sales reach the board that way. A look at the county's deed "
        "records once a year finds the ones that didn't.",
    ),
    "year_end_reserve": (
        BOARD,
        f"A board policy: the coming year's reserve target and operating minimum, and each "
        f"November the sweep of operating money to the reserve up to the target with the "
        f"owner credit of what is left ({ACT} § 5313 for surpluses), are board resolutions. "
        "Nothing is paid out of the reserve.",
    ),
    "investment_maturities": (
        BOARD,
        f"A board policy: the board decides what to do with reserve and operating money "
        f"invested when a CD or Treasury matures, as part of managing the association's "
        f"funds ({ACT} § 5302(a)).",
    ),
}
for _key, (_source, _law) in _GOVCAL_LAW.items():
    GUIDES[f"govcal.{_key}_days"] = Guide(
        _source, _law, "60 days ahead: Board resolution on the governance calendar."
    )


# Base operational calendar (0.94.0): the Act sets the yearly owners' meeting
# and its notice (§ 5308(a)), a budget at least yearly (§ 5314(a)), the adopted
# budget to every owner promptly with a 30-day rejection window (§ 5303(b)) and
# the annual financial statements (§ 5316(b)); the rest is the Bylaws'.
GROUP_NOTES["Operational calendar"] = (
    f"The Act requires an owners' meeting at least once each year, noticed 10 to 60 days "
    f"ahead ({ACT} § 5308(a)), a budget adopted at least annually (§ 5314(a)), each budget the "
    f"board approves delivered to every owner promptly, with owners able to reject it within "
    f"30 days (§ 5303(b)), and annual financial statements within 180 days after the fiscal "
    f"year (§ 5316(b), more than 12 units). How often the board meets, the annual meeting's "
    f"month and when owners see the proposed budget come from the Bylaws: confirm with your "
    f"governing documents."
)
GUIDES["opcal.board_meetings"] = Guide(
    BYLAWS,
    f"The Act ({ACT} Chapter 53) does not say how often the executive board meets; the "
    "Bylaws usually do.",
    "every quarter: Bylaws §3.6 (regular meetings).",
)
GUIDES["opcal.annual_meeting_month"] = Guide(
    BYLAWS,
    f"The Bylaws must require an association meeting at least once each year ({ACT} § 5308(a)); "
    "they usually name the month.",
    "4 (April): Bylaws §2.2 (annual meeting).",
)
GUIDES["opcal.budget_meeting_days"] = Guide(
    BYLAWS,
    f"A budget is adopted at least annually ({ACT} § 5314(a), § 5302(a)(2)); the Act sets no "
    "date, so the Bylaws or the board choose how far ahead of the fiscal year.",
    "30 days: Bylaws §5.1 (annual budget).",
)
GUIDES["opcal.proposed_budget_days"] = Guide(
    BYLAWS,
    f"The Act requires the adopted budget to go to owners ({ACT} § 5303(b)) but not the "
    "proposed one; many Bylaws or board policies send the proposal ahead of the meeting.",
    "30 days: Bylaws §5.1 (proposed budget to owners).",
)
GUIDES["opcal.adopted_budget_days"] = Guide(
    BOARD,
    f"The board delivers each budget it approves to all owners promptly after approval; "
    f"owners may reject it within 30 days by a majority, or a larger vote the Declaration "
    f"sets ({ACT} § 5303(b)).",
    "10 days: Board resolution 2027-01 (budget delivery).",
)
GUIDES["opcal.meeting_week"] = Guide(
    BOARD, "Not set by the Act: the board's own choice of meeting day.", "2 (second): Board choice."
)
GUIDES["opcal.meeting_weekday"] = Guide(
    BOARD, "Not set by the Act: the board's own choice of meeting day.", "tue: Board choice."
)
GUIDES["opcal.meeting_time"] = Guide(
    BOARD, "Not set by the Act: the board's own choice of meeting time.", "19:00: Board choice."
)


GROUP_NOTES["Vendor reviews"] = (
    "Not regulated by the Act: residents' reviews of businesses they hired for their own homes "
    "are the board's own community service, checked by the board before they show. This is an "
    "internal limit on how many a person may write in a day."
)
GUIDES["vendor_reviews.per_day"] = Guide(
    BOARD,
    "The Act says nothing about it; an internal limit that keeps the board's moderation queue "
    "manageable.",
    "3 new reviews a person a day: board decision recorded in the minutes.",
)
GUIDES["vendor_reviews.photo_max_side"] = Guide(
    BOARD,
    "The Act says nothing about it; this keeps stored review photos from filling the disk.",
    "1600 pixels on the longest side: board decision recorded in the minutes.",
)
GUIDES["vendor_reviews.photo_quality"] = Guide(
    BOARD,
    "The Act says nothing about it; a storage and sharpness choice.",
    "Quality 80: board decision recorded in the minutes.",
)

GROUP_NOTES["Community guide"] = (
    "Not regulated by the Act: local facts the board keeps for owners (trash, utilities, who to "
    "call). Rules stay in the governing documents; the guide never changes them."
)
GUIDES["guide.state_pack"] = Guide(
    BOARD,
    "The Act says nothing about it; which ready-made local topics the guide offers.",
    "Pennsylvania: board decision recorded in the minutes.",
)
GROUP_NOTES["Inspections"] = (
    "Not regulated by the Act: the Declaration (here § 4.2 and Exhibit C) says how often the "
    "stormwater facilities are inspected, including after heavy rain. Where the "
    "portal measures rain is a working choice, not a governing rule."
)
GUIDES["weather.location"] = Guide(
    BOARD,
    "The Act says nothing about it; the Declaration's after-storm inspections are what it serves.",
    "The stormwater basin's latitude and longitude, from a map.",
)

GROUP_NOTES["Help assistant"] = (
    "Not regulated by the Act: an optional help service that answers from the Help guides and "
    "the adopted governing documents. Its answers are not legal advice or a board decision. "
    "These are internal limits on how many questions a person may ask and how long the "
    "nameless questions are kept."
)
GUIDES["assistant.per_day"] = Guide(
    BOARD,
    "The Act says nothing about it; an internal limit that keeps the AI bill small.",
    "10 questions a person a day: board decision recorded in the minutes.",
)
GUIDES["assistant.per_month"] = Guide(
    BOARD,
    "The Act says nothing about it; an internal limit that keeps the AI bill small.",
    "60 questions a person a month: board decision recorded in the minutes.",
)
GUIDES["assistant.keep_days"] = Guide(
    BOARD,
    "The Act says nothing about it; a privacy choice. Questions are kept without who asked.",
    "30 days: board decision recorded in the minutes.",
)
GUIDES["assistant.thinking"] = Guide(
    BOARD,
    "The Act says nothing about it; a speed choice for the help assistant.",
    "As little as possible (quickest): board decision recorded in the minutes.",
)
GUIDES["ai.check_minutes"] = Guide(
    BOARD,
    "The Act says nothing about it; how often the portal checks that the AI service answers.",
    "Every 15 minutes: board decision recorded in the minutes.",
)
GUIDES["ai.check_hours"] = Guide(
    BOARD,
    "The Act says nothing about it; when the AI service is checked.",
    "Around the clock: board decision recorded in the minutes.",
)
GUIDES["ai.recheck_minutes"] = Guide(
    BOARD,
    "The Act says nothing about it; how soon Acorn comes back after the AI service fails.",
    "Every 2 minutes until it answers: board decision recorded in the minutes.",
)
GUIDES["ai.hide_minutes"] = Guide(
    BOARD,
    "The Act says nothing about it; the longest Acorn answers only from the portal after "
    "a failure.",
    "15 minutes: board decision recorded in the minutes.",
)
GUIDES["assistant.helper"] = Guide(
    BOARD,
    "The Act says nothing about it; a look-and-feel choice for the help assistant.",
    "Acorn: board decision recorded in the minutes.",
)
GUIDES["assistant.weather"] = Guide(
    BOARD,
    "The Act says nothing about it; a look-and-feel choice for the help assistant.",
    "On: board decision recorded in the minutes.",
)
GUIDES["inspection.owner_cost_source"] = Guide(
    "Declaration (68 Pa.C.S. § 5307(a))",
    "An owner is liable for damage to the common elements they cause, as the declaration and "
    "§ 5307 say; the notice names the section you enter.",
    "Declaration § 3.3, or leave it blank to name no section.",
)
GUIDES["weather.read_minutes"] = Guide(
    BOARD,
    "The Act says nothing about it; how often the weather is read for the portal.",
    "Every 15 minutes: board decision recorded in the minutes.",
)
GUIDES["weather.dashboard"] = Guide(
    BOARD,
    "The Act says nothing about it; a look-and-feel choice for the dashboard.",
    "On: board decision recorded in the minutes.",
)
GUIDES["ai.monthly_limit_cents"] = Guide(
    BOARD,
    "The Act says nothing about it; a spending limit the board sets for every AI feature.",
    "$5.00 a month: board decision recorded in the minutes.",
)

# The collection policy (0.55.0, ledger/collection_policy.py).
GROUP_NOTES["Collection policy"] = (
    f"Unpaid assessments, late charges and fees are a lien on the home from the day they are due "
    f"({ACT} § 5315(a)); the lien is extinguished unless proceedings begin within four years "
    f"(§ 5315(e)). The Act sets no collection timeline: the board adopts a collection policy and "
    f"should apply it the same way to every owner. Collection costs and attorney fees are charged "
    f"only where the Declaration provides for them (§ 5315). Counsel or an agent collecting for "
    f"the association follows the federal Fair Debt Collection Practices Act, and the "
    f"Pennsylvania Fair Credit Extension Uniformity Act also reaches a creditor's own collection "
    f"conduct."
)
for _key, _example in (
    ("collections.reminder_days", "15 days: collection policy, Board resolution 2027-02."),
    ("collections.first_notice_days", "30 days: collection policy, Board resolution 2027-02."),
    ("collections.second_notice_days", "60 days: collection policy, Board resolution 2027-02."),
    (
        "collections.final_notice_days",
        "90 days (notice of intent to lien): collection policy, Board resolution 2027-02.",
    ),
    ("collections.refer_days", "120 days: collection policy, Board resolution 2027-02."),
    (
        "collections.min_balance_cents",
        "$100.00: no notices below this, collection policy, Board resolution 2027-02.",
    ),
):
    GUIDES[_key] = Guide(
        BOARD,
        f"The Act sets no collection timeline; the lien arises under {ACT} § 5315. Apply the "
        "board's adopted policy to every owner alike.",
        _example,
    )
GUIDES["collections.returned_check_fee_cents"] = Guide(
    DECLARATION,
    f"The association may impose charges for late payment and other charges the Declaration "
    f"provides ({ACT} § 5302(a)(11)), and such charges form part of its lien (§ 5315). "
    "Pennsylvania also limits service charges on dishonored checks.",
    "$35.00 per returned check: Declaration §6.5 and the collection policy, Board resolution "
    "2027-02.",
)


# --- 0.55.0: paper statements, the roll-out and the test box -------------------------------

GUIDES["statements.paper_frequency"] = Guide(
    BOARD,
    f"The Act does not require periodic statements; it requires the association to keep "
    f"financial records ({ACT} § 5316) and to give a statement of unpaid assessments on "
    f"request. A paper statement keeps owners without the portal informed the same way.",
    "Quarterly: Board resolution on owner statements, 2027-02.",
)
GUIDES["texts.dues_reminder_days"] = Guide(
    BOARD,
    "Not covered by the Act. A courtesy to those who asked for it, never a notice of a "
    "balance owed; official notices still go by email or mail.",
    "3 days before the due day; 0 sends none.",
)
GUIDES["statements.paper_every_home"] = Guide(
    BOARD,
    "Not covered by the Act. A board choice of postage against completeness.",
    "No (only homes with a balance owed): owner decision, December 2026.",
)
# D-PAPERFEE (owner 2026-12-17): the paper statement fee.
GUIDES["notices.paper_fee_cents"] = Guide(
    BOARD,
    f"The Act lets the association impose charges ({ACT} § 5302(a)(10)-(12)) and use its "
    "general powers (§ 5302(a)(16)), subject to the Declaration, which neither limits nor "
    "mentions a charge for paper copies; such fees are subordinate to a first mortgage "
    "(Declaration § 8.5). Charged only on statements owners ask to get by mail every month "
    "(the Act requires none, § 5316 only on request); required notices (§ 5303(b), § 5308, "
    "Declaration § 8.8, § 8.9) never carry it. List it on resale certificates as another "
    "fee (§ 5407(a)(3)).",
    "$2.00: Board resolution 2027-02 adopting the paper statement fee.",
)
GUIDES["payments.check_fee_cents"] = Guide(
    BOARD,
    f"The Act lets the association impose charges for services it provides ({ACT} "
    "§ 5302(a)(12)) and use its general powers (§ 5302(a)(16)), subject to the Declaration. "
    "An optional convenience fee for paying by check is a board choice, charged only while "
    "checks are accepted and told to owners wherever paying by check is explained; such fees "
    "are subordinate to a first mortgage (Declaration § 8.5). List it on resale certificates "
    "as another fee (§ 5407(a)(3)).",
    "$2.00: Board resolution 2027-02 adopting the check payment fee.",
)
GUIDES["notices.paper_fee_from"] = Guide(
    BOARD,
    "Not covered by the Act. Giving owners notice before a new fee starts is good practice: "
    "statements mailed before this day print when the fee starts.",
    "March 1, 2027: Board resolution 2027-02.",
)
GUIDES["invitations.daily_cap"] = Guide(
    BOARD,
    "Not covered by the Act. A safeguard of the portal's email sending reputation.",
    "40 a day: Board roll-out plan, November 2026.",
)
GUIDES["invitations.reminder_days"] = Guide(
    BOARD,
    "Not covered by the Act.",
    "7 days: Board roll-out plan, November 2026.",
)
GUIDES["invitations.board_nudge_days"] = Guide(
    BOARD,
    "Not covered by the Act.",
    "14 days: Board roll-out plan, November 2026.",
)
GUIDES["invitations.letter_days"] = Guide(
    BOARD,
    "Not covered by the Act. A letter goes to the mailing address on the owner's record, the "
    "address official notices use.",
    "30 days: Board roll-out plan, November 2026.",
)
GUIDES["statements.pay_code_days"] = Guide(
    BOARD,
    "Not covered by the Act. The code only pays the home's amount due; it shows no names or "
    "history.",
    "60 days: owner's choice, December 2026 (two monthly statements).",
)
GUIDES["releases.require_test_soak_hours"] = Guide(
    BOARD,
    "Not covered by the Act. How long an update runs on the test box before production.",
    "24 hours: Board policy on portal updates.",
)


# D155: the cost of mailing collection notices charged to the owner.
GUIDES["collections.mailing_costs_chargeable"] = Guide(
    DECLARATION,
    f"The association may impose charges for late payment and the costs of collection only as "
    f"the Declaration provides ({ACT} § 5302(a)(10)-(12)); such charges form part of its lien "
    f"(§ 5315). Charge the notices' mailing cost only if the Declaration or the board's "
    "collection policy under it allows it, and apply it to every owner alike.",
    "Yes: Declaration §6.5 (costs of collection) and the collection policy, Board resolution "
    "2027-02.",
)
# The print-and-mail service's price list (D155): not a governing rule
# but the vendor's published price; the citation is where it came from.
GROUP_NOTES["Print and mail service"] = (
    "What the print-and-mail service (PostGrid) charges per piece, used to estimate a "
    "mailing's cost, enter it as the service's invoice and, where the collection policy "
    "allows, charge a notice's mailing cost to the owner. The defaults are PostGrid's "
    "published prices on 2026-11-30; record the prices on your PostGrid plan, citing the "
    "price list or your agreement, and compare with PostGrid's monthly bill."
)


# The print-and-mail service's prices and choice (D155): the vendor's terms, not law.
_PRICE = "Not covered by the Act: {what}, from the service's published price list or the "
for _key, _what, _example in (
    (
        "print_mail.letter_cents",
        "the price of one letter",
        "$1.25: PostGrid price list, 2026-11-30.",
    ),
    ("print_mail.extra_page_cents", "the price of each extra page", "$0.10: PostGrid price list."),
    ("print_mail.certified_cents", "the certified mail fee", "$5.50: PostGrid price list."),
    (
        "print_mail.certified_receipt_cents",
        "the return receipt fee",
        "$3.75: PostGrid price list.",
    ),
    (
        "print_mail.docupost_low_balance_cents",
        "the balance below which the board is told to top up DocuPost",
        "$25.00: Board decision on the print-and-mail service.",
    ),
):
    GUIDES[_key] = Guide(BOARD, _PRICE.format(what=_what) + "association's agreement.", _example)
GUIDES["print_mail.provider"] = Guide(
    BOARD,
    "Not covered by the Act. Which print-and-mail service sends the association's letters; the "
    "official notice rules (who gets paper, certified mail) are the same whichever is used.",
    "PostGrid: Board decision comparing the services, December 2026.",
)

# D158 (owner, 2026-12-01): board offices' duties, as the Bylaws record them.
GROUP_NOTES["Board offices"] = (
    "The Act leaves officers and their duties to the Bylaws (68 Pa.C.S. § 5303 for the board's "
    "powers). Record each office's duties as the Bylaws word them, with the article. They are "
    "shown on Who can do what for information only. Every board member has the same powers "
    "in the portal unless the board narrows an action to certain offices on Board permissions "
    "(a second board member agrees to each change)."
)
for _office in ("president", "vice_president", "treasurer", "secretary"):
    GUIDES[f"office.{_office}_duties"] = Guide(
        BYLAWS,
        "Not set by the Act: officers and their duties come from the Bylaws (the officers "
        "article). Shown for information; it changes no one's powers in the portal.",
        "No default: copy the Bylaws' words, citing the article.",
    )

GUIDES["board.permission_fallback_days"] = Guide(
    BOARD,
    "Not covered by the Act: the board organizes its own work (68 Pa.C.S. § 5303). When an "
    "action is narrowed to certain offices, this is how long an item may wait for them before "
    "any board member may act, so the association's business never stalls.",
    "3 days: Board resolution adopting the board permissions.",
)

# D157 (owner, 2026-12-01): the welcome letter after a sale.
GUIDES["welcome.after_sale"] = Guide(
    BOARD,
    "Not covered by the Act. A courtesy to a new owner; the resale certificate (§ 5407) is "
    "the seller's statutory duty, not this letter.",
    "On: no resolution is needed. The board turns it off if it doesn't want new owners emailed.",
)

# G-02 (owner 2026-12-12): the share needed to pass, per type of vote. Defaults follow
# the Oak Creek Declaration and draft Bylaws; the Act's own floors are named here.
GROUP_NOTES["Voting thresholds"] = (
    "The share of votes each type of owner vote needs to pass, and whether it counts the "
    "ballots cast or all homes that can vote. The Declaration and Bylaws set most of these; "
    "where the Act sets a floor, a lower value is refused by the documents, not the portal."
)
_VOTE_GUIDES = {
    "declaration_amendment": (
        DECLARATION,
        f"{ACT} § 5219(a): at least 67% of the votes in the association, unless the "
        "Declaration requires more.",
        "75% of all homes: Declaration (amendment article).",
    ),
    "bylaws_amendment": (
        BYLAWS,
        f"{ACT} § 5306(a)(6): homes with at least 51% of the votes in the association, or the "
        "larger share the Bylaws set, amend the Bylaws; an amendment vote is taken at "
        "an owners' meeting noticed at least 14 days ahead.",
        "51% of all homes: Bylaws (amendment article).",
    ),
    "capital_improvement": (
        DECLARATION,
        "Not set by the Act: the Declaration says what owner approval a capital improvement "
        "or special assessment for one needs.",
        "67% of all homes: Declaration (assessments article).",
    ),
    "termination": (
        DECLARATION,
        f"{ACT} § 5220: at least 80% of the votes in the association, unless the Declaration "
        "requires more.",
        f"80% of all homes: {ACT} § 5220 (the Act's floor is above a 3/4 Declaration figure).",
    ),
    "director_removal": (
        BYLAWS,
        f"{ACT} § 5303(f): owners may remove a board member, with or without cause, by a "
        "two-thirds vote of all persons present and entitled to vote at an owners' meeting with "
        "a quorum, whatever the Declaration or Bylaws say.",
        f"67% of ballots cast: {ACT} § 5303(f).",
    ),
    "budget_rejection": (
        DECLARATION,
        f"{ACT} § 5303(b): owners may reject an adopted budget within 30 days, by a majority or "
        "any larger vote the Declaration specifies.",
        "51% of all homes: Declaration (budget article).",
    ),
}
for _vt, (_source, _law, _example) in _VOTE_GUIDES.items():
    GUIDES[f"vote.{_vt}_percent"] = Guide(_source, _law, _example)
    GUIDES[f"vote.{_vt}_basis"] = Guide(
        _source,
        _law,
        "All homes that can vote, unless the document counts only the ballots cast.",
    )

GUIDES["opcal.accounting_days"] = Guide(
    DECLARATION,
    f"Not set by the Act ({ACT} § 5316 covers annual financial statements). The Oak Creek "
    "Declaration asks for an itemized accounting before the fiscal year ends; the portal "
    "builds it from 9 months of actual figures and 3 budgeted months.",
    "55 days before the fiscal year ends: Declaration § 8.8.",
)
GUIDES["board.general_powers"] = Guide(
    BYLAWS,
    f"{ACT} § 5303(a): the board acts for the association except where the Act or the "
    "documents reserve a matter to the owners. The clause named here is shown as the source "
    "of every Board's call setting.",
    "Bylaws § 3.2 (powers of the board).",
)
