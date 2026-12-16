"""Quyền sở hữu phiên, lịch sử chat, phản hồi và thống kê."""

import json
import secrets
from typing import Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import ChatActor
from app.core.exceptions import AppError
from app.models.chat import ChatMessage, ChatSession
from app.repositories.chat_repository import ChatRepository
from app.schemas.chat import ChatMessageResponse, ChatUsageStatsResponse, MessageFeedbackResponse, RecommendedProduct

def _verify_session_owner(chat_session: ChatSession, actor: ChatActor, guest_token: Optional[str]) -> None:
    if chat_session.user_id is not None:
        if actor.user_id == chat_session.user_id:
            return
    elif chat_session.guest_token and guest_token and secrets.compare_digest(
        guest_token.encode(), chat_session.guest_token.encode()
    ):
        return
    raise AppError(status_code=403, code="FORBIDDEN", message="Bạn không có quyền truy cập phiên chat này.")


async def _prepare_session_and_history(
    db: AsyncSession,
    actor: ChatActor,
    message: str,
    session_id: Optional[UUID],
    guest_token: Optional[str],
    has_image: bool,
    new_guest_token: Optional[str] = None,
) -> Tuple[ChatRepository, ChatSession, List[ChatMessage], str, ChatMessage]:
    repo = ChatRepository(db)
    clean_message = message.strip()
    if not clean_message:
        raise AppError(status_code=422, code="EMPTY_MESSAGE", message="Tin nhắn không được để trống.")

    chat_session: Optional[ChatSession] = None
    if session_id is not None:
        chat_session = await repo.get_session(session_id)
        if not chat_session:
            raise AppError(status_code=404, code="SESSION_NOT_FOUND", message="Không tìm thấy phiên hội thoại.")
        _verify_session_owner(chat_session, actor, guest_token)
    else:
        title = clean_message[:60] + ("..." if len(clean_message) > 60 else "")
        chat_session = await repo.create_session(
            user_id=actor.user_id,
            user_role=actor.role,
            title=title,
            guest_token=(new_guest_token or secrets.token_urlsafe(24)) if actor.user_id is None else None,
        )

    history = await repo.list_messages(chat_session.id, limit=20)
    stored_user_text = f"[Đính kèm ảnh] {clean_message}" if has_image else clean_message
    user_message = await repo.add_message(chat_session.id, role="user", content=stored_user_text)
    return repo, chat_session, history, clean_message, user_message


def _extract_tool_names(raw_json: Optional[str]) -> List[str]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            names: List[str] = []
            for item in parsed:
                if isinstance(item, str):
                    names.append(item)
                elif isinstance(item, dict) and item.get("name"):
                    names.append(str(item["name"]))
            return names
    except json.JSONDecodeError:
        pass
    return []


def _parse_recommended_products(raw_json: Optional[str]) -> List[RecommendedProduct]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            return [RecommendedProduct.model_validate(item) for item in parsed if isinstance(item, dict)]
    except (json.JSONDecodeError, ValueError):
        pass
    return []


async def list_sessions(db: AsyncSession, actor: ChatActor) -> List[ChatSession]:
    repo = ChatRepository(db)
    assert actor.user_id is not None
    return await repo.list_user_sessions(actor.user_id)


async def get_session_messages(
    db: AsyncSession, actor: ChatActor, session_id: UUID
) -> List[ChatMessageResponse]:
    repo = ChatRepository(db)
    chat_session = await repo.get_session(session_id)
    if not chat_session:
        raise AppError(status_code=404, code="SESSION_NOT_FOUND", message="Không tìm thấy phiên hội thoại.")
    if chat_session.user_id != actor.user_id:
        raise AppError(status_code=403, code="FORBIDDEN", message="Bạn không có quyền xem phiên chat này.")

    rows = await repo.list_messages(session_id, limit=50)
    result: List[ChatMessageResponse] = []
    for row in rows:
        usage: Optional[Dict[str, Any]] = None
        if row.token_usage_json:
            try:
                usage = json.loads(row.token_usage_json)
            except json.JSONDecodeError:
                usage = None
        result.append(
            ChatMessageResponse(
                id=row.id,
                role=row.role,
                content=row.content,
                tools_used=_extract_tool_names(row.tool_calls_json),
                recommended_products=_parse_recommended_products(row.recommended_products_json),
                feedback=row.feedback,
                token_usage=usage,
                created_at=row.created_at,
            )
        )
    return result


async def submit_message_feedback(
    db: AsyncSession,
    actor: ChatActor,
    message_id: UUID,
    feedback: str,
    guest_token: Optional[str] = None,
) -> MessageFeedbackResponse:
    """Lưu đánh giá (`up` / `down` / `none`) cho một phản hồi AI thuộc phiên sở hữu hợp lệ."""
    repo = ChatRepository(db)
    found = await repo.get_message_with_session(message_id)
    if found is None:
        raise AppError(status_code=404, code="MESSAGE_NOT_FOUND", message="Không tìm thấy tin nhắn.")

    msg, chat_session = found
    _verify_session_owner(chat_session, actor, guest_token)

    if msg.role != "assistant":
        raise AppError(
            status_code=422,
            code="INVALID_FEEDBACK_TARGET",
            message="Chỉ có thể đánh giá tin nhắn phản hồi từ Trợ lý AI.",
        )

    stored_value = None if feedback == "none" else feedback
    await repo.set_message_feedback(msg, stored_value)
    await db.commit()
    return MessageFeedbackResponse(message_id=msg.id, feedback=stored_value)


async def delete_session(db: AsyncSession, actor: ChatActor, session_id: UUID) -> None:
    repo = ChatRepository(db)
    chat_session = await repo.get_session(session_id)
    if not chat_session:
        raise AppError(status_code=404, code="SESSION_NOT_FOUND", message="Không tìm thấy phiên hội thoại.")
    if chat_session.user_id != actor.user_id:
        raise AppError(status_code=403, code="FORBIDDEN", message="Bạn không có quyền xóa phiên chat này.")
    await repo.delete_session(chat_session)
    await db.commit()


async def get_usage_stats(db: AsyncSession, actor: ChatActor) -> ChatUsageStatsResponse:
    """Thống kê tổng số token AI đã tiêu thụ trên các phiên của người dùng."""
    repo = ChatRepository(db)
    assert actor.user_id is not None
    session_count, assistant_messages, prompt_tokens, candidates_tokens, total_tokens = (
        await repo.get_user_usage_totals(actor.user_id)
    )
    return ChatUsageStatsResponse(
        session_count=session_count,
        assistant_messages=assistant_messages,
        prompt_tokens=prompt_tokens,
        candidates_tokens=candidates_tokens,
        total_tokens=total_tokens,
    )
