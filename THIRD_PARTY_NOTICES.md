# 同梱物と利用条件（配布前に確認すること）

Local Transcript は、音声・本文を外部に送らず、この PC の中で文字起こし・翻訳・要約を行います。
初回のモデル準備（利用者が「一括取得」を押したとき）を除き、ネットワークに接続しません。

以下は同梱・取得するソフトウェアとモデルの一覧です。仕様書 第10章のとおり、**配布前に各配布元で最新の利用条件を確認してください**。
（この一覧は作成時点の確認であり、法的な助言ではありません。）

## 同梱するモデル

| モデル | 用途 | 配布元 | 利用条件 |
|---|---|---|---|
| OPUS-MT ja-en（CTranslate2 形式に変換） | 翻訳 日→英 | Helsinki-NLP/opus-mt-ja-en | CC BY 4.0（表示が必要） |
| M2M-100 418M（CTranslate2 INT8） | 翻訳 英→日 | [facebook/m2m100_418M](https://huggingface.co/facebook/m2m100_418M)・[変換版](https://huggingface.co/mydubber-org/m2m100-418M-ct2-int8) | MIT（モデル内 LICENSE を同梱） |
| OPUS-MT en-jap（従来版） | 翻訳 英→日 | Helsinki-NLP/opus-mt-en-jap | CC BY 4.0（表示が必要） |
| Haas-ja v1.0（sherpa-onnx 形式・int8） | 文字起こし 日本語 | Third Intelligence（変換・配布: k2-fsa/sherpa-onnx） | Apache License 2.0 |
| pyannote segmentation 3.0（ONNX） | 話者分離（区切り） | pyannote/segmentation-3.0（変換・配布: k2-fsa/sherpa-onnx） | MIT |
| 3D-Speaker CAM++ 16k common advanced（ONNX） | 話者分離（声の特徴） | modelscope/3D-Speaker（変換・配布: k2-fsa/sherpa-onnx） | Apache License 2.0 |
| Silero VAD（faster-whisper に同梱） | 発話検出 | snakers4/silero-vad | MIT |

OPUS-MT: Jörg Tiedemann and Santhosh Thottingal, "OPUS-MT — Building open translation services for the World", EAMT 2020.

## 初回に取得するモデル（同梱しない）

| モデル | 用途 | 配布元 | 容量 | 利用条件 |
|---|---|---|---|---|
| faster-whisper small | 文字起こし | Systran/faster-whisper-small（OpenAI Whisper の変換） | 約 480 MB | MIT |
| Qwen3-4B Q4_K_M（GGUF） | 要約 | Qwen/Qwen3-4B-GGUF | 約 2.5 GB | Apache License 2.0 |

## 同梱するソフトウェア

| ソフトウェア | 利用条件 |
|---|---|
| .NET ランタイム・WPF | MIT |
| NAudio | MIT |
| Python ランタイム（python.org の埋め込み用配布物） | PSF License |
| Visual C++ ランタイム（msvcp140.dll など） | Microsoft Visual C++ 再頒布可能パッケージの使用許諾 |
| faster-whisper | MIT |
| CTranslate2 | MIT |
| ONNX Runtime | MIT |
| sherpa-onnx | Apache License 2.0 |
| PyAV / FFmpeg（PyAV のバイナリに含まれる） | BSD-3-Clause / LGPL 2.1 以降（確認要: 同梱ビルドの構成） |
| SentencePiece | Apache License 2.0 |
| tokenizers / huggingface_hub | Apache License 2.0 |
| NumPy | BSD-3-Clause |
| llama.cpp / llama-cpp-python | MIT |

各ソフトウェアのライセンス文は、インストール先の `engine\_internal` 内の各パッケージ（`*.dist-info`）に含まれます。
