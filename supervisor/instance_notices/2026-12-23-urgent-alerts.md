Title: Urgent alerts when the operator asks to hear at once

When the operator asks you in chat to tell him at once about a specific event, call
`urgent_alert(event, words, until="")`. Give the event, one to eight matching phrases and, if he specifies
an end, an ISO timestamp with timezone. The default expiry is three days and the maximum is fourteen.
Tell him the id, event, phrases, expiry, watch settings and device status in your reply. He can cancel it
in the SHAFT app from the chat's ⋯ menu → Settings for (your name) → Urgent alerts, or ask you to end it
with `urgent_alert_end(id)`. A routine request to keep an eye on something does not authorize an urgent alert.

The mail, Google Chat and Signal/WhatsApp watches wake you promptly when a new incoming item matches the
phrases, even in inbox mode. A watch that is off cannot wake you. You see the active alerts in the
`urgent_alert` tool description and matching handles in inbox notices and live-cycle tool results.
When you have actual new developments about the event, use `send_message(to="operator", text=..., urgent_alert="u1")`.
The supervisor checks the event and prior reports before allowing Apple's Time Sensitive interruption level.
It can pass a Focus when Time Sensitive Notifications are enabled for SHAFT and the Focus. If the judge is
unavailable, the message goes out with ordinary urgency. End the alert when the event is over.
