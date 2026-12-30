"""Extension 7 demo with a simulated clock.

Usage:  python -m app.cli.demo_ext7 GRIEVANCE_ID

Pick a RESOLVED (or REJECTED) grievance. The script then:
  1. disputes the resolution as the owning citizen (case moves to the supervisor),
  2. moves the clock past the supervisor's deadline (case moves to the senior officer),
  3. moves the clock past the senior officer's deadline (case is flagged for a person),
and prints the full timeline under the one grievance id. Only the clock is simulated;
every escalation goes through the real service code. Run it on a demo database.
"""

from __future__ import annotations

from datetime import timedelta
import sys

from sqlalchemy.orm import Session

from app.db.types import utc_now
from app.models.grievance import Grievance, GrievanceStatus
from app.models.user import User
from app.schemas.lifecycle import CitizenDisputeRequest
from app.services.escalation_sweep_service import build_case_timeline, sweep_missed_deadlines
from app.services.escalation_timer_service import evaluate_escalation_state
from app.services.lifecycle_service import citizen_dispute_grievance


def run(db: Session, grievance_id: str) -> dict:
    grievance = db.get(Grievance, grievance_id)
    if grievance is None:
        raise SystemExit(f"Grievance {grievance_id} not found.")
    if grievance.status in (GrievanceStatus.RESOLVED.value, GrievanceStatus.REJECTED.value):
        citizen = db.get(User, grievance.citizen_user_id)
        citizen_dispute_grievance(
            db,
            citizen=citizen,
            grievance_id=grievance_id,
            payload=CitizenDisputeRequest(reason="Demo: the problem is still there after the repair."),
        )
    clock = utc_now()
    for _ in range(2):  # supervisor deadline, then senior deadline
        due = evaluate_escalation_state(db, grievance_id, now_utc=clock).current_deadline_at
        clock = max(clock, due) + timedelta(hours=1)
        sweep_missed_deadlines(db, now_utc=clock)
    sweep_missed_deadlines(db, now_utc=clock)  # a repeat changes nothing
    return build_case_timeline(db, grievance_id, now_utc=clock)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    from app.api.deps import _get_session_factory

    with _get_session_factory()() as db:
        timeline = run(db, sys.argv[1])
    print(f"Case {timeline['grievance_id']}  now with {timeline['current_level_label']}")
    for e in timeline["events"]:
        print(f"  {e['at']:%Y-%m-%d %H:%M}  {e['kind']:<18} {e['title']}")
        if e["detail"]:
            print(f"{'':27}{e['detail']}")
    if timeline["needs_human_intervention"]:
        print("FLAGGED: human intervention required.")


if __name__ == "__main__":
    main()
