# CarPlay

SHAFT in the car is voice mode alone: a CarPlay *voice-based conversation* app (iOS 26.4+). `CarPlayScene.swift` is the
scene delegate: its root is the list of the instances whose voice mode is on, and choosing one opens
`CarVoiceController.swift`, a voice control template over the list. That makes two template levels, under the
category's limit of three. The template follows the same `VoiceScreenModel` that the iPhone's voice screen uses, so a
conversation started on the iPhone shows in the car as it connects, and one started in the car carries on on the
iPhone. Opening another chat on the iPhone does not end a conversation the car shows; End (on either) or the car
disconnecting does. Each step from voice template to alert and back waits for the one before it, and follows the
model's phase: a problem fixed on the iPhone brings the voice template back by itself.

After a disconnect during a reply, the iPhone chat can offer **Read the rest aloud**. If the reply arrives after
the disconnect, or what was heard never reached the server, it offers **Read the answer aloud**. Tap to play it, tap **Stop** to
stop it, or dismiss the offer. The offer lasts up to 30 minutes and goes away if the operator sends another
message or opens Talk again.

What the car shows:

| State | When | Buttons |
|---|---|---|
| Starting | permissions, the voice, the audio | End |
| Listening | waiting for you, or you are talking | Mute, Send, End |
| Thinking | your turn was sent, nothing spoken yet | Mute, Add, End |
| Speaking | the reply is being spoken | Mute, Add, End |
| Muted | the microphone is off, whatever else is happening | Unmute, Send, End |

The bar has EN/IT and Auto/Manual. Auto: a pause (1.5 s by default, the iPhone's voice settings) sends your turn, and
Send sends it sooner. Manual: only Send does, however long you pause. The choice is the iPhone's "Send when I pause"
setting, switched live from either. Add sends what you say next to the reply while it continues. Talking while it
thinks or speaks stops the reply (one word while it thinks in silence, two while it speaks, so its own voice leaking
into the microphone does not), and what you say is answered by a new reply. With two action slots, Mute shares the
action row with Send or Add. With fewer slots, Mute moves to the bar, and a single action slot goes to Send or Add.
The screen shows the conversation state. A start that fails becomes an alert with what is missing, and never asks
the driver to pick up the iPhone. A missing speech model offers Download. The car never shows
a permission prompt or asks for a voice. It uses the instance's voice for the chosen language. If that voice is
missing, CarPlay announces the substitute. It tries the same voice at another quality, then another voice of the
same locale, then the system voice.

When a reply in this conversation shows a route, tap **Route** on the voice screen to open it in Maps on the car screen. Maps still asks
you to tap **Go**. SHAFT leaves the screen and the conversation continues. If Maps interrupts the audio,
`VoiceAudioGraph` resumes it when iOS allows it. A map of places uses the **Map** button. When the car has fewer than
two action slots and shows **Route** or **Map**, Auto/Manual is available in the iPhone's voice settings.
After End, the route is a row of the list, with its title; there the newest answer's route from before the
conversation is offered too.

## The entitlement

CarPlay lists an app only when its signature carries `com.apple.developer.carplay-voice-based-conversation`, which Apple
grants to a team on request; it was granted to this team on 2026-12-01. SHAFT-iOS's entitlements in `project.yml` carry
the key, so every build (Simulator and device) asks for it. The App ID has the capability turned on under Certificates,
Identifiers & Profiles → Identifiers → Additional Capabilities (the App Store Connect API cannot turn it on), and a
provisioning profile made before that refuses the signature: regenerate the App ID's development and App Store
profiles whenever the capability changes. `release-ios.sh --manual-signing` picks up the installed App Store profile.

## Trying it

In Xcode 27, the CarPlay screen is in Device Hub (the Simulator window's External Displays → CarPlay). In Debug,
`SHAFT_DEV_CARPLAY_TALK=<instance>` (as `SIMCTL_CHILD_SHAFT_DEV_CARPLAY_TALK` through `simctl launch`) opens that instance's conversation once the list has
loaded, as a tap on its row would. `SHAFT CarPlay:` log lines record the connection, the list, and each state shown.
The Simulator has no on-device speech recognition, so a real conversation needs an iPhone in a car or a CarPlay head
unit.
