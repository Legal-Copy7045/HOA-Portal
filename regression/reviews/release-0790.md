# 0.79.0 security review and bug review

Diff-scoped review, 2026-12-06 (fresh Opus reviewer, read-only), of claude/integ-079 (b079-clarity-mask): Clarity's "Show the portal's own wording" masking mode and `infra/cloudflare/apply.py --static-bypass`. 72 tests passed before the fixes.

No high or medium findings: every unmasked element wraps fixed wording only (menus, section titles, the Board/Owner words, fixed dashboard/event/committee headings, class-declared form labels and help text); counts, names, run-time labels, inputs and errors sit outside; HTMX, POST, signed-out, excluded pages, work outside a request, Strict and unknown values unmask nothing; `clarity.manage` is checked by the page and by `save()`, the change is audited (enum only) and the board emailed.

- R-1 (low, fixed): the label check compared the field, not the bound field the template shows; a view setting `form["x"].label` to record text would have been unmasked. Now both must equal the class's declared label (or Django's default from the name); tested.
- R-2 (low, fixed; failed closed): reading the flag before it was set stored False for the page, and any model save in the request dropped it, so some labels stayed masked. The flag is now pinned for the request (`request_cache.pin`), survives `forget_all`, and reading stores nothing; tested, including that it never carries into the next request.
- R-3 (info): Cloudflare's matching of the `host/static` path (whether it also covers `/staticfoo`) could not be confirmed from here; no portal address starts with "static" other than the files, so it does not matter in practice.
- R-4 (low, fixed): production was refused only by `--production`; the portal host or an alias given as `--dev-host` would have been accepted. `parse()` now refuses the portal host and its aliases as a dev host or a bypass; tested.
- R-5 (info): one board member or the sysadmin can move to the wording mode alone, as the owner set for Clarity on 2026-12-05; residents' data is never unmasked.

Applied to the live edge 2026-12-06 (owner approved 2026-12-05): only the `portal-dev.../static` bypass item, through the tool's own item (dry run CHANGE, applied, re-run OK); the other pending edge items in the plan were not applied.
