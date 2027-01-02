# The help assistant and AI usage (D-ASSISTANT, D-AI-USAGE)

Optional feature `help_assistant` (off by default; switching it on needs a second
board member: approval rule `assistant.turn_on`, `core.features.SECOND_PERSON_ON`).
Code: `community/assistant.py` (library, search, asking), `community/assistant_mine.py`
(answers from the person's own records), `community/assistant_views.py`,
`templates/community/assistant/`, `static/js/assistant.js`, `core/ai.py`
(`answer_question`, `ASSISTANT_SYSTEM`, `ASSISTANT_SCHEMA`), `core/ai_usage.py`.

## What it answers from

- The library (`AssistantPassage`), rebuilt when its fingerprint changes: every Help
  guide (one passage per task), the Help "How it works" pages (source `help`, one passage per
  section and the board's own words, read from today's rules; searched only for people who may
  open the page, at most `MAX_HELP_PASSAGES` (2) per answer; D-ASSISTANT-COMMON), the adopted governing documents (owners' visibility,
  not archived, no "Draft"/"Proposed" in the title; one passage per section and lettered
  item), and the portal's settings and approval rules (board view only).
- Who reads what (`assistant.allowed`): the guides the person may open (only the owners'
  guide in a board member's homeowner view); every adopted document; settings in the
  board view of the board and the manager. A question naming one document still searches
  every document and says when the named one is silent.
- Amendments: an amendment passage that names "Section N.N ... amended" carries
  `amends`; it is sent with any section it changes and shown beside it, newest first.
- The Community guide's filled topics and board answers (source `community`, everyone who may
  ask; "The Community guide" below, D-COMMUNITY-GUIDE).
- Step-by-step how-tos (`community/howtos.py`, D-ASSISTANT-HOWTO; "Guiding people through a
  task" below), picked by title and never in the library's table.
- Never the internet: no tools, no search grounding; the prompt allows only the numbered
  passages. Quotes are copied by the portal from stored text (the AI returns passage
  ids); a summary whose numbers (whole ones) or words the passages don't support is dropped, and one that
  allows what the rule forbids gives way to a pointer to the quote (`DOCUMENT_SAYS`); a source from a
  scan nobody compared says so.
- Sources, not text (D-ASSISTANT-SOURCES, owner 2026-12-28): an answer is the summary plus its
  sources by name, each a link to its page (`Answer.sources`; a manual has no page). The passages
  (`Answer.folded`) stay behind a closed "Read the exact words", never printed in the answer. Only
  the board's own **Exact answer** (`Answer.given`, a `qa-<n>` Community guide entry) shows in full:
  it is the answer. The scan warning stands beside the source, outside the fold. The conversation
  sent to the board names the sources too.

## What is sent to the AI

Only the question with personal details removed (`assistant.scrub`: emails, phone
numbers, community street addresses, names on the register, lot numbers, long numbers;
lot and house numbers in words too, but not counts such as "one of the lots", "two doors
down" or "one way", catch-up #308) and the passages. Nothing from the person's records. Names not on the register are
caught by `assistant.scrub_unknown_names` (catch-up 2026-12-18): a capitalised word inside a
sentence that the library never uses (days, months and holidays kept). Its limit: a name
that starts a sentence or is typed in lower case still goes.

## My-home answers (stage 2)

The AI only names an `intent` (`ai.ASSISTANT_INTENTS`); `assistant_mine.answer` fills the
answer from scoped records. Homeowner view: today's account only (`former_periods`
dropped), the person's own ARC requests from their own time (any age), their own open
requests, the next meeting, a statement download link, vendor ratings from published
reviews ("not a recommendation from the association"). Board view: ARC requests in
progress (recused ones left out) and My items waiting. The assistant never performs an
action (owner 2026-12-17): it answers and links to the page where the person acts.

### More live lookups (D-ASSISTANT-LOOKUPS, owner 2026-12-29, 0.234.0)

`community/assistant_lookups.py` (own and community records) and `community/assistant_board.py`
(the board's lists), both reached only through `assistant_mine.answer`. Each function mirrors one
page: its permission, its feature switch (`features.url_name_enabled`), its scoping and its
recusal; closed page, no answer (None).

- Own: `my_violations` (notices sent, own time, current homes), `my_payments` (received, taken
  back, refunded, bank payments on their way, a paused autopay), `waiting` in the homeowner view
  (My items' home side), closed requests when the question asks for them.
- Community: `events` (with the days named: this weekend, next month), `open_votes` (never a
  draft, a count or a choice), `announcements`, `decisions` (resolutions in force, approved
  minutes; the board's view adds the last board meeting's public motions and only counts private
  items), `funds` and `budget_status` (owners: exactly the parts of Budget and money switched on).
- Board view only: `past_due`, `unpaid_bills`, `home`, `violations`, `owner_requests`,
  `vendor_insurance` (ended, ends within 60 days, or none on file), `inspections`.
- `home` reads the lot number or address from the question as typed (`ask` passes `raw`); the AI
  gets the scrubbed question, so it never sees which home. No match, or two, asks which.
- A board list is `Mine.board`: `_answer_text` puts `BOARD_FIGURES` in place of its lines in a
  conversation sent to the board, since others of the member's home can read that request. The
  community's answers (events, decisions, announcements ...) are marked the same way for anyone
  with a board side or a committee, in either mode: theirs can hold what others may not read.
- Switching off a page an answer reads ends the carried conversation (`assistant_mine.PAGES`).
- In Homeowner Mode a board question answers "I answer that in Board Mode" (`board_first`).
- The published FAQ is in the library (source `community`, kind `faq`) while its page is on.
- A new kind of question: `INTENTS` and `ai.ASSISTANT_INTENTS` (same order), the prompt's list,
  `QUICK`, `acorn_lines` (whose records), and a test of who may not read it.

## Limits

`assistant.per_day` (10, up to 1,000), `assistant.per_month` (60, up to 10,000) per person; 0 means
no limit for that period (owner 2026-12-19: "does 0 mean unlimited?", "why is there a limit?"),
and the monthly AI limit then stops questions on its own (`assistant.over`; `AssistantUse`: one
counter per login per day, no time of day and no row per question); `ai.monthly_limit_cents` ($5) covers every AI feature (`AIUsage`, counts only;
board told at 80% and 100% via `AIUsageNotice`; 0 stops all AI use). The AI is
used only while `ai_usage.usable()`: a key, room under the limit, Gemini's test not
failing, no failed call in the last 15 minutes (2 minutes when Google was only busy: 503, 429, other 5xx, a timeout or a lost connection). Otherwise "Ask Acorn" stays, in portal-only mode
(`assistant.state` "portal_only", owner 2026-12-19, #248): the portal's own answers (balance,
statements, payment method, home, who is on the board) and a line that he can't look up
anything else just now; a carried conversation drops its AI-only follow-up forms
(catch-up #325). The button greys only when the person's own daily or monthly limit is used
up. Every Gemini request first reserves its
largest likely cost (`ai_usage.reserve`, text bytes / 3 as tokens, 300 tokens per page of an inline file (a PDF's real page count), plus the
whole output allowance, which every call now sends: readers without their own cap send 65,536) under one advisory lock, so concurrent calls can't pass the limit together; the
reservation is the call's `AIUsage` row, corrected to the reported tokens (a refused call keeps
no cost; a call lost after it was sent, or failing any other way, keeps the estimate). The Gemini test (a model lookup, no tokens) is skipped once the allowance is used up.
Switching the assistant off cancels any turn-on still waiting for a second board member.
Documents are cut at each Section, lettered item and Article heading (an Article's opening words before its first numbered section are "Article N"; page numbers dropped; `SPLIT_VERSION` in the fingerprint rebuilds every library when the cutting changes). Passages are rebuilt when the register changes (it is part of the library fingerprint), and
labels and settings are scrubbed before they are sent too.

## Busy replies and failure reasons (D-AI-RETRY)

Every Gemini JSON request (`core.ai._generate_json` via `_post_with_retries`; letter
drafting is not retried) is tried twice more on 429, 500 or 503, after waits of 1.5 s and
3.5 s; when the model is a `-latest` alias, one more try each goes to the pinned
`BUSY_FALLBACK_MODELS`, in order (`gemini-3.1-flash-lite`, then `gemini-2.5-flash-lite`; owner
2026-12-18), each only when the one before was busy; the usage row names the model that answered. Each try has the caller's own timeout. A failed call keeps a
short `AIUsage.reason` code (`ai_usage.REASONS`: `too_long`, `blocked`, `bad_reply`,
`timeout`, `unreachable`, `lost`, `http_400`..`http_5xx`), never text; System status' AI
usage shows the last failure (when, feature, why) and opens itself if one came in the last
24 hours. The assistant's answer allowance is 4,096 output tokens (thinking counts against it).

## Sending a question to the board (D-ASSISTANT-SEND)

Under each answer, "Not what you needed? Send this question to the board"
(`assistant_send`, the n-th exchange of this session) opens the form (`send_form.html`) with the
question (editable), the home (if more than one), and "Include our conversation", ticked
(owner 2026-12-18: "acorn convo should be included by default and the button is huge - do we
need a page or could it be done from the Acorn window?"), with "See what the conversation adds"
folded. In the panel the form opens under the answer (`X-Assistant: 1` gives `send_inline.html`;
Send gives the "Sent!" line `sent_inline.html` with a link to the request; Cancel puts the link
back), with normal-size Send and Cancel; the page stays for no-script browsers and old links. Send makes the person's own general
request (`operations.submit_request`, subject "Question from the help assistant: ...") and audits
`assistant.sent_to_board` (request id, whether the conversation went; no text). The
conversation (the last 6 questions and the answers as shown, which can include the
person's own "my home" lines) lives only in the person's session row, so it is tied to the
sign-in until the session ends; the daily `assistant_purge` deletes ended sessions (0.131.0
review EXP-001); another session gets 404. The message is limited to 2,000 characters. People with no home to raise requests for get the plain
Ask the board link instead.

## Texting the helper (D-SMS-HELPER, owner 2026-12-31)

`comms/sms_helper.py`, feature `sms_helper` (needs `sms` and `help_assistant`). The worker reads
incoming texts from Twilio's message list (`sms.read_incoming`, task `answer_texts` each minute,
`answer_texts_again` 8 s later while someone is texting): pull only, no webhook. The login is the
one that confirmed the number (`community.services.logins_at_number`), and `assistant.ask` runs
with no request, so in the homeowner view and within the person's limits. `words_for` turns the
answer into a text. **Information, not links** (owner 2027-01-02): `ask(by_text=True)` reads the
records through `assistant_mine._by_text`: the kinds in `TEXTED` are written out, the person's own
as in the homeowner view and the community's (`COMMUNITY`) with `owners_only`, so a board member
never gets a board-only, committee-only or executive session item by text. Every other kind
(statements, how they pay, the board's lists) has the page's link and no lines; `TO_SEE` names
what it opens. **Never another property**
(owner 2027-01-02, blocks a release; `comms/own_home.py`, `comms/tests/test_own_home.py`):
`names_another` refuses by the form of a question before anything is looked up, never by the
register; `asks_elsewhere` and `asks_of_others` refuse a record as the answer to a number nothing
explains or about somebody else; `own_question` turns the person's own lot into "my home";
`tells_of_another` checks every line and every answer's whole words against the register before
they are cut; `sole_holder` keeps records off a phone confirmed by logins with different homes.
A new kind of answer needs a case in that test file. `assistant.keep_reply` puts the reply, without links and the person's home, on
the question's row (`AssistantQuestion.by_text`, `reply`) for What people asked. A new intent stays a link until it is added to `TEXTED`. `Line.by_text` gives a line
other words or leaves it out; `Line.more` turns into the link. Whole lines only, up to
`MAX_REPLY`. No
answer (or the AI is down, or the text is over 300 characters): `to_board` makes the person's own
request (`assistant.send_to_board`). `HelperText` keeps the text service's id, the login and what
became of it, never the number or the words, 90 days (longer while its request is open).
`why` (`HelperTextWhy`) is the reason for no answer or a failed one: every new silent way out of
`handle` needs one. `sms_helper.status` is the card on Urgent texts and the Twilio keys page.
On a test system only testers' phones and the Test phone are answered (`testmail.sms_target`). A board reply queues a `TextMessage` of kind
`helper` with the link only (`texts.queue_board_reply`). Urgent, dues and payment texts end with
`sms_helper.invitation`. Phone numbers are taken out of answers: the Twilio registration says the
portal's texts carry none.

## Gemini's provider test

Its own task `core.tasks.gemini_check` runs each minute and tests only when due by the
board's Help assistant settings (D-AI-CHECKS, owner 2026-12-18: "settings on the AI tool,
so they can be tuned without a release"): `ai.check_minutes` (15), `ai.check_hours`
(around the clock; or 6-23, 7-22, 8-20 community time), and while Gemini is down (the
newest test failed, or a real call failed after it) `ai.recheck_minutes` (2) until it
answers. Skipped when a real AI request worked in the last `ai.check_minutes`, which is
recorded as the test (`ProviderCheck` code `in_use`). The test reads the model's
description (nothing billed); when the model in use is busy (429/500/503) it tries
`core.ai.busy_fallbacks` in turn and passes if one answers, so it fails only when every
model a real request would try is down. "Test providers now" tests every provider.

Portal-only answers: a failed test or a failed call (not a content failure) sets Ask Acorn to
the portal's own answers for at most `ai.hide_minutes` (15; a busy blip 2 minutes); a test that
passes after the failure brings the full answers back at once (`core.ai_usage.checked_since`).
With no key or the month's allowance used, the same: `assistant.state()` is `portal_only` (catch-up
#248), the button and question box stay, the quick answers that need no AI (balance, statement,
payment method, my home; `assistant_mine.quick_intent`) still answer, anything else gets the
unavailable line, and the panel says what he can still show. The four settings are operational
(`core.rule_guard.NOT_CONTROLS`).

## Records

`AssistantQuestion`: the scrubbed question without who asked, kept
`assistant.keep_days` (30) days, for the board's "What people asked"
(`assistant_asked`, permission `assistant.review`); `AssistantUse` deleted after 40 days
(`community.tasks.assistant_purge`), a count per day only, so its rows can't be lined up with
the questions. No audit event per
question (nothing about who asked is kept anywhere).

## Helper insights (D-HELPER-INSIGHTS)

A sysadmin page inside System administration (`helper_insights`, `/ops/helper/`, permission
`system.helper_insights`, sysadmins only; owner 2026-12-18 chose it over the board's menu; the
board keeps What people asked). It shows, first (owner 2026-12-20: "It's more important I know
what questions didn't get an answer than those that did"; tuning "has to be easy"), Questions it
couldn't answer: how many of the period's weren't answered (not in the documents, or the AI
service busy or failed); for a sysadmin who may also read the questions (`assistant.review`) the
kept `not_found` questions grouped by meaning (`community_guide.gaps`, at most
`UNANSWERED_SHOWN` 8), each with Answer it: a box whose answer POSTs to `helper_insights_answer`
(`/ops/helper/answer/`; needs `system.helper_insights` and `community_guide.edit`; 404 while the
Community guide feature is off) and becomes a board question and answer with the group's
wordings (`community_guide.save_answer`, audited `community_guide.saved`), back to
`#unanswered`; a blank or refused answer opens the guide's own answer form filled as typed,
posting to `community_guide_answer`. A group matching a blank ready-made topic also links to fill
that topic in; a rule-shaped question gets no box (the documents answer it). A sysadmin off the
board sees counts by topic only. Then What people ask: every topic (Didn't fit a topic too),
those with unanswered questions first, each with questions, not answered, an answered/not bar,
change, 8 weeks and Not helpful. Then Worth a look (3 "Not helpful" taps or 3 sends to the board
on a topic), six figures, questions
per day, how it answered, each helper's questions and helpful rate (and, once the choosable
helpers are in, how many logins chose each and the first-use answers), a weekday-by-hour grid, owners or board, phone or computer, the page asked from, which
AI model answered and the helper's monthly cost against the AI limit. 30 days, 90 days or 12
months.

What is kept: `AssistantTally`, one count per day per value of ONE dimension (`topic`,
`helper`, `outcome`, `audience`, `device`, `page`, `hour`, and the per-topic/per-helper
`topic_gap`, `topic_unhelpful`, `topic_helpful`, `topic_sent`, `helper_helpful`,
`helper_unhelpful`, `rated`, `sent`), never text or a login; no row joins an hour to a topic or a
helper to a page, so the question stays the day only (SEC-002). Counted when a question is
answered (`_record_question`), on the first rating (`feedback`) and on a send
(`assistant_send`); counted even when the board keeps no questions. Kept 731 days, deleted by
the assistant's daily purge. `AssistantQuestion` also records its `topic` and `helper` so a
later rating counts in the right place. Topics come from the fixed word list in
`community/assistant_insights.py` (`TOPICS`, first match wins), never the AI. The page is the
first part of the referrer's path on this site (`PAGES`); the device is "phone" for a mobile
user agent. A group of one or two people shows as "fewer than 3". A count that fails is logged
and never costs the answer.

## Synonyms (D-ASSISTANT-SYNONYMS)

`assistant.SYNONYMS` maps everyday words to the documents' words ("chickens" also
searches "poultry livestock"); search only, never sent to the AI. The daily task
`community.tasks.assistant_learn_synonyms` (22:40 community time) adds more: the words of the
last two days' unanswered or not-helpful questions that the library doesn't use, no synonym
covers, and that aren't register names, streets or written with a capital anywhere in the question, or used by fewer than two kept questions,
at most 25, go to Gemini in ONE request
as single words (`ai.suggest_synonyms`, counted as the assistant's use, skipped when the AI
can't be used or the assistant is switched off; words that matched nothing are deleted after
`assistant.keep_days`). Only suggested words that appear in the library are kept
(`AssistantSynonym`; a word with none is kept empty so it isn't asked again). What people asked
lists them; a board member stops one or uses it again (`assistant_synonym`, audited
`assistant.synonym_set`); a stopped word is never learned again. No vector search (owner
2026-12-17): pgvector only if the weekly 40-question check shows misses.

## Acorn, the mascot (D-ACORN)

Owner 2026-12-18: the assistant is "Acorn" ("Ask Acorn" button, Help tile and page; panel
header "Hi, I'm Acorn", "Your AI helper" under it). Acorn is a full-colour inline SVG
(`templates/community/assistant/acorn.html`: an acorn in round glasses holding an open book,
an oak leaf on his cap) on a cream circle so it reads on the green button and in dark mode;
its colours are drawn once per page (`acorn_defs.html`, outside the hidden panel). The
persona is visual only: answers, rules and the prompt are unchanged, and Acorn never speaks
for the board. Motion (`static/js/assistant.js`, CSS `.is-hello`, `.is-thinking`,
`.is-happy`): a hop, blink and leaf flutter when the panel opens; while an answer is looked
up, the question at once and one of his first-person thinking lines ("I'm digging around for answers…", `acorn_lines.THINKING`, a different one each question) whose acorn bobs its cap, glances and turns a
page; one happy bounce when the answer arrives. Nothing loops at rest, and
`prefers-reduced-motion` stops every animation. The Help tile uses the line `acorn` icon.
Panel (owner 2026-12-18, "the conversation disappears off the bottom"): on a computer a floating
corner panel at most 70% of the window tall; on a phone full screen, following
`visualViewport` so the box stays above the keyboard. The header is fixed, the conversation
(`.assistant-scroll` > `[data-assistant-log]`) scrolls on its own and the question box is
pinned under it. A new answer is shown from its question; scrolled up, a Latest button returns
to the newest message. Messages are in his own voice ("I'm switched off just now."). When the AI can't be used, a busy line ("try again in
a minute") shows only for a short failure; with the month's AI allowance used or no key, a
plain "away" line (`acorn_lines.unavailable`). A question about money owed, fines or legal
matters (`assistant.SERIOUS`) that Acorn can't answer gets a plain sentence, never a line.
Content failures (`blocked`, `too_long`, `bad_reply`) never hide the button (0.131.0 review).
Lines (owner 2026-12-18: "some fun responses when it can't answer", "also for when google
isn't responding"): `community/acorn_lines.py`, picked on the server each time
(`{% acorn_line %}`): busy (Gemini failing or hidden after a failure), not found (the documents
are silent), off topic (no passage and no personal question, so no AI call), and the day's or
month's limit (after the plain count). Friendly, each with its next step; never about money
owed, fines or legal matters, which stay plain. A new failure state uses the busy set.

## Acorn's welcome and his voice (D-ACORN-WELCOME)

Owner 2026-12-18: "move the disclaimer type text into the first message - and personalise it",
"then nothing under the ask box", "make each one slightly randomly different ... or a lot of
personality", "my text is to be considered guidance ... I just don't want acorn to appear too
computer generated", "do a full review to make sure he doesn't sound too much like an ai bot".
The first message (`intro.html`, `{% acorn_welcome %}`) is a hello with the person's first name
(`core.people.display_name` -> `first_name`, escaped; a login with no name gets the twin without
one), an invitation and a careful line (`acorn_lines.HELLO`, `ASK`, `CAREFUL`, each picked at
random), then "More about me", a link to About Acorn (owner 2026-12-18: "drop the 'Questions are
deleted after 30 days' not important"; how long questions are kept is on About Acorn). The name is built into the page on the server and never goes to the AI. Days of
remembrance get the plain set (`QUIET_*`). Every careful line keeps the same message: I can be
wrong; not facts, board decisions or legal advice; check the linked source or ask the board.
Nothing is under the question box. The welcome stays in the conversation (no shrinking). Every
fixed line is first person and friendly; none says "as an AI", "query", "processing" or "not
from the AI" (guard `test_acorn_never_says_ai_bot_things`); money, fines and legal wording stay
plain. The AI's summary style is in `core.ai.ASSISTANT_SYSTEM`: like a friendly neighbor, to
the resident as "you", the answer first, never "The association..." or "According to the
documents", never mentioning being an AI; plain and exact about money, fines, deadlines and law.

## Answers that fit the question (D-ASSISTANT-CONTEXT)

Owner 2026-12-18: "What is my balance" should give "the exact answer ... but given me the option
to 'see more from the governing documents'"; "tell me about assessments" should lead with the
documents, "what is currently set in the budget and a follow on to 'see what you currently
owe?'"; "What's my current payment method?" must not get the balance card. In `exchange.html`:
- A personal question (the AI's `intent`) with the portal's answer leads with Acorn's line
  (`acorn_lines.found`: "Here's what I found on your account:") and the card; the summary and
  quotes fold into `<details>` "See more from the governing documents" (or "...from the Help
  guide"), closed by default. Under every card, Acorn's source line (`acorn_lines.source`: "I got
  this from your account records"), never "not from the AI".
- A general question leads with the documents; a question about assessments or dues
  (`assistant_mine.ASSESSMENTS`) adds "What the budget sets" (`budget_sets`: this month's
  assessment per home from `ledger.services.monthly_assessment_cents`, and the next scheduled
  change (`ledger.dues.next_change`, any month) when it differs; `budget.view_owner` only); the AI's optional `related` intent adds a folded follow-on
  (`FOLLOW_LABELS`, e.g. "See what you currently owe") holding that personal answer, computed by
  the portal and never sent to the AI.
- New personal intents: `payment_method` (autopay on, paused or off with its schedule, and the
  saved bank, from `payments.services.payment_method_summary`: the kind and last four only, never
  a bank's or the payment company's name; the autopay method is "the ... on file" and a bank
  another payer of the home saved is never "yours", worded as the Pay panel words it
  (`saved_whose`, release 0.136.0 review); link "Change how you pay"), `statement_delivery` (the
  one delivery choice, `community.services.statement_by_email`), `my_home` (lot number and
  address). `other_mine`, or a personal intent the person can't see, gets a plain "I can't look
  that up for you yet" line instead of an unrelated card.
- Quotes are word for word: the library (`AssistantPassage.text`) keeps the documents as written
  (SPLIT_VERSION 3); names, addresses and numbers are scrubbed only from what goes to the AI.
  Before, the stored text was scrubbed, so a capitalised word matching a register name showed as
  "[removed]" inside a Declaration quote.
- Phone: with the panel open, `html.assistant-open` stops the page behind from scrolling and the
  panel follows `visualViewport` (top = `offsetTop`, height = `height`, on resize and scroll), so
  the iPhone keyboard no longer pushes it off the screen.

## A quicker Acorn (D-ASSISTANT-THINKING, D-ASSISTANT-QUICK)

Owner 2026-12-18: Acorn was slow ("is there an improvement we can make to make him quicker?"),
then "yes do both, but make the thinking concept something tunable in the portal settings". A
paid Google plan is not documented as faster (higher rate limits; content not used to improve
Google's products), so speed comes from the two changes below.
- Thinking: the Help assistant setting `assistant.thinking` (least, the default; low; medium;
  high; google = send nothing, the model's own default). `core.ai.thinking_config` turns it into
  each model's form: Gemini 3 and later take `thinkingLevel` (least is "minimal", or "low" on
  Gemini 4 and 3.8 Flash, which have no minimal); 2.5 models take `thinkingBudget` (0, 1024, 3072,
  8192; Pro never under 128); 1.x/2.0 get none. The request body is built per model, so the busy
  fallbacks `gemini-3.1-flash-lite` (a level) and `gemini-2.5-flash-lite` (a budget) each get their own form; a 400 with
  a thinking setting is asked once more without it. Medium and high get more output room
  (`THINKING_OUTPUT`), which the cost reservation counts. Only the question call uses it; the
  daily synonym call is unchanged.
- Quick answers: `assistant_mine.quick_intent` recognises a short, plain question about the
  person's own records (whole-question patterns in `QUICK`: balance, payment method, statement,
  statement delivery, my lot, my ARC request, next meeting; an opening "hi"/"please" is allowed).
  `assistant.ask` answers it from `assistant_mine.answer` before any AI check: no AI call, no
  question used, the nameless question kept with outcome "mine"; it works even while the AI is
  unavailable. Anything longer ("can my balance be paid in installments?") or a question the
  portal can't answer for that person goes the usual way, so answers are the same, only quicker.
  Under a quick answer, "See more from the governing documents" (a form with `documents=1`; the
  panel asks again through the question box) runs the full AI answer, with the documents unfolded,
  or "I looked, but the documents don't say any more about that."

## About Acorn and an instant panel (D-ACORN-ABOUT, D-ASSISTANT-INSTANT)

Owner 2026-12-18: "Ask Acorn take a second to load on cell, which makes you think it's not
working - can we fix that, or pre-load something?"; "drop the 'Questions are deleted after 30
days' not important"; "Create an About Acorn page in the help with that kind of information".
- Instant panel: the floating button's template (`button.html`, `{% assistant_button %}`) now
  includes `panel_body.html` inside the hidden panel, so the welcome, the question box (with its
  CSRF token) and the thinking lines arrive with the page; `assistant.js` uses them (`loaded`
  when the panel already has children) and only fetches `?panel=1` when a page lacks them. On a
  phone network the old first open waited a whole round trip. Cost: about 2 KB more per page
  (gzip), and the welcome's first-name lookup on every page while Acorn is on.
- About Acorn: `about_acorn` at `/help/assistant/about/` (login, `assistant.ask`, 404 while the
  feature is off), linked from the welcome ("More about me") and a Help tile beside Ask Acorn.
  First person: who he is, what he reads (Help guides and adopted documents, never the internet,
  quotes word for word), own-account answers filled by the portal (name and figures never sent
  to the AI service, which is never named), he can be wrong, he never acts, what's kept
  (`assistant.keep_days`, "Did that help?", the session conversation; nothing at 0), the
  limits (`assistant.per_day`, `per_month`; portal-only answers don't count) and today's look
  (`acorn_looks.about_me`).

## When is my next payment (next_payment)

Owner 2026-12-18: "I just asked 'when is my next payment' and it couldn't answer." Intent
`next_payment` (AI list and `assistant_mine.QUICK`: "when is my next payment", "when's my bill
due", "when do I have to pay", "when does autopay take the money" ...): `_next_payment` repeats
the balance lines (owed now, due by or overdue since, the next charge) under "Your next payment"
and adds when autopay takes the next payment (`payments.services.payment_method_summary`
`next_on`/`next_cents`, from `autopay.for_payer`'s `next`), or that credit covers it, or that
autopay is paused or off. The question box hint is "Ask a question…" (owner: "just make sure it
fits"; the long one was cut off on phones).

Owner 2026-12-21 ("I don't understand why this question wasn't answered": Helper insights listed
"When is my next payment" as a gap). Own-account questions are never recorded as not found:
an account question (`assistant_mine.ACCOUNT_ONLY`) from a login that may not read a home's
account (no `ledger.view_own`: a board, staff or sysadmin login with no home, a tenant) gets
`assistant_mine.no_home` ("This login isn't on any home's account ..."), at once on the quick
path and when the AI names the kind; and when the documents pass ("See more from the governing
documents") finds nothing for a quick-path question, the portal's own answer stands (outcome
`mine`). `community_guide.gaps` (Needs the board, Helper insights) leaves out any kept question
of an `ACCOUNT_ONLY` kind, so older rows go too. Board Mode changes none of this: the mode is
presentation only and the account answers read the home's ownership.

## Acorn in the phone's bottom bar (D-ACORN-TAB)

Owner 2026-12-18: "The button still blocks other buttons underneath - do you have suggestions on
other ways to show him without him blocking the page? What's best practice for help agents like
this on cellular devices?" Mockups A-D (`/mnt/project-files/acorn/placement/`); recommended B:
on a phone (max-width 760px) `assistant.js` adds an "Acorn" tab with his face before Menu in the
`.tabbar` and `html.acorn-in-tabbar` hides the floating button, so he never covers the page
(WCAG 2.2 2.4.11 Focus Not Obscured: fixed content must not hide what has focus). The tab is made
by the script because the panel needs it anyway; it shares open/close, `aria-expanded` and
returns focus to the tab. Wider screens keep the floating button.

## A welcome for the page (D-ACORN-PAGE-TIPS)

Owner 2026-12-18: "Can Acorn be context aware, so that if a person is on an ARC form page ...
Acorn knows this and can offer guidance"; after the mockups: "Build it, but if there's going to be
short-cut questions, they need to be visible on the screen" and "I'd prefer for the initial
message to be context aware, and have 'something else? ask in the box below'".
`acorn_lines.PAGE_TOPICS` maps a page's address name (ARC list/detail/edit, Fees and fines,
Voting and votes) to `PAGE_TIPS`: his welcome there is the hello, a rotating line about the page,
two or three fixed questions to tap, a rotating `ELSE` line pointing to the box, then the careful
note (plain first lines on a quiet day). Only when he can answer (`ready`). On those pages the
panel is `has-tips`, taller on a desktop, so the whole welcome shows without scrolling. A tap puts
the question in the box and submits it: answered and counted exactly like a typed one; none may
hit a quick own-records answer (a test). Only the address name is used: nothing on the page,
nothing extra to the AI. About Acorn explains it ("Questions to tap").

### His subtitle and "no personal details are sent"

Owner 2026-12-18: "rephrase the 'Your AI Helper' subtitle ... rotating subtitles, that don't lean
on it being AI"; "As long as it fits on one line"; "I'm fine keeping AI in the about Acorn. Make
sure the about Acorn page states that no personal details are sent." The header (and the Ask
Acorn page) shows one of `acorn_lines.SUBTITLES` at random; a day's own subtitle wins. Every
subtitle, the days' included, is at most 25 characters and fits one line at 320 px (browser
check; `.assistant-subtitle` also never wraps). About Acorn says he is an AI helper and, under
"No personal details are sent", what `assistant.scrub` takes out and the limit for names not on
the register (#622).

### American English

Owner 2026-12-18: "Acorn is using British English, he needs to be American - neighbors not
neighbours". `ASSISTANT_SYSTEM` asks for US spelling; `assistant.american` puts right common
British spellings left in the AI's summary (never in quotes, which stay word for word); a guard
test checks his fixed lines, his templates and the Help guides.

## Welcome for someone new to the portal (D-ACORN-NEWCOMER)

Owner 2026-12-18: "For new residents, can he have a welcome banner?"; on the mockup (`/mnt/project-files/acorn/new-resident/`)
"it's actually awesome ... keep this", "can his icon hold a welcome banner instead of the book",
and "make it a little more agnostic to moving in - it might just be a new member added to the
household, or at go-live, everyone will be new". `community.newcomer`: new = the login was made
(invitation accepted) in the last `NEW_DAYS` (30) days. While Acorn is on and the person hasn't
hidden it, the Dashboard shows his card under the hello: "Welcome aboard, {first name}!", a line
pointing to the to-do list, chips to pages they may open (owners' guide, what needs approval for
those who may send ARC requests, the board, the documents) with "Ask me anything" (opens his
panel) on the chips' line (its right end on a desktop, under the chips on a phone), and "Hide me"
in the card's top-right corner (owner 2026-12-20; POST `acorn_welcome_hide`, this login's own `HelpMark` DISMISSED
`acorn_welcome`, append-only). Owner 2026-12-21 (fewer nudges; payments first, D-SIGNIN-EASY): while `checklist.payment_url` gives a link (`newcomer.payment_link`), the greeting adds "First, set up your payments." and Set up payments is the first chip; while the dashboard shows the Finish setting up item (`newcomer.finish_link`: `checklist.for_dashboard` not None), the greeting adds "What's left to set up is in Finish setting up below." and Finish setting up, to Getting started, follows (the first chip only when there is no payments link); a failure there leaves it out. Set up payments is also a separate to-do (`checklist.payment_item`, My items and the dashboard) that is never held back and is not counted in Finish setting up. His welcome look (D-ACORN-LOOKS, first `WELCOME_DAYS` = 7 days of
the login, not a home purchase) holds a WELCOME banner instead of his book; the card always
draws that look.

## The conversation follows you (D-ASSISTANT-CARRY)

Owner 2026-12-18: "Navigating to a new page, Acorn loses the conversation, is closed and starts a
new one - can his conversation remain current and open through the session?" `assistant_ask`
keeps each exchange fragment it rendered in the person's own session (`CARRY_KEY`, last 6, at most
60,000 characters, like `HISTORY_KEY`; nothing when `assistant.keep_days` is 0, and setting 0
drops what a session already carries; gone on sign-out or when the daily purge removes the ended
session). The fragments are tied to a hash of the person's roles when drawn (`CARRY_SCOPE_KEY`):
once their access changes (a sale, a removed household member, a new or ended role) the carried
conversation is dropped, never replayed from before the change (Aikido, PR 263). `assistant_button` puts them after his
(page-aware) welcome, scrolled to the latest when he opens. Only an open/closed flag is kept in
the tab (`sessionStorage` "acorn-open"): on a wider screen he opens again by himself on the next
page; on a phone (full screen) he stays closed so a page reached from an answer is seen.

## Acorn dressed for the day (D-ACORN-LOOKS)

Owner 2026-12-18 ("a little night cap for late nights, and maybe seasonal different looks",
"multiple per event ... pick one randomly per session", "Make community event ones", "If someone
asks acorn why he looks like he does ... he should answer"). `community/acorn_looks.py` picks one
look per page by the community's date and time (`site_time`): from 10 PM to 6 AM the night cap
(feature `acorn_night_cap`); otherwise, with `acorn_seasonal` on, the first that applies: the
signed-in person's own ownership started in the last 7 days (welcome; only they see it), a
members' calendar event the board gave a look, seen only by people who may view the calendar
(`comms.Event.acorn_look`, refused on board and committee events: cook-out, yard sale,
clean-up, National Night Out; the New event form's "Acorn's look on the day"), a scheduled
annual owners' meeting that day, a holiday (MLK Day, Groundhog Day, Presidents' Day, Valentine's,
St Patrick's, Easter weekend, Earth Day, Arbor Day, Mother's Day, Memorial Day weekend, Father's
Day, Juneteenth, July 1-5, back to school Aug 25-Sep 7, Labor Day, Halloween week, Veterans Day,
Thanksgiving week, Christmas Dec 15-26, New Year Dec 31-Jan 2), then the season (winter Dec 1-Mar
13, spring Mar 20-May 31, summer Jun 21-Sep 1, fall Sep 22-Nov 30), else everyday. Several looks
for one occasion: one at random per visit, kept in the session for the day (`acorn_look`). The
drawings are fixed SVG in `templates/community/assistant/acorn_looks.html` with their colours in `acorn_defs.html`; they
keep the animated parts, so reduced motion still stops everything. Only the panel's greeting
(`{% acorn_greeting %}`) and his busy line change for the day; answers never do; the days of
remembrance (MLK, Presidents', Memorial, Veterans, Juneteenth) keep "Hi, I'm Acorn" and his usual
lines, even under the night cap. The day's words (greeting, the line under it, busy line) live
in `community/acorn_lines.py` `DAYS` with his other lines. "Why do you look like that?" and the like
(`acorn_looks.asks_about_me`) are answered from today's look in his own words before any AI call,
without using a question (`Answer.outcome` "about_me", not recorded). The board turns the looks or
the night cap off on the Features step (both on by default). Mockups: project files
`acorn/seasonal/`.


## Owners' common questions (D-ASSISTANT-COMMON)

Owner 2026-12-18: "a list of what would be expected standard questions a homeowner would ask of
Acorn, along with keyword/context variations, and ensure that Acorn is able to answer them". The
list is `regression/assistant/questions.yaml`; `community/tests/test_acorn_common_questions.py`
checks every entry without the AI on a fictional Declaration with the usual numbering
(`acorn_declaration.txt`): `expect` (one source or a list, any one right) must be among the
passages sent; `quick` questions are answered at once; `found: false` questions are never off
topic. A new everyday question goes in the list with its expected source, then a synonym, a
guide section or a quick wording until it passes. Search: `SYNONYMS` holds owners' words
(stop words with their own synonyms, like "same", count); a question that only names a document
("Where are the bylaws?") also searches "governing documents"; "covenants" stays a search word.
`assistant.on_topic` (can I, allowed, home, yard, pets, dues...) keeps a question the library
can't answer on "the rulebook is quiet" with Send to the board instead of the off-topic line.
Quick answers also cover "Am I paid up?", "Is my account current?", "Which card is on file?",
"Download my statement", "Has my fence been approved?", "What lot am I?" and "Who is on the
board?" / "Who is the treasurer?" (intent `board`, quick only, never an AI intent:
`community.services.board_members_public` as Board and committees shows it to everyone; the
names never go to the AI). Sections: a bare "8.10" counts as a section only where it carries on
its Article's numbering (`_numbered`; SPLIT_VERSION 4), so §§ 8.10-8.14 and 3.10 are their own
passages instead of being filed under 8.9 and 3.9.

## Guiding people through a task (D-ASSISTANT-HOWTO)

Owner 2026-12-23: "I want him to know how to use the portal so he can guide people". Short tasks
written from `docs/manual`, in `community/howto_files/*.txt` (format in `community/howtos.py`):
who may do it (`for:`), its page (`page:`), its switch, search words, numbered steps.

- Picking (D-ASSISTANT-PICK): with every question the AI gets the titles of the guides this
  person may be shown (`assistant.guides_to_pick_from`; `ai.ASSISTANT_PICK_RULES`) and returns
  up to 4 ids in `guides`. Ids not in the list count for nothing. No word search decides what it
  may choose from. Cost: about 2,000 input tokens for a board member (under $0.001), 400 for an owner.
- Several tasks: `howtos.in_order` puts them in working order from the `covers:` line of the
  whole-job guides, which also stand in for their own parts; the answer says how many tasks there
  are and numbers them (`Answer.in_parts`).
- Who: `howtos.keys_for`: the permission, the switch and the page's switch; `side: board` files
  only in the board view. The board's and staff's list also holds the titles of tasks that aren't
  theirs, or that they do in Board Mode: the answer names those and who does them
  (`Answer.others`), never their steps. An owner's list holds only their own. A board member in
  the homeowner view who asks only for Board Mode work is told to switch (`Answer.board_mode`,
  recorded as answered). A committee member with no board or staff role also gets the tasks a
  committee takes.
- Fallback: when the AI picks none for a how question, fails, or can't be asked,
  `assistant.search_howtos` finds the closest by words in memory (rare words count most;
  `howtos.SAME` everyday words, `FILLER`, misspellings; each task in the question on its own).
  When none covers enough of a question told as a story, the best one that shares two of its
  words (`howtos.CLOSE`) is offered.
  They show as "this looks close" (`Answer.near`), still counted as unanswered.
- Scoring: `community/assistant_questions.json` holds realistic questions with the guides, or the
  manuals' sections, each should bring. Before a change to the helper, and after it is installed on
  the test site, run `python manage.py score_helper` there (score, tokens, seconds; `--misses`
  lists what it got wrong; about ten minutes, a few cents). It uses the portal's own key,
  counts against the month's AI limit and is refused on a live portal. `--search` scores the word
  search and needs no key.
- The manuals and how-tos are held to the portal by `community/tests/test_manuals_match.py`
  (features, setup steps, menu sections, links): change the text when it fails (D-MANUALS-MATCH).
- Steps state no figure or approver that the board can change: they point to the page instead.
- Showing: `Answer.steps`, drawn by `templates/community/assistant/steps.html` from the file's own
  words with a button to the page. The portal writes the line above ("Here's how."; for "Can I
  ...?" one that gives no yes or no), unless a passage answers the question too. The person's own records fold
  under the steps. A board how-to gets no "not my call" lead.
- No script, command, security detail or how the portal is built; an owner's how-to never names
  the payment supplier.
- **With every change**: a new page or switch needs a how-to, or a reason in
  `regression/howto_map.yaml`; so does each new catalogue entry (`file.yaml@version` under
  `features:`; files under `not_persona` don't). Renaming a button or page a step names fails
  `community/tests/test_howtos.py` until the step is put right.

## Helpers: Acorn or another friend (D-HELPERS)

Owner 2026-12-18 ("These are great, build them all. Default community setting and each login can
choose their own helper in their profile page - on first use, ask if the person wants to pick a
different friend"). Ten helpers (`community/helpers.py` `HELPERS`): Acorn, Marina (otter), Oakley
(owl), Benny (beaver), Rusty (fox), Hazel (squirrel), Duncan and Lilly (two English bulldogs, one
choice), Mittens (tabby cat), Porch (little house) and Help (no character; its button reads "Ask a
question"). The board picks the community's default with the `assistant.helper` setting (Help
assistant group, Community setup; default Acorn). Each login may pick their own on My profile ->
Your helper (`User.helper`, empty for the community's choice; `helper_save`, POST only, the
person's own row only, needs the assistant on and `assistant.ask`). The first time someone sees
the helper's welcome it asks "Would you like a different friend?" with "Pick a different friend"
(My profile) and "Keep <name>"; either answer, or saving on My profile, sets `User.helper_asked`
and the question stops. Keep answers by fetch inside the panel; without scripts it posts and
returns only to a same-site `next`. A display choice, never a permission, not audited (like D182).

Only the name, the drawing and a few playful lines change; answers, limits, what the AI is sent
and what is kept are the same whoever is picked. Greetings for the day swap "I'm Acorn" for the
helper's name; lines that only fit Acorn (`acorn_lines.ACORN_ONLY`: acorns, oaks, his cap and
glasses) are never used by the others, who add their own busy lines and subtitles. The board sees
"Question from the help assistant" whoever was picked. Duncan and Lilly: one dog turns up
per login and day (`helpers._dog_of_the_day`: the same dog for every request that day, so the page and its answers never disagree; random when signed out; kept in session `helper_visit`; the carried conversation is dropped when the helper or dog changes), the button and panel use that dog's
name, and the panel's subtitle says where the other is (`helper_art.json` `away`; on a day of
remembrance plainly "<other> says hello too.").

Every helper wears Acorn's look for the day (D-ACORN-LOOKS, same days, choices and quiet days):
Acorn keeps his own drawings; the others are fixed SVG drawings in `community/helper_art.json`
(art, colours, and each look's pieces: headwear, a topper, a chest pin or tie, a red nose, a
banner, the scene around them, placed by each helper's head, chest and nose anchors in
`helpers.drawing`). Their colours are added to `acorn_defs.html` (`{% helper_defs %}`). They
hop, blink and bounce like Acorn and have their own thinking motion (`data-motion`: tilt, sway,
nod, wiggle, glow, pulse); reduced motion stops all of it. Mockups: project files
`personas/festive/`.

## Daft questions and a mix of "can't answer" lines (D-ACORN-DAFT)

Owner 2026-12-19. `community/acorn_daft.py`: `kind_of` matches about twenty kinds of daft
question on the WHOLE question (a leading greeting or filler such as "hey Acorn,", "oh" or "so", and a trailing name,
"please", "buddy" or "then" trimmed;
80 characters at most; one sentence), so "What time is the annual meeting?" still goes to the
documents. `answer` returns the helper's own line (`LINES[kind]["*"]` plus the helper's or the
dog's own; `{time}`/`{day}` from the community's clock) or None. It runs in `assistant.ask` right
after the look question: outcome `playful`, no AI, no question used, not recorded and not kept
for Send to the board (only the person's own carried conversation shows it), no board link under it. Duncan and Lilly answer "Where is <the other>?" with a
silly line (themselves: "Right here!"); other helpers leave it to the usual path. Never for a
`serious` question; days of remembrance and the plain Help helper get `PLAIN` words (time and date
still answered; two lines or more each, catch-up #309). Lines never state a community fact (tested for rule, fee and money words), are
American English, and are not repeated back to back (session `acorn_daft_last`). The dog answering speaks about itself in the first person and names only the other dog (owner 2026-12-19).

"Can't answer" lines: `acorn_lines.NOT_FOUND` (12) and `OFF_TOPIC` (8), each helper's own in
`acorn_lines.OWN` (the dogs' use `{other}`), `SERIOUS_NOT_FOUND` (3 plain wordings for money and
legal questions). `acorn_lines.line(kind, helper, request, other)` never repeats the last line of
that kind for the person (session `acorn_last_line`, only for lines shown as answers, so a page
load never writes the session); `options()` lists every line a helper may say. The plain Help
helper and days of remembrance get `PLAIN_CANT`'s plain words.

## The helper notices the weather (D-ACORN-WEATHER)

Owner 2026-12-19: snow, a storm or very strong wind may get one short remark in the helper's
first message, and the weather must never slow the assistant. `community/acorn_weather.py`
(`kind()`: storm 95-99 > snow 71-77, 85, 86 > wind 30 mph or gusts 40; `LINES` per helper;
Duncan and Lilly first person, the line replaces their away line; setting `assistant.weather`)
reads only `community.weather_now.current()` (the cached reading; see "The weather right now"
in `ui-navigation.md`): nothing when stale, on a quiet day, or for plain Help. Fixed lines,
never a number, never sent to the AI.

## Approval answers never say yes (D-ACORN-APPROVAL)

Owner 2026-12-19 ("can I paint my shed purple?" got "Yes, you can, as long as you get approval":
"people see that and will think it's permission"). The AI is told never to open with yes or no
when the answer rests on someone's approval, and to say what approval is needed and from whom.
`assistant.without_yes_or_no` makes sure: a summary naming approval, permission, consent or a
permit loses an opening yes/no ("Yes, you can, as long as you get approval from X" and "No, not
without X's approval" become "You need approval from X", "You need X's approval"). Over such an
answer to a "can I...?" question, `Answer.lead` holds the helper's own line from
`acorn_lines.not_my_call` ("I love purple, but it's not for me to decide!": a color named in the
question is named back; plain "That needs approval before you start." on days of remembrance and
for the plain Help helper), picked by the portal, never the AI. Buttons: the ARC next step is
"Start an ARC" (the new-request form on Architectural requests); the folded follow-on under a
general ARC question is "Your open ARCs" (`assistant_mine.answer("my_open_arc")`: only the
person's own open requests, "See all your ARCs"); asking about one's own ARCs directly still lists
them all. Board lists keep "Open Architectural requests".

`ARTICLE`, `PART` and `CHAPTER` headings all end the section before them (`split_sections`,
`SPLIT_VERSION` 5): a Rules quote had carried a lighting clause into "PART 4 - ARCHITECTURAL
REVIEW PROCEDURE", and the AI cited it for the Part's opening words.

## The Community guide (D-COMMUNITY-GUIDE)

Owner 2026-12-18: owners will ask about trash, recycling, utilities and the township, none of
which the governing documents hold; Acorn answers only from text in the portal, so the board
keeps a guide of everyday facts and Acorn reads it. "Allow the board to add a question and an
answer if we're seeing a trend in Acorn." Optional feature `community_guide` (on by default).

Code: `community/guide_catalogue.py` (the ready-made topics), `community/community_guide.py`
(reading, saving, Acorn's passages, unanswered groups, import, export), `community/guide_views.py`,
`templates/community/community_guide/`, model `GuideEntry` (`community/models_guide.py`).

### Topics

- 128 ready-made topics in 14 sections; 19 belong to the Pennsylvania pack, shown when the rule
  `guide.state_pack` is `pa` (the default; `none` hides them). Another state is a new pack: a
  few catalogue lines with that pack's key and a choice on the rule.
- Each topic has short blanks (fields), an optional note, who runs it, an https:// link, a
  check-again period (1, 3, 6, 12 or 24 months; holiday trash schedule 1) and the date it was
  last checked. A `hint` says where to look, never an answer: the catalogue ships no answers.
- Facts only. A rule (where cans are kept, parking, fences) stays in the governing documents;
  wording that reads like a rule (`RULE_WORDS`) gets a warning, never a refusal.
- Public details only: offices, companies, their numbers and websites. An email at a free mail
  provider (`PERSONAL_EMAIL`) is refused as a neighbor's detail.
- Things the portal already answers (dues, autopay, ARC requests, resale certificates, meetings,
  votes, the directory, vendor reviews) are not topics: Acorn answers them from Help.

### Records and permissions

- `GuideEntry` is append-only (model, trigger): every save, Still right, switch off or take-down
  is a new row; the newest row of a key is current, the rest its history. Ready-made topics
  use their catalogue key; the board's own questions are `qa-<n>`.
- `community_guide.view`: everyone who reads Help. `community_guide.edit`: the board; any one
  board member saves (owner's recommended choice 2026-12-18: information, not a decision).
- Audit: `community_guide.saved` / `checked` / `switched` / `removed` / `imported` / `exported`, the key and
  counts only, never the text.

### Pages

- Help, Community guide (`/help/community/`): filled topics by section, search, Checked month
  (a warning badge once past the check date), who runs it and "check with them for changes".
- The board's page (`/help/community/manage/`), actions first: Needs the board (questions Acorn
  couldn't answer, Needs checking, how full the guide is), All topics, Board questions and
  answers. A topic's form; a question and answer's form; Import (pasted JSON, never stored,
  1 MB at most, fills blank topics only and adds each board answer once (by question and
  answer together, so two answers to one question both come back); all or nothing: a refusal
  names the topic or answer and the field, with its length, and keeps the paste in the box). Export
  (owner 2026-12-19, `/help/community/manage/export/`, `community_guide.edit`, GET, a download with
  `no-store`): filled topics by field label, live board answers, switched-off topics (with any
  answers they hold), in the import's format; importing it into an empty guide gives the same
  export back (tested), except each `checked_on`: an import counts as checked on the day it is
  imported, so the next check falls due from then; audited
  `community_guide.exported` with counts only.

### Acorn

- Filled topics and board answers are library passages (source `community`) for everyone who
  may ask; part of the fingerprint, so a save rebuilds the library. Label
  "Community guide: <section>: <topic>"; text: the fields, note, website, "Checked <Month
  Year>.", "Run by X, so check with them for changes." for anyone outside the HOA, and "This was
  last checked N months ago and may be out of date." past the check date.
- A blank or switched-off topic is not in the library, so Acorn says the documents don't cover
  it and offers to send the question to the board (the usual not-found path).
- Unanswered groups (`community_guide.gaps`): the kept `AssistantQuestion` rows with outcome
  not_found (no names, `assistant.keep_days`), grouped by the blank ready-made topic sharing the
  most words with the question, else by its first three content words; most asked first;
  groups whose topic is now filled or switched off, or whose wording a board answer lists, drop
  off. A rule-like group ("can I park", "how tall") is pointed at the governing documents.

### Guidance for Acorn (D-ACORN-GUIDANCE)

Owner 2026-12-21: "I'd also like the unanswered questions to be able to get guidance to help
direct Gemini, rather than absolute answers."

- Helper insights' Answer it box (and the guide's own Add form) offers **Exact answer** (default,
  a `qa-<n>` board answer) or **Guidance for Acorn** (`gd-<n>`, `save_answer(..., guidance=True)`,
  audited `kind` `guidance_added` / `guidance`). Same `GuideEntry` rows: append-only, any one
  board member saves, history kept, take down = a removed row. A saved one keeps its kind.
- Guidance is never owner-facing: `items()`, `search()`, `passages()` and the owners' page leave
  it out; `guidance_items()` lists it for the board's Board questions and answers tab (Guidance
  badge, its form drops section, runner, website, check period). Export writes `guidance`
  (question, guidance, wordings); import adds it once by question.
- Its question and wordings take the group off the unanswered lists. Asked again with that
  guidance in play and still unanswered (`guidance_marks` on the kept question: the saved copy's
  number, never a time), the group comes back marked `Gap.guided`
  (change the guidance, or take it down before an exact answer: `answered_words`, #545).
- An answer that permits something needs a governing sentence that says so (`_loosens`), with the
  same figures: `community/figures.py` compares value, side, unit and which way (#553).
- The export carries `version` (`FILE_VERSION`); a file from a newer portal is refused (#551).
- An answer and guidance never share a question or wording (`_refuse_taken`, checked under the
  save's lock, also on the question itself; an edit checks only what it adds, #553); an import
  counts such an entry as kept.
- Matching (`guidance_for`): the same question as saved, or the stemmed words of its question
  or a wording in the question (all of a one- or two-word wording, 60% of a longer one); best
  three; nothing while the guide is off. `assistant.ask` calls the AI when guidance matches even
  with no passage.
- Prompt: notes `G1..` (scrubbed like passages) go after the passages under "BOARD GUIDANCE
  (below the rules)", and `ai.ASSISTANT_GUIDANCE_RULES` is appended to the system text only
  then: a note ranks below every rule and the passages; any part asking for figures from
  someone's records, an approval, a person's details, outside knowledge or a rule break is
  ignored; never quoted or mentioned. Schema field `guidance` lists the notes used.
- Checks: an answer is shown only when `found`, cited passages or used notes exist (unknown ids
  count for nothing), and `supported()` holds against the cited passages plus used notes; the
  usual approval wording (`without_yes_or_no`), account figures from the portal only, and the
  answer ends "From what the board has told me." (`Answer.guided`) with no quote of the note: a
  summary sharing `GUIDANCE_RUN` (8) words in a row with any note sent is not shown (a shorter
  note can come back whole, so the forms say to put nothing confidential in it). A summary that
  waives or permits something ("no approval is needed", "sheds are allowed", "you can" to someone asking leave; `_permits`,
  clause by clause) is shown
  only when a cited document or setting says so itself, about the same thing (`_loosens`, #551): a note is
  never a yes. Guidance
  saves no section, runner or website. Only `ACCOUNT_ONLY` quick questions leave the gap lists.

### Not in the repository

A community's real answers are never committed: they are typed on the portal or pasted on
Import. Tests use fictional places (Lakeview Township, Hillcrest Disposal).

## Looking things up in the manuals (D-ASSISTANT-MANUALS)

`community/manuals.py`, owner 2026-12-23: a board member's "why" or "what if" that no how-to,
document or record answers is looked up in `docs/manual/{board,finance,arc,manager}.md`.

- Who: a serving board member in Board Mode, and only the manuals their permissions cover
  (`MANUALS`). Nobody else's request ever holds a section title.
- How: the first request also lists the sections by title (`Section.listed`; a long one with what
  its paragraphs are about) and the AI returns `sections`, at most two. Only when nothing else
  answers does `assistant._from_manuals` send those sections' own words, at most 20 pieces, in a
  second request (counted as one question; given back when it fails).
- Shown: the summary, checked like any other, over the manual and section it rests on,
  whose own words open under "Read the exact words", with a line that the governing documents come first. No link: the
  manuals are no page of the portal.
- What is quoted: the file's text without the notes to its maintainers (versions, dates, decision
  numbers); a setting's internal name becomes its label and today's value, never the manual's
  example. A piece is left out whole when it speaks of sign-in security, keys, servers or the build
  (`PRIVATE`) or still holds such a note (`LEFTOVER`), with the next piece when that leans on it.
  A table row with several columns names each column; a feature that is off is marked on its own
  part. Never add `sysadmin-setup`, `security` or
  `operations`.
- The image holds those four files only (`.dockerignore`). **With every change**: a manual page
  written for people reads well as a quote; `community/tests/test_manuals.py` says when it doesn't.
