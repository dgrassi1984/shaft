"""The web UI's pages, as plain functions from the supervisor's own data to HTML. Stdlib only.

Instance-written text is everywhere here (goals, messages, journal lines, verdicts), and this UI can change an
instance's config, so nothing an instance wrote may ever run as markup. Every value goes through `esc` unless it is
already `Html`, i.e. built by these functions; `h` formats a template with every argument escaped. Control
characters are dropped as in the TUI (dashboard.clean). No page has inline script or inline event handlers: the
Content-Security-Policy (web.py) forbids both, and web_static/web.js binds behaviour by data- attributes.
"""
from __future__ import annotations

import hashlib
import html
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .dashboard import clean, event_tone
from .web_icons import LAUNCH_DEVICES


class Html(str):
    """Text that is already safe HTML (built here); anything else is escaped on the way in. Adding to it keeps it
    Html and escapes the plain-text side: str's own + returned a plain str, which the next h() escaped again, and
    an instance page showed its journal as raw markup (M2, 2026-10-19)."""

    def __add__(self, other):
        return Html(str.__add__(self, esc(other)))

    def __radd__(self, other):
        return Html(str.__add__(esc(other), self))


def esc(value) -> Html:
    if isinstance(value, Html):
        return value
    return Html(html.escape(clean(str(value)), quote=True))


def h(template: str, **values) -> Html:
    return Html(template.format(**{k: esc(v) for k, v in values.items()}))


def join(parts, sep: str = "") -> Html:
    return Html(sep.join(esc(p) for p in parts))


def etag(body: bytes) -> str:
    """A fragment's version (web.respond). A page that draws a polled panel stamps it with the same one, so the panel's
    first refresh is a 304 when nothing changed — not the whole chat again a second after it opened."""
    return '"' + hashlib.sha1(body).hexdigest()[:20] + '"'


# -- the page ------------------------------------------------------------------------------------------------------
def _static_version(folder: Path = Path(__file__).parent / "web_static") -> str:
    """The static files' own fingerprint: a changed static asset gets a new URL, so a browser never keeps running an
    old copy against new pages (it was a constant bumped by hand, and a change without the bump went unseen)."""
    d = hashlib.sha256()
    for f in sorted(f for f in folder.rglob("*") if f.is_file()):
        d.update(str(f.relative_to(folder)).encode() + b"\0" + f.read_bytes())
    return d.hexdigest()[:10]


STATIC_VERSION = _static_version()      # read once at start: the service is restarted to load new code anyway


# The UI's one icon set: line icons on a 24-unit grid, drawn in the text's colour. Colour
# emoji as controls rendered as pale blobs in dark mode and read as disabled (iPhone review I10).
ICON_PATHS = {
    "thumb-up": '<path d="M7 10v11H3V10h4Zm0 0 5-8c3 0 3 3 2 7h5a2 2 0 0 1 2 2l-2 9a2 2 0 0 1-2 1H7"/>',
    "thumb-down": '<path d="M7 14V3H3v11h4Zm0 0 5 8c3 0 3-3 2-7h5a2 2 0 0 0 2-2l-2-9a2 2 0 0 0-2-1H7"/>',
    "copy": '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V3H4v13h4"/>',
    "check": '<path d="m5 12 4 4L19 6"/>',
    "reply": '<path d="m9 4-6 6 6 6M3 10h10a8 8 0 0 1 8 8v2"/>',
    "delete": '<path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/>',
    "edit": '<path d="M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    "download": '<path d="M12 3v12M7 10l5 5 5-5M5 21h14"/>',
    "expand": '<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/>',
    "collapse": '<path d="M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7"/>',
    "sidebar": '<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9.5 4v16"/>',
    "docs": '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8Z"/><path d="M14 3v5h5M9 13h6M9 17h4"/>',
    "more": '<circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/>',
    "compose": '<path d="M11 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5"/>'
               '<path d="M17.5 2.5a2.1 2.1 0 0 1 3 3L12 14l-4 1 1-4Z"/>',
    "history": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5M12 7v5l3 2"/>',
    "warning": '<path d="m12 3 10 18H2Z"/><path d="M12 9v5M12 17h.01"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 6v6l4 2"/>',
    "grip": '<path d="M8 5h.01M16 5h.01M8 12h.01M16 12h.01M8 19h.01M16 19h.01" stroke-width="3"/>',
    "close": '<path d="M18 6 6 18M6 6l12 12"/>',
    "back": '<path d="m15 18-6-6 6-6"/>',
    "up": '<path d="m18 15-6-6-6 6"/>',
    "send": '<path d="M12 19V5M5 12l7-7 7 7"/>',
    "attach": '<path d="m21 11-8.6 8.6a5 5 0 0 1-7-7l8.5-8.6a3.3 3.3 0 0 1 4.7 4.7l-8.6 8.6a1.7 1.7 0 0 1-2.4-2.4l7.9-7.9"/>',
    "mic": '<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2.5"/>',
    "pause": '<rect x="6.5" y="5" width="3.5" height="14" rx="1"/><rect x="14" y="5" width="3.5" height="14" rx="1"/>',
    "sleep": '<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5Z"/>',
    "busy": '<path d="M3 12h4l3-8 4 16 3-8h4"/>',
    "waiting": '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.4A8 8 0 1 1 21 12Z"/>',
    "select": '<path d="M5 4h4M7 4v16M5 20h4M13 8h7M13 12h7M13 16h5"/>',
    "pin": '<path d="M9 3h6M10 3v6l-3 4h10l-3-4V3M12 13v8"/>',
    "doc": '<path d="M6 3h8l4 4v14H6Z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
    "calendar": '<rect x="4" y="5" width="16" height="15" rx="2"/><path d="M4 10h16M8 3v4M16 3v4"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
}
_FILLED = {"more", "stop"}                     # drawn as solid shapes, not outlines


def icon(name: str, size: int = 20) -> Html:
    """An icon from ICON_PATHS, decorative (its control carries the name: aria-label)."""
    fill = 'fill="currentColor" stroke="none"' if name in _FILLED else \
        'fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"'
    return Html(f'<svg class="i" width="{size}" height="{size}" viewBox="0 0 24 24" {fill} aria-hidden="true" '
                f'focusable="false">{ICON_PATHS[name]}</svg>')


APP_NAME = "SHAFT"
THEME = {"light": "#f6f6f4", "dark": "#141413"}       # the page's --bg in each scheme (web.css)


# One shared fragment (68 links, ~16 KB), built once rather than on each page render. Include it everywhere
# so installation from any page gets the device matrix without adding a route argument to page().
STARTUP_LINKS = Html("".join(
    f'<link rel="apple-touch-startup-image" href="/launch/{pw}x{ph}-{scheme}.png?v={STATIC_VERSION}" '
    f'media="(device-width: {w}px) and (device-height: {h}px) and (-webkit-device-pixel-ratio: {r}) '
    f'and (orientation: {orientation}) and (prefers-color-scheme: {scheme})">'
    for w, h, r in LAUNCH_DEVICES
    for orientation, pw, ph in (("portrait", w * r, h * r), ("landscape", h * r, w * r))
    for scheme in THEME))


def page(title: str, body: Html, nav: Html = Html(""), csrf: str = "") -> Html:
    meta = h('<meta name="csrf" content="{csrf}">', csrf=csrf) if csrf else Html("")
    return h('<!doctype html><html lang="en"><head><meta charset="utf-8">'
             '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
             '<meta name="color-scheme" content="light dark">{meta}<title>{title} · SHAFT</title>'
             # an app on the Home Screen: its manifest, its name, its bar and colours
             '<link rel="manifest" href="/manifest.webmanifest">'
             '<meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes">'
             '<meta name="apple-mobile-web-app-title" content="{app}">'
             '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">'
             '<meta name="theme-color" content="{light}" media="(prefers-color-scheme: light)">'
             '<meta name="theme-color" content="{dark}" media="(prefers-color-scheme: dark)">'
             '<meta name="static-version" content="{v}">'
             '<link rel="icon" type="image/svg+xml" href="/static/favicon.svg?v={v}">'
             '<link rel="apple-touch-icon" href="/static/icon-152.png?v={v}" sizes="152x152">'
             '<link rel="apple-touch-icon" href="/static/icon-167.png?v={v}" sizes="167x167">'
             '<link rel="apple-touch-icon" href="/static/icon-180.png?v={v}" sizes="180x180">{startup}'
             '<link rel="stylesheet" href="/static/web.css?v={v}">'
             '<script src="/static/web.js?v={v}" defer></script>'
             '<script src="/static/comments.js?v={v}" defer></script></head>'
             '<body><div class="{shell}">{nav}<main>{body}</main></div></body></html>',
             shell="shell" if nav else "shell single",
             meta=meta, title=title, v=STATIC_VERSION, nav=nav, body=body, app=APP_NAME, light=THEME["light"],
             dark=THEME["dark"], startup=STARTUP_LINKS)


# The pages used now and then, under the rail's chats: the one list of them (a second list, passed in and ignored,
# would have dropped the Settings page from the nav when the two were merged).
MANAGE = [("/overview", "Overview"), ("/messages", "Messages"), ("/calendar/proposals", "Approvals"), ("/trials", "Trials"), ("/bakeoffs", "Bake-offs"),
          ("/experiments", "Experiments"), ("/costs", "Costs"),
          ("/services", "Services"), ("/settings", "Settings")]


THREAD_STATES = {"idle": "idle", "replying": "replying", "waiting": "waiting for its turn"}


def _rail_state(state: str, waiting: str | None = None, failed: bool = False) -> tuple[Html, str]:
    label = waiting or ("waiting for its turn" if state == "waiting" else "replying" if state == "replying" else "reply failed" if failed else "")
    kind = "waiting" if waiting or state == "waiting" else "replying" if state == "replying" else "failed" if failed else "idle"
    mark = icon("clock", 12) if kind == "waiting" else icon("warning", 13) if kind == "failed" else Html("")
    return h('<span class="tdot t-{kind}" title="{label}" aria-hidden="true">{mark}</span>', kind=kind, mark=mark, label=label), label


def _rail_controls(n: str, cid: str = "", title: str = "", grip: bool = True, scope: str = "") -> Html:
    """A row's actions menu, after its grip when it is moved by hand: an instance row, or a thread row that is neither
    pinned nor of an upcoming event (`grip`)."""
    key = (f"{scope}-{n}/{cid}" if scope else f"{n}/{cid}") if cid else n
    handle = h('<button type="button" class="railgrip" data-grip aria-pressed="false" data-focus="grip-{key}" '
               'aria-label="Reorder {title}" title="Reorder {title}">{grip}</button>',
               key=key, title=title or n, grip=icon("grip", 12)) if grip else Html("")
    return h('{grip}<button type="button" class="railmore" data-row-menu data-focus="menu-{key}" '
             'aria-label="Actions for {title}" aria-haspopup="menu">{more}</button>',
             key=key, title=title or n, more=icon("more", 14), grip=handle)


def _thread_row(n: str, t: dict, unread: dict, on: str = "", scope: str = "", gid: str | None = None) -> Html:
    from . import event_threads
    dot, state = _rail_state(t["state"], t.get("waiting"), t.get("failed", False))
    news = bool(unread.get(t["id"]))
    pinned = bool(t.get("pinned"))
    # when it last moved (what orders the unpinned rows); an untouched thread shows no time, as before
    moved = t.get("updated") if t.get("updated") and (t.get("last") or t["updated"] != t.get("created")) else t.get("last")
    # a calendar event's thread (event_threads): its start while it is upcoming, "cancelled" once it is
    ev = t.get("event")
    soon = event_threads.upcoming(ev)
    when = _event_when(ev["start"]) if soon else ""
    evmark = h('<span class="threadevent{x}" title="{tip}" aria-hidden="true">{i}</span>', i=icon("calendar", 11),
               x=" cancelled" if ev and ev.get("cancelled") else "",
               tip="Cancelled event" if ev and ev.get("cancelled") else "Calendar event") if ev else Html("")
    evsay = ("cancelled event" if ev.get("cancelled") else f"event {when}" if soon else "event") if ev else ""
    group_attr = h(' data-group-id="{gid}"', gid=gid) if gid else Html("")
    link_focus = h(' data-focus="thread-{scope}-{n}/{id}"', scope=scope, n=n, id=t["id"]) if scope else Html("")
    return h('<div class="railrow threadrow{pin_cls}" data-order-id="{id}" data-name="{n}" data-title="{title}" '
             'data-pinned="{pinned}" data-movable="{movable}"{group_attr}>'
             '<a href="/i/{n}/chat?id={id}" class="thread{on}" data-thread-of="{n}" data-seen-key="{id}" '
             'data-last="{last}" data-unread="{unread}" title="{title}"{link_focus}{cur}>{dot}'
             '{evmark}<span class="ttl" aria-hidden="true">{title}</span><span class="sr">{accessible}</span>{pin}'
             '<time class="railtime" aria-hidden="true">{time}</time><span class="unread-dot" aria-hidden="true"></span></a>{controls}</div>',
             time=when or (moved or "")[11:16], evmark=evmark,
             n=n, id=t["id"], title=t["title"], last=t.get("last") or "", unread=int(news),
             pin_cls=" pinned" if pinned else "", pinned=int(pinned), movable=int(bool(t.get("movable"))),
             group_attr=group_attr, link_focus=link_focus,
             pin=h('<span class="threadpin" title="Pinned" aria-hidden="true">{i}</span>', i=icon("pin", 11)) if pinned else Html(""),
             on=" on" if on == t["id"] else "", cur=Html(' aria-current="page"') if on == t["id"] else "",
             dot=dot, accessible=", ".join(x for x in [t["title"], evsay, "pinned" if pinned else "", state, "unread" if news else ""] if x),
             controls=_rail_controls(n, t["id"], t["title"], grip=bool(t.get("movable")), scope=scope))


def thread_rows(n: str, threads: list[dict], from_last: str, on: str = "", from_state: str = "idle",
                from_waiting: str | None = None, hand: bool = False, groups: list[dict] | None = None) -> Html:
    """Open topic threads as the server orders them (pinned first, then upcoming calendar events by start, then the
    others by last update, or in the operator's hand order once he moved one: `hand`). With custom `groups`, order is
    pinned threads, each custom group in server order, then the remaining threads. Main is the instance row."""
    from . import web_seen
    unread = web_seen.unread_conversations("", n)
    if not groups:
        rows = [_thread_row(n, t, unread, on) for t in threads]
        return h('<div class="railthreads" id="threads-{n}" role="group" aria-label="Threads with {n}" data-hand="{hand}">'
                 '{rows}</div>', n=n, rows=join(rows), hand=int(hand))
    from . import reminder_threads
    from .web_actions import post_attrs
    reminder_ids = reminder_threads.thread_ids(n) if any("kind" not in t for t in threads) else set()
    group_ids = {g["id"] for g in groups}

    def gid_of(t: dict) -> str | None:
        g = t.get("group_id")
        return g if g in group_ids else None

    def kind_of(t: dict) -> str:
        if "kind" in t:
            return t["kind"]
        if t.get("event"):
            return "meeting"
        return "reminder" if t["id"] in reminder_ids else "topic"

    sections = []
    pinned_list = [t for t in threads if t.get("pinned")]
    if pinned_list:
        sections.append(h('<div class="railsection railsection-pinned">{rows}</div>',
                          rows=join(_thread_row(n, t, unread, on, scope="pin", gid=gid_of(t)) for t in pinned_list)))
    attrs = post_attrs("the chats")
    for g in groups:
        gid, gname = g["id"], g["name"]
        members = [t for t in threads if gid_of(t) == gid]
        u = sum(1 for t in members if unread.get(t["id"]))
        u_badge = h('<span class="railgroup-count" aria-hidden="true">{u}</span>'
                    '<span class="sr">, {u} unread {word}</span>',
                    u=u, word="thread" if u == 1 else "threads") if u else Html("")
        sections.append(h(
            '<div class="railgroup" data-group-id="{gid}" data-group-name="{gname}" data-name="{n}" '
            'data-context-url="/i/{nq}/group/{gidq}">'
            '<div class="railgroup-head">'
            '<button type="button" class="railgroup-toggle" data-group-disclose="{n}/{gid}" '
            'data-focus="gexpand-{n}/{gid}" aria-expanded="true" aria-controls="group-{n}-{gid}" title="{gname}">'
            '{chevron}<span class="railgroup-name">{gname}</span>{u_badge}</button>'
            '<form class="act newthread railgroup-new" data-post="/chat/{n}/new" data-after="open-thread"{a}>'
            '<input type="hidden" name="group_id" value="{gid}">'
            '<button type="submit" class="iconbtn" data-focus="gcompose-{n}/{gid}" '
            'aria-label="New thread in {gname}" title="New thread in {gname}">{plus}</button></form>'
            '<button type="button" class="railmore railgroup-more" data-group-menu data-focus="gmenu-{n}/{gid}" '
            'aria-label="Actions for {gname}" aria-haspopup="menu">{more}</button></div>'
            '<div class="railgroup-rows" id="group-{n}-{gid}" data-group-id="{gid}">{rows}</div></div>',
            n=n, nq=quote(n, safe=""), gid=gid, gidq=quote(gid, safe=""), gname=gname, chevron=icon("back", 11),
            u_badge=u_badge, a=attrs, plus=icon("plus", 13), more=icon("more", 14),
            rows=join(_thread_row(n, t, unread, on, scope=gid, gid=gid) for t in members)))
    rest_list = [t for t in threads if not t.get("pinned") and (gid_of(t) is None or kind_of(t) in ("meeting", "reminder"))]
    if rest_list:
        # named, or the rows would read as the last group's
        sections.append(h('<div class="railsection railsection-rest"><div class="railrest">Other threads</div>{rows}</div>',
                          rows=join(_thread_row(n, t, unread, on, scope="rest", gid=gid_of(t)) for t in rest_list)))
    order_ids = json.dumps([t["id"] for t in threads if t.get("movable")], separators=(",", ":"))
    return h('<div class="railthreads" id="threads-{n}" role="group" aria-label="Threads with {n}" '
             'data-hand="{hand}" data-order-ids="{order_ids}">{sections}</div>',
             n=n, hand=int(hand), order_ids=order_ids, sections=join(sections))


def _event_when(start: str) -> str:
    """An upcoming event's start as its row shows it: "14:00" today, "Fri 09:30" another day."""
    from datetime import datetime
    at = datetime.fromisoformat(start).astimezone()
    return f"{at:%H:%M}" if at.date() == datetime.now().astimezone().date() else f"{at:%a %H:%M}"


def page_dot(name: str, kind: str, item: str, version: str) -> Html:
    return h('<span class="page-new" data-new-instance="{n}" data-new-kind="{k}" data-new-id="{i}" '
             'data-new-version="{v}"><span aria-hidden="true">●</span><span class="page-new-label">new</span></span>',
             n=name, k=kind, i=item, v=version)


def pinned_rows(names: list[str], current: str = "", thread: str = "") -> Html:
    """Artifacts and documents pinned to the sidebar (order.sidebar: one list for every browser and app), above the
    chats: each opens its instance's chat with the artifact or the document in the drawer; Unpin beside it."""
    from . import order, page_seen
    from .web_actions import post_attrs
    for name in names:
        page_seen.baseline(name)
    pins = order.sidebar(names)
    if not pins:
        return Html("")
    # the thread on screen stays when the pin is its instance's (the apps do the same)
    here = current[2:] if current.startswith("i:") and thread not in ("", "from", "current") else ""
    keep = lambda n: f"id={quote(thread, safe='')}&" if n == here else ""

    def row(p: dict) -> Html:
        n, doc = p["instance"], p["kind"] == "document"
        key = f"doc:{p['path']}" if doc else p["slug"]
        if doc:
            target = h('doc={u}', u=quote(p["path"], safe="/"))
            unpin = h('<form class="act railunpin" data-post="/docs/{n}/pin"{a}><input type="hidden" name="path" '
                      'value="{v}">', n=n, v=p["path"], a=post_attrs("the sidebar"))
        else:
            target = h('art={u}', u=quote(p["slug"], safe=""))
            unpin = h('<form class="act railunpin" data-post="/artifacts/{n}/pin"{a}><input type="hidden" name="slug" '
                      'value="{v}">', n=n, v=p["slug"], a=post_attrs("the sidebar"))
        return h('<div class="railrow pinrow" data-title="{t}"><a href="/i/{n}/chat?{keep}{target}" class="pin" '
                 'data-pin="{n}/{key}" title="{t} ({n})">{i}<span class="ttl">{t}</span>{dot}<span class="pinof">{n}</span></a>'
                 '{unpin}<input type="hidden" name="pinned" value="0"><button type="submit" class="iconbtn" '
                 'data-focus="unpin-{n}-{key}" aria-label="Unpin {t}" title="Unpin">{x}</button></form></div>',
                 n=n, keep=keep(n), target=target, key=key, t=p["title"], unpin=unpin,
                 i=icon("doc" if doc else "pin", 13), x=icon("close", 12),
                 dot=page_dot(n, "docs" if doc else "artifacts", p["path"] if doc else p["slug"], p["version"])
                 if p["changed"] else "")
    return h('<div class="railpins" role="group" aria-labelledby="rail-pinned"><div class="railheading">'
             '<span class="group" id="rail-pinned">Pinned</span></div>{rows}</div>', rows=join(row(p) for p in pins))


def rail(names: list[str], current: str = "", snap: dict | None = None, chats: dict | None = None,
         thread: str = "") -> Html:
    """Visible instances and their children retain server order; individual pauses are hidden."""
    from . import calendar_proposals, core, reminders, web_seen
    from .web_actions import post_attrs
    from .web_views import pending_notes_html
    live = {i["name"]: i for i in (snap or {}).get("instances", [])}
    items = []
    for n in names:
        if core.paused_alone(n):
            continue
        c = (chats or {}).get(n) or {}
        threads = c.get("threads") or []
        groups = c.get("groups") or []
        has_children = bool(threads or groups)
        unread = web_seen.unread_conversations("", n) if "threads" in c else {}
        selected = current == f"i:{n}"
        main = bool(unread.get("from"))
        count = sum(v for k, v in unread.items() if k != "from")
        reply_dot, state = _rail_state(c.get("from_state", "idle"), c.get("from_waiting"), c.get("from_failed", False))
        instance_state = live.get(n, {}).get("state", "idle")
        cls = state_class(instance_state)
        mark = icon("sleep", 13) if cls == "sleep" else icon("pause", 13) if cls == "paused" else Html("")
        if instance_state == "in conversation":
            cls, mark = "waiting", icon("clock", 12)
        dot = (reply_dot if state else
               h('<span class="dot st-{cls}" title="{state}" aria-hidden="true">{mark}</span>',
                 cls=cls, state=instance_state, mark=mark))
        state = ", ".join(x for x in [instance_state, state] if x)
        lasts = {**{t["id"]: t.get("last") or "" for t in threads}, "from": c.get("from_last") or ""}
        disclosure = h('<button type="button" class="railchevron" data-disclose="{n}" data-focus="expand-{n}" '
                       'aria-label="Threads with {n}" aria-expanded="{expanded}" aria-controls="threads-{n}">'
                       '{chevron}</button>', n=n, expanded="true" if selected else "false", chevron=icon("back", 12)) if has_children else Html("")
        line = "replying…" if c.get("from_state") == "replying" else "" if c.get("notes") else c.get("line") or ""
        notes = h('<div class="railpending">{notes}</div>', notes=pending_notes_html(n)) if c.get("notes") and c.get("from_state") != "replying" else Html("")
        items.append(h('<section class="railinstance{selected}" data-order-id="{n}" data-name="{n}" data-title="{n}"{cycle}>'
                       '<div class="railrow instrow"><a href="/i/{n}/chat" class="inst{on}" data-inst="{n}" '
                       'data-last="{last}" data-unread="{unread}" data-unread-main="{main}" '
                       'data-unread-threads="{count}" data-lasts="{lasts}"{inventory}{cur}>{dot}'
                       '<span class="who" aria-hidden="true">{n}</span><span class="sr">{accessible}</span>'
                       '<time class="railtime" aria-hidden="true">{time}</time><span class="unread-dot" aria-hidden="true"></span><span class="threadcount" aria-hidden="true">{pill}</span>'
                       '<span class="last" aria-hidden="true">{line}</span></a>{disclosure}'
                       '<form class="act newthread railcompose" data-post="/chat/{n}/new" data-after="open-thread"{a}>'
                       '<button type="submit" class="iconbtn" data-focus="compose-{n}" aria-label="New thread with {n}" '
                       'title="New thread with {n}">{compose}</button></form>{controls}{notes}</div>{threads}</section>',
                       notes=notes, n=n, cycle=Html(" data-in-cycle") if instance_state == "in a cycle" else "",
                       selected=" selected-instance" if selected else "", on=" on" if selected and thread in ("from", "current") else "",
                       cur=Html(' aria-current="page"') if selected and thread in ("from", "current") else "",
                       last=c.get("from_last") or "", unread=int(any(unread.values())), main=int(main), count=count,
                       inventory=Html(' data-inventory="1"') if "threads" in c else "",
                       lasts=json.dumps(lasts, separators=(",", ":")), time=(c.get("from_last") or "")[11:16], dot=dot, line=line, pill=count or "",
                       accessible=", ".join(x for x in [n, state, "unread" if main else ""] if x),
                       disclosure=disclosure, compose=icon("compose", 14), controls=_rail_controls(n), a=post_attrs("the chats"),
                       threads=thread_rows(n, threads, c.get("from_last") or "", thread if selected else "",
                                           hand=bool(c.get("hand")), groups=groups) if has_children else Html("")))
    counts = reminders.counts()
    reminder_link = Html("")
    if counts["kept"] or any(core.reminders_enabled(n) for n in names):
        due = counts["due"]
        reminder_link = h('<a href="/reminders"{current}>Reminders <span class="badge {tone}" '
                          'aria-label="{due} due">{due}</span></a>',
                          current=Html(' class="on" aria-current="page"') if current == "/reminders" else "",
                          tone="bad" if due else "dim", due=due)
    approval_link = Html("")
    if pending := calendar_proposals.counts()["pending"]:
        approval_link = h('<a href="/calendar/proposals"{current}>Approvals <span class="badge bad" '
                          'aria-label="{pending} pending">{pending}</span></a>',
                          current=Html(' class="on" aria-current="page"') if current == "/calendar/proposals" else "",
                          pending=pending)
    alerts = len((snap or {}).get("alerts") or [])
    manage = [h('<a href="{href}" class="{on}">{label}{badge}</a>', href=href, label=label,
                on="on" if current in (href, href.strip("/")) else "",
                badge=h(' <span class="badge bad" title="alerts">{n}</span>', n=alerts) if href == "/overview" and alerts else Html(""))
              for href, label in MANAGE]
    return h('{pins}<div class="railheading"><span class="group">Chats</span><button type="button" class="railedit" '
             'data-rail-edit aria-pressed="false">Edit</button></div>{items}{reminders}{archive}{approvals}'
             '<details class="manage" data-key="manage"{opened}><summary>Manage{chevron}</summary>{manage}{version}</details>',
             pins=pinned_rows([n for n in names if not core.paused_alone(n)], current, thread), items=join(items),
             reminders=reminder_link, approvals=approval_link, manage=join(manage), version=_nav_version(current), chevron=icon("back", 12),
             archive=h('<a href="/archive"{current}>Archive</a>',
                       current=Html(' class="on" aria-current="page"') if current == "/archive" else ""),
             opened="" if current.startswith("i:") else Html(" open"))


def _nav_version(current: str) -> Html:
    """Version and reload controls inside the polled Manage disclosure."""
    from . import version
    rec = version.service("web", stale=False)
    # Experiments is file-only, including its navigation's version label.
    saved_version = current == "/experiments"
    checkout = rec["commit"] if saved_version and rec else "" if saved_version else version.shown_commit()
    moved = h('<a href="/services">checked out: {v}</a>', v=version.commit_describe(checkout)) \
        if rec and rec["commit"].split("+")[0] != checkout.split("+")[0] else Html("")
    running = h('<div class="nav-version dim">web: <button type="button" data-changelog title="What&#39;s new" '
                'aria-haspopup="dialog">{v}</button>{m}'
                '<button type="button" data-hard-reload title="Clear the app cache and load the current version">'
                'Reload / update</button></div>', v=((rec.get("describe") or rec["commit"]) if rec else "unknown")
                if saved_version else version.service_version(rec), m=moved)
    return running


def _heartbeat_chart(hourly: list[dict], peak: int, height: int) -> Html:
    bars = []
    for i, hour in enumerate(hourly):
        size = max(1.5, (height - 1) * hour["input_tokens"] / peak) if peak else 1.5
        bars.append(h('<rect x="{x}" y="{y}" width="2.4" height="{size}"/>',
                      x=f"{i * 4 + .8:.1f}", y=f"{height - size:.2f}", size=f"{size:.2f}"))
    return h('<svg class="heartbeat-chart" viewBox="0 0 96 {height}" preserveAspectRatio="none" aria-hidden="true">'
             '{bars}</svg>', height=height, bars=join(bars))


def _heartbeat_plan(plan: dict, now: float) -> tuple[Html, str]:
    from .usage import window_text

    windows, spoken = [], []
    for window in plan["windows"]:
        name, used, reset = window["name"], window["used_percent"], window["resets_at"]
        caption = ""
        if reset is not None and reset <= now:
            report = f"{used:g}% used at last report"
            spoken.append(f"{report} for {name}")
            caption = f"reset {datetime.fromtimestamp(reset):%a %H:%M}, no report since"
        else:
            report = f"{max(0, round(100 - used))}% left"
            spoken.append(f"{report} of {name}")
            if reset is not None:
                caption = window_text({**window, "expired": False}, now).replace("Resets in", "resets in", 1)
        windows.append(h('<div class="heartbeat-plan-window"><div><span>{name}</span><span>{report}</span></div>'
                         '<svg class="heartbeat-plan-bar" height="4" aria-hidden="true">'
                         '<rect class="usage-track" width="100%" height="4" rx="2"/>'
                         '<rect class="{fill}" width="{used}%" height="4" rx="2"/></svg>{caption}</div>',
                         name=name[:1].upper() + name[1:], report=report,
                         fill="usage-danger" if used >= 90 else "usage-accent", used=min(100, max(0, used)),
                         caption=h('<p class="dim">{caption}</p>', caption=caption) if caption else ""))
    provider = plan["provider"]
    return (h('<section><h3 class="heartbeat-legend dim">Plan · {provider}</h3>{windows}</section>',
              provider=provider, windows=join(windows)), f"{provider} plan: {', '.join(spoken)}")


def heartbeat_rows(rows: list[dict]) -> Html:
    from . import heartbeat
    from .heartbeat import tokens
    today = datetime.now().date()
    now = time.time()
    ring = Html('<svg class="heartbeat-ring" viewBox="0 0 16 16" aria-hidden="true">'
                '<circle cx="8" cy="8" r="6.5"/><circle class="heartbeat-arc" cx="8" cy="8" r="6.5" '
                'pathLength="1" stroke-dasharray="0 1" transform="rotate(-90 8 8)"/>'
                '<circle class="heartbeat-dot" cx="8" cy="8" r="2.5"/></svg>')
    result = []
    for row in rows:
        name, hourly, interval = row["name"], row["hourly"], row["interval_s"]
        count = row["cycles_24h"]
        cadence, spoken, last = "idle", "idle", ""
        if interval is not None:
            amount, unit = ((int(interval / 60 + .5), "minute") if interval < 5400
                            else (int(interval / 3600 + .5), "hour"))
            cadence = f"~{amount} {'min' if unit == 'minute' else 'h'}"
            spoken = f"a cycle every ~{amount} {unit}{'s' if amount != 1 else ''}"
        if row["last_cycle"]:
            at = datetime.fromisoformat(row["last_cycle"])
            last = at.strftime("%H:%M" if at.date() == today else "%a %d %b %H:%M")
        daily = row["windows"][1]
        read, written = tokens(daily["input_tokens"]), tokens(daily["output_tokens"])
        label = ", ".join(filter(None, (name, spoken, f"last at {last}" if last else "",
                                       f"{read} tokens read and {written} written in 24 hours")))
        detail = " · ".join(filter(None, (f"{count} cycle{'s' if count != 1 else ''} in 24 h" if count else "",
                                          f"every {cadence}" if interval is not None else "",
                                          f"last {last}" if last else "")))
        peak = max(hour["input_tokens"] for hour in hourly)
        ticks = join(h('<span>{hour}:00</span>', hour=hour["hour"][-2:]) for hour in hourly[::6])
        windows = join(h('<tr><th scope="row">{span}</th><td>{read}</td><td>{written}</td></tr>',
                         span=span, read=tokens(w["input_tokens"]), written=tokens(w["output_tokens"]))
                       for span, w in zip(("1 h", "24 h", "7 days"), row["windows"]))
        cached = (h('<p class="dim">Read includes cached tokens ({percent}% in 24 h).</p>',
                    percent=round(100 * daily["cached_tokens"] / daily["input_tokens"]))
                  if daily["input_tokens"] else "")
        split = heartbeat.source_line(daily)
        cached = join((cached, h('<p class="dim heartbeat-sources">{line}</p>', line=split) if split else ""))
        plan = ""
        if row.get("plan"):
            plan, plan_label = _heartbeat_plan(row["plan"], now)
            label += f", {plan_label}"
        result.append(h('<div class="heartbeat-entry"><button type="button" class="heartbeat-row" '
                        'data-heartbeat-name="{n}" data-focus="heartbeat-{n}" data-last-cycle="{ts}" data-interval="{interval}" '
                        'aria-label="{label}" aria-haspopup="dialog" aria-controls="heartbeat-detail" '
                        'aria-expanded="false" popovertarget="heartbeat-detail">'
                        '{ring}<span class="heartbeat-name">{n}</span><span class="dim">{cadence}</span>'
                        '{mini}<span>↓ {read}</span><span class="dim">↑ {written}</span></button>'
                        '<template><h2>{n}</h2>{detail}<div class="heartbeat-legend"><span>Tokens read / h</span>'
                        '<span class="dim">peak {peak}</span></div>{chart}<div class="heartbeat-ticks dim">{ticks}</div>'
                        '<table class="md"><thead><tr><td></td><th scope="col">Read</th><th scope="col">Written</th></tr></thead>'
                        '<tbody>{windows}</tbody></table>{cached}{plan}</template></div>',
                        n=name, ts=row["last_cycle"] or "", interval=interval if interval is not None else "",
                        label=label, ring=ring, cadence=cadence, mini=_heartbeat_chart(hourly, peak, 16),
                        read=read, written=written, detail=h('<p class="dim">{detail}</p>', detail=detail) if detail else "",
                        peak=tokens(peak, decimal_below=1000), chart=_heartbeat_chart(hourly, peak, 52),
                        ticks=ticks, windows=windows,
                        cached=cached, plan=plan))
    return join(result)


def nav(names: list[str], current: str = "overview", thread: str = "") -> Html:
    """The left nav: the rail (refreshed live: the chats, then MANAGE), then unpairing. `thread`: the thread the page
    is on (an id, "from", or "current" for the plain chat page), lit in the rail."""
    from .web_actions import post_attrs
    cur = "/overview" if current == "overview" else current
    return h('<nav><a class="brand" href="/">SHAFT</a><button type="button" class="small closenav" data-toggle-nav '
             'aria-label="Close the chats">{x}</button><div class="rail" data-poll="/fragment/rail?c={c}{t}" data-every="3000" '
             'data-now="1" data-hidden="1">{rail}</div>'
             '<div class="heartbeat" data-poll="/fragment/heartbeat" data-every="60000" data-now="1" data-visible="1"></div>'
             '<div id="heartbeat-detail" popover="auto" role="dialog" tabindex="-1"></div>'
             '<button type="button" class="whatsnew" data-changelog data-focus="whatsnew" aria-haspopup="dialog">What&#39;s new</button>'
             '<form class="unpair" data-post="/unpair" data-after="reload" data-confirm="Unpair this browser? You will '
             'need a new link from `shaft web pair` to use it again."{a}><button type="submit">Unpair this browser'
             '</button></form></nav>', c=cur, rail=rail(names, cur, thread=thread), a=post_attrs("this page"),
             t=f"&t={quote(thread, safe='')}" if thread else "",
             x=icon("close"))


def changelog_body(data: dict) -> Html:
    from .web_md import render
    sections = []
    if data["since"]:
        sections.append(h('<section><h2>Since the last release</h2><ul>{items}</ul></section>',
                          items=join(h('<li>{s}</li>', s=s) for s in data["since"])))
    for release in data["releases"]:
        sections.append(h('<section><h2>{tag} {running}</h2><p class="dim">{date}</p>{title}{body}</section>',
                          tag=release["tag"], date=release["date"], body=render(release["body"]),
                          title=h('<p><strong>{t}</strong></p>', t=release["title"][:1].upper() + release["title"][1:])
                          if release.get("title") else "",
                          running="(running web)" if release["running"] else ""))
    return join(sections) if sections else h('<p class="dim">No release notes available.</p>')


def pagebar(title: str, current: str = "") -> Html:
    """A page's bar on a phone (CSS shows it there only): ‹ Chat, its title, ☰. The installed app has no browser Back,
    and the rail filled half the screen above every page (iPhone review I5). An instance's page goes back to its chat."""
    import urllib.parse
    back = f"/i/{urllib.parse.quote(current[2:], safe='')}/chat" if current.startswith("i:") else "/"
    return h('<div class="pagebar"><a class="iconbtn back" href="{b}" aria-label="Back to the chat">{bi}<span>Chat</span>'
             '</a><b class="pbtitle">{t}</b><button type="button" class="navbtn iconbtn" data-toggle-nav '
             'aria-label="Chats and pages" aria-expanded="false">{si}</button></div>',
             b=back, bi=icon("back"), t=title, si=icon("sidebar"))


def message_page(title: str, text: str, detail: str = "") -> Html:
    """A page for a refusal or a notice: what happened, and what to do about it."""
    extra = h('<p class="dim">{d}</p>', d=detail) if detail else Html("")
    return page(title, h('<section class="notice"><h1>{t}</h1><p>{text}</p>{extra}'
                         '<p><a href="/">Back to app</a></p></section>',
                         t=title, text=text, extra=extra))


# -- the app's shell: served before pairing, nothing private in it -----------------------------------
def manifest() -> str:
    """The web app manifest: what Add to Home Screen installs. start_url / reopens the last chat (its cookie)."""
    import json
    icon = lambda name, size, purpose="any": {"src": f"/static/{name}?v={STATIC_VERSION}", "sizes": f"{size}x{size}",
                                              "type": "image/png", "purpose": purpose}
    return json.dumps({
        "id": "/", "start_url": "/", "scope": "/", "display": "standalone", "name": APP_NAME,
        "short_name": APP_NAME, "description": "Chat with and run SHAFT's instances",
        "background_color": THEME["dark"], "theme_color": THEME["dark"],
        "icons": [icon("icon-192.png", 192), icon("icon-512.png", 512), icon("icon-maskable-512.png", 512, "maskable"),
                  icon("icon-180.png", 180)]}, indent=1)


SW = """// SHAFT's service worker, written by web_pages.service_worker() for static version @V@.
// It keeps only what never changes under a URL — the versioned static files — and an offline page. Every page,
// fragment, file and POST goes to the server as it always did: nothing private is ever cached.
const VERSION = "@V@";
const CACHE = "shaft-" + VERSION;
const SHELL = ["/offline", "/static/web.css?v=@V@", "/static/web.js?v=@V@", "/static/comments.js?v=@V@",
               "/static/favicon.svg?v=@V@",
               "/static/icon-192.png?v=@V@"];

self.addEventListener("install", (ev) => {
  ev.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (ev) => {           // an older version's cache goes; this one serves at once
  ev.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith("shaft-") && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (ev) => {
  const req = ev.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/launch/")) return;   // iOS fetches startup images at install; never put them in CacheStorage
  if (req.mode === "navigate") {                     // the server, always; when it cannot be reached, say so
    ev.respondWith(fetch(req).then((r) => {
      if (r.status >= 502 && r.status <= 504) return caches.match("/offline");
      return r;
    }).catch(() => caches.match("/offline")));
    return;
  }
  if (url.pathname.startsWith("/static/") && url.searchParams.get("v") === VERSION) {
    ev.respondWith(caches.match(req).then((hit) => hit || fetch(req).then((r) => {
      if (r.ok) { const copy = r.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); }
      return r;
    })));
  }
});

// A push carries nothing: what to say is fetched from SHAFT over the tailnet, with this device's own
// cookie, so the push service never sees it — every event waiting for this device (a reply, a message an instance sent
// you), each its own notification. iOS requires every push to show one: one always shows.
self.addEventListener("push", (ev) => {
  ev.waitUntil((async () => {
    let shown = [{ title: "SHAFT", body: "Something new", url: "/", tag: "shaft" }];
    // A stalled tailnet must not consume the push lifetime before iOS gets its required notification.
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 4000);
    try {
      const r = await fetch("/push/latest", { credentials: "same-origin", cache: "no-store", signal: ctl.signal });
      const got = r.ok ? ((await r.json()).events || []) : [];
      if (got.length) shown = got;
    } catch (e) { /* off the tailnet, or timed out: the plain notification */ }
    finally { clearTimeout(timer); }
    if (self.navigator.setAppBadge) self.navigator.setAppBadge().catch(() => {});
    for (const n of shown) {
      await self.registration.showNotification(n.title, {
        body: n.body, tag: n.tag, data: { url: n.url }, icon: "/static/icon-192.png?v=@V@" });
    }
  })());
});

// Open the chat that replied, in the app if it is open. A window already on that chat is only brought forward: going
// to it again reloaded it and dropped the files attached in its composer. navigate() refuses a window this worker
// does not control, and focus() can refuse too: then the next window, or a new one (review 2026-10-24, W6).
self.addEventListener("notificationclick", (ev) => {
  ev.notification.close();
  const url = new URL((ev.notification.data || {}).url || "/", self.location.origin);
  ev.waitUntil((async () => {
    const list = (await self.clients.matchAll({ type: "window", includeUncontrolled: true })).filter((c) => "focus" in c);
    const there = list.find((c) => {
      const current = new URL(c.url);
      // Archives share the chat's path: bring one forward only after navigating to the current chat.
      return current.pathname === url.pathname && !current.searchParams.has("id");
    });
    if (there) {
      try { return await there.focus(); } catch (e) { /* refused: open it instead */ }
      return self.clients.openWindow(url.href);
    }
    for (const c of list) {
      if (!c.navigate) continue;
      try {
        const went = await c.navigate(url.href);
        if (went) return await went.focus();
      } catch (e) { /* not controlled by this worker, or refused: try the next, then a new window */ }
    }
    return self.clients.openWindow(url.href);
  })());
});

// The browser renewed this device's subscription by itself (its push service rotated it): SHAFT is given the new one,
// or every push would go to the endpoint that died (review 2026-10-24, W5). WebKit does not fire this event
// (https://bugs.webkit.org/show_bug.cgi?id=294421): on an iPhone the page's own check on each visit (web.js
// pushState) is the one that renews. A refused step throws, so the failure is the worker's, not a silent nothing.
self.addEventListener("pushsubscriptionchange", (ev) => {
  ev.waitUntil((async () => {
    let sub = ev.newSubscription;
    if (!sub) {
      const r = await fetch("/push/key", { credentials: "same-origin", cache: "no-store" });
      if (!r.ok) throw new Error(`push key: HTTP ${r.status}`);
      const { key } = await r.json();
      const raw = atob(key.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((key.length + 3) % 4));
      sub = await self.registration.pushManager.subscribe({ userVisibleOnly: true,
        applicationServerKey: Uint8Array.from(raw, (c) => c.charCodeAt(0)) });
    }
    const t = await fetch("/push/token", { credentials: "same-origin", cache: "no-store" });
    if (!t.ok) throw new Error(`push token: HTTP ${t.status}`);
    const { csrf } = await t.json();
    const s = await fetch("/push/subscribe", { method: "POST", credentials: "same-origin", body: JSON.stringify(sub),
      headers: { "X-CSRF-Token": csrf, "Content-Type": "application/json" } });
    if (!s.ok) throw new Error(`push subscribe: HTTP ${s.status}`);
  })());
});
"""


def service_worker() -> str:
    return SW.replace("@V@", STATIC_VERSION)


def offline_page() -> Html:
    """Shown by the service worker when the server cannot be reached (the app opened with the Mac asleep, or the
    phone off the tailnet): a standalone app has no address bar or reload of its own."""
    return page("Not reachable", h(
        '<section class="notice"><h1>SHAFT is not reachable</h1>'
        '<p>The phone cannot reach the Mac running SHAFT. Check that Tailscale is connected on this phone and that the '
        'Mac is awake.</p><p><a class="button" href="/">Try again</a></p></section>'))


def unpaired_page(expired: bool = False) -> Html:
    """Not paired: how to pair this browser — or this Home Screen app, which has cookies of its own and no address
    bar to open a pairing link in: the link is pasted here instead."""
    return page("Link expired" if expired else "Pair this app", h(
        '<section class="notice"><h1>{title}</h1>{reason}'
        '<p>In your terminal run <code>shaft web pair --name &lt;this device&gt;</code> (phone-app, ipad-app…), copy '
        'the link it prints, and paste it here. It works once, for 10 minutes.</p>'
        # text, not url: the server takes the bare token too (_token_from_link); type=url refused it (iPad review P13)
        '<form method="post" action="/pair" class="pairform"><input name="link" type="text" inputmode="url" required '
        'autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="https://…/pair?t=…" '
        'aria-label="Pairing link"><button type="submit">Pair</button></form>'
        '<p class="dim">In a browser you can also just open the link.</p>'
        '<p><a href="/">Back to app</a></p></section>',
        title="Link expired" if expired else "This app or browser is not paired",
        reason=Html('<p>This pairing link is unknown, used or expired. Paste a new link below.</p>') if expired else Html("")))


def pair_page(token: str, device: str) -> Html:
    """Opening the link only shows this; pairing is the POST, so a link preview or prefetch cannot spend it."""
    return page("Pair this browser", h(
        '<section class="notice"><h1>Pair this browser</h1>'
        '<p>This link pairs the browser you opened it in as <b>{device}</b>. After pairing, this browser can manage '
        'every instance: their config, grants and services.</p>'
        '<form method="post" action="/pair"><input type="hidden" name="t" value="{token}">'
        '<button type="submit">Pair this browser</button></form>'
        '<p><a href="/">Back to app</a></p></section>', device=device, token=token))


# -- overview: the TUI's tab 1 (top.render_main), from the same snapshot (dashboard.snapshot + panel.extras) ---------
STATE_CLASS = {"idle": "idle", "in a cycle": "cycle", "sleeping": "sleep", "talking": "talk",
               "answering (API)": "talk", "writing up a conversation": "writeup", "being updated": "update"}


def state_class(state: str) -> str:
    return "paused" if "paused" in state else STATE_CLASS.get(state, "other")


def _k(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 1000 else str(n)


def _ago(ts: str, now: float | None = None) -> str:
    try:
        s = (now or time.time()) - time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S"))
    except (TypeError, ValueError):
        return "?"
    return "just now" if s < 60 else f"{s / 60:.0f} min ago" if s < 3600 else f"{s / 3600:.1f} h ago"


def _recap(r: dict | None) -> Html | None:
    r = r or {}
    if not (r.get("text") or r.get("error") or r.get("running")):
        return None
    parts = []
    if r.get("text"):
        parts.append(h('{t} <span class="dim">· {at} ({ago})</span>', t=r["text"], at=r["ts"][11:16], ago=_ago(r["ts"])))
    if r.get("running"):
        parts.append(Html('<span class="dim"><i>writing a recap…</i></span>'))
    elif r.get("error") and r.get("error_ts", "") >= r.get("ts", ""):
        parts.append(h('<span class="bad">recap failed {at}: {e}</span>', at=r["error_ts"][11:16], e=r["error"][:160]))
    return join(parts, " · ")


def _row(label: str, value, cls: str = "") -> Html:
    return h('<div class="row"><span class="label">{label}</span><span class="{cls}">{value}</span></div>',
             label=label, value=value, cls=cls)


def instance_card(i: dict) -> Html:
    state = [esc(i["state"])]
    if i.get("since"):
        state.append(h('<span class="dim"> since {s}</span>', s=i["since"]))
    if i.get("conversations") and "talk" not in i["state"] and "conversation" not in i["state"]:
        state.append(h('<span class="talk-text"> · {n} conversation(s) open</span>', n=i["conversations"]))
    rows = [_row("state", join(state)), _row("now", i.get("doing") or "—", "" if i.get("doing") else "dim")]
    if i.get("goal"):
        rows.append(_row("goal", i["goal"]))
    if (line := _recap(i.get("recap"))) is not None:
        rows.append(_row("recap", line))
    worth = f"value {i['value']:.1f}/5, " if i.get("value") is not None else ""
    rate = (f" · judged {i['judged']} ({worth}achieved {i['achieved']:.1f}/5, success {i['success']:.0%} of the last 10)"
            if i.get("achieved") is not None else
            f" · judged {i['judged']} ({i['success']:.0%} of the last 10)" if i.get("success") is not None else "")
    cost = f" · ${i['usd_today']:.2f}" if i.get("usd_today") else ""
    rows.append(_row("day", f"{i['calls_today']} model calls · {_k(i['tokens_today'])} tokens{cost}{rate}", "dim"))
    sched = (f"wakes every {i['every']} · next {i['next_wake']}" if i["every"] != "no wakes" else
             "no timed wakes")
    off = f" · off: {', '.join(i['tools_off'])}" if i.get("tools_off") else ""
    rows.append(_row("plan", f"{sched}{off}", "dim"))
    if i.get("wake_skipped"):
        rows.append(_row("skipped", i["wake_skipped"], "dim"))
    if i.get("trial"):
        rows.append(_row("trial", i["trial"], "trial-text"))
    from .web_actions import instance_buttons
    return h('<article class="card st-{cls}" id="inst-{name}"><header><a href="/i/{name}"><b>{name}</b></a> '
             '<span class="dim">· {model}</span></header>{rows}<footer>{buttons}'
             '<a class="msglink" href="/i/{name}#write">Message…</a></footer></article>',
             cls=state_class(i["state"]), name=i["name"], model=i["model"], rows=join(rows),
             buttons=instance_buttons(i, kill=False))


def _when(m: dict) -> str:
    return m["ts"][5:16].replace("T", " ")


def _first_line(text: str) -> str:
    """A message's first line as its page shows it: the text, not its Markdown."""
    from .web_md import first_line
    return first_line(text)


def message_line(m: dict) -> Html:
    kind = (h('<span class="kind">{k}</span> ', k=m["kind"]) if m.get("kind") not in (None, "", "note", "message")
            else Html(""))
    pending = Html('<span class="pending" title="still in the inbox">● </span>') if not m.get("read") else Html("")
    return h('<li><span class="dim">{when}</span> <b>{who}</b> {pending}{kind}<span class="ellipsis">{first}</span></li>',
             when=_when(m), who=f"{m['from']} → {m['to']}", pending=pending, kind=kind,
             first=_first_line(m.get("text", "")))


# `shaft new <name>` is the verb (cmd_new, docs/cli.md). The README section that walks through it, including
# `bin/shaft new` from a fresh clone, is the quickstart (docs/local-model.md links this same anchor).
_README_QUICKSTART = "https://github.com/dgrassi1984/shaft#quickstart-cloud-only"


def _alerts(alerts: list[dict]) -> Html:
    """Five alerts on view. Past that, "Show all N alerts" lists every one; data-key keeps it open across the
    overview's refresh (web.js poll). Each alert dismisses on its own, beside the batch buttons."""
    if not alerts:
        return Html("")
    from .web_actions import alert_buttons, alert_line
    shown = join(alert_line(a) for a in alerts[:5])
    more = Html("")
    if len(alerts) > 5:
        more = h('<details data-key="all-alerts"><summary>Show all {n} alerts</summary><ul>{a}</ul></details>',
                 n=len(alerts), a=join(alert_line(a) for a in alerts))
    return h('<div class="alerts"><ul>{a}</ul>{more}{b}</div>', a=shown, more=more, b=alert_buttons(alerts))


def _no_instances() -> Html:
    """A fresh install opens here (/ redirects to /overview) with an empty Chats group and no cards."""
    return h('<section class="panel"><h2>No instances yet</h2>'
             '<p>Instances are created from the terminal:</p><p><code>{cmd}</code></p>'
             '<p>The <a href="{url}" rel="noopener noreferrer" target="_blank">README quickstart</a> explains it.'
             '</p></section>', cmd="shaft new <name>", url=_README_QUICKSTART)


def overview(snap: dict) -> Html:
    """The live part of the overview page (polled as /fragment/overview)."""
    services = join(h('<span class="svc {cls}">{dot} {name}{detail}</span>',
                      cls="up" if s["running"] else "idle" if s.get("idle") else "down",
                      dot="●" if s["running"] else "○", name=s["name"],
                      detail=h(' <span class="dim">{d}</span>', d=s["detail"]) if s.get("detail") else Html(""))
                    for s in snap["services"])
    spend = (h(' · <b>${s}</b> spent today', s=f"{snap['spend']:.2f}") if snap.get("spend") is not None
             else Html(""))
    ms = snap.get("messages") or []
    pending = sum(not m.get("read") for m in ms)
    msg_title = f"messages · {len(ms)}" + (f" · {pending} pending in an inbox" if pending else "")
    msgs = join(message_line(m) for m in ms[-5:]) if ms else Html('<li class="dim">—</li>')
    events = (join(h('<li class="{tone}">{line}</li>', tone=event_tone(e), line=e.split(" cycle_timeout_s=")[0][:200])
                   for e in snap["events"]) if snap["events"] else Html('<li class="dim">—</li>'))
    from .web_actions import button
    recap = button("recap", "Recap every instance", "write every instance's one-line recap now? A small model call "
                   "each (SHAFT_RECAP_MODEL), counted under recaps in Costs.", cls="small")
    cards = (h('<div class="cards">{c}</div>', c=join(instance_card(i) for i in snap["instances"]))
             if snap["instances"] else _no_instances())
    return h('<div class="topline"><span class="dim">{at}</span>{spend}<div class="services">{services}</div>{recap}'
             '</div>{alerts}{cards}'
             '<section class="panel"><h2>{msg_title}</h2><ul class="lines">{msgs}</ul></section>'
             '<section class="panel"><h2>events</h2><ul class="lines events">{events}</ul></section>',
             at=snap["at"], spend=spend, services=services, recap=recap,
             alerts=_alerts(snap.get("alerts") or []), cards=cards, msg_title=msg_title, msgs=msgs, events=events)


def overview_page(snap: dict, csrf: str) -> Html:
    body = h('<h1 class="sr">Overview</h1><div id="overview" data-poll="/fragment/overview">{live}</div>',
             live=overview(snap))
    return page("Overview", join([pagebar("Overview"), body]), nav([i["name"] for i in snap["instances"]], "overview"),
                csrf)
