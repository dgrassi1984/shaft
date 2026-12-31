"""Gmail's drafts as mail_card.py uses them, behind google.urlopen: for the tests and for the app's fixture server.
Nothing here opens a connection. The mailbox is one JSON file, so the fixture's `act` command, another process, can edit
or send a draft "in Gmail" while the server runs."""
import base64
import io
import json
import re
import time
import urllib.error
import urllib.parse
from email import policy
from email.parser import BytesParser
from pathlib import Path

from supervisor import google


def full_message(message):
    """Gmail's full format: MIME structure and attachment IDs instead of raw MIME bytes."""
    msg = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(
        message["raw"] + "=" * (-len(message["raw"]) % 4)))

    def payload(part):
        body = {}
        if not part.is_multipart():
            data = part.get_payload(decode=True) or b""
            body = {"size": len(data)}
            if part.get_filename():
                body["attachmentId"] = "file"
            else:
                body["data"] = base64.urlsafe_b64encode(data).decode()
        return {"mimeType": part.get_content_type(), "filename": part.get_filename() or "",
                "headers": [{"name": k, "value": str(v)} for k, v in part.items()], "body": body,
                "parts": [payload(p) for p in part.iter_parts()] if part.is_multipart() else []}

    plain = msg.get_body(("plain",))
    return {**{k: v for k, v in message.items() if k != "raw"},
            "payload": payload(msg), "snippet": plain.get_content()[:200] if plain else ""}


class GmailDrafts:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.fail_send = None          # an HTTP status, or an exception raised after the message went out
        self.rewrite_sent = None       # transform the raw bytes in the Sent copy
        self.fail_put = None           # an exception raised after the draft was saved
        self.fail_modify = None        # an HTTP status for messages.modify
        self.writes = []

    # -- the mailbox ---------------------------------------------------------------------------------------------
    def box(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {"drafts": {}, "sent": [], "threads": {}, "n": 0}

    def save(self, box: dict) -> None:
        self.path.write_text(json.dumps(box))

    def put(self, raw: bytes, did: str = "", thread: str | None = None) -> dict:
        """A draft written or replaced: every version has its own message ID, as in Gmail."""
        box = self.box()
        box["n"] += 1
        did = did or f"r{box['n']}"
        thread = (box["drafts"].get(did, {}).get("thread") if thread is None else thread) or f"{box['n']:06x}"
        box["drafts"][did] = {"id": f"m{box['n']}", "thread": thread, "raw": base64.b64encode(raw).decode(),
                              "labelIds": ["DRAFT"], "at": time.time()}
        self.save(box)
        return {"id": did, "message": {"id": f"m{box['n']}", "threadId": thread}}

    def label(self, did: str, *label_ids: str) -> None:
        """Add label IDs onto an existing draft, as Gmail's UI or a rule would."""
        box = self.box()
        d = box["drafts"][did]
        d["labelIds"] = sorted(set(d.get("labelIds", [])) | set(label_ids))
        self.save(box)

    def thread(self, tid: str, raw: bytes, label_ids: list[str] | None = None) -> None:
        """Add a received message to thread `tid`, so mail_draft(reply_to=...) can reply to it."""
        box = self.box()
        box["n"] += 1
        box.setdefault("threads", {}).setdefault(tid, []).append({
            "id": f"m{box['n']}", "threadId": tid, "labelIds": list(label_ids or ["INBOX", "Label_1"]),
            "internalDate": str(int(time.time() * 1000)), "raw": base64.b64encode(raw).decode()})
        self.save(box)

    def raw(self, did: str) -> bytes:
        return base64.b64decode(self.box()["drafts"][did]["raw"])

    def send(self, did: str, raw: bytes | None = None, thread: str | None = None) -> dict:
        """Sent in Gmail as it is, or by the API with the message it was given."""
        box = self.box()
        d = box["drafts"].pop(did)
        box["n"] += 1
        tid = (d["thread"] if thread is None else thread) or f"{box['n']:06x}"
        raw = base64.b64decode(d["raw"]) if raw is None else raw
        if self.rewrite_sent is not None:
            raw = self.rewrite_sent(raw)
        box["sent"].append({"id": f"m{box['n']}", "thread": tid,
                            "raw": base64.b64encode(raw).decode(), "at": time.time()})
        self.save(box)
        return {"id": f"m{box['n']}", "threadId": tid, "labelIds": ["SENT"]}

    def delete(self, did: str) -> None:
        box = self.box()
        del box["drafts"][did]
        self.save(box)

    def sent(self) -> list:
        """The messages that went out, parsed."""
        return [BytesParser(policy=policy.default).parsebytes(base64.b64decode(m["raw"])) for m in self.box()["sent"]]

    # -- the API -------------------------------------------------------------------------------------------------
    def __call__(self, req, timeout=0):
        url = urllib.parse.urlsplit(req.full_url)
        method, path = req.get_method(), url.path.removeprefix("/upload").removeprefix("/gmail/v1/users/me/")
        if req.full_url == google.TOKEN_URL:
            return self.answer({"access_token": "at", "expires_in": 3600})
        assert url.netloc == "gmail.googleapis.com", req.full_url
        if method != "GET":
            self.writes.append(f"{method} {path}")
        box = self.box()
        if (method, path) == ("POST", "drafts/send"):
            assert "/upload/" in req.full_url, "the message goes with the send"
            head, raw = self.parts(req.data)
            body = json.loads(head.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0])
            if body["id"] not in box["drafts"]:
                raise self.error(req, 404, "Requested entity was not found.")
            if isinstance(self.fail_send, int):
                raise self.error(req, self.fail_send, "Invalid To header")
            answer = self.send(body["id"], raw, (body.get("message") or {}).get("threadId", ""))
            if self.fail_send:
                raise self.fail_send
            return self.answer(answer)
        if (method, path) == ("GET", "labels"):
            return self.answer({"labels": [{"id": "Label_1", "name": "AssistantAccess"}]})
        if (method, path) == ("GET", "drafts"):
            return self.answer({"drafts": [{"id": did} for did in sorted(
                box["drafts"], key=lambda d: box["drafts"][d].get("at", 0), reverse=True)]})
        if method == "GET" and (m := re.fullmatch(r"threads/([\w-]+)", path)):
            msgs = box.get("threads", {}).get(m[1])
            if not msgs:
                raise self.error(req, 404, "Requested entity was not found.")
            form = urllib.parse.parse_qs(url.query).get("format", ["full"])[0]
            out = []
            for msg in msgs:
                row = {"id": msg["id"], "threadId": msg["threadId"], "labelIds": msg.get("labelIds", []),
                       "internalDate": msg.get("internalDate", "0")}
                if form == "full":
                    row["raw"] = base64.urlsafe_b64encode(base64.b64decode(msg["raw"])).decode()
                    row = full_message(row)
                out.append(row)
            return self.answer({"id": m[1], "messages": out})
        if m := re.fullmatch(r"drafts/([\w-]+)", path):
            if m[1] not in box["drafts"]:
                raise self.error(req, 404, "Requested entity was not found.")
            if method == "GET":
                d = box["drafts"][m[1]]
                form = urllib.parse.parse_qs(url.query)["format"][0]
                message = {"id": d["id"], "threadId": d["thread"], "labelIds": d.get("labelIds", []),
                           "internalDate": str(int(d.get("at", 0) * 1000))}
                if form in ("raw", "full"):
                    message["raw"] = base64.urlsafe_b64encode(base64.b64decode(d["raw"])).decode()
                return self.answer({"id": m[1], "message": full_message(message) if form == "full" else message})
        if path.startswith("drafts") and method in ("POST", "PUT"):
            head, raw = self.parts(req.data)
            body = json.loads(head.split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)[0])
            answer = self.put(raw, m[1] if m else "", (body.get("message") or {}).get("threadId", ""))
            if method == "PUT" and self.fail_put:
                raise self.fail_put
            return self.answer(answer)
        if (method, path) == ("GET", "messages"):
            return self.answer({"messages": [{"id": s["id"]} for s in reversed(box["sent"])]})
        if method == "GET" and (m := re.fullmatch(r"messages/(\w+)", path)):
            s = next(s for s in box["sent"] if s["id"] == m[1])
            raw = base64.b64decode(s["raw"])
            if urllib.parse.parse_qs(url.query)["format"] == ["raw"]:
                return self.answer({"id": s["id"], "raw": base64.urlsafe_b64encode(raw).decode()})
            msg = BytesParser(policy=policy.default).parsebytes(raw)
            return self.answer({"id": s["id"], "labelIds": ["SENT"], "internalDate": str(int(s["at"] * 1000)), "payload": {
                "headers": [{"name": k, "value": str(msg[k])} for k in ("To", "Subject") if msg[k]]}})
        if method == "POST" and path.endswith("/modify"):
            if isinstance(self.fail_modify, int):
                raise self.error(req, self.fail_modify, "Modify failed")
            for d in box["drafts"].values():
                if d["id"] == path.split("/")[1]:
                    changes = json.loads(req.data)
                    d["labelIds"] = sorted((set(d.get("labelIds", [])) | set(changes["addLabelIds"]))
                                           - set(changes["removeLabelIds"]))
                    self.save(box)
            return self.answer({"id": path.split("/")[1]})
        raise AssertionError(f"{method} {req.full_url}")

    @staticmethod
    def parts(data: bytes) -> tuple[bytes, bytes]:
        head, rest = data.split(b"message/rfc822\r\n\r\n", 1)
        return head, rest[:rest.rindex(b"\r\n--shaft-")]

    @staticmethod
    def answer(obj):
        return io.BytesIO(json.dumps(obj).encode())

    @staticmethod
    def error(req, status, detail):
        return urllib.error.HTTPError(req.full_url, status, detail, {},
                                      io.BytesIO(json.dumps({"error": {"code": status, "message": detail}}).encode()))
