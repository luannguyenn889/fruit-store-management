"""Tra cứu chương trình khuyến mãi / mã giảm giá công khai cho AI Chatbot."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.core.config import settings
from app.services.tool_http import ToolHttp, rows

PROMOTION_FIELDS = (
    "code",
    "name",
    "description",
    "discount_type",
    "discount_value",
    "max_discount_amount",
    "min_order_amount",
    "valid_from",
    "valid_to",
    "remaining_uses",
    "channel",
    "source_type",
)


def _format_money(val: Any) -> str:
    try:
        amount = int(Decimal(str(val)))
        return f"{amount:,}".replace(",", ".") + "đ"
    except Exception:
        return str(val)


def _format_discount_label(coupon: dict[str, Any]) -> str:
    dtype = str(coupon.get("discount_type") or "").upper()
    dval = coupon.get("discount_value")
    max_disc = coupon.get("max_discount_amount")
    if dtype == "PERCENT":
        try:
            pct = Decimal(str(dval)).normalize()
            label = f"Giảm {pct:f}%"
        except Exception:
            label = f"Giảm {dval}%"
        if max_disc is not None:
            label += f" (tối đa {_format_money(max_disc)})"
        return label
    if dtype == "FREESHIP":
        try:
            if Decimal(str(dval)) > 0:
                return f"Freeship tối đa {_format_money(dval)}"
        except Exception:
            pass
        return "Miễn phí giao hàng"
    if dtype == "COMBO":
        return f"Combo giảm {_format_money(dval)}"
    return f"Giảm {_format_money(dval)}"


def _is_expiring_soon(valid_to: Any, now: datetime) -> bool:
    if not isinstance(valid_to, str) or not valid_to:
        return False
    try:
        dt = datetime.fromisoformat(valid_to.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        hours_left = (dt - now).total_seconds() / 3600
        return 0 <= hours_left <= 72
    except ValueError:
        return False


class PromotionTools:
    """Tool gọi `order-service` lấy danh sách mã khuyến mãi công khai đang diễn ra."""

    def __init__(self, http: ToolHttp) -> None:
        self.http = http

    async def get_active_promotions(
        self,
        channel: str = "ONLINE",
        discount_type: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"channel": channel.upper()}
        if discount_type:
            params["discount_type"] = discount_type.upper()

        raw_list = rows(
            await self.http.get(
                "ORDER",
                f"{settings.ORDER_SERVICE_URL}/api/v1/coupons/public",
                params,
            )
        )

        now = datetime.now(timezone.utc)
        promotions: list[dict[str, Any]] = []
        for row in raw_list[:15]:
            summary: dict[str, Any] = {
                key: row[key][:240] if isinstance(row[key], str) else row[key]
                for key in PROMOTION_FIELDS
                if key in row and row[key] is not None
            }
            summary["discount_label"] = _format_discount_label(row)
            summary["is_expiring_soon"] = _is_expiring_soon(row.get("valid_to"), now)
            tiers = row.get("eligible_tiers")
            if isinstance(tiers, list) and tiers:
                summary["eligible_tiers"] = [str(t) for t in tiers]
            promotions.append(summary)

        sale_products: list[dict[str, Any]] = []
        try:
            cat_raw = await self.http.get(
                "CATALOG",
                f"{settings.CATALOG_SERVICE_URL}/api/v1/catalog/products",
                {"status": "ACTIVE", "on_sale": "true", "size": 15},
            )
            cat_items = (
                rows(cat_raw.get("items"))
                if isinstance(cat_raw, dict)
                else rows(cat_raw)
            )
            for prod in cat_items[:15]:
                orig = Decimal(str(prod.get("price") or "0"))
                eff = Decimal(str(prod.get("effective_price") or orig))
                disc_pct = (
                    int(round((orig - eff) * 100 / orig))
                    if orig > 0 and eff < orig
                    else 0
                )
                sale_products.append(
                    {
                        "name": prod.get("name"),
                        "sku": prod.get("sku"),
                        "unit": prod.get("unit"),
                        "original_price": str(orig),
                        "sale_price": str(eff),
                        "discount_percent": disc_pct,
                        "sale_type": prod.get("sale_type"),
                        "sale_ends_at": prod.get("sale_ends_at"),
                    }
                )
        except Exception:
            sale_products = []

        return {
            "channel": channel.upper(),
            "total": len(promotions),
            "promotions": promotions,
            "sale_products": sale_products,
            "note": (
                "Khách có thể xem đầy đủ & bấm Lưu mã tại trang Ưu đãi (/promotions), "
                "hoặc áp dụng trực tiếp tại bước Thanh toán (/shop?view=checkout)."
            ),
        }
