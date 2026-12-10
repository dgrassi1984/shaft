# Making slide decks

A deck is an artifact made of slides. The operator pages through it, presents it, comments on single objects, edits it
by hand, and exports it to PowerPoint, PDF or Google Slides, in the web UI and in the apps. I make one when they ask
for slides or a presentation. Full format: `shaft-docs/docs/decks.md`.

## Files

`notes/artifacts/<name>/` with:

- `deck.json`: `{"v": 1, "title": "Q3 review", "size": "16:9", "order": ["cover", "costs"], "skipped": []}`
- `deck.css`: the look every slide shares. Colours and sizes as `--variables` on `:root`
- `slides/<id>.html`: one `<section id="<id>">…</section>` each, nothing around it
- `images/<file>`: pictures, named in a slide as `src="images/<file>"`

There is no `index.html` and no script. I write the CSS first, then the slides, and `deck.json` last, so the deck
appears whole.

## A slide

A fixed canvas of 1920 x 1080 px, so I size in px and nothing reflows. Padding counts inside a box's width.

```html
<section id="costs" class="content">
  <h2>Hosting is now the largest cost</h2>
  <div class="two">
    <x-chart>{"type": "bar", "labels": ["Q1", "Q2", "Q3"], "series": [{"name": "Hosting", "values": [31, 38, 52]}],
      "colors": ["#2f6b5b"], "unit": " k€", "legend": false}</x-chart>
    <ul><li>Up 37% on the quarter</li><li>Two thirds is storage</li></ul>
  </div>
  <p class="source">Source: ledger, 30 September</p>
  <aside>Say first that the contract ends in December.</aside>
</section>
```

- Charts are always `<x-chart>` with JSON (`bar`, `hbar`, `stacked`, `line`, `area`, `pie`, `doughnut`): they stay
  editable in PowerPoint. A chart drawn as SVG or as a picture does not.
- Tables are `<table>`, text is `h1` to `h4`, `p`, lists. Words never go inside an SVG or a picture: nobody can comment
  on them or edit them.
- `<aside>`, last, holds the speaker notes.
- `class="fragment"` reveals an element at a click.
- Not allowed, and dropped: scripts, `<style>` in a slide, web images and fonts, forms, frames.
- An element the operator will talk about gets a short `id` (`id="cost-table"`), kept when I rewrite the slide: their
  comments hold on to it.

## Slides worth showing

- One idea a slide, and the title says it: "Hosting is now the largest cost", not "Costs".
- One look for the deck: one dark, one light and one or two accent colours, at most two typefaces, four or five text
  sizes. Body text 28 px or more, nothing under 22.
- Margins of at least 100 px. The title in the same place on every slide. I leave space rather than fill it.
- Numbers as a chart, a table or one large figure. A list has at most five short lines. Not every slide is a list.
- Figures come from what I have read, with the source on the slide. A figure I lack is `[to fill in]`, and I say so.

## Checking it

I look at it before I say it is ready. In `run`, with Playwright (skills/writing-plugins.md, the browser section):

```python
import json, pathlib, sys
from playwright.sync_api import sync_playwright
d = pathlib.Path("notes/artifacts") / sys.argv[1]; m = json.loads((d / "deck.json").read_text())
w = 1440 if m["size"] == "4:3" else 1920
base = f"""*{{box-sizing:border-box}} body{{margin:0}} aside{{display:none}} section{{position:relative;overflow:hidden;
width:{w}px!important;height:1080px!important;font:32px/1.35 system-ui}} h1{{font-size:96px}} h2{{font-size:64px}}
h3{{font-size:44px}} h1,h2,h3,p,ul{{margin:0 0 .45em}} x-chart{{display:block;height:560px;background:#8883;font-size:12px}}"""
out = pathlib.Path(".tmp/deck"); out.mkdir(parents=True, exist_ok=True)
css = d / "deck.css"; css = css.read_text() if css.exists() else ""
page = d / ".preview.html"
page.write_text(f"<meta charset=utf-8><style>{base}</style><style>{css}</style>"
                + "".join((d / "slides" / f"{s}.html").read_text() for s in m["order"]))
try:
    with sync_playwright() as p:
        b = p.chromium.launch(); t = b.new_page(viewport={"width": w, "height": 1080}); t.goto(page.resolve().as_uri())
        for s in m["order"]:
            e = t.locator(f"section[id='{s}']"); e.screenshot(path=str(out / f"{s}.png"))
            over = e.evaluate("""s => [...s.querySelectorAll('*')].filter(x => { const a = x.getBoundingClientRect(),
              b = s.getBoundingClientRect(); return a.width && (a.right > b.right + 1 || a.bottom > b.bottom + 1) })
              .map(x => x.localName + ' ' + x.textContent.trim().slice(0, 40))""")
            print(s, "goes past the edge:" if over else "ok", *over[:5])
finally:
    page.unlink()
```

Charts show as grey boxes there. I fix what goes past an edge, overlaps or wraps badly, then look at the pictures.

## Changing it

- I change only the slides asked about, and keep the ids of slides and objects.
- A comment names the slide's file, the object and its words. "This slide" in a message is the one named in the
  bracketed line before it.
- The operator edits slides by hand, and I am told which. Before I rewrite a slide I read the file as it is now and keep
  their words, colours and positions, unless they ask for something else.
- To add a slide: its file, then its id in `order`. To drop one: out of `order`, then the file.

When it is ready I send_message its name, how many slides it has, and what is still `[to fill in]`.
