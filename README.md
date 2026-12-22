# sound-dairy

**Local Transcript** は、マイクや PC 再生音をリアルタイムで文字に起こし、日本語と英語の対訳を表示・保存します。
音声認識と翻訳は端末内の Python エンジンで行います。画面は 2 通りです。

- **ブラウザ版（`sound-dairy web`）**: 処理エンジンが PC 内だけで待ち受ける小さなサーバーを立て、画面をブラウザに表示します。
  独自の exe を使わないため Windows Defender に誤検出されにくく、ポータブル版はこちらを使います。
- **WPF 版（[`app/`](app/README.md)）**: 標準入出力の JSON Lines で処理エンジンを操作する画面アプリ（インストーラー版）。

試作・検証用の CLI も付属します。

音声や本文を外部に送りません。初回のモデル準備後は、ネット接続なしで動作します（F-05）。

[ライブ字幕の設計と検証結果](LIVE_VERIFICATION.md)

## ライブ字幕を使う

1. ブラウザ版を開き、「ライブ」で入力と翻訳方向を選びます。Windows の英語会議ではマイクを「日 → 英」、PC 音声を「英 → 日」に設定します。両方使うときはヘッドセットを推奨します。macOS はマイク入力のみです。
2. 「記録を開始」を押します。話が続くと約3秒ごとに暫定文を更新し、文末または既定で約4秒ごとに仮訳を要求します。発話が終わるか約20秒に達すると原文と訳文を確定します。実際の表示には推論時間が加わります。方向の変更は次の発話から有効です。
3. 「原文と訳文」「原文のみ」「訳文優先」から選びます。訳文優先でも翻訳中・失敗・翻訳オフの行には原文が残ります。文字は3段階で調整できます。「字幕を拡大」で設定欄を隠し、Esc で戻ります。過去の発話を読む間は自動スクロールが止まり、「最新へ」で再開します。
4. 「一時停止」は入力機器を解放します。「停止」は未処理の発話と訳を待って保存します。保存した対訳は「履歴」から確認できます。サーバーが動作中なら画面を再読み込みしても確定字幕、入力、言語、ミュート状態を復元します。

## 構成

| モジュール | 役割 | 仕様 |
|---|---|---|
| `vad.py` | Silero VAD（faster-whisper 同梱の ONNX）を 32 ms 単位で実行。無音待機、暫定・確定、20 秒での途中確定 | RT-01～03 |
| `asr.py` | faster-whisper（small・CPU INT8）。日英自動判定と「言語要確認」 | DEV-01, TR-01 |
| `asr_ja.py` | 日本語専用の速いモデル（Haas-ja、sherpa-onnx）。日本語は Haas-ja、英語・判定は Whisper に振り分け | DEV-01 |
| `bench.py` | 音声認識の速さと文字誤り率の計測（`sound-dairy bench`） | — |
| `translate.py` | 日→英は OPUS-MT、英→日は M2M-100（CTranslate2 INT8） | TR-01, TR-02 |
| `summarize.py` | llama.cpp ＋ Qwen3-4B で区間要約。待ち行列は履歴に保存し、再起動後に再開 | OUT-03 |
| `store.py` | SQLite の内部履歴。発話 ID で二重登録を防ぐ | OUT-01 |
| `output.py` | 区間ファイル・全文。一時ファイルに書いてから置き換える | OUT-01, OUT-02 |
| `pipeline.py` | 確定 → 保存 → 翻訳 → 区間を閉じる → 要約待ち（ライブ・ファイル共通） | TM-01 |
| `live.py` | 2 系統の同時入力、一時停止／ミュート、遅延時の要約保留、120 秒で自動一時停止 | IN-02, DEV-02 |
| `filejob.py` | 録音ファイルを再生位置で区切って処理。キャンセルすると「中断」、ライブ中は保留 | UI-02, UI-03 |
| `engine.py` | 全体の制御、異常終了からの復旧、JSON Lines サーバー | DEV-02 |
| `textfix.py` | 認識結果の後処理: 聞き間違いの定番の除去・置換リスト・用語集（認識のヒント） | — |
| `web.py`・`web/` | ブラウザ版の画面とサーバー（127.0.0.1 だけで待ち受け、起動ごとの合言葉で接続を制限） | UI-01～03 |
| `capture.py` | 音声取得（soundcard。Windows ではマイクと WASAPI ループバック）。ブラウザ版と CLI で使用 | IN-01 |

## ポータブル版（インストール不要）

1. GitHub の [Releases](../../releases) から **LocalTranscript-Portable-<版>.zip** をダウンロードする
   （手元で作る場合は `build\portable\LocalTranscript-Portable-<版>.zip`）
2. zip を右クリック →「プロパティ」→「許可する」にチェック（Windows の警告を減らすため）
3. デスクトップや USB メモリなど、**書き込める場所**に展開して `LocalTranscript.bat` を起動する
   （処理エンジンの黒いウィンドウが開き、画面が専用のウインドウで表示されます。終了は画面のウインドウを閉じるか、右上の「終了」）

ポータブル版は独自の exe を含みません。処理エンジンは Python 公式の配布物（PSF の署名付き `python.exe`）で動き、
画面はブラウザで表示します。処理はすべて PC 内で行い、画面は 127.0.0.1（この PC）からだけ開けます。

配布フォルダーに `portable.txt` があると、記録・履歴・設定・取得したモデルをすべて
そのフォルダーの `data\` に保存し、PC 本体（`%LOCALAPPDATA%`）には書き込みません。フォルダーごとコピーすれば
別の PC へ移せ、フォルダーごと削除すれば消えます。書き込めない場所（`C:\Program Files` など）に展開した場合は、
通常の保存先を使います。日本語の文字起こし（Haas-ja）と翻訳のモデルは同梱済みで、展開してすぐ使えます。
英語・日英自動判定の文字起こし（Whisper）と要約のモデルは、初回の「モデル」タブで取得または取り込みを行います。詳しくは同梱の「はじめにお読みください.txt」を参照してください。

## 日本語の文字起こし（日本語専用モデル）

日本語は既定で日本語専用モデル **Haas-ja v1.0**（Apache-2.0、sherpa-onnx 形式）で文字起こしします。
英語と日英の自動判定は Whisper を使います（自動判定では Whisper で言語を判定してから振り分けます）。
「設定」→「日本語の文字起こし」（`ja_asr`）で `whisper` を選ぶと、以前と同じく全部 Whisper になります。

FLEURS 日本語 40 発話での計測（GitHub の Windows 実行環境、2 コア 4 スレッド。`asr-bench` ワークフロー）:

| 方式 | 速さ（実時間比） | 1 発話の待ち時間（中央値） | 文字誤り率 |
|---|---:|---:|---:|
| Whisper small（beam 5） | 3.7 倍速 | 3.4 秒 | 12.8% |
| Whisper small（beam 1） | 4.2 倍速 | 3.0 秒 | 13.7% |
| **Haas-ja v1.0（int8）** | **8.4 倍速** | **1.4 秒** | **4.5%** |

手元の音声で測るには、音声と同じ名前の `.txt`（正解の文章）を置いたフォルダーを指定します:

```bash
sound-dairy bench --folder ./my-audio --engine whisper:small --engine sherpa:sherpa-onnx-nemo-haas-ja-v1.0-int8
```

## 複数ファイルの順次処理

「ファイル」タブでは録音ファイルを複数まとめて選ぶか、画面にドラッグ＆ドロップできます。
1 つずつ順に処理し、それぞれ別の記録として保存します（記録名を空欄にするとファイル名を使います）。

- 「処理するファイル」に、処理中・待機中・完了・中断・失敗を表示します。処理中は進み具合も出ます
- 待機中のファイルは「取り消し」で外せます。「処理中をキャンセル」は今のファイルだけを止めて次へ進み、
  「すべてキャンセル」は待機中のファイルも含めて止めます
- 1 つが失敗しても、残りのファイルは続けて処理します
- 処理待ちのあいだに画面を開き直しても、一覧は元に戻ります。アップロードした一時ファイルは処理後に消します
- **アプリを閉じても処理は引き継ぎます**: 処理中のファイルは確定した分を保存して止め、待機中のファイルと一緒に
  `data` の `file_queue.json` に残します。次に起動すると、途中だったものは続きから、待機中のものは最初から処理します
  （異常終了した場合も、処理中だったファイルは続きから処理します）
- 「中断」「未完了」の記録は、履歴の「続きから処理」で途中から再開できます。最後に確定した発話の終わりから処理し、
  同じ記録に追記します（元の録音ファイルが必要です。アップロードしたファイルは、続きから処理できるよう
  最後まで処理するか記録を削除するまで残します）

## 話者分離（ファイルの文字起こし）

録音ファイルの文字起こしでは、既定で話者を分けて「話者1」「話者2」…を付けます（すべて PC 内で処理）。
「ファイル」タブの「話者」で人数を指定するか（分かっていれば精度が上がります）、「分けない」を選べます。
「履歴」で話者に名前を付けると、本文・対訳・全文のファイルに反映します。

- 仕組み: 音声全体で話者の切り替わり（pyannote segmentation 3.0）と声の特徴（3D-Speaker CAM++）を求め、
  近い声をまとめます。間を置かない交代でも、切り替わり位置で発話を区切ります。
- 速さ: 10 分の音声で約 45 秒（4 スレッドの CPU、文字起こしの前に行います）
- 苦手なこと: 同時に話している部分、声の似た人同士、短い録音（話者の特徴をつかみにくい）、短い相づち
- ライブ記録では、まだ話者を分けません（マイク／PC音声の区別のみ）

## 認識の精度を上げる設定

画面の「設定」タブ、または `sound-dairy config` で変更できます。用語集・置換リストは記録中でも次の発話から反映します。

| 設定 | 内容 |
|---|---|
| `glossary`（用語集） | 人名・製品名・専門用語を 1 行に 1 つ。音声認識のヒント（初期プロンプト）として渡します（約 200 文字まで） |
| `replacements`（置換リスト） | `ふじた => 藤田` の形。`re:` で始めると正規表現。保存・翻訳の前に表記を直します |
| `hallucination_filter` | 無音や雑音で作られる決まり文句（「ご視聴ありがとうございました」など）だけの発話を捨てます（既定で有効）。文の一部に含まれるだけなら残します |
| `hallucination_extra` | 捨てる決まり文句の追加分 |

```bash
sound-dairy config 'glossary=["藤田","Sound Dairy"]' 'replacements=["ふじた => 藤田"]'
```

## 導入（開発用）

ライブ字幕と双方向翻訳だけを使う場合は、次の3モデルで開始できます。日本語専用モデル、話者分離、要約は任意です。Python 3.12 または 3.13 を使います。

```bash
python3 -m venv .venv
source .venv/bin/activate    # Windows PowerShell は .venv\Scripts\Activate.ps1
python -m pip install -e ".[live,convert]"
sound-dairy models --download asr ja-en en-ja
sound-dairy web --tab
```

macOS では準備後に `LocalTranscript.command` からも起動できます。マイク権限を求められたら起動元のターミナルに許可します。画面右上の「終了」でサーバーも停止します。モデルと記録の既定の保存先は `~/.local/share/LocalTranscript` です。

英→日は [M2M-100 418M の変換版](https://huggingface.co/mydubber-org/m2m100-418M-ct2-int8)（約460 MB）を使用します。従来の `opus-mt-en-jap` だけを導入済みの場合は引き続き利用できます。「モデル」タブで「M2M-100 を取得」を選ぶか `sound-dairy models --download en-ja` で更新できます。既存のカスタム設定 `mt_en_ja` は優先されます。

### 要約を含むすべての機能を導入する場合

```bash
python -m venv .venv && .venv\Scripts\activate      # Windows
pip install -e ".[live,summary,convert]"
sound-dairy models --download    # 初回のみ。容量と配布元は `sound-dairy models` で確認できます
```

- `live`: ライブ記録の音声取得（soundcard）。ブラウザ版・CLI の `live` で使います
- `summary`: 要約（llama-cpp-python）。入れなければ要約だけが「失敗」になり、本文は保存されます。
- `convert`: OPUS-MT を CTranslate2 形式に変換するときだけ必要です（transformers, torch）。

モデルとデータの保存先は `%LOCALAPPDATA%\LocalTranscript` です（`--home` または環境変数 `SOUND_DAIRY_HOME` で変更できます）。

## 使い方（ブラウザ版）

```bash
sound-dairy web            # 画面を専用のウインドウで開く（終了はウインドウを閉じるか、右上の「終了」か Ctrl+C）
sound-dairy web --tab      # 専用ウインドウではなく、普段のブラウザのタブで開く
sound-dairy web --demo     # 音声機器・モデルなしで画面を試す
```

画面は、Windows に標準で入っている Microsoft Edge（なければ Google Chrome）のアプリモードで、
アドレスバーやタブのない単独のウインドウとして開きます。どちらもなければ普段のブラウザで開きます。

- ブラウザのプロファイルは Local Transcript 専用（データフォルダーの `browser`）です。普段のブラウザの履歴・拡張機能とは混ざりません
- ウインドウの大きさと位置は次回も引き継ぎます
- ウインドウを閉じると処理エンジンも終了します（ライブ記録中なら保存してから）。記録中や処理待ちのファイルがあるときは、閉じる前に確認します

## 使い方（CLI）

```bash
# 録音済みファイル（WAV / MP3 / M4A / FLAC）
sound-dairy file 会議.m4a -n 設計定例 --direction auto -i 60

# ライブ: マイク＝日→英、PC音声＝英→日（Web会議の設定例）
sound-dairy live -m both --mic-direction ja-en --pc-direction en-ja -n 設計定例

sound-dairy history -s 定例        # 記録名・本文で検索
sound-dairy show <記録ID>          # 区間・要約の状態
sound-dairy summarize <記録ID>     # 失敗した要約だけを再実行
sound-dairy retranslate <発話ID> --lang en   # 言語を直して再翻訳
sound-dairy export <記録ID>        # 再出力
sound-dairy delete <記録ID>        # 生成ファイルを表示してから削除（録音ファイルは消さない）
sound-dairy config interval_min=30 vad.start_threshold=0.5
```

翻訳方向: `auto`（日英自動・初期値）／`ja-en`／`en-ja`／`off`（翻訳オフ。`off-ja`・`off-en` で認識言語を固定）

## 録音日時とカレンダー

録音ファイルを文字起こしすると、いつ録音したかを次の順に調べ、発話に実際の時刻を付けます。

1. ファイル名の日時（`TX02_MIC016_20261221_080125_orig.wav` → 2026-12-21 08:01:25 開始、
   `20241215_143000.m4a`、`2024-12-15 14.30.00.mp3`、`241215_1430.mp3` など）。録音機が付ける名前は録音の開始時刻なので最優先です
2. ファイル内の記録（M4A の作成日時、iPhone のボイスメモ、WAV の BWF 情報など）
3. ファイルの更新日時（録音を終えた時刻とみなし、長さの分だけ戻す。**推定**として「≈」を付けます）

- 本文・対訳のファイルは実際の時刻で書き、区間の見出しに元音声の再生位置も添えます
- 「履歴」の「カレンダー」で、録音した日ごとに記録を見られます（ライブ・ファイル・推定を色と線で区別）
  - 「月」: 月の一覧。日の欄に「時刻＋記録名」
  - 「週」: 時刻の目盛り付きのタイムライン。録音していた時間帯を帯で表示（重なる記録は横に並べ、日付をまたぐ記録は日ごとに分ける）
- 日時が違うときは、履歴の「日時を直す」で直せます（発話の時刻とファイルも直ります）。
  「ファイル名から」で元のファイル名の日時に決め直せます（以前の版で処理した記録にも使えます）。
  履歴の上の「ファイル名から日時を一括で直す」で、まとめて決め直せます（確認画面で対象を選べます。ライブ記録・手で入力した日時は変えません）。「不明にする」で再生位置の表示に戻ります
- ブラウザから読み込んだファイルは、元のファイルの更新日時を引き継ぎます。ダウンロードやコピーで更新日時が変わったファイルは推定がずれます

## 記録の保存先

文字起こし・対訳・要約のファイルは、既定でデータフォルダーの `Records` に保存します。
「設定」→「記録の保存先」で別のフォルダー（ドキュメント、OneDrive、外付けドライブなど）に変えられます。
「参照…」で Windows のフォルダー選択画面が開きます。場所を直接入力することもできます。

- 変更は次の記録から反映します。これまでの記録は元の場所のままで、履歴から開けます
- 作れない・書き込めない場所は保存時に断ります
- ポータブル版で配布フォルダーの中を選ぶと、データフォルダーからの相対位置で覚えます（USB メモリでドライブ文字が変わっても同じ場所）
- 履歴（`history.sqlite3`）・設定・モデルはデータフォルダーに残ります
- CLI では `-o`／`--output` で指定できます

## 出力（記録ごとのフォルダー `Records\<開始日時>_<ID>\`）

| ファイル | 内容 |
|---|---|
| `001_transcript.md` | 区間が閉じた時点で出力。`[時刻] マイク／PC音声　原文` |
| `001_bilingual.md` | 原文と訳文の対。翻訳が遅れた行は「翻訳待ち」とし、届いたら更新 |
| `001_summary.md` | 要点・決定事項・対応事項・未決事項。「AI生成・要確認」付きで、時刻から本文へリンク |
| `full.txt` | 停止時・処理完了時に全区間を結合 |

発話のない区間はファイルを作らず、履歴に「発話なし」と記録します。ライブは実際の時刻、ファイルは再生位置で表示します。

## 画面アプリとの接続（`sound-dairy serve`）

1 行に 1 つの JSON を標準入力に送り、イベントを標準出力に 1 行ずつ受け取ります。

```jsonc
{"id":1,"cmd":"start_live","mode":"both","name":"設計定例","directions":{"mic":"ja-en","pc":"en-ja"}}
{"cmd":"audio","source":"mic","pcm16":"<16kHz・モノラル・int16LE を base64>"}   // t（経過秒）は省略可
{"id":2,"cmd":"pause"}  {"id":3,"cmd":"resume"}  {"id":4,"cmd":"mute","source":"pc","on":true}
{"id":5,"cmd":"stop_live"}
{"id":6,"cmd":"add_file","path":"C:\\rec\\a.m4a","direction":"auto"}
// ほかに record（履歴の詳細）, settings_get, settings_set, status, set_direction, input_lost, input_restored, check_file, cancel_file, history,
//       retranslate, rerun_summary, export, delete_preview, delete, shutdown
```

`sound-dairy serve --demo` はモデルなしで動くデモです（画面の開発・結合試験用）。

主なイベント: `clock`（経過時間・区間・次の区切りまで）、`level`（入力ごとの音量・検出状態）、`interim`（認識中）、`final`、`translation`（`provisional: true` は暫定）、
`translation_failed`、`section_closed`、`summary_done`／`summary_failed`／`summary_held`、`progress`、`delay`、`state`、`record_finished`、`error`

## 試験

```bash
pip install -e ".[dev]" && pytest
```

音声認識・翻訳・要約は偽物に差し替え、発話検出は実際の Silero VAD で試験します。
第 9 章の受入試験のうち、モデルや実機に依存しない部分（T02 無音、T03 2 系統、T06・T07 区切り、
T01 破損ファイル、T05 翻訳障害、T09 要約失敗・異常終了からの復旧）をここで確認しています。

追加の結合テストを実行するには、プロジェクトの仮想環境で次のコマンドを使います。

```bash
python -m pip install playwright
python scripts/check_live_web.py    # Chrome が必要。デモ音声で操作・再読み込み・保存を検査
python scripts/check_live_models.py ja.wav en.wav    # 各言語1発話の短い音声と導入済みモデルを使用
```

実モデル試験は2入力に100 msずつ音声を渡し、言語自動判定、翻訳、対訳ファイルを検査します。実行中は原文と訳文を端末に表示します。テスト用の記録は終了時に削除します。訳の意味は表示された対訳を読んで確認してください。

## 配布物の作成（Windows）

```powershell
pwsh -File packaging\build.ps1        # → build\portable\LocalTranscript-Portable-<版>.zip
                                      #   build\installer\LocalTranscript-Setup-<版>.exe
```

1. 処理エンジンを Python 公式の埋め込み用配布物（PSF の署名付き `python.exe`）に入れて `engine\` を作り、`selftest` と画面アプリとの通信を確認。
   独自の exe（PyInstaller など）を作らないため、Windows Defender に誤検出されにくい
2. 日英の OPUS-MT を変換し、英日の M2M-100 とともに CTranslate2 形式で同梱
3. 画面アプリを .NET ランタイム込みの exe 1 つとして発行
4. ポータブル版の zip を作成（`portable.txt` と説明書を追加し、展開後のフォルダーで `selftest` を実行して確認）
5. Inno Setup 6 でインストーラーを作成（管理者権限なしで自分用にインストール可。記録・モデルはアンインストールしても残す）

文字起こし（約 480 MB）と要約（約 2.5 GB）のモデルは同梱しません。初回起動時の「モデル」タブで、
容量と配布元を確認してから一括取得するか、別の PC で取得したフォルダーから導入します。
一括取得だけが別プロセスでネットワークに接続し、通常の処理プロセスは接続しません。
同梱物と利用条件は [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) にまとめています（配布前に最新の条件を確認してください）。

GitHub Actions（`.github/workflows/windows-package.yml`）は、試験をすべて通してからポータブル版とインストーラーを作り、
成果物 `LocalTranscript-Portable`・`LocalTranscript-Setup` として保存します。
ポータブル版の zip とインストーラーを GitHub のリリースページに公開するには、次のどちらかを行います
（0.x の間はプレリリース。説明文は `packaging/release-notes.md`）。

- GitHub の Actions →「windows-package」→「Run workflow」で、「公開する版」に `0.2.0` のように入力して実行する（タグ `v0.2.0` も作られます）
- `v` で始まるタグを push する（`git tag v0.2.0 && git push origin v0.2.0`）

## 未実装・確認が必要な点

- **画面アプリ（`app/`）**: 骨組みです。Windows 実機での動作は未確認です（Linux でビルドと ViewModel の試験のみ実施）。
- **配布物**: `packaging/build.ps1`（または GitHub Actions の `windows-package`）で、処理エンジンの exe 化・画面アプリ・ポータブル版・インストーラーを作ります。詳細は下の「配布物の作成」を参照してください。
- **発話検出の担当**: 仕様では C# 側の ONNX Runtime で実行する案ですが、ここではエンジン側で実行しています（試験しやすく、C# 側は PCM を送るだけで済むため）。
- **実モデルの確認範囲**　macOS で日英の合成音声を同時に入力し、Whisper small と OPUS-MT、M2M-100 による認識・翻訳・保存を確認しました。会議の時刻を含む短い例での動作確認です。長時間の会議、雑音下の精度、Windows での実機入力、Qwen3 の要約は別途検証が必要です。
