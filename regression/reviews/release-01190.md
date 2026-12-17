# Security review: release 0.119.0 (`b98471f..claude/project-thread-17tpm7`)

Release 0.119.0 (owner 2026-12-16): production on oakcreekhoa.com. The Cloudflare edge plan matches the live zone (old address 301, challenge hosts, SSL strict, `.php` probes, leaked-password challenge, AI crawlers, script monitoring); the guided address change `infra/poc/set-portal-address.sh`; allauth button overrides and the passkey list. Three independent read-only reviewers (bugs; security claims; exposure) on the release diff. bandit: 0 issues; pip-audit: no known vulnerabilities; privacy guard clean; all 52 claims held.

**Counts:** high 0, medium 0, low 5, info 4.

## Fixed in 0.119.0

- **BUG-001 (low):** a failed first recreate stopped the script with the new address in `.env` and its secret-holding copy on disk. A failed recreate now rolls back like a site that does not answer, and the copy is shredded on every exit (EXIT trap). Test `test_every_way_out_rolls_back_and_shreds_the_backup`.
- **BUG-002 (low):** the container health check cannot see the tunnel or DNS. The script first checks `https://<new>/healthz` through Cloudflare (200, or 400 while the old address is the allowed one) and asks before going on otherwise. Test `test_it_checks_the_new_address_reaches_the_portal_through_the_edge_first`.
- **BUG-003 (low, not verified against the API):** the AI crawler PUT now sends every other writable bot setting back as read (`BOT_KEPT`). Test `test_the_ai_crawler_put_sends_every_other_setting_back_as_read`.
- **BUG-004 (info):** `--challenge-host` needs `--country-allow`. Test `test_a_challenge_host_needs_the_country_check`.
- **BUG-005 (info):** the wizard's address line no longer claims the extra hosts are redirected.
- **SEC-001 (info):** CLM-035 reworded: production's apex is open with the portal's sign-in as the front door, `/ops/` behind Access (D156 addendum).

## Accepted

- **EXP-001 (low):** while the old address stays in `DJANGO_ALLOWED_HOSTS`, only the edge redirect keeps `/ops/` on it from being served without Access. The script now tells the sysadmin to run it again without the old address once the redirect is live; documented in deployment.md. Recommended to the owner for the live server.
- **EXP-002 (low):** the production run puts the dev host in the country challenge only, and any run on a zone rewrites the zone's `hoa-portal:` rules, so a dev-only run on the production zone would narrow them. Documented: run the zone's one production command.
- **EXP-003 (info):** no open redirect (fixed target host), host header, CSRF origin or secret-on-command-line problem.

Findings JSON: regression/out/findings/ (bugs.json, claims.json, exposure.json).
