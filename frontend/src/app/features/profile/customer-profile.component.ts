/**
 * Module: features/profile/customer-profile.component.ts
 * Nhiệm vụ: Màn hình Tài khoản Khách hàng (`/profile`) bọc trong `StorefrontLayoutComponent`:
 *           - Cập nhật hồ sơ cá nhân (`PATCH /api/v1/auth/me`) qua `#profile-name`, `#profile-phone`.
 *           - Đổi mật khẩu (`POST /api/v1/auth/change-password`) qua `#curr-pwd`, `#new-pwd`, `#confirm-pwd`.
 *           - Hiển thị khối trạng thái trung thực cho mục Đơn hàng của tôi (chờ Order Service).
 */

import { Component, ElementRef, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { AuthService, User } from '../../core/services/auth.service';
import { Coupon, CouponService } from '../../core/services/coupon.service';
import { PromotionWalletService } from '../../core/services/promotion-wallet.service';
import {
  CustomerLoyaltySummary,
  LoyaltyLedgerEntry,
  LoyaltyService
} from '../../core/services/loyalty.service';
import { Order, OrderService } from '../../core/services/order.service';
import { ToastService } from '../../core/services/toast.service';
import { StorefrontLayoutComponent } from '../../core/layout/storefront-layout/storefront-layout.component';
import { PaginationComponent } from '../../shared/components/pagination/pagination.component';

@Component({
  selector: 'app-customer-profile',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    RouterLink,
    StorefrontLayoutComponent,
    PaginationComponent
  ],
  templateUrl: './customer-profile.component.html',
  styleUrls: ['./customer-profile.component.css']
})
export class CustomerProfileComponent implements OnInit {
  private readonly hostElement = inject<ElementRef<HTMLElement>>(ElementRef);
  private modalTrigger: HTMLElement | null = null;
  currentUser = computed(() => this.authService.currentUser());
  canViewMyOrders = computed(() => this.authService.hasRole('CUSTOMER'));

  profileFullName = '';
  profilePhone = '';
  isSavingProfile = signal(false);

  currentPassword = '';
  newPasswordInput = '';
  confirmPasswordInput = '';
  showPasswords = false;
  isSavingPassword = signal(false);

  myOrders = signal<Order[]>([]);
  totalOrders = signal(0);
  currentOrdersPage = signal(1);
  ordersPageSize = signal(10);
  totalOrdersPages = signal(1);
  isLoadingOrders = signal(false);
  ordersError = signal('');

  selectedOrder = signal<Order | null>(null);
  isLoadingOrderDetail = signal(false);
  orderDetailError = signal('');
  cancelOrderTarget = signal<Order | null>(null);
  cancelReason = 'Khách hàng hủy đơn từ trang tài khoản.';
  isCancellingOrder = signal(false);

  // Thành viên thân thiết, VIP, sổ cái điểm & voucher của tôi
  loyaltySummary = signal<CustomerLoyaltySummary | null>(null);
  isLoadingLoyalty = signal(false);
  isEnrollingLoyalty = signal(false);
  enrollDob = '';
  ledgerEntries = signal<LoyaltyLedgerEntry[]>([]);
  ledgerTotal = signal(0);
  ledgerPage = signal(1);
  ledgerPages = signal(1);
  ledgerFilterType = '';
  myVouchers = signal<Coupon[]>([]);
  voucherTab = signal<'all' | 'saved' | 'vip' | 'expiring'>('all');
  copiedVoucherCode = signal<string | null>(null);
  readonly walletService = inject(PromotionWalletService);

  readonly savedVouchers = computed(() => {
    const saved = new Set(this.walletService.savedCodes());
    return this.myVouchers().filter(v => saved.has(v.code));
  });
  readonly vipVouchers = computed(() =>
    this.myVouchers().filter(
      v => v.source_type === 'TIER_REWARD' || !!(v.eligible_tiers && v.eligible_tiers.length > 0)
    )
  );
  readonly expiringOrBirthdayVouchers = computed(() =>
    this.myVouchers().filter(
      v => v.source_type === 'BIRTHDAY_AUTO' || this.walletService.isExpiringSoon(v, 7)
    )
  );
  readonly displayedVouchers = computed(() => {
    switch (this.voucherTab()) {
      case 'saved':
        return this.savedVouchers();
      case 'vip':
        return this.vipVouchers();
      case 'expiring':
        return this.expiringOrBirthdayVouchers();
      default:
        return this.myVouchers();
    }
  });

  constructor(
    public authService: AuthService,
    private toastService: ToastService,
    private orderService: OrderService,
    private loyaltyService: LoyaltyService,
    private couponService: CouponService
  ) {}

  ngOnInit(): void {
    const cached = this.currentUser();
    if (cached) {
      this.syncProfileForm(cached);
    }
    if (this.canViewMyOrders()) {
      this.loadMyOrders();
      this.loadMyLoyaltyAndVouchers();
    }

    // Đồng bộ lại thông tin mới nhất từ backend sau khi tải trang / F5
    if (this.authService.getToken()) {
      this.authService.getProfile().subscribe({
        next: user => this.syncProfileForm(user),
        error: () => {
          // Giữ thông tin từ phiên hiện tại nếu không tải lại được
        }
      });
    }
  }

  loadMyOrders(page = 1): void {
    if (!this.canViewMyOrders()) return;
    this.isLoadingOrders.set(true);
    this.ordersError.set('');
    this.currentOrdersPage.set(page);
    this.orderService.getOrders({
      channel: 'ONLINE',
      page,
      limit: this.ordersPageSize()
    }).subscribe({
      next: response => {
        this.myOrders.set(response.items);
        this.totalOrders.set(response.total);
        this.totalOrdersPages.set(Math.max(1, response.pages));
        this.isLoadingOrders.set(false);
      },
      error: err => {
        this.ordersError.set(
          err.error?.message || err.error?.detail || 'Không thể tải đơn hàng của bạn.'
        );
        this.isLoadingOrders.set(false);
      }
    });
  }

  viewOrderDetails(order: Order): void {
    this.modalTrigger = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    this.selectedOrder.set(order);
    this.orderDetailError.set('');
    this.isLoadingOrderDetail.set(true);
    this.focusAfterRender();
    this.orderService.getOrderById(order.id).subscribe({
      next: detail => {
        this.selectedOrder.set(detail);
        this.isLoadingOrderDetail.set(false);
      },
      error: err => {
        this.orderDetailError.set(
          err.error?.message || err.error?.detail || 'Không thể tải chi tiết đơn hàng.'
        );
        this.isLoadingOrderDetail.set(false);
      }
    });
  }

  closeOrderDetails(): void {
    this.selectedOrder.set(null);
    this.orderDetailError.set('');
    this.restoreModalFocus();
  }

  openCancelOrder(order: Order): void {
    if (order.status !== 'PENDING_PAYMENT') return;
    this.modalTrigger = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    this.cancelReason = 'Khách hàng hủy đơn từ trang tài khoản.';
    this.cancelOrderTarget.set(order);
    this.focusAfterRender();
  }

  closeCancelOrder(): void {
    if (this.isCancellingOrder()) return;
    this.cancelOrderTarget.set(null);
    this.restoreModalFocus();
  }

  onModalKeydown(event: KeyboardEvent, modalSelector: string): void {
    if (event.key === 'Escape') {
      if (this.cancelOrderTarget()) {
        this.closeCancelOrder();
      } else {
        this.closeOrderDetails();
      }
      return;
    }
    if (event.key !== 'Tab') return;

    const modal = this.hostElement.nativeElement.querySelector<HTMLElement>(modalSelector);
    if (!modal) return;
    const focusable = Array.from(modal.querySelectorAll<HTMLElement>(
      'button:not([disabled]), a[href], input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
    ));
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  submitCancelOrder(): void {
    const order = this.cancelOrderTarget();
    const reason = this.cancelReason.trim();
    if (!order || order.status !== 'PENDING_PAYMENT' || this.isCancellingOrder()) return;
    if (!reason) {
      this.toastService.warning('Vui lòng nhập lý do hủy đơn.');
      return;
    }

    this.isCancellingOrder.set(true);
    this.orderService.cancelOrder(order.id, { reason }).subscribe({
      next: () => {
        this.isCancellingOrder.set(false);
        this.cancelOrderTarget.set(null);
        this.restoreModalFocus();
        this.toastService.success(`Đã gửi yêu cầu hủy đơn ${order.order_code}.`);
        this.loadMyOrders(this.currentOrdersPage());
      },
      error: err => {
        this.isCancellingOrder.set(false);
        this.toastService.error(
          err.error?.message || err.error?.detail || 'Không thể hủy đơn hàng.'
        );
      }
    });
  }

  formatStatusLabel(status: string): string {
    switch (status) {
      case 'PENDING_PAYMENT': return 'Chờ thanh toán';
      case 'PAID': return 'Đã thanh toán';
      case 'PROCESSING': return 'Đang xử lý';
      case 'SHIPPING': return 'Đang giao';
      case 'COMPLETED': return 'Hoàn thành';
      case 'CANCELLED': return 'Đã hủy';
      case 'EXPIRED': return 'Hết hạn';
      default: return status;
    }
  }

  formatPaymentStatusLabel(status: string): string {
    switch (status) {
      case 'UNPAID': return 'Chưa thanh toán';
      case 'PAID': return 'Đã thanh toán';
      case 'FAILED': return 'Thanh toán thất bại';
      case 'REFUNDED': return 'Đã hoàn tiền';
      default: return status;
    }
  }

  formatVnd(value: string | number): string {
    const amount = Number(value);
    return Number.isFinite(amount) ? `${Math.round(amount).toLocaleString('vi-VN')} đ` : '—';
  }

  formatQuantity(value: string | number): string {
    const quantity = Number(value);
    return Number.isFinite(quantity)
      ? quantity.toLocaleString('vi-VN', { maximumFractionDigits: 3 })
      : '—';
  }

  private syncProfileForm(user: User): void {
    this.profileFullName = user.full_name || '';
    this.profilePhone = user.phone || '';
  }

  private focusAfterRender(): void {
    window.setTimeout(() => {
      this.hostElement.nativeElement.querySelector<HTMLElement>(
        '.profile-modal-header button'
      )?.focus();
    });
  }

  private restoreModalFocus(): void {
    window.setTimeout(() => this.modalTrigger?.focus());
  }

  submitProfileUpdate(): void {
    if (!this.profileFullName.trim() || this.profileFullName.trim().length < 2) {
      this.toastService.error('Họ và tên phải có tối thiểu 2 ký tự.');
      return;
    }

    this.isSavingProfile.set(true);
    this.authService
      .updateProfile({
        full_name: this.profileFullName.trim(),
        phone: this.profilePhone.trim() || undefined
      })
      .subscribe({
        next: user => {
          this.isSavingProfile.set(false);
          this.syncProfileForm(user);
          this.toastService.success('Đã cập nhật thông tin hồ sơ cá nhân thành công.');
        },
        error: err => {
          this.isSavingProfile.set(false);
          this.toastService.error(
            err.error?.message || err.error?.detail || 'Không thể cập nhật hồ sơ cá nhân.'
          );
        }
      });
  }

  submitChangePassword(): void {
    if (!this.currentPassword) {
      this.toastService.error('Vui lòng nhập mật khẩu hiện tại.');
      return;
    }

    if (!this.newPasswordInput || this.newPasswordInput.length < 6) {
      this.toastService.error('Mật khẩu mới phải có tối thiểu 6 ký tự.');
      return;
    }

    if (this.newPasswordInput !== this.confirmPasswordInput) {
      this.toastService.error('Mật khẩu xác nhận không khớp với mật khẩu mới.');
      return;
    }

    this.isSavingPassword.set(true);
    this.authService
      .changePassword({
        current_password: this.currentPassword,
        new_password: this.newPasswordInput
      })
      .subscribe({
        next: () => {
          this.isSavingPassword.set(false);
          this.currentPassword = '';
          this.newPasswordInput = '';
          this.confirmPasswordInput = '';
          this.toastService.success('Đã đổi mật khẩu thành công.');
        },
        error: err => {
          this.isSavingPassword.set(false);
          this.toastService.error(
            err.error?.message || err.error?.detail || 'Mật khẩu hiện tại không chính xác.'
          );
        }
      });
  }

  // ===========================================================================
  // THÀNH VIÊN THÂN THIẾT, VIP, SỔ CÁI ĐIỂM & VOUCHER CỦA TÔI
  // ===========================================================================
  loadMyLoyaltyAndVouchers(): void {
    if (!this.canViewMyOrders()) return;
    this.isLoadingLoyalty.set(true);
    this.loyaltyService.getMyLoyalty().subscribe({
      next: summary => {
        this.loyaltySummary.set(summary);
        this.enrollDob = summary.date_of_birth || '';
        this.isLoadingLoyalty.set(false);
        this.loadMyLedger(summary.customer_id, 1);
      },
      error: () => {
        this.isLoadingLoyalty.set(false);
      }
    });

    this.couponService.getAvailableCoupons('ONLINE').subscribe({
      next: coupons => this.myVouchers.set(coupons),
      error: () => {}
    });
  }

  enrollLoyaltyMembership(): void {
    this.isEnrollingLoyalty.set(true);
    this.loyaltyService.enrollMe(this.enrollDob || null).subscribe({
      next: summary => {
        this.loyaltySummary.set(summary);
        this.enrollDob = summary.date_of_birth || '';
        this.isEnrollingLoyalty.set(false);
        this.toastService.success(
          'Bạn đã đăng ký thành công chương trình thành viên thân thiết Fresh Orchard.'
        );
        this.loadMyLedger(summary.customer_id, 1);
        this.couponService.getAvailableCoupons('ONLINE').subscribe({
          next: coupons => this.myVouchers.set(coupons),
          error: () => {}
        });
      },
      error: err => {
        this.isEnrollingLoyalty.set(false);
        this.toastService.error(
          err?.error?.message || 'Không thể đăng ký thành viên lúc này.'
        );
      }
    });
  }

  saveMyDateOfBirth(): void {
    const summary = this.loyaltySummary();
    if (!summary) return;
    this.isEnrollingLoyalty.set(true);
    this.orderService
      .updateCustomer(summary.customer_id, { date_of_birth: this.enrollDob || null })
      .subscribe({
        next: () => {
          this.isEnrollingLoyalty.set(false);
          this.toastService.success('Đã cập nhật ngày sinh để nhận voucher sinh nhật tự động.');
          this.loadMyLoyaltyAndVouchers();
        },
        error: err => {
          this.isEnrollingLoyalty.set(false);
          this.toastService.error(err?.error?.message || 'Không thể lưu ngày sinh.');
        }
      });
  }

  loadMyLedger(customerId: string, page = 1): void {
    this.ledgerPage.set(page);
    this.loyaltyService
      .getCustomerLedger(customerId, page, 10, this.ledgerFilterType || undefined)
      .subscribe({
        next: res => {
          this.ledgerEntries.set(res.items);
          this.ledgerTotal.set(res.total);
          this.ledgerPages.set(Math.max(1, res.pages));
        },
        error: () => {}
      });
  }

  toggleSaveVoucher(code: string): void {
    const saved = this.walletService.toggleSave(code);
    if (saved) {
      this.toastService.success(`Đã lưu mã ${code} vào ví voucher.`);
    } else {
      this.toastService.info(`Đã bỏ lưu mã ${code}.`);
    }
  }

  copyVoucherCode(code: string): void {
    if (!navigator.clipboard) {
      this.toastService.info(`Mã voucher của bạn: ${code}`);
      return;
    }
    navigator.clipboard
      .writeText(code)
      .then(() => {
        this.copiedVoucherCode.set(code);
        this.toastService.success(`Đã sao chép mã ${code}.`);
        setTimeout(() => {
          if (this.copiedVoucherCode() === code) {
            this.copiedVoucherCode.set(null);
          }
        }, 2000);
      })
      .catch(() => this.toastService.info(`Mã voucher: ${code}`));
  }

  formatVoucherValue(c: Coupon): string {
    if (c.discount_type === 'PERCENT') {
      return `Giảm ${Number(c.discount_value)}%${
        c.max_discount_amount ? ' (tối đa ' + this.formatVnd(c.max_discount_amount) + ')' : ''
      }`;
    }
    if (c.discount_type === 'FREESHIP') {
      return Number(c.discount_value) > 0
        ? `Freeship tối đa ${this.formatVnd(c.discount_value)}`
        : 'Miễn phí giao hàng';
    }
    return `Giảm ${this.formatVnd(c.discount_value)}`;
  }

  formatLedgerEntryType(type: string): string {
    switch (type) {
      case 'EARN':
        return 'Tích điểm mua hàng';
      case 'REDEEM':
        return 'Quy đổi giảm giá';
      case 'BONUS':
        return 'Điểm thưởng / Hoàn điểm';
      case 'REFUND_CLAWBACK':
        return 'Thu hồi hoàn tiền';
      case 'EXPIRE':
        return 'Hết hạn điểm';
      default:
        return type;
    }
  }
}
