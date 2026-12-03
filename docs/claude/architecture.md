# Architecture rules

Moved from CLAUDE.md when it was cut to its essentials (D90): the same rules and reference, unchanged, read when a task touches this area. A rule here binds exactly as one in CLAUDE.md, which stays the source of truth (if a task conflicts with either, stop and ask).

## Architecture rules (non-negotiable)

1. Modular monolith. Apps: `accounts`, `community`, `audit`, `comms`, `documents`, `governance`, `arc`, `compliance`, `operations`, `ledger`, `payments`, `reports`. Apps call each other through service functions in `services.py`, never by importing another app's models for writes.
2. All configuration comes from environment variables (12-factor). No host-specific paths, hostnames, or secrets in code. Provide `.env.example`.
3. Portable by design: the same image must run on a Proxmox VM, a VPS, or a PaaS with only environment changes.
4. Single-tenant. No tenancy columns.
5. Anything financial, legal, or audit-related is append-only: ledger entries, ARC decisions, votes, audit events. Corrections are new reversing records, never edits or deletes. Enforce at the model layer (no update/delete paths), with a DB trigger, and by revoking UPDATE/DELETE/TRUNCATE from the runtime role (register the table with the append-only helper).
   Every append-only table is also sealed into a tamper-evident hash chain (D-CHAIN, `core/record_chain.py`) automatically; nothing to register. A migration that rewrites existing rows of an append-only table, or drops or renames one of its columns, breaks its chain: such a migration needs the owner's approval and a new chain run afterwards (`start_record_chain --reason restart`), announced to the board. Adding a column is fine (each seal records the columns it hashed).
   Never `SELECT ... FOR UPDATE` (or any row lock: `select_for_update()`, FOR NO KEY UPDATE, FOR SHARE, FOR KEY SHARE) an append-only table: PostgreSQL needs UPDATE privilege for a row lock, so the runtime role is refused (ProgrammingError on the live server, while the suite, run as the owner role, passes). To serialise work on an append-only row use `core.locks.lock(Model, pk)` inside `transaction.atomic()` (a `pg_advisory_xact_lock` keyed by the table's CRC32 and the pk, released at commit), then read the row again; keep row locks on mutable rows, with `of=("self",)` when the query joins an append-only table. `core/tests/test_no_row_locks_on_append_only.py` (a gate test) enforces it; `core/tests/test_app_role_operations.py` runs the affected operations as the runtime role.
6. Rules that come from the Declaration (review deadlines, required submittals, voting thresholds, fee amounts) are data/configuration, not hard-coded, and each carries a citation field (e.g. "Declaration §X.Y").
7. Money is integer cents. Never floats.
