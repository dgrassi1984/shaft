"""Operator-only Contacts messages. The link database owns transport sequences and receipts."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import datetime
import fcntl
from functools import partial
import secrets
import sqlite3
import time

from . import contacts, contacts_reader, contacts_topics, core, messages
from .contacts_link import Busy, ContactsError, ContactsLink, _number, _text as wire_text

PER_DAY, _ = core.knob("SHAFT_CONTACTS_PER_DAY", "20", core.whole, "daily messages each way per contact",
                        group="Contacts", services=("scheduler", "web"))
AUTO_RUN, _ = core.knob("SHAFT_CONTACTS_AUTO_RUN", "10", core.whole, "consecutive automatic replies per contact",
                       group="Contacts", services=("scheduler", "web"))
WEEK = 7 * 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id TEXT NOT NULL UNIQUE, contact TEXT NOT NULL, at REAL NOT NULL, sender TEXT NOT NULL,
    text TEXT, state TEXT NOT NULL, why TEXT, reply_to TEXT, passed INTEGER NOT NULL DEFAULT 0,
    day TEXT NOT NULL, seq INTEGER, peer_id TEXT, send_key TEXT, level TEXT, topic TEXT, topic_id TEXT, revision INTEGER,
    send_order INTEGER, sent_at REAL, attempts INTEGER NOT NULL DEFAULT 0, alert INTEGER NOT NULL DEFAULT 0,
    UNIQUE (contact, sender, seq), UNIQUE (contact, peer_id), UNIQUE (contact, send_key)
);
CREATE INDEX IF NOT EXISTS contact_messages ON messages (contact);
CREATE INDEX IF NOT EXISTS message_replies ON messages (reply_to);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
IN_LIMIT = "This contact reached the incoming daily limit."
OUT_LIMIT = "This contact reached the outgoing daily limit."
RUN_LIMIT = "This contact reached the automatic reply limit."
SPEND_LIMIT = "The Contacts reader reached its daily limit."
INTERRUPTED = "The Contacts reader was interrupted too many times."
FAILED = "The mailbox could not take this message."
UNAVAILABLE = "This contact cannot send messages now."
READER_WHY = {
    "no_topics": "No topic is on for this contact.",
    "no_match": "The reader found no topic for this message.",
    "secret": "A topic contains a credential and could not be read.",
    "hold": "The reader left this message for the operator.",
    "invalid": "The reader returned an invalid answer.",
    "cutoff": "The reader's answer was cut off.",
    "provider": "The reader could not answer.",
    "model": "The configured reader model is unavailable for Contacts.",
}


class Conflict(contacts.Refused):
    def __init__(self, code, message, **extra):
        super().__init__(message)
        self.code, self.extra = code, extra


class _StaleDraft(Exception):
    pass


@contextmanager
def _db():
    path = contacts._private_dir() / "messages.db"
    with ContactsLink._private_file(path):
        pass
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA secure_delete=ON")
        with db:
            yield db


def _day(db, now, *, save=False):
    """Keep the local day from moving backwards, including after a restart. A day more than two ahead was a wrong
    clock, not a correction across midnight: keeping it would hold every contact at its limits until then."""
    prior = db.execute("SELECT value FROM settings WHERE key='day'").fetchone()
    day = datetime.fromtimestamp(now).date().isoformat()
    if prior and day <= prior[0] <= datetime.fromtimestamp(now + 2 * 86400).date().isoformat():
        return prior[0]
    if save:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('day', ?)", (day,))
    return day


def _limits(db, ident, day):
    incoming, outgoing = db.execute("""
        SELECT count(CASE WHEN sender='them' THEN 1 END), count(send_order)
        FROM messages WHERE contact=? AND day=?
        """, (ident, day)).fetchone()
    auto = db.execute("""
        SELECT count(*) FROM messages WHERE contact=? AND sender='reader' AND send_order IS NOT NULL
        AND send_order > coalesce((SELECT max(send_order) FROM messages WHERE contact=? AND sender='operator'), 0)
        """, (ident, ident)).fetchone()[0]
    return {"day": day, "in": incoming, "out": outgoing, "per_day": PER_DAY, "auto": auto, "auto_run": AUTO_RUN}


def summaries():
    if not (contacts._dir() / "messages.db").is_file():
        return {}
    with _db() as db:
        return _summaries(db)


def _summaries(db):
    return {r[0]: {"waiting": r[1], "last_at": r[2]} for r in db.execute("""
        SELECT contact, count(CASE WHEN state IN ('waiting','held','unreadable','failed') AND NOT (
            state='held' AND EXISTS (SELECT 1 FROM messages d WHERE d.reply_to=m.id AND d.state='waiting'))
            THEN 1 END), max(at) FROM messages m GROUP BY contact
        """)}


def _get(db, ident, mid):
    if not isinstance(mid, str):
        raise contacts.Refused("Choose a message from this contact.")
    row = db.execute("SELECT rowid, * FROM messages WHERE contact=? AND id=?", (ident, mid)).fetchone()
    if row is None:
        raise contacts.Refused("This Contacts message no longer exists.")
    return row


def listing(ident, before=None):
    data = contacts._listing_data()
    contact = contacts._contact(data, ident)
    snapshots = contacts._snapshots()
    if snapshots is None:
        raise contacts.Refused("Contacts state is busy. Try again.")
    with _db() as db:
        cursor = _get(db, ident, before)["rowid"] if before is not None else None
        rows = db.execute("""
            SELECT * FROM messages WHERE contact=? AND (? IS NULL OR rowid<?) ORDER BY rowid DESC LIMIT 51
            """, (ident, cursor, cursor)).fetchall()
        limits = _limits(db, ident, _day(db, time.time()))
        summary = _summaries(db).get(ident, {})
    return {"contact": contacts._view(contact, contacts._row_for(snapshots, contact), summary),
            "messages": [_view(row) for row in reversed(rows[:50])], "more": len(rows) > 50, "limits": limits}


def _view(row):
    return {"id": row["id"], "at": row["at"], "from": row["sender"], "text": row["text"], "state": row["state"],
            "why": row["why"], "reply_to": row["reply_to"], "topic": row["topic"], "passed": bool(row["passed"])}


def _insert(db, ident, now, day, sender, text, state, *, why=None, reply_to=None, seq=None, peer_id=None,
            send_key=None, level=None, topic=None, topic_id=None, revision=None, alert=0):
    mid = secrets.token_hex(8)
    db.execute("""
        INSERT INTO messages (id, contact, at, day, sender, text, state, why, reply_to, seq, peer_id, send_key,
                              level, topic, topic_id, revision, alert)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (mid, ident, now, day, sender, text, state, why, reply_to, seq, peer_id, send_key,
              level, topic, topic_id, revision, alert))
    return _get(db, ident, mid)


def _redact(text, values=None):
    return contacts_topics.scrub(text, contacts_topics._values() if values is None else values)


def _active(data, contact):
    contacts._check_work(data, contact)
    return contacts._check_state(contact, {"active"}, "This contact is no longer active.")


def _out_limit(limits, automatic):
    if limits["out"] >= PER_DAY:
        return OUT_LIMIT
    if automatic and limits["auto"] >= AUTO_RUN:
        return RUN_LIMIT
    return None


def _queue(db, data, contact, row, text, day, *, automatic=False):
    """All sends reserve one durable row under the operator lock."""
    _active(data, contact)
    if row["text"] != text:
        raise Conflict("changed", "The draft changed. Read it again before sending.")
    contacts._text(text, "The message", 4000, 1)
    visible = wire_text(text)
    if why := _out_limit(_limits(db, contact["id"], day), automatic):
        raise contacts.Refused(why)
    cleaned, removed = _redact(visible)
    if removed:
        raise Conflict("secret", "The message contains a credential. Review the cleaned text.", cleaned=cleaned)
    if visible != text:
        raise contacts.Refused("Remove invisible control characters before sending.")
    db.execute("""
        UPDATE messages SET state='sending', sender=?, day=?, alert=0,
            send_order=(SELECT coalesce(max(send_order), 0)+1 FROM messages WHERE contact=?) WHERE id=?
        """, ("reader" if automatic else "operator", day, contact["id"], row["id"]))
    if row["reply_to"]:
        db.execute("UPDATE messages SET state='answered', why=NULL, alert=0 WHERE id=?", (row["reply_to"],))
        db.execute("UPDATE messages SET state='rejected', alert=0 WHERE reply_to=? AND id<>? AND state='waiting'",
                   (row["reply_to"], row["id"]))
    contact["next_poll"] = 0


def action(ident, act, body, mid=None):
    now = time.time()
    with contacts._store() as data, _db() as db:
        contact = contacts._contact(data, ident)
        day = _day(db, now, save=True)
        if act == "send":
            text = contacts._text(body.get("text"), "The message", 4000, 1)
            key = contacts._text(body.get("key"), "The send key", 64, 1)
            target = body.get("reply_to")
            prior = db.execute("SELECT text, reply_to FROM messages WHERE contact=? AND send_key=?",
                               (ident, key)).fetchone()
            if prior:
                if (prior["text"], prior["reply_to"]) != (text, target):
                    raise Conflict("changed", "This send key already names a different message.")
                return
            if target is not None and _get(db, ident, target)["sender"] != "them":
                raise contacts.Refused("Choose an incoming message to reply to.")
            row = _insert(db, ident, now, day, "operator", text, "waiting", reply_to=target, send_key=key)
            _queue(db, data, contact, row, text, day)
            return
        row = _get(db, ident, mid)
        if act == "approve":
            if row["level"] is None or row["text"] != body.get("text"):
                raise Conflict("changed", "The draft changed. Read it again before sending.")
            if row["send_order"] is not None:
                return
            if row["state"] != "waiting":
                raise contacts.Refused("This draft is no longer waiting.")
            _queue(db, data, contact, row, body["text"], day)
        elif act == "reject":
            if row["state"] == "rejected":
                return
            if row["state"] != "waiting":
                raise contacts.Refused("This draft is no longer waiting.")
            db.execute("UPDATE messages SET state='rejected', alert=0 WHERE id=?", (mid,))
            db.execute("""
                UPDATE messages SET state='held', why=?, alert=0 WHERE id=? AND state IN ('drafted','held')
                """, ("The operator rejected the draft.", row["reply_to"]))
        elif row["sender"] != "them":
            raise contacts.Refused("Choose an incoming message.")
        elif act == "pass":
            if not row["text"]:
                raise contacts.Refused("This message has no readable text.")
            if not row["passed"]:
                if contact["instance"] not in core.instance_names():
                    raise contacts.Refused("Choose an existing instance for this contact.")
                try:
                    messages._deliver_contact(contact["instance"], row["text"], mid)
                except SystemExit:
                    raise contacts.Refused("Choose an existing instance for this contact.") from None
                db.execute("UPDATE messages SET passed=1 WHERE id=?", (mid,))
        elif act == "draft":
            _active(data, contact)
            if row["state"] not in ("held", "drafted") or row["why"] == IN_LIMIT:
                raise contacts.Refused("This message cannot be drafted again.")
            _discard_draft(db, mid)
            db.execute("UPDATE messages SET state='new', why=NULL, attempts=0, alert=0 WHERE id=?", (mid,))
            contact["next_poll"] = 0
        elif act == "dismiss":
            if row["state"] not in ("new", "held", "drafted", "unreadable", "dismissed"):
                raise contacts.Refused("This message is already answered.")
            _discard_draft(db, mid)
            db.execute("UPDATE messages SET state='dismissed', why=NULL, alert=0 WHERE id=?", (mid,))


def _discard_draft(db, mid):
    db.execute("UPDATE messages SET state='rejected', alert=0 WHERE reply_to=? AND state='waiting'", (mid,))


def forget(ident):
    if (contacts._dir() / "messages.db").is_file():
        with _db() as db:
            db.execute("DELETE FROM messages WHERE contact=?", (ident,))
            db.execute("DELETE FROM settings WHERE key=?", ("receive:" + ident,))


@contextmanager
def _automatic_commit(ident, mid):
    """Recheck before the sealed reply enters the durable outbox."""
    with contacts._store() as data:
        contact = contacts._contact(data, ident)
        contacts_topics.refresh(contact)
        with _db() as db:
            row = _get(db, ident, mid)
            valid = row["revision"] == contact["revision"]
            if not valid:
                db.execute("UPDATE messages SET state='waiting', send_order=NULL, alert=1 WHERE id=?",
                           (mid,))
                db.execute("""
                    UPDATE messages SET state='drafted' WHERE id=? AND state='answered' AND NOT EXISTS (
                        SELECT 1 FROM messages WHERE reply_to=? AND send_order IS NOT NULL)
                    """, (row["reply_to"], row["reply_to"]))
        if valid:
            _active(data, contact)
            yield
    if not valid:
        raise _StaleDraft


def _flush(ident):
    """Replay reservations. The link records the row id and sequence in the envelope transaction."""
    with contacts._store() as data, _db() as db:
        channel = _active(data, contacts._contact(data, ident))
        rows = db.execute("""
            SELECT id, text, sender FROM messages
            WHERE contact=? AND state='sending' AND seq IS NULL ORDER BY send_order
            """, (ident,)).fetchall()
    queued = False
    for row in rows:                         # sealing takes a process: no lock of the operator's is held meanwhile
        link = contacts._work_link(ident)
        if row["sender"] == "reader":
            link._queue_commit = partial(_automatic_commit, ident)
        try:
            seq, failed = link._queue_text(channel, row["text"], ident=row["id"]), False
        except _StaleDraft:
            continue
        except Busy:
            raise
        except ContactsError:
            seq, failed = None, True
        with _db() as db:
            if failed:
                db.execute("UPDATE messages SET state='failed', why=?, alert=1 WHERE id=?", (FAILED, row["id"]))
            else:
                db.execute("UPDATE messages SET seq=? WHERE id=?", (seq, row["id"]))
                queued = True
    return queued


def _contains(ranges, seq):
    return any(lo <= seq <= hi for lo, hi in ranges)


def _copy(ident, channel, now):
    """Reconcile a committed link snapshot. A repeated copy cannot create another row."""
    link = contacts._link()
    with contacts._store() as data, _db() as db:
        contacts._contact(data, ident)
        cursor_key = "receive:" + ident
        cursor = db.execute("SELECT value FROM settings WHERE key=?", (cursor_key,)).fetchone()
        with closing(sqlite3.connect(link.database.absolute().as_uri() + "?mode=ro", uri=True)) as source:
            source.row_factory = sqlite3.Row
            source.execute("BEGIN")
            row = link._row(source, channel)
            incoming = source.execute(
                "SELECT rowid, seq, id, body FROM received WHERE handle=? AND rowid>? ORDER BY rowid",
                (row["handle"], int(cursor[0]) if cursor else 0)).fetchall()
            _, sent = link._send_ranges(source, row)
            linked = {r["id"]: (_number(r["seq"]), r["taken"]) for r in source.execute(
                "SELECT id, seq, taken FROM queued_text WHERE handle=?", (row["handle"],))}
        if incoming:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (cursor_key, incoming[-1]["rowid"]))
        day = _day(db, now, save=True)
        count = _limits(db, ident, day)["in"]
        for message in incoming:
            seq, peer = _number(message["seq"]), message["id"]
            if db.execute("SELECT 1 FROM messages WHERE contact=? AND peer_id=?", (ident, peer)).fetchone():
                continue
            body = message["body"]
            if not body or not body.strip():
                state, why = "unreadable", None
                body = None
            elif count >= PER_DAY:
                state, why = "held", IN_LIMIT
            else:
                state, why = "new", None
            _insert(db, ident, now, day, "them", body, state, why=why, seq=seq, peer_id=peer, alert=int(state != "new"))
            count += 1
        for message in db.execute("""
            SELECT id, seq, state, sent_at FROM messages WHERE contact=?
            AND state IN ('sending','sent','unconfirmed')
            """, (ident,)).fetchall():
            seq, taken = linked.get(message["id"], (message["seq"], None))
            sent_at = message["sent_at"] or taken or now
            if seq is not None and _contains(sent["confirmed"], seq):
                state = "received"
            elif seq is not None and (_contains(sent["missing"], seq) or _contains(sent["unconfirmed"], seq)):
                state = "unconfirmed" if message["state"] == "unconfirmed" or now >= sent_at + WEEK else "sent"
            elif row["state"] != "active" and message["state"] == "sending":
                state = "failed"
            else:
                continue
            db.execute("UPDATE messages SET state=?, why=?, seq=?, sent_at=?, alert=? WHERE id=?",
                       (state, FAILED if state == "failed" else None, seq, sent_at, int(state == "failed"), message["id"]))


def _hold(db, mid, why):
    db.execute("UPDATE messages SET state='held', why=?, alert=1 WHERE id=?", (why, mid))


def _claim(ident):
    now = time.time()
    with contacts._store() as data, _db() as db:
        contact = contacts._contact(data, ident)
        _active(data, contact)
        day = _day(db, now, save=True)
        level = contact.get("level", "approve")
        usage = contacts._dir() / "usage.jsonl"
        for row in db.execute("SELECT rowid, * FROM messages WHERE contact=? AND state='new' ORDER BY rowid",
                              (ident,)).fetchall():
            if not any(topic["on"] for topic in contact["topics"]):
                _hold(db, row["id"], READER_WHY["no_topics"])
                continue
            why = _out_limit(_limits(db, ident, day), level == "topics")
            if not why and contacts_reader.over_budget(usage, day):
                why = SPEND_LIMIT
            if row["attempts"] >= 4:
                why = INTERRUPTED
            if why:
                _hold(db, row["id"], why)
                continue
            db.execute("UPDATE messages SET attempts=attempts+1 WHERE id=?", (row["id"],))
            contacts_topics.refresh(contact)
            topics = contacts_topics.reader_input(contact)
            pairs = [(topic["id"], topic["name"]) for topic in topics]
            placeholders = ",".join(["(?,?)"] * len(pairs))
            history = db.execute(f"""
                SELECT sender, text FROM messages WHERE contact=? AND rowid<=? AND text IS NOT NULL
                AND (sender='them' AND state<>'dismissed' AND coalesce(why, '') NOT IN (?, ?, ?, ?)
                     OR state IN ('sent','received','unconfirmed')
                        AND (level IS NULL OR (topic_id, topic) IN (VALUES {placeholders})))
                ORDER BY rowid DESC LIMIT 20
                """, (ident, row["rowid"], IN_LIMIT, OUT_LIMIT, RUN_LIMIT, SPEND_LIMIT,
                      *(value for pair in pairs for value in pair))).fetchall()
            return row["id"], level, day, topics, contact["revision"], [
                {"from": "them" if r["sender"] == "them" else "us", "text": r["text"]} for r in reversed(history)]
    return None


def _finish(ident, mid, level, revision, topics, reply, error):
    now = time.time()
    with contacts._store() as data, _db() as db:
        contact = data["contacts"].get(ident)
        if contact is None or contact.get("removing") or _get(db, ident, mid)["state"] != "new":
            return
        if reply is None:
            _hold(db, mid, READER_WHY[error])
            return
        topic, reply = reply
        text, removed = _redact(wire_text(reply))
        if not text.strip() or len(text) > 4000:
            _hold(db, mid, READER_WHY["invalid"])
            return
        day = _day(db, now, save=True)
        topic_id = next(item["id"] for item in topics if item["name"] == topic)
        draft = _insert(db, ident, now, day, "reader", text, "waiting", reply_to=mid, level=level,
                        topic=topic, topic_id=topic_id, revision=revision, alert=1)
        if removed or wire_text(reply) != reply:
            _hold(db, mid, "The reader's draft was cleaned and needs review.")
            return
        db.execute("UPDATE messages SET state='drafted', alert=0 WHERE id=?", (mid,))
        if level == "topics":
            contacts_topics.refresh(contact)
            if revision != contact["revision"]:
                return
            try:
                _queue(db, data, contact, draft, text, day, automatic=True)
            except contacts.Refused:
                _hold(db, mid, "The draft could not be sent automatically. Review it before sending.")


def read_pending(ident):
    # The kernel releases this claim on process exit. The attempt count commits before asking,
    # so the first attempt and three crash retries cannot be repeated indefinitely.
    with ContactsLink._private_file(contacts._private_dir() / "reader.lock") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        while claimed := _claim(ident):
            mid, level, day, topics, revision, history = claimed
            reply, error = _read(day, topics, history)
            _finish(ident, mid, level, revision, topics, reply, error)


def _read(day, topics, history):
    if not topics:
        return None, "no_topics"
    values = contacts_topics._values()
    try:
        for topic in topics:
            for text in (topic["name"], topic["note"], *topic["documents"]):
                contacts_topics._check_secret(text, values)
    except contacts.Refused:
        return None, "secret"
    for entry in history:
        entry["text"], _ = _redact(entry["text"], values)
    return contacts_reader.read(contacts._dir() / "usage.jsonl", day, topics, history)


def trial(ident, body):
    text = contacts._text(body.get("text"), "The message", 4000, 1)
    with ContactsLink._private_file(contacts._private_dir() / "reader.lock") as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise contacts.Refused("The Contacts reader is busy. Try again.") from None
        with contacts._store() as data:
            contact = deepcopy(contacts._contact(data, ident))
            now = time.time()
            day = datetime.fromtimestamp(now).date().isoformat()
            if (contacts._dir() / "messages.db").is_file():
                with _db() as db:
                    day = _day(db, now)
            if contacts_reader.over_budget(contacts._dir() / "usage.jsonl", day):
                raise contacts.Refused(SPEND_LIMIT)
            contacts_topics.refresh(contact)
            topics = contacts_topics.reader_input(contact)
        reply, error = _read(day, topics, [{"from": "them", "text": text}])
        topic, text = reply or (None, None)
        why = READER_WHY[error] if error else None
        if text is not None:
            cleaned, removed = _redact(wire_text(text))
            if not cleaned.strip():
                return {"topic": None, "text": None, "why": READER_WHY["invalid"]}
            if removed or cleaned != text:
                why = "The reader's draft was cleaned and needs review."
            text = cleaned
    return {"topic": topic, "text": text, "why": why}


def send_alerts():
    """Claim content-free notifications before publishing them, at most once across processes."""
    from . import web_alerts, webpush

    if not (contacts._dir() / "messages.db").is_file() or not webpush.can_wake():
        return
    with contacts._store() as data, _db() as db:
        day = _day(db, time.time(), save=True)
        notices = []
        for ident, contact in data["contacts"].items():
            if contact.get("removing"):
                continue
            pending = db.execute("""
                SELECT id FROM messages m WHERE contact=? AND alert=1 AND NOT (
                    state='held' AND EXISTS (SELECT 1 FROM messages d WHERE d.reply_to=m.id AND d.state='waiting'))
                """, (ident,)).fetchall()
            if pending:
                notices.extend((contact["name"], row["id"]) for row in pending)
                db.execute("UPDATE messages SET alert=0 WHERE contact=?", (ident,))
        count = db.execute("""
            SELECT count(*) FROM messages WHERE day=? AND sender='reader' AND state IN ('sent','received','unconfirmed')
            """, (day,)).fetchone()[0]
        if count and not db.execute("SELECT 1 FROM settings WHERE key='automatic_alert' AND value=?",
                                    (day,)).fetchone():
            db.execute("INSERT OR REPLACE INTO settings VALUES ('automatic_alert', ?)", (day,))
        else:
            count = 0
    for name, mid in notices:
        web_alerts.contact_notice(name, mid=mid)
    if count:
        web_alerts.contact_notice("Contacts", count)
