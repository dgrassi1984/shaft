# Meetings

The supervisor stores each meeting under `.supervisor/meetings/<id>/`. Each folder has a `meeting.json` metadata
file, a `sidecar.json` file for recorder data, and either an `upload/` directory or assembled `audio.<ext>`.
The audio extension is `caf` (the apps), `m4a` (older Mac builds) or `wav`. Apple's IMA4 `.caf` carries an empty packet table that ffmpeg refuses; before decoding or cutting a clip, the server renames that chunk to `free` in place (lossless: constant-size packets need no table), so the file's bytes differ from the uploaded `sha256` by those four. A meeting without an account alias is unfiled.

The app creates a meeting in state `uploading` and sends numbered chunks of up to 2 MiB. Older uploads that
started with an 8 MiB chunk size keep that size when they resume. The server records the indices received so
the app can resume a partial upload. To finish, the app sends the expected size, SHA-256, and chunk count.
A mismatch leaves the chunks available for retry. A successful finish queues the meeting and removes the
chunk directory. See the [meeting API](app-api.md#20-meetings) for request and response details.

## Record on iPhone or iPad

Open **Meetings** from the conversation list on iPhone (it opens over the chat, **Back** returns to it) or the sidebar on
iPad (it shows where a chat does: the meetings beside the meeting open). Tell the people in the meeting
that you are recording, then tap **Record**. SHAFT records one channel from the microphone. iOS keeps
other apps' audio and phone call audio out of the recording. End voice mode before recording a meeting.

Start with SHAFT in the foreground. The microphone keeps recording when the screen locks or SHAFT
goes into the background. A phone call or Siri can pause the recording. The app tries again after one, two, then four
seconds, and every five seconds after that, for up to three hours. Returning to the app or getting permission from
the system to resume prompts an immediate attempt. SHAFT resumes in the same file when iOS allows it. It records
the gap's duration (`wall_seconds` in the sidecar), and the transcript shows where and for how long the audio paused.
If the microphone cannot resume, SHAFT keeps the partial recording. The reason appears in a notification in the
background and in a banner above the chat until Meetings is opened.
While recording, Meetings names the microphone in use. With a wired or USB microphone connected, tap the name to
change it, for that recording only. The recording goes on; if iOS stops it at the change, SHAFT keeps what was
recorded and says so. AirPods are not used for these recordings.
A compact capsule centered below the header in chats and Reminders shows **Recording**, a red mark, and the elapsed
time. While paused, it says **Paused** and the mark and time turn amber. Tap the status to open Meetings. The capsule
and the meeting's toolbar both have a **Stop** button. The Live Activity shows a red record mark and the elapsed
time on the Lock Screen and Dynamic Island. Tap **Stop** on the Lock Screen or in the expanded Dynamic Island.
The activity shows when recording is paused and briefly shows the reason if recording stops early.

Say "Record a meeting with SHAFT" or "Stop recording my meeting with SHAFT" to Siri, or use
**Record Meeting** and **Stop Meeting Recording** in Shortcuts or Control Center. On supported iPhones,
assign either control to the Action button. **Record Meeting** opens SHAFT before using the microphone.

The iPhone records IMA4 audio in a `.caf` file (24 kHz, about 0.7 MB a minute): if iOS ends SHAFT during a
recording, the file stays readable up to that moment and is sent at the next launch, marked as cut short.

Tap **Stop** to save the recording and send it to the paired SHAFT server over the tailnet. Meetings
shows upload progress and errors. With SHAFT open, the app sends the audio itself. The bar counts the parts the server
confirmed, and says so when the upload is interrupted. The upload goes on when you leave SHAFT or lock the iPhone, also
after iOS ends the app: SHAFT sends for the few seconds iOS gives it, then iOS sends the rest when it sees fit, which
can take from minutes to hours, and wakes SHAFT to finish the meeting. Opening SHAFT sends the rest at once.
If the server cannot be reached when you stop, or when the last audio has arrived, opening SHAFT sends or finishes the
meeting. Closing SHAFT in the app switcher stops an upload until you open it again. The app keeps a
confirmed recording on the device for seven days and prunes it on a later foreground pass.

## Record on Apple Watch

The first time you open SHAFT on the watch, it asks for the microphone. Tap **Record Meeting**. Tell the people in the
meeting that you are recording, then tap **Record**. The watch records its microphone in mono at 16 kHz, in a µ-law `.caf` file (about 1 MB a minute). Recording works with the iPhone out of reach or unpaired. The screen shows elapsed time and the
microphone level, and says **Paused** during an interruption: a call or Siri took the microphone and the watch taps
your wrist. watchOS gives it back only to an app on screen, so raise your wrist and open SHAFT to go on. The recording
goes on while the wrist is down. While recording, Talk and Play are unavailable. Replies still appear on screen.

Tap **Stop** to save. The watch queues the file when the iPhone app is available and keeps it until the iPhone app
confirms it saved a copy. **Pending Recordings** shows transfer progress or a problem. The delivered message
means the transfer finished. If it stays there, open SHAFT on the iPhone or tap **Send Again** on the watch.
**Delete** removes the watch copy after confirmation.

The iPhone uploads the saved file to its paired server as **Apple Watch**, in the background as its own recordings. If
the watch app ended during a recording, the iPhone uses the original start time and marks readable audio as cut short.

## Choose the microphone on the Mac

The Mac records from the system default input unless you choose another in **Meeting → Microphone** (in
the menu bar and in the SHAFT menu bar icon). The choice applies to online and in-person recordings and is
kept across launches. If the chosen microphone is not connected when you start, SHAFT records from the
system default and says so while recording.

**While recording**, change the microphone in the same menu, or from its name on the recording card in Meetings. The
recording goes on: the new microphone runs beside the old one until it sends audio, then takes over. The change is
for that recording only. The card names the microphone in use; the menu ticks the one chosen.

SHAFT also changes it by itself. With **System Default** it follows the Mac when the default input changes. A
microphone that disconnects, or stops sending audio, is replaced by the system default, then by the Mac's own; a chosen
one is used again when it comes back. A working microphone is never left for one that sends nothing. A small window over
the call says when SHAFT changed the microphone, when nothing is being recorded (again every minute after **OK**; the
menu bar mark turns to an orange pause), and, once for each microphone, when the one in use has sent only digital silence
for 30 seconds: that one is not replaced, because it may be muted on purpose. Not speaking is not silence: a working microphone always sends some
noise.

The sidecar names the last input as `input_device`, its Core Audio UID as `input_device_uid`, the choice as
`input_chosen` (`default` when none was chosen), and every input used, with its position in seconds and why it was
taken, as `inputs`. Each change is also a line in the transcript. Time awake with no audio at all is a recording problem.

Record from the Meeting menu, the menu bar icon or **Meetings** in the sidebar (⌥⌘M, **Show Meetings**), which shows
the meetings where a chat shows: the list by day (Today, Yesterday, This Week, then by month), with a filter field in
the toolbar, and the meeting chosen beside it. The toolbar's **Record** menu says to tell the people in the meeting,
then offers **Record Online Meeting**, **Record In-Person Meeting** and the microphone; it turns into **Stop Recording**
while one runs, and a card above the list shows the recording, its upload, or what went wrong (online, a second
level meter shows the computer's audio beside the microphone's). A compact capsule
centered below the header in chats and Reminders shows **Recording**, a red mark, and the elapsed time, with a
**Stop** button. Click the status to open Meetings. The menu bar icon turns into a red dot with the time recorded,
and the sidebar's Meetings row shows a red mark and its time.
**Open in New Window** in that row's menu (or **Open Meetings in New Window** in the Meeting menu) puts them in a window
of their own, beside a chat. **Open in New Tab** in a meeting's own menu gives it a tab of the main window, as a
notification about it does.
The same Siri phrases and Shortcuts actions work on Mac. **Record Meeting** defaults to **Online**.
Choose **In Person** in Shortcuts to record only the microphone.

## Suggestions to record on the Mac

**Settings → Meetings** has two switches, off until you turn them on. **Before calendar meetings**: a minute before a
meeting with other people on your Google calendars starts (read by the server, `GET /app/v1/meetings/upcoming`), a
small window at the top right of the screen offers to record it, until ten minutes after its start. **When a call
starts**: the same window offers to record once Zoom, Teams, Webex, FaceTime, Slack, Discord, WhatsApp, Signal, Telegram or Skype has
held the microphone for 5 seconds, or a browser (Meet and other web calls) for 30 seconds. SHAFT reads only which
app holds the microphone (Core Audio's process list), never its audio. **Record** starts an online recording, as
**Record Online Meeting**; **Join & Record**, shown when the calendar meeting has a Meet, Zoom, Teams or Webex
link, opens that link (in its app or the browser) and starts the same recording; **Not Now** closes it. Each meeting is suggested once, each call once until the microphone
has been free for 30 seconds, nothing while a recording runs, and answering one also answers the calendar meeting
about to start. The window floats over other apps and full-screen calls without taking the keyboard.

The Mac records IMA4 audio in a `.caf` file (two channels at the microphone's rate, about 2.9 MB a minute at
48 kHz). Quitting SHAFT while recording finishes the file first; if SHAFT crashes or macOS ends it, the file stays
readable up to that moment (audio reaches the file about four times a second, so a crash loses well under a second), and at
the next launch SHAFT trims it, writes a sidecar that says it was cut short, and sends it.
A recording that holds no readable audio is kept in `~/Library/Application Support/SHAFT/Meetings/`, never sent,
and listed in Meetings and the Meeting menu with **Show in Finder** and **Delete…** (to the Trash). While recording, the Mac does not
go to sleep on its own; closing the lid still sleeps it, and the time asleep becomes a gap: up to a minute is
filled with silence, a longer one is only marked, with its clock length (`wall_seconds`), as the iPhone's are. The recording says so while it runs when the
microphone has sent only silence for 30 seconds, when the system audio stays silent (the permission), when audio
cannot be written, and when the audio device cannot be restarted; a warning goes once its cause clears. If the
microphone's rate changes during the recording (AirPods switching to call mode), the file keeps its rate and SHAFT
resamples. A recording stopped while another uploads is sent after it. What a recording could not
keep stays shown after it was sent. **Stop Sending** pauses an upload; a new recording can start while one uploads.

The apps send a recording without a title. Listen names it after the calendar event the recording overlaps most
(timed, not declined) on the primary calendar of the Google account it is filed under, or of every logged-in
account when it is not filed yet; until then, or when no event overlaps, it is called `Meeting <date> at <time>`.
A meeting created unfiled is filed under the account whose calendar holds that event (`account_from: calendar`),
unless an event as long on another account's calendar makes it ambiguous, or the operator chose its account (unfiled
included) in the app or with `shaft meetings file`. Meetings from before this are never filed by Listen.
A title the operator sets is never replaced, nor is a meeting filed under another account while Listen read the
calendar. A calendar that cannot be read is logged in the Listen log and only costs the title. The event's
invitees' names join the prompt (below). The meeting keeps the event's key (`event_key`): when it is ready, an
instance that prepared a thread for that event ([event threads](integrations.md#event-threads)) is asked there for
its outcome.

## When a recording ends by itself

A recording ends when you stop it. Three things can also end it or make SHAFT ask, and when SHAFT is unsure it goes
on recording. **Settings → Meetings** has the switches, kept on each device (on SHAFT Desk, its menu).

| What happens | What SHAFT does |
|---|---|
| The call closes (Mac, online recordings) | The call app stopped using both the microphone and the sound for 10 seconds. SHAFT says **The call has ended** and saves the recording a minute later. **Keep Recording** cancels it, and so does the call coming back. **Stop when the call ends** turns it off. |
| The call may have closed (Mac, online recordings) | The call app let the microphone go but still plays sound, or another app took the microphone. After two minutes SHAFT asks once, and goes on recording until you stop it. |
| Nobody speaks for ten minutes | SHAFT asks whether the meeting is over, and goes on recording until you stop it. **Ask after ten minutes of silence** turns it off. |
| The longest recording is reached (4 hours unless you change it) | Ten minutes before, SHAFT says when it stops. **Continue 1 Hour** puts it off, as often as you like. Without an answer the recording is saved then. **No limit** turns it off. |

The end of the calendar event never stops a recording: meetings run over. A call that drops and comes back is one
recording. A pause, or the Mac asleep, starts the waits again. An online recording whose computer sound never arrived
is not judged for silence. In-person recordings, and every recording on iPhone,
iPad, Apple Watch and SHAFT Desk, have no call to follow, so only silence and the longest recording apply to them.

On the Mac the question is a small window at the top right that never takes the keyboard, and a line in the recording
card in Meetings. SHAFT follows the apps listed under
[Suggestions to record on the Mac](#suggestions-to-record-on-the-mac), whether or not suggestions are on, and reads
only which app uses the microphone or plays sound. It follows a call once the app has held the microphone for 5 seconds
(a browser for 30). Muting yourself does not end a call as long as the app keeps playing the others; an app that lets go
of both while you are still in the call looks like a closed one, which is why the minute's notice comes first.
When SHAFT cannot read which apps use the microphone, the minute starts again.

A recording that ended this way says so in Meetings, and its sidecar has `stopped_by`: `call_ended` or
`longest_recording`.

## Set up the Listen worker

On an Apple Silicon Mac, run `shaft listen on` from the SHAFT checkout. It needs no admin rights and no Homebrew: it
makes `.venv-listen` with the uv and the Python SHAFT runs on (the Mac app's own, in `.runtime/`, when the app
installed SHAFT), installs the pinned engines (`pyannote.audio` 4.1.1, `mlx-whisper` 0.4.3, `soundfile` 0.14.0,
`numpy` 2.5.5) and `imageio-ffmpeg` 0.8.2, whose wheel carries a self-contained ffmpeg, linked as
`.venv-listen/bin/ffmpeg`, then installs and starts the launchd job. The first run downloads a few GB; a rerun
installs nothing new. The worker and the speaker clips use that ffmpeg, or one on PATH or in Homebrew's folders
when there is none.

Accept the conditions for the gated model, then set the supervisor's `HF_TOKEN` with
`shaft secrets set HF_TOKEN`. Listen uses pyannote's [Community-1 speaker diarization
model](https://huggingface.co/pyannote/speaker-diarization-community-1) under CC BY 4.0 and OpenAI's MIT-licensed
[Whisper](https://github.com/openai/whisper/blob/main/LICENSE) large-v3-turbo weights
[converted by MLX Community](https://huggingface.co/mlx-community/whisper-large-v3-turbo).
The engines download their models and run on the Mac.

Run `shaft listen on` again after setting `HF_TOKEN`, or at any time: it says when the token is missing. Use
`shaft listen status` to check the job, the environment and the ffmpeg it uses, and `shaft listen off` to stop it.
The log is `.supervisor/com.shaft.listen.log`.

A recording uploaded to a server where Listen is not set up (no `.venv-listen`, no loaded launchd job, or no
`HF_TOKEN`) is kept but marked `failed` with that reason, and the operator gets the push, rather than waiting `queued`
with no word. `shaft listen on` queues those meetings again once all three are there; **Process Again** in the apps
does the same. If a meeting starts processing while `listen on` installs, it does not restart the worker: run it again
when the meeting ends.

## Processing and transcripts

Listen runs at normal priority and processes the oldest queued meeting first, one at a time.
It caps the MLX buffer cache at 512 MiB and clears unused MPS allocations after speaker diarisation when MPS is available.
It marks the meeting `processing` before decoding the audio. After an interruption it queues the meeting
once on restart. A second interruption marks the meeting `failed`. While processing, the apps show the current
stage and progress, with an estimate of remaining time when available. Once the transcript is ready,
**Copy Transcript** copies the full Markdown transcript to the clipboard.

The sidebar's Meetings row, on Mac, iPad and iPhone, shows a spinner while a meeting is queued or processing (with
the count when there are more), and a count, in the accent color, of ready (transcribed) meetings that no account holds yet.
The Meetings list puts **In Progress** and **To File** sections at the top. Each meeting to file says **Needs an account**.
Choose an account from **File Under** in the meeting's context menu or from the account picker inside the meeting.
Filing a meeting under an account takes it off the count.
The icon beside a meeting shows whether it failed, is sending, is waiting for transcription, is transcribing,
needs an account, has voices to name, or is ready. A meeting that needs an account can also show a count of voices
to name. **What the Icons Mean** in the Meetings toolbar opens the legend.

Online recordings use channel 1 for the microphone and channel 2 for system audio. In-person recordings use one
channel. Listen diarises each channel separately; speaker labels begin with `M` for the microphone and `S` for
system audio. It then transcribes the meeting as one conversation: it brings both channels of an online recording
to the same speech loudness and mixes them, and cuts the speech into chunks of up to 28 seconds that start and end
in pauses. A short turn is transcribed with the speech around it, not cut out on its own: Whisper invents phrases
such as "Thank you" for a short clip padded with silence. Each chunk detects its language; a chunk read unsure (mean
log-probability below −1) is read again in the meeting's other language and the likelier reading kept. It is
prompted with the terms in `SHAFT_LISTEN_VOCABULARY`, the people in the speaker gallery, the event's invitees and the
meeting's own vocabulary (in that order, because Whisper keeps the end of a long prompt: past 400 characters the
general terms go first), then with the words kept from the chunk before it (none after 30 seconds of silence).

In the apps, **Words and People…** (in a meeting's ⋯ menu) sets its own vocabulary (names and terms, comma-separated) and how
many people spoke besides the operator, then processes it again: no more voices than that are told apart on the
far end (online) or in the room (in person). The calendar alone never caps the voices, since two people can share
one invitation; when a call has more unnamed far-end voices than its invitation has other people, the meeting says
so and suggests **Merge Into** (in the speaker's ⋯ menu). The invitees' names are the first naming suggestions, and a speaker who never spoke
five seconds alone gets their longest clean stretch as a clip. Listen gives each word to the speaker whose diarised turn covers it
and, online, whose channel carries it loudest against that channel's own speech; it changes speaker inside a
phrase only on strong evidence. A speaker's time and voice clips come from their diarised turns. A channel's labels
are numbered by their first turn of at least 0.4 seconds, so a label keeps its number when the meeting is reprocessed.

A ready meeting has `transcript.json` and `transcript.md` in its folder. The first successful transcription marks
the meeting `published` in `meeting.json`. Older `ready` meetings count as published and get the flag when queued
again. Reprocessing keeps the last good transcript available in the app and to granted instances, even if the new
attempt fails. A successful attempt replaces `transcript.json` atomically. Segment and word times are seconds from
the start of the recording. To mark an interruption, the recorder can add a `gaps` array to `sidecar.json` with
`start`, `end`, and `reason` for each gap. The Markdown transcript shows these gaps in time order.
The [app API](app-api.md#204-metadata-and-deletion) serves the full published transcript at
`GET /meetings/<id>/transcript.md` as Markdown and at `GET /meetings/<id>/transcript.txt` as UTF-8 plain text.
The plain-text export lists each turn and gap on its own line in time order.
On success, Listen saves a `warnings` list in `transcript.json` and `meeting.json`. The list contains the recorder's
`problems` and adds a positive `seconds_lost` count if the recorder has not already reported it.
Listen marks a meeting `failed` if decoding fails or it detects no speech or transcribes no words. With at
least 10 seconds of detected speech, it also requires at least one word per 30 seconds of speech. Use
`shaft meetings show <id>` to read the error.

## Speaker names and voiceprints

The Listen worker stores cluster voiceprints in `speakers.npz` in the meeting folder and up to three clean
5–10 second clip ranges per label in `transcript.json`. The paired app plays these clips from the original
audio channel. To enrol a voiceprint, the operator names a label in the paired app or runs `shaft meetings name`.
Naming or merging labels requires a `ready` meeting. Naming a label updates both transcript files without running
the speech engines again.
Reprocess older meetings to generate voiceprints and clip ranges.

The gallery lives under `.supervisor/speakers/`. It stores people in `people.json`, their confirmed voiceprints
in `embeddings/<person>.npz`, and forgotten person IDs in `tombstones.json`. Each gallery row records its source
meeting, label, and channel kind. Voiceprints stay on the supervisor Mac and are never shown to instances.

Listen compares each label with the mean voiceprint for the same channel kind, using all of a person's samples
when that kind is unavailable. It uses the current gallery every time it processes a meeting. The minimum
cosine similarity is `SHAFT_LISTEN_MATCH` (default `0.6`, uncalibrated until measured on real meetings).
If the top two people score within `0.05`, the label stays unknown.

Forgetting a person removes their voiceprints and saved clip ranges. Existing transcript names remain unless
the operator chooses `--anonymise`, which replaces them with labels such as `Speaker S2`. The worker preserves
anonymisation for those meeting labels on reprocessing.

To delete the audio of a ready or failed meeting, run `shaft meetings delete-audio <id>`. The transcript,
summary, metadata and voiceprints stay available, so speakers can still be named. Reprocessing and clip playback then return an error.
To delete the recording and its outputs, run `shaft meetings delete <id>` (`--forget-voices` also removes the gallery
samples learned from it; the people stay named). Deleting a meeting also takes back what reached instances: the watch
note with its first transcript page, from an instance's inbox if unread and from `memory/messages/` once read; the
same page in the message log, replaced by a line saying the meeting was deleted (the line keeps its byte length); and
every speaker-name proposal made for it. What an instance wrote down itself, past commits of its mind store, and pushes
already sent stay.

The apps delete one meeting or several at once. Choose them in the list (Command- or Shift-click on the Mac,
**Select** on iPhone and iPad), then press Delete, choose **Delete…** in the list's menu, or swipe a row. One
confirmation names how many and offers **Audio only** (the default: the transcript stays) or **Whole meeting**.
**Delete Old Meetings** (the trash menu beside Refresh on the Mac, the toolbar's ⋯ menu on iPhone and iPad) picks every
ready or failed meeting older than a week, a month, 3 months, 6 months or a year, each with its count, and opens the same
confirmation set to **Whole meeting** with the voices learned in them forgotten.

## Instance access

File a meeting with `shaft meetings file <id> <alias>`. Grant an instance access with
`shaft meetings grant <instance> <alias>`, from the web Access page, or in **Settings → Access** in the Mac,
iPhone and iPad apps. Both commands take a configured Google account alias. To allow access to unfiled meetings, use `shaft meetings grant <instance> --unfiled`.
Use `shaft meetings revoke <instance> --unfiled` to withdraw it. Filing or revoking changes visibility on the next
broker call. A transcript page already delivered to an inbox stays there.

The broker offers three tools to granted instances. It checks the grant on each call and allows 30 meeting calls
per run, including continuation pages. Unknown, malformed, never-published, and ungranted meetings receive the same
`NotVisible` response.

| Tool | Result |
|---|---|
| `meeting_search(text="", person="", after="", before="")` | One row per matching published meeting, newest first. Each row has an ID, title, recording date, duration in minutes, people, and account. Search text matches the title or transcript. Dates are inclusive and use `YYYY-MM-DD`. |
| `meeting_read(id, page=1)` | Up to 6,000 characters of marked transcript. Each page includes the title, date, account, people, and gaps. If recording warnings exist, they appear on a `Recording problems:` line. Unknown labels appear as `Speaker S2 (unknown)`. |
| `meeting_propose_speaker(meeting, speaker, name, why)` | Creates a pending proposal. Only the operator can confirm the name and enrol the voiceprint. |

Set `WATCH_MEETINGS` to `inbox` to receive the first transcript page when a granted meeting first becomes ready.
The note includes the page's recording warnings when present.
Use `wake` to also request a cycle. The default is `off`. The apps set it under **Watches** in the instance's
settings, beside the mail, calendar and Google Chat watches. Filing or refiling a ready meeting sends the note to
watching instances with a matching grant that have yet to receive it. This includes the unfiled grant.

A proposal pushes a notification to the operator's paired devices. In the apps, the meeting shows it beside its
speaker with **Confirm** and **Reject**. `shaft meetings proposals` lists the pending ones too.
[Meeting API](app-api.md#206-speaker-proposals)

## Account suggestion

When an unfiled meeting becomes ready or a speaker's name changes, SHAFT checks the recognised people's
other published, filed meetings. SHAFT excludes anyone identified on the microphone in an online meeting,
including in unpublished transcripts, because that channel records the operator's side.
Each person with history contributes one vote, divided among accounts in
proportion to their meeting counts. An account needs at least two thirds of the votes and two distinct filed
meetings. The suggestion leaves the meeting unfiled. Use `shaft meetings file <id> --suggested` to accept it.
Dismissing a suggestion suppresses that alias on later checks.

## Notifications to the operator

When a meeting is ready, the paired devices get a **Meeting ready** notification with the names Listen recognised,
how many voices still need a name, and whether the meeting is unfiled. For an unfiled meeting, the notification includes
the suggested alias when available. It includes `recording incomplete` if there are recording warnings. On failure, devices get **Meeting failed** with the reason. Tapping either notification
opens the meeting in **Meetings**. A failure is sent once, and a reprocess that ends sends again.

## Changing a speaker's name

A named speaker has a **Change** menu in the meeting: **Not <name>** names that speaker differently in this
meeting (its voice moves to the new person); **Rename <name> in every meeting** renames the person in the gallery
and every saved transcript; **Forget <name>'s voice** removes their voiceprints, keeping or anonymising the name in
past meetings (the same as `shaft speakers forget`).

## Point an instance at a meeting

1. In the paired app, open **Meetings** and select the recording. If it is unfiled, pick an account from the **Unfiled** button under its title: it is filed at once.
2. Open the instance's settings. Under **Access**, turn on **Meetings** for the same account.
3. In **Meetings**, click **Copy Reference** (the toolbar's copy button) and paste the line into the instance's chat.

The instance uses `meeting_read` with the ID in the reference to read the transcript once the meeting is ready.
The recorder files new meetings automatically when there is exactly one configured Google account.

## CLI

| Command | Result |
|---|---|
| `shaft meetings list` | Lists meetings newest first. |
| `shaft meetings show <id>` | Prints the meeting metadata. |
| `shaft meetings reprocess <id>` | Queues a ready or failed meeting again using its stored audio. |
| `shaft meetings delete <id> [--forget-voices]` | Deletes the meeting folder and its contents, and takes back the notes instances were sent about it. |
| `shaft meetings delete-audio <id>` | Deletes the audio and leftover upload chunks from a ready or failed meeting. |
| `shaft meetings import FILE [--title T] [--mode online\|inperson]` | Copies local audio into a new queued meeting. The file stem supplies the default title. The default mode is `inperson`. |
| `shaft meetings file <id> (<alias>\|--suggested)` | Files a meeting under a configured Google account or accepts the suggested account. |
| `shaft meetings grant <instance> (<alias>\|--unfiled)` | Grants access to published transcripts filed under the account or to unfiled meetings. |
| `shaft meetings revoke <instance> (<alias>\|--unfiled)` | Revokes access to the account's transcripts or to unfiled meetings. |
| `shaft meetings proposals` | Lists pending speaker name proposals. |
| `shaft meetings name <id> <label> <name>` | Enrols the label's voiceprint under the name. |
| `shaft speakers list` | Lists people and their gallery sample counts. |
| `shaft speakers rename <pid> <name>` | Renames a person in the gallery and saved transcripts. |
| `shaft speakers forget <pid> [--anonymise]` | Deletes the person's voiceprints. With `--anonymise`, replaces their name in saved transcripts. |

Each subcommand accepts `--json` after the subcommand name.
