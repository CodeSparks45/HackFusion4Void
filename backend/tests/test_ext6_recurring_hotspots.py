"""Isolated tests for Extension 06: Recurring Hotspots, Root Causes & Inspection Governance.

Covers migration 0027 roundtrip, RBAC, privacy redaction, and all 10 edge cases.
"""

from collections.abc import Generator
from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.ai.duplicate_detection import extract_keywords
from app.api.deps import get_db
from app.config import ROOT_DIR, settings
from app.core.rate_limit import reset_rate_limiters
from app.core.security import create_access_token, hash_password
from app.db.session import create_db_engine, create_session_factory
from app.ingestion.loader import ingest_datasets
from app.main import app
from app.models.audit_log import AuditLog
from app.models.grievance import Grievance
from app.models.hotspot import PreventiveInspectionProposal
from app.models.user import User, UserRole
from app.services.hotspot_service import _CaseRecord, _classify_pair

TEST_JWT_SECRET = "ext6-recurring-hotspots-test-secret-key-32-chars!"


def _make_alembic_config(db_url: str) -> Config:
    backend_dir = ROOT_DIR / "backend"
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _add_live_grievance(
    db,
    *,
    citizen_id: str,
    category_id: str,
    department_id: str,
    category_name: str,
    dept_name: str,
    taluka: str,
    locality: str,
    title: str,
    text: str,
    created_at: datetime,
    resolved_at: datetime | None = None,
    status: str = "ASSIGNED",
    priority: str = "HIGH",
    sensitive: bool = False,
    identity_hiding: bool = False,
    lat: float | None = None,
    lon: float | None = None,
) -> str:
    gid = str(uuid.uuid4())
    db.add(
        Grievance(
            grievance_id=gid,
            citizen_user_id=citizen_id,
            title=title,
            complaint_text=text,
            input_language="en",
            broad_location_taluka=taluka,
            broad_location_locality=locality,
            citizen_confirmed=True,
            category_id=category_id,
            department_id=department_id,
            policy_category=category_name,
            policy_subcategory=title,
            policy_department_id=department_id,
            policy_department_name=dept_name,
            policy_sla_days=3,
            policy_sensitive=sensitive,
            policy_identity_hiding=identity_hiding,
            policy_default_priority=priority,
            policy_auto_resolution_allowed=False,
            policy_requires_human_review=sensitive,
            policy_auto_close_allowed=False,
            policy_routing_mode="HUMAN_REVIEW_REQUIRED" if sensitive else "STANDARD_ELIGIBLE",
            policy_note="Test policy note",
            status=status,
            priority=priority,
            created_at=created_at,
            sla_due_at=created_at + timedelta(days=3),
            updated_at=created_at,
            resolved_at=resolved_at,
            idempotency_key=f"idem-{gid}",
            idempotency_request_hash=gid.replace("-", "") * 2,
            latitude=lat,
            longitude=lon,
        )
    )
    return gid


@pytest.fixture()
def hs_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[dict, None, None]:
    db_file = tmp_path / "ext6_hotspots.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    monkeypatch.setattr(settings, "grs_db_mode", "sqlite")
    monkeypatch.setattr(settings, "sqlite_db_path", db_file)
    monkeypatch.setattr(settings, "database_url", db_url)
    monkeypatch.setattr(settings, "jwt_secret_key", TEST_JWT_SECRET)
    monkeypatch.setattr(settings, "mfa_enforce_for_staff", False)
    reset_rate_limiters()

    command.upgrade(_make_alembic_config(db_url), "head")
    engine = create_db_engine(db_url)
    sf = create_session_factory(engine)
    tokens: dict[str, str] = {}
    ids: dict[str, str] = {}
    with sf() as db:
        ingest_datasets(db, ROOT_DIR / "data" / "synthetic")
        db.commit()
        for key, email, role, dept, sens in [
            ("admin", "admin@hs.test", UserRole.ADMIN, None, False),
            ("water", "water@hs.test", UserRole.OFFICER, "D002", False),
            ("elec", "elec@hs.test", UserRole.OFFICER, "D005", False),
            ("citizen", "cit@hs.test", UserRole.CITIZEN, None, False),
        ]:
            uid = str(uuid.uuid4())
            db.add(
                User(
                    user_id=uid,
                    email=email,
                    full_name=key.title(),
                    password_hash=hash_password("StrongPass!123"),
                    role=role.value,
                    department_id=dept,
                    can_handle_sensitive=sens,
                    is_active=True,
                    email_verified=True,
                    token_version=1,
                )
            )
            ids[key] = uid
            tok, _ = create_access_token(
                user_id=uid, role=role.value, token_version=1, secret_key=TEST_JWT_SECRET
            )
            tokens[key] = tok
        db.commit()

        base = datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc)
        # 1. Single-incident burst: 3 identical reports within 2 days, close GPS, NO repair cycle.
        for d in range(3):
            _add_live_grievance(
                db,
                citizen_id=ids["citizen"],
                category_id="C003",
                department_id="D002",
                category_name="Water Supply",
                dept_name="Water Supply Department",
                taluka="Nanded",
                locality="BurstColony",
                title="Main pipe leak at north chowk",
                text="Major drinking water pipe leak flooding north chowk intersection",
                created_at=base + timedelta(days=d),
                lat=19.1600,
                lon=77.3100,
            )

        # 2. Two DIFFERENT leaks within 10 days (GPS > 250m apart & different descriptions) — MUST NOT merge!
        _add_live_grievance(
            db,
            citizen_id=ids["citizen"],
            category_id="C003",
            department_id="D002",
            category_name="Water Supply",
            dept_name="Water Supply Department",
            taluka="Nanded",
            locality="DualLeakArea",
            title="Overhead tank valve crack",
            text="Overhead storage tank valve cracked behind school ground",
            created_at=base,
            lat=19.1500,
            lon=77.3000,
        )
        _add_live_grievance(
            db,
            citizen_id=ids["citizen"],
            category_id="C003",
            department_id="D002",
            category_name="Water Supply",
            dept_name="Water Supply Department",
            taluka="Nanded",
            locality="DualLeakArea",
            title="Underground distribution joint break",
            text="Market square road basement water supply joint broken far south",
            created_at=base + timedelta(days=6),
            lat=19.1650,
            lon=77.3200,
        )

        # 3. Live recurring cross-category hotspot (Water + Roads) with sensitive case + admin-only resolution.
        _add_live_grievance(
            db,
            citizen_id=ids["citizen"],
            category_id="C003",
            department_id="D002",
            category_name="Water Supply",
            dept_name="Water Supply Department",
            taluka="Nanded",
            locality="RecurringSpot",
            title="Water leak near east gate",
            text="Pipeline water leakage reported near east gate road",
            created_at=base,
            resolved_at=base + timedelta(days=4),
            status="RESOLVED",
        )
        _add_live_grievance(
            db,
            citizen_id=ids["citizen"],
            category_id="C001",
            department_id="D001",
            category_name="Roads and Infrastructure",
            dept_name="Public Works Department",
            taluka="Nanded",
            locality="RecurringSpot",
            title="Road caving in near east gate",
            text="Pothole and asphalt collapse at east gate lane after water leak",
            created_at=base + timedelta(days=95),
            status="ASSIGNED",
        )
        _add_live_grievance(
            db,
            citizen_id=ids["citizen"],
            category_id="C003",
            department_id="D002",
            category_name="Water Supply",
            dept_name="Water Supply Department",
            taluka="Nanded",
            locality="RecurringSpot",
            title="Confidential whistleblower contamination report",
            text="Secret whistleblower complaint about unsafe east gate water",
            created_at=base + timedelta(days=180),
            sensitive=True,
            identity_hiding=True,
        )
        db.commit()

    def _override_db() -> Generator:
        with sf() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    try:
        with TestClient(app) as client:
            yield {"client": client, "sf": sf, "tokens": tokens, "ids": ids}
    finally:
        app.dependency_overrides.clear()
        reset_rate_limiters()
        engine.dispose()


def test_migration_0027_upgrade_check_and_downgrade(tmp_path: Path) -> None:
    db_file = tmp_path / "mig_0027.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)
    command.upgrade(cfg, "0026_staff_totp_mfa")
    command.upgrade(cfg, "0027_ext6_recurring_hotspots")
    command.check(cfg)
    command.downgrade(cfg, "0026_staff_totp_mfa")


def test_different_asset_ids_never_merge() -> None:
    rec_a = _CaseRecord(
        case_id="A", source="LIVE", taluka="Biloli", locality="Kuntur",
        category_id="C003", category="Water", department_id="D002", department_name="Water",
        submission_date=datetime(2026, 1, 1).date(), resolution_date=None, status="ASSIGNED",
        priority="HIGH", sensitive=False, identity_hiding=False,
        title="Pipe leak", text="Water pipe leak main road",
        keywords=extract_keywords("Pipe leak", "Water pipe leak main road"),
        latitude=None, longitude=None, asset_id="PIPE-NORTH-01",
        duplicate_group_id=None, repair_verified=False,
    )
    rec_b = _CaseRecord(
        case_id="B", source="LIVE", taluka="Biloli", locality="Kuntur",
        category_id="C003", category="Water", department_id="D002", department_name="Water",
        submission_date=datetime(2026, 1, 2).date(), resolution_date=None, status="ASSIGNED",
        priority="HIGH", sensitive=False, identity_hiding=False,
        title="Pipe leak", text="Water pipe leak main road",
        keywords=extract_keywords("Pipe leak", "Water pipe leak main road"),
        latitude=None, longitude=None, asset_id="PIPE-SOUTH-09",
        duplicate_group_id=None, repair_verified=False,
    )
    verdict, reason = _classify_pair(rec_a, rec_b)
    assert verdict == "SEPARATE"
    assert "PIPE-NORTH-01" in reason and "PIPE-SOUTH-09" in reason


def test_analysis_separates_burst_dual_leaks_recurring_sources_and_privacy(hs_env: dict) -> None:
    client: TestClient = hs_env["client"]
    tokens = hs_env["tokens"]

    # 1. Citizen is strictly forbidden (403)
    assert client.get("/api/v1/hotspots/analysis", headers=_auth(tokens["citizen"])).status_code == 403
    assert client.get("/api/v1/hotspots/compare", headers=_auth(tokens["citizen"])).status_code == 403

    # 2. Admin sees live cases accurately separated (Burst, Dual Leaks, Recurring Cross-Category)
    adm_live = client.get("/api/v1/hotspots/analysis?include_synthetic=false&limit=100", headers=_auth(tokens["admin"]))
    assert adm_live.status_code == 200, adm_live.text
    by_loc = {(i["taluka"], i["locality"]): i for i in adm_live.json()["items"]}

    adm_biloli = client.get("/api/v1/hotspots/analysis?taluka=Biloli&limit=100", headers=_auth(tokens["admin"]))
    assert adm_biloli.status_code == 200
    items = adm_biloli.json()["items"]

    # Single-incident burst is NOT recurring
    burst = by_loc[("Nanded", "BurstColony")]
    assert burst["pattern_type"] == "SINGLE_INCIDENT_BURST"
    assert burst["is_recurring"] is False
    assert burst["distinct_episodes"] == 1
    assert burst["total_reports"] == 3

    # Two different leaks within 6 days (far GPS / different text) are NOT merged!
    dual = by_loc[("Nanded", "DualLeakArea")]
    assert dual["distinct_episodes"] == 2
    assert dual["is_recurring"] is False

    # Recurring cross-category hotspot has root-cause hypothesis, alternatives, unverified repair & GPS notes
    rec = by_loc[("Nanded", "RecurringSpot")]
    assert rec["pattern_type"] == "CROSS_CATEGORY_HOTSPOT"
    assert rec["is_recurring"] is True
    assert rec["post_repair_recurrences"] >= 1
    assert rec["asset_evidence_status"] == "UNAVAILABLE"
    assert rec["location_uncertainty_present"] is True
    assert rec["confidence_band"] in ("LOW", "MEDIUM")  # lowered without verified repair/asset IDs
    assert len(rec["hypothesis"]["alternative_explanations"]) >= 2
    assert any("administrative" in n.lower() for n in rec["uncertainty_notes"])
    assert any("no gps" in n.lower() or "missing" in n.lower() or "partial gps" in n.lower() or "locality-level" in n.lower() for n in rec["uncertainty_notes"])
    assert any("whistleblower" in (c["summary_snippet"] or "").lower() for c in rec["cited_cases"])

    # Synthetic history records stay clearly tagged SYNTHETIC_DEMO (Biloli Kuntur Water & Roads in 800-row mock CSV!)
    kuntur = next(
        i for i in items if i["taluka"] == "Biloli" and i["locality"] == "Kuntur" and i["domain_key"] == "WATER_ROADS"
    )
    assert kuntur["has_synthetic_demo_data"] is True
    assert all(c["source"] == "SYNTHETIC_DEMO" for c in kuntur["cited_cases"])
    assert set(kuntur["departments"]).issubset({"D001", "D002", "D003"})

    # 3. Officer without sensitive clearance sees REDACTED sensitive case & is department-scoped
    off_rec = client.get(f"/api/v1/hotspots/{rec['hotspot_id']}", headers=_auth(tokens["water"]))
    assert off_rec.status_code == 200
    redacted_cases = [c for c in off_rec.json()["cited_cases"] if c["redacted"]]
    assert len(redacted_cases) == 1
    assert redacted_cases[0]["case_id"] == "REDACTED-SENSITIVE"
    assert redacted_cases[0]["summary_snippet"] is None

    # Electricity officer (D005) cannot see Water/Road RecurringSpot
    assert client.get(f"/api/v1/hotspots/{rec['hotspot_id']}", headers=_auth(tokens["elec"])).status_code == 404

    # 4. Compare Demo Check endpoint works cleanly
    cmp_res = client.get("/api/v1/hotspots/compare", headers=_auth(tokens["admin"]))
    assert cmp_res.status_code == 200
    assert cmp_res.json()["single_incident_example"]["is_recurring"] is False
    assert cmp_res.json()["recurring_hotspot_example"]["is_recurring"] is True

    # 5. Timeline & Evidence endpoints work
    assert client.get(f"/api/v1/hotspots/{rec['hotspot_id']}/timeline", headers=_auth(tokens["admin"])).status_code == 200
    assert client.get(f"/api/v1/hotspots/{rec['hotspot_id']}/evidence", headers=_auth(tokens["admin"])).status_code == 200


def test_proposal_idempotency_snapshot_concurrency_outcome_and_audits(hs_env: dict) -> None:
    client: TestClient = hs_env["client"]
    sf = hs_env["sf"]
    tokens = hs_env["tokens"]

    # Find RecurringSpot hotspot ID
    adm_items = client.get("/api/v1/hotspots/analysis?include_synthetic=false", headers=_auth(tokens["admin"])).json()["items"]
    rec = next(i for i in adm_items if i["locality"] == "RecurringSpot")
    burst = next(i for i in adm_items if i["locality"] == "BurstColony")

    # Burst MUST NOT generate a proposal
    gen_burst = client.post(
        "/api/v1/hotspots/proposals/generate",
        json={"hotspot_id": burst["hotspot_id"], "include_synthetic_history": False},
        headers=_auth(tokens["admin"]),
    )
    assert gen_burst.status_code == 200
    assert gen_burst.json()["created_count"] == 0

    # Generate proposal twice -> idempotent (1 created, then 1 existing)
    g1 = client.post(
        "/api/v1/hotspots/proposals/generate",
        json={"hotspot_id": rec["hotspot_id"], "include_synthetic_history": False},
        headers=_auth(tokens["admin"]),
    )
    assert g1.status_code == 200 and g1.json()["created_count"] == 1
    prop = g1.json()["proposals"][0]
    pid = prop["proposal_id"]
    original_snapshot_ids = list(prop["evidence_snapshot"]["cited_case_ids"])

    g2 = client.post(
        "/api/v1/hotspots/proposals/generate",
        json={"hotspot_id": rec["hotspot_id"], "include_synthetic_history": False},
        headers=_auth(tokens["admin"]),
    )
    assert g2.status_code == 200
    assert g2.json()["created_count"] == 0 and g2.json()["existing_count"] == 1

    # New grievance added AFTER proposal creation MUST NOT mutate the frozen snapshot!
    with sf() as db:
        _add_live_grievance(
            db,
            citizen_id=hs_env["ids"]["citizen"],
            category_id="C003",
            department_id="D002",
            category_name="Water Supply",
            dept_name="Water Supply Department",
            taluka="Nanded",
            locality="RecurringSpot",
            title="Fourth leak after proposal",
            text="Another pipeline leak appeared after proposal snapshot",
            created_at=datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc),
        )
        db.commit()
    fetched = next(p for p in client.get("/api/v1/hotspots/proposals", headers=_auth(tokens["admin"])).json() if p["proposal_id"] == pid)
    assert fetched["evidence_snapshot"]["cited_case_ids"] == original_snapshot_ids

    # Outcome rejected BEFORE proposal is approved (409)
    assert (
        client.post(
            f"/api/v1/hotspots/inspections/{pid}/outcome",
            json={"findings": "Too early field check", "repair_verified": True},
            headers=_auth(tokens["water"]),
        ).status_code
        == 409
    )

    # First review modifies (v1 -> v2); second officer using stale v1 gets 409 Conflict!
    r_mod = client.post(
        f"/api/v1/hotspots/proposals/{pid}/review",
        json={"decision": "MODIFY", "expected_version": 1, "review_comment": "Expand scope to east junction"},
        headers=_auth(tokens["water"]),
    )
    assert r_mod.status_code == 200 and r_mod.json()["status"] == "MODIFIED" and r_mod.json()["version"] == 2

    r_stale = client.post(
        f"/api/v1/hotspots/proposals/{pid}/review",
        json={"decision": "APPROVE", "expected_version": 1, "review_comment": "Stale approve attempt"},
        headers=_auth(tokens["admin"]),
    )
    assert r_stale.status_code == 409

    # Approve using latest v2 -> v3
    r_app = client.post(
        f"/api/v1/hotspots/proposals/{pid}/review",
        json={"decision": "APPROVE", "expected_version": 2, "review_comment": "Approved joint inspection"},
        headers=_auth(tokens["admin"]),
    )
    assert r_app.status_code == 200 and r_app.json()["status"] == "APPROVED" and r_app.json()["version"] == 3

    # Record inspection outcome with physical asset ID + verified repair
    out_resp = client.post(
        f"/api/v1/hotspots/inspections/{pid}/outcome",
        json={
            "findings": "Cracked 150mm cast-iron main replaced and pressure-tested.",
            "asset_id": "PIPE-NND-EAST-04",
            "repair_verified": True,
            "repair_recommendations": "Re-seal road sub-base within 48 hours.",
            "completion_status": "COMPLETED",
        },
        headers=_auth(tokens["water"]),
    )
    assert out_resp.status_code == 201, out_resp.text
    assert out_resp.json()["asset_id"] == "PIPE-NND-EAST-04"
    assert out_resp.json()["repair_verified"] is True

    # Confirm immutable audits written
    with sf() as db:
        actions = list(db.scalars(select(AuditLog.action)).all())
        assert "HOTSPOT_PROPOSAL_CREATED" in actions
        assert "HOTSPOT_PROPOSAL_REVIEWED" in actions
        assert "HOTSPOT_INSPECTION_OUTCOME_RECORDED" in actions
        assert db.scalar(select(PreventiveInspectionProposal).where(PreventiveInspectionProposal.proposal_id == pid)) is not None
