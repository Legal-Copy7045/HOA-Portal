# Outside security review pack

For a human penetration tester before go-live. It builds on the earlier
reviews in `docs/security-review-2026-11.md` (internal review, the external
code review of 2026-11-26 and its fixes) and on the tester's guide to the
demo community in `docs/demo-test-guide.md`; it does not repeat them.

| File | What it is | Who fills it in |
|---|---|---|
| [01-scope-and-rules.md](01-scope-and-rules.md) | Scope and rules of engagement (a template to sign) | Board and tester |
| [02-architecture.md](02-architecture.md) | Architecture, trust boundaries and a data-flow diagram | Reference |
| [03-threat-model.md](03-threat-model.md) | STRIDE per boundary, mapped to controls, files and regression claims (`CLM-`) | Reference |
| [04-evidence.md](04-evidence.md) | Where each piece of evidence lives and how to make it again | Sysadmin before the test |
| [05-test-ideas.md](05-test-ideas.md) | High-value test ideas for this portal | Tester |
| [06-findings-template.md](06-findings-template.md) | Findings template and severity scale (the regression's) | Tester |

Rules for this pack:

- Fictional data only. No secrets, no real hostnames (the test server is
  written `portal-test.example.org`), no real names. Contacts are
  placeholders until the board fills them in on the signed copy, which is
  kept outside the repository.
- Keep it true to the code. Every file path and `CLM-` ID quoted here is
  checked by `core/tests/test_security_review_pack.py`. A change that moves
  a control updates the row here in the same pull request.
- Findings from the test go to the board through the template in file 06,
  then into the next release like a regression finding (CLAUDE.md "Run and
  test"); fixed findings are listed with their status in
  `docs/security-review-2026-11.md` (or its successor), never here.
