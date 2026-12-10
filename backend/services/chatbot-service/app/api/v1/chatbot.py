"""
Module: app.api.v1.chatbot (Chatbot Service)
Nhiệm vụ: Cung cấp các REST & SSE endpoint cho Trợ lý AI FruitStore (`/api/v1/chatbot/*`).
"""

from typing import List, Optional
from uuid import UUID
from fastapi import APIRouter, Depends, Header, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import (
    ChatActor,
    get_authenticated_actor,
    get_optional_actor,
    verify_internal_key,
)
from app.db.session import get_db
from app.schemas.chat import (
    ChatMessageResponse,
    ChatRequest,
    ChatResponse,
    ChatSessionResponse,
    ChatUsageStatsResponse,
    MessageFeedbackRequest,
    MessageFeedbackResponse,
)
from app.services import chatbot_service

router = APIRouter(
    prefix="/chatbot",
    tags=["Chatbot AI"],
    dependencies=[Depends(verify_internal_key)],
)


@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="Gửi tin nhắn trò chuyện với Trợ lý AI Gemini (JSON)",
)
async def send_chat_message(
    payload: ChatRequest,
    actor: ChatActor = Depends(get_optional_actor),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-ID"),
    db: AsyncSession = Depends(get_db),
) -> ChatResponse:
    """Tiếp nhận câu hỏi/ảnh/ngữ cảnh, gọi Gemini + Tool và trả JSON đầy đủ."""
    return await chatbot_service.handle_chat(
        db=db,
        actor=actor,
        message=payload.message,
        session_id=payload.session_id,
        request_id=x_request_id or "chatbot-req",
        guest_token=payload.guest_token,
        current_route=payload.current_route,
        product_id=payload.product_id,
        image_base64=payload.image_base64,
        image_mime_type=payload.image_mime_type,
    )


@router.post(
    "/chat/stream",
    summary="Gửi tin nhắn trò chuyện với Trợ lý AI Gemini (SSE Streaming)",
)
async def stream_chat_message(
    request: Request,
    payload: ChatRequest,
    actor: ChatActor = Depends(get_optional_actor),
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-ID"),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """Kiểm tra đầu vào trước khi mở stream SSE, sau đó stream phản hồi theo thời gian thực."""
    ctx = await chatbot_service.prepare_chat_stream(
        db=db,
        actor=actor,
        message=payload.message,
        session_id=payload.session_id,
        guest_token=payload.guest_token,
        current_route=payload.current_route,
        product_id=payload.product_id,
        image_base64=payload.image_base64,
        image_mime_type=payload.image_mime_type,
    )
    generator = chatbot_service.stream_chat(
        db=db,
        actor=actor,
        ctx=ctx,
        request_id=x_request_id or "chatbot-req",
        is_disconnected=request.is_disconnected,
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.patch(
    "/messages/{message_id}/feedback",
    response_model=MessageFeedbackResponse,
    summary="Đánh giá phản hồi của Trợ lý AI (Hữu ích / Chưa hữu ích)",
)
async def submit_message_feedback(
    message_id: UUID,
    payload: MessageFeedbackRequest,
    actor: ChatActor = Depends(get_optional_actor),
    db: AsyncSession = Depends(get_db),
) -> MessageFeedbackResponse:
    return await chatbot_service.submit_message_feedback(
        db=db,
        actor=actor,
        message_id=message_id,
        feedback=payload.feedback,
        guest_token=payload.guest_token,
    )


@router.get(
    "/sessions",
    response_model=List[ChatSessionResponse],
    summary="Danh sách phiên hội thoại của người dùng",
)
async def get_my_sessions(
    actor: ChatActor = Depends(get_authenticated_actor),
    db: AsyncSession = Depends(get_db),
) -> List[ChatSessionResponse]:
    rows = await chatbot_service.list_sessions(db=db, actor=actor)
    return [ChatSessionResponse.model_validate(r) for r in rows]


@router.get(
    "/sessions/{session_id}/messages",
    response_model=List[ChatMessageResponse],
    summary="Xem lịch sử tin nhắn trong một phiên hội thoại",
)
async def get_session_messages(
    session_id: UUID,
    actor: ChatActor = Depends(get_authenticated_actor),
    db: AsyncSession = Depends(get_db),
) -> List[ChatMessageResponse]:
    return await chatbot_service.get_session_messages(
        db=db, actor=actor, session_id=session_id
    )


@router.delete(
    "/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Xóa một phiên hội thoại cá nhân",
)
async def delete_my_session(
    session_id: UUID,
    actor: ChatActor = Depends(get_authenticated_actor),
    db: AsyncSession = Depends(get_db),
) -> None:
    await chatbot_service.delete_session(db=db, actor=actor, session_id=session_id)


@router.get(
    "/usage",
    response_model=ChatUsageStatsResponse,
    summary="Thống kê mức sử dụng token AI của người dùng hiện tại",
)
async def get_my_usage(
    actor: ChatActor = Depends(get_authenticated_actor),
    db: AsyncSession = Depends(get_db),
) -> ChatUsageStatsResponse:
    return await chatbot_service.get_usage_stats(db=db, actor=actor)
