"""
Module: app.services.order_event_bus (Order Service)
Nhiệm vụ: Event bus in-process (`asyncio.Queue`) phát sự kiện trạng thái đơn hàng
          tức thì (<50ms) cho các luồng SSE đang mở mà không cần Redis.
"""

import asyncio
from collections import defaultdict
from typing import Any, Dict, Set
from uuid import UUID


class OrderEventBus:
    """Pub/Sub in-process theo `order_id` dùng cho endpoint SSE trạng thái đơn hàng."""

    def __init__(self, max_queue_size: int = 16) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: Dict[UUID, Set[asyncio.Queue[Dict[str, Any]]]] = defaultdict(
            set
        )

    def subscribe(self, order_id: UUID) -> asyncio.Queue[Dict[str, Any]]:
        """Đăng ký hàng đợi nhận sự kiện thời gian thực cho một `order_id`."""
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(
            maxsize=self._max_queue_size
        )
        self._subscribers[order_id].add(queue)
        return queue

    def unsubscribe(
        self, order_id: UUID, queue: asyncio.Queue[Dict[str, Any]]
    ) -> None:
        """Hủy đăng ký và dọn dẹp bucket rỗng để tránh rò rỉ bộ nhớ."""
        queues = self._subscribers.get(order_id)
        if not queues:
            return
        queues.discard(queue)
        if not queues:
            self._subscribers.pop(order_id, None)

    def publish(self, order_id: UUID, event: Dict[str, Any]) -> int:
        """
        Đẩy sự kiện tới tất cả subscriber của `order_id` (non-blocking).
        Nếu hàng đợi đầy, bỏ bản tin cũ nhất để ưu tiên trạng thái mới nhất.
        Trả về số subscriber nhận được sự kiện.
        """
        queues = self._subscribers.get(order_id)
        if not queues:
            return 0
        delivered = 0
        for queue in list(queues):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(dict(event))
                delivered += 1
            except asyncio.QueueFull:
                continue
        return delivered


order_event_bus = OrderEventBus()
