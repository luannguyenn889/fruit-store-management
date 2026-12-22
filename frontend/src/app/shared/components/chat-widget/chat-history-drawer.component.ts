/**
 * Module: shared/components/chat-widget/chat-history-drawer.component.ts
 * Nhiệm vụ: Ngăn kéo lịch sử phiên trò chuyện với Skeleton Loader,
 *           điều hướng bàn phím đầy đủ và xác nhận inline trước khi xóa phiên.
 */

import {
  AfterViewInit,
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  ViewChild,
  input,
  output,
  signal
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { ChatSessionItem } from '../../../core/services/chatbot.service';
import { SkeletonLoaderComponent } from '../skeleton-loader/skeleton-loader.component';

@Component({
  selector: 'app-chat-history-drawer',
  standalone: true,
  imports: [CommonModule, SkeletonLoaderComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="history-drawer" role="region" aria-label="Lịch sử các cuộc trò chuyện">
      <div class="history-header">
        <span>Cuộc trò chuyện gần đây</span>
        <button #backBtn type="button" class="history-close" (click)="closeDrawer.emit()">
          Quay lại
        </button>
      </div>

      @if (isLoading()) {
        <app-skeleton-loader variant="history" [rows]="4"></app-skeleton-loader>
      } @else if (sessions().length === 0) {
        <p class="history-empty">Bạn chưa có cuộc trò chuyện nào được lưu.</p>
      } @else {
        <ul class="history-list">
          @for (s of sessions(); track s.id) {
            <li class="history-item" [class.active]="activeSessionId() === s.id">
              <button
                type="button"
                class="history-item-main"
                (click)="selectSession.emit(s)"
              >
                <span class="history-item-title">{{ s.title }}</span>
                <span class="history-item-time">{{ formatTimestamp(s.updated_at) }}</span>
              </button>

              @if (confirmingId() === s.id) {
                <div class="history-confirm" role="group" aria-label="Xác nhận xóa phiên">
                  <button
                    type="button"
                    class="confirm-del-btn"
                    (click)="confirmDelete(s)"
                  >
                    Xóa
                  </button>
                  <button
                    type="button"
                    class="cancel-del-btn"
                    (click)="confirmingId.set(null)"
                  >
                    Hủy
                  </button>
                </div>
              } @else {
                <button
                  type="button"
                  class="history-del-btn"
                  [attr.aria-label]="'Xóa cuộc trò chuyện: ' + s.title"
                  title="Xóa cuộc trò chuyện"
                  (click)="confirmingId.set(s.id)"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" width="15" height="15" aria-hidden="true">
                    <polyline points="3 6 5 6 21 6" />
                    <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
                    <path d="M10 11v6" />
                    <path d="M14 11v6" />
                    <path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2" />
                  </svg>
                </button>
              }
            </li>
          }
        </ul>
      }
    </div>
  `,
  styles: [
    `
      .history-drawer {
        flex: 1;
        display: flex;
        flex-direction: column;
        padding: 14px;
        gap: 10px;
        background-color: var(--color-bg, #F7F9F7);
        overflow-y: auto;
      }

      .history-header {
        display: flex;
        align-items: center;
        justify-content: space-between;
        font-size: 13px;
        font-weight: 600;
        color: var(--color-text-primary, #1F2933);
      }

      .history-close {
        font-size: 12px;
        font-weight: 600;
        color: var(--color-brand-700, #246B45);
        padding: 6px 10px;
        border-radius: 6px;
        background-color: var(--color-brand-100, #E8F5EC);
        cursor: pointer;
      }

      .history-close:focus-visible,
      .history-item-main:focus-visible,
      .history-del-btn:focus-visible,
      .confirm-del-btn:focus-visible,
      .cancel-del-btn:focus-visible {
        outline: none;
        box-shadow: 0 0 0 2px var(--color-surface, #ffffff),
          0 0 0 4px var(--color-brand-500, #38A169);
      }

      .history-empty {
        font-size: 13px;
        color: var(--color-text-secondary, #5F6B66);
        text-align: center;
        padding: 28px 12px;
      }

      .history-list {
        list-style: none;
        display: flex;
        flex-direction: column;
        gap: 8px;
      }

      .history-item {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 6px;
        padding: 6px 8px 6px 10px;
        border-radius: 10px;
        border: 1px solid var(--color-border, #DDE5DF);
        background-color: var(--color-surface, #ffffff);
      }

      .history-item.active,
      .history-item:hover {
        border-color: var(--color-brand-600, #2F855A);
        background-color: var(--color-brand-50, #F4FAF5);
      }

      .history-item-main {
        flex: 1;
        min-width: 0;
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: 2px;
        text-align: left;
        padding: 4px 2px;
        cursor: pointer;
      }

      .history-item-title {
        width: 100%;
        font-size: 13px;
        font-weight: 500;
        color: var(--color-text-primary, #1F2933);
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      .history-item-time {
        font-size: 11px;
        color: var(--color-text-muted, #8E9B95);
      }

      .history-del-btn {
        min-width: 32px;
        min-height: 32px;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        color: var(--color-text-secondary, #5F6B66);
        border-radius: 6px;
        flex-shrink: 0;
        cursor: pointer;
      }

      .history-del-btn:hover {
        color: var(--color-danger, #B42318);
        background-color: var(--color-danger-bg, #FEF3F2);
      }

      .history-confirm {
        display: inline-flex;
        align-items: center;
        gap: 4px;
        flex-shrink: 0;
      }

      .confirm-del-btn {
        font-size: 11.5px;
        font-weight: 600;
        padding: 4px 8px;
        border-radius: 6px;
        color: #ffffff;
        background-color: var(--color-danger, #B42318);
        cursor: pointer;
      }

      .cancel-del-btn {
        font-size: 11.5px;
        font-weight: 500;
        padding: 4px 7px;
        border-radius: 6px;
        color: var(--color-text-secondary, #5F6B66);
        background-color: var(--color-border-light, #EDF2EE);
        cursor: pointer;
      }

      @media (max-width: 600px) {
        .history-del-btn {
          min-width: 44px;
          min-height: 44px;
        }
      }
    `
  ]
})
export class ChatHistoryDrawerComponent implements AfterViewInit {
  @ViewChild('backBtn') backBtn?: ElementRef<HTMLButtonElement>;

  readonly sessions = input.required<ChatSessionItem[]>();
  readonly activeSessionId = input<string | null>(null);
  readonly isLoading = input<boolean>(false);

  readonly closeDrawer = output<void>();
  readonly selectSession = output<ChatSessionItem>();
  readonly deleteSession = output<ChatSessionItem>();

  readonly confirmingId = signal<string | null>(null);

  ngAfterViewInit(): void {
    setTimeout(() => this.backBtn?.nativeElement.focus(), 20);
  }

  cancelConfirmIfOpen(): boolean {
    if (this.confirmingId()) {
      this.confirmingId.set(null);
      return true;
    }
    return false;
  }

  formatTimestamp(iso: string): string {
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) {
      return '';
    }
    return dt.toLocaleString('vi-VN', {
      day: '2-digit',
      month: '2-digit',
      hour: '2-digit',
      minute: '2-digit'
    });
  }

  confirmDelete(session: ChatSessionItem): void {
    this.confirmingId.set(null);
    this.deleteSession.emit(session);
  }
}
