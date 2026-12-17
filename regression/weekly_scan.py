"""The weekly outside scan (0.124.0, owner 2026-12-16): OWASP ZAP's baseline scan and Nuclei
against the fictional demo site, started inside the job on Bruce's walk runner.

    python regression/weekly_scan.py start    # demo site on the job's network; url and cookie to GITHUB_OUTPUT
    python regression/weekly_scan.py report   # the scanners' results in plain words; exit 1 on a high finding
    python regression/weekly_scan.py stop     # the demo site's server stopped

Nothing here reaches the test site, production or Cloudflare: the scanners talk only to the
demo site this job starts (the same release as the test site, the demo community only), so no
WAF skip and no Access token is needed. ZAP's baseline scan is passive (it spiders and reads
the answers; it sends no attacks); Nuclei sends its known-weakness probes from one pinned template commit, HTTP only (exposed files,
default pages, misconfigurations, known CVEs) with denial-of-service and fuzzing templates
left out. Both run in their own containers, pinned by digest (.github/workflows/weekly-scan.yml).

What the report keeps (regression/out/scan/findings.json and summary.md, the run's artifact):
the scanner, the scan (signed out or in), the rule's id and name, the risk, how many places, and up to five page
paths. Never a host, an address, a query string, a cookie or the scanners' evidence.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCAN = HERE / "out" / "scan"
PORT = int(os.environ.get("REGRESSION_SCAN_PORT", "8014"))
DB = os.environ.get("REGRESSION_SCAN_DB", "hoa_reg_scan")
PID = SCAN / "server.pid"
# ZAP's riskcode: 0 informational, 1 low, 2 medium, 3 high.
ZAP_RISK = {"0": "info", "1": "low", "2": "medium", "3": "high"}
RED = {"high", "critical"}
PATHS_KEPT = 5
# The files the workflow's scanner steps write (weekly-scan.yml).
ZAP_PASSES = {"signed out": "zap-anon.json", "signed in (board)": "zap-board.json"}
NUCLEI = "nuclei.jsonl"


class _Steps:
    """What run._demo_site records about its set-up steps (no stable IDs: not a stage)."""

    def __init__(self) -> None:
        self.failed: list[tuple[str, str]] = []

    def add(self, check: str, status: str, detail: str = "", evidence: str = "") -> None:
        if status == "fail":
            self.failed.append((check, detail))


def own_address() -> str:
    """The job container's address on the job's network (never loopback)."""
    address = socket.gethostbyname(socket.gethostname())
    if address.startswith("127."):
        # The address this container uses to reach the database service on the same network
        # (a UDP "connect" sends nothing; it only picks the route).
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((os.environ.get("REGRESSION_PG_HOST", "postgres"), 5432))
            address = probe.getsockname()[0]
    if address.startswith("127."):
        raise SystemExit("weekly scan: no address on the job's network (only loopback)")
    return address


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=10) as reply:  # nosec B310 - our own demo site
            return reply.status < 500
    except urllib.error.HTTPError as err:
        return err.code < 500
    except OSError:
        return False


def _output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")


def start(address: str) -> int:
    sys.path.insert(0, str(HERE))
    import run  # regression/run.py: the same demo site as the page and walk stages

    SCAN.mkdir(parents=True, exist_ok=True)
    # The scanners' containers run as their own users: they write their reports here.
    SCAN.chmod(0o777)  # nosec B103 - a throwaway folder in the job's checkout, reports only
    steps = _Steps()
    site = run._demo_site(
        steps,
        db=DB,
        port=PORT,
        log="scan",
        sessions=["sessions", str(SCAN.parent / "scan-sessions.json")],
        extra={"DJANGO_SETTINGS_MODULE": "regression.scan_settings", "SCAN_HOST": address},
        workers=2,
        host="0.0.0.0",  # noqa: S104  # nosec B104 - the job network only; nothing on the PC
    )
    if site is None:
        for check, detail in steps.failed:
            print(f"::error::weekly scan set-up failed: {check}\n{detail}")
        return 1
    _env, server = site
    PID.write_text(str(server.pid), encoding="utf-8")
    url = f"http://{address}:{PORT}"
    for _ in range(120):
        if _answers(f"{url}/accounts/login/"):
            break
        time.sleep(1)
    else:
        print("::error::weekly scan: the demo site did not answer")
        return 1
    sessions = json.loads((SCAN.parent / "scan-sessions.json").read_text(encoding="utf-8"))
    board = sessions["board"]
    # A fictional demo persona on a site that ends with this job; still kept out of the log.
    print(f"::add-mask::{board}")
    _output("url", url)
    _output("cookie", f"sessionid={board}")
    print(f"Demo site ready for the scanners on the job's network, port {PORT}.")
    return 0


def stop() -> int:
    if PID.exists():
        with contextlib.suppress(ProcessLookupError, PermissionError, ValueError):
            os.killpg(int(PID.read_text(encoding="utf-8")), signal.SIGTERM)
        PID.unlink(missing_ok=True)
    return 0


def _path(url: str) -> str:
    """The page path only: no scheme, host, port, query or fragment."""
    return urllib.parse.urlsplit(url).path or "/"


def _paths(urls) -> list[str]:
    seen: list[str] = []
    for url in urls:
        path = _path(url)
        if path not in seen:
            seen.append(path)
    return sorted(seen)[:PATHS_KEPT]


def zap_findings(report: dict, pass_name: str) -> list[dict]:
    """ZAP's traditional JSON report (zap-baseline.py -J) as findings."""
    found = []
    for site in report.get("site", []):
        for alert in site.get("alerts", []):
            instances = alert.get("instances", [])
            found.append(
                {
                    "tool": "ZAP",
                    "scan": pass_name,
                    "rule": str(alert.get("pluginid", "")),
                    "name": alert.get("name") or alert.get("alert", ""),
                    "risk": ZAP_RISK.get(str(alert.get("riskcode", "0")), "info"),
                    "count": int(alert.get("count") or len(instances) or 1),
                    "paths": _paths(i.get("uri", "") for i in instances),
                }
            )
    return found


def nuclei_findings(lines: list[str]) -> list[dict]:
    """Nuclei's JSON lines (-jsonl), one finding per template."""
    by_template: dict[str, dict] = {}
    for line in lines:
        line = line.strip()
        if not line.startswith("{"):
            continue
        item = json.loads(line)
        info = item.get("info", {})
        template = item.get("template-id", "")
        entry = by_template.setdefault(
            template,
            {
                "tool": "Nuclei",
                "scan": "signed out",
                "rule": template,
                "name": info.get("name", template),
                "risk": str(info.get("severity", "info")).lower(),
                "count": 0,
                "urls": [],
            },
        )
        entry["count"] += 1
        entry["urls"].append(item.get("matched-at") or item.get("url") or "")
    found = []
    for entry in by_template.values():
        urls = entry.pop("urls")
        entry["paths"] = _paths(urls)
        found.append(entry)
    return found


ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}


def collect(folder: Path) -> tuple[list[dict], list[str]]:
    """Every finding, worst first, and the reports that are missing."""
    findings: list[dict] = []
    missing: list[str] = []
    for pass_name, name in ZAP_PASSES.items():
        path = folder / name
        if not path.exists():
            missing.append(f"ZAP {pass_name}")
            continue
        findings += zap_findings(json.loads(path.read_text(encoding="utf-8")), pass_name)
    path = folder / NUCLEI
    if not path.exists():
        missing.append("Nuclei")
    else:
        findings += nuclei_findings(path.read_text(encoding="utf-8").splitlines())
    findings.sort(key=lambda f: (ORDER.get(f["risk"], 5), f["tool"], f["scan"], f["name"]))
    return findings, missing


def summary(findings: list[dict], missing: list[str]) -> str:
    counts = {risk: sum(1 for f in findings if f["risk"] == risk) for risk in ORDER}
    head = ", ".join(f"{n} {risk}" for risk, n in counts.items() if n) or "nothing found"
    lines = ["## Weekly outside scan (ZAP baseline and Nuclei, the demo site)", "", head, ""]
    if missing:
        lines += [f"Did not run: {', '.join(missing)}.", ""]
    if findings:
        lines += ["| Risk | Tool | Scan | Finding | Places | Pages |", "|---|---|---|---|---|---|"]
        for f in findings:
            name = f["name"].replace("|", "/")
            pages = ", ".join(f"`{p}`" for p in f["paths"])
            lines.append(
                f"| {f['risk']} | {f['tool']} | {f['scan']} | {name} ({f['rule']}) "
                f"| {f['count']} | {pages} |"
            )
    return "\n".join(lines) + "\n"


def notice(findings: list[dict], missing: list[str]) -> str:
    """One line the morning summary can read: counts only."""
    counts = {risk: sum(1 for f in findings if f["risk"] == risk) for risk in ORDER}
    parts = [f"{n} {risk}" for risk, n in counts.items() if n] or ["nothing found"]
    if missing:
        parts.append(f"did not run: {', '.join(missing)}")
    return "Weekly scan: " + ", ".join(parts)


def report(folder: Path = SCAN) -> int:
    findings, missing = collect(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "findings.json").write_text(
        json.dumps({"schema": "weekly-scan/1", "findings": findings, "missing": missing}, indent=1),
        encoding="utf-8",
    )
    text = summary(findings, missing)
    (folder / "summary.md").write_text(text, encoding="utf-8")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    print(text)
    print(f"::notice::{notice(findings, missing)}")
    red = [f for f in findings if f["risk"] in RED]
    return 1 if red or missing else 0


def keep_only_clean(folder: Path = SCAN) -> None:
    """The artifact holds only the cleaned results: the scanners' own reports (hosts,
    evidence, the signed-in pass's requests) and the session file are removed."""
    for path in folder.iterdir():
        if path.name not in {"findings.json", "summary.md"}:
            if path.is_dir():
                for inner in sorted(path.rglob("*"), reverse=True):
                    inner.unlink() if inner.is_file() or inner.is_symlink() else inner.rmdir()
                path.rmdir()
            else:
                path.unlink()
    (folder.parent / "scan-sessions.json").unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("command", choices=["start", "report", "stop", "clean"])
    parser.add_argument(
        "--address", default="", help="the job container's address (found if left out)"
    )
    args = parser.parse_args(argv)
    if args.command == "start":
        return start(args.address or own_address())
    if args.command == "stop":
        return stop()
    if args.command == "clean":
        keep_only_clean()
        return 0
    return report()


if __name__ == "__main__":
    sys.exit(main())
