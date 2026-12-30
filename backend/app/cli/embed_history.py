"""Embed the past-case corpus so case memory can match by meaning.

Usage (from backend/):
    GRS_DB_MODE=sqlite python -m app.cli.embed_history [--limit N] [--reembed-all]

Needs GEMINI_API_KEY (or AI_EMBEDDING_PROVIDER=mock for an offline smoke test, which is NOT semantic).
Safe to re-run: only cases without an embedding are processed. Sensitive and identity-hiding
cases are skipped on purpose.
"""

from __future__ import annotations

import argparse
import sys

from sqlalchemy import func, select

from app.db.session import create_db_engine, create_session_factory, require_database_url
from app.models.grievance_history import MockGrievanceHistory
from app.services.embedding_backfill_service import backfill_history_embeddings


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--reembed-all", action="store_true")
    args = p.parse_args()

    engine = create_db_engine(require_database_url())
    try:
        with create_session_factory(engine)() as db:
            processed, indexed, failed = backfill_history_embeddings(
                db, limit=args.limit, reembed_all=args.reembed_all
            )
            total = db.scalar(select(func.count()).select_from(MockGrievanceHistory)) or 0
            have = db.scalar(
                select(func.count()).select_from(MockGrievanceHistory).where(
                    MockGrievanceHistory.embedding.is_not(None)
                )
            ) or 0
        print(f"processed={processed} indexed={indexed} failed={failed}")
        print(f"cases with embeddings: {have}/{total} (sensitive cases are skipped by design)")
        return 1 if failed else 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
