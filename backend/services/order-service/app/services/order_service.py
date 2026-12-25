"""
Module: app.services.order_service (Order Service)
Nhiệm vụ: Xử lý toàn bộ nghiệp vụ cho phân hệ Khách hàng & Đơn hàng (Thành viên 2):
          - CRUD khách hàng (`customers`) & sổ địa chỉ (`customer_addresses`),
            chặn trùng số điện thoại (`409 PHONE_ALREADY_EXISTS`), hỗ trợ khách lẻ POS (`FR-D04`).
          - Tạo đơn POS/ONLINE (`POST /orders`) có `Idempotency-Key` (`AC-05`),
            lấy snapshot tên/SKU/đơn vị/đơn giá từ Catalog Service (:8002, `AC-12`),
            khóa giữ hàng FEFO qua Inventory Service (:8003, `FR-D03`, `AC-03`).
          - Lọc/phân trang danh sách đơn, xem chi tiết & lịch sử, cô lập dữ liệu
            giữa các khách hàng (`AC-17`).
          - Chuyển trạng thái theo đồ thị hợp lệ (`FR-D07`), ghi `order_status_history` (`FR-D11`).
          - Hủy đơn (`POST /orders/{id}/cancel`, `AC-04`) và dọn đơn quá hạn TTL 15 phút
            (`POST /orders/expire-overdue`, `AC-16`) kèm giải phóng giữ hàng bên Inventory.
          - Đồng bộ nội bộ với Payment Service (`mark-paid`, `mark-failed`, `mark-refunded`).
"""

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import logging
from math import ceil
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from uuid import UUID, uuid4

import httpx
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import Actor
from app.core.exceptions import AppError
from app.models.order import (
    Customer,
    CustomerAddress,
    Order,
    OrderItem,
    OrderStatusHistory,
)
from app.models.reconciliation import PaymentReconciliationCase
from app.repositories.order_repository import OrderRepository
from app.repositories.reconciliation_repository import ReconciliationRepository
from app.schemas.coupon import CouponValidateRequest, CouponValidateResponse
from app.schemas.order import (
    CustomerAddressCreate,
    CustomerAddressResponse,
    CustomerCreate,
    CustomerListResponse,
    CustomerResponse,
    CustomerUpdate,
    ExpireOverdueOrdersResponse,
    InternalMarkFailedRequest,
    InternalMarkPaidRequest,
    InternalMarkRefundedRequest,
    LatePaymentInfo,
    OrderCancelRequest,
    OrderCreateRequest,
    OrderDetailResponse,
    OrderItemResponse,
    OrderListResponse,
    OrderStatusHistoryResponse,
    OrderStatusUpdateRequest,
    OrderSummaryResponse,
    ReconciliationCaseListResponse,
    ReconciliationCaseResponse,
    ReconciliationResolveRequest,
    ReorderPreviewItemResponse,
    ReorderPreviewResponse,
)
from app.services.coupon_service import CouponService, EvaluatedCoupon
from app.services.loyalty_service import LoyaltyService
from app.services.notification_service import NotificationService
from app.services.order_event_bus import order_event_bus
from app.services.order_limit_service import OrderLimitService

logger = logging.getLogger("order-service")

TWO_PLACES = Decimal("0.01")
ZERO_MONEY = Decimal("0.00")
SYSTEM_ACTOR_ID = UUID("00000000-0000-0000-0000-000000000000")
ORDER_CODE_SEQ_RE = re.compile(r"^ORD-\d{8}-(\d+)$")

ALLOWED_STATUS_TRANSITIONS: Dict[str, set[str]] = {
    "PENDING_PAYMENT": {"PAID", "CANCELLED", "EXPIRED"},
    "PAID": {"PROCESSING", "COMPLETED", "CANCELLED"},
    "PROCESSING": {"SHIPPING", "COMPLETED", "CANCELLED"},
    "SHIPPING": {"COMPLETED", "CANCELLED"},
    "COMPLETED": set(),
    "CANCELLED": set(),
    "EXPIRED": set(),
}


def _utc_now() -> datetime:
    """Trả về thời điểm hiện tại theo múi giờ UTC."""
    return datetime.now(timezone.utc)


class OrderService:
    """Dịch vụ nghiệp vụ quản lý khách hàng, đơn hàng POS/ONLINE và đồng bộ Saga."""

    def __init__(
        self,
        session: AsyncSession,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.session = session
        self.repo = OrderRepository(session)
        self.recon_repo = ReconciliationRepository(session)
        self.loyalty_service = LoyaltyService(session)
        self.coupon_service = CouponService(session)
        self.notification_service = NotificationService(session)
        self.limit_service = OrderLimitService(session)
        self._http_client = http_client

    # =========================================================================
    # HÀM HỖ TRỢ NỘI BỘ (DECIMAL, MAPPING DTO & GIAO TIẾP HTTP SOA)
    # =========================================================================
    @staticmethod
    def _quantize_money(amount: Decimal) -> Decimal:
        """Làm tròn tiền tệ VNĐ chính xác 2 chữ số thập phân (NUMERIC(14,2))."""
        return Decimal(amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    @staticmethod
    def _build_inventory_idempotency_key(order_idempotency_key: str) -> str:
        """Tạo khóa idempotency cho Inventory Service đảm bảo độ dài <= 100 ký tự."""
        candidate = f"order-{order_idempotency_key}"
        if len(candidate) <= 100:
            return candidate
        digest = hashlib.sha256(order_idempotency_key.encode("utf-8")).hexdigest()[:40]
        return f"order-{digest}"

    @staticmethod
    def _to_customer_response(customer: Customer) -> CustomerResponse:
        """Chuyển ORM `Customer` sang DTO kèm danh sách địa chỉ đã sắp xếp."""
        addresses = sorted(
            customer.addresses or [],
            key=lambda a: (not a.is_default, a.created_at),
        )
        return CustomerResponse(
            id=customer.id,
            user_id=customer.user_id,
            full_name=customer.full_name,
            phone=customer.phone,
            email=customer.email,
            is_loyalty_member=customer.is_loyalty_member,
            loyalty_enrolled_at=customer.loyalty_enrolled_at,
            tier=customer.tier,
            total_spent_12m=customer.total_spent_12m,
            date_of_birth=customer.date_of_birth,
            tier_updated_at=customer.tier_updated_at,
            tier_expires_at=customer.tier_expires_at,
            loyalty_points=customer.loyalty_points,
            addresses=[CustomerAddressResponse.model_validate(a) for a in addresses],
            created_at=customer.created_at,
            updated_at=customer.updated_at,
        )

    @staticmethod
    def _to_order_summary(
        order: Order,
        late_case: Optional[PaymentReconciliationCase] = None,
    ) -> OrderSummaryResponse:
        """Chuyển ORM `Order` sang `OrderSummaryResponse` (gồm `customer_user_id` cho Payment)."""
        customer = order.customer
        late_payment_info = (
            LatePaymentInfo(
                case_id=late_case.id,
                resolution=late_case.resolution,
                status=late_case.status,
                details=late_case.details,
            )
            if late_case is not None
            else None
        )
        return OrderSummaryResponse(
            id=order.id,
            order_code=order.order_code,
            customer_id=order.customer_id,
            customer_user_id=customer.user_id if customer else None,
            customer_name=customer.full_name if customer else None,
            customer_phone=customer.phone if customer else None,
            channel=order.channel,
            status=order.status,
            payment_status=order.payment_status,
            subtotal=order.subtotal,
            discount_amount=order.discount_amount,
            coupon_id=order.coupon_id,
            coupon_code_snapshot=order.coupon_code_snapshot,
            coupon_discount_amount=order.coupon_discount_amount,
            tier_discount_amount=order.tier_discount_amount,
            points_redeemed=order.points_redeemed,
            points_discount_amount=order.points_discount_amount,
            points_earned=order.points_earned,
            shipping_fee=order.shipping_fee,
            total_amount=order.total_amount,
            shipping_address_snapshot=order.shipping_address_snapshot,
            note=order.note,
            idempotency_key=order.idempotency_key,
            reservation_id=order.reservation_id,
            created_by_staff_id=order.created_by_staff_id,
            created_at=order.created_at,
            updated_at=order.updated_at,
            late_payment=late_payment_info,
        )

    @classmethod
    def _to_order_detail(
        cls,
        order: Order,
        late_case: Optional[PaymentReconciliationCase] = None,
    ) -> OrderDetailResponse:
        """Chuyển ORM `Order` sang `OrderDetailResponse` đầy đủ dòng hàng và lịch sử."""
        summary = cls._to_order_summary(order, late_case=late_case)
        history = sorted(
            order.status_history or [],
            key=lambda h: h.changed_at,
        )
        payment_deadline = None
        payment_grace_until = None
        if order.status == "PENDING_PAYMENT":
            created_at = order.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            payment_deadline = created_at + timedelta(
                minutes=settings.ORDER_PAYMENT_TTL_MINUTES
            )
            payment_grace_until = payment_deadline + timedelta(
                minutes=settings.ORDER_PAYMENT_GRACE_MINUTES
            )
        return OrderDetailResponse(
            **summary.model_dump(),
            payment_deadline_at=payment_deadline,
            payment_grace_until=payment_grace_until,
            items=[OrderItemResponse.model_validate(i) for i in (order.items or [])],
            status_history=[
                OrderStatusHistoryResponse.model_validate(h) for h in history
            ],
        )

    @staticmethod
    def _parse_upstream_error(resp: httpx.Response, default_code: str, default_msg: str) -> Tuple[str, str, Dict[str, Any]]:
        """Trích xuất `{code, message, details}` từ phản hồi lỗi của service khác."""
        try:
            body = resp.json()
        except ValueError:
            return default_code, default_msg, {"raw": resp.text}

        if isinstance(body, dict):
            if "code" in body:
                return (
                    str(body.get("code") or default_code),
                    str(body.get("message") or default_msg),
                    body.get("details") if isinstance(body.get("details"), dict) else {},
                )
            detail = body.get("detail")
            if isinstance(detail, dict) and "code" in detail:
                return (
                    str(detail.get("code") or default_code),
                    str(detail.get("message") or default_msg),
                    detail.get("details") if isinstance(detail.get("details"), dict) else {},
                )
        return default_code, default_msg, {}

    def _service_headers(
        self,
        *,
        actor_id: Optional[UUID] = None,
        actor_role: Optional[str] = None,
        request_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, str]:
        """Xây dựng headers chuẩn cho giao tiếp REST nội bộ giữa các microservice."""
        headers: Dict[str, str] = {"X-Internal-Key": settings.INTERNAL_API_KEY}
        if actor_id is not None:
            headers["X-User-Id"] = str(actor_id)
        if actor_role:
            headers["X-User-Role"] = actor_role
        if request_id:
            headers["X-Request-ID"] = request_id
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    async def _fetch_single_catalog_product(
        self,
        client: httpx.AsyncClient,
        product_id: UUID,
        headers: Dict[str, str],
    ) -> Tuple[UUID, httpx.Response]:
        """Gọi `GET /api/v1/catalog/products/{product_id}` để lấy thông tin snapshot."""
        url = (
            f"{settings.CATALOG_SERVICE_URL.rstrip('/')}"
            f"{settings.API_V1_STR}/catalog/products/{product_id}"
        )
        try:
            resp = await client.get(url, headers=headers)
        except httpx.RequestError as exc:
            raise AppError(
                status_code=503,
                code="CATALOG_SERVICE_UNAVAILABLE",
                message="Không thể kết nối tới Catalog Service để lấy thông tin sản phẩm.",
                details={"product_id": str(product_id), "reason": str(exc)},
            ) from exc
        return product_id, resp

    async def fetch_catalog_products(
        self,
        product_ids: Iterable[UUID],
        request_id: Optional[str] = None,
    ) -> Dict[UUID, Dict[str, Any]]:
        """
        Gọi Catalog Service qua HTTP REST (SOA) để kiểm tra sản phẩm đang hoạt động
        và lấy thông tin snapshot (`sku`, `name`, `unit`, `price`).
        """
        unique_ids = list(dict.fromkeys(product_ids))
        if not unique_ids:
            return {}

        headers = self._service_headers(request_id=request_id)
        if self._http_client is not None:
            responses = await asyncio.gather(
                *(
                    self._fetch_single_catalog_product(self._http_client, pid, headers)
                    for pid in unique_ids
                )
            )
        else:
            async with httpx.AsyncClient(timeout=8.0) as client:
                responses = await asyncio.gather(
                    *(
                        self._fetch_single_catalog_product(client, pid, headers)
                        for pid in unique_ids
                    )
                )

        products: Dict[UUID, Dict[str, Any]] = {}
        for pid, resp in responses:
            if resp.status_code == 404:
                raise AppError(
                    status_code=404,
                    code="PRODUCT_NOT_FOUND",
                    message=f"Sản phẩm {pid} không tồn tại trong Catalog Service.",
                    details={"product_id": str(pid)},
                )
            if resp.status_code == 422:
                raise AppError(
                    status_code=422,
                    code="INVALID_PRODUCT_ID",
                    message=f"Mã sản phẩm {pid} không hợp lệ.",
                    details={"product_id": str(pid)},
                )
            if resp.status_code >= 500:
                raise AppError(
                    status_code=503,
                    code="CATALOG_SERVICE_UNAVAILABLE",
                    message="Catalog Service gặp sự cố khi tra cứu sản phẩm.",
                    details={"product_id": str(pid), "upstream_status": resp.status_code},
                )
            if resp.status_code >= 400:
                code, msg, details = self._parse_upstream_error(
                    resp,
                    "CATALOG_SERVICE_ERROR",
                    "Không thể lấy thông tin sản phẩm từ Catalog Service.",
                )
                raise AppError(status_code=resp.status_code, code=code, message=msg, details=details)

            data = resp.json()
            product_status = str(data.get("status") or "ACTIVE").upper()
            if product_status != "ACTIVE":
                raise AppError(
                    status_code=400,
                    code="PRODUCT_NOT_AVAILABLE",
                    message=f"Sản phẩm '{data.get('name', pid)}' hiện không ở trạng thái đang kinh doanh ({product_status}).",
                    details={"product_id": str(pid), "status": product_status},
                )
            products[pid] = data

        return products

    async def _post_inventory(
        self,
        path: str,
        *,
        payload: Optional[Dict[str, Any]] = None,
        actor_id: Optional[UUID] = None,
        request_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> httpx.Response:
        """Thực thi HTTP POST tới Inventory Service (:8003) kèm quyền dịch vụ nội bộ."""
        url = f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}{settings.API_V1_STR}/inventory{path}"
        headers = self._service_headers(
            actor_id=actor_id or SYSTEM_ACTOR_ID,
            actor_role="MANAGER",
            request_id=request_id,
            idempotency_key=idempotency_key,
        )
        try:
            if self._http_client is not None:
                return await self._http_client.post(url, json=payload or {}, headers=headers)
            async with httpx.AsyncClient(timeout=10.0) as client:
                return await client.post(url, json=payload or {}, headers=headers)
        except httpx.RequestError as exc:
            logger.error("Không thể kết nối Inventory Service tại %s: %s", url, exc)
            raise AppError(
                status_code=503,
                code="INVENTORY_SERVICE_UNAVAILABLE",
                message="Không thể kết nối tới Inventory Service. Vui lòng thử lại sau.",
                details={"reason": str(exc)},
            ) from exc

    async def reserve_inventory(
        self,
        *,
        order_id: UUID,
        order_idempotency_key: str,
        merged_items: List[Tuple[UUID, Decimal]],
        actor_id: UUID,
        request_id: Optional[str] = None,
    ) -> UUID:
        """Gọi Inventory Service giữ hàng theo nguyên tắc FEFO với TTL = payment TTL + grace + safety buffer."""
        inv_idem_key = self._build_inventory_idempotency_key(order_idempotency_key)
        reservation_ttl = (
            settings.ORDER_PAYMENT_TTL_MINUTES
            + settings.ORDER_PAYMENT_GRACE_MINUTES
            + settings.RESERVATION_SAFETY_BUFFER_MINUTES
        )
        payload = {
            "order_id": str(order_id),
            "idempotency_key": inv_idem_key,
            "ttl_minutes": reservation_ttl,
            "items": [
                {"product_id": str(pid), "quantity": f"{qty:.3f}"}
                for pid, qty in merged_items
            ],
        }
        resp = await self._post_inventory(
            "/reservations",
            payload=payload,
            actor_id=actor_id,
            request_id=request_id,
            idempotency_key=inv_idem_key,
        )

        if resp.status_code in (400, 409):
            code, msg, details = self._parse_upstream_error(
                resp,
                "INSUFFICIENT_STOCK",
                "Số lượng tồn kho khả dụng không đủ.",
            )
            raise AppError(status_code=400, code=code, message=msg, details=details)

        if resp.status_code >= 500:
            raise AppError(
                status_code=503,
                code="INVENTORY_SERVICE_UNAVAILABLE",
                message="Inventory Service gặp sự cố khi giữ hàng FEFO.",
                details={"upstream_status": resp.status_code},
            )

        if resp.status_code >= 400:
            code, msg, details = self._parse_upstream_error(
                resp,
                "INVENTORY_RESERVATION_ERROR",
                "Không thể giữ hàng tại Inventory Service.",
            )
            raise AppError(status_code=resp.status_code, code=code, message=msg, details=details)

        data = resp.json()
        return UUID(str(data["id"]))

    async def commit_inventory_reservation(
        self,
        reservation_id: UUID,
        *,
        actor_id: Optional[UUID] = None,
        request_id: Optional[str] = None,
    ) -> None:
        """Gọi Inventory Service chốt xuất kho FEFO (chuyển COMMITTED và ghi `SALE_OUT`)."""
        resp = await self._post_inventory(
            f"/reservations/{reservation_id}/commit",
            actor_id=actor_id or SYSTEM_ACTOR_ID,
            request_id=request_id,
        )
        if resp.status_code >= 500:
            raise AppError(
                status_code=503,
                code="INVENTORY_SERVICE_UNAVAILABLE",
                message="Inventory Service gặp sự cố khi chốt xuất kho.",
                details={"reservation_id": str(reservation_id)},
            )
        if resp.status_code >= 400:
            code, msg, details = self._parse_upstream_error(
                resp,
                "INVENTORY_COMMIT_FAILED",
                "Không thể xác nhận xuất kho cho phiếu giữ hàng của đơn.",
            )
            raise AppError(status_code=resp.status_code, code=code, message=msg, details=details)

    async def release_inventory_reservation(
        self,
        reservation_id: UUID,
        *,
        actor_id: Optional[UUID] = None,
        request_id: Optional[str] = None,
    ) -> None:
        """
        Gọi Inventory Service giải phóng tồn kho đang giữ (`RELEASED`).
        Nếu phiếu giữ hàng bên kho đã tự hết hạn hoặc đã release trước đó, ghi log và bỏ qua êm.
        """
        resp = await self._post_inventory(
            f"/reservations/{reservation_id}/release",
            actor_id=actor_id or SYSTEM_ACTOR_ID,
            request_id=request_id,
        )
        if resp.status_code == 200:
            return
        if resp.status_code == 404:
            logger.warning("Không tìm thấy reservation %s khi giải phóng kho", reservation_id)
            return
        if resp.status_code in (400, 409):
            code, msg, _ = self._parse_upstream_error(
                resp,
                "INVALID_RESERVATION_STATUS",
                "Không thể giải phóng phiếu giữ hàng.",
            )
            if code == "INVALID_RESERVATION_STATUS":
                logger.info(
                    "Bỏ qua giải phóng reservation %s vì trạng thái kho đã thay đổi: %s",
                    reservation_id,
                    msg,
                )
                return
            raise AppError(status_code=resp.status_code, code=code, message=msg)
        if resp.status_code >= 500:
            raise AppError(
                status_code=503,
                code="INVENTORY_SERVICE_UNAVAILABLE",
                message="Inventory Service gặp sự cố khi giải phóng giữ hàng.",
                details={"reservation_id": str(reservation_id)},
            )

    async def _generate_next_order_code(self, now: datetime, offset: int = 0) -> str:
        """Sinh mã đơn hàng tuần tự theo ngày dạng `ORD-YYYYMMDD-NNNN`."""
        prefix = f"ORD-{now.strftime('%Y%m%d')}-"
        existing = await self.repo.list_order_codes_by_prefix(prefix)
        max_seq = 0
        for code in existing:
            match = ORDER_CODE_SEQ_RE.match(code.upper())
            if match:
                max_seq = max(max_seq, int(match.group(1)))
        return f"{prefix}{max_seq + 1 + offset:04d}"

    # =========================================================================
    # 1. NGHIỆP VỤ KHÁCH HÀNG & ĐỊA CHỈ (CUSTOMERS - FR-D04)
    # =========================================================================
    async def list_customers(
        self,
        *,
        actor: Actor,
        search: Optional[str] = None,
        tier: Optional[str] = None,
        is_loyalty_member: Optional[bool] = None,
        page: int = 1,
        limit: int = 20,
    ) -> CustomerListResponse:
        """Tra cứu danh sách khách hàng; CUSTOMER chỉ thấy hồ sơ gắn `user_id` của mình."""
        filter_user_id = actor.id if actor.role == "CUSTOMER" else None
        customers, total = await self.repo.list_customers(
            search=search,
            user_id=filter_user_id,
            tier=tier,
            is_loyalty_member=is_loyalty_member,
            page=page,
            limit=limit,
        )
        pages = ceil(total / limit) if total > 0 and limit > 0 else 0
        return CustomerListResponse(
            items=[self._to_customer_response(c) for c in customers],
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )

    async def get_customer(self, customer_id: UUID, actor: Actor) -> CustomerResponse:
        """Xem chi tiết hồ sơ khách hàng kèm sổ địa chỉ."""
        customer = await self.repo.get_customer_by_id(customer_id)
        if not customer:
            raise AppError(
                status_code=404,
                code="CUSTOMER_NOT_FOUND",
                message=f"Không tìm thấy khách hàng {customer_id}.",
                details={"customer_id": str(customer_id)},
            )
        if actor.role == "CUSTOMER" and customer.user_id != actor.id:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn chỉ được phép xem hồ sơ khách hàng của chính mình.",
            )
        return self._to_customer_response(customer)

    async def create_customer(
        self, payload: CustomerCreate, actor: Actor
    ) -> CustomerResponse:
        """
        Tạo hồ sơ khách hàng mới (FR-D04).
        Kiểm tra trùng số điện thoại trả `409 PHONE_ALREADY_EXISTS`.
        """
        if payload.phone:
            existing_phone = await self.repo.get_customer_by_phone(payload.phone)
            if existing_phone:
                raise AppError(
                    status_code=409,
                    code="PHONE_ALREADY_EXISTS",
                    message=f"Số điện thoại '{payload.phone}' đã được đăng ký cho khách hàng khác.",
                    details={"phone": payload.phone},
                )

        linked_user_id = actor.id if actor.role == "CUSTOMER" else payload.user_id
        if linked_user_id is not None:
            existing_user = await self.repo.get_customer_by_user_id(linked_user_id)
            if existing_user:
                raise AppError(
                    status_code=409,
                    code="CUSTOMER_USER_EXISTS",
                    message="Tài khoản người dùng này đã có hồ sơ khách hàng.",
                    details={"user_id": str(linked_user_id)},
                )

        now = _utc_now()
        customer = Customer(
            user_id=linked_user_id,
            full_name=payload.full_name,
            phone=payload.phone,
            email=payload.email,
            date_of_birth=payload.date_of_birth,
            is_loyalty_member=payload.is_loyalty_member,
            loyalty_enrolled_at=now if payload.is_loyalty_member else None,
        )
        self.repo.add_customer(customer)

        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise AppError(
                status_code=409,
                code="PHONE_ALREADY_EXISTS",
                message="Số điện thoại hoặc user_id khách hàng đã tồn tại.",
                details={"phone": payload.phone},
            ) from exc

        created = await self.repo.get_customer_by_id(customer.id)
        return self._to_customer_response(created or customer)

    async def update_customer(
        self, customer_id: UUID, payload: CustomerUpdate, actor: Actor
    ) -> CustomerResponse:
        """Cập nhật thông tin khách hàng; kiểm tra trùng số điện thoại trả 409."""
        customer = await self.repo.get_customer_by_id(customer_id)
        if not customer:
            raise AppError(
                status_code=404,
                code="CUSTOMER_NOT_FOUND",
                message=f"Không tìm thấy khách hàng {customer_id}.",
            )
        if actor.role == "CUSTOMER" and customer.user_id != actor.id:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn không có quyền chỉnh sửa hồ sơ của khách hàng khác.",
            )

        updates = payload.model_dump(exclude_unset=True)
        new_phone = updates.get("phone")
        if new_phone and new_phone != customer.phone:
            collision = await self.repo.get_customer_by_phone(new_phone)
            if collision and collision.id != customer.id:
                raise AppError(
                    status_code=409,
                    code="PHONE_ALREADY_EXISTS",
                    message=f"Số điện thoại '{new_phone}' đã thuộc về khách hàng khác.",
                    details={"phone": new_phone},
                )

        now = _utc_now()
        was_member = customer.is_loyalty_member
        for field_name, field_value in updates.items():
            setattr(customer, field_name, field_value)
        if not was_member and customer.is_loyalty_member and customer.loyalty_enrolled_at is None:
            customer.loyalty_enrolled_at = now
        customer.updated_at = now

        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise AppError(
                status_code=409,
                code="PHONE_ALREADY_EXISTS",
                message="Số điện thoại bị trùng lặp.",
                details={"phone": new_phone},
            ) from exc

        updated = await self.repo.get_customer_by_id(customer.id)
        return self._to_customer_response(updated or customer)

    async def list_customer_addresses(
        self, customer_id: UUID, actor: Actor
    ) -> List[CustomerAddressResponse]:
        """Lấy danh sách sổ địa chỉ của một khách hàng."""
        customer = await self.repo.get_customer_by_id(customer_id)
        if not customer:
            raise AppError(
                status_code=404,
                code="CUSTOMER_NOT_FOUND",
                message=f"Không tìm thấy khách hàng {customer_id}.",
            )
        if actor.role == "CUSTOMER" and customer.user_id != actor.id:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn chỉ được phép xem địa chỉ của chính mình.",
            )
        addresses = await self.repo.list_customer_addresses(customer_id)
        return [CustomerAddressResponse.model_validate(a) for a in addresses]

    async def add_customer_address(
        self,
        customer_id: UUID,
        payload: CustomerAddressCreate,
        actor: Actor,
    ) -> CustomerAddressResponse:
        """Thêm mới địa chỉ giao hàng cho khách hàng; hỗ trợ tự động chuyển cờ `is_default`."""
        customer = await self.repo.get_customer_by_id(customer_id)
        if not customer:
            raise AppError(
                status_code=404,
                code="CUSTOMER_NOT_FOUND",
                message=f"Không tìm thấy khách hàng {customer_id}.",
            )
        if actor.role == "CUSTOMER" and customer.user_id != actor.id:
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn chỉ được phép thêm địa chỉ cho tài khoản của chính mình.",
            )

        if payload.is_default:
            await self.repo.clear_default_addresses(customer_id)

        address = CustomerAddress(
            customer_id=customer_id,
            recipient_name=payload.recipient_name,
            recipient_phone=payload.recipient_phone,
            address_line=payload.address_line,
            ward=payload.ward,
            district=payload.district,
            city=payload.city,
            is_default=payload.is_default,
        )
        self.repo.add_customer_address(address)
        await self.session.commit()
        await self.session.refresh(address)
        return CustomerAddressResponse.model_validate(address)

    # =========================================================================
    # 2. NGHIỆP VỤ TẠO ĐƠN POS / ONLINE, SNAPSHOT CATALOG & GIỮ KHO FEFO
    # =========================================================================
    async def _resolve_customer_for_order(
        self, payload: OrderCreateRequest, actor: Actor
    ) -> Optional[UUID]:
        """Xác định `customer_id` hợp lệ khi tạo đơn (hỗ trợ khách lẻ POS và auto-link ONLINE)."""
        if actor.role == "CUSTOMER":
            if payload.customer_id is not None:
                customer = await self.repo.get_customer_by_id(payload.customer_id)
                if not customer:
                    raise AppError(
                        status_code=404,
                        code="CUSTOMER_NOT_FOUND",
                        message=f"Không tìm thấy khách hàng {payload.customer_id}.",
                    )
                if customer.user_id != actor.id:
                    raise AppError(
                        status_code=403,
                        code="FORBIDDEN",
                        message="Bạn không thể tạo đơn hàng thay cho khách hàng khác.",
                    )
                return customer.id

            customer = await self.repo.get_customer_by_user_id(actor.id)
            if customer:
                return customer.id

            new_customer = Customer(
                user_id=actor.id,
                full_name="Khách hàng trực tuyến",
            )
            self.repo.add_customer(new_customer)
            await self.session.flush()
            return new_customer.id

        if payload.customer_id is None:
            return None

        customer = await self.repo.get_customer_by_id(payload.customer_id)
        if not customer:
            raise AppError(
                status_code=404,
                code="CUSTOMER_NOT_FOUND",
                message=f"Không tìm thấy khách hàng {payload.customer_id}.",
                details={"customer_id": str(payload.customer_id)},
            )
        return customer.id

    async def preview_coupon_and_pricing(
        self,
        payload: CouponValidateRequest,
        *,
        actor: Actor,
        request_id: Optional[str] = None,
    ) -> CouponValidateResponse:
        """
        Xem trước mức giảm giá (mã khuyến mãi + ưu đãi hạng thành viên + đổi điểm)
        cho giỏ hàng hiện tại mà KHÔNG giữ lượt mã hay giữ tồn kho.
        """
        customer: Optional[Customer] = None
        if actor.role == "CUSTOMER":
            customer = await self.repo.get_customer_by_user_id(actor.id)
        elif payload.customer_id is not None:
            customer = await self.repo.get_customer_by_id(payload.customer_id)
            if not customer:
                raise AppError(
                    status_code=404,
                    code="CUSTOMER_NOT_FOUND",
                    message=f"Không tìm thấy khách hàng {payload.customer_id}.",
                )

        catalog_map = await self.fetch_catalog_products(
            (item.product_id for item in payload.items),
            request_id=request_id,
        )
        subtotal = ZERO_MONEY
        item_lines: List[Tuple[UUID, Decimal, Decimal]] = []
        for req_item in payload.items:
            product_data = catalog_map[req_item.product_id]
            unit_price = self._quantize_money(
                Decimal(str(product_data.get("effective_price") or product_data["price"]))
            )
            line_total = self._quantize_money(req_item.quantity * unit_price)
            subtotal += line_total
            item_lines.append((req_item.product_id, req_item.quantity, line_total))
        subtotal = self._quantize_money(subtotal)

        original_shipping = self._quantize_money(payload.shipping_fee)
        (
            tier_discount,
            effective_shipping,
            tier_freeship,
        ) = self.loyalty_service.calculate_tier_perks(customer, subtotal, original_shipping)

        evaluated: Optional[EvaluatedCoupon] = None
        coupon_discount = ZERO_MONEY
        message = "Tính toán tạm tính thành công."
        if payload.code:
            evaluated = await self.coupon_service.validate_and_calculate_discount(
                code=payload.code,
                channel=payload.channel,
                customer=customer,
                item_lines=item_lines,
                subtotal=subtotal,
                effective_shipping_fee=effective_shipping,
            )
            coupon_discount = evaluated.discount_amount
            message = evaluated.message

        points_discount = self.loyalty_service.validate_points_redemption(
            customer, payload.points_to_redeem, subtotal
        )

        # Cộng dồn ưu đãi hạng + mã khuyến mãi + điểm đổi (chặn trần tổng đơn)
        max_cap = self._quantize_money(subtotal + effective_shipping)
        total_discount = min(
            max_cap,
            self._quantize_money(tier_discount + coupon_discount + points_discount),
        )
        estimated_total = self._quantize_money(subtotal - total_discount + effective_shipping)
        eligible_merch = max(ZERO_MONEY, self._quantize_money(subtotal - total_discount))
        estimated_points = self.loyalty_service.calculate_points_to_earn(
            customer, eligible_merch
        )

        return CouponValidateResponse(
            valid=True,
            coupon_id=evaluated.coupon.id if evaluated else None,
            coupon_code=evaluated.coupon.code if evaluated else None,
            discount_type=evaluated.coupon.discount_type if evaluated else None,  # type: ignore[arg-type]
            subtotal=subtotal,
            coupon_discount_amount=coupon_discount,
            tier_discount_amount=tier_discount,
            points_redeemed=payload.points_to_redeem,
            points_discount_amount=points_discount,
            original_shipping_fee=original_shipping,
            effective_shipping_fee=effective_shipping,
            tier_freeship_applied=tier_freeship,
            total_discount_amount=total_discount,
            estimated_total=estimated_total,
            estimated_points_earned=estimated_points,
            message=message,
        )

    async def create_order(
        self,
        payload: OrderCreateRequest,
        *,
        actor: Actor,
        header_idempotency_key: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> OrderDetailResponse:
        """
        Tạo đơn hàng POS hoặc ONLINE (FR-D01..D03, BR-06..08, AC-02, AC-03, AC-05, AC-12):
        1. Kiểm tra kênh hợp lệ theo vai trò (`CUSTOMER` chỉ được tạo `ONLINE`).
        2. Chặn `discount_amount > 0` từ client trên kênh `ONLINE` (chỉ chấp nhận `coupon_code`).
        3. Kiểm tra `Idempotency-Key` (trùng trả lại đơn cũ, không giữ kho/mã 2 lần).
        4. Gọi Catalog Service lấy snapshot (`sku`, `name`, `unit`, `price`).
        5. Tính ưu đãi hạng thành viên (nếu đã đăng ký thành viên), xác thực `coupon_code`
           và `points_to_redeem` (cộng dồn giảm giá).
        6. Gọi Inventory Service giữ hàng FEFO (thiếu hàng trả `400 INSUFFICIENT_STOCK`).
        7. Trong 1 transaction: lưu `orders`/`order_items`/`order_status_history`, giữ lượt mã
           nguyên tử (`RESERVED`), trừ điểm quy đổi (`REDEEM`). Nếu lỗi -> rollback & nhả kho.
        """
        if actor.role == "CUSTOMER" and payload.channel != "ONLINE":
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Khách hàng chỉ được phép tạo đơn đặt hàng trực tuyến (ONLINE).",
            )

        if payload.channel == "ONLINE" and self._quantize_money(payload.discount_amount) > ZERO_MONEY:
            raise AppError(
                status_code=400,
                code="MANUAL_DISCOUNT_NOT_ALLOWED_ONLINE",
                message="Kênh ONLINE không cho phép tự truyền discount_amount; vui lòng sử dụng mã khuyến mãi (coupon_code).",
                details={"discount_amount": f"{self._quantize_money(payload.discount_amount):.2f}"},
            )

        idem_key = (header_idempotency_key or payload.idempotency_key or "").strip()
        if not idem_key:
            raise AppError(
                status_code=400,
                code="MISSING_IDEMPOTENCY_KEY",
                message="Yêu cầu header Idempotency-Key hoặc trường idempotency_key để chống tạo đơn trùng.",
            )
        if len(idem_key) > 100:
            raise AppError(
                status_code=422,
                code="INVALID_IDEMPOTENCY_KEY",
                message="Idempotency-Key không được vượt quá 100 ký tự.",
            )

        existing = await self.repo.get_order_by_idempotency_key(idem_key)
        if existing:
            if actor.role == "CUSTOMER" and (
                existing.customer is None or existing.customer.user_id != actor.id
            ):
                raise AppError(
                    status_code=403,
                    code="FORBIDDEN",
                    message="Idempotency-Key đã được sử dụng cho đơn hàng khác.",
                )
            return self._to_order_detail(existing)

        resolved_customer_id = await self._resolve_customer_for_order(payload, actor)
        customer_obj: Optional[Customer] = None
        if resolved_customer_id is not None:
            customer_obj = await self.repo.get_customer_by_id(resolved_customer_id)
            if (
                customer_obj is not None
                and payload.enroll_loyalty
                and not customer_obj.is_loyalty_member
            ):
                now_enroll = _utc_now()
                customer_obj.is_loyalty_member = True
                customer_obj.loyalty_enrolled_at = now_enroll
                customer_obj.updated_at = now_enroll

        catalog_map = await self.fetch_catalog_products(
            (item.product_id for item in payload.items),
            request_id=request_id,
        )

        # Tính snapshot từng dòng bằng Decimal & gom tổng số lượng theo product_id để giữ kho
        merged_quantities: Dict[UUID, Decimal] = {}
        order_items_models: List[OrderItem] = []
        item_lines: List[Tuple[UUID, Decimal, Decimal]] = []
        subtotal = ZERO_MONEY

        for req_item in payload.items:
            product_data = catalog_map[req_item.product_id]
            unit_price = self._quantize_money(
                Decimal(str(product_data.get("effective_price") or product_data["price"]))
            )
            line_total = self._quantize_money(req_item.quantity * unit_price)
            subtotal += line_total
            item_lines.append((req_item.product_id, req_item.quantity, line_total))

            merged_quantities[req_item.product_id] = (
                merged_quantities.get(req_item.product_id, Decimal("0.000"))
                + req_item.quantity
            )

            order_items_models.append(
                OrderItem(
                    product_id=req_item.product_id,
                    product_sku_snapshot=str(product_data["sku"]),
                    product_name_snapshot=str(product_data["name"]),
                    unit_snapshot=str(product_data.get("unit") or "kg"),
                    quantity=req_item.quantity,
                    unit_price_snapshot=unit_price,
                    line_total=line_total,
                )
            )

        subtotal = self._quantize_money(subtotal)
        requested_shipping_fee = self._quantize_money(payload.shipping_fee)
        manual_pos_discount = (
            self._quantize_money(payload.discount_amount)
            if payload.channel == "POS"
            else ZERO_MONEY
        )

        # Tính ưu đãi tự động theo hạng (chỉ khi khách đã đăng ký thành viên)
        (
            tier_discount_amount,
            effective_shipping_fee,
            _tier_freeship,
        ) = self.loyalty_service.calculate_tier_perks(
            customer_obj, subtotal, requested_shipping_fee
        )

        # Kiểm tra trước giảm giá thủ công POS
        if manual_pos_discount > subtotal + effective_shipping_fee:
            raise AppError(
                status_code=400,
                code="INVALID_DISCOUNT_AMOUNT",
                message="Số tiền giảm giá không được vượt quá tổng tiền hàng và phí giao hàng.",
                details={
                    "subtotal": f"{subtotal:.2f}",
                    "discount_amount": f"{manual_pos_discount:.2f}",
                },
            )

        # Xác thực mã khuyến mãi phía server (trước khi giữ kho FEFO)
        evaluated_coupon: Optional[EvaluatedCoupon] = None
        coupon_discount_amount = ZERO_MONEY
        if payload.coupon_code:
            evaluated_coupon = await self.coupon_service.validate_and_calculate_discount(
                code=payload.coupon_code,
                channel=payload.channel,
                customer=customer_obj,
                item_lines=item_lines,
                subtotal=subtotal,
                effective_shipping_fee=effective_shipping_fee,
            )
            coupon_discount_amount = evaluated_coupon.discount_amount

        # Xác thực đổi điểm tích lũy (nếu có)
        points_to_redeem = payload.points_to_redeem
        points_discount_amount = self.loyalty_service.validate_points_redemption(
            customer_obj, points_to_redeem, subtotal
        )

        # Cộng dồn ưu đãi hạng + mã khuyến mãi + điểm đổi (+ giảm giá POS nếu có), chặn trần tổng đơn
        max_order_cap = self._quantize_money(subtotal + effective_shipping_fee)
        discount_amount = min(
            max_order_cap,
            self._quantize_money(
                manual_pos_discount
                + tier_discount_amount
                + coupon_discount_amount
                + points_discount_amount
            ),
        )
        total_amount = self._quantize_money(
            subtotal - discount_amount + effective_shipping_fee
        )

        # Kiểm tra giới hạn đơn hàng TRƯỚC khi giữ kho FEFO (không khóa tồn kho oan)
        await self.limit_service.enforce_pre_reservation(
            payload=payload,
            actor=actor,
            customer=customer_obj,
            merged_quantities=merged_quantities,
            catalog_map=catalog_map,
            total_amount=total_amount,
            order_repo=self.repo,
        )

        order_id = uuid4()

        # Gọi Inventory Service giữ hàng FEFO trước khi lưu đơn hàng
        reservation_id = await self.reserve_inventory(
            order_id=order_id,
            order_idempotency_key=idem_key,
            merged_items=list(merged_quantities.items()),
            actor_id=actor.id,
            request_id=request_id,
        )

        now = _utc_now()
        created_by_staff_id = (
            actor.id if actor.role in ("STAFF", "MANAGER", "ADMIN") else None
        )

        saved_order: Optional[Order] = None
        for attempt in range(5):
            order_code = await self._generate_next_order_code(now, offset=attempt)
            if attempt >= 4:
                order_code = f"ORD-{now.strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"

            order = Order(
                id=order_id,
                order_code=order_code,
                customer_id=resolved_customer_id,
                channel=payload.channel,
                status="PENDING_PAYMENT",
                payment_status="UNPAID",
                subtotal=subtotal,
                discount_amount=discount_amount,
                coupon_id=evaluated_coupon.coupon.id if evaluated_coupon else None,
                coupon_code_snapshot=(
                    evaluated_coupon.coupon.code if evaluated_coupon else None
                ),
                coupon_discount_amount=coupon_discount_amount,
                tier_discount_amount=tier_discount_amount,
                points_redeemed=points_to_redeem,
                points_discount_amount=points_discount_amount,
                points_earned=0,
                shipping_fee=effective_shipping_fee,
                total_amount=total_amount,
                shipping_address_snapshot=payload.shipping_address_snapshot,
                note=payload.note,
                idempotency_key=idem_key,
                reservation_id=reservation_id,
                created_by_staff_id=created_by_staff_id,
            )
            order.items = [
                OrderItem(
                    product_id=m.product_id,
                    product_sku_snapshot=m.product_sku_snapshot,
                    product_name_snapshot=m.product_name_snapshot,
                    unit_snapshot=m.unit_snapshot,
                    quantity=m.quantity,
                    unit_price_snapshot=m.unit_price_snapshot,
                    line_total=m.line_total,
                )
                for m in order_items_models
            ]
            order.status_history = [
                OrderStatusHistory(
                    old_status=None,
                    new_status="PENDING_PAYMENT",
                    note=payload.note or f"Khởi tạo đơn hàng kênh {payload.channel}",
                    changed_by_user_id=actor.id,
                )
            ]

            try:
                async with self.session.begin_nested():
                    self.repo.add_order(order)
                    await self.session.flush()
                saved_order = order
                break
            except IntegrityError:
                # Phân biệt trùng idempotency_key đồng thời với va chạm mã đơn order_code
                concurrent = await self.repo.get_order_by_idempotency_key(idem_key)
                if concurrent is not None:
                    await self.session.rollback()
                    return self._to_order_detail(concurrent)
                continue

        if saved_order is None:
            await self.session.rollback()
            await self.release_inventory_reservation(
                reservation_id, actor_id=actor.id, request_id=request_id
            )
            raise AppError(
                status_code=500,
                code="ORDER_CREATE_FAILED",
                message="Không thể sinh mã đơn hàng duy nhất. Vui lòng thử lại.",
            )

        try:
            if evaluated_coupon is not None:
                await self.coupon_service.reserve_coupon_in_tx(
                    coupon=evaluated_coupon.coupon,
                    order_id=saved_order.id,
                    customer_id=resolved_customer_id,
                    discount_amount=coupon_discount_amount,
                    now=now,
                )

            if points_to_redeem > 0 and resolved_customer_id is not None:
                await self.loyalty_service.redeem_points_in_tx(
                    customer_id=resolved_customer_id,
                    order_id=saved_order.id,
                    points_to_redeem=points_to_redeem,
                    subtotal=subtotal,
                    actor_id=actor.id,
                    now=now,
                )

            await self.session.commit()
        except IntegrityError:
            await self.session.rollback()
            concurrent = await self.repo.get_order_by_idempotency_key(idem_key)
            if concurrent is not None:
                return self._to_order_detail(concurrent)
            await self.release_inventory_reservation(
                reservation_id, actor_id=actor.id, request_id=request_id
            )
            raise
        except Exception:
            await self.session.rollback()
            await self.release_inventory_reservation(
                reservation_id, actor_id=actor.id, request_id=request_id
            )
            raise

        created = await self.repo.get_order_by_id(saved_order.id)
        return self._to_order_detail(created or saved_order)

    # =========================================================================
    # 3. TRA CỨU DANH SÁCH, CHI TIẾT & LỊCH SỬ ĐƠN HÀNG (FR-D05, D06, D11, AC-17)
    # =========================================================================
    async def list_orders(
        self,
        *,
        actor: Actor,
        channel: Optional[str] = None,
        status: Optional[str] = None,
        payment_status: Optional[str] = None,
        customer_id: Optional[UUID] = None,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
        search: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> OrderListResponse:
        """Lấy danh sách đơn hàng; CUSTOMER chỉ xem được các đơn thuộc về mình."""
        if from_date and to_date and from_date > to_date:
            raise AppError(
                status_code=422,
                code="INVALID_DATE_RANGE",
                message="Ngày bắt đầu (from_date) không được lớn hơn ngày kết thúc (to_date).",
            )

        customer_user_id = actor.id if actor.role == "CUSTOMER" else None
        orders, total = await self.repo.list_orders(
            channel=channel,
            status=status,
            payment_status=payment_status,
            customer_id=customer_id,
            customer_user_id=customer_user_id,
            from_date=from_date,
            to_date=to_date,
            search=search,
            page=page,
            limit=limit,
        )
        pages = ceil(total / limit) if total > 0 and limit > 0 else 0
        cases_by_order = await self.recon_repo.get_latest_by_order_ids(
            [o.id for o in orders]
        )
        return OrderListResponse(
            items=[
                self._to_order_summary(o, late_case=cases_by_order.get(o.id))
                for o in orders
            ],
            total=total,
            page=page,
            limit=limit,
            pages=pages,
        )

    async def get_order(self, order_id: UUID, actor: Actor) -> OrderDetailResponse:
        """Xem chi tiết đơn hàng; chặn CUSTOMER xem đơn của người khác (`403`, AC-17)."""
        order = await self.repo.get_order_by_id(order_id)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
                details={"order_id": str(order_id)},
            )
        if actor.role == "CUSTOMER" and (
            order.customer is None or order.customer.user_id != actor.id
        ):
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn không có quyền xem đơn hàng của khách hàng khác.",
            )
        late_case = await self.recon_repo.get_latest_by_order_id(order.id)
        return self._to_order_detail(order, late_case=late_case)

    async def get_order_history(
        self, order_id: UUID, actor: Actor
    ) -> List[OrderStatusHistoryResponse]:
        """Lấy lịch sử chuyển trạng thái của đơn hàng (kiểm tra quyền sở hữu với CUSTOMER)."""
        order = await self.repo.get_order_by_id(order_id)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )
        if actor.role == "CUSTOMER" and (
            order.customer is None or order.customer.user_id != actor.id
        ):
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn không có quyền xem lịch sử đơn hàng của khách hàng khác.",
            )
        history = await self.repo.list_order_history(order_id)
        return [OrderStatusHistoryResponse.model_validate(h) for h in history]

    # =========================================================================
    # 4. CHUYỂN TRẠNG THÁI, HỦY ĐƠN & DỌN ĐƠN QUÁ HẠN TTL (FR-D07..D09, D11)
    # =========================================================================
    async def update_order_status(
        self,
        order_id: UUID,
        payload: OrderStatusUpdateRequest,
        *,
        actor: Actor,
        request_id: Optional[str] = None,
    ) -> OrderDetailResponse:
        """
        Chuyển trạng thái đơn hàng theo đồ thị hợp lệ (FR-D07) và ghi `order_status_history`.
        Sai luồng chuyển trạng thái trả về `400 INVALID_STATUS_TRANSITION`.
        """
        order = await self.repo.get_order_by_id(order_id, for_update=True)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )

        current_status = order.status
        target_status = payload.status
        allowed_targets = ALLOWED_STATUS_TRANSITIONS.get(current_status, set())

        if target_status not in allowed_targets:
            raise AppError(
                status_code=400,
                code="INVALID_STATUS_TRANSITION",
                message=f"Không thể chuyển trạng thái đơn {order.order_code} từ {current_status} sang {target_status}.",
                details={
                    "current_status": current_status,
                    "target_status": target_status,
                    "allowed_targets": sorted(allowed_targets),
                },
            )

        now = _utc_now()
        became_paid = False
        released_unpaid = False
        if target_status == "PAID" and order.payment_status != "PAID":
            if order.reservation_id is not None:
                await self.commit_inventory_reservation(
                    order.reservation_id, actor_id=actor.id, request_id=request_id
                )
            order.payment_status = "PAID"
            became_paid = True
        elif target_status in ("CANCELLED", "EXPIRED") and order.payment_status != "PAID":
            if order.reservation_id is not None:
                await self.release_inventory_reservation(
                    order.reservation_id, actor_id=actor.id, request_id=request_id
                )
            released_unpaid = True

        order.status = target_status
        order.updated_at = now
        self.repo.add_status_history(
            OrderStatusHistory(
                order_id=order.id,
                old_status=current_status,
                new_status=target_status,
                note=payload.note or f"Chuyển trạng thái sang {target_status}",
                changed_by_user_id=actor.id,
            )
        )

        if became_paid:
            await self.coupon_service.mark_coupon_redeemed_in_tx(order.id, now)
            await self.loyalty_service.earn_points_and_update_tier_in_tx(
                order=order, actor_id=actor.id, now=now
            )
        elif released_unpaid:
            release_reason = payload.note or f"Đơn chuyển trạng thái {target_status}"
            await self.coupon_service.release_coupon_in_tx(order.id, release_reason, now)
            await self.loyalty_service.restore_redeemed_points_in_tx(
                order=order,
                reason=release_reason,
                actor_id=actor.id,
                key_prefix="redeem_release",
                now=now,
            )

        await self.session.commit()

        updated = await self.repo.get_order_by_id(order.id)
        return self._to_order_detail(updated or order)

    async def cancel_order(
        self,
        order_id: UUID,
        payload: OrderCancelRequest,
        *,
        actor: Actor,
        request_id: Optional[str] = None,
    ) -> OrderDetailResponse:
        """
        Hủy đơn hàng (FR-D08, AC-04):
        - CUSTOMER chỉ hủy được đơn của chính mình khi đang `PENDING_PAYMENT`.
        - Giải phóng reservation bên Inventory (nếu chưa thanh toán/commit) và ghi lý do vào lịch sử.
        """
        order = await self.repo.get_order_by_id(order_id, for_update=True)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )

        if actor.role == "CUSTOMER":
            if order.customer is None or order.customer.user_id != actor.id:
                raise AppError(
                    status_code=403,
                    code="FORBIDDEN",
                    message="Bạn không có quyền hủy đơn hàng của khách hàng khác.",
                )
            if order.status != "PENDING_PAYMENT" or order.payment_status == "PAID":
                raise AppError(
                    status_code=400,
                    code="INVALID_STATUS_TRANSITION",
                    message="Khách hàng chỉ có thể hủy đơn khi đơn đang ở trạng thái chờ thanh toán.",
                    details={"status": order.status, "payment_status": order.payment_status},
                )
        else:
            if order.status in ("COMPLETED", "CANCELLED", "EXPIRED"):
                raise AppError(
                    status_code=400,
                    code="INVALID_STATUS_TRANSITION",
                    message=f"Đơn hàng {order.order_code} đang ở trạng thái {order.status}, không thể hủy.",
                    details={"status": order.status},
                )

        now = _utc_now()
        was_unpaid = order.payment_status != "PAID"
        if order.reservation_id is not None and was_unpaid:
            await self.release_inventory_reservation(
                order.reservation_id, actor_id=actor.id, request_id=request_id
            )

        previous_status = order.status
        order.status = "CANCELLED"
        order.updated_at = now
        self.repo.add_status_history(
            OrderStatusHistory(
                order_id=order.id,
                old_status=previous_status,
                new_status="CANCELLED",
                note=payload.reason,
                changed_by_user_id=actor.id,
            )
        )
        if was_unpaid:
            await self.coupon_service.release_coupon_in_tx(order.id, payload.reason, now)
            await self.loyalty_service.restore_redeemed_points_in_tx(
                order=order,
                reason=payload.reason,
                actor_id=actor.id,
                key_prefix="redeem_release",
                now=now,
            )
        await self.session.commit()
        order_event_bus.publish(
            order.id,
            {
                "type": "order_closed",
                "order_id": str(order.id),
                "order_code": order.order_code,
                "status": order.status,
                "payment_status": order.payment_status,
            },
        )

        updated = await self.repo.get_order_by_id(order.id)
        return self._to_order_detail(updated or order)

    async def expire_overdue_orders(
        self,
        *,
        actor_id: Optional[UUID] = None,
        request_id: Optional[str] = None,
    ) -> ExpireOverdueOrdersResponse:
        """
        Quét các đơn `PENDING_PAYMENT` quá hạn TTL + grace period (mặc định 15 + 3 = 18 phút),
        giải phóng giữ hàng bên Inventory Service và chuyển sang trạng thái `EXPIRED` (FR-D09, AC-16).
        """
        now = _utc_now()
        cutoff = now - timedelta(
            minutes=settings.ORDER_PAYMENT_TTL_MINUTES + settings.ORDER_PAYMENT_GRACE_MINUTES
        )
        overdue_orders = await self.repo.get_overdue_pending_orders(
            cutoff, limit=settings.ORDER_EXPIRE_BATCH
        )

        expired_ids: List[UUID] = []
        for order in overdue_orders:
            if order.reservation_id is not None and order.payment_status != "PAID":
                try:
                    await self.release_inventory_reservation(
                        order.reservation_id,
                        actor_id=actor_id or SYSTEM_ACTOR_ID,
                        request_id=request_id,
                    )
                except AppError as exc:
                    logger.warning(
                        "Không thể giải phóng kho cho đơn quá hạn %s: %s",
                        order.order_code,
                        exc.message,
                    )
                    continue

            previous_status = order.status
            order.status = "EXPIRED"
            order.updated_at = now
            expire_note = (
                f"Tự động hủy do quá hạn thanh toán "
                f"({settings.ORDER_PAYMENT_TTL_MINUTES} phút + {settings.ORDER_PAYMENT_GRACE_MINUTES} phút ân hạn)"
            )
            self.repo.add_status_history(
                OrderStatusHistory(
                    order_id=order.id,
                    old_status=previous_status,
                    new_status="EXPIRED",
                    note=expire_note,
                    changed_by_user_id=actor_id,
                )
            )
            await self.coupon_service.release_coupon_in_tx(order.id, expire_note, now)
            await self.loyalty_service.restore_redeemed_points_in_tx(
                order=order,
                reason=expire_note,
                actor_id=actor_id,
                key_prefix="redeem_release",
                now=now,
            )
            expired_ids.append(order.id)

        if expired_ids:
            await self.session.commit()
            for exp_order in overdue_orders:
                if exp_order.id in expired_ids:
                    order_event_bus.publish(
                        exp_order.id,
                        {
                            "type": "order_closed",
                            "order_id": str(exp_order.id),
                            "order_code": exp_order.order_code,
                            "status": exp_order.status,
                            "payment_status": exp_order.payment_status,
                        },
                    )

        return ExpireOverdueOrdersResponse(
            expired_count=len(expired_ids),
            expired_order_ids=expired_ids,
        )

    # =========================================================================
    # 5. ĐỒNG BỘ NỘI BỘ ORDER <-> PAYMENT (MỤC 2.8)
    # =========================================================================
    async def get_order_internal(self, order_id: UUID) -> OrderDetailResponse:
        """Tra cứu chi tiết đơn hàng phục vụ Payment Service kiểm tra số tiền và chủ sở hữu."""
        order = await self.repo.get_order_by_id(order_id)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )
        late_case = await self.recon_repo.get_latest_by_order_id(order.id)
        return self._to_order_detail(order, late_case=late_case)

    async def mark_order_paid(
        self,
        order_id: UUID,
        payload: InternalMarkPaidRequest,
        *,
        request_id: Optional[str] = None,
    ) -> OrderDetailResponse:
        """
        Payment Service gọi khi thanh toán `SUCCEEDED`:
        - Idempotent nếu đơn đã `PAID`.
        - Nếu đơn đang `EXPIRED`/`CANCELLED` hoặc reservation đã bị thu hồi -> đi vào
          luồng đối soát thanh toán đến muộn (`_handle_late_payment`), KHÔNG trả 409 làm mất dấu tiền.
        - Ngược lại gọi Inventory `/reservations/{id}/commit`, đặt `PAID` và gửi thông báo.
        """
        order = await self.repo.get_order_by_id(order_id, for_update=True)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )

        if order.payment_status == "PAID":
            late_case = await self.recon_repo.get_latest_by_order_id(order.id)
            return self._to_order_detail(order, late_case=late_case)

        if order.status in ("CANCELLED", "EXPIRED"):
            return await self._handle_late_payment(
                order, payload, request_id=request_id
            )

        if order.reservation_id is not None:
            try:
                await self.commit_inventory_reservation(
                    order.reservation_id,
                    actor_id=payload.performed_by_user_id or SYSTEM_ACTOR_ID,
                    request_id=request_id,
                )
            except AppError as exc:
                if exc.code in ("INVALID_RESERVATION_STATUS", "RESERVATION_NOT_FOUND"):
                    logger.warning(
                        "Reservation %s của đơn %s không thể commit (%s), chuyển sang luồng đối soát thanh toán đến muộn.",
                        order.reservation_id,
                        order.order_code,
                        exc.code,
                    )
                    return await self._handle_late_payment(
                        order,
                        payload,
                        request_id=request_id,
                        trigger_note=f"Reservation status error: {exc.code}",
                    )
                raise

        now = _utc_now()
        previous_status = order.status
        order.payment_status = "PAID"
        if order.status == "PENDING_PAYMENT":
            order.status = "PAID"
        order.updated_at = now

        note_parts = [
            f"Thanh toán thành công ({payload.method})",
            f"payment_id={payload.payment_id}",
            f"số tiền={self._quantize_money(payload.amount):.2f}",
        ]
        if payload.provider_transaction_id:
            note_parts.append(f"mã GD={payload.provider_transaction_id}")

        self.repo.add_status_history(
            OrderStatusHistory(
                order_id=order.id,
                old_status=previous_status,
                new_status=order.status,
                note="; ".join(note_parts),
                changed_by_user_id=payload.performed_by_user_id,
            )
        )
        await self.coupon_service.mark_coupon_redeemed_in_tx(order.id, now)
        await self.loyalty_service.earn_points_and_update_tier_in_tx(
            order=order,
            actor_id=payload.performed_by_user_id,
            now=now,
        )
        await self.notification_service.enqueue_payment_succeeded_in_tx(
            order=order,
            payment_id=payload.payment_id,
            amount=payload.amount,
            method=payload.method,
            provider_transaction_id=payload.provider_transaction_id,
            paid_at=payload.paid_at or now,
        )
        await self.session.commit()
        order_event_bus.publish(
            order.id,
            {
                "type": "order_paid",
                "order_id": str(order.id),
                "order_code": order.order_code,
                "status": order.status,
                "payment_status": order.payment_status,
                "total_amount": f"{order.total_amount:.2f}",
                "points_earned": int(order.points_earned or 0),
                "payment_id": str(payload.payment_id),
                "method": payload.method,
            },
        )

        updated = await self.repo.get_order_by_id(order.id)
        return self._to_order_detail(updated or order)

    async def mark_order_failed(
        self,
        order_id: UUID,
        payload: InternalMarkFailedRequest,
        *,
        request_id: Optional[str] = None,
    ) -> OrderDetailResponse:
        """
        Payment Service gọi khi thanh toán `FAILED`:
        - Chặn nếu đơn đã `PAID` (`409 ORDER_ALREADY_PAID`).
        - Idempotent nếu đơn đã `FAILED`.
        - Giải phóng reservation bên Inventory và chuyển đơn sang `CANCELLED`.
        """
        order = await self.repo.get_order_by_id(order_id, for_update=True)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )

        if order.payment_status == "PAID":
            raise AppError(
                status_code=409,
                code="ORDER_ALREADY_PAID",
                message=f"Đơn hàng {order.order_code} đã thanh toán thành công, không thể đánh dấu thất bại.",
            )

        if order.payment_status == "FAILED" and order.status == "CANCELLED":
            return self._to_order_detail(order)

        if order.reservation_id is not None:
            await self.release_inventory_reservation(
                order.reservation_id,
                actor_id=payload.performed_by_user_id or SYSTEM_ACTOR_ID,
                request_id=request_id,
            )

        now = _utc_now()
        previous_status = order.status
        order.payment_status = "FAILED"
        if order.status == "PENDING_PAYMENT":
            order.status = "CANCELLED"
        order.updated_at = now

        fail_note = f"Thanh toán thất bại (payment_id={payload.payment_id}): {payload.reason}"
        self.repo.add_status_history(
            OrderStatusHistory(
                order_id=order.id,
                old_status=previous_status,
                new_status=order.status,
                note=fail_note,
                changed_by_user_id=payload.performed_by_user_id,
            )
        )
        await self.coupon_service.release_coupon_in_tx(order.id, fail_note, now)
        await self.loyalty_service.restore_redeemed_points_in_tx(
            order=order,
            reason=fail_note,
            actor_id=payload.performed_by_user_id,
            key_prefix="redeem_release",
            now=now,
        )
        await self.session.commit()
        order_event_bus.publish(
            order.id,
            {
                "type": "order_failed",
                "order_id": str(order.id),
                "order_code": order.order_code,
                "status": order.status,
                "payment_status": order.payment_status,
            },
        )

        updated = await self.repo.get_order_by_id(order.id)
        return self._to_order_detail(updated or order)

    async def mark_order_refunded(
        self,
        order_id: UUID,
        payload: InternalMarkRefundedRequest,
    ) -> OrderDetailResponse:
        """Payment Service gọi khi đơn được hoàn tiền toàn phần."""
        order = await self.repo.get_order_by_id(order_id, for_update=True)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )

        if order.payment_status == "REFUNDED":
            return self._to_order_detail(order)

        now = _utc_now()
        previous_status = order.status
        order.payment_status = "REFUNDED"
        order.updated_at = now

        self.repo.add_status_history(
            OrderStatusHistory(
                order_id=order.id,
                old_status=previous_status,
                new_status=order.status,
                note=(
                    f"Hoàn tiền đơn hàng (payment_id={payload.payment_id}, "
                    f"refund_id={payload.refund_id}, số tiền={self._quantize_money(payload.amount):.2f}): "
                    f"{payload.reason}"
                ),
                changed_by_user_id=payload.performed_by_user_id,
            )
        )
        await self.loyalty_service.clawback_points_on_refund_in_tx(
            order=order,
            refund_id=payload.refund_id,
            actor_id=payload.performed_by_user_id,
            now=now,
        )
        open_case = await self.recon_repo.get_open_by_order_id(
            order.id, payment_id=payload.payment_id
        )
        if open_case is None:
            open_case = await self.recon_repo.get_open_by_order_id(order.id)
        if open_case is not None and open_case.resolution == "REFUND_REQUIRED":
            open_case.resolution = "REFUNDED"
            open_case.status = "RESOLVED"
            open_case.resolved_at = now
            open_case.resolved_by_user_id = payload.performed_by_user_id
            open_case.resolution_note = payload.reason
        await self.session.commit()

        updated = await self.repo.get_order_by_id(order.id)
        late_case = await self.recon_repo.get_latest_by_order_id(order.id)
        return self._to_order_detail(updated or order, late_case=late_case)

    async def _handle_late_payment(
        self,
        order: Order,
        payload: InternalMarkPaidRequest,
        *,
        request_id: Optional[str] = None,
        trigger_note: Optional[str] = None,
    ) -> OrderDetailResponse:
        """
        Xử lý thanh toán đến muộn (idempotent theo `payment_id`):
        - `CANCELLED` (khách tự hủy) -> luôn `REFUND_REQUIRED`, không khôi phục.
        - `EXPIRED` hoặc `PENDING_PAYMENT` mất reservation -> thử reserve + commit lại kho:
          + Đủ hàng: khôi phục `PAID`, giữ nguyên coupon (chấp nhận overshoot), trừ lại điểm (ghi shortfall nếu thiếu).
          + Thiếu hàng: giữ nguyên trạng thái, tạo case `REFUND_REQUIRED` (OPEN) + thông báo khách & Manager.
        """
        existing_case = await self.recon_repo.get_by_payment_id(payload.payment_id)
        if existing_case is not None:
            return self._to_order_detail(order, late_case=existing_case)

        now = _utc_now()
        original_status = order.status
        can_attempt_restore = original_status in ("EXPIRED", "PENDING_PAYMENT")
        details: Dict[str, Any] = {}
        if trigger_note:
            details["trigger"] = trigger_note

        refund_reason: Optional[str] = None
        if not can_attempt_restore:
            refund_reason = "Đơn hàng đã bị hủy trước khi nhận được thanh toán."
            details["reason_code"] = "ORDER_CANCELLED"
        else:
            merged_quantities: Dict[UUID, Decimal] = {}
            for item in order.items or []:
                merged_quantities[item.product_id] = (
                    merged_quantities.get(item.product_id, Decimal("0.000"))
                    + item.quantity
                )
            late_idem = f"late-{payload.payment_id}"
            try:
                new_res_id = await self.reserve_inventory(
                    order_id=order.id,
                    order_idempotency_key=late_idem,
                    merged_items=list(merged_quantities.items()),
                    actor_id=payload.performed_by_user_id or SYSTEM_ACTOR_ID,
                    request_id=request_id,
                )
                await self.commit_inventory_reservation(
                    new_res_id,
                    actor_id=payload.performed_by_user_id or SYSTEM_ACTOR_ID,
                    request_id=request_id,
                )
            except AppError as exc:
                refund_reason = (
                    f"Không thể giữ lại tồn kho để khôi phục đơn: {exc.message}"
                )
                details["reason_code"] = exc.code
                details["stock_error"] = exc.details
            else:
                order.reservation_id = new_res_id
                order.status = "PAID"
                order.payment_status = "PAID"
                order.updated_at = now

                coupon_info = await self.coupon_service.reapply_redeemed_in_tx(
                    order.id, now
                )
                if coupon_info.get("reapplied") or coupon_info.get("coupon_overshoot"):
                    details["coupon"] = coupon_info
                points_info = await self.loyalty_service.reapply_redeemed_points_in_tx(
                    order=order,
                    actor_id=payload.performed_by_user_id,
                    now=now,
                )
                if points_info.get("requested", 0) > 0:
                    details["points_reapply"] = points_info
                await self.loyalty_service.earn_points_and_update_tier_in_tx(
                    order=order,
                    actor_id=payload.performed_by_user_id,
                    now=now,
                )

                self.repo.add_status_history(
                    OrderStatusHistory(
                        order_id=order.id,
                        old_status=original_status,
                        new_status="PAID",
                        note=(
                            f"Khôi phục đơn do thanh toán đến muộn "
                            f"({payload.method}, payment_id={payload.payment_id}, "
                            f"số tiền={self._quantize_money(payload.amount):.2f})"
                        ),
                        changed_by_user_id=payload.performed_by_user_id,
                    )
                )
                case = PaymentReconciliationCase(
                    order_id=order.id,
                    payment_id=payload.payment_id,
                    amount=self._quantize_money(payload.amount),
                    method=payload.method,
                    provider_transaction_id=payload.provider_transaction_id,
                    case_type="LATE_PAYMENT",
                    order_status_at_receipt=original_status,
                    resolution="RESTORED",
                    status="RESOLVED",
                    details=details or None,
                    resolved_at=now,
                    resolved_by_user_id=payload.performed_by_user_id,
                    resolution_note="Tự động giữ lại hàng và khôi phục đơn sang PAID.",
                )
                self.recon_repo.add_case(case)
                await self.notification_service.enqueue_late_payment_restored_in_tx(
                    order=order,
                    payment_id=payload.payment_id,
                    amount=payload.amount,
                    method=payload.method,
                    provider_transaction_id=payload.provider_transaction_id,
                    paid_at=payload.paid_at or now,
                )
                await self.session.commit()
                order_event_bus.publish(
                    order.id,
                    {
                        "type": "order_paid",
                        "order_id": str(order.id),
                        "order_code": order.order_code,
                        "status": order.status,
                        "payment_status": order.payment_status,
                        "total_amount": f"{order.total_amount:.2f}",
                        "points_earned": int(order.points_earned or 0),
                        "payment_id": str(payload.payment_id),
                        "method": payload.method,
                        "restored": True,
                    },
                )
                updated = await self.repo.get_order_by_id(order.id)
                return self._to_order_detail(updated or order, late_case=case)

        case = PaymentReconciliationCase(
            order_id=order.id,
            payment_id=payload.payment_id,
            amount=self._quantize_money(payload.amount),
            method=payload.method,
            provider_transaction_id=payload.provider_transaction_id,
            case_type="LATE_PAYMENT",
            order_status_at_receipt=original_status,
            resolution="REFUND_REQUIRED",
            status="OPEN",
            details=details or None,
        )
        self.recon_repo.add_case(case)
        await self.session.flush()
        self.repo.add_status_history(
            OrderStatusHistory(
                order_id=order.id,
                old_status=original_status,
                new_status=original_status,
                note=(
                    f"Thanh toán đến muộn (payment_id={payload.payment_id}, "
                    f"số tiền={self._quantize_money(payload.amount):.2f}) - cần hoàn tiền: {refund_reason}"
                ),
                changed_by_user_id=payload.performed_by_user_id,
            )
        )
        await self.notification_service.enqueue_late_payment_refund_pending_in_tx(
            order=order,
            payment_id=payload.payment_id,
            amount=payload.amount,
            reason=refund_reason or "Đơn hàng đã hết hạn hoặc hết tồn kho.",
        )
        await self.notification_service.enqueue_manager_alert_in_tx(
            order=order,
            payment_id=payload.payment_id,
            amount=payload.amount,
            case_id=case.id,
            reason=refund_reason or "Đơn hàng đã hết hạn hoặc hết tồn kho.",
        )
        await self.session.commit()
        updated = await self.repo.get_order_by_id(order.id)
        return self._to_order_detail(updated or order, late_case=case)

    # =========================================================================
    # 6. ĐỐI SOÁT THANH TOÁN ĐẾN MUỘN & XEM TRƯỚC ĐẶT LẠI ĐƠN (REORDER PREVIEW)
    # =========================================================================
    async def list_reconciliation_cases(
        self,
        *,
        status: Optional[str] = None,
        resolution: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> ReconciliationCaseListResponse:
        rows, total = await self.recon_repo.list_cases(
            status=status, resolution=resolution, page=page, limit=limit
        )
        items = [
            ReconciliationCaseResponse(
                id=case.id,
                order_id=case.order_id,
                order_code=order_code,
                payment_id=case.payment_id,
                amount=case.amount,
                method=case.method,
                provider_transaction_id=case.provider_transaction_id,
                case_type=case.case_type,
                order_status_at_receipt=case.order_status_at_receipt,
                resolution=case.resolution,
                status=case.status,
                details=case.details,
                created_at=case.created_at,
                resolved_at=case.resolved_at,
                resolved_by_user_id=case.resolved_by_user_id,
                resolution_note=case.resolution_note,
            )
            for case, order_code in rows
        ]
        pages = ceil(total / limit) if total > 0 and limit > 0 else 0
        return ReconciliationCaseListResponse(
            items=items, total=total, page=page, limit=limit, pages=pages
        )

    async def resolve_reconciliation_case(
        self,
        case_id: UUID,
        payload: ReconciliationResolveRequest,
        *,
        actor: Actor,
    ) -> ReconciliationCaseResponse:
        case = await self.recon_repo.get_by_id(case_id)
        if case is None:
            raise AppError(
                status_code=404,
                code="RECONCILIATION_CASE_NOT_FOUND",
                message=f"Không tìm thấy hồ sơ đối soát {case_id}.",
            )
        if case.status != "RESOLVED":
            case.status = "RESOLVED"
            if case.resolution == "REFUND_REQUIRED":
                case.resolution = "MANUAL_RESOLVED"
            case.resolved_at = _utc_now()
            case.resolved_by_user_id = actor.id
            case.resolution_note = payload.note
            await self.session.commit()
            await self.session.refresh(case)
        order = await self.repo.get_order_by_id(case.order_id)
        return ReconciliationCaseResponse(
            id=case.id,
            order_id=case.order_id,
            order_code=order.order_code if order else None,
            payment_id=case.payment_id,
            amount=case.amount,
            method=case.method,
            provider_transaction_id=case.provider_transaction_id,
            case_type=case.case_type,
            order_status_at_receipt=case.order_status_at_receipt,
            resolution=case.resolution,
            status=case.status,
            details=case.details,
            created_at=case.created_at,
            resolved_at=case.resolved_at,
            resolved_by_user_id=case.resolved_by_user_id,
            resolution_note=case.resolution_note,
        )

    async def _fetch_public_stock_map(
        self, request_id: Optional[str] = None
    ) -> Dict[UUID, Decimal]:
        url = (
            f"{settings.INVENTORY_SERVICE_URL.rstrip('/')}"
            f"{settings.API_V1_STR}/inventory/stock/public"
        )
        headers = self._service_headers(request_id=request_id)
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(url, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    resp = await client.get(url, headers=headers)
            if resp.status_code != 200:
                return {}
            data = resp.json()
            stock_map: Dict[UUID, Decimal] = {}
            for row in data.get("products", []):
                pid = UUID(str(row["product_id"]))
                stock_map[pid] = Decimal(str(row.get("available_quantity") or "0"))
            return stock_map
        except Exception as exc:
            logger.warning("Không thể lấy tồn kho công khai khi reorder-preview: %s", exc)
            return {}

    async def get_reorder_preview(
        self,
        order_id: UUID,
        actor: Actor,
        *,
        request_id: Optional[str] = None,
    ) -> ReorderPreviewResponse:
        order = await self.repo.get_order_by_id(order_id)
        if not order:
            raise AppError(
                status_code=404,
                code="ORDER_NOT_FOUND",
                message=f"Không tìm thấy đơn hàng {order_id}.",
            )
        if actor.role == "CUSTOMER" and (
            order.customer is None or order.customer.user_id != actor.id
        ):
            raise AppError(
                status_code=403,
                code="FORBIDDEN",
                message="Bạn không có quyền đặt lại đơn hàng của khách hàng khác.",
            )

        stock_map = await self._fetch_public_stock_map(request_id=request_id)
        headers = self._service_headers(request_id=request_id)

        async def _check_product(pid: UUID) -> Tuple[UUID, Optional[Dict[str, Any]], Optional[str]]:
            try:
                if self._http_client is not None:
                    _, resp = await self._fetch_single_catalog_product(
                        self._http_client, pid, headers
                    )
                else:
                    async with httpx.AsyncClient(timeout=8.0) as client:
                        _, resp = await self._fetch_single_catalog_product(
                            client, pid, headers
                        )
                if resp.status_code == 404:
                    return pid, None, "Sản phẩm không còn tồn tại."
                if resp.status_code >= 400:
                    return pid, None, "Không thể kiểm tra trạng thái sản phẩm."
                return pid, resp.json(), None
            except Exception:
                return pid, None, "Tạm thời không kiểm tra được giá hiện tại."

        unique_pids = list(dict.fromkeys(i.product_id for i in (order.items or [])))
        prod_results = await asyncio.gather(*(_check_product(pid) for pid in unique_pids))
        prod_map = {pid: (data, err) for pid, data, err in prod_results}

        preview_items: List[ReorderPreviewItemResponse] = []
        addable = 0
        unavailable = 0
        for item in order.items or []:
            pdata, perr = prod_map.get(item.product_id, (None, "Không tìm thấy."))
            avail = stock_map.get(item.product_id, Decimal("0.000"))
            old_price = self._quantize_money(item.unit_price_snapshot)
            if pdata is None:
                unavailable += 1
                preview_items.append(
                    ReorderPreviewItemResponse(
                        product_id=item.product_id,
                        product_sku=item.product_sku_snapshot,
                        product_name=item.product_name_snapshot,
                        unit=item.unit_snapshot,
                        quantity=item.quantity,
                        old_price=old_price,
                        current_price=None,
                        price_changed=False,
                        available_qty=avail,
                        can_add=False,
                        reason=perr or "Sản phẩm ngừng kinh doanh.",
                    )
                )
                continue

            status_str = str(pdata.get("status") or "ACTIVE").upper()
            cur_price = self._quantize_money(
                Decimal(str(pdata.get("effective_price") or pdata["price"]))
            )
            price_changed = cur_price != old_price
            if status_str != "ACTIVE":
                unavailable += 1
                can_add = False
                reason = f"Sản phẩm hiện ở trạng thái {status_str}."
            elif avail <= Decimal("0.000"):
                unavailable += 1
                can_add = False
                reason = "Sản phẩm hiện đã hết hàng."
            elif avail < item.quantity:
                addable += 1
                can_add = True
                reason = f"Chỉ còn {avail.normalize()} {item.unit_snapshot} trong kho."
            else:
                addable += 1
                can_add = True
                reason = None

            preview_items.append(
                ReorderPreviewItemResponse(
                    product_id=item.product_id,
                    product_sku=str(pdata.get("sku") or item.product_sku_snapshot),
                    product_name=str(pdata.get("name") or item.product_name_snapshot),
                    unit=str(pdata.get("unit") or item.unit_snapshot),
                    quantity=min(item.quantity, avail) if can_add else item.quantity,
                    old_price=old_price,
                    current_price=cur_price,
                    price_changed=price_changed,
                    available_qty=avail,
                    can_add=can_add,
                    reason=reason,
                )
            )

        return ReorderPreviewResponse(
            order_id=order.id,
            order_code=order.order_code,
            items=preview_items,
            addable_count=addable,
            unavailable_count=unavailable,
        )
