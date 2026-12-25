"""Add product_dim and inbound_summary read-model tables for restock suggestions.

Revision ID: 0002_restock_read_models
Revises: 0001_init_reporting
Create Date: 2026-12-25
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_restock_read_models"
down_revision: Union[str, None] = "0001_init_reporting"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "product_dim",
        sa.Column("product_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("category_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("sku", sa.String(length=50), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column(
            "unit",
            sa.String(length=20),
            nullable=False,
            server_default=sa.text("'kg'"),
        ),
        sa.Column(
            "status",
            sa.String(length=25),
            nullable=False,
            server_default=sa.text("'ACTIVE'"),
        ),
        sa.Column(
            "price",
            sa.Numeric(14, 2),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "effective_price",
            sa.Numeric(14, 2),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "is_on_sale",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        sa.Column("sale_type", sa.String(length=20), nullable=True),
        sa.Column(
            "shelf_life_days",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("7"),
        ),
        sa.Column("last_supplier_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "last_unit_cost",
            sa.Numeric(14, 2),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_product_dim_category_id", "product_dim", ["category_id"])

    op.create_table(
        "inbound_summary",
        sa.Column("report_date", sa.Date(), primary_key=True),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "received_quantity",
            sa.Numeric(10, 3),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("received_quantity >= 0", name="chk_inbound_qty_nonneg"),
    )
    op.create_index("idx_inbound_summary_date", "inbound_summary", ["report_date"])


def downgrade() -> None:
    op.drop_index("idx_inbound_summary_date", table_name="inbound_summary")
    op.drop_table("inbound_summary")
    op.drop_index("ix_product_dim_category_id", table_name="product_dim")
    op.drop_table("product_dim")
