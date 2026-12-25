"""
Module: app.models.reporting (Reporting Service)
Nhiệm vụ: Định nghĩa 5 ORM models SQLAlchemy 2.0 Async cho Read-Model trong `fruitstore_reporting_db`:
          1. `DailySalesSummary` (`daily_sales_summary`): Tổng hợp doanh thu & số đơn theo ngày.
          2. `ProductSalesSummary` (`product_sales_summary`): Thống kê sản phẩm bán chạy theo ngày.
          3. `WastageSummary` (`wastage_summary`): Tổng hợp hao hụt hàng hết hạn & dập hỏng.
          4. `InventorySnapshot` (`inventory_snapshots`): Ảnh chụp giá trị tồn kho & lô sắp hết hạn theo ngày.
          5. `SyncCheckpoint` (`sync_checkpoints`): Điểm mốc đồng bộ dữ liệu từ các dịch vụ nguồn (FR-F06).
          Tuân thủ NFR-K04: Tiền tệ `NUMERIC(14,2)`, khối lượng `NUMERIC(10,3)`, thời gian `TIMESTAMPTZ`.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class DailySalesSummary(Base):
    """Bảng `daily_sales_summary`: Read-Model tổng hợp doanh thu và đơn hàng theo ngày."""

    __tablename__ = "daily_sales_summary"
    __table_args__ = (
        CheckConstraint("total_orders >= 0", name="chk_daily_sales_total_orders_nonneg"),
        CheckConstraint("pos_orders >= 0", name="chk_daily_sales_pos_orders_nonneg"),
        CheckConstraint("online_orders >= 0", name="chk_daily_sales_online_orders_nonneg"),
        CheckConstraint(
            "cancelled_orders >= 0", name="chk_daily_sales_cancelled_orders_nonneg"
        ),
        CheckConstraint("gross_revenue >= 0", name="chk_daily_sales_gross_revenue_nonneg"),
        CheckConstraint("discount_total >= 0", name="chk_daily_sales_discount_total_nonneg"),
    )

    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    total_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    pos_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    online_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    cancelled_orders: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    gross_revenue: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    discount_total: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    net_revenue: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class ProductSalesSummary(Base):
    """Bảng `product_sales_summary`: Thống kê sản phẩm bán chạy, doanh thu và giá vốn ước tính theo ngày."""

    __tablename__ = "product_sales_summary"
    __table_args__ = (
        CheckConstraint("quantity_sold >= 0", name="chk_product_sales_qty_nonneg"),
        CheckConstraint("revenue >= 0", name="chk_product_sales_revenue_nonneg"),
        CheckConstraint("estimated_cogs >= 0", name="chk_product_sales_cogs_nonneg"),
        Index("idx_product_sales_date_rev", "report_date", text("revenue DESC")),
    )

    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    product_sku: Mapped[str] = mapped_column(String(50), nullable=False)
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    unit: Mapped[str] = mapped_column(
        String(20), nullable=False, default="kg", server_default=text("'kg'")
    )
    quantity_sold: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    revenue: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    estimated_cogs: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class WastageSummary(Base):
    """Bảng `wastage_summary`: Tổng hợp sản lượng & chi phí thiệt hại do hết hạn (`WASTE_EXPIRED`) và hư hỏng (`WASTE_DAMAGED`)."""

    __tablename__ = "wastage_summary"
    __table_args__ = (
        CheckConstraint("expired_quantity >= 0", name="chk_wastage_expired_qty_nonneg"),
        CheckConstraint("damaged_quantity >= 0", name="chk_wastage_damaged_qty_nonneg"),
        CheckConstraint("total_loss_cost >= 0", name="chk_wastage_total_loss_nonneg"),
        Index("idx_wastage_summary_date", "report_date"),
    )

    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    unit: Mapped[str] = mapped_column(
        String(20), nullable=False, default="kg", server_default=text("'kg'")
    )
    expired_quantity: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    damaged_quantity: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    total_loss_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class InventorySnapshot(Base):
    """Bảng `inventory_snapshots`: Ảnh chụp nhanh số lượng tồn, giữ tạm, sắp hết hạn và giá trị tồn kho theo ngày."""

    __tablename__ = "inventory_snapshots"
    __table_args__ = (
        CheckConstraint(
            "total_remaining >= 0", name="chk_inv_snapshot_remaining_nonneg"
        ),
        CheckConstraint("total_reserved >= 0", name="chk_inv_snapshot_reserved_nonneg"),
        CheckConstraint(
            "expiring_soon_qty >= 0", name="chk_inv_snapshot_expiring_nonneg"
        ),
        CheckConstraint("inventory_value >= 0", name="chk_inv_snapshot_value_nonneg"),
        Index("idx_inventory_snapshots_date", "snapshot_date"),
    )

    snapshot_date: Mapped[date] = mapped_column(Date, primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    product_name: Mapped[str] = mapped_column(String(200), nullable=False)
    total_remaining: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    total_reserved: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    expiring_soon_qty: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    inventory_value: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )


class SyncCheckpoint(Base):
    """Bảng `sync_checkpoints`: Điểm mốc theo dõi trạng thái đồng bộ dữ liệu từ các microservice nguồn."""

    __tablename__ = "sync_checkpoints"
    __table_args__ = (
        CheckConstraint(
            "status IN ('IDLE', 'RUNNING', 'SUCCESS', 'FAILED')",
            name="chk_sync_checkpoints_status",
        ),
    )

    source_service: Mapped[str] = mapped_column(String(50), primary_key=True)
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="IDLE", server_default=text("'IDLE'")
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class ProductDim(Base):
    """Bảng `product_dim`: Dimension sản phẩm đồng bộ từ Catalog + lô nhập gần nhất của Inventory."""

    __tablename__ = "product_dim"

    product_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    category_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True, index=True
    )
    sku: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    unit: Mapped[str] = mapped_column(
        String(20), nullable=False, default="kg", server_default=text("'kg'")
    )
    status: Mapped[str] = mapped_column(
        String(25), nullable=False, default="ACTIVE", server_default=text("'ACTIVE'")
    )
    price: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    effective_price: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    is_on_sale: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("FALSE")
    )
    sale_type: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    shelf_life_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7, server_default=text("7")
    )
    last_supplier_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    last_unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(14, 2), nullable=False, default=Decimal("0.00"), server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class InboundSummary(Base):
    """Bảng `inbound_summary`: Tổng hợp lượng hàng nhập (movement IN) theo ngày và sản phẩm."""

    __tablename__ = "inbound_summary"
    __table_args__ = (
        CheckConstraint("received_quantity >= 0", name="chk_inbound_qty_nonneg"),
        Index("idx_inbound_summary_date", "report_date"),
    )

    report_date: Mapped[date] = mapped_column(Date, primary_key=True)
    product_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    supplier_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        PG_UUID(as_uuid=True), nullable=True
    )
    received_quantity: Mapped[Decimal] = mapped_column(
        Numeric(10, 3), nullable=False, default=Decimal("0.000"), server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
