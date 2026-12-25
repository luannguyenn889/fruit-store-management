/**
 * Module: features/pos/pos.component.ts
 * Nhiệm vụ: Màn hình Bán hàng tại quầy POS (`/pos`).
 *           - Chọn sản phẩm từ CatalogService, hiển thị tồn khả dụng từ InventoryService.
 *           - Quản lý giỏ hàng bằng Angular Signals (`signal`, `computed`) hỗ trợ kg thập phân (0.250 kg).
 *           - Tra cứu / tạo nhanh khách hàng hoặc bán khách vãng lai.
 *           - Thanh toán CASH / BANK_QR (VietQR động + Short Polling 2.5s) / VNPAY_MOCK / MOMO_MOCK
 *             kèm Idempotency-Key, hiển thị lỗi thiếu tồn (INSUFFICIENT_STOCK),
 *             và in hóa đơn khổ K80 (80mm) bằng `@media print` + `window.print()`.
 */

import { Component, HostListener, OnDestroy, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Subscription } from 'rxjs';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import { CatalogService, Category, Product } from '../../core/services/catalog.service';
import { InventoryService } from '../../core/services/inventory.service';
import { CouponService, CouponValidateResponse } from '../../core/services/coupon.service';
import { Customer, Order, OrderService } from '../../core/services/order.service';
import { OrderEventsService } from '../../core/services/order-events.service';
import {
  isPosSoundEnabled,
  playPaymentSuccessSound,
  setPosSoundEnabled
} from '../../core/utils/sound.util';
import {
  Payment,
  PaymentMethod,
  PaymentService
} from '../../core/services/payment.service';
import { ToastService } from '../../core/services/toast.service';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

export interface PosCartItem {
  product: Product;
  quantity: number;
}

@Component({
  selector: 'app-pos',
  standalone: true,
  imports: [CommonModule, FormsModule, AdminLayoutComponent, SkeletonLoaderComponent],
  templateUrl: './pos.component.html',
  styleUrls: ['./pos.component.css']
})
export class PosComponent implements OnInit, OnDestroy {
  // Danh mục & Sản phẩm từ CatalogService
  categories = signal<Category[]>([]);
  products = signal<Product[]>([]);
  stockMap = signal<Map<string, number>>(new Map());
  isLoadingProducts = signal(false);
  productsError = signal('');

  searchQuery = signal('');
  selectedCategoryId = signal('');

  filteredProducts = computed(() => {
    const q = this.searchQuery().trim().toLowerCase();
    const catId = this.selectedCategoryId();
    return this.products().filter(p => {
      if (catId && p.category_id !== catId) return false;
      if (!q) return true;
      return (
        p.name.toLowerCase().includes(q) ||
        p.sku.toLowerCase().includes(q)
      );
    });
  });

  // Giỏ hàng POS bằng Angular Signals
  cart = signal<PosCartItem[]>([]);
  discountAmount = signal(0);
  couponCode = signal('');
  pointsToRedeem = signal(0);
  posCouponPreview = signal<CouponValidateResponse | null>(null);
  posCouponError = signal('');
  isCheckingPosCoupon = signal(false);
  enrollSelectedCustomerLoyalty = signal(false);
  orderNote = signal('');
  paymentMethod = signal<PaymentMethod>('CASH');
  customerCashInput = signal<number>(0);

  subtotal = computed(() =>
    this.cart().reduce(
      (sum, item) => sum + Math.round(item.quantity * Number(item.product.effective_price || item.product.price)),
      0
    )
  );

  maxRedeemablePoints = computed(() => {
    const cust = this.selectedCustomer();
    if (!cust || !cust.is_loyalty_member || cust.loyalty_points <= 0) {
      return 0;
    }
    const maxByOrder = Math.floor((this.subtotal() * 0.5) / 1000);
    return Math.max(0, Math.min(cust.loyalty_points, maxByOrder));
  });

  grandTotal = computed(() => {
    const pv = this.posCouponPreview();
    const serverAutoDisc = pv
      ? Math.round(
          Number(pv.coupon_discount_amount) +
            Number(pv.tier_discount_amount) +
            Number(pv.points_discount_amount || 0)
        )
      : 0;
    return Math.max(0, this.subtotal() - Math.max(0, this.discountAmount() || 0) - serverAutoDisc);
  });

  changeDue = computed(() =>
    Math.max(0, (this.customerCashInput() || 0) - this.grandTotal())
  );

  cashShortfall = computed(() => {
    const given = this.customerCashInput() || 0;
    const total = this.grandTotal();
    return given > 0 && given < total ? total - given : 0;
  });

  // Khách hàng (tra cứu / tạo mới / khách vãng lai)
  customerSearchQuery = '';
  customerResults = signal<Customer[]>([]);
  hasSearchedCustomers = signal(false);
  lastCustomerSearchQuery = signal('');
  selectedCustomer = signal<Customer | null>(null);
  isSearchingCustomers = signal(false);

  showCustomerModal = signal(false);
  newCustomerName = '';
  newCustomerPhone = '';
  newCustomerEmail = '';
  newCustomerDob = '';
  newCustomerIsLoyaltyMember = false;
  isSavingCustomer = signal(false);

  // Trạng thái thanh toán & Idempotency
  isSubmittingOrder = signal(false);
  stockErrorMessage = signal('');
  private currentIdempotencyKey: string | null = null;

  // Modal QR / Mock Gateway & Short Polling
  showPaymentModal = signal(false);
  activeOrder = signal<Order | null>(null);
  activePayment = signal<Payment | null>(null);
  isSimulatingCallback = signal(false);
  private countdownTimer: ReturnType<typeof setInterval> | null = null;
  readonly paymentSecondsLeft = signal<number | null>(null);
  readonly paymentCountdown = computed(() => {
    const seconds = this.paymentSecondsLeft();
    if (seconds === null) return null;
    const minutes = String(Math.floor(seconds / 60)).padStart(2, '0');
    return `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
  });

  private pollingTimer: ReturnType<typeof setInterval> | null = null;
  private pollingSub: Subscription | null = null;
  private handledPaymentIds = new Set<string>();

  // Modal In hóa đơn khổ K80
  showReceiptModal = signal(false);
  receiptOrder = signal<Order | null>(null);
  receiptPayment = signal<Payment | null>(null);
  receiptCashGiven = signal(0);
  receiptChangeDue = signal(0);
  posSoundEnabled = signal<boolean>(isPosSoundEnabled());

  constructor(
    public authService: AuthService,
    private catalogService: CatalogService,
    private inventoryService: InventoryService,
    private orderService: OrderService,
    private orderEventsService: OrderEventsService,
    private couponService: CouponService,
    private paymentService: PaymentService,
    private toastService: ToastService
  ) {}

  togglePosSound(): void {
    const next = !this.posSoundEnabled();
    this.posSoundEnabled.set(next);
    setPosSoundEnabled(next);
  }

  ngOnInit(): void {
    this.loadCatalogData();
    this.loadStockSummary();
  }

  ngOnDestroy(): void {
    this.stopPolling();
  }

  loadCatalogData(): void {
    this.isLoadingProducts.set(true);
    this.productsError.set('');

    this.catalogService.getCategories().subscribe({
      next: cats => this.categories.set(cats.filter(c => c.is_active)),
      error: () => {}
    });

    this.catalogService.getProducts({ page: 1, size: 100, status: 'ACTIVE' }).subscribe({
      next: res => {
        this.products.set(res.items);
        this.isLoadingProducts.set(false);
      },
      error: err => {
        this.productsError.set(
          err?.error?.message || err?.error?.detail || 'Không thể tải danh sách sản phẩm.'
        );
        this.isLoadingProducts.set(false);
      }
    });
  }

  loadStockSummary(): void {
    this.inventoryService.getStockSummary().subscribe({
      next: res => {
        const map = new Map<string, number>();
        for (const item of res.products) {
          map.set(item.product_id, Number(item.available_quantity));
        }
        this.stockMap.set(map);
      },
      error: () => {}
    });
  }

  getAvailableStock(productId: string): number | null {
    const map = this.stockMap();
    return map.has(productId) ? (map.get(productId) ?? 0) : null;
  }

  isOutOfStock(productId: string): boolean {
    const stock = this.getAvailableStock(productId);
    return stock !== null && stock <= 0;
  }

  getProductThumbUrl(product: Product): string | null {
    const primary = product.images?.find(img => img.is_primary) || product.images?.[0];
    return this.catalogService.resolveProductImageUrl(primary?.image_url);
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.showCustomerModal()) {
      this.closeCustomerModal();
    } else if (this.showPaymentModal()) {
      this.closePaymentModal();
    } else if (this.showReceiptModal()) {
      this.closeReceiptModal();
    }
  }

  // ===========================================================================
  // QUẢN LÝ GIỎ HÀNG POS (SIGNALS & COMPUTED)
  // ===========================================================================
  addToCart(product: Product): void {
    if (this.isOutOfStock(product.id)) {
      this.toastService.warning(`"${product.name}" hiện đã hết tồn kho khả dụng.`);
      return;
    }

    this.stockErrorMessage.set('');
    this.resetIdempotencyKey();

    const stepQty = product.unit === 'kg' ? 0.5 : 1;
    this.cart.update(items => {
      const idx = items.findIndex(i => i.product.id === product.id);
      if (idx >= 0) {
        const updated = [...items];
        updated[idx] = {
          ...updated[idx],
          quantity: this.roundQty(updated[idx].quantity + stepQty)
        };
        return updated;
      }
      return [...items, { product, quantity: 1 }];
    });
  }

  stepItemQuantity(productId: string, delta: number): void {
    const target = this.cart().find(i => i.product.id === productId);
    if (!target) return;
    const nextQty = this.roundQty(target.quantity + delta);
    if (nextQty <= 0) {
      this.removeFromCart(productId);
      return;
    }
    this.updateItemQuantity(productId, nextQty);
  }

  updateItemQuantity(productId: string, rawValue: string | number): void {
    this.stockErrorMessage.set('');
    this.resetIdempotencyKey();

    const qty = Number(rawValue);
    if (Number.isNaN(qty) || qty <= 0) return;

    this.cart.update(items =>
      items.map(item =>
        item.product.id === productId
          ? { ...item, quantity: this.roundQty(qty) }
          : item
      )
    );
  }

  removeFromCart(productId: string): void {
    this.stockErrorMessage.set('');
    this.resetIdempotencyKey();
    this.cart.update(items => items.filter(i => i.product.id !== productId));
  }

  clearCart(): void {
    this.cart.set([]);
    this.discountAmount.set(0);
    this.couponCode.set('');
    this.pointsToRedeem.set(0);
    this.posCouponPreview.set(null);
    this.posCouponError.set('');
    this.orderNote.set('');
    this.customerCashInput.set(0);
    this.stockErrorMessage.set('');
    this.resetIdempotencyKey();
  }

  getLineTotal(item: PosCartItem): number {
    return Math.round(item.quantity * Number(item.product.effective_price || item.product.price));
  }

  setExactCash(): void {
    this.customerCashInput.set(this.grandTotal());
  }

  addCashPreset(amount: number): void {
    this.customerCashInput.update(v => (v || 0) + amount);
  }

  // ===========================================================================
  // TRA CỨU & TẠO NHANH KHÁCH HÀNG
  // ===========================================================================
  searchCustomers(): void {
    const q = this.customerSearchQuery.trim();
    if (!q) {
      this.customerResults.set([]);
      this.hasSearchedCustomers.set(false);
      this.lastCustomerSearchQuery.set('');
      return;
    }

    this.isSearchingCustomers.set(true);
    this.hasSearchedCustomers.set(false);
    this.lastCustomerSearchQuery.set(q);
    this.orderService.searchCustomers(q, 1, 10).subscribe({
      next: res => {
        this.customerResults.set(res.items);
        this.hasSearchedCustomers.set(true);
        this.isSearchingCustomers.set(false);
      },
      error: err => {
        this.isSearchingCustomers.set(false);
        this.hasSearchedCustomers.set(false);
        this.toastService.error(this.extractError(err, 'Không thể tìm kiếm khách hàng.'));
      }
    });
  }

  onCustomerSearchQueryChange(): void {
    if (!this.customerSearchQuery.trim()) {
      this.customerResults.set([]);
      this.hasSearchedCustomers.set(false);
      this.lastCustomerSearchQuery.set('');
    }
  }

  selectCustomer(customer: Customer): void {
    this.selectedCustomer.set(customer);
    this.enrollSelectedCustomerLoyalty.set(false);
    this.customerResults.set([]);
    this.hasSearchedCustomers.set(false);
    this.lastCustomerSearchQuery.set('');
    this.customerSearchQuery = '';
    if (this.cart().length > 0 && (this.couponCode().trim() || customer.is_loyalty_member)) {
      this.validatePosCoupon();
    }
  }

  clearCustomer(): void {
    this.selectedCustomer.set(null);
    this.enrollSelectedCustomerLoyalty.set(false);
    this.pointsToRedeem.set(0);
    this.posCouponPreview.set(null);
    this.posCouponError.set('');
  }

  onPointsToRedeemChange(value: number | string): void {
    const parsed = Math.max(0, Math.floor(Number(value) || 0));
    this.pointsToRedeem.set(parsed);
  }

  validatePosCoupon(): void {
    if (this.cart().length === 0) {
      this.posCouponPreview.set(null);
      return;
    }
    this.isCheckingPosCoupon.set(true);
    this.posCouponError.set('');
    const code = this.couponCode().trim().toUpperCase();
    const cust = this.selectedCustomer();
    const pts = cust?.is_loyalty_member
      ? Math.max(0, Math.floor(Number(this.pointsToRedeem() || 0)))
      : 0;
    this.couponService
      .validateCoupon({
        code: code || null,
        channel: 'POS',
        customer_id: cust?.id ?? null,
        shipping_fee: '0.00',
        points_to_redeem: pts,
        items: this.cart().map(item => ({
          product_id: item.product.id,
          quantity: item.quantity.toFixed(3)
        }))
      })
      .subscribe({
        next: res => {
          this.posCouponPreview.set(res);
          this.isCheckingPosCoupon.set(false);
        },
        error: err => {
          this.isCheckingPosCoupon.set(false);
          this.posCouponPreview.set(null);
          this.posCouponError.set(
            err?.error?.message || err?.error?.detail || 'Mã khuyến mãi không hợp lệ.'
          );
        }
      });
  }

  openCreateCustomerModal(): void {
    this.newCustomerName = '';
    this.newCustomerPhone = this.customerSearchQuery.trim();
    this.newCustomerEmail = '';
    this.newCustomerDob = '';
    this.newCustomerIsLoyaltyMember = false;
    this.showCustomerModal.set(true);
  }

  closeCustomerModal(): void {
    if (this.isSavingCustomer()) return;
    this.showCustomerModal.set(false);
  }

  submitCreateCustomer(): void {
    if (!this.newCustomerName.trim()) {
      this.toastService.warning('Vui lòng nhập họ tên khách hàng.');
      return;
    }

    this.isSavingCustomer.set(true);
    this.orderService
      .createCustomer({
        full_name: this.newCustomerName.trim(),
        phone: this.newCustomerPhone.trim() || undefined,
        email: this.newCustomerEmail.trim() || undefined,
        date_of_birth: this.newCustomerDob || null,
        is_loyalty_member: this.newCustomerIsLoyaltyMember
      })
      .subscribe({
        next: created => {
          this.isSavingCustomer.set(false);
          this.showCustomerModal.set(false);
          this.selectedCustomer.set(created);
          this.customerResults.set([]);
          this.customerSearchQuery = '';
          this.toastService.success(
            created.is_loyalty_member
              ? `Đã thêm thành viên ${created.full_name} (tích điểm đã bật).`
              : `Đã thêm khách hàng ${created.full_name}.`
          );
        },
        error: err => {
          this.isSavingCustomer.set(false);
          this.toastService.error(this.extractError(err, 'Không thể tạo khách hàng mới.'));
        }
      });
  }

  // ===========================================================================
  // TẠO ĐƠN POS + THANH TOÁN + SHORT POLLING QR + IN K80
  // ===========================================================================
  submitCheckout(): void {
    if (this.cart().length === 0) {
      this.toastService.warning('Giỏ hàng POS đang trống.');
      return;
    }

    if (this.discountAmount() < 0) {
      this.toastService.warning('Số tiền giảm giá không được âm.');
      return;
    }

    if (this.paymentMethod() === 'CASH' && this.customerCashInput() > 0 && this.customerCashInput() < this.grandTotal()) {
      this.toastService.warning('Tiền khách đưa đang nhỏ hơn tổng tiền cần thanh toán.');
      return;
    }

    this.stockErrorMessage.set('');
    this.isSubmittingOrder.set(true);

    const orderKey = this.getOrCreateIdempotencyKey();

    this.orderService
      .createPosOrder(
        {
          customer_id: this.selectedCustomer()?.id ?? null,
          channel: 'POS',
          discount_amount: String(this.discountAmount() || 0),
          coupon_code: this.couponCode().trim().toUpperCase() || null,
          points_to_redeem: this.selectedCustomer()?.is_loyalty_member
            ? Math.max(0, Math.floor(Number(this.pointsToRedeem() || 0)))
            : 0,
          enroll_loyalty: this.enrollSelectedCustomerLoyalty(),
          note: this.orderNote().trim() || undefined,
          idempotency_key: orderKey,
          items: this.cart().map(item => ({
            product_id: item.product.id,
            quantity: item.quantity.toFixed(3)
          }))
        },
        orderKey
      )
      .subscribe({
        next: order => {
          this.activeOrder.set(order);
          this.couponCode.set('');
          this.pointsToRedeem.set(0);
          this.posCouponPreview.set(null);
          this.posCouponError.set('');
          this.enrollSelectedCustomerLoyalty.set(false);
          this.initiatePayment(order, orderKey);
        },
        error: err => {
          this.isSubmittingOrder.set(false);
          const msg = this.extractStockOrOrderError(err);
          this.stockErrorMessage.set(msg);
          this.toastService.error(msg);
        }
      });
  }

  private initiatePayment(order: Order, orderKey: string): void {
    const paymentKey = `pay-${orderKey}`;
    const method = this.paymentMethod();

    this.paymentService
      .createPayment(
        {
          order_id: order.id,
          order_code: order.order_code,
          amount: order.total_amount,
          method,
          idempotency_key: paymentKey
        },
        paymentKey
      )
      .subscribe({
        next: payment => {
          this.activePayment.set(payment);

          if (payment.status === 'SUCCEEDED') {
            this.handlePaymentSucceeded(order, payment);
            return;
          }

          if (method === 'CASH') {
            this.paymentService.confirmPayment(payment.id).subscribe({
              next: confirmed => this.handlePaymentSucceeded(order, confirmed),
              error: err => {
                this.isSubmittingOrder.set(false);
                this.toastService.error(this.extractError(err, 'Không thể xác nhận thu tiền mặt.'));
              }
            });
            return;
          }

          // BANK_QR / VNPAY_MOCK / MOMO_MOCK: mở modal QR/mock và bật Short Polling 2.5s
          this.isSubmittingOrder.set(false);
          this.showPaymentModal.set(true);
          this.startPollingPayment(payment.id, order);
        },
        error: err => {
          this.isSubmittingOrder.set(false);
          this.toastService.error(
            this.extractError(err, 'Không thể khởi tạo giao dịch thanh toán.')
          );
        }
      });
  }

  private startPollingPayment(paymentId: string, order: Order): void {
    this.stopPolling();
    const deadline = Date.parse(order.payment_deadline_at ?? '');
    const updateCountdown = () => {
      this.paymentSecondsLeft.set(
        Number.isFinite(deadline) ? Math.max(0, Math.ceil((deadline - Date.now()) / 1000)) : null
      );
    };
    updateCountdown();
    if ((this.paymentSecondsLeft() ?? 0) > 0) {
      this.countdownTimer = setInterval(updateCountdown, 1000);
    }
    this.pollingSub = this.orderEventsService.watchOrder(order.id).subscribe({
      next: event => {
        if (this.handledPaymentIds.has(paymentId) || this.isSimulatingCallback()) {
          return;
        }
        if (event.type === 'order_paid') {
          this.stopPolling();
          this.showPaymentModal.set(false);
          this.paymentService.getPaymentById(paymentId).subscribe({
            next: latest => {
              this.activePayment.set(latest);
              const updatedOrder: Order = {
                ...order,
                status: event.status || 'PAID',
                payment_status: 'PAID',
                points_earned: event.points_earned ?? order.points_earned
              };
              this.handlePaymentSucceeded(updatedOrder, latest);
            },
            error: () => {
              const fallbackPayment = this.activePayment();
              if (fallbackPayment) {
                const updatedOrder: Order = {
                  ...order,
                  status: event.status || 'PAID',
                  payment_status: 'PAID',
                  points_earned: event.points_earned ?? order.points_earned
                };
                this.handlePaymentSucceeded(updatedOrder, { ...fallbackPayment, status: 'SUCCEEDED' });
              }
            }
          });
        } else if (event.type === 'order_failed' || event.type === 'order_closed') {
          this.handledPaymentIds.add(paymentId);
          this.stopPolling();
          this.showPaymentModal.set(false);
          this.toastService.error(
            `Thanh toán đơn ${order.order_code} không thành công hoặc đã đóng. Hệ thống đã giải phóng giữ hàng.`
          );
          this.loadStockSummary();
        }
      }
    });
  }

  private stopPolling(): void {
    if (this.countdownTimer !== null) {
      clearInterval(this.countdownTimer);
      this.countdownTimer = null;
    }
    if (this.pollingTimer) {
      clearInterval(this.pollingTimer);
      this.pollingTimer = null;
    }
    if (this.pollingSub) {
      this.pollingSub.unsubscribe();
      this.pollingSub = null;
    }
  }

  simulateGatewayCallback(status: 'SUCCEEDED' | 'FAILED'): void {
    const payment = this.activePayment();
    const order = this.activeOrder();
    if (!payment || !order || this.isSimulatingCallback() || this.handledPaymentIds.has(payment.id)) {
      return;
    }

    // Dừng polling ngay trước khi gọi callback để tránh race condition sinh 2 toast
    this.stopPolling();
    this.isSimulatingCallback.set(true);
    this.paymentService
      .simulateCallback({
        payment_id: payment.id,
        order_id: order.id,
        provider_transaction_id: payment.provider_transaction_id || `MOCK-${Date.now()}`,
        status,
        provider_event_id: `evt-${payment.id}-${status}-${Date.now()}`
      })
      .subscribe({
        next: updated => {
          this.isSimulatingCallback.set(false);
          this.activePayment.set(updated);
          if (updated.status === 'SUCCEEDED') {
            this.showPaymentModal.set(false);
            this.handlePaymentSucceeded(order, updated);
          } else if (updated.status === 'FAILED') {
            if (!this.handledPaymentIds.has(updated.id)) {
              this.handledPaymentIds.add(updated.id);
              this.showPaymentModal.set(false);
              this.toastService.error(
                `Thanh toán đơn ${order.order_code} thất bại. Giữ hàng đã được hoàn trả.`
              );
              this.loadStockSummary();
            }
          }
        },
        error: err => {
          this.isSimulatingCallback.set(false);
          if (this.showPaymentModal()) {
            this.startPollingPayment(payment.id, order);
          }
          this.toastService.error(this.extractError(err, 'Không thể gửi callback mô phỏng.'));
        }
      });
  }

  closePaymentModal(): void {
    this.stopPolling();
    this.showPaymentModal.set(false);
  }

  private handlePaymentSucceeded(order: Order, payment: Payment): void {
    if (this.handledPaymentIds.has(payment.id)) {
      return;
    }
    this.handledPaymentIds.add(payment.id);
    this.isSubmittingOrder.set(false);
    this.toastService.success(
      `Thanh toán thành công đơn ${order.order_code} (${this.formatVnd(payment.amount)}).`
    );

    // Lưu snapshot cho hóa đơn K80 trước khi dọn giỏ hàng
    const cashGiven =
      payment.method === 'CASH'
        ? this.customerCashInput() || Number(payment.amount)
        : Number(payment.amount);
    const change = Math.max(0, cashGiven - Number(payment.amount));

    this.receiptOrder.set(order);
    this.receiptPayment.set(payment);
    this.receiptCashGiven.set(cashGiven);
    this.receiptChangeDue.set(change);
    this.showReceiptModal.set(true);

    if (this.posSoundEnabled()) {
      playPaymentSuccessSound();
    }
    window.setTimeout(() => {
      document.getElementById('posPrintReceiptBtn')?.focus();
    }, 60);

    this.clearCart();
    this.selectedCustomer.set(null);
    this.loadStockSummary();
  }

  getQrImageUrl(payment: Payment, order: Order): string {
    if (payment.qr_url) return payment.qr_url;
    const amount = Math.round(Number(payment.amount || 0));
    const addInfo = encodeURIComponent(order.order_code);
    return `https://img.vietqr.io/image/VCB-1029384756-compact2.png?amount=${amount}&addInfo=${addInfo}`;
  }

  printReceipt(): void {
    window.print();
  }

  closeReceiptModal(): void {
    this.showReceiptModal.set(false);
    this.receiptOrder.set(null);
    this.receiptPayment.set(null);
  }

  // ===========================================================================
  // TIỆN ÍCH
  // ===========================================================================
  private getOrCreateIdempotencyKey(): string {
    if (!this.currentIdempotencyKey) {
      this.currentIdempotencyKey =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `pos-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    }
    return this.currentIdempotencyKey;
  }

  private resetIdempotencyKey(): void {
    this.currentIdempotencyKey = null;
  }

  private roundQty(val: number): number {
    return Math.round(val * 1000) / 1000;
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

  formatUnitLabel(unit: string | null | undefined): string {
    const normalized = (unit || '').trim().toLowerCase();
    switch (normalized) {
      case 'kg':
        return 'kg';
      case 'hop':
        return 'hộp';
      case 'qua':
        return 'quả';
      default:
        return unit || '';
    }
  }

  formatMethodLabel(method: string): string {
    switch (method) {
      case 'CASH':
        return 'Tiền mặt (CASH)';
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

  private extractStockOrOrderError(err: any): string {
    const code = err?.error?.code || err?.error?.detail?.code;
    const detailMsg =
      err?.error?.message ||
      err?.error?.detail?.message ||
      (typeof err?.error?.detail === 'string' ? err.error.detail : '');
    if (code === 'INSUFFICIENT_STOCK') {
      return detailMsg || 'Không đủ tồn kho khả dụng để tạo đơn hàng.';
    }
    if (code === 'ORDER_REQUIRES_MANAGER_APPROVAL') {
      return detailMsg || 'Đơn hàng tại quầy vượt hạn mức nhân viên. Vui lòng nhờ Quản lý (MANAGER) tạo/duyệt đơn.';
    }
    if (code === 'ORDER_TOO_MANY_ITEMS' || code === 'RATE_LIMIT_EXCEEDED') {
      return detailMsg || 'Không thể tạo đơn hàng POS. Vui lòng kiểm tra lại.';
    }
    return detailMsg || 'Không thể tạo đơn hàng POS. Vui lòng kiểm tra lại.';
  }

  private extractError(err: any, fallback: string): string {
    return err?.error?.message || err?.error?.detail || fallback;
  }
}
