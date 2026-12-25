"""
Module: app.api.v1.reports (Reporting Service)
Nhiệm vụ: Mở 5 nhóm REST API Báo cáo Quản trị & Dashboard của Thành viên 3
          (tiền tố `/api/v1/reports`):
          1. `GET /reports/revenue`: Báo cáo doanh thu Ngày/Tuần/Tháng (`MANAGER`, `ADMIN`).
          2. `GET /reports/top-products`: Top sản phẩm bán chạy (`MANAGER`, `ADMIN`).
          3. `GET /reports/inventory-summary`: Tổng hợp tồn kho & lô sắp hết hạn (`WAREHOUSE`, `MANAGER`, `ADMIN`).
          4. `GET /reports/wastage`: Báo cáo chi tiết hao hụt (`WAREHOUSE`, `MANAGER`, `ADMIN`).
          5. `GET /reports/dashboard`: Dashboard KPIs tổng hợp (`WAREHOUSE`, `MANAGER`, `ADMIN`;
             tự động ẩn doanh thu với vai trò `WAREHOUSE`).
"""

from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import Actor, require_roles, verify_internal_key
from app.db.session import get_db
from app.schemas.report import (
    DashboardResponse,
    InventorySummaryResponse,
    RevenuePeriodLiteral,
    RevenueReportResponse,
    TopProductSortLiteral,
    TopProductsResponse,
    WastageReportResponse,
)
from app.schemas.restock import RestockSuggestionsResponse
from app.services.report_service import ReportService
from app.services.restock_service import RestockService

require_finance_reports = require_roles("MANAGER", "ADMIN")
require_warehouse_or_manager_reports = require_roles("WAREHOUSE", "MANAGER", "ADMIN")

router = APIRouter(
    prefix="/reports",
    tags=["Reporting & Dashboard"],
    dependencies=[Depends(verify_internal_key)],
)


@router.get(
    "/revenue",
    response_model=RevenueReportResponse,
    summary="Báo cáo doanh thu thuần và số đơn POS/Online theo Ngày/Tuần/Tháng (FR-F01)",
)
async def get_revenue_report(
    period: RevenuePeriodLiteral = Query(
        default="day", description="Kỳ gom nhóm: day, week hoặc month"
    ),
    from_date: Optional[date] = Query(
        default=None, description="Từ ngày (YYYY-MM-DD, mặc định 30 ngày gần nhất)"
    ),
    to_date: Optional[date] = Query(
        default=None, description="Đến ngày (YYYY-MM-DD, mặc định hôm nay)"
    ),
    _actor: Actor = Depends(require_finance_reports),
    session: AsyncSession = Depends(get_db),
) -> RevenueReportResponse:
    """Trả về tổng doanh thu, doanh thu thuần và chuỗi số liệu theo kỳ."""
    service = ReportService(session)
    return await service.get_revenue_report(
        period=period,
        from_date=from_date,
        to_date=to_date,
    )


@router.get(
    "/top-products",
    response_model=TopProductsResponse,
    summary="Báo cáo Top sản phẩm trái cây bán chạy theo doanh thu hoặc sản lượng (FR-F02)",
)
async def get_top_products_report(
    from_date: Optional[date] = Query(
        default=None, description="Từ ngày (YYYY-MM-DD, mặc định 30 ngày gần nhất)"
    ),
    to_date: Optional[date] = Query(
        default=None, description="Đến ngày (YYYY-MM-DD, mặc định hôm nay)"
    ),
    sort_by: TopProductSortLiteral = Query(
        default="revenue", description="Tiêu chí sắp xếp: revenue hoặc quantity"
    ),
    limit: int = Query(
        default=10, ge=1, le=50, description="Số lượng sản phẩm tối đa trả về"
    ),
    _actor: Actor = Depends(require_finance_reports),
    session: AsyncSession = Depends(get_db),
) -> TopProductsResponse:
    """Xếp hạng các sản phẩm trái cây bán chạy nhất trong kỳ."""
    service = ReportService(session)
    return await service.get_top_products(
        from_date=from_date,
        to_date=to_date,
        sort_by=sort_by,
        limit=limit,
    )


@router.get(
    "/inventory-summary",
    response_model=InventorySummaryResponse,
    summary="Báo cáo tổng hợp tồn kho, giá trị tồn và cảnh báo sắp hết hạn (FR-F03)",
)
async def get_inventory_summary_report(
    expiring_days: int = Query(
        default=3, ge=1, le=30, description="Ngưỡng cảnh báo lô sắp hết hạn (ngày)"
    ),
    _actor: Actor = Depends(require_warehouse_or_manager_reports),
    session: AsyncSession = Depends(get_db),
) -> InventorySummaryResponse:
    """Trả về ảnh chụp tổng tồn kho, tồn khả dụng, giá trị vốn và lượng hàng cận hạn."""
    service = ReportService(session)
    return await service.get_inventory_summary(expiring_days=expiring_days)


@router.get(
    "/wastage",
    response_model=WastageReportResponse,
    summary="Báo cáo chi tiết hao hụt hàng hết hạn và hư hỏng (FR-F04)",
)
async def get_wastage_report(
    from_date: Optional[date] = Query(
        default=None, description="Từ ngày (YYYY-MM-DD, mặc định 30 ngày gần nhất)"
    ),
    to_date: Optional[date] = Query(
        default=None, description="Đến ngày (YYYY-MM-DD, mặc định hôm nay)"
    ),
    _actor: Actor = Depends(require_warehouse_or_manager_reports),
    session: AsyncSession = Depends(get_db),
) -> WastageReportResponse:
    """Thống kê khối lượng và giá trị thiệt hại do hết hạn hoặc dập hỏng."""
    service = ReportService(session)
    return await service.get_wastage_report(from_date=from_date, to_date=to_date)


@router.get(
    "/dashboard",
    response_model=DashboardResponse,
    summary="Tổng hợp KPIs Dashboard (FR-F05, NFR-P05; ẩn doanh thu với vai trò WAREHOUSE)",
)
async def get_dashboard_report(
    actor: Actor = Depends(require_warehouse_or_manager_reports),
    session: AsyncSession = Depends(get_db),
) -> DashboardResponse:
    """Trả về bộ chỉ số KPI tổng quan cửa hàng trực tiếp từ Read-Model."""
    service = ReportService(session)
    return await service.get_dashboard(actor=actor)


@router.get(
    "/restock-suggestions",
    response_model=RestockSuggestionsResponse,
    summary="Gợi ý số lượng nhập hàng & đề xuất kích cầu (FAST/SLOW/MARKDOWN)",
)
async def get_restock_suggestions(
    lookback_days: int = Query(default=14, ge=3, le=60),
    safety_days: int = Query(default=1, ge=0, le=14),
    category_id: Optional[str] = Query(default=None),
    classification: Optional[str] = Query(
        default=None, description="FAST | NORMAL | SLOW | NO_DATA | MARKDOWN"
    ),
    actor: Actor = Depends(require_warehouse_or_manager_reports),
    session: AsyncSession = Depends(get_db),
) -> RestockSuggestionsResponse:
    from uuid import UUID

    parsed_cat = UUID(category_id) if category_id else None
    service = RestockService(session)
    return await service.get_suggestions(
        actor=actor,
        lookback_days=lookback_days,
        safety_days=safety_days,
        category_id=parsed_cat,
        classification_filter=classification,
    )
