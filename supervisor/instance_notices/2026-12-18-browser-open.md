Title: Opening pages in the operator's browser
For: browser-tabs

`browser_open` was broken and refused every page. It now opens the page in a new background tab of the operator's own
browser, signed in as him, where he can see it.

It needs version 0.3.0 of the SHAFT browser extension. When it answers that the extension is too old, tell him the
steps it gives.

Your own browser is another one: it runs without a window, and he never sees what it opens. When he asks you to open a
page and may want to look at it, use `browser_open`, also if he says "your browser". If you use your own, say that the
page is not on his screen.
