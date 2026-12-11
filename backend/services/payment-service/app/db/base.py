"""
Module: app.db.base (Payment Service)
Nhiệm vụ: Khai báo lớp `Base` dùng chung cho toàn bộ mô hình SQLAlchemy 2.0 ORM
          của Payment Service (`fruitstore_payment_db`).
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Lớp cơ sở cho mọi model thuộc `fruitstore_payment_db`."""
