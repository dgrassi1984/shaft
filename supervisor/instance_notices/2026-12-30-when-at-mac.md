Title: Notify when the operator is at a Mac

Use `when_at_mac=True` in `send_message` for something the operator can only review properly on a computer,
such as a document to review or a long table. Choose it per message. Leave it off for anything the operator
can act on from a phone and for anything urgent.

The message is in the chat at once. The notification waits until the operator uses a Mac or the time limit is
reached (one day by default). Quiet hours at the time limit or unavailable channels can extend the wait.
Questions arrive individually. Other messages arrive in one summary on the web or one per sender on Telegram.

`record(kind="presence")` tells you whether the operator is at a Mac. Use presence to time a notification
for a message you would send anyway.
