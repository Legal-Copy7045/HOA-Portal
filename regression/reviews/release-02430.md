# Security review: release 0.243.0

The portal can tell its provider's control portal once a day which version runs here, how many homes there are and how much was used (D-CONTROL-CHECKIN). Off until a sysadmin saves the address and the key. No migration, no dependency changed, no permission changed, nothing newly reachable without signing in.

Four fresh read-only reviewers read the change on 2027-01-01 (UTC): bugs, security claims, exposure, and the logic of the last state. **Counts:** critical 0, high 0, medium 1, low 12, info 4 (some found by two reviewers). All of it was found before the release and fixed.

## Fixed

- **Letters counted too low (medium):** letters mailed by DocuPost were reported as none. They now count once DocuPost settles them.
- **A slow answer held the worker (low):** the time limit was for each read, so a server that trickles its answer could hold one of the worker's two slots for about 45 minutes. The whole call is now cut after 30 seconds, and the outside heartbeat's after 20. Tried against a real TLS server that trickles, and one that never finishes its handshake.
- **Counts (low):** helper answers are questions, not calls to the AI; a certified board letter is two pieces; a letter the service canceled is not counted; a closed month is sent until it got through.
- **The page (low):** says that its test sends this month's real counts, starts clean when the address or key changes, and says so when nothing has gone out since.
- **Smaller (info):** an address ending in an empty "?" or "#" is refused; the manual and the security reference match what the code does.

## Left for the catch-up release (#867)

After the last fixes, CodeRabbit and two more fresh reviewers of just those fixes found low points only: canceled board letters still count as mailed, and a closed month can be sent or left out wrongly around a reconnection or a very long outage.

## Checked

- One way: only the answer's status code is looked at, and its body is never read. Whatever it answers, only the time of the check-in is written.
- The address must lead to a public server, is looked up once and pinned, and is called without a proxy or redirects. The saved key is never sent to a new address, and only the worker can open it.
- Only counts leave: no name, address, balance or message, and neither the key nor the address reaches a log or a message.
- bandit and pip-audit report nothing new.
