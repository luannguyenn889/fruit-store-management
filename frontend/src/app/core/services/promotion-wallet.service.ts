/**
 * Module: core/services/promotion-wallet.service.ts
 * Nhiệm vụ: Quản lý Kho Voucher đã lưu (client-side persisted theo user/guest)
 *           và bộ helper phân loại khuyến mãi / đề xuất mã giảm sâu nhất tại Checkout.
 */

import { Injectable, computed, effect, signal } from '@angular/core';
import { AuthService } from './auth.service';
import { Coupon } from './coupon.service';

export interface CouponRecommendation {
  coupon: Coupon;
  estimatedDiscount: number;
  eligible: boolean;
  reason?: string;
  missingAmount?: number;
}

@Injectable({
  providedIn: 'root'
})
export class PromotionWalletService {
  private readonly storagePrefix = 'fruitstore_saved_vouchers_v1';
  private activeOwnerId: string | null | undefined = undefined;
  private readonly savedCodesState = signal<string[]>([]);

  readonly savedCodes = this.savedCodesState.asReadonly();
  readonly savedCount = computed(() => this.savedCodesState().length);

  constructor(private authService: AuthService) {
    effect(() => {
      const userId = this.authService.currentUser()?.id ?? null;
      if (this.activeOwnerId !== userId) {
        this.handleOwnerChange(this.activeOwnerId, userId);
        this.activeOwnerId = userId;
      }
    });
  }

  isSaved(code: string): boolean {
    const normalized = code.trim().toUpperCase();
    return this.savedCodesState().includes(normalized);
  }

  saveCode(code: string): boolean {
    const normalized = code.trim().toUpperCase();
    if (!normalized) return false;
    if (this.savedCodesState().includes(normalized)) return false;
    this.savedCodesState.update(list => [normalized, ...list]);
    this.persist();
    return true;
  }

  unsaveCode(code: string): void {
    const normalized = code.trim().toUpperCase();
    this.savedCodesState.update(list => list.filter(c => c !== normalized));
    this.persist();
  }

  toggleSave(code: string): boolean {
    if (this.isSaved(code)) {
      this.unsaveCode(code);
      return false;
    }
    this.saveCode(code);
    return true;
  }

  // ===========================================================================
  // PHÂN LOẠI KHUYẾN MÃI & TÍNH TOÁN ĐỀ XUẤT MÃ GIẢM SÂU NHẤT
  // ===========================================================================
  daysUntilExpiry(coupon: Coupon): number {
    const end = new Date(coupon.valid_to).getTime();
    if (!Number.isFinite(end)) return 999;
    return Math.max(0, Math.ceil((end - Date.now()) / (24 * 60 * 60 * 1000)));
  }

  isExpiringSoon(coupon: Coupon, withinDays = 7): boolean {
    const end = new Date(coupon.valid_to).getTime();
    if (!Number.isFinite(end)) return false;
    const diffMs = end - Date.now();
    return diffMs >= 0 && diffMs <= withinDays * 24 * 60 * 60 * 1000;
  }

  isFlashSale(coupon: Coupon): boolean {
    if (this.isVipOrPersonal(coupon) || this.isComboClearance(coupon)) {
      return false;
    }
    const text = `${coupon.code} ${coupon.name} ${coupon.description || ''}`.toLowerCase();
    if (text.includes('flash') || text.includes('mùa') || text.includes('sale') || text.includes('sốc')) {
      return true;
    }
    if (coupon.discount_type === 'PERCENT' && Number(coupon.discount_value) >= 15) {
      return true;
    }
    return this.isExpiringSoon(coupon, 3);
  }

  isComboClearance(coupon: Coupon): boolean {
    const text = `${coupon.code} ${coupon.name} ${coupon.description || ''}`.toLowerCase();
    return (
      coupon.discount_type === 'COMBO' ||
      text.includes('combo') ||
      text.includes('cận date') ||
      text.includes('xả hàng') ||
      text.includes('xả kho')
    );
  }

  isVipOrPersonal(coupon: Coupon): boolean {
    return (
      !!coupon.target_customer_id ||
      coupon.source_type === 'BIRTHDAY_AUTO' ||
      coupon.source_type === 'TIER_REWARD' ||
      !!(coupon.eligible_tiers && coupon.eligible_tiers.length > 0)
    );
  }

  formatDiscountLabel(coupon: Coupon): string {
    const value = Number(coupon.discount_value);
    if (coupon.discount_type === 'PERCENT') {
      const base = `Giảm ${Number.isFinite(value) ? value : coupon.discount_value}%`;
      return coupon.max_discount_amount
        ? `${base} (tối đa ${this.formatVnd(coupon.max_discount_amount)})`
        : base;
    }
    if (coupon.discount_type === 'FREESHIP') {
      return value > 0 ? `Freeship tối đa ${this.formatVnd(value)}` : 'Miễn phí giao hàng';
    }
    if (coupon.discount_type === 'COMBO') {
      return `Combo giảm ${this.formatVnd(value)}`;
    }
    return `Giảm ${this.formatVnd(value)}`;
  }

  formatVnd(value: string | number): string {
    const amount = Number(value);
    return Number.isFinite(amount) ? `${Math.round(amount).toLocaleString('vi-VN')} đ` : '—';
  }

  evaluateCouponForSubtotal(
    coupon: Coupon,
    subtotal: number,
    cartProductIds: Set<string>,
    shippingFee = 0,
    customerTier?: string | null,
    isLoyaltyMember = false
  ): CouponRecommendation {
    const minOrder = Number(coupon.min_order_amount || 0);
    const now = Date.now();
    const start = new Date(coupon.valid_from).getTime();
    const end = new Date(coupon.valid_to).getTime();

    if (!coupon.is_active) {
      return { coupon, estimatedDiscount: 0, eligible: false, reason: 'Mã đã tạm ngưng' };
    }
    if (Number.isFinite(start) && now < start) {
      return { coupon, estimatedDiscount: 0, eligible: false, reason: 'Chưa đến thời gian áp dụng' };
    }
    if (Number.isFinite(end) && now > end) {
      return { coupon, estimatedDiscount: 0, eligible: false, reason: 'Mã đã hết hạn' };
    }
    if (coupon.usage_limit != null && coupon.remaining_uses != null && coupon.remaining_uses <= 0) {
      return { coupon, estimatedDiscount: 0, eligible: false, reason: 'Đã hết lượt sử dụng' };
    }
    if (coupon.eligible_tiers && coupon.eligible_tiers.length > 0) {
      const upperAllowed = coupon.eligible_tiers.map(t => t.toUpperCase());
      if (!isLoyaltyMember || !customerTier || !upperAllowed.includes(customerTier.toUpperCase())) {
        return {
          coupon,
          estimatedDiscount: 0,
          eligible: false,
          reason: `Dành cho hạng ${upperAllowed.join('/')}`
        };
      }
    }
    if (subtotal < minOrder) {
      const missingAmount = Math.max(0, Math.ceil(minOrder - subtotal));
      return {
        coupon,
        estimatedDiscount: 0,
        eligible: false,
        missingAmount,
        reason: `Mua thêm ${this.formatVnd(missingAmount)}`
      };
    }

    const applicableIds = coupon.applicable_product_ids ?? [];
    if (coupon.discount_type === 'COMBO' && applicableIds.length > 1) {
      const hasAll = applicableIds.every(pid => cartProductIds.has(pid));
      if (!hasAll) {
        return {
          coupon,
          estimatedDiscount: 0,
          eligible: false,
          reason: 'Chưa đủ sản phẩm trong gói combo'
        };
      }
    } else if (applicableIds.length > 0) {
      const hasAny = applicableIds.some(pid => cartProductIds.has(pid));
      if (!hasAny) {
        return {
          coupon,
          estimatedDiscount: 0,
          eligible: false,
          reason: 'Không có sản phẩm áp dụng trong giỏ'
        };
      }
    }

    const value = Number(coupon.discount_value || 0);
    const cap = coupon.max_discount_amount != null ? Number(coupon.max_discount_amount) : null;
    let discount = 0;

    if (coupon.discount_type === 'PERCENT') {
      discount = (subtotal * value) / 100;
      if (cap != null) discount = Math.min(discount, cap);
      discount = Math.min(discount, subtotal);
    } else if (coupon.discount_type === 'FREESHIP') {
      if (shippingFee <= 0) {
        discount = 0;
      } else {
        discount = value > 0 ? Math.min(shippingFee, value) : shippingFee;
        if (cap != null) discount = Math.min(discount, cap);
      }
    } else {
      discount = Math.min(value, subtotal);
      if (cap != null) discount = Math.min(discount, cap);
    }

    return {
      coupon,
      estimatedDiscount: Math.max(0, Math.round(discount)),
      eligible: true
    };
  }

  rankCouponsForCart(
    coupons: Coupon[],
    subtotal: number,
    cartProductIds: Set<string>,
    shippingFee = 0,
    customerTier?: string | null,
    isLoyaltyMember = false
  ): CouponRecommendation[] {
    const evaluated = coupons.map(coupon =>
      this.evaluateCouponForSubtotal(
        coupon,
        subtotal,
        cartProductIds,
        shippingFee,
        customerTier,
        isLoyaltyMember
      )
    );

    return evaluated.sort((a, b) => {
      if (a.eligible !== b.eligible) return a.eligible ? -1 : 1;
      if (a.estimatedDiscount !== b.estimatedDiscount) return b.estimatedDiscount - a.estimatedDiscount;
      const aSaved = this.isSaved(a.coupon.code) ? 1 : 0;
      const bSaved = this.isSaved(b.coupon.code) ? 1 : 0;
      if (aSaved !== bSaved) return bSaved - aSaved;
      return (a.missingAmount ?? 999999999) - (b.missingAmount ?? 999999999);
    });
  }

  private getStorageKey(ownerId: string | null): string {
    return `${this.storagePrefix}_${ownerId ?? 'guest'}`;
  }

  private handleOwnerChange(previousOwnerId: string | null | undefined, nextOwnerId: string | null): void {
    const nextList = this.readFromStorage(this.getStorageKey(nextOwnerId));
    if (previousOwnerId === null && nextOwnerId !== null) {
      const guestList = this.readFromStorage(this.getStorageKey(null));
      if (guestList.length > 0) {
        const merged = Array.from(new Set([...guestList, ...nextList]));
        this.savedCodesState.set(merged);
        localStorage.removeItem(this.getStorageKey(null));
        this.persistFor(nextOwnerId);
        return;
      }
    }
    this.savedCodesState.set(nextList);
  }

  private readFromStorage(key: string): string[] {
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      return Array.from(
        new Set(parsed.filter((v): v is string => typeof v === 'string' && v.trim().length > 0).map(v => v.trim().toUpperCase()))
      );
    } catch {
      return [];
    }
  }

  private persist(): void {
    const ownerId = this.authService.currentUser()?.id ?? null;
    this.persistFor(ownerId);
  }

  private persistFor(ownerId: string | null): void {
    try {
      localStorage.setItem(this.getStorageKey(ownerId), JSON.stringify(this.savedCodesState()));
    } catch {
      // Bỏ qua nếu trình duyệt chặn localStorage
    }
  }
}
