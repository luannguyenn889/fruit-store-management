"""Bổ sung recommended_products_json, feedback và các cột token nguyên cho chat_messages.

Revision ID: 0003_add_products_feedback_tokens
Revises: 0002_add_guest_token_and_usage
Create Date: 2026-12-10
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_products_feedback_tokens"
down_revision: Union[str, None] = "0002_add_guest_token_and_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "chat_messages",
        sa.Column("recommended_products_json", sa.Text(), nullable=True),
    )
    op.add_column(
        "chat_messages",
        sa.Column("feedback", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "chat_messages",
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "chat_messages",
        sa.Column("candidates_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "chat_messages",
        sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    with op.batch_alter_table("chat_messages") as batch_op:
        batch_op.drop_column("total_tokens")
        batch_op.drop_column("candidates_tokens")
        batch_op.drop_column("prompt_tokens")
        batch_op.drop_column("feedback")
        batch_op.drop_column("recommended_products_json")
