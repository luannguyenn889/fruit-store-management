"""
Module: app.db.base (Reporting Service)
Nhiệm vụ: Khai báo lớp cơ sở `Base` (DeclarativeBase của SQLAlchemy 2.0) cho toàn bộ
          5 bảng Read-Model thuộc `fruitstore_reporting_db`.
"""

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Lớp cơ sở ORM cho các bảng Read-Model trong Reporting Service."""

    pass
