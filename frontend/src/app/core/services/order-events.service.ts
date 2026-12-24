/**
 * Module: core/services/order-events.service.ts
 * Nhiệm vụ: Đăng ký luồng SSE `GET /api/v1/orders/{orderId}/events` qua `fetch()` +
 *           `ReadableStream` (tự làm mới Bearer JWT khi sắp hết hạn), tự reconnect
 *           khi rớt mạng và fallback polling `GET /orders/{orderId}` mỗi 5s nếu SSE lỗi liên tục.
 */

import { Injectable, inject } from '@angular/core';
import { Observable, firstValueFrom } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AuthService } from './auth.service';
import { OrderService } from './order.service';

export type OrderStreamEventType =
  | 'snapshot'
  | 'order_paid'
  | 'order_failed'
  | 'order_closed'
  | 'order_updated';

export interface OrderStreamEvent {
  type: OrderStreamEventType;
  order_id: string;
  order_code?: string;
  status?: string;
  payment_status?: string;
  total_amount?: string;
  points_earned?: number;
  payment_id?: string;
  method?: string;
}

const TERMINAL_EVENT_TYPES = new Set<string>(['order_paid', 'order_failed', 'order_closed']);
const MAX_SSE_RETRIES = 5;
const FALLBACK_POLL_MS = 5000;

@Injectable({
  providedIn: 'root'
})
export class OrderEventsService {
  private readonly authService = inject(AuthService);
  private readonly orderService = inject(OrderService);
  private readonly ordersBaseUrl = `${environment.apiBaseUrl}/orders`;

  watchOrder(orderId: string): Observable<OrderStreamEvent> {
    return new Observable<OrderStreamEvent>(subscriber => {
      const controller = new AbortController();
      let closed = false;
      let pollTimer: ReturnType<typeof setTimeout> | null = null;

      const clearPollTimer = () => {
        if (pollTimer !== null) {
          clearTimeout(pollTimer);
          pollTimer = null;
        }
      };

      const stopAll = () => {
        closed = true;
        clearPollTimer();
        controller.abort();
      };

      const runFallbackPolling = () => {
        if (closed) return;
        this.orderService.getOrderById(orderId).subscribe({
          next: order => {
            if (closed) return;
            const isPaid = order.payment_status === 'PAID' || order.status === 'PAID';
            const isClosed =
              order.status === 'CANCELLED' ||
              order.status === 'EXPIRED' ||
              order.payment_status === 'FAILED';
            if (isPaid) {
              subscriber.next({
                type: 'order_paid',
                order_id: order.id,
                order_code: order.order_code,
                status: order.status,
                payment_status: order.payment_status,
                total_amount: order.total_amount,
                points_earned: order.points_earned ?? 0
              });
              subscriber.complete();
              stopAll();
              return;
            }
            if (isClosed) {
              subscriber.next({
                type: order.payment_status === 'FAILED' ? 'order_failed' : 'order_closed',
                order_id: order.id,
                order_code: order.order_code,
                status: order.status,
                payment_status: order.payment_status
              });
              subscriber.complete();
              stopAll();
              return;
            }
            pollTimer = setTimeout(runFallbackPolling, FALLBACK_POLL_MS);
          },
          error: () => {
            if (!closed) {
              pollTimer = setTimeout(runFallbackPolling, FALLBACK_POLL_MS);
            }
          }
        });
      };

      const connectStream = async (attempt: number): Promise<void> => {
        if (closed) return;
        const token = await this.getValidAccessToken();
        if (!token) {
          runFallbackPolling();
          return;
        }

        try {
          const response = await fetch(`${this.ordersBaseUrl}/${orderId}/events`, {
            method: 'GET',
            headers: {
              Accept: 'text/event-stream',
              Authorization: `Bearer ${token}`
            },
            signal: controller.signal
          });

          if (!response.ok || !response.body) {
            if (response.status === 403 || response.status === 404) {
              subscriber.complete();
              return;
            }
            throw new Error(`SSE HTTP ${response.status}`);
          }

          attempt = 0;
          const reader = response.body.getReader();
          const decoder = new TextDecoder('utf-8');
          let buffer = '';

          while (!closed) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            const blocks = buffer.split(/\r?\n\r?\n/);
            buffer = blocks.pop() ?? '';

            for (const block of blocks) {
              const parsed = this.parseSseBlock(block);
              if (!parsed) continue;
              subscriber.next(parsed);
              if (TERMINAL_EVENT_TYPES.has(parsed.type)) {
                subscriber.complete();
                stopAll();
                return;
              }
            }
          }

          if (!closed) {
            throw new Error('SSE stream ended unexpectedly');
          }
        } catch {
          if (closed) return;
          if (attempt < MAX_SSE_RETRIES) {
            const delayMs = Math.min(1000 * Math.pow(2, attempt), 10000);
            pollTimer = setTimeout(() => void connectStream(attempt + 1), delayMs);
          } else {
            runFallbackPolling();
          }
        }
      };

      void connectStream(0);

      return () => {
        stopAll();
      };
    });
  }

  private parseSseBlock(block: string): OrderStreamEvent | null {
    const lines = block.split(/\r?\n/);
    let eventName = 'message';
    const dataLines: string[] = [];

    for (const line of lines) {
      if (!line || line.startsWith(':')) continue;
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim());
      }
    }

    if (dataLines.length === 0) return null;
    try {
      const data = JSON.parse(dataLines.join('\n')) as Record<string, unknown>;
      const type = (data['type'] as string) || eventName;
      if (
        type !== 'snapshot' &&
        type !== 'order_paid' &&
        type !== 'order_failed' &&
        type !== 'order_closed' &&
        type !== 'order_updated'
      ) {
        return null;
      }
      return {
        type,
        order_id: String(data['order_id'] ?? ''),
        order_code: typeof data['order_code'] === 'string' ? data['order_code'] : undefined,
        status: typeof data['status'] === 'string' ? data['status'] : undefined,
        payment_status:
          typeof data['payment_status'] === 'string' ? data['payment_status'] : undefined,
        total_amount: typeof data['total_amount'] === 'string' ? data['total_amount'] : undefined,
        points_earned:
          typeof data['points_earned'] === 'number' ? data['points_earned'] : undefined,
        payment_id: typeof data['payment_id'] === 'string' ? data['payment_id'] : undefined,
        method: typeof data['method'] === 'string' ? data['method'] : undefined
      };
    } catch {
      return null;
    }
  }

  private decodeJwtExp(token: string): number | null {
    try {
      const parts = token.split('.');
      if (parts.length < 2) return null;
      const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
      const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
      const payload = JSON.parse(atob(padded)) as { exp?: unknown };
      return typeof payload.exp === 'number' ? payload.exp : null;
    } catch {
      return null;
    }
  }

  private async getValidAccessToken(): Promise<string | null> {
    const token = this.authService.getToken();
    if (!token) return null;
    const exp = this.decodeJwtExp(token);
    const nowSeconds = Math.floor(Date.now() / 1000);
    if (exp !== null && exp - nowSeconds > 30) {
      return token;
    }
    const refreshToken = this.authService.getRefreshToken();
    if (!refreshToken) {
      return exp !== null && exp <= nowSeconds ? null : token;
    }
    try {
      const refreshed = await firstValueFrom(this.authService.refreshSession());
      return refreshed.access_token;
    } catch {
      return null;
    }
  }
}
