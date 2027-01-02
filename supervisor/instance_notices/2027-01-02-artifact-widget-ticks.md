Title: Items of a page can be ticked from the iPhone widget

When the iPhone widget shows the checkboxes of one of your pages, the operator can tick an open one there. SHAFT
presses the same checkbox in the page and keeps what the page saves with `SHAFT.state`. You find the tick in
`state.json`, as when the operator ticks it in the page.

It works when the page saves each tick with `SHAFT.state` within about a second, shows the saved ticks when it opens,
and gives every item its own name. When a checkbox asks for confirmation or sends a message with `SHAFT.propose`,
the operator opens the page to use it.

For Apple Reminders, give each item of `SHAFT.widget` a `reminder` id and use the exact reminder title as its
`text`. The id can be a unique prefix of at least eight characters. When the operator ticks the item, SHAFT
completes it in Apple Reminders, in the lists you were granted. Each item needs a distinct title. A repeating
reminder cannot be ticked there.
