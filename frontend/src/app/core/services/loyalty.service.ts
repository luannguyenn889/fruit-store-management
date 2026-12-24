/**
 * Module: core/services/loyalty.service.ts
 * Nhiệm vụ: Lớp Data-Access giao tiếp với API Khách hàng thân thiết, phân hạng VIP,
 *           sổ cái điểm và tác vụ tri ân (`/api/v1/loyalty` và `/api/v1/customers/:id/loyalty`).
 */

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { AuthService } from './auth.service';
import { environment } from '../../../environments/environment';
import { CustomerTier } from './order.service';

export type LoyaltyEntryType = 'EARN' | 'REDEEM' | 'BONUS' | 'EXPIRE' | 'REFUND_CLAWBACK';

export interface TierBenefit {
  tier: CustomerTier;
  display_name: string;
  min_spent_12m: string;
  point_multiplier: string;
  tier_discount_percent: string;
  freeship_min_order?: string | null;
  always_freeship: boolean;
  can_preorder_seasonal: boolean;
  birthday_discount_percent: string;
  birthday_max_discount: string;
  perks_summary: string[];
}

export interface LoyaltyTiersConfig {
  vnd_per_point: number;
  point_value_vnd: number;
  max_redeem_percent: number;
  point_ttl_days: number;
  tier_window_days: number;
  tier_retention_days: number;
  birthday_advance_min_days: number;
  birthday_advance_max_days: number;
  tiers: TierBenefit[];
}

export interface CustomerLoyaltySummary {
  customer_id: string;
  full_name: string;
  phone?: string | null;
  date_of_birth?: string | null;
  is_loyalty_member: boolean;
  loyalty_enrolled_at?: string | null;
  tier: CustomerTier;
  tier_display_name: string;
  loyalty_points: number;
  points_value_vnd: string;
  total_spent_12m: string;
  tier_updated_at?: string | null;
  tier_expires_at?: string | null;
  is_tier_protected: boolean;
  next_tier?: CustomerTier | null;
  next_tier_display_name?: string | null;
  amount_to_next_tier: string;
  progress_percent: number;
  benefits: TierBenefit;
}

export interface LoyaltyLedgerEntry {
  id: string;
  customer_id: string;
  order_id?: string | null;
  entry_type: LoyaltyEntryType;
  points_delta: number;
  remaining_points?: number | null;
  balance_after: number;
  idempotency_key: string;
  expires_at?: string | null;
  note?: string | null;
  created_by_user_id?: string | null;
  created_at: string;
}

export interface LoyaltyLedgerListResponse {
  items: LoyaltyLedgerEntry[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface LoyaltyAdjustPayload {
  entry_type: 'BONUS' | 'REDEEM' | 'EXPIRE';
  points: number;
  note: string;
  idempotency_key: string;
}

export interface BirthdayVoucherJobResult {
  target_date: string;
  scanned_members: number;
  granted_count: number;
  granted_vouchers: Array<{
    customer_id: string;
    customer_name: string;
    tier: string;
    coupon_id: string;
    coupon_code: string;
    discount_percent: string;
    max_discount_amount: string;
    valid_to: string;
  }>;
}

export interface TierEvaluationJobResult {
  evaluated_count: number;
  upgraded_count: number;
  downgraded_count: number;
  retained_count: number;
}

export interface PointExpiryJobResult {
  affected_customers: number;
  expired_points_total: number;
}

@Injectable({
  providedIn: 'root'
})
export class LoyaltyService {
  private readonly loyaltyUrl = `${environment.apiBaseUrl}/loyalty`;
  private readonly customersUrl = `${environment.apiBaseUrl}/customers`;

  constructor(private http: HttpClient, private authService: AuthService) {}

  getTiersConfig(): Observable<LoyaltyTiersConfig> {
    return this.http.get<LoyaltyTiersConfig>(`${this.loyaltyUrl}/tiers`);
  }

  getMyLoyalty(): Observable<CustomerLoyaltySummary> {
    return this.http.get<CustomerLoyaltySummary>(`${this.customersUrl}/me/loyalty`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  enrollMe(dateOfBirth?: string | null): Observable<CustomerLoyaltySummary> {
    return this.http.post<CustomerLoyaltySummary>(
      `${this.customersUrl}/me/loyalty/enroll`,
      { date_of_birth: dateOfBirth || null },
      { headers: this.authService.getAuthHeaders() }
    );
  }

  getCustomerLoyalty(customerId: string): Observable<CustomerLoyaltySummary> {
    return this.http.get<CustomerLoyaltySummary>(
      `${this.customersUrl}/${customerId}/loyalty`,
      { headers: this.authService.getAuthHeaders() }
    );
  }

  enrollCustomer(customerId: string, dateOfBirth?: string | null): Observable<CustomerLoyaltySummary> {
    return this.http.post<CustomerLoyaltySummary>(
      `${this.customersUrl}/${customerId}/loyalty/enroll`,
      { date_of_birth: dateOfBirth || null },
      { headers: this.authService.getAuthHeaders() }
    );
  }

  getCustomerLedger(
    customerId: string,
    page = 1,
    limit = 15,
    entryType?: string
  ): Observable<LoyaltyLedgerListResponse> {
    let params = new HttpParams()
      .set('page', String(page))
      .set('limit', String(limit));
    if (entryType) {
      params = params.set('entry_type', entryType);
    }
    return this.http.get<LoyaltyLedgerListResponse>(
      `${this.customersUrl}/${customerId}/loyalty/ledger`,
      {
        headers: this.authService.getAuthHeaders(),
        params
      }
    );
  }

  adjustPoints(customerId: string, payload: LoyaltyAdjustPayload): Observable<LoyaltyLedgerEntry> {
    return this.http.post<LoyaltyLedgerEntry>(
      `${this.customersUrl}/${customerId}/loyalty/adjust`,
      payload,
      { headers: this.authService.getAuthHeaders() }
    );
  }

  runBirthdayVouchersJob(targetDate?: string): Observable<BirthdayVoucherJobResult> {
    let params = new HttpParams();
    if (targetDate) {
      params = params.set('target_date', targetDate);
    }
    return this.http.post<BirthdayVoucherJobResult>(
      `${this.loyaltyUrl}/jobs/birthday-vouchers`,
      {},
      { headers: this.authService.getAuthHeaders(), params }
    );
  }

  runEvaluateTiersJob(): Observable<TierEvaluationJobResult> {
    return this.http.post<TierEvaluationJobResult>(
      `${this.loyaltyUrl}/jobs/evaluate-tiers`,
      {},
      { headers: this.authService.getAuthHeaders() }
    );
  }

  runExpirePointsJob(): Observable<PointExpiryJobResult> {
    return this.http.post<PointExpiryJobResult>(
      `${this.loyaltyUrl}/jobs/expire-points`,
      {},
      { headers: this.authService.getAuthHeaders() }
    );
  }
}
