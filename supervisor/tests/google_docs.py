"""In-memory Docs and Drive endpoints for the operator's Google Docs tests."""
import io
import json
import re
import urllib.error
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

FILE = "document_001"
TITLE = "Planning document"
MIME = "application/vnd.google-apps.document"
ADDRESS = "operator@example.com"


@dataclass(eq=False)
class Element:
    """One Unicode character or one inline element. Identity survives text edits."""
    char: str
    properties: dict


class Segment(list):
    """Consecutive paragraphs in the body or a single table cell."""

    def text(self):
        return "".join(element.char for element in self)


def segment(*runs):
    elements = Segment()
    for run in runs:
        if isinstance(run, str):
            elements.extend(Element(char, {}) for char in run)
        elif "textRun" in run:
            content = run["textRun"]["content"]
            props = {key: value for key, value in run["textRun"].items() if key != "content"}
            elements.extend(Element(char, {"textRun": props}) for char in content)
        else:
            elements.append(Element("\ufffc", run))
    assert elements and elements[-1].char == "\n"
    return elements


@dataclass
class Table:
    rows: list[list[Segment]]


@dataclass
class Tab:
    id: str
    title: str
    blocks: list[Segment | Table]


def next_index(index, element):
    return index + len(element.char.encode("utf-16-le")) // 2


class FakeDocs:
    """Only the routes and text requests used here. Every batch is atomic.

    A scheduled callback runs once immediately before the indicated batch is
    checked. Use change() for an outside edit that advances the revision.
    """

    def __init__(self, *tabs):
        self.tabs = tabs or (Tab("t.main", "Main", [segment("Opening paragraph.\nKeep this paragraph.\n")]),)
        self.revision = 1
        self.calls = []
        self.batches = []
        self.writes = []
        self.before_batch = {}
        self.lose_reply = False
        self.fail_batch = None
        self.disabled = False
        self.authorized = True
        self.address = ADDRESS

    @property
    def revision_id(self):
        return f"revision-{self.revision}"

    def change(self, target, *runs):
        target[:] = segment(*runs)
        self.revision += 1

    def _layout(self, tab, pending):
        """Generate API blocks and index boundaries from the same structural layout."""
        locations = []

        def paragraphs(original, index):
            elements = pending.get(id(original), original)
            offsets, content, paragraph = {}, [], []
            start = index
            previous = None
            for pos, element in enumerate(elements):
                offsets[index] = pos
                end = next_index(index, element)
                props = element.properties
                if props and "textRun" not in props:
                    fields = props
                else:
                    fields = {"textRun": {**props.get("textRun", {}), "content": element.char}}
                if paragraph and "textRun" in fields and "textRun" in paragraph[-1] and props == previous:
                    paragraph[-1]["textRun"]["content"] += element.char
                    paragraph[-1]["endIndex"] = end
                else:
                    paragraph.append({"startIndex": index, "endIndex": end, **fields})
                previous = props
                index = end
                if element.char == "\n":
                    content.append({"startIndex": start, "endIndex": index, "paragraph": {"elements": paragraph}})
                    start, paragraph = index, []
            offsets[index] = len(elements)
            locations.append((original, offsets))
            return content, index

        index, content = 1, []
        for block in tab.blocks:
            if isinstance(block, Segment):
                blocks, index = paragraphs(block, index)
                content.extend(blocks)
                continue
            start = index
            index += 1
            rows = []
            for row in block.rows:
                row_start = index
                index += 1
                cells = []
                for cell in row:
                    cell_start = index
                    blocks, index = paragraphs(cell, index + 1)
                    cells.append({"startIndex": cell_start, "endIndex": index, "content": blocks})
                rows.append({"startIndex": row_start, "endIndex": index, "tableCells": cells})
            content.append({"startIndex": start, "endIndex": index, "table": {"tableRows": rows}})
        return content, locations

    def document(self):
        return {"documentId": FILE, "title": TITLE, "revisionId": self.revision_id, "tabs": [
            {"tabProperties": {"tabId": tab.id, "title": tab.title},
             "documentTab": {"body": {"content": self._layout(tab, {})[0]}}}
            for tab in self.tabs
        ]}

    def _batch(self, requests):
        pending = {}
        for request in requests:
            if "insertText" in request:
                insert = request["insertText"]
                where = insert["location"]
                start = end = where["index"]
            else:
                insert = None
                where = request["deleteContentRange"]["range"]
                start, end = where["startIndex"], where["endIndex"]
            tab_id = where.get("tabId", self.tabs[0].id)
            tab = next((tab for tab in self.tabs if tab.id == tab_id), None)
            if tab is None or where.get("segmentId"):
                raise ValueError("unknown tab or segment")
            _, locations = self._layout(tab, pending)
            for original, offsets in locations:
                if start in offsets and end in offsets:
                    elements = pending.setdefault(id(original), original[:])
                    first, last = offsets[start], offsets[end]
                    if last >= len(elements) or (not insert and last <= first):
                        raise ValueError("range includes a segment's last newline or is empty")
                    elements[first:last] = [Element(c, {}) for c in insert["text"]] if insert else []
                    break
            else:
                raise ValueError("index out of range, inside a surrogate pair, or across a table boundary")
        for tab in self.tabs:
            for original, _ in self._layout(tab, {})[1]:
                if id(original) in pending:
                    original[:] = pending[id(original)]
        self.revision += 1

    def __call__(self, req, timeout=30):
        url = urlsplit(req.full_url)
        method = req.get_method()
        self.calls.append((method, url.hostname, url.path))
        if (method, url.hostname, url.path) == ("POST", "oauth2.googleapis.com", "/token"):
            return self.answer({"access_token": "fixture-token", "expires_in": 3600})
        if method == "GET" and url.hostname == "www.googleapis.com":
            if url.path == "/drive/v3/about":
                return self.answer({"user": {"emailAddress": self.address}})
            if url.path == f"/drive/v3/files/{FILE}":
                return self.answer({"id": FILE, "name": TITLE, "mimeType": MIME, "trashed": False,
                                    "capabilities": {"canEdit": True},
                                    **({"isAppAuthorized": True} if self.authorized else {})})
        match = re.fullmatch(r"/v1/documents/([A-Za-z0-9_-]+)(:batchUpdate)?", url.path)
        if url.hostname != "docs.googleapis.com" or not match:
            raise AssertionError(f"{method} {req.full_url}")
        if self.disabled:
            raise self.error(req, 403, "Google Docs API has not been used or is disabled. Enable it at "
                             "https://console.cloud.google.com/apis/api/docs.googleapis.com/overview?project=123")
        if match[1] != FILE or not self.authorized:
            raise self.error(req, 403, "The caller does not have permission")
        if method == "GET" and not match[2]:
            assert parse_qs(url.query) == {"includeTabsContent": ["true"], "suggestionsViewMode": ["SUGGESTIONS_INLINE"]}
            return self.answer(self.document())
        if method != "POST" or not match[2]:
            raise AssertionError(f"{method} {req.full_url}")
        batch = json.loads(req.data)
        self.batches.append(batch)
        before = self.before_batch.pop(len(self.batches), None)
        if before:
            before()
        if batch.get("writeControl", {}).get("requiredRevisionId") != self.revision_id:
            raise self.error(req, 400, "The provided revision ID does not match the current revision")
        if self.fail_batch:
            status, self.fail_batch = self.fail_batch, None
            raise self.error(req, status, "Batch failed")
        try:
            self._batch(batch["requests"])
        except ValueError as e:
            raise self.error(req, 400, str(e)) from None
        self.writes.append(batch)
        if self.lose_reply:
            self.lose_reply = False
            raise OSError("Connection lost after batchUpdate")
        return self.answer({"writeControl": {"requiredRevisionId": self.revision_id}})

    @staticmethod
    def answer(value):
        return io.BytesIO(json.dumps(value).encode())

    @classmethod
    def error(cls, req, status, message):
        return urllib.error.HTTPError(req.full_url, status, message, {},
                                      cls.answer({"error": {"code": status, "message": message}}))
