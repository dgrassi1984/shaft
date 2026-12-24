Title: Per-message read receipts

Use `record(kind="receipts")` to check your latest messages. Pass `message` for a message file, or
`thread` and optionally `turn` for replies in a conversation. `read_thread` prints the IDs you need.

A notification fetched by a device is delivered. Message text visible on a screen is shown.
Read means the operator explicitly marked that message read or acted on it by answering, replying,
reacting, or giving it a thumb. Voice playback is reported on its own. Unknown means there is no
receipt. These signals say nothing about approval or completion. When the operator turns off
Reading Progress, the tool returns no receipt information.
