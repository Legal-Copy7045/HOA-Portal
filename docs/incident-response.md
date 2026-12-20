# Incident response procedure

Oak Creek Farms HOA portal. Owner decision D108 (0.50.0). This is the written procedure for a security or operational failure of the portal; the portal's **Incidents** page (`ops/incidents/`, linked from Sysadmin activity, System administration and My items) is where each incident is declared, worked and closed. Keep this document short enough to follow under pressure; the reasoning is in `docs/decisions.md` D108.

This procedure is operational guidance, not legal advice. Where it touches the association's legal duties (section 7), the board consults the association's counsel.

## 1. What counts as an incident

Declare an incident when any of these happens or is suspected:

- **Security**: someone signed in who should not have (a stolen password or authenticator, an unexpected sysadmin, a session from an unknown place); a key or secret may be known outside (a Stripe or SMTP2Go key, `CREDENTIALS_KEK`, the Django key, the tunnel token, a backup); malware found in an upload that reached people; a host alert (Falco, AIDE, auditd) that is not explained; the outbound firewall found off.
- **Privacy** (possible exposure of personal information): owners' names with addresses, account balances, ARC or violation records, contact details or uploaded documents seen by someone who should not see them, sent to the wrong person, or copied out.
- **Operational**: the portal down or unusable for more than an hour; payments, autopay or statements wrong for more than one home; email not going out for a day; backups failing for more than 36 hours or a restore drill failing; data lost or damaged.

A single failing health check that the sysadmin fixes within the hour is not an incident: the incident timeline on System administration already records it. When in doubt, declare: it costs a few minutes and an email.

## 2. Roles

| Role | Who | Does |
|---|---|---|
| Incident lead | The board member or sysadmin who declares it, until they hand it over in a timeline entry | Decides severity, keeps the timeline, calls the others, closes it with the review |
| Technical responder | A sysadmin (D9: sysadmins see operations, never owner data) | Containment on the server and on Keys and connections, restore, provider changes |
| Board contact | A board member who is not the subject of the incident (D65: nobody works their own matter) | Decisions only the board makes: owner notices, counsel, the provider accounts the HOA owns, money |
| Counsel | The association's attorney | Whether a breach must be notified, wording of notices, law enforcement |
| Auditor | The association's auditor role | Reads the incident and its review (read only) |

Every step can be taken by two people (CLAUDE.md "Authorization"): if the lead is unavailable, any other board member or sysadmin continues the same incident.

## 3. Severity levels

| Level | Meaning | Examples | Response |
|---|---|---|---|
| Severity 1: critical | Personal or financial data exposed or likely exposed, money at risk, or an attacker may still be in | Unknown sysadmin; Stripe key used from elsewhere; owner records sent to the wrong people | Start within the hour, around the clock; board contact and counsel the same day |
| Severity 2: high | The portal or a money path is down, or a security control failed, with no sign of exposure yet | Outbound firewall off; backups failing for 2 days; payments not posting | Same day |
| Severity 3: moderate | One feature broken or degraded; a contained security event | Email delivery failing; a malware upload caught before anyone downloaded it | Within two days |
| Severity 4: low | Minor, no owner impact | A provider test failing on an optional feature | Normal maintenance |

Raise or lower the severity with a timeline entry ("Severity changed") as facts arrive; the board and sysadmins are emailed at each change.

## 4. The first hour: checklist

1. **Declare** it on Incidents (title in a few words, kind, severity, what was noticed). The board and sysadmins get an email with the severity and a link. Write operations words only: no names, addresses, account numbers or keys anywhere in the incident.
2. **Preserve evidence** before changing anything that would erase it: note the times; do not delete logs, uploads or accounts. The audit log, Sysadmin activity, the incident timeline on System administration, server error signatures and the host's journal are kept already; record where to look in a timeline entry.
3. **Decide the lead and the board contact** (a timeline entry).
4. **Contain** (section 5) as far as the facts justify; record each step as a "Containment step" entry, with the time.
5. **Check the blast radius**: which logins, homes, documents or payments may be involved, from the audit log (board: Sysadmin activity and each record's history; sysadmin: System administration). Record counts, not names.
6. **Tell the board contact** whether personal information may be involved (that starts section 7) and whether money may be.
7. **Set the next check time** in a timeline entry and keep going until the incident is contained.

## 5. Containment steps for this stack

Use what fits; each is audited by the portal itself, and each goes on the incident's timeline too.

- **Rotate a third-party key**: Keys and connections (D93: sysadmin, fresh passkey or authenticator, tested before saving; a SimpleFIN change needs a second board member; a change of the Stripe keys in use needs another board member to confirm it in person within 48 hours, D135; email, Gemini, the seal certificate and the other keys need a second board member at High and give the board 24 hours' notice at Medium and Low). The off-site backup keys and Cloudflare R2's file store keys are replaced on the same page. First revoke the old key in the provider's own dashboard (Stripe, SMTP2Go, Google AI, USPS, the bank feed), then save the new one. The vendor document key is rotated on the same page (old keys stay as fallbacks).
- **Server-only secrets**: Admin → System administration → Rotate the Django secret key, Rotate the database passwords, Rotate the key-encryption key (`CREDENTIALS_KEK`), Replace the Cloudflare tunnel token (D136: a sysadmin asks, another board member approves, the server's agent makes the new value; never in chat or email). `AUDIT_HASH_KEY` is never rotated. A new Django secret key signs everyone out. Afterwards download a new recovery kit (System administration → Recovery kit). Only if the portal itself is down, the guided scripts in `infra/poc/` and `docs/runbook.md` do the same on the server.
- **End sessions and lock logins**: a person's sign-ins are ended by resetting their authenticators with the two-board-member reset (D58); for a login that must stop now, `python manage.py breakglass_lock_user --actor ... --reason ...` (audited); a role or seat that was misused: `breakglass_end_role` / the board's own pages. Rotating `DJANGO_SECRET_KEY` ends every session at once.
- **Disable a provider**: switch the feature off in Settings → Features (online payments, bank feeds, texts, push, bounce tracking, AI reading of forms), or remove the key on Keys and connections; the portal then refuses that path instead of using it.
- **Take the portal off the internet**: stop `cloudflared` on the server (`docker compose stop cloudflared`); the portal keeps running for the sysadmin on the VM console. Restart it with System administration → Restart the portal or `start-portal.sh`.
- **Restore from a backup**: Admin → System administration → Backups → Restore from a backup (D98: sysadmin, fresh second factor, `RESTORE` typed; the board is told before and after; a safety backup is taken first). Choose a backup point from before the damage; record which one. Note that a restore brings back the logins the backup held.
- **Malware**: the file stays blocked by the scan gate; rescan with `rescan_files`; check Sysadmin activity and the document's access history for who downloaded it.
- **Host**: Re-apply host security (System administration) restores the firewall and monitoring; for a suspected compromise of the VM itself, take it off the network at the Proxmox level, keep its disk for evidence, and build a new server as in `docs/disaster-recovery.md` (the one-command install, Restore from a recovery kit, then Restore from a backup).

## 6. Owners and other people

- Owners are told **only** through the board (the board contact decides with counsel): an announcement, an email from the board, or the official notices path with paper copies where owners chose paper (D44). The portal never emails owners about an incident by itself.
- Say what happened, what information was involved, what the association has done, what the owner should do (for example, watch for phishing that uses the association's name) and whom to contact. No technical details that would help an attacker.
- Providers: tell the provider (Stripe, SMTP2Go, Cloudflare, the bank-feed provider) when their service is involved; most have a security contact.
- Law enforcement: when counsel advises, or for theft of money.

## 7. Pennsylvania breach notification

Pennsylvania's Breach of Personal Information Notification Act, **73 P.S. § 2301 et seq.**, requires an entity that maintains computerized personal information of Pennsylvania residents to notify affected people after discovering a breach of the security of the system, without unreasonable delay (and, as amended, sets further duties, including notice to others in some cases). "Personal information" there means a person's name with, for example, a Social Security number, a driver's license or state ID number, or a financial account number with its access code, and, after the 2022 amendments, some medical and health-insurance information and a user name or email with its password or security question.

What this means for the portal:

- The portal is built not to hold the most sensitive of these: no card or bank account numbers (Stripe and the bank-feed provider hold them), no Social Security numbers (vendor W-9 tax ids are encrypted at rest under the vendor document key, D79), passwords stored only as hashes. A breach may still involve the W-9 store, sign-in credentials or the email addresses with passwords people reuse elsewhere.
- **Whenever personal information may be involved, the board contact consults counsel promptly** to decide whether the Act (or another state's law, for an owner who lives elsewhere) requires notice, to whom, how and by when. Do not decide alone that a breach is "not notifiable".
- Record the outcome as the incident's breach assessment when closing it: no personal information involved; personal information involved but counsel advised it is not a notifiable breach; or a notifiable breach with notices sent as counsel advised (and the notices as "Notice sent" entries).
- The time limits in the Act and the 2022/2024 amendments can change: counsel confirms the current text.

## 8. Recovery and closing

- Bring each service back and confirm it: System administration health checks and provider tests passing (D107), a test email, a payment check in Stripe's test mode on the POC.
- Watch for a recurrence for at least a week (the incident timeline on System administration, Sysadmin activity).
- **Close the incident with its review** on the incident's page: the cause, the post-incident review (what happened, what worked, what did not), follow-ups, and the breach assessment. The board and sysadmins are emailed.

## 9. Post-incident review

Within two weeks of closing a Severity 1 or 2 incident, the board meets (or the board contact and the sysadmin, for lower severities) and walks through the timeline without blame:

1. How was it found, and could the portal have found it sooner (a health check, a provider test, an alert)?
2. Which containment steps worked, which were slow or missing?
3. What changes in the portal, the server or this procedure? Each becomes a follow-up: a portal change goes into the next release (CLAUDE.md "Releases"); a change to this procedure is made here and noted in `docs/decisions.md`.
4. Was every legal duty met (section 7)?

## 10. Practice

Once a year, run one incident as an exercise on the POC with fictional data (for example: "the SMTP2Go key was posted publicly"), declared as Severity 4 with "Exercise" in the title, through containment and closing. It checks that the board and sysadmins can reach this document, the Incidents page and Keys and connections, and that the emails arrive.
