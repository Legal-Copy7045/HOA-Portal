"""Search insight on Site use (0.78.0, owner 2026-12-05).

"I would like to understand what is being searched for and how people are
using the search feature": searches per day by role and device, the share
with no results and with a result opened (and of which type), and the words
searched, only when 3 or more searches used them. Words are cleaned before
anything is kept, kept 90 days, and never stored with a person, lot, role or
device; Clarity never loads on a search address."""

from __future__ import annotations

import datetime
import logging
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone

from analytics import recorder, services
from analytics.models import DailyCount, SearchWord
from audit.models import AuditEvent
from community.models import CommunityProfile, Role
from community.tests.factories import LotFactory, make_member

pytestmark = pytest.mark.django_db

PHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
DESKTOP_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
HOST = "testserver"


@pytest.fixture(autouse=True)
def recording(settings):
    settings.SITE_USE_RECORDING = True


@pytest.fixture
def owner():
    return make_member(lots=[LotFactory()])


@pytest.fixture
def board():
    return make_member(board=True, lots=[LotFactory()])


def _count(**kw) -> int:
    return sum(DailyCount.objects.filter(**kw).values_list("count", flat=True))


def _words(found=None) -> dict[str, int]:
    qs = SearchWord.objects.all()
    if found is not None:
        qs = qs.filter(found=found)
    out: dict[str, int] = {}
    for w in qs:
        out[w.word] = out.get(w.word, 0) + w.count
    return out


def _search(client, q, **kw):
    return client.get(reverse("search"), {"q": q}, **kw)


# --- Cleaning the words before anything is kept ---------------------------------------------


@pytest.mark.parametrize(
    ("query", "words"),
    [
        ("  Pool HOURS ", ["pool", "hours"]),
        ("pool pool Pool", ["pool"]),
        ("12 Maple Lane", ["maple", "lane"]),
        ("lot 7", ["lot"]),
        ("pat.doe@example.com fence", ["fence"]),
        ("call (610) 555-0142 or 610.555.0142 or +1-610-555-0142", ["call", "or"]),
        ("555-CALL plumber", ["plumber"]),
        ("acct# A12345 dues", ["acct", "dues"]),
        ("www.example.org trash", ["trash"]),
        ('"budget," (reserves)', ["budget", "reserves"]),
        ("o'brien's x-ray", ["o'brien's", "x-ray"]),
        ("a b c", []),
        ("x" * 31 + " deck", ["deck"]),
        ("one two three four five six seven eight nine ten", 8),
    ],
    ids=[
        "case-and-spaces",
        "each-word-once",
        "house-number",
        "lot-number",
        "email",
        "phones",
        "phone-word",
        "account-number",
        "web-address",
        "punctuation",
        "apostrophe-and-hyphen",
        "too-short",
        "too-long",
        "at-most-8",
    ],
)
def test_words_are_lower_cased_trimmed_and_stripped_of_numbers_emails_and_phones(query, words):
    got = services.search_words(query)
    if isinstance(words, int):
        assert len(got) == words
    else:
        assert got == words
    for word in got:
        assert word == word.lower().strip()
        assert "@" not in word and not any(ch.isdigit() for ch in word)


def test_a_search_records_its_cleaned_words_and_counts_by_role_and_device(client, owner):
    client.force_login(owner)
    assert _search(client, "Who 610-555-0142 pat@example.com 12", HTTP_USER_AGENT=PHONE_UA)
    row = DailyCount.objects.get(kind="search")
    assert (row.name, row.role, row.device, row.count) == ("search", "owner", "phone", 1)
    assert _words() == {"who": 1}
    # Nothing else of the query is kept anywhere in the counts.
    stored = " ".join(f"{r.name} {r.to_name}" for r in DailyCount.objects.all()) + " ".join(
        SearchWord.objects.values_list("word", flat=True)
    )
    for piece in ("610", "555", "0142", "pat", "example", "12"):
        assert piece not in stored


def test_no_person_account_or_lot_is_stored_with_a_word_or_count():
    fields = {f.name for f in SearchWord._meta.get_fields()}
    assert fields == {"id", "day", "word", "found", "count"}
    fields = {f.name for f in DailyCount._meta.get_fields()}
    assert not fields & {"user", "user_id", "person", "lot", "account", "ip", "session", "query"}


def test_a_search_with_no_results_is_counted_and_its_words_kept_apart(client, owner):
    client.force_login(owner)
    _search(client, "zzqx nothing")
    assert _count(kind="search") == 1
    assert _count(kind="search_empty") == 1
    assert _words(found=False) == {"zzqx": 1, "nothing": 1}
    assert _words(found=True) == {}


def test_a_too_short_or_empty_search_is_not_counted(client, owner):
    client.force_login(owner)
    client.get(reverse("search"))
    _search(client, "a")
    assert not DailyCount.objects.filter(kind__startswith="search").exists()
    assert not SearchWord.objects.exists()


def test_words_are_written_with_one_upsert_per_day(client, owner):
    client.force_login(owner)
    for _ in range(3):
        _search(client, "who can")
    assert SearchWord.objects.count() == 2
    assert _words() == {"who": 3, "can": 3}


# --- Opened results -------------------------------------------------------------------------


def test_opening_a_result_counts_once_per_search_and_by_type(client, owner):
    client.force_login(owner)
    response = _search(client, "who can")
    assert reverse("who_can_do_what") in response.content.decode()
    referer = f"http://{HOST}{reverse('search')}?q=who+can"
    client.get(reverse("who_can_do_what"), HTTP_REFERER=referer)
    # Back to the results and a second result opened: one search, two opens.
    client.get(reverse("who_can_do_what"), HTTP_REFERER=referer)
    assert _count(kind="search_opened") == 1
    assert _count(kind="search_result", name="pages") == 2
    # A page reached from the search page some other way (the menu) is not a result.
    client.get(reverse("help"), HTTP_REFERER=referer)
    assert _count(kind="search_result") == 2


def test_a_board_member_opening_a_home_counts_as_a_home(client, board):
    lot = LotFactory(street_address="14 Quillfeather Court")
    client.force_login(board)
    _search(client, "quillfeather")
    client.get(
        reverse("lot_detail", args=[lot.pk]),
        HTTP_REFERER=f"http://{HOST}{reverse('search')}?q=quillfeather",
    )
    assert _count(kind="search_result", name="lots", role="board") == 1
    data = services.report(actor=board, filters=services.parse_filters({}))
    assert data["search"]["types"][0]["label"] == "Homes"


def test_opening_without_a_search_counts_nothing(client, owner):
    client.force_login(owner)
    client.get(
        reverse("who_can_do_what"), HTTP_REFERER=f"http://{HOST}{reverse('search')}?q=who+can"
    )
    assert not DailyCount.objects.filter(kind__in=["search_opened", "search_result"]).exists()


# --- Off, preview and faults ------------------------------------------------------------------


def test_nothing_is_recorded_when_site_use_is_off(client, owner, settings):
    settings.SITE_USE_RECORDING = False
    client.force_login(owner)
    _search(client, "who can")
    client.get(
        reverse("who_can_do_what"), HTTP_REFERER=f"http://{HOST}{reverse('search')}?q=who+can"
    )
    assert not DailyCount.objects.exists()
    assert not SearchWord.objects.exists()
    assert recorder.SEARCH_KEY not in client.session


def test_the_board_previewing_as_an_owner_is_not_counted(client, board):
    lot = LotFactory()
    make_member(lots=[lot])
    client.force_login(board)
    client.post(reverse("owner_preview_start"), {"lot": lot.pk})
    DailyCount.objects.all().delete()
    _search(client, "who can")
    assert not DailyCount.objects.exists()
    assert not SearchWord.objects.exists()


def test_a_failed_word_write_never_breaks_the_search(client, owner, caplog):
    client.force_login(owner)
    with (
        mock.patch.object(recorder, "WORD_UPSERT", "SELECT nonsense FROM nowhere"),
        caplog.at_level(logging.WARNING),
    ):
        assert _search(client, "who can").status_code == 200
    assert _count(kind="search") == 1
    assert "search words dropped" in caplog.text
    assert "who can" not in caplog.text


def test_logs_and_audit_carry_no_search_text(client, owner, caplog):
    client.force_login(owner)
    with caplog.at_level(logging.DEBUG):
        _search(client, "quillfeather")
        _search(client, "quillfeather")
    assert "quillfeather" not in caplog.text
    for event in AuditEvent.objects.all():
        assert "quillfeather" not in str(event.metadata)


# --- The Search section of Site use -----------------------------------------------------------


def _seed(kind="search", name="search", role="owner", device="desktop", count=1, day=None):
    return DailyCount.objects.create(
        day=day or timezone.localdate(),
        kind=kind,
        name=name,
        role=role,
        device=device,
        count=count,
    )


def _word(word, count, found=True, day=None):
    return SearchWord.objects.create(
        day=day or timezone.localdate(), word=word, found=found, count=count
    )


def _section(page: str) -> str:
    return page.split('data-testid="site-use-search"', 1)[1].split("</section>", 1)[0]


def test_a_word_is_shown_only_when_3_or_more_searches_used_it(client, board):
    yesterday = timezone.localdate() - datetime.timedelta(days=1)
    _seed(count=20)
    _word("pool", 2)
    _word("pool", 1, day=yesterday)  # 3 over the dates shown
    _word("fence", 2)
    _word("gazebo", 3, found=False)
    _word("gazebo", 1, found=False, day=yesterday)
    _word("hedge", 5)  # 5 searches, all on one day: not listed (R-2)
    _word("quilt", 2, found=False)
    client.force_login(board)
    section = _section(client.get(reverse("site_use")).content.decode())
    words = section.split('data-testid="site-use-search-words"', 1)[1].split("</ul>", 1)[0]
    empty = section.split('data-testid="site-use-search-empty-words"', 1)[1].split("</ul>", 1)[0]
    assert "pool" in words and "gazebo" in words
    assert "fence" not in section and "quilt" not in section and "hedge" not in section
    assert "gazebo" in empty and "pool" not in empty


def test_small_numbers_are_hidden_in_the_search_section(board):
    _seed(role="owner", device="desktop", count=10)
    _seed(role="board", device="desktop", count=4)
    _seed(role="tenant", device="phone", count=1)
    _seed(kind="search_empty", count=2)
    _seed(kind="search_opened", count=9)
    _seed(kind="search_result", name="documents", count=2)
    data = services.report(actor=board, filters=services.parse_filters({}))["search"]
    assert data["total"] == "15"
    day = data["days"][0]
    assert day["n"] == "15"
    roles = dict(zip(data["roles_seen"], day["roles"], strict=True))
    # The one tenant search is masked, and the next smallest (board) too.
    assert roles["Tenants"] == services.FEWER
    assert roles["Board"] == services.HIDDEN
    assert roles["Owners and account contacts"] == "10"
    assert day["devices"] == [services.FEWER, services.HIDDEN]
    assert data["empty"] == services.FEWER and data["empty_share"] == services.HIDDEN
    assert data["types"] == [{"label": "Documents", "n": services.FEWER}]


def test_no_results_and_opened_shares(board):
    _seed(count=20)
    _seed(kind="search_empty", count=5)
    _seed(kind="search_opened", count=12)
    _seed(kind="search_result", name="lots", count=8)
    _seed(kind="search_result", name="people", count=6)
    data = services.report(actor=board, filters=services.parse_filters({}))["search"]
    assert (data["empty"], data["empty_share"]) == ("5", "25%")
    assert (data["opened"], data["opened_share"]) == ("12", "60%")
    assert data["types"] == [{"label": "Homes", "n": "8"}, {"label": "People", "n": "6"}]


def test_the_page_shows_the_search_section(client, board):
    _seed(count=6)
    _seed(kind="search_empty", count=3)
    _word("pool", 4)
    _word("pool", 1, day=timezone.localdate() - datetime.timedelta(days=1))
    client.force_login(board)
    section = _section(client.get(reverse("site_use")).content.decode())
    assert "Searches per day" in section
    assert "Searches that found nothing" in section
    assert "pool" in section


def test_the_csv_export_includes_search_counts_but_no_words(client, board):
    _seed(count=6)
    _word("pool", 5)
    client.force_login(board)
    body = client.get(reverse("site_use_export")).content.decode()
    assert ",search,search," in body
    assert "pool" not in body


@pytest.mark.parametrize("who", ["owner", "manager", "auditor", "sysadmin", "arc"])
def test_only_the_board_sees_the_search_section(client, who):
    roles = {
        "manager": [Role.MANAGER],
        "auditor": [Role.AUDITOR],
        "sysadmin": [Role.SYSADMIN],
        "arc": [Role.ARC_REVIEWER],
    }
    _word("pool", 9)
    user = make_member(lots=[LotFactory()], roles=roles.get(who, []))
    client.force_login(user)
    response = client.get(reverse("site_use"))
    assert response.status_code in (403, 404)
    assert b"pool" not in response.content


# --- Keeping periods --------------------------------------------------------------------------


def test_words_are_deleted_after_90_days_and_counts_kept_13_months():
    today = timezone.localdate()
    _word("old", 5, day=today - datetime.timedelta(days=91))
    _word("recent", 5, day=today - datetime.timedelta(days=89))
    _seed(day=today - datetime.timedelta(days=91), count=5)
    assert services.prune(today=today) == 1
    assert list(SearchWord.objects.values_list("word", flat=True)) == ["recent"]
    assert DailyCount.objects.filter(kind="search").exists()
    event = AuditEvent.objects.get(action="analytics.pruned")
    assert "old" not in str(event.metadata) and "recent" not in str(event.metadata)


def test_the_daily_job_deletes_old_words():
    from analytics.tasks import prune_site_use

    _word("old", 5, day=timezone.localdate() - datetime.timedelta(days=120))
    assert prune_site_use(timestamp=0) == 1
    assert not SearchWord.objects.exists()


def test_words_older_than_90_days_are_not_shown_even_if_not_yet_deleted(board):
    _seed(count=5)
    _word("stale", 9, day=timezone.localdate() - datetime.timedelta(days=100))
    filters = services.parse_filters(
        {"from": (timezone.localdate() - datetime.timedelta(days=200)).isoformat()}
    )
    data = services.report(actor=board, filters=filters)["search"]
    assert data["words"] == []
    assert data["words_cut"] is True


# --- Never in Clarity -------------------------------------------------------------------------


def test_clarity_never_loads_on_the_search_page_with_a_query(client, owner):
    from community import clarity

    CommunityProfile.objects.update_or_create(
        pk=CommunityProfile.get().pk,
        defaults={"clarity_enabled": True, "clarity_project_id": "abcd1234ef"},
    )
    client.force_login(owner)
    response = _search(client, "who can")
    assert response.status_code == 200
    body = response.content.decode()
    assert "data-clarity" not in body and "js/clarity.js" not in body
    assert "clarity.ms" not in response.get("Content-Security-Policy", "")
    request = response.wsgi_request
    assert request.META["QUERY_STRING"]
    assert clarity.page_excluded(request) is True


@pytest.mark.parametrize(
    "query",
    [
        "\u4e94\u4e94\u4e94\u4e00\u4e8c\u4e00\u4e8c",  # a phone number in Chinese numerals
        "\u3007\u3007\u3007",
        "\u216b\u2163",  # Roman-numeral characters
        "half\u00bd",
        "pat\uff20example",  # full-width at sign
    ],
    ids=["chinese-numerals", "ideographic-zero", "roman-numerals", "fraction", "full-width-at"],
)
def test_numerals_that_are_not_decimal_digits_are_dropped_too(query):
    assert services.search_words(query) == []
