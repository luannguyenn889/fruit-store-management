/**
 * Module: features/payments/payments.component.ts
 * Nhiệm vụ: Màn hình Quản lý Giao dịch, Sự kiện Thanh toán & Hoàn tiền (`/payments`).
 *           - Lọc giao dịch theo từ khóa, phương thức, trạng thái; có phân trang & Skeleton.
 *           - Drawer chi tiết giao dịch hiển thị `payment_events` và lịch sử `refunds`.
 *           - Xác nhận thu tiền (`PENDING -> SUCCEEDED`) cho nhân sự bán hàng/quản lý.
 *           - Hoàn tiền (Refund) chỉ cho `MANAGER` / `ADMIN`, bắt buộc lý do,
 *             kiểm tra `amount <= số tiền còn có thể hoàn`, có xác nhận trước khi gửi.
 */

import { Component, HostListener, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import { OrderService, ReconciliationCase } from '../../core/services/order.service';
import {
  Payment,
  PaymentEvent,
  PaymentService,
  RefundAdminItem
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

  // Tabs (Giao dịch | Đối soát & Hoàn tiền)
  activeTab = signal<'payments' | 'reconciliation'>('payments');
  reconciliationCases = signal<ReconciliationCase[]>([]);
  pendingRefunds = signal<RefundAdminItem[]>([]);
  isLoadingReconciliation = signal(false);
  reconciliationOpenCount = computed(
    () => this.reconciliationCases().length + this.pendingRefunds().length
  );

  // Modal xác nhận hoàn tiền PENDING / đóng case
  showCompleteRefundModal = signal(false);
  completeRefundTarget = signal<RefundAdminItem | null>(null);
  completeRefundBankRef = '';
  completeRefundNote = '';
  isCompletingRefund = signal(false);

  showResolveCaseModal = signal(false);
  resolveCaseTarget = signal<ReconciliationCase | null>(null);
  resolveCaseNote = '';
  isResolvingCase = signal(false);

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
  refundAmountError = signal('');
  refundReasonError = signal('');
  refundConfirmStep = signal(false);
  isProcessingRefund = signal(false);

  constructor(
    public authService: AuthService,
    private paymentService: PaymentService,
    private orderService: OrderService,
    private toastService: ToastService
  ) {}

  ngOnInit(): void {
    this.loadPayments(1);
    if (this.canRefund()) {
      this.loadReconciliation();
    }
  }

  switchTab(tab: 'payments' | 'reconciliation'): void {
    this.activeTab.set(tab);
    if (tab === 'reconciliation' && this.canRefund()) {
      this.loadReconciliation();
    }
  }

  loadReconciliation(): void {
    if (!this.canRefund()) return;
    this.isLoadingReconciliation.set(true);
    let done = 0;
    const finish = () => {
      done += 1;
      if (done >= 2) this.isLoadingReconciliation.set(false);
    };
    this.orderService.listReconciliationCases({ status: 'OPEN', limit: 50 }).subscribe({
      next: res => {
        this.reconciliationCases.set(res.items);
        finish();
      },
      error: () => finish()
    });
    this.paymentService.listRefunds({ status: 'PENDING', limit: 50 }).subscribe({
      next: res => {
        this.pendingRefunds.set(res.items);
        finish();
      },
      error: () => finish()
    });
  }

  openCompleteRefundModal(refund: RefundAdminItem): void {
    this.completeRefundTarget.set(refund);
    this.completeRefundBankRef = '';
    this.completeRefundNote = '';
    this.showCompleteRefundModal.set(true);
  }

  closeCompleteRefundModal(): void {
    if (this.isCompletingRefund()) return;
    this.showCompleteRefundModal.set(false);
    this.completeRefundTarget.set(null);
  }

  submitCompleteRefund(): void {
    const target = this.completeRefundTarget();
    if (!target || this.isCompletingRefund()) return;
    this.isCompletingRefund.set(true);
    this.paymentService
      .completePendingRefund(target.id, {
        bank_reference: this.completeRefundBankRef.trim() || undefined,
        note: this.completeRefundNote.trim() || undefined
      })
      .subscribe({
        next: () => {
          this.isCompletingRefund.set(false);
          this.showCompleteRefundModal.set(false);
          this.toastService.success(
            `Đã xác nhận hoàn tiền ${this.formatVnd(target.amount)} cho đơn ${target.order_code}.`
          );
          this.loadReconciliation();
          this.loadPayments(this.currentPage());
        },
        error: err => {
          this.isCompletingRefund.set(false);
          this.toastService.error(
            err?.error?.message || 'Không thể xác nhận hoàn tiền.'
          );
        }
      });
  }

  openResolveCaseModal(recon: ReconciliationCase): void {
    this.resolveCaseTarget.set(recon);
    this.resolveCaseNote = '';
    this.showResolveCaseModal.set(true);
  }

  closeResolveCaseModal(): void {
    if (this.isResolvingCase()) return;
    this.showResolveCaseModal.set(false);
    this.resolveCaseTarget.set(null);
  }

  submitResolveCase(): void {
    const target = this.resolveCaseTarget();
    const note = this.resolveCaseNote.trim();
    if (!target || !note || this.isResolvingCase()) return;
    this.isResolvingCase.set(true);
    this.orderService.resolveReconciliationCase(target.id, note).subscribe({
      next: () => {
        this.isResolvingCase.set(false);
        this.showResolveCaseModal.set(false);
        this.toastService.success(`Đã đánh dấu xử lý xong đối soát đơn ${target.order_code || target.order_id}.`);
        this.loadReconciliation();
      },
      error: err => {
        this.isResolvingCase.set(false);
        this.toastService.error(
          err?.error?.message || 'Không thể cập nhật hồ sơ đối soát.'
        );
      }
    });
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

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.showRefundModal()) {
      this.closeRefundModal();
    } else if (this.showConfirmModal()) {
      this.closeConfirmModal();
    } else if (this.showDrawer()) {
      this.closeDrawer();
    }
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
    this.refundAmountError.set('');
    this.refundReasonError.set('');
    this.refundConfirmStep.set(false);
    this.showRefundModal.set(true);
  }

  closeRefundModal(): void {
    if (this.isProcessingRefund()) return;
    this.showRefundModal.set(false);
    this.refundTargetPayment.set(null);
    this.refundAmountError.set('');
    this.refundReasonError.set('');
    this.refundConfirmStep.set(false);
  }

  clearRefundAmountError(): void {
    if (this.refundAmountError()) this.refundAmountError.set('');
  }

  clearRefundReasonError(): void {
    if (this.refundReasonError()) this.refundReasonError.set('');
  }

  proceedRefundConfirm(): void {
    const payment = this.refundTargetPayment();
    if (!payment) return;

    const amt = Number(this.refundAmount);
    const maxRefund = this.getRemainingRefundable(payment);
    let hasError = false;

    if (!this.refundAmount || Number.isNaN(amt) || amt <= 0) {
      this.refundAmountError.set('Số tiền hoàn phải lớn hơn 0 đ.');
      hasError = true;
    } else if (amt > maxRefund) {
      this.refundAmountError.set(
        `Số tiền hoàn (${this.formatVnd(amt)}) không được vượt quá ${this.formatVnd(maxRefund)}.`
      );
      hasError = true;
    } else {
      this.refundAmountError.set('');
    }

    if (!this.refundReason.trim()) {
      this.refundReasonError.set('Vui lòng nhập lý do hoàn tiền cho khách hàng.');
      hasError = true;
    } else {
      this.refundReasonError.set('');
    }

    if (hasError) return;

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
        return 'Chuyển khoản VietQR';
      case 'VNPAY_MOCK':
        return 'VNPay (Mô phỏng)';
      case 'MOMO_MOCK':
        return 'MoMo (Mô phỏng)';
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

  formatRefundStatusLabel(status: string): string {
    switch (status) {
      case 'SUCCEEDED':
        return 'Đã hoàn thành công';
      case 'PENDING':
        return 'Đang xử lý hoàn';
      case 'FAILED':
        return 'Hoàn tiền thất bại';
      default:
        return status;
    }
  }

  formatRoleLabel(role: unknown): string {
    switch (String(role || '').toUpperCase()) {
      case 'ADMIN':
        return 'Quản trị viên';
      case 'MANAGER':
        return 'Quản lý cửa hàng';
      case 'STAFF':
        return 'Thu ngân POS';
      case 'WAREHOUSE':
        return 'Nhân viên kho';
      case 'CUSTOMER':
        return 'Khách hàng';
      default:
        return 'Hệ thống';
    }
  }

  formatEventTitle(eventType: string): string {
    switch (eventType) {
      case 'CREATED':
        return 'Khởi tạo giao dịch';
      case 'CALLBACK_RECEIVED':
        return 'Nhận phản hồi từ cổng thanh toán';
      case 'SUCCEEDED':
        return 'Xác nhận thanh toán thành công';
      case 'FAILED':
        return 'Thanh toán thất bại';
      case 'REFUNDED':
        return 'Hoàn tiền cho khách hàng';
      default:
        return eventType;
    }
  }

  getEventTone(eventType: string): 'ok' | 'danger' | 'warn' | 'info' | 'neutral' {
    switch (eventType) {
      case 'SUCCEEDED':
        return 'ok';
      case 'FAILED':
        return 'danger';
      case 'CALLBACK_RECEIVED':
        return 'warn';
      case 'REFUNDED':
        return 'info';
      default:
        return 'neutral';
    }
  }

  describeEvent(evt: PaymentEvent, payment: Payment): string {
    const p = (evt.raw_payload || {}) as Record<string, unknown>;
    switch (evt.event_type) {
      case 'CREATED': {
        const amt = this.formatVnd((p['amount'] as string | number) ?? payment.amount);
        const method = this.formatMethodLabel(String(p['method'] || payment.method));
        const orderCode = String(p['order_code'] || payment.order_code);
        return `Tạo yêu cầu thanh toán ${amt} bằng ${method} cho đơn ${orderCode}.`;
      }
      case 'CALLBACK_RECEIVED': {
        const cbStatus = String(p['status'] || '').toUpperCase();
        if (cbStatus === 'SUCCEEDED') {
          return 'Cổng thanh toán / ngân hàng báo giao dịch đã chuyển tiền thành công.';
        }
        if (cbStatus === 'FAILED') {
          return 'Cổng thanh toán / ngân hàng báo giao dịch không thành công.';
        }
        return 'Hệ thống đã tiếp nhận tín hiệu phản hồi từ cổng thanh toán.';
      }
      case 'SUCCEEDED': {
        if (p['role'] || p['confirmed_by']) {
          return `${this.formatRoleLabel(p['role'])} đã xác nhận thu đủ tiền và hoàn tất đơn hàng.`;
        }
        return 'Giao dịch đã được ghi nhận thành công và tự động xuất kho theo FEFO.';
      }
      case 'FAILED': {
        const reason = typeof p['reason'] === 'string' && p['reason'].trim() ? p['reason'].trim() : '';
        return reason
          ? `Giao dịch không thành công: ${reason}. Hàng tạm giữ đã được trả lại kho.`
          : 'Giao dịch không thành công. Hàng tạm giữ đã được trả lại tồn kho khả dụng.';
      }
      case 'REFUNDED': {
        const amt = p['amount'] ? this.formatVnd(p['amount'] as string | number) : '';
        return amt
          ? `Đã hoàn trả ${amt} cho khách hàng.`
          : 'Đã ghi nhận giao dịch hoàn tiền cho khách hàng.';
      }
      default:
        return 'Sự kiện xử lý giao dịch được hệ thống ghi nhận.';
    }
  }

  getEventHighlights(evt: PaymentEvent): Array<{ label: string; value: string; mono?: boolean }> {
    const p = (evt.raw_payload || {}) as Record<string, unknown>;
    const items: Array<{ label: string; value: string; mono?: boolean }> = [];

    if (evt.event_type === 'SUCCEEDED' && p['role']) {
      items.push({ label: 'Người xác nhận', value: this.formatRoleLabel(p['role']) });
    }
    if (typeof p['provider_transaction_id'] === 'string' && p['provider_transaction_id'].trim()) {
      items.push({
        label: 'Mã đối soát',
        value: p['provider_transaction_id'].trim(),
        mono: true
      });
    }
    if (evt.event_type === 'REFUNDED' && p['amount']) {
      items.push({ label: 'Số tiền hoàn', value: this.formatVnd(p['amount'] as string | number) });
    }
    if (typeof p['reason'] === 'string' && p['reason'].trim()) {
      items.push({ label: 'Lý do', value: p['reason'].trim() });
    }
    return items;
  }

  copyText(text: string | null | undefined, label: string): void {
    if (!text) return;
    if (typeof navigator !== 'undefined' && navigator.clipboard) {
      navigator.clipboard
        .writeText(text)
        .then(() => this.toastService.success(`Đã sao chép ${label}.`))
        .catch(() => this.toastService.warning('Không thể sao chép vào bộ nhớ tạm.'));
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
