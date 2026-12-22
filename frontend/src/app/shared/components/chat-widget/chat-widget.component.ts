/**
 * Module: shared/components/chat-widget/chat-widget.component.ts
 * Nhiệm vụ: Widget Trợ lý AI FruitStore nổi ở góc dưới phải màn hình (AI-Native UI):
 *           - Streaming SSE theo thời gian thực kèm nút Dừng & Thử lại khi lỗi
 *           - Ngữ cảnh trang + product_id đang xem, dán/kéo-thả ảnh (Vision)
 *           - Render Markdown (bao gồm bảng), thẻ sản phẩm 3 trạng thái tồn kho
 *           - Lưu phiên khách trong sessionStorage, khôi phục lịch sử & feedback Hữu ích/Chưa hữu ích
 *           - Chuẩn Accessibility (WCAG 2.2 AA), OnPush & Angular Signals
 */

import {
  ChangeDetectionStrategy,
  Component,
  ElementRef,
  OnDestroy,
  ViewChild,
  computed,
  effect,
  inject,
  signal,
  untracked
} from '@angular/core';
import { CommonModule } from '@angular/common';
import { NavigationEnd, Router } from '@angular/router';
import { Subscription, filter, finalize } from 'rxjs';
import {
  ChatFeedbackValue,
  ChatSessionItem,
  ChatbotService,
  RecommendedProduct
} from '../../../core/services/chatbot.service';
import { ChatContextService } from '../../../core/services/chat-context.service';
import { AuthService } from '../../../core/services/auth.service';
import { ToastService } from '../../../core/services/toast.service';
import { MessageBlock, parseMessageBlocks } from './chat-markdown.util';
import { ChatProductCardComponent } from './chat-product-card.component';
import { ChatHistoryDrawerComponent } from './chat-history-drawer.component';

interface UiChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  blocks: MessageBlock[];
  messageId?: string | null;
  toolsUsed?: string[];
  recommendedProducts?: RecommendedProduct[];
  imagePreview?: string | null;
  timestamp: string;
  copied?: boolean;
  feedback?: 'up' | 'down' | null;
  isError?: boolean;
  isStopped?: boolean;
  errorCode?: string | null;
  recoveryHint?: string | null;
  retryPrompt?: string;
  retryRequestId?: string;
  retryImageBase64?: string | null;
  retryImageMime?: string | null;
}

interface StoredGuestSession {
  sessionId: string;
  guestToken: string;
  messages: Array<{
    id: string;
    role: 'user' | 'assistant';
    content: string;
    messageId?: string | null;
    toolsUsed?: string[];
    recommendedProducts?: RecommendedProduct[];
    timestamp: string;
    feedback?: 'up' | 'down' | null;
  }>;
}

const HIDDEN_ROUTES = ['/login', '/register', '/forgot-password', '/reset-password'];
const GUEST_STORAGE_KEY = 'fruitstore_guest_chat_session';

const TOOL_LABELS: Record<string, string> = {
  list_categories: 'Danh mục trái cây',
  search_products: 'Tra cứu sản phẩm',
  get_product_detail: 'Chi tiết sản phẩm',
  get_price_history: 'Lịch sử giá bán',
  check_stock: 'Kiểm tra tồn kho',
  get_expiring_lots: 'Lô cận hạn',
  get_low_stock_products: 'Cảnh báo tồn thấp',
  list_lots: 'Danh sách lô hàng',
  get_stock_movements: 'Biến động kho'
};

let nextClientMsgSeq = 0;
function createLocalMsgId(): string {
  nextClientMsgSeq += 1;
  return `msg-${Date.now()}-${nextClientMsgSeq}`;
}

function randomHex(length: number): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(length)), byte =>
    byte.toString(16).padStart(2, '0')
  ).join('');
}

@Component({
  selector: 'app-chat-widget',
  standalone: true,
  imports: [
    CommonModule,
    ChatProductCardComponent,
    ChatHistoryDrawerComponent
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  templateUrl: './chat-widget.component.html',
  styleUrls: ['./chat-widget.component.css']
})
export class ChatWidgetComponent implements OnDestroy {
  @ViewChild('messagesContainer') messagesContainer?: ElementRef<HTMLDivElement>;
  @ViewChild('chatInputEl') chatInputEl?: ElementRef<HTMLTextAreaElement>;
  @ViewChild('visionFileInput') visionFileInput?: ElementRef<HTMLInputElement>;
  @ViewChild('chatFabBtn') chatFabBtn?: ElementRef<HTMLButtonElement>;
  @ViewChild('historyToggleBtn') historyToggleBtn?: ElementRef<HTMLButtonElement>;
  @ViewChild(ChatHistoryDrawerComponent) historyDrawer?: ChatHistoryDrawerComponent;

  private readonly chatbotService = inject(ChatbotService);
  private readonly chatContext = inject(ChatContextService);
  private readonly authService = inject(AuthService);
  private readonly toast = inject(ToastService);
  private readonly router = inject(Router);

  readonly isOpen = signal(false);
  readonly isExpanded = signal(false);
  readonly isHidden = signal(false);
  readonly isSending = signal(false);
  readonly streamingStatus = signal('Đang phân tích câu hỏi...');
  readonly hasStreamError = signal(false);
  readonly showHistory = signal(false);
  readonly isLoadingHistory = signal(false);
  readonly isDraggingFile = signal(false);
  readonly isNearBottom = signal(true);
  readonly hasNewBelow = signal(false);
  readonly liveAnnouncement = signal('');
  readonly expandedProductMsgIds = signal<Set<string>>(new Set());

  readonly sessionId = signal<string | null>(null);
  readonly guestToken = signal<string | null>(null);
  readonly sessions = signal<ChatSessionItem[]>([]);
  readonly currentRoute = signal<string>('/');
  readonly inputText = signal<string>('');

  readonly pendingImageBase64 = signal<string | null>(null);
  readonly pendingImageMime = signal<string | null>(null);
  readonly pendingImageName = signal<string>('');

  readonly activeProductId = this.chatContext.activeProductId;
  readonly activeProductName = this.chatContext.activeProductName;

  readonly messages = signal<UiChatMessage[]>([]);
  readonly suggestions = signal<string[]>([]);

  readonly isLoggedIn = computed(() => this.authService.isLoggedIn());
  readonly activeRoleKey = computed<'WAREHOUSE' | 'MANAGER' | 'STAFF' | 'CUSTOMER'>(() => {
    if (this.authService.hasRole('WAREHOUSE')) return 'WAREHOUSE';
    if (this.authService.hasRole('ADMIN', 'MANAGER')) return 'MANAGER';
    if (this.authService.hasRole('STAFF')) return 'STAFF';
    return 'CUSTOMER';
  });

  readonly roleBadgeLabel = computed(() => {
    const role = this.activeRoleKey();
    if (role === 'WAREHOUSE') return 'AI · Kho';
    if (role === 'MANAGER') return 'AI · Quản lý';
    if (role === 'STAFF') return 'AI · POS';
    return 'Trợ lý AI';
  });

  readonly headerStatusText = computed(() => {
    if (this.isSending()) return 'Đang xử lý';
    if (this.hasStreamError()) return 'Gián đoạn';
    return 'Sẵn sàng';
  });

  readonly productActionLabel = computed(() => {
    const role = this.activeRoleKey();
    if (role === 'WAREHOUSE') return 'Xem trong kho';
    if (role === 'MANAGER') return 'Xem trong danh mục';
    return 'Xem tại cửa hàng';
  });

  readonly lastAssistantIndex = computed(() => {
    const list = this.messages();
    for (let i = list.length - 1; i >= 0; i -= 1) {
      if (list[i].role === 'assistant' && !list[i].isError) {
        return i;
      }
    }
    return -1;
  });

  readonly activeStreamingAssistantId = signal<string | null>(null);

  private routerSub: Subscription;
  private activeStreamSub?: Subscription;
  private lastUserId: string | null = null;
  private lastRoleKey: 'WAREHOUSE' | 'MANAGER' | 'STAFF' | 'CUSTOMER';
  private pendingRafId: number | null = null;
  private pendingStreamTargetId: string | null = null;
  private pendingStreamText = '';
  private streamDoneReceived = false;
  private streamStoppedByUser = false;

  constructor() {
    this.updateVisibility(this.router.url);
    this.routerSub = this.router.events
      .pipe(filter((e): e is NavigationEnd => e instanceof NavigationEnd))
      .subscribe(e => this.updateVisibility(e.urlAfterRedirects));

    this.lastUserId = this.authService.currentUser()?.id ?? null;
    this.lastRoleKey = this.activeRoleKey();

    if (!this.tryRestoreGuestSession()) {
      this.messages.set([this.createMessage('assistant', this.getRoleGreeting(this.lastRoleKey))]);
      this.suggestions.set(this.getRoleSuggestions(this.lastRoleKey));
    }

    // Tự động reset hội thoại khi đăng nhập/đăng xuất hoặc chuyển tài khoản (bảo mật POS/Kho dùng chung)
    effect(() => {
      const uid = this.authService.currentUser()?.id ?? null;
      const roleKey = this.activeRoleKey();
      if (uid !== this.lastUserId || roleKey !== this.lastRoleKey) {
        const userChanged = uid !== this.lastUserId;
        this.lastUserId = uid;
        this.lastRoleKey = roleKey;
        untracked(() => {
          if (userChanged) {
            this.clearGuestSessionStorage();
            this.resetConversation(false);
          } else if (!this.sessionId() && this.messages().length <= 1) {
            this.messages.set([this.createMessage('assistant', this.getRoleGreeting(roleKey))]);
            this.suggestions.set(this.getRoleSuggestions(roleKey));
          }
        });
      }
    });

    // Cho phép các trang (ví dụ Landing Page) yêu cầu mở khung chat Trợ lý AI
    effect(() => {
      const seq = this.chatContext.openRequestSeq();
      if (seq > 0) {
        untracked(() => {
          if (!this.isOpen()) {
            this.toggleOpen();
          } else {
            setTimeout(() => this.chatInputEl?.nativeElement.focus(), 60);
          }
        });
      }
    });
  }

  ngOnDestroy(): void {
    this.routerSub.unsubscribe();
    this.activeStreamSub?.unsubscribe();
    if (this.pendingRafId !== null) {
      cancelAnimationFrame(this.pendingRafId);
    }
  }

  private getRoleGreeting(roleKey: 'WAREHOUSE' | 'MANAGER' | 'STAFF' | 'CUSTOMER'): string {
    if (roleKey === 'WAREHOUSE') {
      return 'Xin chào **Nhân viên kho**! Mình là **Trợ lý Kho FruitStore**.\nMình có thể hỗ trợ bạn:\n- Tra cứu các lô hàng sắp hết hạn theo FEFO\n- Cảnh báo mặt hàng tồn kho thấp cần nhập thêm\n- Xem chi tiết lô hàng và nhật ký biến động kho';
    }
    if (roleKey === 'MANAGER') {
      return 'Xin chào **Quản lý**! Mình là **Trợ lý Quản trị FruitStore**.\nMình có thể giúp bạn tổng hợp nhanh:\n- Danh sách lô hàng cận hạn và mặt hàng sắp hết tồn kho\n- Tra cứu giá bán, lịch sử giá và danh mục sản phẩm\n- Kiểm tra tồn kho thực tế và nhật ký biến động kho';
    }
    if (roleKey === 'STAFF') {
      return 'Xin chào **Nhân viên bán hàng**! Mình là **Trợ lý Quầy POS FruitStore**.\nMình giúp bạn tra nhanh:\n- Mã SKU, đơn giá bán và đơn vị tính\n- Kiểm tra tồn kho khả dụng ngay tại quầy\n- Tư vấn bảo quản và nhận diện trái cây qua ảnh';
    }
    return 'Xin chào! Mình là **Trợ lý FruitStore**.\nMình có thể giúp bạn:\n- Tìm trái cây theo danh mục, xuất xứ và xem giá bán\n- Kiểm tra còn hàng hay hết hàng tại cửa hàng\n- Gợi ý cách bảo quản hoặc nhận diện trái cây từ ảnh bạn tải lên';
  }

  private getRoleSuggestions(roleKey: 'WAREHOUSE' | 'MANAGER' | 'STAFF' | 'CUSTOMER'): string[] {
    const route = (this.currentRoute() || '').split('?')[0];
    if (roleKey === 'WAREHOUSE' || route.startsWith('/inventory')) {
      return [
        'Có lô trái cây nào sắp hết hạn trong 3 ngày tới?',
        'Mặt hàng nào đang tồn kho thấp cần nhập thêm?',
        'Xem nhật ký biến động kho gần đây'
      ];
    }
    if (roleKey === 'MANAGER' && route.startsWith('/catalog')) {
      return [
        'Liệt kê các danh mục và sản phẩm đang mở bán',
        'Mặt hàng nào sắp hết tồn kho?',
        'Kiểm tra tồn kho và giá Xoài cát Hòa Lộc'
      ];
    }
    if (roleKey === 'MANAGER') {
      return [
        'Tổng hợp các lô hàng sắp hết hạn?',
        'Mặt hàng nào sắp hết tồn kho?',
        'Liệt kê các danh mục và sản phẩm đang mở bán'
      ];
    }
    if (roleKey === 'STAFF' || route.startsWith('/pos')) {
      return [
        'Xoài cát Hòa Lộc giá và mã SKU là gì?',
        'Kiểm tra tồn kho Dâu tây tại cửa hàng',
        'Cửa hàng đang có những danh mục trái cây nào?'
      ];
    }
    return [
      'Xoài cát Hòa Lộc giá bao nhiêu và còn hàng không?',
      'Cửa hàng đang có những danh mục trái cây nào?',
      'Cách bảo quản dâu tây tươi lâu?'
    ];
  }

  private updateVisibility(url: string): void {
    const path = url.split('?')[0];
    this.currentRoute.set(url);
    this.isHidden.set(HIDDEN_ROUTES.some(r => path.startsWith(r)));
  }

  private nowLabel(iso?: string): string {
    const dt = iso ? new Date(iso) : new Date();
    return dt.toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' });
  }

  private createMessage(
    role: 'user' | 'assistant',
    content: string,
    options?: {
      id?: string;
      messageId?: string | null;
      toolsUsed?: string[];
      recommendedProducts?: RecommendedProduct[];
      imagePreview?: string | null;
      createdAt?: string;
      feedback?: 'up' | 'down' | null;
      isError?: boolean;
      errorCode?: string | null;
      recoveryHint?: string | null;
      retryPrompt?: string;
      retryRequestId?: string;
      retryImageBase64?: string | null;
      retryImageMime?: string | null;
    }
  ): UiChatMessage {
    return {
      id: options?.id ?? createLocalMsgId(),
      role,
      content,
      blocks: parseMessageBlocks(content),
      messageId: options?.messageId ?? null,
      toolsUsed: options?.toolsUsed,
      recommendedProducts: options?.recommendedProducts,
      imagePreview: options?.imagePreview,
      timestamp: this.nowLabel(options?.createdAt),
      feedback: options?.feedback ?? null,
      isError: options?.isError,
      isStopped: false,
      errorCode: options?.errorCode ?? null,
      recoveryHint: options?.recoveryHint ?? null,
      retryPrompt: options?.retryPrompt,
      retryRequestId: options?.retryRequestId,
      retryImageBase64: options?.retryImageBase64,
      retryImageMime: options?.retryImageMime
    };
  }

  private persistGuestSession(): void {
    if (this.isLoggedIn()) {
      return;
    }
    const sid = this.sessionId();
    const gtoken = this.guestToken();
    if (!sid || !gtoken) {
      return;
    }
    try {
      const payload: StoredGuestSession = {
        sessionId: sid,
        guestToken: gtoken,
        messages: this.messages()
          .filter(m => !m.isError)
          .slice(-20)
          .map(m => ({
            id: m.id,
            role: m.role,
            content: m.content,
            messageId: m.messageId ?? null,
            toolsUsed: m.toolsUsed,
            recommendedProducts: m.recommendedProducts,
            timestamp: m.timestamp,
            feedback: m.feedback ?? null
          }))
      };
      sessionStorage.setItem(GUEST_STORAGE_KEY, JSON.stringify(payload));
    } catch {
      // ignore storage quota errors
    }
  }

  private tryRestoreGuestSession(): boolean {
    if (this.isLoggedIn()) {
      return false;
    }
    try {
      const raw = sessionStorage.getItem(GUEST_STORAGE_KEY);
      if (!raw) return false;
      const parsed = JSON.parse(raw) as StoredGuestSession;
      if (!parsed?.sessionId || !parsed?.guestToken || !Array.isArray(parsed.messages)) {
        return false;
      }
      this.sessionId.set(parsed.sessionId);
      this.guestToken.set(parsed.guestToken);
      const restored: UiChatMessage[] = parsed.messages.map(m => ({
        id: m.id || createLocalMsgId(),
        role: m.role === 'user' ? 'user' : 'assistant',
        content: m.content,
        blocks: parseMessageBlocks(m.content),
        messageId: m.messageId ?? null,
        toolsUsed: m.toolsUsed,
        recommendedProducts: m.recommendedProducts,
        timestamp: m.timestamp || this.nowLabel(),
        feedback: m.feedback ?? null
      }));
      if (restored.length === 0) {
        return false;
      }
      this.messages.set(restored);
      this.suggestions.set(this.getRoleSuggestions(this.lastRoleKey));
      return true;
    } catch {
      return false;
    }
  }

  private clearGuestSessionStorage(): void {
    try {
      sessionStorage.removeItem(GUEST_STORAGE_KEY);
    } catch {
      // ignore
    }
  }

  formatToolNames(tools: string[] | undefined): string[] {
    if (!tools || tools.length === 0) {
      return [];
    }
    return Array.from(new Set(tools)).map(t => TOOL_LABELS[t] ?? t);
  }

  resolveProductImage(imageUrl?: string | null): string | null {
    return this.chatbotService.resolveImageUrl(imageUrl);
  }

  openProduct(prod: RecommendedProduct): void {
    const role = this.activeRoleKey();
    if (role === 'WAREHOUSE') {
      this.router.navigate(['/inventory']);
      return;
    }
    if (role === 'MANAGER') {
      this.router.navigate(['/catalog']);
      return;
    }
    this.router.navigate(['/shop'], {
      queryParams: { q: prod.sku || prod.name }
    });
  }

  toggleOpen(): void {
    const next = !this.isOpen();
    this.isOpen.set(next);
    if (next) {
      if (!this.sessionId() && this.messages().length <= 1) {
        this.suggestions.set(this.getRoleSuggestions(this.activeRoleKey()));
      }
      setTimeout(() => this.chatInputEl?.nativeElement.focus(), 60);
      this.scrollToBottom(true);
    } else {
      setTimeout(() => this.chatFabBtn?.nativeElement.focus(), 40);
    }
  }

  getVisibleProducts(msg: UiChatMessage): RecommendedProduct[] {
    const list = msg.recommendedProducts ?? [];
    if (list.length <= 2 || this.isProductsExpanded(msg.id)) {
      return list;
    }
    return list.slice(0, 2);
  }

  isProductsExpanded(msgId: string): boolean {
    return this.expandedProductMsgIds().has(msgId);
  }

  toggleProductsExpanded(msgId: string): void {
    this.expandedProductMsgIds.update(prev => {
      const next = new Set(prev);
      if (next.has(msgId)) {
        next.delete(msgId);
      } else {
        next.add(msgId);
      }
      return next;
    });
  }

  closeFromKeyboard(): void {
    if (!this.isOpen()) return;
    if (this.showHistory()) {
      if (this.historyDrawer?.cancelConfirmIfOpen()) {
        return;
      }
      this.showHistory.set(false);
      setTimeout(() => this.historyToggleBtn?.nativeElement.focus(), 40);
      return;
    }
    this.isOpen.set(false);
    setTimeout(() => this.chatFabBtn?.nativeElement.focus(), 40);
  }

  toggleExpand(): void {
    this.isExpanded.update(v => !v);
  }

  toggleHistory(): void {
    const next = !this.showHistory();
    this.showHistory.set(next);
    if (next && this.isLoggedIn()) {
      this.loadSessions();
    }
  }

  loadSessions(): void {
    this.isLoadingHistory.set(true);
    this.chatbotService.getSessions().subscribe({
      next: list => {
        this.sessions.set(list);
        this.isLoadingHistory.set(false);
      },
      error: () => {
        this.isLoadingHistory.set(false);
        this.toast.error('Không thể tải lịch sử trò chuyện.');
      }
    });
  }

  selectSession(session: ChatSessionItem): void {
    this.isLoadingHistory.set(true);
    this.chatbotService.getSessionMessages(session.id).subscribe({
      next: rows => {
        this.sessionId.set(session.id);
        this.hasStreamError.set(false);
        this.messages.set(
          rows.map(r =>
            this.createMessage(r.role === 'user' ? 'user' : 'assistant', r.content, {
              id: r.id,
              messageId: r.role === 'assistant' ? r.id : null,
              toolsUsed: r.tools_used,
              recommendedProducts: r.recommended_products,
              createdAt: r.created_at,
              feedback: r.feedback ?? null
            })
          )
        );
        this.showHistory.set(false);
        this.isLoadingHistory.set(false);
        this.scrollToBottom(true);
      },
      error: () => {
        this.isLoadingHistory.set(false);
        this.toast.error('Không thể khôi phục nội dung phiên trò chuyện.');
      }
    });
  }

  deleteHistorySession(session: ChatSessionItem): void {
    this.chatbotService.deleteSession(session.id).subscribe({
      next: () => {
        this.sessions.update(list => list.filter(s => s.id !== session.id));
        if (this.sessionId() === session.id) {
          this.resetConversation();
        }
      },
      error: () => this.toast.error('Không thể xóa phiên trò chuyện.')
    });
  }

  resetConversation(clearGuest = true): void {
    this.activeStreamSub?.unsubscribe();
    this.isSending.set(false);
    this.activeStreamingAssistantId.set(null);
    this.hasStreamError.set(false);
    this.sessionId.set(null);
    this.guestToken.set(null);
    if (clearGuest) {
      this.clearGuestSessionStorage();
    }
    this.showHistory.set(false);
    this.clearPendingImage();
    const roleKey = this.activeRoleKey();
    this.messages.set([
      this.createMessage('assistant', this.getRoleGreeting(roleKey))
    ]);
    this.suggestions.set(this.getRoleSuggestions(roleKey));
  }

  clearActiveProductContext(): void {
    this.chatContext.clearActiveProduct();
  }

  triggerImagePicker(): void {
    this.visionFileInput?.nativeElement.click();
  }

  onVisionFileSelected(event: Event): void {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (file) {
      this.attachImageFile(file);
    }
  }

  onComposerPaste(event: ClipboardEvent): void {
    const items = event.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      if (item.kind === 'file' && item.type.startsWith('image/')) {
        const file = item.getAsFile();
        if (file) {
          event.preventDefault();
          this.attachImageFile(file, 'Ảnh dán từ clipboard.png');
          return;
        }
      }
    }
  }

  onDragOver(event: DragEvent): void {
    if (event.dataTransfer?.types.includes('Files')) {
      event.preventDefault();
      this.isDraggingFile.set(true);
    }
  }

  onDragLeave(event: DragEvent): void {
    const current = event.currentTarget as HTMLElement | null;
    const related = event.relatedTarget as Node | null;
    if (!current || !related || !current.contains(related)) {
      this.isDraggingFile.set(false);
    }
  }

  onFileDrop(event: DragEvent): void {
    event.preventDefault();
    this.isDraggingFile.set(false);
    const file = event.dataTransfer?.files?.[0];
    if (file) {
      this.attachImageFile(file);
    }
  }

  private attachImageFile(file: File, fallbackName?: string): void {
    const allowed = new Set(['image/jpeg', 'image/png', 'image/webp']);
    const allowedExt = /\.(jpe?g|png|webp)$/i;
    if (!allowed.has(file.type) && !allowedExt.test(file.name)) {
      this.toast.error('Chỉ hỗ trợ ảnh JPG, PNG hoặc WEBP.');
      return;
    }
    const resolvedMime = allowed.has(file.type)
      ? file.type
      : /\.png$/i.test(file.name)
        ? 'image/png'
        : /\.webp$/i.test(file.name)
          ? 'image/webp'
          : 'image/jpeg';
    if (file.size > 4 * 1024 * 1024) {
      this.toast.error('Ảnh vượt quá giới hạn 4 MB.');
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      this.pendingImageBase64.set(String(reader.result || ''));
      this.pendingImageMime.set(resolvedMime);
      this.pendingImageName.set(file.name || fallbackName || 'image.jpg');
      if (!this.inputText().trim()) {
        this.inputText.set('Đây là trái cây gì, cách bảo quản và cửa hàng có bán không?');
      }
      setTimeout(() => {
        this.resizeComposer();
        this.chatInputEl?.nativeElement.focus();
      }, 20);
    };
    reader.readAsDataURL(file);
  }

  clearPendingImage(): void {
    this.pendingImageBase64.set(null);
    this.pendingImageMime.set(null);
    this.pendingImageName.set('');
  }

  onInputChanged(event: Event): void {
    const el = event.target as HTMLTextAreaElement;
    this.inputText.set(el.value);
    this.resizeComposer();
  }

  onComposerKeydown(event: KeyboardEvent): void {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      this.send();
    }
  }

  private resizeComposer(): void {
    const el = this.chatInputEl?.nativeElement;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 96)}px`;
  }

  copyReply(index: number): void {
    const msg = this.messages()[index];
    if (!msg) {
      return;
    }
    if (!navigator.clipboard) {
      this.toast.error('Trình duyệt không hỗ trợ sao chép tự động.');
      return;
    }
    navigator.clipboard
      .writeText(msg.content)
      .then(() => {
        this.messages.update(list =>
          list.map((m, i) => (i === index ? { ...m, copied: true } : m))
        );
        this.liveAnnouncement.set('Đã sao chép câu trả lời vào bộ nhớ tạm.');
        setTimeout(() => {
          this.messages.update(list =>
            list.map((m, i) => (i === index ? { ...m, copied: false } : m))
          );
        }, 1500);
      })
      .catch(() => {
        this.toast.error('Không thể sao chép nội dung. Vui lòng thử chọn và copy thủ công.');
      });
  }

  toggleFeedback(msg: UiChatMessage, choice: 'up' | 'down'): void {
    if (!msg.messageId) return;
    const nextValue: ChatFeedbackValue = msg.feedback === choice ? 'none' : choice;
    const prevValue = msg.feedback ?? null;
    this.messages.update(list =>
      list.map(m =>
        m.id === msg.id ? { ...m, feedback: nextValue === 'none' ? null : nextValue } : m
      )
    );
    this.chatbotService
      .submitFeedback(msg.messageId, nextValue, this.guestToken())
      .subscribe({
        error: () => {
          this.messages.update(list =>
            list.map(m => (m.id === msg.id ? { ...m, feedback: prevValue } : m))
          );
          this.toast.error('Không thể gửi đánh giá lúc này.');
        }
      });
  }

  regenerateLast(): void {
    if (this.isSending()) return;
    const list = this.messages();
    for (let i = list.length - 1; i >= 0; i -= 1) {
      if (list[i].role === 'user') {
        this.dispatchPrompt(list[i].content, null, null, false);
        return;
      }
    }
  }

  retryErrorMessage(msg: UiChatMessage): void {
    if (this.isSending() || !msg.retryPrompt) return;
    this.messages.update(list => list.filter(m => m.id !== msg.id));
    this.dispatchPrompt(
      msg.retryPrompt,
      msg.retryImageBase64 ?? null,
      msg.retryImageMime ?? null,
      false,
      msg.retryRequestId
    );
  }

  stopGeneration(): void {
    if (!this.isSending()) return;
    this.streamStoppedByUser = true;
    this.activeStreamSub?.unsubscribe();
    this.flushPendingStreamText();
    this.isSending.set(false);
    this.activeStreamingAssistantId.set(null);
  }

  sendQuickPrompt(text: string): void {
    this.inputText.set(text);
    this.send();
  }

  send(): void {
    const trimmed = this.inputText().trim();
    if ((!trimmed && !this.pendingImageBase64()) || this.isSending()) {
      return;
    }

    const question = trimmed || 'Nhận diện loại trái cây trong ảnh giúp tôi.';
    const imgB64 = this.pendingImageBase64();
    const imgMime = this.pendingImageMime();

    this.inputText.set('');
    this.clearPendingImage();
    setTimeout(() => this.resizeComposer(), 0);
    this.showHistory.set(false);

    this.dispatchPrompt(question, imgB64, imgMime, true);
  }

  private dispatchPrompt(
    question: string,
    imgB64: string | null,
    imgMime: string | null,
    appendUserBubble: boolean,
    requestId = randomHex(16)
  ): void {
    if (appendUserBubble) {
      this.messages.update(list => [
        ...list,
        this.createMessage('user', question, { imagePreview: imgB64 })
      ]);
    }

    this.isSending.set(true);
    this.hasStreamError.set(false);
    this.streamingStatus.set('Đang phân tích câu hỏi...');
    this.streamDoneReceived = false;
    this.streamStoppedByUser = false;
    this.activeStreamingAssistantId.set(null);
    this.pendingStreamTargetId = null;
    this.pendingStreamText = '';
    this.scrollToBottom(true);

    let assistantId: string | null = null;
    let accumulated = '';
    const retry = {
      retryPrompt: question,
      retryRequestId: requestId,
      retryImageBase64: imgB64,
      retryImageMime: imgMime
    };
    const markIncomplete = (errorCode: string, message: string, stopped = false): void => {
      const incomplete = {
        isError: !stopped,
        isStopped: stopped,
        errorCode,
        ...retry
      };
      if (assistantId) {
        this.messages.update(list => list.map(item =>
          item.id === assistantId ? { ...item, ...incomplete, recoveryHint: message } : item
        ));
      } else {
        this.messages.update(list => [...list, this.createMessage('assistant', message, incomplete)]);
      }
      this.liveAnnouncement.set(stopped ? 'Đã dừng phản hồi.' : message);
    };
    if (!this.sessionId() && !this.guestToken()) {
      this.guestToken.set(randomHex(32));
    }

    this.activeStreamSub = this.chatbotService
      .sendMessageStream({
        message: question,
        session_id: this.sessionId(),
        client_request_id: requestId,
        guest_token: this.guestToken(),
        current_route: this.currentRoute(),
        product_id: this.activeProductId(),
        image_base64: imgB64,
        image_mime_type: imgMime
      })
      .pipe(
        finalize(() => {
          this.flushPendingStreamText();
          if (!this.streamDoneReceived) {
            const stopped = this.streamStoppedByUser;
            this.hasStreamError.set(!stopped);
            markIncomplete(
              stopped ? 'STREAM_STOPPED' : 'STREAM_INTERRUPTED',
              stopped ? 'Đã dừng phản hồi.' : 'Kết nối phản hồi bị ngắt giữa chừng. Vui lòng thử lại.',
              stopped
            );
          }
          this.isSending.set(false);
          this.activeStreamingAssistantId.set(null);
          this.persistGuestSession();
        })
      )
      .subscribe({
        next: evt => {
          if (evt.type === 'session') {
            this.sessionId.set(evt.session_id);
            this.guestToken.set(evt.guest_token);
            this.persistGuestSession();
            return;
          }
          if (evt.type === 'status') {
            this.streamingStatus.set(evt.message || 'Đang tra cứu dữ liệu...');
            return;
          }
          if (evt.type === 'delta') {
            accumulated += evt.text;
            if (!assistantId) {
              const newMsg = this.createMessage('assistant', accumulated);
              assistantId = newMsg.id;
              this.activeStreamingAssistantId.set(assistantId);
              this.messages.update(list => [...list, newMsg]);
              this.handleAutoScrollAfterUpdate();
            } else {
              this.scheduleStreamTextUpdate(assistantId, accumulated);
            }
            return;
          }
          if (evt.type === 'done') {
            this.streamDoneReceived = true;
            this.flushPendingStreamText();
            this.sessionId.set(evt.session_id);
            if (evt.guest_token) {
              this.guestToken.set(evt.guest_token);
            }
            const errCode = evt.error_code || (
              evt.status === 'stopped' ? 'STREAM_STOPPED' : evt.status === 'failed' ? 'STREAM_FAILED' : null
            );
            if (errCode) {
              this.hasStreamError.set(true);
            }
            const recoveryHint =
              errCode === 'RATE_LIMIT'
                ? 'Hạn mức AI tạm thời đạt giới hạn — hãy đợi vài giây rồi bấm Thử lại.'
                : errCode
                  ? 'Không thể hoàn tất phản hồi từ AI. Bạn có thể thử lại.'
                  : null;
            if (errCode) {
              const isStoppedStatus = errCode === 'STREAM_STOPPED';
              markIncomplete(errCode, recoveryHint ?? 'Không thể hoàn tất phản hồi từ AI.', isStoppedStatus);
            } else if (assistantId) {
              const targetId = assistantId;
              this.messages.update(list =>
                list.map(m =>
                  m.id === targetId
                    ? {
                        ...m,
                        messageId: evt.message_id ?? m.messageId,
                        toolsUsed: evt.tools_used,
                        recommendedProducts: evt.recommended_products
                      }
                    : m
                )
              );
              this.liveAnnouncement.set('Trợ lý AI đã trả lời xong.');
            }
            if (evt.suggestions && evt.suggestions.length > 0) {
              this.suggestions.set(evt.suggestions);
            }
            this.isSending.set(false);
            this.activeStreamingAssistantId.set(null);
            this.persistGuestSession();
            this.handleAutoScrollAfterUpdate();
          }
        },
        error: err => {
          this.streamDoneReceived = true; // handled explicitly here
          this.hasStreamError.set(true);
          const errMsg =
            err?.message ||
            'Không thể kết nối tới Trợ lý AI lúc này. Vui lòng thử lại sau.';
          markIncomplete('STREAM_ERROR', errMsg);
          this.isSending.set(false);
          this.activeStreamingAssistantId.set(null);
          this.handleAutoScrollAfterUpdate();
        }
      });
  }

  private scheduleStreamTextUpdate(targetId: string, fullText: string): void {
    this.pendingStreamTargetId = targetId;
    this.pendingStreamText = fullText;
    if (this.pendingRafId !== null) {
      return;
    }
    this.pendingRafId = requestAnimationFrame(() => {
      this.pendingRafId = null;
      this.flushPendingStreamText();
    });
  }

  private flushPendingStreamText(): void {
    if (this.pendingRafId !== null) {
      cancelAnimationFrame(this.pendingRafId);
      this.pendingRafId = null;
    }
    const targetId = this.pendingStreamTargetId;
    if (!targetId) return;
    const text = this.pendingStreamText;
    this.pendingStreamTargetId = null;
    this.messages.update(list =>
      list.map(m =>
        m.id === targetId
          ? {
              ...m,
              content: text,
              blocks: parseMessageBlocks(text)
            }
          : m
      )
    );
    this.handleAutoScrollAfterUpdate();
  }

  onMessagesScroll(): void {
    const el = this.messagesContainer?.nativeElement;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    const near = distanceFromBottom < 80;
    this.isNearBottom.set(near);
    if (near) {
      this.hasNewBelow.set(false);
    }
  }

  private handleAutoScrollAfterUpdate(): void {
    if (this.isNearBottom()) {
      this.scrollToBottom(false);
    } else {
      this.hasNewBelow.set(true);
    }
  }

  scrollToBottom(force = false, smooth = false): void {
    setTimeout(() => {
      const el = this.messagesContainer?.nativeElement;
      if (!el) return;
      if (force || this.isNearBottom()) {
        if (smooth && typeof el.scrollTo === 'function') {
          el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
        } else {
          el.scrollTop = el.scrollHeight;
        }
        this.isNearBottom.set(true);
        this.hasNewBelow.set(false);
      }
    }, 25);
  }
}
