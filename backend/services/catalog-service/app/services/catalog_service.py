"""
Module: app.services.catalog_service
Nhiệm vụ: Xử lý toàn bộ logic nghiệp vụ của Catalog Service (FR-B01..B06, FR-B08, BR-07):
          - Chuẩn hóa đường dẫn thân thiện SEO (`slugify_vietnamese`).
          - Quản lý danh mục trái cây (`Category`): chặn xóa nếu danh mục đang chứa sản phẩm
            với mã lỗi `409 CATEGORY_HAS_PRODUCTS`.
          - Quản lý sản phẩm (`Product`): kiểm tra SKU duy nhất (`409 SKU_ALREADY_EXISTS`),
            tự động ghi bản ghi `PriceHistory` đầu tiên khi tạo sản phẩm mới, cập nhật thông tin
            (không cho đổi giá qua `PATCH`), và ngừng kinh doanh (`POST /deactivate`).
          - Đổi giá nguyên tử (`update_product_price`): sử dụng `SELECT ... FOR UPDATE`, chặn đổi giá
            trùng (`409 PRICE_UNCHANGED`), ghi `PriceHistory` kèm `changed_by_user_id` và `reason`
            trong cùng một transaction duy nhất.
"""

from datetime import datetime, timezone
import math
from pathlib import Path
import re
import unicodedata
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional
from uuid import UUID, uuid4

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import Actor
from app.core.exceptions import AppError
from app.models.catalog import Category, PriceHistory, Product, ProductImage
from app.repositories.category_repository import CategoryRepository
from app.repositories.product_repository import ProductRepository
from app.schemas.catalog import (
    CategoryCreate,
    CategoryUpdate,
    PaginatedProductsResponse,
    PriceUpdateRequest,
    ProductCreate,
    ProductResponse,
    ProductSaleRequest,
    ProductUpdate,
)


def slugify_vietnamese(text: str) -> str:
    """Chuyển đổi chuỗi tiếng Việt có dấu thành slug URL chuẩn (ví dụ `'Xoài cát Hòa Lộc'` -> `'xoai-cat-hoa-loc'`)."""
    text = text.strip().lower()
    text = text.replace("đ", "d").replace("Đ", "d")
    normalized = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(c for c in normalized if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_text).strip("-")
    return slug or "san-pham"


def quantize_money(value: Decimal) -> Decimal:
    """Chuẩn hóa số tiền Decimal về đúng 2 chữ số thập phân (`NUMERIC(14, 2)`)."""
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_sale_state(
    product: Product, now: Optional[datetime] = None
) -> tuple[bool, Decimal]:
    """Trả về `(is_on_sale, effective_price)` tại thời điểm `now` (UTC)."""
    ref = _as_utc(now) or datetime.now(timezone.utc)
    starts_at = _as_utc(product.sale_starts_at)
    ends_at = _as_utc(product.sale_ends_at)
    base_price = quantize_money(product.price)
    if (
        product.sale_price is not None
        and starts_at is not None
        and ends_at is not None
        and starts_at <= ref < ends_at
        and quantize_money(product.sale_price) < base_price
    ):
        return True, quantize_money(product.sale_price)
    return False, base_price


def to_product_response(product: Product) -> ProductResponse:
    """Chuyển đổi ORM `Product` sang DTO `ProductResponse` kèm `category_name` và giá sale hiệu lực."""
    resp = ProductResponse.model_validate(product)
    if product.category:
        resp.category_name = product.category.name
    is_on_sale, effective_price = compute_sale_state(product)
    resp.is_on_sale = is_on_sale
    resp.effective_price = effective_price
    return resp


# =============================================================================
# 1. NGHIỆP VỤ DANH MỤC (CATEGORY SERVICE - FR-B03)
# =============================================================================
async def list_categories(
    session: AsyncSession, is_active: Optional[bool] = None
) -> List[Category]:
    """Lấy danh sách danh mục trái cây."""
    repo = CategoryRepository(session)
    return await repo.list_categories(is_active=is_active)


async def create_category(
    session: AsyncSession, payload: CategoryCreate
) -> Category:
    """Tạo danh mục sản phẩm mới, đảm bảo `slug` không bị trùng."""
    repo = CategoryRepository(session)
    slug = (
        slugify_vietnamese(payload.slug)
        if payload.slug
        else slugify_vietnamese(payload.name)
    )

    existing = await repo.get_by_slug(slug)
    if existing:
        raise AppError(
            status_code=409,
            code="CATEGORY_SLUG_EXISTS",
            message=f"Danh mục với đường dẫn định danh '{slug}' đã tồn tại.",
            details={"slug": slug},
        )

    category = Category(
        name=payload.name.strip(),
        slug=slug,
        description=payload.description,
        is_active=payload.is_active,
    )
    await repo.create(category)
    await session.commit()
    await session.refresh(category)
    return category


async def update_category(
    session: AsyncSession, category_id: UUID, payload: CategoryUpdate
) -> Category:
    """Cập nhật thông tin danh mục sản phẩm."""
    repo = CategoryRepository(session)
    category = await repo.get_by_id(category_id)
    if not category:
        raise AppError(
            status_code=404,
            code="CATEGORY_NOT_FOUND",
            message="Không tìm thấy danh mục sản phẩm.",
        )

    update_data = payload.model_dump(exclude_unset=True)
    if "slug" in update_data and update_data["slug"]:
        new_slug = slugify_vietnamese(update_data["slug"])
        if new_slug != category.slug:
            conflict = await repo.get_by_slug(new_slug)
            if conflict and conflict.id != category.id:
                raise AppError(
                    status_code=409,
                    code="CATEGORY_SLUG_EXISTS",
                    message=f"Đường dẫn danh mục '{new_slug}' đã được sử dụng.",
                )
            category.slug = new_slug
        update_data.pop("slug", None)

    if "name" in update_data and update_data["name"]:
        category.name = update_data.pop("name").strip()

    for field, value in update_data.items():
        setattr(category, field, value)

    await session.commit()
    await session.refresh(category)
    return category


async def delete_category(session: AsyncSession, category_id: UUID) -> None:
    """
    Xóa danh mục sản phẩm (FR-B03).
    Nếu danh mục vẫn còn sản phẩm trực thuộc, chặn xóa và trả về `409 CATEGORY_HAS_PRODUCTS`.
    """
    repo = CategoryRepository(session)
    category = await repo.get_by_id(category_id)
    if not category:
        raise AppError(
            status_code=404,
            code="CATEGORY_NOT_FOUND",
            message="Không tìm thấy danh mục sản phẩm cần xóa.",
        )

    product_count = await repo.count_products(category_id)
    if product_count > 0:
        raise AppError(
            status_code=409,
            code="CATEGORY_HAS_PRODUCTS",
            message=f"Không thể xóa danh mục '{category.name}' vì đang có {product_count} sản phẩm thuộc danh mục này.",
            details={"category_id": str(category_id), "product_count": product_count},
        )

    await repo.delete(category)
    await session.commit()


# =============================================================================
# 2. NGHIỆP VỤ SẢN PHẨM & ĐƠN GIÁ (PRODUCT & PRICE HISTORY SERVICE)
# =============================================================================
async def list_products(
    session: AsyncSession,
    page: int = 1,
    size: int = 20,
    q: Optional[str] = None,
    category_id: Optional[UUID] = None,
    min_price: Optional[Decimal] = None,
    max_price: Optional[Decimal] = None,
    sort_by: Optional[str] = None,
    status: Optional[str] = None,
    on_sale: Optional[bool] = None,
) -> PaginatedProductsResponse:
    """Tìm kiếm, lọc và phân trang danh sách sản phẩm (FR-B01)."""
    repo = ProductRepository(session)
    items, total = await repo.list_products(
        page=page,
        size=size,
        q=q,
        category_id=category_id,
        min_price=min_price,
        max_price=max_price,
        sort_by=sort_by,
        status=status,
        on_sale=on_sale,
    )
    pages = math.ceil(total / size) if total > 0 else 1
    return PaginatedProductsResponse(
        items=[to_product_response(p) for p in items],
        total=total,
        page=page,
        size=size,
        pages=pages,
    )


async def get_product_detail(
    session: AsyncSession, product_id: UUID
) -> ProductResponse:
    """Lấy thông tin chi tiết một sản phẩm theo ID (FR-B02)."""
    repo = ProductRepository(session)
    product = await repo.get_by_id(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm yêu cầu.",
        )
    return to_product_response(product)


async def create_product(
    session: AsyncSession, payload: ProductCreate, actor: Actor
) -> ProductResponse:
    """
    Tạo mới sản phẩm trái cây (FR-B04, FR-B08) và ghi nhận ngay bản ghi lịch sử giá khởi tạo
    (`old_price = new_price = giá ban đầu`) trong cùng một giao dịch.
    """
    cat_repo = CategoryRepository(session)
    prod_repo = ProductRepository(session)

    category = await cat_repo.get_by_id(payload.category_id)
    if not category:
        raise AppError(
            status_code=404,
            code="CATEGORY_NOT_FOUND",
            message="Danh mục sản phẩm được chọn không tồn tại.",
            details={"category_id": str(payload.category_id)},
        )

    clean_sku = payload.sku.strip().upper()
    existing_sku = await prod_repo.get_by_sku(clean_sku)
    if existing_sku:
        raise AppError(
            status_code=409,
            code="SKU_ALREADY_EXISTS",
            message=f"Mã SKU '{clean_sku}' đã tồn tại trong hệ thống. Vui lòng chọn mã SKU khác.",
            details={"sku": clean_sku},
        )

    base_slug = (
        slugify_vietnamese(payload.slug)
        if payload.slug
        else slugify_vietnamese(f"{payload.name}-{clean_sku}")
    )
    existing_slug = await prod_repo.get_by_slug(base_slug)
    if existing_slug:
        raise AppError(
            status_code=409,
            code="PRODUCT_SLUG_EXISTS",
            message=f"Đường dẫn định danh sản phẩm '{base_slug}' đã tồn tại.",
            details={"slug": base_slug},
        )

    initial_price = quantize_money(payload.price)

    product = Product(
        category_id=payload.category_id,
        sku=clean_sku,
        name=payload.name.strip(),
        slug=base_slug,
        unit=payload.unit,
        price=initial_price,
        origin=payload.origin.strip() if payload.origin else None,
        default_shelf_life_days=payload.default_shelf_life_days,
        storage_condition=payload.storage_condition,
        description=payload.description,
        status=payload.status,
    )
    await prod_repo.create_product(product)

    # Ghi luôn bản ghi lịch sử giá đầu tiên khi khởi tạo sản phẩm
    initial_history = PriceHistory(
        product_id=product.id,
        old_price=initial_price,
        new_price=initial_price,
        changed_by_user_id=actor.id,
        reason="Giá khởi tạo khi thêm sản phẩm mới",
    )
    await prod_repo.add_price_history(initial_history)

    await session.commit()
    created = await prod_repo.get_by_id(product.id)
    return to_product_response(created)  # type: ignore[arg-type]


async def update_product(
    session: AsyncSession, product_id: UUID, payload: ProductUpdate
) -> ProductResponse:
    """
    Cập nhật thông tin mô tả, xuất xứ, đơn vị tính, hạn sử dụng gợi ý và điều kiện bảo quản (FR-B04, FR-B08).
    Không cho phép đổi giá tại đây.
    """
    cat_repo = CategoryRepository(session)
    prod_repo = ProductRepository(session)

    product = await prod_repo.get_by_id(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm cần cập nhật.",
        )

    update_data = payload.model_dump(exclude_unset=True)

    if "category_id" in update_data and update_data["category_id"] is not None:
        category = await cat_repo.get_by_id(update_data["category_id"])
        if not category:
            raise AppError(
                status_code=404,
                code="CATEGORY_NOT_FOUND",
                message="Danh mục sản phẩm mới không tồn tại.",
            )

    if "slug" in update_data and update_data["slug"]:
        new_slug = slugify_vietnamese(update_data["slug"])
        if new_slug != product.slug:
            conflict = await prod_repo.get_by_slug(new_slug)
            if conflict and conflict.id != product.id:
                raise AppError(
                    status_code=409,
                    code="PRODUCT_SLUG_EXISTS",
                    message=f"Đường dẫn định danh '{new_slug}' đã được sử dụng.",
                )
            product.slug = new_slug
        update_data.pop("slug", None)

    if "name" in update_data and update_data["name"]:
        product.name = update_data.pop("name").strip()

    for field, value in update_data.items():
        setattr(product, field, value)

    await session.commit()
    updated = await prod_repo.get_by_id(product.id)
    return to_product_response(updated)  # type: ignore[arg-type]


async def deactivate_product(
    session: AsyncSession, product_id: UUID
) -> ProductResponse:
    """
    Ngừng kinh doanh sản phẩm (`status = 'INACTIVE'`) thay vì xóa cứng (FR-B05),
    giúp bảo toàn dữ liệu tham chiếu lịch sử cho Kho và Đơn hàng.
    """
    prod_repo = ProductRepository(session)
    product = await prod_repo.get_by_id(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm cần ngừng kinh doanh.",
        )

    product.status = "INACTIVE"
    await session.commit()
    updated = await prod_repo.get_by_id(product.id)
    return to_product_response(updated)  # type: ignore[arg-type]


async def set_product_sale(
    session: AsyncSession,
    product_id: UUID,
    payload: ProductSaleRequest,
    actor: Actor,
) -> ProductResponse:
    """Thiết lập giá khuyến mãi có thời hạn (`EXPIRY_MARKDOWN`, `FLASH_SALE`, `MANUAL`)."""
    prod_repo = ProductRepository(session)
    product = await prod_repo.get_for_update(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm cần áp dụng khuyến mãi.",
        )

    base_price = quantize_money(product.price)
    if payload.sale_price is not None:
        sale_price = quantize_money(payload.sale_price)
    elif payload.discount_percent is not None:
        factor = (Decimal("100") - Decimal(payload.discount_percent)) / Decimal("100")
        sale_price = quantize_money(base_price * factor)
    else:
        raise AppError(
            status_code=422,
            code="SALE_PRICE_REQUIRED",
            message="Cần cung cấp sale_price hoặc discount_percent.",
        )

    if sale_price < Decimal("0.00") or sale_price >= base_price:
        raise AppError(
            status_code=422,
            code="INVALID_SALE_PRICE",
            message="Giá khuyến mãi phải >= 0 và nhỏ hơn giá gốc hiện hành.",
            details={"price": f"{base_price:.2f}", "sale_price": f"{sale_price:.2f}"},
        )

    now = datetime.now(timezone.utc)
    starts_at = _as_utc(payload.starts_at) or now
    ends_at = _as_utc(payload.ends_at)
    assert ends_at is not None
    if ends_at <= starts_at:
        raise AppError(
            status_code=422,
            code="INVALID_SALE_WINDOW",
            message="Thời gian kết thúc sale phải sau thời gian bắt đầu.",
        )

    product.sale_price = sale_price
    product.sale_starts_at = starts_at
    product.sale_ends_at = ends_at
    product.sale_type = payload.sale_type
    product.sale_reason = (payload.reason or "").strip() or None

    reason_text = product.sale_reason or f"Áp dụng {payload.sale_type}"
    await prod_repo.add_price_history(
        PriceHistory(
            product_id=product.id,
            old_price=base_price,
            new_price=sale_price,
            changed_by_user_id=actor.id,
            reason=f"[{payload.sale_type}] {reason_text}",
        )
    )
    await session.commit()
    updated = await prod_repo.get_by_id(product.id)
    return to_product_response(updated)  # type: ignore[arg-type]


async def clear_product_sale(
    session: AsyncSession,
    product_id: UUID,
    actor: Actor,
) -> ProductResponse:
    """Kết thúc sớm hoặc gỡ bỏ khuyến mãi trên sản phẩm."""
    prod_repo = ProductRepository(session)
    product = await prod_repo.get_for_update(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm.",
        )

    was_on_sale, prev_effective = compute_sale_state(product)
    prev_type = product.sale_type
    product.sale_price = None
    product.sale_starts_at = None
    product.sale_ends_at = None
    product.sale_type = None
    product.sale_reason = None

    if was_on_sale:
        await prod_repo.add_price_history(
            PriceHistory(
                product_id=product.id,
                old_price=prev_effective,
                new_price=quantize_money(product.price),
                changed_by_user_id=actor.id,
                reason=f"Kết thúc khuyến mãi ({prev_type or 'SALE'})",
            )
        )
    await session.commit()
    updated = await prod_repo.get_by_id(product.id)
    return to_product_response(updated)  # type: ignore[arg-type]


async def update_product_price(
    session: AsyncSession,
    product_id: UUID,
    payload: PriceUpdateRequest,
    actor: Actor,
) -> ProductResponse:
    """
    Cập nhật đơn giá bán và ghi nhận lịch sử `PriceHistory` nguyên tử (FR-B06, BR-07):
    - Khóa dòng sản phẩm bằng `SELECT ... FOR UPDATE` (`get_for_update`).
    - Nếu giá mới bằng giá hiện hành -> trả lỗi `409 PRICE_UNCHANGED`.
    - Ghi 1 dòng `PriceHistory` (`old_price`, `new_price`, `changed_by_user_id`, `reason`).
    - Cập nhật `product.price = new_price` trong cùng một transaction duy nhất.
    """
    prod_repo = ProductRepository(session)
    new_price = quantize_money(payload.new_price)

    product = await prod_repo.get_for_update(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm cần điều chỉnh giá.",
        )

    current_price = quantize_money(product.price)
    if current_price == new_price:
        raise AppError(
            status_code=409,
            code="PRICE_UNCHANGED",
            message="Đơn giá mới trùng với đơn giá hiện tại của sản phẩm.",
            details={
                "current_price": f"{current_price:.2f}",
                "new_price": f"{new_price:.2f}",
            },
        )

    history = PriceHistory(
        product_id=product.id,
        old_price=current_price,
        new_price=new_price,
        changed_by_user_id=actor.id,
        reason=(
            payload.reason.strip()
            if payload.reason and payload.reason.strip()
            else "Điều chỉnh giá bán"
        ),
    )
    await prod_repo.add_price_history(history)
    product.price = new_price

    await session.commit()
    updated = await prod_repo.get_by_id(product.id)
    return to_product_response(updated)  # type: ignore[arg-type]


async def get_product_price_history(
    session: AsyncSession, product_id: UUID
) -> List[PriceHistory]:
    """Lấy danh sách lịch sử thay đổi giá bán của sản phẩm (FR-B06)."""
    prod_repo = ProductRepository(session)
    product = await prod_repo.get_by_id(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm cần tra cứu lịch sử giá.",
        )
    return await prod_repo.list_price_history(product_id)


# =============================================================================
# 3. QUẢN LÝ HÌNH ẢNH SẢN PHẨM NGOÀI DATABASE (FR-B07, NFR-K04)
# =============================================================================
ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
ALLOWED_IMAGE_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}
MEDIA_URL_PREFIX = "/api/v1/catalog/media/products/"


def _get_storage_dir() -> Path:
    """Trả về đường dẫn tuyệt đối thư mục lưu ảnh sản phẩm (tự tạo nếu chưa có)."""
    storage_path = Path(settings.PRODUCT_STORAGE_DIR)
    if not storage_path.is_absolute():
        service_root = Path(__file__).resolve().parents[2]
        storage_path = (service_root / storage_path).resolve()
    storage_path.mkdir(parents=True, exist_ok=True)
    return storage_path


def _detect_image_extension(data: bytes) -> Optional[str]:
    """Nhận diện định dạng ảnh thực tế qua magic bytes để chống giả mạo đuôi ảnh."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _remove_local_media_file(image_url: str) -> None:
    """Xóa file ảnh vật lý cũ nếu URL thuộc thư mục media nội bộ."""
    if not image_url.startswith(MEDIA_URL_PREFIX):
        return
    filename = Path(image_url.removeprefix(MEDIA_URL_PREFIX)).name
    if not filename:
        return
    target = (_get_storage_dir() / filename).resolve()
    if target.parent == _get_storage_dir() and target.is_file():
        target.unlink(missing_ok=True)


async def upload_product_image(
    session: AsyncSession, product_id: UUID, file: UploadFile
) -> ProductResponse:
    """
    Upload hoặc thay thế ảnh đại diện chính của sản phẩm (FR-B07):
    - Chấp nhận `.webp`, `.jpg`, `.jpeg`, `.png` (<= 5 MB), kiểm tra MIME và magic bytes.
    - Lưu file vật lý ngoài DB (`storage/products/<uuid><ext>`), chỉ lưu `image_url` trong `product_images`.
    """
    prod_repo = ProductRepository(session)
    product = await prod_repo.get_by_id(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm để tải ảnh lên.",
        )

    raw_name = file.filename or ""
    ext = Path(raw_name).suffix.lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise AppError(
            status_code=422,
            code="INVALID_IMAGE_EXTENSION",
            message="Chỉ chấp nhận ảnh định dạng .webp, .jpg, .jpeg hoặc .png.",
        )

    content_type = (file.content_type or "").lower().strip()
    if (
        content_type
        and content_type != "application/octet-stream"
        and content_type not in ALLOWED_IMAGE_MIME_TYPES
    ):
        raise AppError(
            status_code=422,
            code="INVALID_IMAGE_MIME",
            message="Loại tệp hình ảnh không hợp lệ (chỉ hỗ trợ WEBP, JPG, PNG).",
        )

    content = await file.read()
    if not content:
        raise AppError(
            status_code=422,
            code="EMPTY_IMAGE_FILE",
            message="Tệp hình ảnh bị rỗng.",
        )
    if len(content) > settings.MAX_IMAGE_SIZE_BYTES:
        raise AppError(
            status_code=422,
            code="IMAGE_TOO_LARGE",
            message="Kích thước hình ảnh vượt quá giới hạn 5 MB.",
        )
    detected_ext = _detect_image_extension(content)
    if detected_ext is None:
        raise AppError(
            status_code=422,
            code="INVALID_IMAGE_CONTENT",
            message="Nội dung tệp không đúng định dạng ảnh WEBP/JPG/PNG.",
        )

    existing_images = await prod_repo.list_product_images(product_id)
    for img in existing_images:
        _remove_local_media_file(img.image_url)

    saved_ext = ext if (ext == detected_ext or (ext == ".jpeg" and detected_ext == ".jpg")) else detected_ext
    filename = f"{uuid4().hex}{saved_ext}"
    file_path = _get_storage_dir() / filename
    file_path.write_bytes(content)

    await prod_repo.delete_product_images(product_id)
    await prod_repo.add_product_image(
        ProductImage(
            product_id=product_id,
            image_url=f"{MEDIA_URL_PREFIX}{filename}",
            alt_text=product.name[:200],
            is_primary=True,
            sort_order=0,
        )
    )
    await session.commit()
    session.expire_all()

    updated = await prod_repo.get_by_id(product_id)
    return to_product_response(updated)  # type: ignore[arg-type]


async def delete_product_image(
    session: AsyncSession, product_id: UUID
) -> ProductResponse:
    """Xóa ảnh đại diện của sản phẩm khỏi DB và file vật lý trên ổ đĩa (FR-B07)."""
    prod_repo = ProductRepository(session)
    product = await prod_repo.get_by_id(product_id)
    if not product:
        raise AppError(
            status_code=404,
            code="PRODUCT_NOT_FOUND",
            message="Không tìm thấy sản phẩm cần xóa ảnh.",
        )

    existing_images = await prod_repo.list_product_images(product_id)
    for img in existing_images:
        _remove_local_media_file(img.image_url)

    await prod_repo.delete_product_images(product_id)
    await session.commit()
    session.expire_all()

    updated = await prod_repo.get_by_id(product_id)
    return to_product_response(updated)  # type: ignore[arg-type]


def resolve_product_media_file(filename: str) -> Path:
    """Kiểm tra an toàn tên file (chống path traversal) và trả về đường dẫn file ảnh thật."""
    safe_name = Path(filename).name
    if safe_name != filename or Path(safe_name).suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
        raise AppError(
            status_code=404,
            code="IMAGE_NOT_FOUND",
            message="Không tìm thấy hình ảnh sản phẩm.",
        )
    storage_dir = _get_storage_dir()
    target = (storage_dir / safe_name).resolve()
    if target.parent != storage_dir or not target.is_file():
        raise AppError(
            status_code=404,
            code="IMAGE_NOT_FOUND",
            message="Không tìm thấy hình ảnh sản phẩm.",
        )
    return target

