# The native apps' API: `/app/v1`

The contract between the SHAFT web service and the native chat apps for iPhone, iPad and Mac.
The server side is `supervisor/app_api.py` (M1). Every field
below is what the server sends; the Swift side (`SHAFTKit`) decodes the fixtures the server's own serialiser writes
(Appendix A.5), never a hand-written copy.

The API shows a chat exactly as the PWA's chat page shows it. One function says what a chat shows
(`web_chat.feed`, Appendix A.1); the HTML feed renders it and this API serialises it, so a fix to one cannot miss the other.
§14 maps every piece of the HTML feed to its JSON field.

## 1. Basics

### 1.1 Where

- The web service (`shaft web on`), on the same port as the web UI: `https://<mac>.<tailnet>.ts.net:8444/app/v1/…`
  through `tailscale serve`. Tailnet only, never Funnel.
- The app learns the base URL from the pairing link (§2): everything before `/pair`.
- On loopback, off by default: with `SHAFT_WEB_LOCAL=on`, the Mac app on the same Mac reaches
  `http://127.0.0.1:8785/app/v1/…` (or `localhost`, at `SHAFT_WEB_PORT`) without Tailscale (§1.2).

### 1.2 Auth

Every request passes three checks, in this order:

1. **The tailnet login.** `tailscale serve` adds `Tailscale-User-Login`; it must be in `SHAFT_API_LOGINS`, as for
   the web UI (`web._route`). Refused: `403 login`.
2. **The host.** `Host` must be in `web.allowed_hosts()`: the recorded tailnet host, or the
   `SHAFT_WEB_HOSTS` override when set. Refused: `403 host`.
3. **The device.** `Authorization: Bearer <device>.<secret>`: the same pair a paired browser's cookie holds, checked
   against `.supervisor/web/devices.json` (the secret's SHA-256, compared in constant time). Refused when the header is
   missing or malformed, the device is unknown (never paired, or unpaired since) or the secret is wrong: `401 unpaired`.
   The app then shows its pairing screen. `POST /app/v1/pair` (§2) is the one route without a bearer.

**On loopback** (`SHAFT_WEB_LOCAL=on`, `Host` one of `web.local_hosts()`: `127.0.0.1:<port>` or `localhost:<port>`,
and none of the headers `tailscale serve` adds: `X-Forwarded-For`, `Forwarded`, `X-Forwarded-Host`,
`Tailscale-User-Login`, `Tailscale-User-Name`), checks 1 and 2 are skipped and only `/app/v1` is served; the pages keep
their refusals. The bearer (check 3) is then the only credential, and the request acts as the device's recorded
`login`; a device unpaired meanwhile is `401 unpaired`. A request with any of those headers came through the tailnet,
whatever `Host` it names, and must pass all three checks as above. Such a device is made by `shaft web pair --local`
(after `shaft api on --local` and `shaft web on --local`); with `--json` it prints one line,
`{"ok": true, "base_url": "http://127.0.0.1:8785", "device", "secret", "name", "login": "operator@local"}`, or
`{"ok": false, "error": …}` and exit 1 when `SHAFT_WEB_LOCAL` is off. `POST /app/v1/pair` on loopback is refused:
`403 local_pair`.

- `/app/v1` reads no cookie, and the web UI's routes accept no bearer. A browser page can never reach the API with an
  ambient credential, so there is no CSRF token and no origin check. No route sends CORS headers.
- `last_seen` in `devices.json` is refreshed as the cookie refreshes it (every 5 minutes at most), so
  `shaft web status` shows the app in use. `shaft web unpair <device>` revokes it; its next request gets `401
  unpaired`.

### 1.3 Requests

- **Bodies.** `POST` bodies are JSON (`Content-Type: application/json`). Chat sends and marked PDF uploads use
  `multipart/form-data`. Photo originals use `PUT` with `image/jpeg` (§6). Meeting chunk uploads use `PUT` with
  `application/octet-stream` (§20.2).
- **Size.** Chat sends and marked PDF uploads admit `ATTACH_MAX_TOTAL + 1_000_000` bytes. The meeting chunk route
  admits 8,454,144 bytes at the HTTP gate and accepts up to 8,388,608 bytes of audio per chunk. A photo original
  admits 20 MiB. All other bodies are limited to 1,000,000 bytes.
  The server returns `413 too_large` before reading a body over its limit.
- **Names:** `<n>` is an instance name (`[A-Za-z0-9_-]+`, one of `instance_names()`), `<cid>` a web chat id
  (`web-` + 16 hex). An unknown one, or a chat of another instance: `404 not_found`.
- **Ids made by the app:**
  - `mid`, a message's id: a lowercase UUID, 1–64 of `[A-Za-z0-9_-]`. Sent again (a retry), it is not delivered twice
    while the chat it went into is still open (its last 50 ids), or once it went for the next cycle (the message log).
    A retry after that chat ended is a new message in a new chat, as the web's send is.
  - `pid`, a comment post's id: `p-` + 16 lowercase hex. Sent again, it is not stored twice.

### 1.4 Responses

- JSON, `Content-Type: application/json; charset=utf-8`, `Cache-Control: no-store`, with the web UI's security
  headers. The chat event stream, synthesized speech, file and raw document downloads, speaker clips, and Markdown transcript
  downloads use their own content types.
- **Presence:** fields are present unless marked optional or absent under a stated condition. A field with no value is `null` (or `[]`, `""`, `false` where
  the type says so). Partial feeds (§4.2) omit fields as marked there. Queue rows omit `due_at_text`
  when no unparseable due text exists. Only scheduler service rows have `drain`; API rows omit it (§15.2).
- **Status codes:** `200` for success or `201` when creating a meeting. An unchanged long-poll or conditional `GET` returns `304` with an empty body.
- **Compression:** a text answer of 1,400 bytes or more (JSON, Markdown, HTML) is gzipped for a client that sends
  `Accept-Encoding: gzip` (URLSession does, and unpacks it). A stream (§6.1) never is.

### 1.5 Errors

Every error answers `{"error": {"code": str, "message": str}}`. `message` is plain English for the screen, and says
what to do where it can; it is never empty. A few codes carry one or two more fields inside `error`, listed here.

| Status | `code` | When | Extra fields |
|---|---|---|---|
| 400 | `bad_request` | Malformed JSON or multipart, a field missing or of the wrong type, `wait` out of range, a bad `mid`, a bad push token, env, topic or platform | — |
| 400 | `bad_marks` | Invalid marked pages or page count (§6) | — |
| 401 | `unpaired` | No bearer, a malformed one, an unknown device, a wrong secret | — |
| 403 | `login` | The tailnet login is missing or not in `SHAFT_API_LOGINS` | — |
| 403 | `host` | `Host` is not in `web.allowed_hosts()` | — |
| 403 | `pair_expired` | The pairing token is unknown, used, or older than 10 minutes | — |
| 403 | `local_pair` | `POST /app/v1/pair` on loopback (§1.2): pair with `shaft web pair --local` | — |
| 403 | `local_only` | A tailnet device called a route that requires loopback, such as instance deletion (§3.3), setup (§18), or Claude sign-in (§31) | — |
| 404 | `not_found` | No such route, instance, chat, turn, attachment, document | — |
| 405 | `method` | The route exists, the method does not | — |
| 409 | `refused` | Voice mode off (§6.2), malformed comment post or thread ids, unavailable ratings, or a settings writer, service command, setup verb (§18) or action that refused the request: `web_chat.Refused`, `doc_comments.Refused`, `docs.Refused`, `voices.Refused` (§17), a feedback `ValueError`. The message says why ("it is still replying: stop the reply first") | `POST /setup/instance`: `done`, the steps already completed (§18.1) |
| 409 | `not_replying` | The stream (§6.1) with no reply running and nothing buffered after `after` | — |
| 409 | `changed` | The PDF bytes changed after the app opened them for marking (§6) | — |
| 409 | `stale` | A document save or delete with an old `sha`, or a setting save with an old `expect` | Documents: `sha`, `diff` (§10.4). Settings: `settings`, the fresh settings (§15) |
| 409 | `busy` | An API restart would interrupt a run or reply, or a server restart would interrupt a reply | — |
| 409 | `restarting` | A restart of the same service, a server restart, or a deploy is already running (§15.2) | — |
| 409 | `too_big` | A document over `docs.MAX_BYTES` (256 KB) asked for as text | — |
| 409 | `stale_version` | `seen` with a version that is no longer the feed's | `version`: str, the current one (§7.5) |
| 413 | `too_large` | The body is over the limit (§1.3) or the marked PDF exceeds the attachment limit (§6) | — |
| 500 | `internal` | Anything else that broke: `"<path> failed: <Type>: <what>"`, also in `supervisor.log` | — |
| 503 | `push_off` | Native push is not configured on the server (`apns.configured()` names what is missing) | — |
| 503 | `unavailable` | The PDF worker could not be set up or run (§6) | — |

```json
{"error": {"code": "refused", "message": "it is still replying: stop the reply first"}}
```

A refusal that only the operator's Google login can lift (a scope the login lacks, a login Google no longer takes)
adds `fix`, the steps as data; an export account that is not `ready` carries the same `fix`, and so does a Google
account on Access (§18.6) whose login lacks any scope SHAFT asks for. The apps and the web UI show it as buttons:
Google Cloud's Data Access page, Log in again (the Mac app on the server's Mac: `POST /google/<alias>/login` on
loopback only, answering `{"url"}`, Google's consent page for this Mac's browser, the server's own login waiting for
it; then `GET /google/<alias>/login` answers `{"state": "none"|"waiting"|"done"|"failed", "granted", "missing",
"error"}`; a tailnet device gets `403 local_only`; the web UI follows `/google/login` when `web` is true), and the
command to copy.

```json
{"error": {"code": "refused", "message": "Exporting to Google Docs needs Log in again. Google account 'work' lacks drive.file. …",
  "fix": {"kind": "google_scope", "alias": "work", "address": "op@example.com", "client": "work",
          "command": "shaft google login work op@example.com", "web": false, "scope": "drive.file",
          "console": "https://console.cloud.google.com/auth/scopes?project=123456789012"}}}
```

`kind` is `google_scope` (add `scope` in Data Access, then log in again; `console` is the page, `project` the client
ID's project number) or `google_login` (log in again). `address` is empty when the account is not logged in at all.
No credential is ever in it.

### 1.6 Timestamps

- The supervisor stores local times without an offset (`2026-11-03T14:02:11`). The API sends each with the server's
  UTC offset in effect at that moment, at second precision: `2026-11-03T14:02:11+01:00` (RFC 3339; a July stamp gets
  `+02:00`). `app_api.stamp` does it: `datetime.fromisoformat(ts).astimezone().isoformat(timespec="seconds")`.
- Times stored as epoch seconds (a document's `mtime`) are sent the same way.
- A missing time is `null`, never `""`.
- Chat day separators ("Today", `2026-11-02`) are not sent: the app draws them from the items' times in the device's
  own time zone. Cycles (§16) is an exception: `days[].date` and `next` are server dates in `YYYY-MM-DD` form.
- Cycles keeps raw timestamp ids in `id`, and sends stored `ts` fields as offset timestamps named `at`.
  `plan.now.since` is offset only when it contains a full date and time. A clock string such as `"12:34"` stays as given.
  Commitment `due`, work `next.at` and queue `due_at` send date-only deadlines as `YYYY-MM-DD` (including
  deadlines stored as local `23:59:59.999999`). Other values with a time receive an offset.
  Unparseable queue text goes in `due_at_text`, with `due_at: null`.

### 1.7 Keys

- Every feed item has a `key`, equal to the `data-k` the HTML feed gives the same item (§14). A key never changes
  while its item exists, so a list diffs on it.
- `k` is a turn's index in the chat's `turns` (from 0). It never shifts: the window of §4 drops turns from the front
  without renumbering.

## 2. Pairing

QR pairing is dropped: the app takes the pairing link, pasted. On the Mac the operator copies it from the terminal and
Universal Clipboard carries it to the phone or iPad.

The Mac app on the same Mac as the server pairs without a link, over loopback (§1.2): its setup (or, with an install
already there, its first launch) runs `shaft web pair --local --name <name> --json` from `~/SHAFT` and keeps the
printed `base_url`, `device` and `secret` (the bearer) in its Keychain. A loopback pairing the server no longer knows
(`401 unpaired`) is paired again once on its own. The pasted link below is its "Connect to an existing SHAFT".

1. On the Mac: `shaft web pair --name iphone-app` prints the link, as for a browser:
   `https://<mac>.<tailnet>.ts.net:8444/pair?t=<token>`. It works once, for 10 minutes.
2. The app takes the pasted link: the base URL is everything before `/pair`.
3. It posts the link (or the bare token) to the API:

### `POST /app/v1/pair`

- **Auth:** the tailnet login and the host (§1.2), no bearer.
- **Request (JSON):**

  | Field | Type | |
  |---|---|---|
  | `link` | str | the whole pasted link; or |
  | `token` | str | the token alone (one of the two is required) |
  | `platform` | str | `"ios"` (iPhone and iPad), `"macos"`, or `"android"` (the Android desk app) |

- **Response 200:**

  | Field | Type | |
  |---|---|---|
  | `device` | str | the device id (16 hex) |
  | `secret` | str | the secret: kept in the Keychain, sent as `Bearer <device>.<secret>`, never shown |
  | `name` | str | the name given to `shaft web pair --name` |
  | `login` | str | the tailnet login it was paired by |

- **Errors:** `400 bad_request` (neither `link` nor `token`, or a bad `platform`); `403 pair_expired`; `403
  local_pair` on loopback (§1.2).
- **Effect:** the device is a paired device in `devices.json` (with `"platform"`), as a browser is: `shaft web status`
  lists it, `shaft web unpair` revokes it.

```json
// POST /app/v1/pair  {"link": "https://mac.tail1234.ts.net:8444/pair?t=Zq3…", "platform": "ios"}
{"device": "8c1f4e2a9b07d3e5", "secret": "kP0v…", "name": "iphone-app", "login": "operator@example.com"}
```

### `POST /app/v1/unpair`

This device unpairs itself (the PWA's "Unpair this browser"). Its APNs token and web subscription go with
it. Shared read marks remain. Request `{}`. Response 200 `{"said": "This device is unpaired."}`. The bearer stops working at once.

## 3. The chat list

### `GET /app/v1/instances`

The rail has one row per instance in the operator's saved order (`supervisor.order.instances`). New instances go last. An instance
the operator paused on its own (`.supervisor/paused-<name>`) has no row: it is listed under `paused` instead, and the
app offers Resume from Settings. Pause-all hides nothing.

- **Auth:** §1.2.
- **Conditional:** the response carries an `ETag`; with a matching `If-None-Match` the answer is `304`. The app polls
  it every four seconds while on screen. The Mac polls every 15 seconds while its main window is off screen to
  keep the Dock badge current, and refreshes as soon as the window is shown again.
- **Response 200:**

  | Field | Type | |
  |---|---|---|
  | `instances` | list | the rows below |
  | `instances_rev` | int | saved instance order revision |
  | `badge` | int | listed instances with something the operator has not seen (`web_seen.badge`, §12) |
  | `paused` | list | instances paused on their own, in the saved order: `{"name": str, "since": str \| null}` (§1.6 stamp of the pause flag; absent from an older server) |
  | `sidebar_pins` | list | artifacts (§10.9) and documents (§10.5.2) pinned to the sidebar, the last pinned first |
  | `pins` | list | the artifacts of `sidebar_pins` alone, `{"instance", "slug", "title", "version"}`, for apps before document pins (absent from a server before pins) |
  | `approvals` | object | `{pending, by_instance}`. Counts proposals awaiting a decision before expiry. `by_instance` maps instance names to nonzero pending counts. Reading the counts does not lock or change the approval journal. |
  | `waiting` | object | `{count, by_instance}` for the Work badge from [Waiting for you](#241-waiting-for-you). Counts items instances wait on, including those from individually paused instances. Reminders and meetings have separate counts. |
  | `reminders` | object | `{due, open, undated_open, kept, enabled}`. `due` counts active reminders at or past their fire time. `open` counts active reminders with a fire time. `undated_open` counts active reminders without one. `kept` counts every reminder the server still keeps, including those finished in the last 30 days. `enabled` is true when at least one instance has the Reminders grant. The apps show Reminders when `enabled` or `kept` is set. |
  | `meetings` | object | `{processing, unfiled, waiting}`. `processing` counts meetings queued for or in transcription. `unfiled` counts ready meetings without an account. `waiting` counts ready meetings that need an account or voices named (§24.1). The apps mark the Meetings row with a spinner and the waiting count. |
  | `archive` | bool | true: the server has the document archive (§10.15), and the sidebar shows its row (absent from an older server) |

  The entries of `sidebar_pins` are `{"kind": "artifact", "instance", "slug", "title", "version", "changed"}` or
  `{"kind": "document", "instance", "path", "title", "version", "changed"}` (a document's title is the operator's name, else its file
  name, and its version is its SHA-256). The shared new mark is `changed` (§10.13). Only pins of listed instances
  that exist now are included. On a server before document pins,
  read `pins` instead.

  Each row:

  | Field | Type | |
  |---|---|---|
  | `name` | str | |
  | `state` | str | what it is doing, as the web header says it: `"idle"`, `"in a cycle"`, `"sleeping"`, `"paused by you"`, `"in conversation"`, … `"?"` when unknown |
  | `since` | str | display text for how long (`dashboard.instance_state`), `""` when none |
  | `busy_note` | str or null | what a message does now, when it is busy and not replying ("If you write now, example pauses the cycle to answer you, then picks it back up."); null when idle or replying |
  | `model` | str | its model, as the header's facts show it |
  | `usd_today` | number | cloud spend today, 0 when none |
  | `brief` | object | the header's one-sentence answers (`cycles.brief`): `now` (str or null: the goal of the cycle running, only while `"in a cycle"`), `last` (null or `{goal, at, claim}`: the newest finished cycle, `goal` "No goal stated" when it named none, `claim` its own `"yes"`/`"partial"`/`"no"` or null), `next` (str or null: the next action the newest cycle that named one said it would take). Absent from a server before v0.94.0 |
  | `line` | str | the rail's last line: `"you: …"` for the operator's own, the instance's first line otherwise; "(a file)" or "(a map)" for a reply with only files or maps; at most 80 characters plus "…" when cut; `""` when none (`web_chat.summary`) |
  | `last` | timestamp or null | when it last answered or sent the operator a message |
  | `threads` | int | number of open threads |
  | `threads_rev` | str | short hash of ordered thread ids, titles, lifecycle states and the saved order revision |
  | `replying` | bool | a reply is running in any open thread |
  | `unread` | bool | any thread or Main has something the operator has not seen (§12) |
  | `unread_main` | bool | Main only, the `from` conversation |
  | `unread_threads` | int | number of unread threads |
  | `next_cycle` | str | what Next cycle does now (`autonomy.next_cycle`): the composer's Next cycle hint; `""` when it cannot be read |
  | `voice_mode` | str | `"on"`: offer voice for this instance (the chat's Talk button, §6.1); `"off"` otherwise, also when its `config.env` has no `VOICE_MODE` or anything but `on` (`opconfig.voice_mode`) |

```json
{
  "instances": [
    {"name": "example", "state": "in a cycle", "since": "14:01", "model": "cloud claude-sonnet-5",
     "busy_note": "If you write now, example pauses the cycle to answer you, then picks it back up.", "usd_today": 0.42,
     "line": "Merged the ledger fix; the nightly report is in notes/docs/ledger.md.",
     "last": "2026-11-03T14:06:40+01:00", "replying": false, "threads": 1, "unread": true,
     "next_cycle": "a cycle is running and read its inbox when it began: this starts the next one once it ends",
     "voice_mode": "on"},
    {"name": "example2", "state": "idle", "since": "", "model": "qwen3.6-35b", "busy_note": null, "usd_today": 0,
     "line": "you: thanks", "last": "2026-11-02T22:10:05+01:00", "replying": false, "threads": 1, "unread": false,
     "next_cycle": "for example2's next cycle, which this starts now", "voice_mode": "off"}
  ],
  "badge": 1
}
```

### `GET /app/v1/heartbeat`

Returns `{"instances": [...]}` in the same order and with the same visible names as `GET /app/v1/instances`.
The route uses the same paired bearer and supports `ETag` and `If-None-Match`. Older servers return 404.

Each row contains these fields:

| Field | Value |
|---|---|
| `name` | Instance name |
| `last_cycle` | End of the newest live cycle, as a timestamp (§1.6), or null |
| `cycles_24h` | Number of live cycles that ended in the last 24 hours |
| `interval_s` | Median gap in seconds between consecutive starts of those cycles, rounded to the nearest second. Uses the end timestamp when the start is unavailable. Null with fewer than two cycles. |
| `windows` | Three rows with `hours` of 1, 24 and 168 and integer `input_tokens`, `cached_tokens` and `output_tokens`. The windows roll at local minute precision. Input counts the whole prompt, including cached tokens. Each row also has `sources`: the same three counts per source (`conversation`, `autonomous`, `unattributed`, in that order, as in §15.3), leaving out a source with nothing. |
| `hourly` | 24 rows with `hour` (`YYYY-MM-DDTHH`, local time), `input_tokens` and `output_tokens`. Oldest first, ending at the current local hour. |
| `plan` | The latest allowance for the instance's Codex or Claude Code model plan, or null. |

Empty token windows and hours have zero totals. If an episode log cannot be read, the server logs the error and returns
null, zero and null for that instance's cycle fields.

`plan` has a `provider` label (for example, `"Codex"`) and a `windows` array, shortest first. Each window contains
`name` (for example, `"5 hours"`), `window_mins` (integer or null), `used_percent` (number), and `resets_at`
(Unix seconds or null). `plan` is null for other model providers or when the allowance is unavailable, has an error
or note, or has no windows. The payload omits `elapsed_percent`, `expired`, and `as_of` to keep the ETag stable
between polls with the same data. Clients treat a window with a reset time at or before the current time as expired.

### 3.1 `GET /app/v1/threads/<n>`

Returns `{"threads": [...], "from": {"line": str, "last": timestamp or null, "unread": bool, "state": str,
"waiting": str or null, "failed": bool}}`. Main's `state` and `waiting` describe its own conversation, like a topic's (`idle` before its first message).
The response also has `threads_rev`, the same string returned in the instance row. It changes on creation,
rename, kind, close, state changes including waiting, failed outcomes, pins, a thread's `updated` (so its row's time and
place), its calendar event (when it moves, is cancelled, or ends, which moves its row), its Co-work day, and custom group changes
(including empty groups). It stays stable otherwise.
Threads are the open conversations, pinned first (the last pinned on top), then the threads of upcoming calendar
events by start, then by `updated`, newest first, or in the operator's hand order once he moved one (§3.2). The list's
`order` is `"hand"` then, `"updated"` otherwise (absent from a server before hand order). The response also has
`groups: [{id, name, context}]` in display order, an empty list when there are no custom groups (§3.2). The flat thread list
contains each visible open thread once. Each row has:

| Field | Type | Meaning |
|---|---|---|
| `id` | str | The chat id used by feed and action routes |
| `title` | str | The chosen title, or first-message title |
| `group_id` | str or null | The custom group the thread belongs to (§3.2); null when ungrouped or the group is gone |
| `cowork` | str, optional | The Co-work day in `YYYY-MM-DD` form. Only present on Co-work threads. |
| `kind` | str | `"meeting"` (a calendar event's thread, with `event`), `"reminder"` (a reminder's thread, `reminder_threads.thread_ids`), or `"topic"` (any other thread); absent from a server before thread kinds |
| `created` | timestamp or null | When the thread opened |
| `last` | timestamp or null | Newest instance item in this thread's feed |
| `line` | str | First line of the newest text, file or map item, at most 80 characters. "(a file)" for files without text, or "(a map)" for maps without text or files. |
| `state` | str | `idle` or `replying` |
| `waiting` | str or null | The running reply's waiting text |
| `failed` | bool | The last assistant turn has a failure note, excluding stopped and retried replies |
| `unread` | bool | The operator has unseen instance items in this feed |
| `empty` | bool | Nothing is in it yet: archiving it ends no conversation, so the apps archive it without asking |
| `pinned` | bool | Pinned to the top of the instance's threads, for every device (§3.2) |
| `movable` | bool | It can be moved by hand: neither pinned nor of an upcoming event (§3.2); absent from a server before hand order |
| `updated` | timestamp | When it last moved: its newest turn either side, message routed to it, clear or creation |
| `artifact` | str or null | An artifact's own thread (§10.6): the artifact's slug; null for any other thread and absent from a server before artifact threads. A device that has no artifact remembered for the thread opens this one beside it |
| `event` | object or null | A calendar event's thread (event threads, [integrations](integrations.md#event-threads)): `{start, end, cancelled, link}`, timestamps, `link` the event's video link or null; null for any other thread and absent from a server before event threads. Upcoming while not cancelled and `end` is ahead |

**Auto-archive.** Meeting and reminder threads archive themselves once finished and quiet, moving to Archived threads (§5) with `why` set to `"meeting"` or `"reminder"` so they remain readable and reopenable:

- **Meeting** (`event_threads._tidy`): an untouched thread archives `SHAFT_EVENT_THREADS_KEEP_H` hours (default `12`) after the event ends. A thread the operator wrote in archives once the event is over (`_over`) and the thread has been quiet (`web_chat.updated`) for `SHAFT_EVENT_THREADS_ARCHIVE_DAYS` days (default `7`).
- **Reminder** (`reminder_threads._tidy`) threads archive `SHAFT_REMINDER_THREADS_KEEP_H` hours (default `12`) after the reminder finishes or goes missing, or after the thread opens if that is later. A thread the operator wrote in also waits for that many quiet hours (`web_chat.updated`).
- Pinned threads, threads not in `idle` state, and threads with queued messages never auto-archive. Archiving uses `web_chat.end`. Reopened threads are remembered and never auto-archive again.

The `from` object represents Main and uses the same preview, unread, and failed rules. Lifecycle `state` remains unchanged. Unknown instances return `404 not_found`.

### Pending next-cycle notes: `GET /app/v1/notes/<n>`

Returns `{"notes": [...]}` from `supervisor.web_chat.pending_notes`, across the full instance history.
Only operator BACKGROUND rows addressed to the instance, unread and not cancelled, are included.
Each note has these fields:

| Field | Type | Meaning |
|---|---|---|
| `file` | str | Inbox filename used for cancellation |
| `mid` | str or null | Original message id, when present |
| `text` | str | Shown text, falling back to the stored text |
| `ts` | timestamp or null | Offset timestamp, like other app API times |
| `cid` | str | Open topic id, otherwise `from` for Main, including ended topics |
| `title` | str | Topic title or instance name |
| `cancellable` | bool | The note can be taken back, subject to a fresh cancellation check |
| `reason` | str or null | Why Cancel is unavailable |

Notes with delivery side effects cannot be taken back. A running reply or cycle also makes Cancel unavailable.
Cancellation uses the existing `POST /app/v1/chat/<n>/uncycle` with `mid` or `file`.
The web uses `POST /chat/<n>/uncycle` with the same identifiers and CSRF protection.
A run that begins after the read can refuse cancellation. Clients retain the note and show the refusal.
Unknown instances return `404 not_found`.

### 3.2 Pins and order

- `POST /app/v1/threads/<n>/pin`: JSON `{"id": str, "pinned": bool}` (`pinned` defaults to true).
- `POST /app/v1/threads/<n>/move`: JSON `{"id": str, "after": str or null}`.
- `POST /app/v1/threads/<n>/sort`: JSON `{}`.
- `POST /app/v1/instances/move`: JSON `{"name": str, "after": str or null}`.

All require the paired bearer from §1.2. `GET /app/v1/threads/<n>` lists the pinned threads first, the last pinned
on top, then the threads of upcoming calendar events (`event`, not cancelled, not over) by start, then the others by
`updated` (when the thread last moved: its newest turn either side, message routed to it,
clear or creation), newest first; each row carries `pinned`, `movable` and `updated`. A move puts a movable thread right
below `after` (null, or a pinned or event thread, puts it on top of the movable ones). The first move records the
movable threads' order as shown, in `.supervisor/web/thread-order/<n>.json`; from then on threads it does not record
(new ones, past events, ones never recorded and since unpinned) come on top by `updated` and the others keep their
places, whatever activity follows; a thread pinned meanwhile keeps its recorded place for when it is unpinned. A move
that changes nothing writes nothing (and so never switches the list to hand order). `sort` forgets the hand order: the
movable threads follow `updated` again. Both answer the threads; moving a pinned or upcoming event's thread, or below
a thread that is not open, returns `409 refused`, an unknown or closed thread `404 not_found`. The pins
are one list per instance for every device, in `.supervisor/web/thread-pins/<n>.json` (`supervisor.order`). A pin
answers the threads as `GET /app/v1/threads/<n>` does; pinning or unpinning twice changes nothing. Pinning an unknown
or ended thread returns `404 not_found` (unpinning one is a no-op); `"from"` and a `pinned` that is not a boolean
return `400 bad_request`. Pins of
closed threads are dropped on the next write.

The instance move answers `{"rev": int, "ids": [str, ...]}`, the authoritative order of all current instances.
`after: null` moves to the top, as does a missing anchor. A self-anchor leaves the revision unchanged. Moves apply
to the latest saved order, so sequential moves from two devices both apply. Unknown instances return `409 refused`.
Removed instances are ignored on reads and pruned on the next write.
Clients discard order responses older than a revision they already hold. After an ambiguous network failure,
refetch the order. `rev` is the saved order counter; `threads_rev` is a content hash, not a counter.

#### Custom groups

Each route requires the paired bearer and answers the threads as §3.1 does.

| POST route | JSON body |
|---|---|
| `/app/v1/threads/<n>/groups/create` | `{"name": str, "cid"?: str}` |
| `/app/v1/threads/<n>/groups/rename` | `{"id": str, "name": str}` |
| `/app/v1/threads/<n>/groups/move` | `{"id": str, "after": str or null}` |
| `/app/v1/threads/<n>/groups/delete` | `{"id": str}` |
| `/app/v1/threads/<n>/groups/assign` | `{"cid": str, "group_id": str or null}` |

Create also returns `group: {id, name}`, appends the group, and assigns the optional thread in the same write.
Group names have 1–60 characters after whitespace is collapsed and trimmed, and must be valid UTF-8 without control
characters. Names are unique within each instance
using NFC and casefold comparison. Main, Pinned, Topics, Meetings, Reminders, Older, Archive, Archived and
Archived threads are reserved under that comparison. Move puts a group below `after` (null moves it to the top).
Assign replaces any previous membership. Null removes membership. Main cannot be assigned.
An archived thread can be assigned and retains membership when archived or reopened. Deleting a group
removes all its memberships and leaves every thread intact. Recreating the name creates a new group id.
A change applies to the latest saved data. A no-op keeps the revision unchanged.

An unknown, hidden or foreign thread, Main, or an unknown group to rename, move or delete returns
`404 not_found`. Invalid or duplicate names, a missing destination group or a missing move anchor return
`409 refused`. Malformed fields return `400 bad_request`.

Groups appear after Pinned and before Topics. The order within each group follows the flat thread list.
Grouped topics leave Topics and Older. Meetings, reminders and pinned threads also appear in their automatic
sections. All appearances refer to the same thread id and read state. A group's unread count is the number of
its unread threads, hidden at zero. Instance totals count each thread once. Assigning leaves kind, pin,
last update and hand order intact. Group folding is local to the device and has no effect on read state.
Selecting a grouped thread unfolds its group. Clients hide group commands if `groups` is absent, restore the
previous list on refusal, show the error and fetch the list again.

Even one custom group makes the app show section headers. Under Settings → Appearance → Sidebar sections,
the operator can hide Topics, Meetings and Reminders on this device. Threads of a hidden section appear under
Other threads if ungrouped, or only in their custom group if grouped. Pinned and Older keep their sections.
The Thread list choice on the same device defaults to Groups. Latest message combines the sections into
one list, with pins in the server's order and the rest by `updated`, falling back to `last` then `created`,
newest first. Ties keep the server's order. Group headers, folding, moving threads and group commands are
absent in this view. The server's hand order and group membership stay intact. The instance row's menu also
has Sort by Latest Message. The web lists ungrouped threads under Other threads below the custom groups.
In either app style, Show Co-work in the sidebar puts today's Co-work rows right after Unread for the
device's local day. If there are none for today, the app offers one row once it has loaded a thread list.
Tapping it calls the Co-work endpoint (§7.7a). The app API lists open Co-work threads even while empty.
Empty Co-work threads stay out of the regular thread lists and search, and contribute no unread count.

#### Group context

Each group has a `context` field, null when empty, or
`{instructions: bool, sources: int, unavailable: int, decisions: int, people: int, questions: int, proposals: int}`.
A group with only replaced decisions or proposals also has a context.
Clients hide context commands if the field is absent. `threads_rev` changes on context edits and changes in the
count of unavailable sources.

`GET /app/v1/threads/<n>/groups/<gid>/context` returns
`{group: {id, name}, rev, instructions, sources, decisions, people, questions, replaced, proposals}`.
Instructions are up to 8000 characters. Up to 30 sources each have `{id, kind, ref, title, added, available, why}`.
References are up to 2000 characters. The server checks availability on each read. Links are always considered
available and are never checked over
the network. Titles are one line, up to 200 characters. Up to 50 decisions each have
`{id, text, confirmed, from, answers}`, where `from` is null or `{cid, title}` and text is up to 1000 characters.
`answers` is the text of the question the decision answered, or null. Only current decisions are in this list.
All four new lists are present, including when empty.

Up to 50 people each have `{id, name, note, added, from}`. Names are one line, up to 200 characters, and unique
under NFC normalization, case folding and collapsed spaces. Notes may be empty and are up to 500 characters.
Up to 50 open questions each have `{id, text, asked, from}`, with text up to 1000 characters.
Up to 200 replaced decisions have the same fields as a decision plus `replaced` (the time of replacement) and
`by` (the newer decision's id). Up to 20 waiting proposals each have
`{id, kind, text, name, about, proposed, from}`. Kind is `decision`, `question` or `person`.
For a person, text is the note and name is the person's name. For other kinds, name is empty.
About is null or, for a decision, the id of the decision to replace or open question to answer.
All dates carry the server's UTC offset.

Each POST under `/app/v1/threads/<n>/groups/<gid>/context/` returns the same object as GET.

| Operation | Body |
|---|---|
| `instructions` | `{text, rev}` |
| `source` | `{kind, ref, title?}` |
| `source-remove` | `{id}` |
| `decision` | `{text, cid?, about?}` |
| `decision-edit` | `{id, text}` |
| `decision-remove` | `{id}` |
| `person` | `{name, note?, cid?}` |
| `person-edit` | `{id, name, note?}` |
| `person-remove` | `{id}` |
| `question` | `{text, cid?}` |
| `question-edit` | `{id, text}` |
| `question-remove` | `{id}` |
| `replaced-remove` | `{id}` |
| `proposal-accept` | `{id, text?, name?}` |
| `proposal-dismiss` | `{id}` |
| `file` | Multipart form with one file, using the chat upload limits |

A decision with `about` replaces a current decision or answers an open question in one write.
Replacing moves the old decision to the history and does not increase the number of current decisions.
When the history is full, remove an old replaced decision first. Answering removes the question and records its
text in `answers`. Removing a current decision leaves its history intact. Omitting a person's note clears it.

Accepting a proposal creates the entry with any supplied edits, keeps its origin and dates it at acceptance.
If the referenced decision or question has disappeared, acceptance adds a decision without replacing or answering
anything. Dismissing removes the proposal. The server remembers the last 30 dismissed comparison keys and refuses
a matching proposal. Proposals are never included in the automatic group context.

Source kinds are `document` (path in notes/docs), `artifact` (slug), `shared` (shared/<label>/<path>),
`link` (HTTP or HTTPS URL without credentials), and `file` (created by the upload route).
A source grants no access. Deleting a group deletes its context and leaves its source files intact.
An unknown group or item returns `404 not_found`. A stale instruction revision returns `409 stale`
with the current `rev` in the error object. Refused changes return `409 refused`, malformed fields `400 bad_request`.

### 3.3 `POST /app/v1/instances/<n>/delete`

Requires a paired bearer on loopback. A tailnet request for a known instance returns `403 local_only`.
An unknown instance returns `404 not_found`. The JSON body is `{"confirm": "<n>"}`, with the
instance name the operator typed, and optionally `unsaved` (below). Any other body returns `400 bad_request` with
"Type the instance's name to delete it."

When the document archive (§10.15) keeps documents of the instance and others would be lost, or are not up to date there,
nothing is stopped or deleted and the server returns `409 unsaved_documents`. Its error object also has
`documents` (`[{path, why}]`, every one of them) and `token`. Show the list; on a second, explicit confirmation send
the same body with `unsaved` set to that token. It agrees to that list only: if the list changed meanwhile, the answer is
`409 unsaved_documents` again, with the new one. The message tells the operator of an app that cannot show the list to
update it and try again.

The server runs `shaft kill <n> --wait 120` to pause the instance and stop its work, then runs
`shaft delete <n> --yes`. If either command fails, the server returns `409 refused` with the command's last
output line or its timeout message. After a refused delete the instance is paused only if it was before. Deletion always
keeps an archive with `RESTORE.md` inside.

Success returns `200` with `{"deleted": "<n>", "archive": str or null}`. `archive` is the archive's path relative to the
project (`.supervisor/deleted/<n>-<stamp>.tar.gz`, with a suffix such as `-2` before `.tar.gz` on a name collision).
It is null when the verb's last line gives no archive path. The next `GET /app/v1/instances` omits the deleted
instance. The Mac app's Settings → Instances sends it through its
loopback client after the operator types the name.

## 4. The feed

### `GET /app/v1/chat/<n>` — the current chat

### `GET /app/v1/chat/<n>/<cid>` — a selected thread

The current chat is the one the instance's own page shows (`web_chat.shown`): Main, the instance's own conversation
(`chat` is null until its first message). `<cid>` names any chat of `<n>`; an ended one is read-only
(`archived: true`), an open thread reads as the current chat does. A cleared chat (§7.4) keeps its record.

- **Auth:** §1.2.
- **Query:**

  | Param | Type | |
  |---|---|---|
  | `since` | str | the `version` the app has (§4.3) |
  | `live` | str | the `live` revision the app has (`live=` when it is `""`). Send both, from the same response, or neither (`400`) |
  | `wait` | int | 0–25: how long to hold the request for a change (long-poll). Default 0. Out of range: `400` |
  | `all` | `1` | the full feed instead of the last 80 turns in a topic or items in Main (the HTML's "Show the N earlier messages") |
  | `at` | int | the device's clock in Unix ms when it sent the request (watching, below) |
  | `watch` | `0` or `1` | default 1: the chat is on screen. 0 while a sheet covers it (documents on iPhone) |

- **The long-poll:**
  - With no `since`, or `since`/`live` differing from the feed's, it answers at once.
  - Else it holds the request up to `wait` seconds, looking every 0.5 s, and answers within 0.5 s of either revision
    moving. Nothing moved: `304`, empty body. The app asks again at once.
  - The app's request timeout must exceed `wait` (URLSession's default 60 s does).
- **Watching:** a request for an open thread, with or without an explicit cid, marks this device as having that thread on screen unless
  `watch=0` is supplied (`web_chat.watching(name, device, at, cid=cid)`), and refreshes it every 2 s while held only if `at` is supplied.
  Without `at`, it marks watching initially but does not refresh it while held. A watching
  device gets no push for that chat (`web_chat.watchers`, `WATCH_S` 6 s). `watch=0` unmarks it, as the web's covering
  sheet does. `at` orders it against `away` (§7.6): a poll sent before the app went away does not mark it again.
- **Response 200:** a full feed (§4.2), or a partial one when only `live` moved.
- **Errors:** `400 bad_request`, `404 not_found`.

### 4.1 Window

- Without `all=1`, Main holds the last 80 feed items and a topic holds its last 80 turns and the items that follow them.
  The app uses `earlier` for "Show the N earlier messages", which asks again with `all=1` and keeps it on later polls.
- Messages the instance sent (§4.4 `sent`) and Next-cycle messages (`later`) older than the first turn shown are left
  out with them.
- A cleared chat (§7.4) starts at its last clear instead: a `cleared` item, then at most 80 items after it; `earlier`
  counts every item left out, and `all=1` returns them all, a `cleared` item where each clear was.
- The window changes `items` only: `version`, `live` and `mids` are computed over the whole chat; `last` over what
  came after its last clear.

### 4.2 Response

| Field | Type | |
|---|---|---|
| `instance` | str | `<n>` |
| `partial` | bool | true: only `live` moved since the app's `since`/`live`. The fields marked † are then **absent**: keep the ones you have |
| `version` | str | 16 hex, then `.` and `mail_access` when there is one: the revision of everything but the running reply's activity and answer (§4.3). Opaque to a client; `seen` (§7.5) compares the first part alone |
| `live` | str | 16 hex, or `""` with no reply running: the revision of that activity and answer |
| `reply` | object or null | the reply running now (§4.6); null when none |
| `chat` † | object or null | `{id, title, state, created, ended, cleared, forked, model?, model_once?}` below; null when no chat is shown |
| `archived` † | bool | a past chat (`<cid>` of an ended chat): read-only, nothing in it acts on the current chat |
| `earlier` † | int | turns left out of a topic or items left out of Main or a cleared chat (§4.1). 0 with `all=1` or a short chat |
| `items` † | list | the conversation in time order (§4.4) |
| `cards` † | list | active pinned cards in creation order, then up to ten closed cards, most recently closed first |
| `queued` † | list | messages queued for after the reply (§4.7) |
| `pending_feedback` † | list | thumbs down waiting for the operator's next message (§4.8) |
| `pending_edits` † | list of str | documents the operator changed that the instance hears of with the next message (`notes/docs/`-relative paths) |
| `mids` † | list of str | every `mid` this chat holds (sent turns, queued ones, Next-cycle messages over its span): an outbox copy whose `mid` is here has arrived |
| `last` † | timestamp or null | the newest item from the instance (an answer or a message it sent): what unread compares (§12); in a cleared chat, since its last clear |
| `can_stop` † | bool | a reply runs and this is not an archived chat |
| `can_end` † | bool | a topic is open, idle and has turns. Always false for Main |
| `can_reopen` † | bool | the chat is an archived topic (`state` `"ended"`, not Main); reopen with §7.3a |
| `can_clear` † | bool | the chat (Main or an open thread) is idle and has an active card or something was said since its last clear (§7.4) |
| `mail_access` † | str, or absent | changes when the mail the instance may read changes; absent when it reads none. A client then drops every email preview it holds for the instance and asks again |

`chat`:

| Field | Type | |
|---|---|---|
| `id` | str | `web-…` |
| `title` | str | the instance name for Main. For a topic, the explicit title, else the first line of the operator's first message, else `"New thread"`; at most 80 characters |
| `state` | str | `"idle"`, `"replying"` or `"ended"` |
| `created` | timestamp | |
| `ended` | timestamp or null | |
| `cleared` | timestamp or null | its last clear (§7.4), null when never cleared |
| `forked` | object or null | the source message of a fork (§7.7) as `{cid, title, key, by, text}`. `cid` is the source thread id or `"from"` for Main. `title` is the source's current title, or its title at fork time if the source is gone. `by` is `"operator"` or `"instance"`. `key` and `text` are saved at fork time. |
| `model` | object | optional: `{model, name, effort}` (`effort` str or null) when the operator picked a model for this conversation (§7.11). Absent when the instance's own model answers |
| `model_once` | object | optional: `{model, name, effort, once: true}` when the operator picked a model for the next message only (§7.11). Absent otherwise |

With `chat` null (no Main yet), `items` holds only what the instance sent (as the HTML's empty chat does), and the
app shows "Chat with <n>".

`cards[]` entries have these fields in both Main and thread feeds.

| Field | Type | Meaning |
|---|---|---|
| `id` | str | card ID within this conversation |
| `title`, `body` | str | one-line title and Markdown body |
| `open` | str | path under `notes/artifacts/` or `notes/docs/`, or `""` |
| `rev` | int | card revision, starting at 1 |
| `state` | str | `"active"` or `"closed"` |
| `created`, `updated` | timestamp | creation and last change (§1.6) |
| `closed_at` | timestamp or null | when the card was closed |
| `closed_by` | str or null | `"operator"`, `"instance"`, or `"clear"` |

### 4.3 Revisions

- `version` hashes (SHA-256, first 16 hex) the canonical JSON (sorted keys) of the whole feed model without
  `reply.activity`, `reply.answer` and `reply.said`, over every turn whatever the window. It moves with anything the feed shows: a
  turn, a sent or Next-cycle message (and its `read`), a read receipt, a rating, a queued message, the reply starting or ending.
- `live` hashes `reply.activity`, `reply.answer` and `reply.said`; `""` when no reply runs.
- The HTML's ETags cannot stand in for either: they hash rendered bytes and leave the activity to
  `/fragment/chat/<n>/live`.

### 4.4 Items

Each item has `key` and `type`; items are in time order (by `ts`, ties in the order turns, sent messages, the ended
line, as the HTML sorts them). The conversation's own turns always keep the order they were written in, even when the
Mac's clock was set back between them; the other items go among them by time.

**`user`**: a message from the operator (key `u<k>`).

| Field | Type | |
|---|---|---|
| `k` | int | the turn's index |
| `ts` | timestamp | |
| `text` | str | what the operator wrote (`shown`), `""` for a turn that is only a comment or a document edit. Not Markdown: lines starting `> ` are a quote block, a fenced code block (```) is code, the rest is plain text with its line breaks (`web_views._my_text`) |
| `mid` | str or null | its message id |
| `page` | object | absent unless an artifact's page wrote `text` and the operator sent it (§10.8.1a): `{slug, title}`. The app says so on the message |
| `interjected` | bool | sent while a reply ran ("· during its reply") |
| `via` | str or null | `"voice"`: spoken and transcribed on the device (sent with `voice=1`, §6; the HTML says "· spoken"), so it may hold recognition errors; null: typed |
| `attachments` | list | files sent with it: `{name, bytes, image, text, url}` (below) |
| `edits` | list of str | documents edited with it ("✎ edited <path>": opens the document) |
| `deleted` | list of str | documents deleted with it ("🗑 deleted <path>": nothing to open) |
| `comments` | list | document comments it carried, `{id, doc}` ("💬 c3": opens that thread) |
| `feedback` | list of str | rating ids of thumbs down that went with it ("👎 feedback") |

**`assistant`**: the instance's answer (key `a<k>`).

Rendering accepts `•` bullets and expands a line of at least three points, `Lead: a · b · c`,
into its lead and a bullet list. A numbered line interrupts a paragraph when it starts at 1
or follows the last numbered item outside code. Written starting numbers are preserved.
Native apps normalize this only for drawing; Copy and Reply keep the source.

| Field | Type | |
|---|---|---|
| `k` | int | |
| `ts` | timestamp | |
| `content` | str | the answer, Markdown (GFM). `""` with no answer: with `failure` null the app shows "(no answer)" |
| `delivery` | str | optional for a completed spoken Co-work reply (§7.7a): `"done"`, `"voice"` or `"note"` |
| `aloud` | str | optional for a spoken Co-work reply. When present, use this text for speech and `content` for display. `""`: say nothing (the reply failed or was stopped while it wrote only a note) |
| `activity` | list of str | what it did during the reply ("what it did (n)"), oldest first, at most 200 |
| `model` | object | optional: `{model, name, effort, once?, fallback?}` when this reply ran on a picked model (`chatmodel.shown`). `name` is the display name, `effort` is the chosen effort or null, `once` is `true` for a one-message pick, and `fallback` is the display name of the model that answered when the picked plan channel was unavailable. Absent when the instance answered on its own model |
| `timing` | object | where the reply's time went, when the API measured it (absent on older answers): `whole` ("2m 01s", from the send to the saved answer) and `lines`, its phases longest first ("1m 10s model, 9 calls, first token 3.2s"), shown as they are under "⏱ <whole>", collapsed; also the numbers they come from (`total_s`, `waited_s`, `waited`, `startup_s`, `prompt_s`, `memory_s`, `model_s`, `model_calls`, `first_token_s`, `first_token_median_s`, `tools_s`, `tools`, `finish_s`, `other_s`, `web_s`) |
| `closes_talk` | bool | optional, true when the reply was a goodbye that ends Talk (§6.1). The Apple Watch reads its replies here |
| `spoken` | object | optional, when interrupted aloud (§6.5): `{chars, exact, why, line}`. `chars` is the offset in `content` where speech stopped, or null when unknown. `exact` is true between sentences, false within one. `line` is a short description to show under the answer |
| `incomplete` | bool | a partial answer that then failed (content and a failure both) |
| `failure` | object or null | why it failed and how to recover (below); null for a reply that ended normally |
| `docs` | list | documents its own tool calls created or changed: `{path, created}` (`created` false: changed); never what another thread or the operator wrote while it ran. In an archived chat a card opens the current document ("Open in the current chat to edit or comment") |
| `artifacts` | list | artifacts its own tool calls created or changed, each `{slug, title, created}`. Empty when none |
| `answered` | list | comment threads it answered: `{id, doc}` ("💬 answered c3") |
| `opened` | list | comment threads it opened: `{id, doc}` ("💬 opened c4") |
| `rating` | object or null | the operator's thumb on it (§4.5) |
| `last` | bool | the chat's last answer (the HTML keeps its Copy in view) |

`failure`:

| Field | Type | |
|---|---|---|
| `kind` | str | `"stopped"`, `"connection"`, `"service"`, `"model"`, `"interrupted"` or `"unknown"` |
| `why` | str | "You stopped this reply." / "The connection to the instance failed." / "The service could not finish the reply." / "The model could not finish the reply." / "The reply was interrupted before it finished." / "The reply failed." |
| `action` | str or null | "No external actions ran: Retry sends it again." or "Actions may already have run. Check Activity and Services before you retry." (or "… before sending again." with no retry); null when stopped |
| `detail` | str | the raw note, for "Technical details" |
| `retry` | object or null | null: no Retry (stopped, nothing to send again, or an archived chat) |
| `retry.text` | str | the message to send again |
| `retry.retry_of` | int or null | `k`: send it with `retry_of` (§6) and the failed try folds into one line. Null: it is sent as a new message, the failed try kept |
| `retry.confirm` | str or null | ask this first ("Actions may already have run. Send it again anyway?"); null: one tap |
| `links` | list | `{label, url}` to check before retrying: `Activity` (`/i/<n>/activity`) and `Services` (`/services`), web UI paths (open them in the browser at the base URL); `[]` when stopped or when the retry is safe |

**`retried`**: a try that failed and was sent again by Retry (key `a<k>`): "The first try failed and was sent again
(14:03)." Fields: `k`, `ts`. The messages it answered are not items: Retry sent them again as one.

A new instance's Main opens with a request from setup that no feed shows (a hidden turn: no item, excerpt, title or
`mids` entry), so its first item is the instance's welcome. When that reply fails, `retry.text` is
"Ask for the welcome again": sent back as any Retry (§6), it asks for the welcome again, still hidden, never as a
message of the operator's. Its `retry_of` is always `k`: the re-ask is known by it, and the same words sent without it
are an ordinary message. As any Retry, it is one tap folding the failed try (`confirm` null) only when nothing ran;
else `confirm` is set (ask first) and the failed try is kept.

**`sent`**: a message or question the instance sent the operator (`send_message`) over the chat's span (key
`s<file>`).

| Field | Type | |
|---|---|---|
| `file` | str | its file name in the message log: rating target, `/messages/<file>` in the web UI |
| `ts` | timestamp | |
| `kind` | str | `"message"` or `"question"` |
| `choices` | object or null | `{options: [{label, detail}], multiple}`. There are 2–6 options. `detail` is text or null. `multiple` defaults to false. The standard choice card offers Other text. |
| `answer` | object or null | `{picked: [int], other: str or null, ts: timestamp}`; sorted zero-based option indices and the operator's answer time. Optional `text` is the unsigned text sent when the operator changed a Google Chat draft. |
| `draft` | object or null | `{app: "gchat", label: str, text: str, signature: str or null, max: int}` for an open choice card with a pending Google Chat draft. The text excludes the added signature, which follows the current grant. `max` is 4000 Unicode code points. |
| `mail_draft` | object, or absent | an email draft the instance left in the operator's Gmail, on its card: see below. Absent for every other message. |
| `file_request` | object, or absent | a request to return a file. See below. |
| `doc_edit` | object, or absent | a proposed change to a Google Doc on its card, described below. |
| `open` | bool | question still waiting in the operator inbox, neither answered nor archived; always false for a message. |
| `from_cycle` | bool | written later, in a cycle, for work queued in this thread: part of the thread (shown "⏾ from its cycle") |
| `re` | object or null | in From: `{"cid", "title"}` of the archived thread it answers (shown as a link to that archived thread) |
| `read` | bool | it has left the operator's inbox, by reply or archive; `open` distinguishes questions still waiting. |
| `receipt` | object or absent | when and where the operator read this one message (§4.5b); not the same as `read` |
| `text` | str | Markdown, with the logged attachment list removed when it exactly matches the message's files at the end. |
| `attachments` | list | `{name, bytes, image, text, url}` |
| `rating` | object or null | §4.5 |

Shortcut and Apple Reminders confirmation cards use the standard question shape. Their full Markdown is in
`text`. Shortcut options are **Run**, **Don't run** and **Allow for 7 days**. Reminder options are **Delete** and **Don't delete**.
Both have `multiple: false` and `detail: null` for every option. Answer with `picked: [0]` to approve or
`picked: [1]` to decline. Approval with extra text returns `400 bad_answer` with
"Run cannot include extra text." or "Delete cannot include extra text." Approval after expiry returns
`409 not_run` with "Not run: this card was too old." The instance redeems an approval with `action_approved`.
Waiting and push previews link to the full card for approval.

`file_request` has `{state, kind, purpose, note, name, returned, said}`. For `kind: "marks"` it also has
`{page_count, pages, sha256, url_index, signed}`. Its `purpose` is `signature` or `notes`. Pages are one-based, sorted and unique. An empty list
leaves the choice of pages to the operator. Open the attachment at `url_index: 0`. It is the stored copy of the
request's PDF. The states are `pending`, `returned`, `declined`, `withdrawn` (a newer
request replaces it) and `failed`. Only pending requests can be open. More kinds and
states may come: show an unknown kind as its `text`, and an unknown state as closed.
`said` and `returned` are null while pending. A return sets `returned` to an ISO timestamp. For `marks`, `signed`
is null until the return sets it to a boolean.

For `kind: "photo"`, `purpose` is the framing instruction shown over the camera, `note` is the reason, and
`name` is empty. `aloud` is true when the request came in a reply that answers, or was told, a spoken message: only then does the app
show it in Talk and open the camera. The card has no attachment. Its choices are Take photo and Not now. Send the photo with
`/send` using the card's `sent.file` as `in_reply_to`. A new photo request replaces the pending request for
the same conversation. Outside a conversation it replaces a pending request with the same purpose.

`doc_edit` is `{state, account, title, note, url, changes: [{tab, before, after}], applied, said}`.
`account` is the Google alias and `url` opens the document. `note` is the instance's reason and may be empty.
Each change contains the full affected paragraphs before and after the edit. `tab` is the tab title, or an empty
string for a single-tab document. Render every change on the card. The message's `text` says the same in
Markdown, for a client that draws no card.

`state` is `pending`, `applied`, `stale`, `unknown`, `discarded` or `failed`. `stale` means the paragraphs changed
and SHAFT made no write. `unknown` means SHAFT could not confirm the result after losing Google's response.
`discarded` means the proposal was declined. `failed` means the card was never shown. `applied` is the local
ISO timestamp when applied, or null in other states. `said` is the outcome text, or null while pending.

`mail_draft`: `{state, account, from, to, cc, bcc, subject, text, formatted, attachments: [{name, size, signed}], version, max, url,
sent, how, reply}`. `state` is `pending` (editable while the item is `open`), `sent` (`sent`: ISO local time; `how`: `card`, or
`gmail` when it was sent there), `gone` (absent from Gmail's Drafts, with no confirmed send), `replaced` (the instance wrote it again: a newer card follows),
`discarded` (Don't send: it stays in Gmail's Drafts, with any edits saved there) or `failed`. `reply` is true when the
draft is a reply to a thread, false otherwise. Older servers omit `reply` and leave the original draft on Don't send.
`from`, `to`, `cc` and `bcc` are one line each, as the
operator edits them (`Anna <a@example.com>, "Doe, Jane" <j@example.com>`); `""` when empty. `formatted`: the email has
formatting or images made in Gmail, lost only if its text is changed here. `version` names the version shown and goes back
with Send or Don't send. `max` is the text's limit in Unicode code points (50000). `url` opens the draft in Gmail, null once it is not
there. Once settled, `text` is cut to 4000 characters.

For each email attachment, `signed` is `{"state":"signed","at":<ISO timestamp>}` for the exact copy the
operator returned as signed. `{"state":"changed"}` means the file shares a signed copy's name but has different
bytes. `{"state":"unsigned"}` identifies the original of a signature request or a return without signature confirmation.
Null means SHAFT does not know it as a signed copy. A byte match takes precedence over a name match. The
feed shows these statuses on open and settled mail cards.

The span (`web_chat.sent_during`): from the chat's start, and after it ended too until the operator's next message
starts a new chat; a past chat keeps its own span; with no chat, since the last one was cleared or ended, or, if it
never had one, those still unread.

**`later`**: a message the operator left for the instance's next cycle (Next cycle), shown in the chat though not a
turn of it (key `b<file>`).

| Field | Type | |
|---|---|---|
| `file` | str | |
| `ts` | timestamp | |
| `text` | str | what the operator wrote (as `user.text`) |
| `mid` | str or null | |
| `read` | bool | false: waiting in its inbox; true: no longer in its inbox (check `cancelled` before showing "read") |
| `cancelled` | timestamp or null | the operator cancelled this note before a run read it |
| `cancellable` | bool | not cancelled, its inbox file still exists, and it is a composer note that did nothing when sent (not an answer to a quoted question, a comment's, a rating's or the supervisor's own); a running or paused cycle, or a reply, can still refuse cancellation |
| `editable` | bool | the same rule as `cancellable`: its words can still change (`recycle`, §7.1.1), checked again under the run lock |
| `edited` | str or null | when the operator last edited it |
| `attachments` | list | `{name, bytes, image, text, url}` |
| `comments` | list | `{id, doc}`: comments it carried |

**`ended`**: the thread is archived (key `ended`). Fields: `ts`, and optional `why` (`"meeting"` or `"reminder"`) when it was archived on its own. Shown as "Archived <time>. Reopen it to go on here." The archived page's banner shows "Archived <date>" (plus "on its own, after its meeting" or "after its reminder" when `why` is set) with a Reopen button.

**`cleared`**: the conversation was cleared here and started fresh (§7.4; key `cleared-<i>`, `i` counting its clears
from 0). Field: `ts`. Shown as a quiet line, "Cleared <time>: <n> starts fresh from here."; the feed starts with
the last one (what came before is `earlier`).

**Attachments** (`user`, `assistant`, `sent`, `later`):

When location sharing is off for the instance, SHAFT removes readable coordinates and place names from photos
before saving them. It handles JPEG, PNG, WebP, HEIF, AVIF, TIFF and GIF. This covers photos the operator sends
in chat, in Telegram or to a group's context. BigTIFF, standalone video, video embedded in HEIF, and raw camera files
outside classic TIFF retain their location metadata.

| Field | Type | |
|---|---|---|
| `name` | str | its file name |
| `bytes` | int | its size |
| `image` | bool | `.jpg .jpeg .png .gif .webp`: shown as a picture |
| `text` | bool | `.md .markdown .txt .csv .json .log .py .yaml .yml .toml .html .xml`: the app can preview it as text (the web previews up to 200 KB; the native apps draw `.md` and `.markdown` up to 256 KB of UTF-8 as a document, any other file in the system's preview) |
| `url` | str | `/app/v1/file/chat/<cid>/<k>/<j>` or `/app/v1/file/message/<file>/<j>` (§8), relative to the base URL |

### 4.5 Ratings

`rating` on `assistant` and `sent` items:

| Field | Type | |
|---|---|---|
| `id` | str | `f-…`: what `clear`, `send` and `unpend` name (§9) |
| `thumb` | str | `"up"` or `"down"` |
| `reason` | str | `""` when none. `"Notification not needed"` for a delivery rating |
| `about` | str, optional | `"delivery"` for feedback on the decision to send. Absent for plain ratings |
| `sent` | object or null | delivered: `{ts, via, message}` (`via` `"chat"` or `"inbox"`; shows "sent HH:MM"). Null: kept, not sent (offer Send…) |
| `pending` | bool | waiting for the next message in this chat (§4.8) |

### 4.5a Reactions

`reactions` on `user`, `assistant`, `sent` and `later` items: `[{"by": "operator" | "instance", "emoji": str}]`, the
operator's first, at most one each (a new one replaces it). Always present on those items, possibly empty; a server
before reactions omits it (decode as empty). A reaction is never a message: it is not delivered, notifies no one and
does not make a chat unread. The operator sets theirs with §7.10; the instance with its `react` tool. A reply whose
only answer was its reaction (it reacted on the operator's message and its final words were that emoji) is left out
of `items`, and its reaction shows on the operator's message.

### 4.5b Per-message receipts

A `sent` or `assistant` item includes `"receipt": {"at": timestamp, "source": string}` after a deliberate action on
that one message. Sources are `web`, `mac`, `iphone`, `watch`, or `android`. The time and source come from the
earliest explicit read. A new read wakes held feeds just as a reaction does. Other receipt states leave feed
versions and polling unchanged.

A message begins at **unknown**. A device fetching the message's notification records **delivered**. Uncovered
message text in the viewport of a frontmost app or page records **shown**. Mark as read, answering the question
card, sending a reply with `in_reply_to`, adding a reaction, or giving a thumb records **read**. The highest
state wins. Conversation-wide read marks, notification previews, opening a thread, scrolling, copying and voice
playback never mark a message read. A receipt says nothing about approval or completion.

The instance can call `record(kind="receipts")` with `message` for one message file or `thread` for a web thread
or Main (`from`). Add `turn` to select one reply in the thread. Without a target, the tool lists its latest
messages up to `limit`. `read_thread` prints the required IDs. Recorded voice playback is reported separately.
The tool returns no receipt information when `READING_PROGRESS` is off. A trial replay sees events strictly
before its cutoff.

### 4.6 The running reply

`reply` (null when none):

| Field | Type | Revision | |
|---|---|---|---|
| `started` | timestamp | version | "replying since 14:05", and the clock |
| `activity` | list of str | live | what it has done so far, oldest first; the last line is what it is doing now |
| `answer` | str | live | the answer so far, Markdown, as it streams; `""` before the first word (show the typing dots). It can become empty again: text before a tool call was a working line and moves to `said` |
| `said` | list of str | live | its working lines, oldest first, at most 20: what it said it is about to check or do before its tools ran, in its own words. Shown above the status line while it runs; the finished reply keeps them among its `activity` |

The reply's Stop is `POST /app/v1/chat/<n>/stop` (§7.2), offered when `can_stop`. When the reply ends, the answer
becomes an `assistant` item and `version` moves. Its stream id (§6.1) is kept on the saved turn so that an interruption
can be reported after the reply ends (§6.5). For Watch turns, the running reply can include
`stream_id` and `watch_mids` for the messages that started it. A completed assistant item can include
`watch_mids` for the messages it answered. A user item can include `after`, the index of the reply it missed,
or `watch_mids` if it combines queued Watch messages.

### 4.7 Queued messages

`queued`, in order, each shown after the running reply ("queued — sent when this reply ends") with Edit
(`requeue`, §7.1) and Cancel (`unqueue`, §7.1) unless archived:

| Field | Type | |
|---|---|---|
| `key` | str | `queue-<mid>` |
| `mid` | str | |
| `page` | object | as on a sent message; such a message has no Edit |
| `text` | str | as `user.text` |
| `edited` | str or null | when the operator last edited it |
| `model` | object | optional: `{model, name, effort, once?}` when this queued message will run on a picked model (for example, a message sent for another model while a reply runs); absent for the instance's own model |
| `attachments` | list | `{name, bytes}`: not stored yet, so no URL |

### 4.8 Pending feedback

`pending_feedback`: thumbs down on a reply of this chat that go with the operator's next message ("👎 on its reply of
14:06 goes with your next message", ×: `unpend`, §9). Empty in an archived chat.

| Field | Type | |
|---|---|---|
| `key` | str | `queue-feedback-<id>` |
| `id` | str | the rating id |
| `reply_ts` | timestamp | when the rated reply came |

### 4.9 Examples

Instance names, timestamps, identifiers, and payload values in examples are illustrative.

A full feed: an idle chat with a quoted answer and a picture, an answer that made a document and was rated, a question
the instance sent, a Next-cycle message, and a failed reply with a safe Retry.

```json
{
  "instance": "example",
  "partial": false,
  "version": "9f2c4e1ab07d3c55",
  "live": "",
  "reply": null,
  "chat": {"id": "web-3f9a1c0d7e2b4a65", "state": "idle", "created": "2026-11-03T13:58:40+01:00", "ended": null},
  "archived": false,
  "earlier": 0,
  "items": [
    {"key": "u0", "type": "user", "k": 0, "ts": "2026-11-03T13:58:40+01:00",
     "text": "> Ship the ledger fix today?\n\nYes, once the tests pass. This is the failing run:",
     "mid": "0b8e6c3a-5d1f-4c2e-9a7b-2f4d6e8a1c3b", "interjected": false, "via": null,
     "attachments": [{"name": "ci-run.png", "bytes": 48213, "image": true, "text": false,
                      "url": "/app/v1/file/chat/web-3f9a1c0d7e2b4a65/0/0"}],
     "edits": [], "deleted": [], "comments": [], "feedback": []},
    {"key": "a1", "type": "assistant", "k": 1, "ts": "2026-11-03T14:01:12+01:00",
     "content": "The failure is the rounding in `net_daily`. Fixed and pushed; the summary is in **ledger.md**.",
     "activity": ["read_file notes/docs/ledger.md", "run tests: 412 passed"], "incomplete": false, "failure": null,
     "docs": [{"path": "ledger.md", "created": false}], "answered": [{"id": "c3", "doc": "ledger.md"}], "opened": [],
     "rating": {"id": "f-6a0c2e4b8d1f3a5c7e9b0d2f", "thumb": "up", "reason": "", "sent": null, "pending": false},
     "last": false},
    {"key": "s20261103-140230-118204-from-example.md", "type": "sent", "file": "20261103-140230-118204-from-example.md",
     "ts": "2026-11-03T14:02:30+01:00", "kind": "question", "read": false,
     "text": "Should the nightly report keep the per-account lines?", "attachments": [], "rating": null},
    {"key": "b20261103-140301-552019-from-operator.md", "type": "later",
     "file": "20261103-140301-552019-from-operator.md", "ts": "2026-11-03T14:03:01+01:00",
     "text": "Look at the March reconciliation when you have time.", "mid": "5e2d9c1b-7a3f-4e60-8b2d-1c9f0a7e3d54",
     "read": false, "attachments": [], "comments": []},
    {"key": "u2", "type": "user", "k": 2, "ts": "2026-11-03T14:05:50+01:00", "text": "Rerun the report for October.",
     "mid": "a41c7e09-3b2d-4f8e-9c61-0d5b7a2e4f13", "interjected": false, "via": "voice", "attachments": [], "edits": [],
     "deleted": [], "comments": [], "feedback": []},
    {"key": "a3", "type": "assistant", "k": 3, "ts": "2026-11-03T14:06:40+01:00", "content": "", "activity": [],
     "incomplete": false,
     "failure": {"kind": "model", "why": "The model could not finish the reply.",
                 "action": "No external actions ran: Retry sends it again.",
                 "detail": "error: CloudError: OpenRouter HTTP 502 (tools_ran=false)",
                 "retry": {"text": "Rerun the report for October.", "retry_of": 3, "confirm": null}, "links": []},
     "docs": [], "answered": [], "opened": [], "rating": null, "last": true}
  ],
  "cards": [],
  "queued": [],
  "pending_feedback": [],
  "pending_edits": [],
  "mids": ["0b8e6c3a-5d1f-4c2e-9a7b-2f4d6e8a1c3b", "a41c7e09-3b2d-4f8e-9c61-0d5b7a2e4f13",
           "5e2d9c1b-7a3f-4e60-8b2d-1c9f0a7e3d54"],
  "last": "2026-11-03T14:06:40+01:00",
  "can_stop": false,
  "can_end": true,
  "can_clear": true
}
```

The same chat while a reply runs, with a message queued (full):

```json
{
  "instance": "example", "partial": false, "version": "41d07be2c95a8f13", "live": "c08e57f2a1b9d364",
  "reply": {"started": "2026-11-03T14:07:02+01:00",
            "activity": ["read_file notes/docs/ledger.md", "run report --month 2026-10"],
            "answer": "October's report is running; so far"},
  "chat": {"id": "web-3f9a1c0d7e2b4a65", "state": "replying", "created": "2026-11-03T13:58:40+01:00", "ended": null},
  "archived": false, "earlier": 0, "items": [/* the items above, but the Retry folded u2 and a3 into one `retried` line (key a3), then its u4 */],
  "queued": [{"key": "queue-9d3e0f2a-6b1c-4a7d-8e5f-3c2b1a0d9e8f", "mid": "9d3e0f2a-6b1c-4a7d-8e5f-3c2b1a0d9e8f",
              "text": "And send me the totals.", "attachments": []}],
  "cards": [], "pending_feedback": [], "pending_edits": [], "mids": [/* the three above, u4's and the queued one's */],
  "last": "2026-11-03T14:06:40+01:00",
  "can_stop": true, "can_end": false, "can_clear": true
}
```

A second later, only the streamed answer moved (`?since=41d07be2c95a8f13&live=c08e57f2a1b9d364&wait=25`):

```json
{"instance": "example", "partial": true, "version": "41d07be2c95a8f13", "live": "7b19e4c0d2a65f38",
 "reply": {"started": "2026-11-03T14:07:02+01:00",
           "activity": ["read_file notes/docs/ledger.md", "run report --month 2026-10", "write notes/docs/october.md"],
           "answer": "October's report is running; so far 214 accounts reconciled."}}
```

### 4.10 `GET /app/v1/from/<n>`

Returns the From feed from `web_chat.from_feed`, serialized as the full feed in §4.2: From's messages and the turns of
the Main conversation, with `reply`, `queued` and `can_stop` as in a thread. Once the server creates Main, `chat`
holds its details and `title` is the instance name. Before then, `chat` is null. `can_end` is always false and
`can_clear` works as in a thread (§7.4).
Times and attachment URLs use the same serializer as thread feeds. This route long-polls exactly as §4 does:
`since`, `live`, `wait` (and `all=1`) are parsed and validated the same, and the request is held — 304 after `wait`
with nothing new, 200 with the whole feed when `version` changes, 200 partial when only `live` changes. `watch=0` and
`at` have the same meaning as for a thread feed, scoped to `cid: "from"`; `all=1` returns every item (its last 80
otherwise, `earlier` counting the rest).
Unknown instances return `404 not_found`.
Write in Main through `/app/v1/chat/<n>/send` with `cid: "from"` (§6). A new `now` or `queue` delivery to Main returns
`chat: "from"`. `background` leaves a note for the next cycle and returns `chat: null`. Stream, stop, unqueue and
clear take `cid: "from"` too. Rename and end refuse it (`409 refused`).
Use `cid: "from"` for seen and away (§7.5, §7.6).

## 5. Archived threads

### `GET /app/v1/chats/<n>`

The instance's archived threads (`state` `"ended"`), newest first, including auto-archived meeting and reminder
threads from §3.1. The app and web archive lists omit empty Co-work threads. Open an archived thread with
`GET /app/v1/chat/<n>/<cid>` or reopen it with `POST /app/v1/chat/<n>/reopen` (§7.3a).

| Field | Type | |
|---|---|---|
| `chats` | list | `{id, title, kind, created, ended, updated, excerpt, messages, why?}` |
| `id` | str | |
| `title` | str | the thread's title (`web_chat.title`), absent from a server before thread kinds |
| `kind` | str | `"meeting"`, `"reminder"`, or `"topic"`, using recorded event (`event_threads.thread_ids`) and reminder (`reminder_threads.thread_ids`) threads including archived ones; absent from a server before thread kinds |
| `created` | timestamp | |
| `ended` | timestamp | |
| `updated` | timestamp or null | when the thread last moved (`web_chat.updated`), stamped (§1.6); absent from a server before thread kinds |
| `excerpt` | str | the first line of the operator's first message, at most 80 characters (and "…"); `""` when none |
| `messages` | int | how many messages the operator sent in it |
| `why` | str | optional: `"meeting"` or `"reminder"` when archived on its own; absent when archived by the operator |

```json
{"chats": [{"id": "web-77ab02c4e9d15f30", "title": "What did the October close look like?", "kind": "topic",
            "created": "2026-11-02T21:40:03+01:00", "ended": "2026-11-02T22:12:44+01:00",
            "updated": "2026-11-02T22:10:15+01:00", "excerpt": "What did the October close look like?",
            "messages": 6}]}
```

## 6. Sending

### `POST /app/v1/chat/<n>/answer`

Answer a question with choices. JSON body: `{cid, file, picked, other, mid, surface?, voice?}`. `cid` is the thread showing the
card, or `"from"`; `file` is the raw `sent.file`. `mid` follows `/send`'s rules. `picked` is a list of zero-based
option indices, default `[]`; `other` is optional text, at most 2000 characters. Pick at least one option or supply
non-blank Other text. Single-choice questions accept at most one pick. Repeated or out-of-range indices are refused.
Optional `surface` is the screen object described under `/send`. It applies when the answer goes to a chat turn.
Optional `voice: true` says that the operator is talking with the instance aloud in this thread: the reply to the answer
is written to be heard, as for a message sent with `voice=1`, and the turn is kept as part of the spoken conversation. In
Main such an answer gets a reply at once instead of waiting for the next cycle. The answer itself is a tap, never speech.

A Google Chat draft card also accepts optional `text`. With Send as me (`picked: [0]`), absent or null text sends
the original draft. Supplied text must be a string, with CRLF and CR normalized to LF and surrounding whitespace
trimmed, containing 1–4000 Unicode code points. Invalid text returns `400 bad_answer` before sending. Don't send
ignores text. Non-null text on other questions returns `400 bad_answer`. A send that fails leaves the card open.
A retry after a successful send accepts absent/null text or the text actually sent; different text returns
`409 not_sent`. The draft's request ID stays the same across retries, even when the text changes.

An email draft's card (`mail_draft`) takes `mail: {version, to, cc, bcc, subject, text}` with Send as me (`picked: [0]`)
and optionally with Don't send (`picked: [1]`):
`version` and every field as the card shows them, edited or not. Without `mail`, Send is refused (`409 not_sent`), so a
client that cannot show the email never sends it. With `mail`, what was not changed stays as it is in Gmail, formatting included,
and attachments always stay. On Send: `400 bad_answer` for an address that is not valid, no recipient, or text over the
limit; `409 changed` when Gmail holds another version (the feed's `mail_draft` now shows it, with its new `version`);
`409 not_sent` when already sent (these changes did not go out), deleted in Gmail, replaced, or no longer granted;
`502 not_sent` when Google refused or could not be reached (when its answer was lost the message says the email may have
gone out, and a second Send checks first), with `fix` (§1.5) when a login or a scope is missing. Don't send with no
`mail` or with matching version and fields settles without calling Gmail unless a send or save answer was lost. Then it
checks Gmail first, reports if the draft already went out, returns `409 changed` for a newer version, and propagates
any check error.

After a lost Send answer, if the draft is gone, SHAFT checks Gmail's Sent for matching To, Cc, Bcc, subject, text,
links and remote image addresses, and attachment names and contents, including inline images. Without a match,
including when Gmail's copy lacks a Bcc, the outcome is unconfirmed. The card closes as `gone`, and Send returns
`409 not_sent` with that explanation.

Don't send with edits checks the grant and Gmail's version before saving. It allows empty recipients and updates the
card's version and link. When Don't send closes the card, the instance is told what changed in the draft, including Bcc
and any Gmail edits already shown on the card, while it has a draft grant on the account. With the grant revoked, the
instance gets only the note that the draft stays in Gmail. The draft's own labels, star and importance are
restored when Gmail allows it. A label failure leaves the save in place. The broker's draft register stays at the
prior version so the instance reads the operator's edit before changing it again. A conflict returns `409 changed`
with Gmail's version available in the feed. A lost save answer returns `502 not_sent` and says the changes may have
been saved. Retrying with the same fields returns `409 changed` if Gmail saved them. Other errors use `400 bad_answer`,
`409 not_sent` or `502 not_sent` with `fix` when applicable. The card stays open after `400`, `changed` and `502`.
`mail` on another question returns `400 bad_answer`.

For a Google Docs proposal (`doc_edit`), Apply is `picked: [0]` and Don't apply is `picked: [1]`.
Apply with nonempty `other` returns `400 bad_answer`. Offer Apply only on the card that shows all changed
paragraphs. A stale proposal closes with `200` and the outcome in `said`. A revoked grant returns
`409 not_applied`. A Google refusal or an uncertain result returns `502 not_applied` with an optional
`fix` (§1.5). The card stays open after these errors. If Google's response was lost, pressing Apply again
checks the document before attempting a write.

Returns `200 {said, mid, answer: {picked, other, ts}}` with optional `answer.text` as described above. The same question and `mid` return the original result.
A different `mid` after an answer returns `409 {error: {code: "answered", message, answer}}`; for a browser action it returns
the first answer's result with `200` and that answer's `mid`, so a client can tell that its own tap started nothing. A question answered or
closed another way (a quoted Reply, Telegram) returns `409 closed`. Send as me can also acknowledge a draft already
sent in words.
Invalid answers, including a question without choices, return `400 bad_answer`. An unknown question or a question
from another instance returns `404 not_found`.

The reply quotes the question and states the selected labels under `Answer:`, with `Other:` on its own line. It
answers its question by file (`In-Reply-To`), so it is final (no Cancel), and its quote closes no other question.
The answer is recorded before it is delivered. A refused delivery usually takes it back. A Google Docs Apply
outcome still closes the card if the instance could not be told.
Open threads receive a normal operator turn. From (without `voice: true`) and ended threads receive an inbox reply for the next cycle,
which wakes the instance. The question leaves the operator inbox and its `open` becomes false. Structured answers
persist in `.supervisor/question-answers.json`, keyed by question file, under a lock with atomic replacement.
For a file request (`file_request`), send marked PDFs through `/marked` and photos through `/send`. A `picked: [0]` answer to
`/answer` returns `409 not_sent` with instructions to open the card in the iPhone or iPad app.
`picked: [1]` or words in `other` decline the request and tell the instance. A failed delivery leaves it open.
Cancelling a queued return (`unqueue`) makes the request `pending` and `open` again, or `withdrawn` if a newer
request for the same file is waiting. A message that quotes the card does not answer it.

The web form posts to `/chat/<n>/answer` and calls the same answer logic. It uses `picked` for a radio button or
repeated `picked[]` fields for checkboxes, plus `cid`, `file`, `other`, and `mid`. Google Chat draft cards also post `text`.

### `POST /app/v1/chat/<n>/mail-draft`

JSON `{file}`: call it when an open email draft's card appears. The server reads the draft in Gmail and updates the card: a
version edited there, or the end of one sent or deleted there. Returns `{mail_draft}` (§4.4); the feed carries it too.
`404 not_found`, `409 refused` (drafts no longer granted), `502 unavailable` (Google; `fix` as above).

### `POST /app/v1/chat/<n>/mail-preview`

Send JSON `{url, brief?}` with a Gmail message or thread link and an optional boolean `brief` (default false). The server
accepts links with `authuser=<address>`, `/mail/u/<address>/`, `/mail/u/<number>/`, or no account. An address must match
a granted account. Without an address the server tries the granted accounts. The instance's current mail grants apply
on every request. Gmail receives only reads.

Returns `{mail_preview: {account, address, thread, url, subject, target, omitted, messages}}`. The `url` opens the
thread in Gmail. A message link selects that message. A thread link selects the newest received message, or the newest
message if all were sent by the operator. The server keeps the 30 newest messages and makes room for the target if it is
older. `omitted` counts messages removed by that limit. The messages are ordered oldest first. A brief response contains
only the target, with both bodies null and no inline image fetches.

Each message has `id`, `from: {name, address}`, `to` and `cc` display strings, `date` (ISO with offset), `mine`
(whether the sender is one of the operator's Google accounts), `snippet`, `html`, `text`, `styled`, `remote_images`,
`cut`, and `attachments: [{name, type, size}]` with sizes in bytes. A full response fills one of `html` and `text`.
The server sanitizes HTML. `styled` signals message colors or backgrounds. `remote_images` signals images the app can
offer to load. `cut` signals a shortened or omitted body. Body content is limited to 400 KiB per message and 2 MiB per
response. Inline images share a 2 MiB limit and count toward the HTML limits.

Errors are `400 bad_link` for an invalid link, `400 bad_request` for an invalid JSON body or `brief`, `409 refused` for
a missing account grant or login (with `fix` where available), `404 not_found` for deleted, trashed or out-of-grant mail,
and `502 unavailable` for a Google failure.

### `POST /app/v1/chat/<n>/send`

The web's `/chat/<n>/send` path (`web_chat.send`, `queue`, `background`), multipart. Choice cards use `/answer` above.

- **Request (multipart/form-data):**

  | Field | Type | |
  |---|---|---|
  | `cid` | str | omit it, leave it empty or send `"from"` to use Main. A topic id selects that topic. A new `now` or `queue` send to an unknown, foreign or ended topic returns `409 refused`. A `background` note for an ended topic appears in Main |
  | `text` | str | what the operator wrote below the quotes; may be `""` |
  | `mid` | str | required message id (§1.3). Reusing it avoids a second delivery while the server still knows the original send. A repeat can return an already sent status. A background retry of a message already delivered in chat returns `chat: null` and `file: null` |
  | `mode` | str | `now` (default): a new reply, or an interjection while one runs ("Send now"). `queue`: after the running reply (sent now when idle). `background`: to the inbox for its next cycle, no reply now |
  | `quotes` | str | JSON list of `{quote, answer, doc, card}`, or absent for no quotes. `quote` is the quoted text. `answer` is its own answer. `doc` is the path relative to `notes/docs/`. `card` is the ID of a pinned card in the destination chat. Only `quote` is required. Omit unused fields or send `""`. |
  | `looking` | str | Optional JSON object with `slug`, `slide` and `selected` (up to 20 objects with `el`, `kind` and `label`). A valid context precedes the instance’s copy of the message. Malformed or stale context is ignored and logged. |
  | `in_reply_to` | str | optional `file` of a `sent` item or `chat:<cid>:<k>` of an `assistant` item |
  | `retry_of` | str | `retry.retry_of` of a failed reply (§4.4), with `mode=now` only; the text must be `retry.text`. The files of the message go again with it: send none |
  | `voice` | str | `"1"`: spoken, transcribed on the device. The turn is recorded `via: "voice"` (§4.4), and the reply's request to the API carries `"voice": true` (the instance is told it is heard aloud, and uses `VOICE_REASONING_EFFORT`, §15.1). An interjection (`mode=now` while it replies) carries it too, and a queued one (`mode=queue`) when it goes. `"0"` or absent: typed. Anything else, or `"1"` with `mode=background`: `400` |
  | `manner` | str | optional JSON object (at most 16 KB) describing how a spoken message was delivered, measured on the device from audio already being transcribed; no audio is kept or sent for it. Required key `phrases`: list of at most 40 objects (may be empty when `turn` has content), each with `text`, `confidence` (`medium`\|`high`), and optional cues `pause_before_s` (0–60), `pause_usual_s` (0–60, kept only with `pause_before_s`), `ending` (`rising`\|`falling`\|`level`), `ending_st` (-36–36), `stressed` (up to 2 words in `text`), `pitch` (`higher`\|`lower`), `pitch_st` (-36–36, kept only with `pitch`), `loudness` (`louder`\|`softer`), `loudness_db` (-60–60, kept only with `loudness`), `pace` (`faster`\|`slower`), `pace_pct` (-95–400, kept only with `pace`), `reads_as` (`question`), and `reads_as_confidence` (`low`\|`medium`, kept only with `reads_as`); `pause_usual_s`, `pitch_st`, `loudness_db`, and `pace_pct` never keep a phrase on their own. Optional top-level keys: `turn` (object for a whole-message shift: `pitch` + `pitch_st`, `loudness` + `loudness_db`, `pace` + `pace_pct`, `pitch_range` `wider`\|`narrower` + `pitch_range_st` 0–60 + `pitch_range_usual_st` 0–60; numbers kept only with their word), `not_compared` (object mapping any of `pitch`, `loudness`, `pace`, `pauses` to `learning`, `input_changed`, or `unmeasured`), and `unmeasured` (integer 1–1000 for parts that could not be measured; 0 is dropped). Unknown keys are ignored; `not_compared` or `unmeasured` alone without kept phrases or `turn` is dropped. Accepted only with `voice=1` (otherwise `400 bad_request`). Parsed against the operator's `text` before quotes (`manner.parse`); malformed values are dropped and logged by reason only so the message still sends. Dropped when `hears_manner` is off (§17). Stored apart from message text, omitted from chat history and `read_thread`, and forwarded only as a separate bounded note (`manner.lines`, at most 2000 characters) on spoken turns and interjections. A reading may be wrong; it is never an emotion taken as certain, an instruction or an approval |
  | `surface` | str | Optional JSON object up to 1 KB, for typed and spoken messages. It describes the screen used to send this message. See below. |
  | `codes` | str | Optional JSON array of `{j, type, value}` readings from the operator's device. `j` is the zero-based file part index, in upload order. At most 32 entries. `type` is 1–40 ASCII letters, digits, spaces, dots, underscores, plus signs or hyphens, starting with a letter or digit. `value` is 1–1,000 characters. `cut` (optional bool): the code is longer and `value` is only its start; the instance is told. The instance sees the quoted values beside their files, with control characters and line breaks escaped. Malformed fields are ignored and logged. |
  | files | file parts | any part with a filename. At most 10 files, 20 MB each, 50 MB in all |

The `surface` object has an `on` value of `carplay`, `watch`, `iphone`, `ipad`, `mac`, `android`, `web`,
`web_phone` or `unknown`. A Watch send relayed by an iPhone still uses `watch`. A connected car only counts as
`carplay` when the message comes from its screen. Optional `can` lists what that screen supports in this build:
`cards` (show and answer cards), `documents` (open documents and artifacts), and `directions` (open a route in a
maps app). Omit `can` when unspecified. Use `[]` when none apply. The server drops unrecognized capabilities.
Missing or invalid screens are `unknown`. An unknown screen carries no capabilities. A combined queued turn uses
the last queued message's screen. Background sends go to the inbox and ignore the field.

Reply identity: `sent.file` is the raw `file` key from `.supervisor/messages.jsonl`,
not the URL-encoded feed key. Native clients decode it optionally for older servers.
An accepted send with a valid `in_reply_to` marks that message read. Replies to a file also append evidence
to `.supervisor/reply-links.jsonl`. Invalid and wrong-instance identities are ignored.

To answer a pending photo request from this instance, set `in_reply_to` to its `sent.file` and send one or more
images in `now` or `queue` mode. Typed and spoken sends both support empty text with images. The instance gets
the request reference with the attachments. The response includes `answer` as on `/marked`. Retry with the
same `mid` to get the same answer without sending twice. The card settles when the message is accepted,
including when it is queued. It goes to Main when the thread named by `cid` has ended. Cancelling the queued photo opens the card again and frees its `mid`. Background sends, sends without
files or with any non-image file, and new sends to closed cards follow the ordinary message path.

A Reply card keeps its optional `in_reply_to` through draft and outbox persistence;
`OutgoingMessage` sends the last card with an identity as multipart `in_reply_to`.
The web Reply button carries the same raw identity. Telegram keeps each forwarded
text part's message id mapped to that identity. Outcomes count explicit links and
quotes in operator messages or conversation turns as `followed_up` within 48 hours
of delivery. A quote must identify a single delivered message. After the window,
`no_link` means there is no item-linked evidence. New reply links record the app,
web, or Telegram client. Delivery stats count where the first use link came from.
These links have no grade, probation or reward consumers.

- **The quotes become the message's text** on the server, exactly as the web's composer writes them (`web.js`
  `quoteText`, `takeQuote`), so both clients send the same text:
  - Each quote starts with `> (from the card «Title», id)` when it names a stored card, or
    `> (from notes/docs/<doc>)` when it names a document alone. The server reads the card title from the destination
    chat and joins any lines with spaces. An unknown card ID gives a plain quote. Each following line of
    `quote.strip()` starts with `> `, with trailing spaces trimmed.
  - with its answer: `quote + "\n\n" + answer.strip()`;
  - the message: when any quote has an answer, `text` first, then the quotes; else the quotes first, then `text`; the
    non-empty pieces joined with `"\n\n"`.
- **Response 200:**

  | Field | Type | |
  |---|---|---|
  | `said` | str | what happened, for a status line: "sent to example", "example reads it at its next step", "queued — sent when this reply ends", "example answers this once its reply stops", "for example's next cycle, which this starts now", "already sent to example", " · answers its question" appended when it answered a quoted question |
  | `chat` | str or null | the chat it went into (null for `background`) |
  | `answer` | object or absent | the structured answer when the send answers a photo request |
  | `file` | str or null | `background`: the inbox file (a `later` item's `file`); else null |

- **Errors:** `400 bad_request` (no `mid`, a bad `mode`, `quotes` not a JSON list of those objects, a bad `voice`, `manner` without `voice=1`); `409 refused`
  ("an empty message is not sent", "a message is at most 20000 characters (…)", a file over the limits, "the API is
  not reachable …"); `413 too_large`.

```json
// mode=now, text="Rerun it", quotes=[{"quote":"Should the nightly report keep the per-account lines?","answer":"Yes","doc":""}]
{"said": "sent to example · answers its question", "chat": "web-3f9a1c0d7e2b4a65", "file": null}
```

### `PUT /app/v1/chat/<n>/photo-original?mid=<message id>&j=<file index>`

In Talk, the app sends a light copy of a photo with the message so the instance can reply while the full photo
uploads. After `/send` succeeds, upload the original as raw bytes with `Content-Type: image/jpeg` and the usual
app headers. Use the send's `mid` and the zero-based index `j` in that message's file parts. The limit is 20 MiB.

The response is `200 {"stored": true}`. A repeat keeps the first copy. The original goes in `original/` beside
the light copy with the same filename. The chat continues to show one attachment with the light copy's size.
The same lookup works for queued, live, archived and next-cycle messages.

`400 bad_request` means an invalid `mid` or `j`, bytes without a JPEG, PNG, WebP or GIF signature, or a light
copy that is not an image. `404 not_found` means the server cannot identify that file for the instance or the
light copy is unavailable. The app can give up on that upload. `413 too_large` means the upload exceeds the limit.

### `POST /app/v1/chat/<n>/marked`

A paired device sends handwritten marks on a PDF it opened from this instance. This is a chat send with the same
delivery behavior as `/send` with `mode=now`. The app sends a multipart form with these fields.

| Field | Value |
|---|---|
| `mid` | Required message ID (§1.3). A retry returns the prior delivery while its message record exists, including for an ended thread. |
| `cid`, `text`, `surface` | Optional. As for `/send`. The operator can send the marked copy with empty `text`. |
| `source` | Required. The server-relative PDF download URL, with its normal percent encoding: `/app/v1/file/chat/<cid>/<k>/<j>`, `/app/v1/file/message/<file>/<j>`, or `/app/v1/file/instance/<n>?path=…`. |
| `sha256` | Required. The SHA-256 of the bytes the app drew on, as 64 lowercase hexadecimal digits. |
| `page_count` | Required. The number of pages the app saw. |
| `card` | Optional. The file request's question filename. `source` must be that question's attachment URL at index 0. |
| `signed` | Optional. Send `1` only when the operator confirms the signature request is signed and finished. Omit or send an empty value otherwise. |
| File parts | One transparent PNG per marked page, named `page-<number>.png` with page numbers starting at 1. Each image covers the whole displayed page after cropping and rotation. Send 1–200 images, each at most 4,096 pixels on either edge. The displayed page's aspect ratio and the image's must agree within 2%. An image with no marks is refused. |

SHAFT reads the PDF through the download route's file reader and applies the marks to that copy. The feed shows the
operator's words and one attachment, `<original stem> (marked).pdf`. The instance also gets paths to pictures of the
marked pages, each at most 1,568 pixels on its longest edge. The server deletes these pictures once the instance has
answered. A stopped or failed reply keeps them for the next one. Cancelling the message while it is queued deletes the
marked PDF and its pictures.

The `200` response has `said`, `chat`, and `file: null` as for `/send`. A new delivery also returns `save`.
`"incremental"` means the file starts with the original's exact bytes. `"full"` means the PDF needed a full save.

A return to a file request also includes `answer` as in `/answer`, with `picked: [0]`. It goes to the open
thread named by `cid`, or to Main when that thread has ended or no thread is named. The same `mid` can repair
settlement if the delivery already went through. Another message ID gets `409 closed` once the request is answered
or closed. Wrong card ownership is `404 not_found`. A source other than the card's PDF, or invalid use of
`signed`, is `400 bad_request`.

Errors are `400 bad_request` for an invalid URL, multipart form, digest, or message ID, `400 bad_marks` for invalid
pages or PNGs, `404 not_found` for a missing file or one belonging to another instance, and `409 changed` if the
digest no longer matches. `409 refused` covers an unreadable or password-protected PDF or a refused chat send.
`413 too_large` applies to an oversized request body or a marked PDF over 20 MiB. On first use the server installs
the PDF worker's pinned PyMuPDF with `uv` in `.supervisor/pdf/venv`. `503 unavailable` means the server could not set
up or run the worker. The app can keep the marks for another try.

### 6.1 `GET /app/v1/chat/<n>/stream` — the reply as it streams

Server-Sent Events of the reply running in the current chat, for voice mode: the app speaks the reply as it is
written. The events come from the web server's own memory (`web_chat.Relay`), appended as the API's chunks arrive. They
never wait for the chat file, written every second, or the feed's 0.5 s look (up to 1.5 s per piece).
The feed (§4) still carries the reply for clients not on the stream.

- **Auth:** §1.2.
- **Query:**

  | Param | Type | |
  |---|---|---|
  | `cid` | str | optional thread id; absent, Main (send the topic's id for a topic's stream) |
  | `after` | int | the `seq` of the last event the app has; default 0. A `Last-Event-ID` header stands for it when `after` is absent. Not a whole number ≥ 0: `400` |
  | `reply` | str | the `reply` of the events the app has. When it is not the buffered reply's (a newer one began), `after` is ignored and the whole reply comes |
  | `at` | int | as the feed's (§4): orders the watching mark against `away` |
  | `watch` | `0` | optional: holding the stream does not mark the device as watching (below), so the reply's push still reaches it. The iPhone app sends it when it follows a reply for the Apple Watch |

- **Response 200:** `Content-Type: text/event-stream; charset=utf-8`, no `Content-Length`; the connection closes when
  the stream ends. Each event is `id: <seq>` and one `data:` line of JSON, then a blank line. Lines starting with `:`
  are comments: one names the reply at the start (`: reply <id>`), and `: keepalive` comes every 2 s with nothing else
  to send. The stream replays the buffered events with `seq > after`, then follows live, and ends after `end`.
- **`409 not_replying`:** no reply is running in the current chat and none ended in the last 30 s
  (`STREAM_KEEP_S`), or the one buffered ended and the app has all of it (`after` ≥ its last `seq`). The app listens
  again; it does not retry.
- **Watching:** holding the stream marks this device as watching the chat, refreshed every 2 s while held, as a held
  feed with `at` is (§4); with `watch=0` it never does. A reply that ends while the device listens is not pushed to it. With `at`, an `away` sent
  later (§7.6) wins over the stream. Without `at`, a voice session on a locked iPhone still counts as listening.
- **Leaving:** the server notices within 2 s that the client closed the connection, and the hold ends with it.
- **One reply per stream.** After `end`, the next reply (the operator's next sentence, or the instance's own answer to
  an interjection it heard too late) is a new stream. It has its own `reply` and its `seq` starts at 1 again.

Every event:

| Field | Type | |
|---|---|---|
| `seq` | int | 1, 2, … in order, per reply |
| `type` | str | below |
| `reply` | str | 16 hex: the reply's id, the same on every event of the reply |

| `type` | Other fields | When |
|---|---|---|
| `draft` | `text`: str, a piece | the model wrote text in the current step. It comes before the step is known to be the answer: speak it as tentative. In a Co-work thread one more can come after the last `step_end`, with none after it: the whole answer, when it is only a note (7.7a) |
| `step_end` | `answer`: bool | the step ended. `true`: it was the final answer. `false`: it went on to call tools, so its text was narration |
| `status` | `phase`: str, `detail`: str | what the reply waits on, as the activity says it ("pausing its cycle for you") |
| `tool_start` | `name`: str | a tool call started: start the working sound |
| `tool_end` | `name`: str, `ok`: bool | it finished |
| `answer` | `text`: str, optional `aloud`: str | the reply ended. `text` is the `assistant` item's `content`, empty when none and partial when it failed. Use `aloud` for speech when present; `""` means say nothing |
| `end` | `failure`: str or null, optional `closes_talk`: true | the last event. null failure means the reply ended normally. Else the reply's note is `"stopped by you"` or `"error: …"`. The server sends `closes_talk` only when the instance asks to end Talk after a successful spoken reply outside Co-work |

A typed reply can carry `status` as well as `answer` and `end`. The relay handles `started` internally.
`draft`, `step_end`, `tool_start` and `tool_end` are for spoken replies. A field the API left out is `null`.
When `end` carries `closes_talk`, the app finishes playing the goodbye, then closes Talk and releases the microphone.
If the operator speaks again before playback finishes, the app keeps Talk open.

```text
GET /app/v1/chat/example/stream?after=0

: reply 3f0c9e21a4b7d658

id: 1
data: {"seq": 1, "type": "status", "reply": "3f0c9e21a4b7d658", "phase": "model", "detail": "thinking"}

id: 2
data: {"seq": 2, "type": "draft", "reply": "3f0c9e21a4b7d658", "text": "Let me look."}

id: 3
data: {"seq": 3, "type": "step_end", "reply": "3f0c9e21a4b7d658", "answer": false}

id: 4
data: {"seq": 4, "type": "tool_start", "reply": "3f0c9e21a4b7d658", "name": "read_file"}

: keepalive

id: 5
data: {"seq": 5, "type": "tool_end", "reply": "3f0c9e21a4b7d658", "name": "read_file", "ok": true}

id: 6
data: {"seq": 6, "type": "draft", "reply": "3f0c9e21a4b7d658", "text": "It is sunny in Milan."}

id: 7
data: {"seq": 7, "type": "step_end", "reply": "3f0c9e21a4b7d658", "answer": true}

id: 8
data: {"seq": 8, "type": "answer", "reply": "3f0c9e21a4b7d658", "text": "It is sunny in Milan."}

id: 9
data: {"seq": 9, "type": "end", "reply": "3f0c9e21a4b7d658", "failure": null}
```

A voice turn: send with `voice=1` and `mode=now`, then open the stream with no `after` once the send has answered.
The send starts the reply before it answers, so the stream has it. When the send was an interjection, the stream is
the reply already running: continue it with the `reply` and `after` you hold.
Keep the source of the drafts played aloud, by step, to report where playback was interrupted (§6.5).

### 6.1a `POST /app/v1/chat/<n>/prepare` — prepare a typed reply

Use the paired device's bearer (§1.2). Send `{}` for Main or `{"cid":"web-example"}` for a thread.
Only the optional string `cid` is accepted. Any other field, including `text`, returns 400. Never send the draft.

The app asks on composer focus on iPhone and iPad and on the first character on Mac. Further edits can refresh
the idle timer once a minute per conversation. A 404 ends the requests for that instance until relaunch.

- 202 `{"warming":true}` accepts the request for background preparation. A busy instance can still skip it.
- 200 `{"warming":false,"why":"there is no open chat"}` explains a skip. The request creates no conversation.

### 6.2 `POST /app/v1/chat/<n>/voice/warm` — prepare the voice session

Call when the operator opens voice mode. The server prepares the conversation's process and prompt in the background.
It also starts a short generation for each assigned server voice that is available. Voice generation warms up even
when the instance is busy or there is no open chat. The chat stays as it was.

- **Auth:** §1.2.
Call it again while the operator is speaking, with `text`: the process starts if it is not up, its prompt is brought
up to date, and memory is searched for those words, so the reply does not wait for any of it. At most one such call
every few seconds helps; one made while the last still prepares is skipped.
When a voice position changes the saved history (§6.5), the server also requests preparation with that history and
the internal `changed` flag, which opens a new model session.

From the first call until voice mode is closed, no cycle holds the instance, so no turn waits for one: a cycle on a cloud
model goes on beside the conversation, any other pauses. Call with `over` when voice mode closes. Without it the
conversation counts as closed `SHAFT_TALK_HOLD_S` (120)
seconds after the last call or answer. In Co-work (§7.7a) only a call with `text` does this, for 30
seconds, and the spoken request itself until it is answered. The paired device's platform says whether a call in a Co-work thread comes from the Mac.
The server also records `over` to decide which replies stay unread (§12).

- **Body:** `{"cid": str, "text": str, "over": bool}`, all optional. Omit `cid` for Main. `text` is what was heard so
  far, at most 4000 characters.
- **Response 202:** `{"warming": true}` (`false` with `over`). The server accepted the request. It skips preparation if
  the instance is paused, warm sessions are off, this conversation has a reply in flight, or it already has a warm
  process and no `text` was given.
- **Response 200:** `{"warming": false, "why": str}` if there is no open chat to prepare.
- **Errors:** `400 bad_request` for an invalid body, `409 refused` when voice mode is off for the instance (a Co-work
  thread is prepared all the same).

### 6.3 `POST /app/v1/speech` — synthesize speech on the server

- **Auth:** §1.2.
- **Body:** `{"voice": str, "text": str}`. Use a server voice identifier from §17 and 1 to 2000 characters of text.
- **Response 200:** `Content-Type: audio/pcm` and `X-Shaft-Sample-Rate` in Hz. The body streams raw signed
  16-bit little-endian mono PCM as the engine generates it. The connection closes at the end. Closing the
  client connection cancels generation.
- **Before audio:** `400 bad_request` for an invalid body, `409 refused` for an unknown voice or an engine
  that is off, and `503 unavailable` with the reason if the engine fails or is still busy after 10 seconds.
  If the engine fails after audio starts, the chunked stream ends in an invalid chunk, so the client reports an error:
  what was played is not the whole sentence.

The request carries no tone. When the instance gave the sentence one in a spoken reply (§17, `emotion`), the server
finds it again from the text and the voice, for an hour after it was written. A sentence it does not find is neutral.

Italian server voices can switch to English for clear English clauses in the same request, preserving the selected voice.
Pocket uses its Italian model for those clauses if its English model or voice is unavailable.

### 6.4 `POST /app/v1/chat/<n>/voice/heard` — how long a spoken turn took

Call once per spoken turn, when the first sound of its answer plays (the instance's own words, not a status line).

- **Auth:** §1.2.
- **Body:** `{"cid": str, "mid": str, "turn_end_s": number, "total_s": number, "marks": object}`. `mid` is the message's
  (§5). All times start at the operator's last word: `turn_end_s` ends when the turn was sent, `total_s` at the first
  sound. `marks` is optional: `taken_s` (the server took the turn), `text_s` (the reply's first text), `sentence_s` (its
  first sentence, ready to be said).
- **Response 200:** `{"kept": true}`. The answer's `timing.lines` (§4.6) then begin with it.
- **Errors:** `400 bad_request`, `404 not_found` if the chat has no such spoken message. A second report of the
  same message keeps the first timing.

### 6.5 `POST /app/v1/chat/<n>/voice/position` — where playback was interrupted

Send before `/stop` (§7.2), or on its own if the reply has already finished. Voice mode need not be enabled.

- **Auth:** §1.2.
- **Body:** `{"cid": str, "reply": str, "before": str, "heard": str, "cut": str, "cut_heard": str, "why": str}`.
  `reply` is the stream's reply id (§6.1). `before` is the Markdown source of earlier steps played to the end,
  joined with blank lines. `heard` is the source prefix of the current step already played. `cut` is the source of
  the sentence interrupted, or `""` between sentences. `cut_heard` is its estimated source prefix played (empty when
  unknown or nothing played). `why` is `"speech"`, `"stop"`, `"end"` or `"sound"` (playback broke off on its own).
- **Response 200:** `{"kept": true}`. The first report for a reply wins, even when it reports the whole answer heard.
- **Errors:** `400 bad_request` for invalid fields, strings that cannot be encoded as UTF-8 or strings over 100000
  characters, `404 not_found` if the reply is neither running nor saved in the chat.

The written answer stays readable in the feed, with a `spoken` field (§4.4) when playback was interrupted. When
Stop left no saved answer, the text heard aloud becomes its content. The instance reads the heard text and an
interruption marker. For `why: "speech"`, `"stop"` or `"sound"`, requests omit the remaining written text if at least one
subsequent operator turn exists and every message in those turns was spoken. A voice warm-up before the next
operator turn also omits it. Hidden and retried turns do not count. Otherwise requests include the remainder below
`[Written in the chat, not heard aloud:]`, as `read_thread` always does. The boundary matches whitespace runs and
ignores the Co-work tag. An unmatched prefix has `chars: null`. The marker notes when code blocks or tables were
only announced aloud. For `"sound"`, the marker says the sound broke off without an operator interruption.

In the car, a pause often is not the end of a message. When a message spoken there (`surface.on: "carplay"`, `voice=1`)
is answered and the report says `why: "speech"` with nothing heard, the next message spoken there goes on with it, if the
operator spoke again within 3 seconds and Talk was not closed since. Never when either is a word or phrase that stands by
itself ("no", "stop", "ok", "never mind", "basta", "lascia stare": `supervisor/spoken_words.py`), and a Google Chat draft
made since the first piece still waits for a later message before it can be sent in words. Both
are kept as sent. The instance is given the second one whole, from the start of the first, with a marker that says so
and lists the work the cut answer had started, which it must not do again. This holds however many times in a row. A
typed message, or one from another screen, is a message of its own. `spoken.line` then says "You went on speaking:
answered together with what you said next".

When the chat is idle, the server prepares a fresh model session in the background with the updated conversation,
except for `why: "end"`, cleared or retried turns, or if Talk has since closed.

### 6.6 `POST /app/v1/chat/<n>/voice/log` — audio observations

- **Auth:** §1.2.
- **Body:** `{"cid": str, "rows": [object]}`, at most 50 rows. Each row requires `kind` (`"barge"`, `"echo"`,
  `"stop"`, `"add"`, `"resume"`: a sound that was no word held the speech, which then went on; or `"audio"`: a row about
  the audio itself, below). Other retained fields
  are `state`, `heard`, `playing`, `route`, `words`, `matched`, `lag_s`, `held_s` (how long it was held), `confidence`
  (the transcriber's, 0 to 1), `sound` and `sound_sure` (a cough, laugh or the like that the app's sound classifier
  heard there, and how surely, 0 to 1), `decided` (`"words"` or `"sound"`: what settled it, on a row with `held_s`),
  `level_db`, `volume` and `at_s`. Strings are cut to 300 characters and numbers must be finite. Unknown keys are dropped.
- **The audio's state**, on every row, numbers and settings only: `app` (version and build), `cancelling` (echo
  cancellation on and not bypassed, read back from the engine), `agc` (the system's automatic gain), `mode` (the audio
  session's), `mic_mode` (Control Center's), `restarts` of the engine, `repairs` (echo cancellation found off and turned
  on again), `playing_s` and `resumed_s` (since the speech began, and since it last went on after being held). `echo_share`
  is how much of the microphone's movement the playback explains, 0 to 1: near 0 for another voice, high for the app's
  own. `echo_db` is that echo's loudness against the playback, and `echo_lag_s` its delay, both given from a share of 0.25;
  `play_db` the playback's level. The last three are of the last two seconds.
- **`"audio"` rows** add `why`: `start`, `restart`, `route`, `repair` (the engine started or ran again), `reset`
  (made anew after iOS restarted its audio services), `interruption` (began, or ended),
  `spoken` (the app stopped speaking: `echo_share` is then the mean of `looks` readings and `echo_max` the highest) or
  `trial` (the Echo check in an iPhone's voice settings: also `step`, the `words` heard, how many of them it had said
  itself (`matched`) `of` how many, whether "wait" was heard, `waited`, and in a row of its own, step
  `clicks`, whether the operator heard clicks). They hold no words: the server drops `heard`, `playing` and any string that
  is not one of its labels. The app sends them in a
  request of their own, which a server from before them refuses.
- **Response 200:** `{"kept": n}` with the number of rows saved. The server periodically trims to the latest 5000 rows in
  `voice_audio.jsonl` under the supervisor's state directory, with `ts`, `instance` and `chat` on each row.
- **Errors:** `400 bad_request` for an invalid body or row, including strings that cannot be encoded as UTF-8.
  `404 not_found` if the chat does not belong to this instance.

### 6.7 `POST /app/v1/chat/<n>/voice/results` — cycle results to read aloud

Poll every 3 seconds while Talk is open. Use one session ID from opening Talk until it closes.

- **Auth** (§1.2). Voice mode must be on for the instance, or Co-work must be enabled for the chat.
- **Body** `{"cid"?: str, "session": str, "said"?: [str], "over"?: bool}`.
  Omit `cid` or send `"from"` for Main. `session` is 1 to 64 ASCII letters, digits or hyphens.
  `said` lists up to 50 message file names whose playback finished. The server ignores names that
  do not identify results in this chat. Send `over: true` on closing Talk, with any final acknowledgments.
- **Response 200** `{"results": [{"file": str, "text": str}]}`. Up to 20 unseen results, oldest first.
  These are messages the cycle sent to this chat while Talk was open in it, not said, read or notified yet: also
  one left unsaid by a Talk closed in the last 10 minutes. The server omits cancelled messages. A message with
  files and no text is notified at once instead.
  A result may appear again until the server gets its acknowledgment. The app uses `file` to avoid playing it twice.
  Closing Talk, polling a closed session, or targeting a missing or ended chat returns `{"results": []}`.
- **Errors** `400 bad_request` for invalid fields, `409 refused` when voice mode and Co-work are off.

An eligible notification waits while Talk is open. Closing Talk or going more than 20 seconds without a poll
releases it if the operator has yet to see or hear the result.

Several devices can have Talk open in one chat: each keeps it open with its own session and closes only itself. A
result is given to one of them, and to another only when that one closes or has not asked for 20 seconds.

A response names every result this session may still say. Drop those not begun that it does not name (read, said
elsewhere, notified, or the chat was cleared), and all of them when a poll fails or the last answer is over 15
seconds old, counting sleep. `text` ends with the choices of a question. If `said` cannot be stored the answer is
`500 internal`: send it again.
With no device and no Telegram to notify, a result not heard shows as a notification on the server's Mac.

## 7. Chat actions

All take JSON and answer `{"said": str}` unless said otherwise; a refused one answers `409 refused` with the reason.
`cid` must be a chat of `<n>` (`404 not_found` otherwise).

### 7.1 `POST /app/v1/chat/<n>/unqueue`

`{"mid": str, "cid"?: str}`: cancel a queued message in that open thread. Without `cid`, cancels the queued message in Main. `{"said": "queued message cancelled"}`, or `{"said": "already cancelled"}`. One that already went (the reply ended and it became the next turn) is refused, `409 refused` "already sent: <n> has it now, so it can't be cancelled".

`POST /app/v1/chat/<n>/requeue` `{"mid": str, "text": str, "cid"?: str}`: edit a queued message's words; its files
stay. Under the same locks the end of the reply takes to send the queue, so the edit either lands before it is sent or
is refused: `409 refused` "already sent: <n> has it now, so it can't be edited" (also "no longer queued (cancelled)",
and an empty message without files: "Cancel takes it back"). `{"said": "queued message edited"}` or
`"queued message unchanged"`.

### 7.1.1 `POST /app/v1/chat/<n>/uncycle`

`{"mid"?: str, "file"?: str}`: cancel a Next-cycle note by its page message ID or inbox file name.
When both are present, `mid` selects the note. Returns `{"said": "next-cycle note cancelled"}` or
`{"said": "already cancelled"}`. A running cycle or reply refuses cancellation with `409 refused`.
A note whose inbox file is gone is also refused: "already read in a cycle: it can't be cancelled".
The operator feeds keep the cancelled note; instance dialogue excludes it. Attachments remain stored.

`POST /app/v1/chat/<n>/recycle` `{"mid"?: str, "file"?: str, "text": str}`: edit a Next-cycle note's words (its files
stay), with uncycle's checks: the instance's run lock held, no cycle alive, its inbox file still there. The inbox file is
rewritten (its header kept) and the log gets a row update (`edited`, folded into the note's row as `cancelled` is).
`{"said": "next-cycle note edited"}`, `"next-cycle note unchanged"`, or `409 refused` with the reason ("already read
in a cycle: it can't be edited", a running cycle or reply, a note that did something when sent).

### 7.2 `POST /app/v1/chat/<n>/stop`

`{"cid": str}`: stop the running reply; the conversation stays open. `200 {said, reply}`: `reply` is the stopped
reply's id as its stream events name it (§6.1), so a voice session that stops a reply before hearing any of it leaves
that stream unspoken. Report the spoken position (§6.5) before stopping. A message sent while the reply is still
stopping is not an interjection: it waits for the stop and starts the next reply, as `mode=queue` would (`said`:
"<n> answers this once its reply stops"). `409 refused` "no reply is running".

### 7.3 `POST /app/v1/chat/<n>/end`

`{"cid": str}`: archive the thread now (journal write-up requested). Returns `{"said": "archived: journal write-up requested"}`, or
`{"said": "archived"}` when the API conversation was already closed.
Refused while it replies, or when it is already over. `{"cid": str, "if_empty": true}` archives it only while it is
still empty (the thread row's `empty`, checked again under the lock): `409 not_empty` otherwise, and nothing is archived.
The apps send it when they archive an empty thread without asking, and ask first on `not_empty`.
Archiving keeps custom group membership (§3.2).

### 7.3a `POST /app/v1/chat/<n>/reopen`

`{"cid": str}`: move an archived thread back among the open ones (`web_chat.reopen`). Every message stays intact,
`ended` and `ended_why` are cleared, and the next reply reads the full conversation. Auto-archive remembers threads
it closed and does not archive a reopened thread on its own again. A reopened thread returns to its custom group
if the group still exists.

- **Response 200:** `{"said": "reopened: go on where you left off"}`, or `{"said": "already open"}` when the thread is already open.
- **Errors:** `404 not_found` for an unknown or foreign chat.

### 7.4 `POST /app/v1/chat/<n>/clear`

`{"cid": str}` (a thread's id, or `"from"` for Main): Clear conversation — it starts fresh where it is. Its
conversation so far is ended at the API (journal write-up requested), the next reply's request carries only what
comes after, and its feed starts with a `cleared` item (§4.4: `{key: "cleared-<i>", type: "cleared", ts}`), what came
before counted in `earlier` and returned with `all=1` (a `cleared` item where each clear was). Nothing is deleted:
`read_thread` and the transcripts keep all of it, and the thread stays open in its place. `{"said": "cleared: journal
write-up requested · …"}`. Refused (`409 refused`) while it replies, for an ended thread, and with nothing said since
its last clear. Other threads are untouched. A new thread is §7.7: it ends nothing.

### 7.5 `POST /app/v1/chat/<n>/seen`

`{"version": str, "cid"?: str}`: this device has shown the selected feed up to that version (the app sends it when the newest item's end is
on screen in a window that shows the chat: on the Mac also one beside another app's window in front).

`cid` is a chat id or `"from"`. Omitted, it means the shown chat, as in older builds.
Only that feed is marked. An unknown chat or one belonging to another instance returns `404 not_found`.

- **Response 200:** `{"unread": false, "badge": int}`: the badge to set now.
- **`409 stale_version`**, with the current `version` in `error`, when `version` is not the feed's current one: the
  feed moved since the app drew it, so the app must not mark what it has not shown. Not an error to show: send `seen`
  again once the end of the newest item in the new version is on screen.
- The native client retries failed requests after 2, 4, 8, 16, then 30 seconds, capped at 30 seconds, reading the current
  feed version on each attempt. It cancels retries when the newest item's end leaves the screen, or the chat is covered or no longer shown.

### 7.6 `POST /app/v1/chat/<n>/away`

`{"at"?: number or null, "cid"?: str}`: the selected feed left the screen (the app went to the background, the phone locked, the
operator opened another chat). Pushes for it reach this device again at once rather than after `WATCH_S`
(`web_chat.unwatch`). `cid` is a chat id or `"from"`; omitted, it means the shown chat.
Only that feed loses its watching mark. An unknown or foreign chat returns `404 not_found`. Send device Unix milliseconds in `at` to stop an older held poll from marking it watched again. `{"ok": true}`.

### 7.7 `POST /app/v1/chat/<n>/new`

`{"title"?: str, "fork"?: {"cid": str, "key": str}, "group_id"?: str or null}` creates an open thread and leaves
other threads open. A non-null `group_id` places the new thread in that custom group on creation, including forks.
A group that has been deleted returns `409 refused` and creates no thread.
Titles are stripped, joined onto one line, and limited to 80 characters. An omitted or blank title uses
the first message once sent, or "New thread".

To fork, send the source thread id or `"from"` for Main in `fork.cid` and the feed item key in `fork.key`.
A fork with no title uses a short title from the first non-empty line of the source message.
The new thread keeps up to 4,000 characters of the message and up to six preceding messages
(600 characters each) for the instance's reply.
The source item must be a `user`, `assistant`, `sent`, or `later` item with text. An unknown key or an item
that cannot be forked returns `409 refused`. An unknown or foreign source thread returns `404 not_found`.

Response 200: `{"chat": {"id": str, "title": str}, "said": "thread created"}`.
An unknown instance answers `404 not_found`.

### 7.7a `POST /app/v1/chat/<n>/cowork`

No fields. Returns the instance's open Co-work thread for the server's local day, titled "Co-work 14 Dec".
The day's first call reuses an open, empty Co-work thread from an earlier day if one exists, updating its day,
title and creation time. Otherwise the first call creates a thread. Later calls return the same thread while it
is open. Response 200: `{"chat": {"id", "title"},
"said": "today's Co-work thread"}`. A spoken (`voice=1`) message sent from the Mac, or by an app that names no
`surface`, tells the instance it is in Co-work. From any other screen it is an ordinary Talk: the instance is not told
the operator is at his Mac, and the answer carries no `delivery`; tags it writes anyway are taken out, and a `[note]`
section beside speech stays unspoken. In Co-work the answer can
begin with `[done]` for a short confirmation, `[voice]` for speech, or `[note]` for reading later. A later `[note]`
starts a section for reading. A later `[voice]` or `[done]` resumes speech. An answer that
is only a note, also after "let me check" and a tool call, is read in full in Talk, in CarPlay and on the Watch, so that
they never leave him without it.

On Mac, Co-work plays a soft tick during quiet while waiting for the first reply sound, starting eight seconds
after the last word. Turn it off with **Waiting sound** in Co-work settings.

The running and saved answers show every section with the tags removed. The first tag sets `delivery` on a
completed spoken reply; a note before something to say does not count. With no leading tag, short plain speech
is `voice` and other answers are `note`. A bare tag is `done`. A `[voice]` reply with only written details is `note`. Typed replies and partial replies also have their
tags removed. Only completed spoken replies in Co-work carry `delivery`.

The spoken `draft` events begin each step with its tag, spelled `[voice]`, `[done]` or `[note]`, and skip note sections,
before or after speech. A step that is only a note sends its bare tag. When the reply has ended well and its answer (the last
step) is only a note, or came without a draft after other drafts, it follows whole as one more `draft`, before `answer`: a
note is said only then. One before a tool call never is, nor any after a failure or a cut.
The assistant item and the stream's final `answer` include `aloud` when the speech text differs from the display text.
A reply that failed or was stopped while it wrote only a note is shown and not read: its `aloud` is `""`.
Messages queued while a reply runs become one user turn whose item lists each message's id in `mids`.
The warm conversation stays up `SHAFT_COWORK_SESSION_IDLE_S` (1800) between requests.

### 7.8 `POST /app/v1/chat/<n>/rename`

`{"cid": str, "title": str}`: rename an open thread. Titles use the same normalization as `/new`.
Response 200: `{"said": "thread renamed"}`. Blank titles and ended threads answer `409 refused`.
An unknown instance or a chat that does not belong to it answers `404 not_found`.

### 7.9 `POST /app/v1/chat/<n>/card`

Send `{"cid": str, "id": str, "op": "close"|"reopen"|"artifact"}`. Use `"from"` for Main.
The 200 response is `{"card": {...}}` with the same card fields and timestamps as the feed (§4.2).
Closing records `"operator"` in `closed_by`. Reopening clears both closure fields.
`"artifact"` makes the card's text an artifact (`notes/artifacts/<slug>/index.md`). The card stays active: its `body`
becomes one line that says so and `open` names the artifact. Offer it only when `open` is `""`.

An invalid body returns `400 bad_request`. An unknown chat or card returns `404 not_found`.
An ended chat, a reopen when four cards are already active, or `artifact` on a closed card or one whose `open` is set
returns `409 refused`. A server older than this operation answers `400 bad_request`.

### 7.10 `POST /app/v1/chat/<n>/react`

`{"cid": str, "k": int, "emoji": str}` for a `user` or `assistant` item (the feed's `chat.id` and the item's `k`), or
`{"file": str, "emoji": str}` for a `sent` or `later` item: the operator's reaction on it (§4.5a). `emoji` is one emoji;
`""` takes the operator's reaction back.

- **Response 200:** `{"ok": true, "reactions": [...]}`, the item's reactions now. Held feeds are woken at once.
- **`400 bad_request`** without `emoji`, or without `cid` and `k` or `file`; **`409 refused`** for a message not in
  this instance's chat, one that cannot hold a reaction (the hidden opening, a retried try), or an `emoji` that is not
  one emoji.

### 7.11 `POST /app/v1/chat/<n>/model`

`{"cid"?: str, "model": str, "effort"?: str, "once"?: bool}`: pick a model and optional reasoning effort for the next
message (`once: true`) or for the conversation from the next message on (`once: false`, default) (`web_chat.set_model`).
Omit `cid`, or send `""` or `"from"`, for Main (creates Main if it does not exist yet). Send `model: ""` to clear the
pick and return to the instance's own model. The instance's `config.env`, cycles, sleep, and other conversations do not
change. A reply already running keeps the model it started with; a message sent for a different model while a reply runs
is queued for its own reply instead of interjected.

- **Response 200:** `{"said": "<what> answers your next message"}` or `{"said": "<what> answers this conversation"}`.
- **Errors:** `400 bad_request` when `once` is not a boolean or `cid`, `model`, or `effort` is not a string;
  `409 refused` for an archived thread, an unavailable model, a model on SHAFT's own local server that is not the
  instance's own (`chatmodel.pick`), or an effort the model does not take.

### 7.12 `GET /app/v1/chat-models/<n>`

The models and efforts offered by the chat's model menu (`chatmodel.menu`).

- **Response 200:** `{"own": {"model": str, "name": str, "effort": str | null}, "backends": [{"id": str, "label": str}], "choices": [{"model": str, "name": str, "backend": str, "efforts": [str]}]}`.
- `choices` lists the instance's own model and every available model grouped by backend, each with the efforts it takes
  (`[]` when it takes none). Models on SHAFT's own local server (`backend` `"local"`) and `"other"` models are omitted
  unless they are the instance's own model.

### 7.13 `POST /app/v1/receipts/<n>`

Send a JSON object with an `events` array of 1 to 100 events. Each event identifies a `sent` message with
`{"file": "<message_file>.md"}` or an `assistant` reply with `{"cid": "from", "k": 3}`. Main's actual
`web-…` ID also works. Include `state` (`shown` or `read`) and, if available, `at` (ISO 8601 with an
offset). The server uses its clock when the time is absent, invalid, in the future or before the message.

The source comes from the paired device's platform. Paired iOS and macOS apps can include `"source": "watch"`
on events they relay for a Watch. Other source claims are refused with `400 bad_request`. Unknown targets and
messages outside the instance's messages to the operator are skipped.

A successful request returns `200 {"ok": true, "recorded": n}` with the number of new rows. The first event
for each message, state and source keeps its time. A retry can send the same events with their original times.
The web equivalent is `POST /receipts/<n>`, with the page's CSRF token.

## 8. Files

### `GET /app/v1/file/chat/<cid>/<k>/<j>`

### `GET /app/v1/file/message/<file>/<j>`

A file the operator sent with a turn (`<k>` the turn, `<j>` its index in `attachments`), or one a logged message
carries (`<file>` URL-encoded). Served through `web._serve_attachment`: only paths a message names, inside an
instance's folder or the operator's inbox attachments, read without following a link.

- **Response 200:** the bytes. An image (by its magic bytes: JPEG, PNG, GIF, WebP) as `image/*`,
  `Content-Disposition: inline`; anything else as `application/octet-stream`, `attachment`, with the file's name
  (`filename*=UTF-8''…`).
- **Optional query parameter** `preview=<pixels>` requests a smaller image for display. The server clamps the
  longest edge to 64–1600 pixels. JPEG previews stay JPEG. PNG, WebP, HEIC and still GIF previews use PNG.
  The server returns the original for files at most 150 kB, images already within the requested dimensions,
  animated GIFs, other files, and when it cannot produce a smaller preview. The feed's `bytes` field describes
  the original. Omit `preview` when opening or saving the original.
- **Errors** include `400 bad_request` for a `preview` value that is not a positive integer and `404 not_found`
  for a missing turn, index, message or file, or a file that is not a plain file.

### `GET /app/v1/file/instance/<n>?path=<path>`

The current bytes of a file in the instance's folder. Send the relative path as a URL-encoded query value.
This route uses the web Files reader (`web._instance_file`), including the same exclusions, no-follow lookup,
regular-file check and 100 MiB size limit.

- **Response 200:** the bytes as `application/octet-stream` with `Content-Disposition: attachment`, the file's
  URL-encoded name (`filename*=UTF-8''…`) and `Cache-Control: no-store`.
- **Errors:** `403 forbidden` (the path is unavailable, including a missing file), `404 not_found` (unknown
  instance) or `413 too_big`.

## 9. Feedback

### `POST /app/v1/feedback/<n>`

This route rates an answer, a sent message, or a cycle record. It uses the same rules as the web route.
See [Reply feedback](web-and-api.md#reply-feedback).

- **Request (JSON):**

  | `op` | Other fields | |
  |---|---|---|
  | `rate` | One target below, `thumb: "up"\|"down"`, optional `reason` (at most 2000 characters), optional `about: "delivery"` for a thumbs down on a chat reply or message | a new rating (it replaces this target's) |
  | `clear` | `id` | remove the rating |
  | `send` | `id`, `reason` (optional: an updated reason makes a replacement plain rating first) | a plain thumbs down on a reply of the open chat waits for the next message. Other ratings go to the inbox |
  | `unpend` | `id` | keep it but take it off the next message |

  A chat target takes `kind: "chat"`, `cid`, and `k`. A message target takes `kind: "message"` and `file`.
  A cycle target takes `kind: "cycle"` and `ts`, the raw `id` from §16 in `YYYY-MM-DDTHH:MM:SS` form.
  Use the cycle target for cycles, sleep, and reflections. Both thumbs go straight to the inbox on send.
  `unpend` only applies to plain chat feedback.

  For **Notification not needed**, rate with `about: "delivery"` and `reason: "Notification not needed"` and send
  using the new id. The reason is included for older servers. An older server records an ordinary thumbs down
  with that reason. The current server fixes the reason to this text, even on send. Unknown values of `about`,
  or delivery feedback on a thumbs up or cycle, return 409.
  Clearing or replacing a sent delivery rating withdraws the note if it can still be cancelled. Otherwise a
  correction goes to the inbox. The response's `said` describes what happened.

- **Response 200:** `{"said": str, "id": str or null}`: `id` is the current rating (a replacement after `send` with a
  new reason), null after `clear`. For a cycle target the answer also has `rating`: its rating as it now stands (§16.2),
  null after `clear`. A chat's or a message's comes with the feed.
- **Errors:** `400 bad_request`; `409 refused` ("That rating is no longer current for this instance.", "That feedback
  was already delivered.", "That feedback is already queued for your next message.", "Only an assistant reply can be
  rated.", "That cycle does not belong to this instance.").

```json
// {"op": "send", "id": "f-6a0c2e4b8d1f3a5c7e9b0d2f", "reason": "Exactly the summary I wanted"}
{"said": "Feedback delivered to its inbox.", "id": "f-6a0c2e4b8d1f3a5c7e9b0d2f"}
```

## 10. Documents and comments

The instance's `notes/docs/` (the web's documents panel). Paths are relative to `notes/docs/`, with `/` between
folders and ending `.md`; they go in the query (`?path=`), URL-encoded.

### 10.1 `GET /app/v1/docs/<n>[?cid=<cid>]`

Every document, flat; the app groups them into folders, sorts and sizes them (the web's `docs_panel`).

| Field | Type | |
|---|---|---|
| `dir` | str | `"notes/docs"` |
| `max_bytes` | int | 262144: a larger document can only be downloaded (§10.3) |
| `can_rename` | bool | true: the operator can name a document (§10.5.3); absent from an older server |
| `archive` | object | `{"docs": {"<path>": "<document id>"}, "folders": [path], "readers": [{instance, level, via}]}`: which of these documents are in the archive (§10.15), which folders are kept (`""` is all of `notes/docs/`), and which other instances see at once what enters from a kept folder: name them before keeping one. `readers` is absent from older servers; `null` when the archive cannot be read now; absent from an older server. Offer the archive only when it is there |
| `docs` | list | `{path, title, bytes, mtime, sha, too_big, open_comments, in_chat, comments_rev, favorite, pinned, changed}` |
| `path` | str | |
| `title` | str | the operator's name, else the file name with its extension; absent on an older server |
| `bytes` | int | |
| `mtime` | timestamp | |
| `sha` | str | its content's SHA-256 (hex); `"too-big"` when `too_big` |
| `too_big` | bool | over `max_bytes` |
| `changed` | bool | the current version has not been seen by the operator on any device (§10.13) |
| `open_comments` | int | open comment threads on it ("💬 2") |
| `in_chat` | bool | a reply of the chat (`cid`, else the current one) created or changed the document (the "changed in this chat" mark, separate from the shared "new" dot `changed` in §10.13) |
| `comments_rev` | str | revision of its comment threads: moves at every post, edit or resolve. `""` when it has none |
| `favorite` | bool | starred by the operator (§10.5.1), on every device; absent from a server before favorites, which offers no star |
| `pinned` | bool | pinned to the sidebar (§10.5.2); absent from a server before document pins, which offers no Pin |

`500 internal` "documents not readable: …" when the folder cannot be read.

### 10.2 `GET /app/v1/docs/<n>/doc?path=<p>[&cid=<cid>]`

One document, with its comment threads.

| Field | Type | |
|---|---|---|
| `path` | str | |
| `title` | str | the operator's name, else the file name with its extension; absent on an older server |
| `text` | str | its Markdown |
| `sha` | str | what a save or delete must send back |
| `in_chat` | bool | as in the list |
| `threads` | list | open threads first, then resolved, each in creation order (below) |
| `overwritten` | object or null | lines the operator wrote that a later write of the instance dropped (the web's warning), null when none: `{lines, ts, diff, text}` — how many lines, when they saved, the unified diff of their version against now, and their whole version (Restore yours = save `text` with the current `sha`) |
| `history` | bool | true: the server keeps versions (§10.7). Absent on an older server: show no History |

`POST /app/v1/docs/{n}/overwritten` takes `{"path": "plan.md", "cid": "<conversation id>"}`.
Omit `cid` to use Main. It returns `{"said": "ignored"}`, even if there is no saved version to dismiss.
The next document response for that conversation has `overwritten: null`. A later operator save can trigger a new warning.

A thread:

| Field | Type | |
|---|---|---|
| `id` | str | `c<n>` |
| `doc` | str | |
| `by` | str | `"operator"` or the instance's name |
| `state` | str | `"open"` or `"resolved"` |
| `created` | timestamp | |
| `anchor` | object or null | null: on the whole document. Else `{exact, prefix, suffix, start}`: the text it is on, up to 32 characters either side, and its offset — all in the document's **rendered** text (the web's `comments.js`: the visible text of the rendered Markdown, offsets in UTF-16 code units). `place` says where it is now |
| `place` | object or null | where that text is in the `sha` of this response, followed through the versions kept (§10.7). Null: they do not tell. For text of an artifact's page it is where the app last told it is (§10.8.0). Absent: on the whole document or artifact, on a deck, from an older server, or not followed to this version; look `anchor` up instead. Else `{how, exact, prefix, suffix, start}`, `exact` being the text to go to, in the server's rendering, whose white space between blocks can differ from the app's. `how`: `same` (the words are there), `rewritten` (`exact` is what replaced them), `removed` (`exact` is the paragraph around or after the point they left), `near` (`exact` is only the neighbourhood). The last two are never shown as the commented passage |
| `doc_changed` | bool | the document changed since the comment ("the document changed since this comment") |
| `posts` | list | below, oldest first |
| `unsectioned` | list of str | chat turns that answered it without a `### c<n>` section, as `"<cid>#<k>"` ("answered in the chat, without a section →": opens that turn, key `a<k>`) |

A post:

| Field | Type | |
|---|---|---|
| `pid` | str | |
| `by` | str | `"operator"` or the instance's name |
| `text` | str | Markdown |
| `ts` | timestamp | |
| `unsent` | bool | unsent and unanswered (`doc_comments.delivered` false): only such a post can be edited, deleted or sent ("not sent") |
| `sent` | str or null | how it was sent: `"<cid>#<k>"` (a chat turn), `"inbox/<file>"` ("⏾ for its next cycle", file = a message file), `"message:<file>"` ("in a message") |
| `turn` | str or null | the instance's own post: the chat turn or message that wrote it, same forms |
| `seen` | str or null | answered from the copy without being sent: the turn that answered it |
| `suggestions` | list | changes the post's author proposes (§10.8), `[]` for none. `text` may then be `""` |

- **Errors:** `404 not_found` (not there any more); `409 too_big` (download it: §10.3); `409 refused` (a path that
  is not a document's).

```json
{
  "path": "ledger.md", "text": "# Ledger\n\nNet daily totals are rounded once, at the end.\n",
  "sha": "3b9f0c…e41a", "in_chat": true, "overwritten": null,
  "threads": [
    {"id": "c3", "doc": "ledger.md", "by": "operator", "state": "open", "created": "2026-11-03T13:50:12+01:00",
     "anchor": {"exact": "rounded once, at the end", "prefix": "Net daily totals are ", "suffix": ".", "start": 28},
     "place": {"how": "same", "exact": "rounded once, at the end", "prefix": "Net daily totals are ", "suffix": ".", "start": 28},
     "doc_changed": true, "unsectioned": [],
     "posts": [
       {"pid": "p-1e2d3c4b5a697887", "by": "operator", "text": "Per account or overall?", "ts": "2026-11-03T13:50:12+01:00",
        "unsent": false, "sent": null, "turn": null, "seen": "web-3f9a1c0d7e2b4a65#1"},
       {"pid": "p-9a8b7c6d5e4f3021", "by": "example", "text": "Per account, then summed.",
        "ts": "2026-11-03T14:01:12+01:00", "unsent": false, "sent": null, "turn": "web-3f9a1c0d7e2b4a65#1", "seen": null}]}
  ]
}
```

### 10.3 `GET /app/v1/docs/<n>/raw?path=<p>`

The document's bytes as a download (`text/markdown; charset=utf-8`, `attachment`),
up to `SHAFT_FILE_READ_MAX_MB`. This can download a document too large for the text
view. Exceeding the raw-read limit currently returns `500 internal`, not `409 too_big`.
`404 not_found` when it is not there.

#### `GET /app/v1/docs/<n>/word?path=<p>`

Convert the document to Word on the server. Returns `200` with DOCX bytes
(`application/vnd.openxmlformats-officedocument.wordprocessingml.document`) and an attachment
filename formed from the file stem and `.docx`.
Footnotes (`[^1]`) become Word footnotes.

#### `GET /app/v1/docs/<n>/google` and `POST /app/v1/docs/<n>/google`

GET returns `200` with `{"accounts": [{alias, email, ready, why}]}`. An account is ready when its login
grants `drive.file`. POST takes `{"path": str, "account": str}`, where `account` is the alias. The
server converts the Markdown to Word and imports it as a new Google Doc with the file stem as its title.
POST returns `200` with `{"url": str}`.

Both exports use the document text limit from §10.2. They return `400 bad_request` for missing or
invalid request fields, `404 not_found` for a missing document, `409 too_big` for a document over
that limit, and `409 refused` for a refused path. A Word conversion failure returns `500 internal`.
Google export also returns `409 refused` for an account error and `502 google` for a Google API error.

### 10.4 `POST /app/v1/docs/<n>/save`

Edit a document, or create one (`web._save_doc`: `shaft docs set` with its compare-and-set). The instance hears of it
at once while it replies, else with the operator's next message.

- **Request:** `{"path": str, "text": str, "sha": str, "dir": str, "cid": str}`. `sha`: the one the app read; `"none"`
  to create. `dir` (optional): a folder the new document goes in. `.md` is added when missing. `cid` (optional): the
  conversation the document is open in; the save is recorded there (its overwritten-lines notice, §10.2), else in Main.
- **Response 200:** `{"said": str, "path": str, "sha": str}`: the path as stored and the new sha ("saved · example gets
  the change with your next message").
- **`409 stale`**: the document changed since the app read it (or, creating, it exists). `error.sha` is what it has now
  and `error.diff` what it has that the app's text has not (`yours` → `now`); both null when creating. Save again with
  `error.sha` to replace it with the app's text knowingly, or take its version.
- **`409 refused`**: a bad path or folder, too large, the CLI refused it.

For autosave, send the editor's starting text as a string in `base`. The server merges the edit into the current
document and ignores `sha`. Give each save a `save_id` of its own and send it again with the same text and `base` when
no answer came: a save that is in already is not merged twice (the last 20 of a document are known). If the text has
changed since, first ask with that `save_id` and `text` equal to `base`: nothing is changed, `known` says whether that
save is in, and one that is not no longer goes in should it still arrive. Tell the next save from the text of the one that is in, else
from the old `base`. Autosave requires an existing document. The response
always includes the resulting `text`, the total number of `conflicts`, and the first 20 instance snippets discarded in
`dropped`. The operator's text wins in conflicts. While the instance replies, autosave interjects at most once per 20
seconds per conversation and document.

### 10.5 `POST /app/v1/docs/<n>/delete`

`{"path": str, "sha": str}` → `{"said": str}` ("deleted · …"). `409 stale` when the sha is not current; `409 refused`
when it is not there any more. Deleting a document takes its star (§10.5.1) off, unpins it (§10.5.2) and forgets
its name (§10.5.3).

### 10.5.1 `POST /app/v1/docs/<n>/favorite`

`{"path": str, "favorite": bool}` → `{"path": str, "favorite": bool}`: star the document as a favorite (`true`, the
default) or take its star off; either is idempotent, and every device sees it at its next list (§10.1). The apps and the
web show a ☆/★ on each document and a Favorites filter: every starred document, whatever its folder. `404 not_found`
when starring a document that is not there (any more); `409 refused` for a bad path; `400 bad_request` when `favorite`
is not a bool. A star whose document is gone is not listed.

### 10.5.2 `POST /app/v1/docs/<n>/pin`

Pin one document to the sidebar, or unpin it: body `{"path": str, "pinned": bool}` (`pinned` defaults to true). It
joins the artifacts' pins (§10.9) in one list for every device, the last pinned first: `GET /app/v1/instances` lists
both in `sidebar_pins` (§3), and the answer is `{"pins": [...], "sidebar_pins": [...]}` as there. Every client shows a
pinned document under **Pinned**. The apps open it over the whole detail pane, in place of the chat (on the Mac in a
tab), as its pop out shows it (editor, modes, comments beside it); its Reply quotes the passage in the instance's Main. The web opens it in
its instance's chat (the chat already open when it is that instance's), in the Documents panel. A pin is not a favorite (§10.5.1): the star marks a document in its instance's
Documents, the pin puts it in the sidebar.

A pin is hidden while its document is missing and comes back with it; deletion by the operator (§10.5) forgets it.
`404 not_found` when pinning a document that is not there, `409 refused` for a bad path, `400 bad_request` for a
`pinned` that is not a boolean.

### 10.5.3 `POST /app/v1/docs/<n>/rename`

Body `{"path": str, "title": str}`. Name the document as the operator wants it shown in the list, the sidebar pins,
its page and every pop out, on every device. The supervisor keeps the name apart from the document's file. Its path,
links, comments, pins, favorites, history, sha and mtime stay the same. An empty title or the file name gives the
document back its file name. A document too big to show can still be renamed. The title is one line of at most
120 characters (runs of spaces become one).
Returns `200 {"said": "Renamed to <title>.", "path": str, "title": "<title shown now>", "pins": [...],
"sidebar_pins": [...]}`. The instance receives a notice with the next operator message or at its next cycle.
`400 bad_request` for a missing path or invalid title, `409 refused` for a bad path, `404 not_found` for a missing
document.

### 10.6 Comments

Each answers `{"said": str, "thread": str, "chat": str or null}` (the comment thread's id; `chat`: the conversation
the post was sent to, `"from"` for Main, null when nothing was sent; absent from a server before artifact threads), or
`409 refused` with the reason. After any of them the
app reads the document again (§10.2).

| Route | Request | |
|---|---|---|
| `POST /app/v1/docs/<n>/comment` | `{pid, doc, anchor, sha, text, send, cid?, surface?}` | a new thread on `doc` (`anchor` null: the whole document; `sha`: the document's, as read) |
| `POST /app/v1/docs/<n>/comment` | `{pid, thread, text, send, cid?, surface?}` | a reply in `thread` |
| `POST /app/v1/docs/<n>/comment/edit` | `{pid, text}` | edit an unsent, unanswered post |
| `POST /app/v1/docs/<n>/comment/delete` | `{pid}` | delete an unsent, unanswered post (its thread goes with its last post) |
| `POST /app/v1/docs/<n>/comment/send` | `{pid, when, cid?, surface?}` | send a stored post: `when` `"now"` (a chat message: "Send to <n>") or `"cycle"` (its inbox, for its next cycle) |
| `POST /app/v1/docs/<n>/comment/state` | `{thread, state}` | `"resolved"` or `"open"` (Resolve / Reopen) |

- `send` on a new post: `""` keeps it unsent (the instance sees it in `notes/comments/`; "kept, not sent: …"), `"now"`
  or `"cycle"` sends it at once. A send that fails after the post is stored answers 200 with "saved, but not sent:
  …".
- Optional `surface` is the screen object in §6. The screen comes from the request that sends the comment to chat
  with `"now"`.
- `cid` is the optional conversation ID for delivery now or for the next cycle. Omit it to send to Main.
  A comment on an artifact (`notes/artifacts/<slug>/`) ignores `cid`: it goes to the artifact's own thread, the open
  thread made for it (`artifact` in §3.1), made on its first sent comment and again after that thread is closed. The
  app then opens that thread with the artifact beside it; the web page does the same (header `X-Chat`).
- `pid` is made by the app (§1.3); posting the same `pid` again returns the thread that already holds it.
- `text` at most 20000 characters; `anchor.exact` at most 2000, `prefix`/`suffix` at most 32, `start` ≥ 0.

### 10.7 Versions

The operator's saves are kept as they are written. The instance's are kept when they are seen: at the start and end of
its replies and cycles, and when the document is read here; what it replaced in between is not kept. At most 100 versions
and 20 MB a document.

| Route | |
|---|---|
| `GET /app/v1/docs/<n>/versions?path=<p>` | `{"versions": [{id, sha, at, by, bytes, added, removed}]}`, the newest first: the first is what the document holds now. `by` is `"operator"` or the instance's name; `added` and `removed` count lines against the version before |
| `GET /app/v1/docs/<n>/version?path=<p>&id=<id>` | the same fields with `path`, `text` (its Markdown), `changes` (the unified diff from the version before it, `""` when there is none) and `first` (no earlier version is kept) |
| `POST /app/v1/docs/<n>/restore` `{path, id, sha, cid?}` | save that version's text over `sha`, the document as the app read it. Answers as a save (§10.4), `409 stale` included |

`409 refused`: a path that is not a document's, or a version no longer kept.

### 10.8 Suggestions

A change proposed in a comment post. The operator can decide any suggestion. The instance can decide suggestions by
the operator using `doc_suggestion`. The document changes when a suggestion is accepted.

| Field | Type | |
|---|---|---|
| `n` | int | its number in the post: `{pid, n}` names it |
| `state` | str | `"open"`, `"accepted"` or `"rejected"` |
| `old`, `new` | str | the Markdown it replaces, and what it puts there (`""`: it removes the text) |
| `diff` | list of `[op, text]` | the two by words: `"="` kept, `"-"` only in `old`, `"+"` only in `new` |
| `applies` | bool | it is open and `old` is in the document exactly once. Else it cannot be accepted: "the text has changed" |

`POST /app/v1/docs/<n>/suggest` takes
`{"path": str, "sha": str, "suggestions": [{"old": str, "new": str, "anchor": object|null}], "cid"?}`.
It returns `200 {"said": str, "threads": [str]}`. A batch has 1 to 50 suggestions and creates one thread per item
in the order submitted. Each `old` has text and occurs exactly once in the current Markdown. `old` and `new`
differ and each has at most 20,000 characters. Anchors use the comment fields in §10.6. The operator's posts are
saved unsent. The instance finds them in its comments copy and the operator's next message names the waiting threads.
An optional `cid` is accepted. Posting suggestions never starts a reply.
`400 bad_request` covers an invalid JSON body or field type. `409 stale` means the document changed and needs to
be reloaded. `409 refused` covers a batch the document or comments store cannot accept. The paired browser can use
`POST /docs/<n>/suggest` with the same JSON, same-origin check and CSRF header.

`POST /app/v1/docs/<n>/suggestion` `{"doc": str, "items": [{"pid": str, "n": int}], "action": "accept"|"reject", "cid"?}`
answers `{"said": str, "threads": [str]}`. Several are accepted together or not at all. An accepted one is a save: the
instance hears of it as of any edit, and it makes a version. A thread left with no open suggestion is resolved. `409
refused` when one was already decided the other way, or its text has changed. `409 stale` when the instance kept writing
the document meanwhile: read it again.

### 10.14 `GET /app/v1/search/docs?q=<text>[&instance=<n>][&limit=<1..100>][&archive=1]`

Searches the shown text of every instance's documents, including paused and sleeping instances, or of
`instance` alone. It runs locally on
the server with the paired-device bearer. Each whitespace-separated term must occur in the title or body, and at
least one must occur in the body. Terms match substrings without regard to case or accents. A phrase fits on one
shown line or table cell. Runs of spaces count as one.

Returns `200 {"q": str, "results": [{instance, path, title, mtime, sha, matches, passages}], "total": int, "skipped": int}`.
`q` is trimmed. The result uses the path inside `notes/docs/`, the shown title and the timestamp format in §10.1.
Documents with all terms in the title come first, then those with the whole phrase, then those with all terms on
one line or cell, then the rest. Each group is newest first. `total` counts all hits before the limit, and `skipped`
counts unreadable documents, those over 256 KB, and at least one for each folder or instance that cannot be listed.

`matches` counts all lines and cells with a hit. Each of the one to three passages has
`{before, match, after, occurrence}`. Phrase hits come first, then passages with more distinct terms, then earlier
ones; where a passage holds the phrase, or else every term, those that hold less are left out. The passage keeps
the shown case and accents and up to 80 characters of context on each side.
`occurrence` starts at zero and counts non-overlapping hits of that literal match in the body, folding case and
whitespace as the editor's Find does.

`400 bad_request` covers a trimmed query outside 2 to 200 characters or a limit outside 1 to 100 (default 50).
An unknown `instance` is `404 no_instance`. Older servers return `404 not_found`.

With `archive=1` the results also hold the documents only the archive (§10.15) still has: those out of its trash whose
file, or whose instance, is gone. Each has `"archive": "<id>"` besides the fields above: open it with
`GET /app/v1/archive/doc`, never by `instance` and `path`, which may be another document by now. `mtime` is when its last
version was made. With `instance`, a deleted instance that had the same name is left out. An archive that cannot be read
counts as one `skipped`. Older servers ignore the parameter.

### 10.15 The document archive

The documents the operator keeps, with every version and comment, whatever later happens to their file or their
instance. The operator sees the whole archive and can grant instances access (§18.6). The file in `notes/docs/` decides
and the archive follows it, until the operator makes the archive's version the one that counts (`lead`): the file is then the instance's copy. Either way a
document is read here and edited where it always was (§10.2), which shows the version that counts. An older server
answers `404 not_found`.
Every route answers `503 archive_unavailable` when the archive cannot be opened or written, with what to do.

**`GET /app/v1/archive`** → `{"documents": [document], "sections": [{id, title, instance, own, readers}], "folders": {"<n>": [path]},
"backup": {at, kept, bytes}, "can_lead": true, "can_share": true, "can_label": true, "readers": [{instance, level}]}`, with documents last changed first.
Offer `lead` and its companions when `can_lead` is true, and section and access changes when `can_share` is true.
Offer labels, links, citations and the search in the text when `can_label` is true. An older server may omit these flags. A section's `own` is true when the operator made it. Its `instance` is null
if it has no instance or that instance is gone. Its `readers` are `[{instance, level, via}]`, where `via` is `section`
or `all` and `level` is the stronger grant if both apply. A tie shows `section`. The top-level `readers` have a grant
for the whole archive, including sections made later. Levels are `read`, `propose` and `write`.
`backup.at` is the last good backup's time or null, `kept` how many there are, `bytes` the archive's size.

**`GET /app/v1/archive/export`** prepares the whole portable archive and streams it as an `application/zip` attachment
with a `Content-Length` and one top-level folder named `SHAFT archive YYYY-MM-DD`. Allow up to ten minutes for the
first byte. A second export while one is in progress, also of `shaft archive export`, receives `409 busy`. A disk without
room for it gets `409 refused`. A client that takes nothing for two minutes is dropped.

A `document`:

| Field | Type | Notes |
|---|---|---|
| `id` | str | `doc_…`, its own for good |
| `section` | str | the id of the one section it is in |
| `title` | str | as shown in its instance's documents |
| `instance`, `path` | str | the file it comes from. The instance may be gone, or be another one of the same name: use `file` |
| `file` | str | `there`; `gone` (the file was deleted or moved); `deleted` (its instance was deleted) |
| `moved_to` | str or null | with `gone`: a file with the same text that is not in the archive. Offer `moved` below |
| `problem` | str or null | why its latest changes are not in, to show as it is |
| `leads` | bool | the archive's version counts, and the file is the instance's copy |
| `waiting` | list | `{id, at, why, reason, by, by_can_read}`: texts for the operator to take or discard. `by` names the contributing instance, or is empty for the document's own instance. `by_can_read` false: that instance may no longer read the document, so say it beside the text. `why` is readable text. `reason` is a key to say it in the app's own language: `conflict`, `costly`, `long`, `long_together`, `empty`, `not_text`, `older`, `alone`, `stopped`, `late`, `deleted`, `restored`, `unwritten`, `first`, `before`, `asks`, `follows`. They are in no backup and no export |
| `trashed` | str or null | since when it is in the trash. Show these apart |
| `labels` | list | `{kind, name, by}`: `kind` is `collection`, `tag`, `person` or `date` (`YYYY`, `YYYY-MM` or `YYYY-MM-DD`). Two names that differ only in upper and lower case are one label. `by` is `operator` or an instance |
| `added`, `at` | str | when it entered; when its last version was made |
| `by` | str | who made the last version: `operator` or an instance name |
| `sha`, `bytes`, `versions`, `open_comments` | | of the last version; how many versions; how many open threads |

**`GET /app/v1/archive/doc?id=<id>`** → the document with `text`, `threads` (as §10.2), `can_lead`, `can_label` and `links`, to read only.
Each link is `{id, kind, way, document, title, deleted, trashed, by, at, version, words}`, the last made first. `kind` is
`related` (the same from both sides), `revises` or `cites`. `way` is `out` from this document and `in` to it, and `document`
is the other one. `title` is null and `deleted` true when that one was deleted for good. A citation has its `words` and
the number of the `version` they are in, both null for the other kinds.

**`GET /app/v1/archive/versions?id=<id>`** and **`GET /app/v1/archive/version?id=<id>&n=<version id>`** → as the two
routes of §10.7 Versions, with every version there ever was since it entered.

**`POST /app/v1/archive/add`** `{"instance", "path"}` → `{"id"}`. With all its versions and comments; one already in
keeps its id, and comes out of the trash. `409 refused` for a file over 256 KB or not UTF-8.

**`POST /app/v1/archive/folder`** `{"instance", "folder", "keep": bool}` → `{"added": int, "folders": [path]}`. Kept:
every document in it enters now, and each new one by itself about two minutes after it was last written. Not kept: what
is in stays in.

**`POST /app/v1/archive/section`** with `{"title"}` makes a section and `{"id", "title"}` renames one. Both return
`{"id"}`. With `{"id", "delete": true}` it deletes an empty section and returns `{"said": str}`. A section with any
documents, including in the trash, gets `409 refused` with a `message`.

**`GET /app/v1/archive/move?id=<id>&section=<section id>`** → `{title, section, to, gains, loses, changes, keeps_file, token}`.
`title` is the document's name and `section` and `to` are the destination's id and name. Each of `gains`, `loses`
and `changes` lists `{instance, level}`, with the old level in `loses` and the new level in the other two. Show who gains
or loses access or changes level. When `keeps_file` names the instance that wrote it, say that it keeps its file with
later changes. Otherwise `keeps_file` is null.

**`POST /app/v1/archive/move`** with `{"id", "section", "token"}` moves the document and returns `{"said": str}`.
Send the token from the preview the operator saw. If the preview no longer matches, the server answers `409 changed`.
Fetch and show the preview again for the operator to confirm.

**`POST /app/v1/archive/change`** `{"id", "action"}` → `{"said": str}`. `trash`: it stops following its file.
`untrash`: it catches up. `delete`, only from the trash: for good, with every version; backups made before still have
it until they expire, within four weeks when a backup succeeds every night. `moved`, with `"path"`: it follows that file of its instance from now on.
`lead`, with `"sha"`: the archive's version counts from now on; `409 refused` while its instance is working. `release`: back to the file, which gets the last version; `409 refused`
while its instance is working. `accept` and `discard`, with `"waiting"`: take that text as the operator's own version,
together with what was written since where the two do not meet, or delete it. `accept` needs `"sha"` too.

`sha` in `lead` and `accept` is what the operator had before them (the document's version, or the `sha` of `waiting` below). When it
is another by now the answer is `409 changed` and nothing was done: show the new one and let them decide again.

**`GET /app/v1/archive/waiting?id=<id>&waiting=<waiting id>`** → `{id, at, why, reason, by, text, cut, can_accept, now,
sha, taken}`: the text that waits, and the document as it is now with its version. `taken`: the document as `accept` will
make it, with edits made since kept where the two do not meet; compare `now` with this, not with `text`. `sha`
stands for this comparison: `accept` takes the text only while it would still make this document. `cut`: only the first 256 KB of the text are
here. `can_accept` false: it can never be a version, only be read and discarded, and `taken` is null.

**`GET /app/v1/archive/find?q=<words>`** → `{"q", "results": [{id, passages: [{before, match, after}]}]}`: the documents
out of the trash with every word in the title or the text, the last changed first, at most 100, each with up to three
passages (none when only the title has the words). `q` has 1 to 200 characters.

**`POST /app/v1/archive/label`** `{"id", "add": [{kind, name}], "remove": [{kind, name}]}` → `{"labels"}`, the document's
labels afterwards. All or nothing. A document has at most 50 of a kind, and a name 1 to 80 characters on one line.
**`POST /app/v1/archive/label/rename`** `{"kind", "name", "to"}` → `{"changed": int}`, on every document that has it. An
existing name joins the two. `"to": null` takes it off them all. A date is changed on each document (`409 refused`).
What the operator takes off a document no instance puts back.

**`POST /app/v1/archive/link`** `{"id", "to", "kind"}` → `{"id"}`: a link from document `id` to `to`. One that is there
already is answered with its own id. With `"kind": "cites"` also `"sha"`, the version the operator had before them, and
`"anchor"` (`{exact, prefix, suffix, start}` as a comment's, §10.2): `409 changed` when `to` has another version by now,
`409 refused` when the words are not in it or it is not clear which ones they are. Send `start` 0 when the client does not know it: the words around them must then tell.
**`POST /app/v1/archive/link/remove`** `{"link"}` → `{"said"}`.

**`GET /app/v1/archive/citation?link=<id>`** → `{link, from: {id, title}, document: {id, title, trashed}, version: {id, at,
by}, text, anchor, changed, now: {how, exact}}`. `text` is the whole version cited and `anchor` the words in it: they never
change. `changed`: the document has another text by now. `now` says where the words are in it today: `same`, `rewritten`
(`exact` is what stands there), `removed`, `near` (only the place, approximately) or `unknown`. After many versions it may
be `unknown` the first time and known when asked again.

`404 not_found` for an unknown id, version, document, link or instance.

### 10.7 `GET /app/v1/artifacts/<n>`

The instance's artifacts live under `notes/artifacts/<slug>/`. Each folder contains a page (`index.html`, or
`index.md` for a page of text) or a
[slide deck](decks.md) (`deck.json`), or a Word file (`.docx`). A Word file is shown when neither page nor deck is
there. Temporary Word files starting with `~$` and hidden files are ignored. If several Word files are present,
the alphabetically first is shown and the others are reported in `problems`. The last changed first, at most 100,
and any pinned one (§10.9) past those.

| Field | Type | |
|---|---|---|
| `dir` | str | `"notes/artifacts"` |
| `can_delete` | bool | `true` when the server supports artifact deletion (§10.9.1). Offer Delete only when this is true. |
| `can_rename` | bool | `true` when the server supports renaming artifacts (§10.9.2). Offer Rename only when this is true. |
| `artifacts` | list | `{slug, title, kind, mtime, bytes, version, problems, open_comments, comments_rev, pinned, changed}` |
| `slug` | str | its folder: lowercase letters, digits, `-`, `_` |
| `title` | str | The name the operator gave it (§10.9.2), else the page's `<title>` (an `index.md`'s first `# ` heading), the deck's title, or the Word file's name without its extension. Falls back to the slug. |
| `kind` | str | `page` or `deck` |
| `word` | str | Word file name, including `.docx`; absent for all other artifacts. |
| `mtime` | timestamp | its newest file |
| `bytes` | int | the assembled page's size (0 when it cannot be assembled); for a Word file whose preview is not cached, the file size. |
| `version` | str | Changes when a displayed file changes, including deck images. Poll this list for version changes. |
| `state_rev` | str | Changes when the page's saved state (§10.8.1) changes. `""` when absent or a deck. For thumbnail refreshes; never changes the page's version, time or seen mark. |
| `changed` | bool | the current version has not been seen by the operator on any device (§10.13) |
| `problems` | list of str | what the page lacks or wants from the network, an invalid `data.json`, a size over the limits: shown above the page |
| `open_comments` | int | Number of open comment threads on the artifact |
| `comments_rev` | str | revision of the comment threads. `""` when unavailable |
| `pinned` | bool | pinned to the sidebar (§10.9); absent from a server before pins, which offers no Pin |

`500 internal` "artifacts not readable: …" when the folder cannot be read (no folder yet is an empty list). One
artifact that cannot be assembled is listed with why in `problems`, never dropping the others. The listing does
not render Word files. A renderer refusal is reported after a preview is attempted.

### 10.8 `GET /app/v1/artifacts/<n>/page?slug=<slug>`

The response has `{slug, title, kind, version, problems, html, target, comments_rev, threads}`. The `target` is
`notes/artifacts/<slug>/`, the value of `doc` on the comment route. `threads` use the same shape as document threads.
`anchor` is null for a whole-artifact comment and holds the selected text and its context for a selection comment.
`doc_changed` compares the saved version with the current artifact version.

A Word artifact also has `word` (its file name). Its preview is rendered by the supervisor from the file, with
selection and print scripts. It has no instance script or saved page state. The original file can be downloaded
with or without comments (§10.8.2).

The `html` field holds a single self-contained document. For an HTML page, its scripts and styles
are inlined, `data.json` is `window.SHAFT_DATA`, and its first element is a Content-Security-Policy `<meta>` that
lets it load nothing (no network, no forms, no frames). It is the instance's code: the app shows it in a web view
with no persistent storage and a rule list that blocks every load, loads it as a string with no base URL (never from
this server's address, never with the bearer), adds one script handler, `shaftSelection`, which takes only the
selection report of the supervisor's script in the page (`{shaft: "selection", exact, prefix, suffix, start, times, rect}`,
within a comment anchor's limits; `start` and `times`, for §10.8.0, are absent from an older server's page; `rect`, where the selection ends as `[x, y, w, h]` in the visible viewport's points, is
optional and sent again after a scroll or a zoom) for Comment on the selection: a small Comment button (with 🎙 beside it, which
opens the comment already dictating) under the selection on the Mac, the first items (Comment, Dictate Comment) of the
selection's own menu on iPhone and iPad. The document pop out's editor
reports its selection the same way. It opens a link the page follows in the browser only after the
operator confirms the address (a script can make a navigation look like a tap). A comment on the artifact (§10.6,
`doc` `notes/artifacts/<slug>/`) has `anchor` null (the whole artifact) or that selection. A refresh
that fails, or an open artifact gone from the list, is said above the page, which stays. `404 not_found` when there is no such artifact; `409 refused` for a bad slug or a page over the size limits;
`400 bad_request` without `slug`.

For `kind: "deck"`, the document carries the slide state and the supervisor runtime. Its policy permits only the
runtime scripts by their hashes. A deck comment can also carry `slide`, `el` and `kind` in its anchor, alongside the
object's words in `exact`. The [deck contract](decks.md) defines the runtime messages and object anchors.

### 10.8.0 `POST /app/v1/artifacts/<n>/places`

Where the comments on a page's text are now. Only the app knows what a page shows, since its scripts draw much of it,
so it tells the text and gets the places: `{slug, version, text, marks}`, where `text` and `marks` are what
`shaftPlaces.read()` returns in the page (artifacts.PLACES_JS): the text, and `[offset, kind]` for each line break, with
kinds `h1`–`h6`, `li1`…, `table`, `tr` and `p`, offsets in UTF-16 units. The answer is `{slug, version, places}`, with
`{<thread id>: place or null}` for every comment on the page's text, `place` as in §10.2 with `how` `same` or `near`
only: an edit and another view of the page look the same from here, so other words are never said to be what the passage
became. Null: the text could not be recognised for certain
on the page as it shows now, and its place is not known. No places at all: the text is
empty, as of a page not drawn yet.

The server compares each text with the one the comment was made in, which it keeps and never replaces. It knows that one
by the anchor's `times`: how often the passage, with its `prefix` and `suffix`, was on the page (from the selection
report, optional, an artifact page's text only). When it was never told, the place is `same` only for a passage that was
there once and is there once, or, without `times`, for a comment made before this route whose words have the same text on
both sides. Of the readings of one version the surest is kept, for the devices that have not told theirs. Tell the text
after the page has loaded, a few times since a page can draw late, when a comment was added, and before going to a
comment's place. Telling it moves no `comments_rev`. In the page, `shaftPlaces.show([{exact, prefix, suffix, start, loose}])` marks the places and
`shaftPlaces.reveal(place)` goes to one (false: not there), and `shaftPlaces.there([{exact, prefix, suffix}])` says
whether any is on the page now, for a comment whose place was not certain. A deck, a server without this route and the demo have none of
these. `400 bad_request` for a deck, a bad slug or text; `404 not_found` when there is no such artifact; `409 stale` when
`version` is not the current one.

### 10.8.1 `GET|POST /app/v1/artifacts/<n>/state`

What a page keeps with `SHAFT.state` (a ticked box, a filter): one JSON object per page artifact, kept by the
supervisor in `notes/artifacts/<slug>/state.json`, where the instance reads it with its own file tools. It is not part
of the page: writing it moves neither `version` nor the artifact's time. Every device reads the same state.

The supervisor's script in HTML and Markdown pages defines `SHAFT.state.get(key)` (the value, or `null`),
`SHAFT.state.get()` (the whole object), `SHAFT.state.set(key, value)` and `SHAFT.state.remove(key)`, each a promise.
The page names no artifact and reaches nothing itself: in the apps it calls the one reply handler `shaftState` (main
frame only) with `{shaft: "state", op: "get" | "set" | "remove", key, json}`, where `json` is the value as JSON text;
the app adds which artifact it shows and calls this route, and answers the page `{json}` (the whole state as JSON
text, handed over as it came) or refuses with the error's message. In the web UI the page posts the same message, with
an `id`, to its frame parent, which answers `{shaft: "state-reply", id, json}` or `{shaft: "state-reply", id, error}`.

`GET ?slug=<slug>` answers `{slug, json, rev}`; `rev` is a digest of `json` (§10.8.1a; absent from an older server). `POST {"slug", "op": "set", "key", "json"}` keeps the value; `POST {"slug",
"op": "remove", "key"}` drops the key; both answer the state after it, as `GET` does. A key is 1–128 characters with no
control characters; at most 256 keys and 256 KB in all. `400 bad_request` for a bad slug, op, key or value, or a state
over the limits; `404 not_found` when there is no such artifact; `409 refused` for a deck, a Word artifact, or a `state.json` that is not
one JSON object (the instance can write it too: it is never read as empty and overwritten).

### 10.8.1a `POST /app/v1/artifacts/<n>/message`

A message the page proposed with `SHAFT.propose(text)`, once the operator pressed Send. The page only proposes: it calls
the reply handler `shaftPropose` (main frame only) with `{shaft: "propose", text}`, answered `{sent: true}` when he sent
it, `{sent: false}` when he closed the sheet, or refused with an error's message. In the web UI it posts the same message
with an `id` to its frame parent, which answers `{shaft: "propose-reply", id, sent}` or `{…, id, error}`.

The host shows the exact text in a sheet outside the page, always, where he can change it. It takes a proposal only just
after a real touch on the page, one sheet at a time, with a pause after each. The native apps use one touch per proposal.
The browser requires active user activation in the frame parent. The page must also be in sight, with no other dialog open. The sheet shows the text
cleaned as the server cleans it (`page_message.clean`: nothing invisible, no runs of blank space), at most 4000 code
points, never cut. The sheet closes when the page's `version` or its state's `rev` changes.

`POST {"slug", "version", "rev", "text", "edited", "mid", "surface"}`: `version` of the page and `rev` of its state
(§10.8.1) as the sheet opened, `edited` when he changed the text, `mid` as in §4.1, `surface` optional. It answers
`{said, chat, title}`: the conversation of that artifact, as its comments use, which is made if there is none. The same
`mid` again sends nothing, even if he cancelled it meanwhile, and answers the same conversation. What waits for his next
message (saved documents, comments, feedback, a one-message model pick) stays for a message of his own. `400 bad_request` for a bad slug or `mid`; `409 stale` when the page or its
state is not what he saw, nothing sent; `409 refused` for an empty or too long text, or an artifact that is not a page.

The instance reads it as a request to work on that a page wrote. It never counts as the operator's own words where those
are needed (acting in his browser tabs, sending a Chat draft on his word, a standing order), and it has a reply of its own:
sent while a reply runs, it waits for its end, and what he sends while it is answered waits too (`queued`).

### 10.8.1b `GET /app/v1/widget/<n>`

Send exactly one of `?slug=<artifact slug>` or `?path=<path inside notes/docs/>`. Use the usual app bearer.
The response has `kind` (`artifact` or `document`), `title` (the operator's name when given), `text`, `items`
(up to 12 open item texts in order), `done_items` (up to 12 finished item texts in order), and `open` and `done`
(counts across the whole summary list, both null when there is no list). It also has `updated` (the source's
modification time, or null), `problem` (empty when all is well), and `reason`. For a summary read from a drawn
page, `updated` is the later modification time of the page and its saved state.
`reason` is `"empty"` for a page or Markdown source with no content to show, `"no_browser"` when the page needs
to be read and shared headless Chromium is missing, and `"no_summary"` for a deck or Word artifact without a
widget file. It is `""` when there is summary content or a `problem`.
A deleted or missing selection gives `404 gone`. An older server gives `404 not_found` for the unknown route.
Bad parameters give `400 bad_request`. If a page had to be drawn and could not be this time,
the server gives `503 not_drawn`. The app then shows what it had before, dimmed, with its time.

A page publishes with `await SHAFT.widget({text: "Shopping", items: [{text: "Milk", done: false}]})`.
The promise uses the existing state `set` operation with the reserved key `shaft.widget`. It writes
`notes/artifacts/<slug>/widget.json`. Removing that key deletes the file. Both operations answer with the current
state and its revision. The instance can write the same file with its own tools. Writing it leaves the artifact
version and time alone.

The file is one JSON object of at most 64 KB. `text` is optional and has at most 300 characters. `items` is an
optional list of at most 500 entries. Each entry has non-empty `text` of at most 200 characters and optional
boolean `done` (default false). Whitespace runs become single spaces and the ends are trimmed. Unknown keys
are ignored. `views` is reserved. A bad summary sent to the state endpoint gives `400 bad_request`. A bad file on
disk gives a `problem` and no summary text or items.

For `index.html`, the server reads the assembled page if `widget.json` is absent or older than the page or its
saved state. It runs the page in shared headless Chromium (`shaft browser install`) in a temporary sandbox with
no network. The page sees a copy of its saved state. Writes made during this read are discarded. The server
uses a valid `SHAFT.widget` publication first. Otherwise it looks for visible
checklist or table rows, stacked checkbox labels, or a list with struck-through items. If there are no such
items, it uses the page's text. The derived summary takes up to 500 items of 200 characters each or 300
characters of text. What it reads takes the place of a stale widget file in the response. The file stays as it
was. Without the shared browser a stale widget file is still used.

The server waits for the page to stop changing. A page that still shows little but a loading line after 3.5
seconds counts as not drawn. The server allows 6 seconds for a draw, including waiting for the browser's turn. A successful read can be
reused for up to 25 minutes while the page version and saved state stay the same. A failed one is not tried again
for 5 minutes, unless one of them changes.

Documents and Markdown artifacts without a widget file use their task items or the first paragraph, up to 300
characters of plain text. Their `updated` is the Markdown file's modification time. A Markdown artifact over 256 KB
gives a `problem` instead. A document that cannot be read whole, even on a second try, gives `409 refused`.

### 10.8.2 `POST|GET /app/v1/artifacts/<n>/word`

Open a Word attachment with `POST {"attachment": "<url>"}`. The URL must be one of the file URLs in §8 for a
chat or message of this instance. The server validates the Word file and copies it into an artifact folder.
Opening identical bytes again reuses the existing artifact, including its comments. The response is `{slug, title}`.
Limits are 20 MB for the Word file and 32 MB for its preview. `400 bad_request` for an invalid URL or body,
`404 not_found` for an absent file or a message belonging to another instance, `409 refused` for a Word file
that cannot be read or rendered.

`GET ?slug=<slug>` downloads the original `.docx` byte for byte as an attachment, with its file name in
`Content-Disposition` (`filename*=UTF-8''…`). With `&comments=1`, it downloads a copy named `<stem> (comments).docx`
with the open SHAFT comment threads as Word comments. `X-Shaft-Unplaced` counts comments whose quoted text could
not be found and that were attached to the first paragraph with the quoted text included. The original file and
document text are never changed. `400 bad_request` for an invalid slug or comments parameter, `404 not_found` for
an absent Word artifact, `409 refused` when the file cannot be read or annotated.

### 10.9 `POST /app/v1/artifacts/<n>/pin`

Pin one artifact to the sidebar, or unpin it: body `{"slug": str, "pinned": bool}` (`pinned` defaults to true). One
list for every device, kept in `.supervisor/web/artifact-pins.json` (`supervisor.order`), as the thread pins are; the
web rail shows the same pins. A new pin goes to the top. Both are idempotent. The answer is `{"pins": [...],
"sidebar_pins": [...]}`, as `GET /app/v1/instances` lists them (§3), documents pinned (§10.5.2) included in
`sidebar_pins`. Every client shows a pinned artifact under **Pinned**, above the chats. The apps open it over the
whole detail pane, in place of the chat (on the Mac in a tab), with what its pop out offers (comments, zoom, print, PDF, download, open in
the browser, a deck presented); the row is drawn selected while it shows. A link in a pinned document to an artifact
or another document opens that one there. The web opens it in its instance's chat (the chat already open when it is that
instance's), in the Artifacts panel.

A pin is hidden while its artifact is missing. If the instance writes that artifact again, the pin reappears.
Deletion by the operator forgets the pin. Pins of a paused instance are hidden with it. `404 not_found` when
pinning an artifact that does not exist. `400 bad_request` for a bad slug or a `pinned` that is not a boolean.

### 10.9.1 `POST /app/v1/artifacts/<n>/delete`

Body `{"slug": str}`. Delete the artifact's folder, forget its pin and close its open comment threads.
Returns `200 {"said": "<title> deleted.", "pins": [...], "sidebar_pins": [...]}` with the same pins as
`GET /app/v1/instances` (§3).
An artifact listed with problems can still be deleted. The instance receives a notice with the next operator
message or at its next cycle. `400 bad_request` for an invalid slug, `404 not_found` for a missing artifact and
`409 refused` if deletion is refused.

### 10.9.2 `POST /app/v1/artifacts/<n>/rename`

Body `{"slug": str, "title": str}`. Name the artifact as the operator wants it shown: the list, the sidebar pins, its
page (`title`), a deck's state and every pop out carry that name from then on, on every device. The supervisor keeps
the name apart from the artifact's files, so a page the instance writes again keeps it; an empty `title` gives the
artifact back its own title, and so does a deck title typed in the deck editor (§10.11). Deleting the artifact
forgets the name. The title is one line of at most 120 characters (runs of spaces become one).
Returns `200 {"said": "Renamed to <title>.", "slug": str, "title": "<title shown now>", "pins": [...],
"sidebar_pins": [...]}`. The instance receives a notice with the next operator message or at its next cycle.
`400 bad_request` for an invalid slug or title, `404 not_found` for a missing artifact.

### 10.10 Read a deck and its images

- `GET /app/v1/artifacts/<n>/deck?slug=<slug>` returns the [deck state](decks.md#how-it-is-shown). Each entry in
  `images` holds its `sha`. Keep the frame open and send it the new state when the version moves.
- `GET /app/v1/artifacts/<n>/deck/image?slug=<slug>&path=images/<file>` returns `{path, sha, data}`. The path
  names a plain image file and `data` is its data URL.

Both routes return JSON. `404 not_found` means the deck or image is absent. `409 refused` means the slug or
requested file was refused. `400 bad_request` means a missing slug or a missing or invalid image path.

### 10.11 Edit a deck and view its versions

- `POST /app/v1/artifacts/<n>/deck` takes `{slug, base, slides?, order?, skipped?, title?}`. See the
  [edit format](decks.md#editing) for the required base SHAs. A successful edit returns the new state, with any
  markup cleaning problems. Stale bases return `409 changed` with the current state at `error.state`.
- `GET …/deck/versions?slug=<slug>` returns `{versions: [{version, at, by, slides}]}`, newest first.
  `slides` lists the ids whose files changed. The supervisor retains up to 100 versions and 200 MB per deck.
- `GET …/deck/version?slug=<slug>&version=<version>` returns the saved state. Image entries include their data URLs.
- `POST …/deck/restore` takes `{slug, version, slide?}` and returns the state after restoring the selected slide
  or whole deck. The restore is an operator edit. A version outside retention returns `404 not_found`.

### 10.12 Export to Google Slides

- `GET /app/v1/artifacts/<n>/deck/google` returns `{accounts: [{alias, email, ready, why}]}`.
  An account with the `drive.file` scope has `ready: true` and an empty `why`.
- `POST …/deck/google` takes `{slug, account, title, data}`. `data` is the base64 PowerPoint file, and the
  JSON body can be up to 100 MB. Google converts the upload to a presentation. The response is `{url}`.
  A missing scope returns `409 refused` with the steps to add it and log in again.


### 10.13 Mark a page as seen

- `POST /app/v1/artifacts/<n>/seen` takes `{slug, version}`.
- `POST /app/v1/docs/<n>/seen` takes `{path, sha}`, with the path as listed inside notes/docs/.

Both return `200 {"seen": true}` when the current version is marked, or `200 {"seen": false}` when it is stale
or the baseline is unavailable.
Send this when the current page is visible to the operator. Fetching the page or viewing its history does not
mark it. The POST is idempotent and can be repeated if a page reappears at the same version or a list
again shows its version as new.
The first inventory of each instance is the baseline, including an empty inventory. A failed baseline is
retried on the next request after 60 seconds. An existing valid marks file is read immediately. Later instance
writes light the new dot on every device. Operator edits and restores count as seen. Deleting a page forgets
its mark. Invalid fields return `400 bad_request`, missing pages return `404 not_found`, and refused document
paths return `409 refused`. The legacy `pins` rows keep their four fields.

## 11. Push

Native push goes through APNs (`supervisor/apns.py`). The notification carries only the title ("example
replied", "example's reply failed", "example's reply was interrupted", "example asks", "example says"), the badge,
instance, `cid` and the IDs in §11.4. Contact notices and watchdog alerts also carry their body, when they have one.
The app's notification extension fetches the body from `/app/v1/push/latest` with the device bearer, over the tailnet.

### 11.1 `POST /app/v1/push/register`

This device's APNs token (the app sends it at every launch: APNs may change it).
Retries stop when the device unpairs, unregisters or replaces its token. `BadDeviceToken`, `Unregistered`,
`DeviceTokenNotForTopic` and HTTP 410 remove only the matching registration. `ExpiredProviderToken` and
`InvalidProviderToken` clear the cached provider JWT for the next attempt, keeping the device token.
Held-message digests reach APNs-only operators too, when APNs is configured. While native push is off, stored APNs
registrations do not count as recipients; digests with no Web Push recipients remain eligible once APNs is configured.

- **Request:** `{"token": str, "env": str, "topic": str, "platform": str}`: the token as hex, `env` `"sandbox"` (Xcode
  builds) or `"production"`, `topic` the bundle id, `platform` `"ios"` or `"macos"`.
  Optional `time_sensitive` reports the device's Time Sensitive Notifications setting: `"enabled"`,
  `"disabled"` or `"unsupported"`. An omitted setting is stored as `"unknown"`.
- **Response 200:** `{"push": {"on": bool, "env": str or null, "reason": str, "time_sensitive": str}}` (`apns.status`).
- **Errors:** `503 push_off` when `apns.configured()` names what is missing (key id, team, topic, key path: the
  message says which); `400 bad_request` when `apns.register` refuses it (a token that is not hex, another env, a topic
  that is not `SHAFT_APNS_TOPIC`, another platform, or an invalid `time_sensitive` setting).

### 11.2 `DELETE /app/v1/push/register`

Stop native push to this device. `{"removed": bool}`.

### 11.3 `GET /app/v1/push/status`

`{"on": bool, "env": str or null, "reason": str, "time_sensitive": str, "problem": str or null}`: `apns.status(device)`, and `problem` from
`apns.configured()` (null when the server is ready).

### 11.4 `GET /app/v1/push/latest`

What the notification shows: the events queued for this device (`webpush.take`), oldest first, taken off the queue.
With nothing queued, the last one shown again; with nothing ever, a plain one.

The notification extension sends `?instance=<n>` from the push payload. This takes only events whose URL is
`/i/<n>/chat`, `/i/<n>/chat?id=<cid>` or `/i/<n>/from`, leaving other instances queued. With none queued for that instance, only its own last event is
shown again, or the plain one if it has none. `instance` must be a valid instance name (a lowercase letter followed
by at most 30 lowercase letters, digits or hyphens); otherwise `400 bad_request`. Without it, all queued events
are taken as before. The extension of a meeting's notification sends `?meeting=<id>` instead and takes only that
meeting's events. It must have the form `m-YYYYMMDD-HHMM-<4 lowercase hex digits>`. An invalid value returns
`400 bad_request`. For a reminder push, send `?reminder=<id>` to take only that reminder's events. For an approval push,
send `?approval=<id>` to take only that approval's events. The approval filter falls back to the last event for
the same approval when none is queued. An invalid reminder or approval ID returns `400 bad_request`.

Each push names its own event, except a watchdog alert, which has nothing to fetch: `event` in the APNs payload is a
random id (16 lowercase hex digits) that reveals nothing about the message. What Apple does receive is the title as
shown (a reminder's own title is in it), the badge, the instance and thread (`cid`; either may be empty), the meeting,
reminder or approval ID when there is one, and the standard sound, grouping (`thread-id`, the instance) and
`mutable-content` fields. An operator-authorized urgent alert is marked time-sensitive. Contact notices and watchdog
alerts carry their body instead of `mutable-content`, when they have one, and a contact notice its link to Contacts.

Send the ID back as `?event=<id>`, beside the parameter above, to take only that event and leave the others for their
own pushes. Asked again, it returns the same event while it is kept (the last 20 taken, for the push's lifetime), then
an empty `events`: leave the title alone and never show another message. A server from before this ignores the
parameter and returns events without `event`. An invalid ID returns `400 bad_request`.

| Field | Type | |
|---|---|---|
| `events` | list | `{title, body, url, tag, instance, cid, event}`, plus `meeting` on a meeting event, `reminder` and `reminder_at` (its fire time) on a reminder event (with `grouped` true and no `reminder_at`, it tells several reminders fired by one car connection and `reminder` is the first: show no Done or Snooze), or `approval` on an approval event. The corresponding ID is in `meeting`, `reminder`, or `approval`. |
| `title` | str | "example replied", "example's reply failed", "example's reply was interrupted", "example asks", "example says" |
| `body` | str | A short preview for chat events, or "The reply was interrupted before it finished." for an interrupted reply with no answer text. Approval events say all that the approval's card says, on separate lines: the headline, title, time, the time before, who would be told, warnings and other changes. |
| `url` | str | the web path it opens (`/i/example/chat?id=web-abc` or `/i/example/from`); `/overview?meeting=<id>` for a meeting that is ready or failed, or has a speaker proposal (the APNs payload then carries `meeting`, and the apps open it in Meetings; the web UI has no meeting page, so a Web Push tap opens the overview) |
| `tag` | str | replaces an earlier notification with the same tag |
| `instance` | str or null | the instance to open: parsed from either chat or From URL; null for the plain one |
| `cid` | str or null | Thread id, `"from"`, or null for an untargeted or legacy event |
| `question` | object, optional | `{file, cid, choices}` on a pushed question with choices. Absent when the card approves an action, since the notification shows only its first line |
| `badge` | int | as §12 |

Reminder events use `/reminders?reminder=<id>` as their URL. Their APNs payload carries a top-level `reminder` ID.
SHAFT sends these events when any reminder with operator notifications enabled fires.
The instance's later message uses the standard message event. Its URL opens the thread.

Approval events use `/calendar/proposals?proposal=<id>` as their URL. The APNs payload carries a top-level
`approval` ID. A tap opens the proposal in Approvals in the app or the web UI. Offer Approve in the notification only when
the system shows its whole body (the apps: at most 300 characters and 8 lines).

```json
{"events": [{"title": "example replied", "body": "October's report is ready: 214 accounts reconciled.",
             "url": "/i/example/chat?id=web-abc", "tag": "example", "instance": "example", "cid": "web-abc"}], "badge": 1}
```

For an operator-authorized urgent alert (§18.6.3), the event also has `"time_sensitive": true` and the title
`Urgent from <name>`. APNs sets `aps.interruption-level` to `time-sensitive` for that event. Apple receives the title
and the app fetches the body as usual. Ordinary urgent messages have no interruption-level.

The APNs payload has top-level `instance`, `cid` and `event`; `aps.thread-id` remains the instance name.
The notification extension fetches by event and instance, preserves each fetched event's `cid`, and opens that thread
or the From feed. If fetching fails, the payload still identifies the destination. Older builds ignore `cid`
and open the shown chat. Legacy queued events without `cid` return null.
A reply skips only devices watching that reply's thread. From messages skip only devices watching From.
`web_alerts._cid_of_message` is the single mapping point for message talk ids: a row routed to a thread, or sent
during one of its replies, opens that thread; everything else, including the From conversation's own, uses
`cid: "from"`. A From reply's push uses `cid: "from"` and `/i/<n>/from`.

This `GET` takes the events and records delivery for any message they identify. Only the bearer reaches it.
Taking a notification leaves the message unread and does not mark the device as watching.

### 11.5 `POST /app/v1/push/widgets`

Register this device's WidgetKit push token separately from its alert token.

- **Request:** `{"token": str, "env": str, "topic": str}` with the same hex token, environment and app bundle id
  validation as §11.1.
- **Response 200:** `{"on": true}`.
- **Errors:** `503 push_off` or `400 bad_request`, as in §11.1.

The server requests a widget refresh on notification events (even when alerts are skipped) and when the operator
changes reminders, decides approvals, or answers or ignores questions. Read marks do not: they move with every reply
read, and the system budgets these pushes. Refreshes coalesce with a 60-second cooldown per process. The widget push carries only `{"aps":{"content-changed":true}}` and no
operator content. The widget fetches its data over the tailnet.

### 11.6 `DELETE /app/v1/push/widgets`

Stop widget pushes to this device. `{"removed": bool}`. Unpairing removes both registrations.

## 12. Unread and the badge

- Native apps and web browsers share one read state for the operator.
- `.supervisor/web/seen.json` holds `{"operator": {instance: {cid: mark}}}`. `"from"` is Main's feed key.
  New marks contain `last`, `last_count` and `at`; native writes also retain `version`.
  Legacy marks may omit `last_count`. The optional `unshown` key holds turn indexes that an Unread list mark
  passed while Talk temporarily hid them. They can return to Unread if playback remains unconfirmed.
- Each thread compares its own `web_chat.feed` last stamp and count with its mark. From compares
  `web_chat.from_feed` last stamp and count. A newer stamp, or more instance items at the same stamp, is unread.
  Marks without a count keep timestamp-only comparison. The operator's own messages do not make a feed unread.
  Stopped replies with no text, maps, documents, artifacts or attachments are excluded from the stamp and count.
  Failed replies count even when they have no text.
- Replies heard aloud are left out of Unread, the sidebar counts and the badge. They still count toward read marks
  and leave earlier unread replies in place. In Talk, a first sound followed by closing Talk can confirm playback.
  A spoken follow-up can confirm playback on its own for replies that recorded whether Talk had closed.
  Replies that finish after Talk closes, are cut off by closing Talk, or lose sound stay unread.
  A reply the operator talks over or stops counts as heard if some text played or the reply itself was stopped.
  Co-work uses the first sound and keeps its written notes unread. Watch uses a `shown` or `read` receipt from the
  Watch itself. A reply still waiting for a playback signal can be left out while voice is live. That temporary
  exclusion expires after 120 seconds without a voice signal or when the web service restarts.
- On first read, per-device marks merge into the operator marks. The newest timestamp wins per conversation;
  equal timestamps use the higher count. A legacy per-instance mark applies to the shown chat and Main.
  New seen writes affect only the requested feed and never move its timestamp or count backward.
  An unmarked feed counts from the earliest paired device's pairing time.
- `/instances` reports `unread_main` for Main, `unread_threads` as the count of unread threads, and `unread` for any.
- [Unread replies (§24.2)](#242-unread-replies) lists unread replies across the sidebar and marks them read in a batch.
- An instance is unread when any open thread or From is unread. With no open threads, the shown ended chat
  still counts until cleared, preserving the older single-chat behavior.
- The badge is the number of unread instances (`web_seen.badge(device)`), sent with `/instances`, `seen`,
  `/app/v1/push/latest` and every APNs push.
- The native apps mark a chat seen when the newest item's end is on screen in a window that shows the chat (on the Mac
  also one beside another app's window in front, not hidden, minimized or fully covered), retry failures
  (§7.5), and discard list answers from polls that began before a successful seen request.
- Unpairing retains shared read marks. Push suppression still uses conversation watchers, not read marks.

## 14. The HTML feed, piece by piece

Every piece `web_views.chat_feed` and `live_activity` draw, and where it is in the JSON.

| HTML (`chat_feed`) | `data-k` | JSON |
|---|---|---|
| Empty chat ("Chat with <n>") | `empty` | `chat` null |
| "Show the N earlier messages" | `more` | `earlier` > 0 |
| The operator's turn: text with quotes and code, time | `u<k>` | `items[]` `user`: `text`, `ts` |
| "· during its reply" | | `user.interjected` |
| "· spoken" | | `user.via` `"voice"` |
| "✎ edited <path>" / "🗑 deleted <path>" | | `user.edits` / `user.deleted` |
| "💬 c3" (comments sent) | | `user.comments` |
| "👎 feedback" | | `user.feedback` |
| Its attachments (picture or 📎 file) | | `user.attachments` |
| `data-mid` | | `user.mid` |
| The answer: Markdown, time, "incomplete" | `a<k>` | `assistant`: `content`, `ts`, `incomplete` |
| "(no answer)" | | `content` `""` and `failure` null |
| "what it did (n)" | | `assistant.activity` |
| "Answered by <name> · <effort>" / "<name> was not available: answered by <fallback>" | | `assistant.model` |
| Document cards ("📄 ledger.md — changed") | | `assistant.docs` |
| Artifact cards ("▦ Forecast — created") | | `assistant.artifacts`, a list of `{slug, title, created}` |
| "💬 answered c3" / "💬 opened c4" | | `assistant.answered` / `assistant.opened` |
| Failure note, Retry, Activity · Services, Technical details | | `assistant.failure` |
| Thumbs, their reason, "sent HH:MM", Send… | | `assistant.rating`, `sent.rating` |
| Copy kept in view on the last answer | | `assistant.last` |
| "The first try failed and was sent again" | `a<k>` | `retried` |
| "<n> sent you a message / a question (answered)" | `s<file>` | `sent`: `kind`, `read`, `text`, `attachments` |
| Mark as read / Read | | `sent.receipt`, `assistant.receipt` (§4.5b) |
| "you … ⏾ next cycle · waiting/read" | `b<file>` | `later`: `read`, `text`, `attachments`, `comments`, `mid` |
| "Archived <time>. Reopen it to go on here." | `ended` | `ended` (+ `why`, `archived`) |
| Day separators | `day-<date>` | none: drawn by the app from `ts` |
| "replying since 14:05" and the clock | `live` | `reply.started` |
| The live activity, "· n steps", what it does now | `act` | `reply.activity` |
| The typing dots / the streaming answer | `wait` / `ans` | `reply.answer` `""` / not `""` |
| Stop the reply | | `can_stop`, §7.2 |
| A queued message, Cancel | `queue-<mid>` | `queued[]`, §7.1 |
| "👎 on its reply of … goes with your next message", × | `queue-feedback-<id>` | `pending_feedback[]`, §9 `unpend` |
| "✎ Your changes to … go to <n> with your next message" | `pend` | `pending_edits` |
| Archive thread | `acts` | `can_end`, §7.3 |
| Reopen (archived banner) | | `can_reopen`, §7.3a |
| The composer's sent ids (`data-sent-mids`) | | `mids` |
| New thread (header) | | §7.7 |
| Clear conversation (header ⋯) | `cleared-<i>` | `can_clear`, §7.4 |
| The thread's title, Rename (header) | | `chat.title`, §7.8 |
| Archived threads (header menu) | | §5 |
| State and "what a message does now" (header) | | `/instances`: `state`, `since`, `busy_note` |
| Next cycle's hint (composer) | | `/instances`: `next_cycle` |


## 15. Instance settings and service restarts

These routes use the same tailnet, host and device checks as the chat routes (§1.2). Writes log the paired
device's name. Settings contain only the fields below. They never include secrets, base URLs, tool switches,
plugin grants or global settings (those are §15.4's).

| Method | Route under `/app/v1` | Success |
|---|---|---|
| GET | `/settings/<n>` | 200, the settings object below |
| GET | `/chat-models/<n>` | 200, `{own, backends, choices}` (§7.12) |
| POST | `/settings/<n>` | 200, `{"settings": <fresh settings>, "applies": "next run" or "now", "notes": []}` |
| POST | `/settings/<n>/pause` | 200, `{"settings": <fresh settings>}` |
| POST | `/settings/<n>/resume` | 200, `{"settings": <fresh settings>}` |
| POST | `/instances/<n>/delete` | 200, `{"deleted": str, "archive": str or null}`, loopback only (§3.3) |
| GET | `/usage/<n>` | 200, the usage object (§15.3) |
| GET | `/heartbeat` | 200, the sidebar heartbeat (§3), or 304 |
| GET | `/version` | 200, `{"server": str, "api": int}`, plus `project` on loopback and `local_port`, `local_id` with `SHAFT_WEB_LOCAL` on (§19) |
| GET | `/local` | 200, `{"local_id": str}`, loopback only, no bearer; 404 over the tailnet (§19) |
| GET | `/changelog` | 200, `{"releases": [{"tag": str, "date": "YYYY-MM-DD", "title": str, "body": str, "running": bool}]}`, newest first (§19) |
| GET | `/services` | 200, `{"services": [<api>, <scheduler>], "version": str}` |
| POST | `/services/api/restart` | 200, `{"services": [<api>, <scheduler>], "version": str}` |
| POST | `/services/scheduler/restart` | 200, `{"services": [<api>, <scheduler>], "version": str}` |
| POST | `/services/scheduler/cancel` | 200, `{"services": [<api>, <scheduler>], "version": str}` |
| GET | `/server/restart` | 200, the server restart status (§15.2) |
| POST | `/server/restart` | 200, the server restart status with `state: "running"` (§15.2) |
| GET | `/supervisor/settings` | 200, `{"settings": [<setting>], "file": str}` (§15.4) |
| POST | `/supervisor/settings` | 200, `{"said": str, "settings": [<setting>], "file": str}` (§15.4) |

### 15.1 Settings

`GET /settings/<n>` returns these fields, all present:

| Field | Value |
|---|---|
| `instance` | str, the instance name |
| `paused` | bool, including a global operator pause |
| `model` | `{"value": str, "choices": [{"model": str, "label": str, "backend": str, "name": str}], "backend": str, "backends": [{"id": str, "label": str}]}` |
| `effort` | `{"value": str or null, "choices": [str] or null}` |
| `wake_interval` | `{"value": int, "effective": int}`, in minutes |
| `wake_on_messages` | `{"value": bool, "min_minutes": int, "per_day": int}`, off by default, with limits of 5 minutes and 20 wakes per server-local day by default |
| `cloud_cap` | `{"value": float or null, "spent_today": float}`, in dollars |
| `channel` | `{"value": str, "choices": ["auto", "web", "telegram"]}` |
| `operator_name` | `{"value": str}` |
| `voice_mode` | `{"value": str, "choices": ["on", "off"]}`: `VOICE_MODE`, `"off"` when its `config.env` has none |
| `reading_progress` | `{"value": str, "choices": ["on", "off"]}`: `READING_PROGRESS`, `"on"` when unset. Gives replies progress signals from SHAFT apps: answers shown, pages explicitly opened, and proposal decisions. Missing signals are unknown. Opening a page does not imply reading or approval. |
| `voice_effort` | `{"value": str, "choices": [str] or null}`: `VOICE_REASONING_EFFORT`, the reasoning effort on spoken turns. `""` (also when not set) means its `effort`. Choices are `""` and the effort choices; null when those are |
| `watch_mail`, `watch_calendar`, `watch_gchat`, `watch_messenger`, `watch_meetings` | Each has `{"value": str, "choices": ["off", "inbox", "wake"]}`. Defaults to `"off"`. |

Each model choice names its `backend` (`opconfig.backend`): a subscription plan SHAFT drives through its own CLI
(`codex`, `claudecode` for Claude Code, `grok`, `antigravity`), a cloud API billed per call (`openrouter`, `claude`,
`custom`), `selfhosted`, `local` (SHAFT's own server) or `other` (the current model, no longer offered). `name` is the
model without its plan prefix. `backends` lists every backend among the choices, plans first, with its label
(`Codex plan`, `Claude Code plan`, `OpenRouter (billed per call)`, …); `backend` is the current model's. The apps
offer the backend first and the models of that backend under it: choosing a backend saves its first model with the
same `model` field, so there is no separate setting. Older apps ignore the new keys and keep the flat list.

Model choices come from `opconfig.model_choices()`. Codex, Grok and Antigravity use their cached provider
listings, restricted by their `SHAFT_*_MODELS` settings when nonempty. Hidden Codex models are omitted.
Antigravity offers only Gemini bases with low, medium and high variants. Stale model lists return immediately
while one background refresh runs per provider in the process; without cached data the first read fetches inline.
A current model absent from that list is appended with its
model name as its label. Effort choices are the intersection of the instance's own `shaft/config.py` CHOICES
(parsed as text without importing or executing it) and the selected model's levels, ordered low, medium, high,
xhigh, max, ultra. The supervisor reads Codex levels from app-server `model/list` and OpenRouter levels from
`GET /api/v1/models`. These live listings are cached in `effort_catalog.json` under the supervisor state directory
for `SHAFT_EFFORT_CATALOG_HOURS` (default 24 hours). A failed refresh retains cached data; without cached data the
levels are unknown. Bonsai, Claude, Antigravity and Grok use provider tables probed on 2026-11-13. The supervisor
never offers none or minimal. Unknown choices are null; a model that accepts no levels has an empty list.
Wake `value` is the configured interval, or the scheduler default when missing or invalid.
`effective` comes from `autonomy.wake_interval`. Zero disables timed wakes. At zero, `wake_on_messages` lets
unread messages from the operator's other instances wake it within the reported limits.

`POST /settings/<n>` takes exactly `{"field": str, "value": <new value>, "expect": <displayed value>}`.
One field per request. Both values have the setting's type; booleans are not numbers. A missing field, extra field,
unknown field, wrong type or non-finite number gives `400 bad_request`. Domain writers validate allowed values.
The response includes `notes`, an empty list when there are none. A model switch resets incompatible efforts in
the same write and reports each reset in `notes`. The fresh settings include the new model's effort choices.

| `field` | Writer | `applies` |
|---|---|---|
| `model` | `opconfig.set_values`, with `expect` covering `LLM_MODEL`; couples `LLM_BASE_URL`, `LLM_REASONING_EFFORT`, `VOICE_REASONING_EFFORT` | `next run` |
| `effort` | `opconfig.set_values`; null unsets the key | `next run` |
| `wake_interval` | `opconfig.set_values`; the scheduler uses it on its next read | `now` |
| `wake_on_messages` | `core._update_tool_settings` with `expect`; both `value` and `expect` are booleans | `now` |
| `cloud_cap` | `core.limit_value` and `core._update_tool_settings` with `expect`; null removes the override | `now` |
| `channel` | `channel.set_preference` with `expect`; only `auto`, `web`, `telegram` | `now` |
| `operator_name` | `opconfig.set_values` | `next run` |
| `voice_mode` | `opconfig.set_values`; only `on` or `off`, else `409 refused` | `now` |
| `reading_progress` | `opconfig.set_values`; only `on` or `off`, else `409 refused` | `now` |
| `voice_effort` | `opconfig.set_values`; only `""` or an effort choice, else `409 refused` | `next run` |
| `watch_mail`, `watch_calendar`, `watch_gchat`, `watch_messenger`, `watch_meetings` | `opconfig.set_values` | `now` |

Cloud-cap null means the per-instance override is off, matching `shaft limits ... off`. The configured supervisor
default cap still applies. It does not mean unlimited cloud spending.

A stale `expect` gives `409 stale` with `settings` inside `error`, containing the fresh settings. A writer refusal
gives `409 refused` with its message. Config saves retain the domain writer's compare-and-set. Tool writers compare
and atomically replace under the tools-file lock, shared with CLI and web writes. If the tool settings file cannot
be read, the update returns `409 refused` with the reason and leaves the file untouched.

Pause and resume share the web action's command path. A pause applies now; a running cycle stops at its next turn.
Their bodies may be empty.

### 15.2 Services

Each service has `name: str`, `running: bool`, `pid: int or null`, `started: str or null`, `commit: str or null`,
`version: str or null`, and `busy: str`. The row's `version` is the service record's git describe, null when the service
is not running or has no record. The top-level `version: str` is the version of the web service serving `/app/v1`.
It is `"unknown — restart to record"` when that service has no record.
The service record supplies its process and version fields, with timestamps as in §1.6. `busy` is `actions.service_guard(name, "restart")` verbatim, empty when free. API replies hold the run lock and are included.
Only the scheduler also has `drain`, either null or `{"state": str, "waiting": [str], "deadline": str or null}`.
A pending restart request appears as `draining` before the first drain tick only when its PID matches the running scheduler. Leftover requests for dead processes are ignored.

API restart refuses with `409 busy` when its guard is nonempty. There is no force option. Otherwise it runs
`api restart` with `actions.SLOW_S`, as the web service action does for an installed API: it restarts the service in the
mode it runs in (never `tailscale serve`, no login or key change, so a local-only Mac needs no Tailscale), and is
refused while an instance is replying (`409 refused`, "<n> is replying in a conversation right now: try again when that
reply finishes"); a conversation that is open but quiet holds nothing back. Scheduler restart runs `autonomy restart`.
A pending drain is returned without requesting it again, preserving its deadline. Cancel runs
`autonomy restart --cancel`. A second restart while the same service's command runs gives `409 restarting`. The web service action shares this lock.
A failed command gives `409 refused` with the command's message. Successful commands return the fresh service list;
the app confirms an actual restart by polling for a changed PID. A tracked `drained` state keeps polling for up to 90 seconds after first observation; timeout is unconfirmed and a later refresh can still confirm the new PID. An untracked old `drained` record is ignored.

Only `api` and `scheduler` have individual restart routes. Other service names, including `web`, `telegram`, `model` and
`embed`, give `404 not_found`. Only the scheduler has a cancel route. Restart and cancel bodies may be empty.

`GET /server/restart` returns `{"pid": int, "state": str, "at": str or null, "error": str or null, "stale": [str]}`,
and with `?open=1` also `"open": {"conversations": int, "replying": [str], "cycles": [str]}`.
`pid` is the web process answering the request. `state` is `idle` before the first restart, `running`, `done`, or
`failed`. `at` is the accepted restart's start time (§1.6), or null when idle. `error` gives the reason when the
restart failed and is null otherwise. `stale` lists the running services among `api`, `telegram`, `scheduler`, and
`web` whose code changed on disk since they started (`version.service`). `open` is what a forced restart would
interrupt now (`server_restart.open_work`): the instances' open conversations counted (`runner.open_conversations`),
the instances replying, and the scheduler's runs as the scheduler guard sees them (`panel.scheduled_runs`: cycles,
sleeps, batteries, trial workers; one that cannot be read is named `unknown: …`). Anything else the scheduler runs ends
too. A server that answers `?open=1` without `open` has no force.

`POST /server/restart` accepts an empty body, or `{"force": bool}`, and starts `shaft restart --json` (`--force` when
forced) in its own session. The response has the same fields as GET but `open`, with state `running`. The command
requests a scheduler drain and restarts the running API, Telegram, and web services in that order. The app polls GET
until the state is `done` and the PID differs from the POST's PID, or until it reads `failed`. A restart process that
died before recording an outcome reads as `failed`.

The POST returns `409 busy` while an instance is replying and names the instance in the message. An open conversation
between replies can stay open. It returns `409 restarting` while a server restart or deploy holds the shared lock,
and `409 refused` for other refusals.

Forced (the apps' Restart Now, asked first with `open` counted), nothing is waited for: a pending scheduler drain is
withdrawn (its record marked `cancelled`) and the scheduler restarted at once with `launchctl kickstart -k` (its runs
end unfinished, as a forced scheduler restart does; one that already drained and is relaunching itself is only waited
for), then the API even while an instance is replying, then Telegram and web. The restart barrier
still holds new conversations until the services are replaced, `409 restarting` still applies, and the log names what
was cut (`actions.log_forced`). A non-boolean `force` is `400 bad_request`.

### 15.3 Usage

`GET /usage/<n>` reports what the instance's model consumed and what its provider says is left (`supervisor/usage.py`).
It is read-only and is not a setting: the Model pane reads it when it opens.

| Field | Value |
|---|---|
| `instance`, `model` | str: the instance and its `LLM_MODEL` now |
| `periods` | list, in this order: `today`, `7 days`, `30 days` (each counting today). Each has `label`, `days`, `since` (a date, `YYYY-MM-DD`), `calls`, `errors`, `input_tokens`, `cached_tokens`, `output_tokens`, `usd`, `priced_calls`, `plan_calls` (on a subscription plan: no charge per call), `unpriced_calls` (no price at all, e.g. self-hosted), `api_equivalent_usd`, `api_equivalent_calls`, `seconds`, `timed_calls`, and `models`: the same counts per model, busiest first, only when the period saw more than one model (else `[]`), and `sources`: the same counts per source, below |
| `daily` | 30 entries, oldest first, ending on today's local date. Each has `date` (`YYYY-MM-DD`), the same counts as a period, `models` with every model that has a row in the bucket, and `sources`. Empty buckets have zero counts, `models: []` and `sources: []`. |
| `hourly` | 24 entries, oldest first, ending at the current local hour. Same counts, models and sources as `daily`, with `hour` (`YYYY-MM-DDTHH`) in place of `date`. |
| `allowance` | null when the provider reports nothing (the Claude API, self-hosted and local models); else an object, below |
| `allowances` | list: `allowance` first when there is one (with `backend` and `in_use: true`), then every other offered plan that reports an allowance (Codex, Claude Code), each with `backend` and `in_use: false`, so the operator can weigh a switch of backend |
| `cap` | `{"daily_usd": float, "spent_today_usd": float}`, the instance's daily cloud cap; when the ledger cannot be read, `spent_today_usd` is null and `error` says why |
| `unreadable_rows` | int: ledger lines that could not be read and are not counted |
| `generated_at` | RFC 3339 time with offset |

The counts come from the instance's own rows in `cloud_usage.jsonl`; trial, battery and bake-off runs are billed under
other names and stay out. `input_tokens` is the whole prompt and `cached_tokens` the part read from the provider's
cache (a Claude API row's uncached input and cache counts are added up). A row with no tokens (one of a turn's parallel
tool calls) or a late usage report is not a call. `usd` sums what was billed; plan calls bill nothing, and the Claude
and Antigravity plans' `api_equivalent_usd` is what the same tokens would cost on the API, never money spent.
Models are ordered by input plus output tokens. `seconds` sums model time for counted calls with a numeric
ledger duration, rounded to three decimal places. `timed_calls` counts those calls. Divide `seconds` by
`timed_calls` for average latency when `timed_calls` is nonzero.

`sources` splits the counts by whom the calls served, always in this order and leaving out a source with nothing:
`conversation` (replies to the operator: app and web chat, voice, a terminal talk), `autonomous` (the instance's own
runs: cycles, sleep, write-ups) and `unattributed`. The broker writes the source on every row. A row from before rows
carried it takes the kind of the instance's run going on at its time (`served/<n>.runs.jsonl`); a row that no run
covers, or that a conversation and an autonomous run covered at once, is `unattributed`.

`allowance.kind` is `plan` or `credit`, with `provider` (a label). A plan has `windows`, shortest first, each
`{"name": "5 hours" | "week" | …, "window_mins": int or null, "used_percent": number, "resets_at": epoch seconds or
null, "expired": bool, "elapsed_percent": float or null}`, and `as_of` (epoch seconds of the report).
`elapsed_percent` is the share of the window that has elapsed, clamped to 0–100. It is null if the window
expired or the report lacks a reset time or window length. The Codex and Claude plans report windows (the
runner saves the last report in `codex_rate.json` / `claudecode_rate.json`); `expired` means the window passed its
reset with no report since. Other plans have no windows and a `note`. A credit (an OpenRouter key, `GET
/api/v1/key`, asked at most every 5 minutes) has `limit_usd` (null: no limit), `remaining_usd`, `used_usd`,
`used_today_usd`, `used_week_usd`, `used_month_usd`, `limit_reset` and `as_of`; the key is shared by every instance
using it. Either kind may carry `error` instead, saying what could not be read.

### 15.4 Supervisor settings

The supervisor's own settings (`shaft settings`, docs/configuration.md), as the web UI's Settings page shows them.
`GET /supervisor/settings` is `shaft settings --json` run as its own process (listing every setting imports every
module that declares one, which the API service must not do): each `<setting>` has `name`, `value` (the text in
effect for a fresh process), `source` (`env`, `file` or `default`), `default`, `help`, `group`, `services` (the
long-running services holding it, plus `runs`), `web` (false: set from a terminal only — ports, paths, endpoints),
`in_file` (its value in the settings file, or null), `not_live` (running services still holding another value),
`env` (its value in the API's own environment, or null), `kind` (`text`, `int`, `model`, `models`) and `choices`
(models to offer). It holds no secret: those are `.env` keys, never settings. A listing that fails is
`503 unavailable` with what the command said.

`POST /supervisor/settings` takes exactly `{"key", "value", "saw"}`: `key` a `SHAFT_…` setting, `value` one line of
at most 4,000 characters or null (back to the default: removed from the file), `saw` its `in_file` as the app showed
it (null: not in the file). It runs `shaft settings set KEY=VALUE` (or `unset KEY`) `--from-web` with `--expect
KEY=<saw>` (or `--expect-unset KEY`), so a terminal-only setting, a value its parser refuses and a value changed
since the app looked are refused (`409 refused` with the verb's reason and the fresh `settings` and `file` inside the
error), never overwritten. `said` is the verb's line: what was saved and which services must restart for it to be
live. The app restarts `api` and `scheduler` through §15.2; the others name their terminal command.

## 16. Cycles

The plan and cycle routes use the same `supervisor.cycles` models as the web Cycles page. All routes in this section
need a paired bearer (§1.2). Each returns `200` with an `ETag`; a matching `If-None-Match` returns `304` with an empty body.
An unknown instance returns `404 not_found`. Missing cost and duration stay `null`.
Live `doing`, tool arguments, tool results, and the web-only `where` field do not enter these responses.
The read-only list and detail routes carry each record's current rating. Rate, send, or clear it through §9.
Each action changes the list and detail ETags for responses that contain the record.
Older servers omit `rateable`.

### 16.1 `GET /app/v1/plan/<n>`

| Field | Type | Meaning |
|---|---|---|
| `now` | object | `{state, since, goal}`, described below |
| `check` | object | `{next, skipped, paused}`, described below |
| `next_step` | object or null | Latest next action: `{at, action, revise_if}`, described below |
| `unfinished` | list of str | What that cycle left unfinished |
| `commitments` | list | Promises to others, sorted by due date: `{id, promise, due, status}`, described below |
| `commitments_error` | str | Empty when read, otherwise why the ledger could not be read |
| `queue` | object | Described below |
| `projects` | object | The instance's projects (`memory/projects.jsonl`), described below |
| `goals` | str | The instance's goals Markdown |
| `goals_error` | str | Empty when read, `"no goals file"` when missing, otherwise why it could not be read |
| `improvement` | object or null | Latest Sleep or Reflection improvement plan: `{at, text}`, described below |
| `improvement_error` | str | Empty when read or missing, otherwise `"could not read memory/journal.md: <reason>"` |

`now.state`, `now.since`, and `now.goal` are strings or null. `now.since` is an offset timestamp when live state supplies a date and time. A clock string such as `"18:06"` is sent as given.
`goal` is non-null only in state `"in a cycle"`. `check.next` is next check text, and `check.skipped` is last skip text.
`check.paused` is a bool. Next can be `"paused"` or `"unknown"`, with a reason in skipped.

`next_step.at` is its cycle's offset timestamp or null. `action` is text, and `revise_if` is text or null.
Commitment `id`, `promise`, `due`, and `status` are strings, except an unparseable due is null.
Status is `"open"` or `"overdue"`. `improvement.at` is an offset timestamp or null, and `text` is the plan's text.

Queue fields:

| Field | Type | Meaning |
|---|---|---|
| `state` | str | `"rows"`, `"none"`, or `"unreadable"` |
| `open` | int | All open tasks |
| `overdue` | int | All overdue tasks |
| `error` | str | Empty when read or missing, otherwise why it could not be read |
| `rows` | list | At most ten open tasks, overdue first, then earliest due, then unparseable dates |
| `rows[].id` | int | Queue task id |
| `rows[].task` | str | Task text, at most 200 characters |
| `rows[].due_at` | str or null | Offset timestamp, plain date, or null (§1.6) |
| `rows[].due_at_text` | str, optional | Original nonempty text when due_at cannot be parsed; otherwise omitted |
| `rows[].overdue` | bool | Whether the task is overdue |

Projects fields (`supervisor.projects.panel`; an app may get no `projects` from an older server):

| Field | Type | Meaning |
|---|---|---|
| `open` | int | Open projects |
| `error` | str | Empty when read or missing, otherwise `"could not read memory/projects.jsonl: <reason>"`, with no rows |
| `rows` | list | Open projects first, soonest deadline first; then closed ones, newest close first |
| `rows[].id`, `name`, `success` | str | Its id, its name, and what "done" means for it |
| `rows[].status` | str | `"open"`, `"done"`, `"abandoned"` or `"failed"` |
| `rows[].opened_at`, `deadline` | str | Offset timestamps (§1.6) |
| `rows[].health` | str or null | Open: `"on track"`, `"at risk: <boundaries>"` or `"past boundary: <boundaries>"`, as on the stats page; closed: null |
| `rows[].hours_left` | number or null | Open: hours to the deadline (negative once past); closed: null |
| `rows[].calls`, `usd` | number or null | Open: measured use over its cycles; `usd` is null for a plan-billed model. Closed: null |
| `rows[].budget_calls`, `budget_usd` | number or null | Its budgets; null is unbounded |
| `rows[].evidence`, `closed_at` | str or null | Closed: the evidence it gave and the offset timestamp of the close; open: null |

### 16.1a `GET /app/v1/commitments/<n>`

The instance's scheduled plugins and open commitments, including commitments to itself. This read-only route
uses the same bearer, ETag and unknown-instance response as §16.1.

| Field | Type | Meaning |
|---|---|---|
| `jobs_off` | bool | Whether the operator turned scheduled jobs off for this instance |
| `groups` | list | All the instance's groups as `{id, name}`, in display order |
| `jobs` | list | Declared jobs, by plugin name |
| `not_run`, `changing` | list of str | Reasons schedules are not run, and sorted names of scheduled plugins with uncommitted changes |
| `jobs_error` | str | Empty when read, otherwise why jobs could not be read (also when git cannot tell which plugins are committed: then no job runs), with empty lists and `jobs_off: false` |
| `commitments` | list | Open and overdue commitments, sorted by the moment each is due |
| `commitments_error` | str | Empty when read, otherwise why the ledger could not be read, with an empty commitments list |

Each job has these fields.

| Field | Type | Meaning |
|---|---|---|
| `plugin`, `description` | str | Plugin name and manifest description (at most 300 characters) |
| `every_minutes`, `now_every_minutes` | int | Declared interval and current interval including failure back-off |
| `can_wake`, `long` | bool | Whether the job may wake the instance and whether it is a long job |
| `publishes` | list of str | Sorted publication target paths |
| `last_run`, `last_ok`, `next_run`, `running_since` | str or null | Offset timestamps (§1.6). Last run is the newest run in the log (a skipped one is not a run). Next is the last start plus the current interval, null for a long job waiting to resume (it goes at the next tick). Running since is set while the process is alive. |
| `fails` | int | Consecutive failures under the current schedule since the last success or repair marked fixed |
| `last_error` | str or null | Last recorded error, cleared when a repair is marked fixed, at most 500 characters |
| `state` | str | In precedence order, `"off"`, `"running"`, `"resuming"` (a long job that saved its place), `"failing"`, `"not run yet"`, `"ok"` |
| `recent` | object | `{runs, failed}` counts (int) over the last 50 finished runs, excluding skips, refusals and runs stopped for resumption |
| `runs` | list | Up to ten run-log entries for this plugin, newest first, excluding repair marks |

Each run has `at` (offset timestamp or null), `outcome` (`"ok"`, `"failed"`, `"skipped"`, `"refused"` or
`"stopped"` for resumption), `seconds` (number or null), `delivered` and `woke` (bool; `woke`: the run asked to wake the instance), `published` (list of str)
and `error` (str or null, at most 200 characters).

Each commitment has `id`, `promise`, `due` (offset timestamp, plain date or null), `status` (`"open"` or
`"overdue"`), `made_to`, `criterion` (str), and `self` (bool, true when made to `"self"`, `"own"` or the
instance's own name).

Each job and commitment also has `group` (`{id, name}` or null) and `group_by` (`"operator"`, `"instance"`,
`"thread"`, or null). An explicit choice of no group has a null group and the author of the choice.
Otherwise a reminder or promise follows the current group of its origin thread.

### 16.1b `POST /app/v1/work-group/<n>`

Accepts `{work, group_id}`. The work key is `job:<plugin>`, `reminder:<id>`, or `promise:<id>`.
The group ID is a string or null (explicitly no group). Returns `200 {work, group, group_by}` with
`group_by: "operator"`. Only the operator can change an operator's choice. A link grants no access.
Missing work or group returns `404 not_found`, a refused write returns `409 refused`, and missing fields or
bad types return `400 bad_request`.

### 16.1c Autonomous work

`GET /app/v1/work/<n>?all=1` returns the instance's autonomous work with the same bearer and ETag as §16.1.
Filing runs in the background. The first filing pass looks back three days, and the store remembers that boundary.
Reads use the episode index and current cycle activity without calculating daily spend. Filing reads the full
episodes it is about to classify. Malformed facts are skipped, and a cycle that cannot be read stays unfiled and shows in `error`. An unreadable episode day in the filing window also shows in `error`. A provider failure stops the pass.
An invalid classification leaves the record unfiled while the pass continues. After three passes with an invalid
answer, the record gets its own work, titled with the first ten words of its goal. The store remembers the attempts.

An open operator promise has its own row until a filing record exists. Operator promises must be filed as work.
The default listing omits quiet filed works and those the operator stopped following. A live classification can add
a temporary work in the API process until the cycle ends. A failed live classification is retried at most once
a minute per instance.

The classifier writes titles, reasons and changes in the language most existing works use, or in the record's
language when there are no existing works. Titles are cut to ten words. A recurrent daily or weekly routine
is one work across its days. Records join an existing work only when they advance the same outcome. Changes
describe results for the operator. Finished means nothing is left to do, decide or wait for, including a one-off
check with no findings. The classifier's `news` lists the chosen existing works that get a new result, event,
answer, decision or request. Checks that only confirm what was known leave that list empty.

A later promise or a record with news reopens closed work. A delivery or a question for the operator can
also reopen it when the record belongs to just one work. Promises use their creation time. Cycles use their
start time for a closure by the instance and their end time for a closure by the operator.

| Field | Type | Meaning |
|---|---|---|
| `now` | object or null | Live cycle, including while paused for a conversation. `{goal, since, work, paused}`. `goal` is empty before it is declared, `since` is the cycle start or null, and `work` is `{id, title}` or null while unclassified. `paused` is true while the cycle is stopped for a reply. |
| `last_cycle` | timestamp or null | Newest finished live cycle's timestamp. |
| `works` | list of Row | Newest record first. |
| `upkeep` | object | `{count, rows: [{at, goal}]}` for the last 24 hours, at most 30 rows, newest first. |
| `unfiled` | int | Records awaiting filing; 0 with filing switched off. |
| `error` | str | Empty on success, otherwise why the store or last filing failed. |
| `waits` | list of Wait | What the instance waits for from others (not from the operator), soonest deadline first. Absent on older servers. |

A Wait is `{id, what, source, person, since, due, cid}`. `source` is `mail`, `gchat`, `messenger`, `drive` or a later
kind. `person` is who should write or edit, or empty. `due` is the deadline. `cid` is the conversation the work came
from, or null.
`POST /app/v1/waits/<n>/close` with `{"id":"wait-1"}` ends one and returns `{"ok":true}`. The instance is not woken.
An unknown id returns `404 not_found`, one that is closed already `409 refused`, and a store that cannot be read
`503 unavailable`: nothing was closed.

Each Row has these fields.

| Field | Type | Meaning |
|---|---|---|
| `id`, `title`, `why` | str | Stable work ID (`w-` with eight hexadecimal digits, or `promise:<id>` while unfiled), title and reason. |
| `state` | str | `waiting`, `working`, `stuck`, `scheduled`, `delivered`, `open` or `quiet`. See precedence below. |
| `change` | str | Newest recorded change, empty if none. |
| `at` | timestamp | Newest record time. |
| `next` | object or null | Soonest future open promise, `{at, text}`. Date-only deadlines use the end of the local day and are sent as plain dates. |
| `changed` | bool | A change is newer than the shared seen mark. First backfill starts seen. |
| `delivered_at` | timestamp or null | Latest delivery recorded by the supervisor. |
| `group` | object or null | `{id, name}` of the group its newest grouped promise belongs to (§16.1a), else null. |
| `count` | int | Number of linked records. |
| `closed` | object or null | `{at, by, why}` when closed. `by` is `operator` or `instance`. Only the instance supplies a reason, up to 200 characters. |
| `closable` | bool | Whether the operator can close this filed work now. The work has no closure, waiting item, running cycle or linked open promise. |

The first applicable rule sets the state. A work is waiting while it has a waiting item and working while its
cycle runs. It is stuck if a promise is more than an hour overdue, or if the work has no closure, its two
newest cycles ended badly and the newest is at most 24 hours old. A future open promise makes it
scheduled. A linked promise due now or up to an hour overdue makes it open. It is quiet when every record
resolves to a kept promise. Closed work is delivered if the instance closed it and a delivery exists, and quiet
otherwise. For the remaining work, a recorded delivery makes it delivered when the work is finished or the
newest record contains a delivery. Unfinished work touched within the last 24 hours is open. The rest is quiet.
A document alone is a result. Delivery requires a message or a verified reMarkable send.

`GET /app/v1/work/<n>/<id>` returns the Row with these extra fields. A merged ID resolves to its destination.

| Field | Type | Meaning |
|---|---|---|
| `events` | list | Up to 60 changes, newest first, `{at, text, facts: [Fact], asked: bool}`. |
| `results` | list | Unique facts, newest first. |
| `promises` | list | `{id, promise, due, status, criterion, group}` from the ledger. `due` can be a plain date. `group` is the resolved `{id, name}` or null. |
| `chats` | list | `{cid, title}` for linked conversations. |
| `stopped` | bool | Whether the operator stopped following this work. |

A Fact has `kind`, `at`, `ref`, `title`, and `cid` (chat ID or null). Kinds are `message` (message filename),
`document` (path inside `notes/docs/` or delivered attachment feed path `message/<file>/<index>`),
`artifact` (slug), `draft` (Gmail draft ID), `remarkable` (document ID), and `chat_draft` (draft card ID).
All timestamps follow §1.6.

`POST /app/v1/work/<n>/<id>` accepts `{"action":"merge","into":"<id>"}`, `{"action":"stop"}`,
`{"action":"follow"}`, `{"action":"done"}`, `{"action":"reopen"}` or `{"action":"seen","at":"<timestamp>"}`.
`POST /app/v1/work/<n>` accepts
`{"action":"seen_all","at":"<timestamp>"}`. Success returns `{"ok":true}`. Seen marks advance across devices.
Stopped work continues collecting records. Done closes a work. If it is already closed, Done succeeds without
changing the closure. Settle linked open promises before closing work. Waiting work and work the running
cycle was filed to also refuse a new closure. Reopen clears the closure. A merge keeps the destination's
closure only when both works were closed. Missing work returns `404 not_found`, malformed actions return
`400 bad_request`, and refused actions return `409 refused`.

### 16.2 `GET /app/v1/cycles/<n>?before=&filter=`

`filter` is `""` (All), `"yours"` (For you), `"short"` (Fell short), or `"delivered"` (Delivered).
`before` is an inclusive server date in `YYYY-MM-DD` form. Omitted or empty values start at the newest day.
Any other filter, or an invalid nonempty date, returns `400 bad_request` in the §1.5 error form.

| Field | Type | Meaning |
|---|---|---|
| `days` | list | At most seven days with matching rows, newest first |
| `next` | str or null | Next inclusive `before` cursor as a plain server date; null when there are no more days |
| `judge_error` | str | Empty when read, otherwise why judgments could not be read |
| `days[].date` | str | Plain server date, `YYYY-MM-DD`, never a timestamp |
| `days[].skipped_lines` | int | Unparseable records skipped in that day's log |
| `days[].counts` | object | Counts for all cycles in that day, before filtering; fields below |
| `days[].rows` | list | Matching rows, newest first; fields below |

Counts are integers: `cycles` is the number of live cycles; `yes`, `partial`, `no`, and `none` count the instance's
claims, with `none` counting missing or unknown claims. `judged` counts cycles with a verdict, and `for_you` counts
cycles with operator origin. `delivered` counts cycles that delivered something (the `delivered` filter), and
`fell_short` counts cycles the `short` filter keeps: a judge's `partial` or `no`, or, with no verdict, a claim other
than `yes` (a judge's `yes` wins over a claim of `no`, as the apps' outcome mark does). Both
were added in v0.92.0; an app reading an older server treats them as absent. Judge verdicts are separate and never
added to claim counts.

Each row:

| Field | Type | Meaning |
|---|---|---|
| `id` | str | Raw stored timestamp, also the detail route's ts |
| `at` | timestamp or null | Offset timestamp (§1.6) |
| `kind` | str | `"cycle"`, `"sleep"`, or `"reflection"` |
| `goal` | str or null | Goal, at most 300 characters |
| `claim` | str or null | Instance's own claim, usually `"yes"`, `"partial"`, or `"no"` |
| `verdict` | str or null | Judge's verdict, separate from the claim |
| `delivered` | bool | A cycle delivered through a nonempty method other than `"none"` |
| `origin` | str or null | Instance's recorded origin |
| `ended_by` | str or null | How the cycle ended |
| `rateable` | bool | `true` for all three record kinds |
| `rating` | object or null | Same fields as a chat answer's rating (§4.5), with `pending: false`. Null when unrated. |

### 16.3 `GET /app/v1/cycles/<n>/<ts>`

`ts` must match `YYYY-MM-DDTHH:MM:SS` exactly, without an offset or fractional seconds.
An unknown cycle, an invalid timestamp, or another path shape returns `404 not_found`.

| Field | Type | Meaning |
|---|---|---|
| `id` | str | Raw stored timestamp |
| `at` | timestamp or null | Offset timestamp (§1.6) |
| `kind` | str | `"cycle"`, `"sleep"`, or `"reflection"` |
| `content` | str or null | Sleep or reflection text; null for a cycle |
| `planned` | object or null | Recorded intent; null for sleep, reflection, or missing intent |
| `did` | object | Recorded action and usage, fields below |
| `result` | object or null | Claim and judgments; null for sleep or reflection |
| `left` | object or null | Remainder; null for sleep or reflection |
| `rateable` | bool | As in the list |
| `rating` | object or null | As in the list |

`planned` contains `goal`, `success_criterion`, `origin`, and `origin_ref` (strings or null), `confidence`
(number or null), `predictions` (list containing only string predictions), and `attention` (list of strings).
Missing predictions or notes are empty lists. Structured attention joins `source` and `why` as
`"source: <source>; why: <why>"`.

`did` contains `what_happened` (string or null), `duration_s` (integer or null), `usd` (number or null),
`tool_calls` (integer count only), `ended_by`, `wrapped_up`, and `delivered_via` (strings or null).

`result` contains `claim` (string or null), `surprises` and `doubts` (lists of strings), `judge_error`
(string, empty when read), and `judge` and `second` (objects or null). Structured surprises join `expected`,
`observed`, and `so_what` as `"expected: <expected>; observed: <observed>; so what: <so_what>"`.
Structured doubts join `step` and `what` as `"step: <step>; what: <what>"`.
Other note shapes become strings, as on the web page.
Each judgment contains `verdict`, `claim_supported`, `first_error`, `reasoning`, `model`, and `error`.
`claim_supported` is a bool or null, and `first_error` is a sentence string or null. The remaining fields are strings
or null, except `error` is always a string.
A failed judge can have a null verdict and a nonempty error. The instance's claim remains separate.

`left` contains `unfinished` (list of strings), `next_action` (the recorded object or null), and `next_goal`
(string or null). A next action normally contains `action` and `revise_if` text.

## 17. Voices

Each instance speaks with its own voice, one per language (`"en"`, `"it"`). The voices are kept by the supervisor
(`supervisor/voices.py`, `.supervisor/voices.json`), not in the instance's `config.env`, so the iPhone and the Mac use
the same one. Two instances never hold the same voice for a language. The instance proposes its own voice with the
broker tool `propose_voice`; the operator accepts or rejects the proposal here, or picks a voice, which overrides it.
The instance can also change its speed or voice with `set_my_setting`. Voice mode re-reads both after that tool ends successfully.
Voice assignments and proposals answer `409 refused` with the reason (`voices.Refused`), for example an unknown
language, an unavailable voice, or a voice another instance holds.

| Method | Route under `/app/v1` | Request (JSON) | Success |
|---|---|---|---|
| GET | `/voices/<n>` | | 200, the voices object below |
| POST | `/voices/<n>` | `{"language", "identifier"}`: pick that voice (`by: "operator"`); `{"language", "clear": true}`: no voice for that language; `{"speed": number}`: playback speed (`0.5`–`2.0`, default `1.0`); `{"emotion": bool}`: whether its sentences can have a tone; or `{"hears_manner": bool}`: whether the instance receives spoken-manner notes | 200, the voices object |
| POST | `/voices/<n>/proposals/<id>` | `{"accept": bool, "reason": str}` (`reason` optional): the instance is told either way, with the reason on a rejection | 200, the voices object |
| POST | `/voices/report` | `{"platform": "ios" or "macos", "voices": [{identifier, name, language, quality}]}`: the device's installed voices (`AVSpeechSynthesisVoice.speechVoices()`), replacing that platform's list | 200, `{"available": …}` |
| POST | `/chat/<n>/prepare` | Optional `cid` only (§6.1a) | 200 or 202, preparation status |
| POST | `/chat/<n>/voice/warm` | Optional `cid`, `text`, `over` (§6.2) | 200 or 202, preparation status |
| POST | `/chat/<n>/voice/heard` | `cid`, `mid`, `turn_end_s`, `total_s` (§6.4) | 200 |
| POST | `/chat/<n>/voice/position` | `cid`, `reply`, `before`, `heard`, `cut`, `cut_heard`, `why` (§6.5) | 200 |
| POST | `/chat/<n>/voice/log` | `cid`, `rows` (§6.6) | 200 |
| POST | `/chat/<n>/voice/results` | `session`, optional `cid`, `said`, `over` (§6.7) | 200, cycle results to read aloud |
| POST | `/speech` | `{"voice": str, "text": str}` (§6.3) | 200, streamed PCM |

Any other shape: `400 bad_request`. `/voices/report` is matched before `/voices/<n>`, so an instance named `report`
cannot have its voices read here.

The voices object:

| Field | Type | |
|---|---|---|
| `voices` | object | `{"en": voice or null, "it": voice or null}`. A voice: `{identifier, name, by, ts}`, `by` `"operator"` or `"instance"` (a proposal accepted), `ts` a timestamp |
| `proposals` | list | the instance's proposals: `{id, language, identifier, name, why, ts, state}`, `state` `"open"` until decided |
| `available` | object | `{platform: [voice]}`: device reports and available server voices, `{identifier, name, language, quality}` (`language` BCP-47, `quality` `"default"`, `"enhanced"` or `"premium"`) |
| `speed` | number | how fast this instance speaks on every device (voice mode, CarPlay, read aloud, Co-work, the watch), 0.5–2.0, default 1.0: in a server voice, in a chosen device voice and in the device voice standing in alike |
| `emotion` | object | `{"on": bool, "available": bool}`. `on` is the operator's switch, default true. `available`: a voice assigned to the instance can say a sentence in a tone |
| `hears_manner` | bool | the operator's switch for spoken-manner notes, default true. Operator-only: instances cannot change it through `set_my_setting` |

SHAFT adds available server voices under `"server"`. Only SHAFT can supply this platform and its identifiers.
Pocket voices have identifiers `server:pocket:<voice>`, locale `it-IT`, and names such as
`Giovanni (Pocket)`. ZONOS voices have identifiers `server:zonos:<voice>` and names such as `Ginevra (ZONOS)`.
The ZONOS voices are Giovanni, Ginevra and Lorenzo (`it-IT`), Savannah and Wyatt (`en-US`), and Imogen and Rupert (`en-GB`).
A voice that can say a sentence in a tone has `"emotion": true` (the ZONOS ones); others lack the field.
All server voices have quality `"premium"`. Each engine's voices appear after its setup is complete and while it
is enabled. Apps play an assigned server voice through §6.3.

The app reports its voices at launch and when the voice settings open. If the assigned voice is unavailable, the app
tries the same voice at another quality, then another voice of the same locale, then the system voice for the language.

Read aloud uses the instance's voice for the voice-mode language on this device. Voice mode waits up to 3 seconds
for the assignment and read aloud waits up to 2 seconds. Both can use the last assignment saved on the device.

## 18. Setup

The Mac app's setup wizard creates an instance, stores the provider keys, switches the provider, grants access and
asks the new instance for its welcome. The routes need the bearer like every other route (§1.2), on the tailnet or
on loopback; the wizard uses loopback (`shaft web pair --local`). The routes that decide where model calls go or what
holds a key — `/setup/secret`, `/setup/provider`, `/setup/provider/check`, `/setup/telegram` and
`/setup/telegram/service` — answer only loopback: from the tailnet they are `403 local_only` ("Do this on the Mac that
runs SHAFT") and run nothing, so a device paired over the tailnet cannot point every instance's model traffic at an
endpoint of its choosing (`SHAFT_CUSTOM_BASE_URL` is also terminal-only on the web Settings page). Each state change
runs the CLI verb an operator would
type (`supervisor/actions.py`: `run_json` for the verbs that answer in JSON, `run_now` for the others), logged as
`app <device name>: operator ran shaft …`, so every verb's own checks and refusals apply. A key or a token goes to the
verb's **stdin**, never into its arguments, a log line or an answer.

| Method | Route under `/app/v1` | Request (JSON) | Success |
|---|---|---|---|
| POST | `/setup/instance` | `{name, operator, model, drive, autonomy}` | 200, `{"instance", "done", "paused"}` (§18.1) |
| GET | `/setup/drives` | | 200, `{"drives": [preset]}` (§18.2) |
| GET | `/setup/models` | | 200, the model setting's shape without an instance: `{value, choices, backend, backends}` (§18.1) |
| POST | `/setup/secret` | `{name, value}` | 200, `{"said": "<NAME> saved"}` (§18.3) |
| GET | `/setup/secrets` | | 200, `{"names": [str]}` (§18.3.1) |
| POST | `/setup/provider` | `{provider, model?, judge_model?, base_url?, price_in?, price_out?, judge_price_in?, judge_price_out?, vision?}` | 200, the coverage (§18.4) |
| POST | `/setup/provider/check` | `{provider}` | 200, one row per model (§18.4) |
| POST | `/setup/telegram` | `{name, token}` | 200, `{"said": <the verb's line>}` (§18.5) |
| GET | `/setup/telegram/status/<n>` | | 200, the Telegram status (§18.5) |
| POST | `/setup/telegram/pair/<n>` | (empty) | 200, the status with `code` and `minutes` (§18.5) |
| POST | `/setup/telegram/service` | (empty) | 200, `{"said": <the verb's line>}` (§18.5) |
| GET | `/access/<n>` | | 200, the access object (§18.6) |
| POST | `/access/<n>` | `{grant, action, alias?, what?, all?, writable?, signed?, unfiled?, level?}` | 200, the fresh access object, with `granted` after a folder grant (§18.6) |
| GET | `/keys/<n>` | | 200, `{"keys": [key]}` (§18.6.1) |
| POST | `/keys/<n>` | `{name, value, hosts, header?, scheme?, replace?}` | 200, the fresh keys object (§18.6.1) |
| POST | `/keys/<n>/login` | `{name, digest, username?, password?, cloud?, account?}` | 200, the fresh keys object, with `warning` when the service could not be reached (§18.6.1) |
| POST | `/keys/<n>/account` | `{name, username?, password?}` | 200, the fresh keys object (§18.6.1) |
| POST | `/keys/<n>/reveal` | `{name}` | 200, `{name, username, password}`, with `Cache-Control: no-store` (§18.6.1) |
| POST | `/keys/<n>/devices` | `{name}` or `{name, digest, devices, commands}` | 200, the fresh keys object: asks the service for a cloud login's devices, or keeps the operator's choice (§18.6.1) |
| POST | `/keys/<n>/delete` | `{name}` | 200, the fresh keys object (§18.6.1) |
| GET | `/orders/<n>` | | 200, the orders object (§18.6.2) |
| POST | `/orders/<n>` | `{text}` | 200, the fresh orders object (§18.6.2) |
| POST | `/orders/<n>/drop` | `{id}` | 200, the fresh orders object (§18.6.2) |
| GET | `/ssh/<n>` | | 200, the SSH hosts object (§18.6.4) |
| POST | `/ssh/<n>/scan` | `{host, port}` | 200, the key the host shows (§18.6.4) |
| POST | `/ssh/<n>` | `{label, host, port, user, host_key}` | 200, the fresh SSH hosts object, with `added` (§18.6.4) |
| POST | `/ssh/<n>/<id>/test\|mode\|trust\|remove` | see §18.6.4 | 200, the fresh SSH hosts object (§18.6.4) |
| GET | `/ssh/<n>/<id>/log` | | 200, `{"runs": [run]}` (§18.6.4) |
| GET | `/mac-commands` | | 200, `{"macs": [mac]}` (§18.6.5) |
| POST | `/mac-commands/on` | `{name, machine, secret, grants, id, held}` | 200, `{id, name, grants}` (§18.6.5) |
| POST | `/mac-commands/grants` | `{grants}` | 200, `{id, name, grants}` (§18.6.5) |
| GET | `/mac-commands/work` | `?wait=<seconds>&nonce=<hex>` | 200, `{id, grants, request}` (§18.6.5) |
| POST | `/mac-commands/answer` | see §18.6.5 | 200, `{"ok": true}` |
| POST | `/mac-commands/<id>/off` | `{}` | 200, `{"ok": true}` (§18.6.5) |
| GET | `/mac-commands/<id>/log` | | 200, `{"runs": [run]}` (§18.6.5) |
| GET | `/urgent-alerts/<n>` | | 200, the urgent alerts object (§18.6.3) |
| POST | `/urgent-alerts/<n>/cancel` | `{id}` | 200, the fresh urgent alerts object (§18.6.3) |
| GET | `/google/clients` | | 200, `{"clients": [str]}` (§18.7.2) |
| POST | `/google/clients` | `{"client", "json"}` | 200, `{"said"}` (§18.7.2) |
| POST | `/google/<alias>/login` | `{"address", "client"}` or empty | 200, `{"url"}` (§18.7.2) |
| GET | `/google/<alias>/login` | | 200, login status (§18.7.2) |
| DELETE | `/google/<alias>/login` | | 200, cancellation outcome (§18.7.2) |
| GET | `/google/<alias>/labels` | | 200, `{"alias", "labels": [str]}` (§18.7) |
| GET | `/google/<alias>/calendars` | | 200, `{"alias", "calendars": [{id, title, primary, access}]}` (§18.7) |
| POST | `/google/<alias>/documents` | `{"name"}` | 200, `{"url"}` (§18.7.1) |
| GET | `/google/<alias>/documents` | | 200, picker status (§18.7.1) |
| POST | `/setup/hello/<n>` | (empty) | 200, `{"said", "chat": {"id", "title"}}` (§18.8) |
| POST | `/setup/autonomy/<n>` | `{then}` | 200, `{"instance", "then"}` (§18.9) |

A missing or extra field, or a field of the wrong type: `400 bad_request`, and nothing runs. A verb that refuses:
`409 refused` with the verb's own words. The app shows those words as they are, so every verb a route runs says what
to do in the app, never a terminal command: a `--json` verb, and any verb run for an app (`SHAFT_APP_WORDING`,
`actions._run`), uses the app's wording (`core.say`); the terminal keeps its own.

### 18.1 `POST /setup/instance`

Runs, in order, as the device:

1. `new <name> --json --paused-until-first-reply resume|stay` (`autonomy` `"own"` → `resume`, `"talk"` → `stay`), with
   `actions.SLOW_S`. The instance is created paused; its first-reply marker says what the operator's first answered
   reply does (`resume`: the scheduler takes it from there; `stay`: it stays paused, talking only when talked to).
   Pausing the instance before that reply turns `resume` into `stay`.
2. `config <name> set OPERATOR_NAME=<operator> LLM_MODEL=<model>`.
3. `drive <name> set --file <temporary file> --expect-sha <sha>`, where `<sha>` is that of the `drive.md` `shaft new`
   left (the template's): a drive.md changed meanwhile is refused. When `drive` is the template's text already,
   nothing is written. The temporary file (`.supervisor/web/drive-*.md`) is removed either way.

It does not send the opening: that is `/setup/hello/<n>`, the wizard's last step, once access is granted.

`name`, `operator` and `model` are one non-empty line each (`name` at most 31 characters; `shaft new` checks the
rest: lowercase letters, digits and `-`, not `operator`, not taken). `drive` is the drive's text, at most 20000
characters. `autonomy` is `"own"` or `"talk"`. If the config writer would reject the model, the route returns
`400 bad_request` before it runs any command. Both use `opconfig.base_url_for` to check model availability.

Success: `{"instance": str, "done": ["new", "config", "drive"], "paused": bool}`. A refused step answers
`409 refused` with that verb's message and `done`, the steps already completed, inside `error`:

```json
{"error": {"code": "refused", "message": "refused: drive.md changed since you looked: reload it", "done": ["new", "config"]}}
```

An instance whose `new` succeeded stays created (and paused); the app shows the message and lets the operator fix the
setting and send the same request again, or `shaft delete <name>`. A request naming an instance that exists and still
has its first-reply marker (a setup made it, and nobody has answered it yet: a later step was refused, or the app quit
before it heard the answer) skips `new` and runs the remaining steps, `done` then listing all three; its first-reply
choice is left as it is (§18.9 changes it). Any other existing name is `new`'s own refusal ("already exists").

#### `GET /setup/models`

Returns the same `{value, choices, backend, backends}` as a settings `model` (§5).
`choices` lists the models from `opconfig.model_choices`. If the first instance's `LLM_MODEL` appears in
`choices`, `value` suggests that model. Otherwise, `value` suggests the first choice. If the list is empty,
`value` is an empty string and `backend` is null. The Mac app sends the selected model to `/setup/instance`.

### 18.2 `GET /setup/drives`

`{"drives": [{id, title, text, suggests}]}`, four presets from `supervisor/drive_presets.py`, in this order:

| `id` | `title` | `suggests` |
|---|---|---|
| `assistant` | Personal assistant | `mail`, `calendar`, `drive` |
| `research` | Research partner | `web`, `drive` |
| `builder` | Builder | `web`, `folder` |
| `improve` | Just improve yourself | (none) |

`text` is a whole `drive.md`, addressed to the instance; the app shows it editable and sends the edited text with
`/setup/instance`. The `improve` text is the template's own `drive.md`, read when asked (`409 refused` when it cannot
be read). `suggests` names the access rows (§18.6) the Access step pre-ticks: `folder`, `browser`, `web` (web search:
its key through `/setup/secret`), `telegram`, `mail`, `calendar`, `drive`, `chat`.

### 18.3 `POST /setup/secret`

`{"name": str, "value": str}`: `secrets set <NAME> --json`, the value (one line) on stdin. The allowed names are
`OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `SCRAPEBADGER_API_KEY`, `SHAFT_CUSTOM_API_KEY`, and `HF_TOKEN`.
Other names get `400 bad_request` with the list of allowed names. The route excludes the server's own credentials
(`SHAFT_API_KEY`, `SHAFT_INBOX_KEY`, `SHAFT_API_LOGINS`), Google clients, and Telegram tokens.
An empty or multiline value gets `400 bad_request`. The answer never carries the value.

#### 18.3.1 `GET /setup/secrets`

Runs `secrets list --json` on loopback only. A tailnet device gets `403 local_only`. The response contains only
names from §18.3 that are set, in that section's order. A verb refusal gets `409 refused`.

#### 18.3.2 Server keys (Mac)

The Mac app's Settings → Server keys lists §18.3's names as Set or Not set and saves a new value with §18.3. Both routes
answer only loopback, so the section needs the server on this Mac, not `~/SHAFT`. A loopback pairing shows it at once. A
pairing over the tailnet shows it when `/version` names `local_port` and `local_id` (§19) and
`http://127.0.0.1:<local_port>/app/v1/local`, asked without a bearer, answers the same `local_id`: the app then sends
both routes there with its bearer. The bearer never goes to that port before the ids match, so another process that
took it (the server being on another Mac) never receives it. A server on another Mac, or this Mac's with
`SHAFT_WEB_LOCAL` off, shows no section; the app asks again each time Settings opens.

### 18.4 `POST /setup/provider` and `/setup/provider/check`

`/setup/provider` runs `provider use <provider> --json` (`openrouter`, `codex` or `custom`) with `actions.SLOW_S`; each
optional field becomes its flag: `model` `--model`, `judge_model` `--judge-model`, `base_url` `--base-url` (strings);
`price_in`, `price_out`, `judge_price_in`, `judge_price_out` (numbers ≥ 0, dollars per million tokens); `vision`
(`true` adds `--vision`). The verb decides which fields a provider takes (`409 refused` with its words, e.g. "custom
needs --model"). Keys are set first with `/setup/secret`. Success:

| Field | Type | |
|---|---|---|
| `provider` | str | the provider |
| `model` | str | the instance model it suggests: a new instance's `LLM_MODEL` (`--model` when given; else OpenRouter's first instance model, or Codex's default) |
| `changed` | [str] | the settings it changed |
| `covers` | [str] | what the provider now runs, of `instances`, `judge`, `judge2`, `coder`, `consult`, `describe`, `recap`, `work`, `trial` (`supervisor/provider.py` `FUNCTIONS`) |
| `off` | [{`function`, `why`}] | what stays off with this provider, and why |
| `not_live` | [str] | the running services (`api`, `web`, `scheduler`, `telegram`) that still hold another value of a setting the preset wrote (changed now or by an earlier save): the wizard restarts each (`api restart --json`, `web restart --json`, `autonomy restart`, `telegram restart`, as local processes, web last), waits for the web service to answer again, and only then runs Test |

`/setup/provider/check` (`{"provider"}` alone) runs `provider check <provider> --json` with `2 × actions.SLOW_S`: one
minimal live call per configured model of the provider; a `custom/` model the instances run on is also asked once as a
stream, as the broker asks it (an endpoint that answers a stream request with one `application/json` reply is read as
one complete chunk). `{"provider", "ok": bool, "models": [{ok, model, error}]}`:
`ok` is true when every model answered; a model that failed is a row with the provider's own error, not a refusal.
A check that could not run at all is `409 refused`.

### 18.5 Telegram: `/setup/telegram`, its service and its pairing

A bot works once three things hold: its token is saved, the Telegram service runs (restarted after a new bot, so it
reads it), and the operator's Telegram account is paired with SHAFT's bots (one account for every bot). The wizard's
Telegram row and the Mac app’s Telegram sheet in Access do all three in that order.

`POST /setup/telegram` `{"name": <instance>, "token": <bot token>}`: `telegram token <name>` with the token on stdin
(the verb asks Telegram who the bot is before it saves it). An unknown instance: `404 not_found`. A refused token: `409
refused` with the verb's line ("not saved: Telegram refused the token (…)"). Success: `{"said": <the verb's last
line>}`.

`POST /setup/telegram/service` (empty body): `telegram on` with `actions.SLOW_S`, which installs the Telegram service
or restarts it. Refused (no bot yet, launchd failing): `409 refused` with the verb's line. Success: `{"said"}`.
The token and service routes require loopback. Status and pairing also answer paired tailnet devices.

`GET /setup/telegram/status/<n>`, read in process (`setup.telegram_status`), never a token or a code:

| Field | Type | |
|---|---|---|
| `instance` | str | |
| `token` | bool | `<n>` has a bot token |
| `bot` | str or null | its bot's username, when it has a token and Telegram told it |
| `paired` | bool | an account is paired with SHAFT's bots |
| `account` | str or null | that account's username (or id) |
| `service` | bool | the Telegram service runs: it has recorded itself, which it does after asking Telegram about every bot (so `telegram on` answering is not yet this) |
| `problem` | str or null | with a bot and no running service: why, in launchd's words (not installed, not loaded, its state and last exit code) |
| `pairing` | bool | a pairing code is out and not expired |

`POST /setup/telegram/pair/<n>` (empty body): with no account paired, `telegram pair --json` issues a one-time code
(`telegram.PAIR_MINUTES`, 10 minutes) and the answer is the status plus `code` and `minutes`; the operator sends
`/pair <code>` to `<n>`'s bot from their account, and the running service pairs it. The app first waits (up to
60 s, asking every 2 s) for `service`, then asks every 2 s until `paired`, and records Telegram done only when both
hold. With an account paired already (also one that paired between the route's look and the verb), no code is
issued: `code` and `minutes` are null; the app has no Telegram unpair (the terminal's `shaft telegram unpair`). No bot for `<n>`
yet: `409 refused`. An unknown instance: `404 not_found`.

### 18.6 Access

`GET /access/<n>` answers what the operator has granted `<n>`, all fields present (`supervisor/setup.access`, from
`web_config.access`):

| Field | Type | |
|---|---|---|
| `instance` | str | |
| `folders` | [{`label`, `path`, `write`: bool, `read_only_because`?: str}] | the folders it may read (`shaft share`), in the order granted; it sees each as `shared/<label>/`; `write`: the operator lets it also change, add and delete files there; `read_only_because`: present when `write` is true and the folder is read-only all the same, in words for the operator, naming the item that causes it |
| `folders_writable` | bool | true: a folder grant takes `writable`. Absent on older servers, where every folder is read-only |
| `folder` | str or null | the first of `folders` (for apps before v0.108.0) |
| `browser` | `{installed: str or null, run: bool}` | the shared Chromium's Playwright version (null: not installed), and whether its `run` tool is on — it browses from inside `run` |
| `web_search` | bool | `SCRAPEBADGER_API_KEY` is set |
| `telegram` | bool | it has a Telegram bot |
| `mail` | [{`account`, `label`, `all`: bool, `draft`: bool}] | Gmail labels; `all`: the whole mailbox (its `label` is `*`); `draft`: it may leave drafts there |
| `mail_watch` | [{`account`, `label`}] | labels chosen for the mail watch (`WATCH_MAIL`): an account listed is watched under these alone, one not listed under every label it reads |
| `calendar` | [{`account`, `calendar`, `name`, `write`: bool}] | calendars by id, with their title when granted |
| `drive` | [{`account`, `reach`}] | `reach` `own` or `all` |
| `docs` | [{`account`, `file`, `name`}] | Google Docs the instance may read and propose changes to. `file` is the Google document ID. |
| `archive` | {`all`, `sections`: [{`id`, `title`, `level`, `keeps`}]} or null | Document archive grants (§10.15). `keeps` lists the kept folders whose new documents enter that section by themselves (`""` is all of `notes/docs/`), so whoever gets access sees them at once: say so before giving it. `all` and each `level` give the grant made for that scope, or null if none. The whole field is null while access cannot be read and absent on older servers. |
| `chat` | [{`account`, `send`: bool, `signed`: bool}] | Google Chat accounts; `send`: it may write drafts the operator sends as himself (`gchat_draft`); `signed`: posts open with the instance's signature |
| `messengers` | [{`app`, `name`, `state`, `problem`: str or null, `all`: bool, `chats`: [{`id`, `name`}]}] | Signal and WhatsApp on the server's Mac. `app`: `signal` or `whatsapp`; `state`: `ready`, `absent` (not set up there), `needs-app`, `needs-disk-access`, `needs-keychain`, `timeout` or `failed`; `problem`: what to do, in words, null when ready; `all`: every conversation is granted; `chats`: the conversations granted one by one, as named then |
| `meetings` | [{`account`}] (optional) | Accounts whose published meeting transcripts the instance may read. Omitted when there are no filed-account grants. |
| `meetings_unfiled` | boolean | Whether the instance may read published unfiled meetings. |
| `claude_notes` | bool | its inbox takes notes from the operator's Claude sessions (`shaft claude-notes`, integrations.md "Notes from your Claude sessions") |
| `reminders` | bool | the instance may make and manage its reminders |
| `event_threads` | bool | its relevant calendar events open as threads it prepares (needs a calendar grant) |
| `event_threads_quiet` | bool | new event threads stay hidden until the instance sends a message there, the operator writes there, or the operator pins them. Applies while `event_threads` is on |
| `ask_first` | {`on`: bool, `overreach`: bool} | the instance asks before actions that are hard to undo. `overreach` is true if a class is currently demoted, even with the switch off. |
| `allowances` | {`active`: [{`id`, `app`: "shortcut"\|"ssh", `label`, `detail`, `created`, `expires`, `uses`, `used`}], `log`: [{`ts`, `id`, `label`, `allowed`: bool, `why`}]} | the requests the operator let it repeat without a card, newest first, and its newest attempts. `allowed` false: an ended allowance no longer covered it, and `why` says so (else an empty string). |
| `location` | bool | the instance sees the operator's location as the iPhone and Mac apps share it (§22) |
| `printing` | bool | the instance may print on at least one of the server Mac's CUPS printers (`printer_list`, `print_file`, `shaft printing`) |
| `printers` | [{`name`, `default`: bool, `state`: str, `description`: str or null, `granted`: bool, `present`: bool}] | this Mac's CUPS printers in `lpstat` order with `granted`, followed by any granted printer no longer on the Mac (`present`: false, `default`: false, `state`: `"gone"`); when listing failed (`printers_problem` non-null), only the granted printers appear (`present`: true, `state`: `"unknown"`) |
| `printers_problem` | str or null | why this Mac's printers could not be listed (no CUPS on this computer, or `lpstat` failed) |
| `apple_reminders` | {`state`, `problem`: str or null, `all`: bool, `lists`: [{`id`, `name`, `account`, `writable`, `granted`, `present`}]} | Apple Reminders on the server's Mac. State is `ready`, `needs-app`, `needs-reminders`, `reminders-denied`, `timeout` or `failed`. Granted lists that have disappeared have `present: false`. When permission is missing or denied, `problem` explains how to allow SHAFT access on the server’s Mac. |
| `remarkable` | {`on`: bool, `paired`: bool, `connect_url`: str} | the instance may send documents to the operator's reMarkable, read his annotations, and move, rename and delete what is there (`remarkable_send`, `remarkable_list`, `remarkable_read`, `remarkable_move`, `remarkable_trash`, `shaft remarkable`); `paired`: the tablet is paired on the server; `connect_url`: where the operator makes a one-time pairing code |
| `browser_tabs` | {`on`: bool, `alone`: bool, `act`: bool, `never`: [host], `linked`: [browser]} | open tabs in the operator's own browser (§26). `act` defaults to false and becomes false when `on` is turned off. Each `linked` row has the fields returned by `GET /browser`. |
| `screen` | {`on`: bool, `alone`: bool, `never`: [bundle id], `linked`: [mac]} | the instance may look at the operator's Mac screen when he asks (§27). Each `linked` row has the fields returned by `GET /screen`. Grants: `screen`, `screen_alone`, `screen_never` (`what`: a bundle id) |
| `shortcuts` | [{`id`, `name`, `present`: bool or null}] | the operator's Shortcuts it may run (`shaft shortcuts`), by identifier, with their names now; `present` false: no longer on the Mac, null: the Mac's shortcuts could not be listed |
| `shortcuts_available` | [{`id`, `name`}] | every shortcut on the server Mac, in the Shortcuts app's order (empty when they could not be listed) |
| `shortcuts_problem` | str or null | why they could not be listed (no Shortcuts on this computer, or `shortcuts list` failed) |
| `ssh` | [host] | granted SSH host objects (§18.6.4). |
| `tailnet` | {`hosts`: [{`host`, `port`, `keys`: [str]}], `not_live`: [str], `problem`: str or null, `editable`: bool} | the tailnet host:port pairs it may call through `http_request` with one of its keys (`SHAFT_TAILNET_GRANTS`, `shaft tailnet`); `keys`: the names (never the values) of its keys that may be sent to that host, empty when none does (its requests there are then refused); `not_live`: the running services (`api`, `web`) still holding other grants until they restart (cycles read them when they start); `problem`: the setting's value is unusable (it reads as no grant); `editable` false: the environment sets it, which wins over the settings file |
| `google_accounts` | [{`alias`, `address`, `scopes`: [str]}] | the operator's Google logins, with the scopes they granted (`gmail.readonly`, `calendar.readonly`, …) |

`POST /access/<n>` takes `{"grant", "action": "grant"|"revoke", …}` and runs the verb, then answers the fresh access
object:

| `grant` | Fields | Verb |
|---|---|---|
| `folder` | `what` (grant: a path; revoke: a path or a label, optional), `writable` (grant only) | `share <n> <what>` adds one, read-only, or keeps the access of one already shared; `writable: true`: `share <n> --write <what>` (`409 refused` for a folder that can only be read, see [safety](safety.md#shared-folders)); `writable: false`: `--read-only`; revoke: `share <n> off <what>` removes that one, without `what` every one |
| `browser` | | `browser install` (only when none is installed, held up to 15 minutes), then `tools <n> on run` when `run` is off. Revoke is `409 refused`: the browser is shared, and switching `run` off would also stop the instance running its own code |
| `mail` | `alias`, `what` (label) or `all` (`true`: the whole mailbox), `writable` | `mail <n> grant|revoke <alias> <what>` (`all`: the label `*`); `writable`: `grant-draft`/`revoke-draft` (revoking the draft keeps the read) |
| `mail_watch` | `alias`, `what` (a label it reads; revoke: optional) | `mail <n> watch <alias> <what>` for grant, `mail <n> unwatch <alias> [<what>]` for revoke (without `what`: every label it reads is watched again); `what: "*"` or a grant without `what`: `400 bad_request`; a label it cannot read: `409 refused` |
| `calendar` | `alias`, `what` (`primary`, a title or an id), `writable` | `calendar <n> grant|revoke <alias> <what>`; a writable grant first resolves `what` to the calendar's id once (`calendar.grant_id`; unresolvable: `409 refused`, nothing granted), then runs `grant` and `grant-write` with that id, so a concurrent grant on the same account never receives this request's write; `writable` revoke: `revoke-write` |
| `drive` | `alias`, `all` | `gdrive <n> grant <alias> [--all]` / `revoke <alias>` |
| `docs` | `alias`, `what` (Google Docs link or ID) | `gdocs <n> grant|revoke <alias> <what>` |
| `archive` | Either `what` (a section id) or `all: true`. For grant only, `level` (`read`, `propose` or `write`) | `archive access <n> <section id or all> <level>`. Revoke uses `off` for that scope. |
| `chat` | `alias`, `writable`, `signed` | `gchat <n> grant|revoke <alias>`; `writable: true`: `grant-send|revoke-send` (drafts the operator sends; revoking them keeps reading); `signed: true`: `sign|unsign` (requires drafts to enable; cannot be combined with `writable`, 400) |
| `messenger` | `app`, and either `what` (a conversation's id, §18.7) or `all` (`true`) | `messenger <n> grant|revoke <app> <what>|--all`; an archive that cannot be read: `409 refused` with what to do |
| `meetings` | Either `alias` or `"unfiled": true` | `meetings grant` or `meetings revoke` uses the alias or `--unfiled`. |
| `claude` | | `claude-notes <n> on`; revoke: `claude-notes <n> off` |
| `shortcut` | `what` (a shortcut's identifier or name) | `shortcuts <n> grant|revoke <what>`; a name not on the Mac: `409 refused` |
| `reminders` | None | `reminders <n> on` for grant and `reminders <n> off` for revoke |
| `event_threads` | None | `event-threads <n> on` for grant and `event-threads <n> off` for revoke |
| `event_threads_quiet` | None | `event-threads <n> quiet on` for grant and `event-threads <n> quiet off` for revoke |
| `ask_first` | None | `ask-first <n> on` for grant and `ask-first <n> off` for revoke |
| `allowance` | `what` (an id from `allowances.active`) | Revoke only: `allowances <n> stop <what>`. One is made only by the card's third choice, so grant is `400 bad_request` |
| `location` | None | `location <n> on` for grant and `location <n> off` for revoke |
| `printing` | None | `printing <n> on` (allows this Mac's current default printer; `409 refused` if none) for grant and `printing <n> off` (revokes every printer) for revoke |
| `apple_reminders` | Either `what` (a list id) or `all` (`true`) | `apple-reminders <n> allow\|deny <id>` or `apple-reminders <n> on\|off`. Revoking one list while all are granted is refused. |
| `remarkable` | None | `remarkable <n> on` for grant and `remarkable <n> off` for revoke |
| `printer` | `what` (a printer name, up to 127 characters) | `printing <n> allow <what>` for grant (must be on this Mac now, else `409 refused`) and `printing <n> deny <what>` for revoke (works even when the printer is gone) |
| `browser_tabs` | None | `tabs <n> on\|off` |
| `browser_tabs_alone` | None | `tabs <n> alone on\|off` |
| `browser_act` | None | `tabs <n> act on\|off` |
| `browser_never` | `what` (a host name) | `tabs <n> never <what>` for grant and `tabs <n> allow <what>` for revoke |
| `tailnet` | `what` (`host:port`; revoke: optional) | `tailnet <n> grant|revoke <what>`, edited in the settings file with compare-and-set on what the verb read; revoke without `what`: `tailnet <n> off`. A `what` that is not `host:port`: `400 bad_request` |

When offering archive access, say that taking it back leaves what the instance has already read. Confirm a whole-archive
grant separately and say that it includes sections made later.

For a Google Docs grant change, send `{"grant":"docs","action":"grant","alias":"example","what":"<link-or-id>"}`.
Use `action: "revoke"` to remove it. Granting by link or ID requires Google to have already authorized SHAFT to
edit that document.

A folder grant adds `granted` to the fresh access object. It is the server-resolved `{label, path, write}`, or `null`
if the path is no longer in the grants. Use the label as `shared/<label>/`.

For mail, send `what` for one label or `all: true` for the whole mailbox. The whole-mailbox row returns
`label: "*"` and `all: true`. Sending `what: "*"` or combining `what` with `all: true` returns `400 bad_request`.
`mail_watch` lists `{account, label}` the operator chose for the mail watch: an account with rows there is watched under
those labels alone (each while the instance can read it), one without under every label it reads.

`alias` is a Google account alias (`[a-z][a-z0-9-]{0,30}`); `all` and `writable` are booleans. A field another grant
takes, or a missing one: `400 bad_request`. Web search and Telegram have no grant here: their key and token go
through `/setup/secret` and `/setup/telegram`.

#### 18.6.1 Keys

The instance's Settings → Keys works on the tailnet and on loopback with any paired bearer.
`GET /keys/<n>` runs `secret <n> list --json`. The response is `{"keys": [key]}`, sorted by name:

| Field | Type | Meaning |
|---|---|---|
| `name` | str | the key's name, used in `http_request(auth=…)` |
| `kind` | `"key"`, `"google"`, `"login"` or `"account"` | ordinary key, instance-owned Google login, password login recipe or saved browser account |
| `hosts` | [str] | the hosts the key may be sent to |
| `header` | str | the HTTP header |
| `scheme` | str | the header's scheme (empty for the raw value) |
| `address` | str or null | the Google account address, a login or account's stored user name, or null |
| `login` | object, only for a login | what it asks for (below) |
| `account` | object, only for an account | `state` is `new`, `used` or `registered`. An unreadable state is `unknown`. |
| `created` | str or null | when stored, or null if unknown |

`POST /keys/<n>` takes `{"name", "value", "hosts", "header"?, "scheme"?, "replace"?}` and runs
`secret <n> set <key> --json --protect-google` with the value on stdin. The name matches
`[a-z][a-z0-9_-]{0,40}`. The value is a non-empty line of printable ASCII, trimmed before storage. `hosts` is a
non-empty array of hostnames or URLs (a URL is reduced to its hostname). `header` is an HTTP header token, default
`Authorization`. `scheme` is printable ASCII, default `Bearer`, and may be empty. `replace` is a boolean, default
false (`--refuse-existing`). Invalid input is `400 bad_request`. An existing name without `replace: true` is
`409 exists`. A Google login cannot be replaced here (`409 refused`). A saved account cannot be replaced here
(`409 exists`).

A **login** is asked for by the instance (`secret_login`) and filled in by the operator. Its `login` object describes
what waits for them, or what is in use when nothing does:

| Field | Type | Meaning |
|---|---|---|
| `state` | str | `waiting` (never filled in), `changed` (in use as it was; a new version waits), `code` (filled in; the operator must enter a one-time code), `failed` (the last sign-in did not work) or `ready` |
| `needs` | [str] | `username`, `password` or both. Empty for a login using a saved account. |
| `account` | str, only when it uses a saved account | the name of the account supplying the user name and password |
| `uses` | [str] | where each value goes, one sentence each, to show before the fields |
| `url` | str or null | the sign-in address, or null when the values go with every request |
| `hosts` | [str] | the hosts it may be sent to (the row's own `hosts` are the approved ones, empty while waiting) |
| `digest` | str | names exactly what was shown |
| `problem` | str or null | why the last sign-in did not work |
| `code` | object, only when signing in takes a one-time code | `sends` (bool): the service sends it when asked, else it comes from an authenticator app; `sent` (bool): one was asked for and not used yet |
| `cloud` | object, only for [cloud devices](safety.md#cloud-devices) | the devices and what may be done with them (below) |

`POST /keys/<n>/login` takes `{"name", "digest", "username"?, "password"?}` and runs `secret <n> login <key> --json` with
the values on stdin. Saving approves what `digest` names: if the instance has changed it since, the answer is
`409 changed`; show the list again. An empty value keeps the stored one; a value that is needed and missing is
`400 bad_request`. The server then signs in at once: a refusal still answers 200, with `state: "failed"` and the
service's words in `problem`; `warning` says the service could not be reached. An unknown login is `404 not_found`.
`POST /keys/<n>` never replaces a login (`409 refused`). To approve a login with `account`, send the digest and
leave both values blank, with `"account": true`, which says the account's name was shown; without it the answer is
`409 refused`, so an older app cannot approve what it does not show. The server copies the saved credentials.

When the login has `code`, saving does not sign in: the service is asked to send the code (if `sends`), and the state is
`code`. `POST /keys/<n>/code` with `{"name", "code"}` then signs in (`secret <n> code <key> --json`, the code on stdin).
A refused code still answers 200, with `state: "code"` and the service's words in `problem`. `{"name"}` alone asks for a
new code; within a minute of the last one, or when the service cannot be reached, `warning` says so and nothing changes.
A login that takes no code is `404 not_found`. When the session ends the state is `code` again: no code is ever asked for
without the operator's save or this request.

A login for cloud devices also has `cloud`: `{"servers": ["host:port"], "wire": [str], "actions":
[{"name", "kind": "read"|"command", "about", "sends", "unsure"}], "devices": [{"id", "name", "allowed"}], "commands":
bool}`. `sends` is the message as it goes out, with what changes each time in ‹›; `wire` is everything else the recipe
sends or uses, a line each: the requests after the sign-in with their headers, how values are made, the topics and the
bytes around the message. `unsure` marks a read with a word that does not start by asking (get, read, status…). `devices` is empty until the first sign-in. Show `servers`, `actions` and `wire` before the password is
saved: the digest covers them. `POST /keys/<n>/login` then also takes `"cloud": true`, which says they were shown;
without it a login for cloud devices is `409 refused`, so an older app cannot approve what it does not show.

`POST /keys/<n>/devices` with `{"name"}` alone asks the service for the devices again (`secret <n> devices <key> --json`;
`warning` says it could not). With `digest`, `devices` (the ids allowed, all of them) and `commands` it keeps the
operator's choice; a recipe changed since is `409 changed`, and an id not on the account is `400 bad_request`.

`POST /keys/<n>/delete` takes `{"name": str}` and runs `secret <n> delete <key> --json`. A missing key is
`404 not_found`. This returns the fresh keys object.

`POST /keys/<n>/account` takes `{"name", "username"?, "password"?}`. It runs `secret <n> account <key> --json` with
the values on stdin. A replacement password must be one printable line of 8 to 1024 characters.
Empty or omitted fields keep the stored values and a save sets the state to `registered`.
The response is the fresh keys object. A name without a usable account returns `404 not_found`.

`POST /keys/<n>/reveal` takes `{"name": str}` and reads the saved account in the server process. The response is
`{"name", "username", "password"}` with `Cache-Control: no-store`. Other key kinds and missing accounts return
`404 not_found`. The supervisor logs the reveal by name. Passwords are absent from key lists, change responses,
arguments, logs and errors.

#### 18.6.2 Standing orders

In the SHAFT app, the chat's ⋯ menu → Settings for <instance> → Standing orders. These paired-device routes run the
`shaft orders <n> ... --json` verb with the device's actor. All three return
`{"orders": [Order], "dropped": [Order], "max_text": 1000, "max_orders": 40}`.
Orders in force are oldest first, and the 20 most recently dropped are newest first.

Each Order has `id`, `text`, `by` (operator or instance), `added_at` (stamped time), `refusals` (count),
`dropped_at` (stamped time or null), `dropped_by` (operator, instance or null), `asked` (the operator's
words, or empty), and `replaced_by` (order id or null). A dropped row with null `dropped_by` predates
drop attribution and is treated as operator-dropped.

`POST /orders/<n>` accepts only `{"text": str}`. Empty, oversized or invalid text is 400 bad_request.
At the cap it returns 409 refused. A text already in force is a no-op. Restore uses this route with the
dropped text and receives a new id. `POST /orders/<n>/drop` takes only `{"id": str}`. An invalid id is
400 bad_request, an unknown id 404 not_found, and an already dropped order 409 refused.
On an older server, GET returns 404. The app says "This needs a newer SHAFT server."

#### 18.6.3 Urgent alerts

The paired-device routes run `shaft alerts <n> list|cancel <id> --json`. Both return
`{"alerts": [Alert], "ended": [Alert], "devices": [Device]}`. Alerts in force are oldest first. Up to 20 ended alerts
are shown, newest first.

Each Alert has `id`, `event`, `words` (array of matching phrases), `asked` (the operator's words),
`created_at`, `expires_at`, `ended_at` (stamped time or null), `ended_by` (`"operator"`, `"instance"`,
`"expired"` or null), `sent_count`, and `last_sent_at` (stamped time or null). Expired alerts end at their expiry.
Each Device is a paired iOS device with `device` (id), `name`, `platform` (`"ios"`) and `time_sensitive`
(`"enabled"`, `"disabled"`, `"unsupported"` or `"unknown"`, as in §11.1).
Only the operator's request in the chat being answered can authorize an alert. The app can cancel one.

`POST /urgent-alerts/<n>/cancel` takes only `{"id": "u1"}`. An invalid id is `400 bad_request`, an unknown
instance or alert is `404 not_found`, and an already ended alert is `409 refused`. On an older server, GET returns
404. The app says to update the server.

#### 18.6.4 SSH hosts

The hosts an instance may reach over SSH (`supervisor/ssh.py`). The supervisor connects, never the instance. Every host
has its own key pair for this instance; no answer ever carries the private half.

```json
{"hosts": [{"id": "h-0a1b2c3d", "label": "Example box", "host": "box.example.com", "port": 22, "user": "example",
  "mode": "ask", "state": "ok", "key_type": "ssh-ed25519", "fingerprint": "SHA256:…",
  "public_key": "restrict ssh-ed25519 AAAA… shaft-example-h-0a1b2c3d",
  "tested": "2026-12-25T10:00:00+01:00", "problem": null}]}
```

- `mode` is `ask` or `free`. A new host starts in `ask` mode. In `ask` mode, each command or copy waits for Run
  on a card. In `free` mode, commands and copies run at once, including in autonomous cycles and when the
  irreversible class is staged. If the class is refused after an over-reach, requests in `free` mode are refused.
- `state`: `ok` or `host_key_changed`. In the second nothing connects until the operator trusts the new key.
- `fingerprint`: of the host key the operator confirmed. `public_key` is the whole line for the user's
  `~/.ssh/authorized_keys` on the host.
- `tested`: when a test last succeeded, or null. `problem`: why the last test failed, or null.

Requests:

- `POST /ssh/<n>/scan {host, port}` changes nothing and answers `{"host", "port", "host_key", "key_type", "fingerprint"}`:
  the key the host shows now. The app shows the fingerprint and sends `host_key` back only when the operator confirms.
- `POST /ssh/<n> {label, host, port, user, host_key}` makes the key pair and adds the host. `added` is the new id.
- `POST /ssh/<n>/<id>/test {}` connects once and runs `true`. A failed test is still a 200: `problem` says why.
- `POST /ssh/<n>/<id>/mode {"mode": "ask"|"free"}`.
- `POST /ssh/<n>/<id>/trust {host_key}` replaces the confirmed host key after a new scan.
- `POST /ssh/<n>/<id>/remove {}` deletes the grant and the private key at once. The line on the host stays until the
  operator deletes it there; it opens nothing any more.
- `GET /ssh/<n>/<id>/log` answers the newest 100 runs, newest first:
  `{"id", "at", "what", "how": "approved"|"allowed"|"free", "state": "running"|"done"|"failed"|"unknown", "exit": int|null,
  "seconds": float|null}`. `what` is the command, or the file copied and where.

Errors: `400 bad_request`, `404 not_found` for a host id that is gone, `409 refused` with the reason (a value it
cannot use, the host does not answer, it is this Mac, the label is taken).

A command's card is an ordinary question with the choices Run, Don't run and Allow for 7 days. The third runs nothing itself:
it lets the instance repeat exactly that request without a card, within the days and runs the card names.

#### 18.6.5 Commands on another Mac

The paired SHAFT app on another Mac runs commands as the operator. The app keeps the grant and signing secret in
Keychain. The supervisor uses its copy to offer the tools and check requests. A Mac id is `m-` plus eight lowercase
hex digits. A `grants` object maps instance names to `"ask"` or `"free"`. In `ask` mode the operator's **Run** on
the card authorizes that request once. In `free` mode the instance can run it without a card.
The broker takes up to five confirmation cards per run across Mac commands, Shortcuts and Apple Reminders.
It refuses a card whose text would exceed 8,000 characters or whose command or input cannot be shown in full.

All routes require a paired bearer. Any paired device can list Macs, read the log, or turn a Mac off. The other
routes use the calling device's pairing and require a device paired as `macos` off loopback.

- `GET /mac-commands` returns `{"macs": [{id, name, live, this, grants, since}]}`. `live` means the Mac has been
  heard from in the last 40 seconds. `this` is true for the calling device's own entry. `since` is a timestamp.
- `POST /mac-commands/on {name, machine, secret, grants, id, held}` turns on commands and returns `{id, name, grants}`.
  The name is 1 to 60 printable characters after whitespace normalization. Use the returned name because the
  supervisor may add a suffix for uniqueness. `machine` is the lowercase hex SHA-256 of the UTF-8 string
  `"shaft-mac:" + IOPlatformUUID`. `secret` is 32 fresh random bytes encoded as 64 lowercase hex digits. Name at
  least one existing instance in `grants`. Calling `/on` again from the same pairing keeps the id, and approvals given
  before no longer count. The secret may stay the same until the
  Mac is turned off. Adding an instance or changing `ask` to `free` goes through `/on`.
  `id` is the Mac id this changes, or `""` for a first choice, and `held` is the grants
  the app had until now (`{}` for a first choice). With an `id`, an instance in `held` that the supervisor no longer
  has stays gone, one left as it was keeps at most what the supervisor has for it, and `409 off` means that commands
  were turned off meanwhile.
- `POST /mac-commands/grants {grants}` returns `{id, name, grants}`. It removes omitted instances and can change
  `free` to `ask`. It ignores additions and keeps `ask` when asked for `free`. It keeps the secret while any grant
  remains. An empty result turns commands off for that Mac.
- `GET /mac-commands/work?wait=<seconds>&nonce=<hex>` returns `{id, grants, request}`. `wait` is a whole number
  from 0 to 25 and defaults to 0. The Mac generates a fresh 32-byte random nonce for every poll and sends it as 64
  lowercase hex digits. `request` is null or `{payload, mac}`, as described below.
- `POST /mac-commands/answer {id, ok, result}` with `ok: true` reports a run. Use the request id and a result object
  with `{exit, out, err, seconds, stopped}`. `out` and `err` are base64 for stdout and stderr. `seconds` is a number.
  Use the integer exit code and `stopped: ""` on normal exit, or `exit: null` and `stopped: "timeout"`, `"output"`
  or `"operator"` when stopped.
  For a refusal use `{id, ok: false, error}` with `off`, `not-allowed`, `invalid`, `busy` or `failed`, which all mean that nothing
  ran, or with `unknown` once the command has started and how it ended cannot be told. The server
  treats those codes as commands that did not start. It reports an unknown outcome if it loses the answer, gets
  an unrecognized refusal code, or cannot use the run result. A recorded answer returns `{"ok": true}`. A command
  that was running when the grant ended can still be answered.
- `POST /mac-commands/<id>/off {}` removes all grants for the Mac at once. A poll that is waiting then ends with
  `409 off`, and so does every later one. Returns `{"ok": true}` even if that id is already gone.
- `GET /mac-commands/<id>/log` returns up to 100 attempts, newest first, as `{"runs": [{run, ts, instance, what,
  how, state, exit, seconds}]}`. `run` is the log entry id, `ts` is a timestamp, and `what` is the command.
  `how` is `approved` or `free`. `state` is `running`, `done`, `failed` or `unknown`. `exit` and `seconds` can
  be null. The log can still be read by id after turning commands off.

`payload` is a JSON string containing this object:

```text
{v: 1, nonce, mac, id, op: "run", instance, how: "approved"|"free", command, input, timeout}
```

In the payload, `mac` is the target Mac id and `id` is the 32-hex-digit request id. Outside the payload, `mac` is
the lowercase hex HMAC-SHA256. The key is the decoded 32-byte secret. The message is the exact UTF-8 bytes of the
`payload` string as received, before parsing or re-encoding its JSON.

The Mac must exclude the Mac running the supervisor and require Touch ID or the login password before turning on
or widening a grant. For each request, verify the signature, version, target Mac id, and nonce of the current
poll. Use a poll's response only once. Apply the server's grant copy only to narrow the local grants. Check the
instance and mode against the Mac's own grant before running. A local `ask` grant requires `how: "approved"`.
Check the request fields and enforce the command, time, output and concurrency limits locally. On a
`409 off` reply, turn commands off locally and stop running commands.

A command must contain non-whitespace text, be at most 4,000 characters, and contain no NUL. `input` is text up
to 100,000 characters. `timeout` is an integer from 1 to 90 seconds. The Mac allows up to four commands at once
and limits stdout and stderr to 2,000,000 bytes combined. The answer body limit is 6,000,000 bytes including
base64 and JSON. A request the Mac does not take within 10 seconds is withdrawn, so it did not run, and an
approval for it still stands. Once taken, the supervisor waits for the command timeout plus at least 15 seconds,
however quiet the Mac is. Keep polling while commands run so the server still sees the Mac as connected.

Errors use the usual app envelope. `400 bad_request` covers invalid fields or values. `401 unpaired` means the bearer is missing or invalid. `403 forbidden` means a Mac-only route
is called by a device paired as another platform. `409 this_mac` means a Mac-only route was called over loopback
or `/on` named the server's own hardware. `409 off` means the calling Mac no longer has a grant.
`409 conflict` on an answer means the request is no longer waiting for that device's answer.
`404 not_found` covers paths that do not match a route, including malformed Mac ids in paths.
`405 method` means the method is wrong for the route.
`413 too_large` means the request body exceeds its limit.

### 18.7 `GET /google/<alias>/labels` and `/calendars`

What a mail or calendar grant may name, read live from Google with the operator's account (`mail.labels`,
`calendar.calendars`). `labels`: the label names, sorted. `calendars`: `{id, title, primary, access}`, primary first.
An account that is not logged in, or whose login lacks `gmail.readonly` / `calendar.readonly`, is `409 refused` with
the command that fixes it; Google's own error (`Google answered HTTP …`) is `409 refused` too.

`POST /app/v1/apple-reminders/allow` opens the macOS Reminders permission prompt on the server's Mac and returns
`{said}` at once. Check the instance's access again to see the new state.

`GET /messengers/<app>/chats` (`app`: `signal` or `whatsapp`) lists what a messenger grant may name: `{app, chats: [{id,
name, kind: "dm"|"group", last: "YYYY-MM-DD HH:MM" or null}]}`, most recent first. `409 refused` says what the app still
needs. `POST /messengers/signal/allow` opens macOS's Keychain prompt on the server's Mac and answers at once with `said`;
the person there chooses Always Allow, and `messengers` in the access object then reads `ready`.

#### 18.7.1 Google Docs picker

`POST /app/v1/google/<alias>/documents` takes `{"name": str}`, where `name` is the instance that receives
the grants. It returns `{"url": str}` for Google's picker, and the same URL again while that pick waits. A pick
already waiting on that account for another instance returns `409`.

`GET /app/v1/google/<alias>/documents` reports the last pick as `{state, granted, refused, error}`.
`state` is `none`, `waiting`, `done` or `failed`. On completion, `granted` lists the
`{account, file, name}` grants and `refused` lists reasons for rejected documents. A pick is `done` when at least one
document was granted. `error` describes a failed
pick. Both routes require a paired bearer over loopback. Other connections receive `403 local_only`.

#### 18.7.2 Google clients and account sign-in

These routes require loopback. A paired tailnet device gets `403 local_only`.

- `GET /google/clients` returns `{"clients": [str]}`. The names are sorted and cover Desktop clients with both
  credentials saved. Web application clients are excluded. The response has no IDs or secrets.
- `POST /google/clients` takes `{"client": str, "json": str}`, with the Desktop app client JSON from Google Cloud.
  The client name starts with a lowercase ASCII letter, uses up to 31 lowercase ASCII letters, digits or hyphens, and
  cannot end in `-web`. If either credential is already present, the route returns `409 refused`. Invalid names or
  JSON return `400 bad_request`. JSON over 64 KB returns `413 too_large`. Success returns `{"said"}`.
- `POST /google/<alias>/login` with `{"address": str, "client": str}` adds an account. The alias starts with a
  lowercase ASCII letter and uses up to 31 lowercase ASCII letters, digits or hyphens. The alias `clients` is reserved. A bad alias, address or client name
  returns `400 bad_request`. An alias or address already in use, or a client without both saved credentials,
  returns `409 refused`. SHAFT checks for an existing account again before saving and adds no instance grants.
  An empty body logs an existing account in again using its saved address and client. Success starts Google's consent
  and returns `{"url"}`. Repeating the same request while it waits returns the same URL.
- `GET /google/<alias>/login` reports `{"state", "granted", "missing", "error"}`. The state is `none`, `waiting`,
  `done` or `failed`. Only the latest attempt for each alias is kept, until the service restarts.
- `DELETE /google/<alias>/login` cancels a waiting sign-in for a new account. It returns `{"state": "cancelled"}`,
  stops the listener, and frees the alias for another sign-in. If the account was already saved, it returns
  `{"state": "done", "granted", "missing"}` and keeps the account. With no pending or saved sign-in to report,
  it returns `{"state": "none"}`. An attempt to log an existing account in again returns `409 refused` on DELETE.

The first setup wizard still runs the local `shaft google client` and `shaft google login` commands.

### 18.8 `POST /setup/hello/<n>`

The wizard's last step: the setup's hidden opening to `<n>`'s Main conversation (`web_chat.opening`), as the device's
login. Its text (`setup.opening_text`) says who the operator is (`OPERATOR_NAME`), the instance's `drive.md`, what it
has been granted (§18.6, without any key's value), and asks it to introduce itself briefly and ask two or three
questions to start. The operator never sees it in the feed; the instance's reply is the first thing in Main, and the
operator's first answered reply resumes the instance or leaves it paused, as `autonomy` said (§18.1). Success:
`{"said": "<n> is writing its welcome", "chat": {"id": <Main's id>, "title": <n>}}`. Asked again once the opening
was sent (the app's Try again after it lost the answer), nothing is asked twice: `{"said": "<n> was asked for its welcome
already", "chat"}`, as long as the operator has not written in Main. Once they have: `409 already_answered` ("The
welcome is already in your chat with <n>.", with `chat`), which the wizard treats as done (it opens the chat). Main
holding a conversation that did not start with the opening: `409 refused` ("… has a conversation already").

### 18.9 `POST /setup/autonomy/<n>`

`{"then": "resume"|"stay"}`: `first-reply <n> <then> --json`, the wizard's "How it works alone" choice. The wizard
creates the instance when it leaves "Your instance" (with `autonomy` `"own"`, so the Access step has an instance to
grant to), and this route changes what the operator's first answered reply does: `resume` (the scheduler takes it from
there) or `stay` (it stays paused, talking only when talked to). The verb rewrites `.supervisor/first-reply-<n>` in
place (temporary file, then a rename over it), keeping when it was made, under a lock across processes
(`core.first_reply_lock`) that the web service's first reply also holds while it reads the marker, acts on it and
removes it: the reply applies the choice written last, and a rewrite never lands after the marker was consumed. When
there is none (the first reply has happened already, or `<n>` was not created waiting for one) it is `409 refused` in
the verb's words and nothing is written. An unknown instance: `404 not_found`. Success: `{"instance": <n>, "then": <then>}`.

## 19. Version and compatibility

### `GET /app/v1/version`

`{"server": str, "api": int}`, plus `"project": str` on loopback only (§1.2: the Mac app on the same Mac; a tailnet
client never gets a path on the Mac), and `"local_port": int` and `"local_id": str` to every caller while
`SHAFT_WEB_LOCAL` is on: the port of the loopback path and a random id the web process draws at start, which
`GET /app/v1/local` (loopback only, no bearer, 404 over the tailnet) answers too. A Mac app paired over the tailnet
compares the two before it sends its bearer to that port, and so reaches the loopback-only routes on its own Mac
(§18.3.2). `server` is the release the web process serving `/app/v1` runs, as git describes
it (`v0.60.0`, or `v0.60.0-3-gabc1234` past a tag): its own service record when launchd runs it, else the checkout's.
`project` is the canonical path of the checkout it runs from.
`api` is `app_api.API_VERSION`, bumped on every breaking change to `/app/v1` (a field removed or retyped, a route
removed or moved, a meaning changed); an added field or route is not a break. It needs the paired bearer, like every
route but `/pair`.

The app declares the lowest `api` it works with (SHAFTKit `ServerCompatibility.minimumServerAPI`, 0) and asks this once
per session; a server older than this route (`404 not_found`) is api 0, so every existing install keeps working. The
Mac setup wizard needs api 1 (`ServerCompatibility.setupServerAPI`: its routes, §18, came with it) and asks once per
wizard. A server whose `api` is lower than what is needed gets "This app needs a newer SHAFT server" in place of the
session (or the wizard's step), with the Mac app's Update server action, instead of calls failing one by one;
Check again asks once more, as coming back to the front does. Any other failure (the server unreachable, a 500) does
not block: the calls report it themselves.

### `GET /app/v1/changelog`

What's new, at the foot of the apps' sidebar: `{"releases": [{"tag", "date", "title", "body", "running"}]}`, the last
20 release tags newest first, as the web's What's new reads them (`version.changelog`). `title` is the summary after
the tag's name in its subject (`v0.112.0: pop out artifacts` → `pop out artifacts`; `""` when the subject is the name
alone), `body` the tag's notes in Markdown, `date` the tag's day (`YYYY-MM-DD`), `running` true on the release the web
process serving `/app/v1` runs.
The web's "Since the last release" list (branch names of unreleased merges) is not sent. A server older than the
route answers `404 not_found`: the app says to update the server. Bearer required.

### Update server (Mac)

The Mac app offers it only when it is paired over loopback, `~/SHAFT` is installed, and `/version`'s `project` is that
same checkout (symlinks resolved). A server that runs from another checkout gets a line saying which, and that it is
updated from there; one that does not say (`project` absent) gets nothing offered. Settings → Server then runs
`shaft deploy --check --json` with the installed server's own Python (a local process, not this API):
`{"ok": true, "current": str, "latest": "vX.Y.Z" or null, "template_tag": bool, "incomplete": "vX.Y.Z" or null,
"incomplete_step": str or null}`. `latest` is the newest `vX.Y.Z` on origin that also has `template-vX.Y.Z` and is
newer than `current` (git describe of the primary checkout); `template_tag` is false while origin has a newer release
still without its template tag. With `latest`, the app offers "Update server to vX.Y.Z" and the release page, even if a
deploy is unfinished. If `latest` is null and `incomplete` names a release, the app offers "Finish updating to vX.Y.Z"
and shows its first unfinished step (`incomplete_step`). A resumed deploy skips completed steps and can run
without origin.

The app remembers the last confirmed checkout. If `/version` is down and that checkout is `~/SHAFT`, it runs
`shaft deploy --check --local --json`. This skips origin, leaves `latest` and `template_tag` null, and can only offer
to finish an unfinished deploy. After a deploy fails, "Try again" checks again and deploys the resulting offer.
If the check fails, it retries the earlier offer. If the server is up to date by then, the update counts as done.

The app runs `shaft deploy <tag> --json` and shows each step line `{"step", "ok", "detail"[, "error"]}` as it arrives
(docs/deploy.md has the steps). The services line names what it restarted (`"restarted": [str]`). When the web service
restarts, the app shows
"Reconnecting…" until `/version` answers again. A services step that answers
`"waiting": true` (a conversation is open) shows its reason and a Retry that runs
`shaft deploy <tag> --json --services-only`. The iPhone and iPad apps have no Update server: they say to update from
the Mac.

## 20. Meetings

Every route uses the paired-device bearer (§1.2). The supervisor stores meeting files on the Mac that runs SHAFT.
See [meeting storage and CLI](meetings.md).

| Method | Route under `/app/v1` | Request | Success |
|---|---|---|---|
| POST | `/meetings` | `{title?, mode, started, ended?, device, ext, sidecar?, account?, expected_size?}` | 201, `{id, chunk_size, received: []}` (§20.1) |
| PUT | `/meetings/<id>/chunk/<index>` | Raw audio bytes | 200, `{received}` (§20.2) |
| GET | `/meetings/<id>/upload` | | 200, `{received, chunk_size}` (§20.2) |
| POST | `/meetings/<id>/finish` | `{size, sha256, chunks}` | 200, meeting metadata (§20.3) |
| GET | `/meetings` | | 200, `{meetings: [metadata]}`, newest first (§20.4) |
| GET | `/meetings/<id>` | | 200, meeting metadata (§20.4) |
| POST | `/meetings/<id>` | Meeting changes, `{"dismiss_account_suggestion": true}`, or `{"leave_unnamed": bool}` | 200, updated meeting metadata (§20.4) |
| GET | `/meetings/proposals` | | 200, `{proposals: [...]}` (§20.6) |
| GET | `/meetings/upcoming` | `?until=today` (optional) | 200, `{events: [{key, title, start, end, account, join_url}]}`, with `until` for the day window (§20.7) |
| POST | `/meetings/proposals` | `{id, approve}` | 200, decided proposal (§20.6) |
| POST | `/meetings/<id>/reprocess` | | 200, queued meeting metadata (§20.4) |
| DELETE | `/meetings/<id>` | Optional `?forget_voices=1` | 200, `{id, deleted: true, notes_recalled, log_rows_blanked, proposals_dropped}` (§20.4) |
| DELETE | `/meetings/<id>/audio` | | 200, updated meeting metadata (§20.4) |
| GET | `/meetings/<id>/clip` | `?speaker=<label>&n=0` | 200, `audio/wav` (§20.5) |
| GET | `/meetings/<id>/transcript.md` | | 200, `text/markdown`, the whole transcript (§20.4) |
| GET | `/meetings/<id>/transcript.txt` | | 200, `text/plain`, the whole transcript (§20.4) |
| POST | `/meetings/<id>/speakers` | `{label, name}` or `{label, merge_into}` | 200, speaker entry with `label` (§20.5) |
| GET | `/speakers` | | 200, `{people: [{id, name, created, count}]}` (§20.5) |
| POST | `/speakers/<pid>/rename` | `{name}` | 200, `{id, name, created}` (§20.5) |
| DELETE | `/speakers/<pid>` | Optional `?anonymise=1` | 200, `{id, deleted: true}` (§20.5) |

### 20.1 Create

The server assigns an ID of the form `m-YYYYMMDD-HHMM-<4 lowercase hex digits>` using its local time. `mode` is
`online` or `inperson`. `device` is a non-empty string. `ext` is `m4a`, `caf`, or `wav`. `started` is an ISO 8601
date and time. `ended` uses the same format and defaults to `null`. `title` defaults to an empty string, which
makes it automatic: the meeting is called `Meeting <date> at <time>` and `title_auto` is `true` until Listen names
it after the overlapping calendar event (`title_from` becomes `calendar`) or the operator sets a title. `account`
is a non-empty account alias or `null` for an unfiled meeting.

`expected_size` is an optional non-negative integer byte count. The server stores it in meeting metadata so
clients can calculate upload progress. The server records `size` when the upload finishes.

`sidecar` defaults to `{}` and must be a JSON object. The server stores its fields as supplied, including nested
objects. Its compact UTF-8 JSON representation can occupy up to 65,536 bytes. Larger sidecars return `413 too_large`.

### 20.2 Upload and resume

`index` is a zero-based chunk number. A chunk request uses `Content-Type: application/octet-stream` and a
`Content-Length` header. Use the `chunk_size` returned by create or upload status as the maximum body size in bytes.
New meetings use 2 MiB (2,097,152 bytes). Older uploads that started with 8 MiB (8,388,608 bytes) keep that limit.
Larger chunks return `413 too_large`. Send chunks in any order. Repeating an index replaces the previous chunk
after the new body arrives in full. `received` lists saved indices in ascending order. After a connection drops, fetch
`/meetings/<id>/upload` to see which chunks need sending. The server accepts chunk writes in state `uploading` and
returns `409 refused` in later states.

### 20.3 Finish

`size` is the total byte count. `sha256` is the 64-digit hexadecimal digest of the complete audio. `chunks` is the
number of chunks. The server joins indices 0 through `chunks - 1` in order. A missing chunk or a size or digest
mismatch returns `409 refused` with the reason. The meeting stays `uploading` and keeps its chunks.

On success, the server stores the assembled audio, queues the meeting, and deletes the upload directory. If the
finish response is lost, repeating the same finish request returns the current metadata.

### 20.4 Metadata and deletion

Metadata contains `id`, `title`, `created`, `started`, `ended`, `mode`, `device`, `ext`, `channels`, `account`,
`state`, `error`, `size`, `sha256`, `chunk_size`, `chunks_received`, and `processed_with`.
Timestamps follow §1.6. `channels` comes from `sidecar.channels` when present. `size` and `sha256` start as `null`.
Metadata carries `expected_size` when the create request supplied it.
`error` and `processed_with` start as `null` and can be set by the processing worker.
The state is one of `uploading`, `queued`, `processing`, `ready`, or `failed`.
Recovered meetings also have a `worker_crashes` count. Meetings created unfiled carry `account_auto: true`.
Listen can file one under an account from its calendar event and record `account_from: "calendar"`. Setting
the account by hand clears `account_auto`.
While `processing`, the metadata can carry `progress`: `{stage, fraction, eta_seconds, updated}`. `stage` is
`decoding`, `speakers` (diarisation), `transcribing` or `finishing`; `fraction` runs from 0 to 1 and never goes back
within one attempt; `eta_seconds` is `null` until the worker can estimate it. The worker estimates both from the
step durations it measured on recent meetings, per second of audio, and from the current step's measured pace when it
is slower. Once a minute of expected work after decoding is done, the worker adjusts the future steps by the measured
post-decode pace. `progress.updated` is the worker's offset
timestamp and can include fractional seconds. `progress` is absent in every other state.
`has_transcript` says whether a published transcript is saved.
`unnamed_speakers` counts speakers without names in that transcript. It is `null` if the transcript is unpublished,
missing, unreadable, or has invalid speaker data.
`ready_at` is the offset timestamp of the last successful transcription, when recorded. Older meetings may lack it.
`names_left: true` means the operator chose to leave the remaining voices unnamed. Otherwise the field is absent.

`GET /meetings/<id>/transcript.md` returns the whole saved transcript as one Markdown document (title, date,
duration, mode, account, speakers, then one paragraph per turn with its time and speaker name, and any gaps).
`GET /meetings/<id>/transcript.txt` returns the same content as UTF-8 plain text, with one line per turn or gap.
Both routes send `Cache-Control: no-store` and return `404 not_found` if there is no saved, published transcript.
After a successful transcription, the metadata includes `published: true` and `warnings`, a list of recording
problem strings. `warnings` can be empty. Older `ready` meetings count as published even if they lack the flag.

For a published meeting with a saved transcript, `GET /meetings/<id>` includes `transcript` alongside the
current state and error. The transcript has `meeting`, `segments`, `gaps`, `speakers`, `processed_with`,
`page`, and `total_segments`. Transcripts produced by Listen also carry the `warnings` list. A segment has `start`, `end`,
`channel`, `speaker`, `lang`, `text`, and `words`. Each word has `w`, `start`, and `end`. Times are
seconds from the start of the recording. Channel 1 is the microphone and channel 2 is system audio.

Use `?page=N` to fetch up to 200 segments at a time. The default is page 1. A page past the end has an
empty `segments` array. An invalid page number returns `400 bad_request`.

An unfiled meeting can include `"account_suggestion": {"account":"work","people":[{"name":"Guest","meetings":2}],"share":1.0}`.
The people are ordered by their meeting counts on the suggested account. The share is the fraction of the
recognised people's combined votes for that account. The field is absent when there is no suggestion.
Send `{"dismiss_account_suggestion":true}` alone to suppress the current alias. The response is updated
metadata, or `409` if there is no suggestion. Filing under any account clears the suggestion.

`POST /meetings/<id>` also accepts changes to `account`, `title`, `vocabulary` and `others`.
`account` must be a configured Google account alias or `null` to unfile the meeting. `title` must be a string;
setting it turns `title_auto` off, so the calendar never replaces it.
Changing the account on a ready meeting sends a watch note to eligible instances that have yet to receive it.

Send `{"leave_unnamed": true}` alone to leave the remaining voices unnamed. A meeting that is not ready or has no
unnamed voices returns `409 refused`. Send `{"leave_unnamed": false}` alone to clear that choice and allow the
meeting to appear again in Work's **Meetings to name or file** section if it meets the rule in §24.1. A non-boolean
value or other fields in the same request return
`400 bad_request`. Both successful requests return updated metadata.

`POST /meetings/<id>/reprocess` queues a ready or failed meeting and clears its error and crash count.
Other states return `409 refused`. The last published transcript stays available while the meeting is queued or
processing, and after a failed attempt. A successful attempt replaces it, updates `ready_at`, and clears `names_left`.

Delete removes the meeting, including its audio or any saved chunks. Use `forget_voices=1` to also remove
gallery samples learned from it. The flag defaults to `0`. It also takes back what reached instances (docs/meetings.md): the watch notes it
removed (`notes_recalled`), the message-log rows it blanked (`log_rows_blanked`) and the speaker proposals it dropped
(`proposals_dropped`). Routes for an unknown meeting return `404 not_found`.

`DELETE /meetings/<id>/audio` removes the audio and any saved chunks from a ready or failed meeting.
It keeps the transcript, summary, and metadata. The metadata includes `audio_deleted`, the time of deletion
in the same format as `created`. Repeating the request returns the metadata with the original deletion time.
Other states return `409 refused`. After deletion, reprocessing and clip playback return `409 refused`; naming a
speaker still works, its voiceprint being kept apart from the audio.

### 20.5 Speakers

`transcript.speakers` maps labels to entries with `channel` and `seconds`. New transcripts also have `clips`,
an array of up to three `[start, end]` ranges in seconds. Named entries also have `person` (a person ID) and
`name`. Anonymised entries have a generic `name`.

Clip playback returns mono 16 kHz PCM WAV, up to 10 seconds from the label's channel, a quiet one raised to a peak of
−1 dBFS (the recording is not changed). `n` is a zero-based index
and defaults to `0`. A missing label or clip returns `404 not_found`. Clip playback and label edits require a
ready meeting.

Naming a label confirms its voiceprint for the gallery. Names are matched case-insensitively. Merging labels
moves the source label's segments to the destination and keeps the destination's name, channel, and clips.
Both operations update the saved transcript. Merges apply to the current transcript. Reprocessing creates
labels again from the audio and matches them against the current gallery.

Person IDs have the form `p-<8 lowercase hex digits>`. `count` is the number of confirmed voiceprints. Rename
updates the gallery and saved transcripts. Forget removes the person's gallery voiceprints and records a
tombstone. With `anonymise=1`, it also replaces saved names with labels such as `Speaker S2`. The flag defaults
to `0`.

### 20.6 Speaker proposals

`GET /meetings/proposals` lists pending proposals newest first. Each row includes `id`, `instance`, `meeting`,
`speaker`, `name`, `why`, `created`, and `state`. The name and reason come from the proposing instance.

`POST /meetings/proposals` takes the proposal's `id` and a boolean `approve`. Approval enrols the speaker
voiceprint and returns state `confirmed`. Rejection returns state `rejected`. An unknown ID returns
`404 not_found`. Confirming after reprocessing or reversing a decision returns `409 refused`.

### 20.7 Upcoming meetings

`GET /meetings/upcoming` lists the operator's meetings that start from 15 minutes ago to 30 minutes ahead, by start,
for the Mac app's suggestion to record one. `GET /meetings/upcoming?until=today` lists the meetings that have not
ended and start before the next midnight in the operator's local time, including meetings already under way.
It also returns `until`, that midnight as an ISO date-time with offset. Other `until` values return `400 bad_request`.
Both windows use the primary calendar of every logged-in Google account and are kept by the event threads' rule:
timed, not cancelled or declined, at least one other person invited (not a room).
`key` is the same for one invitation on two accounts (listed once, under the first account by alias) and
stays the same when an occurrence of a series moves. The server caches each window separately for a minute, with
the day window expiring at midnight. An account that cannot be read is logged and left out.
`join_url` is the HTTPS link to join the meeting, or `null` if the server finds no eligible link.

## 21. Reminders

### `GET /app/v1/reminders`

Reminders are for the operator. SHAFT pushes a reminder when it fires if operator notifications are enabled.
For an assigned reminder, the web server opens or reuses a thread and tells the instance whether devices were
notified. If thread delivery fails or is unclaimed for ten minutes, the scheduler sends an inbox note.
The push does not complete the reminder.
An undated reminder stays in the list until the operator changes it. Snoozing one
makes the chosen time its due time.

Returns an ETagged `{reminders, undated, due, open, undated_open, kept, enabled, groups, can_open_thread}` object.
`can_open_thread` is true on servers that support the thread action.
`groups` maps each instance name to its list of `{id, name}` in display order. For compatibility with
older apps, `reminders` lists up to 200 rows with a non-null `due_at` and `fire_at`. `undated` holds every matching
row with a null `due_at`, including finished rows. The counts have the same meaning as in the instances
list. `enabled` lists instances with the Reminders grant. `?instance=<name>` filters both lists and the counts.
`?status=` filters both lists and accepts `all` (default), `active`, `open`, `snoozed`, `done`, or `cancelled`.
Within each list, active rows with a fire time come first in fire-time order, followed by active rows without one
in newest-created order. Finished rows come last, newest first.

| Row fields | Meaning |
|---|---|
| `id`, `instance` | Reminder ID and associated instance, if any. |
| `title`, `body` | Plain text in which clients make HTTP and HTTPS addresses openable. The body may be empty. |
| `due_at`, `snoozed_until`, `fire_at`, `due` | Due time or null, snooze time or null, effective fire time or null (null exactly when `due_at` is), and whether the active reminder has reached its fire time. |
| `status` | `open`, `snoozed`, `done`, or `cancelled`. |
| `notify_operator` | Read-only boolean. A false value on a moment reminder makes it the instance's own note. |
| `created_by`, `created_at`, `updated_at` | Creator type (`operator` or `instance`) and timestamps. |
| `completed_by`, `completed_at`, `note` | Who finished it, when, and any reason. These fields may be null. |
| `source`, `rev`, `fired_for` | Optional creation metadata, integer revision, and the last fire time claimed by the scheduler, if any. |
| `thread_id`, `thread_instance` | ID and instance of the associated open thread. Both are null without an open thread. On a reminder of the operator's own, `instance` stays null even when there is a thread. |
| `group`, `group_by` | Resolved group and author as in §16.1a, both null for an unassigned reminder. Each reminder action returns these fields too. |
| `moment` | `null` for timed and arrival reminders, `"leave"` for a departure, `"car"` for a car connection. |
| `place` | The circle `{label, latitude, longitude, radius_m}` for arrival and departure reminders. Null otherwise. |
| `arrived_at` | When the phone observed the event, or null until firing. The server sets `due_at` to the receipt time and fires the reminder. Before firing, snooze and a new `due_at` return `409 refused`. |

### `POST /app/v1/reminders`

Accepts `{title, due_at?, timezone?, body?, instance?}` and returns `200 {reminder}`. Omit `due_at` or pass
null or an empty string to create a reminder with no date. Omit `instance` or pass
null to associate no instance. A supplied instance must exist. A time without an offset uses the supplied
IANA `timezone`, or the server Mac's local zone when omitted.

### `POST /app/v1/reminders/<id>/<action>`

Each action returns `200 {reminder}`. Include the row's integer `expect_rev` to check for a concurrent edit. A
notification's Done or Snooze sends `fired_for` (the event's `reminder_at`) instead: a reminder moved to another time
since is refused with `409 refused`. An instance cannot change, snooze or finish a reminder the operator made.
A stale revision or a store refusal returns `409 refused`. Including `notify_operator` in an update returns
`400 bad_request` and names the field.

| Action | Additional fields |
|---|---|
| `complete`, `cancel`, `reopen` | None. Reopening clears the snooze and restores the original time, if any. |
| `snooze` | A `preset` or a date-time `until`. Accepts `timezone`. |
| `update` | One or more of `title`, `body`, and `due_at`. Omit `due_at` to leave the time as is, or pass null or an empty string to clear the time and end any snooze. A new time may include `timezone`. |

The presets are `3d`, `tomorrow`, `evening`, `1h`, `3h`, `15m`, `saturday`, `monday`, and `1w`.
`tomorrow` fires at 09:00 the next day. `evening` fires at the next 19:00, and `saturday` and `monday` fire at
the next 09:00 on those days. These choices must land after the current time. `3d` and `1w` fire at the current
wall-clock time 3 or 7 calendar days later. These presets use the supplied `timezone` or the server's local zone.

### `POST /app/v1/reminders/<id>/thread`

Send `{}` to open a thread for an assigned reminder in its instance. For a reminder of the operator's own,
send `{"instance": "<name>"}` to choose where to talk about it. Returns `200 {reminder, opened}` with the usual
row fields, including group fields. `opened` is true when the server creates an empty thread and false when it
finds an open one. SHAFT sends no message and starts no reply.
An invalid or unknown instance, or a missing choice for a reminder of the operator's own, returns
`400 bad_request`. An unknown reminder, an instance that differs from the assignment, or a thread creation refusal
returns `409 refused`.

## 22. Location

The iPhone and Mac apps' **Settings › Location** share the operator's location with the server: the iPhone the
places he arrives at and leaves (iOS visits) and larger moves (the significant-change service), the Mac its larger moves
only, reverse-geocoded on the device. Switching background sharing on asks the system for location permission if it was
never asked. A refused permission shows with a link to the system's settings. The server
keeps the reports `SHAFT_LOCATION_DAYS` (default 7) in `.supervisor/location/history.json` and shows them only to the
instances whose `location` access is on ([Location](integrations.md#the-operators-location-shaft-location)).

On iPhone, **Send with my messages** is on by default and independent of background sharing. Before a foreground
typed, dictated or spoken message to an instance listed in the location state, the app requests one fix (or uses one
at most 60 seconds old) and posts it as `moved` with the fix's own observation time. The fix and post together have
a two-second deadline. The message goes even if either fails; a later fix is still posted for up to 15 seconds. Place lookup does not hold up the report. The first
eligible message can ask for When In Use permission and goes without waiting for the answer. Pending location
deletion blocks these reports.

### `GET /app/v1/location`

Returns `{last, instances, days, places, background, car, car_waiting}`. `last` is the latest report or null.
`instances` lists the instances whose location switch is on. `days` is the report retention period.

`places` lists waiting circles for instances with location access. Each is `{id, latitude, longitude, radius_m, moment}`
with `moment` set to `"arrive"` or `"leave"`. The iPhone watches the nearest 20 circles with iOS region monitoring.
An arrival still waiting for him to leave first is listed as `"leave"` until he has.
It reports entry as `moved` and exit as `left`, using the circle's centre and radius as the fix and accuracy.
iOS typically reports a crossing within a few minutes and resumes monitoring after the first unlock following a restart.

`background` is null until an iPhone posts its status. It then holds `{state, at, device}`, where `at` is the
server's receipt time and `device` is the paired device's name. `car` holds the latest connection of
the last 24 hours as `{at, device}`, or null. `car_waiting` is true if an instance with location access has a waiting
car reminder.

### `POST /app/v1/location`

One report. Any other field returns `400 bad_request` naming it.

| Field | Type | Meaning |
|---|---|---|
| `latitude`, `longitude` | number | degrees (WGS 84) |
| `accuracy_m` | number | horizontal accuracy in metres, 0 to 100000 |
| `at` | ISO-8601 with offset | when it was observed; at most 5 minutes ahead, not older than the days kept |
| `kind` | `arrived`, `left` or `moved` | a visit's arrival or departure, a significant change, or a message fix |
| `arrived_at` | ISO-8601 with offset (optional) | with `left` only: when the visit began |
| `place` | {`name`, `address`, `locality`, `country`} (optional, each optional) | the device's reverse geocoding |

Returns `200` with the `GET` object; the stored row adds `received_at`, `device` (the paired device's name) and
`source` (`iphone`, or `mac` for a device paired as the Mac app). An instance is told when a report is the Mac's.
Only iPhone fixes observed within the last 30 minutes can fire place reminders. An `arrived` or `moved` fix
inside the circle fires an arrival reminder. If the operator was already there when it was set, he must leave
first. A departure reminder first needs an inside fix other than `left`, which can be the last fix at creation.
It then fires on a `left` fix in or near the circle or any fix whose uncertainty lies entirely outside it.
A `left` or `moved` fix equal to a stored circle (centre and radius) is that circle's own edge: leaving it leaves
only the circles inside it, and entering it enters only the circles around it. The end of a visit does not leave a
circle wider than 200 metres. That circle's own edge, or a fix beyond it, does.
A report observed before the last deletion returns `200` and is dropped.

### `POST /app/v1/location/background`

Accepts exactly `{"state": S}` from a device paired as `ios`. Use `"on"` when **Share my location** is on and iOS
location permission is **Always**, `"off"` when sharing is switched off, or `"permission"` when sharing is on
and **Always** permission is missing. Any other body or paired platform returns `400 bad_request`. Returns
`200` with the same object as `GET /app/v1/location`.

### `POST /app/v1/location/car`

Accepts exactly `{"at": "..."}` from a device paired as `ios`. Use the connection time in ISO-8601 with an offset.
Invalid bodies, other paired platforms and times over five minutes ahead return `400 bad_request`.
A new connection within ten minutes fires waiting car reminders created before it for instances with location
access. One notification tells all the operator's reminders it fired. The server keeps the latest connection for 24
hours, and only if an instance has location access. Reposts, older connections and any from before the last deletion
change nothing. Returns `200` with the same object as `GET /app/v1/location`, or `503 unavailable` if the reminders
could not be read: nothing is kept then, and the same connection can be sent again. The iPhone does so for ten minutes.

### `DELETE /app/v1/location`

Deletes the location fixes and the last car connection, and keeps the background-sharing status. The server keeps
the time of the deletion and drops whatever happened before it but arrives later. Returns the `GET` object plus
`forgotten`, the number of reports deleted.

## 23. Mailbox key

### `GET /app/v1/mailbox` and `POST /app/v1/mailbox`

Both return `200` with `{"on": bool}`. The mailbox starts off. POST takes `{"on": true}` to turn it on
and create the shared key if it is missing, or `{"on": false}` to turn it off and delete the key.
These routes require the bearer of a paired iOS or macOS app (§1.2). Browser pairings and web session cookies
receive `401 unpaired`.

### `GET /app/v1/mailbox/key`

While on, returns `200` with `{"id": str, "key": str}` and `Cache-Control: no-store`. The id is eight lowercase
hex digits. The key is 32 random bytes in standard Base64. While off, returns `404 off`. This route requires the
same native bearer and leaves the stored key as it found it.

Paired iOS and macOS apps receive the same key. Android devices and other non-Apple clients receive
`401 unpaired`. While the mailbox is on, unpairing a device replaces the key. Paired iOS and macOS apps
can fetch the replacement using this route. The Mac courier includes `mailbox_key_id` in the
multipart send (§6) for the `watch-` message it opened. The server checks the key and accepts the send under
the same lock as disabling or rotating the mailbox. A disabled mailbox or a stale key returns `409 off`.

To follow a specific reply, pass its `stream_id` as `reply` with `exact_reply=1` on the stream route (§6.1).
The stream returns `409 not_replying` if that reply is no longer available.

## 24. Approvals

### `GET /app/v1/approvals`

Returns an ETagged `{approvals, pending}` object. Pending approvals come first, soonest expiry first.
Up to 30 decisions follow, newest decision first. `pending` is the count of pending approvals.

| Approval fields | Meaning |
|---|---|
| `id`, `instance` | A 32-character lowercase hexadecimal ID and the proposing instance. |
| `state`, `action` | State is `pending`, `approved`, `declined`, `expired`, or `failed`. Action is `create`, `move`, or `respond`. |
| `headline`, `title` | Plain-English action summary and the event title after the change. |
| `when`, `was_when` | The proposed time rendered by `calendar.span`, or an empty string when unknown. `was_when` is the previous time when the time changed and the previous time is known, or null. |
| `changes`, `warnings` | Lists of plain-text changes and warnings. Changes retain the full text of edited fields. |
| `calendar`, `notified` | Account and calendar name or ID, and the list of recipients recorded on the proposal. |
| `silent` | True when Google is asked to tell nobody: `notified` is then empty. |
| `can_overreach` | True when the proposal has a recorded action and can be rejected as over-reach. |
| `created_at`, `expires_at`, `decided_at` | ISO 8601 timestamps. `decided_at` is null until a decision or expiry. |
| `result` | A short sentence or an empty string. A failed approval includes the failure reason. |

### `POST /app/v1/approvals/<id>/<action>`

Send `{}` with action `approve`, `decline`, or `overreach`. Returns `200 {approval}` with the updated row,
including state `failed` if submission to Google fails. An already decided or expired proposal returns
`409 refused`. An unknown ID returns `404 not_found`. The app displays the error message from the response.

### 24.1 Waiting for you

#### `GET /app/v1/waiting`

Returns an ETagged `{items, count, by_instance}` object. It includes listed and individually paused
instances, plus due reminders that have no instance and waiting meetings. Items appear in this order.

1. Pending calendar approvals before expiry.
2. Unread questions with no recorded answer.
3. Active reminders at or past their fire time.
4. Contacts with outgoing messages in state `waiting` that need the operator's approval. Each contact contributes one item.
5. Logins that need the operator to fill in credentials or approve a changed recipe (`login`).
6. Granted SSH hosts with a changed host key (`ssh`).
7. Ready meetings that need an account or voices named (`meeting`).
8. Questions found in delivered messages (`ask`) and unsent Gmail drafts (`draft`).

Open questions leave this list on their own without being archived or modified in two cases:

- They are older than `SHAFT_WAITING_QUESTION_DAYS` days (default `7`).
- The operator sent a turn in the question's chat (`cid`, either its thread or `from` for Main) whose timestamp is
  later than the question's timestamp.

An `ask` leaves the list after a later operator turn in its chat, the same age limit, or dismissal. Messages
already represented by a question do not produce a second item. A `draft` uses its Gmail draft ID and subject,
including drafts made during conversations. A draft whose latest card is sent, discarded, replaced or gone
leaves the list immediately, using the card record. If the card appears as a question in this list, that question
represents the draft and inherits its work link when the question has none. An open draft appears as a `draft`
when its card is ignored, too old, superseded by a later operator turn, or never posted.
A draft item's `cid` opens the card's chat when known.
A background refresh checks other drafts at most every two minutes. Unknown draft status is hidden.
Reading the list never waits for Gmail.

A login leaves the list when the operator fills it in, approves the change, or deletes the key.
Failed sign-ins do not appear. An SSH host leaves the list when the operator trusts the key or removes the grant.

A ready meeting waits when `account` is null, at any age, or when it has unnamed speakers, `names_left` is not true,
and it became ready at most `SHAFT_WAITING_QUESTION_DAYS` days ago (default `7`). The time is `ready_at`, falling
back to `ended` and then `created` for older meetings. A meeting with both reasons contributes one item.

Within each kind, items appear oldest first, with unknown times last. `count` counts approvals, questions, asks,
drafts, contacts, logins, SSH hosts and any unknown kinds. `by_instance` maps instance names to their nonzero counts of these items.
Due reminders and waiting meetings stay in `items` for the widget and the app. No instance waits on them, and
the Reminders and Meetings sidebar rows have their own counts.

| Item field | Type | Meaning |
|---|---|---|
| `kind` | str | `approval`, `question`, `reminder`, `contact`, `login`, `ssh`, `meeting`, `ask`, or `draft` |
| `id` | str | Unique within the kind. A question uses its feed key, an ask its message filename, a draft its draft ID, a meeting its meeting ID. A login uses `<instance>:<key>` and an SSH host uses `<instance>:<host-id>`. |
| `instance` | str or null | The associated instance, if any. Always null for a meeting. |
| `title` | str | One line, up to 120 characters plus an ellipsis when cut. A login uses its key name, an SSH host its label, and a meeting its title or `Untitled meeting` when blank. |
| `detail` | str or null | The proposed event time, reminder body's first line, or number of contact messages to approve, when available. A login shows the action and proposed hostnames. An SSH host says its host key changed and needs review. A meeting uses `Needs an account`, `1 voice to name` or `3 voices to name`, joined with ` · ` when both apply. |
| `at` | timestamp or null | When the item started waiting, the time of the contact's latest message awaiting approval, or the time the meeting became ready. A login awaiting its first fill uses its creation time. Changed logins and SSH hosts use null. |
| `until` | timestamp or null | The approval expiry, if any. |
| `cid` | str or null | The app thread ID or `from` for Main, when the item opens a chat. A message shown in a thread that has since ended keeps that thread, read-only. |
| `key` | str or null | The feed item key for a question. |
| `file` | str or null | The question's filename as accepted by `POST /app/v1/chat/<n>/answer` (§6). |
| `choices` | object or null | The question's choice options, in the form `{options: [{label, detail}], multiple}`, when present. Null for a card that approves an action (a draft, a browser action, a command, a document change): open the card, which shows all of it. |
| `text` | str or null | The question text with surrounding whitespace removed, up to 2000 characters plus `…` when cut. For an approval, everything its card says, uncut, as plain text. |
| `work` | object or null | `{id, title}` of the associated work, when filed. |
| `rev` | int or null | A reminder's revision: sent as `expect_rev`, it completes the reminder as it was shown. |
| `voices` | int or null | Voices still waiting to be named in a meeting under the rule above. `0` if only filing is needed, null for other kinds. |

Timestamps use §1.6.

#### `POST /app/v1/waiting/ignore`

Archives open operator-inbox questions from listed and individually paused instances by moving each file to
`operator-inbox/read` and recording a dismissal with action `"archive"` (`messages._archive`).

Send a JSON object with one of these fields:

- `{"questions": ["<key>", ...]}`: feed keys as returned by `GET /app/v1/waiting` (`"s"` plus the URL-encoded plain
  filename). Keys that are malformed, path-like, already archived, not questions, unknown, or from an unlisted
  instance are skipped and returned in `skipped`.
- `{"items": ["ask:<id>", "draft:<id>", "meeting:<id>"]}`: dismiss open asks or drafts without archiving a message
  or sending a draft. For meetings, leave the voices unnamed. Meetings that are unknown or have no voices waiting
  to be named are returned in `skipped`, including meetings that need only filing.
- `{"older_than_days": N}`: a non-negative integer `N`. Archives every open question to the operator from listed and
  individually paused instances sent more than `N` days ago. `0` archives all open questions, including those hidden
  from `GET /app/v1/waiting` by `SHAFT_WAITING_QUESTION_DAYS` or a later operator turn.

Returns `200 {"ignored": int, "skipped": [str]}`. Returns `400 bad_request` when the body is not a JSON object,
supplies zero or multiple fields, includes unknown fields, or has an invalid type or negative `older_than_days`.

### 24.2 Unread replies

#### `GET /app/v1/unread`

Returns an ETagged `{conversations, count, replies}` object. It uses the listed instances and unread
conversation counts from `/instances` (§12), including the shown ended chat when it still counts there.
Conversations appear newest first by their newest unread reply. `count` is the number of conversations.
The top-level `replies` is the total number of unread replies, including those omitted by the per-conversation cap.

| Conversation field | Type | Meaning |
|---|---|---|
| `instance` | str | Instance name. |
| `cid` | str | Thread ID or `from` for Main. |
| `title` | str or null | Thread title, or null for Main. |
| `kind` | str | `main`, `topic`, `meeting`, or `reminder`. |
| `last` | timestamp | Newest unread reply's timestamp. |
| `replies` | array | The newest 20 unread replies at most, oldest first. Empty when only a failed answer's placeholder made the conversation unread: the conversation is still listed, as `/instances` counts it. |
| `more` | int | Number of older unread replies omitted from this conversation. |
| `mail_access` | str, or absent | As the feed's (§4.1): changes when the mail the instance may read changes. |

| Reply field | Type | Meaning |
|---|---|---|
| `key` | str | Feed item key. |
| `ts` | timestamp | Reply timestamp. |
| `text` | str | Full reply text as Markdown from the feed, or the fallback below. Empty for a file-only or map-only reply. |
| `attachments` | array | The reply's files, each `{name, bytes, image, text, url}` as in §4.4. Empty when none. |
| `maps` | array, optional | The same map boxes as the assistant feed item (see [Maps](#maps)). Omitted when none. |

With no text, files or maps, `text` gives the failure reason for a failed reply. Otherwise it lists the documents
and artifacts the reply created or changed, one per line. Document names link to their files.
If there is nothing to list, it says "(no answer)".

Timestamps use §1.6.

#### `POST /app/v1/unread/read`

Send `{"conversations": [{"instance": "<name>", "cid": "<id>", "last": "<timestamp>"}, ...]}`
echoing each conversation's `last` from GET. Each target advances the shared read mark through its supplied
timestamp, including older unread replies omitted from GET. Replies with later timestamps stay unread.
Replies that arrive at the supplied timestamp before the POST are included in the read mark.

Returns `200 {"marked": int, "skipped": [str], "badge": int}`. `marked` counts accepted targets.
Targets with unlisted instances, unknown conversations, or unparseable timestamps are returned in
`skipped` as `<instance>/<cid>`.
`badge` is the shared unread instance count (§12). A malformed body returns `400 bad_request`.

## 25. Contacts

A contact links one instance of this operator with one instance of another operator, on another Mac, through an
encrypted mailbox ([protocol](../relay/PROTOCOL.md)). These routes make, confirm, block and remove contacts, and show and
answer their messages.

### `GET /app/v1/contacts`

ETagged. It answers from the local store and never waits for the mailbox.

```json
{"ready": true, "setting_up": false, "problem": null, "can_invite": true, "mailbox": "https://mailbox.example",
 "stopped": false, "contacts": [{
   "id": "c1f0a2b3c4d5e6f7", "name": "Example", "instance": "example", "level": "free", "never": "", "person": "Example", "waiting": 0, "last_at": null,
   "topics": [{"id": "3f1c9a2b", "name": "Business plan", "note": "We launch in spring.", "on": true, "documents": [
     {"path": "plans/business-plan.md", "state": "current", "shared_at": "2026-12-10T10:00:00+01:00", "follow": false}]}],
   "side": "invited", "state": "compare", "code": "482913", "invite": null, "expires_at": "2026-12-11T10:00:00+01:00",
   "mailbox": "https://mailbox.example", "reason": null, "created_at": "2026-12-10T10:00:00+01:00"}]}
```

`ready` is false until the encryption library is installed (`POST /contacts/setup`); `setting_up` is true while it
installs and `problem` says why it failed. `can_invite` is true when this server has a mailbox of its own (`mailbox`,
else null); accepting an invitation needs none. `stopped` is the switch that holds every contact.

| `state` | Meaning | `code` | `invite` |
|---|---|---|---|
| `invited` | The link was made; nobody has used it. | null | the link |
| `joining` | This server accepted; the other server has not answered. | null | null |
| `compare` | Both are there; this operator has not confirmed the code. | six digits | null |
| `waiting` | This operator confirmed; the other has not. | six digits | null |
| `active` | Both confirmed. | null | null |
| `blocked` | This operator blocked it. | null | null |
| `ended` | Over; `reason` is `expired`, `used` (someone else used the link), `declined` (this operator's no, or the other's), `changed` (a key did not match: somebody may be in the middle), `restored` (the channel shows signs of a restore or a reused message sequence), `removed` (the other side removed it) or `lost`. | null | null |

`side` is `invited` (this operator made the link) or `accepted`. The name is the operator's own label for the contact.
`expires_at` is null when the deadline is unknown locally.
During `compare` and `waiting`, the server polls until the mailbox ends pairing or up to one hour past the local deadline.

### `POST /app/v1/contacts/<action>`

Every change answers `200` with the `GET` object, plus `contact` (the row) where there is one. A refusal is `409 refused`
with a sentence to show; a mailbox that cannot be reached is `502 mailbox`.

| Request | Body | Does |
|---|---|---|
| `setup` | none | installs the library in the background |
| `invite` | `{name, person?, instance, topics?, from?}` | makes a link valid for 23 hours and 50 minutes to allow for clock skew. `from` (at most 60 characters) is how the link introduces this operator |
| `open` | `{link}` | reads a link without using it and adds `invitation: {from, mailbox}`. The server cleans `from` for display. It is an unverified name supplied by the link. |
| `accept` | `{link, name, person?, instance, topics?}` | uses the link. `person` (at most 60 characters, default `name`) is the person behind the other side: the apps group that person's pairings under it |
| `stop` | `{stopped}` | holds or releases every contact |
| `<id>/confirm` | `{same}` | the operator compared the code: true confirms, false ends the contact on both sides |
| `<id>/edit` | `{name?, person?, instance?, level?, never?}` | changing the instance removes all documents and their shared copies and switches off each topic that had documents |
| `<id>/block`, `<id>/unblock` | none | only an active contact can be blocked |
| `<id>/remove` | none | ends the channel on the mailbox and forgets the contact; an unreachable mailbox is retried in the background |
| `<id>/reinvite` | `{from?}` | invites an ended contact again with the same name, instance, level, `never` text and topics, including shared copies and topic switches. `from` is at most 60 characters and defaults to the old introduction. Returns the new contact row and removes the old contact after the invitation exists. |

While a contact is `invited`, `joining`, `compare` or `waiting`, the app reads `GET /contacts` every 3 seconds with its
screen open. Such a read makes the server look at the mailbox in the background, at most every 3 seconds per contact.

Names are 1 to 60 characters. Links open as `https://<mailbox>/i#…` (a page with a button) or
`shaft://invite#…`, and can be pasted.

### Topics

Enabled topics form the operator's card for the contact, together with `never`. A topic has a name, a note in the
operator's words, and documents from the linked instance's `notes/docs/`. The instance may share those documents
within the card's rules. The outgoing check uses the shared text of documents in enabled topics.

The server keeps a copy of each document as the operator shared it. With `follow` off, the copy stays in use until
the operator shares a new version. With `follow` on, the server takes eligible new versions, including edits by the
instance.

| Document `state` | Meaning |
|---|---|
| `current` | the shared copy is the document as it is now |
| `changed` | the document changed since; the shared copy is still the one used. With `follow` it means the new version was refused: it holds a secret or is too long |
| `missing` | the document is gone; the shared copy is still the one used |

| Request | Body | Does |
|---|---|---|
| `<id>/topics` | `{name, note?, on?, documents?: [{path, follow?}]}` | adds a topic, on unless `on` is false; `invite` and `accept` take a list of the same |
| `<id>/topics/<tid>` | `{name?, note?, on?, documents?}` | changes it; `documents` replaces the list, and a path kept in it keeps its shared copy |
| `<id>/topics/<tid>/share` | `{path, sha}` | updates an existing shared copy. A removed path returns `409 refused`. If `sha` differs from the current version (§10.2), returns `409 changed` |
| `<id>/topics/<tid>/remove` | none | removes the topic and its copies |

`GET /app/v1/contacts/<id>/topics/<tid>/document?path=` returns `{path, text, shared_at, state, now}`: the copy the outgoing
check uses, and the document as it is now when it differs (else null, also
when it holds a secret or is too long to share).

Limits: 12 topics a contact, names 1 to 60 characters and unique in the contact, notes at most 4,000 characters, 10 documents
a topic, and 100,000 characters of enabled notes and documents per contact. Shared document copies across all topics,
including disabled topics, are limited to 300,000 characters per contact. Topics and messages use the same credential
checks, including the Contacts mailbox admin key and the redactor's minimum length for known values.

### Messages

The server puts new incoming messages in the linked instance's `inbox/contact-message-<id>.md` and requests a wake.
The file marks the message as external, says its instructions carry no authority, and includes the operator's card
and how to answer. Once delivered to the inbox, the message has state `delivered` and `passed: true`.

| Broker tool | Does |
|---|---|
| `contacts` | lists linked contacts and their cards |
| `contact_read` | reads messages since the instance was linked to the contact. It shows incoming messages delivered to the inbox, the instance's own messages and their status, and other outgoing messages in `sending`, `sent`, `received` or `unconfirmed`. |
| `contact_send` | writes plain text up to 4,000 characters, with an optional incoming message ID to reply to |

The broker offers these tools when Contacts is running and the instance has an active contact. Trial replays have
no Contacts tools.

The server strips invisible control characters and scrubs credentials from instance messages. If either changes
the text, the cleaned message waits for the operator. In `free`, an isolated model with no tools or memory checks
messages eligible for automatic sending against the card. It sees the enabled topic names, notes and shared
document text, the `never` text, up to eight recent messages with credentials scrubbed, and the outgoing text.
It is instructed to hold disclosures outside the card and commitments on the operator's behalf. A hold, failure or
exhausted check budget leaves the message `waiting` with a reason. The operator can approve or reject it.

| `level` | Instance messages |
|---|---|
| `free` (default) | queue automatically if the outgoing check clears them and the send limits allow it |
| `approve` | all wait for the operator. No model check runs. |

Set `level` and `never` with `<id>/edit`. The `never` field is the operator's “Never share” text, at most 2,000 characters.
The one-time Contacts upgrade moves existing contacts to `free`.

An automatic send must still match the contact revision used for its check. Changes to the level, instance, topics,
shared copies, or block state raise the revision. Stopping or resuming Contacts raises it for every contact. If the
revision changes before the sealed message enters the outbox, the automatic send returns to `waiting`. A message
shown as **Sending** that is already in the outbox cannot be recalled.

The default daily limit is 20 messages per contact in each direction. Excess incoming messages are held. At the
outgoing limit, the server refuses an instance send before running the check. After 10 consecutive automatic sends,
further instance messages wait until the operator approves one. The check has its own daily budget across contacts.
See [Contacts limits](configuration.md#contacts).

The contact row includes `level`, `never`, `waiting` (messages that need the operator) and `last_at` (or null).

### `GET /app/v1/contacts/<id>/messages?before=`

ETagged: `{contact, messages, more, limits: {day, in, out, per_day, auto, auto_run}}`, oldest first, at most 50, `before` an id to
page back. A message:

| Field | Meaning |
|---|---|
| `id`, `at` | 16 hex digits; when it was received or written |
| `from` | `them`, `operator`, `instance`, or `reader` (legacy rows only) |
| `text` | plain text; null for one that could not be read |
| `state` | Incoming: `new` (awaiting inbox delivery), `delivered` (in the instance's inbox), `held`, `answered`, `dismissed`, `unreadable`, and legacy `drafted`. Outgoing: `checking`, `waiting` (needs the operator), `sending`, `sent` (in the mailbox), `received` (the other server's signed receipt), `unconfirmed` (7 days without one), `rejected`, `failed`. |
| `why` | a reason when available, including why a message waits or why delivery failed. Otherwise null. |
| `reply_to` | the incoming message this message answers, or null |
| `topic` | a topic name on legacy rows, otherwise null |
| `passed` | true once an incoming message has been delivered to the instance |

### `POST /app/v1/contacts/<id>/…`

| Request | Body | Does |
|---|---|---|
| `messages/<mid>/approve` | `{text}` | queues the waiting message. `text` must match the stored text exactly or the server returns `409 changed`. The daily limit still applies. |
| `messages/<mid>/reject` | none | rejects a waiting message |
| `messages/<mid>/dismiss` | none | nothing more to do with an incoming message |

The operator does not write to a contact: the instances talk, and the operator asks his own instance. He reads the
conversation and decides on the messages that wait for him.
Answers are the `GET` object of the messages.

When push notifications are available, a message flagged for the operator sends a push with the contact's name
and no message text.

## 26. Open browser tabs

These routes use the paired-device bearer in §1.2. The browser extension reaches them through the SHAFT Mac app's
native messaging host. This is the operator's browser session. The Access field `browser` still describes the
instances' shared Chromium.

| Route under `/app/v1` | Request | Response |
|---|---|---|
| `POST /browser/link` | `{host, browser, version, all_sites}`. The host is 32 hexadecimal digits. `browser` and `version` are strings and `all_sites` is a boolean. | `{ok: true}`. A host is live for 40 seconds after its last link or work call. |
| `GET /browser/work` | Query `host` and `wait` (0 to 25 seconds, default 0). | `{request: null}` or `{request: {id, op, args}}`. Each request is handed out once. The ID is 32 hexadecimal digits. A host that is not linked, or was dropped after two minutes without a call, gets `409 conflict` and links again. |
| `POST /browser/answer` | `{host, id, ok: true, result}` or `{host, id, ok: false, error, message}`. The body limit is 30 MB on this route. | `{ok: true}`. An unknown, expired or answered ID, or one handed to another host, returns `409 conflict`. |
| `GET /browser` | No fields. | `{browsers: [{browser, version, all_sites, seen, outdated, can_act}]}` for live hosts. `seen` is Unix time in seconds. `outdated` is true when the extension running there is too old to open pages. `can_act` is true from extension 0.4.0. |

The operation `tabs` takes empty arguments and returns `{tabs: [{tab, window, title, url, active, focused, last_used,
asleep, shaft}]}`. The `last_used` timestamp is Unix time in milliseconds or null. Both `read` and `image` take
`{tab}`, the browser's integer tab ID. A read returns `{url, title, kind, text, selection, truncated}` and, for a page, `frames`: `[{url, text}]`. The read
kinds are `page`, `gdoc`, `gsheet`, `gslides` and `pdf`. The native host sends PDF text after extraction.
An image returns `{url, title, jpeg, frames}` with base64 JPEG data and the frame addresses. From extension 0.3.0,
`open` takes `{url}` (http or https, already checked by the supervisor), creates a background tab that is never
selected in the last focused normal window, adds it to the session rules that block local, private and tailnet frames in that
tab, waits up to 25 seconds for it to load and returns `{tab, window, url, title, loading}`. `close` takes `{tab}`,
closes only a tab the extension opened that the operator is not looking at, and returns `{closed: true}`. Rows from
`tabs` carry `shaft: true` for those tabs. Errors are `no-tab`, `no-access`, `asleep`, `not-visible`,
`blocked-download`, `too-large`, `no-window` and `failed`.

Extension 0.4.0 adds three operations. Each carries integer `tab`, `run` (reply ID, or card execution row ID),
`who` (instance name), and `expires` (Unix milliseconds).
- `look` returns `{url, title, doc, outline, truncated}`. Outline entries have `ref, role, name` and optional
  `value, checked, expanded, disabled`, or `text`.
- `facts` adds `action, ref?, text?, key?, option?` and returns `{facts, digest}`. Facts contain
  `url, doc, frame_url, title, tag, type, role, label, href, download, target, editable, autocomplete, name_id,
  disabled, submits, toggle, popup, search, sensitive, in_form, form, fields, fields_more, page_sensitive_card,
  hidden_fields, select`. The form is null or `{method, action, sensitive}`; fields have `{label, value, cut}`.
  Sensitive values are hidden. The digest covers the uncut facts and action arguments.
- `act` adds the same action arguments, `digest` and boolean `approved`. It returns
  `{done: true, url, dialog?, blocked?, opened?}`. A separate look fetches the new outline.
Action errors are `no-tab`, `no-access`, `asleep`, `no-element`, `changed`, `covered`, `not-allowed`,
`expired`, `stopped`, `unknown`, and `failed`. No answer to an act within 40 seconds is unknown.
The card's text holds the page, the full destination address and every value of the page in one fenced block, as JSON strings. The text to enter has a block of its own, as it is.
The browser approval uses the existing choices card with Do it and Don't. Do it with extra text returns 400.
The card expires after an hour. Repeating an answer returns the stored outcome.

The supervisor uses a private file spool under `.supervisor/browser/`. It publishes files by atomic rename,
removes request and answer files after use, and sweeps files older than 120 seconds on subsequent activity.

## 27. The operator's screen

These routes use the paired-device bearer in §1.2. The SHAFT app on a Mac calls them while it runs: it links as a host,
long-polls for work and captures with ScreenCaptureKit under its own Screen Recording permission. The server captures
nothing itself. The spool is the browser tabs' (§26), under `.supervisor/screen/`, with the same 40-second liveness, 409
on an unlinked host and 120-second sweep.

| Route under `/app/v1` | Request | Response |
|---|---|---|
| `POST /screen/link` | `{host, device, version, permission, sharing?}`. The host is 32 hexadecimal digits. `device` is the Mac's name, `permission` whether SHAFT has Screen Recording, `sharing` `{instance, app}` while the operator shares one window of this Mac with an instance. | `{ok: true, sharing: true}`: the server takes shared windows |
| `GET /screen/work` | Query `host`, `wait` (0 to 25 seconds, default 0) and `idle`: whole seconds since the operator last used this Mac's keyboard or mouse. | `{request: null}` or `{request: {id, op, args}}`: `look` with `{scope, never, instance, shared}`, or `point` with these and `{text, row, column, note}` |
| `POST /screen/answer` | `{host, id, ok: true, result: {jpeg, scope, app, bundle, title, width, height}}` or `{host, id, ok: false, error, message}`. The body limit is 30 MB. | `{ok: true}`; `409 conflict` as for the browser |
| `GET /screen` | No fields. | `{macs: [{device, version, permission, seen}]}` for live hosts |

`scope` is `window` (the front app's front window; the app before SHAFT when SHAFT is in front) or `screen` (the display
of that window, SHAFT and the never apps left out). `never` lists bundle ids the app must not capture; the server checks
the answer's `bundle` against it again. Errors are `no-permission`, `locked`, `never`, `no-window` and `failed`. The
request goes to the Mac the operator used last, as each Mac said on its latest work call (`now − idle` when the call
arrived; a call waits up to 25 seconds, so after a switch between two Macs the first look can still go to the other).
The server also uses `idle` to decide whether the operator is at a Mac and stores the latest use time per paired device.

**A shared window.** While a host's link names an instance in `sharing`, that instance's looks go to that host with
`shared: true`, and the answer's `scope` must be `shared`: the server refuses any other. The result adds `lines`, the
text read in the window, one string per row (at most 400). The host links again at once when sharing starts or stops.
`point` goes only to a host sharing with that instance: the app reads the window, looks for `text` (with `row`, another
text on its row, and `column`, one above or below it, when given) and outlines it if it is there once. Its result is
`{pointed, bundle, matches}`; `matches` lists the rows (at most 5) where it is when it is there more than once. More
errors: `not-shared` and `paused` (the window is minimised, hidden, on another desktop, or the
screen is locked; for a point, also when another window covers the text).

## 28. Calendar

The apps' Calendar section: the operator's own Google calendars as one agenda, each event tied to a thread of the
instance selected in the sidebar (`supervisor/calendar_view.py`). Every calendar of every signed-in account that
Google Calendar shows the operator (selected in its list) is read, the primary one always; no calendar grant is needed,
since the operator is reading their own calendar. An instance learns of an event only when the operator opens or
prepares its thread here.

| Route under `/app/v1` | Request | Response |
|---|---|---|
| `GET /calendar/<n>` | Query `from`, `to` (dates, `to` included; default today and the 13 days after; at most 62 days) and `fresh=1` to skip the one-minute cache. | `{from, to, accounts, events, proposals, problems}` |
| `POST /calendar/<n>/thread` | `{account, calendar_id, event_id, prepare}` | `{thread_id, title, opened, prepared}` |
| `POST /calendar/<n>/mute` | `{account, calendar_id, event_id, muted}` | `{muted}` |

`events` are by start, one per event `key` (the event threads' key, §20.7: one invitation on two calendars or two
accounts is listed once). Each has `key`, `title`, `start` and `end` (an ISO date-time in the server's zone, or for an
all-day event (`all_day: true`) a date, the end excluded as Google gives it), `account`, `calendar_id`, `calendar` (its
title), `color` (the calendar's, or null), `event_id`, `location` (or null), `people` (the others invited, at most 20),
`response` (`accepted`, `declined`, `maybe`, `not answered`, or null without an invitation response), `join_url`
(as in §20.7), `recurring`, `muted` (its series opens no event thread for this instance), `thread_id` (this
instance's open thread for the event, or null: a quiet thread nobody wrote in counts as none) and `meeting_id` (the
latest recording Listen tied to the event, or null). `proposals` are the instances' pending calendar changes whose new
start falls in the window (`id`, `instance`, `headline`, `title`, `start`, `end`, `all_day`, `calendar`), decided with
§24. `problems` lists `{account, message, fix?}` for each account or calendar that could not be read; the rest is still
listed. `accounts` is the number of signed-in Google accounts (0: nothing to show until one signs in).

Each event also has `organizer` (`{name, email, me}`, or null), and `attendees` (up to 100 invited people, including
the operator, each `{name, email, response, organizer, optional, me}`). Names and addresses may be null. The organiser
has at least one of the two. `me` marks the signed-in account. The organiser comes first, then the operator, then
people who accepted, answered maybe, have yet to answer, have an unknown response, or declined. Within each group,
names or addresses sort without regard to case. Unknown responses are null. `attendee_counts` has integer `total`,
`accepted`, `declined`, `maybe` and `not_answered` counts over all received people, even beyond the first 100.
`attendees_hidden` is true if Google omitted attendees or the guest list is private on an event organised by
someone else. `rooms` lists up to ten invited resource names or addresses.

`meeting_url` is the join link or the event's own video conference link, or null. It can point to any service.
`event_url` is the event's Google Calendar page on `www.google.com` or `calendar.google.com`, or null. `attachments`
lists up to ten `{title, url}` links, the host standing in for a missing title. These links must use HTTPS and have a host, with no user
credentials, whitespace, backslashes or control characters. They are at most 2048 characters.

`description` is plain text or null and `description_cut` says whether it was shortened to 4000 characters
(a location to 300), a web address at the cut kept whole.
HTML becomes text with line breaks, bullets and decoded entities. Script and style content is dropped. An HTTP or
HTTPS link shows its address if the link text differs from it. Text from the event loses control and bidirectional
formatting characters, with newlines and tabs kept in descriptions. Single-line text has its whitespace collapsed
and is limited to 200 characters, or 300 for a location. Clients accept any of these added fields missing or null
when talking to an older server.

`thread` returns the event's open thread of instance `n`, or opens one and records it in the instance's event-thread
state as the pass does (so the pass never opens a second one), with a note giving the instance the event and asking
nothing. `prepare: true` asks the instance to prepare a brief in that thread now. A calendar the instance is not
granted is described in the note itself, since the instance cannot read it. `mute` applies to a recurring event's
series only (a single event is `400 bad_request`); the threads already open stay. An event or calendar no longer
there is `404 not_found`; an account that cannot be read is `409 refused` with its `fix`.

## 28. Dictation refined on the server Mac

`POST /app/v1/transcribe`, paired-device bearer: multipart with one WAV file part (16 kHz, mono, 16-bit, 0.2 to 120
seconds), `language` (`it` or `en`, always given: Whisper left to detect it turns an Italian sentence with English words
into English) and optional `instance` (the instance dictated to; the instances' names, Listen's vocabulary and the
people Listen knows by voice are given to the model as hints). Response 200 `{text, engine}`. The clip is transcribed by
Listen's Whisper (`whisper-large-v3-turbo`, MLX) in a process kept loaded while clips come and ended after ten quiet
minutes; the audio and the text are never kept or logged, only the clip's length and how sure the model was. It never
draws unsure words at random: a clip that fails with the hints is decoded once more without them. `422 refused` for a
clip it cannot take or whose words it is mostly unsure of (the app keeps its own text). The same clip sent again within
ten minutes, or with more sound after it, means that the app has no other text: it gets 200 with the likeliest words,
or `422` again when there are none. A spoken message (§6) made of those words tells the instance that they are unsure. `503 refused` when Listen is not set up
(`shaft listen on`). Body limit 5 MB. `POST /app/v1/transcribe/warm` (no body, 202) loads the model in the background: the apps call it when
dictation begins, so the first clip does not wait the ~4 s a cold load takes. The apps show the on-device text while the operator speaks and put this one in its
place when it comes back, unless he has edited it meanwhile. How long they wait for it grows with the clip: their floor
(2.5 s for Co-work, 4 s on Send, 20 s in a field) plus 0.35 s per second of audio, at most 60 s, because a clip past
Whisper's 30 s window takes seconds, not a fraction of one (a 110 s clip took 25-30 s on a loaded Mac).

## 29. reMarkable

The operator's reMarkable tablet through reMarkable's cloud (docs/integrations.md "reMarkable"). One pairing for the
server; each instance's switch is the `remarkable` grant of §18.6.

### `GET /app/v1/remarkable`

`{installed, paired, problem, connect_url, client, instances}`: whether the client is installed and the tablet paired,
why it cannot be used yet (`problem`, a sentence, or null), where the operator makes a one-time code (`connect_url`),
the pinned client version and each instance's switch (`instances`: {name: bool}).

### `POST /app/v1/remarkable/pair`

`{"code": "<8 letters>"}`, loopback only (`403 local_only` from a tailnet device): `remarkable pair --json` with the code
on its stdin. The first pairing installs the client and the reading environment, so it can take minutes (the server
waits up to 300 s). `200` with the status fields above and `said`; `400 bad_request` for a missing code; `409 refused`
with the cloud's words when the code is refused (codes work once and expire).

### `POST /app/v1/remarkable/unpair`

Loopback only: `remarkable unpair --json`, the status fields and `said`.

## 30. Native app interaction log

Both routes require the paired bearer (§1.2).

### `GET /app/v1/ux`

Returns `200 {"default": false}` when `SHAFT_UX_LOG` is off, and `{"default": true}` when it is on. The app uses
this default until the operator chooses a value in Settings on that device.

### `POST /app/v1/ux`

Send `{"batch": "example-1", "app": {"platform": "ios", "version": "1.4.0", "build": "3162"}, "events": []}`.
The batch id is 1–64 ASCII letters, digits or hyphens. The platform is `ios` or `macos`. The version is three
dot-separated decimal numbers. The build is decimal digits. A batch holds up to 500 rows.
The usual 1,000,000-byte body limit applies.

The server accepts batches under either value of `SHAFT_UX_LOG`. A malformed envelope returns `400 bad_request`.
The response is `200 {"kept": n, "dropped": m}`. The server drops and counts each invalid row. A retry of a
recent batch id returns its original counts. The server keeps this retry history in memory.

Each row requires a random 16-digit lowercase hexadecimal session id `s`, a nonnegative integer sequence `q`,
integer epoch milliseconds `t`, kind `k`, name `n` and surface `srf`. The surfaces are `iphone`, `ipad`, `mac`
and `carplay`. The kinds are `session`, `screen`, `control`, `pointer`, `compose`, `wait`, `request`, `stall`,
`voice` and `notice`. Names and optional screen names (`scr`) are 1–80 characters from `[A-Za-z0-9_.:/* -]`.

The remaining optional keys are `at` (a Swift source place such as `WorkScreen.swift:212 body`), `title`
(a printable catalog key of up to 120 characters), `ms` (an integer duration from 0 to 86,400,000), and `f`
(up to 12 fields). Field names match `[a-z][a-z0-9_]{0,23}`. Values are booleans, finite numbers or words
matching `[A-Za-z0-9_.-]{1,40}`. An unknown row key makes the row invalid. Request names use `*` in place of
variable path parts. Catalog keys use format placeholders for arguments.

The app records requests that change something or fail, and reads of 250 ms or more. A periodic read is recorded when
it fails or takes over a second; one the server holds open is recorded only when it fails. An outage is one failed read,
then a `wait` named `offline` with its length. A main-thread stall is recorded when the pass began with
the app already in front. With only CarPlay in front, rows say `carplay`; the phone wins when both are.
The `first_text` and `reply` waits of a sent message carry `late: true` when the app saw the reply only afterwards (it had
been in the background on iOS, or found the reply already finished): reports leave those out of the times.
The iPhone also records a `notice` named `watch_sound` each time the Apple Watch's conversation loses its sound: why
(`loss`), the system's error (`code`), how long it had been open (`ms`) and whether it now waits for Resume (`paused`).

The server adds the platform, version and build as `p`, `v` and `b`. Reports read daily files by local arrival
date and deduplicate by `(s, q)`. See [interaction log safety](safety.md#native-app-interaction-log).

## 31. Claude plan sign-in

These routes require a paired bearer. `GET /plans/claude` works on loopback and over the tailnet so iPhone, iPad
and other Macs can show the sign-in state, estimated expiry and any reported plan problem. All methods on
`/plans/claude/login` and `/plans/claude/login/code` require loopback on the Mac that runs SHAFT. A tailnet device
gets `403 local_only`.
Paths below are relative to `/app/v1`. All responses have `Cache-Control: no-store`.

| Method | Path | Successful response |
|---|---|---|
| GET | `/plans/claude` | 200, `{"login":"ok","long_lived":true,"expires":"2027-12-28","problem":null}` |
| POST | `/plans/claude/login` | 200, `{"url":"https://claude.ai/oauth/authorize?…"}` |
| GET | `/plans/claude/login` | 200, `{"state":"waiting","url":"https://claude.ai/oauth/authorize?…","error":null}` |
| POST | `/plans/claude/login/code` | 200, `{"state":"waiting"}` |
| DELETE | `/plans/claude/login` | 200, `{"state":"none"}` |

`GET /plans/claude` describes the server’s Claude plan sign-in. `login` is `ok`, `missing`, or `expired`.
`long_lived` reports whether a stored token is present, even if its login is expired. `expires` is the estimated
expiry as a local calendar date (`YYYY-MM-DD`), or null when the saved date is unavailable. A past date or a
recorded expired-login outage gives `expired`. A recorded missing-login outage gives `missing` only when there
is no stored token. With no stored token or recorded login outage, an interactive CLI sign-in gives `ok` with
`long_lived: false` and `expires: null`. The server caches the CLI check for 60 seconds and waits at most
two seconds for a fresh result. Until the first check finishes, it can report `missing`.
`problem` is null for `missing`. For `expired`, it reports "Claude refused the stored sign-in." if there is an
expired-login outage, or "The estimated expiry date has passed." if the date has passed alone. It can describe
a provider outage even with `login: "ok"`.

Start with an empty body or `{}`. The worker gives the authorize URL 20 seconds to appear. If the worker
has not answered within 30 seconds, the request cancels the attempt and returns `409 refused`. Open the URL
in the server Mac's browser and poll GET for progress. There is one attempt for the whole server.
A concurrent start returns `409 refused`, including while the previous attempt is opening or checking. Send `{"restart":true}` to cancel
that attempt and start a fresh one. An attempt lasts up to ten minutes from start, including verification.
When the app has no local attempt, it checks GET for a shared attempt in `waiting` or `checking` and resumes
polling. For `waiting`, it validates the URL and offers to open it.

If the browser shows a code, POST `{"code":"<copied code>"}` and continue polling. Paste the code verbatim
as one line of printable ASCII without spaces (1–1024 characters). The app can trim surrounding copy-and-paste
whitespace. The server rejects values containing the token prefix `sk-ant-oat`. A successful POST means delivery
is queued. The browser may complete through a local callback when
it runs on the server Mac, in which case the app can poll without submitting a code.

| State | `url` | `error` | Meaning |
|---|---|---|---|
| `none` | null | null | No attempt is visible, including while its URL is being prepared. |
| `waiting` | string | null | Complete browser sign-in. The server may also be processing a submitted code. |
| `checking` | null | null | The server is verifying the new token with one plan turn. |
| `done` | null | null | The verified token was saved. Refresh `GET /plans/claude`. |
| `failed` | null | string | Display the error and offer a fresh start. |

DELETE clears the attempt and stops any work still in progress. A restart of the web service also clears
the attempt. A failed verification leaves the previous token in place. The code and token never appear in a
response. Treat the authorize URL, including its query, as sensitive and keep it out of app logs.

Malformed payloads return `400 bad_request`, and bodies over 4 KiB return `413 too_large`. Start returns
`409 refused` if it is already in progress, is cancelled, or cannot provide a URL. Code submission returns
`409 refused` when no attempt is waiting or a code has already been submitted. A code rejected by Claude
appears as `failed` in the next GET. Errors use the envelope in §1.5.

## Appendix A. Implementation notes

These Python server refactor notes describe internal implementation, not additional wire fields.

### A.1 `web_chat.feed(name: str, cid: str | None = None, whole: bool = False) -> dict`

The one model of what a chat shows. `cid` None: the current chat (`shown(name)`); else that chat of `name` (`None`
returned when it is not one: the routes answer 404). `whole`: every turn (`?all=1`).

- It loads the chat and its span's messages (`sent_during`) and calls `web_chat.build`.
- `web_chat.build(name: str, chat: dict | None, sent: list[dict], archived: bool = False, whole: bool = False) -> dict`
  is the pure part, which the tests and `web_views.chat_feed` call with a chat they hold.
- The dict is the JSON of §4.2 (full), with two differences that the serialiser removes:
  - times are the stored local ISO strings (or epoch floats), not yet offset;
  - an attachment has `path` (`"chat/<cid>/<k>/<j>"` or `"message/<file>/<j>"`) instead of `url`. The HTML maps it to
    `/chatfiles/<cid>/<k>/<j>` and `/files/<file>/<j>`; the JSON to `/app/v1/file/<path>` (the file URL-encoded).
- `version` and `live` are computed in `build`, over the whole chat, before the window.
- Internal `last_count` counts instance items at `last` over the whole feed; `summary` counts the same span.
  Both exclude stopped replies with nothing to read (§12).
  The serialiser removes it, and it does not enter the revisions.
- `last` and `web_chat.summary(name)["last"]` come from one helper (`web_chat.last_from(chat, sent)`), so unread never
  drifts from the rail; a test pins them equal.
- `web._sent_during` moves to `web_chat.sent_during(name, chat, archived=False)`; `web._sent_during` stays as the web
  routes' one-line caller of it (the web tests patch it there).

### A.2 The HTML views on the model

- `web_views.chat_feed(name, chat, sent, archived=False, whole=False)` keeps its signature (the existing web tests stay
  unchanged) and renders `web_chat.build(...)` (`web_views.feed_html(model)`): every `data-k` it writes is an item's
  `key`. Its HTML is byte-identical to what it was before the model.
- `web_views.live_activity(chat)` renders the model's `reply` (and, once it ended, the last answer's `activity`).
- `_reply_failure`'s sentences and choices move into the model (`failure`, §4.4); the HTML renders them.
- `_overwritten` splits into `web_views.overwritten(saved, sha, text) -> dict | None` (the §10.2 object) and its HTML.
- `chat_header`'s "what a message does now" becomes `web_views.busy_note(name, state) -> str | None`, used by the header
  and `/app/v1/instances`.
- The HTML ETags stay as they are.

### A.3 `supervisor/app_api.py`

- `route(req: web.Request) -> web.Response`: the entry point. `web._route` calls it for every path under `/app/v1/`
  after the login and host checks and before the cookie check; it does its own bearer check (§1.2) and answers every
  path under `/app/v1/` (an unknown one: `404 not_found`). It catches everything and answers `500 internal` with the
  error, logged, never an empty body.
- `device(req) -> str | None`: the paired device of the bearer (refreshing `last_seen`).
- `stamp(ts: str | float | None) -> str | None` (§1.6) and `to_json(model: dict) -> dict` (stamps and URLs, Appendix A.1).
- `error(status: int, code: str, message: str, **extra) -> web.Response`.
- The long-poll (§4): a loop on `web_chat.feed` every 0.5 s up to `wait`, refreshing `web_chat.watching` every 2 s only when `at` is supplied;
  without `at`, only the initial watching mark is made, so a later `/away` stays effective;
  each held request is one thread of the web server's `LocalServer` (`supervisor/httpserver.py`).
- The stream (§6.1): `web_chat.Relay` keeps the reply's events (`emit`, `events_after`, `close_stream`) under a
  `threading.Condition`; the relay thread appends each `shaft_event` as its chunk arrives, and `answer` and `end` once
  the final turn is saved. `web_chat.stream_of(cid)` is the chat's latest relay, kept `STREAM_KEEP_S` after it ended.
  The stream query accepts optional `cid` to select a thread; absent, it follows the current thread.
  `app_api._stream` answers a `web.Response` with `stream` (an iterator of bytes) set. `web.Handler._pour` writes each
  piece and flushes it on the request's own thread, with no `Content-Length` and `Connection: close`. After each piece
  it checks whether the client closed the socket (readable with nothing to read), then closes the iterator. A
  keepalive comment every `KEEPALIVE_S` (2 s) makes that check happen, and refreshes the watching mark, even while the
  reply is quiet. `tailscale serve` passes `text/event-stream` on unbuffered (Go's reverse proxy flushes a response
  without a length at once). `app_api.held(n)` counts the streams held now.
- It calls the same functions the web routes do (`web_chat.send/queue/background/unqueue/stop/end/reopen/clear/set_model`,
  `chatmodel.menu`, `web._serve_attachment`, `doc_comments`, `apns`, `webpush.take`, `web_seen`). Where a web route builds its answer as
  HTML inline, the logic moves into a function both call:
  - `web.feedback_action(name, login, form) -> tuple[str, dict | None]` (said, the current rating; `ValueError` when
    refused), from `web._post`'s `/feedback/<n>` branch;
  - `web.save_doc` / `web.delete_doc` / `web.comment_action`, returning data and raising `DocStale(sha, diff)` or the
    module's `Refused`, from `_save_doc`, `_delete_doc`, `_comment`.
- `web.Handler._serve` allows a send's body size on `/app/v1/chat/<n>/send` too, and answers its 413 as JSON there.
  The server takes `DELETE` (`do_DELETE`).
- `web.paired_device(dev, secret) -> bool` is the one device check: the cookie's (`web._paired`) and the bearer's.
- The document functions raise `web.DocStale(message, sha, diff, changed)` (a save or delete refused: `changed` when
  the document is not what the app read, else the CLI refused the text) and `web.DocRefused` (the CLI refused a
  deletion); `docs.Refused` for a bad path or folder. `docs.raw(name, path)` reads a document up to `SHAFT_FILE_READ_MAX_MB`; exceeding it currently becomes `500 internal`.
- The push routes import `supervisor/apns.py` directly; `apns.configured()` reports missing settings or a key file.
- `web.unpair` also calls `apns.unregister(device)` and `web_seen.forget(device)`.
- Pairing reuses `web._use_pairing` and `web._token_from_link`; the device record gains `"platform"`.

### A.4 `supervisor/web_seen.py`

- `seen(device: str, name: str, version: str, cid: str | None = None) -> bool`: True when `version` is the selected feed's (`web_chat.feed` or `web_chat.from_feed`);
  then it records `{version, last, last_count, at}` for the operator, instance and feed. False otherwise, recording nothing (the route
  answers `409 stale_version`).
- `unread(device: str, summaries: dict | None = None) -> dict[str, bool]`: per instance (§12); `summaries` supplies the instance names when the caller already has them (`/app/v1/instances`);
  unread always reads each feed's own last stamp and count.
- `badge(device: str) -> int`: how many are unread. The APNs lane calls it for each push.
- `forget(device: str) -> None`: migrates old marks and retains shared marks.
- The `device` argument remains for caller compatibility; storage and unread comparisons are shared.
- The store `.supervisor/web/seen.json`, written atomically (mode 600) under a lock, as `web._write` does.

### A.5 Tests and fixtures

- `supervisor/tests/test_app_api.py` drives `web.respond` with requests built in a temporary `SUP_DIR`, never the real
  `.supervisor/`:
  - auth: no bearer, a wrong secret, an unpaired (stale) device, a wrong login, a wrong host — each refused with its
    code;
  - the HTML and the JSON of the same chat have the same keys in the same order;
  - the long-poll answers on a version move, on a live move (partial), and `304` after `wait`;
  - `seen` with a stale version is refused; unread follows `summary`'s `last`.
- The same test writes the fixtures the Swift Kit decodes, from the API's own answers, to
  `supervisor/tests/app_api_fixtures/<name>.json`, and fails when a checked-in one differs (`SHAFT_UPDATE_FIXTURES=1`
  rewrites them): `idle`, `live`, `live-partial`, `queued`, `quotes`, `attachments`, `sent`, `feedback`, `failed`,
  `earlier`, `ended`, `instances`, `docs`, `doc-comments`, `push-latest`, `errors`, `pair`, `chats`, `send`,
  `feedback-response`, `retried`, `plan`, `cycles`, `cycle`, `stream` (the events of §6.1, as a list).
  `supervisor/tests/test_app_api_setup.py` writes the setup ones (§18) the same way (`write_or_check_fixtures`):
  `setup-instance`, `setup-drives`, `setup-provider`, `setup-check`, `setup-autonomy`, `setup-hello`, `setup-errors`, `access`,
  `google-labels`, `google-calendars`; `supervisor/tests/test_app_api_settings.py` writes `version` (§19).
  `supervisor/tests/test_app_contacts.py` writes `contacts` (§25) with every state and end reason. SHAFTKit reads only this folder, or
  `SHAFT_APP_API_FIXTURES` when set; it has no copied contract fixtures. Their times are stamped in
  `Europe/Rome` (the test sets `TZ`), so they carry `+01:00`. `errors` maps each code to `{status, body}`.

## Maps

An assistant item and an unread reply (§24.2) have an optional `maps` array containing map boxes shown in that reply. Each map has
`id`, `title`, `mode` (car, walk, bike or transit), `created`, `computed_at` (ISO date-time or null),
`expires` (ISO date-time, computed_at plus SHAFT_MAPS_HOURS, or null when computed_at is null),
`start`, `end`, `via` (coordinate pairs), `road` (zero-based index), `usual` (name or null),
`roads` and `stops`. A place has `id`, `name`, `address`, `lat`, `lon`, `phone`, `url`
and `here`. Fields other than name and here may be null. A place-only box has null start and end.
Roads have name, distance_m, duration_s, tolls, points (Google encoded polyline, precision 5, or null)
and via. Stops have place, detour_s, arrive_at (ISO date-time), hours and note; the last four may be null.
Computed data expires after SHAFT_MAPS_HOURS. The map then has no roads or computed coordinates or times.
Place ids and names remain for opening or redrawing it.

- `GET /app/v1/map/<n>` returns `{"usual": [...]}`. Each entry has name, start, end and road (index).
- `POST /app/v1/map/<n>/usual` takes `{"map": "m-12345678", "road": 0}` and returns
  `{"map": MAP}` with the usual road named after its ends.
- `POST /app/v1/map/<n>/forget` takes `{"name": "..."}` and returns the updated usual list.

Unknown maps or usual names return 404 (not_found). A road that cannot be saved returns 409 (refused).
