"""モデルの準備（F-05, DEV-01）。

初回だけ配布元から取得し、以後はローカルのパスから読み込む。通常利用時は更新確認もしない。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List

from .settings import Settings


@dataclass
class ModelSpec:
    key: str
    purpose: str
    folder: str  # models_dir 内の保存名
    repo: str  # 配布元（Hugging Face）
    size: str
    kind: str  # whisper / opus / gguf
    filename: str = ""


def model_specs(s: Settings) -> List[ModelSpec]:
    whisper = s.whisper_model
    return [
        ModelSpec("asr", "文字起こし", f"faster-whisper-{whisper}" if "/" not in whisper and not Path(whisper).is_absolute() else whisper,
                  f"Systran/faster-whisper-{whisper}", "約 480 MB（small）", "whisper"),
        ModelSpec("ja-en", "翻訳 日→英", s.mt_ja_en, "Helsinki-NLP/opus-mt-ja-en", "約 80 MB（変換後）", "opus"),
        ModelSpec("en-ja", "翻訳 英→日", s.mt_en_ja, "Helsinki-NLP/opus-mt-en-jap", "約 80 MB（変換後）", "opus"),
        ModelSpec("summary", "要約", s.llm_model, "Qwen/Qwen3-4B-GGUF", "約 2.5 GB", "gguf",
                  filename="Qwen3-4B-Q4_K_M.gguf"),
    ]


def model_path(s: Settings, spec: ModelSpec) -> Path:
    return s.resolve_model(spec.folder)


def is_installed(s: Settings, spec: ModelSpec) -> bool:
    p = model_path(s, spec)
    if spec.kind == "gguf":
        return p.is_file()
    if spec.kind == "opus":
        return (p / "model.bin").exists() and (p / "source.spm").exists()
    return (p / "model.bin").exists()


def whisper_model_arg(s: Settings) -> str:
    """ローカルに置いたモデルがあればそのパス、なければ名前（キャッシュから読む）。"""
    spec = model_specs(s)[0]
    p = model_path(s, spec)
    if (p / "model.bin").exists():
        return str(p)
    return s.whisper_model


def download(s: Settings, spec: ModelSpec, log=print) -> Path:
    """配布元から取得する。OPUS-MT は CTranslate2 形式へ変換する（transformers が必要）。"""
    from huggingface_hub import hf_hub_download, snapshot_download

    dest = model_path(s, spec)
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"取得中: {spec.purpose} {spec.repo} → {dest}")
    if spec.kind == "whisper":
        snapshot_download(spec.repo, local_dir=str(dest))
    elif spec.kind == "gguf":
        hf_hub_download(spec.repo, spec.filename, local_dir=str(dest.parent))
        got = dest.parent / spec.filename
        if got != dest:
            shutil.move(str(got), str(dest))
    else:
        try:
            from ctranslate2.converters import TransformersConverter
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("ctranslate2 が必要です") from e
        try:
            import transformers  # noqa: F401
        except ImportError as e:
            raise RuntimeError(
                "OPUS-MT の変換には transformers と torch が必要です（pip install 'sound-dairy[convert]'）"
            ) from e
        src = Path(snapshot_download(spec.repo))
        TransformersConverter(str(src), copy_files=["source.spm", "target.spm"]).convert(
            str(dest), quantization="int8", force=True
        )
    return dest
