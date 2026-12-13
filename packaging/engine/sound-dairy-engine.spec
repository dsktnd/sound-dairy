# -*- mode: python ; coding: utf-8 -*-
# 処理エンジンを 1 フォルダーにまとめる（利用者に Python 環境の構築を求めない: DEV-01）。
#   pyinstaller packaging/engine/sound-dairy-engine.spec --noconfirm
# 出力: dist/sound-dairy-engine/sound-dairy-engine(.exe)
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

datas, binaries, hiddenimports = [], [], []
# ネイティブライブラリ・同梱データ（Silero VAD の ONNX など）をまとめて取り込む
for pkg in ("ctranslate2", "faster_whisper", "onnxruntime", "av", "sentencepiece", "tokenizers", "huggingface_hub"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h
try:  # 要約（llama.cpp）。入っていなければ要約だけ使えない版になる
    d, b, h = collect_all("llama_cpp")
    datas += d
    binaries += b
    hiddenimports += h
except Exception:
    print("注意: llama_cpp が見つからないため、要約なしで同梱します")
hiddenimports += collect_submodules("sound_dairy")

a = Analysis(
    [os.path.join(SPECPATH, "entry.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=[
        # 変換用・開発用で、配布版には不要なもの
        "torch", "transformers", "tensorflow", "soundcard", "pytest",
        "tkinter", "matplotlib", "IPython", "notebook",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sound-dairy-engine",
    console=True,  # 画面アプリは CreateNoWindow で起動するため、ウィンドウは出ない
    upx=False,
    version=os.environ.get("ENGINE_VERSION_FILE") or None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="sound-dairy-engine", upx=False)
