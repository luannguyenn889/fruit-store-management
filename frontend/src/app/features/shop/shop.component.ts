/**
 * Module: features/shop/shop.component.ts
 * Nhiệm vụ: Trang Cửa hàng trực tuyến (Storefront) dành cho Khách hàng (`/shop`).
 *           - Hiển thị danh mục trái cây đang kích hoạt (`is_active = true`) và sản phẩm đang bán (`ACTIVE`).
 *           - Hỗ trợ tìm kiếm theo tên/SKU/xuất xứ, lọc theo danh mục, phân trang và xem chi tiết sản phẩm.
 *           - Hỗ trợ giỏ hàng theo đơn vị, tạo đơn ONLINE, khởi tạo thanh toán và đếm ngược TTL 15 phút.
 */

import { Component, DestroyRef, ElementRef, OnInit, computed, effect, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, RouterLink } from '@angular/router';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { AuthService } from '../../core/services/auth.service';
import {
  CatalogService,
  Category,
  Product,
  StorageCondition
} from '../../core/services/catalog.service';
import { ChatContextService } from '../../core/services/chat-context.service';
import {
  Coupon,
  CouponService,
  CouponValidateResponse
} from '../../core/services/coupon.service';
import {
  CouponRecommendation,
  PromotionWalletService
} from '../../core/services/promotion-wallet.service';
import {
  CustomerLoyaltySummary,
  LoyaltyService
} from '../../core/services/loyalty.service';
import { Subscription } from 'rxjs';
import { Order, OrderService } from '../../core/services/order.service';
import { OrderEventsService } from '../../core/services/order-events.service';
import { OrderLimitService, OrderLimitSettings } from '../../core/services/order-limit.service';
import { NotificationService } from '../../core/services/notification.service';
import { Payment, PaymentMethod, PaymentService } from '../../core/services/payment.service';
import { InventoryService } from '../../core/services/inventory.service';
import { ToastService } from '../../core/services/toast.service';
import { ShopCartBadgeService } from '../../core/services/shop-cart-badge.service';
import { StorefrontLayoutComponent } from '../../core/layout/storefront-layout/storefront-layout.component';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';
import { PaginationComponent } from '../../shared/components/pagination/pagination.component';

@Component({
  selector: 'app-shop',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    RouterLink,
    StorefrontLayoutComponent,
    SkeletonLoaderComponent,
    PaginationComponent
  ],
  templateUrl: './shop.component.html',
  styleUrls: ['./shop.component.css']
})
export class ShopComponent implements OnInit {
  categories = signal<Category[]>([]);
  products = signal<Product[]>([]);
  totalProducts = signal(0);
  currentPage = signal(1);
  pageSize = signal(12);
  totalPages = signal(1);

  searchQuery = '';
  selectedCategoryId = signal<string>('');
  priceRange = signal('all');
  sortBy = signal<'' | 'price_asc' | 'price_desc'>('');

  isLoading = signal(false);
  loadError = signal('');
  stockByProduct = signal<Record<string, number>>({});
  isStockLoaded = signal(false);
  stockError = signal('');

  selectedProduct = signal<Product | null>(null);
  failedImageIds = signal<Set<string>>(new Set());
  cart = signal<Array<{ product: Product; quantity: number }>>([]);
  cartItemCount = computed(() => this.cart().length);
  cartSubtotal = computed(() =>
    this.cart().reduce(
      (total, item) => total + Number(item.product.effective_price || item.product.price) * item.quantity,
      0
    )
  );
  isLoggedIn = computed(() => this.authService.isLoggedIn());
  isCustomer = computed(() => this.authService.hasRole('CUSTOMER'));
  isCheckoutEnabled = computed(
    () => this.isCustomer() && this.cart().length > 0 && !this.isSubmittingCheckout()
  );
  pickupLocation = 'Cửa hàng & Kho Trung Tâm';
  paymentMethod = signal<PaymentMethod>('BANK_QR');
  activeOrder = signal<Order | null>(null);
  activePayment = signal<Payment | null>(null);
  countdownSeconds = signal(0);
  countdownExpired = signal(false);
  isSubmittingCheckout = signal(false);
  isCreatingPayment = signal(false);
  isRefreshingOrder = signal(false);
  isCancellingOrder = signal(false);
  showCancelConfirm = signal(false);
  cancelReason = signal('Đổi ý / muốn chọn lại sản phẩm');
  copiedField = signal<'code' | 'content' | null>(null);
  checkoutError = signal('');
  paymentError = signal('');
  isCartDrawerOpen = signal(false);
  isSimulatingPayment = signal(false);
  isStickyBarDismissed = signal(false);
  shopView = signal<'catalog' | 'checkout'>('catalog');

  // Khuyến mãi (Coupon) & Khách hàng thân thiết (Loyalty) tại Checkout ONLINE
  myLoyalty = signal<CustomerLoyaltySummary | null>(null);
  availableCoupons = signal<Coupon[]>([]);
  publicPromotions = signal<Coupon[]>([]);
  promoBannerDismissed = signal(false);
  couponCodeInput = signal('');
  appliedCouponCode = signal<string | null>(null);
  pointsToRedeem = signal(0);
  enrollLoyaltyOnCheckout = signal(false);
  pricingPreview = signal<CouponValidateResponse | null>(null);
  isValidatingCoupon = signal(false);
  couponValidationError = signal('');
  estimatedPayableTotal = computed(() => {
    const preview = this.pricingPreview();
    if (preview) return Number(preview.estimated_total);
    return this.cartSubtotal();
  });

  // Giới hạn đơn hàng tải từ backend để cảnh báo sớm trên giỏ hàng
  orderLimits = signal<OrderLimitSettings | null>(null);
  cartWeightKg = computed(() => {
    let total = 0;
    for (const item of this.cart()) {
      const unit = (item.product.unit || '').trim().toLowerCase();
      if (unit === 'kg' || unit === 'kilogram' || unit === 'kilograms') {
        total += item.quantity;
      } else if (unit === 'g' || unit === 'gr' || unit === 'gram' || unit === 'grams') {
        total += item.quantity / 1000;
      }
    }
    return Math.round(total * 1000) / 1000;
  });
  cartLimitWarning = computed(() => {
    const limits = this.orderLimits();
    if (!limits || this.cart().length === 0) return '';
    if (this.cart().length > limits.max_line_items) {
      return `Giỏ hàng có ${this.cart().length} mặt hàng, vượt giới hạn ${limits.max_line_items} SKU mỗi đơn.`;
    }
    const maxWeight = Number(limits.online_max_weight_kg);
    if (Number.isFinite(maxWeight) && this.cartWeightKg() > maxWeight) {
      return `Tổng khối lượng (${this.cartWeightKg()} kg) vượt giới hạn giao hàng online (${maxWeight} kg).`;
    }
    const tier = (this.myLoyalty()?.tier || 'STANDARD').toUpperCase();
    const vipTiers = (limits.vip_tiers || ['GOLD', 'VIP']).map(t => String(t).toUpperCase());
    const amountCap = vipTiers.includes(tier)
      ? Number(limits.online_vip_max_amount)
      : Number(limits.online_max_amount);
    if (Number.isFinite(amountCap) && this.estimatedPayableTotal() > amountCap) {
      return `Giá trị đơn vượt hạn mức đặt online (${this.formatVnd(amountCap)} cho hạng ${tier}). Vui lòng giảm số lượng hoặc liên hệ cửa hàng để được báo giá đơn sỉ.`;
    }
    return '';
  });

  readonly bannerPromotions = computed(() =>
    this.availableCoupons().length > 0 ? this.availableCoupons() : this.publicPromotions()
  );
  readonly featuredBannerCoupon = computed<Coupon | null>(() => {
    const list = this.bannerPromotions();
    if (list.length === 0) return null;
    const flash = list.find(c => this.walletService.isFlashSale(c));
    return flash ?? list[0];
  });
  readonly rankedCouponRecommendations = computed<CouponRecommendation[]>(() => {
    const list = this.availableCoupons();
    if (list.length === 0) return [];
    const productIds = new Set(this.cart().map(line => line.product.id));
    const loyalty = this.myLoyalty();
    return this.walletService.rankCouponsForCart(
      list,
      this.cartSubtotal(),
      productIds,
      0,
      loyalty?.tier ?? null,
      !!loyalty?.is_loyalty_member
    );
  });
  readonly bestCouponRecommendation = computed<CouponRecommendation | null>(() => {
    const best = this.rankedCouponRecommendations().find(
      rec => rec.eligible && rec.estimatedDiscount > 0
    );
    return best ?? null;
  });

  private catalogService = inject(CatalogService);
  private inventoryService = inject(InventoryService);
  private route = inject(ActivatedRoute);
  private destroyRef = inject(DestroyRef);
  private chatContext = inject(ChatContextService);
  private authService = inject(AuthService);
  private orderService = inject(OrderService);
  private orderEventsService = inject(OrderEventsService);
  private orderLimitService = inject(OrderLimitService);
  private notificationService = inject(NotificationService);
  private couponService = inject(CouponService);
  readonly walletService = inject(PromotionWalletService);
  private loyaltyService = inject(LoyaltyService);
  private paymentService = inject(PaymentService);
  private toastService = inject(ToastService);
  private cartBadgeService = inject(ShopCartBadgeService);
  private hostElement = inject<ElementRef<HTMLElement>>(ElementRef);
  private countdownHandle: ReturnType<typeof setInterval> | null = null;
  private orderEventsSub: Subscription | null = null;
  private handledPaidOrderIds = new Set<string>();
  private paymentIdempotencyKey = '';
  private productModalTrigger: HTMLElement | null = null;
  private cartDrawerTrigger: HTMLElement | null = null;
  private readonly cartStorageKeyPrefix = 'fruitstore_shop_cart_v1';
  private readonly orderStorageKey = 'fruitstore_shop_active_order_v1';
  private activeCartOwnerId: string | null | undefined = undefined;

  constructor() {
    effect(() => {
      const userId = this.authService.currentUser()?.id ?? null;
      if (this.activeCartOwnerId !== userId) {
        this.handleCartOwnerChange(this.activeCartOwnerId, userId);
        this.activeCartOwnerId = userId;
      }
      this.cartBadgeService.setItemCount(this.cart().length);
      this.cartBadgeService.setActiveOrderCode(this.activeOrder()?.order_code ?? null);
    });
  }

  ngOnInit(): void {
    this.destroyRef.onDestroy(() => {
      this.chatContext.clearActiveProduct();
      this.clearCountdown();
      this.stopOrderEvents();
    });
    this.restoreActiveOrder();
    this.loadPublicStock();
    this.loadCategories();
    this.loadShopPromotionsBanner();
    this.loadOrderLimits();
    this.cartBadgeService.openCheckout$
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(() => this.goToCheckout());
    this.route.queryParams
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(params => {
        const q = typeof params['q'] === 'string' ? params['q'].trim() : '';
        if (q) {
          this.searchQuery = q;
          this.selectedCategoryId.set('');
        }
        if (params['view'] === 'checkout') {
          this.shopView.set('checkout');
        }
        const reorderId = typeof params['reorder'] === 'string' ? params['reorder'].trim() : '';
        if (reorderId && this.isCustomer()) {
          this.reorderFromOrder(reorderId);
        }

        this.loadProducts(1);
      });
  }

  addToCart(product: Product): void {
    if (!this.canAddProduct(product)) {
      this.toastService.warning('Sản phẩm hiện không có tồn khả dụng để thêm vào giỏ.');
      return;
    }
    if (this.activeOrder()) {
      this.toastService.warning('Vui lòng hoàn tất hoặc kiểm tra đơn hiện tại trước khi tạo đơn mới.');
      return;
    }

    this.cart.update(items => {
      const current = items.find(item => item.product.id === product.id);
      if (current) {
        return items.map(item =>
          item.product.id === product.id
            ? {
                ...item,
                quantity: item.quantity + (product.unit === 'kg' ? 0.5 : 1)
              }
            : item
        );
      }
      return [...items, { product, quantity: 1 }];
    });
    this.persistCart();
    this.isStickyBarDismissed.set(false);
    this.toastService.success(`${product.name} đã được thêm vào giỏ hàng.`);
  }

  dismissStickyBar(): void {
    this.isStickyBarDismissed.set(true);
  }

  clearCart(): void {
    this.cart.set([]);
    this.persistCart();
    this.toastService.info('Đã xóa toàn bộ sản phẩm trong giỏ hàng.');
  }

  updateCartQuantity(productId: string, event: Event): void {
    const input = event.target;
    if (!(input instanceof HTMLInputElement)) return;
    const quantity = Number(input.value);
    const line = this.cart().find(item => item.product.id === productId);
    if (!line) return;
    if (!Number.isFinite(quantity) || quantity <= 0 ||
      (line.product.unit !== 'kg' && !Number.isInteger(quantity))) {
      input.value = String(line.quantity);
      return;
    }

    const normalized = line.product.unit === 'kg'
      ? Math.round(quantity * 1000) / 1000
      : quantity;
    if (normalized <= 0) {
      input.value = String(line.quantity);
      return;
    }

    this.cart.update(items =>
      items.map(item => item.product.id === productId ? { ...item, quantity: normalized } : item)
    );
    this.persistCart();
    input.value = String(normalized);
  }

  adjustCartQuantity(productId: string, change: number): void {
    const line = this.cart().find(item => item.product.id === productId);
    if (!line) return;
    const step = line.product.unit === 'kg' ? 0.5 : 1;
    const minimum = line.product.unit === 'kg' ? 0.001 : 1;
    const quantity = line.product.unit === 'kg'
      ? Math.max(minimum, Math.round((line.quantity + change * step) * 1000) / 1000)
      : Math.max(minimum, line.quantity + change * step);
    this.cart.update(items =>
      items.map(item => item.product.id === productId ? { ...item, quantity } : item)
    );
    this.persistCart();
  }

  setCartQuantity(productId: string, quantity: number): void {
    const line = this.cart().find(item => item.product.id === productId);
    if (!line || line.product.unit !== 'kg') return;
    this.cart.update(items =>
      items.map(item => item.product.id === productId ? { ...item, quantity } : item)
    );
    this.persistCart();
  }

  removeFromCart(productId: string): void {
    this.cart.update(items => items.filter(item => item.product.id !== productId));
    this.persistCart();
  }

  selectPaymentMethod(value: string): void {
    if (value === 'BANK_QR' || value === 'VNPAY_MOCK' || value === 'MOMO_MOCK') {
      this.paymentMethod.set(value);
    }
  }

  copyTransferField(field: 'code' | 'content', value: string | null | undefined): void {
    const text = (value || '').trim();
    if (!text) {
      return;
    }
    if (!navigator.clipboard) {
      this.toastService.warning('Trình duyệt không hỗ trợ sao chép tự động.');
      return;
    }
    navigator.clipboard
      .writeText(text)
      .then(() => {
        this.copiedField.set(field);
        this.toastService.success(
          field === 'code' ? 'Đã sao chép mã đơn hàng.' : 'Đã sao chép nội dung chuyển khoản.'
        );
        setTimeout(() => {
          if (this.copiedField() === field) {
            this.copiedField.set(null);
          }
        }, 1800);
      })
      .catch(() => {
        this.toastService.error('Không thể sao chép. Vui lòng chọn văn bản và copy thủ công.');
      });
  }

  isCountdownUrgent(): boolean {
    return this.countdownSeconds() > 0 && this.countdownSeconds() <= 120;
  }

  openCancelConfirm(): void {
    this.checkoutError.set('');
    this.showCancelConfirm.set(true);
  }

  closeCancelConfirm(): void {
    if (this.isCancellingOrder()) {
      return;
    }
    this.showCancelConfirm.set(false);
  }

  confirmCancelOrder(): void {
    const order = this.activeOrder();
    if (!order || this.isCancellingOrder() || order.status !== 'PENDING_PAYMENT') {
      return;
    }
    this.isCancellingOrder.set(true);
    this.checkoutError.set('');
    const reason = this.cancelReason().trim() || 'Khách hàng tự hủy đơn chờ thanh toán';
    this.orderService.cancelOrder(order.id, { reason }).subscribe({
      next: cancelled => {
        this.activeOrder.set(cancelled);
        this.showCancelConfirm.set(false);
        this.isCancellingOrder.set(false);
        this.persistActiveOrder();
        this.loadPublicStock();
        this.toastService.success('Đã hủy đơn hàng và giải phóng tồn kho giữ tạm.');
      },
      error: err => {
        this.isCancellingOrder.set(false);
        const msg = err?.error?.message || 'Không thể hủy đơn hàng lúc này. Vui lòng thử lại.';
        this.checkoutError.set(msg);
        this.toastService.error(msg);
      }
    });
  }

  startNewOrder(): void {
    this.showCancelConfirm.set(false);
    this.stopOrderEvents();
    this.activeOrder.set(null);
    this.activePayment.set(null);
    this.clearPersistedOrder();
    this.paymentError.set('');
    this.checkoutError.set('');
    this.countdownExpired.set(false);
    this.clearCountdown();
    this.shopView.set('catalog');
  }

  lineTotal(price: string, quantity: number): number {
    return Number(price) * quantity;
  }

  quantityStep(unit: string): number {
    return unit === 'kg' ? 0.001 : 1;
  }

  stockQuantity(product: Product): number | null {
    if (!this.isStockLoaded()) return null;
    return this.stockByProduct()[product.id] ?? 0;
  }

  stockLabel(product: Product): string {
    const quantity = this.stockQuantity(product);
    if (quantity === null) return this.stockError() ? 'Chưa rõ tồn kho' : 'Đang kiểm tra tồn kho';
    if (quantity <= 0) return 'Hết hàng';
    return quantity <= 5 ? 'Sắp hết' : 'Còn hàng';
  }

  stockClass(product: Product): string {
    const quantity = this.stockQuantity(product);
    if (quantity === null) return 'stock-unknown';
    if (quantity <= 0) return 'stock-out';
    return quantity <= 5 ? 'stock-low' : 'stock-available';
  }

  canAddProduct(product: Product): boolean {
    const quantity = this.stockQuantity(product);
    return !this.activeOrder() && quantity !== null && quantity > 0;
  }

  addButtonLabel(product: Product): string {
    if (this.activeOrder()) return 'Đơn đang chờ';
    const quantity = this.stockQuantity(product);
    if (quantity === null) return this.stockError() ? 'Tạm ngưng' : 'Đang kiểm tra';
    return quantity <= 0 ? 'Hết hàng' : 'Thêm giỏ';
  }

  updatePriceRange(event: Event): void {
    const target = event.target;
    if (!(target instanceof HTMLSelectElement)) return;
    const value = target.value;
    this.priceRange.set(value);
    this.loadProducts(1);
  }

  updateSortBy(event: Event): void {
    const target = event.target;
    if (!(target instanceof HTMLSelectElement)) return;
    const value = target.value;
    if (value === '' || value === 'price_asc' || value === 'price_desc') {
      this.sortBy.set(value);
      this.loadProducts(1);
    }
  }

  openCartDrawer(event: Event): void {
    this.cartDrawerTrigger = event.currentTarget instanceof HTMLElement
      ? event.currentTarget
      : null;
    this.isCartDrawerOpen.set(true);
    this.focusAfterRender('.cart-drawer-close');
  }

  closeCartDrawer(): void {
    this.isCartDrawerOpen.set(false);
    this.restoreFocus(this.cartDrawerTrigger);
  }

  onCartDrawerKeydown(event: KeyboardEvent): void {
    this.handleDialogKeydown(event, '.cart-drawer');
    if (event.key === 'Escape') this.closeCartDrawer();
  }

  goToCheckout(): void {
    this.isCartDrawerOpen.set(false);
    this.shopView.set('checkout');
    this.loadCheckoutLoyaltyAndCoupons();
    window.scrollTo({ top: 0, behavior: 'smooth' });
    this.focusAfterRender('#shop-cart .checkout-button');
  }

  loadShopPromotionsBanner(): void {
    const source$ = this.isCustomer()
      ? this.couponService.getAvailableCoupons('ONLINE')
      : this.couponService.getPublicCoupons('ONLINE');
    source$.subscribe({
      next: list => {
        this.publicPromotions.set(list);
        if (this.isCustomer()) {
          this.availableCoupons.set(list);
        }
      },
      error: () => {}
    });
  }

  saveBannerCoupon(code: string): void {
    const saved = this.walletService.toggleSave(code);
    if (saved) {
      this.toastService.success(`Đã lưu mã ${code} vào Kho Voucher cá nhân.`);
    } else {
      this.toastService.info(`Đã bỏ lưu mã ${code}.`);
    }
  }

  dismissPromoBanner(): void {
    this.promoBannerDismissed.set(true);
  }

  loadCheckoutLoyaltyAndCoupons(): void {
    if (!this.isCustomer()) return;
    this.loyaltyService.getMyLoyalty().subscribe({
      next: summary => {
        this.myLoyalty.set(summary);
        if (this.cart().length > 0) {
          this.validateCheckoutPricing();
        }
      },
      error: () => {}
    });
    this.couponService.getAvailableCoupons('ONLINE').subscribe({
      next: list => this.availableCoupons.set(list),
      error: () => {}
    });
  }

  selectVoucherCode(code: string): void {
    this.couponCodeInput.set(code);
    this.applyCouponCode();
  }

  applyCouponCode(): void {
    const code = this.couponCodeInput().trim().toUpperCase();
    this.appliedCouponCode.set(code || null);
    this.validateCheckoutPricing();
  }

  clearAppliedCoupon(): void {
    this.couponCodeInput.set('');
    this.appliedCouponCode.set(null);
    this.couponValidationError.set('');
    this.validateCheckoutPricing();
  }

  validateCheckoutPricing(): void {
    if (!this.isCustomer() || this.cart().length === 0) {
      this.pricingPreview.set(null);
      return;
    }
    this.isValidatingCoupon.set(true);
    this.couponValidationError.set('');
    const code = this.appliedCouponCode();
    const pts = Math.max(0, Math.floor(Number(this.pointsToRedeem() || 0)));

    this.couponService
      .validateCoupon({
        code: code || null,
        channel: 'ONLINE',
        shipping_fee: '0.00',
        points_to_redeem: pts,
        items: this.cart().map(item => ({
          product_id: item.product.id,
          quantity: item.quantity.toFixed(3)
        }))
      })
      .subscribe({
        next: res => {
          this.pricingPreview.set(res);
          this.isValidatingCoupon.set(false);
        },
        error: err => {
          this.isValidatingCoupon.set(false);
          this.pricingPreview.set(null);
          if (code) {
            this.appliedCouponCode.set(null);
          }
          this.couponValidationError.set(
            err?.error?.message || err?.error?.detail || 'Mã khuyến mãi hoặc điểm đổi không hợp lệ.'
          );
        }
      });
  }

  backToCatalog(): void {
    this.shopView.set('catalog');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  checkout(): void {
    if (!this.isCustomer()) {
      this.toastService.warning('Vui lòng đăng nhập bằng tài khoản khách hàng để đặt hàng.');
      return;
    }
    if (!this.cart().length || this.isSubmittingCheckout()) return;

    this.isSubmittingCheckout.set(true);
    this.checkoutError.set('');
    const orderKey = this.createIdempotencyKey('online');

    this.orderService.createOnlineOrder(
      {
        shipping_fee: '0.00',
        shipping_address_snapshot: null,
        coupon_code: this.appliedCouponCode() || null,
        points_to_redeem: Math.max(0, Math.floor(Number(this.pointsToRedeem() || 0))),
        enroll_loyalty: this.enrollLoyaltyOnCheckout(),
        note: `Nhận tại cửa hàng: ${this.pickupLocation}`,
        items: this.cart().map(item => ({
          product_id: item.product.id,
          quantity: item.quantity.toFixed(3)
        }))
      },
      orderKey
    ).subscribe({
      next: order => {
        this.activeOrder.set(order);
        this.activePayment.set(null);
        this.paymentIdempotencyKey = `pay-${order.id}`;
        this.appliedCouponCode.set(null);
        this.couponCodeInput.set('');
        this.pointsToRedeem.set(0);
        this.pricingPreview.set(null);
        this.cart.set([]);
        this.persistCart();
        this.persistActiveOrder();
        this.isSubmittingCheckout.set(false);
        this.startCountdown(order);
        this.createPayment(order);
      },
      error: err => {
        this.isSubmittingCheckout.set(false);
        this.checkoutError.set(
          this.extractError(err, 'Không thể tạo đơn hàng. Vui lòng thử lại.')
        );
      }
    });
  }

  retryPayment(): void {
    const order = this.activeOrder();
    if (!order || order.status !== 'PENDING_PAYMENT' || this.countdownExpired()) return;
    this.createPayment(order);
  }

  refreshOrderStatus(): void {
    const order = this.activeOrder();
    if (!order || this.isRefreshingOrder()) return;
    this.isRefreshingOrder.set(true);
    this.orderService.getOrderById(order.id).subscribe({
      next: updated => {
        this.activeOrder.set(updated);
        this.persistActiveOrder();
        this.isRefreshingOrder.set(false);
        if (updated.status !== 'PENDING_PAYMENT') {
          this.clearCountdown();
          this.stopOrderEvents();
          this.countdownExpired.set(false);
          if (
            (updated.payment_status === 'PAID' || updated.status === 'PAID') &&
            !this.handledPaidOrderIds.has(updated.id)
          ) {
            this.handledPaidOrderIds.add(updated.id);
            const pts = updated.points_earned ?? 0;
            this.toastService.success(
              pts > 0
                ? `Thanh toán thành công đơn ${updated.order_code}! (+${pts} điểm tích lũy)`
                : `Thanh toán thành công đơn ${updated.order_code}!`
            );
            this.notificationService.refresh();
          }
        }
      },
      error: err => {
        this.isRefreshingOrder.set(false);
        this.checkoutError.set(
          this.extractError(err, 'Không thể cập nhật trạng thái đơn hàng.')
        );
      }
    });
  }

  formatCountdown(): string {
    const minutes = Math.floor(this.countdownSeconds() / 60);
    const seconds = this.countdownSeconds() % 60;
    return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
  }

  loadCategories(): void {
    this.catalogService.getCategories().subscribe({
      next: cats => {
        this.categories.set(cats.filter(c => c.is_active));
      },
      error: () => {
        // Lỗi tải danh mục không chặn hiển thị lỗi chung từ sản phẩm
      }
    });
  }

  loadProducts(page = 1): void {
    this.isLoading.set(true);
    this.loadError.set('');

    this.catalogService
      .getProducts({
        page,
        size: this.pageSize(),
        q: this.searchQuery.trim() || undefined,
        category_id: this.selectedCategoryId() || undefined,
        ...this.getPriceRangeParams(),
        sort_by: this.sortBy() || undefined,
        status: 'ACTIVE'
      })
      .subscribe({
        next: res => {
          this.products.set(res.items);
          this.totalProducts.set(res.total);
          this.currentPage.set(res.page);
          this.totalPages.set(Math.max(1, res.pages));
          this.isLoading.set(false);
        },
        error: () => {
          this.isLoading.set(false);
          this.loadError.set(
            'Không thể tải danh sách sản phẩm lúc này. Vui lòng thử tải lại sau.'
          );
        }
      });
  }

  selectCategory(categoryId: string): void {
    this.selectedCategoryId.set(categoryId);
    this.loadProducts(1);
  }

  applySearch(): void {
    this.loadProducts(1);
  }

  resetFilters(): void {
    this.searchQuery = '';
    this.selectedCategoryId.set('');
    this.priceRange.set('all');
    this.sortBy.set('');
    this.loadProducts(1);
  }

  openProductDetail(product: Product): void {
    this.productModalTrigger = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    this.selectedProduct.set(product);
    this.chatContext.setActiveProduct(product.id, product.name);
    this.focusAfterRender('.modal-close-btn');
  }

  closeProductDetail(): void {
    this.selectedProduct.set(null);
    this.chatContext.clearActiveProduct();
    this.restoreFocus(this.productModalTrigger);
  }

  onProductModalKeydown(event: KeyboardEvent): void {
    this.handleDialogKeydown(event, '.modal-dialog');
    if (event.key === 'Escape') this.closeProductDetail();
  }

  simulatePaymentResult(status: 'SUCCEEDED' | 'FAILED'): void {
    const payment = this.activePayment();
    const order = this.activeOrder();
    if (
      !payment ||
      !order ||
      (payment.method !== 'VNPAY_MOCK' && payment.method !== 'MOMO_MOCK') ||
      payment.status !== 'PENDING' ||
      this.isSimulatingPayment()
    ) return;

    this.isSimulatingPayment.set(true);
    this.paymentError.set('');
    this.paymentService.simulateCallback({
      payment_id: payment.id,
      order_id: order.id,
      provider_transaction_id: payment.provider_transaction_id || `MOCK-${Date.now()}`,
      status,
      provider_event_id: `evt-${payment.id}-${status}-${Date.now()}`
    }).subscribe({
      next: updated => {
        this.activePayment.set(updated);
        this.persistActiveOrder();
        this.isSimulatingPayment.set(false);
        this.refreshOrderStatus();
      },
      error: err => {
        this.isSimulatingPayment.set(false);
        this.paymentError.set(this.extractError(err, 'Không thể mô phỏng kết quả thanh toán.'));
      }
    });
  }

  getProductImageUrl(product: Product): string | null {
    if (this.failedImageIds().has(product.id)) return null;
    const primary = product.images?.find(i => i.is_primary) ?? product.images?.[0];
    return this.catalogService.resolveProductImageUrl(primary?.image_url);
  }

  markImageFailed(productId: string): void {
    this.failedImageIds.update(prev => {
      const next = new Set(prev);
      next.add(productId);
      return next;
    });
  }

  formatVnd(priceStr: string | number): string {
    const num = Number(priceStr);
    if (Number.isNaN(num)) return '0 ₫';
    return `${num.toLocaleString('vi-VN')} ₫`;
  }

  formatQty(value: string | number): string {
    const quantity = Number(value);
    return Number.isFinite(quantity)
      ? quantity.toLocaleString('vi-VN', { maximumFractionDigits: 3 })
      : '—';
  }

  formatUnitLabel(unit: string): string {
    switch (unit) {
      case 'kg':
        return 'kg';
      case 'hop':
        return 'hộp';
      case 'qua':
        return 'quả';
      default:
        return unit;
    }
  }

  formatStorageLabel(condition: StorageCondition): string {
    switch (condition) {
      case 'COOL_2_8C':
        return 'Bảo quản mát 2–8°C';
      case 'COOL_8_12C':
        return 'Bảo quản mát 8–12°C';
      case 'AMBIENT':
      default:
        return 'Nhiệt độ thường';
    }
  }

  private createPayment(order: Order): void {
    if (this.isCreatingPayment() || order.status !== 'PENDING_PAYMENT') return;
    this.isCreatingPayment.set(true);
    this.paymentError.set('');
    this.paymentService.createPayment(
      {
        order_id: order.id,
        order_code: order.order_code,
        amount: order.total_amount,
        method: this.paymentMethod(),
        idempotency_key: this.paymentIdempotencyKey
      },
      this.paymentIdempotencyKey
    ).subscribe({
      next: payment => {
        this.activePayment.set(payment);
        this.persistActiveOrder();
        this.isCreatingPayment.set(false);
        if (payment.status === 'SUCCEEDED') {
          this.refreshOrderStatus();
        } else {
          this.watchActiveOrderEvents(order.id);
        }
      },
      error: err => {
        this.isCreatingPayment.set(false);
        this.paymentError.set(
          this.extractError(err, 'Đơn đã được tạo nhưng chưa khởi tạo được thanh toán.')
        );
      }
    });
  }

  private startCountdown(order: Order): void {
    this.clearCountdown();
    this.countdownExpired.set(false);
    this.updateCountdown(order);
    if (this.countdownSeconds() > 0) {
      this.countdownHandle = setInterval(() => this.updateCountdown(order), 1000);
    }
  }

  private getOrderPaymentDeadlineMs(order: Order): number {
    if (order.payment_deadline_at) {
      const parsed = new Date(order.payment_deadline_at).getTime();
      if (Number.isFinite(parsed)) return parsed;
    }
    return new Date(order.created_at).getTime() + 15 * 60 * 1000;
  }

  private getOrderGraceDeadlineMs(order: Order): number {
    if (order.payment_grace_until) {
      const parsed = new Date(order.payment_grace_until).getTime();
      if (Number.isFinite(parsed)) return parsed;
    }
    return this.getOrderPaymentDeadlineMs(order) + 3 * 60 * 1000;
  }

  private updateCountdown(order: Order): void {
    const deadline = this.getOrderPaymentDeadlineMs(order);
    const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    this.countdownSeconds.set(remaining);
    if (remaining === 0) {
      this.countdownExpired.set(true);
      this.clearCountdown();
      this.refreshOrderStatus();
      // Poll lại sau thời gian ân hạn để cập nhật nếu ngân hàng xác nhận trễ
      this.watchActiveOrderEvents(order.id);
    }
  }

  reorderFromOrder(orderId: string): void {
    if (!this.isCustomer()) {
      this.toastService.warning('Vui lòng đăng nhập tài khoản khách hàng để đặt lại đơn.');
      return;
    }
    this.orderService.getReorderPreview(orderId).subscribe({
      next: preview => {
        const addable = preview.items.filter(i => i.can_add);
        const skipped = preview.items.filter(i => !i.can_add);
        const priceChanged = addable.filter(i => i.price_changed);
        if (addable.length === 0) {
          this.toastService.warning(
            `Không thể đặt lại đơn ${preview.order_code}: tất cả sản phẩm đều hết hàng hoặc ngừng bán.`
          );
          return;
        }
        this.activeOrder.set(null);
        this.activePayment.set(null);
        this.clearPersistedOrder();
        const nextCart: Array<{ product: Product; quantity: number }> = [];
        for (const item of addable) {
          const priceStr = String(item.current_price ?? item.old_price);
          const synthetic: Product = {
            id: item.product_id,
            category_id: '',
            sku: item.product_sku,
            name: item.product_name,
            slug: item.product_sku.toLowerCase(),
            unit: (item.unit as Product['unit']) || 'kg',
            price: priceStr,
            effective_price: priceStr,
            default_shelf_life_days: 7,
            storage_condition: 'COOL_2_8C',
            status: 'ACTIVE',
            images: [],
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString()
          };
          const qty = Number(item.quantity);
          nextCart.push({
            product: synthetic,
            quantity: Number.isFinite(qty) && qty > 0 ? qty : 1
          });
        }
        this.cart.set(nextCart);
        this.persistCart();
        this.shopView.set('checkout');
        const notes: string[] = [`Đã thêm ${addable.length} sản phẩm từ đơn ${preview.order_code}`];
        if (skipped.length > 0) {
          notes.push(`bỏ qua ${skipped.length} món hết hàng/ngừng bán`);
        }
        if (priceChanged.length > 0) {
          notes.push(`${priceChanged.length} món đã cập nhật giá hiện tại`);
        }
        this.toastService.info(`${notes.join(' • ')}.`);
      },
      error: err => {
        this.toastService.error(
          this.extractError(err, 'Không thể kiểm tra sản phẩm để đặt lại đơn.')
        );
      }
    });
  }

  private clearCountdown(): void {
    if (this.countdownHandle !== null) {
      clearInterval(this.countdownHandle);
      this.countdownHandle = null;
    }
  }

  private watchActiveOrderEvents(orderId: string): void {
    this.stopOrderEvents();
    this.orderEventsSub = this.orderEventsService.watchOrder(orderId).subscribe({
      next: event => {
        if (
          event.type === 'order_paid' ||
          event.type === 'order_failed' ||
          event.type === 'order_closed'
        ) {
          this.stopOrderEvents();
          this.refreshOrderStatus();
        }
      }
    });
  }

  private stopOrderEvents(): void {
    if (this.orderEventsSub) {
      this.orderEventsSub.unsubscribe();
      this.orderEventsSub = null;
    }
  }

  private loadOrderLimits(): void {
    if (!this.authService.isLoggedIn()) return;
    this.orderLimitService.getLimits().subscribe({
      next: limits => this.orderLimits.set(limits),
      error: () => {}
    });
  }

  orderStatusLabel(status: string): string {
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

  paymentMethodLabel(method: string): string {
    switch (method) {
      case 'BANK_QR': return 'Chuyển khoản VietQR';
      case 'VNPAY_MOCK': return 'VNPay (mô phỏng)';
      case 'MOMO_MOCK': return 'MoMo (mô phỏng)';
      case 'CASH': return 'Tiền mặt';
      default: return method;
    }
  }

  paymentStatusLabel(status: string): string {
    switch (status) {
      case 'PENDING': return 'Đang chờ thanh toán';
      case 'SUCCEEDED': return 'Đã thanh toán';
      case 'FAILED': return 'Thanh toán thất bại';
      case 'REFUNDED': return 'Đã hoàn tiền';
      default: return status;
    }
  }

  retryPublicStock(): void {
    this.stockError.set('');
    this.loadPublicStock();
  }

  private loadPublicStock(): void {
    this.inventoryService.getPublicStockSummary().subscribe({
      next: response => {
        const stock: Record<string, number> = {};
        for (const item of response.products) {
          const quantity = Number(item.available_quantity);
          stock[item.product_id] = Number.isFinite(quantity) ? quantity : 0;
        }
        this.stockByProduct.set(stock);
        this.isStockLoaded.set(true);
      },
      error: () => {
        this.stockError.set('Không thể tải tồn kho công khai. Vui lòng thử tải lại trang.');
        this.isStockLoaded.set(false);
      }
    });
  }

  private getPriceRangeParams(): { min_price?: number; max_price?: number } {
    switch (this.priceRange()) {
      case 'under-100k': return { max_price: 99999.99 };
      case '100k-300k': return { min_price: 100000, max_price: 300000 };
      case 'over-300k': return { min_price: 300000.01 };
      default: return {};
    }
  }

  private getCartStorageKey(userId: string | null): string {
    return `${this.cartStorageKeyPrefix}_${userId ?? 'guest'}`;
  }

  private handleCartOwnerChange(
    previousUserId: string | null | undefined,
    nextUserId: string | null
  ): void {
    sessionStorage.removeItem(this.cartStorageKeyPrefix);
    const guestKey = this.getCartStorageKey(null);

    if (previousUserId === null && nextUserId !== null) {
      const userCart = this.readCartFromStorage(this.getCartStorageKey(nextUserId));
      const guestCart = this.readCartFromStorage(guestKey);
      if (userCart.length === 0 && guestCart.length > 0 && this.authService.hasRole('CUSTOMER')) {
        this.cart.set(guestCart);
        sessionStorage.removeItem(guestKey);
        this.persistCartForUser(nextUserId);
      } else {
        this.cart.set(userCart);
      }
      this.restoreActiveOrder();
      return;
    }

    if (previousUserId !== undefined && previousUserId !== nextUserId) {
      this.activeOrder.set(null);
      this.activePayment.set(null);
      this.clearCountdown();
      this.isCartDrawerOpen.set(false);
    }

    this.cart.set(this.readCartFromStorage(this.getCartStorageKey(nextUserId)));
    if (nextUserId) {
      this.restoreActiveOrder();
    }
  }

  private readCartFromStorage(storageKey: string): Array<{ product: Product; quantity: number }> {
    try {
      const saved = sessionStorage.getItem(storageKey);
      if (!saved) return [];
      const parsed: unknown = JSON.parse(saved);
      if (!Array.isArray(parsed)) throw new Error('Dữ liệu giỏ hàng không hợp lệ.');
      return parsed.filter((line): line is { product: Product; quantity: number } =>
        !!line &&
        typeof line === 'object' &&
        'product' in line &&
        !!line.product &&
        typeof line.product.id === 'string' &&
        typeof line.quantity === 'number' &&
        Number.isFinite(line.quantity) &&
        line.quantity > 0
      );
    } catch {
      sessionStorage.removeItem(storageKey);
      this.toastService.warning('Không thể khôi phục giỏ hàng đã lưu. Bạn có thể chọn lại sản phẩm.');
      return [];
    }
  }

  private persistCart(): void {
    const userId = this.authService.currentUser()?.id ?? null;
    this.persistCartForUser(userId);
  }

  private persistCartForUser(userId: string | null): void {
    try {
      sessionStorage.setItem(this.getCartStorageKey(userId), JSON.stringify(this.cart()));
    } catch {
      this.toastService.warning('Không thể lưu giỏ hàng trong phiên trình duyệt này.');
    }
  }

  private restoreActiveOrder(): void {
    try {
      const saved = sessionStorage.getItem(this.orderStorageKey);
      if (!saved) return;
      const data = JSON.parse(saved) as {
        userId?: string;
        order?: Order;
        payment?: Payment | null;
      };
      const currentUserId = this.authService.currentUser()?.id;
      const order = data.order;
      const keepUntil = order ? this.getOrderGraceDeadlineMs(order) : 0;
      if (
        !order ||
        !currentUserId ||
        data.userId !== currentUserId ||
        order.status !== 'PENDING_PAYMENT' ||
        !Number.isFinite(keepUntil) ||
        keepUntil <= Date.now()
      ) {
        this.clearPersistedOrder();
        return;
      }
      this.activeOrder.set(order);
      this.activePayment.set(data.payment ?? null);
      this.paymentIdempotencyKey = `pay-${order.id}`;
      this.startCountdown(order);
      this.refreshOrderStatus();
      this.watchActiveOrderEvents(order.id);
      this.shopView.set('checkout');
    } catch {
      this.clearPersistedOrder();
      this.toastService.warning('Không thể khôi phục trạng thái đơn hàng đã lưu.');
    }
  }

  private persistActiveOrder(): void {
    const order = this.activeOrder();
    const userId = this.authService.currentUser()?.id;
    const keepUntil = order ? this.getOrderGraceDeadlineMs(order) : 0;
    if (
      !order ||
      !userId ||
      order.status !== 'PENDING_PAYMENT' ||
      !Number.isFinite(keepUntil) ||
      keepUntil <= Date.now()
    ) {
      this.clearPersistedOrder();
      return;
    }
    try {
      sessionStorage.setItem(this.orderStorageKey, JSON.stringify({
        userId,
        order,
        payment: this.activePayment()
      }));
    } catch {
      this.toastService.warning('Không thể lưu trạng thái đơn hàng trong phiên trình duyệt này.');
    }
  }

  private clearPersistedOrder(): void {
    try {
      sessionStorage.removeItem(this.orderStorageKey);
    } catch {
      this.toastService.warning('Không thể xóa trạng thái đơn hàng đã lưu khỏi phiên trình duyệt.');
    }
  }

  private focusAfterRender(selector: string): void {
    window.setTimeout(() => {
      this.hostElement.nativeElement.querySelector<HTMLElement>(selector)?.focus();
    });
  }

  private restoreFocus(target: HTMLElement | null): void {
    window.setTimeout(() => target?.focus());
  }

  private handleDialogKeydown(event: KeyboardEvent, selector: string): void {
    if (event.key !== 'Tab') return;
    const dialog = this.hostElement.nativeElement.querySelector<HTMLElement>(selector);
    if (!dialog) return;
    const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(
      'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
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

  private createIdempotencyKey(prefix: string): string {
    const suffix = typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    return `${prefix}-${suffix}`;
  }

  private extractError(
    error: { error?: { code?: string; message?: string; detail?: string; details?: { pending_order_codes?: string[] } } },
    fallback: string
  ): string {
    const code = error.error?.code;
    const msg = error.error?.message || error.error?.detail;
    if (code === 'TOO_MANY_PENDING_ORDERS') {
      const codes = error.error?.details?.pending_order_codes;
      return codes?.length
        ? `${msg || 'Bạn đang có quá nhiều đơn chờ thanh toán.'} (Đơn chờ: ${codes.join(', ')})`
        : (msg || 'Bạn đang có quá nhiều đơn chờ thanh toán. Vui lòng thanh toán hoặc hủy đơn cũ.');
    }
    if (code === 'ORDER_AMOUNT_LIMIT_EXCEEDED') {
      return msg || 'Giá trị đơn hàng vượt hạn mức đặt online. Vui lòng liên hệ cửa hàng để được báo giá đơn sỉ.';
    }
    if (code === 'ORDER_TOO_MANY_ITEMS' || code === 'ORDER_WEIGHT_LIMIT_EXCEEDED') {
      return msg || fallback;
    }
    if (code === 'RATE_LIMIT_EXCEEDED') {
      return msg || 'Bạn đang tạo đơn hàng quá nhanh. Vui lòng thử lại sau ít phút.';
    }
    return msg || fallback;
  }
}
