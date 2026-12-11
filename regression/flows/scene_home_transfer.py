"""Scene for the home transfer flow (home_transfer.flow.js): a home with one owner who is off
the board and staff and not another flow's persona, never a home an earlier night's run
already sold or the crawl's personas' homes (each run sells the next one, from the highest lot number down), a buyer already
known to the association with a login of their own, and two of the home's documents (the
seller's era, filed a year ago): a pool permit and a fence letter. The sale itself, the "Goes with the home"
choice and everything after go through the pages."""

from __future__ import annotations

from django.core.files.uploadedfile import SimpleUploadedFile


def setup(scene) -> dict:
    from community import services
    from community.models import AccountChangeRequest, Ownership, Person, RoleAssignment
    from core.policy import SYSTEM
    from documents import services as docs

    taken = {p.pk for p in scene.persons.values()}
    board = set(Person.objects.filter(board_seats__isnull=False).values_list("pk", flat=True))
    staff = set(RoleAssignment.objects.active().values_list("person", flat=True))
    active = Ownership.objects.active().select_related("lot", "person")
    by_lot: dict[int, list] = {}
    for row in active:
        by_lot.setdefault(row.lot_id, []).append(row)
    pending = set(
        AccountChangeRequest.objects.filter(state="pending").values_list("account__lot", flat=True)
    )
    choice = None
    for rows in sorted(by_lot.values(), key=lambda r: -r[0].lot.number):
        if len(rows) != 1:
            continue
        row = rows[0]
        who = row.person
        if who.pk in taken | board | staff or "(walk" in who.display_name:
            continue
        email = who.user.email if who.user_id else ""
        if email.startswith("reg-") and not email.startswith("reg-flow-seller"):
            continue  # the walkthrough crawl's own personas keep their homes
        if row.lot_id in pending or Ownership.objects.filter(person=who).count() != 1:
            continue
        choice = row
        break
    if choice is None:
        raise LookupError("no home left to sell")
    n = Person.objects.filter(display_name__startswith="Bailey Buyer (walk").count() + 1
    lot, seller = choice.lot, choice.person
    scene.login("seller", seller, email=f"reg-flow-seller{n}@example.com")
    buyer = services.record_person(
        display_name=f"Bailey Buyer (walk {n})",
        email=f"reg-flow-buyer{n}@example.com",
        actor=SYSTEM,
    )
    scene.login("buyer", buyer, email=f"reg-flow-buyer{n}@example.com")
    body = b"%PDF-1.7\n1 0 obj\n%%EOF\n"
    president = scene.person("president").user
    permit = docs.create_document(
        title=f"Pool permit (walk {n})",
        category="other",
        visibility="lot",
        lot=lot,
        file=SimpleUploadedFile("permit.pdf", body, content_type="application/pdf"),
        actor=president,
    )
    letter = docs.create_document(
        title=f"Fence letter (walk {n})",
        category="other",
        visibility="lot",
        lot=lot,
        file=SimpleUploadedFile("letter.pdf", body, content_type="application/pdf"),
        actor=president,
    )
    # Filed during the seller's years (a year ago): a document added on the sale day itself is
    # seen by both sides by design (D194, reviewer Q1), so the scene keeps them apart.
    from datetime import timedelta

    from django.utils import timezone

    from documents.models import Document

    Document.objects.filter(pk__in=[permit.pk, letter.pk]).update(
        created_at=timezone.now() - timedelta(days=365)
    )
    return {
        "lot_id": lot.pk,
        "address": lot.street_address,
        "buyer": buyer.display_name,
        "buyer_id": buyer.pk,
        "permit": permit.title,
        "permit_id": permit.pk,
        "letter": letter.title,
        "letter_id": letter.pk,
    }
