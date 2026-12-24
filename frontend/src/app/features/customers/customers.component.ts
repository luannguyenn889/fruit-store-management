/**
 * Module: features/customers/customers.component.ts
 * Nhiệm vụ: Màn hình Quản lý Khách hàng & Hạng thành viên VIP (`/customers`).
 *           - Tra cứu khách hàng, lọc theo hạng (STANDARD/SILVER/GOLD/VIP) và trạng thái
 *             đồng ý đăng ký thành viên tích điểm (`is_loyalty_member`).
 *           - Tạo mới khách hàng kèm tùy chọn đăng ký thành viên & ngày sinh.
 *           - Drawer xem chi tiết thẻ hạng, bảo lưu hạng, kích hoạt thành viên,
 *             xem sổ cái điểm (`loyalty_point_ledger`) và cộng điểm thưởng (`BONUS`).
 *           - Kích hoạt job xét lại hạng định kỳ & job tri ân sinh nhật cho MANAGER/ADMIN.
 */

import { Component, HostListener, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { AdminLayoutComponent } from '../../core/layout/admin-layout/admin-layout.component';
import { AuthService } from '../../core/services/auth.service';
import {
  CustomerLoyaltySummary,
  LoyaltyLedgerEntry,
  LoyaltyService
} from '../../core/services/loyalty.service';
import { Customer, OrderService } from '../../core/services/order.service';
import { ToastService } from '../../core/services/toast.service';
import { PaginationComponent } from '../../shared/components/pagination/pagination.component';
import { SkeletonLoaderComponent } from '../../shared/components/skeleton-loader/skeleton-loader.component';

@Component({
  selector: 'app-customers',
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    AdminLayoutComponent,
    SkeletonLoaderComponent,
    PaginationComponent
  ],
  templateUrl: './customers.component.html',
  styleUrls: ['./customers.component.css']
})
export class CustomersComponent implements OnInit {
  canRunAdminOps = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER')
  );

  // Danh sách khách hàng
  customers = signal<Customer[]>([]);
  totalCustomers = signal(0);
  currentPage = signal(1);
  pageSize = signal(15);
  totalPages = signal(1);
  isLoading = signal(false);
  loadError = signal('');

  // Bộ lọc
  searchQuery = '';
  filterTier = '';
  filterMember = '';

  // Modal tạo mới khách hàng
  showCreateModal = signal(false);
  isSavingCreate = signal(false);
  createError = signal('');
  newFullName = '';
  newPhone = '';
  newEmail = '';
  newDob = '';
  newIsMember = true;

  // Drawer hồ sơ thành viên & sổ cái điểm
  showDrawer = signal(false);
  selectedCustomer = signal<Customer | null>(null);
  loyaltySummary = signal<CustomerLoyaltySummary | null>(null);
  ledgerEntries = signal<LoyaltyLedgerEntry[]>([]);
  ledgerTotal = signal(0);
  ledgerPage = signal(1);
  ledgerPages = signal(1);
  ledgerFilterType = '';
  isLoadingDrawer = signal(false);
  isEnrolling = signal(false);
  editDob = '';
  isSavingDob = signal(false);

  // Modal cộng / điều chỉnh điểm (MANAGER/ADMIN)
  showAdjustModal = signal(false);
  adjustType: 'BONUS' | 'REDEEM' | 'EXPIRE' = 'BONUS';
  adjustPoints = 50;
  adjustNote = '';
  adjustError = signal('');
  isSavingAdjust = signal(false);

  // Jobs
  isRunningJobs = signal(false);

  constructor(
    public authService: AuthService,
    private orderService: OrderService,
    private loyaltyService: LoyaltyService,
    private toastService: ToastService
  ) {}

  ngOnInit(): void {
    this.loadCustomers(1);
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.showAdjustModal()) {
      this.closeAdjustModal();
    } else if (this.showCreateModal()) {
      this.closeCreateModal();
    } else if (this.showDrawer()) {
      this.closeDrawer();
    }
  }

  loadCustomers(page = 1): void {
    this.isLoading.set(true);
    this.loadError.set('');
    this.currentPage.set(page);

    const memberParam =
      this.filterMember === 'true' ? true : this.filterMember === 'false' ? false : null;

    this.orderService
      .searchCustomers(
        this.searchQuery,
        page,
        this.pageSize(),
        this.filterTier || undefined,
        memberParam
      )
      .subscribe({
        next: res => {
          this.customers.set(res.items);
          this.totalCustomers.set(res.total);
          this.totalPages.set(Math.max(1, res.pages));
          this.isLoading.set(false);
        },
        error: err => {
          this.loadError.set(
            err?.error?.message || 'Không thể tải danh sách khách hàng.'
          );
          this.isLoading.set(false);
        }
      });
  }

  resetFilters(): void {
    this.searchQuery = '';
    this.filterTier = '';
    this.filterMember = '';
    this.loadCustomers(1);
  }

  openCreateModal(): void {
    this.createError.set('');
    this.newFullName = '';
    this.newPhone = '';
    this.newEmail = '';
    this.newDob = '';
    this.newIsMember = true;
    this.showCreateModal.set(true);
  }

  closeCreateModal(): void {
    this.showCreateModal.set(false);
  }

  submitCreateCustomer(): void {
    this.createError.set('');
    const fullName = this.newFullName.trim();
    if (!fullName) {
      this.createError.set('Vui lòng nhập họ tên khách hàng.');
      return;
    }
    this.isSavingCreate.set(true);
    this.orderService
      .createCustomer({
        full_name: fullName,
        phone: this.newPhone.trim() || undefined,
        email: this.newEmail.trim() || undefined,
        date_of_birth: this.newDob || null,
        is_loyalty_member: this.newIsMember
      })
      .subscribe({
        next: created => {
          this.toastService.success(
            created.is_loyalty_member
              ? `Đã tạo thành viên ${created.full_name} (đã kích hoạt tích điểm).`
              : `Đã tạo hồ sơ khách hàng ${created.full_name}.`
          );
          this.isSavingCreate.set(false);
          this.closeCreateModal();
          this.loadCustomers(1);
        },
        error: err => {
          this.createError.set(
            err?.error?.message || 'Không thể tạo hồ sơ khách hàng.'
          );
          this.isSavingCreate.set(false);
        }
      });
  }

  openDrawer(customer: Customer): void {
    this.selectedCustomer.set(customer);
    this.editDob = customer.date_of_birth || '';
    this.ledgerFilterType = '';
    this.showDrawer.set(true);
    this.refreshDrawer(customer.id, 1);
  }

  closeDrawer(): void {
    this.showDrawer.set(false);
    this.selectedCustomer.set(null);
    this.loyaltySummary.set(null);
    this.ledgerEntries.set([]);
  }

  refreshDrawer(customerId: string, ledgerPage = 1): void {
    this.isLoadingDrawer.set(true);
    this.loyaltyService.getCustomerLoyalty(customerId).subscribe({
      next: summary => {
        this.loyaltySummary.set(summary);
        this.editDob = summary.date_of_birth || '';
        this.isLoadingDrawer.set(false);
      },
      error: () => this.isLoadingDrawer.set(false)
    });
    this.loadLedger(customerId, ledgerPage);
  }

  loadLedger(customerId: string, page = 1): void {
    this.ledgerPage.set(page);
    this.loyaltyService
      .getCustomerLedger(customerId, page, 10, this.ledgerFilterType || undefined)
      .subscribe({
        next: res => {
          this.ledgerEntries.set(res.items);
          this.ledgerTotal.set(res.total);
          this.ledgerPages.set(Math.max(1, res.pages));
        },
        error: () => {}
      });
  }

  enrollCustomerNow(customer: Customer): void {
    this.isEnrolling.set(true);
    this.loyaltyService
      .enrollCustomer(customer.id, this.editDob || customer.date_of_birth || null)
      .subscribe({
        next: summary => {
          this.isEnrolling.set(false);
          this.loyaltySummary.set(summary);
          this.toastService.success(
            `Đã kích hoạt thành viên tích điểm cho ${summary.full_name}.`
          );
          this.loadCustomers(this.currentPage());
        },
        error: err => {
          this.isEnrolling.set(false);
          this.toastService.error(err?.error?.message || 'Không thể đăng ký thành viên.');
        }
      });
  }

  saveCustomerDob(): void {
    const cust = this.selectedCustomer();
    if (!cust) return;
    this.isSavingDob.set(true);
    this.orderService
      .updateCustomer(cust.id, { date_of_birth: this.editDob || null })
      .subscribe({
        next: () => {
          this.isSavingDob.set(false);
          this.toastService.success('Đã cập nhật ngày sinh khách hàng.');
          this.refreshDrawer(cust.id, this.ledgerPage());
          this.loadCustomers(this.currentPage());
        },
        error: err => {
          this.isSavingDob.set(false);
          this.toastService.error(err?.error?.message || 'Không thể lưu ngày sinh.');
        }
      });
  }

  openAdjustModal(): void {
    this.adjustType = 'BONUS';
    this.adjustPoints = 50;
    this.adjustNote = '';
    this.adjustError.set('');
    this.showAdjustModal.set(true);
  }

  closeAdjustModal(): void {
    this.showAdjustModal.set(false);
  }

  submitAdjustPoints(): void {
    const cust = this.selectedCustomer();
    if (!cust) return;
    this.adjustError.set('');
    if (!this.adjustPoints || this.adjustPoints <= 0) {
      this.adjustError.set('Số điểm phải lớn hơn 0.');
      return;
    }
    if (!this.adjustNote.trim()) {
      this.adjustError.set('Vui lòng nhập lý do thưởng/điều chỉnh điểm.');
      return;
    }
    this.isSavingAdjust.set(true);
    const idemKey = `manual-${this.adjustType.toLowerCase()}-${cust.id}-${Date.now()}`;
    this.loyaltyService
      .adjustPoints(cust.id, {
        entry_type: this.adjustType,
        points: Math.round(this.adjustPoints),
        note: this.adjustNote.trim(),
        idempotency_key: idemKey
      })
      .subscribe({
        next: entry => {
          this.isSavingAdjust.set(false);
          this.toastService.success(
            `Đã cập nhật sổ điểm (${entry.points_delta > 0 ? '+' : ''}${entry.points_delta} điểm).`
          );
          this.closeAdjustModal();
          this.refreshDrawer(cust.id, 1);
          this.loadCustomers(this.currentPage());
        },
        error: err => {
          this.isSavingAdjust.set(false);
          this.adjustError.set(
            err?.error?.message || 'Không thể điều chỉnh điểm khách hàng.'
          );
        }
      });
  }

  runEvaluateTiers(): void {
    this.isRunningJobs.set(true);
    this.loyaltyService.runEvaluateTiersJob().subscribe({
      next: res => {
        this.isRunningJobs.set(false);
        this.toastService.success(
          `Đã xét hạng ${res.evaluated_count} thành viên: nâng ${res.upgraded_count}, bảo lưu/giữ ${res.retained_count}, hạ ${res.downgraded_count}.`
        );
        this.loadCustomers(this.currentPage());
      },
      error: err => {
        this.isRunningJobs.set(false);
        this.toastService.error(err?.error?.message || 'Không thể chạy xét hạng định kỳ.');
      }
    });
  }

  runBirthdayVouchers(): void {
    this.isRunningJobs.set(true);
    this.loyaltyService.runBirthdayVouchersJob().subscribe({
      next: res => {
        this.isRunningJobs.set(false);
        this.toastService.success(
          `Đã quét ${res.scanned_members} thành viên và phát hành ${res.granted_count} voucher sinh nhật.`
        );
      },
      error: err => {
        this.isRunningJobs.set(false);
        this.toastService.error(err?.error?.message || 'Không thể chạy tác vụ tri ân sinh nhật.');
      }
    });
  }

  formatTierLabel(tier?: string | null): string {
    switch ((tier || 'STANDARD').toUpperCase()) {
      case 'VIP':
        return 'VIP';
      case 'GOLD':
        return 'Vàng';
      case 'SILVER':
        return 'Bạc';
      default:
        return 'Tiêu chuẩn';
    }
  }

  formatEntryType(type: string): string {
    switch (type) {
      case 'EARN':
        return 'Tích điểm đơn';
      case 'REDEEM':
        return 'Đổi điểm';
      case 'BONUS':
        return 'Thưởng / Hoàn điểm';
      case 'EXPIRE':
        return 'Hết hạn';
      case 'REFUND_CLAWBACK':
        return 'Thu hồi hoàn tiền';
      default:
        return type;
    }
  }

  formatVnd(val: string | number | null | undefined): string {
    const num = Number(val ?? 0);
    return `${Math.round(num).toLocaleString('vi-VN')} ₫`;
  }
}
