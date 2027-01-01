# Disaster recovery and server moves

What to do when the production server is gone or unusable with no time for its
return, and how to move the portal to a new server on purpose. Written for the
sysadmin; every step after the install command is done in the browser.

**Targets.** Recovery time: about 2 hours from deciding to move to the portal
being back. Data loss: at most what changed since the last off-site backup (the
backup schedule on System administration; nightly by default — shorten it if a day's loss
is too much).

## What you must already have (check these now, not on the day)

Kept outside the server — in 1Password:

1. **The recovery kit** (System administration → Recovery kit) and, as a separate item, its
   **passphrase**. Download a new kit after any key rotation (System administration says
   when the kit is out of date).
   With it, in a sealed envelope a second board member can reach: the printed
   **emergency sheet** (System administration → Backups and recovery → Emergency sheet),
   which has these steps in short and where each login is kept.
2. **Off-site backup bucket read access**: the recovery kit carries it: the
   bucket's name, endpoint and an access key that can only read it (Keys and
   connections → Off-site backups: read-only key; its test proves it can list and
   read and cannot write, and a key that can write is refused). The key the server
   writes backups with is never in the kit. Changing either key marks the kit out
   of date on System administration: download a new one.
3. **Cloudflare login** with access to the zone and to Zero Trust → Tunnels.
4. **The GitHub login** that owns the portal's code. A new server makes a key of its
   own, and someone with that login adds it to the repository's deploy keys before the
   install can fetch the code (D-CODE-KEY). Two people should be able to reach this login:
   write where it is kept on the emergency sheet. The lost server's key is removed there.
5. Your **passkey or authenticator app** for the portal (passkeys keep working: the
   portal's address does not change).

Also prove, at least every 90 days, that a backup restores. The portal does
this by itself once a quarter: the **disaster recovery test** (System administration →
Disaster recovery test; on by default, Community setup → Server warnings) runs on
the first Sunday of January, April, July and October from 5:00 a.m. community
time. It fetches the newest off-site backup with the kit's read-only key,
restores it into a throwaway database and file area on the same server (never the
live portal), checks that the migrations apply, that each key table's row count
matches the backup's manifest, that a sample of files matches its checksums and
that the append-only protections are in place, times the restore against the
2-hour target, and removes the copy whatever happens. It never runs while a
backup or a restore is running, and refuses with a plain message when the disk
has too little room. The sysadmins and the board get the result; a failure is
urgent. A sysadmin can also run one at any time from that page. The Restore
drill on System administration stays for a quick check of the local backup. Once a year
run this whole procedure on the test box, with the kit.

## A. The server is gone (unplanned)

1. **Decide and tell the board.** If the server has been unreachable for more than
   about 4 hours and the provider gives no time for its return, move. Email the
   board (the portal may be down): what happened, that you are moving the portal,
   and that anything entered since the last backup may need re-entering.
2. **Get a new server.** Any provider; Ubuntu 24.04 LTS, 2 vCPU, 4 GB RAM, 40 GB
   disk or more. No inbound ports need opening (the tunnel connects outwards).
3. **Get a tunnel token for it.** Cloudflare → Zero Trust → Networks → Tunnels →
   the portal's tunnel → add a connector / refresh the token. Keep the same tunnel,
   so the portal's address and DNS stay as they are. If the old server might come
   back, delete its connector there so it can never serve the portal again.
4. **Give the new server its key and install**, as on the emergency sheet and for the
   first install (D94, D-CODE-KEY): it shows a key, which goes on GitHub as a read-only
   deploy key; then run the install and paste the tunnel token when asked. Setting up the empty database can take 15 minutes; if the command
   stops with an error, run it again. When it finishes, the portal answers at its usual address
   with an empty database.
5. **Put the keys back.** Sign in with the temporary first-officer link the
   install prints, open System administration → **Restore from a recovery kit**, upload the
   kit and type its passphrase. The server puts the backup key, the backup signing
   key, the master encryption key and the off-site read-only key in place, so the
   new server can list and fetch the off-site backups.
6. **Restore the data.** System administration → **Restore from a backup** → choose the
   newest off-site backup made before the server was lost → type RESTORE. The portal restarts with the restored
   data and files; sign in again with your own passkey or app. Then System
   administration → **Make this the production site** (a new server starts as a test
   system, and a restore doesn't change that) and **Open mail to the community**:
   until then owners get no email.
7. **Check it.** System administration should be green. Then:
   - Keys and connections → **Test** each service (email, SimpleFIN, Stripe,
     Gemini, storage).
   - Bank feed: let SimpleFIN catch up (it fetches up to 90 days) or import the
     statements for the missing days; the import's duplicate check skips what the
     backup already had.
   - Payments: right after a restore, automatic payments, payment reminders, late
     fees and most other scheduled emails to owners are on hold, so nobody is charged twice
     or chased. Within about 15 minutes the portal asks Stripe for the payments made
     since the backup. If it has them all, the jobs resume by themselves and the board
     is emailed. If some are missing, the board is emailed the list (home, amount,
     day, reference): the portal does not record them itself, because what each one
     was for went with the restore. A board member records each on the home's
     account (Finance → the home → Record a payment), then a sysadmin presses
     **Resume automatic jobs** on Restore from a backup. The daily reconciliation on
     Finance → Online payments lists the same payments as "At Stripe, not in the
     portal". Recording one by hand does not clear its line there: check the entry
     against it, then close the difference on that page.
   - Anything else entered since the backup (requests, ARC decisions, votes cast)
     is listed by comparing the restored audit log's last entry with the time the
     server went down; ask the people involved to re-enter it.
   - Run **Re-apply host security**, then **Send a test alert**.
8. **If the old server could have been tampered with** (stolen, hacked, provider
   breach): on System administration rotate the Django key, the database passwords and the
   master encryption key; on Keys and connections replace the Stripe, SimpleFIN,
   email and Gemini keys; then download a new recovery kit.
9. **Tell owners** (one announcement): the portal was moved, when, and whether
   anything entered between two times needs re-entering.
10. **Record it**: Incidents → the incident's timeline and closing review.

## B. Moving on purpose (planned)

As A, with these changes:

1. Announce a short maintenance window to the board and owners.
2. On the old server, just before the move: System administration → Backups → **Back up now**
   and wait until the off-site copy shows it. Nothing is lost.
3. Steps A2–A7 on the new server, using that backup.
4. In Cloudflare, delete the old server's tunnel connector once the new one is
   serving.
5. Wipe the old server (the provider's "destroy" with disk wipe).

## If Cloudflare or GitHub is down

- **GitHub down:** the install command cannot fetch a release. Wait, or install
  from a copy of the release kept elsewhere (a release's source archive can be
  saved to 1Password or another store after each release).
- **Cloudflare down:** the portal cannot be reached even on a healthy server; there
  is nothing to move. Wait for Cloudflare; the portal keeps its data.

## Test box

A second server that runs the same release on a **masked copy** of production
(decision D132). Use it to try a release before production installs it, and to
rehearse this procedure. Nothing real is on it: every person, address, phone and
email is fictional, documents are placeholders, and there are no keys, tokens or
sign-in factors from production.

**Set it up once.**

1. Install the portal on the second server as in A2–A4, with its own Cloudflare
   hostname behind Cloudflare Access, and in its `.env` add
   `ENVIRONMENT=test`, `TEST_EMAIL_INBOX=<your own test inbox>` and, if texts are
   used, `TEST_SMS_NUMBER=<a test phone>` (or set the test phone later in the
   browser on System administration → Testers, which takes its place). Restart it. Every page now shows the red
   TEST banner; all email goes to the test inbox and nothing is ever charged.
2. Give it read and write access to the backup bucket's `test-copies/` folder
   (`BACKUP_S3_*` in its `.env`; an access key limited to that folder is best).
   The test box uses the bucket for the masked copy only: its own backups stay on
   the test box and never go off-site.
3. Exchange the two public keys (never a private one; each box makes its own when
   it starts): on the test box, System administration → Test box shows **this test box's
   public key** (`hoatest1:...`): paste it on production's Keys and connections →
   Test box (a second board member approves it). Production's System administration → Test
   box shows **production's copy-signing key** (`hoaprod1:...`): put it in the
   test box's `.env` as `PRODUCTION_COPY_PUBLIC_KEY`.
4. Set the test box's own keys (email relay, Stripe test key, SimpleFIN demo
   bridge, ...) once in the browser on its Keys and connections page, never in
   `.env`. A refresh keeps them: before the database is replaced they are set
   aside, sealed under the box's own `CREDENTIALS_KEK` and never leaving the
   server, and they are put back after the load (the production copy holds none of
   production's keys). Keep the test box's `CREDENTIALS_KEK` unchanged.

**Refresh it.**

1. On production, a sysadmin opens System administration → Test box, types SEND and
   chooses Ask for a masked copy (passkey or authenticator check). Another board
   member opens the request (the link on that page, System administration → Waiting for a
   decision, or My items) and approves it (their own check). The server masks a
   copy of the newest backup in a temporary database on production itself and
   sends only the encrypted, masked copy; it refuses if anything that looks like
   real personal data would be left.
2. On the test box, a sysadmin opens System administration → Test box → Refresh from
   production copy, types REFRESH and confirms. A few minutes later the test inbox
   receives a one-time sign-in link for "Test operator (test box)", a sysadmin:
   open it and set up a passkey. Copied logins cannot sign in (they have no
   password or second factor).
3. Scheduled reminders, statements and automatic payments do not run on the test
   box; System administration → Paused jobs runs one once when a test needs it.

**Releases test-first.** Install a new release on the test box first. Production's
Community setup → Server warnings → "Hours a release must run on the test box"
(0 = off) makes production's Install update refuse a release until the test box
has reported running it for that long.

**If production is gone**, the test box is not a backup: it holds no real names,
documents or keys. Recover production from the off-site backups (section A); the
test box is where you rehearse that.
