"""Community vendor reviews (D140) in every state: approved reviews with a
named and an anonymous writer, a business listed twice (to merge), a new
review and an edit waiting for the board, a declined review with its reason
and a reported one. All businesses and people are fictional."""

from __future__ import annotations

import datetime

from community import vendor_reviews as reviews
from community.demo.states import staff
from community.models import VendorTrade

LANDSCAPER = "Maple Ridge Landscaping (fictional)"
PLUMBER = "Hartley Plumbing and Heating (fictional)"
DUPLICATE = "Hartley Plumbing (fictional)"
ROOFER = "Summit Roofing (fictional)"


def _month(c, back: int) -> datetime.date:
    first = c.t.replace(day=1)
    for _ in range(back):
        first = (first - datetime.timedelta(days=1)).replace(day=1)
    return first


def _work(c, back, rating, kind, text, *, hire=True, cost="", named=False) -> dict:
    return {
        "rating": rating,
        "work_kind": kind,
        "worked_on": _month(c, back),
        "cost_band": cost,
        "text": text,
        "hire_again": hire,
        "show_identity": named,
    }


def _write(c, who, name, trade, **fields):
    user = c.u(who)
    lot = reviews.writer_lots(user)[0]
    trade_row = VendorTrade.objects.get(name=trade)
    existing = reviews.directory(user, q=name).first() if name else None
    return reviews.submit_review(
        actor=user,
        vendor=existing,
        new_vendor=None
        if existing
        else {"name": name, "trade": trade_row, "service_area": "Local"},
        lot=lot,
        **fields,
    )


def _approve(c, review):
    reviews.decide(actor=staff(c, review, decide=True), review=review, approve=True)


def _picture(tint: tuple[int, int, int]) -> bytes:
    """A generated picture (blocks and stripes in one colour): no real place,
    no people, no metadata."""
    import io

    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1200, 800), (235, 235, 230))
    draw = ImageDraw.Draw(img)
    for i in range(8):
        shade = tuple(min(255, int(v * (0.5 + i / 10))) for v in tint)
        draw.rectangle((100 + i * 120, 500 - i * 40, 200 + i * 120, 700), fill=shade)
    draw.ellipse((900, 80, 1080, 260), fill=(250, 220, 120))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def _photo(c, who, review, caption, tint, *, decide=True) -> None:
    """A fictional photo of the work on one of the writer's reviews; a clean
    scan is needed where the portal requires it, so a refusal skips the photo
    rather than the demo."""
    from django.core.files.uploadedfile import SimpleUploadedFile

    from community import vendor_review_photos as photos

    try:
        photo = photos.add_photo(
            actor=c.u(who),
            review=review,
            uploaded=SimpleUploadedFile("work.jpg", _picture(tint), content_type="image/jpeg"),
            caption=caption,
        )
        if decide:
            photos.decide_photo(actor=staff(c, review, decide=True), photo=photo, approve=True)
    except photos.PhotoError:
        return


def seed(c) -> None:
    reviews.ensure_default_trades()
    # Approved: one named writer, one "A homeowner".
    first = _write(
        c, "owner", LANDSCAPER, "Landscaping",
        **_work(c, 3, 5, "Spring clean-up and mulch",
                "They arrived when they said they would, were careful around the beds and "
                "left the lawn tidy. Fair price for the amount of work.",
                cost="500_2000", named=True),
    )  # fmt: skip
    _approve(c, first)
    _photo(
        c,
        "owner",
        first,
        "Mulched beds after the spring clean-up (generated picture)",
        (70, 130, 70),
    )
    second = _write(
        c, "owner_b", LANDSCAPER, "Landscaping",
        **_work(c, 2, 4, "Weekly mowing",
                "Reliable mowing all summer. Once missed a week after heavy rain but called ahead.",
                cost="under_500"),
    )  # fmt: skip
    _approve(c, second)
    plumber = _write(
        c, "joint_a", PLUMBER, "Plumbing",
        **_work(c, 4, 5, "Replaced a water heater",
                "Same-day visit, clear quote before starting and a clean job. Would call again.",
                cost="500_2000", named=True),
    )  # fmt: skip
    _approve(c, plumber)
    _photo(c, "joint_a", plumber, "", (90, 110, 160))

    # The same plumber listed twice by a neighbour: waiting, and a duplicate to merge.
    dup_user = c.u("owner_arc")
    reviews.submit_review(
        actor=dup_user,
        vendor=None,
        new_vendor={"name": DUPLICATE, "trade": VendorTrade.objects.get(name="Plumbing")},
        lot=reviews.writer_lots(dup_user)[0],
        **_work(c, 1, 4, "Fixed a leaking pipe",
                "Found the leak quickly and fixed it the same afternoon. Tidy and polite.",
                cost="under_500"),
    )  # fmt: skip

    # A new review of an approved business, waiting for the board.
    _write(
        c, "owner_late", LANDSCAPER, "Landscaping",
        **_work(c, 1, 3, "Hedge trimming",
                "Decent work but they left clippings on the driveway and had to be reminded.",
                hire=False, cost="under_500"),
    )  # fmt: skip

    # An approved review with an edit waiting.
    edited = _write(
        c, "authorized", ROOFER, "Roofing",
        **_work(c, 6, 4, "Roof repair after a storm",
                "Quick response after the storm and a neat repair. The bill matched the quote.",
                cost="2000_10000"),
    )  # fmt: skip
    _approve(c, edited)
    reviews.edit_review(
        actor=c.u("authorized"),
        review=edited,
        **_work(c, 6, 5, "Roof repair after a storm",
                "Quick response after the storm and a neat repair. The bill matched the quote. "
                "They also checked the gutters at no charge.",
                cost="2000_10000"),
    )  # fmt: skip

    # A photo added later to an approved review: waiting on its own.
    _photo(
        c,
        "authorized",
        edited,
        "The repaired roof edge (generated picture)",
        (150, 90, 70),
        decide=False,
    )

    # A declined review with the board's reason.
    declined = _write(
        c, "tenant", ROOFER, "Roofing",
        **_work(c, 5, 1, "Gutter job",
                "Do not use them. The owner's neighbor said they were rude to everyone.",
                hire=False),
    )  # fmt: skip
    reviews.decide(
        actor=staff(c, declined, decide=True),
        review=declined,
        approve=False,
        reason="Please write about your own experience, not what a neighbor said.",
    )

    # A reported review: stays up until the board decides.
    reviews.report(
        actor=c.u("tenant"),
        review=second,
        reason="The mowing day is wrong: they came on Thursdays, not Mondays.",
    )
