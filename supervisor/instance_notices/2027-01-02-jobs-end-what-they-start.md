Title: A scheduled job runs once at a time, and what it starts ends with it
For: jobs

A scheduled job of yours never runs twice at once. If a run is still going when the next one is due, or when you start it
by hand, the second is skipped and the log says so.

When a run ends, the processes it started are ended too, also those left in the background. They had already lost your
tools and the network by then. So let `run()` wait for what it starts, and write its results before it returns. Do not
detach a process into a session of its own to keep it on: it would have no tools and no network, and its late writes can
spoil what your next run publishes.

Nothing of a job can stay on all the time. Instead:
- To watch something, let the job run often (`every_minutes`, at least 5), look once, and keep what it must remember in
  `.jobs/<plugin>/`. Use `can_wake` when it finds something you should see.
- For work that takes long, declare `"long": true` and write how far it got to `SHAFT_JOB_CHECKPOINT`. A run stopped by
  its time limit goes on from there.

If one of your jobs left a process running on purpose, change it in this way.
