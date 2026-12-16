"""The operator's Contacts store and background mailbox work."""
from contextlib import closing, contextmanager
from copy import deepcopy
import fcntl
from functools import lru_cache
import hashlib
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import time

from . import contacts_setup, core
from .contacts_link import (
    Busy, ContactsError, ContactsLink, NotPairing, RelayError, UnsafeOrigin, _origin, _origin_text, invite_url, parse_invite,
)
from .contacts_wire import comparison_code, load, unb64

PAIRING = frozenset({"invited", "joining", "compare", "waiting"})
PAIR_INTERVAL = 60
SCREEN_INTERVAL = 3
IDLE_INTERVAL = 600
RECENT_WINDOW = MAX_BACKOFF = 3600
PRESS_WAIT = 15        # an operator's press waits this long for a mailbox check already running
COMPARE_EXPIRY_GRACE = 3600
REASONS = {
    "invitation expired": "expired",
    "invitation already redeemed": "used",
    "operator declined": "declined",
    "peer declined": "declined",
    "invalid pairing hello or commitment": "changed",
    "relay transport differs from peer hello": "changed",
    "invalid peer confirmation": "changed",
    "relay rejected pairing data": "changed",
    "relay transport or confirmation changed": "changed",
    "local state was restored. Pair again.": "restored",
    "relay message sequence conflict. Pair again.": "restored",
    "received message sequence conflict. Pair again.": "restored",
    "peer removed": "removed",
}
REFUSALS = {
    "expired": "This invitation has expired.",
    "used": "Somebody else has already used this invitation.",
    "declined": "This invitation was declined.",
    "removed": "This invitation was removed.",
    "lost": "This invitation is no longer available.",
}
_pass_lock = threading.Lock()
_last_snapshot = (None, {})


# Who answers a contact is the instance linked to it (contacts_instance.py). "free": its messages leave once the
# outgoing check passes; "approve": every one waits for the operator.
LEVELS = ("free", "approve")
DESIGN = 2


def upgrade(data):
    """Design 2: the isolated reader is gone. Every contact moves to the instance answering, in the free level;
    reader drafts still waiting are left for the operator to send or reject."""
    if data.get("design", 1) >= DESIGN:
        return False
    for contact in data["contacts"].values():
        contact["level"] = "free"
        contact.setdefault("never", "")
        contact["revision"] = contact.get("revision", 0) + 1
    data["design"] = DESIGN
    return True


class Refused(ValueError):
    pass


class MailboxError(RuntimeError):
    pass


def _dir():
    return core.SUP_DIR / "contacts"


def _private_dir():
    path = _dir()
    core.SUP_DIR.mkdir(exist_ok=True)
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OSError("Contacts requires a private directory.")
    path.chmod(0o700)
    return path


def _read(path, default=None):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def _write(path, data):
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + "-")
    try:
        with os.fdopen(fd, "w") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(data, stream, ensure_ascii=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _data():
    return _read(_dir() / "operator.json", {"stopped": False, "contacts": {}, "design": DESIGN})


@lru_cache(maxsize=1)
def _read_snapshot(path, stamp):
    return _read(path, {"stopped": False, "contacts": {}})


def _listing_data():
    path = _dir() / "operator.json"
    return _read_snapshot(path, core.file_stamp(path))


@contextmanager
def _store():
    path = _private_dir()
    with ContactsLink._private_file(path / "operator.lock") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX)
        for pattern in (".operator.json-*", ".mailbox.json-*"):
            for stale in path.glob(pattern):
                stale.unlink(missing_ok=True)
        data = _data()
        before = json.dumps(data)
        yield data
        if json.dumps(data) != before:
            _write(path / "operator.json", data)


def _link(guard=None, wait=0):
    link = ContactsLink(_dir() / "links.db")
    link._guard = guard
    link._lock_wait = wait
    return link


def _snapshots():
    """Read committed link state without its flock. Readers never wait for a writer in WAL: the short busy wait is for the
    moment another process recovers or closes the WAL, when even a reader finds the file locked. A file still busy
    after it is refused: read as empty, it would show every contact as ended."""
    path = _dir() / "links.db"
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            return {row["handle"]: row for row in db.execute("SELECT handle, channel, state, reason, pairing FROM channels")}
    except sqlite3.OperationalError as exc:
        # A writer can be between creating the file and committing the schema, or checkpointing WAL.
        if not path.exists() or str(exc) == "no such table: channels":
            return {}
        # The code is extended (SQLITE_BUSY_RECOVERY); its low byte is the primary one.
        if exc.sqlite_errorcode & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise Refused("Contacts state is busy. Try again.") from None
        raise


def _view(contact, row, summary=None):
    from . import contacts_topics

    pairing = load(row["pairing"]) if row else {}
    code = invite = reason = None
    if row and row["state"] in ("retiring", "stopped"):
        state, reason = "ended", REASONS.get(row["reason"], "lost")
    elif row and row["state"] == "active":
        state = "blocked" if contact.get("blocked") else "active"
    elif time.time() >= pairing.get("expires", float("inf")) + (COMPARE_EXPIRY_GRACE if "epoch" in pairing else 0):
        state, reason = "ended", "expired"
    elif "epoch" in pairing:
        state = "waiting" if "confirm" in pairing else "compare"
        code = comparison_code(pairing["epoch"])
    elif row and row["channel"] and contact["side"] == "invited":
        state = "invited"
        invite = invite_url(contact["mailbox"], row["channel"], pairing, contact.get("from"))
    elif contact["side"] == "accepted" and (row or contact.get("pending_link")):
        state = "joining"
    else:
        state, reason = "ended", "lost"
    return {"level": contact.get("level", "free"), "never": contact.get("never", ""),
            "person": contact.get("person") or contact["name"], "waiting": 0, "last_at": None, **(summary or {}),
            **{key: contact[key] for key in ("id", "name", "instance", "side", "mailbox", "created_at")},
            "topics": contacts_topics.view(contact),
            "state": state, "code": code, "invite": invite, "reason": reason, "expires_at": pairing.get("expires")}


def _row_for(snapshots, contact):
    return snapshots.get(contact.get("handle", contact["id"]))


def _visible(contact, row):
    return not contact.get("removing") and (not contact.get("creating") or (row and row["channel"]))


def ready():
    package = contacts_setup.PACKAGE.replace("==", "-")
    return contacts_setup.python().is_file() and any(
        contacts_setup.VENV.glob(f"lib/python*/site-packages/{package}.dist-info/METADATA")
    )


def _setting_up():
    path = _dir() / "setup.lock"
    if not path.exists():
        return False
    with ContactsLink._private_file(path) as fd:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def listing():
    from . import contacts_messages

    global _last_snapshot
    data = _listing_data()
    mailbox = _read(_dir() / "mailbox.json")
    setting_up = _setting_up()
    installed = not setting_up and ready()
    # A busy SQLite read is transient. Use the last snapshot for this web process rather than show false endings.
    directory = _dir()
    try:
        snapshots = _snapshots()
        _last_snapshot = directory, snapshots
    except Refused:
        path, snapshots = _last_snapshot
        if path != directory:
            raise
    rows = []
    summaries = contacts_messages.summaries()
    for contact in data["contacts"].values():
        row = _row_for(snapshots, contact)
        if _visible(contact, row):
            rows.append(_view(contact, row, summaries.get(contact["id"])))
    return {"ready": installed, "setting_up": setting_up,
            "problem": None if setting_up or installed else data.get("setup_problem"),
            "can_invite": mailbox is not None, "mailbox": mailbox["origin"] if mailbox else None,
            "stopped": data["stopped"], "contacts": rows}


def setup(*, background=True):
    """The installation lock is shared by the CLI and web service."""
    path = _private_dir()
    fd = os.open(path / "setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.fchmod(fd, 0o600)
    except BlockingIOError:
        os.close(fd)
        return
    except OSError:
        os.close(fd)
        raise

    def install():
        problem = None
        try:
            if not ready():
                contacts_setup.setup()
                if not ready():
                    raise contacts_setup.SetupError("Contacts setup finished but the encryption package is missing.")
        except contacts_setup.SetupError as exc:
            problem = str(exc)
        except Exception:
            problem = "Could not install Contacts encryption. Try setup again."
        finally:
            try:
                with _store() as data:
                    data["setup_problem"] = problem
                core.log("contacts: setup failed" if problem else "contacts: ready")
            finally:
                os.close(fd)

    if background:
        try:
            threading.Thread(target=install, name="contacts-setup", daemon=True).start()
        except BaseException:
            os.close(fd)
            raise
    else:
        install()


def mailbox_set(origin, admin_key):
    try:
        origin = _origin_text(_origin(origin, False))
        unb64(admin_key, 32)
    except ValueError:
        raise Refused("Supply a public HTTPS mailbox origin and a valid admin key on stdin.") from None
    with _store():
        _write(_dir() / "mailbox.json", {"origin": origin, "admin_key": admin_key})
    core.log("contacts: mailbox on")


def mailbox_off():
    with _store():
        (_dir() / "mailbox.json").unlink(missing_ok=True)
    core.log("contacts: mailbox off")


def stop(stopped):
    if type(stopped) is not bool:
        raise Refused("Supply stopped as true or false.")
    with _store() as data:
        if data["stopped"] != stopped:
            data["stopped"] = stopped
            for contact in data["contacts"].values():
                contact["revision"] += 1
    core.log("contacts: stopped" if stopped else "contacts: resumed")


def _text(value, label, maximum, minimum=0):
    if not (isinstance(value, str) and minimum <= len(value) <= maximum
            and (not minimum or value.strip()) and not any(0xD800 <= ord(char) <= 0xDFFF for char in value)):
        limits = f"{minimum} to {maximum}" if minimum else f"at most {maximum}"
        raise Refused(f"{label} must be {limits} characters.")
    return value


def _fields(data, *, editing=False):
    fields = {}
    if not editing or "name" in data:
        fields["name"] = _text(data.get("name"), "The contact name", 60, 1)
    if not editing or "person" in data:   # the person behind the other side: Contacts groups their pairings by it
        fields["person"] = _text(data.get("person") or data.get("name") or "", "The person's name", 60, 1)
    if not editing or "instance" in data:
        instance = data.get("instance")
        if not isinstance(instance, str) or instance not in core.instance_names():
            raise Refused("Choose an existing instance for this contact.")
        fields["instance"] = instance
    if not editing or "level" in data:
        level = data.get("level", "free") if editing else "free"
        if level not in LEVELS:
            raise Refused("The Contacts level must be free or approve.")
        fields["level"] = level
    if not editing or "never" in data:
        from . import contacts_topics   # a credential typed there would reach the instance and the check model
        fields["never"] = _text(data.get("never", ""), "Never share", 2000)
        if fields["never"]:
            contacts_topics._check_secret(fields["never"], contacts_topics._values())
    return fields


def _invitation(link):
    try:
        return parse_invite(link)
    except UnsafeOrigin as exc:
        raise Refused(str(exc)) from None
    except (ValueError, RecursionError):
        raise Refused("This Contacts invitation is invalid.") from None


def open_invitation(link):
    invitation = _invitation(link)
    return {"from": invitation.get("n"), "mailbox": invitation["r"]}


def _new_contact(fields, side, origin):
    return {**fields, "id": secrets.token_hex(8), "side": side, "mailbox": origin, "created_at": time.time(),
            "revision": 0}


def _require_ready():
    if _setting_up() or not ready():
        raise Refused("Set up Contacts encryption first.")


def _contact(data, ident):
    contact = data["contacts"].get(ident)
    if contact is None or contact.get("removing"):
        raise Refused("This contact is no longer in the list.")
    return contact


def _check_work(data, contact):
    if data["stopped"]:
        raise Refused("Resume Contacts first.")
    if contact.get("blocked"):
        raise Refused("Unblock this contact first.")
    if contact["instance"] not in core.instance_names():
        raise Refused("Choose an existing instance for this contact.")


def _work_link(ident, wait=0):
    def guard():
        data = _data()
        _check_work(data, _contact(data, ident))
    return _link(guard, wait)


def _result(ident):
    return next((row for row in listing()["contacts"] if row["id"] == ident), None)


def _log(ident, state):
    core.log(f"contacts: {ident} {state}")


def invite(data):
    from . import contacts_topics

    _require_ready()
    fields = _fields(data)
    name = _text(data.get("from", ""), "The introduction name", 60)
    requested = data.get("topics", [])
    request_hash = hashlib.sha256(json.dumps(requested, sort_keys=True).encode()).hexdigest()
    with _store() as store:
        mailbox = _read(_dir() / "mailbox.json")
        if not mailbox:
            raise Refused("Configure a mailbox before making an invitation.")
        row = _new_contact(fields, "invited", mailbox["origin"])
        _check_work(store, row)
        row = next((item for item in store["contacts"].values()
                    if item.get("creating") and item["mailbox"] == mailbox["origin"] and item["from"] == name
                    and item["topics_request"] == request_hash
                    and all(item.get(key, {"level": "free", "never": ""}.get(key)) == value for key, value in fields.items())), row)
        if "topics" not in row:
            row["topics"] = contacts_topics.initial(row["instance"], requested)
            row["topics_request"] = request_hash
        row.update(creating=True, **{"from": name})
        store["contacts"][row["id"]] = row
    _create(row, PRESS_WAIT)
    result = _result(row["id"])
    if result:
        _log(row["id"], result["state"])
    return result


def reinvite(ident, data):
    """A new invitation for an ended contact, with its name, instance and topics. The ended contact is removed only once
    the new link exists; until then a retry, here or in the background pass, finishes the same replacement."""
    _require_ready()
    with _store() as store:
        old = _contact(store, ident)
        if _view(old, _row_for(_snapshots(), old))["state"] != "ended":
            raise Refused("Only an ended contact can be invited again.")
        mailbox = _read(_dir() / "mailbox.json")
        if not mailbox:
            raise Refused("Configure a mailbox before making an invitation.")
        name = _text(data.get("from", old.get("from", "")), "The introduction name", 60)
        row = next((item for item in store["contacts"].values()
                    if item.get("creating") and item.get("replaces") == ident), None)
        if row is None:
            row = _new_contact(_fields({"name": old["name"], "instance": old["instance"],
                                        "person": old.get("person") or old["name"],
                                        "level": old.get("level", "free"), "never": old.get("never", "")},
                                       editing=True), "invited", mailbox["origin"])
            _check_work(store, row)
            row.update(topics=deepcopy(old.get("topics", [])), creating=True, replaces=ident, **{"from": name})
            store["contacts"][row["id"]] = row
    _create(row, PRESS_WAIT)
    _retire_replaced(row["id"])
    result = _result(row["id"])
    if result:
        _log(row["id"], result["state"])
    return result


def _retire_replaced(ident):
    """Removes the ended contact a new invitation replaces, once that invitation is live with its link."""
    with _store() as store:
        replaced = store["contacts"].get(ident, {}).get("replaces")
    if not replaced:
        return
    view = _result(ident)
    if not view or view["state"] != "invited" or not view.get("invite"):
        return
    with _store() as store:
        store["contacts"].get(ident, {}).pop("replaces", None)
        old = store["contacts"].get(replaced)
    if old and not old.get("removing"):
        remove(replaced)


def _create(contact, wait=0):
    mailbox = _read(_dir() / "mailbox.json")
    if not mailbox or mailbox["origin"] != contact["mailbox"]:
        raise Refused("The mailbox for this invitation is no longer configured.")
    ident = contact["id"]
    try:
        _work_link(ident, wait).create_invite(mailbox["origin"], mailbox["admin_key"], request_id=ident)
    except Busy as exc:
        raise Refused(str(exc)) from None
    except UnsafeOrigin as exc:
        raise Refused(str(exc)) from None
    except Refused:
        raise
    except (ContactsError, ValueError):
        raise MailboxError("Could not create the Contacts invitation at the mailbox.") from None
    with _store() as data:
        stored = data["contacts"].get(ident)
        if stored:
            stored.pop("creating", None)
            stored.pop("topics_request", None)


def accept(data):
    from . import contacts_topics

    _require_ready()
    fields = _fields(data)
    invitation = _invitation(data.get("link"))
    handle = "redeem:" + invitation["c"]
    snapshots = _snapshots()
    with _store() as store:
        row = next((item for item in store["contacts"].values() if item.get("handle") == handle), None)
        if row:
            _contact(store, row["id"])
            linked = snapshots.get(handle)
            if row["mailbox"] != invitation["r"] or (linked and linked["state"] != "redeeming"):
                reason = REASONS.get(linked["reason"]) if linked and linked["state"] == "stopped" else None
                raise Refused(REFUSALS.get(reason, "This invitation is already in your contacts."))
        else:
            row = _new_contact(fields, "accepted", invitation["r"])
            row["topics"] = contacts_topics.initial(row["instance"], data.get("topics", []))
        _check_work(store, row)
        row.update(handle=handle, pending_link=data["link"])
        store["contacts"][row["id"]] = row
    _accept(row, PRESS_WAIT)
    result = _result(row["id"])
    if result:
        _log(row["id"], result["state"])
    return result


def _accept(contact, wait=0):
    ident = contact["id"]
    try:
        _work_link(ident, wait).accept_invite(contact["pending_link"])
    except Busy as exc:
        raise Refused(str(exc)) from None
    except UnsafeOrigin as exc:
        # A refused DNS answer must not leave a redemption queued.
        with _store() as data:
            if stored := data["contacts"].get(ident):
                stored["removing"] = True
                stored["topics"] = []
                stored.pop("pending_link", None)
        raise Refused(str(exc)) from None
    except RelayError as exc:
        if exc.status not in (401, 404, 409, 410):
            raise MailboxError("Could not reach the Contacts mailbox.") from None
        result = _result(ident)
        reason = result["reason"] if result else None
        _clear_pending_link(ident)
        _log(ident, f"ended {reason or 'lost'}")
        raise Refused(REFUSALS.get(reason, "The mailbox refused this invitation.")) from None
    except Refused:
        raise
    except (ContactsError, ValueError):
        raise MailboxError("Could not reach the Contacts mailbox.") from None
    _clear_pending_link(ident)


def _clear_pending_link(ident):
    with _store() as data:
        if stored := data["contacts"].get(ident):
            stored.pop("pending_link", None)


def confirm(ident, same):
    if type(same) is not bool:
        raise Refused("Supply same as true or false.")
    _require_ready()
    contact = _contact(_data(), ident)
    channel = _check_state(contact, {"compare", "waiting"}, "There is no code to confirm for this contact.")
    try:
        _work_link(ident, PRESS_WAIT).confirm(channel, same)
    except (Busy, NotPairing) as exc:
        raise Refused(str(exc)) from None
    except UnsafeOrigin as exc:
        raise Refused(str(exc)) from None
    except Refused:
        raise
    except (ContactsError, ValueError):
        result = _result(ident)
        if result and result["state"] == "ended" and result["reason"] != "declined":
            return result
        raise MailboxError("Could not reach the Contacts mailbox.") from None
    result = _result(ident)
    if result:
        if result["state"] == "active":
            with _store() as data:
                if stored := data["contacts"].get(ident):
                    now = time.time()
                    stored.update(recent_until=now + RECENT_WINDOW, next_poll=now + PAIR_INTERVAL)
        _log(ident, result["state"])
    return result


def _check_state(contact, states, message):
    row = _row_for(_snapshots(), contact)
    if not row or _view(contact, row)["state"] not in states:
        raise Refused(message)
    return row["channel"]


def edit(ident, data):
    fields = _fields(data, editing=True)
    with _store() as store:
        contact = _contact(store, ident)
        instance_changed = fields.get("instance", contact["instance"]) != contact["instance"]
        # a message checked or approved under the old terms must not leave under the new ones
        if instance_changed or any(fields.get(key, contact.get(key)) != contact.get(key) for key in ("level", "never")):
            contact["revision"] += 1
        if instance_changed:
            contact["instance_since"] = time.time()   # the new instance reads only what came after (contact_read)
            for topic in contact["topics"]:
                if topic["documents"]:
                    topic.update(on=False, documents=[])
        contact.update(fields)
    result = _result(ident)
    if result:
        _log(ident, result["state"])
    return result


def block(ident, blocked):
    with _store() as data:
        contact = _contact(data, ident)
        _check_state(contact, {"active"} if blocked else {"blocked"},
                     "Only an active contact can be blocked." if blocked else "This contact is not blocked.")
        contact.update(blocked=blocked, next_poll=0)
        contact["revision"] += 1
    result = _result(ident)
    if result:
        _log(ident, result["state"])
    return result


def remove(ident):
    with _store() as data:
        contact = _contact(data, ident)
        row = _row_for(_snapshots(), contact)
        result = {**_view(contact, row), "state": "ended", "code": None, "invite": None, "reason": "removed"}
        contact.update(removing=True, next_poll=0, retry=0, topics=[])
        contact.pop("topics_request", None)
    _log(ident, "removing")
    # The durable intent remains if the mailbox is unavailable or another process has the link lock.
    _step(contact, time.time())
    return result


def _forget(contact):
    from . import contacts_messages

    ident = contact["id"]

    def guard():
        if not _data()["contacts"].get(ident, {}).get("removing"):
            raise Refused("This contact is no longer pending removal.")

    _link(guard).remove(contact.get("handle", ident))
    with _store() as data:
        contacts_messages.forget(ident)
        data["contacts"].pop(ident, None)
    _log(ident, "removed")


def _step(contact, now, *, read_messages=False):
    from . import contacts_messages

    ident = contact["id"]
    try:
        row = _row_for(_snapshots(), contact)
    except Refused:
        return
    before = _view(contact, row)
    activity = False
    failed = False
    try:
        if contact.get("removing"):
            _forget(contact)
            return
        if contact.get("creating"):
            _create(contact)
            _retire_replaced(ident)
        elif contact.get("pending_link"):
            _accept(contact)
        elif row and row["state"] == "active":
            link = _work_link(ident)
            try:
                result = link.sync(row["channel"])
                if contacts_messages._flush(ident):
                    link._send_queued(row["channel"])
            finally:
                contacts_messages._copy(ident, row["channel"], now)
            activity = bool(result["received"] or result["more"])
            if read_messages:
                from . import contacts_instance
                contacts_instance.deliver_pending(ident)
        elif row and row["channel"]:
            _work_link(ident).pairing_step(row["channel"])
    except (Busy, Refused):
        return
    except (ContactsError, MailboxError, ValueError):
        failed = True
    try:
        after = _view(contact, _row_for(_snapshots(), contact))
    except Refused:
        return
    activity = activity or (before["state"], before["reason"]) != (after["state"], after["reason"])
    if activity:
        _log(ident, after["state"])
    elif failed:
        _log(ident, "mailbox unavailable")
    with _store() as data:
        stored = data["contacts"].get(ident)
        if stored is None or bool(stored.get("removing")) != bool(contact.get("removing")):
            return
        if activity:
            stored["recent_until"] = now + RECENT_WINDOW
        retry = min(MAX_BACKOFF, max(PAIR_INTERVAL, stored.get("retry", 0) * 2)) if failed else 0
        delay = (IDLE_INTERVAL if after["state"] == "active" and stored.get("recent_until", 0) <= now
                 else PAIR_INTERVAL)
        next_poll = stored.get("next_poll")
        stored.update(retry=retry, next_poll=now + (retry or delay) if next_poll != 0 or failed else 0)


def _due(data, contact, row, now, interactive):
    if contact.get("removing"):
        return not interactive and now >= contact.get("next_poll", 0)
    if data["stopped"] or contact.get("blocked") or contact["instance"] not in core.instance_names():
        return False
    state = _view(contact, row)["state"]
    last = contact.get("last_poll", 0)
    if last <= now < last + SCREEN_INTERVAL:
        return False
    due = now < last or now >= contact.get("next_poll", 0)
    if interactive:
        return state in PAIRING and (not contact.get("retry") or due)
    return due and (
        state in PAIRING or state == "active" or contact.get("creating") or (row and row["state"] == "retiring")
    )


def _run_pass(interactive):
    from . import contacts_topics

    if not interactive and (_dir() / "operator.json").is_file():
        with _store() as data:
            if upgrade(data):
                core.log("contacts: moved to the instances answering (design 2)")
            for contact in data["contacts"].values():
                contacts_topics.refresh(contact)
    if _setting_up() or not ready():
        return
    try:
        snapshots = _snapshots()
    except Refused:
        return
    initial = _data()
    for ident, contact in initial["contacts"].items():
        now = time.time()
        row = _row_for(snapshots, contact)
        if not _due(initial, contact, row, now, interactive):
            continue
        with _store() as data:
            current = data["contacts"].get(ident)
            if not current or not _due(data, current, row, now, interactive):
                continue
            current["last_poll"] = now
            current["next_poll"] = now + PAIR_INTERVAL
        _step(current, now, read_messages=not interactive)
    if not interactive:
        from . import contacts_messages
        contacts_messages.send_alerts()


def busy():
    return _pass_lock.locked()


def tick(*, interactive=False):
    if not (_dir() / "operator.json").is_file() or not _pass_lock.acquire(blocking=False):
        return False

    def run():
        try:
            _run_pass(interactive)
        except Exception:
            core.log("contacts: background pass failed")
        finally:
            _pass_lock.release()

    try:
        threading.Thread(target=run, name="contacts", daemon=True).start()
    except BaseException:
        _pass_lock.release()
        raise
    return True
