# Findings template and severity scale

The scale and fields are the regression's (`regression/schemas/findings.schema.json`,
`regression/report.py`), so a tester's findings sit beside the regression's
in one list and go into the next release the same way.

## Severity scale

| Severity | Meaning in this portal | Examples | Report |
|---|---|---|---|
| critical | Someone outside the association, or any signed-in person, can take over accounts or the server, move money, or read many homes' personal data, with no unusual access | Remote code execution; sign-in without the second factor; reading every home's statements | Same day by phone, then in writing |
| high | Someone can take over an account, decide or approve something they must not, or move money with one person where two are required | Self-approval of a two-person step; one home's records from another home's login; recovery that skips the wait | Same day |
| medium | Data shown to the wrong person, records that could be quietly wrong, a control that fails open, or an attacker can block the site or sign-in for others | A former owner seeing a later record; a rate limit bypass that locks others out; an audit event carrying personal data | In the report |
| low | Defence in depth, or needs unusual access (a sysadmin, the server, a stolen device and more) | A missing header on one response; a verbose error with no data | In the report |
| info | An observation or a hardening idea, no exploit | A setting that could be stricter | In the report |

Rate by impact on this community (44 homes, real money, legal records), then
by how easy it is; say both in the finding. These map to the incident levels
in `docs/incident-response.md` only if real data is involved (it should not
be on the test server).

## One finding

Copy this block per finding. IDs: `PT-001`, `PT-002` and so on.

```markdown
### PT-001: <one-line title>

- Severity: critical | high | medium | low | info
- Area: sign-in | authorization | money | uploads | server tasks | keys | vendor onboarding | headers | other
- Boundary: TB1..TB8 (docs/security-review/02-architecture.md)
- Claim affected: CLM-0xx (regression/claims.yaml), or "none"
- Release and date tested: v<VERSION>, <date>
- Role(s) used: <persona(s) from 01-scope-and-rules.md section 5>
- Where: <page name and URL path on portal-test.example.org, or file and line at the tested tag>
- Verified: yes (reproduced) | no (from the code only)

Description: what is wrong, in plain words.

Steps to reproduce:
1. ...
2. ...

Expected: what the control should have done.
Actual: what happened (status codes, the record created, the page shown).

Impact: who could do this to whom, and what they gain.

Evidence: request and response excerpts with cookies, tokens and any data
that is not fictional removed.

Recommendation: the fix you suggest, if any.
```

## Report summary

At the top of the report:

| Severity | Count |
|---|---|
| critical | |
| high | |
| medium | |
| low | |
| info | |

Then: the release tested, the dates, the roles used, what was not tested
and why, and any real data seen (section 7 of the rules: describe only where
and what kind).

## After the report

The technical contact records each finding as a regression finding (the
fields above match `findings.schema.json`: `id`, `severity`, `area`,
`title`, `file`, `line`, `description`, `scenario`, `recommendation`,
`verified`). Every finding with a clear fix goes into the next release; the
board is asked only when a fix is uncertain, weakens security, or changes a
legal or governance rule. Fixed findings and their status are listed in
`docs/security-review-2026-11.md` (or its successor), and a claim a finding
broke gets its code paths in `regression/claims.yaml` checked again.
