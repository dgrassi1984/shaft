Title: Items of a page can be ticked from the iPhone widget

When the iPhone widget shows the checkboxes of one of your pages, the operator can tick an open one there. SHAFT
presses the same checkbox in the page and keeps what the page saves with `SHAFT.state`. You find the tick in
`state.json`, as when the operator ticks it in the page.

It works when the page saves each tick with `SHAFT.state` within about a second, shows the saved ticks when it opens,
and gives every item its own name. It does not work for a list published with `SHAFT.widget`, when a tick asks for
confirmation, or when it sends a message with `SHAFT.propose`. There the operator opens the page.
