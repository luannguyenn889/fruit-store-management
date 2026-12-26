"""Cho phép đăng ký tài khoản chỉ bằng số điện thoại."""

from alembic import op
import sqlalchemy as sa

revision = "0003_allow_phone_only_accounts"
down_revision = "0002_auth_security_and_reset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.alter_column("email", existing_type=sa.String(length=255), nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("users") as batch:
        batch.alter_column("email", existing_type=sa.String(length=255), nullable=False)
