# Review of 0.198.0 (2026-12-26)

Diff-scoped security review (bugs with the line-level logic pass, claims, exposure) of the board's first month, on 0.197.0. The change had its own review round before (`stand-in/claude-project-thread-2l9ow6.json`).

**Counts:** critical 0, high 0, medium 1, low 4, info 1. All 53 claims held. bandit found nothing; pip-audit nothing but the one accepted advisory.

## Fixed in this release

- **A vote changed to a denial** started on the review period's section, so the denial could have cited it without anyone choosing it (BUG-001, medium). Only a denial's own section is carried over.
- **Taking down a correction that was itself corrected** brought the first, wrong announcement back to owners' dashboards (BUG-002). When an earlier announcement does show again, the board is told (EXP-003).
- **Reviewers who disagree** are told to use an internal note, which the owner doesn't see, not "Messages (committee only)" (EXP-001).
- **Emails kept by the message hold** are marked when their announcement was taken down or corrected since (EXP-002).
- **The one-line reminder** to add a second way to sign in is one line on a phone too (BUG-003).

A second look at these fixes found 3 low points, all fixed too: longer chains of corrections, kept emails of announcements that were also mailed, and a denial's section on a vote changed to an approval.
