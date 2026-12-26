"""Board-only minutes documents a recused member never reads (D65, D197;
0.118 review BUG-003). The live minutes review hides a recused member's
items (live_minutes.text_for); the PDFs filed in the library carry the
whole text, so each is withheld from every member recused from one of that
meeting's items when it is filed. The library leaves them out
(documents.models.DocumentQuerySet.for_user, a subquery: no extra query)."""

from __future__ import annotations


def withhold_from_recused(meeting, *documents) -> None:
    """Withhold each board-only document from the members (and the manager) recused
    from an item of ``meeting`` now. Owner-wide documents stay: every owner reads
    them. Idempotent (a refiled document is the same document)."""
    from core.scoping import system_access
    from documents.models import Visibility
    from governance import live_minutes, packet_sections
    from governance.models_live import MinutesWithheld

    docs = [d for d in documents if d is not None and d.visibility != Visibility.OWNERS]
    if not docs:
        return
    with system_access("minutes withheld from recused members"):
        members = set(packet_sections.recused_members(meeting))
        # As the minutes page has it: also for an item withdrawn since, or decided by
        # written consent.
        members |= {
            user for user in packet_sections.readers() if live_minutes.kept_from(meeting, user)
        }
    MinutesWithheld.objects.bulk_create(
        [MinutesWithheld(meeting=meeting, document=d, member=m) for d in docs for m in members],
        ignore_conflicts=True,
    )


def withhold_filed() -> None:
    """Nightly: the board-only minutes already in the library, also from someone whose own
    matter an item became since, and those filed before they were withheld (#615). A file
    attached as a meeting's minutes only for an executive session, as when it is attached."""
    from core.scoping import system_access
    from documents.models import Visibility
    from governance.models import LiveMinutes, Meeting, MeetingKind
    from governance.models_agenda import MeetingPublication

    with system_access("filed minutes withheld from recused members"):
        found: dict[int, dict] = {}
        for model, name in (
            (Meeting, "minutes_document"),
            (LiveMinutes, "document"),
            (LiveMinutes, "private_document"),
            (MeetingPublication, "private_document"),
        ):
            rows = model.objects.filter(**{f"{name}__visibility": Visibility.BOARD})
            if model is Meeting:
                rows = rows.filter(kind=MeetingKind.EXECUTIVE)
            rows = rows.select_related(name)
            for row in rows:
                meeting_id = row.pk if model is Meeting else row.meeting_id
                document = getattr(row, name)
                found.setdefault(meeting_id, {})[document.pk] = document
        meetings = list(Meeting.objects.filter(pk__in=found))
    for meeting in meetings:
        withhold_from_recused(meeting, *found[meeting.pk].values())


def withhold_vote_record(record) -> None:
    """The PDF record of a private decision, from each member, or the manager, whose own
    matter it is now (#576). Idempotent."""
    from core.scoping import system_access
    from governance import agenda, packet_sections
    from governance.models_live import MinutesWithheld

    decision = record.result.decision
    if not decision.item.private:
        return
    with system_access("vote record withheld from recused members"):
        members = [
            user for user in packet_sections.readers() if agenda.withheld_from(user, decision.item)
        ]
    MinutesWithheld.objects.bulk_create(
        [
            MinutesWithheld(
                meeting_id=decision.meeting_id, document_id=record.document_id, member=m
            )
            for m in members
        ],
        ignore_conflicts=True,
    )


def own_item_document_ids(user) -> set[int]:
    """The board-only documents attached to a private agenda item that is ``user``'s own
    matter: the item's page and the packet withhold them, so the library does too (#606).
    One that is also on an item they do read stays, public or private. Worked out as things
    stand now, so a document made public or an item no longer theirs comes back."""
    from core import request_cache
    from core.scoping import system_access
    from documents.models import Visibility
    from governance import agenda
    from governance.models_agenda import AgendaItem, AgendaState, BoardDecisionRecord

    if getattr(user, "pk", None) is None:
        return set()

    def find() -> set[int]:
        links = AgendaItem.documents.through.objects
        with system_access("documents of one's own private agenda items"):
            public = links.filter(agendaitem__private=False).exclude(
                agendaitem__state=AgendaState.WITHDRAWN
            )
            pairs = list(
                links.filter(agendaitem__private=True)
                .filter(document__visibility=Visibility.BOARD)
                .exclude(document_id__in=public.values("document_id"))
                .values_list("agendaitem_id", "document_id")
                # The PDF record of a private decision too, also from a manager (#606).
                .union(
                    BoardDecisionRecord.objects.filter(
                        result__decision__item__private=True
                    ).values_list("result__decision__item_id", "document_id")
                )
            )
            if not pairs:
                return set()
            items = AgendaItem.objects.filter(pk__in={item for item, _doc in pairs})
            own, theirs_to_read = set(), set()
            for item in items:
                if agenda.withheld_from(user, item):
                    own.add(item.pk)
                elif item.state != AgendaState.WITHDRAWN:
                    theirs_to_read.add(item.pk)
        return {d for i, d in pairs if i in own} - {d for i, d in pairs if i in theirs_to_read}

    # Asked for every document list of a page; the key names the reader.
    return request_cache.remember(f"own-item-documents:{user.pk}", find)


def withheld_document_ids(user):
    """The documents withheld from ``user`` (a subquery). None from the sole board member,
    who reads all (D177), also what was withheld while there were others (#606)."""
    from core import sole_board
    from governance.models_live import MinutesWithheld

    if sole_board.applies(user):
        return MinutesWithheld.objects.none().values("document_id")
    return MinutesWithheld.objects.filter(member_id=getattr(user, "pk", None)).values("document_id")
