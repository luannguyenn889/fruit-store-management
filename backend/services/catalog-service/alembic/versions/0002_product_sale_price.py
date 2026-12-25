"""Add time-boxed sale price columns to products.

Revision ID: 0002_product_sale_price
Revises: 0001_init_catalog
Create Date: 2026-12-25
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_product_sale_price"
down_revision: Union[str, None] = "0001_init_catalog"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("products") as batch_op:
        batch_op.add_column(sa.Column("sale_price", sa.Numeric(14, 2), nullable=True))
        batch_op.add_column(
            sa.Column("sale_starts_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(
            sa.Column("sale_ends_at", sa.DateTime(timezone=True), nullable=True)
        )
        batch_op.add_column(sa.Column("sale_type", sa.String(length=20), nullable=True))
        batch_op.add_column(
            sa.Column("sale_reason", sa.String(length=255), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_products_sale_price_valid",
            "sale_price IS NULL OR (sale_price >= 0 AND sale_price < price)",
        )
        batch_op.create_check_constraint(
            "ck_products_sale_type",
            "sale_type IS NULL OR sale_type IN ('EXPIRY_MARKDOWN', 'FLASH_SALE', 'MANUAL')",
        )


def downgrade() -> None:
    with op.batch_alter_table("products") as batch_op:
        batch_op.drop_constraint("ck_products_sale_type", type_="check")
        batch_op.drop_constraint("ck_products_sale_price_valid", type_="check")
        batch_op.drop_column("sale_reason")
        batch_op.drop_column("sale_type")
        batch_op.drop_column("sale_ends_at")
        batch_op.drop_column("sale_starts_at")
        batch_op.drop_column("sale_price")
