/**
 * Module: features/orders/orders.component.ts
 * Nhiệm vụ: Màn hình Quản lý Đơn hàng (`/orders`).
 *           - Lọc theo kênh (POS/ONLINE), trạng thái, khoảng ngày, từ khóa; có nút Đặt lại & phân trang.
 *           - Drawer chi tiết đơn hàng, danh sách dòng hàng snapshot và lịch sử trạng thái.
 *           - Chuyển trạng thái hợp lệ & Hủy đơn có bắt buộc lý do, hộp thoại xác nhận,
 *             phản hồi bằng ToastService (thông báo hoàn tồn kho khi hủy).
 */

import { Component, HostListener, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import {
  Order,
  OrderService,
  OrderStatus,
  OrderStatusHistory
} from '../../core/services/order.service';
import { ToastService } from '../../core/services/toast.service';
import { PaginationComponent } from '../../shared/components/pagination/pagination.component';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

@Component({
  selector: 'app-orders',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    AdminLayoutComponent,
    SkeletonLoaderComponent,
    PaginationComponent
  ],
  templateUrl: './orders.component.html',
  styleUrls: ['./orders.component.css']
})
export class OrdersComponent implements OnInit {
  canManageOrders = computed(() =>
    this.authService.hasRole('STAFF', 'MANAGER', 'ADMIN')
  );

  // Danh sách đơn hàng & phân trang
  orders = signal<Order[]>([]);
  totalOrders = signal(0);
  currentPage = signal(1);
  pageSize = signal(20);
  totalPages = signal(1);
  isLoading = signal(false);
  loadError = signal('');

  // Bộ lọc
  searchQuery = '';
  filterChannel = '';
  filterStatus = '';
  filterFromDate = '';
  filterToDate = '';
  dateRangeError = signal('');

  // Drawer chi tiết & lịch sử trạng thái
  showDrawer = signal(false);
  selectedOrder = signal<Order | null>(null);
  orderHistory = signal<OrderStatusHistory[]>([]);
  isLoadingDetail = signal(false);

  // Hộp thoại xác nhận chuyển trạng thái / hủy đơn
  showActionModal = signal(false);
  actionMode = signal<'status' | 'cancel'>('status');
  targetNextStatus = signal<OrderStatus>('PROCESSING');
  actionReason = '';
  actionReasonError = signal('');
  isSubmittingAction = signal(false);

  constructor(
    public authService: AuthService,
    private orderService: OrderService,
    private toastService: ToastService
  ) {}

  ngOnInit(): void {
    this.loadOrders(1);
  }

  loadOrders(page = 1): void {
    this.isLoading.set(true);
    this.loadError.set('');
    this.currentPage.set(page);

    this.orderService
      .getOrders({
        q: this.searchQuery,
        channel: this.filterChannel || undefined,
        status: this.filterStatus || undefined,
        from_date: this.filterFromDate || undefined,
        to_date: this.filterToDate || undefined,
        page,
        limit: this.pageSize()
      })
      .subscribe({
        next: res => {
          this.orders.set(res.items);
          this.totalOrders.set(res.total);
          this.totalPages.set(Math.max(1, res.pages));
          this.isLoading.set(false);
        },
        error: err => {
          this.loadError.set(
            err?.error?.message || err?.error?.detail || 'Không thể tải danh sách đơn hàng.'
          );
          this.isLoading.set(false);
        }
      });
  }

  applyFilters(): void {
    if (this.filterFromDate && this.filterToDate && this.filterFromDate > this.filterToDate) {
      this.dateRangeError.set('Ngày bắt đầu không được lớn hơn ngày kết thúc.');
      return;
    }
    this.dateRangeError.set('');
    this.loadOrders(1);
  }

  resetFilters(): void {
    this.searchQuery = '';
    this.filterChannel = '';
    this.filterStatus = '';
    this.filterFromDate = '';
    this.filterToDate = '';
    this.dateRangeError.set('');
    this.loadOrders(1);
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.showActionModal()) {
      this.closeActionModal();
    } else if (this.showDrawer()) {
      this.closeDrawer();
    }
  }

  printOrderReceipt(): void {
    window.print();
  }

  // ===========================================================================
  // DRAWER CHI TIẾT & LỊCH SỬ TRẠNG THÁI
  // ===========================================================================
  openOrderDrawer(order: Order): void {
    this.selectedOrder.set(order);
    this.orderHistory.set(order.status_history || []);
    this.showDrawer.set(true);
    this.isLoadingDetail.set(true);

    this.orderService.getOrderById(order.id).subscribe({
      next: detail => {
        this.selectedOrder.set(detail);
        if (detail.status_history && detail.status_history.length > 0) {
          this.orderHistory.set(detail.status_history);
          this.isLoadingDetail.set(false);
        } else {
          this.loadOrderHistoryOnly(order.id);
        }
      },
      error: () => {
        this.isLoadingDetail.set(false);
      }
    });
  }

  private loadOrderHistoryOnly(orderId: string): void {
    this.orderService.getOrderHistory(orderId).subscribe({
      next: hist => {
        this.orderHistory.set(hist);
        this.isLoadingDetail.set(false);
      },
      error: () => {
        this.isLoadingDetail.set(false);
      }
    });
  }

  closeDrawer(): void {
    this.showDrawer.set(false);
    this.selectedOrder.set(null);
    this.orderHistory.set([]);
  }

  getAllowedNextStatuses(status: string): OrderStatus[] {
    switch (status) {
      case 'PAID':
        return ['PROCESSING', 'COMPLETED'];
      case 'PROCESSING':
        return ['SHIPPING', 'COMPLETED'];
      case 'SHIPPING':
        return ['COMPLETED'];
      default:
        return [];
    }
  }

  canCancelOrder(status: string): boolean {
    return status === 'PENDING_PAYMENT' || status === 'PAID' || status === 'PROCESSING';
  }

  // ===========================================================================
  // CHUYỂN TRẠNG THÁI / HỦY ĐƠN (BẮT BUỘC LÝ DO & XÁC NHẬN)
  // ===========================================================================
  openStatusModal(nextStatus: OrderStatus): void {
    this.actionMode.set('status');
    this.targetNextStatus.set(nextStatus);
    this.actionReason = '';
    this.actionReasonError.set('');
    this.showActionModal.set(true);
  }

  openCancelModal(): void {
    this.actionMode.set('cancel');
    this.actionReason = '';
    this.actionReasonError.set('');
    this.showActionModal.set(true);
  }

  closeActionModal(): void {
    if (this.isSubmittingAction()) return;
    this.actionReasonError.set('');
    this.showActionModal.set(false);
  }

  onActionReasonChange(): void {
    if (this.actionReasonError() && this.actionReason.trim()) {
      this.actionReasonError.set('');
    }
  }

  submitOrderAction(): void {
    const order = this.selectedOrder();
    if (!order || this.isSubmittingAction()) return;

    const reason = this.actionReason.trim();
    if (!reason) {
      this.actionReasonError.set('Vui lòng nhập lý do thực hiện thao tác trước khi xác nhận.');
      return;
    }
    this.actionReasonError.set('');

    this.isSubmittingAction.set(true);

    if (this.actionMode() === 'cancel') {
      this.orderService.cancelOrder(order.id, { reason }).subscribe({
        next: updated => {
          this.isSubmittingAction.set(false);
          this.showActionModal.set(false);
          this.selectedOrder.set(updated);
          this.loadOrderHistoryOnly(updated.id);
          this.loadOrders(this.currentPage());
          this.toastService.success(
            `Đã hủy đơn ${updated.order_code}. Tồn kho / giữ hàng đã được hoàn trả.`
          );
        },
        error: err => {
          this.isSubmittingAction.set(false);
          this.toastService.error(
            err?.error?.message || err?.error?.detail || 'Không thể hủy đơn hàng.'
          );
        }
      });
    } else {
      const nextStatus = this.targetNextStatus();
      this.orderService
        .updateOrderStatus(order.id, { status: nextStatus, note: reason })
        .subscribe({
          next: updated => {
            this.isSubmittingAction.set(false);
            this.showActionModal.set(false);
            this.selectedOrder.set(updated);
            this.loadOrderHistoryOnly(updated.id);
            this.loadOrders(this.currentPage());
            this.toastService.success(
              `Đã chuyển đơn ${updated.order_code} sang trạng thái ${this.formatStatusLabel(updated.status)}.`
            );
          },
          error: err => {
            this.isSubmittingAction.set(false);
            this.toastService.error(
              err?.error?.message || err?.error?.detail || 'Không thể cập nhật trạng thái đơn hàng.'
            );
          }
        });
    }
  }

  // ===========================================================================
  // ĐỊNH DẠNG HIỂN THỊ
  // ===========================================================================
  formatChannelLabel(channel: string): string {
    switch (channel) {
      case 'POS':
        return 'Tại quầy';
      case 'ONLINE':
        return 'Trực tuyến';
      default:
        return channel;
    }
  }

  getHistoryTone(status: string): 'ok' | 'danger' | 'warn' | 'info' {
    switch (status) {
      case 'PAID':
      case 'COMPLETED':
        return 'ok';
      case 'CANCELLED':
      case 'EXPIRED':
        return 'danger';
      case 'PENDING_PAYMENT':
        return 'warn';
      default:
        return 'info';
    }
  }

  formatStatusLabel(status: string): string {
    switch (status) {
      case 'PENDING_PAYMENT':
        return 'Chờ thanh toán';
      case 'PAID':
        return 'Đã thanh toán';
      case 'PROCESSING':
        return 'Đang xử lý';
      case 'SHIPPING':
        return 'Đang giao';
      case 'COMPLETED':
        return 'Hoàn thành';
      case 'CANCELLED':
        return 'Đã hủy';
      case 'EXPIRED':
        return 'Hết hạn';
      default:
        return status;
    }
  }

  formatPaymentStatusLabel(status: string): string {
    switch (status) {
      case 'UNPAID':
        return 'Chưa thu';
      case 'PAID':
        return 'Đã thu';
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

  formatQty(value: string | number | null | undefined): string {
    const num = Number(value ?? 0);
    if (Number.isNaN(num)) return '0';
    return num.toLocaleString('vi-VN', {
      minimumFractionDigits: 0,
      maximumFractionDigits: 3
    });
  }
}
