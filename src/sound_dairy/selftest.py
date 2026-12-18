"""同梱版（exe）の自己診断。必要なライブラリとモデル以外の部品が読み込めるかを確かめる。

ネットワークには接続しない。`sound-dairy selftest` の終了コードが 0 なら合格。
"""

from __future__ import annotations

import tempfile
import wave
from pathlib import Path
from typing import Callable, List, Tuple

import numpy as np


def _vad() -> str:
    from .settings import VadSettings
    from .vad import Segmenter, SileroVad

    chunks = []
    seg = Segmenter("mic", SileroVad(), VadSettings(), chunks.append)
    seg.feed(np.zeros(16000 * 3, dtype=np.float32))
    assert chunks == [], "無音で発話を検出しました"
    return "Silero VAD（同梱 ONNX）"


def _audio() -> str:
    from .audio_io import iter_pcm, probe

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "tone.wav"
        with wave.open(str(p), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(44100)
            t = np.arange(44100) / 44100
            x = (0.3 * np.sin(2 * np.pi * 440 * t) * 32767).astype("<i2")
            w.writeframes(np.repeat(x, 2).tobytes())
        info = probe(p)
        n = sum(len(b) for b in iter_pcm(p))
        assert abs(info.duration - 1.0) < 0.05 and abs(n - 16000) < 200, (info.duration, n)
    return "音声デコード（PyAV）"


def _ct2() -> str:
    import ctranslate2

    return f"CTranslate2 {ctranslate2.__version__}（CPU {ctranslate2.get_cuda_device_count() and 'GPU' or 'のみ'}）"


def _whisper() -> str:
    import faster_whisper  # noqa: F401

    return "faster-whisper"


def _sherpa() -> str:
    """日本語専用モデルの実行部品。モデルがあれば実際に 1 秒の音を認識させる（同梱版の結合確認）。"""
    import sherpa_onnx

    from .models import sherpa_installed
    from .settings import Settings

    path = Settings.load().ja_model_path()
    if not sherpa_installed(path):
        return f"sherpa-onnx {sherpa_onnx.__version__}（日本語専用モデルは未導入）"
    from .asr_ja import SherpaJaAsr

    t = np.arange(16000) / 16000
    SherpaJaAsr(path).transcribe((0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), "ja")
    msg = f"sherpa-onnx {sherpa_onnx.__version__}（日本語専用モデルで認識できました"
    from .diarize import SpeakerDiarizer, is_installed as diar_installed

    diar = Settings.load()
    folder = diar.resolve_model(diar.diarize_model)
    if diar_installed(folder):
        noise = np.random.default_rng(0).normal(0, 0.05, 16000 * 3).astype(np.float32)
        SpeakerDiarizer(folder).process(noise)
        msg += "・話者分離を実行できました"
    return msg + "）"


def _spm() -> str:
    import sentencepiece  # noqa: F401

    return "SentencePiece"


def _sqlite() -> str:
    from .store import Store

    with tempfile.TemporaryDirectory() as d:
        s = Store(Path(d) / "t.sqlite3")
        s.close()
    return "SQLite"


def _llama() -> str:
    import llama_cpp

    return f"llama.cpp {getattr(llama_cpp, '__version__', '')}"


def _web() -> str:
    from importlib import resources

    names = ("index.html", "app.js", "style.css")
    missing = [n for n in names if not resources.files("sound_dairy").joinpath("web", n).is_file()]
    if missing:
        raise FileNotFoundError("画面のファイルがありません: " + ", ".join(missing))
    return "画面（ブラウザ）のファイル"


def _capture() -> str:
    import soundcard  # noqa: F401  Windows では WASAPI（マイク・PC 再生音のループバック）

    return f"音声の取得 soundcard {getattr(soundcard, '__version__', '')}"


CHECKS: List[Tuple[str, Callable[[], str], bool]] = [
    ("vad", _vad, True),
    ("audio", _audio, True),
    ("ct2", _ct2, True),
    ("whisper", _whisper, True),
    ("spm", _spm, True),
    ("sqlite", _sqlite, True),
    ("llama", _llama, False),  # 要約。なければ要約だけが使えない
    ("web", _web, True),
    ("sherpa", _sherpa, False),  # 日本語専用モデル。配布版では --require-ja で必須
    ("capture", _capture, False),  # ライブ記録の音声取得（ブラウザ版）。配布版では --require-capture で必須
]


def run(log=print, require_llama: bool = False, require_capture: bool = False, require_ja: bool = False) -> int:
    failed = 0
    for key, fn, required in CHECKS:
        required = required or (key == "llama" and require_llama) or (key == "capture" and require_capture) \
            or (key == "sherpa" and require_ja)
        try:
            log(f"[OK] {fn()}")
        except Exception as e:  # noqa: BLE001
            mark = "NG" if required else "--"
            log(f"[{mark}] {key}: {type(e).__name__}: {e}")
            failed += int(required)
    from .models import status
    from .settings import Settings

    for m in status(Settings.load()):
        log(f"[{'OK' if m['installed'] else '--'}] モデル {m['key']}: {m['path']}"
            + ("（同梱）" if m["bundled"] else ""))
    return 1 if failed else 0
