/**
 * Module: core/services/chat-context.service.ts
 * Nhiệm vụ: Chia sẻ ngữ cảnh sản phẩm đang xem (ví dụ khi mở chi tiết sản phẩm trên `/shop`)
 *           để Trợ lý AI tự động hiểu câu hỏi ngắn như "loại này còn hàng không?".
 */

import { Injectable, signal } from '@angular/core';

@Injectable({
  providedIn: 'root'
})
export class ChatContextService {
  readonly activeProductId = signal<string | null>(null);
  readonly activeProductName = signal<string | null>(null);
  readonly openRequestSeq = signal(0);

  setActiveProduct(id: string | null, name?: string | null): void {
    this.activeProductId.set(id);
    this.activeProductName.set(name ?? null);
  }

  clearActiveProduct(): void {
    this.activeProductId.set(null);
    this.activeProductName.set(null);
  }

  requestOpenChat(): void {
    this.openRequestSeq.update(n => n + 1);
  }
}
