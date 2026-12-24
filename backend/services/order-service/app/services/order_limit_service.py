"""
Module: app.services.order_limit_service (Order Service)
Nhiệm vụ: Quản lý và thực thi cấu hình giới hạn đơn hàng (bảng `order_limit_settings`):
          1. Trần số dòng sản phẩm / đơn (đếm SKU sau khi gộp `product_id`).
          2. Trần khối lượng đơn ONLINE (chỉ tính dòng có `unit` là `kg`, `g`, `gram`).
          3. Trần giá trị đơn ONLINE theo hạng thành viên (`GOLD`/`VIP` hưởng trần cao hơn).
          4. Trần giá trị đơn POS (STAFF vượt ngưỡng bị chặn `403`, MANAGER/ADMIN được phép).
          5. Chống spam giữ kho ONLINE: giới hạn số đơn `PENDING_PAYMENT` cùng lúc mỗi khách
             (khóa dòng `Customer` `FOR UPDATE` trước khi đếm trên PostgreSQL).
"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor
from app.core.exceptions import AppError
from app.models.order import Customer
from app.models.order_limit import DEFAULT_VIP_TIERS, OrderLimitSettings
from app.repositories.order_repository import OrderRepository
from app.schemas.order import (
    OrderCreateRequest,
    OrderLimitSettingsResponse,
    OrderLimitSettingsUpdate,
)

WEIGHT_KG_UNITS = {"kg", "kilogram", "kilograms"}
WEIGHT_GRAM_UNITS = {"g", "gr", "gram", "grams"}
THREE_PLACES = Decimal("0.001")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_response(cfg: OrderLimitSettings) -> OrderLimitSettingsResponse:
    return OrderLimitSettingsResponse(
        online_max_amount=cfg.online_max_amount,
        online_vip_max_amount=cfg.online_vip_max_amount,
        vip_tiers=list(cfg.vip_tiers or DEFAULT_VIP_TIERS),
        pos_max_amount=cfg.pos_max_amount,
        max_line_items=cfg.max_line_items,
        online_max_weight_kg=cfg.online_max_weight_kg,
        max_pending_orders_per_customer=cfg.max_pending_orders_per_customer,
        updated_by_user_id=cfg.updated_by_user_id,
        updated_at=cfg.updated_at,
    )


class OrderLimitService:
    """Dịch vụ đọc/cập nhật cấu hình giới hạn đơn và kiểm tra trước khi giữ kho."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_settings(self) -> OrderLimitSettings:
        """Lấy bản ghi singleton `id = 1`; tự khởi tạo mặc định nếu DB chưa seed."""
        cfg = (
            await self.session.execute(
                select(OrderLimitSettings).where(OrderLimitSettings.id == 1)
            )
        ).scalar_one_or_none()
        if cfg is not None:
            return cfg

        try:
            async with self.session.begin_nested():
                cfg = OrderLimitSettings(
                    id=1,
                    online_max_amount=Decimal("10000000.00"),
                    online_vip_max_amount=Decimal("30000000.00"),
                    vip_tiers=list(DEFAULT_VIP_TIERS),
                    pos_max_amount=Decimal("50000000.00"),
                    max_line_items=30,
                    online_max_weight_kg=Decimal("50.000"),
                    max_pending_orders_per_customer=2,
                )
                self.session.add(cfg)
                await self.session.flush()
            return cfg
        except IntegrityError:
            cfg = (
                await self.session.execute(
                    select(OrderLimitSettings).where(OrderLimitSettings.id == 1)
                )
            ).scalar_one()
            return cfg

    async def get_settings_response(self) -> OrderLimitSettingsResponse:
        cfg = await self.get_settings()
        return _to_response(cfg)

    async def update_settings(
        self, payload: OrderLimitSettingsUpdate, actor: Actor
    ) -> OrderLimitSettingsResponse:
        cfg = await self.get_settings()
        cfg.online_max_amount = payload.online_max_amount
        cfg.online_vip_max_amount = payload.online_vip_max_amount
        cfg.vip_tiers = list(payload.vip_tiers)
        cfg.pos_max_amount = payload.pos_max_amount
        cfg.max_line_items = payload.max_line_items
        cfg.online_max_weight_kg = payload.online_max_weight_kg
        cfg.max_pending_orders_per_customer = payload.max_pending_orders_per_customer
        cfg.updated_by_user_id = actor.id
        cfg.updated_at = _utc_now()
        self.session.add(cfg)
        await self.session.commit()
        await self.session.refresh(cfg)
        return _to_response(cfg)

    @staticmethod
    def calculate_weight_kg(
        merged_quantities: Dict[UUID, Decimal],
        catalog_map: Dict[UUID, Dict[str, Any]],
    ) -> Decimal:
        """Tính tổng khối lượng (kg) của các dòng có đơn vị thuộc `kg` / `g`."""
        total_kg = Decimal("0.000")
        for product_id, qty in merged_quantities.items():
            unit = str(catalog_map.get(product_id, {}).get("unit") or "").strip().lower()
            if unit in WEIGHT_KG_UNITS:
                total_kg += Decimal(qty)
            elif unit in WEIGHT_GRAM_UNITS:
                total_kg += Decimal(qty) / Decimal("1000")
        return total_kg.quantize(THREE_PLACES)

    async def enforce_pre_reservation(
        self,
        *,
        payload: OrderCreateRequest,
        actor: Actor,
        customer: Optional[Customer],
        merged_quantities: Dict[UUID, Decimal],
        catalog_map: Dict[UUID, Dict[str, Any]],
        total_amount: Decimal,
        order_repo: OrderRepository,
    ) -> None:
        """
        Kiểm tra toàn bộ quy tắc giới hạn đơn hàng TRƯỚC khi gọi Inventory giữ hàng.
        Ném `AppError` (422 / 403 / 409) ngay khi vi phạm để không khóa tồn kho oan.
        """
        cfg = await self.get_settings()

        # 1. Giới hạn số SKU / đơn hàng
        sku_count = len(merged_quantities)
        if sku_count > cfg.max_line_items:
            raise AppError(
                status_code=422,
                code="ORDER_TOO_MANY_ITEMS",
                message=(
                    f"Đơn hàng vượt quá số lượng mặt hàng tối đa "
                    f"({sku_count}/{cfg.max_line_items} SKU)."
                ),
                details={
                    "sku_count": sku_count,
                    "limit": cfg.max_line_items,
                },
            )

        # 2. Giới hạn khối lượng cho đơn ONLINE
        if payload.channel == "ONLINE":
            total_weight_kg = self.calculate_weight_kg(merged_quantities, catalog_map)
            max_weight = Decimal(cfg.online_max_weight_kg).quantize(THREE_PLACES)
            if total_weight_kg > max_weight:
                raise AppError(
                    status_code=422,
                    code="ORDER_WEIGHT_LIMIT_EXCEEDED",
                    message=(
                        f"Tổng khối lượng đơn hàng ({total_weight_kg} kg) vượt giới hạn "
                        f"giao hàng online ({max_weight} kg)."
                    ),
                    details={
                        "total_weight_kg": f"{total_weight_kg:.3f}",
                        "limit_kg": f"{max_weight:.3f}",
                    },
                )

        # 3. Giới hạn giá trị đơn ONLINE theo hạng thành viên (mặc định GOLD, VIP hưởng trần cao)
        if payload.channel == "ONLINE":
            tier = (customer.tier if customer is not None else "STANDARD").upper()
            vip_tiers = {str(t).upper() for t in (cfg.vip_tiers or DEFAULT_VIP_TIERS)}
            amount_limit = (
                Decimal(cfg.online_vip_max_amount)
                if tier in vip_tiers
                else Decimal(cfg.online_max_amount)
            )
            if total_amount > amount_limit:
                raise AppError(
                    status_code=422,
                    code="ORDER_AMOUNT_LIMIT_EXCEEDED",
                    message=(
                        "Giá trị đơn hàng vượt hạn mức đặt online. "
                        "Vui lòng giảm số lượng hoặc liên hệ cửa hàng để được báo giá đơn sỉ."
                    ),
                    details={
                        "limit": f"{amount_limit:.2f}",
                        "total_amount": f"{total_amount:.2f}",
                        "tier": tier,
                        "is_vip_limit": tier in vip_tiers,
                        "suggestion": "WHOLESALE_QUOTE",
                    },
                )

        # 4. Giới hạn giá trị đơn POS (STAFF cần MANAGER/ADMIN duyệt)
        if payload.channel == "POS":
            pos_limit = Decimal(cfg.pos_max_amount)
            if total_amount > pos_limit and actor.role == "STAFF":
                raise AppError(
                    status_code=403,
                    code="ORDER_REQUIRES_MANAGER_APPROVAL",
                    message=(
                        "Đơn hàng tại quầy vượt hạn mức cho phép của nhân viên. "
                        "Vui lòng nhờ Quản lý (MANAGER) tạo hoặc duyệt đơn."
                    ),
                    details={
                        "limit": f"{pos_limit:.2f}",
                        "total_amount": f"{total_amount:.2f}",
                    },
                )

        # 5. Chống spam giữ kho: CHỈ áp dụng cho kênh ONLINE
        if payload.channel == "ONLINE" and customer is not None:
            # Khóa dòng khách hàng trên PostgreSQL để 2 request song song không vượt trần
            await order_repo.get_customer_by_id(customer.id, for_update=True)
            pending_orders: List[Any] = (
                await order_repo.list_pending_online_orders_by_customer(customer.id)
            )
            if len(pending_orders) >= cfg.max_pending_orders_per_customer:
                raise AppError(
                    status_code=409,
                    code="TOO_MANY_PENDING_ORDERS",
                    message=(
                        f"Bạn đang có {len(pending_orders)} đơn hàng chờ thanh toán "
                        f"(tối đa {cfg.max_pending_orders_per_customer}). "
                        "Vui lòng thanh toán hoặc hủy đơn cũ trước khi đặt thêm."
                    ),
                    details={
                        "limit": cfg.max_pending_orders_per_customer,
                        "pending_count": len(pending_orders),
                        "pending_order_codes": [o.order_code for o in pending_orders],
                    },
                )
