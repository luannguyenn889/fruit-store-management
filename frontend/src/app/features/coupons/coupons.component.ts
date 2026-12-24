/**
 * Module: features/coupons/coupons.component.ts
 * Nhiệm vụ: Màn hình Quản lý Mã khuyến mãi & Voucher (`/coupons`) cho ADMIN/MANAGER/STAFF.
 *           - Lọc theo từ khóa, loại giảm giá (PERCENT/FIXED_AMOUNT/FREESHIP/COMBO),
 *             kênh (ALL/POS/ONLINE), trạng thái kích hoạt và phân trang.
 *           - Tạo/chỉnh sửa/bật-tắt/xóa mã (MANAGER/ADMIN), xem chi tiết lịch sử
 *             giữ/dùng/hoàn lượt (`coupon_redemptions`) và kích hoạt job tặng voucher sinh nhật.
 */

import { Component, HostListener, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import { CatalogService, Product } from '../../core/services/catalog.service';
import {
  Coupon,
  CouponChannel,
  CouponCreatePayload,
  CouponDetail,
  CouponDiscountType,
  CouponService,
  CouponUpdatePayload
} from '../../core/services/coupon.service';
import { LoyaltyService } from '../../core/services/loyalty.service';
import { CustomerTier } from '../../core/services/order.service';
import { ToastService } from '../../core/services/toast.service';
import { PaginationComponent } from '../../shared/components/pagination/pagination.component';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

@Component({
  selector: 'app-coupons',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    AdminLayoutComponent,
    SkeletonLoaderComponent,
    PaginationComponent
  ],
  templateUrl: './coupons.component.html',
  styleUrls: ['./coupons.component.css']
})
export class CouponsComponent implements OnInit {
  canManageCoupons = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER')
  );

  // Danh sách mã & phân trang
  coupons = signal<Coupon[]>([]);
  totalCoupons = signal(0);
  currentPage = signal(1);
  pageSize = signal(15);
  totalPages = signal(1);
  isLoading = signal(false);
  loadError = signal('');

  // Bộ lọc
  searchQuery = '';
  filterType = '';
  filterChannel = '';
  filterActive = '';

  // Sản phẩm Catalog dùng cho COMBO / applicable_product_ids
  catalogProducts = signal<Product[]>([]);

  // Modal tạo / sửa mã
  showFormModal = signal(false);
  editingCoupon = signal<Coupon | null>(null);
  isSubmitting = signal(false);
  formError = signal('');

  formCode = '';
  formName = '';
  formDescription = '';
  formDiscountType: CouponDiscountType = 'PERCENT';
  formDiscountValue = '10';
  formMaxDiscount = '50000';
  formMinOrder = '100000';
  formValidFrom = '';
  formValidTo = '';
  formUsageLimit = '100';
  formPerUserLimit = '1';
  formChannel: CouponChannel = 'ALL';
  formIsActive = true;
  formSelectedTiers = signal<Set<CustomerTier>>(new Set());
  formSelectedProductIds = signal<Set<string>>(new Set());

  readonly allTiers: Array<{ code: CustomerTier; label: string }> = [
    { code: 'STANDARD', label: 'Tiêu chuẩn' },
    { code: 'SILVER', label: 'Bạc' },
    { code: 'GOLD', label: 'Vàng' },
    { code: 'VIP', label: 'VIP' }
  ];

  // Drawer chi tiết & lịch sử redemptions
  showDetailDrawer = signal(false);
  selectedCouponDetail = signal<CouponDetail | null>(null);
  isLoadingDetail = signal(false);

  // Tác vụ quét sinh nhật
  isRunningBirthdayJob = signal(false);

  constructor(
    public authService: AuthService,
    private couponService: CouponService,
    private loyaltyService: LoyaltyService,
    private catalogService: CatalogService,
    private toastService: ToastService
  ) {}

  ngOnInit(): void {
    this.loadCoupons(1);
    this.loadCatalogProducts();
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.showFormModal()) {
      this.closeFormModal();
    } else if (this.showDetailDrawer()) {
      this.closeDetailDrawer();
    }
  }

  private loadCatalogProducts(): void {
    this.catalogService.getProducts({ status: 'ACTIVE', size: 100, page: 1 }).subscribe({
      next: res => this.catalogProducts.set(res.items),
      error: () => {}
    });
  }

  loadCoupons(page = 1): void {
    this.isLoading.set(true);
    this.loadError.set('');
    this.currentPage.set(page);

    const activeParam =
      this.filterActive === 'true' ? true : this.filterActive === 'false' ? false : null;

    this.couponService
      .getCoupons({
        search: this.searchQuery || undefined,
        discount_type: this.filterType || undefined,
        channel: this.filterChannel || undefined,
        is_active: activeParam,
        page,
        limit: this.pageSize()
      })
      .subscribe({
        next: res => {
          this.coupons.set(res.items);
          this.totalCoupons.set(res.total);
          this.totalPages.set(Math.max(1, res.pages));
          this.isLoading.set(false);
        },
        error: err => {
          this.loadError.set(
            err?.error?.message || 'Không thể tải danh sách mã khuyến mãi.'
          );
          this.isLoading.set(false);
        }
      });
  }

  resetFilters(): void {
    this.searchQuery = '';
    this.filterType = '';
    this.filterChannel = '';
    this.filterActive = '';
    this.loadCoupons(1);
  }

  openCreateModal(): void {
    const now = new Date();
    const in30Days = new Date(now.getTime() + 30 * 24 * 60 * 60 * 1000);
    this.editingCoupon.set(null);
    this.formError.set('');
    this.formCode = '';
    this.formName = '';
    this.formDescription = '';
    this.formDiscountType = 'PERCENT';
    this.formDiscountValue = '10';
    this.formMaxDiscount = '50000';
    this.formMinOrder = '100000';
    this.formValidFrom = this.toDatetimeLocalValue(now);
    this.formValidTo = this.toDatetimeLocalValue(in30Days);
    this.formUsageLimit = '100';
    this.formPerUserLimit = '1';
    this.formChannel = 'ALL';
    this.formIsActive = true;
    this.formSelectedTiers.set(new Set());
    this.formSelectedProductIds.set(new Set());
    this.showFormModal.set(true);
  }

  openEditModal(coupon: Coupon): void {
    this.editingCoupon.set(coupon);
    this.formError.set('');
    this.formCode = coupon.code;
    this.formName = coupon.name;
    this.formDescription = coupon.description || '';
    this.formDiscountType = coupon.discount_type;
    this.formDiscountValue = String(Number(coupon.discount_value));
    this.formMaxDiscount = coupon.max_discount_amount
      ? String(Number(coupon.max_discount_amount))
      : '';
    this.formMinOrder = String(Number(coupon.min_order_amount));
    this.formValidFrom = this.toDatetimeLocalValue(new Date(coupon.valid_from));
    this.formValidTo = this.toDatetimeLocalValue(new Date(coupon.valid_to));
    this.formUsageLimit = coupon.usage_limit != null ? String(coupon.usage_limit) : '';
    this.formPerUserLimit = String(coupon.per_user_limit);
    this.formChannel = coupon.channel;
    this.formIsActive = coupon.is_active;
    this.formSelectedTiers.set(
      new Set((coupon.eligible_tiers || []) as CustomerTier[])
    );
    this.formSelectedProductIds.set(
      new Set(coupon.applicable_product_ids || [])
    );
    this.showFormModal.set(true);
  }

  closeFormModal(): void {
    this.showFormModal.set(false);
    this.formError.set('');
  }

  toggleTier(tier: CustomerTier): void {
    this.formSelectedTiers.update(set => {
      const next = new Set(set);
      if (next.has(tier)) {
        next.delete(tier);
      } else {
        next.add(tier);
      }
      return next;
    });
  }

  toggleProduct(productId: string): void {
    this.formSelectedProductIds.update(set => {
      const next = new Set(set);
      if (next.has(productId)) {
        next.delete(productId);
      } else {
        next.add(productId);
      }
      return next;
    });
  }

  submitForm(): void {
    this.formError.set('');
    const code = this.formCode.trim().toUpperCase();
    const name = this.formName.trim();
    if (!this.editingCoupon() && code.length < 2) {
      this.formError.set('Mã khuyến mãi phải có ít nhất 2 ký tự.');
      return;
    }
    if (!name) {
      this.formError.set('Vui lòng nhập tên chương trình khuyến mãi.');
      return;
    }
    if (!this.formValidFrom || !this.formValidTo) {
      this.formError.set('Vui lòng chọn thời gian bắt đầu và kết thúc.');
      return;
    }
    const validFromIso = new Date(this.formValidFrom).toISOString();
    const validToIso = new Date(this.formValidTo).toISOString();
    if (new Date(validToIso) <= new Date(validFromIso)) {
      this.formError.set('Thời gian kết thúc phải sau thời gian bắt đầu.');
      return;
    }

    const selectedTiers = Array.from(this.formSelectedTiers());
    const selectedProducts = Array.from(this.formSelectedProductIds());
    if (this.formDiscountType === 'COMBO' && selectedProducts.length === 0) {
      this.formError.set('Mã loại COMBO bắt buộc chọn ít nhất 1 sản phẩm áp dụng.');
      return;
    }

    const discountVal = Number(this.formDiscountValue || 0);
    const maxDisc = this.formMaxDiscount.trim() ? Number(this.formMaxDiscount) : null;
    const minOrder = Number(this.formMinOrder || 0);
    const usageLimit = this.formUsageLimit.trim() ? Number(this.formUsageLimit) : null;
    const perUserLimit = Math.max(1, Number(this.formPerUserLimit || 1));

    this.isSubmitting.set(true);
    const editing = this.editingCoupon();

    if (editing) {
      const payload: CouponUpdatePayload = {
        name,
        description: this.formDescription.trim() || null,
        discount_value: discountVal.toFixed(2),
        max_discount_amount: maxDisc !== null ? maxDisc.toFixed(2) : null,
        min_order_amount: minOrder.toFixed(2),
        valid_from: validFromIso,
        valid_to: validToIso,
        usage_limit: usageLimit,
        per_user_limit: perUserLimit,
        eligible_tiers: selectedTiers.length > 0 ? selectedTiers : null,
        applicable_product_ids: selectedProducts.length > 0 ? selectedProducts : null,
        channel: this.formChannel,
        is_active: this.formIsActive
      };
      this.couponService.updateCoupon(editing.id, payload).subscribe({
        next: updated => {
          this.toastService.success(`Đã cập nhật mã ${updated.code}.`);
          this.isSubmitting.set(false);
          this.closeFormModal();
          this.loadCoupons(this.currentPage());
        },
        error: err => {
          this.formError.set(
            err?.error?.message || err?.error?.detail || 'Không thể cập nhật mã khuyến mãi.'
          );
          this.isSubmitting.set(false);
        }
      });
    } else {
      const payload: CouponCreatePayload = {
        code,
        name,
        description: this.formDescription.trim() || null,
        discount_type: this.formDiscountType,
        discount_value: discountVal.toFixed(2),
        max_discount_amount: maxDisc !== null ? maxDisc.toFixed(2) : null,
        min_order_amount: minOrder.toFixed(2),
        valid_from: validFromIso,
        valid_to: validToIso,
        usage_limit: usageLimit,
        per_user_limit: perUserLimit,
        eligible_tiers: selectedTiers.length > 0 ? selectedTiers : null,
        applicable_product_ids: selectedProducts.length > 0 ? selectedProducts : null,
        channel: this.formChannel,
        is_active: this.formIsActive
      };
      this.couponService.createCoupon(payload).subscribe({
        next: created => {
          this.toastService.success(`Đã tạo mã khuyến mãi ${created.code}.`);
          this.isSubmitting.set(false);
          this.closeFormModal();
          this.loadCoupons(1);
        },
        error: err => {
          this.formError.set(
            err?.error?.message || err?.error?.detail || 'Không thể tạo mã khuyến mãi.'
          );
          this.isSubmitting.set(false);
        }
      });
    }
  }

  toggleActive(coupon: Coupon): void {
    this.couponService.updateCoupon(coupon.id, { is_active: !coupon.is_active }).subscribe({
      next: updated => {
        this.toastService.success(
          updated.is_active
            ? `Đã kích hoạt lại mã ${updated.code}.`
            : `Đã tạm ngưng mã ${updated.code}.`
        );
        this.loadCoupons(this.currentPage());
      },
      error: err => {
        this.toastService.error(err?.error?.message || 'Không thể đổi trạng thái mã.');
      }
    });
  }

  deleteOrDeactivate(coupon: Coupon): void {
    if (!confirm(`Xác nhận xóa hoặc tạm ngưng mã khuyến mãi "${coupon.code}"?`)) {
      return;
    }
    this.couponService.deleteCoupon(coupon.id).subscribe({
      next: res => {
        this.toastService.success(res.message);
        this.loadCoupons(this.currentPage());
      },
      error: err => {
        this.toastService.error(err?.error?.message || 'Không thể xóa mã khuyến mãi.');
      }
    });
  }

  openDetailDrawer(coupon: Coupon): void {
    this.showDetailDrawer.set(true);
    this.isLoadingDetail.set(true);
    this.selectedCouponDetail.set(null);
    this.couponService.getCouponDetail(coupon.id).subscribe({
      next: detail => {
        this.selectedCouponDetail.set(detail);
        this.isLoadingDetail.set(false);
      },
      error: err => {
        this.toastService.error(err?.error?.message || 'Không thể tải chi tiết mã.');
        this.isLoadingDetail.set(false);
      }
    });
  }

  closeDetailDrawer(): void {
    this.showDetailDrawer.set(false);
    this.selectedCouponDetail.set(null);
  }

  triggerBirthdayJob(): void {
    this.isRunningBirthdayJob.set(true);
    this.loyaltyService.runBirthdayVouchersJob().subscribe({
      next: res => {
        this.isRunningBirthdayJob.set(false);
        this.toastService.success(
          `Đã quét ${res.scanned_members} thành viên và phát hành ${res.granted_count} voucher sinh nhật mới.`
        );
        if (res.granted_count > 0) {
          this.loadCoupons(1);
        }
      },
      error: err => {
        this.isRunningBirthdayJob.set(false);
        this.toastService.error(err?.error?.message || 'Không thể chạy tác vụ tri ân sinh nhật.');
      }
    });
  }

  formatDiscountType(type: string): string {
    switch (type) {
      case 'PERCENT':
        return 'Giảm %';
      case 'FIXED_AMOUNT':
        return 'Giảm tiền cố định';
      case 'FREESHIP':
        return 'Miễn phí ship';
      case 'COMBO':
        return 'Ưu đãi Combo';
      default:
        return type;
    }
  }

  formatDiscountSummary(c: Coupon): string {
    if (c.discount_type === 'PERCENT') {
      const cap = c.max_discount_amount
        ? ` (tối đa ${this.formatVnd(c.max_discount_amount)})`
        : '';
      return `${Number(c.discount_value)}%${cap}`;
    }
    if (c.discount_type === 'FREESHIP') {
      return Number(c.discount_value) > 0
        ? `Tối đa ${this.formatVnd(c.discount_value)}`
        : 'Miễn 100% ship';
    }
    return this.formatVnd(c.discount_value);
  }

  formatRedemptionStatus(status: string): string {
    switch (status) {
      case 'RESERVED':
        return 'Đang giữ lượt';
      case 'REDEEMED':
        return 'Đã sử dụng';
      case 'RELEASED':
        return 'Đã hoàn lượt';
      default:
        return status;
    }
  }

  formatVnd(val: string | number | null | undefined): string {
    const num = Number(val ?? 0);
    return `${Math.round(num).toLocaleString('vi-VN')} ₫`;
  }

  usagePercent(c: Coupon): number {
    if (!c.usage_limit || c.usage_limit <= 0) return 0;
    return Math.min(100, Math.round((c.used_count / c.usage_limit) * 100));
  }

  private toDatetimeLocalValue(d: Date): string {
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(
      d.getHours()
    )}:${pad(d.getMinutes())}`;
  }
}
