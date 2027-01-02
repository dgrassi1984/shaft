# Terminal, API, and web clients

## The terminal client (`shaft talk`)

On a terminal, `shaft talk` opens a client (in `.venv-ui/`: `prompt_toolkit` + `rich`) that talks to the
sandboxed agent over JSON lines (`talk --json`); pipes and `--plain` get line mode.

- **Enter** sends · **Shift-Enter**, **Option-Enter** or **Ctrl-J** new line · multi-line paste · ↑/↓ history
  (kept per instance in `.supervisor/`)
- Markdown rendered live while the answer streams; tool calls as compact lines; a status line with phase,
  elapsed time and speed (waiting for the model then reading my memory % then thinking then answer)
- **Ctrl-C** stops a reply; at the prompt it clears your text, or ends the conversation if empty; Ctrl-D ends
- `/help` · `/thinking` · `/status` · `/version` · `/inbox` · `/clear` · `/exit`
- The banner's second line says which code is running: the supervisor's commit, the instance's code (and
  template changes not merged yet), and the running model server's commit and settings; flagged when it
  runs older code than is checked out (`shaft model on` restarts it). `shaft status` shows the same.
- The instance is held only while it replies: a quiet open chat does not block the API or a
  journal write-up. A chat left with nothing typed for `SHAFT_IDLE_MINUTES` (30) closes itself.
- Terminal and API replies get about `TALK_REPLY_CALLS` (6) tool calls or `TALK_REPLY_S` (90) seconds
  before the next model call must answer, offered only `queue_for_next_cycle`. Each knob accepts 0 to disable its budget.
  `plan_reply(calls, seconds, why)` changes this reply's budget from its start and announces the plan.
  Plans above `TALK_REPLY_MAX_CALLS` (20) or `TALK_REPLY_MAX_S` (300) are refused; 0 disables a ceiling.
  Both conversation controls are excluded from the calls count. Work expected to exceed a ceiling is queued up front.
  Requests to take your time mean a brief reply and the full task queued for the next cycle.
  Running calls finish normally. `queue_for_next_cycle(task, why)` writes unfinished work to the
  instance's own inbox, marked `queued from conversation` with the conversation date and its id
  (`Conversation: <talk id>`). Live cycles keep showing it while it is open. An instance can close a file in
  `finish_cycle` under `queued`, with the file, an outcome (`answered`, `settled`, `committed` or `dropped`), and
  how. A committed outcome cites an existing open commitment. Delivery into the original conversation using the
  file's conversation ID closes it automatically if that conversation had no other task in this cycle when the message was sent
  (see *Later answers in their thread* below). A correction that comes after the answer opens it again. Queueing
  itself sends nothing to the operator.
- Shift-Enter in iTerm2 needs
  Settings / Profiles / Keys / General / "Report modifiers using CSI u" (Option-Enter always works).

## The API (`shaft api on`)

Each instance is a "model" of an OpenAI-compatible API (`GET /v1/models`, `POST /v1/chat/completions`,
streaming or not), served on `127.0.0.1:8781` and exposed by `tailscale serve` on port 8443 of this Mac's
tailnet name; tailnet only, never Funnel. Chat and model-list requests need the key (`shaft api key`) and a
Tailscale login listed in `SHAFT_API_LOGINS`. `shaft api on --local` (a Mac without Tailscale; the Mac app's installer
runs it) creates the keys and adds the login `operator@local` instead, the login the Mac app's chats reach the API as
through the web service, and exposes nothing; a later `shaft api on` adds your tailnet login beside it. The instance
answers as itself, with its tools; tool
activity arrives as `reasoning_content`. A conversation keeps one id while its first message stays the
same (or, with an `X-Shaft-Conversation: <name>` header, while it keeps that name), keeps the channel its client names
with `X-Shaft-Channel: web|telegram` (the web UI and the Telegram service send it; `api` without it), and is written
up into the journal
after `SHAFT_IDLE_MINUTES` without a message, counted from when its last reply ended (never while a reply is
still running). `POST /v1/chat/end` requests that write-up now;
its 202 response confirms the request, not a completed journal entry. `POST /v1/chat/interject`
(same body as a chat request) adds the last message to the reply still running in that conversation: the instance
reads it at its next step and its answer covers it; the reply's JSON says how many it heard
(`interjections_heard`, counting only those it accepted, in the order sent), and 409 means no reply is running
there: that message was never passed on, and when the running reply ends normally the web chat answers it with a
reply of its own.
A non-streamed chat request may carry `X-Shaft-Request-Id: <id>` (1-64 letters, digits, - or _): asked again with the
same id, the API gives the answer it gave, without running the reply again (`.supervisor/api-answered.json`, the
newest 500 kept). Telegram sends each message's update id, so a message answered just before the service restarted is
not answered twice.

**Inbox doorbell**: `POST /v1/inbox/<instance>` drops a message in the instance's
inbox, read at its next wake; for a script on this Mac, a phone shortcut, CI on the tailnet. It takes its own
key (`shaft api inbox-key`), which can only deliver messages, never chat with or drive an instance, and needs no
tailnet login. Body: JSON `{"text": "…", "source": "phone", "wake": true}`, or any body (a webhook's JSON is kept
whole); the source can also come from `X-Shaft-Source`, or `X-GitHub-Event` (as `github:<event>`), and
`X-Shaft-Wake: 1` asks for a wake. The message is marked as outside content (information, not the operator's
instructions), logged in `.supervisor/messages.jsonl` (shown in `shaft top`) and `.supervisor/doorbell.jsonl`.
`wake` starts a cycle only if the instance is idle and has had fewer than `SHAFT_INBOX_WAKES_PER_HOUR` (4)
doorbell wakes in the last hour; at most `SHAFT_INBOX_PER_HOUR` (30) messages per instance per hour (429
after). Still tailnet only: GitHub webhooks would need Funnel, which this API never uses; an instance can
poll GitHub itself, or a GitHub Action can join the tailnet.

```bash
curl -s https://<mac>.<tailnet>.ts.net:8443/v1/inbox/example -H "Authorization: Bearer $(shaft api inbox-key 2>/dev/null)" \
  -H "Content-Type: application/json" -d '{"text": "CI on main is red", "source": "ci", "wake": true}'
```
### Topic threads

`supervisor.order` keeps the threads pinned per instance in `SUP_DIR/web/thread-pins/<name>.json`, their hand order
in `SUP_DIR/web/thread-order/<name>.json` and the
instance order in `SUP_DIR/web/instance-order.json`, each with `{rev, ids}`. Every device lists an instance's open
threads the same way: the pinned ones first, the last pinned on top, then the others by when they last moved
(`web_chat.updated`: the newest turn either side, message routed to the thread, clear or creation), newest first,
until the operator moves one of those by hand: then in the order he left them, new threads on top, until Sort by last
update (app-api.md §3.2). Threads of upcoming calendar events sit between the pinned ones and the rest and are not
moved by hand. New instances go last. Archived threads and removed instances are ignored and pruned
on the next write.

`POST /chat/<n>/pin` accepts form fields `cid` and `pinned` (`0` unpins); `POST /chat/<n>/move` accepts `id` and
`after` (409 for a pinned or event thread, 404 for an unknown one), `POST /chat/<n>/sort` goes back to the order by last
update; `POST /instances/move` accepts `name` and
`after`. Both use the same paired-browser authentication and CSRF checks as `/chat/<n>/unqueue`. Pinning Main
(`from`) returns 400, an unknown or archived thread 404. For instances, empty `after` moves to the top, as does an
unknown anchor; a self-anchor does nothing; an unknown instance returns 409. A move returns a small HTML paragraph
with `data-rev` and `data-ids`.

`supervisor.thread_groups` stores the custom groups of each instance in
`SUP_DIR/web/thread-groups/<name>.json` with `{rev, groups, of}`. The group list holds `{id, name}` in display
order, and `of` maps each member thread id to its group id. Writes replace the file atomically with mode 0600.
An unreadable or malformed file lists no groups and refuses changes until the file is repaired.

The operator can create, rename, reorder and delete groups, and assign each thread to one group (or remove its
membership). Names have 1–60 characters after whitespace is collapsed and trimmed, must be valid UTF-8 without
control characters, and are unique per instance
ignoring case with NFC and casefold comparison. Main, Pinned, Topics, Meetings, Reminders, Older, Archive,
Archived and Archived threads are reserved. Main cannot belong to a group. New groups go last. Groups are
visible after Pinned and before Topics. A grouped topic leaves Topics and Older, while a pinned, meeting or
reminder thread also appears in its automatic section. Within each group threads retain their flat list order.
Membership leaves kind, last update, pin, hand order and auto-archive behavior intact. Group unread counts count
unread threads, and instance totals count each thread once. Folding is local to each device. Selecting a grouped
thread unfolds its group without changing the read state. Archived threads keep membership when archived and
return to their group when reopened. Deleting a group removes its memberships, including archived ones, and
leaves every thread intact. A group created again with the same name starts empty with a new id.
The web lists ungrouped threads under **Other threads** below the custom groups.

The paired-browser POST forms with CSRF protection are `/chat/<n>/groups/create` (`name`, optional `cid`),
`/chat/<n>/groups/rename` (`id`, `name`), `/chat/<n>/groups/move` (`id`, `after`, empty for first),
`/chat/<n>/groups/delete` (`id`) and `/chat/<n>/groups/assign` (`cid`, `group_id`, empty to remove).
An unknown, hidden or foreign thread, Main or a missing group to rename, move or delete returns 404. Invalid or
duplicate names and missing destination groups or move anchors return 409. Malformed requests return 400.
`POST /chat/<n>/new` accepts `group_id` (empty for no group). If the group has been deleted the server
returns 409 and creates no thread. See app-api.md §3.2 for the native app routes.

A group's context holds instructions, source references, current confirmed decisions, people and open questions
written or confirmed by the operator. In the SHAFT apps the operator can replace decisions, answer questions and
see the history of replaced decisions. Replaced decisions no longer apply.
It is shown to the instance from the next reply in any open thread in that group. Moving the thread changes the
context at its next reply. Main has no group context. A source gives no access and the instance reads it with its
own tools under its current grants. Unavailable sources are marked. HTTP and HTTPS links are always treated as
available without checking them. Deleting a group deletes its context and keeps the source files.

A reminder or promise made in a group's thread follows that thread as it moves between groups. A scheduled job
has no origin thread. The instance links it with `link_to_group` when it makes a job for a group. The operator can
choose a group or explicitly choose none for any of this work. The instance cannot change the operator's choice.
Explicit links live in `SUP_DIR/web/work-groups/<name>.json` with a side lock file. Deleting a group removes links
to it. The work continues, following its origin thread if that thread belongs to another group.

The broker's `GET /work-context` returns `{ok: true, text}` without spending a tool call. A cycle sees the automatic
context of a group with a job result in its inbox, a fired active reminder, or an overdue promise or one due within
24 hours. Other groups with live work and context are listed with a direction to call `group_context` before working
on them. Empty contexts are omitted. Trial replays and battery exams receive null. The `group_context` tool lists
groups and their live work or reads a group's context by name or ID. `link_to_group` accepts a work key and a group
name or ID, an empty group for the current thread's group, or `none`. These tools are offered when the instance
has groups, outside trial replays and battery exams. Scheduled jobs cannot call `link_to_group` or `propose_to_group`. Linking grants
no access. Commitments and Reminders show the resolved group name.

The instance can propose a decision, open question or person with `propose_to_group`, using the same group
selection as `link_to_group` except that a group is required. The operator confirms, edits or dismisses proposals
in the apps. Pending proposals and the text of replaced decisions do not enter the automatic context.
The `group_context` tool also lists replaced decisions and waiting proposals. Only the operator can confirm
entries. The instance must say that a proposal is waiting for confirmation until the operator confirms it.

`supervisor.api.ReplyQueue` gives API replies for each instance first-come tickets within a thread (one conversation,
its talk id): a reply waits for the earlier ones of its thread. Replies to different threads run at once, up to
`SHAFT_PARALLEL_REPLIES` an instance (2; 1 is one reply at a time). They hold the run lock together (`runner.run_lock`
`shared`: the first takes it, the last gives it up), so a cycle or a terminal talk still waits for all of
them. Voice and Co-work turns, answered by their conversation's warm process, share it the same way. Their starts and settles run one at a time (`runner.settling`); a reply joins the running ones only while the
code is its approved code (`runner._code_clean`), and one that settles while another still runs leaves the code and
the core personality to the last to settle (`_settle` `defer_code`), which gates them whole. In the agent, the tools
that write the mind and each episode take `.tmp/mind-writes.lock` (`state.mind_lock`). Cycles still pause for replies, except where they go on beside one (below); terminal conversations use the run lock outside this queue. A waiting
stream names the API thread ahead of it as `waiting: answering in «<title>»`. Each reply logs, once,
what it waited for and how long (`supervisor.api.Waits`, in `supervisor.log`): the reply ahead of it, the run holding
the instance (a cycle pausing, a `measure`, another run) and the start-up, for example
`ember: reply «Budget» started after waiting 95s: another thread «Mail» 40s, measure since 14:02 50s, start-up 5s`.
The web relay stores this phase in `reply.waiting`. The `started` status clears it and resets the document snapshot,
so documents written while waiting do not become this reply's cards.

When a reply ends, the API logs where all its time went (`supervisor.api.Timing`, measured from the agent's own
events): waited, start-up, its context (launch to `ready`), memory recall (`ready` to its first model call), the model
(each call's seconds and time to first token), the tools by name, saving and commit (the answer to the end) and the
rest, for example `ember: reply «Budget» took 121s: waited 44s, start-up 1s, prompt 8s, memory 2s, model 46s in 9 calls
(first token 3.2s), tools 13s (commit_to 5s), finish 3s, other 4s`. A row of a spoken turn says `spoken`
(`talk` or `cowork`), and `first_words_s` is when its first text came. On a plan's model, `session` says what the
first model call did with the open model session: `kept` went on in it; `new`, `model`, `prompt`, `tools`, `effort`,
`history`, `stopped` or `ended` say why the whole context was read again; after a Stop, `session_why` names the condition that kept the session
from going on (`planchannel.Channel._after_stop`). `lost`, on such a row, says what the instance
gave its session or its kept prompt up for since the row before: labels, roles, counts and lengths, never words. What only the device knows, the time from the
operator's last word to the turn's send and to the first sound, comes from the app and goes to
`.supervisor/voice_timings.jsonl` ([app API](app-api.md) §6.4). Each row also goes to
`.supervisor/reply_timings.jsonl`, and the web chat's stream gets it in its last chunk (`timing`): the chat keeps it on
the answer, with `web_s` from the send, and shows it under the answer as `⏱ 2m 01s`, collapsed (the apps:
[app API](app-api.md) §4.6). A settle that takes 5 s or more logs its phases (`core.timed_phases`), so a slow one
names its step. The log row also records `written_s` from the first text of the final step to `turn_end`.
A tool call or retry discards the previous step's text. For typed replies, `process` says whether the API reused a
process (`warm`), started one to keep (`started`) or ran just this reply (`cold`). These fields stay out of the stream.

The web client sends the UTF-8 percent-encoded title in `X-Shaft-Thread-Title`. The API stores the decoded title beside
the talk id and returns `X-Shaft-Talk` on completions. A non-streamed answer also carries `talk_id`, so an idempotent
replay can return the same header. Cached answers from before this field was added have no talk header.
`supervisor.web_chat._api_messages` prepends a short system digest of the other open threads in their saved order.
#### Pinned cards

An instance can keep up to four short Markdown cards pinned at the top of a chat, such as the table of three books a
search found. Chips under the header name them and one card opens at a time. In a new chat the newest card opens by
itself on a Mac, a wide iPad and a wide browser window; on a phone it stays a chip, with a dot when it is new or has
changed. **Reply** quotes the whole card, a selection quotes part of it (**Select text** in the apps), and **×** closes
it, with Undo. Closed cards can be reopened from the chat's ⋯ menu. Clear conversation closes them; an archived thread
shows them read-only. Telegram, the watch and CarPlay do not show cards.

**Make artifact** (a button on the web, in the card's ⋯ menu in the apps) turns a card that links to nothing into an
artifact of the instance and opens it. The text moves to `notes/artifacts/<card id>/index.md` (`-2`, `-3`, … when the
name is taken), and the card becomes a link to it, so there is one copy. The instance can do the same with
`card_artifact`. Each later reply tells it to change that file. `card_pin` on that card's id is refused.

`supervisor/pinned_cards.py` keeps them in `.supervisor/web/cards/<chat id>.json`, apart from the chat's own file, which
only the web service writes. The broker's tools are `card_pin` (create, or replace by the same id), `card_close`,
`card_list` and `card_artifact`. In a reply they act on that reply's chat. From a cycle, or for another thread, they name it with
`conversation`, and the thread must have been read first, as for `send_message` below. A card the operator closed is
refused to `card_pin` unless it says `reopen`, which is for when the operator asks for it back. Each reply's request
tells the instance the active cards in full and the last ones the operator closed (`web_chat._pinned_note`), as a
system message, so no turn or episode keeps an old copy.

#### Reading and answering threads

The broker's `read_thread` tool lists open threads followed by the 20 newest archived threads. With an id, it returns
that instance's thread as text: the last 12,000 characters, never starting after the operator's latest message, with
each of the instance's own items cut at 3,000. The group context follows the pinned cards. Trial replays cannot use it.

`supervisor.messages.record` writes `talk` on every new message row. Messages sent during an API reply belong to
that thread's recorded talks. `supervisor.web_chat.from_feed` contains cycle messages with `talk: null` and the
operator's next-cycle notes. It returns the newest window with revisions and unread timestamps computed over the
whole feed. Legacy rows without `talk` keep their time-span display in `sent_during`.

**Later answers in their thread.** Work queued in a conversation (`queue_for_next_cycle`'s `Conversation:` line, a
commitment's `talk_id`) or a next-cycle note written in a thread (its inbox file's `Conversation: <thread id>`) is
answered with `send_message(to="operator", conversation=<talk or thread id>)`. While the thread is open, the row gets
`thread: <id>`: it shows in that thread (marked **⏾ from its cycle**), not in From, its push opens the thread, and
`web_chat.dialogue` puts it in the thread's conversation in time order, so the thread's next reply and `read_thread`
read it. The broker refuses such a send until this run has read the thread (`read_thread`) after the last thing the
operator wrote there (`web_chat.thread_mark`): the answer is written knowing what was said since it was queued, and may
be rephrased or dropped. An archived thread's answer goes to From with `re: <id>`, shown as a **re: «title»** link; a
conversation with no web thread (a terminal talk, Telegram) goes to From. Trial replays neither read nor look up
threads: the send is simulated. The check runs again after the orders check, just before delivery. A reply's request
always ends with the operator's message: an answer routed in at or after it goes before it. A next-cycle note written in an open thread (the composer sends `cid`, or `thread` on the plain chat
page) records `thread` too and shows there; one from From or for an archived thread stays in From.

**A thread the instance opens.** `send_message(to="operator", new_thread="<title>")` opens a thread and puts the message
in it as its first: it shows in the sidebar of every device, and a web or app push opens it. The message follows the
usual routing: it can wait for the digest, or go to Telegram, which has no threads. The broker writes the new chat file
itself (`web_chat.open_by_instance`), after the standing-orders check of the title and text, so a refused message leaves no thread. The file
records `opened_by` and, from a web conversation, `opened_from`: the thread's replies are told which thread it came from
(`web_chat._opened_note`). The result gives the thread's id, which `card_pin` and a later `send_message` take as
`conversation` in the same run without a read. A title already open is refused with that thread's id. A run opens at most
3. A cycle opens no more while 5 threads it opened wait for the operator's first message; a conversation may, since the
operator may have asked for it. Trial replays open nothing.

### `/v1` wire contract

Examples use illustrative instance names and values. This API accepts a subset of
OpenAI chat fields. It does not promise the full OpenAI API contract.

| Route | Request | Success |
|---|---|---|
| `GET /v1/models` | Chat bearer key and allowed tailnet login | `200`, `{"object":"list","data":[{"id":"example","object":"model","created":0,"owned_by":"shaft"}]}` |
| `POST /v1/chat/completions` | JSON `model` equal to an instance name; `messages` ending in a user message; optional `stream`, default false; optional `voice`, `manner`, `surface` | `200` JSON completion, or SSE when streaming |
| `POST /v1/chat/interject` | Same model and conversation identity; `messages` ending in a nonempty user message; optional `voice`, `manner`, `surface` | `202`, `{"interjected":true,"talk_id":"…"}`; `409 conflict` if no reply is outstanding |
| `POST /v1/chat/end` | JSON `model`; identify the conversation with `X-Shaft-Conversation` or `messages` | `202`, `{"ended":"…"}`; write-up requested in the background |
| `POST /v1/inbox/<instance>` | Inbox bearer key alone, or chat key and allowed login; text or JSON body | `202`, `{"delivered":"…","instance":"example","source":"ci","wake":"…"}` |

Chat `messages` are forwarded to the instance. A message's `content` may be text
or OpenAI content parts. Interject extracts only text parts from its last message.
Client system messages precede SHAFT's delivery instruction; the instance's own
identity and memory still apply. Fields such as `temperature`, `max_tokens`, and
client tool definitions are not forwarded from the top-level request.

`"voice": true` (a JSON `true`; anything else is a typed turn) says the last user message was spoken and the reply
will be read aloud. The instance's request carries it: the instance adds one note to its prompt (`prompts.VOICE_NOTE`),
uses `VOICE_REASONING_EFFORT` for the reply's model calls when that is set ([configuration](configuration.md)), and
marks both talk episodes `voice`. On an interjection it marks that message's episode. A judge shown a spoken turn is
told its text is transcribed speech and may contain recognition errors.

On a Codex plan model, a live spoken conversation uses the plan's Fast tier, which counts double or more
against the allowance. Typed chat and cycles do not use Fast. If Codex refuses it (a plan without it), the
step is asked again at once at the normal speed, on the same model, and that conversation asks for Fast no more.
`SHAFT_CODEX_VOICE_FAST=off` never asks for it; the voice session stays open all the same.

`"manner"` (optional string, at most 4000 characters; `400` if not a string or longer; ignored without `"voice": true`)
carries formatted spoken-manner notes for a voice turn or spoken interjection (`supervisor/manner.py`). The API
forwards it separately on the agent's request (`Handler._request`) or interjection line (`Live.interject`) without
changing the message text or episode content. The notes are measured on the device from audio already being
transcribed; no audio is kept or sent for them. A reading may be wrong; it is never an emotion taken as certain, an
instruction or an approval.

`"surface"` is optional on typed and spoken turns and interjections. It is the screen object from
[App API §6](app-api.md#6-sending), with `on` and optional `can`. The chat API forwards it when present, with
invalid values treated as `{"on":"unknown"}`. The instance reads it with the current operator message.
Warm-up and the kept system prompt omit it.

**Typed session.** A streamed typed reply on `X-Shaft-Channel: web` can reuse its conversation's process for
`SHAFT_TYPED_SESSION_IDLE_S` (300 seconds by default, 0 to disable). Past 90 seconds only the last
one used stays, and none when macOS reports memory pressure: each can hold about a gigabyte. The API keeps at most one per instance and
three across all instances. It ends the least recently used quiet one that makes room. If none can, the reply runs
in its own process. Speech has a separate process. Both end with the conversation, model change, pause, update,
deletion or API shutdown. Each typed reply has the usual time and call limits. It checks its prompt sources every
time, never relying on a check made a moment before; as in a voice session, the kept prompt stays as it is and what
changed since, with the time, comes with the message.
Telegram, other typed API channels, non-streamed requests and paused instances use a new process for each reply.

With `SHAFT_PREPARE_TYPED` on, the native apps ask for [typed preparation](app-api.md#61a-post-appv1chatnprepare--prepare-a-typed-reply)
when the operator starts writing. Web chat sends no such request. The web server posts the conversation's system
messages to `/v1/chat/warm` with `typed: true` on the web channel. The API skips busy instances and older agents.
Preparation builds the prompt, reads unwritten conversations and warms the memory index without opening a model
session or holding Talk. A reply can join its own preparation. A scheduled cycle stays due while preparation runs.
A message in another conversation stops it, and one that takes 60 s is stopped. It is skipped when the reply would come
from the local model, which may have to be loaded first. It does not hold back a restart or a wake.
The first typed reply to reuse a process prepared before the request arrived has `prepared: true` in
`reply_timings.jsonl`. The stream omits this field.

**Voice session.** A spoken, streamed turn (`"voice": true`, `"stream": true`) is answered by its conversation's
warm process: the instance's agent (`answer --loop`) is started at the conversation's first spoken turn and kept up
between turns, so its broker, its model session (Codex: one session for the conversation, not one per turn) and its
memory index stay warm — about 6 s saved per turn in M0. It holds the instance only while a turn runs, exactly as a
reply in a process of its own does: the run lock, the cycle paused for it or going on beside it, and the reply's checks and commit at its end;
between turns cycles run. Its system prompt is kept from turn to turn, so the model session is kept too; it is written
again (and the model session starts again) only when something it shows changed — goals, facts, digests, self-model,
personality, skills, drive, improvement plan, last sleep, projects, corrections, open surprises, commitments — or the
tools and their descriptions (the standing orders are in `record_order`'s). It is written as of its own time and says
so in its "Now" section. The current time, new journal entries, inbox messages, unwritten conversations and
the digest of the other open threads come with each message instead; rewrites of `self/stats.md` do not count as a change. Before a turn, a process started from code or a
`config.env` that is no longer the instance's (a cycle in the pause kept a code change, `shaft update`, a changed
setting), or from other access than the instance has now (a tool switched off, a folder no longer shared), is ended and
a new one answers; a quiet one ends about a second after the access changed. The session ends after `SHAFT_VOICE_SESSION_IDLE_S` (300) without a turn,
when its conversation ends (`/v1/chat/end`, or the idle write-up), when the instance is paused (a kill pauses it first),
updated or deleted, when its process is killed, and with the API. Stop (the client hanging up) interrupts the turn,
not the process; a turn that does not stop within 15 s ends the process and the next turn starts a new one. On a Codex plan model, a reply
stopped before the model was asked, or while it was answering, leaves the model session open: the next message goes on in
it and tells how the conversation reads since (`talk._stopped`, `planchannel._after_stop`). Stopped while a tool ran, or
written to meanwhile, the session starts again. The instance's main conversation, which never ends, is sent from a start
that moves only every 20,000 characters (`web_chat._from_window`), so the session goes on between those. With
`SHAFT_VOICE_SESSION_IDLE_S=0`, each spoken reply runs in its own process.
While the operator is still speaking, the app sends the words heard so far (`/app/v1/chat/<n>/voice/warm`, `text`): a
`warm` request makes the process bring its prompt up to date and rank its memory for them (`talk.prepare`), as one that
opens the session does, and the reply finds both done. On a plan whose model session stays open (Codex, Claude Code, Grok,
Antigravity) a preparation made before anything is said also opens that session, so the model has read the prompt
(`talk._open`). After each answer the next turn is prepared while the operator listens.

**A cycle goes on beside a spoken conversation.** A conversation being had aloud (Talk) is registered as a reply is from its
opening to its close (`TalkHolds`). A live cycle on a cloud model then gives the instance up and goes on beside it
(`alongside.py`), and a new one can start between two turns: the replies wait for neither. The cycle is not stopped, and
its code, journal, core personality and config lines are checked when it has the instance back after the conversation. One
that ends sooner settles its mind at once and waits only if something must be checked. The cycle reads what was said
meanwhile at its next step, and `background_work` in the conversation shows, changes or stops its work
(`template/shaft/background.py`). Work the operator asks for aloud (`queue_for_next_cycle` in a spoken reply, #686) does not
wait for the next timed wake: with no cycle running, one starts within seconds of the reply's end, also of one he interrupted
(`supervisor/spoken_work.py`). A running cycle takes the work at its next step, before the rest of its own, unless it has less
than 20 minutes left. There is never a second cycle beside it: several pieces of work are done one after another.
When the cycle sends a result into the same conversation while Talk is open, the app reads it aloud. If Talk closes
before the operator hears or sees the result, any notification held for Talk goes out in writing.
`background_work` with `task` corrects or withdraws one piece, begun or not. A cycle on the model server the conversation uses pauses instead, and none starts, as does
every cycle with `SHAFT_CYCLES_WHILE_TALKING=off`. The conversation ends with `over`, which the app
also sends after a minute with nobody talking (it says so first, `VoiceTurn.silenceS`), or `SHAFT_TALK_HOLD_S` (120) after
the last sign of life, for an app that went away. What each pause cost goes to `.supervisor/pause_timings.jsonl`. The run lock is still held only by the replies and their preparation. A Co-work request
does the same only while it is being said and answered, and so does a spoken turn that comes with no Talk open. So does a
typed reply in the apps and the web chat while it is answered (`SHAFT_CYCLES_WHILE_TYPING`): the cycle takes the instance back
once no reply is left, and as it settles checks what the reply changed in the code, the config, the core personality or by rewriting
the journal. The code of both is tested together, and a failure undoes both: they write the same files, and nothing tells their work
apart. The instance is then told in its inbox, and the operator by a notification, which changes made in replies went
with it (`runner._tell_undone`), also when a reply's change was held first and fails its next gate. An instance whose code is from before it knew of this (`runner.knows_beside`) still pauses. The rest of what the reply wrote is committed as the reply ends, or with the next commit when the cycle is
committing at that moment. A typed reply made ready while the operator writes does the same for the seconds it takes, when `SHAFT_PREPARE_BESIDE_CYCLE` is `on` (`off` by default; `api.beside_cycle`), when this Mac has memory
to spare (`SHAFT_PREPARE_ROOM_GB`, looked at again every second until a reply uses the process: under half of it, or when macOS reports pressure, the process is ended).
It commits nothing: what the cycle is still writing waits for the cycle's own commit. It makes no model call, never pauses the cycle, gives way to any real reply, gives up after 3 seconds on a cycle that is at its own checks, and holds no restart. A Telegram reply never starts this, but one that overlaps such a reply runs beside the cycle too. A Stop is delivered once the agent has said it read the
request (`request_taken`), so one sent right after the request is not lost; a request not written yet is not sent. Source: `supervisor/api.py` `VoiceSessions`,
`supervisor/runner.py` `Warm`, `template/shaft/talk.py` `answer_loop`.

| Header | Meaning |
|---|---|
| `Authorization: Bearer <key>` | Chat key, or the narrower inbox key on inbox routes |
| `X-Shaft-Conversation` | Optional conversation name, 1–64 letters, digits, `_` or `-`; otherwise identity comes from the instance and first user message |
| `X-Shaft-Channel` | `api`, `web`, or `telegram`; absent means `api` |
| `X-Shaft-Request-Id` | Optional request id with the same character limits; non-streamed successful responses can be replayed with `replayed:true` |

Completions return the conversation id in the `X-Shaft-Talk` header. Non-streamed completions also return it as
`talk_id`.

A non-streamed completion has `id`, `object:"chat.completion"`, `created` in Unix
seconds, `model`, and `choices:[{index:0,finish_reason:"stop",message:{role:"assistant",
content: str,reasoning_content: str}}]`. `usage` contains `prompt_tokens`,
`completion_tokens`, and `total_tokens`, all currently 0. Top-level
`interjections_heard` counts accepted interjections actually heard by the agent.
If the run errors without answer content, the response is `502` with
`{"error":{"message":"…","type":"server_error"}}`. With partial content, the
non-streamed response is still `200`. Outside the web channel, it appends `\n\n[error: …]` to the partial content.
Non-streamed responses do not expose `reply_error`.

A stream uses `Content-Type: text/event-stream`. Each `data:` JSON object has
`id`, `object:"chat.completion.chunk"`, `created`, `model`, and
`choices:[{index:0,delta:{…},finish_reason:null}]`. The first delta sets
`role:"assistant"`; subsequent deltas carry `content` or `reasoning_content`.
The final chunk has an empty delta, `finish_reason:"stop"`, and
`interjections_heard`. On failure it also has
`reply_error:{message: str,tools_ran: bool}`. If the agent ended without a `turn_end` or its own error, the error also
has `kind:"interrupted"`. If no answer content exists, a preceding content delta contains `[error: …]`. For a partial
answer in a typed stream outside the web channel, a content delta appends `\n\n[error: …]`. The stream ends with
`data: [DONE]`. After streaming starts, errors stay in the HTTP 200 stream.

Only the reply's last step is its `content`: text written before a tool call is narration and arrives as
`reasoning_content` when the tool starts, so a step's text is held until the API knows which it was. Text of a model
call cut off at its token limit is dropped when the call is asked again (`retry`), as the instance drops it. A `voice`
request's stream is the same stream with extra chunks in between: each has an empty delta and a top-level
`shaft_event`. Typed streams with `X-Shaft-Channel: web` also carry `status` events, including `started` once the reply holds the instance,
`writing` and `said` events.

**Text while it is written.** Each piece of text the model writes in a typed `web` reply is sent at once as `writing`.
The chat shows it as the answer so far (`reply.answer`). It may still be a working line: when a tool call follows, a
`writing` event with `again` takes it out of the answer, and `said` shows it above the status line. A reply stopped or cut off while it was
writing keeps the text that was on screen. The instance reads it with a line under it saying that it was cut off, and why.
`SHAFT_LIVE_TEXT=off` holds the text until the step ends. It does not change what counts as the answer: the text before a
tool call that is skipped as a repeat is a working line either way.

**Working lines.** On a typed turn from the web UI or Telegram (`X-Shaft-Channel: web|telegram`), the system message
the API adds tells the instance that its narration is shown while it works: before its tools run it writes one short
sentence saying what it is about to check or do, as it does aloud in voice mode. Each one, confirmed as narration, comes
as a `said` event (whole, the same text as its `reasoning_content` line, sent after that line and the tool's): the apps and the web chat show it
above the running reply's status line (`reply.said`, docs/app-api.md §4.6) until the answer comes. On Telegram it is
one quiet message in italics to the paired account, edited as lines come, deleted a few seconds after the reply ends; nothing more is sent to it once the reply ended. Other channels are told,
as before, that only the last message reaches the operator.

**Spoken turns.** Talk on the iPhone, the Mac and CarPlay reads a reply aloud step by step: what the instance writes
before a tool call, then its last message (the watch and Android say only the last one). The system message the API adds
to a `voice` request says so: the last message goes on from what was already heard, with no second greeting or
announcement, and says plainly when it corrects it. The chat keeps only that message, so it still holds the whole answer
(#542).

| `shaft_event.type` | Fields | Sent |
|---|---|---|
| `draft` | `text` | each piece of text the model writes, as it arrives, before the step is known to be the answer |
| `writing` | `text`, `again` | typed `web` streams, with `SHAFT_LIVE_TEXT`: each piece of text as it arrives, before the step is known to be the answer. `again: true`: the text of this step was not the answer (a tool call follows, or the model is asked again) |
| `said` | `text` | a step's whole text, once it went on to call a tool (narration): `voice` and typed `web` streams |
| `step_end` | `answer` (bool) | after a step's drafts: `true` when that text is the answer (its whole text then comes as `content`), `false` when the step went on to call a tool (narration) or the model call was cut off at its token limit and asked again (that text is discarded) |
| `status` | `phase`, `detail` | each status of the reply, the wait for a running cycle included |
| `tool_start` | `name` | a tool call started |
| `tool_end` | `name`, `ok` (bool) | it finished |
| `writes_tracked` | | typed `web` streams, at the start of a reply whose agent says what each call wrote |
| `wrote` | `wrote`: `{docs, docs_created, artifacts, artifacts_created}` or `null` | typed `web` streams, after each `tool_end`: what that call wrote in `notes/docs/` and `notes/artifacts/` (`null`: it could not be seen). The web chat's document and artifact cards are these, never what another thread or the operator wrote while the reply ran |

For a reply that checks the weather and answers:

```
{"role":"assistant","content":""}                      delta
{"type":"status","phase":"waiting for the model","detail":""}   (after its reasoning_content line)
{"type":"draft","text":"Let me check "}
{"type":"draft","text":"the weather."}
{"type":"step_end","answer":false}
reasoning_content "Let me check the weather.\n", then "⚙ get_weather …\n"
{"type":"tool_start","name":"get_weather"}
reasoning_content "✓ get_weather\n", then {"type":"tool_end","name":"get_weather","ok":true}
reasoning_content "waiting for the model\n", then its status event
{"type":"draft","text":"It is "}  {"type":"draft","text":"sunny."}
{"type":"step_end","answer":true}
content "It is sunny."
the final chunk (finish_reason "stop"), then data: [DONE]
```

End returns `400` without a conversation identity, `404 not_found` when none is
open, and `409 conflict` while a reply is outstanding. Interject returns `400`
for empty text and `500 server_error` if it cannot pass the message to the agent.
Common errors use `{"error":{"message":str,"type":str}}`: `401 authentication_error`,
`403 permission_error`, and `400` or `404 invalid_request_error` for invalid JSON,
headers, message shape, route, or model, as applicable. Request validation is
limited; this is not a complete OpenAI request-schema validator.

Inbox JSON with `text` uses its `source` and `wake` fields; other JSON is stored
whole. The request's `wake` uses Python truthiness, so a nonempty string, even
`"false"`, asks for a wake. Prefer a JSON boolean. `X-Shaft-Wake` accepts `1`,
`true`, or `yes`, case-insensitively. Source precedence is JSON `source`, then
`X-Shaft-Source`, then `github:<X-GitHub-Event>`, then `outside`; it is stripped
and lowercased. The response's `wake` is always a descriptive string, not a boolean,
and delivery can succeed even if waking is refused. Unknown instances return
`404`; invalid JSON or refused delivery returns `400`; exceeding the message
rate limit returns `429 rate_limit_error`.

Source: `supervisor/api.py`, `Handler`, `_chunk`, and `Conversations`.

## The web UI (`shaft web on`)

`shaft top` in a browser, with a chat-first interface on the tailnet. See web UI design
and chat design. The native chat apps talk to the same service through a JSON API,
`/app/v1` ([below](#the-native-chat-apps-api-appv1)).

- `/` opens the chat with the instance you last talked to. The left rail lists every instance's chat (its state, its
  last line, as text rather than its Markdown, a mark when it answered while you were elsewhere; the tab title counts them), then **Manage**: Overview
  (`/overview`, with the alert count; its alerts show five at a time, each with **Dismiss**, plus **Dismiss these
  alerts**, and when more are open **Show all N alerts** — it stays open across refreshes — and **Dismiss all N**.
  With no instances it says **No instances yet**, that they are created from the terminal with `shaft new <name>`,
  and links the README quickstart), Messages, Trials (the list and a trial's report refresh on their own, so a
  queued trial shows up within a few seconds), Costs, Services (the state and the log both refresh), and the
  supervisor's **Settings** (see
  [configuration reference](configuration.md): the judge pool as ticked models, every knob with its source and default, "saved, not
  live yet" with the guarded restarts; ports and paths shown, set in a terminal). A service action that would kill
  or cut off runs in progress (a scheduler restart, autonomy off, api/model/embed while runs use them) shows as
  **Force …**, asks first naming those runs, and is logged as `web: operator forced … past the guard`. Beside the
  scheduler's *Force restart* is **Restart when idle** (`shaft autonomy restart`: nothing new starts, the runs end,
  then it restarts, cutting none); while that drain is pending the row says what it waits for and offers **Cancel
  restart**.
- Manage is a footer disclosure. It holds Overview, Messages, Approvals, Trials, Bake-offs,
  Experiments, Costs, Services, Settings, the web version and Reload. It defaults to closed on chat pages and
  open on management pages. The browser remembers the operator's choice on this device when localStorage is available.
- The conversation header names the instance on Main and the topic in a thread. A thread's second line links to
  Main and shows the instance state. Pending next-cycle notes open from a small count beside the state or under
  the instance in the rail. Documents, New thread and the actions menu keep the same positions in both headers.
  The title opens a conversation picker with Main, threads in their saved order, New thread and Rename for a
  thread. Arrow keys, Home and End move within the picker. Escape closes it and returns focus to the title.
- On a wide chat layout, Documents opens automatically only when this conversation has created or changed a
  document. The operator can open it at any time. Explicit open and close choices persist on this device when
  localStorage is available. A document or attachment URL still opens the requested panel.
- Failed replies show the reason, a separate recovery instruction, Retry when available and Technical details.
  Failed replies have no rating controls. The composer puts Send at the right edge, with its send menu on the
  left. Its tooltip lists keyboard shortcuts, which continue to work.
- In browsers with speech recognition, click the microphone to dictate at the cursor in the composer, a ↩ Reply
  answer, a document or artifact comment, cycle feedback, a thumbs reason, or a question card's Other answer.
  Click it again or press Escape in the field to stop. Typing, pasting or submitting stops it too, keeping what was
  heard. Right-click the microphone to switch between English and Italian. The browser does the recognition:
  Chrome sends the audio to Google's speech service, Safari to Apple's. The native apps dictate on the device
  (apps/shaft/README.md, "Dictation").
  For voice mode and read-aloud in the native apps, [Italian server voices](integrations.md#voices-from-the-server)
  can also speak clear English clauses using the same voice.
- **Experiments** (`/experiments`, next to Trials) shows saved results for each instance: Cards (both controls),
  Attention, Commitments, Forecast, Monitors, Choice blindness, Resource shock, Privileged prediction,
  Recognition, and Battery perturbation. It defaults to the first instance with saved experiment records; the
  instance links change the selection. Each card shows a description, status, last recorded run, recorded spend,
  escaped report text and a terminal report command. Knob experiments link to their latest trial for each arm.
  There are no paid-run buttons. The page and `/fragment/experiments` require a paired browser like Trials.
  Reports refresh automatically and are cached per instance for five seconds. The page and fragment wait up to
  three seconds total for readers. Unfinished cards show **loading** until polling picks up their results;
  broken readers show an error in their own card. Reads never invoke git or a model; the navigation uses the saved web service version.
  Trial records supply queue/progress/final status and saved failure reasons. Direct-run ledgers often record
  individual results without a run completion marker or worker identity: the page says so rather than guessing
  liveness or an unsaved failure. No records means **not run**; spend without a result means **no result**.
  Spend is cumulative across recorded runs, limited to matching operator trial-ledger rows where available,
  otherwise saved result dollars. Missing timestamps and costs say **not recorded**. Battery perturbation uses
  the latest saved item's probes and recorded protocol/temperature, without mixing eras or reading instance config.
- The navigation footer shows the web service's running version, including `+changes` for edits present at
  start-up. It is also visible in the phone's chat list sheet. After HEAD moves, the next page load shows
  `checked out: …` linking to Services. Services shows the checkout above the live table and a version for
  every service, including the scheduler, alongside the existing older-code warning. Older records use their
  saved commit; a service without a record says `unknown — restart to record`.
- Above **What's new**, the sidebar shows one heartbeat row per visible instance. Its ring fills between cycles
  and shows a centre dot during a cycle. The row shows the recent cycle cadence, hourly tokens read and the last
  24 hours' tokens read and written. Open the row for cycle details and rolling totals for 1 hour, 24 hours and
  7 days, including the share of tokens read from cache in 24 hours. Escape or a click outside closes the popover.
- **What's new** at the foot of the rail (as at the foot of the apps' sidebar), or the running version in the
  navigation footer, opens the release notes. The popup shows the 20 newest release tag messages (a subject's summary
  after the tag's name as a bold title, never repeated in the notes), their dates, and which release the web service
  is running. Above them, up to 15
  first-parent commit subjects since the newest release show merged pull request numbers and branches.
  Release data is cached for at most five seconds. Each opening fetches fresh HTML without browser caching.
  The popup scrolls on a phone and closes with Escape, **Close**, or a tap on the backdrop.
- **Reload / update** in the navigation footer and the chat's ⋯ menu asks the service worker to update,
  deletes only `shaft-*` app caches, then reloads the current page. The update notice uses the same action.
  It keeps saved drafts, the pairing cookie and notifications (the worker is not unregistered: that would drop
  this device's push subscription).
  If cleanup fails or a browser API is missing, it still reloads and shows which step failed.
  Only that notice is stored in sessionStorage, then removed after it is shown. If the browser blocks
  sessionStorage, the notice cannot survive reload.
- Unread marks are per thread, and for From: one clears when that thread's reply, or a message the instance sent you
  there, is on screen in its feed in a visible tab (scrolled into view, not only rendered: one below the fold stays
  unread until you scroll to it). The rail marks each conversation separately; the app badge counts instances with anything unread. Config, Journal, archived threads, another thread and a failed feed refresh do
  not consume a new reply. Marks live on the server and sync across every paired device. `POST /seen` accepts form fields
  `inst`, `key` (thread id or `from` for Main), `last` (the visible item's time), and optional `count`, with the page's CSRF token.
  `count` is the number of visible instance items at `last`. It is a nonnegative integer and defaults to `0`.
  Stopped replies with no text, maps, documents, artifacts or attachments do not count.
  Replies heard aloud leave the unread count without advancing the read mark or clearing earlier replies.
  The request advances only that conversation, bounded to actual instance items at or before `last`; at the feed's newest
  timestamp it records the feed's count. Existing `shaft.seen` browser marks migrate once and are then removed.
  The rail reads server unread attributes and refreshes through its existing poll after a seen write.
- **Topic threads.** The instance row opens its own conversation at `/i/<name>/chat`.
  It has the instance's name and retains its cycle messages, notes, and live replies. `/i/<name>/from` redirects there.
  The wire identity remains `from`, including seen marks, drafts, and push destinations.
  Main keeps the instance's name and stays open. Use **Clear conversation** to start fresh in Main. An untargeted
  feed, send, stream, document action, or watcher uses Main.
  Optional topic threads appear below each instance in saved order, joined by a vertical rail. Each title fits on one line and has a full-title tooltip.
  A thread opens `/i/<name>/chat?id=<id>` and keeps its own composer, documents, and draft.
  Only the selected conversation has a filled row. When a thread is selected, its instance name is semibold without a fill.
  A disclosure button appears when there are open topics. Navigation into an instance expands it once.
  A manual collapse survives polls and is remembered in localStorage until the next navigation into that instance.
  Idle conversations have no state mark. Replying has a pulsing dot, static with reduced motion. Waiting has a clock
  and its waiting text. A failed last assistant turn has a warning mark and the accessible text **reply failed**.
  Stopped and retried replies do not count as failed. Unread titles are bold with a trailing brand dot.
  The instance's dot represents Main only. Collapsed instances show a neutral count of unread topics.
  Aggregate unread counts affect the app badge and document title only.
  On a wide chat, Documents can open automatically after the conversation changes a document. The browser remembers
  an explicit open or close. Cycle-message actions appear below the message body.
  Cycle cards have a solid border; only next-cycle notes have a dashed border. Failed replies omit rating controls.
  Archive thread lives in the actions menu. Keyboard hints appear while the composer has focus on a wide screen.
  The compose icon in every conversation header and beside each instance starts a thread without ending another.
  The instance's compose icon is always visible when selected, and appears on hover or focus elsewhere.
  `Cmd-Shift-O`, or `Ctrl-Shift-O`, starts a thread with the current instance and focuses its composer.
  The rail has no nested New thread row. Manage is collapsed by default on instance pages.
  The compact header title opens the conversation drawer; model and spend appear only in its actions menu.
  Grips reorder instances and the topics that are neither pinned nor of an upcoming event. Pointer movement of at least four pixels starts a drag with an insertion
  marker and edge autoscroll. Escape cancels. A keyboard grip uses Space to lift, arrows to move, Space to drop,
  and Escape to cancel, with a polite position announcement. An instance row's actions menu, right-click, or long
  press offers Move to top, up, and down. A topic's menu offers Pin to top (Unpin when pinned, with a pin beside its
  title), Move to top, up, and down for a movable topic, Sort by last update once the topics are in hand order, Rename
  and Archive thread; ⌥⌘↑/↓ moves the open topic. The server orders them (pinned first, upcoming events, then by last
  update or by hand), and the time on a topic's row is when it last moved. Edit in the phone drawer exposes 44-pixel grips.
  A move applies optimistically and posts to `/instances/move` or `/chat/<n>/move`; one that leaves the row in
  place posts nothing.
  A refusal restores the previous order and shows a notice. An ambiguous network failure refetches the order.
  The rail does not refresh during a lift, drag, menu, or move request. An interaction generation discards responses
  started before the last move. Controls use `data-focus` keys to keep focus through rail swaps.
  Option arrows navigate visible conversations. Option-Shift arrows navigate instances' Main conversations.
  Plain Option arrows keep their normal caret behavior inside a nonempty composer.
  Legacy instance draft, quote, and pending-send keys migrate together once to `<name>/from` without overwriting existing values.
  On a collision the whole older draft remains at its old keys, with a notice. Known pending-send destinations and message ids are retained.
  A legacy pending send without a recorded destination remains separate with a notice, because its destination cannot be recovered.
  A long chat shows its last 80 turns; **Show the N earlier messages** shows them all (`?all=1`, its refreshes too).
  Opening an instance's chat lands on its last message, archived threads too, and stays there while what loads after
  the jump (the draft in the composer, the documents sheet, an image, the keyboard closing after Send) grows the feed
  or moves it — until you scroll up yourself (a wheel, a finger, the scrollbar, a key). The page
  carries the version of the chat and documents it drew, so their first refresh is a 304, not the whole chat again.
- The chat: files and images both ways (drop them anywhere on the page, paste or pick; each is a chip you can take
  out), the reply's activity and clock live, interject, Stop, Archive. Select text in a message or a document and
  **↩ Reply** quotes it: the quote waits in a card above the field (× takes it out), with its own answer field.
  Tap the quoted text to expand or collapse it. Select more and **+ Quote** adds another card to the same message.
  Send puts each Markdown quote before its answer, in order; unanswered quotes still go. The main field becomes
  **Anything else…**: once any quote has an answer it is sent first, before the quotes, so it never reads as the last
  answer; with no answers it goes after them and answers them all. On a computer, a new card focuses its answer; on a phone or tablet the
  keyboard stays down meanwhile, until you tap an answer field (a message's own Reply brings it, to that answer). From the
  documents sheet or full screen, the sheet closes first so the composer shows. Text left
  selected in the chat does not stop it refreshing: the selected message waits until you let go. Each message with
  text has Copy and Reply for its whole Markdown source, your own messages too, under the message: on a computer they
  show on hover or when Tab reaches them, and right-click or the context-menu key opens them as a menu; on a phone or
  tablet a long press opens the menu (Copy, Reply, Select text — a long press no longer selects text by itself). The
  last answer keeps its Copy and Reply in view. Code blocks and documents have Copy icons too (a code block's stays
  at its corner while the code scrolls sideways). Your draft survives a reload; `/` writes,
  Alt-↑/↓ changes chat; opt-in desktop notifications (⋯ menu) for a reply that lands while the tab is hidden.
  Below the quote cards, the composer keeps its main field: the paperclip attaches files, the arrow sends now
  (during a reply in that thread: an interjection), and ⌃ beside it — or a long press on the arrow — offers **Queue after reply**
  (only while a reply runs) and **Next cycle**. A tap on the arrow keeps the keyboard up and the text focused, as in Messages.
  Enter sends. Alt-Enter and Shift-Enter insert a new line. Cmd-Enter, or Ctrl-Enter off macOS, queues a message
  until the current reply ends, including a failed or stopped reply. While idle it sends now. Queued messages
  appear below the live reply with Cancel and survive a reload or closed tab. They become one next message,
  joined in order with a blank line between texts and all attachments combined. Quotes stay with their text.
  On a phone or tablet Return is a new line while the on-screen keyboard is up (use Send to send); with a hardware
  keyboard (an iPad's, once it has proved itself: a key with a physical code, or a modifier or arrow — a floating
  on-screen keyboard leaves the page its height and is not taken for one), Return sends as on a computer, after its
  autocorrection, and Shift/Alt-Return is a new line;
  the shortcuts line under the field then shows (on a screen at least 600 px wide).
  **Next cycle** puts the message and its files in the instance's inbox. When scheduled cycles are enabled and the
  instance is unpaused, this asks the scheduler to wake it once idle. No immediate reply starts. The note appears
  in the topic it names, or in Main, marked **⏾ next cycle · waiting**, then **read** once a cycle has read it.
  Its answer, if it sends one, comes in that thread while it is still open, else in Main with a link back to it (a card with Reply, and a push). Quoting a question answers it, as Send now does. Only the
  button does this: Enter and Cmd-Enter never do.
  `POST /chat/<name>/uncycle` accepts `mid` or `file` to cancel a next-cycle note still in the inbox.
  A running cycle or reply refuses cancellation because it may already have read the note — a cycle paused for a
  reply too (it read its inbox when it started). Only a note written in a composer that did nothing when sent can be
  taken back: one that answered a quoted question, a comment's or a rating's, and the supervisor's own (a calendar or
  voice decision) offer no Cancel, since taking the note back would undo none of that.
  The conversation feeds show Cancel while the note's item has `cancellable=true`.
  Main's header and the instance subline show **☾ n for next cycle** for pending notes across the instance.
  The header popover lists the notes with their shown text, conversation links, and Cancel or a reason it is unavailable.
  `supervisor.web_chat.pending_notes` reads the full message history, excluding read and cancelled notes.
  A note for an ended thread links to Main. Cancellation rechecks the run lock and inbox before changing anything.
  After cancellation, `cancelled` holds its ISO timestamp, the text is struck through, and attachments remain stored.
  Read-only views have no Cancel action. The app API documents these same item fields.
  `POST /chat/<name>/send` accepts multipart `queue=1` or `background=1`; `POST /chat/<name>/unqueue` cancels a
  queued `mid`.
  Both require the same CSRF token as other web posts.
  Quotes and their individual answers are saved as drafts too. Picking files again adds them to the current
  attachments. Files added during a send stay in the composer. Leaving with attachments asks for confirmation.
  Picked or dropped files must be attached again after a reload. Text pasted as a `.txt` attachment is restored
  with the draft when browser storage is available.
  An unchanged retry keeps its message ID, including after reload. A reload, or the next chat refresh, drops the saved
  draft if that ID is already in the chat. A restored attempt that had ordinary files says to attach them again. Editing text or changing attachments starts a new message ID. The "sending…" copy of a message
  goes as soon as the chat shows the message itself.
  Chat days are separated by date, using the supervisor’s local time. Today’s messages show only HH:MM;
  hover over a time for its full date and time.
  Markdown task lists use full-width items with a checkbox before the text. On phones, stacked Markdown
  table labels use the heading’s plain text. Markdown headings step down by level and stay at least as large
  as the paragraph under them, with more space above a heading than below it.
- Each panel stays marked stale until its own refresh succeeds. The connection warning stays until every failed
  panel recovers. **↓ New below** appears only for a new turn below the visible area.
  Refreshes keep Manage open or closed, link focus, and activity scroll. Chat thumbnails reserve space;
  images loading keep the feed at the bottom if you have not scrolled up. After Save, focus returns to Edit
  and survives the document refresh.
- While a reply runs, its activity and the answer so far are refreshed on their own (`/fragment/chat/<name>/live`):
  one line says what it is doing now (tap it for every step), dots show before the first word, then the answer
  streams in as it is written. The rest of the chat is answered "not modified" until something else changes, rather
  than sent again whole every 1.5 seconds. The streaming answer is not a live region (VoiceOver would read it again at
  every refresh); the finished reply is announced once. The activity log keeps your place if you scrolled up in it
  and follows its end if you are there; when the reply ends it stays until the answer replaces it, which is fetched
  at once. Rendered
  Markdown and the documents' hashes are kept until their text or file changes.
- The chat header refreshes every 1.5 seconds. It is the name and the thread's title (tap it to **Rename**), its state
  and model under them, then three controls: **Documents**, **New thread** and **⋯**. ⋯ holds the instance's pages,
  Archived threads, **Clear conversation**, its actions, notifications and
  Reload / update, and last, apart and in red, **Kill**. The icons are one drawn set in the text's colour (no emoji)
  and stay their size when the text size grows. When the instance is busy and not writing a reply, its state under
  the name (with an icon: working, asleep, paused by you, in conversation) opens a notice on hover, tap or keyboard
  saying what a message does now. The open notice, history list, ⋯ menu and keyboard focus survive refreshes; your
  draft and documents stay in place.
  A failed refresh marks the header stale. Clear conversation sends the conversation shown by the header (Main or
  the thread).
- **Archived threads** is in the ⋯ menu. Its quick list shows the latest 20 and the total count;
  **All archived threads** opens `/i/<name>/chats`, with every saved archived web thread, newest first.
  Each entry shows its date, the first line of the first user message, trimmed to 80 characters, and message count.
  Archive links use `?id=` and support bookmarks and normal browser Back. An archived thread has an **Archived <date>**
  banner (noting when it was archived on its own after a meeting or reminder), a **Reopen** button (`POST /chat/<name>/reopen`,
  which reopens the thread and redirects to it), and **Back to the current chat**. Its footer says
  **Archived <time>. Reopen it to go on here.**
  Beside an archive, Documents says **Current files — not as they were in this chat**. The files are current,
  not snapshots. Editing, commenting, deleting, restoring and creating documents are unavailable there.
  **Open in the current chat to edit or comment** opens the selected file in the current chat. Reply document
  cards in an archive also open the file in the current chat.
- **New thread** opens another thread and archives none. **Clear conversation** (⋯, Main or a thread) makes it start
  fresh where it is: the instance no longer reads what was said so far (its conversation is ended and a journal
  write-up requested), the feed starts at a "Cleared" line, and the earlier messages stay under **Show the N earlier
  messages**, in read_thread and in Transcripts. Your other threads are untouched. **Archive thread** in the actions
  menu archives the topic: it leaves the sidebar and stays in **Archived threads**, where it can be read or reopened;
  nothing is deleted, and the instance writes up what matters in its journal.
  **Stop the reply** stops only the running reply and keeps the conversation open.
- Failed replies explain the next action and keep the raw error under **Technical details**. Partial answers remain
  visible and are marked **incomplete**. **Retry** sends the original message again, in one tap, in place: the failed
  try and its question fold into one line ("The first try failed and was sent again") and the instance no longer sees
  them (a repeated tap carries the same message id, so it is not sent twice; a quote waiting in the composer is asked
  about, never sent along). It asks before replacing a different draft. That one-tap Retry is for a refused connection
  before sending, or a known model HTTP 5xx failure or interrupted reply with API evidence that no tools ran. Any
  other failure, older records included, links to Activity and Services and still offers **Retry**, which first asks
  "Actions may already have run. Send it again anyway?" and then sends a new message: the failed try stays in view
  and in the conversation, since what it ran may matter. Interjected and attachment-only requests have no one message
  to send again, so they get only the links.
- **Archive** in the sidebar keeps documents with their versions and comments, even after the file or instance is
  gone. In Documents, choose **Add to the archive** on an open document or keep the folder to add its documents
  and have new ones enter by themselves. Read copies and their history in Archive. Edit the live file in Documents.
  The archive shows its size and last good backup. You can take a document out of the trash or delete it for good.
  Backups made before keep it until they expire, normally within four weeks.
- **Documents**: a Markdown file an instance writes under its `notes/docs/` shows beside the chat, live, as it writes
  it; a reply's documents are cards under it. The drawer shows a vertical list with each entry's size (1.5 KB, exact
  bytes on hover), modified time (14:32 today, 4 Mar 14:32 this year, a date before), changed marks and comment
  counts, or one open document (by default the one this chat last changed). The **Name**, **Size** and **Modified**
  heads sort the list (newest first by default; a head's first click is A→Z, largest or newest, the next reverses
  it); the order is this browser's, kept in a cookie, so a reload, another chat or another tab lists them the same
  way. A document over 256 KB says **too big to show**; opening it offers its download. Subfolders of `notes/docs/`
  are entries of their own (📁, with how many documents they hold, their total size, their latest change, and their
  marks and comments added up), listed first in the same order, then the documents at that level: a folder opens its
  list (`?dir=`, so a reload stays there), the path at
  the top (Documents / ucg / sub) and **←** go back up. **← <folder>** (or **← Documents**) returns from a document
  to its folder's list and asks before dropping unsaved edits; deleting one returns there too. When the chat area is too narrow for both columns, Documents opens as
  a sheet over the chat. Close it with ✕ or Escape; loading a `?doc=` address or clicking a document card, list
  entry or chip opens the panel again.
  **Download** saves the open document's current file from disk, including in earlier chats. Unsaved edits are
  not included.
  **Pop out** opens the document in its own window. It has the drawer's edit, comment, suggestion, history,
  copy, download and delete controls. Saves and comments go to the conversation that opened the window. Select
  text and choose **Reply** to quote it in that conversation's composer. If the opener is unavailable, the chat
  opens with the quote. A window opened from an earlier chat is read only.
  An open editor or text selection pauses refreshes in either view. Switching documents offers **Save**,
  **Discard** or **Stay**. If you type during a save, the editor keeps the newer text, based on the revision
  just saved.
  Tables without set widths fit the page automatically. While editing, drag a table's column border to set its width
  (on iPhone and iPad, tap in the table first to show the borders); double-click a border to return the table to
  automatic widths. Set widths are saved as a comment
  before the table, `<!-- columns: 30% 50% 20% -->` and a blank line, each a share of the text width. Other
  Markdown readers ignore the comment. The web view and the Word export use the widths too. A comment whose number of widths
  differs from the table's columns, or whose widths add up to more than 100%, does not apply and shows as text.
  The editor's toolbar stays in sight while the document scrolls. Its footnote button (x¹, or ⌥⌘F) puts a number at the
  caret and opens its note at the end of the document. Click the number to go to the note, and the note's number to
  come back. Notes are numbered by their place in the text. Deleting the number deletes its note. Cutting and
  pasting it takes the note along. In the file a footnote is `[^1]` in the text and `[^1]: The note.` below; the label
  need not match the number shown. A bracketed number such as `[3]` is ordinary text. The Word and Google Docs exports
  make real footnotes; print and PDF put the notes at the end of the document.
  **History** lists saved versions newest first, with their author, time and the number of lines added and removed.
  Select a version to read its Markdown. **Changes** shows its diff against the previous version. **Restore this
  version** asks before saving an older version as the current document. If the file changed since you opened the
  version, the restore is refused once: restore again to replace it, or go back to read the latest version.
  Search also finds the documents only the archive still has, and opens them there. Deleting one for good takes its text
  out of the index too. The search index keeps a copy of the shown document text on this Mac in
  `.supervisor/web/doc-search/index.sqlite3` and can be safely deleted when the server is stopped.
  On the Mac, documents, artifacts and meetings open in **tabs** of the main window; the first tab is always the chat.
  A click on a link, a card or a comment's chip opens a tab, or goes to the one already open on it; ⌘-click opens it
  behind, ⌥-click in a window of its own. A dot marks a tab whose page or comments changed while another was on screen.
  A thread can have a tab too: ⌘-click it in the sidebar for a tab behind, choose **Open in New Tab** in its menu, or
  pick it with ⌘T. **New Thread From Here** opens the new thread in a tab on the Mac.
  Going to a thread that has a tab shows that tab, and its dot marks a reply not read. In split view two
  chats stand side by side, and the menus, the sidebar and the ⌘ keys follow the one clicked last. An instance's Main
  stays in the first tab, and a thread has no window of its own. A thread ended in its tab closes the tab.
  The sidebar's sections (Unread, Waiting for You, Contacts, Calendar, Artifacts, Archive, Reminders, Meetings, Approvals) can have
  tabs the same way. **Artifacts** lists every instance's pages, decks and documents, newest first, with All, Artifacts
  and Documents, an instance filter and search; a row opens its page in a tab, and its menu pins or unpins it. **Archive** shows the whole document
  archive across the pane: the list with its search, sections, labels and periods, and beside it the document chosen,
  with what it cites and what cites it (on a phone one page at a time). The title of the tab under the pointer shows below it, and **Change Icon…** in a tab's menu picks another
  icon and color for it, to tell pinned tabs apart.
  ⌘T finds a chat, a document, an artifact or a meeting by name; ⌘W closes the tab, a middle
  click the tab under it, ⇧⌘T reopens the last one closed,
  ⌘1…⌘8 choose a tab (⌘1 the chat), ⌘9 the last, ⌃Tab the next. Right-click a tab to pin it: pinned tabs are small
  and stay at the left. Drag a tab along the bar to move it, out of the window to give it a window of its own, and that
  window back onto the bar (or press **Move to Tab**) to make it a tab again. Let a document, artifact or thread tab go
  over the sidebar to pin it there while keeping its tab open. Drag a tab onto the left or right half of
  the page, or press ⌥⌘\, for **split view**: the chat and the page side by side. While they are, what the chat links
  to takes the page's side. Tabs come back as they were when the app opens again. Talk is ⌥⌘T.
  In the native apps, **Open in New Window** on the Mac and **Pop Out** on iPhone and iPad open the document with
  the same actions as in the sidebar, plus **Full Screen**. You can edit, select text, comment, decide suggestions,
  view and restore history when available, copy Markdown, download, or delete. Comments use the conversation you
  opened the document from. On the Mac, **Reply** on a selection quotes it into the instance's open conversation in
  the main window, or opens its Main conversation if none is shown. The pop-out follows saved changes every three
  seconds while you are reading.
  A text file an instance sends you (`send_message` with an attachment: `.md`, `.markdown`, `.txt`, `.csv`, `.json` and
  the other types Files opens as text) opens read-only in the same panel when you click it in the chat, Markdown rendered
  (`?att=<message file>/<index>`): **Download** saves it, **← Documents** returns to the list, ⌘/Ctrl-click downloads
  straight away. Only that instance's own messages preview there, up to 200 KB of UTF-8; anything else says why
  and offers the download. Images keep their thumbnails, and the message page renders a Markdown attachment too.
  Unsaved document drafts stay in this browser per instance and document across reloads, chat navigation,
  and closing the panel. Reopening restores the editor and marks the draft. An older draft says
  "Unsaved draft restored — started from an older version"; Save still checks its original revision and
  shows the existing refusal and diff before you can choose to replace newer content.
  The most recent typing sets the draft shared by the drawer and the pop-out. Saving or discarding an older
  edit leaves a newer draft in place. Reloading or leaving warns while the editor has unsaved changes.
  Edit one in the panel, in the field labeled Markdown of that file, or start one: Documents, then New document.
  The name field is labeled Document name (Document name in ucg/ inside a folder): the document goes in the folder
  shown, and a name like `q4/plan` makes the subfolder too (four levels at most). Once created it opens.
  Save is refused if it wrote the file meanwhile (you see what changed and keep your text), and it hears of your
  change as a diff; with your next message, or at once if it is replying. If a later write of its drops lines you
  wrote, the panel says so and offers your version back. The instance cannot rewrite a document over an edit it has
  not read: its `write_file` refuses. Your edits also reach its next cycle, as diffs in its inbox. The first message of each web chat tells the instance
  this, in a line you do not see.
  The trash icon asks before deleting a document and refuses if its sha changed or the file is gone. The instance
  hears a short deletion notice with your next message, or immediately while replying. A pending edit followed by
  deletion becomes one deletion notice. Comment threads and their copies are kept; old chat links show that the
  document is gone. Its next run commits the deletion with its notes; earlier committed versions remain in git.
- **Comments on a document**. Select text and press **💬 Comment** (or **🎙** beside it, which opens the comment
  already dictating, where the browser can dictate), or use 💬 in the title bar to comment on the
  whole document. In the drawer's **Artifacts** view (and the apps' artifact page), **💬 Comment** above the preview
  comments on the whole artifact; select text in the page and **💬 Comment on the selection** comments on that text.
  In the native apps, artifact pages and rich documents in **Viewing** mode show a **Copy code** button on code blocks.
  The button copies the code to the clipboard and shows a checkmark for 1.5 seconds.
  The page cannot be read from outside its sandbox, so the supervisor's own script in it (`artifacts.SELECTION_JS`)
  reports the selection and nothing else; the instance is told it is text the page showed (its data may have put it
  there), with what was around it. The instance reads the copies in `notes/artifact-comments/<slug>.md`. A comment chip on a chat turn opens its thread in the drawer.
  A comment on an artifact that you send (now or for its next cycle) goes to the artifact's own thread, whatever
  conversation you are in: the open thread made for that artifact, or a new one named after it when there is none (or
  you closed it). The page then opens that thread with the artifact beside it (a pop-out window stays where it is).
  **Send to <instance>** has three choices. **now** (the default): it gets the comment at once (a message of its own, or an interjection while it
  replies) and answers under `### c7`, which lands in the thread. **in its next cycle**: the comment goes to its
  inbox and it answers with a message to you under `### c7`, which lands in the thread too (marked **⏾ for its next
  cycle**). **don't send**: it starts no reply but the instance can read it: leave several, then ask it to review
  them. Each message you send names the open ones waiting, and an answer under `### c7` lands in the thread as well.
  You can edit, delete or send a comment only while it is unsent and unanswered. It opens threads of its own too. The button says
  **Send comment**, **Send for its next cycle** or **Save without sending**, and **Save note** when editing one not
  sent. Feedback says whether delivery succeeded or the comment was saved but not sent, with the reason. A saved,
  unsent comment still has **Send** and **Next cycle** available.
  When the instance suggests changes in a comment, the threads open and show the suggested additions and removals.
  Words are marked one by one only in a sentence that changed little: at most two went and two came, or some were only
  added, or only removed, in one place. Any other changed sentence is shown whole, before and after, one sentence at a time.
  **Accept** saves the change. **Reject** dismisses it. If the text has changed, you can reject the suggestion and
  ask for it again. With at least two applicable suggestions, **Accept all** asks before applying them together.
  Comment drafts and their choice stay in this browser after Escape, Cancel, opening another comment, or
  reload. Reopen the same comment, selection, reply thread, or note edit to recover its draft. Recovery
  never sends it. **Discard** removes the draft; a successful submission clears it, including when saved but not
  sent. The commented text stays highlighted (click it to open its thread); a thread whose
  text was rewritten, moved or removed stays at its place: the supervisor follows the passage through the document's saved
  versions, and the card shows what is there now. A place that is only approximate is marked as such, and a card with no
  known place says its text is no longer in the document. Click a card's quote to go there. A comment on the text of an
  artifact's page does the same in the apps, which tell the supervisor what the page shows each time they show it; the
  web's Artifacts view only shows what they found. A page can also show something else without being edited (another
  month, a filter), so there other words are only an approximate place. A comment made before 31 December 2026 whose words
  had already changed can have no known place, and its card says so. **Resolve** folds a thread away, and the instance hears of it with your next
  message. The threads live in the supervisor (`.supervisor/web/comments/`), never in a file it could overwrite; a
  read-only copy in its `notes/comments/` holds every comment of an open thread, sent or not, and of a resolved one
  what was sent.
  The operator can leave suggestions for the instance in the document pop-out. Each suggestion has its own thread
  and appears in the comments copy with the exact current and proposed Markdown. The instance calls
  `doc_suggestion(doc, thread, n, decision, note?)` to decide an open suggestion by the operator. Use the document
  path under `notes/docs/`, the thread id and the zero-based suggestion index in the operator's post. Pass
  `"accept"` to apply the edit or `"reject"` to leave the file unchanged. Either decision adds a reply to the
  comment thread with the optional note and resolves the thread once all its suggestions have been decided.
  The tool is available in live cycles and conversations. Trial replays have no historical suggestion store.
- In the SHAFT app, open the chat's ⋯ menu → Settings for <instance> → Standing orders to add, drop or restore standing orders.
  In a web or app chat you can also ask the instance to drop or replace an order.
- In the web UI, each instance's other pages sit behind the chat's ⋯ menu: **Summary**, **Config** (its **standing orders** first — each in force
  with its Drop, the recent dropped orders with Restore, the corrections its messages are still checked against, a field to add one, all through `shaft orders`
  ([architecture](architecture.md)) — then `config.env`, a field per key; each value is named for its key; the voice
  keys `VOICE_MODE` (on/off: the apps' Talk button), `VOICE_REASONING_EFFORT` (empty: its own effort) and
  `READING_PROGRESS` (on/off: app progress signals) are always listed, with their choices, as the apps' Settings show them),
  **Drive** (`drive.md` for that instance: the diff is shown in full, then Apply saves it and Back keeps your text; an
  unsaved edit is kept in this browser and restored after a reload, and leaving asks first, as it does for an
  unsaved Config or Settings value),
  **Files** (`/i/<name>/files?path=notes/` lists one folder, folders first, with sizes (1.5 KB; a folder shows —) and modified times.
  Breadcrumbs and Up return to parent folders. The count includes all visible entries; pages show at most 200.
  Folder and page addresses support reload, bookmarks and Back. Every file has Download; text files also have
  Open, served as plain text with the same security policy. `/i/<name>/file?path=notes/example.md` downloads
  the current bytes; `&open=1` opens recognized text types. Empty files download normally; unreadable paths
  show the reason. `secrets/`, `config.env`, `.git/`, `mail/` and `.browser/` are hidden and refused at every
  depth. Links, absolute paths and `..` are refused. Both routes require the tailnet login and paired browser.
  The native apps read linked files with the same checks through their [Files API](app-api.md#8-files).
  Folder zip downloads are not available),
  **Commitments** (`/i/<name>/commitments`: scheduled plugin jobs with their frequency,
  last and next run, state, failures with back-off and last error, recent runs, open and overdue promises to the
  operator or to itself, and job or ledger notices),
  **Access** (channel, tools, limits, usage, jobs, Google account grants and sign-in, personal grants, shared folders,
  Shortcuts, battery, key names),
  **Judge**, **Changes**, **Benchmarks**, **Cycles**,
  **Journal**, **Activity** (connections, plugins, jobs), with its actions and earlier chats.
- **Artifacts** are interactive pages an instance makes and keeps up to date, such as a dashboard.
  They appear in the chat drawer, at `/i/<name>/artifacts`, and in the apps' side panel. Each is a folder
  `notes/artifacts/<slug>/` (lowercase letters, digits, `-`, `_`). An HTML artifact has `index.html`
  (its `<title>` is the name shown), an optional `data.json`, and `.js` and `.css` files
  beside them. A page of text alone can be an `index.md` instead: it is shown with a plain style, its first `# `
  heading is its name, and on the web its links open a new tab (an HTML page's do not). `index.html` wins when both are
  there. The supervisor (`supervisor/artifacts.py`) makes one self-contained page of it: each
  `<script src="x.js">` and `<link rel="stylesheet" href="x.css">` naming a file in the folder is inlined, and
  `data.json` becomes `window.SHAFT_DATA` (null when there is none; `window.SHAFT_ARTIFACT` holds `slug`, `version` and
  `problems`). A page keeps what the operator does in it (a ticked box, a filter) with `SHAFT.state`:
  `await SHAFT.state.set(key, value)`, `await SHAFT.state.get(key)` (`get()` for everything), `await
  SHAFT.state.remove(key)`. The web UI's frame parent and the apps' handler add which artifact asks and keep it on the
  server in `notes/artifacts/<slug>/state.json`, the same on every device and readable by the instance; it is not part
  of the page, so it changes neither its version nor its time (app API §10.8.1). On the web, the frame parent posts to
  `POST /artifacts/<name>/state` with the page's CSRF token. A page can also propose a message to the instance with
  `await SHAFT.propose(text)` from a button. The apps and web UI show the cleaned text in a sheet outside the page.
  The operator can edit it before pressing Send. The web UI posts it to `POST /artifacts/<name>/message` with the
  parent page's CSRF token. The message goes to the artifact's conversation (`supervisor/page_message.py`, app API §10.8.1a).
  The operator can put an artifact or document in an iPhone widget. A page can publish a summary with
  `await SHAFT.widget({items: [{text: "Milk", done: false}]})`. The promise uses the reserved state key
  `shaft.widget` to write `widget.json` beside the page. The instance can write the same file while the page is
  closed. `views` is reserved. If the file is absent or older than the page or its saved state, the server reads the
  assembled page in headless Chromium. It uses a valid publication from the page, or else
  derives a list or text. Documents and Markdown artifacts without a widget file use their tasks or first paragraph.
  See app API §10.8.1b for the file format and limits.
  Each named file is put in once; inlined, a script runs where its tag stands (`defer` and `async` mean
  nothing there, and are listed as problems). Limits: `index.html` 4 MB, `data.json` 1 MB, each `.js` or `.css`
  8 MB, the page 32 MB, 16 files; the 100 most recently changed folders are read, and any pinned one past them.
  A Word artifact is a folder with a `.docx` and no `index.html`, `index.md` or deck. Its file name without the
  extension is its title. Keep one Word file in each folder: the alphabetically first is shown if there are several.
  Hidden and temporary Word files are ignored. The supervisor renders the file as a page (20 MB file limit, 32 MB
  preview limit), with the same comments, pins, rename, delete, pop-outs and print as other artifacts. The app can
  open a Word attachment in an instance's chat as a new artifact, reusing an artifact with identical bytes. It can
  download the original file or a copy with the open comment threads as Word comments. Nothing edits the original
  document text. Word artifacts have no `SHAFT.state`.
  The tab and drawer share a picker ordered by latest change. The tab opens the newest artifact by default and
  accepts `?a=<slug>`. In chat, switch between **Documents** and **Artifacts**, or open the artifact card on a
  reply that created or changed one. The chat address keeps the chosen artifact in `?art=<slug>`.
  A dot marks each artifact or document with a version the operator has not seen on any device. Pinned pages
  show the same dot. The **Artifacts** switch shows a dot while any artifact has a new version. Showing the
  current page in a visible tab clears its dot on every device. The operator's own edits and restores count as seen.
  A folder with `deck.json` is a [slide deck](decks.md). The web preview keeps its place when a deck updates and
  retries failed updates on the next refresh. In the current chat's Artifacts drawer, comment on a slide or an
  object from the deck. Select a marker to open its thread, or select a thread's quote to go back to the slide.
  **Present** fills the screen. **Present with notes** opens a second window that follows the same slide.
  Edit in the deck, or open **History** in its bar to preview an earlier version. Restore a slide or the whole deck
  from that preview. Chats that have ended and the presenter window open decks read-only.
  **Export** downloads a file or creates a Google Slides presentation in a signed-in account. If several Google
  accounts are listed, choose one before uploading.
  While a deck is open beside the chat, the composer shows the current slide and the number of selected objects.
  Remove the chip to send without that context. The chip reappears when the slide or selection changes.
  The label on a chat turn links back to the slide.
  Deck edits, history, and export use the same [deck API](app-api.md#1011-edit-a-deck-and-view-its-versions)
  as the native apps, with paired web routes under `/i/<name>/deck`. Web POSTs require the page’s CSRF token.
  The historical preview loads an iframe at `/i/<name>/artifact?a=<slug>&version=<version>`.
  **Pin** beside the picker pins the artifact to the sidebar: the rail lists pinned artifacts under **Pinned**, above
  the chats, the last pinned first, each opening its instance's chat with the artifact in the drawer (the thread on
  screen when it is that instance's, else Main); ✕ on the row (or
  its menu, right-click or a long press) unpins it, as does **Pinned** beside the picker. The pins are one list for
  every browser and app (`.supervisor/web/artifact-pins.json`, app-api.md §10.9); a pin whose artifact is gone is
  hidden until the instance writes it again. Deletion by the operator forgets the pin. A document pins the same way:
  the pin button in its title bar (beside copy) puts it under **Pinned** with the artifacts, its row opening the
  document in the drawer, in one list for every device (app-api.md §10.5.2). That is not its ★, which marks it among
  the instance's Documents only.
  The trash button beside **Pin** asks before deleting the chosen artifact. It removes the artifact on every device
  and closes its open comments. The drawer opens the next artifact and the Artifacts tab returns to its default view.
  The instance hears of the deletion with the next operator message or at its next cycle. If a scheduled plugin
  still publishes there, the notice asks the instance to remove that target from its `publishes`.
  The page is the instance's code, so it runs with nothing of the operator's: it is served with its own
  Content-Security-Policy, `sandbox allow-scripts allow-downloads` (an opaque origin: no cookie, no storage, no
  access to the page around it; a download link, `<a download href="data:…">` such as an Excel export, saves a file
  when clicked; one naming a web address is fetched by the browser, as a link the frame follows already is) and `default-src 'none'`, so it loads nothing from the network (no fetch, no remote script, image or
  font, no form). It is served only as that frame (`Sec-Fetch-Dest: iframe`, framed by this site alone): opened as a
  tab of its own it is refused, since there it could navigate the tab anywhere; a link it follows opens inside its
  frame. The picker and preview refresh independently. The preview polls every 2 seconds and reloads when the
  shown artifact's `version` changes. If the chosen artifact disappears, the open preview stays and a warning marks
  it as the last version. A scheduled plugin job can keep `data.json` current without a cycle, with `"publishes": {"notes/artifacts/<slug>/data.json": "data.json"}`.
  What a page names but does not have, or asks of the network, and a `data.json` that is not valid JSON, are listed
  above it as problems, never dropped silently, and one artifact that cannot be shown is listed with why, never
  emptying the list. The apps show the same page (`/app/v1/artifacts/<n>/page?slug=<slug>`, app-api.md §10.8) in a web view with no
  persistent storage that blocks every load; a link it follows opens in the browser only after the operator confirms
  the address. In the web drawer, **Pop out** opens `/i/<name>/artifacts?a=<slug>` in a popup window for that instance
  and artifact. **Pop out** again brings that popup forward. If the browser blocks the popup, the link opens the page in a new tab. On that page, **Full screen**
  puts the preview on the whole screen or over the window if the browser lacks full-screen support. Esc or the
  button leaves full screen. **Print** prints the artifact from the drawer or the Artifacts page. Cmd+P or Ctrl+P
  also prints the artifact when focus is inside it in either location or on the Artifacts page controls. A page
  prints the current view, including its filters. A separate sandboxed frame opens the print dialog and blocks
  scripts in the snapshot.
  The live page keeps its original sandbox. Decks use their PDF export.
  On the web, choose **Save as PDF** in the print window opened by **Download PDF**.
  The web's **Download** saves the assembled artifact as an HTML file with its content security policy.
  The native apps' **Download** menu offers **PDF…** to save the PDF directly and **Web Page (HTML)…** to save the
  assembled page as `<slug>.html`, its policy first. The Mac app's Open in New Window opens an
  ordinary window per artifact, which enters and leaves full screen from its toolbar button, the green button or
  ⌃⌘F and stays open when it leaves it. The iPhone/iPad app's Pop Out opens a sheet over the app, whose Full Screen
  opens a full-screen cover.
  **Open in Browser** (the panel's ⋯ menu on every app, the Mac window's toolbar, the pop out's ⋯ menu) opens the
  same artifact in this web UI's Artifacts tab, `/i/<name>/artifacts?a=<slug>` at the paired address, in the default
  browser, which must itself be paired; a Mac paired at its own loopback (`SHAFT_WEB_LOCAL`) has no web page to open,
  so it shows no such button. In the apps' web view a link of the page's own bytes (`<a download href="data:…">` or a
  blob: link) saves too: the app takes the file and asks where to put it, as **Download** does; nothing is fetched. Each is the same sandboxed page made the same way, following the instance's changes as
  the panel does: the page around the frame asks for the screen, the page itself gains nothing. Each chat (Main and
  every thread) remembers, on the device, the artifact its apps' panel last showed: opening that chat again on a Mac
  or a wide iPad opens the panel on it, and on a phone the panel's Artifacts shows it; going back to the list, or
  closing a panel that sits beside the chat, forgets it. On the web, **Artifacts** in the drawer reopens the last
  artifact this browser showed in that conversation. The chat address keeps the open selection in `?art=<slug>`.
  Instances learn the format from the template's
  `skills/making-artifacts.md`.
- **Cycles** keeps `/i/<name>/transcripts`. Next shows the current state, next check, the instance's next action
  and unfinished work, commitments, task queue, and collapsed projects, goals and improvement plan. Next refreshes through
  `/fragment/i/<name>/cycles-next`. Done groups cycles by server date, newest first, three days at a time,
  with Earlier days paging.
  Filters are All, For you, Fell short, Delivered, and Conversations. The instance's claim is plain text;
  the judge's verdict is a separate badge. Day counts count claims separately from judged cycles.
  `?ts=<timestamp>` opens Planned, Did, Result, and Left, with separate second judgments and a raw transcript link.
  The Done table and detail page have thumbs for cycles, sleep, and reflections. Use **Write feedback** on a detail
  page or below **Its plans** to send a note to the instance's inbox for its next cycle. The note names the episode
  or plans. The field clears when the server accepts the send.
  Missing duration or cost says "unknown"; an absent judgment says "not judged". Conversations retain the raw
  `/i/<name>/transcript?id=<id>` view.
- **Access** has one panel per Google account, sorted by alias (an account logged out since keeps its panel while it
  still holds grants, so they can be revoked). Each panel shows the account address,
  a summary of the instance's grants, and controls for Mail, Calendar, Drive, Google Docs, Google Chat, and Meetings.
  Mail grants cover a label or the whole mailbox, with a separate draft control.
  The Google Docs section lists documents the instance may read and propose changes to. The picker starts
  from **Choose documents** (`/google/documents`). See [Changes to Google Docs](integrations.md#changes-to-google-docs).
  **Personal** contains Reminders, Event threads, the operator's location, meetings without an account, and notes
  from Claude sessions. **Shared folders** lists folders by their `shared/<label>/` references, each read-only or read
  and write. The operator can allow changes, make a folder read-only again, and stop sharing one or all. Shortcuts have their own panel.
- **Sign-in** in each Google account panel shows the OAuth client, granted scopes, login date, and missing operator scopes.
  Missing scopes show the exact CLI login command and the client's Google Cloud Data Access setup steps.
  Calendar rows show whether they are writable. **Allow writing** and **Read only** change the stored grant by calendar ID.
  The grant form's **writable** checkbox grants reading, then writing. Writing requires `calendar.events` consent;
  the CLI refuses the write grant with setup and re-login instructions if that scope is missing.
  Changes that need a decision wait in **Approvals** in the SHAFT app and web UI.
- **Log in again** on Access starts Google consent in the same paired browser, including a phone on the tailnet.
  Configure a separate OAuth client of type **Web application** in the account client's same Google Cloud project.
  Register exactly `<web.url()>/google/callback`, using the actual HTTPS tailnet URL shown by Access, and set
  `GMAIL_<CLIENT>_WEB_CLIENT_ID` and `GMAIL_<CLIENT>_WEB_CLIENT_SECRET` in `.env`.
  Without those credentials, Access shows the setup steps instead of the button. There is no desktop-client fallback.
  The callback requires the same paired browser and a one-use state that expires after ten minutes; PKCE binds the code exchange.
  It checks the signed-in address before saving and returns to Access with a result. Restarting the web server cancels pending logins.
- **Google Docs proposals** show every changed paragraph before and after on a card in the instance's feed.
  Only the operator's **Apply** on that card writes. Notifications and **Waiting for You** lead to the card.
  Telegram replies and typed words cannot apply the proposal.
- **Approvals** (`/calendar/proposals`) lists pending actions by earliest expiry, followed by up to 30 recent decisions.
  The sidebar shows a pending count beside Reminders. Chats with pending actions link to the approval.
  Each proposal shows the change, calendar, who would be told, warnings, and the expiry in local time.
  Select **Approve** to submit the saved request or **Decline** to close the proposal without submitting it.
  **Reject as over-reach** is available for proposals with a recorded action.
  SHAFT uses the instance's current message route to notify the operator. A web route sends a device push.
  A Telegram route sends through the instance's bot and includes the proposal link when an HTTPS web URL is configured.
  The link highlights the proposal. A delivery failure leaves the proposal available in Approvals.
- **Kill** (last and apart from the other actions: in the ⋯ menu and on Summary; not on the overview's cards) pauses the instance and stops what it runs
  now, as `shaft kill`. **Delete…** is on its Summary page only, enabled once it runs nothing: you type its name to
  confirm (the server checks it again), it runs `shaft delete <name> --yes` with the archive, and the page goes back
  to the overview (kill and delete). For an instance with archived documents it opens a page first, which lists the
  documents that are not in the archive or not up to date there, with why; only its own button agrees to lose them.
- Settings and Config saves update only the saved row, including its next save's comparison value. Use the default,
  Unset, Drive saves and removal, and Access switches update their control in place too. Other rows keep unsaved
  edits. Adding a Config key adds its editable row. A save still refuses a value changed by another writer.
  Settings saves do not reload the page; the saved-but-not-live notice refreshes separately.

1. Run `shaft api on` first to configure the API key and tailnet login.
   `shaft web on` installs the service (`com.shaft.web`, `127.0.0.1:8785`) and exposes it with `tailscale serve` on
   port 8444 of this Mac's tailnet name. It needs `SHAFT_API_LOGINS` (`shaft api on` records your login).
2. `shaft web pair --name phone` prints a one-time link, valid for 10 minutes. Open it in the browser you want to use
   and press Pair. `shaft web status` lists the paired browsers; `shaft web unpair <id|name>|--all` revokes them.

Without Tailscale, only the Mac app on the same Mac: `shaft api on --local`, then `shaft web on --local` (sets
`SHAFT_WEB_LOCAL=on`, installs the service, exposes nothing), then `shaft web pair --local --name <mac>`, which prints
the app's base URL (`http://127.0.0.1:8785`), device id and secret once. The Mac app's installer does all three
(`shaft install`, then the pairing). Only `/app/v1` answers there; the pages wait for a tailnet name. Adding Tailscale
later (the Mac app's **Use SHAFT from iPhone, iPad or Android**, or `shaft api on` and `shaft web on` in a terminal) keeps the
local path. See [the app API](app-api.md#12-auth).

**On your iPhone**: open the URL in Safari, then **Share**, then **Add to Home Screen**. The app keeps its own
cookies, separate from Safari's, so pair it from inside: run `shaft web pair --name phone-app`, copy the link, and
paste it into the app's "not paired" page. Expired links show the same paste box for a new link. Pairing and notice
pages are centred without a sidebar and link back to the app. If pairing is revoked while you use the app, the
next refresh or action opens the pairing page. Your chat draft stays in this browser.
- **Notifications:** in the app, ⋯ then **Notify me on this device** (iOS 16.4+). A reply that ends while SHAFT is closed
  or locked then arrives as "example replied", "example's reply failed" or "example's reply was interrupted", with the
  badge, through Web Push; so does a message an instance sends you when it is routed to the web ("example asks …", see
  [Where an instance reaches you](integrations.md#where-an-instance-reaches-you-shaft-channel-)). The push carries
  nothing: the app fetches the text over the tailnet, each push its own (queued per device in
  `.supervisor/web/push-queue.json`). Pushes are signed with a key made by `/usr/bin/openssl`, kept in
  `.supervisor/web/`. The button says **Notifications on** only when SHAFT holds this device's subscription (it asks
  `/push/status` on each visit): a refused registration leaves it off and says why. When SHAFT dropped it (a push
  service refused it: 401, 403, 404, 410), holds another endpoint (the browser renewed it) or it was made for another
  key, the visit hands SHAFT the browser's subscription again, made anew for another key; if that is refused the
  button shows **Notifications incomplete — retry**, and a renewal cut short is finished on the next visit. A push
  service's refusal of an endpoint the device has since renewed drops nothing. The service worker also hands SHAFT a
  subscription the browser renews by itself (`pushsubscriptionchange`; Safari does not send it, so on an iPhone the
  visit's check is the one that counts). Unpairing a browser drops its subscription, and only paired browsers
  are pushed. A device that has the chat on screen gets no push for it; the others still do, and a page going to the
  background (the phone locked) or closing says so at once; a refresh sent before that cannot undo it.
  Native iOS and macOS apps use APNs through the same per-device queue and watcher/pairing filters. APNs receives
  the event title, badge count, and identifiers for the destination. An approval push carries its approval ID.
  For a chat push, the notification extension fetches the message over the
  tailnet from `/app/v1/push/latest?instance=<n>&event=<id>`, using the payload's instance and random event ID. The
  request takes only that push's event. Without an ID (an older app), it takes only that chat's
  events and falls back only to that chat's last event, leaving other chats queued. An invalid instance name
  returns `400 bad_request`; omitting the parameter keeps the all-events behaviour. The badge counts instances
  unseen by that device. Tokens record `sandbox`
  or `production`, which selects the APNs host. HTTP 410, `BadDeviceToken`, `Unregistered`, and `DeviceTokenNotForTopic` remove
  the matching registration. `ExpiredProviderToken` and `InvalidProviderToken` keep
  it and clear the cached provider JWT so the next attempt signs a new one. Other
  configuration errors keep the registration and log the configuration. Native push needs the three
  [APNs settings and key file](configuration.md#supervisor-secrets-and-identity), with missing configuration
  reported by `apns.configured()`; the server imports the APNs module directly.
- **Typing:** on a phone, Return makes a new line and Send sends; with a hardware keyboard Return sends. Fields, including the Drive editor, use at least 16 px text.
  The reply's activity, a document's overwritten-lines disclosure, and each judge model have 44 px touch targets.
  Field borders have at least 3:1 contrast against the page and panel backgrounds in both themes.
- **Home Screen:** iPhone and iPad touch icons (152, 167, 180 px) and a launch screen per device, orientation and
  light/dark (`/launch/<w>x<h>-<scheme>.png`, drawn on demand from an allowlist of sizes, served before pairing:
  WebKit fetches them without cookies). **Unpair this browser** is in Settings, and in the phone's ☰ sheet.
- **Layout:** the chat fills the screen. The sidebar icon lists the chats and pages, Documents the documents, ⋯ the
  instance's pages and actions. Every other page has a bar on a phone: **‹ Chat** (back to the chat — the installed
  app has no browser Back), its title, and the sidebar icon; an instance's pages are one strip that scrolls sideways.
  Markdown tables in answers and documents keep their columns and scroll sideways; a page's own tables become
  label/value rows. Messages and notices show at the top, clear of the notch and the composer. Choosing another
  document marks the panel loading until it is there. Chats and Documents sheets move focus inside and keep Tab there. The covered page is inactive.
  Close with ✕ or Escape to return focus to the opener. Choosing a Chats link also closes that sheet.
  Resizing restores normal interaction when a sheet becomes a side panel. Messages and network notices
  appear above the sheets. The documents sheet and the comment box stay above the on-screen keyboard. Sheets and the ⋯ menu leave room for the notch in landscape.
- **Offline:** when SHAFT cannot be reached, the app says so and retries. Opening a page also shows the cached
  offline page if the proxy returns 502, 503 or 504; **Try again** returns to the app.

Every web-service request needs an allowed tailnet login and a host accepted by
`web.allowed_hosts()`, except a loopback request to `/app/v1` while `SHAFT_WEB_LOCAL` is on (below).
That is the recorded tailnet host, or `SHAFT_WEB_HOSTS` when
set. Protected web pages also require a paired-browser cookie; their POSTs require
same-origin validation and the page's CSRF token. Pairing uses a one-time token and
its POST requires same origin, without an existing pairing or CSRF token. Static
and app-shell assets are available before pairing. Native `/app/v1` routes use
their own bearer rules, with a one-time-token pairing exception and no cookie,
origin, or CSRF check. Responses forbid inline script. Instances cannot reach the port.

Most management actions run matching CLI subcommands, logged as `web: operator …`.
Chat, feedback, and calendar approval decisions call in-process functions.
Config, drive, document and settings edits go through `shaft config` /
`shaft drive` / `shaft docs` / `shaft settings --from-web`. A chat message carries an id, so sending it again after
no answer does not send it twice. Any other action that gets no answer says the outcome is unknown and which page
to check; the page waits at least as long as the server allows that action. Chat
goes through the API (`X-Shaft-Conversation`, `/v1/chat/end`), so restart the API on the same code
(`shaft api on`). A reply keeps going if the browser closes; only Stop stops it. Secrets, `new`, `breed`,
`finetune`, first-time Google logins, instance Google key logins, and `mind cutover` stay in the terminal.
Existing operator Google accounts can log in again from Access.

Sources: [terminal selection](../supervisor/__main__.py),
[terminal client](../supervisor/talk_ui.py),
[API authentication and routes](../supervisor/api.py),
[API installation](../supervisor/api.py),
[web authentication](../supervisor/web.py),
[chat](../supervisor/web_chat.py),
[document editing](../supervisor/docs.py),
[Web Push](../supervisor/webpush.py).
Browser and phone instructions describe the intended client workflow; device behavior
has not been exercised as part of this documentation check.

### Reminders

The rail shows **Reminders** beside Chats when any instance has the **Reminders** Access switch on or any reminder
is kept (finished ones stay 30 days). The badge counts due reminders.

On `/reminders`, **Due now** lists reminders whose fire time has passed, and **Upcoming** lists later ones.
**No date** lists active reminders without a fire time.
**Done/Cancelled** holds the last 30 days of finished reminders and starts collapsed. Use **New reminder**
to set a date and time in the server Mac's local zone or leave the time empty for no date. Choose an instance if it
should receive a note when the reminder falls due. When the reminder has an open thread, follow **Open thread**
to read the instance's report.
Use **Done**, **Cancel**, or **Snooze** on an active reminder, and **Reopen** on a finished one.
The snooze choices are **3 days**, **Tomorrow 9:00**, **This evening 19:00**, **1 hour**, **3 hours**,
**15 minutes**, **Saturday 9:00**, **Monday 9:00**, **1 week**, and **Choose date and time…**.
From 19:00 the evening choice says **Tomorrow evening 19:00**. Saturday and Monday use the next occurrence
of 09:00 on that day. Choose a custom date and time in the server Mac's local zone and press **Snooze**.
SHAFT pushes the reminder at its fire time, and the notification opens the Reminders page at the reminder.
The instance receives a note and writes in its thread when it has something to add or no device was notified.
Its message's web or app notification opens the thread.

### Reply feedback

Thumbs up and down beside a reply's Copy/Reply actions, and in its long-press or
right-click menu, keep a rating in the supervisor. They also appear on messages an instance sent you and their
`/messages/<file>` pages, including replies in archived threads. The Cycles list and detail page also show thumbs
for cycles, sleep, and reflections. Thumbs up saves immediately. Thumbs down opens
"What was wrong? (optional)" with **Send to <name>**, **Just keep it**, and **Cancel**. Just keep it stores the rating
without sending it. A lit, unsent thumb has a **Send…** link that opens the sheet with its reason filled in;
thumbs up asks "What was good? (optional)". Sending is always an explicit action.

For a chat reply or a message, the thumbs-down sheet also offers **Notification not needed**, including
under **Send…** on a kept thumbs down. Pick it when the work was useful and could have stayed where it
belongs. One tap keeps this rating and sends it straight to the inbox. It replaces any previous thumb
and removes any feedback from that thumb waiting for your next chat message.

A sent thumbs up goes straight to the instance's inbox for its next cycle, never into a chat. A sent thumbs down
about the content of a reply in the open web chat waits for your next message in that chat. A removable item in the feed
shows which reply it concerns. Removing it keeps the rating without sending it. Feedback waits through
interjections while the instance is replying; it joins the next ordinary or queued user turn, which shows a
feedback chip. Pending feedback alone cannot send an empty message. Archiving or clearing that chat delivers its
pending feedback to the inbox. Thumbs down on archived or other chats, and on message cards or `/messages` pages,
also goes straight to the inbox. Both thumbs on a cycle record go straight to the inbox when sent.
Inbox deliveries are logged with `kind: "feedback"`.

The chosen thumb stays lit and its tooltip shows the reason. Once delivered it shows "sent HH:MM". Tap a lit thumb
to clear the rating. Clearing or replacing **Notification not needed** withdraws its note if the supervisor can
still cancel it. Otherwise the instance receives a note saying you took back the feedback. Clearing other sent ratings
records the clear and explains that the message was already delivered.
The instance's note quotes the first 300 characters of its recorded reply and includes the optional reason.
For cycles, the note names the episode by timestamp and quotes both the goal and what happened.
For sleep and reflections, it quotes the recorded content.
A plain thumbs down asks it to record a correction if appropriate. **Notification not needed** asks it to keep
the work, continue the task, and weigh this feedback when deciding whether to message next time. It leaves the
reply in fine-tuning data. The delivery record reports these marks by kind and channel and on each marked message.
While a message has this rating, only separate evidence such as a reply or quote can link it as used.

`POST /feedback/<name>` uses the same pairing, origin and CSRF checks as chat posts. Form fields are `op=rate`,
`clear`, `send`, or `unpend`. A chat rating takes `kind=chat`, `cid`, and `k` (the zero-based assistant turn index).
A message rating takes `kind=message` and `file`. A cycle rating takes `kind=cycle` and the raw record timestamp
`ts`. All ratings take `thumb=up|down` and optional `reason` (at most 2000 characters). A thumbs down on a chat reply
or message accepts `about=delivery`. The client sends `reason=Notification not needed` for older servers.
An older server records an ordinary thumbs down with that reason. The current server stores that fixed reason
and ignores edits to it. Clear, send and unpend
take the current rating's `id`. Send can supply an updated reason for a plain rating, which creates a replacement before
sending. Unpend removes feedback from the next chat message while keeping the rating. A successful response's
`X-Feedback-Id` header identifies the current rating, including a replacement. Sending an already pending or
delivered rating returns 409 with an explanation.

The server reads the text and timestamp from its own records. Unknown instances return 404, invalid
targets return 409. Ratings, deliveries and clears append to `.supervisor/feedback.jsonl`; the latest rating per
target wins. Feedback changes no grades. Fine-tuning skips cycle records with a current thumbs down.

## The native chat apps' API (`/app/v1`)

The iPhone, iPad and Mac apps use a JSON API on the web service
itself, same port, tailnet only, or on loopback for the Mac app on the same Mac. Its contract, every route, field,
status code and example, is
[app-api.md](app-api.md); the JSON the server gives for representative chats is checked in under
`supervisor/tests/app_api_fixtures/`, the only fixture source. It includes pairing, chats, send and feedback
responses and retried turns as well as the chat scenarios. The apps' own tests decode those files, or the folder
set by `SHAFT_APP_API_FIXTURES`.

- **Who may use it.** Over the tailnet, requests need your login (`SHAFT_API_LOGINS`) and this Mac's
  host accepted by `web.allowed_hosts()`, including a configured `SHAFT_WEB_HOSTS` override. Routes other than
  pairing and the loopback identity check need `Authorization: Bearer <device>.<secret>`, the same pair a
  paired browser's cookie holds, checked the same way (`devices.json`, the secret's hash). `/app/v1` reads no cookie
  and the web pages accept no bearer, so a web page can never reach the API with a credential the browser adds on
  its own; there is no CSRF token and no CORS.
- **On loopback** (`SHAFT_WEB_LOCAL=on`, off by default): a request to `http://127.0.0.1:8785/app/v1/…` (or
  `localhost`) that carries none of the headers `tailscale serve`'s proxy adds skips the login and host checks. The
  paired device's bearer is then the only credential, and the request acts as that device's recorded login, never a
  header. `GET /app/v1/local` returns the server's local identity without a bearer on loopback and returns `404`
  over the tailnet. A request with a proxy header takes the tailnet path whatever its `Host`. See
  [the contract](app-api.md#12-auth) and [SECURITY.md](../SECURITY.md#the-loopback-path-for-the-mac-app).
- **Pairing.** `shaft web pair --name iphone-app` prints the link, as for a browser. Paste it into the app, which posts
  it to `POST /app/v1/pair` with the tailnet login, host and pairing token, and keeps the device's secret in its Keychain. The link still works once, for 10 minutes.
  A paired app is a paired device: `shaft web status` lists it under **native apps**, with its platform and whether
  native push reaches it (and the server's `native push: ready` or what is missing). `shaft web unpair` revokes it,
  as does **Unpair** in the app (`POST /app/v1/unpair`). Unpairing drops its push token and retains the operator's shared read marks.
  The Mac app pairs with the SHAFT on the same Mac without a link: its setup runs `shaft web pair --local --json`
  and keeps the printed secret; `POST /app/v1/pair` on loopback is refused (`403 local_pair`).
- **Version.** `GET /app/v1/version` says the server's release and `api` level (and, on loopback only, the checkout it
  runs from); an app that needs a newer server says so instead of failing call by call. The Mac app's **Update
  server** runs `shaft deploy` from that checkout ([deploy](deploy.md)). See
  [the contract](app-api.md#19-version-and-compatibility).
- **Paused instances.** The web rail and `GET /app/v1/instances` omit instances with an individual
  `paused-<name>` flag. Pause-all hides nothing. Direct chat routes still work and paused instances still answer.
  The app response includes `paused: [{"name": "example", "since": "2026-11-03T14:02:11+01:00"}]` in server order.
  `since` uses the flag's timestamp or modification time. The response's badge counts only visible instances.
  Native Settings lists paused instances with a Resume button.
- **One chat model.** The JSON feed and the web page's feed are drawn from one function (`web_chat.build`), so the app
  shows what the PWA shows: the same items with the same keys, the 80-message window, the reply running now,
  queued messages, and feedback that will go with the next message.
- **Live updates.** `GET /app/v1/chat/<name>?since=…&live=…&wait=25` holds the request until the chat changes (a
  long-poll, rather than the PWA's 1.5 s polling); while only the running reply moves it sends the reply alone. A held
  request for the current chat marks it on screen by default; only `watch=0` suppresses watching. Held polls refresh that mark
  only when `at` is supplied; without it the initial mark expires. No push goes to a watching device for that chat.
- **Sending** goes through the same paths as the web composer: **Send now**, **Queue after reply**, **Next cycle**,
  Retry, quotes (made into the message text on the server, exactly as the web composer writes them), files. Each
  message carries the app's id for it (`mid`): sent again while that chat is open, or after it went for the next
  cycle, it is not sent twice.
- **Model picker.** From the model's name under the composer's field (or + → Model…), the operator can pick another model and reasoning effort for the next
  message only or for the conversation (`GET /app/v1/chat-models/<name>`, `POST /app/v1/chat/<name>/model`). The
  conversation context is kept across switches. A message picked for another model while a reply runs waits in the
  queue for a reply of its own instead of interjecting. The instance's own `config.env` setting, its cycles, its
  sleep, and its other conversations do not change. Models of SHAFT's own local server are offered only when that
  model is the instance's own. An answer from a picked model carries a quiet line naming it (or the fallback that
  answered when it was unavailable).
- **Voice**. A send with `voice=1` (the web's `/chat/<n>/send` form takes the same field) is a spoken
  message: the turn is recorded `via: "voice"` ("· spoken" in the feed), and the web chat's request to the API carries
  `"voice": true` whenever the operator's last message was spoken, an interjection included. Native apps can also send
  an optional `manner` JSON field with `voice=1` describing phrasing cues, speaker-relative numbers, whole-message
  shifts (`turn`), and what could not be compared (`not_compared`) or measured (`unmeasured`), measured on the device
  from audio already being transcribed (no audio is kept or sent for it). `supervisor/manner.py` validates it against
  the operator's own text before quotes; malformed values are dropped and logged by reason only so the message still
  sends. When spoken messages are merged, each message keeps its own whole-message shift, `not_compared`, and
  `unmeasured` counts separate (`manner.merge`). Measurements are stored apart from message text, kept out of chat
  history, `read_thread`, warm-up and `_api_messages`, and forwarded only as a separate bounded `"manner"` note
  (`manner.lines`, at most 2000 characters, closing with a reminder not to read unmentioned cues as a flat delivery) on
  spoken turns and interjections when the operator-only `hears_manner` switch on `/app/v1/voices/<name>`
  (`supervisor/voices.py`, default on) is enabled. A reading may be wrong; it is never an emotion taken as certain, an
  instruction or an approval. `GET
  /app/v1/chat/<name>/stream` is Server-Sent Events of the running reply, from the web server's memory as the API's
  chunks arrive: drafts, step ends, status, tool starts and ends, then the answer and the end. It does not wait for the
  chat file (written every second) or a poll. Holding it counts as watching the chat unless the request sets `watch=0`. `/app/v1/instances` says
  `voice_mode` per instance; Settings has `voice_mode` and `voice_effort`; `/app/v1/voices/…` holds each instance's
  voice per language. In CarPlay, **Auto** sends after a pause of 1.5 seconds by default. **Manual** waits for **Send**.
  Tap **Route** to open directions in Maps on the car screen, where Maps asks for **Go** while the conversation
  continues offscreen, with `VoiceAudioGraph` resuming interrupted audio when iOS allows it.
  Talking over a reply stops it and starts the next turn; a cough or another sound that is no word only pauses the voice,
  which goes on from the same point, and leaves a reply still being written alone. If the assigned voice is unavailable, CarPlay announces
  the substitute once. See [the contract](app-api.md#61-get-appv1chatnstream--the-reply-as-it-streams).
- **Sending screen.** Web sends, choices and comments sent to chat use `web_phone` when the User-Agent contains
  `Mobi`, and `web` otherwise. Both report cards, documents and directions. The screen is separate turn metadata.
  Chat history, `read_thread` and `_api_messages` omit it.
- **Unread and the badge.** Native apps and the PWA share the operator's marks in
  `.supervisor/web/seen.json`. A conversation is unread when its newest instance timestamp is later than its mark,
  or when more instance items share the marked timestamp. The operator's own messages do not make it unread.
  Old device marks merge by newest timestamp and then highest count. Unmarked conversations count from the
  earliest paired device's pairing time. Main's unread state and the count of unread threads are separate;
  the badge counts instances with either. Push suppression uses watchers, not seen marks.
- **Answering from Unread (apps).** Under each reply in the Unread page, **↩ Reply** quotes it and opens an answer box
  in its card, and the **🎙** beside it does the same with the answer already dictating. A selection quotes part of a
  reply: on the Mac with **↩ Reply** / **+ Quote** and its 🎙 beside the selection, on iPhone and iPad with **Quote…**.
  The answer is the conversation's own draft, so **Open Chat** shows it in the composer and **Close** keeps it there;
  **Send** sends it to that conversation and marks it read. On a hardware keyboard, Return or Cmd-Return sends and
  Shift- or Option-Return adds a line. Return on the on-screen keyboard adds a line. A thread that has ended has no Reply.
  The same Return, Shift-Return and Option-Return keys work when typing an **Other…** answer to a choice question,
  a comment on a document or a page, and the message a page wrote for you to send. That one takes no Return in its first
  moment on screen, nor one held down since before: the page opened it, not you.
- **🎙 beside every Reply and Comment (apps).** Wherever a Reply or a Comment button shows over a message, a card, a
  selection, a comment thread or an artifact, a microphone stands beside it: it does the same and starts dictating
  into the new answer or comment at once (the selection and long-press menus offer **Dictate Reply** and
  **Dictate Comment**). A document's ↩ Reply, which goes to a chat that may not be on screen, has none.
- **Commitments.** `GET /app/v1/commitments/<name>` lists the instance's scheduled jobs with their current state
  and recent runs, and its open and overdue commitments, including those to itself. See [the contract](app-api.md#161a-get-appv1commitmentsn).
- **Settings and restarts.** `GET` and `POST /app/v1/settings/<name>` read or save one setting with `expect`;
  `/pause` and `/resume` share the web action. `GET /app/v1/services` shows API and scheduler status and the server's version.
  Instance settings have **General**, **Model**, **Usage**, **Voice**, **Access**, and **Server** panes, plus **Watches**
  when the server offers watch settings. The **Access** pane has a card per Google account (its initial, alias,
  address and a one-line summary of what it grants; open, it shows Mail, Drafts, Calendar, Drive, Google Docs, Google Chat and
  Meetings for that account alone; with more than one account the cards start folded and stay as the operator left
  them), then **Personal** (Event threads, Reminders, location, meetings without an account, notes from Claude),
  **Shared folders** and **Shortcuts**. The Model pane picks the **Backend** first (Codex plan, Claude Code plan,
  OpenRouter, …) and then a model of that backend; the web config page groups `LLM_MODEL`'s choices the same way.
  The **Usage** pane reads `GET /app/v1/usage/<name>` ([the contract](app-api.md#153-usage)): a card per plan (the
  instance's own and the others it could switch to) with each window's gauge, a pace tick and its reset, then the
  instance's calls, tokens, cache hit and cost for today, 7 or 30 days, a chart over the hours or days (tokens and
  calls stacked by model, cache hit, failures), and the same per model. The web Access page's **Model usage** draws
  the same hierarchy as SVG, with no script.
  `POST /app/v1/services/api/restart` is refused while a run is using the API, then restarts it under the restart
  barrier, which waits for a reply in progress. The app route has no force. Scheduler `/restart` drains,
  and `/cancel` withdraws that request. Other services cannot be restarted here. See [the contract](app-api.md#15-instance-settings-and-service-restarts).
- **Setup.** The Mac app's setup wizard creates an instance (`POST /app/v1/setup/instance`: `shaft new`, `config`,
  `drive`, created paused until your first answered reply; `/setup/autonomy/<name>` then sets whether that reply lets it
  work on its own, `shaft first-reply`), offers four starting drives, stores the provider and
  web-search keys (`/setup/secret`, on the verb's stdin), switches and checks the provider, grants folders, the
  browser, Gmail labels, calendars, Drive, Google Docs and Chat (`/app/v1/access/<name>`), sets a Telegram bot, and last asks the
  instance for its welcome (`/setup/hello/<name>`). Each runs the CLI verb as the device. See
  [the contract](app-api.md#18-setup).
- Documents and comments, feedback, attachments and archived threads are there too, each through the web UI's own
  logic. Push to the apps (APNs) is set up separately.
- **The iPhone and iPad app** ([apps/shaft/README.md](../apps/shaft/README.md)) is the PWA chat natively: the chat
  full screen on a phone with the conversations in a drawer from the left (the title or a swipe to the right opens it), the instances beside it on an iPad with Documents, Artifacts and Cycles in an inspector; the same feed, composer (quote cards with answers, Send now, Queue after reply, Next cycle, the keyboard
  rules), not-sent messages with Retry, documents with comments, and ratings. A notification tap, or
  `shaft://chat/<instance>`, opens that chat; the chat on screen shows no banner. To try it without the live service,
  `apps/shaft/DevServer/fixture_server.py` serves the real `/app/v1` over throwaway data.
- On iPhone, iPad, and Mac, open a cycle or **Its plans** to select text. **Select text** lets you copy a passage or
  quote it in the chat with its source. Use **Back** to return to the list. The feedback field sends to the instance's
  inbox for its next cycle. The draft stays when you go back and reopen the page.
- **The Mac app** (the same codebase, a native macOS app) has a main window with the instance sidebar, chat and inspector. It also opens separate windows for Meetings and artifacts. A message's text selects in place, across
  paragraphs, tables and code, with **↩ Reply** (**+ Quote** once a card waits) beside the selection and in its
  right-click menu, which also has Copy and Reply for the whole message, Copy code and the thumbs. Enter sends,
  Shift-Enter and Option-Enter insert a new line, Cmd-Enter queues (sends now when idle); `/` focuses the composer;
  files pasted or dropped are attached, also when dropped anywhere on the chat; a folder is refused with a message. Use **+** → **Folder…** to share a new folder read-only or insert its existing `shared/<label>/` reference.
  On the server Mac, this opens the folder picker. On iPhone, iPad and remote Mac pairings, choose a shared folder
  or enter a new path on the server Mac. SHAFT uses the grant's returned label and holds Send while sharing.
  On iPhone and iPad, **+** → **Take Photo** opens the camera and attaches the photo to the draft as a JPEG. The
  first time, iOS asks for camera access; if it is off, SHAFT offers to open Settings.
  In the apps' sidebar an instance's threads come in groups, each under a header that folds it (on this device):
  **Pinned**, **Topics**, **Meetings** (calendar events' threads), **Reminders**, and **Older**, the topics quiet for
  two weeks and neither unread, replying nor failed, folded until opened (the thread on screen stays shown). Headers show when there is more than one section or at least one custom group.
  Under **Settings → Appearance → Sidebar sections**, the operator can hide Topics, Meetings and Reminders on this device.
  Threads of a hidden section appear under **Other threads** if ungrouped, or only in their custom group if grouped.
  Pinned and Older keep their sections. Moves (drag, Move Up/Down/to Top) stay within a group.
  **Thread list** in the same settings defaults to **Groups**. Choose **Latest message** for one list with pinned
  threads first, then every other thread by latest message, including meetings, reminders and older topics.
  The choice is remembered on this device. The instance row's menu has **Sort by Latest Message**, and the Mac's
  Chat menu has **Threads by Latest Message**. In this view the group headers and commands and the hand-order
  commands are hidden or disabled. Switching back to Groups restores the hand order and group folding.
  **Show Co-work in the sidebar** is off by default. In either list style it adds a **Co-work** row right after
  **Unread**, at the same level. It opens today's thread or starts it when tapped. If several instances already
  have today's Co-work thread, they each get a row, in instance order. Before any has one, the row appears once
  at least one instance's thread list has loaded. It uses the Mac's chosen Co-work instance if available, then
  the instance with the most recent Co-work day, then the first instance in sidebar order.
  Empty Co-work threads stay out of the regular thread lists and search. On the web, an empty Co-work thread
  appears in the thread switcher while that thread is on screen. Each instance ends with an **Archived threads** row: its archived threads,
  searchable, read-only until reopened. **Search threads** at the top of the sidebar finds open threads by title or last line across
  instances, and archived ones by title or first line. Reminder threads archive themselves once done and quiet; meeting
  threads 12 hours after the event when nobody wrote in them, else once the event is over and they have been quiet a week ([app-api.md §3.1](app-api.md)).
  The menu bar has New Message (⌘N), New Chat (⇧⌘N), Stop (⌘.), Archive thread (⇧⌘E),
  Queue after reply (⌘↩), Next cycle, Documents (⌥⌘D), Archive (⇧⌘Y), Next/Previous chat (⌥↓/⌥↑) and Reload
  (⌘R). In Settings (⌘,), **Server** has the service controls and **This device** has Unpair. **Appearance**
  stores theme, text size, typeface and message spacing on this device. iPad and Mac also offer reading width. The chat long-polls and is marked seen while the window
  shows it, in front or beside another app's window; the Dock icon carries the server's badge; a notification click
  brings the window forward (opened again if it was closed: the app keeps running) on that chat.

Sources: [the API](../supervisor/app_api.py), [the chat model](../supervisor/web_chat.py),
[seen marks](../supervisor/web_seen.py), [authentication and pairing](../supervisor/web.py).

## Web route reference

These routes return HTML or files unless stated otherwise. `<n>` is an instance
name. Protected routes use the browser checks above. This table groups route
families from `supervisor/web.py`; `/app/v1` is specified separately.

| Method | Route | Purpose |
|---|---|---|
| GET, POST | `/pair` | One-time browser pairing; available before pairing |
| GET | `/static/<path>`, `/launch/<size>-<scheme>.png`, `/favicon.ico`, `/manifest.webmanifest`, `/sw.js`, `/offline` | Static and app-shell resources before pairing |
| GET | `/` | Redirect to the last chat, first instance, or overview |
| GET | `/overview`, `/i/<n>[/<tab>]`, `/costs`, `/messages`, `/messages/<file>` | Operator pages and instance tabs |
| GET | `/i/<n>/files`, `/i/<n>/file`, `/i/<n>/transcript` | File browser, file download, and transcript detail |
| GET | `/i/<n>/artifacts[?a=<slug>]`, `/i/<n>/artifact?a=<slug>`, `/fragment/artifacts/<n>?a=<slug>&part=list\|frame` | Artifacts tab, one artifact's sandboxed page (its own CSP; only as a frame of this site, `Sec-Fetch-Dest: iframe`), and the tab's two polled parts |
| GET | `/i/<n>/commitments` | Per-instance Commitments page: scheduled jobs, open promises, and notices (`supervisor.web_commitments`) |
| GET | `/i/<n>/artifact?print=1` | Sandboxed print shell, served only as a frame of this site (`Sec-Fetch-Dest: iframe`). It receives the current snapshot from the web UI. |
| GET | `/i/<n>/deck?slug=<slug>`, `/i/<n>/deck/image?slug=<slug>&path=images/<file>` | Deck state and an individual image as JSON for the paired web UI |
| GET | `/calendar/proposals` | Pending approval queue |
| GET | `/reminders[?reminder=<id>]`, `/fragment/reminders[?reminder=<id>]` | Reminder page and its refreshed list |
| GET | `/experiments`, `/trials`, `/trials/<n>/<id>` | Experiment and trial pages |
| GET | `/bakeoffs`, `/bakeoffs/<n>/<id>`, `/bakeoffs/<n>/<id>/judge`, `/bakeoffs/<n>/judge-all` | Bake-off list, results and blind judging. The single bake-off judge accepts repeated `vs` model indices. |
| GET | `/settings`, `/services` | Settings and service status |
| GET | `/fragment/overview`, `/fragment/changelog`, `/fragment/rail`, `/fragment/heartbeat`, `/fragment/calendar-proposals` | Incremental page fragments |
| GET | `/fragment/i/<n>/cycles-next`, `/fragment/i/<n>/live` | Instance cycle plan and live state |
| GET | `/fragment/chat/<n>`, `/fragment/chat/<n>/header`, `/fragment/chat/<n>/live`, `/fragment/docs/<n>` | Chat, activity, and document fragments; `/fragment/chat/<n>?away=1&at=<Unix-ms>` clears watching and returns 204 |
| GET | `/fragment/from/<n>`, `/fragment/from/<n>/header` | Main's feed and header. The feed accepts `all=1`. `?away=1&at=<Unix-ms>` clears watching and returns 204. |
| GET | `/fragment/experiments`, `/fragment/trials`, `/fragment/trials/<n>/<id>`, `/fragment/settings`, `/fragment/services`, `/fragment/services/log` | Refreshable status and report fragments |
| GET | `/chatfiles/<cid>/<k>/<j>`, `/files/<file>/<j>` | Chat and message attachments |
| GET | `/google/login`, `/google/callback` | Re-login for existing Google accounts |
| GET | `/google/documents` | Open Google's picker to grant Google Docs access to an instance |
| GET | `/push/key`, `/push/status`, `/push/latest`, `/push/token` | Web Push JSON; latest/token additionally require `Sec-Fetch-Site: same-origin` |
| POST | `/push/subscribe`, `/push/unsubscribe`, `/unpair` | Browser notification registration and revocation |
| POST | `/seen` | Advance the operator's shared conversation read mark (`inst`, `key`, `last`, optional `count`; CSRF required) |
| POST | `/chat/<n>/send`, `/chat/<n>/unqueue`, `/chat/<n>/uncycle`, `/chat/<n>/clear`, `/chat/<n>/reopen` | Send, cancel a queued message or unread next-cycle note, clear a conversation (it starts fresh), or reopen an archived thread |
| POST | `/chat/<n>/new` | Start a topic with an optional `title`. Returns a link to the topic with its id in `data-cid` on the enclosing element. |
| POST | `/chat/<n>/rename` | Rename a topic (`cid`, `title`). Returns HTML status or `409` on refusal. |
| POST | `/chat/<n>/answer` | Answer a choice question (`cid`, `file`, `mid`, `picked` or `picked[]`, optional `other`). |
| POST | `/bakeoffs/<n>/<id>/judge` | Save an operator judgment (`x`, `y`, `state`, `choice`, `runs`, optional `note`). |
| POST | `/chat/<n>/pin`, `/chat/<n>/move`, `/chat/<n>/sort`, `/instances/move` | Pin a thread to the top, move a thread by hand or sort them by last update again, or save the instance order |
| POST | `/artifacts/<n>/pin` | Pin an artifact to the sidebar (`slug`; `pinned=0` unpins) |
| POST | `/docs/<n>/pin` | Pin a document to the sidebar (`path`; `pinned=0` unpins) |
| POST | `/artifacts/<n>/delete` | Delete an artifact and close its open comment threads (`slug`) |
| POST | `/action/chat-stop`, `/action/chat-end`, `/feedback/<n>` | Chat controls and feedback |
| POST | `/docs/<n>/save`, `/docs/<n>/delete`, `/docs/<n>/comment[/edit\|/delete\|/send\|/state]` | Document and comment changes |
| POST | `/preview/drive/<n>`, `/action/<verb>` | Drive diff preview and management actions through `web_actions.run` |
