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


def is_bundled(s: Settings, spec: ModelSpec) -> bool:
    from .settings import bundled_models_path

    b = bundled_models_path()
    return b is not None and model_path(s, spec).parent == b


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

    dest = s.models_path() / spec.folder  # 取得先は常に利用者のモデルフォルダー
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
        if is_installed(s, spec):
            log(f"  {spec.purpose} は導入済みです（同梱）")
            return model_path(s, spec)
        try:
            import transformers  # noqa: F401
        except ImportError as e:
            raise RuntimeError(
                "OPUS-MT の変換には transformers と torch が必要です（pip install 'sound-dairy[convert]'）"
            ) from e
        import tempfile

        with tempfile.TemporaryDirectory(prefix="opus-mt-") as work:
            src = Path(snapshot_download(spec.repo, local_dir=work))
            _legacy_to_safetensors(src, log)
            TransformersConverter(str(src), copy_files=["source.spm", "target.spm"]).convert(
                str(dest), quantization="int8", force=True
            )
    return dest


def _legacy_to_safetensors(src: Path, log=print) -> None:
    """OPUS-MT の重みは古い形式（pytorch_model.bin）だけで配布されている。新しい transformers は安全のため
    この形式を読まないので、変換の前に safetensors 形式へ書き換える（取得した作業用のコピーだけを変更）。

    古い形式の読み込みは pickle を使うため、配布元を固定した OPUS-MT（Helsinki-NLP）だけに使う。"""
    if any(src.glob("*.safetensors")):
        return
    bin_path = src / "pytorch_model.bin"
    if not bin_path.exists():
        return
    import torch
    from safetensors.torch import save_file

    log("  重みを safetensors 形式に変換中（古い配布形式のため）")
    state = torch.load(str(bin_path), map_location="cpu", weights_only=False)  # noqa: S614  配布元を固定
    # 共有している重み（埋め込みと出力層）は複製して別々に保存する（transformers が読み込み時に結び直す）
    tensors = {k: v.detach().contiguous().clone() for k, v in state.items() if hasattr(v, "detach")}
    save_file(tensors, str(src / "model.safetensors"), metadata={"format": "pt"})
    bin_path.unlink()


def status(s: Settings) -> List[dict]:
    """初回準備の画面用。容量・配布元・導入状況。"""
    return [{
        "key": m.key, "purpose": m.purpose, "size": m.size, "source": m.repo, "kind": m.kind,
        "folder": m.folder, "path": str(model_path(s, m)), "installed": is_installed(s, m),
        "bundled": is_bundled(s, m),
    } for m in model_specs(s)]


def import_from(s: Settings, src: Path, log=print) -> List[str]:
    """ローカル導入。src（またはその中の models）にある同名のフォルダー・ファイルをコピーする。"""
    src = Path(src)
    if not src.exists():
        raise FileNotFoundError(f"フォルダーが見つかりません: {src}")
    done: List[str] = []
    for m in model_specs(s):
        candidates = [src / m.folder, src / "models" / m.folder]
        if src.name == m.folder:
            candidates.insert(0, src)
        found = next((c for c in candidates if c.exists()), None)
        if found is None:
            continue
        dest = s.models_path() / m.folder
        dest.parent.mkdir(parents=True, exist_ok=True)
        log(f"導入中: {m.purpose} {found} → {dest}")
        if found.is_dir():
            shutil.copytree(found, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(found, dest)
        if is_installed(s, m):
            done.append(m.key)
        else:
            log(f"  形式が正しくありません: {found}")
    return done
