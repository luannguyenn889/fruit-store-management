"""Bảo vệ phiên khách cũ và lưu trạng thái lượt chat SSE."""

from alembic import op
import sqlalchemy as sa


revision = "0004_chat_stream_turns"
down_revision = "0003_products_feedback_tokens"
branch_labels = None
depends_on = None


def upgrade() -> None:
    sessions = sa.table(
        "chat_sessions",
        sa.column("user_id", sa.Uuid()),
        sa.column("guest_token", sa.String(64)),
    )
    token = (
        sa.func.lower(sa.func.hex(sa.func.randomblob(32)))
        if op.get_context().dialect.name == "sqlite"
        else sa.func.replace(sa.cast(sa.func.gen_random_uuid(), sa.String()), "-", "")
    )
    op.execute(
        sessions.update().where(
            sessions.c.user_id.is_(None),
            sa.or_(sessions.c.guest_token.is_(None), sessions.c.guest_token == ""),
        ).values(guest_token=token)
    )

    op.create_table(
        "chat_stream_turns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_message_id", sa.Uuid(), nullable=False),
        sa.Column("assistant_message_id", sa.Uuid(), nullable=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.ForeignKeyConstraint(["user_message_id"], ["chat_messages.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["assistant_message_id"], ["chat_messages.id"], ondelete="SET NULL"),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'stopped')",
            name="ck_chat_stream_turn_status",
        ),
    )
    op.create_index("ix_chat_stream_turns_user_message_id", "chat_stream_turns", ["user_message_id"])


def downgrade() -> None:
    op.drop_index("ix_chat_stream_turns_user_message_id", table_name="chat_stream_turns")
    op.drop_table("chat_stream_turns")
