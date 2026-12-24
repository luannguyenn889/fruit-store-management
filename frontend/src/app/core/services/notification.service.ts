/**
 * Module: core/services/notification.service.ts
 * Nhiệm vụ: Trung tâm thông báo (Notification Center) hiển thị trên chuông header.
 *           Tổng hợp trực tiếp từ dữ liệu khuyến mãi thực tế (`GET /coupons/public`
 *           và `GET /coupons/available` khi khách hàng đã đăng nhập).
 */

import { Injectable, computed, effect, signal } from '@angular/core';
import { HttpClient } from '@angular/common/http';
import { environment } from '../../../environments/environment';
import { AuthService } from './auth.service';
import { Coupon, CouponService } from './coupon.service';
import { PromotionWalletService } from './promotion-wallet.service';

export type NotificationKind = 'payment' | 'birthday' | 'vip' | 'expiring' | 'flash' | 'combo' | 'promo';

interface ServerNotificationDto {
  id: string;
  kind: string;
  title: string;
  message: string;
  data?: Record<string, unknown> | null;
  read: boolean;
  read_at?: string | null;
  created_at: string;
}

interface ServerNotificationListResponse {
  items: ServerNotificationDto[];
  total: number;
  unread_count: number;
  page: number;
  limit: number;
  pages: number;
}

export interface NotificationItem {
  id: string;
  serverId?: string;
  kind: NotificationKind;
  title: string;
  message: string;
  code?: string;
  route: string;
  fragment?: string;
  badgeText: string;
  urgent: boolean;
  read: boolean;
  createdAt: string;
}

@Injectable({
  providedIn: 'root'
})
export class NotificationService {
  private readonly readKeyPrefix = 'fruitstore_read_notifs_v1';
  private readonly apiUrl = `${environment.apiBaseUrl}/notifications`;
  private activeOwnerId: string | null | undefined = undefined;
  private readonly rawItems = signal<Omit<NotificationItem, 'read'>[]>([]);
  private readonly serverItems = signal<NotificationItem[]>([]);
  private readonly readIds = signal<Set<string>>(new Set());

  readonly isLoading = signal(false);
  readonly notifications = computed<NotificationItem[]>(() => {
    const readSet = this.readIds();
    const couponItems = this.rawItems().map(item => ({ ...item, read: readSet.has(item.id) }));
    const paymentItems = this.serverItems();
    return [...paymentItems, ...couponItems].slice(0, 20);
  });
  readonly unreadCount = computed(() => this.notifications().filter(n => !n.read).length);

  constructor(
    private http: HttpClient,
    private authService: AuthService,
    private couponService: CouponService,
    private walletService: PromotionWalletService
  ) {
    effect(() => {
      const userId = this.authService.currentUser()?.id ?? null;
      if (this.activeOwnerId !== userId) {
        this.activeOwnerId = userId;
        this.readIds.set(this.loadReadIds(userId));
        if (!userId) {
          this.serverItems.set([]);
        }
        this.refresh();
      }
    });
  }

  refresh(): void {
    this.isLoading.set(true);
    const isLoggedIn = this.authService.isLoggedIn();
    const isCustomer = this.authService.hasRole('CUSTOMER');
    const source$ = isCustomer
      ? this.couponService.getAvailableCoupons('ONLINE')
      : this.couponService.getPublicCoupons('ONLINE');

    source$.subscribe({
      next: coupons => {
        this.rawItems.set(this.buildItems(coupons));
        this.isLoading.set(false);
      },
      error: () => {
        this.isLoading.set(false);
      }
    });

    if (isLoggedIn) {
      this.http
        .get<ServerNotificationListResponse>(`${this.apiUrl}?limit=12`, {
          headers: this.authService.getAuthHeaders()
        })
        .subscribe({
          next: res => {
            const mapped: NotificationItem[] = (res.items || []).map(item => ({
              id: `srv_${item.id}`,
              serverId: item.id,
              kind: 'payment',
              title: item.title,
              message: item.message,
              route: isCustomer ? '/profile' : '/orders',
              badgeText: 'Thanh toán',
              urgent: !item.read,
              read: item.read,
              createdAt: item.created_at
            }));
            this.serverItems.set(mapped);
          },
          error: () => {
            // Không làm gián đoạn chuông khuyến mãi nếu API thông báo tạm lỗi
          }
        });
    } else {
      this.serverItems.set([]);
    }
  }

  markAsRead(id: string): void {
    const serverItem = this.serverItems().find(item => item.id === id);
    if (serverItem?.serverId) {
      if (serverItem.read) return;
      this.serverItems.update(list =>
        list.map(item => (item.id === id ? { ...item, read: true, urgent: false } : item))
      );
      this.http
        .patch(
          `${this.apiUrl}/${serverItem.serverId}/read`,
          {},
          { headers: this.authService.getAuthHeaders() }
        )
        .subscribe({ error: () => {} });
      return;
    }

    if (this.readIds().has(id)) return;
    this.readIds.update(current => {
      const next = new Set(current);
      next.add(id);
      return next;
    });
    this.persistReadIds();
  }

  markAllAsRead(): void {
    const allIds = this.rawItems().map(i => i.id);
    this.readIds.set(new Set(allIds));
    this.persistReadIds();

    if (this.authService.isLoggedIn() && this.serverItems().some(item => !item.read)) {
      this.serverItems.update(list =>
        list.map(item => ({ ...item, read: true, urgent: false }))
      );
      this.http
        .post(`${this.apiUrl}/read-all`, {}, { headers: this.authService.getAuthHeaders() })
        .subscribe({ error: () => {} });
    }
  }

  private buildItems(coupons: Coupon[]): Omit<NotificationItem, 'read'>[] {
    const items: Omit<NotificationItem, 'read'>[] = [];
    const savedSet = new Set(this.walletService.savedCodes());

    for (const c of coupons) {
      const daysLeft = this.walletService.daysUntilExpiry(c);
      const expiringSoon = this.walletService.isExpiringSoon(c, 7);
      const discountLabel = this.walletService.formatDiscountLabel(c);

      if (c.source_type === 'BIRTHDAY_AUTO') {
        items.push({
          id: `bday_${c.id}`,
          kind: 'birthday',
          title: `Quà sinh nhật dành riêng cho bạn: ${c.code}`,
          message: `${discountLabel} · Còn ${daysLeft} ngày sử dụng. Đừng bỏ lỡ!`,
          code: c.code,
          route: '/profile',
          fragment: 'voucher-wallet',
          badgeText: 'Sinh nhật',
          urgent: expiringSoon,
          createdAt: c.created_at
        });
        continue;
      }

      if (c.source_type === 'TIER_REWARD' || (c.eligible_tiers && c.eligible_tiers.length > 0)) {
        const tierLabel = c.eligible_tiers?.length ? c.eligible_tiers.join('/') : 'VIP';
        items.push({
          id: `vip_${c.id}`,
          kind: 'vip',
          title: `Đặc quyền ${tierLabel}: ${c.code}`,
          message: `${discountLabel} · ${c.name}.`,
          code: c.code,
          route: '/profile',
          fragment: 'voucher-wallet',
          badgeText: `VIP ${tierLabel}`,
          urgent: expiringSoon,
          createdAt: c.created_at
        });
        continue;
      }

      if (this.walletService.isComboClearance(c)) {
        items.push({
          id: `combo_${c.id}`,
          kind: 'combo',
          title: `Combo / Xả hàng cận date: ${c.code}`,
          message: `${discountLabel} · ${c.name}.`,
          code: c.code,
          route: '/promotions',
          badgeText: 'Combo',
          urgent: expiringSoon,
          createdAt: c.created_at
        });
        continue;
      }

      if (this.walletService.isFlashSale(c)) {
        items.push({
          id: `flash_${c.id}`,
          kind: 'flash',
          title: `Flash Sale theo mùa: ${c.code}`,
          message: `${discountLabel} · ${c.name} (còn ${daysLeft} ngày).`,
          code: c.code,
          route: '/promotions',
          badgeText: 'Flash Sale',
          urgent: expiringSoon,
          createdAt: c.created_at
        });
        continue;
      }

      if (expiringSoon || savedSet.has(c.code)) {
        items.push({
          id: `exp_${c.id}`,
          kind: 'expiring',
          title: `Mã ${c.code} sắp hết hạn`,
          message: `${discountLabel} · Hạn dùng còn ${daysLeft} ngày.`,
          code: c.code,
          route: '/promotions',
          badgeText: `Còn ${daysLeft} ngày`,
          urgent: true,
          createdAt: c.created_at
        });
        continue;
      }

      items.push({
        id: `promo_${c.id}`,
        kind: 'promo',
        title: `Ưu đãi mới: ${c.code}`,
        message: `${discountLabel} · ${c.name}.`,
        code: c.code,
        route: '/promotions',
        badgeText: 'Ưu đãi',
        urgent: false,
        createdAt: c.created_at
      });
    }

    const priority: Record<NotificationKind, number> = {
      payment: -1,
      birthday: 0,
      expiring: 1,
      vip: 2,
      flash: 3,
      combo: 4,
      promo: 5
    };

    return items
      .sort((a, b) => {
        if (a.urgent !== b.urgent) return a.urgent ? -1 : 1;
        return priority[a.kind] - priority[b.kind];
      })
      .slice(0, 12);
  }

  private getStorageKey(ownerId: string | null): string {
    return `${this.readKeyPrefix}_${ownerId ?? 'guest'}`;
  }

  private loadReadIds(ownerId: string | null): Set<string> {
    try {
      const raw = localStorage.getItem(this.getStorageKey(ownerId));
      if (!raw) return new Set();
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? new Set(parsed.filter(v => typeof v === 'string')) : new Set();
    } catch {
      return new Set();
    }
  }

  private persistReadIds(): void {
    try {
      localStorage.setItem(
        this.getStorageKey(this.activeOwnerId ?? null),
        JSON.stringify(Array.from(this.readIds()))
      );
    } catch {
      // Bỏ qua nếu localStorage bị chặn
    }
  }
}
