# 0.81.0 security review and bug review

Diff-scoped review, 2026-12-07 (fresh Opus reviewer, read-only), of claude/integ-081: ARC permit rule "Sometimes needed" (b081-permit-sometimes) and the Our community page and home button (b081-our-community).

No high or medium findings.

- R-1 (low, fixed): docs/claude/governance.md and D172 did not name the new rule; both now say it is advice only and never a requirement.
- R-2 (low, fixed): "owner told to check" was not true for requests filed before a rule change or on paper; now "Permit sometimes needed (advice shown to the owner)".
- R-3 (low, fixed): votes and elections not yet open were skipped after the card's cut, so scheduled ones could hide one open now; filtered in the query before the cut; tested.
- R-4 (low, fixed): Book showed for anyone with `reservation.request` even with no lot to book for; now only where `bookable_lot_ids` has one; tested.
- R-5 (low, fixed): announcements the person hid on the dashboard showed here; excluded; tested.
- R-6 (low, fixed): with every card off or unreadable the page was an empty heading; it now says so; tested.
- R-7 (info): Message the committee shows in Preview as owner; the POST is refused by the preview's read-only rule (as on event pages).
- R-8 (info): the query-budget comment overstates (Committees reads per committee, as Board and committees does); budgets allow for it.
- R-9 (info): an unused `more` flag; the Neighbors count includes the viewer.

Checked and sound: "Sometimes" never enters `required`/`permit_gap`, so decide, deemed approval and the Required filter are unchanged; only `arc.configure` sets it, audited; migration is choices-only. Our community: `community.overview` for the community roles, former owners and sysadmin-only logins refused, anonymous to sign-in; every card gated by its page's permission and feature; Coming up reuses the Calendar's scoped rows (board-only stays hidden); no draft votes or surveys; announcements by audience; the directory count is shown only to those who may read the directory itself, with no names; Message the committee is a CSRF POST to the existing checked view; Clarity unmask on fixed wording only; everything escaped; `even_grid` mutates only per-request dicts.
