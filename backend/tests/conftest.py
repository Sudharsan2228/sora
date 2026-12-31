from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

import pytest

# Make the test helpers importable regardless of pytest's rootdir handling.
sys.path.insert(0, str(Path(__file__).parent))

from fixtures.fake_ollama import FakeOllama  # noqa: E402

from sora.config import Settings  # noqa: E402


@pytest.fixture
def fake_ollama():
    fake = FakeOllama().start()
    try:
        yield fake
    finally:
        fake.stop()


@pytest.fixture
def make_settings(tmp_path: Path, fake_ollama: FakeOllama) -> Callable[..., Settings]:
    def _make(**overrides: Any) -> Settings:
        values: dict[str, Any] = {
            "api_token": "test-token-123",
            "data_dir": tmp_path / "data",
            "ollama_base_url": fake_ollama.base_url,
            "model": fake_ollama.model,
            "model_connect_timeout_seconds": 1.0,
            "model_read_timeout_seconds": 5.0,
            "converse_temperature": 0.2,
        }
        values.update(overrides)
        return Settings(**values)

    return _make
