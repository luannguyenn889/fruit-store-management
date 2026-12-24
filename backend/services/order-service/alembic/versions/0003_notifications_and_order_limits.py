"""Thêm bảng notification_outbox, notifications và order_limit_settings.

Revision ID: 0003_notify_and_limits
Revises: 0002_loyalty_and_coupons
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003_notify_and_limits"
down_revision: Union[str, None] = "0002_loyalty_and_coupons"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Tạo 3 bảng mới phục vụ thông báo thanh toán bất đồng bộ và giới hạn đơn hàng cấu hình được."""
    op.create_table(
        "notification_outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("event_type", sa.String(length=50), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("dedupe_key", sa.String(length=150), nullable=False, unique=True),
        sa.Column(
            "order_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("orders.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'PENDING'"),
        ),
        sa.Column(
            "attempts",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL')",
            name="chk_notification_outbox_channel",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SENT', 'FAILED', 'SKIPPED')",
            name="chk_notification_outbox_status",
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name="chk_notification_outbox_attempts_nonneg",
        ),
    )
    op.create_index(
        "ix_notification_outbox_dedupe_key",
        "notification_outbox",
        ["dedupe_key"],
        unique=True,
    )
    op.create_index(
        "ix_notification_outbox_order_id",
        "notification_outbox",
        ["order_id"],
    )
    op.create_index(
        "ix_notification_outbox_customer_id",
        "notification_outbox",
        ["customer_id"],
    )
    op.create_index(
        "ix_notification_outbox_pending",
        "notification_outbox",
        ["status", "next_attempt_at"],
    )

    op.create_table(
        "notifications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "customer_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("customers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(length=30), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=True),
        sa.Column("dedupe_key", sa.String(length=150), nullable=False, unique=True),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_notifications_customer_id",
        "notifications",
        ["customer_id"],
    )
    op.create_index(
        "ix_notifications_user_id",
        "notifications",
        ["user_id"],
    )
    op.create_index(
        "ix_notifications_user_created",
        "notifications",
        ["user_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "order_limit_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column(
            "online_max_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("10000000.00"),
        ),
        sa.Column(
            "online_vip_max_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("30000000.00"),
        ),
        sa.Column("vip_tiers", sa.JSON(), nullable=False),
        sa.Column(
            "pos_max_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("50000000.00"),
        ),
        sa.Column(
            "max_line_items",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("30"),
        ),
        sa.Column(
            "online_max_weight_kg",
            sa.Numeric(precision=10, scale=3),
            nullable=False,
            server_default=sa.text("50.000"),
        ),
        sa.Column(
            "max_pending_orders_per_customer",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("2"),
        ),
        sa.Column("updated_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("id = 1", name="chk_order_limit_settings_singleton"),
        sa.CheckConstraint(
            "online_max_amount > 0", name="chk_order_limit_online_max_pos"
        ),
        sa.CheckConstraint(
            "online_vip_max_amount > 0", name="chk_order_limit_online_vip_max_pos"
        ),
        sa.CheckConstraint("pos_max_amount > 0", name="chk_order_limit_pos_max_pos"),
        sa.CheckConstraint("max_line_items >= 1", name="chk_order_limit_max_items_pos"),
        sa.CheckConstraint(
            "online_max_weight_kg > 0", name="chk_order_limit_max_weight_pos"
        ),
        sa.CheckConstraint(
            "max_pending_orders_per_customer >= 1",
            name="chk_order_limit_max_pending_pos",
        ),
    )
    op.execute(
        """
        INSERT INTO order_limit_settings (
            id, online_max_amount, online_vip_max_amount, vip_tiers,
            pos_max_amount, max_line_items, online_max_weight_kg, max_pending_orders_per_customer
        )
        VALUES (1, 10000000.00, 30000000.00, '["GOLD", "VIP"]', 50000000.00, 30, 50.000, 2)
        ON CONFLICT (id) DO NOTHING
        """
    )


def downgrade() -> None:
    """Xóa 3 bảng notification_outbox, notifications và order_limit_settings."""
    op.drop_table("order_limit_settings")
    op.drop_index("ix_notifications_user_created", table_name="notifications")
    op.drop_index("ix_notifications_user_id", table_name="notifications")
    op.drop_index("ix_notifications_customer_id", table_name="notifications")
    op.drop_table("notifications")
    op.drop_index("ix_notification_outbox_pending", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_customer_id", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_order_id", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_dedupe_key", table_name="notification_outbox")
    op.drop_table("notification_outbox")
