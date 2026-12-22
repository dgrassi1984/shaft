# SHAFT Desk (Android)

A spare Android phone on the desk, on its charger and on Wi-Fi, as a SHAFT companion: a landscape display of the
instances and of what waits for the operator, push-to-talk to an instance, and a microphone to record a meeting held at
the desk. It is an `/app/v1` client like the Apple apps (docs/app-api.md), paired the same way, with `platform`
`"android"`. It holds no other credential and the server gives it nothing an iPhone would not have, minus the Apple
Watch mailbox key (§23), which stays Apple-only.

## What it does

| Screen part | Routes (docs/app-api.md) |
|---|---|
| Instances: state, now/next, unread; tap one to talk to it | `GET /instances` (ETag, every 4 s) |
| Waiting: approvals (Approve/Decline), questions with choices (pick, Send answer), reminders, contacts | `GET /waiting` (ETag, every 8 s), `POST /chat/<n>/answer`, `POST /approvals/<id>/<action>` |
| Today's remaining meetings and Record a meeting here | `GET /meetings/upcoming?until=today` (every minute), `POST /meetings`, `PUT /meetings/<id>/chunk/<i>`, `GET /meetings/<id>/upload`, `POST /meetings/<id>/finish` |
| Tap to talk (tap again to send): the clip is transcribed on the Mac, sent to Main as a spoken turn, and the answer is read aloud in the instance's server voice (or the phone's own) | `POST /transcribe` (+`/warm`), `POST /chat/<n>/send` (`voice=1`), `GET /chat/<n>/stream`, `GET /voices/<n>`, `POST /speech` |
| Update offer | `https://dgrassi1984.github.io/shaft-app/android.json`, hourly |

- **Meetings** record in a foreground service of type microphone (Android shows its notification and the green dot), as
  AAC in `.m4a`, `inperson`, unfiled. The `device` defaults to `Android desk` and uses `Android desk (<name>)` when
  the pairing name is non-blank and differs from `iphone` ignoring case. A finished recording waits in the app's files with
  its meeting id and is resumed chunk by chunk after a dropped connection or a restart, then deleted once `finish`
  accepted it. Listen transcribes it as any other meeting. After ten minutes of silence, the desk asks if the
  meeting is over and keeps recording. By default it also asks ten minutes before four hours have passed, then
  stops and saves unless you choose to continue for another hour. Both rules have controls in the desk menu.
- **Push-to-talk** needs Listen on the Mac (`shaft listen on`); without it the screen shows the server's refusal.
- **The screen** stays on while the app is in front, dims after 5 minutes untouched (darker at night, a little
  brighter while something waits), and drifts a few pixels every 3 minutes so a fixed layout does not mark an OLED.

See the [Android device control feasibility study](../../docs/android-device-control.md) for phone calls and other app actions.

## Pairing and the phone's settings

1. Install Tailscale on the phone, signed in to the same tailnet as the Mac.
2. On the Mac: SHAFT → Settings → Server → **Use SHAFT from iPhone, iPad or Android** → Set up. It shows the link and
   its QR code (one use, 10 minutes). `shaft web pair --name desk-phone` prints the same link in a terminal.
3. In SHAFT Desk: **Scan the code** (Google Play services' scanner: the app itself needs no camera permission), or paste
   the link.
4. The app then lists the settings only the operator can change on the phone, each with a button to its page: Tailscale
   installed, Tailscale always-on VPN, Tailscale and SHAFT Desk battery Unrestricted, microphone, notifications, and
   keeping it on the charger (App pinning, optimized charging). The list is in the menu (⚙ → Phone settings…) later.

The bearer is sealed with an Android Keystore key in the app's private storage. ⚙ → Unpair revokes it on the server.

## Build

JDK 17 and the Android SDK (command-line tools; no Android Studio needed):

```bash
brew install openjdk@17 && brew install --cask android-commandlinetools
export JAVA_HOME=/opt/homebrew/opt/openjdk@17 ANDROID_HOME=$HOME/Library/Android/sdk
sdkmanager --sdk_root=$ANDROID_HOME "platform-tools" "platforms;android-37.1" "build-tools;37.0.0"
echo "sdk.dir=$ANDROID_HOME" > apps/android/local.properties
cd apps/android && ./gradlew testDebugUnitTest assembleDebug
```

The version comes from git, as the Apple apps' does: the newest `v*` tag is the version name, the commit count the
version code.

### Against the DevServer fixture

Debug builds (and a release built with `-Pfixture=true`) also accept a loopback `http://127.0.0.1:<port>/pair?t=…`
link, so an emulator can drive `apps/shaft/DevServer/fixture_server.py`:

```bash
python3 apps/shaft/DevServer/fixture_server.py serve --dir /tmp/shaft-fixture --port 8899
adb reverse tcp:8899 tcp:8899
python3 apps/shaft/DevServer/fixture_server.py pair --dir /tmp/shaft-fixture --port 8899 --name desk-phone
```

### Release

`release.sh` builds the signed, minified APK and the update feed: `build/release/SHAFT-Desk-<version>.apk` and
`build/release/android.json`. It needs the release key, made once with `release.sh --init-key` at
`~/.config/shaft/android/` (outside the repository; back it up: an APK signed with another key cannot update the
installed app). docs/deploy.md has where both files go.
