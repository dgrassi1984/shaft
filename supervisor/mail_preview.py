"""Resolve a Gmail chat link against an instance's current mail grants."""
from __future__ import annotations

import base64
import binascii
import html
import re
from dataclasses import dataclass
from email.utils import getaddresses
from urllib.parse import parse_qs, unquote, urlsplit

from . import core, google, mail, mail_html

URL_CHARS = 2048
ANSWER_BYTES = 2 * 1024 ** 2
MESSAGE_COUNT = 30
FETCHES = 50                                     # inline images and body parts Gmail keeps apart: one request each
_GOOGLE_FAILURES = (google.AccountError, google.ApiError, ValueError, *core.NETWORK_ERRORS)


class BadLink(ValueError):
    """The URL does not identify a Gmail message or thread."""


class NotGranted(PermissionError):
    """The instance has no grant for the requested account."""


def parse_link(url: str) -> tuple[str, str]:
    """The optional account address and the message or thread ID."""
    bad = BadLink("Expected a Gmail message or thread link.")
    if not isinstance(url, str) or not 1 <= len(url) <= URL_CHARS or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        raise bad
    try:
        parts = urlsplit(url)
        path = re.fullmatch(r"/mail(?:/u/([^/]+))?/?", parts.path)
        query = {}
        for key, values in parse_qs(parts.query, keep_blank_values=True, errors="strict").items():
            query.setdefault(key.lower(), []).extend(values)
        addresses = query.get("authuser", [])
        slot = unquote(path[1] or "", errors="strict") if path else ""
        fragment = unquote(parts.fragment, errors="strict").lower().split("/")
    except ValueError:
        raise bad from None
    if (parts.scheme != "https" or parts.netloc.lower() != "mail.google.com" or not path or
            len(addresses) > 1 or "compose" in query or "cm" in map(str.lower, query.get("view", [])) or
            len(fragment) < 2 or fragment[0] in {"", "drafts", "compose"} or (fragment[0] == "search" and len(fragment) < 3) or
            not mail.THREAD_RE.fullmatch(fragment[-1])):
        raise bad
    if re.fullmatch(r"[0-9]+", slot):
        slot = ""
    if addresses and slot and addresses[0].casefold() != slot.casefold():
        raise bad
    address = addresses[0] if addresses else slot
    if (address or addresses) and not re.fullmatch(r"[^@/\s\x00-\x1f\x7f]+@[^@/\s\x00-\x1f\x7f]+", address):
        raise bad
    return address.casefold(), fragment[-1]


def _thread(acct: google.Account, labels: set[str], key: str) -> tuple[str, list[dict]]:
    try:
        return key, mail.get_thread(acct, labels, key)
    except mail.NotVisible as e:
        if not e._thread_missing:
            raise
    try:
        tid = mail._get(acct, f"messages/{key}", format="minimal").get("threadId")
    except google.ApiError as e:
        if e.status in (400, 404):
            raise mail.NotVisible() from None
        raise
    if not isinstance(tid, str) or not mail.THREAD_RE.fullmatch(tid) or tid == key:
        raise mail.NotVisible()
    messages = mail.get_thread(acct, labels, tid)
    if not any(msg["id"] == key for msg in messages):
        raise mail.NotVisible()
    return tid, messages


def _sender(msg: dict) -> dict:
    senders = getaddresses([mail.header(msg, "From")])
    name, address = senders[0] if senders else ("", "")
    return {"name": name, "address": address}


def _inline_parts(parts: list[dict]) -> dict[str, dict]:
    out = {}
    for part in parts:
        if part.get("mimeType") not in mail_html.IMAGE_TYPES or not mail._has_part_data(part):
            continue
        headers = {h["name"].lower(): h["value"] for h in part.get("headers") or []}
        if headers.get("content-disposition", "").lower().split(";", 1)[0].strip() == "attachment":
            continue
        if cid := headers.get("content-id", "").strip().strip("<>"):
            out.setdefault(cid, part)
    return out


@dataclass
class _Budget:
    """What one answer may still take for the parts inside its messages."""
    bytes: int = ANSWER_BYTES
    fetches: int = FETCHES

    def read(self, acct: google.Account, msg: dict, part: dict) -> bytes | None:
        """The part's bytes; None once the requests are spent."""
        body = part.get("body") or {}
        if body.get("attachmentId") and not body.get("data"):
            if self.fetches <= 0:
                return None
            self.fetches -= 1
        return mail._part_bytes(acct, msg, part)


def _body(acct: google.Account, msg: dict, limit: int, budget: _Budget) -> dict:
    parts = list(mail._parts(msg.get("payload") or {}))
    candidates = [p for p in parts if not p.get("filename")]
    bodies = [p for p in candidates if p.get("mimeType") == "text/html" and mail._has_part_data(p)]
    is_html = bool(bodies)
    if not is_html:
        bodies = [p for p in candidates if p.get("mimeType") == "text/plain" and mail._has_part_data(p)]
    cut, texts = False, []
    for part in bodies:                          # Apple Mail splits a text around each attachment: all of it is shown
        body = part.get("body") or {}
        if limit == 0 or (body.get("attachmentId") and not body.get("data")
                          and int(body.get("size") or 0) > mail_html.MESSAGE_BYTES):
            cut = True
            break
        data = budget.read(acct, msg, part)
        if data is None:
            cut = True
            break
        try:
            texts.append(data.decode(mail._charset(part), errors="replace"))
        except (LookupError, UnicodeError):
            texts.append(data.decode("utf-8", errors="replace"))
    text = ("\n" if is_html else "\n\n").join(texts)

    styled = remote = False
    if is_html:
        images = _inline_parts(parts)
        cache: dict[str, tuple[str, int] | None] = {}

        def resolve(cid: str) -> str | None:
            nonlocal cut
            image = images.get(cid)
            if image is None:
                return None
            # A data URL needs four bytes per three image bytes, before the surrounding HTML.
            cap = min(budget.bytes, limit * 3 // 4)
            if cap <= 0 or int((image.get("body") or {}).get("size") or 0) > cap:
                cut = True
                return None
            if cid not in cache:
                try:
                    data = budget.read(acct, msg, image)
                    if data is None:
                        cut, data = True, b""
                except google.ApiError as e:
                    if e.status != 404:
                        raise
                    data = b""
                except binascii.Error:
                    data = b""
                if data and len(data) <= cap:
                    cache[cid] = base64.b64encode(data).decode("ascii"), len(data)
                else:
                    cache[cid] = None
                if len(data) > cap:
                    cut = True
            resolved = cache[cid]
            if resolved is None:
                return None
            encoded, size = resolved
            if size > cap:
                cut = True
                return None
            budget.bytes -= size
            return f"data:{image['mimeType']};base64,{encoded}"

        text, styled, remote, html_cut = mail_html.sanitize(text, resolve, limit=limit)
        cut |= html_cut
        if not mail_html.shows_something(text):      # broken or empty HTML: its plain text, or Gmail's own summary
            plain = {**msg, "payload": {"parts": [p for p in candidates if p.get("mimeType") == "text/plain"]}}
            if limit and (any(mail._has_part_data(p) for p in plain["payload"]["parts"]) or msg.get("snippet")):
                if not any(mail._has_part_data(p) for p in plain["payload"]["parts"]):
                    summary = html.unescape(msg["snippet"]).encode()[:limit].decode(errors="ignore")
                    return {"html": None, "text": summary, "styled": False, "remote_images": False,
                            "cut": True}
                return _body(acct, plain, limit, budget)
    else:
        raw = text[:limit].encode("utf-8", errors="replace")
        cut |= len(text) > limit or len(raw) > limit
        text = raw[:limit].decode("utf-8", errors="ignore")
    return {"html": text if is_html else None, "text": None if is_html else text,
            "styled": styled, "remote_images": remote, "cut": cut}


def _preview(acct: google.Account, address: str, tid: str, msgs: list[dict], key: str, brief: bool) -> dict:
    msgs = sorted(msgs, key=mail._date)
    own = google.operator_addresses() | {address.casefold()}
    senders = {msg["id"]: _sender(msg) for msg in msgs}
    mine = {mid for mid, sender in senders.items() if sender["address"].casefold() in own}
    ids = {msg["id"] for msg in msgs}
    target = (key if key != tid and key in ids else
              next((msg["id"] for msg in reversed(msgs) if msg["id"] not in mine), msgs[-1]["id"]))
    selected = msgs[-MESSAGE_COUNT:]
    if target not in {msg["id"] for msg in selected}:
        selected = [next(msg for msg in msgs if msg["id"] == target), *selected[1:]]
    omitted = len(msgs) - len(selected)
    if brief:
        selected = [msg for msg in selected if msg["id"] == target]

    result = {}
    left, budget = ANSWER_BYTES, _Budget()
    # Allocate body space to the target first, then to the newest messages. Return them oldest first.
    for msg in sorted(reversed(selected), key=lambda msg: msg["id"] != target):
        mid = msg["id"]
        fields = {"html": None, "text": None, "styled": False, "remote_images": False, "cut": False}
        if not brief:
            fields = _body(acct, msg, min(left, mail_html.MESSAGE_BYTES), budget)
            left -= len((fields["html"] or fields["text"] or "").encode("utf-8"))
        result[mid] = {"id": mid, "from": senders[mid], "to": mail.header(msg, "To"), "cc": mail.header(msg, "Cc"),
                       "date": mail._date(msg).astimezone().isoformat(timespec="seconds"), "mine": mid in mine,
                       "snippet": html.unescape(msg.get("snippet") or ""), **fields,
                       "attachments": [{k: a[k] for k in ("name", "type", "size")} for a in mail.attachments(msg)]}
    return {"account": acct.alias, "address": address, "thread": tid, "url": mail.gmail_link(address, tid),
            "subject": mail.header(msgs[0], "Subject"), "target": target, "omitted": omitted,
            "messages": [result[msg["id"]] for msg in selected]}


def preview(name: str, url: str, brief: bool = False) -> dict:
    address, key = parse_link(url)
    grants = {}
    for grant in core.mail_grants(name):
        grants.setdefault(grant["account"], set()).add(grant["label"])
    if address:
        grants = {alias: labels for alias, labels in grants.items()
                  if str((google.account(alias) or {}).get("address") or "").casefold() == address}
    if not grants:
        raise NotGranted("This instance has no mail grant for that account.")

    secrets = core.secrets_env()
    errors = []
    for alias, labels in grants.items():
        try:
            acct = google.Account(alias, secrets).require(google.GMAIL)
            account_address = acct.address
            if address and account_address.casefold() != address:
                continue
            if mail.ALL in labels:
                ids = {mail.ALL}
            else:
                ids = set()
                known = mail.labels(acct)
                for label in labels:
                    try:
                        ids.add(mail.label_id(acct, label, known))
                    except google.AccountError:
                        continue  # The granted name was renamed or deleted.
            if ids:
                tid, msgs = _thread(acct, ids, key)
                return _preview(acct, account_address, tid, msgs, key, brief)
        except mail.NotVisible:
            continue
        except _GOOGLE_FAILURES as e:
            errors.append(e)
    if errors:
        raise next((e for e in errors if isinstance(e, google.AccountError)), errors[0])
    raise mail.NotVisible()
