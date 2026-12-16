/**
 * Module: core/services/report.service.ts
 * Nhiệm vụ: Dịch vụ HTTP giao tiếp với Reporting Service (`:8006`) thông qua API Gateway
 *           (`/api/v1/reports/*`), cung cấp dữ liệu Dashboard, Doanh thu, Top SP, Tồn kho & Hao hụt.
 */

import { Injectable } from '@angular/core';
import { HttpClient, HttpParams } from '@angular/common/http';
import { Observable } from 'rxjs';
import { environment } from '../../../environments/environment';

export interface ReportDateFilter {
  from_date?: string;
  to_date?: string;
}

export interface DailyRevenueSummary {
  report_date: string;
  total_orders: number;
  pos_orders: number;
  online_orders: number;
  gross_revenue: string;
  discount_total: string;
  net_revenue: string;
}

export interface ProductSalesSummary {
  product_id: string;
  product_sku: string;
  product_name: string;
  unit: string;
  quantity_sold: string;
  revenue: string;
  estimated_cogs: string;
}

export interface InventorySnapshot {
  product_id: string;
  product_name: string;
  total_remaining: string;
  total_reserved: string;
  expiring_soon_qty: string;
  inventory_value: string;
}

export interface WastageSummary {
  product_id: string;
  product_name: string;
  unit: string;
  expired_quantity: string;
  damaged_quantity: string;
  total_loss_cost: string;
}

export interface DashboardReport {
  today_revenue: string;
  new_orders: number;
  revenue_last_7_days: DailyRevenueSummary[];
  low_stock_alerts: Array<{
    product_id: string;
    product_name: string;
    available_quantity: string;
    unit: string;
  }>;
  expiring_lots: Array<{
    lot_id: string;
    lot_code: string;
    product_name: string;
    expiry_date: string;
    remaining_quantity: string;
    unit: string;
  }>;
}

export interface RevenueReport {
  total_orders: number;
  pos_orders: number;
  online_orders: number;
  gross_revenue: string;
  net_revenue: string;
  daily: DailyRevenueSummary[];
}

export interface TopProductsReport {
  items: ProductSalesSummary[];
  total: number;
}

export interface InventoryReport {
  snapshot_date: string;
  total_remaining: string;
  total_reserved: string;
  expiring_soon_qty: string;
  inventory_value: string;
  items: InventorySnapshot[];
}

export interface WastageReport {
  total_loss_cost: string;
  items: WastageSummary[];
}

@Injectable({
  providedIn: 'root'
})
export class ReportService {
  private readonly apiUrl = `${environment.apiBaseUrl}/reports`;

  constructor(private http: HttpClient) {}

  getDashboard(): Observable<DashboardReport> {
    return this.http.get<DashboardReport>(`${this.apiUrl}/dashboard`);
  }

  getRevenue(filters: ReportDateFilter): Observable<RevenueReport> {
    return this.http.get<RevenueReport>(`${this.apiUrl}/revenue`, {
      params: this.createDateParams(filters)
    });
  }

  getTopProducts(filters: ReportDateFilter): Observable<TopProductsReport> {
    return this.http.get<TopProductsReport>(`${this.apiUrl}/top-products`, {
      params: this.createDateParams(filters)
    });
  }

  getInventorySummary(): Observable<InventoryReport> {
    return this.http.get<InventoryReport>(`${this.apiUrl}/inventory-summary`);
  }

  getWastage(filters: ReportDateFilter): Observable<WastageReport> {
    return this.http.get<WastageReport>(`${this.apiUrl}/wastage`, {
      params: this.createDateParams(filters)
    });
  }

  private createDateParams(filters: ReportDateFilter): HttpParams {
    let params = new HttpParams();
    if (filters.from_date) {
      params = params.set('from_date', filters.from_date);
    }
    if (filters.to_date) {
      params = params.set('to_date', filters.to_date);
    }
    return params;
  }
}
