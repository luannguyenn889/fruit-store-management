/**
 * Module: features/landing/landing.component.ts
 * Nhiệm vụ: Trang Landing Page giới thiệu thương hiệu trái cây tươi Fresh Orchard
 *           tại đường dẫn gốc `/` hướng đến khách hàng:
 *           - Hero giới thiệu giá trị cốt lõi & cam kết nguồn gốc.
 *           - Hiển thị 4 sản phẩm nổi bật đang mở bán từ `CatalogService`.
 *           - Trình bày 6 cam kết chất lượng, quy trình giữ tươi 4 bước
 *             và cẩm nang bộ sưu tập trái cây tương tác.
 */

import { Component, OnInit, computed, signal } from '@angular/core';
import { CommonModule } from '@angular/common';
import { RouterLink } from '@angular/router';
import { forkJoin, of } from 'rxjs';
import { catchError } from 'rxjs/operators';
import { StorefrontLayoutComponent } from '../../core/layout/storefront-layout/storefront-layout.component';
import { CatalogService, Product } from '../../core/services/catalog.service';
import { InventoryService } from '../../core/services/inventory.service';
import { ChatContextService } from '../../core/services/chat-context.service';
import { AuthService } from '../../core/services/auth.service';

export interface FruitCollectionInfo {
  id: string;
  name: string;
  tag: string;
  originNote: string;
  badgeLabel: string;
  summary: string;
  highlights: string[];
  shopQuery?: string;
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
  stockByProductId = signal<Record<string, number>>({});
  hasStockData = signal(false);
  isLoadingProducts = signal(true);
  productsError = signal(false);
  failedImageIds = signal<Record<string, boolean>>({});
  selectedCollectionId = signal<string>('tropical');

  isLoggedIn = computed(() => this.authService.isLoggedIn());
  isInternalUser = computed(() =>
    this.authService.hasRole('ADMIN', 'MANAGER', 'STAFF', 'WAREHOUSE')
  );

  readonly fruitCollections: FruitCollectionInfo[] = [
    {
      id: 'tropical',
      name: 'Đặc sản Vườn Việt',
      tag: '3 miền',
      originNote: 'Thu hoạch đúng vụ tại Đà Lạt, Bến Tre, Đồng Tháp, Lục Ngạn',
      badgeLabel: 'Tươi mới mỗi ngày',
      summary:
        'Tuyển chọn những thức quả đặc sản trứ danh như xoài cát Hòa Lộc, bưởi da xanh Bến Tre, sầu riêng Ri6 hay dâu tây Đà Lạt. Quả được hái khi đạt độ chín tự nhiên để giữ trọn vị ngọt thanh và hương thơm đặc trưng.',
      highlights: ['Thu hoạch đúng độ chín', 'Hỗ trợ nông sản Việt', 'Giá tốt theo mùa'],
      shopQuery: 'Việt'
    },
    {
      id: 'imported',
      name: 'Nhập khẩu Tuyển chọn',
      tag: 'Chính ngạch',
      originNote: 'Mỹ, Úc, New Zealand, Hàn Quốc, Nam Phi',
      badgeLabel: 'Chuỗi lạnh 2–8°C',
      summary:
        'Táo Envy giòn ngọt, cherry đỏ mọng, nho mẫu đơn Hàn Quốc hay kiwi vàng Zespri được nhập khẩu chính ngạch và bảo quản xuyên suốt trong nhiệt độ tiêu chuẩn để giữ nguyên độ giòn và hàm lượng dinh dưỡng.',
      highlights: ['Đầy đủ tem xuất xứ', 'Giòn ngọt đồng đều', 'Bảo quản mát 2–8°C'],
      shopQuery: 'Táo'
    },
    {
      id: 'gifts',
      name: 'Hộp quà Biếu tặng',
      tag: 'Trang trọng',
      originNote: 'Phối quả theo nhu cầu · Thăm hỏi, lễ Tết, tri ân',
      badgeLabel: 'Đóng gói tinh tế',
      summary:
        'Những set hộp quà trái cây cao cấp kết hợp hài hòa giữa trái cây nhập khẩu và đặc sản Việt Nam. Phù hợp làm quà tặng đối tác, người thân hoặc thăm hỏi sức khỏe với hình thức lịch sự, chỉn chu.',
      highlights: ['Phối quả theo ngân sách', 'Đóng gói chống dập', 'Tặng kèm thiệp chúc'],
      shopQuery: 'hộp'
    },
    {
      id: 'wellness',
      name: 'Sống khỏe & Eat Clean',
      tag: 'Giàu vitamin',
      originNote: 'Thực đơn gia đình, mẹ bầu & người tập luyện',
      badgeLabel: 'Giàu dưỡng chất',
      summary:
        'Việt quất, bơ sáp 034, cam vàng Navel, chanh dây tím hay thanh long ruột đỏ — nguồn vitamin C, chất xơ và chất chống oxy hóa tự nhiên giúp bổ sung năng lượng lành mạnh mỗi ngày.',
      highlights: ['Ngọt thanh tự nhiên', 'Giàu chất xơ & Vitamin', 'Dễ chế biến sinh tố'],
      shopQuery: 'Dâu'
    },
    {
      id: 'assistant',
      name: 'Tư vấn cùng Trợ lý AI',
      tag: '24/7',
      originNote: 'Nhắn tin hoặc gửi ảnh trái cây ngay tại góc màn hình',
      badgeLabel: 'Hỗ trợ tức thì',
      summary:
        'Bạn chưa biết chọn loại quả nào hợp khẩu vị, muốn xem giá bán hôm nay hay cách bảo quản tại nhà? Hãy mở khung chat Trợ lý AI ở góc phải dưới để được gợi ý nhanh chóng và chính xác.',
      highlights: ['Tra cứu giá & hàng sẵn có', 'Nhận diện ảnh trái cây', 'Mẹo chọn & bảo quản']
    }
  ];

  selectedCollection = computed(
    () =>
      this.fruitCollections.find(c => c.id === this.selectedCollectionId()) ??
      this.fruitCollections[0]
  );

  constructor(
    private catalogService: CatalogService,
    private inventoryService: InventoryService,
    private chatContext: ChatContextService,
    private authService: AuthService
  ) {}

  ngOnInit(): void {
    this.loadFeaturedProducts();
  }

  retryLoadProducts(): void {
    this.loadFeaturedProducts();
  }

  private loadFeaturedProducts(): void {
    this.isLoadingProducts.set(true);
    this.productsError.set(false);
    forkJoin({
      catalog: this.catalogService.getProducts({ page: 1, size: 12, status: 'ACTIVE' }),
      stock: this.inventoryService.getPublicStockSummary().pipe(catchError(() => of(null)))
    }).subscribe({
      next: ({ catalog, stock }) => {
        const stockMap: Record<string, number> = {};
        if (stock?.products) {
          for (const row of stock.products) {
            stockMap[row.product_id] = Number(row.available_quantity) || 0;
          }
          this.hasStockData.set(true);
        } else {
          this.hasStockData.set(false);
        }
        this.stockByProductId.set(stockMap);

        const items = catalog.items || [];
        const score = (p: Product): number => {
          const hasImg = (p.images?.length ?? 0) > 0 ? 2 : 0;
          const inStock = stock?.products ? ((stockMap[p.id] ?? 0) > 0 ? 1 : 0) : 0;
          return hasImg + inStock;
        };
        const sorted = [...items].sort((a, b) => score(b) - score(a));
        this.featuredProducts.set(sorted.slice(0, 4));
        this.isLoadingProducts.set(false);
      },
      error: () => {
        this.productsError.set(true);
        this.isLoadingProducts.set(false);
      }
    });
  }

  getStockBadge(productId: string): { label: string; cssClass: string } | null {
    if (!this.hasStockData()) {
      return null;
    }
    const qty = this.stockByProductId()[productId] ?? 0;
    if (qty <= 0) {
      return { label: 'Hết hàng', cssClass: 'stock-out' };
    }
    if (qty <= 10) {
      return { label: 'Sắp hết', cssClass: 'stock-low' };
    }
    return { label: 'Còn hàng', cssClass: 'stock-ok' };
  }

  openAssistant(): void {
    this.chatContext.requestOpenChat();
  }

  selectCollection(id: string): void {
    this.selectedCollectionId.set(id);
  }

  onCollectionTabKeydown(event: KeyboardEvent, index: number): void {
    const total = this.fruitCollections.length;
    let nextIndex: number | null = null;
    if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
      nextIndex = (index + 1) % total;
    } else if (event.key === 'ArrowUp' || event.key === 'ArrowLeft') {
      nextIndex = (index - 1 + total) % total;
    } else if (event.key === 'Home') {
      nextIndex = 0;
    } else if (event.key === 'End') {
      nextIndex = total - 1;
    }
    if (nextIndex === null) {
      return;
    }
    event.preventDefault();
    const target = this.fruitCollections[nextIndex];
    this.selectedCollectionId.set(target.id);
    setTimeout(() => {
      const btn = document.getElementById(`col-tab-${target.id}`);
      btn?.focus();
    }, 0);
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
