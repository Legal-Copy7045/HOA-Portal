# Backlog

Agreed but not yet scheduled. Each line says what was agreed and where it
came from; a line goes when its work ships (name the release in its
CHANGELOG section). Linked from `docs/claude/development.md`.

- Production server set-up for 1.0.0: a VPS behind the Cloudflare tunnel, with the POC kept as the demo and staging server. On the production host (owner, 2026-12-02): Cloudflare managed security rules, bot protection and a rate limit on the sign-in and code pages; noindex is not needed there (it is the real site), but the test site keeps Cloudflare Access.
- Simulation scenario packs still to build (owner, 2026-11-29; the first seven shipped in 0.54.0, with `--scenario` on `run.py --stage simulation` and the README line): go-live year as a pack (blank install in setup mode → wizard incl. governing documents → historic import → go-live → first year with agenda, year-end resolutions, e-signatures), financial stress (15–20% non-payment, reserve below minimum, wrong-month import), board disruption (resignations down to two, manager change, a board member's own home in collections — checks nothing becomes un-approvable), things breaking (email/SimpleFIN/scanner outages, restore mid-year, clock change, job backlog); and a scenario dropdown on the manual GitHub "Simulation" workflow. Never on the critical path: started after a release, results are information, a failure becomes a backlog item.
- Pin the server agent's public key for the worker (0.61.0 review EXP-001): the worker seals the Ubuntu Pro token only to an agent key whose fingerprint matches one web cannot write (in the worker's environment, written by the agent when it makes its key).
