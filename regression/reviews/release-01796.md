# Security review: release 0.179.6 (`077d3851..claude/project-thread-qmfzfg`)

Release 0.179.6 is catch-up part 38: ended pay codes, own-matter papers, and what the reviews of 0.177 to 0.179.5 left.

The review ran on 2026-12-24. Independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.179.5; the whole codebase was audited for 0.178.0 the same day. A line-level logic pass ran beside them. The part had its own three rounds while it was built (`regression/reviews/stand-in/part38.json`). The record is `regression/reviews/stand-in/claude-project-thread-qmfzfg.json`.

**Counts:** critical 0, high 0, medium 3, low 10, each point counted once. 30 of the 32 claims this change can affect held; own matters (CLM-015, CLM-016) did not in the board packet and in a waiting disposal, and do now.

## Fixed in this release

- **SEC-001, EXP-001 (medium):** a board packet handed a member papers the library withholds from them when the paper was on another meeting's item. Their own copy leaves them out now, whoever builds the packet.
- **BUG-001, SEC-004, SIR-501 (medium):** a file store that was away for a moment blocked certified minutes for 30 days.
- **BUG-004, SEC-002 (low):** the packet's records retention item named records withheld from a reader.
- **BUG-003 (low):** the signed copy of a withheld record could still be proposed for disposal by the member it is about.
- **SEC-003 (low):** a disposal waiting out its notice went ahead after the record became the proposer's own matter.
- **BUG-002, SIR-502 (low):** looking up one unconfirmed statement marked a mailing mailed of which nothing went.
- **SIR-503 (low):** the backup list was told a turn had ended on its last day.
- **SIR-504 (low):** publishing the agenda again gave an error page while the file store was away.
- **EXP-002 (low), first part:** the scan reader also stops a program whose first thread has ended.

A second look at those fixes found six more low points, five fixed whole: the manager counts as a reader of the packet (SIR-602, SIR-652), a member's copy speaks of withheld draft minutes the same way throughout (SIR-653) and is made again when it lists a paper withheld since (SIR-651), and the page of a mailing DocuPost refused says which letters to print (SIR-601, SIR-654).

The release was then rebuilt on 0.179.5 and reviewed again by two fresh reviewers. They found one more medium point and three low ones, all fixed:

- **SIR-701, SIR-705 (medium):** the manager's own private item kept its words in their copy of the board packet, and its vote record and minutes were not closed to them. The manager is now treated as any other reader.
- **SIR-702 (low):** the question on an unconfirmed letter of a notice said the mailing stays open, though the last letter marks it mailed.
- **SIR-703 (low):** a new common area with a renamed one's old name showed the other's past inspections.
- **SIR-704 (low):** a paper added while editing an agenda item did not make a member's packet copy again.

## Left for the catch-up releases

- **EXP-002, second part (low):** a program that already took over the scan reader can put off the clean-up by holding the reader's socket open. The container has no network or keys.
- **SIR-651, second part (low):** a board packet of another meeting, built before a paper became withheld, still names that paper's title in the member's copy until it is built again.

## Not reviewed

The scan reader's container ran only in tests, not on a real server.
