# Operations: health, incidents, backups and demo mode

Everyday operations for sysadmins, after the set-up in [sysadmin-setup.md](sysadmin-setup.md). All of it is in the browser; the server's console is needed only for the first install and, if nothing else answers, the installer's repair mode.

## Health

**Where:** Board Mode → Server → **System administration** (sysadmins).

- Health checks run every 10 minutes; a failure or recovery emails the sysadmins and goes on the **Incident timeline** (D74). The meaning and fix of each check: [sysadmin-setup.md §9.1](sysadmin-setup.md#91-what-each-check-means-and-how-to-fix-it).
- **Provider tests** (D107): each configured provider (mail, delivery reports, bounce mailbox, Stripe, bank feed, file store, malware scanner, Gemini, USPS, off-site bucket) is tested hourly; **Test providers now**; history on the Provider tests page (kept 90 days). An optional daily canary email goes to `PROVIDER_CANARY_EMAIL` if set on the server.
- **Server errors** are recorded as signatures (type, page, our code line, hour; never the URL, message or user), described in plain words (D45).
- **Server resources**, **Storage and database growth** (days until the disk is full), **Malware scanning** (files waiting: **Scan waiting files now**), **Host security** (automatic updates, auditd, AIDE, Falco, the outbound firewall, kernel live patching, restart needed).
- **Site color scheme** (System administration; sysadmin only, D182): the scheme everyone here sees until they pick their own on My profile → Appearance. A live portal defaults to Oak Green, the development site and the test box to Creek Blue, so they are easy to tell apart; the test box keeps its red banner. There is no colored bar at the top any more; the browser tab is still tinted.
- **Send a test alert** proves the server's alert path reaches every sysadmin.
- **Free disk space** (System administration, 0.88.0): removes what earlier updates left on the server (older copies of the portal's program, the build cache beyond 2 GB) and shows how much it freed; every update does the same by itself. Days when an update or a clean-up freed space are left out of the disk estimate; growth on update days still counts. Why and what it never touches: [sysadmin-setup.md §9.5](sysadmin-setup.md#95-disk-space-and-updates-free-disk-space).

**Weekly habit:** System administration all green, the last backup and off-site copy under 36 hours, no restart waiting, the recovery kit current, any open key changes decided.

## Claude connections (D-CONNECTOR)

**Where:** System administration → **Claude connections** (sysadmins; shown while the board has the Claude connector on). Which board members have Claude connected, since when, their last question, how many calls and the latest day each connection ends unless its member renews it (7 days without a question ends it sooner). **End this connection** stops it at once and emails the board member, who can connect again from their own page. To stop everyone, a board member switches the connector off on Features. The page shows names, dates and counts only, never what was asked.

## Helper insights

**Where:** System administration → **Helper insights** (sysadmins). How owners and the board use the helper: which helper people use, what they ask about (topics from a fixed word list), how well it answers, when and where they ask, which AI model answered and what it costs, for the last 30 days, 90 days or 12 months. **Questions it couldn't answer** comes first: how many questions it couldn't answer, and, if you are also on the board and the Community guide is on, those questions grouped by meaning, most asked first. Press **Answer it** and choose **Exact answer** (the helper gives your words) or **Guidance for Acorn** (you tell the helper how to handle questions like it, for example where to point people; he answers in his own words, never quotes it, and his rules on privacy, money and approvals always win), type it and **Save**: it goes into the Community guide, with each way it was asked, and the helper uses it straight away (change or take it down on the Community guide's Board questions and answers tab; owners never see guidance there, but his answers may give away what it says, so put nothing confidential in it). Guidance can't set a rule aside: when an answer would say that no approval is needed and the governing documents don't say so, he gives none. A question asked again after your guidance and still not answered comes back to the list: change the guidance, or take it down and then add an exact answer. Questions about someone's own account (when is my next payment, my balance) are answered from their records and never listed here. A question that sounds like a rule is left to the governing documents. **What people ask** lists each type of question, the ones it couldn't answer first. **Worth a look** lists topics that got "Not helpful" taps or that people sent on to the board. The page shows totals only, never who asked what; a group of one or two people shows as "fewer than 3". Counts are kept two years; the questions themselves still go after the board's keep period.

## Outside service costs

**Where:** System administration → **Outside service costs** (sysadmins), or Finance overview → **Outside service costs** (board). What Twilio, Amazon, Cloudflare, Stripe, the mailing services, Gemini and any price you type in cost this month and in the five months before. Each figure is marked Billed, Estimated or Typed in, with the time it was last read. A service the books already hold says so, so nobody enters it twice. The board can have Twilio's, Amazon's and Cloudflare's real monthly bills entered as invoices there, or a prepaid service's top-ups matched from the bank statement ([finance.md](finance.md)). If a bill can't be read, the top of the page says why and the one step that fixes it. Setting up Amazon and Cloudflare: [sysadmin-setup.md](sysadmin-setup.md) section 5.16.

## Error reports (0.82.0)

**Where:** Board Mode → Server → **Error reports** (sysadmins only).

When something goes wrong and you want the portal's maintainer to look at it, open Error reports and press **Download (JSON)** (or **Download as text** to paste into a message), then send the file. The page lists the last **7 days** of problems, grouped by type with how often each happened:

- **Server errors**: pages that failed, with the type of error, the page's name, the release and a short list of where in the code it happened (file, line and function).
- **Warnings, failed sends and failed jobs**: problems the portal's own code noted, such as an email the mail service refused or a background job that stopped with an error.
- **Failed server tasks**: backups, restores and other server tasks that failed, with the server's short summary.
- **Failed background jobs**: from the job list, by task.

The file holds no names, addresses, email addresses, phone numbers, IP addresses, messages, keys or anything a person typed: only what failed and where. Every download is recorded in the audit log (its format and how many types of problem). Entries older than 7 days are removed every night; System administration keeps its own 30-day count of server errors.

## Incidents (D108)

**Where:** **Incidents** (linked from System administration, the Sysadmin activity log and My items). Board members and sysadmins manage; the auditor reads.

1. **Declare** it: a short title, type, severity (1 critical to 4 low) and what was noticed. Operations words only: no names, addresses, account numbers or keys. The board and sysadmins are emailed.
2. Add timeline entries: lead and board contact, containment steps with times, severity changes, notices sent.
3. **Contain** with the portal's own tools: rotate a key on Keys and connections (revoke it at the provider first); rotate a server secret on System administration; switch a feature off; restore from a backup; Re-apply host security.
4. **Close** with the cause, the review, follow-ups and the breach assessment (whether personal information was involved; the board contact consults counsel under 73 P.S. § 2301 et seq.).

The full procedure, roles, severities and the Pennsylvania breach notification duties are in [docs/incident-response.md](../incident-response.md). Practice once a year on a test portal with fictional data.

## Backups and drills

| What | Where | How often |
|---|---|---|
| Nightly backup (database and files, encrypted, copied off-site) | System administration → Backups → Backup schedule | Daily at 02:30 community time by default |
| Clean-up of old backups | automatic after each backup | Keeps 7 daily, 4 weekly, 12 monthly by default (never fewer than 7 / 4 / 3) |
| A backup now | System administration → Backups → Back up now (fresh check, type BACKUP) | Before a planned change or a move |
| Restore drill (local) | System administration → Restore drill | Monthly is a good habit; production needs one every 90 days |
| Restore drill from the off-site copy | System administration | Quarterly |
| Neither, by hand | Automations, **Count the quarterly recovery test as the restore drill** (board) | On by itself once a recovery test has passed; each quarterly pass counts for 100 days |
| Off-site lock check | System administration → Check the off-site lock | After setting up the bucket, then yearly |
| Disaster recovery test | System administration → Backups → Disaster recovery test… | Automatic, quarterly |
| Recovery kit | System administration → Make a recovery kit | After set-up and every rotation |
| Emergency sheet | System administration → Backups and recovery → Emergency sheet | After each new recovery kit, whenever the portal says it is out of date, and a check every 6 months that things are still kept where it says |
| Full move to a new server | [docs/disaster-recovery.md](../disaster-recovery.md) | Yearly rehearsal on a test box |

**Restoring the live portal** (System administration → Backups → Restore from a backup…, D98): choose a backup point, type RESTORE, confirm with your passkey or app. A safety backup is taken first; everything entered after the chosen backup is no longer in the portal; logins and keys are the ones in the backup; the board is told before and after. Right after a restore, automatic payments, payment reminders, late fees and most other scheduled emails to owners wait until the portal has checked which online payments were made since the backup: with none missing they resume by themselves within about 15 minutes and the board is emailed; otherwise the board is emailed the payments to record again, and a sysadmin then presses **Resume automatic jobs** on the same page.

**Losing the server**: install on a new server as the emergency sheet says, sign in with the printed link, **Restore from a recovery kit** on System administration (only possible while the new server is still in initial setup mode; a set-up portal refuses it), then **Restore from a backup** with the newest off-site backup made before the server was lost, then test every service on Keys and connections. Targets: about 2 hours; data loss at most since the last off-site backup.

## Making this the production site, and held mail

**Where:** System administration → **Make this the production site** (sysadmin; the page shows what changes and what to fix first). A fresh passkey or authenticator check, then type PRODUCTION. It checks first for demo data and test keys, switches the site from the test system to production, and **keeps the pre-launch message hold on**: nothing reaches owners until a board member opens mail to the community. The board is emailed before and after, and if the portal does not come back healthy the earlier settings are put back. There is no way back from the portal.

**Held mail.** While the hold is on, only the board and the sysadmins get email, texts and push. When a board member opens mail to the community (Settings → **Pre-launch message hold**), the page lists what the hold kept back (grouped, with recipient, age and subject); the board member checks what to send after a fresh check and the rest is discarded. Sign-in codes and links are never kept, because they expire. If more mail arrived after the review, the opening is refused until it is reviewed again. When email is down at that moment, the chosen messages are kept and tried again for up to six days. Held messages are discarded automatically after 60 days, and the page shows the age of the oldest one. A sale recorded while the hold is on says on its last page that the previous owners' email is not sent yet; it goes out when mail opens, and if it is not sent then, My items asks the board to mail it.

## Updates

System administration → **Check now** → **Install now** or **Install tonight**, after reading the release notes and checking "I've read the release notes for these versions" (D141). Only release tags are installed (D90). Do any "Action needed" steps the notes list. The result is emailed.

**The server's own software** (D-UPDATES): System administration → **Updates and restarts** → **Server software** lists each piece (the portal, the tunnel connector, the malware scanner, the database, the file store, Docker, intrusion monitoring and Ubuntu's security updates) with its version and its last change. Nothing to do by hand: Ubuntu installs security updates every day; Docker and intrusion monitoring update once a week halfway through the restart window (Sunday unless a sysadmin chose another night; about a minute without the site) and go back to the earlier version by themselves if the portal does not come back healthy; the tunnel connector and the malware scanner arrive with releases and go back by themselves if a new version does not work. **Tunnel connector** shows the version running, the one in this release and Cloudflare's newest. The **Server updates** and **Tunnel software** health checks tell you when something had to go back, stopped updating, or (the tunnel) is getting close to the end of Cloudflare's one-year support.

**Scheduled jobs and restarts** (D-JOB-TIMES): System administration → **Scheduled jobs and restarts** shows every job the portal does by itself, its last and next run, and the restart window. It is a timeline by day, week or month, with how long each job takes and what overlaps. **Latest runs**, at the bottom, lists the newest 100 runs: when, how long, how it ended and its result. When the background worker stops and starts again, the event timeline says why. A sysadmin moves a job or the window there, or lets Autoschedule space all jobs out; no job falls in the window, and any restart lets running jobs finish first, for up to 20 minutes ([sysadmin-setup](sysadmin-setup.md#871-scheduled-jobs-and-the-restart-window-d-job-times)).

## Demo mode and demo data (test portals only)

Only where the server allows demo data (`SEED_DEMO_ALLOWED` and `DEPLOYMENT_STAGE=poc`); elsewhere these pages answer "not found" and the portal refuses to start if the gate is open in production.

**Demo data** (Site settings → **Demo data** for a sysadmin; Settings for the board, D53): reseed the portal with a fictional dataset after a backup; real logins are kept.

- **Oak Creek Farms (full demo)**: three years of history; every record in every state; test personas.
- **Fresh start (just handed over)**: 44 homes and owners and a first board, nothing else.
- **Blank (empty portal)**: nothing but the real logins; starts in initial setup mode, for trying the wizard and the register import.

Type RESEED, then **Reseed with this dataset**. With "After reseeding, make me a board member and the owner of a demo home" checked, your login gets a board seat and a share of a demo home.

**Demo mode** (D97): on a portal seeded with personas, a banner on every page reads "Demo — you are viewing as: ...". A board member or sysadmin chooses a persona and **View as**: the portal is exactly that persona's (menu, scope, recusals, own matters), with your own login underneath; **Back to me** returns. While viewing as a persona, every operations page, sign-in and security pages, Preview as owner, payment and bank-feed set-up and texts are refused ("Choose Back to me first"); a persona never changes a real login. Every switch is audited under your login. The tester's guide is [docs/demo-test-guide.md](../demo-test-guide.md).

## Records retention and legal holds

**Where:** Settings → **Records retention** (board, feature on). Each type of document is kept for its period (wizard: Renewals and records retention), then listed for disposal; a disposal is proposed by one board member and confirmed by another (at Medium, one board member and a 7-day notice). A board member from whom a record is withheld because it is about their own matter can only decline its disposal: another member proposes it and another confirms it. Two exceptions: when too few other board members may see the record for that, and a sole board member, who decides alone. A **legal hold** on a document or category stops every step, backup clean-up included. **Keep every record forever** switches disposal off.

## Contact retention

**Where:** Settings → **Contact retention** (board). Contact details of former owners and contacts are cleared after `retention.former_owner_contact_days` (730); a preview shows who is due. The cell number for texts of a former manager or board member who never had a home here is cleared every night too, 90 days after their last role ends, whatever the rule says.
