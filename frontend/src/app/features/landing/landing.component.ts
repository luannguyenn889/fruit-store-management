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
import { StorefrontLayoutComponent } from '../../core/layout/storefront-layout/storefront-layout.component';
import { CatalogService, Product } from '../../core/services/catalog.service';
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
  isLoadingProducts = signal(true);
  failedImageIds = signal<Record<string, boolean>>({});
  selectedCollectionId = signal<string>('tropical');

  isLoggedIn = computed(() => this.authService.isLoggedIn());

  readonly fruitCollections: FruitCollectionInfo[] = [
    {
      id: 'tropical',
      name: 'Đặc sản Vườn Việt',
      tag: '3 miền',
      originNote: 'Thu hoạch đúng vụ tại Đà Lạt, Bến Tre, Đồng Tháp, Lục Ngạn',
      badgeLabel: 'Tươi mới mỗi ngày',
      summary:
        'Tuyển chọn những thức quả đặc sản trứ danh như xoài cát Hòa Lộc, bưởi da xanh Bến Tre, sầu riêng Ri6 hay dâu tây Đà Lạt. Quả được hái khi đạt độ chín tự nhiên để giữ trọn vị ngọt thanh và hương thơm đặc trưng.',
      highlights: ['Thu hoạch đúng độ chín', 'Hỗ trợ nông sản Việt', 'Giá tốt theo mùa']
    },
    {
      id: 'imported',
      name: 'Nhập khẩu Tuyển chọn',
      tag: 'Chính ngạch',
      originNote: 'Mỹ, Úc, New Zealand, Hàn Quốc, Nam Phi',
      badgeLabel: 'Chuỗi lạnh 2–8°C',
      summary:
        'Táo Envy giòn ngọt, cherry đỏ mọng, nho mẫu đơn Hàn Quốc hay kiwi vàng Zespri được nhập khẩu chính ngạch và bảo quản xuyên suốt trong nhiệt độ tiêu chuẩn để giữ nguyên độ giòn và hàm lượng dinh dưỡng.',
      highlights: ['Đầy đủ tem xuất xứ', 'Giòn ngọt đồng đều', 'Bảo quản mát 2–8°C']
    },
    {
      id: 'gifts',
      name: 'Hộp quà Biếu tặng',
      tag: 'Trang trọng',
      originNote: 'Phối quả theo nhu cầu · Thăm hỏi, lễ Tết, tri ân',
      badgeLabel: 'Đóng gói tinh tế',
      summary:
        'Những set hộp quà trái cây cao cấp kết hợp hài hòa giữa trái cây nhập khẩu và đặc sản Việt Nam. Phù hợp làm quà tặng đối tác, người thân hoặc thăm hỏi sức khỏe với hình thức lịch sự, chỉn chu.',
      highlights: ['Phối quả theo ngân sách', 'Đóng gói chống dập', 'Tặng kèm thiệp chúc']
    },
    {
      id: 'wellness',
      name: 'Sống khỏe & Eat Clean',
      tag: 'Giàu vitamin',
      originNote: 'Thực đơn gia đình, mẹ bầu & người tập luyện',
      badgeLabel: 'Giàu dưỡng chất',
      summary:
        'Việt quất, bơ sáp 034, cam vàng Navel, chanh dây tím hay thanh long ruột đỏ — nguồn vitamin C, chất xơ và chất chống oxy hóa tự nhiên giúp bổ sung năng lượng lành mạnh mỗi ngày.',
      highlights: ['Ngọt thanh tự nhiên', 'Giàu chất xơ & Vitamin', 'Dễ chế biến sinh tố']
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

  selectCollection(id: string): void {
    this.selectedCollectionId.set(id);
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
