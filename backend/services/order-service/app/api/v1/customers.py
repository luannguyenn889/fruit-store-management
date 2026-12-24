"""
Module: app.api.v1.customers (Order Service)
Nhiệm vụ: Mở các REST API endpoints cho phân hệ Khách hàng (`customers`) và Sổ địa chỉ
          (`customer_addresses`) của Thành viên 2 (tiền tố `/api/v1/customers`):
          - `GET /customers`: Tra cứu & tìm kiếm khách hàng theo tên/SĐT/email, có phân trang.
          - `GET /customers/{customer_id}`: Xem chi tiết hồ sơ khách hàng kèm địa chỉ.
          - `POST /customers`: Tạo hồ sơ khách hàng mới (trùng SĐT trả `409 PHONE_ALREADY_EXISTS`).
          - `PATCH /customers/{customer_id}`: Cập nhật thông tin khách hàng.
          - `GET /customers/{customer_id}/addresses`: Xem danh sách địa chỉ giao hàng.
          - `POST /customers/{customer_id}/addresses`: Thêm mới địa chỉ giao hàng.
          - Phân quyền RBAC (NFR-S03): `STAFF`, `MANAGER`, `ADMIN`, `CUSTOMER`
            (chỉ thao tác hồ sơ của mình); `WAREHOUSE` bị từ chối `403 FORBIDDEN`.
"""

from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.loyalty import (
    CustomerLoyaltySummaryResponse,
    LoyaltyAdjustRequest,
    LoyaltyEnrollRequest,
    LoyaltyLedgerEntryResponse,
    LoyaltyLedgerListResponse,
)
from app.schemas.order import (
    CustomerAddressCreate,
    CustomerAddressResponse,
    CustomerCreate,
    CustomerListResponse,
    CustomerResponse,
    CustomerUpdate,
)
from app.services.loyalty_service import LoyaltyService
from app.services.order_service import OrderService

require_customer_access = require_roles("STAFF", "MANAGER", "ADMIN", "CUSTOMER")
require_customer_only = require_roles("CUSTOMER")
require_loyalty_manager = require_roles("MANAGER", "ADMIN")

router = APIRouter(
    prefix="/customers",
    tags=["Customers & Addresses"],
    dependencies=[Depends(verify_internal_key)],
)


@router.get(
    "",
    response_model=CustomerListResponse,
    summary="Tra cứu danh sách khách hàng (tìm theo tên/SĐT, phân trang)",
)
async def list_customers(
    search: Optional[str] = Query(
        default=None, description="Từ khóa tìm theo họ tên, số điện thoại hoặc email"
    ),
    q: Optional[str] = Query(
        default=None, description="Bí danh tìm kiếm (tương thích tham số q)"
    ),
    tier: Optional[str] = Query(
        default=None, description="Lọc theo hạng thành viên: STANDARD, SILVER, GOLD, VIP"
    ),
    is_loyalty_member: Optional[bool] = Query(
        default=None, description="Lọc khách đã đăng ký thành viên tích điểm hay chưa"
    ),
    page: int = Query(default=1, ge=1, description="Số trang (bắt đầu từ 1)"),
    limit: int = Query(default=20, ge=1, le=100, description="Số bản ghi mỗi trang"),
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerListResponse:
    """Lấy danh sách khách hàng; CUSTOMER chỉ thấy hồ sơ gắn với tài khoản của mình."""
    service = OrderService(session)
    keyword = search if search is not None else q
    return await service.list_customers(
        actor=actor,
        search=keyword,
        tier=tier,
        is_loyalty_member=is_loyalty_member,
        page=page,
        limit=limit,
    )


@router.get(
    "/me/loyalty",
    response_model=CustomerLoyaltySummaryResponse,
    summary="Khách hàng online xem hồ sơ thành viên thân thiết, điểm & hạng VIP của mình",
)
async def get_my_loyalty(
    actor: Actor = Depends(require_customer_only),
    session: AsyncSession = Depends(get_db),
) -> CustomerLoyaltySummaryResponse:
    """Xem trạng thái thành viên, điểm, tiến độ lên hạng và đặc quyền của tài khoản đang đăng nhập."""
    service = LoyaltyService(session)
    return await service.get_my_loyalty_summary(actor=actor)


@router.post(
    "/me/loyalty/enroll",
    response_model=CustomerLoyaltySummaryResponse,
    summary="Khách hàng online xác nhận đồng ý đăng ký tham gia thành viên tích điểm",
)
async def enroll_my_loyalty(
    payload: LoyaltyEnrollRequest,
    actor: Actor = Depends(require_customer_only),
    session: AsyncSession = Depends(get_db),
) -> CustomerLoyaltySummaryResponse:
    """Đăng ký tham gia chương trình thành viên thân thiết để bắt đầu tích điểm & xét hạng."""
    service = LoyaltyService(session)
    return await service.enroll_me(payload=payload, actor=actor)


@router.get(
    "/{customer_id}",
    response_model=CustomerResponse,
    summary="Xem chi tiết hồ sơ khách hàng kèm sổ địa chỉ",
)
async def get_customer(
    customer_id: UUID,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerResponse:
    """Lấy thông tin chi tiết khách hàng theo UUID."""
    service = OrderService(session)
    return await service.get_customer(customer_id=customer_id, actor=actor)


@router.post(
    "",
    response_model=CustomerResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Tạo mới hồ sơ khách hàng (trùng SĐT trả 409)",
)
async def create_customer(
    payload: CustomerCreate,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerResponse:
    """Tạo hồ sơ khách hàng mới phục vụ POS hoặc đặt hàng trực tuyến."""
    service = OrderService(session)
    return await service.create_customer(payload=payload, actor=actor)


@router.patch(
    "/{customer_id}",
    response_model=CustomerResponse,
    summary="Cập nhật thông tin hồ sơ khách hàng",
)
async def update_customer(
    customer_id: UUID,
    payload: CustomerUpdate,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerResponse:
    """Cập nhật tên, SĐT hoặc email khách hàng."""
    service = OrderService(session)
    return await service.update_customer(
        customer_id=customer_id, payload=payload, actor=actor
    )


@router.get(
    "/{customer_id}/addresses",
    response_model=List[CustomerAddressResponse],
    summary="Danh sách địa chỉ giao hàng của khách hàng",
)
async def list_customer_addresses(
    customer_id: UUID,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> List[CustomerAddressResponse]:
    """Lấy toàn bộ địa chỉ giao hàng đã lưu của khách hàng."""
    service = OrderService(session)
    return await service.list_customer_addresses(customer_id=customer_id, actor=actor)


@router.post(
    "/{customer_id}/addresses",
    response_model=CustomerAddressResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Thêm mới địa chỉ giao hàng cho khách hàng",
)
async def add_customer_address(
    customer_id: UUID,
    payload: CustomerAddressCreate,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerAddressResponse:
    """Thêm địa chỉ giao hàng mới vào sổ địa chỉ của khách hàng."""
    service = OrderService(session)
    return await service.add_customer_address(
        customer_id=customer_id, payload=payload, actor=actor
    )


@router.get(
    "/{customer_id}/loyalty",
    response_model=CustomerLoyaltySummaryResponse,
    summary="Xem tổng quan hạng VIP, điểm tích lũy và thời hạn bảo lưu của khách hàng",
)
async def get_customer_loyalty(
    customer_id: UUID,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerLoyaltySummaryResponse:
    """Lấy thông tin hạng, điểm, tiến độ lên hạng và đặc quyền của khách hàng."""
    service = LoyaltyService(session)
    return await service.get_customer_loyalty_summary(
        customer_id=customer_id, actor=actor
    )


@router.post(
    "/{customer_id}/loyalty/enroll",
    response_model=CustomerLoyaltySummaryResponse,
    summary="Đăng ký khách hàng tham gia thành viên thân thiết tích điểm",
)
async def enroll_customer_loyalty(
    customer_id: UUID,
    payload: LoyaltyEnrollRequest,
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> CustomerLoyaltySummaryResponse:
    """Xác nhận khách hàng đồng ý đăng ký thành viên để bắt đầu tích điểm & xét hạng."""
    service = LoyaltyService(session)
    return await service.enroll_customer(
        customer_id=customer_id, payload=payload, actor=actor
    )


@router.get(
    "/{customer_id}/loyalty/ledger",
    response_model=LoyaltyLedgerListResponse,
    summary="Xem sổ cái biến động điểm tích lũy của khách hàng",
)
async def list_customer_loyalty_ledger(
    customer_id: UUID,
    entry_type: Optional[str] = Query(
        default=None,
        description="Lọc loại giao dịch: EARN, REDEEM, BONUS, EXPIRE, REFUND_CLAWBACK",
    ),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    actor: Actor = Depends(require_customer_access),
    session: AsyncSession = Depends(get_db),
) -> LoyaltyLedgerListResponse:
    """Tra cứu lịch sử cộng/trừ/thu hồi điểm theo sổ cái có phân trang."""
    service = LoyaltyService(session)
    return await service.list_customer_ledger(
        customer_id=customer_id,
        actor=actor,
        entry_type=entry_type,
        page=page,
        limit=limit,
    )


@router.post(
    "/{customer_id}/loyalty/adjust",
    response_model=LoyaltyLedgerEntryResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Cộng điểm thưởng (BONUS) hoặc điều chỉnh điểm thủ công (MANAGER/ADMIN)",
)
async def adjust_customer_loyalty_points(
    customer_id: UUID,
    payload: LoyaltyAdjustRequest,
    actor: Actor = Depends(require_loyalty_manager),
    session: AsyncSession = Depends(get_db),
) -> LoyaltyLedgerEntryResponse:
    """Ghi nhận thưởng điểm hoặc điều chỉnh thủ công có `idempotency_key` chống trùng."""
    service = LoyaltyService(session)
    return await service.adjust_points_manual(
        customer_id=customer_id, payload=payload, actor=actor
    )
