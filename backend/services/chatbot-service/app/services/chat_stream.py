"""Tiếp nhận, phát và lưu trạng thái lượt chat SSE."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable
from contextlib import aclosing
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from uuid import UUID, uuid4

from google.genai import types
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import ChatActor
from app.core.exceptions import AppError
from app.models.chat import ChatMessage, ChatSession, ChatStreamTurn
from app.repositories.chat_repository import ChatRepository
from app.services import gemini_transport
from app.services.chat_budget import ChatBudget, ModelAttemptLimit
from app.services.chat_prompt import (
    _build_dynamic_suggestions, _build_gemini_tools, _build_system_instruction,
    _check_prefilter, _compose_user_parts, _decode_vision_image,
)
from app.services.chat_sessions import (
    _extract_tool_names, _parse_recommended_products, _prepare_session_and_history, _verify_session_owner,
)
from app.services.chatbot_service import _format_gemini_error
from app.services.gemini_transport import GeminiClientFactory, _merge_usage, _stream_turn_with_fallback
from app.services.tool_execution import _execute_tools_parallel
from app.services.tool_executor import ToolExecutor


@dataclass
class PreparedChatContext:
    """Ngữ cảnh đã kiểm tra & lưu user message trước khi mở stream SSE."""

    chat_session: ChatSession
    history: List[ChatMessage]
    clean_message: str
    vision_image: Optional[Tuple[bytes, str]]
    current_route: Optional[str]
    product_id: Optional[UUID]
    stream_request_id: UUID
    attempt_id: UUID
    completed_message: Optional[ChatMessage]
    attempt_finished: bool = False



def _sse_event(event: str, data: Dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def prepare_chat_stream(
    db: AsyncSession,
    actor: ChatActor,
    message: str,
    session_id: Optional[UUID],
    guest_token: Optional[str] = None,
    current_route: Optional[str] = None,
    product_id: Optional[UUID] = None,
    image_base64: Optional[str] = None,
    image_mime_type: Optional[str] = None,
    client_request_id: Optional[UUID] = None,
) -> PreparedChatContext:
    """Mở hoặc tiếp tục một lượt chat đã xác thực trước khi trả SSE."""
    vision_image = _decode_vision_image(image_base64, image_mime_type)
    clean_message = message.strip()
    if not clean_message:
        raise AppError(status_code=422, code="EMPTY_MESSAGE", message="Tin nhắn không được để trống.")
    image_digest = sha256(vision_image[0] if vision_image else b"").digest()
    fingerprint = sha256(image_digest + clean_message.encode()).hexdigest()
    stream_request_id = client_request_id or uuid4()
    attempt_id = uuid4()
    repo = ChatRepository(db)
    turn = await repo.get_stream_turn(stream_request_id)
    completed_message = None

    if turn is None:
        # Allow a guest to prove ownership even if the first SSE event never arrives.
        new_guest_token = (
            guest_token if client_request_id and re.fullmatch(r"[0-9a-f]{64}", guest_token or "") else None
        )
        try:
            _, chat_session, history, _, user_message = await _prepare_session_and_history(
                db, actor, clean_message, session_id, guest_token, vision_image is not None, new_guest_token
            )
            db.add(ChatStreamTurn(
                id=stream_request_id,
                user_message_id=user_message.id,
                fingerprint=fingerprint,
                attempt_id=attempt_id,
                status="running",
            ))
            await db.flush()
        except IntegrityError:
            await db.rollback()
            turn = await repo.get_stream_turn(stream_request_id)
            if turn is None:
                raise

    if turn is not None:
        user_message = await db.get(ChatMessage, turn.user_message_id)
        chat_session = await repo.get_session(user_message.session_id) if user_message else None
        if chat_session is None or user_message is None:
            raise AppError(404, "SESSION_NOT_FOUND", "Không tìm thấy phiên hội thoại.")
        _verify_session_owner(chat_session, actor, guest_token)
        if (session_id is not None and session_id != chat_session.id) or turn.fingerprint != fingerprint:
            raise AppError(409, "CHAT_REQUEST_CONFLICT", "Mã lượt chat đã được dùng cho yêu cầu khác.")
        if turn.assistant_message_id is not None:
            completed_message = await db.get(ChatMessage, turn.assistant_message_id)
        history = []
        if completed_message is None:
            turn.attempt_id = attempt_id
            turn.status = "running"
            history = await repo.list_messages(chat_session.id, limit=20, before=user_message.created_at)

    await db.commit()
    return PreparedChatContext(
        chat_session=chat_session,
        history=history,
        clean_message=clean_message,
        vision_image=vision_image,
        current_route=current_route,
        product_id=product_id,
        stream_request_id=stream_request_id,
        attempt_id=attempt_id,
        completed_message=completed_message,
    )


async def stream_chat(
    db: AsyncSession,
    actor: ChatActor,
    ctx: PreparedChatContext,
    request_id: str,
    client_factory: Optional[GeminiClientFactory] = None,
    is_disconnected: Optional[Callable[[], Awaitable[bool]]] = None,
) -> AsyncGenerator[str, None]:
    """Phát thông tin phiên sớm, sau đó phát lại hoặc tạo phản hồi."""
    chat_session = ctx.chat_session
    stream_session = {"session_id": str(chat_session.id), "guest_token": chat_session.guest_token}
    yield _sse_event("session", stream_session)
    if ctx.completed_message is not None:
        message = ctx.completed_message
        recommended = _parse_recommended_products(message.recommended_products_json)
        tool_names = _extract_tool_names(message.tool_calls_json)
        yield _sse_event("delta", {"text": message.content})
        yield _sse_event("done", {
            **stream_session,
            "message_id": str(message.id),
            "tools_used": tool_names,
            "recommended_products": [p.model_dump() for p in recommended],
            "suggestions": _build_dynamic_suggestions(actor.role, recommended, [{"name": n} for n in tool_names]),
            "status": "completed",
            "error_code": None,
        })
        return
    async with aclosing(_stream_chat_attempt(db, actor, ctx, request_id, client_factory, is_disconnected)) as events:
        async for event in events:
            yield event


async def stop_unfinished_chat_stream(db: AsyncSession, ctx: PreparedChatContext) -> None:
    if ctx.completed_message is None and not ctx.attempt_finished:
        await db.rollback()
        await ChatRepository(db).finish_stream_turn(ctx.stream_request_id, ctx.attempt_id, "stopped")
        await db.commit()


async def _stream_chat_attempt(
    db: AsyncSession,
    actor: ChatActor,
    ctx: PreparedChatContext,
    request_id: str,
    client_factory: Optional[GeminiClientFactory],
    is_disconnected: Optional[Callable[[], Awaitable[bool]]],
) -> AsyncGenerator[str, None]:
    repo = ChatRepository(db)
    chat_session = ctx.chat_session
    history = ctx.history
    clean_message = ctx.clean_message
    vision_image = ctx.vision_image

    executor = ToolExecutor(
        user_role=actor.role,
        user_id=str(actor.user_id) if actor.user_id else None,
        request_id=request_id,
    )

    yield _sse_event("status", {"message": "Đang phân tích câu hỏi..."})

    prefilter_reply = _check_prefilter(clean_message, vision_image is not None)
    tool_logs: List[Dict[str, Any]] = []
    total_usage: Optional[Dict[str, int]] = None
    reply_chunks: List[str] = []
    aborted = False
    stream_error_code: Optional[str] = None

    if prefilter_reply is not None:
        reply_chunks.append(prefilter_reply)
        yield _sse_event("delta", {"text": prefilter_reply})
    elif not settings.GEMINI_API_KEY.strip():
        no_key_msg = (
            "Trợ lý AI chưa được cấu hình `GEMINI_API_KEY` ở máy chủ. "
            "Vui lòng thêm `GEMINI_API_KEY` vào file `.env` của `chatbot-service` để kích hoạt hội thoại thông minh."
        )
        stream_error_code = "MISSING_API_KEY"
        reply_chunks.append(no_key_msg)
        yield _sse_event("delta", {"text": no_key_msg})
    else:
        tools = _build_gemini_tools(actor.role)

        contents: List[types.Content] = []
        for m in history[-12:]:
            role = "model" if m.role == "assistant" else "user"
            contents.append(types.Content(role=role, parts=[types.Part.from_text(text=m.content)]))
        contents.append(
            types.Content(
                role="user",
                parts=_compose_user_parts(clean_message, ctx.current_route, ctx.product_id, vision_image),
            )
        )

        system_instruction = _build_system_instruction(actor.role)
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            tools=tools,
            temperature=0.3,
            max_output_tokens=2048,
        )

        try:
            factory = client_factory or gemini_transport._default_client_factory
            client = factory(settings.GEMINI_API_KEY.strip())
            budget = ChatBudget()
            exhausted_tool_rounds = False
            for turn_idx in range(4):
                if is_disconnected and await is_disconnected():
                    aborted = True
                    break

                function_calls: List[Any] = []
                model_content: Any = None
                async with aclosing(budget.stream(_stream_turn_with_fallback(client, contents, config, budget))) as parts:
                    async for part in parts:
                        if is_disconnected and await is_disconnected():
                            aborted = True
                            break
                        if part["type"] == "delta":
                            reply_chunks.append(part["text"])
                            yield _sse_event("delta", {"text": part["text"]})
                        elif part["type"] == "turn_end":
                            function_calls = part["function_calls"]
                            model_content = part["model_content"]
                            total_usage = _merge_usage(total_usage, part["usage"])

                if aborted or not function_calls:
                    break

                if model_content is not None:
                    contents.append(model_content)

                yield _sse_event("status", {"message": "Đang tra cứu dữ liệu..."})
                tool_parts, round_logs = await _execute_tools_parallel(executor, function_calls, budget)
                tool_logs.extend(round_logs)
                contents.append(types.Content(role="user", parts=tool_parts))
                yield _sse_event("status", {"message": "Đang tổng hợp câu trả lời..."})
                if turn_idx == 3:
                    exhausted_tool_rounds = True

            # Nếu hết 4 vòng tool mà chưa có text trả lời, chạy 1 lượt tổng hợp không kèm tools
            if not aborted and exhausted_tool_rounds and not "".join(reply_chunks).strip():
                synthesis_config = types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.3,
                    max_output_tokens=2048,
                )
                async with aclosing(budget.stream(_stream_turn_with_fallback(client, contents, synthesis_config, budget))) as parts:
                    async for part in parts:
                        if is_disconnected and await is_disconnected():
                            aborted = True
                            break
                        if part["type"] == "delta":
                            reply_chunks.append(part["text"])
                            yield _sse_event("delta", {"text": part["text"]})
                        elif part["type"] == "turn_end":
                            total_usage = _merge_usage(total_usage, part["usage"])
        except asyncio.CancelledError:
            aborted = True
        except Exception as exc:
            err_str = str(exc)
            if isinstance(exc, TimeoutError):
                stream_error_code = "CHAT_TIMEOUT"
            elif isinstance(exc, ModelAttemptLimit):
                stream_error_code = "MODEL_BUDGET_EXCEEDED"
            elif "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
                stream_error_code = "RATE_LIMIT"
            else:
                stream_error_code = "GEMINI_ERROR"
            err_msg = _format_gemini_error(exc)
            reply_chunks.append(err_msg)
            yield _sse_event("delta", {"text": err_msg})

    reply_text = "".join(reply_chunks).strip()
    if not reply_text and not aborted:
        stream_error_code = stream_error_code or "EMPTY_RESPONSE"
        reply_text = (
            "Tôi đã tra cứu nhiều bước nhưng chưa chốt được kết quả. Bạn hãy hỏi cụ thể hơn tên trái cây giúp tôi nhé."
            if tool_logs
            else "Xin lỗi, tôi chưa thể tổng hợp câu trả lời lúc này."
        )
        yield _sse_event("delta", {"text": reply_text})

    if aborted:
        return

    status = "failed" if stream_error_code else "completed"
    turn = await repo.finish_stream_turn(ctx.stream_request_id, ctx.attempt_id, status)
    message_id_str: Optional[str] = None
    if turn is None:
        stream_error_code = "STREAM_SUPERSEDED"
        status = "stopped"
        recommended = []
    elif status == "completed":
        recommended = executor.filter_recommended_products(reply_text)
        recommended_json = (
            json.dumps([p.model_dump() for p in recommended], ensure_ascii=False)
            if recommended
            else None
        )
        assistant_msg = await repo.add_message(
            chat_session.id,
            role="assistant",
            content=reply_text,
            tool_calls_json=json.dumps(tool_logs, ensure_ascii=False) if tool_logs else None,
            token_usage_json=json.dumps(total_usage) if total_usage else None,
            recommended_products_json=recommended_json,
            prompt_tokens=(total_usage or {}).get("prompt_tokens", 0),
            candidates_tokens=(total_usage or {}).get("candidates_tokens", 0),
            total_tokens=(total_usage or {}).get("total_tokens", 0),
        )
        turn.assistant_message_id = assistant_msg.id
        message_id_str = str(assistant_msg.id)
    else:
        recommended = []
    await db.commit()
    ctx.attempt_finished = True

    tool_names = [t["name"] for t in tool_logs]
    yield _sse_event(
        "done",
        {
            "session_id": str(chat_session.id),
            "message_id": message_id_str,
            "guest_token": chat_session.guest_token,
            "tools_used": tool_names,
            "recommended_products": [p.model_dump() for p in recommended],
            "suggestions": _build_dynamic_suggestions(actor.role, recommended, tool_logs),
            "status": status,
            "error_code": stream_error_code,
        },
    )


