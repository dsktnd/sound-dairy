# Local Transcript（Windows 画面アプリ）

仕様書 DEV-01 の「画面・音声取得」を担う C#／WPF アプリの骨組みです。
文字起こし・翻訳・要約は、リポジトリ直下の処理エンジン（`sound-dairy serve`）を子プロセスとして起動し、
標準入出力の JSON Lines で操作します。

```
LocalTranscript.sln
├─ src/LocalTranscript.Core    画面に依存しない部分（net8.0。Linux でもビルド・試験できる）
│   ├─ Engine/                 処理プロセスの起動・JSON Lines の送受信（EngineClient）
│   ├─ Audio/                  WASAPI の音声 → 16 kHz・モノラル・16 bit 変換
│   └─ ViewModels/             リアルタイム／録音済みファイル／履歴／設定
├─ src/LocalTranscript.App     WPF の画面・WASAPI 取得（NAudio）・タスクトレイ（net8.0-windows）
└─ tests/LocalTranscript.Core.Tests
```

## 動かし方（開発時、Windows）

```powershell
# 1. 処理エンジン（リポジトリ直下）
python -m venv .venv; .venv\Scripts\activate
pip install -e ".[summary,convert]"
sound-dairy models --download

# 2. 画面アプリ
cd app
dotnet run --project src/LocalTranscript.App -- --python ..\.venv\Scripts\python.exe

# モデルなしで画面だけ試す（音量で発話を判定し、決まった文を返すデモ）
dotnet run --project src/LocalTranscript.App -- --python ..\.venv\Scripts\python.exe --demo
```

起動引数: `--python <パス>`（使う Python）、`--demo`、`--home <データの場所>`。
exe と同じフォルダーに `portable.txt` があればポータブル版として動き、データを `data\` に置きます（`--home` が優先）。
配布版（ポータブル版・インストーラー）では同梱の `engine\python.exe`（Python 公式の埋め込み用配布物）を使うため、`--python` は不要です。作り方はリポジトリ直下の README「配布物の作成」を参照してください。

## 画面と仕様の対応

| 画面 | 内容 | 仕様 |
|---|---|---|
| リアルタイム | 記録名・入力モード・入力ごとの翻訳方向と機器・音量メーター・検出状態、開始／一時停止・再開／停止／入力別ミュート、機器テスト、経過時間・区間番号・次の区切りまでの時間、本文（時刻・入力元・原文・訳文、「認識中」「暫定」「翻訳中」「再試行」）、表示切替（原文＋訳文／訳文のみ／原文のみ）、過去の行を読んでいる間は自動スクロールを止めて「最新へ」、保存先・直近の保存時刻・処理遅延・エラー | UI-01, IN-01, TR-02 |
| 録音済みファイル | 選択・ドラッグ＆ドロップ、形式の確認、翻訳方向、進捗（再生位置と％）、キャンセル、完了後に履歴で開く | UI-02 |
| 履歴 | 日付順の一覧と検索、区間別の本文・対訳・要約、要約の時刻から本文へ移動、全文コピー・再出力・要約の再実行・削除（生成ファイルを確認してから）、言語を直して再翻訳（右クリック） | UI-03, OUT-03 |
| 設定 | 区切り間隔、翻訳方向、保存先、発話検出の感度、文字起こしモデル | UI-03, RT-02 |
| モデル | モデルごとの容量・配布元・導入状況、一括取得（確認してから別プロセスで取得）、フォルダーから導入。文字起こしモデルがなければ起動時にこのタブを開く | DEV-01, F-05 |

- 起動直後は「停止中」で、「開始」するまでマイクを開きません。一時停止・停止のときは入力を解放します。機器テストも、利用者が操作したときだけ入力を開きます。
- 記録中は、最小化してもタスクトレイに状態を表示します。
- マイクは WASAPI（共有モード）で、PC 再生音は選択した出力機器のループバックで取得します。原音は保存しません。

## 試験

```bash
dotnet test        # 音声変換・本文の更新規則・操作の流れ、デモエンジンとの結合
```

Linux では WPF の画面はビルドだけ確認できます（`EnableWindowsTargeting`）。Microsoft 版の .NET SDK が必要です。
