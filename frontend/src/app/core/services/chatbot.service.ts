/**
 * Module: core/services/chatbot.service.ts
 * Nhiệm vụ: Giao tiếp với Chatbot Service (:8007) qua API Gateway (`/api/v1/chatbot`),
 *           hỗ trợ SSE Streaming (tự động làm mới JWT trước khi mở stream), gửi ảnh (Vision),
 *           ngữ cảnh trang/sản phẩm, lịch sử phiên và đánh giá phản hồi AI.
 */

import { Injectable, inject } from '@angular/core';
import { HttpClient, HttpHeaders } from '@angular/common/http';
import { Observable, firstValueFrom } from 'rxjs';
import { environment } from '../../../environments/environment';
import { AuthService } from './auth.service';

export interface RecommendedProduct {
  id: string;
  sku?: string | null;
  name: string;
  unit?: string | null;
  price?: string | null;
  image_url?: string | null;
  available_quantity?: string | null;
}

export interface ChatRequestPayload {
  message: string;
  session_id?: string | null;
  client_request_id?: string;
  guest_token?: string | null;
  current_route?: string | null;
  product_id?: string | null;
  image_base64?: string | null;
  image_mime_type?: string | null;
}

export interface ChatResponse {
  session_id: string;
  message_id?: string | null;
  guest_token?: string | null;
  reply: string;
  tools_used: string[];
  recommended_products: RecommendedProduct[];
  suggestions: string[];
}

export interface ChatSessionItem {
  id: string;
  title: string;
  user_role: string;
  created_at: string;
  updated_at: string;
}

export interface ChatMessageItem {
  id: string;
  role: 'user' | 'assistant' | string;
  content: string;
  tools_used: string[];
  recommended_products?: RecommendedProduct[];
  feedback?: 'up' | 'down' | null;
  created_at: string;
}

export interface ChatUsageStats {
  session_count: number;
  assistant_messages: number;
  prompt_tokens: number;
  candidates_tokens: number;
  total_tokens: number;
}

export type ChatFeedbackValue = 'up' | 'down' | 'none';

export interface MessageFeedbackResponse {
  message_id: string;
  feedback?: 'up' | 'down' | null;
}

export type ChatStreamEvent =
  | { type: 'session'; session_id: string; guest_token: string | null }
  | { type: 'status'; message: string }
  | { type: 'delta'; text: string }
  | {
      type: 'done';
      session_id: string;
      message_id?: string | null;
      guest_token?: string | null;
      tools_used: string[];
      recommended_products: RecommendedProduct[];
      suggestions: string[];
      error_code?: string | null;
      status?: 'completed' | 'failed' | 'stopped';
    };

@Injectable({
  providedIn: 'root'
})
export class ChatbotService {
  private readonly http = inject(HttpClient);
  private readonly authService = inject(AuthService);

  private readonly apiUrl = `${environment.apiBaseUrl}/chatbot`;
  private readonly gatewayOrigin = environment.apiBaseUrl.replace(/\/api\/v1\/?$/, '');

  private getOptionalHeaders(): HttpHeaders {
    const token = this.authService.getToken();
    return token
      ? new HttpHeaders({ Authorization: `Bearer ${token}` })
      : new HttpHeaders();
  }

  private decodeJwtExp(token: string): number | null {
    try {
      const parts = token.split('.');
      if (parts.length < 2) {
        return null;
      }
      const base64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
      const padded = base64.padEnd(base64.length + ((4 - (base64.length % 4)) % 4), '=');
      const payload = JSON.parse(atob(padded)) as { exp?: unknown };
      return typeof payload.exp === 'number' ? payload.exp : null;
    } catch {
      return null;
    }
  }

  /**
   * Đảm bảo `fetch()` streaming luôn dùng Access Token còn hạn (vì `fetch` không đi qua Angular HttpInterceptor).
   * Nếu token sắp/đã hết hạn và có Refresh Token, chủ động làm mới trước khi gọi stream.
   */
  private async getValidAccessToken(): Promise<string | null> {
    const token = this.authService.getToken();
    if (!token) {
      return null;
    }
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

  resolveImageUrl(imageUrl?: string | null): string | null {
    if (!imageUrl) {
      return null;
    }
    if (imageUrl.startsWith('http://') || imageUrl.startsWith('https://')) {
      return imageUrl;
    }
    return `${this.gatewayOrigin}${imageUrl.startsWith('/') ? '' : '/'}${imageUrl}`;
  }

  sendMessage(payload: ChatRequestPayload): Observable<ChatResponse> {
    return this.http.post<ChatResponse>(`${this.apiUrl}/chat`, payload, {
      headers: this.getOptionalHeaders()
    });
  }

  /** Streaming phản hồi theo thời gian thực qua SSE (`POST /api/v1/chatbot/chat/stream`). */
  sendMessageStream(payload: ChatRequestPayload): Observable<ChatStreamEvent> {
    return new Observable<ChatStreamEvent>(observer => {
      const controller = new AbortController();
      let closedBySubscriber = false;

      const parseBlock = (block: string): void => {
        const lines = block.split(/\r?\n/);
        let eventName = 'message';
        const dataLines: string[] = [];
        for (const line of lines) {
          if (line.startsWith('event:')) {
            eventName = line.slice(6).trim();
          } else if (line.startsWith('data:')) {
            dataLines.push(line.slice(5).trim());
          }
        }
        const dataStr = dataLines.join('\n');
        if (!dataStr) {
          return;
        }
        const parsed = JSON.parse(dataStr);
        if (eventName === 'session') {
          observer.next({ type: 'session', session_id: parsed.session_id, guest_token: parsed.guest_token ?? null });
        } else if (eventName === 'status') {
          observer.next({ type: 'status', message: parsed.message || '' });
        } else if (eventName === 'delta') {
          observer.next({ type: 'delta', text: parsed.text || '' });
        } else if (eventName === 'done') {
          observer.next({
            type: 'done',
            session_id: parsed.session_id,
            message_id: parsed.message_id || null,
            guest_token: parsed.guest_token || null,
            tools_used: parsed.tools_used || [],
            recommended_products: parsed.recommended_products || [],
            suggestions: parsed.suggestions || [],
            error_code: parsed.error_code || null,
            status: parsed.status
          });
        } else if (eventName === 'error') {
          throw new Error(parsed.message || 'Lỗi streaming Chatbot');
        }
      };

      (async () => {
        try {
          const token = await this.getValidAccessToken();
          if (closedBySubscriber) {
            return;
          }
          const headers: Record<string, string> = {
            'Content-Type': 'application/json',
            Accept: 'text/event-stream'
          };
          if (token) {
            headers['Authorization'] = `Bearer ${token}`;
          }

          const res = await fetch(`${this.apiUrl}/chat/stream`, {
            method: 'POST',
            headers,
            body: JSON.stringify(payload),
            signal: controller.signal
          });

          if (!res.ok) {
            let errMsg = `HTTP ${res.status}`;
            try {
              const errJson = await res.json();
              errMsg = errJson?.message || errMsg;
            } catch {
              // ignore parse error
            }
            throw new Error(errMsg);
          }
          if (!res.body) {
            throw new Error('Trình duyệt không hỗ trợ streaming response.');
          }

          const reader = res.body.getReader();
          const decoder = new TextDecoder('utf-8');
          let buffer = '';

          while (true) {
            const { value, done } = await reader.read();
            if (done) {
              break;
            }
            buffer += decoder.decode(value, { stream: true });
            const rawEvents = buffer.split(/\r?\n\r?\n/);
            buffer = rawEvents.pop() || '';
            for (const block of rawEvents) {
              try {
                parseBlock(block);
              } catch (e) {
                if (e instanceof Error && e.message && !block.includes('SyntaxError')) {
                  if (block.includes('event: error')) {
                    throw e;
                  }
                }
              }
            }
          }

          buffer += decoder.decode();
          if (buffer.trim()) {
            try {
              parseBlock(buffer);
            } catch (e) {
              if (e instanceof Error && buffer.includes('event: error')) {
                throw e;
              }
            }
          }

          observer.complete();
        } catch (err) {
          if (!closedBySubscriber && (err as { name?: string })?.name !== 'AbortError') {
            observer.error(err);
          }
        }
      })();

      return () => {
        closedBySubscriber = true;
        controller.abort();
      };
    });
  }

  getSessions(): Observable<ChatSessionItem[]> {
    return this.http.get<ChatSessionItem[]>(`${this.apiUrl}/sessions`, {
      headers: this.getOptionalHeaders()
    });
  }

  getSessionMessages(sessionId: string): Observable<ChatMessageItem[]> {
    return this.http.get<ChatMessageItem[]>(
      `${this.apiUrl}/sessions/${sessionId}/messages`,
      { headers: this.getOptionalHeaders() }
    );
  }

  deleteSession(sessionId: string): Observable<void> {
    return this.http.delete<void>(`${this.apiUrl}/sessions/${sessionId}`, {
      headers: this.getOptionalHeaders()
    });
  }

  submitFeedback(
    messageId: string,
    feedback: ChatFeedbackValue,
    guestToken?: string | null
  ): Observable<MessageFeedbackResponse> {
    return this.http.patch<MessageFeedbackResponse>(
      `${this.apiUrl}/messages/${messageId}/feedback`,
      { feedback, guest_token: guestToken ?? null },
      { headers: this.getOptionalHeaders() }
    );
  }

  getUsageStats(): Observable<ChatUsageStats> {
    return this.http.get<ChatUsageStats>(`${this.apiUrl}/usage`, {
      headers: this.getOptionalHeaders()
    });
  }
}
