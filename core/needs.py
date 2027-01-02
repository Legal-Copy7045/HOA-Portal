"""What is missing, and where it is set (D-NEEDS, owner 2026-12-12).

Owner: "This needs links to where it is set, for every item that isn't set
(not just these)." Every list that names something missing before a thing
can go ahead (a certificate's "Before it can be issued", a vote's rules, the
setup review) is a list of ``Need``: the sentence, plus the place where it is
set and, where there is one, the exact field (``anchor``, an element id on
that page; ``static/js/app.js`` opens a closed panel around it).

``Need`` is a ``str``: every caller that joins, compares, raises or audits
the sentence keeps working, and a workflow guard can still return one as its
refusal. The page renders each with ``{% need n %}``
(``core.templatetags.portal``): the sentence and a "Set it" link for a viewer
the place's permission lets in, otherwise who can set it ("Only board members
can set this."), so a link never leads to a refusal.

``PLACES`` is the one list of where things are set. ``link_places`` links the
same place names inside prose (flash messages and refusals, which travel as
plain text) for a viewer who may open them.

Guards (``core/tests/test_needs.py``): every place resolves to a page and a
known permission; every blocker list's template renders its items through
``{% need %}``; and a new sentence naming a place where something is set
must be a ``Need`` (or say on the frozen allowlist why it is not: an email,
a printed letter, an audit label, help text describing a page).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.urls import NoReverseMatch, reverse
from django.utils.html import escape, format_html, format_html_join


@dataclass(frozen=True)
class Place:
    key: str
    label: str  # as a sentence names it: "Letters and certificates"
    url_name: str
    perm: str  # who may set things there (the link shows only for them)
    # Other ways a sentence names the place (for ``link_places``).
    aliases: tuple[str, ...] = ()
    # Whether ``link_places`` may link the bare name in prose (a plain word
    # such as "Renewals" or "Features" is linked only when a Need says so).
    in_prose: bool = True


PLACES: dict[str, Place] = {
    p.key: p
    for p in (
        Place("letters", "Letters and certificates", "letters_settings", "letters.manage"),
        Place(
            "rules",
            "Community settings",
            "community_settings",
            "community.manage_rules",
            aliases=("Governing rules",),
        ),
        Place("setup", "Community setup", "setup_home", "community.manage_rules", in_prose=False),
        Place(
            "setup_documents",
            "Governing documents",
            "setup_step",
            "community.manage_rules",
            in_prose=False,
        ),
        Place(
            "keys",
            "Keys and connections",
            "keys_connections",
            "system.manage_keys",
            aliases=("System status, Keys and connections", "System status → Keys and connections"),
        ),
        Place("keys_service", "Keys and connections", "keys_service", "system.manage_keys"),
        # D-SYSADMIN: System status became System administration (the old
        # name still links, from text written before).
        Place(
            "status",
            "System administration",
            "sysadmin_home",
            "system.view_status",
            aliases=("System status",),
        ),
        Place("server_tasks", "Server tasks", "server_tasks", "system.view_tasks"),
        Place("approval_rules", "Approval rules", "approval_rules", "approval_rules.change"),
        Place("renewals", "Renewals", "renewals", "renewals.record", in_prose=False),
        Place(
            "reserve_plan",
            "reserve plan",
            "reserve_plan",
            "reserves.manage",
            aliases=("Reserve plan",),
            in_prose=False,
        ),
        Place(
            "opening_balances",
            "Opening balances",
            "ledger_opening_import",
            "ledger.credit_owner",
            in_prose=False,
        ),
        Place("features", "Features", "feature_settings", "features.manage", in_prose=False),
        # Test systems only (the page is not there on the live portal).
        Place("testers", "Testers", "testers", "testers.manage", in_prose=False),
        Place("branding", "Branding", "branding_settings", "branding.manage", in_prose=False),
        Place("lot_map", "Lot map", "lot_map_settings", "lot_map.manage", in_prose=False),
        Place(
            "print_mail",
            "Print and mail service",
            "print_mail_choice",
            "community.manage_rules",
        ),
        Place("document", "the document library", "document_detail", "document.manage"),
        Place("library", "the document library", "documents", "document.manage", in_prose=False),
        Place("resale", "this certificate", "resale_detail", "resale.manage", in_prose=False),
    )
}

# The URL arguments a place takes, for the guard test and for links built
# without an object (a place that needs one is always given it).
SAMPLE_ARGS: dict[str, tuple] = {
    "setup_documents": ("documents",),
    "keys_service": ("smtp",),
    "document": (1,),
    "resale": (1,),
}
DEFAULT_ARGS: dict[str, tuple] = {"setup_documents": ("documents",)}


class Need(str):
    """A sentence naming what is missing, with where it is set.

    ``Need("Item 1 ...", "letters", anchor="field-resale_restraints")``.
    ``args`` are the place's URL arguments (a document's pk). ``action`` is
    the link's words ("Set it", "Upload it", "Answer it")."""

    place: str
    anchor: str
    args: tuple
    action: str

    def __new__(cls, text: str, place: str, *, anchor: str = "", args=(), action: str = "Set it"):
        if place not in PLACES:
            raise ValueError(f"unknown place {place!r} (core.needs.PLACES)")
        obj = super().__new__(cls, text)
        obj.place = place
        obj.anchor = anchor
        obj.args = tuple(args) or DEFAULT_ARGS.get(place, ())
        obj.action = action
        return obj

    def __reduce__(self):
        return (_rebuild, (str(self), self.place, self.anchor, self.args, self.action))

    @property
    def where(self) -> Place:
        return PLACES[self.place]

    def url(self) -> str:
        base = reverse(self.where.url_name, args=self.args)
        return f"{base}#{self.anchor}" if self.anchor else base

    def link(self, user) -> dict:
        """What the page shows after the sentence for ``user``: the link
        (``url``, ``action``) when they may set it there, else ``who``."""
        from core import policy

        place = self.where
        signed_in = user is not None and getattr(user, "is_authenticated", False)
        if signed_in and policy.can(user, place.perm):
            return {"url": self.url(), "action": self.action, "label": place.label, "who": ""}
        return {"url": "", "action": "", "label": place.label, "who": who_sets(place.perm)}


def _rebuild(text, place, anchor, args, action):
    return Need(text, place, anchor=anchor, args=args, action=action)


def rule(text: str, key: str, *, action: str = "Set it") -> Need:
    """A governing rule's Need: Community settings at the rule (#rule-<key>)."""
    return Need(text, "rules", anchor=f"rule-{key}", action=action)


def who_sets(perm: str) -> str:
    from core.templatetags.portal import who_can

    who = who_can(perm)
    return f"Only {who} can set this." if who else ""


def render(need, user, request_path: str = "") -> str:
    """The HTML for one need: the sentence and its link (or who sets it). A
    plain string is shown as it is (a blocker that has nowhere to be set,
    such as "The home has changed hands")."""
    if not isinstance(need, Need):
        return escape(str(need))
    info = need.link(user)
    # Another place the sentence names ("..., or say so on Community settings") is
    # linked too, for a viewer who may open it.
    sentence = link_places(str(need), user, skip=need.where.label)
    if info["url"]:
        url = info["url"]
        # A link to the page the viewer is on is just its anchor.
        if request_path and need.anchor and url.split("#")[0] == request_path:
            url = f"#{need.anchor}"
        return format_html(
            '{} <a href="{}" class="need-link" data-need="{}" aria-label="{} on {}">{}</a>',
            sentence,
            url,
            need.place,
            info["action"],
            info["label"],
            info["action"],
        )
    if info["who"]:
        return format_html(
            '{} <span class="small muted need-who" data-need="{}">{}</span>',
            sentence,
            need.place,
            info["who"],
        )
    return sentence


# --- Place names inside prose (flash messages, refusals) ---------------------------------------


def _prose_names() -> list[tuple[str, Place]]:
    names = []
    for place in PLACES.values():
        if not place.in_prose or (place.key in SAMPLE_ARGS and place.key not in DEFAULT_ARGS):
            continue
        for name in (*place.aliases, place.label):
            names.append((name, place))
    # Longest first, so "System status, Keys and connections" wins over its parts.
    names.sort(key=lambda n: -len(n[0]))
    return names


def link_places(text, user, *, skip: str = "") -> str:
    """``text`` escaped, with each place it names linked for ``user`` where
    they may open it (each place once; never the place named ``skip``, which
    the caller links itself). Nothing else changes."""
    from core import policy

    if text is None:
        return ""
    raw = str(text)
    if isinstance(text, Need) and not skip:
        return render(text, user)
    names = [(n, p) for n, p in _prose_names() if n in raw and p.label != skip]
    if not names or user is None or not getattr(user, "is_authenticated", False):
        return escape(raw)
    allowed = {}
    for _name, place in names:
        if place.key not in allowed:
            allowed[place.key] = policy.can(user, place.perm)
    pattern = re.compile("|".join(re.escape(n) for n, _ in names))
    by_name = dict(names)
    done: set[str] = set()
    out, pos = [], 0
    for m in pattern.finditer(raw):
        place = by_name[m.group(0)]
        out.append(escape(raw[pos : m.start()]))
        if allowed.get(place.key) and place.key not in done:
            try:
                url = reverse(place.url_name, args=DEFAULT_ARGS.get(place.key, ()))
            except NoReverseMatch:
                url = ""
            if url:
                done.add(place.key)
                out.append(format_html('<a href="{}" class="need-link">{}</a>', url, m.group(0)))
                pos = m.end()
                continue
        out.append(escape(m.group(0)))
        pos = m.end()
    out.append(escape(raw[pos:]))
    # Every part is already escaped (escape, format_html): joined as they are.
    return format_html_join("", "{}", ((o,) for o in out))
