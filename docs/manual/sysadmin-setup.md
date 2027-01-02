# Setting up the portal: the sysadmin's guide

This guide takes you from an empty server to a live portal, in order. Do the parts in the order they are written. Each part says where to go in the portal, what to type or choose, and why.

Menu paths are written like this: **Server → Keys and connections → Email through SMTP2Go**. A sysadmin who is also on the board finds **Server** after Community in the menu (just above My profile); a sysadmin who is not on the board sees it first. "Board Mode" and "Homeowner Mode" are explained in [README.md](README.md#homeowner-mode-and-board-mode).

All examples use the fictional demo community (homes such as "100 Makebelieve Creek Drive" or "12 Fictional Meadow Lane", addresses such as `portal@example.org`). Never paste a real key, password or token into a chat, an email, a ticket or this repository. Keys go only into the portal's **Keys and connections** page or, as a fallback, the guided server scripts.

**Contents**

1. [Before you start](#1-before-you-start)
2. [Install on the server](#2-install-on-the-server)
3. [First sign-in: password, passkey or authenticator app, recovery codes](#3-first-sign-in)
4. [Initial setup mode and the security level](#4-initial-setup-mode-and-the-security-level)
5. [Keys and connections, service by service](#5-keys-and-connections-service-by-service)
6. [Load the homes and owners, invite a second board member](#6-load-the-homes-and-owners-and-invite-a-second-board-member)
7. [The Setup guide, step by step](#7-the-setup-guide-step-by-step)
8. [System administration: backups, the recovery kit, the disaster recovery test, updates](#8-system-administration)
9. [System administration and the health checks](#9-system-administration-and-the-health-checks)
10. [Turning initial setup mode off](#10-turning-initial-setup-mode-off)
11. [Go-live checklist](#11-go-live-checklist)

**The path at a glance.** Each line links to the part that explains it.

1. Make the association's own accounts (Cloudflare, an email sender, and the optional services you will use) and a server ([1](#1-before-you-start)).
2. Get a Cloudflare tunnel token, then give the server its key and install on its console ([2](#2-install-on-the-server)). This is the only console step.
3. Open the one-time link it prints: password, passkey or authenticator app, recovery codes ([3](#3-first-sign-in)).
4. Read what initial setup mode allows and choose the security level ([4](#4-initial-setup-mode-and-the-security-level)).
5. On **Keys and connections**: email first and a test email, then Stripe test keys, the SimpleFIN bank feed, Gemini (key and AI model), off-site backups and their read-only key, the document seal certificate, and any other service you use ([5](#5-keys-and-connections-service-by-service)).
6. Import the homes and owners, invite a second board member and a second sysadmin ([6](#6-load-the-homes-and-owners-and-invite-a-second-board-member)).
7. Work through the **Setup guide**'s steps, Branding included ([7](#7-the-setup-guide-step-by-step)), then invite everyone (Association → Invitations).
8. On **System administration**: the backup schedule, **Back up now**, **Check the off-site lock**, a **Restore drill**, the **Disaster recovery test**, and download the **Recovery kit** ([8](#8-system-administration)).
9. Check **System administration** is green ([9](#9-system-administration-and-the-health-checks)).
10. Let initial setup mode end (every work step of the wizard completed) or end it early ([10](#10-turning-initial-setup-mode-off)).
11. Go through the go-live checklist; only then allow live payments (the live Stripe key can be saved earlier; it takes no payment until then) ([11](#11-go-live-checklist), [5.3](#53-stripe-online-payments-and-automatic-payments)).
12. From then on, install each new release from System administration ([8.8](#88-updates-and-release-notes-d25-d38-d141)).

---

## 1. Before you start

**Who does this.** The person who installs the portal becomes the **first board officer and the first sysadmin** in one login. That matters because the two halves of the set-up belong to different roles:

| Part | Role needed | Why |
|---|---|---|
| Keys and connections, System administration | **Sysadmin** | Operations only. A sysadmin sees no owner data because of the role (D9). |
| The Setup guide, Features, Homes and owners, People, invitations | **Board member** | Rules, people and money are board decisions. A sysadmin who is not on the board cannot open the wizard. |
| Approving a key change, a server secret, a second approval | **A different board member** | Two-person rules (D93, D111, D136). While initial setup mode is on, one board member may do it alone (D112). |

**Accounts the association should own** (never a volunteer's personal account; at least two board members can sign in to each, with two-step sign-in):

- **Cloudflare**: the domain's DNS, a tunnel for the portal, and (for a test portal) Zero Trust Access.
- **An email sender**: SMTP2Go or Amazon SES (recommended) or any mail provider with an SMTP login.
- Optional, when you use the feature: **Stripe** (online payments), **SimpleFIN Bridge** (bank feed), **Google AI Studio** (Gemini, for reading documents), **USPS Business Customer Gateway** (mail tracking), **Twilio** (texts), **Cloudflare R2** (off-site backups and, optionally, file storage), **Ubuntu Pro** (Livepatch).
- **A password manager** for the association (the runbook calls it the HOA password manager). The recovery kit and its passphrase go there.

**The server.** Ubuntu 22.04 or newer (24.04 LTS recommended), at least 2 CPUs, 4 GB of memory (the installer refuses less than 3.5 GB; the malware scanner alone needs about 1.5 GB) and at least 15 GB of free disk (40 GB recommended). No inbound ports: the portal is reached only through the Cloudflare tunnel, which connects outwards.

---

## 2. Install on the server

This is the only step that needs the server's console. Everything afterwards is done in the browser (D94, D136).

### 2.1 Get a Cloudflare tunnel token

1. Cloudflare dashboard → **Zero Trust → Networks → Tunnels** → your tunnel, or **Create a tunnel → Cloudflared**.
2. **Configure → Public Hostname**: the portal's address (for example `portal.example.org`), service `http://web:8000`.
3. Copy the install command Cloudflare shows. Only the token inside it (the long text starting `eyJ`) is needed.

### 2.2 Install the portal

On the server's console (for a Proxmox VM: the VM → Console → **xterm.js**, which supports paste), logged in as the admin user:

First give the server a key of its own for the portal's code. These lines make it and show its public half, also as a code to scan with a phone:

```bash
sudo ssh-keygen -q -t ed25519 -N '' -f /root/key
sudo apt-get update; sudo apt-get install -y git qrencode
sudo cat /root/key.pub | tee /dev/tty | qrencode -t UTF8
```

On GitHub, signed in with the login that owns the portal's code, open `suspicious-goose/HOA-Portal` → **Settings → Deploy keys → Add deploy key**. Title: the portal's address. Paste the key and leave **Allow write access** off, so the server can read that one repository and nothing else.

Then install:

```bash
sudo GIT_SSH_COMMAND="ssh -i /root/key" git clone \
  ssh://git@ssh.github.com:443/suspicious-goose/HOA-Portal.git /root/portal
sudo bash /root/portal/infra/poc/install.sh --code-key /root/key
```

The first line asks whether to go on connecting: answer yes only if it shows `+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU`, the fingerprint GitHub publishes. The clone in `/root/portal` is only the way in: the installer fetches the newest release into the portal's own folder with the same key, and every later update uses it. When the install has finished, `/root/portal` and `/root/key` can be removed. To read the script first: `sudo less /root/portal/infra/poc/install.sh`.

It asks for:

1. **The tunnel token** (typing is hidden).
2. **The portal's address**, optional. Given, the installer checks at the end that the site answers from outside.
3. **Your name and email** as the first board officer and sysadmin. Press Enter to do it later.

Then it runs by itself for 15 to 25 minutes:

- checks the server first (Ubuntu version, CPUs, memory, disk, internet access) and changes nothing if a check fails;
- fetches the newest release into `/opt/hoa-portal`;
- prepares the server (security updates, SSH by key only, firewall, Docker);
- makes `.env` with every server secret generated on the server (mode 600), including `CREDENTIALS_KEK`, which encrypts the keys you will enter on Keys and connections;
- hardens the host (automatic security updates, auditd, AIDE, Falco, and the outbound firewall for the containers, D101);
- builds and starts the portal, the update agent (which runs the server tasks) and the 10-minute health check timer;
- checks every container is healthy, the database is migrated, the tunnel container is on its own network only, the outbound firewall is on and the tunnel is connected;
- prints a **one-time sign-in link** for you on the screen (never in the log).

**Connected over SSH instead of the console?** The install closes inbound SSH, so it stops and asks you to choose: `--admin-cidr <your address>/32` keeps SSH from your address only (keys only), or `--close-ssh` closes it. Add either one at the end of the install line.

**What you see while it works.** Long steps print a plain line first, then "Still working: ... (2 min so far)" every 30 seconds, naming what is still pending (for example the database set-up or the virus scanner), and "Finished: ... (took ...)" at the end. Expect, on a first install: building the portal image 5-10 minutes; setting up the database 5-15 minutes; ClamAV downloading its virus signatures up to 10 minutes. Nothing is cut short: a slow first install just keeps showing these lines. If the lines keep coming, it is working; only a "Stopped:" line or an error message means a step failed.

**Running it again is safe.** Finished steps are skipped, `.env` and its secrets are kept, no data is touched. If a step failed, the message says what to do; fix it and run the same command again. `--repair` runs every step again; `--new-token` replaces only the tunnel token. The log, with no secrets, is `/var/log/hoa-portal-install.log`. `--help` lists every option (including `--token-file` for automation: the token never goes on a command line).

### 2.3 After the install

Copy the secrets from `.env` into the association's password manager only if your procedure requires it. The recommended way is the **recovery kit** (section 8.4), made in the browser at the end of the wizard: it holds the keys a new server needs, encrypted with your passphrase.

---

## 3. First sign-in

Open the one-time link the installer printed. The page **Activate your account** walks you through three steps:

1. **Continue**: no password is needed (owner 2026-12-21: passwordless for everyone, the first sysadmin too). Email may not work yet, so after the recovery codes add a **second** passkey or an authenticator app as a backup (the portal asks). If you ever lose every method, whoever has the server runs `manage.py breakglass_signin_link --email <you> --actor <you> --reason "..."` on it for a one-time sign-in link (section 8). It refuses while two other board members outside your household can sign in; add `--board-locked-out` when they can't sign in or be reached either.
2. **Add a second check**:
   - **Add a passkey** (recommended): your phone or computer asks for your fingerprint, face or screen lock. Optionally name it.
   - or **Set up an authenticator app** (Google Authenticator, Microsoft Authenticator, or your password manager): scan the code and type the 6-digit code.
3. **Last step: save your recovery codes.** Each code signs you in once in place of your phone or passkey. They are shown only now, in this browser: press **Download** or **Print**, store them safely, then press **I've saved them**.

Rules to know (security.md has the full list):

- Sign-in is never password-only, and an emailed code never counts as a second factor (D5).
- You may add an authenticator only in the browser session that opened your invitation, within an hour (`MFA_ENROLLMENT_WINDOW_SECONDS`, default 3600). If the window passes, you are signed out; the board can send a new setup link (D59).
- **My items** keeps asking for a backup sign-in method until you have two strong ones (for example a passkey and an authenticator app). Add the second now: **My profile → Sign-in and security**.
- Because you are on the board, you can never use self-service account recovery. If you lose every authenticator, another board member must do the assisted reset (D58; its approval rule says who: the starting value is one board member, never you). This is one reason to invite a second board member early (section 6).

After this you see the **Welcome** page and then your dashboard. Your menu shows a switch at the top: **Homeowner** and **Board** (D116). The set-up pages are on the Board side.

---

## 4. Initial setup mode and the security level

### 4.1 Initial setup mode (D112)

A fresh install starts in **initial setup mode**. A banner on every staff page says: "Initial setup mode: one person can approve everything; ends when setup is complete".

While it is on:

- **One board member with a fresh passkey or authenticator check can complete any step that normally needs a second person**: granting sysadmin, a board seat, a key change, a server secret, a second approval. Each is recorded as "approved alone in setup mode" (append-only, audited).
- A change that would normally wait for a notice period takes effect at once.
- **System administration that need a second board member** (the server's own secrets, the recovery kit, removing local file copies, detaching Ubuntu Pro) are also completed alone, but only by a board member whose passkey or authenticator check is fresh (the security level's window); the task is recorded as approved alone. Setup mode never lets a sysadmin who is not on the board complete them alone.
- **No real money can move**: **Allow live payments** cannot be switched on, so a live Stripe payments key (`rk_live_`) can be saved and tested on the production portal but takes no payment; the bank feed is accepted only from SimpleFIN's demo bridge (`beta-bridge.simplefin.org`) or, off the production portal, with a Stripe test key; one-time payments and automatic payment charges with a live key, any payment on the production portal, and disbursement checks in production are refused ("payments that move real money are refused until setup is complete").
- **Restore from a recovery kit** works only while setup mode is on: it is meant for a new server (section 8.4).
- Never waived: own-matter refusals (nobody advances their own home's matter), self-grants, the rule that the manager never decides, the owner recovery wait, restore from a backup, and the owners' vote on a special assessment.

It **ends by itself** when every work step of the Setup guide is **completed** (a skipped step does not count), for good, and the board is told. A board member can end it early. See section 10.

**Where to see it:** Server → System administration → the "Security level and setup mode" card → **Details**. The page is titled "Initial setup mode: on" (or "off") and keeps a history of every start and end.

### 4.2 The security level (D111)

**Where:** Settings → Setup guide → **Security level** step, or the Security level page linked from System administration. Board members change it; the manager, auditor and sysadmins can read it.

Three presets of the two-person rules: **High**, **Medium** (the default) and **Low**.

| Setting | High | Medium | Low |
|---|---|---|---|
| Invoices and contracts needing two approvals | $500 | $2,500 | $5,000 |
| Disbursements needing a second approval | $500 | $1,000 | $2,500 |
| Reimbursements needing a second approval | $500 | $1,000 | $2,500 |
| Capital projects and insurance settlements needing two approvals | $5,000 | $10,000 | $25,000 |
| Automatic payments reviewed by the board above | $500 | $1,000 | $2,500 |
| Activating a vendor (never anyone in the conflict disclosure) | two other board members (never the one who sent the link) | one board member, who may be the one who added it; the vendor's first bill then always needs a second person | as Medium |
| Disposing of W-9s and records past retention | two board members | one board member, after 7 days' notice any board member may cancel | as Medium |
| Month-end close: a money difference explained | a different board member agrees | the closer's own note | as Medium |
| Other service key changes (email, AI, e-sign seal, paper mail, texts, phone codes, off-site backup, file store, Livepatch, test box, the inbox after its first connection) | a second board member within 48 hours | take effect after 24 hours' notice to the board; any board member may refuse | as Medium |
| A fresh passkey or app check lasts | 5 minutes | 30 minutes | 30 minutes |

The money amounts are governing rules: the preset applies until the board records its own value (Approval rules or Community settings), which then shows "differs from the Medium preset".

**Approval rules (D181).** Every action that needs more than one person or a wait has its own rule on **Server → Approval rules** (the board's Settings → Approval rules is the same page): who approves (one board member, one who did not start it, or two), any wait or notice, the fallbacks (initial setup mode, the sole board member, the one who started it after a number of days) and the fresh check with its window. The level above is the preset each rule follows until a value is recorded. You may make a rule stricter at once. You may propose a looser one, but a board member must agree to it (then 24 hours' notice, 7 days at the High level, which any board member may cancel). Each rule starts at the owner's starting value (2026-12-08 and 2026-12-25, marked "starting value"; High keeps its own for the rules changed on 2026-12-25 and those about money, keys and server tasks); rules kept as before follow the level. Several that were "always two people" before now start at one board member (resetting someone's sign-in, a board-shortened recovery, bank and Stripe key changes, moving a pinned account with its 72-hour wait, server tasks, reopening a closed month) or one board member plus a notice (the reporting basis, removing a login, keeping fewer backups, lowering the level); the page marks each "Below the rule that applied before" with its risk. Granting sysadmin and a seat outside an election stay two people. Whenever one person completes a step alone, they confirm it's them first, it is recorded with their name and the board is emailed. The one rule nobody can change: nobody approves their own matter, payment or reset.

**Never changed by the level:** own matters, the manager never decides, the account recovery waits, restore from a backup, the Declaration's owners' vote.

**Changing it:** raising is one board member, at once. Lowering follows its approval rule: to start with one board member with a fresh check, then a 24-hour notice (7 days at High) any board member may cancel (in setup mode, at once).

**What to choose.** Medium suits a small, volunteer board. Choose High if the board is large enough that a second approver is always available within a day, or if the association handles large sums. The passkey or app check window applies to every step that asks for it (keys, server secrets, restoring a backup, granting a role, lowering the level); there is no shorter separate limit.

### 4.3 The pre-launch message hold (D173, D178)

**Records integrity after a schema change (0.88.0).** Every night the portal checks that kept records (money, votes, decisions, the activity log) were not changed. An update that changes the layout of one of those record tables makes that check report a mismatch, although no record was changed; the release notes say so with an "Action needed" line. System administration's Records integrity card then says the mismatch is that expected schema change and links to System administration → **Start a new records integrity run**. Open it (a fresh passkey or authenticator check), give the reason the release notes give (for example "schema change in 0.86.0"), and type RESTART. The Approval rules page says whether another board member approves it; the board and the sysadmins are emailed with your reason. The server then starts a new run: every record is sealed afresh as it is now and checked straight away (0.89.0), so the Records integrity card and the health check show the new run's result at once instead of the old mismatch, and the board and the sysadmins are emailed that a new run started. If that first check cannot run, the card says "A new records integrity run started <when>; the next check confirms it" until the nightly check does. A real mismatch in the new run still shows and is emailed. The same happens after a restore from a backup. Use it only for a mismatch the card or the release notes explain: any other mismatch is a possible tampering incident (see the incident procedure), and a new run nobody expected is a warning sign.

**Making the server the production site.** The one-time install sets a server up as the test system, so System administration says "Development site". When it is the one the community will use, a sysadmin goes to System administration → **Make this the production site** (with a fresh passkey or authenticator check). The page lists what changes and what must be fixed first: demo data must be gone (replace it with the Blank dataset on Settings → Demo data); Stripe test keys stop working; the Testers list is cleared afterwards. Type PRODUCTION to confirm. The message hold below is switched on first, the server changes its own settings and restarts the portal (about a minute), and if the portal does not come back it puts the earlier settings back. The board is emailed before and after. There is no way back from the portal. When it is done, the task's page leads to **Open mail to the community**.

A production portal also starts with the **pre-launch message hold** on, so you can load the real register and finish setup without any message reaching the community. A banner on every board, staff and sysadmin page says: "Pre-launch message hold is on: only the board and sysadmins receive messages. N messages held." Owners never see it.

While it is on:

- **Board members and sysadmins** get their own email, texts and phone notifications as usual: sign-in, invitations, recovery and board mail.
- **Everything else is held**: email, texts and phone notifications to anyone else, and sign-in codes by phone. An email to a board member and an owner goes to the board member only. Each held message is counted (by type and area, never who) and its delivery shows "Held (pre-launch)". Its content is kept, encrypted, until a board member opens mail and decides whether to send it (D178); sign-in codes and links are never kept, because they expire.
- **Live paper letters are refused** (PostGrid live, Click2Mail production, DocuPost). You can still save live keys and test them on Keys and connections, and test mode mails nothing.

**Where to see it:** Board Mode → Settings → **Pre-launch message hold** (the banner links there), the "Pre-launch message hold" box on System administration, and the Setup guide's Review step.

**Opening mail:** only a **board member** can switch it off, with **Open mail to the community** and a fresh passkey or authenticator check. The page shows what is waiting to be sent, grouped by type, with who it is for, when it was held and a warning when it is old or no longer fits (a later statement waits too, a notice was withdrawn). Choose **Send none**, **Send all** or **Send selected** (check the ones to send), then confirm. If more messages are held while you review, you are asked to review again before anything changes. Mail for people who aren't on the register (vendors, outside email addresses) can only be skipped. Each chosen message goes out only after its recipient is checked again (still an owner or contact, the address or number still theirs, their agreement to email notices or texts); the rest are not sent. Two things are not asked again, because the message never depended on them: a message written to someone who had already left (the notice of a sale to the previous owners, a former owner's statement) still goes to them, and an official notice that goes to its person whatever their delivery choice (an architectural decision to the applicant) is not skipped for the email choice. A previous owner's notice of a sale that is not sent (not chosen, skipped, or older than 60 days) appears on My items as "Mail the notice of the transfer to <home>'s previous owner". If the email service can't take a message just then, it is kept and tried again for up to six days, and the page says how many still wait. A held owner notice that can't go by email is queued on paper instead. Messages the hold keeps are discarded automatically after 60 days (so personal details in them are not kept for months), and the page shows how old the oldest waiting message is. The page then shows the sending and the board is emailed how many were sent, skipped and not sent. A sysadmin who is not on the board cannot, nor can the manager. A board member or a sysadmin can switch it back on. Each change is recorded in the audit log and every board member is emailed. Do it last, after the register's email addresses are checked (section 11). A letter that was held on its way to DocuPost is not sent by opening mail, because its price must be confirmed: open the mailing on Paper mail, get the price and send it.

---

## 5. Keys and connections, service by service

**Where:** Board Mode → Server → **Keys and connections** (System administration also has a Keys and connections button in its header). Sysadmins only (`system.manage_keys`).

**A good order** while initial setup mode is on (changes then take effect at once): email (5.2) and a test email; Stripe **test** keys (5.3); the SimpleFIN bank feed, demo bridge only in setup mode (5.4); off-site backups and their read-only key (5.5); Gemini, key and AI model (5.6), before the wizard's Governing documents step; the vendor document key (5.7) if you will onboard vendors; the document seal certificate (5.11); then anything else you use. On the production portal the **live** Stripe key can be saved now too: nothing can be charged with it until **Allow live payments** (5.14) is on, which comes last, after setup mode has ended.

### 5.1 How every service page works (D93)

1. Open the service. The **Now** card lists each field as Set (here or on the server), with the last four characters of a secret after you **Confirm it's you**, or Not set.
2. **Confirm it's you**: a passkey (or, without one, an authenticator app code) within the security level's window (5 minutes at High, 30 at Medium and Low). A password, an emailed code or a recovery code never counts.
3. **Enter new values.** Fill in only what changes; blank secrets keep the saved ones. If you change a server, port, user name or region, you must type the secret again (a saved secret is never sent to a new place).
4. **Test only** checks the values with the provider without saving (nothing is sent or charged). **Test and save** saves only when the test passes, unless you check "save anyway" (audited, the board told). Some services must pass (no save anyway).
5. Keys are encrypted with the server's `CREDENTIALS_KEK`, never shown again, and never written to logs, the audit log, emails, exports or the Setup guide.
6. Every save is audited by name only and the board is emailed ("Key X was changed by Y").
7. **Remove the values saved here** falls back to the server's `.env` value, if any.
8. Limits: 10 saves and 30 tests an hour per sysadmin.
9. A value saved here wins over the same setting in the server's `.env`; web and worker see a change within about 15 seconds, no restart needed.

**Who must approve** follows each key's rule on **Approval rules** (Server → Approval rules). The starting values (the owner's, 2026-12-08) are below; the board can make any of them stricter at once or propose a looser one:

| Service | Approval |
|---|---|
| Email (SMTP2Go, Amazon SES, SMTP), Gemini key, AI model, document seal certificate, Twilio, file store (R2), off-site backups, Ubuntu Pro | Takes effect after a 24-hour notice any board member may refuse (rule "Change other service keys": one board member). At once while no other board member has a second factor, or in setup mode. |
| Stripe | First keys and switching from test keys to live: one sysadmin, the board told. Changing keys already in use: rule "Change Stripe keys already in use", starting value one board member (the change takes effect with your fresh check; every board member is emailed at once). The Stripe account is pinned. |
| SimpleFIN and other bank connections | Rule "Change a bank connection's key", starting value one board member. The bank login is pinned. |
| Moving a pin (another Stripe account, another bank login) | Rule "Move the pinned payment account or bank login", starting value one board member, taking effect 72 hours after the request at the earliest. |
| Allow live payments | One sysadmin with a fresh check, the board told; production only, never in setup mode. |
| Vendor document key, push keys | Made in the portal; no approval. |
| Off-site backups: read-only key, USPS, bounce mailbox | No board approval (the read-only key's test must pass). |

Open and recent changes show on System administration and on the board's My items ("Keys and connections"). A board member who has not decided may **Refuse**; the requester may **Cancel this change** until it takes effect. The approver opens the change from **Decisions waiting for you** or the System administration card.

**What stays on the server and is never typed here:** the Django secret key, `CREDENTIALS_KEK`, `AUDIT_HASH_KEY`, the database passwords, the tunnel token, `DEPLOYMENT_STAGE`. These are changed from System administration (section 8.6).

### 5.2 Email: SMTP2Go or Amazon SES (recommended), or an SMTP server

Do this first: invitations, sign-in links and every notice go by email. Until another board member has a second factor, your email change takes effect at once.

**SMTP2Go (Email through SMTP2Go).** The portal sends through SMTP2Go's HTTP API and reads delivery and bounce reports back every five minutes (no webhook, no bounce mailbox needed).

1. In SMTP2Go: **Sending → Verified Senders → Sender Domains → Add** your domain. Add the DNS records it shows at your DNS host. Generic shape:

   | Purpose | Type | Name | Value |
   |---|---|---|---|
   | SPF | TXT | `` | `v=spf1 include:spf.smtp2go.com ~all` (merge into an existing SPF record; one per domain) |
   | DKIM | CNAME | `s<nnn>._domainkey` | `dkim.smtp2go.net` |
   | Return path | CNAME | `em<nnn>` | `return.smtp2go.net` |
   | DMARC | TXT | `_dmarc` | `v=DMARC1; p=none; rua=mailto:dmarc@example.org` |

   Wait for "Verified". Leave open and click tracking off.
2. **Sending → API Keys → Add API Key** with permissions **Emails**, **Activity** and **Statistics only**. The key starts with `api-`. Store it in the password manager.
3. In the portal: **Keys and connections → Email through SMTP2Go**: **SMTP2Go API key**, **Region** (Global, US, EU or Australia: the API host your account uses), **Sender** in the form `"Oak Creek Farms HOA <portal@example.org>"` (on the verified domain).
4. **Test** checks the key against SMTP2Go's statistics (no email is sent).
5. Check **Send the portal's email this way** (checked by default only when the method in use is not set up), then **Test and save**.

**Amazon SES (Email through Amazon SES), the alternative to SMTP2Go.** The portal sends through SES's API in one AWS region and reads delivery and bounce reports from an SQS queue every five minutes (pull only: no webhook, no bounce mailbox). Only `email.<region>.amazonaws.com` and `sqs.<region>.amazonaws.com` are contacted. SES takes more set-up than SMTP2Go and suits higher volumes; compare their current pricing on their own sites.

1. **Pick one region** (e.g. `us-east-1`) and do everything below in it.
2. **Verify the domain**: SES → **Identities → Create identity → Domain**, with **Easy DKIM** (RSA 2048) and a **custom MAIL FROM domain** (e.g. `mail.<your domain>`). Add the records exactly as SES shows them at your DNS host. Generic shape:

   | Purpose | Type | Name | Value |
   |---|---|---|---|
   | Easy DKIM (three records) | CNAME | `<token>._domainkey` | `<token>.dkim.amazonses.com` |
   | MAIL FROM, mail exchange | MX | `mail` (the MAIL FROM subdomain) | `10 feedback-smtp.<region>.amazonses.com` |
   | MAIL FROM, SPF | TXT | `mail` | `v=spf1 include:amazonses.com ~all` |
   | DMARC | TXT | `_dmarc` | `v=DMARC1; p=none; rua=mailto:dmarc@example.org` (keep an existing DMARC record; one per domain) |

   Wait for "Verified". Leave open and click tracking off. That includes **Virtual Deliverability Manager → Settings → Engagement tracking**, for the account and for the configuration set below: with it on, Amazon rewrites every link in the portal's email to an `awstrack.me` address. The portal also asks Amazon on every send to track nothing, which needs the `ses:ApplyTrackingConfigurationOverrides` line in the policy in step 4.
3. **Reports**: SNS → **Create topic** (Standard, e.g. `portal-email-events`); SQS → **Create queue** (Standard, e.g. `portal-email-reports`, retention 4 days) and **Subscribe to Amazon SNS topic** (that topic). SES → **Configuration sets → Create** (e.g. `portal-events`) → **Event destinations → Add**: event types **Deliveries, Hard bounces (Bounces), Complaints, Rejects** → destination **Amazon SNS**, that topic. Keep both access policies narrow: the SQS queue's access policy allows `sqs:SendMessage` only from that topic (principal `sns.amazonaws.com`, condition `aws:SourceArn` = the topic's ARN), and the topic's access policy allows `SNS:Publish` only to SES (principal `ses.amazonaws.com`, condition `aws:SourceAccount` = your account). Nothing else may write reports into the queue.
4. **IAM user** for the portal (no console access) with this policy only (fill in your region, account number and names) and one access key:

   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": ["ses:SendEmail", "ses:SendRawEmail"],
      "Resource": ["arn:aws:ses:<region>:<account>:identity/<your domain>",
                   "arn:aws:ses:<region>:<account>:configuration-set/portal-events"]},
     {"Effect": "Allow", "Action": ["ses:GetAccount", "ce:GetCostAndUsage"], "Resource": "*"},
     {"Effect": "Allow", "Action": "ses:ApplyTrackingConfigurationOverrides", "Resource": "*",
      "Condition": {"StringEquals": {"ses:OpenTrackingEnabled": "DISABLED", "ses:ClickTrackingEnabled": "DISABLED"}}},
     {"Effect": "Allow", "Action": ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"],
      "Resource": "arn:aws:sqs:<region>:<account>:portal-email-reports"}]}
   ```

   `ce:GetCostAndUsage` lets the portal read what Amazon charges for Outside service costs (section 5.16). It can only read, but Amazon has no narrower permission: it sees the whole Amazon account's costs, not only email. Leave it out and the page shows an estimate instead. Store the secret access key in the password manager.

   The third line lets the portal switch link and open tracking off, never on. A policy made before that line existed keeps working: email still goes out, and System administration → Email says the permission is missing until you add the line and press **Test** on Keys and connections (or a day has passed).
5. **Production access**: a new SES account is in the **sandbox** (it sends only to verified addresses, 200 a day). SES → **Account dashboard → Request production access** (transactional mail for a homeowners association, no marketing). System administration shows the sandbox state and SES's own daily quota until then and after.
6. In the portal: **Keys and connections → Email through Amazon SES**: **Region**, **Access key ID**, **Secret access key**, **Configuration set**, **Report queue URL** (`https://sqs.<region>.amazonaws.com/<account>/portal-email-reports`) and **Sender** in the form `"Oak Creek Farms HOA <portal@example.org>"` (on the verified domain). **Test** calls GetAccount and the queue's attributes (no email is sent, no report read). Check **Send the portal's email this way**, then **Test and save**. Changing the region, the key ID or the queue asks for the secret again.

Switching between SMTP2Go and Amazon SES is an email key change (the approval rules' email row). Reports for email already sent through the previous provider keep being read for 7 days after its last message, as long as its keys stay saved: remove them only after that week.

**Backup: SMTP2Go when Amazon SES fails.** With Amazon SES as the sending method, an SMTP2Go key saved on **Keys and connections → Email through SMTP2Go** (leave **Send the portal's email this way** unchecked) makes SMTP2Go the backup. There is nothing else to switch on. The sender's domain must stay verified in SMTP2Go.

- When Amazon SES refuses an email or cannot be reached, SMTP2Go sends it. Two refusals are not passed on: of the message itself (its content or size), and, for email other than sign-in email, a request to slow down. When SES may already have taken it (no clear answer), only sign-in email is sent again at once. Other email is left to the portal's own retry, where there is one, so a second copy is rare.
- SMTP2Go's free plan is 200 emails a day and 1,000 a month. Email other than sign-in codes and links uses at most 100 a day and 700 a month of it, so a large mailing cannot use up what sign-in needs. Email over that share is tried with SES only.
- The portal goes back to SES by itself. Meanwhile "Outgoing email" fails on System administration, sysadmins are emailed, and the Email card shows since when and why. The card also says when SMTP2Go's delivery reports can't be read: until they can, a bounce of an email it sent does not show.
- The SMTP2Go key is tested every hour with the other providers. **Send me a test email** always tests Amazon SES itself, never the backup.
- To stop using a backup, remove the SMTP2Go key. The sender address stays.

**Email limits.** System administration → Email shows how many emails went today and this month (each recipient counts, community time) against the daily and monthly limits. At 80% and again at 100% the board is emailed once for that day or month and the Email usage check on your dashboard and System administration fails while it lasts; nothing is ever stopped or delayed. A limit of 0 uses the provider's figure (SMTP2Go 200 a day and 1,000 a month; SES the quota it reports; none for an SMTP server). A sysadmin changes them on System administration (**Save limits**), a board member in Community setup → Server warnings.

**SMTP server (Email through an SMTP server)**: any mail provider with a login, including SMTP2Go's SMTP relay. **Server** (a public host name, e.g. `smtp.example.org`; no IP address or internal name), **Port** (587 with STARTTLS, 465 with TLS, or 2525; **never 25**, which the server's outbound firewall blocks), **User name**, **Password**, **Encryption** (STARTTLS (port 587) or TLS from the start (port 465)), **Sender**. The test connects, encrypts and signs in; nothing is sent.

**Choosing the method.** Only the chosen method sends (SMTP2Go also as Amazon SES's backup, above), so all three can be set up. Each page says "Sending email" or "Not used for sending". On the other service's page, **Use this for sending** (check "I am changing how the association's email is sent") tests the saved settings first and is saved like a key change. The keys of the method in use can be removed only once another method is chosen.

**Test email.** Server → System administration → **Send me a test email**, or Server → System administration → **Send a test email** (to your own address). Check the message headers show `spf=pass`, `dkim=pass`, `dmarc=pass`. The wizard's Server and email step records the result.

**Bounce mailbox (IMAP)**: only for plain SMTP (with SMTP2Go or Amazon SES, bounces come from their reports). A dedicated mailbox such as `bounces@example.org`: **IMAP server**, **Port** (993), **User name**, **Password or app password**, **Folder** (INBOX). The test signs in over TLS and reads nothing. Then a board member switches on **Bounced email** (Features).

### 5.3 Stripe (online payments and automatic payments)

Owners pay on Stripe's hosted Checkout page; the portal never sees a card or bank number and learns about payments only by asking Stripe (D32-payments). **No webhook is needed** (there is no anonymous endpoint): the portal asks Stripe every 15 minutes about recent checkouts and bank payments still processing, and daily about refunds, disputes, returns, payouts and the reconciliation.

**1. Test keys first (on a test portal, `DEPLOYMENT_STAGE=poc`).** The production portal refuses test keys and a test portal refuses live keys.

In a Stripe account in **Test mode**: **Developers → API keys → Create restricted key**, named "HOA portal", with ONLY these rights (everything else None):

| Resource | Right |
|---|---|
| Checkout Sessions | **Write** |
| PaymentIntents | Read (**Write** once Automatic payments or saved banks are used) |
| Charges | Read |
| Balance transactions (Balance) | Read |
| Payouts | Read |
| Disputes | Read |
| Refunds | **Read** (never Write) |
| Customers | **Write** (Automatic payments and saved banks) |
| SetupIntents | Read (Automatic payments only) |
| PaymentMethods | **Write** (Automatic payments and saved banks: reads a saved bank back, and detaches a method when a payer turns autopay off, removes a saved bank, or the home is sold) |
| Mandates | Read (saved banks: the bank debit authorization is checked before a bank is kept) |

Only a restricted key (`rk_test_...` or `rk_live_...`) is accepted; a full secret key (`sk_...`) is refused everywhere (D87). With these rights a stolen key can only create checkouts that pay the association, never send money out or refund. The Account and Balance read rights are what the portal's test uses.

**2. Enter it.** Keys and connections → **Online payments (Stripe)** → **Stripe restricted key** → **Test and save**. The test reads the account and the balance (nothing is charged) and says "Stripe accepted the key (test mode); account ending ...". The account id is **pinned**: a key for another Stripe account is refused later, and moving the pin needs a board member's approval and 72 hours (two board members at the High security level). The first keys are one sysadmin's; the board is told.

**3. Payment methods in the Stripe Dashboard.** The portal asks for exactly these on each Checkout Session:

- **Cards** (`card`), in two sessions: a credit card session that blocks debit and prepaid funding, and a debit session that blocks credit. Make sure Cards are enabled.
- **ACH Direct Debit / US bank account** (`us_bank_account`) with automatic verification: instant through Stripe Financial Connections where the bank supports it, micro-deposits otherwise. Enable it.
- **Link** is hidden on every session by the portal.
- **Apple Pay and Google Pay** cannot be switched off per session on hosted Checkout, only for the whole account (Stripe → Settings → Payment methods). A wallet payment is a card payment and carries the card's funding type, so the surcharge rules still apply. If the board wants no wallets, switch them off there.

**4. Receipts and Stripe's emails.** The portal emails its own receipt to the payer, numbered like "OP-00012", and offers it as a PDF on that payment's line of the statement on My account. A refund recorded on an account gets its own receipt on its line ("RF-00003"), with the status Stripe reports (pending, completed, or did not go through); a refund that fails after it was recorded becomes a "Refund did not go through" item for the board. Leave Stripe's own emails to customers for **successful payments** off in the Stripe Dashboard's customer email settings, so payers do not get two receipts. The portal does **not** send the bank debit authorization (mandate) or debit notice emails for bank payments: those come from Stripe, so leave them on. The portal does email the payer itself when a bank payment fails or is returned.

**5. Switch it on.** A board member: Features → **Online payments** (and **Automatic payments**, which needs Online payments). The credit card surcharge and autopay review amount are on the wizard's Online payments step. Finance → Online payments shows "TEST MODE" and owners' pay pages carry a TEST MODE banner. Try it as a demo owner (My account → **Make a payment** → **Make a one-time payment**): credit card `4242 4242 4242 4242`, debit card `4000 0566 5566 5556`, bank account through Stripe's Test Institution.

**6. Securing the association's Stripe account.** Passkey or hardware-key sign-in for every Stripe user; at most two Administrators (the treasurer and one other board member), everyone else View only, no management-company admin; Stripe email alerts for payout bank changes and new team members; daily payouts; Radar's default rules on.

**7. Going live** (on the production portal; step 5 can be done at any time, step 4 only after initial setup mode has ended):

1. The association's own Stripe account, in its legal name with its EIN, the operating bank account for payouts, secured as above.
2. **Surcharge notice:** tell the card networks (Visa, Mastercard, through Stripe's surcharging guide) **at least 30 days before** surcharging, and check state rules. Counsel approves the disclosure wording, for example: "A 3% surcharge applies to credit card payments; no surcharge on debit cards or bank payments. The surcharge is not greater than our cost of accepting credit cards." The board records the surcharge rule with its citation.
3. A restore drill and one real end-to-end payment of each type in test mode on a test portal with the production settings.
4. Keys and connections → **Allow live payments** → Live payments: **Allowed** → **Test and save** (one sysadmin with a fresh check; the board is told; refused in setup mode and outside production). If the server's `.env` sets `PAYMENTS_LIVE_ALLOWED=false`, live payments stay off whatever is chosen here, and this page says so. If Allowed was saved before, removing that line starts live payments at once with no email to the board, so save **Not allowed** here first and switch it on again afterwards. Set to true there, it allows nothing by itself: this step is always needed, and **Not allowed** here always stops live payments.
5. Make a **live** restricted key with the same rights (in Stripe, outside Test mode) and save it on Online payments (Stripe). It can be saved before step 4, in initial setup mode too: the test reads the account and balance, the account is pinned, the board is told ("Live key saved, not in use yet"), and **no payment can be taken with it until Allow live payments is on**. Saved after step 4, it is in use at once and the board is told ("Live payments switched on"). Switching from test to live is one sysadmin's.
6. Later changes of the keys in use need one other board member to confirm in person on the change's page (check "I confirmed this change in person with the sysadmin who made it" plus a fresh check).

Costs (confirm on Stripe's pricing page): cards about 2.9% + 30 cents; ACH 0.8% capped at $5; card disputes $15; an ACH payment that fails $4, one taken back after it cleared $15. The association pays all of them except the credit card surcharge.

### 5.4 Add a bank connection (D123, D148)

Read-only: nothing is paid or moved. The portal keeps an account's name and last four digits only. Several bank connections can be set up at once, for example two SimpleFIN Bridge logins (two banks) and a Stripe financial account. Each is a named **connection** with its own key, and each follows the same rules: a board member approves every change of its key (at High, a board member other than the one who asked), its bank login or Stripe account is **pinned**, and moving the pin takes 72 hours and a board member's approval (two at High). The board can change both on Approval rules.

1. Keys and connections → **Bank connections** → **Add a bank connection**: a name ("Operating bank", "Stripe reserve") and its type (SimpleFIN Bridge or Stripe financial account). The board is told. You land on the connection's key page.
2. Enter its key (below for each type), **Test**, then **Test and save**.
3. It takes effect as its approval rule says (starting value: one board member; at High, another board member approves it).
4. A board member: Features → **Bank feed**; then Finance overview → Bank feed → **Bank connections** (asks for your sign-in again) → for each connection, Read the account list → link each account to an association bank account (each association account has one source: one connection's account, or statement files only). Put a new account in the books with its fund on Bank accounts and funds. See [finance.md](finance.md#bank-feeds-and-statement-imports).

Each connection's card on Keys and connections shows its key (set or not, never the value), the pin, the last test, how many bank accounts it feeds and its health. **Rename or remove**: a connection can be removed only once its key is removed (a board member approves that) and no association account is fed by it; its lines and matches are kept.

An install that had the single SimpleFIN feed keeps it: it is the connection named **SimpleFIN**, with the key already saved. Nothing is typed again.

#### SimpleFIN Bridge

1. Sign up at SimpleFIN Bridge with the association's shared email; connect one bank login there; create a **Setup Token** (My account → New connection → Setup Token). A second bank is a second login and a second connection.
2. On the connection's key page paste the **Setup Token**. **Test** only reads the token (it works once, so the test never uses it). **Test and save** claims it on the server and keeps only the Access URL it returns, sealed. A claimed token whose accounts cannot be listed is not saved.
3. The pin is the bank login (the bridge host and a fingerprint of the accounts). Reconnecting the same login is a normal change; another login is a pin move.
4. In setup mode only SimpleFIN's demo bridge (`beta-bridge.simplefin.org`) is accepted.

The portal makes at most 4 requests a day per SimpleFIN connection (the page says how many are left). Statement files (CSV, Excel, OFX, QFX, PDF) work without any connection.

#### Stripe financial account

Reads a Stripe financial account (Stripe's money management, a storage account holding the association's money) like a bank account: its balance, its posted transactions and whether Stripe reports it eligible for deposit insurance (shown as a note). It may be in the same Stripe account as online payments, but it uses **its own key**, so the payments key is never widened. The portal never moves money with it: it only reads.

1. In the Stripe Dashboard: Developers → API keys → **Create restricted key**, named "HOA portal, bank feed (read only)". Grant **Read** and nothing else on:
   - **Financial accounts** (money management; v2 Financial Accounts),
   - **Financial addresses** (the account's bank details; the portal keeps only the bank's name and the last four digits),
   - **Transactions** (money management; v2 Transactions),
   - **Account** (to read which Stripe account the key belongs to: the pin).
   Leave every other right at **None**, above all outbound payments, outbound transfers, payouts, transfers and payment methods: never **Write** anywhere. Stripe's restricted-key guide says only that a `GET` needs **Read** on its resource; it does not list the money management labels, so if one is named differently, grant read on the financial accounts, their addresses and their transactions only. If a read is missing, the key's **View request logs** in the Dashboard (and the portal's test) shows which: Stripe answers that call with a permission error naming the right to add.
2. On the connection's key page paste the key: `rk_test_...` on the test server (also in setup mode), `rk_live_...` only in production and never in setup mode. A full secret key (`sk_...`) is refused.
3. **Test** reads the account id (the pin) and lists the financial accounts with their balances; nothing is moved, created or changed.
4. It takes effect as its approval rule says (starting value: one board member). A key for another Stripe account is refused; moving the pin follows its own rule (starting value: one board member and 72 hours).

Only open US-dollar financial accounts are listed. Pending transactions are stored once Stripe posts them.

### 5.5 Off-site backups (bucket with object lock) and the read-only key (D31, D136, D137)

The nightly encrypted backups are copied to a bucket that refuses deletes for the lock period, so a compromised portal cannot remove them. **Never use the bucket that holds the portal's files.**

**In Cloudflare R2:**

1. **Create bucket**, e.g. `oak-creek-backups`, location Automatic, storage class **Standard** (Infrequent Access charges for every read). Public access off.
2. **Bucket → Settings → Bucket lock rules → Add rule**: prefix `backups/`, retention **90 days**.
3. **Bucket → Settings → Object lifecycle rules**: delete objects under `backups/` after **365 days**.
4. **Manage R2 API tokens → Create API token**: permission **Object Read & Write**, applied to **this bucket only**. Note the Access Key ID, Secret Access Key and the Account ID.
5. **A second token** for the read-only key: permission **Object Read only**, this bucket only.

**In the portal:**

1. Keys and connections → **Off-site backups (bucket with object lock)**: **Endpoint** `https://<account id>.r2.cloudflarestorage.com` (https only, no path), **Bucket**, **Region** (`auto` for R2), **Access key ID**, **Secret access key**. The test lists the bucket and writes, reads and deletes a probe outside `backups/`, and reports the lock. **Turn on object lock** sets a 90-day compliance lock where the provider's API allows it; R2 uses the bucket lock rule from step 2 instead. Then System administration → **Check the off-site lock** proves the lock (section 8.1).
2. Keys and connections → **Off-site backups: read-only key**: **Read-only access key ID** and **Read-only secret access key** (not the key above). The test must prove it can list and read and is refused a write and a delete; **a key that can write is refused, with no save anyway**. The recovery kit carries this key, never the write key.

Keep both keys in the password manager too. Changing either marks the recovery kit out of date. Approval: the off-site bucket follows the email rule (24-hour notice at Medium); the read-only key needs no approval. Entering these keys here is the normal way; the guided server script for off-site backups remains only as a fallback for whoever manages the server.

### 5.6 Gemini: the key and the AI model

**Reading documents (Gemini)** reads the governing documents for the Setup guide, scanned neighbor acknowledgment forms and PDF bank statements; it also drafts the Annual Board Letter. A person confirms everything it reads (D103).

1. In Google AI Studio, create an API key for a Google Cloud project the association owns. Use terms that **do not use submitted data for training** (a paid tier or an agreement that says so) before sending real signed documents; until then leave the key empty and read forms by hand. The portal calls only the Gemini API (`generativelanguage.googleapis.com`, the "Generative Language API" in Google Cloud), so you can restrict the key to that one API in the Google Cloud console's credentials page. Once billing is on, a board member opens Finance → **Outside service costs** and presses **This key is on a paid Google plan**. Until then vendors' bills are not sent to Google and are entered by hand; bank statements, insurance pages, scanned documents and signed forms stop 14 days after the update that began asking, if the portal and its key were already in use then (My items and each page say until when); on a new portal, or once a key is saved or removed on Keys and connections, they wait at once. **It's on a free plan** stops them too. A new key asks again.
2. Keys and connections → **Reading documents (Gemini)** → **Gemini API key**. The test asks Gemini to look up the model; nothing is sent.
3. **AI model (Gemini)**: which model is used. Not a secret: **Change the model** keeps the saved key. Type a model id such as `gemini-flash-lite-latest` (letters, digits, dots, dashes and underscores, at most 64). **Test and save** must pass: a model Gemini does not know is refused ("Gemini has no model called ..."). **Use the default** removes the saved id (the server's `GEMINI_MODEL`, else the built-in default). The board is emailed with the old and new model. Same approval rule as the key.

### 5.7 Vendor document key

Encrypts vendors' W-9s and insurance certificates (D79). **Make the key**: made in the portal from the server's random source, nothing typed or shown. **Rotate the key** keeps the old key as a fallback and re-encrypts stored documents in the background. Never removed while vendor documents are held. Needed before switching on **Vendor onboarding**.

### 5.8 USPS tracking

The association's USPS **Business Customer Gateway** (BCG) login with **Informed Visibility Mail Tracking & Reporting (IV-MTR)** access, used only to read scans of barcoded paper mail (D60).

1. In BCG, the Business Service Administrator gives a **dedicated user** for the portal access to IV-MTR. Ask USPS (InformedVisibility@usps.gov) for a **CAT** test account first.
2. Keys and connections → **USPS tracking**: **Environment** (USPS test environment (CAT), or Production), **BCG user name**, **BCG password**. The test signs in only; no mail piece is looked up.
3. Prove it in CAT, then save again with Production.
4. A board member: Features → **USPS tracking**; Settings → Paper mail settings: the Mailer ID and "Print the tracking barcode".

### 5.9 Text messages (Twilio)

Urgent alerts, dues reminders and payment messages as texts to people who confirmed their number with a texted code and turned that type on (adding a phone never opts in). Urgent alerts are for anyone with a home here, the board and the manager; the other two only for owners and household members.

1. The association's Twilio account and a sending number that US carriers accept: an ordinary US number needs Twilio's **A2P 10DLC** registration, a toll-free number needs Twilio's toll-free verification. The portal does not check this; Twilio's console guides you through it. When it asks for the privacy policy and the terms, give your portal's address followed by `/texting/`: that page opens without signing in, before texts are switched on. Set the **Sign-in help contact** (Community settings) first, so the page says who to ask.
2. Keys and connections → **Text messages (Twilio)**: **Account SID** (AC + 32 hex), **Auth token**, **Sending number** (+1... form), and optionally **Send the test text to** your own mobile (used for the test only, never saved). With Twilio's test credentials nothing is delivered.
3. A board member: Features → **Urgent text messages**. The board sends urgent texts from the announcement form (Urgent texts).
4. Once the feature is on, the **Text messages** card shows on My profile, and says if a step is missing: a sysadmin gets a link to the Twilio details, a board member reads who can set them, and a sysadmin with no home here, no board seat and no manager role reads that this login has no choices.
5. My profile then shows the sending number with **Add to contacts**: a contact card with the association's name, logo, the number, the portal's address and the board's email (the first email address in the Sign-in help contact, else in the letters' contact line).

6. Optional, a board member: Features → **Text the helper** (D-SMS-HELPER; also needs the Help assistant). The portal reads incoming texts from Twilio every minute, so there is no address to enter in Twilio. When it is first on, the portal takes Twilio's sample auto-reply off the number; if people still get "Thanks for the message. Configure your number's SMS URL", clear **A message comes in** on the number's page in Twilio's console. Twilio answers STOP, START and HELP itself. If a text gets no answer, **Keys and connections → Text messages (Twilio)** and **Urgent texts** have a **Text the helper** card: what is missing, when the portal last looked, and what became of the last ten texts and why (never who wrote or what).

### 5.10 Push notification keys (VAPID)

**Generate push keys** makes the key pair in the portal; the private key is encrypted and never shown. **Rotate the push keys** signs every device off push (each person turns it on again). Then a board member: Features → **Push notifications**.

### 5.11 Document seal certificate (D121)

Seals every signed PDF so PDF readers show it has not changed. Without it, signed documents still complete with their footers, fingerprints and Signing Details sheet, but are not sealed.

- **Make a self-signed certificate**: made from the server's random source; a test seals a sample first. To have Adobe Reader show it as trusted, add the certificate to its trusted certificates once, comparing the SHA-256 fingerprint shown.
- or **Upload a CA-issued certificate**: a PKCS#12 file (.p12 or .pfx) with the certificate, private key and issuer certificates, and its **File password** (used once, not kept).

Approval as for email (24-hour notice at Medium, a second board member at High).

### 5.12 File store (Cloudflare R2)

Optional: move uploaded files from the server's own store to a private R2 bucket. **Cloudflare account ID** (32 hex), **Bucket** (e.g. `hoa-portal-files`; must differ from the backup bucket), **Access key ID**, **Secret access key** (an R2 token with Object Read & Write on this bucket only). Saving changes nothing yet; the move is a server task (section 8.5).

### 5.13 Ubuntu Pro / Livepatch

Your Ubuntu Pro token (free for personal use, from ubuntu.com/pro/dashboard). After saving, **Turn on Livepatch on the server**: the server attaches Ubuntu Pro and Livepatch applies kernel security fixes without a restart. **Detach Ubuntu Pro** needs a board member's approval (rule "Server tasks on secrets"). Re-apply host security also uses the saved token.

### 5.14 Allow live payments

See section 5.3 step 7. "Not allowed" until the production portal is out of setup mode and the board has decided to go live. Switching it on is one sysadmin's with a fresh check, and the board is told; no second board member approves it. While it is off, a saved live key is kept but never used: one-time payments, automatic payments and statement pay codes are all unavailable, and Finance → Online payments says why. Before switching it off again, note that a Stripe payment page an owner opened earlier stays payable for up to 24 hours, and the portal records nothing from Stripe while it is off.

### 5.15 Outside heartbeat (Checkly)

An outside service that expects a ping from the portal every few minutes and emails you when the pings stop, so you hear about a stopped server even when it can't send email itself. In Checkly, create a Heartbeat monitor with a period of 5 minutes and a grace of 10 minutes, copy its ping URL (it starts with `https://`), paste it here and press **Test and save**. Only the background worker reads this URL, so it runs the test: it sends one ping (Checkly shows it at once); reload the page after a minute and press Save again with the same URL, as the page says. The background worker then pings every 5 minutes. **Last ping** on this page says Working, Waiting (saved, no ping yet), Late (no ping for over 15 minutes: the worker may be stopped) or Failing (the last ping was refused or timed out). The URL is masked once saved and only the worker reads it. Any service with a plain heartbeat URL works the same way.

### 5.16 Outside service costs (Amazon's permission and Cloudflare's billing token)

**Where:** System administration → **Outside service costs** (board members: Finance overview). It shows what each outside service costs this month and by month, and says where each figure comes from: **Billed** (the service's own figure), **Estimated** (the portal's count at the public price) or **Typed in**. Only the board can have a real monthly bill entered as an invoice there.

- **Twilio**: nothing to set up. The saved Account SID and auth token read the bill.
- **Amazon**: add `ce:GetCostAndUsage` to the portal's IAM user (section 5.2, step 4). If the page says Cost Explorer isn't switched on, open **Cost Explorer** once in the AWS billing console; figures appear about a day later. Amazon charges $0.01 each time its bill is read, so the portal reads once a week: about 5 cents a month.
- **Cloudflare** (optional, free): in the Cloudflare dashboard create an **account API token** with one permission, **Account → Billing → Read**, and nothing else. On **Keys and connections → Cloudflare costs (billing token)** paste the account ID and the token and press **Test and save**. Only the background worker can read the token, so it runs the test. Don't reuse the token of the tunnel, the file store or anything else. The figure covers use above the free allowance, by Cloudflare's billing dates; type in the price of a fixed plan.
- **Stripe**, **PostGrid** and **Gemini**: nothing to set up. PostGrid has no way to report its bill, so the page shows the estimate until the month's bill is entered on PostGrid's monthly bill.
- **Anything else** (domain name, server, bank feed, a paid monitoring plan): add its price under **Prices you type in**. A yearly price is spread over 12 months.

The bills are read every Monday morning; **Read the bills now** reads them at once (Amazon's at most once a day).

### 5.17 Provider's control portal (optional)

If the company that provides this portal runs a control portal, yours can tell it once a day which version runs here, how many homes the community has and how many letters, helper answers and online payments the month had. No names, addresses, balances or messages are sent, and the control portal can't change anything here. Tell the board before you connect the live portal.

1. In the control portal, open the community and press **Make a key**. Copy the key; it is shown once.
2. On **Keys and connections → Provider's control portal** enter the control portal's address (it starts with `https://` and has nothing after the name) and the key, and press **Test and save**. The test is one real check-in: it sends this month's counts to the address you typed. With the key typed, the answer shows at once; when you test the saved key later, reload the page after a moment to see it.

From the next morning on, **Last check-in** on that page shows when it last went out. To stop it, remove the saved entries. If the control portal is down, the portal works as usual and tries again the next day.

---

## 6. Load the homes and owners and invite a second board member

The pre-launch message hold (section 4.3) keeps every message from the owners you import until a board member opens mail, so the import is safe before the portal is finished. Do this before the wizard's People step, and invite a second board member as early as you can: until another board member has a second factor, several protections (approvals of email and Gemini key changes, two-person coverage) cannot work, and My items shows a warning.

### 6.1 Import homes and owners (D54)

**Where:** Board Mode → Association → **Homes and owners** → **Import homes and owners** (also linked from the Setup guide's **Homes and owners** step (second step), which is done once homes are loaded and at least one has a current owner (homes without an owner or an address yet are normal and only shown as information), and from the People and sign-in step). Board only.

1. Download the Excel or CSV template.
2. Fill one row per owner; delete the two EXAMPLE rows. **Joint owners** (a husband and wife, for example) are one row each with the same lot and address; small differences in the address ("Lane" or "Ln", capitals, a period) are fine and the first row's spelling is kept; if they share one email it stays with the one who already has it in the portal, else it goes to the first of them listed, and the others can add their own later (the check page says so); an email is matched to a person only when the name agrees too (a middle name may be missing, but two different ones, or Jr. and Sr., are two people), so owners of two homes with different names and one email, or an email that already belongs to someone with another name in the portal, are added as their own person without the email, and the check page lists each one to look at; the same owner typed twice is skipped, and the check names a phone or address only the skipped row had. An owner of two homes with no email in the file is recorded as two people: the check says so, and you merge the two records afterwards. A **home with no owner yet** is one row with only the lot and address (or only the lot while it is still being built: it shows as "Lot 41 (no address yet)" until a later upload adds the address); it is charged nothing and not counted for quorum until it has an owner. Put **yourself** in it as a homeowner too, with the email you signed up with and your name as the portal shows it, so your ownership attaches to your login. Other board members already in the portal go in with that email and their name as on their record (first and last name), or they are added a second time without the email. Board members are homeowners first; the board seat is added on top (D20).
3. Upload it (CSV UTF-8 or .xlsx, up to 2 MB; it is type-checked and scanned for malware).
4. Read the check: new homes, new and matched people, rows with problems, homes left alone. Then press **Import**. Someone already in the portal (a board member, say) gets the file's phone and mailing address if they have none on record; you confirm it's you first. A person has one mailing address, so a different one on their second home is listed on the check, not used.
5. Nobody records their own ownership (no self-grants): the home that lists you is added, but its owners are left for another board member, and the check shows it under "Homes left alone" ("list you: another board member imports those owners"). That member uploads the same file again later, which is safe: homes that already have owners are left alone. While you are the only board member, you import your own home like any other: the check shows it as "Your home: you confirm it's you when you import", and Import asks for your passkey or authenticator app first.
6. **Emails missing?** If you loaded the register without most emails, add them to your copy of the spreadsheet and upload it again. For a home that already has its owners, the check fills in an email only for an owner whose name matches the file (case and spacing do not matter), who has no email on record and has not signed up, when nobody else in the portal has that email and the file gives it to nobody else. Nothing else on those homes changes. The check's headline says "N emails to add" and "N conflicts to look at"; each conflict names only the lot and changes nothing:
   - the owners in the file differ from the current owners on record (if the home was sold, record the sale as a transfer on the home's page);
   - an email is already on record (the recorded one is kept; change it on the person's page);
   - the owner has signed up (their email is theirs to change);
   - the email belongs to someone else in the portal, or the file gives it to two different owners.
   Your own home's emails are left for another board member, like its owners (unless you are the only board member). For a single person, the person's page has an **Email on record** box instead.
   **Conflicts** are listed per home and field with the portal's value beside the file's. Each starts at **Keep the portal's (recommended: it is the up-to-date record)**. Where it is safe you may choose **Use the file's**: the home's street address, the email of someone who has not signed up, a phone (added to their phones), the mailing address, and an ownership type the deed rules allow (sole for one owner, joint for two or more, trust or entity). An email, phone or mailing address asks you to confirm it's you with your passkey or app first. Owners who differ are never changed by an import: record the sale as a transfer on the home's page (the link is beside it). A signed-up owner's email always stays theirs. The done page lists what was kept and what was changed.
   **Download the current register** (on the same page, Excel or CSV) gives every home with its current owners in the template's format, to edit and upload again; uploading it unedited shows "Nothing to change". It holds owners' names, emails and phones: keep it private and delete your copy afterwards.
7. Delete the uploaded file on the import's page when done (it is removed automatically after `REGISTER_IMPORT_FILE_DAYS`, 30 by default).

Real register files never go into the repository.

### 6.2 Invite people

**Where:** Board Mode → Association → **Invitations**. Use **Invite everyone not yet invited**, then **Remind those who haven't signed up** a few days later. Do this once email works (section 5.2), the wizard is done and a board member has opened mail to the community (section 4.3: while the hold is on, owners' invitations are held and never sent), so owners arrive at a finished portal. Invitations go only to the email on the person's record; owners with no email get a printable letter. An invitation grants nothing by itself: it only links a login to an existing person.

For a go-live, use the **Roll-out** (Invitations, board only): send invitations in batches of 10 or 20 after previewing the email, under the daily limit set in the Setup guide → People and access (*Most invitation emails sent in one day*, default 40), and remind those who haven't signed up with one click after *invitations.reminder_days* (default 7). Owners with no email or a bouncing one get a printed letter with a one-time activation code and a QR code once the board switches on **Printed invitation letters** (Setup guide → Features or People and access); record the letters as mailed after posting them. My items and a Monday board email say how many owners haven't signed up after *invitations.board_nudge_days* (default 14). A sysadmin who is not on the board keeps the plain Invitations page (re-send and cancel) and never sees the roll-out (D9). Before a batch, check that outgoing email works (section 5.2): a failed relay leaves invitations queued, not lost. An owner whose home has other owners, and who also has a role, a seat or another home, is offered no letter, because its code would be refused: add their own email instead.

### 6.3 A second board member, a second sysadmin

- **Board seat:** Board Mode → Association → **People** → the person → add a board seat (and an office). The start-up exemption lets the first seat be recorded alone; after that a seat needs a second board member (D66), which setup mode lets you complete alone.
- **Sysadmin role** (D4): Board Mode → Association → People → the person → **Nominate as sysadmin**. A different board member approves it on **Decisions waiting for you** (My items). The nominee never approves their own nomination; nominations lapse after 7 days. Revoking needs one board member. In setup mode you may approve alone; afterwards a different board member approves, unless the board changes that on Approval rules.
- Give every role to **at least two people with two-step sign-in**: the wizard's People step and My items say which actions only one person can perform.

---

## 7. The Setup guide, step by step

**Where:** Board Mode → **Settings** → **Setup guide**. Board members only (`community.manage_rules`); the manager and a sysadmin who is not on the board cannot open it.

**How it works.**

- The first seven steps are **Needed before opening**: community details, homes and owners, server and email, people, security level, the monthly charge and online payments. The rest are grouped as Your community; People and sign-in; Email and notices; Money: charges and payments; Money: books and planning; Running the community; Server extras; and last, Review. They keep working on their defaults until you reach them. The progress line counts both, and reads "Ready to open" once the first seven are done. A step for a part switched off on the Features step is left out, so your list can be shorter than this one: do the **Features** step first among the rest, then set up what you switched on. Each rule step shows every setting with its default (grayed) or an "e.g." example, where it usually comes from, **what Pennsylvania and federal law say** about it (with citations), and, after the Governing documents step, the value the portal read from your documents.
- **Save and next** records the step as completed; **Skip for now** records it as skipped; **Back** goes back. Leave a value empty to keep its default. Money is typed in dollars; percentages with a % after the box.
- Every value can carry a **citation** (for example "Declaration Art. VI, §6.3"). Some values refuse to save without one (for example "majority" for decisions without a meeting needs the Bylaws section).
- Saving goes through the same services as Community settings, Letters and certificates and Features, so every change is checked and audited. Progress is append-only.
- On/off settings are always a drop-down (for example On / Off, or "Keep everything forever (no disposal)" / "Follow the retention schedule"), never typed, both here and on **Community settings** (Settings → Community settings), where the board can change any one rule later with its citation.
- **Finish the Setup guide** stays on the board's My items until the Review step is finished. **Run setup again** starts a new run at any time; values already set are kept.
- **Initial setup mode ends when every step is completed** (not skipped), apart from Review and the optional ones (Association inbox, Site use and Microsoft Clarity, Server warnings).
- The wizard never has a field for a key. Steps that depend on a service key show it as "Configured" (on Keys and connections, or on the server) or "Not configured: a sysadmin enters it on Keys and connections". Who approves a change of key is in section 5.1.

### Step 1. Community details

The association's identity and the lines printed on letters and statements.

| Field | What to enter |
|---|---|
| Legal name | The association's legal name exactly as on the Declaration, e.g. "Oak Creek Farms Homeowners Association". Used on letters, statements, certificates and documents. |
| Short name | Up to 24 plain characters, e.g. "Oak Creek Farms". Shown in the menu, beside the logo in the phone's top bar, in the tab title and in the `[ ]` of every email subject. Blank uses the site name. |
| Fiscal year start month | 1 for January, or the month your Bylaws name. Budgets, statements, the year-end close and the tax worksheet follow it. |
| Time zone | The community's own time zone. Every "today", month end, reminder, backup time and job follows it (D125). |
| Welcome message | Optional, plain text, shown at the top of everyone's dashboard. |
| Sign-in help: who owners contact | For a lost password, phone or passkey, e.g. `board@example.org`. Shown on the Can't sign in? pages. |
| Alteration form: where to return it / conditions owners agree to | Printed on the paper architectural request form. Leave the conditions empty for the standard wording. |
| Letterhead | Lines at the top of letters and statements; the first line is the heading. |
| Where owners mail checks | Printed on statements and the payment slip, and shown under How to pay on My account. Fill it in: statements print no mailing address without it. |
| Contact line used in letters | How owners reach accounting. |
| Signature block | e.g. "the association, by its managing agent". |

### Step 2. Homes and owners

Load the homes, addresses and owners from a spreadsheet (**Import homes and owners**), or add them one at a time. The step is done once homes are loaded and at least one has a current owner; homes still unsold or not yet built are normal. The **Lot map**'s street names are linked here. See section 6.1.

### Step 3. Server and email

A status-only summary for the board: outgoing email and its provider, the test email, bounces, backups and the backup schedule, the off-site copy, the disaster recovery test, the recovery kit, Stripe and the bank feed, the vendor document key, USPS, push and texts, file storage, the outbound firewall, provider tests, and every Keys and connections service as Configured or Not configured. A sysadmin fixes anything red as described in sections 5, 8 and 9.

### Step 4. People and access

Board seats, offices, whether every action can be done by at least two people with two-step sign-in, sysadmins, managers, invitations waiting, homes without an owner or an address. Changes are made on the linked pages (Homes and owners, Import homes and owners, People). See section 6.

The roll-out settings are here too: the most invitation emails in one day (40), when a reminder is offered (7 days), when My items tells the board that someone hasn't signed up (14 days) and how long a printed letter's code works (30 days). Three optional features belong to this step: Printed invitation letters, Sign-in codes by phone (never for the board or staff) and Encourage stronger sign-in.

### Step 5. Security level

See section 4.2. The step also shows initial setup mode, how long a passkey or app check lasts, how long an owner stays signed in (90 days) and how long an owner's device is remembered (365 days), and links to **Approval rules** and to **One approver on small things** (Automations).

### Step 6. The monthly charge

| Setting | Default | Choose |
|---|---|---|
| Official name of the regular monthly charge | (Act's word: assessments) | The title in your covenants, e.g. Assessment or Common Facility Assessment. Used in the books and on legal papers, and everywhere else unless you set an everyday name (D42). |
| Everyday name for the monthly charge | blank (the official name) | What owners call it, e.g. Dues or HOA fee (without "monthly": the portal adds it). Pages, statements, emails, letters and Acorn use it; delinquency notices, payment plan agreements, resale certificates and the books keep the official name. No citation needed (D-EVERYDAY-TERM). |
| Monthly charge per home | none | The amount from the adopted budget. |
| Day of the month it is due | 1 | As the Declaration or budget resolution says. Automatic payments are charged on this day. |
| Post the monthly charge automatically on the 1st | No | Yes once the books are right; otherwise a board member posts each month with a button. If an automatic month is missed, the board is emailed and a health check fails. Saving the first portal charge date turns this on unless you already chose; clearing the date before anybody was charged turns it off again. On the live portal nothing posts by itself until that date is recorded or a board member posts a month by hand. With it off, the board is still emailed when a month is on no home by the 2nd, once a first portal charge date is recorded. |
| Charge a new home's first month by the day | Yes | Only for a home's first owner; later sales are whole months. |

### Step 7. Online payments and automatic payments

Features: Online payments, Automatic payments; both off by default.

| Setting | Default | Notes |
|---|---|---|
| Credit card surcharge (%) | 3% | Credit cards only, at most 3%, shown before the owner pays; bank and debit card payments never carry a fee. Record it with its citation (board resolution). See section 5.3 for the card-network notice before charging a surcharge live. |
| Automatic payments above this wait for the board's review | preset (Medium: $1,000) | Surcharge included. |

The step's keys card shows whether Stripe, the bank feed and Allow live payments are set up, and a **Bank connections** row listing each bank connection (its type, whether its key is set, how many accounts it feeds and its health). Several bank connections can be set up at once (section 5.4): each is added and named by a sysadmin on Keys and connections with its own key. Keys are entered on Keys and connections (section 5), never here.

### Step 8. Governing documents

Upload the Declaration, the Bylaws, the Rules and Regulations and any amendments (PDF, Word or plain text), or pick them from the document library. Each goes into the owners' "Governing documents" folder (check "Board only for now" to keep it private). Uploading a new version of a listed type adds a version.

**With the Gemini key set and confirmed as paid** (section 5.6), the portal reads them in the background and proposes values for the later steps. Each proposal shows its article, page and quote, whether the quote was found in the text, and a confidence. **A proposal is never a rule until a board member confirms it** (Confirm, edit then Confirm, or Reject). "Confirm these N" is offered only for proposals with 80+ confidence whose quote was found. The step says the documents are sent to Google Gemini. Account recovery and server warning rules are never proposed. Without that the step says what is missing, and you type values by hand.

**Scanned documents** (D-SCAN-TEXT): a PDF that is a scan (pictures of printed pages, no text) is read in the background, twice: by the server's own text reader (Tesseract) and by Gemini. Its row then says "Reading the scanned pages", then either "Scanned pages read and checked" or "N lines to check against the page". **Check the lines** opens a list of the lines where the two readings disagree, each beside the page's picture with the differing words marked: choose the reading that matches the page, or type the line as printed. Until a line is checked, the help assistant, search and the amendment tools show "[line not checked yet]" in its place. A searchable copy of the PDF (same page pictures, hidden text added) becomes the document's next version, so owners can search the copy they download. Without a Gemini key confirmed as paid, or when Gemini is busy, the pages are read once and marked "read once, not compared"; **Read the scanned pages again** compares them later.

### Step 9. Branding

Shows the logo (a default leaf until you upload one) and the sign-in page picture. Upload them on **Open Branding** (Settings → Branding): an SVG logo is sanitized; PNG or JPEG is re-saved. The logo appears in the menu, the phone's top bar, emails and the letterhead of every PDF (statements, letters, reports). These are the only files shown without sign-in, so they must hold no personal data. Board members and sysadmins may change branding. Nothing is required here.

### Step 10. Features

Every optional part of the portal, on or off, with its description. A switched-off feature leaves the menu and its pages answer "not found"; its records are kept and come back when it is switched on. A sysadmin enters the keys some of them need on Keys and connections. The full list with defaults is in [feature-index.md](feature-index.md#optional-features). Turning on a feature that needs a key (Online payments, Automatic payments, Bank feed, USPS tracking, Bounced email, Vendor onboarding, Push, Texts) shows nothing useful until the sysadmin has entered that key.

### Step 11. Account recovery rules

How long a self-service recovery waits (24 hours, at least 24, at most 336), how long votes, proxies, contact details and automatic payments stay locked afterwards (24, at least 24, at most 720, 30 days), and how long a recovery still waits after the board shortens it (2, between 1 and 24). Board members and staff never use self-service recovery: another board member resets their sign-in.

### Step 12. Privacy and retention

Days after someone leaves before their contact details are cleared (730; 0 never). Link: **Contact retention**.

### Step 13. Statements and notices

Features: Push notifications, Urgent text messages.

Whether owners are asked to agree before official notices go to them by email (yes: required for email notices; owners who did not agree get paper, D44). Push and texts are off by default; texts need Twilio (section 5.9), push needs the push keys (section 5.10).

Also here: how often owners on paper get a statement, whether every paper home gets one each month, the paper statement fee and its first mailing day, whether an email to one owner of a home counts for all its owners (only where your documents say so), the welcome letter after a sale, and the print-and-mail service with its prices. See [board.md](board.md#owner-notices-one-notice-email-and-paper-0830).

### Step 14. Association inbox

Feature: Association inbox, off by default.

Optional. Connects the association's own mailbox, so email with owners is kept in the portal. A sysadmin enters the mailbox's login and the reply address on Keys and connections; then switch the feature on here. The management company's name, the topic addresses (arc@, finance@, records@, board@, invoices@), **Read documents** beside each, how long full original emails are kept and the block list are in **Community settings → Association inbox**. See [board.md](board.md#owner-requests-violations-and-tasks).

### Step 15. Late fees

| Setting | Default | Notes |
|---|---|---|
| Late fee per late month | none | From the collection policy. |
| Days after the due date before a payment is late | none | The grace period. |
| The Declaration has payments pay charges before late fees | No | Off: the law's order: interest, late fees, collection costs, then the oldest charge. |

The board reviews the late list and posts the fees with a button, unless the late fee automation is on (Settings → Automations). Collection notices and reminders are in the Collections step, after Special assessments; the 1099 threshold is on Vendors and the invoice approval limit on Books and close.

### Step 16. Special assessments and payment plans

Equal shares per home (yes), the total above which owners must vote and the share of votes needed (blank: the board may levy any; set them from the Declaration), late fees on installments (no); payment plans: no late fees while kept (yes), grace before an installment is missed (10 days), days before a plan defaults (30).

### Step 17. Collections

Letter wording and resale certificate facts are on **Letters and certificates** (linked).

The board's adopted collection policy, each with its citation. Nothing has a default: until the first notice's days are recorded, Collections shows no timeline.

| Setting | Default | Notes |
|---|---|---|
| Days past due for a reminder email | blank (no reminder step) | An email to the owners who get email, one click (or the courtesy email day). |
| Days past due for the first notice | blank (no timeline) | Turns the timeline on. |
| Days past due for the second notice | blank | Never sooner than the notice period after the first; blank: as soon as it runs out. |
| Days past due for the final notice (intent to lien) | blank | As above, after the second notice. |
| Days past due before referral to counsel | blank | After the final notice's notice period; always the board's decision. |
| Smallest past-due amount the policy acts on | blank (any) | Below it no step comes due. |
| Fee for a check the bank returns | blank (no fee) | Charged by "Check returned by the bank" only with a citation. |
| Days given in a delinquency notice | 10 | Printed in the notices. |
| Courtesy email day | blank (none) | A day of the month for a friendly reminder email. |

The step shows the Act's lien rule (§ 5315(e), four years) and the Fair Debt Collection Practices Act and Fair Credit Extension Uniformity Act notes.

The go-live settings are on this step too: **Go-live: first portal charge** (nothing is due through the portal before it), **Go-live: there are no opening balances to load**, and an optional grace period in which older balances carry no late fee, interest or new notice. See [board.md](board.md#go-live-early-sign-up). **The cost of mailing collection notices can be charged to the owner** only where a rule you cite says so.

### Step 18. Collection costs, projects and claims

Features: Liens and legal collection, Capital projects, Insurance claims; all off by default.

Shown while one of the three features is on. Whether collection costs and attorney fees can be charged to owners (only where the Declaration says so), and the amounts at which a capital project or change order, and an insurance settlement, need two board approvals (the security level's preset until the board records its own).

### Step 19. Books and close

Feature: Books and month-end close.

| Setting | Default |
|---|---|
| Close a month by itself when every check passes | Yes |
| Close a fiscal year by itself once its twelve months are closed | Yes |
| Day of the month the automatic close starts on last month | 3 |
| Days a received payment may wait to be deposited | 5 |
| Days after which an uncleared check is flagged | 90 |
| Monthly reserve contribution | blank: the reserve plan's annual contribution ÷ 12 |
| Checks needing two signatures, at or above | blank |
| Confirm unambiguous bank matches by itself | Yes |
| Suggest a coding rule after this many lines coded the same way | 3 |
| Federal tax rate on taxable income (Form 1120-H) | 30% |
| Expense accounts that are not spending on association property | 6400 6900 |

Then the linked pages (see [finance.md](finance.md#accounting-setup)): **Bank accounts and funds**, **Bank categories and rules**, **Month and year close**, **Reporting basis** (accrual by default, D138), **Expense and income lines**, **Accounts for owner charges** (Accounting setup; a new install posts other owner charges to 4910), **Audit export**.

The invoice approval limit sits here beside the check limit. Invoice amount needing two board approvals: security level preset (Medium: $2,500). Until the board records its own amount, the security level's preset applies (High $500, Medium $2,500, Low $5,000). Record your own amount with a citation if the board decided one.

### Step 20. Bring in history

Features: Historic data, Finance insights.

Figures from before the portal (the management company's monthly reports), kept apart from the books and marked unaudited. Links: **Historic data**, **How to fill it in**, **Start the books where the history ends** (who approves it: Settings → Approval rules), **Finance insights**. See [finance.md](finance.md#historic-data-and-start-the-books-where-the-history-ends).

### Step 21. Reimbursements and the budget

Feature: Expense reimbursements.

When an expense reimbursement needs a second approval (the security level's preset), how next year's monthly charge is rounded when the budget is prepared (up to a whole dollar), and the largest yearly increase allowed without an owners' vote (blank: none recorded; enter it with the Declaration's section).

### Step 22. Surplus and refunds

Feature: Disbursements.

How a year's surplus is returned (68 Pa.C.S. § 5313 applies unless the Declaration says otherwise): split in proportion to what each owner paid (default) or equally per home; the credit stays with the home (default) or goes to the account that paid (a seller); whether shares may be paid by check (default no); the disbursement total needing a second approval (preset). Then the yearly sweep: whether owners are credited what is left in operating once the reserve reaches its target (yes), the month it runs (November) and the operating cash to keep back when the reserve target resolution sets none.

### Step 23. Interest and the cash-flow forecast

Features: Interest on overdue balances, Cash-flow forecast, Owners' finance summary; all off by default.

Shown while one of the features is on.

- **Interest**: only if the Declaration allows it. Yearly rate and the Declaration's maximum (blank: no interest even with the feature on), days past due before interest (30), smallest balance, whether fees earn interest (no), posting day (15), none during a payment plan (yes).
- **Forecast**: expected collection rate (blank: from the last 12 months) and the lowest operating cash before it warns.

### Step 24. Anomaly checks

Feature: Financial anomaly checks.

The daily financial checks: look-back period, duplicate-invoice window, how soon after a payee change a payment is flagged, unusual amounts, large owner credits, business hours, reversal clusters, check number gaps, and whether the board gets an email summary. The checks decide nothing; a board member reviews each finding.

### Step 25. Vendors

Feature: Vendor onboarding, off by default.

The onboarding link's life (14 days, 1 to 60), the least general liability and auto liability insurance (each $1,000,000 by default), how long W-9s are kept after the last 1099 year (4, at least 3). Links: **Vendor requirements and terms**, **W-9 retention**. Needs the **vendor document key** (section 5.7).

The 1099 threshold ($2,000 by default; flags vendors on the 1099 worksheet, the treasurer decides) and the expense categories reported on Form 1099-MISC (rents in box 1, other income in box 3) instead of 1099-NEC are on this step.

### Step 26. Meetings

How many days ahead owners are told of a meeting (from the Bylaws; the Act asks for 10 to 60 days for an owners' meeting), how many days before a meeting the board packet is ready (7), whether owners' meetings may be recorded, and the quorum fallback after two owners' meetings without a quorum. Links: **Board permissions**, and **Prepare board meetings by themselves** (Automations). This step also shows whether the **document seal certificate** is set (section 5.11).

### Step 27. Votes and elections

Features: Votes, Elections and proxies, Surveys.

Quorum (% of homes) and the passing share, the shortest voting period (7 days), whether the board may close a vote early (no), whether owners see the turnout while voting is open (no), and for each special type of vote (the Declaration, the Bylaws, a capital improvement over the limit, ending the community, removing a director, rejecting the budget) the share needed and what it is measured against. See [board.md](board.md#votes-by-type-0103-d-votetypes).

### Step 28. Board decisions

How the board decides without a meeting (unanimous written consent, or a majority only with the Bylaws section as citation; 15 Pa.C.S. § 5727), where the board's general powers are written, how long a written consent stays open (7 days), the items decided only at a meeting owners may attend (budget and special assessment by default) and the topics allowed in executive session.

### Step 29. Calendar

Which yearly topics the portal puts on the board agenda and how many days ahead (budget, annual meeting, board terms, officers, reserve review, insurance and contract renewals, financial review, tax return, the IRS online filing code, 1099s, the Pennsylvania annual report, conflict-of-interest forms, records retention, the year-end reserve review and maturing investments; 0 switches one off). Then the timing of the **Base operational calendar**: how often and when the board meets, the annual meeting's month, the budget meeting and its publications. See [board.md](board.md#base-operational-calendar-a-year-of-required-meetings-and-publications-0940).

### Step 30. Records requests

Days to respond to an owner's request to see records.

### Step 31. Resale

Feature: Resale certificates.

The resale certificate's fee and deadline, the capital contribution a buyer pays (a fixed amount or months of the monthly charge, the fund it goes to, and the transfers the board may exempt), and the certificate's fixed answers from your documents, such as class voting, a master association or time-shares. See [finance.md](finance.md).

### Step 32. Board offices

What the Bylaws say each office does, a sentence or two with the article (shown on Who can do what), and how many days an item waits for the offices the board chose on **Board permissions** before any board member may act (3).

### Step 33. Committees and the social committee

Feature: Committees.

Links to **Committees**, where the board sets each committee's type, the sender name on its emails and its budget line. A social committee runs its own community events. A committee approves no spending.

### Step 34. Architectural review

Days to check a request is complete, days to decide, whether a request is deemed approved if not decided in time, days to appeal (all from the Declaration, each with its citation); neighbor acknowledgments: days neighbors have to respond (14), first and last reminders (7 and 2 days before), and what happens at the deadline (proceed, or wait). Links: **ARC request types (required submittals)**, **Home neighbors**. Also here: how many committee members must agree on a decision and board members on an appeal (2 each), how long an owner has to send a returned request again (90 days), and the reminders to acknowledge an approval.

### Step 35. Violations

Feature: Violations.

Days to cure a violation and the notice before a hearing.

### Step 36. Owner requests

First response target per type of request (business days; overdue requests are flagged), and how long new owners, contacts and tenants see the getting-started checklist (90 days; 0 turns it off). **Board members and staff see their own household's private requests** can be turned off here.

### Step 37. Common areas and bookings

Features: Common area reservations, off by default; Inspections & upkeep.

Add the community's common areas (optional). An area is never deleted: removing it stops it being offered or booked, and is refused while bookings are upcoming. Booking rules per area on **Common area booking rules**.

The community's location (latitude, longitude) for the weather and the rain watch is on this step, and where your documents make an owner pay for damage to the stormwater facilities.

### Step 38. Community vendor reviews

Feature: Vendor reviews, off by default.

Whether residents may review businesses they hired, new reviews per person per day (3), photo size (1600 px) and quality (80). The board checks every review before it shows. Links: **Review moderation**, **Merge vendors**.

### Step 39. Volunteering

Feature: Volunteering, off by default.

Whether neighbors may share jobs: turns at mowing, shifts on a clean-up day, or a list to ask when help is needed. Links: **Volunteering**, **Volunteer terms**. Volunteers accept the terms first. See [owners.md](owners.md#volunteering-d-volunteer).

### Step 40. Help assistant

Feature: Help assistant (AI), off by default.

Switching it on needs a second board member. Then: questions one person may ask in a day (10) and a month (60), how long questions are kept without names (30 days), which helper greets people, whether it mentions the weather, and how often the portal checks that the AI service answers. The monthly AI limit is on Server warnings. See [board.md](board.md#help-assistant-d-assistant).

### Step 41. Claude connector

Feature: Claude connector (AI, board only), off by default.

One board member switches it on. Then each board member may connect their own Claude account, from **My profile → Claude connector**, and ask about what the board's pages show. Claude only reads. Link: **Your Claude connector**. See [board.md](board.md#claude-connector-d-connector).

### Step 42. Community guide

Feature: Community guide.

Fill in the ready-made topics (trash day, utilities, the township, schools and so on) or import a file of answers, and choose whether Pennsylvania's own topics show. See [board.md](board.md#help-assistant-d-assistant).

### Step 43. Renewals and records retention

Features: Renewals, Records retention.

Reminders before insurance policies end (60 days), vendors' certificates expire (30) and contract notice deadlines (30); years to keep each type of document (financial records and contracts 7, forms 3, most others forever), or **Keep every record forever** (no disposal at all). Disposal starts with a proposal; the Approval rules say whether another board member confirms it or it waits some days first. Nothing under a legal hold is disposed of. The optional insurance minimums your documents set are here too.

### Step 44. Site use and Microsoft Clarity

Optional. The portal counts by itself which pages people open, by role and by phone or computer, never who; the board reads the totals on **Site use**. **Microsoft Clarity** adds recordings and heatmaps with all personal text masked: off until a board member or the sysadmin enters the Clarity project ID and switches it on. The board is emailed.

### Step 45. Server warnings (optional, for the sysadmin)

How early sysadmins are warned that the disk will fill (60 days, at least 7), and whether the **disaster recovery test** runs once a quarter (yes: keep it on). Also the daily and monthly email counts at which the board is warned (0: the email provider's own limit), the monthly AI limit ($5) and how long a release must run on the test box before production installs it (0: no wait).

### Step 46. Review

Every decision on one page. Anything still at its default or missing a citation is flagged; **Change** takes you back to its step. Finish here.

---

## 8. System administration

**Where:** Board Mode → Server → **System administration** (the first line of the group). Sysadmins start tasks; the board reads the history on the Sysadmin activity log.

The portal only records the request; the server's agent (every minute) runs the fixed command for it. **One task runs at a time.** When a task finishes, the requester and the sysadmins are emailed the result. If the page says "Tasks will not run right now", the agent has not reported for five minutes: see section 9.4 (Repair).

Tasks with their own page (marked "…") ask for a **fresh passkey or authenticator check** and a **typed word**; some also need **a board member who did not ask** to approve (shown as "Waiting for a decision"). Without a second board member such a task is done alone only while no other board member has two-step sign-in, or in initial setup mode by a board member with a check at most 5 minutes old; it is recorded as approved alone. The board's notices of these tasks are urgent, so a digest never holds them.

### 8.1 Backups

| Task | What it does | Confirm |
|---|---|---|
| **Back up now** | A backup straight away, the same as the nightly one: an encrypted copy of the database and every uploaded file with its row-count manifest, kept on the server and copied off-site. The site stays up. Refused while another backup, restore, drill or server task runs. Old backups are then cleaned up as the schedule says. | Fresh check, type **BACKUP** |
| **Backup schedule** | Daily time (default 02:30, community time; the page shows the server's UTC time too) or off; how many daily, weekly and monthly backups to keep on the server and off-site, separately (default 7 / 4 / 12). | Sysadmin saves |
| **Remove old backups** | Runs by itself after each backup ("The portal's schedule"). Never the newest 7 backups, fewer than 7 daily, 4 weekly and 3 monthly, a safety backup, one made under a legal hold, or anything while a restore runs. | Confirm |
| **Restore drill** | Loads the newest local backup into a throwaway copy and checks it; the live portal is untouched. | Confirm |
| **Restore drill from the off-site copy** | Downloads the newest off-site backup, checks it was not altered, restores it into a throwaway copy. | Confirm |
| **Check the off-site lock** | Proves the bucket refuses deletes (a tiny probe stays until the lock expires). | Confirm |

**Lowering a retention count below the defaults** is a two-person change: your save proposes it, a different board member agrees, then a 48-hour notice any board member may cancel. Sysadmins are emailed when a backup or clean-up fails; a good scheduled run sends nothing.

### 8.2 Restore from a backup… (D98)

Replaces the portal's database and files with a backup point you choose (`local:<stamp>` or `offsite:<stamp>`, from the list).

1. A safety backup of the portal as it is now is taken first (kept, not cleaned up). It goes off-site too when it can; the copy on the server is enough to go on.
2. The portal stops; the database and files are replaced; it is brought up to the installed release; it starts again. Several minutes without the portal.
3. Everything entered after that backup is no longer in the portal (it stays in the safety backup). Logins and authenticators are the ones in the backup; everyone signs in again; Keys and connections values go back to what they were. A backup made before the key-encryption key was last rotated is marked in the list: its saved service keys and vendor tax forms can't be read with today's key, so after restoring it you re-enter every key on Keys and connections.
4. If anything fails, the server puts the safety backup back.
5. Afterwards the page shows **After the restore**: automatic payments, payment reminders, late fees and interest, statements and most other scheduled emails to owners are on hold while the portal checks which online payments were made since that backup. With none missing they resume by themselves within about 15 minutes and the board is emailed. The portal does not know which letters and notices were mailed after that backup, so look at the ones waiting to go out. If the month's statements may have gone out already, they wait on **Failed work** until somebody presses **Run it again** (they still have to go) or **Dealt with** (they went). If some are missing, the board is emailed the list; a board member records each on its home's account, then you press **Resume automatic jobs** here.

Confirm: sysadmin, fresh check, type **RESTORE**. The board is told before and after.

### 8.3 Disaster recovery test… (D137)

Fetches the newest off-site backup with the read-only key, restores it into a throwaway database and file area on this server (never the live portal), checks migrations, row counts against the manifest, a sample of files and the append-only protections, times it against the 2-hour target, and removes the copy whatever happens. It runs by itself on the first Sunday of January, April, July and October from 05:00 community time (wizard: Server warnings). Confirm: fresh check, type **TEST**. The sysadmins and the board get the result; a failure is urgent. It needs the read-only key (section 5.5) and a backup made by the current version.

### 8.4 Recovery kit

**Where:** System administration → **Recovery kit**. Make one at the end of setup and after every key rotation.

The server puts the keys a new server needs to open the backups (the backup encryption key, its signing key and `CREDENTIALS_KEK`) and the off-site bucket's name, endpoint and **read-only** key, with recovery steps, into one file encrypted with **your passphrase** (at least 16 characters or 5 words; use the password manager's generator). Needs a board member who did not ask to approve (alone in setup mode). You **download it once within 24 hours** (**Download the kit (.txt)** or **Open the printable QR sheet instead**: either one ends the download). Keep the kit and, as a separate item, its passphrase in the password manager.

Also in the kit (kits made from the release of December 25, 2026 on): the two server keys the restored records are read with, `AUDIT_HASH_KEY` (so addresses whose email bounced still match their records) and `BOOKS_PACKAGE_KEY` (so books packages already exported still verify). Neither opens anything by itself; **Restore from a recovery kit** puts them in place with the others. Make a new kit after installing that release.

Not in the kit, on purpose: the Django secret key, the database passwords and the tunnel token; a new server makes its own.

Kits made from 0.53.0 on state the ids (one-way fingerprints, never the keys) of the backup key, the key-encryption key and the off-site endpoint's host; older kits still open.

**Restore from a recovery kit** (only on a new server): install with the one-time command, sign in, System administration → Recovery kit → **Restore from a recovery kit**: **Recovery kit file**, **Its passphrase**, **Type RESTORE to confirm**, then **Restore the keys** (a fresh check; a board member who did not ask approves, or you alone while setup mode is on). The task's page shows **What it would replace**: each key id on this server now and from the kit. It is refused on a server whose setup is complete ("Restore from a recovery kit is only for a new server, before its setup is complete"), so a kit cannot replace the keys of a working portal. Then **Restore from a backup** with the newest off-site backup made before the server was lost. Full procedure: [docs/disaster-recovery.md](../disaster-recovery.md).

System administration and My items say when the kit is out of date.

#### 8.4.1 Emergency sheet

**Where:** System administration → Backups and recovery → **Emergency sheet** (also from Recovery kit).

One sheet of paper, both sides, for a sealed envelope that a second board member can also reach. It says how to get back in when nobody can sign in, when the sysadmin is gone, when the portal doesn't open, and when the server is lost, with the exact commands to type.

1. Make a current recovery kit first: the sheet names the newest one.
2. **Where things are kept** (a passkey or app check first): type **where** each login, the recovery kit and its passphrase are kept, who can open them, and the two people who can open the envelope. Up to 110 characters a line. Never a password: the page refuses what looks like a password, code or key, but it can't recognize every one (a passphrase made of ordinary words looks like any other text). Check **We don't have one** for a shared password manager or GitHub that you don't use, and the line is left off. Services that aren't connected are never listed.
3. **Print emergency sheet** downloads a numbered PDF with those lines on its back (once lines are typed in, it asks for a passkey or app check too). Print it on both sides.
4. Fill in any line on the back that is still empty by hand. Never write a password on it.
5. Seal it, destroy the old sheet, reload the page and press **No. ... is in the envelope**. A board member can do this too.

**Who sees the typed lines.** Only a sysadmin, on that page and on the printed sheet. They are saved encrypted, and are never in an email, the activity log, the masked test copy or the help assistant.

**Keeping it right.** The portal compares the sheet with what it would print today: its address, the sysadmins and their sign-in emails, the recovery kit, the outside services in use, where things are kept, and the steps and commands. When something changes, it emails the sysadmins and the board, and System administration keeps saying the sheet is out of date until a new one is confirmed in the envelope. Printing alone does not clear it. A new release by itself does not make a sheet out of date. Every 6 months it asks someone to open the envelope and confirm that things are still kept where it says, which the portal can't see: **I checked no. ..., it is all still right**.

### 8.5 File store

**Where:** System administration → **File store**. After saving the R2 keys (section 5.12):

- **Move files to Cloudflare R2** (type **MOVE**): every file is copied and checked (count and SHA-256), then the portal switches to R2 (about a minute's restart). The local copies stay so you can move back.
- **Move files back to the server** (type **MOVE**).
- **Remove the local copies of files** (type **REMOVE**, a second board member approves): every file is checked once more in R2, then the server's copies are deleted. After this you cannot move back.

### 8.6 The server's own secrets (D136)

Each from its own page; sysadmin, fresh check, a typed word and **a board member who did not ask** approves (alone only while nobody else could approve, or in setup mode). The server makes each new value itself; nothing is typed or shown.

| Task | Effect | Word |
|---|---|---|
| **Rotate the Django secret key** | New key, the old one kept as a fallback (secret ballots and links keep working); everyone is signed out; about a minute down. | ROTATE |
| **Rotate the database passwords** | New passwords for the portal's database roles; the old ones come back if the portal does not start. | ROTATE |
| **Rotate the key-encryption key** | New `CREDENTIALS_KEK`; every saved key is checked, sealed again in one transaction and checked again; on failure the old key stays. | ROTATE |
| **Replace the Cloudflare tunnel token** | After approval you paste the new token once; it is sealed to the server's own key in your browser's request and never stored; the old token comes back if the tunnel does not connect within two minutes. | REPLACE |
| **Bring back an earlier secret key** | For a vote that cannot close after a ballot-pool key error: the earlier keys are added as fallbacks (optionally one you paste). Nobody is signed out. | RESTORE |

`AUDIT_HASH_KEY` is never rotated. **After any rotation, download a new recovery kit.**

### 8.7 Host and portal

| Task | What it does | Confirm |
|---|---|---|
| **Re-apply host security** | Re-runs the hardening: security updates, auditd, AIDE, Falco, the outbound firewall. Safe to repeat. | Confirm |
| **Run the health checks** | Runs every check now and emails sysadmins about changes. | Confirm |
| **Send a test alert** | A harmless alert through the server's own alert path to every sysadmin. Once per 10 minutes. | Confirm |
| **Restart the portal** (System administration → Restart the portal) | Stops and starts web and worker, and starts the tunnel when it is stopped or a newer connector is installed; up to a minute down. Now or in the next restart window. A background job that is running finishes first (up to 20 minutes). At most once every 10 minutes. | Confirmation page |
| **Restart the server** | The whole server, now or in the next restart window, for kernel updates. Running background jobs finish first (up to 20 minutes). Never during a backup, restore or update. | Fresh check, type **RESTART** |
| **Disconnect an extra tunnel container** | Removes Cloudflare connectors that are not the portal's own. | Confirm |
| **Repair the update agent** / **Repair the health check timer** (System administration → Repair) | Re-installs either one; when the agent is stopped, the health timer picks the request up. | Confirm |
| **Reseed with demo data** (Settings → Demo data; test portals only) | Replaces everything with a fictional dataset after a backup; real logins are kept. | Type **RESEED** |

**When someone is using the portal** (D-BUSY): Restart the server, Restart the portal and Install now say how many people used the portal in the last 10 minutes, what type of member each is (board member, manager, committee member, owner, tenant and so on; never a name) and whether a live meeting is in progress. To go ahead anyway, check the box above the button; to spare them, choose the restart window (Install tonight for an update). If more people arrive after you opened the page, it asks once more. You are not counted yourself, and the page says when you are also signed in on another phone or computer. A page left open that only refreshes itself does not count as use. Restarts and updates scheduled for tonight go ahead without asking.

#### 8.7.1 Scheduled jobs and the restart window (D-JOB-TIMES)

**Where:** Server → System administration → **Scheduled jobs and restarts**. The board can read the page; a sysadmin changes it. No second person is asked, and each change is in the activity log.

- **The timeline** (D-JOB-PLAN) shows the jobs by **Day**, **Week** or **Month**. Day has a bar for the whole 24 hours, then each job in its hour with its start, how long it takes, when it last ran and runs next, and any job it overlaps. Week and Month show the jobs that do not run every day, the server's own updates and the recovery test. How long a job takes comes from its runs in the last two weeks; "(estimate)" marks a job that did not run in that time.
- **Changing a time**: choose **Change** to move one to another time of day. The day stays (the monthly assessment stays on the 1st), and the new time counts from tomorrow, so no day has two runs or none. The page refuses a time that is too late (the assessment has to post by 8:00 AM), that would write to people at night, or that breaks the order (late fees come after the bank feed). While you change the time, the page names the jobs that run then and offers the nearest free time. An overlap is a warning only: the portal runs two jobs at a time and the rest wait their turn. **Back to the usual time** undoes a change.
- **Autoschedule** proposes new times that leave 3, 5 or 10 minutes between all jobs. It moves as few as it can and money jobs last, keeps every rule above, and stays out of the restart window and the backup. You see each old and new time first; **Apply** saves them all at once, from tomorrow, and nothing is saved if someone changed a time meanwhile. **Put every job back to its usual time**, on the same page, puts all of them back, also the ones you moved by hand before.
- **Jobs that run all day long** (every few minutes or hours) are listed at the bottom, are never moved by Autoschedule, are not counted as an overlap and have no time to set: one that meets a restart runs a few minutes later.
- **Latest runs** (D-JOB-LOG), at the bottom and on each job's own page: when a run started, how long it took, how it ended, its result and what it logged. The page lists the newest 100; runs are kept for 30 days. The jobs that run all day long are listed only when one fails.
- **Change the restart window**: the part of the night for restarts and updates (starting value 1:00 AM to 2:00 AM). A window with a job or the backup in it is refused, and the page names the job; a job or the backup can't be moved into the window either. Install tonight, a restart set for the window, and the weekly update of the server's own software (choose the night) all start in it. A restart or an update whose window went by, because the server was off, waits for the next one.
- **Restart in the window by itself when a restart is needed** (off until you turn it on): when security updates wait for a restart of the server, or a hung background job could not be freed by itself, the portal asks for the restart in the window. At most once a night, and only when nobody used the portal in the last 10 minutes, no live meeting is on and no backup, update or other server task runs. The sysadmins are emailed the result.
- **A restart at any time** first lets the background jobs that are running finish (up to 20 minutes; 5 when the only one has hung). What comes due meanwhile runs right after.

### 8.8 Updates and release notes (D25, D38, D141)

**Where:** Server → System administration → **Check now**, then **Install now** or **Install tonight** (at the start of the restart window, [8.7.1](#871-scheduled-jobs-and-the-restart-window-d-job-times)). Only release tags are offered (never unreleased code, D90).

Both buttons first open **Review the release notes**: the installed and the new version and the changelog of every release between, newest first, with any "Action needed:" lines in a box at the top. Read them, check **I've read the release notes for these versions**, then **Install now** or **Install at ... tonight**. The portal restarts at the end (a few seconds down; migrations run by themselves). **Cancel tonight's update** is on System administration. You and the sysadmins are emailed the result. If the notes are "not available yet", read them on the GitHub Releases page (linked).

#### Where updates come from: this server's key (D-CODE-KEY)

The Portal update card's line **Updates come from** says how the server fetches the portal's code. Each server makes a key of its own. While GitHub doesn't know it, the card shows the key with the steps: copy it, open **Add deploy key on GitHub** with the login that owns the code, give it the portal's address as its title, leave **Allow write access** off, add it, then press **Check now**. From then on the line says **This server's own key**.

If the line says that GitHub no longer accepts the key, someone removed it there: nothing is installed until you add the key shown on the card again. To cut off a server you no longer use, delete its key on GitHub under the repository's Settings, Deploy keys; the other servers go on.

#### Install new releases automatically: test systems only (D-AUTOINSTALL)

**Where:** on the POC or the test box only (never the production site: there the switch does not exist, and the server ignores it and turns it off), the Portal update card on System administration → Updates → **Install new releases automatically**.

With it on, each new release installs by itself within about 15 minutes of being released (the server's next update check; **Check now** makes it sooner), the one on offer when you switch it on included (unless it was already tried). It is the same install as **Install now**: the result is emailed to the sysadmins (saying it was automatic) and shown on System administration. Only releases are installed, never unreleased code, and a server running a preview is left alone. The release notes are not shown first, so read them on System administration afterwards and do any "Action needed" steps.

If an automatic install fails, System administration shows **Last update failed** with the reason, as for any update, and that release is not tried again by itself: install it with **Install now** once fixed, or the next release installs automatically. It stays on, release after release, until you press **Turn off automatic installs**; refreshing the test box from a masked copy keeps it on.

#### Use preview: the next release on a test system (D198)

**Where:** on the POC or the test box only (never the production site: there the button does not exist and the server refuses it too), the Portal update card on System administration → Updates → **Use preview**, when a preview of the next release has been published. A preview is the next release's combined code, published while its full test suite still runs, so you can try it before it is released.

The page shows the preview the server found by itself (nobody types a branch or a version): its version and preview number, its build, when the server's update check first found it, and the draft release notes. Read the warning: **A preview may change before release. Take a backup first.** (the **Back up now** link is beside it). A preview may also change the database the way the release will; going back keeps those changes, so restore a backup if the release cannot work with them. Confirm with your passkey or authenticator app, check the box and press **Use preview**. The board is emailed. As the Approval rules page says (row "Use a preview of the next release on a test system", one sysadmin to start), it starts within a minute; if the board tightened that row, another sysadmin or a board member who did not ask approves it first on the task's page.

While a preview runs, System administration say **Preview of <version> (<build>)**. **Back to the release** opens the usual release notes review and **Install now** installs the newest release again (the normal update). A later preview replaces an earlier one the same way. If the server refuses (the preview was replaced on GitHub, it is not on an integration branch, or this is the production site), the task's result says so in plain words.

### 8.9 The test box: a masked copy of production (D132)

A **test box** is a second server running the same release on a **masked copy** of this portal: every person, email, phone and street is fictional, typed text is placeholder text, files are placeholders, and no keys, sign-in factors or sessions are copied. Amounts, dates, balances, budgets, the books, votes and every link between records are kept, so you can try a release or a procedure on realistic data. Setting one up is in [docs/disaster-recovery.md](../disaster-recovery.md) ("Test box"): its `.env` has `ENVIRONMENT=test` and `TEST_EMAIL_INBOX`, and the two boxes exchange public keys once.

**Refresh the test box** (two steps, a few minutes each):

1. **On production**, System administration → **Test box**: type **SEND** and choose **Ask for a masked copy** (fresh check). It waits for **a board member who did not ask** (they open the request from the link on that page, System administration → Waiting for a decision, or My items, and approve with their own check; it lapses after 48 hours). The server then restores the newest backup into a temporary database on production (never the live one), masks it there, **checks the result** (no original name, email, phone or street left anywhere, and no email that is not `@example.invalid` or phone that is not a 555 number), encrypts it to the test box's key, puts it in the backup bucket and deletes the temporary database. If the check finds anything, nothing is sent and the task's result names the table and column (never the value): tell whoever maintains the portal.
2. **On the test box**, System administration → **Test box** → **Refresh from production copy**: type **REFRESH** (fresh check; no second person, it changes nothing live). Everything on the test box is replaced; its own Keys and connections are kept. A one-time sign-in link for **Test operator (test box)**, a sysadmin, arrives in the test inbox: open it and set up a passkey. The copied logins cannot sign in (no password or second factor).

The test box sends email only to its test inbox and texts only to its test phone (set on **System administration → Testers**, or the server's `TEST_SMS_NUMBER`; see 8.10), never charges a card (Stripe test keys only), and reads only the SimpleFIN demo bridge. Scheduled statements and reminders are paused there; **System administration → Paused jobs** runs one once when a test needs it.

### 8.10 Testers: who a test system's mail reaches (D163)

On the test site (with demo data; never the live portal, where the page does not exist) nothing the portal sends reaches the person it is addressed to. A developer's own copy sends its email as usual, to its local mail catcher only. **System administration → Testers** keeps the list of people who receive it instead: add each tester's email address (the one they sign in with), and optionally a name and a cell number for texts. Only a sysadmin can open it, after a fresh passkey or authenticator check; adding and removing are recorded in the audit log by count only. **Change the phone for texts** on a tester's line sets, changes or removes their number. A board member's **Add as tester** on a person's page brings along the number they confirmed for texts, else the cell phone on their record, and says which. A text to the portal's number is answered only when it comes from a tester's phone or the test phone.

**Test phone** (owner 2026-12-08): on the same page, the one phone that gets the texts and sign-in codes no tester should get (on the test box, every text and code). Type the number and choose **Save test phone**; the portal first asks you to confirm it is you with your passkey or authenticator app, and the board is emailed that it changed (sign-in codes go to it). It is checked, then shown only as "Set (ends 1234)". A number saved here takes the place of the server's `TEST_SMS_NUMBER`, which stays the fallback; the page says which one is in effect without showing the server's number, and **Remove it** goes back to the fallback. Without either, no text or code is sent. Each environment (the live portal, the test box, a development site) keeps its own, by its name rather than by the machine: refreshing the test box keeps it, a copy of another environment's database never brings its number, and a backup of the same environment restored on a new machine brings it back. System administration's Environment card shows "Test phone: set (ends 1234)". The live portal never uses it (texts and codes go to the real number there) and has no Testers page. Saving and removing are recorded in the audit log by name only, never the number.

Where each email goes:

1. to the tester who clicked the button that sent it;
2. otherwise, for email sent later in the background (announcements, invitations, ARC decisions, letters...), to the tester who created what it is about;
3. otherwise, to a tester it was addressed to (their own sign-in or recovery email);
4. otherwise, to the test site's fallback inbox, the single inbox set when the test site was installed; with none, it is not sent at all.

Every such email's subject starts **[TEST]**, and a red banner at the top lists everyone it was addressed to. Attachments are kept; copies, blind copies and reply addresses are removed, so no one off the list ever receives it. Texts go to the tester's cell number, push notifications only to testers' own devices, and the print-and-mail services work in test mode only (PostGrid test keys, Click2Mail's staging site; DocuPost sends nothing).

---

## 9. System administration and the health checks

**Where:** Board Mode → Server → **System administration**. Sysadmins only. System health only: no owner data (D9).

It shows the version and "What's new", updates, health checks, server errors (24 hours), server resources, storage and database growth, malware scanning and files waiting for a scan, email (provider, last send, last read of delivery reports, bounces in 7 days: counts only), host security (services, kernel live patching, restart needed), backups, the disaster recovery test, the recovery kit, provider tests, background jobs, the security level and setup mode, open key changes, incidents and the incident timeline.

**Site color scheme.** **System administration → Site color scheme** sets the color scheme people on this site see until they pick their own on My profile (and on the sign-in pages and the installed app's icon). The live portal usually shows Oak Green; the test box and the development site Creek Blue, so no one mistakes one for another, and they also tint the browser tab. Each site keeps its own choice. Copying the live data to the test box, or restoring a backup, never carries one site's choice to another: after a restore the site shows its usual scheme until you pick again. One sysadmin can change it; it is recorded by setting name. It is not a security change, so it is not on the Approval rules page.

The health checks run every 10 minutes on the server; a change (failure or recovery) emails the sysadmins and goes on the **Incident timeline** (System administration → See the whole timeline). **Clear** forgets a remembered failure for Outgoing email, Server errors and Background jobs once fixed.

### 9.1 What each check means and how to fix it

| Check | Fails when | Fix |
|---|---|---|
| **Database** | The database does not answer. | Restart the portal; if it persists, Repair or the server's console. |
| **Background worker** | No report for 20 minutes. | Restart the portal. |
| **Disk space** | 90% or more used. | Lower backup retention (two people below defaults), move files to R2, or give the server more disk. |
| **File store** | A probe write and delete fails. | Check the R2 keys (Keys and connections → File store) or the local store; Restart the portal. |
| **Malware scanner** | Scanning off, the scanner not answering, or signatures older than 3 days. | The scanner downloads new signatures twice a day and loads each download within about 10 minutes, without a restart. Signatures that stay old mean the downloads fail: check outbound HTTPS (the scanner fetches signatures). If they still stay old, **System administration → Restart the server** loads what was downloaded. |
| **Files waiting for a malware scan** | A file has waited over 30 minutes (it cannot be downloaded until scanned). | Fix the scanner, then **Scan waiting files now**. |
| **Server errors** | 20 or more server errors in the last hour. | Read Recent server errors (plain words with the technical line); Clear once fixed. |
| **Background jobs** | A job failed in a day, retried over 3 times, hung and could not be freed by the portal itself, or waited over 20 minutes. A job cut off by a restart does not count: it runs again by itself where that is safe, and Failed work lists it when a person must decide. An old one that nothing runs again still counts. | Read the job names; Restart the portal; Clear once fixed. |
| **Outgoing email** | A send failed in the last day, SMTP2Go or Amazon SES is chosen but not set up, or Amazon SES is failing and SMTP2Go, the backup, is sending. On a new portal with no email service entered yet the row is not a failure: it shows an amber mark and reads "Not set up yet", nobody is emailed about it, and the Setup guide's Server and email step does not count as done until a sysadmin enters an email service on Keys and connections. | Keys and connections → the email service → Test; Clear once fixed. While the backup sends, it ends by itself once Amazon SES takes email again. |
| **Email delivery reports** (SMTP2Go or Amazon SES only) | An hour of failed reads. | SMTP2Go: the key needs the Activity permission. SES: the IAM policy needs sqs:ReceiveMessage and sqs:DeleteMessage on the queue, and the queue URL must be in the SES region. |
| **Email usage** (only with a limit) | Today's or this month's email is at 80% or more of its limit (the board was emailed). Nothing is stopped. | Check the provider's plan; raise the limit on System administration → Email if the plan allows more. |
| **Bounce mailbox** | Two hours without a good read. | Keys and connections → Bounce mailbox → Test. |
| **Backups** | No backup yet, the last over 36 hours old, or (production) no off-site copy, an off-site copy over 36 hours old, or no passed restore drill in 90 days. On a test portal the missing pieces show as "Not production-ready". | System administration → Back up now; set up off-site (5.5); run a Restore drill. |
| **Disaster recovery test** | The last test failed or is overdue. | Read the result on System administration; fix; run it again. |
| **Server memory** | Under 10% free for 10 minutes. | Restart the portal; give the server more memory. |
| **Tunnel network** | The tunnel container is on a network other than its own. | **Restart the portal** puts it back. |
| **Outbound firewall** | The firewall is absent, missing, stale, or covers no network. | System administration → **Re-apply host security** (or Repair if the agent does not answer). |
| **Server restart** | Kernel or security updates have waited over 24 hours for a restart. | System administration → **Restart the server** (now or in the restart window). It can also happen by itself in the window ([8.7.1](#871-scheduled-jobs-and-the-restart-window-d-job-times)). |
| **Database connections** | Over 80% in use (warning). | Restart the portal; report if it persists. |
| **Storage growth** | The disk is estimated to fill within the Server warnings days (60). | System administration → **Free disk space** first (see [9.5](#95-disk-space-and-updates-free-disk-space)); if it still warns, plan disk, backup retention or R2. |
| **Bank feed** | Access refused, last sync failed, no sync for 3 days, or the bridge reports a bank connection problem. | New Setup Token (5.4) or reconnect the bank at SimpleFIN Bridge. |
| **Online payments** | The daily reconciliation found a mismatch. | The board checks Finance → Online payments. |
| **Payment processing** | Mismatched payments, technical autopay failures, Stripe trouble, decline bursts. | Keys and connections → Stripe → Test; the board reviews My items. |
| **Monthly assessment posting** (only when automatic) | A month's charge was not posted. | A board member posts it on Owner accounts. |
| **Demo data** | Demo loading is switched on in production. | Switch `SEED_DEMO_ALLOWED` off on the server at once. |
| **USPS tracking** | USPS refuses the sign-in, refuses every letter, or no check worked for a day. | Keys and connections → USPS → Test; check the Mailer ID. |
| **Provider tests** (one per configured provider: Outgoing mail, Delivery reports, Bounce mailbox, Stripe, Bank feed, File store, Malware scanner, Gemini, USPS, Off-site backup bucket, Weather) | The hourly test of that provider failed (Weather: every six hours after a good test, hourly while it fails). | **Test providers now**; fix that service on Keys and connections. |

### 9.2 Incidents

Anything that is more than a failing check fixed within the hour is an incident: declare it on **Incidents** (linked from System administration, the Sysadmin activity log and My items) and follow [docs/incident-response.md](../incident-response.md). See [operations.md](operations.md#incidents-d108).

### 9.3 Error reports for the maintainer

Server → **Error reports** lists the last 7 days of server errors, failed email and mail sends, failed background jobs and failed server tasks, grouped with counts. **Download (JSON)** or **Download as text** makes a file for the portal's maintainer: no personal data, only what failed and where in the code. Downloads are audited; entries older than 7 days are removed nightly. See [operations.md](operations.md#error-reports-0820).

### 9.4 Repair

When neither the update agent nor the health check timer has reported, System administration shows **Open Repair**. If one of them still answers, **Repair the update agent** or **Repair the health check timer** fixes the other. If neither answers ("Neither channel answers"), whoever manages the server re-runs the portal's installer in repair mode at the server's console, as the emergency sheet describes. It repairs and changes nothing that is set up.

### 9.5 Disk space and updates (Free disk space)

**What the warning means.** *Storage and database growth* on System administration fits a line through the last 90 days of disk use and says when, at that rate, the disk is full. Each update builds a new copy of the portal's program on the server. Before 0.88.0 the older copies and Docker's build cache were never removed, so a week with many releases could add gigabytes while the database grew by megabytes (measured: about 50 MB per release that changes only code, about 360 MB when a Python package changes, more on the weekly base-image refresh). The estimate then read "Disk full in about 27 days" on a server holding 71 MB of data.

**Since 0.88.0** every update, once the new version is running and healthy, removes what earlier updates left: older portal images (the one running and the one before it, tagged `oak-creek-portal:previous`, are always kept; the previous one is kept so a sysadmin can go back to it by hand on the server, as there is no Server task for going back yet) and the build cache beyond 2 GB (a cap: the clean-up asks this server's Docker for it with `docker buildx prune --max-used-space` where that option exists, else `docker builder prune --keep-storage`, and never `--reserved-space`, which in newer Docker means "always keep at least this much"). **The build-cache trim is server-wide:** Docker's build cache is shared by everything that builds on the server, so it can remove unused build cache of other projects too. It is only a cache and is rebuilt when needed, and image removal is limited to the portal's own labeled images. The portal's server is meant to be dedicated to the portal; if it also hosts other projects, know this before running it. If Docker refuses the trim, the clean-up still finishes and the task's result says why in plain words (for example "build cache NOT trimmed (Docker is not reachable)"; Docker's own message goes to the server's log only). It never touches the database, uploaded files, backups, the pinned images of Postgres, ClamAV, the tunnel or the file store, or anything another project put on the server. Days when an update or a clean-up freed space are left out of the estimate (the card says how many), so freed space does not hide growth; growth on update days still counts, so an update that leaves more behind shows.

**Before going back to a version older than 0.158.0 once letters are mailed live**: that version doesn't know a letter whose answer from the mail service never came, and would let it be sent again. First check PostGrid's dashboard for the letters marked unconfirmed under Paper mail and settle each one. Going back to a version older than 0.164.0, also open every signed board letter not yet mailed and settle what its page says about PostGrid: that version forgets a send that was never answered.

**Before going back to a version older than 0.163.0**: empty the `PAYMENTS_LIVE_ALLOWED` line in the server's `.env` if it says `true`. That version goes by that line first, so a live Stripe key saved ahead could start taking real payments although Allow live payments is off. Set-up never writes `true` there; only a person could have.

**Before going back to a version older than 0.146.0**: turn off **Pay codes on statements** (Setup guide → Features) and wait until the payments people began with a code are finished: a day for the pay page, several business days for a bank payment. That version doesn't know a payment with no login behind it: it reports one as a mismatch to the board and does not record it by itself.

**On demand:** System administration → **Free disk space** (sysadmins; under *Updates, restarts and repairs*). It runs the same clean-up through the update agent and shows how much space it freed. No fresh sign-in check: it removes only things the next update rebuilds, and the portal keeps running. Audited like every server task.

**Before 0.88.0 is installed**, a sysadmin with the server's console who wants the space back now can run, once:

```
sudo docker image prune -f
sudo docker builder prune -af --keep-storage 2GB
```

The first removes untagged images (on this server, earlier portal images); the second trims Docker's build cache to 2 GB, keeping the newest (server-wide, as above; where `docker buildx prune --help` lists `--max-used-space`, `sudo docker buildx prune -af --max-used-space 2GB` does the same). Neither touches data: volumes and running containers are never pruned by these commands. After 0.88.0 there is no need: the update does it.

---

## 10. Turning initial setup mode off

Setup mode ends by itself when every wizard step except Review is **completed**. Before that happens, make sure you have done everything that is easier alone:

- every key on Keys and connections that you will use (email first);
- the second board member's seat and the second sysadmin;
- the recovery kit;
- the security level.

To end it early: the setup mode page (System administration → Security level and setup mode → **Details**) → the **End it now** card → **End initial setup mode** (one board member, at once; the board is told). From then on every two-person rule applies, and live payments can be allowed.

**Reopening it** (0.105.0, any portal, production included): two board members are needed. One opens the setup mode page, confirms it's them and presses **Ask to reopen setup mode** with a reason; a **different** board member agrees on the same page or from Decisions waiting, also after confirming it's them. Nobody agrees to their own request, and no fallback lets one person do it. The board is emailed at each step, both names are in the audit log, any board member may cancel the request, and it lapses after 7 days. Once reopened, a new Setup guide run starts; only the two board members who reopened it may approve steps alone, and setup mode ends by itself after 72 hours (or sooner when that run is complete or a board member ends it). While it is on, owners' payments keep working; disbursement checks and new live payment keys are refused. A sysadmin on a test portal can still enter it alone (**Enter setup mode again**, with a fresh check).

---

## 11. Go-live checklist

Work through it with the board before real owners, real data or live payments.

**Accounts the association owns** (at least two board members with two-step sign-in on each):

- [ ] Cloudflare (domain, DNS, tunnel; remove any test Access rule from the live hostname).
- [ ] Email sender (SMTP2Go, Amazon SES or other), with SPF, DKIM and DMARC passing.
- [ ] Stripe, SimpleFIN, Twilio (with A2P registration), Gemini on no-training terms, USPS BCG, Cloudflare R2: only those you use.
- [ ] The password manager, with the recovery kit and its passphrase as separate items.

**Server and settings:**

- [ ] `DEPLOYMENT_STAGE=production` (System administration → Make this the production site, section 4.3) and fresh production secrets (never reuse a test portal's).
- [ ] Malware scanning on and enforced; nothing waiting for a scan.
- [ ] `EMAIL_REDIRECT_ALL_TO` empty; HSTS at least a year; `SEED_DEMO_ALLOWED=false`; Django admin off.
- [ ] Last, once the register's email addresses are checked: a board member switches off the message hold (Settings → Pre-launch message hold → **Open mail to the community**, section 4.3) and chooses which held messages to send: none, all or some.
- [ ] System administration all green, including Outbound firewall, Tunnel network and Server restart.
- [ ] A test email delivered with SPF, DKIM and DMARC passing; **Send a test alert** received.

**Backups:**

- [ ] Off-site backups to a locked bucket; **Check the off-site lock** passed.
- [ ] Off-site read-only key saved; a **Disaster recovery test** passed.
- [ ] A **Restore drill** passed (and once from the off-site copy).
- [ ] Backup schedule and retention reviewed.
- [ ] A current recovery kit downloaded and stored.

**People and rules:**

- [ ] At least two board members and two sysadmins with two-step sign-in; My items shows no "only you can act" warnings.
- [ ] Every wizard step completed and the Review finished; values flagged as defaults or missing citations reviewed.
- [ ] Audit IP retention (`AUDIT_IP_RETENTION_DAYS`, 365 by default) is what the board wants.
- [ ] Owners' sign-in help contact set; spare hardware security keys ready for owners who need them.
- [ ] Initial setup mode off.

**Before live payments:**

- [ ] The association's own Stripe account, secured; card-network surcharge notice given 30 days before; surcharge rule recorded with its citation.
- [ ] The live restricted key saved, and Allow live payments switched on last.
- [ ] Stripe's own payment receipts off (the portal sends receipts).

**Before the first real vote:** the deployed version is current (System administration → Version) and the board has tested a secret ballot on a test portal.

## Cloudflare edge: the token and the checklist

The portal is reached only through Cloudflare. Whoever manages the Cloudflare account keeps its edge settings in line with the portal's plan (D156). They need an API token (Cloudflare dashboard → My Profile → API Tokens → Create Token → Custom token) limited to the association's zone and account, with these permissions:

| Permission | Why |
|---|---|
| Zone → Zone: Read | find the zone |
| Zone → Zone Settings: Edit | HTTPS, TLS, security level |
| Zone → DNS: Edit | turn on DNSSEC (DNS records themselves are only read) |
| Zone → Zone WAF: Edit | the managed ruleset, the custom rules and the rate limit |
| Zone → Cache Rules: Edit | never cache the portal's pages |
| Zone → Single Redirect: Edit | send www to the apex (older tokens call it Dynamic URL Redirects) |
| Zone → Config Rules: Edit | let the Claude connector's addresses skip the browser check (production only) |
| Zone → Page Shield: Edit | continuous script monitoring (lists the scripts pages load; blocks nothing) |
| Zone → Bot Management: Edit | production zone: block AI crawlers (Bot Fight Mode is only read) |
| Account → Cloudflare Tunnel: Edit | deployment day only: add the portal's hostnames to the production tunnel |
| Account → Access: Apps and Policies: Edit | Access on the dev host and on the operations area |

Checklist:

1. Run the plan without changing anything and read it: every line says OK, CHANGE, CAN'T READ (with the permission missing), NOTE or NEEDS.
2. Write the board members' and sysadmins' sign-in addresses, one a line, in a file kept off the repository (it controls who may open the operations area).
3. Run it again with the apply option; it stops at the first error and says what was already done. If any line said CAN'T READ, the run ends with a warning instead of success: add the missing permission to the token and run it again.
4. If DNSSEC was turned on, add the DS record it prints at the domain's registrar. Cloudflare adds it by itself for a domain registered with it.
5. Run it in check mode now and then (or monthly): it reports any setting that has drifted.

If the domain ever moves to another Cloudflare account or registrar:

1. Build the new account first: the records, tunnels, settings and rules. The sign-in locks (Cloudflare Access) can only be added once the domain is active there.
2. Turn DNSSEC off at the registrar page, and wait until the domain's registry no longer lists the DS record and then 24 hours more. In December 2026 the registry took almost three days, and Cloudflare's support had to help. Until the move is over, run the plan with the option that leaves DNSSEC alone.
3. Accept the move only after comparing both accounts. There is no way back.
4. Once the domain is active in the new account, add the sign-in locks, and then give each server the new account's tunnel token at its console.
5. In the new account, open the domain's Web Analytics settings and turn off Cloudflare's automatic script. A new account adds it to every page; the portal's security policy blocks it, so visitors notice nothing, but the browser reports an error and the uptime check of the sign-in page fails. The setting can already read off while the script is still added: save it as off anyway, then open the portal's sign-in page, view its source and check that it has no `cloudflareinsights` script.
6. About three days later, check that the old nameservers are no longer in use (a lookup of the domain's nameservers shows only the new account's). Then turn DNSSEC back on.

Before the move, while both accounts list the domain, the plan stops and asks for the account's id. After the move it ignores the account the domain left.

Bot Fight Mode stays off in production (owner, 2026-12-07): Cloudflare only allows it with its JavaScript detections, whose script the portal's security policy blocks on every page. The plan shows it as a note and never changes it. It does block AI crawlers, turns on Cloudflare's leaked-password check (a sign-in with a password found in known leaks gets a one-click browser check first) and continuous script monitoring (a report-only list of the scripts the pages load; it never blocks anything).

The portal lives on the domain itself, `oakcreekhoa.com`, and `www.oakcreekhoa.com` sends visitors there. Run the plan with the domain as the portal host and `www.oakcreekhoa.com` as an alias host. Deployment day, once the production server is installed and its tunnel is connected:

1. Set the server's portal address to `https://oakcreekhoa.com` with the guided address change: on the server, `sudo bash /opt/hoa-portal/infra/poc/set-portal-address.sh oakcreekhoa.com`. It shows the current address, asks whether the old one keeps working beside it (answer yes while the old address still redirects), changes only the address settings, recreates the web server and worker (about a minute without the site) and checks the site answers at the new address; if not, it puts the old settings back. Passkeys belong to the address they were made on: afterwards everyone who used a passkey signs in with their authenticator app or a recovery code once and adds a new passkey.
2. Run the plan in cutover mode with the production tunnel's name and a check address on a hostname that tunnel already serves (the portal's health page). Read what it will change: the two public hostnames it adds to the tunnel and the records it replaces. It refuses if the tunnel is not connected or the portal does not answer.
3. Run it again with the apply option. It first saves a rollback file (keep it safe; it lists the old records), then makes the changes. From then on the domain and www show the portal, the old website stops being served, and email is not affected.
4. If the zone still has a pre-launch redirect rule of its own (Oak Creek's sent visitors to the Facebook group; deleted 2026-12-16), delete it (Cloudflare → Rules → Redirect Rules).
5. If the portal had an earlier address (Oak Creek's was `prod.oakcreekhoa.com`), run the plan with it as an old host: it answers with a permanent redirect to the domain, keeping the page and its query. Give the test portal as a challenge host so the country check covers it too.
6. If anything is wrong, run the plan with that rollback file and the apply option: it puts the old records and the tunnel's hostnames back. The test portal stays on `portal-dev.oakcreekhoa.com`.

**The test portal's styling files and Microsoft Clarity (0.79.0).** Clarity's servers draw a replay by fetching the page's styling files (CSS, JavaScript, fonts, icons under `/static/`). On `portal-dev.oakcreekhoa.com` those sit behind Cloudflare Access, so replays show only unstyled blocks. Run the plan with the dev host also given as a static bypass host: it adds a separate Access application for `portal-dev.oakcreekhoa.com/static` with one bypass rule (everyone), shown as CHANGE in the dry run and OK once made. The trade-off (owner approved 2026-12-05): anyone can download the test portal's styling files, which hold no data and are public on production anyway; every page, sign-in step and record stays behind Access. It is refused for a host with no whole-site Access application and is never offered for the production zone. To undo it, delete that one application in the Zero Trust dashboard (Access → Applications).

The portal's own sign-in, second factors and permissions apply as always; Cloudflare is an extra lock in front, never a replacement.

## CI on your PC: the self-hosted test runner (D160)

This is for the person who keeps the portal's code (the repository owner), not for running the portal. The test job of the repository's checks runs on your Windows PC, inside WSL (Ubuntu 24.04), through a GitHub Actions self-hosted runner with the label `hoa-local`. It runs the whole suite as one job spread over every core, instead of two halves on GitHub's smaller machines, and uses none of the repository's Actions minutes.

**What runs there.** Pull requests from branches of this repository, the weekly full run (Sundays 03:17 UTC), runs started by hand on main, and the Simulation started by hand on main (0.61.0; one to three hours for 18 months, about 15 minutes for two, and pull-request tests wait behind it). After each merge to main one short job, "test template", keeps the prepared test database up to date (up to about 10 minutes). Runs started by hand on any other branch go to GitHub's machines. Never a pull request from a fork, never one from Dependabot, and never one that changes pinned dependencies (the requirements files, package files, a Dockerfile's base image or the workflows), whoever made it: new package versions are tried on GitHub's machines, not on your PC. Since 0.241.0 the other checks of those pull requests run there too: the quick checks (lint, secret scans), the page crawl and the final `ci-result`, and so does the weekly full check on Sundays, which keeps one of the two runners busy for several hours. GitHub's machines keep the image scan, the package audit and the work after a merge. On each runner this needs `python3-yaml`, which Ubuntu 24.04 in WSL normally has (`sudo apt-get install -y python3-yaml` adds it where it is missing); nothing else is new: the page crawl runs in a downloaded browser image, like the nightly walkthrough.

**The off-switch.** In the repository on GitHub: Settings → Secrets and variables → Actions → Variables → New repository variable, name `LOCAL_RUNNER`, value `off`. From the next run on (re-run a check to use it now) everything goes back to GitHub's runners, the tests in four shards. Once the repository is private, that uses the plan's included minutes. Delete the variable, or set it to anything else, to use the PC again. Use it when the PC will be off or busy: while the runner is not connected, a test job waits in the queue (GitHub cancels it after a day and `ci-result` then fails).

**One setting you must have.** The repository is public, and a fork's pull request runs its own copy of the workflow file, so the rule "never a fork" in the workflow is not enough on its own. Settings → Actions → General → "Approval for running fork pull request workflows from contributors" → **Require approval for all external contributors**. Then nothing from outside runs anywhere until you have read it and approved it.

**Installing the runner in WSL.**

1. Put the runner in your WSL home, for example `~/actions-runner`, not under `/mnt/c` (the Windows drive is many times slower for the thousands of small files a test run reads and writes; the first trial ran from the Windows folder and took 21 minutes).
2. Give it a WSL distribution of its own (recommended), not just a user of its own: in a default WSL install every Linux user can read and change your Windows drives under `/mnt/c` and start Windows programs (`powershell.exe`, `cmd.exe`) that run as you, and membership of the `docker` group is as good as root inside the distribution. So a separate Linux user alone does not keep code from a test run away from your Windows profile, browser data or SSH keys. Make the runner's distribution with no way out to Windows (see "A distribution of its own for the runner" below), give it a user that has no copy of your personal files, Docker (Docker Engine in that distribution; Docker Desktop's WSL integration would bring the Windows side back in, so leave it off for this distribution) and membership of the `docker` group.
3. Install what the tests use, so none of them is skipped on your PC that would run on GitHub: `sudo apt-get install -y git curl postgresql-client shellcheck nodejs gnupg openssl util-linux coreutils python3 python3-yaml`. Python 3.13 itself comes from the workflow (setup-python).
4. Recommended: in the runner folder's `.env` file add `AGENT_TOOLSDIRECTORY=/opt/hostedtoolcache` (create that folder, owned by the runner's user) before the first run. setup-python's Python is built for that folder; elsewhere it starts only with the library path the workflow sets for it. The tests no longer depend on this (they pass the library path on to the scripts they run), but other tools may.
5. Register the runner for this repository (Settings → Actions → Runners → New self-hosted runner, Linux x64) with the extra label `hoa-local`, and run it as a service so it starts with WSL. Two runners with that label at most (your choice, 2026-12-21; see "A second test runner" below): each job's database gets a free port of its own, picked by Docker on `127.0.0.1` (never on your network, and never 5432, so a Postgres of your own is left alone), so two runs side by side never meet. The nightly walkthrough has a runner of its own (label `hoa-walk`, see "A second runner for the nightly walkthrough" below): it is separate from this one, so the tests never wait behind the walk, and its database has no port on your PC at all (it lives on the walk job's own network).

**A second test runner (owner, 2026-12-21).** One test run already keeps every core busy, so a second `hoa-local` runner does not make a run faster: two runs side by side share the cores and each takes longer (about 65 to 70 minutes instead of 40). It helps when several runs are queued (about 15 to 20% more runs an hour) and lets a run whose first, quick tests fail report in minutes instead of waiting behind another run. A third adds nothing. Install it like the first (steps 1 to 5, its own folder such as `~/actions-runner-2` and its own name), preferably in the runner's own distribution (`hoa-runner`, below). Each runner keeps its own migrated test template and its own list of last failures beside its checkouts; to share them between two runners in the same distribution, add `HOA_CI_STATE_DIR=<one folder of the runner's user>` to both runner folders' `.env` files and restart them. A release pull request's record of its last full run and its last failures reach the other runner by themselves (GitHub's cache), also between two distributions, when both have the same `zstd` (`sudo apt-get install -y zstd` in each; without it on one of them a fix push there runs the whole suite). Each run's database has a Docker network of its own (a small range in 10.231.0.0/16), so two test runs in two distributions, each with its own Docker, never reach each other's database. The walk and the simulation still take their network from Docker's usual ranges. To go back to one, stop and remove the second runner's service (`sudo ./svc.sh stop`, `sudo ./svc.sh uninstall`, then `./config.sh remove`).

**Keeping the PC ready and fast (owner, 2026-12-08).**

1. WSL stops a distribution a few seconds after its last window closes, and the runner stops with it (GitHub then shows it offline). To keep it running, add a scheduled task in Windows (Task Scheduler → Create Task), **one task per distribution** (each `sleep` blocks, so two actions in one task never both start): trigger "At log on"; action program `conhost.exe` with arguments `--headless wsl.exe -d <distribution> --exec sleep infinity` (the distribution's name from `wsl -l -v`); on the Conditions tab uncheck "Start the task only if the computer is on AC power"; on the Settings tab uncheck "Stop the task if it runs longer than". `conhost.exe --headless` runs it without a window: a plain `wsl.exe` action opens a console window, and closing it stops the distribution (the task ends with 0xC000013A). Avoid `--exec /bin/sh -c '...'`: Windows passes the single quotes through and the command fails at once.
2. Give WSL the PC's cores and memory: in `%UserProfile%\.wslconfig` write `[wsl2]`, then `processors=` (the number of logical processors, or leave it out for all), `memory=` (for example three quarters of the PC's memory) and `swap=8GB`; then `wsl --shutdown` and start the distribution again. Check with `nproc` and `free -g` inside it. The test job uses one worker per core it sees.
3. Windows power mode "Best performance" (Settings → System → Power) stops the cores slowing down during a long run.
4. The tests' database lives in memory (0.85.0): the job starts its own Postgres container with its data on a tmpfs, so no test waits on the disk. A run needs about 2 GB of the distribution's memory for it; nothing to set up.

**A distribution of its own for the runner (EXP-002, 0.57.0 review).** The runner can reach whatever its WSL distribution can reach, so give it one that cannot reach Windows:

1. In Windows PowerShell: `wsl --install -d Ubuntu-24.04 --name hoa-runner` (on older WSL versions without `--name`: export a fresh Ubuntu with `wsl --export` and bring it back with `wsl --import hoa-runner <folder> <file.tar>`). Do not use the distribution you work in.
2. Inside it, as root, write `/etc/wsl.conf`:

   ```ini
   [boot]
   systemd = true

   [automount]
   enabled = false

   [interop]
   enabled = false
   appendWindowsPath = false
   ```

   Keep the `[boot]` section: writing the file without it turns systemd off, and the runner's `svc.sh install` then fails. `[automount] enabled = false` stops your Windows drives appearing under `/mnt/c` (and `/mnt/d`...); `[interop] enabled = false` stops Linux programs starting Windows programs, and `appendWindowsPath = false` keeps Windows folders off the runner's `PATH`.
3. Apply it: in PowerShell `wsl --terminate hoa-runner` (or `wsl --shutdown`, which stops every distribution), then start it again.
4. Check it: `ls /mnt/c` shows nothing (or "No such file or directory") and `powershell.exe` is "command not found". Only then install Docker and the runner (steps 3 to 5 above) in this distribution.

Why: the runner runs the code of every pull request it takes and keeps running between jobs, so anything a job can reach it could read, change or leave behind. With these settings a job reaches only this distribution, not your Windows files or programs. For extra care, register the runner with `--ephemeral` so each job starts with a fresh registration.

**The persona suite runs there too (0.84.0, 2026-12-07).** Part of every test run on your PC is the persona suite (`regression/scenarios/`): a fictional community of named people, one for every role and household shape (board officers, the manager, the auditor, the sysadmin, committee members, sole, joint and mixed owners, an owner of two homes, a homeowner who signs in with text-message codes, an owner on paper mail, on automatic payments, in credit, in arrears, a tenant, contacts, a former owner, a vendor), each signing in as a real person would: a password, then an authenticator code (or, for the text-message homeowner, a code by text, with the text service faked so nothing is sent). It walks each function as each of them and checks what should happen: the page, the records, who is refused, and the emails, paper letters, background runs and audit entries that should follow. Nothing extra to install. To read it: open the run on GitHub, then the test job's summary, "Persona suite coverage": a table of functions down the side and people across the top (`ok` passed, `FAIL` failed, `.` not covered yet). A `FAIL` in a row whose test file starts `test_found_bugs_` is a known product bug waiting for its fix, listed by the builder (none at the moment: both found so far were fixed in 0.82.0); any other `FAIL` is new. On your own machine: `python3 regression/run.py --stage scenarios` writes the same table to `regression/out/scenarios-coverage.md`.

## Nightly walkthrough on your PC

This is for the repository owner too. Every night at 12:15 AM Eastern (05:15 UTC; 1:15 AM in summer time) a second runner on your PC (label `hoa-walk`, set up in the next section) signs in to a throwaway copy of the fictional demo community as every role (owner, household member, view-only contact, tenant, former owner, board member, officer, manager, ARC reviewer, auditor, sysadmin), opens every page each role can reach on a desktop and on a phone, takes a screenshot of each, and runs the automated layout and usability checks. It walks the newest commit on main, and skips quietly (a green run that does nothing) when that commit was already walked. Since 0.110.0 (your choice, 2026-12-15) the same runner also walks a pull request from this repository's own branches that changes pages, styles or the walk, whenever that pull request's tests run on your PC. Since 0.120.2 that pull-request walk runs only the multi-person flows the change touches (the pages themselves are walked every night); a problem there that affects what a flow does stops the merge; since 0.120.2 (your choice, 2026-12-16) a problem with how a page looks (cut-off text, spacing, alignment) is only listed, stays on the next morning's list, and is fixed in the next release, and a flow that fails is tried once more on its own before it counts. Forks, Dependabot, pull requests that change pinned dependencies or workflows, and `LOCAL_RUNNER` set to `off` walk on GitHub's machines instead. It has its own runner, so the tests never wait for it. The nightly run starts only once you have set the repository variable `NIGHTLY_WALK` to `on` (next section).

**Where to find the report.**

1. On GitHub, open the repository, then **Actions**, then **nightly walkthrough** in the list on the left.
2. Open the run you want (the newest is at the top; a run that skipped has no report).
3. Under **Artifacts** at the bottom of the run's page, download **walkthrough-<date>-<commit>** (kept for one day, about 500 MB each).
4. Unzip it and double-click **report.html**. It opens in your browser with no server.

The report starts with the date, the commit, the version, how long the walk took and the counts, then the checks that failed and the pages that did not open, then an index by role. Each page has its own entry: the role and the demo person signed in, the page's address (without the server's name or anything secret), its title, the desktop and phone screenshots side by side (click one to see it full size) and that page's checks, failures first. The same information is in **walkthrough.json** beside it, for an automated reviewer later.

**The flows (0.91.0).** After the pages, the walk runs every process that takes more than one person from start to finish, in a real browser, each demo person signing in as themselves (password and authenticator code) in a browser of their own: an ARC request from filing through the neighbor's sign-off and the committee's votes to the decision; a board vote with a member recused; a live board meeting (the chair, members voting on their own devices, one recused, two owners checking in with the QR code, "Not present", the minutes approved on the members' devices and published); an owner vote opened from a meeting; a refused upload tried again; a home transfer with "Goes with the home"; statements by mail in test mode; a records request; a resale certificate; a reimbursement claim through to the check; vendor onboarding with the activation approved; a two-person step from the Approval rules page (one person starts, another approves); an Inbox reply and assignment; and insurance declarations read with a made-up AI answer (the walk never calls a real AI service). At each step the report says what each person must see and what they must not. The report's **Flows** section lists each flow, how long it took and, for a failed one, the step that failed with a screenshot of each person's page. **A failed flow makes the night red.**

**Dark mode on a phone (0.91.0).** Every page the walk opened is opened again in dark mode on a phone-sized screen (390 pixels wide) and checked for text that is too faint against its background (the WCAG AA contrast rule, checked by axe-core). The report's **Dark mode on a phone** section lists each page with low contrast, with examples. These are warnings: they do not make the night red.

**What a red run means (0.89.0).** A red nightly run means some checks failed: open report.html in the artifact (it stays attached for one day; after that, run the walk by hand with force to make the report again. That commit counts as walked, because walking it again gives the same answer; the nights that follow on the same commit skip the walk but show the same red, with a line saying when that walk failed, until the commit changes or you run it again with force). A run that is red with no artifact means the walk itself broke before a report could be made; that commit is not marked, so the next night walks it again. A green run means every check and every flow passed.

**Watching it work (0.89.0).** The step log of the **Walkthrough** step is no longer blank while the walk runs. It prints one line when each role starts, one every 10 pages and one when each role finishes, for example `[role 3/11 board] page 40/160, 12:34 elapsed`, then `walkthrough stage took 1:02:03` at the end (the page total grows as the walk finds more pages). Roles run three at a time, so lines from different roles are mixed. The lines hold only the role name, counts and time, and the full log is still kept for the report.

**Running it by hand.** Actions → nightly walkthrough → **Run workflow** (always available, whatever `NIGHTLY_WALK` says; leave "Use workflow from" on main): choose the branch to walk (`ref`, main by default); **force** walks a commit again. Only main runs on your PC. Any other branch, or runner **github**, runs on GitHub's machines instead; so does everything while the repository variable `LOCAL_RUNNER` is `off` (the same switch that moves CI off your PC). That choice is made on GitHub's machines before anything is downloaded, from the run's settings only, never from the branch's own files. The `ref` must be the name of an existing branch (not a commit number).

**Nothing to install for the browser.** The walk runs inside Microsoft's Playwright container image (fixed to one exact version), which brings Node.js, Chromium and its libraries; the browser's code library comes from the repository's lock file (`regression/package-lock.json`). Its database runs in a second container on the walk's own private network and disappears with the run. The Python packages go into a folder inside the run's checkout, and the run removes that folder, the browser library and anything it added to the runner's tool folder when it ends. Your PC needs only the runner and Docker, which the runner's distribution already has for CI.

**The private terms.** On your PC the run reads the repository's private terms list (the `PRIVACY_DENYLIST` secret in the `privacy` environment, the one CI uses on main) and refuses an artifact that contains one. A run on GitHub's machines does not get it and says so in its log.

What is in the artifact: only the report, its data file and the screenshots. The run removes the demo sign-in files first and refuses to upload anything else (any other file type, a link, something that looks like a password or key, the server's address, or an image with camera or location details). Everything shown is the fictional demo community.


## A second runner for the nightly walkthrough

Once, in a `hoa-runner` WSL distribution of its own for the walk (made as in "A distribution of its own for the runner" above). CI's runner may still live in your everyday distribution until you move it there later; the two runners do not need to share a distribution. The walk has its own runner so that CI's runner (`hoa-local`) is never busy with it.

1. **Room for both.** Inside the distribution run `free -g` and `nproc`. A walk needs about 4 GB of memory and two cores beside a CI test run. If memory is tight, raise `memory=` in `%UserProfile%\.wslconfig` on Windows (for example to three quarters of the PC's memory), then in PowerShell `wsl --shutdown` and start the distribution again; check with `free -g`.
2. **Register the runner.** On GitHub: Settings → Actions → Runners → **New self-hosted runner**, Linux, x64. Follow its download and configure steps as the runner's user, but in a folder of its own, for example `~/actions-runner-walk` (not the CI runner's folder). When it asks for labels, add `hoa-walk` (and not `hoa-local`). Give it a name you will recognize, such as `bruce-walk`.
3. **Run it as a service** so it starts with the distribution: in that folder `sudo ./svc.sh install` and then `sudo ./svc.sh start`. Settings → Actions → Runners should now show it as Idle.
4. **Turn the nightly run on.** Settings → Secrets and variables → Actions → **Variables** → New repository variable, name `NIGHTLY_WALK`, value `on`. Until then the nightly run does not start (so no job waits for a runner that is not there); set it to anything else to pause it.
5. **Try it once.** Actions → nightly walkthrough → **Run workflow** (main, runner pc). The first run also downloads the Playwright image (about 2 GB, once). When it finishes, download the artifact and open `report.html` as described above.

**What the container does and does not protect (please read).** The walk runs in a container, but a container is not a wall around your PC. The runner starts it through Docker, and the job's steps run as root inside it with the runner's work folder mounted in it; code that means harm in a job can reach the runner, its folders and Docker, and through Docker it is as good as root in the `hoa-runner` distribution. What keeps your PC safe is which code runs there: main, and pull requests from this repository's own branches, the same code your CI runner already tests (a fork's copy of the repository never reaches the runner, and a branch that changes pinned dependencies or workflows goes to GitHub's machines). One gap remains that no workflow can close: anyone who can push a branch to this repository can change the workflow file on that branch and send a job to the `hoa-walk` label directly. Today that is you and the Claude sessions you start; keep it that way (no other collaborators with write access), and turn the walk off (`NIGHTLY_WALK` anything but `on`, or stop the runner's service) if that changes. Two optional steps make the walk runner safer still; both are your choice:

- **Its own WSL distribution.** Give the walk runner a distribution of its own (for example `hoa-walk`, made like `hoa-runner` in "CI on your PC", with the same `/etc/wsl.conf` settings that keep Windows drives and programs out of reach), so a problem in a walk can never touch CI's runner or its files.
- **An ephemeral runner.** Configure it with `./config.sh ... --ephemeral` and have the service start a fresh registration after each job: the runner takes one job, then unregisters, so nothing a job left behind is there for the next one. This needs a small script to register again after each job (GitHub's "ephemeral runners" guide); without it the runner simply stops after one walk.
