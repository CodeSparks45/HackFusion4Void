# Extension 7: reopening and escalating missed deadlines

A citizen dispute reopens the same grievance. A missed deadline pushes it up. Every step stays on one
grievance id.

## Ladder

Duty officer, then supervisor, then senior officer, then a person.

| Trigger | Result |
|---|---|
| Citizen disputes a RESOLVED or REJECTED case | Case becomes DISPUTED and moves up one level |
| Current deadline passes | Case moves up one level |
| Senior officer's deadline passes | Case is flagged for human intervention and an admin is told |

Each move: the new owner is an officer of the right level in the same department (a senior officer may take the
supervisor step if there is no supervisor). If nobody of that level is available, the owner is kept and an admin is
notified. A new deadline is set from the policy's `escalation_hours` (`<supervisor>|<senior>`, default `24|12`).
The original creation time, original deadline, evidence and every earlier deadline and reason are kept.

## Once only

Every trigger carries a unique key (dispute: history id; missed deadline: the deadline that was missed). A
trigger already processed is skipped, so repeated checks never escalate twice. Closed and resolved cases are never
escalated.

## Finding missed deadlines

- `POST /api/v1/admin/escalations/sweep` (admin) checks every open case.
- Set `ESCALATION_SWEEP_INTERVAL_SECONDS` (for example 300) to run the check automatically. Default 0 is off.

## Simulated clock (demo)

`POST /api/v1/admin/escalations/sweep` with `{"as_of": "<time>"}` runs the check as of that time. It works only
when `ALLOW_SIMULATED_CLOCK=true`, otherwise it returns 403.

## Timeline

`GET /api/v1/officer/grievances/{id}/escalation-timeline` (officer of the department, or admin) returns the creation,
every status change, every owner, every escalation (with the previous and new deadline), every notification and the
human-intervention flag, oldest first. The officer case panel shows it as "Case timeline".

## Demo

```
export GRS_DB_MODE=sqlite
python -m app.cli.demo_ext7 <resolved_grievance_id>
```

It disputes the resolution, moves the clock past the supervisor's deadline, then past the senior officer's, and
prints the full timeline. Only the clock is simulated. Use a demo database. The case needs a supervisor and a
senior officer in its department (`python -m app.cli.create_officer` with `--level`).

## Limits

Escalation notifications are in-app records, not SMS or email. A second dispute after a re-resolution escalates one
more level; a case already flagged stays flagged until a person acts.
