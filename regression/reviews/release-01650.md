# Security review: release 0.165.0 (`761ae904..claude/project-thread-0314p2`)

Release 0.165.0 adds AI drafts of motions and resolutions on the Board agenda, the printed emergency access sheet with its console sign-in override, and a wider contact details card on My profile.

The review ran on 2026-12-22. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.164.0; the codebase before it was audited for that release the same day. The claims reviewer checked the 17 claims the change could affect and the statements of the release notes. The stand-in review's design and logic passes ran beside them, and a second round covered the fixes; the record is `regression/reviews/stand-in/claude-project-thread-0314p2.json`.

**Counts (first round):** the three security reviewers found critical 0, high 0, medium 0, low 3, info 1; the stand-in passes added 1 medium and 9 low. bandit is clean; pip-audit reports nothing beyond the recorded exception. All 17 claims held. Two statements of the release notes did not: one was reworded, the other fixed in code.

**Limits:** the drafts were not tried with the real Gemini (MAN-1470), and a repair or new install from the printed sheet was not carried out on a real server (MAN-1471).

## Fixed in this release

- **SIR-501 (medium), SIR-502, SIR-503, SEC-002:** a motion with a blank could still reach a meeting through an accepted owner's topic, a tabled item, an edit that overlapped a send, or a blank without its closing bracket.
- **SIR-001:** after a private item was renamed, its old title stayed in the box and would have gone to the AI.
- **SIR-002, SIR-505, SIR-506, SEC-001:** the check of a draft let through some amounts in words, months, fractions, loose deadlines and lettered sections the board never gave. The release note now says what the check does and that a person still reads the draft.
- **SIR-507, BUG-001:** some resolution sentences came out garbled.
- **SIR-508:** more than four sysadmins pushed the emergency sheet onto a third side.
- **EXP-001:** the board's email about a console sign-in link now names the sysadmin the command was run as, and says that the name is typed, not checked.

## Second round

The second round read the fixes and the wider contact details card: critical 0, high 0, medium 1, low 8.

- **SIR-520 (medium), fixed:** an owner's topic already out for written consent was still offered for a meeting and could be put on its agenda. The item and the request are now read again under the lock.
- **SIR-020, SIR-522, SIR-523, SIR-524, fixed:** the draft check now sees "double the fee", "one dollar" and "for a year", and no longer takes "one" out of "twenty-one" or "half" out of "behalf".
- **SIR-526, fixed:** a change to a sysadmin the sheet does not name no longer asks for a new print.
- **SIR-527, fixed:** the chair is told at once when a tabled item goes back to the Board agenda because of a blank.

Left for the catch-up release, #495: SIR-504, SIR-521 and SIR-525, all low.

## Third round

The third round read the second round's fixes: critical 0, high 0, medium 1, low 8, all fixed.

- **SIR-540 (medium):** an owner's topic whose written consent had failed or lapsed could be put on a meeting but not voted on there.
- **SIR-043, SIR-541:** declining or withdrawing a topic now reads it again under the same lock as accepting it, so two answers at once never both count.
- **SIR-040, SIR-041, SIR-042, SIR-542, SIR-543, SIR-544:** more wordings of "one", "a year" and "double" in the draft check.

## Fourth round

Critical 0, high 0, medium 1, low 4, all fixed.

- **SIR-060 (medium):** declining, withdrawing or answering an owner's topic while its written consent was open left the consent running, so the board could still adopt it. The consent now ends with the topic, as it does when the board withdraws an item.
- **SIR-061, SIR-062:** a meeting's date in an item's note is the local date, and an agreed reply takes the same lock as the other answers.
- **SIR-063, SIR-064:** "double doors" is no longer taken for an amount, and "a year-end" no longer counts as a year the board gave.

## Fifth round

A closing pass over the fourth round's fixes found nothing.

## Later rounds

Two more passes read the fixes for guards the full local tests caught (the emergency sheet on the lists of PDFs and letters, and the service names given to web and the worker only) and the white link on the sign-in photo. They found nothing.
