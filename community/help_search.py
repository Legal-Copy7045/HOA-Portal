"""Search providers: the how-tos and the "How it works" help pages (D73, core.search).

The how-tos (community/howtos.py) are found by the words of the task, each on its own
("approve invoice", "how do I add a vendor"), with the finder the help assistant falls back on:
no AI. Only tasks the person may take are searched.

Same rule as the pages themselves: only topics this person may open
(community.help.may_open), and the whole area leaves search while the help
feature is off (its url name is the Help page). Each page is searched as it
reads today, numbers and the board's own words included.
"""

from django.urls import reverse

from community import help as helpdocs
from community.terms import term_text
from core import policy
from core.search import LIMIT, Result, contains, register, snippet


@register("help", "Help", url_name="help")
def help_pages(user, q):
    out = []
    for topic in helpdocs.topics_for(user):
        text = helpdocs.plain_text(topic)
        if not contains(q, text):
            continue
        out.append(
            Result(
                title=topic.title,
                url=reverse("help_topic", args=[topic.slug]),
                snippet=snippet(q, text.split("\n", 2)[-1], term_text(topic.summary)),
                detail="Help",
            )
        )
    return out[:LIMIT]


@register("howtos", "How to", url_name="help")
def howto_steps(user, q):
    from community import howtos
    from community.assistant import search_howtos

    if not policy.can(user, "help.view"):
        return []
    mine = [howtos.get(k) for k in howtos.keys_for(user, board_view=True)]
    return [
        Result(
            title=h.title,
            url=reverse("howto", args=[h.key]),
            snippet=snippet(q, " ".join(h.text.split())),
            detail="How-to",
        )
        for h in search_howtos(q, mine, near=False)[:LIMIT]
    ]
