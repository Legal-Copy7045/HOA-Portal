"""A text never answers about another property (D-SMS-HELPER, owner 2027-01-02: "make sure a
text can never give an answer about another property").

Three gates, whatever role the login has:

* ``names_another``: a question that names another lot, address or person gets ``REFUSAL``, the
  same words whether or not there is such a home.
* ``community.assistant_mine`` (``by_text``) reads a person's records only for the homes on
  their own account today, and the community's only as every owner sees them.
* ``tells_of_another``: whatever the answer came from (a record, a document, the AI), words that
  hold another home's lot or address, or a neighbor's name, never go out.
"""

from __future__ import annotations

import re

from core import policy
from core.scoping import system_access

REFUSAL = (
    "By text I answer only about your own home and the community, never about another home or "
    "person."
)
_VERB = r"(?:owe|have|pay|paid|live|own|still|ever|get|got|sell|move)"
_PERSONS = (
    r"(?:\b(?:mr|mrs|ms|miss|dr)\.?\s+{w}\b|\bthe\s+{w}s\b|\b{w}(?:'s|s')|"
    r"\b(?:does|did|do|has|have|is|are|was)\s+(?:the\s+)?{w}s?\s+"
    rf"(?:{_VERB}|behind|late|past\s+due|overdue|delinquent|moving|selling|up\s+to\s+date)\b|"
    r"\b{w}\s+(?:family|household|residence|owes?|owed|paid|pays|balance|account|violations?)\b)"
)
# "my neighbor", "the house next door": only where the answer would be somebody's records.
_NEIGHBOR = re.compile(
    r"\b(?:neighbou?rs?|next[- ]door|across the (?:street|road)|other (?:homes?|houses?|owners?|"
    r"lots?)|another (?:home|house|owner|lot)|someone else|somebody else|everyone|everybody)\b",
    re.I,
)
_NOT_A_HOME = re.compile(
    r"\b(?:rule|section|sec|article|art|resolution|item|invoice|check|exhibit|paragraph|page|"
    r"phase|step|number|no|account|acct|ref|reference)s?\.?\s*#?\s*\d+(?:\.\d+)*",
    re.I,
)

# "lot 3", "lot no. 3", "lots 3, 4 and 5"; not the start of "lots 3 through 5".
_LOTS = re.compile(
    r"\blots?\s*(?:is\s*)?(?:#|no\.?|numbers?)?\s*"
    r"(\d{1,6}(?:\s*(?:,\s*(?:and|or)?|and|or|&)\s*#?\d{1,6})*)"
    r"(?!\d|\s*(?:-|\u2013|to|through|thru|,|and|or|&)\s*#?\d)",
    re.I,
)
_A_LOT = re.compile(r"\blots?\s*(?:is\s*)?(?:#|no\.?|numbers?)?\s*#?\d", re.I)


def _line(address: str) -> str:
    """The street line: an address on record may name the town too."""
    return re.split(r"[,\n]", (address or "").strip())[0]


def own_lots(user) -> dict[int, tuple]:
    """{lot id: (lot number, street line)} of the homes on this login's account today."""
    from community.models import Lot

    ids = policy.roles_for(user).account_lot_ids
    with system_access("text: the person's own homes"):
        rows = Lot.objects.filter(pk__in=ids).values_list("pk", "number", "street_address")
        return {pk: (number, _line(address)) for pk, number, address in rows}


def _others(mine) -> list[tuple]:
    from community.models import Lot

    with system_access("text: the other homes"):
        rows = Lot.objects.exclude(pk__in=mine).values_list("number", "street_address")
        return [(number, _line(address)) for number, address in rows]


def _people(user, mine, *, board: bool) -> list[str]:
    """Names of the people outside this person's own homes. ``board``: the board's too, whose
    names every owner reads."""
    from community.models import AccountContact, BoardSeat, Ownership, Person

    with system_access("text: the other people"):
        known = {policy.roles_for(user).person_id}
        known |= set(
            Ownership.objects.active().filter(lot_id__in=mine).values_list("person_id", flat=True)
        )
        known |= set(
            AccountContact.objects.active()
            .filter(account__lot_id__in=mine)
            .values_list("person_id", flat=True)
        )
        if not board:
            known |= set(BoardSeat.objects.active().values_list("person_id", flat=True))
        rows = Person.objects.exclude(pk__in=[pk for pk in known if pk]).values_list(
            "display_name", "legal_name"
        )
        names = {" ".join((name or "").split()) for row in rows for name in row}
        own = Person.objects.filter(pk__in=[pk for pk in known if pk])
        ours = {
            " ".join((n or "").split()).lower() for p in own for n in (p.display_name, p.legal_name)
        }
    return sorted(n for n in names if n and n.lower() not in ours)


def _without_own(text: str, mine: dict) -> str:
    """The person's own lots and addresses out, so what is left names another home."""
    from community import assistant, assistant_board

    kinds = {}
    for short, full in assistant_board._KINDS.items():
        kinds.setdefault(full, {full}).add(short)
    for _number, address in mine.values():
        words = assistant_board._words(address)
        if len(words) < 2:
            continue
        parts = ["(?:" + "|".join(sorted(kinds.get(w, {w}))) + r")\.?" for w in words]
        street = r"\s+".join(parts)
        # Its number and the street's first word too, unless another kind of street follows.
        short = rf"{parts[0]}\s+{parts[1]}(?!\s+(?:{assistant.STREET_WORDS})\b)"
        text = re.sub(rf"\b(?:{street}|{short})(?!\w)", "my home", text, flags=re.I)
    numbers = {number for number, _address in mine.values()}

    def own(found: re.Match) -> str:
        """Their lots, one or a list; a list that holds one more stays as it is."""
        said = {int(n) for n in re.findall(r"\d+", found.group(1))}
        return "my home" if said <= numbers else found.group(0)

    return _LOTS.sub(own, text)


def names_another(user, question: str) -> bool:
    """Whether a question names a home or a person outside the texter's own homes: also a lot
    or an address the community doesn't have, so the answer never tells which there are."""
    from community import assistant

    mine = own_lots(user)
    text = " ".join(question.replace("\u2019", "'").split())
    text = assistant.without_contacts(text).replace(assistant.REMOVED, " ")
    text = _without_own(text, mine)
    if _A_LOT.search(text):
        return True
    for pattern in (assistant.MONEY, assistant.MONEY_WORDS, _NOT_A_HOME, assistant.DECIMAL_AMOUNT):
        text = pattern.sub(" ", text)
    counted = re.sub(rf"\b\d+[\s-]*(?:{assistant._COUNTED_WORD})\b", " ", text, flags=re.I)
    if assistant.REMOVED in assistant.scrub(counted, ([], [], [])):
        return True
    for _number, address in _others(mine):
        words = address.split()
        street = " ".join(words[1:])
        if not street:
            continue
        for name in {street, words[1]}:
            if len(name) >= 3 and re.search(
                rf"\b(?:\d+[a-z]?|{assistant._HOUSE_NUMBER})[\s,-]+{re.escape(name)}\b"
                rf"(?!\s+(?:{assistant._COUNTED_WORD})\b)",
                text,
                re.I,
            ):
                return True
    for name in _people(user, mine, board=True):
        parts = re.findall(r"[A-Za-z][A-Za-z'-]+", name)
        if len(parts) >= 2 and re.search(
            rf"\b{re.escape(parts[0])}\s+(?:\w+\.?\s+)?{re.escape(parts[-1])}\b", text, re.I
        ):
            return True
        for word in {parts[0], parts[-1]} if parts else ():
            if len(word) >= 3 and re.search(_PERSONS.replace("{w}", re.escape(word)), text, re.I):
                return True
    return False


def asks_of_neighbors(question: str) -> bool:
    return bool(_NEIGHBOR.search(question))


def tells_of_another(user, text: str) -> bool:
    """Whether ``text`` holds another home's lot or address, or the name of someone there."""
    from community import assistant_board

    mine = own_lots(user)
    said = re.sub(r"https?://\S+", " ", text)
    said = _without_own(said, mine)
    if _A_LOT.search(said):
        return True
    words = assistant_board._words(said)
    for _number, address in _others(mine):
        if assistant_board._says(words, assistant_board._words(address)):
            return True
    low = " ".join(said.lower().split())
    return any(
        " " in name and re.search(rf"\b{re.escape(name.lower())}\b", low)
        for name in _people(user, mine, board=False)
    )


def sole_holder(user, number: str) -> bool:
    """Whether what goes to ``number`` reaches only people of this login's own homes, as far as
    the portal knows: the login that proved the number last, and nobody else there with another
    home. Otherwise no one's records are texted to it."""
    from community.models import ContactProfile

    with system_access("text: whose phone"):
        rows = (
            ContactProfile.objects.filter(sms_number=number, sms_verified_at__isnull=False)
            .select_related("person__user")
            .order_by("-sms_verified_at")
        )
        people = [row.person.user for row in rows if row.person.user_id]
    if not people or people[0].pk != user.pk:
        return False
    homes = policy.roles_for(user).account_lot_ids
    others = (policy.roles_for(other).account_lot_ids for other in people[1:])
    return all(not theirs or theirs == homes for theirs in others)
