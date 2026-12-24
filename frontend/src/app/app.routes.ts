/**
 * Module: app.routes.ts
 * Nhiệm vụ: Định nghĩa bảng định tuyến (Routing) và phân tách khu vực theo vai trò RBAC:
 *           - `/shop`: Cửa hàng trực tuyến (Storefront) công khai cho Khách hàng.
 *           - `/profile`: Hồ sơ cá nhân & đổi mật khẩu cho Khách hàng (yêu cầu đăng nhập).
 *           - `/login`, `/register`: Màn hình xác thực.
 *           - `/dashboard`, `/pos`, `/orders`, `/payments`, `/catalog`, `/inventory`, `/procurement`, `/reports`, `/users`, `/audit-logs`: Khu vực quản trị nội bộ (chặn theo `roleGuard`).
 */

import { Routes } from '@angular/router';
import { LoginComponent } from './features/auth/login/login.component';
import { RegisterComponent } from './features/auth/register/register.component';
import { ForgotPasswordComponent } from './features/auth/forgot-password/forgot-password.component';
import { ResetPasswordComponent } from './features/auth/reset-password/reset-password.component';
import { DashboardComponent } from './features/dashboard/dashboard.component';
import { CatalogComponent } from './features/catalog/catalog.component';
import { InventoryComponent } from './features/inventory/inventory.component';
import { ProcurementComponent } from './features/procurement/procurement.component';
import { UsersComponent } from './features/users/users.component';
import { AuditLogsComponent } from './features/audit-logs/audit-logs.component';
import { PosComponent } from './features/pos/pos.component';
import { OrdersComponent } from './features/orders/orders.component';
import { PaymentsComponent } from './features/payments/payments.component';
import { CouponsComponent } from './features/coupons/coupons.component';
import { CustomersComponent } from './features/customers/customers.component';
import { ReportsComponent } from './features/reports/reports.component';
import { LandingComponent } from './features/landing/landing.component';
import { ShopComponent } from './features/shop/shop.component';
import { PromotionsComponent } from './features/promotions/promotions.component';
import { CustomerProfileComponent } from './features/profile/customer-profile.component';
import { authGuard, homeRedirectGuard } from './core/guards/auth.guard';
import { roleGuard } from './core/guards/role.guard';
import { INTERNAL_ROLES } from './core/services/auth.service';

export const routes: Routes = [
  { path: '', pathMatch: 'full', component: LandingComponent, canActivate: [homeRedirectGuard] },
  { path: 'login', component: LoginComponent },
  { path: 'register', component: RegisterComponent },
  { path: 'forgot-password', component: ForgotPasswordComponent },
  { path: 'reset-password', component: ResetPasswordComponent },
  { path: 'shop', component: ShopComponent },
  { path: 'promotions', component: PromotionsComponent },
  { path: 'profile', component: CustomerProfileComponent, canActivate: [authGuard] },
  {
    path: 'dashboard',
    component: DashboardComponent,
    canActivate: [authGuard, roleGuard(INTERNAL_ROLES)]
  },
  {
    path: 'pos',
    component: PosComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'STAFF'])]
  },
  {
    path: 'orders',
    component: OrdersComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'STAFF'])]
  },
  {
    path: 'payments',
    component: PaymentsComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'STAFF'])]
  },
  {
    path: 'coupons',
    component: CouponsComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'STAFF'])]
  },
  {
    path: 'customers',
    component: CustomersComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'STAFF'])]
  },
  {
    path: 'catalog',
    component: CatalogComponent,
    canActivate: [authGuard, roleGuard(INTERNAL_ROLES)]
  },
  {
    path: 'inventory',
    component: InventoryComponent,
    canActivate: [authGuard, roleGuard(INTERNAL_ROLES)]
  },
  {
    path: 'procurement',
    component: ProcurementComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'WAREHOUSE'])]
  },
  {
    path: 'reports',
    component: ReportsComponent,
    canActivate: [authGuard, roleGuard(['ADMIN', 'MANAGER', 'WAREHOUSE'])]
  },
  {
    path: 'users',
    component: UsersComponent,
    canActivate: [authGuard, roleGuard(INTERNAL_ROLES)]
  },
  {
    path: 'audit-logs',
    component: AuditLogsComponent,
    canActivate: [authGuard, roleGuard(['ADMIN'])]
  },
  { path: '**', redirectTo: '' }
];
