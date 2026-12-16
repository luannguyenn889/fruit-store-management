/**
 * Module: features/shop/shop.component.ts
 * Nhiệm vụ: Trang Cửa hàng trực tuyến (Storefront) dành cho Khách hàng (`/shop`).
 *           - Hiển thị danh mục trái cây đang kích hoạt (`is_active = true`) và sản phẩm đang bán (`ACTIVE`).
 *           - Hỗ trợ tìm kiếm theo tên/SKU/xuất xứ, lọc theo danh mục, phân trang và xem chi tiết sản phẩm.
 *           - Hỗ trợ giỏ hàng theo đơn vị, tạo đơn ONLINE, khởi tạo thanh toán và đếm ngược TTL 15 phút.
 */

import { Component, DestroyRef, OnInit, computed, inject, signal } from '@angular/core';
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
import { Order, OrderService } from '../../core/services/order.service';
import { Payment, PaymentMethod, PaymentService } from '../../core/services/payment.service';
import { ToastService } from '../../core/services/toast.service';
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

  isLoading = signal(false);
  loadError = signal('');

  selectedProduct = signal<Product | null>(null);
  failedImageIds = signal<Set<string>>(new Set());
  cart = signal<Array<{ product: Product; quantity: number }>>([]);
  cartItemCount = computed(() => this.cart().length);
  cartSubtotal = computed(() =>
    this.cart().reduce((total, item) => total + Number(item.product.price) * item.quantity, 0)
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
  checkoutError = signal('');
  paymentError = signal('');

  private catalogService = inject(CatalogService);
  private route = inject(ActivatedRoute);
  private destroyRef = inject(DestroyRef);
  private chatContext = inject(ChatContextService);
  private authService = inject(AuthService);
  private orderService = inject(OrderService);
  private paymentService = inject(PaymentService);
  private toastService = inject(ToastService);
  private countdownHandle: ReturnType<typeof setInterval> | null = null;
  private paymentIdempotencyKey = '';

  ngOnInit(): void {
    this.destroyRef.onDestroy(() => {
      this.chatContext.clearActiveProduct();
      this.clearCountdown();
    });
    this.loadCategories();
    this.route.queryParams
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(params => {
        const q = typeof params['q'] === 'string' ? params['q'].trim() : '';
        if (q) {
          this.searchQuery = q;
          this.selectedCategoryId.set('');
        }
        this.loadProducts(1);
      });
  }

  addToCart(product: Product): void {
    if (this.activeOrder()) {
      this.toastService.warning('Vui lòng hoàn tất hoặc kiểm tra đơn hiện tại trước khi tạo đơn mới.');
      return;
    }

    this.cart.update(items => {
      const current = items.find(item => item.product.id === product.id);
      if (current) {
        return items.map(item =>
          item.product.id === product.id
            ? { ...item, quantity: item.quantity + 1 }
            : item
        );
      }
      return [...items, { product, quantity: 1 }];
    });
    this.toastService.success(`${product.name} đã được thêm vào giỏ hàng.`);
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
    input.value = String(normalized);
  }

  removeFromCart(productId: string): void {
    this.cart.update(items => items.filter(item => item.product.id !== productId));
  }

  selectPaymentMethod(value: string): void {
    if (value === 'BANK_QR' || value === 'VNPAY_MOCK' || value === 'MOMO_MOCK') {
      this.paymentMethod.set(value);
    }
  }

  startNewOrder(): void {
    this.activeOrder.set(null);
    this.activePayment.set(null);
    this.paymentError.set('');
    this.checkoutError.set('');
    this.countdownExpired.set(false);
    this.clearCountdown();
  }

  lineTotal(price: string, quantity: number): number {
    return Number(price) * quantity;
  }

  quantityStep(unit: string): number {
    return unit === 'kg' ? 0.001 : 1;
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
        this.cart.set([]);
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
        this.isRefreshingOrder.set(false);
        if (updated.status !== 'PENDING_PAYMENT') {
          this.clearCountdown();
          this.countdownExpired.set(false);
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
    this.loadProducts(1);
  }

  openProductDetail(product: Product): void {
    this.selectedProduct.set(product);
    this.chatContext.setActiveProduct(product.id, product.name);
  }

  closeProductDetail(): void {
    this.selectedProduct.set(null);
    this.chatContext.clearActiveProduct();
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
        this.isCreatingPayment.set(false);
        if (payment.status === 'SUCCEEDED') this.refreshOrderStatus();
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

  private updateCountdown(order: Order): void {
    const deadline = new Date(order.created_at).getTime() + 15 * 60 * 1000;
    const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    this.countdownSeconds.set(remaining);
    if (remaining === 0) {
      this.countdownExpired.set(true);
      this.clearCountdown();
      this.refreshOrderStatus();
    }
  }

  private clearCountdown(): void {
    if (this.countdownHandle !== null) {
      clearInterval(this.countdownHandle);
      this.countdownHandle = null;
    }
  }

  private createIdempotencyKey(prefix: string): string {
    const suffix = typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    return `${prefix}-${suffix}`;
  }

  private extractError(
    error: { error?: { message?: string; detail?: string } },
    fallback: string
  ): string {
    return error.error?.message || error.error?.detail || fallback;
  }
}
