# Release review: 0.183.0 (ARC denials, objections and texts)

The review ran on 2026-12-24. Three independent read-only reviewers (bugs, claims and exposure) worked from `run.py brief`, scoped to the change against 0.182.0, and a fourth made the line-level logic pass. Each of the three features had its own two-pass review while it was built. The record is `regression/reviews/stand-in/claude-project-thread-b6mbpg.json`.

**Counts of the release review:** critical 0, high 0, medium 0, low 12, info 1, each point counted once (three were found by two reviewers). All 53 claims held: 17 were read in depth and 36 spot-checked. bandit reports nothing; pip-audit reports nothing beyond the recorded exception.

The note on who emailed a paper ARC form (D-ARC-SENDER) joined after that review. It had its own two-pass review while it was built, and a further read-through with the release found nothing.

## Fixed in this release

- **SIR-501 (low):** an objection made online after a paper form was signed is named to the committee once the request is with it.
- **SIR-502 (low):** the objection notice, the queue mark and My items also show while a township permit is checked.
- **SIR-503 (low):** one scanned signature is recorded once, also when two people confirm it at the same moment.
- **SIR-504 (low):** a co-owner reads that an owner of the home sent the appeal, never "the board".
- **SIR-505 (low):** the button of the appeal email says "Read the appeal" when the vote is at a meeting.
- **SIR-506 (low):** the texting terms and the keys page name everyone who can get texts.
- **SIR-507 (low):** the manual check of the letters' codes covers a denial letter too (MAN-1640).
- **EXP-003 (low):** no urgent text goes to a login that is switched off.
- **SEC-001, EXP-004 (low):** only reviewers read the comment of an answer that a neighbor replaced.
- **SEC-002, BUG-003 (info):** the release notes say exactly what a recused board member does not get.

## The round on the final version (2026-12-25)

Two fresh reviewers read the release on 0.182.0's final version: 0 critical, high or medium, 2 low, 2 info. Three are fixed; SIR-603 (words) goes in 0.183.1.

- **SIR-001 (low):** a refused second confirmation of a scanned signature no longer moves its objection to another home.
- **SIR-601 (low):** the emails about a neighbor's answer say "before the request is decided", which also holds during an appeal.
- **SIR-602 (info):** a paper form with several neighbors passes the request on after its last row, so the rows' order changes nothing.
- **SIR-603 (info), 0.183.1:** the reminder rule's label and the setup manual still say texts are for owners only.

After the first CI run a third, short round read the fix for the photo converter on one test computer: nothing but SIR-751 (low, words, 0.183.1): the board manual's line on who can get texts.

## Left for later

- **EXP-001 (low), #637:** the buyer of a home is emailed the denial of the seller's request, without its reasons.
- **BUG-001 (low), #637:** a co-owner's clean paper form can end another co-owner's objection on paper before the neighbors are asked again.
- **EXP-002, BUG-002 (low), #623:** the cell number of a former manager or board member who never had a home is kept until the board decides how long.

## Not reviewed

A real text message service, a real mailbox and a printed letter's code: each needs a person (MAN-1640).
