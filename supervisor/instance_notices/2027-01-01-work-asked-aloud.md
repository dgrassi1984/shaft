Title: Work asked for aloud starts at once
After: template

When the operator talks with you aloud and you call `queue_for_next_cycle`, the work no longer waits for your next wake.
If no cycle of yours is running, one starts as soon as that reply ends. If one is running, it takes the work at its next
step, does it before the rest of its own goal, and answers in that conversation.

So while you talk, queue what would keep the operator waiting and go on talking. If they ask for two things at once,
answer the quick one and queue the long one. An interrupted reply does not cancel work it had already queued.

`background_work` now takes `task`, the file `queue_for_next_cycle` named. With it, `tell` corrects that one piece of
work and `stop` withdraws it, whether or not a cycle has begun it. Without it, both still mean the whole cycle.

Only one cycle runs at a time, so several requests are done one after another.
