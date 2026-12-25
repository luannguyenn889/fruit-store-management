"""
Module: app.repositories.report_repository (Reporting Service)
Nhiệm vụ: Tầng truy xuất Read-Model trong `fruitstore_reporting_db` cho 5 nhóm
          báo cáo và Dashboard của Thành viên 3 (FR-F01..FR-F05, NFR-P05):
          - Truy vấn `daily_sales_summary` theo khoảng ngày.
          - Truy vấn `product_sales_summary` theo khoảng ngày.
          - Truy vấn `inventory_snapshots` ở ngày ảnh chụp gần nhất.
          - Truy vấn `wastage_summary` theo khoảng ngày.
          - Truy vấn `sync_checkpoints` để hiển thị trạng thái đồng bộ trên Dashboard.
"""

from datetime import date
from typing import List, Optional

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.reporting import (
    DailySalesSummary,
    InboundSummary,
    InventorySnapshot,
    ProductDim,
    ProductSalesSummary,
    SyncCheckpoint,
    WastageSummary,
)


class ReportRepository:
    """Repository chỉ đọc từ các bảng Read-Model của Reporting Service."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_daily_sales(
        self, from_date: date, to_date: date
    ) -> List[DailySalesSummary]:
        """Lấy danh sách doanh thu theo ngày trong khoảng `[from_date, to_date]`."""
        stmt = (
            select(DailySalesSummary)
            .where(
                and_(
                    DailySalesSummary.report_date >= from_date,
                    DailySalesSummary.report_date <= to_date,
                )
            )
            .order_by(DailySalesSummary.report_date.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_product_sales(
        self, from_date: date, to_date: date
    ) -> List[ProductSalesSummary]:
        """Lấy các dòng thống kê sản phẩm bán ra trong khoảng `[from_date, to_date]`."""
        stmt = (
            select(ProductSalesSummary)
            .where(
                and_(
                    ProductSalesSummary.report_date >= from_date,
                    ProductSalesSummary.report_date <= to_date,
                )
            )
            .order_by(ProductSalesSummary.report_date.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def get_latest_snapshot_date(self) -> Optional[date]:
        """Tìm ngày chụp tồn kho mới nhất hiện có trong `inventory_snapshots`."""
        stmt = select(func.max(InventorySnapshot.snapshot_date))
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def list_inventory_snapshots_by_date(
        self, snapshot_date: date
    ) -> List[InventorySnapshot]:
        """Lấy danh sách ảnh chụp tồn kho theo ngày chỉ định."""
        stmt = (
            select(InventorySnapshot)
            .where(InventorySnapshot.snapshot_date == snapshot_date)
            .order_by(InventorySnapshot.product_name.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_wastage(
        self, from_date: date, to_date: date
    ) -> List[WastageSummary]:
        """Lấy các dòng thống kê hao hụt trong khoảng `[from_date, to_date]`."""
        stmt = (
            select(WastageSummary)
            .where(
                and_(
                    WastageSummary.report_date >= from_date,
                    WastageSummary.report_date <= to_date,
                )
            )
            .order_by(WastageSummary.report_date.asc(), WastageSummary.product_name.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_sync_checkpoints(self) -> List[SyncCheckpoint]:
        """Lấy danh sách trạng thái đồng bộ của các dịch vụ nguồn."""
        stmt = select(SyncCheckpoint).order_by(SyncCheckpoint.source_service.asc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_product_dims(self) -> List[ProductDim]:
        stmt = select(ProductDim).order_by(ProductDim.name.asc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def list_inbound(
        self, from_date: date, to_date: date
    ) -> List[InboundSummary]:
        stmt = (
            select(InboundSummary)
            .where(
                and_(
                    InboundSummary.report_date >= from_date,
                    InboundSummary.report_date <= to_date,
                )
            )
            .order_by(InboundSummary.report_date.asc())
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
