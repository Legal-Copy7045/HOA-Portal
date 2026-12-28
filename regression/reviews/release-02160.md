# Security review: release 0.216.0 (`main...claude/project-thread-2on77z`)

Pages that are only read ask the database for each thing once, with every automation on (D-SPEED-SHARED). No migration, permission, sign-in rule, address or dependency changed. No new approval.

Five independent read-only reviewers read the change on 2026-12-27: design, line by line, bugs, security claims and exposure. All 53 claims were marked held: 13 checked against the change, 29 at a few places in the code, 11 by a search only. This is a review of the change, not a full audit of the whole portal.

**Counts:** critical 0, high 0, medium 0, low 0, info 3.

## What they looked for

- **A decision on an older value:** what is remembered lives for one page read only. A form that is sent and the worker read afresh, and a write on the way drops it.
- **One person's data shown to another:** what is remembered is the same for every reader, or is kept under the home or record it belongs to. Roles stay on their own login.
- **Different figures:** the shared journal, recused homes, votes cast and invoice files are what is read one by one. `core/tests/test_page_reads.py` compares them.

## Fixed in 0.216.0

- **SIR-501 (info):** a docstring said three reads where there are four.
- **SEC-001, EXP-001, EXP-002 (info):** `core/request_cache.py` now says that some values belong to one home, record or login and are kept under it, and that a bulk update sends no signal. No page read was found that makes one to a value it shares.

## CodeRabbit (PR 820)

- **Minor, fixed:** a vote closed while the page was being drawn could offer a home its ballot again (the form was still refused). The homes that voted no longer depend on the vote's state.
- **Minor, fixed:** a home's statement is kept under the account it was read for, so a transfer during the page can't mix two accounts.
- **Minor, fixed:** the catalogue, release notes and decision say exactly what the tests hold.
- **Minor, not changed:** a home added to an ARC request in the moment My items is being worked out may still show a now recused reviewer the request's title until the next page. Every step on the request checks recusal afresh.

A second and a third round by fresh readers on those changes found nothing.

Nothing is left open.
