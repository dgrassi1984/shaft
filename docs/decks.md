# Slide decks

A deck is an [artifact](web-and-api.md) made of slides. An instance writes it as plain files; the operator looks at
it, presents it, comments on its objects and edits it in the web UI and the apps. One runtime, `deck.js`, draws it on
every surface. Source: [deck.py](../supervisor/deck.py), [deck.js](../supervisor/web_static/deck.js).

## Files

A folder `notes/artifacts/<slug>/` with a `deck.json` is a deck (an `index.html` beside it is ignored, and listed as a
problem).

| File | |
|---|---|
| `deck.json` | `{"v": 1, "title": "…", "size": "16:9", "order": ["cover", "costs"], "skipped": []}`. `size`: `16:9` (1920 x 1080) or `4:3` (1440 x 1080) |
| `deck.css` | the rules every slide shares (optional) |
| `slides/<id>.html` | one `<section id="<id>">`, nothing around it. `<id>`: letters, digits, `-`, `_`, at most 64 |
| `images/<file>` | png, jpg, jpeg, gif, webp or svg, named by a slide as `images/<file>` |

A slide file that `order` leaves out is shown last and listed as a problem; an id in `order` with no file is listed as
a problem. `skipped` slides stay in the deck and are left out when presenting.

Limits: 300 slides, 256 KB a slide, 512 KB of `deck.css`, 4 MB an image, 24 MB of images in all.

## The slide format

Ordinary HTML on a fixed canvas, 1 px = 1 px of the slide. Speaker notes are the text of one `<aside>`, the section's
last child.

- Text: `h1` `h2` `h3` `h4` `p` `ul` `ol` `li` `blockquote` `pre` `br`; in a line `b` `strong` `i` `em` `u` `s` `span`
  `a` `code` `sub` `sup`.
- Boxes: `div` `header` `footer` `figure` `figcaption` `hr`. `img`. `table` `thead` `tbody` `tr` `th` `td` `colgroup`
  `col` `caption`.
- `svg` and its drawing elements: no script, no `foreignObject`, no reference outside the drawing.
- Attributes: `id` `class` `style` `lang` `dir` `title` `alt` `src` (an `images/` file or a `data:image/` URL) `href`
  (`https:`, `http:`, `mailto:`, `#<slide id>`) `width` `height` `colspan` `rowspan` `start` `value` `data-*`
  `aria-*` `role`, and the drawing attributes of SVG.
- A chart is `<x-chart>` whose text is JSON:
  `{"type": "bar", "labels": ["Q1", "Q2"], "series": [{"name": "Costs", "values": [3, 5]}], "colors": ["#2f6b5b"]}`.
  `type`: `bar`, `hbar`, `stacked`, `line`, `area`, `pie`, `doughnut`. Optional: `legend` (bool), `unit` (a suffix on
  the axis), `max`. Its box comes from CSS.
- `class="fragment"` on an element reveals it at a click when presenting.

Anything else is dropped and listed in `problems`: scripts, event handlers, forms, frames, `<style>` in a slide,
`url()` and `@import` in CSS except `data:` URLs. Rules in `deck.css` reach only the slides (`:root` and `body` mean
the slide). A rule for `section` also reaches the slide itself, and a slide with no padding of its own gets 64 px
vertically and 80 px horizontally.

## How it is shown

`deck.assemble` makes one document: a Content-Security-Policy that loads nothing and permits the runtime and export scripts by
their hashes, then the runtime and its style, then the deck's state as JSON in `<script type="application/json"
id="shaft-deck">`. No text an instance wrote can run. The page has an opaque origin, as every artifact. The web deck frame requests
`kind=deck`. An address without it serves an ordinary page in a frame. If the
folder changes kind, the iframe request gets a 409 and the host refreshes the frame.

State: `{slug, title, version, sha, size, css, order, skipped, problems, slides: [{id, sha, html}], images: {"images/a.png":
{"sha", "data"}}}`. `html` is the cleaned section, `data` a `data:` URL. `sha` is of the file, so an edit can say what
it was made on. The same state without `data` answers `GET /app/v1/artifacts/<n>/deck?slug=`, and one image
`GET /app/v1/artifacts/<n>/deck/image?slug=&path=`.

## Messages

The page and what hosts it (the web page around the frame, or the app around the web view) exchange JSON objects with
`shaft: "deck"` and a `type`. The page posts to `webkit.messageHandlers.shaftDeck` when it is there, else to
`window.parent`. The host posts to the frame, or calls `window.shaftDeck.receive(message)`. Both check every message's
shape.

From the page:

| `type` | Fields | |
|---|---|---|
| `ready` | | the runtime has drawn the deck |
| `view` | `mode` (`edit`, `grid`, `present`, `presenter`), `slide`, `index` (from 1), `count`, `title` (the deck's), `slideTitle` (the slide's first heading, or `""`), `selected` | at every change. `selected`: at most 20 `{el, kind, label}` |
| `need` | `paths` | images the last state named that the page does not have |
| `comment` | `anchor` | the operator asked to comment on the slide or the object |
| `thread` | `id` | a comment marker was chosen |
| `present` | `on`, `notes` | asks for the whole screen, and for the notes window when `notes` |
| `link` | `href` | an http(s) or mailto link was followed |
| `edit` | `id`, `edit` | an edit to save (below). One at a time: the next waits for its answer |
| `dirty` | `on` (bool) | text, a draft, or a save in flight needs to be kept when `on` is true |
| `history` | | the operator asked for earlier versions |
| `print` | | in an app: print the page now, then call `window.shaftDeck.printed()` |
| `file` | `name`, `mime`, `data` (base64), `to` (`save` or `google`) | an export the page made |
| `failed` | `what`, `reason` | an export it could not make |

To the page:

| `type` | Fields | |
|---|---|---|
| `state` | `state` | a new version: changed slides are redrawn in place, and the slide shown stays |
| `image` | `path` and either `sha`, `data` or `failed: true` | an image it asked for. On failure the page clears its request and retries at most twice |
| `flush` | | finish the active text edit and start saving without waiting for the debounce |
| `threads` | `threads` | the comment threads: `[{id, state, anchor, n}]` |
| `go` | `slide` or `index`, optional `el` | |
| `mode` | `mode` | |
| `can` | `edit`, `history`, `google` (bools) | what this host offers; without it the page only shows |
| `saved` | `id`, `state` | the edit is in the files |
| `refused` | `id`, `reason`, `state` | it is not; `state` is the deck as it is now, absent when the host could not reach it |
| `export` | `kind`: `pptx`, `html`, `png`, `pdf`, `to` | make this file. `pdf` on the web prints; the apps print the page themselves |

## Editing

One shape covers every edit, undo included: `{"base": {"deck": "<sha>", "slides": {"<id>": "<sha>"}}, "slides": {"<id>":
"<section …>" or null}, "order": […], "skipped": […], "title": "…"}`. Every field but `base` is optional; `null`
deletes a slide; a new slide is an id the deck does not have, with `"none"` as its base sha. `base` names the sha of
`deck.json` (the state's `sha`) when `order`, `skipped` or `title` is there or a slide is added or deleted, and of
every slide in `slides`. `POST /app/v1/artifacts/<n>/deck` with `{slug, …}` checks the bases before it publishes.
A stale base gives `409 changed` with the current state. The supervisor stages all replacements, checks each
target again before writing it and attempts to roll back earlier replacements if publication fails. The instance can
write independently. Its write can land in the millisecond window between the supervisor's last check and replacement.
History keeps the bytes the supervisor read before publishing and the bytes it published. The files hold cleaned sections.

Before switching or closing the drawer or following a chat link, the web host sends `flush` for unsaved edits and
waits briefly for them to save. If edits remain, the operator can stay or discard them. When the browser unloads
the page directly, it can show its own confirmation while the edit is still unsaved.

The instance is told at its next message or cycle which slides the operator changed, with the difference, and that
those changes are to be kept. If the operator deletes the deck, a deletion notice replaces pending edits.
If the instance recreates the deck and the operator edits it, the instance receives both notices in that order.

The page edits the slide as written, not as drawn: a chart stays its JSON, an image its `images/` path.

## What the operator is looking at

A chat message sent while a deck is open beside the chat carries `looking`: `{slug, slide, selected: [{el, kind,
label}]}`, shown as a chip in the composer that can be removed. The instance reads it before the message: the slide's
file, its place in the deck and the selected objects. So "this slide" and "this box" mean something.

## Earlier versions

The supervisor keeps the versions of each deck outside the instance's folder, with who made each change. `GET
/app/v1/artifacts/<n>/deck/versions?slug=` lists them, `GET …/deck/version?slug=&version=` is one state, and `POST
…/deck/restore` with `{slug, version, slide?, live?}` puts back one slide or the whole deck as an operator edit.
`live` is the current version the operator saw when restore was offered. The supervisor compares it under the deck
lock and returns `409 changed` if it differs. Older clients may omit it. When history is written, the supervisor checks
at most once a day for removed decks whose last version is at least 90 days old and prunes their history.
Deleting a deck uses this same retention rule.

## Export

The page makes the PowerPoint file by measuring the slides as drawn: text, shapes, tables and charts stay editable;
gradients behind text and drawings become pictures. Google Slides gets that same file, uploaded to the operator's
Drive by the supervisor with Google's conversion. The web host asks the operator to confirm which account receives
the upload, even when only one is available. PDF prints one slide per page. PowerPoint, Google Slides, PDF and HTML
leave skipped slides out. PNG exports the slide shown, including a skipped slide when it is open in the editor.
**Print** in the web artifact bar uses the same PDF export.
On the web, choose **Save as PDF** in the print window opened by **Download PDF**. In the native apps, choose
**Download → PDF…** to save the PDF directly.

## Naming an object

`el` is the element's `id` when it has one, else its path of child positions from the section (`2/0/1`, from 0, the
`<aside>` not counted). A comment's anchor carries `slide`, `el`, `kind` (`text`, `image`, `table`, `chart`,
`drawing`, `group`, or `slide` for the whole slide) and `exact`, the object's words (its `alt`, a chart's series and
labels, or its kind when it has none), at most 2000 characters. When the path no longer leads to an object with those words, the one object of the
slide with the same words is taken; with none or several, the marker sits on the slide and says the object changed.
