"""モデルの準備（F-05, DEV-01）。

初回だけ配布元から取得し、以後はローカルのパスから読み込む。通常利用時は更新確認もしない。
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import List

from .settings import JA_MODEL_FOLDER, Settings

M2M_FOLDER = "m2m100-418M-ct2-int8"
M2M_REVISION = "71ff251591f41fa743595db5577a144460d77296"
M2M_FILES = ("config.json", "shared_vocabulary.json", "sentencepiece.bpe.model", "model.bin")
SHERPA_RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models"
_SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download"
# 話者分離: 区切り（pyannote segmentation 3.0、MIT）と声の特徴（3D-Speaker CAM++、Apache-2.0）
DIAR_SEGMENTATION_URL = f"{_SHERPA}/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2"
DIAR_EMBEDDING_URL = (f"{_SHERPA}/speaker-recongition-models/"
                      "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx")


@dataclass
class ModelSpec:
    key: str
    purpose: str
    folder: str  # models_dir 内の保存名
    repo: str  # 配布元（Hugging Face）
    size: str
    kind: str  # whisper / opus / m2m / gguf / sherpa / diar
    filename: str = ""
    url: str = ""  # Hugging Face 以外の配布元（sherpa-onnx の公式リリース）


def m2m_installed(folder: Path) -> bool:
    return all((folder / f).is_file() for f in M2M_FILES)


def m2m_spec() -> ModelSpec:
    return ModelSpec("en-ja", "翻訳 英→日", M2M_FOLDER, "mydubber-org/m2m100-418M-ct2-int8",
                     "約 460 MB", "m2m")


def english_translation(s: Settings) -> ModelSpec:
    # 既存の導入先と明示的なカスタムパスは引き続き利用する。
    if s.mt_en_ja != "opus-mt-en-jap" or (
        not m2m_installed(s.resolve_model(M2M_FOLDER)) and opus_installed(s.resolve_model(s.mt_en_ja))
    ):
        return ModelSpec("en-ja", "翻訳 英→日（従来版）", s.mt_en_ja,
                         "Helsinki-NLP/opus-mt-en-jap", "約 80 MB（変換後）", "opus")
    return m2m_spec()


def model_specs(s: Settings) -> List[ModelSpec]:
    whisper = s.whisper_model
    return [
        ModelSpec("asr", "文字起こし", f"faster-whisper-{whisper}" if "/" not in whisper and not Path(whisper).is_absolute() else whisper,
                  f"Systran/faster-whisper-{whisper}", "約 480 MB（small）", "whisper"),
        ModelSpec("asr-ja", "文字起こし 日本語（高速）", s.ja_model or JA_MODEL_FOLDER, "k2-fsa/sherpa-onnx（Haas-ja v1.0）",
                  "約 660 MB", "sherpa", url=f"{SHERPA_RELEASE}/{JA_MODEL_FOLDER}.tar.bz2"),
        ModelSpec("diar", "話者分離（ファイル）", s.diarize_model, "pyannote segmentation 3.0 ＋ 3D-Speaker CAM++",
                  "約 35 MB", "diar", url=DIAR_EMBEDDING_URL),
        ModelSpec("ja-en", "翻訳 日→英", s.mt_ja_en, "Helsinki-NLP/opus-mt-ja-en", "約 80 MB（変換後）", "opus"),
        english_translation(s),
        ModelSpec("summary", "要約", s.llm_model, "Qwen/Qwen3-4B-GGUF", "約 2.5 GB", "gguf",
                  filename="Qwen3-4B-Q4_K_M.gguf"),
    ]


def model_path(s: Settings, spec: ModelSpec) -> Path:
    return s.resolve_model(spec.folder)


def is_bundled(s: Settings, spec: ModelSpec) -> bool:
    from .settings import bundled_models_path

    b = bundled_models_path()
    return b is not None and model_path(s, spec).parent == b


def opus_installed(folder: Path) -> bool:
    return all((folder / f).is_file() for f in ("model.bin", "source.spm", "target.spm"))


def is_installed(s: Settings, spec: ModelSpec) -> bool:
    p = model_path(s, spec)
    if spec.kind == "gguf":
        return p.is_file()
    if spec.kind == "m2m":
        return m2m_installed(p)
    if spec.kind == "opus":
        return opus_installed(p)
    if spec.kind == "sherpa":
        return sherpa_installed(p)
    if spec.kind == "diar":
        from .diarize import is_installed as diar_installed

        return diar_installed(p)
    return (p / "model.bin").exists()


def whisper_model_arg(s: Settings) -> str:
    """ローカルに置いたモデルがあればそのパス、なければ名前（キャッシュから読む）。"""
    spec = model_specs(s)[0]
    p = model_path(s, spec)
    if (p / "model.bin").exists():
        return str(p)
    return s.whisper_model


def sherpa_installed(folder: Path) -> bool:
    from .asr_ja import describe_model

    try:
        describe_model(folder)
        return True
    except (FileNotFoundError, OSError):
        return False


def _download_sherpa(spec: ModelSpec, dest: Path, log=print) -> None:
    """sherpa-onnx の公式リリースから tar.bz2 を取り、展開してから dest に置く（途中で止まっても壊れたまま残さない）。"""
    import tarfile
    import tempfile
    import urllib.request

    with tempfile.TemporaryDirectory(prefix="sherpa-", dir=str(dest.parent)) as work:
        arc = Path(work) / "model.tar.bz2"
        with urllib.request.urlopen(spec.url, timeout=60) as r, open(arc, "wb") as f:
            total, got, last = int(r.headers.get("Content-Length") or 0), 0, -1
            while chunk := r.read(1 << 20):
                f.write(chunk)
                got += len(chunk)
                pct = got * 100 // total if total else -1
                if pct >= 0 and pct // 10 != last:
                    last = pct // 10
                    log(f"  {pct}%（{got / 1e6:.0f} / {total / 1e6:.0f} MB）")
        log("  展開中")
        out = Path(work) / "out"
        with tarfile.open(arc) as tar:
            tar.extractall(out, filter="data")
        arc.unlink()
        dirs = [d for d in out.iterdir() if d.is_dir()]
        src = dirs[0] if len(dirs) == 1 and not any(out.glob("*.onnx")) else out
        for junk in ("test_wavs",):  # 動作確認用の音声は不要
            shutil.rmtree(src / junk, ignore_errors=True)
        if not sherpa_installed(src):
            raise RuntimeError(f"取得したモデルの形式が想定と違います: {spec.url}")
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(src), str(dest))


def _fetch(url: str, dest: Path, log=print) -> None:
    import urllib.request

    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        total, got, last = int(r.headers.get("Content-Length") or 0), 0, -1
        while chunk := r.read(1 << 20):
            f.write(chunk)
            got += len(chunk)
            pct = got * 100 // total if total else -1
            if pct >= 0 and pct // 25 != last:
                last = pct // 25
                log(f"  {pct}%（{got / 1e6:.0f} / {total / 1e6:.0f} MB）")


def _download_diar(dest: Path, log=print) -> None:
    """話者分離の 2 つのモデルを取り、1 つのフォルダーにまとめる（途中で止まっても壊れたまま残さない）。"""
    import tarfile
    import tempfile

    from .diarize import EMBEDDING_FILE, SEGMENTATION_FILE, is_installed as diar_installed

    with tempfile.TemporaryDirectory(prefix="diar-", dir=str(dest.parent)) as work:
        w = Path(work)
        out = w / "model"
        out.mkdir()
        log("  区切りのモデル（pyannote segmentation 3.0）")
        _fetch(DIAR_SEGMENTATION_URL, w / "seg.tar.bz2", log)
        with tarfile.open(w / "seg.tar.bz2") as tar:
            tar.extractall(w / "seg", filter="data")
        seg = next((w / "seg").rglob("model.onnx"), None)
        if seg is None:
            raise RuntimeError("区切りのモデルの形式が想定と違います")
        shutil.copy2(seg, out / SEGMENTATION_FILE)
        lic = seg.parent / "LICENSE"
        if lic.exists():
            shutil.copy2(lic, out / "LICENSE-segmentation.txt")
        log("  声の特徴のモデル（3D-Speaker CAM++）")
        _fetch(DIAR_EMBEDDING_URL, out / EMBEDDING_FILE, log)
        (out / "README.txt").write_text(
            "話者分離のモデル\n"
            f"- {SEGMENTATION_FILE}: pyannote segmentation 3.0（MIT）。sherpa-onnx の配布物\n"
            f"- {EMBEDDING_FILE}: 3D-Speaker CAM++ 16k common advanced（Apache-2.0）。sherpa-onnx の配布物\n",
            encoding="utf-8")
        if not diar_installed(out):
            raise RuntimeError("話者分離のモデルを用意できませんでした")
        if dest.exists():
            shutil.rmtree(dest)
        shutil.move(str(out), str(dest))


def download(s: Settings, spec: ModelSpec, log=print) -> Path:
    """配布元から取得する。OPUS-MT は CTranslate2 形式へ変換する（transformers が必要）。"""
    dest = s.models_path() / spec.folder  # 取得先は常に利用者のモデルフォルダー
    dest.parent.mkdir(parents=True, exist_ok=True)
    log(f"取得中: {spec.purpose} {spec.repo} → {dest}")
    if spec.kind in ("sherpa", "diar") and is_installed(s, spec):
        log(f"  {spec.purpose} は導入済みです")
        return model_path(s, spec)
    if spec.kind == "diar":
        _download_diar(dest, log)
    elif spec.kind == "sherpa":
        _download_sherpa(spec, dest, log)
    elif spec.kind == "m2m":
        from huggingface_hub import snapshot_download

        snapshot_download(spec.repo, revision=M2M_REVISION, local_dir=str(dest),
                          allow_patterns=[*M2M_FILES, "LICENSE", "README.md"])
        if not m2m_installed(dest) or not (dest / "LICENSE").is_file():
            raise RuntimeError(f"英日翻訳モデルのファイルが不足しています: {dest}")
    elif spec.kind == "whisper":
        from huggingface_hub import snapshot_download

        snapshot_download(spec.repo, local_dir=str(dest))
    elif spec.kind == "gguf":
        from huggingface_hub import hf_hub_download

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

        from huggingface_hub import snapshot_download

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
        folders = [m.folder]
        if m.key == "en-ja" and s.mt_en_ja == "opus-mt-en-jap":
            folders = [M2M_FOLDER, s.mt_en_ja]
        candidates = [path for name in folders
                      for path in (src / name, src / "models" / name)]
        if src.name in folders:
            candidates.insert(0, src)
        found = next((c for c in candidates if c.exists()), None)
        if found is None:
            continue
        dest = s.models_path() / (found.name if len(folders) > 1 else m.folder)
        dest.parent.mkdir(parents=True, exist_ok=True)
        log(f"導入中: {m.purpose} {found} → {dest}")
        if found.is_dir():
            shutil.copytree(found, dest, dirs_exist_ok=True)
        else:
            shutil.copy2(found, dest)
        if m.key == "en-ja":
            valid = m2m_installed(dest) if found.name == M2M_FOLDER else opus_installed(dest)
        else:
            valid = is_installed(s, m)
        if valid:
            done.append(m.key)
        else:
            log(f"  形式が正しくありません: {found}")
    return done
