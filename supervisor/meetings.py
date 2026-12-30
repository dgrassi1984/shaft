"""Supervisor-owned meeting metadata and resumable audio uploads."""
from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta
from fractions import Fraction
from pathlib import Path
from uuid import UUID

from . import core

CHUNK_SIZE = 2_097_152
MAX_CHUNK_SIZE = 8_388_608  # Existing uploads keep the chunk_size in their metadata.
SIDECAR_LIMIT = 65_536
COPY_SIZE = 256 * 1024
ID = r"m-[0-9]{8}-[0-9]{4}-[0-9a-f]{4}"
CHUNK_ROUTE = rf"/meetings/(?P<meeting_id>{ID})/chunk/(?P<index>[0-9]+)"
EXTENSIONS = ("m4a", "caf", "wav")
MODES = ("online", "inperson")
WORKER_TRANSITIONS = {"queued": ("processing",), "processing": ("queued", "ready", "failed"),
                      "ready": ("queued",), "failed": ("queued",)}
TRANSCRIPT_PAGE_SIZE = 200
SUGGESTION_SHARE = Fraction(2, 3)
"""Require a two-thirds majority so people seen across accounts seldom decide a filing."""


class Error(Exception):
    pass


class Invalid(Error):
    pass


class Missing(Error):
    pass


class Conflict(Error):
    pass


class TooLarge(Error):
    pass


def _root() -> Path:
    return core.SUP_DIR / "meetings"


@contextmanager
def _atomic_output(path: Path):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as out:
            yield out
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def _json_bytes(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _save(folder: Path, metadata: dict) -> None:
    with _atomic_output(folder / "meeting.json") as out:
        out.write(_json_bytes(metadata))


def _timestamp(value, key: str) -> str:
    try:
        if "T" in value:
            return datetime.fromisoformat(value).astimezone().isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    raise Invalid(f"{key} must be an ISO 8601 date and time.")


def _metadata(*, mode, started, device, ext, title="", ended=None, sidecar=None, account=None) -> dict:
    if mode not in MODES:
        raise Invalid("mode must be online or inperson.")
    if ext not in EXTENSIONS:
        raise Invalid("ext must be m4a, caf, or wav.")
    if not isinstance(device, str) or not device.strip():
        raise Invalid("device must be a non-empty string.")
    if not isinstance(title, str):
        raise Invalid("title must be a string.")
    if account is not None and (not isinstance(account, str) or not account.strip()):
        raise Invalid("account must be a non-empty alias or null.")
    started = _timestamp(started, "started")
    automatic = not title.strip()
    if automatic:
        # Named from the calendar event the recording overlaps when Listen takes it (listen_worker.calendar_event).
        title = "Meeting " + datetime.fromisoformat(started).astimezone().strftime("%-d %b %Y at %H:%M")
    return {
        "title": title, "title_auto": automatic, "created": datetime.now().astimezone().isoformat(timespec="microseconds"),
        "started": started, "ended": None if ended is None else _timestamp(ended, "ended"),
        "mode": mode, "device": device, "channels": sidecar.get("channels"), "account": account,
        # Created unfiled: Listen may file it from its calendar event (file_from_calendar). Never set on meetings
        # from before, whose operator may have unfiled them on purpose.
        **({"account_auto": True} if account is None else {}),
        "state": "uploading", "error": None, "size": None, "sha256": None, "ext": ext,
        "chunk_size": CHUNK_SIZE, "chunks_received": [], "processed_with": None,
    }


def _publish(metadata: dict, sidecar: bytes, source: Path | None = None) -> dict:
    root = _root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    prefix = datetime.fromisoformat(metadata["created"]).strftime("m-%Y%m%d-%H%M-")
    with tempfile.TemporaryDirectory(dir=root, prefix=".create-") as staging:
        folder = Path(staging)
        (folder / ".lock").touch(mode=0o600)
        with _atomic_output(folder / "sidecar.json") as out:
            out.write(sidecar)
        if source is None:
            (folder / "upload").mkdir()
        else:
            size, digest = _assemble(folder / f"audio.{metadata['ext']}", (source,))
            metadata.update(size=size, sha256=digest)
            _queue(metadata)
        while True:
            metadata["id"] = prefix + secrets.token_hex(2)
            _save(folder, metadata)
            try:
                os.replace(folder, root / metadata["id"])
            except OSError as e:
                if e.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
            else:
                return metadata


def create(data: dict) -> dict:
    sidecar = data.get("sidecar", {})
    if not isinstance(sidecar, dict):
        raise Invalid("sidecar must be a JSON object.")
    try:
        encoded = _json_bytes(sidecar)
    except (ValueError, RecursionError):
        raise Invalid("sidecar must be a JSON object with valid JSON values.") from None
    if len(encoded) > SIDECAR_LIMIT:
        raise TooLarge(f"sidecar must be at most {SIDECAR_LIMIT} bytes.")
    fields = ("mode", "started", "device", "ext", "title", "ended", "account")
    values = {key: data[key] for key in fields if key in data}
    for key in fields[:4]:
        if key not in values:
            raise Invalid(f"{key} is required.")
    metadata = _metadata(**values, sidecar=sidecar)
    if "expected_size" in data:
        expected_size = data["expected_size"]
        if type(expected_size) is not int or expected_size < 0:
            raise Invalid("expected_size must be a non-negative integer.")
        metadata["expected_size"] = expected_size
    try:
        _json_bytes(metadata)
    except UnicodeError:
        raise Invalid("Meeting fields must contain valid Unicode.") from None
    client_id = data.get("client_id")
    if client_id is None:
        return _publish(metadata, encoded)
    try:
        metadata["client_id"] = str(UUID(client_id))
    except (AttributeError, ValueError, TypeError):
        raise Invalid("client_id must be a UUID.") from None
    root = _root()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".create.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for folder in root.glob("m-*"):
            try:
                with _locked(folder.name) as (_, existing):
                    if existing.get("client_id") == metadata["client_id"]:
                        return existing
            except Missing:
                continue
        return _publish(metadata, encoded)


def _received(folder: Path) -> list[int]:
    return sorted(int(path.name) for path in (folder / "upload").iterdir() if not path.name.startswith("."))


@contextmanager
def _locked(meeting_id: str):
    if re.fullmatch(ID, meeting_id) is None:
        raise Missing("No such meeting.")
    folder = _root() / meeting_id
    lock_path = folder / ".lock"
    try:
        lock = lock_path.open("rb")
    except FileNotFoundError:
        raise Missing("No such meeting.") from None
    with lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if not os.path.samestat(os.fstat(lock.fileno()), lock_path.stat()):
                raise Missing("No such meeting.")
            metadata = json.loads((folder / "meeting.json").read_bytes())
        except FileNotFoundError:
            raise Missing("No such meeting.") from None
        if metadata["state"] == "uploading":
            # The rename of a chunk may have succeeded before the metadata write.
            metadata["chunks_received"] = _received(folder)
        yield folder, metadata


def get(meeting_id: str) -> dict:
    with _locked(meeting_id) as (_, metadata):
        return metadata


def list_meetings() -> list[dict]:
    root = _root()
    rows = []
    if root.exists():
        for folder in root.iterdir():
            if re.fullmatch(ID, folder.name):
                try:
                    rows.append(get(folder.name))
                except Missing:
                    continue  # Deleted after it was listed.
    return sorted(rows, key=lambda row: (datetime.fromisoformat(row["created"]), row["id"]), reverse=True)


_COUNT_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}
"""Each meeting's (mtime, size) of meeting.json -> metadata, so a poll stats the folder instead of parsing it."""


def _count_rows() -> list[dict]:
    """Read atomic metadata without meeting locks; skip unreadable meetings."""
    rows = []
    seen = set()
    try:
        folders = [folder for folder in _root().iterdir() if re.fullmatch(ID, folder.name)]
    except OSError:
        folders = []  # No meetings yet.
    for folder in folders:
        path = folder / "meeting.json"
        try:
            stat = path.stat()
            key = (stat.st_mtime_ns, stat.st_size)
            cached = _COUNT_CACHE.get(folder.name)
            if cached is None or cached[0] != key:
                metadata = json.loads(path.read_bytes())
                if not isinstance(metadata, dict):
                    continue
                if isinstance(metadata.get("title"), str):
                    metadata["title"].encode()  # A damaged title must not break the response's UTF-8 encoding.
                cached = (key, {**metadata, "id": folder.name})
                _COUNT_CACHE[folder.name] = cached
        except (OSError, ValueError, RecursionError):
            continue
        seen.add(folder.name)
        rows.append(cached[1])
    for gone in set(_COUNT_CACHE) - seen:
        _COUNT_CACHE.pop(gone, None)
    return rows


def waiting_meetings(rows=None) -> list[dict]:
    """Ready meetings that need filing or still have recent voices to name."""
    since = datetime.now().astimezone() - timedelta(days=core.WAITING_QUESTION_DAYS)
    waiting = []
    for row in _count_rows() if rows is None else rows:
        if row.get("state") != "ready":
            continue
        unfiled = row.get("account") is None
        at = row.get("ready_at") or row.get("ended") or row.get("created")
        try:
            recent = datetime.fromisoformat(at).astimezone() >= since
        except (ValueError, TypeError, OverflowError, OSError):
            recent = False
            at = None
        voices = 0
        if recent and row.get("names_left") is not True:
            voices = unnamed_speakers(row) or 0
        if unfiled or voices:
            title = row.get("title")
            if not isinstance(title, str) or not title.strip():
                title = "Untitled meeting"
            waiting.append({"id": row["id"], "title": title, "at": at,
                            "unfiled": unfiled, "voices": voices})
    return waiting


def counts() -> dict:
    """The sidebar's Meetings marks, read without locks on every poll."""
    rows = _count_rows()
    waiting = waiting_meetings(rows)
    return {"processing": sum(row.get("state") in ("queued", "processing") for row in rows),
            "unfiled": sum(row["unfiled"] for row in waiting), "waiting": len(waiting)}


_UNNAMED_CACHE: dict[str, tuple[tuple[int, int], int | None]] = {}
"""Each meeting's (mtime, size) of transcript.json -> its voices without a name, as _COUNT_CACHE: a polled list stats
the transcripts instead of parsing them."""


def unnamed_speakers(metadata: dict) -> int | None:
    """How many voices of the published transcript have no name, or None when there is no transcript to count in (or it
    cannot be read: it must never fail the list). Read without the meeting lock: transcript.json is only ever replaced
    whole. A read that a deletion overtakes may leave its small entry behind; meeting ids are never used again."""
    if not is_published(metadata):
        return None
    meeting_id = metadata["id"]
    path = _root() / meeting_id / "transcript.json"
    try:
        stat = path.stat()
        key = (stat.st_mtime_ns, stat.st_size)
        cached = _UNNAMED_CACHE.get(meeting_id)
        if cached is not None and cached[0] == key:
            return cached[1]
        data = path.read_bytes()
    except OSError:
        return None  # Tried again at the next poll.
    try:
        count = sum(not speaker.get("name") for speaker in json.loads(data)["speakers"].values())
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        count = None
    _UNNAMED_CACHE[meeting_id] = (key, count)
    return count


def _account_alias(alias, *, configured=True) -> str:
    from . import google

    if not isinstance(alias, str) or not google.ALIAS_RE.fullmatch(alias):
        raise Invalid("account must be a Google account alias.")
    if configured and not google.account(alias):
        raise Invalid("Choose a configured Google account alias.")
    return alias


def update(meeting_id: str, changes: dict) -> dict:
    if "leave_unnamed" in changes:
        leave = changes["leave_unnamed"]
        if len(changes) != 1 or type(leave) is not bool:
            raise Invalid("Supply leave_unnamed: true or false on its own.")
        with _locked(meeting_id) as (folder, metadata):
            if leave:
                if metadata["state"] != "ready" or not unnamed_speakers(metadata):
                    raise Conflict("This meeting is not ready or has no unnamed voices.")
                metadata["names_left"] = True
            else:
                metadata.pop("names_left", None)
            _save(folder, metadata)
            return metadata
    if "dismiss_account_suggestion" in changes:
        if len(changes) != 1 or changes["dismiss_account_suggestion"] is not True:
            raise Invalid("Supply dismiss_account_suggestion: true on its own.")
        with _locked(meeting_id) as (folder, metadata):
            if not (suggestion := metadata.pop("account_suggestion", None)):
                raise Conflict("This meeting has no account suggestion.")
            metadata["account_suggestion_dismissed"] = suggestion["account"]
            _save(folder, metadata)
            return metadata
    if not changes or changes.keys() - {"account", "title", "vocabulary", "others"}:
        raise Invalid("Supply account, title, vocabulary, others, or a mix of them.")
    if "vocabulary" in changes and (not isinstance(changes["vocabulary"], str) or len(changes["vocabulary"]) > 500
                                    or any(c in changes["vocabulary"] for c in "\r\n\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")):
        raise Invalid("vocabulary must be one line of at most 500 characters: names and terms, comma-separated.")
    if "others" in changes and changes["others"] is not None and (type(changes["others"]) is not int
                                                                 or not 1 <= changes["others"] <= 30):
        raise Invalid("others must be the number of people besides you (1–30), or null for any.")
    if "account" in changes and changes["account"] is not None:
        _account_alias(changes["account"])
    if "title" in changes and not isinstance(changes["title"], str):
        raise Invalid("title must be a string.")
    try:
        _json_bytes(changes)
    except UnicodeError:
        raise Invalid("Meeting fields must contain valid Unicode.") from None
    with _locked(meeting_id) as (folder, metadata):
        return _apply_update(folder, metadata, changes)


def _apply_update(folder, metadata, changes):
    account_changed = "account" in changes and changes["account"] != metadata["account"]
    metadata.update(changes)
    if "account" in changes:
        if metadata["account"] is not None:
            metadata.pop("account_suggestion", None)
        metadata.pop("account_auto", None)  # the operator's filing, unfiled included, is never redone by Listen
    if "title" in changes:
        metadata["title_auto"] = False  # the operator's title is never replaced by the calendar's
        metadata.pop("title_from", None)
    if account_changed and (metadata["state"] == "ready" or "notified" in metadata):
        metadata["notification_owed"] = True
    _save(folder, metadata)
    if metadata["state"] == "ready" and _notification_owed(metadata):
        _deliver(folder, metadata, json.loads((folder / "transcript.json").read_bytes()))
    return metadata


def _file_suggested(meeting_id):
    with _locked(meeting_id) as (folder, metadata):
        if not (suggestion := metadata.get("account_suggestion")):
            raise Conflict("This meeting has no account suggestion.")
        return _apply_update(folder, metadata, {"account": _account_alias(suggestion["account"])})


def change_grant(name: str, action: str, alias: str | None) -> list[dict]:
    core.instance_root(name)
    was = core.meetings_grants(name)
    if alias is not None:
        _account_alias(alias, configured=action == "grant")
    with core._grant_lock(name, "meetings"):
        grants = [g for g in was if g["account"] != alias]
        if action == "grant":
            grants.append({"account": alias})
        return core.set_meetings_grants(name, grants, was=was,
                                        named={"account": alias} if action == "grant" else None)


def delete(meeting_id: str) -> None:
    with _locked(meeting_id) as (folder, _):
        _delete_folder(folder)


def delete_audio(meeting_id: str) -> dict:
    with _locked(meeting_id) as (folder, metadata):
        if metadata["state"] not in ("ready", "failed"):
            raise Conflict("Only ready or failed meetings can have their audio deleted.")
        if metadata.get("audio_deleted"):
            return metadata
        upload = folder / "upload"
        if upload.exists():
            shutil.rmtree(upload)
        (folder / f"audio.{metadata['ext']}").unlink(missing_ok=True)
        metadata["audio_deleted"] = datetime.now().astimezone().isoformat(timespec="microseconds")
        _save(folder, metadata)
        return metadata


def _require_audio(folder: Path, metadata: dict) -> Path:
    if metadata.get("audio_deleted"):
        raise Conflict("This meeting's audio was deleted.")
    audio = folder / f"audio.{metadata['ext']}"
    if not audio.is_file():
        raise Conflict("This meeting's audio file is missing.")
    return audio


def _delete_folder(folder: Path) -> None:
    with tempfile.TemporaryDirectory(dir=folder.parent, prefix=".delete-") as trash:
        os.replace(folder, Path(trash) / folder.name)
        _UNNAMED_CACHE.pop(folder.name, None)


def upload_status(metadata: dict) -> dict:
    return {"received": metadata["chunks_received"], "chunk_size": metadata["chunk_size"]}


def put_chunk(meeting_id: str, index: int, source, length: int) -> list[int]:
    with _locked(meeting_id) as (folder, metadata):
        if metadata["state"] != "uploading":
            raise Conflict("This meeting is no longer uploading.")
        if length > metadata["chunk_size"]:
            raise TooLarge(f"A chunk can be at most {metadata['chunk_size']} bytes.")
        if index < 0 or length < 0:
            raise Invalid("Chunk index and length must be non-negative.")
        upload = folder / "upload"
        fd, name = tempfile.mkstemp(dir=upload, prefix=".tmp-")
    tmp = Path(name)
    try:
        # A slow body must not hold up meeting requests. Only complete chunks get numbered names.
        with os.fdopen(fd, "wb") as out:
            remaining = length
            while remaining:
                block = source.read(min(remaining, COPY_SIZE))
                if not block:
                    raise Invalid("The chunk ended before its declared length.")
                out.write(block)
                remaining -= len(block)
        with _locked(meeting_id) as (folder, metadata):
            if metadata["state"] != "uploading":
                raise Conflict("This meeting is no longer uploading.")
            os.replace(tmp, upload / str(index))
            metadata["chunks_received"] = _received(folder)
            _save(folder, metadata)
            return metadata["chunks_received"]
    except BaseException:
        # Serialize unlink with finish removing upload/. Delete cleans up the moved directory itself.
        with _locked(meeting_id) as (_, metadata):
            tmp.unlink(missing_ok=True)
            if metadata["state"] != "uploading":
                raise Conflict("This meeting is no longer uploading.") from None
        raise


def _assemble(path: Path, parts, *, expected: tuple[int, str] | None = None) -> tuple[int, str]:
    size = 0
    digest = hashlib.sha256()
    with _atomic_output(path) as out:
        for part in parts:
            with part.open("rb") as source:
                while block := source.read(COPY_SIZE):
                    size += len(block)
                    out.write(block)
                    digest.update(block)
        sha256 = digest.hexdigest()
        if expected is not None:
            if size != expected[0]:
                raise Conflict(f"Audio size is {size} bytes. Expected {expected[0]}.")
            if sha256 != expected[1]:
                raise Conflict("The audio SHA-256 does not match.")
    return size, sha256


def finish(meeting_id: str, *, size=None, sha256=None, chunks=None) -> dict:
    if type(size) is not int or size < 0:
        raise Invalid("size must be a non-negative integer.")
    if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-fA-F]{64}", sha256) is None:
        raise Invalid("sha256 must be a 64-digit hexadecimal string.")
    if type(chunks) is not int or chunks < 0:
        raise Invalid("chunks must be a non-negative integer.")
    sha256 = sha256.lower()
    with _locked(meeting_id) as (folder, metadata):
        upload = folder / "upload"
        if metadata["state"] == "uploading":
            received = metadata["chunks_received"]
            for index, stored in enumerate(received[:chunks]):
                if index != stored:
                    raise Conflict(f"Chunk {index} is missing.")
            if len(received) < chunks:
                raise Conflict(f"Chunk {len(received)} is missing.")
            if len(received) > chunks:
                # A stale finish that describes fewer chunks would assemble a prefix and delete the rest (review
                # 2026-11-25): refuse it and keep every chunk.
                raise Conflict(f"Chunk {chunks} and later were sent, but finish names {chunks} chunk(s).")
            parts = (upload / str(index) for index in range(chunks))
            _assemble(folder / f"audio.{metadata['ext']}", parts, expected=(size, sha256))
            metadata.update(size=size, sha256=sha256, chunks_received=received[:chunks])
            _queue(metadata)
            _save(folder, metadata)
            if metadata["state"] == "failed":
                tell_operator(metadata)
        elif (metadata["size"], metadata["sha256"], len(metadata["chunks_received"])) != (size, sha256, chunks):
            raise Conflict("This meeting is no longer uploading.")
        if upload.exists():
            shutil.rmtree(upload)
        return metadata


def name_from_calendar(meeting_id: str, title: str, account: str | None) -> None:
    """Give an automatically titled meeting its calendar event's title, read while it was filed under `account`:
    not if the operator titled it, or filed it elsewhere, meanwhile (a title from one account's calendar must not
    reach the watchers of another)."""
    with _locked(meeting_id) as (folder, metadata):
        if metadata.get("title_auto") and metadata.get("account") == account:
            metadata.update(title=title, title_auto=False, title_from="calendar")
            _save(folder, metadata)


def link_event(meeting_id: str, key: str) -> None:
    """Keep the key of the calendar event Listen matched (event_threads.key): once the meeting is ready, the thread
    an instance prepared for that event is asked for its outcome (event_threads.meeting_ready)."""
    with _locked(meeting_id) as (folder, metadata):
        if key and metadata.get("event_key") != key:
            metadata["event_key"] = key
            _save(folder, metadata)


def file_from_calendar(meeting_id: str, alias: str) -> bool:
    """File an unfiled meeting under the account whose calendar holds its event (review 2026-11-27: with two Google
    accounts the apps file nothing, so every meeting stayed invisible to every instance until filed by hand). Never
    over the operator's own filing, an unfiled choice included. Runs before Listen finishes, so the ready note goes to
    that account's watchers."""
    with _locked(meeting_id) as (folder, metadata):
        if metadata.get("account") is None and metadata.get("account_auto"):
            try:
                _account_alias(alias)
            except Invalid:
                return False                       # no longer configured: stays unfiled, as before
            metadata.update(account=alias, account_from="calendar")
            metadata.pop("account_suggestion", None)
            _save(folder, metadata)
            return True
        return False


def set_progress(meeting_id: str, progress: dict) -> None:
    with _locked(meeting_id) as (folder, metadata):
        if metadata["state"] == "processing":
            metadata["progress"] = {**progress, "updated": datetime.now().astimezone().isoformat()}
            _save(folder, metadata)


def set_state(meeting_id: str, state: str, error=None, processed_with=None) -> None:
    with _locked(meeting_id) as (folder, metadata):
        current = metadata["state"]
        if current not in WORKER_TRANSITIONS or state not in (*WORKER_TRANSITIONS[current], current):
            raise Conflict(f"Cannot move a meeting from {current} to {state}.")
        metadata.update(state=state, error=error, processed_with=processed_with)
        metadata.pop("progress", None)
        _save(folder, metadata)
    if state == "failed" and current != "failed":
        tell_operator(metadata)


def tell_operator(metadata: dict, speakers: dict | None = None) -> None:
    """A push to the operator's paired devices: the meeting is ready (who spoke, and how many voices still need a
    name) or it failed (why). Tapping it opens the meeting in the apps. Never raises: the state is saved either way."""
    from . import webpush
    title = " ".join(str(metadata.get("title") or metadata["id"]).split())[:120]
    if metadata["state"] == "ready":
        rows = list((speakers or {}).values())
        named = sorted({row["name"] for row in rows if row.get("name")})
        unknown = sum(1 for row in rows if not row.get("name"))
        parts = [", ".join(named) if named else "No speaker recognised yet"]
        if unknown:
            parts.append(f"{unknown} voice{'s' if unknown != 1 else ''} to name")
        if not metadata.get("account"):
            suggestion = metadata.get("account_suggestion")
            parts.append(f'unfiled — suggested {suggestion["account"]}' if suggestion else "unfiled")
        if metadata.get("warnings"):
            parts.append("recording incomplete")
        event = {"title": f"Meeting ready: {title}", "body": " · ".join(parts)}
    else:
        error = " ".join(str(metadata.get("error") or "no reason recorded").split())
        event = {"title": f"Meeting failed: {title}", "body": error[:300]}
    try:
        webpush.notify({**event, "url": webpush.meeting_url(metadata["id"]), "tag": f"meeting-{metadata['id']}", "cid": None})
    except Exception as e:
        core.log(f"meetings: {metadata['id']}: push to the operator failed ({type(e).__name__}: {e})")


def reprocess(meeting_id: str) -> dict:
    with _locked(meeting_id) as (folder, metadata):
        if metadata.get("audio_deleted"):
            raise Conflict("This meeting's audio was deleted, so it cannot be processed again.")
        if metadata["state"] not in ("ready", "failed"):
            raise Conflict("Only ready or failed meetings can be reprocessed.")
        _require_audio(folder, metadata)
        if metadata["state"] == "ready":
            metadata.setdefault("notified", [])  # Already ready before watches were introduced.
            metadata["published"] = True  # Preserve access for older meetings once they leave ready.
        metadata.pop("worker_crashes", None)
        metadata.update(processed_with=None)
        _queue(metadata)
        _save(folder, metadata)
        return metadata


def _queue(metadata: dict) -> None:
    """Queue a meeting for Listen, or, when this server has no Listen worker set up, fail it saying so: queued with
    no worker it would wait forever with no word (issue #58). Its audio is kept; `shaft listen on` queues it again
    (requeue_waiting)."""
    from . import listen_setup
    reason = listen_setup.missing()
    metadata.pop("progress", None)
    if reason is None:
        metadata.pop("waiting_for_listen", None)
        metadata.update(state="queued", error=None)
    else:
        metadata.update(state="failed", error=reason, waiting_for_listen=True)


def requeue_waiting() -> list[str]:
    """Queue again every meeting failed only because no Listen worker was set up (`shaft listen on` calls it once the
    worker runs); returns their ids."""
    done = []
    for row in list_meetings():
        if row["state"] != "failed" or not row.get("waiting_for_listen"):
            continue
        try:
            with _locked(row["id"]) as (folder, metadata):
                if (metadata["state"] == "failed" and metadata.get("waiting_for_listen")
                        and not metadata.get("audio_deleted")):
                    _queue(metadata)
                    if metadata["state"] == "queued":   # still not set up: left as it was
                        _save(folder, metadata)
                        done.append(metadata["id"])
        except Missing:   # deleted since it was listed: the others are still queued (review 2026-11-28)
            continue
    return done


def recover_processing(meeting_id: str) -> None:
    with _locked(meeting_id) as (folder, metadata):
        if metadata["state"] == "processing":
            crashes = metadata.get("worker_crashes", 0) + 1
            retry = crashes < 2
            metadata.update(worker_crashes=crashes, state="queued" if retry else "failed",
                            error=None if retry else "worker stopped while processing")
            metadata.pop("progress", None)
            _save(folder, metadata)
            if not retry:
                tell_operator(metadata)


def complete_processing(meeting_id: str, transcript: dict, markdown: str) -> None:
    with _locked(meeting_id) as (folder, metadata):
        _complete_processing(folder, metadata, transcript, markdown)


def _write_transcript(folder: Path, transcript: dict, markdown: str) -> None:
    with _atomic_output(folder / "transcript.json") as out, _atomic_output(folder / "transcript.md") as md:
        out.write(_json_bytes(transcript))
        md.write(markdown.encode())


def _recognised(transcript):
    return {s["person"]: s["name"] for s in transcript["speakers"].values()
            if isinstance(s.get("person"), str) and s["person"] and isinstance(s.get("name"), str)}


def _online_mic_people(metadata, transcript):
    if metadata.get("mode") != "online":
        return set()
    return {pid for speaker in transcript["speakers"].values()
            if speaker.get("channel") == 1 and isinstance(pid := speaker.get("person"), str) and pid}


def _refresh_suggestion(folder, metadata, transcript):
    """Read peers' atomic files under this meeting's lock without nesting locks.

    Online microphone speakers are on the operator's side and can recur across accounts.
    Exclude their identities from all votes, even when an unpublished transcript identifies them.
    """
    metadata.pop("account_suggestion", None)
    if metadata["account"] is not None or not transcript.get("speakers"):
        return
    people = _recognised(transcript)
    if not people:
        return
    from . import google
    operator_side = _online_mic_people(metadata, transcript)
    filed_matches = []
    for peer in folder.parent.iterdir():
        if peer == folder or not re.fullmatch(ID, peer.name):
            continue
        try:
            row = json.loads((peer / "meeting.json").read_bytes())
            peer_transcript = json.loads((peer / "transcript.json").read_bytes())
            operator_side.update(_online_mic_people(row, peer_transcript))
            alias = row["account"]
            if not isinstance(alias, str) or not google.ALIAS_RE.fullmatch(alias) or not is_published(row):
                continue
            matches = people.keys() & _recognised(peer_transcript)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            continue
        if matches:
            filed_matches.append((alias, matches))
    people = {pid: name for pid, name in people.items() if pid not in operator_side}
    counts = {pid: Counter() for pid in people}
    support = Counter()
    for alias, matches in filed_matches:
        eligible = matches - operator_side
        if eligible:
            support[alias] += 1
        for pid in eligible:
            counts[pid][alias] += 1
    scores = Counter()
    for history in counts.values():
        total = history.total()
        for alias, n in history.items():
            scores[alias] += Fraction(n, total)
    if not scores:
        return
    alias, score = scores.most_common(1)[0]
    share = score / scores.total()
    if share < SUGGESTION_SHARE or support[alias] < 2 or alias == metadata.get("account_suggestion_dismissed"):
        return
    evidence = [{"name": name, "meetings": counts[pid][alias]} for pid, name in people.items() if counts[pid][alias]]
    evidence.sort(key=lambda p: (-p["meetings"], p["name"]))
    metadata["account_suggestion"] = {"account": alias, "people": evidence, "share": float(share)}


def _complete_processing(folder: Path, metadata: dict, transcript: dict, markdown: str) -> None:
    if metadata["state"] != "processing":
        raise Conflict("This meeting is no longer processing.")
    _write_transcript(folder, transcript, markdown)
    first_ready = "notified" not in metadata
    if first_ready:
        metadata["notified"] = None                 # owed: delivered below, or at the worker's next start
    metadata.update(state="ready", published=True, warnings=transcript.get("warnings", []),
                    error=None, processed_with=transcript["processed_with"],
                    ready_revision=secrets.token_hex(16),
                    ready_at=datetime.now().astimezone().isoformat(timespec="microseconds"))
    metadata.pop("names_left", None)
    metadata.pop("progress", None)
    _refresh_suggestion(folder, metadata, transcript)
    _save(folder, metadata)
    tell_operator(metadata, transcript.get("speakers"))
    if _notification_owed(metadata):
        _deliver(folder, metadata, transcript)


def _notification_owed(metadata: dict) -> bool:
    return metadata.get("notified", []) is None or metadata.get("notification_owed", False)


def _deliver(folder: Path, metadata: dict, transcript: dict) -> None:
    """Keep prior recipients when sending a ready note after filing under a new account."""
    from . import watch

    notified = metadata.get("notified") or []
    notified.extend(watch.meeting_ready(metadata, transcript))
    try:   # the thread an instance prepared for this meeting's event, when it has one (event_threads)
        from . import event_threads
        event_threads.meeting_ready(metadata)
    except Exception as e:
        core.log(f"meetings: {metadata['id']}: event thread not told ({type(e).__name__}: {e})")
    metadata["notified"] = notified
    metadata.pop("notification_owed", None)
    _save(folder, metadata)


def deliver_owed() -> None:
    """Send ready notes left pending by an interrupted processing or filing operation."""
    for row in list_meetings():
        if row["state"] == "ready" and _notification_owed(row):
            try:
                with _locked(row["id"]) as (folder, metadata):
                    if metadata["state"] == "ready" and _notification_owed(metadata):
                        _deliver(folder, metadata, json.loads((folder / "transcript.json").read_bytes()))
            except Missing:
                continue


def is_published(metadata: dict) -> bool:
    state = metadata["state"]
    return state == "ready" or (metadata.get("published") is True and state in (*WORKER_TRANSITIONS, "uploading"))


def has_transcript(metadata: dict) -> bool:
    try:
        return is_published(metadata) and (_root() / metadata["id"] / "transcript.json").is_file()
    except OSError:
        return False


def detail(meeting_id: str, page: int) -> dict:
    with _locked(meeting_id) as (folder, metadata):
        if not is_published(metadata):
            return metadata
        try:
            transcript = json.loads((folder / "transcript.json").read_bytes())
        except FileNotFoundError:
            return metadata
        segments = transcript["segments"]
        first = (page - 1) * TRANSCRIPT_PAGE_SIZE
        metadata["transcript"] = {**transcript, "segments": segments[first:first + TRANSCRIPT_PAGE_SIZE],
                                  "page": page, "total_segments": len(segments)}
        return metadata


def _escape_markdown_inline(text: str) -> str:
    return re.sub(r"([\\*_`\[\]<>])", r"\\\1", text)


def _transcript_document(meeting_id: str) -> tuple[str, str, list[str], list[tuple[str, str | None, str]]]:
    from .listen_pipeline import _clock

    with _locked(meeting_id) as (folder, metadata):
        if not is_published(metadata):
            raise Missing("No published transcript for this meeting.")
        try:
            transcript = json.loads((folder / "transcript.json").read_bytes())
        except FileNotFoundError:
            raise Missing("No published transcript for this meeting.") from None

    title = " ".join(metadata["title"].splitlines()).strip() or "Untitled meeting"
    started = datetime.fromisoformat(metadata["started"]).astimezone()
    date = started.strftime("%-d %b %Y, %H:%M")
    segments = sorted(transcript["segments"], key=lambda row: row["start"])
    gaps = transcript["gaps"]
    if metadata.get("ended"):
        ended = datetime.fromisoformat(metadata["ended"]).astimezone()
        date += ended.strftime("–%H:%M")
        seconds = (ended - started).total_seconds()
    else:
        seconds = max((row["end"] for row in (*segments, *gaps)), default=0)
    hours, minutes = divmod(max(0, int(seconds)) // 60, 60)
    duration = f"{hours} h {minutes:02} m" if hours else f"{minutes} m" if minutes else "under 1 m"
    mode = "Online" if metadata["mode"] == "online" else "In person"
    facts = [date, duration, mode]
    if account := metadata.get("account"):
        facts.append(account)

    names = {}
    lines: list[tuple[float, str, str | None, str]] = []
    for row in segments:
        label = row["speaker"]
        name = names.setdefault(label, transcript["speakers"].get(label, {}).get("name") or f"Speaker {label}")
        spoken = " ".join(row["text"].splitlines()).strip()
        lines.append((row["start"], _clock(row["start"]), name, spoken))
    lines.extend((gap["start"], f'{_clock(gap["start"])}–{_clock(gap["end"])}', None, gap["reason"])
                 for gap in gaps)
    lines.sort(key=lambda line: line[0])
    return title, " · ".join(facts), list(names.values()), [
        (time, name, content) for _, time, name, content in lines
    ]


def markdown_document(meeting_id: str) -> str:
    title, facts, names, lines = _transcript_document(meeting_id)
    title = _escape_markdown_inline(title).replace("#", r"\#")
    speakers = ", ".join(map(_escape_markdown_inline, names))
    paragraphs = [f"# {title}", facts, f"**Speakers:** {speakers}".rstrip()]
    for time, name, content in lines:
        if name is None:
            paragraphs.append(f"_[gap {time}: {content}]_")
            continue
        spoken = _escape_markdown_inline(content)
        spoken = re.sub(r"^(?:[#-]|[0-9]+\.(?= ))", lambda m: (
            m[0][:-1] + "\\" + m[0][-1]), spoken)
        paragraphs.append(f"**{time} {_escape_markdown_inline(name)}:** {spoken}")
    return "\n\n".join(paragraphs) + "\n"


def text_document(meeting_id: str) -> str:
    title, facts, names, lines = _transcript_document(meeting_id)
    speakers = " ".join(", ".join(names).splitlines())
    header = f"{title}\n{facts}\n\nSpeakers: {speakers}".rstrip()
    body = []
    for time, name, content in lines:
        line = f"[gap {time}: {content}]" if name is None else f"[{time}] {name}: {content}"
        body.append(" ".join(line.splitlines()))
    return "\n\n".join([header, "\n".join(body)] if body else [header]) + "\n"


def import_audio(source: Path, *, title: str | None, mode: str) -> dict:
    if not source.is_file():
        raise Invalid("Choose a local audio file.")
    metadata = _metadata(mode=mode, started=datetime.now().isoformat(), device="import",
                         ext=source.suffix.lower().removeprefix("."), title=source.stem if title is None else title,
                         sidecar={})
    return _publish(metadata, b"{}", source)


def command(args) -> int:
    import sys

    try:
        if args.action == "list":
            rows = list_meetings()
            if args.json:
                print(json.dumps({"meetings": rows}))
            else:
                for row in rows:
                    print(f"{row['id']}  {row['state']}  {row['title']}")
            return 0
        if args.action in ("grant", "revoke"):
            result = {"meetings": change_grant(args.name, args.action, args.alias)}
            line = ", ".join(g["account"] or "(unfiled)" for g in result["meetings"]) or "No meeting grants."
        elif args.action == "file":
            result = _file_suggested(args.id) if args.suggested else update(args.id, {"account": args.alias})
            line = f'Filed {args.id} under {result["account"]}.'
        elif args.action == "proposals":
            from . import meeting_proposals

            result = {"proposals": meeting_proposals.pending()}
            line = json.dumps(result, indent=2)
        elif args.action == "delete":
            from . import meetings_delete
            result = meetings_delete.delete(args.id, forget_voices=args.forget_voices)
            line = f"Deleted {args.id}."
        elif args.action == "delete-audio":
            result = delete_audio(args.id)
            line = f"Deleted audio for {args.id}."
        elif args.action == "name":
            from . import speakers
            result = speakers.name_label(args.id, args.label, args.name)
            line = result["name"]
        else:
            result = (get(args.id) if args.action == "show"
                      else reprocess(args.id) if args.action == "reprocess"
                      else import_audio(Path(args.file), title=args.title, mode=args.mode))
            line = (json.dumps(result, indent=2) if args.action == "show"
                    else f"Queued {result['id']}." if result["state"] == "queued"
                    else f"Kept {result['id']}, not queued: {result['error']}")
    except (Error, OSError, core.StaleSetting) as e:
        if args.json:
            print(json.dumps({"ok": False, "error": str(e)}))
        else:
            print(e, file=sys.stderr)
        return 1
    print(json.dumps(result) if args.json else line)
    return 0
