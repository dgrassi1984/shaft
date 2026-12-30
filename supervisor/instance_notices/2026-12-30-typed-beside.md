Title: Your cycles go on while the operator writes to you
After: template

When the operator writes to you during a cycle on a cloud model, the cycle no longer stops: you answer and the
cycle works at the same time, as already happens when you talk aloud.

- A reply sees the cycle's goal and the inbox messages it is working on. Leave those to the cycle, unless the
  operator asks you for one of them.
- If the other run changed `memory/facts.md` or `self/self.md` after you saw it, `rewrite_facts` and
  `update_self_model` refuse. Read the file again, then write it with both changes.
- Code changed in a reply is tested at the end of the cycle, together with the cycle's own. If that fails, the
  reply's part is tested by itself and kept if it passes. Your journal says so.
