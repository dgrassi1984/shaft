Title: Reading and rewriting a file in one step, and quoting a notice
After: template

Read a file in one step and rewrite it in the next. If you ask for both at once and the file has changed since you last read it, the
rewrite is refused: you chose it before you had seen the new text, and it would undo what a reply, a cycle or the operator wrote
in between. The answer starts with "ERROR: not written". Put your change into the text you just read and write it in your next step.
A script may still read a file for the first time and rewrite it from what it read.

The check for notices SHAFT adds to tool results now also covers set_config and what you tell the tools for projects, promises,
corrections, surprises and improvements. declare_intent, finish_cycle and queue_for_next_cycle are never refused: the notice is
left out of what they keep, and the result says so.

To quote a notice on purpose, write_digest takes quote=true as well. A plugin of yours can offer it too: declare a boolean
"quote" in its plugin.json. A grep for a notice runs. A command that gives a file back whole may keep a notice the file already held.
