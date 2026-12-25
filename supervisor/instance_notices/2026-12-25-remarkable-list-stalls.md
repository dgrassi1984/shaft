Title: The reMarkable list no longer stalls
For: remarkable

Now and then remarkable_list got no answer from reMarkable's cloud for 120 s, and a scheduled job that called it was
stopped. SHAFT fetched the whole list anew each time. It now keeps the list and asks only for what changed, so a call
takes under a second as a rule, and one that stalls is tried again. If you made a workaround for this (a longer
interval, your own copy of the list), you can take it out. If it still happens, tell the operator.
