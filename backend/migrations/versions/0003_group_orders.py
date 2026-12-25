"""Add group_order_sessions and group_order_entries tables.

Revision ID: 0003_group_orders
Revises: 0002_pref_memory_cleared_at
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_group_orders"
down_revision: str | None = "0002_pref_memory_cleared_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "group_order_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "host_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "cart_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("carts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("restaurant_id", sa.Text(), sa.ForeignKey("restaurants.id"), nullable=False),
        sa.Column("share_token_hash", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default=sa.text("'OPEN'")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("share_token_hash", name="uq_group_order_sessions_token_hash"),
        sa.CheckConstraint(
            "status IN ('OPEN','LOCKED','ORDERED','EXPIRED')",
            name="group_order_status_valid",
        ),
    )
    op.create_index("ix_group_order_sessions_cart_status", "group_order_sessions", ["cart_id", "status"])
    op.create_index("ix_group_order_sessions_host", "group_order_sessions", ["host_user_id"])

    op.create_table(
        "group_order_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("group_order_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("dish_id", sa.Text(), sa.ForeignKey("dishes.id"), nullable=False),
        sa.Column("participant_name", sa.Text(), nullable=False),
        sa.Column("participant_token_hash", sa.Text(), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("quantity BETWEEN 1 AND 25", name="group_entry_quantity_bounds"),
    )
    op.create_index(
        "ix_group_order_entries_session_dish", "group_order_entries", ["session_id", "dish_id"]
    )
    op.create_index(
        "ix_group_order_entries_session_participant",
        "group_order_entries",
        ["session_id", "participant_token_hash"],
    )


def downgrade() -> None:
    op.drop_table("group_order_entries")
    op.drop_table("group_order_sessions")
