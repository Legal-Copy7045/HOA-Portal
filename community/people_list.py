"""Board -> People: each person's homes and the roles they hold now.

The People list (and the top of a person's page) shows the homes a person
owns and the other homes they are on (authorized or view-only contact,
tenant, or a past home as former owner), with a chip for every role. Labels
come from the existing role names (``core.role_map.ROLES``, the office and
committee names), never new ones. Everything is read through scoped
querysets (``for_user``) in a fixed handful of queries, whatever the number
of people (no query per row).

The rules mirror ``core.policy._compute_roles``: contacts count on open
accounts only; a former owner is someone with an ended ownership of a home
they no longer own or are a contact on; committee membership counts only
while the person owns a home or sits on the board (D114).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field

from community.models import (
    AccountContact,
    BoardSeat,
    ContactKind,
    OfficeHolding,
    Ownership,
    Role,
    RoleAssignment,
    home_sort_key,
    open_account_q,
    today,
)

# Home labels on the People list (the owner's own homes carry none).
CONTACT_HOME_LABELS = {
    ContactKind.AUTHORIZED: "Household member",
    ContactKind.VIEW_ONLY: "Contact (view only)",
    ContactKind.TENANT: "Tenant",
}
FORMER_HOME_LABEL = "Former owner"

# The role filter (?role=): key, label. "All" is the empty key.
FILTERS = (
    ("", "All"),
    ("other", "Other roles"),
    ("owners", "Owners"),
    ("board", "Board"),
    ("committees", "Committees"),
    ("staff", "Managers and staff"),
    ("contacts", "Household members, contacts and tenants"),
    ("former", "Former owners"),
)
FILTER_KEYS = frozenset(k for k, _ in FILTERS if k)

# Chip tones: Owner is the quiet default; board, committee and staff roles
# use the board purple; contacts, tenants and former owners a neutral chip.
QUIET, BOARD_TONE, NEUTRAL = "quiet", "board", "neutral"


@dataclass
class Chip:
    label: str
    tone: str


@dataclass
class Home:
    lot: object
    label: str  # "" for a home they own


@dataclass
class Summary:
    homes: list[Home] = field(default_factory=list)
    roles: list[Chip] = field(default_factory=list)
    groups: set[str] = field(default_factory=set)


def _labels() -> dict[str, str]:
    from core import policy
    from core.role_map import ROLES

    return {
        "owner": ROLES[policy.OWNER].label,
        "board": ROLES[policy.BOARD].label,
        "committee": ROLES[policy.COMMITTEE_MEMBER].label,
        Role.ARC_REVIEWER: ROLES[policy.ARC_REVIEWER].label,
        Role.MANAGER: ROLES[policy.MANAGER].label,
        Role.AUDITOR: ROLES[policy.AUDITOR].label,
        Role.SYSADMIN: ROLES[policy.SYSADMIN].label,
        ContactKind.AUTHORIZED: ROLES[policy.AUTHORIZED].label,
        ContactKind.VIEW_ONLY: ROLES[policy.VIEW_ONLY].label,
        ContactKind.TENANT: ROLES[policy.TENANT].label,
        "former": ROLES[policy.FORMER_OWNER].label,
    }


def summaries(user, person_ids=None, on: datetime.date | None = None) -> dict[int, Summary]:
    """person id -> Summary, for every person the viewer's scope reaches
    (or only ``person_ids``). Six queries, all scoped to ``user``."""
    from governance.models import CommitteeMembership

    on = on or today()

    def scoped(model):
        qs = model.objects.for_user(user)
        return qs.filter(person_id__in=person_ids) if person_ids is not None else qs

    owned: dict[int, dict[int, object]] = {}
    ended: dict[int, dict[int, object]] = {}
    for o in scoped(Ownership).select_related("lot"):
        if o.is_active(on):
            owned.setdefault(o.person_id, {})[o.lot_id] = o.lot
        elif o.end_date is not None and o.end_date <= on:
            ended.setdefault(o.person_id, {})[o.lot_id] = o.lot
    contacts: dict[int, list[tuple[str, object]]] = {}
    for c in (
        scoped(AccountContact)
        .active(on)
        .filter(open_account_q(on=on))
        .select_related("account__lot")
    ):
        contacts.setdefault(c.person_id, []).append((c.kind, c.account.lot))
    seats = set(scoped(BoardSeat).active(on).values_list("person_id", flat=True))
    offices: dict[int, list[str]] = {}
    for o in scoped(OfficeHolding).active(on).order_by("office"):
        offices.setdefault(o.person_id, []).append(o.get_office_display())
    roles: dict[int, set[str]] = {}
    for pid, role in scoped(RoleAssignment).active(on).values_list("person_id", "role"):
        roles.setdefault(pid, set()).add(role)
    committees: dict[int, list[tuple[str, str]]] = {}
    for m in (
        scoped(CommitteeMembership)
        .active(on)
        .filter(committee__active=True)
        .select_related("committee")
        .order_by("committee__name")
    ):
        committees.setdefault(m.person_id, []).append((m.committee.name, m.role))

    names = _labels()
    ids = set(owned) | set(ended) | set(contacts) | seats | set(roles) | set(committees)
    out: dict[int, Summary] = {}
    for pid in ids:
        s = Summary()
        mine = owned.get(pid, {})
        for lot in sorted(mine.values(), key=home_sort_key):
            s.homes.append(Home(lot, ""))
        contact_kinds = []
        for kind, lot in sorted(contacts.get(pid, []), key=lambda kl: home_sort_key(kl[1])):
            if lot.pk in mine:
                continue
            s.homes.append(Home(lot, CONTACT_HOME_LABELS[kind]))
            if kind not in contact_kinds:
                contact_kinds.append(kind)
        seen = set(mine) | {lot.pk for _, lot in contacts.get(pid, [])}
        former = [lot for lot_id, lot in ended.get(pid, {}).items() if lot_id not in seen]
        for lot in sorted(former, key=home_sort_key):
            s.homes.append(Home(lot, FORMER_HOME_LABEL))

        if mine:
            s.roles.append(Chip(names["owner"], QUIET))
            s.groups.add("owners")
        if pid in seats:
            office = ", ".join(offices.get(pid, []))
            s.roles.append(
                Chip(f"{names['board']} · {office}" if office else names["board"], BOARD_TONE)
            )
            s.groups.add("board")
        if mine or pid in seats:
            for name, role in committees.get(pid, []):
                chair = " (Chair)" if role == "chair" else ""
                s.roles.append(Chip(f"{names['committee']} · {name}{chair}", BOARD_TONE))
                s.groups.add("committees")
        held = roles.get(pid, set())
        if Role.ARC_REVIEWER in held:
            s.roles.append(Chip(names[Role.ARC_REVIEWER], BOARD_TONE))
            s.groups.add("committees")
        for role in (Role.MANAGER, Role.AUDITOR, Role.SYSADMIN):
            if role in held:
                s.roles.append(Chip(names[role], BOARD_TONE))
                s.groups.add("staff")
        for kind in (ContactKind.AUTHORIZED, ContactKind.VIEW_ONLY, ContactKind.TENANT):
            if kind in contact_kinds:
                s.roles.append(Chip(names[kind], NEUTRAL))
                s.groups.add("contacts")
        if former:
            s.roles.append(Chip(names["former"], NEUTRAL))
            s.groups.add("former")
        if s.groups - {"owners"}:
            s.groups.add("other")
        out[pid] = s
    return out


def counts(people, by_person: dict[int, Summary]) -> dict[str, int]:
    """How many of ``people`` fall in each filter ("" is everyone)."""
    out = dict.fromkeys(FILTER_KEYS, 0)
    out[""] = len(people)
    for p in people:
        s = by_person.get(p.pk)
        for g in s.groups if s else ():
            out[g] += 1
    return out
