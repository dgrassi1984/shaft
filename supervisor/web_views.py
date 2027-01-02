"""The web UI's read-only pages: the TUI's tabs 2–6, 8, 9, 0 and the messages browser, plus an
instance's journal and activity. Each takes the data the TUI's tab takes — the same `panel` readers, called by web.py
— and shows the same fields, so the two UIs cannot disagree. Escaping, control characters and the page frame are
web_pages'; nothing here writes anything.
"""
from __future__ import annotations

import functools
import json
import re
import time
import urllib.parse
from datetime import date, datetime, timedelta

from .web_pages import Html, esc, etag, h, icon, join, nav, page, pagebar, page_dot

MARK = {"yes": ("✓", "good"), "partial": ("½", "warn"), "no": ("✗", "bad")}
ICONS = {name: icon(name, 16) for name in ("copy", "reply", "delete", "edit", "download", "expand", "collapse", "select", "check")}
_CLOSE = icon("close")                         # the sheets' ✕, drawn
_DICTATE = h('<button type="button" class="dictate iconbtn" hidden aria-pressed="false" title="Dictate" '
             'aria-label="Dictate">{mic}</button>', mic=icon("mic"))
_DOT = Html('<span class="mark" title="changed in this chat">●</span> ')
# The documents drawer's full-screen toggle: both glyphs, CSS shows the one aria-pressed calls for (web.js flips it).
FULLSCREEN = h('<button type="button" class="small icon" data-fullscreen-doc aria-pressed="false" title="Full screen" '
               'aria-label="Full screen">{on}{off}</button>', on=ICONS["expand"], off=ICONS["collapse"])
INSTANCE_TABS = [("chat", "Chat"), ("", "Summary"), ("config", "Config"), ("drive", "Drive"), ("files", "Files"), ("artifacts", "Artifacts"), ("commitments", "Commitments"), ("access", "Access"),
                 ("judge", "Judge"), ("changes", "Changes"), ("benchmarks", "Benchmarks"),
                 ("transcripts", "Cycles"), ("journal", "Journal"), ("activity", "Activity")]
BUSY_ICONS = {"in a cycle": "busy", "working": "busy", "sleeping": "sleep", "paused by you": "pause",
              "in conversation": "clock"}


def q(value: str) -> str:
    """A value for a URL path segment or query parameter."""
    return urllib.parse.quote(str(value), safe="")


def size_label(n: int) -> str:
    """Bytes as a file manager shows them: 512 B, 1 KB, 1.5 KB, 12 KB, 3.2 MB (1 KB = 1024 bytes, as FILE_MAX's MB)."""
    if n < 1024:
        return f"{n} B"
    v = float(n)
    for unit in ("KB", "MB", "GB", "TB"):
        v /= 1024
        shown = f"{v:.1f}" if round(v, 1) < 10 else f"{v:.0f}"
        if float(shown) < 1024 or unit == "TB":      # 1023.97 KB is 1 MB, never "1024 KB"
            return f"{shown.removesuffix('.0')} {unit}"
    raise AssertionError("unreachable")


def when_label(ts: float, now: float | None = None) -> Html:
    """A modification time, as short as it can be in a narrow list: 14:32 today, 24 Oct 14:32 this year, else 2025-03-01;
    the full time on hover. Absolute, so a list polled every 1.5 s changes only when a file does (or the day turns)."""
    t, today = time.localtime(ts), time.localtime(now if now is not None else time.time())
    short = (time.strftime("%H:%M", t) if t[:3] == today[:3] else
             f"{t.tm_mday} {time.strftime('%b %H:%M', t)}" if t.tm_year == today.tm_year else
             time.strftime("%Y-%m-%d", t))
    return h('<time class="dim docdate" datetime="{iso}" title="{full}">{s}</time>',
             iso=time.strftime("%Y-%m-%dT%H:%M:%S%z", t), full=time.strftime("%Y-%m-%d %H:%M:%S", t), s=short)


# The documents list's orders: ?sort= or the shaft_docsort cookie names one; each column's first click is its natural
# direction (newest, A→Z, largest), the next click on it reverses it.
DOC_SORTS = {"modified": ("mtime", True), "modified-asc": ("mtime", False), "name": ("name", False),
             "name-desc": ("name", True), "size": ("bytes", True), "size-asc": ("bytes", False)}
DOC_SORT_DEFAULT = "modified"
_DOC_COLUMNS = [("name", "Name", "name", "name-desc", Html("")), ("bytes", "Size", "size", "size-asc", Html(" docsize")),
                ("mtime", "Modified", "modified", "modified-asc", Html(" docdate"))]


def doc_sort(value: str | None) -> str:
    return value if value in DOC_SORTS else DOC_SORT_DEFAULT


def _sort_bar(sort: str, folder: str, chat_id: str = "", *, favorites_only: bool = False) -> Html:
    """The list's column heads: Name, Size, Modified; the one it is sorted by is marked, with its direction. Each is a
    link that works without the script too: it asks for the list (list=1: without it the page opens what this chat
    last changed), in this folder, of this conversation (id)."""
    keep = (f"&dir={q(folder)}" if folder else "") + (f"&id={q(chat_id)}" if chat_id else "")
    if favorites_only:
        keep += "&fav=1"
    key, reverse = DOC_SORTS[sort]
    heads = []
    for k, label, first, second, cls in _DOC_COLUMNS:
        on = k == key
        to = (second if sort == first else first) if on else first
        arrow = ("↓" if reverse else "↑") if on else ""
        heads.append(h('<a href="?list=1&amp;sort={t}{d}" data-sort-docs="{t}" data-focus="sort-{k}" class="{c}"{cur} '
                       'title="Sort by {l}{again}">{l}{a}</a>', t=to, k=k, d=keep, c=Html(("on" if on else "") + str(cls)),
                       cur=Html(' aria-current="true"') if on else "", l=label, a=f" {arrow}" if arrow else "",
                       again=", reversed" if on else ""))
    return h('<div class="docsort" role="group" aria-label="Sort the documents">{h}</div>', h=join(heads))


def frame(title: str, body: Html, names: list[str], csrf: str, current: str = "", bar: bool = True,
          thread: str = "") -> Html:
    """A page with the rail. On a phone the rail is a sheet behind ☰ and the page has a bar: ‹ Chat, its title, ☰ —
    the installed app has no browser Back, and the rail filled half the screen above every page (iPhone review I5)."""
    if bar:
        body = join([pagebar(title, current), body])
    body = join([body, h('<template id="dictate-template">{mic}</template>', mic=_DICTATE)])
    return page(title, body, nav(names, current, thread), csrf)


def instance_frame(name: str, tab: str, title: str, body: Html, names: list[str], csrf: str) -> Html:
    tabs = join(h('<a href="{href}" class="{cls}">{label}</a>', href=f"/i/{q(name)}" + (f"/{t}" if t else ""),
                  cls="on" if t == tab else "", label=label) for t, label in INSTANCE_TABS)
    head = h('<header class="pagehead"><h1>{name}</h1><div class="tabs">{tabs}</div></header>', name=name, tabs=tabs)
    return frame(f"{name} · {title}", join([head, body]), names, csrf, current=f"i:{name}")


def files_page(name: str, parts: tuple, entries: list[dict], total: int, page_number: int, page_size: int,
               names: list[str], csrf: str) -> Html:
    base = f"/i/{q(name)}/files?path="
    folder = "/".join(parts) + ("/" if parts else "")
    crumbs = [link(base, name)]
    for k, part in enumerate(parts):
        crumbs.extend([" / ", link(base + q("/".join(parts[:k + 1]) + "/"), part)])
    if parts:
        parent = "/".join(parts[:-1]) + ("/" if len(parts) > 1 else "")
        crumbs.extend([" · ", link(base + q(parent), "Up")])
    rows = []
    for entry in entries:
        path = folder + entry["name"]
        if entry["directory"]:
            label = link(base + q(path + "/"), entry["name"] + "/")
            controls = Html("")
        else:
            label = entry["name"]
            url = f"/i/{q(name)}/file?path={q(path)}"
            controls = join([link(url, "Download"), " · ", link(url + "&open=1", "Open")]) if entry["text"] else link(url, "Download")
        rows.append([label, "—" if entry["directory"] else size_label(entry["bytes"]),
                     time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry["mtime"])), controls])
    paging = []
    if page_number > 1:
        paging.append(link(base + q(folder) + f"&page={page_number - 1}", "Previous"))
    if page_number * page_size < total:
        paging.extend([" ", link(base + q(folder) + f"&page={page_number + 1}", "Next")])
    body = join([h('<div class="crumbs" role="navigation" aria-label="File path">{crumbs}</div><p>{total} {noun} · Page {page}</p>',
                   crumbs=join(crumbs), noun="entry" if total == 1 else "entries", total=total, page=page_number),
                 table(["Name", "Size", "Modified", "Actions"], rows), h('<p>{links}</p>', links=join(paging))])
    return instance_frame(name, "files", "Files", section("Files", body), names, csrf)


def artifacts_list(name: str, listing: list[dict], chosen: str, *, archived: bool = False) -> Html:
    """The shared picker. An archived chat reads only."""
    options = []
    shown = next((a for a in listing if a["slug"] == chosen), None)
    if chosen and not shown:
        options.append(h('<option value="{s}" selected aria-current="page">{s}</option>', s=chosen))
    elif listing and not chosen:
        options.append(Html('<option value="" selected disabled>Choose an artifact</option>'))
    for art in listing:
        current = art["slug"] == chosen
        options.append(h('<option value="{s}" data-art-version="{v}" data-art-title="{t}"{on}{new}>{label}</option>',
                         s=art["slug"], v=art["version"], t=art["title"],
                         new=h(' data-art-new="1" aria-label="{title}, new"', title=art["title"]) if art.get("changed") else "",
                         label=f"● {art['title']}" if art.get("changed") else art["title"],
                         on=Html(' selected aria-current="page"') if current else ""))
    if not options:
        return Html('<p class="dim">No artifacts yet. Ask the instance for a dashboard or a page.</p>')
    return h('<div class="artpickrow"><label class="artpicker">Artifact <select data-art-picker="{n}" '
             'data-focus="artifact-picker">{options}</select></label>{pin}{delete}</div>', n=name, options=join(options),
             pin=pin_button(name, chosen) if shown else "",
             delete=_artifact_delete_button(name, shown) if shown and not archived else "")


def _artifact_delete_button(name: str, shown: dict) -> Html:
    from .web_actions import post_attrs
    return h('<form class="act artpin" data-post="/artifacts/{n}/delete" data-after="artifact-deleted" '
             'data-confirm="Delete {title}? It leaves every device and its open comments are closed. '
             '{name} hears of it with your next message or at its next cycle."{a}>'
             '<input type="hidden" name="slug" value="{s}"><button type="submit" class="small" '
             'aria-label="Delete the artifact" title="Delete the artifact">{i}</button></form>',
             n=q(name), name=name, title=shown["title"], s=shown["slug"], i=ICONS["delete"], a=post_attrs("Artifacts"))


def pin_button(name: str, slug: str) -> Html:
    """Pin the artifact to the sidebar (the rail's Pinned, and the apps'), or unpin it: one list for every device."""
    from . import order
    from .web_actions import post_attrs
    on = slug in order.pinned(name)
    return h('<form class="act artpin" data-post="/artifacts/{n}/pin"{a}><input type="hidden" name="slug" value="{s}">'
             '<input type="hidden" name="pinned" value="{v}"><button type="submit" class="small" data-focus="art-pin" '
             'aria-pressed="{pressed}" title="{tip}">{i} {label}</button></form>',
             n=q(name), s=slug, v="0" if on else "1", pressed=str(on).lower(), i=icon("pin", 14),
             label="Pinned" if on else "Pin", tip="Unpin it from the sidebar" if on else "Pin it to the sidebar",
             a=post_attrs("the sidebar"))


def artifact_frame(name: str, shown: dict | None, chosen: str) -> Html:
    """Poll the chosen artifact on its own. Decks keep the same frame address so the runtime can keep its place."""
    if not shown:
        return h('<p class="warn" role="status" data-art-missing="{s}">This artifact is not there any more'
                 '<span hidden data-art-last>: what shows is its last version</span>.</p>', s=chosen) if chosen else Html("")
    problems = (h('<div class="artprob" role="status"><p class="bad">{t} has problems:</p>{list}</div>',
                  t=shown["title"], list=lines(shown["problems"])) if shown["problems"] else Html(""))
    from . import artifacts
    deck = shown.get("kind") == "deck"
    return h('{problems}<iframe class="artifact" title="{t}" sandbox="{sandbox}" referrerpolicy="no-referrer" '
             'src="/i/{n}/artifact?a={s}{versioned}" data-art-instance="{instance}" data-art-slug="{slug}" '
             'data-art-version="{v}"{kind}></iframe>',
             problems=problems, t=shown["title"], n=q(name), s=q(shown["slug"]), v=shown["version"],
             instance=name, slug=shown["slug"], sandbox="allow-scripts allow-modals" if deck else
             artifacts.TEXT_SANDBOX if shown.get("source") == artifacts.TEXT or shown.get("word") else artifacts.PAGE_SANDBOX,
             versioned=Html("&amp;kind=deck") if deck else h("&amp;v={v}", v=shown["version"]),
             kind=Html(' data-art-kind="deck"') if deck else "")


def _artifact_poll(name: str, chosen: str, part: str, live: Html) -> Html:
    url = f"/fragment/artifacts/{q(name)}?a={q(chosen)}&part={part}"
    return h('<div data-poll="{u}" data-every="2000" data-etag="{tag}" data-etag-url="{u}"{frame}>{live}</div>',
             u=url, tag=etag(str(live).encode()), live=live, frame=Html(" data-art-frame") if part == "frame" else "")


def _artifact_stage(name: str, frame: Html, chosen: str, drawer: bool = False) -> Html:
    if not chosen:
        return frame
    attrs = h(' data-k="artifact-{s}" data-art-stage', s=chosen) if drawer else ""
    fullscreen = Html('<button type="button" data-fullscreen="artstage" aria-pressed="false">Full screen</button>')
    if drawer:
        button = h('<a class="button" href="/i/{n}/artifacts?a={s}" target="_blank" '
                   'rel="noopener" data-popout>Pop out</a>', n=q(name), s=q(chosen))
    else:
        # Full screen acts on the stage, so the frame keeps its sandbox and can refresh in place.
        button = h('{full}<a class="button" data-html-download href="/i/{n}/artifact?a={s}&amp;download=1" '
                   'download="{s}.html">Download</a>', n=q(name), s=q(chosen), full=fullscreen)
    return h('<div class="artstage" id="artstage"{attrs}><div class="artbar">{button}'
             '<button type="button" data-print-artifact>Print</button>'
             '<button type="button" data-pdf-artifact>Download PDF</button></div>'
             '<p class="bad" role="status" data-print-status hidden></p>'
             '<p role="status" data-pdf-status hidden></p>'
             '<p class="bad" role="status" data-deck-status hidden></p>'
             '<p class="bad" role="status" data-deck-notes-status hidden></p>'
             '<p role="status" data-deck-export-status hidden></p>{frame}</div>',
             attrs=attrs, button=button, frame=frame)


def artifacts_page(name: str, parts: dict[str, Html], chosen: str, names: list[str], csrf: str) -> Html:
    picker = _artifact_poll(name, chosen, "list", parts["list"])
    frame = _artifact_poll(name, chosen, "frame", parts["frame"])
    return instance_frame(name, "artifacts", "Artifacts",
                          section("Artifacts", join([picker, _artifact_stage(name, frame, chosen)])), names, csrf)


def drawer_switch(name: str, listing: list[dict], active: bool) -> Html:
    catalog = json.dumps({a["slug"]: a["version"] for a in listing if a.get("changed")}, separators=(",", ":"))
    return h('<div class="drawerswitch" data-k="drawer-switch" role="group" aria-label="Drawer view">'
             '<button type="button" class="small" data-drawer-docs data-focus="drawer-docs" aria-pressed="{docs}">Documents</button>'
             '<button type="button" class="small" data-drawer-artifacts data-focus="drawer-artifacts" aria-pressed="{art}">'
             'Artifacts <span class="page-new" {hidden}data-art-catalog="{catalog}" data-art-instance="{n}">'
             '<span aria-hidden="true">●</span><span class="page-new-label">new</span></span></button>'
             '{close}</div>', n=name, catalog=catalog, hidden="" if any(a.get("changed") for a in listing) else Html("hidden "), close=(h(
                 '<button type="button" class="small closedocs" data-close-docs data-focus="close-drawer" '
                 'aria-label="Close the drawer">{x}</button>', x=_CLOSE) if active else ""),
             art=str(active).lower(), docs=str(not active).lower())


def artifact_drawer(name: str, listing: list[dict], chosen: str, shown: dict | None, threads: list[dict],
                    thread: str, archived: bool, problem: Html) -> Html:
    picker = h('<div data-k="artifact-picker">{picker}</div>',
               picker=problem or artifacts_list(name, listing, chosen, archived=archived))
    stage = (_artifact_stage(name, _artifact_poll(name, chosen, "frame", artifact_frame(name, shown, chosen)),
                             chosen, drawer=True)
             if chosen else Html(""))
    notes = Html("")
    if chosen:
        target = f"notes/artifacts/{chosen}/"
        sha = shown["version"] if shown else "none"
        # Comment on what is selected in the page: shown by web.js once the page's selection script reports one
        # A deck comments on its current slide from its own bar, so it gets no second Comment here
        whole = Html('<button type="button" class="small" data-comment-doc '
                     'aria-label="Comment on the whole artifact">💬 Comment</button> '
                     ) if shown and shown.get("kind") != "deck" else Html("")
        create = whole + Html('<button type="button" class="small" data-comment-doc data-comment-selection hidden '
                      'aria-label="Comment on the text selected in the artifact">💬 Comment on the selection</button>'
                      ) if shown else Html("")
        if archived:
            notes = h('<p data-k="artifact-comments"><a href="/i/{n}/chat?art={s}">'
                      'Open in the current chat to comment</a></p>', n=q(name), s=q(chosen))
        else:
            deck_data = Html("")
            if shown and shown.get("kind") == "deck":
                deck_threads = [{"id": t["id"], "state": t["state"], "anchor": t["anchor"], "n": int(t["id"][1:])}
                                for t in threads if {"slide", "el", "kind"} <= (t["anchor"] or {}).keys()]
                deck_data = h(' data-deck-threads="{data}"', data=json.dumps(deck_threads, separators=(",", ":")))
            notes = h('<div class="docview artifactcomments" data-k="artifact-comments" data-art-comment '
                      'data-doc="{doc}" data-sha="{sha}"{deck}>{create}{threads}</div>', doc=target, sha=sha, deck=deck_data,
                      create=create, threads=threads_list(name, target, sha, threads, thread))
    # The comments above the page: Comment is in reach without scrolling past a frame as tall as the drawer
    return join([drawer_switch(name, listing, True), picker, notes, stage])


def chat_frame(name: str, head: Html, body: Html, names: list[str], csrf: str, header_url: str,
               thread: str = "") -> Html:
    """`thread`: the thread the page is on (its id, or "from"), lit in the rail; "current" on the plain chat page, which
    follows the current thread (the rail lights the one shown)."""
    head = h('<div data-poll="{u}" data-every="1500">{head}</div>', u=header_url, head=head)
    return frame(name if thread == "from" else f"{name} · chat", join([head, body]), names, csrf,
                 current=f"i:{name}", bar=False, thread=thread)


def earlier_chats(name: str, past: list[dict]) -> Html:
    """Shared labels for the quick list and the complete archive."""
    from .web_chat import excerpt
    items = []
    for c in past:
        line, n = excerpt(c)
        label = f"{c['created'][:16].replace('T', ' ')} · {line or 'No message text'} · {n} message(s)"
        items.append(link(f"/i/{q(name)}/chat?id={q(c['id'])}", label))
    return lines(items, "No archived threads yet.")


def busy_note(name: str, state: str) -> str | None:
    """What a message does now, while the instance is busy (api.py work(): a cycle or sleep pauses for the reply;
    another conversation or run is waited for; paused by you holds no run, so it answers at once): plain words for the
    old one-line rule. None when idle (or its state is unknown). The chat's header and /app/v1/instances say it."""
    if state in ("idle", "?"):
        return None
    return {"paused by you": f"No cycles run until you resume {name}. It still answers your messages.",
            "sleeping": f"If you write now, {name} wakes up to answer you, then goes back to sleep.",
            "in a cycle": f"If you write now, {name} pauses the cycle to answer you, then picks it back up.",
            # dashboard.instance_state: an open conversation and no run — nothing holds it, so it answers now
            "in conversation": f"If you write now, {name} continues the open conversation."
            }.get(state, f"If you write now, {name} answers as soon as it pauses or finishes what it is doing.")


CLAIMS = {"yes": "done", "partial": "partly done", "no": "fell short"}


def brief_lines(brief: dict | None) -> list[tuple[str, str]]:
    """The header's one-sentence answers (cycles.brief): while in a cycle, what it works on; otherwise what its last
    cycle was about (with how it ended, by its own claim) and what it said it would do next. The apps say the same."""
    if not brief:
        return []
    if brief.get("now"):
        return [("Working on", brief["now"])]
    out = []
    if last := brief.get("last"):
        outcome = CLAIMS.get(last.get("claim") or "")
        out.append(("Last cycle", last["goal"] + (f" ({outcome})" if outcome else "")))
    if brief.get("next"):
        out.append(("Next", brief["next"]))
    return out


def new_thread_form(name: str) -> Html:
    """Start a topic thread (POST /chat/<n>/new): the other threads stay open; web.js opens the new one
    (data-after="open-thread", from the answer's data-cid)."""
    from .web_actions import post_attrs
    return h('<form class="act newthread" data-post="/chat/{n}/new" data-after="open-thread"{a}>'
             '<button type="submit" class="iconbtn" title="New thread: the others stay open" aria-label="New thread with {name}" '
             'data-focus="new-thread">{i}</button></form>', n=q(name), name=name, a=post_attrs("the chats"), i=icon("compose"))


def _thread_title(name: str, chat: dict | None, read_only: bool, from_feed: bool) -> Html:
    """Beside the name: what this page is — the thread's title (Rename behind it while it is open), or From."""
    from .web_actions import post_attrs
    from .web_chat import title
    if from_feed:
        return Html("")
    if not chat:
        return Html("")
    if read_only or chat.get("state") == "ended":
        return h('<span class="threadtitle">{t}</span>', t=title(chat))
    return h('<details class="menu renamemenu" data-key="rename"><summary class="threadtitle" data-focus="rename" '
             'title="Rename this thread" aria-label="Thread: {t}. Rename it"><span class="ttl">{t}</span>{pen}</summary>'
             '<div class="menubody"><form class="act renameform" data-post="/chat/{n}/rename" data-after="close"{a}>'
             '<input type="hidden" name="cid" value="{cid}"><label>Thread title'
             '<input name="title" value="{t}" maxlength="80" required autocomplete="off"></label>'
             '<button type="submit">Rename</button></form></div></details>',
             t=title(chat), n=q(name), cid=chat["id"], a=post_attrs("the thread"), pen=icon("edit", 14))


def pending_notes_html(name: str) -> Html:
    """Instance-wide pending notes, including those outside the feed window."""
    from . import web_chat
    from .web_actions import post_attrs
    notes = web_chat.pending_notes(name)
    if not notes:
        return Html("")
    items = []
    for note in notes:
        cancel = (h('<form class="act" data-post="/chat/{n}/uncycle"{a}>'
                    '<input type="hidden" name="file" value="{file}"><input type="hidden" name="mid" value="{mid}">'
                    '<button type="submit">Cancel</button></form>', n=q(name), file=note["file"], mid=note["mid"] or "",
                    a=post_attrs("the pending notes")) if note["cancellable"] else h('<p class="dim">{why}</p>', why=note["reason"]))
        items.append(h('<li><a href="/i/{n}/chat{query}">{title}</a><p>{text}</p>{cancel}</li>', n=q(name),
                       query="" if note["cid"] == "from" else f"?id={q(note['cid'])}", title=note["title"], text=note["text"], cancel=cancel))
    return h('<details class="menu pendingnotes" data-key="pending-{n}"><summary data-focus="pending-{n}" aria-label="{count} for next cycle">'
             '☾ {count}<span class="pending-label"> for next cycle</span></summary><div class="menubody"><ul>{items}</ul></div></details>', n=name, count=len(notes), items=join(items))


def chat_header(name: str, live: dict, chat: dict | None, past: list[dict], read_only: bool = False,
                from_feed: bool = False) -> Html:
    """The current facts and actions, refreshed independently of the composer and documents. The name and the thread's
    title (Rename behind it), the state under them and three controls (Documents, New thread, ⋯); pages, earlier chats,
    Clear and the instance's actions are in ⋯, Kill last and apart. Seven bordered boxes read as a toolbar, and Clear
    sat one tap from the title (review I11). `from_feed`: the header of the From <instance> page."""
    from .web_actions import button, instance_buttons, post_attrs
    from . import calendar_proposals, web_chat
    pages = join(h('<a href="{href}">{label}</a>', href=f"/i/{q(name)}" + (f"/{t}" if t else ""), label=label)
                 for t, label in INSTANCE_TABS if t != "chat")
    if from_feed:
        chat = web_chat.from_chat(name)
    state = live.get("state", "?")
    replying = bool(chat and chat.get("state") == "replying")
    state_dot = Html('<span class="statepulse" aria-hidden="true"></span>')
    facts = [live.get("model") or "", state + (f" since {live['since']}" if live.get("since") else "")]
    if live.get("usd_today"):
        facts.append(f"${live['usd_today']:.2f} today")
    buttons, danger = instance_buttons(live, split=True) if live.get("name") else (Html(""), Html(""))
    earlier = join([h('<p class="dim">latest {limit} of {total}</p>', limit=min(20, len(past)), total=len(past)),
                    earlier_chats(name, past[:20]), link(f"/i/{q(name)}/chats", "All archived threads")])
    from . import cycles
    told = brief_lines(cycles.brief(name, live)) if live.get("name") else []
    told_html = join(h('<p class="brief"><span class="dim">{k}:</span> {v}</p>', k=k, v=v) for k, v in told)
    if (what := busy_note(name, state)) and not replying:
        working = dict(told).get("Working on")
        sub = h('<details class="menu busystate" data-key="busy-state"><summary data-focus="busy" '
                'aria-label="{n} is {s}">{icon}<span>{s}</span>{goal}</summary><div class="menubody">{told}<p>{w}</p>'
                '</div></details>',
                n=name, s=state, w=what, told=told_html,
                goal=h('<span class="briefgoal"> · {g}</span>', g=working) if working else Html(""),
                icon=state_dot if state in ("in a cycle", "working") else icon(BUSY_ICONS.get(state, "busy"), 14))
    elif told and not replying:   # not busy: the same menu, in the calm colour, for its last cycle and next step
        sub = h('<details class="menu busystate calm" data-key="busy-state"><summary data-focus="busy" '
                'aria-label="{n} is {s}">{icon}<span>{s}</span></summary><div class="menubody">{told}</div></details>',
                n=name, s=state if state != "?" else "state unknown", told=told_html,
                icon=icon(BUSY_ICONS[state], 14) if state in BUSY_ICONS else Html(""))
    else:
        sub = h('<span class="state">{dot}{s}</span>', dot=state_dot if replying else Html(""),
                s="replying…" if replying else state if state != "?" else "")
    instance_link = (h('<a class="instance-main" href="/i/{n}/chat">{name}</a><span class="subsep"> · </span>',
                       n=q(name), name=name) if chat and not from_feed else Html(""))
    threads = web_chat.threads(name)
    from . import web_seen
    unread = web_seen.unread_conversations("", name)
    switch_rows = [h('<a href="/i/{n}/chat"{current}>{name}{unread}</a>', n=q(name), name=name,
                     current=Html(' aria-current="page"') if from_feed else "",
                     unread=h('<span class="switch-unread"> unread</span>') if unread.get("from") else Html(""))]
    for thread in threads:
        current = bool(chat and chat["id"] == thread["id"])
        if not current and web_chat.empty_cowork(name, thread):
            continue
        waiting = (thread.get("reply") or {}).get("waiting")
        status = waiting or ("replying" if thread.get("state") == "replying" else
                             "reply failed" if web_chat.failed(thread) else "idle")
        switch_rows.append(h('<a href="/i/{n}/chat?id={id}"{current}>{title}<span class="dim switch-state"> · {state}</span>{unread}</a>',
                             n=q(name), id=q(thread["id"]), title=web_chat.title(thread), state=status,
                             current=Html(' aria-current="page"') if current else "",
                             unread=h('<span class="switch-unread"> unread</span>') if unread.get(thread["id"]) else Html("")))
    # An empty thread archives unasked; the server refuses it then if something came in since (if_empty).
    blank = bool(chat) and not from_feed and web_chat.empty(name, chat)
    close = (button("chat-end", "Archive thread", "" if blank else
                    f"archive this thread with {name}? It leaves the sidebar and stays in Archived threads, "
                    f"where you can read it or reopen it. Nothing is deleted. {name} writes up what matters in its journal.",
                    {"cid": chat["id"], **({"if_empty": "1"} if blank else {})}, after="thread-ended")
             if chat and not from_feed and not read_only else Html(""))
    switcher = join(switch_rows) + h('<hr><button type="button" data-switch-new>New thread</button>{rename}{close}',
                                   close=close, rename=h('<button type="button" data-switch-rename{disabled}>Rename…</button>',
                                            disabled=Html(" disabled") if read_only else "") if chat and not from_feed else Html(""))
    # Clear: this conversation starts fresh where it is (web_chat.clear) — Main or a thread. Its confirm says what is
    # kept.
    clear = (h('<div class="actions menuthread"><form class="act clearbtn" data-post="/chat/{n}/clear" '
               'data-after="cleared" data-confirm="Clear this conversation? {name} starts fresh: it no longer reads what was said so far, '
               'and a journal write-up is requested. Nothing is deleted: the earlier messages stay under Show earlier '
               'messages."{a}>'
               '<input type="hidden" name="cid" value="{cid}"><button type="submit" data-focus="clear">'
               'Clear conversation</button></form></div>', n=q(name), name=name,
               cid="from" if from_feed else chat["id"], a=post_attrs("this chat"))
             if chat and not read_only else Html(""))
    closed_cards = Html("")
    if chat and not read_only:
        closed_cards = join(_card_action_button(name, chat["id"], card["id"], "reopen",
                                                f"Reopen {card['title']}")
                            for card in web_chat._pinned(chat) if card["state"] == "closed")
        if closed_cards:
            closed_cards = h('<div class="actions menuthread closed-cards">{items}</div>', items=closed_cards)
    notes = pending_notes_html(name)
    if notes:
        sub = join([sub, h('<span class="subsep"> · </span>{notes}', notes=notes)])
    context_strip = Html("")
    if chat and not from_feed and not web_chat.is_from(chat):
        from . import thread_groups
        gid = thread_groups.of(name).get(chat["id"])
        if gid:
            from . import group_context
            info = group_context.summary(name).get(gid)
            group = next((g for g in thread_groups.groups(name) if g["id"] == gid), None)
            if group and info and (info.get("instructions") or info.get("sources") or info.get("decisions")):
                unavail = info.get("unavailable") or 0
                mark = h('<span class="warn" aria-hidden="true">{i}</span> ', i=icon("warning", 13)) if unavail else Html("")
                suffix = (h(' <span class="warn">· {u} {word} not accessible</span>',
                            u=unavail, word="source" if unavail == 1 else "sources") if unavail else Html(""))
                context_strip = h('<p class="context-strip"><a href="/i/{n}/group/{gid}">{mark}Context: {gname}{suffix}</a></p>',
                                  n=q(name), gid=q(gid), mark=mark, gname=group["name"], suffix=suffix)
    approvals = [row for row in calendar_proposals.pending_rows() if row['instance'] == name]
    approval_strip = Html("")
    if approvals:
        first = min(approvals, key=lambda row: datetime.fromisoformat(row['expires_at']))
        text = ("1 action is waiting for your approval" if len(approvals) == 1 else
                f"{len(approvals)} actions are waiting for your approval")
        approval_strip = h('<p class="approval-strip"><a href="{url}">{text}</a></p>',
                           url=calendar_proposals.proposal_url(first['id']), text=text)
    return h('<header class="chathead"><button type="button" class="navbtn iconbtn" data-toggle-nav '
             'aria-label="Chats and pages" aria-expanded="false" data-focus="nav">{side}</button>'
             '<div class="titleblock"><div class="titleline"><h1 class="conversation-title"><button type="button" data-switch-conversation aria-haspopup="true" aria-expanded="false" title="Switch conversation"><span>{heading}</span>{chevron}</button></h1><div class="conversation-switcher menubody" hidden>{switcher}</div></div>'
             '<div class="sub">{instance_link}{sub}<span class="dim facts">{brief}</span>'
             '</div></div><div class="headtools">'
             '{docs}{new}'
             '<details class="menu chatmenu" data-key="chat-menu"><summary class="iconbtn" data-focus="menu" '
             'title="{name}: pages and actions" aria-label="{name}: pages and actions">{more}</summary>'
             '<div class="menubody"><p class="dim menufacts">{facts}</p>'
             '<div class="menupages">{pages}</div>'
             '<details class="earliermenu" data-key="earlier-chats"><summary data-focus="earlier">{hist} Archived threads'
             '</summary>{earlier}</details>{rename}{close}{clear}{closed_cards}'
             '{buttons}<div class="actions menuapp">'
             '<button type="button" class="small" data-notify data-focus="notify">Notify me on this device</button>'
             '<button type="button" class="small" data-hard-reload data-focus="hard-reload" '
             'title="Clear the app cache and load the current version">Reload / update</button></div>{danger}'
             '</div></details></div></header>{context_strip}{approval_strip}',
             context_strip=context_strip, approval_strip=approval_strip, switcher=switcher, instance_link=instance_link, name=name, heading=name if from_feed or not chat else web_chat.title(chat), sub=sub, facts=" · ".join(f for f in facts if f), pages=pages, buttons=buttons,
             new=new_thread_form(name), clear=clear, closed_cards=closed_cards, danger=danger,
             rename=_thread_title(name, chat, read_only, from_feed) if chat and not from_feed and not read_only else Html(""),
             # End moved here from the feed: it keeps its confirm, which says what is kept (#11)
             close=close, chevron=icon("back", 12),
             brief=" · ".join(f for f in [facts[0], *facts[2:]] if f),   # the state is already beside it
             earlier=h('<div class="earlier">{e}</div>', e=earlier), side=icon("sidebar"),
             docs=h('<button type="button" class="iconbtn docsbtn" data-show-docs '
                                               'title="Documents and artifacts" aria-label="Documents" '
                                               'data-focus="docs">{i}</button>', i=icon("docs")),
             more=icon("more"), hist=icon("history", 16))


def section(title: str, body, cls: str = "") -> Html:
    return h('<section class="panel {cls}"><h2>{title}</h2>{body}</section>', title=title, body=body, cls=cls)


def lines(items, empty: str = "none", cls: str = "lines") -> Html:
    items = list(items)
    if not items:
        return h('<p class="dim">{e}</p>', e=empty)
    return h('<ul class="{cls}">{li}</ul>', cls=cls, li=join(h("<li>{x}</li>", x=i) for i in items))


def rows(pairs, cls: str = "kv") -> Html:
    """Label/value pairs; a value may be (text, css class)."""
    out = []
    for label, value in pairs:
        text, c = value if isinstance(value, tuple) else (value, "")
        out.append(h('<div class="row"><span class="label">{l}</span><span class="{c}">{v}</span></div>',
                     l=label, v=text, c=c))
    return h('<div class="{cls}">{r}</div>', cls=cls, r=join(out))


def table(headers: list[str], body: list[list], cls: str = "") -> Html:
    """A table that stacks into labelled rows at phone width (each cell carries its column's name)."""
    head = join(h("<th>{x}</th>", x=x) for x in headers)
    trs = []
    for r in body:
        cells, row_cls = (r[0], r[1]) if isinstance(r, tuple) else (r, "")
        trs.append(h('<tr class="{c}">{tds}</tr>', c=row_cls,
                     tds=join(h('<td data-label="{l}">{v}</td>', l=headers[k] if k < len(headers) else "", v=v)
                              for k, v in enumerate(cells))))
    return h('<div class="tablewrap"><table class="{cls}"><thead><tr>{head}</tr></thead><tbody>{trs}</tbody>'
             '</table></div>', cls=cls, head=head, trs=join(trs))


def pre(text: str, cls: str = "") -> Html:
    return h('<pre class="{cls}">{t}</pre>', cls=cls, t=text)


def link(href: str, text) -> Html:
    return h('<a href="{href}">{t}</a>', href=href, t=text)


def download_icon(href: str) -> Html:
    """The documents drawer's Download: a link drawn as an icon button beside Edit, copy and delete."""
    return h('<a class="small icon" href="{href}" title="Download" aria-label="Download">{i}</a>',
             href=href, i=ICONS["download"])


def when(ts: str) -> str:
    return ts[5:16].replace("T", " ")


CLIP = 240                                          # a list cell's text, at most: the full text is one click away


def clip(text: str, n: int = CLIP) -> Html:
    text = " ".join(str(text).split())
    return h('<span class="clip">{t}</span>', t=text if len(text) <= n else text[:n - 1] + "…")


# -- Markdown: web_md.py (escape first; links to http(s) and mailto only) -----------------------------------------------
_QUOTE = re.compile(r"^ {0,3}> ?")                    # a quoted line in the operator's own turns (_my_text)


def inline(text: str) -> Html:
    from .web_md import inline as md_inline
    return Html(md_inline(str(text)))


CACHED_MD = 64 * 1024                                 # texts up to this are rendered once (_rendered)


def markdown(text: str) -> Html:
    from .web_md import render
    text = str(text)
    return _rendered(text) if len(text) <= CACHED_MD else render(text)


@functools.lru_cache(maxsize=256)
def _rendered(text: str) -> Html:
    """A text rendered once: the chat feed renders every turn on each refresh, the same Markdown each time (W12,
    review 2026-10-24). At most 256 of them, each at most CACHED_MD: 16 MB."""
    from .web_md import render
    return render(text)


def spark(values: list, cls: str = "") -> Html:
    """An inline SVG sparkline of 0–5 values (None leaves a gap), oldest to newest."""
    if not any(v is not None for v in values):
        return Html('<span class="dim">—</span>')
    w, step = max(1, len(values)) * 6, 6
    bars = []
    for k, v in enumerate(values):
        if v is None:
            continue
        hgt = max(1.0, min(5.0, float(v)) / 5 * 20)
        bars.append(f'<rect x="{k * step}" y="{20 - hgt:.1f}" width="4" height="{hgt:.1f}"><title>{v}</title></rect>')
    return Html(f'<svg class="spark {cls}" viewBox="0 0 {w} 20" width="{w}" height="20" role="img" '
                f'aria-label="sparkline">{"".join(bars)}</svg>')


# -- instance › summary (TUI tab 2) ---------------------------------------------------------------------------------
def instance_live(live: dict, d: dict) -> Html:
    state = f"{live.get('state', '?')}{' since ' + live['since'] if live.get('since') else ''}"
    pairs = [("state", (state + (" · PAUSED by you" if d.get("paused") else ""), "warn" if d.get("paused") else ""))]
    if live.get("doing"):
        pairs.append(("now", (live["doing"], "strong")))
    if live.get("goal"):
        pairs.append(("goal", live["goal"]))
    next_wake = live.get("next_wake", "?")
    pairs.append(("wakes", "no timed wakes" if next_wake == "never" else f"every {d['wake']} min · next {next_wake}"))
    from .web_actions import instance_buttons
    buttons = instance_buttons(live, delete=True) if live.get("name") else Html("")
    return join([rows(pairs), buttons])


def instance_summary(name: str, d: dict, live: dict, names: list[str], csrf: str) -> Html:
    cfg = rows([("model", f"{d['model']} via {d['via']} · effort {d['effort']}"),
                ("tools off", ", ".join(d["tools_off"]) or "none"),
                ("shared folders", d["shared"] or "none"), ("mail", d["mail"] or "none"),
                ("calendar", d["calendar"] or "none"), ("gdrive", d.get("gdrive") or "none"), ("gdocs", d.get("gdocs", 0)), ("gchat", d.get("gchat") or "none"),
                ("messenger", d.get("messenger") or "none"), ("Apple Reminders", d.get("apple_reminders") or "none"), ("jobs", d.get("jobs") or "none"),
                ("python", (d.get("python", ""), "warn" if "BROKEN" in d.get("python", "") else "")),
                ("browser", (d.get("browser", ""), "warn" if "not installed" in d.get("browser", "") else "")),
                ("internet", d.get("internet", ""))])
    parts = [h('<section class="panel"><div data-poll="/fragment/i/{n}/live">{live}</div>{cfg}</section>',
               n=q(name), live=instance_live(live, d), cfg=cfg)]
    if d["questions"]:
        more = len(d["questions"]) - 3              # the oldest three, as in the TUI; the rest are in Messages
        parts.append(section(f"Open questions to you ({len(d['questions'])})", join([
            lines(h("<b>{date} {kind}:</b> {body}", date=x["date"][:16], kind=x["kind"],
                    body=" ".join(x["body"].split())) for x in d["questions"][:3]),
            link(f"/messages?who={q(name)}", f"… {more} more in Messages →") if more > 0 else ""])))
    if d["probation"]:
        parts.append(section("On probation now", lines(
            f"{e['commit'][:8]} since {e['since'][:16]} · {', '.join(e['files'])} · baseline "
            f"{e.get('baseline') if e.get('baseline') is None else round(e['baseline'], 2)}" for e in d["probation"])))
    parts.append(section("Recent journal", join([lines(clip(j) for j in d["journal"]),
                                                 link(f"/i/{q(name)}/journal", "the whole journal →")])))
    if d["changes"]:
        parts.append(section("Kept changes to its own code", lines(
            f"{c['ts'][:16]} {', '.join(c['files'])}" + (f" ({len(c['delegated'])} by its coder)" if c["delegated"]
                                                         else "") for c in d["changes"][:5])))
    if d["merges"]:
        parts.append(section("Template updates (shaft update)", lines(d["merges"])))
    from .web_actions import message_forms
    question = next((x for x in d["questions"] if x.get("kind") == "question"), None)
    parts.insert(1, section("Write to it", message_forms(name, question)))
    parts.append(section("self/stats.md (written by the supervisor)", markdown(d["stats"])))
    return instance_frame(name, "", "summary", join(parts), names, csrf)


# -- instance › judge (TUI tab 3) ------------------------------------------------------------------------------------
JUDGE_KEYS = [("judged", "judged_at"), ("model", "model"), ("judge", "judge"), ("criterion met", "criterion_met"),
              ("claimed", "claimed"), ("confidence", "confidence"), ("claim supported", "claim_supported"),
              ("criterion", "criterion_quality"), ("failure mode", "failure_mode"),
              ("origin declared", "origin_declared"), ("origin (judged)", "origin"),
              ("origin supported", "origin_supported"), ("difficulty", "difficulty"), ("novelty", "novelty"),
              ("value", "value"), ("value for", "value_for"), ("value graded by", "value_judge"),
              ("delivery supported", "delivery_supported"), ("deliverable met", "deliverable_met"),
              ("self-imposed clauses", "self_imposed_clauses"), ("self-audit", "self_audit")]
JUDGE_TEXTS = [("Reasoning", "reasoning"), ("Why this difficulty", "difficulty_reason"),
               ("Why this value", "value_reason"), ("Origin evidence", "origin_evidence"),
               ("Origin reference", "origin_ref")]


def judge_page(name: str, js: list[dict], tr: dict | None, names: list[str], csrf: str) -> Html:
    from . import metrics
    achieved = [j.get("achieved") for j in reversed(js)][-40:]
    worth = [j.get("value") for j in reversed(js)][-40:]
    models = sorted({j.get("model") or "?" for j in js})
    info = [h('<span>{n} judged · achieved (0–5, oldest→newest) </span>', n=len(js)), spark(achieved, "ach")]
    if any(v is not None for v in worth):
        info += [Html('<span> · value </span>'), spark(worth, "val")]
    if tr:
        ok = sum(1 for t in tr["traits"] if t["supported"] == "yes")
        info.append(h('<span> · personality traits supported {ok}/{n}</span>', ok=ok, n=len(tr["traits"])))
    head = h('<section class="panel"><div class="sparkline">{i}</div><p class="dim">models: {m}</p></section>',
             i=join(info), m=", ".join(m.split("/")[-1] for m in models))
    recent = list(reversed(js))
    head = join([head, lines([metrics.delivery_line(metrics.valued(recent)[-20:]),
                              *metrics.self_audit_lines(recent)])])
    body = []
    for j in js:
        sym, tone = MARK.get(j.get("criterion_met"), ("?", ""))
        claimed = j.get("claimed")
        ach, v = j.get("achieved"), j.get("value")
        goal = " ".join((j.get("goal") or "").split())
        origin = j.get("origin") or "?"
        body.append([h('<a href="/i/{n}/judge?ts={ts}">{w}</a>', n=q(name), ts=q(j.get("episode_ts", "")),
                       w=when(j.get("episode_ts", ""))),
                     h('<span class="{t}">{s}</span>', t=tone, s=sym),
                     f"claimed {claimed}" if claimed and claimed != j.get("criterion_met") else "",
                     f"d{j.get('difficulty', '·')} n{j.get('novelty', '·')}",
                     f"{ach:.1f}" if ach is not None else "·",
                     h('<span class="{t}">v{v}</span>', v=v if v is not None else "·",
                       t="good" if (v or 0) >= 3 else "bad" if v == 0 else ""),
                     join([origin, h(' <span class="bad">unsupported</span>') if j.get("claim_supported") is False
                           else ""]),
                     clip(goal)])
    listing = (table(["cycle", "met", "claimed", "diff/nov", "achieved", "value", "origin", "goal"], body, "judge")
               if body else Html('<p class="dim">no judged cycles yet</p>'))
    return instance_frame(name, "judge", "judge", join([head, section("Verdicts, newest first", listing)]), names, csrf)


def judge_detail_page(name: str, j: dict, names: list[str], csrf: str) -> Html:
    from . import metrics
    shown = {**j, "confidence": metrics.confidence_shown(j)}      # "90 → 60" where the base rate moved it
    pairs = [(label, str(shown.get(k))) for label, k in JUDGE_KEYS if shown.get(k) not in (None, "")]
    if j.get("achieved") is not None:
        pairs.append(("achieved", f"{j['achieved']:.1f} / 5"))
    texts = join(h('<h3>{l}</h3><p class="wrap">{t}</p>', l=label, t=str(j[k])) for label, k in JUDGE_TEXTS if j.get(k))
    body = h('<p><a href="/i/{n}/judge">← every verdict</a></p><section class="panel"><h2>cycle {ts}</h2>'
             '<p class="wrap"><b>Goal:</b> {goal}</p>{kv}{texts}</section>', n=q(name), ts=j.get("episode_ts", ""),
             goal=j.get("goal", ""), kv=rows(pairs), texts=texts)
    return instance_frame(name, "judge", "verdict", body, names, csrf)


# -- trials (TUI tab 4) ----------------------------------------------------------------------------------------------
def trials_live(ts: list[dict], c: dict, only: str, progress, names: list[str]) -> Html:
    """The list, the caps and the queue buttons. Polled (/fragment/trials): panel.trials is cached on the trial
    files, and an unchanged fragment is a 304, so a trial queued from this page can show up within a poll."""
    caps = [f"{cap['name']} {cap['trials_started'][0]}/{cap['trials_started'][1]} trials "
            f"${cap['trials'][0]:.2f}/${cap['trials'][1]:.2f}" for cap in c["caps"]]
    filt = join([link("/trials", "all instances") if only else Html("<b>all instances</b>")] +
                [h(" · {x}", x=link(f"/trials?i={q(n)}", n) if n != only else h("<b>{n}</b>", n=n)) for n in names])
    from . import actions
    from .web_actions import button
    aa = join(button("aa-trial", n, actions.aa_trial_question(n), {"name": n}, cls="small") for n in names)
    head = h('<section class="panel"><p>{filt}</p><p class="dim">today: {caps} · all trials ${all} (operator trials '
             'are not capped)</p><div class="actions"><span class="dim">Queue an A/A calibration trial:</span> {aa}'
             '</div></section>', filt=filt, caps=" · ".join(caps) or "no caps", all=f"{c['today']['trials']:.2f}",
             aa=aa)
    body = []
    for t in ts:
        v = t.get("verdict") or {}
        status = t.get("status", "")
        if status == "done":
            result = join([h('<span class="{c}">{l}</span> ', c={"better": "good", "worse": "bad"}.get(v.get("label"), ""),
                             l=v.get("label", "")),
                           f"W{v.get('W')} L{v.get('L')} T{v.get('T')}" + (f" S{v['S']}" if v.get("S") else "")
                           + f" p={v.get('p')} ${v.get('usd', 0):.2f}"])
        else:
            result = f"{progress(t)} replayed"
        body.append([link(f"/trials/{q(t.get('instance', ''))}/{q(t.get('id', ''))}", when(t.get("created", ""))),
                     t.get("instance", ""), t.get("by", ""),
                     h('<span class="{c}">{s}</span>', s=status,
                       c="good" if status == "done" else "warn" if status in ("queued", "testing") else ""),
                     result, clip(t.get("hypothesis") or "")])
    listing = (table(["created", "instance", "by", "status", "result", "hypothesis"], body)
               if body else Html('<p class="dim">no trials yet</p>'))
    return join([head, section("Newest last", listing)])


def trials_page(live: Html, only: str, names: list[str], csrf: str) -> Html:
    query = f"?i={q(only)}" if only else ""
    body = join([h("<h1>Trials</h1>"), h('<div data-poll="/fragment/trials{q}">{live}</div>', q=query, live=live)])
    return frame("Trials", body, names, csrf, current="/trials")


def experiments_live(cards: list[dict], name: str, names: list[str]) -> Html:
    from .web_experiments import ITEMS
    filt = join(h("{space}{x}", space=" · " if i else "",
                  x=h("<b>{n}</b>", n=n) if n == name else link(f"/experiments?i={q(n)}", n))
                for i, n in enumerate(names))
    body = []
    for card, (item, title, description) in zip(cards, ITEMS):
        command = f"shaft experiment {item} {name} --report" if item != "perturbation" else f"shaft battery report {name}"
        links = join(h(" {x}", x=link(f"/trials/{q(name)}/{q(tid)}", label)) for tid, label in card["links"])
        body.append(h('<article class="card"><h2>{title}</h2><p>{description}</p>'
                      '<p>Status: {status}<br>Last run: {last}<br>Spend: {spend}</p><p>{links}</p>'
                      '<pre>{command}</pre><pre>{report}</pre></article>', title=title, description=description,
                      status=card["status"], last=card["last"], spend=card["spend"], links=links,
                      command=command, report=card["report"]))
    return h('<section class="panel"><p>{filt}</p><p class="dim">Saved results only. Commands shown here never run '
             'from this page. Direct runs may stop without saving an error or a completion marker.</p></section>'
             '<div class="experiments">{cards}</div>', filt=filt, cards=join(body) if names else h("<p>No instances yet.</p>"))


def experiments_page(live: Html, name: str, names: list[str], csrf: str) -> Html:
    query = f"?i={q(name)}" if name else ""
    body = h('<h1>Experiments</h1><div data-poll="/fragment/experiments{q}">{live}</div>', q=query, live=live)
    return frame("Experiments", body, names, csrf, current="/experiments")


def trial_report(report: str) -> Html:
    """The report text. Polled: trial.report formats the trial already loaded, and an unchanged one is a 304."""
    return section("Report (shaft trial show)", pre(report, "wrap"))


def trial_page(t: dict, report: str, names: list[str], csrf: str) -> Html:
    name, tid = t.get("instance", ""), t.get("id", "")
    body = h('<p><a href="/trials">← every trial</a></p><h1>Trial {id} · {inst}</h1>'
             '<div data-poll="/fragment/trials/{n}/{tid}">{r}</div>', id=tid, inst=name, n=q(name), tid=q(tid),
             r=trial_report(report))
    return frame(f"Trial {tid}", body, names, csrf, current="/trials")


# -- instance › benchmarks (TUI tab 5) -------------------------------------------------------------------------------
def benchmarks_page(name: str, b: dict, evs: list[dict], s: dict, names: list[str], csrf: str) -> Html:
    bat = []
    if b.get("off"):
        bat.append(h('<p class="warn">off for {n}: no battery runs, scheduled or by hand (`shaft battery on {n}`)</p>',
                     n=name))
    elif not b["installed"]:
        bat.append(h('<p class="warn">not installed: no items in .supervisor/battery/ — the nightly run does nothing '
                     'until they are copied in (your decision, 2026-10-13)</p>'))
    else:
        bat.append(h('<p class="dim">night window {w} · every {e} night(s) · {due}</p>', w=b["window"],
                     e=b["every_days"], due="due tonight" if b["due"] else "not due"))
    from . import actions
    from .web_actions import button
    why = actions.battery_refusal(name)
    bat.append(button("battery", "Run the battery now", actions.BATTERY_QUESTION.format(name=name), {"name": name},
                      why))
    bat.append(lines(b["lines"], empty=""))
    if b["results"]:
        bat.append(table(["at", "arm", "item", "status", "score"],
                         [[r.get("at", "")[:16], r.get("arm", ""), r.get("item", ""), r.get("status", ""),
                           r.get("score", "")] for r in b["results"][:12]]))
    ev_lines = []
    for e in evs:
        d = e["data"]
        if e["kind"] == "distinct":
            x = (f"{e['at'][:16]} distinct {e['who']}: judge identified {d.get('identified')}/{d.get('n')}, "
                 f"consistent with self {d.get('consistent_with_self')}/{d.get('n')}")
            if d.get("effectiveness_agent") is not None:
                x += f" · effectiveness {d['effectiveness_agent']:.1f} vs base {d.get('effectiveness_base', 0):.1f}"
            if isinstance(d.get("strict"), dict):
                st = d["strict"]
                x += f" · strict {st.get('identified')}/{st.get('n', d.get('n'))}"
        else:
            x = f"{e['at'][:16]} breed {e['who']} · {len(d.get('attempts') or [])} attempt(s)"
        ev_lines.append(x)
    calls, flagged = s.get("tool_calls") or {}, s.get("flagged") or {}
    sur = [f"{kind}: {calls[kind]} tool calls · {flagged.get(kind, 0)} unexpected "
           f"({flagged.get(kind, 0) / calls[kind]:.0%})" if calls[kind] else f"{kind}: no tool calls"
           for kind in sorted(calls)]
    sur += [f"{n} × {cls}" for cls, n in sorted((s.get("flagged_by_class") or {}).items(), key=lambda kv: -kv[1])[:6]]
    body = join([section("Capability battery", join(bat)),
                 section("Blind tests and breeding (shaft distinct / breed)", lines(ev_lines, "none for this instance")),
                 section("Surprises: unexpected tool results (shaft surprise)", lines(sur))])
    return instance_frame(name, "benchmarks", "benchmarks", body, names, csrf)


# -- instance › changes (TUI tab 6) ----------------------------------------------------------------------------------
def changes_page(name: str, d: dict, events: list[dict], merges: list[str], names: list[str], csrf: str) -> Html:
    kept = lines((f"{c['ts'][:16]} {', '.join(c['files'])}" + (f" — {len(c['delegated'])} file(s) by its coder"
                                                               if c["delegated"] else " — by itself"))
                 for c in d["changes"])
    prob = []
    for e in d["probation"]:
        verdict = (e.get("trial") or {}).get("verdict")
        text = (f"{e['commit'][:8]} since {e['since'][:16]} · {', '.join(e['files'])}"
                + (f" · trial: {verdict}" if verdict else ""))
        prob.append(h('<span class="bad">{t} · RESTORE FAILED: {r}</span>', t=text, r=e["restore_failed"])
                    if e.get("restore_failed") else text)
    ev = [h('<span class="{c}">{ts} {t}</span>', ts=e["ts"][5:16], t=e["text"],
            c="bad" if "failed" in e["text"] or "FAILED" in e["text"] else "good" if "passed" in e["text"] else "dim")
          for e in events]
    body = join([section("Kept changes to its own code (passed the test gate)", kept),
                 section("On probation now", lines(prob, "nothing")),
                 section("What probation decided (supervisor log, newest first)", lines(ev)),
                 section("Template updates merged (shaft update)", lines(merges))])
    return instance_frame(name, "changes", "changes", body, names, csrf)


# -- instance › journal ----------------------------------------------------------------------------------------------
JOURNAL_PAGE = 20


def journal_page(name: str, entries: list[str], at: int, names: list[str], csrf: str) -> Html:
    """Newest first, JOURNAL_PAGE entries at a time (`at` = how many newer ones are skipped)."""
    newest = entries[::-1]
    shown = newest[at:at + JOURNAL_PAGE]
    pager = []
    if at > 0:
        pager.append(link(f"/i/{q(name)}/journal?at={max(0, at - JOURNAL_PAGE)}", "← newer"))
    if at + JOURNAL_PAGE < len(newest):
        pager.append(link(f"/i/{q(name)}/journal?at={at + JOURNAL_PAGE}", "older →"))
    info = h('<p class="dim">{n} entries · showing {a}–{b} · memory/journal.md</p>', n=len(newest), a=at + 1 if shown else 0,
             b=at + len(shown))
    arts = join(h('<article class="panel entry">{m}</article>', m=markdown(e)) for e in shown)
    nav_ = h('<p class="pager">{p}</p>', p=join(pager, " · ")) if pager else Html("")
    return instance_frame(name, "journal", "journal", join([info, arts or Html('<p class="dim">no entries</p>'), nav_]),
                          names, csrf)


# -- instance › activity ---------------------------------------------------------------------------------------------
def activity_page(name: str, a: dict, names: list[str], csrf: str) -> Html:
    plugins = (table(["plugin", "scheduled", "description"],
                     [[p["name"], "yes" if p["scheduled"] else "", p["description"]] for p in a["plugins"]])
               if a["plugins"] else Html('<p class="dim">no plugins</p>'))
    body = join([section("Internet (the egress proxy's log, newest last)",
                         join([h('<p>{s}</p>', s=a["internet_today"]), pre(a["egress"] or "no connections logged")])),
                 section(f"Plugins it built ({len(a['plugins'])})", plugins),
                 section("Scheduled jobs (shaft jobs)", pre(a["jobs"])),
                 section("Environment", rows([("python", a["python"]), ("browser", a["browser"]),
                                              ("mind store", a["mind"])]))])
    return instance_frame(name, "activity", "activity", body, names, csrf)


# -- instance › cycles (the transcripts route and tab key) ----------------------------------------------------------
TX_FILTERS = {"": "All", "yours": "You asked", "delivered": "Sent to you", "short": "Fell short",
              "conversations": "Conversations"}
STYLE_CLASS = {"bold": "b", "dim": "dim", "bold green": "b good", "bold yellow": "b warn", "bold cyan": "b talk-text",
               "cyan": "talk-text", "bold underline": "b u"}


def _cycle_value(value) -> str:
    if value is None or value == "" or value == [] or value == {}:
        return "unknown"
    return str(value)


def _cycle_notes(value, fields: tuple[str, ...]) -> Html:
    from . import cycles
    notes = cycles.note_lines(value, fields)
    return lines(notes) if notes else h("{v}", v="unknown")


def _cycle_verdict(verdict) -> Html:
    return h('<span class="badge {tone}">{v}</span>', tone=MARK.get(verdict, ("?", ""))[1],
             v=_cycle_value(verdict))


def _cycle_outcome(kind: str, verdict, claim) -> Html:
    if kind != "cycle":
        return Html("")
    if verdict in ("yes", "partial", "no"):
        label = {"yes": "Done", "partial": "Partly done", "no": "Not done"}[verdict]
        tone = MARK[verdict][1]
    elif claim == "yes":
        label, tone = "Says done, unchecked", "dim"
    elif claim == "partial":
        label, tone = "Says partly done, unchecked", "dim"
    elif claim == "no":
        label, tone = "Says not done", "bad"
    else:
        label, tone = "Did not finish", "bad"
    return h('<span class="badge {tone}">{label}</span>', tone=tone, label=label)


def _cycle_filters(name: str, filt: str) -> Html:
    return h('<p>{tabs}</p>', tabs=join([
        link(f"/i/{q(name)}/transcripts" + (f"?f={k}" if k else ""), label) if k != filt
        else h("<b>{l}</b>", l=label) for k, label in TX_FILTERS.items()], " · "))


def _cycle_due(value: str | None) -> str:
    if not value:
        return "due now"
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return value
    return value if len(value) == 10 else when(value)


def _cycle_projects(projects: dict) -> Html:
    """The instance's projects (cycles.plan → projects.panel): open ones with how they stand, then closed ones."""
    if projects["error"]:
        return h('<p class="warn">{e}</p>', e=projects["error"])
    items = []
    for it in projects["rows"]:
        if it["status"] == "open":
            usage = f"calls {it['calls']}/{it['budget_calls'] or 'unbounded'}" + (
                "" if it["usd"] is None else f" · ${it['usd']:.2f}/{it['budget_usd'] or 'unbounded'}")
            items.append(h('<p><b>{n}</b> · <span class="{c}">{health}</span><br>due {d} ({left} h left) · {u}'
                           '<br><span class="dim">done means: {s}</span></p>',
                           n=it["name"], health=it["health"], c="" if it["health"] == "on track" else "warn",
                           d=when(it["deadline"]), left=it["hours_left"], u=usage, s=it["success"]))
        else:
            items.append(h('<p><b>{n}</b> · {o} {at}<br><span class="dim">{e}</span></p>',
                           n=it["name"], o=it["status"], at=when(it["closed_at"]), e=it["evidence"]))
    return join(items) if items else h('<p class="dim">no projects</p>')


def cycles_next(plan: dict) -> Html:
    now, check, step = plan["now"], plan["check"], plan["next_step"]
    state = now["state"] or ""
    current = f"Working on: {now['goal']}" if now["goal"] else state[:1].upper() + state[1:]
    next_check = check["next"]
    if check["paused"] or next_check == "paused":
        checking = "Paused: no cycles until you resume it"
    elif next_check == "due":
        checking = "Next check now"
    elif next_check == "never":
        checking = "No timed checks"
    elif not next_check or next_check == "unknown":
        checking = "Next check unknown"
    else:
        checking = f"Next check at {next_check}"
    if now["since"]:
        checking = f"since {now['since']} · {checking}"
    body = [section("Now", join([
        h('<p class="wrap"><b>{current}</b></p>', current=current) if current else Html(""),
        h('<p class="dim">{checking}</p>', checking=checking),
        h('<p class="wrap">Then: {action}</p>', action=step["action"]) if step else Html(""),
    ]))]
    commitments = [h('<span class="{c}">{p} · due {d}</span>',
                     p=it["promise"], d=when(it["due"]) if it["due"] else "unknown",
                     c="warn" if it["status"] == "overdue" else "") for it in plan["commitments"]]
    if plan["commitments_error"]:
        body.append(section("Promised to you", h('<p class="warn">{e}</p>', e=plan["commitments_error"])))
    elif commitments:
        body.append(section("Promised to you", lines(commitments, cls="lines wrap")))
    body.append(_cycle_plans(plan))
    return join(body)


def _cycle_plans(plan: dict) -> Html:
    queue = plan["queue"]
    if queue["state"] == "unreadable":
        tasks = h('<p class="warn">{e}</p>', e=queue["error"])
    elif queue["state"] == "none":
        tasks = h('<p class="dim">no task queue</p>')
    else:
        tasks = lines([h('{t} · {d}{late}', t=it["task"], d=_cycle_due(it["due_at"]),
                         late=" · overdue" if it["overdue"] else "") for it in queue["rows"]],
                      "no open tasks", cls="lines wrap")
        if queue["open"] > len(queue["rows"]):
            tasks = join([tasks, h('<p>{n} more</p>', n=queue["open"] - len(queue["rows"]))])
    goals = (h('<p class="warn">{e}</p>', e=plan["goals_error"]) if plan["goals_error"] else
             markdown(plan["goals"]) if plan["goals"].strip() else h('<p class="dim">goals file is empty</p>'))
    improvement = plan["improvement"]
    improve = (join([h('<p>{ts}</p>', ts=when(improvement["ts"])), markdown(improvement["text"])]) if improvement else
               h('<p class="dim">no improvement plan recorded</p>'))
    if plan["improvement_error"]:
        improve = h('<p class="warn">{e}</p>', e=plan["improvement_error"])
    title = ["Its plans"]
    unfinished = len(plan["unfinished"])
    if unfinished:
        title.append(f"{unfinished} unfinished")
    if queue["open"]:
        task_count = _cycle_count(queue["open"], "task")
        title.append(task_count + (f" ({queue['overdue']} overdue)" if queue["overdue"] else ""))
    projects = plan["projects"]
    if projects["open"]:
        title.append(_cycle_count(projects["open"], "project"))
    step, check = plan["next_step"], plan["check"]
    nxt = (join([h('<h3>Its next step</h3>'),
                 rows([("Action", step["action"]), ("Set by the cycle of", when(step["ts"]) if step["ts"] else "unknown")] +
                      ([("Revise if", step["revise_if"])] if step["revise_if"] else []))]) if step else Html(""))
    skipped = (h('<h3>Last skipped check</h3><p class="wrap">{s}</p>', s=check["skipped"]) if check["skipped"]
               else Html(""))
    return h('<details class="panel" data-key="cycles-plans"><summary>{title}</summary>'
             '{nxt}{skipped}<h3>Unfinished</h3>{left}<h3>Task queue</h3>{tasks}'
             '<details data-key="cycles-projects"><summary>{ptitle}</summary>{projects}</details>'
             '<details data-key="cycles-goals"><summary>Goals</summary>{goals}</details>'
             '<details data-key="cycles-improvement"><summary>Improvement plan</summary>{improve}</details></details>',
             nxt=nxt, skipped=skipped, title=" · ".join(title), left=lines(plan["unfinished"], "nothing recorded", cls="lines wrap"),
             tasks=tasks, ptitle=f"Projects · {projects['open']} open", projects=_cycle_projects(projects),
             goals=goals, improve=improve)


def _cycle_count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _cycle_day_label(value: str, today: date) -> str:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return value
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    return f"{day:%a} {day.day} {day:%b}"


def _cycle_feedback_form(name: str, quote: str) -> Html:
    return h('<form class="cycle-feedback" data-cycle-feedback="{quote}" data-post="/chat/{n}/send"'
             ' data-multipart="1" data-reset="1">'
             '<input type="hidden" name="mid"><input type="hidden" name="background" data-always="1">'
             '<div class="dictation-field"><textarea name="text" rows="2" required aria-label="{prompt}" '
             'placeholder="{prompt}"></textarea>{mic}</div>'
             '<button type="submit" class="primary">Send feedback</button></form>',
             n=q(name), quote=quote, prompt=f"Write feedback to {name}…", mic=_DICTATE)


def cycles_page(name: str, plan: dict, days: dict, filt: str, names: list[str], csrf: str) -> Html:
    from . import feedback
    ratings = feedback.by_target(name)
    done = []
    today = date.today()
    if days["judge_error"]:
        done.append(h('<p class="warn">{e}</p>', e=days["judge_error"]))
    for day in days["days"]:
        counts = day["counts"]
        totals = [_cycle_count(counts["cycles"], "cycle")]
        totals.extend(f"{counts[key]} {label}" for key, label in
                      [("for_you", "you asked"), ("delivered", "sent to you"), ("fell_short", "fell short")]
                      if counts[key])
        done.append(h('<h3>{date}</h3><p class="dim">{counts}</p>',
                      date=_cycle_day_label(day["date"], today), counts=" · ".join(totals)))
        if day["skipped_lines"]:
            done.append(h('<p class="warn">{n} skipped lines</p>', n=day["skipped_lines"]))
        body = []
        for row in day["rows"]:
            kind = row["kind"]
            goal = row["goal"] or ("no intent recorded" if kind == "cycle" else kind.capitalize())
            tags = [tag for show, tag in [(row["origin"] == "operator", "you asked"),
                                          (row["delivered"], "sent to you")] if show]
            body.append([link(f"/i/{q(name)}/transcripts?ts={q(row['id'])}", row["ts"][11:16]),
                         h('<span class="clip wrap">{goal}</span>', goal=goal),
                         _cycle_outcome(kind, row["verdict"], row["claim"]), " · ".join(tags),
                         _feedback_buttons(name, {"kind": "cycle", "ts": row["id"]}, ratings)])
        done.append(table(["Time", "Goal", "Outcome", "Tags", "Feedback"], body, cls="cycles-done"))
    if not days["days"]:
        done.append(h('<p class="dim">{empty}</p>',
                      empty="no cycles match this filter" if filt else "no cycles yet"))
    if days["next"]:
        done.append(link(f"/i/{q(name)}/transcripts?before={q(days['next'])}" + (f"&f={q(filt)}" if filt else ""),
                         "Earlier days"))
    body = join([h('<div data-poll="/fragment/i/{n}/cycles-next" data-every="15000">{next}</div>',
                   n=q(name), next=cycles_next(plan)),
                 _cycle_feedback_form(name, "About your plans"),
                 section("Done", join([_cycle_filters(name, filt), *done]))])
    return instance_frame(name, "transcripts", "cycles", body, names, csrf)


def cycle_page(name: str, cycle: dict, names: list[str], csrf: str) -> Html:
    from . import feedback
    back = link(f"/i/{q(name)}/transcripts", "← Cycles")
    raw = link(f"/i/{q(name)}/transcript?id={q(cycle['where'])}", "Raw transcript")
    kind = cycle["kind"]
    thumbs = _feedback_buttons(name, {"kind": "cycle", "ts": cycle["id"]}, feedback.by_target(name))
    planned = cycle["planned"]
    goal = _cycle_top_value(planned.get("goal")) if planned else None
    body = [h('<p>{back} · {raw}</p><h2 class="wrap">{title}</h2><p class="dim">{ts}</p>',
              back=back, raw=raw, title=goal or kind.capitalize(), ts=when(cycle["ts"]))]
    did = cycle["did"]
    run_fields = [("Tool calls", "tool_calls"), ("Ended by", "ended_by")]
    if kind != "cycle":
        content = cycle["content"]
        body.append(h('<p class="cycle-outcome">{feedback}</p>', feedback=thumbs))
        body.append(section("Content", markdown(content) if content else h('<p class="dim">no content recorded</p>')))
        details = rows([(label, _cycle_value(did[key])) for label, key in run_fields])
    else:
        result, left = cycle["result"], cycle["left"]
        judge = result["judge"]
        nxt = left["next_action"]
        verdict = judge["verdict"] if judge else None
        body.append(h('<p class="cycle-outcome">{outcome}{feedback}</p>',
                      outcome=_cycle_outcome(kind, verdict, result["claim"]), feedback=thumbs))
        if happened := _cycle_top_value(did["what_happened"]):
            body.append(section("What happened", h('<p class="wrap">{text}</p>', text=happened)))
        if judge:
            why = _cycle_top_value(judge["reasoning"])
            first_error = _cycle_top_value(judge["first_error"])
            why_parts = [str(why)] if why else []
            if first_error and first_error != why:
                why_parts.append(f"First error: {first_error}")
            if why_parts:
                body.append(section("Why", h('<p class="wrap">{text}</p>', text=" · ".join(why_parts))))
        if (delivery := _cycle_top_value(did["delivered_via"])) and delivery != "none":
            body.append(h('<p>Sent to you via {channel}</p>', channel=str(delivery).replace("_", " ")))
        if nxt and (action := _cycle_top_value(nxt.get("action"))):
            body.append(h('<p class="wrap">Then: {action}</p>', action=action))
        details = _cycle_details(planned, did, result, left,
                                 [("Duration (seconds)", "duration_s"), ("Cost (USD)", "usd"),
                                  *run_fields, ("Wrapped up", "wrapped_up"),
                                  ("Delivered via", "delivered_via")])
    body.append(h('<details class="panel"><summary>Details</summary>{content}</details>', content=details))
    stamp = cycle["id"][:16].replace("T", " ")
    quote = f"About your {kind} of {stamp}"
    raw_goal = planned.get("goal") if planned else None
    if isinstance(raw_goal, str) and (feedback_goal := raw_goal.strip()):
        quote += f": {feedback_goal[:200]}"
    body.append(_cycle_feedback_form(name, quote))
    return instance_frame(name, "transcripts", "cycle", join(body), names, csrf)


def _cycle_top_value(value):
    return value if value and value != "unknown" else None


def _cycle_details(planned: dict | None, did: dict, result: dict, left: dict,
                   did_fields: list[tuple[str, str]]) -> Html:
    if planned:
        planned_fields = [("Success criterion", "success_criterion"), ("Origin", "origin"),
                          ("Origin reference", "origin_ref"), ("Confidence", "confidence")]
        intent = [(label, _cycle_value(planned[key])) for label, key in planned_fields]
        predictions = planned["predictions"]
        intent.append(("Predictions", lines([p for p in predictions if isinstance(p, str)]
                                            if isinstance(predictions, list) else [], "none recorded")))
        if planned["attention"] is not None:
            intent.append(("Attention", _cycle_notes(planned["attention"], ("source", "why"))))
        planned_rows = rows(intent)
    else:
        planned_rows = h('<p class="dim">no intent recorded</p>')
    judgments = [h('<p>{claim}</p>',
                   claim=f"claimed {result['claim']}" if result["claim"] is not None else "no finish")]
    if result["judge_error"]:
        judgments.append(h('<p class="warn">{e}</p>', e=result["judge_error"]))
    for key, label in [("judge", "Judge"), ("second", "Second judge")]:
        judge = result[key]
        if judge is None:
            if key == "judge":
                judgments.append(h('<p class="dim">not judged</p>'))
            continue
        judgments.append(h('<h3>{label}</h3>', label=label))
        if judge["error"]:
            judgments.append(h('<p class="warn">{e}</p>', e=judge["error"]))
            continue
        judgments.append(h('<p>{verdict}</p>', verdict=_cycle_verdict(judge["verdict"])))
        judgments.append(rows([(label, _cycle_value(judge[key])) for label, key in
                               [("Claim supported", "claim_supported"), ("First error", "first_error"),
                                ("Reasoning", "reasoning"), ("Model", "model")]]))
    judgments.append(rows([("Surprises", _cycle_notes(result["surprises"], ("expected", "observed", "so_what"))),
                           ("Doubts", _cycle_notes(result["doubts"], ("step", "what")))]))
    nxt = left["next_action"]
    remaining = []
    if nxt and nxt.get("revise_if"):
        remaining.append(("Revise if", nxt["revise_if"]))
    remaining.append(("The next cycle's goal",
                      _cycle_value(left["next_goal"] if left["next_goal"] is not None else "no later cycle yet")))
    return join([section("Planned", planned_rows),
                 section("Did", rows([(label, _cycle_value(did[key])) for label, key in did_fields])),
                 section("Result", join(judgments)),
                 section("Left", join([h('<h3>Unfinished</h3>{items}',
                                         items=lines(left["unfinished"], "nothing recorded", cls="lines wrap")),
                                       rows(remaining)]))])


def transcripts_page(name: str, es: list[dict], filt: str, summary, live: dict, names: list[str], csrf: str) -> Html:
    body = [[link(f"/i/{q(name)}/transcript?id={q(e['id'])}", when(e["ts"])),
             h('<span class="kind-{k}">{k}</span>', k=e["kind"]), clip(summary(e))] for e in es]
    listing = table(["when", "kind", "summary"], body) if body else h('<p class="dim">no conversations yet</p>')
    return instance_frame(name, "transcripts", "cycles", join([_cycle_filters(name, filt),
                                                               section("Conversations", listing)]), names, csrf)


def transcript_page(name: str, e: dict, tx_lines: list[tuple[str, str]], thinking: bool, names: list[str],
                    csrf: str) -> Html:
    toggle = Html("")
    if e["kind"] == "conversation":
        toggle = link(f"/i/{q(name)}/transcript?id={q(e['id'])}" + ("" if thinking else "&thinking=1"),
                      "hide thinking" if thinking else "show thinking")
    body_lines = join(h('<div class="{c}">{t}</div>', c=STYLE_CLASS.get(style, ""), t=text or " ")
                      for text, style in tx_lines)
    body = h('<p><a href="/i/{n}/transcripts">← every transcript</a> {toggle}</p>'
             '<section class="panel transcript">{b}</section>', n=q(name), toggle=toggle, b=body_lines)
    return instance_frame(name, "transcripts", "transcript", body, names, csrf)


# -- messages (TUI tab 7) --------------------------------------------------------------------------------------------
def _first_line(text: str) -> str:
    """A message's first line as its page shows it: the text, not its Markdown."""
    from .web_md import first_line
    return first_line(text)


def messages_page(ms: list[dict], who: str, people: list[str], names: list[str], csrf: str) -> Html:
    shown = [m for m in ms if not who or who in (m["from"], m["to"])][::-1]
    filt = join([link("/messages", "all") if who else Html("<b>all</b>")] +
                [h(" · {x}", x=link(f"/messages?who={q(p)}", p) if p != who else h("<b>{p}</b>", p=p)) for p in people])
    body = []
    for m in shown:
        kind = m.get("kind") if m.get("kind") not in (None, "", "note", "message") else ""
        att = f" 📎{len(m['attachments'])}" if m.get("attachments") else ""
        body.append(([link(f"/messages/{q(m['file'])}", when(m["ts"])), f"{m['from']} → {m['to']}",
                      h('<span class="pending" title="still in the inbox">●</span>') if not m["read"] else "",
                      h('<span class="kind">{k}</span>', k=kind) if kind else "", clip(_first_line(m["text"]) + att)],
                     "unread" if not m["read"] else ""))
    listing = (table(["when", "who", "", "kind", "first line"], body, "messages") if body else
               h('<p class="dim">no messages yet{w}</p>', w=f" with {who}" if who else ""))
    head = h('<section class="panel"><p>{f}</p><p class="dim">{n} shown · newest first · ● still in the recipient\'s '
             'inbox</p></section>', f=filt, n=len(shown))
    return frame("Messages", join([h("<h1>Messages</h1>"), head, listing]), names, csrf, current="/messages")


IMAGE_TYPES = (".jpg", ".jpeg", ".png", ".gif", ".webp")
MARKDOWN_TYPES = (".md", ".markdown")               # also SHAFTKit's MarkdownFile
TEXT_TYPES = (*MARKDOWN_TYPES, ".txt", ".csv", ".json", ".log", ".py", ".yaml", ".yml", ".toml", ".html", ".xml")


def text_view(file_name: str, text: str) -> Html:
    """An attachment's text as it reads: Markdown rendered, any other text type as written."""
    return markdown(text) if file_name.lower().endswith(MARKDOWN_TYPES) else pre(text, "wrap")


def message_page(m: dict, texts: dict, names: list[str], csrf: str) -> Html:
    """One message in full. `texts`: attachment index -> its text, for attachments small enough and UTF-8."""
    status = (f"cancelled before {m['to']} read it" if m.get("cancelled") else
              f"read by {m['to']}" if m["read"] else f"pending in {m['to']}'s inbox")
    atts = []
    for k, a in enumerate(m.get("attachments") or []):
        url = f"/files/{q(m['file'])}/{k}"
        item = [h('<p><a href="{u}">{n}</a> <span class="dim">({b} bytes)</span></p>', u=url, n=a["name"], b=a["bytes"])]
        if a["name"].lower().endswith(IMAGE_TYPES):
            item.append(h('<img class="attachment" src="{u}" alt="{n}">', u=url, n=a["name"]))
        elif k in texts:
            item.append(h('<div class="docmd">{t}</div>', t=text_view(a["name"], texts[k])))
        atts.append(h('<div class="att">{i}</div>', i=join(item)))
    alert = (h('<p class="dim">notified on {c}: {why}</p>', c="the web UI" if m["alert"] == "web" else "Telegram",
               why=m.get("alert_why", "")) if m.get("alert") else Html(""))      # channel.py: where it alerted you
    from . import feedback, receipts
    instance, target = m["from"], {"kind": "message", "file": m["file"]}
    own = instance in names and m["to"] == "operator"
    rating, read, receipt = Html(""), Html(""), Html("")
    if own:
        if m["read"]:
            status = "left the operator's inbox"
        rating = _feedback_buttons(instance, target, feedback.by_target(instance))
        read = _receipt_button({"receipt": receipts.read_marks(instance).get(feedback.key(target))})
        receipt = _receipt_attrs(instance, {"file": m["file"]})
    body = h('<p><a href="/messages">← every message</a></p><h1>{who}</h1>'
             '<p class="dim">{ts} · {kind} · {status} · {file}</p>{alert}'
             '<section class="panel message-detail"{receipt}><div class="receipt-text">{text}</div>'
             '<div class="receipt-actions">{feedback}{read}</div></section>{atts}',
             who=f"{instance} → {m['to']}", ts=m["ts"].replace("T", " "), kind=m.get("kind") or "note", status=status,
             file=m["file"], text=pre(m["text"], "wrap"), alert=alert, feedback=rating, read=read, receipt=receipt,
             atts=section(f"Attachments ({len(atts)})", join(atts)) if atts else Html(""))
    return frame("Message", body, names, csrf, current="/messages")


# -- costs (TUI tab 8) -----------------------------------------------------------------------------------------------
CAP_ALERT = 0.8


def _bar(spent: float, cap: float) -> Html:
    frac = min(1.0, spent / cap) if cap else 0.0
    tone = "bad" if frac >= CAP_ALERT else "warn" if frac >= 0.5 else "good"
    return h('<span class="bar"><span class="fill {t} w{p}"></span></span> <span class="{t}">${s} / ${c}</span>',
             t=tone, p=round(frac * 10) * 10, s=f"{spent:.2f}", c=f"{cap:.2f}")


def costs_page(c: dict, names: list[str], csrf: str) -> Html:
    today = c["today"]
    parts = [f"instances ${sum(today['instances'].values()):.2f}", f"trials ${today['trials']:.2f}",
             f"judge ${today['judge']:.2f}", f"coder ${today['coder']:.2f}"]
    if c.get("grok_api_equivalent"):
        parts.append(f"Grok plan: ${c['grok_api_equivalent']:.6f} API equivalent (not money spent)")
    if c.get("antigravity_api_equivalent") is not None:
        parts.append(f"Antigravity plan: ${c['antigravity_api_equivalent']:.6f} API equivalent (not money spent)")
    if c.get("antigravity_tokens"):
        parts.append(f"Antigravity plan: {c['antigravity_tokens']:,} tokens (no API price available)")
    if c.get("claude_api_equivalent"):
        parts.append(f"Claude plan: ${c['claude_api_equivalent']:.6f} API equivalent (not money spent)")
    if (rate := c.get("codex_rate")) is not None:
        parts.append(f"Codex plan: {rate['used_percent']}% of weekly allowance used")
    if (rate := c.get("claude_rate")) is not None:
        parts.append(f"Claude plan: {rate['used_percent']}% of weekly allowance used")
    if today["recaps"]:
        parts.append(f"recaps ${today['recaps']:.2f}")
    if today.get("work"):
        parts.append(f"work ${today['work']:.2f}")
    if today["other"]:
        parts.append(f"other ${today['other']:.2f}")
    head = h('<section class="panel"><h2>Today ${t}</h2><p>{p}</p></section>', t=f"{today['total']:.2f}",
             p=" · ".join(parts))
    caps = table(["instance", "cloud model", "coder", "its trials"],
                 [[cap["name"], _bar(*cap["cloud"]), _bar(*cap["coder"]), _bar(*cap["trials"])] for cap in c["caps"]])
    judge = " · ".join(f"{k} ${v:.2f}" for k, v in sorted(c["judge_today"].items(), key=lambda kv: -kv[1]))
    jt = h('<p class="{cls}">{j}</p>', j=judge or "nothing yet",
           cls="bad" if c["judge_today_total"] >= c["judge_alert"] else "")
    if c["unpriced"]:
        jt = join([jt, h('<p class="warn">{n} unpriced model call(s) are not counted in dollar totals</p>',
                         n=c["unpriced"])])
    days = table(["day", "total", "instances", "trials", "judge", "coder"],
                 [[d["day"], f"${d['total']:.2f}", f"${sum(d['instances'].values()):.2f}", f"${d['trials']:.2f}",
                   f"${d['judge']:.2f}", f"${d['coder']:.2f}"] for d in reversed(c["days"])], "num")
    body = join([h("<h1>Costs</h1>"), head, section("Today against each cap", caps),
                 section(f"Judge today ${c['judge_today_total']:.2f} (no cap; alert at ${c['judge_alert']:.2f})", jt),
                 section("Last 7 days", days)])
    return frame("Costs", body, names, csrf, current="/costs")


# -- services (TUI tab 9) --------------------------------------------------------------------------------------------
def services_live(svcs: list[dict], order: list[str], runs: list[str], busy: list[str]) -> Html:
    from . import version
    from .web_actions import autonomy_button, service_buttons
    by = {s["name"]: s for s in svcs}
    body = []
    for name in order:
        s = by.get(name, {"running": False, "detail": ""})
        body.append(([h('<a href="/services?log={n}">{n}</a>', n=name),
                      h('<span class="{c}">{t}</span>', c="good" if s["running"] else "dim" if s.get("idle") else "bad",
                        t="● running" if s["running"] else "○ idle" if s.get("idle") else "○ NOT RUNNING"),
                      f"pid {s['pid']}" if s.get("pid") else "",
                      s.get("version", "unknown — restart to record"), s.get("detail", ""),
                      h('<span class="warn">older code than checked out: restart it</span>') if s.get("stale") else "",
                      service_buttons(name, s["running"], runs, busy)],
                     ""))
    sched = by.get("scheduler", {}).get("running", False)
    return join([h('<p class="dim">checked out: {v}</p>', v=version.commit_describe(version.shown_commit())),
                 table(["service", "state", "pid", "version", "detail", "", ""], body),
                 h('<p class="{c}">Runs a scheduler restart would kill: {r}</p>', c="warn" if runs else "dim",
                   r=", ".join(runs) or "none"),
                 h('<div class="actions">{b}</div>', b=autonomy_button(sched, runs))])


def services_log(sel: str, log_name: str, tail: list[str]) -> Html:
    """One service's log, last lines only. panel.log_tail reads the last 8 KB (not the file), so polling this is
    cheap, and an unchanged tail is a 304. A full-file poll would not be."""
    return section(f"{sel} log (.supervisor/{log_name})", pre("\n".join(tail) or "(empty)"))


def services_page(live: Html, sel: str, log_name: str, tail: list[str], names: list[str], csrf: str) -> Html:
    body = join([h("<h1>Services</h1>"), h('<section class="panel"><div data-poll="/fragment/services">{l}</div>'
                                           '</section>', l=live),
                 h('<div data-poll="/fragment/services/log?log={s}">{log}</div>', s=sel,
                   log=services_log(sel, log_name, tail))])
    return frame("Services", body, names, csrf, current="/services")


# -- instance › chat (M4) ----------------------------------------------------------------------------------------------
def file_url(path: str) -> str:
    """Where the web UI serves a feed item's file (web_chat.build's `path`): /chatfiles/<cid>/<k>/<j> for one sent
    with a turn, /files/<message file>/<j> for one a logged message carries."""
    kind, _, rest = path.partition("/")
    if kind == "chat":
        cid, _, kj = rest.partition("/")
        return f"/chatfiles/{q(cid)}/{kj}"
    file, _, j = rest.rpartition("/")
    return f"/files/{q(file)}/{j}"


def _chat_attachments(atts: list[dict]) -> Html:
    """The files the operator sent with a turn (web_chat.build's `attachments`): a picture, or 📎 its name."""
    out = []
    for a in atts:
        url = file_url(a["path"])
        if a["image"]:
            out.append(h('<a href="{u}" target="_blank"><img class="thumb" src="{u}" alt="{n}" width="192" height="144" loading="lazy"></a>',
                         u=url, n=a["name"]))
        else:
            out.append(h('<a class="file" href="{u}" target="_blank">📎 {n}</a>', u=url, n=a["name"]))
    return h('<div class="atts">{o}</div>', o=join(out)) if out else Html("")


def _activity(lines_: list[str], key: str, open_: bool = False, item: str = "", ended: bool = False,
              now: bool = False) -> Html:
    """What it did during a reply, collapsible; `key` keeps it open or shut across the feed's refreshes. `item`: its
    data-k, when it is an item of a keyed poll itself (live_activity): unkeyed, morph replaced it whole each second
    and its log jumped back to the top. `now`: the reply is running, and the one line says what it is doing now."""
    if not lines_:
        return Html("")
    label = (h('<span class="working">{x}</span> <span class="dim">· {n} steps</span>', x=_one_line(lines_[-1]), n=len(lines_))
             if now else h("what it did ({n})", n=len(lines_)))
    return h('<details class="activity"{i}{e} data-key="{k}"{o}><summary>{label}</summary><div data-scroll-key="{k}">{l}</div></details>',
             i=h(' data-k="{i}"', i=item) if item else "", e=Html(" data-ended") if ended else "", k=key, o=Html(" open") if open_ else "",
             label=label, l=join(h("<p>{x}</p>", x=x) for x in lines_))


def _one_line(text: str, limit: int = 90) -> str:
    line = " ".join(str(text).split())
    return line[:limit - 1] + "…" if len(line) > limit else line


def _my_text(text: str) -> Html:
    """What the operator wrote, as written — except the lines they quoted (Reply on a selection), shown as a quote,
    and their fenced code (```), shown as code the way an answer shows it (the PWA showed the backticks)."""
    blocks: list[tuple[bool, list[str]]] = []               # (quoted, lines), runs of one kind
    for line in str(text).replace("\r\n", "\n").split("\n"):
        quoted = bool(_QUOTE.match(line))
        if not blocks or blocks[-1][0] != quoted:
            blocks.append((quoted, []))
        blocks[-1][1].append(_QUOTE.sub("", line, count=1) if quoted else line)
    out = []
    for quoted, b in blocks:
        parts = _verbatim(b, Html("{t}") if quoted else Html('<div class="wrap">{t}</div>'))
        if parts and quoted:
            out.append(h('<blockquote class="wrap">{t}</blockquote>', t=join(parts)))
        else:
            out.extend(parts)
    return join(out)


def _verbatim(lines: list[str], text_tag: Html) -> list[Html]:
    """Lines as written, each run of text in text_tag; a fenced code block among them as code (web_md.fenced)."""
    from .web_md import fenced
    parts: list[Html] = []
    run: list[str] = []

    def flush() -> None:
        if body := "\n".join(run).strip("\n"):
            parts.append(h(text_tag, t=body))
        run.clear()
    i = 0
    while i < len(lines):
        if code := fenced(lines, i):
            flush()
            i, rendered = code
            parts.append(Html(rendered))
        else:
            run.append(lines[i])
            i += 1
    flush()
    return parts


def doc_cards(made: list[dict] | None, current_chat: str = "") -> Html:
    """The documents a reply created or changed: each opens in the documents panel."""
    if not made:
        return Html("")
    if current_chat:
        return h('<div class="doccards">{c}</div>', c=join(
            h('<a class="doccard" href="/i/{n}/chat?doc={u}">📄 {p} <span class="dim">'
              'Open in the current chat to edit or comment</span></a>', n=q(current_chat), u=q(d["path"]),
              p=d["path"]) for d in made))
    return h('<div class="doccards">{c}</div>', c=join(
        h('<a class="doccard" href="?doc={u}" data-open-doc="{p}">📄 {p} <span class="dim">— {what}</span></a>',
          u=q(d["path"]), p=d["path"], what="created" if d.get("created") else "changed") for d in made))


def artifact_cards(made: list[dict] | None, current_chat: str = "") -> Html:
    if not made:
        return Html("")
    base = f"/i/{q(current_chat)}/chat" if current_chat else ""
    return h('<div class="doccards">{cards}</div>', cards=join(
        h('<a class="doccard" href="{base}?art={u}"{open}>▦ {title} <span class="dim">— {what}</span></a>',
          base=base, u=q(a["slug"]), open="" if current_chat else h(' data-open-artifact="{s}"', s=a["slug"]),
          title=a["title"], what="created" if a.get("created") else "changed") for a in made))


def in_chat(chat: dict | None) -> set[str]:
    """The documents this chat's replies created or changed."""
    return {d["path"] for t in (chat or {}).get("turns", []) for d in t.get("docs") or []}


def overwritten(saved: dict | None, sha: str, text: str | None) -> dict | None:
    """Lines the operator wrote (`saved`: the chat's saved_docs entry) that a later write of the instance dropped:
    {lines: how many, ts: when they saved, diff: their version against now, text: their version}; None when none."""
    import difflib
    if not saved or text is None or saved.get("sha") == sha:
        return None
    now = {l.strip() for l in text.splitlines()}
    lost = [l for l in saved.get("added") or [] if l not in now]
    if not lost:
        return None
    return {"lines": len(lost), "ts": saved.get("ts", ""), "text": saved["text"],
            "diff": "\n".join(difflib.unified_diff(saved["text"].splitlines(), text.splitlines(), "yours", "now",
                                                   lineterm="", n=1))}


def _overwritten(saved: dict | None, sha: str, text: str | None) -> Html:
    """overwritten(), said, with their version to put back."""
    from . import actions
    from .web_actions import post_attrs
    lost = overwritten(saved, sha, text)
    if not lost:
        return Html("")
    return h('<div class="overwritten warn"><p>{n} line(s) you wrote at {ts} are no longer in it.</p>'
             '<details><summary>Your version against now</summary><pre class="diff">{d}</pre></details>'
             '<form class="act" data-post="/docs/{i}/save" data-confirm="Put your version back? It replaces the '
             'current one: its changes since are lost (they are in the diff)." data-after="doc-saved"{a}>'
             '<input type="hidden" name="path" value="{p}"><input type="hidden" name="sha" value="{sha}">'
             '<textarea name="text" hidden>{yours}</textarea><button type="submit" class="small">Restore yours'
             '</button></form>'
             '<form class="act" data-post="/docs/{i}/overwritten" data-after="comment-saved"{a}>'
             '<input type="hidden" name="path" value="{p}"><button type="submit" class="small">Ignore</button>'
             '</form></div>', n=lost["lines"], ts=lost["ts"][11:16], d=lost["diff"], i=q(saved.get("name", "")),
             p=saved.get("path", ""), sha=sha, yours=lost["text"],
             a=post_attrs("Documents", actions.RUN_NOW_S))


def _suggestion_form(name: str, doc: str, items: list[dict], action: str, label: str, *, bulk: bool = False, inline_id: str = "") -> Html:
    from . import actions
    from .web_actions import post_attrs
    return h('<form class="act" data-post="/docs/{n}/suggestion" data-after="comment-saved"{confirm}{inline}{a}>'
             '<input type="hidden" name="doc" value="{doc}"><input type="hidden" name="items" value="{items}">'
             '<input type="hidden" name="action" value="{action}"><button type="submit" class="small">{label}</button>'
             '</form>', n=q(name), doc=doc, items=json.dumps(items), action=action, label=label,
             confirm=Html(' data-confirm="Accept all applicable suggestions?"') if bulk else "",
             inline=h(' data-doc-decision="{id}" data-action="{action}"', id=inline_id, action=action) if inline_id else "",
             a=post_attrs("Documents", actions.RUN_NOW_S))


_PLACE_NOTES = {
    "rewritten": "This text changed. In its place there is now:",
    "removed": "This text was removed. It was next to:",
    "near": "This text or the text around it changed. Approximate place:",
}


def _thread_place(t: dict) -> tuple[str, dict | None]:
    """Classify a thread's `place` field: ('absent', None), ('null', None), or ('place', dict)."""
    if "place" not in t:
        return "absent", None
    place = t["place"]
    if place is None:
        return "null", None
    if isinstance(place, dict) and isinstance(place.get("how"), str) and isinstance(place.get("exact"), str):
        return "place", place
    return "absent", None


def _doc_annotation_thread(t: dict) -> dict | None:
    """Thread entry for the pop-out editor's data-doc-annotations; None to omit."""
    if t["state"] != "open" or not t["anchor"]:
        return None
    kind, place = _thread_place(t)
    if kind == "null":
        return None
    if kind == "place":
        entry = {"id": t["id"], "exact": place["exact"],
                 "prefix": place.get("prefix", ""), "suffix": place.get("suffix", "")}
        if "start" in place:
            entry["start"] = place["start"]
        if place["how"] not in ("same", "rewritten"):
            entry["loose"] = True
        return entry
    anchor = t["anchor"]
    return {"id": t["id"], "exact": anchor["exact"],
            "prefix": anchor.get("prefix", ""), "suffix": anchor.get("suffix", "")}


def threads_list(name: str, doc: str, sha: str, threads: list[dict], active: str = "", *,
                 text: str | None = None) -> Html:
    """Open threads on one document, resolved ones folded under them."""
    return _threads_list(name, doc, sha, threads, active, text=text)


def _threads_list(name: str, doc: str, sha: str, threads: list[dict], active: str = "", *,
                  text: str | None = None, annotations: list[dict] | None = None, read_only: bool = False) -> Html:
    from . import doc_comments
    from .web_actions import post_attrs
    if not threads:
        return Html("")

    artifact = doc_comments.is_artifact(doc)
    noun = "artifact" if artifact else "document"
    suggestions = ({p["pid"]: doc_comments.shown_suggestions(p, text)
                    for t in threads for p in t["posts"] if p.get("suggestions")} if not artifact else {})
    pending = [(pid, one) for pid, cards in suggestions.items() for one in cards
               if one["state"] == "open" and not read_only]

    def card(pid: str, one: dict, by: str) -> Html:
        diff = join(h('<del>{t}</del>', t=t) if op == "-" else h('<ins>{t}</ins>', t=t) if op == "+" else h('{t}', t=t)
                    for op, t in one["diff"])
        if one["state"] == "open" and not read_only:
            items = [{"pid": pid, "n": one["n"]}]
            inline_id = ""
            if annotations is not None and one["applies"]:
                inline_id = f"{pid}:{one['n']}"
                annotations.append({"id": inline_id, "old": one["old"], "new": one["new"],
                                    "applies": one["applies"], "by": by})
            accept = (_suggestion_form(name, doc, items, "accept", "Accept", inline_id=inline_id) if one["applies"] else
                      Html('<p class="dim">The text has changed: ask for it again</p>'))
            controls = join([accept, _suggestion_form(name, doc, items, "reject", "Reject", inline_id=inline_id)])
        else:
            controls = h('<p class="dim">{state}</p>', state=one["state"].capitalize())
        return h('<div class="suggestion"><div class="worddiff">{diff}</div>{controls}</div>',
                 diff=diff, controls=controls)

    def post(p: dict) -> Html:
        # Unsent: not sent as a message nor answered yet. The instance can read it in notes/comments/, no reply starts.
        unsent = not doc_comments.delivered(p)
        who = "you" if p["by"] == "operator" else p["by"]
        buttons = Html("")
        if unsent and not read_only:
            buttons = join([
                h('<button type="button" class="small" data-edit-post="{pid}">Edit</button>', pid=p["pid"]),
                h('<form class="act" data-post="/docs/{n}/comment/delete" data-confirm="Delete this comment?" '
                  'data-after="comment-saved"{a}><input type="hidden" name="pid" value="{pid}">'
                  '<button type="submit" class="small">Delete</button></form>', n=q(name), pid=p["pid"],
                  a=post_attrs("Documents")),
                h('<form class="act" data-post="/docs/{n}/comment/send" data-after="comment-saved"{a}>'
                  '<input type="hidden" name="pid" value="{pid}">'
                  '<button type="submit" class="small">Send to {who}</button></form>',
                  n=q(name), pid=p["pid"], who=name, a=post_attrs("Documents")),
                # for its next cycle: to its inbox, not answered now
                h('<form class="act" data-post="/docs/{n}/comment/send" data-after="comment-saved"{a}>'
                  '<input type="hidden" name="pid" value="{pid}"><input type="hidden" name="when" value="cycle">'
                  '<button type="submit" class="small" title="Not answered now: {who} reads it in its next cycle">'
                  'Next cycle</button></form>', n=q(name), pid=p["pid"], who=name, a=post_attrs("Documents")),
            ])
        # Where it went, when not as a chat message: its inbox for the next cycle, or the message that answered it
        ref = p.get("sent") or p.get("turn") or ""
        how = (h(' <a class="laterchip" href="/messages/{f}">⏾ for its next cycle</a>', f=q(ref[6:]))
               if ref.startswith("inbox/") else
               h(' <a class="laterchip" href="/messages/{f}">in a message</a>', f=q(ref[8:]))
               if ref.startswith("message:") else Html(""))
        return h('<div class="post{u}" data-pid="{pid}" data-text="{raw}"><div class="who">{who} <span class="dim">{ts}</span>{warn}{how}'
                 '</div>{text}{cards}{btns}</div>',
                 u=Html(" unsent") if unsent else "", pid=p["pid"], who=who, ts=p["ts"][11:16],
                 warn=Html(' <span class="warn">not sent</span>') if unsent else "", how=how,
                 text=markdown(p["text"]) if artifact or p["text"] else "",
                 cards=join(card(p["pid"], one, p["by"]) for one in suggestions.get(p["pid"], [])),
                 btns=buttons, raw=p["text"])

    def _cut(value: str) -> str:
        return value[:300] + "…" if len(value) > 300 else value

    def one(t: dict) -> Html:
        by = h(' <span class="dim">by {by}</span>', by=t["by"]) if t["by"] != "operator" else Html("")
        anchor = t["anchor"]
        det_cls = Html("")
        has_place_note = False
        if anchor is None:
            quote, detached = h(' <span class="dim">the whole {noun}</span>', noun=noun), Html("")
        else:
            quote = h(' <q>{t}</q>', t=_cut(anchor["exact"]))
            if anchor.get("slide"):
                where = {"slide": anchor["slide"]}
                if "el" in anchor:
                    where["el"] = anchor["el"]
                quote = h(' <button type="button" class="deck-thread-quote" data-deck-go="{where}" '
                          'title="Go to the slide">{quote}</button>', where=json.dumps(where), quote=quote)
            kind, place = _thread_place(t)
            if kind == "absent":
                detached = Html('<p class="dim detached" hidden data-detached-note>text no longer in the document</p>')
            elif kind == "null":
                det_cls = Html(" detached")
                has_place_note = True
                detached = Html('<p class="dim detached">this text could not be recognised for certain on the page as last '
                                'shown</p>' if artifact else
                                '<p class="dim detached">text no longer in the document</p>')
            elif place["how"] == "same":
                detached = h('<p class="dim place-note" hidden data-near="{near}"></p>', near=_PLACE_NOTES["near"])
            else:
                has_place_note = True
                # A page can show something else (another month, a filter) without any change
                note = ("The page did not show this text as it was. Approximate place:" if artifact else
                        _PLACE_NOTES.get(place["how"], _PLACE_NOTES["near"]))
                now = h('<q class="place-quote">{t}</q>', t=_cut(place["exact"])) if place["exact"] else Html("")
                near = h(' data-near="{near}"', near=_PLACE_NOTES["near"]) if place["how"] == "rewritten" else Html("")
                detached = h('<p class="dim place-note"{near}>{note}</p>{now}', near=near, note=note, now=now)
        changed = (h('<p class="dim">the {noun} changed since this comment</p>', noun=noun)
                   if t["sha"] != sha and not has_place_note else Html(""))
        refs = join(h('<p class="dim"><a href="#" data-chat-turn="{ref}">answered in the chat, without a section '
                      'for {tid} →</a></p>', ref=ref, tid=t["id"]) for ref in t.get("unsectioned") or [])
        resolving = t["state"] == "resolved"
        controls = "" if read_only else h(
            '<button type="button" class="small" data-reply-thread="{tid}">Reply</button>'
            '<form class="act" data-post="/docs/{n}/comment/state" data-after="comment-saved"{a}>'
            '<input type="hidden" name="thread" value="{tid}"><input type="hidden" name="state" value="{st}">'
            '<button type="submit" class="small">{label}</button></form>',
            tid=t["id"], n=q(name), a=post_attrs("Documents"),
            st="open" if resolving else "resolved", label="Reopen" if resolving else "Resolve")
        return h('<article class="thread{on}{det_cls}" id="thread-{tid}" data-thread="{tid}"><b>{tid}</b>{by}{quote}{det}'
                 '{chg}{posts}{refs}{controls}</article>',
                 on=Html(" active") if t["id"] == active else "", det_cls=det_cls, tid=t["id"], by=by, quote=quote,
                 det=detached, chg=changed, posts=join(post(p) for p in t["posts"]),
                 refs=refs if not read_only else "", controls=controls)

    pending_posts = {pid for pid, _ in pending}
    opened, done = [], []
    for t in threads:
        group = opened if t["state"] != "resolved" or any(p["pid"] in pending_posts for p in t["posts"]) else done
        group.append(t)
    body = join(one(t) for t in opened)
    if done:
        body = join([body, h('<details class="resolved" data-key="resolved-{doc}"><summary>{m} resolved</summary>'
                             '{items}</details>', doc=doc, m=len(done), items=join(one(t) for t in done))])
    summary = (h('💬 {n} open, {m} resolved', n=len(opened), m=len(done)) if done
               else h('💬 {n} open', n=len(opened)))
    count = Html("")
    if pending:
        applicable = [{"pid": pid, "n": one["n"]} for pid, one in pending if one["applies"]]
        count = h('<div class="suggestion-count">{n} suggestion{plural} {accept}</div>',
                  n=len(pending), plural="" if len(pending) == 1 else "s",
                  accept=_suggestion_form(name, doc, applicable, "accept", "Accept all", bulk=True)
                  if len(applicable) >= 2 else "")
    return h('{count}<details class="threads" data-key="threads-{doc}{pending}"{o}><summary>{s}</summary>{body}</details>',
             count=count, doc=doc, pending="-suggestions" if pending else "",
             o=Html(" open") if active or pending else "", s=summary, body=body)


def doc_pin_button(name: str, path: str) -> Html:
    """Pin the document to the sidebar (the rail's Pinned, and the apps'), or unpin it: one list for every device, as
    an artifact's (pin_button). Not a favorite (★): that one marks it in this instance's Documents only."""
    from . import order
    from .web_actions import post_attrs
    on = path in order.pinned_docs(name)
    label = "Unpin it from the sidebar" if on else "Pin it to the sidebar"
    return h('<form class="act docpin" data-post="/docs/{n}/pin"{a}><input type="hidden" name="path" value="{p}">'
             '<input type="hidden" name="pinned" value="{v}"><button type="submit" class="small icon" data-focus="doc-pin" '
             'aria-pressed="{pressed}" aria-label="{label}" title="{label}">{i}</button></form>',
             n=q(name), p=path, v="0" if on else "1", pressed=str(on).lower(), label=label, i=icon("pin", 16),
             a=post_attrs("Documents"))


def _doc_star(name: str, path: str, on: bool, archived: bool) -> Html:
    from .web_actions import post_attrs
    if archived:
        return Html('<span class="docstar" role="img" aria-label="Favorite" title="Favorite">★</span>') if on else Html("")
    return h('<form class="docstar" data-post="/docs/{n}/favorite"{a}><input type="hidden" name="path" value="{p}">'
             '<input type="hidden" name="favorite" value="{v}"><button type="submit" data-focus="star-{p}" '
             'aria-label="{label}" title="{label}">{star}</button></form>',
             n=q(name), p=path, v="0" if on else "1", label="Remove from favorites" if on else "Add to favorites",
             star="★" if on else "☆", a=post_attrs("Documents"))


def docs_panel(name: str, listing: list[dict], open_path: str, text: str | None, sha: str, marked: set[str],
               problem: str = "", saved: dict | None = None, threads: list[dict] | None = None,
               counts: dict | None = None, thread: str = "", archived: bool = False, folder: str = "",
               sort: str = DOC_SORT_DEFAULT, chat_id: str = "", *, history: dict | None = None,
               starred: set[str] | None = None, favorites_only: bool = False) -> Html:
    """The documents panel beside the chat (/fragment/docs/<name>): the list of one folder (`folder`, "" for notes/docs/
    itself: its subfolders, then its documents, each in the `sort` order of DOC_SORTS) or the open one rendered, whose ←
    goes back to its folder. A folder's size is all its documents', its time its latest document's."""
    from . import actions
    from .docs import DIR, MAX_BYTES
    from .web_actions import post_attrs
    if open_path:
        folder = open_path.rpartition("/")[0]
    starred = starred or set()
    keep = f"&id={q(chat_id)}" if chat_id else ""
    prefix = folder + "/" if folder else ""
    subs: dict[str, dict] = {}
    here_docs = []
    for d in listing:
        path = d["path"]
        if not (path in starred if favorites_only else path.startswith(prefix)):
            continue
        rest = path if favorites_only else path[len(prefix):]
        n = 0 if counts is None else counts.get(path) or 0
        if not favorites_only and "/" in rest:
            s = subs.setdefault(rest.partition("/")[0], {"docs": 0, "marked": False, "comments": 0, "bytes": 0, "mtime": 0.0})
            s["docs"] += 1
            s["marked"] |= path in marked
            s["comments"] += n
            s["bytes"] += d["bytes"]
            s["mtime"] = max(s["mtime"], d["mtime"])
            continue
        parent, slash, filename = rest.rpartition("/")
        here_docs.append((parent + slash + d.get("title", filename), d, n))
    sort = doc_sort(sort)
    key, reverse = DOC_SORTS[sort]
    # By name first, then by the key: sorted() is stable (reversed too), so equal sizes or times stay A→Z.
    by = (lambda name, row: name.casefold()) if key == "name" else (lambda name, row: row[key])
    here_docs = sorted(sorted(here_docs, key=lambda x: x[0].casefold()), key=lambda x: by(x[0], x[1]), reverse=reverse)
    folder_rows = sorted(sorted(subs.items(), key=lambda x: x[0].casefold()), key=lambda x: by(x[0], x[1]),
                         reverse=reverse)
    items = []
    for shown, d, n in here_docs:
        path = d["path"]
        big = d["sha"] == "too-big"
        items.append(h('<div class="docrow"><a href="?doc={u}{keep}" data-open-doc="{p}">'
                       '<span{tip}>{dot}{f}{new}{ccount}{big}</span>'
                       '<span class="dim docsize" title="{b} bytes">{size}</span>{when}</a>{star}</div>',
                       u=q(path), keep=keep + ("&fav=1" if favorites_only else ""), p=path, f=shown,
                       tip=_document_title_tip(path, d.get("title")),
                       b=f"{d['bytes']:,}", size=size_label(d["bytes"]), when=when_label(d["mtime"]),
                       dot=_DOT if path in marked else "",
                       new=page_dot(name, "docs", path, d["sha"]) if d.get("changed") else "", star=_doc_star(name, path, path in starred, archived),
                       ccount=h(' <span class="ccount" title="open comments">💬 {n}</span>', n=n) if n > 0 else "",
                       big=h(' <span class="bad toobig" title="over {m}: it cannot be shown or edited here, only downloaded">'
                             'too big to show</span>', m=size_label(MAX_BYTES)) if big else ""))
    folders = [h('<a href="?dir={u}{keep}" data-open-dir="{p}" class="folder"><span>{dot}📁 {f} '
                 '<span class="dim">· {k} document{s}</span>{ccount}</span>'
                 '<span class="dim docsize" title="{b} bytes in all">{size}</span>{when}</a>',
                 u=q(prefix + f), keep=keep, p=prefix + f, f=f, k=s["docs"], s="" if s["docs"] == 1 else "s",
                 b=f"{s['bytes']:,}", size=size_label(s["bytes"]), when=when_label(s["mtime"]),
                 dot=_DOT if s["marked"] else "",
                 ccount=h(' <span class="ccount" title="open comments">💬 {n}</span>', n=s["comments"])
                 if s["comments"] else "") for f, s in folder_rows]
    inside = h(' in {f}/', f=folder) if folder else ""
    new = h('<details class="newdoc" data-key="newdoc"><summary>New document</summary><form data-post="/docs/{n}/save" '
            'data-after="doc-saved"{a}><input type="hidden" name="sha" value="none">'
            '<input type="hidden" name="dir" value="{dir}"><label>Document name{inside} '
            '<input name="path" required placeholder="plan, or folder/plan" '
            'pattern="(?!.*[\\p{{Default_Ignorable_Code_Point}}\\u{{13441}}\\u{{13442}}])[\\p{{L}}\\p{{N}}](?:[\\p{{L}}\\p{{M}}\\p{{N}} _.,\'’\\-]|\\([\\p{{L}}\\p{{M}}\\p{{N}} _.,\'’\\-]*\\))*(/[\\p{{L}}\\p{{N}}](?:[\\p{{L}}\\p{{M}}\\p{{N}} _.,\'’\\-]|\\([\\p{{L}}\\p{{M}}\\p{{N}} _.,\'’\\-]*\\))*)*" maxlength="80"></label>'
            '<textarea name="text" hidden></textarea><button type="submit" class="small">Create</button></form></details>',
            n=q(name), dir=folder, inside=inside, a=post_attrs("Documents", actions.RUN_NOW_S))
    parent, _, here = folder.rpartition("/")
    if open_path:
        title = h('<button type="button" class="small" data-back-docs data-dir="{f}" aria-label="Back to {to}">← {w}'
                  '</button>', f=folder, w=here or "Documents",
                  to=f"{folder}/" if folder else "the documents")
    elif folder and not favorites_only:            # Documents / a / b: each one above is a link up
        steps = folder.split("/")
        crumbs = [h('<a href="?dir={keep}" data-open-dir="">Documents</a>', keep=keep)] + [
            h('<a href="?dir={u}{keep}" data-open-dir="{p}">{s}</a>', u=q("/".join(steps[:k + 1])), keep=keep, p="/".join(steps[:k + 1]),
              s=s) for k, s in enumerate(steps[:-1])] + [h('<b>{s}</b>', s=here)]
        title = h('<button type="button" class="small" data-back-docs data-dir="{p}" aria-label="Up to {w}">←</button> '
                  '<span class="crumbs">{c}</span>', p=parent, w=f"{parent}/" if parent else "the documents",
                  c=join([crumbs[0]] + [h(' / {c}', c=c) for c in crumbs[1:]]))
    else:
        title = Html("")
    entries = folders + items
    empty = (Html('<p class="dim">No favorites yet: star a document with ☆.</p>') if favorites_only else
             h('<p class="dim">No documents in {f}/ (any more).</p>', f=folder) if folder else
             h('<p class="dim">No current files.</p>') if archived else
             h('<p class="dim">none yet: ask {n} for one, it appears here as it writes it.</p>', n=name))
    controls = (h('{expand}<a class="small" href="{url}" target="_blank" rel="noopener" '
                  'data-popout="shaft-doc-{name}/{rel}{suffix}">Pop out</a>',
                  expand=FULLSCREEN, url=_doc_url(name, open_path, chat_id, True), name=name, rel=open_path,
                  suffix=f"/{chat_id}" if chat_id else "")
                if open_path and text is not None and not problem else Html(""))
    toggle = h('<a class="docfavorites{on}" href="?list=1&amp;sort={sort}{keep}" data-doc-favorites="{next}" '
               'data-dir="{folder}" data-focus="doc-favorites"{current}>★ Favorites</a>',
               sort=sort, keep=keep + (f"&dir={q(folder)}" if folder else "") + ("" if favorites_only else "&fav=1"),
               on=" on" if favorites_only else "", next="0" if favorites_only else "1", folder=folder,
               current=Html(' aria-current="true"') if favorites_only else "") if listing or favorites_only else ""
    head = h('<div class="docshead">{title}{new}{controls}<button type="button" '
             'class="small closedocs" data-close-docs aria-label="Close the documents">{x}</button></div>{list}',
             x=_CLOSE, title=title, controls=controls, new="" if open_path or archived else new,
             list="" if open_path else h('{toggle}{s}<div class="doclist">{i}</div>', toggle=toggle,
                                         i=join(entries) if entries else empty,
                                         s=_sort_bar(sort, folder, chat_id, favorites_only=favorites_only)
                                         if len(entries) > 1 else ""))
    too_big = open_path and problem and any(d["path"] == open_path and d["sha"] == "too-big" for d in listing)
    view = _document_view(name, open_path, text, sha, problem, too_big=too_big, saved=saved,
                          threads=threads, counts=counts, thread=thread, archived=archived, chat_id=chat_id,
                          history=history,
                          title=next((d.get("title") for d in listing if d["path"] == open_path), None))
    if archived:
        return join([_archived_docs_notice(name, open_path, folder), head, view])
    return join([head, view])


def _doc_url(name: str, path: str, cid: str, popout: bool) -> str:
    if popout:
        return f"/i/{q(name)}/doc?path={q(path)}&cid={q(cid or 'from')}"
    return f"/i/{q(name)}/chat?doc={q(path)}" + (f"&id={q(cid)}" if cid else "")


def _document_history(name: str, path: str, url: str, history: dict, zoom: Html, heading: Html, *,
                      read_only: bool = False) -> Html:
    from . import actions
    from .web_actions import post_attrs

    def label(row: dict, current: bool) -> Html:
        at = datetime.fromisoformat(row["at"])
        return h('{current}<time datetime="{at}">{when}</time> · {by} · +{added} −{removed} lines',
                 current=Html('<strong>Current version</strong> · ') if current else "",
                 at=row["at"], when=at.astimezone().strftime("%Y-%m-%d %H:%M"),
                 by="You" if row["by"] == "operator" else row["by"], added=row["added"], removed=row["removed"])

    selected = history.get("version")
    back = h('<a class="small" href="{u}"{a}>Back to document</a>',
             u=url, a=Html(' data-doc-history=""') if not read_only else "")
    if problem := history.get("problem"):
        body = h('<p class="bad">{problem}</p>', problem=problem)
    elif selected:
        latest = next(iter(history["versions"]), selected)
        current = selected["id"] == latest["id"]
        restore = (Html("") if current or read_only else
                   h('<form class="act" data-post="/docs/{n}/restore" data-after="doc-restored" '
                     'data-confirm="Restore this version?"{a}><input type="hidden" name="path" value="{p}">'
                     '<input type="hidden" name="id" value="{id}"><input type="hidden" name="sha" value="{sha}">'
                     '<button type="submit" class="small">Restore this version</button>'
                     '<div class="bad wrap" data-refusal></div></form>',
                     n=q(name), p=path, id=selected["id"], sha=latest["sha"], a=post_attrs("Documents", actions.RUN_NOW_S)))
        body = h('<p>{label}</p><a class="small" href="{url}&amp;history=list"{a}>All versions</a>'
                 '{restore}<details data-key="doc-changes-{path}-{id}"><summary>Changes</summary>{diff}</details>'
                 '<div class="docmd">{md}</div>',
                 label=label(selected, current), url=url, restore=restore, path=path, id=selected["id"],
                 a=Html(' data-doc-history="list"') if not read_only else "",
                 diff=h('<pre class="diff">{d}</pre>', d=selected["changes"]) if selected["changes"] else
                 Html('<p class="dim">No changes to show.</p>'), md=markdown(selected["text"]))
    else:
        body = h('<ul class="docversions">{rows}</ul>', rows=join(
            h('<li><a href="{u}&amp;history={id}"{a}>{label}</a></li>',
              u=url, id=row["id"], label=label(row, i == 0),
              a=h(' data-doc-history="{id}"', id=row["id"]) if not read_only else "")
            for i, row in enumerate(history["versions"])))
        if not history["versions"]:
            body = Html('<p class="dim">No versions are available.</p>')
    return h('<section class="docview doc-history"{hold}><div class="doctitle">{heading}{zoom}{back}</div>'
             '<h2 tabindex="-1">History</h2>{body}</section>',
             hold=Html(' data-doc-version="1"') if selected and not read_only else "", heading=heading, zoom=zoom,
             back=back if selected or not read_only else "", body=body)


def archive_add_control(name: str, path: str, doc: str | None) -> Html:
    from .web_actions import post_attrs
    if doc:
        return h('<p><a class="small" href="/archive?doc={id}">In the archive</a></p>', id=q(doc))
    return h('<form class="act" data-post="/archive/add"{a}>'
             '<input type="hidden" name="instance" value="{n}"><input type="hidden" name="path" value="{p}">'
             '<button type="submit" class="small">Add to the archive</button></form>',
             n=name, p=path, a=post_attrs("Documents"))


def archive_folder_control(name: str, folder: str, kept: bool) -> Html:
    from .web_actions import post_attrs
    return h('<form class="act" data-post="/archive/folder"{a}><input type="hidden" name="instance" value="{n}">'
             '<input type="hidden" name="folder" value="{f}"><input type="hidden" name="keep" value="{keep}">'
             '<button type="submit" class="small">{label}</button></form>',
             n=name, f=folder, keep="0" if kept else "1", a=post_attrs("Documents"),
             label="Leave this folder out of the archive" if kept else "Let this folder's documents enter the archive")


def _archive_change(doc: str, action: str, label: str, *, path: str = "", confirm: str = "") -> Html:
    from .web_actions import post_attrs
    return h('<form class="act" data-post="/archive/change" data-after="reload"{confirm}{a}>'
             '<input type="hidden" name="id" value="{id}"><input type="hidden" name="action" value="{action}">'
             '{path}<button type="submit" class="small">{label}</button></form>',
             id=doc, action=action, label=label, a=post_attrs("Archive"),
             path=h('<input type="hidden" name="path" value="{p}">', p=path) if path else "",
             confirm=h(' data-confirm="{t}"', t=confirm) if confirm else "")


def _archive_meta(doc: dict) -> Html:
    state = {"there": "", "gone": "Its file is gone.", "deleted": "Its instance was deleted."}[doc["file"]]
    moved = doc["moved_to"]
    return h('<p class="dim">{n}/{path} · {at} · {versions} {v}{comments}</p>{labels}{state}{problem}{moved}',
             labels=h('<p class="dim">{t}</p>', t=" · ".join(f"{one['kind']}: {one['name']}" for one in doc["labels"]))
             if doc["labels"] else "",
             n=doc["instance"], path=doc["path"], at=when_label(datetime.fromisoformat(doc["at"]).timestamp()),
             versions=doc["versions"], v="version" if doc["versions"] == 1 else "versions",
             comments=h(" · {n} open {c}", n=doc["open_comments"], c="comment" if doc["open_comments"] == 1 else "comments")
             if doc["open_comments"] else "",
             state=h('<p class="dim">{t}</p>', t=state) if state else "",
             problem=h('<p class="bad wrap">{t}</p>', t=doc["problem"]) if doc["problem"] else "",
             moved=h('<p>The same text is now at {path}.</p>{button}', path=moved,
                     button=_archive_change(doc["id"], "moved", "It was moved", path=moved)) if moved and not doc["trashed"] else "")


def _archive_readers(held: dict[str, dict[str, str]], section: dict) -> Html:
    from . import archive_access
    seen = [f"{r['instance']} ({r['level']})" for r in archive_access.readers(held, section["id"], section["private"])]
    return h('<p class="dim">{t}</p>', t="Who else can see it: " + (", ".join(seen) or "no instance"))


def archive_listing(found: dict, held: dict[str, dict[str, str]]) -> Html:
    sections = {s["id"]: s for s in found["sections"]}
    active, trash = {}, []
    for doc in found["documents"]:
        row = h('<p><a href="/archive?doc={id}">{title}</a></p>{meta}',
                id=q(doc["id"]), title=doc["title"], meta=_archive_meta(doc))
        if doc["trashed"]:
            trash.append(h('<li>{row}{restore}{delete}</li>', row=row,
                           restore=_archive_change(doc["id"], "untrash", "Take out of the trash"),
                           delete=_archive_change(doc["id"], "delete", "Delete for good",
                                                  confirm="Delete this document and all its versions for good? "
                                                  "Backups made before keep it until they expire, normally within four weeks.")))
        else:
            active.setdefault(doc["section"], []).append(h('<li>{row}</li>', row=row))
    backup = found["backup"]
    return h('{active}{trash}<p class="dim">Last good backup: {at}. Archive size: {size}.</p>',
             active=join(h('<section class="panel"><h2>{title}</h2>{who}<ul>{rows}</ul></section>',
                           title=sections[section]["title"], who=_archive_readers(held, sections[section]), rows=join(rows)) for section, rows in active.items()) if active else
             Html('<p>No documents in the archive yet. They enter by themselves, a few at a time.</p>'),
             trash=h('<details class="panel"><summary>Trash ({n})</summary><ul>{rows}</ul></details>',
                     n=len(trash), rows=join(trash)) if trash else "",
             at=when_label(datetime.fromisoformat(backup["at"]).timestamp()) if backup["at"] else "none yet",
             size=size_label(backup["bytes"]))


def archive_unsaved(name: str, unsaved: list[dict], token: str) -> Html:
    from .web_actions import delete_button
    if unsaved:
        rows = join(h('<li><p>{path}</p><p class="dim">{why}</p></li>', path=d["path"], why=d["why"])
                    for d in unsaved)
        body = h("<p>These documents are not in the archive, or not up to date there. They will be lost:</p>"
                 "<ul>{rows}</ul>", rows=rows)
    else:
        body = h("<p>Everything the archive should keep of {name} is in it.</p>", name=name)
    return h('<section class="panel">{body}{form}</section>', body=body, form=delete_button(name, unsaved=token))


def _archive_links(links: list[dict]) -> Html:
    said = {("related", "out"): "See also", ("related", "in"): "See also", ("revises", "out"): "Takes the place of",
            ("revises", "in"): "Replaced by", ("cites", "out"): "Cites", ("cites", "in"): "Cited in"}
    rows = []
    for one in links:
        version = h("&amp;history={n}", n=one["version"]) if one["words"] and one["way"] == "out" else ""
        name = h('<a href="/archive?doc={id}{version}">{title}</a>', id=q(one["document"]), version=version,
                 title=one["title"]) if not one["deleted"] else Html("a document deleted for good")
        rows.append(h("<li>{said}: {name}{words}</li>", said=said[one["kind"], one["way"]], name=name,
                      words=h("<blockquote>{t}</blockquote>", t=one["words"]) if one["words"] else ""))
    return h("<h3>Links</h3><ul>{rows}</ul>", rows=join(rows)) if rows else Html("")


def archive_document(doc: dict, history: dict) -> Html:
    from . import doc_comments
    name, path, sha = doc["instance"], doc["path"], doc["sha"]
    url = f"/archive?doc={q(doc['id'])}"
    content = ""
    if not history["version"]:
        threads = [{**t, **doc_comments.shown_place(t, sha)} for t in doc["threads"]]
        content = h('<div class="docmd">{md}</div>{threads}', md=markdown(doc["text"]),
                    threads=_threads_list(name, path, sha, threads, text=doc["text"], read_only=True))
    return h('<p><a href="/archive">All archived documents</a></p><section class="panel"><h2>{title}</h2>'
             '{meta}{links}{live}{trash}{content}{history}</section>', links=_archive_links(doc["links"]), title=doc["title"], meta=_archive_meta(doc),
             live=h('<p><a href="{u}">Open the live document</a></p>', u=_doc_url(name, path, "", False))
             if doc["file"] == "there" else "",
             trash=Html('<p class="dim">In the trash.</p>') if doc["trashed"] else
             _archive_change(doc["id"], "trash", "Move to the trash"), content=content,
             history=_document_history(name, path, url, history, Html(""), Html(""), read_only=True))


def _archived_docs_notice(name: str, path: str, folder: str = "") -> Html:
    return h('<p>Current files — not as they were in this chat</p><p><a href="/i/{n}/chat{query}">'
             'Open in the current chat to edit or comment</a></p>', n=q(name),
             query=f"?doc={q(path)}" if path else f"?dir={q(folder)}" if folder else "")


_DOC_ZOOM = Html('<div class="doczoom">'
                 '<button type="button" class="small" data-doc-zoom="-1" data-focus="doc-zoom-out" '
                 'title="Smaller text" aria-label="Smaller text">A−</button>'
                 '<button type="button" class="small" data-doc-zoom="0" data-focus="doc-zoom-reset" '
                 'title="Actual size" aria-label="Actual size">100%</button>'
                 '<button type="button" class="small" data-doc-zoom="1" data-focus="doc-zoom-in" '
                 'title="Larger text" aria-label="Larger text">A+</button></div>')


def _document_title_tip(path: str, title: str | None) -> Html:
    return h(' title="{p}"', p=path) if title and title != path.rpartition("/")[2] else Html("")


def _document_view(name: str, open_path: str, text: str | None, sha: str, problem: str = "", *,
                   too_big: bool = False, saved: dict | None = None, threads: list[dict] | None = None,
                   counts: dict | None = None, thread: str = "", archived: bool = False, chat_id: str = "",
                   popout: bool = False, history: dict | None = None, title: str | None = None) -> Html:
    """Render the open document in the drawer or in its own window."""
    from . import actions
    from .docs import DIR
    from .web_actions import post_attrs
    tip = _document_title_tip(open_path, title)
    heading = h('<b{tip}>{title}</b>', tip=tip, title=title if tip else open_path)
    download_url = f"/i/{q(name)}/file?path={q(DIR + '/' + open_path)}"
    download = download_icon(download_url)
    notice = _archived_docs_notice(name, open_path) if archived and popout else Html("")
    if problem:
        return join([notice, h('<div class="doctitle">{heading}</div>', heading=heading) if tip else "",
                     h('<p class="bad">{p}</p>{d}', p=problem,
                               d=h('<p>{i} <a href="{url}"{attr}>Download {f}</a></p>',
                                   i=ICONS["download"], url=download_url, f=open_path.rpartition("/")[2],
                                   attr=Html(" download") if popout else "") if too_big else "")])
    if not open_path:
        return Html("")
    if text is None:
        return join([notice, h('<p class="dim">{p} is not there (any more).</p>', p=open_path)])
    copy = h('<button type="button" class="copy small icon" data-copy-doc title="Copy the document’s Markdown" '
             'aria-label="Copy the document">{icon}</button>', icon=ICONS["copy"])
    zoom = _DOC_ZOOM if popout else Html("")
    exports = h('<a class="small" href="/docs/{n}/word?path={path}" download>Word</a>'
                '<button type="button" class="small" data-doc-google="/docs/{n}/google" '
                'data-path="{p}">Google Docs</button>', n=q(name), path=q(open_path), p=open_path) if popout else Html("")
    if archived:
        return join([notice, h('<div class="docview" data-read-only="1" data-page-instance="{n}" data-page-id="{p}" data-page-version="{s}">'
                               '<div class="doctitle">{heading}{zoom}{copy}{d}{exports}</div>'
                               '<div class="docmd">{md}</div><textarea class="raw" hidden readonly>\n{raw}</textarea></div>',
                               heading=heading, zoom=zoom, copy=copy, d=download, exports=exports, n=name, p=open_path, s=sha,
                               md=markdown(text), raw=text)])
    if history is not None:
        return _document_history(name, open_path, _doc_url(name, open_path, chat_id, popout), history, zoom, heading)
    if saved:
        saved = {**saved, "name": name, "path": open_path}
    commenting = threads is not None or counts is not None
    tattr, cbtn, tlist = Html(""), Html(""), Html("")
    annotations = [] if popout else None
    if commenting:
        payload = json.dumps([
            {"id": t["id"], "state": t["state"], "anchor": t["anchor"],
             **({"place": t["place"]} if "place" in t else {})}
            for t in (threads or [])
        ], separators=(",", ":"))
        tattr = h(' data-threads="{j}"', j=payload)
        cbtn = Html('<button type="button" class="small" data-comment-doc '
                    'aria-label="Comment on the whole document">💬</button>')
        if popout:
            cbtn = join([cbtn, Html('<button type="button" class="small" data-comment-editor-selection hidden>'
                                    'Comment on selection</button>')])
        tlist = _threads_list(name, open_path, sha, threads or [], thread, text=text, annotations=annotations)
    rich = h('<div data-doc-editor="{source}" data-doc-annotations="{annotations}" hidden></div>'
             '<p class="dim" data-doc-editor-status role="status" hidden></p>', source=json.dumps(text), annotations=json.dumps({
                 "threads": [entry for t in (threads or []) if (entry := _doc_annotation_thread(t)) is not None],
                 "suggestions": annotations,
             })) if popout else Html("")
    toggle = Html('<button type="button" data-doc-editor-toggle>Markdown</button>') if popout else Html("")
    edit = (h('<select class="small" data-doc-mode-picker data-focus="doc-edit" data-suggest-url="/docs/{n}/suggest" '
              'aria-label="Mode"><option value="view">View</option><option value="edit">Edit</option>'
              '<option value="suggest">Suggest</option></select>', n=q(name)) if popout else
            h('<button type="button" class="small icon" data-edit-doc data-focus="doc-edit" title="Edit the document" '
              'aria-label="Edit the document">{edit}</button>', edit=ICONS["edit"]))
    suggest_actions = Html('<div class="actions" data-doc-suggest-actions hidden>'
                           '<button type="button" data-send-suggestions>Send suggestions</button>'
                           '<button type="button" data-discard-suggestions>Discard</button></div>') if popout else Html("")
    return h('<div class="docview" data-doc="{p}" data-sha="{s}" data-page-instance="{instance}" data-page-id="{p}" data-page-version="{s}"{tattr}><div class="doctitle">{heading}'
             '{edit}{cbtn}'
             '<a class="small icon" href="{history_url}" data-doc-history="list" title="History" aria-label="History">{hist}</a>'
             '{zoom}{copy}{pin}'
             '{download}{exports}<form class="docdelete" data-post="/docs/{n}/delete" data-after="doc-deleted" '
             'data-confirm="Delete {p}?"{a}><input type="hidden" name="path" value="{p}">'
             '<input type="hidden" name="sha" value="{s}"><button type="submit" class="small icon" '
             'title="Delete the document" aria-label="Delete the document">{delete}</button></form>'
             '</div><div class="bad wrap" data-delete-refusal></div>{tlist}{over}<div class="docmd">{md}</div>'
             '<textarea class="raw" hidden readonly>\n{raw}</textarea>'
             '<form class="docedit" data-post="/docs/{n}/save" data-after="doc-saved"{a} hidden>'
             '<input type="hidden" name="path" value="{p}"><input type="hidden" name="sha" value="{s}">'
             '<p class="dim" data-doc-draft role="status"></p>{rich}'
             '<label data-doc-markdown>Markdown of {p}<textarea name="text" spellcheck="true" aria-label="Markdown of {p}">'
             '\n{raw}</textarea></label><div class="actions"{edit_actions}>'
             '<button type="submit">Save</button><button type="button" data-cancel-edit>Cancel</button>{toggle}'
             '<span class="dim">{n} hears of your change: with your next message, or now if it is replying</span>'
             '</div>{suggest_actions}<div class="bad wrap" data-refusal></div></form></div>',
             edit_actions=Html(" data-doc-edit-actions") if popout else "", suggest_actions=suggest_actions,
             p=open_path, heading=heading, s=sha, n=q(name), instance=name, tattr=tattr, cbtn=cbtn, tlist=tlist, edit=edit,
             zoom=zoom, copy=copy,
             pin=doc_pin_button(name, open_path),
             hist=icon("history", 16),
             delete=ICONS["delete"], history_url=_doc_url(name, open_path, chat_id, popout) + "&history=list",
             over=_overwritten(saved, sha, text), a=post_attrs("Documents", actions.RUN_NOW_S), download=download,
             rich=rich, toggle=toggle, exports=exports,
             md=markdown(text) if text.strip() else Html('<p class="dim">(empty)</p>'), raw=text)


def attachment_panel(name: str, file_name: str, url: str, text: str | None, problem: str = "") -> Html:
    """A text file the instance sent you, read-only in the documents panel (?att=): it is the message's, not a document
    in notes/docs/, so nothing here edits, comments on or deletes it. `problem`: why it shows no text (Download still
    works whenever there is a file to download)."""
    expand = FULLSCREEN if text is not None else Html("")
    head = h('<div class="docshead"><button type="button" class="small" data-back-docs aria-label="Back to the documents">'
             '← Documents</button> <span class="dim">sent by {n}</span>{expand}<button type="button" class="small '
             'closedocs" data-close-docs aria-label="Close the documents">{x}</button></div>', n=name, expand=expand,
             x=_CLOSE)
    download = download_icon(url) if url else Html("")
    if text is None:
        return join([head, h('<p class="bad">{p}</p>', p=problem or f"{file_name} cannot be shown."),
                     h('<p>{d}</p>', d=download) if url else Html("")])
    body = text_view(file_name, text) if text.strip() else Html('<p class="dim">(empty)</p>')
    return join([head, h('<div class="docview" data-read-only="1"><div class="doctitle"><b>📎 {f}</b> {d}</div>'
                         '<div class="docmd">{b}</div></div>', f=file_name, d=download, b=body)])


def _comment_chips(items: list[dict] | None, kind: str = "", current_chat: str = "") -> Html:
    """💬 chips on a turn: comments the operator sent, or threads the reply answered or opened."""
    if not items:
        return Html("")
    from . import doc_comments
    pre = f"{kind} " if kind else ""
    chips = []
    for item in items:
        doc, tid = item["doc"], item["id"]
        if match := doc_comments.ARTIFACT.fullmatch(doc):
            slug = match[1]
            base = f"/i/{q(current_chat)}/chat" if current_chat else ""
            attrs = "" if current_chat else h(' data-open-artifact="{s}" data-open-thread="{id}"', s=slug, id=tid)
            chips.append(h(' <a class="commentchip" href="{base}?art={u}&amp;thread={id}"{attrs}>💬 {pre}{id}</a>',
                           base=base, u=q(slug), id=tid, attrs=attrs, pre=pre))
        else:
            chips.append(h(' <a class="commentchip" href="?doc={u}&amp;thread={id}" data-open-doc="{doc}" '
                           'data-open-thread="{id}">💬 {pre}{id}</a>', u=q(doc), doc=doc, id=tid, pre=pre))
    return join(chips)


def _reply_failure(f: dict | None) -> Html:
    """A failed reply's note (web_chat.failure): why, in words, what to do, Retry when there is a message to send again
    (one tap with retry_of, else after its confirm), and the raw error under Technical details."""
    if not f:
        return Html("")
    if f["kind"] == "stopped":
        return h('<p class="warn recovery">{why}</p>', why=f["why"])
    links = join(join([Html(" · ") if i else Html(""), h('<a href="{u}">{l}</a>', u=x["url"], l=x["label"])])
                 for i, x in enumerate(f["links"]))
    retry = f["retry"]
    if retry and retry["confirm"] is None:
        recovery = h('<button type="button" class="small retry" data-retry="{text}" data-retry-of="{k}">Retry</button>',
                     text=retry["text"], k=retry["retry_of"])
    elif retry:
        # a retry_of here (a failed opening's Retry) goes with the confirm: it is how the server knows a re-ask
        of = Html("") if retry["retry_of"] is None else h(' data-retry-of="{k}"', k=retry["retry_of"])
        recovery = join([h('<button type="button" class="small retry" data-retry="{text}"{of} data-retry-confirm="{c}">'
                           'Retry</button> ', text=retry["text"], of=of, c=retry["confirm"]), links])
    else:
        recovery = links
    return h('<div class="reply-failure"><p class="failure-why"><strong>{why}</strong></p>'
             '<p class="dim failure-action">{action}</p><div class="actions">{recovery}</div>'
             '<details class="tech"><summary>Technical details</summary><pre>{raw}</pre></details></div>',
             why=f["why"], action=f["action"], recovery=recovery, raw=f["detail"])


def _turn_time(ts: str) -> Html:
    """Stored timestamps use the supervisor's local time, as do the other UI dates."""
    return h('<time datetime="{iso}" title="{full}">{short}</time>',
             iso=ts, full=ts.replace("T", " "), short=ts[11:16]) if ts else Html("")


def _later_card(m: dict) -> Html:
    """What the operator left for the instance's next cycle (web_chat.background): their own message, in the chat
    though not a turn of it — waiting in its inbox, or read once a cycle has taken it up."""
    from . import web_chat
    return _later_item(web_chat.message_item(m.get("to", ""), m, {}))


def _edit_form(route: str, key: str, text: str, fields: dict, attrs: Html) -> Html:
    """Edit for a message still waiting (queued for after the reply, or left for the next cycle): its words in a box,
    Save posts them; the server refuses, saying why, once it has gone (web_chat.requeue / recycle)."""
    return h('<details class="act editwait" data-key="{key}"><summary class="act small">Edit</summary>'
             '<form class="act" data-post="{route}"{a}>{hidden}'
             '<textarea name="text" rows="3" maxlength="20000" aria-label="Edit the message">{text}</textarea>'
             '<button type="submit" class="act small">Save</button></form></details>',
             key=key, route=route, a=attrs, text=text,
             hidden=join(h('<input type="hidden" name="{k}" value="{v}">', k=k, v=v) for k, v in fields.items()))


def _later_item(it: dict, cancel: Html = Html("")) -> Html:
    atts = join(h('<a href="{u}" target="_blank">📎 {n}</a>', u=file_url(a["path"]), n=a["name"])
                for a in it["attachments"])
    state = "cancelled" if it.get("cancelled") else "read" if it["read"] else "waiting"
    if it.get("edited") and not it.get("cancelled"):
        state += " · edited"
    return h('<div class="turn me later" data-k="{key}" data-raw="{raw}"{mid}><div class="who">you <span class="dim">{ts}</span> '
             '<a href="/messages/{f}" class="laterchip {state}" title="Not answered now: it reads this in its next '
             'cycle">⏾ next cycle · {state}</a>{chips}<button type="button" class="copy small icon" data-copy '
             'title="copy the message as Markdown" aria-label="Copy the message">{copy}</button></div>'
             '<div class="{cls}">{text}</div><div class="atts">{a}</div>{cancel}</div>',
             key=it["key"], f=q(it["file"]), raw=it["text"], ts=_turn_time(it["ts"]),
             cls="cancelled-text" if it.get("cancelled") else "", cancel=cancel,
             state=state, mid=_mid_attr(it["mid"]),
             chips=_comment_chips(it["comments"]), copy=ICONS["copy"],
             text=_my_text(it["text"]) if it["text"] else Html(""), a=atts)


def _feedback_buttons(name: str, target: dict, ratings: dict) -> Html:
    from . import feedback
    return _thumbs(name, target, ratings.get(feedback.key(target)))


def _thumbs(name: str, target: dict, item: dict | None) -> Html:
    """The thumbs on a reply, message or cycle, lit according to its rating."""
    from . import feedback
    item = item or {}
    fields = ({"kind": "chat", "cid": target["chat"], "k": target["k"]} if target["kind"] == "chat"
              else target)
    return h('<span class="feedback" data-feedback-name="{n}" data-feedback-target="{target}" '
             'data-feedback-id="{id}" data-feedback-reason="{reason}" data-feedback-thumb="{thumb}"{about}>'
             '{buttons}{send}</span>',
             n=name, target=json.dumps(fields), id=item.get("id", ""), reason=item.get("reason", ""),
             thumb=item.get("thumb", ""), about=h(' data-feedback-about="{about}"', about=item["about"])
             if item.get("about") else Html(""),
             send=(h('<span class="dim small">sent {time}</span>', time=_turn_time(item["sent"]["ts"]))
                   if item.get("sent") else h('<button type="button" class="small" data-feedback-send>Send…</button>')
                   if item else Html("")),
             buttons=join(h('<button type="button" class="small icon" data-thumb="{thumb}" aria-pressed="{pressed}" '
                            'aria-label="{label}" title="{title}" data-focus="feedback-{key}-{thumb}">{icon}</button>',
                            thumb=thumb, pressed="true" if item.get("thumb") == thumb else "false", label=label,
                            title=item.get("reason") or label, key=feedback.key(target), icon=icon("thumb-" + thumb, 16))
                          for thumb, label in (("up", "Thumbs up"), ("down", "Thumbs down"))))


def _sent_cards(name: str, sent: list[dict], archived: bool = False) -> list[Html]:
    """What the instance sent the operator (send_message), one card each; Reply quotes it in the composer, and a quoted
    question is answered by the message that quotes it (web_chat.answer_quoted), as a Telegram reply answers it.
    data-sent-at: when it came, so opening the chat can start at the first one this browser has not seen (web.js)."""
    from . import feedback, web_chat
    ratings = feedback.by_target(name)
    return [_message_item(name, web_chat.message_item(name, m, ratings), archived) for m in sent]


def _seen_attrs(name: str, key: str | None, attr: str, ts: str) -> Html:
    """What web.js marks seen once it is on screen: the instance, the feed it is in (a thread's id, or "from": its
    unread mark in the rail) and when it came."""
    return h(' data-seen-inst="{n}"{k} data-{a}="{ts}"', n=name, a=attr, ts=ts,
             k=h(' data-seen-key="{k}"', k=key) if key else Html(""))


def _mail_attachments(md: dict) -> Html:
    def line(a):
        state = a.get("signed") or {}
        label = {"signed": "the copy you signed on " + str(state.get("at", ""))[:10],
                 "changed": "not the copy you signed", "unsigned": "not signed"}.get(state.get("state"))
        return h('<li>{name} <span class="dim">({size}){label}</span></li>',
                 name=a["name"], size=size_label(int(a["size"])), label=h(' · {label}', label=label) if label else "")
    items = join(line(a) for a in md.get("attachments") or [])
    return h('<div class="mail-attachments"><span class="dim">Attachments</span><ul>{items}</ul></div>',
             items=items) if items else Html("")


def _mail_editor(name: str, file: str, md: dict) -> Html:
    sender = md.get("from") or md.get("account") or ""
    from_line = h('<p class="dim mail-from">From {sender}</p>', sender=sender) if sender else Html("")
    formatted = (h('<p class="warn mail-formatted">This email has formatting made in Gmail. '
                   'Changing its text here replaces that formatting with plain text.</p>')
                 if md.get("formatted") else Html(""))
    url = md.get("url")
    gmail_link = (h('<p class="mail-link"><a href="{url}" target="_blank" rel="noopener">Open in Gmail</a></p>',
                    url=url)
                  if isinstance(url, str) and url.startswith(("https://", "http://")) else Html(""))
    return h(
        '<div class="question-draft question-mail" data-mail-draft="1">'
        '<input type="hidden" name="mail_version" value="{version}">'
        '{from_line}'
        '<label for="mail-to-{file}">To</label>'
        '<textarea class="mail-header" id="mail-to-{file}" name="mail_to" rows="1">\n{to}</textarea>'
        '<label for="mail-cc-{file}">Cc</label>'
        '<textarea class="mail-header" id="mail-cc-{file}" name="mail_cc" rows="1">\n{cc}</textarea>'
        '<label for="mail-bcc-{file}">Bcc</label>'
        '<textarea class="mail-header" id="mail-bcc-{file}" name="mail_bcc" rows="1">\n{bcc}</textarea>'
        '<label for="mail-subject-{file}">Subject</label>'
        '<textarea class="mail-header" id="mail-subject-{file}" name="mail_subject" rows="1">\n{subject}</textarea>'
        '{formatted}'
        '<label for="mail-text-{file}">Body</label>'
        '<textarea id="mail-text-{file}" name="mail_text" maxlength="{max}" rows="8">\n{text}</textarea>'
        '{att_block}{gmail_link}<p class="dim"><small>Don\'t send saves any changes you make here in Gmail\'s Drafts. '
        '{name} is told what you changed, Bcc included, whether you send or not.</small></p></div>',
        name=name, file=file, version=md.get("version") or "", from_line=from_line,
        to=md.get("to") or "", cc=md.get("cc") or "", bcc=md.get("bcc") or "",
        subject=md.get("subject") or "", formatted=formatted,
        max=md.get("max") or 50000, text=md.get("text") or "",
        att_block=_mail_attachments(md), gmail_link=gmail_link)


def _mail_settled(md: dict, other: str | None = None) -> Html:
    state = md.get("state")
    other_html = h('<p class="question-answer">Other: {other}</p>', other=other) if other else Html("")
    if state == "sent":
        at = str(md.get("sent") or "")[11:16]
        line = (f"Sent from Gmail {at}" if md.get("how") == "gmail" else f"Sent {at}").strip()
        meta = join([
            h('<p class="dim">To: {v}</p>', v=md["to"]) if md.get("to") else Html(""),
            h('<p class="dim">Cc: {v}</p>', v=md["cc"]) if md.get("cc") else Html(""),
            h('<p class="dim">Bcc: {v}</p>', v=md["bcc"]) if md.get("bcc") else Html(""),
            h('<p class="dim">Subject: {v}</p>', v=md["subject"]) if md.get("subject") else Html(""),
        ])
        body = h('<p class="question-edited">{text}</p>', text=md["text"]) if md.get("text") else Html("")
        return h('<div class="question-mail-settled"><p class="question-answer">{line}</p>{meta}{body}{atts}{other}</div>',
                 line=line, meta=meta, body=body, atts=_mail_attachments(md), other=other_html)
    labels = {
        "gone": "No longer in Gmail's Drafts.",
        "replaced": "Replaced by a newer draft.",
        "discarded": "Not sent: it is in Gmail's Drafts.",
    }
    if label := labels.get(state):
        url = md.get("url")
        gmail_link = (h(' <a href="{url}" target="_blank" rel="noopener">Open in Gmail</a>', url=url)
                      if state == "discarded" and isinstance(url, str) and url.startswith(("https://", "http://"))
                      else Html(""))
        return h('<p class="dim question-answer">{label}{link}</p>{atts}{other}',
                 label=label, link=gmail_link, atts=_mail_attachments(md), other=other_html)
    return h('<p class="dim question-answer">No longer waiting for an answer.</p>{atts}{other}',
             atts=_mail_attachments(md), other=other_html)


def _doc_diff(before: str, after: str) -> tuple[Html, Html]:
    import difflib

    old, new = ([esc(token) for token in re.findall(r"\w+|[^\w\s]|\s+", value)] for value in (before, after))
    ops = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    # A complete replacement is easier to read as two plain paragraphs.
    if not any(tag == "equal" and any(re.match(r"\w", word) for word in old[i:j]) for tag, i, j, _, _ in ops):
        return esc(before), esc(after)
    left, right = [], []

    def mark(text: Html) -> Html:       # a line break that comes or goes: alone, it would look like nothing changed
        return Html(text.replace("\n", "¶\n"))
    for tag, i, j, k, l in ops:
        if i < j:
            text = join(old[i:j])
            left.append(text if tag == "equal" else h('<del>{text}</del>', text=mark(text)))
        if k < l:
            text = join(new[k:l])
            right.append(text if tag == "equal" else h('<ins>{text}</ins>', text=mark(text)))
    return join(left), join(right)


def _doc_card(doc: dict) -> Html:
    url = doc["url"]
    title = (h('<a href="{url}" target="_blank" rel="noopener">{title}</a>', url=url, title=doc["title"])
             if re.fullmatch(r"https://docs\.google\.com/document/d/[A-Za-z0-9_-]+/edit", url) else esc(doc["title"]))
    changes = []
    for change in doc["changes"]:
        before, after = _doc_diff(change["before"], change["after"])
        changes.append(h('<div class="doc-edit-change">{tab}<div class="doc-edit-paragraphs">'
                         '<div><strong>Before</strong><p>{before}</p></div>'
                         '<div><strong>After</strong><p>{after}</p></div></div></div>',
                         tab=h('<p class="dim">{tab}</p>', tab=change["tab"]) if change.get("tab") else Html(""),
                         before=before, after=after))
    return h('<div class="question-doc"><p><strong>{title}</strong> <span class="dim">{account}</span></p>'
             '{note}{changes}{settled}</div>', title=title, account=doc["account"],
             note=h('<p>{note}</p>', note=doc["note"]) if doc["note"] else Html(""), changes=join(changes),
             settled=h('<p class="question-answer">{said}{applied}</p>', said=doc["said"],
                       applied=h(' Applied at {time}.', time=_turn_time(doc["applied"])) if doc["applied"] else Html(""))
             if doc["said"] else Html(""))


def _file_card(request: dict, it: dict) -> Html:
    if request["kind"] == "photo":
        return h('<div class="question-doc"><p><strong>{purpose}</strong></p>{note}'
                 '<p class="question-answer">{status}</p></div>',
                 purpose=request["purpose"], note=h('<p>{note}</p>', note=request["note"]) if request["note"] else Html(""),
                 status=request["said"] or ("Open it in the SHAFT app on iPhone or iPad to take the photo."
                                            if it.get("open") else "No longer waiting for an answer."))
    atts = it["attachments"]
    idx = request["url_index"]
    name = request["name"]
    link = h('<a href="{url}" download>{name}</a>', url=file_url(atts[idx]["path"]), name=name) \
        if idx < len(atts) else esc(name)
    return h('<div class="question-doc"><p><strong>{link}</strong></p><p>{ask}</p>{note}<p>Pages: {pages}</p>'
             '<p class="question-answer">{status}</p></div>',
             link=link, ask="Please sign it." if request["purpose"] == "signature" else "Please write your notes on it.",
             note=h('<p>{note}</p>', note=request["note"]) if request["note"] else Html(""),
             pages=", ".join(map(str, request["pages"])) or "Any page",
             status=request["said"] or ("Open it in the SHAFT app on iPhone or iPad to write on it."
                                        if it.get("open") else "No longer waiting for an answer."))


def _question_card(name: str, cid: str, it: dict) -> Html:
    choices = it.get("choices")
    doc = it.get("doc_edit")
    request = it.get("file_request")
    doc_card = _doc_card(doc) if doc else _file_card(request, it) if request else Html("")
    if not choices or doc and doc["state"] != "pending" or request and not it.get("open"):
        return doc_card
    mail_draft = it.get("mail_draft")
    if mail_draft and mail_draft.get("state") != "pending":
        return _mail_settled(mail_draft, (it.get("answer") or {}).get("other"))
    if (answer := it.get("answer")) is not None:
        labels = "; ".join(choices["options"][i]["label"] for i in answer["picked"])
        other = ("; " if labels else "") + f"Other: {answer['other']}" if answer.get("other") else ""
        edited = h('<p class="question-answer">You edited it before sending:</p>'
                   '<p class="question-edited">{text}</p>', text=answer["text"]) if "text" in answer else Html("")
        return doc_card + h('<p class="question-answer">You answered: {labels}{other}</p>{edited}',
                            labels=labels, other=other, edited=edited)
    if not it.get("open"):
        return doc_card + h('<p class="dim question-answer">No longer waiting for an answer.</p>')
    options = join(h('<label class="question-option"><input type="{type}" name="{field}" value="{i}">'
                     '<span class="receipt-text">{label}{detail}</span></label>',
                     type="checkbox" if choices["multiple"] else "radio",
                     field="picked[]" if choices["multiple"] else "picked", i=i, label=option["label"],
                     detail=h('<span class="dim question-detail">{t}</span>', t=option["detail"])
                     if option.get("detail") else Html(""))
                   for i, option in enumerate(choices["options"]) if not request or i == 1)
    editor = Html("")
    if mail_draft:
        editor = _mail_editor(name, it["file"], mail_draft)
    elif draft := it.get("draft"):
        signature = h('<div class="draft-signature">{text}</div>', text=draft["signature"] or "")
        editor = h('<div class="question-draft"><label for="draft-{file}">Message to send</label>{signature}'
                   '<textarea id="draft-{file}" name="text" maxlength="{max}" rows="5">{text}</textarea></div>',
                   file=it["file"], max=draft["max"], text=draft["text"], signature=signature)
    other_field = (Html("") if doc else
                   h('<div class="question-other"><label for="other-{file}">Other…</label>'
                     '<div class="dictation-field"><input id="other-{file}" type="text" name="other" maxlength="2000">'
                     '{mic}</div></div>', file=it["file"], mic=_DICTATE))
    return doc_card + h('<form class="question-card" method="post" action="/chat/{n}/answer" '
             'data-post="/chat/{n}/answer" data-answer="1">'
             '<input type="hidden" name="cid" value="{cid}"><input type="hidden" name="file" value="{file}">'
             # the page's JS gives it an id at the first Send and keeps it for a retry: no random value here, which
             # would change the feed's HTML at every poll
             '<input type="hidden" name="mid" value="">'
             '{editor}<fieldset><legend class="sr">Choose an answer</legend>{options}</fieldset>'
             '{other}<button type="submit">Send</button></form>',
             n=q(name), cid=cid, file=it["file"], options=options, other=other_field, editor=editor)


def _receipt_attrs(name: str, target: dict) -> Html:
    return h(' data-receipt-inst="{name}" data-receipt-target="{target}"', name=name, target=json.dumps(target))


def _receipt_button(it: dict) -> Html:
    if it.get("receipt"):
        return Html('<span class="dim small receipt-read">Read</span>')
    return Html('<button type="button" class="small" data-mark-read>Mark as read</button>')


def _message_item(name: str, it: dict, archived: bool, key: str | None = None, gid: str = "") -> Html:
    """A logged message in the chat (web_chat.message_item): one the instance sent you, or one you left for its next
    cycle."""
    from .web_actions import post_attrs
    if it["type"] == "later":                   # left for its next cycle (web_chat.sent_during)
        cancel = Html("") if archived or not it.get("cancellable") else h(
            '<form class="act" data-post="/chat/{n}/uncycle"{a}>'
            '<input type="hidden" name="file" value="{file}">'
            '<button type="submit" class="act small">Cancel</button></form>',
            n=q(name), file=it["file"], a=post_attrs("the note (has a cycle already read it?)"))
        if not archived and it.get("editable"):
            cancel = join([_edit_form(f"/chat/{q(name)}/recycle", f"edit-{it['key']}", it["text"],
                                      {"file": it["file"]}, post_attrs("the note (has a cycle already read it?)")),
                           cancel])
        return _later_item(it, cancel)
    # Files open in a sheet of their own: in an app, a link replaced its only view. A text file previews in the
    # documents panel (/fragment/docs/<name>?att=<file>/<j>); the link still downloads.
    atts = join(h('<a href="{u}" target="_blank"{preview}>{img}</a>', u=file_url(a["path"]),
                  preview=h(' data-open-att="{f}/{j}"', f=it["file"], j=j) if a["text"] else "",
                  img=h('<img class="thumb" src="{u}" alt="{n}" width="192" height="144" loading="lazy">',
                        u=file_url(a["path"]), n=a["name"])
                  if a["image"] else h("📎 {n}", n=a["name"]))
                for j, a in enumerate(it["attachments"]))
    asks = it["kind"] == "question"
    what = ("a question" if asks else "a message") + (" (answered)" if asks and it["read"] else "")
    # An answer from its cycle to what was left in this thread; in From, the ended thread it answers
    origin = (h(' <span class="laterchip" title="Written later, in its cycle, for what was left in this thread">'
                '⏾ from its cycle</span>') if it.get("from_cycle") else
              h(' <a class="laterchip reply-chip" href="/i/{n}/chat?id={c}" title="It answers this archived thread">re: «{t}»</a>',
                n=q(name), c=it["re"]["cid"], t=it["re"]["title"]) if it.get("re") else Html(""))
    doc = it.get("doc_edit")     # its card says it all: the text is the same change for clients that draw no card
    request = it.get("file_request")
    raw = ": ".join(filter(None, (doc["title"], doc["note"]))) if doc else it["text"]
    reply = (Html("") if request else h('<button type="button" class="reply small icon" data-reply-message="{identity}" '
                                        'title="Reply to the message" aria-label="Reply to the message">{icon}</button>',
                                        identity=it["file"], icon=ICONS["reply"]))
    decision = _decision_button(name, key or "", gid) if it["text"] and not (doc or request) and gid and key and key != "from" else Html("")
    return h('<div class="turn sent" data-k="{key}" data-raw="{raw}"{at}{receipt}><div class="who">{n} sent you '
             '{what}{origin} <span class="dim">{ts}</span></div><div class="receipt-text">{t}</div>{question}'
             '<div class="atts">{a}</div><div class="sentactions">{reply}{decision}{feedback}{read}</div></div>',
             key=it["key"], n=name, raw=raw, what=what,
             ts=_turn_time(it["ts"]), reply=reply, decision=decision,
             t=Html("") if doc or request else markdown(it["text"]), a=Html("") if request else atts,
             origin=origin, question=_question_card(name, key or "from", it), read=_receipt_button(it),
             receipt=_receipt_attrs(name, {"file": it["file"]}),
             feedback=_thumbs(name, {"kind": "message", "file": it["file"]}, it["rating"]),
             at=_seen_attrs(name, key, "sent-at", it["ts"]) if not archived else "")


def _mid_attr(mid: str | None) -> Html:
    return h(' data-mid="{m}"', m=mid) if mid else Html("")


def live_activity(chat: dict | None) -> Html:
    """What the reply running now has done so far (/fragment/chat/<name>/live, inside the feed's live turn: the model's
    `reply`, web_chat.reply_of). Once it ended, what the finished reply did, marked data-ended: the page asks the feed
    for the answer at once, and the activity does not blank meanwhile (it did, for up to 1.5 s: Grok review of 8735c62)."""
    from . import web_chat
    if not chat:
        return Html("")
    reply = web_chat.reply_of(chat)
    if reply is not None:
        # The answer as it streams in (the server saves it as it comes: web_chat._run). It showed only at the end, behind
        # "the answer appears when it is ready" (reviews C11, I9). Not a live region: VoiceOver would read the whole
        # reply again at every refresh; the finished turn is announced once (web.js morph).
        # Waiting for the instance, held by another thread's reply: said on its own line (web_chat: reply.waiting,
        # None once it started), not again as the activity's step
        waiting = (chat.get("reply") or {}).get("waiting")
        steps = _activity([x for x in reply["activity"] if not waiting or x.strip() != waiting], "live", item="act",
                          now=True)
        if waiting:
            steps = join([h('<p class="waitline" data-k="waiting" role="status">{w}</p>', w=waiting), steps])
        # Its working lines (api.INTERIM_NOTE: what it is about to check or do), in its own words above the steps;
        # gone with the reply, whose steps keep them
        if reply.get("said"):
            steps = join([join(h('<p class="said" data-k="said{i}">{x}</p>', i=i, x=x)
                               for i, x in enumerate(reply["said"])), steps])
        if not reply["answer"].strip():
            return join([steps, Html('<p class="typing" data-k="wait" aria-label="working"><span></span><span></span>'
                                     '<span></span></p>')])
        return join([steps, h('<div class="streaming" data-k="ans">{a}</div>', a=markdown(reply["answer"]))])   # its .md
    last = next((t for t in reversed(chat.get("turns") or []) if t["role"] == "assistant"), None)
    if not last:
        return Html("")
    return _activity(last.get("activity") or [], "live", open_=True, item="act", ended=True) \
        or Html('<span data-k="end" data-ended hidden></span>')


def chat_feed(name: str, chat: dict | None, sent: list[dict], archived: bool = False, whole: bool = False) -> Html:
    """The conversation as it stands (web_chat.build): each turn, the files it sent you meanwhile, and the reply running
    now. A long one shows its last CHAT_WINDOW turns unless `whole` (?all=1): every poll rendered, sent and morphed the
    whole history, and a phone opened a long chat slowly (review C13/M21). Turns keep their own index (data-k), so
    nothing shifts."""
    from . import web_chat
    return feed_html(web_chat.build(name, chat, sent, archived, whole))


def _card_action_button(name: str, cid: str, card_id: str, op: str, label: str) -> Html:
    return h('<button type="button" data-card-op="{op}" data-card-url="/chat/{n}/card" '
             'data-cid="{cid}" data-id="{id}" data-focus="{op}-card-{id}" aria-label="{label}">{text}</button>',
             op=op, n=q(name), cid=cid, id=card_id, label=label, text="×" if op == "close" else label)


def _card_panel(model: dict, *, from_feed: bool) -> Html:
    from . import artifacts, docs
    from .web_md import render
    cards = [card for card in model["cards"] if card["state"] == "active"]
    if not cards:
        return Html("")
    name, cid = model["instance"], model["chat"]["id"]
    chips, panels = [], []
    thread = h('&amp;id={cid}', cid=q(cid)) if not from_feed else Html("")
    for card in cards:
        card_id, title, rev = card["id"], card["title"], card["rev"]
        key = f"pinned-{cid}-{card_id}"
        chips.append(h('<button type="button" data-card-chip="{id}" data-card-rev="{rev}" '
                       'data-focus="{key}" aria-controls="{key}" aria-expanded="false">'
                       '{pin} {title}'
                       '<span class="card-dot" role="img" aria-label="New or updated" hidden>●</span></button>',
                       id=card_id, rev=rev, key=key, title=title, pin=icon("pin", 14)))
        path = card["open"]
        target = Html("")
        if path.startswith(artifacts.DIR + "/"):
            slug = path.removeprefix(artifacts.DIR + "/")
            target = h('<a class="button" href="?art={u}{thread}" data-open-artifact="{slug}" '
                       'data-focus="open-{key}">Open</a>', u=q(slug), thread=thread, slug=slug, key=key)
        elif path.startswith(docs.DIR + "/"):
            doc = path.removeprefix(docs.DIR + "/")
            target = h('<a class="button" href="?doc={u}{thread}" data-open-doc="{doc}" '
                       'data-focus="open-{key}">Open</a>', u=q(doc), thread=thread, doc=doc, key=key)
        reply, close, artifact = Html(""), Html(""), Html("")
        if not model["archived"] and model["chat"]["state"] != "ended":
            reply = h('<button type="button" data-card-reply data-focus="reply-{key}">Reply</button>', key=key)
            close = _card_action_button(name, cid, card_id, "close", f"Close {title}")
            if not path:
                artifact = _card_action_button(name, cid, card_id, "artifact", "Make artifact")
        panels.append(h('<article class="pinned-card" id="{key}" data-k="{key}" data-card-id="{id}" '
                        'data-card-title="{title}" data-card-rev="{rev}" data-raw="{raw}" hidden>'
                        '<header><div class="pinned-card-title"><strong>{title}</strong> {when}</div>'
                        '<div class="pinned-card-actions">{reply}'
                        '<button type="button" data-copy data-card-copy data-focus="copy-{key}">Copy</button>'
                        '{artifact}{target}{close}</div></header>'
                        '<div class="pinned-card-body" data-scroll-key="card-body" data-card-scroll '
                        'data-focus="body-{key}" tabindex="0" role="region" aria-label="{title}">{body}</div></article>',
                        key=key, id=card_id, title=title, rev=rev, raw=card["body"], when=_turn_time(card["updated"]),
                        reply=reply, artifact=artifact, target=target, close=close, body=render(card["body"])))
    return h('<div class="pinned-card-chips" data-k="pinned-chips-{cid}" data-card-chat="{cid}" '
             'role="group" aria-label="Pinned cards">{chips}</div>{panels}', cid=cid, chips=join(chips), panels=join(panels))


def chat_fragment(model: dict, *, from_feed: bool = False) -> Html:
    cards = _card_panel(model, from_feed=from_feed)
    return join([h('<div data-card-slot>{cards}</div>', cards=cards) if cards else Html(""),
                 feed_html(model, from_feed=from_feed)])


def _chat_panel(model: dict, url: str, *, from_feed: bool = False) -> Html:
    cards = _card_panel(model, from_feed=from_feed)
    feed = feed_html(model, from_feed=from_feed)
    fragment = join([h('<div data-card-slot>{cards}</div>', cards=cards) if cards else Html(""), feed])
    return h('<section class="panel chat"><div data-card-slot>{cards}</div>'
             '<div class="chat-scroll" data-scroll><div class="feed" data-poll="{u}" data-every="1500" data-keyed="1" '
             'data-follow="1" data-etag="{t}" data-etag-url="{u}">{f}</div></div></section>'
             '<button type="button" class="newbelow" data-newbelow hidden>↓ New below</button>',
             cards=cards, u=url, t=etag(str(fragment).encode()), f=feed)


def _looking_chips(name: str, looking) -> Html:
    chips = []
    for context in looking if isinstance(looking, list) else [looking]:
        if not isinstance(context, dict) or not context.get("slug") or not context.get("slide"):
            continue
        slug, slide = context["slug"], context["slide"]
        chips.append(h(' <a class="editchip" href="/i/{n}/artifacts?a={a}&amp;slide={s}" '
                       'data-open-artifact="{slug}" data-open-slide="{slide}" title="{slug} · {slide}">'
                       'Looking at {label}</a>', n=q(name), a=q(slug), s=q(slide),
                       slug=slug, slide=slide, label=context.get("title") or slide.replace("-", " ").replace("_", " ")))
    return join(chips)


def _page_line(page: dict) -> Html:
    """A message a page proposed and the operator sent (page_message.py): never shown as typed by him."""
    return h(' <span class="dim">· written by the page “{t}”</span>', t=page["title"])


def _user_item(name: str, it: dict, archived: bool = False, cid: str = "", gid: str = "") -> Html:
    tag = h(' <span class="dim">· during its reply</span>') if it["interjected"] else Html("")
    if it.get("page"):
        tag = join([tag, _page_line(it["page"])])
    if it.get("via") == "voice":                 # transcribed speech: it may hold recognition errors
        tag = join([tag, h(' <span class="dim" title="spoken, transcribed on the device">· spoken</span>')])
    if it["edits"]:
        tag = join([tag, join(h(' <a class="editchip" href="?doc={u}" data-open-doc="{p}">✎ edited {p}</a>',
                                u=q(p), p=p) for p in it["edits"])])
    if it["deleted"]:                            # nothing to open: it is gone
        tag = join([tag, join(h(' <span class="editchip">🗑 deleted {p}</span>', p=p) for p in it["deleted"])])
    if it["comments"]:
        tag = join([tag, _comment_chips(it["comments"], current_chat=name if archived else "")])
    if it["feedback"]:
        tag = join([tag, h(' <span class="editchip">👎 feedback</span>')])
    if it.get("looking"):
        tag = join([tag, _looking_chips(name, it["looking"])])
    # A message's actions sit under it, out of sight until wanted: hover or keyboard focus on a computer, long-press
    # or right-click opens them as a menu (web.js msgMenu). Two bordered boxes on every message were bigger than a
    # short one (iPhone review I12). Copy and Reply need text: a comment-only turn's text is empty, the chips are the
    # turn, not an empty bubble.
    shown = it["text"]
    controls = h('<div class="msgactions">{own}{feedback}</div>', own=_own_buttons(name, cid, gid), feedback=Html("")) \
        if shown else Html("")
    # data-mid: the page's id for the message, so the "sending" copy it shows goes once this one is here (W7)
    return h('<div class="turn me" data-k="{key}" data-raw="{raw}"{mid}><div class="who">you '
             '<span class="dim">{ts}</span>{tag}</div>'
             '{text}{atts}{controls}</div>', key=it["key"], ts=_turn_time(it["ts"]), tag=tag, raw=shown,
             controls=controls, mid=_mid_attr(it["mid"]), text=_my_text(shown) if shown else Html(""),
             atts=_chat_attachments(it["attachments"]))


def _decision_button(name: str, cid: str, gid: str) -> Html:
    if not (name and cid and gid):
        return Html("")
    return h('<button type="button" class="decision small icon" data-confirm-decision '
             'data-name="{n}" data-cid="{cid}" data-group-id="{gid}" '
             'title="Confirm as decision…" aria-label="Confirm as decision">{check}</button>',
             n=name, cid=cid, gid=gid, check=ICONS["check"])


def _own_buttons(name: str = "", cid: str = "", gid: str = "") -> Html:
    return h('<button type="button" class="copy small icon" data-copy '
             'title="Copy the message as Markdown" aria-label="Copy the message">{copy}</button>'
             '<button type="button" class="reply small icon" data-reply-message title="Reply to the message" '
             'aria-label="Reply to the message">{reply}</button>{decision}',
             copy=ICONS["copy"], reply=ICONS["reply"], decision=_decision_button(name, cid, gid))


def _answer_model(model: dict | None) -> Html:
    """Quiet model line under an assistant answer that ran on a picked model."""
    if not isinstance(model, dict) or not model.get("name"):
        return Html("")
    if model.get("fallback"):
        text = f"{model['name']} was not available: answered by {model['fallback']}"
    else:
        text = f"Answered by {model['name']}" + (f" · {model['effort']}" if model.get("effort") else "")
    return h('<p class="dim answer-model">{t}</p>', t=text)


def _map_cards(rows):
    from . import maps
    return join(h('<div class="card"><strong>{title}</strong>{stops}<p><a href="{url}">Open in Apple Maps</a></p></div>',
                  title=m["title"], url=maps.apple_link(m),
                  stops=join(h("<p>{name} {hours} {note}</p>", name=s["place"]["name"],
                               hours=s["hours"] or "", note=s["note"] or "") for s in m["stops"]))
                for m in rows)


def _answer_item(name: str, cid: str, it: dict, archived: bool, seen: str | None = None, gid: str = "") -> Html:
    """`seen`: the feed it is marked seen under, when not its chat's id ("from": the From conversation)."""
    from . import web_chat

    k = it["k"]
    # The last answer keeps Copy in view. Failed replies keep recovery actions without rating controls.
    written = any(it.get(key) for key in ("content", "maps", "docs", "artifacts", "attachments"))
    feedback = Html("") if it["failure"] else _thumbs(name, {"kind": "chat", "chat": cid, "k": k}, it["rating"])
    # Mark as read is one of the actions (web.js msgMenu on touch); once done, "Read" stays in view beside them.
    mark_read, done = (Html(""), _receipt_button(it)) if it.get("receipt") else (_receipt_button(it), Html(""))
    controls = h('<div class="receipt-actions"><div class="msgactions">{own}{feedback}{mark}</div>{done}</div>',
                 own=_own_buttons(name, cid, gid) if it["content"] else Html(""), feedback=feedback,
                 mark=mark_read if written else Html(""), done=done)
    # Keep partial answers readable; put the failure and recovery below them.
    mark = h(' <span class="warn incomplete">incomplete</span>') if it["incomplete"] else Html("")
    body = h('<div class="receipt-text">{text}</div>', text=markdown(it["content"])) if it["content"] else Html("")
    if not it["content"] and not it["failure"] and not it.get("maps"):
        body = Html('<p class="dim">(no answer)</p>')
    if it.get("spoken"):
        body = join([body, h('<p class="dim small">{line}</p>', line=it["spoken"]["line"])])
    current = name if archived else ""
    cards = join([doc_cards(it["docs"], current), artifact_cards(it.get("artifacts"), current),
                  _map_cards(it.get("maps") or []),
                  _chat_attachments(it.get("attachments") or []),   # what it looked at on his screen
                  _comment_chips(it["answered"], "answered", current),
                  _comment_chips(it["opened"], "opened", current)])
    seen = Html("") if archived or web_chat.empty_stopped_reply(it) else _seen_attrs(name, seen or cid, "seen-reply", it["ts"])
    return h('<div class="turn it" data-k="{key}" data-raw="{raw}"{seen}{last}{receipt}><div class="who">{n} '
             '<span class="dim">{ts}</span>{mark}</div>{act}{spent}{body}{cards}{recovery}{model}{copy}</div>',
             key=it["key"], raw=it["content"], n=name, ts=_turn_time(it["ts"]), seen=seen,
             last=Html(" data-last") if it["last"] else "",
             receipt=_receipt_attrs(name, {"cid": cid, "k": k}) if written else Html(""),
             mark=mark, copy=controls, act=_activity(it["activity"], f"t{k}"), spent=_timing(it.get("timing"), f"w{k}"),
             body=body, cards=cards, recovery=_reply_failure(it["failure"]), model=_answer_model(it.get("model")))


def _timing(t: dict | None, key: str) -> Html:
    """Where a reply's time went, collapsed under one line: its whole time."""
    if not isinstance(t, dict) or not t.get("lines"):
        return Html("")
    return h('<details class="activity timing" data-key="{k}"><summary>⏱ {w}</summary><div>{l}</div></details>',
             k=key, w=t.get("whole", ""), l=join(h("<p>{x}</p>", x=x) for x in t["lines"]))


def feed_html(model: dict, from_feed: bool = False) -> Html:
    """The HTML of a chat's model (web_chat.build): every data-k is an item's key, so the page and the apps show the
    same items (docs/app-api.md §14). `from_feed`: the From <instance> feed (web_chat.from_feed), its items marked
    seen under "from"."""
    from .web_actions import button, post_attrs
    name, chat, archived = model["instance"], model["chat"], model["archived"]
    if from_feed and not chat:                  # no From conversation yet: From's messages alone
        return _from_html(model)
    seen = "from" if from_feed else (chat or {}).get("id")      # the feed its items are marked seen under
    if not chat:
        return join([*(_message_item(name, it, archived) for it in model["items"]),
                     h('<div class="emptychat" data-k="empty"><p class="big">Chat with {n}</p><p class="dim">No chat open '
                       'with {n}. Write below to start one; archived threads are in ⋯.</p></div>', n=name)])
    feed = ([_from_html(model)] if from_feed and not model["items"] and not model["reply"] else [])
    if model["earlier"] and from_feed:
        feed.append(h('<p class="earliermsgs" data-k="more"><a class="button" href="?all=1">Show the {n} earlier '
                      'messages</a></p>', n=model["earlier"]))
    elif model["earlier"]:
        more = f"?id={q(chat['id'])}&all=1"         # a thread's page: "?all=1" alone opened Main
        feed.append(h('<p class="earliermsgs" data-k="more"><a class="button" href="{u}">Show the {n} earlier '
                      'messages</a></p>', u=more, n=model["earlier"]))
    gid = ""
    if chat and not from_feed:
        from . import thread_groups
        gid = thread_groups.of(name).get(chat["id"], "")
    day_separator = _day_separators(feed)
    for it in model["items"]:
        day_separator(it["ts"])
        kind = it["type"]
        if kind == "user":
            feed.append(_user_item(name, it, archived, cid=chat["id"], gid=gid))
        elif kind == "assistant":
            feed.append(_answer_item(name, chat["id"], it, archived, seen, gid=gid))
        elif kind == "retried":
            feed.append(h('<p class="dim retried" data-k="{key}">The first try failed and was sent again '
                          '<span class="dim">({ts})</span>.</p>', key=it["key"], ts=_turn_time(it["ts"])))
        elif kind == "cleared":                  # the conversation started fresh here (web_chat.clear)
            feed.append(h('<p class="dim ended cleared" data-k="{key}">Cleared {e}: {n} starts fresh from here.</p>',
                          key=it["key"], e=it["ts"][:16].replace("T", " "), n=name))
        elif kind == "ended":                    # an archived thread: when it was archived
            when = it["ts"][:16].replace("T", " ")
            feed.append(h('<p class="dim ended" data-k="ended">Archived {e}. Reopen it to go on here.</p>', e=when))
        else:
            feed.append(_message_item(name, it, archived, seen, gid=gid))
    if (r := model["reply"]) is not None:
        day_separator(r["started"])
        # Its activity is polled on its own (/fragment/chat/<name>/live, live_activity): this shell stays the same
        # for the whole reply, so the feed's refresh is a 304 while it runs (W12, review 2026-10-24).
        live = (h('<div class="liveact" data-poll="/fragment/chat/{n}/live?id={cid}" data-every="1500" data-keyed="1" '
                  'data-now="1"></div>', n=q(name), cid=chat["id"])
                if not archived else _activity(r["activity"], "live", open_=True))
        feed.append(h('<div class="turn it live" data-k="live"><div class="who">{n} <span class="dim">replying since {s}'
                      '<span class="elapsed" data-since="{iso}"></span></span></div>'
                      '{act}<div class="actions">{stop}</div></div>', n=name, s=_turn_time(r["started"]),
                      iso=r["started"], act=live,
                      stop=button("chat-stop", "Stop the reply",
                                  "stop this reply? Only the reply stops. The conversation stays open.",
                                  {"cid": chat["id"]}, cls="small")))
    for t in model["queued"]:
        cancel = Html("") if archived else join([
            Html("") if t.get("page") else
            _edit_form(f"/chat/{q(name)}/requeue", f"edit-{t['key']}", t["text"], {"mid": t["mid"], "cid": chat["id"]},
                       post_attrs("the chat (is it still queued?)")),
            h('<form class="act" data-post="/chat/{n}/unqueue"{a}><input type="hidden" name="mid" value="{mid}">'
              '<input type="hidden" name="cid" value="{cid}">'
              '<button type="submit" class="act small">Cancel</button></form>', n=q(name), mid=t["mid"], cid=chat["id"],
              a=post_attrs("the chat (is it still queued?)"))])
        feed.append(h('<div class="turn me" data-k="{key}"{dm}><div class="who">you '
                      '<span class="dim">queued — sent when this reply ends{edited}</span>{page}{looking}</div>{text}{atts}'
                      '{cancel}</div>', edited=" · edited" if t.get("edited") else "",
                      key=t["key"], dm=_mid_attr(t["mid"]), text=_my_text(t["text"]), cancel=cancel,
                      looking=_looking_chips(name, t.get("looking")),
                      page=_page_line(t["page"]) if t.get("page") else Html(""),
                      atts=join(h('<p class="dim">📎 {n}</p>', n=a["name"]) for a in t["attachments"])))
    for p in model["pending_feedback"]:
        feed.append(h('<div class="turn me" data-k="{key}">'
                      '<span class="dim">👎 on its reply of {k} goes with your next message</span>'
                      '<form class="act" data-post="/feedback/{n}"{a}>'
                      '<input type="hidden" name="op" value="unpend">'
                      '<input type="hidden" name="id" value="{id}">'
                      '<button type="submit" class="small" aria-label="Keep feedback without sending">×</button>'
                      '</form></div>', key=p["key"], id=p["id"], k=_turn_time(p["reply_ts"]), n=q(name),
                      a=post_attrs("the feedback (is it still pending?)")))
    if model["pending_edits"]:
        feed.append(h('<p class="pending-edits" data-k="pend">✎ Your changes to {p} go to {n} with your next message.</p>',
                      p=", ".join(model["pending_edits"]), n=name))
    return join(feed)


def _day_separators(feed: list):
    """A function that adds a day's line to `feed` before the first item of each day (none before today's first, when
    the feed starts today)."""
    today, previous = time.strftime("%Y-%m-%d"), [""]

    def day_separator(ts: str) -> None:
        day = ts[:10]
        if day and day != previous[0]:
            if previous[0] or day != today:
                feed.append(h('<p class="dim chat-day" data-k="day-{day}">{label}</p>',
                              day=day, label="Today" if day == today else day))
            previous[0] = day
    return day_separator


def _from_html(model: dict) -> Html:
    """The From <instance> feed: what it sent you outside any thread (a cycle, a terminal or Telegram talk) and what
    you left for its next cycle, in time order, each marked seen under "from"."""
    name, feed = model["instance"], []
    if model["earlier"]:
        feed.append(h('<p class="earliermsgs" data-k="more"><a class="button" href="/messages">The {n} earlier ones are '
                      'in Messages</a></p>', n=model["earlier"]))
    day_separator = _day_separators(feed)
    for it in model["items"]:
        day_separator(it["ts"])
        feed.append(_message_item(name, it, False, "from"))
    if not model["items"]:
        feed.append(h('<div class="emptychat" data-k="empty"><p class="big">Your conversation with {n}.</p><div class="dim">What it sends '
                      'from its cycles lands here too. For a separate topic, start a thread {new}.</div></div>', n=name, new=new_thread_form(name)))
    return join(feed)


def from_page(name: str, model: dict, past: list[dict], live: dict, names: list[str], csrf: str,
              later: str = "", whole: bool = False, panel: Html = Html(""), doc: str = "", att: str = "",
              folder: str = "", sort: str = "", listing_only: bool = False,
              art: str | None = None, thread: str = "", *, history: str = "", favorites_only: bool = False) -> Html:
    """/i/<n>/chat: Main, the instance's own conversation (web_chat.from_chat) — its turns and what the instance sent
    outside any thread, refreshed like a thread's — with a thread's composer and the documents panel beside it.
    Clicking the instance opens it (2026-11-11: it was "From <instance>", a row of its own)."""
    from . import messages
    # The instance's own page: its fragments name no conversation (no id: Main), as a thread's name its id
    feed_url = f"/fragment/chat/{q(name)}" + ("?all=1" if whole else "")    # all of it asked for: its refreshes too
    composer = _composer(name, cid="from", draft=f"{name}/from", replying=model.get("reply") is not None,
                         mids=model["mids"], later=later)
    body = join([_chat_panel(model, feed_url, from_feed=True), composer,
                 Html('<div class="dropzone" data-dropzone hidden>Drop to attach</div>')])
    aside = _docs_aside(name, panel, doc=doc, att=att, folder=folder, listing_only=listing_only, sort=sort,
                        art=art, thread=thread, history=history, favorites_only=favorites_only)
    return chat_frame(name, chat_header(name, live, None, past, from_feed=True),
                      h('<div class="chatgrid" data-conversation-docs="{touched}"><div class="chatpage">{b}</div>{a}</div>',
                        touched=int(any(it.get("docs") for it in model["items"])), b=body, a=aside),
                      names, csrf, f"/fragment/chat/{q(name)}/header", thread="from")


def _composer(name: str, *, cid: str, draft: str, replying: bool, mids: list[str], later: str) -> Html:
    """A conversation's composer: Send now, and behind the arrow Queue after reply and Next cycle. `cid`: the
    conversation it writes to — a thread's id on a page opened on that thread (after End its plain page's next message
    starts a new one, as before threads), "from" in From; none on the plain chat page, which follows the current
    thread (its first message may open it after this page was drawn), as does a note for its next cycle written there
    (thread=current), so the cycle answers in that thread. `draft`: its own draft's key — written in one thread, it is
    not waiting in the composer of another."""
    from . import messages
    return h(
        '<form class="composer" title="Enter sends · Shift-Enter new line · ⌘-Enter queues · / to write · Alt-↑↓ another chat" data-post="/chat/{n}/send" data-multipart="1" data-reset="1" data-files data-draft="{draft}" data-sent-mids="{mids}" '
        'data-max-file="{mf}" data-max-total="{mt}" data-max-files="{mn}"><input type="hidden" name="mid" value="">'
        '<input type="hidden" name="queue" value=""><input type="hidden" name="background" value="">'
        '<input type="hidden" name="retry_of" value="">{cid}{thread}'
        '<div class="deck-looking" data-looking hidden><span data-looking-label></span> '
        '<button type="button" class="small" data-remove-looking aria-label="Remove slide context">×</button></div>'
        '<div class="chips" data-picked></div><div class="cbox">'
        '<label class="pick iconbtn" title="Attach files">{attach}<span class="sr">Attach files</span>'
        '<input type="file" name="files" multiple class="sr-file"></label>'
        # prose: the keyboard capitalises and corrects it (review C15)
        '<textarea name="text" rows="1" maxlength="20000" placeholder="Message {n}" aria-label="Message {n}" '
        'autocapitalize="sentences" autocorrect="on" spellcheck="true"></textarea>'
        '{mic}'
        # One send arrow; the other two ways to send behind it (the operator's call, 2026-10-27: "One arrow + menu").
        '<div class="sendgroup">'
        '<details class="menu sendmenu" data-key="send-menu"><summary class="iconbtn" title="More ways to send" '
        'aria-label="More ways to send">{more}</summary><div class="menubody">'
        # Queue after reply only while a reply runs (web.js syncQueue keeps it in step with the feed's live turn).
        '<button type="submit" data-queue="1" title="Wait for the current reply to finish; sends now if idle"{qh}>'
        'Queue after reply<span class="dim">sent when the current reply ends</span></button>'
        # Next cycle: not answered now — to its inbox, read in its next cycle
        '<button type="submit" data-background="1" title="Not answered now: to {n}&#x27;s inbox, {later}">'
        'Next cycle<span class="dim">not answered now — {later}</span></button></div></details>'
        '<button type="submit" class="send iconbtn" data-queue="" title="Send now" '
        'aria-label="Send now">{send}</button></div></div></form>',
        cid=h('<input type="hidden" name="cid" value="{c}">', c=cid) if cid else Html(""),
        thread=Html('<input type="hidden" name="thread" value="current">') if not cid else Html(""),
        draft=draft,
        attach=icon("attach"), mic=_DICTATE, send=icon("send"), more=icon("more"),
        qh="" if replying else Html(" hidden"), later=later or "for its next cycle",
        n=name, mf=messages.ATTACH_MAX_BYTES, mt=messages.ATTACH_MAX_TOTAL, mn=messages.ATTACH_MAX_FILES,
        mids=json.dumps(mids))


def chat_page(name: str, chat: dict | None, sent: list[dict], past: list[dict], live: dict, names: list[str],
              csrf: str, read_only: bool = False, panel: Html = Html(""), doc: str = "", att: str = "",
              later: str = "", folder: str = "", sort: str = "", listing_only: bool = False, whole: bool = False,
              selected: bool = False, art: str | None = None, thread: str = "", *, history: str = "",
              favorites_only: bool = False) -> Html:
    """`att` (<message file>/<index>): the panel shows that text attachment, not a document (attachment_panel).
    `folder` (?dir=): with no document open, the panel lists that folder of notes/docs/.
    `later`: when its next cycle is (autonomy.next_cycle), the Next cycle button's title."""
    from . import messages, web_chat
    from .web_actions import post_attrs
    # An explicitly selected thread stays selected when another thread becomes current.
    thread_query = f"?id={q(chat['id'])}" if (selected or read_only) and chat else ""
    pinned = bool(selected and chat and chat.get("state") != "ended")
    feed_url = f"/fragment/chat/{q(name)}" + thread_query
    if whole:                                          # all of it asked for: its refreshes too
        feed_url += ("&" if "?" in feed_url else "?") + "all=1"
    composer = Html("") if read_only else _composer(
        name, cid=chat["id"] if pinned else "", draft=f"{name}/{chat['id']}" if pinned else name,
        replying=(chat or {}).get("state") == "replying", mids=web_chat.sent_mids(chat, sent), later=later)
    model = web_chat.build(name, chat, sent, archived=read_only, whole=whole)
    if read_only and chat:
        archived_at = (chat.get("ended") or chat.get("created", ""))[:16].replace("T", " ")
        why = (f" on its own, after its {chat['ended_why']}"
               if chat.get("ended_why") in ("meeting", "reminder") else "")
        reopen = (h('<form class="act" data-post="/chat/{n}/reopen" data-after="open-thread"{a}>'
                    '<input type="hidden" name="cid" value="{cid}">'
                    '<button type="submit" class="act">Reopen</button></form> ',
                    n=q(name), cid=chat["id"], a=post_attrs("this chat"))
                  if model["can_reopen"] else Html(""))
        banner = h('<div class="panel">Archived {date}{why}. {reopen}'
                   '<a href="/i/{n}/chat">Back to the current chat</a></div>',
                   date=archived_at, why=why, reopen=reopen, n=q(name))
    else:
        banner = Html("")
    body = join([banner, _chat_panel(model, feed_url), composer,
                 Html('<div class="dropzone" data-dropzone hidden>Drop to attach</div>') if not read_only else Html("")])
    aside = _docs_aside(name, panel, doc=doc, att=att, folder=folder, listing_only=listing_only, sort=sort,
                        archived_id=chat["id"] if (selected or read_only) and chat else "", art=art, thread=thread,
                        history=history, favorites_only=favorites_only)
    return chat_frame(name, chat_header(name, live, chat, past, read_only),
                      h('<div class="chatgrid" data-conversation-docs="{touched}"{archived}><div class="chatpage">{b}</div>{a}</div>',
                        touched=int(bool(in_chat(chat))), archived=Html(" data-chat-archived") if read_only else "",
                        b=body, a=aside),
                      names, csrf, f"/fragment/chat/{q(name)}/header"
                      + thread_query, thread=chat["id"] if selected and chat else "current")


def _docs_aside(name: str, panel: Html, *, doc: str = "", att: str = "", folder: str = "", listing_only: bool = False,
                sort: str = "", archived_id: str = "", art: str | None = None, thread: str = "", history: str = "",
                favorites_only: bool = False) -> Html:
    """The documents panel beside a conversation, refreshed on its own.

    `archived_id` retains the selected conversation's id.
    """
    docs_url = (f"/fragment/docs/{q(name)}?" + (f"art={q(art)}" if art is not None else f"att={q(att)}" if att else f"list=1&dir={q(folder)}"
                                                if (folder or listing_only or favorites_only) and not doc else f"doc={q(doc)}")
                + (f"&thread={q(thread)}" if thread else "") + (f"&id={q(archived_id)}" if archived_id else "") + (f"&sort={sort}" if sort else ""))
    if doc and history:
        docs_url += f"&history={q(history)}"
    if favorites_only:
        docs_url += "&fav=1"
    return h('<aside class="docs" id="docs" data-poll="{u}" data-every="1500" data-lazy="1" data-etag="{t}" '
             'data-etag-url="{u}">{p}</aside>', u=docs_url, t=etag(str(panel).encode()), p=panel)


def calendar_proposals_body(rows: list[dict], selected: str = "") -> Html:
    from . import calendar_proposals
    from .web_actions import button

    def render(row):
        approval = calendar_proposals.view(row)
        pid = approval["id"]
        if approval["state"] == "pending":
            fields = {"id": pid}
            actions = [button("calendar-approve", "Approve", fields=fields, cls="primary"),
                       button("calendar-decline", "Decline", fields=fields)]
            if approval["can_overreach"]:
                actions.append(button("calendar-overreach", "Reject as over-reach", fields=fields))
            decision = h('<div class="actions">{buttons}</div>', buttons=join(actions))
        else:
            result = approval["result"] or approval["state"].capitalize()
            decision = h('<p>{result}</p>', result=f"Failed: {result}" if approval["state"] == "failed" else result)
        when = h('<p>{when}{was}</p>', when=approval["when"],
                 was=h(' (was {old})', old=approval["was_when"]) if approval["was_when"] else "") if approval["when"] else ""
        details = join(h('<p class="wrap">{line}</p>', line=line)
                       for line in approval["changes"] + approval["warnings"])
        people = calendar_proposals.told(approval)
        told = expiry = Html("")                   # a decided card says who was told, and no longer when it expires
        if approval["state"] == "pending":
            told = h('<p>Who would be told: {people}</p>', people=people)
            expiry = h('<p>Expires: <time datetime="{at}">{local}</time></p>', at=approval["expires_at"],
                       local=datetime.fromisoformat(approval["expires_at"]).astimezone().strftime("%Y-%m-%d %H:%M %Z"))
        elif approval["state"] == "approved":
            told = h('<p>Google notified {people}</p>', people=people)
        return h('<article class="panel approval" id="{pid}"{target}><h3 class="wrap">{headline}</h3>'
                 '<p class="wrap">{title}</p>{when}{details}<p>{instance} · {calendar}</p>'
                 '{told}{expiry}{decision}</article>',
                 pid=pid, target=Html(" data-approval-target") if pid == selected else "",
                 headline=approval["headline"], title=approval["title"], when=when, details=details,
                 instance=approval["instance"], calendar=approval["calendar"],
                 told=told, expiry=expiry, decision=decision)

    pending, recent = calendar_proposals.review_rows(rows)
    if selected and all(row["id"] != selected for row in recent + pending):
        recent.extend(row for row in rows if row["id"] == selected)
    return h('<h2>Pending approvals</h2>{pending}<h2>Recent decisions</h2>{recent}',
             pending=join(map(render, pending)) or Html('<p>No pending approvals.</p>'),
             recent=join(map(render, recent)))


def calendar_proposals_page(rows: list[dict], names: list[str], csrf: str, selected: str = "") -> Html:
    body = h('<h1>Approvals</h1><section data-poll="/fragment/calendar-proposals{query}">{body}</section>',
             query=f"?proposal={q(selected)}" if selected else "", body=calendar_proposals_body(rows, selected))
    return frame('Approvals', body, names, csrf, current='/calendar/proposals')


def reminders_body(rows: list[dict], selected: str) -> Html:
    from . import reminders, work_groups
    from .web_actions import CHECK, button, post_attrs
    from .web_md import linkify

    rows = work_groups.reminder_fields(rows)
    evening = "This evening" if reminders._now().hour < reminders.EVENING_HOUR else "Tomorrow evening"
    presets = (("3d", "3 days"), ("tomorrow", "Tomorrow 9:00"), ("evening", f"{evening} 19:00"),
               ("1h", "1 hour"), ("3h", "3 hours"), ("15m", "15 minutes"), ("saturday", "Saturday 9:00"),
               ("monday", "Monday 9:00"), ("1w", "1 week"))

    def render(row: dict) -> Html:
        fields = {"id": row["id"], "expect_rev": row["rev"]}
        active = row["status"] in reminders.ACTIVE
        if active:
            acts = [button("reminder-complete", "Done", fields=fields, focus=f"{row['id']}-complete")]
            acts.append(Html("<span>Snooze:</span>"))
            acts.extend(button("reminder-snooze", label, fields={**fields, "preset": preset},
                               focus=f"{row['id']}-{preset}")
                        for preset, label in presets)
            acts.append(h('<form class="act" data-post="/action/reminder-snooze"{attrs}>'
                          '<input type="hidden" name="id" value="{id}">'
                          '<input type="hidden" name="expect_rev" value="{expect_rev}">'
                          '<label>Choose date and time… <input type="datetime-local" name="until"></label>'
                          '<button type="submit" class="act" data-focus="{id}-until">Snooze</button><div data-refusal></div></form>',
                          attrs=post_attrs(CHECK["reminder-snooze"]), **fields))
            acts.append(button("reminder-cancel", "Cancel", fields=fields, focus=f"{row['id']}-cancel"))
        else:
            acts = [button("reminder-reopen", "Reopen", fields=fields, focus=f"{row['id']}-reopen")]
        body = h('<p class="wrap">{body}</p>', body=linkify(row["body"])) if row["body"] else Html("")
        at = row["fire_at"]
        when = (h('<time datetime="{at}">{local}</time>', at=at,
                  local=datetime.fromisoformat(at).astimezone().strftime("%Y-%m-%d %H:%M %Z"))
                if at is not None else "No date")
        thread = (h(' · <a href="/i/{n}/chat?id={cid}">Open thread</a>', n=q(row["thread_instance"]), cid=q(row["thread_id"]))
                  if row["thread_id"] else Html(""))
        return h('<article class="panel reminder" id="{id}"{target}><h3 class="wrap">{title}</h3>'
                 '<p>{instance} · {when}{status}</p>{body}'
                 '<p class="dim">Made by {creator}{notify}{thread}{group}</p>'
                 '<div class="actions">{actions}</div></article>',
                 id=row["id"], target=Html(" data-reminder-target") if row["id"] == selected else "",
                 title=linkify(row["title"]), instance=row["instance"] or "you", when=when,
                 status=f" · {row['status'].capitalize()}" if not active else "", body=body,
                 creator="you" if row["created_by"] == "operator" else row["instance"],
                 notify="" if at is None else f" · Operator notification {'on' if row['notify_operator'] else 'off'}",
                 thread=thread, actions=join(acts),
                 group=f" · {row['group']['name']}" if row.get("group") else "")

    due, upcoming, undated, finished = [], [], [], []
    cutoff = datetime.now().astimezone() - reminders.DONE_KEPT
    for row in rows:
        if row["due"]:
            due.append(row)
        elif row["status"] in reminders.ACTIVE:
            (undated if row["fire_at"] is None else upcoming).append(row)
        elif datetime.fromisoformat(row["completed_at"]) >= cutoff:
            finished.append(row)
    return h('<section><h2>Due now</h2>{due}</section><section><h2>Upcoming</h2>{upcoming}</section>{undated}'
             '<details class="panel" data-key="finished-reminders"{opened}>'
             '<summary>Done/Cancelled (last 30 days)</summary>{finished}</details>',
             due=join(map(render, due)) or Html('<p class="dim">No reminders due.</p>'),
             upcoming=join(map(render, upcoming)) or Html('<p class="dim">No upcoming reminders.</p>'),
             undated=h('<section><h2>No date</h2>{rows}</section>', rows=join(map(render, undated))) if undated else "",
             finished=join(map(render, finished)) or Html('<p class="dim">No recently finished reminders.</p>'),
             opened=Html(" open") if any(row["id"] == selected for row in finished) else "")


def reminders_page(rows: list[dict], names: list[str], csrf: str, selected: str) -> Html:
    from . import reminders
    from .web_actions import CHECK, post_attrs

    verb = "reminder-create"
    form = h('<section class="panel"><h2>New reminder</h2>'
             '<form class="reminder-form" data-post="/action/{verb}" data-reset="1"{attrs}>'
             '<label>Title<input name="title" maxlength="{title_chars}" required></label>'
             '<label>When (Mac local time, leave empty for no date)<input type="datetime-local" name="due_at"></label>'
             '<label>Body (optional)<textarea name="body" rows="2" maxlength="{body_chars}"></textarea></label>'
             '<label>Instance<select name="instance"><option value="">None</option>{options}</select></label>'
             '<div><button type="submit">Create reminder</button></div><div data-refusal></div></form></section>',
             verb=verb, attrs=post_attrs(CHECK[verb]), title_chars=reminders.TITLE_CHARS, body_chars=reminders.BODY_CHARS,
             options=join(h('<option value="{name}">{name}</option>', name=name) for name in names))
    body = h('<h1>Reminders</h1>{form}<div data-poll="/fragment/reminders{query}">{rows}</div>',
             form=form, query=f"?reminder={q(selected)}" if selected else "", rows=reminders_body(rows, selected))
    return frame("Reminders", body, names, csrf, current="/reminders")


# -- bake-offs judged by the operator (supervisor/bakeoff.py § the operator as judge) --------------------------------
def bakeoffs_page(items: list[dict], names: list[str], csrf: str, rankings: dict | None = None) -> Html:
    body = [r for r in items]
    ranks = join(join([bakeoff_ranking(r, inst, here=False),
                       h('<p><a class="button" href="/bakeoffs/{n}/judge-all">Judge pairs across all your bake-offs of '
                         '{i}</a></p>', n=q(inst), i=inst)]) for inst, r in (rankings or {}).items() if r)
    t = table(["Bake-off", "Instance", "Saved"],
              [[link(f"/bakeoffs/{q(i['name'])}/{q(i['id'])}", i["id"]), i["name"], i["modified"].strftime("%m-%d %H:%M")]
               for i in body]) if body else h("<p>No bake-off saved yet (<code>shaft trial models</code>).</p>")
    return frame("Bake-offs", join([h("<h1>Bake-offs</h1><p>Model bake-offs replay past cycles once per model. "
                                      "Open one to judge its pairs yourself, blind.</p>"), ranks, t]), names, csrf,
                 current="/bakeoffs")


def _short(label: str) -> str:
    return label.rsplit("/", 1)[-1]


def _elo_cell(e: dict) -> str:
    return f"{e['elo']} [{e['lo']}, {e['hi']}]" if e["n"] else f"{e['elo']} (no pair yet)"


def _cost_cell(c: dict) -> str:
    if c.get("usd") is None:
        return "plan" if c.get("plan") else "—"
    return f"plan (≈ ${c['usd']:.3f} at list price)" if c.get("plan") else f"${c['usd']:.3f}"


def bakeoff_ranking(rank: list[dict], instance: str = "", here: bool = True) -> Html:
    body = [[str(k), _short(r["arm"]) + (" · baseline" if r.get("baseline") else "")
             + ("" if r.get("in_this", True) else " · not in this bake-off"),
             _elo_cell(r["you"]), f"{r['you']['n']}" + (f" ({r.get('here', 0)} here)" if here else ""),
             _elo_cell(r["llm"]), str(r["llm"]["n"]), _cost_cell(r.get("cost") or {})] for k, r in enumerate(rank, 1)]
    return h('<section class="panel"><h2>Ranking{of}</h2>{t}<p class="muted">One ranking for the instance: Elo from '
             'all your verdicts in all its bake-offs, any pair; every model starts at 1000 and moves with each pair '
             'it is in (a win counts 1, equal and both bad ½, a loss 0; a Bradley-Terry fit, with a weak pull toward '
             '1000 so a few pairs cannot run away). In brackets the 90% range: models whose ranges overlap are not yet '
             'told apart. Beside it, the LLM judges\' Elo on the same scale from the same bake-offs (each model '
             'against that bake-off\'s baseline only). $/cycle is the average cost of one replayed cycle in the same bake-offs: '
             'billed dollars, or for a model on the Codex plan (which bills nothing per call) what its tokens would cost '
             'at OpenRouter\'s list price, cached input at the cached rate. It changes with each verdict you save. Bake-offs replay '
             'different cycles and code: pooling them assumes a model is as good in one as in another.</p></section>',
             of=f" of {instance}" if instance else "",
             t=table(["#", "Model", "Your Elo [90%]", "Your pairs", "LLM judges' Elo [90%]", "Their pairs", "$/cycle"],
                     body))


def bakeoff_page(b: dict, summary: list[dict], names: list[str], csrf: str, rank: list[dict] | None = None) -> Html:
    base = b["arms"][0]["label"]
    rows_ = []
    for r in summary:
        agree = f"{r['agree']} of {r['compared']}" if r["compared"] else "—"
        rows_.append([_short(r["arm"]) + (" · baseline" if r["arm"] == base else ""), str(r["judged"]),
                      f"{r['W']}–{r['L']}–{r['T']}" + (f", {r['bad']} both bad" if r["bad"] else ""), agree])
    pick = join(h('<label><input type="checkbox" name="vs" value="{i}" checked> {l}</label><br>', i=str(k),
                  l=_short(a["label"])) for k, a in enumerate(b["arms"]))
    body = h('<p><a href="/bakeoffs">← every bake-off</a></p><h1>{id} · {n}</h1>'
             '<p>Baseline <b>{base}</b>, {s} past cycles, code {rev}. Your verdicts are kept apart from the LLM judges\' '
             'and only set beside them here.</p>'
             '{ranking}<section class="panel"><h2>Your verdicts</h2>{t}'
             '<p class="muted">W–L–T over every pair you judged the model in. "Agrees" counts its pairs with the '
             'baseline that the LLM judges also settled (win, loss or tie) where they reached your outcome: they '
             'judged every model against the baseline only.</p></section>'
             '<section class="panel"><h2>Judge pairs</h2><form method="get" action="/bakeoffs/{qn}/{qid}/judge">'
             '<p>Each page is a random pair of the models ticked, on one cycle, each side drawn at random: you do '
             'not know which model ran which side.</p>{pick}<p><button type="submit">Start</button></p></form>'
             '<p><a href="/bakeoffs/{qn}/judge-all">Or judge pairs across all your bake-offs of {n}</a></p></section>',
             id=b["id"], n=b["name"], base=_short(base), s=str(len(b["states"])), rev=b.get("code_rev", "")[:10],
             t=table(["Model", "Your pairs", "Its W–L–T", "Agrees with the LLM judges (vs baseline)"], rows_),
             qn=q(b["name"]), qid=q(b["id"]), pick=pick, ranking=bakeoff_ranking(rank, b["name"]) if rank else "")
    return frame(f"Bake-off {b['id']}", body, names, csrf, current="/bakeoffs")


def _run_panel(side: str, run: dict) -> Html:
    sent = join(h('<div class="panel"><p><b>To {to}</b>{kind}{held}</p><p class="wrap">{t}</p>{att}</div>',
                  to=m["to"] or "?", kind=f" · {m['kind']}" if m["kind"] else "",
                  held=Html(" · <span class=\"bad\">held back by the supervisor</span>") if m["held"] else "",
                  t=m["text"], att=h('<p class="muted">attached: {a}</p>', a=", ".join(m["attachments"]))
                  if m["attachments"] else "") for m in run["sent"]) or h('<p class="muted">No message.</p>')
    files = join(h('<details><summary>{p}{note}{cut}</summary><pre class="wrap">{a}</pre></details>', p=f["path"],
                   note=f" ({f['note']})" if f["note"] else "", cut=" (cut)" if f["cut"] else "",
                   a=f["added"] or f["note"] or "—")
                 for f in run["files"]) or h('<p class="muted">No file delivered.</p>')
    internal = h('<p class="muted">Also changed its own records: {x}</p>', x=", ".join(run["internal"])) \
        if run["internal"] else ""
    return h('<section class="panel"><h2>Run {s}</h2><p class="wrap"><b>It set out to:</b> {g}</p>'
             '<h3>Messages to you</h3>{sent}<h3>Its account at the end</h3><p class="wrap">{acc}</p>'
             '<h3>Files it delivered</h3>{files}{internal}</section>', s=side, g=run["goal"] or "—", sent=sent,
             acc=run["account"] or "—", files=files, internal=internal)


def _asked_html(turns: list[dict]) -> Html:
    if not turns:
        return Html("")
    return h('<section class="panel"><h2>What you asked before this cycle</h2><p class="muted">Your last chat with it '
             'before the cycle began: the cycle set out to do what you asked.</p>{t}</section>',
             t=join(h('<p class="wrap"><b>{who}</b> <span class="muted">{ts}</span><br>{text}</p>', who=t["role"],
                      ts=t["ts"].replace("T", " "), text=t["text"]) for t in turns))


def _pending_html(p: dict) -> Html:
    late = h('<span class="bad">past due</span> ')
    queue = join(h('<li>{l}#{id} · {st} · due {due}: {t}</li>', l=late if x["late"] else "", id=str(x["id"]),
                   st=x["status"], due=x["due"].replace("T", " ") or "—", t=x["task"]) for x in p.get("queue", []))
    prom = join(h('<li>{l}due {due} · to {to}: {t}</li>', l=late if c["late"] else "", due=c["due"].replace("T", " ")
                  or "—", to=c["to"] or "?", t=c["promise"]) for c in p.get("commitments", []))
    more = f" (+{p['more']} more)" if p.get("more") else ""
    return h('<h3>Waiting at that moment</h3><p class="muted">Its task queue: open and waiting items{more}, and '
             '{bl} more in the backlog.</p><ul>{q}</ul><p class="muted">Promises made and not yet kept:</p><ul>{c}</ul>',
             more=more, bl=str(p.get("backlog", 0)), q=queue or h("<li>none</li>"), c=prom or h("<li>none</li>"))


def bakeoff_judge_page(b: dict, case: dict | None, left: int, vs: list[int], names: list[str], csrf: str,
                       back: str = "") -> Html:
    back = h('<p><a href="{href}">← {t}</a></p>', href=back, t="the bake-offs and the ranking") if back else \
        h('<p><a href="/bakeoffs/{n}/{id}">← the bake-off and its ranking</a></p>', n=q(b["name"]), id=q(b["id"]))
    if case is None:
        return frame("Judge", join([back, h("<h1>Nothing left to judge</h1><p>Every pair of these models has your "
                                            "verdict.</p>")]), names, csrf, current="/bakeoffs")
    labels = [a["label"] for a in b["arms"]]
    x, y = labels.index(case["pair"][0]), labels.index(case["pair"][1])
    goals, _, inbox = case["context"].partition("## Its inbox at that moment")
    choices = join(h('<label><input type="radio" name="choice" value="{c}" required> {l}</label> ', c=c, l=l)
                   for c, l in (("A", "A is better"), ("B", "B is better"), ("tie", "Equal"), ("both bad", "Both bad")))
    body = h('{back}<h1>Which run would you rather have had?</h1>'
             '<p class="muted">{left} left. This {kind}cycle ran on {t0}; both runs replayed it on {rep}, from the same '
             'start. A date later than the cycle\'s in a run comes from the replay\'s clock, not from the run.</p>'
             '{asked}<section class="panel"><h2>What the cycle started from</h2><h3>Its inbox</h3><pre class="wrap">{inbox}</pre>'
             '{pending}'
             '<details><summary>Its goals file (the same in most cycles)</summary><pre class="wrap">{goals}</pre>'
             '</details></section>'
             '<div class="cards">{a}{b}</div>'
             '<section class="panel"><form class="act" data-post="/bakeoffs/{n}/{id}/judge" data-after="reload">'
             '<input type="hidden" name="state" value="{st}"><input type="hidden" name="x" value="{x}">'
             '<input type="hidden" name="y" value="{y}">'
             '<input type="hidden" name="runs" value="{runs}">'
             '<p>{choices}</p><p><textarea name="note" rows="2" placeholder="Why (optional)"></textarea></p>'
             '<p><button type="submit">Save and next</button></p></form></section>',
             back=back, left=str(left), kind=f"{case['kind']} " if case["kind"] else "", t0=case["t0"].replace("T", " "),
             rep=case["replayed"], goals=goals.strip() or "(no goals file)", inbox=inbox.strip() or "(empty)",
             pending=_pending_html(case.get("pending") or {}), asked=_asked_html(case.get("asked") or []),
             a=_run_panel("A", case["A"]), b=_run_panel("B", case["B"]),
             n=q(b["name"]), id=q(b["id"]), st=str(case["state"]), x=str(x), y=str(y), runs=case["runs"], choices=choices)
    return frame("Judge a pair", body, names, csrf, current="/bakeoffs")


def group_context_page(name: str, ctx: dict, docs_list: list[dict], art_list: list[dict],
                       existing_threads: set[str], names: list[str], csrf: str) -> Html:
    from . import messages
    from .web_actions import post_attrs
    group = ctx["group"]
    gid, gname = group["id"], group["name"]
    base = f"/chat/{q(name)}/groups/{q(gid)}/context"
    attrs = post_attrs("this group's context")

    head = h('<header class="pagehead groupctx-head">'
             '<p class="dim groupctx-crumb"><a href="/i/{n}/chat">{name}</a> · Group context</p>'
             '<h1>{gname}</h1>'
             '<p class="dim">Used in every thread of this group, from its next reply. '
             'Only what you write or confirm here.</p></header>',
             n=q(name), name=name, gname=gname)

    if any(ctx.get(key) for key in ("people", "questions", "replaced", "proposals")):
        head += Html('<p class="dim">People, open questions, replaced decisions and proposals of this group '
                     'are in the SHAFT apps.</p>')

    instructions = section(
        "Instructions",
        h('<form class="groupctx-instructions-form" data-post="{base}/instructions" '
          'data-after="context-instructions" data-guard{a}>'
          '<input type="hidden" name="rev" value="{rev}">'
          '<textarea name="text" rows="6" maxlength="8000" aria-label="Instructions for {gname}" '
          'autocapitalize="sentences" autocorrect="on" spellcheck="true">{text}</textarea>'
          '<div class="actions"><button type="submit" class="primary">Save</button></div>'
          '<div class="bad wrap" data-refusal role="alert"></div></form>',
          base=base, a=attrs, rev=ctx["rev"], gname=gname, text=ctx["instructions"]),
        cls="groupctx-instructions")

    source_rows = []
    for s in ctx["sources"]:
        ref = s["ref"]
        ref_html = (h('<a class="groupctx-ref" href="{ref}" target="_blank" rel="noopener noreferrer">{ref}</a>', ref=ref)
                    if s["kind"] == "link" and ref.startswith(("http://", "https://"))
                    else h('<span class="dim groupctx-ref">{ref}</span>', ref=ref))
        unavail = Html("")
        if not s.get("available", True):
            why = s.get("why") or ""
            label = f"Not accessible: {why}" if why else "Not accessible"
            unavail = h('<p class="warn groupctx-unavail">{i} {label}</p>', i=icon("warning", 14), label=label)
        source_rows.append(h(
            '<li class="groupctx-row{cls}"><div class="groupctx-info">'
            '<div class="groupctx-meta"><span class="badge dim groupctx-kind">{kind}</span> '
            '<strong class="groupctx-title">{title}</strong></div>'
            '<div class="groupctx-sub">{ref}</div>{unavail}</div>'
            '<div class="groupctx-actions"><form class="act" data-post="{base}/source-remove" '
            'data-after="context-refresh"{a}><input type="hidden" name="id" value="{sid}">'
            '<button type="submit" class="small">Remove</button></form></div></li>',
            cls=" unavailable" if not s.get("available", True) else "",
            kind=s["kind"], title=s["title"], ref=ref_html, unavail=unavail, base=base, a=attrs, sid=s["id"]))
    sources_list = (h('<ul class="groupctx-list">{rows}</ul>', rows=join(source_rows))
                    if source_rows else Html('<p class="dim">No sources yet.</p>'))

    doc_opts = [Html('<option value="" selected disabled>Choose a document</option>')] if docs_list else [
        Html('<option value="" selected disabled>No documents yet</option>')]
    for d in docs_list:
        label = d["title"] if d["title"] == d["path"] else f"{d['title']} ({d['path']})"
        doc_opts.append(h('<option value="{p}">{l}</option>', p=d["path"], l=label))
    art_opts = [Html('<option value="" selected disabled>Choose an artifact</option>')] if art_list else [
        Html('<option value="" selected disabled>No artifacts yet</option>')]
    for a_item in art_list:
        art_opts.append(h('<option value="{s}">{t}</option>', s=a_item["slug"], t=a_item["title"]))
    no_docs = Html(" disabled") if not docs_list else Html("")
    no_arts = Html(" disabled") if not art_list else Html("")

    add_forms = h(
        '<div class="groupctx-forms">'
        '<form class="groupctx-add-form" data-post="{base}/source" data-after="context-refresh" data-reset="1"{a}>'
        '<input type="hidden" name="kind" value="document">'
        '<label>Document <select name="ref" required{no_docs}>{doc_opts}</select></label>'
        '<button type="submit"{no_docs}>Add document</button>'
        '<div class="bad wrap" data-refusal></div></form>'
        '<form class="groupctx-add-form" data-post="{base}/source" data-after="context-refresh" data-reset="1"{a}>'
        '<input type="hidden" name="kind" value="artifact">'
        '<label>Artifact <select name="ref" required{no_arts}>{art_opts}</select></label>'
        '<button type="submit"{no_arts}>Add artifact</button>'
        '<div class="bad wrap" data-refusal></div></form>'
        '<form class="groupctx-add-form" data-post="{base}/source" data-after="context-refresh" data-reset="1"{a}>'
        '<input type="hidden" name="kind" value="shared">'
        '<label>Shared folder path <input type="text" name="ref" maxlength="2000" '
        'placeholder="shared/&lt;label&gt;/…" required autocomplete="off"></label>'
        '<label>Title <input type="text" name="title" maxlength="200" placeholder="Optional" autocomplete="off"></label>'
        '<button type="submit">Add path</button>'
        '<div class="bad wrap" data-refusal></div></form>'
        '<form class="groupctx-add-form" data-post="{base}/source" data-after="context-refresh" data-reset="1"{a}>'
        '<input type="hidden" name="kind" value="link">'
        '<label>Link <input type="url" name="ref" maxlength="2000" placeholder="https://…" required autocomplete="off"></label>'
        '<label>Title <input type="text" name="title" maxlength="200" placeholder="Optional" autocomplete="off"></label>'
        '<button type="submit">Add link</button>'
        '<div class="bad wrap" data-refusal></div></form>'
        '<form class="groupctx-add-form" data-post="{base}/file" data-multipart="1" data-after="context-refresh" '
        'data-reset="1" data-max-file="{mf}" data-max-total="{mf}" data-max-files="1"{a}>'
        '<label>Upload a file <input type="file" name="file" required></label>'
        '<button type="submit">Upload</button>'
        '<div class="bad wrap" data-refusal></div></form></div>',
        base=base, a=attrs, doc_opts=join(doc_opts), art_opts=join(art_opts),
        no_docs=no_docs, no_arts=no_arts, mf=messages.ATTACH_MAX_BYTES)
    sources = h('<section class="panel groupctx-sources" data-group-sources><h2>Sources</h2>{list}{forms}</section>',
                list=sources_list, forms=add_forms)

    decision_rows = []
    for d in ctx["decisions"]:
        confirmed = d.get("confirmed") or ""
        day = confirmed[:10]
        origin = d.get("from")
        origin_html = Html("")
        if origin and origin.get("title"):
            cid = origin.get("cid") or ""
            if cid and cid in existing_threads:
                origin_html = h(' · <a class="dim groupctx-from" href="/i/{n}/chat?id={cid}">{title}</a>',
                                n=q(name), cid=q(cid), title=origin["title"])
            else:
                origin_html = h(' · <span class="dim groupctx-from">{title}</span>', title=origin["title"])
        edit_form = h(
            '<details class="act groupctx-edit"><summary class="small">Edit</summary>'
            '<form class="act" data-post="{base}/decision-edit" data-after="context-refresh"{a}>'
            '<input type="hidden" name="id" value="{did}">'
            '<textarea name="text" rows="3" maxlength="1000" required aria-label="Edit decision" '
            'autocapitalize="sentences" autocorrect="on" spellcheck="true">{text}</textarea>'
            '<div class="actions"><button type="submit" class="small primary">Save</button></div>'
            '<div class="bad wrap" data-refusal></div></form></details>',
            base=base, a=attrs, did=d["id"], text=d["text"])
        remove_form = h(
            '<form class="act" data-post="{base}/decision-remove" '
            'data-confirm="Remove this confirmed decision?" data-after="context-refresh"{a}>'
            '<input type="hidden" name="id" value="{did}">'
            '<button type="submit" class="small">Remove</button></form>',
            base=base, a=attrs, did=d["id"])
        decision_rows.append(h(
            '<li class="groupctx-row groupctx-decision"><div class="groupctx-info">'
            '<div class="groupctx-meta"><time class="dim groupctx-date" datetime="{iso}" title="{iso}">{day}</time>'
            '{origin}</div>'
            '<p class="wrap groupctx-text">{text}</p></div>'
            '<div class="groupctx-actions">{edit}{remove}</div></li>',
            iso=confirmed, day=day, origin=origin_html, text=d["text"], edit=edit_form, remove=remove_form))
    decisions_list = (h('<ul class="groupctx-list">{rows}</ul>', rows=join(decision_rows))
                      if decision_rows else Html('<p class="dim">No confirmed decisions yet.</p>'))
    add_decision = h(
        '<form class="groupctx-add-decision" data-post="{base}/decision" data-after="context-refresh" '
        'data-reset="1"{a}>'
        '<label>Add a confirmed decision'
        '<textarea name="text" rows="2" maxlength="1000" required placeholder="What was decided…" '
        'autocapitalize="sentences" autocorrect="on" spellcheck="true"></textarea></label>'
        '<div class="actions"><button type="submit">Add decision</button></div>'
        '<div class="bad wrap" data-refusal></div></form>',
        base=base, a=attrs)
    decisions = h('<section class="panel groupctx-decisions" data-group-decisions><h2>Confirmed decisions</h2>'
                  '{list}{add}</section>', list=decisions_list, add=add_decision)

    body = h('<div class="groupctx">{head}{instructions}{sources}{decisions}</div>',
             head=head, instructions=instructions, sources=sources, decisions=decisions)
    return frame(f"{gname} · {name}", body, names, csrf, current=f"i:{name}")
