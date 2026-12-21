"""Sign-in insights (D-SIGNIN-EASY, owner 2026-12-21): "I'd also like to get
some insights into failed logins to see if it's friction or attacks."

Read from the audit log only: every failed sign-in step is already an audit
row (wrong password, no account with that address, wrong or expired emailed
code, wrong app, recovery or text code, a passkey refused or canceled on the
device, a lockout). Shown on System administration to sysadmins, as counts:
never a name, an email address or a whole IP address. The networks are cut to
the first three parts of an IPv4 address (/24) or four groups of an IPv6
address (/64), and only while the audit log still keeps the address (it is
removed after the retention period, ``audit.ip_purged``).

Plain classification:

- **Likely friction**: the same account fails and then signs in within an
  hour (a mistyped code, a passkey canceled, an old password).
- **Likely attack**: one network failing on three or more accounts, many
  addresses with no account, or an account that is locked out and never gets
  in.
"""

from __future__ import annotations

import datetime
import ipaddress
from collections import Counter, defaultdict
from dataclasses import dataclass

from django.utils import timezone
from django.utils.html import format_html, format_html_join

PERMISSION = "system.signin_insights"
PERIODS = (1, 7, 30)
FRICTION_WINDOW = datetime.timedelta(hours=1)
SPREAD_ACCOUNTS = 3  # one network failing on this many accounts looks like an attack
UNKNOWN_EMAILS = 10  # this many addresses with no account in the period
TOP = 8

FAIL_ACTIONS = (
    "auth.login_failed",
    "auth.lockout",
    "auth.code_rejected",
    "auth.code_unknown_email",
    "auth.mfa_failed",
    "auth.passkey_canceled",
    "phone_signin.code_failed",
)

REASONS = {
    "password": "Wrong password",  # nosec B105 (a label)
    "unknown": "No account with that email",
    "code": "Wrong or expired emailed code",
    "app": "Wrong authenticator app or recovery code",
    "passkey": "Passkey refused",
    "canceled": "Passkey canceled or timed out on the device",
    "text": "Wrong text-message code",
    "lockout": "Locked out (too many tries)",
}


def reason_of(action: str, target_id: str, metadata: dict) -> str:
    if action == "auth.login_failed":
        return "password" if target_id else "unknown"
    if action == "auth.code_unknown_email":
        return "unknown"
    if action == "auth.code_rejected":
        return "code"
    if action == "auth.lockout":
        return "lockout"
    if action == "auth.passkey_canceled":
        return "canceled"
    if action == "phone_signin.code_failed":
        return "text"
    kind = (metadata or {}).get("type", "")
    # allauth can't tell an app code from a recovery code typed in the same box.
    return "passkey" if kind == "webauthn" else "app"


def network_of(ip: str) -> str:
    """The network an address sits in: 203.0.113.0/24 or 2001:db8:1:2::/64."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ""
    prefix = 24 if addr.version == 4 else 64
    return str(ipaddress.ip_network(f"{addr}/{prefix}", strict=False))


@dataclass
class _Row:
    at: datetime.datetime
    reason: str
    subject: str  # "u<id>" for an account, "h<hash>" for an address, "" unknown
    network: str
    country: str


def _rows(since):
    from audit.models import AuditEvent

    events = (
        AuditEvent.objects.filter(occurred_at__gte=since, action__in=FAIL_ACTIONS)
        .select_related("network")
        .order_by("occurred_at")
    )
    out = []
    for e in events.iterator():
        net = getattr(e, "network", None)
        subject = (
            f"u{e.target_id}" if e.target_id else (f"h{e.subject_hash}" if e.subject_hash else "")
        )
        out.append(
            _Row(
                at=e.occurred_at,
                reason=reason_of(e.action, e.target_id, e.metadata),
                subject=subject,
                network=network_of(net.ip_address) if net else "",
                country=(e.metadata or {}).get("country", ""),
            )
        )
    return out


def _sign_ins(since) -> dict[str, list[datetime.datetime]]:
    from audit.models import AuditEvent

    found: dict[str, list[datetime.datetime]] = defaultdict(list)
    for target_id, at in (
        AuditEvent.objects.filter(occurred_at__gte=since, action="auth.login")
        .exclude(target_id="")
        .values_list("target_id", "occurred_at")
    ):
        found[f"u{target_id}"].append(at)
    return found


def _got_in(after: datetime.datetime, times: list[datetime.datetime]) -> bool:
    return any(after <= t <= after + FRICTION_WINDOW for t in times)


def insights(days: int = 7, now: datetime.datetime | None = None) -> dict:
    days = days if days in PERIODS else 7
    now = now or timezone.now()
    since = now - datetime.timedelta(days=days)
    rows = _rows(since)
    logins = _sign_ins(since)

    reasons = Counter(r.reason for r in rows)
    by_account: dict[str, list[_Row]] = defaultdict(list)
    for r in rows:
        if r.subject.startswith("u"):
            by_account[r.subject].append(r)

    friction = stuck = 0
    for subject, fails in by_account.items():
        if _got_in(fails[-1].at, logins.get(subject, [])):
            friction += 1
        else:
            stuck += 1
    locked_never_in = sum(
        1
        for subject, fails in by_account.items()
        if any(f.reason == "lockout" for f in fails)
        and not _got_in(fails[-1].at, logins.get(subject, []))
    )
    unknown_addresses = len({r.subject for r in rows if r.reason == "unknown" and r.subject})

    accounts_by_net: dict[str, set[str]] = defaultdict(set)
    fails_by_net: Counter = Counter()
    country_by_net: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        if r.network:
            fails_by_net[r.network] += 1
            if r.subject:
                accounts_by_net[r.network].add(r.subject)
            if r.country:
                country_by_net[r.network][r.country] += 1
    networks = [
        {
            "network": net,
            "failures": n,
            "accounts": len(accounts_by_net[net]),
            "country": (country_by_net[net].most_common(1) or [("", 0)])[0][0],
            "spread": len(accounts_by_net[net]) >= SPREAD_ACCOUNTS,
        }
        for net, n in fails_by_net.most_common(TOP)
    ]
    spread_nets = sum(1 for net in accounts_by_net if len(accounts_by_net[net]) >= SPREAD_ACCOUNTS)
    countries = Counter(r.country for r in rows if r.country).most_common(TOP)

    signals = []
    if spread_nets:
        signals.append(
            f"{spread_nets} network{'s' if spread_nets != 1 else ''} tried "
            f"{SPREAD_ACCOUNTS} or more accounts"
        )
    if unknown_addresses >= UNKNOWN_EMAILS:
        signals.append(f"{unknown_addresses} addresses with no account were tried")
    if locked_never_in:
        signals.append(
            f"{locked_never_in} account{'s were' if locked_never_in != 1 else ' was'} "
            "locked out and never got in"
        )
    if signals:
        verdict, tone = "Likely attack", "danger"
    elif rows:
        verdict, tone = "Likely friction", "warning" if stuck > friction else "success"
    else:
        verdict, tone = "No failed sign-ins", "success"

    trend = _trend(rows, logins, now, days)
    return {
        "days": days,
        "periods": PERIODS,
        "total": len(rows),
        "verdict": verdict,
        "tone": tone,
        "signals": signals,
        "reasons": [
            {"key": k, "label": REASONS[k], "count": reasons[k]} for k in REASONS if reasons[k]
        ],
        "accounts": len(by_account),
        "friction": friction,
        "stuck": stuck,
        "unknown_addresses": unknown_addresses,
        "networks": networks,
        "countries": countries,
        "trend": trend,
        "chart": chart(trend),
        "hourly": days == 1,
    }


def _trend(rows, logins, now, days) -> list[dict]:
    """Failures and sign-ins per day (per hour for one day), as bar heights."""
    hourly = days == 1
    count = 24 if hourly else days
    step = datetime.timedelta(hours=1) if hourly else datetime.timedelta(days=1)
    if hourly:
        end = now.replace(minute=0, second=0, microsecond=0) + step
    else:
        local = timezone.localtime(now)
        end = local.replace(hour=0, minute=0, second=0, microsecond=0) + step
    start = end - step * count
    fails = [0] * count
    oks = [0] * count
    for r in rows:
        i = (r.at - start) // step
        if 0 <= i < count:
            fails[i] += 1
    for times in logins.values():
        for t in times:
            i = (t - start) // step
            if 0 <= i < count:
                oks[i] += 1
    labels = [
        timezone.localtime(start + step * i).strftime("%-I %p" if hourly else "%b %-d")
        for i in range(count)
    ]
    return [{"label": labels[i], "failed": fails[i], "signed_in": oks[i]} for i in range(count)]


def chart(trend: list[dict]):
    """Failed (amber) beside signed in (blue) per bucket, drawn on the server."""
    width, height = 560, 120
    top = max([*(t["failed"] for t in trend), *(t["signed_in"] for t in trend), 1])
    step = width / max(len(trend), 1)
    bar = max(step / 2 - 1, 0.5)
    rects = []
    for i, t in enumerate(trend):
        for j, (n, cls) in enumerate(((t["failed"], "hi-gap"), (t["signed_in"], "hi-c1"))):
            if n:
                h = n / top * (height - 6)
                rects.append(
                    (
                        f"{i * step + j * bar + 1:.1f}",
                        f"{height - h:.1f}",
                        f"{bar:.1f}",
                        f"{h:.1f}",
                        cls,
                    )
                )
    n = len(trend)
    picks = sorted({0, n // 3, 2 * n // 3, n - 1}) if n else []
    ticks = [
        (
            f"{i * step + step / 2:.1f}",
            str(height + 14),
            "start" if i == 0 else "end" if i == n - 1 else "middle",
            trend[i]["label"],
        )
        for i in picks
    ]
    return format_html(
        '<svg class="hi-chart" viewBox="0 0 {} {}" role="img" aria-hidden="true">{}{}'
        '<line class="hi-base" x1="0" x2="{}" y1="{}" y2="{}"/></svg>',
        width,
        height + 18,
        format_html_join(
            "", '<rect x="{}" y="{}" width="{}" height="{}" rx="2" class="{}"/>', rects
        ),
        format_html_join(
            "", '<text class="hi-axis" x="{}" y="{}" text-anchor="{}">{}</text>', ticks
        ),
        width,
        height,
        height,
    )


def card_word() -> tuple[str, str]:
    """System administration's card: the last 7 days."""
    data = insights(7)
    if not data["total"]:
        return ("No failed sign-ins", "success")
    if data["signals"]:
        return ("Likely attack", "danger")
    return (f"{data['total']} failed in 7 days", "neutral")
