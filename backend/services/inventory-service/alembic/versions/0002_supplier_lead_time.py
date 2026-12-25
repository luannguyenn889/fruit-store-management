"""Add lead_time_days and order_cycle_days to suppliers.

Revision ID: 0002_supplier_lead_time
Revises: 0001_init_inventory
Create Date: 2026-12-25
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_supplier_lead_time"
down_revision: Union[str, None] = "0001_init_inventory"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("suppliers") as batch_op:
        batch_op.add_column(
            sa.Column(
                "lead_time_days",
                sa.SmallInteger(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "order_cycle_days",
                sa.SmallInteger(),
                nullable=False,
                server_default=sa.text("2"),
            )
        )
        batch_op.create_check_constraint(
            "chk_suppliers_lead_time_nonneg", "lead_time_days >= 0"
        )
        batch_op.create_check_constraint(
            "chk_suppliers_order_cycle_pos", "order_cycle_days >= 1"
        )


def downgrade() -> None:
    with op.batch_alter_table("suppliers") as batch_op:
        batch_op.drop_constraint("chk_suppliers_order_cycle_pos", type_="check")
        batch_op.drop_constraint("chk_suppliers_lead_time_nonneg", type_="check")
        batch_op.drop_column("order_cycle_days")
        batch_op.drop_column("lead_time_days")
