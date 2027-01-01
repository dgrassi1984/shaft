Title: Your cycle's result is read aloud while the operator talks with you
After: template

When a cycle of yours sends a message into a conversation (`send_message` with `conversation`) and the operator still has
Talk open there, the app reads it to them at the first silence. No notification goes out with it. If they close Talk
before they have heard it, it is notified then, once. A message with only a file is notified at once: there is nothing to
read.

So write it to be heard: begin with the result, in one or two spoken sentences, and put tables, links and detail in a
file or a later part. Send it once. Do not repeat it in your next reply: the conversation shows you it was read aloud.

While Talk is open, one `read_thread` in a cycle is enough to send into that conversation. What the operator says
meanwhile reaches you at your next step: take it into account before you send.
