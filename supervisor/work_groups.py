"""Resolve autonomous work's current group and store explicit choices."""
import fcntl
import json
from contextlib import contextmanager
from datetime import datetime, timedelta

from . import commitments, core, group_context, jobs, messages, reminders, thread_groups, web_chat
from .order import _write


class Refused(ValueError):
    pass


class Missing(Refused):
    pass


def _path(name):
    if not core.NAME_RE.fullmatch(name):
        raise Refused("Invalid instance name.")
    return core.SUP_DIR / "web" / "work-groups" / f"{name}.json"


def _valid_key(key):
    kind, _, ident = key.partition(":")
    if kind == "job":
        return jobs._plain(ident) and "/" not in ident and "\x00" not in ident
    if kind == "reminder":
        return bool(reminders.ID.fullmatch(ident))
    return kind == "promise" and bool(commitments.ID.fullmatch(ident))


def _read(name, *, strict=False):
    path = _path(name)
    try:
        data = json.loads(path.read_text())
        if (set(data) == {"rev", "of"} and type(data["rev"]) is int and data["rev"] >= 0
                and isinstance(data["of"], dict)
                and all(_valid_key(key) and set(row) == {"group", "by"}
                        and (row["group"] is None or isinstance(row["group"], str)
                             and row["group"].startswith("grp-"))
                        and row["by"] in ("operator", "instance") for key, row in data["of"].items())):
            return data
    except FileNotFoundError:
        return {"rev": 0, "of": {}}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass
    if strict:
        raise Refused(f"Cannot read work groups in {path}.")
    _log(name, "cannot read work groups")
    return {"rev": 0, "of": {}}


def _log(name, text):
    try:
        core.log(f"{name}: {text}")
    except OSError:
        pass


@contextmanager
def _edit(name):
    path = _path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read(name, strict=True)
        before = dict(data["of"])
        yield data["of"]
        if data["of"] != before:
            data["rev"] += 1
            _write(path, data)


def resolve(name, items):
    """Items by work key, with the original reminder or ledger row where applicable."""
    groups = {g["id"]: g for g in thread_groups.groups(name)}
    result = {key: {"group": None, "by": None} for key in items}
    if not groups:
        return result
    explicit = _read(name)["of"]
    membership = thread_groups.of(name)
    talks, files = {}, None
    if membership and any(not k.startswith("job:") for k in items):
        for chat in web_chat._all_chats(name):
            for talk in chat.get("talks") or []:
                talks.setdefault(talk, chat["id"])
    for key, item in items.items():
        row = explicit.get(key)
        if row and (row["group"] is None or row["group"] in groups):
            result[key] = {"group": groups.get(row["group"]), "by": row["by"]}
            continue
        origin = None
        if key.startswith("reminder:"):
            origin = (item.get("source") or {}).get("cid")
        elif key.startswith("promise:"):
            origin = item.get("talk_id")
            if not origin and item.get("message_file") and membership:
                if files is None:
                    files = {m["file"]: m.get("thread") or m.get("talk") for m in messages.history()
                             if m.get("file") and name in (m.get("from"), m.get("to"))}
                origin = files.get(item["message_file"])
        if isinstance(origin, str):
            group = groups.get(membership.get(talks.get(origin, origin)))
            if group:
                result[key] = {"group": group, "by": "thread"}
    return result


def _require_work(name, key):
    if not isinstance(key, str) or not _valid_key(key):
        raise Missing("Unknown work key.")
    kind, ident = key.split(":", 1)
    if kind == "reminder":
        row = reminders.get(ident)
        if row and row["instance"] == name:
            return
    elif kind == "promise":
        row = commitments.ledger(name).get(ident)
        if row:
            return
    else:
        if any(j["plugin"] == ident for j in jobs.declared(name)[0]):
            return
        try:
            manifest = json.loads(jobs._manifest_text(name, ident))
            if isinstance(manifest, dict) and manifest.get("schedule") is not None:
                return
        except (OSError, ValueError, core.UnsafePath):
            pass
    raise Missing("That work no longer exists in this instance.")


def link(name, key, gid, by):
    _path(name)
    _require_work(name, key)
    if by not in ("operator", "instance"):
        raise Refused("Invalid author.")
    with _edit(name) as rows:
        # Read the atomic group file without taking the web process's instance or group lock.
        groups = thread_groups._read(thread_groups._path(name), strict=True)["groups"]
        group = next((g for g in groups if g["id"] == gid), None)
        if gid is not None and group is None:
            raise Missing("That group no longer exists.")
        previous = rows.get(key)
        if by == "instance" and previous and previous["by"] == "operator":
            raise Refused("The operator chose the group for this work.")
        rows[key] = {"group": gid, "by": by}
    return {"group": group, "by": by}


def forget(name, gid):
    try:
        with _edit(name) as rows:
            for key in list(rows):
                if rows[key]["group"] == gid:
                    del rows[key]
    except (Exception, SystemExit) as e:
        _log(name, f"cannot remove work links: {e}")


def fields(resolved):
    return {"group": resolved["group"], "group_by": resolved["by"]}


def reminder_fields(rows):
    """Decorate reminder answers in bulk, including reminders with no instance."""
    by_name = {}
    for row in rows:
        by_name.setdefault(row["instance"], {})["reminder:" + row["id"]] = row
    for name, items in by_name.items():
        resolved = resolve(name, items) if name else {k: {"group": None, "by": None} for k in items}
        for key, row in items.items():
            row.update(fields(resolved[key]))
    return rows


def _live(name, now):
    root = core.INSTANCES / name
    ledger = commitments._fold(commitments._rows(core.safe_read(root, commitments.FILE, "", errors="replace")), now)
    return {**{"job:" + j["plugin"]: j for j in jobs.declared(name)[0]},
            **{"reminder:" + r["id"]: r for r in reminders.listing(name)},
            **{"promise:" + k: v for k, v in ledger.items() if v["status"] in ("open", "overdue")}}


def _label(key, row):
    return key + (f" ({row['title']})" if key.startswith("reminder:") else
                  f" ({row['promise']})" if key.startswith("promise:") else "")


def _linked(name, now):
    items = _live(name, now)
    linked = {}
    for key, resolved in resolve(name, items).items():
        if group := resolved["group"]:
            linked.setdefault(group["id"], {})[key] = items[key]
    return linked


def cycle_text(name, now):
    groups = thread_groups.groups(name)
    if not groups:
        return None
    linked = _linked(name, now)
    if not linked:
        return None
    job_results = {f.partition("-from-job-")[2] for f in core.list_beneath(core.INSTANCES / name, "inbox")
                   if "-from-job-" in f and f.endswith(".md")}
    contexts = group_context.summary(name)
    lines = []
    for group in groups:
        gid = group["id"]
        if gid not in contexts or gid not in linked:
            continue
        work = linked[gid]
        labels = [_label(k, v) for k, v in work.items()]
        front = any(
            (k.startswith("job:") and k[4:].replace(" ", "-") + ".md" in job_results)
            # Snoozed or moved after it fired, a reminder waits again: only the firing of its present time counts.
            or (k.startswith("reminder:") and v.get("fired_for") and v["fired_for"] == v["fire_at"])
            or (k.startswith("promise:") and commitments._at(v["due"]) <= commitments._local(now) + timedelta(days=1))
            for k, v in work.items())
        if front:
            lines.append(group_context.prompt_block(name, gid, work=labels))
        else:
            lines.append(f"Group {group['name']}: {', '.join(labels)} — call group_context before working on it.")
    return "\n\n".join(filter(None, lines)) or None


def find_group(name, ref):
    for group in thread_groups.groups(name):
        if group["id"] == ref or thread_groups._key(group["name"]) == thread_groups._key(ref):
            return group["id"]
    raise Missing("That group no longer exists.")


def describe(name, group):
    if group:
        return group_context.prompt_block(name, find_group(name, group), work=[], full=True) or "This group has no context."
    linked = _linked(name, datetime.now())
    contexts = group_context.summary(name)
    return "\n".join(f"{g['name']} ({g['id']}): {'has context' if g['id'] in contexts else 'no context'}; "
                     + (", ".join(_label(k, v) for k, v in linked.get(g["id"], {}).items()) or "no live work")
                     for g in thread_groups.groups(name))
