"""Federal law, and Pennsylvania statutes outside the Uniform Planned
Community Act, that bear on the community setup wizard's decisions (D51).

The Act itself is summarised per rule and per group in community/pa_law.py;
this module adds what sits around it: the federal statutes and regulations,
industry rules and other PA statutes the board should know about when it
makes a set-up choice. Entries are data keyed by wizard step
(``community.setup.STEPS``), shown in each step's "What the law says" panel.

Summaries for orientation only, not legal advice. Each names its source;
where a section number was not certain it describes the provision instead.
Counsel should confirm the current text and how it applies to the
Declaration before relying on it.
"""

from __future__ import annotations

from dataclasses import dataclass

FOOTER = "General information, not legal advice."


@dataclass(frozen=True)
class LawNote:
    citation: str  # where it comes from
    title: str  # the law's short name
    summary: str  # what it says, in plain words
    meaning: str  # what it means for the choice on this page
    caveat: str = ""  # who confirms it, where that is a real step (the tax preparer)


FHA = "42 U.S.C. § 3604(f)(3)"

STEP_LAW: dict[str, list[LawNote]] = {
    "collections": [
        LawNote(
            "68 Pa.C.S. § 5315",
            "Uniform Planned Community Act: the lien and its four-year limit",
            "Unpaid assessments, late charges and fees are a lien on the home from the day they "
            "are due; it ends unless proceedings begin within four years.",
            "Set the days of each step so an account reaches counsel well inside four years, "
            "and record the board's resolution as the citation.",
        ),
        LawNote(
            "15 U.S.C. § 1692 et seq.; 73 P.S. § 2270.1 et seq.",
            "Fair Debt Collection Practices Act; Fair Credit Extension Uniformity Act",
            "Govern what a collector may say and charge and when it may contact the owner; the "
            "Pennsylvania act also covers a creditor's own collection letters.",
            "Write to the owners on the deed only, state the amount past due, charge nothing the "
            "Declaration does not allow, and apply the same timeline to every home.",
        ),
        LawNote(
            "50 U.S.C. § 3901 et seq.",
            "Servicemembers Civil Relief Act",
            "Gives servicemembers protections before a default judgment and against some "
            "enforcement steps.",
            "Before taking a delinquent account to court, check whether the owner is on active "
            "duty.",
        ),
    ],
    "charge": [
        LawNote(
            "68 Pa.C.S. § 5302(a), § 5314",
            "Uniform Planned Community Act: assessments",
            "The board adopts the budget and levies assessments, divided among homes as the "
            "Declaration says.",
            "The amount and due day you record here should match the adopted budget and the "
            "Declaration's allocation; cite the resolution or section.",
        ),
    ],
    "late_fees": [
        LawNote(
            "68 Pa.C.S. § 5302(a)(11), § 5315",
            "Uniform Planned Community Act: late charges and the lien",
            "The association may charge for late payment, and unpaid assessments, late charges "
            "and fines are a lien on the home.",
            "Set a late fee only as the Declaration or a board collection policy allows, and "
            "record that citation.",
        ),
    ],
    "surplus": [
        LawNote(
            "68 Pa.C.S. § 5313",
            "Uniform Planned Community Act: surplus funds",
            "Says what happens to money left over at the end of the year unless the Declaration "
            "provides otherwise: paid to owners or credited against their future assessments.",
            "Follow the Declaration's surplus section; if it says the surplus is credited, leave "
            "check payments off and record the section as the citation.",
        ),
        LawNote(
            "68 Pa.C.S. § 5407",
            "Uniform Planned Community Act: resale certificates",
            "A seller gives the buyer a certificate of the association's finances and the "
            "home's account.",
            "Whether a surplus credit stays with the home or follows the seller affects what "
            "the certificate shows; the board's choice should be in a resolution or the Bylaws.",
        ),
        LawNote(
            "Pennsylvania unclaimed property law",
            "Uncashed checks",
            "Refund checks that stay uncashed may have to be reported to the state after a "
            "dormancy period.",
            "The treasurer should confirm the dormancy period and keep a list of uncashed checks.",
        ),
    ],
    "books": [
        LawNote(
            "26 U.S.C. § 528; IRS Form 1120-H",
            "Homeowners associations' federal income tax",
            "An association that meets the tests (at least 60% of gross income from members' "
            "assessments and fees, at least 90% of spending on the association's property) may "
            "file Form 1120-H; other income such as bank interest is taxed after a $100 "
            "deduction. Otherwise Form 1120 applies.",
            "The year-end tax worksheet separates exempt-function income from other income for "
            "the preparer, who confirms the form.",
        ),
        LawNote(
            "68 Pa.C.S. § 5316, § 5407",
            "Uniform Planned Community Act: records and resale certificates",
            "The association keeps financial records detailed enough for resale certificates "
            "and makes them available to owners.",
            "Closed months and year-end packages keep the books as they were; corrections are "
            "posted in the open month with a reference.",
        ),
        LawNote(
            "IRC § 6041, § 6071(c); IRS Instructions for Forms 1099-MISC and 1099-NEC; IRIS",
            "1099s for vendors",
            "Payments to some vendors over the year must be reported on Form 1099-NEC or "
            "1099-MISC by January 31, to the vendor and to the IRS (the Information Returns "
            "Intake System, IRIS, takes a CSV upload). For Pennsylvania income of "
            "individuals, partnerships and single-member LLCs, Pennsylvania wants its own copy by "
            "the same day, filed with the Department of Revenue (myPATH, or "
            "by mail for a payer that doesn't have to file electronically). A payer must "
            "also withhold Pennsylvania income tax from an individual, or a single-member LLC "
            "owned by one, who lives outside Pennsylvania and is paid for work in Pennsylvania; "
            "it is optional below $5,000 a year (Personal Income Tax Bulletin 2023-01).",
            "The Tax worksheet gives the totals, an IRIS upload file and recipient copies "
            "without taxpayer numbers (the portal keeps none: add them in IRIS from the W-9). "
            "The year close stops for vendors over the threshold without a W-9.",
        ),
        LawNote(
            "15 Pa.C.S. § 146",
            "Pennsylvania annual report for corporations",
            "Nonprofit corporations file an annual report with the PA Department of State.",
            "It is put on Recurring deadlines with a reminder; confirm the due date and any "
            "other state filing with your preparer.",
        ),
    ],
    # Finance gaps (D75-D78): special assessments, payment plans,
    # reimbursements and budget preparation.
    "money_extra": [
        LawNote(
            "68 Pa.C.S. § 5302(a), § 5314, § 5315",
            "Uniform Planned Community Act: assessments, allocation and the lien",
            "The board levies assessments, special ones included, allocated as the "
            "Declaration says; unpaid assessments and late charges are a lien on the home.",
            "Levy a special assessment only under a board resolution and, where the "
            "Declaration requires, after the owners' vote; record both on the levy.",
        ),
        LawNote(
            "15 U.S.C. § 1692 et seq.",
            "Fair Debt Collection Practices Act",
            "Applies to third parties collecting for the association, not to the association "
            "collecting its own assessments.",
            "If counsel or an agent arranges payment plans, their letters must follow the Act.",
        ),
        LawNote(
            "Internal Revenue Code, accountable plans (26 U.S.C. § 62(c))",
            "Expense reimbursements",
            "Repaying an expense someone paid for the association, against a receipt, is not "
            "pay or income to them.",
            "Keep the receipt with every claim; reimbursements are left off the 1099 worksheet.",
        ),
    ],
    "payments": [
        LawNote(
            "12 C.F.R. § 1005.10(b)",
            "Electronic Fund Transfer Act and Regulation E",
            "Preauthorized electronic transfers from a consumer's account need the consumer's "
            "written authorization, and the consumer gets a copy.",
            "Automatic payments are authorized on Stripe's page, which collects the bank "
            "authorization; turning autopay on does not change that.",
        ),
        LawNote(
            "Nacha Operating Rules (industry rules, not law)",
            "Bank debits (ACH)",
            "Set how bank debits are authorized, retried and returned.",
            "A returned or revoked bank debit pauses automatic payments rather than retrying.",
        ),
        LawNote(
            "Card network surcharge rules (industry rules, not law)",
            "Credit card surcharge",
            "Surcharges are allowed on credit cards only, capped, and disclosed before payment; "
            "Pennsylvania does not prohibit surcharging.",
            "Keep the surcharge at or under 3% and credit cards only; your processor "
            "should confirm.",
        ),
    ],
    "notices": [
        LawNote(
            "15 U.S.C. § 7001(c)",
            "E-SIGN Act: consumer consent to electronic records",
            "Before records a law requires in writing go electronically, the person must get a "
            "disclosure, consent in a way that shows they can open them, and may withdraw "
            "consent and ask for paper.",
            "That is why official notices go by email only to owners who agreed; keep asking "
            "for consent.",
        ),
        LawNote(
            "73 P.S. § 2260.101 et seq.",
            "Pennsylvania Uniform Electronic Transactions Act",
            "Gives electronic records and signatures legal effect when the parties agreed to "
            "deal electronically.",
            "Supports email notices to owners who agreed to them.",
        ),
        LawNote(
            "Uniform Planned Community Act and Nonprofit Corporation Law notice provisions",
            "Notices to owners",
            "Set which notices owners must get and how; they generally allow electronic notice "
            "to an owner who has agreed to it.",
            "Owners who have not agreed get paper notices.",
        ),
        LawNote(
            "47 U.S.C. § 227",
            "Telephone Consumer Protection Act",
            "Automated texts need the recipient's prior express consent, and a STOP reply must "
            "be honored.",
            "Text alerts are opt-in with a texted code, and STOP turns them off.",
        ),
    ],
    "arc": [
        LawNote(
            FHA,
            "Fair Housing Act: reasonable modifications and accommodations",
            "People with disabilities may make reasonable modifications and must get reasonable "
            "accommodations in rules, e.g. a ramp, an assistance animal or a parking space.",
            "Review deadlines and required submittals must leave room to grant such requests.",
        ),
        LawNote(
            "Pub. L. 109-243",
            "Freedom to Display the American Flag Act of 2005",
            "An association may not stop an owner displaying the U.S. flag on their own "
            "property, subject to reasonable time, place and manner rules.",
            "Do not require approval to fly the flag beyond reasonable rules.",
        ),
        LawNote(
            "47 C.F.R. § 1.4000",
            "FCC Over-the-Air Reception Devices rule",
            "Limits restrictions on small satellite dishes and antennas on property the owner "
            "controls.",
            "Do not make dish or antenna installs wait for approval in ways the rule forbids.",
        ),
    ],
    "violations": [
        LawNote(
            "68 Pa.C.S. § 5302(a)(11)",
            "Uniform Planned Community Act: notice and hearing",
            "The association may levy reasonable fines only after notice and an opportunity to "
            "be heard.",
            "The cure period and hearing notice you set here are that notice.",
        ),
        LawNote(
            FHA,
            "Fair Housing Act: accommodation requests",
            "A violation tied to a disability may call for a reasonable accommodation instead "
            "of a fine.",
            "Treat a request for an accommodation as such before pressing the violation.",
        ),
    ],
    "common_areas": [
        LawNote(
            FHA,
            "Fair Housing Act",
            "Residents must have equal access to common facilities, with reasonable "
            "accommodations for disabilities.",
            "Booking rules must apply equally and allow accommodations.",
        ),
        LawNote(
            "Americans with Disabilities Act",
            "ADA and private facilities",
            "The ADA generally does not cover private community facilities that are not open "
            "to the public.",
            "Renting areas to outsiders may change that.",
        ),
    ],
    "governance": [
        LawNote(
            "Uniform Planned Community Act and Nonprofit Corporation Law",
            "Meetings, quorum and voting",
            "Set notice of meetings, quorum and voting unless the Bylaws say otherwise (see "
            "the Pennsylvania notes above for the Act's numbers).",
            "Record the Bylaws' own numbers with their citation where they differ.",
        ),
    ],
    # Finance options (D80-D85).
    "finance_options": [
        LawNote(
            "68 Pa.C.S. § 5315",
            "Uniform Planned Community Act: the association's lien",
            "Assessments, late charges, fines and interest are a lien on the home from the day "
            "they are due; no filing is needed. Costs and reasonable attorney fees are part of "
            "it when the Declaration says so. Proceedings must start within four years.",
            "Charge interest and collection costs only as the Declaration allows, and record "
            "what counsel filed (a statement of lien, a judgment) and when it was released.",
        ),
        LawNote(
            "41 P.S. § 101 et seq.",
            "Pennsylvania Loan Interest and Protection Law (usury)",
            "Sets a 6% legal rate and limits interest on loans. Interest on unpaid assessments has "
            "its own limit: at most 15% a year (68 Pa.C.S. § 5314(b)).",
            "Stay at or below 15% a year, and any lower limit in the Declaration; never compound.",
        ),
        LawNote(
            "15 U.S.C. § 1692 et seq.; 73 P.S. § 2270.1 et seq.",
            "Fair Debt Collection Practices Act; Fair Credit Extension Uniformity Act",
            "Govern how a collection attorney or agency contacts an owner and what it may say "
            "and charge; the Pennsylvania act also covers creditors' own collection conduct.",
            "Letters from counsel follow these acts; the portal only records that they were sent.",
        ),
        LawNote(
            "50 U.S.C. § 3901 et seq.",
            "Servicemembers Civil Relief Act",
            "Protects servicemembers on active duty before a default judgment and caps interest "
            "on their pre-service debts at 6% while they serve.",
            "Check active duty before suing or charging interest above 6% to a servicemember.",
        ),
        LawNote(
            "40 P.S. § 1171.5; 42 Pa.C.S. § 8371",
            "Pennsylvania Unfair Insurance Practices Act; insurer bad faith",
            "Insurers must handle claims promptly and fairly; a court may award more where an "
            "insurer acts in bad faith on a claim.",
            "Keep the claim's dates, letters and the adjuster's answers on the claim; they "
            "matter if a claim is delayed or denied.",
        ),
    ],
    "privacy": [
        LawNote(
            "73 P.S. § 2301 et seq.",
            "Pennsylvania Breach of Personal Information Notification Act",
            "Requires notifying people when certain personal information is exposed in a breach.",
            "Keeping fewer contact details for fewer years reduces what a breach could expose.",
        ),
    ],
    # D72: renewals and records retention.
    "records": [
        LawNote(
            "26 U.S.C. § 6501; IRS Publication 583",
            "Federal tax records",
            "The IRS can generally assess more tax for 3 years after a return is filed (6 years "
            "if income was substantially understated, without limit for a false return); "
            "records supporting the association's returns (Form 1120-H or 1120) should be kept "
            "at least that long.",
            "Seven years for financial records covers these periods with room to spare.",
        ),
        LawNote(
            "42 Pa.C.S. § 5525",
            "Pennsylvania limitation period for contracts",
            "A claim on a written contract must generally be brought within 4 years.",
            "Keeping contracts 7 years after they end covers that period and late-found problems.",
        ),
        LawNote(
            "Federal Rules of Civil Procedure 37(e); Pennsylvania case law on spoliation",
            "Legal holds",
            "Once litigation or a claim is reasonably expected, records that may be relevant "
            "must be preserved; destroying them can lead to sanctions.",
            "Place a legal hold on the documents (or the whole category) as soon as a dispute "
            "or claim is expected; nothing under a hold can be disposed of.",
        ),
    ],
    "server": [
        LawNote(
            "73 P.S. § 2301 et seq.",
            "Pennsylvania Breach of Personal Information Notification Act",
            "Requires notifying people when certain personal information is exposed in a breach.",
            "Encrypted backups and a locked off-site copy are part of keeping owners' data safe.",
        ),
    ],
    "vendors": [
        LawNote(
            "26 U.S.C. § 6041, § 6041A, § 3406; IRS Form W-9 and Instructions for Forms "
            "1099-MISC and 1099-NEC",
            "Form W-9 and Form 1099 reporting",
            "A business that pays a vendor for services may have to report the payments on a "
            "Form 1099 and should collect a Form W-9 first; payments to corporations are "
            "generally not reported except attorneys' fees, and payments for goods only are not. "
            "Without a W-9 backup withholding can apply.",
            "The portal asks every vendor how it is taxed and keeps the W-9 encrypted; the "
            "1099 list follows that answer. The tax preparer confirms which vendors and the "
            "current IRS threshold.",
            "Have the association's tax preparer confirm how this applies.",
        ),
        LawNote(
            "IRS record-keeping guidance (Publication 583; Publication 15 for employment taxes)",
            "How long tax records are kept",
            "Records that support information returns are kept at least 3 years; employment "
            "tax records at least 4.",
            "The W-9 retention rule defaults to 4 years after the last 1099 year; the tax "
            "preparer should confirm.",
            "Have the association's tax preparer confirm how this applies.",
        ),
        LawNote(
            "73 P.S. § 517.1 et seq.",
            "Pennsylvania Home Improvement Consumer Protection Act",
            "Contractors doing home improvement work in Pennsylvania register with the Attorney "
            "General and carry liability insurance.",
            "The registration number is asked of home improvement contractors.",
        ),
        LawNote(
            "77 P.S. § 1 et seq.",
            "Pennsylvania Workers' Compensation Act",
            "Employers carry workers' compensation insurance; some sole proprietors and others "
            "without employees may be exempt and say so in writing.",
            "Contractors upload a certificate or an exemption statement, so an injured "
            "worker's claim does not fall on the association.",
        ),
    ],
}

# Steps whose choices no particular statute governs: said explicitly.
NO_SPECIFIC_LAW: dict[str, str] = {
    "community_guide": "No specific law governs a community guide. It holds local facts the "
    "board writes down (trash day, utilities, who to call); the rules stay in the governing "
    "documents.",
    "help_assistant": "No specific law governs a help service. Its answers quote the Help "
    "guides and the adopted governing documents and are not legal advice or a board decision.",
    "claude_connector": "No specific law governs a board member reading the portal through "
    "Claude. It reads only what that member may already see, and nothing it drafts is a board "
    "decision.",
    "security": "No specific law sets how many board members approve each step; these are "
    "the board's internal controls (D111). The Declaration and Bylaws may require more, "
    "and a recorded amount on Community settings wins over the preset.",
    "homes": "No specific law governs how the list of homes and owners is loaded. The "
    "Declaration and the Uniform Planned Community Act (68 Pa.C.S. Chapter 53) decide who is "
    "a unit owner and what each owes; this step only records who they are.",
    "community": "No specific law governs these details; they print on letters and statements.",
    "documents": "No specific law governs how the portal reads your documents. The documents "
    "themselves are what the law points to: the Uniform Planned Community Act (68 Pa.C.S. "
    "Chapter 52) says what a declaration contains and how it is amended, and each later step "
    "notes the section behind its settings. Check which recorded amendments are in force.",
    "branding": "No specific law governs the sign-in picture.",
    "requests": "No specific law sets response times for owner questions; these are board "
    "service targets.",
    "features": "No specific law decides which optional features are on; each feature's own "
    "step notes the law that applies to it.",
    "people": "Board seats, offices and terms come from the Bylaws and the Nonprofit "
    "Corporation Law; this step only shows who holds them.",
    "review": "Each step's law notes apply to the decisions listed here.",
    "anomalies": "No specific law sets how the board checks its own books; the Act requires "
    "records detailed enough for resale certificates (68 Pa.C.S. § 5316).",
    "site_use": "No specific planned community law covers counting how the portal is used. "
    "Microsoft Clarity sends page use to Microsoft under Microsoft's terms; general privacy "
    "and consumer protection laws still apply, which is why the Help page says so while it "
    "is on.",
    "monitoring": "No specific law sets how early the server's disk warning comes; it is an "
    "operations choice.",
    "committees": "No specific law sets how a committee runs community events or names its "
    "emails. Committees act only as the board allows under the Bylaws; spending stays the "
    "board's decision.",
    # 0.70.0: the association inbox.
    "inbox": "No specific law requires an email inbox. Emails kept in the portal are part of "
    "the association's records (68 Pa.C.S. § 5316 governs owners' inspection); official "
    "notices still go by the method each owner chose, and paper stays for owners who chose "
    "post.",
    # D129: the association's own records of earlier years (the Act's records
    # and annual-accounting duties are on the books and governance steps).
    # D-VOLUNTEER: owners sharing a job.
    "volunteering": "No specific planned community law governs volunteer work. Pennsylvania's "
    "volunteer protection law (42 Pa.C.S. § 8332.4) covers volunteers of tax-exempt "
    "501(c)(3), (4) and (6) groups, so it may not reach an association filing Form 1120-H. "
    "Ask the insurer whether volunteers are covered before the first activity.",
    "history": "No specific law governs bringing in figures from before the portal; they are "
    "kept as unaudited history, never as the association's books.",
}


# Steps split out of a longer one (0.69.0) show the same law notes.
SAME_LAW = {
    "reimbursements": "money_extra",
    "projects_claims": "finance_options",
    "governance_records": "governance",
    # B4 (0.104.0): the meetings and records steps split in four and three.
    "votes": "governance",
    "board_decisions": "governance",
    "governance_calendar": "governance",
    "resale": "governance",
    "offices": "governance",
}


def for_step(step_key: str) -> list[LawNote]:
    return STEP_LAW.get(SAME_LAW.get(step_key, step_key), STEP_LAW.get(step_key, []))
