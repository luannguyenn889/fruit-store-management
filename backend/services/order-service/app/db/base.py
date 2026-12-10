"""
Module: app.db.base (Order Service)
Nhiệm vụ: Khai báo lớp cơ sở `Base` (DeclarativeBase của SQLAlchemy 2.0) cho toàn bộ
          5 bảng dữ liệu thuộc `fruitstore_order_db`.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Lớp cơ sở ORM cho các model trong Order Service."""

    pass
