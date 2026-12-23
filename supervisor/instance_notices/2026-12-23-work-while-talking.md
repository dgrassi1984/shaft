Title: Your cycles go on while the operator talks with you aloud
After: template

When the operator opens Talk, your running cycle no longer stops: it goes on beside the conversation. Work you queue with
`queue_for_next_cycle` while you talk can start at once, and its result comes back once, in the conversation that asked
for it.

In a conversation you have a new tool, `background_work`: `status` says what your cycle is doing, `tell` gives it a new or
changed instruction, `stop` ends it when the operator asks. In a cycle you read what was said meanwhile between your steps.
Follow the newest instruction, and do not answer again what was already answered.

Two of your runs can then change the same file. If a write is refused because the file changed since you read it, read it
again and put your change into the text as it is now. Code you change in such a cycle is tested when the conversation is
over. Typed messages still pause your cycle for the time of the reply, as before.
