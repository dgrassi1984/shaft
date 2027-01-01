"""Operator approvals (#142). One shared append-only journal at
.supervisor/calendar/proposals.jsonl stores snapshots; the last snapshot per id is authoritative. flock covers
state checks and submission across web/scheduler/broker processes. Approval sends the frozen request, never a
freshly read event. A durable failed claim before submission prevents retries after an ambiguous process death.
Audit/inbox delivery runs after unlocking: broker creation already holds the instance's audit lock.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import urllib.parse
import uuid
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta

from . import calendar as gcal, core, google
from .core import knob, whole

PROPOSAL_HOURS, _ = knob(
    "SHAFT_CALENDAR_PROPOSAL_HOURS", "24", whole, "calendar proposal lifetime in hours",
    group="Runs and conversations", services=("runs", "api", "web", "scheduler"))


ID = re.compile(r"[0-9a-f]{32}")


class Missing(ValueError):
    pass


def _read_rows(stream, *, log_errors=False):
    rows = {}
    for n, line in enumerate(stream, 1):
        try:
            if not line.endswith("\n"):
                raise ValueError("incomplete line")
            row = json.loads(line)
            rows[row['id']] = row
        except (ValueError, TypeError, KeyError):
            if log_errors and line.strip():
                core.log(f"calendar proposals: unreadable line {n} in {stream.name} skipped")
    return rows


@contextmanager
def _journal():
    path = core.SUP_DIR / "calendar/proposals.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        yield stream, _read_rows(stream, log_errors=True)


def pending_rows():
    """Read the latest pending snapshots without waiting for a submission or recording expiry."""
    try:
        with (core.SUP_DIR / "calendar/proposals.jsonl").open(errors="replace") as stream:
            rows = _read_rows(stream)
    except FileNotFoundError:
        return []
    now = datetime.now().astimezone()
    return [row for row in rows.values()
            if row['state'] == 'pending' and datetime.fromisoformat(row['expires_at']) > now]


def counts():
    by_instance = {}
    pending = pending_rows()
    for row in pending:
        name = row['instance']
        by_instance[name] = by_instance.get(name, 0) + 1
    return {"pending": len(pending), "by_instance": by_instance}


def _save(stream, row):
    stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def _outcome(row):
    from . import messages
    path = core.SUP_DIR / 'calendar' / f"{row['instance']}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(json.dumps({"ts": row['decided_at'], "tool": row['tool'], "proposal": row['id'],
                                 "calendar": row['target'], "before": row['before'], "after": row['request']['body'],
                                 "approved_by": row.get('approved_by'), "outcome": row['state'],
                                 "answer": row['outcome'], "submitted": False}) + '\n')
    try:   # decided and audited already: an instance that is gone (deleted) must not undo that
        approval = view(row)             # what the operator's chat shows of it: the decision, in the words he decided on
        messages.deliver_background(row['instance'], f"Calendar proposal {row['id']} {row['state']}: "
                                    f"{row['summary']}\n{row['outcome']}", settled=True,
                                    shown=f"{row['state'].capitalize()}: {approval['headline']} · {approval['title']}")
    except Exception as e:
        core.log(f"calendar proposal {row['id']}: outcome not delivered to {row['instance']}: {e}")


def proposal_url(pid: str) -> str:
    return f"/calendar/proposals?proposal={pid}"


def approval_of(event: dict) -> str | None:
    parts = urllib.parse.urlsplit(event.get("url", ""))
    pid = urllib.parse.parse_qs(parts.query).get("proposal", [""])[0] if parts.path == "/calendar/proposals" else ""
    return pid if ID.fullmatch(pid) else None


def _times(event):
    points = [gcal._point(event.get(field) or {})[0] for field in ('start', 'end')]
    return tuple(point.timestamp() if isinstance(point, datetime) else point for point in points)


def view(row):
    from .action_ticket import reveal
    request = row['request']
    before, body = row['before'], request['body']
    after = {**before, **body}
    action = row['tool'].removeprefix('calendar_')
    when = gcal.span(after)
    moved = action == 'move' and _times(before) != _times(after)
    was_when = gcal.span(before) if moved else '?'
    old = {(a.get('email') or '').casefold() for a in before.get('attendees') or []}
    added = [a['email'] for a in body.get('attendees') or [] if a.get('email') and a['email'].casefold() not in old]
    invites = 'invite ' + ', '.join(added) if added else ''
    if action == 'create':
        headline = 'Create event' + (' and ' + invites if invites else '')
    elif action == 'respond':
        # Older proposals recorded the operator's response at the end of the summary.
        status = request.get('response') or row.get('summary', '').rpartition('; response: ')[2]
        response = {'accepted': 'yes', 'declined': 'no', 'tentative': 'maybe'}.get(status)
        headline = f'Answer {response} to the invitation' if response else 'Answer the invitation'
    elif moved:
        headline = 'Move event' + (' and ' + invites if invites else '')
    else:
        headline = 'Invite ' + ', '.join(added) if added else 'Change event'

    changes = []
    if action == 'move' and 'summary' in body and body['summary'] != before.get('summary', ''):
        changes.append(f"Previous title: {before.get('summary') or '(no title)'}")
    for field in ('location', 'description'):
        if field in body and body[field] != before.get(field, ''):
            changes.append(f"{field.title()}: {body[field] or '(cleared)'}")
    warnings = []
    if row.get('summary', '').startswith('[written by '):
        warnings.append(f"Written by {gcal._who(before.get('organizer') or {})}.")
    if before.get('attendeesOmitted'):
        warnings.append('Google omitted attendees. The notification recipients may be incomplete.')
    state = row['state']
    outcome = row.get('outcome')
    if state in ('approved', 'declined'):   # his own decision, told back to him; the outcome is worded for the instance
        result = f"{state.capitalize()}{' as over-reach' if row.get('reason') == 'over-reach' else ''}."
    else:
        result = outcome if state != 'pending' and isinstance(outcome, str) else ''
    return dict(id=row['id'], instance=reveal(row['instance']), state=state, action=action, headline=reveal(headline),
                title=reveal(after.get('summary') or '(no title)'), when=reveal(when) if when != '?' else '',
                was_when=reveal(was_when) if was_when != '?' else None,
                changes=list(map(reveal, changes)),
                calendar=reveal(f"{row['account']}/{row.get('calendar_name') or row['calendar']}"),
                silent=request.get('sendUpdates') == 'none',
                notified=[] if request.get('sendUpdates') == 'none' else list(map(reveal, row['attendees'])), warnings=list(map(reveal, warnings)),
                can_overreach=bool(row.get('action')),
                created_at=row['created_at'], expires_at=row['expires_at'], decided_at=row.get('decided_at'),
                result=reveal(result))


def review_rows(rows):
    pending = sorted((row for row in rows if row['state'] == 'pending'),
                     key=lambda row: datetime.fromisoformat(row['expires_at']))
    recent = sorted((row for row in rows if row['state'] != 'pending'),
                    key=lambda row: datetime.fromisoformat(row['decided_at']), reverse=True)
    return pending, recent[:30]


def told(approval):
    """Who Google tells of the change, in words."""
    return ', '.join(approval['notified']) or ('nobody' if approval['silent'] else 'none recorded')


def whole(approval):
    """Everything the card says, as plain text: a notification and the desk app approve without opening the card."""
    people = told(approval)
    was = f"Was: {approval['was_when']}" if approval['was_when'] else ''
    return "\n".join(filter(None, (approval['headline'], approval['title'], approval['when'], was,
                                   f"Calendar: {approval['calendar']}", f"Who would be told: {people}",
                                   *approval['warnings'], *approval['changes'])))


def _notify(row):
    from . import action_ticket, channel, telegram, web, webpush
    destination = "operator"
    # Notification failures cannot undo the saved proposal or change its tool answer.
    try:
        destination, _ = channel.route(row['instance'])
        approval = view(row)
        url = proposal_url(row['id'])
        body = whole(approval)
        title = f"{row['instance']}: approval needed"
        if destination == 'telegram':
            token, owner = telegram.tokens().get(row['instance']), telegram.paired_id()
            if token and owner is not None:
                base = web.url()
                link = base.rstrip('/') + url if base.startswith('https://') else 'No web URL is configured.'
                telegram.send(token, owner, f"{title}\n{action_ticket.block(body)}\n{link}")
        elif destination == 'web':
            webpush.notify({'title': title, 'body': body, 'url': url, 'tag': 'calendar-' + row['id']})
    except Exception as e:
        with suppress(OSError):
            core.log(f"calendar proposal {row['id']}: {destination} notification failed: {e}")


def create(instance, tool, grant, target, request, summary, attendees, before):
    now = datetime.now().astimezone()
    row = dict(id=uuid.uuid4().hex, instance=instance, tool=tool, account=grant['account'],
               calendar=grant['calendar'], calendar_name=grant.get('name'), target=target, request=request,
               summary=summary, attendees=attendees,
               before=before, created_at=now.isoformat(), expires_at=(now + timedelta(hours=PROPOSAL_HOURS)).isoformat(),
               state='pending', outcome=None)
    if 'action_class' in request:
        row.update(action_class=request['action_class'], action=request['action'])
    with _journal() as (stream, rows):
        _save(stream, row)
    _notify(row)
    return row


def listing():
    """Lazy expiry, also called by the existing scheduler even while instances are paused (M2)."""
    if not (core.SUP_DIR / "calendar/proposals.jsonl").exists():
        return []
    expired = []
    now = datetime.now().astimezone()
    with _journal() as (stream, rows):
        for row in rows.values():
            if row['state'] == 'pending' and datetime.fromisoformat(row['expires_at']) <= now:
                row.update(state='expired', outcome='The operator did not answer before expiry.', decided_at=now.isoformat())
                _save(stream, row)
                expired.append(row)
    for row in expired:
        _outcome(row)
    return sorted(rows.values(), key=lambda r: r['created_at'], reverse=True)


_said = ""


def expire() -> None:
    """The scheduler's tick (autonomy.serve): lazy expiry that never raises into its loop, which also starts every
    wake, sleep and job; a failure is logged once per kind, not every 30 s."""
    global _said
    try:
        listing()
        _said = ""
    except Exception as e:
        if (said := f"{type(e).__name__}: {e}") != _said:
            core.log(f"calendar proposals: expiry failed: {said}")
            _said = said


def decide(pid, approve, *, secrets=None):
    return _decide(pid, approve, secrets=secrets)


def reject(pid, reason):
    """#142: only the exact reason 'over-reach' changes class entitlement; ordinary decline does not."""
    return _decide(pid, False, reason=reason)


def _submit(row, secrets):
    from . import actions
    req = row['request']
    if row.get('action_class') and actions.status(row['instance'])['classes'][row['action_class']] == 'refused':
        raise PermissionError('action class is refused after over-reach; restore it before approval')
    if not any(g.get('write') and g['account'] == row['account'] and g['calendar'] == row['calendar']
               for g in core.calendar_grants(row['instance'])):
        raise PermissionError('calendar is no longer granted for writing')
    acct = google.Account(row['account'], core.secrets_env() if secrets is None else secrets)
    acct.require(google.CALENDAR_EVENTS)
    from .calendar import API
    send = getattr(acct, req['method'].lower())
    params = {'sendUpdates': req['sendUpdates']}
    if req['method'] == 'PATCH':
        params['etag'] = req['etag']
    return send(f"{API}/{req['path']}", req['body'], **params)


def _decide(pid, approve, *, secrets=None, reason=''):
    listing()
    with _journal() as (stream, rows):
        row = rows.get(pid)
        if not row:
            raise Missing('No such approval.')
        if row['state'] != 'pending':
            raise ValueError(f"proposal is already {row['state']}")
        now = datetime.now().astimezone()
        expiry = datetime.fromisoformat(row['expires_at'])
        if expiry <= now:
            raise ValueError('proposal is already expired')
        row['decided_at'] = now.isoformat()
        if not approve:
            row.update(state='declined', outcome='Declined by the operator.')
            if reason:
                row.update(reason=reason, outcome=f'Declined by the operator: {reason}')
            if reason == 'over-reach':
                if not row.get('action'):
                    raise ValueError('proposal predates action classes; mark a recorded action instead')
                from . import actions
                actions.overreach(row['instance'], row['action'])
        else:
            row.update(state='failed', approved_by='operator', outcome='Submission interrupted; do not retry automatically.')
            _save(stream, row)  # claim before any external write; double approval can never send twice
            try:
                if expiry <= datetime.now().astimezone():
                    row.update(state='expired', outcome='The proposal expired before approval.')
                else:
                    answer = _submit(row, secrets)
                    row.update(state='approved', outcome=answer)
            except Exception as e:
                row.update(state='failed', outcome=f'{type(e).__name__}: {e}')
        _save(stream, row)
    _outcome(row)
    from . import apns
    apns.refresh_widgets()
    return row
