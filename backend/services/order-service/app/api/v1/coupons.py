"""
Module: app.api.v1.coupons (Order Service)
Nhiệm vụ: Mở các REST API endpoints cho phân hệ Mã khuyến mãi / Voucher (`/api/v1/coupons`):
          - `POST /coupons`: Tạo mã khuyến mãi mới (`MANAGER`, `ADMIN`).
          - `GET /coupons`: Danh sách quản trị mã khuyến mãi có lọc & phân trang (`STAFF`, `MANAGER`, `ADMIN`).
          - `GET /coupons/available`: Danh sách mã khả dụng cho khách hàng / POS (gồm voucher sinh nhật cá nhân).
          - `POST /coupons/validate`: Xem trước giảm giá mã + hạng thành viên + đổi điểm (không giữ lượt).
          - `GET /coupons/{coupon_id}`: Chi tiết mã kèm lịch sử giữ/dùng/hoàn lượt (`STAFF`, `MANAGER`, `ADMIN`).
          - `PATCH /coupons/{coupon_id}`: Cập nhật/bật/tắt mã (`MANAGER`, `ADMIN`).
          - `DELETE /coupons/{coupon_id}`: Xóa mã chưa dùng hoặc tạm ngưng mã đã dùng (`MANAGER`, `ADMIN`).
"""

from typing import Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.coupon import (
    CouponCreateRequest,
    CouponDetailResponse,
    CouponListResponse,
    CouponResponse,
    CouponUpdateRequest,
    CouponValidateRequest,
    CouponValidateResponse,
)
from app.services.coupon_service import CouponService
from app.services.order_service import OrderService

require_coupon_customer_or_staff = require_roles("CUSTOMER", "STAFF", "MANAGER", "ADMIN")
require_coupon_staff_read = require_roles("STAFF", "MANAGER", "ADMIN")
require_coupon_manager_write = require_roles("MANAGER", "ADMIN")

router = APIRouter(
    prefix="/coupons",
    tags=["Coupons & Vouchers"],
    dependencies=[Depends(verify_internal_key)],
)


def _extract_request_id(request: Request) -> Optional[str]:
    return getattr(request.state, "request_id", None) or request.headers.get("x-request-id")


# =============================================================================
# 1. CÁC ENDPOINT TĨNH (ĐĂNG KÝ TRƯỚC /{coupon_id})
# =============================================================================
@router.get(
    "/public",
    response_model=List[CouponResponse],
    summary="Danh sách mã khuyến mãi công khai đang hiệu lực (dành cho /promotions & AI Chatbot)",
)
async def list_public_coupons(
    channel: str = Query(default="ONLINE", description="Kênh mua hàng: ONLINE hoặc POS"),
    discount_type: Optional[str] = Query(
        default=None,
        description="Lọc loại giảm giá: PERCENT, FIXED_AMOUNT, FREESHIP, COMBO",
    ),
    session: AsyncSession = Depends(get_db),
) -> List[CouponResponse]:
    """Lấy các chương trình khuyến mãi công khai đang diễn ra, không yêu cầu đăng nhập."""
    service = CouponService(session)
    return await service.list_public_coupons(
        channel=channel,
        discount_type=discount_type,
    )


@router.get(
    "/available",
    response_model=List[CouponResponse],
    summary="Danh sách mã khuyến mãi khả dụng cho khách hàng hiện tại (kèm voucher sinh nhật)",
)
async def list_available_coupons(
    channel: str = Query(default="ONLINE", description="Kênh mua hàng: ONLINE hoặc POS"),
    customer_id: Optional[UUID] = Query(
        default=None,
        description="UUID khách hàng (dành cho STAFF/MANAGER tra cứu mã khả dụng tại POS)",
    ),
    actor: Actor = Depends(require_coupon_customer_or_staff),
    session: AsyncSession = Depends(get_db),
) -> List[CouponResponse]:
    """Lấy các mã đang hiệu lực phù hợp hạng thành viên & voucher cá nhân của khách hàng."""
    service = CouponService(session)
    return await service.list_available_coupons(
        actor=actor,
        channel=channel,
        customer_id=customer_id,
    )


@router.post(
    "/validate",
    response_model=CouponValidateResponse,
    summary="Kiểm tra mã khuyến mãi & xem trước chi tiết giảm giá giỏ hàng (không giữ lượt)",
)
async def validate_coupon(
    request: Request,
    payload: CouponValidateRequest,
    actor: Actor = Depends(require_coupon_customer_or_staff),
    session: AsyncSession = Depends(get_db),
) -> CouponValidateResponse:
    """Xác thực mã khuyến mãi, ưu đãi hạng và đổi điểm phía server để hiển thị tạm tính chính xác."""
    service = OrderService(session)
    return await service.preview_coupon_and_pricing(
        payload=payload,
        actor=actor,
        request_id=_extract_request_id(request),
    )


# =============================================================================
# 2. CRUD QUẢN TRỊ MÃ KHUYẾN MÃI
# =============================================================================
@router.post(
    "",
    response_model=CouponResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Tạo mới mã khuyến mãi (PERCENT / FIXED_AMOUNT / FREESHIP / COMBO)",
)
async def create_coupon(
    payload: CouponCreateRequest,
    actor: Actor = Depends(require_coupon_manager_write),
    session: AsyncSession = Depends(get_db),
) -> CouponResponse:
    """Tạo chương trình khuyến mãi mới (trùng mã trả 409)."""
    service = CouponService(session)
    return await service.create_coupon(payload=payload, actor=actor)


@router.get(
    "",
    response_model=CouponListResponse,
    summary="Danh sách mã khuyến mãi quản trị (lọc loại, kênh, trạng thái, từ khóa)",
)
async def list_coupons(
    search: Optional[str] = Query(default=None, description="Tìm theo mã hoặc tên chương trình"),
    discount_type: Optional[str] = Query(default=None, description="PERCENT, FIXED_AMOUNT, FREESHIP, COMBO"),
    channel: Optional[str] = Query(default=None, description="ALL, POS, ONLINE"),
    is_active: Optional[bool] = Query(default=None, description="Lọc theo trạng thái kích hoạt"),
    source_type: Optional[str] = Query(default=None, description="MANUAL, BIRTHDAY_AUTO, TIER_REWARD"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
    _actor: Actor = Depends(require_coupon_staff_read),
    session: AsyncSession = Depends(get_db),
) -> CouponListResponse:
    """Tra cứu danh sách mã khuyến mãi phục vụ màn hình quản trị."""
    service = CouponService(session)
    return await service.list_coupons(
        search=search,
        discount_type=discount_type,
        channel=channel,
        is_active=is_active,
        source_type=source_type,
        page=page,
        limit=limit,
    )


@router.get(
    "/{coupon_id}",
    response_model=CouponDetailResponse,
    summary="Chi tiết mã khuyến mãi kèm lịch sử giữ/dùng/hoàn lượt",
)
async def get_coupon_detail(
    coupon_id: UUID,
    _actor: Actor = Depends(require_coupon_staff_read),
    session: AsyncSession = Depends(get_db),
) -> CouponDetailResponse:
    """Xem thông tin chi tiết và toàn bộ `coupon_redemptions` của một mã khuyến mãi."""
    service = CouponService(session)
    return await service.get_coupon_detail(coupon_id=coupon_id)


@router.patch(
    "/{coupon_id}",
    response_model=CouponResponse,
    summary="Cập nhật hoặc bật/tắt mã khuyến mãi (không ảnh hưởng hóa đơn cũ)",
)
async def update_coupon(
    coupon_id: UUID,
    payload: CouponUpdateRequest,
    _actor: Actor = Depends(require_coupon_manager_write),
    session: AsyncSession = Depends(get_db),
) -> CouponResponse:
    """Chỉnh sửa điều kiện/giá trị hoặc bật/tắt mã khuyến mãi."""
    service = CouponService(session)
    return await service.update_coupon(coupon_id=coupon_id, payload=payload)


@router.delete(
    "/{coupon_id}",
    response_model=Dict[str, str],
    summary="Xóa mã chưa dùng hoặc tạm ngưng mã đã phát sinh lượt sử dụng",
)
async def delete_coupon(
    coupon_id: UUID,
    _actor: Actor = Depends(require_coupon_manager_write),
    session: AsyncSession = Depends(get_db),
) -> Dict[str, str]:
    """Xóa vĩnh viễn nếu chưa từng có redemption; ngược lại chuyển `is_active = False`."""
    service = CouponService(session)
    return await service.deactivate_or_delete_coupon(coupon_id=coupon_id)
