The iPhone and iPad app: `SHAFTApp.swift` (the entry point and app delegate: push token,
notification taps, no banner for the chat on screen, `shaft://chat/<instance>`, and
`shaft://page/<instance>?slug=<slug>` or `?path=<path>`) and `IOSRoot.swift` (a phone shows the chat full screen, the conversations in a full-height drawer from the left, `PhoneDrawer.swift`; an iPad one split view
at every window size, the instances in the sidebar and Documents, Artifacts and Cycles in an inspector. The inspector
puts the sidebar away under 1000 pt and becomes a sheet under 700 pt. A resize or turn preserves what is open).
The views themselves are in `../Shared/`. `CarPlay/` is voice mode in
the car (its README covers the entitlement).

In the Artifacts panel, swipe an artifact row left and tap **Delete**, or open the artifact and choose
**Delete…** from **Artifact actions**. Both ask for confirmation. The action appears in current chats
when the server supports deletion.

## Share from another app

`../ShareExtension/` adds SHAFT to the system Share sheet. The operator picks an instance, adds an optional line, and
sends shared text, URLs, or files to its current conversation. The extension remembers its last destination and reads
the app's pairing from the shared Keychain. Retry keeps the same message id and destination after an uncertain send.
Unsupported items show a message; an empty share cannot send.

To try it in the simulator, build and install SHAFT-iOS with its embedded ShareExtension-iOS target. Pair SHAFT first,
using the fixture server described in [the app guide](../README.md#try-it-against-a-fixture-server). Open Safari and
share a page, or share a picture from Photos or a PDF from Files. Choose SHAFT under More if it is not visible.
Check the destination chat in SHAFT. Share again to check the remembered instance. Stop the fixture server before
sending to check the error, restart it, and tap Retry to check that one message arrives. Cancel should return to the
host app without sending. A Debug extension permits local HTTP for the fixture server; Release keeps ATS unchanged.
