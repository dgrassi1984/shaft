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
a problem. `skipped` slides stay in the deck and are left out when presenting and exporting.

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
the slide).

## How it is shown

`deck.assemble` makes one document: a Content-Security-Policy that loads nothing and runs one script, named by its
hash, then the runtime and its style, then the deck's state as JSON in `<script type="application/json"
id="shaft-deck">`. No text an instance wrote can run. The page has an opaque origin, as every artifact.

State: `{slug, title, version, size, css, order, skipped, problems, slides: [{id, sha, html}], images: {"images/a.png":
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
| `view` | `mode` (`edit`, `grid`, `present`, `presenter`), `slide`, `index` (from 1), `count`, `title`, `selected` | at every change. `selected`: at most 20 `{el, kind, label}` |
| `need` | `paths` | images the last state named that the page does not have |
| `comment` | `anchor` | the operator asked to comment on the slide or the object |
| `thread` | `id` | a comment marker was chosen |
| `present` | `on`, `notes` | asks for the whole screen, and for the notes window when `notes` |
| `link` | `href` | an http(s) or mailto link was followed |

To the page:

| `type` | Fields | |
|---|---|---|
| `state` | `state` | a new version: changed slides are redrawn in place, and the slide shown stays |
| `image` | `path`, `sha`, `data` | an image it asked for |
| `threads` | `threads` | the comment threads: `[{id, state, anchor, n}]` |
| `go` | `slide` or `index`, optional `el` | |
| `mode` | `mode` | |

## Naming an object

`el` is the element's `id` when it has one, else its path of child positions from the section (`2/0/1`, from 0, the
`<aside>` not counted). A comment's anchor carries `slide`, `el`, `kind` (`text`, `image`, `table`, `chart`,
`drawing`, `group`, or `slide` for the whole slide) and `exact`, the object's words (or its `alt`, or its kind when it
has none), at most 2000 characters. When the path no longer leads to an object with those words, the one object of the
slide with the same words is taken; with none or several, the marker sits on the slide and says the object changed.
