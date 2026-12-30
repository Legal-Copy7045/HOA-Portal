# Security review: release 0.232.0 (`main...claude/project-thread-dh8f0j`)

The Claude connector gives lot numbers in place of owners', tenants' and former owners' names and of home addresses, in every tool and in typed text (`accounts/connector_names.py`, D-CONNECTOR-NAMES), links each row about a home to that home, and reads more: the financial statements, the budget, the reserves, vendors, one meeting, votes, one home and the governing rules (`accounts/connector_records.py`). Read only, board members only. No migration, no new page, no dependency changed.

Two fresh read-only reviewers (security, asked to break the masking; line-level logic) read the release on 2026-12-29 (UTC). **Counts, first round:** critical 0, high 2, medium 7, low 19. All are fixed, before anything was released.

## Fixed

- **Search as an oracle (high):** a query overlapping a name ("es fence") answered with the lot number, so a last name could be spelled out. A record is now listed only when the words show outside every name, address, email address and phone number.
- **Deed wording (high):** "Living Trust dated ...", "Co-Trustee" or "(deceased)" hid the real last name from the mask. Names on a deed are now taken apart.
- **More forms of a name:** company owners, joined and split names, letters written as one, file names, two-letter names, and addresses with the number behind or apart.
- **Own matters:** when a member sat out a vote on their own matter, no voter is named.
- **Speed:** one question about the governing rules read the settings over 600 times; each is read once now.
- **Figures:** the statements, budget, reserves and votes give the same notes and totals as their pages.

## Second round

Two fresh readers checked the fixes: critical 0, high 0, medium 7, low 8. Fixed with tests, apart from the limits below.

- An email sender's display name no longer changes vendors' names or ordinary words; a vendor's contact person is left out of the search.
- Ordinary sentences ("a pool", "will price", "In 2026 ... Way was paved") stay as they are.
- The portal's own pages and help are found by their hidden words again.

## Last look

One more fresh reader read the second round's fixes: critical 0, high 0, medium 2, low 4. All are fixed with tests, apart from the limits below.

- The search could confirm a name or email address that the board typed in the questions and answers or the community rules (medium): both now follow the same rule as every record.
- A vendor's contact person with a single name still showed in the search (medium): a vendor's row now shows its services alone.
- An address with its number behind is found after a year or an item number, and everyday words are taken as a name after Mr. or Mrs. and in file names.

## The code joined with 0.231.0

Two fresh readers read the final code (a9d670acf): critical 0, high 0, medium 1, low 2, info 1, all fixed with tests: a street named just before a home's address hid that address from the mask (medium), "miss a day" was read as a title and a name, a count after a street named a home, and the how-to now says lot numbers come in place of names.

Two more fresh readers read those fixes (d7ac25cfe): the same two points from each, 1 medium and 1 low, both fixed with tests. A number between two streets was always given to the second one, which could leave the first home's address in the text (medium); lower-case titles and file names were no longer read as names (low). The fix was tried on 5,625 pairs of made-up addresses in every form: nothing left in the text, no wrong home.

## Accepted

A misspelling, a nickname, somebody not on record, a house number without its street, an address written in an unusual way, and a name made of everyday words can still get through in typed text. A number or date just before a street can be taken for its house number. The connector's page and the manual say so. Only board members connect, and they see all of it in the portal.

## Checked

Every tool asks for a board seat and its page's permission before it reads. Own matters are withheld as on the pages. An open vote gives no count, a closed one never says who. No contact, bank or tax details are given.

The outside review of the pull request (CodeRabbit, 2026-12-30 UTC) found 6 more points: 2 medium, 4 low, all fixed with tests. An owner's company whose name begins with a vendor's name was shown (medium); a draft owners' vote showed to a member who may not manage votes (medium); two streets that share a name could give each other's lot number; a word in a cut-off end of a snippet confirmed a result; the search named an area with more results after leaving some out; the manual renewal check now covers both cases. Two fresh readers read those fixes (cec8d0b41): 5 low points, two of them the same, all fixed with tests: owners' companies named after a street or a vendor, and a number the named street doesn't have.

Two more fresh readers read those fixes (09e16725c): 3 medium and 3 low, the same three or four cases from both, all fixed with tests: beside an owner's company named after a street, a home's address could read as the company owner's lot or stay in the text (medium), and the company showed when only its LLC was left out (low). 124,320 made-up combinations of companies, streets and house numbers were tried as well: nothing left in the text, no wrong lot.

A last pair of fresh readers read the final code: 1 medium and 4 low, mostly older, all fixed with tests: an owner called "Elm Lane Trust" on record hid the address in "3 Elm Lane, trust the vendor" from the mask (medium); "L.L.C." with dots, a company with a longer name at a home's address, and "Elm Lane #3" before another street's name (low). The combinations were tried again after these fixes; no reader read them again.
