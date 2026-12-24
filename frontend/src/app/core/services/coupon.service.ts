/**
 * Module: core/services/coupon.service.ts
 * Nhiệm vụ: Lớp Data-Access giao tiếp với API Mã khuyến mãi (`/api/v1/coupons`)
 *           thông qua API Gateway:
 *           - CRUD quản trị mã khuyến mãi (PERCENT, FIXED_AMOUNT, FREESHIP, COMBO).
 *           - Lấy danh sách mã khả dụng theo hạng/kênh & voucher sinh nhật cá nhân.
 *           - Xác thực và xem trước mức giảm giá giỏ hàng (`POST /coupons/validate`).
 */

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable, shareReplay } from 'rxjs';
import { AuthService } from './auth.service';
import { environment } from '../../../environments/environment';
import { CustomerTier } from './order.service';

export type CouponDiscountType = 'PERCENT' | 'FIXED_AMOUNT' | 'FREESHIP' | 'COMBO';
export type CouponChannel = 'ALL' | 'POS' | 'ONLINE';
export type CouponSourceType = 'MANUAL' | 'BIRTHDAY_AUTO' | 'TIER_REWARD';
export type CouponRedemptionStatus = 'RESERVED' | 'REDEEMED' | 'RELEASED';

export interface Coupon {
  id: string;
  code: string;
  name: string;
  description?: string | null;
  discount_type: CouponDiscountType;
  discount_value: string;
  max_discount_amount?: string | null;
  min_order_amount: string;
  valid_from: string;
  valid_to: string;
  usage_limit?: number | null;
  used_count: number;
  remaining_uses?: number | null;
  per_user_limit: number;
  eligible_tiers?: string[] | null;
  applicable_product_ids?: string[] | null;
  channel: CouponChannel;
  target_customer_id?: string | null;
  source_type: CouponSourceType;
  is_active: boolean;
  created_by_user_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CouponRedemption {
  id: string;
  coupon_id: string;
  order_id: string;
  customer_id?: string | null;
  coupon_code_snapshot: string;
  discount_amount: string;
  status: CouponRedemptionStatus;
  reserved_at: string;
  redeemed_at?: string | null;
  released_at?: string | null;
  release_reason?: string | null;
}

export interface CouponDetail extends Coupon {
  redemptions: CouponRedemption[];
}

export interface CouponListResponse {
  items: Coupon[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface CouponCreatePayload {
  code: string;
  name: string;
  description?: string | null;
  discount_type: CouponDiscountType;
  discount_value: string;
  max_discount_amount?: string | null;
  min_order_amount: string;
  valid_from: string;
  valid_to: string;
  usage_limit?: number | null;
  per_user_limit: number;
  eligible_tiers?: CustomerTier[] | null;
  applicable_product_ids?: string[] | null;
  channel: CouponChannel;
  target_customer_id?: string | null;
  is_active: boolean;
}

export interface CouponUpdatePayload {
  name?: string;
  description?: string | null;
  discount_value?: string;
  max_discount_amount?: string | null;
  min_order_amount?: string;
  valid_from?: string;
  valid_to?: string;
  usage_limit?: number | null;
  per_user_limit?: number;
  eligible_tiers?: CustomerTier[] | null;
  applicable_product_ids?: string[] | null;
  channel?: CouponChannel;
  is_active?: boolean;
}

export interface CouponValidatePayload {
  code?: string | null;
  channel: 'POS' | 'ONLINE';
  customer_id?: string | null;
  shipping_fee?: string;
  points_to_redeem?: number;
  items: Array<{ product_id: string; quantity: string }>;
}

export interface CouponValidateResponse {
  valid: boolean;
  coupon_id?: string | null;
  coupon_code?: string | null;
  discount_type?: CouponDiscountType | null;
  subtotal: string;
  coupon_discount_amount: string;
  tier_discount_amount: string;
  points_redeemed: number;
  points_discount_amount: string;
  original_shipping_fee: string;
  effective_shipping_fee: string;
  tier_freeship_applied: boolean;
  total_discount_amount: string;
  estimated_total: string;
  estimated_points_earned: number;
  message: string;
}

export interface CouponFilterParams {
  search?: string;
  discount_type?: string;
  channel?: string;
  is_active?: boolean | null;
  source_type?: string;
  page?: number;
  limit?: number;
}

@Injectable({
  providedIn: 'root'
})
export class CouponService {
  private readonly apiUrl = `${environment.apiBaseUrl}/coupons`;
  private readonly publicCache = new Map<string, { ts: number; obs$: Observable<Coupon[]> }>();
  private readonly publicCacheTtlMs = 15_000;

  constructor(private http: HttpClient, private authService: AuthService) {}

  getCoupons(filters: CouponFilterParams = {}): Observable<CouponListResponse> {
    let params = new HttpParams()
      .set('page', String(filters.page ?? 1))
      .set('limit', String(filters.limit ?? 20));
    if (filters.search?.trim()) {
      params = params.set('search', filters.search.trim());
    }
    if (filters.discount_type) {
      params = params.set('discount_type', filters.discount_type);
    }
    if (filters.channel) {
      params = params.set('channel', filters.channel);
    }
    if (filters.is_active !== undefined && filters.is_active !== null) {
      params = params.set('is_active', String(filters.is_active));
    }
    if (filters.source_type) {
      params = params.set('source_type', filters.source_type);
    }
    return this.http.get<CouponListResponse>(this.apiUrl, {
      headers: this.authService.getAuthHeaders(),
      params
    });
  }

  getCouponDetail(couponId: string): Observable<CouponDetail> {
    return this.http.get<CouponDetail>(`${this.apiUrl}/${couponId}`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  getPublicCoupons(
    channel: 'ONLINE' | 'POS' = 'ONLINE',
    discountType?: CouponDiscountType,
    forceRefresh = false
  ): Observable<Coupon[]> {
    const cacheKey = `${channel}:${discountType ?? 'ALL'}`;
    const cached = this.publicCache.get(cacheKey);
    if (!forceRefresh && cached && Date.now() - cached.ts < this.publicCacheTtlMs) {
      return cached.obs$;
    }

    let params = new HttpParams().set('channel', channel);
    if (discountType) {
      params = params.set('discount_type', discountType);
    }
    const obs$ = this.http.get<Coupon[]>(`${this.apiUrl}/public`, { params }).pipe(
      shareReplay({ bufferSize: 1, refCount: false })
    );
    this.publicCache.set(cacheKey, { ts: Date.now(), obs$ });
    return obs$;
  }

  getAvailableCoupons(channel: 'ONLINE' | 'POS' = 'ONLINE', customerId?: string | null): Observable<Coupon[]> {
    let params = new HttpParams().set('channel', channel);
    if (customerId) {
      params = params.set('customer_id', customerId);
    }
    return this.http.get<Coupon[]>(`${this.apiUrl}/available`, {
      headers: this.authService.getAuthHeaders(),
      params
    });
  }

  validateCoupon(payload: CouponValidatePayload): Observable<CouponValidateResponse> {
    return this.http.post<CouponValidateResponse>(`${this.apiUrl}/validate`, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  createCoupon(payload: CouponCreatePayload): Observable<Coupon> {
    return this.http.post<Coupon>(this.apiUrl, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  updateCoupon(couponId: string, payload: CouponUpdatePayload): Observable<Coupon> {
    return this.http.patch<Coupon>(`${this.apiUrl}/${couponId}`, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  deleteCoupon(couponId: string): Observable<{ action: string; message: string }> {
    return this.http.delete<{ action: string; message: string }>(`${this.apiUrl}/${couponId}`, {
      headers: this.authService.getAuthHeaders()
    });
  }
}
