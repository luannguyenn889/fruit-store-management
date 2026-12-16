"""Điều phối lượt chat JSON, gọi tool và lưu kết quả hội thoại."""

import json
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from google.genai import types
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.deps import ChatActor
from app.models.chat import ChatMessage
from app.schemas.chat import ChatResponse
from app.services import gemini_transport
from app.services.chat_budget import ChatBudget, ModelAttemptLimit
from app.services.chat_prompt import (
    _build_dynamic_suggestions, _build_gemini_tools, _build_system_instruction,
    _check_prefilter, _compose_user_parts, _decode_vision_image,
)
from app.services.chat_sessions import _prepare_session_and_history
from app.services.gemini_transport import GeminiClientFactory, _extract_usage, _generate_with_fallback, _merge_usage
from app.services.tool_execution import _execute_tools_parallel
from app.services.tool_executor import ToolExecutor


async def _run_gemini_conversation(
    history_messages: List[ChatMessage],
    user_message: str,
    executor: ToolExecutor,
    user_role: str,
    current_route: Optional[str] = None,
    product_id: Optional[UUID] = None,
    vision_image: Optional[Tuple[bytes, str]] = None,
    client_factory: Optional[GeminiClientFactory] = None,
) -> Tuple[str, List[Dict[str, Any]], Optional[Dict[str, int]]]:
    """Chạy vòng lặp hỏi-đáp Gemini kèm Function Calling song song và Model Fallback."""
    if not settings.GEMINI_API_KEY.strip():
        return (
            "Trợ lý AI chưa được cấu hình `GEMINI_API_KEY` ở máy chủ. "
            "Vui lòng thêm `GEMINI_API_KEY` vào file `.env` của `chatbot-service` để kích hoạt hội thoại thông minh.",
            [],
            None,
        )

    factory = client_factory or gemini_transport._default_client_factory
    client = factory(settings.GEMINI_API_KEY.strip())
    budget = ChatBudget()
    tools = _build_gemini_tools(user_role)

    contents: List[types.Content] = []
    for m in history_messages[-12:]:
        role = "model" if m.role == "assistant" else "user"
        contents.append(types.Content(role=role, parts=[types.Part.from_text(text=m.content)]))

    user_parts = _compose_user_parts(user_message, current_route, product_id, vision_image)
    contents.append(types.Content(role="user", parts=user_parts))

    config = types.GenerateContentConfig(
        system_instruction=_build_system_instruction(user_role),
        tools=tools,
        temperature=0.3,
        max_output_tokens=2048,
    )

    tool_logs: List[Dict[str, Any]] = []
    total_usage: Optional[Dict[str, int]] = None

    for _ in range(4):
        response, _ = await _generate_with_fallback(client, contents, config, budget)
        total_usage = _merge_usage(total_usage, _extract_usage(response))
        function_calls = getattr(response, "function_calls", None) or []
        if not function_calls:
            reply_text = (getattr(response, "text", None) or "").strip()
            if not reply_text:
                reply_text = "Xin lỗi, tôi chưa thể tổng hợp câu trả lời lúc này. Bạn vui lòng thử hỏi lại nhé."
            return reply_text, tool_logs, total_usage

        if response.candidates and response.candidates[0].content:
            contents.append(response.candidates[0].content)

        tool_parts, round_logs = await _execute_tools_parallel(executor, function_calls, budget)
        tool_logs.extend(round_logs)
        contents.append(types.Content(role="user", parts=tool_parts))

    # Lượt tổng hợp cuối không kèm tools để buộc AI trả lời từ dữ liệu đã tra cứu
    synthesis_config = types.GenerateContentConfig(
        system_instruction=_build_system_instruction(user_role),
        temperature=0.3,
        max_output_tokens=2048,
    )
    final_resp, _ = await _generate_with_fallback(client, contents, synthesis_config, budget)
    total_usage = _merge_usage(total_usage, _extract_usage(final_resp))
    final_text = (getattr(final_resp, "text", None) or "").strip()
    if final_text:
        return final_text, tool_logs, total_usage

    return (
        "Tôi đã tra cứu nhiều bước nhưng chưa chốt được kết quả. Bạn hãy hỏi cụ thể hơn tên trái cây giúp tôi nhé.",
        tool_logs,
        total_usage,
    )


def _format_gemini_error(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "Trợ lý đã dùng hết thời gian xử lý. Bạn có thể thử lại với câu hỏi cụ thể hơn."
    if isinstance(exc, ModelAttemptLimit):
        return "Trợ lý đã dùng hết số lần gọi mô hình cho lượt chat này. Vui lòng thử lại."
    err_str = str(exc)
    if "429" in err_str or "RESOURCE_EXHAUSTED" in err_str:
        return (
            "Trợ lý AI tạm thời vượt hạn mức miễn phí (429 RESOURCE_EXHAUSTED) trên các model Gemini. "
            "Vui lòng thử lại sau ít phút hoặc đổi API key mới."
        )
    return f"Xin lỗi, Trợ lý AI đang gặp gián đoạn kết nối Gemini ({type(exc).__name__}). Vui lòng thử lại sau."



async def handle_chat(
    db: AsyncSession,
    actor: ChatActor,
    message: str,
    session_id: Optional[UUID],
    request_id: str,
    guest_token: Optional[str] = None,
    current_route: Optional[str] = None,
    product_id: Optional[UUID] = None,
    image_base64: Optional[str] = None,
    image_mime_type: Optional[str] = None,
    client_factory: Optional[GeminiClientFactory] = None,
) -> ChatResponse:
    """Xử lý một lượt tin nhắn JSON chuẩn, gọi Gemini + Tools + Vision và lưu DB."""
    vision_image = _decode_vision_image(image_base64, image_mime_type)
    repo, chat_session, history, clean_message, _ = await _prepare_session_and_history(
        db=db,
        actor=actor,
        message=message,
        session_id=session_id,
        guest_token=guest_token,
        has_image=vision_image is not None,
    )
    # Giải phóng transaction ngay trước khi gọi Gemini/HTTP tools
    await db.commit()

    executor = ToolExecutor(
        user_role=actor.role,
        user_id=str(actor.user_id) if actor.user_id else None,
        request_id=request_id,
    )

    prefilter_reply = _check_prefilter(clean_message, vision_image is not None)
    tool_logs: List[Dict[str, Any]] = []
    token_usage: Optional[Dict[str, int]] = None

    if prefilter_reply is not None:
        reply_text = prefilter_reply
    else:
        try:
            reply_text, tool_logs, token_usage = await _run_gemini_conversation(
                history_messages=history,
                user_message=clean_message,
                executor=executor,
                user_role=actor.role,
                current_route=current_route,
                product_id=product_id,
                vision_image=vision_image,
                client_factory=client_factory,
            )
        except Exception as exc:
            reply_text = _format_gemini_error(exc)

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
        token_usage_json=json.dumps(token_usage) if token_usage else None,
        recommended_products_json=recommended_json,
        prompt_tokens=(token_usage or {}).get("prompt_tokens", 0),
        candidates_tokens=(token_usage or {}).get("candidates_tokens", 0),
        total_tokens=(token_usage or {}).get("total_tokens", 0),
    )
    await db.commit()

    tool_names = [t["name"] for t in tool_logs]
    return ChatResponse(
        session_id=chat_session.id,
        message_id=assistant_msg.id,
        guest_token=chat_session.guest_token,
        reply=reply_text,
        tools_used=tool_names,
        recommended_products=recommended,
        suggestions=_build_dynamic_suggestions(actor.role, recommended, tool_logs),
    )
