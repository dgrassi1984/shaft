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


class GmailDrafts:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.fail_send = None          # an HTTP status, or an exception raised after the message went out
        self.writes = []

    # -- the mailbox ---------------------------------------------------------------------------------------------
    def box(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {"drafts": {}, "sent": [], "n": 0}

    def save(self, box: dict) -> None:
        self.path.write_text(json.dumps(box))

    def put(self, raw: bytes, did: str = "", thread: str = "") -> dict:
        """A draft written or replaced: every version has its own message ID, as in Gmail."""
        box = self.box()
        box["n"] += 1
        did = did or f"r{box['n']}"
        thread = thread or box["drafts"].get(did, {}).get("thread") or f"{box['n']:06x}"
        box["drafts"][did] = {"id": f"m{box['n']}", "thread": thread, "raw": base64.b64encode(raw).decode()}
        self.save(box)
        return {"id": did, "message": {"id": f"m{box['n']}", "threadId": thread}}

    def raw(self, did: str) -> bytes:
        return base64.b64decode(self.box()["drafts"][did]["raw"])

    def send(self, did: str) -> dict:
        box = self.box()
        d = box["drafts"].pop(did)
        box["n"] += 1
        box["sent"].append({"id": f"m{box['n']}", "thread": d["thread"], "raw": d["raw"], "at": time.time()})
        self.save(box)
        return {"id": f"m{box['n']}", "threadId": d["thread"], "labelIds": ["SENT"]}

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
            body = json.loads(req.data)
            assert set(body) == {"id"}, body
            if body["id"] not in box["drafts"]:
                raise self.error(req, 404, "Requested entity was not found.")
            if isinstance(self.fail_send, int):
                raise self.error(req, self.fail_send, "Invalid To header")
            answer = self.send(body["id"])
            if self.fail_send:
                raise self.fail_send
            return self.answer(answer)
        if m := re.fullmatch(r"drafts/([\w-]+)", path):
            if m[1] not in box["drafts"]:
                raise self.error(req, 404, "Requested entity was not found.")
            if method == "GET":
                d = box["drafts"][m[1]]
                full = urllib.parse.parse_qs(url.query)["format"] == ["raw"]
                return self.answer({"id": m[1], "message": {"id": d["id"], "threadId": d["thread"], **(
                    {"raw": base64.urlsafe_b64encode(base64.b64decode(d["raw"])).decode()} if full else {})}})
        if path.startswith("drafts") and method in ("POST", "PUT"):
            head, rest = req.data.split(b"message/rfc822\r\n\r\n", 1)
            raw = rest[:rest.rindex(b"\r\n--shaft-")]
            thread = re.search(rb'"threadId": "(\w+)"', head)
            return self.answer(self.put(raw, m[1] if m else "", thread[1].decode() if thread else ""))
        if m := re.fullmatch(r"threads/(\w+)", path):
            rows = [{"id": s["id"], "labelIds": ["SENT"], "internalDate": str(int(s["at"] * 1000))}
                    for s in box["sent"] if s["thread"] == m[1]]
            if not rows:
                raise self.error(req, 404, "Requested entity was not found.")
            return self.answer({"messages": rows})
        if method == "POST" and path.endswith("/modify"):
            return self.answer({"id": path.split("/")[1]})
        raise AssertionError(f"{method} {req.full_url}")

    @staticmethod
    def answer(obj):
        return io.BytesIO(json.dumps(obj).encode())

    @staticmethod
    def error(req, status, detail):
        return urllib.error.HTTPError(req.full_url, status, detail, {},
                                      io.BytesIO(json.dumps({"error": {"code": status, "message": detail}}).encode()))
