# Security review: release 0.153.0 (`v0.151.0...claude/project-thread-ni6ni2`)

Release 0.153.0 folds the meetings and amendment voting fixes (any meeting runs live, the guided amendment form, the easier changes booklet and voting page, Word it as a motion, joining online opens the video link) and reading scanned governing documents twice (OCRmyPDF/Tesseract and Gemini) with the board checking the lines where they disagree.

The review ran on 2026-12-21. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief` (full audit: 0.153 is a new minor version), scoped to `v0.151.0..HEAD` and the paths it calls. The stand-in review (two passes) ran beside it; its record is `regression/reviews/stand-in/claude-project-thread-ni6ni2.json`.

**Counts (all reviewers):** high 0, medium 5, low 11, info 2. All 52 claims held. bandit and pip-audit are clean.

## Fixed in this release

- **SIR-501 (medium):** a library refresh already waiting made `defer()` raise inside the worker, turning a finished reading into a failure (and a 500 on a line check). The refresh is now deferred in its own transaction and a waiting one is fine; a failure never overwrites a finished reading.
- **SIR-001 / SIR-502 / BUG-002 (medium):** a long reading was marked stale while still running and a second reading started; the late finish turned FAILED back into DONE. The stale limit is now above the longest run (4 hours), `queue()` takes a row lock on the scan, and a reading that was ended stores nothing.
- **SIR-503 (medium):** owners' meeting minutes listed only QR arrivals as Also present; they now list everyone the attendance log has, as the quorum line counts.
- **BUG-001 (low):** a phone number ending like a year (2019) kept its last digits past the scrub on the way to the AI; phones and emails are now removed first.
- **SIR-003 (low):** files over 300 pages are refused before OCR.
- **SIR-507 (low):** a pypdf error while splitting the file for the second reading keeps the first reading (read once).
- **SIR-509 (low):** the motion prompt names the placeholder actually used.

## Stand-in rounds 2 and 3 (on the fixes)

- **SIR-101 / SIR-601 (high, caught before push):** the first race fix row-locked the scan's append-only `DocumentVersion`, which the runtime role may not lock (D8). Replaced by an advisory lock (`core.locks.lock`), with a test that queues and reads a scan as the runtime role.
- **SIR-602, SIR-603, SIR-604 (low):** fixed (longer stale limit; a length refusal is not retried by the sweep; no outcome recorded for a reading ended meanwhile).
- **SIR-201, SIR-701 (low):** to issue #433.

## Catch-up (pre-production rule: edge cases, not blocking)

- Issue #432 (catch-up, security; cleared before 1.0.0): **EXP-001 (medium)** OCR and Ghostscript run in the worker that holds the key-encryption key (insider-filed file plus an unpatched Ghostscript escape); **EXP-002 (medium, unverified)** OCR scratch space in the worker's in-memory `/tmp` under its 512 MB limit; **EXP-003 (info)** the image ships the OCR packages to web too.
- Issue #433: **SIR-002, SIR-504, SIR-505, SIR-506, SIR-508 (low)** and **SEC-001 (info)**.
