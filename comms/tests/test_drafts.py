"""Save as draft on announcements, corrections, urgent texts and replies (D-DRAFTS,
owner 2026-12-25)."""

from __future__ import annotations

import datetime

import pytest
from django.core import mail
from django.urls import reverse

from comms import drafts
from comms.models import Announcement, SavedDraft, ThreadMessage, UrgentNotice
from comms.tests.test_announcement_preview import FORM, _no_worker  # noqa: F401
from comms.tests.test_sms import fake  # noqa: F401
from community.tests.factories import LotFactory, make_member
from core.models import FeatureSetting
from operations import services as operations

pytestmark = pytest.mark.django_db
SAVE = {"step": "save_draft"}


@pytest.fixture
def board():
    return make_member(board=True)


def test_an_unfinished_announcement_is_kept_and_nothing_goes_out(client, board):
    client.force_login(board)
    url = reverse("announcements")
    page = client.post(
        url, {"title": "Pool", "body": "", "audience": "members", "also_mail": "on"} | SAVE,
        follow=True,
    ).content.decode()  # fmt: skip
    draft = SavedDraft.objects.get()
    assert draft.data == {"title": "Pool", "audience": "members", "also_mail": "on"}
    assert "Saved as a draft" in page and 'data-testid="drafts"' in page
    assert not Announcement.objects.exists() and not mail.outbox
    opened = client.get(f"{url}?draft={draft.pk}").content.decode()
    assert f'name="draft" value="{drafts.ref(draft)}"' in opened and 'value="Pool"' in opened
    # Saved again it is the same draft; published it is gone.
    client.post(
        url, {"title": "Pool opens", "audience": "members", "draft": drafts.ref(draft)} | SAVE
    )
    assert SavedDraft.objects.get().data["title"] == "Pool opens"
    data = {k: v for k, v in FORM.items() if k != "also_mail"} | {
        "draft": drafts.ref(SavedDraft.objects.get())
    }
    client.post(url, data)
    assert Announcement.objects.count() == 1 and not SavedDraft.objects.exists()


def test_nothing_written_is_nothing_to_keep(client, board):
    client.force_login(board)
    answer = client.post(reverse("announcements"), {"audience": "members", "title": "  "} | SAVE)
    assert "Write something first" in answer.content.decode()
    assert not SavedDraft.objects.exists()


def test_a_draft_is_only_its_writers(client, board):
    draft = drafts.save(board, drafts.ANNOUNCEMENT, {"title": "Private words"})
    client.force_login(make_member(board=True))
    url = reverse("announcements")
    page = client.get(f"{url}?draft={draft.pk}").content.decode()
    assert "Private words" not in page and 'data-testid="drafts"' not in page
    gone = reverse("draft_delete", args=["announcement", draft.pk])
    assert client.post(gone).status_code == 404
    client.post(url, {"title": "Mine", "draft": drafts.ref(draft)} | SAVE)
    draft.refresh_from_db()
    assert draft.data["title"] == "Private words"  # never written over by another's id
    client.force_login(board)
    assert client.get(gone).status_code == 405
    client.post(gone)
    assert not SavedDraft.objects.filter(pk=draft.pk).exists()


def test_who_may_not_publish_keeps_no_draft(client):
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.post(reverse("announcements"), {"title": "x"} | SAVE).status_code == 403
    assert client.post(reverse("urgent_notice"), {"message": "x"} | SAVE).status_code == 404
    assert not SavedDraft.objects.exists()


def test_a_correction_keeps_one_draft(client, board):
    news = Announcement.objects.create(title="Pool", body="May 1", published_by=board)
    client.force_login(board)
    url = reverse("announcement_correct", args=[news.pk])
    drafts.save(board, drafts.CORRECTION, {"title": "Newer", "body": "A"}, key=str(news.pk))
    page = client.post(url, {"title": "Older", "body": "B"} | SAVE, follow=True).content.decode()
    assert SavedDraft.objects.get().data == {"title": "Newer", "body": "A\n\nOlder\nB"}
    assert "these words are below it" in page
    SavedDraft.objects.all().delete()
    client.post(url, {"title": "Correction: Pool", "body": "May 2"} | SAVE)
    opened = drafts.ref(SavedDraft.objects.get())
    client.post(url, {"title": "Correction: Pool", "body": "May 3", "draft": opened} | SAVE)
    assert SavedDraft.objects.get().data["body"] == "May 3"
    assert "May 3" in client.get(reverse("announcement_detail", args=[news.pk])).content.decode()
    client.post(
        url,
        {
            "title": "Correction: Pool",
            "body": "May 3",
            "draft": drafts.ref(SavedDraft.objects.get()),
        },
    )
    assert Announcement.objects.count() == 2 and not SavedDraft.objects.exists()


def test_an_urgent_text_is_kept_without_texting_anyone(client, board, monkeypatch):
    monkeypatch.setattr("core.features.enabled", lambda *a, **k: True)
    client.force_login(board)
    url = reverse("urgent_notice")
    client.post(url, {"message": "Water is off"} | SAVE)
    draft = SavedDraft.objects.get(kind=drafts.URGENT_TEXT)
    assert not UrgentNotice.objects.exists()
    assert "Water is off</textarea>" in client.get(f"{url}?draft={draft.pk}").content.decode()


def test_a_reply_is_kept_on_its_thread_and_goes_when_it_is_sent(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    obj = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Fence", description="Details",
        share_with_household=False, actor=owner,
    )  # fmt: skip
    kind, page = "request", reverse("request_detail", args=[obj.pk])
    client.force_login(owner)
    url = reverse("thread_post", args=[kind, obj.pk])
    client.post(url, {"body": "Half a thought"} | SAVE)
    assert SavedDraft.objects.get().key == f"{kind}-{obj.pk}"
    shown = client.get(page).content.decode()
    assert "Half a thought</textarea>" in shown and 'data-testid="draft-kept"' in shown
    assert not ThreadMessage.objects.exists()
    # Another message (a saved reply) leaves it; the one its box was filled from takes it.
    client.post(url, {"body": "Something else"})
    draft = SavedDraft.objects.get()
    assert f'name="draft" value="{drafts.ref(draft)}"' in shown
    client.post(url, {"body": "The whole thought", "draft": drafts.ref(draft)})
    assert ThreadMessage.objects.count() == 2 and not SavedDraft.objects.exists()
    client.force_login(make_member(lots=[LotFactory()]))
    assert client.post(url, {"body": "x"} | SAVE).status_code == 404


def test_at_most_twenty(board):
    for n in range(drafts.MOST):
        drafts.save(board, drafts.ANNOUNCEMENT, {"title": str(n)})
    with pytest.raises(drafts.DraftError, match="Delete one first"):
        drafts.save(board, drafts.ANNOUNCEMENT, {"title": "one more"})


def test_too_long_is_refused_and_never_cut(client, board):
    client.force_login(board)
    words = "x" * (drafts.MAX_CHARS + 1)
    page = client.post(
        reverse("announcements"), {"title": "Pool", "body": words, "audience": "members"} | SAVE
    ).content.decode()
    assert "too long to keep" in page and words in page and not SavedDraft.objects.exists()
    # The words are only on this page: the panel is open and leaving asks.
    assert 'id="publish" open' in page and "data-unsaved" in page
    news = Announcement.objects.create(title="Pool", body="May 1", published_by=board)
    page = client.post(
        reverse("announcement_correct", args=[news.pk]),
        {"title": "Correction", "body": words} | SAVE,
    ).content.decode()
    assert words in page and 'id="correct" open' in page and "data-unsaved" in page


def test_a_reply_or_correction_draft_can_be_deleted(client, board):
    news = Announcement.objects.create(title="Pool", body="May 1", published_by=board)
    lot = LotFactory()
    obj = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Fence", description="Details",
        share_with_household=False, actor=make_member(lots=[lot]),
    )  # fmt: skip
    client.force_login(board)
    for kind, key, page in (
        ("correction", str(news.pk), reverse("announcement_detail", args=[news.pk])),
        ("reply", f"request-{obj.pk}", reverse("request_detail", args=[obj.pk])),
    ):
        draft = drafts.save(board, kind, {"body": "Words"}, key=key)
        gone = reverse("draft_delete", args=[kind, draft.pk])
        assert gone in client.get(page).content.decode()
        assert client.post(gone).url == page
    assert not SavedDraft.objects.exists()


def test_a_correction_somebody_else_posted_first_leaves_the_words_to_copy(client, board):
    news = Announcement.objects.create(title="Pool", body="May 1", published_by=board)
    drafts.save(board, drafts.CORRECTION, {"body": "It is May 9"}, key=str(news.pk))
    client.force_login(make_member(board=True))
    client.post(
        reverse("announcement_correct", args=[news.pk]), {"title": "Correction", "body": "May 2"}
    )
    client.force_login(board)
    page = client.get(reverse("announcement_detail", args=[news.pk])).content.decode()
    assert "It is May 9" in page and "was never posted" in page and 'id="correct"' not in page


def test_an_internal_note_never_fills_a_public_box(client):
    lot = LotFactory()
    owner = make_member(lots=[lot])
    obj = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Fence", description="Details",
        share_with_household=False, actor=owner,
    )  # fmt: skip
    # Written while on the board; an owner like any other now.
    drafts.save(
        owner, drafts.REPLY, {"body": "Between us", "internal": "on"}, key=f"request-{obj.pk}"
    )
    client.force_login(owner)
    page = client.get(reverse("request_detail", args=[obj.pk])).content.decode()
    assert "Between us" in page and "Between us</textarea>" not in page
    url = reverse("thread_post", args=["request", obj.pk])
    client.post(url, {"body": "Another", "internal": "on"} | SAVE)
    assert SavedDraft.objects.get().data["body"] == "Between us"


def test_who_may_only_read_a_thread_keeps_no_draft(client, monkeypatch):
    from comms import threads

    lot = LotFactory()
    owner = make_member(lots=[lot])
    obj = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Fence", description="Details",
        share_with_household=False, actor=owner,
    )  # fmt: skip
    monkeypatch.setattr(threads, "access", lambda *a, **k: threads.Access(read=True))
    client.force_login(owner)
    client.post(reverse("thread_post", args=["request", obj.pk]), {"body": "x"} | SAVE)
    assert not SavedDraft.objects.exists()


def test_a_choice_no_longer_offered_is_said(client, board, monkeypatch):
    monkeypatch.setattr("core.features.enabled", lambda *a, **k: True)
    draft = drafts.save(
        board, drafts.URGENT_TEXT, {"message": "Water is off", "link": "announcement:999999"}
    )
    client.force_login(board)
    page = client.get(f"{reverse('urgent_notice')}?draft={draft.pk}").content.decode()
    assert "what you chose for link to isn" in page


def test_a_draft_left_alone_goes_after_sixty_days(board):
    from django.utils import timezone

    from comms.tasks import reconcile_sends

    old = drafts.save(board, drafts.ANNOUNCEMENT, {"title": "Old"})
    new = drafts.save(board, drafts.ANNOUNCEMENT, {"title": "New"})
    for draft, days in ((old, drafts.KEEP_DAYS + 1), (new, drafts.KEEP_DAYS - 1)):
        SavedDraft.objects.filter(pk=draft.pk).update(
            saved_at=timezone.now() - datetime.timedelta(days=days)
        )
    reconcile_sends(0)
    assert list(SavedDraft.objects.all()) == [new]


def test_a_reply_draft_shows_where_its_writer_cannot_post_now(client, monkeypatch):
    from comms import threads

    lot = LotFactory()
    owner = make_member(lots=[lot])
    obj = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Fence", description="Details",
        share_with_household=False, actor=owner,
    )  # fmt: skip
    draft = drafts.save(owner, drafts.REPLY, {"body": "Half a thought"}, key=f"request-{obj.pk}")
    monkeypatch.setattr(threads, "access", lambda *a, **k: threads.Access(read=True))
    client.force_login(owner)
    page = client.get(reverse("request_detail", args=[obj.pk])).content.decode()
    assert "Half a thought" in page and "Write a message" not in page
    assert reverse("draft_delete", args=["reply", draft.pk]) in page


def test_a_preview_as_an_owner_never_shows_the_viewers_draft(board, monkeypatch):
    from types import SimpleNamespace

    from comms.templatetags.saved_replies import draft_reply

    drafts.save(board, drafts.REPLY, {"body": "Between us"}, key="request-7")
    ask = ({"user": board}, "request", SimpleNamespace(pk=7), SimpleNamespace(post_internal=False))
    assert draft_reply(*ask, "")["draft"].data["body"] == "Between us"
    monkeypatch.setattr("core.preview.current_for", lambda user: object())
    assert draft_reply(*ask, "") == {}


def test_a_refused_send_still_asks_before_leaving(client, board):
    client.force_login(board)
    page = client.post(reverse("announcements"), {"title": "", "body": "Words"}).content.decode()
    assert "data-unsaved" in page and 'data-testid="drafts"' not in page
    assert "data-unsaved" not in client.get(reverse("announcements")).content.decode()


def test_a_correction_posted_second_keeps_its_words_and_says_why(client, board):
    news = Announcement.objects.create(title="Pool", body="May 1", published_by=board)
    url = reverse("announcement_correct", args=[news.pk])
    client.force_login(make_member(board=True))
    client.post(url, {"title": "Correction: Pool", "body": "May 2"})
    client.force_login(board)
    for title in ("Correction: Pool", ""):  # an incomplete one too
        page = client.post(url, {"title": title, "body": "It is May 9"}).content.decode()
        assert "It is May 9" in page and "What you wrote was not posted" in page
    page = client.post(url, {"title": "Correction: Pool", "body": "May 9"}).content.decode()
    assert "already has a correction" in page
    # Their own correction pressed twice was posted: nothing says otherwise.
    page = client.post(url, {"title": "Correction: Pool", "body": "May 2"}).content.decode()
    assert "What you wrote was not posted" not in page
    assert Announcement.objects.count() == 2


def test_words_with_no_box_any_more_are_shown(client, board):
    draft = drafts.save(
        board, drafts.ANNOUNCEMENT, {"title": "Pool", "text_message": "Pool closed today"}
    )
    client.force_login(board)  # texting is off: the form has no box for it
    page = client.get(f"{reverse('announcements')}?draft={draft.pk}").content.decode()
    assert "Pool closed today" in page and page.index('data-testid="drafts"') < page.index(
        'id="publish"'
    )


def test_a_page_opened_earlier_never_loses_newer_words(client, board):
    client.force_login(board)
    url = reverse("announcements")
    draft = drafts.save(board, drafts.ANNOUNCEMENT, {"title": "First"})
    opened = drafts.ref(draft)
    newer = {"title": "Newer", "body": "Words", "draft": opened}
    client.post(url, newer | SAVE)
    # Saved from the older page: both are kept. A refused send names the page it came from.
    client.post(url, {"title": "Older", "draft": opened} | SAVE)
    assert set(SavedDraft.objects.values_list("data__title", flat=True)) == {"Newer", "Older"}
    page = client.post(url, {"title": "", "body": "x", "draft": opened}).content.decode()
    assert f'name="draft" value="{opened}"' in page
    data = {k: v for k, v in FORM.items() if k != "also_mail"} | {"draft": opened}
    client.post(url, data)
    assert Announcement.objects.count() == 1 and SavedDraft.objects.count() == 2


def test_an_older_reply_goes_below_the_newer_one_and_stays_internal(board):
    def keep(**post):
        return drafts.save(board, drafts.REPLY, post, key="request-7")

    first = keep(body="Between us", internal="on")
    keep(body="Hello")  # a page from before the first was saved
    draft = SavedDraft.objects.get()
    assert draft.data == {"body": "Between us\n\nHello", "internal": "on"}
    drafts.done(board, drafts.REPLY, "request-7", drafts.ref(first))
    assert SavedDraft.objects.exists()
    keep(body="Hello")  # pressed twice: once is enough
    assert SavedDraft.objects.get().data["body"] == "Between us\n\nHello"
    keep(body="Hell")  # words found inside the others are still words of their own
    assert SavedDraft.objects.get().data["body"].endswith("Hello\n\nHell")
    with pytest.raises(drafts.DraftError, match="Nothing was changed"):
        keep(body="x" * drafts.MAX_CHARS)
    drafts.done(board, drafts.REPLY, "request-7", drafts.ref(SavedDraft.objects.get()))
    assert not SavedDraft.objects.exists()


def test_a_refused_urgent_text_keeps_its_words_as_a_draft(client, board, fake, monkeypatch):  # noqa: F811
    """#789: the announcement is out and its draft gone, so the text's words are kept."""
    from comms import sms

    def refuse(**kwargs):
        raise sms.SmsError("Nobody has opted in.")

    monkeypatch.setattr(sms, "send_urgent_notice", refuse)
    monkeypatch.setattr("community.services.sms_recipients", lambda: ["+12155550123"])
    FeatureSetting.objects.create(key="sms", enabled=True)
    client.force_login(board)
    data = {k: v for k, v in FORM.items() if k != "also_mail"}
    data |= {"urgent": "on", "send_text": "on", "text_message": "Water off tonight"}
    page = client.post(reverse("announcements"), data, follow=True).content.decode()
    kept = SavedDraft.objects.get()
    assert (kept.kind, kept.data["message"]) == (drafts.URGENT_TEXT, "Water off tonight")
    assert kept.data["link"] == f"announcement:{Announcement.objects.get().pk}"
    assert "no text was sent" in page and "kept as a draft" in page


def test_a_reply_that_is_refused_is_given_back(client, monkeypatch):
    from comms import threads

    owner = make_member(lots=[lot := LotFactory()])
    req = operations.submit_request(
        lot=lot, request_type="maintenance", subject="Gate", description="Stuck",
        share_with_household=False, actor=owner,
    )  # fmt: skip

    def refuse(*args, **kwargs):
        raise threads.ThreadError("This request is closed.")

    monkeypatch.setattr(threads, "post", refuse)
    client.force_login(owner)
    url = reverse("thread_post", args=["request", req.pk])
    page = client.post(url, {"body": "It sticks <again>"}, follow=True).content.decode()
    assert "This request is closed. You wrote: It sticks &lt;again&gt;" in page
