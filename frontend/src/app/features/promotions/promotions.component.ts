/**
 * Module: features/promotions/promotions.component.ts
 * Nhiệm vụ: Trang Ưu đãi & Săn mã khuyến mãi (/promotions) theo chuẩn ui-ux-pro-max:
 *           - Phân loại rõ ràng: Flash Sale theo mùa, Combo & Xả hàng cận date, Freeship,
 *             Đặc quyền VIP / Cá nhân, và Đã lưu (không bị trùng lặp VIP vào Flash Sale).
 *           - Thanh tìm kiếm & sắp xếp nhanh (Đề xuất, Sắp hết hạn, Đơn tối thiểu thấp, Còn ít lượt).
 *           - Thiết kế thẻ Ticket Voucher với đường cắt cuống vé, icon SVG vector và card skeleton.
 */

import { Component, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { AuthService } from '../../core/services/auth.service';
import { Coupon, CouponService } from '../../core/services/coupon.service';
import { PromotionWalletService } from '../../core/services/promotion-wallet.service';
import { NotificationService } from '../../core/services/notification.service';
import { ToastService } from '../../core/services/toast.service';
import { StorefrontLayoutComponent } from '../../core/layout/storefront-layout/storefront-layout.component';

type PromoTab = 'all' | 'flash' | 'combo' | 'freeship' | 'vip' | 'saved';
type PromoSort = 'recommended' | 'expiring' | 'min_order' | 'scarcity';

@Component({
  selector: 'app-promotions',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink, StorefrontLayoutComponent],
  templateUrl: './promotions.component.html',
  styleUrls: ['./promotions.component.css']
})
export class PromotionsComponent implements OnInit {
  private readonly authService = inject(AuthService);
  private readonly couponService = inject(CouponService);
  readonly walletService = inject(PromotionWalletService);
  private readonly notificationService = inject(NotificationService);
  private readonly toastService = inject(ToastService);

  readonly skeletonSlots = [1, 2, 3, 4, 5, 6];

  readonly coupons = signal<Coupon[]>([]);
  readonly isLoading = signal(false);
  readonly loadError = signal('');
  readonly activeTab = signal<PromoTab>('all');
  readonly searchTerm = signal('');
  readonly sortBy = signal<PromoSort>('recommended');
  readonly copiedCode = signal<string | null>(null);
  readonly isLoggedIn = computed(() => this.authService.isLoggedIn());
  readonly isCustomer = computed(() => this.authService.hasRole('CUSTOMER'));

  readonly flashSaleCoupons = computed(() =>
    this.coupons().filter(c => this.walletService.isFlashSale(c))
  );
  readonly comboCoupons = computed(() =>
    this.coupons().filter(c => this.walletService.isComboClearance(c))
  );
  readonly freeshipCoupons = computed(() =>
    this.coupons().filter(c => c.discount_type === 'FREESHIP')
  );
  readonly vipCoupons = computed(() =>
    this.coupons().filter(c => this.walletService.isVipOrPersonal(c))
  );
  readonly savedCoupons = computed(() => {
    const saved = new Set(this.walletService.savedCodes());
    return this.coupons().filter(c => saved.has(c.code));
  });

  readonly hasActiveSearch = computed(() => this.searchTerm().trim().length > 0);

  private readonly tabCoupons = computed<Coupon[]>(() => {
    switch (this.activeTab()) {
      case 'flash':
        return this.flashSaleCoupons();
      case 'combo':
        return this.comboCoupons();
      case 'freeship':
        return this.freeshipCoupons();
      case 'vip':
        return this.vipCoupons();
      case 'saved':
        return this.savedCoupons();
      default:
        return this.coupons();
    }
  });

  readonly filteredCoupons = computed<Coupon[]>(() => {
    const q = this.searchTerm().trim().toLowerCase();
    let list = this.tabCoupons();
    if (q) {
      list = list.filter(c =>
        `${c.code} ${c.name} ${c.description || ''}`.toLowerCase().includes(q)
      );
    }

    const sort = this.sortBy();
    return [...list].sort((a, b) => {
      if (sort === 'expiring') {
        return new Date(a.valid_to).getTime() - new Date(b.valid_to).getTime();
      }
      if (sort === 'min_order') {
        return Number(a.min_order_amount) - Number(b.min_order_amount);
      }
      if (sort === 'scarcity') {
        const ra = a.remaining_uses ?? Number.MAX_SAFE_INTEGER;
        const rb = b.remaining_uses ?? Number.MAX_SAFE_INTEGER;
        return ra - rb;
      }
      // 'recommended': ưu tiên Flash Sale -> Combo -> VIP -> còn lại, rồi theo hạn gần nhất
      const score = (c: Coupon): number => {
        if (c.source_type === 'BIRTHDAY_AUTO') return 0;
        if (this.walletService.isFlashSale(c)) return 1;
        if (this.walletService.isComboClearance(c)) return 2;
        if (this.walletService.isVipOrPersonal(c)) return 3;
        return 4;
      };
      const sa = score(a);
      const sb = score(b);
      if (sa !== sb) return sa - sb;
      return new Date(a.valid_to).getTime() - new Date(b.valid_to).getTime();
    });
  });

  /** Khi ở tab Tất cả (và không đang tìm kiếm), tránh lặp lại các thẻ đã nổi bật ở dải Flash Sale. */
  readonly showFeaturedFlashStrip = computed(
    () =>
      this.activeTab() === 'all' &&
      !this.hasActiveSearch() &&
      this.flashSaleCoupons().length > 0
  );

  readonly featuredFlashStripItems = computed(() =>
    this.showFeaturedFlashStrip() ? this.flashSaleCoupons().slice(0, 3) : []
  );

  readonly mainGridCoupons = computed(() => {
    if (!this.showFeaturedFlashStrip()) {
      return this.filteredCoupons();
    }
    const featuredIds = new Set(this.featuredFlashStripItems().map(c => c.id));
    const remaining = this.filteredCoupons().filter(c => !featuredIds.has(c.id));
    return remaining.length > 0 ? remaining : this.filteredCoupons();
  });

  ngOnInit(): void {
    this.loadPromotions(false);
  }

  loadPromotions(forceRefresh = true): void {
    this.isLoading.set(true);
    this.loadError.set('');

    const source$ = this.isCustomer()
      ? this.couponService.getAvailableCoupons('ONLINE')
      : this.couponService.getPublicCoupons('ONLINE', undefined, forceRefresh);

    source$.subscribe({
      next: list => {
        this.coupons.set(list);
        this.isLoading.set(false);
      },
      error: () => {
        this.loadError.set('Không thể tải danh sách ưu đãi lúc này. Vui lòng thử lại sau.');
        this.isLoading.set(false);
      }
    });
  }

  setTab(tab: PromoTab): void {
    this.activeTab.set(tab);
  }

  clearSearch(): void {
    this.searchTerm.set('');
  }

  updateSort(value: string): void {
    if (value === 'recommended' || value === 'expiring' || value === 'min_order' || value === 'scarcity') {
      this.sortBy.set(value);
    }
  }

  toggleSaveCoupon(coupon: Coupon): void {
    const saved = this.walletService.toggleSave(coupon.code);
    this.notificationService.refresh();
    if (saved) {
      this.toastService.success(`Đã lưu mã ${coupon.code} vào Kho Voucher cá nhân.`);
    } else {
      this.toastService.info(`Đã bỏ lưu mã ${coupon.code}.`);
    }
  }

  copyCode(code: string): void {
    if (!navigator.clipboard) {
      this.toastService.info(`Mã khuyến mãi: ${code}`);
      return;
    }
    navigator.clipboard
      .writeText(code)
      .then(() => {
        this.copiedCode.set(code);
        this.toastService.success(`Đã sao chép mã ${code}.`);
        setTimeout(() => {
          if (this.copiedCode() === code) {
            this.copiedCode.set(null);
          }
        }, 2000);
      })
      .catch(() => this.toastService.info(`Mã khuyến mãi: ${code}`));
  }

  usagePercent(coupon: Coupon): number {
    if (!coupon.usage_limit || coupon.usage_limit <= 0) return 0;
    return Math.min(100, Math.round((coupon.used_count / coupon.usage_limit) * 100));
  }

  formatTypeBadge(coupon: Coupon): string {
    if (coupon.source_type === 'BIRTHDAY_AUTO') return 'Quà sinh nhật';
    if (coupon.source_type === 'TIER_REWARD' || !!(coupon.eligible_tiers?.length)) return 'Tri ân VIP';
    if (this.walletService.isComboClearance(coupon)) return 'Combo / Cận date';
    if (coupon.discount_type === 'FREESHIP') return 'Freeship';
    if (this.walletService.isFlashSale(coupon)) return 'Flash Sale';
    return 'Ưu đãi';
  }

  getCardTone(coupon: Coupon): 'flash' | 'combo' | 'vip' | 'bday' | 'freeship' | 'default' {
    if (coupon.source_type === 'BIRTHDAY_AUTO') return 'bday';
    if (coupon.source_type === 'TIER_REWARD' || !!(coupon.eligible_tiers?.length)) return 'vip';
    if (this.walletService.isComboClearance(coupon)) return 'combo';
    if (coupon.discount_type === 'FREESHIP') return 'freeship';
    if (this.walletService.isFlashSale(coupon)) return 'flash';
    return 'default';
  }
}
