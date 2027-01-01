import json

import httpx
import pytest

from sora.inference.ollama import OllamaProvider


@pytest.mark.parametrize("release_succeeds", [True, False])
async def test_exclusive_unload_checks_residency_without_touching_other_models(release_succeeds):
    resident = True
    calls = []

    def handle(request):
        nonlocal resident
        calls.append(request.url.path)
        if request.url.path == "/api/generate":
            assert json.loads(request.content) == {"model": "sora:latest", "keep_alive": 0, "stream": False}
            resident = not release_succeeds
            return httpx.Response(200, json={"done": True})
        models = [{"name": "other:latest"}] + ([{"name": "sora:latest"}] if resident else [])
        return httpx.Response(200, json={"models": models})

    provider = OllamaProvider("http://127.0.0.1", "sora:latest", exclusive=True,
                              transport=httpx.MockTransport(handle))
    try:
        assert await provider.release_managed_model() == (
            "not_resident" if release_succeeds else "still_resident"
        )
        assert calls == ["/api/ps", "/api/generate", "/api/ps"]
    finally:
        await provider.close()
