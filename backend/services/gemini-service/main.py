"""Private FruitStore inference endpoint for the two Gemini generation methods."""
import hmac
import os
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask


@asynccontextmanager
async def lifespan(app):
    secret = os.getenv("GEMINI_SERVICE_SECRET", "").strip()
    keys = [os.getenv("GEMINI_API_KEY" + suffix, "").strip() for suffix in ("", "_2", "_3")]
    if len(secret) < 24 or not any(keys) or secret in keys:
        raise RuntimeError("Set GEMINI_SERVICE_SECRET (24+ characters) and a separate Gemini key")
    app.state.secret = secret.encode()
    app.state.keys = list(dict.fromkeys(k for k in keys if k))
    app.state.cooldown = {}
    async with httpx.AsyncClient(
        base_url="https://generativelanguage.googleapis.com", timeout=40
    ) as client:
        app.state.client = client
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
models = {os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")}
models.update(m.strip() for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite").split(","))


@app.get("/health")
async def health():
    return {"status": "ready"}


@app.post("/v1beta/models/{model}:{method}")
async def generate(model: str, method: str, request: Request):
    state = request.app.state
    if not hmac.compare_digest(request.headers.get("x-goog-api-key", "").encode(), state.secret):
        raise HTTPException(401)
    if model not in models or method not in {"generateContent", "streamGenerateContent"}:
        raise HTTPException(404)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 10_000_000:
            raise HTTPException(413)
        body.extend(chunk)
    path = f"/v1beta/models/{model}:{method}"
    if method == "streamGenerateContent":
        path += "?alt=sse"
    status = 429
    for key in state.keys:
        if state.cooldown.get(key, 0) > time.monotonic():
            continue
        req = state.client.build_request(
            "POST", path, content=bytes(body),
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
        )
        try:
            response = await state.client.send(req, stream=True)
        except httpx.HTTPError:
            raise HTTPException(502, "Gemini connection failed") from None
        status = response.status_code
        if status == 200:
            return StreamingResponse(
                response.aiter_bytes(), media_type=response.headers.get("content-type"),
                background=BackgroundTask(response.aclose),
            )
        error = await response.aread()
        await response.aclose()
        if status in (401, 403, 429) or (status == 400 and b"API_KEY_INVALID" in error):
            state.cooldown[key] = time.monotonic() + 120
            continue
        break
    return JSONResponse({"error": {"code": status, "message": "Gemini request failed"}}, status_code=status)
