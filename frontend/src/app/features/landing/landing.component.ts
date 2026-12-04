/**
 * Module: features/landing/landing.component.ts
 * Nhiệm vụ: Trang Landing Page giới thiệu dự án FruitStore Management System (Fresh Orchard)
 *           tại đường dẫn gốc `/` cho khách vãng lai & khách hàng:
 *           - Hero giới thiệu thương hiệu & giá trị cốt lõi.
 *           - Hiển thị 4 sản phẩm nổi bật từ dữ liệu thật `CatalogService`.
 *           - Trình bày quy trình Kho FEFO và sơ đồ tương tác 6 Enterprise Services (SOA).
 */

import { Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { StorefrontLayoutComponent } from '../../core/layout/storefront-layout/storefront-layout.component';
import { CatalogService, Product } from '../../core/services/catalog.service';
import { AuthService } from '../../core/services/auth.service';

export interface SoaNodeInfo {
  id: string;
  name: string;
  port: string;
  db: string;
  status: 'LIVE' | 'NEXT';
  statusLabel: string;
  summary: string;
  highlights: string[];
}

@Component({
  selector: 'app-landing',
  standalone: true,
  imports: [CommonModule, RouterLink, StorefrontLayoutComponent],
  templateUrl: './landing.component.html',
  styleUrls: ['./landing.component.css']
})
export class LandingComponent implements OnInit {
  featuredProducts = signal<Product[]>([]);
  isLoadingProducts = signal(true);
  failedImageIds = signal<Record<string, boolean>>({});
  selectedNodeId = signal<string>('inventory');

  isLoggedIn = computed(() => this.authService.isLoggedIn());

  readonly soaNodes: SoaNodeInfo[] = [
    {
      id: 'gateway',
      name: 'API Gateway',
      port: ':8000',
      db: 'Stateless Proxy',
      status: 'LIVE',
      statusLabel: 'Đang hoạt động',
      summary: 'Điểm tiếp nhận tập trung: xác thực JWT, kiểm soát Rate Limit, CORS và gắn mã truy vết X-Request-ID.',
      highlights: ['JWT Verification', 'Rate Limit Brute-force & Chatbot', 'SSE Streaming Proxy']
    },
    {
      id: 'auth',
      name: 'Auth Service',
      port: ':8001',
      db: 'fruitstore_auth_db',
      status: 'LIVE',
      statusLabel: 'Đang hoạt động',
      summary: 'Quản lý danh tính, Refresh Token băm, phân quyền RBAC 5 vai trò, Audit Log và OTP Gmail.',
      highlights: ['RBAC 5 vai trò', 'Audit Log bất biến', 'OTP 6 chữ số qua Gmail']
    },
    {
      id: 'catalog',
      name: 'Catalog Service',
      port: ':8002',
      db: 'fruitstore_catalog_db',
      status: 'LIVE',
      statusLabel: 'Đang hoạt động',
      summary: 'Quản lý danh mục, SKU, đơn vị tính (kg/hộp/quả), ảnh ngoài DB và lịch sử đổi giá PriceHistory.',
      highlights: ['Ảnh lưu ngoài DB (NFR-K04)', 'Lịch sử giá SELECT FOR UPDATE', 'Chuẩn bảo quản theo loại quả']
    },
    {
      id: 'inventory',
      name: 'Inventory Service',
      port: ':8003',
      db: 'fruitstore_inventory_db',
      status: 'LIVE',
      statusLabel: 'Đang hoạt động',
      summary: 'Quản lý NCC, phiếu nhập kho, lô hàng FEFO, giữ chỗ TTL 15 phút và sổ cái biến động bất biến.',
      highlights: ['Xuất ưu tiên lô cận hạn (FEFO)', 'Chống Over-selling', 'Idempotency-Key & Hao hụt']
    },
    {
      id: 'chatbot',
      name: 'Chatbot AI Service',
      port: ':8007',
      db: 'fruitstore_chatbot_db',
      status: 'LIVE',
      statusLabel: 'Đang hoạt động',
      summary: 'Trợ lý Gemini Function Calling tra cứu giá, tồn kho thật, nhận diện ảnh trái cây và Streaming SSE.',
      highlights: ['Gemini Vision & Tool Use', 'SSE Streaming theo thời gian thực', 'Giới hạn phạm vi & Cooldown']
    },
    {
      id: 'order',
      name: 'Order, Payment & Reporting',
      port: ':8004–8006',
      db: 'order / payment / reporting DB',
      status: 'NEXT',
      statusLabel: 'Lộ trình Sprint 2–3',
      summary: 'Bán hàng quầy POS, đặt đơn Online nhận tại cửa hàng, thanh toán mô phỏng Saga và Read-Model báo cáo.',
      highlights: ['Saga bù trừ phân tán', 'Hóa đơn POS cân lẻ kg', 'Dashboard Read-Model độc lập']
    }
  ];

  selectedNode = computed(
    () => this.soaNodes.find(n => n.id === this.selectedNodeId()) ?? this.soaNodes[3]
  );

  constructor(
    private catalogService: CatalogService,
    private authService: AuthService
  ) {}

  ngOnInit(): void {
    this.loadFeaturedProducts();
  }

  private loadFeaturedProducts(): void {
    this.isLoadingProducts.set(true);
    this.catalogService.getProducts({ page: 1, size: 8, status: 'ACTIVE' }).subscribe({
      next: res => {
        const items = res.items || [];
        const withImages = items.filter(p => (p.images?.length ?? 0) > 0);
        const withoutImages = items.filter(p => (p.images?.length ?? 0) === 0);
        this.featuredProducts.set([...withImages, ...withoutImages].slice(0, 4));
        this.isLoadingProducts.set(false);
      },
      error: () => {
        this.isLoadingProducts.set(false);
      }
    });
  }

  selectSoaNode(id: string): void {
    this.selectedNodeId.set(id);
  }

  getProductImageUrl(product: Product): string | null {
    if (this.failedImageIds()[product.id]) {
      return null;
    }
    const primary = product.images?.find(i => i.is_primary) ?? product.images?.[0];
    return this.catalogService.resolveProductImageUrl(primary?.image_url);
  }

  markImageFailed(productId: string): void {
    this.failedImageIds.update(map => ({ ...map, [productId]: true }));
  }

  formatPrice(price: string): string {
    const num = Number(price);
    return Number.isNaN(num) ? price : `${num.toLocaleString('vi-VN')} ₫`;
  }

  getUnitLabel(unit: string): string {
    const map: Record<string, string> = { kg: 'kg', hop: 'hộp', qua: 'quả' };
    return map[unit] ?? unit;
  }

  getStorageLabel(cond: string): string {
    const map: Record<string, string> = {
      AMBIENT: 'Nhiệt độ phòng',
      COOL_2_8C: 'Bảo quản mát 2–8°C',
      COOL_8_12C: 'Bảo quản mát 8–12°C'
    };
    return map[cond] ?? cond;
  }
}
