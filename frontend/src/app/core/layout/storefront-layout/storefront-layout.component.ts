/**
 * Module: core/layout/storefront-layout/storefront-layout.component.ts
 * Nhiệm vụ: Khung giao diện Cửa hàng trực tuyến (Customer Storefront Shell) dành cho
 *           Khách hàng và khách truy cập công khai (`/shop`, `/profile`):
 *           - Header cố định (sticky) với logo Fresh Orchard, điều hướng Cửa hàng, Tài khoản của tôi
 *             và lối vào Trang quản trị (chỉ hiển thị với nhân sự nội bộ).
 *           - Giữ lớp CSS `.logout-icon-btn` để tương thích với bộ kiểm thử Cypress E2E.
 */

import { Component, ElementRef, HostListener, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { Router, RouterLink, RouterLinkActive } from '@angular/router';
import { AuthService } from '../../services/auth.service';
import { NotificationItem, NotificationService } from '../../services/notification.service';
import { ShopCartBadgeService } from '../../services/shop-cart-badge.service';

@Component({
  selector: 'app-storefront-layout',
  standalone: true,
  imports: [CommonModule, RouterLink, RouterLinkActive],
  templateUrl: './storefront-layout.component.html',
  styleUrls: ['./storefront-layout.component.css']
})
export class StorefrontLayoutComponent {
  private readonly hostElement = inject<ElementRef<HTMLElement>>(ElementRef);
  readonly notificationService = inject(NotificationService);

  currentUser = computed(() => this.authService.currentUser());
  isLoggedIn = computed(() => this.authService.isLoggedIn());
  isInternalUser = computed(() => this.authService.isInternalUser());
  cartItemCount = computed(() => this.cartBadgeService.itemCount());
  activeOrderCode = computed(() => this.cartBadgeService.activeOrderCode());
  isMobileMenuOpen = signal(false);
  isNotifOpen = signal(false);

  constructor(
    public authService: AuthService,
    private cartBadgeService: ShopCartBadgeService,
    private router: Router
  ) {}

  @HostListener('document:click', ['$event'])
  onDocumentClick(event: MouseEvent): void {
    if (!this.isNotifOpen()) return;
    const target = event.target as Node | null;
    if (target && !this.hostElement.nativeElement.querySelector('.sf-notif-wrap')?.contains(target)) {
      this.isNotifOpen.set(false);
    }
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.isNotifOpen()) {
      this.isNotifOpen.set(false);
    }
  }

  toggleNotifications(): void {
    const next = !this.isNotifOpen();
    this.isNotifOpen.set(next);
    if (next) {
      this.notificationService.refresh();
    }
  }

  openNotification(item: NotificationItem): void {
    this.notificationService.markAsRead(item.id);
    this.isNotifOpen.set(false);
    void this.router.navigate([item.route], item.fragment ? { fragment: item.fragment } : undefined);
  }

  markAllNotificationsRead(): void {
    this.notificationService.markAllAsRead();
  }

  openCartPage(): void {
    this.closeMobileMenu();
    this.isNotifOpen.set(false);
    if (this.router.url.startsWith('/shop')) {
      this.cartBadgeService.requestOpenCheckout();
      return;
    }
    void this.router.navigate(['/shop'], { queryParams: { view: 'checkout' } });
  }

  toggleMobileMenu(): void {
    this.isMobileMenuOpen.update(open => !open);
  }

  closeMobileMenu(): void {
    this.isMobileMenuOpen.set(false);
  }

  logout(): void {
    this.closeMobileMenu();
    this.authService.logout();
  }
}
