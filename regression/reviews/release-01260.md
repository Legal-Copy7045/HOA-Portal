# Security review: release 0.126.0 (`origin/main...claude/project-thread-fxh1eb`)

Release 0.126.0 (owner 2026-12-16/17): the catch-up release. One diff-scoped, read-only review of the whole branch diff (63 files: the release's own changes and the three branches it folds, PR 188 busy buttons, PR 190 email theme, PR 194 invoice wrap), run with the `security-review` skill by a fresh reviewer that had not written the code. bandit clean (one throwaway test value marked `nosec B106`); pip-audit found no known vulnerabilities.

**Counts:** high 0, medium 0, low 0, info 0.

## What the reviewer checked

- Email theme: no new `mark_safe`, `format_html` or `|safe`; link addresses still come only from the existing parser; `content_html` has one caller (the Annual Board Letter), already escaped.
- Heartbeat ping: certificate and host-name checks stay on (`ssl.create_default_context()`, `server_hostname`); connects only to addresses resolved once and checked public; no proxy; redirects blocked.
- Month close: a carried note applies only to `closed_unchanged`, needs the same item and amount, an earlier month and an accepted note; the amount is checked again in `_explain`.
- Closed figures: the per-request cache holds read-only data; the backfill runs only inside the month close, after its permission checks.
- Budget restatement: the refused form is re-checked with `create=False` (a write removed, none added).
- ARC permits help: every typed value is escaped in both branches.
- Recovery notice: wording only; permission, fresh-check and approval logic unchanged.
- Cross-origin headers: a tightening; the embedder policy is left off only on pages that load Clarity.
- Busy buttons: `textContent` and DOM building only.
- CI: the image reference is a fixed digest-pinned value; `PINS_ON_PC` only for this repository's own non-Dependabot branches; Postgres bound to 127.0.0.1.
- Server scripts: the `grep -q <<<"$(cmd)"` rewrites keep the same meaning.

## Not reviewed here

- The 2026-12-17 full check's SEC-002 (25 lot or person models not scoped) stays queued as its own release (roadmap.md).
