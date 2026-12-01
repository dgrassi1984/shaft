# CarPlay

SHAFT in the car is voice mode alone: a CarPlay *voice-based conversation* app (iOS 26.4+). `CarPlayScene.swift` is the
scene delegate: its root is the list of the instances whose voice mode is on, and choosing one opens
`CarVoiceController.swift`, a voice control template over the list. That makes two template levels, under the
category's limit of three. The template follows the same `VoiceScreenModel` that the iPhone's voice screen uses, so a
conversation started on the iPhone shows in the car as it connects, and one started in the car carries on on the
iPhone. The car disconnecting ends the conversation it shows.

What the car shows:

| State | When | Buttons |
|---|---|---|
| Starting | permissions, the voice, the audio | End |
| Listening | waiting for you, or you are talking | Mute, End |
| Thinking | your turn was sent, nothing spoken yet | Mute, End |
| Speaking | the reply is being spoken | Mute, End |
| Muted | the microphone is off, whatever else is happening | Unmute, End |

The bar has EN/IT. The screen has nothing to read beyond the state. A start that fails becomes an alert with what is
missing. A missing speech model offers Download. Anything else is fixed on the iPhone, because the car never shows a
permission prompt and never asks for a voice: it speaks with the system voice and says so.

## The entitlement

CarPlay lists an app only when its signature carries `com.apple.developer.carplay-voice-based-conversation`, which Apple
grants to a team on request. Until it is granted, only Simulator builds carry it
(`CODE_SIGN_ENTITLEMENTS[sdk=iphonesimulator*]` → `Simulator.entitlements`). A device build signs with
`Generated/iOS.entitlements` without it, because a provisioning profile that lacks it refuses the signature.

Once Apple grants it:

1. In the developer account, under Certificates, Identifiers & Profiles → Identifiers → the app's App ID →
   Additional Capabilities, turn on the CarPlay voice-based conversation entitlement.
2. Regenerate the App ID's development and App Store provisioning profiles, then install them. `release-ios.sh
   --manual-signing` picks up the installed App Store profile.
3. Add the key to SHAFT-iOS's `entitlements.properties` in `project.yml`, delete `Simulator.entitlements` and its
   `CODE_SIGN_ENTITLEMENTS[sdk=iphonesimulator*]` line, then run `xcodegen generate`.

## Trying it

In Xcode 27, the CarPlay screen is in Device Hub (the Simulator window's External Displays → CarPlay). The SHAFT icon
shows there with the Simulator-only entitlement. In Debug, `SHAFT_DEV_CARPLAY_TALK=<instance>` (as
`SIMCTL_CHILD_SHAFT_DEV_CARPLAY_TALK` through `simctl launch`) opens that instance's conversation once the list has
loaded, as a tap on its row would. `SHAFT CarPlay:` log lines record the connection, the list, and each state shown.
The Simulator has no on-device speech recognition, so a real conversation needs an iPhone in a car or a CarPlay head
unit.
