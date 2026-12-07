"""The role x function matrix of the persona suite (B083).

``FUNCTIONS`` lists every function the scenarios walk, by a stable key, with
its area, a title, the catalogue files (``regression/catalogue/*.yaml``) it
belongs to, and the personas whose outcome the matrix expects to see tested
(``who``: every persona by default). A scenario marks itself
``@pytest.mark.scenario("<function>")`` (and its persona, by marker or the
``who`` parameter); ``conftest.py`` writes each result per worker to
``regression/out/scenarios/results-*.json``.

``python3 -m regression.scenarios.matrix`` merges those files into
``regression/out/scenarios-coverage.json`` and ``scenarios-coverage.md``:
for every function x persona, pass, fail, skip or not covered; per function,
which personas are covered; and the totals. The stage ``scenarios`` of
``regression/run.py`` runs it after the tests. ``--check`` exits 1 when a
function in ``FUNCTIONS`` has no scenario at all, or a scenario names a
function that is not listed.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from regression.scenarios.personas import KEYS, LOGINS, PERSONAS

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "out"
RESULTS = OUT / "scenarios"

ALL = KEYS
SIGNED_IN = LOGINS


@dataclass(frozen=True)
class Function:
    key: str
    area: str
    title: str
    catalogue: tuple[str, ...]
    who: tuple[str, ...] = ALL


F = Function
FUNCTIONS: tuple[Function, ...] = (
    # Sign-in and access
    F(
        "auth.sign_in",
        "Sign-in",
        "Password then authenticator code signs in",
        ("accounts.yaml",),
        SIGNED_IN,
    ),
    F(
        "auth.password_only_refused",
        "Sign-in",
        "A password alone never signs in",
        ("accounts.yaml",),
        SIGNED_IN,
    ),
    F(
        "auth.unenrolled_only_enrolls",
        "Sign-in",
        "A login without a second factor can only enroll",
        ("accounts.yaml",),
        ("unenrolled",),
    ),
    F(
        "auth.anonymous_refused",
        "Sign-in",
        "Nothing but sign-in and the vendor form is open anonymously",
        ("hardening.yaml",),
        ("anonymous", "vendor"),
    ),
    F(
        "access.permission_rules",
        "Access",
        "Permission map rules per role (manager never decides, sysadmin no owner data, former owner read-only...)",
        ("people_homes_roles.yaml", "role_map.yaml"),
    ),
    F(
        "access.home_pages",
        "Access",
        "My home, My account: own homes only, others 404",
        ("homeowner_ux.yaml", "owner_pages_054.yaml"),
    ),
    F(
        "access.board_pages",
        "Access",
        "Board and staff pages refused to everyone else",
        ("board_pages_067.yaml",),
    ),
    # Household and people
    F(
        "household.rsvp",
        "Events",
        "Household RSVP: every co-owner and authorized contact answers together",
        ("events_077.yaml",),
    ),
    F(
        "events.visibility",
        "Events",
        "Community events by audience; board events hidden",
        ("events.yaml",),
    ),
    F(
        "account_change.request",
        "People",
        "Owner asks to add a contact; another board member decides",
        ("people_homes_roles.yaml",),
    ),
    # Notices and mail
    F(
        "notice.special_assessment",
        "Notices",
        "Special assessment levied: emails to email owners, paper mailing for the rest",
        ("finance_gaps.yaml", "paper_mail.yaml"),
    ),
    F(
        "notice.announcement",
        "Notices",
        "Announcement reaches owners as the audience says",
        ("streamline_community.yaml",),
    ),
    F(
        "notice.meeting",
        "Notices",
        "Meeting notice: email owners, paper mailing for the rest",
        ("calendar_meetings.yaml", "paper_mail.yaml"),
    ),
    F(
        "notice.recipients",
        "Notices",
        "Who gets official notices: consent, paper, no login, contacts never",
        ("paper_mail.yaml",),
    ),
    # Money
    F(
        "ledger.balances",
        "Finance",
        "Balances: credit, arrears, two homes, the sold home's history",
        ("payments.yaml", "statements.yaml"),
    ),
    F(
        "ledger.charge_reversal",
        "Finance",
        "Charge reversal: manager proposes, a board member approves, never own home",
        ("charge_reversals_054.yaml",),
    ),
    F(
        "special_assessment.levy",
        "Finance",
        "Levy a special assessment: board only, charges on every home, audit",
        ("finance_gaps.yaml",),
    ),
    F(
        "collections.case",
        "Finance",
        "Collection case on the home in arrears: board steps, never own home",
        ("collections_055.yaml",),
    ),
    F(
        "autopay.state",
        "Finance",
        "Automatic payments: the owner's own home only",
        ("payments.yaml",),
    ),
    # Governance
    F(
        "vote.ballots",
        "Governance",
        "Formal vote: one ballot per home, tenants and former owners none",
        ("governance.yaml", "who_votes_counts_067.yaml"),
    ),
    F(
        "arc.request",
        "ARC",
        "ARC request: owner applies, reviewers notified, applicant recused, manager never decides",
        ("arc_approval_ack.yaml",),
    ),
    F(
        "owner_request.submit",
        "Requests",
        "Owner request: filed by owners and tenants, board told, others 404",
        ("homeowner_ux.yaml",),
    ),
    F(
        "committee.space",
        "Committees",
        "Committee space and surveys: own committee only",
        ("social_committee_072.yaml", "surveys.yaml"),
    ),
    # Staff roles
    F(
        "sysadmin.no_owner_data",
        "Staff",
        "Sysadmin: operations pages, no owner data",
        ("people_homes_roles.yaml",),
        ("sysadmin",),
    ),
    F(
        "vendor.onboarding_form",
        "Vendors",
        "Vendor onboarding form open without a login, only with its link",
        ("vendor_onboarding.yaml",),
        ("vendor", "anonymous"),
    ),
)
BY_KEY = {f.key: f for f in FUNCTIONS}


def load_results(path: Path = RESULTS) -> list[dict]:
    rows: list[dict] = []
    for file in sorted(path.glob("results-*.json")):
        rows.extend(json.loads(file.read_text(encoding="utf-8")))
    return rows


def _worst(statuses: list[str]) -> str:
    for status in ("fail", "pass", "skip"):
        if status in statuses:
            return status
    return "not covered"


def coverage(rows: list[dict]) -> dict:
    """function -> persona -> {status, tests}; plus totals and problems."""
    cells: dict[str, dict[str, dict]] = {f.key: {} for f in FUNCTIONS}
    unknown = sorted({r["function"] for r in rows if r["function"] not in BY_KEY})
    for r in rows:
        if r["function"] not in cells:
            continue
        personas = KEYS if r["persona"] == "*" else (r["persona"],)
        for p in personas:
            cell = cells[r["function"]].setdefault(p, {"statuses": [], "tests": []})
            cell["statuses"].append(r["status"])
            cell["tests"].append(r["test"])
    out: dict = {"functions": {}, "unknown_functions": unknown}
    totals = {"pass": 0, "fail": 0, "skip": 0, "not covered": 0}
    for f in FUNCTIONS:
        row = {}
        for p in f.who:
            cell = cells[f.key].get(p)
            status = _worst(cell["statuses"]) if cell else "not covered"
            totals[status] += 1
            row[p] = {"status": status, "tests": sorted(set(cell["tests"])) if cell else []}
        out["functions"][f.key] = {
            "area": f.area,
            "title": f.title,
            "catalogue": list(f.catalogue),
            "personas": row,
        }
    out["totals"] = totals
    out["uncovered_functions"] = [
        k
        for k, v in out["functions"].items()
        if all(c["status"] == "not covered" for c in v["personas"].values())
    ]
    out["failing"] = [
        {
            "function": r["function"],
            "persona": r["persona"],
            "test": r["test"],
            "detail": r["detail"],
        }
        for r in rows
        if r["status"] == "fail"
    ]
    return out


SYMBOL = {"pass": "ok", "fail": "FAIL", "skip": "skip", "not covered": "."}


def markdown(cov: dict) -> str:
    t = cov["totals"]
    lines = [
        "# Persona suite: role x function coverage",
        "",
        f"Cells: {t['pass']} pass, {t['fail']} fail, {t['skip']} skip, "
        f"{t['not covered']} not covered (of the personas each function expects).",
        "",
        "Legend: ok = passed, FAIL = failed, skip = skipped, . = not covered, blank = not "
        "expected for that persona.",
        "",
    ]
    keys = [p.key for p in PERSONAS]
    lines.append("| Function | " + " | ".join(keys) + " |")
    lines.append("|---|" + "---|" * len(keys))
    for fkey, f in cov["functions"].items():
        cells = [SYMBOL[f["personas"][k]["status"]] if k in f["personas"] else "" for k in keys]
        lines.append(f"| `{fkey}` {f['title']} | " + " | ".join(cells) + " |")
    if cov["failing"]:
        lines += ["", "## Failing", ""]
        for r in cov["failing"]:
            lines.append(f"- `{r['function']}` x `{r['persona']}`: `{r['test']}` {r['detail']}")
    if cov["uncovered_functions"]:
        lines += ["", "## Functions with no scenario", ""]
        lines += [f"- `{k}`" for k in cov["uncovered_functions"]]
    if cov["unknown_functions"]:
        lines += ["", "## Scenarios naming a function not in FUNCTIONS", ""]
        lines += [f"- `{k}`" for k in cov["unknown_functions"]]
    lines += ["", "Personas:", ""]
    lines += [f"- `{p.key}`: {p.label}" for p in PERSONAS]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--check", action="store_true", help="exit 1 on unlisted or uncovered functions"
    )
    args = parser.parse_args(argv)
    cov = coverage(load_results())
    OUT.mkdir(exist_ok=True)
    (OUT / "scenarios-coverage.json").write_text(json.dumps(cov, indent=1), encoding="utf-8")
    (OUT / "scenarios-coverage.md").write_text(markdown(cov), encoding="utf-8")
    t = cov["totals"]
    print(
        f"persona matrix: {len(FUNCTIONS)} functions x {len(PERSONAS)} personas; "
        f"{t['pass']} pass, {t['fail']} fail, {t['skip']} skip, {t['not covered']} not covered"
    )
    if args.check and (cov["uncovered_functions"] or cov["unknown_functions"]):
        print("uncovered:", cov["uncovered_functions"], "unknown:", cov["unknown_functions"])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
