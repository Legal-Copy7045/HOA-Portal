# The help assistant and AI usage (D-ASSISTANT, D-AI-USAGE)

Optional feature `help_assistant` (off by default; switching it on needs a second
board member: approval rule `assistant.turn_on`, `core.features.SECOND_PERSON_ON`).
Code: `community/assistant.py` (library, search, asking), `community/assistant_mine.py`
(answers from the person's own records), `community/assistant_views.py`,
`templates/community/assistant/`, `static/js/assistant.js`, `core/ai.py`
(`answer_question`, `ASSISTANT_SYSTEM`, `ASSISTANT_SCHEMA`), `core/ai_usage.py`.

## What it answers from

- The library (`AssistantPassage`), rebuilt when its fingerprint changes: every Help
  guide (one passage per task), the adopted governing documents (owners' visibility,
  not archived, no "Draft"/"Proposed" in the title; one passage per section and lettered
  item), and the portal's settings and approval rules (board view only).
- Who reads what (`assistant.allowed`): the guides the person may open (only the owners'
  guide in a board member's homeowner view); every adopted document; settings in the
  board view of the board and the manager. A question naming one document still searches
  every document and says when the named one is silent.
- Amendments: an amendment passage that names "Section N.N ... amended" carries
  `amends`; it is sent with any section it changes and shown beside it, newest first.
- Never the internet: no tools, no search grounding; the prompt allows only the numbered
  passages. Quotes are copied by the portal from stored text (the AI returns passage
  ids); a summary whose numbers or words the passages don't support is dropped.

## What is sent to the AI

Only the question with personal details removed (`assistant.scrub`: emails, phone
numbers, community street addresses, names on the register, lot numbers, long numbers)
and the passages. Nothing from the person's records. Names not on the register are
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

## Limits

`assistant.per_day` (10), `assistant.per_month` (60) per person (`AssistantUse`: one
counter per login per day, no time of day and no row per question); `ai.monthly_limit_cents` ($5) covers every AI feature (`AIUsage`, counts only;
board told at 80% and 100% via `AIUsageNotice`; 0 stops all AI use). "Ask Acorn"
shows only while `ai_usage.usable()`: a key, room under the limit, Gemini's test not
failing, no failed call in the last 15 minutes (2 minutes when Google was only busy: 503, 429, other 5xx, a timeout or a lost connection). Every Gemini request first reserves its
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
3.5 s; when the model is a `-latest` alias, one more try goes to the pinned
`BUSY_FALLBACK_MODEL` (`gemini-2.5-flash-lite`). Each try has the caller's own timeout. A failed call keeps a
short `AIUsage.reason` code (`ai_usage.REASONS`: `too_long`, `blocked`, `bad_reply`,
`timeout`, `unreachable`, `lost`, `http_400`..`http_5xx`), never text; System status' AI
usage shows the last failure (when, feature, why) and opens itself if one came in the last
24 hours. The assistant's answer allowance is 4,096 output tokens (thinking counts against it).

## Sending a question to the board (D-ASSISTANT-SEND)

Under each answer, "Not what you needed? Send this question to the board"
(`assistant_send`, the n-th exchange of this session) opens a page with the question
(editable), the home (if more than one), and "Include this conversation with Acorn",
unticked, with the conversation it would add shown. Send makes the person's own general
request (`operations.submit_request`, subject "Question from Ask Acorn: ...") and audits
`assistant.sent_to_board` (request id, whether the conversation went; no text). The
conversation (the last 6 questions and the answers as shown, which can include the
person's own "my home" lines) lives only in the person's session row, so it is tied to the
sign-in until the session ends; the daily `assistant_purge` deletes ended sessions (0.131.0
review EXP-001); another session gets 404. The message is limited to 2,000 characters. People with no home to raise requests for get the plain
Ask the board link instead.

## Gemini's provider test

Its own task `core.tasks.gemini_check` (every 30 minutes, 7 a.m.-10 p.m. community
time; none overnight), skipped when a real AI request worked in the last 30 minutes,
which is recorded as the test (`ProviderCheck` code `in_use`). "Test providers now"
tests every provider.

## Records

`AssistantQuestion`: the scrubbed question without who asked, kept
`assistant.keep_days` (30) days, for the board's "What people asked"
(`assistant_asked`, permission `assistant.review`); `AssistantUse` deleted after 40 days
(`community.tasks.assistant_purge`), a count per day only, so its rows can't be lined up with
the questions. No audit event per
question (nothing about who asked is kept anywhere).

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
header "Hi, I'm Acorn", "AI help assistant" under it). Acorn is a full-colour inline SVG
(`templates/community/assistant/acorn.html`: an acorn in round glasses holding an open book,
an oak leaf on his cap) on a cream circle so it reads on the green button and in dark mode;
its colours are drawn once per page (`acorn_defs.html`, outside the hidden panel). The
persona is visual only: answers, rules and the prompt are unchanged, and Acorn never speaks
for the board. Motion (`static/js/assistant.js`, CSS `.is-hello`, `.is-thinking`,
`.is-happy`): a hop, blink and leaf flutter when the panel opens; while an answer is looked
up, the question at once and an "Acorn is looking that up in the documents…" row whose acorn bobs its cap, glances and turns a
page; one happy bounce when the answer arrives. Nothing loops at rest, and
`prefers-reduced-motion` stops every animation. The Help tile uses the line `acorn` icon.
Panel (owner 2026-12-18, "the conversation disappears off the bottom"): on a computer a floating
corner panel at most 70% of the window tall; on a phone full screen, following
`visualViewport` so the box stays above the keyboard. The header is fixed, the conversation
(`.assistant-scroll` > `[data-assistant-log]`) scrolls on its own and the question box is
pinned under it. A new answer is shown from its question; scrolled up, a Latest button returns
to the newest message. The welcome card shrinks to one line once the chat starts. Messages
name Acorn ("Acorn is switched off."). When the AI can't be used, a busy line ("try again in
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

