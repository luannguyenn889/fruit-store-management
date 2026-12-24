/**
 * Module: core/services/order-limit.service.ts
 * Nhiệm vụ: Đọc & cập nhật cấu hình giới hạn đơn hàng (`GET/PUT /api/v1/orders/limits`).
 */

import { Injectable } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AuthService } from './auth.service';
import { CustomerTier } from './order.service';

export interface OrderLimitSettings {
  online_max_amount: string;
  online_vip_max_amount: string;
  vip_tiers: CustomerTier[];
  pos_max_amount: string;
  max_line_items: number;
  online_max_weight_kg: string;
  max_pending_orders_per_customer: number;
  updated_by_user_id?: string | null;
  updated_at?: string;
}

export interface OrderLimitSettingsUpdate {
  online_max_amount: string;
  online_vip_max_amount: string;
  vip_tiers: CustomerTier[];
  pos_max_amount: string;
  max_line_items: number;
  online_max_weight_kg: string;
  max_pending_orders_per_customer: number;
}

@Injectable({
  providedIn: 'root'
})
export class OrderLimitService {
  private readonly apiUrl = `${environment.apiBaseUrl}/orders/limits`;

  constructor(
    private http: HttpClient,
    private authService: AuthService
  ) {}

  getLimits(): Observable<OrderLimitSettings> {
    return this.http.get<OrderLimitSettings>(this.apiUrl, {
      headers: this.authService.getAuthHeaders()
    });
  }

  updateLimits(payload: OrderLimitSettingsUpdate): Observable<OrderLimitSettings> {
    return this.http.put<OrderLimitSettings>(this.apiUrl, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }
}
