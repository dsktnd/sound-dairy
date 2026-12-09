# sound-dairy

音声ファイルを **ローカル（オフライン）で** 文字起こしする CLI ツールです。
[faster-whisper](https://github.com/SYSTRAN/faster-whisper)（OpenAI Whisper の高速実装）を使い、
音声データを外部サービスへ送信せずに処理します。GPU がなくても CPU で動作します。

## インストール

Python 3.9 以上が必要です。

```bash
git clone <this repo> && cd sound-dairy
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

## 使い方

```bash
# 1ファイルを文字起こし（音声と同じ場所に recording.txt を出力）
sound-dairy recording.m4a

# 日本語を指定し、字幕 (srt) とテキストを出力
sound-dairy recording.m4a -l ja -f txt,srt

# フォルダ内の音声をまとめて処理し、transcripts/ に全形式で出力
sound-dairy ~/Voice\ Memos -l ja -f all -o transcripts

# 精度重視（重い）
sound-dairy meeting.mp3 -l ja -m large-v3-turbo
```

対応入力: wav / mp3 / m4a / aac / flac / ogg / opus / wma / webm / mp4 / mov / mkv
（ディレクトリ指定時はサブフォルダも再帰的に探索します）

出力形式 (`-f`): `txt`, `srt`, `vtt`, `json`（カンマ区切りで複数指定、`all` で全部）

出力済みのファイルは自動でスキップするので、同じフォルダに何度実行しても新しい音声だけが処理されます（`--overwrite` で再処理）。

### 主なオプション

| オプション | 説明 |
|---|---|
| `-m, --model` | `tiny` / `base` / `small`(既定) / `medium` / `large-v3` / `large-v3-turbo`、またはローカルのモデルディレクトリ |
| `-l, --language` | 言語コード（`ja`, `en` など）。省略時は自動判定 |
| `-o, --output-dir` | 出力先。省略時は音声と同じ場所 |
| `--device` | `auto` / `cpu` / `cuda` |
| `--compute-type` | `int8`（CPU で高速）, `float16`（GPU）など |
| `--initial-prompt` | 固有名詞や表記のヒント（例: `"株式会社サンプル、田中、佐藤"`） |
| `--no-vad` | 無音区間の除去を無効化 |
| `--model-dir` | モデルの保存先 |
| `--local-only` | ネットワークに接続せず、キャッシュ済みモデルのみ使用 |

### モデルの選び方（目安）

| モデル | サイズ | 特徴 |
|---|---|---|
| `tiny` / `base` | 〜150MB | 高速だが日本語の精度は低め |
| `small` | 約 500MB | 既定。速度と精度のバランス |
| `medium` | 約 1.5GB | 日本語でも実用的な精度 |
| `large-v3-turbo` | 約 1.6GB | 高精度かつ large-v3 より高速。GPU があればおすすめ |
| `large-v3` | 約 3GB | 最高精度、最も重い |

## オフラインについて

初回実行時のみ、モデルを Hugging Face からダウンロードします（`~/.cache/huggingface` に保存）。
以降は `--local-only` を付ければ一切ネットワークに接続せずに動作します。
音声データそのものが外部に送信されることはありません。

## 開発

```bash
pip install -e '.[dev]'
pytest
```
