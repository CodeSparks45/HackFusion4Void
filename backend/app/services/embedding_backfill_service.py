"""Safe, resumable embedding backfill for existing knowledge chunks using table owner/migrator role."""

import logging
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.embedding_service import EmbeddingError, EmbeddingService, get_embedding_service
from app.config import settings
from app.models.knowledge import KnowledgeChunk, KnowledgeEmbeddingStatus

logger = logging.getLogger(__name__)


def backfill_pending_embeddings(
    db: Session,
    *,
    embedding_service: EmbeddingService | None = None,
    batch_size: int = 10,
    limit: int | None = None,
) -> tuple[int, int, int]:
    """Find chunks with PENDING_PGVECTOR or NULL embedding and embed them safely.

    Never overwrites immutable chunk_text or content_sha256.
    Returns (processed_count, indexed_count, failed_count).
    """
    emb_svc = embedding_service or get_embedding_service(settings)

    stmt = (
        select(KnowledgeChunk)
        .where(
            (KnowledgeChunk.embedding_status == KnowledgeEmbeddingStatus.PENDING_PGVECTOR.value)
            | (KnowledgeChunk.embedding.is_(None))
        )
        .order_by(KnowledgeChunk.chunk_id.asc())
    )
    if limit is not None:
        stmt = stmt.limit(limit)

    pending_chunks = list(db.scalars(stmt).all())
    if not pending_chunks:
        return 0, 0, 0

    processed = 0
    indexed = 0
    failed = 0

    for i in range(0, len(pending_chunks), batch_size):
        batch = pending_chunks[i : i + batch_size]
        texts = [c.chunk_text for c in batch]
        try:
            vectors = emb_svc.embed_texts(texts, task_type="RETRIEVAL_DOCUMENT")
            if len(vectors) != len(batch):
                raise ValueError(f"Expected {len(batch)} embeddings, got {len(vectors)}.")
            provider_name = getattr(emb_svc, "provider_name", settings.ai_embedding_provider)
            model_name = getattr(emb_svc, "model_name", settings.ai_embedding_model)
            for chunk, vec in zip(batch, vectors):
                chunk.embedding = vec
                chunk.embedding_provider = provider_name
                chunk.embedding_model = model_name
                chunk.embedding_status = KnowledgeEmbeddingStatus.INDEXED.value
                indexed += 1
                processed += 1
            db.commit()
        except EmbeddingError as exc:
            db.rollback()
            logger.warning("Batch embedding generation failed: %s; keeping batch pending.", exc)
            failed += len(batch)
            processed += len(batch)
        except Exception as exc:
            db.rollback()
            logger.error("Unexpected error backfilling embeddings: %s", exc)
            failed += len(batch)
            processed += len(batch)

    return processed, indexed, failed


def history_embedding_text(row) -> str:
    """Text embedded for a past case: the problem as the citizen described it, not the fix."""
    return f"{row.category}. {row.subcategory}. {row.complaint_text}".strip()


def backfill_history_embeddings(
    db: Session,
    *,
    embedding_service: EmbeddingService | None = None,
    batch_size: int = 25,
    limit: int | None = None,
    reembed_all: bool = False,
) -> tuple[int, int, int]:
    """Embed past cases so case memory can match by meaning, in any language.

    Resumable and idempotent: only rows without an embedding are processed unless ``reembed_all``.
    Sensitive and identity-hiding cases are skipped on purpose; their text is never sent to an
    embedding provider. Returns (processed, indexed, failed).
    """
    from app.db.types import utc_now
    from app.models.grievance_history import MockGrievanceHistory

    emb_svc = embedding_service or get_embedding_service(settings)
    stmt = select(MockGrievanceHistory).where(
        MockGrievanceHistory.sensitive.is_(False),
        MockGrievanceHistory.identity_hiding.is_(False),
    )
    if not reembed_all:
        stmt = stmt.where(MockGrievanceHistory.embedding.is_(None))
    stmt = stmt.order_by(MockGrievanceHistory.grievance_id.asc())
    if limit is not None:
        stmt = stmt.limit(limit)
    rows = list(db.scalars(stmt).all())

    processed = indexed = failed = 0
    provider_name = getattr(emb_svc, "provider_name", settings.ai_embedding_provider)
    model_name = getattr(emb_svc, "model_name", settings.ai_embedding_model)
    for i in range(0, len(rows), batch_size):
        batch = rows[i : i + batch_size]
        try:
            vectors = emb_svc.embed_texts(
                [history_embedding_text(r) for r in batch], task_type="RETRIEVAL_DOCUMENT"
            )
            if len(vectors) != len(batch):
                raise ValueError(f"Expected {len(batch)} embeddings, got {len(vectors)}.")
            now = utc_now()
            for row, vec in zip(batch, vectors):
                row.embedding = vec
                row.embedding_provider = provider_name
                row.embedding_model = model_name
                row.embedded_at = now
            db.commit()
            indexed += len(batch)
        except Exception as exc:  # isolate: one bad batch never stops the rest
            db.rollback()
            logger.warning("History embedding batch failed (%s); batch left un-embedded.", type(exc).__name__)
            failed += len(batch)
        processed += len(batch)
    return processed, indexed, failed
