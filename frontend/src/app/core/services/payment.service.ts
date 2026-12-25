/**
 * Module: core/services/payment.service.ts
 * Nhiệm vụ: Lớp Data-Access giao tiếp với Payment Service (:8005) thông qua API Gateway
 *           (`${environment.apiBaseUrl}/payments`).
 *           Hỗ trợ tạo giao dịch thanh toán (Idempotency-Key), Short Polling trạng thái QR,
 *           xác nhận thu tiền, mô phỏng callback, xem nhật ký sự kiện và hoàn tiền (Refund).
 */

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { AuthService } from './auth.service';
import { environment } from '../../../environments/environment';

export type PaymentMethod = 'CASH' | 'BANK_QR' | 'VNPAY_MOCK' | 'MOMO_MOCK';
export type PaymentStatus = 'PENDING' | 'SUCCEEDED' | 'FAILED' | 'REFUNDED';
export type RefundStatus = 'PENDING' | 'SUCCEEDED' | 'FAILED';

export interface PaymentEvent {
  id: string;
  payment_id: string;
  event_type: string;
  provider_event_id?: string | null;
  raw_payload?: Record<string, unknown> | null;
  created_at: string;
}

export interface RefundRecord {
  id: string;
  payment_id: string;
  amount: string;
  status: RefundStatus | string;
  idempotency_key: string;
  reason: string;
  requested_by_user_id?: string | null;
  refunded_at?: string | null;
  created_at: string;
}

export interface Payment {
  id: string;
  order_id: string;
  order_code: string;
  amount: string;
  method: PaymentMethod | string;
  status: PaymentStatus | string;
  idempotency_key: string;
  provider_transaction_id?: string | null;
  qr_url?: string | null;
  qr_content?: string | null;
  paid_at?: string | null;
  created_at: string;
  updated_at: string;
  events?: PaymentEvent[];
  refunds?: RefundRecord[];
}

export interface PaymentListResponse {
  items: Payment[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface PaymentCreatePayload {
  order_id: string;
  order_code?: string;
  amount?: string;
  method: PaymentMethod;
  idempotency_key: string;
}

export interface PaymentCallbackPayload {
  payment_id?: string;
  order_id?: string;
  provider_transaction_id: string;
  status: 'SUCCEEDED' | 'FAILED';
  provider_event_id?: string;
}

export interface RefundAdminItem extends RefundRecord {
  order_id: string;
  order_code: string;
  payment_method: string;
  payment_status: string;
}

export interface RefundListResponse {
  items: RefundAdminItem[];
  total: number;
  page: number;
  limit: number;
  pages: number;
}

export interface RefundCompletePayload {
  bank_reference?: string;
  note?: string;
}

export interface RefundCreatePayload {
  amount: string;
  reason: string;
  idempotency_key: string;
}

export interface PaymentFilterParams {
  status?: string;
  method?: string;
  order_id?: string;
  q?: string;
  page?: number;
  limit?: number;
}

@Injectable({
  providedIn: 'root'
})
export class PaymentService {
  private readonly apiUrl = `${environment.apiBaseUrl}/payments`;

  constructor(private http: HttpClient, private authService: AuthService) {}

  getPayments(filters: PaymentFilterParams = {}): Observable<PaymentListResponse> {
    let params = new HttpParams()
      .set('page', String(filters.page ?? 1))
      .set('limit', String(filters.limit ?? 20));

    if (filters.status) {
      params = params.set('status', filters.status);
    }
    if (filters.method) {
      params = params.set('method', filters.method);
    }
    if (filters.order_id) {
      params = params.set('order_id', filters.order_id);
    }
    if (filters.q && filters.q.trim()) {
      params = params.set('q', filters.q.trim());
    }

    return this.http.get<PaymentListResponse>(this.apiUrl, {
      headers: this.authService.getAuthHeaders(),
      params
    });
  }

  getPaymentById(paymentId: string): Observable<Payment> {
    return this.http.get<Payment>(`${this.apiUrl}/${paymentId}`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  getPaymentEvents(paymentId: string): Observable<PaymentEvent[]> {
    return this.http.get<PaymentEvent[]>(`${this.apiUrl}/${paymentId}/events`, {
      headers: this.authService.getAuthHeaders()
    });
  }

  createPayment(
    payload: PaymentCreatePayload,
    idempotencyKey: string
  ): Observable<Payment> {
    const headers = this.authService
      .getAuthHeaders()
      .set('Idempotency-Key', idempotencyKey);

    return this.http.post<Payment>(
      this.apiUrl,
      { ...payload, idempotency_key: idempotencyKey },
      { headers }
    );
  }

  confirmPayment(paymentId: string): Observable<Payment> {
    return this.http.post<Payment>(
      `${this.apiUrl}/${paymentId}/confirm`,
      {},
      { headers: this.authService.getAuthHeaders() }
    );
  }

  simulateCallback(payload: PaymentCallbackPayload): Observable<Payment> {
    return this.http.post<Payment>(`${this.apiUrl}/callback`, payload, {
      headers: this.authService.getAuthHeaders()
    });
  }

  refundPayment(
    paymentId: string,
    payload: RefundCreatePayload,
    idempotencyKey: string
  ): Observable<RefundRecord> {
    const headers = this.authService
      .getAuthHeaders()
      .set('Idempotency-Key', idempotencyKey);

    return this.http.post<RefundRecord>(
      `${this.apiUrl}/${paymentId}/refund`,
      { ...payload, idempotency_key: idempotencyKey },
      { headers }
    );
  }

  listRefunds(filters: {
    status?: string;
    page?: number;
    limit?: number;
  } = {}): Observable<RefundListResponse> {
    let params = new HttpParams()
      .set('page', String(filters.page ?? 1))
      .set('limit', String(filters.limit ?? 20));
    if (filters.status) params = params.set('status', filters.status);
    return this.http.get<RefundListResponse>(`${this.apiUrl}/refunds`, {
      headers: this.authService.getAuthHeaders(),
      params
    });
  }

  completePendingRefund(
    refundId: string,
    payload: RefundCompletePayload = {}
  ): Observable<RefundRecord> {
    return this.http.post<RefundRecord>(
      `${this.apiUrl}/refunds/${refundId}/complete`,
      payload,
      { headers: this.authService.getAuthHeaders() }
    );
  }
}
