"""Add payment_reconciliation_cases table for late payment reconciliation.

Revision ID: 0004_payment_reconciliation
Revises: 0003_notify_and_limits
Create Date: 2026-12-25
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_payment_reconciliation"
down_revision: Union[str, None] = "0003_notify_and_limits"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "payment_reconciliation_cases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("payment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("method", sa.String(length=30), nullable=False),
        sa.Column("provider_transaction_id", sa.String(length=150), nullable=True),
        sa.Column(
            "case_type",
            sa.String(length=30),
            nullable=False,
            server_default=sa.text("'LATE_PAYMENT'"),
        ),
        sa.Column("order_status_at_receipt", sa.String(length=25), nullable=False),
        sa.Column("resolution", sa.String(length=30), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'OPEN'"),
        ),
        sa.Column("details", sa.JSON(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "resolution IN ('RESTORED', 'REFUND_REQUIRED', 'REFUNDED', 'MANUAL_RESOLVED')",
            name="chk_recon_cases_resolution",
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'RESOLVED')",
            name="chk_recon_cases_status",
        ),
        sa.CheckConstraint("amount >= 0", name="chk_recon_cases_amount_nonneg"),
    )
    op.create_index(
        "ix_payment_reconciliation_cases_order_id",
        "payment_reconciliation_cases",
        ["order_id"],
    )
    op.create_index(
        "ix_payment_reconciliation_cases_payment_id",
        "payment_reconciliation_cases",
        ["payment_id"],
        unique=True,
    )
    op.create_index(
        "idx_recon_cases_status_created",
        "payment_reconciliation_cases",
        ["status", sa.text("created_at DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_recon_cases_status_created",
        table_name="payment_reconciliation_cases",
    )
    op.drop_index(
        "ix_payment_reconciliation_cases_payment_id",
        table_name="payment_reconciliation_cases",
    )
    op.drop_index(
        "ix_payment_reconciliation_cases_order_id",
        table_name="payment_reconciliation_cases",
    )
    op.drop_table("payment_reconciliation_cases")
