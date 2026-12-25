/**
 * Module: features/reports/reports.component.ts
 * Nhiệm vụ: Màn hình Báo cáo & Phân tích quản trị (`/reports`), hiển thị doanh thu,
 *           top sản phẩm bán chạy, tồn kho và hao hụt theo RBAC (`ADMIN`, `MANAGER`, `WAREHOUSE`).
 */

import { Component, ElementRef, OnInit, computed, inject, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { HttpErrorResponse } from '@angular/common/http';
import { FormsModule } from '@angular/forms';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import { CatalogService } from '../../core/services/catalog.service';
import { InventoryService } from '../../core/services/inventory.service';
import {
  InventoryReport,
  ProductSalesSummary,
  ReportService,
  RestockActionItem,
  RestockSuggestionItem,
  RestockSuggestionsResponse,
  RevenueReport,
  WastageReport
} from '../../core/services/report.service';
import { ToastService } from '../../core/services/toast.service';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

type ReportTab = 'revenue' | 'top-products' | 'inventory' | 'wastage' | 'restock';
type InventoryFilter = 'all' | 'expiring' | 'reserved';
type InventorySortKey = 'product_name' | 'total_remaining' | 'total_reserved' | 'expiring_soon_qty' | 'inventory_value';

@Component({
  selector: 'app-reports',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink, AdminLayoutComponent, SkeletonLoaderComponent],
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
      { key: 'wastage', label: 'Hao hụt & hết hạn' },
      { key: 'restock', label: 'Gợi ý nhập & Kích cầu' }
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

  inventorySearch = signal('');
  inventoryFilter = signal<InventoryFilter>('all');
  inventorySortKey = signal<InventorySortKey>('expiring_soon_qty');
  inventorySortDir = signal<'asc' | 'desc'>('desc');

  isAnyLoading = computed(
    () =>
      this.isLoadingRevenue() ||
      this.isLoadingTopProducts() ||
      this.isLoadingInventory() ||
      this.isLoadingWastage()
  );

  filteredInventoryItems = computed(() => {
    const raw = this.inventory()?.items ?? [];
    const keyword = this.inventorySearch().trim().toLowerCase();
    const filter = this.inventoryFilter();
    const key = this.inventorySortKey();
    const factor = this.inventorySortDir() === 'asc' ? 1 : -1;

    const filtered = raw.filter(item => {
      if (keyword && !item.product_name.toLowerCase().includes(keyword)) {
        return false;
      }
      if (filter === 'expiring' && (Number(item.expiring_soon_qty) || 0) <= 0) {
        return false;
      }
      if (filter === 'reserved' && (Number(item.total_reserved) || 0) <= 0) {
        return false;
      }
      return true;
    });

    return [...filtered].sort((a, b) => {
      if (key === 'product_name') {
        return a.product_name.localeCompare(b.product_name, 'vi') * factor;
      }
      return ((Number(a[key]) || 0) - (Number(b[key]) || 0)) * factor;
    });
  });

  hasExpiringTotal = computed(() => (Number(this.inventory()?.expiring_soon_qty) || 0) > 0);

  // Gợi ý nhập hàng & kích cầu (Task 7)
  restockData = signal<RestockSuggestionsResponse | null>(null);
  isLoadingRestock = signal(false);
  restockError = signal('');
  restockLookbackDays = signal(14);
  restockSafetyDays = signal(1);
  restockFilter = signal('');
  selectedRestockIds = signal<Set<string>>(new Set());
  editedSuggestedQty = signal<Record<string, string>>({});
  isCreatingDraftPO = signal(false);

  // Modal áp dụng giảm giá / Flash Sale
  saleModalItem = signal<RestockSuggestionItem | null>(null);
  saleModalAction = signal<RestockActionItem | null>(null);
  saleDiscountPercent = '20';
  saleStartsAt = '';
  saleEndsAt = '';
  saleReason = '';
  isApplyingSale = signal(false);

  selectedRestockCount = computed(() => this.selectedRestockIds().size);

  constructor(
    public authService: AuthService,
    private reportService: ReportService,
    private catalogService: CatalogService,
    private inventoryService: InventoryService,
    private toastService: ToastService,
    private route: ActivatedRoute,
    private router: Router
  ) {}

  ngOnInit(): void {
    this.route.queryParamMap.subscribe(params => {
      const requestedTab = this.visibleTabs().find(tab => tab.key === params.get('tab'));
      this.activeTab.set(requestedTab?.key ?? this.visibleTabs()[0].key);
      if (this.activeTab() === 'restock' && !this.restockData()) {
        this.loadRestockSuggestions();
      }
    });
    this.loadReports();
  }

  selectTab(tab: ReportTab): void {
    if (!this.visibleTabs().some(visibleTab => visibleTab.key === tab)) return;
    this.activeTab.set(tab);
    if (tab === 'restock') {
      this.loadRestockSuggestions();
    }
    this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { tab },
      queryParamsHandling: 'merge'
    });
  }

  loadRestockSuggestions(): void {
    this.isLoadingRestock.set(true);
    this.restockError.set('');
    this.reportService
      .getRestockSuggestions({
        lookback_days: this.restockLookbackDays(),
        safety_days: this.restockSafetyDays(),
        classification: this.restockFilter() || undefined
      })
      .subscribe({
        next: res => {
          this.restockData.set(res);
          const qtyMap: Record<string, string> = {};
          for (const item of res.items) {
            qtyMap[item.product_id] = String(Number(item.suggested_qty));
          }
          this.editedSuggestedQty.set(qtyMap);
          this.selectedRestockIds.set(new Set());
          this.isLoadingRestock.set(false);
        },
        error: err => {
          this.restockError.set(this.extractError(err, 'Không thể tải gợi ý nhập hàng.'));
          this.isLoadingRestock.set(false);
        }
      });
  }

  toggleRestockSelect(productId: string): void {
    this.selectedRestockIds.update(prev => {
      const next = new Set(prev);
      if (next.has(productId)) next.delete(productId);
      else next.add(productId);
      return next;
    });
  }

  updateEditedQty(productId: string, value: string): void {
    this.editedSuggestedQty.update(prev => ({ ...prev, [productId]: value }));
  }

  getEditedQty(productId: string, fallback: string): string {
    return this.editedSuggestedQty()[productId] ?? String(Number(fallback));
  }

  createDraftPOsFromSelected(): void {
    const data = this.restockData();
    if (!data || this.isCreatingDraftPO()) return;
    const selectedIds = this.selectedRestockIds();
    const chosen = data.items.filter(
      item => selectedIds.has(item.product_id) && Number(this.getEditedQty(item.product_id, item.suggested_qty)) > 0
    );
    if (chosen.length === 0) {
      this.toastService.warning('Vui lòng chọn ít nhất 1 sản phẩm có SL gợi ý > 0.');
      return;
    }

    const bySupplier = new Map<string, RestockSuggestionItem[]>();
    const missingSupplier: string[] = [];
    for (const item of chosen) {
      if (!item.supplier_id) {
        missingSupplier.push(item.name);
        continue;
      }
      const group = bySupplier.get(item.supplier_id) ?? [];
      group.push(item);
      bySupplier.set(item.supplier_id, group);
    }

    if (bySupplier.size === 0) {
      this.toastService.warning(
        `Không thể tạo PO tự động vì chưa có NCC gần nhất cho: ${missingSupplier.join(', ')}.`
      );
      return;
    }

    this.isCreatingDraftPO.set(true);
    let pending = bySupplier.size;
    let createdCount = 0;
    const finish = () => {
      pending -= 1;
      if (pending <= 0) {
        this.isCreatingDraftPO.set(false);
        if (createdCount > 0) {
          const skipNote = missingSupplier.length
            ? ` (bỏ qua ${missingSupplier.length} SP thiếu NCC)`
            : '';
          this.toastService.success(
            `Đã tạo ${createdCount} phiếu nhập DRAFT tại mục Nhập hàng NCC${skipNote}.`
          );
          this.loadRestockSuggestions();
        }
      }
    };

    for (const [supplierId, items] of bySupplier.entries()) {
      this.inventoryService
        .createPurchaseOrder({
          supplier_id: supplierId,
          items: items.map(item => ({
            product_id: item.product_id,
            quantity_ordered: Number(this.getEditedQty(item.product_id, item.suggested_qty)).toFixed(3),
            unit_cost: Number(item.last_unit_cost || 0).toFixed(2)
          }))
        })
        .subscribe({
          next: () => {
            createdCount += 1;
            finish();
          },
          error: err => {
            this.toastService.error(
              err?.error?.message || `Lỗi tạo PO DRAFT cho NCC ${supplierId}.`
            );
            finish();
          }
        });
    }
  }

  openSaleModal(item: RestockSuggestionItem, action: RestockActionItem): void {
    this.saleModalItem.set(item);
    this.saleModalAction.set(action);
    this.saleDiscountPercent = String(action.params['discount_percent'] ?? 20);
    this.saleStartsAt = this.toLocalDateTimeInput(action.params['starts_at'] as string | undefined);
    this.saleEndsAt = this.toLocalDateTimeInput(action.params['ends_at'] as string | undefined);
    this.saleReason = String(action.params['reason'] ?? action.message);
  }

  closeSaleModal(): void {
    if (this.isApplyingSale()) return;
    this.saleModalItem.set(null);
    this.saleModalAction.set(null);
  }

  submitSaleAction(): void {
    const item = this.saleModalItem();
    const action = this.saleModalAction();
    if (!item || !action || this.isApplyingSale()) return;
    const pct = Number(this.saleDiscountPercent);
    if (!Number.isFinite(pct) || pct <= 0 || pct >= 100) {
      this.toastService.warning('Phần trăm giảm giá phải nằm trong khoảng (0, 100).');
      return;
    }
    if (!this.saleEndsAt) {
      this.toastService.warning('Vui lòng chọn thời gian kết thúc khuyến mãi.');
      return;
    }
    this.isApplyingSale.set(true);
    const saleType =
      action.type === 'EXPIRY_MARKDOWN'
        ? 'EXPIRY_MARKDOWN'
        : action.type === 'FLASH_SALE'
        ? 'FLASH_SALE'
        : 'MANUAL';
    this.catalogService
      .setProductSale(item.product_id, {
        discount_percent: String(pct),
        starts_at: this.saleStartsAt ? new Date(this.saleStartsAt).toISOString() : undefined,
        ends_at: new Date(this.saleEndsAt).toISOString(),
        sale_type: saleType,
        reason: this.saleReason.trim() || undefined
      })
      .subscribe({
        next: () => {
          this.isApplyingSale.set(false);
          this.saleModalItem.set(null);
          this.saleModalAction.set(null);
          this.toastService.success(`Đã áp dụng giảm ${pct}% cho ${item.name}.`);
          this.loadRestockSuggestions();
        },
        error: err => {
          this.isApplyingSale.set(false);
          this.toastService.error(err?.error?.message || 'Không thể áp dụng khuyến mãi.');
        }
      });
  }

  endProductSale(item: RestockSuggestionItem): void {
    this.catalogService.clearProductSale(item.product_id).subscribe({
      next: () => {
        this.toastService.success(`Đã kết thúc khuyến mãi cho ${item.name}.`);
        this.loadRestockSuggestions();
      },
      error: err => {
        this.toastService.error(err?.error?.message || 'Không thể kết thúc khuyến mãi.');
      }
    });
  }

  classificationLabel(cls: string): string {
    switch (cls) {
      case 'FAST': return 'Bán tốt / Cần nhập';
      case 'SLOW': return 'Bán chậm / Hao hụt';
      case 'NORMAL': return 'Ổn định';
      case 'NO_DATA': return 'Ít dữ liệu';
      default: return cls;
    }
  }

  private toLocalDateTimeInput(iso?: string): string {
    const dt = iso ? new Date(iso) : new Date();
    if (Number.isNaN(dt.getTime())) return '';
    const pad = (n: number) => String(n).padStart(2, '0');
    return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}T${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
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

  applyQuickRange(range: '7d' | '30d' | 'month'): void {
    const end = new Date();
    let start: Date;
    if (range === '7d') {
      start = new Date(end);
      start.setDate(end.getDate() - 6);
    } else if (range === '30d') {
      start = new Date(end);
      start.setDate(end.getDate() - 29);
    } else {
      start = new Date(end.getFullYear(), end.getMonth(), 1);
    }
    this.fromDate.set(this.toDateInputValue(start));
    this.toDate.set(this.toDateInputValue(end));
    this.loadReports();
  }

  onInventorySearchInput(event: Event): void {
    const input = event.target;
    if (input instanceof HTMLInputElement) {
      this.inventorySearch.set(input.value);
    }
  }

  sortInventoryBy(key: InventorySortKey): void {
    if (this.inventorySortKey() === key) {
      this.inventorySortDir.update(dir => (dir === 'asc' ? 'desc' : 'asc'));
    } else {
      this.inventorySortKey.set(key);
      this.inventorySortDir.set(key === 'product_name' ? 'asc' : 'desc');
    }
  }

  getInventoryAriaSort(key: InventorySortKey): 'ascending' | 'descending' | 'none' {
    if (this.inventorySortKey() !== key) {
      return 'none';
    }
    return this.inventorySortDir() === 'asc' ? 'ascending' : 'descending';
  }

  isPositive(value: string | number | null | undefined): boolean {
    const num = Number(value ?? 0);
    return Number.isFinite(num) && num > 0;
  }

  exportInventoryCsv(): void {
    const items = this.filteredInventoryItems();
    const snapshot = this.inventory()?.snapshot_date ?? this.today();
    if (!items.length) {
      return;
    }
    const escape = (val: string | number): string => `"${String(val).replace(/"/g, '""')}"`;
    const header = ['San pham', 'Ton hien co', 'Dang giu', 'Sap het han', 'Gia tri ton (VND)'].join(',');
    const rows = items.map(item =>
      [
        escape(item.product_name),
        Number(item.total_remaining) || 0,
        Number(item.total_reserved) || 0,
        Number(item.expiring_soon_qty) || 0,
        Math.round(Number(item.inventory_value) || 0)
      ].join(',')
    );
    const csv = `\uFEFF${[header, ...rows].join('\n')}`;
    const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `bao-cao-ton-kho-${snapshot}.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }

  formatVnd(value: string | number | null | undefined): string {
    const amount = Number(value ?? 0);
    return Number.isFinite(amount) ? `${Math.round(amount).toLocaleString('vi-VN')} ₫` : '—';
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
    return `${Math.round(amount).toLocaleString('vi-VN')} ₫`;
  }

  formatQuantity(value: string | number | null | undefined): string {
    const quantity = Number(value ?? 0);
    return Number.isFinite(quantity)
      ? quantity.toLocaleString('vi-VN', { maximumFractionDigits: 3 })
      : '—';
  }

  toNumber(value: string | number | null | undefined): number {
    const n = Number(value ?? 0);
    return Number.isFinite(n) ? n : 0;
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
