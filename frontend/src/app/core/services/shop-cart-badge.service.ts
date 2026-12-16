/**
 * Module: core/services/shop-cart-badge.service.ts
 * Nhiệm vụ: Đồng bộ số lượng mặt hàng trong giỏ và sự kiện mở trang Giỏ hàng
 *           giữa `StorefrontLayoutComponent` (icon trên header) và `ShopComponent`.
 */

import { Injectable, signal } from '@angular/core';
import { Subject } from 'rxjs';

@Injectable({
  providedIn: 'root'
})
export class ShopCartBadgeService {
  readonly itemCount = signal<number>(0);
  readonly activeOrderCode = signal<string | null>(null);
  private readonly openCheckoutSubject = new Subject<void>();
  readonly openCheckout$ = this.openCheckoutSubject.asObservable();

  /** Cập nhật số lượng mặt hàng hiển thị trên badge icon giỏ hàng ở header */
  setItemCount(count: number): void {
    this.itemCount.set(Math.max(0, count));
  }

  /** Cập nhật mã đơn đang chờ thanh toán (nếu có) */
  setActiveOrderCode(orderCode: string | null): void {
    this.activeOrderCode.set(orderCode);
  }

  /** Phát tín hiệu mở giao diện Giỏ hàng & Thanh toán */
  requestOpenCheckout(): void {
    this.openCheckoutSubject.next();
  }
}
