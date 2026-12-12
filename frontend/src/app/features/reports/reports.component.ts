/**
 * Module: features/reports/reports.component.ts
 * Nhiệm vụ: Khung màn hình Báo cáo & Phân tích quản trị (`/reports`) phân quyền theo RBAC
 *           (`ADMIN`, `MANAGER`, `WAREHOUSE`), hỗ trợ chuyển tab (`revenue`, `top-products`,
 *           `inventory`, `wastage`) qua query param `?tab=` để TV4 tích hợp `ReportService`.
 */

import { CommonModule } from '@angular/common';
import { Component, OnDestroy, OnInit, computed, signal } from '@angular/core';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { Subscription } from 'rxjs';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';

export type ReportTabKey = 'revenue' | 'top-products' | 'inventory' | 'wastage';

interface ReportTabItem {
  key: ReportTabKey;
  label: string;
  description: string;
  requiresFinancialAccess: boolean;
}

const REPORT_TABS: readonly ReportTabItem[] = [
  {
    key: 'revenue',
    label: 'Doanh thu theo kỳ',
    description: 'Tổng hợp đơn hàng POS/Online, doanh thu gộp, chiết khấu và doanh thu thuần (FR-F01).',
    requiresFinancialAccess: true
  },
  {
    key: 'top-products',
    label: 'Sản phẩm bán chạy',
    description: 'Xếp hạng trái cây theo sản lượng, doanh thu, giá vốn ước tính và lợi nhuận gộp (FR-F02).',
    requiresFinancialAccess: true
  },
  {
    key: 'inventory',
    label: 'Tồn kho & Sắp hết hạn',
    description: 'Tổng tồn khả dụng, giá trị tồn kho theo giá vốn và danh sách lô cận hạn FEFO (FR-F03).',
    requiresFinancialAccess: false
  },
  {
    key: 'wastage',
    label: 'Hao hụt & Hủy hàng',
    description: 'Thống kê khối lượng và chi phí thiệt hại do hết hạn hoặc dập hỏng (FR-F04).',
    requiresFinancialAccess: false
  }
];

@Component({
  selector: 'app-reports',
  standalone: true,
  imports: [CommonModule, RouterLink, AdminLayoutComponent],
  templateUrl: './reports.component.html',
  styleUrls: ['./reports.component.css']
})
export class ReportsComponent implements OnInit, OnDestroy {
  private routeSub?: Subscription;

  canViewFinancialReports = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER')
  );

  visibleTabs = computed(() =>
    REPORT_TABS.filter(
      tab => !tab.requiresFinancialAccess || this.canViewFinancialReports()
    )
  );

  activeTab = signal<ReportTabKey>('revenue');

  activeTabMeta = computed(() => {
    const current = this.activeTab();
    return (
      this.visibleTabs().find(tab => tab.key === current) ??
      this.visibleTabs()[0] ??
      REPORT_TABS[2]
    );
  });

  pageTitle = computed(() => this.activeTabMeta().label);

  constructor(
    public authService: AuthService,
    private route: ActivatedRoute,
    private router: Router
  ) {}

  ngOnInit(): void {
    this.routeSub = this.route.queryParamMap.subscribe(params => {
      const requested = params.get('tab') as ReportTabKey | null;
      const allowedKeys = new Set(this.visibleTabs().map(t => t.key));
      const fallback: ReportTabKey = this.canViewFinancialReports()
        ? 'revenue'
        : 'wastage';

      if (requested && allowedKeys.has(requested)) {
        this.activeTab.set(requested);
        return;
      }

      this.activeTab.set(fallback);
      if (requested !== fallback) {
        void this.router.navigate([], {
          relativeTo: this.route,
          queryParams: { tab: fallback },
          replaceUrl: true
        });
      }
    });
  }

  ngOnDestroy(): void {
    this.routeSub?.unsubscribe();
  }

  /** Chuyển tab báo cáo và đồng bộ query param `?tab=` trên URL */
  selectTab(tabKey: ReportTabKey): void {
    const allowedKeys = new Set(this.visibleTabs().map(t => t.key));
    if (!allowedKeys.has(tabKey)) {
      return;
    }
    this.activeTab.set(tabKey);
    void this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { tab: tabKey },
      queryParamsHandling: 'merge'
    });
  }
}
