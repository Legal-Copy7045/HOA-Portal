# Release 0.90.0 integration

Integration branch `claude/integ-0900`, from `df8be245` (0.89.0's integration head before its last fixes). Once `main` has v0.89.0 it is merged in first. Integrator: Opus. Rule 6 (merge as each branch lands): each branch is merged as it is handed back, then `run.py gate --guards` (from the guards branch on) and the branch's own areas' tests; the ci stage at the end of each batch, before the push.

Every builder branched from `df8be245`, so each branch is merged as-is (`git merge --no-ff`). IDs are issued above 0.89.0's highest (UNIT-21354, MAN-887), so the merge of `main` adds no clash.

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b090-guards` | `23dc8e88` | Scoping and safe-HTML inventories, `gate --guards`, upload progress, the app.js registry, C-7, E-6, dark-mode colors |

## 1. Guards (`claude/b090-guards`)

- Base `df8be245`; merged cleanly. No migration.
- IDs: the handback's 34 tests became UNIT-21355..21388 (same order); `core/tests/test_upload_progress_browser.py::test_app_js_sets_up_swapped_in_content_once_per_element`, which the handback left out, UNIT-21389. The four older `regression/tests/test_gate.py` tests keep UNIT-7048..7051. Manual checks MAN-888 (a refused upload on a phone) and MAN-889 (dark-mode taps on a phone) from the handback's two lines, in `regression/manual.yaml`.
- Catalogue `regression/catalogue/guards_090.yaml` (new; the handback suggested it), seven entries; listed in `catalogue_map.yaml` as `not_persona: tooling` (the review fixes C-7 and the scoped reads are tested per role in their own files).
- Changelog: five lines written from the branch's commits (none relayed).
- For the merge of `main` (0.89.0): `static/css/site.css`'s `tbody tr:hover` keeps this branch's `var(--row-hover)` inside `(hover: hover)`; `docs/claude/development.md` keeps one "Lean test passes" table.
- Not built (from the handback): the nightly walk has no dark-mode pass; proposed a phone pass with `colorScheme: 'dark'`, an axe color-contrast check and screenshots.
