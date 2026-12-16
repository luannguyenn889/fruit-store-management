/**
 * Module: features/reports/reports.component.ts
 * Nhiệm vụ: Màn hình Báo cáo & Phân tích quản trị (`/reports`), hiển thị doanh thu,
 *           top sản phẩm bán chạy, tồn kho và hao hụt theo RBAC (`ADMIN`, `MANAGER`, `WAREHOUSE`).
 */

import { Component, ElementRef, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import {
  InventoryReport,
  ProductSalesSummary,
  ReportService,
  RevenueReport,
  WastageReport
} from '../../core/services/report.service';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

type ReportTab = 'revenue' | 'top-products' | 'inventory' | 'wastage';

@Component({
  selector: 'app-reports',
  standalone: true,
  imports: [CommonModule, RouterLink, AdminLayoutComponent, SkeletonLoaderComponent],
  templateUrl: './reports.component.html',
  styleUrls: ['./reports.component.css']
})
export class ReportsComponent implements OnInit {
  private readonly hostElement = inject<ElementRef<HTMLElement>>(ElementRef);

  canViewRevenue = computed(() => this.authService.hasRole('ADMIN', 'MANAGER'));
  activeTab = signal<ReportTab>('revenue');
  visibleTabs = computed(() => {
    const tabs: { key: ReportTab; label: string }[] = [];
    if (this.canViewRevenue()) {
      tabs.push(
        { key: 'revenue', label: 'Doanh thu' },
        { key: 'top-products', label: 'Sản phẩm bán chạy' }
      );
    }
    tabs.push(
      { key: 'inventory', label: 'Tồn kho' },
      { key: 'wastage', label: 'Hao hụt & hết hạn' }
    );
    return tabs;
  });

  fromDate = signal(this.daysAgo(29));
  toDate = signal(this.today());
  dateError = signal('');

  revenue = signal<RevenueReport | null>(null);
  topProducts = signal<ProductSalesSummary[]>([]);
  inventory = signal<InventoryReport | null>(null);
  wastage = signal<WastageReport | null>(null);

  isLoadingRevenue = signal(false);
  isLoadingTopProducts = signal(false);
  isLoadingInventory = signal(false);
  isLoadingWastage = signal(false);

  revenueError = signal('');
  topProductsError = signal('');
  inventoryError = signal('');
  wastageError = signal('');

  constructor(
    public authService: AuthService,
    private reportService: ReportService,
    private route: ActivatedRoute,
    private router: Router
  ) {}

  ngOnInit(): void {
    this.route.queryParamMap.subscribe(params => {
      const requestedTab = this.visibleTabs().find(tab => tab.key === params.get('tab'));
      this.activeTab.set(requestedTab?.key ?? this.visibleTabs()[0].key);
    });
    this.loadReports();
  }

  selectTab(tab: ReportTab): void {
    if (!this.visibleTabs().some(visibleTab => visibleTab.key === tab)) return;
    this.activeTab.set(tab);
    this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { tab },
      queryParamsHandling: 'merge'
    });
  }

  onTabKeydown(event: KeyboardEvent, currentTab: ReportTab): void {
    const tabs = this.visibleTabs();
    const currentIndex = tabs.findIndex(tab => tab.key === currentTab);
    let nextIndex = currentIndex;
    if (event.key === 'ArrowRight') nextIndex = (currentIndex + 1) % tabs.length;
    else if (event.key === 'ArrowLeft') nextIndex = (currentIndex - 1 + tabs.length) % tabs.length;
    else if (event.key === 'Home') nextIndex = 0;
    else if (event.key === 'End') nextIndex = tabs.length - 1;
    else return;

    event.preventDefault();
    const nextTab = tabs[nextIndex];
    this.selectTab(nextTab.key);
    window.setTimeout(() => {
      this.hostElement.nativeElement
        .querySelector<HTMLElement>(`[data-report-tab="${nextTab.key}"]`)
        ?.focus();
    });
  }

  revenueBarHeight(value: string | number): number {
    const maximum = Math.max(...(this.revenue()?.daily ?? []).map(day => Number(day.net_revenue)), 0);
    const amount = Number(value);
    return maximum > 0 && Number.isFinite(amount) ? Math.max(8, (amount / maximum) * 100) : 0;
  }

  salesBarWidth(value: string | number): number {
    const maximum = Math.max(...this.topProducts().map(product => Number(product.revenue)), 0);
    const amount = Number(value);
    return maximum > 0 && Number.isFinite(amount) ? Math.max(3, (amount / maximum) * 100) : 0;
  }

  updateFromDate(event: Event): void {
    const input = event.target;
    if (input instanceof HTMLInputElement) this.fromDate.set(input.value);
  }

  updateToDate(event: Event): void {
    const input = event.target;
    if (input instanceof HTMLInputElement) this.toDate.set(input.value);
  }

  loadReports(): void {
    if (this.fromDate() > this.toDate()) {
      this.dateError.set('Ngày bắt đầu không được sau ngày kết thúc.');
      return;
    }

    this.dateError.set('');
    const filters = { from_date: this.fromDate(), to_date: this.toDate() };

    if (this.canViewRevenue()) {
      this.loadRevenue(filters);
      this.loadTopProducts(filters);
    }
    this.loadInventory();
    this.loadWastage(filters);
  }

  loadRevenue(filters: { from_date: string; to_date: string }): void {
    this.isLoadingRevenue.set(true);
    this.revenueError.set('');
    this.reportService.getRevenue(filters).subscribe({
      next: report => {
        this.revenue.set(report);
        this.isLoadingRevenue.set(false);
      },
      error: err => {
        this.revenueError.set(this.extractError(err, 'Không thể tải báo cáo doanh thu.'));
        this.isLoadingRevenue.set(false);
      }
    });
  }

  loadTopProducts(filters: { from_date: string; to_date: string }): void {
    this.isLoadingTopProducts.set(true);
    this.topProductsError.set('');
    this.reportService.getTopProducts(filters).subscribe({
      next: response => {
        this.topProducts.set(response.items);
        this.isLoadingTopProducts.set(false);
      },
      error: err => {
        this.topProductsError.set(this.extractError(err, 'Không thể tải danh sách bán chạy.'));
        this.isLoadingTopProducts.set(false);
      }
    });
  }

  loadInventory(): void {
    this.isLoadingInventory.set(true);
    this.inventoryError.set('');
    this.reportService.getInventorySummary().subscribe({
      next: report => {
        this.inventory.set(report);
        this.isLoadingInventory.set(false);
      },
      error: err => {
        this.inventoryError.set(this.extractError(err, 'Không thể tải tổng hợp tồn kho.'));
        this.isLoadingInventory.set(false);
      }
    });
  }

  loadWastage(filters: { from_date: string; to_date: string }): void {
    this.isLoadingWastage.set(true);
    this.wastageError.set('');
    this.reportService.getWastage(filters).subscribe({
      next: report => {
        this.wastage.set(report);
        this.isLoadingWastage.set(false);
      },
      error: err => {
        this.wastageError.set(this.extractError(err, 'Không thể tải báo cáo hao hụt.'));
        this.isLoadingWastage.set(false);
      }
    });
  }

  formatVnd(value: string | number | null | undefined): string {
    const amount = Number(value ?? 0);
    return Number.isFinite(amount) ? `${Math.round(amount).toLocaleString('vi-VN')} đ` : '—';
  }

  /** Định dạng số tiền rút gọn trên cột biểu đồ (`3,1 tr`, `450k`) */
  formatCompactVnd(value: string | number | null | undefined): string {
    const amount = Number(value ?? 0);
    if (!Number.isFinite(amount)) return '—';
    if (Math.abs(amount) >= 1_000_000) {
      return `${(amount / 1_000_000).toLocaleString('vi-VN', { maximumFractionDigits: 1 })} tr`;
    }
    if (Math.abs(amount) >= 1_000) {
      return `${Math.round(amount / 1_000).toLocaleString('vi-VN')}k`;
    }
    return `${Math.round(amount).toLocaleString('vi-VN')} đ`;
  }

  formatQuantity(value: string | number | null | undefined): string {
    const quantity = Number(value ?? 0);
    return Number.isFinite(quantity)
      ? quantity.toLocaleString('vi-VN', { maximumFractionDigits: 3 })
      : '—';
  }

  private extractError(error: HttpErrorResponse, fallback: string): string {
    return error?.error?.message || error?.error?.detail || fallback;
  }

  private today(): string {
    return this.toDateInputValue(new Date());
  }

  private daysAgo(days: number): string {
    const date = new Date();
    date.setDate(date.getDate() - days);
    return this.toDateInputValue(date);
  }

  private toDateInputValue(date: Date): string {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
  }
}
