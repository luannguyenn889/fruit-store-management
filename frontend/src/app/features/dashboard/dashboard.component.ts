/**
 * Module: features/dashboard/dashboard.component.ts
 * Nhiệm vụ: Màn hình Tổng quan Quản trị Cửa hàng (Admin/Manager Dashboard).
 *           Bọc trong khung `AdminLayoutComponent` dùng chung, chỉ hiển thị số liệu thật
 *           từ `CatalogService`, `ReportService` & `AuthService` kèm Skeleton Loading.
 */

import { Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { HttpErrorResponse } from '@angular/common/http';
import { AuthService, User } from '../../core/services/auth.service';
import {
  CatalogService,
  Category,
  Product
} from '../../core/services/catalog.service';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import {
  DashboardReport,
  InventoryReport,
  ReportService
} from '../../core/services/report.service';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

@Component({
  selector: 'app-dashboard',
  standalone: true,
  imports: [CommonModule, RouterLink, AdminLayoutComponent, SkeletonLoaderComponent],
  templateUrl: './dashboard.component.html',
  styleUrls: ['./dashboard.component.css']
})
export class DashboardComponent implements OnInit {
  currentUser = signal<User | null>(null);
  canViewBusinessReports = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER')
  );
  canOpenPos = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER', 'STAFF')
  );
  canOpenReports = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER', 'WAREHOUSE')
  );
  canOpenProcurement = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER', 'WAREHOUSE')
  );
  todayLabel = new Date().toLocaleDateString('vi-VN', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric'
  });

  // Dữ liệu thật từ Catalog Service (:8002 qua Gateway :8000)
  categories = signal<Category[]>([]);
  products = signal<Product[]>([]);
  totalProducts = signal<number>(0);
  isLoadingCatalog = signal<boolean>(false);
  catalogError = signal<string>('');

  dashboardReport = signal<DashboardReport | null>(null);
  inventoryReport = signal<InventoryReport | null>(null);
  isLoadingReports = signal(false);
  reportsError = signal('');

  activeProductsCount = computed(
    () => this.products().filter(p => p.status === 'ACTIVE').length
  );
  inactiveProductsCount = computed(
    () => this.products().filter(p => p.status !== 'ACTIVE').length
  );
  topCatalogPreview = computed(() => this.products().slice(0, 5));

  constructor(
    public authService: AuthService,
    private catalogService: CatalogService,
    private reportService: ReportService
  ) {}

  ngOnInit(): void {
    const user = this.authService.currentUser();
    if (user) {
      this.currentUser.set(user);
    }
    this.loadRealCatalogSummary();
    this.loadReportSummary();
  }

  loadReportSummary(): void {
    this.isLoadingReports.set(true);
    this.reportsError.set('');

    if (this.canViewBusinessReports()) {
      this.reportService.getDashboard().subscribe({
        next: report => {
          this.dashboardReport.set(report);
          this.isLoadingReports.set(false);
        },
        error: err => {
          this.reportsError.set(this.extractError(
            err,
            'Không thể tải Dashboard từ Reporting Service.'
          ));
          this.isLoadingReports.set(false);
        }
      });
      return;
    }

    this.reportService.getInventorySummary().subscribe({
      next: report => {
        this.inventoryReport.set(report);
        this.isLoadingReports.set(false);
      },
      error: err => {
        this.reportsError.set(this.extractError(
          err,
          'Không thể tải tổng hợp tồn kho từ Reporting Service.'
        ));
        this.isLoadingReports.set(false);
      }
    });
  }

  revenueBarHeight(value: string): number {
    const daily = this.dashboardReport()?.revenue_last_7_days ?? [];
    const max = Math.max(...daily.map(day => Number(day.net_revenue)), 0);
    const amount = Number(value);
    return max > 0 && Number.isFinite(amount) ? Math.max(4, (amount / max) * 100) : 0;
  }

  formatReportDate(value: string): string {
    return new Date(`${value}T00:00:00`).toLocaleDateString('vi-VN', {
      day: '2-digit',
      month: '2-digit'
    });
  }

  private extractError(error: HttpErrorResponse, fallback: string): string {
    return error.error?.message || error.error?.detail || fallback;
  }

  /** Tải dữ liệu thật từ Catalog Service để hiển thị lên Tổng quan */
  loadRealCatalogSummary(): void {
    this.isLoadingCatalog.set(true);
    this.catalogError.set('');

    this.catalogService.getCategories().subscribe({
      next: cats => this.categories.set(cats),
      error: () => {
        // Lỗi chung được hiển thị tại khối sản phẩm
      }
    });

    this.catalogService.getProducts({ page: 1, size: 50 }).subscribe({
      next: res => {
        this.products.set(res.items);
        this.totalProducts.set(res.total);
        this.isLoadingCatalog.set(false);
      },
      error: () => {
        this.isLoadingCatalog.set(false);
        this.catalogError.set(
          'Chưa kết nối được Catalog Service (:8002) qua API Gateway (:8000).'
        );
      }
    });
  }

  /** Định dạng số tiền sang chuẩn VNĐ, ví dụ `65.000 ₫` */
  formatVnd(priceStr: string | number): string {
    const num = Number(priceStr);
    if (Number.isNaN(num)) return '0 ₫';
    return `${num.toLocaleString('vi-VN')} ₫`;
  }

  /** Định dạng số tiền rút gọn hiển thị trên đầu cột biểu đồ, ví dụ `3,1 tr` hoặc `450k` */
  formatCompactVnd(priceStr: string | number): string {
    const num = Number(priceStr);
    if (!Number.isFinite(num)) return '0';
    if (Math.abs(num) >= 1_000_000) {
      return `${(num / 1_000_000).toLocaleString('vi-VN', { maximumFractionDigits: 1 })} tr`;
    }
    if (Math.abs(num) >= 1_000) {
      return `${Math.round(num / 1_000).toLocaleString('vi-VN')}k`;
    }
    return `${Math.round(num).toLocaleString('vi-VN')} ₫`;
  }

  /** Chuyển mã đơn vị tính sang nhãn hiển thị */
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

  formatQty(value: string | number): string {
    const quantity = Number(value);
    return Number.isFinite(quantity)
      ? quantity.toLocaleString('vi-VN', { maximumFractionDigits: 3 })
      : '—';
  }

  isPositiveQuantity(value: string | number): boolean {
    const quantity = Number(value);
    return Number.isFinite(quantity) && quantity > 0;
  }
}
