# Phone calls and other apps from SHAFT Desk: what Android allows

A feasibility study of what an instance could do through the Android app ([apps/android](../apps/android/README.md)) on
an ordinary phone that is not rooted. Nothing described here is built or switched on. Platform facts were read on the
linked pages in December 2026. No call was placed and no account was used.

## Conclusion

- An instance **cannot hold a conversation on a carrier call** through the phone. Android gives ordinary apps neither the
  caller's voice nor a way to speak into the line, on any version.
- It **can prepare a call**: the app opens the dialer with the number filled in, and the operator taps Call. Placing the
  call directly is possible with a permission, while the app is in front.
- It **can open another app** at a place that app publishes (a link or an intent). Acting inside an arbitrary app needs the
  accessibility service, which breaks easily, is restricted by the system and is against Google Play's policy for this use.
- For an instance that really talks on the phone, the practical path is **a telephony provider on the server**, not the
  phone.
- The recommended first step is small: allow-listed "open the dialer" and "open this link", confirmed on the phone.

## Versions and distribution

The app supports Android 10 (API 29) and later and targets API 37. The newest stable version is
[Android 17, API 37](https://developer.android.com/blog/posts/android-17-is-here). Android 18 is in
[beta](https://developer.android.com/blog/posts/the-first-beta-of-android-18).

SHAFT Desk is installed from an APK, not from Google Play. Three things follow:

- **Play policy does not bind it today.** It would if the app were published there.
- **Restricted settings do.** For an app installed from a file, the system holds back sensitive settings until the operator
  allows them on the app's App info page. The
  [Android 15 compatibility rules](https://source.android.com/docs/compatibility/15/android-15-cdd) list accessibility,
  notification access, display over other apps, usage access, device admin, the dialer and SMS roles and the SMS
  permissions. The [help page](https://support.google.com/android/answer/12623953) says the mechanism starts at Android 13
  and names only accessibility.
- **Developer verification is coming.** It [started on 30 September 2026](https://developer.android.com/developer-verification)
  for participating stores in Brazil, Indonesia, Singapore and Thailand. The
  [global rollout](https://developer.android.com/blog/posts/android-developer-verification-2027) begins in January 2027 with
  those stores and reaches every country and install source over the following months; no date is given for direct APK
  installs in a given country. Unregistered apps keep two ways in, an advanced flow on the phone and
  [ADB](https://developer.android.com/developer-verification/guides/faq). A free limited-distribution account covers 50
  devices.

[Advanced Protection](https://support.google.com/android/answer/16339980), when the operator turns it on, blocks installs
and updates from outside a store and limits accessibility services to verified accessibility tools. SHAFT Desk could then
not be updated.

## Matrix

"Unattended" means no tap for each action, after any permission has been given once.

### Outgoing calls

| Capability | Verdict | Versions | Permission or role | Tap or unattended | Background and lock screen | Play policy | Alternative |
|---|---|---|---|---|---|---|---|
| Open the dialer with a number ([`ACTION_DIAL`](https://developer.android.com/reference/android/content/Intent)) | Feasible | all | none | the operator taps Call | the app must be in front: Android 10 and later [block starting a screen from the background](https://developer.android.com/guide/components/activities/background-starts) | allowed | – |
| Place a call (`ACTION_CALL`, [`TelecomManager.placeCall`](https://developer.android.com/reference/android/telecom/TelecomManager)) | Restricted | all | `CALL_PHONE`, asked once | unattended while the app is in front | `ACTION_CALL` follows the background rule above; `placeCall` from the background needs a device check | sensitive permission | open the dialer |
| Emergency numbers | Unsupported | all | only the default or preinstalled dialer | – | – | – | the phone's own dialer |
| Call without a SIM or eSIM | Unsupported | all | – | – | – | – | VoIP, or a provider on the server |

### Incoming calls

| Capability | Verdict | Versions | Permission or role | Tap or unattended | Background and lock screen | Play policy | Alternative |
|---|---|---|---|---|---|---|---|
| Answer a ringing call ([`acceptRingingCall`](https://developer.android.com/reference/android/telecom/TelecomManager)) | Restricted | deprecated since API 29 | `ANSWER_PHONE_CALLS` | unattended | whether it still works on a given phone needs a device check | sensitive permission | the operator answers |
| Answer, hold and end calls as the phone app ([`InCallService`](https://developer.android.com/reference/android/telecom/InCallService)) | Restricted | all | the dialer role, one app at a time; a full calling screen is required | unattended once the role is given | the system starts it, also on the lock screen | must really be a phone app | leave the phone's own dialer |
| Refuse or silence a call ([`CallScreeningService`](https://developer.android.com/reference/android/telecom/CallScreeningService)) | Restricted | role since Android 10 | the call-screening role; answer within 5 seconds | unattended | runs without the app in front | allowed for this purpose | the phone's own screening |

`InCallService` also has a route for companions of a physical wearable. It does not fit a desk phone.

**Controlling a call is not taking part in it.** With any of the above the app can pick up, but not talk:

| Capability | Verdict | Why | Alternative |
|---|---|---|---|
| Hear the caller on a carrier call | Unsupported | the [`VOICE_CALL`, `VOICE_UPLINK` and `VOICE_DOWNLINK`](https://developer.android.com/reference/android/media/MediaRecorder.AudioSource) sources need `CAPTURE_AUDIO_OUTPUT`, reserved to system components. During a call an ordinary app's microphone [is silent](https://developer.android.com/media/platform/sharing-audio-input) unless it is an accessibility service, and that gives the microphone, not the call | a provider on the server |
| Speak into a carrier call | Unsupported | no public API for this was found | a provider on the server |
| Speakerphone and microphone as a bridge | Restricted, not recommended | not an API: needs the accessibility exception to keep the microphone, records the whole room, and the phone's echo cancelling may remove the assistant's voice. Needs a device check | a provider on the server |

### VoIP instead of a carrier call

| Capability | Verdict | Versions | Permission | Limits | Note |
|---|---|---|---|---|---|
| Calls that belong to the app ([Core-Telecom](https://developer.android.com/develop/connectivity/telecom/voip-app/telecom)) | Feasible | all (library from API 26) | `MANAGE_OWN_CALLS`, given at install | a foreground service keeps the call alive | the app owns both audio directions, so an instance can listen and speak |
| Calls of another VoIP app (WhatsApp, Telegram and others) | Unsupported | – | – | – | the audio belongs to that app, with the same microphone rule |
| Android's own SIP stack ([`SipManager`](https://developer.android.com/reference/android/net/sip/SipManager)) | Unsupported | deprecated since API 31 | – | – | use a SIP library or a provider |
| Telephony provider on the server | Feasible | no phone involved | a provider account, held by the supervisor | works while the server Mac is up | a real phone number, both audio directions, and one place for disclosure and consent |

### Other apps: supported ways

| Capability | Verdict | Versions | Permission or role | Tap or unattended | Background and lock screen | Play policy | Alternative |
|---|---|---|---|---|---|---|---|
| Open an app at a link or intent it publishes | Feasible | all | none; the app must be declared under [`<queries>`](https://developer.android.com/training/package-visibility) to be looked up | unattended while the app is in front; the action inside is finished by the operator | not from the background; SHAFT Desk stops polling while the other app is in front (a meeting recording goes on) | allowed | – |
| Call another app's [AppFunctions](https://developer.android.com/ai/appfunctions) | Unsupported for SHAFT | Android 16 and later | the system allows only authorised assistants to call other apps | – | – | – | links; look again when the rule changes |
| Press a notification's button or reply in it ([listener](https://developer.android.com/reference/android/service/notification/NotificationListenerService)) | Restricted | all | notification access, a restricted setting | unattended | works in the background; needs a device check on the lock screen; only what the other app attached | needs a clear purpose | the service's own API on the server |

### Other apps: general control of the screen

| Capability | Verdict | Versions | Permission or role | Tap or unattended | Background and lock screen | Play policy | Alternative |
|---|---|---|---|---|---|---|---|
| Read and press anything ([accessibility service](https://developer.android.com/reference/android/accessibilityservice/AccessibilityService)) | Restricted, not recommended | gestures since API 24 | accessibility, a restricted setting | unattended | needs an unlocked screen in practice; breaks when the other app changes | [prohibited](https://support.google.com/googleplay/android-developer/answer/10964491) for an app that plans and acts by itself | the supported ways above |
| See the screen ([`MediaProjection`](https://developer.android.com/reference/android/media/projection/MediaProjectionManager)) | Restricted | all | the operator's consent for each capture | a tap each time | stops with the screen lock on recent versions (device check); windows marked [`FLAG_SECURE`](https://developer.android.com/reference/android/view/WindowManager.LayoutParams) stay black | allowed with consent | – |
| Control through ADB or as device owner | Test devices only | all | USB debugging, or a phone set up as managed | unattended | – | – | good for tests, wrong for a phone in daily use |

## What SHAFT Desk has today

Useful for a small first step:

- The operator already confirms proposed calendar changes on the phone: `WaitingCard` shows Approve and Decline, and
  `DeskModel.approval` sends the answer to the server. A phone action can use the same card.
- The pairing credential is encrypted with a key the phone holds (`Store`), and unpairing removes it.
- `SetupScreen` already opens other apps' and system pages.

Missing:

- No way for an instance to ask the phone for something. The app polls for instances, waiting items and meetings.
- It polls only while it is in front (`MainActivity.onStart`, `onStop`). An action can only run there.
- No grant, allow list, action history or stop for phone actions.
- No phone, accessibility or notification-access permission in the manifest. This is right, and the first step does not
  change it.

## Minimal proof of concept

On a test phone, without a SIM at first. Two actions: `dial` (opens the dialer) and `open_link`.

1. **Grant per instance, off by default.** The operator chooses the actions, the phone numbers and the link hosts. The
   supervisor checks the grant on every request, and an instance never holds a credential for the phone.
2. **Second check on the phone.** The app keeps its own copy of the allow list, editable only on the phone, and refuses
   what is not on it, whatever the server sends.
3. **Confirmation.** The phone shows the instance, the action and the full number or address, with Confirm and Decline. A
   request expires after two minutes and is never repeated by itself.
4. **Revocation.** Removing the grant cancels what is waiting. Unpairing clears everything.
5. **History.** The server records the instance, action, target, time and outcome. The phone shows its last actions.
6. **Stop.** One switch on the phone refuses everything until the operator turns it back on, also without the server.

An instance asks through a supervisor tool, because the grant must be checked outside its sandbox.

Accepted when, on the test phone:

- an instance without the grant is refused by the server and nothing appears on the phone;
- a number or host off the list is refused by the server, and by the phone when the server is made to send it anyway;
- after Confirm the dialer shows the number and no call starts until the operator taps Call;
- Decline, expiry, revocation and Stop each leave the dialer closed and are in the history;
- emergency numbers are refused on both sides;
- the manifest gains no permission.

## Disclosure, consent and audio

This is not legal advice. A real use needs advice on the actual script and recipients.

- **Say that it is an AI.** [Article 50 of the EU AI Act](https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:32024R1689)
  requires people who talk to an AI system to be told, unless it is obvious. The first sentence of a call should say it, in
  the recipient's language, with the name of the person it calls for.
- **Voices are personal data.** Recording, transcribing or sending a call to a model is processing under the GDPR. It needs
  a lawful basis and a notice before it starts. Italy has further rules on recording and intercepting communications,
  which this study did not examine.
- **Keep little.** By default no audio is kept, the transcript goes only to the instance that called, and a recipient who
  objects ends the call.
- **Do not use the room's microphone for calls.** It also records people who are not on the call.

## Work and blockers

Rough estimates for one developer who knows the code.

| Stage | Work | Blocker |
|---|---|---|
| 1. The proof of concept above | about a week | none on the platform |
| 2. Placing the call after a confirmation | a few days more | the `CALL_PHONE` permission, a SIM, the app in front. The instance still cannot talk |
| 3. Replies through notifications, for one named app | one to two weeks | notification access, and what that app offers |
| 4. An instance that talks, through a provider on the server | three to five weeks | provider account, number and costs; disclosure and consent; the delay of a spoken reply |
| Default dialer, accessibility control, speakerphone bridge | not recommended | see the matrix |

Stage 4 does not depend on the phone app. If talking on the phone is the goal, start there.

## To check on a real phone

- `placeCall` and `acceptRingingCall` with the app in front and behind.
- What the microphone gives during a call on speaker.
- Which settings the phone's maker holds back for an app installed from a file.
- Whether locking the phone stops the app's polling.
- Whether a notification reply works on the lock screen.
