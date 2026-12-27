from types import SimpleNamespace
import pytest
from app.services import gemini_transport as g
from app.services.chat_budget import ChatBudget


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("mode", ["ok", "region", "invalid", "partial", "unavailable"])
async def test_direct_first(monkeypatch, stream, mode):
    monkeypatch.setenv("GEMINI_SERVICE_URL", "https://fruit-store-gemini.onrender.com")
    monkeypatch.setenv("GEMINI_SERVICE_SECRET", "test-secret")
    monkeypatch.setattr(g, "configured_keys", lambda: ["direct"])
    monkeypatch.setattr(g, "_model_candidates", lambda: ["model"])
    g.clear_model_cooldowns()
    calls = []

    class Mock:
        def __init__(self, route):
            self.route = route
            self.models = self

        def generate_content(self, **kwargs):
            calls.append(self.route)
            if self.route == "direct":
                if mode == "region":
                    raise RuntimeError("400 User location is not supported for the API use.")
                if mode == "invalid":
                    raise RuntimeError("400 invalid input")
                if mode == "unavailable":
                    raise RuntimeError("503 UNAVAILABLE")
            return SimpleNamespace(text="OK")

        def generate_content_stream(self, **kwargs):
            yield self.generate_content()
            if mode == "partial":
                raise RuntimeError("503 UNAVAILABLE")

    monkeypatch.setattr(g, "_render_client", lambda: Mock("render"))

    async def run():
        args = (g.KeyPool(Mock), [], None, ChatBudget())
        if stream:
            return [p async for p in g._stream_turn_with_fallback(*args)][0]["text"]
        return (await g._generate_with_fallback(*args))[0].text

    if mode == "invalid" or (stream and mode == "partial"):
        with pytest.raises(RuntimeError):
            await run()
    else:
        assert await run() == "OK"
    assert calls == (["direct", "render"] if mode in ("region", "unavailable") else ["direct"])
