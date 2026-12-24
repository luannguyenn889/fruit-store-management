"""Mở rộng khách hàng thân thiết VIP, sổ cái điểm loyalty và hệ thống mã khuyến mãi (coupons).

Revision ID: 0002_loyalty_and_coupons
Revises: 0001_init_order
Create Date: 2026-12-24
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0002_loyalty_and_coupons"
down_revision: Union[str, None] = "0001_init_order"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Bổ sung cột thành viên/VIP cho customers, tạo bảng loyalty_point_ledger, coupons, coupon_redemptions và mở rộng orders."""
    # 1. Mở rộng bảng customers
    op.add_column(
        "customers",
        sa.Column(
            "is_loyalty_member",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
    )
    op.add_column(
        "customers",
        sa.Column("loyalty_enrolled_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "customers",
        sa.Column(
            "tier",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'STANDARD'"),
        ),
    )
    op.add_column(
        "customers",
        sa.Column(
            "total_spent_12m",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "customers",
        sa.Column("date_of_birth", sa.Date(), nullable=True),
    )
    op.add_column(
        "customers",
        sa.Column("tier_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "customers",
        sa.Column("tier_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        "chk_customers_tier",
        "customers",
        "tier IN ('STANDARD', 'SILVER', 'GOLD', 'VIP')",
    )
    op.create_check_constraint(
        "chk_customers_total_spent_12m_nonneg",
        "customers",
        "total_spent_12m >= 0",
    )
    op.create_index(
        "ix_customers_is_loyalty_member",
        "customers",
        ["is_loyalty_member"],
        unique=False,
    )
    op.create_index("ix_customers_tier", "customers", ["tier"], unique=False)

    # 2. Tạo bảng coupons
    op.create_table(
        "coupons",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("discount_type", sa.String(length=20), nullable=False),
        sa.Column("discount_value", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "max_discount_amount", sa.Numeric(precision=14, scale=2), nullable=True
        ),
        sa.Column(
            "min_order_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=False),
        sa.Column("usage_limit", sa.Integer(), nullable=True),
        sa.Column(
            "used_count", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
        sa.Column(
            "per_user_limit", sa.Integer(), nullable=False, server_default=sa.text("1")
        ),
        sa.Column("eligible_tiers", sa.JSON(), nullable=True),
        sa.Column("applicable_product_ids", sa.JSON(), nullable=True),
        sa.Column(
            "channel",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'ALL'"),
        ),
        sa.Column("target_customer_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "source_type",
            sa.String(length=30),
            nullable=False,
            server_default=sa.text("'MANUAL'"),
        ),
        sa.Column("auto_grant_key", sa.String(length=120), nullable=True),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.text("TRUE")
        ),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "discount_type IN ('PERCENT', 'FIXED_AMOUNT', 'FREESHIP', 'COMBO')",
            name="chk_coupons_discount_type",
        ),
        sa.CheckConstraint(
            "discount_value >= 0", name="chk_coupons_discount_value_nonneg"
        ),
        sa.CheckConstraint(
            "max_discount_amount IS NULL OR max_discount_amount >= 0",
            name="chk_coupons_max_discount_nonneg",
        ),
        sa.CheckConstraint(
            "min_order_amount >= 0", name="chk_coupons_min_order_amount_nonneg"
        ),
        sa.CheckConstraint("valid_to > valid_from", name="chk_coupons_valid_range"),
        sa.CheckConstraint(
            "usage_limit IS NULL OR usage_limit > 0",
            name="chk_coupons_usage_limit_pos",
        ),
        sa.CheckConstraint("used_count >= 0", name="chk_coupons_used_count_nonneg"),
        sa.CheckConstraint(
            "usage_limit IS NULL OR used_count <= usage_limit",
            name="chk_coupons_used_lte_limit",
        ),
        sa.CheckConstraint(
            "per_user_limit > 0", name="chk_coupons_per_user_limit_pos"
        ),
        sa.CheckConstraint(
            "channel IN ('ALL', 'POS', 'ONLINE')", name="chk_coupons_channel"
        ),
        sa.CheckConstraint(
            "source_type IN ('MANUAL', 'BIRTHDAY_AUTO', 'TIER_REWARD')",
            name="chk_coupons_source_type",
        ),
        sa.ForeignKeyConstraint(
            ["target_customer_id"], ["customers.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_coupons_code", "coupons", ["code"], unique=True)
    op.create_index(
        "ix_coupons_target_customer_id", "coupons", ["target_customer_id"], unique=False
    )
    op.create_index(
        "ix_coupons_auto_grant_key", "coupons", ["auto_grant_key"], unique=True
    )
    op.create_index(
        "idx_coupons_active_window",
        "coupons",
        ["is_active", "valid_from", "valid_to"],
        unique=False,
    )

    # 3. Mở rộng bảng orders (snapshot coupon & phân rã giảm giá/điểm)
    op.add_column(
        "orders",
        sa.Column("coupon_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("coupon_code_snapshot", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column(
            "coupon_discount_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "tier_discount_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "points_redeemed", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "points_discount_amount",
            sa.Numeric(precision=14, scale=2),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "orders",
        sa.Column(
            "points_earned", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    )
    op.create_foreign_key(
        "fk_orders_coupon_id",
        "orders",
        "coupons",
        ["coupon_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_orders_coupon_id", "orders", ["coupon_id"], unique=False)
    op.create_check_constraint(
        "chk_orders_coupon_discount_nonneg", "orders", "coupon_discount_amount >= 0"
    )
    op.create_check_constraint(
        "chk_orders_tier_discount_nonneg", "orders", "tier_discount_amount >= 0"
    )
    op.create_check_constraint(
        "chk_orders_points_redeemed_nonneg", "orders", "points_redeemed >= 0"
    )
    op.create_check_constraint(
        "chk_orders_points_discount_nonneg", "orders", "points_discount_amount >= 0"
    )
    op.create_check_constraint(
        "chk_orders_points_earned_nonneg", "orders", "points_earned >= 0"
    )

    # 4. Tạo bảng coupon_redemptions
    op.create_table(
        "coupon_redemptions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("coupon_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("coupon_code_snapshot", sa.String(length=50), nullable=False),
        sa.Column("discount_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'RESERVED'"),
        ),
        sa.Column(
            "reserved_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("redeemed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('RESERVED', 'REDEEMED', 'RELEASED')",
            name="chk_coupon_redemptions_status",
        ),
        sa.CheckConstraint(
            "discount_amount >= 0", name="chk_coupon_redemptions_discount_nonneg"
        ),
        sa.ForeignKeyConstraint(["coupon_id"], ["coupons.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_coupon_redemptions_coupon_id",
        "coupon_redemptions",
        ["coupon_id"],
        unique=False,
    )
    op.create_index(
        "ix_coupon_redemptions_order_id",
        "coupon_redemptions",
        ["order_id"],
        unique=True,
    )
    op.create_index(
        "ix_coupon_redemptions_customer_id",
        "coupon_redemptions",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        "idx_coupon_redemptions_coupon_customer_status",
        "coupon_redemptions",
        ["coupon_id", "customer_id", "status"],
        unique=False,
    )

    # 5. Tạo bảng loyalty_point_ledger
    op.create_table(
        "loyalty_point_ledger",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("entry_type", sa.String(length=25), nullable=False),
        sa.Column("points_delta", sa.Integer(), nullable=False),
        sa.Column("remaining_points", sa.Integer(), nullable=True),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "entry_type IN ('EARN', 'REDEEM', 'BONUS', 'EXPIRE', 'REFUND_CLAWBACK')",
            name="chk_loyalty_ledger_entry_type",
        ),
        sa.CheckConstraint(
            "points_delta != 0", name="chk_loyalty_ledger_delta_nonzero"
        ),
        sa.CheckConstraint(
            "balance_after >= 0", name="chk_loyalty_ledger_balance_nonneg"
        ),
        sa.CheckConstraint(
            "remaining_points IS NULL OR remaining_points >= 0",
            name="chk_loyalty_ledger_remaining_nonneg",
        ),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_loyalty_point_ledger_customer_id",
        "loyalty_point_ledger",
        ["customer_id"],
        unique=False,
    )
    op.create_index(
        "ix_loyalty_point_ledger_order_id",
        "loyalty_point_ledger",
        ["order_id"],
        unique=False,
    )
    op.create_index(
        "ix_loyalty_point_ledger_idempotency_key",
        "loyalty_point_ledger",
        ["idempotency_key"],
        unique=True,
    )
    op.create_index(
        "idx_loyalty_ledger_customer_created",
        "loyalty_point_ledger",
        ["customer_id", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index(
        "idx_loyalty_ledger_expires_at",
        "loyalty_point_ledger",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    """Hoàn tác toàn bộ bảng và cột Loyalty & Coupons về phiên bản 0001_init_order."""
    op.drop_table("loyalty_point_ledger")
    op.drop_table("coupon_redemptions")

    op.drop_constraint("chk_orders_points_earned_nonneg", "orders", type_="check")
    op.drop_constraint("chk_orders_points_discount_nonneg", "orders", type_="check")
    op.drop_constraint("chk_orders_points_redeemed_nonneg", "orders", type_="check")
    op.drop_constraint("chk_orders_tier_discount_nonneg", "orders", type_="check")
    op.drop_constraint("chk_orders_coupon_discount_nonneg", "orders", type_="check")
    op.drop_index("ix_orders_coupon_id", table_name="orders")
    op.drop_constraint("fk_orders_coupon_id", "orders", type_="foreignkey")
    op.drop_column("orders", "points_earned")
    op.drop_column("orders", "points_discount_amount")
    op.drop_column("orders", "points_redeemed")
    op.drop_column("orders", "tier_discount_amount")
    op.drop_column("orders", "coupon_discount_amount")
    op.drop_column("orders", "coupon_code_snapshot")
    op.drop_column("orders", "coupon_id")

    op.drop_table("coupons")

    op.drop_index("ix_customers_tier", table_name="customers")
    op.drop_index("ix_customers_is_loyalty_member", table_name="customers")
    op.drop_constraint("chk_customers_total_spent_12m_nonneg", "customers", type_="check")
    op.drop_constraint("chk_customers_tier", "customers", type_="check")
    op.drop_column("customers", "tier_expires_at")
    op.drop_column("customers", "tier_updated_at")
    op.drop_column("customers", "date_of_birth")
    op.drop_column("customers", "total_spent_12m")
    op.drop_column("customers", "tier")
    op.drop_column("customers", "loyalty_enrolled_at")
    op.drop_column("customers", "is_loyalty_member")
