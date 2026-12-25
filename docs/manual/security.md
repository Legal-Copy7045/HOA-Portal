# Security: sign-in, recovery, two-person rules and the audit log

## Signing in

Every account, owners included, needs **strong authentication** (D5):

- a **passkey** (fingerprint, face or screen lock), or
- a **password** (or an emailed sign-in code, which only replaces the password) **followed by** an authenticator app code or a passkey.

**Codes by phone** (D164, feature `phone_signin`, off by default): anyone without a board seat, office, manager, ARC reviewer, auditor or sysadmin role (now or in the last 30 days) may instead get a one-time code by text or phone call as their second factor, a newly invited person with no home yet included (owner 2026-12-08, D164 addendum). The button is **Get a code by text or phone call** while setting up, or **Set up codes by phone** on Sign-in and security; the last step is **Confirm the code**. Board members, officers, ARC reviewers, the manager, the auditor and the sysadmin always use a passkey or an app; someone given such a role later holds none of its powers until they set up and use a passkey or app. On the production portal, while the pre-launch message hold is on and owner sign-ups are closed, the option reads "Codes by text or phone call: available once owner accounts open." and no code is sent until the board opens sign-ups or mail to the community. When the option is not offered, the person sees the reason (switched off, not connected, a board or staff role in the last 30 days, a code just sent, and so on), and the board sees it on the person's page and on Invitations. Before each code the portal asks the phone company about the number (Twilio Lookup): an internet phone number, a recent SIM card change or a number given to someone else is refused. The SIM card and given-to-someone-else checks are skipped while Twilio has not approved them for the association's Twilio account, and used by themselves once it does (owner 2026-12-22, D164 addendum); the line type check is never skipped. **Test** on Keys and connections → Sign-in codes by phone says which checks answer and which are off. On a test system, codes go to the test phone set on System administration → Testers (sysadmin only, shown as its last four digits), never to a real person; the live portal never uses it.

**No password needed** (D-OWNER-SETUP, owner 2026-12-19): new owners sign up without a password; they sign in with a passkey alone, or with **Email me a sign-in code** (the email has a link and the code) followed by an authenticator app code or, for owners with codes by phone, a text code. An owner who signs in only with text codes confirms sensitive changes with a fresh text code; board members and staff still need a passkey or app for their actions. Sign-up never asks an owner for a password (owner 2026-12-20: "drive to passwordless"); an owner who wants one sets or changes it on **My profile > Sign-in and security**, and it must be complex. Board, staff and the first sysadmin sign up without a password too (owner 2026-12-21); the portal asks them for a second passkey or app as a backup. The sign-in page asks for the email once (owner 2026-12-20): **Email me a sign-in code** sends a code to it; **Other sign-in options** folds away the password (with an eye at the end of the box to show or hide what you typed), **Forgot your password?** and **Can't sign in? Recover your account**. The code page says "If <address> has an account, we've emailed it a sign-in code": an address with no account gets no email at all (sign-in codes and password resets alike), and the page looks the same either way. The code box is focused and phones offer the emailed code to fill in. One printed letter and code per home: the owner picks which owner they are; each new account gets a "Your account was activated" email with **This wasn't me**, which locks an owner's login and tells the board (a board or staff login is not locked: the board is told to check it). To restore a locked owner, a board member checks with them, lifts the suspension and resets their sign-in on the person's page; the owner then sets up their own method with the one-time reset code.

A password alone never signs anyone in, and an emailed code never counts as a second factor. Passwords are at least 12 characters with capital and lower-case letters, a number and a symbol; common and breached passwords are refused (checked anonymously, D3). Repeated wrong passwords lock the login for a while (default 10 attempts, 15 minutes).

**Fewer sign-ins for owners** (owner 2026-12-21: "it's a HOA portal, not a nuclear facility"; D-SIGNIN-EASY). An owner stays signed in for **90 days from the last time they used the portal**, and after the emailed code and their app or text code they can check **Remember this device for 90 days**: next time on that browser the emailed code is enough. Each sign-in there with an emailed code starts the 90 days again. Only after an emailed code, never after a password; adding or removing a passkey, app or recovery codes, changing the phone number, or a reset of the sign-in forgets every remembered device. A passkey or app added right after signing in on a remembered device starts working after 24 hours (you are emailed about it). The board sets both numbers (Settings → Governing rules → Security: **Owners stay signed in for (days)** and **Owners' remembered devices last (days)**, 0 switches remembering off); a longer value is a loosening and follows the Approval rules. Board members and staff are signed out after 12 hours and always asked for their passkey or app. The emailed sign-in code lasts 15 minutes and allows 5 tries.

**Add a passkey on this device.** After signing in without a passkey (except on a remembered device), on a phone or computer that can make one (a fingerprint, face or screen lock), the top of the page asks once: **Sign in faster on this device next time?** with **Add a passkey: your fingerprint, face or screen lock** below it (on a phone, shorter: **Sign in faster next time? Add a passkey on this device.**). **Not now** is remembered on that browser. **Add a passkey** is also the first button in My profile → Sign-in and security. Board members and staff with only one passkey or app see **Add a backup way to sign in** until they have two. A login that already has a passkey reads instead **You have a passkey, but didn't use it this time. It may be on another device. Add one on this device** (owner 2026-12-22). The question never shows on Sign-in and security or its phone-code pages, which have their own Add a passkey.

**Nobody is offered a password.** Sign-up, the first sysadmin's included, is a passkey or an authenticator app plus recovery codes; the setup asks for a second method as a backup (email may not work yet on a new server). Passwords set earlier keep working until a sysadmin removes them (below). If the only sysadmin loses every method and two other board members can't do the assisted reset, whoever runs the server can make a one-time sign-in link there (the person and the board are emailed; see the server runbook).

### Sign-in insights (sysadmins)

**Where:** System administration → **Sign-in insights**. For the last 24 hours, 7 or 30 days: why sign-ins failed (wrong password, no account with that email, wrong or expired emailed code, wrong app, recovery or text code, a passkey refused or canceled on the device, lockouts), failed steps and sign-ins per day, the networks and countries they came from, and a plain verdict: **Likely friction** when the same people fail and then get in within an hour, **Likely attack** when one network tries three or more accounts, ten or more addresses with no account are tried, or a locked-out account never gets in. Counts only: no homeowner names, email addresses or whole IP addresses (networks only, while the audit log keeps them).

**Who still has a password.** Board and staff by name with their other ways in, homeowners as a count. **Remove password** (one person) or **Remove all passwords** asks you to confirm it's you first, removes a password only from people who can still sign in another way (a passkey, or an app or text code after the emailed code), lists anyone it kept, emails each person and is recorded in the audit log. It can never leave you without a way in.

**Invitations.** Accounts are invite-only, tied to a person the board recorded. The invitation is the association's welcome letter with an **Activate your Account** button (owners with their home and dues; household members and tenants a version with no dues; anyone without a home a short, friendly invitation from the board), and every invitation and reminder says how to check it is real: do not click, write to the contact it names or go to the portal's address yourself. Sign-up has three steps: **Continue** (no password; anyone may set one later on My profile), **Add a sign-in method** (passkey, app or text codes), **Save recovery codes** (not offered when the only method is text codes, D164). Invitations go only to the email on the person's record and are created only by the board (sysadmins may re-send or revoke), with one exception (D-OWNER-SETUP): an owner may invite another owner of their own home who has no login, by email, to the address on record, or to one they type when the record has none (the invitee confirms it, and the board is told). A new login may add an authenticator only in the browser session that accepted its invitation, within an hour; otherwise they need a new setup link: an owner who never finished gets one by email from **Your setup link expired** or **Can't sign in?** (up to 3 a day, D59); for a board member or staff the board sends it (Invitations → Who has signed up → the person → Send a new setup link). A **printed letter** stops working when the owner sells, and one that would reach a tenant is held until someone adds the owner's own mailing address or confirms the home. When a login is made at an email address one board member recorded in the last 30 days for an owner who had none, the whole board is told who recorded it.

**Encourage stronger sign-in** (owner 2026-12-07; feature `stronger_signin`, off by default, People and access step of the setup wizard; switched by one board member like any feature, `features.manage`, audited `feature.switched`, no fresh check because it never weakens anything). While it is on, a homeowner whose only second factor is a phone code (D164) sees a dismissible note on the dashboard after signing in, and a My items entry "Add a passkey or authenticator app"; both lead to Sign-in and security. **Not now (hide for 30 days)** hides the note for 30 days (`accounts.reminders`, key `stronger_signin`, audited `mfa.reminder_dismissed`), then it returns. My items keeps the entry while it applies. Nothing is blocked, and phone codes may stay as a backup. Both disappear as soon as a passkey or app is added. Board members and staff never see it, because they never use phone codes. No reminder email is sent.

### Sign-in and security page

**Where:** the account block at the bottom of the menu → **My profile** → **Sign-in and security**.

- **Passkeys**: add one per device (**Manage passkeys**, then **Add a passkey**; each passkey has its own **Edit** and **Remove** buttons, and the only one cannot be removed). Recommended. A passkey works only on the web address it was made on: if the portal moves to a new address, sign in once with your authenticator app or a recovery code and add a passkey again.
- **Authenticator app**: **Set up an authenticator app**. It cannot be turned off while it is your only second step.
- **Recovery codes**: **Make recovery codes**, shown only once; **Make new codes** replaces them. My items asks for new ones when two or fewer are left.
- **Change password**.
- Keep a backup: two passkeys, or a passkey and an app. My items keeps asking until you have two strong ones.

## When someone cannot sign in

Everyone starts from **Can't sign in?** on the sign-in page, under **Other sign-in options** (D62). It never says whether an account exists.

| Problem | What happens |
|---|---|
| Forgot the password | An emailed reset link (one hour), then the passkey, app or a recovery code, then a new password. It never signs you in. |
| Lost the phone, still has recovery codes or another device | Sign in with the password and a recovery code, or the passkey on another device; then add a new method. |
| Lost the phone and the codes (owners, contacts, tenants, former owners only) | **Self-service account recovery** (D58): an emailed link starts a request that waits `recovery.wait_hours` (48, never less); every address on file, the opted-in text number and the board are told at once; the person (by simply signing in) or any board member can cancel. After the wait, it is finished only in the browser that opened a fresh link: old authenticators removed, a new one added. Afterwards, for `recovery.lock_hours` (48), votes, proxies, contact and notice changes, autopay and account change requests are refused. |
| Setup link expired | An owner who never added a way to sign in gets a new link by email at the address they confirmed (3 a day, 6 in 30 days). For a board member or staff, or past that, the board gets a My items entry. Anyone who ever had a passkey, app or codes by phone uses "I lost my phone" instead. |
| No access to email | Only the board can help: update the email, then the assisted reset. |
| Locked out | The page states the wait. |

**Staff roles never use self-service recovery** (anyone who has, or had within 30 days, a board seat, an office, or the manager, sysadmin, auditor or ARC reviewer role). They use the assisted reset.

### Assisted reset (two board members, D58)

1. Board member A confirms the person's identity (in person, or by calling the number on file), then People → the person → **Start a sign-in reset**, choosing how identity was confirmed.
2. A different board member B: **Decisions waiting for you** → **Approve and show code**. All the person's authenticators are removed and they are signed out everywhere. B sees a one-time code once.
3. B gives the code in person or by phone (never email or text). It works once, within 24 hours, void after 5 wrong attempts.
4. The person signs in with their password, enters the code and adds a new passkey or app.

Nobody resets their own sign-in or one in their own household.

### Shortening a recovery wait (D104)

On a waiting recovery, one board member proposes **Shorten the wait** with a reason and an identity check (in person with photo ID, a video call, or a call they placed to the number on file); a different board member approves, both with a fresh passkey or authenticator check. The recovery can then be finished `recovery.shortened_wait_hours` (2) after approval, never at once. Every step is emailed to the person. The manager and sysadmins cannot do this.

## Fresh checks

Only destructive or security steps ask you to **Confirm it's you** again with a passkey (or, without one, an authenticator app): keys and connections, the server's secrets, the recovery kit, restoring a backup, disposing of records, lowering the security level, granting a role, seat or office, and resetting someone's sign-in. The check lasts one window for all of them: 5 minutes at High, 15 at Medium and Low (`security.confirm_window_minutes`, 1 to 30). Ordinary approvals, signing, publishing, voting and auto-pay need only your signed-in session. A password, an emailed code or a recovery code never counts.

## Two-person rules

- **Every action must be performable by at least two people with two-step sign-in.** My items and the wizard's People step warn when it is not ("Only you can act on ... — another board member is needed").
- **No self-grants.** Nobody grants themselves a role or approves their own nomination. Granting sysadmin: one board member nominates, a different one approves (People → the person → Nominate as sysadmin; approved on Decisions waiting for you; lapses after 7 days). Revoking needs one.
- **The security level** (D111) sets the approval amounts and who must agree: [sysadmin-setup.md](sysadmin-setup.md#42-the-security-level-d111). Each action's own rule (who approves, waits, fallbacks) is on Settings → Approval rules (D181); the rules that were "always two" keep that unless the board changes them, with a warning.
- **Initial setup mode** (D112) lets one board member complete two-person steps alone with a fresh check until setup is complete; each is recorded as "approved alone in setup mode".
- **A board of one** (D177, 0.84.0): while only one person holds a board seat, that board member completes every board step alone, including steps about their own home, each with a fresh passkey or app check; only their own expense claims wait for another board member. Every such step is recorded and listed on **Done alone by the sole board member** (Settings), and the next board member confirms they have read the list (**I have read the list**). A banner reminds the sole member. Ending a colleague's seat does not make you the sole member for 90 days. A sole board member can add themselves only to a home with no owner (or their own home from the register) and become a contact only on a home they own.

## Own matters (D65)

A matter is your own when you are its requester, applicant or subject; an owner, contact or tenant of its home today; owned the home when it arose; or are or were ever on the deed of the account it concerns. Every board member may read all owners' matters, their own included, but **nobody advances their own matter with board or staff powers**. The page drops the Board badge, explains why, and offers only the homeowner side (reply, withdraw, respond, pay). Refusals are audited (ids only). Covered: owner requests, ARC (with recusal), violations, records requests, resale certificates, bookings, account changes, collection cases, ledger entries, payment problems and refunds, autopay reviews, refunds, payments to board members (D66), vendor reviews.

## Who can do what (D113)

**Where:** Help → **Who can do what** (everyone, resident columns), or the **Role map** from Board and committees (board, manager, auditor, sysadmin). Drawn live from the permission map, with the own-matter, previous-step, second-person and fresh-check notes.

## The audit log

Every sign-in, second-factor change, role change, document view and download, ARC action, export, key change and sysadmin action is recorded as an append-only audit event: who, what, which object, when and from where. IP addresses are kept in a separate table and purged after `AUDIT_IP_RETENTION_DAYS` (365); failed sign-ins for unknown addresses store a keyed hash, never the address. Logs and the audit log carry no personal data beyond ids.

- **Sysadmin activity log** (Board Mode → Association → **Sysadmin activity log**; board and auditor): every action by a sysadmin, and the server task history.
- **Access history** (a document's page; board and auditor): who viewed or downloaded it.
- **History** links on a home, account, ARC request, notice, owner request, vendor, invoice and election page: the unified timeline of that subject (D110); owners see their own without audit or internal notes.

## Sysadmins

Sysadmins see operations pages only (Keys and connections, System administration, Incidents, Error reports, Invitations, Branding, Demo data), never owner data by virtue of the role (D9). Two switches are theirs alone: the site's default **Color scheme** (System administration → **Site color scheme**, D182) and, on System administration, **Make this the production site** (a fresh passkey or app check, then typing PRODUCTION; the pre-launch message hold stays on, and the board is emailed before and after). The mail the hold kept back is reviewed when opening mail to the community: a board member checks what to send after a fresh check, the rest is discarded, sign-in codes and links are never kept, and anything held is discarded automatically after 60 days. Their actions are audited and visible to the board. There is no Django admin in production. Break-glass maintenance done at the server's console must name who did it and why, and is audited like everything else.

## Access review

**Where:** Board Mode → Association → People → **Access review** (board only). People also shows each login's **sign-in methods** (passkey, authenticator app, text message or none yet), and the Access review card offers **Download sign-in methods (CSV)** with the date of each last sign-in; method types and counts only, never a phone number or key, each download audited (owner 2026-12-07; see [board.md](board.md#people-seats-and-roles)). Once a quarter (My items reminds after 90 days) a board member reviews who holds which role, seat, office and login and records the review (append-only). Contact details of people who have left are cleared after `retention.former_owner_contact_days` (Settings → Contact retention).

## Uploads and data

Uploads are type-checked by content, size-limited, malware-scanned, stored privately under random names and streamed only after an authorization check. The portal never stores card or bank account numbers or tax ids (vendor W-9s are encrypted). Secret ballots are stored so they cannot be linked to a home.
