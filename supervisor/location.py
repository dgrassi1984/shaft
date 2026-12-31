"""The operator's location, as his iPhone and Mac share it, for the instances he lets see it.

The SHAFT iPhone app (Settings › Location) reports the places he arrives at and leaves (iOS visits) and larger moves
(the significant-change service), reverse-geocoded on the phone; the Mac app reports its larger moves only (macOS has
no visits): POST /app/v1/location. Each row keeps which kind of device sent it (`source`), and an instance is told when
a report came from the Mac, which may sit at home while he is out. One supervisor-owned store,
.supervisor/location/history.json, outside instances/: rows kept SHAFT_LOCATION_DAYS, pruned at every read and write
(an expired row is never shown, in a replay either), all of it deleted when he turns sharing off (DELETE
/app/v1/location) or runs `shaft location forget`.

Reports can fire arrival and departure reminders. Car connections can fire car reminders.
The latest iPhone background-sharing status and car connection are stored separately from location fixes. The
connection is kept only while an instance may see his location, for CAR_KEPT. A deletion leaves its time behind, and
nothing that happened before it is kept or acted on, whenever it arrives.

An instance sees it only while the operator's switch for it is on (core.location_enabled, `shaft location <n> on`, the
apps' Access settings), and only as context: the broker's GET /location (not a tool, it costs no call) answers `text()`,
which its prompt's "Now" section and a conversation's per-reply context show. A trial replay sees what was known at its
cycle's start; a battery exam sees nothing. The supervisor never calls a geocoder and never logs a coordinate."""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta

from . import core
from .core import knob

KINDS = ("arrived", "left", "moved")
BACKGROUND_STATES = ("on", "off", "permission")
FIELDS = {"latitude", "longitude", "accuracy_m", "at", "kind", "arrived_at", "place"}
PLACE_FIELDS = ("name", "address", "locality", "country")
PLACE_CHARS = 200
DEVICE_CHARS = 80
MAX_ROWS = 5000
AHEAD = timedelta(minutes=5)      # a phone's clock a little ahead is accepted; a report from the future is not
CAR_KEPT = timedelta(hours=24)
EARLIER = timedelta(hours=12)     # the places before the last one an instance is shown
EARLIER_ROWS = 3


def _days(s: str) -> int:
    n = int(s)
    if n < 1:
        raise ValueError(f"must be 1 day or more, not {s!r}")
    return n


DAYS, _ = knob("SHAFT_LOCATION_DAYS", "7", _days, "days the server keeps the operator's location reports "
               "(the apps' Settings › Location)", group="Runs and conversations", services=("api", "runs"))


class Refused(ValueError):
    """A report the store refuses: its message says why."""


def _dir():
    return core.SUP_DIR / "location"


@contextmanager
def _locked():
    """The store's folder, under an exclusive lock across processes. A writer's temporary copy left by
    one that died before its rename is deleted here: under the lock, no other writer has one open."""
    folder = _dir()
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for prefix in (".history-", ".background-", ".car-", ".forgotten-"):
            for stale in folder.glob(prefix + "*"):
                stale.unlink(missing_ok=True)
        if (folder / "car.json").exists() and car() is None:   # expired, or unreadable
            (folder / "car.json").unlink(missing_ok=True)
        yield folder


def forgotten(at: datetime) -> bool:
    """It happened before his last deletion: a report the phone sent late must not bring any of it back."""
    try:
        return at <= _instant(json.loads((_dir() / "forgotten.json").read_text())["at"])
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError) as e:
        core.log(f"location: time of the last deletion unreadable: {type(e).__name__}")
        return False


def _write(path, data: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _instant(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def _fresh(rows: list[dict], now: datetime) -> list[dict]:
    """The rows received within DAYS of `now` (wall-clock), by receipt instant, at most MAX_ROWS."""
    cutoff = now - timedelta(days=DAYS)
    kept = [r for r in rows if _instant(r["received_at"]) >= cutoff]
    return sorted(kept, key=lambda r: _instant(r["received_at"]))[-MAX_ROWS:]


@contextmanager
def _store(write: bool = False):
    """The unexpired rows, by receipt, under the lock; written back atomically when `write` or when expired rows left."""
    with _locked() as folder:
        path = folder / "history.json"
        try:
            rows = json.loads(path.read_text()).get("reports", [])
        except FileNotFoundError:
            rows = []
        except (OSError, ValueError, AttributeError) as e:   # never silently start over on a store it could not read
            raise RuntimeError(f"location store {path} unreadable: {type(e).__name__}: {e}") from e
        read = len(rows)
        rows = _fresh(rows, _now())
        expired = len(rows) != read
        yield rows
        if write or expired:
            rows[:] = _fresh(rows, _now())
            _write(path, {"reports": rows})


def _now() -> datetime:
    return datetime.now().astimezone()


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.astimezone()     # naive: this Mac's local time, as the broker's as_of is


def _time(value, field: str) -> datetime:
    if not isinstance(value, str):
        raise Refused(f"{field} is an ISO-8601 date-time with an offset (2026-12-04T09:00:00+01:00)")
    try:
        at = datetime.fromisoformat(value.strip())
    except ValueError:
        raise Refused(f"{field} {value[:60]!r} is not an ISO-8601 date-time") from None
    if at.tzinfo is None:
        raise Refused(f"{field} needs an offset (2026-12-04T09:00:00+01:00)")
    return at


def _number(data: dict, field: str, low: float, high: float) -> float:
    value = data.get(field)   # bounds first: an int too large for a float, or NaN, fails them without converting
    if type(value) not in (int, float) or not low <= value <= high:
        raise Refused(f"{field} is a number from {low:g} to {high:g}")
    return float(value)


def _place(value) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - set(PLACE_FIELDS):
        raise Refused(f"place is an object of {', '.join(PLACE_FIELDS)}")
    out = {}
    for k in PLACE_FIELDS:
        v = value.get(k)
        if v is None:
            continue
        if not isinstance(v, str):
            raise Refused(f"place.{k} is text")
        if (v := " ".join(v.split())[:PLACE_CHARS]):
            out[k] = v
    return out


def check(data) -> dict:
    """The report a device sent, checked and normalised (raises Refused)."""
    if not isinstance(data, dict):
        raise Refused("send a JSON object")
    if (extra := set(data) - FIELDS):
        raise Refused(f"unknown field(s) {', '.join(sorted(extra))}; a report has {', '.join(sorted(FIELDS))}")
    kind = data.get("kind")
    if kind not in KINDS:
        raise Refused(f"kind is one of {', '.join(KINDS)}")
    now = _now()
    at = _time(data.get("at"), "at")
    if at > now + AHEAD:
        raise Refused(f"at {at.isoformat(timespec='minutes')} is in the future")
    if at < now - timedelta(days=DAYS):
        raise Refused(f"at {at.isoformat(timespec='minutes')} is older than the {DAYS} days kept")
    row = {"kind": kind, "at": at.isoformat(),
           "latitude": round(_number(data, "latitude", -90, 90), 6),
           "longitude": round(_number(data, "longitude", -180, 180), 6),
           "accuracy_m": round(_number(data, "accuracy_m", 0, 100_000), 1)}
    if "arrived_at" in data and data["arrived_at"] is not None:
        if kind != "left":
            raise Refused("arrived_at goes only with kind left")
        arrived = _time(data["arrived_at"], "arrived_at")
        if arrived > at:
            raise Refused("arrived_at is after at")
        row["arrived_at"] = arrived.isoformat(timespec="seconds")
    if (place := _place(data.get("place"))):
        row["place"] = place
    return row


def record(data, device: str, platform: str = "") -> dict:
    """Keep one report from a paired device (`platform` its app's, "ios" or "macos"); the rows older than DAYS (or
    past MAX_ROWS) leave the store."""
    row = check(data)
    now = _now()
    # to the microsecond: a trial replay's as_of must tell a report from the cycle that started the same second
    row.update(received_at=now.isoformat(timespec="microseconds"), device=str(device or "")[:DEVICE_CHARS],
               source="mac" if platform == "macos" else "iphone")
    with _store(write=True) as rows:
        if forgotten(_instant(row["at"])):
            core.log("location: a report from before the deletion was dropped")
            return row
        if (since := row.get("arrived_at")) and forgotten(_instant(since)):
            del row["arrived_at"]                   # the visit is new, when it began is not
        rows.append(row)
    core.log(f"location: {row['kind']} report from {row['device'] or 'a device'}")   # never the place or coordinates
    from . import reminders
    try:
        reminders.arrived(row)
    except Exception as e:   # the report is kept already: a reminder that could not fire is logged, never refuses it
        core.log(f"location: place reminders not checked: {type(e).__name__}: {e}")
    return row


def forget() -> int:
    """Delete every report kept and the last car connection, without reading them first (a store it cannot parse is
    deleted too), and refuse from now on what happened before; how many there were, when it could count them."""
    with _locked() as folder:
        path = folder / "history.json"
        try:
            n = len(json.loads(path.read_text()).get("reports", []))
        except (OSError, ValueError, AttributeError):
            n = 0
        path.unlink(missing_ok=True)
        (folder / "car.json").unlink(missing_ok=True)
        _write(folder / "forgotten.json", {"at": _now().isoformat()})
    from . import reminders
    with reminders.store_lock():        # a firing on an earlier report ends first; one still to come sees the deletion
        pass
    core.log(f"location: {n} report(s) deleted by the operator")
    return n


def set_background(state: str, device: str) -> None:
    """Keep the last paired iPhone's status, even when the location reports are forgotten."""
    if state not in BACKGROUND_STATES:
        raise Refused("state is one of on, off, permission")
    if not isinstance(device, str) or not device:
        raise Refused("a paired device name is required")
    with _locked() as folder:
        previous = background()
        _write(folder / "background.json", {"state": state, "at": _now().isoformat(timespec="microseconds"),
                                            "device": device})
        if not previous or previous["state"] != state:
            core.log(f"location: iPhone background sharing state is {state}")


def background(as_of: datetime | None = None) -> dict | None:
    """The last status or None. A replay predating it sees an unknown status."""
    try:
        row = json.loads((_dir() / "background.json").read_text())
        if not isinstance(row, dict) or row.keys() != {"state", "at", "device"} \
                or row["state"] not in BACKGROUND_STATES or not isinstance(row["device"], str) or not row["device"]:
            raise ValueError("invalid background status")
        at = _time(row["at"], "at")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        core.log(f"location: background status unreadable: {type(e).__name__}")
        return None
    return row if as_of is None or at <= _aware(as_of) else None


def set_car(at: str, device: str) -> None:
    """Fire the reminders waiting for this iPhone car connection, then keep it if an instance may see his location.
    A failure to fire is raised with nothing kept: the phone sends the same connection again, and it still counts."""
    from . import reminders
    now = _now()
    connected = _time(at, "at")
    if connected > now + AHEAD:
        raise Refused("at is more than 5 minutes in the future")
    if not isinstance(device, str) or not device:
        raise Refused("a paired device name is required")
    def known() -> bool:
        previous = car()
        return forgotten(connected) or bool(previous and connected <= _instant(previous["at"]))

    with _locked():
        if known():
            return
    reminders.in_car(connected, now)
    with _locked() as folder:
        if not known() and any(core.location_enabled(n) for n in core.instance_names()):
            _write(folder / "car.json", {"at": connected.isoformat(), "device": device})


def car(as_of: datetime | None = None) -> dict | None:
    """The latest connection of the last CAR_KEPT, or None. None too once no instance may see his location: the file
    then goes at the store's next use."""
    try:
        row = json.loads((_dir() / "car.json").read_text())
        if not isinstance(row, dict) or row.keys() != {"at", "device"} \
                or not isinstance(row["device"], str) or not row["device"]:
            raise ValueError("invalid car connection")
        at = _time(row["at"], "at")
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        core.log(f"location: car connection unreadable: {type(e).__name__}")
        return None
    if _now() - at > CAR_KEPT or not any(core.location_enabled(n) for n in core.instance_names()):
        return None
    return row if as_of is None or at <= _aware(as_of) else None


def reports(as_of: datetime | None = None) -> list[dict]:
    """The unexpired reports (received within DAYS of now) as known at `as_of` (received by then, within DAYS of it;
    default now), in the order they happened (`at`): a visit the phone sent late sits where it belongs."""
    at = _aware(as_of) if as_of else _now()
    cutoff = at - timedelta(days=DAYS)
    with _store() as rows:
        known = [r for r in rows if cutoff <= _instant(r["received_at"]) <= at]
    return sorted(known, key=lambda r: _instant(r["at"]))


def state(instances: list[str]) -> dict:
    """The apps' location state and the events the iPhone should watch."""
    from . import reminders
    kept = reports()
    try:
        places, car_waiting = reminders.places(), reminders.car_waiting()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as e:   # a broken store never breaks sharing
        core.log(f"location: waiting reminders not read: {type(e).__name__}")
        places, car_waiting = [], False
    return {"last": kept[-1] if kept else None,
            "instances": [n for n in instances if core.location_enabled(n)], "days": DAYS, "places": places,
            "background": background(), "car": car(), "car_waiting": car_waiting}


def _where(row: dict) -> str:
    place = row.get("place") or {}
    parts = [place.get("name"), place.get("address"), place.get("locality"), place.get("country")]
    named = []
    for p in parts:   # the name is often the address's first line: say each thing once
        if p and not any(p.lower() in q.lower() for q in named):
            named.append(p)
    coords = f"{row['latitude']:.4f}, {row['longitude']:.4f} ±{row['accuracy_m']:.0f} m"
    return f"{named[0]}{' (' + ', '.join(named[1:]) + ')' if named[1:] else ''} [{coords}]" if named \
        else f"an unnamed place [{coords}]"


def _when(iso: str, now: datetime) -> str:
    at = datetime.fromisoformat(iso).astimezone(now.tzinfo)
    return f"{at:%H:%M}" if at.date() == now.date() else f"{at:%a %Y-%m-%d %H:%M}"


def _ago(iso: str, now: datetime) -> str:
    minutes = max(0, int((now - _instant(iso)).total_seconds() // 60))
    if minutes < 60:
        return f"{minutes} min ago"
    if minutes < 48 * 60:
        return f"{minutes // 60} h {minutes % 60:02d} min ago"
    return f"{minutes // (24 * 60)} days ago"


VERB = {"arrived": "arrived at", "left": "left", "moved": "was near"}


def _mac(row: dict) -> bool:
    return row.get("source") == "mac"   # rows from before the Mac shared have no source: they are the iPhone's


def _event(row: dict, now: datetime) -> str:
    """One report as a clause: what he did, or, for the Mac's, where his Mac was (it may sit at home while he is out)."""
    subject = "his Mac" if _mac(row) else "he"
    verb = "was near" if _mac(row) else VERB[row["kind"]]
    line = f"{subject} {verb} {_where(row)} at {_when(row['at'], now)}"
    if row.get("arrived_at"):
        line += f" (there since {_when(row['arrived_at'], now)})"
    return line


def text(as_of: datetime | None = None) -> str | None:
    """The operator's location as an instance is told it (the broker's GET /location), or None with nothing kept."""
    now = _aware(as_of) if as_of else _now()
    kept = reports(now)
    if not kept:
        return None
    # The iPhone travels with him: its last report leads. A Mac's is where the Mac is, shown after it when newer.
    phone = [i for i, r in enumerate(kept) if not _mac(r)]
    at = phone[-1] if phone else len(kept) - 1
    last = kept[at]
    out = f"Last report: {_event(last, now)} ({_ago(last['at'], now)})."
    since = [r for r in kept[at + 1:] if _mac(r)]
    if since:
        out += f" Since then: {_event(since[-1], now)} ({_ago(since[-1]['at'], now)})."
    earlier = [r for r in kept[:at] if _instant(r["at"]) >= now - EARLIER][-EARLIER_ROWS:]
    if earlier:
        out += " Before that: " + "; ".join(_event(r, now) for r in reversed(earlier)) + "."
    if not _mac(last):
        status = (background(as_of) or {}).get("state")
        if status in ("off", "permission"):
            reason = "background sharing is off" if status == "off" else "it lacks the Always permission"
            out += f" His iPhone reports only when he writes from it because {reason}, so he may have moved since."
        else:
            out += " His iPhone reports when he writes from it, arrives somewhere, leaves, or moves far, so "
            out += ("where he is since he left is unknown until the next report." if last["kind"] == "left" else
                    "between reports he is probably still where it last said.")
    if _mac(last) or since or any(_mac(r) for r in earlier):
        out += (" His Mac reports only when it moves far, and he may have left it behind: a Mac report says where "
                "the Mac is, not where he is.")
    return out + (" It is private: never pass it to anyone else, or into anything you send or publish, unless he "
                  "asks.")
