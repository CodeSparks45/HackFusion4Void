"""Focused tests for Admin live notifications, senior review escalation, and two-way coordination."""

from collections.abc import Generator
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest

from app.api.deps import get_db
from app.config import ROOT_DIR, settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import configure_argon2_concurrency
from app.db.session import create_db_engine, create_session_factory
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.services.auth_service import bootstrap_admin_user

BACKEND_DIR = Path(__file__).resolve().parents[1]
SYNTHETIC_DATA_DIR = ROOT_DIR / "data" / "synthetic"
TEST_JWT_SECRET = "test-only-admin-notifications-jwt-secret-key-32b!"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _login(client: TestClient, email: str, password: str) -> str:
    resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    client.cookies.clear()
    return resp.json()["access_token"]


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    db_file = tmp_path / "admin_notif_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    monkeypatch.setattr(settings, "app_env", "test")
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "auto_assignment_on_submit", False)
    configure_argon2_concurrency(1)
    reset_rate_limiters()

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    with session_factory() as db:
        ingest_datasets(db, SYNTHETIC_DATA_DIR)
        db.commit()
        bootstrap_admin_user(
            db,
            email="admin@test.local",
            full_name="Test Admin",
            password="AdminPassword!123",
        )
        db.commit()

    def _override_get_db() -> Generator:
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            admin_token = _login(client, "admin@test.local", "AdminPassword!123")
            officer_resp = client.post(
                "/api/v1/admin/users",
                headers=_auth(admin_token),
                json={
                    "email": "officer@test.local",
                    "full_name": "Water Officer",
                    "password": "OfficerPassword!123",
                    "role": "OFFICER",
                    "department_id": "D002",
                    "can_handle_sensitive": False,
                },
            )
            assert officer_resp.status_code == 201, officer_resp.text
            officer_id = officer_resp.json()["user_id"]
            officer_token = _login(client, "officer@test.local", "OfficerPassword!123")

            cit_resp = client.post(
                "/api/v1/auth/register",
                json={
                    "email": "citizen@test.local",
                    "full_name": "Test Citizen",
                    "password": "CitizenPassword!123",
                },
            )
            assert cit_resp.status_code == 201, cit_resp.text
            citizen_token = _login(client, "citizen@test.local", "CitizenPassword!123")

            yield {
                "client": client,
                "admin_token": admin_token,
                "officer_token": officer_token,
                "officer_id": officer_id,
                "citizen_token": citizen_token,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
        reset_rate_limiters()


def _submit_water_grievance(client: TestClient, citizen_token: str) -> str:
    resp = client.post(
        "/api/v1/grievances",
        headers={
            **_auth(citizen_token),
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "title": "Burst drinking water pipeline near school",
            "complaint_text": "Clean water has been leaking heavily from the main valve since morning.",
            "category_id": "C004",
            "input_language": "en",
            "broad_location_taluka": "Nanded",
            "broad_location_locality": "Shivaji Nagar",
            "confirm_submission": True,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["grievance_id"]


def test_full_admin_notification_and_two_way_coordination_flow(env: dict) -> None:
    client: TestClient = env["client"]
    admin_tok = env["admin_token"]
    officer_tok = env["officer_token"]
    officer_id = env["officer_id"]
    cit_tok = env["citizen_token"]

    gid = _submit_water_grievance(client, cit_tok)

    # 1. Manual assign notifies BOTH officer and admin
    assign = client.post(
        f"/api/v1/admin/grievances/{gid}/assign",
        headers=_auth(admin_tok),
        json={
            "officer_user_id": officer_id,
            "department_id": "D002",
            "assignment_reason": "Closest water supply team available.",
        },
    )
    assert assign.status_code == 200, assign.text

    admin_notifs = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    assert any(n["notification_type"] == "ADMIN_ASSIGNMENT_ALERT" for n in admin_notifs["items"])

    off_notifs = client.get("/api/v1/routing/notifications", headers=_auth(officer_tok)).json()
    assert any(n["notification_type"] == "MANUAL_ASSIGNMENT" for n in off_notifs["items"])

    # 2. Officer sends senior review request -> admin notified + thread visible
    sr = client.post(
        f"/api/v1/officer/grievances/{gid}/request-senior-review",
        headers=_auth(officer_tok),
        json={"reason": "Need valve replacement budget approval from senior admin."},
    )
    assert sr.status_code == 201, sr.text
    assert sr.json()["author_role"] == "OFFICER"

    admin_notifs = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    assert any(n["notification_type"] == "SENIOR_REVIEW_REQUESTED" for n in admin_notifs["items"])

    # 3. Officer cannot call admin coordination endpoints
    assert client.get(f"/api/v1/admin/grievances/{gid}/notes", headers=_auth(officer_tok)).status_code == 403
    assert (
        client.post(
            f"/api/v1/admin/grievances/{gid}/resolve",
            headers=_auth(officer_tok),
            json={"resolution_summary": "Unauthorized attempt."},
        ).status_code
        == 403
    )

    # 4. Officer clarification note notifies admin
    clar = client.post(
        f"/api/v1/officer/grievances/{gid}/notes",
        headers=_auth(officer_tok),
        json={"note_type": "CLARIFICATION_REQUEST", "content": "Attached site reading; awaiting parts."},
    )
    assert clar.status_code == 201, clar.text
    admin_notifs = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    assert any(n["notification_type"] == "OFFICER_MESSAGE_TO_ADMIN" for n in admin_notifs["items"])

    # 5. Admin views thread, replies to officer -> officer sees Admin reply & notification
    thread = client.get(f"/api/v1/admin/grievances/{gid}/notes", headers=_auth(admin_tok))
    assert thread.status_code == 200, thread.text
    assert thread.json()["total"] == 2

    reply = client.post(
        f"/api/v1/admin/grievances/{gid}/notes",
        headers=_auth(admin_tok),
        json={"note_type": "CLARIFICATION_REQUEST", "content": "Budget approved; replace valve today."},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["author_role"] == "ADMIN"

    off_notes = client.get(f"/api/v1/officer/grievances/{gid}/notes", headers=_auth(officer_tok))
    assert off_notes.status_code == 200, off_notes.text
    assert any(n["author_role"] == "ADMIN" and "Budget approved" in n["content"] for n in off_notes.json()["items"])

    off_notifs = client.get("/api/v1/routing/notifications", headers=_auth(officer_tok)).json()
    assert any(n["notification_type"] == "ADMIN_MESSAGE_TO_OFFICER" for n in off_notifs["items"])

    # 6. Officer marks IN_PROGRESS and RESOLVED -> admin gets both alerts
    ip = client.post(
        f"/api/v1/officer/grievances/{gid}/transition",
        headers=_auth(officer_tok),
        json={"target_status": "IN_PROGRESS", "internal_note": "Crew dispatched."},
    )
    assert ip.status_code == 200, ip.text

    res = client.post(
        f"/api/v1/officer/grievances/{gid}/transition",
        headers=_auth(officer_tok),
        json={"target_status": "RESOLVED", "resolution_summary": "Main valve replaced and pressure verified."},
    )
    assert res.status_code == 200, res.text

    admin_notifs = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    types = {n["notification_type"] for n in admin_notifs["items"]}
    assert "GRIEVANCE_IN_PROGRESS" in types
    assert "GRIEVANCE_RESOLVED" in types

    # 7. Citizen disputes resolution -> admin & officer both notified
    disp = client.post(
        f"/api/v1/grievances/{gid}/dispute",
        headers=_auth(cit_tok),
        json={"reason": "Water pressure is still low on the upper lane."},
    )
    assert disp.status_code == 200, disp.text

    admin_notifs = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    assert any(n["notification_type"] == "CITIZEN_DISPUTE" for n in admin_notifs["items"])
    off_notifs = client.get("/api/v1/routing/notifications", headers=_auth(officer_tok)).json()
    assert any(n["notification_type"] == "CITIZEN_DISPUTE" for n in off_notifs["items"])

    # 8. Admin directly resolves disputed case -> officer gets ADMIN_RESOLVED
    adm_res = client.post(
        f"/api/v1/admin/grievances/{gid}/resolve",
        headers=_auth(admin_tok),
        json={
            "resolution_summary": "Booster valve adjusted and upper lane pressure tested.",
            "citizen_summary": "Issue resolved after senior administrative inspection.",
        },
    )
    assert adm_res.status_code == 200, adm_res.text
    assert adm_res.json()["status"] == "RESOLVED"
    assert adm_res.json()["resolution_actor"] == "ADMIN_SUPERVISOR"

    off_notifs = client.get("/api/v1/routing/notifications", headers=_auth(officer_tok)).json()
    assert any(n["notification_type"] == "ADMIN_RESOLVED" for n in off_notifs["items"])

    # 9. Citizen confirms resolution -> admin & officer both notified
    conf = client.post(
        f"/api/v1/grievances/{gid}/confirm-resolution",
        headers=_auth(cit_tok),
        json={"citizen_summary": "Water flow is restored now, thank you!"},
    )
    assert conf.status_code == 200, conf.text

    admin_notifs = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    assert any(n["notification_type"] == "CITIZEN_CONFIRMATION" for n in admin_notifs["items"])
    off_notifs = client.get("/api/v1/routing/notifications", headers=_auth(officer_tok)).json()
    assert any(n["notification_type"] == "CITIZEN_CONFIRMATION" for n in off_notifs["items"])

    # 10. Mark all read clears unread count for Admin
    assert admin_notifs["unread_count"] > 0
    read_all = client.post("/api/v1/routing/notifications/read-all", headers=_auth(admin_tok))
    assert read_all.status_code == 200, read_all.text
    assert read_all.json()["updated_count"] >= 1
    after = client.get("/api/v1/routing/notifications", headers=_auth(admin_tok)).json()
    assert after["unread_count"] == 0
