"""Add semantic embeddings to mock_grievance_history for case-memory retrieval.

Revision ID: 0022_history_semantic_embeddings
Revises: 0021_silent_citizen_followups
Create Date: 2026-12-30 12:00:00
"""

from typing import Sequence, Union

from alembic import op
from pgvector.sqlalchemy import Vector
import sqlalchemy as sa

revision: str = "0022_history_semantic_embeddings"
down_revision: Union[str, Sequence[str], None] = "0021_silent_citizen_followups"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EMBEDDING_DIMENSIONS = 768
TABLE = "mock_grievance_history"


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    vector_type = Vector(EMBEDDING_DIMENSIONS) if dialect == "postgresql" else sa.Text()
    with op.batch_alter_table(TABLE) as batch:
        batch.add_column(sa.Column("embedding", vector_type, nullable=True))
        batch.add_column(sa.Column("embedding_provider", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("embedding_model", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("embedded_at", sa.DateTime(timezone=True), nullable=True))
    if dialect == "postgresql":
        op.execute(
            sa.text(
                "CREATE INDEX ix_history_embedding_hnsw "
                f"ON {TABLE} USING hnsw (embedding vector_cosine_ops) "
                "WHERE embedding IS NOT NULL"
            )
        )


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute(sa.text("DROP INDEX IF EXISTS ix_history_embedding_hnsw"))
    with op.batch_alter_table(TABLE) as batch:
        batch.drop_column("embedded_at")
        batch.drop_column("embedding_model")
        batch.drop_column("embedding_provider")
        batch.drop_column("embedding")
