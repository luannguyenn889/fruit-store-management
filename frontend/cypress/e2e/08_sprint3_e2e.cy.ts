/**
 * Spec E2E Sprint 3 (TV5 QA):
 * Phu /shop, /dashboard, /reports, /pos, /orders, /payments, /audit-logs va RBAC 5 vai tro.
 * Khong sua constants.ts; tuong thich Cypress 16+ (khong dung Cypress.env()).
 */
import { TEST_CONFIG } from '../support/constants';

const S3_ACCOUNTS = {
  adminEmail: 'admin@fruitstore.com',
  adminPassword: 'Admin@123',
  warehouseEmail: 'warehouse@fruitstore.com',
  warehousePassword: 'Warehouse@123',
  customerEmail: 'customer@fruitstore.com',
  customerPassword: 'Customer@123',
};

describe('Sprint 3 E2E - Storefront, POS, Reporting, RBAC & Audit Logs', () => {
  beforeEach(() => {
    cy.clearLocalStorage();
  });

  it('TC_S3_01: /shop cong khai tai catalog (200) va ton kho cong khai /stock/public (200)', () => {
    cy.intercept('GET', '**/api/v1/catalog/products*').as('getPublicCatalog');
    cy.intercept('GET', '**/api/v1/inventory/stock/public*').as('getPublicStock');
    cy.visit('/shop');
    cy.contains('h1', 'Trái cây tươi chọn lọc mỗi ngày').should('be.visible');
    cy.wait('@getPublicCatalog').its('response.statusCode').should('eq', 200);
    cy.wait('@getPublicStock').its('response.statusCode').should('eq', 200);
  });

  it('TC_S3_02: MANAGER xem /dashboard day du KPI va bieu do 7 ngay', () => {
    cy.intercept('GET', '**/api/v1/reports/dashboard*').as('getDash');
    cy.loginByApi(TEST_CONFIG.managerEmail, TEST_CONFIG.managerPassword);
    cy.visit('/dashboard');
    cy.wait('@getDash').then(({ response }) => {
      expect(response?.statusCode).to.eq(200);
      expect(response?.body?.kpis?.today_revenue).to.be.a('string');
    });
    cy.contains('h1', 'Xin chào').should('be.visible');
    cy.contains('h2', 'Doanh thu 7 ngày gần nhất').should('be.visible');
    cy.contains('h2', 'Sản phẩm trong Catalog').should('be.visible');
    cy.contains('h2', 'Lô hàng sắp hết hạn').should('be.visible');
  });

  it('TC_S3_03: WAREHOUSE vao /dashboard khong goi API doanh thu; BE van che doanh thu neu goi truc tiep', () => {
    let dashCalled = false;
    cy.intercept('GET', '**/api/v1/reports/dashboard*', () => {
      dashCalled = true;
    }).as('getWhDashAttempt');
    cy.loginByApi(S3_ACCOUNTS.warehouseEmail, S3_ACCOUNTS.warehousePassword);
    cy.visit('/dashboard');
    cy.location('pathname').should('eq', '/dashboard');
    cy.contains('h1', 'Xin chào').should('be.visible');
    cy.wait(1500).then(() => {
      expect(dashCalled, 'FE khong goi /reports/dashboard voi WAREHOUSE').to.eq(false);
    });
    cy.window().then(win => {
      const token = win.localStorage.getItem('fruitstore_access_token');
      cy.request({
        method: 'GET',
        url: `${TEST_CONFIG.apiUrl}/reports/dashboard`,
        headers: { Authorization: `Bearer ${token}` },
      }).then(resp => {
        expect(resp.status).to.eq(200);
        expect(resp.body?.kpis?.today_revenue).to.eq(null);
        expect(resp.body?.revenue_7d).to.deep.eq([]);
      });
    });
  });

  it('TC_S3_04: MANAGER xem /reports day du 4 tab bao cao', () => {
    cy.intercept('GET', '**/api/v1/reports/revenue*').as('getRev');
    cy.intercept('GET', '**/api/v1/reports/top-products*').as('getTop');
    cy.intercept('GET', '**/api/v1/reports/inventory-summary*').as('getInv');
    cy.intercept('GET', '**/api/v1/reports/wastage*').as('getWst');
    cy.loginByApi(TEST_CONFIG.managerEmail, TEST_CONFIG.managerPassword);
    cy.visit('/reports');
    cy.wait('@getRev').its('response.statusCode').should('eq', 200);
    cy.wait('@getTop').its('response.statusCode').should('eq', 200);
    cy.wait('@getInv').its('response.statusCode').should('eq', 200);
    cy.wait('@getWst').its('response.statusCode').should('eq', 200);
    cy.contains('h1', 'Báo cáo hoạt động').should('be.visible');
    cy.get('[aria-selected]').should('have.length', 4);
    cy.get('[aria-selected]').eq(0).click();
    cy.contains('h2', 'Doanh thu').should('be.visible');
    cy.get('[aria-selected]').eq(1).click();
    cy.contains('h2', 'Sản phẩm bán chạy').should('be.visible');
    cy.get('[aria-selected]').eq(2).click();
    cy.contains('h2', 'Tồn kho').should('be.visible');
    cy.get('[aria-selected]').eq(3).click();
    cy.contains('h2', 'Hao hụt & hết hạn').should('be.visible');
  });

  it('TC_S3_05: STAFF truy cap /pos tai duoc catalog va gio don tai quay', () => {
    cy.intercept('GET', '**/api/v1/catalog/products*').as('getPosCatalog');
    cy.loginByApi(TEST_CONFIG.staffEmail, TEST_CONFIG.staffPassword);
    cy.visit('/pos');
    cy.wait('@getPosCatalog').its('response.statusCode').should('eq', 200);
    cy.location('pathname').should('eq', '/pos');
    cy.contains('h2', 'Đơn tại quầy').should('be.visible');
  });

  it('TC_S3_06: STAFF xem /orders va /payments co du lieu 30 ngay da seed', () => {
    cy.intercept('GET', '**/api/v1/orders*').as('getOrders');
    cy.intercept('GET', '**/api/v1/payments*').as('getPayments');
    cy.loginByApi(TEST_CONFIG.staffEmail, TEST_CONFIG.staffPassword);
    cy.visit('/orders');
    cy.wait('@getOrders').then(({ response }) => {
      expect(response?.statusCode).to.eq(200);
      expect(response?.body?.items?.length).to.be.greaterThan(0);
    });
    cy.location('pathname').should('eq', '/orders');
    cy.visit('/payments');
    cy.wait('@getPayments').then(({ response }) => {
      expect(response?.statusCode).to.eq(200);
      expect(response?.body?.items?.length).to.be.greaterThan(0);
    });
    cy.location('pathname').should('eq', '/payments');
  });

  it('TC_S3_07: STAFF bi roleGuard chan khi vao /reports va /audit-logs', () => {
    cy.loginByApi(TEST_CONFIG.staffEmail, TEST_CONFIG.staffPassword);
    cy.visit('/reports');
    cy.location('pathname').should('not.eq', '/reports');
    cy.visit('/audit-logs');
    cy.location('pathname').should('not.eq', '/audit-logs');
  });

  it('TC_S3_08: CUSTOMER bi roleGuard chan khi vao /dashboard va /pos', () => {
    cy.loginByApi(S3_ACCOUNTS.customerEmail, S3_ACCOUNTS.customerPassword);
    cy.visit('/dashboard');
    cy.location('pathname').should('not.eq', '/dashboard');
    cy.visit('/pos');
    cy.location('pathname').should('not.eq', '/pos');
  });

  it('TC_S3_09: ADMIN xem /audit-logs co 2 su kien kiem toan that', () => {
    cy.intercept('GET', '**/api/v1/auth/audit-logs*').as('getAudits');
    cy.loginByApi(S3_ACCOUNTS.adminEmail, S3_ACCOUNTS.adminPassword);
    cy.visit('/audit-logs');
    cy.wait('@getAudits').then(({ response }) => {
      expect(response?.statusCode).to.eq(200);
      const actions = (response?.body?.items || []).map((i: { action: string }) => i.action);
      expect(actions).to.include.members(['ADMIN_CREATE_USER', 'UPDATE_USER_STATUS']);
    });
    cy.location('pathname').should('eq', '/audit-logs');
  });
});