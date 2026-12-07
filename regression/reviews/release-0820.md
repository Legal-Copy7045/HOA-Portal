# 0.82.0 security review and bug review

Diff-scoped review, 2026-12-07 (fresh Opus reviewer, read-only), of claude/integ-082: special assessment fixes (paper mailing on notice, Upcoming charges with autopay and credit), events (household RSVP for every owner and contact, ownership-type warning, no Cancel on Calendar cards, committees asking a home to bring something), sign-in methods on People with a CSV and "Encourage stronger sign-in" (D164 addendum), and Error reports for the sysadmin.

No high findings.

- R-1 (medium, fixed): Error reports stored the formatted log message, so a future log call with a name or phone number would have been kept and exported. Now only an event name is kept; anything else is "(message withheld)", grouped by call site; tested.
- R-2 (low, fixed): the "asked to bring" email for a person without a login went to every login in the home, including people who cannot see a committee-only event; now only those who can see it; tested.
- R-3 (low, fixed): the person named could still accept, change or decline an ask after selling the home (also through the own-line rule); both paths now require current ownership; tested.
- R-4 (low, fixed): the RSVP form told co-owners a login was suspended; one neutral reason "can't be answered for here"; tested; manual and docs updated.
- R-5 (low, fixed): the "moved to a passkey or app" count dropped people who also removed phone codes, and the switch-on time relied on a non-auto field; now from the audited switch-on and phone removals; tested.
- R-6 (low, fixed): a notice run whose worker died after recording the notice failed on resume without emailing; it now continues to deliver, and a notice from before the run is never sent again; tested.
- R-7 (info): the notice's paper count and the mailing's letters use two definitions of "paper"; the 0.83.0 communication layer replaces both with one.
- R-8 (info, fixed): error capture in the worker could block its loop up to 2 s per record; one writer thread per process with a bounded queue; tested.
- R-9 (info): the Ask a home form is a long select of homes, as the existing bring form is (D96); to the UI standards pass. Frames on Error reports show module paths on a sysadmin-only page.

Merge test failures fixed: the new bring assignment field classified for the masked copy; owner home query budget 73 (one query per page each from the assessment and bring changes, not per row); "special assessment" explained where it first appears on My account.

Also in this release: the Cloudflare tool reports Bot Fight Mode as a note in production instead of turning it on (owner 2026-12-07; it would need a script the portal's CSP blocks).

Checked and sound: the CSV and column are board-only and built from scoped querysets, formula-safe, audited by count; Error reports are sysadmin-only, export is a CSRF POST, frames carry file, line and function only, the purge keeps 7 days; ask, accept and decline are POST-only, 404 for events or homes out of scope; household RSVP answers only the actor's own households; Upcoming charges post nothing, integer cents, credit drawn down by date; the mailing is prepared once under a lock with the append-only notice record; stronger_signin is off by default, in the setup wizard and never blocks sign-in; new URLs are in the URL matrix.
