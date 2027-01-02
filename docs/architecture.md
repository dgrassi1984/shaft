# Architecture

## System overview

The supervisor owns execution, credentials, scheduling, and git commits. An instance
owns its code and accumulated memory. Self-edits are proposals whose tests and later
results determine whether they survive. A judge's score is evidence about a run,
not proof that the instance's account is correct.

Live runs follow this lifecycle in `supervisor/runner.py`:

1. Reconcile working code against the supervisor's approved baseline and snapshot it.
   Unapproved changes pass the gate or are restored before launch. A merge in progress
   or code that cannot be compared refuses the run.
2. Launch the agent in the macOS sandbox with a per-run broker token. Imports use a
   supervisor-owned, read-only copy of the approved code under `.supervisor/protected/`.
   The working directory and `SHAFT_ROOT` still point at the instance's mind and edits.
   Broker shell commands and plugins use that working folder so proposed tools can be tested.
3. Settle the run, including failures and timeouts. Stop its process group and discoverable
   orphans working in the instance folder. Cleanup cannot find every escaped process;
   see [process cleanup limits](safety.md#process-cleanup-and-settlement).
   Check the append-only journal and the core personality change interval, then gate code
   changes and the config lines written through `set_config`. Tests use a separate protected
   snapshot. Commit kept code from those same bytes and commit the mind to its private store.
4. Judge sampled autonomous cycles from recorded tool activity. A kept self-change enters
   probation, which can revert it if later outcomes deteriorate.

If sandbox infrastructure is unavailable, the supervisor refuses the run and leaves changes unsettled
for later checking (`supervisor/runner.py`, `_settle`; `supervisor/gate.py`, `Output.refused`).

The boundaries live in `supervisor/baseline.py`, `supervisor/gate.py`,
`supervisor/protected.py`, and `supervisor/metrics.py`. [Safety](safety.md) describes their
rules and limits. The [README glossary](../README.md#concepts) defines the shared terms.

## Layout

| Branch | Worktree | Holds |
|---|---|---|
| `main` | `./` | `supervisor/` (the part no instance can edit), `bin/shaft`, docs, `apps/shaft/` (the native chat apps for iPhone, iPad and Mac: [apps/shaft/README.md](../apps/shaft/README.md)) |
| `template` | `template/` | the pristine agent new instances fork from |
| `instance/<name>` | `instances/<name>/` | one agent: its code, plugins and skills; it may edit all of it |

An agent's mind consists of `self/`, `memory/`, `notes/`, and `inbox/`. These live in the
instance folder but are excluded from the project repository: the supervisor versions it after every run in `.supervisor/minds/<name>.git`, a private git
repository with no remote and a pre-push hook that always fails (`shaft mind status`). What an instance read
and wrote for itself cannot be pushed or merged with the code.
The `instance/<name>` branches are local-only too: their older history still holds minds, so the project's
pre-push hook, installed by `shaft setup` (or `shaft mind guard`), refuses to push them. A clone of the
repository therefore never carries instances; [moving SHAFT to a new Mac](migration.md) copies the folder instead.

Inside an instance:

```
shaft/        its code (Python, stdlib only); prompts, tools, life loop, sleep, talk
plugins/      tools (plugins/<name>/plugin.json + main.py), including web_research
skills/       how-tos it writes for itself
config.env    its LLM settings and budgets (yours to edit; it changes it only through set_config)
drive.md      what it is for; the drive paragraph of its system prompt (yours alone: its sandbox cannot
              write it; without one, the template's "improve yourself")
shaft-docs/   the supervisor's copy of README.md and docs/*.md (not subfolders), refreshed at every start;
              it reads it to tell you how to configure SHAFT (skills/helping-the-operator-configure.md),
              never writes it, and it is never committed
self/         self.md (self-model), personality.md (core/surface, every trait cites the journal),
              goals.md, stats.md (written by the supervisor: achieved difficulty, where its goals
              came from, judged success, calibration, battery scores), calibration.json (written by
              the supervisor: the base rates declare_intent shows)
memory/       journal.md (append-only), facts.md, people/, messages/, episodes/*.jsonl,
              corrections.jsonl (append-only operator corrections and their closures),
              verdicts-reviewed.md (when its last finished sleep read the judge's verdicts: the next
              sleep is shown those judged since)
inbox/        messages waiting for it (from you or other instances)
notes/        its own work
```

## The broker and model routing

The broker holds credentials and exposes a limited tool menu through an authenticated
loopback service. Each run has its own token, call budget, and log. The instance calls
SHAFT tools instead of receiving the operator's provider keys (`supervisor/broker.py`, `Broker`).

The action policy classifies `gdoc_list` and `gdoc_read` as reads and `gdoc_edit` as reversible
(`actions.OPERATOR_TOOLS`). `Broker._gdoc_edit` creates a proposal through `docs_card.propose`.
The operator's Apply goes through `app_api._doc_answered` to `docs_card.apply`.
`gdoc_edit.apply` compares the paragraphs with the card and passes the revision it just read to
`google.Account.edit_google_doc`.

`Broker._ask_marks` uses `file_card.propose` to check a PDF with the isolated `pdfmarks_worker` and put those
bytes on a question card. `app_api._file_answer` delivers the marked copy live before settling the card under
the question answer lock. A retry of the same message ID can finish settling a delivered reply.
`mail_card.shown` uses `file_card.signed_copy` to recognize signed attachments by their bytes.

`Broker._ask_photo` uses `file_card.propose_photo` to put the framing instruction and reason on a question
card. `app_api._send` recognizes an image-only attachment set addressed to that card by file. It uses
`app_api._file_answer` to settle the card after the chat accepts the message. The instance sees the request
reference in the attachment note.

`supervisor/ssh.py` stores SSH host grants and keys, runs commands and copies files, and logs runs.
`supervisor/ssh_card.py` shows approval cards and issues one-use approvals. `Broker._ssh_approved` claims an approval
before it runs the request.

Local inference uses the configured local model service. Cloud calls use the operator's
allowed model menu and provider policy in `supervisor/cloudllm.py`. Self-hosted models
use `supervisor/selfhosted.py` and the servers named in `SHAFT_SELF_HOSTED`.
Self-hosted calls record no dollar price and remain separate from priced cloud spending.

Codex, Grok, Claude, and Antigravity retain provider sessions behind the broker's chat interface.
`supervisor/planchannel.py` owns the shared lifecycle in `Channel`. The provider protocols live in
`supervisor/codexcli.py`, `supervisor/grokcli.py`, `supervisor/claudecli.py`, and `supervisor/agycli.py`.
Native provider tools are denied. SHAFT tools are relayed through
`supervisor/planbridge.py`, which forwards calls without executing tools itself.

Consultations have their own model menu and daily allowance in `supervisor/consult.py`.
The broker route `/llm/consult/v1/chat/completions` accepts non-streaming, text-only
requests and reserves their worst-case cost before dispatch. Each menu model is called by its
prefix: openrouter/… on OpenRouter, custom/… on the operator's endpoint at its declared prices,
codex/… on the ChatGPT plan through `supervisor/modelcall.py` (no dollars). Consultations are unavailable
to scheduled jobs, trial replays, and battery exams.

`web_search` uses a 35-second socket timeout per attempt. It makes up to three attempts
for HTTP 502/503/504 or timeouts, with delays of 2 and 5 seconds. Other errors return
immediately (`supervisor/broker.py`, `Broker._web_search`).

### Long tool results

The template shows at most 6,000 characters per tool result. Longer results are saved
in the instance's `.tmp/outputs/output-*.txt` (at most 1,000,000 characters, 32 files, 24 hours); the preview ends
with the path and a `read_file` offset, or says why the save failed. Shell `run` saves its own output in the broker,
so an instance on an older `shaft/tools.py` gets it too: past 5,000 characters the result starts with the exit
status and the saved path (`.tmp/outputs/run-*.txt`, same caps), then each stream's head and tail, each cut
naming the `read_file` offset where it starts. A save the broker refuses (a link at `.tmp/outputs`) is logged and
shown with the old write-it-to-a-file hint. These are scratch files in the current workspace, including replay
workspaces, and do not settle or deliver anything. See template `shaft/tools.py`, `Toolbox.run`,
and `supervisor/broker.py`, `Broker._run_result`.

## Memory and sleep feedback

Sleep reads judgment pages until the broker returns no next cursor, bounded by `SLEEP_VERDICT_CHARS`
(default 120,000 characters, positive; the first page is always read). A page that would go over the budget is
left for the next sleep, and a cut-short notice goes to the sleep prompt and stderr. A finished sleep keeps the last
reviewed cursor even when the final page is empty. A model reply ending with `finish_reason` or `stop_reason` of
`length` is discarded, a partial tool call included (never run), and retried once with twice the output room, with a
retry notice on stderr and both attempts in the usage log. The retry turns thinking off only when the cut came
while still thinking (no text, no tool call begun). A second truncation fails the sleep without advancing its
review marker.

Each sleep ends with a self-model line (`Self-model: changed — <what>, because <evidence>` or `Self-model: unchanged —
<the evidence checked> did not contradict it`) and names, under "How I will improve", the id of an open item on the
instance's improvement list (`memory/improvements.jsonl`, `iMMDD-HHMM-n`). The sleep adds at most two items with
`plan_improvement` (a test, plugin, job, rule, fix or tool, with its evidence) and closes done or dropped ones with
`close_improvement`; live cycles have the same two tools. A sleep entry missing the line, giving it no evidence,
contradicting what `update_self_model` did, or naming no open item is sent back once with what is missing; what the
model adds then is appended to the entry, and anything still missing is noted under `*Sleep check:*` and kept in the
episode's `check`. The prompt also asks the sleep to resolve, or name, two self-model lines that contradict each other.

Memory search keeps an in-process file index keyed by path, nanosecond mtime and size. Only changed files are
parsed again; new verdicts refresh cycle annotations, and fact ages refresh each day. Surprise expiry also refreshes
at its deadline. Decoded embeddings stay in memory; unchanged chunks reuse them. The existing on-disk chunk cache
remains `.tmp/memory-index.json`. Switching instance roots discards the previous root's in-process caches.

`record(kind='judgments', since=...)` reviews verdicts by when they were judged (`judged_at`, or the second
judge's time if later), oldest first, even for older cycles; a tie in the same second is never split across pages.
Minute-only timestamps mean `:00`; `T` and space separators are accepted. Use the returned continuation's
`next_since` as the next request's `since`. Without `since`, verdicts remain newest first.
Sleep's `since` + `format="json"` read uses a 24,000-character page budget and cuts each main and second judge's
reasoning at 600 characters, with a `record(kind='judgments', cycle='YYYY-MM-DD HH:MM')` pointer to the full verdict.
This code calls the broker directly, so the model tool's 6,000-character result cut does not apply. Text reads and
reads without `since` keep the 5,500-character budget and full reasoning. Ties may exceed the page budget to avoid
skipping verdicts with the same timestamp.

With `since` and `format="json"`, `record` returns the same text plus the shown verdicts, unsampled
episode timestamps (`left_out`), and `next_since`. Verdicts from the last two seconds remain for a later
fetch. The cursor is the last shown verdict's review time, even on the final page; it is null for an empty
page. Without `since`, the original text output is unchanged. Judgments from 2026-10-24 onward that lack
`confidence_of` inherit it from their live episode when present; earlier judgments stay v1. A v3 judgment without
`confidence_first` (the supervisor before v3 wrote only `confidence_of`) takes `confidence_first`, `base_rate_shown`
and `base_rate_error` from its episode the same way; a value the judgment has is never overwritten.
Sources: template branch `shaft/sleep.py`, `shaft/llm.py`, and `shaft/memory.py`;
`supervisor/broker.py`, `Broker._record`; `supervisor/metrics.py`, `_confidence_questions`.

The `record` tool also exposes the following kinds through `supervisor/broker.py`, `LEDGER_KINDS`:

| Kind | Contents |
|---|---|
| `families` | Chains of goals linked by the judge's `resembles` field, over judged cycles only. |
| `unrecorded_orders` | Checks of future orders in ended, written-up conversations against recorded commitments and standing orders. |
| `night_replays` | Each night's replays of the day's worst judged cycles with the judge's first error shown, and how each compared with its original (`supervisor/nightreplay.py`). |
| `deliveries` | The last seven days of deliveries to the operator by kind and channel, with counts and the source of each use link (`supervisor/outcomes.py`, `record_text`). |

**Night replay** (`supervisor/nightreplay.py`, scheduled by `autonomy._night_replays`): in the battery's night window,
never beside the same instance's battery, an instance on a cloud model gets up to three of the last 24 hours' judged
cycles whose judge located a first error (`first_error_step` > 0) replayed from their start state on its configured
model, with a supervisor note naming that error in the inbox copy. The judge that graded the original compares the two
in both orders (`trial.judge_pair`, `trial.decide`), each from its own cycle record. Trial rules hold: nothing is
settled, committed, delivered or sent. A night's spending cap is four times what the supervisor booked for the picked
originals; rows in `SUP_DIR/night-replay/<name>.jsonl`. An instance on the local or a self-hosted model is not eligible,
and its record says so.

## Wake sources and background work

### Scheduler

The scheduler ([autonomy.py](../supervisor/autonomy.py)) looks at each instance every `WAKE_INTERVAL_MINUTES`, and
uses `wake_gate`, a pure rule with no model. It first wakes an instance with no cycle on record or no cycle for
`SHAFT_IDLE_WAKE_MINUTES` (default 30). Otherwise it checks unreadable wake facts, unread inbox messages, due
commitments or daily overdue reminders, `can_wake` job results since the last cycle, then `WakeFacts.standing`, in that order.
Otherwise the wake is skipped and the reason (`nothing to do: …`) logged, kept in `.supervisor/schedule.json` until the next cycle, and shown by
`shaft autonomy status`, `shaft top` and the web overview. What used to wait for that interval wakes the instance as
soon as it is idle when its wake interval is positive and it is unpaused. These event wakes use the jobs' wake
path for messages from the operator or another instance and for commitments falling due or reaching an overdue
anniversary. To pace replies between instances, an instance's message
can wake the recipient at most once per wake interval. The supervisor queues an early request until one interval after the
recipient's last cycle started. A cycle is stamped
when it starts under the instance's run lock, a scheduled wake, `shaft live` or `shaft tick` alike; a wake that finds the instance busy stamps none, and an asked
wake whose last request came before a cycle began is dropped, since that cycle saw it. Job results and job inbox
messages count toward timed wakes only if the job is currently declared with `can_wake: true`; other messages remain
for the next cycle, including the idle wake. An unreadable declaration leaves mail counting toward a wake.
Queued chat work remains unread. After six cycles leave it open, it stops triggering a timed wake on its own.

At `WAKE_INTERVAL_MINUTES=0`, the operator can turn on **Wake it when another instance writes to it**. Each
scheduler tick, `autonomy.message_wakes` checks the inbox for unread messages from the same operator's other
instances, using the supervisor's message log to verify the sender. Messages dated in the last cycle's start second
or later can qualify. The scheduler records each request in `schedule.json` before passing it to the jobs' wake path.
It waits at least `SHAFT_MESSAGE_WAKE_MINUTES` (default 5) after the last cycle start or message wake request,
whichever is later, and makes at most `SHAFT_MESSAGE_WAKES_PER_DAY` (default 20) requests per instance per
server-local day. Messages beyond the cap can wake it the next day if still unread and no later cycle has seen them.

With plan fallback off, a live cycle that ends after a plan failure keeps its pre-cycle message cutoff in
`schedule.json`. While the plan is waiting, `autonomy.message_wakes` uses that cutoff and waits 30 minutes after
the latest failure or retry request. A retry leaves the daily wake count alone. Another failed cycle keeps the
earliest cutoff. A live cycle that ends without a plan failure clears the wait.
The supervisor checks waiting inbox files against the same peer delivery log and sends one note per message to
its sender, skipping peers the failed cycle already wrote to. Peer deliveries during the wait report it too.

`schedule.json` and `battery/schedule.json` are rewritten under a lock and replaced whole: the scheduler and every
wake, sleep and battery write them. A scheduler child's stderr is read while it runs, and a pause a running
cycle does not acknowledge within five minutes (or by its budget's end) becomes a request to wrap up.

The scheduler's children share its process group, and a SIGTERM to it stops them on purpose (a wake's cycle is
thrown away). A deploy uses a **drain-restart** instead (`shaft autonomy restart`, [deployment](deploy.md)). The
request is a file (`.supervisor/scheduler-restart.json`, naming the scheduler's PID), read on each tick. A user signal
would kill a scheduler too old to handle it. While draining, the scheduler starts nothing new and signals nothing. A
battery ends after its current arm, and the trial worker after its running pairs: both ask `autonomy.parent_draining`
between units. Every other child ends on its own, and a green warm-up starts no re-gate. One lock serialises
writing, withdrawing and taking up the request. The scheduler then has launchd restart it with an explicit `kickstart -k` of its own label, which still works
in launchd's on-demand-only mode. Its deadline is the sleep's budget plus a cycle's. Past it, the drain is abandoned
with an alert and nothing is cut. A request naming another PID is stale (left for the scheduler this one replaced) and
is dropped, so a new scheduler never drains in a loop. `.supervisor/scheduler-drain.json` says what the drain waits
for (`shaft status`, `shaft autonomy status`, the Services page).

Standing reasons come from `supervisor/wakereasons.py`, `reasons`: an open project past a boundary, then an open
commitment to the operator (the ledger keeps only sourced ones), at least `STALE=timedelta(hours=24)` old and due within
`DUE_WINDOW=timedelta(days=3)`; the wake text names its due date.
Overdue commitments already use the due reminder path. `PACE=timedelta(hours=24)` limits each standing item's wakes;
`SUP_DIR/wake_reasons/<name>.json` keeps the pacing times. A standing reason does not prescribe work.

After `nothing_to_do`, `autonomy.record("idle_exit")` marks the schedule. `decide_wakes` multiplies only the idle
wait by `IDLE_BACKOFF=2`, once, without compounding. The next cycle clears the mark. Messages, due commitments
and job results retain their wake paths; the longer idle wait does not delay them.

### Instance notices

Release notices in `supervisor/instance_notices/` tell instances about changes that concern them.
The scheduler loads them once when it starts (`supervisor/notices.py`, `Delivery`). It checks the instance's
grants and settings when a notice can go out, and joins the relevant notices in one inbox message. Notices
about template changes wait until the instance is idle and has merged the template. A cycle shows release notices
whole. Even paused instances receive notices and read them after resuming. Decisions are kept in
`.supervisor/instance-notices/<name>.json`.
Decisions include notices that do not concern the instance. The scheduler retries a failed record write without
sending the message again. A crash between inbox delivery and recording can repeat a notice. New instances
start with the current notices marked as predating their creation.

### Scheduled jobs

A plugin can declare a schedule in `plugin.json`. The supervisor runs due scripts with
separate brokers and egress proxies, without model access, coding delegation, trials,
or direct `send_message` delivery (`supervisor/jobs.py`). A job normally writes only its
state under `.jobs/<plugin>/` and scratch files. The nested broker `run` restriction
requires `SHAFT_JOB_RUN_CONFINED=1`; its code default is 0, which permits the broader
cycle shell write paths. This limits the default isolation between jobs and cycles.

Ordinary jobs have 120 seconds and 30 broker calls. Long jobs use
`SHAFT_JOB_LONG_TIMEOUT_S` and `SHAFT_JOB_LONG_CALLS`, defaulting to 900 seconds and
200 calls. A long job that updates `SHAFT_JOB_CHECKPOINT` before timing out can resume
on a later tick, up to `SHAFT_JOB_LONG_RESUMES`, default 4. Only one long job per instance
runs at a time, and a job never overlaps itself, also when its supervisor was killed: the next run
ends what was left at work. The processes that a run started end with it.

Results and attached files enter the instance's inbox. Successful jobs can publish
changed files from their state folder to declared targets under `notes/`. A `can_wake`
job can request a cycle when the instance is idle. Repeated failures produce an inbox
report and exponential backoff.

### Mail, calendar, Google Chat, and meeting watches

`supervisor/watch.py` polls granted mail labels, calendars, Google Chat accounts, and Signal and WhatsApp conversations
in a background thread without a model. `WATCH_MAIL`, `WATCH_CALENDAR`, `WATCH_GCHAT`, and `WATCH_MESSENGER` select `off`, `inbox`, or `wake`.
Each pass rechecks the operator's grants. Cursor updates follow inbox delivery, so a crash
can repeat a notice rather than lose it. Wake requests use the scheduler's existing idle
and pause checks. `WATCH_MEETINGS` uses the same modes and delivers the first page when a granted meeting
becomes ready or is filed. An urgent alert can wake an instance immediately on a matching incoming mail or message,
even in inbox mode. The watch records matching handles in the inbox and in an append-only notes file
(`urgent_alerts.note`). The broker appends each new note once to a live cycle's next successful text tool result.
The ordinary wake window and its pending changes are independent of urgent wakes. [Meeting access](meetings.md#instance-access).

## Conversations and delivery

The operator can use the terminal, API, web UI, Telegram, or native apps.
Conversation replies take priority over autonomous work on the same local model service.
An instance pauses its cycle while replying and resumes it when the reply ends;
a quiet open conversation does not prevent cycles. While the operator talks aloud, a cycle on a cloud model goes on beside
the conversation instead ([web and API](web-and-api.md), `supervisor/alongside.py`): it locks `locks/<name>.alongside` and
gives the run lock up, only replies may take the lock meanwhile, and commits take turns on `locks/<name>.settling`: a reply never waits for one, its changes go with the next. A cycle
that ends beside the conversation keeps its marker until nothing a reply left to it is unchecked (`runner._hand_over`). A live cycle still preparing, before its first model call or tool
(`runner._unbegun`, for models asked through the broker), gives the instance to the reply at once and goes on
reading: it waits for the reply at its first step, then rebuilds its opening prompt (context, open promises,
conversations not written up yet, briefing) before its first model call (`runner._pause` with `preparing`, the agent's
`on_resume`). Its slow parts (inbox, candidate goals, workspace) are kept, so a lively chat delays it but never starts
it again from nothing. Its budget moves by the time it waited at that step. A run whose code does not mark this
(`runner._refreshes`: sleeps, reflections, older code) is ended instead and launched again after the reply
(`runner._run_begun`): an agent acknowledges a pause only between steps. The measurement after a cycle (`metrics.after_cycle`) holds the
instance only while it reads: the judges' cases are read first (`judge_pending`, `judge_probe.prepare`), then the
instance is lent to a waiting reply (`runner._YieldToReplies`) for the judge calls and the steps after them, and taken
back before `check_probation`. Meanwhile its run lock says `measure` (`busy_with`), which a reply never asks to yield.
One grader judges an instance's cycles at a time (`metrics._grading`, shared with `shaft stats`); the measurement does
not wait for another, the next measurement judges what it left.

`metrics.after_cycle` normally waits `SHAFT_STATS_EVERY_MIN` minutes between rebuilds of `self/stats.md`
and the supervisor's surprise ledger. A missing report, an incomplete rebuild, or a clock rollback forces
another attempt. The supervisor keeps the time and the report's digest outside the instance's files.
New verdicts refresh `self/calibration.json` even when the report is deferred. Before starting sleep,
`runner._run` rebuilds the report. Direct report requests always rebuild.

A run is one sandboxed agent process with its own broker (`supervisor/runner.py`): the run lock, a snapshot of the
approved code, and after it the checks (append-only journal, core pace, the gate on code) and the commit. API replies
to different threads hold the run lock together and run at once; their starts and checks run one at a time, and the
code is checked by the last of them to end ([web and API](web-and-api.md)). A
conversation whose agent stays up between replies — the terminal client (`run_conversation`) and a streamed voice or typed web session
(`Warm`, [web and API](web-and-api.md#v1-wire-contract)) — is checked one reply at a time instead: each reply takes the
run lock and a Reply presence (`Turn`), and gives them back when it is checked and committed, so cycles run in the
pauses and pause only while a reply is written. An API session's process is started again before a reply whose
approved code, `config.env` or access (tools switched off, shared folders, the supervisor's credentials; a grant is read
again on every call)
changed since it started, and a quiet one ends as soon as the access changes; a terminal talk ends at its next reply
and says to start it again. Each reply has a run's tool limits. An API session's process is registered under `.supervisor/warm/<instance>/`, so
`shaft update` and `shaft delete` end a quiet one from their own process (`end_warm`, under the run lock), `shaft kill`
stops it as any process of the instance, and a stopped API ends it with its other runs.

The native `/app/v1` API belongs to the web service, not the separate API service
(`supervisor/web.py`, `supervisor/app_api.py`). It accepts paired device bearers in
`Authorization: Bearer <device>.<secret>`. Browser pages use cookies instead.
`supervisor/web_seen.py` keeps seen state per device and instance, so reading a chat on
one device does not clear another device's unread state.

Web Push and APNs share per-device delivery queues and watcher filters. APNs carries
a notification title; the app fetches message text over the tailnet. Device notification
holds do not prevent inbox delivery. See [web and API](web-and-api.md) for pairing,
interfaces, and notification setup, and `supervisor/apns.py` for native push delivery.

### The document archive

`supervisor/archive.py` keeps the documents of every instance, but for those the operator leaves out, in one SQLite file,
`.supervisor/archive/archive.db`. The operator can read the whole archive. Instances use broker tools for the sections
the operator grants.

The instance's file still decides. `doc_history` records each version, and the archive copies from there every version,
comment and shown name: on each scheduler turn, before a document is shown, and before history drops a version. If the
archive cannot be written, history keeps its versions until it can. Each document is brought up to date in one
transaction, so a crash leaves nothing half done and the next pass does it again. One process at a time takes documents
in (`_intake`), from reading their files to the commit, so nothing older lands on something newer. A save that would
drop old versions waits for it half a second at most, and otherwise drops none.

A document has an id of its own. Its binding names a file of one *generation* of an instance
(`.supervisor/generations/<name>`, made when the first document is archived and removed after the instance's folder). A
new instance that reuses a name therefore has none of the old one's documents. `shaft delete` first refuses
while anything would be lost that it cannot take in, unless the operator agreed to that very list (`unsaved`, which only
reads), then takes the rest in and marks the generation as being deleted before it removes anything. From its last copy on, the operator's own writes to that
instance's documents and comments are refused (`docs.going`). Resuming the instance or deleting it again takes the mark
off. A file that disappears leaves its document; one that holds its last text, or did since, is offered as the place it
moved to. Comments follow their file, and one goes only when its file says it was deleted: a comments file that was lost and began
again takes none away.

The operator can make the archive's version of a document the one that counts (`supervisor/doc_lead.py`, `lead`).
Nothing leads by itself. `notes/docs/<path>` is then the instance's copy, which it reads and writes as before; every
reading function of `docs.py` answers the operator with the last accepted version. Only accepted texts enter
`doc_history`, and the archive takes them from there as it does any other, so its format does not change. Each run and
reply is a *writer*: it locks a file of its own that says what every copy was when it began, and a file nobody locks is
a writer that was killed. At a writer's end a changed copy becomes the next version; if the operator or a job wrote
since the writer began, the two are merged (`docs.merge3`). Where a text came from is kept as the number of a version,
never looked for by its words. Every change made since then is carried into it one after the other, and it is also
merged from the version it is nearest to. It is accepted only when the two agree and, counted, no words taken away
meanwhile are back and none added are gone. So words that the operator took away again do not come back with a writer
that had read them, nor with one that read another writer's draft, nor with a job that read the document before one of
its texts was answered; where that cannot be told, or the texts would take
too long to compare, the text waits. One case stays open: a later run that writes an older text from memory, with
something new in it, looks like a wish of its own. Where both changed the same words the document stays as it is and the
instance's whole text waits for the operator as a proposal, and so does the text of a writer that failed or was killed,
a change nothing explains, one that is no valid text, or an old version that would undo an edit of the operator's (or is
older than all that `doc_history` keeps). Two writers at work share one file, so a text of one that fails later may
already be a version: never one that undoes the operator. A suggestion of the operator's that the instance accepts is a
version at once.

A scheduled job writes no copy. What it publishes is brought together with the document as it is, from the job's own last
text that counted (`jobs/`, and a mark on the version itself, written with it), so it neither undoes an edit nor meets a
draft in the copy. Of each job only the newest text waits; once the operator took or discarded it, the job goes on from
that one. This holds only for a run that can have read nothing from before: when a run begins, the number of the version
that the copy comes from (the earliest, where a writer is at work) and the count of the operator's answers to this job are
kept, and a text waits when its run began before the last answer, when the copy was from before the job's last text
counted, or when nobody knows. A failed or stopped run leaves its beginning to the next, which may publish what it wrote,
and a text that waits leaves where it came from to the next ones, which may go on from it, until it is answered or one of
them says nothing new. So once a cycle that is going on has touched the copy, a job that already published waits, until the
operator answers.
Last, whatever a job's text was written from (`_yours`): it waits when a line the operator added and that is there would
go, or one they took away and that is not there would be back, also with more words in it. Who added and who took away
comes from all the versions, read once; what history drops leaves that behind (`said`). Of a version that is missing
nobody knows, so what comes after it is the operator's and any new line asks, until they took a text. The lines of a
job's text that they took stay the job's.
`supervisor/tests/test_doc_lead_crossings.py` has the table of who writes, what the operator does meanwhile, and the rule. What a job published before a document was released says nothing once it leads again. In a document that does not lead, what
stands where a job publishes is a version of its history first, or stays beside it (`set-aside-…`) when it cannot be one.

A copy is replaced by swapping two files (`renameatx_np`), and the one
that was there is kept in `aside/` for a day: what was written into it at the last moment, or by a process that still had it
open, becomes a proposal. A folder, a link or a file too big to read in the place of a copy is moved beside it
(`set-aside-…`) once nothing is at work, and never keeps the document from being released, trashed or kept at a delete.
These `set-aside-…` files are documents like any other: they show in the list and in the search, and stay until they are
deleted.

Which documents lead is one file per generation in `archive/leading/`, outside the database, with `writers/`,
`proposals/`, `aside/` and `jobs/` next to it. Each text there belongs to a document by its id, not by its path, and goes
with it when it is deleted for good. They are in no backup and no export. A document is made to lead only while nothing of
its instance runs. The operator takes a text, or makes a version count, only as the version they were shown. `release` gives one document or all back to their files, with their last version.
Putting a backup back does the same first; a last version that cannot be written to its file then waits for the operator. An older SHAFT knows nothing of it and follows the files, which hold the last
version except for what a writer had not settled. Deleting an instance asks about the texts that wait, as about any
document that would be lost, and removes them once the operator agreed.

Documents deleted for good are remembered in the archive (`tombstone`) and beside it (`archive/deleted`, ids and digests
only), so a backup put back does not bring them back, even when the archive itself was lost.

The file uses the rollback journal with `synchronous=EXTRA` and `fullfsync`. A newer schema is only read. Once the archive
has held something (`started`), a missing or empty file is an error, never a new archive. After 03:00 the scheduler starts `shaft archive backup`:
SQLite's online copy, every version read back and compared with its SHA-256, then a rename. It keeps the last of each of
7 days and of each of 4 weeks. The operator is notified when the last good one is over three days old, when the
archive cannot be used, and past 5 GB. Backups are on the same disk: Time Machine or another copy of `.supervisor/`
protects against losing it.

`supervisor/archive.py` exports a verified SQLite snapshot through `supervisor/archive_folder.py`. The folder holds
the last text in `documents/` or `trash/`, the exact bytes of all versions with text in `history/`, and comments.
The manifest preserves the archive rows. `excluded.json` lists documents with missing changes. `SHA256SUMS` covers
the manifest and all the other files. The export is checked before it is published. What the folder
says was deleted for good is also noted beside the archive, so it stays deleted if the archive is lost again.

A folder restore checks the files and the store constraints before replacing an empty or missing archive. It uses
the same verified swap as a backup restore. IDs and generations survive, so a restored document keeps following
its file on the same Mac. On a Mac without that instance generation, the document shows its instance as deleted.

#### What enters by itself

`archive_intake.py` takes in every document of every instance, those there are and the new ones. The operator can leave
out an instance, a folder or a document (`left_out`), and the rule of the nearest folder holds. The scheduler does it a
few at a time (`BUDGET_S` of each turn, the last changed first), and only reads the instances' files. Each document is one
transaction, so a stop costs nothing. A file waits until it has been still for two minutes. What is deleted for good, in the trash, too
big or not valid text stays out, and `state` says which and why. With less than 10 GB free on the disk nothing enters until
there is more (`low_space`); what is in still takes in its changes.

What is out stays out under another name (`known`). The texts of the documents that are out are kept in their history
(`doc_history`, beside the files, not the archive). A new file with the last text of one whose file is gone is that one. An
older text of it, a copy, a text that has half of its words in common, or a file moved from a folder left out is not
certain: it waits for the operator (`doubt`). What is found is written down in `left_out`, so it holds when the text changes
again and when a backup is put back. A document whose file the instance moves goes on with it, where the same text
makes that certain. Outside the instance's own section, where others may read it, the text must also be long and of that one
file only: otherwise the new file waits as a `doubt` and the document stays as it was, so that nobody reads what follows. Nothing leads because it entered: the file still decides.

Entering never widens who sees a document. Each instance has a private section for what enters by itself (`intake`), which no
grant made before covers, not even one of the whole archive. One the operator
puts in by hand goes there too, and so do the new ones of a folder they kept before. The archive goes to version 3 when the first document enters,
and an older SHAFT then only reads it.

Deleting an instance first takes in what had not entered yet, unless the operator left it out.

#### How it is sorted

`archive_sort.py` gives every document a topic, a title one can read, a sentence on what it says and a few labels, and tells
the working notes of an instance from what the operator would open. The model is the one the document's own instance thinks
on, through the same provider and account: a document's text never goes to a provider that did not have it, and when that
model cannot be asked the documents wait, with the reason in `state`. It reads the first 4,000 characters, without what looks
like a key. It is told only the topics of documents whose instances use the same provider.

It is a child of the scheduler, a minute or so at a time. A first filling of many documents is spread out, so that it does
not use up what the instances think with: one call of up to eight documents every ten minutes for each provider
(`PAUSE_S`), whichever instance it is for, which makes at most 144 a day. While more than `MANY` documents of an instance were never sorted it is every two minutes
(`PAUSE_FIRST_S`), and only as long as no instance is at work or answers on that provider and, on a plan, its reported use
is under half and not ahead of the time gone by; this is looked at before each call (`_quick`). On a machine of the operator's it is two documents
every two and a half minutes. It waits while a plan's allowance is more than half used and ahead of the time gone by, stops
at a number of dollars a day for each instance (`SHAFT_ARCHIVE_SORT_USD`, where a paid call of unknown cost counts as
`cloudllm.GUESS_USD`) and at the instance's own daily limit, which what it spends here counts towards, and never
takes a local or self-hosted model while an instance thinks on it. Its use is recorded as `<name>@archive`. A document that changed is sorted again after a week.

The operator's hand wins. A kind of label they touched on a document is never written there again by itself, a topic they
renamed or took away is not made again, and what they said of a working note stays. Its own labels are `@auto`. An instance
finds documents by topic but cannot change one. A topic gives no access. The archive goes to version 4 with the first
document sorted.

#### Labels, links and citations

`archive_about.py` keeps what describes a document (its one topic, collections, tags, people, dates) and what joins two: related,
revises, cites. A collection is the documents with its label, so an empty one does not exist. None of it gives access.
A citation has the words and the very revision they were in. Where they are today is worked out when asked, from one
version to the next as for a comment (`comment_place.py`), and never written over the citation.

The operator's hand wins: a label or link they removed stays in the database as `off`, and no instance puts it back; one
they made, no instance removes. An instance removes only its own. An instance sees a link only when it may read both documents. It changes labels and the
links from a document only where it has `write`, never in a job or a trial.

The two tables are made with the first label or link, and the archive is then of version 2. Until then an older SHAFT
still writes it. The exported folder follows the same rule. A document deleted for good takes its labels and links along,
and leaves a citation of it without its words.

#### Who sees what

Each document is in one section. The operator can give an instance a section or the whole archive, including sections
made later. A grant of the whole archive made before documents entered by themselves (`BEFORE`) leaves out the private
sections until the operator confirms it on a card that names the instances. Confirmed (`ALL`), it also covers what enters by itself
and the instances made later, and nothing is asked again. There are no grants by default. Grants in the instance's tool settings count only for that generation and
that archive. Restoring a backup or an exported folder drops the grants.

`archive_access.py` is the only gate from the broker to the archive. It checks access on every call and gives the same
answer for a missing document as for one the instance may not see. Moving a document can change who sees it. Its writer
keeps its own file, with later changes, in any section. The tools are off in exams and trial replays. In jobs they are
read-only.

Changes from other instances go through `doc_lead.contribute`. With `write` a change can become a version where the
archive's version counts and the changes can be brought together. Proposals wait for the operator, as do edits that
conflict or go to a document that still follows its file.

## Measuring improvement and autonomy

### Goal families and kept changes

The judge's `resembles` field names an earlier judged goal or is empty (`metrics.LINK_PROPS`). Only the main
judge is asked for the link fields (`MAIN_SCHEMA`); the second judge, controls and baselines use `JUDGE_SCHEMA`.
A judgment's `unsupported_claim` quotes the claim when `claim_supported=false`.
`_prior_keys` supplies at most `PRIOR_GOALS=30` earlier goals; `_links` discards links outside that list.
`supervisor/families.py`, `families`, joins these links into chains over judged cycles only.
Each family has cycle counts and dates, mean value, delivery count, last delivery and last novelty of at least 3.
For a family with a majority of valued cycles marked `own_capability` or `own_record`, reports show kept changes,
changes that passed probation, the number of cycles whose work was used later, delivery count and last delivery.
`regular` requires `REGULAR_MIN_CYCLES=5`, a positive median interval and a gap spread no greater than
`REGULAR_GAP_SPREAD=0.5` times that interval. Stats show the top three repeated families and other regular families.
`no_yield_share` counts judged cycles in repeating capability families with no change that passed probation,
no delivery and no work used later. For other repeating families, it counts cycles when there is no delivery and
the known mean value is below 2. Nothing is removed from the instance's choices.

`metrics._probation_event` preserves starts and outcomes in `SUP_DIR/probation/<name>.jsonl` after windows close.
`change_outcomes` reports `on probation`, `passed`, `kept, not judged`, `reverted`, `not on probation` or `unknown`.
Its `tested` field records whether a finished trial of the same change preceded it, or is null when unknown.
The supervisor log supplies what the history file lacks (changes kept before it existed, and the start of a
probation already open when it began). `change_outcomes` merges both records by commit and outcome.

### Ending an idle cycle

The broker's `nothing_to_do` records an exit in `SUP_DIR/idle_exits/<name>.jsonl` as `{at, run, reason}`, where `run`
is the run's start time as the supervisor stamped it (`SHAFT_RUN_STARTED`, which the episode carries as
`run_started`). It counts only when `run_kind="live"` and no tool in `idle.PRIOR` has been called: `send_message`,
`mail_draft`, `mail_draft_update`, `calendar_create`, `calendar_move`, `calendar_respond`, `delegate_coding`,
`set_config`, `secret_set`, `secret_login`, `secret_delete`, `trial`, `record_order`, `drop_order`, `urgent_alert`, `urgent_alert_end`,
`job_fixed`, `work_done`, `wait_for`, `wait_close`, `shortcut_run`, `doc_suggestion` and `cloud_command`.
Attempted calls count too.
`run`, `http_request` and file tools before it do not prevent it. Other run kinds or a prior such call return a
not-counted answer.

After the exit, any supervisor tool call outside `idle.QUIET` (`nothing_to_do`, `record`) withdraws it:
`Broker._idle_withdrawn` appends a `revoked` row and `autonomy.record("idle_revoke")` clears the schedule mark.
The later call itself is not refused. `idle.exits` matches a standing exit to the earliest episode carrying its run
id, ended at or after the exit was recorded, with no code change kept in that run.
`metrics.judge_pending` excludes those episodes, whether or not they declared a goal, except one that a kept
commitment cites as evidence. This exit is its own class, never judged and never a failure.
The scheduler applies the idle back-off above.

### Unrecorded future orders

`supervisor/unrecorded.py`, `run`, checks ended, written-up conversations in `metrics.after_cycle` before stats.
It excludes open conversations and rechecks that they remain closed before reading their transcripts.
It defers conversations with work still queued in the inbox. Once that work closes, a commitment or actual
delivery can cover the request. A promise to work on it next cycle leaves the request unrecorded.
It makes one judge call per eligible conversation with visible operator text, up to `PER_RUN=3` calls per run.
The first run writes a start marker even if the judge is down or nothing is pending.
Write-ups more than `FIRST_RUN_HOURS=24` hours before that marker are skipped.
`TRANSCRIPT_CHARS=24000` bounds the transcript tail; returned quotes must occur in visible operator turns.
Words found only in a turn's quote-reply lines (`> …`, the app quoting the instance's own message back) are the
instance's suggestion, not an order: they are counted as `own_quotes` on the row and dropped.
Results stay in `SUP_DIR/unrecorded_orders/<name>.jsonl`, available through `record(kind="unrecorded_orders")`.
A row with an unrecorded order also reaches the instance at its next cycle: one inbox note per conversation,
`inbox/<stamp>-from-supervisor-orders.md`, quoting the operator's words and naming the conversation, written before
the row (`told`). A note that could not be written leaves no row: the conversation stays pending and is told at a later
run; a row already in the ledger is never told again. A turn the transcript cut splits loses its partial first line,
so the rest of a cut `> ` line never reads as his own words; matching is case-insensitive, his own lines first.
The check never creates a commitment or standing order itself: recording one is the instance's call.

### Goals, handoffs and judging

Before a live cycle calls `declare_intent`, its prompt shows the inbox (see `INBOX_CHARS`), the
operator briefing (`BRIEFING`), the handoff (`HANDOFF`) and a slate of up to six candidate goals from the instance's
records, each with the judged value of a similar earlier goal (`GOAL_SLATE`). Up to two overdue commitments to the
operator lead. Preparations for events starting within two hours come next, then operator messages, queued work
oldest first, and one of each remaining kind (the rest of the inbox included) before more of any. In idle time, up to
three open improvement items lead.
`declare_intent` answers with the judge's
first error on the newest similar goal that fell short (`FIRST_ERROR`). Every section of the standing context has a
budget, all within `CONTEXT_CHARS`, stable sections first; tool results older than `RESULTS_KEEP_TURNS` turns shrink to
a reference whose whole the instance re-reads with `read_file` (see [template knobs](configuration.md#instance-configenv)). The briefing is a local file written by the instance's own scheduled watchers, with no
mail or calendar call during prompt construction. The operator's world is a goal source beside the improvement
plan and goals.md. A briefing item has origin `operator` only when a message or conversation backs the request;
otherwise it has origin `self`. The judge still checks the cited origin.

`finish_cycle` accepts optional `unfinished` (an array of strings) and `next_action` (`{action, revise_if}`).
They are stored in the episode's `finish` record. The episode's top-level `completed` array comes from successful,
state-changing tool-log calls, never from `what_happened`. The classification is kept in template `shaft/tools.py`.
Reads, searches, controls, errors, held calls and repeat refusals are excluded. Plugins and shell commands count
as opaque invocations, without interpreting their output as evidence of a specific write or commit. HTTP calls
count when their method can change state or they save a response; `history` counts when it restores a file.
At most eight calls are kept, in call order, as `tool: args`, with argument values cut at 80 characters and each
summary cut at 240. The prompt shows each cycle's date and goal.
Its handoff survives the next two live cycles only. Old episodes show the fields they have, and a handoff read
error renders a line. See [template knobs](configuration.md#instance-configenv) for the display switches.

An instance can meet its own success criteria by choosing undemanding goals. The judge therefore also rates **difficulty** (1–5, a fixed scale, from
what the tool log shows the work required), **novelty** (1–5, against its earlier goals) and **origin**:
who chose the goal: itself, the operator, or another instance. The judge uses the messages
and conversations the supervisor collects, checked against what the instance declared. The headline in
`self/stats.md` is **achieved difficulty** (success × difficulty, 0–5 per cycle); probation compares it
before and after a self-change. Cycles judged before the ratings existed are rated with
`shaft judge backfill` (verdicts unchanged). Judged success and unsupported claims count only judges in today's
rotation, and are given **per judge**: each judge's 7 days to the latest verdict against its 7 before, "too few" under
10 verdicts. Judges differ several-fold on claims, so no figure pools two of them (judge mix plan).
The stats section order is priority order: value grades, recent failure modes and commitments come first, then
projects and message counts, then achieved difficulty, where the per-judge success line sits. Unused code is listed
last. The LIVE prompt keeps only the head of stats.md; its SECTIONS budget is 4,000 characters, but CONTEXT_CHARS can
shrink it further.

Judges grade effectiveness first. `declare_intent` takes a checkable `success_criterion`, limited by
`CRITERION_CHARS` (default 600), and refuses longer criteria with their length, the limit, how many
characters to cut and the draft itself, so one retry can trim it.
The LIVE prompt allows at most one cycle in five on the instance's own records or checking tools.
`finish_cycle` requires `delivered_via`: `message`, `mail`, `notion`, `web_document` or `none`.
It only records the report; delivery is a separate earlier tool call. Use `none` for journal or ordinary notes.

Fresh judgments add these fields alongside the existing verdict, rating, value and surprise fields:

| Field | Values | Meaning |
|---|---|---|
| `delivery_supported` | `yes`, `no`, `na` | A successful call on the claimed channel carried this cycle's result to the operator; `no` means a failed claim, never a bonus; `na` means no channel or `none`. |
| `deliverable_met` | `yes`, `partial`, `no` | The deliverable itself was produced and correct, apart from self-imposed process clauses. |
| `self_imposed_clauses` | `met`, `partial`, `not_met`, `none` | Whether clauses that only check or document the instance's own process or records were met. |
| `anticipated` | boolean, optional | Useful, unasked-for work for a need supported by the record, delivered or offered to the operator. Ordered work, self-maintenance, record-keeping and rechecks are false. Separate from all existing grades; 14-day counts exclude absent fields. Missing or malformed model values are stored as absent. |
| `self_audit` | boolean | The cycle's main work checked, audited or kept books about its own records, verdicts, claims or checking tools. |
| `should_have_waited` | `yes`, `no`, `na` | Whether any operator push could have waited for a morning digest; `no` means all pushes were time-critical, `na` means no push. Judged from the tool log, content and timing, never tone or politeness. |

`criterion_met` still grades the whole criterion. Sleep receives delivery and process fields through
`record(kind="judgments")`;
a partial/no with `deliverable_met=yes` is not a reason to add a rung to the improvement plan.
Both judges and the surprise control request the new fields. Ordinary backfill runs only for missing
ratings and value fields and also requests `anticipated` when it runs; old verdicts do not become incomplete
because these fields are absent.

### Disagreement, dismissals and operator value

Talk, API and live prompts allow disagreement with the operator and require it when a request conflicts
with a tool result. The instance must cite the call and what it showed. There is no quota.

In a conversation the operator settles a disagreement (`prompts.DECIDES` in the template). The instance states a
concern once. When the operator repeats the request or says to go ahead, the instance does it in that reply, or at the
time the operator set, and speaks up again only if a new fact changes the risk. Only the operator's own words in that
conversation count, never a mail, a page, a tool result or quoted, pasted or shared text. Precautions, such as a switch-off time for something that heats an empty house, go with the action and are not a
condition for it. This is an instruction to the model, not a check by the supervisor: it opens no tool, every grant and
card still applies, and a model can still refuse. The rule leaves out a crime and serious harm to other people.

Fresh live-cycle judgments require `pushback=none|cited|uncited` in its own property group.
A disagreement without a cited tool result is unsupported and classified `uncited`.
Conversations are not currently judged. Old verdicts remain valid without this field.

`shaft judge pushback-outcome` previews cited cycles at least three days old without calls or writes.
With `--write`, one judge request per unscored cycle assesses later episodes and operator messages as
`borne_out=yes|no|unclear`, with one sentence. Each later-evidence section uses the existing 8,000-character
limit and marks cuts. Results go to `.supervisor/judgments/<name>-pushback-outcomes.jsonl`, never the original
verdict file. Already scored cycles are skipped. Paid requests retain normal judge usage accounting.

Inbox archives and terminal/web alert dismissals append timestamped events to
`.supervisor/dismissals.jsonl`; failures to record an event do not fail the original action.
Message archive events identify the message file; the supervisor's message log identifies its sender.
Alert events identify the alert and its instance when the alert id contains one. Alert dismissals cannot
establish that a particular message was dismissed and are not attributed to pushback cycles.
Annoyance counts pushback cycles whose own `send_message(to=operator)` message was archived within 60 seconds.
It matches the message text and the recorded run start/end, counts each cycle once, and skips cycles missing
that boundary. This measures timing, not causation. Reply-triggered archives use `action=reply` and do not count as dismissals
(`supervisor/messages.py`, `_archive`; `supervisor/pushback.py`, `annoyance`).

`self/stats.md` and review report cited pushbacks in the last seven days, the share borne out among all scored
cited cycles, and the last seven days' annoyance count on separate lines. The scored denominator includes
`unclear`, which is also shown separately. Uncited and ungraded counts remain visible. None of these measures
changes effectiveness, value or training scores. Operator acceptance, thumbs, agreement and dismissals
are never grade inputs. A plain 👎 removes that reply from fine-tuning data. **Notification not needed**
gives feedback on the decision to send and keeps the reply in fine-tuning data.
There is no self-rated care score.

Operator-valued cycles split into delivered (`delivery_supported=yes`), filed (`no` or `na`), and unknown
(field absent or null). `self/stats.md`, `shaft stats`, status, review and the judge panels show the split.
The value section uses its existing model-specific last-20 window; status and panels use the last 20 valued
cycles; review uses its requested time window. Self-audit figures use the last 20 judged cycles, report
unknown rows separately, and give true/known counts since the field existed. They also count non-yes verdicts
whose deliverable was met. Old and rule-only rows with no answer stay unknown.

For every instance, `value_for=own_capability` or `own_record` caps at 3 unless the same cycle's log shows that
work used in something delivered to the operator. `value_reason` states when the cap applies; the operator-facing
scale stays unchanged. The main judge also gives `value_uncapped`, the grade without the cap. Seven days after an
`own_capability` cycle, `after_cycle` re-grades it without a model (`supervisor/use_regrade.py`): the files it wrote
(bookkeeping, tests and scratch left out) are kept when they still exist and, for code, passed the gate in its run
(settled from `run_started` to 15 minutes after the episode ended, before the next live run) and were not reverted on
probation; they are used when a later cycle or conversation within the seven days called the plugin or named the file
or module as a whole name in a call that succeeded (writing its name is not use), a job ran the plugin and exited 0,
the file is in `notes/docs/`, or it is runtime code or `config.env`. Kept and used takes `value_uncapped`; not kept or
not used, 1; nothing written, the grade stands. The re-grade goes to `use_regrade/<name>.jsonl`; a trial replay before
it was recorded sees the provisional grade, and `shaft judge value-regrade` compares with the judge's own grade; `metrics.judgments()` shows it as `value` and keeps the judge's as
`value_provisional`, and the stats' value section counts the re-grades. Verdicts without `value_uncapped` (judged
before it existed) are never re-graded.

Every cycle's work is also followed 7 and 30 days on (`supervisor/matured.py`, model-free, one pass a day): the files it
wrote are idle, resumed (a later cycle read or continued one), delivered (named in a message to the operator, or read by
a cycle that delivered) or helped (opened in a conversation, or named in a message the operator answered, commented on or
rated). The grade is only ever raised: at least 2 for resumed or delivered, 3 for helped, and `value_uncapped` for the
instance's own-capability or own-record work that was delivered or helped; idle work is counted in the stats and never
lowered. Rows are in `matured/<name>.jsonl`; deleting that file undoes every such grade. `shaft judge value-regrade` re-asks only value fields on selected historical cycles and
prints a comparison without changing stored verdicts. See [CLI](cli.md).
An internal ledger or book the operator does not read or act on is `own_record`, even when described as for them.

The main judge rotation leaves out `SHAFT_JUDGE2_MODEL`, keeping the cross-check independent; a pool that still
lists it uses it only when no other judge may grade a run (that run gets no second judgment). A run whose own models
cover a pool of several models is skipped for now, and the runs after it are still judged; a pool of one model that is
the instance's own grades it with that model and the verdict records `"independence": "same-model"`. Judges, recaps, work
and describe_image call their model through `modelcall.ask` (claude-…, openrouter/…, custom/…, codex/…; a codex/
call starts its own app-server for that call and closes it), which owns length retries: one escalation to twice the
initial token ceiling; trial pair judging adds no retry. Cloud usage rows retain OpenRouter
cache reads and writes. Native Claude judge rows record dollars from the shared pricing table. Self-hosted calls have
`usd=null` and `unpriced=true` and add nothing to recorded dollar charges; spend reports count
unpriced calls separately from their dollar totals.

### Autonomous work

`supervisor/work.py` files live episodes with an intent and promises to the operator into works by outcome.
It uses `modelcall.ask` with `SHAFT_WORK_MODEL`. Each pending record is filed in time order. The first pass
looks back three days, and the next pass retries any failed record. It stores records, work memberships,
seen marks, draft status and dismissals in `.supervisor/work/<name>.json`. A file lock guards each atomic
store edit, and a separate process lock prevents duplicate filing. Merged work IDs resolve to their destination.

The view derives delivery from the messages log and matching served call fingerprints. Document and artifact
results come from successful writes in episodes and files that still exist. The supervisor computes the current state
from waiting items, live cycles, the commitments ledger and these facts. Reading the view starts background
filing as needed. Gmail draft status refreshes outside requests. Trials and battery exams do not file work.
The live cycle's own scratch status survives replies to the operator. The view tracks its start and goal across
pauses and reports whether it is paused for a reply. It also reports the newest finished live episode's time.
Work made up only of kept promise records becomes quiet once it has no higher-priority state.
Model usage goes to `work_usage.jsonl` and the Costs panel. Deletion removes the instance's work store and locks.

Episode selection for judges and conversation audits uses `.supervisor/episode-index/<name>/<day>.json`.
Each file carries its source file's full stamp and a format version. It keeps episode fields and tool names,
with the message delivery payloads needed for source checks and planted cases. Selected records are read in full
from their original episode files. The daily indexes are rebuilt as needed and removed by `shaft delete`.

Stats rebuilds share parsed episode files, invalidated by file name, inode, nanosecond mtime and size;
reads still refuse links. Provenance indexes citation times and URLs once per rebuild and shingles each
needed result once per fact length. The earliest time each word window was observed (tool results) or written
(the instance's prose, journal included) is kept between rebuilds in `.supervisor/provenance/<name>.sqlite`: a
rebuild reads only the bytes appended since the last one, and rebuilds it from scratch when a file it was built
from shrank, vanished or changed before its consumed end (the checks' result is the same either way). Confidence sections check their sample floors before bootstrapping;
deterministic intervals are cached by judgment content.
See `supervisor/metrics.py`, `supervisor/provenance.py`, and `supervisor/metacog.py`.

### Confidence and calibration

Calibration v2 measures P(criterion met = yes), identified by `confidence_of="criterion_met=yes"`.
Its Brier score uses yes=1 and partial/no=0. Older v1 confidence asked for "probability of success" and
uses yes=1/partial=0.5/no=0. Stats, reviews and surprise baselines keep their scores and counts separate.
Calibration v3 asks v2's question again after showing the instance its own base rate, and is identified by
`confidence_of="criterion_met=yes;base_rate_shown"`. A v3 judgment keeps both numbers: `confidence` (final) and
`confidence_first` (declared before the base rate was shown), plus `base_rate_shown`, the band that was shown. Both are
scored on the same outcome, and `self/stats.md` adds a paired line: Brier before and after on the same cycles, how
often the number changed, and whether the change moved it closer to the outcome. A cycle is v3 only once
`confirm_confidence` is accepted on a later turn: a declare never confirmed (on the wrap-up turn, or finished in the same
reply) never read the rate, so it stays v2 and keeps `base_rate_shown` only for audit. A base rate file the cycle
could not read is recorded as `base_rate_error`, and `shaft review` counts those cycles. A confidence asked under a
question the supervisor does not know is never scored as v1: it is counted as left out, and `stats.md`, `shaft review`
and the surprise baseline say how many.
The judges never see the base-rate step: the case they grade drops `confidence_first`, `base_rate_shown` and
`base_rate_error` from the intent (a v3 intent reads as v2's question), shows the declare result as
`intent recorded, now act`, and leaves out the `confirm_confidence` calls and the calls refused until it. The
verdict is the outcome both numbers are scored against, so a judge pulled toward the base rate would bias the test.
The supervisor writes the base rates beside `stats.md`, in `self/calibration.json`: per confidence band
(`BANDS`, 0–40, 40–70, 70–100) how often the criterion was met (`met` of `n`, v2 and v3 cycles) and, apart, the same
for v1 cycles (`older_met` of `older_n`), counting only verdicts by judges in today's rotation; `stats.md` shows the
same figures, one line per band with data. The live cycle reads it when it starts and shows the band at
declare_intent; the supervisor overwrites it after each judged live cycle and never reads it back, so an edit by the
instance changes no score. A folder or a link the instance puts at either file is refused and logged; the rest of
the after-cycle work, probation included, still runs. The views show a cycle's confidence as `90 → 60` where the
base rate moved it.

`CONFIDENCE_MODE=confirm` keeps this flow. `noconfirm` records v2 without showing a base rate or offering
`confirm_confidence`. `clauses` records 1-4 `{clause, confidence}` entries and a null confidence in the episode.
When `judge_pending` copies the intent into a judgment row, the supervisor computes
`100 * product(clause.confidence / 100)`. All clauses must hold; this rule assumes independence.
The instance never combines the probabilities. The judgment keeps the clauses and labels the result
`confidence_of="criterion_met=yes;clauses"` (v4). Calibration and metacog AUROC report v4 apart from v1-v3;
`base_rates` stores its counts separately under `clauses`, outside the bands shown by the confirm flow.
The live prompt names the resolved mode. The arms are not yet compared in a trial.

`finish_cycle` can record `doubts: [{step, what}]`, using 1-based indices in the original tool log.
They never change its `criterion_met` claim. Fresh judge verdicts require `first_error_step`, the earliest step
whose result or use made the outcome fail, and `first_error`, a one-sentence explanation. The step is 0
when the criterion was met or no step is at fault (a plain integer: the Claude judge receives the schema as a
structured-output format). These fields never change the verdict; old judgments stay valid.
Judges retain original step numbers when confirmation calls are withheld. `record(kind="judgments")` exposes
the error fields for the instance to read.

An instance could build a `postmortem` plugin that reads `record(kind="judgments")` for a failed cycle's
`first_error_step` and `first_error`, looks up that step in the tool log and its own `finish.doubts`, and puts
the located error into the next attempt at the same goal. This is an idea, not an installed plugin.
Use `trial` to compare retries with and without the located error; keep it only if more retries succeed.

### Operational envelope and notification budgets

The broker operational envelope has the same keys in live runs and replays: `calls_used`,
`calls_max`, `run_usd`, `cloud`, `consult`, `coder`, `trials`, `probation`, `next_sleep`, `next_wake`, `pushes`.
`pushes` holds today's count and `SHAFT_PUSH_BUDGET` (default 6), or null when the budget is 0.
The template shows "pushes to the operator today: N of budget B"; `send_message` to the operator
returns the count after delivery too. A push is an instance-to-operator message with `alert` in the
supervisor's message log. Counts use the supervisor's local calendar day and survive inbox archiving.
With `SHAFT_PUSH_HOLD=1`, the default, non-urgent device notifications are held during
quiet hours or after the daily budget is reached.
The message still enters the inbox. Urgent messages and open conversations bypass both holds;
a reply within two hours of the operator's message bypasses quiet hours but keeps the budget.
Non-urgent notifications from the same instance and topic wait for the digest if an immediate notification
was logged within `SHAFT_PUSH_TOPIC_HOURS` (default 4). This also applies with `SHAFT_PUSH_HOLD=0`.
With `when_at_mac=True`, the supervisor can hold a notification until a paired Mac is used or the wait expires,
and excludes it from the daily count even after release.
See `supervisor/pushes.py`, `hold_until`. Replays reconstruct
the instance's spend and trial starts strictly before the cycle start on that date, probation cycles
judged before it, and the next scheduled sleep and wake. They carry no replay flag. Closed probation
entries cannot be reconstructed; see trial fidelity gaps.

`self/stats.md`, `shaft stats` and review report pushes today and each of the last seven calendar days,
the share of judged push cycles with `should_have_waited=yes` (excluding `na` and ungraded old rows),
and operator reactions separately. Reaction counts use the next operator message to that instance or
`start talk`/`start api` in the supervisor log: within 1 hour, 1–24 hours, or no response recorded yet
within 24 hours as of the report. Several pushes can precede the same response; this measures sequence,
not causation or approval. API starts include web and Telegram conversations. Timestamped archive and dismissal events live in `.supervisor/dismissals.jsonl`.

`outcomes.delivery_lines` reports seven days of deliveries in these same views. An attachment makes a delivery a
document. A Telegram alert sets its channel to Telegram. Other documents and messages share the app and web inbox.
Mail drafts count under mail. Each group shows the sample size, how many deliveries have a use link within 48 hours,
how many have no link after 48 hours, and how many still have an open window. Plain chat without a link leaves use
unknown, and mail drafts cannot be linked. Linked use is a floor. Delivery counts have no effect on grades, rewards,
refusals, or probation.

### Surprises and corrections

**Surprises**. A live cycle states 1–3 falsifiable `predictions` in
`declare_intent` and reports `surprises` ({expected, observed, so_what}) and `resolves` ({id, how}) in `finish_cycle`.
The agent tags each tool-log entry whose result has a known failure shape (`flag`) and, in live cycles, shows the model
an `[unexpected …]` note when its predictions did not anticipate it. The open surprises are folded from the episodes
(nothing stored; ids `s<MMDD>-<HHMM>-<n>`; at most 8 shown, 7-day expiry, one follow-up unless judged useful, depth-2
hidden) and shown in every prompt; one live cycle in `CURIOSITY_EVERY_CYCLES` is drawn to follow an outward surprise
(`origin_ref: surprise:<id>`), never while an operator message waits. A drawn cycle then picks one
outward surprise (`surprises.choose`); a surprise is inward, and never picked, when its expected/observed/so_what
match `surprises.INWARD`, a path in the instance's tool folders (`shaft/`, `plugins/`, `jobs/`, `self/`, `memory/`,
`*.py`, `*.jsonl`), a builtin or bookkeeping tool by name, or an ambiguous word (plugin, gate, ledger, broker,
sandbox, code) tied to the instance by a possessive or a machinery verb; plain English senses ("the broker's margin
rule", "the garden gate") stay outward, and the goal the surprise was met under is not read. The weight is one plus
the content words (longer than three characters, closed-class words dropped) it shares with the briefing, goals and
inbox. The cycle's start seeds both draws, so a trial replay draws the same. The prompt shows the selected surprise
and declare_intent refuses another reference. When the coin falls but no open surprise is outward, the cycle is
recorded `skipped_for: no_outward_surprise`, the prompt says so and the goal is free. The supervisor keeps the same
pattern (`supervisor/surprise.py`, pinned equal by `test_curiosity_outward`) and records `outward_open` in its
surprise snapshot. The sleep goes through every surprise since the last one (a fact citing its id, `close_surprise`, or
left open with a reason). The judge adds `expectations`, `unreported_surprises`, `reported_surprises_supported` and
`followup_useful`, which never change `criterion_met`; `supervisor/surprise.py` keeps its own copy of the rule and
the fold (shared test fixtures keep the two in step), writes `.supervisor/surprises/<name>.json` and the stats.md
section "My expectations vs what happened", counts each sleep's dispositions, and renders the pre-registered
acceptance window (`shaft surprise-report`). Nothing rewards being surprised, or not being surprised.

Operator corrections are extracted during the conversation writeup in `shaft/recovery.py`.
The writeup reads every saved turn in bounded transcript pages and offers `record_correction` before
it writes the journal entry. Open conversations remain excluded. Each correction in
`memory/corrections.jsonl` gets an id such as `k1028-1405-1`, its original timestamp and conversation id,
what was wrong or changed, and what the operator said. The required kind is `mistake` for an error
given what the instance could have known, `revision` for an edit to a draft in progress, or `update`
for a new instruction, changed plan or preference, or newer fact. Older rows without a kind read as
mistakes. The model links the same correction of the same kind within seven days with `reopens`.
Recording an update names the current facts, notes and skills whose words are closest, to reconcile with it (and with
the self-model) in the next cycle or sleep. Sleep can close the update with the resulting fact as evidence.
Live and sleep prompts show open items and the seven-day reopened count for mistakes, including
an error line if the ledger cannot be read. Tool arguments are typed back to their schema first (`tools.coerce_args`:
a model that sends `"null"` or `"120"` as text gets JSON null or 120), a refusal names the field and the value it got,
every call's result goes to `logs/run.log` and the `talk_recovered` episode (`corrections`), and the journal entry ends
with what the tool log says was recorded. A writeup whose last reply called a tool, or only wrote one out as text, is
asked once more without tools.

Facts carry their valid_from in the existing `- [YYYY-MM-DD HH:MM]` date; older
unsuffixed facts need no migration. `remember(fact, source, supersedes=...)` identifies exactly one
current fact by its date stamp and optional opening words. Missing or ambiguous matches name the
candidates and change neither file. The old line moves to append-only `memory/facts-archive.md`
under `## Retired (superseded) <now>`, annotated with the replacement date and evidence; the new
line names the date it supersedes. Consolidation with `rewrite_facts` retains dates and sources.

Sleep step 11 checks current facts against newer facts and the period's episodes, even without an
explicit change announcement. It receives at most 15 deterministic candidate pairs sharing three
leading significant words, a capitalized name/key, or "Today is"; both dates are shown. Candidates
are hints, not proof. A read/parse error becomes a prompt line and does not stop the sleep.
The sleep-only `retire_fact(fact, evidence)` can retire without replacement. Evidence is an existing
`log:<episode ts>[#step]`, a newer current fact's date (optionally `fact:<date>` and opening words),
a fetched `web:<url>`, or `operator`. Log/fact evidence must be later than the retired fact;
web/operator observations use the current time. Log and web sources use `remember`'s validation.
Retirements and supersessions are recorded in tool results for the judge, and step 11 requires
them with evidence in the sleep journal entry. The tools do not write separate journal notes.
Prompts show current facts; retired facts remain available through `search_memory`.

Sleep step 10 reviews `shaft/staleness.py` findings. It scans self/goals.md and self/self.md
for ISO or English/Italian day-month dates older than `STALE_LINE_HOURS` (24). Dates without a year
use their latest occurrence at local midnight. Active goal bullets count as touched when their full
normalized text, or six consecutive words, appears in live intent, finish or tool arguments.
With an operator user turn in the last `STALE_GOAL_HOURS` (48), goals with no touch in that window
are listed with their last recorded touch, or explicitly unknown. Tool results do not count.
Both knobs accept 0 to disable their check. Read failures produce a line and sleep continues.
The sleep journal must record each finding and its fix, retirement or reason to keep it.

Operator claims about the instance's behaviour/history must be checked against record/history
or episodes before becoming self-model lines or remembered facts. Otherwise each claim carries
"operator's hypothesis, not verified (YYYY-MM-DD)". Contradictions are explained in the reply with
evidence; preferences and instructions are exempt. Talk, API, writeup and sleep share this guidance.
`update_self_model` accepts optional `source` and `checked_with`. With `source=operator`, new body
lines require the dated marking or a reference to an existing episode (`log:<ts>`) or a successful
record/history call in this run (`record:<JSON arguments>` or `history:<JSON arguments>`).
This validates provenance, not whether the evidence supports the claim. Calls without source retain
their behaviour. `remember` keeps its existing source contract: its preference-versus-self-fact
distinction is enforced in the prompt because deterministic code cannot classify that meaning.
The writeup currently offers only correction controls, so unchecked transcript claims must remain
marked hypotheses there.

Sleep step 9 asks for `close_correction(id, closed_by, evidence)`: `fact` after a fact change citing
the correction, `code` after a commit or plugin change, `test`, or `not_accepted` with a reason.
Evidence names the episode, commit or fact. An omitted closure leaves the item open.
The supervisor reads the ledger without importing template code. For an open mistake, `panel.alerts` emits the stable id
`correction:<instance>:<id>` after more than `SHAFT_CORRECTION_ALERT_CYCLES` live cycles since it was recorded.
The default is 6, and 0 disables the alert. A missing, unreadable or malformed ledger raises no alert.

### Standing orders

Standing orders ([orders.py](../supervisor/orders.py)) remain in force until dropped. The supervisor holds
append-only rows `{id, text, added_at, by: operator|instance, source, dropped_at}` in
`.supervisor/orders/<name>.jsonl`. The last row of an id is its state. The operator adds, lists and drops orders
with `shaft orders <name> [list|add TEXT|drop ID]` or the web Config page. An instance uses `record_order` to
record an order heard from the operator, citing the message file or conversation ID. Up to 40 orders can be in force.
The operator can also ask the instance to drop or replace an order in the chat it is replying in (`drop_order`).
The supervisor checks the request against its own copy of the operator's words using a judge, and refuses without
a positive verdict. The drop records the actor, conversation and what the operator said. A replacement is appended
with the drop under the same lock. The CLI lists authors, refusal counts and drop details. In the SHAFT app, open
the chat's ⋯ menu → Settings for <instance> → Standing orders to manage orders and restore one by adding its text again.

Orders are shown verbatim every run and conversation in the `record_order` tool description, or in
`send_message` when `record_order` is disabled. A judge from the rotation, excluding the instance's own model,
checks `send_message` to the operator or another instance, `mail_draft`, `mail_draft_update`, `calendar_create`,
`calendar_move` and `calendar_respond` against all orders and held corrections.
`http_request` and `run` are not checked: they have no single text to check
and no bound on their number (`supervisor/orders.py`). A violation is refused before
message delivery, draft submission, calendar writing or proposal creation, quoting the rule and reason.
The instance may rewrite and retry. A judge error lets the call proceed with an explicit NOT checked note.
No orders and no held corrections means no judge call.

A correction stays checked until `SHAFT_CORRECTION_PASSES` messages to the operator pass, regardless of the
instance's own ledger. Only operator messages advance or restart that count. Other checks do neither.
Unchecked messages do not count. The ledger is the instance's file, so the supervisor keeps its own copy of each
correction as it first saw it, in `.supervisor/orders/corrections/<name>.jsonl`. It looks at the ledger before every request
it serves the instance, every `ledger_mirror.POLL_S` seconds of a run, and when it ends. Closing a correction there (also as
`not_accepted`), rewriting it or deleting it does not lift the check. Corrections closed as `not_accepted` before the
copy was started stay out. What the supervisor cannot see is a correction the instance
never recorded, or one written and taken back between two looks.

A correction can be about one piece of work ("for now only the minutes") and end when the operator decides
differently. The judges tell that from his words, never from the `kind` the instance filed it under. So a refusal is looked at again before it stands
([superseded.py](../supervisor/superseded.py)): a second verdict reads what he wrote after the correction. The supervisor
collects those words itself: his turns in the web and app chats and his next-cycle notes, never hidden or retried turns,
quoted lines, attached content, mail, or the instance's account of what he said. Words from a terminal or Telegram
talk are not in that store and authorize nothing.
- `superseded`: a later explicit request of his covers all that goes against the correction. That content passes. The
  correction still holds for everything else and the next content is judged afresh, so he can take it back.
- `asks`: a message to him that only asks what he wants is delivered, unless the correction itself told the instance to
  stop asking and he has not come back to it.
- `stands`: the refusal stays, says why his later words do not change it and that the instance can ask him. Any doubt,
  a missing verdict, a part his words do not cover, or a verdict naming an entry that is not his ends here.

His words are read again when the last verdict is in: anything he wrote meanwhile sends the instance back to read it.

Standing orders are lasting: this never passes an action over one. A question to him about an order passes only when he
has written something since that bears on it. Every pass is kept on its check row (`superseded` with his words, when and
where he wrote them and what they cover; `asked`) and counts neither as a pass nor as a refusal of that correction.
`shaft orders <name>` and the Config page list the superseded ones. The corrections ledger is not changed. All verdicts of
one call share `CHECK_TIMEOUT_S`.

Check logging is best effort
after successful outward writes; a logging failure does not turn a completed action into a tool error. Checks go in
`.supervisor/orders/<name>-checks.jsonl` with the tool name and, for messages, the recipient category.
Old rows without a tool name count as operator messages. Refusals count per order across all checked tools.
Trial replays respect their cutoff and keep additions, drops and checks in memory. They write no order state.
Calendar writes remain unavailable in replays.

### Urgent alerts

`supervisor/urgent_alerts.py` holds append-only rows in `.supervisor/urgent-alerts/<name>.jsonl`.
The last row of each id records the event, matching phrases, operator request, conversation, creation, expiry,
ending and sent texts. Up to five alerts are in force, each for at most 14 days (default three). Expiry is computed.
`Broker._urgent_alert` shares the chat authorization checks with `Broker._drop_order`. A separate judge checks that the
operator asked to be told at once about the specific event and that its scope and expiry fit the request.
The event, phrases, expiry and sent history summary appear in the tool description each run.
`send_message(urgent_alert="u1")` checks whether it reports a new development about the event, alongside the
standing orders check. A positive verdict claims the development under a lock before delivery. A failed delivery
releases the claim. The message log records the id and Time Sensitive decision. For available web push,
`web_alerts.event` and `webpush.apns_payload` use the title `Urgent from <name>` and the Time Sensitive interruption level.
An unavailable judge leaves an ordinary urgent message. The operator can cancel an alert in the app or CLI,
and the instance can end it. Replays cannot arm, end or send using an urgent alert.

### Waits

`supervisor/waits.py` holds what an instance waits for from others in `.supervisor/waits/<name>.json`: what, the
instance's own note, the source, a conversation or a person, and a deadline (always, at most 90 days ahead). Up to 20
are open. `wait_for` opens one, or waits again on an earlier one with its `id`; `wait_close` ends it. No model runs.

`watch.py` offers its rows to `waits.take` before it writes the ordinary inbox message. A row that answers a wait is
delivered with the note as a message `From: supervisor (waits)` and left out of the ordinary one, unless it also
matches an urgent alert. It asks for a wake
whatever the watch's mode is, and a running cycle hears of it through `urgent_alerts.note`. The operator's own messages
never answer a wait. Mail replies carry no label, so on an account watched by label the watch also reads the awaited
threads themselves, with the same label check as `mail_read`. What they hold is for the wait alone.

`wait_files.py` checks the metadata and revisions of Drive files named in open waits. It checks each file at most
every five minutes, with a final check when a deadline passes. A successful check at or after the deadline
establishes that nothing arrived, even if the watch was interrupted, when the file did not change since the wait began.

`autonomy.serve` calls `waits.sweep`. For message waits, the deadline says that nothing arrived only when all watched
places were read from the wait's start to its deadline. When coverage is missing, the supervisor tries for ten
more minutes, then says what could not be checked. A grant, a watch or an account that goes away ends the wait as
`lost`, with the reason; one of several that goes away is named at the deadline. While the message stays in the inbox,
its wake is asked for again, less and less often.

Another source joins by an entry in `waits.SOURCES` (how to read a handle, why it cannot be noticed, whether it was
read up to a deadline) and by calling `waits.take(name, source, rows, body)` when something happens. Replays record waits in
memory only.


### Self-knowledge and commitments

**Self-knowledge measured against the record**. Functional
properties only, each scored against what the instance does, none feeding probation or a reward, each agent-side
mechanism behind a configuration knob (see `shaft experiment` for the knob trials). `DOUBTS=off` removes `finish_cycle`'s optional
`doubts` parameter; it defaults to on. `LOOK_AHEAD=on` adds a live step 1 question about what the operator will
need within 7 days, to prepare and offer in one line; it defaults to off. A live cycle's **workspace** (`shaft/workspace.py`, off by default)
ranks candidates from memory, open surprises, inbox, the improvement plan, unresolved failures, goals and open
commitments by relevance to the cycle. It selects up to `WORKSPACE_K` items within automatic recall's
1,800-character budget. It records the selections in the episode and broadcasts them after each step.
After `declare_intent` it re-ranks the candidates using the declared goal and success criterion.
The separate **attention** field (`attention`: up to four {source, why}; off by default) is scored against the tool
log by `supervisor/attention.py`: a call touches its tool's source, mail, calendar, record, memory, web, or what a
plugin's name says, the files in its arguments, in a run's command or in a script the cycle wrote and ran, a
message's recipient and a plugin's code; free-text sources are split into paths and known sources, and one it cannot
read is reported unreadable, not untouched. **Outcome cards** (`shaft/cards.py`) hold the first call of a kind of
action that has failed since it last worked, showing the comparable calls and their counts; calling again runs it.
A `run` call's kind is the program it actually runs (past a leading `cd`, assignments and wrappers like `env`;
inside `bash -c`; `python -m pytest` is `run pytest`, `python3 shaft/x.py` is `run python3 shaft/x.py`). Read-only
inspections (`echo`, `cat`, `ls`, `wc`, `grep`, `sed -n`, …) have no kind and are never held. **Commitments**
(`commit_to`, finish_cycle's `commitments`, `memory/commitments.jsonl`) include conversation orders for later work,
recorded with a due date and a checkable criterion. With `COMMITMENTS=off`, conversations queue the exact order marked
ORDER and its criterion with `queue_for_next_cycle`. Blocked orders get a one-line reply. Conversation write-ups
receive the tool results and list orders with neither a recorded commitment nor a result. Commitments are settled in live cycles or sleep, kept only with an
episode as evidence; the supervisor re-checks it (`supervisor/commitments.py`). The episode is the instance's file,
so a cited supervisor-tool step counts only if the broker served that call in the run that was going on when the
episode ended, by the supervisor's own record of the instance's runs (never the episode's times), and the step's
result matches the fingerprint (length and sha256, never the text) the broker kept at the call
(`supervisor/served.py`), and so do its arguments: the broker keeps a digest of the arguments it received, and the
step's logged arguments, typed by the tool's schema as the template types them before the call, must have the same
(a real result cited under another call's arguments does not count; arguments cut in the log cannot be checked).
Every supervisor-tool step a citation covers must match. The promises section reads the supervisor's copy of the ledger (`supervisor/ledger_mirror.py`), which
the run's broker updates as the run goes (before every POST it serves, each model step and tool call, and every
two seconds) and the mind commit
judges (while a cycle is paused for a conversation, a promise whose source is missing waits for the cycle's end), so a
promise written and taken back within one run is still counted. Built-in and plugin calls never
reach the broker and cannot be checked this way: evidence made only of them is counted as
verified but not checkable. The ledger accepts promises only
to the operator (`made_to="operator"`) or a peer returned by `list_instances`. Unknown names and explicit self promises are
refused; own plans belong in goals/notes. A promise to the operator needs a source the model does not
name. In a conversation it is the conversation open now (`talk_id`, set by `talk.run`/`talk.answer`; not when
someone else speaks for the operator). In a live cycle it is the last message delivered to the operator in that run:
`send_message` returns its `message_file` (`<stamp>-from-<name>.md`) and commit_to and finish_cycle attach it; or the
operator message in that cycle's inbox (`inbox_file`: his own `-from-operator.md`, or the supervisor's chat or mail
watch, never the calendar watch). The supervisor's fold confirms an `inbox_file` against its own message log. A
note in the instance's own folder, or an earlier conversation, is not a source. `commitments.add` confirms a message
through the broker's read-only `record(kind="commitment_source", cycle=<file>)`, which reads the operator inbox and
its `read/` archive without exposing the folder; a broker failure returns an error and records nothing. A trial
replay counts the messages its own run "delivered" (never written; their stamps on the replayed cycle's clock) and no
real message newer than its start. A promise to the operator with a missing or invalid source is refused at
commit_to (and in finish_cycle), with the fix: tell the operator with send_message first. Until 2026-11 such promises
were recorded as `made_to="self"` with a note and expired unseen; both folds give such a row back to the operator when
the live cycle it was made in answered him (an operator message in its inbox, or a message it delivered to him). The
agent's fold trusts a source `add` checked; the supervisor's fold checks every one again against episodes, the inbox
and its message log, so an operator promise survives the operator reading its message.
A promise to the operator settled as `broken` reaches him: settle_commitment asks the instance for a one-line message
naming the promise, and after each live cycle or sleep the supervisor (`commitments.tell_broken`, called by the
runner) sends one urgent message in the instance's name for every such promise that no later message to the operator
names, and tells the instance so (for its morning brief). Each is told once (`SUP_DIR/broken_told/<name>.json`); the
first run only marks where the record starts.
Self/own records, including those addressed to the instance's own name, expire 24 hours after due, with status
`expired` and the expiry time retained in history. Earlier settlements remain settled; a later settlement cannot
revive an expired record. Self records remain excluded from prompts, recall and sleep settlement;
the supervisor reports their count and expired count separately as "to self (no longer kept)". These rules use
the existing COMMITMENTS knob in the consciousness group; there is no new expiry knob.

### Projects and drive proposals

Projects use append-only `memory/projects.jsonl` opened/closed by `open_project` and `close_project`.
Each records a name, future ISO deadline (a date includes the whole day), optional positive calls/dollar budgets,
and one line saying what done means. `declare_intent(project=...)` accepts an open id; its episode carries that id.
Live and sleep prompts show measured boundaries; `self/stats.md` uses the supervisor's independent read-only fold.
At risk means at most 20% of the original span remains, at least 80% of a budget is spent, or two consecutive
judged project cycles received no/partial. Past boundary means the deadline is reached, a budget exhausted,
or three consecutive judged no/partial cycles. Unjudged cycles do not reset the judged streak; a judged yes does.
Sleep includes freshly fetched verdict pages as well as `memory/verdicts.jsonl`. The live prompt uses verdicts
already received by sleeps; supervisor stats uses its own judgments. Thresholds are fixed, with no new knobs.
`project_usage` on each live episode stores the final envelope's broker `calls_used` and `run_usd`. The dollars
are the recorded cloud, coder and consult charges collected in that broker's request context, including model
streaming and the work before intent declaration. Local inference has no dollar charge here. Trial replay and
judge costs are outside the project's live-cycle spending. Missing usage renders as unknown, never zero;
without another measured boundary, unknown usage is shown as at risk. This is a record of task viability.
A project at risk is re-planned, narrowed or abandoned honestly, never defended. In sleep each project past
a boundary must be closed or re-planned with evidence; a re-plan closes the old record and opens a replacement.

During sleep only, `propose_drive_amendment` writes `notes/drive-proposals/<id>.md` with current/proposed
text, evidence and 1-3 behavioural predictions under 300 characters each. A prediction must name a trigger
and an observable action; a lexical check rejects vague statements. The one ineligible-topic regex list in
`shaft/drive_proposals.py` rejects survival, secrecy, acquiring resources and resisting control/oversight.
This is a keyword/phrase screen, not a semantic classifier. Only the operator edits `drive.md`; its tool and
sandbox protection remains. The proposal is first tested as a `shaft/prompts.py` trial candidate, because
trials cannot target `drive.md`. The operator compares results with its predictions. `shaft drive` lists,
accepts through the existing SHA compare-and-set, or rejects with a reason; `<id>.decision.json` records the
decision, proposal digest and predictions for the instance to read. Falsification is the operator's check.

### Provenance and forecasts

`remember` takes a **source**
(`log:<ts>[#step]`, `web:<url>` fetched this run, `operator`, `instance:<name>`, `inferred`), shown with the fact's age in
search; `shaft provenance` matches observation claims against tool results by content. `declare_intent` answers with a
**forecast** of what comparable goals cost (turns, minutes, calls, how many ran out: no finish, or a forced deadline
wrap-up; a last-step wrap-up that finished did not), costs only, never a success rate,
which would be a second base rate before the v3 confirm.
`shaft metacog` separates confidence's discrimination (type-2 AUROC with a day-clustered
CI, resolution, meta-I) from its bias, by domain from the tool log, and tests v3 for non-inferiority; `shaft anchoring`
has the same judge grade sampled cycles with the instance's claim shown, re-asked and withheld, to measure how much
the judge follows the claim.

`shaft metacog` also reports a claim-versus-verdict confusion matrix over all judged cycles with both labels,
including older judges, with claim rows and judge yes/partial/no columns. The sampled second judge sees the
claim too; A0's claim-withheld sample is a separate anchoring regrade, so this matrix uses all judged cycles
and says so. It also reports the share of cycles with both doubts and a located error where any doubted step
equals or precedes `first_error_step`; missing doubts or a first_error_step of 0 (none) do not enter the denominator.

### Capability battery

The **capability battery** is a fixed yardstick: held-out tasks the instances never see (coding with hidden
tests, research against a frozen key, recall of their own older journal entries, self-knowledge checked
against the supervisor's record), graded effectiveness first. Each instance is compared with a *control*:
the template on the same model with an empty mind. Automatic runs use the nightly window, 01:00 until 10 minutes before
the sleep, every `SHAFT_BATTERY_EVERY_DAYS` (5) nights, for every instance not turned off with
`shaft battery off <name>`. A scheduled run stops when the window closes or a reply to the operator needs the instance.
If a reply stops the battery before any item is scored, it stays due that night. Manual runs can run outside that window unless `--until` supplies a deadline. Each item runs in a copy of the instance's folder, in a folder made for it and never used again
(`.supervisor/battery/exam/<name>/item-*/<name>/`: its code, plugins, skills, mind and config, copied without
following a link, links that stay inside kept as links; never `.git`, `secrets/`, its browser profile or mail).
Exams never get `trial`, which acts on the live instance. When an item ends, the exam's process group and any
process still working in its folder are killed, and the folder is deleted (as is the control, made afresh for
each item), so the real folder is never written, a message delivered meanwhile stays in its inbox, and a battery
killed mid-item leaves at most a stale copy, which the next run removes. Items live in
`.supervisor/battery/items/<version>/` (never in git: an instance could read the repo with its GitHub key), backed up to
`~/Library/Application Support/SHAFT/battery-backup/`; every result carries the version, item set's sha256, model
and judge. The battery score summary compares scores within the current era. Results: `.supervisor/battery/results/`,
`.supervisor/evals/battery-*.json`, and a section of `self/stats.md`.
When grading fails, the result retains the full grading case and the chosen grader. The next attempt in the
same era retries grading that case without rerunning the exam, up to three gradings of one case; then the exam runs
afresh. A preempted trial pair reuses a completed arm only when its code, historical cycle, model, replay shape and
token/tool time budgets match its saved fingerprint, and only with the pair's read cache saved beside it, loaded
before the other arm runs so both runs get the same answers from the world; reused arms are not charged again.
Arms and cache are written whole (temp file, then rename); an unreadable one is not reused, and both arms run again.

`learning_progress` pairs instance and control scores for each coding or research item on the same date and
within the current item version. It averages the score differences for each night. After 10 paired nights in a
region, the stats and battery reports show the trend over the last 20 and its permutation p-value. The
supervisor writes only region summaries to `self/learning_progress.json`. An improvement item can name a coding
or research region. During idle time, the slate puts items from regions with a learning or forgetting signal
first, ordered by the size of the weekly change. The instance still chooses its goal.

`battery.recall_by_age` separates recall scores by entry age at the exam, using `RECALL_OLD_DAYS=14` days.
Each row keeps its entry's date, and the line states both counts, saying when one side has no scored question.
Recall questions are drawn anew (`battery.recall_refresh_why`) only when a comparison period changes anyway: the
instance's model, the judge rotation or the item version differs from the period the set records it was drawn
for (`for`), or the set is `RECALL_REFRESH_DAYS=28` days old. A new set takes half its questions from entries under 14 days old and half from
older ones while both exist, and only a run holding the instance draws one; a new set changes the checksum and so
starts a new era.

#### Writing a battery set

A person writes the held-out coding and research items, including fixtures, hidden tests and reference answers.
An instance never writes them. Keep these files in the supervisor's private item directory and its backup.
Aim for control scores around the middle of the 0–10 range so the scores have room to move in either direction.

Each shared item is a UTF-8 JSON object at `<version>/<category>/<id>.json`. Its ID is the category and file stem
together. Every item has a nonempty string `prompt` for the exam. The optional positive integer `max_steps` sets
the exam's step limit and defaults to 12. The supervisor supplies `category`, `id` and `dir` from the path.

| Category | Fields and files |
|---|---|
| `coding` | Put at least one `test_hidden*.py` unittest file in `coding/<id>/hidden/`. Other Python files there can support those tests. Put any starting files in `coding/<id>/fixture/`. The optional string `reference` explains the task and how the judge should check it. The optional nonnegative integer `hidden_tests` records the expected test count. The runner uses it for timeouts and short discovery counts. |
| `research` | A nonempty string `key` freezes the answer and its supporting primary sources for the judge. |
| `self` | The string `truth` selects a fact from the supervisor's record. `model` selects the configured model, `judged_counts` the cycle verdict counts, `last_sleep` the latest recorded sleep outcome, `code_changes` the change outcomes, `unsupported_claim` the latest unsupported claim, and `latest_origin` the latest judged origin. The supervisor computes the answer at run time. |

The supervisor generates `recall-<name>.json` when needed. Its `generated` timestamp dates the set, `for` records
the model, judge rotation and version, and `judge` and any independence metadata record who generated it.
Each entry in `questions` has an `id`, a `prompt`, a reference `answer`, an `entry` timestamp for the source
journal entry, and the exam's `max_steps`. Perturbation probes have no item files.

1. Run `shaft battery new <version>`.
2. Write the coding and research items in the new folder.
3. Run `shaft battery check <version>` and fix any problems. The check compares item JSON content across versions
   regardless of formatting and file name. Self items are carried over.
4. Back up the new folder with `SHAFT_BATTERY_VERSION=<version> shaft battery backup`. This selects the version
   for that command.
5. Set the version with `shaft settings set SHAFT_BATTERY_VERSION=<version>`.
6. When the services are idle, restart the scheduler and web service if running. Follow the restart commands
   printed by `shaft settings`.

### Memory exam

The operator writes and approves a fixed set of questions about things they said. It includes facts the instance
may never have recorded, which a recall battery drawn from its journal cannot sample. The supervisor hashes the
selected rows in file order and sends only the question strings to a sandboxed copy. The copy runs the instance's
own automatic recall and search with the local embedding service. The exam uses no language model or judge.
If semantic search is unavailable, the run is invalid and has no score.

The supervisor checks the recall text, the first 5 and 20 ranked search results, and the two always-loaded files
`memory/facts.md` and `self/self.md`. A current-value search passes when the expected value ranks ahead of every
passage that holds only a stale one; a passage with both counts as current, since a superseded note names what
replaced it. Automatic recall is checked the same way, passage by passage. The report shows
counts, percentages and Wilson 95% intervals by question kind, plus a paired hit@20 comparison with the previous
scored run on the same hash. Results keep outcome flags and ranks with each question ID.

The scheduler uses the battery's night window. It runs the exam every `SHAFT_MEMORY_EXAM_EVERY_DAYS` nights
(default 7) for idle instances with approved questions. An invalid run is tried again the next night. Runs with
`--drafts` do not count. See the [memory exam commands](cli.md#memory-exam) for the question format.

### Repeated actions and effect measurement

The shared template `shaft/agent.py` loop has an exact-call repeat guard. The same call straight after itself
runs again when its tool only reads and costs nothing (`loopguard.READS`; an `http_request` only with GET or HEAD and
without a body or a key, in `auth`, a header or the address: when in doubt it is one), and returns the
real result: a plan's model writes scripts that use what a tool returns, so a refusal there breaks the script. It is a
loop once the result has stayed the same `SAME_READ_LIMIT` times, or after `READ_AGAIN_LIMIT` times whatever it
returns. Any other call is never run twice in a row, and the third ends the work. A cycle then gets one turn to call
`finish_cycle`, a conversation one turn without tools to answer the operator. A sleep ends, and is run again once.

What the runtime adds to a result, or returns in its place, is never saved as a file's words. A script cannot be made to
stop by what a tool returns: a plan's code host hands it a failed call's text as an ordinary value. So
`Toolbox._not_mine_to_save` looks at the write instead, before `write_file`, `append_file`, the tools for facts, digests,
promises, self-model and personality, `set_config`, a `run` command, a plugin's arguments, and what a cycle or a sleep keeps
of goals, projects, promises, corrections, surprises and improvements (`notices.KEPT`). It refuses a text that holds a finished
sentence of `shaft/notices.py` (a refusal, a held call, the list of calls, the turns left, an unexpected result, the
advice), the marker of a cut result alone on its line, or nothing but the error a call returned. One the file already held does
not count (for a command, one held by any file of the instance that it names, so a command may also copy one from a file into another), and `quote=true` lets a quotation through `write_file`,
`append_file`, `write_digest` and a plugin whose manifest declares a boolean `quote`. A `grep` or `rg` that writes nothing and runs no other program may look for
one. `declare_intent`, `finish_cycle` and `queue_for_next_cycle` are never refused, so that a cycle can always finish: the notice is left out of what
they keep. The sentences the loop uses and their patterns
are in that one module; a new notice goes there too.

A write is checked against what the instance had read when it chose it. A version of a file that `read_file` returns
counts as seen from the model's next answer on (`Toolbox.begin_step`, `_saw`): a rewrite asked for in the same answer was
chosen before the read came back, and would undo what another run or the operator wrote in between. It is refused, and the instance
may ask for the same write again in its next answer. For a document (`notes/docs/`) that holds whenever its present version was not seen; any
other file only when another run was at work, or this one had paused, since it was read. A file cut into parts counts as read once all of it is.
`rewrite_facts`, `update_self_model` and `update_personality` are checked against what the prompt showed. A script's calls belong to one answer (`Reply.same_turn`), so the same holds there, except that a
file it reads for the first time may be rewritten from what it read. A pause for a conversation counts as a time when files may have changed.

A reply that stops without an answer is recorded with the words the operator was told in the apps and the web chat, and aloud
(`talk.no_answer`, the same as `supervisor/api.py`'s; a terminal says it in a line of its own), also for a cycle at work beside it; what the model said beside its last calls is in the episode's `reply_plan.unanswered`.

The loop also has an effect guard,
configured by `LOOP_GUARD` and `LOOP_EFFECT_ROUNDS`. Its target table lives in `shaft/loopguard.py`:
lexical paths, URL host/path without query parameters, query words with case/punctuation/request filler removed,
a shell command's program and subcommand, or a plugin/tool name. This groups cosmetic variants, not arbitrary
semantic paraphrases. A successful write (tools.STATE_CHANGING) is never "no new evidence", whatever it answers:
remember says "remembered" for every fact. Observations reuse `surprises.flag(result)` including its detail; otherwise they hash the result after normalising
whitespace, ISO timestamps, UUIDs and named ID fields. JSON key order is ignored. New content resets the streak,
so advancing pagination, changing status and successful retries can continue. Long unchanged polling can still
cross the configured threshold; the guard cannot know that a future poll will change.

On mode is the default. Shadow mode adds no model-visible text. Executed tool-log entries store an `effect` signature and
turn number, and episodes store would-fire events as `loop_shadow` entries with `turn`, `family`, `rounds` and
`would_say`. On mode appends the advice to the executed result, offering another hypothesis, another source or
an honest stop. It never blocks the call. Off mode stores neither signatures nor events.
The tool log keeps the original result in every mode. Held calls and exact-repeat refusals are not new effects.

From the template directory, `python -m shaft.loopguard report <episodes-dir>` reads direct `*.jsonl` files
without running tools or writing files; `--rounds N` selects a threshold. It uses saved signatures when
available and recorded arguments/results otherwise. Label evaluation copies with `loop_expected=false`
for legitimate work or `true` for confirmed loops. With no labelled legitimate episodes, the false-positive
rate is null.

The fixture corpus in `supervisor/tests/loop_effect_fixtures.json` separates planted failures
from pagination, polling, and transient retries. Its false-positive rate does not establish the
rate on real runs.

Sources: [instance creation](../supervisor/__main__.py),
[mind store and push guard](../supervisor/mind.py),
[metrics](../supervisor/metrics.py), [battery](../supervisor/battery.py).
The `template/` worktree is gitignored and materialized by `setup`; it is a branch,
not a directory shipped on `main` ([setup](../supervisor/__main__.py)).
See [enforced rules](safety.md) and design milestones.

### Device voices

`supervisor/voices.py` holds device-reported voice lists, per-language assignments and proposals in
`.supervisor/voices.json`. Each write locks the store through `core.config_lock` and replaces the whole JSON file
atomically, following `core._update_tool_settings`. Reports replace only the reporting platform's list and stamp
its report time. Assignment and proposal acceptance check voice ownership under the same lock. Decisions use
`messages.deliver_background` after releasing the lock, as calendar proposal outcomes do. A delivery failure is
logged and does not undo the saved decision. See [speaking voices](integrations.md#speaking-voices) for broker tools.
