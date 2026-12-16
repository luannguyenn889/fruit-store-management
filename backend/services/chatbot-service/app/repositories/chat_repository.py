"""
Module: app.repositories.chat_repository (Chatbot Service)
Nhiệm vụ: Truy vấn và lưu trữ `ChatSession` & `ChatMessage` trong `fruitstore_chatbot_db`.
"""

from datetime import datetime
from typing import List, Optional, Tuple
from uuid import UUID
from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatMessage, ChatSession, ChatStreamTurn, _utcnow


class ChatRepository:
    """Repository thao tác bảng `chat_sessions` và `chat_messages`."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_session(self, session_id: UUID) -> Optional[ChatSession]:
        result = await self.session.execute(
            select(ChatSession).where(ChatSession.id == session_id)
        )
        return result.scalar_one_or_none()

    async def create_session(
        self,
        user_id: Optional[UUID],
        user_role: str,
        title: str,
        guest_token: Optional[str] = None,
    ) -> ChatSession:
        chat_session = ChatSession(
            user_id=user_id,
            user_role=user_role,
            guest_token=guest_token,
            title=title[:180],
        )
        self.session.add(chat_session)
        await self.session.flush()
        return chat_session

    async def list_user_sessions(
        self, user_id: UUID, limit: int = 20
    ) -> List[ChatSession]:
        result = await self.session.execute(
            select(ChatSession)
            .where(ChatSession.user_id == user_id)
            .order_by(desc(ChatSession.updated_at))
            .limit(limit)
        )
        return list(result.scalars().all())

    async def list_messages(
        self, session_id: UUID, limit: int = 30, before: Optional[datetime] = None
    ) -> List[ChatMessage]:
        """Lấy `limit` tin nhắn gần nhất theo thứ tự thời gian tăng dần."""
        query = select(ChatMessage).where(ChatMessage.session_id == session_id)
        if before is not None:
            query = query.where(ChatMessage.created_at < before)
        result = await self.session.execute(query.order_by(desc(ChatMessage.created_at)).limit(limit))
        rows = list(result.scalars().all())
        rows.reverse()
        return rows

    async def get_stream_turn(self, request_id: UUID) -> Optional[ChatStreamTurn]:
        stmt = select(ChatStreamTurn).where(ChatStreamTurn.id == request_id).with_for_update()
        return await self.session.scalar(stmt)

    async def finish_stream_turn(
        self, request_id: UUID, attempt_id: UUID, status: str
    ) -> Optional[ChatStreamTurn]:
        stmt = (
            update(ChatStreamTurn)
            .where(
                ChatStreamTurn.id == request_id,
                ChatStreamTurn.attempt_id == attempt_id,
                ChatStreamTurn.status == "running",
            )
            .values(status=status)
            .returning(ChatStreamTurn)
        )
        return await self.session.scalar(stmt)

    async def add_message(
        self,
        session_id: UUID,
        role: str,
        content: str,
        tool_calls_json: Optional[str] = None,
        token_usage_json: Optional[str] = None,
        recommended_products_json: Optional[str] = None,
        prompt_tokens: int = 0,
        candidates_tokens: int = 0,
        total_tokens: int = 0,
    ) -> ChatMessage:
        now = _utcnow()
        msg = ChatMessage(
            session_id=session_id,
            role=role,
            content=content,
            tool_calls_json=tool_calls_json,
            token_usage_json=token_usage_json,
            recommended_products_json=recommended_products_json,
            prompt_tokens=max(0, int(prompt_tokens)),
            candidates_tokens=max(0, int(candidates_tokens)),
            total_tokens=max(0, int(total_tokens)),
            created_at=now,
        )
        self.session.add(msg)
        await self.session.execute(
            update(ChatSession)
            .where(ChatSession.id == session_id)
            .values(updated_at=now)
        )
        await self.session.flush()
        return msg

    async def get_message_with_session(
        self, message_id: UUID
    ) -> Optional[Tuple[ChatMessage, ChatSession]]:
        result = await self.session.execute(
            select(ChatMessage, ChatSession)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(ChatMessage.id == message_id)
        )
        row = result.first()
        if row is None:
            return None
        return row[0], row[1]

    async def set_message_feedback(
        self, msg: ChatMessage, feedback: Optional[str]
    ) -> ChatMessage:
        msg.feedback = feedback
        await self.session.flush()
        return msg

    async def delete_session(self, chat_session: ChatSession) -> None:
        await self.session.delete(chat_session)

    async def get_user_usage_totals(
        self, user_id: UUID
    ) -> Tuple[int, int, int, int, int]:
        """Tính tổng (số phiên, số tin nhắn assistant, prompt_tokens, candidates_tokens, total_tokens) bằng SQL."""
        sessions_res = await self.session.execute(
            select(func.count(ChatSession.id)).where(ChatSession.user_id == user_id)
        )
        session_count = int(sessions_res.scalar_one() or 0)
        if session_count == 0:
            return 0, 0, 0, 0, 0

        msgs_res = await self.session.execute(
            select(
                func.count(ChatMessage.id),
                func.coalesce(func.sum(ChatMessage.prompt_tokens), 0),
                func.coalesce(func.sum(ChatMessage.candidates_tokens), 0),
                func.coalesce(func.sum(ChatMessage.total_tokens), 0),
            )
            .select_from(ChatMessage)
            .join(ChatSession, ChatMessage.session_id == ChatSession.id)
            .where(
                ChatSession.user_id == user_id,
                ChatMessage.role == "assistant",
            )
        )
        row = msgs_res.one()
        return (
            session_count,
            int(row[0] or 0),
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
        )

    async def list_user_usage_payloads(
        self, user_id: UUID
    ) -> tuple[int, List[Optional[str]]]:
        """Trả về (số phiên chat, danh sách token_usage_json của các phản hồi assistant)."""
        sessions_res = await self.session.execute(
            select(ChatSession.id).where(ChatSession.user_id == user_id)
        )
        session_ids = list(sessions_res.scalars().all())
        if not session_ids:
            return 0, []

        msgs_res = await self.session.execute(
            select(ChatMessage.token_usage_json).where(
                ChatMessage.session_id.in_(session_ids),
                ChatMessage.role == "assistant",
            )
        )
        return len(session_ids), list(msgs_res.scalars().all())
