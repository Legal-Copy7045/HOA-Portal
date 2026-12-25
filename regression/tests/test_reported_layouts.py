"""Every layout fault the owner reported by eye, rebuilt as a small page, must be caught by an
automatic rule (0.110, owner 2026-12-14: "How do we get to a place where these UI elements
don't keep reoccurring, or that I don't have to keep finding them and reporting them?").

Each case is one report: the date, what he saw, the markup as it was (with the portal's own
site.css, plus the old rule where the fix was a style change), and the rule that now catches
it. Where the fix is a markup change, the fixed markup is checked too and must be clean, so a
rule that cries wolf on the fix fails here as well. The rules are regression/layout_rules.js
and regression/walk_rules.js (tightBelow, splitColumns); the walkthrough runs them on every
page and every flow step, so a new page that repeats one of these faults fails the walk.

A new report from the owner gets a case here first (docs/claude/development.md, "Layout
reports"), then the fix.

Needs node and the Playwright package with Chromium (npm ci --prefix regression). Without them
the tests skip, and a skip is not a pass: run them where the walkthrough runs."""

import json
import os
import shutil
import subprocess  # nosec B404 - fixed command list
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parent
CSS = (ROOT / "static" / "css" / "site.css").read_text(encoding="utf-8")

SCRIPT = r"""
const { chromium } = require('playwright');
const { runLayoutRules } = require('./layout_rules.js');
const { tightBelow, splitColumns, emptyGaps } = require('./walk_rules.js');
const cases = JSON.parse(require('fs').readFileSync(process.argv[1], 'utf8'));
const css = require('fs').readFileSync(process.argv[2], 'utf8');
(async () => {
  const browser = await chromium.launch();
  const out = {};
  for (const c of cases) {
    const page = await browser.newPage({ viewport: { width: c.width, height: 900 } });
    await page.setContent(`<!DOCTYPE html><html><head><style>${css}</style><style>${c.style || ''}</style></head><body><main id="main" class="content">${c.body}</main></body></html>`);
    const found = await runLayoutRules(page, { phone: c.width < 600, min: 12 });
    found.tight = await page.evaluate(tightBelow, { min: 16 });
    found.columns = await page.evaluate(splitColumns);
    found.gaps = await page.evaluate(emptyGaps, { min: 200 });
    out[c.name] = found;
    await page.close();
  }
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""

# Markup shared by the 0.113 cases.
_OPTIONS = "".join(
    f'<option value="{i}">Board packet: Board meeting (Dec {i}, 2026)</option>'
    for i in range(1, 13)
)
_BRING_HEAD = (
    '<thead><tr><th>Item</th><th class="num">Requested</th><th class="num">Quantity</th>'
    '<th>Person</th><th><span class="sr-only">Actions</span></th></tr></thead>'
)
_BRING_COLS = (
    '<colgroup><col class="c-item"><col class="c-num"><col class="c-num"><col class="c-who">'
    '<col class="c-acts"></colgroup>'
)
_BRING_WANTS = (
    f'<table class="bring">{_BRING_HEAD}<tbody class="item"><tr><td class="itemcell">Chairs</td>'
    '<td class="num">10</td><td class="num">5</td><td class="who">Test User</td><td class="acts"></td></tr>'
    '<tr><td class="itemcell">Beer</td><td class="num">240</td><td class="num">-</td>'
    '<td class="who">Nobody yet</td><td class="acts"><a href="#c">Change this item</a></td></tr></tbody></table>'
)
_BRING_OTHERS = (
    f'<table class="bring">{_BRING_HEAD}<tbody class="item"><tr><td class="itemcell">Tents 3 homes bringing</td>'
    '<td class="num">-</td><td class="num">1</td><td class="who">151 Pretend Hollow Court, added by the'
    ' home</td><td class="acts"><a href="#c">Change</a></td></tr></tbody></table>'
)

# The "You're all set!" helper (0.146): a two-dog drawing that spills past its 64x64 view box
# like the bulldogs' shoulders do, as the step drew it, then in the sized portraits.
_DOG = '<path d="M4 10h56v56H4z"/><circle cx="32" cy="64" r="30"/>'
_HERO_OLD = (
    '<div class="wizard-hero">'
    + f'<svg class="acorn-m helper-m" viewBox="0 0 64 64" width="72" height="72">{_DOG}</svg>' * 2
    + "</div>"
)
_HERO_NEW = (
    '<div class="wizard-hero">'
    + f'<span class="acorn-port"><svg class="acorn-m helper-m" viewBox="0 0 64 64">{_DOG}</svg></span>'
    * 2
    + "</div>"
)

# (key, report, rule that catches it, width, markup as reported, extra CSS as it was, fixed markup or None)
REPORTS = [
    (
        "live-whos-here",
        "2026-12-12 live meeting, Who's here: 'Test BoardMember' broke letter by letter",
        "squeezed",
        1280,
        '<div style="width:230px"><section class="card stack"><h2>Who\'s here</h2><ul class="list small">'
        '<li><span class="grow">Test BoardMember</span><span>Checked in on their own device</span></li>'
        "</ul></section></div>",
        "",
        '<div style="width:230px"><section class="card stack"><h2>Who\'s here</h2><ul class="list small">'
        '<li><div class="grow"><div>Test BoardMember</div><div class="muted">Checked in on their own device</div></div></li>'
        "</ul></section></div>",
    ),
    (
        "wizard-insurance-rows",
        "2026-12-13 setup wizard, Insurance requirements: a wrapped label pushed its box below the Citation box",
        "fields",
        1280,
        '<div style="display:grid;grid-template-columns:330px 330px 1fr;gap:18px;align-items:start">'
        '<div class="field"><label for="a">Do the governing documents or the board set insurance minimums?</label>'
        '<select id="a"><option>None: the governing documents are silent</option></select></div>'
        '<div class="field"><label for="b">Citation</label><input id="b"></div><div><a href="#">About this</a></div></div>',
        "",
        '<div style="display:grid;grid-template-columns:330px 330px 1fr;gap:18px;align-items:end">'
        '<div class="field"><label for="a">Do the governing documents or the board set insurance minimums?</label>'
        '<select id="a"><option>None: the governing documents are silent</option></select></div>'
        '<div class="field"><label for="b">Citation</label><input id="b"></div><div><a href="#">About this</a></div></div>',
    ),
    (
        "waiting-overdue-band",
        "2026-12-13 Dashboard, Waiting for you: the overdue row's beige band ran to the right edge only",
        "bands",
        1280,
        '<section class="card" style="border-left:4px solid #1f4e8c;padding:16px 0 16px 18px"><h2>Waiting for you</h2>'
        '<div style="background:#fbf1dc;padding:6px 0"><a href="#">$80.00 due for 151 Pretend Hollow Court</a> '
        "See your account and how to pay, due since Dec 7</div></section>",
        "",
        '<section class="card" style="border-left:4px solid #1f4e8c;padding:16px 18px"><h2>Waiting for you</h2>'
        '<div><a href="#">$80.00 due for 151 Pretend Hollow Court</a> <span class="status tone-warning">Overdue</span></div></section>',
    ),
    (
        "arc-vote-codes",
        "2026-12-14 ARC Who can vote: votes shown as 'approved_pending_permit'",
        "codes",
        1280,
        '<section class="card"><h3>Who can vote</h3><ul class="list"><li><div class="grow">'
        '<div class="title">approved_pending_permit</div><div class="small muted">you, Dec 13, 2026</div></div></li></ul></section>',
        "",
        '<section class="card"><h3>Who can vote</h3><ul class="list"><li><div class="grow">'
        '<div class="title">Approved pending township permit</div><div class="small muted">You, Dec 13, 2026</div></div></li></ul></section>',
    ),
    (
        "dashboard-pay-twice",
        "2026-12-13 owner Dashboard: Pay now in the You owe card and again in For you to do",
        "twice",
        1280,
        '<section class="card"><strong>You owe $230.00.</strong> <a class="btn" href="/pay/">Pay now</a></section>'
        '<section class="card"><h2>For you to do</h2><div><strong>Pay $230.00</strong> <a class="btn" href="/pay/">Pay now</a></div></section>',
        "",
        '<section class="card"><strong>You owe $230.00.</strong> <a class="btn" href="/pay/">Pay now</a></section>'
        '<section class="card"><h2>For you to do</h2><div><strong>Check your contact details</strong> <a href="/me/">Open</a></div></section>',
    ),
    (
        "arc-letter-buttons",
        "2026-12-14 ARC decision letters: Letter and Send by email on one line, the mail picker and Send by paper mail indented below",
        "ragged",
        1280,
        '<div style="width:520px"><div class="actions" style="display:flex;flex-wrap:wrap;gap:8px">'
        '<a class="btn secondary" href="#">Letter</a><form><button type="submit" class="secondary">Send by email</button></form>'
        '<form style="display:flex;gap:8px;margin-left:126px"><select><option>First-Class</option></select>'
        '<button type="submit" class="secondary">Send by paper mail</button></form></div></div>',
        "",
        '<div style="width:520px"><div class="actions" style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px">'
        '<a class="btn secondary" href="#">Letter</a><form><button type="submit" class="secondary">Send by email</button></form>'
        '<form><button type="submit" class="secondary">Send by paper mail</button></form></div></div>',
    ),
    (
        "arc-paper-form-labels",
        "2026-12-14 ARC paper acknowledgment: 'Name as signed' beside its box, the other labels above",
        "labels",
        1280,
        '<form><p style="display:flex;gap:8px;align-items:center"><label for="n">Name as signed</label><input id="n"></p>'
        '<p><label for="d">Date signed (as written)</label><input id="d" type="date"></p>'
        '<p><label for="c">Comments written on the form</label><textarea id="c"></textarea></p></form>',
        "",
        '<form><p><label for="n">Name as signed</label><input id="n"></p>'
        '<p><label for="d">Date signed (as written)</label><input id="d" type="date"></p>'
        '<p><label for="c">Comments written on the form</label><textarea id="c"></textarea></p></form>',
    ),
    (
        "statement-button-on-fold",
        "2026-12-14 My account: Download statement sat on the 'Statement for...' fold",
        "tight",
        1280,
        '<section class="card"><h2>Statement</h2><div class="actions" style="margin:0"><a class="btn secondary" href="#">'
        'Download statement (PDF)</a></div><details class="panel" style="margin-top:4px"><summary>Statement for...</summary>'
        "<div>x</div></details></section>",
        "",
        '<section class="card"><h2>Statement</h2><div class="actions"><a class="btn secondary" href="#">'
        'Download statement (PDF)</a></div><details class="panel"><summary>Statement for...</summary>'
        "<div>x</div></details></section>",
    ),
    (
        "email-updates-button-on-heading",
        "2026-12-14 My profile, Email updates: 'Change email updates' sat on the heading below",
        "tight",
        1280,
        '<section class="card"><h2>Email updates</h2><p>Community updates: one email per update</p>'
        '<div><button type="button" class="secondary" style="margin:0">Change email updates</button></div>'
        '<h3 style="margin-top:10px">Routine updates</h3><p>One email per update</p></section>',
        "",
        None,
    ),
    (
        "deed-fold-on-heading",
        "2026-12-14 My home: the 'Ask to change the owners on the deed' fold sat on 'Changes you asked for'",
        "crowded",
        1280,
        '<section class="card"><details class="panel" style="margin:0"><summary>Ask to change the owners on the deed</summary>'
        '<div>x</div></details><h3 style="margin-top:4px">Changes you asked for</h3><p>Add someone</p></section>',
        "",
        '<section class="card"><details class="panel"><summary>Ask to change the owners on the deed</summary>'
        "<div>x</div></details><h3>Changes you asked for</h3><p>Add someone</p></section>",
    ),
    (
        "budget-month-tables",
        "2026-12-12 Budget: the monthly lines and the Operating budget tables put JAN..DEC at different places",
        "columns",
        1280,
        '<section class="card"><table><thead><tr><th>Line</th><th>Jan</th><th>Feb</th><th>Mar</th><th>Year</th></tr></thead>'
        "<tbody><tr><td>Insurance and a long line name here</td><td>$83</td><td>$83</td><td>$83</td><td>$1,000.00</td></tr></tbody></table></section>"
        '<section class="card"><table><thead><tr><th>Operating budget</th><th>Jan</th><th>Feb</th><th>Mar</th><th>Year</th></tr></thead>'
        "<tbody><tr><td>Income</td><td>$515</td><td>$515</td><td>$515</td><td>$6,184.00</td></tr></tbody></table></section>",
        "",
        '<section class="card"><table class="cols-aligned"><thead><tr><th>Line</th><th>Jan</th><th>Feb</th><th>Mar</th><th>Year</th></tr></thead>'
        "<tbody><tr><td>Insurance and a long line name here</td><td>$83</td><td>$83</td><td>$83</td><td>$1,000.00</td></tr></tbody></table></section>"
        '<section class="card"><table class="cols-aligned"><thead><tr><th>Operating budget</th><th>Jan</th><th>Feb</th><th>Mar</th><th>Year</th></tr></thead>'
        "<tbody><tr><td>Income</td><td>$515</td><td>$515</td><td>$515</td><td>$6,184.00</td></tr></tbody></table></section>",
    ),
    (
        "double-payments-strip",
        "2026-12-12 Possible double payments: the Payments column a thin strip a dozen lines tall",
        "cells",
        1000,
        '<section class="card"><table><thead><tr><th>Home</th><th>Month</th><th>Paid</th><th>Charged</th><th>Payments</th><th>Why</th><th></th></tr></thead>'
        "<tbody><tr><td>100 Makebelieve Creek Drive</td><td>December 2026</td><td>$186.00</td><td>$140.00</td>"
        '<td style="width:60px">Dec 2: -$40.00 (portal) Dec 4: -$40.00 (portal) Dec 4: -$10.00 (portal) Dec 4: -$10.00 (portal) Dec 4: -$15.00 (portal) Dec 9: -$20.00 (portal)</td>'
        '<td>Two payments of the same amount</td><td><button type="submit" class="secondary">Refund $46.00</button> '
        '<input placeholder="Note (optional)"> <button type="submit">Mark checked</button></td></tr></tbody></table></section>',
        "",
        None,
    ),
    (
        "icon-not-in-sprite",
        "2026-12-14 email and paper mail icons: an icon name missing from the sprite draws an empty square",
        "icons",
        1280,
        '<svg style="display:none"><symbol id="email" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/></symbol></svg>'
        '<p><svg class="icon"><use href="#mail"></use></svg> jordan@example.com</p>',
        "",
        '<svg style="display:none"><symbol id="email" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/></symbol></svg>'
        '<p><svg class="icon"><use href="#email"></use></svg> jordan@example.com</p>',
    ),
    (
        "arc-record-decision",
        "2026-12-12 ARC vote form: Record decision sat on the 'Give a private opinion first' panel",
        "tight",
        1280,
        '<section class="card"><form method="post"><p><label for="g">Governing section</label><input id="g"></p>'
        '<div class="form-actions" style="margin:0"><button type="submit">Record decision</button></div></form>'
        '<details class="panel" style="margin-top:0"><summary>Give a private opinion first (optional)</summary>'
        '<div class="panel-body">x</div></details></section>',
        "main form { margin: 0 !important; }",  # before 0.101.0 a form ending in buttons kept no gap
        None,  # the fix was the shared style (test_tight_below.py checks it)
    ),
    (
        "committee-buttons-touch",
        "2026-12-15 Committees: 'Settings and members' touched 'Open the workspace'",
        "apart",
        1280,
        '<section class="card stack"><h2>Social Committee</h2><div class="actions">'
        '<a class="btn secondary small" href="#a">Settings and members</a>'
        '<a class="btn secondary small" href="#b">Open the workspace</a></div></section>',
        ".actions { display: block !important; }",  # before 0.110.0 .actions had no shared style
        None,  # the fix was the shared style; test_side_by_side_buttons_keep_a_gap checks it
    ),
    (
        "investments-bare-fold",
        "2026-12-15 Investments: 'Record a purchase' was a bare box with its heading at the bottom",
        "folds",
        1280,
        '<details class="card"><summary><h2>Record a purchase</h2></summary><form><p>x</p></form></details>',
        "details.card > summary::before { content: none !important; }",  # before 0.110: no arrow
        '<details class="panel"><summary>Record a purchase</summary><div class="panel-body">'
        "<form><p>x</p></form></div></details>",
    ),
    # 0.113 (owner 2026-12-15): four page reworks, each with the rule that now catches it.
    (
        "agenda-document-list-box",
        "2026-12-15 Board agenda, Add an item: 'Documents from the library' a plain list box of every document",
        "lists",
        1280,
        f'<div class="field"><label for="d">Documents from the library (optional)</label>'
        f'<select id="d" name="documents" multiple size="5">{_OPTIONS}</select></div>',
        "",
        '<div class="field"><label for="d-picker">Documents from the library (optional)</label>'
        '<div class="home-picker multi-picker"><ul class="home-picker-chips" hidden></ul>'
        '<input type="text" id="d-picker" role="combobox" placeholder="Type part of a title">'
        f'<select id="d" name="documents" multiple hidden>{_OPTIONS}</select></div></div>',
    ),
    (
        "survey-draft-widths",
        "2026-12-15 survey draft: the description card narrower than the Questions card under it",
        "widths",
        1280,
        '<div><section class="card prose"><p>Ask about preference for Winter or Summer</p></section>'
        '<section class="card"><h2>Questions</h2><p>Do you prefer winter or summer</p></section>'
        '<details class="panel"><summary>Add a question</summary><div class="panel-body">x</div>'
        "</details></div>",
        ".card.prose { max-width: 46rem !important; }",  # before 0.113 a prose card was 46rem wide
        '<div class="draft-flow"><section class="card"><h2>Details</h2><dl class="kv"><dt>Description</dt>'
        '<dd><div class="prose"><p>Ask about preference for Winter or Summer</p></div></dd></dl></section>'
        '<section class="card"><h2>Questions</h2><p>Do you prefer winter or summer</p>'
        '<details class="panel"><summary>Add a question</summary><div class="panel-body">x</div>'
        "</details></section></div>",
    ),
    (
        "bring-tables-columns",
        "2026-12-15 What to bring: the requested items and Also bringing tables put their columns at different places",
        "columns",
        1280,
        # Before 0.113 each table sized its own columns (table-layout auto, no shared colgroup).
        '<section class="card bring-list">'
        + _BRING_WANTS.replace('class="bring"', 'class="bring" style="table-layout:auto"')
        + "<h3>Also bringing</h3>"
        + _BRING_OTHERS.replace('class="bring"', 'class="bring" style="table-layout:auto"')
        + "</section>",
        "",
        f'<section class="card bring-list">{_BRING_WANTS.replace("<thead>", _BRING_COLS + "<thead>")}'
        f"<h3>Also bringing</h3>{_BRING_OTHERS.replace('<thead>', _BRING_COLS + '<thead>')}</section>",
    ),
    (
        "letter-facts-side-column",
        "2026-12-15 Annual Board Letter: the facts sheet ran down a narrow side column beside an empty one",
        "lopsided",
        1280,
        '<div class="split"><div><section class="card"><h2>Signer and approval</h2><p>Signed by the'
        ' President.</p></section></div><aside><section class="card"><h2>Facts sheet</h2>'
        + "".join(
            f'<div class="field"><label for="f{i}">Fact {i}</label><input id="f{i}" value="0">'
            f'<label><input type="checkbox"> Leave out</label></div>'
            for i in range(60)
        )
        + "</section></aside></div>",
        "",
        '<section class="card"><h2>Signer and approval</h2><p>Signed by the President.</p></section>'
        '<section class="card"><h2>Facts sheet</h2><table class="facts-table"><tbody>'
        + "".join(
            f'<tr><th class="fact"><label for="f{i}">Fact {i}</label></th><td class="value">'
            f'<input id="f{i}" value="0"></td><td class="drop"><input type="checkbox"></td></tr>'
            for i in range(30)
        )
        + "</tbody></table></section>",
    ),
    (
        "letter-facts-cut-off",
        "2026-12-15 Annual Board Letter: 'Not in the imported history...' cut off inside a money box",
        "cutoff",
        1280,
        '<div style="width:300px"><section class="card"><div class="field">'
        '<label for="c">Assessments charged and collected</label>'
        '<input id="c" value="Not in the imported history (it has no home-by-home figures)"></div>'
        "</section></div>",
        "",
        '<section class="card"><table class="facts-table"><tbody><tr><th class="fact">'
        'Assessments charged and collected</th><td class="value"><span class="muted">Not in the'
        " imported history (it has no home-by-home figures)</span></td></tr></tbody></table></section>",
    ),
    (
        "wizard-done-helper-art",
        "2026-12-19 owner setup, You're all set!: the Duncan and Lilly portraits filled the card and the heading sat on the dogs",
        "overdraw",
        1280,
        '<div style="width:560px">' + _HERO_OLD + "<h1>You're all set!</h1><p>Your home</p></div>",
        "",
        '<div style="width:560px">' + _HERO_NEW + "<h1>You're all set!</h1><p>Your home</p></div>",
    ),
    (
        "wizard-done-helper-art-phone",
        "2026-12-19 owner setup, You're all set! on a phone: the same portraits over the heading",
        "overdraw",
        390,
        '<div style="width:340px">' + _HERO_OLD + "<h1>You're all set!</h1><p>Your home</p></div>",
        "",
        '<div style="width:340px">' + _HERO_NEW + "<h1>You're all set!</h1><p>Your home</p></div>",
    ),
]


def _run(cases):
    if shutil.which("node") is None or not (HERE / "node_modules" / "playwright").exists():
        pytest.skip("node and Playwright needed (npm ci --prefix regression); a skip is not a pass")
    # One file per call: tests on other xdist workers run their own cases at the same time.
    tag = f"{os.getpid()}-{len(cases)}-{cases[0]['name']}"
    tmp = HERE / "out" / f"reported-layouts-{tag}.json"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(cases), encoding="utf-8")
    css = HERE / "out" / f"reported-layouts-{tag}.css"
    css.write_text(CSS, encoding="utf-8")
    proc = subprocess.run(  # nosec B603 B607 - fixed command
        ["node", "-e", SCRIPT, str(tmp), str(css)],
        cwd=HERE,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    tmp.unlink(missing_ok=True)
    css.unlink(missing_ok=True)
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def results():
    cases = []
    for key, _report, _rule, width, body, style, fixed in REPORTS:
        cases.append({"name": key, "width": width, "body": body, "style": style})
        if fixed is not None:
            cases.append({"name": key + ":fixed", "width": width, "body": fixed, "style": style})
    return _run(cases)


@pytest.mark.parametrize("case", REPORTS, ids=[r[0] for r in REPORTS])
def test_each_report_is_caught_by_a_rule(results, case):
    key, report, rule, *_ = case
    assert results[key][rule], f"{report}: the {rule} rule no longer catches it ({results[key]})"


@pytest.mark.parametrize(
    "case",
    [r for r in REPORTS if r[6] is not None],
    ids=[r[0] for r in REPORTS if r[6] is not None],
)
def test_the_fix_for_each_report_is_clean(results, case):
    key, report, *_ = case
    noisy = {rule: found for rule, found in results[key + ":fixed"].items() if found}
    assert not noisy, f"{report}: the fixed layout still trips {noisy}"


def test_every_report_names_its_date_and_rule():
    rules = {
        "squeezed",
        "fields",
        "bands",
        "codes",
        "twice",
        "ragged",
        "labels",
        "crowded",
        "cells",
        "icons",
        "tight",
        "columns",
        "gaps",
        "apart",
        "folds",
        "lists",
        "widths",
        "cutoff",
        "lopsided",
        "overdraw",
    }
    for key, report, rule, *_ in REPORTS:
        assert report[:10].count("-") == 2, key
        assert rule in rules, key


def test_side_by_side_buttons_keep_a_gap():
    """The shared .actions row keeps buttons apart (owner 2026-12-15, Committees)."""
    found = _run(
        [
            {
                "name": "actions-row",
                "width": 1280,
                "body": '<div class="actions"><a class="btn secondary small" href="#a">One</a>'
                '<a class="btn secondary small" href="#b">Two</a><button>Three</button></div>',
                "style": "",
            }
        ]
    )["actions-row"]
    assert not found["apart"], found


def test_a_button_beside_taller_text_is_not_a_wrapped_row():
    """The Finish setting up row (nightly walk 2026-12-22, a view-only home): its text holds the
    Not now links and runs to several lines, and the button beside it sits centred, so their tops
    differ. They are side by side, not a row that wrapped."""
    found = _run(
        [
            {
                "name": "text-beside-button",
                "width": 1280,
                "body": '<ul class="hub-steps"><li class="hub-step"><div class="grow step-text">'
                '<strong class="step-title">Finish setting up · 3 of 10 done</strong>'
                '<span class="step-detail">'
                + "Add a phone number, choose how notices reach you and check your household. "
                * 6
                + '<span class="step-links"><button type="button" class="link">Not now</button> · '
                '<button type="button" class="link">Don\'t show again</button></span></span></div>'
                '<a class="btn small step-action" href="#c">Continue</a></li></ul>',
                "style": "",
            }
        ]
    )["text-beside-button"]
    assert not found["ragged"], found


def test_send_buttons_join_a_decide_row():
    """Send by email / Send by paper mail inside a decide row join the row, and a row that
    wraps starts its second line at the left edge (0.110 walk: the ARC neighbor buttons)."""
    row = (
        '<div class="decide-row signoff-actions">'
        '<button type="button" class="secondary" disabled>Reminder sent: next one from Dec 18</button>'
        '<div class="send-document stack"><div class="actions">'
        '<form><button type="submit" class="secondary">Send by email</button></form>'
        '<form class="inline-form"><select><option>First-Class</option><option>Certified</option>'
        '</select><button type="submit" class="secondary">Send by paper mail</button></form>'
        "</div></div>"
        '<a class="btn secondary" href="#p">Print a paper form</a></div>'
    )
    cases = [
        {
            "name": f"decide-{w}",
            "width": 1440,
            "body": f'<div style="width:{w}px">{row}</div>',
            "style": "",
        }
        for w in (1100, 700, 620, 390)
    ]
    found = _run(cases)
    for case in cases:
        assert not found[case["name"]]["ragged"], (case["width"], found[case["name"]])
        assert not found[case["name"]]["apart"], (case["width"], found[case["name"]])


def test_headings_nobody_sees_are_never_overdrawn():
    """A drawing beside a screen-reader-only heading (the stage track's "Progress", Help's
    "Start here") or beside a heading inside a folded section (the setup law notes, "Remove an
    owner") covers nothing a reader sees (nightly walk 2026-12-20: 59 false findings). A
    heading in the folded section's own summary still counts."""
    art = '<svg width="320" height="80" viewBox="0 0 320 80"><rect width="320" height="80"/></svg>'
    cases = [
        {
            "name": "sr-only",
            "width": 1280,
            "body": f'<section><h2 class="sr-only">Progress</h2>{art}<p>Asked</p></section>',
            "style": "",
        },
        {
            "name": "folded",
            "width": 390,
            "body": "<details><summary>Ask to change the owners</summary><h3>Remove an owner</h3>"
            f"<p>Attach the deed.</p></details>{art}",
            "style": "",
        },
        {
            "name": "summary-heading",
            "width": 1280,
            "body": '<details><summary><h2 style="margin:0">What the law says</h2></summary>'
            "<p>Notes</p></details>"
            '<div style="margin-top:-30px">' + art + "</div>",
            "style": "",
        },
    ]
    found = _run(cases)
    assert not found["sr-only"]["overdraw"], found["sr-only"]
    assert not found["folded"]["overdraw"], found["folded"]
    assert found["summary-heading"]["overdraw"], found["summary-heading"]
