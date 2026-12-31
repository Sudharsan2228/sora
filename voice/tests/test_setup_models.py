from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

from sora_voice.voice_configuration import default_data_root


def _load_setup_module():
    path = Path(__file__).resolve().parents[1] / "benchmarks" / "setup_voice_models.py"
    name = "setup_voice_models_under_test"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_model_files_pin_provenance_and_hashes(tmp_path: Path) -> None:
    setup = _load_setup_module()
    specs = {spec.destination.name: spec for spec in setup.model_files(tmp_path, "base.en")}
    assert set(specs) == {
        "ggml-base.en.bin",
        "model_1250000.safetensors",
        "config.yaml",
        "pytorch_model.bin",
    }
    whisper = specs["ggml-base.en.bin"]
    assert whisper.destination == tmp_path / "models" / "whisper" / "ggml-base.en.bin"
    assert whisper.sha256 == "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002"
    assert whisper.size == 147_964_211
    f5 = specs["model_1250000.safetensors"]
    assert f5.destination.parent == tmp_path / "models" / "f5tts" / "F5TTS_v1_Base"
    assert "CC-BY-NC-4.0" in f5.license
    assert f5.sha256 and len(f5.sha256) == 64
    for name in ("config.yaml", "pytorch_model.bin"):
        assert specs[name].sha256 and len(specs[name].sha256) == 64
        assert "MIT" in specs[name].license


def test_is_verified_checks_size_and_hash(tmp_path: Path) -> None:
    setup = _load_setup_module()
    payload = b"hello voice model"
    target = tmp_path / "weights.bin"
    target.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    good = setup.ModelFile("test", "https://invalid", target, len(payload), digest, "MIT")
    assert setup.is_verified(good) is True

    wrong_hash = setup.ModelFile("test", "https://invalid", target, len(payload), "0" * 64, "MIT")
    assert setup.is_verified(wrong_hash) is False

    wrong_size = setup.ModelFile("test", "https://invalid", target, len(payload) + 1, digest, "MIT")
    assert setup.is_verified(wrong_size) is False

    unpinned = setup.ModelFile("test", "https://invalid", target, -1, None, "MIT")
    assert setup.is_verified(unpinned) is True

    missing = setup.ModelFile("test", "https://invalid", tmp_path / "nope.bin", 1, digest, "MIT")
    assert setup.is_verified(missing) is False


def test_default_data_root_points_at_localappdata_sora() -> None:
    root = default_data_root()
    assert root.name == "SORA"
