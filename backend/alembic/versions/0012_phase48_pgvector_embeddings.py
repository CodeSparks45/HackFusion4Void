"""Add pgvector embedding column and cosine HNSW index to knowledge_chunks.

Revision ID: 0012_phase48_pgvector_embeddings
Revises: 0011_phase47_kb_expiry_date
Create Date: 2026-12-24 22:36:00
"""

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa

revision: str = "0012_phase48_pgvector_embeddings"
down_revision: Union[str, Sequence[str], None] = "0011_phase47_kb_expiry_date"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EMBEDDING_DIMENSIONS = 768


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        # Managed databases (for example Render) start without pgvector; this is a no-op where it exists.
        op.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
        op.add_column(
            "knowledge_chunks",
            sa.Column("embedding", Vector(EMBEDDING_DIMENSIONS), nullable=True),
        )
        op.execute(
            sa.text(
                "CREATE INDEX ix_kb_chunks_embedding_hnsw "
                "ON knowledge_chunks USING hnsw (embedding vector_cosine_ops) "
                "WHERE embedding IS NOT NULL"
            )
        )
    else:
        op.add_column(
            "knowledge_chunks",
            sa.Column("embedding", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(sa.text("DROP INDEX IF EXISTS ix_kb_chunks_embedding_hnsw"))
    op.drop_column("knowledge_chunks", "embedding")
