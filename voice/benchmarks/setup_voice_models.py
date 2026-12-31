"""Setup-time downloader for V0 voice models (explicit, never at runtime).

Downloads into deterministic local paths under ``%LOCALAPPDATA%\\SORA\\models``:

  * whisper.cpp ``ggml-base.en.bin`` (MIT)
  * F5-TTS v1 Base checkpoint (CC-BY-NC-4.0)
  * Vocos mel-24khz vocoder config + weights (MIT)

Downloads are resumable (HTTP Range) and verified against the pinned SHA-256
and byte size before the file is moved into place. Existing verified files are
reused without network access. Run once while online; the Voice Worker and
benchmarks then load from these local files only.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SORA"


@dataclass(frozen=True)
class ModelFile:
    label: str
    url: str
    destination: Path
    size: int
    sha256: str | None
    license: str


def model_files(data_root: Path, whisper: str = "base.en") -> list[ModelFile]:
    models = data_root / "models"
    whisper_dir = models / "whisper"
    f5_dir = models / "f5tts"
    return [
        ModelFile(
            label=f"whisper.cpp {whisper}",
            url=f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-{whisper}.bin",
            destination=whisper_dir / f"ggml-{whisper}.bin",
            size=147_964_211 if whisper == "base.en" else -1,
            sha256=(
                "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002"
                if whisper == "base.en"
                else None
            ),
            license="MIT (whisper.cpp and ggml weights)",
        ),
        ModelFile(
            label="F5-TTS F5TTS_v1_Base checkpoint",
            url="https://huggingface.co/SWivid/F5-TTS/resolve/main/F5TTS_v1_Base/model_1250000.safetensors",
            destination=f5_dir / "F5TTS_v1_Base" / "model_1250000.safetensors",
            size=1_348_435_761,
            sha256="670900fd14e6c458b95da6e9ed317cdb20dbaf7a1c02ac06a05475a9d32b6a38",
            license="CC-BY-NC-4.0 (non-commercial; review before commercial distribution)",
        ),
        ModelFile(
            label="Vocos mel-24khz config",
            url="https://huggingface.co/charactr/vocos-mel-24khz/resolve/main/config.yaml",
            destination=f5_dir / "vocos-mel-24khz" / "config.yaml",
            size=461,
            sha256="da9033922f969a47f0c160010226919e59f27761fd5066f3828d46de6650b0fc",
            license="MIT",
        ),
        ModelFile(
            label="Vocos mel-24khz weights",
            url="https://huggingface.co/charactr/vocos-mel-24khz/resolve/main/pytorch_model.bin",
            destination=f5_dir / "vocos-mel-24khz" / "pytorch_model.bin",
            size=54_365_991,
            sha256="97ec976ad1fd67a33ab2682d29c0ac7df85234fae875aefcc5fb215681a91b2a",
            license="MIT",
        ),
    ]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(4 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def is_verified(spec: ModelFile) -> bool:
    if not spec.destination.is_file():
        return False
    if spec.size >= 0 and spec.destination.stat().st_size != spec.size:
        return False
    if spec.sha256 is not None and sha256_file(spec.destination) != spec.sha256:
        return False
    return True


def download(spec: ModelFile, retries: int = 12) -> None:
    destination = spec.destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    if is_verified(spec):
        print(f"[setup] {spec.label}: already verified ({spec.destination})")
        return
    if destination.is_file() and spec.size >= 0 and destination.stat().st_size > spec.size:
        destination.unlink()
    partial = destination.with_name(destination.name + ".part")
    if destination.is_file() and not partial.is_file():
        # Reuse an existing full-size download from an interrupted setup.
        if spec.size < 0 or destination.stat().st_size < spec.size:
            destination.rename(partial)

    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            existing = partial.stat().st_size if partial.is_file() else 0
            request = urllib.request.Request(spec.url)
            if existing:
                request.add_header("Range", f"bytes={existing}-")
            with urllib.request.urlopen(request, timeout=60) as response:
                mode = "ab" if existing and response.status == 206 else "wb"
                if mode == "wb":
                    existing = 0
                total = spec.size if spec.size >= 0 else existing + int(
                    response.headers.get("Content-Length", 0)
                )
                started = time.monotonic()
                last_report = started
                downloaded = existing
                with partial.open(mode) as handle:
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if now - last_report >= 15.0:
                            elapsed = now - started
                            rate = (downloaded - existing) / max(elapsed, 1e-6) / 1e6
                            print(
                                f"[setup] {spec.label}: {downloaded / 1e6:.1f} / {total / 1e6:.1f} MB "
                                f"({rate:.2f} MB/s)",
                                flush=True,
                            )
                            last_report = now
            if spec.size >= 0 and partial.stat().st_size != spec.size:
                raise IOError(
                    f"size mismatch: got {partial.stat().st_size}, expected {spec.size}"
                )
            if spec.sha256 is not None:
                print(f"[setup] {spec.label}: verifying SHA-256...", flush=True)
                actual = sha256_file(partial)
                if actual != spec.sha256:
                    partial.unlink()
                    raise IOError(f"SHA-256 mismatch: got {actual}, expected {spec.sha256}")
            shutil.move(str(partial), str(destination))
            print(
                f"[setup] {spec.label}: {destination} ({destination.stat().st_size / 1e6:.1f} MB) "
                f"[{spec.license}]",
                flush=True,
            )
            return
        except (urllib.error.URLError, IOError, OSError) as error:
            last_error = error
            wait = min(30, 5 * attempt)
            print(
                f"[setup] {spec.label}: attempt {attempt}/{retries} failed ({error}); retrying in {wait}s",
                flush=True,
            )
            time.sleep(wait)
    raise RuntimeError(f"Could not download {spec.label}: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default=str(DEFAULT_DATA))
    parser.add_argument("--whisper", default="base.en", help="whisper.cpp model name, or 'none'")
    parser.add_argument("--skip-f5", action="store_true")
    args = parser.parse_args()

    data_root = Path(args.data_root)
    specs = model_files(data_root, args.whisper)
    for spec in specs:
        if args.skip_f5 and "F5" in spec.label:
            continue
        if args.skip_f5 and "Vocos" in spec.label:
            continue
        if args.whisper.lower() == "none" and "whisper" in spec.label:
            continue
        download(spec)
    print("[setup] voice models ready (runtime loads from these local files only)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
