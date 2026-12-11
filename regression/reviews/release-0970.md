# Security review: release 0.97.0 (`v0.96.0...claude/project-thread-i8q3e0`)

Release 0.97.0 is PR 130, test-system automatic release installs (D-AUTOINSTALL): the switch Install new releases automatically on System status and Server tasks, the agent's `auto_install_request`, core migration 0046, and the test box refresh keeping the switch.

The review ran on 2026-12-11. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (delta audit since 3f3990c25, 30 files; 11 of 52 claims in scope).

**Counts:** high 0, medium 0, low 4, info 4. All 11 claims held; bandit and pip-audit are clean. No path lets the production site install by itself: the web refuses and hides the switch off `DEPLOYMENT_STAGE=poc` (audited), a value carried over counts as off, and the agent reads the stage from the server's own `.env` and, anywhere but `poc`, turns the switch off and cancels a waiting automatic request before it reads the install state. The host takes no ref or command from the database: the install picks the newest `v*` tag on origin/main itself, and values read back are reduced to digits, dots, t/f or hex.

## Fixed in 0.97.0

- **BUG-001 (low):** the agent recorded the release from the last check as tried, but update-portal.sh fetches again and installs the newest tag then; a newer tag that failed would be asked for again. Fix: after the install's own check, the release it went for is recorded as tried. Test `test_a_newer_release_tried_by_the_install_is_recorded_as_tried`.
- **BUG-002 (low):** switching off did not cancel an automatic request already waiting, so it installed a minute later. Fix: the web cancels it with the switch, and the agent cancels a waiting automatic request whose switch is off. Tests `test_switching_off_cancels_an_automatic_install_still_waiting`, `test_switching_off_cancels_a_waiting_automatic_request`.
- **BUG-003 (low):** releases under 15 minutes apart did not reliably install as one (owner's rule); a check between two tags installed both. Fix: a release is asked for only once its tag commit is 15 minutes old (`lib.sh` `release_settled`). Test `test_a_release_is_asked_for_only_after_fifteen_quiet_minutes`.
- **BUG-004 (low):** a test box refresh that stopped after the load lost the box's switch (the copy's value is off, and a re-run read that). Fix: the values are saved in a root-only file until they are back. Test `test_a_refresh_that_stops_keeps_the_switch_for_its_re_run`.

## Accepted or for the owner

- **EXP-003 (info):** accepted trade-off (D-AUTOINSTALL): on a test system a release installs with nobody reading its notes first; branch protection and the required `ci-result` check on main are the gates.
- **SEC-001 (info):** the switch has no Approval rules row and asks for no fresh check, while Use preview has both. D-AUTOINSTALL chose no fresh check; put to the owner on 2026-12-11.
- **EXP-001, EXP-002 (info):** the checks above, recorded as held.
