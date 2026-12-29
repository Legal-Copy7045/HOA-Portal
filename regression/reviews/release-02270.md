# Security review: release 0.227.0 (`main...claude/project-thread-vrqt2u`)

The Claude connector (D-CONNECTOR): board members may connect Claude to the portal, read only. Off by default; a second board member agrees to turn it on. Migration accounts 0027. New outside endpoints: the OAuth metadata, consent, token and revocation addresses and `/mcp`, all 404 while it is off. No dependency changed.

Five fresh read-only reviewers read the release's changes on 2026-12-29 (UTC): two passes (security; logic line by line), then bugs, security claims and exposure on the version joined with 0.226.0. **Counts:** critical 0, high 0, medium 0, low 18, info 4 (some found by more than one).

## Fixed

- Own matters: search gives a recused member only an architectural request's number and status; the board's follow-up date and a bankruptcy are not told to the person they are about.
- Contact details: calendar and meeting text is masked like the rest; text is masked before it is cut; numbers written with other dashes or spaces are masked.
- Ending connections: removing a passkey, signing out other devices, and signing everyone out end connections and unused codes; switching off can't be overtaken by a connection being made.
- A stranger's token requests no longer use up the members' allowance.
- The setup step names everything Claude can read; the token answer states its real remaining time.

## Second round

Two fresh readers checked those fixes: critical 0, high 0, medium 1, low 3 (the same two points found by both). Both are fixed with tests: hiding email addresses in a very long text without spaces could keep a web process busy for half a minute; a token request with a broken client ID got a server error instead of a refusal, and wasn't counted.

## Left for a later release (issue #422)

- Django's `changepassword` command, which only a server administrator can run, doesn't end Claude connections.
- When a board seat ends, the connection is refused at once but stays in the records until its next use.
- A sign-in code used twice is refused, but the connection first made with it stays open; the code can't be exchanged without its verifier.

## Checked

Redirects only to Claude's own callbacks, PKCE S256, a client ID bound to its member, a fresh passkey or authenticator check at consent, tokens kept as hashes and bound to this portal's `/mcp`, refresh reuse ends the connection, each tool's permission and scope checked on every call, audit by tool name and count only. The Cloudflare rules that let only Anthropic's addresses reach `/mcp` and the token addresses are live and match Anthropic's published list. Connecting a real Claude account was not tried: manual checks MAN-1400 and MAN-1401.
