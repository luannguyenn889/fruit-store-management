/**
 * Module: features/payments/payments.component.ts
 * Nhiệm vụ: Màn hình Quản lý Giao dịch, Sự kiện Thanh toán & Hoàn tiền (`/payments`).
 *           - Lọc giao dịch theo từ khóa, phương thức, trạng thái; có phân trang & Skeleton.
 *           - Drawer chi tiết giao dịch hiển thị `payment_events` và lịch sử `refunds`.
 *           - Xác nhận thu tiền (`PENDING -> SUCCEEDED`) cho nhân sự bán hàng/quản lý.
 *           - Hoàn tiền (Refund) chỉ cho `MANAGER` / `ADMIN`, bắt buộc lý do,
 *             kiểm tra `amount <= số tiền còn có thể hoàn`, có xác nhận trước khi gửi.
 */

import { Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import {
  Payment,
  PaymentEvent,
  PaymentService
} from '../../core/services/payment.service';
import { ToastService } from '../../core/services/toast.service';
import { PaginationComponent } from '../../shared/components/pagination/pagination.component';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

@Component({
  selector: 'app-payments',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    AdminLayoutComponent,
    SkeletonLoaderComponent,
    PaginationComponent
  ],
  templateUrl: './payments.component.html',
  styleUrls: ['./payments.component.css']
})
export class PaymentsComponent implements OnInit {
  // Phân quyền theo SRS (FR-E05: chỉ MANAGER / ADMIN được hoàn tiền)
  canConfirmPayment = computed(() =>
    this.authService.hasRole('STAFF', 'MANAGER', 'ADMIN')
  );
  canRefund = computed(() => this.authService.hasRole('MANAGER', 'ADMIN'));

  // Danh sách giao dịch & phân trang
  payments = signal<Payment[]>([]);
  totalPayments = signal(0);
  currentPage = signal(1);
  pageSize = signal(20);
  totalPages = signal(1);
  isLoading = signal(false);
  loadError = signal('');

  // Bộ lọc
  searchQuery = '';
  filterMethod = '';
  filterStatus = '';

  // Drawer chi tiết giao dịch & nhật ký event
  showDrawer = signal(false);
  selectedPayment = signal<Payment | null>(null);
  paymentEvents = signal<PaymentEvent[]>([]);
  isLoadingDetail = signal(false);

  // Modal xác nhận thu tiền thủ công
  showConfirmModal = signal(false);
  confirmTargetPayment = signal<Payment | null>(null);
  isProcessingConfirm = signal(false);

  // Modal Hoàn tiền (Refund)
  showRefundModal = signal(false);
  refundTargetPayment = signal<Payment | null>(null);
  refundAmount = '';
  refundReason = '';
  refundConfirmStep = signal(false);
  isProcessingRefund = signal(false);

  constructor(
    public authService: AuthService,
    private paymentService: PaymentService,
    private toastService: ToastService
  ) {}

  ngOnInit(): void {
    this.loadPayments(1);
  }

  loadPayments(page = 1): void {
    this.isLoading.set(true);
    this.loadError.set('');
    this.currentPage.set(page);

    this.paymentService
      .getPayments({
        q: this.searchQuery,
        method: this.filterMethod || undefined,
        status: this.filterStatus || undefined,
        page,
        limit: this.pageSize()
      })
      .subscribe({
        next: res => {
          this.payments.set(res.items);
          this.totalPayments.set(res.total);
          this.totalPages.set(Math.max(1, res.pages));
          this.isLoading.set(false);
        },
        error: err => {
          this.loadError.set(
            err?.error?.message || err?.error?.detail || 'Không thể tải danh sách giao dịch thanh toán.'
          );
          this.isLoading.set(false);
        }
      });
  }

  applyFilters(): void {
    this.loadPayments(1);
  }

  resetFilters(): void {
    this.searchQuery = '';
    this.filterMethod = '';
    this.filterStatus = '';
    this.loadPayments(1);
  }

  // ===========================================================================
  // DRAWER CHI TIẾT & PAYMENT EVENTS
  // ===========================================================================
  openPaymentDrawer(payment: Payment): void {
    this.selectedPayment.set(payment);
    this.paymentEvents.set(payment.events || []);
    this.showDrawer.set(true);
    this.isLoadingDetail.set(true);

    this.paymentService.getPaymentById(payment.id).subscribe({
      next: detail => {
        this.selectedPayment.set(detail);
        if (detail.events && detail.events.length > 0) {
          this.paymentEvents.set(detail.events);
          this.isLoadingDetail.set(false);
        } else {
          this.loadEventsOnly(payment.id);
        }
      },
      error: () => {
        this.isLoadingDetail.set(false);
      }
    });
  }

  private loadEventsOnly(paymentId: string): void {
    this.paymentService.getPaymentEvents(paymentId).subscribe({
      next: evts => {
        this.paymentEvents.set(evts);
        this.isLoadingDetail.set(false);
      },
      error: () => {
        this.isLoadingDetail.set(false);
      }
    });
  }

  closeDrawer(): void {
    this.showDrawer.set(false);
    this.selectedPayment.set(null);
    this.paymentEvents.set([]);
  }

  // ===========================================================================
  // XÁC NHẬN THU TIỀN (PENDING -> SUCCEEDED)
  // ===========================================================================
  openConfirmModal(payment: Payment): void {
    this.confirmTargetPayment.set(payment);
    this.showConfirmModal.set(true);
  }

  closeConfirmModal(): void {
    if (this.isProcessingConfirm()) return;
    this.showConfirmModal.set(false);
    this.confirmTargetPayment.set(null);
  }

  submitConfirmPayment(): void {
    const payment = this.confirmTargetPayment();
    if (!payment || this.isProcessingConfirm()) return;

    this.isProcessingConfirm.set(true);
    this.paymentService.confirmPayment(payment.id).subscribe({
      next: updated => {
        this.isProcessingConfirm.set(false);
        this.showConfirmModal.set(false);
        this.toastService.success(
          `Đã xác nhận thanh toán đơn ${updated.order_code} (${this.formatVnd(updated.amount)}).`
        );
        this.loadPayments(this.currentPage());
        if (this.selectedPayment()?.id === updated.id) {
          this.openPaymentDrawer(updated);
        }
      },
      error: err => {
        this.isProcessingConfirm.set(false);
        this.toastService.error(
          err?.error?.message || err?.error?.detail || 'Không thể xác nhận giao dịch thanh toán.'
        );
      }
    });
  }

  // ===========================================================================
  // HOÀN TIỀN (REFUND - CHỈ MANAGER / ADMIN)
  // ===========================================================================
  getRefundedSum(payment: Payment): number {
    return (payment.refunds || [])
      .filter(r => r.status === 'SUCCEEDED')
      .reduce((sum, r) => sum + Number(r.amount || 0), 0);
  }

  getRemainingRefundable(payment: Payment): number {
    return Math.max(0, Number(payment.amount || 0) - this.getRefundedSum(payment));
  }

  openRefundModal(payment: Payment): void {
    this.refundTargetPayment.set(payment);
    this.refundAmount = String(Math.round(this.getRemainingRefundable(payment)));
    this.refundReason = '';
    this.refundConfirmStep.set(false);
    this.showRefundModal.set(true);
  }

  closeRefundModal(): void {
    if (this.isProcessingRefund()) return;
    this.showRefundModal.set(false);
    this.refundTargetPayment.set(null);
    this.refundConfirmStep.set(false);
  }

  proceedRefundConfirm(): void {
    const payment = this.refundTargetPayment();
    if (!payment) return;

    const amt = Number(this.refundAmount);
    const maxRefund = this.getRemainingRefundable(payment);
    if (!this.refundAmount || Number.isNaN(amt) || amt <= 0) {
      this.toastService.warning('Số tiền hoàn phải lớn hơn 0.');
      return;
    }
    if (amt > maxRefund) {
      this.toastService.warning(
        `Số tiền hoàn (${this.formatVnd(amt)}) không được vượt quá số tiền đã thu còn lại (${this.formatVnd(maxRefund)}).`
      );
      return;
    }
    if (!this.refundReason.trim()) {
      this.toastService.warning('Vui lòng nhập lý do hoàn tiền.');
      return;
    }

    this.refundConfirmStep.set(true);
  }

  backRefundEdit(): void {
    this.refundConfirmStep.set(false);
  }

  submitRefund(): void {
    const payment = this.refundTargetPayment();
    if (!payment || this.isProcessingRefund()) return;

    this.isProcessingRefund.set(true);
    const idempotencyKey =
      typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `ref-${payment.id}-${Date.now()}`;

    this.paymentService
      .refundPayment(
        payment.id,
        {
          amount: String(this.refundAmount).trim(),
          reason: this.refundReason.trim(),
          idempotency_key: idempotencyKey
        },
        idempotencyKey
      )
      .subscribe({
        next: refund => {
          this.isProcessingRefund.set(false);
          this.showRefundModal.set(false);
          this.toastService.success(
            `Đã hoàn tiền ${this.formatVnd(refund.amount)} cho đơn ${payment.order_code}.`
          );
          this.loadPayments(this.currentPage());
          if (this.selectedPayment()?.id === payment.id) {
            this.openPaymentDrawer(payment);
          }
        },
        error: err => {
          this.isProcessingRefund.set(false);
          this.toastService.error(
            err?.error?.message || err?.error?.detail || 'Không thể thực hiện hoàn tiền.'
          );
        }
      });
  }

  // ===========================================================================
  // ĐỊNH DẠNG HIỂN THỊ
  // ===========================================================================
  formatMethodLabel(method: string): string {
    switch (method) {
      case 'CASH':
        return 'Tiền mặt';
      case 'BANK_QR':
        return 'VietQR';
      case 'VNPAY_MOCK':
        return 'VNPay Mock';
      case 'MOMO_MOCK':
        return 'MoMo Mock';
      default:
        return method;
    }
  }

  formatStatusLabel(status: string): string {
    switch (status) {
      case 'PENDING':
        return 'Chờ thanh toán';
      case 'SUCCEEDED':
        return 'Thành công';
      case 'FAILED':
        return 'Thất bại';
      case 'REFUNDED':
        return 'Đã hoàn tiền';
      default:
        return status;
    }
  }

  formatVnd(value: string | number | null | undefined): string {
    const num = Number(value ?? 0);
    if (Number.isNaN(num)) return '0 đ';
    return `${Math.round(num).toLocaleString('vi-VN')} đ`;
  }

  formatJsonPayload(payload: Record<string, unknown> | null | undefined): string {
    if (!payload) return '';
    try {
      return JSON.stringify(payload, null, 2);
    } catch {
      return '';
    }
  }
}
