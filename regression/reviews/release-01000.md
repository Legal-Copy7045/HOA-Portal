# Security review: release 0.100.0 (`v0.99.0...claude/project-thread-i8q3e0`)

Release 0.100.0 is PR 136 (illustrated guides in Help, by role, with pictures retaken every release; owner 2026-12-12), plus the ARC member's menu switch fix. The review ran on 2026-12-12 with three independent read-only reviewers (bugs, claims, exposure) from `run.py brief` (full audit: 0.100 is a new minor version).

**Counts:** high 0, medium 0, low 4, info 3. 51 of 52 claims held before the fixes; CLM-041 (switched-off features 404) holds after them. bandit, pip-audit, gitleaks and the privacy guard are clean. The 46 pictures are of the fictional demo community and carry no metadata.

## Fixed in 0.100.0

- **SEC-001 / EXP-001 (low):** the guides stayed open when Help was switched off. They are now pages of the Help feature (`owner_help`). Test `test_the_guides_close_with_help`.
- **BUG-001 (low):** the guides' word check needed a DATABASE_URL in run.py's own process (the nightly walk sets none). It parses with a placeholder address it never connects to. Test `test_the_word_check_needs_no_database`.
- **BUG-002 (low):** `run.py guide-pictures` wrote and then deleted the walk's own secrets file. It now keeps its own (`guide-sessions-secrets.json`).
- **BUG-003 (low):** the manifest was stamped with the release even when picture or word checks failed. It is now saved only when every check passes.
- **EXP-003 (info):** `page_setup.py guide-scene` now runs only on a regression database (`hoa_reg…`).
- Also found while integrating: the guide scene (online payments and autopay switched on for the pay pictures) was never run; `run.py` now runs it before the pictures, in guide-pictures and in the walk's guide checks.

## Queued (docs/claude/roadmap.md)

- EXP-002 (info): `[[Label]]` inside a link's address would break the link's markup (guide text is repository-only).
- BUG-004 (info): the word check is a substring test and can pass on a renamed short label.
