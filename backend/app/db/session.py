"""Lazy SQLAlchemy engine and session creation (no connection at import time)."""

from contextlib import nullcontext
import threading

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.config import normalize_database_url, settings

# Non-reentrant lock serializing SQLite writes in single-process tests and local dev.
# PostgreSQL relies on row-level SELECT ... FOR UPDATE and MVCC instead.
sqlite_write_lock = threading.Lock()


def sqlite_write_ctx(db: Session):
    """Return the process-local serialization lock only when bound to SQLite."""
    return sqlite_write_lock if db.get_bind().dialect.name == "sqlite" else nullcontext()


def normalize_database_url(url: str) -> str:
    """Render and Heroku hand out `postgres://` or `postgresql://`; this app uses the psycopg 3 driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def require_database_url(database_url: str | None = None) -> str:
    """Return a configured, driver-normalized database URL or raise a clear configuration error."""
    resolved = database_url or settings.effective_database_url
    if not resolved:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set DATABASE_URL in your environment or root .env file, "
            "or set GRS_DB_MODE=sqlite for isolated local SQLite testing."
        )
    return normalize_database_url(resolved)


def get_database_diagnostic(database_url: str | None = None) -> dict[str, str]:
    """Return non-sensitive active database dialect and target summary for startup diagnostics."""
    resolved = database_url or settings.effective_database_url
    if not resolved:
        return {"dialect": "unconfigured", "target": "none", "db_mode": settings.grs_db_mode}
    parsed = make_url(resolved)
    dialect = parsed.get_backend_name()
    if dialect == "sqlite":
        target = parsed.database or ":memory:"
    else:
        host = parsed.host or "localhost"
        port = f":{parsed.port}" if parsed.port else ""
        target = f"{host}{port}/{parsed.database or ''}"
    return {"dialect": dialect, "target": target, "db_mode": settings.grs_db_mode}


def create_db_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy Engine for PostgreSQL or SQLite test databases."""
    database_url = normalize_database_url(database_url)
    is_sqlite = database_url.startswith("sqlite")
    """Create a SQLAlchemy Engine for PostgreSQL (psycopg v3) or SQLite test databases."""
    normalized_url = normalize_database_url(database_url)
    is_sqlite = normalized_url.startswith("sqlite")
    if is_sqlite:
        engine = create_engine(
            normalized_url,
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(engine, "connect")
        def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

        return engine

    return create_engine(normalized_url, pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a session factory bound to the given engine."""
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
