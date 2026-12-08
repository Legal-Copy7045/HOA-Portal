# Coordinator handover for 0.86.0 (2026-12-08)

From the 0.84.0/0.85.0 coordinator (session_017GZi7sFS46mkN4qAXzcg9x, branch claude/festive-carson-c60uuq). Owner asked for a fresh coordinator every couple of releases. Read CLAUDE.md, docs/claude/roadmap.md (the "Release numbers from 2026-12-08" section and the owner decisions under it), docs/claude/development.md, then this.

## State
- main = v0.85.0 (PR #105, 7a295137, tag confirmed). #104 closed (gitleaks false positives in branch history; the allowlist is read from main only, so squash a branch whose history holds a false positive).
- Bruce timing: manual CI run 48095759085 on main (workflow_dispatch) measures the in-memory test database (.github/scripts/test_database.sh) against 25-26 min before. Report the test job times to the owner; the old coordinator may already have.
- Owner rules in force: two releases in flight at most; Sonnet only where quality holds; builders test only the areas they change (CI runs the whole suite); batch small fixes; draft PRs, mark ready, then push; merge own PR on green ci-result with the sha pinned; VERSION + CHANGELOG every merge; one Opus security review per release (read-only), findings fixed before merge, ask the owner only where CLAUDE.md says.
- PRs that change .github/workflows or pins run on GitHub's runners, not Bruce (EXP-001). Query budgets (core/tests/test_query_budget.py) can read +1/+2 in some shard orders: measure the page alone before and after (CaptureQueriesContext) before raising one.

## 0.86.0 contents
Built, on branches off older bases (rebase or merge onto main; renumber migrations past main's; reconcile regression ids at merge):
- claude/b085-one-inbox (D179; HANDBACK lists the b084 conflict and 48 test ids to renumber).
- claude/b085-compact-pdfs (feeb652; comms migration to renumber past 0046).
- claude/b085-phone-codes-eligibility (42929c4).
- claude/b085-friendly-wording (6d1d9b04): the 20 legal-notice rows wait for the owner's approval on the private artifact "Friendly wording: legal notices to approve" (https://claude.ai/artifact/TGmX8k1vyW9woNWHP2QfFD). Don't merge the legal rows until approved.
- claude/b085-color-schemes: being reworked by session_017GZi7uW7QYCUno96EvvsaR to the owner's final D182 (keep Light/Dark/System and High contrast, keep the per-site tab tint, drop the colored bar; Oak Green, Creek Blue, Slate, Teal, Walnut, Rose; per-site default: production Oak Green, test and dev Creek Blue; leaf logo/favicon/PWA icons per scheme; PDFs stay green).
To build (owner decisions 2026-12-08, in the roadmap):
- Requests private to the person who raised them; "Share with my household" tick box on the portal form (off by default); emailed requests private.
- Emailed staff replies post as replies everyone on the thread sees, only when the mail server's check passes and the sender is that staff member's known address (else held to confirm in the portal); thread emails to staff say replies are seen by all and internal notes are portal-only. The auditor still doesn't see internal notes.
- Other email (unknown sender to a topic address) can be moved by a reviewer to the topic it was sent to.
- One delivery choice per person for all communications (email = email for everything; statement_by_post folds in).
- My profile "Same as my home's address" offers every home of a two-home owner.
- hoa-* network isolation: checklist in infra/poc/README.md, runbook and the Setup guide's server step; install.sh checks from inside the VM (outside DNS answered by the gateway, 853 out refused, gateway pings, other gateway ports refused), warns and carries on (proposed to the owner; confirm). The rule list comes from the UniFi daily report session (cse_017GZi7rMkHEEsiVx8uTc6fC), which was asked to tighten hoa-prod's gateway-allow rule and send the final hoa-poc/hoa-prod rule list to the old coordinator; ask it again if it hasn't reached you. The owner's "UniFi daily health report" scheduled task now checks hoa-prod too.
- UI standards pass, wording sweep, documentation refresh (queued from 0.85.0's old plan); persona walks for the four 0.84.0 features still baselined (arc_neighbor_import_084, production_switch_178, sole_board_084, welcome_invite_084; BASELINE_MAX 4).
Then 0.87.0: Approval rules (claude/b086-approval-rules; needs rebase and core migration renumber; the owner's choices are pending on the private review page; docs/reviews/two-person-inventory-2026-12-08.md).

## Open owner questions
- Approve the 20 legal-notice wording changes (artifact above).
- Approval rules choices (before 0.87.0 only).
- Installer network check: warn and continue (proposed) or stop.
