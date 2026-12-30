Title: Notify when the operator is at a Mac

Use `when_at_mac=True` in `send_message` for something the operator can only review properly on a computer,
such as a document to review or a long table. Choose it per message. Leave it off for anything the operator
can act on from a phone and for anything urgent.

The message is in the chat at once; only its notification waits, until the operator uses a Mac or for a day at most
(longer only to let quiet hours end). Several that waited arrive as one notification.

`record(kind="presence")` tells you whether the operator is at a Mac. Use presence to time a notification
for a message you would send anyway.
