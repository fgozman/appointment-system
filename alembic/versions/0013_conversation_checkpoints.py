"""Conversation checkpoints (Phase 8, SPEC 12.1): LangGraph's Postgres checkpointer tables.

The tables of `langgraph-checkpoint-postgres` (its migrations 0-9, as of 3.2) live in their
own schema `langgraph`; `checkpoint_migrations` records them as applied, so the library's
`setup()` is never needed and the app never migrates at startup. They carry no company:
a thread id is only reachable through its session row, which row-level security guards.
`app_api` (the API) and `app_jobs` (retention) may read and write them; other roles not.

Revision ID: 0013
Revises: 0012
Create Date: 2026-03-07
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LIBRARY_MIGRATIONS = 10
TABLES = ("checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes")


def upgrade() -> None:
    op.execute("CREATE SCHEMA langgraph")
    op.execute("CREATE TABLE langgraph.checkpoint_migrations (v integer PRIMARY KEY)")
    op.execute(
        """
        CREATE TABLE langgraph.checkpoints (
          thread_id text NOT NULL,
          checkpoint_ns text NOT NULL DEFAULT '',
          checkpoint_id text NOT NULL,
          parent_checkpoint_id text,
          type text,
          checkpoint jsonb NOT NULL,
          metadata jsonb NOT NULL DEFAULT '{}',
          PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE langgraph.checkpoint_blobs (
          thread_id text NOT NULL,
          checkpoint_ns text NOT NULL DEFAULT '',
          channel text NOT NULL,
          version text NOT NULL,
          type text NOT NULL,
          blob bytea,
          PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE langgraph.checkpoint_writes (
          thread_id text NOT NULL,
          checkpoint_ns text NOT NULL DEFAULT '',
          checkpoint_id text NOT NULL,
          task_id text NOT NULL,
          idx integer NOT NULL,
          channel text NOT NULL,
          type text,
          blob bytea NOT NULL,
          task_path text NOT NULL DEFAULT '',
          PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
        )
        """
    )
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        op.execute(f"CREATE INDEX {table}_thread_id_idx ON langgraph.{table} (thread_id)")
    op.execute(
        "INSERT INTO langgraph.checkpoint_migrations (v) "
        f"SELECT generate_series(0, {LIBRARY_MIGRATIONS - 1})"
    )
    op.execute("GRANT USAGE ON SCHEMA langgraph TO app_api, app_jobs")
    tables = ", ".join(f"langgraph.{t}" for t in TABLES)
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tables} TO app_api, app_jobs")


def downgrade() -> None:
    op.execute("DROP SCHEMA langgraph CASCADE")
