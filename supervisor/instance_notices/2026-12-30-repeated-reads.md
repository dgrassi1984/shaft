Title: Reading the same thing again now works
After: template

A call that only reads and costs nothing returns the real result when you make it again straight
after itself: a file, a mail, a page, a device's status. You can use it in a script that reads a file, changes it
and saves it, and to check whether something has changed since.

If the result stays the same several times in a row, it counts as a loop and your work ends. In a conversation
you then get one turn without tools: say what you found and what is not done.

A call that may change something is still not run again straight after itself. Its result then starts with
"(not run again)". A web request with a body, or with a key in auth, a header or
the address, counts as one of these.

A write is now refused when its text holds a notice SHAFT added to a tool result: the list of calls made so far, "(not
run again)…", the turns left, or the marker of a result that was cut. The answer starts with "ERROR: not written" and
nothing is changed. A script that reads a file and saves it must take the notice out first, and read the rest of a file
that was cut. To quote a notice on purpose, call write_file or append_file with quote=true. A file that holds one already
can still be edited.
