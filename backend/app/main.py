"""FastAPI application entry point with correlation middleware and Phase 3 API routers."""

from collections.abc import AsyncIterator
import asyncio
from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.deps import dispose_cached_engines
from app.db.session import get_database_diagnostic
from app.api.v1.admin_audit_logs import router as admin_audit_logs_router
from app.api.v1.admin_grievances import router as admin_grievances_router
from app.api.v1.admin_policies import router as admin_policies_router
from app.api.v1.admin_users import router as admin_users_router
from app.api.v1.adversarial_guard import router as adversarial_guard_router
from app.api.v1.auth import router as auth_router
from app.api.v1.autonomous_routing import router as autonomous_routing_router
from app.api.v1.automation import router as automation_router
from app.api.v1.categories import router as categories_router
from app.api.v1.communications import router as communications_router
from app.api.v1.departments import router as departments_router
from app.api.v1.duplicates import router as duplicates_router
from app.api.v1.evaluations import router as evaluations_router
from app.api.v1.followups import router as followups_router
from app.api.v1.grievances import router as grievances_router
from app.api.v1.intake import router as intake_router
from app.api.v1.knowledge import router as knowledge_router
from app.api.v1.location import router as location_router
from app.api.v1.officer_grievances import router as officer_grievances_router
from app.api.v1.recommendations import router as recommendations_router
from app.api.v1.escalation_timeline import router as escalation_timeline_router
from app.api.v1.sla_actions import router as sla_actions_router
from app.api.v1.task_dependencies import router as task_dependencies_router
from app.api.v1.field_verification import router as field_verification_router
from app.api.v1.workflows import router as workflows_router
from app.config import settings
from app.core.correlation import CorrelationIdMiddleware
from app.core.security import Argon2ConcurrencyExceededError


logger = logging.getLogger("hackfusion.startup")


def _ensure_database_is_current() -> None:
    """Bring a local SQLite database up to the latest migration, or warn loudly for other databases.

    A database that is behind the code makes list and detail pages fail with HTTP 500
    ("no such column"), so a local developer database is upgraded automatically on start-up.
    """
    try:
        from pathlib import Path

        from alembic import command
        from alembic.config import Config
        from alembic.runtime.migration import MigrationContext
        from alembic.script import ScriptDirectory
        from sqlalchemy import create_engine

        url = settings.effective_database_url
        if not url:
            return
        from app.db.session import normalize_database_url

        url = normalize_database_url(url)
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", url)
        script = ScriptDirectory.from_config(cfg)
        heads = set(script.get_heads())
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                current = set(MigrationContext.configure(conn).get_current_heads())
        finally:
            engine.dispose()
        unknown = [rev for rev in current if script.get_revision_or_none(rev) is None] if hasattr(script, "get_revision_or_none") else []
        if not unknown:
            for rev in current:
                try:
                    script.get_revision(rev)
                except Exception:
                    unknown.append(rev)
        if unknown:
            logger.error(
                "This database is marked at %s, which this branch does not have (it came from another "
                "branch). Fix once: cd backend && alembic stamp --purge <last shared revision, for "
                "example 0021_silent_citizen_followups> && alembic upgrade head",
                unknown,
            )
            return
        if current == heads:
            return
        if url.startswith("sqlite"):
            logger.warning("Database is behind (%s); upgrading to %s", sorted(current), sorted(heads))
            command.upgrade(cfg, "head")
        else:
            logger.error(
                "Database is behind the code (at %s, expected %s). Run: alembic upgrade head",
                sorted(current),
                sorted(heads),
            )
    except Exception:
        logger.exception("Could not check database migrations at start-up")


async def _escalation_sweep_loop(interval_seconds: int) -> None:
    """Extension 7: check for missed deadlines on a timer (off unless an interval is set)."""
    from app.api.deps import _get_session_factory
    from app.services.escalation_sweep_service import sweep_missed_deadlines

    while True:
        await asyncio.sleep(interval_seconds)
        try:
            def _once() -> None:
                with _get_session_factory()() as session:
                    sweep_missed_deadlines(session)

            await asyncio.to_thread(_once)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Scheduled escalation sweep failed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Log active database diagnostic (without credentials) and dispose engines on shutdown."""
    diag = get_database_diagnostic()
    logger.warning(
        "HackFusion backend active database: dialect=%s target=%s mode=%s",
        diag["dialect"],
        diag["target"],
        diag["db_mode"],
    )
    _ensure_database_is_current()
    sweep_task = None
    if settings.escalation_sweep_interval_seconds > 0:
        sweep_task = asyncio.create_task(_escalation_sweep_loop(settings.escalation_sweep_interval_seconds))
    try:
        yield
    finally:
        if sweep_task is not None:
            sweep_task.cancel()
        dispose_cached_engines()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    expose_headers=["X-Request-ID", "X-Idempotent-Replay"],
)
app.add_middleware(CorrelationIdMiddleware)


@app.exception_handler(Argon2ConcurrencyExceededError)
def handle_argon2_saturation(
    _request: Request,
    exc: Argon2ConcurrencyExceededError,
) -> JSONResponse:
    """Return HTTP 429 cleanly when concurrent Argon2 hashing capacity is saturated."""
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": str(exc)},
        headers={"Retry-After": "1"},
    )


app.include_router(auth_router)
app.include_router(admin_users_router)
app.include_router(categories_router)
app.include_router(departments_router)
app.include_router(grievances_router)
app.include_router(intake_router)
app.include_router(location_router)
app.include_router(knowledge_router)
app.include_router(duplicates_router)
app.include_router(sla_actions_router)
app.include_router(recommendations_router)
app.include_router(communications_router)
app.include_router(workflows_router)
app.include_router(automation_router)
app.include_router(evaluations_router)
app.include_router(followups_router)
app.include_router(adversarial_guard_router)
app.include_router(officer_grievances_router)
app.include_router(admin_grievances_router)
app.include_router(admin_policies_router)
app.include_router(admin_audit_logs_router)
app.include_router(autonomous_routing_router)
app.include_router(task_dependencies_router)
app.include_router(field_verification_router)
app.include_router(escalation_timeline_router)


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    """Return minimal service liveness and non-sensitive active database dialect."""
    diag = get_database_diagnostic()
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.app_env,
        "database_dialect": diag["dialect"],
        "database_mode": diag["db_mode"],
    }
