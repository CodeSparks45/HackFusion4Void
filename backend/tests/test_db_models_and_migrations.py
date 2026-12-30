"""Tests for Phase 2 configuration, SQLAlchemy models, and Alembic migrations."""

from datetime import date
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError

from app.config import ROOT_DIR, Settings
from app.db.session import create_db_engine, create_session_factory, require_database_url
from app.main import app
from app.models import DepartmentDirectory, GrievanceCategoryMaster, MockGrievanceHistory

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _make_alembic_config(database_url: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", database_url)
    return cfg


def test_health_works_without_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    fresh_settings = Settings(_env_file=None)
    assert fresh_settings.database_url is None
    assert fresh_settings.dataset_dir == ROOT_DIR / "data" / "synthetic"

    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_require_database_url_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.db.session.settings.database_url", None)
    with pytest.raises(RuntimeError, match="DATABASE_URL is not configured"):
        require_database_url()


def test_alembic_upgrade_check_and_downgrade_roundtrip(tmp_path: Path) -> None:
    db_file = tmp_path / "phase2_migration_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = _make_alembic_config(db_url)

    command.upgrade(cfg, "head")
    command.check(cfg)

    engine = create_db_engine(db_url)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {
            "department_directory",
            "grievance_category_master",
            "mock_grievance_history",
        }.issubset(tables)

        dept_cols = {col["name"] for col in inspector.get_columns("department_directory")}
        assert dept_cols == {
            "department_id",
            "department_name",
            "service_scope",
            "jurisdiction_type",
            "jurisdiction_mapping",
            "contact_email_demo",
            "contact_channel",
            "mock_webhook_id",
            "is_real_contact",
            "notes",
            "ingested_at",
        }

        cat_cols = {col["name"] for col in inspector.get_columns("grievance_category_master")}
        assert cat_cols == {
            "category_id",
            "category",
            "subcategory",
            "responsible_department_id",
            "responsible_department",
            "default_assignee",
            "sla_days",
            "sensitive",
            "identity_hiding",
            "default_priority",
            "auto_resolution_allowed",
            "policy_note",
            "ingested_at",
        }

        hist_cols = {col["name"] for col in inspector.get_columns("mock_grievance_history")}
        assert hist_cols == {
            "grievance_id",
            "complaint_text",
            "category_id",
            "category",
            "subcategory",
            "department_id",
            "broad_location_taluka",
            "broad_location_locality",
            "submission_date",
            "resolution_date",
            "status",
            "resolution_text",
            "citizen_feedback",
            "priority",
            "sla_days",
            "sensitive",
            "identity_hiding",
            "resolution_actor",
            "ai_auto_closed",
            "data_origin",
            "ingested_at",
        }
    finally:
        engine.dispose()

    command.downgrade(cfg, "base")
    engine = create_db_engine(db_url)
    try:
        tables_after_downgrade = set(inspect(engine).get_table_names())
        assert "department_directory" not in tables_after_downgrade
        assert "grievance_category_master" not in tables_after_downgrade
        assert "mock_grievance_history" not in tables_after_downgrade
    finally:
        engine.dispose()


def test_postgresql_offline_migration_ddl_compiles() -> None:
    cfg = _make_alembic_config("postgresql+psycopg://user:pass@localhost:5432/postgres")
    command.upgrade(cfg, "head", sql=True)


def test_foreign_keys_check_constraints_and_nullable_fields(tmp_path: Path) -> None:
    db_file = tmp_path / "phase2_constraints_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    command.upgrade(_make_alembic_config(db_url), "head")

    engine = create_db_engine(db_url)
    session_factory = create_session_factory(engine)
    try:
        # 1. Invalid responsible_department_id must fail FK constraint
        with session_factory() as session:
            session.add(
                GrievanceCategoryMaster(
                    category_id="C999",
                    category="Test",
                    subcategory="Test",
                    responsible_department_id="D999",
                    responsible_department="Missing Dept",
                    default_assignee="Officer",
                    sla_days=3,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="MEDIUM",
                    auto_resolution_allowed=True,
                    policy_note="Test",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

        # 2. Insert valid department + category, then check sla_days > 0 and history nullable fields
        with session_factory() as session:
            dept = DepartmentDirectory(
                department_id="D001",
                department_name="Public Works Department",
                service_scope="Road maintenance",
                jurisdiction_type="District-wide",
                jurisdiction_mapping="Nanded",
                contact_email_demo="demo-pwd@example.invalid",
                contact_channel="Mock email + mock webhook",
                mock_webhook_id="MOCK-WEBHOOK-D001",
                is_real_contact=False,
                notes="Synthetic demo entry",
            )
            cat = GrievanceCategoryMaster(
                category_id="C001",
                category="Roads and Infrastructure",
                subcategory="Potholes / damaged roads",
                responsible_department_id="D001",
                responsible_department="Public Works Department",
                default_assignee="Duty Officer (Demo)",
                sla_days=5,
                sensitive=False,
                identity_hiding=False,
                default_priority="HIGH",
                auto_resolution_allowed=True,
                policy_note="Test policy",
            )
            session.add(dept)
            session.flush()
            session.add(cat)
            session.commit()

            # Valid unresolved history row with NULL resolution_date and resolution_text
            session.add(
                MockGrievanceHistory(
                    grievance_id="GRV-00001",
                    complaint_text="Sample pothole complaint",
                    category_id="C001",
                    category="Roads and Infrastructure",
                    subcategory="Potholes / damaged roads",
                    department_id="D001",
                    broad_location_taluka="Nanded",
                    broad_location_locality="Vazirabad",
                    submission_date=date(2025, 7, 17),
                    resolution_date=None,
                    status="In Progress",
                    resolution_text=None,
                    citizen_feedback="Not yet provided",
                    priority="HIGH",
                    sla_days=5,
                    sensitive=False,
                    identity_hiding=False,
                    resolution_actor="NOT_RESOLVED",
                    ai_auto_closed=False,
                    data_origin="SYNTHETIC_DEMO",
                )
            )
            session.commit()

            # Invalid sla_days <= 0 must fail check constraint
            session.add(
                GrievanceCategoryMaster(
                    category_id="C998",
                    category="Test",
                    subcategory="Zero SLA",
                    responsible_department_id="D001",
                    responsible_department="Public Works Department",
                    default_assignee="Officer",
                    sla_days=0,
                    sensitive=False,
                    identity_hiding=False,
                    default_priority="LOW",
                    auto_resolution_allowed=True,
                    policy_note="Invalid SLA",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()

            # Invalid history category_id must fail FK constraint
            session.add(
                MockGrievanceHistory(
                    grievance_id="GRV-99999",
                    complaint_text="Bad FK",
                    category_id="C999",
                    category="Missing",
                    subcategory="Missing",
                    department_id="D001",
                    broad_location_taluka="Nanded",
                    broad_location_locality="Vazirabad",
                    submission_date=date(2025, 7, 17),
                    resolution_date=None,
                    status="Submitted",
                    resolution_text=None,
                    citizen_feedback="Not yet provided",
                    priority="LOW",
                    sla_days=1,
                    sensitive=False,
                    identity_hiding=False,
                    resolution_actor="NOT_RESOLVED",
                    ai_auto_closed=False,
                    data_origin="SYNTHETIC_DEMO",
                )
            )
            with pytest.raises(IntegrityError):
                session.commit()
            session.rollback()
    finally:
        engine.dispose()


def test_hosted_postgres_urls_use_the_psycopg_driver() -> None:
    from app.db.session import normalize_database_url

    assert normalize_database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgresql+psycopg://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("sqlite:///x.db") == "sqlite:///x.db"
