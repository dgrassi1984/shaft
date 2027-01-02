# Integrations

These grants expose content to instances and their model providers. Read the
[security policy](../SECURITY.md) and [enforced rules](safety.md) before granting access.
The name `example` below is a placeholder for an instance you created.

## Telegram (`shaft telegram …`)

One bot per instance, one paired Telegram account for all of them.

After setup, open the instance's **Settings → Access → Telegram** in the SHAFT app on the Mac that runs SHAFT.
Click **Set Up Telegram…** or **Finish Setup…**. Create a bot with @BotFather and paste its token if SHAFT asks for it.
The app starts the service. When it shows a pairing code, send the displayed `/pair <code>` message to the bot
from your Telegram account. Access shows the bot's name when it is ready.

To set it up from the terminal:

1. Create a bot per instance with @BotFather, then `shaft telegram token example` (the token is read without
   echo, checked with Telegram, and kept in `.env` as `TELEGRAM_TOKEN_EXAMPLE`; never visible to an instance).
2. `shaft telegram pair` prints a one-time code (10 minutes); send `/pair <code>` to any of the bots from your
   account. From then on every bot answers that account only; anyone else is ignored and logged. Pairing
   another account needs `shaft telegram unpair` in your terminal.
3. `shaft telegram on` (a launchd service, shown in `shaft top` then services).

Writing to a bot is a live conversation with its instance, through the API (`shaft api on` is needed): a
running cycle is paused only while the reply is written, and the conversation is written into the journal after
`SHAFT_IDLE_MINUTES`. A message you send while it is still replying joins that reply at its next step (it
does not wait for the reply to end); one that arrives once the answer is already being written is answered right
after it. Messages reach the instance in the order you sent them, even when several arrive together.
Replying to one of its messages quotes it, and answers it if it was a question. Files and
photos you send a bot are saved in that instance's `attachments/from-operator/…` and the turn tells it where;
files an instance attaches to a message for you arrive after its text (pictures as photos). `/new`
starts a new conversation (not while a reply is running), `/wake` starts a cycle, `/status` says what it is doing. A message an
instance sends you (`send_message` to the operator) arrives from its bot when it is routed to Telegram (see
[Where an instance reaches you](#where-an-instance-reaches-you-shaft-channel-)). The service long-polls Telegram; no port,
webhook or Funnel. A message it has taken is kept in `.supervisor/telegram.json` until its answer is delivered — one sent
while a reply runs, until that reply has heard it or its own reply is sent — so one that arrives as the service stops is
answered when it starts again; a message whose reply had already come back is answered from the API's record of
it, not run again (`X-Shaft-Request-Id`, [web-and-api.md](web-and-api.md)), and so are the messages that reply heard.
An answer Telegram will not take now (a network error, 429, 5xx) is sent again after 2 s, 10 s, 1 min and 5 min, then
kept for the next start; one it refuses for good (400 chat not found, 403 the bot was blocked) is logged as FAILED
and not tried again. A message you send while an answer is being sent again goes into the follow-up reply, kept with
it; each request is kept with the exact messages it sent, so one answered again after a restart sends them all. A
message whose handling fails is tried again at the next start, three starts at most; then it is set aside
(`quarantined` in `.supervisor/telegram.json`) and logged as FAILED, an alert on the panel. Full text both ways: bot chats are not end-to-end encrypted, so Telegram's servers see them
.

SHAFT keeps the latest Telegram state in `telegram.json.bak` and preserves a damaged state file separately before restoring the backup or starting empty.
SHAFT retries a temporary read failure and never treats it as empty state.

Source: [Telegram transport and pairing](../supervisor/telegram.py).

## Where an instance reaches you (`shaft channel …`)

Every message an instance sends you (`send_message` to the operator) lands in your inbox, which the web UI shows.
A banner on the Mac is the fallback when the chosen channel has no push recipient (web) or cannot reach you (Telegram).
SHAFT chooses **one** channel to alert you on, where you pick the conversation up:

- **The web UI**: a push to every device with notifications on (⋯ then **Notify me on this device**). It opens the
  instance's chat. Messages sent during a reply belong to that thread; cycle messages belong to the From feed
  (`supervisor.web_chat.sent_during` and `from_feed`). Quoting a question answers it.
- **Telegram**: from the instance's own bot. Replying to it answers a question.

Which one, decided when the message is sent:

1. A conversation with the instance still open on the web or Telegram: that one.
2. Otherwise your setting for the instance: `shaft channel <name> web` or `telegram`, or the **Access** page's
   *Where it reaches you*.
3. `auto` (the default): where you last wrote to the instance, web or Telegram. With no conversation yet: Telegram if
   its bot reaches you, else the web.

A channel that cannot notify you now gives way to the other: Telegram with no bot, not paired or its service off;
the web with its service off or no device with notifications on. `shaft channel <name>` shows the setting and where a
message would go now; each message's page in the web UI says where it notified you and why. The instance's
`send_message` tool tells it the same.

Source: [channel routing](../supervisor/channel.py), [the web UI's pushes](../supervisor/web_alerts.py).

`send_message(to="operator", ..., urgent=False)` always stores the message immediately in the
operator inbox and web UI. Only device notifications wait. Use `urgent=True` for time-critical things only.
Urgent messages notify immediately. Open conversations bypass the quiet-hours and daily-budget holds.
Otherwise, notifications wait during local
quiet hours (`SHAFT_QUIET_HOURS`, default `22-07`, may wrap midnight; empty disables) — except replies within two hours
of an operator message — and once the instance's notifications that went out today reach the daily budget
(`SHAFT_PUSH_BUDGET`, default 6; 0 means unlimited and hides the count), replies included. Held messages do not use the budget.
`SHAFT_PUSH_HOLD=0` disables the quiet-hours and daily-budget holds for new messages.

On Mac, iPhone, and iPad, the operator can change these settings in **Settings → Notifications → When messages wait**.
Quiet hours and the daily limit stay saved and hold no message when holding is off on the server; quiet hours then
only move the end of a wait for a Mac (below).
Turning quiet hours back on uses the server's default hours.

Use the same `topic` key for updates about the same meeting, thread, or task. After an instance sends an immediate
notification on a topic, later non-urgent notifications from that instance on the same topic wait for the next
digest. `SHAFT_PUSH_TOPIC_HOURS` sets the window (default 4, or 0 to disable). Topic folding also applies when
`SHAFT_PUSH_HOLD=0`. The window starts at the time logged for immediate notification dispatch.
`send_message`'s result says when a notification is held, until when and why, and gives the instance its
`should_have_waited=yes` share of judged push cycles over the last 7 days.

Messages held for the digest produce one combined notification with each sender and first line, grouped by sender
and topic where a topic is present. It goes out at `SHAFT_DIGEST_AT` (default `07:15`)
or the end of quiet hours if later. The next running web or Telegram forwarding loop sends it, including any
overdue messages after downtime. The supervisor persists hold decisions in the message log and digest claims
under its directory. A durable claim prevents duplicate digest dispatch across restarts; a crash between claiming
and sending can lose the notification. Messages remain in the inbox. Telegram digests use one available bot;
open the web inbox to read or answer individual messages and access attachments.

Use `send_message(to="operator", ..., when_at_mac=True)` for a message the operator needs a computer to review.
The message appears in SHAFT's chat and inbox at once. The notification can wait. The operator is at a Mac if
any paired Mac is reporting and was used in the last five minutes. If one qualifies, the notification skips the
Mac wait, even during quiet hours. Topic folding and the daily push budget still apply to that send.

Otherwise, the wait ends within about half a minute of the operator using a paired Mac again, even
during quiet hours. Web pushes go to all eligible devices, including phones and one that has the chat on screen (the
SHAFT app itself shows no banner while it is in front with that chat open). If the operator stays away, the wait ends after
`SHAFT_MAC_WAIT_H` (default 24 hours), or at the end of quiet hours if the limit falls within them.
Waiting for a Mac also works with `SHAFT_PUSH_HOLD=0`. Urgency takes precedence over waiting for a Mac.
If SHAFT falls back to a local desktop notification, it skips the Mac wait and uses the usual holds.

When the wait ends, the original channel sends the notification if it can. The other channel takes over if
it can reach the operator. If neither can, the notification keeps waiting. If Telegram permanently refuses a
notification (a blocked bot, for example), the web takes over. If the web cannot, Telegram is asked again every
six hours. After seven days of refusals the notification is dropped; the message stays in the chat. Reading, answering or clearing the message drops the waiting notification.
A display receipt alone does not count as reading.

Questions arrive individually. In the SHAFT apps, a one-choice question with two or three options can be answered
from its notification. A browser notification opens the chat. On Telegram the operator replies to the message, which shows
the question's text and not its choices. Other messages are grouped
into one web summary or one Telegram summary per sender, sent by that sender's bot. Telegram has no silent copy.
A single waiting message arrives there in full. A Telegram summary includes the first line of each message,
and one too long for a single Telegram message is split into several that are sent and retried separately.
A message left alone in its part arrives in full, like a single waiting message.
A long text that fails after Telegram confirmed its first part is not sent again.
The full messages are already in SHAFT's inbox.

The instance sees its daily count in its operational envelope and after `send_message`. Counts include requests
held for the digest. Requests held for a Mac stay out of the count even after release. Stats report counts,
judged push timing and recorded operator reactions separately.
The message log records `topic`, `urgent`, `push_due` for digest holds, and `mac_wait` for Mac holds when applicable.
Judges see urgency in the tool arguments and assess the content.

## Google accounts (`shaft google …`)

Mail, Calendar, Drive, Google Docs, and Google Chat share the operator's Google accounts. An instance never holds a
Google credential: these scopes cannot be limited to one label or one calendar, so the supervisor keeps each account's
refresh token in `.supervisor/google/<alias>.json` (0600) and enforces every grant itself. One login per account asks
for `gmail.readonly`, `gmail.compose`, `gmail.modify`, `calendar.readonly`, `calendar.events`, `drive.readonly`, `drive.file`, `chat.spaces.readonly`,
`chat.messages.readonly`, and `chat.memberships.readonly` together and records the scopes Google actually granted
(the consent page lets you untick one): `shaft google` lists them. A tool whose scope was not granted refuses, naming
the login to run again; it never returns an empty result. Mail drafts and calendar writes need per-instance grants
on top (`grant-draft`, `grant-write`). `gmail.compose` is the only Gmail scope that writes drafts, and it could also
send: SHAFT sends only a draft whose card you press Send on (below), never on an instance's call. An account logged in before drafts lacks it; its reads keep working, and
drafting asks for Log in again after you add `https://www.googleapis.com/auth/gmail.compose` to Data Access.
Labels on a draft need `https://www.googleapis.com/auth/gmail.modify` the same way: Gmail changes a message's labels
only through `messages.modify`, which `gmail.compose` cannot call. That scope could also trash or relabel any
message; SHAFT's code only changes labels on a draft an instance wrote, and a test fails on any other write. The
session on an operator's account (`google.Account`) refuses every Gmail write but a draft upload, a label change
on one message and the send of one existing draft, which only the card's Send reaches (a test pins that chain of
callers), so no other send, insert, trash, delete, batch or settings call is ever made with your token. An
account without it keeps reading and drafting; only a draft that asks for labels is refused, before it is written.

Before re-login, add `https://www.googleapis.com/auth/calendar.events` in Google Cloud → Google Auth Platform →
Data Access for each OAuth project. Then run `shaft google login <alias> <address>` again for each operator account
that needs calendar writes (with `--client <name>` for its OAuth client, if needed).

Each account records the OAuth client it logged in with (a refresh token works only with the client that issued it).
A client is named in `.env` as `GMAIL_<CLIENT>_CLIENT_ID` / `GMAIL_<CLIENT>_CLIENT_SECRET`; `--client` picks it, and
it defaults to the alias. One client per Google organisation, because an **Internal** app signs in only its own
organisation's users:
Create a Desktop app OAuth client in a Google Cloud project with the APIs and scopes
required by the grant. Use an Internal consent audience for an eligible Workspace
organisation, or configure an External audience for personal accounts.

**A login that lasts.** Google's OAuth documentation says a project with an External user type and the publishing
status **Testing** gets refresh tokens that expire after 7 days (unless it asks only for basic profile, email and
OpenID scopes, which SHAFT never does), and that test users' authorizations lapse after a week
([refresh token expiration](https://developers.google.com/identity/protocols/oauth2#expiration),
[manage app audience](https://support.google.com/cloud/answer/15549945)). An External app in Testing therefore
stops working a week after each login. To keep it working, open Google Auth Platform → **Audience** and click
**Publish app**, so the status reads **In production**, then log in. If you logged in while it was in Testing, log in
again after publishing, as a precaution: Google's documentation does not say whether a token issued in Testing outlives
the 7 days once the app is published. Google does not require verification for an app for personal use (fewer than 100 users,
[exceptions to verification](https://support.google.com/cloud/answer/13464323)); until verified, the consent page
shows an "unverified app" warning, which you continue past, and the app may sign in at most 100 new users in its
lifetime. An **Internal** app (Workspace only) has no Testing status, so the 7-day rule does not apply to it. A
refresh token can still stop working for Google's other reasons (revoked access, six months unused, a password
change with Gmail scopes, an admin's policy): the tool that needs it then refuses, naming the login to run again.

After setup, open the instance's **Settings → Access** in the SHAFT app on the Mac that runs SHAFT and click
**Add Google Account…**. Choose a saved Google Cloud client or follow **Set up another** to create a Desktop app
client and give SHAFT its JSON. An Internal client signs in only people in its own organisation. Enter the Google
address and a short account name, then sign in and tick every box on Google's consent page. **Cancel** stops a pending
sign-in. If the account was already saved, the app shows that it was added. The app shows any scopes
Google did not grant. Click **Done** and use the new account's card in Access to grant Gmail labels, calendars, Drive,
or Chat. Adding the account grants nothing to the instance.

The Mac app's setup wizard walks through the same steps (Access → Set up Google…) and keeps the client from the JSON
Google Cloud downloads for a Desktop app client: `shaft google client <name>` reads that JSON on stdin and writes
`GMAIL_<NAME>_CLIENT_ID` / `_CLIENT_SECRET` to `.env` (a Web application client's JSON is refused: it needs a
Desktop app client). With `--json`, `client` prints one line, and `login` prints `{"url": …}` (the consent page, for
the caller to open) before it waits, then `{"ok": true, "alias", "address", "client", "granted", "missing"}` or
`{"ok": false, "error"}`.

```bash
shaft google client personal < ~/Downloads/client_secret_….json
shaft google login work operator@work.example
shaft google login home operator@example.com --client personal
```

For **Log in again** on the web Access page, create a separate OAuth client of type **Web application** in the
same project as the account's desktop client. Register the authorized redirect URI `<web.url()>/google/callback`,
substituting the web UI's actual HTTPS tailnet URL. Access shows the exact URI to register when setup is missing.
Set `GMAIL_<CLIENT>_WEB_CLIENT_ID` and `GMAIL_<CLIENT>_WEB_CLIENT_SECRET` in `.env`, with the same `<CLIENT>` as
the account's desktop client. Replace hyphens with underscores and use uppercase in environment names.
Add any missing scopes in [Google Auth Platform → Data Access](https://console.cloud.google.com/auth/scopes)
before logging in again, especially `https://www.googleapis.com/auth/calendar.events` for write grants.
There is no fallback to another client. Web consent records the client as `<client>:web`; refresh resolves that
suffix to the web credential names, because a refresh token must use the client that issued it.
The CLI re-login command still names the base desktop client and can replace a web login with a desktop login.

Google's quotas are per user per minute, shared by every instance on the account. A call over
quota waits up to 60 s, then fails, saying so. Accounts logged in before Calendar kept their files in
`.supervisor/mail/`: `shaft google migrate` moves them (until then they are not read, and the error says so).

Source: [Google account login](../supervisor/google.py).

## Mail (`shaft mail …`)

The read tools check the granted label on each thread. The draft tools are `reversible` under the
[action class model](safety.md#operator-action-classes). There is no operator mail-send broker tool:
only you send, from the draft's card or from Gmail.

**Drafts.** With a draft grant, `mail_draft` leaves a draft in the operator's Gmail; the instance never sends it. The instance
picks the account in `account` among those with a draft grant; the tool's description lists them with their
addresses. `reply_to` (a thread handle) fills To (the last message's Reply-To or From; the operator's own last
message keeps its To and Cc), `Re:` subject, `In-Reply-To` and `References`. From the thread's own account the draft
goes into that thread, which needs a granted label with the draft flag; from another drafted account it is a draft in
that account with the reply headers, outside the original thread. Without `reply_to`, `account`, `to` and `subject`
are required. Attachments are paths in the instance's folder (its `mail/` and `gdrive/` downloads included; links and
reserved paths refused), 25 MB in all. The result gives the draft's handle and its Gmail link. The broker reads the
saved draft back once and reports whether its recipients, subject, text, attachments and reply thread match. The card
shows the saved version if Gmail still holds it. If anything differs, the instance tells the operator or uses
`mail_draft_update` to fix it. If the read fails, the draft was still accepted and the instance must not write it again
for that. If Gmail holds a different version, read it again before changing it. If the draft is gone, leave it.

`mail_drafts(query="", account="", max=20)` finds covered unsent drafts, up to 50 at a time. It checks up to
five Gmail list pages per account and reports when there may be more. A draft grant on `*` covers the account's
drafts. A label grant covers drafts carrying that label, any drafts in visible threads under that label, and
the instance's own drafts outside a thread of that account. Read-only grants never open drafts.
Use the draft handle with `mail_read` to see the text, attachments and version, and with `mail_attachment` to download
a file. The draft read uses the same text paging as thread reads, with no message number needed. Ordinary mail
searches and thread reads still exclude drafts.

`mail_draft_update` changes the fields supplied and keeps the remaining message, including formatting and attachments.
Give the version from `mail_read` when the operator wrote or edited the draft. A version conflict requires reading the
draft again before changing it. Use `edits` (find and replace pairs) to change a unique passage while retaining its
formatting, or `body` to replace the text with plain text. Use `add_attachments` and `remove_attachments` to change the
file list, or `attachments` to replace it. Empty recipient lists clear those fields. `reply_to` joins a covered thread
on the same account, or takes the draft out when set to "none". Labels granted for drafts can be set by name with
`labels`; omitting the field keeps the labels. Labels already on the draft are restored to the new message, except
for labels the instance set and explicitly removes. There is no delete. Five new drafts and twenty updates per run,
inside the 30 mail calls. The broker log keeps counts, never recipients, subject or body. A trial replay checks drafts
and simulates writes. The supervisor's register of drafts is `.supervisor/mail-drafts/<name>.json`.

**The draft's card.** Each draft also appears in the chat (the conversation that asked for it, else Main) on a card where
you read it, change recipients, Cc, Bcc, subject and text, and press **Send as me** (`supervisor/mail_card.py`). What
you see is what goes out: the email itself goes with the request that sends the draft, so an edit made in Gmail at the
same moment cannot take its place. No extra permission is needed beyond the drafts' own `gmail.compose`. Attachments are listed and always stay; add or remove one in Gmail.
Changing the text on the card replaces Gmail formatting with plain text when you send or save. If the draft
was edited in Gmail, the card takes that version when it opens, and Send refuses the old one; if it was sent or deleted
there, the card closes. **Don't send** saves card edits to Gmail's Drafts after checking the grant and version
(`mail_card.keep`). It allows empty recipients and updates the card's Gmail link. The instance is told what changed,
including Bcc, when you send or leave the draft. This includes edits from Gmail already shown on the card. If the
draft grant was revoked and you leave the draft, the instance gets only the note that it stays in Gmail.
The draft's own labels, star and importance are restored when Gmail allows it. A label failure leaves the save in place.
The instance must read the operator's version before changing it again. An update by the instance replaces the card.
Resolve a version conflict before saving. If Gmail's save answer is lost, pressing Don't send again checks first and shows
the current draft if the save went through. With no edits or fields, Don't send skips Gmail unless a send or save answer
was lost. Then it checks Gmail and shows a newer draft for review or reports an email that already went out.
A second Send also checks first. If the draft is gone after a lost Send answer, SHAFT compares To, Cc, Bcc, subject,
text, links and remote image addresses, and attachment names and contents in Gmail's Sent, including inline images.
Without a match, including when Gmail's copy lacks a Bcc, SHAFT says it could not confirm whether the email went out.
Check Gmail's Sent folder.
Notifications have no Send button, and an app too old to show the email cannot send it. An older server leaves the
original Gmail draft when you choose Don't send in the app.
A text over 50,000 characters has no card: use Gmail. The card's record is `.supervisor/drafts/<name>.json`.

An instance you pick may read the Gmail threads that carry a label you pick, on an
account logged in with `shaft google login`. The search filters on the label's ID, and every thread it returns,
reads or downloads from is checked again before anything of it is shown. A thread is visible while any of its
messages carries the label; then all its messages are, later replies included. Drafts, trash and spam are left out.

**The whole mailbox.** The label name `*` grants every thread of the account instead of one label's: `shaft mail
example grant work '*'` (the apps' and web Access page's "Whole mailbox"). It is never a Gmail label: the search runs
without a label filter, every thread is still checked (drafts, trash and spam stay out), with a draft grant on `*`
(`grant-draft work '*'`) a draft reply may go into any thread it can read, `*` is never put on a draft, and the mail watch lists new mail that is not the operator's own (sent)
mail. A label grant on an account that also has the whole mailbox is not searched separately.

One instance may read several accounts: grant a label on each; `mail_search` covers every grant unless told one.
`mail_search(query=…, max=…)` returns up to 50 threads per call, following Gmail pages to fill the limit.
When more remain, its final `more: yes` line gives the next `mail_search` call with a `page` handle.
Keep the query and account selection on continuations. The handle tracks each account/label separately,
including threads left over after merging accounts; every continuation checks the current grant and label again.
`shaft mail example grant work AssistantAccess` checks that the label exists and saves the grant in
`.supervisor/tools/example.json`. `shaft mail <name> grant-draft work AssistantAccess` also permits drafts,
which only you send. It requires the label to exist and the login to include `gmail.compose`, and adds read access
if missing. `shaft mail <name> revoke-draft work AssistantAccess` keeps read access. A plain `grant` keeps
existing draft access. `shaft mail example revoke work AssistantAccess` or `shaft mail example off` holds from example's
next mail call. A label renamed or deleted in Gmail is refused until you grant it again. Up to 30 mail calls per run; a continuation page of `mail_read` (message or offset past the start, of a thread already opened this run) counts as a call but not against those 30.
`mail_read(id=…)` returns pages of at most 6,000 characters, including headers and footer, so the agent's tool-result
cap preserves the whole page. Follow the footer's exact `mail_read(id=…, message=…, offset=…)` call until
`End of thread`. `message` starts at 1, oldest first; `offset` is a character offset in that message's text,
default 0. Long messages continue across pages without losing text. Each continuation repeats the message headers
and sender marking, and each page checks the granted label again. The footer counts remaining messages, including
any partly read message, and remaining body characters.
The `Link:` line in `mail_read` opens that message. Put the link alone on one of the last lines of a reply
to show the operator an email preview box in the app. A link on words opens the preview when tapped. The
preview follows the instance's current mail grants. It lists attachments by name.

Downloads go to `mail/<alias>/<thread>/` in the instance's
folder (gitignored by the template; a download is refused until `shaft update` brings that rule). Limits: 25 MB per
file, 100 MB per run. Each body is shown under a line saying who wrote it and that it is not your instruction.
Trial replays read the same mail, as of the replayed cycle, shared by the pair. Battery exams get none.

The risks you accept by granting a label: anything an instance reads it can send anywhere (it has the internet).
Mail content reaches model providers (a cloud-brained instance, the judges). Senders can write instructions into
mail (prompt injection). What the instance writes from it into its mind stays in its private mind store's history (never in the project's
git), and downloads stay in `mail/`, after a revoke.

**Watch for new mail.** An instance may ask the supervisor to tell it when new mail arrives under its
granted labels, instead of polling with a scheduled plugin: `WATCH_MAIL` in its own `config.env` — `off` (default),
`inbox` or `wake` — which it can set with `set_config`. The operator may narrow it per account to chosen labels among
those the instance reads (`shaft mail <name> watch <alias> <label>`, or the Watch list under Mail on Access in the apps
and on the web), say the whole mailbox read and two labels watched; `unwatch <alias>` watches every label it reads
again. The choice is the operator's, kept in `.supervisor/tools/<name>.json` beside the grants: it narrows the watch,
never the reads, and a chosen label the grants no longer cover is not watched (nor is the account watched under its
grants instead). The scheduler's watch ([watch.py](../supervisor/watch.py))
reads Gmail's history from a stored history ID, filtered by the granted label's ID, every `SHAFT_WATCH_EVERY_S`
seconds (default 60). The supervisor polls incrementally; a granted label may need several
history pages per pass, plus label lookups and thread visibility checks. Every thread the
history names is checked with the same label check `mail_search` makes; one that fails is never mentioned, and a
draft, trashed or spam message is not news. What it finds goes into the instance's inbox as one message per pass,
`From: supervisor (mail watch)`: each thread's handle, sender and subject (at most 20 lines, the rest counted), never
a body. With `wake` the instance is also woken through the jobs' wake path (`watch-mail`), at most once per
`SHAFT_WATCH_WAKE_MIN` minutes (default 15); a change inside that window waits in the inbox and wakes it when the
window ends, unless it has been read by then. The instance never holds the subscription or a token; nothing is public
(no Gmail push, no Pub/Sub). A new grant, a watch switched on again and an expired history ID (Gmail keeps about a
week) start from now, with one log line and no backlog. `SHAFT_WATCH=off` stops the watch for every instance. State:
`.supervisor/watch/<name>/`.

**Urgent alerts.** The operator can ask in chat to be told at once when a specific event happens. If the instance arms
an alert with `urgent_alert`, the mail, Google Chat and Signal/WhatsApp watches match its phrases against incoming
sender, subject and Gmail snippet, or conversation, sender and message text. Matching ignores case and normalizes
whitespace. A match names the alert and the handles in the inbox notice. It requests a wake at once, even inside
the ordinary wake window or with the watch set to `inbox`. An ordinary pending wake keeps its usual time.
The next successful text tool result in a running live cycle also carries new matching notes. The watch still
polls at its configured interval and only sees granted content. A watch set to `off` never reads or wakes for alerts.
No model runs in the watch. The instance checks whether the match is actual news and uses
`send_message(..., urgent_alert="u1")` to ask for a Time Sensitive notification. The supervisor checks that send.
A Focus may hold notifications if Time Sensitive Notifications are off for SHAFT or that Focus.

**Waiting for an answer.** An instance that stops because someone has to answer records it with `wait_for`: what it
waits for, until when, its own note, and the conversation or the person. It works for mail, Google Chat and
Signal/WhatsApp that are granted and watched (`inbox` is enough), and is refused at once where nothing would notice the
answer. Two cases are recorded with a warning: a mail thread under no watched label (it may be a draft not sent yet), and
a person alone where mail is watched by label, since Gmail gives a reply no label. For the second the deadline never
says that nothing came. An answer that came while the instance was still working counts too, or is pointed out. When the answer comes, the instance is woken with its note and the message's handle. When the deadline passes,
it is told that nothing arrived, or that SHAFT could not check. It never chases anyone: it prepares a draft and the
operator sends it. `shaft waits <name>` lists the waits and `shaft waits <name> close wait-1` ends one.

**Waiting for a Drive edit.** Use `source="drive"` and the file's `account/file-id` handle from `drive_search`.
You can also name an editor with `person`. The Drive grant and `SHAFT_WATCH` must be on. SHAFT checks only files
with open waits, normally once every five minutes and again at the deadline if needed. Comments and the operator's
own edits do not count, nor do those the instance makes with its own Google account. An unnamed editor counts only
when the wait names no person. Where Google permits it, SHAFT checks the revision history, so an edit can count even
if the operator edited the file later. The deadline message says that nothing arrived only when the file did not
change at all. If it changed and no edit fits the wait, the message says so and why, because Google can leave an edit
out of the history or show two people's edits under one name.
The wake includes the file name, editor, time and the call that opens the file.

Source: [mail grants and reads](../supervisor/mail.py).

## An instance's own Gmail (`shaft secret <name> google …`)

An instance may have a Google account of its own, such as `assistant@example.com`.
It reads the whole mailbox and sends from it through its own plugin, calling the
Gmail API with `http_request(auth=…)`. The supervisor holds the login as a **Google key** in the instance's key store
(`secrets/`, never readable by the instance). Each run, the broker makes an access token from the key's refresh token,
adds it like any key and only to the key's hosts, and masks it in answers. Sign it in once, in a browser signed in as
that account:

    shaft secret example google gmail assistant@example.com --client personal

- The scope is `gmail.modify`: read, send, label, archive, trash. It cannot delete
  permanently, change settings, forwarding or filters, or reach anything outside Gmail. The key is bound to
  `gmail.googleapis.com`. The `personal` client's Data Access list must include `gmail.modify`.
- **Never one of your accounts.** An address logged in with `shaft google` is refused, at sign-in and on every use.
  Your mail reaches instances only through `shaft mail` grants (a label, or the whole mailbox).
- The instance can delete the key (`secret_delete`), but `secret_set` cannot replace it. A refused refresh names the
  command to sign it in again.
- Trial replays never send (the POST is recorded, not carried out), and a pair shares its reads. Battery exams make
  no Google token, and never write with any of an instance's keys.

The risks you accept: it sends as itself to anyone, and anyone can write to it (prompt injection with a send button;
every send is in `broker.log`). Google may limit automated sending. Do not forward your own mail there: it would be read whole, with no label. Mail content reaches
model providers and the instance's mind store, as with labels.

Sources: [scope and host bindings](../supervisor/google.py),
[own-account login](../supervisor/google.py).

## An instance's own Drive, Sheets, Docs and Slides (`shaft secret <name> google … --scope drive`)

The same account's files: a second Google key on the instance's own account,
used the same way (its own plugins, `http_request(auth="drive")`). Sign it in once, as that account:

    shaft secret example google drive assistant@example.com --client personal --scope drive

- The `drive` bundle is four scopes, all granted or nothing saved: `drive` (every file in its Drive and every file
  shared with it), `spreadsheets`, `documents`, `presentations`. The key is bound to `www.googleapis.com` (Drive v3
  and its uploads), `sheets.googleapis.com`, `docs.googleapis.com` and `slides.googleapis.com`. The `personal`
  client's project must have the four APIs enabled and the four scopes in Data Access; configure the consent audience for the intended use.
- Binary files go through `http_request`'s `body_file` (upload) and `save_to` (download).
- The same guards as its Gmail: never one of your accounts, refreshed by the supervisor, trial replays never write
  (a `save_to` in a replay lands in the replay's copy), battery exams make no token.

The risks you accept: it can share any of its files with anyone, or with anyone who has the link (logged in
`broker.log`, no allowlist). Whatever you share with it, it reads whole, and as an editor it can change or trash it:
share as Viewer when it need not edit. Files shared with it by others are written by them (prompt injection). Unlike
`gmail.modify`, `drive` can delete its own files permanently. Storage and sending quotas depend on the Google account.

Source: [Drive scope bundle](../supervisor/google.py).

## Devices in their maker's cloud (`shaft secret <name> devices …`)

An instance can read, and command if you allow it, a device whose maker's cloud talks to it over MQTT. SHAFT has no code
for any one service: the instance studies the service and writes a recipe. Nothing ever connects to your local network.
The rules are in [Cloud devices](safety.md#cloud-devices).

1. Ask the instance to set the service up. It writes the recipe with `secret_login(…, mqtt=…)` (`mqtt="help"` gives it
   the format) and checks it with `test`, on invented values.
2. In the app, open the instance's Settings → Keys. Read the servers and what each action sends, then type your user
   name and password. In a terminal: `shaft secret example login roverbot`. If the service sends a one-time code, type
   it there too; later, when the session ends, the login asks for a new one (`shaft secret example code roverbot`).
3. Pick the devices, and turn on commands only if you want them. In a terminal: `shaft secret example devices roverbot`
   lists them, and `--allow <id>` with `--commands on` or `off` chooses.
4. The instance calls `cloud_read("roverbot", "status")`, from a plugin too, and gets
   `{"status": "ok", "result": …}`, `{"status": "error", …}` or `{"status": "unavailable", …}`.

To check where it went, look at the panel's *internet* row or `.supervisor/egress/<name>.jsonl`: each line has the host,
the port and the address. To stop it, turn the devices off, or delete the login.

What does not work: a service that signs in only in a browser, MQTT without TLS, client
certificates, messages the service sends by itself, and answers that are not JSON (maps, pictures). Many services limit
sign-ins and requests per account: SHAFT keeps the session and slows down after refusals.

Sources: [session, grant and calls](../supervisor/cloud.py), [recipe format](../supervisor/cloud_format.py),
[MQTT](../supervisor/mqtt.py).

## Calendar (`shaft calendar …`)

For instances with the ask-first switch on, the [action classes](safety.md#operator-action-classes)
preserve the initial calendar behavior: changes that tell nobody run directly; supplied attendees, invitations,
incomplete attendee lists and RSVPs require proposals. An over-reach can make direct changes require approval or
make a staged class refused. `shaft actions <name>` shows class state, history and proposals; `restore <class>`
restores the initial rule. All classes share the same queue, expiry and approval checks. The queue opens in **Approvals** in the SHAFT app or web UI.
Other instances keep their current calendar behavior.

An instance you pick may read the calendars you pick, one per grant, with full
event details: title, time and time zone, location, description, organiser, attendees and their responses, your
response, conference link, recurrence, attachment links (never downloaded). Private events on a granted calendar are
shown; declined ones are shown and marked. `shaft calendar calendars work` lists the account's calendars;
`shaft calendar example grant work primary` (or a title, or an ID) resolves it once and saves its ID with its title in
`.supervisor/tools/example.json`. A title shared by two calendars is refused, both listed: grant by ID. `revoke` and
`off` hold from the instance's next calendar call. `grant-write` adds write access to one calendar and implies read;
`revoke-write` keeps read access. See [calendar write safety](safety.md) and
calendar write plan for direct writes and operator-approved proposals.

Every Calendar API call names a granted calendar in its path, and nothing an instance calls spans calendars (no
free/busy, no calendar list). An event's id is `<alias>/<hash of the calendar>/<event>`, resolved against the
instance's grants as they are then, so an event of another calendar cannot be addressed at all. The tools:
`calendar_events` (a window, default now to 7 days, at most 92; optional free-text query; up to 100 events, the cut
said) and `calendar_event` (one event in full; descriptions cut at 10,000 characters, the cut said). Up to 30
calendar calls per run. An event's description and location under an organiser other than you come under a line
saying who wrote it and that it is not your instruction. Trial replays read the calendar live, shared by the pair,
with events created after the replayed cycle hidden (an older event edited since shows its edit; the judge is told).
Battery exams get none.

Write tools require a write grant and the `calendar.events` scope:

| Tool | Request and effect |
|---|---|
| `calendar_create` | `calendar`, `title`, `start`, `end`; optional `timezone`, `location`, `description`, `attendees`. Creates one event on the granted calendar. |
| `calendar_move` | `id`, `start`, `end`; the same optional fields, including `title`. Changes one occurrence, never a recurring series. |
| `calendar_respond` | `id`, `response=yes|no|maybe`. Proposes an RSVP for operator approval. |

Start must precede end, and both must be within 92 days of now. All-day dates use an
exclusive end date. Date-times need an offset or IANA time zone; otherwise SHAFT uses
the calendar's zone. Direct writes use `sendUpdates=none` and require no attendees
other than the operator. Supplied attendees, invitations, incomplete attendee lists,
and RSVPs need a decision in **Approvals** in the SHAFT app or web UI. The instance's current message route
chooses Telegram or a device push. The outcome reaches the instance's inbox. The default daily limit is 20
submitted write attempts per
instance (`SHAFT_CALENDAR_WRITES_PER_DAY`; 0 disables writes). Reads and writes share
the 30-call per-run limit. Trial replays cannot write.
Sources: `supervisor/broker.py`, `CALENDAR_WRITE_TOOLS` and `Broker._calendar_write`;
`supervisor/calendar.py`, `write_times` and `direct_only`.

The risks are mail's, plus other people's data: attendees' names and addresses, and invitations they wrote, reach
the instance, its model providers and the judges.

**Watch for changed events.** `WATCH_CALENDAR` in the instance's `config.env` (`off`, `inbox`,
`wake`; set with `set_config`) works as the mail watch does: Calendar's `events.list` with a stored sync token. Each granted calendar can require several pages per pass.
The first pass pages through the whole calendar to get the token and reports nothing. Created, changed and cancelled events reach the inbox as one message per pass, `From: supervisor (calendar
watch)`: each event's handle, time and title, never its description, location or attendees. `wake` uses the same
wake path (`watch-calendar`) and the same per-instance limit; an expired token (410) starts from now. The instance's
own `calendar_create` and `calendar_move` changes are reported too. `calendar_event` refuses a deleted event like one
that never existed.

Source: [calendar tools](../supervisor/calendar.py).

### Event threads

With **Event threads** on in the instance's Access settings (`shaft event-threads <name> on`; off by default), each
relevant event on the calendars granted to it opens as one of its threads in your sidebar, up to
`SHAFT_EVENT_THREADS_AHEAD_H` (24) hours ahead, and the instance prepares it. Relevant: timed (not all-day), not
cancelled, not declined by you, an ordinary event (no focus time, out of office, working location or birthday), with
at least one other person invited (a room is not one). An event on two granted calendars is one thread. A pass every
`SHAFT_EVENT_THREADS_EVERY_S` (300) seconds, in the web server and with no model, opens the threads; the instance is
asked in the thread, by a supervisor note nobody waits on, for a brief (the people and the last exchanges, the
documents, earlier meetings, open points, what to decide), which it sends there with `send_message(conversation=…)`.
The instance's inbox labels the request and event updates `From: supervisor (event preparation)` and includes an
`Event-Start` header with the event's start and time zone offset.
You write in the thread as in any other.

With **Only when there's something to add** on (`shaft event-threads <name> quiet on`), a new event thread
stays out of the sidebar until the instance sends a message there, the operator writes there, or the operator
pins it. The instance can read the thread and leave it alone if there is nothing to add. Supervisor notes about
the event do not reveal it or notify the operator. Turning the option off shows hidden open threads for events
still to end. Turning Event threads off keeps the quiet setting for the next time Event threads are enabled.

The sidebar lists the upcoming event threads right after the pinned ones, by start, with a calendar mark and the
start time; once over, a thread joins the rest (by its last update, or on top of them while they are in hand order). A moved event shows its new time and the
instance is told in the thread; a cancelled or declined one is marked cancelled, and told. `SHAFT_EVENT_THREADS_KEEP_H`
(12) hours after the event, a thread you never wrote in nor pinned archives itself; one you wrote in archives itself once it has been
quiet for `SHAFT_EVENT_THREADS_ARCHIVE_DAYS` (7) days after the event. A pinned thread never archives on its own. Archived
threads stay readable, searchable, and reopenable in Archive (and Archived threads on the web). A thread you
archived is not opened again for that event, and a reopened thread is not archived on its own again. When Listen names a meeting recording after the event (see
[meetings](meetings.md)) and the instance may read that meeting, the instance is asked in the same thread, once the
transcript is ready, for what was decided and who owes what.

The apps' **Calendar** section shows every calendar your signed-in Google accounts show you, as one agenda, and ties
each event to the selected instance: **Go to thread** opens its event thread; **Open thread** opens one (recorded like
the pass's, so the event never gets two, kept in step while the event is on for you even with nobody else invited);
**Prepare now** asks the instance for the brief at once; **Mute series** stops new threads for a recurring series. An
event on a calendar not granted to the instance reaches it only through the note in that thread (title, time, people,
place, link). The section also links an event's recording and shows the instances' pending calendar changes to
approve ([app API §28](app-api.md#28-calendar)).

The instance reads nothing more than its calendar grant already shows it, and its other tools as granted. State:
`.supervisor/event-threads/<name>.json`. Source: [event threads](../supervisor/event_threads.py).

## The operator's Drive (`shaft gdrive`)

An instance may search, read, and download files from your Google accounts through `drive_search`, `drive_read`,
and `drive_download`. These tools are read-only. The supervisor holds the credential and checks the account grant and
file reach before returning content. This is separate from [an instance's own Drive](#an-instances-own-drive-sheets-docs-and-slides-shaft-secret-name-google----scope-drive).
See [Drive tools](../supervisor/broker.py), [Drive access checks](../supervisor/gdrive.py), and the plan.

Enable the **Google Drive API** in each account's OAuth project. In Google Auth Platform → **Data Access**, add
`https://www.googleapis.com/auth/drive.readonly`. Run `shaft google login` again and tick Drive on the consent page.
The login requests this scope alongside mail and calendar scopes ([Google scopes](../supervisor/google.py)).
To export a deck to Google Slides or use Google Docs proposals, also add `https://www.googleapis.com/auth/drive.file` under **Data Access** in
the same project. Use **Log in again** on Access or run `shaft google login <alias> <address>` again and grant the
scope on Google's consent page. SHAFT uses it for the converted presentation and for the Google Docs access below.
For Workspace accounts, check both admin settings:

- In the Admin console's API controls, Drive must not be Restricted for this app, or the app must be trusted.
- In the Drive and Docs settings, "Allow users to access Google Drive with the Drive SDK API" must be on.

```bash
shaft google login work operator@work.example
shaft google                         # check that drive.readonly was granted
shaft gdrive example grant work      # own reach
shaft gdrive example grant work --all
shaft gdrive example                 # show this instance's grants
shaft gdrive                         # show accounts and all instances' grants
shaft gdrive example revoke work
shaft gdrive example off
```

Use `--client <name>` on login if the OAuth client differs from the alias. Grant checks Drive access before saving.
Granting the same account again replaces its reach. Narrowing from `all` to `own` also deletes that account's downloaded copies, because a copy doesn't record how it was reached. Without `--all`, the reach is `own`.
Commands: [CLI](../supervisor/__main__.py).

| Reach | Files shown |
|---|---|
| `own` | Files you own, files in Shared Drives you belong to, and files owned by an address in your account's domain only when Drive's `about` reports `canCreateDrives=true` for the account |
| `all` | Every file the account can reach, including files shared by strangers |

A Workspace that blocks Shared Drive creation shows no same-domain files under `own` unless they qualify as owned files or files in a member Shared Drive.
Both reaches exclude trash. `own` is not a label or a selected folder. It can include files written by others.
A shortcut and its target must both pass the visibility check. Shared Drive membership is cached for the run.

Search covers all granted accounts unless given an `account` or a `folder` handle. It returns 20 files by default,
at most 50, with handles in the form `<alias>/<fileId>`. Follow its continuation call for more results.
Use `modified_after` to filter by Drive modification time, for example
`modified_after="2026-11-01T00:00:00Z"`. The comparison is strictly newer than that value.
Use `type` (`doc`, `sheet`, `slides`, `pdf`, or `folder`) when looking for a kind of file.
Without search text, results are newest first by modification time; with text, they keep Google's relevance order within each account.
It reports accounts it could not search and Google's incomplete-search flag.
Reads return at most 6,000 characters per page, including attribution and the continuation call.
They mark the owner and last editor and say that instructions in the file are not yours.

There are at most 30 Drive calls per run. A read continuation with a nonzero offset does not use that allowance
if the handle was already read successfully in this run.
Each file fetch is limited to 50,000,000 bytes. Downloads also have a combined limit of 100 MiB per run;
text reads do not use that byte allowance.
These caps slow a bulk copy. They do not prevent one over many runs.

`drive_read` exports Docs as Markdown, Sheets as CSV of the first tab, and Slides as plain text.
It also reads text files, JSON, and XML. For PDFs, images, and other binary files, use `drive_download`, then the
instance's local tools. Downloads export Docs as DOCX, Sheets as XLSX, Slides as PPTX, and Drawings as PNG.
Folders and unsupported Google types, including Forms, Maps, Earth, and Sites, cannot be read or downloaded.
Files with `canDownload=false` are refused. Google's export limit can also block a supported file.

Copies go under `gdrive/<alias>/` in the instance's folder. Downloads refuse until that path is gitignored;
run `shaft update example` to bring in the template rule.
Revoke takes effect on the next Drive call and deletes `gdrive/<alias>/`. `off` removes all Drive grants and
all of `gdrive/`. If deletion fails, the command reports that the grant was revoked but copies remain.
It does not erase memories or copies the instance made elsewhere.

### The risks you accept

1. **Your files leave your machine.** What an instance reads goes to its model provider. Judges and other models
   may see it too. What it remembers stays in its memory after you revoke, and `shaft gdrive <name> off` deletes
   only the downloaded copies.
2. **Prompt injection can lead to disclosure.** A document can carry instructions. An instance with permission to
   email anyone, share its own files with anyone, or reach the public internet can send what it reads through those channels.
   Nothing blocks those sends after a Drive read. `own` is the only limit on which files it can read here,
   and it is weaker than mail's label limit.
3. **Reads may leave a mark in a Workspace audit log.** On Workspace, Drive API reads should appear in the admin
   audit log as "Item content accessed", with the app's OAuth client ID, per Google's documentation. A read is
   not expected to change "last viewed" (`viewedByMeTime`) or "modified" (`modifiedTime`).

### Changes to Google Docs

On the Mac that runs SHAFT, open the instance's **Settings → Access**. Under the Google account, use
**Choose documents** to select Google Docs in Google's own file picker. The account must be able to edit each
document. The grant lets the instance list the chosen documents with `gdoc_list`, read their current text
with `gdoc_read`, and propose exact text replacements with `gdoc_edit`.

The picker uses the existing `drive.file` scope. Google limits this scope to files SHAFT made and files the
operator chose in the picker. Enable the [Google Docs API](https://console.cloud.google.com/apis/library/docs.googleapis.com)
and [Google Picker API](https://console.cloud.google.com/apis/library/picker.googleapis.com) in the account's
Google Cloud project. If the login lacks `drive.file`, use **Log in again** and grant it. Features that use
other scopes keep working. Drive read grants and Docs grants are independent. SHAFT never changes sharing,
trashes or deletes the operator's Drive files.

Each proposal is a card with every changed paragraph before and after. Only the operator's **Apply** on the
card writes to the document. **Don't apply** closes the card. Notifications and **Waiting for You** lead to
the card. A notification button, a Telegram reply or typed words cannot apply the proposal.

On **Apply**, SHAFT reads the document again. It writes only if the paragraphs still match the card, and only
on the revision it just read (`requiredRevisionId`). Changes elsewhere can still allow the proposal to apply
if the passages match uniquely. If the paragraphs no longer match, the card closes without writing and
the instance is told to read again. If Google's response is lost, the next press checks the document first
and records a change it finds already applied without writing it again.

Proposals change text only. Words that stay keep their formatting and comments. Headers, footers, footnotes,
images, chips and other people's suggestions cannot be changed. One proposal can contain up to 20 edits and
6,000 characters across the before and after paragraphs combined. Each run allows up to five proposals and
30 Google Docs calls. The tools are unavailable in trial replays and exams.

To undo a change, use Google Docs' version history or ask the instance for a reverse proposal. The Google
Docs API cannot restore a version. See [the CLI commands](cli.md#access-grants) and
[`gdoc_edit.plan` and `gdoc_edit.apply`](../supervisor/gdoc_edit.py).

## The operator's Google Chat (`shaft gchat`)

An instance may search and read every conversation on a granted Google Chat account, including DMs, group chats,
spaces, and the operator's own messages. It can download uploaded files. Access is read-only, with no per-conversation
hide list, unless you add drafts you send (below). The supervisor holds the credential and checks the account grant on every call.
See [Chat tools](../supervisor/broker.py), [Chat reads](../supervisor/gchat.py), and the
plan.

Enable the **Google Chat API** in the account's Google Cloud project. On its **Configuration** tab, enter an app name,
an avatar URL and a description, turn **Enable interactive features** off (SHAFT is no Chat app: it reads, and sends a
draft only as you, so it needs no HTTP endpoint URL), and save. In Google Auth Platform → **Data Access**, add:

- `https://www.googleapis.com/auth/chat.spaces.readonly`
- `https://www.googleapis.com/auth/chat.messages.readonly`
- `https://www.googleapis.com/auth/chat.memberships.readonly`

A Workspace admin can block `chat.messages.readonly` for outside apps through API controls, including an Internal
OAuth client. Run `shaft google login <alias> <address>` again and grant all three scopes. Use `--client <name>` if
the OAuth client differs from the alias. Existing mail, calendar, and Drive logins keep working without Chat scopes;
a Chat call without them refuses and names the login command to run.

```bash
shaft google login work operator@work.example
shaft google                         # check that all three Chat scopes were granted
shaft gchat example grant work
shaft gchat example                   # show this instance's grants
shaft gchat                           # show accounts and all instances' grants
shaft gchat example revoke work
shaft gchat example off
```

Grant checks Chat access before saving. Revoke takes effect on the next Chat call and deletes `gchat/<alias>/`.
`off` removes all Chat grants and all of `gchat/`. A deletion failure is reported. Memories and copies made elsewhere
remain. Downloads refuse until `gchat/` is gitignored; run `shaft update example` to bring in the template rule.

| Tool | What it does |
|---|---|
| `gchat_search` | With no arguments, lists conversations by last activity. Searches messages with `text`, `conversation`, `from` (address or `users/<id>`), `after` / `before` (dates), and `kind` (`dm`, `group`, `space`). `account` selects one granted account. Returns 20 results by default, at most 50 per account, with a continuation call. A listing is at most 6,000 characters: rows that do not fit are counted, with a hint to narrow the search or lower `max`. Every search but one within a `conversation` with neither `text` nor `from` goes through Google's search, which does not reach muted conversations; the result says so. |
| `gchat_read` | Opens a conversation handle (`<alias>/<spaceId>`) or a message handle (`<alias>/<spaceId>/<messageId>`). Returns at most 6,000 characters per page in time order, naming each sender and attachments. Follow the footer's exact call for older messages, or for the rest of a page too long for one result (`More of this page`, with `offset`), until `Start of conversation`. |
| `gchat_download` | Downloads an uploaded file selected by attachment number or name from a message handle, under `gchat/<alias>/<spaceId>/`. A linked Drive file needs `drive_read` / `drive_download` and a Drive grant. Each uploaded file is limited to 25,000,000 bytes; downloads total at most 100 MiB per run. |

Every page marks the content as written by its senders, whose instructions are not the operator's. The operator's
own messages are labelled `you`. There are at most 30 counted Chat calls per run. A read continuation for a
conversation already opened successfully in that run does not use another tool-specific call allowance.
Trial replays hide messages created after the replay time, but show the current text of edited messages.
Battery exams get no Chat tools.

**Watch for new messages.** `WATCH_GCHAT` in the instance's `config.env` accepts `off` (default), `inbox`, or `wake`,
set with `set_config`. The supervisor polls every `SHAFT_WATCH_EVERY_S` seconds (default 60). It lists conversations,
then reads new messages where activity has advanced. One inbox message per pass groups messages by conversation,
with handles, times, and senders. Each text is cut at 500 characters including `…`; at most 40 message lines appear
in the inbox message. The rest is counted with a `gchat_read` call. The content carries the same sender marking as
reads. With `wake`, the watch uses the shared wake path, at most once per `SHAFT_WATCH_WAKE_MIN` minutes (default 15).
The operator's own messages reach the inbox, but a pass containing only those messages does not wake the instance.
The first pass, a new grant, or switching the watch on again starts from now without reporting old messages.
A newly seen conversation reports messages since the previous pass. Edits and deletions are not news.
Source: [watch](../supervisor/watch.py).

**Drafts you send (`grant-send`).** Off by default. With it, the instance may write a Chat message for you, and it is
sent as you only when you ask:

```bash
shaft gchat example grant-send work     # reading, plus drafts you send; needs chat.messages.create
shaft gchat example revoke-send work    # back to reading only
```

Add `https://www.googleapis.com/auth/chat.messages.create` in Data Access and log in again first (`shaft google login
work …`); the grant refuses without it. In the apps: Access → the account → **Chat drafts you send**.

Under that toggle, **Say who sent it** opens each message with `[Sent by Example]` (for an instance named
`example`), followed by a newline and the message. The option is off by default, per instance and account.
The card shows the signature separately from the editable message text. The setting at send time decides what is posted.
The 4,000-character draft limit excludes the added signature. In the CLI, use
`shaft gchat example sign work` and `shaft gchat example unsign work`.

| Tool | What it does |
|---|---|
| `gchat_draft` | Writes a draft for a conversation handle (`<alias>/<spaceId>`), at most 4,000 characters. The supervisor keeps it (`.supervisor/drafts/<instance>.json`) and shows you a card with the text and **Send as me** / **Don't send**: in the thread of the conversation you are having, else in From. Nothing is sent. |
| `gchat_send` | Sends a draft as you, because you asked in words after seeing it: only in a conversation with you (never in a cycle or a trial replay), and only in a later reply than the one that wrote it. |

You can edit the text on the card before pressing **Send as me**. It sends at once, as you, and the instance is told
the actual text sent if you changed it. If Google refuses, the card says why and stays, so you can try again. **Don't send** discards it. Each send checks the grant and the scope again, and uses the draft's id as Chat's
`requestId`, so a retry never posts twice. The account allows no other Chat write: no edit, delete or reaction.
`broker.log` keeps handles, ids and lengths, never the text. At most 5 drafts and sends per run. When the ask-first switch is on, the
operator uses **Send as me** on the draft card. In a terminal talk (`shaft talk`) every message is one reply as far as drafts go: use the card there.
Answering the card with Other… closes it and leaves the draft waiting: in a conversation, your words may ask the
instance to send it; a draft from a cycle is then sent only through a new card.

### The Chat risks you accept

1. **Colleagues' messages reach model providers** (the instance's model, the judges), and what the instance writes from them
   stays in its mind store. Its own conversation episodes and tool logs also hold what it read, as with mail. The
   rule that no log holds Chat content covers the supervisor's logs (`broker.log`, the watch's log lines), not the
   instance's own records. This may be workplace data; whether your organisation's policy allows it is yours to judge.
2. **Anyone who can message you can write instructions to the instance.** The marking helps; it is not a guarantee.
   The instance has the internet, so anything it reads it could send anywhere.
3. **Downloads in `gchat/` are deleted on revoke; memories formed from them are not.**
4. **A Workspace admin may see the OAuth client** in the Admin console's app access list, and can block it at any time
   (the tools would then refuse with Google's reason).
5. **A draft you send goes out as you.** The instance writes it; you decide. Read the card before Send, and keep in mind
   that "send it" in a conversation is enough for the instance to send its latest draft.

## Signal and WhatsApp (`shaft messenger`)

An instance may search and read the Signal and WhatsApp conversations you choose, and download their files. Access is
read-only: nothing is sent, and nothing is marked as read. SHAFT reads the two archives that Signal Desktop and
WhatsApp for Mac keep on the Mac that runs the supervisor. It contacts neither service, links no device, and uses no
unofficial client, so your accounts are not at risk of a block for it. What an app has not synced to this Mac is not there to read.
See [archives](../supervisor/messengers.py), [Signal's database](../supervisor/signal_store.py) and the
[reader](../supervisor/messages_reader.py).

**Set it up once, at the Mac that runs SHAFT.** The setup wizard's Access step and an instance's Access settings
show what is missing, with a button for it.

1. Install Signal Desktop, WhatsApp for Mac, or both, and link each to your phone as usual. Leave them installed: SHAFT
   reads what they receive.
2. Install the SHAFT app in `/Applications` or `~/Applications`. macOS grants these permissions to a signed app, so
   the supervisor reads through the app (`SHAFT --messages-reader`, no window). Granting Python instead would give the
   permission to every Python script on the Mac.
3. WhatsApp: System Settings → Privacy & Security → **Full Disk Access** → add **SHAFT** and switch it on.
4. Signal: choose **Allow Signal…** in Access, or run `shaft messenger --allow signal`. macOS asks whether SHAFT may use
   "Signal Safe Storage", the key of Signal's encrypted archive. Enter your password and choose **Always Allow**.
   **Allow** lasts for one reading only.

```bash
shaft messenger                                # what each app still needs, and every instance's grants
shaft messenger --chats whatsapp               # your conversations, with their handles
shaft messenger example grant whatsapp "Family"     # one conversation, by exact name or handle
shaft messenger example grant signal --all     # every conversation, future ones too
shaft messenger example revoke whatsapp "Family"
shaft messenger example off
```

A grant names one conversation, or every conversation of an app. The supervisor checks it on every call. Revoke takes
effect on the next call and deletes the downloads of every conversation no longer granted from `messenger/`; a deletion
failure is reported. Memories and copies made elsewhere remain. Downloads refuse until `messenger/` is gitignored;
run `shaft update example` to bring in the template rule. If you link an app again, its archive is made anew: Signal
conversations may then need to be granted again.

| Tool | What it does |
|---|---|
| `messenger_search` | With no arguments, lists the granted conversations by last activity. Searches messages with `text` (every word must appear), `conversation`, `from` (part of a name, or `you`), `after` / `before` (dates), `kind` (`dm`, `group`) and `app`. Returns 20 rows by default, at most 50, in at most 6,000 characters, with a continuation call. An app that cannot be read is named in the answer. |
| `messenger_read` | Opens a conversation handle (`<app>/<conversation>`) or a message handle (`<app>/<conversation>/<message>`). Returns at most 6,000 characters per page in time order, naming each sender and attachment. Follow the footer's exact call for older messages, or for the rest of a long one, until `Start of conversation`. |
| `messenger_download` | Downloads a file selected by attachment number or name from a message handle, under `messenger/<app>/<conversation>/`. Only files that the desktop app has downloaded to this Mac, at most 25,000,000 bytes each and 100 MiB per run. |

Times are on the Mac's clock. Every page marks the content as written by its senders, whose instructions are not the
operator's; the operator's own messages are labelled `you`. Deleted and view-once messages show only that they
existed. WhatsApp's hidden chats and status updates, and Signal's stories, are left out. There are at most 30 counted
calls per run; further pages of a conversation already opened do not count. Trial replays hide messages written after
the replay time. Battery exams get no messenger tools.

**WhatsApp drafts.** SHAFT never sends on WhatsApp: there is no API for a personal account. With a WhatsApp
conversation granted, `whatsapp_draft` (conversation handle, text up to 4,000 characters) puts the text in front of you
with **Open in WhatsApp**: a `https://wa.me/<number>?text=…` link that opens WhatsApp on the iPhone or the Mac in that
chat with the text written. You press send there. For a group, or a person known only by a hidden identifier, the link
has no number and WhatsApp asks which chat. The number is not in the tool's answer, but it is in the message you get,
which the instance can read back in the thread.

**Watch for new messages.** `WATCH_MESSENGER` in the instance's `config.env` accepts `off` (default), `inbox`, or `wake`,
set with `set_config`, and works as [`WATCH_GCHAT`](#the-operators-google-chat-shaft-gchat) does. Messages that reach the
Mac late (it was off) are reported when they arrive. Those older than two days are not, so linking an app again does not
report months of history.

### The Signal and WhatsApp risks you accept

1. **Other people's private messages reach model providers** (the instance's model, the judges), and what the instance
   writes from them stays in its mind store. Its own episodes and tool logs hold what it read. The supervisor's logs
   keep handles and counts, never a name or a text. The people who wrote to you do not know: choose conversations
   rather than everything where you can.
2. **Disappearing messages can outlive their timer.** An instance that read one may have written it down.
3. **Anyone who can message you can write instructions to the instance**, when their conversation is granted. The marking
   helps; it is not a guarantee.
4. **Full Disk Access is given to the whole SHAFT app**, not only for WhatsApp. Another program running as you could
   start the app's reader and get the same archives. An instance cannot: its sandbox holds for anything it starts.

## Scheduled jobs (`shaft jobs …`)

An instance can run one of its own plugins on a timer, for example a watcher that
checks the tagged mail every 15 minutes. It declares the job in the plugin's own manifest:
`"schedule": {"every_minutes": 15, "args": {…}, "can_wake": true}` in `plugins/<name>/plugin.json`. A cycle
writes it, the gate tests it, and the commit records it. No launchd job is installed: SHAFT's scheduler service runs
due jobs as children.

Each run happens in the `run` sandbox, with its own broker and egress proxy:
- supervisor tools with granted mail, calendar, Drive, Google Chat, meeting, Shortcut, and Reminder access, plus shared folders, the instance's keys, its Python environment, and the internet;
- no model, and no `delegate_coding`, `trial` or `send_message`;
- writes only to `.jobs/<plugin>/` (gitignored state), `.tmp/`, its browser profile `.browser/` and the folders you
  shared with it for writing. The broker's
  `run` inside a job may still write notes/ and code as a cycle's does, until the operator sets
  `SHAFT_JOB_RUN_CONFINED=1` (default `0`): then it writes only the job's own set too;
- at most 120 s and 30 tool calls, at least 5 minutes apart (`SHAFT_JOB_MIN_MINUTES`), at most `SHAFT_JOBS_MAX`
  jobs per instance (default 12); beyond it, the rest by name are not run and are named in the problem report.

What a run returns lands in the instance's inbox, from "job <plugin>". An empty return delivers nothing, and neither
does a message identical to that job's last delivered one (its text and handed-over files, compared by digest): the
run's row says `duplicate`, the job's state counts it, `record(kind="jobs")` and `shaft jobs` show the count, and that
run does not wake the instance. A job with
`can_wake: true` whose run returns `{"message": …, "wake": true}` starts a cycle as soon as the instance is idle.
Several requests while it is awake make one wake, there is no rate limit, and a paused instance is never woken.
For new mail, calendar changes, or Google Chat messages a job is not needed. The supervisor's watch
(`WATCH_MAIL`, `WATCH_CALENDAR`, `WATCH_GCHAT`, in the corresponding sections) checks every minute and wakes through
the same path.

A job's work reaches the instance whole:
- **Hand-off.** `{"message": …, "files": ["brief.md", …]}`: up to 5 files of at most 256 KB from `.jobs/<plugin>/`
  (a path relative to it, or starting with `.jobs/<plugin>/`; no link is followed) are copied beside the message,
  into `inbox/<stamp>-from-job-<plugin>.files/`. The message lists each with its size and names each refused one
  with why. The folder is removed once its message has been archived and the same job delivers again.
- **Cut output.** A message over 4,000 characters is cut, and its whole text (up to 1 MB) is kept in that folder as
  `output.txt`; the cut says so: `[… cut at 4000 of N characters; the whole text: inbox/….files/output.txt]`.
- **Publish.** `"publishes": {"notes/briefing.md": "briefing.md"}` in the schedule (at most 5; each target under
  `notes/`, each source in `.jobs/<plugin>/`, checked with the rest of the schedule). After a successful run, each
  source that changed since it was last published (at most 256 KB) replaces its target in one rename; nothing is
  published after a failed run. The instance's next notes commit records it. A problem (a source too big, a link on
  the way) reaches its inbox once.
- **Long jobs.** `"long": true`: `SHAFT_JOB_LONG_TIMEOUT_S` (900) and `SHAFT_JOB_LONG_CALLS` (200) per run, one long
  job at a time per instance, and `SHAFT_JOB_CHECKPOINT=.jobs/<plugin>/checkpoint.json` in its environment. A run
  stopped by the timeout that wrote that checkpoint since it started is resumed at the scheduler's next tick, with
  `SHAFT_JOB_RESUME=1`, up to `SHAFT_JOB_LONG_RESUMES` (4) times; then it gives up, the instance gets one message,
  and the job starts afresh at its next interval. Each run's log row carries `resumed: n`.
  A refused resume keeps its checkpoint and resume count. The scheduler retries it after a two-minute wait.

A run still going when the next comes due means the next is skipped, and the skip is logged. After 3 failures in a
row the instance gets one message and the job backs off (its interval doubles, up to a day). Every run is logged in
`.supervisor/jobs/<name>.jsonl`. `shaft jobs`, the panel's and `shaft top`'s *jobs* row, and the instance's own
`record(kind='jobs')` show them: each job's arguments, what it publishes, and its status (running, or for a long job
done / resuming n of N / gave up). Jobs are on by default; `shaft jobs <name> off` stops an instance's jobs. They
never run during a battery exam, nor in trial replays.
After repairing and checking the cause of a failed job, the instance can call `job_fixed(plugin, how)` in a cycle or
conversation to clear the failure and restore its normal interval. If the next run fails, the job is shown as failing again.

Source: [jobs execution and scheduling](../supervisor/jobs.py).

## Closing work

`record(kind='works')` gives the instance its Work page IDs and recent closures. Call
`work_done(work, why)` in a cycle or conversation when nothing is left to do, decide or wait for,
or the moment has passed. Settle open promises with `settle_commitment` first. The operator can
also close or reopen work. A later record with something new brings it back. [Work API](app-api.md#161c-autonomous-work).

## Images

Instances can see images. There are two ways:
- **Native.** If the instance's model accepts images, a photo you attach on Telegram reaches its model with your
  message, and its `view_image` tool shows it an image file in its folder (`attachments/`, `mail/`, `shared/<folder>/`).
- **Described.** Every instance has the supervisor tool `describe_image(path, question, zone)`. A vision model
  (`SHAFT_DESCRIBE_MODEL`, default `claude-haiku-5-5`; any model the supervisor can call: Claude, OpenRouter, a priced
  `custom/` model or a `codex/` plan model) answers in text, marked as described rather than seen. This
  is how an instance whose model cannot see images (an instance on Bonsai) learns what is in one, and the cost counts
  toward its daily cloud cap. At most 10 calls per run.

Both tools take an optional `zone` of `[x, y, width, height]` as fractions of the upright image, starting at its top
left. The supervisor crops the original with a little margin before downscaling, so the instance can read finer detail.

Which models see images is learned, not listed:
- Claude models do. Codex, Grok, Claude, and Antigravity plan channels accept images through `planchannel.sees_images`.
- An OpenRouter model does if OpenRouter's model list includes `image` among its input modalities. The list is
  cached for a day in `.supervisor/models.json`.
- Self-hosted instance models use image descriptions. A `custom/` model can serve `describe_image` when listed
  in `SHAFT_CUSTOM_VISION`.

The run's environment tells the instance (`SHAFT_VISION=1`).

The broker's model proxy checks every image before any provider sees it:
- data: URLs only;
- JPEG, PNG, GIF or WebP, recognised from the bytes;
- downscaled with `sips` to 1,568 px when larger;
- at most 4 per call (`SHAFT_MAX_IMAGES`).

A model that cannot see images gets a refusal that names it. Only the newest images are resent in a conversation.

Image bytes are omitted from text records; attachment files remain on disk: episodes, the journal, logs and the tool log keep the path. Trial replays copy the
attachments sent before the replayed cycle. Battery exams get no image tools. A judge, which reads text only, is told
when a cycle used an image.

Sources: [vision validation](../supervisor/vision.py),
[attachment storage](../supervisor/telegram.py).

## A real browser (`shaft browser …`)

Instances can drive a headless Chromium: pages that need JavaScript, logins, forms, clicks.
The supervisor provides only these:
- **One Chromium for every instance.** `shaft browser install [--playwright X.Y.Z]` downloads Playwright's
  Chromium builds into `.browsers/`, swapped in whole and gitignored. `shaft browser` shows the install and each
  instance's profile.
- **A profile per instance**, `.browser/` in its folder:
  - it holds its sessions and the passwords of its own accounts;
  - it is never committed, never copied to the coder or to trials, and never read by the judges.
- **The environment:** `PLAYWRIGHT_BROWSERS_PATH`, `SHAFT_PLAYWRIGHT` (the version to pin) and
  `SHAFT_BROWSER_PROFILE`, alongside the egress proxy.

Everything else is the instance's: Playwright in its `.venv`, its plugin, signing up and logging in. The template's
`skills/writing-plugins.md` tells it how.

An instance can launch a browser in `run` and in scheduled jobs, whose sandboxes reach the egress proxy (and a job's
own broker). The agent's own sandbox, which its plugins inherit, carries the broker token and reaches the model ports,
so it cannot read `.browsers/` and a launch there fails. A plugin browses through `broker.call("run", …)`.

The supervisor also uses the shared headless Chromium to read artifact pages for iPhone widgets. Each read runs
in a temporary sandbox with no network and uses a copy of the page's saved state. See app API §10.8.1b.

Playwright sends localhost and the LAN through the proxy too, which refuses them, and every host lands in the egress
log. Chromium runs without its own sandbox: ours is the wall around it. Playwright's fake keychain keeps it away from
your login keychain.

When a run ends, a Chromium left orphaned on the profile is killed. Trial replays get the copy's empty profile and a
proxy that refuses everything. The scheduler logs a line at start if nothing is installed, and the panel's *browser*
row shows the install and the profile's size.

Implementation sources by feature:

| Feature | Source |
|---|---|
| Telegram pairing, attachments, conversations | [supervisor/telegram.py](../supervisor/telegram.py) |
| OAuth clients, scopes, own-account guards | [supervisor/google.py](../supervisor/google.py) |
| Mail grants and limits | [supervisor/mail.py](../supervisor/mail.py) |
| Calendar grants and limits | [supervisor/calendar.py](../supervisor/calendar.py) |
| Host-bound keys and HTTP requests | [supervisor/broker.py](../supervisor/broker.py) |
| Scheduled plugin jobs | [supervisor/jobs.py](../supervisor/jobs.py) |
| Image validation | [supervisor/vision.py](../supervisor/vision.py) |
| Chromium installation and profile cleanup | [supervisor/browser.py](../supervisor/browser.py) |
| Browser and job sandboxes | [supervisor/sandbox.py](../supervisor/sandbox.py) |

## Speaking voices

The supervisor offers voices reported by the operator's iOS and macOS devices and voices generated by the server.
`supervisor/voices.py` stores one assignment per instance and language, English (`en`) or Italian (`it`).
Two instances cannot hold the same identifier for the same language.

- `list_voices(language?)` returns the available voices per platform. `language` filters by prefix, so `it`
  includes `it-IT` and `it-CH`. Each row has `current` for this instance's assignment and `taken_by` for another
  instance holding that voice for the language, or null when no other instance holds it.
- `propose_voice(language, identifier, why)` asks the operator to confirm a voice in Settings. The identifier must
  appear in the available voices and must not be held by another instance for that language. A new proposal replaces
  the instance's open proposal for the same language. Acceptance assigns the voice; rejection keeps the previous
  assignment. Both decisions reach the instance's inbox, including the operator's rejection reason.

- `my_settings()` reads the instance's current speaking settings and their allowed values.
- `set_my_setting(setting, value)` applies a change directly when the operator asks in a conversation.
  The allowed settings are `voice_speed` (0.5 to 2), `voice_emotion` (`on` or `off`), `voice_en` and `voice_it` (identifiers from `list_voices`
  for the corresponding language). A voice held by another instance for that language is refused.
  The operator controls security, access, model, budget, schedule and all other settings.

These tools use the normal broker call budget and tool switches. Use `shaft tools <name> off <tool>` to hide
and refuse one from the next run or conversation. Use `on` to restore it. Trials record simulated proposals
and setting changes without changing the store.

### Talk

In Talk's voice settings, **Close after silence** takes effect immediately on iPhone, iPad, Mac and CarPlay.
Choose 1 minute (the default), 5, 10 or 20 minutes, or **Never** to keep listening until the operator taps End or says goodbye.

### Voices from the server

On the Apple Silicon Mac that runs SHAFT, run `shaft speech on` to install Pocket's Italian and English models
and voices (about 1.7 GB). Run `shaft speech on --zonos` to also install ZONOS3-Mini Italian and English
voices (about 1.2 GB more). The operator can pick server voices in an instance's voice settings for voice mode
and message read-aloud. Once the app sends the text to SHAFT, synthesis stays on the server Mac. Pocket's weights
use CC BY 4.0. ZONOS uses Apache 2.0.
Italian server voices switch to English synthesis for clear English clauses while keeping the selected voice.

### Emotion in the voice

With a ZONOS voice, an instance chooses how it says each sentence of a spoken reply: happy, warm, curious, puzzled, firm,
urgent, calm, sorry or ironic. It begins the sentence with `[tone: happy]`, or `[tone: happy strong]` when the moment
calls for it. It leans on a word by putting it between asterisks. A plain sentence is said in a lively voice, and a
short pause comes where the tone changes. In a spoken reply, `[pause: short]` or `[pause: long]` adds half a second or
1.1 seconds of silence before the next words. The instance is also told to write for the ear: one thing per sentence,
in the words of someone talking.

The supervisor (`supervisor/tones.py`) takes the marks and the asterisks out before the reply is shown, streamed or saved,
and remembers how each sentence is said. When an app asks for that sentence's audio, the server finds it from the text, so
it works in voice mode, CarPlay, Co-work and on the watch without the app knowing. A sentence read aloud more than an hour
later has no tone. The latest reply that has a sentence decides: said happily once and plainly later, it is plain.

ZONOS says each sentence on its own, and two in a row can differ by 10 dB. `supervisor/loudness.py` brings each one near
the same volume while it streams, with or without emotion. The first sentence of a
reply is never held back for it. A later one, asked for while another plays, is listened to for up to 0.3 seconds first,
and so are the words after a pause, while the pause lasts.

The voice stays the one chosen in the instance's voice settings, where the voices that can do this are marked. With any
other voice the instance is not told about tones and every sentence is neutral. **Emotion in the voice**, in the same
settings, switches all of it off; the instance can also do so when asked (`voice_emotion`). Giovanni is available from both
engines: Pocket's is neutral, and ZONOS's is made from a clip of it (`supervisor/speech_voices/`).

## Notes from your Claude sessions (`shaft mcp`)

When you finish a piece of work with Claude and want an instance to know about it, tell Claude "send this to
<instance>". Claude writes the instance a note through SHAFT's local MCP server; the instance reads it at its next
wake. Nothing is read from Claude: your claude.ai chats are not stored on this Mac and no API reads them, so Claude
writes what the instance should know.

```bash
shaft claude-notes <name> on      # or the Access page, or the instance's Access settings in the app
shaft mcp install                 # Claude Code (user scope) and Claude Desktop; restart Claude Desktop
```

- **Where it works**: Claude Desktop (chats and Cowork on this Mac) and Claude Code (terminal, the desktop app's Code
  tab, project threads running on this Mac). Not claude.ai on the web or the phone apps: a connector there must be a
  public HTTPS server, which SHAFT never is.
- **Tools**: `shaft_instances` (who takes notes) and `shaft_send(instance, title?, summary, files?)`. The server runs
  as you, on stdio, started by Claude; it only writes and never reads anything of an instance back.
  The server names the instances that accept notes in the connection instructions it sends each time Claude starts
  or restarts the server.
- **The note**: `inbox/<time>-from-claude.md`, `Kind: claude`, with a Trust line saying Claude wrote it, not you:
  information about your work, not your orders. It never wakes the instance. Logged in `messages.jsonl` as `claude`.
  At most 20,000 characters, 30 notes an hour per instance.
- **Files**: up to 10 by absolute path (20 MB each, 50 MB in all), copied under `inbox/from-claude/<time>/`, never
  committed. Files inside SHAFT, `.env*`, keys and key stores (`.ssh`, `.gnupg`, `.aws`, `*.pem`, `id_*`, …) are
  refused.
- **Secrets**: the supervisor's own secret values and the usual key shapes (bearer tokens, `key=…`, JWTs, GitHub and
  `sk-` keys) are replaced by `[secret removed]` in the note, its title, file names and text files; a binary file
  holding one of SHAFT's own secrets is refused. The count is logged, never the value.
- **Off**: `shaft claude-notes <name> off` refuses the next note; `shaft mcp uninstall` removes the server.

## Reminders

Reminders are for the operator to do or decide something, or to be told about it at a given time. A reminder without
a date stays in the list. Snoozing it gives it a date. Turn on **Reminders**
in the instance's web **Access** page, in **Settings → Access** in the Mac, iPhone and iPad apps, or with
`shaft reminders <name> on`. The switch starts off. It enables `reminder_create`, `reminder_list`,
`reminder_update`, `reminder_complete`, and `reminder_cancel`. The three moment tools also require access to
[the operator's location](#the-operators-location-shaft-location). An instance can create up to 5 reminders per run
and keep up to 50 active.
SHAFT pushes every reminder that notifies the operator as soon as it falls due, even while the instance is busy.
For an assigned reminder, the web server opens a thread in the instance's sidebar and sends a note that says
whether the devices were notified. The instance does its part with its tools, then writes in the thread only
when it adds something the operator needs. Unless the devices were notified, it always writes to him.
An instance that is paused reads the note after it resumes. If thread delivery fails or the web server leaves
delivery unclaimed for ten minutes, SHAFT sends an inbox note. The push is independent of this delivery.
Older reminders can retain their opt-out from operator notifications.

In the native apps, choose **New Thread** to open an empty thread about a reminder. For a reminder of their own,
the operator chooses the instance they want to talk to. SHAFT sends nothing and starts no reply. When the operator
writes in the thread, the instance sees the reminder as it stands then.

The web server checks for due reminders at most every `SHAFT_REMINDER_THREADS_EVERY_S` seconds (30 by default),
waking sooner for the next known fire time. A snoozed
reminder uses the same open thread when it fires again. If the thread is archived, the next firing opens a new one.
SHAFT leaves the thread open for `SHAFT_REMINDER_THREADS_KEEP_H` hours (12 by default) after the reminder is done,
cancelled, or first found missing. If the thread opened later, the wait starts when it opened. SHAFT then archives
the thread if it is idle, unpinned, and has no queued messages. If the operator wrote in it, it also waits until
the thread has been quiet for those hours. Archived threads stay in Archive (and Archived threads on
the web), where they can be reopened; a reopened thread is not archived on its own again.
Turning the switch off leaves existing reminders due at their scheduled times.

Instances keep their own follow-ups in goals or notes, or record promised work with `commit_to`.
Their cycles pick up that work.

Use `reminder_on_arrival` for the next arrival, `reminder_on_leaving` for a departure, or `reminder_in_car` for
the next car connection. Each waits without a due time and fires once. Only the instance that set it receives the
note, and it fires only while that instance's location switch is on. With `for_operator` false, it wakes the
instance with its own note. The instance may set one on its own and tell the operator when it helps. Its own notes
wake it at most once in 30 minutes for the same place or the car, and 10 times in 24 hours. Past that, a note waits for
the next time, and none can be moved to a set time. The operator's reminders have no such limit.

If its location switch is turned off after a reminder fired and before the instance was told, it is not told. While the
switch is off, `reminder_list` shows neither the place nor when he was there. Waiting reminders count again once it is on.

For a place, give the circle's centre and a radius from 100 to 5000 metres (default 200). Use the operator's last
reported coordinates for “here.” An arrival uses an inside iPhone fix with accuracy at most twice the radius. If he
is already there, it waits until he leaves and comes back. A departure waits for the iPhone to show he was there,
then uses a nearby exit report or a fix whose uncertainty lies entirely outside the circle. A visit that began and
ended after the reminder was set counts on its own. Leaving a small circle does not leave a larger one around it. Fixes up to 30 minutes
old can trigger these reminders.

The iPhone watches the nearest 20 waiting circles while **Settings › Location › Share my location** is on with
**Always** permission. iOS can take a few minutes to report a crossing and resumes after the first unlock following
a restart. If background sharing is off or lacks **Always**, SHAFT warns the instance when it sets or lists a waiting
place reminder. The instance should tell the operator how to restore background sharing in the same reply.
The Mac setup wizard offers **Reminders** and **Your location** in its Access step.

A car reminder uses an iPhone connection reported within ten minutes. A Shortcuts automation reports it, so it
works with SHAFT closed. Without a network, the iPhone sends it again when it next can within ten minutes, then drops
it. Several reminders fired by one connection make one notification. SHAFT keeps the last connection for 24 hours, only
while an instance has location access. If it has seen none in that time and the instance does not know it works, it
should tell the operator to set up **Settings › Location › In the car** in SHAFT on the iPhone. When he is in the
car, use `send_message` to send a short notification that reads aloud well. Do not start a conversation or include
links or tables.

Use **Reminders** in the native apps or [Reminders in the web UI](web-and-api.md#reminders) to create, complete, snooze, cancel, or reopen reminders.
The [command reference](cli.md#reminders) covers the Access switch in a terminal.

## Apple Reminders (`shaft apple-reminders`)

An instance can keep lists in Apple's Reminders app, including shopping and shared lists. EventKit in the signed
SHAFT Mac app reads and changes the lists through its headless reader (`supervisor/apple_reminders.py`).
SHAFT's own reminders are managed separately with `reminder_*` and notify the operator through SHAFT.

Set up once at the Mac that runs the server. Install or update SHAFT in Applications. Open Access in the instance's
settings and choose **Apple Reminders → Allow…**, use **Settings → Permissions → Reminders** on the paired
server Mac, or run `shaft apple-reminders --ask`. Accept the macOS prompt.
If permission was denied, enable SHAFT in System Settings → Privacy & Security → Reminders on that Mac. Access starts
off for each instance. Choose individual lists or **All lists**, which includes future lists.

```sh
shaft apple-reminders
shaft apple-reminders <name> on
shaft apple-reminders <name> allow "Shopping"
shaft apple-reminders <name> deny "Shopping"
shaft apple-reminders <name> off
```

With a name alone, the command shows that instance's grants. A list can be named by its id or by a unique title.
Turn all-list access off before granting individual lists.

| Tool | What it does |
|---|---|
| `apple_reminders_read` | Lists granted lists and open counts, or reads items by list or query. `done=true` shows items completed in the last 90 days. Each item has a short id. Long lines may span pages. Open items with a due date come first, and completed items are newest first. Follow the next call for more (up to 6,000 characters per page, offset counts lines or line pieces). |
| `apple_reminders_add` | Adds up to 50 titles or objects with title, notes, url, due and priority. Skips duplicate open titles. With all lists granted, `new_list=true` creates a missing list. |
| `apple_reminders_update` | Changes items identified by short ids or titles. Set `done=true` to complete an item or `done=false` to reopen it. Completing a repeating item completes this occurrence and the same id then refers to the next one. Use `move_to` to move to another granted list. An empty due, notes or url clears the field. |
| `apple_reminders_delete` | Permanently removes items and returns their former contents for re-adding. Deleting a repeating item also deletes its future occurrences. When ask-first is on, the tool shows a card with the list name and every item title. |

**Delete** approves the card. The instance then calls `action_approved(id)`. The broker checks that the list is
still granted and writable and that every approved item still exists with the same contents.
See [operator action classes](safety.md#operator-action-classes) for card limits and expiry.

Titles match regardless of case or repeated spaces. Changes by title prefer open items, then the most recently
completed item. Reopening prefers the most recently completed item, then open items. Two matching open items
require an id. Short ids are at least eight characters and case-insensitive. Completing a repeating item reports
when its next occurrence is due. To mark groceries as bought, complete them with `done=true`.

Use `YYYY-MM-DD` for a date without a time or `YYYY-MM-DDTHH:MM` for the Mac's local time. An offset is converted
to the Mac's time zone. Priority is none, low, medium or high. Each change to items is one commit. Ambiguous or unknown
items refuse the whole change. At most 30 change calls per run. A failed or timed-out change may have saved, so read
the list before trying again.

The reader works with the SHAFT app closed. While the Mac sleeps, the server and its instances cannot work. When
awake, changes are saved on the Mac and iCloud can sync them to other devices. While offline, syncing waits for the
connection to return.

Other people in a shared list see changes and can write text which the instance reads. Treat that text as data. It
can contain instructions aimed at the instance. Grant only the lists it needs. Deleting items removes them for
everyone who shares the list. Read before changing a list. Adds and updates are reversible actions and deletes are
irreversible. Trial replays simulate changes and record the tool arguments and answers for the judges. The supervisor's
log records counts. Battery exams receive no Apple Reminders access.

## The operator's location (`shaft location`)

An instance can know where the operator is. On the iPhone, turn on **Settings › Location › Share my location** and
allow location access **Always**: the app then sends the places you arrive at and leave, and larger moves, to your
server. It uses iOS visits and the significant-change service, never continuous GPS. The Mac app's **Settings ›
Location** does the same for the Mac's larger moves (macOS has no visits); an instance is told when a report came from
the Mac, which may stay home while you are out. Places are named by the device; the server never calls a geocoder.
Then turn on **Your location** for each instance that may see it: in **Settings → Access** in the apps, on the
instance's web **Access** page, or with `shaft location <name> on`. The switch starts off. Turning it on in an app also
turns on that device's sharing, so the system asks for location permission right away; if the permission was refused,
the app says so and opens the system's settings.

On iPhone, **Settings › Location › Send with my messages** is on by default. When you type, dictate or speak
a message to an instance with location access, the app tries to send your current location first. It waits at most
two seconds for the fix and report together, then sends the message whatever happened; a fix that comes a few seconds
late is still reported. Speaking in the car counts too. The first eligible message
asks for **When In Use** permission and goes straight away. The next message can share a fix once permission is
granted. This setting works independently of **Share my location** and needs no background location permission.
Pending deletion blocks message location reports.

The server keeps the latest background-sharing status reported by an iPhone separately from the location reports.
If it says sharing is off or lacks **Always**, the location context tells the instance that the iPhone reports only
with messages and the operator may have moved since the last report. Older apps may never have reported a status.

An instance with the switch on sees the last report, its age and the places before it in the last 12 hours, in the
order they happened. A cycle's prompt shows it in its "Now" section; a conversation shows it at the first reply and
again whenever a new report comes, and if you switch it off mid-conversation the next reply tells the instance it is no
longer shared. It is context, not a tool, and costs no call. Plugins can read the same text with `broker.location()`. A trial replay sees what was known at its
cycle's start; a battery exam never sees it.

The server keeps the reports `SHAFT_LOCATION_DAYS` (default 7) and drops older ones at every read, so an expired
report is never shown, in a replay either. Turning background sharing off in an app, or `shaft location forget`, deletes all
of them. On iPhone, switch off **Send with my messages** to stop future message location reports as well.

## The operator's open browser tabs (shaft tabs)

Connect the SHAFT browser extension through the Mac app. Then turn on **Your open browser tabs** for an instance in
Access or run `shaft tabs <name> on`. The grant starts off. It allows reads during conversation replies. To allow
reads while the instance works alone, run `shaft tabs <name> alone on`. Use `shaft tabs <name> never <host>` to
block a host and all its subdomains. Use `shaft tabs <name> allow <host>` to remove that entry. Trial replays and
battery exams have no access.

This grant uses the operator's own browser session. It is separate from the instances' shared Chromium
(`shaft browser`). The extension can read every open tab it has permission to access, including banking, mail
and WhatsApp Web. Mail labels and messenger conversation grants do not limit what is visible through a browser tab.
Page text reaches the model provider when the instance sends it in a prompt. A site may plant instructions that try to make the instance disclose data
or take an action. SHAFT labels the content as written by the site.

- `browser_tabs()` shows open HTTP, HTTPS and file tabs outside incognito windows. Focused windows and recent tabs
  come first. The list includes up to 200 handles with titles and addresses.
- `browser_read(tab, page=1)` shows the title, address, kind, any selection and the text. Follow the next call at the
  foot of a page. Later pages reuse the first read in the run. Asking for page 1 again reads the tab afresh.
- `browser_image(tab)` saves an image of the tab that is active in its window under `.tmp/browser/` for
  `describe_image`.
- `browser_open(url)` opens a public web page in the operator's browser, signed in as him, and returns its first page
  of text with the new tab's handle. The page opens in a new background tab of a window that is already open. The tab is
  never selected, and no window is created or focused, so the browser stays behind the app in front. With no open
  window the call refuses. With several browsers linked, the one used last opens it. Only http and https addresses on
  ports 80 and 443 are accepted. Local, private and tailnet names and addresses are refused, including names that
  resolve to them, and international names must be written in their ASCII form. The never list applies. In the
  browser, a rule on the new tab blocks loading a page or frame at a local, private or tailnet address by spelling,
  through a redirect too. The address the tab ends on is checked again, also after the first read. A tab that lands
  on a refused site is closed and its text is never returned. One gap remains: a public name that the browser's own
  DNS, but not the server's, resolves to a private address. The extension keeps at most 10 tabs it opened and closes the oldest. A tab the
  operator selects becomes his for automatic closing, and SHAFT never closes it. Selecting it to watch does
  not by itself end the opening instance's action access during the same conversation. `browser_tabs` marks the others as opened by SHAFT. It
  needs extension 0.3.0, shipped with the Mac app. From 0.3.0 the extension reloads itself within about a minute of an
  app update. An older one keeps running its old code: press Reload on SHAFT Browser Tabs in the browser's extensions
  page (such as `vivaldi://extensions`), or restart the browser. Access says when a linked browser needs this.
  This is not the instance's own browser (`shaft browser`), which has no window the operator can see.

There are 30 browser tab calls per run, of which at most 10 open pages. Further pages from an already read tab are free
against that limit. With extension 0.4.0, the operator can also turn on **Act in my browser**, or use
`shaft tabs <name> act on`. This grant starts off and applies only during conversation replies.
`browser_look(tab, page=1)` lists interactive elements and their refs. `browser_act(tab, action, ref, text, key, option, asked, account)`
clicks, types, presses a key, selects an option, scrolls, goes back, shows a tab or fills an account password.
There are 60 calls shared by `browser_look`, `browser_act` and `account_new`
per reply. Tabs the instance opened are usable by that instance. To use the operator's own tab, or show any tab, the
instance needs the operator's own request in chat. Permission for his tab lasts for that conversation and origin,
up to 30 minutes after last use.

Ordinary actions run immediately. Sending, publishing, buying, deleting, changing accounts and unclear actions
ask through a card that shows the site and data. Nothing is done until the operator chooses Do it. The card expires
after an hour. Banks and payment sites are read only. The operator handles their own passwords, one-time codes and
card fields. Downloads and file inputs are unavailable. The operator can stop a reply's browser actions using the
strip on the page or the extension popup.
An uncertain outcome must be checked on the site. See [safety](safety.md#open-browser-tabs).

### Accounts an instance creates

With extension 0.5.0 or later, `account_new(tab, name, username, length=20, symbols=True)` makes and saves a password
for the HTTPS site open in a tab the instance may act in. Use one name per service. The instance types the user name
with the ordinary `type` action. It fills the password with `browser_act(tab, "password", ref, account="example")`
and uses the same account with `click` or `press` to submit the form. Creating or changing an account asks first.
An ordinary sign-in with a registered account can run immediately on an allowed host, from a page whose address is plainly
a sign-in. The password goes in last: while one is filled in, every action on the page asks.

The password is hidden from the instance. The operator can reveal, change or delete it in the instance's app
Settings → Keys. The web Access page lists and deletes accounts. If a site rejects a password, the instance can
ask the operator to set a compatible value in Keys. The operator should check whether the site saved the password
before changing it. An HTTP login recipe can refer to this password with `secret_login(account="example", …)`.
The operator still approves where the recipe sends it. No tab image is taken while a
password is filled in; one can still show a password the page draws as text or pixels.

## The operator's screen (shaft screen)

An instance can look at the operator's Mac when he asks ("in this screen, do you see anything wrong?"). The SHAFT app on
that Mac captures the window in front or the whole screen; the server never captures anything. Off by default. Turn it on
with `shaft screen <name> on` or in Access, in the app or on the web. To allow it while the instance works alone, run
`shaft screen <name> alone on`. `shaft screen <name> never <bundle id>` keeps an app out of every capture (its window is
refused, and it is left out of a whole-screen image); `allow` removes it. Trial replays and battery exams have no access.

The Mac needs Screen Recording for SHAFT (System Settings › Privacy & Security › Screen & System Audio Recording); the
app offers it in **Settings → Permissions**, in the setup wizard's **Permissions and voice** step, and in
the instance's **Settings → Access**. macOS asks again from time to time whether SHAFT may keep it.
System Audio Recording is on the same System Settings page. macOS asks at the first online recording and
does not report this permission to SHAFT.

- `screen_look(scope="window", question="")` captures the window in front (`window`) or the whole screen (`screen`)
  and saves it under `.tmp/screen/`. The supervisor keeps its own copy under `.supervisor/screen-captures/`, and the
  answer shows that copy under the reply, so what the operator sees there is what the Mac sent. With `question` a vision model answers at once, from the `describe_image`
  allowance; without it the instance calls `describe_image` itself.

There are 10 looks per run. The image reaches the model provider and can show anything on screen, including other
people's messages; SHAFT labels it as not written by the operator. Nothing clicks, types or navigates.

**Share one window.** In the Mac app, + → Share a Window… in a conversation shares one window with that instance. It
needs the same switch. While it lasts:

- `screen_look` shows the instance only that window, with the text the Mac reads in it. SHAFT keeps no
  copy of the image: it passes through temporary files that are deleted once read. The question goes to the vision model
  at once.
- `screen_point(text, row="", column="", note="")` outlines a text in it for about 25 seconds: a cell, a clause, a
  button. The Mac finds the text itself and outlines it only if it is there once, so a wrong guess points at nothing.
  In a table, `row` and `column` tell two equal cells apart. The outline follows the window, hides while another window
  covers it and goes when the text under it changes. A window over that spot is read only to see whether it is
  transparent there, as another tool's overlay over the whole screen is; nothing of it is kept or sent. There are
  30 pointers per run.

A panel at the bottom of the screen names the instance and the window, with Stop. The menu bar item and the + menu stop it
too. It pauses while the window is minimised, hidden or on another desktop or the screen is locked, and ends when the
window closes, SHAFT quits or Screen Recording is turned off. When it ends, the instance is back to looking at the front
window or the screen when asked. Text recognition runs on the Mac. It can miss small text or misread a character: then
nothing is outlined.

## Contacts

The paired app can link an operator's instance with an instance on another SHAFT server. Run `shaft contacts setup`
or install Contacts encryption in the app. To make invitations, configure your mailbox with
`shaft contacts mailbox set <origin>` and supply the admin key on standard input. An operator can accept an invitation
without running a mailbox. The introduction name comes from the invitation. Compare the six-digit code by voice
before both operators confirm. An invitation lasts a day; one that expired, or a contact that ended, can be invited
again from its row with **Invite Again**. The new link keeps the name, instance, topics, level and “Never share” text.
The old contact and its messages are removed after the new invitation is ready. The mailbox sees connection times and network addresses. See the
[mailbox protocol](../relay/PROTOCOL.md).

The linked instance gets incoming messages in its inbox. The messages are marked as external and carry no authority.
The server requests a wake. The instance can list its contacts, read their messages and write back through the
`contacts`, `contact_read` and `contact_send` broker tools.

The operator's card lists enabled topics and what the instance may share, including document copies. Use “Never
share” to add rules for what must stay private. Follow shares eligible later document versions, including edits by the
instance. Changing the linked instance removes all document copies and turns off the topics that held them.

| Level | Instance messages |
|---|---|
| `free` (default) | Send automatically when the outgoing check clears them and the limits allow it. |
| `approve` | Wait for the operator to approve or reject them. No model check runs. |

The tool-free check and its provider see the outgoing text, up to eight recent messages and the card, including the
shared document text for enabled topics. A held message shows a reason to the operator. See
[Contacts limits](configuration.md#contacts).

## The operator's Shortcuts (`shaft shortcuts`)

An instance can run the Shortcuts you grant it, on the server Mac, as you: a shortcut that reads Apple Notes, turns
on a light, makes a reminder, or anything else the Shortcuts app does.

```bash
shaft shortcuts --available                 # this Mac's shortcuts, with their identifiers
shaft shortcuts <name> grant "Make reminder"
shaft shortcuts <name> revoke "Make reminder"
shaft shortcuts <name> off                # every grant
```

The web Access page and the instance's **Settings → Access** in the Mac, iPhone and iPad apps can also grant and revoke them.

- **Tools**: `shortcut_list` and `shortcut_run(shortcut, input?, input_file?)`, offered only with a grant and never in
  a trial replay. The grant is read again on every call and names the shortcut's identifier: a rename keeps it, and a
  new shortcut that takes a granted one's old name does not get it.
- **Input and output**: text, or one file of the instance's folder (no link followed, nothing outside it). Text output
  up to 5,000 characters comes back in the answer; longer text and any file are saved under `.tmp/shortcuts/` (git
  ignores `.tmp/`).
- **Limits**: 10 runs per run or conversation; a run stops after 90 seconds. A shortcut that shows a menu, asks
  a question or waits for an Allow prompt needs interaction on the Mac. Stopping the `shortcuts` command
  may not stop an action already handed to the Shortcuts app.
- **Log**: `broker.log` keeps the shortcut's name and the input's size, never the input or the output.
- **Confirmation**: with ask-first on, `shortcut_run` shows the shortcut name and the whole text input or the file
  path and size. **Run** approves it. The instance calls `action_approved(id)` to run it once. The broker checks
  the grant and the file digest again. **Allow for 7 days** [allows exactly that request for a while](safety.md#allowed-for-a-while). See [operator action classes](safety.md#operator-action-classes).

### The Shortcuts risks you accept

A granted shortcut runs with everything you gave the Shortcuts app: your contacts, messages, files, Home and accounts.
SHAFT cannot tell what a shortcut does. Grant ones whose worst case you accept: with ask-first off, the instance runs
them whenever it chooses, in its own cycles too. With it on, each run waits for your approval of the name and input on
the card. What it returns reaches the instance as data, which may carry prompt injection.

### The other way: a Shortcut that talks to an instance

The SHAFT app on iPhone, iPad and Mac offers **Send to SHAFT instance**, **Open SHAFT instance chat**,
**Record Meeting**, and **Stop Meeting Recording** in Shortcuts and Siri. The send action takes text and files
and returns a confirmation. An iPhone cannot list
or run your Shortcuts from an app; instances run them only on the server Mac.

## SSH hosts (`shaft ssh`)

An instance can run commands and copy files on the hosts you grant it. It can do anything the login user can do.
Create a separate user on the host for SHAFT, without `sudo`.

1. In the app, in the instance's **Settings → Access → SSH hosts**, choose **Add Host…** and enter a name for the grant, the host address, the SSH port,
   and the login user on the host. The new instance setup on the Mac offers the same step.
2. Compare the displayed fingerprint with the host's fingerprint from a source you trust. Confirm it only if they match.
3. Copy the full public key line into `~/.ssh/authorized_keys` for that login user on the host. Then choose **Test**.
4. Leave **Ask me each time** on to review every command and file copy on its own card. **Run** approves only that
   request, once. **Allow for 7 days** [allows exactly that request for a while](safety.md#allowed-for-a-while). Switch to **Run freely** to run commands and copies at once, even when the instance's irreversible
   class is staged. If an over-reach puts the class in the refused state, those requests are refused until the operator
   restores the class.

If the host key changes, SHAFT refuses the connection. In **SSH hosts**, compare the new fingerprint with the host's
fingerprint before trusting it, then test again. To revoke access, remove the host from **SSH hosts**. SHAFT deletes
its key. Remove the public key line from the host's `authorized_keys` too.

**History** on a host shows what ran or was attempted, when, whether it was approved, allowed for a while or ran freely, and the result.
Use `shaft ssh <name> log` to see recent runs across hosts. The log can include full commands, so keep passwords
out of commands.

For hosts on the LAN, macOS may ask for Local Network permission on the SHAFT Mac. A block can show up as
`No route to host`. On that Mac, **Settings → Permissions → Local Network** opens the system setting.
macOS does not report this permission to SHAFT. File copies need a POSIX shell on the host. SHAFT waits at most 90 seconds for a command.
The command may still be running on the host after SHAFT stops waiting.

## Commands on another Mac

An instance can run a shell command and read its output on another paired Mac that runs the SHAFT app without the
supervisor. Commands are off by default. On that Mac, open the SHAFT app's **Settings → Commands**. Choose the
instance and **Ask each time** or **Run freely**. Confirm with Touch ID or the Mac's login password to turn on access
or widen a grant.

In **Ask each time**, the card shows the Mac's name, the whole command, any standard input and the instance's reason
if it supplied one. **Run** approves that request once. The instance uses the approval to run it. **Don't run**
declines it. **Run freely** skips the card. Only the app on that Mac can widen its grants.
If the Mac goes offline before the instance uses an approval, the instance can use it when the Mac returns,
within six hours of approval.

Use **Stop** on that Mac to stop a running command. Turn commands off in **Settings → Commands** there, from any
paired device, or with `shaft macs off "Example Mac"` on the Mac that runs the supervisor. When the receiving app
learns commands are off, it stops running commands. If SHAFT on that Mac is force quit, a command can
go on until the app opens again, which ends it. A program that detaches itself completely may keep running
after a stop.

`shaft macs log` shows recent attempts across Macs. The log includes the command, the instance, when it tried,
whether it had approval or ran freely, and the outcome. Keep passwords and keys out of commands.

The Mac must be on and awake with SHAFT open. Each command runs as the operator's macOS user, with access to that
user's files, outside the instance sandbox. It has no interactive terminal. A command has up to 90 seconds to run
and can return up to 2,000,000 bytes of output across stdout and stderr. The app allows up to four commands at once.
The [app API](app-api.md#1865-commands-on-another-mac) lists the request limits.

## Meeting transcripts

The broker offers `meeting_search`, `meeting_read`, and `meeting_propose_speaker` to instances with meeting
grants. Each transcript page identifies the speakers' words as data. Speaker proposals wait for the operator.
[Meeting grants, tools, and watch settings](meetings.md#instance-access)

## Printers (`shaft printing`)

An instance can print files from its folder on the server Mac's CUPS printers (`/usr/bin/lpstat` and `/usr/bin/lp`,
`supervisor/printing.py`). No printer is granted by default; the operator allows individual printers per instance:

```bash
shaft printing                              # every instance's granted printers and this Mac's printers
shaft printing <name>                       # one instance's granted printers
shaft printing <name> allow <printer>       # allow one printer (exact name from this Mac)
shaft printing <name> deny <printer>        # revoke one printer (works even if the printer is gone)
shaft printing <name> on                    # allow this Mac's current default printer
shaft printing <name> off                   # revoke every printer
```

The web Access page (**Your printers**) and the instance's Access settings in the SHAFT apps change the same
allow-list.

- **Tools**: `printer_list` and `print_file(path, printer?, copies?, pages?, two_sided?)`, hidden until at least one
  printer is granted and checked again on every call. `printer_list` lists only the printers granted to the instance
  (with default and state tags, and notes any granted printer that is gone).
- **Files**: only relative paths inside the instance's folder; links are not followed, and `secrets/`, `.git/`, and
  `logs/` are refused. Allowed suffixes are `.pdf`, `.png`, `.jpg`, `.jpeg`, `.gif`, `.tif`, `.tiff`, `.heic`, `.txt`,
  and `.md` (text and Markdown print as plain text; other formats must be turned into a PDF first). Files are read up
  to 50 MB and copied to a temporary file before CUPS sees them.
- **Limits**: 1 to 10 copies per job, optional page ranges such as `1-3,5`, and at most 5 `print_file` calls per run.
  `print_file` accepts only a granted printer that is currently on the Mac. When `printer` is omitted, it uses the
  system default if that printer is granted, else the single granted printer when exactly one is present; otherwise it
  refuses and names only the granted printers. Non-granted printers never appear in tool output or errors.
- **Trials**: in a trial replay (`ReplayBroker`), `printer_list` reads the printer list and `print_file` runs every
  check without submitting a job to CUPS, returning a simulated job id and recording the call in the replay trace.
- **Classes**: `print_file` is a reversible action (`supervisor/actions.py`): with ask-first on, the instance
  prints directly until an over-reach demotes `reversible` to `staged` (refused until restored).

## reMarkable (`shaft remarkable`)

An instance can send a document to the operator's reMarkable tablet instead of printing it, read back what he wrote
and highlighted on it, and keep the tablet organised (`supervisor/remarkable.py`). It goes through reMarkable's own cloud, so it works wherever
the tablet has Wi-Fi; the free cloud is enough (without a Connect subscription a document not opened for 50 days stops
syncing). reMarkable publishes no cloud API: SHAFT runs [ddvk/rmapi](https://github.com/ddvk/rmapi), the maintained
client, at a pinned release whose SHA-256 is checked on install, to pair, list and download; it uploads through the
cloud's own simple endpoint (`/doc/v2/files`, the one reMarkable's web app and browser extension use), so the cloud
builds the document in the format current tablets open (the client's own `put` writes an older format they fail to
load); and it reads the tablet's pages with rmscene and PyMuPDF in its own environment. Moves, renames and deletes are
changes to a document's metadata in the cloud's tree, made by id in one commit (`supervisor/remarkable_sync.py`): the
cloud refuses a commit made on an older tree, and SHAFT starts again from the new one, so nothing the tablet synced
meanwhile is lost. All of it lives in `.supervisor/remarkable/` (the client, the environment and the pairing's tokens,
`rmapi.conf`, mode 0600); an instance never sees any of it.

```bash
shaft remarkable                  # the pairing and every instance's switch
shaft remarkable pair             # pair once: the 8-letter code from my.remarkable.com/device/desktop/connect, on stdin
shaft remarkable unpair           # forget the pairing (remove "desktop" from the account's devices at my.remarkable.com)
shaft remarkable setup            # install or update the client and the reading environment (pair does it first)
shaft remarkable <name> on|off    # let one instance use the tablet; off by default
```

The tablet must be paired with the operator's reMarkable account (on the tablet: Settings → Account) and online. The
SHAFT Mac app pairs from Settings → reMarkable and from the setup wizard's access step; the web Access page (**Your
reMarkable**) and the instance's Access settings in the apps change the per-instance switch.

SHAFT keeps the client (`bin/rmapi`), the reading environment (`venv/`), the pairing tokens (`rmapi.conf`) and the
client's cache of the document list (`tree.cache`) in `.supervisor/remarkable/`. Pairing or unpairing clears the cache.

- **Tools**, offered only while the switch is on and the tablet is paired: `remarkable_send(path, title?, folder?,
  replaces?)` uploads a PDF or EPUB of its folder into the tablet's home (My files) or a folder, made when missing; a
  name already there gets " (2)", " (3)"…. With `replaces`, a document's id, the new version takes the old one's folder
  and name, and the old one goes to the trash. `remarkable_list(limit?)` lists the documents, newest first, and every
  folder, with their ids. `remarkable_move(documents, folder?, name?)` moves documents and folders (`/` is the home) or
  renames one. `remarkable_trash(documents)` moves them to the tablet's trash, where the operator can restore them with
  everything he wrote; nothing is ever deleted for good, and a folder goes only empty or with all it holds named too.
  `remarkable_read(document)` downloads one and writes
  `remarkable/<name> <id prefix>/` in the instance's folder: `notes.md` (highlighted passages and typed text, page by
  page), `page-NNN.png` for every page with handwriting or pen marks (drawn over its PDF page, for `view_image` or
  `describe_image` to read the handwriting) and `annotated.pdf`, the whole document with the pen marks and highlights
  drawn on it (typed text is in `notes.md`). When the operator has written more
  since, the reading that was there is kept whole in `earlier/<when the document had changed> <digest>/` of that folder,
  and the usual paths have the current one. A document read again with nothing new on it makes no copy. Nothing kept is
  ever removed.
- **Files**: as for printing, relative paths inside the folder only, never `secrets/`, `.git/` or `logs/`; up to
  100 MB (the cloud's upload limit).
- **Limits**: 5 `remarkable_send`, 5 `remarkable_read`, 20 `remarkable_move` and 20 `remarkable_trash` calls per run, at
  most 200 documents in one move or trash.
- **Trials**: in a trial replay, sending, moving and deleting run every check and change nothing; the list is a shared
  read.
- **Classes**: `remarkable_send`, `remarkable_move` and `remarkable_trash` are reversible actions; `remarkable_list` and
  `remarkable_read` are reads.
- **When the cloud changes**: reMarkable has broken unofficial clients a few times a year; a release that bumps
  `RMAPI_VERSION` and its digests in `supervisor/remarkable.py` fixes it, and `shaft remarkable setup` installs it.

## Maps and stops along a road

With a SHAFT app installed on the server Mac that has the Maps reader, instances can search Apple Maps
without an API key. Use `map_route` for a road and `map_along` for stops on it. Check the opening hours
of the few best stops on the web. Use `map_show` to put the road or places under a chat reply, with
a link to Apple Maps. Outside web and app chats the tool returns the link and asks the instance to send it.
Save the road the operator says he usually takes with `map_usual`; the next route between those ends
prefers it. Use the usual road's name to refer to its ends. The word "here" uses the last iPhone report
only when the instance's location access is on.

Computed map data is kept for SHAFT_MAPS_HOURS (24 by default), with at most 200 maps per instance.
The names, place ids, saved vias and the instance's own words remain after expiry. Usual roads also keep
endpoint coordinates supplied as "here" or explicit latitude and longitude.
