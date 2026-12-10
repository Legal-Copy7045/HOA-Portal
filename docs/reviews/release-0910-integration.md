# Release 0.91.0 integration

Integration branch `claude/integ-0910`, from `ab599a5f` (`main` v0.90.0 plus the restored "Lean test passes" section). Integrator: Opus. Each branch is merged as it is handed back (`git merge --no-ff`), then `run.py gate --guards`, the branch's own apps and any list tests its change touches (URL matrix, host tasks, Approval rules); the ci stage at the end of each batch. The lean passes (`docs/claude/development.md`) bind: shellcheck-py and node Playwright installed first, every run with `-rs` (a skipped check is not a pass); before freeze one shuffled whole-suite run from zero plus the ci stage.

IDs are issued above 0.90.0's highest (UNIT-21733, SCN-6518, MAN-901).

| # | Branch | Head | What |
|---|---|---|---|
| 1 | `claude/b091-bulk` | `cc1da81f` | Bulk actions for low-risk board items (D203); C-6 scoping label guard |
| 2 | `claude/b091-yearly-summary` | | Yearly summary (D202) |
| 3 | `claude/b091-agenda-sources` | | Agenda sources (D204) |
| 4 | `claude/b091-insurance-fields` | | Insurance fields (D205) |
| 5 | `claude/b091-walk-flows` | | Walk flows (D201) |

## 1. Bulk actions (`claude/b091-bulk`, D203, C-6)

- Base `ab599a5f`; merged cleanly (`1ee80d5`). No migration.
- IDs: the handback's 37 tests became UNIT-21734..21770 in its order (`test_bulk_091.py`, then the C-6 tests in `test_scoping_inventory.py`; six parametrized keys the handback had cut at a space written in full from collection); the four URL-matrix cases `bulk_confirm` and `bulk_result` (owner A/B and anonymous), which the handback left out, UNIT-21771..21774. Persona scenarios SCN-6519..6527 (`bulk_091`), manual check MAN-902 ("bulk 091: check, confirm and send on a phone"), both as proposed. HANDBACK file removed.
- Catalogue `regression/catalogue/bulk_actions_091.yaml` (the branch's; two entries, D203 and C-6) matches all of them; the URL-matrix cases fall under the matrix's own entry.
- Changelog: two lines written from D203 and the branch (none relayed).
- Not ours to fix here: collecting the persona suite shows about fifty scenario cases on `main` with no ID yet (`finance`, `notices_people`, `owner_comms_083`, `variants_guard` parameter cases); the scenarios stage issues them on its next run as before. Bulk added none of them.

## Tests

Local Postgres 16 with CI's settings (`max_locks_per_transaction=512`, `max_connections=300`, no fsync), Python 3.13, the integrator's own database names (`hoa_integ0910*`), `PYTHONNOUSERSITE=1`; shellcheck-py 0.11.0 and node Playwright 1.63.0 installed before any run. `gate --guards` with 3 workers, run as `nobody` as CI does.

- Bulk, before IDs (`1ee80d5`): `gate --guards` 1 failed, 186 passed (`test_every_manual_check_has_an_id`: MAN-902 not yet issued; 430 s, the template migrated once).
- Bulk with IDs: `gate --guards` passed, 187 (54 s, the template kept).
