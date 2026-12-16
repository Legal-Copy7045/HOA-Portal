# Security policy

This is the code of a homeowners' association portal. It holds owners' contact details, accounts and payments, so we take reports seriously.

## Reporting a problem

Please report a vulnerability privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability** (GitHub's private vulnerability reporting). Only the maintainer sees the report.

Please do not open a public issue or pull request for a security problem, and do not include anyone's personal data in a report.

## What is in scope

- The code in this repository (the Django portal, its workflows and its set-up scripts).
- The latest release (the newest `v*` tag). Only the latest release gets fixes.

## Testing

Test against your own copy (`docker compose up` with the fictional demo data, see `README.md`), never against a running community's site. Do not try to reach real owners' data, send mail or texts, or overload any service.

## What to expect

We aim to reply within a week, tell you whether we can reproduce the problem, and fix confirmed problems in the next release. We are glad to credit you in the release notes if you would like.
