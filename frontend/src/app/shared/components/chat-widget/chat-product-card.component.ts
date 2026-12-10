/**
 * Module: shared/components/chat-widget/chat-product-card.component.ts
 * Nhiệm vụ: Thẻ sản phẩm gợi ý trong khung chat hiển thị ảnh (có fallback),
 *           giá theo đơn vị bán chuẩn và badge tồn kho 3 trạng thái rõ màu + chữ.
 */

import {
  ChangeDetectionStrategy,
  Component,
  computed,
  input,
  output,
  signal
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { RecommendedProduct } from '../../../core/services/chatbot.service';

@Component({
  selector: 'app-chat-product-card',
  standalone: true,
  imports: [CommonModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <button
      type="button"
      class="chat-product-card"
      [attr.aria-label]="actionLabel() + ': ' + product().name"
      (click)="selectProduct.emit(product())"
    >
      @if (imageUrl() && !imageFailed()) {
        <img
          [src]="imageUrl()"
          [alt]="product().name"
          class="chat-prod-thumb"
          loading="lazy"
          (error)="imageFailed.set(true)"
        />
      } @else {
        <div class="chat-prod-thumb placeholder" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" width="18" height="18">
            <path d="M11 20A7 7 0 0 1 9.8 6.1C15.5 5 17 4.48 19 2c1 2 2 4.18 2 8 0 5.5-4.78 10-10 10Z" />
            <path d="M2 21c0-3 1.85-5.36 5.08-6C9.5 14.52 12 13 13 12" />
          </svg>
        </div>
      }

      <div class="chat-prod-info">
        <div class="chat-prod-name">{{ product().name }}</div>
        <div class="chat-prod-meta">
          @if (formattedPrice()) {
            <span class="chat-prod-price">{{ formattedPrice() }}</span>
          }
          @if (stockBadge(); as badge) {
            <span class="chat-prod-stock" [class]="badge.cssClass">
              {{ badge.label }}
            </span>
          }
        </div>
      </div>

      <span class="chat-prod-chevron" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="15" height="15">
          <polyline points="9 18 15 12 9 6" />
        </svg>
      </span>
    </button>
  `,
  styles: [
    `
      .chat-product-card {
        width: 100%;
        display: flex;
        align-items: center;
        gap: 10px;
        padding: 8px 10px;
        border-radius: 10px;
        border: 1px solid var(--color-border, #DDE5DF);
        background-color: var(--color-surface, #ffffff);
        text-align: left;
        cursor: pointer;
        transition: border-color var(--transition-fast, 0.15s ease),
          background-color var(--transition-fast, 0.15s ease);
      }

      .chat-product-card:hover {
        border-color: var(--color-brand-600, #2F855A);
        background-color: var(--color-surface-hover, #F9FCFA);
      }

      .chat-product-card:focus-visible {
        outline: none;
        box-shadow: 0 0 0 2px var(--color-surface, #ffffff),
          0 0 0 4px var(--color-brand-500, #38A169);
      }

      .chat-prod-thumb {
        width: 44px;
        height: 44px;
        border-radius: 8px;
        object-fit: cover;
        flex-shrink: 0;
        border: 1px solid var(--color-border-light, #EDF2EE);
      }

      .chat-prod-thumb.placeholder {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        background-color: var(--color-brand-50, #F4FAF5);
        color: var(--color-brand-700, #246B45);
      }

      .chat-prod-info {
        min-width: 0;
        flex: 1;
      }

      .chat-prod-name {
        font-size: 12.5px;
        font-weight: 600;
        color: var(--color-text-primary, #1F2933);
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
      }

      .chat-prod-meta {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 6px;
        margin-top: 3px;
        font-size: 11.5px;
      }

      .chat-prod-price {
        font-weight: 700;
        color: var(--color-brand-800, #1B5E39);
      }

      .chat-prod-stock {
        padding: 1px 7px;
        border-radius: 999px;
        font-size: 10.5px;
        font-weight: 600;
        white-space: nowrap;
      }

      .chat-prod-stock.stock-ok {
        color: var(--color-success, #237A45);
        background-color: var(--color-success-bg, #EAF7EE);
      }

      .chat-prod-stock.stock-low {
        color: var(--color-warning, #A86400);
        background-color: var(--color-warning-bg, #FFF8EB);
      }

      .chat-prod-stock.stock-out {
        color: var(--color-danger, #B42318);
        background-color: var(--color-danger-bg, #FEF3F2);
      }

      .chat-prod-chevron {
        color: var(--color-text-muted, #8E9B95);
        display: inline-flex;
        align-items: center;
        flex-shrink: 0;
      }
    `
  ]
})
export class ChatProductCardComponent {
  readonly product = input.required<RecommendedProduct>();
  readonly imageUrl = input<string | null>(null);
  readonly actionLabel = input<string>('Xem sản phẩm');
  readonly selectProduct = output<RecommendedProduct>();

  readonly imageFailed = signal(false);

  private readonly unitLabel = computed(() => {
    const unit = (this.product().unit || 'kg').toLowerCase();
    if (unit === 'hop') return 'hộp';
    if (unit === 'qua') return 'quả';
    return unit;
  });

  readonly formattedPrice = computed(() => {
    const raw = this.product().price;
    if (!raw) return '';
    const num = Number(raw);
    if (Number.isNaN(num)) return raw;
    return `${num.toLocaleString('vi-VN')} ₫/${this.unitLabel()}`;
  });

  readonly stockBadge = computed(() => {
    const rawQty = this.product().available_quantity;
    if (rawQty === null || rawQty === undefined || rawQty === '') {
      return null;
    }
    const qty = Number(rawQty);
    if (Number.isNaN(qty)) {
      return { label: `Tồn: ${rawQty} ${this.unitLabel()}`, cssClass: 'stock-ok' };
    }
    if (qty <= 0) {
      return { label: 'Hết hàng', cssClass: 'stock-out' };
    }
    const formattedQty = Number.isInteger(qty) ? String(qty) : qty.toLocaleString('vi-VN');
    if (qty <= 10) {
      return { label: `Sắp hết · ${formattedQty} ${this.unitLabel()}`, cssClass: 'stock-low' };
    }
    return { label: `Còn ${formattedQty} ${this.unitLabel()}`, cssClass: 'stock-ok' };
  });
}
