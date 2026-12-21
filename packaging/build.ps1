<#
.SYNOPSIS
  Windows 用の配布物を作る: 処理エンジン（exe 化）→ 画面アプリ → インストーラー。

.DESCRIPTION
  1. ビルド用の Python 環境（3.12）を作る
  2. 翻訳モデル（OPUS-MT）を CTranslate2 形式に変換する（torch が必要なため、ビルド時に済ませて同梱する）
  3. Python 公式の埋め込み用配布物（PSF の署名付き python.exe）に処理エンジンと依存ライブラリを入れて engine\ を作り、
     自己診断（selftest）と画面アプリとの通信を確かめる。
     独自の exe（PyInstaller など）を作らないので、Windows Defender に誤検出されにくい
  4. 画面アプリを自己完結型（.NET ランタイム込み）で発行する
  5. インストール不要のポータブル版（zip）を作る
  6. Inno Setup でインストーラーを作る

  成果物: build\portable\LocalTranscript-Portable-<版>.zip
          build\installer\LocalTranscript-Setup-<版>.exe
  文字起こし（約 480 MB）と要約（約 2.5 GB）のモデルは同梱せず、初回起動時に取得または導入する。

.EXAMPLE
  pwsh -File packaging\build.ps1      （Windows PowerShell 5.1 でも可。このファイルは BOM 付き UTF-8）
#>
param(
    [string]$Python = "python",
    [string]$Version = "",
    # 処理エンジンに同梱する Python。ビルド用の Python と同じ 3.x にする（python.org が Windows 版を配布している版）
    [string]$EmbedPython = "3.12.10",
    [switch]$SkipTranslationModels,
    [switch]$SkipJaModel,
    [switch]$SkipPortable,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
# 処理エンジンの出力（UTF-8）を正しく読む
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$env:PYTHONUTF8 = "1"
$Root = Resolve-Path (Join-Path $PSScriptRoot "..")
$Build = Join-Path $Root "build"
Set-Location $Root

function Step($msg) { Write-Host "`n=== $msg ===" -ForegroundColor Cyan }
function Run($exe, [string[]]$argv) {
    & $exe @argv
    if ($LASTEXITCODE -ne 0) { throw "失敗しました（終了コード $LASTEXITCODE）: $exe $($argv -join ' ')" }
}

if (-not $Version) {
    $Version = (Select-String -Path pyproject.toml -Pattern '^version = "(.+)"').Matches[0].Groups[1].Value
}
Write-Host "版: $Version"

# --- 1. Python 環境 ---------------------------------------------------------------
Step "ビルド用 Python 環境"
$Venv = Join-Path $Build "venv"
if (-not (Test-Path $Venv)) { Run $Python @("-m", "venv", $Venv) }
$Py = Join-Path $Venv "Scripts\python.exe"
$EmbedMinor = ($EmbedPython -split '\.')[0..1] -join '.'
$BuildMinor = (& $Py -c "import sys; print('%d.%d' % sys.version_info[:2])").Trim()
if ($BuildMinor -ne $EmbedMinor) {
    throw "ビルド用の Python（$BuildMinor）と同梱する Python（$EmbedMinor）の版が違います。-Python で $EmbedMinor を指定してください"
}
Run $Py @("-m", "pip", "install", "--upgrade", "pip", "wheel")
Run $Py @("-m", "pip", "install", ".")

# 処理エンジンと要約（llama.cpp）を入れる。llama.cpp は CPU 版のビルド済み wheel を優先し、なければソースからビルドする。
function Install-Engine([string[]]$target) {
    # .[live]: ブラウザ版のライブ記録で使う音声取得（soundcard。マイクと WASAPI ループバック）
    & $Py -m pip install @target ".[live]" "llama-cpp-python>=0.3" --only-binary llama-cpp-python `
        --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "llama-cpp-python のビルド済み wheel がないため、ソースからビルドします（数分かかります）"
        $env:CMAKE_ARGS = "-DGGML_NATIVE=OFF"
        Run $Py (@("-m", "pip", "install") + $target + @(".[live]", "llama-cpp-python>=0.3"))
    }
}

# --- 2. 翻訳モデルの変換（同梱用） ------------------------------------------------------
$ModelHome = Join-Path $Build "modelhome"
$Models = Join-Path $ModelHome "models"
if (-not $SkipTranslationModels) {
    Step "翻訳モデル（OPUS-MT）を CTranslate2 形式に変換"
    Run $Py @("-m", "pip", "install", "torch", "--index-url", "https://download.pytorch.org/whl/cpu")
    Run $Py @("-m", "pip", "install", "transformers>=4.40")
    $env:SOUND_DAIRY_HOME = $ModelHome
    Run $Py @("-m", "sound_dairy", "models", "--download", "ja-en", "en-ja")
    Remove-Item Env:\SOUND_DAIRY_HOME
}
# 日本語専用モデル（Haas-ja、sherpa-onnx 公式の配布物。変換なし）
$JaModel = "sherpa-onnx-nemo-haas-ja-v1.0-int8"
if (-not $SkipJaModel) {
    Step "日本語専用モデル（Haas-ja）"
    $env:SOUND_DAIRY_HOME = $ModelHome
    Run $Py @("-m", "sound_dairy", "models", "--download", "asr-ja", "diar")
    Remove-Item Env:\SOUND_DAIRY_HOME
}

# --- 3. 処理エンジン（Python 公式の埋め込み用配布物） ------------------------------------
Step "処理エンジン（Python $EmbedPython 埋め込み用配布物）"
$EngineDir = Join-Path $Build "engine"
if (Test-Path $EngineDir) { Remove-Item $EngineDir -Recurse -Force }
$EmbedZip = Join-Path $Build "python-$EmbedPython-embed-amd64.zip"
if (-not (Test-Path $EmbedZip)) {
    Invoke-WebRequest -UseBasicParsing -OutFile $EmbedZip `
        "https://www.python.org/ftp/python/$EmbedPython/python-$EmbedPython-embed-amd64.zip"
}
Expand-Archive $EmbedZip $EngineDir
$EnginePy = Join-Path $EngineDir "python.exe"
# 改ざんされていないこと（Python Software Foundation の有効な署名）を確かめる
$sig = Get-AuthenticodeSignature $EnginePy
if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") {
    throw "python.exe の署名を確認できません（$($sig.Status) $($sig.SignerCertificate.Subject)）"
}
Write-Host "署名: $($sig.SignerCertificate.Subject)"

# 検索パスを固定する（利用者の Python 環境・環境変数の影響を受けない）。site を有効にして site-packages を使う
$pth = Get-ChildItem $EngineDir -Filter "python*._pth" | Select-Object -First 1
$zipName = (Get-ChildItem $EngineDir -Filter "python3*.zip" | Select-Object -First 1).Name
[System.IO.File]::WriteAllText($pth.FullName, "$zipName`r`n.`r`nLib\site-packages`r`nimport site`r`n")

$SitePackages = Join-Path $EngineDir "Lib\site-packages"
Install-Engine @("--target", $SitePackages, "--no-warn-script-location")
# コマンド用のスクリプト（*.exe のランチャー）は使わない。独自の exe を同梱しないために削除する
$scripts = Join-Path $SitePackages "bin"
if (Test-Path $scripts) { Remove-Item $scripts -Recurse -Force }
$stray = Get-ChildItem $SitePackages -Recurse -Filter *.exe
if ($stray) { $stray | ForEach-Object { Write-Host "削除: $($_.FullName)" }; $stray | Remove-Item -Force }

# Visual C++ ランタイム（ONNX Runtime・CTranslate2・llama.cpp が使う）。Microsoft の署名付き DLL を同じフォルダーに置き、
# 利用者の PC に再頒布パッケージがなくても動くようにする
foreach ($dll in @("msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll", "msvcp140_atomic_wait.dll",
        "msvcp140_codecvt_ids.dll", "concrt140.dll", "vcomp140.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
    $src = Join-Path $env:SystemRoot "System32\$dll"
    $dst = Join-Path $EngineDir $dll
    if ((Test-Path $src) -and -not (Test-Path $dst)) { Copy-Item $src $dst }
}
# 同梱版の目印（画面アプリと処理エンジンが、engine\python.exe と同梱モデルを見つけるのに使う）
[System.IO.File]::WriteAllText((Join-Path $EngineDir "sound-dairy-engine.txt"),
    "Local Transcript $Version 処理エンジン（Python $EmbedPython）`r`n", [System.Text.UTF8Encoding]::new($true))
$EngineArgs = @("-X", "utf8", "-m", "sound_dairy")

Step "処理エンジンの自己診断"
$env:SOUND_DAIRY_HOME = Join-Path $Build "selftest-home"
$env:HF_HUB_OFFLINE = "1"
Run $EnginePy ($EngineArgs + @("selftest", "--require-llama", "--require-capture", "--require-ja"))
Remove-Item Env:\HF_HUB_OFFLINE

Step "画面アプリとの通信確認（同梱の Python・デモモード）"
$env:SOUND_DAIRY_PYTHON = $EnginePy
Run "dotnet" @("test", "app\tests\LocalTranscript.Core.Tests\LocalTranscript.Core.Tests.csproj", "-c", "Release",
    "--filter", "FullyQualifiedName~EngineIntegrationTests")
Remove-Item Env:\SOUND_DAIRY_PYTHON, Env:\SOUND_DAIRY_HOME

# --- 4. 画面アプリ ------------------------------------------------------------------
Step "画面アプリ（dotnet publish）"
$App = Join-Path $Build "app"
if (Test-Path $App) { Remove-Item $App -Recurse -Force }
Run "dotnet" @("publish", "app\src\LocalTranscript.App\LocalTranscript.App.csproj", "-c", "Release",
    "-r", "win-x64", "--self-contained", "true", "-p:Version=$Version", "-p:DebugType=none",
    # 画面アプリは exe 1 つにまとめる（配布フォルダーを LocalTranscript.exe・engine・models だけにする）
    "-p:PublishSingleFile=true", "-p:IncludeNativeLibrariesForSelfExtract=true", "-o", $App)

Step "配布フォルダーの組み立て"
Copy-Item $EngineDir (Join-Path $App "engine") -Recurse
if (-not $SkipTranslationModels) {
    New-Item -ItemType Directory (Join-Path $App "models") | Out-Null
    if (-not (Test-Path (Join-Path $Models "m2m100-418M-ct2-int8/LICENSE"))) { throw "M2M-100 の LICENSE がありません" }
    foreach ($m in @("opus-mt-ja-en", "m2m100-418M-ct2-int8")) {
        $src = Join-Path $Models $m
        if (-not (Test-Path (Join-Path $src "model.bin"))) { throw "翻訳モデルの変換結果がありません: $src" }
        Copy-Item $src (Join-Path $App "models\$m") -Recurse
    }
}
if (-not $SkipJaModel) {
    $src = Join-Path $Models $JaModel
    if (-not (Test-Path (Join-Path $src "tokens.txt"))) { throw "日本語専用モデルがありません: $src" }
    New-Item -ItemType Directory -Force (Join-Path $App "models") | Out-Null
    Copy-Item $src (Join-Path $App "models\$JaModel") -Recurse
    $diar = Join-Path $Models "speaker-diarization"
    if (-not (Test-Path (Join-Path $diar "embedding.onnx"))) { throw "話者分離のモデルがありません: $diar" }
    Copy-Item $diar (Join-Path $App "models\speaker-diarization") -Recurse
}
Copy-Item THIRD_PARTY_NOTICES.md $App
# インストーラーの説明画面用（Inno Setup は BOM 付き UTF-8 のテキストを読む）
$notices = Get-Content THIRD_PARTY_NOTICES.md -Raw -Encoding UTF8
[System.IO.File]::WriteAllText((Join-Path $App "THIRD_PARTY_NOTICES.txt"), $notices, [System.Text.UTF8Encoding]::new($true))

# 同梱版での結合確認（処理エンジンが同梱モデルを見つけられるか）
$env:SOUND_DAIRY_HOME = Join-Path $Build "selftest-home"
$out = & (Join-Path $App "engine\python.exe") @EngineArgs selftest --require-ja
$out | Write-Host
if ($LASTEXITCODE -ne 0) { throw "同梱版の自己診断に失敗しました" }
if (-not $SkipTranslationModels -and -not (($out -match "\[OK\] モデル ja-en: .*（同梱）") -and ($out -match "\[OK\] モデル en-ja: .*（同梱）"))) { throw "同梱した翻訳モデルが見つかりません" }
if (-not $SkipJaModel -and -not ($out -match "日本語専用モデルで認識できました")) { throw "同梱した日本語専用モデルで認識できません" }
if (-not $SkipJaModel -and -not ($out -match "話者分離を実行できました")) { throw "同梱した話者分離のモデルを実行できません" }
Remove-Item Env:\SOUND_DAIRY_HOME

# --- 5. ポータブル版 ------------------------------------------------------------------
if (-not $SkipPortable) {
    Step "ポータブル版（zip）"
    $PortableRoot = Join-Path $Build "portable"
    $Portable = Join-Path $PortableRoot "LocalTranscript"
    if (Test-Path $PortableRoot) { Remove-Item $PortableRoot -Recurse -Force }
    New-Item -ItemType Directory $Portable | Out-Null
    # ポータブル版はブラウザで画面を表示する（独自の exe を含めない。LocalTranscript.bat から起動）
    Copy-Item (Join-Path $App "engine") $Portable -Recurse
    if (Test-Path (Join-Path $App "models")) { Copy-Item (Join-Path $App "models") $Portable -Recurse }
    Copy-Item THIRD_PARTY_NOTICES.md $Portable
    Copy-Item packaging\portable\LocalTranscript.bat $Portable
    Copy-Item packaging\portable\portable.txt $Portable
    Copy-Item packaging\portable\README.txt (Join-Path $Portable "はじめにお読みください.txt")
    # 展開後と同じ配置で、処理エンジンが起動し、data\ をデータの場所に選び、同梱モデルを見つけられることを確かめる
    $PortableData = Join-Path $Portable "data"
    $PortablePy = Join-Path $Portable "engine\python.exe"
    $out = & $PortablePy @EngineArgs selftest --require-ja
    $out | Write-Host
    if ($LASTEXITCODE -ne 0) { throw "ポータブル版の自己診断に失敗しました" }
    if (-not $SkipJaModel -and -not ($out -match "モデル asr-ja: .*（同梱）")) { throw "ポータブル版で同梱の日本語専用モデルが見つかりません" }
    if (-not $SkipTranslationModels -and -not (($out -match "\[OK\] モデル ja-en: .*（同梱）") -and ($out -match "\[OK\] モデル en-ja: .*（同梱）"))) { throw "ポータブル版で同梱の翻訳モデルが見つかりません" }
    if (-not (Test-Path $PortableData)) { throw "ポータブル版のデータの場所（data）が使われていません" }

    # 画面（ブラウザ版）が表示でき、終了できることを確かめる（デモモード: 音声機器・モデルなし）
    $webLog = Join-Path $Build "portable-web.log"
    $web = Start-Process $PortablePy -ArgumentList ($EngineArgs + @("web", "--demo", "--no-browser", "--port", "8799")) `
        -RedirectStandardOutput $webLog -RedirectStandardError "$webLog.err" -PassThru -WindowStyle Hidden
    try {
        $url = $null
        for ($i = 0; $i -lt 60 -and -not $url; $i++) {
            Start-Sleep -Milliseconds 500
            if (Test-Path $webLog) {
                $m = Select-String -Path $webLog -Pattern "(http://127\.0\.0\.1:\d+)/#token=(\S+)" | Select-Object -First 1
                if ($m) { $url = $m.Matches[0] }
            }
        }
        if (-not $url) { Get-Content $webLog, "$webLog.err" -ErrorAction SilentlyContinue | Write-Host; throw "ブラウザ版が起動しません" }
        $base = $url.Groups[1].Value
        $page = Invoke-WebRequest -UseBasicParsing "$base/"
        if ($page.Content -notmatch "Local Transcript") { throw "ブラウザ版の画面を表示できません" }
        $headers = @{ "X-Token" = $url.Groups[2].Value }
        $info = Invoke-RestMethod -Method Post -Uri "$base/api/cmd" -Headers $headers -ContentType "application/json" `
            -Body '{"cmd":"app_info"}'
        if (-not $info.ok -or -not $info.result.portable) { throw "ブラウザ版がポータブル版として動いていません: $($info | ConvertTo-Json -Depth 4)" }
        Invoke-RestMethod -Method Post -Uri "$base/api/cmd" -Headers $headers -ContentType "application/json" `
            -Body '{"cmd":"quit"}' | Out-Null
        if (-not $web.WaitForExit(30000)) { throw "ブラウザ版が終了しません" }
        Write-Host "ブラウザ版: 表示・終了を確認しました（$base）"
    } finally {
        if (-not $web.HasExited) { Stop-Process -Id $web.Id -Force }
    }
    # 試験で作られたものは配布物に含めない（data\ は初回起動時に作る）
    if (Test-Path $PortableData) { Remove-Item $PortableData -Recurse -Force }
    $Zip = Join-Path $PortableRoot "LocalTranscript-Portable-$Version.zip"
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    # フォルダーごと入れる（展開すると LocalTranscript\ ができる）
    [System.IO.Compression.ZipFile]::CreateFromDirectory($Portable, $Zip,
        [System.IO.Compression.CompressionLevel]::Optimal, $true)
    Write-Host "ポータブル版: $Zip（$([math]::Round((Get-Item $Zip).Length / 1MB)) MB）"
}

# --- 6. インストーラー ----------------------------------------------------------------
if ($SkipInstaller) { Write-Host "`n完了（インストーラーは作成していません）: $App"; exit 0 }
Step "インストーラー（Inno Setup）"
$Iscc = @(
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe")
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $Iscc) { throw "Inno Setup 6 が見つかりません（winget install JRSoftware.InnoSetup）" }
Run $Iscc @("/DAppVersion=$Version", "/DSourceDir=$App", "/DOutputDir=$(Join-Path $Build 'installer')",
    "installer\LocalTranscript.iss")
Write-Host "`n完了: $(Join-Path $Build "installer\LocalTranscript-Setup-$Version.exe")" -ForegroundColor Green
