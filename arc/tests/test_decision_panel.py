"""WD-BOARD-010 / WP-BOARD-003 / WP-BOARD-004 (0.68.0): one decision panel
under the step banner (your private opinion and the formal votes so far; the
vote form is under the description since 2026-12-11); messages, history and
neighbors fold away; the applicant sees no panel and no votes."""

import html

import pytest
from django.urls import reverse

from arc import services
from arc.models import ArcState
from arc.tests.test_two_votes_send_back import _denied, in_review, w  # noqa: F401

pytestmark = pytest.mark.django_db


def _page(client, who, req):
    client.force_login(who)
    return client.get(reverse("arc_detail", args=[req.pk])).content.decode()


def test_reviewer_gets_one_panel_at_the_top(client, w):  # noqa: F811
    req = in_review(w)
    page = _page(client, w["r1"], req)
    panel = page.split('data-testid="arc-decision-panel"')[1].split("</section>")[0]
    assert "Your review" in panel
    assert 'data-testid="votes-so-far"' in panel and "0 of 2 matching votes" in panel
    assert "you have not voted" in panel
    # The vote itself is in the wide column under the description (owner 2026-12-11: no
    # empty hole beside a tall panel); the panel links to it.
    assert 'href="#vote"' in panel
    assert reverse("arc_decide", args=[req.pk, "decision"]) not in panel
    vote = page.split('data-testid="arc-vote-form"')[1].split("</section>")[0]
    assert reverse("arc_decide", args=[req.pk, "decision"]) in vote
    assert "Give a private opinion first (optional)" in vote
    assert "It is not a vote and does not decide the request" in vote
    main = page[page.index('class="item-main"') : page.index('class="item-side"')]
    assert 'data-testid="arc-vote-form"' in main
    assert main.index(req.description) < main.index('data-testid="arc-vote-form"')
    # The panel comes before the description and the folded sections (0.73.0:
    # in the page's top part, beside the conversation on a wide screen).
    assert page.index('data-testid="arc-decision-panel"') < page.index(req.description)
    top = page[page.index('class="item-top"') : page.index('class="item-main"')]
    assert 'data-testid="arc-decision-panel"' in top
    for fold in ("fold-messages", "fold-history", "fold-neighbors"):
        assert f'data-testid="{fold}"' in page
    assert "Reviewer positions" not in page


def test_votes_so_far_counts_matching_votes_and_names_people(client, w):  # noqa: F811
    req = in_review(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl §9.3", actor=w["r1"]
    )
    page = _page(client, w["r1"], req)
    panel = page.split('data-testid="arc-decision-panel"')[1].split("</section>")[0]
    assert "1 of 2 matching votes" in panel and "you voted:" in panel
    assert w["r1"].email not in panel  # names, never login emails
    page = _page(client, w["r2"], req)
    panel = page.split('data-testid="arc-decision-panel"')[1].split("</section>")[0]
    assert "1 of 2 matching votes" in panel and "you have not voted" in panel


def test_the_applicant_and_a_recused_neighbor_get_no_panel(client, w):  # noqa: F811
    req = in_review(w)
    services.decide(
        req, outcome=ArcState.DENIED, reasons="Too tall", citation="Decl §9.3", actor=w["r1"]
    )
    page = _page(client, w["owner"], req)
    assert 'data-testid="arc-decision-panel"' not in page
    assert 'data-testid="vote-tally"' not in page
    # The vote form is its own section now (0.93.0): never on the applicant's page.
    assert 'data-testid="arc-vote-form"' not in page
    assert reverse("arc_decide", args=[req.pk, "decision"]) not in page
    # The applicant's messages are open for them.
    assert 'data-testid="fold-messages" open' in page


def test_a_recused_neighbor_reviewer_and_the_manager_get_no_vote_form(client, w):  # noqa: F811
    """0.93.0 review: the vote form moved out of the decision panel into its own
    section; a reviewer whose home is affected and the manager never get it."""
    from community.models import Role
    from community.tests.factories import make_member

    req = in_review(w)
    decide = reverse("arc_decide", args=[req.pk, "decision"])
    for who in (w["neighbor_reviewer"], make_member(roles=[Role.MANAGER])):
        page = _page(client, who, req)
        assert 'data-testid="arc-vote-form"' not in page, who
        assert decide not in page, who


def test_the_vote_form_says_the_owner_reads_an_approvals_comment(client, w):  # noqa: F811
    req = in_review(w)
    page = html.unescape(_page(client, w["r1"], req))
    vote = page.split('data-testid="arc-vote-form"')[1].split("</section>")[0]
    assert "Reasons or comments (the owner reads them)" in vote
    assert "an approval too, and can't be changed once it is decided" in vote
    assert "For reviewers only, use the private opinion below or an internal note" in vote
    # And it is so: both approvals' words are on the decision the owner reads.
    for who, words in (("r1", "Looks good"), ("r2", "Enjoy the deck")):
        services.decide(req, outcome=ArcState.APPROVED, reasons=words, actor=w[who])
    owner = _page(client, w["owner"], req)
    assert "Looks good" in owner and "Enjoy the deck" in owner


def test_the_appeal_form_says_the_owner_reads_the_reasons(client, w):  # noqa: F811
    req = _denied(w, [w["r1"], w["r2"]])
    page = html.unescape(_page(client, w["b1"], req))
    vote = page.split('data-testid="arc-vote-form"')[1].split("</section>")[0]
    assert "Reasons (the owner reads them)" in vote
    assert "For the board and reviewers only, use an internal note under Messages" in vote
