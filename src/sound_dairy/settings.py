"""設定値と保存場所。

仕様書の初期値（RT-02 の発話検出、TM-01 の区切り間隔、TR-01 の翻訳方向など）をここに集める。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, List, Optional, Tuple

SAMPLE_RATE = 16000

# 入力元。ラベルは個人名ではなく入力の種類を表す（OUT-02）。
SOURCE_LABELS = {"mic": "マイク", "pc": "PC音声", "file": "音声"}
SOURCE_ORDER = {"mic": 0, "pc": 1, "file": 2}  # 同時刻はマイクを先に表示（IN-02）

# 翻訳方向（TR-01）。off は指定の認識言語で原文だけを残す。
DIRECTIONS = ("auto", "ja-en", "en-ja", "off", "off-ja", "off-en")
DIRECTION_LABELS = {
    "auto": "日英自動",
    "ja-en": "日 → 英",
    "en-ja": "英 → 日",
    "off": "翻訳オフ（言語自動）",
    "off-ja": "翻訳オフ（日本語）",
    "off-en": "翻訳オフ（英語）",
}

INTERVAL_PRESETS = (15, 30, 60, 90, 120)


def parse_direction(direction: str) -> Tuple[Optional[str], bool]:
    """翻訳方向から (認識言語, 翻訳するか) を返す。認識言語 None は日英の自動判定。"""
    if direction not in DIRECTIONS:
        raise ValueError(f"未対応の翻訳方向: {direction}（{', '.join(DIRECTIONS)}）")
    if direction == "ja-en":
        return "ja", True
    if direction == "en-ja":
        return "en", True
    if direction == "auto":
        return None, True
    if direction == "off-ja":
        return "ja", False
    if direction == "off-en":
        return "en", False
    return None, False


def other_language(lang: str) -> str:
    return "en" if lang == "ja" else "ja"


#: 配布版の engine フォルダー（Python 公式の埋め込み用配布物）に置く目印
BUNDLE_MARKER = "sound-dairy-engine.txt"


def bundled_models_path() -> Optional[Path]:
    """配布版で同梱したモデルの場所（読み取り専用）。

    配布版は <配置先>/engine/python.exe（隣に目印 sound-dairy-engine.txt）なので、その 1 つ上の models。
    """
    env = os.environ.get("SOUND_DAIRY_BUNDLED_MODELS")
    if env:
        return Path(env)
    exe_dir = Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False) or (exe_dir / BUNDLE_MARKER).is_file():
        return exe_dir.parent / "models"
    return None


#: 配布フォルダーにこのファイルがあればポータブル版（データを配布フォルダーの data に置く）
PORTABLE_MARKER = "portable.txt"


def bundle_root() -> Optional[Path]:
    """配布版の配置先（engine の 1 つ上）。開発環境では None。"""
    exe_dir = Path(sys.executable).resolve().parent
    if (exe_dir / BUNDLE_MARKER).is_file():
        return exe_dir.parent
    return None


def portable_home() -> Optional[Path]:
    """ポータブル版のデータ置き場。目印がない・書き込めない場合は None（通常の場所を使う）。"""
    root = bundle_root()
    if root is None or not (root / PORTABLE_MARKER).is_file():
        return None
    home = root / "data"
    try:
        home.mkdir(exist_ok=True)
        probe = home / f".write-test-{os.getpid()}"
        probe.write_text("")
        probe.unlink()
    except OSError:
        return None
    return home


def app_root() -> Path:
    """アプリのデータ置き場。Windows は %LOCALAPPDATA%\\LocalTranscript（ポータブル版は配布フォルダーの data）。"""
    env = os.environ.get("SOUND_DAIRY_HOME")
    if env:
        return Path(env)
    home = portable_home()
    if home is not None:
        return home
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "LocalTranscript"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "LocalTranscript"


# 日本語専用モデル（Haas-ja v1.0、Apache-2.0）。sherpa-onnx 公式の配布物をそのまま使う
JA_MODEL_FOLDER = "sherpa-onnx-nemo-haas-ja-v1.0-int8"
JA_ASR_CHOICES = ("haas", "whisper")


@dataclass
class VadSettings:
    """発話検出（RT-02, RT-03）。1フレーム = 512サンプル = 32ミリ秒。"""

    start_threshold: float = 0.60  # この確率以上が
    start_frames: int = 3  # 3回続いたら発話開始
    end_threshold: float = 0.35  # この確率未満が
    end_frames: int = 25  # 25回（約0.8秒）続いたら発話終了
    preroll_sec: float = 0.5  # 無音待機中にメモリ上で保持する直前の音
    interim_sec: float = 3.0  # 暫定文の更新間隔
    max_utterance_sec: float = 20.0  # 途切れない発話をここで途中確定
    overlap_sec: float = 1.0  # 途中確定した末尾を次の認識の文脈に使う長さ


@dataclass
class Settings:
    interval_min: int = 60  # 区切り間隔（1～240分）
    records_dir: str = ""  # 空なら <app_root>/Records
    models_dir: str = ""  # 空なら <app_root>/models
    mic_direction: str = "auto"
    pc_direction: str = "auto"
    file_direction: str = "auto"
    mic_device: Optional[str] = None
    pc_device: Optional[str] = None
    whisper_model: str = "small"  # モデル名、models_dir 内のフォルダー名、またはパス
    whisper_compute_type: str = "int8"
    cpu_threads: int = 0
    # 日本語の認識方式: "haas"（日本語専用の速いモデル。asr_ja.py）か "whisper"。
    # 英語・日英自動判定は常に Whisper。haas のモデルがなければ Whisper を使う
    ja_asr: str = "haas"
    ja_model: str = JA_MODEL_FOLDER  # 日本語専用モデル: models_dir 内のフォルダー名かパス
    # 話者分離（ファイルの文字起こし。diarize.py）
    diarize_files: bool = True  # ファイルの文字起こしで話者を分ける（モデルがあれば）
    diarize_threshold: float = 0.5  # 大きいほど話者をまとめる（少なく数える）。0.3～0.9
    diarize_model: str = "speaker-diarization"  # models_dir 内のフォルダー名かパス
    my_name: str = "自分"  # 登録した自分の声が見つかった話者に付ける名前（myvoice.py）
    # 外部デバイス（録音機など）からの自動取り込み（autoimport.py）
    auto_import: bool = True
    import_pattern: str = "TX*_MIC*_orig.wav"  # 取り込むファイル名（* は任意の文字。複数は改行か ; で区切る）
    import_speakers: str = "auto"  # auto / off / 3（人数）/ max4（上限）
    translation_interim_sec: float = 4.0  # 仮訳を要求する間隔（TR-02）
    mt_ja_en: str = "opus-mt-ja-en"
    mt_en_ja: str = "opus-mt-en-jap"
    llm_model: str = "Qwen3-4B-Q4_K_M.gguf"
    llm_threads: int = 0
    llm_ctx: int = 8192
    # 認識結果の後処理（textfix.py）
    hallucination_filter: bool = True  # 聞き間違いの定番（「ご視聴ありがとうございました」など）を捨てる
    hallucination_extra: List[str] = field(default_factory=list)  # 捨てる文句の追加分
    glossary: List[str] = field(default_factory=list)  # 音声認識のヒントにする人名・製品名・専門用語
    replacements: List[str] = field(default_factory=list)  # 「認識された語 => 正しい表記」
    vad: VadSettings = field(default_factory=VadSettings)

    def validate(self) -> None:
        if not 1 <= int(self.interval_min) <= 240:
            raise ValueError("区切り間隔は1～240分の整数で指定してください")
        for name in ("mic_direction", "pc_direction", "file_direction"):
            parse_direction(getattr(self, name))
        if not 0.1 <= float(self.diarize_threshold) <= 0.95:
            raise ValueError("話者のまとめ方（diarize_threshold）は 0.1～0.95 で指定してください")
        name = " ".join(str(self.my_name or "").split())
        if not name or len(name) > 40:
            raise ValueError("自分の表示名は 1～40 文字で指定してください")
        self.my_name = name
        from .autoimport import patterns, speaker_options

        speaker_options(self.import_speakers)
        if not patterns(self.import_pattern) or any(not p.strip("*?.") for p in patterns(self.import_pattern)):
            raise ValueError("取り込むファイル名を指定してください（例: TX*_MIC*_orig.wav）")
        if self.ja_asr not in JA_ASR_CHOICES:
            raise ValueError("日本語の認識方式は " + " / ".join(JA_ASR_CHOICES) + " のどれかです")
        for name in ("hallucination_extra", "glossary", "replacements"):
            if not isinstance(getattr(self, name), list) or not all(isinstance(x, str) for x in getattr(self, name)):
                raise ValueError(f"{name} は文字列の並びで指定してください")
        from .textfix import parse_replacements

        parse_replacements(self.replacements)  # 書き方の誤りはここで止める

    @property
    def interval_sec(self) -> float:
        return float(self.interval_min) * 60.0

    def records_path(self) -> Path:
        """記録（文字起こしのファイル）の保存先。相対パスはデータフォルダーからの位置
        （ポータブル版を USB メモリに入れて、ドライブ文字が変わっても同じ場所を指す）。"""
        if not self.records_dir:
            return app_root() / "Records"
        p = Path(os.path.expandvars(os.path.expanduser(self.records_dir.strip())))
        return p if p.is_absolute() else (app_root() / p)

    def models_path(self) -> Path:
        return Path(self.models_dir) if self.models_dir else app_root() / "models"

    def ja_model_path(self) -> Path:
        return self.resolve_model(self.ja_model or JA_MODEL_FOLDER)

    def resolve_model(self, name: str) -> Path:
        p = Path(name)
        if p.is_absolute():
            return p
        user = self.models_path() / name
        bundled = bundled_models_path()
        if not user.exists() and bundled is not None and (bundled / name).exists():
            return bundled / name
        return user

    # --- 保存・読込 ---
    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Settings":
        path = path or app_root() / "settings.json"
        s = cls()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            vad = data.pop("vad", {}) or {}
            names = {f.name for f in fields(cls)}
            for k, v in data.items():
                if k in names:
                    setattr(s, k, v)
            vnames = {f.name for f in fields(VadSettings)}
            for k, v in vad.items():
                if k in vnames:
                    setattr(s.vad, k, v)
        return s

    def save(self, path: Optional[Path] = None) -> Path:
        path = path or app_root() / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    def set_value(self, key: str, value: Any) -> None:
        """"vad.start_threshold=0.5" 形式の設定変更（CLI・画面用）。
        並びの設定は、並びそのもの・JSON の配列・改行区切りの文字列のどれでも受け付ける。"""
        target, name = (self.vad, key[4:]) if key.startswith("vad.") else (self, key)
        if not hasattr(target, name):
            raise KeyError(key)
        cur = getattr(target, name)
        if isinstance(cur, list):
            if isinstance(value, str):
                v = value.strip()
                value = json.loads(v) if v.startswith("[") else [x for x in v.splitlines() if x.strip()]
            setattr(target, name, [str(x) for x in value])
            self.validate()
            return
        if not isinstance(value, str):
            value = "" if value is None else str(value)
        if isinstance(cur, bool):
            val = value.lower() in ("1", "true", "yes", "on")
        elif isinstance(cur, int):
            val = int(value)
        elif isinstance(cur, float):
            val = float(value)
        else:
            val = None if value in ("", "none", "null") else value
        setattr(target, name, val)
        self.validate()
