# Handback: B084, the emailed invitation is the welcome letter

Branch `claude/b084-welcome-invite` (from `main` at 3b2126a, 0.83.0). No pull request. VERSION and CHANGELOG are **not** bumped (left for the release integrator); a proposed entry is below.

## What changed

- **`accounts/invite_email.py`** (new): `owner_home(person)` (first active ownership by start date, `system_access` with a reason), `compose(...)` and `message(...)`. For an owner of record the email's subject and body are `welcome_letter.rendered(person, lot, signup=<marker>)`; the marker becomes the plain link plus one small line ("This link works once and expires on <date>. You'll choose a password, then a second way to prove it's you."). A wording that doesn't start with "Dear ..." gets "Dear <name>," first (same as the after-sale email). Anyone with no home of record gets the neutral `accounts/email/invitation.txt` (reworded, friendly, "your account"). Mail kind `account` (the account footer).
- **`accounts/services.send_invitation_email`**: the first invitation sends `invite_email.message(...)` inside `signin_mail()`. The reminder path, token minting and hashing, and `invite.sent` (ids only) are unchanged. The token is never logged or audited.
- **`core/email_html`** (the existing branded layout, logo and footer, not a new one): `render_html(..., buttons={url: label}, small=(text,))`. `add_html` reads the `portal_buttons` and `portal_small` attributes off the message. `templates/email/base.html` gives the button its label (the default is still "Open the link"), keeps the table-based button, and adds a `small` paragraph style.
- **`community/welcome_letter`**: a new placeholder `signup` ("Where the sign-up button goes in an emailed invitation"). `DEFAULT_BODY` has "You can now set up your Homeowner Account on our portal:\n\n{signup}" before the closing paragraph. `rendered(..., signup="")` leaves `{signup}` out, and a lead-in paragraph ending in ":" just before it goes too, so the printed letter, the after-sale email and the Welcome page have neither. With `signup` set and no `{signup}` in the wording, the sign-up lead and link go before the last paragraph (before the inbox-topics line). The `{signup}` token is also dropped from the subject. The board's **Preview as PDF** shows `[In the emailed invitation, the "Create your Account" button goes here.]` in its place.
- **Welcome page**: unchanged (it still shows the letter, without `{signup}`). The email's "the Welcome page has the letter" line is gone (`welcome_waiting` removed).
- **Roll-out "Send invitations" preview**: shows the letter with sample details ("Dear Pat Example", "1 Example Lane"), and the note under it explains that each owner gets their own details.
- **Letters and certificates**: `{signup}` is listed with its help (it comes from `PLACEHOLDERS`), and the intro line now says the letter is the emailed invitation itself.
- **Docs**: a D157 amendment (2026-12-08) in `docs/decisions.md` with the trade-off; `docs/claude/security.md` (invitations, welcome letter); `docs/manual/board.md`, `finance.md`, `owners.md`.

## Tests run (local Postgres 16, `-n 4`)

- `python3 regression/run.py --stage ci`: 14 pass, 0 fail.
- `pytest accounts/tests/test_invite_welcome_email.py community/tests/test_welcome_letter.py community/tests/test_transfer_flow.py core/tests/test_email_html.py`: 117 passed.
- `pytest accounts/ community/ comms/ core/tests/test_email_html.py core/tests/test_url_matrix.py`: see the result line at the end of this file.

Tests updated to the new rule: `accounts/tests/test_invitations.py::test_only_the_token_hash_is_stored_and_the_email_is_the_welcome_letter` (renamed, keeps UNIT-295), `community/tests/test_welcome_letter.py::test_the_emailed_invitation_is_the_letter_with_the_sign_up_button` (renamed, keeps UNIT-8935), and the transfer-flow happy path (Avery's invitation now names Avery and the home and never the seller, and carries the button).

## Regression IDs (committed in `regression/ids/`)

- UNIT-18776 to UNIT-18789: `accounts/tests/test_invite_welcome_email.py`. Covers name, home, dues and one link in the text; one button href in the HTML; a wording without `{signup}`; `{signup}` in the middle of a letter; a non-owner gets the neutral invitation; a former owner gets no letter; the reminder is unchanged; owner A's invitation never names owner B's home; several homes use the first by start date; `<b>` in a name is escaped in the HTML; no token or personal data in the audit or logs; the after-sale email has no link; the roll-out preview; the expiry date.
- UNIT-18790 to UNIT-18793: `community/tests/test_welcome_letter.py`. Covers `{signup}` being known and left out off the email, the printed letter having no signup text, the board preview marking the button, and the letters page listing `{signup}`.
- MAN-639 "welcome letter invitation on a phone" (`regression/manual.yaml`): open the email on a phone mail app and one desktop program, check the wording, tap the button.
- Catalogue: `regression/catalogue/welcome_invite_084.yaml` (3 features, since 0.84.0).

## Notes for review

- "The link exactly once in each part": the text part has it once. In the HTML part the button's `href` appears once, but the shared base template still prints the address as copyable text under every button ("If the button does not work, copy this address..."), as all branded emails do. I kept that for phones whose mail apps block buttons. Say if the owner wants it dropped for this email.
- When dues aren't set, the default letter reads "a monthly assessment of set by the board" (existing `values()` behavior, not changed here).
- A board's own wording that puts text before `{signup}` in the same paragraph keeps that text in the email. Off the email, that text is dropped when it ends with ":".

## Proposed CHANGELOG entry (0.84.0, MINOR)

- The emailed invitation is now the welcome letter (owner 2026-12-08, D157 amended): an owner of record gets the board's letter with their name, home and dues, and a "Create your Account" button where the new `{signup}` placeholder is (or before the last paragraph). People with no home get a short invitation. The reminder is unchanged. The printed letter, the after-sale email and the Welcome page leave `{signup}` out. The board's preview PDF shows where the button goes.
