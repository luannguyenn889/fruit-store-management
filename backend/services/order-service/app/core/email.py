"""
Module: app.core.email (Order Service)
Nhiệm vụ: Gửi email hóa đơn điện tử kèm điểm tích lũy vừa cộng qua Gmail SMTP
          (STARTTLS cổng 587, App Password). Chỉ gọi từ Notification Outbox Worker
          bất đồng bộ qua `asyncio.to_thread`, tuyệt đối không gọi đồng bộ trong webhook.
"""

from decimal import Decimal
from email.message import EmailMessage
from html import escape
import logging
import smtplib
from typing import Any, Dict, List

from app.core.config import settings

logger = logging.getLogger("order-service.email")


def _fmt_vnd(value: Any) -> str:
    try:
        amount = Decimal(str(value or "0"))
    except Exception:
        amount = Decimal("0")
    return f"{int(round(amount)):,}".replace(",", ".") + " đ"


def _method_label(method: str) -> str:
    return {
        "BANK_QR": "Chuyển khoản VietQR",
        "CASH": "Tiền mặt",
        "VNPAY_MOCK": "VNPay",
        "MOMO_MOCK": "MoMo",
    }.get(method, method)


def send_payment_receipt_email(payload: Dict[str, Any]) -> bool:
    """
    Gửi email hóa đơn điện tử xác nhận thanh toán thành công qua Gmail SMTP.
    - Trả về `False` nếu chưa cấu hình `SMTP_USER` / `SMTP_PASSWORD` (worker đánh dấu `SKIPPED`).
    - Trả về `True` khi gửi thành công.
    - Ném exception khi lỗi mạng/SMTP để worker ghi nhận lỗi và retry theo backoff.
    """
    to_email = (payload.get("customer_email") or "").strip()
    if not to_email:
        logger.info("Bỏ qua gửi email hóa đơn vì không có địa chỉ email khách hàng.")
        return False

    if not settings.SMTP_USER or not settings.SMTP_PASSWORD:
        logger.warning(
            "Chưa cấu hình SMTP_USER/SMTP_PASSWORD trên Order Service. Bỏ qua gửi hóa đơn tới %s.",
            to_email,
        )
        return False

    order_code = str(payload.get("order_code") or "")
    customer_name = str(payload.get("customer_name") or "Quý khách")
    method = _method_label(str(payload.get("method") or ""))
    txn_id = str(payload.get("provider_transaction_id") or "—")
    paid_at = str(payload.get("paid_at") or "")
    subtotal = _fmt_vnd(payload.get("subtotal"))
    discount_amount = _fmt_vnd(payload.get("discount_amount"))
    shipping_fee = _fmt_vnd(payload.get("shipping_fee"))
    total_amount = _fmt_vnd(payload.get("total_amount"))
    points_earned = int(payload.get("points_earned") or 0)
    points_balance = payload.get("loyalty_points_balance")
    customer_tier = str(payload.get("customer_tier") or "")
    items: List[Dict[str, Any]] = list(payload.get("items") or [])

    plain_lines = [
        f"Xin chào {customer_name},",
        "",
        f"Cảm ơn bạn đã mua sắm tại Fresh Orchard FruitStore! Đơn hàng {order_code} đã được thanh toán thành công.",
        "",
        f"- Mã đơn hàng: {order_code}",
        f"- Thời gian thanh toán: {paid_at}",
        f"- Phương thức: {method}",
        f"- Mã giao dịch: {txn_id}",
        "",
        "Chi tiết đơn hàng:",
    ]
    item_rows_html: List[str] = []
    for item in items:
        name = str(item.get("name") or "")
        qty = str(item.get("quantity") or "")
        unit = str(item.get("unit") or "")
        unit_price = _fmt_vnd(item.get("unit_price"))
        line_total = _fmt_vnd(item.get("line_total"))
        plain_lines.append(f"  * {name} ({qty} {unit} x {unit_price}) = {line_total}")
        item_rows_html.append(
            f"""
            <tr>
              <td style="padding:8px 6px;border-bottom:1px solid #E2E8F0;">{escape(name)}</td>
              <td style="padding:8px 6px;border-bottom:1px solid #E2E8F0;text-align:right;">{escape(qty)} {escape(unit)}</td>
              <td style="padding:8px 6px;border-bottom:1px solid #E2E8F0;text-align:right;">{escape(unit_price)}</td>
              <td style="padding:8px 6px;border-bottom:1px solid #E2E8F0;text-align:right;font-weight:600;">{escape(line_total)}</td>
            </tr>
            """
        )

    plain_lines.extend(
        [
            "",
            f"Tạm tính: {subtotal}",
            f"Giảm giá: -{discount_amount}",
            f"Phí giao hàng: {shipping_fee}",
            f"Tổng thanh toán: {total_amount}",
        ]
    )

    loyalty_html = ""
    if points_earned > 0 or points_balance is not None:
        if points_earned > 0:
            plain_lines.append(f"\nĐiểm tích lũy vừa cộng: +{points_earned} điểm")
        if points_balance is not None:
            plain_lines.append(f"Tổng điểm hiện tại: {points_balance} điểm")
        tier_line = (
            f'<div style="font-size:13px;color:#166534;margin-top:4px;">Hạng thành viên: <strong>{escape(customer_tier)}</strong></div>'
            if customer_tier
            else ""
        )
        balance_line = (
            f'<div style="font-size:13px;color:#166534;margin-top:4px;">Tổng điểm hiện tại: <strong>{int(points_balance):,} điểm</strong></div>'.replace(
                ",", "."
            )
            if points_balance is not None
            else ""
        )
        earned_line = (
            f'<div style="font-size:16px;font-weight:700;color:#14532D;">+{points_earned} điểm tích lũy vừa cộng</div>'
            if points_earned > 0
            else ""
        )
        loyalty_html = f"""
        <div style="margin:20px 0;padding:14px 16px;background:#F0FDF4;border:1px solid #BBF7D0;border-radius:10px;">
          {earned_line}
          {balance_line}
          {tier_line}
        </div>
        """

    plain_lines.extend(["", "Trân trọng,", "Fresh Orchard FruitStore"])

    html_body = f"""
    <div style="font-family:Arial,sans-serif;max-width:600px;margin:0 auto;padding:24px;border:1px solid #E2E8F0;border-radius:12px;color:#0F172A;">
      <h2 style="color:#15803D;margin-top:0;">Fresh Orchard FruitStore</h2>
      <p>Xin chào <strong>{escape(customer_name)}</strong>,</p>
      <p>Đơn hàng <strong>{escape(order_code)}</strong> của bạn đã được thanh toán thành công. Dưới đây là hóa đơn điện tử:</p>
      <div style="background:#F8FAFC;border-radius:8px;padding:12px 16px;font-size:13.5px;line-height:1.6;">
        <div><strong>Mã đơn:</strong> {escape(order_code)}</div>
        <div><strong>Thời gian:</strong> {escape(paid_at)}</div>
        <div><strong>Phương thức:</strong> {escape(method)}</div>
        <div><strong>Mã giao dịch:</strong> {escape(txn_id)}</div>
      </div>
      <table style="width:100%;border-collapse:collapse;margin-top:16px;font-size:13.5px;">
        <thead>
          <tr style="background:#F1F5F9;">
            <th style="padding:8px 6px;text-align:left;">Sản phẩm</th>
            <th style="padding:8px 6px;text-align:right;">SL</th>
            <th style="padding:8px 6px;text-align:right;">Đơn giá</th>
            <th style="padding:8px 6px;text-align:right;">Thành tiền</th>
          </tr>
        </thead>
        <tbody>
          {''.join(item_rows_html)}
        </tbody>
      </table>
      <div style="margin-top:16px;text-align:right;font-size:13.5px;line-height:1.7;">
        <div>Tạm tính: {escape(subtotal)}</div>
        <div>Giảm giá: -{escape(discount_amount)}</div>
        <div>Phí giao hàng: {escape(shipping_fee)}</div>
        <div style="font-size:16px;font-weight:700;color:#15803D;margin-top:4px;">Tổng thanh toán: {escape(total_amount)}</div>
      </div>
      {loyalty_html}
      <hr style="border:none;border-top:1px solid #E2E8F0;margin:20px 0;" />
      <p style="font-size:12px;color:#64748B;margin-bottom:0;">Đây là email tự động từ hệ thống Fresh Orchard FruitStore. Vui lòng giữ lại hóa đơn để đối chiếu khi cần.</p>
    </div>
    """

    msg = EmailMessage()
    msg["Subject"] = f"[Fresh Orchard] Hóa đơn điện tử đơn hàng {order_code}"
    msg["From"] = f"{settings.SMTP_FROM_NAME} <{settings.SMTP_USER}>"
    msg["To"] = to_email
    msg.set_content("\n".join(plain_lines))
    msg.add_alternative(html_body, subtype="html")

    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        server.send_message(msg)

    logger.info("Đã gửi email hóa đơn đơn %s tới %s.", order_code, to_email)
    return True
