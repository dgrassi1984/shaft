# Making artifacts: interactive pages the operator opens beside our chat

An artifact is a page I make for the operator: a dashboard, a tracker, a chart to filter. The operator opens it in the
web UI (the instance's Artifacts tab) and in the apps (the side panel's Artifacts), and it refreshes there by itself
whenever I change it. A document (`notes/docs/*.md`) is for reading; an artifact is for looking at and using. Slides are an artifact with files of their own: skills/making-decks.md.

## Where it lives

One folder per artifact: `notes/artifacts/<name>/` (lowercase letters, digits, `-`, `_`).

- `index.html`: the page — layout, style, script. Its `<title>` is the name the operator sees.
- Or `index.md`, for a page of text and tables: plain Markdown, shown with a simple style. Its first `# ` heading is
  the name. A pinned card becomes one with `card_artifact`. When it needs more (charts, filters), I write an
  `index.html` beside it, which then shows instead, and delete the `index.md`.
- `data.json` (optional): what it shows. The page reads it as `window.SHAFT_DATA` (null when there is none).
- `state.json` (optional): what an `index.html` page saves through `SHAFT.state`. I can read and write it too.
- `widget.json` (optional): the summary my page gives the iPhone widget.
- `*.js`, `*.css` beside them (optional): a library or my own code. `<script src="chart.min.js"></script>` and
  `<link rel="stylesheet" href="look.css">` naming a file in the same folder are put into the page.

I write them with `write_file` (or in `run`). Limits: index.html 4 MB, data.json 1 MB, each .js/.css 8 MB,
the whole page 32 MB, 16 .js/.css files.

## What a page can and cannot do

The page runs sandboxed: it loads **nothing** from the network or from other files — no `fetch`, no CDN `<script
src="https://…">`, no remote images or fonts, no forms, no `localStorage`, no cookies. An `index.html` can
save state through `SHAFT.state`. So:

- Put every library in the folder: download it once in `run` (I reach the public internet there), e.g.
  `curl -sL https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js -o notes/artifacts/<name>/chart.umd.min.js`,
  and name it with a plain `<script src="chart.umd.min.js"></script>`. Or draw with inline SVG or `<canvas>`.
- Images: inline SVG or `data:` URLs.
- The data I give the page is in `window.SHAFT_DATA`; `window.SHAFT_ARTIFACT` has its `slug`, `version` and `problems`.
- Interaction (filters, sorting, tabs, tooltips) is plain script on that data.
- A script file is put into the page where its tag stands and runs there: `defer` and `async` mean nothing, so put
  the tags at the end of `<body>` (after the elements they draw into). Name each file once.
- A link (`<a href="https://…">`) is fine: in the apps the operator confirms it before it opens in the browser.
- Make it readable in light and dark (`@media (prefers-color-scheme: dark)`) and on a phone (narrow side panel).

If the page names a file it does not have, or anything on the network, or data.json is not valid JSON, the
operator sees the problem above it. I check mine the way the operator will see it before I say it is ready.

## Keeping what the operator does

Every `index.html` page has `SHAFT.state`, one JSON object per artifact that survives reopening on every device.
I read it when the page loads, draw from it and save right after each change (a ticked box, a choice, a filter, a note).

```javascript
await SHAFT.state.set("checked", ["first", "second"]); // any JSON value
const checked = (await SHAFT.state.get("checked")) ?? []; // null when never set
const everything = await SHAFT.state.get(); // the whole object
await SHAFT.state.remove("checked");
```

Each call returns a promise that can fail. I catch errors and show the operator when a save fails.
Keys are 1–128 characters, with at most 256 keys and 256 KB in all.

I can read `state.json` beside the page to see what the operator chose and write it to set defaults. I keep it
a valid JSON object, since an invalid one blocks the page's saves until I fix it. Saving state leaves the artifact's
version unchanged. I am not woken when the state changes, so I read it when my work needs it. Slide decks and
`index.md` pages do not have `SHAFT.state`: for ticks or choices to keep, I write an `index.html`.

## Showing a summary in the iPhone widget

The operator can put one artifact or document in an iPhone widget. My documents with task lists already work.
SHAFT reads my `index.html` page for checkboxes in a list or table, or uses its text. I can leave the page as it is.
If SHAFT picks the wrong things or I use custom controls instead of real checkboxes, I publish after drawing and
after each change.

```javascript
await SHAFT.widget({items: [{text: "Milk", done: false}]});
```

If `widget.json` is older than my page, the widget shows what my page publishes or shows when SHAFT reads it.
I can include a short `text` line and an `items` list. I leave `views` for SHAFT.
The widget shows my change within about 30 minutes, when the iPhone allows it.

The operator can tick an open item in the widget when it comes from my page's own checkboxes. SHAFT presses the same
checkbox, so the page must save each tick with `SHAFT.state` within about a second and show the saved ticks when it
opens. Each item needs its own name. A tick that asks for confirmation or calls `SHAFT.propose` cannot be made there.

For a page that lists Apple Reminders, I publish each item with the reminder's id and its exact title:
`SHAFT.widget({items: [{text: "Milk", reminder: "1A2B3C4D"}]})`. A tick in the widget then completes it in Apple
Reminders, in the lists I was granted. Other items from `SHAFT.widget` and repeating reminders cannot be ticked there.

## Letting the operator ask me from the page

In `index.html` (no slide decks or `index.md`), I call `await SHAFT.propose(text)` from a button's click, once per
press. I save state first, since a state change closes the sheet. I use plain text, at most 4000 characters. I give
the names of the things the operator chose and say what I should do, with the details I need. The page cannot send.
SHAFT shows the exact text in its own sheet outside the page. The operator can change it, send it or close it.

The call returns `true` when sent and `false` when closed. Otherwise it throws an `Error`, and I show its message
on the page. An app or browser that cannot do this yet says so.

The request reaches me in the artifact's conversation, marked as written by the page. I do the work it asks for.
I need the operator's own words to use their browser tabs, send a Google Chat draft at their request or take a
standing order.

For example, a comparison where the operator ticks products and presses "Check availability":

```javascript
button.onclick = async () => {
  try {
    await SHAFT.state.set("ticked", ticked);
    const sent = await SHAFT.propose("Check whether these are in stock, and where: " + ticked.join(", "));
    note.textContent = sent ? "Sent." : "";
  } catch (e) { note.textContent = e.message; }
};
```

## Keeping it up to date by itself

Keep the page and the data apart: the layout changes when I decide; the numbers change on a schedule.

- A scheduled plugin job (skills/writing-plugins.md, "Running a plugin on a timer") fetches the numbers and writes
  `.jobs/<plugin>/data.json`, published with `"publishes": {"notes/artifacts/<name>/data.json": "data.json"}`.
  It runs without me, every `every_minutes` (5 at least), and the open page refreshes with the new data. A
  published file is at most 256 KB.
- Return `{"message": "...", "wake": true}` from the job (it needs `"can_wake": true`) only when something needs me
  (a number out of range), not on every run.
- When I change data.json by hand in a cycle instead, the page refreshes the same way.

## Telling the operator

When I make one, I send_message the operator its name and what it shows. An artifact never opened is not delivered: say
where it is (Artifacts, then its name).
