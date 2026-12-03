# Every email the portal sends (inventory, 0.60.0)

Owner, 0.60.0: "emails need to ensure they carry enough information". Each email answers, in plain words: what happened, to what (the item's name: title, home address where the reader may see it, amount, dates), the outcome (approved, declined, passed 3–1, closed without a decision), what the reader needs to do (or "nothing to do") and a direct link. Subject lines name the item and the outcome.

The privacy rules stay: never a secret-ballot choice, never another owner's private data, nothing the reader's role may not see (recipients are filtered through the item's own scoped lookup, e.g. `comms.threads._who_can_open`), no card or bank numbers, no script or OS command (D117), and no private (executive-session) agenda title or motion (named "private item #N"). Thread emails never carry the message text, and owner-written titles (requests, ARC projects) stay out of subject lines because subjects also travel as push notifications and digest lines; they are in the text. Personal single-use links (ballots, recovery, invitations) stay as they are. Security notices to the board (`community/tasks.py`) keep names behind the sign-in.

Machinery (not emails of their own): `comms/notify.py` (`send_now`, `send_update`, `mail_board`: the board prefix and digests, D64/D133), `core/email.py` (tags, branded HTML, D117), `comms/testmail.py` (test systems, D163). `comms/tests/test_email_inventory.py` fails when code sends mail from a function not named in the Code column below; add the row and make the email specific.

Status: **changed** = rewritten in 0.60.0 (this inventory's branch); **specific** = already names the item, outcome, next step and link; **sign-in** = account or security mail, deliberately short; **other 0.60 branch** = changed in another 0.60 branch, left as it is here.

## Governance

| Email | Trigger | To | Subject (after 0.60.0) | What it says | Code | Status |
|---|---|---|---|---|---|---|
| Board agenda: sent for written consent | `agenda.send(path=consent)` | board members who may vote | `[Board] Board agenda: approve or object to "Repave the pond path" by December 9, 2026` | who sent it, the motion (public items only), deadline, the rule (unanimous or majority with the count), what to do, item link | `governance/agenda.py:_board_mail` (`_send_consent`) | changed |
| Board agenda: reminder two days before a consent closes | `agenda.send_reminders` | members who may vote and have not | `... reminder: "X" closes December 9, 2026` | deadline, approvals and objections so far of how many, what to do, link | `governance/agenda.py:_board_mail` (`send_reminders`) | changed |
| Board agenda: decision closed (owner's example) | `agenda._close` (consent signatures, objection, deadline, meeting votes) | serving board | `[Board] Board agenda: "Repave the pond path" approved 3–1` / `not adopted 1–3` / `lapsed at the deadline` | how it was decided, outcome and count (approved, objected, abstained, absent, own matter), Resolution or EX number, where it stands, what to do (nothing; Apply again; it is on the meeting of <date>; schedule a meeting), link | `governance/agenda.py:_board_mail` (`closed_email`, `_tell_closed`) | changed |
| Board agenda: discussed offline / new comment / reply needs a second member | `start_offline`, `add_comment`, `propose_reply` | serving board except the actor | `... "X" is discussed offline until <date>` / `New comment on "X"` / `Reply to the owner's topic "X" needs a second member` | who did it, until when, what to do, link | `governance/agenda.py:_board_mail` (`_tell_board`) | changed |
| Owner's topic: on a meeting / answered / declined | `send(meeting)`, `accept_topic`, `agree_reply`, `decline_topic` | the owner who asked | `[OCF] Your topic "Speed bumps" is on the December 9, 2026 board meeting agenda` / `The board answered your topic "X"` / `The board declined your topic "X"` | the meeting date and time, the reply or the board's reason, what to do, My topic requests link | `governance/agenda.py:_notify_requester` | changed |
| Initial setup mode: decision made alone | consent adopted in setup mode | board | `A board decision was made in initial setup mode` | how it was adopted, setup-mode link | `core/setup_mode.py:_tell_board` | specific |
| Meeting notice | `services.send_notice` (board ticks "notice owners") | owners with email-notice consent (official notice, D74) | `[OCF] Meeting notice: <title>` | kind, title, when, where, agenda link | `governance/services.py:send_notice` | specific |
| Ballot links, voting is open | `ballot_links.issue` | current owners with a login | `[OCF] Voting is open: <title>` | window, documents, personal single-use link | `governance/ballot_links.py:issue` | other 0.60 branch (vote opening, co-owner votes) |
| Vote reminder | `window._remind` | owners whose home has not voted | `[OCF] Vote by <deadline>: <title>` | deadline, personal single-use link | `governance/window.py:_remind` | other 0.60 branch |
| Voting extended | `window` extension | every voter | `[OCF] Voting extended: <title>` | new and old deadline, why, link | `governance/window.py:_notify_extension` | other 0.60 branch |
| Survey opened | `surveys.open_survey` | the survey's audience (honours the digest) | `[OCF] New survey: <title>` | who asks, open dates, not a vote, documents, link | `governance/surveys.py:_announce` | specific |
| President's letter | letter published | owners taking email notices (official notice) | `[OCF] <letter title>` | the whole letter (text and HTML), Documents link | `governance/presidents_letter.py:send_emails` | specific |
| Resolution adopted | resolutions | owners | (daily summary) | | (none in 0.59.0) | other 0.60 branch (daily summary replaces resolution emails) |

## Requests, ARC, notices, committees (threads)

| Email | Trigger | To | Subject (after 0.60.0) | What it says | Code | Status |
|---|---|---|---|---|---|---|
| Thread update to the owner side | staff message, `ask_owner`, `resolve`, ARC permit returned | requester / applicant / the home's owners, only those whose login opens the item (scoped lookup) | `[OCF] Your request #12: new message` / `more information needed` / `marked resolved` / `Your architectural request #5: township permit returned` | what happened, the item (number, title, type, home address), status, what to do, link; never the message | `comms/threads.py:_send` (`notify_owner_side`) | changed |
| Thread update to staff | owner-side message, new request, reopened, permit sent, late neighbor answer | staff with the item's permission, not recused | `[Board] Request #12: new request` / `new message` / `reopened` / `Architectural request #5: township permit sent` / `late neighbor answer` | as above | `comms/threads.py:_send` (`notify_staff`) | changed |
| Committee discussion message | committee member posts | the committee's members | `[OCF] Grounds committee discussion #4: new message` | the discussion's title and committee, what to do, link | `comms/threads.py:_send` (`_notify_committee`) | changed |
| ARC decision (official notice, delivery tracked) | decision, appeal decision, deemed approval | the applicant (login and notice emails) | `[OCF] Architectural request "New fence": approved with conditions` / `Appeal of "X": denied` | who decided and when, home address, outcome, what to do next by outcome, link to the letter (reasons and conditions stay behind sign-in) | `arc/notify.py:send_decision_email` (`decision_email`) | changed |
| ARC changes requested | committee sends it back | the applicant | `[OCF] Changes requested: "New fence"` | home, not decided yet, clock paused, what to do, link | `arc/notify.py:send_changes_requested_email` | changed |
| Neighbor acknowledgement request | `send_signoffs` | each plan neighbor (honours the digest) | `[OCF] Please review your neighbor's project` (variants) | neighbor's address, deadline, link | `arc/signoffs.py:send_signoffs` | specific |
| Neighbor acknowledgement reminder | `_remind` | neighbors who have not answered | `[OCF] Reminder: please review your neighbor's project` | address, deadline, what happens without an answer, link | `arc/signoffs.py:_remind` | specific |
| Gone to the committee without your answer | deadline passed | neighbors who did not answer | `[OCF] Your neighbor's project went to the committee` | address, recorded as no response, can still answer, link | `arc/signoffs.py:_tell_neighbors_moved_on` | specific |
| Acknowledgements complete, submitted | all neighbors answered | the applicant | (per step) | the request went to the committee, link | `arc/signoffs.py:submit_if_acknowledged` | specific |
| Work order to the vendor | Send Work Order to Vendor | the vendor | `[OCF] Work order WO-3: <title>` | the work order | `operations/work_order_send.py:send_to_vendor` | other 0.60 branch (work orders) |

## Finance and payments

| Email | Trigger | To | Subject (after 0.60.0) | What it says | Code | Status |
|---|---|---|---|---|---|---|
| Courtesy reminder (automatic day) | `collections.courtesy_reminder_day` | owners with a login of a past-due home | `[OCF] A friendly reminder: $250.00 past due for 7 Owner Lane` | amount, home, as-of date, what to do (or nothing if paid), account link | `ledger/accounting.py:send_courtesy_reminders` (`collection_policy.reminder_email`) | changed |
| Courtesy reminder (Send reminder now) | board on the collections page | the home's owners | same | same | `ledger/collection_policy.py:send_reminder` | changed |
| Collection notices (first, second, final) | letter sent with email copy | consented notice addresses (official notice) | `[OCF] First notice about your past-due account` | the notice text and amounts | `ledger/notice_email.py:send_after_commit` | specific |
| Monthly statement | statement run | owners with statement emails on | `[OCF] Your <Month> <term> statement` | amount due, activity, how to pay | `ledger/statement_email.py:send_for_account` | specific |
| One home's statement | Send statement on the board's home account page | the home's people who get statement emails | `[OCF] Your account statement` (or `... for <Month YYYY>`) | home, amount due now, statement PDF attached | `ledger/statement_send.py:_send_emails` | specific |
| Opening statement (go-live) | go-live opening statements | the home's owners | `[OCF] Your opening statement` | home, balance, how to pay | `ledger/opening_statements.py:_email` | specific |
| Budget notice (proposed / adopted) | `send_budget_notice` | owners taking email notices | `[OCF] Proposed budget for <FY>` / `Adopted budget and <term> for <FY>` | the budget, the new charge, link | `ledger/services.py:send_budget_notice` | specific |
| Special assessment notice | `special_assessments.send_notice` | owners | `[OCF] Special assessment: <title>` | amount per home, dates, link | `ledger/special_assessments.py:send_notice` | specific |
| Charge-back on your account | Stripe dispute posted | the home's payers | `[OCF] A charge on your account: <description>` | amount, why, what to do, link | `ledger/chargebacks.py:_email_owners` | specific |
| Charge-back notice not emailed | no payer email | board | `[Board] A charge-back notice could not be emailed` | which home, what to do | `ledger/chargebacks.py:_tell_board_unsent` | specific |
| Returned check | check returned by the bank | the home's payers | `[OCF] A payment on your account was returned by the bank` | amount, fee, what to do, link | `ledger/returned_checks.py:_email_owners` | specific |
| Monthly charge not posted | `autopost.check_and_alert` | board with ledger.manage (urgent) | the month's title | month, reason, how to post it, link | `ledger/autopost.py:check_and_alert` | specific |
| Financial checks | daily anomalies scan | board | `[Board] Financial checks: 3 new items to review` | each item's rule and title, what to do, link | `ledger/anomalies.py:_email` | changed (subject count) |
| Bank connection added / removed | sysadmin on Keys and connections | board | `[Board] Bank connection added: <name>` | what changed, approval needed | `ledger/bankfeeds/connections.py:_tell_board` | specific |
| Payment receipt | online payment succeeds | the payer | `[OCF] Payment received: $250.00 for 7 Owner Lane (receipt R-…)` | home, lines, surcharge, total, receipt number, nothing to do, account link | `payments/receipts.py:email_receipt` | changed |
| Automatic payment failed | autopay attempt fails | payers | `[OCF] Your automatic payment didn't go through` | amount, home, retry or paused, what to do, link | `payments/autopay.py:_email_failure` | specific |
| Automatic payment not approved / not charged | autopay review | payers | `[OCF] Your automatic payment was not approved` / `was not charged` | amount, reason, what to do | `payments/autopay_review.py:_email` | specific |
| Bank payment failed / returned | ACH status | the payer | `[OCF] Your bank payment didn't go through` / `was returned` | amount, home, what to do, link | `payments/bank_status.py:email_failed`, `payments/bank_status.py:email_returned` | specific |
| Online payments do not match Stripe | daily sync | board and sysadmins (urgent) | `[Board] Online payments: records do not match Stripe` | how many differences, nothing changed, link | `payments/sync.py:_email_board_and_sysadmins` | specific |
| Vendor information form link | board sends onboarding | the vendor | `Vendor information form: <name>` | the single-use form link | `operations/vendor_onboarding.py:send_link_email` | specific |
| Vendor onboarding submitted | vendor submits | board | `[Board] Vendor onboarding: Acme Paving submitted its form for review` | vendor, not active until two approvals, what to do, link | `operations/vendor_onboarding.py:_tell_board_submitted` | changed |
| Approved invoice voided, books start, security level raised, other delayed approvals (D111) | `core.delayed.tell_board` callers | board | `Approval needed: …`, `Notice: …`, `Took effect: …`, `Approved invoice voided` | who, what, amounts, when it takes effect, link | `core/delayed.py:tell_board` | specific |

## Community, documents and reminders

| Email | Trigger | To | Subject (after 0.60.0) | What it says | Code | Status |
|---|---|---|---|---|---|---|
| Booking received / confirmed / declined / cancelled | reservations | the person who booked | `[OCF] Booking confirmed: Clubhouse, Sat Dec 12` | what happened, area, date and time, home, the board's note, what to do, link | `community/reservations.py:_email` | changed |
| Vendor review approved / declined / hidden | board moderates | the review's writer | `[OCF] Your review of Acme Paving was declined` | vendor, outcome, the board's reason, what to do, My reviews link | `community/vendor_reviews.py:notify_writer` | changed |
| Event reminder | RSVP'd event within a day | people going | `[OCF] Reminder: <event>` | title, date, time, link | `comms/rsvp.py:send_reminders` | specific |
| Announcement | posted with email | owners | `[OCF] (URGENT: )<title>` | the announcement, link | `comms/tasks.py:email_announcement` | specific |
| Weekly summary | weekly digest choice | people on the digest | `[OCF] Your weekly summary` | each held subject line and link | `comms/notify.py:send_digests` | specific |
| Board digest | daily or weekly board digest (D133) | members on a digest | `[Board] Your daily board digest` | held board subjects grouped by area with links | `comms/board_digest.py:send_digests` | specific (inherits the specific subjects above) |
| Signature request / declined / cancelled / complete | e-signatures | signers, the sender | `[Board] Please sign "Insurance renewal" (ES-…) by December 9` / `A signer declined "X" (ES-…): replace them, change it or cancel` / `Signing cancelled: "X" (ES-…) (nothing to sign)` / `Signed by everyone: "X" (ES-…)` | title, reference, due date, what to do, link | `documents/esign.py:_mail` | changed (subjects) |
| Renewals coming up | renewal thresholds | board | `[Board] Renewal due Jan 5: Property insurance (+2 more)` | each renewal and date, what to do, link | `documents/renewals.py:send_reminders` | changed |
| Records past retention | retention scan | board | `[Board] Records: 4 files past the retention period` | count, nothing removed, what to do, link | `documents/retention.py:scan` | changed |
| Compliance reminders | compliance calendar | board | `[Board] Compliance: Annual registration due March 1 (+1 more)` | each item and due date, what to do, link | `operations/services.py:send_compliance_reminders` | changed |
| Welcome letter after a sale | transfer with a login | the new owner | the letter's subject | the welcome letter (PDF) | `community/welcome_letter.py:send_after_sale` | other 0.60 branch (transfer notices) |
| Previous owners' notice, agent copy, board copy | Transfer to new owner | previous owners, the agent, board | `…: your home's transfer is recorded` and copies | transfer facts | `community/transfer_flow.py:_send_notice`, `community/transfer_flow.py:_agent_copy`, `community/transfer_flow.py:_board_copy` | other 0.60 branch (seller and transfer notices) |
| Staff changed your contact details | staff edit | the person (old and new address) | `[OCF] Your contact details were changed` | what changed, by whom, when, what to do | `community/services.py:_staff_change_notice` | specific |
| Roll-out: owners not signed up | weekly | board | `[Board] Roll-out: 3 owners haven't signed up after 14 days` | count, what to do, link | `accounts/rollout.py:weekly_board_nudge` | specific |
| USPS tracking sign-in refused | USPS poll | sysadmins | `[OCF] USPS tracking: sign-in refused` | what failed, what to do | `comms/usps_tracking.py:_alert_auth_failure` | specific |

## People, sign-in and security

| Email | Trigger | To | Subject (after 0.60.0) | What it says | Code | Status |
|---|---|---|---|---|---|---|
| Sysadmin, seat, role, reset and account-change notices | `community.tasks.notify_board(kind)` | board | `[Board] Sysadmin nomination waiting for approval` (per kind) | what happened (names behind sign-in), what to do, the page to act on (Approvals, People, My items, activity) | `community/tasks.py:notify_board` | changed (link and what to do) |
| Invitation and reminder | invite sent | the invitee | `Your invitation to the <site> portal` | personal single-use link | `accounts/services.py:send_invitation_email` | sign-in |
| Printed-letter email check | paper invitation step | the address typed | `Your email check code` / `Someone tried to use this address to sign up` | code | `accounts/views.py:_paper_email_step` | sign-in |
| Allauth codes and reset links | sign-in by code, password reset | the login | allauth's subjects | code or single-use link | `accounts/adapter.py:AccountAdapter` | sign-in |
| Account recovery (start, finish, waiting, cancelled, done; board copies; shorten requests) | `accounts.recovery`, `accounts.recovery_shorten` | the person; board | `[OCF] Recover your sign-in`, `Account recovery requested`, … | dates, single-use link, what to do | `accounts/recovery.py:_mail` | sign-in |
| Password changed | reset completed | the login | `[OCF] Your password was changed` | when, what to do if not you | `accounts/password_reset.py:_password_changed_notice` | sign-in |
| Account details changed (phone sign-in, D164; new sign-in method) | `phone_signin.notify_change`, `new_methods.notify` | the person | `[OCF] Your account details changed` | what changed, when, what to do | `accounts/phone_signin.py:notify_change` | sign-in |
| Role notice (elevation guard) | mail held for a new role | the person | `[OCF] Sign in to see your work` | sign in | `core/elevation.py:_notice` | sign-in |
| Key and connection changes (D93, D135) | Keys and connections | board (urgent) | `Approval needed: …`, `Notice: …`, `<service>: change …` | who, which service, when it takes effect, link | `core/credentials.py:_tell_board` | specific |
| Server tasks from the browser, recovery kit | Server tasks | board (urgent) | `Approval needed: <task>`, `<task>: approved`, `Recovery kit downloaded` | who, what, when, link | `core/browser_ops.py:_tell_board` | specific |
| Optional feature switched | security-relevant feature on or off | board (urgent) | `[Board] <feature> switched on` | who, what it changes | `core/features.py:_tell_board_security_switch` | specific |
| Initial setup mode | setup mode changes | board (urgent) | per change | what changed, link | `core/setup_mode.py:_tell_board` | specific |
| Incident | declared, severity changed, closed | board (urgent) | `[Board] Incident #3 declared` | the incident, link | `core/incidents.py:_notify` | specific |
| Server task finished, restore, install update (D98) | host agent | requester, sysadmins (board for a restore) | `[OCF] Server task succeeded: Backup` | result, summary, duration, link | `core/task_mail.py:_send` | specific |
| Disaster recovery test | DR test result (D137) | sysadmins and board | `[OCF] Disaster recovery test passed` / `URGENT: …` | result, link | `core/dr_test.py:notify` | specific |
| Agent key changed (possible tampering) | worker sealing a saved key finds the database's agent key differs from the agent's own file, after rechecks over about 10 s (0.63.0) | sysadmins | `[OCF] Host security: the agent key in the database was changed` | nothing was handed over, what it may mean, where to look (runbook, incident timeline on System status) | `core/agent_seal.py:_report_mismatch` | specific |
| Health alert | health checks | sysadmins | `[OCF] Health: <check>` | what failed, link | `core/health.py:alert` | specific |
| Host security alert | host agent | sysadmins | `[OCF] Host security: <kind>` | the alert text | `core/management/commands/host_alert.py:Command` | specific |
| Agent key mismatch | the worker refuses to hand the Ubuntu Pro token over because the agent's key on the server and in the database differ (0.63.0, EXP-001) | sysadmins | `[OCF] Host security: the agent key in the database was changed` | nothing was handed over; check Server tasks and the incident timeline; no key material | `core/agent_seal.py:_report_mismatch` | specific |
| Daily mail check | provider checks | the canary address | `[OCF] Mail check` | needs no answer | `core/provider_checks.py:_canary` | specific |
| Test email | System status button | the sysadmin | `[OCF] Test email` | outgoing email works | `core/views.py:_send_test_email` | specific |

## Added in 0.60.0 (nominations, votes, resolutions, former owners)

| Email | Trigger | Recipients | Subject | What it says | Code | Status |
|---|---|---|---|---|---|---|
| You've been nominated | someone else nominates an owner | the nominee's own login | `[OCF] You've been nominated for the board of <association>` | who nominated them, the election, seats, term, nominations close date, the nominator's note, Accept or Decline links | `governance/elections.py:_email_nominee` | specific |
| Nominee accepted / declined | the nominee (or the board) answers | the nominator | `[OCF] <name> accepted / declined the nomination` | who, which election, what happens next, link | `governance/elections.py:_tell_nominator` | specific |
| Nominations deadline moved | the board extends nominations | nominees with a live nomination | `[OCF] Nominations now close <date>` | the new and old date, link | `governance/elections.py:_email_new_close` | specific |
| Your home has voted | a co-owner casts the home's ballot | the home's other current owners with a login | `[OCF] <home> has voted in <title>` | who cast it and when (never the choice), link | `governance/services.py:tell_co_owners` | specific |
| Resolutions passed (daily summary) | the morning summary job | each owner login with email (digest readers get digest lines) | `[OCF] Resolutions passed on <date>` | each resolution's number, title, kind, adoption date and its own link; published minutes and packets | `governance/resolution_summary.py:send_summary` | specific |
| Former owner: monthly statement | the monthly statement run | former owners still owing who chose email | `[OCF] Your statement for <home> (former home)` | balance, how to pay, statement PDF attached | `ledger/former_owners.py:email_statements` | specific |
| Former owner: notice copy | a first/second/final notice to a former owner | former owners still owing who chose email | `[OCF] <notice> for your former home <home>` | the notice, balance and next step; statement attached (the posted letter is the official notice) | `ledger/former_owners.py:_email_notice` | specific |
