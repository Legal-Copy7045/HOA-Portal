# Security review: release 0.235.0 (`main...claude/project-thread-dh8f0j`)

The Claude connector reads the portal's own logs (`accounts/connector_logs.py`, D-CONNECTOR): Failed work with its error, the runs of jobs, server tasks with what they printed, and for a board member who is also a sysadmin the server's events, health checks and error reports. The Failed work page tells the whole board how often something failed. `core/log_clean.clean_line` and its copy in `infra/poc/update_log.py` take an optional width, with the same default. Read only. No migration, no new page, no dependency changed.

Two fresh read-only reviewers (security, asked to break the cleaning; line-level logic) read the release three times on 2026-12-30 (UTC), each time after the fixes of the round before. **Counts:** critical 0, high 0, medium 4 different points, the rest low or info. All are fixed with tests, before anything was released.

## Fixed

- **Names the server cut or changed (medium):** the server drops letters with an accent and cuts long lines, so part of a name, an address or a phone number could stay. A cut line loses an unsafe end, and a name on record is also known without its accented letters.
- **Rows the database quotes (medium):** a failed restore can print a person's record. It is left out whole, with its own line breaks, in a printed message too.
- **Scheduled jobs left out (medium):** the list stopped at 50 of 59 without saying so; it gives them all.
- **The right error for each failure:** by the very time it failed, a run cut off by a restart says so, and an error that may belong to another run of that hour is worded so.
- **Permissions:** the reason why work started from a page stopped needs that work's own permission.
- **The reason stays readable:** a row that was cut doesn't hide the server's next lines, and "the password could not be changed" keeps its words while a password never shows.
- **Counts:** a late run, a health check and a job's report are no failures; totals and days say what they cover.

The last fixes (rows that were cut, words about a password, runs cut off, daily counts, accents) were tested but not read by a further pair.

## Accepted

- The server's own words about its tasks, host names included, go to Anthropic when a board member asks.
- A name nobody has on record, a misspelling, or a last name quite alone that lost its accented letters can stay in a server's text.
- The database's harmless DETAIL lines are left out with the others.

## Checked

Each tool asks for a board seat and its page's permission before it reads; a board member without the sysadmin role gets no server events, health checks, error reports or job errors. Reading writes nothing: a request nobody answered only reads as over. The wider cleaning width weakens no caller, and the slowest of a dozen hostile 4,000-character lines took 0.1 s.
