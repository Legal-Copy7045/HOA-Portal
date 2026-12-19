# Security review: release 0.142.0 (`v0.141.0..claude/project-thread-vza9nf`)

Release 0.142.0 folds the owner setup wizard with passwordless sign-up, one letter per home and co-owner invitations (PR 286, accounts 0020, community 0061), the setup default-box overlap fix and 0 = no per-person question limit (PR 287), the signed copy of each online amendment ballot (PR 288, governance 0055) and our own review in Aikido's place (PR 289, D-STAND-IN). Stand-in reviewer first, then three fresh reviewers (bugs, claims, exposure); bandit and pip-audit clean; claims 51 of 52 held, CLM-009 restated (below).

**Counts:** high 0, medium 4 (3 fixed, 1 insider-only queued), low 11, info 2.

## Fixed

- EXP-001 (medium, with stand-in SIR-001's escalation part): an owner's typed co-owner address could make the login of a person holding a board seat, office or role, or another home. A typed address is refused for such a person (they ask the board instead), and a shared home letter never offers a seat, office or role holder on "Which owner are you?". Tests `test_a_typed_address_never_makes_a_login_with_a_role_or_another_home`, `test_which_owner_are_you_never_offers_an_owner_with_a_role`.
- BUG-001 (medium): a co-owner who joined after the home's first answers could open a later signed copy that prints them. `amendment_copies.may_open`: a copy opens only for an owner on the deed through every answer of the home it can print (the owner who voted keeps theirs). Test `test_a_co_owner_who_joins_later_never_sees_how_the_home_voted_before`.
- EXP-003 (low): household and view-only contacts could open copies; `may_open` needs ownership on the deed.
- EXP-002 (medium): the stand-in merge check treated docker-compose files, `.dockerignore`, `docker/` and the security allowlists as non-code. They count as code; test extended.
- SEC-001 (low): CLM-009 names both owner-approved exceptions (D-OWNER-SETUP).

## Queued for catch-up

- #294: SIR-001 rest (insider-only: someone in the household with the letter or co-owner rights can still set up a plain co-owner's login at their own address; the owner chose these behaviours), SIR-002, SIR-003.
- #295: BUG-002 to BUG-007, SEC-002, SEC-003, EXP-004, and multi-home owners on shared letters.

## Stand-in rounds 2 and 3 (after the fixes)

- SIR-004 (medium, fixed): a home letter down to its last open owner, who holds a seat, office or role while the home has other owners, is refused (`home_signup.shared_with_a_role`). Test `test_a_letter_down_to_one_owner_with_a_role_is_refused`.
- SIR-006 (medium, fixed): the co-owner and home-letter checks are repeated in `accept_invitation` under the lock (shared home, seat, office, role, other homes). Test `test_a_co_owner_link_is_checked_again_when_accepted`.
- EXP-001 remainder (multi-home owner on a shared letter, insider-only), SIR-005 and SIR-007 (low): #295.
