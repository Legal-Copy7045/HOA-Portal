# Changelog

One entry per release of the portal. The version is in `VERSION` and shows on
System status. Versions follow MAJOR.MINOR.PATCH: a new feature or a change
people notice raises MINOR, fixes only raise PATCH, and 1.0.0 is the go-live
with real owners (decision D37). Every merge to `main` bumps the version and
adds an entry here.

## 0.149.0 — 2026-12-20

A tidier sign-in page and pay codes only for homes without a login (owner, 2026-12-20; D-PAY-CODE addenda).

- Changed (owner: "Drop the text under a passkey"): no line of text under Sign in with a passkey.
- Changed (owner: "If you want to use a password, don't ask for the mail address again"): the sign-in page asks for the email once; Email me a sign-in code and the folded Use a password instead both use it. Pressing Enter signs in once a password is typed.
- Changed (owner: "Show Password should be the EYE icon at the end of the field"): the sign-in and invitation (Rather use a password?) password boxes have an eye at its right end that shows or hides the password, in place of the Show password checkbox.
- Changed (owner: "If Pay by Code is turned on, it should only appear on statements for people that don't have an account"): a mailed statement carries a pay code only when no owner of the home has signed up (a passkey, app or working phone codes); a home with one gets the usual Pay online code (sign in, My account).
- Changed (owner: "The code doesn't pay anything"): "The code only lets you pay your home's amount due" on the pay page and the statement.
- Changed (owner: move Pay by Code off the sign-in page): the pay page stays at its own address, /pay/, which the statement prints; the sign-in page keeps only a small "Have a statement code? Pay here" link at its foot.
## 0.148.0 — 2026-12-20

One System administration page in place of four, and Helper insights inside it (owner, 2026-12-18; D-SYSADMIN, D-HELPER-INSIGHTS).

- New (owner: "Server tasks and System status are too long and the difference isn't clear"; D-SYSADMIN, core 0050): Server > System administration replaces System status, Server tasks, Incidents and Error reports. It opens with Needs action, then what is running, six figures, 30-day graphs (disk and database, memory, email per day, errors and failed jobs, nightly backups, AI spend) and twelve area pages: Health checks, Backups and recovery, Updates and restarts, Host security, Server secrets, Files and storage, Email and AI usage, Errors and jobs, Incidents, Test site and demo, Access, and Task history. Each area holds its part of the old pages, its own tasks and their last runs. Who may see or run what is unchanged: the board still reads Backups, Updates, Secrets, Test site and Task history without Run buttons. The old addresses go to the new pages. Keys and connections, Approval rules and Site settings keep their own menu entries.
- New (owner: "which persona is used the most, what questions get asked, general analytics"; D-HELPER-INSIGHTS, community 0062): System administration > Helper insights, for sysadmins. It shows counts only: which helper people use and the first-use answers, the top topics from a fixed word list, how questions were answered, hours, phone or computer, the page asked from, and the AI model and monthly cost against the cap. Groups of one or two people show as "fewer than 3". Counts are kept two years, even when the board keeps no questions. Example questions are shown only to sysadmins who are also on the board, since reading questions is the board's job (What people asked).
- Fixed (release review): a count that fails never costs someone their answer, rating or request to the board; Needs action shows its count and lists a failed disaster recovery test or a waiting task once; saving email limits, queueing scans and testing providers return to their area; Repair and the update review link to the area that holds the task. Other review lows are queued in #333.

## 0.147.0 — 2026-12-19

The weather: one Pirate Weather lookup for the rain watch and the helpers, a weather card on the dashboard, a weather page, and units on My profile (owner, 2026-12-19; D-INSPECT addenda, D-ACORN-WEATHER, D-WEATHER-WIDGET, D-WEATHER-PAGE).

- Action needed (after installing): get a free Pirate Weather key and enter it on Keys and connections (service "Weather (Pirate Weather)"), then set the community's location ("latitude, longitude") in the setup wizard. Until both are there, the rain watch reads no rain and the weather card, page and helper remark stay hidden.
- Changed (owner: "use an open weather service rather than aviation weather"; operations 0031): the rain watch reads yesterday's hourly rain and today's rain so far from Pirate Weather at the community's location, in place of the NWS airport station (`inspection.rain_station` retired). Only the location, rounded to about a kilometer (two decimal places), leaves the portal. The key is used by the background worker only and is sent in a header, never in an address.
- New (owner: helpers may mention snow, storms or very strong wind; D-ACORN-WEATHER): the helper's first message can carry one short fixed line about the weather, in its own voice. It is read from the background reading only, so it never slows the assistant, and the weather is never sent to the AI. Setting "assistant.weather" (on).
- New (owner: a weather card at the top right of the desktop dashboard; D-WEATHER-WIDGET, accounts 0021): temperature, sky and wind, amber for storms and very strong wind, hidden on phones and when there's no recent reading. No branding on the card: a "?" opens About the weather, which carries the credit. Each login picks °F or °C and mph or km/h separately on My profile (US by default). Settings "weather.dashboard" (on) and "weather.read_minutes" (15, from 15 to 360; about 2,900 reads a month of the free 10,000).
- New (owner: "include everything in the dataset"; D-WEATHER-PAGE): clicking the card opens the weather page: National Weather Service alerts, current details, the next hour by minute, 48 hours, 8 days, sun and moon, and a Change units link. The board also sees the rain watch there.
- Fixed (release review): the weather page's rain watch shows only while Inspections & upkeep is on; a reading stays shown until the worker reads again at any interval setting; About the weather offers units only while the card is shown; a wrongly shaped answer from the weather service is refused cleanly. Lows queued in #332.

## 0.146.0 — 2026-12-19

Pay codes on paper statements, Steve's fixes from testing the owner setup wizard, and four smaller owner asks: Acorn says approval is needed instead of yes, the volunteering season strip with a names setting, Duncan and Lilly speaking in the first person, and the Community guide's export (owner, 2026-12-19; D-PAY-CODE, D-ACORN-APPROVAL, D-VOLUNTEER-STRIP, D-VOLUNTEER-NAMES, D-ACORN-DAFT follow-up).

- New (owner's setup decisions; D-PAY-CODE, payments 0013): every printed statement carries a pay code and QR code; scanning or typing it opens a page with only the street address and the amount due, three ways to pay and no supplier name, with no sign-in; Make my account lists the home's owners on record without a login who have an email on file and emails them the usual invitation (an owner with no email asks the board for a sign-up letter; release review). Only the copy printed to mail carries a code. "Just want to pay?" on the sign-in page. Rate limited and audited with ids only. Feature "Pay codes on paper statements", off by default and in the setup wizard.
- Changed (owner, testing the 0.142 wizard): a plainer note under "Email me a sign-in code"; "Try the owner setup steps" practises as a new owner in a picked situation (nothing saved) or runs the real steps as yourself; the wizard and pay-code pages show the sign-in pictures; the "You're all set!" helper art sits in sized portraits, and the walk's new `overdraw` rule checks a drawing never covers a heading.
- Changed (owner: "Can I paint my shed purple?" read as permission; D-ACORN-APPROVAL): Acorn and the helpers never answer yes or no over an approval: they say what approval is needed and from whom, with a playful "not my call" line, a Start an ARC button and the person's own open ARCs. A quote no longer runs on into a PART or CHAPTER heading.
- New (owner: "I thought the volunteering page had a timeline view"; D-VOLUNTEER-STRIP): the season strip on the owner's activity page and the committee view, one block per turn, readable in black and white, naming nobody.
- New (owner: "put a setting in for the board/committee on whether names are shown or not"; D-VOLUNTEER-NAMES, operations 0030): "Show volunteers' names to neighbors" on each activity (on by default); off, neighbors see "Taken" and "A neighbor".
- Fixed (owner report on 0.143.0): the dog on duty is the same for the page and every answer that day, speaks in the first person, and answers about the other dog when asked; a carried conversation is dropped when the helper or dog changes.
- New (owner, importing the Community guide): Export the answers beside Import (board only, audited) downloads the guide in the import's format; import errors name the topic, the field and its length.

## 0.145.0 — 2026-12-19

Catch-up release: the issues found by reviews, CodeRabbit and the nightly walk since 0.138 (standing catch-up builder, PR 297). No new features; one behaviour Steve chose (#248).

- Fixed (security, pre-production edge cases): Acorn's scrub removes lot and house numbers written as words before a question goes to the AI, keeping everyday phrases (#292, #308); Acorn's carried conversation is dropped when the board switches vendor reviews or the owners' budget, or the person flips the Homeowner/Board Mode switch (#268, #270); sign-up, invitation-code, Keys and connections, e-signing, home picker, ballot photo and vendor onboarding limits count through one fixed-window limiter (`core.rate_limit`), so an hourly limit lasts the hour (#295 SEC-002, BUG-006); every co-owner invite try counts, an address that already has a login gets the same answer as a sent invitation and the board is told with the address masked; "Tell the board" checks permission in the service and is limited to 3 a day (#294, #295 BUG-004, SEC-003, #310); a setup-again link accepted without a password makes the earlier password unusable (#295 BUG-003).
- Changed (owner, 2026-12-19, #248): while the AI can't be used, Acorn stays and gives the answers the portal gives alone (balance, statement, payment method, my home), saying so.
- Fixed: board notices are kept in an outbox until they have gone, sent outside the transaction one address at a time and retried only to the addresses that failed (#290, comms 0059); the voting extension email to owners without a login is sent after commit and retried until it goes, holding a home whose opening notice is still being tried (#283, #311); after-commit sends that email people run outside the attempt's transaction (#296).
- Fixed: a mailed paper ballot keeps the moment it was added beside the teller's stated day, both audited, and the board's paper counts say how many counted only by the teller's date (#295 BUG-007, governance 0057); a buyer's signed ballot copy counts the seller's answers as answered (#295 BUG-002); "This wasn't me" tells the board once per link (BUG-005); multi-home owners are left off shared home letters.
- Fixed: the owner setup wizard's return from the payment page matches the exact set-up it started, and a printed invitation letter is addressed to its home (#298).
- Fixed: Base calendar moves a passed annual or budget meeting to the first day that still gives notice, and a confirmed budget meeting stays the year's budget meeting when the rules change (#301, #302); a written consent that can no longer pass says so and a board member who isn't a party can close it and take it to a meeting (#304).
- Fixed (tooling): the nightly walk keeps the last complete crawl and its retry works for the statements mail and base calendar flows (#258, #260); the stand-in check excuses a later change only in a file a fixed finding names (#295 EXP-004); the Community guide's edit icon comes from the sprite and its Cancel links are full-size buttons on phones (nightly walk 2026-12-19).

## 0.144.0 — 2026-12-19

Inspections and upkeep for the stormwater basin, a note when autopay won't clear what's owed, and the 2026-12-17 walk's layout fixes (owner, 2026-12-18; D-INSPECT, D-AUTOPAY-SHORT).

- New (owner: an inspection and maintenance feature suited to the stormwater basin, with pictures and costs; D-INSPECT, operations 0029, governance 0056, compliance 0003): Property & vendors > Inspections & upkeep, built to Declaration § 4.2 and Exhibit C. Plans with a schedule (Mar 1, Jun 1, Sep 1, Dec 1 or every N months), a checklist, places and who records (board, manager, and a Facilities committee seat that records only). Inspections are recorded on a phone with photos (location and camera details removed); a filed inspection is an append-only record, corrections are notes. Problems become work orders, and a finding closes only when its work is completed or a board member gives a reason. The rain watch reads the National Weather Service station in the setup wizard (KPIT by default) twice a day and opens an after-storm inspection when a day's rain passes the plan's amount; "Log a storm" does it by hand. Costs by place and contract, the township records PDF, reminders, a short upkeep status for owners on Our community (full records stay board-only), and "An owner caused it" starts a § 3.3 violation through the usual process.
- New (owner: autopay pays each month's charge, never an open balance; D-AUTOPAY-SHORT): My account shows "Autopay won't clear this" under the autopay line, with Pay $X now and, for installments, Include in monthly payment; the Dashboard's You owe card shows an amber warning. What autopay charges is unchanged.
- Fixed (walk 2026-12-17, #257): the home's neighbors table gives each address picker room, a waiting workflow step's long name wraps inside its card, and the setup step's default note and its box no longer overlap.
- Changed (owner 2026-12-19, process): our stand-in review now runs two passes side by side, a security pass and a line-level logic pass, and warns when a pull request changes more than 100 files (CodeRabbit skips those).
- Fixed (release review): an after-storm inspection due on a round's day no longer counts as that round; every-N-months plans started on the 31st come back to the 31st; the rain watch and reminders rest while Inspections & upkeep is off; rain is read in the unit the weather service names; a new checklist item never takes a removed or emptied item's key; the rain watch never reopens a storm draft the board discarded; the township PDF no longer calls a cancelled work order open. Lows queued in #315 and #316.

## 0.143.0 — 2026-12-19

Volunteering, a receipt for every online refund, and playful answers from Acorn and the helpers (owner, 2026-12-18 and 2026-12-19; D-VOLUNTEER, D-REFUND-RECEIPT, D-ACORN-DAFT).

- New (owner: "get rid of the lawn maintenance company and self manage that ... volunteers", "make it a feature that can be turned on or off"; D-VOLUNTEER, operations 0028, comms 0058): Volunteering, an optional feature that is off by default (Features step and its own setup step). A committee writes and runs an activity (title, subtitle, what the job is, places, season, turn length); owners, household members and tenants with a login accept the volunteer terms (version 1 seeded) and take turns, back out until 48 hours before, ask to swap until 24 hours before, join the backup list and mark a turn done with photos (location removed). The committee covers what stays open. Neighbors see first name and initial only; an announcement can link to an activity. Owners: Community > Volunteer; committee and board: Property & vendors > Volunteering.
- New (owner: "Why doesn't a refund have a receipt?"; D-REFUND-RECEIPT, payments 0012): each online refund line on My account has a receipt icon like payment lines; the PDF shows the amount, date, the payment it gives back, where the money went (kind and last four digits) and its status (Pending, Completed, Did not go through). A recorded refund that later fails opens a "Refund did not go through" board item.
- New (owner: "can Acorn (or its personas) answer some daft questions? And when it can't answer a question, mix up its responses?"; D-ACORN-DAFT): about twenty kinds of daft question get a playful line in the helper's own voice, with no AI and no question used; Duncan and Lilly joke about where the other one is; many more "can't answer" lines, never the same one twice in a row; money and legal questions and days of remembrance stay plain.
- Fixed (release review): marking a turn done checks the holder before reading photos; a trade can't be accepted after sign-up closes; crossed trades no longer deadlock; one refund-status error no longer stops later refunds being seen. Lows queued in #305.

## 0.142.0 — 2026-12-19

The owner setup wizard with passwordless sign-up, a signed copy of each online amendment ballot, 0 meaning no per-person question limit, and our own review in Aikido's place (owner, 2026-12-19; D-OWNER-SETUP, D-AMEND-COPY, D-STAND-IN).

- New (owner: "a lightweight full screen wizard for HOs to set up their account", "let's go passwordless if we can"; D-OWNER-SETUP, accounts 0020, community 0061): owners sign up with no password (a passkey, an app or, for owners only, a text code; the password is folded below), and sign in with a passkey or an emailed sign-in code (never a second factor). One printed letter and code per home leads to "Which owner are you?"; co-owners are invited by email only; every new login gets "Your account was set up" with "This wasn't me". The owner setup wizard (Your home, How we reach you, Paying, Your helper, All set; every step skippable) and, on Invitations, the board's Owner setup table (steps done, never choices) and "Try the owner setup steps yourself". One reminder a week after an owner stops. The statement pay code follows in a later release.
- New (owner: "I'd like a signed form sent to the owner and kept as a copy"; D-AMEND-COPY, governance 0055): each online amendment ballot submission makes a filled-in ballot form, sealed with the association's seal when one is set up, kept append-only for the home's owners only and emailed to the owner who voted; a failed copy never stops the vote and the owner can make it from the ballot page.
- Changed (owner: "does 0 mean unlimited?"): a per-person daily or monthly question limit of 0 means no limit for that period (the portal-wide monthly AI limit still stops questions); the ceilings are 1,000 a day and 10,000 a month.
- Fixed (owner screenshot): on Community setup the default note no longer overlaps its "Use the default" tick box on any step.
- CI (owner: "imitate its functionality and provide the same review approach to the PRs"; D-STAND-IN): our own independent review replaces Aikido's; the merge check needs a recorded review of the branch with an outcome for every medium and higher finding, and release pull requests ask CodeRabbit to review alongside CI.

## 0.141.0 — 2026-12-19

Amendment voting: the owners vote on changes to the governing documents, one question per amendment, online and on paper, and the passed amendments are recorded and read as amended (owner, 2026-12-18; D-AMEND, D-AMEND-PAPER, D-AMEND-RECORD).

- New (owner: "show what it says today, a proposed change, a reason and impact, and then be able to send that out for homeowner voting by email and paper"; D-AMEND, governance 0052): Amendment ballots under Votes. The board picks sections of the Declaration or the Bylaws and, for each, changes the wording, rewrites it in full, strikes it, adds a new section or moves it to the other document, with the reason and the impact. Each amendment is its own question with its document's majority; the ballot is voted at a noticed owners' meeting, and mail and online ballots are absentee ballots that close when the meeting starts. A change that needs every affected owner and the Declarant (68 Pa.C.S. § 5219(d)) is flagged and won't open. The redline never relies on color: removed words struck and in [brackets], added words bold and underlined.
- New (owner: "a letter that accompanies the ballot which states the purpose of the amendments, and the ability to scan a QR code"; D-AMEND-PAPER, governance 0053, comms 0057, documents 0020): homes without a login get a cover letter, a black-and-white booklet and a coded paper ballot; owners who chose email get them as a PDF. The QR code opens one public page that only takes a photo of the signed ballot for that home (the owner-approved exception to signed-in pages). An independent teller, an owner who is not on the board, checks paper ballots in the order received (the first ballot from a home counts; later ones are kept, not counted) and certifies the count; until then the board sees turnout only.
- New (owner: recording and the documents as amended; D-AMEND-RECORD, governance 0054): a passed Declaration amendment gets its recording instrument (with every home and its record owners for indexing), then the recording facts and the stamped copy; it takes effect once recorded, a Bylaws amendment once the count is certified. Each governing document has an "as amended" page, the next ballot starts from the amended text, and the help assistant answers from it.

## 0.140.0 — 2026-12-19

Choosable helpers, the Community guide, tunable AI checks, actions at the top of every page and the email follow-ups (owner, 2026-12-18; D-HELPERS, D-COMMUNITY-GUIDE, D-AI-CHECKS, D-SENDREC, D-AIKIDO-LAST).

- New (owner: "build them all"; D-HELPERS, accounts 0019): ten helpers for the help assistant: Acorn, Marina, Oakley, Benny, Rusty, Hazel, Duncan and Lilly (one dog visits at a time and says where the other is), Mittens, Porch and a plain Help bubble. The board picks the community's default in Community setup (`assistant.helper`); each login picks their own on My profile, and the first welcome asks "Would you like a different friend?". Every helper wears Acorn's look for the day. Answers never change with the helper.
- New (owner: trash day, utilities and the township; D-COMMUNITY-GUIDE, community 0060): the Community guide under Help: 128 ready-made topics in 14 sections plus a Pennsylvania pack that the board fills in, its own questions and answers when Acorn sees a trend, a Needs the board list of questions Acorn could not answer, check-again dates, and a paste-in import. Acorn answers from it and names the topic and when it was checked. Facts only; rules stay in the governing documents.
- New (owner: "settings on the AI tool"; D-AI-CHECKS): four Help assistant settings for the AI service check: how often (15 minutes), when (around the clock), how often while it is down (2 minutes) and the longest a failure hides Acorn (15 minutes). A passing check brings Acorn back at once, and the check tries the busy fallback models before calling the service down.
- Changed (owner: "actions shouldn't be buried half way down any page"): sections that need the board now come first on a home's account, Write-offs, Reporting basis, Close the history, Start from the history, Records retention, Server tasks, Governing documents and Online payments; a guard test keeps them there.
- Changed (owner): Online payments lists Recent online transactions: refunds, disputes and bank returns beside the payments, each naming its payment's receipt and showing To record until it is on the home's account.
- Fixed (catch-up #250 to #254; D-SENDREC, comms 0056, ledger 0084): an email sent after a save is kept as a record until it is done and retried if the worker stops; the statement mailed after a failed email is that account's; general notices never use a switched-off login's email; the one-off statement email and the voting deadline extension reach owners without a login.
- CI (owner: "a timing issue isn't a reason to start a whole test run again"; D-TIMING): a test that fails in the whole run runs once more alone, and a walk flow that fails only from timing no longer stops the gate; both are named in one warning and recorded as a `flaky` GitHub issue, which becomes a catch-up item if it fails a second time. Real portal errors and security findings still block.
- CI (owner; D-AIKIDO-LAST): the merge check fails while an Aikido conversation ends with Aikido, and re-checks when a comment changes; every "queued for the catch-up" reply opens a GitHub issue.

## 0.139.0 — 2026-12-18

Record scoping, receipts on each payment line, a go-live grace period that holds every charge, a pre-launch send and an AI busy fallback chain (owner and coordinator, 2026-12-18; D-SEC002, D-PRELAUNCH).

- Security (SEC-002, D-SEC002): the last 28 records that belong to a home or a person (meeting attendance, check-ins, ballots, live and phone votes, election turnout and candidates, written consents, board votes and others) are scoped like every other owner record, so a read that forgets to scope is refused instead of showing another home's data. A guard test fails for any new unscoped home or person record. A system administrator without "see every home" now sees these records' audit details withheld.
- Security (SEC-002, option A): a passkey or authenticator app added from a session that used no trusted one, while the login still has an unconfirmed method, inherits the "not confirmed" mark; homeowners see no change.
- New (owner: "just a little receipt icon"): each online payment line on My account has a small receipt icon that downloads its receipt; the separate Online payments list is gone. Only the account's own people see it; after a sale the buyer never sees the seller's receipts.
- New (owner: no late fees for the first 60 days): board rule `golive.grace_all_charges` lets the go-live grace period also hold charges made during it: no late fee, interest, reminder or notice letter while it runs, and owners see "No late fees until <date>". Needs the board resolution as its citation; off by default.
- New (owner: a "Board only" portal before opening to homeowners; D-PRELAUNCH, comms 0055): while the pre-launch message hold is on, the board may send one announcement past it. It goes only after two board members other than its writer approve it, each with a fresh passkey or app check (approval rule `owner_comms.prelaunch`, fixed at two); it emails every owner with an address on file, without a sign-in link, and mails the rest. Everything else stays held.
- New (owner 2026-12-18): when Acorn's AI model stays busy it tries Gemini 3.1 Flash-Lite, then Gemini 2.5 Flash-Lite, each with its own thinking setting; 3.1 Flash-Lite priced at $0.25 / $1.50 per million tokens.
- Changed (owner): Acorn's Christmas Santa hat is fluffier, with a fur brim and a pom-pom, and stays inside his circle.
- Fixed (catch-up #255, #256): Acorn's word learning counts only questions still inside the keeping time; member expense claims are named as owed to board or committee members (vendor statement, year-end package Type column, approval trail), not as vendor bills.
- Tests: the made-up test street is "Fictional Court" (owner, for the private-terms list).

## 0.138.0 — 2026-12-18

Acorn improvements and a catch-up batch: Acorn opens at once, knows the page he is opened on, welcomes people new to the portal and answers owners' common questions; the Ask Acorn button never covers a page's buttons; security lows (owner, 2026-12-18; D-ACORN-INSTANT, D-ACORN-ABOUT, D-ACORN-PAGE-TIPS, D-ACORN-NEWCOMER, D-ASSISTANT-COMMON, D-FAB-CLEAR).

- New (owner 2026-12-18: "Ask Acorn take a second to load on cell"): Acorn's panel comes with the page, so it opens at once; the old fetch stays only as a fallback.
- New: an About Acorn page in Help (and "More about me" at the end of his welcome) says what he reads, what goes to the AI, that he can be wrong and never acts, and how long questions are kept; the "deleted after 30 days" line left his welcome.
- New (owner: "it couldn't answer"): "When is my next payment?" gives what is owed and by when, the next charge and when autopay takes it, saying so when credit covers it or autopay is paused or off.
- New (owner: "acorn convo should be included by default and the button is huge"): Send to the board opens inside Acorn's panel with the conversation ticked, normal-size Send and Cancel, and "Sent!" with a link to the request.
- New (owner picked option B): on a phone Acorn is a tab in the bottom bar; the floating button stays on desktop. The question box hint is "Ask a question…".
- New (owner: "I'd prefer for the initial message to be context aware"): on Home change requests, Fees and fines and Voting, Acorn's welcome speaks to the page with two or three questions to tap; only the page's address name is used, nothing more goes to the AI. His subtitle rotates.
- New (owner 2026-12-18): Acorn's conversation follows you from page to page (your own sign-in only, the last six exchanges, none when the board keeps no questions, gone on sign-out or after a sale), and on a wide screen he stays open as you move between pages (D-ASSISTANT-CARRY).
- New: Acorn writes American English (his fixed lines, pages, the guides he reads, and the AI is told to).
- New (owner: "it's actually awesome ... keep this"): for anyone whose login is less than 30 days old, a "Welcome aboard" card on the Dashboard with places to start and "Hide this"; in the first week Acorn holds a WELCOME banner.
- New (owner: "ensure that Acorn is able to answer them"): Acorn answers owners' common questions; the question set (`regression/assistant/questions.yaml`, 149 entries) is the test. Help's How it works pages are in his library for people who may open them; "Who is on the board?" is answered at once from Board and committees; a question the documents don't cover ("Can I keep chickens?") is said plainly with Send to the board. New owners' guide sections.
- Fixed: Declaration §§ 8.10 to 8.14 and 3.10 were quoted as 8.9 and 3.9 (a bare "8.10" was skipped as a possible amount); the library is rebuilt (community 0059).
- Fixed (owner's phone screenshot): the floating Ask Acorn button never covers a page's buttons; it lifts above sticky Save and Back bars and every page ends with room for it.
- Fixed (catch-up, folds PRs 203, 207, 209): the email and paper-mail icons are redrawn, the email header has a gap between the logo and the name, the vendor review form and its moderation are laid out with the shared form styles.
- Fixed (meetings BUG-006): a board meeting created between two scheduled ones takes the right previous minutes; a canceled meeting gives its minutes item back; a cancel and a live step can no longer cross.
- Security (whole-codebase review lows L-1 to L-3, Acorn lows): production refuses the `.env.example` key values (now read from the shipped file, no hashes in the code); the vendor form's rate limit counts parallel hits; executive-session records stay off the auditor's Activity log; an ended sign-in says "sign in again"; keeping no questions is honoured on the send page and the about-me answer; names the library never uses are kept from the AI; a phone-code number counts as working only once a code to it was approved.

## 0.137.0 — 2026-12-18

Refund requests for online payments, an everyday name for the monthly charge, a quicker Acorn, and CI images through Google's Docker Hub mirror (owner, 2026-12-16 to 2026-12-18; D-REFUND-REQUEST, D-EVERYDAY-TERM, D-ASSISTANT-THINKING, D-ASSISTANT-QUICK, D-MIRROR).

- New (owner 2026-12-17: "an owner that perhaps paid 400 instead of 40"): on a home's account, an online payment's Actions has Refund this payment: a board member asks for an amount (at most what is left of the payment and the account's credit) with a reason, and a different board member approves (approval rule `payments.refund_request`, permission `payments.refund_approve`); nobody acts on their own home. Payments over 170 days old are refunded by check.
- New: the approved request shows the Stripe Dashboard steps for that exact payment; the portal's key still cannot refund. A refund of exactly the approved amount is recorded by itself and the owners are emailed (never naming the supplier, nothing posted); another amount is flagged for the board; an approved refund not made in 3 days is emailed to the board once, and any board member may cancel it with a reason.
- New (owner: "I'd like it to show quicker than overnight"): refunds and disputes made at Stripe show in the portal within about 15 minutes (two read-only list calls in the 15-minute task); the nightly sweep stays as the safety net. Accounting unchanged and now tested: $40 owed, $400 paid, $360 refunded leaves $0; Stripe's fee stays a processing-fee expense. Append-only refund requests and steps (payments 0011).
- New (owner 2026-12-18): an everyday name for the monthly charge (Community settings and the setup guide, optional, no citation, e.g. "Dues"), which owners read on every page, statement, email and Acorn's balance answer, also for charges posted before the change. The Declaration's official title stays in the books, on delinquency notices, payment plans and resale records (owner's choice: official title on legal papers). Blank keeps the official title everywhere.
- Fixed: a multi-word charge name reads all lower case mid-sentence ("monthly common facility assessments").
- New (owner 2026-12-18: "yes do both, but make the thinking concept something tunable in the portal settings"): Acorn is quicker. A plain question about the person's own records ("What's my balance?", payment method, statement, my lot, my ARC request, next meeting) is answered by the portal at once with no AI call and no question used, with "See more from the governing documents" to ask the documents; the board's Help assistant setting says how hard the AI thinks (quickest by default).
- Security (release review regression/reviews/release-01370.md, 0 high, 2 medium and 4 low fixed): an online refund request and a check refund can no longer both take the same credit; after a sale the refund email goes to the seller's account, never the buyers; only refunds the payment service reports as completed are recorded; after a refund of a different amount nothing more on that request is recorded by itself; approval rechecks the online refund window; an unexpected error while recording still leaves the board its item. Aikido PR 235: 1 high and 2 medium fixed (the same).
- CI (owner 2026-12-16, D-MIRROR): the walk database, the image build and the infrastructure scan read Docker Hub images through Google's free mirror (same digests), falling back to Docker Hub.

## 0.136.0 — 2026-12-18

Acorn's personal touch: a personal welcome, answers that fit the question and his own voice (owner, 2026-12-18, D-ACORN-WELCOME, D-ASSISTANT-CONTEXT).

- New (owner 2026-12-18): Acorn's first message greets the person by first name and carries the careful words (check the documents, how long questions are kept), with the wording rotating so it never reads the same twice; nothing sits under the Ask box any more. The first name is built into the page and never sent to the AI; days of remembrance stay plain.
- New: answers fit the question. "What is my balance?" opens with "Here's what I found on your account:", the figures and "I got this from your account records", with the documents folded behind "See more from the governing documents". "Tell me about assessments" leads with the documents, then what the budget sets, then a folded "See what you currently owe".
- New: Acorn answers "What's my payment method?" (autopay and any saved method, kind and last four only), "Do I get statements by email?" and "What's my lot number?"; when he can't look something up he says so plainly.
- New: quotes read word for word (the library keeps the documents as written and removes names and numbers only from what goes to the AI), so no "[removed]" inside a Declaration quote.
- New: Acorn's thinking lines and source lines are in his own first-person voice and rotate.
- Fixed: on an iPhone the keyboard no longer pushes the Acorn panel off the screen.
- Security (release review regression/reviews/release-01360.md, 0 high, 0 medium; 1 low and 1 info fixed): a bank another payer of the home saved is never called "your bank account" (worded as the Pay panel does), and the autopay line names "the card on file"; the budget card shows the next dues change whatever month it starts. Aikido PR 226: 1 medium fixed (no budget figure while owners aren't shown the budget), 1 answered.

## 0.135.0 — 2026-12-18

Startup costs: what board and committee members paid themselves before the association had a bank account is owed to them until repaid (owner, 2026-12-17, D-ADVANCES).

- New (owner 2026-12-17: "account for some startup costs, where the board might pay for things personally ahead of having a bank account created"): Claim an expense has a Startup cost box, ticked by default while the books have no bank account, and an optional period (first month and 1 to 60 months) for a cost such as an insurance premium or a year's web address, spread over its months as a prepaid cost.
- New: an approved claim is the expense in its month, owed to the member under the new fixed chart account 2150 Due to board and committee members, kept apart from 2100 Accounts payable; paying the member back clears 2150 with no second expense. Older approved claims keep 2100, so closed months never move.
- New: Reimbursements shows what the association owes each board and committee member (approved claims not yet paid, with their startup part) and the startup costs in all, paid back and still owed, with a Startup costs only filter; a member sees only their own.
- Owner's choice (2026-12-17): repayment only for now; giving up repayment (a donation) waits for the CPA.
- Security and accounting (release review regression/reviews/release-01350.md, 0 high, 1 medium and 1 low fixed; Aikido PR 225, 1 medium, the same as the low): a claim approved before the books had a start date and still owed on the start now enters 2150 the day after the start, so paying it back never lands as the expense; the payables aging and month-end package no longer list members' claims as vendor bills.

## 0.134.0 — 2026-12-18

Email for owners who chose email but have no portal login, and the board records an owner's request for email or mail (owner, 2026-12-17, D-NOLOGIN).

- New (owner 2026-12-17: "owners need to exist in the portal, whether they choose to create a login is their choice"): an owner who chose email gets monthly statements, generated letters and ARC decision notices at the email on file, with or without a login. Without a login the statement email has no My account, pay or profile links and says how to ask for an invitation.
- New (owner's card 2026-12-17, "Email only, no paper"): owners without a login who chose email get the voting notice by email, with how to sign up, get help or give a proxy, and their home is left out of the paper voting batch. Voting itself still needs a login.
- New (owner 2026-12-17: "the board should be able to elect to move them to email if they ask the board, but don't want an account"): Asked for email or mail on an owner's person page records the owner's request (date, how they asked, a note) and switches them to email or back to mail. One board member at Medium and Low security; a different board member at High, waiting in My items. Never for one's own household or someone with a login; the owner is emailed a confirmation. Records are append-only.
- Security (release review of the prepared work, 2 medium fixed): a board member changing an owner's Email on record while that owner (no login) chose email puts them back on mail and tells the earlier address, so moving them to email at the new address is a new request under the approval rule; approving a request refuses when the email on record changed after it was recorded, and the waiting request shows the address. The voting notice email is no longer sent silently: a home none of whose addresses took it gets the letter in a Paper mail batch of its own; an address with a hard bounce gets the letter instead; the notice is emailed once per opening.
- Security (lows): a generated letter is emailed to an owner without a login only when they chose email; the sole board member's own-household request is recorded as their own step; a recused board member is not offered Approve.
- Security (release review regression/reviews/release-01340.md, 0 high, 1 medium and 3 low fixed): the earlier email address hears of every change to the email on record, and the board member who set it in the last 30 days can't also move the owner to email there alone; the voting letters' batch is made before the emails and a mail outage sends every emailed home a letter; a waiting request leaves My items once the owner signs up; an email filled in by the register import or a merge never inherits an email choice. BUG-004 (low, older) queued for the catch-up release.
- Security (Aikido PR 224, 5 medium fixed): a statement email that fails for an owner without a login sends the statement by mail at once; a co-owner without a login who chose email gets the voting notice even when another owner has a login; preparing a vote's notices is locked per opening; a delivery request is checked again under the lock (a login linked or address changed meanwhile is refused); any failure after the notice email is sent falls back to letters. Round 2 (2 medium, 1 low fixed): the mailed fallback is the failed month's statement; a choice is never reset for someone who just signed up; resets are audited.
- Still to do (catch-up): the one-off statement send still links My account for owners without a login; the vote deadline-extension email still reaches only logins.

## 0.133.0 — 2026-12-18

Meetings are easier to run: one agenda numbered the same everywhere, a big Next button for the chair, and opening the live page is enough to vote (owner, 2026-12-17, D-ONE-AGENDA).

- New (owner 2026-12-17): one agenda. The live page, screen share, owners' page, workspace, packets and minutes number the items the same way; private items are grouped at the end as E1, E2 (board only; owners and the screen share see one executive session line). Up and Down move an item within its group. Lines typed in a board meeting's Agenda box become items (no motion); scheduled meetings' typed lines are turned into items once (governance 0051).
- New (owner 2026-12-17): every new board meeting starts with 1. Call to order and, when the previous board meeting's minutes are not approved yet, 2. Approve the minutes of that meeting, voted live; adopting it approves the version attached when the vote opened and publishes it.
- New (owner 2026-12-17): the chair's big Next button takes the next item, then offers to start the executive session, end it, and end the meeting. Tapping a private item during the open session offers "Start the executive session and take this item".
- Change (owner 2026-12-17): opening the live page is enough to vote; no "I'm here" tap, and the chair never checks people in. When a member's sign-in won't last to the planned end plus an hour, the page asks Confirm it's you as soon as they open it, before the start, never in the middle of the meeting (supersedes D-LIVE's I'm-here-to-vote rule).
- Change (owner 2026-12-17): votes open at the time in the notice; started early, the vote button is grey and says when votes open.
- Fix: an owner vote sent from a meeting reads "Sent to an owner vote" on every screen and in the minutes, never "Adopted (Resolution)"; the minutes keep tabled items under their number.
- Security (branch review regression/reviews/meetings-one-agenda-20261218.md, 0 high, 3 medium fixed; Aikido early pass, 2 medium and 2 low fixed): minutes changed during the vote are not approved by it; a check-in after a fresh check ends at most 6 hours after the check; tabled private items keep recusal in the old minutes; the previous minutes can't be voted before that meeting is held. BUG-006 (low) queued for the catch-up release.
- Security (release review regression/reviews/release-01330.md, 0 high, 1 medium and 5 low fixed; Aikido PR 223, 7 medium fixed): minutes written at a live meeting are approved only by the board's live vote, never by one member recording everyone's votes; a tabled private item made public later stays private in that meeting's minutes and rebuilt packets; the workspace lists agenda rows only for who may see the agenda; a typed motion can't pose as an owner vote; only typed lines that are a standard item are left out; minutes left on a canceled meeting move to the next one, and a meeting with a vote open can't be canceled; the previous minutes can't go by written consent; the owner packet no longer points to draft minutes.

## 0.132.0 — 2026-12-18

Acorn dresses for the day: a night cap late at night, holiday, season and community event looks, and he explains his look when asked; fixes from the whole-codebase security review (owner, 2026-12-18).

- New (owner 2026-12-18: "a little night cap for late nights, and maybe seasonal different looks"): from 10 PM to 6 AM community time Acorn wears a night cap; in the day he wears the look for the holiday or season (Christmas, New Year, MLK Day, Groundhog Day, Valentine's, Presidents' Day, St Patrick's, Easter, Earth Day, Arbor Day, Mother's and Father's Day, Memorial Day, Juneteenth, July 4, back to school, Labor Day, Halloween, Veterans Day, Thanksgiving, and the four seasons). Several looks for one day: one at random per visit, kept for the day. Every look stays inside the cream circle and keeps his hello, thinking and happy moves; reduced motion still stops everything. Answers never change; only the panel's greeting and his busy line do, and days of remembrance keep his usual words (D-ACORN-LOOKS).
- New (owner 2026-12-18: "Make community event ones"): the board can give a members' calendar event Acorn's look for its day (cook-out, yard sale, clean-up, National Night Out) on the New event form, seen only by people who may see the calendar; never on board or committee events. The annual owners' meeting day has his bow tie, and a new owner sees a welcome look in their first week (comms 0054).
- New (owner 2026-12-18): "Why do you look like that?" and the like are answered from today's look in his own words before any AI call, without using a question.
- New: the board turns the looks or the night cap off on the Features step (both on by default).
- Change (Aikido): an AI busy retry shares one overall deadline (one try's timeout plus 10 seconds).
- Security (whole-codebase review, regression/reviews/whole-codebase-20261218.md, 0 high, 2 medium fixed): a board, staff or sysadmin login re-confirms with a working passkey or authenticator app before adding or removing one (a new D168 fresh-check item), and every passkey or app added or removed is emailed to every address on file (M-1); Acorn's privacy filter also removes amounts without "$", lot numbers and account numbers before any AI request (M-2). Three lows are queued for the catch-up release.
- Security (Aikido PR 222 and the release review, regression/reviews/release-01320.md, 0 high, 1 medium fixed): making new recovery codes now asks the same fresh passkey or app check and emails every address; a passkey or app added from a phone-code session that no second board member confirmed never counts for these checks (and with only such methods, adding is refused); a trusted app counts when the only passkey is unconfirmed. Lows fixed: more lot-number forms scrubbed ("lot-12", "unit 7b", "lots 12-14"), section lists and rule numbers kept in questions and passages, "why does the tie go to the president under your bylaws?" goes to the documents instead of Acorn's look answer, no send-to-board link on a question about his look, and the welcome look only for a first home.

## 0.131.0 — 2026-12-18

Acorn: the help assistant gets a name and a face, a panel that scrolls with the question box pinned, friendly lines when it can't answer, a way to send a question to the board, and retries when the AI is busy (owner, 2026-12-18).

- New (owner 2026-12-18: "I like the one with the glasses, but add the leaf to the hat"): the help assistant is Acorn, a small acorn in round glasses holding a book, with an oak leaf on his cap. "Ask Acorn" on the floating button, the Help tile and its page; "Hi, I'm Acorn" in the panel; Acorn beside every answer. He waves hello when the panel opens, thinks while an answer is looked up and bounces once when it arrives; he never moves at rest and stays still with reduced motion. The answers, rules and "not legal advice or a board decision" note are unchanged (D-ACORN).
- Change (owner 2026-12-18): the conversation scrolls between the panel's header and the pinned question box; a new answer shows from its question, Latest returns to the newest after scrolling up, and the welcome card shrinks once the chat starts. A corner panel at most 70% tall on a computer; full screen on a phone, above the keyboard.
- New (owner 2026-12-18: "give it some fun responses when it can't answer"): friendly rotating lines when Acorn is busy, finds nothing, is asked something off topic or reaches the day's or month's limit, each ending with the next step; never about money owed, fines or legal matters.
- New (owner 2026-12-18: "If someone asks acorn why he looks like he does or has turkey feathers for example, he should answer"): the owners' guide has an About Acorn section (his glasses, book and oak leaf, and the outfits he wears for seasons and holidays), so Acorn answers questions about himself.
- New (owner 2026-12-18): "Send this question to the board" under each answer: the person edits the question, may include the conversation with Acorn (unticked, shown first) and sends it as their own Ask the board request; audited without the text (D-ASSISTANT-SEND).
- Change (owner 2026-12-18): a busy AI reply (429, 500, 503) is tried twice more, and for a -latest model once more on the pinned gemini-2.5-flash-lite (letter drafting is not retried); a busy failure hides Ask Acorn for 2 minutes instead of 15; every failed AI call keeps a reason code (no text) and System status shows the last failure; answers get a 4,096-token allowance (D-AI-RETRY).
- Fix: documents are cut at Article headings too, so the last item of an Article no longer runs into the next Article's heading; every library is rebuilt once.
- Fix: the help assistant's scrub test uses made-up values only, so the private-terms check on `main` passes again (0.130.0's tag was made by hand).
- Change (PR 216, owner 2026-12-18): the private-terms check on `main` denies only exact real values; terms that behave like formats are left out with a warning naming only their number.
- Security review (regression/reviews/release-01310.md): 1 medium and 6 low fixed before release: ended sessions (which hold the send-to-board conversation) are deleted daily; a blocked, cut-off or unreadable answer no longer hides Acorn for everyone; a titled Article heading no longer swallows the Section heading after it; an odd answer shape is a failure, not a crash; "try again in a minute" only when the AI is briefly down; plain words, never a playful line, for money, fine and legal questions; the send message is limited on the server.

## 0.130.0 — 2026-12-18

An AI help assistant that answers from the portal's own guides and governing documents and from the person's own records, never acting for them; AI usage counted with a monthly limit; closing checks exempt from the check fee (owner, 2026-12-17 and 2026-12-18).

- New (owner 2026-12-17): Ask a question (a floating button on every page, the Help page tile and its own page) answers "how do I" and "can I" questions only from the Help guides the person may read and the adopted governing documents, quoting the section word for word and linking to where the person acts. Every adopted document is searched whichever one the question names, and the newest amendment of a section wins. Never the internet: no tools and no search grounding; the portal copies the quotes from stored text and drops a summary the passages don't support. Off by default; switching it on needs a second board member (D-ASSISTANT).
- New: "my home" questions (balance, latest statement, my ARC requests, open requests, the next meeting): the AI only names the kind of question and the portal fills the answer from the person's own current account and their own ARC requests from their own ownership, with a link to the page. "Send me my statement" shows a download button the person taps themselves. Board members also get settings, approval rules (not the manager), ARC requests in progress (recused requests left out) and items waiting. Neighbor ratings come from published vendor reviews only, never as the association's recommendation. The assistant never performs an action.
- New: nothing identifiable goes to the AI provider: emails, phone numbers, amounts, community addresses, lot numbers and register names are removed before every request. Questions are kept without who asked, to the day only, for the board's "What people asked", and deleted after 30 days.
- New (owner 2026-12-17: "auto populate the synonym list"): the assistant learns the documents' words for everyday words once a day from unanswered questions, keeping only words found in the library; the board can stop any learned word (D-ASSISTANT-SYNONYMS).
- New (owner 2026-12-17): every AI request in the portal is counted (tokens and estimated cost, no text) on System status, with 10 questions a day and 60 a month per person and a $5 monthly limit on all AI; the board is emailed at 80% and 100%, and at 100% the assistant hides and the other AI features fall back to the manual way. Gemini is tested every 30 minutes from 7 a.m. to 10 p.m. only, skipped when a real request just worked; the button hides whenever the AI can't be used (D-AI-USAGE).
- Change (owner 2026-12-18, the 0.129.0 review's BUG-005): closing checks are exempt from the check payment fee: a check recorded on a former owner's closed account carries none, and a check the board moves onto one has its fee taken back.
- Security review (regression/reviews/help-assistant-20261217.md while building: 7 medium and 9 low, all fixed; regression/reviews/release-01300.md for the release: 8 low and 3 info, fixed): shorter forms of names, addresses and numbers removed; questions not tied to their asker (the per-person limit is now one counter a day, no time of day); approval rules kept from the manager; the library rebuilt when a document's scan finishes; amendments kept with their section; no synonym learning while the assistant is off and no capitalised word ever sent for it; tried words deleted with the questions; scans reserved by the page, not by their bytes; a check moved onto a former owner's account and back gets its fee back, and a check fee not charged for a closing check shows on the Activity log.
- Aikido (5 medium and 2 low before release, fixed): each AI request reserves its likely cost under one lock before it is sent, the library is rebuilt when the register changes, names that are everyday words are removed when written as names, labels and settings are scrubbed, switching the assistant off ends a waiting turn-on, no Gemini test once the month's allowance is used, and What people asked shows only the kept days.
- Aikido on the release (3 medium, fixed): only a former owner's account closed by a sale makes a check a closing check (a future buyer's account still pays the fee); a long PDF reserves every page and every AI reader sends its output cap, so the monthly AI limit covers the whole call; a word goes to the AI for synonyms only when two or more kept questions use it.

## 0.129.0 — 2026-12-17

Fees and fines in one place, each fee booked to its own account, and an optional convenience fee for paying by check (owner, 2026-12-17).

- New (owner 2026-12-17: "a central fees and fines capability"): Fees and fines (Budget and money, Finance overview) lists every charge an owner can be asked to pay besides the assessment: late fee, interest, returned check fee, mailing cost of collection notices, collection costs, resale certificate fee, credit card surcharge, check payment fee, paper statement fee, capital contribution, charge-backs and fines. Each row is read from the setting where it lives, with its amount, when it applies, who pays, its citation and whether it is charged now (and why not). Finance roles also see its income account, fund and budget line; board members who change rules get a link to the setting. Owners see the same schedule without the booking details. The portal never charges a fine (68 Pa.C.S. § 5302(a)(11)). A new resale certificate's item 3 (other fees payable by unit owners, § 5407(a)(3)) starts from the fees charged today (D-FEES).
- New (owner 2026-12-17): an optional check payment fee the board may set with its resolution (Online payments). While checks are accepted it is charged once for each check payment a person records, owners are told wherever they are told how to pay by check and on My account, and it is taken back if the bank returns the check.
- Change (owner 2026-12-17: "apply the most appropriate accounting practice"): the returned check fee has its own income account (4120 Returned check fees), the check payment fee 4130 Check payment fees and the paper statement fee 4920 Paper statement fees (they were other owner charges in 4910); months already closed keep the old account. Each fee may have its own budget income line, read before Other income; before the books start, Other income now also counts interest and collection costs. Interest on fees and on interest needs its citation to be switched on.
- Security review (regression/reviews/release-01290.md): 2 medium and 3 low fixed before release: a fee's own budget line never takes the charge-backs of closed months, fees and payments moved to another account by a sale keep their own account and a returned check still takes its fee back, reversing a check payment takes its fee back, a payment and its check fee are saved together, and taking back a fee from a month closed before its account moved books to the old account.
- Aikido (6 medium, fixed): the schedule and certificate item 3 show a fee as charged only when it really is (its citation recorded, a card cost above zero, the paper fee's first day reached); Help and My items name the check fee wherever they explain paying by check; a budget prepared from a historic one keeps each fee's own line; moving a check payment to another account moves its fee.

## 0.128.0 — 2026-12-17

The paper statement fee, collection letters by email to every owner, and phone-code homeowners no longer flagged as unable to sign in.

- New (owner 2026-12-17): the board may set a paper statement fee (Setup guide, Statements and notices; amount and first day each cite a board resolution; off until set). Only an owner on paper who asks on My profile for "a statement every month, even when I owe nothing" pays it, once per statement recorded mailed; a statement mailed because a home owes, to an owner who did not ask, is free. Notices, letters, announcements, voting notices and the annual board letter never carry a fee. Each charged statement says how to avoid it (statements by email); a fee with a future first day shows owners who asked a dismissable dashboard warning until it starts (D-PAPERFEE). Posted as an other charge for now; the fees and fines release gives it its own income account.
- Change (owner 2026-12-17: "hit from all angles"): every collection letter is also emailed to every owner email on file for the home, whether or not the owner has a login or chose email notices; the paper (and certified) letter stays the official one.
- Fix (owner report 2026-12-17): homeowners who sign in with phone codes are no longer listed as "can't sign in yet" on My items, show "MFA: codes by phone" on their person page, count as signed up on Invitations and the onboarding list, and are left out of the weekly "haven't signed up" nudge, only while phone codes are on, Twilio Verify is connected, their number works now and the pre-launch hold does not hold their codes. Board and staff logins still need a passkey or app.
- Security review (regression/reviews/release-01280.md): 2 medium and 4 low fixed before release: the fee goes on the account the statement was printed for and is never charged after a sale closes it, nobody pays for the monthly choice while the board mails every paper home, failed or test pieces and letters printed before the first day are never charged, and the collection email copy no longer says the owner chose email.

## 0.127.0 — 2026-12-17

Board pages draw in under a second (owner, 2026-12-17: yes to a speed-up release after the catch-up).

- Change: a board member's pages took about 2.8 seconds to draw on the 44-home demo against 0.14 for owners, almost all of it in the menu's "waiting for you" counts. Invoices waiting for approval now share one reading of the year's budget and books, an income statement reads the journal once and splits it by month, the ARC reviewer check reads the reviewers once, and the dashboard's visit note no longer makes the page read its figures twice. A board member's My items drops from about 1,900 reads and 2.7 s to about 500 and 0.7 s; the treasurer's dashboard from 2.7 s to 0.9 s. The counts and items are unchanged, each person still sees only what they may see, and a count still drops the moment its step is taken (D-SPEED-NAV).

## 0.126.0 — 2026-12-17

The catch-up release: polish and the low findings queued from reviews, the full check and the first weekly scan (owner, 2026-12-16: ship functionality fast, polish in a catch-up release).

- New: every button that sends a form greys out, shows a spinner and takes one press; after 2.5 seconds it says it is still working; download buttons come back by themselves (D-WORKING, owner 2026-12-17: "anything that would make the user think they didn't do something").
- New: every HTML email uses the new bold theme: the brand header with the association's name from the community settings (the short name on a phone), facts lined up label beside value, one main button, a footer saying why the person got it; the plain text is unchanged (D-EMAIL-THEME).
- Fix (nightly walk 2026-12-17): the invoice page's "Spent so far" note wraps inside the Before you approve card.
- Fix (weekly scan): static files no longer allow any site to read them, and pages and files say they are for this site only (Cross-Origin-Resource-Policy; Cross-Origin-Embedder-Policy on pages without Clarity) (D-SCAN-HEADERS).
- Fix (full check 2026-12-17): a refused budget restatement shown again no longer makes expense categories; board-typed project-type names are escaped in the ARC permits help; the recovery-shortening notice says a second board member must agree only when the Approval rules ask for one; a test no longer fails on a local database whose password equals its user name.
- Fix (0.122.0 review): an agreed note on a closed month's difference is not asked again at every later close while the same difference stands (the same accounts moved by the same amounts); the closed-months check writes nothing when the close page is viewed and reads the books once per page; the outside heartbeat ping resolves its host once and connects only to a checked public address.
- Change (owner 2026-12-17): Dependabot no longer proposes Python minor or major jumps for the image base (it stays on 3.13 until the Django 6.2 LTS upgrade; digests and patches still arrive).
- Change (tooling, owner 2026-12-16): a change to the walk's own tools runs every flow; CI pulls the Postgres image through Google's free Docker Hub mirror (Docker Hub when the mirror has no copy); the weekly run posts its failing tests as one notice; flaky flows stay on the morning list; a repository variable (`PINS_ON_PC`) can send this repository's own workflow-changing pull requests to the PC while GitHub's runners are blocked; every server script passes shellcheck 0.12 (SC2337: no `| grep -q` under pipefail; a command that fails still never counts as a match).

## 0.125.1 — 2026-12-17

The weekly full check runs to the end again, and the overdue one is logged (owner, 2026-12-17: "21 days for now, run check tonight").

- Fix: the hourly record chain seal reads every table's keys and columns in three queries instead of three per table, and skips tables with nothing new since the last seal. The same tables are sealed with the same chain; an hourly seal with nothing new drops from about 2.8 seconds to under 0.1. The 18-month simulation, which runs the hourly seal 24 times a simulated day, no longer runs out of time.
- Fix: the weekly full check removes the walk's made-up upload files (flow-files) before it saves its results, so the results are kept; they are kept three days instead of one, and the simulation stage may run five hours. GitHub often starts the Sunday run many hours late, so the review of its results moved to Monday morning.
- Fix: opening a file attached to an email in the association inbox is now in the audit log, like every other private file, and the file is sent private, never cached and sandboxed (2026-12-17 full check, SEC-001 medium).
- Fix: the simulation's check that a resale certificate for a home in collections states its balance reads the certificate's own wording (assessments due, other charges due beside them, any account credit); it still looked for wording changed in 0.89.0. The certificate itself was right.
- Fix: the weekly security scan (ZAP and Nuclei, new in 0.124.0) runs its scanners from script files with plain arguments, and ZAP gets a home folder it can write, so Sunday's scan completes (a run by hand on the fix is green).
- Change: a full check is due again 14 days after the last one (21 was for one night, until tonight's overdue full check was logged).
- Full check logged on 0.121.0 (regression and walkthrough reports linked in RUNS.md and WALKTHROUGHS.md); its findings go in the next releases.

## 0.125.0 — 2026-12-17

The tax worksheet says which federal return the association files (owner, 2026-12-16).

- New: the Tax worksheet opens with "Files Form 1120-H" and whether this year's tests allow it. The form is a setting (Settings, Books and close: "Federal tax return the association files"), Form 1120-H unless the board records Form 1120; the board's recorded choice shows its minute beside it. A warning appears only when a test fails, saying to file Form 1120 that year.
- New: the 85% test (at least 85% of the lots are for homes, Treas. Reg. § 1.528-4(c)) beside the 60% and 90% tests, on the page, the PDF and CSV, and the year-close checks. Every lot counts as a home unless listed in "Lots not for residences".
- Change: the Form 1120 comparison is a fold-out under the worksheet, open only in a year when a test fails.
- New: every worksheet figure names its box or line on the 2026 Form 1120-H (Box A to D, lines 2 to 22), on the page, the PDF and CSV, with a link to the IRS's fillable form, so the figures can be copied straight onto it.
- Security review (0 high, 0 medium; 3 low and 5 info fixed, 1 low accepted): "Lots not for residences" takes only lot numbers (a stray character could stop the worksheet loading; ranges were silently ignored), a share just under 85% no longer reads "85%", the heading names no form in a year a test fails, a board that files Form 1120 gets no Form 1120-H items at year close, and the CSV carries the form link. PR review (Aikido): a value of only commas or spaces in "Lots not for residences" is refused, and a board that records Form 1120 sees Form 1120 on the worksheet downloads, the governance calendar and the Finance overview. Accepted: an earlier year's worksheet reads today's form choice (regression/reviews/release-01250.md).
## 0.124.0 — 2026-12-17

Free security tools (owner, 2026-12-16: free only, no time added to a release).

- New: zizmor checks the repository's GitHub workflows for security mistakes on every pull request (in the lint job, under a second) and in the local checks.
- Fix (zizmor's first run): the private-terms check gets only the one secret it reads instead of every secret; the page crawl and the weekly full check install the browser package from the committed lock file; Dependabot waits 7 days after a new version is published before proposing it (security updates still come at once).
- New: a weekly outside scan on Sundays after the night's walk: OWASP ZAP's baseline scan (signed out and signed in as a board member) and Nuclei against a throwaway copy of the portal with the demo community, on the walk's runner. Nothing touches the test site, production or Cloudflare. The run's summary lists findings by risk with page paths only; it turns red on a high or critical finding.
- New: SECURITY.md tells people how to report a security problem privately.
- Fix (owner 2026-12-16): the setup wizard's capital contribution help examples cite Declaration § 8.7 ($200.00, collected from each buyer at settlement to start the reserve) instead of § 8.12, which is Interest and Charges.

## 0.123.0 — 2026-12-17

Meeting attendance by home, the attendance log, and joining online through the portal (owner, 2026-12-16: "show and log all the people that signed in and their property", and "the link is a proxy link through our portal that has them log in").

- New: the check-in and live pages show each attendee's name, the first line of their address in small text, and "X of Y homes represented"; lists keep their own scroll with a name filter. Owners see only their own status, I'm leaving and the homes count; the screen share shows counts only.
- New: an append-only attendance log (joined and left, how, in the room or online, phone or computer, role and homes on the day; never IP addresses, browser or location), read by the board and manager as a PDF or spreadsheet beside the minutes.
- New: meetings say In person, Online or Both and pick a saved meeting place (a street address entered once). Notices, paper notices, calendar files and pages carry the portal's "Join the online meeting" page, never the video link: it signs the person in, logs them and opens the video link in a new window (D-JOIN, replaces D49's amendment).
- Change: having the live meeting's page open counts as present (a page quiet for 10 minutes is logged as left); presence by any route counts toward the quorum and still counts after leaving; the chair's Not present takes someone out.
- Change: the QR code shows only on the screen share ("Check in") and checks in by itself after sign-in; the chair's page is now Attendance. "I'm in the room" shows only for a meeting with a place.
- Fix: the walk's reimbursement flow dates its claim and check in the community's time zone (after 7 PM Eastern, today in UTC is tomorrow there and was refused); the Board agenda's query budget counts the Forms 1099 topic that comes due from December 17.
- Migrations governance 0048 and 0049.

## 0.122.0 — 2026-12-17

Finance fix 2: closed months never change, the statements show each fund, and refunds, the allowance and owner balances follow standard practice (owner, 2026-12-16: "fix all of them" for the finance review; F11 left as is, F12 waits for the CPA).

- Change: a closed month's figures are kept when it closes, and the next close is blocked if they would read differently (F7). Changing which account an income or expense line posts to applies from the first open day; a balance sheet account can't change once a month is closed. Renaming an account in the chart is not a change.
- Change: Financial statements show revenues, expenses and changes in fund balances with Operating fund, Reserve fund and Total columns, "Excess (deficiency) of revenues over expenses", transfers between funds and each fund's balance at the beginning and end of the period; the PDF and CSV match (F8).
- Change: Accounting setup's groups put credits and recovered bad debt with income and bad debt with costs; 3100 is "Surplus credited to owners" (F9).
- Change: a refund from a vendor is coded back to the expense it refunds, chosen each time (never by a rule), not booked as income; coding a line to Adjustments needs a note (F10).
- New: an optional year-end allowance for uncollectible assessments: the close of the year's last month and the year close suggest the balances more than 90 days old, and a board member proposes the adjusting entry for another to approve (F13).
- Fix: homes owing are counted per ownership account, not per home (F14); investments bought before the books started open as an asset in their fund (F15).
- Migration ledger 0079.

## 0.121.0 — 2026-12-16

Finance fix 1: the chart of accounts and the budget use one list, and money one fund owes the other is shown as owed, not as fund balance (owner, 2026-12-16: "I'd expect them to be the same", and "Yes, fix all of them" for the finance review).

- Change: a budget line's Category list is the chart of accounts' expense accounts, by number, under their headings (5000 Operating expenses, 6000 Fees, taxes and adjustments); picking an account with no expense line yet makes one. Income lines name the account they read.
- Change: the reserve contribution is a transfer between funds (3900), never an expense. 1960 Due from the operating fund, 2960 Due to the reserve fund, 1970 Due from the reserve fund and 2970 Due to the operating fund are standard accounts on every chart. A one-time update retires the old "RESERVE Reserve contribution" expense line (it no longer shows under Needs a number) and moves draft budgets' lines on it to the one reserve contribution line.
- Change: when one fund holds the other's money (a reserve special assessment collected into operating, the contribution held until the annual transfer), the books show it as due to / due from in each fund. The balance sheet adds an All funds table whose totals leave those amounts out.
- Change: the reserve is reported as its fund balance, with the cash in its own accounts beneath, on the Finance overview, the resale certificate and percent funded.
- Change: the November sweep measures the operating fund balance: cash plus what homes owe, less bills approved but not yet paid and prepayments. It moves reserve money operating holds to the reserve, whatever the target, as far as cash allows.
- Change: one budget versus actual from the books everywhere: each account counted once, the reserve contribution line's actual is the contribution set aside (other transfers on their own row), every income account maps to a budget source, and interest the reserve earns stays out of operating's other income.
- Fix: accounts with a job of their own (the books' own, owner ledger, loans between funds) can no longer be merged into another account.
- Fix: the books read the association's bank accounts once per statement instead of once per line, so pages that build statements (the resale certificate, Finance overview) are several times faster.

## 0.120.2 — 2026-12-16

Releases are no longer held up by cosmetic findings (owner, 2026-12-16: "when we find a low severity issue, such as cut-off text or non-functional issues, can we let the test pass, and build the fix into a future release?").

- Change: in a pull request's walk, a problem with how a page looks (cut-off text, spacing, alignment, wrapping, sizes, label wording) is a low finding. It no longer fails the merge check; the run lists it in a notice, the next morning's list keeps it until it is fixed, and the next release fixes it. Anything about what a page or flow does (errors, downloads, who sees what, a flow that does not finish) still stops the merge (D-WALK-LOWS).
- Change: a release's walk no longer crawls pages; it runs only the multi-person flows its changes touch (and the guide checks). Every page is still crawled every night on main, and what that finds goes on the morning list (owner, 2026-12-16). Measured: the release walk drops from 30-58 minutes to about 10.
- Change: a multi-person flow that fails in the walk is tried once more on its own before it counts (at most three flows; more failures than that is not a flake). One that passes the second time is listed as flaky and stays on the morning list until its cause is fixed; one that fails again stops the merge as before.
- Change: the weekly full CI run on main (Sundays) gets a script that lists its failing tests in one notice for the Monday release check, so they are fixed in the next release (owner, 2026-12-16: weekly, not nightly, so no release waits behind it); the CI step that runs it comes with the next release that changes workflows, so this release's CI could run on Bruce. It had been red since 2026-11-29 on one test that read the weekly run's own simulation setting; that test is fixed.
- Change (release steps, owner 2026-12-16): releases no longer wait for the owner's screenshot review. Screenshots are sent only for meaningful visual changes, with or after the merge, and tweaks go into a later catch-up release.
- Change (release steps, owner 2026-12-16): when Aikido comments on a release that has just been marked ready, the release goes back to draft and its CI run is cancelled, all the comments are fixed in one push, and then it is marked ready again, so the full CI runs once. After that first round, only a real security issue or a genuine medium-or-higher weakness holds the merge; low-risk and hardening comments go to the catch-up release.
- Expected time: nothing added to a clean walk; about 5 to 15 minutes saved on every release from the shorter walk, about 1 to 1.5 hours saved whenever a cosmetic finding would have meant another full CI round, and 35 to 60 minutes per flaky flow.

## 0.120.1 — 2026-12-16

Test fix only: the test suite no longer fails when a run crosses midnight in the community's time zone (owner, 2026-12-16; 0.115.0's CI failed that way at 05:00 UTC and held up the night's releases). Nothing on screen changes and nothing needs doing.

- Fix: a test that starts in the last half hour before midnight now runs on that day throughout (it read one day before midnight and another after).
- Fix: the persona world and the demo seed are built on one day, and their tests run on that day after midnight (the sale "30 days ago" and a check issued "today" moved by a day).
- Fix: the co-owner deed test reads its date once.

## 0.120.0 — 2026-12-16

A single board member can do all of setup alone (owner, 2026-12-16: "the home owners import needs to allow the single member to import themselves as well"; "the setup mode needs to allow a single board member to do everything, and not have to wait for other board members").

- Fix: the only board member's own home in Import homes and owners. Before, it was imported only if their passkey or app check was still fresh when they opened the check page; once the check had lapsed, the home was quietly marked "Lists you: left for another board member" and skipped. Now it is always planned like any other home (its owners, collection stage and emails), shown as "Your home: you confirm it's you when you import", and Import asks for the passkey or app first, then records it as approved alone. With a second board member, one's own home is still left for them (D65).
- Change: five steps that needed another board member even in setup mode can now be done alone, after a passkey or app check, in initial setup mode or by the only board member: approving the Annual Board Letter you sent, a committee's sender name you proposed, counting petty cash as its custodian, deciding an owner or contacts change you asked for (for the only board member, also one that removes or renames them; a request that adds them still goes to another board member), and correcting an opening balance with no 24-hour notice. Each is recorded and shown to the next board member, as before.
- Unchanged (owner's choice): setup mode still refuses anything that moves real money (live payment keys, a live bank connection, real automatic charges and checks). Also unchanged: an owner's account recovery wait, the owners' vote on a special assessment (Declaration § 8.6), no board seat for oneself, and two people to reopen setup mode after it ends.

## 0.119.1 — 2026-12-16

Fix only: the release checks of 0.119.0.

- Fix: a made-up test address in the heartbeat tests looked like a private value to the repository's privacy check, which held back the 0.119.0 release. It is now a plain made-up address. Nothing in the portal changes; 0.119.0's notes below apply.

## 0.119.0 — 2026-12-16

The portal on oakcreekhoa.com: the edge plan, a guided address change and the passkey buttons (owner, 2026-12-16).

- Change: production moved from prod.oakcreekhoa.com to oakcreekhoa.com (www and the old address send visitors there with a permanent redirect, keeping the page). The repository's Cloudflare plan now describes the zone as it runs: SSL Full (strict) by default, probes for any `.php` page refused, a one-click browser check for a sign-in whose password is in known leaks (Cloudflare's leaked-password detection), AI crawlers blocked, continuous script monitoring on (report-only: it lists the scripts the pages load and never blocks one), the country check on every portal host, and an old address answered with a redirect (D156 addendum). `apply.py --check` finds no drift.
- New: a guided way to change the web address of an installed portal. It asks for the new address and whether the old one keeps working, changes only the address settings, recreates the web server and the worker, and checks the site answers at the new address and the worker stays up, putting the old settings back if not. The setup guide's server step shows the address emailed links use.
- New: Outside heartbeat on Keys and connections (sysadmins): paste a Checkly heartbeat URL and the portal pings it every 5 minutes, so Checkly emails you if the server or its background worker stops. Last ping on the same page shows whether pings get through. Set the Checkly monitor to a period of 5 minutes and a grace of 10 minutes.
- Action needed (after installing, only if your portal moved address): passkeys belong to the address they were made on. Sign in once with your authenticator app or a recovery code and add a new passkey under Sign-in and security.
- Security review (0 high, 0 medium; 3 low and 3 info fixed, 2 low accepted): the address change rolls back on a failed restart too, removes its copy of the server settings on every exit and checks the new address reaches the portal through Cloudflare first; the AI crawler setting leaves every other bot setting as it was. Accepted: while the old address is still allowed, only Cloudflare's redirect keeps the operations area there behind its extra sign-in, so run the address change again without the old address once the redirect works; the production run gives the test site the country check only (regression/reviews/release-01190.md).
- Fix (PR review, Aikido): the Cloudflare token list in the sysadmin guide now names Page Shield: Edit and Bot Management: Edit, and an apply run with any line it could not read ends with a warning instead of success.
- Fix: on Passkeys, Edit and Remove are two separate buttons instead of one underlined line that read as a single link; Add a passkey is a button too. Other sign-in pages built on the same parts (confirm it's you, its alternative options) show buttons set apart the same way.

## 0.118.0 — 2026-12-16

Fixes for the security scan's verified logic findings (Aikido AI scan, 64 findings checked one by one; owner's choices 2026-12-16). None was reachable by an outsider.

- Fix: a paper statement prepared before a sale keeps the account it was made for, and never prints the buyer's account to the seller. A neighbor acknowledgment made on the closing day belongs to the owner of that moment, not the whole day; ballots the same.
- Fix: a board member can no longer edit, withdraw, remove, sign or send their own matter's agenda item; when the office named for approving a reversal, an owner credit or a charge reversal is recused or hasn't acted, the board permissions' fallback (D170) lets the rest of the board finish it, so the request is never stranded (a member still can't approve one on their own home). A written consent and a meeting vote on the same item can't both be open.
- Fix: the Inbox re-checks a message under its lock before adding it to a thread, and "Email checked" now also needs the sender's authentication. The participant list no longer names homeowners added while a thread was anonymous. Members held back by the elevation guard no longer get role mail (action items, test-system copies).
- Fix: e-signature envelopes follow the document library's rules for recused members; Sends hides owner notices and their letters about a member's own home, and fails closed.
- Change (owner): phone sign-in codes are refused unless every line check (line type, SIM change, number reassigned) answers; the Keys and connections test names each check. A board-only governing document stops a resale certificate. Changing the automatic payment schedule or taking installments out is locked after a recovery, like cancelling; the recovery lock may now be set up to 30 days. Neighbors never see township permit papers. A held letter for a home sold meanwhile is re-addressed to the new owners if it is a notice, and left out otherwise. A surplus distribution approved by a recipient who proposed it needs a second approver, even when the rule is set to one. Minutes settled as "corrected" after a disputed phone vote wait for the chair's correction; "approve at the next meeting" is approved only once a later board meeting has been held or run live. The conflict-of-interest item names members without a login. The letter privacy check also catches one-word and legal names. A member whose own matter an item is sees only its title in the live meeting and in the minutes under review, and the draft and executive-session minutes filed in the library are withheld from them.
- Fix: an agenda item's description shows as paragraphs again (since 0.111 it showed "<p>" as text). Turning on official notices for another email asks a phone-code login to confirm it's them, then comes back.
- Security review (0 high, 4 medium fixed): see regression/reviews/release-01180.md. Migrations accounts 0018, payments 0010, governance 0047.
- Hardening: a code check Twilio refuses counts toward the wrong-code limit; per-person and per-address locks on phone code checks; each sign-in number keeps its own verified date; a Stripe charge the books never recorded is tied to its checkout's home; the update refuses a release tag that moved; record merges, rule edits, demo approvals, key decisions, interfund transfers, check clearing, legal holds and sole-board records re-check under their locks.
## 0.117.0 — 2026-12-16

Security fixes from the Aikido scan (owner, 2026-12-16). Nothing on screen changes.

- Fix: forgot password: the passkey or authenticator step after the emailed link now allows 5 tries an hour per login (20 per client); over that it waits and the attempt is audited.
- Fix: the Dependabot auto-merge job runs only for a pull request from Dependabot's own branch in this repository, never a fork's run (the repository is public). No CI time change.
- Fix: dependency upgrades: cryptography 51.0.1, pyhanko-certvalidator 0.33.1, pypdf 7.4.0.
- Change: HSTS is also sent by Cloudflare's edge (a year, no subdomains), so its own sign-in and redirect answers carry it; the edge plan (`infra/cloudflare`) now expects it on.
- Fix: the regression tools pass the authenticator command its secret as an argument, never through a shell.
- Change: the edge plan's country check (`--country-allow US`) is now a one-click browser check on the sign-in, reset, recovery, invitation and registration pages and the vendor form only, never a block and never other pages.

## 0.116.0 — 2026-12-15

The board may choose not to send a year's Annual Board Letter (owner, 2026-12-15).

- New: **Not sending a letter this year?** on the Annual Board Letter page, and on a started letter's page: a board member picks the year and gives a reason (seen by the board only). The letter is the board's choice; neither the Declaration nor the Act requires it. My items and Decisions waiting for you then stop asking anyone to write, approve or sign that year's letter. A letter already started keeps its work but can't change or be signed; **Send it after all** brings it back where it was. A published letter can't be skipped. The choice is kept as a record and audited without the reason (D-LETTER-SKIP).
- Security review (0 high, 0 medium; 2 low and 1 info fixed): a skip and a step on the letter (drafting, sending, approving, signing) (and every other edit to it) now check each other under the letter's lock, so a skip that lands mid-step stops it; a skipped letter's page shows "Not sending this year" instead of a next step (regression/reviews/release-01160.md).

## 0.115.0 — 2026-12-15

Three features in one release (owner, 2026-12-15): the budget's monthly assessment, auto-pay cost cards, and charges from before a home's owners.

### Budget: monthly assessment and restatement

The budget proposes the monthly assessment, one reserve contribution line, and the homeowners' amount changes only by a board resolution (owner, 2026-12-15).

- New: **Monthly assessment** card at the top of the budget page: the amount in effect, changes already scheduled (cancel them there too), what an adopted budget set, and on a draft **Propose assessment amount**, the monthly amount per home the draft is modeled on (today's amount by default when it covers the costs; never below what operating costs need). It replaces the "Keep today's amount" box (D-PROPOSE-AMOUNT).
- Change: a budget has **one reserve contribution line**, the rest of the assessment (income less operating expenses). It is never typed and moves only with the proposed amount; drafts with two lines are folded into one with the same total (migration ledger 0077). Start next year's budget turns a reserve plan contribution into a proposed amount that covers it.
- Change: **Send for board approval** proposes the budget and the amount together: the motion names it ("and sets the monthly assessment at $67.00 per home from January 2028 (now $45.00)", or "and keeps ..."). Adopting schedules it as before.
- Change: **the monthly amount changes only by a board resolution adopting or restating a budget**, since it changes the budget's income and reserve contribution too (owner, 2026-12-15). Community settings shows the amount and its schedule with a link to Restate budget, but no longer changes or cancels it; the first amount in setup is the only one typed there.
- New: **Restate budget** opens every line as the draft's editor does (a year spread evenly, or month by month). Months that have begun are locked as budgeted, with each month's actual beside them, and a restatement takes effect next month or later. **Monthly assessment per home** and **Homes expected to pay** set the assessment income from the effective month (amount x homes, never typed); a new amount is charged to owners from that month; the reserve contribution is the rest, so the budget still balances. The restatement's resolution and the yearly cap apply.
- New: the draft's Monthly assessment card has **Homes expected to pay** (every home by default); the assessment income is the amount x those homes x 12 months.
- Change: a change typed on Community settings before this release, for a month still to come, is **held** and never applies; the board cancels it to clear it (owner chose, 2026-12-15).
- Fix (security review): drafts keep the monthly amount they were drafted on when upgrading; adopting a draft that keeps today's amount schedules exactly that amount, never one rounded up; a held change lapses once its month begins; the audit log names the resolution with each scheduled or cancelled amount; the budget motion says the amount starts in its month or the month after adoption if later; clearing the proposed amount always means today's amount again.
- Migration ledger 0077.

### Payment screens

Payment screens: auto-pay cost cards and a tidier One-time payment (owner, 2026-12-15).

- Auto-pay set-up (monthly and annual) shows three cost cards like One-time payment: Bank account, Debit card and Credit card, each with the amount, any surcharge, the HOA's processing cost (when shown to payers), one Cheapest badge and its own Set up button; side by side on a wide screen, one above another on a phone. The radio buttons and Continue to Stripe are gone. Debit and credit both open Stripe's card page; the surcharge follows the card Stripe reports, as before.
- One-time payment's first step: one line says where the account stands (balance due, or the credit and how much can be paid ahead), then a short amount box with one hint, the fee note and "Next: choose how to pay". The saved bank is no longer named on this step (it read as the payment method); the next step still offers it with Remove.
- One-time payment's "Choose how to pay" cards sit side by side too (one above another on a phone), so all three options look the same; HOA costs stand out on their own line in bold; the "Save this bank for future payments" box is gone: a bank payment always remembers the bank (nothing extra on the Bank card), and the next payment offers it with Remove.
- Pages payers see no longer name the payment provider: "a secure payment page", "the payment provider" (board pages still name it).
- Getting started: "Pay ... automatically" no longer says "(optional)".
- Restart the server: the When choice uses the standard choice rows.
- Fix (PR review): annual auto-pay cards show the yearly amount for the month selected, the same figure the authorization names; choosing a month whose year differs returns to the cards with that month's amounts before anything is set up.

## 0.114.0 — 2026-12-15

Four pages the owner found hard to use reworked, and Upload a statement on Reconcile (owner, 2026-12-15).

- New: every long pick-several list (documents on a board agenda item, the library documents on a meeting, the people on a thread) is a search box: type part of a title or name, choose with the mouse or the arrow keys and Enter, and the choices show as chips with a remove button. Agenda documents are listed newest first with their folder and date. Without scripts the ordinary list still works (D-PICKER).
- Change: a draft survey reads top to bottom in one column: Details, Questions (each question's Up, Down and Remove beside it, its edit panel under it, Add a question in the same card), Documents, then Open the survey last. A draft vote and election show Open voting after the documents. Adding documents is two aligned rows ("Link a library document", "Upload a file"), and the help says "when the survey opens" on a survey (D-REWORK).
- Change: What to bring: the requested items and Also bringing share one column grid (Item, Requested, Quantity, Person): one row per item with what is still needed, then one row per person; Change item opens over the row. On a phone each item is two lines, quantities right-aligned beside each name (owner's phone screenshot).
- Change: the Annual Board Letter's facts sheet is one table across the page, grouped by section: the fact, its value to edit, Leave out, and where it came from; facts the portal cannot give (not in the imported history, not kept) are muted notes, not boxes. The signer and approval sit above it and Approve, Save and Compute again in one button row under it. A list fact no longer shows template code in its box.
- New: **Upload a statement** on Reconcile and on Find the difference: upload the bank's statement (CSV, Excel, OFX or QFX; PDF when the AI reader is set up), check the preview and come back to the reconciliation. Statement uploads no longer need the Bank feed switch; the Bank feed page and bank connections still do.
- Security review (0 high, 0 medium; 2 low fixed, 1 low accepted): a fact the records cannot give can still be typed (Enter it); an upload from Find the difference comes back there, a discarded one too; a PDF statement uploaded with Bank feed off is read by Gemini when its key is set, as the form says (accepted; regression/reviews/release-01140.md).
- Walk: four new layout rules from these reports (long pick-several lists are searchable; cards stacked in one column share its width; no text is cut off inside a narrow box; no side column runs far longer than the page beside it), each with its report in the reported-layouts corpus. 33 page-specific spacing rules no page used any more removed. What the new rules found on older pages is fixed: on the Bank feed page the matching lists take the wide column and the accounts and statement import sit beside them (on a phone they still come first), and the name box under the chart of accounts' Needs a number is wide enough for the name.

## 0.113.0 — 2026-12-15

Faster releases: the whole layout walk runs overnight, and a release walks only what it changes (owner, 2026-12-15).

- Change: a pull request's walk covers only the pages and flows it changes (the pages of the views and templates it touches, for every role on desktop and phone; the flows that open them; every role's home page when shared styles or parts change; no walk when nothing people see changed). It stops a release only for a problem the release brings: a check that passed in last night's whole walk of main and fails now. Problems already on main go on the morning list instead (D-WALK-NIGHTLY).
- Change: the whole walk (every role, page, state and flow, about 90 minutes) runs nightly on main on the owner's PC at 1:30 AM Eastern, no longer during the day: GitHub was starting the scheduled walk hours late, beside the day's releases. CI's weekly run on main no longer walks.
- New: the morning list: after each night's walk, the failing checks grouped by page, new since the night before first, then still failing, then fixed, in the run's summary and as a notice the morning summary reads.
- Expected: pull request CI back to about 40-45 minutes (from 65-95).

## 0.112.0 — 2026-12-15

Close the imported history in one go (owner, 2026-12-15).

- **Close the history** (D-HISTORY-CLOSE): Month and year close → Imported history → Close the history. The page shows the three steps (import the history, start the books where it ends, close it) and closes every month of the history before the portal's books start, through the month the board picks (the last one by default), and every fiscal year wholly inside that range at once, each as "Closed with the history (outside the portal)", without the month-end checks. The portal's own months still close on Month and year close with their checks. One board member asks and a different board member confirms (approval rule "Close every month and year of the imported history at once", with a fresh check; in initial setup mode one completes it alone); audited, the board emailed, My items for the other board members.
- Closed history is reference only: nothing is posted or backdated into it, a historic import that adds or changes a figure in a closed month or year is refused, a correction there cannot be accepted, and the books' start no longer moves. A month closed with the history shows that, not the checks.
- Historic data links to Close the history; fiscal years closed with the history are listed on Month and year close.
## 0.111.0 — 2026-12-15

The budget's reserve contribution held in operating until the sweep, and a sweep the board may restate at any time (owner, 2026-12-15).

- Change: the budget's reserve contribution is no longer expected as a monthly transfer. The day after each month ends it is recorded as due to the reserve (operating's "Due to the reserve fund", the reserve's "Due from the operating fund") while the cash stays in the operating account, so unexpected operating bills can still be paid; it counts toward the reserve target only once the sweep's transfer reaches the reserve account. The Reserve page shows what is held and warns when operating is using the reserve's money; the month close checks the month was recorded instead of a transfer; the cash-flow forecast moves it in the sweep month (D-RESERVE-DUE).
- Change: the reserve target caps the sweep. If the reserve has no room, the held contribution is released by the sweep resolution, which says it re-designates money the budget showed as reserve contribution, and is credited to owners with the rest (Declaration § 8.10).
- New: the board may restate the sweep at any time of year (Reserve page → Restate the sweep now). A restatement counts the earlier sweep's transfer still on its way and its owner credit still awaiting approval first, so nothing moves or is credited twice; an earlier sweep not yet adopted is replaced. The reserve target and operating minimum may be put in force at once or from next year.
- New: the November sweep is a line on the base operational calendar (Calendar → plan the year), with a note that the board may restate it.
- Change: on a board agenda item the sweep's working (and any description that lists figures) reads as a table of amounts (owner, 2026-12-15).
- Security review (0 high, 2 medium fixed): only money that left the operating account pays what it owes the reserve; what is due moves before the operating minimum is tested; adoption works the sweep out again on today's money, release included; only a later sweep of the same year still before the board replaces an earlier one (regression/reviews/release-01110.md).
- Migration ledger 0075.
## 0.110.0 — 2026-12-15

Email and paper mail told apart everywhere, and layout checks that catch the kinds of problem the owner kept reporting before screenshots reach him (owner, 2026-12-14).

- Change: email shows an @ and paper mail a stamped envelope with address lines, portal-wide; messages (Inbox, Ask the board, committee topics) show a speech bubble and sending a notice a paper plane. The old envelope that meant both is gone (D-MAIL-ICONS).
- Change: buttons and pages say "Send by paper mail" and "Pre-launch message hold" (the hold also stops emails and texts).
- New (checks): the walk checks every page it opens, at desktop and phone width, for twelve problems taken from the owner's reports: words broken letter by letter in a squeezed column, side-by-side fields whose boxes don't line up, a tinted strip running to one edge only, program names on screen, the same button twice, ragged rows of buttons, labels going two ways in one form, a heading crowding the box above, a table column squeezed into a tall strip, an icon that draws nothing, buttons side by side that touch, and a section that opens without showing a + or arrow. A button now needs 16 px from the next section (was 8 px); like tables line up their columns across the whole page.
- New (checks): every report has a small reproduction in `regression/tests/test_reported_layouts.py` that must be caught, with its fix that must pass; the multi-person flows run the same layout checks after every step; the walk opens up to 3 different records per page type (last, middle, first), skipping ones that look the same.
- New (checks): page-specific spacing in `static/css/site.css` is frozen at its current count and may only shrink; templates carry no inline layout styles (`core/tests/test_layout_one_offs.py`); `docs/claude/ui-review.md` holds the checklist built from the owner's feedback, gone through before any screenshot reaches him (D-WALK-GATE).
- New (CI): a pull request that changes pages, styles or the walk runs the walk on the owner's PC (the nightly walk's runner, owner 2026-12-15) whenever its tests run there, and any layout failure (or a new failure against the baseline) stops the release.
- Change (speed): the walk serves pages from several server workers, crawls desktop and phone together and runs the flows in parallel lanes on copies of the demo database (`WALK_SERVER_WORKERS`, `WALK_CONCURRENCY`, `WALK_FLOW_LANES`).
- Fix: buttons side by side in a row (committee cards and about 120 other rows) keep a gap between them (owner, 2026-12-15).
- Fix: every section that opens looks the same: Record a purchase and the other investment forms, Add an account, Retired accounts, Correct this certificate, the paper mail folds and a policy's All the details now show the + box like Add a question; small folds (Why?, Show the schedule, the FAQ) show an arrow again (owner, 2026-12-15).
- Fix (found by the walk gate): Send for board approval, Acknowledge on a records request, the decision buttons on Decisions waiting for you (no longer out of line), Present by phone in a live meeting and Stop including special assessments keep 16 px above what follows; Print checks and Record as issued sit in one button row under the fields; the ARC neighbor buttons (Send by email, Send by paper mail, Print a paper form) form one tidy row; an invitation's Re-send and Revoke keep a gap; on a phone every link in a waiting strip is a full tap target.
- Change (walk): the Help guides' pictures are checked on a fresh demo site of their own beside the multi-person flows (on the walk's site the effort pass had approved the pictured invoice and the flows' scene signed board and committee members out); a row of buttons that wraps is judged as the row a person sees, through wrappers drawn as part of it; the lot map and resale certificate flows follow the map on the directory page (0.108) and the corrected certificate (0.107).
- Change: Publish & decide shows one Votes and surveys tile; the separate Surveys tile opened the same list (owner, 2026-12-15).
- Fix: the Board agenda no longer fails with a server error when it is opened on two screens at once (two page loads added the same waiting item; found by the faster walk).
- Fix (found by the new checks): reports (ARC, collections, open invoices, violations, work orders) and the Activity log's action list show steps and statuses in words, never program names; a capital project's history says what changed in words; Help pages and a person's page offer Ask the board and Send invitation once; buttons at the end of a paragraph or form keep a gap above what follows; the general ledger's account tables and the payables aging tables line up their columns; the bank page's Not matched list no longer squeezes descriptions into a strip; the setup wizard's "Check or correct" stays folded unless a correction failed, so no hole opens beside the fields; the Clarity page's notes read as sentences; a household member reading a resale certificate no longer gets a link to the list that refuses them; the historic budget's note sits under its heading; the vendor review photo description label no longer wraps.
- Security review (0 high, 1 medium, 5 low; 52 of 52 claims held): a pull request's walk on the owner's PC installs its tools into a folder of its own and removes every sign-in file, never touching what the nightly walk uses (EXP-001); a crashed flow lane fails the walk instead of dropping its flows; lane copies are always removed; the dark pass runs after the flows (regression/reviews/release-01100.md).

## 0.109.0 — 2026-12-14

The November sweep to the reserve target with an owner credit, a full activity log, and every email and letter checked against the service that sent it (owner, 2026-12-14).

- New: the board sets a reserve target and an operating minimum each year. In November, once October is closed, the portal proposes one board resolution: operating money above the minimum moves to the reserve up to the target, and the rest is credited to owners in proportion to what each paid (Declaration § 8.10), applied to their next assessments. Prepayments owners made are never counted as surplus. The transfer waits for the bank and the credit goes through its own approvals, so the board can make the bank transfer itself (D-NOVEMBER).
- Change: nothing is ever credited to owners out of the reserve. The year-end "owner credit of reserve above the minimum" step and the settings "surplus from reserve" and "reserve excess margin" are retired; the Reserve page and the Finance overview speak of the reserve target.
- New: Activity log (board, auditor): every recorded action, by a person or by the portal's own background work, filtered by who, area and action, with a CSV; each day's background jobs are kept after the worker clears them (failures and one-off jobs one by one, routine jobs as a daily count) (D-ACTIVITY).
- New: Sends and deliveries (board, manager, auditor): every email and letter with who sent it, the service's reference and whether SMTP2Go, SES or the mail service confirmed it; refused emails are now recorded too; a daily check counts what is unconfirmed. An ARC request shows each neighbor acknowledgment email's delivery under that neighbor (D-SENDS).
- Fix: on the day of a sale, a record made for the seller before the transfer was recorded stays the seller's and is not shown to the buyer (0.107.0 review EXP-002).
- Change: project standard 1.6.4 (reusable workflow pins).
- Security review (0 high, 3 medium fixed): the Activity log and Sends hide who did what on a matter you are recused from or a record you may not read; the November sweep runs once a year and adoption re-checks the owner credit against the operating minimum; a plain SMTP batch that stopped part-way reads "Not known", never "refused" (regression/reviews/release-01090.md).
- Action needed (owner): set the operating minimum with this year's reserve target on the Reserve page. Migrations ledger 0074, audit 0002, comms 0052.

## 0.108.0 — 2026-12-14

The owner's overnight testing batch, the passkey fix and the review lows (owner, 2026-12-13 and 2026-12-14). The Help guide pictures are retaken after the 0.109 work (owner, 2026-12-14); the guides' words are checked.

- Change (ARC): one Send back or Approve pending permit vote returns the request to the owner (rule `arc.return_votes_required`, default 1); while any reviewer voted Deny it waits for the full committee (`arc.deny_and_return`, default wait). The flow shows "Pending Homeowner Update" (D-ARC-RETURN).
- Change (ARC): pending a permit is no longer an approval: no decision or letter; the owner is emailed "Township permit needed", sees only the upload and a blue **Submit all Permits** in the permit box; one committee member checks it, confirming without a citation or returning it with comments; a returned permit step shows no check mark; then "Approved pending Homeowner Acknowledgment". The permit box is the owner's next step in the main column, above the neighbors' acknowledgments (folded once past review). Until a permit is uploaded, Submit all Permits waits in the permit box with the reason; the request's badge reads "Pending Homeowner Update: township permit"; an owner's own step that is not ready no longer shows the board recusal note.
- Change (ARC): votes read in words; Send by mail is on the latest decision only; Download letter, Send by email and Send by mail are one even row of buttons with the notes below; "Ask the neighbors again after the owner's changes" explains itself.
- New (ARC): the owner marks a project complete; reminders from the day after the planned completion date (or 3 months after approval), then every 3 months; complete by itself after 18 months (D-ARC-COMPLETE).
- Change: neighbor sign-off "Send a reminder" waits 3 days between sends and says when the next one may go.
- Change (directory): owners on the deed are listed (name and address) unless they check "Hide my details in the Directory (I understand property ownership is public information)."; hidden owners are off the lot map and listing for neighbors, the board, manager and auditor still see them marked; household members and tenants never appear; email, phone and photo stay opt-in (D-DIRECTORY-HIDE). The listing is one card per home: every owner, then household members and tenants who chose "Show me on my home's card" (off by default; view-only contacts never). The Homeowners, Board and Committees tabs sit above the map; no subtitle.
- Fix: a chosen lot on the map shows its heavy border on all four sides.
- New: Documents has "Documents related to my Property", a tile per home leading to everything about it on My home.
- Change: resale certificate numbers start with the lot number (117-01).
- Change: My account shows whether a special assessment is in the monthly autopay, with an "Include in monthly payment" link; statement buttons, the deed-change request and paper form fields are spaced and aligned.
- Change: Also bringing is laid out as the What to bring table; Email updates choices show open, the saved one picked, and save as picked; the Board zone's "More: everything waiting for the association, finance at a glance" is gone from the Dashboard.
- Security: removing a passkey or authenticator ends the sign-in it gave at once for fresh checks, the live-meeting 12-hour window and the board-powers guard (0.106 review EXP-003); a live-meeting check-in already made runs to its end (at most 6 hours; 0.109). EXP-001 accepted as designed.
- Security (0.108 review): one member asking for a permit and then confirming it was raised (BUG-001); the owner chose that any committee member confirms a submitted permit, also the one who asked, never on their own or a neighboring home (recused); Verify no longer reveals whether a home has a resale request from a made-up title; the permit-needed email never goes to a former owner; a deemed approval pending a permit sends its decision email only.
- Fix (review lows): who marked a mailing as mailed is on a certificate's history (BUG-002); citations follow "documents are silent" everywhere (BUG-009) and the insurance card without minimums (BUG-010); a live check-in records its basis (EXP-006); very long PDFs are not reworked past 300 pages (EXP-007); a recovery or emailed code never counts for the live window (EXP-009). EXP-002 moves to 0.109.
- Docs: guide words updated (pictures after 0.109); decisions D-ARC-RETURN, D-ARC-COMPLETE, D-DIRECTORY-HIDE, D-RELEASE-0108; roadmap and area files brought current.
- Action needed (owner): none. Migrations arc 0025 (completion reminders), community 0052 (directory listed by default; lists existing profiles once), community 0053 (a resident's directory choice), governance 0045 (check-in basis).

## 0.107.0 — 2026-12-13

Every document on its home's page, and corrected resale certificates with their own history (owner, 2026-12-13).

- New: Documents for this home on the home's page (board) and on My home (owners): library documents filed for the home, ARC plans, photos and decision letters, violation notices and photos, owner request files, resale certificates, recorded deeds, and for the board charge-back files and Paper mail to the home. The board sees every ownership period; an owner sees only their own period (and what goes with the home), never a previous owner's (D-HOME-DOCS).
- New: Issue a corrected resale certificate. It supersedes the one issued, says what was corrected and that the buyer's five days under § 5407(d) start again (owner decision 2026-12-13), and is signed, sealed and stored as the next number; the original is kept exactly as issued, still downloadable and marked Superseded; no second fee; the requester is emailed; Verify recognizes a superseded copy and names its replacement (D-RESALE-CORRECT).
- New: a resale certificate's History lists every email, mailing sent, mailing recorded as mailed and download: who, when and which certificate (D-RESALE-HISTORY).
- Change: when nothing is owed, the owner Dashboard's balance card always offers My account, never Pay now, even when the next payment isn't covered by a credit (paying ahead stays on My account; owner, 2026-12-13).
- Action needed (owner): none. Migration ledger 0073 (append-only certificate revisions; each certificate already issued becomes certificate 1).

## 0.106.0 — 2026-12-13

Portal polish and fixes from the owner's testing (owner, 2026-12-13; screenshots approved before merge).

- Fix: every PDF sent to the print-and-mail service is US letter portrait: a landscape page (a wide table, a plat) is turned a quarter turn on its own sheet, never shrunk, and other sizes are centered; PostGrid refused a resale certificate for mixed page sizes. The resale certificate PDF is made the same way (`core/pdf_pages.py`, guard tests).
- Change: My account follows the owner's mockup: amount due and what it is made of, Autopay, the bank payment processing notice, Make a payment (solid primary buttons), How to pay; the statement and the yearly summary sit together below Open charges. A bank payment that covers the whole amount shows "Payment processing" instead of Past due and the buttons turn outlined. The overdue interest policy is a quiet note at the foot of the page, not a box at the top, and only while interest is charging (nothing at 0%).
- Change: the owner Dashboard shows Pay now once (the You owe card; the pay row is gone from For you to do); while a full payment processes the card says so.
- Change: Waiting for you rows carry a small Overdue or Due soon tag instead of a colored band; the "What this page is for" boxes are gone portal-wide.
- Change: setup wizard rows line up when a label wraps; dollar boxes show thousands separators as you type and accept commas and $ everywhere; citation boxes take any text; when the documents are silent on insurance minimums, the amounts are the board's call and need no citation.
- Change: insurance is upload-first: Add a policy starts with the declarations page, a policy opens with What's covered (insurer, period, limits, deductibles, premium, the stored page); insurance minimums are optional and advisory ("Below the minimum you noted", never a danger item); the § 5312 lines are one folded What the law says; the § 5312(c) lapse notice to owners stays.
- Change: the owner budget page's Difference column is a plain +/- amount against the budget so far (now its own column), with no status words or colors; money in and money out are teal and amber.
- Change: the Neighbor directory shows the lot map on the page above Owners, Board and Committees; past meetings' Minutes button opens the file directly (same checks and audit).
- Change: while a meeting is live, Join live meeting is the first thing on the Dashboard for the board and owners.
- New: Make this a motion on the chair's live screen for an item without one (an item brought forward from the floor keeps its flag in the minutes).
- Change (owner decision pending at writing): during a live meeting, check-in and the meeting's own steps accept the session's passkey or app sign-in from the last 12 hours (meeting started under 6 hours ago) instead of a new prompt; every other sensitive action keeps its fresh check (D-LIVE-SESSION).
- Fix: the household approval link lands on the request itself; link targets clear the phone's top bar.
- Action needed (owner): none. No migrations.

## 0.105.0 — 2026-12-13

Setup mode reopened by two board members, and the typed-matter vote fix (owner, 2026-12-13).

- New: initial setup mode can be reopened on any portal, the live one included (D-SETUPREOPEN). A board member asks on the Initial setup mode page with a reason; a different board member agrees there or from Decisions waiting. Both confirm with a passkey or app first, nobody agrees to their own request, and no fallback lets one person do it. Both are in the audit log, the board is emailed at each step, any board member may cancel, and a request lapses after 7 days. Reopening starts a new Setup guide run. Only the two who reopened it may approve steps alone, and it ends by itself after 72 hours, or sooner when that run is complete or a board member ends it. While it is reopened, owners' payments (Pay online, automatic payments) keep working; disbursement checks and new live payment keys are refused (owner's choice). A new row on Approval rules (Reopen initial setup mode); only its fresh check is a setting.
- Change: a vote whose title or description is about a typed matter (amending the Declaration or Bylaws, ending the community, removing a director, rejecting the budget, a capital improvement) is refused under any other type, not only General, with the type to choose; wording naming two such matters is refused with "hold a separate vote for each", on Votes and surveys and in a live meeting (0.104.0 review EXP-004, owner 2026-12-13).
- Fix: the disk warning on System status no longer counts an update's image that the clean-up after a later update removed, and Free disk space (run after every update) now also removes the database, scanner and other service images that an image update left behind (owner 2026-12-13, the test system's "Disk full in about 34 days").
- Security: a server with setup mode reopened is not a new server, so Restore from a recovery kit stays refused, in the portal and on the server.
- Security review fixes (regression/reviews/release-01050.md): a lapsed request can't be agreed before the worker records it; a request from someone who has left the board does not reopen; one request at a time; agreeing is refused while viewing as someone else and is never in a batch.
- Action needed (owner): none. One migration (core 0047, a new setup-mode record kind). The test system's warning clears once its next update runs the clean-up.

## 0.104.0 — 2026-12-12

Setup wizard redesign (owner approved the screenshots, 2026-12-12) and the 0.103.0 review's fixes.

- Change: the Setup guide starts with the seven Needed before opening steps; they are the only steps it asks the board to walk, and the last one goes on to Review. Every other step is listed under Review when ready, working on its defaults until someone gets to it. Initial setup mode still ends only when every step is done, or when a board member ends it (B5).
- Change: Meetings and voting is now four steps (Meetings, Votes and elections, Board decisions, Calendar) and Records, resale and board offices three (Records requests, Resale, Board offices); each step in the lists shows how many settings it holds and how many need checking. Progress recorded on the old steps carries over (B4).
- Change: one row per setting, using the page's width: the value and its default, the citation, and beside them the documents' proposal as one "Use 25% (Bylaws § 3.6)" button with Reject and Check or correct; help, PA law and the example are under About this. A phone shows the row as one column (B3).
- New: Use the defaults for this group (a setting the documents govern still needs its citation) and Accept every proposal that matches the documents, on each step (B5).
- Change: a new formal vote has no type preselected, and a vote whose title or description is about amending the Declaration or the Bylaws, ending the community, removing a director, rejecting the budget or a capital improvement cannot be filed as General, so its own threshold applies (0.103.0 review BUG-005, owner 2026-12-12).
- Security: a settings workbook preview can be confirmed once only, and leaves out any setting someone changed after the preview (0.103.0 review EXP-003).
- Security: signing the disbursement register is shown on Board permissions and counted in the two-person coverage; another officer signs as acting Treasurer once a month's register has waited the board's fallback days, so two people can always sign (0.103.0 review SEC-003).
- Security review fixes (regression/reviews/release-01040.md): a live meeting's owner vote takes the type its wording names (a Bylaws amendment is refused before the board votes); the wording check no longer matches ordinary wordings; a one-time migration carries each run's progress over to the new steps; the register's wait counts from its newest payment; a confirmed workbook preview is recorded on its audit row.
- Action needed (owner): none. No migrations.

## 0.103.0 — 2026-12-12

Governing settings with their citations, three Declaration duties and setup wizard fixes (owner, 2026-12-12).

- New: Community settings > Import from a workbook (D-RULESBOOK): download every setting as an Excel workbook with a Needs column (settings needing attention first), fill values and citations, upload, check the preview (each change with its citation, loosenings waiting for the approval rules, left-out rows with a reason) and save. Board only; formulas are read as text, never run; large files, zip bombs and macros are refused.
- New: vote thresholds per type of vote (G-02, D-VOTETYPES): a Voting thresholds group sets each type's share and whether it counts ballots cast or all homes (Declaration amendment 75% of all homes, Bylaws 51%, capital improvement 67%, termination 80%, director removal 67% of ballots, budget rejection 51%); a vote keeps its threshold from the moment voting opens.
- New: itemized accounting, 9 + 3 (G-03, D-ACCT93, Declaration § 8.8): nine months actual and three budgeted per line, as a page and a PDF, published to every owner in Documents and on the base calendar (55 days by default).
- New: the Treasurer's monthly disbursement register (G-11, D-REGISTER): Invoices > Disbursement register lists each month's payments out; the Treasurer signs it (another board member when there is none or the Treasurer was paid; nobody signs a month that pays them); signatures are append-only and a later change shows "Changed since it was signed".
- Change: 31 operational settings are the Board's call under its general powers and need no resolution; three law-based settings carry their statute citation (A1-A3).
- New: Setup guide > Settings that need attention lists every setting still missing a value or citation, linked from My items and the setup home; the law panel and long intros fold; the save bar has a clear edge (B1, B2, B6).
- Fix: the capital contribution fund's move to reserve in 0.101.0 now shows in the setting's change history with its date (0.102.0 review BUG-001).
- Security review fixes (regression/reviews/release-01030.md): switching a vote type from all homes to ballots cast now waits like lowering its share; an acting Treasurer paid in a month cannot sign that month's register; the itemized accounting reaches owners only after its nine actual months; a workbook upload keeps notes when the Notes cell is blank; a sheet's long run of empty rows ends the read.
- Checks: manual checks MAN-936 to MAN-940.
- Action needed (owner): none. Migrations: governance 0044, operations 0026, community 0050 (run by the update).

## 0.102.0 — 2026-12-12

One page width everywhere (owner approved the screenshots, 2026-12-12).

- Change: every signed-in page uses one width, up to 1440 px, so the frame no longer jumps between pages; the five item pages lose their own wide setting. Long running text stops at about 90 characters a line; tables, forms and grids use the full width. Phones are unchanged.
- Change: the desktop menu is 290 px wide and its section headings read Publish & decide, Property & vendors and Votes & meetings; no menu item or heading wraps on a desktop.
- Checks: guard test `core/tests/test_page_width.py`; the walkthrough fails a menu item or heading that wraps (`walk_rules.js` `navWraps`); manual check MAN-924.
- Action needed (owner): none. No migrations. The Help guides' menu pictures pick up the new headings at the next weekly refresh.

## 0.101.0 — 2026-12-12

Tonight's fixes and asks (owner, 2026-12-12), in one release.

- New: every letter the portal makes can go through the print-and-mail service, not only download (D-LETTERS-MAIL, guarded by a test). The ARC decision letter fits one page and names no approver; ARC reviewers can mail ARC decision letters, straight to the service, without seeing owners' addresses.
- New: Paper mail can combine ticked mailings into one envelope per home, with the postage saving shown first (D-COMBINE). Certified, collection and delinquency mail is never combined.
- Fix: approving an ARC request pending a township permit has its own box for the permits; the Decisions card no longer says "not sent yet" for owners who chose paper.
- Change: the owner's ARC acknowledgment comes first on the request page, the button reads "Acknowledge Approval", and only a denial or an approval with conditions can be appealed (D-ARC-APPEAL).
- Fix: Possible double payments shows one card per home and month with payment chips, names each repeated amount, and no longer counts paying off an old balance as paying twice.
- New: every "missing" item (resale certificate, print and mail, System status, warnings) links to the exact place it is set; resale items 3, 5, 8, 11 and 14 are answered on each certificate (D-NEEDS).
- Fix: approvals waiting on a second person reach the board: proposed write-offs (My items, Decisions, board agenda), opening balance corrections, draft contracts, work order estimates and release previews. The person who started one sees "Waiting for another board member". A guard checks every Approval rules row.
- Fix: buttons keep a gap above the next section on every page; the ARC Decisions card, Year over year, Budget and Approval rules columns line up.
- New: Financial statements add cash flow, variance, owner balances by home, vendor payables and commitments, and roll-forwards; each closed month's statements are filed in Documents (board).
- Change: People shows when each login was last seen (Today, Yesterday, N days ago, then the date) instead of "Active".
- Fix: the budget page, board pack, owner page and notices agree on the monthly assessment, split into operating costs and reserve contribution, with a "Keep today's amount" box (checked by default) and capital contributions going to the reserve. Budget grids switch to quarters on narrow screens again (a stray CSS line had disabled it).
- Fix: live meetings: a QR check-in counts as present, the chair cannot vote for members who checked themselves in, closed votes are read-only, and the QR code lands on the meeting.
- New: the chair can bring forward an item not on the agenda (waiting, on a later meeting, or suggested) during a live board meeting (D-FORWARD); the live page and screen-share window carry the community's band.
- Release review fixes (regression/reviews/release-01010.md): the budget's Keep today's amount box works outside a test transaction; an ARC reviewer's Send by mail never shows the service's reason (it can quote a mailing address), needs a service that carries the letter, and is one locked step so a double press mails once; the letter asking for an email address is not mailed to the same owner twice in 30 days.
- Fix: no large empty gaps on Budgets (a lone last year tile spans the row) and on ARC requests for reviewers (the details move under a short conversation again once the plans and photos have loaded).
- Release step (owner's change): the Help guides' pictures are retaken once a week, not every release; the walkthrough still checks the guides' words every release.
- Action needed (owner): none. Migrations (ledger 0071, 0072; comms 0051; documents 0019; governance 0043) run with the install.

## 0.100.0 — 2026-12-12

Illustrated guides in Help (owner's ask). 1.0.0 stays for go-live with real owners (D37).

- New: illustrated guides in Help for each role (owners and residents, board, manager, ARC reviewers, auditor, sysadmin), printable, with pictures retaken every release (D-GUIDES).
- Fix: an ARC member's menu switch ("Committee work" / "My home") no longer runs its words over each other at the desktop sidebar's width; long words wrap inside their segment.
- Release step (owner's standing ask): every release retakes the guide pictures (`python3 regression/run.py guide-pictures`) after the version bump.
- Action needed (owner): none; no migrations.

## 0.99.0 — 2026-12-12

A small cleanup release, plus a count on System status for a release to install (owner's ask, 2026-12-12).

- New: System status shows a **(1)** in the menu when a newer release is ready to install, with a My items entry ("Version X is ready to install") for sysadmins. It goes away once an install is asked for, running or scheduled, and never shows for a release older than the one running.
- Fix: autopay now charges a month that it left to a one-time bank payment, if that payment fails after the week's charge window. It charges once, within a week of the failure, and only while the month is still owed (0.96.0 review BUG-002).
- Fix: audit and approval pages (Sysadmin activity and its CSV and Who filter, server tasks, Keys and connections changes, sign-in resets) tell people apart. A name two logins share also shows the login's email; a login with no name on record shows its login number, never any part of its email (0.93.0 review EXP-001, 0.96.0 review BUG-003).
- Review notes cleared (0.98.0 review, info): automatic installs on a test system count the 15 quiet minutes from when the server first saw the release, not the commit's own time; a test box refresh ignores automatic-install settings saved more than a week ago and shows their date; the autopay walk flow switches Online payments and Automatic payments back off at its end; `docs/claude/security.md` says what the sign-in rate limits keep in the cache.
- Action needed (owner): none; no migrations.

## 0.98.0 — 2026-12-11

Docs, demo data and walkthrough coverage brought up to date (the docs, tests and persona walk coverage audit; owner said yes on 2026-12-11). One change to the portal: the automatic-installs switch now asks for a fresh check (owner's choice).

- Docs: the release queue marks 0.91.0 to 0.97.0 released; the owners' guide covers the Act 115 meeting rules; the manager's guide covers the base calendar, recordings and what stays the board's; the demo test guide, `regression/README.md` and `development.md` cover the new demo states and walk features.
- Demo data: a contested election with a candidate's session request, an election with its session scheduled, a recorded owners' meeting, a draft Bylaws amendment vote with its reviewer, two meetings in a row without a quorum and the adjourned meeting's fallback card, and the lot map's street names (fictional).
- Walkthrough: five new multi-person flows (Act 115 meeting rules, base calendar, special assessments in autopay, lot map, a board with no manager), and the board vote's director and the first ARC reviewer now act on a phone. A Stripe stand-in that never connects. A stored walk baseline: the walk ends with "baseline: no new failures" (a warning, never a failure).
- Full walk on this release (all 11 roles, desktop and phone, every flow, dark mode): 25,448 checks pass, 0 fail; against 0.95.0, 0 new failures and 92 fixed (the live meeting timeout and the old page findings fixed in 0.96.0).
- Change (owner's choice, 2026-12-11): turning on **Install new releases automatically** now asks for a fresh passkey or authenticator check, and the board is emailed when it is turned on. It has its own row on Approval rules (one sysadmin; turning it off never asks).
- Release review fixes (regression/reviews/release-0980.md): a demo reseed that keeps the board's settings no longer stops part-way where the Bylaws forbid recordings, and keeps the board's own lot map street names; the walk's Stripe stand-in also covers seeding and the flow scenes; the baseline reports a check that got worse; automatic installs record the release the install actually went for.
- Action needed (owner): none; no migrations.

## 0.97.0 — 2026-12-11

Test systems can install each new release by themselves (D-AUTOINSTALL, owner's ask).

- New (test systems only): **Install new releases automatically** on System status (Version) and Server tasks (Portal update), a sysadmin's switch, audited. When the update check finds a newer release on main, the test system installs it the same way as Install now: the same result, timeline entry and email to the sysadmins, which says it was automatic. The switch stays on until a sysadmin turns it off, through installs, failures and a refresh of the test box (owner: "if you make 3 releases overnight, I want the test system to take all 3").
- Never on the live site: the switch isn't shown on the production stage and is refused there (audited); a value carried over counts as off; and the server's own agent turns it off and cancels any automatic install still waiting anywhere but a test system.
- A release that fails, or that the test-box soak rule or branch rule refuses, is not tried again by itself. It stays visible until someone acts, and the next release is tried.
- Release review fixes (regression/reviews/release-0970.md): a release is asked for only once it has been out for 15 minutes, so releases tagged closer together install as one, the newest; a newer release that the install went for and that failed is recorded as tried; switching the switch off cancels an automatic install still waiting; a test box refresh that stops part-way keeps the switch for its re-run.
- Action needed (owner): on the test system, turn on Install new releases automatically on System status once 0.97.0 is installed. No other server steps; one migration (core 0046).

## 0.96.0 — 2026-12-11

Walkthrough fixes and three small fixes queued from earlier reviews.

- Fix (walkthrough findings, PR 123): on a phone, the Waiting for you strip's links, the Inbox subject and one-word buttons in their own small form are 44 px tap targets; My profile's Appearance choices and Print and mail service's test-mode note no longer spill out of their boxes; the setup step's Committees link and My requests' All requests link go straight where they land.
- Fix (contrast, PR 123): later To do rows on the owner home are lighter by font weight instead of fading (owner's choice; the faded rows failed contrast in dark and light); Edit contact details keeps button colors; the letters logo preview shows the name in dark ink on white.
- The walkthrough now knows exactly which pages ask for a fresh passkey or authenticator check when they open (routine server tasks ask only when submitted, D168), and a test keeps that list in step with the pages; opening the mail hold now must ask.
- Fix: a login with no person record (one made on the server) is shown as "Account holder (no name on record)", never any part of its email address.
- Fix (0.92.0 review BUG-005): a Pay now bank payment still on its way to the charges an automatic payment collects counts like credit, so monthly or yearly automatic payment doesn't charge them again. A payment the owner chose for a fine or an older charge doesn't lower the automatic payment (release review).
- Fix: the live meeting page sends one refresh at a time from each screen, and gives up a refresh that gets no answer in 15 seconds; before, a slow server could get a growing queue of refreshes from every screen in the meeting.
- Release review fixes (regression/reviews/release-0960.md): the above autopay and refresh limits; the walkthrough's fresh-check list leaves out a key change's page and the extra tunnel connectors and adds Make this the production site and Use preview, checked against the task list; emails to a login with no name on record leave the name out instead of printing the label.
- Action needed (owner): none on the server; no migrations.

## 0.95.0 — 2026-12-11

Four meeting rules from the current Uniform Planned Community Act (Act 115 of 2022) and 15 Pa.C.S. § 5756, built from the official text (D-STATUTE-0.95; owner: "add them, if that's what the statute requires").

- New: meet-the-candidates session (§ 5308(d)). A standing candidate asks on the election page, or the board records a written request. When candidates outnumber the seats, the board schedules a special owners' meeting where each candidate gets equal time, and voting can't open until 7 days after it. A withdrawn candidate's request lapses; a board member standing in the election doesn't schedule it.
- New: owners' meeting recordings (§ 5308(e)). After an owners' meeting starts, the board (or the manager, entering it) adds an https link and confirms the chair announced the recording; owners open it from the meeting page, and it stays at least six months. Rule Recordings allowed (on by default) turns it off where the Bylaws forbid recording. Uploading audio or video is not built.
- New: Bylaws amendment votes (§ 5306(a)(6)(ii)). A vote marked "amends the Bylaws" needs an owners' meeting with at least 14 days' notice; online (absentee) ballots close when the meeting starts; the board names an independent reviewer before voting opens (never a board member or the manager, owner's decision), who certifies the absentee count once.
- New: quorum fallback (§ 5309(a)(2), § 5756(b)). The board records an owners' meeting adjourned for lack of a quorum; after two in a row, the next meeting's quorum card shows the fallback, and the notice says so. Rule Quorum fallback (on by default) turns it off. The quorum count itself never changes.
- Release review fixes (regression/reviews/release-0950.md): the quorum-fallback sentence is promised only for a notice not yet drafted, and the page says the notice said so only once it went out; a candidate can't cancel the meet-the-candidates session and nobody can once voting is set; a meeting with an open Bylaws amendment vote isn't cancelled under it; only the board records a meeting without a quorum, never a cancelled one; the independent reviewer is a current owner, still independent when certifying, and a board member records a paper certificate only for a reviewer without a portal login.
- For counsel (manual check): that "the election" is counted from the day voting opens; that § 5308(e) covers owners' meetings only and a working link counts as "maintained"; that online ballots are the absentee ballots; that "two subsequent meetings" means two in a row. Not built: the § 5306(a)(6)(i) 51% threshold.
- Action needed (owner): none on the server; installing the release runs one migration (governance 0042).

## 0.94.0 — 2026-12-11

- New: a base operational calendar for the board (D-BASECAL). The board sets its timing once (Settings → Governing rules, group Operational calendar, also on the setup wizard's Meetings and voting step): how often it meets and when, the annual meeting's month, how many days before the fiscal year the budget is adopted, when owners get the proposed budget (30 days by default; 0 turns it off) and how soon they get the adopted one. Calendar → Base calendar then proposes this fiscal year or the next: the regular board meetings, the budget adoption meeting, the annual owners' meeting, the proposed and adopted budget to owners (§ 5303(b)), the annual meeting notice in its 10 to 60 day window (§ 5308(a)), the end of the owners' 30-day window to reject the budget and last year's financial statements (§ 5316(b)). A board member ticks lines, may move a meeting and confirms: meetings go on the calendar, publications and deadlines become reminders on Tasks and deadlines, and nothing is sent to owners. Running it again adds only what is missing; a meeting or deadline already there is linked, not duplicated. Bylaws timings with no citation say "Confirm with your governing documents". The manager can read the plan; only the board confirms.
- Each confirmed line is an append-only record (model, database trigger and grants); the audit records counts only.
- Release review fixes (regression/reviews/release-0940.md): the meeting that adopts the budget stays before the deadline when moved; the notice and budget reminders follow the meeting actually scheduled; the notice window is held to 10 to 60 days; a moved meeting stays inside the fiscal year, never on the same day as another, in local time.
- The history scan for leaked secrets no longer flags RFC 6238's published TOTP test key, written out in two 0.91.0 test commits (owner's choice: mark as safe; an exact value, never a pattern).
- Action needed (board): on Settings → Governing rules → Operational calendar, check the timings against the Bylaws and add citations, then confirm the year on Calendar → Base calendar.
- Action needed (owner): none on the server; installing the release runs one migration (governance 0041).

## 0.93.0 — 2026-12-11

Three changes, reviewed one by one and released together.

- Changed: the insurance checks now follow the official text of 68 Pa.C.S. § 5312 (Act 189 of 2004), saved in the repository. Property insurance is measured after deductibles, against the actual cash value of the common and controlled facilities: Met when what is left after the largest recorded deductible reaches 80%, "Confirm with your agent" when only the limit does, Not met when the limit itself is short (replaces 0.91.0's "always confirm" rule). A percentage deductible, such as wind or hail, is not counted and the check says so. General liability is named "comprehensive (commercial) general liability"; the (d) conditions carry the Act's full wording; information lines cover (a), (f), (g) certificates and cancellation notices, and (j) deductibles under § 5314(c).
- Changed: a required coverage with none in force now says § 5312(c) calls for notice to every owner. The lapse letter says the Act "calls for the association to notify every owner promptly" (owner's choice, until counsel confirms).
- Fix: the Insurance claims law note and the second-approval guide said proceeds go to repair "unless the Declaration provides otherwise"; they now cite § 5312(e), (h) and (j).
- Changed: no large empty gaps beside a short column. The board agenda item, vendor detail, site use, item pages (owner requests, ARC, notices, work orders, committee topics) and profile continue the wide column instead of leaving blank space; nothing moves while someone reads, and phone layouts are unchanged. The ARC reviewer's vote form now sits in the wide column under the description (owner's choice), with the decision panel linking to it; long voter names wrap. The walkthrough checks every page for large empty gaps.
- Changed: pages show who did something by their community name, never their login email (imports, retention runs, recovery kit, sysadmin activity and its CSV, contributions, write-offs, payment plans, contracts, server tasks, key changes, books imports, reserve components, lot reversals, ARC paper-form checks, agenda comments, letter settings, report PDFs). A guard test stops new email labels. Who can see each page is unchanged.
- Release review fixes (regression/reviews/release-0930.md): an unknown property check keeps its reason when a deductible is recorded; a liability-only package's deductible no longer counts against property; a refused vote and the vote reminder go straight to the vote form; the Issue checks form shows the two-signature rule's citation as plain text; tests confirm a recused reviewer and the manager get no ARC vote form.
- For counsel and the board: whether § 5312 applies given the community's creation date; whether to send the (c) notice when required coverage was never bought (the Notify all owners task still opens only after a lapse); how § 5314(c) and the Declaration allocate a deductible (the portal levies nothing).
- Owner action: none on the server; no migrations.

## 0.92.1 — 2026-12-11

Faster test runs (release speed-up G, D-SPEED); test code only, nothing in the portal changes and no test is skipped or weakened.

- The URL matrix builds its test world once per module instead of once per test (about 18% of all test time); the demo community is seeded once per test run and copied to each module; the waiting-strip sweep runs one test per persona and mode; a pull request's test database restores main's kept template and migrates forward only the branch's new migrations. The readiness run still seeds and migrates from scratch.
- Release review fixes (regression/reviews/release-0921.md): the kept seed is off when Postgres would cut a derived database name, its files live in the CI job's own temp folder (or a private one), and its clean-up quotes the names it drops.
- Owner action: none.

## 0.92.0 — 2026-12-11

Three features, built and reviewed one by one and released together (the first release under the faster release rules of 0.91.1).

- New: a lot map on the Neighbor directory (owner 2026-12-10). The **Lot map** button opens our own drawing of the community's site plan; point at a lot, or tap it, to see its address, lot number and current owners' names, with your own home outlined. Every current owner is named on the map (owner's decision); email and phone show only for owners listed in the directory, as they chose there; former owners never. On a phone the map scrolls sideways so each lot can be tapped. Optional feature Lot map, on by default; the directory page now says the map names every current owner.
- New: Settings → Lot map (also on the setup wizard's Homes and owners step): a board member names the map's streets; each save is kept and audited. The page warns when the homes don't match the drawing one for one.
- New: monthly auto-pay can include special assessments (D207). On Make a payment > Monthly auto-pay, **Include special assessments in my monthly payment** (tick the authorization) makes each monthly payment also pay the installments due by the end of that month, in one debit; an installment due later in the month is paid early and held as credit until it posts. **Stop including special assessments** takes them out. Only the person whose card or bank the auto-pay uses can include them; a new payment method, a new set-up or the yearly schedule asks again. Yearly auto-pay pays the monthly charges only. A payment above the review amount still waits for a board member.
- Changed: where My account or the dashboard says an installment is not paid by autopay, it now says how: a **Pay now** link and, on monthly auto-pay, a link to include special assessments (was "so pay this yourself").
- Faster sign-in page: the background picture now also comes as smaller AVIF and WebP copies at four widths (720 to 2560 px, never enlarged), so each browser downloads only what its screen needs; the JPEG stays for older browsers. Copies are made on upload, and within the hour for a picture uploaded before this release. Browsers keep the picture for a year (each upload has a new address) and check it with an ETag; a shared cache keeps it a day, so a removed picture stops being served there within a day.
- Release review fixes (regression/reviews/release-0920.md): autopay installments only by the method's holder, never carried to a new method or through a yearly schedule, never paid early for an installment that will not post, unchangeable while a charge waits for the board's review, and named on the bank or card statement and the board's review item; renditions decode only the stored JPEG under the upload pixel cap; the lot map's settings preview follows the directory switch.
- Action needed (board): on Settings → Lot map, type the five street names and check that each drawn lot shows the right home (the page warns if they don't line up).
- Action needed (owner): none on the server; installing the release runs two migrations (payments 0009, community 0048 and 0049) and the hourly job makes the sign-in picture's copies.

## 0.91.2 — 2026-12-11

- Fix: a server left on a pre-release branch (for example one deleted on GitHub after it merged) now checks for releases as if it were on main, and Install now takes it back to the newest release; before, the check stopped silently and Install was refused (D206).
- Fix: when the update check can't reach GitHub, System status and the Portal update card say so and read Needs attention, instead of leaving "Last checked" to go stale without a reason.
- Fix: an old "Last update failed" clears once the server runs exactly the newest release, including after an update run on the server itself; a failure already emailed is not emailed again.
- Fix: a server running code newer than the newest release says so ("Newer than the release") instead of offering the release as an update; installing it goes back, and the newer version's database changes stay, so take a backup first.
- Fix: coming back from another branch, Install puts on exactly the release it shows, never an older unreleased build left on the server; the next release is then offered as usual, so the server can always be brought up to date.
- Security review (0.91.2) fixes: a failed update is never cleared while the server runs a commit that is not the release (BUG-001, BUG-003, SEC-001, EXP-002); the older release is labelled as going back (BUG-002); System status no longer says "Up to date" beside a failed check (BUG-004); Install installs exactly the release it shows (EXP-001).

## 0.91.1 — 2026-12-10

- Tooling: faster releases (D-SPEED). CI's full test run no longer repeats the tests that already passed in its own "Affected tests first" step on the same commit (about 15 minutes saved per run on Bruce); every test still runs once, and a skipped test never counts as passed.
- Tooling: a manual CI run on a release branch now uses Bruce unless the branch changes a pinned dependency or workflow file; a new **readiness** choice runs the whole suite in a new shuffled order with every test database migrated from zero, replacing the 1.5-hour readiness run on the build machine.
- Tooling: when tests must run on GitHub's runners they use four shards instead of two.
- Tooling (release security review): the readiness run never leaves a test out of its shuffled order; the each-test-once rule applies only to unsplit runs on Bruce; a moved, renamed, unusually named or older pinned file keeps a manual run on GitHub's runners.
- Tooling: `WALK_ROLES` limits a walkthrough to the roles a change touches, for a builder's walk before handback.
- Process: releases run as small trains (up to three features, scope frozen at the start); each feature gets its own security review and walk before it merges; the full gate runs once on the final head.
## 0.91.0 — 2026-12-10

- Action needed (optional, after installing): if the board has adopted insurance minimums, record them in Community settings → Insurance requirements; otherwise answer None (the Declaration is silent). The board should also set its general liability amount (§ 5312(a)(2)) by resolution, and may enter the common facilities' insurable value (improvements only, not land) for the 80% check.
- Security review (0.91.0) fixes: a yearly summary sent by the board carries only what the current owners' own pages show (C-1); Inbox bulk assignment takes every email of a checked conversation, and nobody else can re-run another person's batch (B-1, E-4); package policies without separate liability lines are read by their main limit, and coverage the page does not show is Unknown, never a lapse (B-2, C-4, B-7); a lapse notice goes to every owner (C-2, E-1); a meeting vote records the outcome only and never counts as one of a two-person approval's people (B-5); the proposer of an approval-rule notice is recused from it (C-5); Put on the board agenda checks before it adds (E-2); the conflict-marker and catalogue guards are tighter (C-3, C-6, C-7).
- Fixes found by the nightly flows: the check-in QR code fits its box, long minutes wrap, a reimbursement shows its stage and names, an owner's topic request is answered when the board adopts it, the sticky bar leaves room on a phone, and a sysadmin is never offered for nomination; the vendor form's steps send the same-site referrer policy every other page sends, so its posts pass the browser's origin check (D79 addendum); the yearly summary table stacks on a phone.
- The nightly walk runs every multi-person flow end to end (D201): fifteen flows (ARC to decision, board and owner votes, the live meeting, home transfer, household member, Inbox, records request, resale certificate, reimbursement, statements by mail, upload retry, vendor onboarding, approval rules, insurance declarations) with each person signed in, against fake outside services; and a dark-mode pass on a phone that lists low-contrast text. A failed flow turns the night red with the step, person, reason and screenshots.
- A home's yearly summary (D202): "Yearly summary" on My account, My history and the home's page, for a chosen year (last year by default): balances, billing with its citations, payments, credits, refunds, payment plans, ARC, violations and documents, as a page and a letterhead PDF. A sale in the year splits it: each owner sees only their own time; the board, manager and auditor see the whole year with each owner's time marked. The board can send the current owners' part through Send statement, by each owner's chosen way.
- More agenda sources (D204): violations the owner answered or with a hearing set, invoices and disbursements waiting for approval, approval-rule notices and resale certificates are suggested for the next board meeting and have "Put on the board agenda" on their own pages; each brings its own section to the board packet (private ones in the sealed executive section); the meeting's vote records the outcome on the record, and a two-person approval keeps its two people.
- Insurance policies with real fields (D205): Record a policy keeps what a declarations page shows (insurer, policy type including package, term, named insured, agency, premium and billing, terrorism, additional insureds and waiver of subrogation, mortgagees, forms) and each coverage part and line (limit or as printed, deductible, coinsurance, valuation, location), read by AI from the page and checked before saving. Policies are checked against the Act's § 5312 requirements and any the Declaration, Bylaws, a board resolution or a lender add; a gap shows on My items and in the meeting packet, a lapse of required coverage asks the board to notify all owners with a draft letter in Paper mail (never sent by itself), and the resale certificate fills its insurance item from the fields.
- Bulk actions for low-risk board items (D203): check several homes due a reminder on Collections, several Inbox emails ("Assign the selected to me") or several resolutions ("Mark the selected read"), see the count, confirm what will happen and get a result listing anything skipped and why. Each item goes through its own single action (permissions, own matters and audit as one by one); reminders go out on the worker's email queue; decisions, approvals, money and anything on the Approval rules page are never offered in bulk.
- Security review C-6 (0.90.0): a new scoping-allowlist reason must say more than the code's own label; today's label-only reasons are frozen and that list only shrinks.
- Tooling: a new guard fails on merge-conflict markers left in any tracked file; three left since 0.88.0 in the finance and owners manuals and the navigation notes are resolved, and the finance manual again says how the statement email follows the one choice for notices, statements and letters and that statements print compact on both sides.
- Tooling: the Lean test passes table is restored (one shuffled whole-suite run before freeze, no local CI-order shards) with the 0.90.0 lessons (install shellcheck before infra tests; a narrowed task list re-runs its list tests).

## 0.90.0 — 2026-12-10

- Security: a board member who approved someone's two-step sign-in reset can't change that person's email, phone or mailing address until the code is used, canceled or expires; another board member can (review C-7).
- Security: vendor reviews, agenda topic homes and requests, offline items and the roster now read through the portal's per-person scoping; owners see only their own.
- Fixed: a refused upload shows its error in place on the same page, and buttons, panels and confirmations keep working after it; a retry saves and opens the saved page.
- Fixed: in dark mode, tapped rows, tiles and buttons no longer stay lit white on phones; hard-coded light colors now follow the color scheme.
- New: the chair's live meeting (D195): per item the chair records the motion and notes (saved as they type), asks the board to approve, puts an item to an owner vote, tables it or adds one from the floor, and times the executive session; board members vote on their own device (the count shows, never the choices); action items go to the assignee's My items and the next packet. Minutes are assembled from the record, each board member approves on their own device, and at a majority they publish to owners in Documents, by email or Paper mail (the executive part stays with the board).
- New: QR check-in at meetings (D196): the screen-share window shows a signed code that changes every minute; scanning leads to sign-in and I'm here, recorded once per person and counted for an owners' meeting's quorum; refused once the meeting ends; the chair can add a walk-in.
- Changed: live meeting pages never lose what you are typing when they update.
- New: Record a policy takes the insurance declarations page; with the AI key on, a page that passed the malware scan is read by AI and fills in the form, each filled field marked to check and nothing saved until Record policy; the page is filed with the policy (D199). With AI off the page is attached and the form stays manual.
- New: the meeting packet carries one section per agenda item with its details (D197), a contents page with page numbers, and the minutes of the previous meeting for approval; executive-session items are in a sealed section of the board packet only; a recused member gets their own copy without their matter; the board can publish an owner packet with each board packet; the board is told once when the packet is ready; suggested agenda items (owners' topics, ARC requests near their deadline) can be added; ARC plans and an item's documents are bundled in the .zip after a clean scan.
- Action needed: in Community settings → Meetings, check "Days before a meeting the board packet is ready" (default 7; 0 turns the notice off) and record where it comes from.
- Changed: owner letters no longer say "It is your choice." or "Until you do, your letters keep coming."
- Changed: Paper mail's batch page shows the summary and send choice first, the mail service before printing yourself, and the homes list collapsed with a filter; the "Save the association money" box now follows the letter's signature; a background job's finished card links to its result.
- New: Use preview on System status (test systems only, never production): a sysadmin with a fresh check can install the next release's combined code from a published preview, the board is emailed, and Back to the release returns to the newest release; a new Approval rules row starts at one sysadmin (D198). A preview's database changes stay after going back, so take a backup first.
- Security: a preview installs only on a server whose settings name it a test install (exactly one stage line, read the same way by every server script), and a server running a preview can't be made the production site until it goes back to the release (review E-2, E-5).
- Security: from the 0.90.0 review: a recused member's packet copy and the board-only part of draft minutes are never shown to the auditor or owners; executive-session notes and action items stay in the board-only minutes; committee meetings belong to their committee, so another committee's chair can't take one over; the chair can mark a QR check-in Not present (kept on record, left out of the count and the minutes); ending a meeting and publishing minutes either finish completely or change nothing.
- Changed: the Inbox has one row of views (Needs reply, Mine, Owners, Vendors, Unknown senders, Records requests, with More for the rest), one toolbar to search, sort and show, and one list whose rows name the sender's role and home; counts show what waits; old Inbox addresses still open the matching view; the hold for unknown senders is called Not yet sorted (D200).
- Tooling: new guards list every read that skips scoping and every piece of unescaped HTML with its reason; a dark-mode color guard; `run.py gate --guards` runs only the whole-project guards (about two minutes); the gate never puts environment values on a command line (review E-6).

## 0.89.0 — 2026-12-10

- New: an expense claim paid by check on Vendor checks now emails the claimant that it was paid, with the check number (never bank details); a refused check emails nobody.
- New: a vendor is emailed once its onboarding (or an update of its documents) is approved and it is active, at the address its onboarding link went to.
- New: a refund check to a former owner now emails them if they chose email for notices; every refund check's memo and stub say "Refund of your account credit, <home>" (no account or bank number).
- Fixed: a Paper mail mailing's page no longer slows down with more homes (its letters' addresses are read at once); the Paper mail query budgets are lowered.
- Fixed: after Start a new records integrity run (or a restore), System status and the health check show the new run's result straight away instead of the old mismatch; the board and sysadmins are still told.
- Fixed (privacy): after a home is sold, the new owner no longer sees documents the board shared with the previous owner; a new "Goes with the home" setting passes property records on, chosen at a sale on the transfer pages or reviewed in Documents with This home only.
- Action needed: check "Goes with the home" on any home documents the next owner should see.
- Fixed (security review): "Goes with the home" is a board decision, never on one's own home, and the sale-time list changes only the documents it showed; a former owner keeps a home's documents up to the day the sale was recorded and downloads only a version from their own time; a new records integrity run never checked fails the health check after the stale window, and the card keeps the earlier mismatch in view; a claim paid by check or transfer states the amount that payment carried; the sign-in reset rule (D193) falls back like the other two-person rules.
- New: Approval rules has a rule for a sign-in reset by a board member who changed that person's email or contact details in the last 7 days. It starts at one board member (recorded, the board and the person told) and can be tightened to a different board member, with the number of days adjustable (D193).
- Changed: Our community and About the community are one page: /community-info/ forwards to Our community, and Board and committees and the Neighbor directory are cards on it (owner 2026-12-09).
- Changed: the Board and committees card lists the Board, then each committee, as links, with one short line each and no member list or message button.
- Changed: Owner directory is now called Neighbor directory.
- New: Board and committees shows each board member's office and photo (otherwise initials). Contact details appear only as that member shares them in the Neighbor directory, and only to people who may open it.
- New: the resale certificate answers items 1-17 of 68 Pa.C.S. § 5407(a), with the accompanying documents, special assessments in full and a notice to the purchaser; Issue is refused until every answer is given (owner 2026-12-09).
- New: issuing a resale certificate signs it as the issuer (name, office and authority) and seals it with the document seal; Verify a signed document checks a copy (D192).
- Changed: the certificate's attachments are the owner's own account statement and the board's financial reports, insurance and governing documents, each with the letterhead; legal documents use the association's legal name.
- New: governing documents record their amended-through date and recording reference.
- Action needed (before the first resale certificate): answer the resale setup questions, record the association's insurance under Renewals, and give each governing document its amended-through date and recording reference.
- Fixed (security review): a resale certificate always uses the requesting owner's own account and cannot be issued after the home changes hands; unscanned governing documents are never included; Attachment A shows only what is due, without the account number or history.
- New: every page whose menu entry or tile shows a count opens with a "Waiting for you" strip saying what the number counts and what to do first (owner feedback on the preview).
- Fixed: links you cannot open are no longer shown: Approval rules on the Security page (manager, auditor), My requests on Change name (sysadmin, former owner), Accounting setup on the books pages (auditor), deed files on account changes (manager); a request's breadcrumb leads only where you may go.
- Fixed: on phones in dark mode, a tapped table row no longer turns white.
- Fixed: Coming up and This week no longer list a meeting once it has been held; the Calendar still shows it, labeled Held.
- Fixed: status chips (Expired, Referred to counsel, No login yet, Waiting for the manager) stay on one line on phones and desktop.
- Fixed: the homeowner banner's payment slip link is easier to tap on a phone.
- Changed: Settings > Features opens a page headed Features.
- Fixed: links go straight to their page: Features, the Setup guide, a committee discussion's breadcrumb; a meeting offers Prepare paper notices only when the notice is still prepared by hand.
- Changed: Send by email and Send by mail sit on one row, with the mail class beside its own button, on every send-a-PDF page.
- Changed (tooling): the builder's gate also runs the whole-project guards that failed late in 0.86.0 to 0.88.0 (US English, email inventory, catalogue, rules, keep_config, masked copies, query budgets), plus a new frozen-dates guard, on up to three workers, and prints its time.
- New (tooling): `pytest --shuffle-seed N|random` runs the suite in a reproducible shuffled order (works with xdist and --shard). `run.py readiness` runs CI's two shards and one shuffled run with a printed seed.
- Changed (tooling): date-dependent tests run on a fixed day (the `fixed_day` fixture). A guard lists any helper called without a date.
- Changed (tooling): query budgets no longer depend on test order: each page is measured from a fixed start. Board work orders 186, board opening statements 195.
- Fixed (tooling): order-dependent tests: id sequences reset by the keep_config and keep_logins imports are now put back after each test, the cash-flow warning cache is cleared between tests, the rows a committed test's flush removed come back with their id sequences moved past them, and nothing is restored after a process's last test.
- Fixed (tooling): the install-progress tests check the heartbeat threshold instead of the machine's speed.
- Changed: the nightly walkthrough's log shows progress as it runs (each role's start, every 10 pages, each role's end) and the stage's total time.
- Changed: nightly walkthrough reports are kept for 2 days when green and 7 when red (was 7 for all; about 240 MB each); identical screenshots are stored once.
- Fixed: the walkthrough counts a page that asks for a fresh check, and a link that sends a file, as passes.
- Fixed: the server's disk clean-up caps Docker's build cache with the right option for the installed Docker version; the docs say the cache trim is server-wide.
- Changed: the nightly walkthrough shows red when any check fails (the report is still attached), and a walk that crashes is retried the next night.
- Changed: the nightly walkthrough starts at 12:15 AM Eastern (was 2:31 AM).
- Changed: the nightly walkthrough's red walk stays red on later nights for the same commit and its report is kept 7 days (green: 2); the walked-commit marker stores the verdict.
- Fixed: the disk clean-up explains a refused build-cache trim in plain words, and reads the cache option from Docker's help text safely.
- Changed: walkthrough reports record an error's name, not its text.

## 0.88.1 — 2026-12-09

The nightly walkthrough's first run on the owner's PC stopped while setting up Python.

- Fixed: the nightly walkthrough no longer asks for a pip cache inside its container (the runner's home cache folder is not writable there, so setting up Python failed before the walk began). Packages still go into a fresh folder of their own for each run.

## 0.88.0 — 2026-12-09

ARC reviewers keep their vote when a request is short of reviewers and the board is asked for another reviewer first, neighbors are asked properly when the ARC sends by email or mail, owners change only their own name and tell the board about a sale from My home, My profile is redesigned with an optional photo, owners who have not chosen email get everything by mail, statements included, and a resale certificate request now reaches the board and the manager, with no manager the board gets the manager's work, records requests can share portal documents, the menu and chips are tidier, and a nightly walkthrough report can run on the owner's PC.

- Fixed: an ARC reviewer who was the only one left to vote had their vote refused and was asked for board meeting minutes; the request was sent to the board meeting halfway. A committee member who is not recused now always votes, with no minutes reference, and a refused vote changes nothing.
- Changed: when too few ARC reviewers can vote, the board is first asked to appoint another reviewer (My items says so, with the day it would go to the board). The request goes on the next board meeting's agenda only if it is still short a set number of business days before the review deadline (new setting, 5 by default, with its citation); appointing a reviewer before then cancels that. A committee may set approvals required to 1 for very small committees (the setting warns that one member then decides alone).
- Changed: an ARC approval no longer needs a governing citation; a denial still cites the section it rests on.
- New: the ARC decision panel lists who can vote, who has, who cannot and why, with a Remind button (an email, at most once a day per person). Everyone who may vote sees "Your vote is needed" in My items.
- Fixed: Send by email on an ARC request emailed the form to the applicant instead of asking the neighbors. It now emails each waiting neighbor their review link; Send by mail mails them the paper form; a home added after the neighbors were asked is asked at once. Every neighbor gets the same clearer email.
- New: an owner can remove a wrong plan or photo from a draft ARC request (the file is kept on record but no longer shown or sent). A refused upload's error now shows beside the upload that failed.
- Changed: Change my name moved to My profile; each owner on the deed asks only for their own name, and a board member other than them approves it. Typing someone else's name asks whether the home is being sold.
- New: Request a transfer to a new owner on My home (expected closing date, the buyers if known, optionally the resale certificate). It tells the board; the board's Start the transfer records the sale as before and closes the request. Ask to change the owners on the deed now says it is for corrections and adding or removing a co-owner.
- Changed: My home lists everyone on the account in one list with their role.
- Changed: My profile is redesigned: a header with your photo or initials, six cards (About me, How we reach you, Owner directory, Email updates, Sign-in and security, Words and data) and Appearance with the color schemes as round swatches. Install the app is gone from the page (browsers can still install it).
- New: a profile photo (JPEG or PNG up to 5 MB, checked, scanned and stored without location data). Other owners see it in the owner directory only if you tick Also show my photo.
- Changed: without email consent, everything goes by mail, statements included. Owners on the deed who chose mail or never answered get the paper statement; only people who chose email get the statement email (household members and contacts too). Paper statements are always on: the setting now chooses only monthly or quarterly, and a stored "off" became monthly.
- New: My account lists every charge due in the next 90 days, and the special assessment card shows how many payments are made, how often they fall due and the next one, with the full schedule behind Show the schedule.
- Fixed: a resale certificate request did not appear on anyone's to-do list. The board and the manager now see it in My items with its legal deadline (red when overdue), it counts on the Finance overview, and they are emailed when one arrives; a board member selling their own home never handles it.
- New: owners' requests for a topic at a meeting now wait in the board's My items.
- Changed: with no manager, the manager's work goes to every board member: My items, emails and the "Next:" lines say "The board", and a new ARC application's completeness check goes to the board (the committee when every board member is recused).
- Changed: a records request shows the board and the manager who asked and the homes they own; its steps (Acknowledge, Mark fulfilled, Deny) sit in one row, and only Deny, or fulfilling with nothing shared, asks for words. The board can share documents from the portal with the request (only documents the requester can already open); the requester sees them on the request and in the email. The requester is emailed when the request is acknowledged, fulfilled or denied, and the board and manager when one arrives.
- Changed: recording a board seat no longer asks for a seat type, and granting an ARC, auditor or manager role no longer asks who appointed them; the declarant is no longer a factor.
- New: the person who asked is emailed the board's decision on an account change (with the board's note), an expense claim's approval, decline and payment, and whoever sent a vendor the onboarding link learns when the vendor is active.
- Changed: the menu's title is the community's short name, without "portal"; every menu group starts open and remembers if you fold it.
- Changed: on an event's bring list, "I'll bring something else" is listed at once with no approval, and lines with the same name combine with how many homes are bringing it; other owners never see which homes.
- Fixed: radio buttons stay round on phones, status chips never break over two lines, Coming up event titles are not underlined until you point at them, and the account statement has more room under its title.
- Changed: the invitation to a new owner or someone with no home is a warm welcome that says what the portal is for and why they got it; no invitation tells people to ignore it.
- New: a nightly walkthrough on the owner's PC: every role and page on desktop and phone, turned into one report (report.html with screenshots) attached to the run, opened by double-click. It runs on its own runner, so pull requests never wait for it, only once per commit, and only while the repository variable NIGHTLY_WALK is on.
- Action needed (optional, after installing): to have the nightly walkthrough, install a second GitHub runner on the PC with the label hoa-walk and set the repository variable NIGHTLY_WALK to on, as in the sysadmin manual's "A second runner for the nightly walkthrough"; then use Run workflow once.
- New: disk space on the server. Every update now removes what earlier updates left behind (older copies of the portal's program, keeping the one running and the one before it, and build cache beyond 2 GB; never data), and Server tasks → Free disk space does the same on demand and says how much it freed. The disk-full estimate leaves out days when an update or a clean-up freed space, so a dev server's "Disk full in about 27 days" settles; growth on update days still counts.
- Changed: invitations end with one short safety line ("To be safe, you can also open the portal by typing <address> into your browser."), and a household member or tenant reads that they were added to the portal for their home.
- Fixed: on an event's bring list, only the committee and the board see who added or changed someone's line.
- Fixed: a records request's "documents shared with you" email lists only documents the person can still open.
- Action needed (after installing, sites that installed 0.86.0 or later): run Server tasks → Start a new records integrity run, reason 'schema change in 0.86.0'. 0.86.0 removed two old statement-choice columns from contact history, which the nightly records check reports as a mismatch. No records were changed.
- New: Server tasks → Start a new records integrity run (sysadmins, with a reason, approved as the server-task rule says). System status says when a records check mismatch is a known schema change, and a test now stops any future migration that would change sealed history without saying so.
- Fixed (security review): an ARC appeal short of reviewers goes to the board meeting when filed; a removed draft file is never served or counted; a mailed neighbor form counts as asked only once it is mailed; profile photos from phone cameras are accepted and very large pictures refused before decoding; photos stay private while the owner directory is off; the paper statements item appears only when the batch would hold a letter; the nightly walkthrough runs only main on the owner's PC.
- Docs: the PC runner set-up in the sysadmin manual now keeps systemd on in the runner's WSL distribution (`[boot] systemd = true`, which `svc.sh install` needs), keeps each distribution running with a windowless scheduled task (one per distribution, not stopped on battery or after a time limit), and no longer assumes CI's runner has already moved to its own distribution.
- Fixed: a delivery report from Amazon SES dated more than five minutes in the future is dropped instead of waiting in the queue.
- Fixed: with "Dispose of records past retention" set to one board member, a proposer who confirms the disposal themselves after the notice is asked for a fresh passkey or app check, and it is recorded by name and emailed to the board, as for the other one-person steps.

## 0.87.0 — 2026-12-09

The board can now set, action by action, who must approve anything that needs a second person, a notice or a wait; the portal can send its email through Amazon SES and counts how much email goes out; sign-in is faster; and CI finds a failing change sooner.

- New: Approval rules (Settings, Approval rules for the board; Server, Approval rules for the sysadmin). Every action that needs a second person, a notice or a wait has its own setting: who approves (one board member, one who did not start it, or two), any money amount, any wait or notice, the fallbacks when not enough people can approve, and whether a fresh passkey or app check is asked. Each row says what it guards against and warns when a value is looser than the rule that applied before. A stricter value takes effect at once; a looser one needs one board member and a 7-day notice any board member may cancel (a sysadmin's proposal also needs a board member). Nobody ever approves their own matter.
- Changed: the rules start at the owner's chosen values. At the Medium and Low security levels several steps now need one board member with a fresh passkey or app check instead of two: resetting someone's two-step sign-in, shortening a recovery, merging a person, key changes for Stripe and the bank connection (and for other services, after a 24-hour notice any board member may refuse), moving a pinned payment account or bank login (its 72-hour wait kept), server tasks that set secrets, and starting the books from history. At High these keep two people, as before. Every step done by one person this way is recorded by name and emailed to the board ("Done by one person").
- Changed: reopening a closed month, an opening-balance correction and a loan between funds (a 24-hour notice), and removing a login, changing the reporting basis, keeping fewer backups and lowering the security level (a 7-day notice): the board is emailed when it starts, any other board member may decide or decline meanwhile, and the person who started it may finish it alone once the notice ends.
- Changed: capital projects, change orders and insurance settlements are approved by a board member other than the one who started them; turning off a thread's Anonymous mode, and agreeing to it, asks for a fresh check; raising an approval amount on Community settings follows the same 7-day loosening rule.
- Security: Approval rules: a shorter notice is always a loosening; "one board member" needs a board member (a sysadmin off the board never completes a key change, a pin move or a guarded server task alone); every one-person step asks a fresh check, is recorded by name and emailed to the board.
- New: Amazon SES as a third way to send the portal's email, beside an SMTP server and SMTP2Go (still the default, unchanged). A sysadmin enters the AWS region, access key, configuration set and report queue on Keys and connections; they are tested without sending anything. Email looks exactly the same. Delivery, bounce and complaint reports are read back every five minutes, so bouncing addresses show on the person page and My profile as with SMTP2Go. System status, the health check and the setup guide show SES, including whether the account is still in SES's sandbox and its daily quota. The sysadmin manual has the full SES set-up.
- New: switching between SMTP2Go and Amazon SES keeps the delivery reports: the previous provider's reports are still read for a week, and its Keys and connections page says until when to keep its keys.
- New: an email usage counter for every provider. System status shows how many emails went today and this month against a daily and a monthly limit (by default the provider's own: SMTP2Go 200 a day and 1,000 a month, SES its quota). At 80% and at 100% the board is emailed once and sysadmins see an Email usage warning. Nothing is ever stopped or delayed. A board member or a sysadmin changes the limits on System status or in Community setup, Server warnings.
- Fixed: the Committees card on Our community lists each committee's purpose and its members on their own lines.
- Changed: the manuals and the glossary describe everything up to 0.86.0 (the one Inbox, private owner questions, one delivery choice, compact letters, color schemes, the production switch, the sole board member and welcome-letter invitations) and this release's Approval rules, Amazon SES and email limits, with every page and button name checked against the portal.
- Fixed (wording): 0.86.0's note on codes by phone said committee members could not use them. Only ARC reviewers cannot (with board members, officers, the manager, the auditor and the sysadmins); other committee members can.
- Faster sign-in: signing in no longer builds the whole menu behind the scenes (about half the database work per sign-in).
- Tests: the last features without a persona walk (Import home neighbors, Make this the production site with the held-mail review, the sole board member, the welcome-letter invitation), codes by phone by role and the color schemes are now walked as every role.
- Faster checks: CI runs the tests a change affects first (the last run's failures, the changed tests, and the tests that import a changed module or name a changed page, address or text) and stops there when one fails; otherwise the whole suite runs as before. On the owner's PC the previous run's failures also run first inside the full run, and a line says within minutes whether they failed again.

## 0.86.0 — 2026-12-08

Owners' questions and the association's email now share one Inbox and owners' questions are private to whoever asked, letters use far less paper, everyone can pick a color scheme and dark mode, one choice of email or mail covers everything the association sends, more people can sign in with a code by phone, and outgoing messages read more warmly.

- New: one Inbox for the board and the manager. Owners' questions from the portal and email to the association are in one list, each marked "Portal form" or "Email", with the filters Needs reply, Mine, Owners, Vendors and other, Unmatched senders and Records requests (each with its legal deadline). The email folders sit below the filters as before. It replaces the separate "Owner questions and problems" and "Inbox" entries; old links and bookmarks still work.
- New: "Turn into an owner question" on an email from an owner the portal recognizes, in one step. The board's reply then reaches the owner on the portal and their usual way.
- Changed: owner questions are now private to the person who asked, like email. Joint owners and household members see one only when its sender checks the new "Share with my household" box (off by default). Questions sent by email, and every question asked before this release, are private to their sender, who can share or stop sharing any of them from the question's page. The board can choose whether board members and staff who live at a home see that home's private questions.
- Changed: when a board member, the manager or a reviewer replies to a thread email, the reply is posted on the thread for everyone on it to see, but only when the mail server confirms it came from their own sign-in address. Anything else waits in their My items for them alone to post or disown. Thread emails to the board say so, and internal notes are written only in the portal.
- Changed: an owner question has one place for messages, its conversation. The first reply from the board moves it to In progress by itself, "Mark as resolved" needs no note, and "Ask the owner for more" is gone. The board sees who asked, and each email greets its reader by name.
- Changed: email to a topic address from an unknown sender now stays in Other email; the board or the manager can move it to that topic's tab in one click (only to an address it was sent to), and it then reaches that address's usual readers.
- Changed: one choice for notices, statements and letters. Each person picks email or mail once on My profile, and everything the association sends follows it. The separate statement email and "Also mail me a paper statement" boxes are gone; existing choices were moved over, keeping paper wherever someone had chosen paper.
- New: household members and contacts make the same choice; it decides whether they get the statement email. The board's person page and the register download show each person's choice; an upload never changes it.
- Fixed: My profile's "Same as my home's address" now offers each of your homes when you own more than one, and post goes to the one you pick.
- Changed: until the association mails statements, choosing mail keeps your statement coming by email. Becoming an owner asks your delivery choice again: a choice made as a household member or contact does not carry over.
- New: changing a co-owner's name to one that looks like a different person asks "Are you trying to change ownership?" and can start the deed-change request for that home; otherwise the board sees the request marked "Name looks like a different person".
- Changed: letters and statements are compact: smaller margins and type (never below readable sizes), so most statements fit on fewer pages. Tables line up on one grid, long descriptions wrap instead of being cut off, and payment slips print six to a sheet.
- Changed: a letter that goes through a print-and-mail service is laid out plainly behind the service's own address sheet, and emailed or downloaded copies leave no gap for an envelope window.
- Changed: "Print on both sides" is now on by default for paper mail. Settings someone already saved keep their choice, and it can be switched off for one mailing.
- Changed: anyone without a board, office, manager, committee, auditor or sysadmin role can now choose sign-in codes by phone, including someone invited before their home is recorded. Board and staff still cannot.
- New: color schemes. Everyone can choose Light, Dark or their device's setting, and one of seven color schemes (Oak Green, Creek Blue, Slate, Teal, Walnut, Rose, High contrast) on My profile, Appearance; the leaf logo and tab icon follow. Each site has a default scheme: the live portal Oak Green, the development site and the test box Creek Blue, so they are easy to tell apart. Printed letters and emails keep the usual green letterhead.
- Changed: the colored bar at the top of the development site and the test box is gone; their browser tab is still tinted, and the test box keeps its red banner.
- New: when codes by phone are not offered to someone, the board sees why on the person's page and on Invitations (switched off, not connected, a board or staff role in the last 30 days, or the pre-launch mail hold). Before go-live, the option reads "available after go-live" and sends nothing.
- New: the test phone for texts and sign-in codes on a test system can be set on Server tasks, Testers (sysadmin only; shown only as its last four digits). It is never used on the live portal.
- Changed: emails, texts and push messages are reworded to be warmer and plainer, without the portal's internal terms. When checks are the only way to pay, letters and emails now say "To pay, mail a check." Legal and official notices (votes, elections, meetings, budgets, statements, collection, transfer and violation notices) are reworded in tone only, approved by the owner; every fact, deadline, amount and right is unchanged.
- Changed: approve and decline buttons sit on one aligned row with the reason box, the same size, on the home page's "Changes requested by the owners" card and the capital contribution, payment plan, write-off, reimbursement, Stripe difference and reversal cards; an owner's reason shows once.
- Changed: "Kind" is "Type" everywhere you read it (labels, filters, columns, emails, PDFs and the manuals), for example "Project type" and "Work type".
- Changed: on Server tasks, "Start…" is "Set up" and "Start" is "Run", both the same size; buttons lose their trailing "…".
- Fixed: long choices (the homes to ask, how to mail a collections letter) no longer widen the page on a phone, and date fields are easier to tap.
- Faster checks: the migrated test database is kept between runs on the owner's PC and rebuilt only when a migration or package changes; the slowest single tests are split per page or made smaller with the same checks; demo and persona worlds are built once and shared.

## 0.85.0 — 2026-12-08

The portal can be switched to production from the browser, with held mail reviewed before it goes out; every role is now tested against every feature; and owners' own matters and executive sessions are guarded more tightly.

- New: Server tasks → Make this the production site (a sysadmin, after a fresh passkey or app check, types PRODUCTION). It checks first for demo data and test keys, keeps the pre-launch mail hold on, and emails the board before and after. If the portal does not come back healthy, the earlier settings are put back.
- New: opening mail to the community now shows what the mail hold kept back (grouped, with recipient, age and subject). A board member ticks what to send after a fresh check; the rest is discarded. Sign-in codes and links are never kept, because they expire. The board gets a summary by count.
- New: a fictional community of 33 people in every role and household shape now walks nearly every feature in the test suite, about 6,000 scenarios. Deliberately breaking a rule makes them fail, which shows they really check it.
- Changed: the auditor no longer sees executive-session meeting pages, minutes, packets or resolutions; other board records stay visible to them.
- Changed: people from a home the committee or the board put on an ARC request's acknowledgement list, including one they added by hand, step back from reviewing that request. Board and staff can't add their own home to the list.
- Changed: an ARC reviewer's printed blank application is truly blank. Only the board and the manager can print one with the owner's name.
- Changed: refusing someone a step on their own home is now recorded in the audit log in two more places: signing a written consent, and adding their home to an ARC request's Affected homes.
- Fixed: the board could not save the offices' duties, the 1099 categories or the tax accounts that don't count toward exempt income (a check meant for charge names refused them). The duties link on Who can do what now opens the right Setup guide step.
- Fixed: with Work orders switched off, sending a work order and its PDF and files still worked. They are now off too.
- Fixed: a sale recorded by the portal itself (demo data, an import) failed when a capital contribution rule was set.
- Fixed: rotating the server's secret key now puts the old key back if the portal does not start.
- Release review (0.84.0): a sole board member's step is refused if a second member was seated a moment before. A board seat ended by merging duplicate people is now recorded like any other seat end. Phone-code setup finishes only with a usable second check.
- Release review (0.85.0): the auditor no longer reaches the private part of an open meeting either (its executive-session minutes, private items' attachments, and a board packet copy without them); a sole board member's solo steps are recorded only when a step is actually taken; opening held mail refuses if more arrived after the review ("review again"); an ARC reviewer's blank form shows neighbors by address only; free-text rules refuse invisible and line-breaking characters; the portal itself cannot record an exemption from a capital contribution.
- Release review (0.85.0), M2 fixed per the owner: a home the applicant adds to their own ARC acknowledgement list is still asked, but no longer takes a reviewer or board member off the request (only homes the committee or the board add do). An applicant can add at most 20 homes, and can't remove one the committee or the board added.
- Release review (0.85.0, L3, owner's choice): messages the mail hold keeps are discarded automatically after 60 days, so personal details in them aren't kept for months; opening mail shows how old the oldest waiting message is.
- Faster checks: the test database now runs in memory, and every test run lists its 25 slowest tests.

## 0.84.0 — 2026-12-08

A board of one can do everything, invitations are now a warm welcome, homes' neighbors can be uploaded, and the sign-up pages are fixed.

- New: when there is only one board member, they can complete every board step alone, including steps about their own home and steps that normally need a second board member. Each one needs a fresh passkey or app check, is recorded, and is listed for the next board member, who confirms they have read the list. A banner reminds the sole member. Removing a colleague's seat does not make you the sole member for 90 days.
- New: invitations are the welcome letter. An owner gets the board's welcome letter with their home and dues and a "Create your Account" button; household members and tenants get a new "Welcome letter for household members" (no dues), which the board can edit on Letters and certificates; anyone without a home gets a short, friendly invitation from the board. Every invitation and reminder says how to check it is real.
- New: Import home neighbors from a spreadsheet (left, right and also-affected homes), with a check page, differences shown side by side, and a download of the current list in the same format.
- Changed: the board menu runs work sections, then Community, Settings and Server; it is more compact on a computer, and "Manage" is gone from the Publish and decide labels.
- Fixed: during sign-up the logo and background were missing; the second step is now "Add a second check" and fits on the screen; setting up codes by phone ended on an error page instead of finishing; its button now says "Confirm the code".
- New: whenever the board approves a sign-in reset, the person whose sign-in it is gets an email straight away (no code in it), so a reset they didn't ask for never goes unnoticed.
- Release review: a sole board member can only add themselves to a home with no owner (or their own home from the register) and only become a contact on a home they own; ending a colleague's seat with a future date no longer shortens the 90-day wait.
- Fixed: meeting notices read "notice of the annual owners' meeting" (was "a annual").

## 0.83.0 — 2026-12-07

One approval for every owner communication, with email and paper as delivery methods; a pre-launch mail hold for the live portal; a homes and owners upload that handles real registers; and a Setup guide in a logical order.

- New: owner communications (meeting, budget and special assessment notices, and announcements also mailed to paper homes) are one record with one approval by a board member other than the writer. Email and paper letters go out from the same record with the same facts, each home's delivery shows on the communication's page, and a bounced email queues a paper copy. Letters not marked mailed bring reminders on day 3, then every 3 days (at most 3), and stay in My items. The manager can draft and print but no longer sends meeting notices alone.
- New: every printed letter has a clear box on page 1 asking owners to switch to email to save the association money, with a QR code.
- New: monthly paper statements are prepared for paper homes with a balance owed (a Setup guide option mails them to every paper home); sending them through the print-and-mail service stays a board click.
- New: a mailed announcement's email carries the full text and a link, and the portal offers it as a PDF download (never attached).
- New: an optional governing rule, off by default: "A notice emailed to one owner of a home counts for every owner of that home". When on, the other owners get no letter; a bounce still sends one.
- New: a pre-launch mail hold on the live portal. Until a board member opens mail to the community, only board members and sysadmins receive email, texts and sign-in codes; everything else is held, counted and never sent later, and live paper mail is blocked. A banner shows it to the board.
- New: Import homes and owners accepts homes without owners and lots still being built (no address yet), and is forgiving with joint owners: a shared email goes to the first owner listed, small address spelling differences (Lane/Ln) are the same address, and repeated rows are skipped with a note.
- New: uploading the register again fills in missing emails, and every difference from the portal is shown side by side with "Keep the portal's" chosen by default; addresses, phones, mailing addresses and emails of owners not yet signed up can take the file's value. A change of owners is never applied from a file (record it as a sale). Download the current register gives the same spreadsheet format to edit and upload again.
- New: an "Email on record" box on a person's page, for the board, before the person signs up (with the passkey or app check); it cancels invitation links sent to the old address.
- New: homes without an owner owe no dues and do not count toward quorum or vote totals. A home's first owner pays the first month by the day ("Prorated: 11 of 30 days"); sales between owners stay whole months (a Setup guide option, on by default). Owners whose deed predates the portal's first charges are charged normally.
- Changed: the Setup guide is in seven plain sections, Your community first, with a new Homes and owners step; "Optional, later" is gone and seven steps are marked "Needed before opening".
- Changed: "Authorized contact" is now called "Household member", and the President's letter is now the "Annual Board Letter".
- Fixed: the virus scanner now loads new signature downloads without a restart (it could miss an update for up to 12 hours after the server restarted).
- Changed: the installer shows what it is doing and a "Still working" line every 30 seconds, so a long step no longer looks stuck.
- Release review: adding emails from a re-uploaded register now asks for the passkey or app check, and skips the importer's own household; an election's eligible homes are locked once nominations close; the scanner check reports a problem if new definitions never load; the installer stops cleanly when interrupted; the register download reads back exactly.

## 0.82.0 — 2026-12-07

Special assessments reach paper homes and show in My account; household RSVPs include everyone at the home; committees can ask a home to bring something; the board can see how people sign in; and the sysadmin can export recent errors.

- Fixed: sending a special assessment's owner notice now also prepares the paper copy on Paper mail for every owner who gets notices on paper (once, even if the send is retried), linked from the assessment and waiting in My items. Before, the emails went out and no mailing was queued.
- New: My account's Upcoming charges lists every special assessment installment not yet posted, with its due date and amount, marks which charges automatic payments pay (installments never are), and draws any credit down in date order. The home page's next payment includes an installment due with the monthly charge and says what autopay covers.
- Fixed: RSVP for your household lists everyone on the home's record, whatever the ownership type (sole, joint, trust or company) and the account's authorized contacts, with or without a portal login. The board's page for a home warns when the recorded ownership types disagree (a warning only).
- Changed: the Calendar's event cards no longer have "Cancel this event"; cancel it from the event's own page.
- New: a committee running an event can ask a home to bring an item. The home is emailed, sees it in My items and on What to bring, and can accept, change or decline it (a decline emails the committee).
- New: People shows each person's sign-in methods (passkey, authenticator app, text message), and the board can download the list as a spreadsheet file. No phone numbers or secrets are shown.
- New: an optional "Encourage stronger sign-in" feature (off until the board turns it on). Homeowners who sign in with text-message codes are invited to add a passkey or authenticator app; nothing is blocked and codes stay as a backup.
- New: Server → Error reports for the sysadmin: recent problems and failed background jobs, grouped, with an export to send for faster fixes. It keeps no names, addresses or other personal details, and entries older than 7 days are removed every day.
- Changed: the Cloudflare set-up tool no longer tries to turn on Bot Fight Mode for the live site (owner decision: it would need a Cloudflare script that the portal's security settings block); it reports the setting instead. The set-up guide adds a go-live step to remove the pre-launch redirect to the Facebook group.
- Tests: the update-log task test now starts its helper the same way as the other server-agent tests, so it also passes on the owner's PC (it had only ever run on GitHub's machines).
- Release review: error reports keep only event names, never a log message's wording; an ask to bring something is emailed only to people who can see the event, and can't be answered by someone who sold the home; the household RSVP no longer says a login is suspended; the stronger sign-in counts include people who also removed phone codes; a special assessment notice interrupted part way still reaches everyone, once.

## 0.81.1 — 2026-12-07

Maintenance: the project standard 1.6.2.

- The project's build checks follow version 1.6.2 of the owner's project standard (was 1.5.3): the shared checks it borrows are pinned to that version, and its shared regression tooling is updated.
- A full check before a release is now due when the newest one is more than 14 days old (was 7), as the standard now says; the other rules are unchanged.
- Nothing in the portal itself changes.

## 0.81.0 — 2026-12-07

An Our community page for everyone in the neighborhood, and a "Sometimes needed" choice for township permits.

- New: an "Our community" button on the homeowner home (beside Update my phone and email) and an Our community page in the Community menu. One page shows what's coming up (with RSVP and What to bring), votes and surveys open now, the committees with their purpose and members, how many neighbors share their details in the owner directory (a count, never names), places to book, community projects and the latest announcements. Each card appears only for people who may open its page and only when its feature is on.
- The homeowner home's task buttons always sit two to a row with no half-empty row.
- New: township permit rules for ARC project types have a fourth choice, "Sometimes needed: check with the township for your project". It is advice only: owners are told to check with the township for their specific project (with the board's note), the committee sees "Permit sometimes needed (advice shown to the owner)", and it never holds up an approval. The committee can still approve pending a township permit when a project needs one.
- Project rule: every new feature updates the persona tests and the manuals in the same release.
- CI: the full test suite runs on Bruce again for releases. Every release's security review note matched none of the CI path groups, which counted as a dependency change and sent the whole suite (about 50 runner-minutes) plus the page crawl to GitHub's runners on every release.

## 0.80.0 — 2026-12-06

Show the last update log from Server tasks, and installs that say why they stopped.

- New: Server tasks → Show the last update log. When an install says "Not installed", a sysadmin can fetch what the server wrote during the latest update and read it (or copy it) in the portal; email addresses, keys and passwords are hidden before it leaves the server, and the text is cleared after 7 days. System status links to it after a failed install. The board can read it too.
- Fixed: an install could stop after a few seconds with "Not installed: ... still running" because the update wrongly decided only documentation had changed and skipped the rebuild. It now always rebuilds when program files changed.
- Fixed: an update on a server running a test version newer than the release no longer stops without restarting when that test version had not finished starting.
- Changed: when an install does not happen, System status now says why in plain words (for example the server could not reach GitHub, or the server's copy has local changes) instead of one general message.
- Changed: on the payment page, "Change what to pay" now reads "Choose a different amount to pay".
- Fixed: on an iPad the menu now reaches the bottom of the screen while you scroll, and the Server heading's arrow lines up with the other sections' arrows.
- Release review: a release install never builds a commit made on the server itself (it stops and says the server's copy has changes); the update log hides more kinds of keys and passwords and also IP addresses, and the portal checks it again with the same rules; a program file moved into the documentation folder still counts as a program change.

## 0.79.0 — 2026-12-06

A Masking choice for Microsoft Clarity, and readable Clarity recordings of the test portal.

- Microsoft Clarity has a Masking choice: Strict (everything masked, as before) or Show the portal's own wording, which lets recordings show the menus, headings, buttons and form labels while names, addresses, amounts and everything typed stay masked. A board member or the sysadmin changes it; the board is emailed.
- The test portal's styling files can be let past Cloudflare Access (a sysadmin edge option), so Clarity recordings of the test portal show the real page layout. Pages, sign-in and records stay behind Access.
- Release review: a form label changed on the page itself stays masked; the wording choice holds for the whole page; the edge tool refuses the live portal's address as a test host or exception.

## 0.78.0 — 2026-12-05

Clearer menus (Settings, Server, Committees, My committees, Setup guide) and a Search section on Site use.

- The board's "Admin" menu heading is now "Settings": one link straight to the Settings page, which groups its pages under seven headings (Setup; Home requests (ARC); Letters and mail; Places and bookings; Records and privacy; Look and features; Board rules and backup). The manager and auditor find Community settings under Settings.
- The sysadmin's "Admin" menu heading is now "Server" (System status, Server tasks, Keys and connections, Incidents, Site settings).
- Sysadmin activity is now the "Sysadmin activity log", on the Association overview beside What happened.
- New Association > Committees for the board: create committees, change their settings, decide proposed sender names, appoint and end members, retire them. A committee's own page keeps its work (discussions, events, tasks, surveys, documents) without the board's setup buttons.
- New "My committees" in the Community menu for people on a committee, opening each committee's page.
- The Community setup wizard is now called the "Setup guide".
- The board's menu reads Manage announcements, Manage calendar, Manage documents and Manage resolutions and policies, so they are not confused with the owners' pages of the same name.
- Site use has a Search section for the board: how many searches are made each day by role and on phones or computers, how many find nothing, how often a result is opened and which type (home, person, document, request and so on), and the words people search for.
- Search words are kept lower-cased with numbers, email addresses and phone numbers removed before anything is saved, are shown only when 3 or more searches used the same word, never record who searched, and are deleted after 90 days; search counts are kept 13 months like the rest of Site use.
- Search words are listed only when 3 or more searches on at least 2 different days used them, and words containing any kind of numeral are dropped (release review). Search words are never copied to the test system.

## 0.77.1 — 2026-12-05

- What to bring: "I'll bring something else" now asks how many, and the line reads "Tents ×3 · Test User" on one line, like the sign-up list. You can change how many with Change, and the printed "Who's bringing what" shows the number.

## 0.77.0 — 2026-12-05

Saved bank first on My account, household RSVPs and a "What to bring" table with printouts, phishing warnings and type-ahead filing in the inbox, and Site use with optional Microsoft Clarity.

- My account: when you have a saved bank, the one-time payment shows only "Pay from <your bank>"; "Choose other payment methods" shows a new bank account, debit card or credit card. "Remove saved bank" is now in that card, and the separate "Saved bank … (saved by you)" line is gone.
- My account: automatic payments now read "Autopay: Monthly" or "Autopay: Yearly" (green) or "Autopay: Off" (red) instead of "On".
- Dashboard: the balance card says "Pay now" only when something is due or your next payment isn't covered by your credit; otherwise it says "My account".
- RSVP for your household: answer Going, Maybe or Not going for yourself and the other adults in your home who have a portal login, on one line each, and add how many others are coming (adults and teens, kids 5–12, under 5; numbers only). Either adult can change both answers; the other gets an email, and the page shows who changed it last. Tenants' households work the same way.
- Event totals now count people ("Going: 7 people (4 adults and teens, 2 kids 5–12, 1 under 5)"), and an event's limit counts everyone coming.
- The committee running an event and the board see a head count per household and can print it.
- "What to bring" is now a sign-up table: each item with how many are requested, who is bringing how many, and what is still needed, with "I'll bring" for the rest; it fixes the board view where the item's text was squeezed to one letter per line.
- "Print list" gives the committee and the board a "Who's bringing what" sheet in the community's style, with an Arrived tick box for the day.
- The sign-up sheet is now its own step on the event's page ("Add a sign-up sheet", then "Add item"); the event form no longer has an "Items to bring" box or a guests box.
- The large "Spending goes to the board" banner is gone from the event and committee pages (a committee still cannot approve spending).
- A committee's settings panel, and every other form in a side card, is one tidy column with shorter help.
- Inbox: File under now finds items as you type (home, person, title or number), on the Inbox list's "File the selected…" and on an email's "Add to an item"; the Find buttons still work without JavaScript.
- Inbox: emails that look like phishing show "Possible phishing" with the reasons in plain words (a look-alike of the association's or a known contact's domain, a board member's or the association's name from an outside address, a link that shows one site but goes to another, payment or bank-change wording, urgent wording, a failed or missing sender check). It is a warning only: nothing is deleted or blocked.
- Inbox: the mail server sender check now uses the Public Suffix List to decide which names belong to the provider.
- Inbox: saving an emailed address onto another owner is refused when that address already belongs to you or your household.
- Microsoft Clarity can be switched on by a board member or the sysadmin under Settings, Microsoft Clarity: enter the Clarity project ID and tick the box. It is off until then; all text and typing are masked, and it never runs before sign-in or on sign-in, payment, voting, document, inbox, Keys and connections or system pages. The board is emailed at each change, and the Help page says so while it is on.
- New Site use page for the board (Settings, Site use): which pages people open, where they go next, first pages and quick exits, dead ends, phone versus computer, pages not found or refused and forms sent back, with dates, role and device filters and a CSV download. Counts only, never who; any number under 3 reads "fewer than 3"; kept 13 months.
- The Help page explains how the portal counts its use.
- The Community setup wizard has a new optional step, Site use and Microsoft Clarity.
- Security review fixes (`regression/reviews/release-0770.md`): a home's new owners or tenants start with a fresh RSVP (never the last household's counts or name); Clarity never runs on a search or on pages that name people; a hostile email cannot slow the phishing check; Site use hides any number that could be worked out from the others.

## 0.76.1 — 2026-12-05

Payment cards stacked; Save this bank ticked by default, and the payer is told when it is saved.

- The ways to pay on Make a Payment now sit one above another on every screen, never in two columns, with the Cheapest one at the top; the others keep their usual order (owner, 2026-12-05).
- "Save this bank for future payments" starts ticked on the Bank account card (owner, 2026-12-05). Payers can untick it; Stripe still asks them to agree to the standing debit authorization before anything is saved.
- Saving a bank now tells you so (owner, 2026-12-05: removing a bank and saving another showed nothing). Payment status says "Saved for future payments: <bank>", or, while a bank payment is still clearing, that the bank will be saved once it clears; you also get an email when it is saved. A bank is only kept once its first payment clears, which is why it can take a few days.
- Security review and bug review fixes (`regression/reviews/pay-cards-0761.md`): while a sign-in recovery lock lasts the save box is not offered (it would have refused the payment); a second payment saving the same bank says saved; an old payment's page says a removed bank is no longer saved; the email skips inactive accounts and can never stop the bank-payment check.

## 0.76.0 — 2026-12-04

Pay from a saved bank, the HOA's processing costs with a Cheapest badge, and Hostinger email checks.

### Added
- Pay from a saved bank account (D-SAVED-BANK). On a one-time bank payment, ticking "Save this bank for future payments" keeps the bank, once that payment is paid and Stripe's bank authorization checks out. Later payments offer "Pay $X from <bank> ••1234": a confirm step, then the debit, with no Stripe page and no new bank verification. Only the bank name and last four digits are kept. Remove it any time on My account. Only the person who saved it can pay from it.
- If a debit from the saved bank fails or is returned, the bank is removed at once, you are emailed, and nothing is retried. A sale of the home removes it, and the buyer never sees it.
- One-time payment: under each Pay button, "HOA costs: $X" shows what that way of paying costs the association to process. It is set per method in Community settings and on the setup wizard's payments step (percent plus fixed fee, optional cap; defaults: cards 2.9% + $0.30, bank 0.8% up to $5.00). It is shown only when "Show HOA costs to payers" is on, which is off by default (D-B076-COSTS).
- A "Cheapest" badge marks the single cheapest way to pay (lowest total, then lowest HOA cost), whether or not the costs are shown. A saved bank's card shows its HOA cost as a bank payment and takes the badge on a tie with a new bank payment.

### Changed
- Credit card surcharge: never more than the association's cost of accepting the card for that payment (it was a flat 3%, which on payments over about $2,300 could exceed the cost). Payments up to about $2,300 are unchanged; for example, $5,000.00 now carries $149.64 instead of $150.00. If the board lowers the credit card cost, the surcharge follows, and a cost of 0 means no surcharge.
- Checks: no time limit under 3 hours on any automated check or test run (owner).

### Fixed
- Inbox emails from Hostinger showed "Not checked" even when Hostinger had checked them. Its servers sign their check under hostinger.io, which is now trusted. The daily connection test no longer briefly forgets what it learned about the mail provider.

### Unchanged
- Bank and debit card payments stay free, and the HOA costs shown are never added to a charge.

### For the sysadmin
- Action needed (before saved banks are used): the Stripe restricted key needs Mandates: Read for saved banks. Customers, PaymentMethods and PaymentIntents need Write, as for automatic payments.

## 0.75.0 — 2026-12-04

Committee events with a sign-up sheet, type chips on the calendar, and a clearer ARC process: township permit rules, the approval wording owners acknowledge, and reminders.

### Added
- Committee events: a committee has one way to add an event, with the full event form (title, times, place, join link, description, who sees it, RSVPs and items to bring). Committee members can change every detail of their committee's events until they start.
- Sign-up sheet: committee members list what an event needs and how many (for example "Chairs x10"); owners sign up for an item and a quantity from the event page, never more than is wanted, and can change or remove only their own line. A committee member can add a sign-up for an owner.
- Calendar type chips: every calendar row and event page shows what kind of event it is (Social, Board meeting, Annual meeting, Special meeting, Executive session, Committee meeting, a committee's name, Community), always in words as well as color.
- ARC application form: the kinds of project and where on the property are shown as tiles that are easy to tap on a phone.
- Township permit rules: on ARC request types the board sets, for each kind of project, whether a township permit is never needed, always needed, or needed above a size.
- A township permit the board requires is needed for full approval: owners read this in plain words on the form and on their request, and can upload their permits at any stage, kept apart from plans and photos. Until the permit is on file the committee can approve only pending the permit; a request that runs out of review time is approved pending the permit, never fully.
- The size of the project, where a rule depends on it, is shown to reviewers, in the export and on the decision letter. Owners can give or correct it until the committee decides; reviewers see every change.
- Every ARC approval carries "About this approval", wording the board sets on ARC approval wording; each approval keeps the wording it was sent with.
- The approval email now has the decision letter attached as a PDF, for owners who chose email for official notices. Owners who chose paper get the letter by mail instead.
- Owners acknowledge the approval on the request page ("I have read and understand this"). One owner's acknowledgment covers the home, and it also covers the full approval after a permit when the wording is the same. It does not hold anything up.
- Reminders: owners who have not acknowledged are reminded by email every 3 days, then weekly after 30 days. Reminders pause during an appeal and stop on acknowledgment, withdrawal, completion or sale.
- After 30 days without an acknowledgment, or at once when nobody at the home gets email, the board sees it on My items and can stop the reminders.

### Changed
- ARC request pages: acknowledging the approval and uploading or checking a permit sit at the top with the next step when they are yours to do; otherwise they are with the details beside the conversation.
- Checks: the page crawl that runs before each release may take up to 30 minutes (it had grown past 15).
## 0.74.0 — 2026-12-04

A faster Inbox: one-click filing, board filing rules, saved replies, who is handling what, conversations, snooze and reminders, age colors and a daily Inbox email.

### Added
- Inbox, one-click item: when the sender has exactly one open item, the subject names one of their items, or a board filing rule suggests one, the email shows a single "Add to <item>" button. Nothing is added until someone presses it.
- Inbox filing rules (Community settings, Association inbox): the board can say that mail from an address or a domain, or with certain words in the subject, gets a tag checked in advance (or just suggested) and a request, ARC request, notice or work order suggested. A rule never files anything by itself. Rules are switched off, never deleted.
- Saved replies: the board keeps text for common answers. Staff pick one in the message box of a request, ARC request or notice. The person's name, their home and the board's name are filled in, and the text is edited before Send. Nothing is ever sent from a saved reply by itself, and owners never see the list.
- "Jane is handling this": a board member or the manager can say they are handling an Inbox email and the rest of that sender's waiting emails. The list, the email page and the Inbox count show who has what. Someone else can take it over only with a note, and the person who had it is told.
- Conversations: the Inbox shows one row per conversation with a count, one sender per row, so a neighbor's "Reply all" stays on its own row. Choosing the row files all of them. The email page still lists the other replies in the conversation.
- Snooze and reminders: the board and the manager can snooze a waiting email until a date. It leaves the list and the count, then comes back for everyone and in My items for whoever snoozed it. Anyone who sorts the Inbox, ARC reviewers included, can set a follow-up reminder for themselves. Notes on a snooze or reminder are seen only by the person who wrote them.
- Age colors: waiting email is listed oldest first, and each row says how long it has waited ("answer soon", "past the 30-day response time") in words as well as color, against the records response time.
- A daily Inbox email to each board member: how many emails are waiting, how old they are, who is handling them, and links to the oldest. It never includes a subject, a sender or any message text. Each board member can turn it off for their own login on the Inbox page. On the test system it goes to testers only.

### Changed
- Filing several Inbox emails at once refuses any email from your own household (another board member or the manager files it) and files the rest.
- The association name at the top of the menu now wraps onto a second line instead of being cut off with "…".

### Fixed
- Inbox: after "Find items" or making a tag in "File the selected…", the tabs (Held replies and the others), filters, pages and search box gave a "405" error page. They now go back to the Inbox.

## 0.73.0 — 2026-12-04

Easier item pages and Inbox filing, and replies to several people on one conversation.

### Added
- Item pages (owner requests, ARC requests, notices, work orders and committee topics) use the whole screen: the conversation is the main column, with the status, next step and details beside it on a wide screen. On a phone everything is one column, with the status and next step first.
- Messages look like a chat: yours on the right, everyone else's on the left, with the name and time shown once for quick messages from the same writer. Internal notes look different and are never shown to owners. Bubbles keep their light colors in dark mode so the text stays easy to read.
- Inbox, Link and Add to an item: "Add to an item" lists the sender's and their homes' items (open first, closed under "Show closed"), with a search for any other item. "Link to a person" only shows when the sender is not known, and "Not this person?" fixes a wrong match.
- Inbox, file several at once: tick several emails (or all on the page) and "File under…" one item of any kind. Mail the server could not check is always filed as the board's own note, never as the owner's words.
- Inbox tags: the board keeps a list of tags (for example Maintenance or Snow removal), every filed email gets at least one, tags can be changed later with the history kept, and Filed can be counted and filtered by tag.
- Inbox count: the Inbox menu entry, its tile and the phone tab show how many emails are waiting, for the people who read the Inbox.
- Replies to several people: the board or the manager can send a reply on a request, ARC request, notice or work order to more people. Portal members get the usual notice to read it in the portal; anyone else gets the text by email with their own reply address, so their answer comes back to the same conversation, marked "From outside". On ARC requests and notices only a board member adds people.
- An outside person's reply address stops working 180 days after the last email sent to it, when the board takes them off, or when they reply STOP (each email to them says how).
- Anonymous mode: the board can turn it on for a conversation so homeowners see each other as "Another Homeowner", on the page and in emails. The board still sees names. At the High security level, turning it off needs a second board member.
- Owners are told who was added to their conversation ("<name> was added to this conversation"), respecting Anonymous mode.
- A message from an outside person or an added person can be discarded as spam or phishing, with the option to block the sender. It is hidden from everyone off the board side and kept for the record.

## 0.72.1 — 2026-12-04

Four owner-reported fixes: a clearer Portal update card, open incidents at the top of System status, a more honest "New since" count and a committee's proposed sender name in My items.

### Changed
- The Portal update card on Server tasks now matches Backups and shows what is running (the version, with the build in small print), the newest release (or "Same as running"), when the portal last checked for updates and how the last update went, with an OK, Update available or Needs attention label. A check older than a day, or a server agent that is not answering, is shown as out of date instead of "Up to date".
- From the card, a sysadmin can Check now, Install now or Install tonight (both open the release notes first, as on System status) and cancel tonight's update. Each returns to Server tasks. Board members see the facts only.
- Open incidents now lead System status instead of sitting in the middle of the folded sections. With none open, the Incidents and timeline card says so and links to declaring one.
- The dashboard's "New since" counts only owner requests and architectural review submissions that still need the association's action.

### Added
- A committee's proposed sender name now appears in board members' My items under Committees ("Sender name proposed for the Social committee: ..."), with Accept or decline on the committee's settings. The member who proposed it never sees it as their own to decide.

## 0.72.0 — 2026-12-04

A social committee: its own events, announcements, bring lists and bookings, with spending still decided by the board.

### Added
- Social events: members of a social committee create, change and cancel their own events, set limits on RSVPs, guests and volunteer slots, and see who answered, without board sign-off. Other committees and non-members cannot.
- The committee's own announcements go out without board sign-off. Each email shows the committee's sender name with the association's usual address.
- Bring list for each event: owners sign themselves up, and a committee member can add a line for a current owner. Each line shows "Added by" and, after the person edits it, "Changed by".
- Committee bookings of common areas for events do not count against any member's home's monthly limit and show as booked for the committee. Only members of an active social committee can book this way, and each booking is tied to one of the committee's upcoming events.
- Budget line view: the committee page and the spending page show the committee's budget line. Spending still goes to the board; a committee holds no spending approval.
- A sender name for each committee, set by the board (a committee member may propose one; the board decides). It uses the same address, and replies land on that person's conversation with the committee in the association inbox.

### Fixed
- The security review's five findings (three medium, two low) are fixed in this release: committee roles, bring-list lines in another person's name, sender-name look-alikes, committee replies and booking limits.

## 0.71.0 — 2026-12-04

Documents you can send, a guided board meeting, paper ARC forms by email, and a round of inbox and phone fixes.

### Added
- Send PDFs through the print-and-mail service with progress: the page shows "Sending letter N of M" while the background worker sends, keeps going after a restart, and never sends the same letter twice. Owner documents (violation notices, collection letters, ARC decision letters, resale certificates, payment plan agreements, ARC neighbor sign-off forms) can be sent by email or mail from their own pages.
- Guided meeting: the chair starts the meeting, board members check in with "I'm here", the chair moves item by item, and each member votes on their own device. A member on the phone can be marked present by phone and confirm their recorded votes later. A read-only screen-share window is ready for Teams or Zoom.
- ARC paper forms through the association inbox: a form emailed to the ARC address becomes a request the board can review, with the paper form attached.
- ARC requests can have more than one project type and location, with multi-select that works on a phone, a progress bar while large files upload, and a printed form.
- No page waits on a slow job: long work (notices, statements, books packages, bank imports) runs in the background and the page shows its progress.
- Letters carry what they say is enclosed (the statement with a delinquency notice), and welcome and statement letters now say to pay online first.
- Association inbox first connection: one sysadmin with a fresh check connects it, and it is live once its test passes; the board is told.
- Inbox: delete or block filed junk, and save an email address for a person with one board member.
- Inbox sender check for Google and Microsoft 365 mailboxes.
- Test-system inbox mail: the inbox test email reaches its mailbox on a test system.

### Fixed
- System status "Online payments" opens the Stripe differences.
- The setup step is titled "Association inbox".
- The Board Mode switch link is readable in dark mode.
- "Make it a new item" explains plainly when a request is for your own home.
- Long status labels and web addresses no longer run off the screen on phones.

## 0.70.0 — 2026-12-04

The association's shared email inbox, so email from owners lands in the portal instead of a personal mailbox.

### Added
- Association inbox (off until the board switches it on in Features): the portal reads one association mailbox, and email to the board or to a topic address (for example ARC or records) is matched to the right owner and conversation. Nothing is ever deleted from the mailbox; the portal moves what it has read to a "Portal imported" folder.
- Replying by email: an owner can answer a portal email, and the reply is added to the same conversation. An email can only add words; it never approves, votes, pays or changes anyone's details. A reply that cannot be checked as really from that owner waits in the Inbox until a board member or the manager confirms it.
- Board replies go out as one voice, "the board", from a reply address that works, so the owner can answer.
- The Inbox page (Association menu) for the board and the manager, with a tab for each topic address, Held replies, Other email and Filed. An email can be added to an item, turned into a new request, linked to a person, or filed. Junk in Other email can be blocked (a sender or a domain) or deleted. Authorized ARC reviewers see only the ARC tab.
- A person's Communication page shows what was sent to them and what they sent back.
- Community settings, Association inbox: the management company name, how long to keep emails, topic addresses, the block list and a purge of old originals (a fresh check, and a second board member at the High security level). The Community setup wizard has an optional "Association inbox" step.
- Owners see the association's topic addresses on Help, on My requests and in the welcome letter.
- Online payments: each difference with Stripe can be explained and closed; a board member writes the reason and a second board member confirms; closed ones stay listed.
- A fresh start of the test data closes, in Stripe test mode only, the differences left from before it.

### Changed
- Saving a new email address for a person from the Inbox needs a second board member with a fresh check.
- The inbox spec in the documentation now describes what was built.

### Fixed
- ARC neighbor reminders: the page says who was emailed, who was not because they were emailed in the last day, and who has no portal login (it said "Reminders sent" even when nothing went).
- Paper statements sent through a print service (PostGrid, Click2Mail): each home now gets its statement with the covering letter; before, only the letter was sent.
- President's Letter: the fact sheet now includes years from the imported history (marked as such, with the accounting basis), and a year that straddles the start of the books counts each part once.

### Security
- Association inbox: an email with an impossibly long sender address no longer stops the inbox from being read or fills the server's disk; it waits in the Inbox as from an unknown sender, and any one email that cannot be imported is skipped and left in the mailbox instead of being read again every two minutes.
- Association inbox: a staff member can no longer put words or a new request in an owner's name just by linking an email to them; unless the email is confirmed as that owner's, it goes on as the staff member's own note, or a request marked "filed by staff", after a confirmation step.
- Association inbox: the mail server's check of the sender counts only when it names the sender's own domain, and notes inside that check can no longer be mistaken for a pass.
- Association inbox: old original emails are removed by when the portal received them, not by the date the sender wrote on them, so a backdated email is removed on time and the page no longer says one was removed when it was not.
- Association inbox: at the High security level a purge of original emails now goes to the board like other two-person changes: every board member is told, it waits in a second board member's My items, the proposer cannot approve it, and it lapses after 7 days if nobody agrees.

## 0.69.0 — 2026-12-04

Board decisions of 2026-12-03 on dashboards, menus, meetings and setup.

### Added
- Meeting workspace: in Board Mode a meeting is one page with the steps Notice, Agenda, Packet, Meeting and Minutes, showing what is done and opening the next step. The notice, the board agenda and the packet builder live there; their old addresses lead to their step. "See the page owners see" shows the public page (with the owner packet only).
- A formal vote whose quorum or pass rule has no value or no real citation warns the board, with a "Fix this rule" link, at Open voting and on the vote. The vote still opens; owners and the manager do not see the warning.
- The auditor starts on a read-only page with Audit export, Reports and General ledger.

### Changed
- One dashboard per mode: the dashboard shows only the mode you are in, and the switch moves between them. On board pages the mode banner is a one-line chip with the switch.
- A committee member who owns a home opens on committee work when reviews wait, with any balance owed as one line first.
- Menus are shorter and their labels match the page headings; Roll-out, Sign-ups and Invitations are one Invitations page; Welcome is part of Getting started.
- Community setup has two parts, "Before opening" and "Optional, later", each with its own count, a one-line note on what skipping a step means, and long steps split in two.
- A typed meeting agenda and the board agenda's items number as one list, on the page and in packets.

### Fixed
- "Record the board's votes" is offered only to who may decide (not the manager).
- "Send a new setup link" from Invitations returns to the list at one valid place on the page.

## 0.68.1 — 2026-12-04

### Changed
- Paper statements through a print service: one statement whose address cannot be read no longer holds up the rest. The service takes every statement it can read; the others are listed on the mailing's page with the address it tried and where to fix it, "Print the letters not sent" prints just those, and the home's account page says "Not sent" instead of "Mailed". A notice every owner must get (a meeting, vote or budget notice, a collection letter, certified mail) still goes to all owners together or not at all, so its mailed record stays true. An unreadable return address still stops any mailing.
- A home's account page: the "Statement for…" box also sends the statement (a calendar year, a fiscal year or a date range) by email or mail, through the same confirm page as Send statement. Sending covers the current owners; a former owners' statement is still downloaded.

### Fixed
- Paper mail through a print service: a return address or mailing address with the town on one line and "PA 16055" on the next now reads as a US address.
- The print service's address warning shows the address it could not read, and says when a letter keeps the address it was made with (an address-change letter or a seller's forwarding address), so changing the owner's page does not change it.

## 0.68.0 — 2026-12-03

Fixes from the walkthrough of 0.67.0: knowing where you are in a process, long pages that lead with what to do, plain words for each person, and one-step board decisions. Also the disaster recovery test's row count and paper mail addresses.

### Changed
- Where you are: each process shows its stage strip, who it is waiting on and "Skipped: not needed" for a step left out. The ARC review queue opens on Needs action with a Waiting on column. A budget moves Draft → Board approval → Adopted → Owners notified. A homeowner's request says "We have your request" and has a small Withdraw link. The completeness check of a home change request is one role's to-do (the manager, else the committee, else the board), and it passes to the next role when everyone in the first is recused on that request.
- Long pages lead with what to do: My requests, Votes and surveys (a short "Can't attend? Give a proxy" link), Finance overview ("To decide in <month>" first, sections folded on a phone), System status and Server tasks ("Do these first"), My profile (three parts with jump links), My account ("Selling your home?" under How to pay), Who can do what and Board permissions (your own role first).
- Words: a tenant's menu, dashboard and profile name only what a tenant has; a formal vote's rules read as one sentence; a proxy is explained once; a one-seat ballot says "Choose one person"; "Home change requests (ARC)" and "Owner questions and problems" are the names everywhere; Finance overview headings carry (receivables) and (payables).
- Decisions waiting for you: each row shows the amount, who asked and when it is due, with the choice and a note in the row; Submit stays in view.
- Workflow steps: one "What do you want to do?" form with one note; each button says what it sends the owner; violations read "Uphold the notice (board)" and "Withdraw the notice (board)".
- ARC: a decision panel shows your opinion, the votes so far and who voted; the rest folds away.
- Managing votes and surveys: one filter row, one set of status words, turnout and the next board action on each row.
- Invoices: "Approve $X" with Reject beside it, the facts in one box near the top; books details and Void under More. Checks: a voided check says what to do next; the date is asked once.
- Access review: the list first, four columns, only real problems flagged, each with an action.
- "Fewer than two people with two-step sign-in can act" is an Association health card on the board dashboard, no longer a to-do.
- Contract renewals: an overdue renewal can be snoozed for 30, 60 or 90 days or marked handled with a note (recorded and audited).
- A full event says Full and does not offer Going.

### Fixed
- Disaster recovery test: the row counts are taken before the files are restored, so restoring no longer adds an audit row that made one table "differ" from the backup; a difference now names the table and both counts.
- Paper mail through a print service: an owner's address typed on one line, with a lower-case state, or as the home's street alone now reads as a US address (the home's street gets the homes' town line); the return address falls back to the remit-to address when the letterhead has no "City, ST 12345" line.
- Confirmation questions on step buttons were never shown; they now ask before anything is saved.
- Security review (0.68.0): snoozing a contract renewal is the board's, as marking it handled is, and a running snooze cannot be extended, so a notice-to-cancel deadline cannot pass unseen (EXP-001, EXP-002, SEC-001); the snooze address is switched off with Renewals; a vote's rules sentence says a tie passes nothing ("and more than any other").

## 0.67.0 — 2026-12-03

Fixes from the fresh-eyes walkthrough of 0.66.1: money, phone layout, who can vote and counts, and the board's own pages.

### Changed
- Paying: the dashboard's pay card says "pay by check" when online payment is off, with the payee, mailing address and payment slip; view-only contacts see a home's balance for their information with no Pay button; the amount owed shows once.
- My account puts the amount due and how to pay first; the statement lists the newest line first and shows about three months, with the rest behind Show full year; interest and late fee lines read "Late interest on the <date> charge" with a Why? link.
- A former owner's history shows its balance in three plain lines and offers "Ask about my past account".
- No page shows a phone number to call; questions go through the portal.
- Budget and money: the tiles, the plain-words sentences and the spending bars give the same figures as the budget table.
- Votes and elections: contacts and others who can see a vote but not cast it are told so in a sentence, are not told to vote, and those votes are not counted in what waits for them. Who may vote is unchanged.
- "Waiting for you" means one thing: the menu badge, the dashboard and My items agree for every role. The committee member's switch names its two sides with their own counts.
- Month close: when the books aren't set up, one "Set up the books first" banner replaces the list of checks that cannot run; late fees read as one summary with Post all and a fold for each home.
- When the server's update agent is silent, Server tasks, Back up now and the disaster recovery test say why their buttons are off and offer the one fix that fits; the dashboard's failing checks each give one sentence and one button.
- Security level and Keys and connections speak plain words: internal code names and decision numbers are gone from every page, the email method in use has one status, and "Confirm it's you" pages name the change being confirmed.
- A meeting's page keeps the mode a board member arrived in.

### Fixed
- Phone: neighbor acknowledgment cards and the sign-in reset card no longer squeeze to one word or letter per line (every list row on a phone keeps room for its text); Record payments' buttons sit under the last check instead of covering it, and the amount fields say "Amount"; Dismiss, See all steps and the dotted finance words are at least 40 px to tap.
- Decisions waiting for you: the page title no longer carries a stray copy of a section; "identity checked: in person".
- Security review (0.67.0): a late interest line names its charges by today's grace period only when that rule has not changed since the line was posted, otherwise it reads "Late interest on overdue charges" with the posted calculation under Why? (BUG-001); only the newest interest lines are worked out on each page, so a long history stays fast (BUG-002); the reserve transfer stays out of the operating expenses' subtotal on Budget and money (BUG-003).

### Development
- `scripts/dev_cleanup.py` removes old worktrees and test databases after each release (owner, 2026-12-03), so the build machine's disk and Postgres recovery stay small. It drops only plainly named local databases (EXP-001), saves uncommitted work as binary-safe patches that never overwrite each other, and leaves any worktree changed in the last half hour alone (BUG-004).

## 0.66.1 — 2026-12-03

### Fixed
- Homes and owners on a phone: the People tab no longer falls onto a line of its own; it follows Sign-ups on the same row (owner feedback).

## 0.66.0 — 2026-12-03

### Added
- The configuration file now also holds the books' structure (owner's decision, D-CONFIG amended; file format 2): the chart of accounts (numbers, names, types, funds and which account sits under which, retired accounts and expense lines), the funds, the owner-account mapping, the books categories, the coding rules in use, and the bank and cash accounts in the books (name, bank name, last four digits, fund, chart account, primary). Balances, opening balances, the books' start date, entries, bank lines, statements, reconciliations, budgets and every bank connection or its key never travel: an imported bank account is a statement-file account, and a bank connection is set up again by hand with its second board member.
- Import lays the file's chart over the standard one a new portal makes for itself, only while nothing uses or has changed it (checked on the page, on every request and again inside the import): accounts with the same number are changed, new ones added, standard accounts the file doesn't have are retired (never deleted). Everything goes through the books' own services in the one transaction, and every field is checked (unique numbers, known types and funds, parents in the file and no loops, categories and rules pointing only at what the file holds). The result page and the board's notice give the counts.
- A file exported by 0.65 (format 1) still imports, without books; a file of a newer format is refused.

### Security
- The books' structure goes in the configuration file only when the person exporting may view the books (the board, as before). A sysadmin without a board seat exports without it, and the export page says so: the sysadmin role does not see the chart, the bank accounts or the coding rules anywhere else (BUG-002, EXP-001, SEC-001). The export page and the board's notice now say that coding rules keep the words they look for on bank lines, which can include a payer's or vendor's name.
- Two imports at the same time can no longer both run: an import takes a lock first and checks again that the portal is blank before writing anything (BUG-003).

### Fixed
- Tests: the demo chart test puts back the categories a migration makes before it runs, so a test that wiped the database earlier on the same test worker can no longer make it fail.
- Every account name the portal's own pages can make (an expense line or Accounting setup line with a colon or '#', or a long name) now exports and imports back; so do a bank account kept in another fund than its chart account and an active category on a retired account. An export the import would refuse is refused instead, naming the account to change (BUG-001).
- A file without the books (exported by 0.65, or by a login that does not see the books) imports again once the books here are in use; only a file carrying the books needs untouched books, and the import page says so (BUG-004).

### Changed
- The homeowner home's "For you to do" card puts money owed first, always (owner's decision): when money is owed, the yellow top step is the payment with Pay now, and every other step follows as a row.

## 0.65.1 — 2026-12-03

### Fixed
- The Cloudflare edge tool's known test-site application now names the test site's whole-site Access application. It had named the existing `/healthz` bypass, so its dry run refused the bypass instead of reporting it already in place (D-EDGE, amended).

## 0.65.0 — 2026-12-03

Action needed: none by hand. The first start after the update adds the file store's setup key
to `.env` and turns versioning on; the first hourly run marks the existing records and the next
one seals them. Community setup's
steps are in a new order (Features right after Branding); answers already given are kept.

Added
- Suspend and remove a login (D-SUSPEND, owner 2026-12-03). On a person's page the board has a
  Login card with Suspend login, Lift suspension and Remove login; a new Suspended logins page
  (from People, and from System status for the sysadmin) lists suspended logins, removals
  waiting and removed logins.
  Suspending signs the login out everywhere at once and blocks sign-in until a board member lifts
  it; the sign-in page answers as for a wrong password and never says why. A board or staff
  login's suspension (board seat or office, manager, ARC reviewer, auditor, sysadmin) is an
  emergency one: one board member or the sysadmin, at once, every board member and sysadmin and
  the person emailed straight away, and it lifts by itself after 24 hours unless a second board
  member confirms it. The sysadmin suspends board and staff logins only. Removing a login for
  good needs a second board member (at every security level; alone only in initial setup mode)
  and lapses after 7 days; the person's record, homes and history stay. Every step asks for a
  fresh passkey or app check; nobody acts on their own login or household, and a lasting step
  that would leave fewer than two board members able to approve things is refused. My items
  asks the second board member; People shows "Switched off" for such a login. Every step is
  recorded (append-only) and audited with ids only.
- An outside watcher: every 10 minutes GitHub checks that the site answers. After about 25
  minutes of failures it opens one "Site down" issue, which GitHub emails to the repository's
  watchers, and closes it by itself when the site is back. The hosts it watches are a
  repository setting (the test site for now; the live addresses are added at go-live).

- Export configuration and start from it (D-CONFIG, owner-approved design 2026-12-03). Settings ->
  Export configuration saves the community's settings (community details, letter settings,
  every governing rule with its citation, the features, the security level, letter and welcome
  wording and the board's help text) in a file locked with a passphrase (at least 16 characters
  or 5 words); the sysadmin may also include the email, texting, printing and document-reading
  keys, which are only ever ciphertext in the file. One person exports, a board member or the
  sysadmin, after a fresh passkey or app check; it is audited and the board is told. A new, empty
  portal offers "Start from an exported configuration" beside starting setup from scratch: the
  file is checked field by field, saved through the same pages' rules, audited and the board
  told, and the wizard then walks through each step to review. A portal that is not empty, a
  wrong passphrase, a changed file, a file from a newer version or anything unknown in it is
  refused in plain words. No people, homes, records, payment or bank keys ever travel.

Changed
- Community setup (owner, 2026-12-02): each setting is on exactly one step. Late fees shows only
  the late-fee settings; Collections takes the notice and courtesy-reminder days; the 1099
  threshold and 1099-MISC categories moved to Vendors and the invoice approval limit to Books and
  close beside the check limit. New order: community details, governing documents, branding,
  Features, server and email, people, security, recovery, the money steps, community operations,
  the optional sysadmin step and Review. Progress and answers are kept.
- Community setup: a part switched off on the Features step leaves its step and settings out of
  setup (not shown, counted or flagged); switched on later, the step is back as to do. Examples
  are placeholders only; a default is recorded only with "Use the default". Help is one line with
  "More"; every step lists all steps.
- Community setup: operational settings (reminder timing, anomaly windows and the like) no longer
  ask for or get flagged for a citation; governing ones still do (a recorded citation is kept).
- Community setup Review: a printable summary in step order, "Needs attention" first with one
  line per step, label and value side by side (stacked on a phone), and Print or save as PDF.
- Demo reseed (test site, D-RESEED): a reseed now replaces only the community's data. Saved
  service keys (exactly as stored, with their pins), the Testers list, community and letter
  settings, governing rules (except the monthly charge), feature switches, security level and
  setup mode, server settings and the books' structure (chart of accounts, bank accounts with
  their funds, categories and coding rules, expense lines, reporting basis) are kept; opening
  balances and the books' start come with the new data. A key change still waiting for approval
  or a notice period is dropped (propose it again); the audit event counts it and names only the
  kept groups. The confirmation page and Server tasks say what is kept and what is reset.
- Demo reseed: every sign-in hold on a kept login stays (passkey and app holds, the phone-code
  wait, the lock after a recovery, sign-in lockouts and rate limits).
- The access review no longer names a server command for switching off a login; it points to
  Suspend login and Suspended logins.

Security
- Records integrity: the money, vote, decision and audit records (every append-only table) are
  sealed every hour into tamper-evident hash chains; every night the worker checks every record
  against its seals and the daily anchors, and writes the anchor to the off-site backup bucket
  under its lock only when everything matches. A changed, removed or inserted record (even one
  made directly in the database by its owner or with root on the server) is audited, put on the
  incident timeline, emailed to the board and the sysadmins and shown on System status (new
  Records integrity card and health check); nothing is repaired automatically. On demand:
  `verify_record_chain`. A restore from a backup starts a new chain run, announced to the board
  (D-CHAIN).
- File store: on the local store web and worker now hold a key that can only read, write and list
  files in their own bucket; a separate setup key creates the bucket and turns versioning on
  (replaced or deleted files are kept 30 days). The Cloudflare R2 file key test refuses a key
  that can manage buckets (D-STORE).
- Containers: every app container, the worker included, names its unprivileged user, keeps /tmp
  without set-uid files or devices, and the worker has a process limit (D-RLS).
- Cloudflare: a production-only run turns Bot Fight Mode on and rate-limits every sign-in and
  code page; the test site's /healthz can be let past Access (dry run by default; D-EDGE).
- Recorded: no Postgres row-level security per home (accepted risk) and the worker as the
  highest-value container by design (D-RLS).
- Demo reseed: a demo dataset's bank connection is marked as demo and never reads a bank; it is
  never kept. A kept bank account comes back as a statement-file account until a board member
  links it again (D-RESEED).

- Suspending a login (security review of 0.65.0, for the owner to review in D-SUSPEND): a login
  already switched off on the server can't be suspended any more (its Login card says "Switched
  off" with no Suspend button), and lifting a suspension, by a board member or by itself after 24
  hours, switches on only a login that suspension switched off; before, suspending and lifting
  could switch a server-locked login back on. An emergency suspension is refused if no other
  board member with a passkey or app would be left to confirm or lift it, so one sysadmin or
  board member can't lock the whole board out; and for 7 days after an emergency suspension ends
  the same person can't emergency-suspend that login again (another board member can). Refusals
  are audited.
- Configuration import: each service key from the file is tested with its provider first, like a
  key typed on Keys and connections; a key that fails or can't be tested is not saved and the
  result names it to enter by hand. The security notes now say plainly that the passphrase-locked
  configuration export is the one export that can hold service keys, and only the sysadmin's.

Fixed
- A suspension carried over a demo reseed keeps who made it when that login is kept, so they
  still can't confirm their own emergency suspension; when that person isn't kept, two board
  members confirm it (and at the High level two lift it).
- Records integrity: the first sealing run no longer seals up to the newest record at once; like
  every later run it waits until records have settled, so a record still being saved is never
  reported later as added among sealed ones.
- Outside watcher: two sites down at once are now checked together in one 25-minute window, so
  both get their "Site down" issue in the same run instead of the second being cut off by the
  job's time limit.
- The security notes said casting a vote needs a fresh sign-in check; since D168 it doesn't (the
  sign-in with a second factor is the check).
- A demo reseed keeps a suspended login suspended in a way the pages understand: one new record
  by the portal ("Carried over from before the demo reset") restores the suspension with its
  reason, an unconfirmed emergency suspension keeps its time to lift by itself, and a removed
  login stays removed, so Lift is offered and the 24-hour rule still works (D-SUSPEND,
  D-RESEED).
- The security review's architecture page said web holds `CREDENTIALS_KEK`; since D-KEYS only the
  worker and keys-rewrap do (web holds its narrower key and the public key). Stale residual risks
  (malware scanning off on the POC, images not pinned) are marked superseded.
- Updates: an update that stopped halfway could leave the new code on the server while the
  portal still ran the old version, and the next try said there was nothing to do while System
  status showed "Update installed". Updates now go by the version the portal is actually
  running, check it after the restart, and report "Not installed" in plain words when the new
  version did not start. System status offers the update again in that case.
- My profile: "Same as my home's address" now shows the whole address, with the town, state
  and ZIP the board set for the homes: the address letters to the home already go to.

## 0.64.2 — 2026-12-03

Changed
- Homeowner home (owner, 2026-12-03, mockup approved): one "For you to do" card sits above the
  task buttons and only appears when something is waiting. The most important thing is on top
  with when it is due, about how long it takes and one button; the next few follow as lighter
  rows with "Open", then "See all". Nothing waiting: no card at all.
- Homeowner home: the "More" fold is gone. Its Your home card repeated the balance card (open
  requests now show on the balance card) and its quick actions repeated the task buttons; the
  president's letter now sits above Coming up.

Fixed
- Getting started: the payment options on the auto-pay step and the tiles on the tour step now
  open through the guided steps, so the page shows "You are setting up your account" and Back to
  setting up. Only the options offered on that step open; anything else is not found.

## 0.64.1 — 2026-12-03

Action needed: in Community settings (or the setup wizard's first step), type the town, state and
ZIP the homes share, e.g. "Anytown, PA 17000", before mailing letters to homes through a
print-and-mail service.

Fixed
- Letters mailed to a home through PostGrid, DocuPost or Click2Mail were refused for every home
  ("does not read as a US address"): a home's address is only its street. A new setting, "Town,
  state and ZIP for the homes", in Community settings and the setup wizard is added under the
  street on letters, envelopes and the mail barcode. Screens still show the street alone; an
  owner's own mailing address is used as before, and a former owner is still never mailed at the
  home they left. Only the board changes it; the change is recorded.
- When a home's address still cannot be read, Print and mail now says to add the town line in
  Community settings (there was no "home's page" to fix it on); for an owner's own address it
  points to the owner's page.
- Demo data: both demo communities set the homes' town line (Exampletown, PA 00000).
- A home address kept on one line with its town ("12 Example Ct, Anytown, PA 17000", as some
  register imports keep it) is now split into street and town for mailing.
- The test server's anonymized copy gives the homes' town line a fictional town and ZIP.

Changed
- Test-system emails: the subject now just starts "[TEST]"; the banner at the top still says who
  the email was meant for.

## 0.64.0 — 2026-12-02

Action needed: none. Board members see the new "Welcome back" dashboard; owners see the new home
page. Each person can turn finance word explanations off at the bottom of a finance page.

New
- Board dashboard for people who sign in now and then: "Welcome back" with when you last signed
  in, three tiles (Need you, Waiting on someone else, New since your last visit), and a card for
  each thing that needs you with a deadline, about how long it takes, what it is, why it needs you
  and one button straight to it. The time total shows only when it is under about two hours;
  otherwise it says where to start.
- What happened: a board-wide activity page (money, requests, ARC, violations, governance,
  documents, people) since your last sign-in, last 30 days or all; each person sees only what they
  may open. Linked from the dashboard.
- Homeowner home: the balance first as an amount ("$0.00: nothing due", a credit, or what is owed
  and when), at most one thing for you with about how long it takes, five large buttons (See my
  balance, Ask to change my home (ARC), Read board decisions, Update my phone and email, Get
  help), then Coming up and Latest news. My account shows How to pay when online payments are off.
- Finance words explained: dotted words on finance pages (and owners' balance pages) show a plain
  definition on hover, tap or keyboard; every finance page starts with "What this page is for".
  "Explain finance words" at the bottom turns them off for your login on every device.
- Send statement: the board (or manager) sends one home its statement now, by email, by mail or as
  each owner chose; mail goes through the print-and-mail service or waits in Paper mail. Each send
  is recorded on the home's page. Never on one's own home.
- Merge duplicate people: a duplicate with no login and no history merges at once; otherwise one
  board member proposes and another approves; never one's own record; refused when both have a
  login; history stays on record; a merge can be undone exactly.

Changed
- ARC: "Ask someone outside the community" is removed (owner); earlier outside acknowledgments
  still show and print.

Fixed
- Merge duplicate people: a board member can no longer propose, approve or undo a merge of a record
  that shares their home as an authorized or view-only contact, a tenant or a former co-owner on
  their account, as the duplicate or the record kept (found by the 0.64.0 review).
- Homeowner home: each home's balance card shows its own due date when one address is part of
  another ("12 Oak" and "112 Oak") (found by the 0.64.0 review).
- A mailed statement printed after the home is sold names the owners as at the send, not the new
  owners (found by the 0.64.0 review).

## 0.63.0 — 2026-12-02

Action needed: none; it installs by itself (the server makes the new folder on the update, and
the server's agent fills it within a minute).

Security
- The saved Ubuntu Pro token is handed to the server only for the server agent's own key: the
  agent now also writes its key on the server where only the background worker can read it, and
  the worker refuses (nothing handed over, the sysadmins emailed, the audit log and incident
  timeline told) when the key in the database is a different one. The web server can no longer
  change that key in the database at all (0.61.0 review EXP-001; it was on the backlog).
- Test site: a homeowner on the Testers list now gets only the mail, texts and notifications
  addressed to them; what their own clicks send to the board or staff goes to those people's
  testers or the fallback inbox. Only board and staff testers receive what their clicks cause
  (0.63.0 review EXP-001).
- Test site: the sysadmin's Testers page no longer shows the email address or mobile number of
  someone the board added from People; it shows their name and "added from People by the board",
  and they can still be removed (0.63.0 review EXP-002).

Fixed
- Bank matching: the nightly automatic match no longer takes a vendor check for a bank line on
  the amount alone. A check is matched only to a line that carries its check number (a person can
  still match it by hand). Before, a transfer between the association's own accounts for the same
  amount as a check written days later could be booked as that check, leaving the transfer half
  recorded (found by the 18-month simulation).
- Signed neighbor acknowledgment forms uploaded before this version stay hidden from other
  neighbors after the US English spelling change (found by the 0.64.0 review).
- Bank matching: the automatic match now takes a vendor payment only for a bank line on the
  account bills are paid from (the main operating account, never the reserve), and leaves a check
  recorded without its number for a person to match. Before, such a check or an ACH payment could
  still be booked against a reserve transfer of the same amount (0.63.0 review BUG-001).
- Bank matching: the automatic match now weighs every possible item for a line, not just the
  three shown on the page, so it no longer picks a payment that also fits another line and no
  longer misses a check the line names (0.63.0 review BUG-002).
- Server: replacing the server agent's key while a Livepatch request is being handed over no
  longer raises a false "agent key changed" alert; the replacement waits for it, and the worker
  checks again for about 10 seconds before it reports a difference (0.63.0 review BUG-003).
- Server: the folder for the agent's public key is one fixed place in every server script and
  the worker's setup (0.63.0 review EXP-003).
- Stripe sync no longer retries payments it already copied (log noise only; nothing was counted
  twice).

Changed
- Menus: a page has one place in the menu. Vendors is under Property and vendors only, no longer
  also a card on the Finance overview.

## 0.62.0 — 2026-12-02

Action needed: to see the demo neighbors, reseed the demo data from Server tasks after installing.
On a request already in review, save its Affected homes card once to ask homes added before this
version.

New
- ARC: adding a home on a request's Affected homes card also puts it on the acknowledgement list
  and asks its owners at once (email, or the printed form when they have no login). The review
  carries on; nobody is asked twice; removing an affected home stops asking it (an answer it
  already gave stays on record).
- Test site: a board member can add someone from People as a tester with "Add as tester" on their
  page; their email and texting number come from their profile (the sysadmin's Testers page still
  takes a typed address).
- Demo data: every home's left and right neighbors are the houses either side on the same road
  (120 has 118 and 122), in both the Oak Creek and the fresh start demo.

Changed
- The printed ARC form has a new layout: fields in a two-column table, tick-box options in columns
  that never split, readable answers, sections kept together across pages, nothing past the margin.
- Neighbors only sign the printed form to show they have been told; there is no "I object" box. An
  objection is made in the portal or by contacting the board, so a paper or scanned answer records
  an acknowledgement only, and an objection ticked on an older form is flagged for a person.
- Test site: HSTS is one year (was one day) unless set otherwise.
- ARC "Ask someone outside the community": the fields sit one above the other with an explanation.

Fixed
- Neighbors asked on the printed form now count as asked: their deadline and paper reminders run,
  and once they sign in the acknowledgement is on their My items and dashboard. View as a person
  shows it too, read-only.
- History lists (a request's History card and its whole history) use the full width: titles no
  longer wrap word by word and long file names break only when they run out of room.
- A downloaded tool file that went into 0.61.0 by mistake is removed (it never ran on the server).
- A signed paper or scanned ARC form is recorded as "acknowledged on paper", no longer as "no
  objection", is counted on its own, and the neighbor can still object (or say no objection) in
  the portal afterwards; a form with an old "I object" tick stays flagged for the committee.
- Changing a request's affected homes is saved, asked and logged together or not at all, and a
  reviewer who would be recused by adding a home they are part of is refused with nothing changed.
- Removing a home from a request's affected homes withdraws its waiting acknowledgement: no more
  reminders, and the neighbor no longer sees the plans.

## 0.61.0 — 2026-12-02

Action needed: after installing, run "Rotate the key-encryption key" once (Keys and connections), then
download a fresh recovery kit (System status); check that the virus scanner shows healthy on ClamAV
1.5.5.

New
- The web server holds fewer keys (D-KEYS): it can no longer open the key-encryption key or the
  USPS, bounce mailbox, push and off-site backup secrets, which only the background worker opens.
  Saving on Keys and connections still works from the browser. The install adds the web server's own
  key and re-wraps the saved keys by itself. On the owner's decision the bank feed (SimpleFIN and
  Stripe financial accounts) and Ubuntu Pro keys are worker-only too: Refresh and Sync on the bank
  feed run in the background ("Syncing…", the result within a minute), and Turn on Livepatch shows
  "Being handed to the server" for a moment.
- Anomaly check: one expense split into several reimbursement claims under the approval limit (by
  the same claimant or paid to the same shop).
- ARC: the board is warned (My items, Setup) when an open request has fewer eligible reviewers than
  the decisions it needs, for example when the applicant is a reviewer and the other is a neighbour.

Changed
- Menus (owner, 2026-12-02, D-MENUS): the voting pages are "Votes and surveys" for everyone and
  "Manage votes and surveys" for the board; a board menu section's heading opens its overview (the
  "… overview" rows are gone); owners have one "My requests" page with filters for requests, ARC
  requests and violations, and "More" is "Community"; the owner dashboard shows the top three to-dos
  with "See all", and open votes and surveys as one row.
- Phone layout from the 0.60.0 walkthrough: dashboard and Finance overview links and Hide/Dismiss are
  full-size tap targets; Board permissions folds each area on a phone (about 2,700 px instead of
  20,000); the roll-out email preview wraps and the Send button comes first; links to pages only the
  system administrator can open show only to them.
- Vendor requirements stacks as cards on a phone.
- ClamAV 1.5.5 (from 1.4.7).
- The manual Simulation workflow runs on the owner's PC (Bruce), like the pull-request tests; the
  LOCAL_RUNNER repository variable set to "off" sends it back to GitHub's runners.
- The simulation crawls its newest snapshot on every run and judges job health on simulated time;
  the fraud battery's two "raised limit" attempts now check for the waiting proposal (the portal was
  right) and one setup-mode attempt was added.

Fixed
- The tenant's "Requests" tour tile is "My requests", like the page.
- The backup sign-in reminder's "Don't remind me" is only on Sign-in and security (the reminder's
  Fix button opens it), no longer on the dashboard and My items rows.
- System status: an update whose result was not recorded (the 0.60.0 agent's clean-up) shows as a
  warning with the version now running, not a red "Last update failed"; no double full stop.
- Release notes before an update: an "Action needed" paragraph that runs over several lines is
  highlighted as one item (only its first line was).

Security review (0.61.0)
- The push private key set in the server's .env no longer reaches the web container (worker only,
  like the other worker-only keys); a test checks every worker-only name.
- The one-time key re-wrap runs with production settings on the server.
- Simulation and CI runs started by hand use the owner's PC only for main; other branches go to
  GitHub's machines (they may carry changed dependencies).
- My requests: ARC requests waiting for a township permit count as open; an auditor who also owns a
  home sees only their own requests there.
- The split expense-claims check judges each claim by the approvals fixed on it.
- An update that stopped without a result says that whether it finished is not known (page and
  email alike), instead of "Installed".
- The person page's Change name sits with the other page buttons.
- Add a person warns when someone with the same email or name is already recorded, with links to
  them; "Add anyway" adds a different person of the same name.
- Space under the Previous/Next pager, so it no longer touches the card below.
- Recorded for later (D-KEYS): a narrow path by which code inside web could have the worker seal the
  Ubuntu Pro token to a key of its own; the fix (pinning the agent's key) is on the backlog.

## 0.60.1 — 2026-12-02

Action needed: install this release before any later one. If System status says an update is still
running after you install it, wait a minute: the next agent run clears it and says which version is
running.

Fixed
- The update agent recorded no result after a successful update (0.60.0 lost one line), so System
  status stayed on "running" and refused every later install. Each path now records its result, and
  a status left at "running" by an earlier run is cleared with the version now running (found by
  the full check's exposure review).
- Board permissions: closing or reopening an insurance claim and cancelling a capital project now
  follow a narrowing of their permission, like the other single steps (D170).
- Setup wizard, governing documents: confirming a value that loosens a control is no longer shown
  as "Saved" while nothing took effect; it stays waiting, with a note to change it on Community
  settings (where another board member agrees or the board gets notice).
- Rejecting an invoice follows a narrowing of invoice approval (D170); closing, reopening and
  cancelling also get the waited-days fallback.
- In initial setup mode, a loosening confirmed from the governing-documents step by one board member
  with a fresh check is saved (recorded as approved alone), as on Community settings.
- Two sessions saving a first sign-in phone at the same moment: the second is treated as a change
  and needs the fresh check.
- The security reference now says a first sign-in phone needs no extra check (D164 addendum).

## 0.60.0 — 2026-12-02

Action needed: (1) review Board permissions (Settings) if the board wants any action limited to certain
offices; every box starts ticked, so nothing changes until the board narrows something; (2) to send
letters through Click2Mail, enter its keys on Keys and connections and choose it on Print and mail
service.

New
- Board permissions: the board may narrow its own actions to offices (never widen them). Saving needs
  at least two serving board members with two-step sign-in able to act; a change is proposed by one
  board member and agreed by another, each with a fresh check; if an action waits more than 3 days,
  or every chosen office is vacant or recused, any board member may act (D170).
- Click2Mail as a third print-and-mail service; the Print and mail service page compares all three
  side by side.
- Adversarial finance simulation in the regression suite: fraud and control-bypass attempts at the
  page and database level, each of which must be refused, recorded or flagged.
- Nominations: the nominee is emailed and gets a My items entry to accept or decline; the nominator is
  told; the board is warned and reminded about unanswered nominations; elections can set a date when
  nominations close. A nominee who declined or withdrew is no longer held back from the election's
  timing steps (D87).
- Voting: homes without a login get a printed voting notice; co-owners are warned that one ballot
  counts for the home and are emailed when the home has voted (never the choice).
- Resolutions: new ones show as unread with Mark as read; one daily summary email lists every
  decision passed that day (meetings, written consent, board approvals), plus minutes and packets,
  with a link to each, and catches up after downtime; paper copies for owners without email are on by
  default; the board sees an "Owners told" line. Board Mode's menu links to Resolutions and policies.
- Seller's notice after a transfer: email and/or post per seller, sent through the mailing service
  when one is set up, with the statement in the same envelope; the forwarding address is kept, and
  former owners still owing get monthly statements and collection notices there (D167).
- Mailed letters carry a "Prefer to get these by email?" box with a short link and QR code to the
  portal's /email page, and name the owner portal's address.
- Announcements on the dashboard, with an optional end date, dismissable per login.
- Owners can correct their own name (a co-owner's name by request; the board with a reason and a
  fresh check).
- A change you were saving when a passkey or app check was asked is kept and finished after the check;
  keys and secrets are never kept and must be typed again.
- Anomaly check: a new vendor paid without a W-9 on file.

Changed
- Dashboard redesign (approved mockups): counts match the rows shown, setup as a row, Coming up shown
  once, fixed-width tags, one solid button per list, a Pay button, In the bank grouped by fund, the
  year's surplus as a two-column sum; Finance overview uses the same numbers.
- Budget page: one view with history, falling back to the ledger.
- Work order PDF: a request for quote before approval, the authorized work order after, printing the
  quote reference (D150).
- Loosening a control threshold or lengthening the confirm window past the preset goes the same way as
  lowering the security level; tightening stays immediate (D168).
- Saving a first phone for sign-in codes asks for no extra check; the number is prefilled from your
  contact details. On the test site, codes go to testers' own numbers (D164).
- Every email names the item, what happened, what to do and links to it (docs/emails.md).
- Person pickers show names and homes; invitations show the person; Homes and owners has a People tab.
- Keys and connections overview shows status only; System status says "Development site" on the test
  site; the update message names the version tag.
- Community settings page redesigned; the one-time payment panel opens in place.
- The backup sign-in reminder can be dismissed by homeowners with one method.

Fixed
- No "405" page after signing in or a fresh check returned to a button's address.
- The reserve-surplus prompt respects the reserve minimum and an empty reserve plan.
- Unstyled buttons on Incidents, recovery codes Print and ARC.

Security review (0.60.0)
- Keeping a seller's forwarding address at Transfer to new owner now asks a fresh passkey or app
  check, like any other staff change to someone's mailing address; the Confirm is kept through it.
- Board permissions: a narrowed approval is enforced in every place the decision is taken (voiding
  an approved invoice, contracts, work-order estimates, declining refunds and reimbursements, change
  orders, vendor onboarding returns, declines and conflict removals), not only the main approve step.
- Control thresholds: lowering the check-gap limit and setting the round-amount check to 0 (off) now
  count as loosening; proposing a loosening asks a fresh check, and so does agreeing at High.
- The nominee email says acceptance is open until the board opens voting.

## 0.59.0 — 2026-12-01

Action needed: (1) before go-live, enter each home's collection stage carried over from the previous
manager (Collections, or the new columns in the register import); (2) at go-live, preview and send the
opening statements from Finance overview.

New
- Collection stage carried over from the previous manager: per home on Collections or in the register
  import, with a citation and the last notice date; letters and the timeline continue from that stage,
  homes with the attorney get no letters (D169).
- Opening statements: one statement per home at go-live (balance or credit, the next charge, how to
  pay), emailed to owners who accepted email notice and printed as one Paper mail batch for the rest;
  a preview first, and a second run sends nothing (D169).
- Possible double payments: in the first 60 days after the books start, months paid twice (through the
  portal and outside it, or the same amount twice) are listed for the treasurer with Refund and Mark
  checked; nothing is refunded automatically (D169).

Changed
- A fresh passkey or authenticator check is asked again only for destructive or security-root steps
  (keys and server secrets, the recovery kit, restoring a backup, disposals, lowering the security
  level, granting roles and seats, resetting someone's sign-in), on one clock set by the security
  level. Votes, autopay, invoice approvals, e-signing, written consents and routine server tasks no
  longer ask. The full list is on Who can do what (D168).
- A board member or staff changing someone else's email or phone needs a fresh check, and the person
  is told by email (and text when texts are set up), without the address or number.
- The sellers' notice from Transfer to new owner is an official notice, one message per address.

Fixed
- The Board/Owner switch test runs per page (faster on more workers).

## 0.58.0 — 2026-12-01

Action needed: (1) read the new default welcome letter (Letters and certificates, now full width); a
wording you saved earlier is kept; (2) print one invitation letter and check the address sits in your
envelope window (Paper mail settings set the position).

New
- Transfer to new owner: a guided flow on the home's page (sale details, new owners, review) that
  records the transfer, invites the buyers (email, or a printed letter), sends a buyer who already has
  a login the welcome letter, and tells the previous owners: access and autopay ending, final balance,
  a settlement statement PDF and a thank-you; copies to the board and, only when ticked, the closing
  agent (D167).
- Every PDF on one house style: letterhead, footer with page numbers, 11 pt paragraphs, a closing
  with the signature, and the address where the envelope window is for every mailed letter (D166).
- The welcome letter's new warm default; the printed invitation is two pages: the letter, then
  "Getting started with the owner portal" with the sign-up code and how to pay (D166).
- An "Edit the welcome letter" link on Roll-out and a "Review the welcome letter" setup step.

Changed
- Letters and certificates: the welcome letter and the statement and notice wording are full-width
  editors.
- Notice dates are written in full; the ARC decision letter names the home instead of "To:".
- The Board / Owner switch lands in the mode you pick on every page, in both directions, including
  your own matters and other people's (ARC requests, collection cases, homes, requests, violations,
  payment plans, write-offs); a test switches on every page.
- Security review fixes: a violation notice is addressed to the owners of record on its date, never
  later owners; ARC decision letters show the home's address, the applicant's mailing address only
  to the applicant and the board; the sellers' notice is never mailed to the sold home (a forwarding
  address is asked for); every envelope-window position Paper mail allows prints correctly; a
  double-click on Confirm records a transfer once; future-dated and co-owner transfers word the notice
  correctly; where the closing agent's copy went is recorded without the address.
- The collection case page: history and letters laid out in full-width rows.

## 0.57.0 — 2026-12-01

Action needed: (1) on Settings, decide whether to accept payments by check (Automatic, Yes or No) and,
if you want one, set the go-live grace period's two dates with the board resolution as citation;
(2) owner phone sign-in codes are off until the board turns them on in the setup wizard (People and
access), and need a Twilio Verify key on Keys and connections; (3) on the dev site, add testers on
Server tasks -> Testers, or test-site mail goes only to the fallback inbox.

New
- The dashboard is the guided work hub: the board's next steps, this week and money at a glance; for
  owners what to do, their home and what is coming up; one count everywhere (D162).
- Payments by check as a setting: when checks are off, check instructions and the tear-off slip leave
  My account, statements, letters, payment slips and help (D161).
- A go-live grace period: no late fees, interest or new notices on balances that existed on its first
  day; owners see the date on My account and statements (D161).
- Owner help: "Switching to the portal", with the steps to stop old automatic payments (D161).
- Owner-only phone sign-in codes by text or voice call (Twilio Verify), off by default, with send
  limits, line checks and a 24-hour wait on new numbers; anyone appointed to a role while using them
  has none of its powers, and gets no role mail, until they sign in with a passkey or authenticator
  app (D164).
- On the dev site, every email, text and notification goes only to the tester who caused it, or who
  created the item, or the fallback inbox; a Testers page for the sysadmin (D163).
- Tests run in parallel; CI's test job runs on the owner's PC for this repository's own branches, with
  LOCAL_RUNNER=off to send it back to GitHub (D160).
- The weekly full check is computed by GitHub every Sunday and reviewed by a scheduled session (D165).

Changed
- Cloudflare plan check reports access rules that let in more than the named people; the test-box
  key check proves backups can be neither read nor written; host security values not reported for 10
  minutes show as stale; the welcome letter is replaced by the default wording in the test-box copy
  (0.56.0 exposure review EXP-001, EXP-002, EXP-003, EXP-005).
- Grace-period notices show the full past-due amount; at a referred ARC appeal every board member who
  is not recused votes (owner decisions, D161 and D119).
- Security review fixes: a passkey or app added from a phone-code session works only after 24 hours,
  with notices and a cancel link, and lifts a role's powers only once a second board member confirms;
  changing the sign-in phone or email needs a fresh code; switching phone codes on or off needs a
  fresh check and tells the board; dependency changes are always tested on GitHub's machines; test-site
  sign-in mail never goes to the tester who caused it (D164, D163 addenda).

## 0.56.0 — 2026-12-01

Action needed: (1) ARC requests now need 2 matching committee votes, and appeals 2 board members not
involved: check the two new rules (ARC approvals required, appeal approvals required) in Community
settings; (2) record each board office's duties from the Bylaws (setup wizard, Governance step) if you
want them shown on Who can do what; (3) read and, if you like, reword the welcome letter (Letters and
certificates).

New
- ARC: a request is decided when 2 committee members who are not recused vote the same way; appeals by
  2 board members who took no part; too few eligible goes to the board agenda (D119 addendum).
- ARC: Send back for changes, with comments; the owner revises the same request and sends it again;
  the review clock restarts by default; withdrawn if not sent again in 90 days.
- A formal welcome letter written in the portal: the body of every printed invitation, on the owner's
  Welcome page after sign-up, and optionally emailed to a new owner after a sale (D157). Invitation
  emails stay impersonal: they point to the Welcome page.
- Who can do what lists each board office's duties from the Bylaws; powers stay equal (D158).
- View as a person (test systems only) shows the person's own requests.
- Cloudflare edge plan and deploy tool: dry run, apply, check, apex and www, and a DNS cutover with a
  rollback file (D156).
- A full check weekly; between them, a release that changes security or money code gets a security
  review (D159).

Changed
- Faster pages: fewer database queries per page, with lower query budgets in the tests.
- Walkthrough fixes: the role map is one page, Who can do what; one Kernel live patching row on Host
  security, which now waits for the server's next report instead of flashing a warning; the Board /
  Owner switch stays in the phone's slide-out menu; Keys and connections and Incidents in a
  sysadmin's menu.
- CI: the required check (ci-result) now runs on a draft and fails there; a skipped required check
  counted as passed, which let this release's first merge go through without its tests running.
- A made-up tunnel ID in a test changed to one the privacy check does not mistake for private data.

## 0.55.0 — 2026-11-30

Action needed: after installing, (1) check that next month's monthly assessment is the amount you
expect (the current amount is carried over as the first entry of the new schedule); (2) an existing
SimpleFIN login becomes the first named bank connection on Keys and connections, nothing to re-enter;
(3) if the Declaration caps yearly increases, set the cap with its citation (Community settings,
Budget preparation), and set the amount above which checks need two signatures (Books and close).

New
- One money source: every page that says how much money the association has reads the books (or,
  before the books start, the typed figures, labelled so), investments included; bank statements are
  reconciled per bank account in the books (D147).
- Several bank connections at once, and Stripe financial accounts as a read-only feed (D148).
- The monthly assessment follows the adopted budget from its first month, effective-dated, cancellable
  before it starts; Upcoming charges show special assessment and payment plan installments (D149).
- Invoice approval checks the budget line, the contract total and the work order's approved estimate;
  a file is required; missing invoices and contract totals are My items (D150).
- Financial controls: bank signers register by resolution, two signatures on checks above a set
  amount, the Declaration's cap on yearly assessment increases (above it only with the owners' vote,
  for adoption, typed changes and restatements alike), and a duties view of who can do what.
- Investments (CDs, Treasuries, money market): holdings by fund, two-person reserve purchases, books
  postings and maturity reminders.
- Bad-debt write-offs with recovery; what the association owes by age.
- Capital contribution on a sale, kept with the transfer; the seller's credit links to their refund.
- Collections: the policy's timeline per home; a returned check as one action.
- Vendor tax forms: W-9 with TIN kind and last four digits, missing-W-9 warnings, 1099 list and
  filing file, January checklist.
- Finance extras: insurance claim proceeds in the books, loans between funds, petty cash, payment
  slips, reserve study import, Form 1120-H comparison.
- Paper statements by post, and owner statements for any period or year.
- Roll-out: invite owners in batches with a daily cap, reminders, and optional printed letters with a
  one-time code (off by default; the owner approved it, D151).
- Masked copy of production for the test box; the test box keeps its own keys and only the SimpleFIN
  demo bridge.
- A pack for an outside penetration tester.
- Print and mail: PostGrid or DocuPost can print and post letters for you (off by default; the board
  compares and chooses). Mailing costs go into the books; a collection notice's mailing cost goes on
  the owner's account only where the collection policy allows it; PostGrid's monthly bill is compared
  with the estimates, and a lower bill prepares an adjusting journal entry for approval (D155).
- Collection notices: a copy is also emailed to owners who accepted email notice; the mailed letter
  stays the official notice (D153).
- Chart of accounts: merge one account into another, and add the standard expense headings (D152).
- Work orders: Send Work Order to Vendor, a PDF by email, with every send kept.
- Board agenda: schedule a board meeting with the ticked items in one step.
- View as a person: on a test system, the board and manager see one person's side of the portal,
  read-only (D154). Preview as owner on production is unchanged.
- Elections: nominate named owners with their home, one row per co-owner.
- New mailing: Preview makes a PDF of the letters to check before printing.

Changed
- Finance usability: one "Post all late fees" button at month close, unticked deposits with a running
  total, "Charge 2026-0142" names, plain interest wording, a
  balance column on the home account, what the amount due is made of on My account.
- System status: a compact strip of provider test results.
- Walkthrough fixes: "Who can do what" is one name for staff and owners; nobody is offered a link to
  Keys and connections unless they can open it; each waiting count says what it counts; the chart of
  accounts folds by type on a phone with Add an account at the top.
- Reconcile a bank statement opens the books' reconciliation for each bank account (the one the
  month close uses); the older single-total reconciliation page is gone.
- Finance overview: one band per section with equal figure rows; In the bank shows every bank account,
  newest figure first.
- Menus and pages: My account under My home; BM and ARC tags beside owners on Homes and owners; month
  and time boxes look like the other fields; a lighter keyboard focus ring; a slim Board / Owner
  switch; Preview as owner says where the owner's payment panel would be; spacing on Settings.
- Setup mode on a test system: written consents count only board members who have logins.
- The full check's unit lanes have no tight time limit any more (one 4-hour limit for a stuck job).

Fixes (from the 0.55.0 full check)
- The assessment cap is measured over a rolling year, so several smaller increases can't add up past
  it; a mid-year restated budget over the cap goes ahead only with the owners' approving vote.
- A returned-check email states the balance of the account the payment was on (not a later owner's).
- The budget's cap check uses the amount adoption actually schedules.
- A sign-up from a printed letter tells the whole board and is recorded with who printed the letter.
- The collection timeline never counts a seller's letters against the buyer.
- Correcting a PostGrid monthly true-up needs its invoice or journal entry withdrawn first; the month
  can then be entered again.
- A reversed investment rollover can be rolled over again; a write-off recovery can't be dated before
  the write-off.
- The test box refuses live mail-service keys and sends nothing through DocuPost; its backup-bucket key
  must not reach production's backups.
- A work order sent to a typed address records a protected fingerprint of that address.
- The printed-letter sign-up page answers the same way whether or not an address already has a login.
- The auditor can read Reconcile (read-only).
- Test data: the masked-copy tests use made-up phone numbers only.

## 0.54.0 — 2026-11-30

Action needed: after installing, (1) open Finance → Accounting → Chart of accounts and give any account
listed under "Needs a number" its number (for example Insurance 5400, Administration 5300); (2) the
board's menu is now grouped by section, each with an overview page; rare tasks (President's letter,
Paper mail, Signatures, Renewals) are on the overview pages.

New
- Chart of accounts: one editable chart, accounts nested under parents, no two accounts with the same
  number; renumber, rename or retire with history following. General ledger page with filters,
  running balances and CSV. Next year's budget can start from an imported (historic) budget.
- Adjusting journal entries: one person enters a balanced entry with a reason, another board member
  approves; corrections are reversing entries.
- Charge-backs: charge a cost to one owner's account, citing the rule; a second board member approves;
  the owner is emailed with the citation and how to dispute it.
- Finance overview in plain words: In the bank, What owners owe us, What we owe, How the year is going.
- Board menu by section (Association; Publish and decide; Property and vendors; Finance; Admin), each
  with an overview page; the phone's bottom bar depends on the role (D145).
- Owners: one "Budget and money" page; Help is the one place for guidance, with a guided Getting
  started for new users.
- Reversing an owner's charge: the manager proposes, a board member approves; the manager may still
  correct their own entry the same day (D146).
- Anomaly checks add up credits and invoices split under a threshold.
- Fraud and control simulation (full check) and seven new simulation scenarios (weekly).

Changed
- Pages make about 30% fewer database queries. Long phone pages fold or page (anomaly checks, setup
  review, People, My items, interest, reserves, role map).
- Sysadmins see no links to community pages they can't open; server tasks name the task when asking
  you to confirm it's you; "Site settings", "ARC review queue", "Votes and results" (staff non-voters).
- Wording: keys are entered on Keys and connections; live payments per D135; current page names.
- CI prints the failing tests at the end of the log and on the run summary.

Fixes
- Negative Stripe payouts (Stripe taking money from the bank) are matched to the bank withdrawal; no
  more daily false alert.
- From the 0.53.0 full check: refused server tasks no longer keep sealed input or block the agent's key
  rotation; kits without key ids are flagged; public agenda items can't go on an executive session;
  imported budgets keep reserve lines apart; paying ahead counts bank payments still processing; the
  owners' fund figures don't jump at the first close.

## 0.53.0 — 2026-11-30

Action needed: after installing, (1) fill in "Where owners mail checks" in Community setup,
Community details, so statements print the address; (2) after a historic import, look at Budgets,
Historic budgets and at Finance insights for each year. Recovery kits made from now on state their
key ids; older kits still open.

New
- Finance overview: a tile per bank account with the bank's balance (feed or last statement), the
  books' balance today and any difference to reconcile, plus a total per fund.
- Budgets: imported years show as read-only historic budgets; Finance insights has a year
  selector, the operating result shows its working, and income and spending are grouped by fund.
- Owners: a year selector on Where our money stands and Budget and reserves; the Budget page shows
  actual so far against the budget for each line.
- Budget lines: choose Type, then one Category from the matching list; a restatement can add lines.
- People: each person's homes and roles, with roles other than homeowner highlighted.
- Bank categories can be edited from their page.
- Bank (ACH) payments: My account shows a payment still processing and warns before paying twice;
  the payer is emailed if a bank payment fails or is returned; processing payments are checked
  every 15 minutes.
- Requests: the board and manager have one Requests entry with tabs for questions and records
  requests; the owner menu is regrouped (decision D144).
- The phone header shows the community's short name beside the logo.

Changed
- Owners see online payments as "Online payment (credit card)" and receipts as "OP-00012" instead
  of Stripe's codes; the board's pages keep the Stripe reference.
- My account on a phone: clear sections, aligned balance and rows, card surcharge shown separately.
- Community settings: on/off settings are a drop-down, never typed.
- Agenda items for open meetings are offered board meetings only, with a clearer message when none
  is upcoming.
- "Kind" is "Type" on the budget pages and report; "Community info" is "About the community".

Fixes (from the 0.52.0 full check)
- Initial setup mode is read directly everywhere; server tasks done alone need a fresh second factor
  and are recorded as approved alone; one-time checkout refuses real money in setup mode.
- A recovery kit restores only on a new server, is handed to the database without appearing in
  the process list, and the server agent's key is replaced after each use.
- Paying ahead is limited to what is due or a year less any credit.
- Books details can no longer change once an invoice approval is recorded; server-task notices to
  the board are urgent; an owner who hides their name in the directory is hidden at once.
- The base image is pinned by digest. Phone fixes: review photos fit the screen, long codes wrap,
  dashboard links are larger, decisions waiting show first on the board dashboard.

## 0.52.0 — 2026-11-30

Action needed: after installing, (1) if a historic import, a signature, a refund, a month close or a
reimbursement gave an error page on 0.51.0, do it again now; nothing was saved then. (2) Import the
history, then Finance → Historic data → "Start the books where the history ends" (a second board
member confirms; alone in setup mode). (3) In the Stripe Dashboard, turn on Cards and ACH Direct
Debit, and leave Stripe's own email receipts off (the portal sends its own). (4) Download a new
recovery kit if you saved the off-site read-only key. Released before the full check, at the owner's
request; the full check follows with its fixes in the next release.

Fixes
- Saving an import, signing, refunds, month close and reopen, reimbursements, deposit batches, bank
  import reversals, e-signature, document disposal and publishing the President's letter gave an
  error page on the live server: they locked permanent (append-only) records in a way the portal's
  database login may not. They now use a lock that needs no change rights; a guard test and a test
  run as the live login keep it that way.
- Continue to Stripe and Pay now did nothing: the browser's security policy blocked the redirect to
  Stripe. The portal now opens Stripe's page by an ordinary link; the policy is unchanged.
- Sysadmin activity no longer fails on records with an "items" detail.
- New mailing: Preview lands on the preview and says when it was made; buttons in one row.
- A signing link that isn't yours says so and lists your own waiting signatures.

Money
- My account: a Make a Payment section with three buttons (one-time payment, monthly auto-pay,
  annual auto-pay). Pay up to a year of assessments ahead; the extra is credit for future charges.
  The automatic-payment status shows on the account with the exact next amount (surcharge shown).
- "Start the books where the history ends": the books start the day after the last imported month,
  with the imported closing balances (two board members; alone in setup mode).
- Budget page without sideways scrolling (months, quarters on narrower screens, cards on phones);
  seasonal lines show what is left to place and can spread the rest over the empty months.
- Reserve plan: archive, restore and remove components; year-end steps say when they are proposed.
- New installs post other owner charges to 4910 (an existing choice is kept).
- "Where our money stands" no longer shows how many homes are paid up (the board's page keeps it).
- PDFs: the logo sharp, beside the association's name on one line.

Everyone
- Signing asks for your passkey or authenticator app before showing the document.
- Back up now (sysadmin, fresh check, BACKUP typed); the backup schedule form laid out properly,
  with community and server times.
- The AI model can be changed without re-entering the AI key.
- Menu: the account block is just My profile and Sign out; one purple line in Board Mode; Help
  page spacing; the email logo without a white frame; System status lists only key changes still
  waiting.
- The portal manual (docs/manual): sysadmin setup and every feature.

Development
- Project standard 1.5.3. Simulations never gate a release. Test shards get 45 minutes.

## 0.51.0 — 2026-11-29

Action needed: after installing, check Finance → Statements → Reporting basis shows accrual for
this fiscal year; mark reserve-fund invoices as "Reserve fund" when entering them (the form hints
when a reserve category is used). If you use vendor reviews, turn them on in the setup wizard.

Money
- Accrual is the official reporting basis (D138): approved invoices are owed to vendors (accounts
  payable per fund) until paid; prepaid costs (an invoice covering months) are spread over them;
  every statement shows its basis and modified cash stays as a labelled supplementary view; the
  basis for a fiscal year changes only from the next year, by two board members. Voiding an
  approved, unpaid invoice: one board member, never their own matter, the board told.
- Historic import: credits and reversals as negative amounts on their own income or expense
  category, listed on the preview (D139); the Historic data card on the Finance overview.

Community
- Vendor reviews (D140, optional, off by default): residents review businesses they've used, with
  up to 4 photos (location removed, resized); the board approves before anything shows; duplicate
  businesses merge; a disclaimer that reviews are residents' own opinions.

Everyone
- Dashboard: one even inset and gap in each zone, one heading, equal Latest news and Coming up.
- A short name for the portal (Community details), used in the menu, tab titles and email subjects.
- Keys and connections: Livepatch shows as set up when the server has it on; the Django secret key
  row no longer says Missing; a failed test email says why.

Development
- The gate checks migrations with the test settings and runs as CI does; the secrets scanner's
  allowance holds three exact published values only (D143).
- Released without a full check, at the owner's request (regression/waivers.yaml); the full check
  follows now, with its fixes in 0.51.1.

## 0.50.0 — 2026-11-29

Action needed: after installing, wait for the next nightly backup before the first disaster
recovery test (it needs a backup made by this version); to keep a recovery kit that can reach
the off-site backups, save the read-only key on Keys and connections → Off-site backups: read-only
key, then download a new recovery kit.

Money
- Historic data import, format version 2 (D139): the package states its basis (accrual); a
  reconciling file explains each month's difference between the books and the bank (each row the
  month's change; the opening is the previous month's bank balance; the first month is not
  checked); the board can note a remaining difference (for example rounding) without changing a
  figure; the summary reads "N months differ before explanations, M after, K noted". Every
  imported month carries its basis, and insights never mix bases silently.

Server and safety
- Recovery kit (D137): carries a read-only key to the off-site backups (tested: it must not be
  able to write or delete), so a new server can restore from the kit alone.
- Quarterly disaster recovery test (D137): on the first Sunday of January, April, July and
  October the server restores the newest off-site backup into a throwaway copy, checks row
  counts, files and the append-only protections, times it against the 2-hour target and
  removes the copy; a failure is urgent. A sysadmin can also start one from Server tasks.
- Review the release notes before installing (D141): Install now and Install tonight open a
  page with the notes of every version being installed and an "Action needed" box; tick to
  confirm. (Shown from the next update after this one.)

Everyone
- Signatures record who they were given as (D142): ARC acknowledgements show the neighbour and
  the street line of the home ("Owner of 12 Example Lane"; one acknowledgement per home);
  e-signatures, written consents and payment-plan agreements show the office or capacity.
- Phone: the top bar is the menu icon, the logo and the Homeowner/Board chip; Help and search
  are in the menu; your name and account buttons are at the bottom of the menu.

Fixes
- Off-site backup clean-up skips backups still inside Cloudflare R2's bucket lock instead of
  failing (R2 answers "ObjectLockedByBucketPolicy").

Development
- Builder gate (D143): every change passes the cross-cutting checks, a secrets scan and the
  tests as CI runs them before it is merged.
- Released without a full check, at the owner's request (regression/waivers.yaml); 0.51.0
  follows, then one full check.

## 0.49.0 — 2026-11-29

Action needed: after installing, download a recovery kit from Server tasks and keep it, with
its passphrase as a separate item, in your password manager. Off-site backup settings already
on the server keep working; entering them on Keys and connections → Off-site backups is
optional (download a new kit afterwards).

Board
- Decisions waiting for you (D134): every decision waiting on a board member on one page,
  grouped by kind; one passkey or app check for a batch; sign-in resets with their own
  button; your own matters shown as Recused. The dashboard, My items and the
  Homeowner/Board switch all count the same list.
- Board digest (D133): each board or staff member chooses board email now, daily or weekly;
  urgent mail (security, keys, incidents, anything due within 2 days) still arrives at once.
- A more helpful dashboard (D133): "This week" (the five things that need you, each with why,
  when and one Start button), since your last visit, coming up, the money line; owners see
  what they owe and what needs them first.
- President's Letter (D128): an AI draft from the period's figures for the board to edit and
  approve (on Decisions waiting for you), published to owners in What's happening.

Keys and payments
- Stripe (D135): first keys and switching live payments on by one sysadmin, the board told;
  changing existing keys emails every board member at once and goes live when another board
  member confirms in person; moving to another Stripe account still needs two board members
  and 72 hours.

Server
- Server set-up from the browser (D136): off-site backups, Cloudflare R2 file store, push
  keys, text messages and the server's own secrets (Django key, database passwords, the
  master encryption key) as Server tasks; a recovery kit to keep in your password manager;
  the Repair page names no commands (D117).
- Walkthrough: a board-effort pass counts the clicks for six common board tasks.
- Released without a full check, at the owner's request (regression/waivers.yaml); one full
  check follows 0.50.0.

## 0.48.0 — 2026-11-29

Board and money
- Board agenda (D124): items arrive by themselves (budgets, reserve changes,
  contracts, collections at final notice, owner topic requests and 14 yearly
  governance topics); "Send for board approval" decides without a meeting by
  default (unanimous unless the Bylaws allow a majority), moving to the next
  meeting if it lapses; "Decisions waiting for you" takes one passkey or app
  check for a whole batch, including invoices, disbursements, reimbursements,
  payment plans, vendor activations and capital projects. Private
  (executive-session) items show owners one unchanging line; agendas, minutes
  and resolutions are published as PDFs and a searchable archive. Owners can
  request a meeting topic.
- Budgets (D115): expense lines in accounting setup, monthly amounts with a
  total line, one tile per year, Balance to Zero (a budget must balance to be
  adopted), adoption of exactly the figures the board approved, restatement by
  resolution. Reserve: a board-adopted minimum without components; year end as
  three resolutions (new minimum, sweep to reserve above an operating cash
  floor, owner credits proposed when the reserve is more than 10% over the
  minimum and nothing planned would take it below).
- Banking (D123): SimpleFIN replaces Teller; statement import from CSV, Excel,
  OFX/QFX and PDF (read by Gemini) with a preview, per-month totals, duplicate
  and wrong-month checks, reversal of a whole import, and upload on the
  Reconcile page; Find the difference; deposit suggestions; opening balances
  locked once transactions exist.
- Audit export for any period, unusual-payment detection, PDF versions of every
  report, owner balances shown as amounts.
Security and setup
- Security level High / Medium (default) / Low with a configurable confirmation
  time, delayed-with-notice changes, and an "always two people" list; initial
  setup mode (one person can approve while setting up; no real money moves).
- The setup wizard reads the governing documents and proposes settings with
  their source and quote for the board to confirm.
- Board-shortened account recovery (two board members, identity checked).
- Email method chosen explicitly (SMTP or SMTP2Go API); phone numbers checked
  and formatted; backups on a schedule with retention floors; provider health
  tests; incidents; records retention with "keep everything forever".
- E-signatures (DocuSign-style) with a sealed PDF and a verification page.
Everyone
- Board Mode and Homeowner Mode, a role map ("who can do what"), committee
  surveys, branded HTML email with the leaf logo, the community time zone used
  everywhere, ARC conditional approval pending a township permit, neighbour
  acknowledgement deadlines and reminders, documents attached to votes,
  activity history pages, Server tasks easier to find, and no server commands
  on any page or email.
- Project standard 1.3.0: Dependabot updates merge only after the portal's own
  checks have passed on that exact commit (the old auto-merge could merge before
  checks finished where branch protection lagged).
- Project standard 1.4.0: `run.py full-check-due [--maintenance]` says whether a release
  needs a full check first, from the portal's own rule; dependency-only maintenance
  releases skip the weekly and every-5-releases triggers.
- Fixes from the full check: voided bank lines kept out of matching and
  exports, SimpleFIN dates near midnight, invoice-number matching, statement
  files read only after a clean scan, cached icons, SimpleFIN pinned to the
  connection, existing installs keep their approval thresholds on upgrade.

## 0.47.2 — 2026-11-29

- Re-apply host security no longer stops at the outbound firewall step ("unexpected
  bridge name"): a Docker network without a custom bridge name is read correctly.
- Phone: the Menu button keeps its width beside a long association name.

## 0.47.1 — 2026-11-29

- Re-apply host security no longer stops at the file-integrity (AIDE) step:
  its two helper scripts are written from a temporary file instead of
  `/dev/stdin`, which a server task can't open.
- Finance overview cards no longer say "Shortcut: also in the menu under …".
- Tax worksheet → Filing deadlines: each filing links to its official form, instructions and where to file (IRS, IRIS, PA Department of State) and to the figures on the page.
- Form buttons keep their normal height: in two-column forms the buttons sit on their own row instead of stretching beside a tall field (e.g. "Levy for the board").

## 0.47.0 — 2026-11-28

- An 18-month simulation (D102): `python3 regression/run.py --stage simulation`
  (or the manual "Simulation" workflow on GitHub) runs the portal through 18
  months in about an hour on fictional data, with a moving clock, every
  scheduled job, fake Stripe, bank, mail and scanner, and the day-by-day
  checks: books balance, accounts match their ledgers, records stay
  append-only, months and the year close, statements and reminders go out.
  Snapshots at months 6, 12 and 18 can be crawled. Never part of a normal run.
- Audit fixes found by the simulation: adding the starter compliance items,
  event RSVPs and volunteer sign-ups are now recorded in the audit log
  (counts and ids only, no names).
- Full-check fixes: the simulation cannot reach the network (any outside call
  fails the run), refuses to drop any database but its own, limits months to
  1-24 and watches every append-only table; live mail and the bounce mailbox
  try each checked public address in turn; a non-ASCII digit in a port or id
  field gives a form error, not a server error; the CI and simulation
  workflows pin the same Postgres image as the server; on a phone, System
  status tiles wrap instead of widening the page.

## 0.46.0 — 2026-11-28

- Progress on every workflow item (D99): a stage strip at the top of ARC
  requests, owner and records requests, violations, collection cases, resale
  certificates, work orders, invoices, contracts, reimbursements,
  disbursements, votes, elections, payment plans, special assessments,
  insurance claims, capital projects, key changes, account recovery, sign-in
  resets and vendor onboarding: stages done, the current one, what is next and
  by when; "Step 3 of 5" on phones. Driven by each workflow's own definition.
- A menu and dashboard that fit (D100): board and staff menu sections start
  closed with their counts (the current page's section open); a per-role phone
  tab bar; the board dashboard summarises My items instead of repeating it;
  My items folds by group with an Overdue filter; Interest, Collections,
  ledgers and month/year close are paged or folded on long pages; "My ARC
  requests".
- Outbound firewall (D101): the portal's containers may reach only HTTPS, the
  mail relay and bounce-mailbox ports (and the tunnel), never private or
  internal addresses; applied by the install and by Re-apply host security,
  with a health check on System status.
- Full-check fixes: the firewall's rules are saved and loaded at boot before
  Docker starts, and new networks (first start, full restart, restore drill)
  are filtered before their containers start; live mail sending and bounce
  polling connect only to the public address they checked; mail port 25 is
  refused with a clear message (use 587, 465 or 2525); a home's ledger opens
  on its newest entries; a stage passed on a side branch shows "Earlier", not
  as still ahead.

## 0.45.0 — 2026-11-28

- Homes by address (D96): every "pick a home" field (Home neighbors, ARC
  affected homes, violations, ownerships, resale, payment rows, documents,
  paper mail, proxies) takes a street address with one type-ahead; lot numbers
  still work but are never needed. Homes and their owners are public within
  the community.
- Demo mode (D97): on the demo POC a board member or sysadmin can view the
  portal as any demo persona (owner, contact, tenant, board, treasurer,
  manager, ARC, auditor...) and switch back; every rule still applies, real
  logins are never targets, and switches are audited.
- Restore from a backup (D98): pick a backup point, confirm with a fresh
  passkey or authenticator and type RESTORE; a safety backup is taken first and
  put back on any failure; the board is emailed. Every server task emails its
  result. Reseeding no longer fails with "out of shared memory", failed tasks
  show the real error, and a new Blank dataset gives an empty portal.
- Full checks are due weekly, every 5 releases, before material security or
  accounting changes and before major releases (D91 amended). A backlog file
  lists agreed work not yet scheduled.
- Fixes from the 0.45.0 full check: in demo mode every operations, server and
  keys page is refused by default, sysadmin-only actions are refused and the
  fresh second-factor check refuses while switched; personas never touch real
  people or approve the real user's own proposals; a restore keeps who asked
  for it; mail-server tests connect only to the address that was checked; a
  bigger tap target on Records retention; searching a single-digit lot number
  works.

## 0.44.0 — 2026-11-28

- Keys and connections (D93): third-party keys are set up in the browser on
  System status → Keys and connections instead of on the server: email
  (SMTP2Go or an SMTP server), Stripe, the bank feed (Teller), USPS, the bounce
  mailbox, the AI key and the vendor documents key. Keys are tested before they
  are saved, stored encrypted, never shown again (only the last four
  characters), audited and emailed to the board. System administrators only,
  with a fresh passkey or authenticator check each time. Stripe and bank keys
  need a second board member's approval, and the Stripe account is locked:
  moving it needs two board members and 72 hours. Changes apply without a
  restart; the server scripts remain as a fallback. "Settings → Features
  (board)" replaces the wrong "Admin → Features" in the help and scripts.
- One-command install (D94): a fresh server is installed with one command that
  asks only for the Cloudflare tunnel token (and, optionally, the first
  officer's name and email for their sign-in link). It generates every server
  secret, hardens the host, starts the portal, checks it and is safe to run
  again.
- Fixes from the 0.44.0 full check: email and AI key changes also need a
  second board member, and every warning about a key change goes out through
  the settings in force before it; a changed mail server needs its password
  typed again and only public mail servers are accepted; removing keys needs
  the same approval; a waiting key change can be refused or cancelled until it
  takes effect; the vendor documents key can't be removed while vendor files
  need it; a seller's payment plan no longer stops the buyer's late fees or
  interest; SMTP2Go delivery records are kept when one message in a batch
  fails.
- Expense claims are board and committee work: owners no longer claim, and
  "Claim an expense" and "My reimbursements" are no longer on My account; switching a feature off now says it is hidden
  from the menu.

## 0.43.0 — 2026-11-27

- Email through SMTP2Go (D92): send through SMTP2Go's API (or keep plain
  SMTP); every 5 minutes the portal reads SMTP2Go's delivery reports, so
  bounces, spam complaints and unsubscribes mark the address without a bounce
  mailbox. ARC decisions now email the applicant, and the board sees
  Delivered / Bounced / Pending on each decision. System status has an Email
  card. `set-smtp2go.sh` sets it up; every set-up script now changes only its
  own lines in `.env` and puts back only those if its check fails.
- Server (D91): `docker compose` on the server always uses both compose files,
  cloudflared stays on its own network (updates repair it), a Tunnel network
  health check, and Restart on System status (system administrator, fresh
  sign-in check, audited). A minor release now needs the regression and
  walkthrough logs to be no more than one release behind.
- A shorter menu (D95): "My violations" replaces "Notices about my home";
  records requests are part of My requests; My reimbursements moved off My home
  to Finance overview, committee pages and My account.
- Setup wizard and screens: percentages entered and shown with %, including
  the card surcharge; example text in every wizard box instead of "DEMO -
  Replace"; common areas can be taken out of use and the step saves with none;
  Getting started spacing; the "+ File in a folder" box lines up; bigger
  checkboxes on phones; board dashboards show their work before Getting
  started; one bank status on the Finance overview; clearer names.
- Fixes from the 0.42.0 full check: forged bounce reports can no longer mark
  another owner's address; an approved expense claim can't be paid through the
  general invoice Pay button; a special assessment needs a vote that passed on
  it; collection costs and payment plans stay with the seller after a sale;
  special-assessment late fees respect a kept payment plan; buyers don't see
  the seller's instalments; nobody removes their own vendor conflict link;
  a seller on the board takes no step on their former account's refunds;
  stricter database-role and help-link checks; the receipt page error.
- Project standard 1.2.2: secret scan by pinned image with its allowlist read
  from main; findings with a clear fix go in the next release without asking.

## 0.42.0 — 2026-11-27

- Finance overview (D89): the first page of Finance, one card per part of the
  money side (money in, money out, books, planning, year end and tax), each
  with its status, its own waiting count and a link, and the funds' cash at
  the last closed month on top. It replaces "More finance"; every hub tile now
  shows its own count, so the menu bubble always matches what the page shows.
- Walkthrough fixes (D88): Board cues on board panels of Community pages (one
  Board actions panel on a meeting); My items split into Board work and Your
  home; the dashboard says when it shows part of the board queue; tab strips
  wrap on phones; Sysadmin activity, Reserve plan, Home neighbors and Owner
  accounts are shorter and clearer; breadcrumbs back from hub pages; no more
  duplicate settings tiles or sign-up filters; buttons no longer sit on the
  tiles below them.
- Project standard 1.1.0 (D90): one required CI check (ci-result), releases
  tagged and published from a merged version bump, the server installs the
  latest release tag, weekly Dependabot with auto-merge of small updates,
  weekly CodeQL, a privacy guard, and the standard regression commands. The
  project's instructions for Claude are split into short topic files.

## 0.41.0 — 2026-11-27

Fixes from the full check (D87):

- A board member who sold their home, or a co-owner removed from a deed, can
  no longer post, move, reverse or refund money on the account they were on.
- A co-owner removed from a deed no longer sees checks written after they left.
- Architectural review recusal now covers tenants and contacts of the
  neighbouring homes a request affects, and whoever owned them at the time.
- A candidate cannot open, extend or close their own election.
- Account recovery: "still waiting" emails at most once a day; statement and
  digest emails cannot be switched off during the lock afterwards.
- Online payments accept only a restricted Stripe key (rk_...): if the POC
  uses a full key, run set-stripe-key.sh again with a restricted one.
- The server refuses a database role with superuser rights; text messages
  refuse redirects; the sign-in picture is malware-scanned; the USPS password
  reaches only the worker; key scripts remove their .env backup copies.
- Rebuilding payment matching after "Move to account" now gives the same
  balances.

## 0.40.0 — 2026-11-27

The portal is now the association's books (self-managed, D69-D85):

- Books and automatic close (D69-D71): operating and reserve funds across the
  association's bank accounts, bank lines coded by rules (interest, fees,
  insurance, transfers...), and months that close themselves when everything
  balances; anything that does not becomes an exception for the treasurer on
  My items. Closed months are locked; reopening takes two board members. The
  year closes itself too, with financial statements, the annual accounting
  figure, a Form 1120-H worksheet, 1099 files (no tax ID numbers stored), PA
  filing deadlines and a signed year-end package with a treasurer handover
  sheet. Optional QuickBooks Online export.
- Special assessments, payment plans with schedules, expense reimbursements,
  vendor check printing and next year's budget pre-filled from this year
  (D75-D78).
- Optional features, all off until the board switches them on: interest on
  overdue balances, a 12-month cash-flow forecast, liens and legal steps in
  collections, capital projects, an owners' operating-vs-reserve and
  budget-vs-actual summary, insurance claims (D80-D85).
- Vendor onboarding (D79): a single-use link where a vendor fills in their
  details, W-9 and insurance certificate (encrypted in the portal; key set on
  the server with set-vendor-key.sh), reviewed by two board members before
  any invoice can be paid.

## 0.39.0 — 2026-11-27

- Renewals (D72, Maintenance → Renewals): the association's insurance
  policies, vendors' insurance certificates and contracts' renewal and
  cancellation-notice deadlines, with My items and one board email per
  reminder; the board decides contract renewals. The resale certificate reads
  the current liability policy.
- Records retention (D72, Settings → Records retention): keeping periods by
  document category, records past their period listed for the board, removed
  only when two board members agree and never under a legal hold; the record
  of what was disposed of stays. Each document shows who opened or downloaded
  it. Plain-text versions can be compared side by side.
- Monitoring (D74): System status now warns about failed or stuck background
  jobs, payment processing failures (and the board gets a to-do when an
  automatic payment fails), and the server's disk and database growth with
  a "disk full in N days" estimate; an incident timeline lists what happened.
  Optional: bounced emails read from a bounce mailbox (set up with
  `set-bounce-mailbox.sh`); a bounced official notice asks the board to send
  a paper copy.
- Owner help (D73): a getting-started checklist that follows what each owner
  has actually done, a welcome page after first sign-in, "How it works" pages
  for paying, architectural review, violations, voting and requests that show
  your current rules, help in portal search, and "Ask the board" on every page.

## 0.38.0 — 2026-11-27

- The demo community now has records in every state of every section, with
  something waiting at each next step, and a test login for every role
  (including a board member with their own matters and a recused ARC
  reviewer). docs/demo-test-guide.md says what is seeded, where to find it and
  what to try, including what should be refused. Reseed from Settings → Demo
  data to get it on the POC.
- Fixed: an owner with more than four to-dos saw a "See all in My items" link
  on a phone that led to a refused page; owners now see all their to-dos on
  the dashboard.

## 0.37.0 — 2026-11-27

- Secret ballots are sealed while they wait to be mixed (D68). A secret
  vote's, election's or anonymous survey's choice is encrypted, padded to one
  size, before it is stored, and opened only when it is shuffled into the
  results. Someone with the database, a backup or the server's logs, but not
  the server's secret key, can no longer link a home to how it voted. Votes
  still count once per home and none is lost on an error.
- The server's secret key now also protects open secret ballots: keep
  `.env` apart from backups, and rotate the key only with the old one listed
  in `DJANGO_SECRET_KEY_FALLBACKS` until open secret votes close (runbook).

## 0.36.0 — 2026-11-27

- Surplus distributions follow the Declaration (D67). A surplus is split in
  proportion to the assessments paid in its fiscal year (or equally per
  home, as a setting) and posted as statement credits that pay the next
  assessments until used up.
- The credit stays with the home by default: what a seller paid towards
  goes to the home's account, so the buyer receives it. A setting makes it
  follow the owner who paid instead (a seller's share then waits on their
  old account to be refunded).
- Paying a surplus by check is off unless the board switches it on.
- Community setup has a new "Surplus and refunds" step with these choices
  and what the law says.

## 0.35.0 — 2026-11-27

- Refund checks are made out to the right people: today's owners while the
  home is still theirs, or the owners at the sale once it is sold. A co-owner
  taken off the deed is no longer named on the check or used as its address.
- Payments to board members are processed by another board member (D66).
  Nobody prints, writes, voids or clears a check to an account they are or
  were on the deed of, sellers included, and the manager never processes a
  check to a board member. "Mark as issued" writes the checks you may write
  and names the ones left for another board member.
- A board member who no longer owns a home here shows on the board's My items
  as "End <name>'s board seat": board members selling their home resign first.
- The start-up exception for board seats is one-time: once two seats have
  been recorded, a new seat always needs a second board member, even if seats
  later end. An owners' election can still seat its winners on a board of one.

## 0.34.0 — 2026-11-27

- Board members' own homes are handled by another board member (D65). Your
  requests, architectural requests, notices, bookings, account, collection
  case, resale certificate and refunds are homeowners' matters like anyone
  else's: every board member can read them, but you can't take the board's
  steps on your own (assign, start, decide, close, waive, post a charge or
  credit, record a payment, write a letter, approve a booking or a change to
  your account...). The page shows it as your home's page, without the Board
  label: "This is your own home's request: another board member handles it."
  You still reply, withdraw, respond, add photos, cancel or pay as the
  homeowner. Internal staff notes on your own matter are hidden from you, as
  for an ARC reviewer who is recused. Your own matters leave your board work
  in My items; if no other board member or the manager (with two-step
  sign-in) can act on one, My items says "Only you can act on … and it's
  your own — another board member is needed". Refused attempts are in the
  audit log.

## 0.33.0 — 2026-11-27

- Acting for the board is now easy to see (D64). Pages in the board's
  sections carry a "Board" label beside their heading and a coloured strip
  at the top; in the menu, Association, Maintenance, Finance and Admin sit
  under one "Board" heading in the same colour. Decision buttons say who is
  acting ("Approve for the board") and their confirmation ends "You're
  acting for the association."; where a decision is about your own home or
  your own request, the page says another board member must decide before
  you click. Board members with a home see their dashboard in two parts,
  "Board work" (first when something waits there) and "Your home". Board
  and staff notification emails start with "[Board]"; statements, notices
  and receipts don't. Same login, same menu, no extra sign-in.
- Settings opens on Community setup: where setup stands and every step,
  then "Change one thing" links. Features is one page (the setup step), and
  My items has one banner for setup and the rules still missing a citation.
- Shorter board menu: Reserve plan, Online payments, Disbursements and
  Resale certificates moved to More finance; only the busiest board section
  starts open. Server task history is on Sysadmin activity for the board.
  Committees open from Board and committees.
- Clearer names: the setup step for recovery waiting times is "Account
  recovery rules" ("Sign-in and security" is your own page); "Record payments
  received" (owners' payments) and "Write checks" (the association's
  checks); the My items group "Owner requests", with one line of links
  instead of count tiles; a former owner's menu section is "My history".
  The manager's Settings and the auditor's Community settings link straight
  to the page.

## 0.32.0 — 2026-11-27

- Walkthrough 2 fixes, part A (D63). The dashboard and Community settings no
  longer print a developer note. Board, executive and committee meetings no
  longer offer owners a proxy or show an owners' quorum (owners may attend and
  speak; they do not vote there), and the portal refuses such a proxy. The
  meeting packet .zip downloads for everyone again: a file that cannot be read
  is left out and listed in NOT-INCLUDED.txt. Delinquency notices are no
  longer offered on Paper mail for every home: the collection case's letter
  has "Also prepare a paper copy" for that one home. Voting's Open list no
  longer shows drafts; the board has a Drafts filter. Community setup shows
  each law once per step, with the law panel closed on phones.
- Phones: every table reads as cards, "Unsaved changes" stays hidden until
  something changes, amounts on the dashboard never break over two lines,
  Save bars sit above the tab bar, Community settings has "Jump to section",
  Sysadmin activity counts repeats on one row (100 rows a page), Record
  payments starts with three rows and adds rows without losing what was
  typed, the surplus form keeps the homes to pay by check in a closed panel,
  a home's account has one small Actions menu per entry, Calendar's New
  event and New meeting open in place, Home neighbors has one Save all, and
  People has a find box and sign-up filters.

## 0.31.0 — 2026-11-26

- Can't sign in? The sign-in page now has one help link instead of two. It
  asks what's wrong and takes you to the right step: forgot your password
  (the emailed reset, as before); lost your phone, passkey or app (type a
  recovery code or use another device, otherwise recover your sign-in after
  the waiting period); setup link expired or never finished (ask the board
  for a new setup link, which shows on the board's My items); no access to
  your email (the board helps, with who to contact); locked out (how long to
  wait, from the settings in effect, then Try again). None of these pages
  says whether an account exists. Old links to the password reset and
  account recovery still work.

## 0.30.0 — 2026-11-26

- Votes and elections are timeboxed (D61): opening one needs an opening and
  a closing time, at least the shortest voting period apart (a Community
  setting, 7 days by default). Voting closes by itself at the deadline and
  the results are counted then, secret ballots included. The board can
  extend a deadline once, with a reason, before it passes (owners are told),
  never shorten it, and close early only if Community settings allow it.
  Owners who have not voted get a reminder with their personal link 48 hours
  before the close, and everyone is told of an extension, straight away even
  if they chose the weekly summary. The deadline shows on the Voting list, the page, the
  email and My items ("Vote by ...").
- Turnout while voting is open: the board and the manager see "N of M homes
  have voted", the quorum needed and whether it is reached so far, a
  progress bar and which homes have voted (addresses only, with a CSV
  download); surveys show how many people have responded. Nobody sees how
  the votes are going until voting closes, for votes, elections and
  surveys alike. Owners see whether their own home has voted, and the
  turnout only if Community settings allow it. My items tells the board
  "Vote closes in 30 hours: 61% turnout, quorum met".
- Community setup: the voting period, early close and owner turnout
  settings are in the meetings and voting step; the server step now shows
  where uploaded files are kept; a check keeps every setting, feature and
  server script in the wizard as they are added.

## 0.29.0 — 2026-11-26

- USPS tracking for paper mail (optional, Admin → Features → USPS tracking):
  once a sysadmin enters the association's USPS Business Customer Gateway
  login on the server (`sudo bash infra/poc/set-usps.sh`), the portal reads
  USPS Informed Visibility scans of barcoded letters every 4 hours for 30
  days after mailing. The mailing page shows each letter's status (Mailed,
  Processed, Sorted for delivery on a date, No scans after 5 days) and the
  last scan; the meeting page says how many paper notices were sorted for
  delivery. Letters with no scan after 5 days go on My items to check the
  address. Paper mail settings shows whether tracking is connected; System
  status has a "USPS tracking" check, and the Server step of Community setup
  shows whether it is set up.

## 0.28.0 — 2026-11-26

- Forgot your password? The sign-in page links straight to it. The emailed
  link (valid an hour, works once) still asks for your passkey, authenticator
  app or a recovery code before you choose a new password, never signs you in
  by itself, and every address on file is told "Your password was changed".
- Fewer lockouts: My items asks you to add a backup sign-in method (a second
  passkey, or a passkey and an app) and to make new recovery codes when two or
  fewer are left. Recovery codes are shown once, with a printable page and a
  text-file download.
- Lost your phone and your recovery codes? Homeowners, account contacts and
  tenants can recover their sign-in themselves from Sign-in help: a 48-hour
  wait, alerts to every email address on file, your phone (if you get texts)
  and the board, Cancel for you and the board (signing in normally cancels it
  too), then a new passkey or app. For 48 hours afterwards votes, proxies,
  contact details, notice and text choices, automatic payments and account
  change requests are locked, with a banner saying until when. Board members,
  officers and staff keep the two-board-member reset.
- The waiting period and the lock are Community settings ("Sign-in and
  security", also a step of Community setup): at least 48 and 24 hours, at
  most 14 days.
- A board "new setup link" is refused for a login with any account recovery
  on record; that person needs the two-board-member reset.

## 0.27.0 — 2026-11-26

- Someone who accepted their invitation but closed the browser before adding
  a passkey or app is no longer stuck. The board sees them on Sign-ups as
  "Signed in, no passkey or app yet" and in My items after a week, and can
  send a new setup link to the address on record. Anyone who ever had a
  passkey or app still needs the two-board-member sign-in reset.
- The "Your setup link expired" page says what happened and what to do next.
- An invitation link stops working as soon as the person's email on record
  changes.
- Being signed out for having no passkey or app is recorded in the audit
  log. New tests check that every page in the portal sends a login without
  a passkey or app to setup (D59).

## 0.26.0 — 2026-11-26

Hardening after an external review (D57).

- Files waiting for a malware scan: System status lists each one (where it
  belongs, when it was uploaded, how long it has waited, size, scan attempts
  and what the last attempt said, and "Stuck" after 15 minutes), never its
  name or whose it is. "Scan waiting files now" queues them. Files the
  scanner could not check at upload are now retried by themselves, two
  minutes later and every 10 minutes while the scanner answers; before, they
  stayed blocked until someone ran a command. A health check fails when a
  file has waited more than 30 minutes.
- Production refuses to start without ClamAV and clean-scan-only downloads
  (the POC too), with mail redirected to one inbox, or with HSTS under a
  year.
- Backups health: in production, a missing or day-and-a-half-old off-site
  copy, or no passed restore drill in 90 days, is a failure; restore drills
  record themselves and Server tasks shows the last one. The POC says plainly
  when it is not production-ready.
- django-allauth 65.23.0 (security release for rate limits).
- CI: secret scanning (gitleaks), a vulnerability scan of the image (Trivy),
  CodeQL, and the page crawl of every role.
- Infrastructure images (cloudflared, ClamAV, Postgres, SeaweedFS, Mailpit)
  are pinned and updated through tested Dependabot pull requests; the VM no
  longer pulls the newest cloudflared every day.
- The meeting packet page's crumb goes straight to the meetings list.
- Documentation: README, late fees, the security review's scope, and a
  go-live checklist in the runbook.

## 0.25.0 — 2026-11-26

- Secret ballots, election ballots and anonymous survey answers can no
  longer be matched to who cast them, even by someone reading the database
  afterwards (D56). The choice waits in a mixing pool with no name on it and
  is written later, shuffled with others, in a separate step. While a vote is
  open the board's results say how many ballots are still "waiting to be
  mixed"; closing the vote, election or survey counts every one of them.
- Votes cast before this release keep the old layout (demo data only): run
  real secret votes only on this release or later.

## 0.24.0 — 2026-11-26

- Paper mail (Association → Paper mail, board and manager): letters for
  owners who get official notices by post, one per home and mailing
  address, from a meeting notice, a budget notice, the Letters and
  certificates wording or a blank letter, with placeholders and a preview.
  One PDF of letters laid out for #10 window envelopes (single or double
  window, positions adjustable with a test page), #10 envelopes, or a sheet
  of 30 address labels. "Mark as mailed" is recorded and shown on the
  meeting page; My items reminds until then.
- Optional USPS tracking barcode (Intelligent Mail) on window letters and
  envelopes, once a Mailer ID is entered on Paper mail settings.

## 0.23.0 — 2026-11-26

- Import homes and owners (Homes and owners → Import homes and owners, also
  from Community setup): download an Excel or CSV template, fill in the
  homes, addresses and owners, upload it, see what would change and any rows
  to fix, then import. The file is checked for malware, kept privately for
  the board and deleted after the import or after 30 days. Homes that
  already have owners are left alone and importing the same file twice adds
  nothing. The server command `import_register` now reads Excel files too
  (D54).

## 0.22.0 — 2026-11-26

- A second demo dataset, "Fresh start": a community the declarant has just
  handed over (44 homes and owners, a declarant-appointed board of three, a
  sysadmin, a placeholder Declaration, nothing else yet). `seed_demo
  --dataset fresh_start`; the full Oak Creek demo stays the default (D53).
- Demo and test portals only: Settings → Demo data lets a sysadmin replace
  everything with either dataset (type RESEED to confirm). The server takes
  a backup first, keeps real logins with their passkeys, app codes and
  sysadmin role, and is back in about a minute. The page does not exist on
  a real deployment, and the server refuses it there too. A box (ticked by
  default) makes the person reseeding a board member and the owner of a
  demo home in the new data, so one login keeps working as sysadmin, board
  member and owner.
- A loud warning (startup check and health check) if demo data loading were
  ever switched on in production.

## 0.21.0 — 2026-11-26

- Disbursements (Finance, optional feature, on by default): the board can pay
  money back to owners. A surplus distribution splits a total equally across
  every home (the odd cents in address order) as statement credits or checks,
  under a board resolution; an owner refund pays a former owner's credit by
  check after a sale (My items says "Refund $X to the former owner of
  <address>"). A board member other than the one who proposed it approves
  (two at $500 and over); statement credits post on approval and refunds when
  the check is recorded. Checks come from a check register (CSV or PDF) for
  the bank's bill pay, or print on the association's pre-printed check stock
  with an alignment test; then the board records the check numbers, marks
  them cleared (suggested from the bank feed) or voids them (the credit comes
  back). Uncashed checks show up after 90 days. The accounting export,
  reconciliation and bank feed include them. When reserves are above the
  adopted plan's target, Disbursements and My items say so.
- Owners see a surplus credit on My account; former owners see their refund
  check in My history.

## 0.20.0 — 2026-11-26

- Community setup (Settings → Community setup): a step-by-step walk through
  every set-up decision for the board: the community's details and
  letterhead, what the monthly assessment is called and how much it is, late
  fees, online and automatic payments, notices, architectural review,
  violations, common areas, owner requests, meetings and resale, privacy,
  features, then where people and access and the server stand, and a review
  that flags anything still at its default or without a citation. Each step
  shows what Pennsylvania and federal law say about the choice. It saves
  through the same settings and confirmations as the existing pages, and can
  be run again at any time; "Finish community setup" is on My items until
  done (D51).

## 0.19.0 — 2026-11-26

- Automatic payments can now be once a year: the payer chooses "Once a
  year" and a month, and on that month's due day the next 12 months'
  assessments are paid in one payment, less any credit on the account. The
  money becomes prepaid credit that pays each month's assessment as it is
  charged. Months before the first yearly payment, or between the end of
  the prepaid months and the next yearly payment after a change of month,
  are paid automatically month by month; no month is ever charged twice. The set-up page and Stripe's page
  say which schedule and roughly what amount; the schedule can be changed on
  the automatic payments page and takes effect from the next charge.
- Automatic payments above $500 (a new Community setting, surcharge
  included; it replaces the old percent ceiling) are no longer charged
  straight away: they wait for the board's review. The board approves or
  declines from My items or Online payments (never for a home they pay for,
  and never the manager); a declined or expired (14 days) payment is not
  charged and the owners are emailed (D47).
- Online payments lists homes by address in the automatic payments table.

## 0.18.0 — 2026-11-26

- Phones: every button and link is at least a thumb's size, buttons wrap
  instead of running off their card, and money tables (My account, home
  accounts, Owner accounts, Invoices, Collections, Invitations and more)
  become one card per row. A bar at the bottom of the screen opens the
  Dashboard, My account or My items, Voting or Search, and the Menu.
- Filters and tabs (My requests, Voting, Homes and owners, Owner accounts,
  Invoices, Invitations, Resolutions) change the list in place, without
  reloading or jumping to the top; Back and Forward work.
- One button per form: "Ask the board a question", "Ask for approval of a
  project" and the Voting and Resolutions "New ..." buttons open their form
  where they are and hide while it is open.
- Main actions first: Pay online and the statement under the balance on My
  account; Record a payment, Post a charge and Post a credit at the top of a
  home account; the deposit total and Record deposit at the top of
  Accounting.
- Find a home by number, address or owner on Homes and owners; Owner
  accounts can show only homes with a balance; Invitations filter by status.
- The month to charge is a list of months in words with already-posted
  months marked. With automatic posting on, the card shows when the month
  was posted and the next run; if a month is missed, the board is emailed
  once, it appears in My items and on System status, and the card offers
  the button for that month.
- File inputs look like the portal's buttons; date fields match the other
  inputs; committee forms have visible labels; Community settings and ARC
  request types fold into sections.
- Contacts no longer see a resale certificate link they cannot use, and a
  refused or missing page keeps the portal's layout with a way home (D48).

## 0.17.0 — 2026-11-26

- Homes and owners has a Sign-ups view for the board (who has signed up,
  how homes get official notices, invite everyone, reminders and every
  invitation); the separate "Invitations and sign-ups" menu entry is gone and
  its old address leads there. The sysadmin's page is now called Invitations.
- One name per thing: "My home improvement requests (ARC)" on My home and
  My history, "Work order #3", "Invoice PP-102 · vendor", My items groups named
  after the page they open (Voting, Invoices, Second approvals, People...),
  plainer report names, and a tenant's Voting is called Surveys.
- Community settings: a section index at the top, sections that fold away,
  the card surcharge typed as a percent (3 or 2.5; still at most 3%), and
  plain wording for reading neighbor acknowledgements from scanned forms.
  ARC request types fold to one line each with their citation.
- Former owners: My history shows a running balance, a statement PDF for
  their period, and whom to ask about the balance.
- My account links to the people on the account on My home instead of
  listing them twice.
- Ways back: breadcrumbs on every Settings page, Access review and Neighbor
  acknowledgements.
- Sysadmin activity shows 30 days at a time with Older and Newer, by day,
  with filters and a CSV export (recorded in the audit log).
- ARC reviewers choose their position from an empty list (nothing is
  recorded by accident), and steps they can never take are no longer shown.
- Auditors and sysadmins see their usual pages on the dashboard instead of
  an always-empty to-do list; Quick actions moved up under the to-dos.
- Documents: "Ask to inspect it" opens the request form; meeting packets are
  listed under "Meeting packets".
- Phone menu: staff see their work sections open when something waits there,
  and Sign out is at the top of the drawer.
- Accounting setup has its own tab, grouped under plain headings with a line
  on what each account is for, the whole account visible, and the opening
  balance and its date required together; Accounting shows a one-line
  summary.

## 0.16.0 — 2026-11-26

- Meeting notices now include the join link itself (owner decision), and the
  board can mark a meeting held at any time.
- Meetings are now part of the Calendar: one menu entry, with All /
  Meetings / Events and Past meetings (approved minutes are linked there).
  Board members and the manager schedule meetings with "New meeting" next
  to "New event". The old Meetings address leads to the calendar's
  Meetings list. Executive sessions show only in the board's view (D49).
- Meetings say where they are: a place, a link to join online, or both,
  with an optional end time. The join link is shown only on the portal to
  people who can open the meeting, never in emails. Events can have a join
  link too.
- "Add to calendar" on every event and meeting: Google Calendar, Outlook.com,
  Microsoft 365, or a calendar file for Apple Calendar and Outlook desktop.
- Clicking an event anywhere (calendar, dashboard, search) opens its page;
  a meeting opens its meeting page.
- The meeting page shows the board's steps in order and only those that
  apply now, in one panel that starts closed on phones.
- Marking a violation cured is now a board decision; the manager can no
  longer do it.

## 0.15.1 — 2026-11-26

- Bank feed: a guided one-time script sets up Teller on the server
  (`sudo bash infra/poc/set-teller.sh`): it checks the certificate and key
  belong together and have not expired, saves them, creates the token key,
  restarts and checks the result. The Bank feed page now says this in plain
  words instead of pointing at a developer document.
- The Stripe key script now checks the key with Stripe after saving it
  (test or live mode, and whether the read rights are in place).
- Server tasks: "Send a test email" has a Start button.
- Sign-in: the "Use my passkey instead" button is styled like the other
  buttons (it had no padding or rounded corners).

## 0.15.0 — 2026-11-26

- Automatic payments (optional feature, off by default; needs Online
  payments): owners and authorized contacts can have each monthly assessment
  paid on its due day from a bank account (no fee) or a card (credit cards
  with the surcharge), saved on Stripe's page. Credit on the account is used
  first; late fees and other charges are never paid automatically. A payment
  that doesn't go through is emailed and shown as a to-do, soft declines are
  retried once after three days, and automatic payments pause after a hard
  decline or a second failure. Turn it off any time on My account; it ends
  when the home is sold. The board sees statuses and failures on Online
  payments (D46). Stripe test mode only until the HOA's own Stripe
  account is set up.

## 0.14.0 — 2026-11-26

- The health alert email now says what the server errors were, in plain
  words: for each of the five most common kinds in the last hour, which page
  or background job failed, why, whether people saw an error page and what
  to do, with a "Technical:" line underneath for the portal's maintainer
  (error type, where in the code, route, release, times in site time), and
  "and N more kinds" when there were more. System status has a new "Recent
  server errors" card with every kind from the last 24 hours. The health
  probe's and the "email unavailable" page's deliberate 503s are named as
  such. No web addresses, messages, names or IP addresses are recorded;
  counts and error kinds are kept 30 days (D45).

## 0.13.0 — 2026-11-26

- Sign-up asks owners how they want official notices: after setting up a
  passkey or authenticator app, a one-time "Official notices" page offers
  "Yes, email me official notices" or "No, keep sending them by post",
  explaining that email saves the association postage and printing. Skipping
  leaves a My items to-do, which owners who never answered also get. The
  choice and the wording version are recorded and audited (D44).
- Invitations and sign-ups shows how many homes get notices by email, by
  paper, or have not answered, and the wording owners agree to.
- My profile has one "How we reach you" card: official notices, emails (with
  "Also send official notices here"), phones with Mobile/Home/Work, and one
  mailing address for post ("Same as my home's address" or a different
  address in separate fields). Addresses typed the old way show as "Address
  on file (please check)" with a to-do. Letters use the new address first.
- Text alerts are opt-in under Phone: off by default, a texted code still
  required, unticking stops them at once. Adding a phone never signs you up.
- Routine updates: "One email per update" or "A weekly summary, only sent in
  weeks when there is something new". The summary skips updates you can no
  longer open.

## 0.12.0 — 2026-11-26

- Fixed: the installable-app update check (`/sw.js`) failed with a server
  error on the live server for every signed-in visitor (it asked for the web
  address of an empty static file name, which the production file store
  refuses). That was the cause of the "server errors" health alerts.
- The account statement is easier to read: a box at the top says the amount
  due and the date to pay by ("Past due since ..." when late), or "You have a
  credit of $X. Nothing to pay.", or "Nothing to pay. Thank you."; then what
  the amount is made of (each unpaid charge, partly paid ones marked), months
  already paid ahead by a credit, how to pay, and the account activity with
  payments in their own column and a "Balance brought forward" line. The
  tear-off slip stays at the foot; a long history moves the activity to the
  next page so the summary and slip fit on page 1.
- When online payments are on, the statement (and the statement attached to
  delinquency notices) carries a "Pay online" QR code. It holds only the
  portal's address of the pay page: whoever scans it signs in first and
  then sees their own home's charges, never anyone else's. The card
  surcharge is stated from Community settings (D43).

## 0.11.0 — 2026-11-26

- The monthly charge is called what the covenants call it: "Assessment" by
  default, or the board's word from Community settings ("What the regular
  monthly charge is called", with its citation). Pages, emails, letters, rule
  labels and new charges use it; every new monthly charge reads
  "Assessment – December 2026". Charges already posted keep their wording (D42).
- A statement by email when the month's assessment is posted: the amount due,
  the pay-by date (or "nothing to pay" / covered by prepaid credit), links to My
  account and Pay online, and the statement PDF attached. On by default for
  owners and authorized or view-only contacts; untick it on My profile to stop.
  Sent once per account per month, never to tenants or former owners.

## 0.10.0 — 2026-11-26

- My home → "Ask to add someone" asks for the person's email, which they sign
  in with. If they don't use email, a box keeps them on the account as a
  record only, without a sign-in. When a board member approves, the portal
  emails them an invitation to sign in. If it cannot (for example, the email
  already has a login), the approval still stands and the board is told to
  send the invitation from Invitations and sign-ups. Before approving, the
  board sees whether an invitation will go out (D41).
- Owners can ask to change the owners on the deed: add an owner (a joint
  owner, a trust or an entity) or remove one (for example after a death or a
  quitclaim). They attach the recorded deed and give its date. Only the board
  and that account's owners can open the deed. A board member who is not the
  requester, and not the person added or removed, approves. The account must
  keep at least one owner; a sale is still recorded by the board (D41).

## 0.9.0 — 2026-11-26

- Homes are named by their address everywhere, not by lot number (D40): menus,
  page titles, lists, forms, emails, My items, the dashboard, search results,
  payments (Stripe line item and receipts) and the Preview as owner banner.
  "Lots and owners" is now "Homes and owners", a lot's account page is the
  "Home account", and "Lot neighbors" is "Home neighbors". Lists of homes are
  in address order.
- A home's title is its address, with the lot number as a small grey line
  beneath it (My home, My account, Homes and owners, Home account, and the
  headers of requests, violations, collection cases and resale certificates).
- Formal documents name the home as "165 Imaginary Orchard Way (Lot 30)":
  resale certificate, statements, delinquency letters, ARC decision letters,
  violation notices and the printed neighbor acknowledgement form.
- CSV exports start with an "Address" column; the roster, the accounting
  journal, AR aging, the collections and owner transfer reports keep a
  "Lot number" column at the end. The board can still search by lot number.
- The board's My items warns about any home with no address recorded.

## 0.8.0 — 2026-11-26

- System status shows malware scanning at a glance: answering or not, ClamAV
  version, signature age, files scanned, infected and errored in the last 7
  days, and files waiting to be scanned.
- A "Server resources" card: memory really in use (without the disk cache),
  swap and processor load, read by the VM agent once a minute from /proc.
  A "Server memory" health check emails the sysadmins when less than 10% of
  memory stays free for 10 minutes (D39).
- For the team: `/walkthrough` (independent walkthrough of every role on
  desktop and phone) and `/full-check` (regression and walkthrough together).

## 0.7.0 — 2026-11-26

- Updates can wait for the night: System status offers "Install now" or
  "Install tonight at 4:00 am" (Eastern), with "Cancel tonight's update" until
  then. At that time the update agent installs the newest version (D38).

## 0.6.2 — 2026-11-26

- System status on a phone: cards stack in one column and their buttons fit;
  a health check's button sits below its text. The Backups check points to
  Server tasks instead of a server script.

## 0.6.1 — 2026-11-26

- Faster checks before each update: the automated tests run in four parallel
  shards, so a pull request is ready in about 3 minutes instead of 8. No
  change to the portal itself.

## 0.6.0 — 2026-11-26

- Server tasks (Admin → Server tasks): take a backup, restore drills, off-site
  lock check, re-apply host hardening and health checks, started in the portal
  and run by the VM agent from a fixed list (D36). "Take a backup now" on
  System status.
- Version numbers: System status shows the release number and the number of
  an available update (D37).

## 0.5.1 — 2026-11-26

- The board can move a payment or credit to another ownership account of the
  lot (Move to account, D35).

## 0.5.0 — 2026-11-26

- Online payments through Stripe (test mode), open-item accounting with money
  kept per ownership account, bank feed (Teller free tier or statement files),
  reserve plan, portal search, surveys, event RSVPs and volunteer sign-ups,
  meeting packets.
- Streamlined menus and pages: one Voting page, Lots and owners, Invitations
  and sign-ups, Budget and reserves, Board and committees, meetings on the
  calendar, the meeting page as the hub.
- Every finding of the full regression and security audit fixed.

## 0.4.0 — 2026-11-25

- Milestone 4: backups and restore drills, off-site locked backups, health
  monitoring, email digest, onboarding, annual meeting and elections, budget
  notices, compliance calendar, written consent, accounting export and
  reconciliation, collections letters, reservations, installable app, texts,
  access reviews, retention, host hardening, updates from System status.

## 0.3.0

- Milestone 3: accounts and contacts, owner requests and threads, committees,
  folders, contracts, roster, FAQ, ARC neighbor acknowledgements.

## 0.2.0

- Milestone 2: community rules, directory, calendar, announcements, documents,
  meetings, voting, architectural review, violations, vendors and invoices,
  owner ledger, budgets, collections, resale certificates, reports.

## 0.1.0

- Milestone 1: accounts with mandatory MFA, lots and ownership, role-scoped
  access, audit log.
