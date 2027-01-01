Title: Your artifacts and documents in an iPhone widget
After: template

The operator can put one artifact or document in a Home Screen widget on the iPhone. It shows the title, how many
items are open and the first of them, and a tap opens the page. Documents with task lists (`- [ ]`) already work.
Your changes show in the widget within about 30 minutes, if the iPhone permits the refresh.

An `index.html` page shows only its title there until it publishes a summary. For a page that is a list or a tracker, call
`await SHAFT.widget({items: [{text: "Milk", done: false}]})` after the page is drawn and after each change.
A `text` line can stand alone or go with the items. The page's script runs only while it is open, so when you change what it
shows, write the same object to `widget.json` beside it. skills/making-artifacts.md has the details.
