"""Khởi tạo 5 bảng Read-Model cho fruitstore_reporting_db kèm CHECK constraints và indexes.

Revision ID: 0001_init_reporting
Revises:
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0001_init_reporting"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Tạo 5 bảng Read-Model của Reporting Service, CHECK constraints và indexes tối ưu truy vấn."""
    op.create_table(
        "daily_sales_summary",
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column(
            "total_orders", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "pos_orders", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "online_orders", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "cancelled_orders", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "gross_revenue",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "discount_total",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "net_revenue",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "total_orders >= 0", name="chk_daily_sales_total_orders_nonneg"
        ),
        sa.CheckConstraint(
            "pos_orders >= 0", name="chk_daily_sales_pos_orders_nonneg"
        ),
        sa.CheckConstraint(
            "online_orders >= 0", name="chk_daily_sales_online_orders_nonneg"
        ),
        sa.CheckConstraint(
            "cancelled_orders >= 0", name="chk_daily_sales_cancelled_orders_nonneg"
        ),
        sa.CheckConstraint(
            "gross_revenue >= 0", name="chk_daily_sales_gross_revenue_nonneg"
        ),
        sa.CheckConstraint(
            "discount_total >= 0", name="chk_daily_sales_discount_total_nonneg"
        ),
        sa.PrimaryKeyConstraint("report_date"),
    )

    op.create_table(
        "product_sales_summary",
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_sku", sa.String(length=50), nullable=False),
        sa.Column("product_name", sa.String(length=200), nullable=False),
        sa.Column(
            "unit",
            sa.String(length=20),
            server_default=sa.text("'kg'"),
            nullable=False,
        ),
        sa.Column(
            "quantity_sold",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "revenue",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "estimated_cogs",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("quantity_sold >= 0", name="chk_product_sales_qty_nonneg"),
        sa.CheckConstraint("revenue >= 0", name="chk_product_sales_revenue_nonneg"),
        sa.CheckConstraint(
            "estimated_cogs >= 0", name="chk_product_sales_cogs_nonneg"
        ),
        sa.PrimaryKeyConstraint("report_date", "product_id"),
    )
    op.create_index(
        "idx_product_sales_date_rev",
        "product_sales_summary",
        ["report_date", sa.text("revenue DESC")],
        unique=False,
    )

    op.create_table(
        "wastage_summary",
        sa.Column("report_date", sa.Date(), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_name", sa.String(length=200), nullable=False),
        sa.Column(
            "unit",
            sa.String(length=20),
            server_default=sa.text("'kg'"),
            nullable=False,
        ),
        sa.Column(
            "expired_quantity",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "damaged_quantity",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "total_loss_cost",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "expired_quantity >= 0", name="chk_wastage_expired_qty_nonneg"
        ),
        sa.CheckConstraint(
            "damaged_quantity >= 0", name="chk_wastage_damaged_qty_nonneg"
        ),
        sa.CheckConstraint(
            "total_loss_cost >= 0", name="chk_wastage_total_loss_nonneg"
        ),
        sa.PrimaryKeyConstraint("report_date", "product_id"),
    )
    op.create_index(
        "idx_wastage_summary_date",
        "wastage_summary",
        ["report_date"],
        unique=False,
    )

    op.create_table(
        "inventory_snapshots",
        sa.Column("snapshot_date", sa.Date(), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_name", sa.String(length=200), nullable=False),
        sa.Column(
            "total_remaining",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "total_reserved",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "expiring_soon_qty",
            sa.Numeric(precision=10, scale=3),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "inventory_value",
            sa.Numeric(precision=14, scale=2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "total_remaining >= 0", name="chk_inv_snapshot_remaining_nonneg"
        ),
        sa.CheckConstraint(
            "total_reserved >= 0", name="chk_inv_snapshot_reserved_nonneg"
        ),
        sa.CheckConstraint(
            "expiring_soon_qty >= 0", name="chk_inv_snapshot_expiring_nonneg"
        ),
        sa.CheckConstraint(
            "inventory_value >= 0", name="chk_inv_snapshot_value_nonneg"
        ),
        sa.PrimaryKeyConstraint("snapshot_date", "product_id"),
    )
    op.create_index(
        "idx_inventory_snapshots_date",
        "inventory_snapshots",
        ["snapshot_date"],
        unique=False,
    )

    op.create_table(
        "sync_checkpoints",
        sa.Column("source_service", sa.String(length=50), nullable=False),
        sa.Column(
            "last_synced_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'IDLE'"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('IDLE', 'RUNNING', 'SUCCESS', 'FAILED')",
            name="chk_sync_checkpoints_status",
        ),
        sa.PrimaryKeyConstraint("source_service"),
    )


def downgrade() -> None:
    """Xóa toàn bộ indexes và 5 bảng Read-Model của Reporting Service."""
    op.drop_table("sync_checkpoints")
    op.drop_index("idx_inventory_snapshots_date", table_name="inventory_snapshots")
    op.drop_table("inventory_snapshots")
    op.drop_index("idx_wastage_summary_date", table_name="wastage_summary")
    op.drop_table("wastage_summary")
    op.drop_index("idx_product_sales_date_rev", table_name="product_sales_summary")
    op.drop_table("product_sales_summary")
    op.drop_table("daily_sales_summary")
