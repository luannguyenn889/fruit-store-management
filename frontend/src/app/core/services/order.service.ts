/**
 * Module: core/services/order.service.ts
 * Nhiệm vụ: Lớp Data-Access giao tiếp với Order Service (:8004) thông qua API Gateway
 *           (`${environment.apiBaseUrl}/orders`).
 *           Hỗ trợ tra cứu/tạo khách hàng, tạo đơn POS (kèm Idempotency-Key),
 *           lọc/phân trang đơn hàng, xem chi tiết, lịch sử trạng thái, chuyển trạng thái và hủy đơn.
 */

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { AuthService } from './auth.service';
import { environment } from '../../../environments/environment';

export type OrderChannel = 'POS' | 'ONLINE';
export type OrderStatus =
  | 'PENDING_PAYMENT'
  | 'PAID'
  | 'PROCESSING'
  | 'SHIPPING'
  | 'COMPLETED'
  | 'CANCELLED'
  | 'EXPIRED';
export type OrderPaymentStatus = 'UNPAID' | 'PAID' | 'FAILED' | 'REFUNDED';

export type CustomerTier = 'STANDARD' | 'SILVER' | 'GOLD' | 'VIP';

export interface Customer {
  id: string;
  user_id?: string | null;
  full_name: string;
  phone?: string | null;
  email?: string | null;
  is_loyalty_member?: boolean;
  loyalty_enrolled_at?: string | null;
  tier?: CustomerTier | string;
  total_spent_12m?: string;
  date_of_birth?: string | null;
  tier_updated_at?: string | null;
  tier_expires_at?: string | null;
  loyalty_points: number;
  created_at: string;
  updated_at: string;
}

export interface CustomerCreatePayload {
  full_name: string;
  phone?: string;
  email?: string;
  date_of_birth?: string | null;
  is_loyalty_member?: boolean;
}

export interface CustomerUpdatePayload {
  full_name?: string;
  phone?: string | null;
  email?: string | null;
  date_of_birth?: string | null;
  is_loyalty_member?: boolean;
}

export interface CustomerListResponse {
  items: Customer[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface OrderItem {
  id: string;
  order_id: string;
  product_id: string;
  product_sku_snapshot: string;
  product_name_snapshot: string;
  unit_snapshot: string;
  quantity: string;
  unit_price_snapshot: string;
  line_total: string;
}

export interface OrderStatusHistory {
  id: string;
  order_id: string;
  old_status?: string | null;
  new_status: string;
  note?: string | null;
  changed_by_user_id?: string | null;
  changed_at: string;
}

export interface LatePaymentInfo {
  case_id: string;
  resolution: 'RESTORED' | 'REFUND_REQUIRED' | 'REFUNDED' | 'MANUAL_RESOLVED' | string;
  status: 'OPEN' | 'RESOLVED' | string;
  details?: Record<string, unknown> | null;
}

export interface ReconciliationCase {
  id: string;
  order_id: string;
  order_code?: string | null;
  payment_id: string;
  amount: string;
  method: string;
  provider_transaction_id?: string | null;
  case_type: string;
  order_status_at_receipt: string;
  resolution: string;
  status: 'OPEN' | 'RESOLVED' | string;
  details?: Record<string, unknown> | null;
  created_at: string;
  resolved_at?: string | null;
  resolved_by_user_id?: string | null;
  resolution_note?: string | null;
}

export interface ReconciliationCaseListResponse {
  items: ReconciliationCase[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface ReorderPreviewItem {
  product_id: string;
  product_sku: string;
  product_name: string;
  unit: string;
  quantity: string;
  old_price: string;
  current_price?: string | null;
  price_changed: boolean;
  available_qty: string;
  can_add: boolean;
  reason?: string | null;
}

export interface ReorderPreviewResponse {
  order_id: string;
  order_code: string;
  items: ReorderPreviewItem[];
  addable_count: number;
  unavailable_count: number;
}

export interface Order {
  id: string;
  order_code: string;
  customer_id?: string | null;
  customer_name?: string | null;
  customer_phone?: string | null;
  channel: OrderChannel | string;
  status: OrderStatus | string;
  payment_status: OrderPaymentStatus | string;
  subtotal: string;
  discount_amount: string;
  coupon_id?: string | null;
  coupon_code_snapshot?: string | null;
  coupon_discount_amount?: string;
  tier_discount_amount?: string;
  points_redeemed?: number;
  points_discount_amount?: string;
  points_earned?: number;
  shipping_fee: string;
  total_amount: string;
  shipping_address_snapshot?: string | null;
  note?: string | null;
  idempotency_key: string;
  created_by_staff_id?: string | null;
  created_at: string;
  updated_at: string;
  payment_deadline_at?: string | null;
  payment_grace_until?: string | null;
  late_payment?: LatePaymentInfo | null;
  items?: OrderItem[];
  status_history?: OrderStatusHistory[];
}

export interface OrderListResponse {
  items: Order[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface OrderItemCreatePayload {
  product_id: string;
  quantity: string;
}

export interface PosOrderCreatePayload {
  customer_id?: string | null;
  channel?: OrderChannel;
  discount_amount?: string;
  coupon_code?: string | null;
  points_to_redeem?: number;
  enroll_loyalty?: boolean;
  note?: string;
  idempotency_key: string;
  items: OrderItemCreatePayload[];
}

export interface OnlineOrderCreatePayload {
  shipping_fee?: string;
  shipping_address_snapshot?: string | null;
  coupon_code?: string | null;
  points_to_redeem?: number;
  enroll_loyalty?: boolean;
  note?: string;
  items: OrderItemCreatePayload[];
}

export interface OrderFilterParams {
  channel?: string;
  status?: string;
  from_date?: string;
  to_date?: string;
  q?: string;
  page?: number;
  limit?: number;
}

export interface OrderStatusUpdatePayload {
  status: OrderStatus;
  note: string;
}

export interface OrderCancelPayload {
  reason: string;
}

@Injectable({
  providedIn: 'root'
})
export class OrderService {
  private readonly apiUrl = `${environment.apiBaseUrl}/orders`;
  private readonly customersUrl = `${environment.apiBaseUrl}/customers`;

  constructor(private http: HttpClient, private authService: AuthService) {}

  // ===========================================================================
  // KHÁCH HÀNG (CUSTOMERS - FR-D04)
  // ===========================================================================
  searchCustomers(
    search = '',
    page = 1,
    limit = 20,
    tier?: string,
    isLoyaltyMember?: boolean | null
  ): Observable<CustomerListResponse> {
    let params = new HttpParams()
      .set('page', String(page))
      .set('limit', String(limit));
    if (search.trim()) {
      params = params.set('search', search.trim());
    }
    if (tier) {
      params = params.set('tier', tier);
    }
    if (isLoyaltyMember !== undefined && isLoyaltyMember !== null) {
      params = params.set('is_loyalty_member', String(isLoyaltyMember));
    }
    return this.http.get<CustomerListResponse>(this.customersUrl, {
      headers: this.authService.getAuthHeaders(),
      params
    });
  }

  createCustomer(payload: CustomerCreatePayload): Observable<Customer> {
    return this.http.post<Customer>(this.customersUrl, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  updateCustomer(customerId: string, payload: CustomerUpdatePayload): Observable<Customer> {
    return this.http.patch<Customer>(`${this.customersUrl}/${customerId}`, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  // ===========================================================================
  // ĐƠN HÀNG (ORDERS - FR-D01..D11)
  // ===========================================================================
  createPosOrder(
    payload: PosOrderCreatePayload,
    idempotencyKey: string
  ): Observable<Order> {
    const headers = this.authService
      .getAuthHeaders()
      .set('Idempotency-Key', idempotencyKey);

    return this.http.post<Order>(
      this.apiUrl,
      { ...payload, channel: payload.channel ?? 'POS', idempotency_key: idempotencyKey },
      { headers }
    );
  }

  createOnlineOrder(
    payload: OnlineOrderCreatePayload,
    idempotencyKey: string
  ): Observable<Order> {
    const headers = this.authService
      .getAuthHeaders()
      .set('Idempotency-Key', idempotencyKey);

    return this.http.post<Order>(
      this.apiUrl,
      {
        ...payload,
        channel: 'ONLINE',
        idempotency_key: idempotencyKey
      },
      { headers }
    );
  }

  getOrders(filters: OrderFilterParams = {}): Observable<OrderListResponse> {
    let params = new HttpParams()
      .set('page', String(filters.page ?? 1))
      .set('limit', String(filters.limit ?? 20));

    if (filters.channel) {
      params = params.set('channel', filters.channel);
    }
    if (filters.status) {
      params = params.set('status', filters.status);
    }
    if (filters.from_date) {
      params = params.set('from_date', filters.from_date);
    }
    if (filters.to_date) {
      params = params.set('to_date', filters.to_date);
    }
    if (filters.q && filters.q.trim()) {
      params = params.set('search', filters.q.trim());
    }

    return this.http.get<OrderListResponse>(this.apiUrl, {
      headers: this.authService.getAuthHeaders(),
      params
    });
  }

  getOrderById(orderId: string): Observable<Order> {
    return this.http.get<Order>(`${this.apiUrl}/${orderId}`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  getOrderHistory(orderId: string): Observable<OrderStatusHistory[]> {
    return this.http.get<OrderStatusHistory[]>(`${this.apiUrl}/${orderId}/history`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  updateOrderStatus(
    orderId: string,
    payload: OrderStatusUpdatePayload
  ): Observable<Order> {
    return this.http.patch<Order>(`${this.apiUrl}/${orderId}/status`, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  cancelOrder(orderId: string, payload: OrderCancelPayload): Observable<Order> {
    return this.http.post<Order>(`${this.apiUrl}/${orderId}/cancel`, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  getReorderPreview(orderId: string): Observable<ReorderPreviewResponse> {
    return this.http.get<ReorderPreviewResponse>(`${this.apiUrl}/${orderId}/reorder-preview`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  listReconciliationCases(filters: {
    status?: string;
    resolution?: string;
    page?: number;
    limit?: number;
  } = {}): Observable<ReconciliationCaseListResponse> {
    let params = new HttpParams()
      .set('page', String(filters.page ?? 1))
      .set('limit', String(filters.limit ?? 20));
    if (filters.status) params = params.set('status', filters.status);
    if (filters.resolution) params = params.set('resolution', filters.resolution);
    return this.http.get<ReconciliationCaseListResponse>(
      `${this.apiUrl}/reconciliation-cases`,
      { headers: this.authService.getAuthHeaders(), params }
    );
  }

  resolveReconciliationCase(caseId: string, note: string): Observable<ReconciliationCase> {
    return this.http.post<ReconciliationCase>(
      `${this.apiUrl}/reconciliation-cases/${caseId}/resolve`,
      { note },
      { headers: this.authService.getAuthHeaders() }
    );
  }
}
