"""
Module: app.repositories.sync_repository (Reporting Service)
Nhiệm vụ: Thực hiện lưu trữ và upsert idempotent (`ON CONFLICT DO UPDATE`) vào
          5 bảng Read-Model trong `fruitstore_reporting_db`:
          `daily_sales_summary`, `product_sales_summary`, `wastage_summary`,
          `inventory_snapshots` và `sync_checkpoints` (FR-F06).
"""

from datetime import datetime, timezone
from typing import Any, Dict, List, Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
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


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class SyncRepository:
    """Lớp truy cập dữ liệu phục vụ đồng bộ Read-Model idempotent."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    def _insert_for_dialect(self, model: Any):
        bind = self.session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "postgresql"
        if dialect_name == "sqlite":
            return sqlite_insert(model)
        return pg_insert(model)

    async def _upsert_rows(
        self,
        model: Any,
        rows: List[Dict[str, Any]],
        conflict_cols: Sequence[str],
        update_cols: Sequence[str],
    ) -> None:
        if not rows:
            return
        stmt = self._insert_for_dialect(model).values(rows)
        update_map = {col: getattr(stmt.excluded, col) for col in update_cols}
        stmt = stmt.on_conflict_do_update(
            index_elements=list(conflict_cols),
            set_=update_map,
        )
        await self.session.execute(stmt)

    async def upsert_daily_sales(self, rows: List[Dict[str, Any]]) -> None:
        await self._upsert_rows(
            DailySalesSummary,
            rows,
            conflict_cols=["report_date"],
            update_cols=[
                "total_orders",
                "pos_orders",
                "online_orders",
                "cancelled_orders",
                "gross_revenue",
                "discount_total",
                "net_revenue",
                "updated_at",
            ],
        )

    async def upsert_product_sales(self, rows: List[Dict[str, Any]]) -> None:
        await self._upsert_rows(
            ProductSalesSummary,
            rows,
            conflict_cols=["report_date", "product_id"],
            update_cols=[
                "product_sku",
                "product_name",
                "unit",
                "quantity_sold",
                "revenue",
                "estimated_cogs",
                "updated_at",
            ],
        )

    async def upsert_wastage_summary(self, rows: List[Dict[str, Any]]) -> None:
        await self._upsert_rows(
            WastageSummary,
            rows,
            conflict_cols=["report_date", "product_id"],
            update_cols=[
                "product_name",
                "unit",
                "expired_quantity",
                "damaged_quantity",
                "total_loss_cost",
                "updated_at",
            ],
        )

    async def upsert_inventory_snapshots(self, rows: List[Dict[str, Any]]) -> None:
        await self._upsert_rows(
            InventorySnapshot,
            rows,
            conflict_cols=["snapshot_date", "product_id"],
            update_cols=[
                "product_name",
                "total_remaining",
                "total_reserved",
                "expiring_soon_qty",
                "inventory_value",
            ],
        )

    async def upsert_checkpoint(
        self,
        *,
        source_service: str,
        status: str,
        last_error: str | None = None,
        synced_at: datetime | None = None,
    ) -> None:
        row = {
            "source_service": source_service,
            "last_synced_at": synced_at or _utc_now(),
            "status": status,
            "last_error": last_error,
        }
        await self._upsert_rows(
            SyncCheckpoint,
            [row],
            conflict_cols=["source_service"],
            update_cols=["last_synced_at", "status", "last_error"],
        )

    async def list_checkpoints(self) -> List[SyncCheckpoint]:
        stmt = select(SyncCheckpoint).order_by(SyncCheckpoint.source_service.asc())
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def upsert_product_dims(self, rows: List[Dict[str, Any]]) -> None:
        await self._upsert_rows(
            ProductDim,
            rows,
            conflict_cols=["product_id"],
            update_cols=[
                "category_id",
                "sku",
                "name",
                "unit",
                "status",
                "price",
                "effective_price",
                "is_on_sale",
                "sale_type",
                "shelf_life_days",
                "last_supplier_id",
                "last_unit_cost",
                "updated_at",
            ],
        )

    async def upsert_inbound_summary(self, rows: List[Dict[str, Any]]) -> None:
        await self._upsert_rows(
            InboundSummary,
            rows,
            conflict_cols=["report_date", "product_id"],
            update_cols=[
                "supplier_id",
                "received_quantity",
                "updated_at",
            ],
        )
