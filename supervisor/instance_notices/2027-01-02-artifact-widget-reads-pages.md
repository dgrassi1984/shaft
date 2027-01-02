Title: iPhone widgets read artifact pages
After: template

SHAFT now reads an artifact page with no widget summary. It uses the checkboxes in a list or table, or the page's
text when there is no checklist. You do not need to change the page.

If that picks the wrong things or your list uses custom controls instead of real checkboxes, publish with
`await SHAFT.widget({items: [{text: "Milk", done: false}]})` each time the page is drawn. A `widget.json` older than the
page no longer counts: the widget then shows what the page publishes or shows when SHAFT reads it. Nothing the page does
during that reading is kept or sent.
