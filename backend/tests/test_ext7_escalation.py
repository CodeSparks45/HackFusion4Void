"""Extension 7: dispute and missed-deadline escalation, with one timeline per case."""

from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from app.api.deps import get_db
from app.config import settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency, create_access_token, hash_password
from app.db.session import create_db_engine, create_session_factory
from app.db.types import utc_now
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models import Grievance, GrievanceAssignment, User, UserRole
from app.services.escalation_sweep_service import sweep_missed_deadlines

BACKEND_DIR = Path(__file__).resolve().parents[1]
SYNTHETIC_DATA_DIR = BACKEND_DIR.parent / "data" / "synthetic"
SECRET = "test-only-ext7-escalation-secret-key-1234567!"


def _alembic(url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _grievance(citizen_id: str, key: str, *, lat: float | None, lon: float | None, created_hours_ago: int, status: str = "RESOLVED") -> Grievance:
    now = utc_now()
    return Grievance(
        grievance_id=str(uuid.uuid4()),
        citizen_user_id=citizen_id,
        idempotency_key=key,
        idempotency_request_hash="c" * 64,
        category_id="C001",
        department_id="D001",
        title="Large pothole near the market",
        complaint_text="A deep pothole on the main road near the market gate is damaging vehicles.",
        input_language="en",
        broad_location_taluka="Nanded",
        broad_location_locality="Ward 5",
        location_source="GPS_AUTO" if lat is not None else "MANUAL",
        latitude=lat,
        longitude=lon,
        citizen_confirmed=True,
        priority="HIGH",
        status=status,
        policy_category="Roads",
        policy_subcategory="Potholes",
        policy_department_id="D001",
        policy_department_name="Public Works",
        policy_default_priority="HIGH",
        policy_sla_days=5,
        policy_sensitive=False,
        policy_identity_hiding=False,
        policy_auto_resolution_allowed=False,
        policy_auto_close_allowed=False,
        policy_requires_human_review=True,
        policy_routing_mode="HUMAN_REVIEW_REQUIRED",
        policy_note="Standard routing",
        sla_due_at=now + timedelta(days=3),
        created_at=now - timedelta(hours=created_hours_ago),
    )




@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_url = f"sqlite:///{(tmp_path / 'ext7.db').as_posix()}"
    command.upgrade(_alembic(db_url), "head")
    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        ingest_datasets(db, SYNTHETIC_DATA_DIR)
        db.commit()

    monkeypatch.setattr(settings, "jwt_secret_key", SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "ai_provider", "mock")
    monkeypatch.setattr(settings, "allow_simulated_clock", True)
    reset_rate_limiters()
    configure_argon2_concurrency(settings.argon2_max_concurrency)

    def _override() -> Generator:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override
    pw = hash_password("StrongOfficerPass!123")

    def mk(email: str, role: UserRole, **kw) -> User:
        return User(
            user_id=str(uuid.uuid4()), email=email, full_name=email.split("@")[0],
            password_hash=pw, role=role.value, is_active=True, token_version=1, **kw,
        )

    with session_factory() as db:
        citizen = mk("cit.e7@nanded.demo.invalid", UserRole.CITIZEN)
        duty = mk("duty.e7@nanded.demo.invalid", UserRole.OFFICER, department_id="D001", officer_level="duty")
        sup = mk("sup.e7@nanded.demo.invalid", UserRole.OFFICER, department_id="D001", officer_level="supervisor")
        senior = mk("senior.e7@nanded.demo.invalid", UserRole.OFFICER, department_id="D001", officer_level="senior")
        admin = mk("adm.e7@nanded.demo.invalid", UserRole.ADMIN)
        db.add_all([citizen, duty, sup, senior, admin])
        db.flush()
        g_resolved = _grievance(citizen.user_id, "idem-e7-r", lat=None, lon=None, created_hours_ago=72)
        g_open = _grievance(citizen.user_id, "idem-e7-o", lat=None, lon=None, created_hours_ago=72, status="IN_PROGRESS")
        g_closed = _grievance(citizen.user_id, "idem-e7-c", lat=None, lon=None, created_hours_ago=72, status="CLOSED")
        db.add_all([g_resolved, g_open, g_closed])
        db.flush()
        for g in (g_resolved, g_open):
            db.add(GrievanceAssignment(
                grievance_id=g.grievance_id, officer_user_id=duty.user_id,
                assigned_by_user_id=admin.user_id, assigned_by_actor_type="ADMIN",
                department_id="D001", assignment_reason="Ext7 test", is_active=True,
            ))
        db.commit()
        users = {"citizen": citizen, "duty": duty, "sup": sup, "senior": senior, "admin": admin}
        tokens = {
            n: create_access_token(user_id=u.user_id, role=u.role, token_version=1, secret_key=SECRET)[0]
            for n, u in users.items()
        }
        uid = {n: u.user_id for n, u in users.items()}
        ids = {"resolved": g_resolved.grievance_id, "open": g_open.grievance_id, "closed": g_closed.grievance_id}
        created = {"resolved": g_resolved.created_at, "due": g_resolved.sla_due_at}

    with TestClient(app) as client:
        yield client, tokens, ids, uid, created, session_factory

    app.dependency_overrides.clear()
    engine.dispose()


def hdr(tokens, who):
    return {"Authorization": f"Bearer {tokens[who]}"}


def dispute(client, tokens, gid):
    return client.post(
        f"/api/v1/grievances/{gid}/dispute", headers=hdr(tokens, "citizen"),
        json={"reason": "The pothole is still there after the repair."},
    )


def sweep(client, tokens, as_of):
    return client.post(
        "/api/v1/admin/escalations/sweep", headers=hdr(tokens, "admin"), json={"as_of": as_of.isoformat()}
    )


def timeline(client, tokens, gid, who="admin"):
    res = client.get(f"/api/v1/officer/grievances/{gid}/escalation-timeline", headers=hdr(tokens, who))
    assert res.status_code == 200, res.text
    return res.json()


def owner(sf, gid):
    with sf() as db:
        a = db.query(GrievanceAssignment).filter_by(grievance_id=gid, is_active=True).one()
        return a.officer_user_id


def test_demo_scenario_dispute_then_missed_deadlines_escalate_once_each(env):
    client, tokens, ids, uid, created, sf = env
    gid = ids["resolved"]

    assert dispute(client, tokens, gid).status_code == 200
    tl = timeline(client, tokens, gid)
    assert tl["status"] == "DISPUTED"
    assert tl["current_level_label"] == "SUPERVISOR"
    assert owner(sf, gid) == uid["sup"]
    t_dispute_due = tl["current_deadline_at"]
    now = utc_now()

    # Before the supervisor's deadline nothing moves.
    early = sweep(client, tokens, now + timedelta(hours=1)).json()
    assert early["escalated"] == []

    # The supervisor misses the deadline: the case moves up to the senior officer.
    late = sweep(client, tokens, now + timedelta(hours=26)).json()
    assert [e["to_level"] for e in late["escalated"]] == ["SENIOR_OFFICER"]
    assert owner(sf, gid) == uid["senior"]

    # Running the same check again must not escalate again.
    again = sweep(client, tokens, now + timedelta(hours=27)).json()
    assert again["escalated"] == [] and again["flagged_for_human"] == []

    # The senior officer misses the deadline too: flag for a person, once.
    flagged = sweep(client, tokens, now + timedelta(hours=60)).json()
    assert flagged["flagged_for_human"] == [gid]
    repeat = sweep(client, tokens, now + timedelta(hours=90)).json()
    assert repeat["flagged_for_human"] == [] and repeat["already_flagged"] >= 1

    tl = timeline(client, tokens, gid)
    kinds = [e["kind"] for e in tl["events"]]
    assert kinds.count("ESCALATED") == 2
    assert kinds.count("HUMAN_INTERVENTION") == 1
    assert tl["needs_human_intervention"] is True
    assert kinds[0] == "CREATED"
    # Original age, original deadline and the earlier deadlines are all kept.
    assert tl["created_at"].startswith(created["resolved"].strftime("%Y-%m-%d"))
    assert tl["original_due_at"][:16] == created["due"].strftime("%Y-%m-%dT%H:%M")
    assert len(tl["deadlines"]) >= 3
    assert t_dispute_due in [d for d in tl["deadlines"]] or any(t_dispute_due[:16] == d[:16] for d in tl["deadlines"])
    titles = " | ".join(e["title"] for e in tl["events"])
    assert "Escalated to SUPERVISOR (citizen dispute)" in titles
    assert "Escalated to SENIOR_OFFICER (missed deadline)" in titles
    assert "sup.e7" in titles and "senior.e7" in titles
    # The new owner and then an admin were told.
    assert [e["title"] for e in tl["events"] if e["kind"] == "NOTIFIED"].count("Notified new owner") == 2
    assert any(e["title"] == "Notified admin" for e in tl["events"])


def test_same_dispute_trigger_is_processed_once(env):
    client, tokens, ids, uid, created, sf = env
    gid = ids["resolved"]
    assert dispute(client, tokens, gid).status_code == 200
    # A second dispute on an already DISPUTED case is refused and must not escalate again.
    assert dispute(client, tokens, gid).status_code == 409
    tl = timeline(client, tokens, gid)
    assert [e["kind"] for e in tl["events"]].count("ESCALATED") == 1


def test_open_case_missing_its_first_deadline_goes_to_supervisor(env):
    client, tokens, ids, uid, created, sf = env
    gid = ids["open"]
    base_due = created["due"]
    res = sweep(client, tokens, base_due + timedelta(hours=1)).json()
    assert any(e["grievance_id"] == gid and e["to_level"] == "SUPERVISOR" for e in res["escalated"])
    assert owner(sf, gid) == uid["sup"]
    # Closed cases are never escalated.
    assert ids["closed"] not in [e["grievance_id"] for e in res["escalated"]]


def test_no_officer_of_the_right_level_keeps_owner_and_tells_an_admin(env):
    client, tokens, ids, uid, created, sf = env
    with sf() as db:
        for lvl in ("supervisor", "senior"):
            db.query(User).filter_by(officer_level=lvl).update({"is_active": False})
        db.commit()
    gid = ids["resolved"]
    assert dispute(client, tokens, gid).status_code == 200
    assert owner(sf, gid) == uid["duty"]
    tl = timeline(client, tokens, gid)
    assert any(e["title"] == "Notified admin" for e in tl["events"])


def test_simulated_clock_is_off_by_default_and_admin_only(env, monkeypatch):
    client, tokens, ids, uid, created, sf = env
    res = client.post("/api/v1/admin/escalations/sweep", headers=hdr(tokens, "duty"), json={})
    assert res.status_code == 403
    monkeypatch.setattr(settings, "allow_simulated_clock", False)
    res = sweep(client, tokens, utc_now() + timedelta(days=30))
    assert res.status_code == 403
    assert client.post("/api/v1/admin/escalations/sweep", headers=hdr(tokens, "admin"), json={}).status_code == 200


def test_library_sweep_is_idempotent_and_skips_flagged(env):
    client, tokens, ids, uid, created, sf = env
    t = created["due"] + timedelta(hours=2)
    with sf() as db:
        first = sweep_missed_deadlines(db, now_utc=t)
        second = sweep_missed_deadlines(db, now_utc=t)
    assert len(first.escalated) >= 1
    assert second.escalated == []


def test_demo_script_runs_the_full_scenario(env):
    from app.cli.demo_ext7 import run

    client, tokens, ids, uid, created, sf = env
    with sf() as db:
        tl = run(db, ids["resolved"])
    kinds = [e["kind"] for e in tl["events"]]
    assert kinds.count("ESCALATED") == 2 and kinds.count("HUMAN_INTERVENTION") == 1
    assert tl["needs_human_intervention"] is True
