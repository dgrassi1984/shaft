"""Per-contact topics and immutable shared copies in the operator store."""
from functools import lru_cache
import secrets
import time

from . import contacts, docs, redact

MAX_TOPICS = 12
MAX_DOCUMENTS = 10
MAX_CHARS = 100_000
MAX_SHARED_CHARS = 300_000


class Changed(contacts.Refused):
    pass


def _values():
    core = contacts.core
    values = redact.secret_values()
    if mailbox := contacts._read(contacts._dir() / "mailbox.json"):
        values[mailbox["admin_key"]] = "Contacts mailbox key"
    for name in core.instance_names():
        values.update(redact.instance_values(core.INSTANCES / name))
    return values


def scrub(text, values):
    return redact.scrub(text, values, replacement="[secret removed]")


def _check_secret(text, values):
    if scrub(text, values)[1]:
        raise contacts.Refused("The topic or document contains a credential.")


def _path(path):
    if not isinstance(path, str):
        raise contacts.Refused("Choose a Markdown document.")
    try:
        return docs._rel(path)
    except docs.Refused as exc:
        raise contacts.Refused(str(exc)) from None


def _source(instance, path, since=None):
    try:
        return docs.sharing_source(instance, f"{docs.DIR}/{path}", since)
    except (docs.Refused, OSError):
        return None, None, "unavailable"


def _copy(path, follow, stamp, text, sha):
    return {"path": path, "follow": follow, "stamp": stamp, "text": text, "sha": sha,
            "shared_at": time.time()}


def _share(instance, path, follow, values, expected=None):
    stamp, text, sha = _source(instance, path)
    if expected is not None and (text is None or sha != expected):
        raise Changed("The document changed. Read it again before sharing.")
    if text is None:
        if sha == "too-big":
            raise contacts.Refused(f"The document exceeds the {docs.MAX_BYTES // 1024} KB document limit.")
        raise contacts.Refused("The document is missing or cannot be read.")
    _check_secret(text, values)
    return _copy(path, follow, stamp, text, sha)


def _flag(value, label):
    if type(value) is not bool:
        raise contacts.Refused(f"{label} must be true or false.")
    return value


def _topic(instance, data, values, prior=None):
    if not isinstance(data, dict):
        raise contacts.Refused("Send a topic object.")
    old = prior or {"id": secrets.token_hex(4), "note": "", "on": True, "documents": []}
    name = contacts._text(data.get("name", old.get("name")), "The topic name", 60, 1)
    note = contacts._text(data.get("note", old["note"]), "The topic note", 4000)
    _check_secret(name, values)
    _check_secret(note, values)
    on = _flag(data.get("on", old["on"]), "The topic switch")
    documents = old["documents"]
    if "documents" in data:
        requested = data["documents"]
        if not isinstance(requested, list) or len(requested) > MAX_DOCUMENTS:
            raise contacts.Refused(f"Choose up to {MAX_DOCUMENTS} documents per topic.")
        kept = {doc["path"]: doc for doc in documents}
        documents, seen = [], set()
        for item in requested:
            if not isinstance(item, dict):
                raise contacts.Refused("Send each document as an object with a path.")
            path = _path(item.get("path"))
            if path in seen:
                raise contacts.Refused("Choose each document only once per topic.")
            seen.add(path)
            previous = kept.get(path)
            follow = _flag(item.get("follow", previous["follow"] if previous else False), "Follow")
            documents.append({**previous, "follow": follow} if previous else
                             _share(instance, path, follow, values))
    return {"id": old["id"], "name": name, "note": note, "on": on, "documents": documents}


def _size(topics):
    return sum(len(topic["note"]) + sum(len(doc["text"]) for doc in topic["documents"])
               for topic in topics if topic["on"])


def _shared_size(topics):
    return sum(len(doc["text"]) for topic in topics for doc in topic["documents"])


def _validate(topics):
    if len(topics) > MAX_TOPICS:
        raise contacts.Refused(f"Keep at most {MAX_TOPICS} topics per contact.")
    if len({topic["name"] for topic in topics}) != len(topics):
        raise contacts.Refused("Topic names must be unique within the contact.")
    if (extra := _size(topics) - MAX_CHARS) > 0:
        raise contacts.Refused(f"Topics that are on exceed the {MAX_CHARS:,} character limit by {extra:,}.")
    if _shared_size(topics) > MAX_SHARED_CHARS:
        raise contacts.Refused(f"Shared copies exceed the {MAX_SHARED_CHARS:,} character limit.")


def initial(instance, data):
    if not isinstance(data, list) or len(data) > MAX_TOPICS:
        raise contacts.Refused(f"Send a list of up to {MAX_TOPICS} topics.")
    values = _values() if data else {}
    topics = [_topic(instance, item, values) for item in data]
    _validate(topics)
    return topics


def _find(contact, tid):
    for topic in contact["topics"]:
        if topic["id"] == tid:
            return topic
    raise contacts.Refused("This topic is no longer in the list.")


def add(ident, data):
    with contacts._store() as store:
        contact = contacts._contact(store, ident)
        contact["topics"].append(_topic(contact["instance"], data, _values()))
        _validate(contact["topics"])
        contact["revision"] += 1
    return contacts._result(ident)


def change(ident, tid, data):
    with contacts._store() as store:
        contact = contacts._contact(store, ident)
        topic = _find(contact, tid)
        updated = _topic(contact["instance"], data, _values(), topic)
        if updated != topic:
            topic.update(updated)
            _validate(contact["topics"])
            contact["revision"] += 1
    return contacts._result(ident)


def _document(topic, path):
    for doc in topic["documents"]:
        if doc["path"] == path:
            return doc
    raise contacts.Refused("This document is no longer shared on the topic.")


def share(ident, tid, path, sha):
    path = _path(path)
    if not isinstance(sha, str):
        raise contacts.Refused("Send the SHA of the document you looked at.")
    with contacts._store() as store:
        contact = contacts._contact(store, ident)
        doc = _document(_find(contact, tid), path)
        doc.update(_share(contact["instance"], path, doc["follow"], _values(), expected=sha))
        _validate(contact["topics"])
        contact["revision"] += 1
    return contacts._result(ident)


def remove(ident, tid):
    with contacts._store() as store:
        contact = contacts._contact(store, ident)
        contact["topics"].remove(_find(contact, tid))
        contact["revision"] += 1
    return contacts._result(ident)


@lru_cache(maxsize=2048)
def _observation(key):
    # The cache retains metadata only. The caller supplies the latest observation on a miss.
    return {}


def _state(stamp, digest, doc):
    if stamp is None and digest is None:
        return "missing"
    if digest is None or digest == doc["sha"]:
        return "current"
    return "changed"


def _status(instance, doc):
    path = doc["path"]
    cache = _observation((contacts.core.INSTANCES, instance, path, doc["sha"]))
    previous = cache.get("result")
    stamp, _, digest = _source(instance, path, previous[0] if previous else tuple(doc["stamp"]))
    if stamp is not None and digest is None and previous and stamp == previous[0]:
        return previous[1]
    state = _state(stamp, digest, doc)
    if stamp is not None:
        cache["result"] = stamp, state
    return state


def view(contact):
    return [{**topic, "documents": [
        {"path": doc["path"], "follow": doc["follow"], "shared_at": doc["shared_at"],
         "state": _status(contact["instance"], doc)} for doc in topic["documents"]
    ]} for topic in contact["topics"]]


def document(ident, tid, path):
    contact = contacts._contact(contacts._data(), ident)
    doc = _document(_find(contact, tid), _path(path))
    stamp, now, digest = _source(contact["instance"], doc["path"], tuple(doc["stamp"]))
    state = _state(stamp, digest, doc)
    if state == "changed" and now is not None:
        try:
            _check_secret(now, _values())
        except contacts.Refused:
            now = None
    return {"path": doc["path"], "text": doc["text"], "shared_at": doc["shared_at"],
            "state": state, "now": now if state == "changed" else None}


def refresh(contact):
    """Advance accepted followed copies while the caller holds the operator lock."""
    values = None
    instance = contact["instance"]
    total = _size(contact["topics"])
    shared = _shared_size(contact["topics"])
    for topic in contact["topics"]:
        for doc in topic["documents"]:
            if not doc["follow"]:
                continue
            stamp, text, sha = _source(instance, doc["path"], tuple(doc["stamp"]))
            if text is None:
                continue
            if sha == doc["sha"]:
                doc["stamp"] = stamp
                continue
            delta = len(text) - len(doc["text"])
            size = total + (delta if topic["on"] else 0)
            if size > MAX_CHARS or shared + delta > MAX_SHARED_CHARS:
                continue
            if values is None:
                values = _values()
            try:
                _check_secret(text, values)
            except contacts.Refused:
                continue
            doc.update(_copy(doc["path"], True, stamp, text, sha))
            total = size
            shared += delta
            contact["revision"] += 1


def check_input(contact):
    """Only enabled topics and the text the operator shared: what the outgoing check measures a message against."""
    return [{"id": topic["id"], "name": topic["name"], "note": topic["note"],
             "documents": [doc["text"] for doc in topic["documents"]]}
            for topic in contact["topics"] if topic["on"]]
